# -*- coding: utf-8 -*-
"""RPG III / RPG IV 고정서식 소스 파서.

라인번호는 파일의 물리 줄 번호다(1부터). 「실행행」 판정은 검증기와 같은 식을 쓴다.
    len(ln) >= 7 and ln[5].upper() == 'C' and ln[6] != '*' and ln[7:].strip() != ''
"""
import os
import re
import unicodedata

OPS = {
    'CHAIN', 'READ', 'READE', 'READP', 'REDPE', 'READPE', 'READC', 'SETLL', 'SETGT', 'WRITE', 'UPDAT', 'UPDATE',
    'DELET', 'DELETE', 'EXCPT', 'EXCEPT', 'EXFMT', 'OPEN', 'CLOSE', 'UNLCK', 'UNLOCK', 'FEOD', 'COMIT', 'COMMIT',
    'ROLBK', 'ADD', 'SUB', 'MULT', 'DIV', 'MVR', 'SQRT', 'Z-ADD', 'Z-SUB', 'EVAL', 'EVALR', 'XFOOT', 'MOVE',
    'MOVEL', 'MOVEA', 'CAT', 'SUBST', 'CHECK', 'CHEKR', 'CHECKR', 'SCAN', 'XLATE', 'LOKUP', 'LOOKUP', 'COMP',
    'IF', 'IFEQ', 'IFNE', 'IFGT', 'IFLT', 'IFGE', 'IFLE', 'ANDEQ', 'ANDNE', 'ANDGT', 'ANDLT', 'ANDGE', 'ANDLE',
    'OREQ', 'ORNE', 'ORGT', 'ORLT', 'ORGE', 'ORLE', 'ELSE', 'ELSEIF', 'END', 'ENDIF', 'SELEC', 'SELECT', 'WHEN',
    'WHEQ', 'WHNE', 'WHGT', 'WHLT', 'WHGE', 'WHLE', 'WHENEQ', 'WHENNE', 'WHENGT', 'WHENLT', 'WHENGE', 'WHENLE',
    'OTHER', 'ENDSL', 'CAS', 'CASEQ', 'CASNE', 'CASGT', 'CASLT', 'CASGE', 'CASLE', 'ENDCS', 'CABEQ', 'CABNE',
    'CABGT', 'CABLT', 'CABGE', 'CABLE', 'DO', 'DOW', 'DOU', 'DOWEQ', 'DOWNE', 'DOWGT', 'DOWLT', 'DOWGE', 'DOWLE',
    'DOUEQ', 'DOUNE', 'DOUGT', 'DOULT', 'DOUGE', 'DOULE', 'ENDDO', 'FOR', 'ENDFOR', 'ITER', 'LEAVE', 'GOTO',
    'TAG', 'EXSR', 'BEGSR', 'ENDSR', 'CALL', 'CALLP', 'CALLB', 'PARM', 'PLIST', 'KLIST', 'KFLD', 'RETURN',
    'RETRN', 'OCCUR', 'DEFINE', 'DEFN', 'SETON', 'SETOF', 'SETOFF', 'CLEAR', 'RESET', 'TIME', 'IN', 'OUT',
    'DSPLY', 'DUMP', 'SORTA', 'TESTN', 'TESTB', 'BITON', 'BITOF', 'BITOFF', 'MHHZO', 'MHLZO', 'MLHZO', 'MLLZO',
    'FREE', 'ALLOC', 'DEALLOC', 'MONITOR', 'ENDMON', 'ON-ERROR', 'LEAVESR', 'ADDDUR', 'SUBDUR', 'EXTRCT', 'TEST',
}
EXT2 = {'EVAL', 'EVALR', 'IF', 'ELSEIF', 'DOU', 'DOW', 'WHEN', 'FOR', 'CALLP', 'RETURN'}
IO_OPS = {'CHAIN', 'READ', 'READE', 'READP', 'REDPE', 'READPE', 'READC', 'SETLL', 'SETGT', 'WRITE', 'UPDAT',
          'UPDATE', 'DELET', 'DELETE', 'EXCPT', 'EXCEPT', 'EXFMT', 'OPEN', 'CLOSE', 'UNLCK', 'UNLOCK', 'FEOD',
          'COMIT', 'COMMIT', 'ROLBK'}
CMP = {'EQ': '=', 'NE': '<>', 'GT': '>', 'LT': '<', 'GE': '>=', 'LE': '<='}
NAME_RE = re.compile(r'^[A-Z#@$][A-Z0-9_#@$]*$')


def read_text(path):
    """소스 파일을 읽는다. UTF-8(BOM 포함), CP949 순으로 시도한다."""
    raw = open(path, 'rb').read()
    for enc in ('utf-8-sig', 'cp949', 'euc-kr'):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace'), 'utf-8(대체문자)'


FILL = '\x01'


def expand(ln):
    """AS/400 칼럼 자리로 편다. 한글(2바이트 문자)은 두 자리를 차지하고, 한글이 이어진 덩어리 앞뒤에는
       시프트 문자 자리가 하나씩 있었다. 편 문자열을 칼럼으로 자른 뒤 unfill 로 채움 문자를 뺀다."""
    if ln.isascii():
        return ln
    out, wide = [], False
    for ch in ln:
        w = unicodedata.east_asian_width(ch) in ('W', 'F')
        if w != wide:
            out.append(FILL)
            wide = w
        out.append(ch)
        if w:
            out.append(FILL)
    return ''.join(out)


def host_len(text):
    """AS/400 에서 차지하던 바이트 수 : 한글 한 자 2, 한글 덩어리마다 앞뒤 시프트 2."""
    n, wide = 0, False
    for ch in text:
        w = unicodedata.east_asian_width(ch) in ('W', 'F')
        if w and not wide:
            n += 2
        n += 2 if w else 1
        wide = w
    return n


def unfill(s):
    return s.replace(FILL, '')


def is_exec(ln):
    return len(ln) >= 7 and ln[5].upper() == 'C' and ln[6] != '*' and ln[7:].strip() != ''


class Stmt(object):
    __slots__ = ('no', 'raw', 'lvl', 'cond', 'f1', 'op', 'opx', 'f2', 'res', 'flen', 'fdec', 'half', 'rind',
                 'ext', 'kind', 'cont', 'routine')

    def __init__(self, no, raw):
        self.no, self.raw = no, raw
        self.lvl = self.cond = self.f1 = self.op = self.opx = self.f2 = self.res = ''
        self.flen = self.fdec = None
        self.half = False
        self.rind = ''
        self.ext = ''
        self.kind = 'op'          # op | sql | cont | none
        self.cont = []            # 이어지는 줄(조건 계속, 식 계속, SQL 본문)
        self.routine = None

    @property
    def lines(self):
        return [self.no] + [c.no for c in self.cont]

    @property
    def last(self):
        return self.cont[-1].no if self.cont else self.no


class FileSpec(object):
    def __init__(self, name, no, ftype, add, keyed, device, kw):
        self.name, self.no, self.ftype, self.add, self.keyed, self.device, self.kw = \
            name, no, ftype, add, keyed, device, kw
        self.ops = {}             # 연산 -> [라인]


class Routine(object):
    def __init__(self, name, begin, end):
        self.name, self.begin, self.end = name, begin, end
        self.stmts = []
        self.calls = []           # EXSR 대상 (첫 등장 순)


class Program(object):
    def __init__(self):
        self.path = ''
        self.pgm = ''
        self.encoding = ''
        self.fmt = 'IV'
        self.lines = []           # 원문 줄 (index 0 = L0001)
        self.stmts = []           # 실행행 전부 (계속행 포함, 줄 단위)
        self.heads = []           # 문장 머리(계속행을 품은 Stmt)
        self.files = {}           # 이름 -> FileSpec
        self.defs = {}            # 필드 -> (전체자리수, 소수|None, 정의 라인, 근거)
        self.likes = {}
        self.entry = []           # *ENTRY PARM : (필드, 라인)
        self.plists = {}          # 이름 -> [(필드, f2, 라인)]
        self.klists = {}          # 이름 -> [(필드, 라인)]
        self.main = None
        self.subs = {}            # 이름 -> Routine
        self.sub_order = []
        self.calls_ext = []       # (모듈, 라인, plist 이름, [parm Stmt])
        self.free_lines = 0
        self.title = ''
        self.warnings = []

    def src(self, no):
        return self.lines[no - 1].rstrip('\r\n') if 1 <= no <= len(self.lines) else ''

    @property
    def exec_lines(self):
        return [s.no for s in self.stmts]


def detect_format(lines, path=''):
    iv = iii = 0
    has_d = False
    for ln in lines:
        if len(ln) < 7 or ln[6:7] == '*':
            continue
        sp = ln[5].upper()
        if sp == 'D':
            has_d = True
        if sp != 'C':
            continue
        if ln[25:35].strip().upper().split('(')[0] in OPS:
            iv += 1
        if ln[27:32].strip().upper() in OPS and not ln[25:27].strip():
            iii += 1
    if iv == iii:
        return 'IV' if (has_d or path.lower().endswith(('.rpgle', '.sqlrpgle'))) else 'III'
    return 'IV' if iv > iii else 'III'


class _L(str):
    """칼럼으로 자르면 채움 문자를 뺀 문자열을 돌려준다."""

    def __getitem__(self, k):
        return unfill(str.__getitem__(self, k))


def _int(s):
    s = s.strip()
    return int(s) if s.isdigit() else None


def parse(path):
    text, enc = read_text(path)
    p = Program()
    p.path, p.encoding = path, enc
    p.pgm = os.path.splitext(os.path.basename(path))[0].upper()
    p.lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    p.fmt = detect_format(p.lines, path)
    iv = p.fmt == 'IV'

    free = False
    prev_head = None
    in_sql = False
    for no, ln in enumerate(p.lines, 1):
        up = ln.upper()
        if up[6:11] == '/FREE':
            free = True
        elif up[6:15] == '/END-FREE':
            free = False
        elif free and ln.strip() and not ln.strip().startswith('//'):
            p.free_lines += 1
        if len(ln) < 7:
            continue
        sp = ln[5].upper()
        l = _L(expand(ln).ljust(100))
        # ------------------------------------------------------------ 머리 주석에서 프로그램명
        if not p.title and ln[6:7] == '*':
            m = re.search(r'(?:프로그램\s*명|PROGRAM[-_\s]*NAME|PGM[-_\s]*NAME|TITLE|업\s*무\s*명)\s*[:：]\s*(.+?)\s*\*?\s*$',
                          ln[7:], re.I)
            if m and m.group(1).strip(' *'):
                p.title = m.group(1).strip(' *')
        if ln[6:7] == '*':
            continue
        # ------------------------------------------------------------ F 스펙
        if sp == 'F':
            if iv:
                name, ftype, add = l[6:16].strip().upper(), l[16:17].upper(), l[19:20].upper() == 'A'
                keyed, dev, kw = l[33:34].upper() == 'K', l[35:42].strip().upper(), l[43:80].strip()
            else:
                name, ftype, add = l[6:14].strip().upper(), l[14:15].upper(), l[65:66].upper() == 'A'
                keyed, dev, kw = l[30:31].upper() == 'K', l[39:46].strip().upper(), l[52:65].strip()
            if name and NAME_RE.match(name) and ftype in 'IOUC':
                p.files[name] = FileSpec(name, no, ftype, add, keyed, dev, kw)
            continue
        # ------------------------------------------------------------ D 스펙 (RPG IV)
        if sp == 'D' and iv:
            nm = l[6:21].strip().upper()
            deft = l[23:25].strip().upper()
            frm, tol = l[25:32].strip(), l[32:39].strip()
            it, dc = l[39:40].strip().upper(), l[40:42].strip()
            kw = l[43:80].upper()
            if deft in ('PR', 'PI', 'C') or not nm or not NAME_RE.match(nm):
                continue
            lk = re.search(r'\bLIKE\(\s*([A-Z#@$][A-Z0-9_#@$]*)\s*\)', kw)
            if lk:
                p.likes[nm] = (lk.group(1), no)
                continue
            n = None
            if frm.isdigit() and tol.isdigit():
                n = int(tol) - int(frm) + 1
                if it == 'P':
                    n = n * 2 - 1
            elif tol.isdigit():
                n = int(tol)
            if n is not None:
                dec = int(dc) if dc.isdigit() else (0 if it in ('P', 'S', 'B', 'I', 'U') else None)
                p.defs.setdefault(nm, (n, dec, no, 'D'))
            elif deft == 'DS':
                p.defs.setdefault(nm, (None, None, no, 'DS'))
            continue
        # ------------------------------------------------------------ I 스펙 (RPG III 자료구조 하위 필드)
        if sp == 'I' and not iv:
            frm, to, dc, nm = l[43:47].strip(), l[47:51].strip(), l[51:52].strip(), l[52:58].strip().upper()
            if frm.isdigit() and to.isdigit() and NAME_RE.match(nm or '-'):
                n = int(to) - int(frm) + 1
                if l[42:43].upper() == 'P':
                    n = n * 2 - 1
                p.defs.setdefault(nm, (n, int(dc) if dc.isdigit() else None, no, 'I'))
            continue
        if sp != 'C' or not ln[7:].strip():
            continue
        # ------------------------------------------------------------ C 스펙
        s = Stmt(no, ln.rstrip())
        p.stmts.append(s)
        if ln[6:7] in ('/', '+'):
            s.kind = 'sql'
            body = ln[7:].strip().upper()
            if ln[6] == '/' and body.startswith('EXEC SQL'):
                in_sql = True
                prev_head = s
                p.heads.append(s)
            else:
                if prev_head is not None and in_sql:
                    s.kind = 'cont'
                    prev_head.cont.append(s)
                else:
                    p.heads.append(s)
                if ln[6] == '/' and body.startswith('END-EXEC'):
                    in_sql = False
            continue
        if iv:
            s.lvl, s.cond, s.f1 = l[6:8].strip(), l[8:11].strip(), l[11:25].strip()
            opfull = l[25:35].strip().upper()
            s.f2, s.res = l[35:49].strip(), l[49:63].strip().upper()
            s.flen, s.fdec, s.rind = _int(l[63:68]), _int(l[68:70]), l[70:76].strip()
            s.ext = l[35:80].rstrip()
            m = re.match(r'^([A-Z0-9\-]+)(?:\(([A-Z ]*)\))?$', opfull)
            s.op = m.group(1) if m else opfull
            s.half = bool(m and m.group(2) and 'H' in m.group(2))
        else:
            s.lvl, s.cond, s.f1 = l[6:8].strip(), l[8:17].strip(), l[17:27].strip()
            s.op = l[27:32].strip().upper()
            s.f2, s.res = l[32:42].strip(), l[42:48].strip().upper()
            s.flen, s.fdec = _int(l[48:51]), _int(l[51:52])
            s.half = l[52:53].upper() == 'H'
            s.rind = l[53:59].strip()
        if not s.op:
            s.kind = 'cont' if prev_head is not None else 'none'
            if prev_head is not None:
                prev_head.cont.append(s)
            else:
                p.heads.append(s)
            continue
        if s.op in EXT2 and iv:
            s.f2, s.res, s.flen, s.fdec, s.rind = '', '', None, None, ''
        else:
            s.ext = ''
        m = re.match(r'^(IF|AND|OR|DOW|DOU|WH|WHEN|CAS|CAB)(EQ|NE|GT|LT|GE|LE)$', s.op)
        if m:
            s.opx = m.group(2)
        # 조건 계속행(ANDxx / ORxx)은 앞 문장에 붙인다
        if re.match(r'^(AND|OR)(EQ|NE|GT|LT|GE|LE)$', s.op) and prev_head is not None:
            s.kind = 'cont'
            prev_head.cont.append(s)
            continue
        if s.op == 'PARM' and prev_head is not None and prev_head.op in ('PLIST', 'CALL', 'CALLB'):
            s.kind = 'cont'
            prev_head.cont.append(s)
        elif s.op == 'KFLD' and prev_head is not None and prev_head.op == 'KLIST':
            s.kind = 'cont'
            prev_head.cont.append(s)
        else:
            prev_head = s
            p.heads.append(s)
        if s.res and s.flen is not None and NAME_RE.match(s.res) and s.op not in ('PLIST', 'KLIST'):
            p.defs.setdefault(s.res, (s.flen, s.fdec, no, 'C'))
        if s.op in ('DEFN', 'DEFINE') and s.f1.upper() == '*LIKE' and s.res:
            p.likes[s.res] = (s.f2.upper(), no)

    # ---------------------------------------------------------------- 루틴 가르기
    p.main = Routine('(메인라인)', 0, 0)
    cur = p.main
    for h in p.heads:
        if h.op == 'BEGSR':
            nm = (h.f1 or h.f2).upper()
            cur = Routine(nm, h.no, h.no)
            p.subs[nm] = cur
            p.sub_order.append(nm)
        h.routine = cur.name
        for c in h.cont:
            c.routine = cur.name
        cur.stmts.append(h)
        if h.op == 'ENDSR':
            cur.end = h.last
            cur = p.main
    if p.main.stmts:
        p.main.begin, p.main.end = p.main.stmts[0].no, p.main.stmts[-1].last
    for r in [p.main] + [p.subs[n] for n in p.sub_order]:
        for h in r.stmts:
            tgt = None
            if h.op == 'EXSR':
                tgt = h.f2.upper()
            elif h.op.startswith('CAS') and h.res:
                tgt = h.res
            if tgt and tgt not in r.calls:
                r.calls.append(tgt)
            if h.op == 'PLIST':
                parms = [(c.res, c.f2, c.no) for c in h.cont]
                if h.f1.upper() == '*ENTRY':
                    p.entry = [(c.res, c.no) for c in h.cont if c.res]
                else:
                    p.plists[h.f1.upper()] = parms
            elif h.op == 'KLIST':
                p.klists[h.f1.upper()] = [((c.res or c.f2).upper(), c.no) for c in h.cont]
            elif h.op in ('CALL', 'CALLB'):
                p.calls_ext.append((h.f2.strip("'").upper(), h.no, h.res, h.cont))
            if h.op in IO_OPS:
                nm = h.f2.upper()
                if nm in p.files:
                    p.files[nm].ops.setdefault(h.op, []).append(h.no)
    for nm, (ref, no) in list(p.likes.items()):
        if nm not in p.defs and ref in p.defs:
            d = p.defs[ref]
            p.defs[nm] = (d[0], d[1], no, 'LIKE')
    if p.free_lines:
        p.warnings.append('자유형식(/FREE) 구간 %d줄은 분석 대상에서 빠진다. 고정서식 C 스펙만 읽는다.' % p.free_lines)
    return p


def call_tree(p):
    """메인라인에서 닿는 서브루틴을 첫 호출 순서로 편다. [(이름, 깊이, 부르는 쪽)] 과 닿지 않는 이름들."""
    seen, out = set(), []

    def walk(r, depth, parent):
        for nm in r.calls:
            if nm in seen or nm not in p.subs:
                continue
            seen.add(nm)
            out.append((nm, depth, parent))
            walk(p.subs[nm], depth + 1, nm)

    walk(p.main, 1, None)
    dead = [n for n in p.sub_order if n not in seen]
    return out, dead
