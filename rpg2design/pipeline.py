# -*- coding: utf-8 -*-
"""전체 흐름 : 입력 확인 -> 사실 추출 -> 설계 생성(규칙 기반, 필요하면 LLM) -> 산출 -> 내장 검증 -> 출력 차단."""
import datetime
import os
import re
import shutil
import tempfile

from . import ddsparse, offline, render_analysis, render_spec, rpgparse, verify, __version__
from .core import Facts, TEXT_BAD, lref
from .mapping import Mapping


class Options(object):
    def __init__(self, **kw):
        self.src = kw.get('src')
        self.dds = kw.get('dds') or []
        self.maps = kw.get('maps') or []
        self.out = kw.get('out') or '.'
        self.version = kw.get('version') or '1.0'
        self.prefix = kw.get('prefix') if kw.get('prefix') is not None else 'KCTC_NGERP'
        self.title = kw.get('title') or ''
        self.llm = kw.get('llm')              # llm.Config 또는 None
        self.rules = kw.get('rules') or []    # LLM 에 덧붙일 규약 문서
        self.names = kw.get('names')          # AS-IS=TO-BE 이름 지정 파일
        self.keep_work = kw.get('keep_work', False)
        self.log = kw.get('log') or print


class Result(object):
    def __init__(self):
        self.ok = False
        self.pgm = ''
        self.files = []
        self.report = ''
        self.fails = []
        self.issues = 0
        self.exec_lines = 0
        self.mode = ''


def _auto_ambig(d, facts):
    """해석 없이도 드러나는 확인 대상을 「모호한 부분」에 올린다."""
    p = facts.p
    first = p.exec_lines[:1]
    out = []
    for f in facts.files:
        if f['tkind'] == '매핑 없음' or 'PF/LF 정의 미확보' in f['note'] or '정의 미확보' in f['note']:
            out.append(dict(lines=[f['line']], what='파일 %s 의 정의 또는 매핑을 받지 못했다.' % f['name'],
                            why='%s. 이 파일의 항목은 길이와 새 이름을 확정하지 못한다.' % f['note'], ask='DA'))
        elif f['tkind'] == '삭제':
            out.append(dict(lines=[f['line']], what='파일 %s 의 테이블 %s 는 매핑문서에서 삭제로 표시되어 있다.' % (f['name'], f['table']),
                            why='대체 테이블이 무엇인지 매핑문서만으로는 정해지지 않는다.', ask='DA'))
    for mod, no, pl, parms in p.calls_ext:
        out.append(dict(lines=[no], what='모호한 부분: %s 인터페이스 미확인.' % mod,
                        why='매개변수 이름과 주고받는 방향은 그 모듈의 원본 정의가 있어야 한다.', ask='모듈 소유자'))
    for asis, tobe, kind, col in facts.namer.notes:
        if kind.startswith('X') and col is not None:
            ln = [s.no for s in p.stmts if re.search(r'\b%s\b' % re.escape(asis), s.raw.upper())][:1]
            out.append(dict(lines=ln or first, what='항목 %s 는 매핑문서에서 삭제된 컬럼 %s.%s 이다.' % (asis, col.table, col.bcol),
                            why='대체 정의 : %s' % (col.bdef or '적혀 있지 않다'), ask='DA'))
    for a, ln in p.entry:
        info = facts.finfo(a)
        if info and info[1] is None and info[0] >= 100:
            out.append(dict(lines=[ln], what='진입 매개변수 %s 는 %d 자 문자 묶음이다.' % (a, info[0]),
                            why='여러 항목을 이어 붙인 자리라면 항목별 매개변수로 나눠야 하는데 나누는 자리가 원문만으로 정해지지 않는다.',
                            ask='설계자'))
    if d['mode'] == 'offline':
        out.append(dict(lines=first, what='업무 의도와 서브루틴별 역할을 적지 않았다.',
                        why='규칙 기반 실행은 문장 단위 사실만 옮긴다. 업무 뜻은 원문만으로 정해지지 않는다.', ask='현업'))
    d['ambig'] = d['ambig'] + [a for a in out if a['lines']]


def _text_scan(d):
    """새로 쓴 글에 금지 낱말이 있는지."""
    texts = [d['name'], d['overview'].get('summary', ''), d['intent'].get('summary', '')] + list(d['intent'].get('rules', []))
    texts += [x for a in d['ambig'] for x in (a['what'], a.get('why', ''))]
    texts += [x for c in d['compare'] for x in c] + list(d['proposals'])
    texts += [t for v in d['memo'].values() for t in v] + [r['why'] for r in d['risk']] + [r['tobe'] for r in d['risk']]
    for n in d['nodes']:
        texts += [n['desc']] + list(n['head'])
        for it in n['body']:
            if it.get('t') == 'code':
                texts.append(it.get('cmt') or '')
            elif it.get('t') == 'sql':
                texts += [it.get('what', '')] + [r.get('cmt') or '' for r in it['rows']]
            elif it.get('t') == 'cmt':
                texts.append(it['text'])
    hits = sorted({b for t in texts for b in TEXT_BAD if b in (t or '')})
    return hits


def renumber_issues(d):
    """보류 이슈 번호를 노드와 라인 순서로 다시 매기고 본문과 원장을 맞춘다."""
    def key(i):
        return ([int(x) for x in str(i.get('node', '9')).split('.') if x.isdigit()] or [9], min(i['lines'] or [0]))
    old = sorted(d['issues'], key=key)
    remap = {}
    for k, i in enumerate(old, 1):
        remap[i['no']] = k
        i['no'] = k
    d['issues'] = old
    for n in d['nodes']:
        for it in n['body']:
            if it.get('t') == 'hold':
                it['issue'] = remap.get(it['issue'], it['issue'])
    for ln, v in list(d['ledger'].items()):
        m = re.match(r'^이슈 #(\d+)$', v[1])
        if v[0] == '보류' and m:
            d['ledger'][ln] = (v[0], '이슈 #%d' % remap.get(int(m.group(1)), int(m.group(1))), v[2])


def run(o):
    log = o.log
    res = Result()
    stamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    rep = ['rpg2design %s   %s' % (__version__, stamp), '']
    # ------------------------------------------------------------ Gate 0 입력 확인
    log('[1/6] 입력 확인')
    if not o.src or not os.path.isfile(o.src):
        raise ValueError('RPG 소스 파일을 찾지 못했다 : %s' % o.src)
    if not o.maps:
        raise ValueError('매핑 파일(xlsx)이 필요하다. 매핑 없이는 테이블과 컬럼 이름을 쓸 수 없다.')
    for m in o.maps:
        if not os.path.isfile(m):
            raise ValueError('매핑 파일을 찾지 못했다 : %s' % m)
    p = rpgparse.parse(o.src)
    if o.title:
        p.title = o.title
    if not p.exec_lines:
        raise ValueError('C 스펙 실행행이 0 행이다. 고정서식 RPG 소스인지 확인한다 : %s' % o.src)
    res.pgm, res.exec_lines = p.pgm, len(p.exec_lines)
    log('      %s : RPG %s, 물리 %d 줄, C-스펙 실행행 %d 행, 서브루틴 %d 개, 문자 집합 %s'
        % (p.pgm, p.fmt, len(p.lines), len(p.exec_lines), len(p.sub_order), p.encoding))
    dds = ddsparse.load_dir(o.dds)
    log('      PF/LF 색인 %d 개' % len(dds.index))
    mapping = Mapping.load(o.maps, log=lambda s: log('      ' + s))
    names = {}
    if o.names:
        for ln in rpgparse.read_text(o.names)[0].splitlines():
            if '=' in ln and not ln.strip().startswith('#'):
                a, b = ln.split('=', 1)
                names[a.strip().upper()] = b.strip().upper()
    facts = Facts(p, dds, mapping, names=names)
    log('      읽은 PF/LF 정의 %d 개 : %s' % (len(dds), ', '.join(sorted(dds))[:120]))
    for f in facts.files:
        log('      파일 %-10s -> %s %s' % (f['name'], ('%s.%s' % (f['owner'], f['table'])) if f['table'] != '-' else '(매핑 없음)',
                                         '' if f['note'] in ('-', '') else '[' + f['note'] + ']'))
    # ------------------------------------------------------------ 설계 생성
    log('[2/6] 설계 생성')
    mode_text = '규칙 기반(오프라인). 뜻이 정해지는 문장만 옮기고 나머지는 보류로 남겼다'
    design = None
    if o.llm is not None:
        from . import llm
        design, mode_text = llm.generate(facts, o.llm, o.rules, log)
    if design is None:
        design = offline.Offline(facts).build()
    res.mode = design['mode']
    _auto_ambig(design, facts)
    renumber_issues(design)
    res.issues = len(design['issues'])
    log('      노드 %d 개, 보류 이슈 %d 건, 모호한 부분 %d 건' % (len(design['nodes']), res.issues, len(design['ambig'])))

    work = tempfile.mkdtemp(prefix='rpg2design_')
    try:
        base1 = '%s프로그램사양서_%s_v%s' % ((o.prefix + '_') if o.prefix else '', p.pgm, o.version)
        f1_docx = os.path.join(work, base1 + '.docx')
        f1_txt = os.path.join(work, base1 + '.txt')
        f2_docx = os.path.join(work, '%s_분석서.docx' % p.pgm)
        src_utf8 = os.path.join(work, os.path.basename(o.src))
        with open(src_utf8, 'w', encoding='utf-8', newline='\n') as f:
            f.write('\n'.join(p.lines))
        # -------------------------------------------------------- 파일1
        log('[3/6] 프로그램사양서 작성')
        lines = render_spec.spec_lines(design, facts, o.version)
        render_spec.save_docx(lines, f1_docx, '%s 프로그램사양서' % p.pgm)
        texts = [t for t, _ in lines]
        v_spec = verify.verify_spec(texts, set(p.exec_lines), len(p.lines))
        v_map1 = verify.verify_mapping(f1_docx, mapping)
        bad_text = _text_scan(design)

        def has_fail(L, *keys):
            return any(ln.startswith('  FAIL') and any(k in ln for k in keys) for ln in L.lines)

        def st(bad, na=False):
            return '해당없음' if na else ('실패' if bad else '통과')

        led = design['ledger']
        cov_bad = set(p.exec_lines) - set(led) or any(v[0] not in ('이관', '흡수', '사장', '보류', '무관') for v in led.values())
        has_sql = any(it.get('t') == 'sql' for n in design['nodes'] for it in n['body'])
        has_calc = any(r['type'] == '계산' and r['lines'] for r in design['risk'])
        risk_kinds = {r['type'] for r in design['risk']}

        def gates(final):
            hold = ' (확정 구간. 보류 %d건은 차단 이슈에 있다)' % res.issues if res.issues else ''
            return [
                ('Gate 1 식별자', '사용집합 - 선언집합 = 공집합', st(has_fail(v_spec, 'D-1', 'D-5', 'D-6')) + hold),
                ('Gate 1 SQL 정합', '바인드변수와 쿼리ID.컬럼 전부 실재', st(has_fail(v_spec, 'D-2', 'D-3', 'D-4', 'D-7'), not has_sql)),
                ('Gate 2 외부 모듈', '파라미터 1:1, 지어낸 이름 0건',
                 '해당없음' if not p.calls_ext else ('통과 (호출 %d 곳. 인터페이스를 받지 못한 곳은 보류)' % len(p.calls_ext))),
                ('Gate 2 테이블과 컬럼', '매핑 1:1, Drop 컬럼 사용 0건, 스키마 접두 부착', st(v_map1.fail, not has_sql)),
                ('Gate 3-A 수치', '반올림 함수 0건, 버리는 소수 자리를 식에 명시', st(has_fail(v_spec, 'ROUND'), not has_calc and not has_sql)),
                ('Gate 3-C 버퍼', '100 자 이상 이어 붙인 자리는 항목별 변수로 분해',
                 '해당없음' if not any('문자 묶음' in a['what'] for a in design['ambig']) else '보류 (모호한 부분에 올렸다)'),
                ('Gate 3-E NULL', '공백과 0, NULL 구분. 값 유무 판정은 TRIM(NVL()) 표준형', st(has_fail(v_spec, '공백 리터럴', 'IS NULL', 'NULL 0건'))),
                ('Gate 4 무생략', '대체 표현 0건, SQL 전문 전개', st(has_fail(v_spec, '금지 토큰', 'SQL 전문', '플레이스홀더') or bool(bad_text))),
                ('Rule 5', '3단계 노드와 4단계 섹션 1:1', st(has_fail(v_spec, '구조도 노드집합', 'EXEC 대상'))),
                ('Rule 6', '노드번호 목록 = 섹션번호 목록, 불일치 0건', st(has_fail(v_spec, '구조도 노드집합'))),
                ('Gate 7-A 라인 커버리지', '원본 C-스펙 실행행 %d 행 전수 등재, 처리구분 5종 이내' % len(p.exec_lines), st(cov_bad)),
                ('Gate 7-B 역추적 앵커', '노드 섹션, 쿼리ID, 조건, 계산, 호출 앵커 누락 0건, 팬텀 앵커 0건', st(has_fail(v_spec, '앵커'))),
                ('Gate 7-C 고위험 구문', '조건, 계산, 반복, 대입순서, 파일I/O 5종 원문 대조표',
                 st(not {'조건', '계산', '반복', '대입', '파일'} <= risk_kinds)),
                ('Gate 7-D 재역변환', '입출력, 분기, 경계값, 갱신 대상행, 오류 경로 대조. 어긋남 0건', st(design['mismatch'] != 0)),
                ('Gate 7-E 모호 원문', '추론 어휘 0건, 모호 항목마다 원문 인용과 확인 대상', st(bool(bad_text))),
                ('Gate 7-F 출력 차단', '내장 검증기 전부 종료코드 0', st(final)),
            ]

        # -------------------------------------------------------- 파일2 + 검증
        log('[4/6] 분석서 작성')
        pre_fail = bool(v_spec.fail or v_map1.fail or bad_text or cov_bad or design['mismatch'])
        mnames = [os.path.basename(m) for m in o.maps]
        render_analysis.build(design, facts, gates(pre_fail), f2_docx, os.path.basename(o.src), mnames, mode_text)
        log('[5/6] 내장 검증기 실행')
        f2_text = _doc_text(f2_docx)
        v_spec = verify.verify_spec(texts, set(p.exec_lines), len(p.lines), f2_text)
        v_docx = verify.verify_docx(f2_docx)
        v_map2 = verify.verify_mapping(f2_docx, mapping)
        v_trace = verify.verify_trace(f2_docx, [src_utf8])
        logs = [('verify_docx (분석서)', v_docx), ('verify_mapping (분석서)', v_map2), ('verify_mapping (사양서)', v_map1),
                ('verify_trace (분석서 + 원본)', v_trace), ('verify_spec (사양서)', v_spec)]
        fails = [(nm, L.fail) for nm, L in logs if L.fail]
        if bad_text:
            fails.append(('새로 쓴 글의 금지 낱말 %s' % bad_text, len(bad_text)))
        over = render_spec.save_txt(lines, f1_txt)
        if fails and not pre_fail:
            # 선언표가 통과로 찍힌 채 검증기가 떨어졌다 : 선언표를 고쳐 다시 만든다(통과로 적힌 문서를 남기지 않는다)
            render_analysis.build(design, facts, gates(True), f2_docx, os.path.basename(o.src), mnames, mode_text)
        for nm, L in logs:
            log('      %-30s 종료코드 %d%s' % (nm, 1 if L.fail else 0, ('  (FAIL %d)' % L.fail) if L.fail else ''))
        # -------------------------------------------------------- 출력 차단
        log('[6/6] 출력')
        res.ok = not fails
        res.fails = fails
        out = o.out if res.ok else os.path.join(o.out, '_미통과')
        os.makedirs(out, exist_ok=True)
        rep += ['프로그램 : %s  %s' % (p.pgm, design['name']), '원본 소스 : %s' % o.src,
                '매핑 : %s' % ', '.join(o.maps), 'PF/LF : %s' % (', '.join(sorted(dds)) or '없음'),
                '작성 방식 : %s' % mode_text,
                'C-스펙 실행행 : %d   노드 : %d   보류 이슈 : %d   모호한 부분 : %d'
                % (len(p.exec_lines), len(design['nodes']), res.issues, len(design['ambig'])),
                '판정 : %s' % ('전 검증기 종료코드 0. 전달 가능' if res.ok else '검증 미통과. 전달 금지'), '']
        if facts.quote_cut:
            rep.append('원문 인용에서 줄 끝 주석을 뺀 줄 : %s' % lref(sorted(facts.quote_cut)))
        for w in p.warnings:
            rep.append('주의 : ' + w)
        for i in design['issues']:
            rep.append('보류 #%d [%s] %s : %s' % (i['no'], i.get('node', '-'), lref(i['lines']), i['title']))
        rep.append('')
        for nm, L in logs:
            rep.append(L.text())
        for src_path in (f1_txt, f2_docx):
            dst = os.path.join(out, os.path.basename(src_path))
            shutil.copyfile(src_path, dst)
            res.files.append(dst)
        res.report = os.path.join(out, '%s_검증기록.txt' % p.pgm)
        with open(res.report, 'w', encoding='utf-8-sig', newline='\r\n') as f:
            f.write('\n'.join(rep) + '\n')
        if o.keep_work:
            shutil.copyfile(f1_docx, os.path.join(out, os.path.basename(f1_docx)))
        for f in res.files:
            log('      %s' % f)
        log('      %s' % res.report)
        if res.ok:
            log('완료 : 전 검증기 종료코드 0' + (', 부분 확정본(보류 %d건)' % res.issues if res.issues else ''))
        else:
            log('차단 : 검증 미통과 %s. 산출물은 _미통과 폴더에만 두었다.' % ', '.join('%s %d건' % f for f in fails))
        return res
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _doc_text(path):
    from docx import Document
    d = Document(path)
    L = [p.text for p in d.paragraphs]
    for t in d.tables:
        ncol = len(t.columns)
        cells = t._cells
        for i in range(0, len(cells), ncol):
            L.append('\t'.join(c.text for c in cells[i:i + ncol]))
    return '\n'.join(L)
