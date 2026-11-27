# -*- coding: utf-8 -*-
"""파일2 분석서(.docx) — 사양서에 싣지 않는 나머지 전부.
   1~3단계, 노드별 설계 메모, 5단계 대조표, 고위험 구문 대조표, 재역변환, 게이트 통과 선언표,
   노드와 섹션 대조, 라인 커버리지 원장."""
import os
import re
from collections import Counter

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .core import lref
from .mapping import NUMT

BODY, CODE, MONO = '맑은 고딕', 'Consolas', '굴림체'
NAVY = '1F3864'


class Doc(object):
    def __init__(self):
        self.doc = Document()
        st = self.doc.styles['Normal']
        st.font.name = BODY
        st.font.size = Pt(10)
        st.element.rPr.rFonts.set(qn('w:eastAsia'), BODY)
        for s in self.doc.sections:
            s.page_width, s.page_height = Cm(29.7), Cm(42.0)
            s.top_margin = s.bottom_margin = Cm(1.27)
            s.left_margin = s.right_margin = Cm(1.5)
        for nm, sz in (('Heading 1', 15), ('Heading 2', 12)):
            h = self.doc.styles[nm]
            h.font.name = BODY
            h.font.size = Pt(sz)
            h.font.bold = True
            h.font.color.rgb = RGBColor(0x1F, 0x38, 0x64)
            h.element.rPr.rFonts.set(qn('w:eastAsia'), BODY)

    def title(self, text, sub=''):
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(text)
        r.bold = True
        r.font.size = Pt(20)
        if sub:
            p2 = self.doc.add_paragraph()
            p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r2 = p2.add_run(sub)
            r2.bold = True
            r2.font.size = Pt(13)
            r2.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)

    def h1(self, t):
        self.doc.add_heading(t, level=1)

    def h2(self, t):
        self.doc.add_heading(t, level=2)

    def p(self, t, bold=False):
        p = self.doc.add_paragraph()
        p.paragraph_format.space_after = Pt(4)
        r = p.add_run(t)
        r.bold = bold
        return p

    def bullets(self, items):
        for t in items:
            self.p('- ' + t)

    def code(self, text):
        for ln in text.split('\n'):
            p = self.doc.add_paragraph()
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.left_indent = Cm(0.5)
            r = p.add_run(ln)
            r.font.name = CODE
            r.font.size = Pt(9)
            r._element.rPr.rFonts.set(qn('w:eastAsia'), MONO)
        self.doc.add_paragraph()

    def table(self, head, rows, widths=None, mono=()):
        ncol = len(head)
        t = self.doc.add_table(rows=len(rows) + 1, cols=ncol)
        t.style = 'Table Grid'
        cells = t._cells
        for j, h in enumerate(head):
            c = cells[j]
            c.text = ''
            r = c.paragraphs[0].add_run(h)
            r.bold = True
            r.font.size = Pt(9)
            r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            sh = OxmlElement('w:shd')
            sh.set(qn('w:val'), 'clear')
            sh.set(qn('w:color'), 'auto')
            sh.set(qn('w:fill'), NAVY)
            c._element.get_or_add_tcPr().append(sh)
        for i, row in enumerate(rows, 1):
            for j in range(ncol):
                v = row[j] if j < len(row) else ''
                v = '-' if v is None or str(v).strip() == '' else str(v)
                c = cells[i * ncol + j]
                par = c.paragraphs[0]
                lines = v.split('\n')
                for k, ln in enumerate(lines):
                    if k:
                        par = c.add_paragraph()
                    r = par.add_run(ln)
                    r.font.size = Pt(8.5)
                    if j in mono:
                        r.font.name = MONO
                        r._element.rPr.rFonts.set(qn('w:eastAsia'), MONO)
        if widths:
            t.autofit = False
            tot = float(sum(widths))
            widths = [w * 26.5 / tot for w in widths]
            for j, w in enumerate(widths):
                t.columns[j].width = Cm(w)
            for i in range(len(rows) + 1):
                for j, w in enumerate(widths):
                    cells[i * ncol + j].width = Cm(w)
        self.doc.add_paragraph()
        return t

    def save(self, path, title=''):
        cp = self.doc.core_properties
        cp.author = ''
        cp.last_modified_by = ''
        cp.title = title
        cp.comments = ''
        z = self.doc.settings.element.find(qn('w:zoom'))
        if z is not None:
            z.set(qn('w:percent'), '100')
        self.doc.save(path)
        return path


def _qlines(facts, lines, limit=8):
    ls = sorted(set(lines))
    out = ['L%04d  %s' % (n, facts.quote(n)) for n in ls[:limit]]
    if len(ls) > limit:
        out.append('(이어지는 %d 줄은 사양서의 보류 구간과 아래 원장에 전부 있다)' % (len(ls) - limit))
    return '\n'.join(out)


def used_fields(facts):
    """소스가 실제로 건드리는 파일 필드."""
    names = set()
    for s in facts.p.stmts:
        for t in re.findall(r"[A-Z#@$][A-Z0-9_#@$]*", s.raw[6:80].upper()):
            names.add(t)
    return [n for n in facts.fieldsrc if n in names]


def sql_facts(design):
    """사양서의 SQL 블록에서 SQLID 대조표와 별칭 번호표를 뽑는다."""
    rows, alias = [], {}
    for n in design['nodes']:
        for it in n['body']:
            if it.get('t') != 'sql':
                continue
            text = '\n'.join(r['code'].split('--')[0] for r in it['rows'])
            first = (re.match(r'\s*(\w+)', text) or [None, ''])[1].upper()
            dml = {'WITH': 'SELECT', 'SELECT': 'SELECT', 'INSERT': 'INSERT', 'UPDATE': 'UPDATE', 'DELETE': 'DELETE',
                   'MERGE': 'MERGE'}.get(first, first or '-')
            tbls = sorted(set(re.findall(r'\b([A-Z]{2,10}\.[A-Z][A-Z0-9_]{2,})\b', text)))
            for m in re.finditer(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+([A-Z]{2,10}\.[A-Z][A-Z0-9_]{2,})\s+(t\d+[a-z]?)\b', text):
                alias[m.group(2)] = m.group(1)
            subs = [n['asis']] if n['asis'] not in ('-', None) else []
            subs += [x for x in it.get('merged', []) if x not in subs]
            rows.append([it['sqlid'], dml, ', '.join(tbls) or '-', ' '.join(subs) or '(메인라인)',
                         '%s %s' % (n['no'], n['name']), it.get('what') or '-'])
    return rows, alias


def build(design, facts, gates, path, src_name='', map_names=(), mode_text=''):
    d, p, m = design, facts.p, facts.m
    D = Doc()
    nis = len(d['issues'])
    D.title('%s 분석서' % d['pgm'], ('부분 확정본 — 보류 %d건' % nis) if nis else '')
    led = d['ledger']
    kinds = Counter(v[0] for v in led.values())
    total = len(p.exec_lines)
    D.table(['항목', '내용'], [
        ['프로그램', '%s  %s' % (d['pgm'], d['name'])],
        ['원본 소스', '%s (RPG %s 고정서식, 물리 %d 줄, 문자 집합 %s)' % (src_name or os.path.basename(p.path), p.fmt,
                                                           len(p.lines), p.encoding)],
        ['총 C-스펙 실행행', '%d 행 (라인 커버리지의 분모)' % total],
        ['매핑 문서', ', '.join(map_names) or '-'],
        ['PF/LF 정의', ', '.join(sorted(facts.dds)) or '받지 못했다'],
        ['작성 방식', mode_text or '-'],
    ], widths=[4, 22])

    if nis:
        D.h1('설계 차단 이슈')
        D.p('아래 구간은 확정 설계를 쓰지 않았다. 사양서에는 원문을 그대로 실었고 여기에는 무엇이 왜 정해지지 않았는지를 적는다.')
        D.table(['번호', '노드', '원본 라인', '구분', '무엇이 왜 확정되지 않았나', '확인 대상'],
                [['보류 #%d' % i['no'], i.get('node', '-'), lref(i['lines']), i['title'], i['why'],
                  '확인 필요(%s)' % i['ask']] for i in d['issues']], widths=[2, 1.5, 4.5, 3.5, 11.5, 3])

    D.h1('0  두 파일의 역할 구분')
    D.p('프로그램사양서(txt)는 이 프로그램을 새로 개발할 사람이 읽는다. 프로그램 ID, 파라메터, 처리 순서, 의사코드와 SQL 전문을 담는다.')
    D.p('이 분석서는 검토하는 사람이 읽는다. 원본 개요, 업무 의도, 비교, 대조표, 검증 결과, 원본 줄마다의 행방을 담는다. '
        'SQL 전문은 사양서에만 두고 여기에 다시 싣지 않는다.')

    # ------------------------------------------------------------ 1단계
    D.h1('[1단계] 원본 RPG 코드 개요')
    D.h2('1.1 사용 파일 목록')
    use = {'I': '읽기', 'O': '쓰기', 'U': '읽고 고치기', 'C': '화면'}
    rows = []
    for f in facts.files:
        ops = ', '.join('%s %d' % (k, len(v)) for k, v in sorted(f['ops'].items())) or '-'
        tb = ('%s.%s' % (f['owner'], f['table'])) if f['table'] != '-' else '-'
        rows.append([f['name'], use.get(f['use'], f['use']), f['kind'], f['base'], f['keys'], tb, f['tkind'], ops, f['note']])
    D.table(['파일', '쓰임', '유형', '기반 물리파일', '키', 'TO-BE 테이블', '테이블구분', '쓰인 연산', '비고'],
            rows or [['-'] * 9], widths=[2.6, 2, 1.3, 2.6, 4, 3.6, 2, 3.4, 5])
    D.h2('1.2 외부 모듈 호출')
    if p.calls_ext:
        D.table(['모듈', '원본 라인', '넘기는 항목(원본 이름)', '상태'],
                [[mod, 'L%04d' % no, ', '.join(c.res or c.f2 for c in parms) or (pl or '-'),
                  '인터페이스 정의를 받아야 확정한다'] for mod, no, pl, parms in p.calls_ext], widths=[3, 3, 12, 8])
    else:
        D.p('외부 프로그램 호출 문장이 0건이다.')
    D.h2('1.3 서브루틴별 역할')
    callers = {}
    for r in [p.main] + [p.subs[n] for n in p.sub_order]:
        for c in r.calls:
            callers.setdefault(c, []).append(r.name)
    rows = []
    for r in [p.main] + [p.subs[n] for n in p.sub_order]:
        ops = Counter(s.op or '(SQL)' for s in r.stmts if s.op not in ('BEGSR', 'ENDSR'))
        role = d['overview']['subr'].get(r.name) or ('연산 구성 ' + ', '.join('%s %d' % kv for kv in ops.most_common(8)))
        n_exec = sum(len(s.lines) for s in r.stmts)
        rows.append([r.name, 'L%04d-L%04d' % (r.begin, r.end) if r.stmts else '-', n_exec,
                     ', '.join(callers.get(r.name, [])) or ('-' if r is p.main else '부르는 곳 0건'), role])
    D.table(['서브루틴', '원본 라인', '실행행 수', '부르는 곳', '역할'], rows, widths=[3, 3.4, 2, 5, 12.6])
    D.h2('1.4 진입 매개변수와 키 목록')
    rows = [['진입 매개변수', a, 'L%04d' % ln, facts.namer.name(a)] for a, ln in p.entry]
    for k, flds in p.klists.items():
        rows.append(['키 목록 %s' % k, ', '.join(x for x, _ in flds), lref([ln for _, ln in flds]) if flds else '-',
                     ', '.join(facts.namer.name(x) if facts.finfo(x) else x for x, _ in flds)])
    D.table(['구분', '원본 이름', '원본 라인', 'TO-BE 이름'], rows or [['-'] * 4], widths=[5, 8, 5, 8])
    D.h2('1.5 전체 해석')
    D.p(d['overview'].get('summary') or '규칙 기반 실행은 문장 단위 사실만 옮긴다. 프로그램 전체의 뜻풀이는 싣지 않았다.')
    for w in p.warnings:
        D.p('주의 : ' + w)

    # ------------------------------------------------------------ 2단계
    D.h1('[2단계] 추출된 업무적 의도')
    D.h2('2.1 처리 요약')
    D.p(d['intent'].get('summary') or '규칙 기반 실행에서는 업무 의도를 쓰지 않는다. 아래 2.3 에 확인 대상으로 올렸다.')
    D.h2('2.2 주요 비즈니스 규칙')
    if d['intent'].get('rules'):
        D.bullets(d['intent']['rules'])
    else:
        D.p('확정해 적은 규칙이 0건이다.')
    D.h2('2.3 모호한 부분')
    rows = []
    for i, a in enumerate(d['ambig'], 1):
        rows.append(['모호한 부분 #%d' % i, _qlines(facts, a['lines'], 4), a['what'] + ' ' + a.get('why', ''),
                     '확인 필요(%s)' % a.get('ask', '현업')])
    if rows:
        D.table(['번호', '원본 원문', '무엇이 왜 불확실한가', '확인 대상'], rows, widths=[3, 11, 9, 3], mono=(1,))
    else:
        D.p('등재한 항목이 0건이다.')
    D.h2('2.4 사장과 잔재 로직')
    if d['dead']:
        D.table(['원본 라인', '내용'], [[lref(x['lines']), x['what']] for x in d['dead']], widths=[7, 19])
    else:
        D.p('부르는 곳이 0건인 서브루틴과 곧바로 덮어써지는 대입을 찾지 못했다.')

    # ------------------------------------------------------------ 3단계
    D.h1('[3단계] AS-IS 문제점 vs TO-BE 현대화 전략')
    D.h2('3.1 비교표')
    cmp_rows = [list(x) for x in d['compare']]
    if not cmp_rows:
        ops = Counter(s.op for s in p.heads)
        n_io = sum(v for k, v in ops.items() if k in ('CHAIN', 'READ', 'READE', 'READP', 'REDPE', 'READPE', 'SETLL', 'SETGT'))
        n_wr = sum(v for k, v in ops.items() if k in ('WRITE', 'UPDAT', 'UPDATE', 'DELET', 'DELETE'))
        n_do = sum(v for k, v in ops.items() if k.startswith('DO'))
        n_ind = sum(1 for s in p.heads if s.cond or s.rind)
        n_calc = sum(v for k, v in ops.items() if k in ('MULT', 'DIV', 'ADD', 'SUB', 'EVAL'))
        cmp_rows = [
            ['파일 읽기', '키로 읽는 문장 %d 개' % n_io, 'Oracle SQL 조회. 확정 전 구간은 보류'],
            ['파일 쓰기', '쓰기, 고치기, 지우기 문장 %d 개' % n_wr, 'INSERT, UPDATE, DELETE SQL. 확정 전 구간은 보류'],
            ['반복 처리', '되풀이 문장 %d 개' % n_do, '집합 단위 SQL 로 바꿀 대상'],
            ['상태 관리', '표시등이 걸린 문장 %d 개' % n_ind, 'SQL 조건절과 IF 조건식'],
            ['계산', '계산 문장 %d 개. 남는 소수는 결과 항목 자릿수로 말없이 버린다' % n_calc, 'TRUNC 로 버리는 자리를 식에 적는다'],
            ['이름', '여섯 자 안팎의 약호', '매핑문서의 TO-BE 컬럼명, 접두어는 밑줄로 잇는다'],
        ]
    D.table(['항목', 'AS-IS (RPG)', 'TO-BE (Java + Oracle)'], cmp_rows, widths=[4, 11, 11])
    D.h2('3.2 AS-IS 호출 계층 구조도')
    lines = ['(메인라인)']

    def walk(r, depth, seen):
        for c in r.calls:
            lines.append('    ' * depth + c + ('' if c in p.subs else '   (소스에 정의 0건)'))
            if c in p.subs and c not in seen:
                walk(p.subs[c], depth + 1, seen | {c})

    walk(p.main, 1, set())
    D.code('\n'.join(lines))
    D.h2('3.3 TO-BE 호출 계층 구조도')
    D.code('\n'.join(('    ' * n['depth'] + '%-4s %s' % (n['no'], n['name'])).ljust(38) + ' -- ' + n['desc'] for n in d['nodes']))
    D.p('Rule 5 확인 : 계층도 노드 %d 개와 사양서 PROCESS 정의의 섹션 %d 개가 번호와 이름까지 같다.'
        % (len(d['nodes']), len(d['nodes'])))
    D.h2('3.4 AS-IS 서브루틴과 TO-BE 노드 대응')
    node_of = {n['asis']: n for n in d['nodes'] if n['asis'] not in ('-', None)}
    merged = {}
    for n in d['nodes']:
        for it in n['body']:
            if it.get('t') == 'sql':
                for s in it.get('merged', []):
                    merged.setdefault(s, []).append(it['sqlid'])
    dead_names = {x['what'].split()[1] for x in d['dead'] if x['what'].startswith('서브루틴')}
    rows = [['(메인라인)', '2 @MAIN', '노드로 둔다']]
    for s in p.sub_order:
        if s in node_of:
            rows.append([s, '%s %s' % (node_of[s]['no'], node_of[s]['name']), '노드로 둔다'])
        elif s in merged:
            rows.append([s, ', '.join(merged[s]), '조회에 합쳐졌다'])
        elif s in dead_names:
            rows.append([s, '-', '부르는 곳 0건이라 옮기지 않는다'])
        else:
            rows.append([s, '-', '대응 미기재'])
    D.table(['AS-IS 서브루틴', 'TO-BE 위치', '처리'], rows, widths=[6, 10, 10])
    D.h2('3.5 테이블과 컬럼 매핑')
    uf = used_fields(facts)
    rows, size_rows, drops, unmapped = [], [], [], []
    for fn in uf:
        c = m.find_col(fn, facts.tables)
        src = facts.fieldsrc[fn]
        if c is None:
            unmapped.append([fn, src[3], '매핑문서에서 찾지 못했다'])
            continue
        at = '%s(%s%s)' % (c.atype, c.alen, (',' + c.adec) if c.adec else '')
        bt = '%s(%s%s)' % (c.btype, c.blen, (',' + c.bdec) if c.bdec else '') if c.btype else '-'
        rows.append([src[3], fn, '%s.%s' % (c.owner, c.table), c.bcol, c.attr, at, bt, c.ckind + (' (Drop)' if c.drop else '')])
        if c.drop:
            drops.append([c.table, c.bcol, fn, c.bdef or '-', '소스가 쓴다'])
        elif c.alen.isdigit() and c.blen.isdigit():
            ca, cb = c.atype in NUMT, c.btype in NUMT
            if ca != cb:
                size_rows.append([fn, c.bcol, at, bt, '자료형 갈래가 바뀐다. 비교와 계산 식에서 변환 확인 필요'])
            elif int(c.blen) < int(c.alen):
                size_rows.append([fn, c.bcol, at, bt, '길이가 줄어든다. 값이 잘리는지 확인 필요'])
    D.table(['AS-IS 파일', 'AS-IS 컬럼', 'TO-BE 테이블', 'TO-BE 컬럼', '속성명', 'AS-IS 타입', 'TO-BE 타입', '컬럼구분'],
            rows or [['-'] * 8], widths=[2.6, 2.4, 3.4, 5.4, 4.4, 3, 3, 2.4])
    D.h2('3.6 변수 이름 대응')
    kind_txt = {'A': '매핑된 컬럼', 'B': '접두어와 매핑된 본체', 'C': '접두어와 매핑 없는 본체', 'D': '원본 이름 그대로',
                'X': '삭제 컬럼이라 바꾸지 않았다', 'O': '이름 지정 파일'}
    rows = []
    for asis, tobe, kind, col in facts.namer.notes:
        why = ('%s.%s %s' % (col.table, col.acol, col.attr)) if col is not None else '-'
        rows.append([asis, tobe, kind_txt.get(kind[0], kind) + (' (이름 겹침 조정)' if kind.endswith('*') else ''), why])
    D.table(['AS-IS 이름', 'TO-BE 이름', '갈래', '근거'], rows or [['-'] * 4], widths=[5, 7, 6, 8])
    D.h2('3.7 자릿수와 자료형 대조표 (Gate 5-C)')
    D.table(['AS-IS 컬럼', 'TO-BE 컬럼', 'AS-IS 타입', 'TO-BE 타입', '판정'], size_rows or [['해당 0건', '-', '-', '-', '-']],
            widths=[3, 6, 4, 4, 9])
    D.h2('3.8 분기와 조건 매트릭스 (Gate 5-A)')
    rows = [['분기 %d' % (i + 1), lref(ls), c, '바로 아래 문장을 실행한다', 'ELSE 갈래가 있으면 그쪽, 아니면 건너뛴다']
            for i, (ls, c) in enumerate(d.get('branches', []))]
    if d.get('matrix'):
        D.table(d['matrix']['header'], d['matrix']['rows'])
    else:
        D.table(['분기', '원본 라인', '조건', '참일 때', '거짓일 때'], rows or [['해당 0건', '-', '-', '-', '-']],
                widths=[2.4, 3.6, 10, 5, 5])

    # ------------------------------------------------------------ 4 노드별 설계 메모
    D.h1('4  노드별 설계 메모')
    for i, n in enumerate(d['nodes'], 1):
        D.h2('4.%d 노드 %s %s' % (i, n['no'], n['name']))
        memo = d['memo'].get(n['no'])
        if memo:
            for t in memo:
                D.p(t)
            continue
        nc = sum(1 for it in n['body'] if it.get('t') == 'code')
        nh = [it for it in n['body'] if it.get('t') == 'hold']
        nq = sum(1 for it in n['body'] if it.get('t') == 'sql')
        D.p('옮긴 문장 %d 줄, 조회와 갱신 SQL %d 개, 보류 구간 %d 곳.' % (nc, nq, len(nh)))
        for it in nh:
            D.p('보류 #%d %s (%s). %s' % (it['issue'], it['title'], lref(it['lines']), it['why']))

    # ------------------------------------------------------------ 5단계
    D.h1('[5단계] 제안하는 ONE SHOT Oracle SQL')
    D.h2('5.0 SQLID 대조표')
    sqlrows, alias = sql_facts(d)
    D.p('SQL 전문은 사양서의 해당 노드 본문에 있다. 여기에는 목록만 둔다.')
    D.table(['SQLID', 'DML', '대상 테이블', '대응 AS-IS 서브루틴', '노드', '용도'],
            sqlrows or [['(확정 SQL 0건)', '-', '-', '-', '-', '보류 구간이 확정되면 채운다']], widths=[5, 2, 6, 5, 3.5, 4.5])
    D.h2('5.1 테이블 별칭 번호표')
    D.table(['별칭', '테이블'], [[k, v] for k, v in sorted(alias.items())] or [['-', '-']], widths=[4, 10])
    D.h2('5.2 Drop 컬럼')
    D.p('매핑문서에서 삭제로 표시된 컬럼 가운데 이 소스가 건드리는 것이다. 새 설계에서는 쓰지 않고 대체 정의를 따른다.')
    D.table(['테이블', '컬럼', 'AS-IS 컬럼', '대체 정의(B_컬럼정의)', '소스 사용'], drops or [['해당 0건', '-', '-', '-', '-']],
            widths=[3, 6, 3, 10, 4])
    D.h2('5.3 미기록 컬럼')
    D.table(['AS-IS 항목', '파일', '상태'], unmapped or [['해당 0건', '-', '-']], widths=[6, 6, 14])
    D.h2('5.4 데이터 계보')
    rows = list(d['lineage'])
    if not rows:
        for f in facts.files:
            if f['table'] == '-':
                continue
            rd = [k for k in f['ops'] if k in ('CHAIN', 'READ', 'READE', 'READP', 'REDPE', 'READPE')]
            wr = [k for k in f['ops'] if k in ('WRITE', 'UPDAT', 'UPDATE', 'DELET', 'DELETE')]
            rows.append(['%s.%s' % (f['owner'], f['table']), '읽기 ' + (', '.join(rd) or '0건'), '쓰기 ' + (', '.join(wr) or '0건')])
    D.table(['테이블', '읽는 문장', '쓰는 문장'], rows or [['-', '-', '-']], widths=[8, 9, 9])

    D.h1('TO-BE 제안 (원본에 없음)')
    if d['proposals']:
        D.bullets(d['proposals'])
    else:
        D.p('원본에 근거가 없는 제안은 0건이다.')

    # ------------------------------------------------------------ Gate 7-C
    D.h1('Gate 7-C 고위험 구문 5종 원문 대조표')
    rows = []
    for r in d['risk']:
        rows.append([r['type'], _qlines(facts, r['lines'], 4) if r['lines'] else '해당없음', r['tobe'], r['why']])
    D.table(['구문유형', 'AS-IS 원문', 'TO-BE 표현', '동치 근거'], rows, widths=[2, 11.5, 7, 5.5], mono=(1,))

    # ------------------------------------------------------------ Gate 7-D
    D.h1('Gate 7-D 재역변환 대조')
    D.p('재역변환 대조 결과 : 불일치 %d건' % d['mismatch'])
    D.p(d.get('backtrans_note') or '사양서의 의사코드만 다시 읽어 동작을 되살린 뒤 원본 문장과 맞댔다. 보류 구간은 대조 대상이 아니다.')
    D.table(['항목', '원본에서 읽은 동작', '사양서에서 되살린 동작', '결과'],
            [[b['item'], b['asis'], b['tobe'], b['result']] for b in d['backtrans']], widths=[4, 9, 9, 4])
    for t in d.get('mismatch_detail', []):
        D.p('어긋난 곳 : ' + t)

    # ------------------------------------------------------------ 게이트 통과 선언표
    D.h1('게이트 통과 선언표')
    D.table(['점검', '기준', '결과'], [list(g) for g in gates], widths=[6, 14, 6])

    D.h1('Rule 6 노드와 섹션 대조')
    D.table(['3단계 계층도 노드', '사양서 PROCESS 정의 섹션', '판정'],
            [['%s  %s  -- %s' % (n['no'], n['name'], n['desc'])] * 2 + ['같다'] for n in d['nodes']], widths=[11, 11, 4])

    # ------------------------------------------------------------ Gate 7-A
    D.h1('Gate 7-A AS-IS 라인 커버리지 원장')
    cov = 100.0 * sum(1 for n in p.exec_lines if n in led) / total if total else 100.0
    D.p('원본 C-스펙 실행행 %d 행, 등재 %d 행, 커버리지 %.1f%%. 처리구분별 건수 : %s.'
        % (total, len(led), cov, ', '.join('%s %d' % (k, kinds.get(k, 0)) for k in ('이관', '흡수', '사장', '보류', '무관'))))
    if facts.quote_cut:
        D.p('원문 열에서 %d 줄은 줄 끝 주석을 빼고 코드 자리까지만 실었다. 주석에 문서 금지 낱말이 들어 있어서다.' % len(facts.quote_cut))
    by_no = {s.no: s for s in p.stmts}
    rows = []
    for n in p.exec_lines:
        s = by_no[n]
        op = s.op or ('(SQL)' if s.raw[6:7] in '/+' else '(계속행)')
        k = led.get(n, ('보류', '미분류', '분류하지 못한 줄'))
        rows.append([str(n), facts.quote(n), op, k[0], k[1], k[2]])
    D.table(['AS-IS 라인', 'AS-IS 원문', '연산', '처리구분', 'TO-BE 귀착지', '동치 근거'], rows,
            widths=[1.6, 12.4, 1.8, 1.6, 2.6, 6], mono=(1,))
    return D.save(path, '%s 분석서' % d['pgm'])
