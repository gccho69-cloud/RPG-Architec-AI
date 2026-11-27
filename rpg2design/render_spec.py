# -*- coding: utf-8 -*-
"""파일1 프로그램사양서 — 줄 목록을 만들고 A3 세로 굴림체 docx(검증용)와 txt(전달용)로 낸다.
   담는 것은 네 가지뿐이다 : 프로그램 ID 와 이름, 파라메터, PROCESS 순서, PROCESS 정의."""
import re

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .core import anchor, dw

FONT, SIZE = '굴림체', 10
RULE = '─' * 36
MAXW = 150
TYPE_COL, CMT_COL = 30, 52
COLS = (64, 80, 96, 112)


def wrap_code(code):
    """150 자를 넘는 실행부를 AND / OR / || 자리에서 다음 줄로 넘긴다(넘긴 줄은 한 단계 들여 쓴다)."""
    if dw(code) <= MAXW:
        return [code]
    ind = len(code) - len(code.lstrip())
    out, cur = [], code
    while dw(cur) > MAXW:
        cut, q = -1, False
        width = 0
        for i, ch in enumerate(cur):
            width += 2 if dw(ch) == 2 else 1
            if ch == "'":
                q = not q
            if width > MAXW - 2:
                break
            if not q and i > ind + 8:
                for sep in (' AND ', ' OR ', ' || '):
                    if cur.startswith(sep, i):
                        cut = i
        if cut < 0:
            break
        out.append(cur[:cut].rstrip())
        cur = ' ' * (ind + 4) + cur[cut:].lstrip()
    out.append(cur)
    return out


def put(code, cmt):
    """실행부 뒤에 '-- 주석' 을 4의 배수 자리에 세운다. 150 자를 넘기면 주석을 윗줄로 올린다."""
    code = code.rstrip()
    if not cmt:
        return wrap_code(code)
    w = dw(code)
    for c in COLS:
        if w + 2 <= c:
            line = code + ' ' * (c - w) + '-- ' + cmt
            if dw(line) <= MAXW:
                return [line]
            break
    ind = len(code) - len(code.lstrip())
    return wrap_cmt(cmt, ind) + wrap_code(code)


def wrap_cmt(text, ind, first='-- ', rest='--   '):
    """긴 주석을 화면 폭 기준으로 여러 줄로."""
    out, cur, pre = [], '', first
    limit = MAXW - ind - 6
    for word in text.split(' '):
        if cur and dw(cur) + 1 + dw(word) > limit:
            out.append(' ' * ind + pre + cur)
            cur, pre = word, rest
        else:
            cur = (cur + ' ' + word) if cur else word
    out.append(' ' * ind + pre + cur)
    return out


def pcol(name, sqltype, comment, indent=4):
    t = ' ' * indent + name
    tc = TYPE_COL if len(t) + 1 <= TYPE_COL else ((len(t) + 1 + 3) // 4) * 4
    t = t.ljust(tc) + sqltype
    cc = CMT_COL if len(t) + 1 <= CMT_COL else ((len(t) + 1 + 3) // 4) * 4
    return t.ljust(cc) + '-- ' + comment


def pcmt(row):
    if row.get('asis'):
        return '%s %s' % (row['biz'], anchor([row['line']], row['asis']))
    return '%s [AS-IS 대응 없음 - %s]' % (row['biz'], row.get('why') or '새 항목')


def sql_block(it):
    out = ['    ' + '-' * 26]
    out += put('    (쿼리ID    : %s' % it['sqlid'], '%s  %s' % (anchor(it['lines']), it.get('what', '')))
    out += ['     OUTPUTMAP : %s )' % it['sqlid'], '    ' + '-' * 26]
    if it.get('merged'):
        out.append('    -- 이 조회에 합쳐진 서브루틴 : ' + ' '.join(it['merged']))
    for r in it['rows']:
        cmt = r.get('cmt') or ''
        if r.get('lines'):
            cmt = (cmt + ' ' if cmt else '') + anchor(r['lines'])
        out += put('    ' + r['code'].rstrip(), cmt or None)
    return out


def spec_lines(d, facts, version='1.0'):
    """(텍스트, 굵게) 목록"""
    out = []
    add = lambda t='', b=False: out.append((t, b))
    add('◎ %s : %s' % (d['pgm'], d['name']), True)
    if d['issues']:
        add('   부분 확정본 - 보류 %d건 (분석서 맨 앞 설계 차단 이슈에 전부 올렸다)' % len(d['issues']))
    add()
    add()
    add('◎ 파라메터', True)
    add(' - INPUT :')
    for r in d['params']['input']:
        add(pcol(r['name'], r['type'], pcmt(r)))
    if not d['params']['input']:
        add('    (없음)')
    add(' - OUTPUT :')
    for r in d['params']['output']:
        add(pcol(r['name'], r['type'], pcmt(r)))
    if not d['params']['output']:
        add('    (없음)')
    lm = d['params'].get('listmap')
    if lm:
        head = ' - LISTMAP : ' + lm['name']
        add(head.ljust(CMT_COL) + '-- ' + pcmt(lm))
        for r in lm['members']:
            add(pcol(r['name'], r['type'], pcmt(r), indent=8))
    add()
    add(RULE, True)
    add('◎ PROCESS 순서', True)
    add(RULE, True)
    nodes = d['nodes']
    for i, n in enumerate(nodes):
        head = '    ' * n['depth'] + '%-4s %s' % (n['no'], n['name'])
        add('%-38s -- %s' % (head, n['desc']))
        if i != len(nodes) - 1 and nodes[i + 1]['depth'] == 0:
            add()
    add()
    add(RULE, True)
    add('◎ PROCESS 정의', True)
    add(RULE, True)
    add()
    for k, n in enumerate(nodes):
        if k:
            add()
            add()
        add('%s  %s  -- %s' % (n['no'], n['name'], n['desc']), True)
        add()
        for h in n['head'][:3]:
            for ln in wrap_cmt(h, 4):
                add(ln)
        add()
        body = []
        if n['no'] == '1' and d['vars']:
            w = max(22, max(len(v['name']) for v in d['vars']) + 1)
            for v in d['vars']:
                body += put('    %s %s := %s' % (v['kw'], v['name'].ljust(w), v['init']), pcmt(v))
            body.append('')
        prev = None
        for it in n['body']:
            t = it.get('t')
            if t in ('hold', 'sql') or (prev in ('hold', 'sql') and t != 'gap'):
                if body and body[-1] != '':
                    body.append('')
            if t == 'code':
                body += put(it['code'], it.get('cmt'))
            elif t == 'cmt':
                body += wrap_cmt(it['text'], it.get('ind', 4))
            elif t == 'gap':
                if body and body[-1] != '':
                    body.append('')
            elif t == 'sql':
                body += sql_block(it)
            elif t == 'hold':
                ind = it.get('ind', 4)
                body += wrap_cmt('보류 #%d %s %s : %s 확인 필요(%s)' % (it['issue'], it['title'], anchor(it['lines']), it['why'], it['ask']), ind)
                for no in it['lines']:
                    q = facts.quote(no)
                    line = ' ' * ind + '-- 원본 원문 L%04d  %s' % (no, q)
                    if dw(line) > MAXW:
                        line = '    -- 원본 원문 L%04d  %s' % (no, q)
                    if dw(line) > MAXW:                     # 줄 끝 주석 자리를 빼고 코드 자리까지만 싣는다
                        facts.quote_cut.add(no)
                        line = '    -- 원본 원문 L%04d  %s' % (no, facts.quote(no))
                    body.append(line)
            prev = t
        while body and body[-1] == '':
            body.pop()
        if not body:
            body = ['    -- 이 노드에 옮길 실행 문장이 없다. 빠뜨린 것이 아니다 ' + anchor(_node_lines(d, n))]
        for ln in body:
            add(ln)
    return out


def _node_lines(d, n):
    ls = sorted(k for k, v in d['ledger'].items() if v[0] == '이관' and v[1] == n['no'])
    return ls[:1] or sorted(d['ledger'])[:1]


def _font(run, bold=False):
    run.bold = bold
    run.font.size = Pt(SIZE)
    run.font.name = FONT
    rf = run._element.rPr.rFonts
    rf.set(qn('w:eastAsia'), FONT)
    rf.set(qn('w:hAnsi'), FONT)


def save_docx(lines, path, title=''):
    doc = Document()
    st = doc.styles['Normal']
    st.font.name = FONT
    st.font.size = Pt(SIZE)
    st.element.rPr.rFonts.set(qn('w:eastAsia'), FONT)
    st.element.rPr.rFonts.set(qn('w:hAnsi'), FONT)
    pf = st.paragraph_format
    pf.space_before = pf.space_after = Pt(0)
    pf.line_spacing = 1.0
    for s in doc.sections:
        s.page_width, s.page_height = Cm(29.7), Cm(42.0)
        s.top_margin = s.bottom_margin = Cm(1.27)
        s.left_margin = s.right_margin = Cm(1.50)
    for text, bold in lines:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.0
        _font(p.add_run(text), bold)
    _props(doc, title)
    doc.save(path)
    return path


def _props(doc, title):
    cp = doc.core_properties
    cp.author = ''
    cp.last_modified_by = ''
    cp.title = title
    cp.comments = ''
    z = doc.settings.element.find(qn('w:zoom'))
    if z is not None:
        z.set(qn('w:percent'), '100')


def save_txt(lines, path):
    """문단 한 개가 한 줄. UTF-8(BOM), CRLF. 150 자를 넘는 줄 목록을 돌려준다."""
    texts = [t.rstrip() for t, _ in lines]
    over = [(i + 1, dw(t)) for i, t in enumerate(texts) if dw(t) > MAXW]
    with open(path, 'w', encoding='utf-8-sig', newline='\r\n') as f:
        f.write('\n'.join(texts) + '\n')
    return over
