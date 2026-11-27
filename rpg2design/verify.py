# -*- coding: utf-8 -*-
"""내장 검증기.
   verify_docx / verify_mapping / verify_trace 는 프로젝트 정본의 판정 식을 그대로 옮긴 것이다
   (명령행 스크립트를 함수로 바꾸고, 매핑은 이미 적재한 객체를 받는다).
   verify_spec 은 파일1(사양서)에 거는 검사다 : 구조도와 섹션, 쿼리ID 와 SQL 전문, 선언과 바인드,
   금지 표현, 앵커, SQL 가독성 한도, 존재 판정, 공백 판정 표기."""
import re

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

CODE_FONTS = ('Consolas', 'D2Coding')
ANCHOR = re.compile(r'\[AS-IS\s+L\s*[0-9]{1,6}(?:\s*[-,~]\s*L?\s*[0-9]{1,6})*\s*\]')
WHITE = {'SUBSTR', 'TO_CHAR', 'TO_DATE', 'TO_NUMBER', 'ADD_MONTHS', 'NVL', 'LPAD', 'TRUNC', 'MOD', 'MAX', 'MIN',
         'SUM', 'COUNT', 'AVG', 'CASE', 'VARCHAR', 'NUMERIC', 'NUMBER', 'CHAR', 'DECIMAL', 'VARCHAR2', 'ROW_NUMBER',
         'OCCURS', 'CALL', 'VALUES', 'RENAME', 'SELECT', 'FROM', 'WHERE', 'INSERT', 'UPDATE', 'DELETE', 'SET', 'AND',
         'OR', 'FOR', 'IF', 'ENDIF', 'END', 'INTO', 'JOIN', 'ON', 'TRIM', 'LTRIM', 'RTRIM', 'COALESCE', 'DECODE',
         'GREATEST', 'LEAST', 'RPAD', 'LENGTH', 'INSTR', 'REPLACE', 'ABS', 'FLOOR', 'CEIL', 'SIGN', 'LAST_DAY',
         'MONTHS_BETWEEN', 'EXTRACT', 'NULLIF', 'EXISTS', 'GROUPING', 'SETS', 'OVER', 'USING', 'NOT', 'RANK',
         'DENSE_RANK', 'LAG', 'LEAD', 'LISTAGG', 'UPPER', 'LOWER', 'NVL2', 'POWER'}
RPG_OPS = re.compile(r'\b(BEGSR|ENDSR|EVAL|MOVEL|MOVEA|Z-ADD|EXSR|CHAIN|READE|SETLL|DOW|DOU|PLIST|KLIST)\b')


class Log(object):
    def __init__(self, name):
        self.name, self.fail, self.lines = name, 0, []

    def out(self, s=''):
        self.lines.append(s)

    def check(self, name, cond, detail=''):
        self.lines.append(('  OK   ' if cond else '  FAIL ') + name + (('  ' + detail) if detail else ''))
        if not cond:
            self.fail += 1

    def text(self):
        return '\n'.join(['##### %s' % self.name] + self.lines + ['종료코드 %d' % (1 if self.fail else 0), ''])


def strip_comments(lines):
    out, in_block = [], False
    for ln in lines:
        if in_block:
            j = ln.find('*/')
            if j < 0:
                out.append('')
                continue
            ln = ln[j + 2:]
            in_block = False
        i = ln.find('/*')
        if i >= 0:
            j = ln.find('*/', i + 2)
            if j < 0:
                in_block = True
                ln = ln[:i]
            else:
                ln = ln[:i] + ln[j + 2:]
        k = ln.find('--')
        if k >= 0:
            ln = ln[:k]
        out.append(ln)
    return out


def split_blocks(lines):
    blocks, cur_id, cur = [], None, []
    for ln in lines:
        m = re.search(r'\(쿼리ID\s*:\s*([A-Za-z0-9]+)', ln)
        if m:
            if cur_id:
                blocks.append((cur_id, '\n'.join(cur)))
            cur_id, cur = m.group(1), []
        elif cur_id is not None:
            cur.append(ln)
    if cur_id:
        blocks.append((cur_id, '\n'.join(cur)))
    return blocks


def _is_code(p, fonts=CODE_FONTS):
    return any((r.font.name or '') in fonts for r in p.runs)


def _sql_quality(L, BLOCKS, exec_text, exec_lines, has_waiver=False):
    """Gate 6, Gate 1-C-A, Gate 3-E강화 (verify_docx 9~11절과 같은 식)"""
    L.out('=== Gate 6 SQL 가독성 (모드플래그<=3, CASE<=2, 중첩<=3) ===')
    over = []
    for qid, blk in BLOCKS:
        body_only = '\n'.join(strip_comments(blk.split('\n')))
        flags = set(re.findall(r":([A-Z][A-Z0-9_]*)\s*=\s*'", body_only))
        n_case = len(re.findall(r'\bCASE\s+WHEN\b', body_only))
        n_cte = len(re.findall(r'^\s*(?:WITH\s+)?[A-Z][A-Z0-9_]{2,}\s+AS\s*\(', body_only, re.M))
        n_inline = len(re.findall(r'\bFROM\s*\(', body_only))
        mark = []
        if len(flags) > 3:
            mark.append('모드플래그 %d>3' % len(flags))
        if n_case > 2:
            mark.append('CASE %d>2' % n_case)
        if n_cte + n_inline > 3:
            mark.append('중첩 %d>3' % (n_cte + n_inline))
        L.out('       %-18s 모드플래그 %2d / CASE %d / 중첩 %d  %s' % (qid, len(flags), n_case, n_cte + n_inline, ', '.join(mark)))
        if mark:
            over.append('%s(%s)' % (qid, ', '.join(mark)))
    L.check('Gate 6 한도 초과 SQL 0건', (not over) or has_waiver, str(over) if over else '')
    L.out('=== Gate 1-C-A 집계 단건 조회 존재판정 ===')
    AGG = re.compile(r'\b(MAX|MIN|SUM|AVG|COUNT)\s*\(')
    bad_found, no_count = [], []
    for qid, blk in BLOCKS:
        body_only = '\n'.join(strip_comments(blk.split('\n')))
        has_agg = False
        for m in AGG.finditer(body_only):
            tail = body_only[m.end():]
            depth, i = 1, 0
            while i < len(tail) and depth:
                if tail[i] == '(':
                    depth += 1
                elif tail[i] == ')':
                    depth -= 1
                i += 1
            if not re.match(r'\s*OVER\s*\(', tail[i:]):
                has_agg = True
                break
        if not has_agg or re.search(r'\bGROUP\s+BY\b', body_only):
            continue
        if re.search(r'\b' + qid + r'\.(DATANOTFOUND|DATAFOUND)\b', exec_text):
            bad_found.append(qid)
        waived = ('Gate 1-C 존재판정 불요' in blk)
        if not re.search(r'COUNT\s*\(\s*\*?\s*\)\s+AS\s+[A-Z][A-Z0-9_]*_CO\b', body_only) and not waived:
            no_count.append(qid)
    L.check('집계 단건 조회에 DATANOTFOUND/DATAFOUND 사용 0건', not bad_found, str(bad_found))
    L.check('집계 단건 조회에 COUNT(*) AS *_CO 동반', not no_count, str(no_count))
    L.out('=== Gate 3-E강화 NULL과 공백 판정 표기 ===')
    BLANK_EQ = re.compile(r"(?:(?<![:<>!])=|<>|!=)\s*'\s+'")
    BLANK_IN = re.compile(r"IN\s*\(\s*'\s+'")
    IS_NULL = re.compile(r"\bIS\s+(?:NOT\s+)?NULL\b")
    bad_blank, bad_isnull = [], []
    for ln in exec_lines:
        s = ln.strip()
        if not s:
            continue
        if BLANK_EQ.search(s) or BLANK_IN.search(s):
            bad_blank.append(s[:70])
        if IS_NULL.search(s) and 'TRIM(NVL(' not in s:
            bad_isnull.append(s[:70])
    L.check('공백 리터럴 직접 비교 0건', not bad_blank, str(bad_blank[:4]))
    L.check("맨 IS NULL / IS NOT NULL 0건 (TRIM(NVL(X,'')) 필수)", not bad_isnull, str(bad_isnull[:4]))


# ====================================================================== verify_docx (파일2)
def verify_docx(path):
    L = Log('verify_docx  %s' % path)
    doc = Document(path)
    code_lines, prose_lines, design_code = [], [], []
    in_design = False
    for p in doc.paragraphs:
        t = p.text.strip()
        if t.startswith('[4단계]'):
            in_design = True
        if t.startswith('[5단계]'):
            in_design = False
        if _is_code(p):
            code_lines.extend(p.text.split('\n'))
            if in_design:
                design_code.extend(p.text.split('\n'))
        else:
            prose_lines.extend(p.text.split('\n'))
    for t in doc.tables:
        for r in t.rows:
            for c in r.cells:
                prose_lines.extend(c.text.split('\n'))
    all_text = '\n'.join(code_lines + prose_lines)
    code_text = '\n'.join(code_lines)
    exec_lines = strip_comments(design_code)
    exec_text = '\n'.join(exec_lines)
    BLOCKS = split_blocks(design_code)
    L.out('   (의사코드와 SQL 본문 %d행을 문법검증 대상으로 사용)' % len(design_code))
    L.out('=== 1. Gate 1-S 바인드 : 사용 - 선언 = 공집합 ===')
    declared = set()
    for m in re.finditer(r'^\s*(PM_[A-Z0-9_]+)\s+(?:VARCHAR|NUMBER|NUMERIC)', code_text, re.M):
        declared.add(m.group(1))
    for m in re.finditer(r'^\s*(?:int|str|dec|num|date)\s+(WK_[A-Z0-9_]+)', code_text, re.M):
        declared.add(m.group(1))
    used = set(re.findall(r':([A-Z][A-Z0-9_]*[A-Z0-9])', exec_text))
    L.check('바인드 사용-선언 차집합 = 공집합', not (used - declared), str(sorted(used - declared)))
    L.check('소문자 바인드 0건', not re.findall(r':[a-z][A-Za-z0-9_]*', exec_text))
    L.out('=== 2. Gate 4 무생략 ===')
    SQL_OPEN = re.compile(r'\s*(SELECT|WITH|MERGE|INSERT\s+INTO|UPDATE\s+\w+\.|DELETE\s+FROM)\b')
    qids, missing, cur = [], [], None
    for ln in design_code:
        m = re.search(r'\(쿼리ID\s*:\s*([A-Za-z0-9]+)', ln)
        if m:
            if cur is not None:
                missing.append(cur)
            cur = m.group(1)
            qids.append(cur)
        elif cur is not None and SQL_OPEN.match(ln):
            cur = None
    if cur is not None:
        missing.append(cur)
    L.check('모든 쿼리ID 에 SQL 전문 인라인', not missing, str(missing))
    tbl_ids = set(re.findall(r'^(?:search|insert|update|delete)[A-Za-z0-9]+$', '\n'.join(prose_lines), re.M))
    L.check('5단계 대조표에 전 쿼리ID 등재', set(qids) <= tbl_ids, str(sorted(set(qids) - tbl_ids)))
    L.out('=== 3. Gate 1-P 플레이스홀더 ===')
    bad = [t for t in ['등등', '이하 동일', 'TODO', '쿼리결과', '해당값', '위 SQL 참조', '위에서 정의한', '여기서 처리',
                       '설명 생략', '이 부분은 생략', '…'] if t in all_text]
    L.check('금지 토큰 0건', not bad, str(bad))
    L.check('한글 플레이스홀더 0건', not re.findall(r'<[가-힣]+>', all_text))
    L.out('=== 4. Gate 3-A ===')
    L.check('ROUND( 0건', 'ROUND(' not in all_text)
    L.out('=== 5. Gate 1-C / 1-R ===')
    L.check('이중부정 NOT DATANOTFOUND 0건', not re.search(r'NOT\s+\w+\.DATANOTFOUND', exec_text))
    L.check('파라미터형 EXEC 0건', not re.search(r'EXEC[^\S\n]+[\d.]+[^\S\n]+@\w+[^\S\n]*\(', exec_text))
    rpg = [l.strip()[:60] for l in exec_lines if RPG_OPS.search(l)]
    L.check('의사코드 실행라인 RPG 옵코드 0건', not rpg, str(rpg[:4]))
    fn = {m for m in re.findall(r'(?:^|[\s,=+\-*/])([A-Z][A-Z0-9_]{2,})\(', exec_text, re.M)} - WHITE
    L.check('정의되지 않은 헬퍼함수 0건', not fn, str(sorted(fn)))
    L.out('=== 7. Rule 6 노드 = 섹션 ===')
    nodes = set(re.findall(r'^\s*([\d.]+)\s+@[A-Z]+', code_text, re.M))
    secs = set(re.findall(r'^([\d.]+)\s+@[A-Z0-9]+\s+(?:--|—)', '\n'.join(prose_lines), re.M))
    L.check('노드집합 = 섹션집합', nodes == secs and bool(nodes), '노드 %s / 섹션 %s' % (sorted(nodes), sorted(secs)))
    L.out('=== 8. 문서포맷 표준 ===')
    NSW = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    box = sum(1 for el in doc.element.body.iterchildren()
              if el.tag.endswith('}p') and el.find('.//' + NSW + 'pBdr') is not None)
    L.check('코드와 계층도 테두리 문단 0건', box == 0, '테두리 문단 %d개' % box)
    badsec = re.findall(r'^4\.\d+\s+\[[\d.]+\].*$', '\n'.join(prose_lines), re.M)
    L.check('노드 섹션에 노드번호 외 번호 0건', not badsec, str(badsec[:3]))
    has_col = any('AS-IS' in c.text and ('서브루틴' in c.text) for t in doc.tables for c in t.rows[0].cells)
    L.check('SQLID 대조표에 「대응 AS-IS 서브루틴」 열 존재', has_col)
    _sql_quality(L, BLOCKS, exec_text, exec_lines, 'Gate 6 예외 사유서' in all_text)
    return L


# ====================================================================== verify_mapping (파일1, 파일2)
VW_ORG = ('ORG_SRIAL_NO HR_ORG_INFR_NM ORG_SRIAL_LV1 ORG_SRIAL_LV2 ORG_SRIAL_LV3 ORG_SRIAL_LV4 ORG_SRIAL_LV5 '
          'ORG_CD DOT_CD DEPT_CD GWA_CD DOT_NM DEPT_NM GWA_NM NCR_DATE DISUS_DATE TOP_ORG_CD DEPT_SE_CD '
          'ORG_CLAS_CD ORG_TYPE_CD HR_ORG_NM TOP_ORG_SRIAL_NO BEF_ORG_SRIAL_NO AFTER_ORG_SRIAL_NO '
          'CMPNY_ORG_SRIAL_NO CMPNY_YN USE_YN ORG_INDCT_LVL ORG_LVL ORG_INDCT_ORDR ORG_MNGT_SEQ '
          'ORG_INDCT_YN ORG_MNGT_ORDR').split()


def verify_mapping(path, mapping, extra_tables=None):
    L = Log('verify_mapping  %s' % path)
    MAP = {}
    for tn, t in mapping.tables.items():
        MAP[tn] = {'kind': t['tkind'], 'cols': {bc: ('Drop' if c.drop else c.ckind) for bc, c in t['cols'].items()}}
    MAP['VW_ORG_LEVEL'] = {'kind': '뷰', 'cols': {c: '' for c in VW_ORG}}
    for tn, cols in (extra_tables or {}).items():
        MAP[tn.upper()] = {'kind': '표준', 'cols': {c.upper(): '' for c in cols}}
    L.out('매핑 적재 : 테이블 %d개, 행 %d개' % (len(MAP), mapping.rows))
    doc = Document(path)
    body_code, body_prose = [], []
    in_appx = False
    for child in doc.element.body.iterchildren():
        if child.tag.endswith('}p'):
            p = Paragraph(child, doc)
            t = p.text
            if re.match(r'^\s*부록\s', t):
                in_appx = True
            if _is_code(p, CODE_FONTS + ('굴림체',)):
                if not in_appx:
                    body_code.extend(t.split('\n'))
            else:
                body_prose.extend(t.split('\n'))
        elif child.tag.endswith('}tbl'):
            for row in Table(child, doc).rows:
                body_prose.append('\t'.join(c.text.replace('\n', ' ') for c in row.cells))
    body = '\n'.join(strip_comments(body_code))
    prose = '\n'.join(body_prose)
    L.out('=== G0-1 테이블명 실재 (본문 확정 SQL) ===')
    used_tbl = set(re.findall(r'\b[A-Z]{2,10}\.([A-Z][A-Z0-9_]{2,})\b', body))
    unknown = sorted(t for t in used_tbl if t not in MAP)
    L.check('사용 테이블 - 매핑 테이블명 = 공집합', not unknown, str(unknown))
    L.out('       사용 테이블 : %s' % sorted(used_tbl))
    L.out('=== G0-2 테이블구분=삭제 테이블 사용 ===')
    deleted = sorted(t for t in used_tbl if MAP.get(t, {}).get('kind') == '삭제')
    L.check('삭제 테이블 본문 사용 0건', not deleted, str(deleted))
    L.out('=== G0-1 컬럼명 실재 (alias 해석) ===')
    alias = {}
    for m in re.finditer(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+[A-Z]{2,10}\.([A-Z][A-Z0-9_]{2,})\s+([A-Za-z][A-Za-z0-9_]{0,4})\b', body):
        tbl, al = m.group(1), m.group(2)
        if al.upper() in ('ON', 'WHERE', 'GROUP', 'ORDER', 'LEFT', 'JOIN', 'UNION', 'SELECT', 'AS', 'SET', 'USING'):
            continue
        alias[al] = tbl
    cte = set(re.findall(r'^\s*(?:WITH\s+)?([A-Z][A-Z0-9_]{2,})\s+AS\s*\(', body, re.M))
    for m in re.finditer(r'\b(?:FROM|JOIN)\s+([A-Z][A-Z0-9_]{2,})\s+([A-Za-z][A-Za-z0-9_]{0,4})\b', body):
        if m.group(1) in cte:
            alias[m.group(2)] = None
    bad_cols, used_drop = [], []
    for m in re.finditer(r'\b([A-Za-z][A-Za-z0-9_]{0,4})\.([A-Z][A-Z0-9_]{2,})\b', body):
        al, col = m.group(1), m.group(2)
        tbl = alias.get(al)
        if not tbl:
            continue
        cols = MAP.get(tbl, {}).get('cols', {})
        if cols and col not in cols:
            bad_cols.append('%s(%s).%s' % (al, tbl, col))
        if cols.get(col) == 'Drop':
            used_drop.append('%s.%s' % (tbl, col))
    L.check('alias.컬럼 - 매핑 B_컬럼명 = 공집합', not bad_cols, str(sorted(set(bad_cols))[:12]))
    L.out('       alias 해석 : %s' % {k: v for k, v in alias.items() if v})
    L.out('=== G2 Drop 컬럼 사용 ===')
    L.check('Drop 컬럼 사용 0건 (테이블 단위 판정)', not used_drop, str(sorted(set(used_drop))))
    L.out('=== G5-A 분기x필터 매트릭스 빈 셀 ===')
    mat_rows, mat_hdr = [], None
    for t in doc.tables:
        head = [c.text.strip() for c in t.rows[0].cells]
        if head and head[0] in ('PMCHK', '분기', '분기코드'):
            mat_hdr = head
            mat_rows = [[c.text.strip() for c in r.cells] for r in t.rows[1:]]
            break
    if mat_hdr is None and not doc.tables:
        L.out('  INFO 표 0개 문서(파일1)다. G5-A 는 파일2 를 걸 때 본다')
    elif mat_hdr is None:
        L.check('매트릭스 표 존재', False, '머리행 첫 칸이 PMCHK/분기 인 표를 찾지 못함')
    else:
        blanks = [(r[0], mat_hdr[i]) for r in mat_rows for i in range(len(mat_hdr)) if not r[i]]
        L.check('매트릭스 전 셀 기입 (%d행 x %d열)' % (len(mat_rows), len(mat_hdr)), not blanks, str(blanks[:8]))
    L.out('=== G0-6 모호 등재 식별자의 본문 격리 ===')
    amb = set()
    for ln in prose.split('\n'):
        if ('작성 보류' in ln) or ('이관 보류' in ln):
            amb |= set(re.findall(r'\b([A-Z][A-Z0-9_]{5,})\b', ln))
    amb -= {'VARCHAR', 'NUMERIC', 'NUMBER', 'DECIMAL', 'SUBSTR', 'COALESCE', 'ROW_NUMBER'}
    amb -= set(MAP.keys())
    leaked = sorted(c for c in amb if re.search(r'[.:]\s*' + c + r'\b', body))
    L.check('모호 등재 식별자 본문 확정 SQL 사용 0건', not leaked, str(leaked))
    L.out('=== Gate 2-N 변수 명명 근거 (PM_ 변수) ===')
    ALL = set()
    for e in MAP.values():
        ALL |= set(e['cols'].keys())
    no_basis, n_pm = [], 0
    for ln in body_code:
        m = re.match(r'\s*(PM_[A-Z0-9_]+)\s+(?:VARCHAR|NUMBER|NUMERIC|CHAR|DECIMAL)', ln)
        if not m:
            continue
        n_pm += 1
        bodyname = m.group(1)[3:]
        if bodyname in ALL:
            continue
        asis = re.findall(r'AS-IS\s+([A-Z][A-Z0-9]+)', ln)
        if any(bodyname in a for a in asis):
            continue
        no_basis.append(m.group(1))
    L.check('PM_ 변수 명명 근거 없음 0건', not no_basis, str(sorted(set(no_basis))))
    L.out('       검사한 PM_ 선언 %d개' % n_pm)
    L.out('=== Gate 2-M 부재 주장 검증 ===')
    NEG = ('없다', '없고', '없음', '없어', '없으', '미존재', '존재하지', '실재하지')
    seg_split = re.compile(r'(?:\.\s|[,\t\n]|(?<=다)\s+그런데\s+)')
    QUOTE = re.compile(r'[「‘“][^」’”]*[」’”]')
    bad_claims = []
    for ln in prose.split('\n'):
        for seg in seg_split.split(QUOTE.sub(' ', ln)):
            if not any(w in seg for w in NEG):
                continue
            tbls = [t for t in set(re.findall(r'\b([A-Z]{2,4}[0-9]{2}[A-Z0-9]*)\b', seg)) if t in MAP]
            if not tbls:
                continue
            cols = set(re.findall(r'\b([A-Z][A-Z0-9]*_[A-Z0-9_]{2,})\b', seg))
            for t in tbls:
                for c in cols:
                    kind = MAP[t]['cols'].get(c)
                    if kind is not None and kind != 'Drop':
                        bad_claims.append('%s.%s : %s' % (t, c, seg.strip()[:60]))
    L.check('실재하는 컬럼을 부재로 적은 문장 0건', not bad_claims, str(sorted(set(bad_claims))[:5]))
    return L


# ====================================================================== verify_trace (파일2 + 원본)
def verify_trace(path, srcs):
    L = Log('verify_trace  %s' % path)
    doc = Document(path)
    code_lines, prose_lines, design_code = [], [], []
    in_design = False
    for child in doc.element.body.iterchildren():
        if child.tag.endswith('}p'):
            p = Paragraph(child, doc)
            t = p.text
            if t.strip().startswith('[4단계]'):
                in_design = True
            if t.strip().startswith('[5단계]'):
                in_design = False
            if _is_code(p):
                code_lines.extend(t.split('\n'))
                if in_design:
                    design_code.extend(t.split('\n'))
            else:
                prose_lines.extend(t.split('\n'))
        elif child.tag.endswith('}tbl'):
            for row in Table(child, doc).rows:
                prose_lines.append('\t'.join(c.text.replace('\n', ' ') for c in row.cells))
    all_text = '\n'.join(code_lines + prose_lines)
    prose_text = '\n'.join(prose_lines)

    def find_table(names):
        for t in doc.tables:
            if not t.rows:
                continue
            head = [c.text.strip() for c in t.rows[0].cells]
            if head and head[0] in names:
                ncol = len(head)
                cells = t._cells
                rows = [[cells[i * ncol + j].text.strip() for j in range(ncol)] for i in range(1, len(cells) // ncol)]
                return head, rows
        return None, None

    L.out('=== 7-A AS-IS 라인 커버리지 원장 ===')
    LED_HEAD = ('AS-IS 라인', 'AS-IS라인', '라인번호', 'AS-IS 라인번호')
    KIND_OK = {'이관', '흡수', '사장', '보류', '무관'}
    head, rows = find_table(LED_HEAD)
    ledger_lines, ledger_dest = set(), []
    if head is None:
        L.check('커버리지 원장 표 존재', False, '머리행 첫 칸이 %s 인 표를 찾지 못함' % ' / '.join(LED_HEAD))
    else:
        miss_col = [n for n in ['원문', '처리구분', '귀착'] if not any(n in h for h in head)]
        L.check('원장 필수 열(원문, 처리구분, 귀착지) 존재', not miss_col, str(miss_col))
        i_kind = next((i for i, h in enumerate(head) if '처리구분' in h), None)
        i_dest = next((i for i, h in enumerate(head) if '귀착' in h), None)
        blanks, bad_kind = [], []
        for r in rows:
            for i, h in enumerate(head):
                if i < len(r) and not r[i].strip():
                    blanks.append('%s/%s' % (r[0] if r else '?', h))
            if i_kind is not None and i_kind < len(r):
                k = r[i_kind].strip()
                if k and k not in KIND_OK:
                    bad_kind.append('%s=%s' % (r[0], k))
            for n in re.findall(r'\b([0-9]{1,6})\b', r[0] if r else ''):
                ledger_lines.add(int(n))
            if i_dest is not None and i_dest < len(r) and i_kind is not None:
                if r[i_kind].strip() in ('이관', '흡수'):
                    ledger_dest.append((r[0], r[i_dest].strip()))
        L.check('원장 빈 셀 0건 (%d행)' % len(rows), not blanks, str(blanks[:6]))
        L.check('처리구분 값이 5종(이관/흡수/사장/보류/무관) 이내', not bad_kind, str(bad_kind[:6]))
        L.out('       원장 등재 라인 %d개 / 이관과 흡수 귀착지 %d건' % (len(ledger_lines), len(ledger_dest)))
    if srcs:
        src_exec = set()
        for sp in srcs:
            with open(sp, encoding='utf-8', errors='replace') as f:
                for no, raw in enumerate(f, 1):
                    ln = raw.rstrip('\n')
                    if len(ln) < 7 or ln[5].upper() != 'C' or ln[6] == '*' or not ln[7:].strip():
                        continue
                    src_exec.add(no)
        uncovered = sorted(src_exec - ledger_lines)
        L.check('원본 C-스펙 실행행 전수 등재 (커버리지 100%)', not uncovered,
                '총 %d행 / 미등재 %d행 %s' % (len(src_exec), len(uncovered), uncovered[:12]))
        if src_exec:
            L.out('       커버리지 %.1f%%' % (100.0 * len(src_exec & ledger_lines) / len(src_exec)))
    else:
        L.out('  INFO 원본 소스 미지정 : 커버리지 대조 생략')
    sections = set(re.findall(r'^([\d.]+)\s+@[A-Z0-9]+', prose_text, re.M))
    sections |= set(re.findall(r'^\s*([\d.]+)\s+@[A-Z0-9]+', '\n'.join(code_lines), re.M))
    sqlids = set(re.findall(r'\b((?:search|insert|update|delete)[A-Za-z0-9]+)\b', all_text))
    ghost = []
    for src_line, dest in ledger_dest:
        toks = re.findall(r'(?:[\d]+(?:\.[\d]+)*|(?:search|insert|update|delete)[A-Za-z0-9]+)', dest)
        if not toks:
            ghost.append('%s (귀착지 없음)' % src_line)
        elif not any(t in sections or t in sqlids for t in toks):
            ghost.append('%s %s' % (src_line, dest))
    L.check('이관과 흡수 행의 귀착지가 실제 섹션번호/SQLID 로 실재', not ghost, str(ghost[:8]))
    L.out('=== 7-B 역추적 근거 의무 ===')
    cur_sec, sec_anchor, order = None, {}, []
    for ln in design_code:
        m = re.match(r'\s*([\d]+(?:\.[\d]+)*)\s+@[A-Z0-9]+', ln)
        if m:
            cur_sec = m.group(1)
            sec_anchor.setdefault(cur_sec, 0)
            order.append(cur_sec)
        if cur_sec and ANCHOR.search(ln):
            sec_anchor[cur_sec] += 1
    no_anchor_sec = [s for s in order if sec_anchor.get(s, 0) == 0]
    L.check('모든 노드 섹션에 AS-IS 앵커 1건 이상', not no_anchor_sec, str(no_anchor_sec[:8]))
    blocks, cur_id, cur = [], None, []
    for ln in design_code:
        m = re.search(r'\(쿼리ID\s*:\s*([A-Za-z0-9]+)', ln)
        if m:
            if cur_id:
                blocks.append((cur_id, '\n'.join(cur)))
            cur_id, cur = m.group(1), [ln]
        elif cur_id is not None:
            cur.append(ln)
    if cur_id:
        blocks.append((cur_id, '\n'.join(cur)))
    no_anchor_blk = [q for q, b in blocks if not ANCHOR.search(b)]
    L.check('모든 쿼리ID 블록에 AS-IS 앵커 1건 이상', not no_anchor_blk, str(no_anchor_blk[:8]))
    anchored = set()
    for m in re.finditer(r'\[AS-IS\s+L\s*([0-9]{1,6})(?:\s*[-,~]\s*L?\s*([0-9]{1,6}))?', all_text):
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if b < a:
            a, b = b, a
        if b - a > 2000:
            b = a
        anchored |= set(range(a, b + 1))
    phantom = sorted(anchored - ledger_lines) if ledger_lines else []
    L.check('앵커가 가리키는 라인이 원장에 실재 (팬텀 앵커 0건)', not phantom,
            '원장 밖 라인 %d개 %s' % (len(phantom), phantom[:12]))
    L.out('=== 7-C 고위험 구문 5종 원문 대조표 ===')
    head, rows = find_table(('구문유형', '구문 유형', '유형'))
    if head is None:
        L.check('5종 대조표 존재', False, '머리행 첫 칸이 「구문유형」 인 표를 찾지 못함')
    else:
        miss = [n for n in ['AS-IS 원문', 'TO-BE', '근거'] if not any(n.split()[0] in h for h in head)]
        L.check('대조표 필수 열(AS-IS 원문, TO-BE 표현, 동치 근거) 존재', not miss, str(miss))
        kinds = ' '.join(r[0] for r in rows)
        missing_kind = [k for k in ['조건', '계산', '반복', '대입', '파일'] if k not in kinds]
        L.check('5종 구문유형 전부 등재', not missing_kind, '누락 %s' % missing_kind)
        empty = [r[0] for r in rows if len(r) > 1 and not r[1].strip()]
        L.check('대조표 AS-IS 원문 칸 빈칸 0건', not empty, str(empty[:6]))
    L.out('=== 7-D 재역변환 대조 ===')
    L.check('재역변환 대조 절 존재', ('재역변환' in all_text) or ('역변환 대조' in all_text))
    m = re.search(r'재역변환[^\n]{0,40}?불일치\s*([0-9]+)\s*건', all_text)
    m2 = re.search(r'불일치\s*([0-9]+)\s*건', all_text)
    n_mis = int((m or m2).group(1)) if (m or m2) else None
    L.check('재역변환 불일치 0건 표기', n_mis == 0, '표기 없음' if n_mis is None else '불일치 %d건' % n_mis)
    L.out('=== 7-E 모호 원문 보존 규약 ===')
    GUESS = ['추정', '추측', '으로 보인다', '로 보인다', '일 것으로', '아마', '유추', '임의로 정', '편의상',
             '것으로 판단하여 진행', '짐작']
    hits = []
    lines_all = all_text.split('\n')
    for ln in lines_all:
        s = ln.strip()
        if not s or ('금지' in s) or ('0건' in s) or ('불가' in s) or ('말고' in s) or ('않는다' in s):
            continue
        if any(g in s for g in GUESS):
            hits.append(s[:70])
    L.check('추론 어휘 0건', not hits, str(hits[:5]))
    bad_amb, n_amb = [], 0
    for i, ln in enumerate(lines_all):
        if not re.search(r'모호(한 부분)?\s*(#|[0-9]|:|：)', ln):
            continue
        n_amb += 1
        window = '\n'.join(lines_all[i:i + 12])
        if not re.search(r'L\s*[0-9]{1,6}', window):
            bad_amb.append(ln.strip()[:60] + '  (원문 라인번호 인용 없음)')
        elif '확인 필요' not in window:
            bad_amb.append(ln.strip()[:60] + '  (확인 필요 대상 미기재)')
    L.check('모호 항목마다 원문 라인 인용 + 확인 필요 표기 (%d건)' % n_amb, not bad_amb, str(bad_amb[:5]))
    L.out('=== 7-F 출력 차단 선언 ===')
    L.check('Gate 7 통과 선언 행 존재', 'Gate 7' in prose_text)
    declared_fail = [ln.strip()[:60] for ln in prose_lines if 'Gate' in ln and '실패' in ln]
    L.check('통과 선언표에 「실패」 0건', not declared_fail, str(declared_fail[:4]))
    return L


# ====================================================================== verify_spec (파일1)
PFX = r'^(PM|WK|WKR|P[1-9]|D[1-9])_'


def verify_spec(lines, exec_set, src_line_count, f2_text=None, strict_prefix=False):
    """lines : 사양서 줄 목록(문자열). exec_set : 원본 실행행 번호 집합."""
    L = Log('verify_spec  (프로그램사양서)')
    L1 = list(lines)
    T1 = '\n'.join(L1)
    ex = []
    for ln in L1:
        k = ln.find('--')
        ex.append(ln[:k] if k >= 0 else ln)
    EXEC1 = '\n'.join(ex)
    try:
        i0 = next(i for i, t in enumerate(L1) if t.strip() == '◎ PROCESS 정의')
    except StopIteration:
        i0 = 0
    body = L1[i0:]
    L.out('=== A. 노드 구조도 = 노드 섹션 (Rule 5, Rule 6) ===')
    tree = set(re.findall(r'^\s*(\d+(?:\.\d+)*)\s+@[A-Z0-9]+', T1, re.M))
    sec = set(re.findall(r'^(\d+(?:\.\d+)*)\s\s@[A-Z0-9]+', T1, re.M))
    L.check('구조도 노드집합 = 섹션 노드집합', tree == sec and bool(sec), '구조도 %s / 섹션 %s' % (sorted(tree), sorted(sec)))
    L.check('전각 대시 구분자 0건', '—' not in T1)
    execs = re.findall(r'\bEXEC\s+(\d+(?:\.\d+)*)\s+(@[A-Z0-9]+)', EXEC1)
    names = dict(re.findall(r'^(\d+(?:\.\d+)*)\s\s(@[A-Z0-9]+)', T1, re.M))
    ghost = sorted({'%s %s' % e for e in execs if names.get(e[0]) != e[1]})
    L.check('EXEC 대상이 전부 정의된 노드', not ghost, str(ghost[:6]))
    L.out('=== B. 쿼리ID 와 SQL 전문 (Gate 4) ===')
    qids = re.findall(r'\(쿼리ID\s*:\s*([A-Za-z][A-Za-z0-9]+)', T1)
    qset = set(qids)
    dup = sorted({q for q in qids if qids.count(q) > 1})
    L.check('쿼리ID 중복 0건', not dup, str(dup))
    badid = sorted(q for q in qset if not re.match(r'^(search|insert|update|delete|merge)[A-Za-z0-9]*\d{3}$', q))
    L.check('SQLID 이름 규칙 (search/insert/update/delete + 이름 + 세 자리 순번)', not badid, str(badid))
    SQL_OPEN = re.compile(r'\s*(SELECT|WITH|MERGE|INSERT\s+INTO|UPDATE\s+\w+\.|DELETE\s+FROM)\b')
    missing, cur = [], None
    for ln in L1:
        m = re.search(r'\(쿼리ID\s*:\s*([A-Za-z][A-Za-z0-9]+)', ln)
        if m:
            if cur:
                missing.append(cur)
            cur = m.group(1)
        elif cur and SQL_OPEN.match(ln):
            cur = None
    if cur:
        missing.append(cur)
    L.check('모든 쿼리ID 에 SQL 전문 인라인', not missing, str(missing))
    if f2_text is not None:
        tbl = set(re.findall(r'\b((?:search|insert|update|delete|merge)[A-Za-z0-9]+)\b', f2_text))
        L.check('쿼리ID 가 분석서 SQLID 대조표에 전부 등재', qset <= tbl, str(sorted(qset - tbl)))
        n2 = set(re.findall(r'(\d+(?:\.\d+)*)\s+@[A-Z0-9]+', f2_text))
        L.check('노드가 분석서에 전부 등재', tree <= n2, str(sorted(tree - n2)))
        need = ['[1단계]', '[2단계]', '[3단계]', '[5단계]', '게이트 통과 선언표', 'Rule 6', 'Gate 7-A', '모호한 부분', '사장',
                'Drop 컬럼', '데이터 계보']
        miss = [n for n in need if n not in f2_text]
        L.check('분석서 필수 절 전부 존재', not miss, str(miss))
    L.out('=== D. Gate 1 선언과 바인드 ===')
    decl = set(re.findall(r'^\s*([A-Z][A-Z0-9_]*)\s+(?:VARCHAR|NUMBER|CHAR)\b', T1, re.M))
    work = set(re.findall(r'^\s*(?:str|num|date)\s+([A-Z#@$][A-Z0-9_#@$]*)(?:\([^)]*\))*\s*:=', T1, re.M))
    decl |= work
    used = set(re.findall(r':([A-Z][A-Z0-9_]*[A-Z0-9])', EXEC1))
    L.check('D-1 바인드 사용 - 선언 = 공집합', not (used - decl), str(sorted(used - decl)))
    L.out('       선언 %d개 / 바인드 %d개' % (len(decl), len(used)))
    dotted = sorted(set(re.findall(r':([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_.]+)', EXEC1)))
    L.check('D-2 바인드변수에 쿼리ID.컬럼 직접 사용 0건', not dotted, str(dotted))
    badpfx = sorted(b for b in used if not re.match(PFX, b))
    L.check('D-3 바인드 접두 PM_/WK_/WKR_/P#_/D#_ 이외 0건', not badpfx, str(badpfx))
    sql, on = [], False
    for b in ex:
        if not on and re.match(r'^\s*(SELECT|WITH|INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE)\b', b):
            on = True
        if on:
            sql.append(b)
            if ';' in b:
                on = False
    sqltext = '\n'.join(sql)
    inline = sorted({m for m in re.findall(r'\b((?:search|insert|update|delete|merge)[A-Za-z0-9_]+)\s*\.', sqltext) if m in qset})
    L.check('D-4 SQL 본문에 쿼리ID.컬럼 참조 0건', not inline, str(inline))
    asg = set(re.findall(r'^\s*([A-Z#@$][A-Z0-9_#@$]*)\s*:=', '\n'.join(ex[i0:]), re.M))
    undecl = sorted(a for a in asg if a not in decl)
    L.check('D-5 대입 대상 변수 전수 선언됨', not undecl, str(undecl))
    lm = set()
    in_lm = False
    for ln in L1[:i0]:
        if ln.startswith(' - LISTMAP'):
            in_lm = True
        elif ln.startswith(' - ') or ln.startswith('──'):
            in_lm = False
        m = re.match(r'^\s{8}([A-Z][A-Z0-9_]*)\s+(?:VARCHAR|NUMBER|CHAR)', ln)
        if in_lm and m:
            lm.add(m.group(1))
    rm = set(re.findall(r'\bresultMap(?:\([^)]*\))?\.([A-Z][A-Z0-9_]*)', EXEC1)) - {'ROWCOUNT'}
    L.check('D-6 resultMap 항목이 LISTMAP 에 실재', not (rm - lm), str(sorted(rm - lm)[:8]))
    refs = set(re.findall(r'\b((?:search|insert|update|delete|merge)[A-Za-z0-9]*\d{3})\.', EXEC1))
    L.check('D-7 참조한 쿼리ID 가 전부 정의됨', refs <= qset, str(sorted(refs - qset)))
    conv = sorted({a for a in (asg | used) if re.fullmatch(r'(?:PM|WK|WKR|P\d|D\d)?_?[A-Z]{1,2}\d{2,3}[A-Z]{2}', a)})
    L.out('       INFO AS-IS 컬럼 모양 그대로인 이름(매핑 여부를 눈으로 확인) : %s' % conv[:12])
    L.out('=== E. 금지 표현 (Gate 1-P, 1-R, 3-A, 4) ===')
    BAD = ['등등', '이하 동일', 'TODO', '위 SQL 참조', '위에서 정의한', '여기서 처리', '설명 생략', '이 부분은 생략',
           '추정', '추측', '유추', '편의상', '…', '쿼리결과', '해당값']
    hit = [b for b in BAD if b in T1]
    L.check('금지 토큰 0건', not hit, str(hit))
    L.check('한글 플레이스홀더 0건', not re.findall(r'<[가-힣]+>', T1))
    L.check('ROUND( 0건', 'ROUND(' not in T1)
    rpg = [l.strip()[:50] for l in ex if RPG_OPS.search(l)]
    L.check('실행라인 RPG 옵코드 0건', not rpg, str(rpg[:3]))
    L.check('실행라인 큰따옴표 0건', not [l for l in ex[i0:] if '"' in l])
    L.check('= NULL / <> NULL 0건', not re.search(r'(?<![:<>!])(=|<>)\s*NULL\b', '\n'.join(ex[i0:])))
    L.check('이중부정 NOT DATANOTFOUND 0건', not re.search(r'NOT\s+\w+\.DATANOTFOUND', EXEC1))
    java = [t for t in ['.add(', '.stream(', 'new DTO', 'while (', 'else if', '} else', '!= null'] if t in EXEC1]
    L.check('Java 관용구 0건', not java, str(java))
    fn = {m for m in re.findall(r'(?:^|[\s,=+\-*/(])([A-Z][A-Z0-9_]{2,})\(', '\n'.join(ex[i0:]), re.M)} - WHITE
    fn = {f for f in fn if not f.startswith('FN_')}
    L.check('정의되지 않은 헬퍼함수 0건', not fn, str(sorted(fn)))
    over = [(i + 1, t) for i, t in enumerate(L1) if _dw(t) > 150]
    L.check('행폭 150 자 초과 0건', not over, '%d건 %s' % (len(over), [o[0] for o in over[:6]]))
    L.out('=== 7-B 역추적 앵커 (사양서) ===')
    A2 = re.compile(r'\[AS-IS(?: [A-Z#@$][A-Z0-9_#@$]*)? L(\d{4,6})(?:-(\d{4,6}))?\]')
    NODE = re.compile(r'^(\d+(?:\.\d+)*)\s\s@[A-Z0-9]+')
    secs, cur, phantom, phantom_decl = {}, None, set(), set()
    for idx, t in enumerate(L1):
        m = NODE.match(t)
        if idx >= i0 and m:
            cur = m.group(1)
            secs[cur] = 0
        for a in A2.finditer(t):
            x, y = int(a.group(1)), int(a.group(2) or a.group(1))
            if cur and idx >= i0:
                secs[cur] += 1
            is_decl = idx < i0 or re.match(r'^\s*(?:str|num|date)\s', t) is not None
            for n in range(x, y + 1):
                if n in exec_set:
                    continue
                if is_decl and 1 <= n <= src_line_count and x == y:
                    phantom_decl.add(n)          # 선언 줄(D 스펙 등)을 가리키는 앵커
                else:
                    phantom.add(n)
    noanch = [k for k, v in secs.items() if v == 0]
    L.check('노드 섹션마다 앵커 1건 이상', not noanch, str(noanch))
    qh = [t.strip()[:44] for t in body if '(쿼리ID' in t and not A2.search(t)]
    L.check('쿼리ID 머리마다 앵커', not qh, str(qh[:4]))
    L.check('팬텀 앵커 0건 (실행행이 아닌 줄을 가리킴)', not phantom, str(sorted(phantom)[:10]))
    L.out('       선언 줄을 가리키는 앵커 %d줄(실행행 밖, 선언부에서만 허용)' % len(phantom_decl))
    noanc, above = [], False
    for t in body:
        k = t.find('--')
        code, cmt = (t[:k], t[k:]) if k >= 0 else (t, '')
        s = code.strip()
        if not s:
            above = bool(cmt and A2.search(cmt)) or (above and bool(cmt))   # 윗줄로 올린 주석의 앵커
            continue
        if NODE.match(t) or s.startswith('(쿼리ID') or s.startswith('OUTPUTMAP') or set(s) <= set('-─') or s.startswith('◎'):
            above = False
            continue
        if re.match(r'^(IF|EXEC|CALL|FOR)\b', s) or ':=' in s:
            if not A2.search(cmt) and not above:
                noanc.append(s[:50])
        above = False
    L.check('조건, 대입, 호출 문장마다 앵커', not noanc, '%d건 %s' % (len(noanc), noanc[:4]))
    BLOCKS = split_blocks(body)
    _sql_quality(L, BLOCKS, EXEC1, ex[i0:])
    return L


def _dw(s):
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in s)
