# -*- coding: utf-8 -*-
"""LLM 병용 설계 생성.
   사실 추출, 이름 대응, 원장 골격, 검증은 전부 코드가 하고 LLM 은 뜻풀이와 SQL 재설계만 맡는다.
   LLM 이 낸 것은 그대로 믿지 않는다 : 노드마다 기계 점검을 돌려 걸리면 지적 사항과 함께 다시 묻고,
   끝내 걸리는 노드는 규칙 기반 결과(보류)로 되돌린다."""
import json
import os
import re
import time
import urllib.error
import urllib.request

from . import offline, prompts, render_spec
from .core import TEXT_BAD, anchor
from .verify import RPG_OPS


class Config(object):
    def __init__(self, provider='anthropic', model='', api_key='', base_url='', max_tokens=16000, timeout=600,
                 rounds=2, api_version='2026-10-21', save_dir='', mock_dir=''):
        self.provider = provider              # anthropic | openai | mock
        self.model = model or ('claude-opus-5-5' if provider == 'anthropic' else '')
        self.api_key = api_key
        self.base_url = (base_url or ('https://api.anthropic.com' if provider == 'anthropic' else '')).rstrip('/')
        self.max_tokens, self.timeout, self.rounds = int(max_tokens), int(timeout), int(rounds)
        self.api_version = api_version
        self.save_dir = save_dir              # 주고받은 내용을 남길 폴더(다시 돌리기, 점검용)
        self.mock_dir = mock_dir              # provider=mock 일 때 응답 JSON 을 읽을 폴더


class Client(object):
    def __init__(self, cfg, log):
        self.c, self.log, self.calls = cfg, log, 0

    def ask(self, tag, system, user):
        c = self.c
        self.calls += 1
        if c.save_dir:
            os.makedirs(c.save_dir, exist_ok=True)
            with open(os.path.join(c.save_dir, '%s.prompt.txt' % tag), 'w', encoding='utf-8') as f:
                f.write(system + '\n\n=====\n\n' + user)
        if c.provider == 'mock':
            path = os.path.join(c.mock_dir, '%s.json' % tag)
            if not os.path.exists(path):
                raise IOError('모의 응답 파일이 없다 : %s' % path)
            text = open(path, encoding='utf-8').read()
        else:
            text = self._http(system, user)
        if c.save_dir:
            with open(os.path.join(c.save_dir, '%s.json' % tag), 'w', encoding='utf-8') as f:
                f.write(text)
        return parse_json(text)

    def _http(self, system, user):
        c = self.c
        if c.provider == 'anthropic':
            url = c.base_url + '/v1/messages'
            body = {'model': c.model, 'max_tokens': c.max_tokens, 'system': system,
                    'messages': [{'role': 'user', 'content': user}]}
            headers = {'content-type': 'application/json', 'anthropic-version': c.api_version,
                       'Authorization': 'Bearer ' + c.api_key, 'x-api-key': c.api_key}
        else:
            url = c.base_url + '/chat/completions'
            body = {'model': c.model, 'max_tokens': c.max_tokens,
                    'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
            headers = {'content-type': 'application/json', 'Authorization': 'Bearer ' + c.api_key}
        data = json.dumps(body).encode('utf-8')
        last = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(url, data=data, headers=headers, method='POST')
                with urllib.request.urlopen(req, timeout=c.timeout) as r:
                    js = json.loads(r.read().decode('utf-8'))
                if c.provider == 'anthropic':
                    return ''.join(b.get('text', '') for b in js.get('content', []) if b.get('type') == 'text')
                return js['choices'][0]['message']['content']
            except urllib.error.HTTPError as e:
                last = 'HTTP %d %s' % (e.code, e.read().decode('utf-8', 'replace')[:300])
                if e.code not in (408, 409, 429, 500, 502, 503, 504, 529):
                    break
            except Exception as e:                      # 연결 끊김, 시간 초과
                last = '%s: %s' % (type(e).__name__, e)
            time.sleep(3 * (attempt + 1))
        raise IOError('LLM 호출 실패 : %s' % last)


def parse_json(text):
    t = text.strip()
    t = re.sub(r'^```(?:json)?\s*', '', t)
    t = re.sub(r'\s*```$', '', t)
    i, j = t.find('{'), t.rfind('}')
    if i < 0 or j < 0:
        raise ValueError('응답에 JSON 이 없다')
    return json.loads(t[i:j + 1])


def to_lines(v):
    """"0054-0055", 54, [54, 55], "54, 60" -> [54, 55]"""
    if v is None:
        return []
    if isinstance(v, int):
        return [v]
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            out += to_lines(x)
        return out
    out = []
    for part in re.split(r'[,\s]+', str(v).replace('L', '')):
        m = re.match(r'^(\d+)(?:[-~](\d+))?$', part)
        if m:
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            if 0 <= b - a <= 3000:
                out += list(range(a, b + 1))
    return out


# ---------------------------------------------------------------------- 사실 자료 글
def facts_text(facts, rules_extra=''):
    p, m = facts.p, facts.m
    out = ['[파일과 테이블]']
    for f in facts.files:
        out.append('- 파일 %s (%s, 키 %s) -> TO-BE %s  %s' % (
            f['name'], f['kind'], f['keys'], ('%s.%s' % (f['owner'], f['table'])) if f['table'] != '-' else '매핑 없음',
            '' if f['note'] in ('-', '') else '[' + f['note'] + ']'))
    out.append('')
    out.append('[컬럼 매핑]  AS-IS 컬럼 | TO-BE 컬럼 | 속성명 | AS-IS 타입 | TO-BE 타입 | 구분 | 대체 정의')
    for tn in facts.tables:
        t = m.table(tn)
        out.append('# %s.%s  %s' % (t['owner'], tn, t['entity']))
        for bc, c in t['cols'].items():
            out.append('%s | %s | %s | %s(%s%s) | %s(%s%s) | %s%s | %s' % (
                c.acol or '-', c.bcol, c.attr, c.atype, c.alen, (',' + c.adec) if c.adec else '', c.btype, c.blen,
                (',' + c.bdec) if c.bdec else '', c.ckind, ' PK' if c.bpk else '', (c.bdef or '-')[:120]))
    out.append('')
    out.append('[항목 정의]  이름 | 길이 | 소수(문자면 -) | 정의 라인')
    for nm, d in sorted(p.defs.items()):
        if d[0] is not None:
            out.append('%s | %d | %s | L%04d' % (nm, d[0], '-' if d[1] is None else d[1], d[2]))
    out.append('')
    out.append('[진입 매개변수] ' + ', '.join('%s(L%04d)' % e for e in p.entry))
    out.append('[키 목록] ' + '; '.join('%s = %s' % (k, ', '.join(x for x, _ in v)) for k, v in p.klists.items()))
    out.append('[외부 호출] ' + ('; '.join('%s L%04d (%s)' % (mod, no, ', '.join(c.res or c.f2 for c in pr))
                                       for mod, no, pl, pr in p.calls_ext) or '없음'))
    if rules_extra:
        out += ['', '[프로젝트 규약과 외부 모듈 자료]', rules_extra]
    return '\n'.join(out)


def src_text(p, lo, hi):
    ex = set(p.exec_lines)
    return '\n'.join('%04d%s| %s' % (n, ' ' if n in ex else '*', p.src(n)) for n in range(lo, hi + 1) if p.src(n).strip())


def name_table(facts, lo_hi_list):
    p = facts.p
    names = set()
    for lo, hi in lo_hi_list:
        for n in range(lo, hi + 1):
            names |= set(re.findall(r"[A-Z#@$][A-Z0-9_#@$]*", p.src(n)[6:80].upper()))
    rows = []
    for nm in sorted(names):
        d = facts.finfo(nm)
        if d is None:
            continue
        tobe, kind, col = facts.namer.info(nm)
        rows.append('%s -> %s  (%s, 길이 %d%s)%s' % (nm, tobe, '숫자' if d[1] is not None else '문자', d[0],
                                                 (', 소수 %d' % d[1]) if d[1] else '',
                                                 ' [삭제 컬럼. 쓰지 않는다. 대체 : %s]' % (col.bdef or '-')[:80] if kind.startswith('X') else ''))
    return '\n'.join(rows)


# ---------------------------------------------------------------------- 노드 응답을 설계 조각으로
def node_from_json(js, node, exec_set, issues_base):
    body, ledger, issues, problems = [], {}, [], []
    for it in js.get('body', []):
        ind = 4 + 4 * int(it.get('ind', 0) or 0)
        if 'code' in it:
            ls = to_lines(it.get('lines'))
            cmt = (it.get('cmt') or '').strip()
            body.append(dict(t='code', code=' ' * ind + str(it['code']).strip(),
                             cmt=((cmt + ' ') if cmt else '') + (anchor(ls) if ls else ''), lines=ls))
        elif 'sql' in it:
            q = it['sql']
            rows = [dict(code=str(r.get('code', '')).rstrip(), cmt=(r.get('cmt') or '').strip(), lines=to_lines(r.get('lines')))
                    for r in q.get('rows', [])]
            body.append(dict(t='sql', sqlid=str(q.get('sqlid', '')), lines=to_lines(q.get('lines')), what=q.get('what', ''),
                             merged=list(q.get('merged') or []), rows=rows))
        elif it.get('gap'):
            body.append(dict(t='gap'))
        elif 'note' in it:
            body.append(dict(t='cmt', text=str(it['note']), ind=ind))
        elif 'hold' in it:
            h = it['hold']
            ls = [n for n in to_lines(h.get('lines')) if n in exec_set]
            if not ls:
                problems.append('hold 의 lines 가 실행행이 아니다 : %s' % h.get('lines'))
                continue
            no = issues_base + len(issues) + 1
            iss = dict(no=no, lines=ls, title=str(h.get('title') or '확정 보류'), why=str(h.get('why') or ''),
                       ask=str(h.get('ask') or '설계자'), node=node['no'])
            issues.append(iss)
            body.append(dict(t='hold', issue=no, lines=ls, title=iss['title'], why=iss['why'], ask=iss['ask'], ind=ind))
            for n in ls:
                ledger[n] = ('보류', '이슈 #%d' % no, iss['title'] + '. 확정해 쓰지 못한 구간이다')
    for r in js.get('ledger', []):
        kind = str(r.get('kind', '')).strip()
        for n in to_lines(r.get('lines')):
            if n in ledger and ledger[n][0] == '보류':
                continue
            ledger[n] = (kind, str(r.get('dest') or '-').strip(), str(r.get('why') or '').strip())
    return body, ledger, issues, problems


def lint_node(node, body, ledger, need_lines, exec_set, decl, nodes_ok, facts, sqlids_other):
    """노드 하나의 기계 점검. 걸린 것을 사람이 읽는 문장 목록으로."""
    pr = []
    miss = sorted(set(need_lines) - set(ledger))
    if miss:
        pr.append('ledger 에 빠진 실행행 : %s' % anchor(miss))
    for n, (k, dest, why) in ledger.items():
        if k not in ('이관', '흡수', '사장', '보류', '무관'):
            pr.append('L%04d 처리구분 「%s」 는 다섯 가지 밖이다' % (n, k))
        if not why:
            pr.append('L%04d ledger 의 why 가 비었다' % n)
    qids = [it['sqlid'] for it in body if it['t'] == 'sql']
    for n, (k, dest, why) in ledger.items():
        if k == '이관' and dest not in nodes_ok:
            pr.append('L%04d 이관 귀착지 %s 는 없는 노드다' % (n, dest))
        if k == '흡수' and dest not in qids and dest not in sqlids_other:
            pr.append('L%04d 흡수 귀착지 %s 는 없는 SQLID 다' % (n, dest))
    m = facts.m
    for it in body:
        if it['t'] == 'code':
            code = it['code'].split('--')[0]
            s = code.strip()
            if RPG_OPS.search(code) or re.search(r'\*(BLANK|ZERO|IN\d)', code):
                pr.append('실행 줄에 RPG 표기가 있다 : %s' % s[:60])
            if '"' in code:
                pr.append('큰따옴표를 썼다 : %s' % s[:60])
            if re.search(r'(?<![:<>!])(=|<>)\s*NULL\b', code):
                pr.append('= NULL 또는 <> NULL 을 썼다 : %s' % s[:60])
            if re.search(r"(?:(?<![:<>!])=|<>|!=)\s*'\s+'", code):
                pr.append("공백 상수와 직접 비교했다(TRIM(NVL(X,'')) IS NULL 로 쓴다) : %s" % s[:60])
            if (re.match(r'^(IF|EXEC|CALL|FOR)\b', s) or ':=' in s) and not it['lines']:
                pr.append('lines 가 없다 : %s' % s[:60])
            bad = [n for n in it['lines'] if n not in exec_set]
            if bad:
                pr.append('lines 가 실행행이 아닌 줄을 가리킨다 %s : %s' % (bad[:4], s[:50]))
            ma = re.match(r'^([A-Z#@$][A-Z0-9_#@$]*)\s*:=', s)
            if ma and ma.group(1) not in decl:
                pr.append('선언하지 않은 변수에 대입했다 : %s (new_vars 에 선언하거나 이름 대응표의 이름을 쓴다)' % ma.group(1))
            me = re.match(r'^EXEC\s+(\S+)\s+(\S+)', s)
            if me and nodes_ok.get(me.group(1)) != me.group(2):
                pr.append('EXEC 대상이 없는 노드다 : %s' % s)
        elif it['t'] == 'sql':
            if not re.match(r'^(search|insert|update|delete)[A-Za-z0-9]*\d{3}$', it['sqlid']):
                pr.append('SQLID 이름 규칙에 어긋난다 : %s' % it['sqlid'])
            if it['sqlid'] in sqlids_other:
                pr.append('SQLID 가 다른 노드와 겹친다 : %s' % it['sqlid'])
            if not it['lines'] or [n for n in it['lines'] if n not in exec_set]:
                pr.append('%s 의 lines 가 없거나 실행행이 아니다' % it['sqlid'])
            text = '\n'.join(r['code'].split('--')[0] for r in it['rows'])
            if ';' not in text:
                pr.append('%s 의 SQL 이 ; 로 끝나지 않는다' % it['sqlid'])
            if 'ROUND(' in text.upper():
                pr.append('%s 에 ROUND 를 썼다' % it['sqlid'])
            for b in set(re.findall(r':([A-Za-z_][A-Za-z0-9_.]*)', text)):
                if b not in decl:
                    pr.append('%s 의 바인드변수 :%s 는 선언되지 않았다' % (it['sqlid'], b))
            alias = {}
            for mm in re.finditer(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+([A-Z]{2,10})\.([A-Z][A-Z0-9_]{2,})(?:\s+(t\d+[a-z]?))?', text):
                t = m.table(mm.group(2))
                if t is None and mm.group(2) != 'VW_ORG_LEVEL':
                    pr.append('%s : 매핑에 없는 테이블 %s.%s' % (it['sqlid'], mm.group(1), mm.group(2)))
                elif t is not None and t['owner'] != mm.group(1):
                    pr.append('%s : 테이블 %s 의 스키마는 %s 다' % (it['sqlid'], mm.group(2), t['owner']))
                if mm.group(3):
                    alias[mm.group(3)] = mm.group(2)
            for mm in re.finditer(r'\b(t\d+[a-z]?)\.([A-Z][A-Z0-9_]{2,})\b', text):
                t = m.table(alias.get(mm.group(1), ''))
                if t is None:
                    continue
                c = t['cols'].get(mm.group(2))
                if c is None:
                    pr.append('%s : %s 에 없는 컬럼 %s' % (it['sqlid'], alias[mm.group(1)], mm.group(2)))
                elif c.drop:
                    pr.append('%s : 삭제(Drop) 컬럼 %s.%s 를 썼다. 대체 정의 : %s' % (it['sqlid'], alias[mm.group(1)], mm.group(2), (c.bdef or '-')[:80]))
            for r in it['rows']:
                if [n for n in r['lines'] if n not in exec_set]:
                    pr.append('%s 의 줄이 실행행이 아닌 번호를 가리킨다 : %s' % (it['sqlid'], r['code'].strip()[:40]))
    texts = []
    for it in body:
        texts += [it.get('cmt') or '', it.get('text') or '', it.get('what') or '', it.get('why') or '']
        texts += [r.get('cmt') or '' for r in it.get('rows', [])]
    hit = sorted({b for t in texts for b in TEXT_BAD if b in t})
    if hit:
        pr.append('쓰면 안 되는 낱말이나 기호가 있다 : %s' % hit)
    seen = []
    for x in pr:
        if x not in seen:
            seen.append(x)
    return seen[:40]


# ---------------------------------------------------------------------- 전체
def generate(facts, cfg, rule_files, log):
    p = facts.p
    cl = Client(cfg, log)
    extra = ''
    for rf in rule_files or []:
        try:
            extra += '\n\n### %s\n' % os.path.basename(rf) + open(rf, encoding='utf-8-sig').read()[:60000]
        except Exception as e:
            log('      규약 문서를 읽지 못했다 : %s (%s)' % (rf, e))
    system = prompts.SYSTEM
    if cfg.provider != 'mock':
        log('      LLM 호출 대상 : %s (%s). 원본 소스와 매핑 발췌가 이 주소로 전송된다.' % (cfg.base_url, cfg.model))
    ftext = facts_text(facts, extra)
    exec_set = set(p.exec_lines)
    # ------------------------------------------------------------ A 단계 : 전체 계획
    try:
        A = cl.ask('A_plan', system, prompts.STAGE_A.format(pgm=p.pgm, facts=ftext) + '\n[원본 전문]\n' + src_text(p, 1, len(p.lines)))
    except Exception as e:
        log('      계획 단계 실패. 규칙 기반 결과로 간다 : %s' % e)
        return None, ''
    merge = {}
    for k, v in (A.get('merge') or {}).items():
        k = str(k).upper()
        v = None if str(v).strip() in ('(메인라인)', '', 'None') else str(v).upper()
        if k in p.subs and (v is None or v in p.subs) and k != v:
            merge[k] = v
    off = offline.Offline(facts)
    d = off.build(merge=merge)
    d['mode'] = 'llm'
    if A.get('name') and not p.title:
        d['name'] = str(A['name'])
    d['overview'] = dict(summary=str(A.get('summary') or ''), subr={str(k).upper(): str(v) for k, v in (A.get('subr_roles') or {}).items()})
    d['intent'] = dict(summary=str(A.get('intent') or ''), rules=[str(x) for x in A.get('rules') or []])
    d['compare'] = [[str(x) for x in r][:3] for r in A.get('compare') or [] if len(r) >= 3]
    d['proposals'] = [str(x) for x in A.get('proposals') or []]
    for a in A.get('ambiguities') or []:
        ls = [n for n in to_lines(a.get('lines')) if 1 <= n <= len(p.lines)]
        if ls:
            d['ambig'].append(dict(lines=ls, what=str(a.get('what') or ''), why=str(a.get('why') or ''), ask=str(a.get('ask') or '현업')))
    nd = {str(k).upper(): str(v) for k, v in (A.get('node_desc') or {}).items()}
    for n in d['nodes']:
        key = n['asis'] if n['asis'] not in ('-', None) else ('(메인라인)' if n['no'] == '2' else None)
        if key and nd.get(key):
            n['desc'] = re.sub(r'\s*--\s*', ' ', nd[key]).strip()[:60]
    # 파라메터 방향과 업무명
    biz = {str(k).upper(): re.sub(r'[.,:;()\[\]]', ' ', str(v)).strip()[:14] for k, v in (A.get('biz_names') or {}).items()}
    pdir = {str(k).upper(): str(v).upper() for k, v in (A.get('param_dir') or {}).items()}
    allp = d['params']['input'] + d['params']['output']
    d['params']['input'] = [r for r in allp if pdir.get(r['asis'], 'INPUT' if r in d['params']['input'] else 'OUTPUT') == 'INPUT']
    d['params']['output'] = [r for r in allp if r not in d['params']['input']]
    for r in allp + d['vars']:
        if biz.get(r.get('asis') or ''):
            r['biz'] = biz[r['asis']]
    # ------------------------------------------------------------ B 단계 : 노드별
    nodes_ok = {n['no']: n['name'] for n in d['nodes']}
    by_name = {}
    for nm in p.sub_order:
        by_name[nm] = p.subs[nm]
    done_sqlids = set()
    n_llm = n_back = 0
    # 메인라인(2)은 맨 나중에 묻는다 : 키 목록처럼 다른 노드의 SQLID 로 흡수되는 줄이 메인라인에 있다
    for node in sorted(d['nodes'], key=lambda n: n['no'] == '2'):
        if node['no'] == '1':
            continue
        if node['no'] == '2':
            routines = [p.main]
        elif node['asis'] in by_name:
            routines = [by_name[node['asis']]]
        else:
            continue
        for mname, into in merge.items():
            host = off.nodeno.get(into, ('2', '@MAIN'))[0] if into else '2'
            if host == node['no']:
                routines.append(by_name[mname])
        ranges = [(r.begin, r.end) for r in routines if r.stmts]
        need = [n for r in routines for s in r.stmts for n in s.lines]
        if not need:
            continue
        decl = {r['name'] for r in d['params']['input'] + d['params']['output']} | {v['name'] for v in d['vars']}
        source = '\n\n'.join(('# %s\n' % r.name) + src_text(p, r.begin, r.end) for r in routines if r.stmts)
        context = '[이름 대응표]  AS-IS -> TO-BE\n' + name_table(facts, ranges) + '\n\n' + ftext
        feedback, best = '', None
        for rnd in range(cfg.rounds + 1):
            tag = 'B_%s%s' % (node['no'].replace('.', '_'), ('_r%d' % rnd) if rnd else '')
            try:
                js = cl.ask(tag, system, prompts.STAGE_B.format(
                    pgm=p.pgm, no=node['no'], name=node['name'], desc=node['desc'],
                    nodes=', '.join('%s %s' % kv for kv in nodes_ok.items()), decls=', '.join(sorted(decl)),
                    sqlids=', '.join(sorted(done_sqlids)) or '없음', context=context, source=source, feedback=feedback))
            except Exception as e:
                log('      노드 %s 응답 실패 : %s' % (node['no'], e))
                break
            body, ledger, issues, problems = node_from_json(js, node, exec_set, 1000 * (d['nodes'].index(node) + 1))
            nv = []
            for v in js.get('new_vars') or []:
                nm = str(v.get('name') or '').upper()
                if not re.match(r'^[A-Z][A-Z0-9_]*$', nm) or nm in decl:
                    continue
                kw = 'num' if str(v.get('kw')) == 'num' else 'str'
                init = str(v.get('init') if v.get('init') is not None else ('0' if kw == 'num' else 'NULL'))
                if kw == 'num' and not re.match(r'^-?(?:0|[1-9]\d*)(?:\.\d+)?$', init):
                    init = '0'
                asis = (str(v.get('asis')).upper() if v.get('asis') else None)
                line = to_lines(v.get('line'))
                if asis and not line:
                    asis = None
                nv.append(dict(kw=kw, name=nm, init=init if kw == 'num' else 'NULL', biz=re.sub(r'[.,:;()\[\]]', ' ', str(v.get('biz') or nm)).strip()[:14],
                               asis=asis, line=line[0] if line else None, why=str(v.get('why') or '새 작업 변수')[:18]))
            decl2 = decl | {v['name'] for v in nv}
            problems += lint_node(node, body, ledger, need, exec_set, decl2, nodes_ok, facts, done_sqlids)
            for h in js.get('head') or []:
                if any(b in str(h) for b in TEXT_BAD):
                    problems.append('head 에 쓰면 안 되는 낱말이나 기호가 있다')
            cand = (len(problems), js, body, ledger, issues, nv)
            if best is None or cand[0] < best[0]:
                best = cand
            if not problems:
                break
            log('      노드 %s : 기계 점검 %d 건, 다시 묻는다(%d/%d)' % (node['no'], len(problems), rnd + 1, cfg.rounds))
            feedback = '\n\n[앞선 답의 기계 점검 결과. 아래를 전부 고쳐 JSON 전체를 다시 내라]\n' + '\n'.join('- ' + x for x in problems) \
                       + '\n\n[앞선 답]\n' + json.dumps(js, ensure_ascii=False)[:30000]
        if best is None or best[0] > 0:
            n_back += 1
            log('      노드 %s : 점검을 통과한 답을 얻지 못해 규칙 기반 결과(보류 포함)를 쓴다' % node['no'])
            continue
        _, js, body, ledger, issues, nv = best
        n_llm += 1
        d['issues'] = [i for i in d['issues'] if i.get('node') != node['no']] + issues
        for n in need:
            d['ledger'][n] = ledger[n]
        node['body'] = body
        node['head'] = [str(h) for h in (js.get('head') or [])][:3] or node['head']
        d['vars'] += nv
        d['memo'][node['no']] = [str(x) for x in js.get('memo') or []]
        for it in body:
            if it['t'] == 'sql':
                done_sqlids.add(it['sqlid'])
        d.setdefault('_risk', [])
        for r in js.get('risk') or []:
            ls = [n for n in to_lines(r.get('lines')) if n in exec_set]
            if str(r.get('type')) in ('조건', '계산', '반복', '대입', '파일') and ls:
                d['_risk'].append(dict(type=str(r['type']), lines=ls, tobe=str(r.get('tobe') or ''), why=str(r.get('why') or '')))
    # 고위험 구문 대조표 : LLM 이 낸 행을 앞세우고 빈 유형은 규칙 기반 행으로 채운다
    risk = d.pop('_risk', [])
    kinds = {r['type'] for r in risk}
    d['risk'] = risk + [r for r in d['risk'] if r['type'] not in kinds]
    d['branches'] = [(r['lines'], r['tobe']) for r in d['risk'] if r['type'] == '조건' and r['lines']] or d['branches']
    # ------------------------------------------------------------ C 단계 : 재역변환
    from .pipeline import renumber_issues
    renumber_issues(d)
    if n_llm:
        spec = '\n'.join(t for t, _ in render_spec.spec_lines(d, facts))
        try:
            C = cl.ask('C_backtrans', system, prompts.STAGE_C.format(spec=spec, source=src_text(p, 1, len(p.lines))))
            rows = [dict(item=str(r.get('item')), asis=str(r.get('asis')), tobe=str(r.get('tobe')), result=str(r.get('result')))
                    for r in C.get('rows') or []]
            if len(rows) >= 5:
                d['backtrans'] = rows
                d['mismatch'] = max(int(C.get('mismatch') or 0), sum(1 for r in rows if r['result'] == '불일치'))
                d['mismatch_detail'] = [str(x) for x in C.get('detail') or []]
                d['backtrans_note'] = '사양서만 따로 읽혀 동작을 되살리게 한 뒤 원본과 맞댄 결과다. 보류 구간은 대조 대상이 아니다.'
            else:
                d['mismatch'] = 1
                d['mismatch_detail'] = ['재역변환 응답이 다섯 항목을 채우지 못했다']
        except Exception as e:
            d['mismatch'] = 1
            d['mismatch_detail'] = ['재역변환 단계를 마치지 못했다 : %s' % e]
    mode = 'LLM 병용 (%s). 호출 %d 회, LLM 이 쓴 노드 %d 개, 규칙 기반으로 되돌린 노드 %d 개' % (cfg.model or cfg.provider, cl.calls, n_llm, n_back)
    log('      ' + mode)
    return d, mode
