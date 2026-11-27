# -*- coding: utf-8 -*-
"""규칙 기반 설계 생성 — 원문만으로 뜻이 정해지는 문장만 옮긴다.
   정해지지 않는 문장은 옮기지 않고 원문을 그대로 실어 「보류」로 남긴다(차단 이슈 등재)."""
import re

from . import rpgparse
from .core import anchor, lref
from .rpgparse import CMP, IO_OPS

OPEN_IF = re.compile(r'^IF(EQ|NE|GT|LT|GE|LE)?$')
OPEN_DO = re.compile(r'^(DO|DOW|DOU|FOR)(EQ|NE|GT|LT|GE|LE)?$')
OPEN_SEL = ('SELEC', 'SELECT')
CLOSE = ('END', 'ENDIF', 'ENDDO', 'ENDSL', 'ENDCS', 'ENDFOR')
WHEN = re.compile(r'^(WH|WHEN)(EQ|NE|GT|LT|GE|LE)?$')
NUM_LIT = re.compile(r'^-?\d+(\.\d+)?$')
TOK = re.compile(r"\s*('(?:[^']|'')*'|\*[A-Z][A-Z0-9]*|[A-Z#@$][A-Z0-9_#@$]*|\d+(?:\.\d+)?|<>|<=|>=|[=<>+\-*/(),])", re.I)

T_IO = '파일 읽기와 쓰기'
T_LOOP = '반복 구간'
T_IND = '표시등 조건'
T_CALL = '외부 프로그램 호출'
T_KEY = '키 목록'
T_SQL = '내장 SQL'
T_JUMP = '건너뛰기'
T_DEF = '정의 미확보'
T_ETC = '규칙 밖 문장'
WHY = {
    T_IO: '파일을 읽거나 쓰는 문장이다. 어느 테이블을 어떤 조건으로 한 번에 조회하거나 고칠지는 앞뒤 흐름을 해석해야 정해진다.',
    T_LOOP: '되풀이 구간이다. 한 번에 모아 조회하는 SQL 로 바꿀지 줄마다 처리할지는 원문만으로 정해지지 않는다.',
    T_IND: '표시등(인디케이터) 값에 따라 실행되는 문장이다. 그 표시등을 켠 문장과 묶어 조건식으로 바꿔야 하는데 묶는 범위가 원문만으로 정해지지 않는다.',
    T_CALL: '외부 프로그램을 부르는 문장이다. 매개변수 이름과 주고받는 방향은 그 모듈의 원본 정의를 보아야 정해진다.',
    T_KEY: '파일을 읽을 때 쓰는 키 묶음 정의다. 그 키를 쓰는 읽기 문장이 확정될 때 조회 조건으로 함께 들어간다.',
    T_SQL: '소스에 들어 있는 SQL 문장이다. 테이블과 컬럼 이름을 새 이름으로 바꾸는 일이 남아 있다.',
    T_JUMP: '다른 줄로 건너뛰는 문장이다. 건너뛰는 범위를 조건과 종료로 바꿔야 하는데 범위가 원문만으로 정해지지 않는다.',
    T_DEF: '이 문장이 쓰는 항목의 길이나 자료형 정의를 찾지 못했다. 정의 없이 옮기면 자르는 자리와 버리는 소수가 달라질 수 있다.',
    T_ETC: '정해 둔 변환 규칙에 없는 문장이다.',
}
ASK = {T_IO: '설계자', T_LOOP: '설계자', T_IND: '설계자', T_CALL: '모듈 소유자', T_KEY: '설계자', T_SQL: 'DA',
       T_JUMP: '설계자', T_DEF: 'DA', T_ETC: '설계자'}


def tree(stmts):
    """문장 목록을 블록 나무로. 노드 : ('s', stmt) / ('b', 종류, 머리, [(가름 문장|None, [자식])], 끝 문장)"""
    root = []
    stack = [(None, None, [(None, root)])]
    for s in stmts:
        op = s.op
        cur = stack[-1][2][-1][1]
        kind = None
        if s.kind == 'op':
            if OPEN_IF.match(op):
                kind = 'IF'
            elif OPEN_DO.match(op):
                kind = 'DO'
            elif op in OPEN_SEL:
                kind = 'SEL'
            elif op.startswith('CAS') and stack[-1][0] != 'CAS':
                kind = 'CAS'
        if kind:
            parts = [(None, [])]
            stack.append((kind, s, parts))
            if kind == 'CAS':
                parts[0][1].append(('s', s))
            continue
        top = stack[-1]
        if s.kind == 'op' and op in CLOSE and top[0] is not None:
            stack.pop()
            stack[-1][2][-1][1].append(('b', top[0], top[1], top[2], s))
            continue
        if s.kind == 'op' and top[0] == 'IF' and op in ('ELSE', 'ELSEIF'):
            top[2].append((s, []))
            continue
        if s.kind == 'op' and top[0] == 'SEL' and (WHEN.match(op) or op == 'OTHER'):
            top[2].append((s, []))
            continue
        cur.append(('s', s))
    if len(stack) != 1:
        return None
    return root


def node_lines(n):
    if n[0] == 's':
        return list(n[1].lines)
    out = [] if n[1] == 'CAS' else list(n[2].lines)
    for sep, kids in n[3]:
        if sep is not None:
            out += sep.lines
        for k in kids:
            out += node_lines(k)
    out += n[4].lines
    return out


class Offline(object):
    def __init__(self, facts):
        self.f = facts
        self.p = facts.p
        self.nm = facts.namer
        self.ledger = {}
        self.issues = []
        self.used = {}            # AS-IS 이름 -> 첫 사용 라인
        self.assigned = set()
        self.risk = {'조건': [], '계산': [], '반복': [], '대입': [], '파일': []}
        self.branches = []
        self.reason = ''
        self.nodes = []
        self.nodeno = {}          # 서브루틴 이름 -> (번호, 노드명)
        self.rt_checks = []       # 기계 재역변환용 (종류, 라인, 원본 값, 옮긴 값)

    # ---------------------------------------------------------------- 보류
    def hold(self, lines, title, extra=''):
        lines = sorted(set(lines))
        why = WHY[title] + ((' ' + extra) if extra else '')
        last = self.cur_body[-1] if self.cur_body else None
        if last is not None and last.get('t') == 'hold' and last['title'] == title and last['ind'] == self.ind \
                and last['why'] == why:
            iss = self.issues[last['issue'] - 1]
            iss['lines'] = sorted(set(iss['lines'] + lines))
            last['lines'] = iss['lines']
        else:
            iss = dict(no=len(self.issues) + 1, lines=lines, title=title, why=why, ask=ASK[title], node=self.cur_no)
            self.issues.append(iss)
            self.cur_body.append(dict(t='hold', issue=iss['no'], lines=lines, title=title, why=why, ask=ASK[title],
                                      ind=self.ind))
        for n in lines:
            self.ledger[n] = ('보류', '이슈 #%d' % iss['no'], title + '. 확정해 쓰지 못한 구간이다')
        key = {T_IO: '파일', T_LOOP: '반복'}.get(title)
        if key:
            self.risk[key].append((lines[:1], '보류 #%d' % iss['no'], '확정 설계를 쓰지 않았다. 확인 필요(%s)' % ASK[title]))

    def code(self, text, lines, note='', why=None):
        self.cur_body.append(dict(t='code', code=' ' * self.ind + text, cmt=((note + ' ') if note else '') + anchor(lines),
                                  lines=sorted(set(lines))))
        for n in lines:
            self.ledger[n] = ('이관', self.cur_no, why or text.strip())

    # ---------------------------------------------------------------- 피연산자와 식
    def opnd(self, tok, line):
        t = tok.strip()
        u = t.upper()
        if not t:
            return None
        if t.startswith("'"):
            return t if '"' not in t else None
        if NUM_LIT.match(t):
            return t
        if u in ('*BLANK', '*BLANKS'):
            return "' '"
        if u in ('*ZERO', '*ZEROS'):
            return '0'
        if u.startswith('*') or ',' in u or '(' in u or not rpgparse.NAME_RE.match(u):
            self.reason = '항목 %s 는 규칙으로 옮기지 않는 표기다.' % t
            return None
        if self.f.finfo(u) is None:
            self.reason = '항목 %s 의 정의를 찾지 못했다.' % u
            self.reason_def = True
            return None
        tobe, kind, col = self.nm.info(u)
        if kind.startswith('X'):
            self.reason = '항목 %s 는 매핑에서 삭제된 컬럼이다. 대체 정의 : %s' % (u, (col.bdef or '없음')[:60])
            return None
        self.used.setdefault(u, line)
        return tobe

    def is_blank(self, tok):
        u = tok.strip().upper()
        return u in ('*BLANK', '*BLANKS') or re.match(r"^'\s*'$", u) is not None

    def cmp(self, f1, opx, f2, line):
        if self.is_blank(f2) or self.is_blank(f1):
            other = f1 if self.is_blank(f2) else f2
            a = self.opnd(other, line)
            if a is None or opx not in ('EQ', 'NE'):
                self.reason = self.reason or '공백과의 크기 비교는 규칙으로 옮기지 않는다.'
                return None
            return "TRIM(NVL(%s,'')) IS %sNULL" % (a, '' if opx == 'EQ' else 'NOT ')
        a, b = self.opnd(f1, line), self.opnd(f2, line)
        if a is None or b is None:
            return None
        return '%s %s %s' % (a, CMP[opx], b)

    def expr(self, text, line):
        """RPG IV 자유식. 내장함수, 표시등, 배열은 옮기지 않는다(None)."""
        text = re.sub(r'%TRIM\(\s*([A-Z#@$][A-Z0-9_#@$]*)\s*\)', r'TRIM(\1)', text, flags=re.I)
        text = re.sub(r'%SUBST\(\s*([A-Z#@$][A-Z0-9_#@$]*)\s*:\s*(\d+)\s*:\s*(\d+)\s*\)', r'SUBSTR(\1,\2,\3)', text, flags=re.I)
        if '%' in text or ':' in text or '"' in text:
            self.reason = '식에 규칙으로 옮기지 않는 내장함수나 표기가 있다.'
            return None
        toks, pos = [], 0
        text = text.strip()
        while pos < len(text):
            m = TOK.match(text, pos)
            if not m:
                self.reason = '식을 낱말로 가르지 못했다.'
                return None
            toks.append(m.group(1))
            pos = m.end()
        out, i = [], 0
        while i < len(toks):
            t = toks[i]
            u = t.upper()
            if u in ('AND', 'OR', 'NOT', 'TRIM', 'SUBSTR') or t in ('(', ')', ',', '+', '-', '*', '/', '=', '<>', '<', '>', '<=', '>='):
                out.append(u if u in ('AND', 'OR', 'NOT', 'TRIM', 'SUBSTR') else t)
            elif i + 2 < len(toks) and toks[i + 1] in ('=', '<>') and self.is_blank(toks[i + 2]):
                a = self.opnd(t, line)
                if a is None:
                    return None
                out.append("TRIM(NVL(%s,'')) IS %sNULL" % (a, '' if toks[i + 1] == '=' else 'NOT '))
                i += 3
                continue
            else:
                if self.is_blank(t):
                    self.reason = '공백과의 비교 모양이 규칙 밖이다.'
                    return None
                a = self.opnd(t, line)
                if a is None:
                    return None
                out.append(a)
            i += 1
        # 값 둘이 연산자 없이 맞닿으면 식이 깨진 것이다(줄이 잘렸거나 규칙 밖 표기) : 옮기지 않는다
        prev_val = False
        for i, t in enumerate(out):
            is_op = t in ('AND', 'OR', 'NOT', '+', '-', '*', '/', '=', '<>', '<', '>', '<=', '>=', ',', '(')
            is_fn = t in ('TRIM', 'SUBSTR')
            if t == '(' and i and out[i - 1] in ('TRIM', 'SUBSTR'):
                prev_val = False
                continue
            if not is_op and t != ')' and prev_val:
                self.reason = '식의 값 둘이 연산자 없이 맞닿아 있다.'
                return None
            if t == '(' and prev_val:
                self.reason = '식에 규칙 밖 호출 표기가 있다.'
                return None
            prev_val = (not is_op and not is_fn) or t == ')'
        if out and out[-1] in ('AND', 'OR', 'NOT', '+', '-', '*', '/', '=', '<>', '<', '>', '<=', '>='):
            self.reason = '식이 연산자로 끝난다.'
            return None
        s = ' '.join(out)
        s = s.replace('( ', '(').replace(' )', ')').replace(' ,', ',')
        return re.sub(r'\b(TRIM|SUBSTR) \(', r'\1(', s)

    def cond_of(self, h):
        if h.ext.strip():
            text = h.ext.strip() + ''.join(' ' + c.ext.strip() for c in h.cont)
            return self.expr(text, h.no)
        if not h.opx:
            self.reason = '조건 모양이 규칙 밖이다.'
            return None
        parts = [self.cmp(h.f1, h.opx, h.f2, h.no)]
        for c in h.cont:
            if not c.opx:
                self.reason = '조건 계속행 모양이 규칙 밖이다.'
                return None
            parts.append(('AND ' if c.op.startswith('AND') else 'OR ') + (self.cmp(c.f1, c.opx, c.f2, c.no) or '\0'))
        if any(x is None or '\0' in x for x in parts):
            return None
        return ' '.join(parts)

    # ---------------------------------------------------------------- 대입과 계산
    def dec_of(self, tok):
        t = tok.strip()
        if t.upper() in ('*ZERO', '*ZEROS'):
            return 0
        if NUM_LIT.match(t):
            return len(t.split('.')[1]) if '.' in t else 0
        d = self.f.finfo(t.upper())
        return d[1] if d else None

    def assign(self, h):
        """대입·계산 문장을 (우변 식, 설명) 으로. 옮기지 못하면 None."""
        op, res = h.op, h.res
        r = self.f.finfo(res) if res else None
        if op in ('EVAL', 'EVALR'):
            text = h.ext.strip() + ''.join(' ' + c.ext.strip() for c in h.cont)
            if '=' not in text:
                return None
            res, rhs = text.split('=', 1)
            res = res.strip().upper()
            r = self.f.finfo(res) if rpgparse.NAME_RE.match(res) else None
            if r is None:
                self.reason, self.reason_def = '항목 %s 의 정의를 찾지 못했다.' % res, True
                return None
            e = self.expr(rhs, h.no)
            if e is None:
                return None
            if r[1] is None:
                bare = re.sub(r"'[^']*'", "''", e)
                if re.search(r'[\-*/]', bare):
                    self.reason = '문자 항목에 계산식을 넣는 문장은 규칙으로 옮기지 않는다.'
                    return None
                if '+' in bare:
                    parts, cur, q = [], '', False
                    for ch in e:
                        if ch == "'":
                            q = not q
                        if ch == '+' and not q:
                            parts.append(cur.strip())
                            cur = ''
                        else:
                            cur += ch
                    parts.append(cur.strip())
                    return res, 'SUBSTR(%s, 1, %d)' % (' || '.join(parts), r[0]), '이어 붙인 뒤 %d 자까지만 담는다' % r[0]
                return res, e, '문자 대입'
            if h.half:
                self.reason = '반올림이 붙은 식 대입은 규칙으로 옮기지 않는다.'
                return None
            if '*' in rhs or '/' in rhs:
                return res, 'TRUNC(%s, %d)' % (e, r[1]), '결과 소수 %d 자리, 남는 소수는 버린다' % r[1]
            return res, e, ''
        if not res or r is None:
            self.reason, self.reason_def = '결과 항목 %s 의 정의를 찾지 못했다.' % (res or '(없음)'), True
            return None
        rlen, rdec = r[0], r[1]
        f2u = h.f2.strip().upper()
        if op == 'CLEAR':
            return res, ("' '" if rdec is None else '0'), 'AS-IS CLEAR'
        if op in ('MOVE', 'MOVEL'):
            if f2u in ('*BLANK', '*BLANKS'):
                if rdec is not None:
                    self.reason = '숫자 항목에 공백을 넣는 문장이다.'
                    return None
                return res, "' '", 'AS-IS *BLANKS'
            if f2u in ('*ZERO', '*ZEROS'):
                if rdec is not None:
                    return res, '0', 'AS-IS *ZEROS'
                if rlen > 30:
                    return None
                return res, "'%s'" % ('0' * rlen), '문자 %d 자리에 0' % rlen
            if h.f2.strip().startswith("'"):
                lit = h.f2.strip()
                n = rpgparse.host_len(lit[1:-1])          # AS/400 바이트 길이(한글 2 자리 + 앞뒤 시프트 자리)
                if rdec is not None:
                    self.reason = '숫자 항목에 문자 상수를 넣는 문장이다.'
                    return None
                if not lit.isascii() and n != rlen:
                    self.reason = ('한글 상수(원본 %d 바이트)를 %d 바이트 항목에 넣는다. 원본은 바이트 자리로 남는 부분을 '
                                   '그대로 두는데 새 시스템은 글자 수로 세므로 자리를 그대로 옮길 수 없다.' % (n, rlen))
                    return None
                src, slen = lit, n
            elif NUM_LIT.match(h.f2.strip()):
                if rdec is None or rdec != 0 or '.' in h.f2 or len(h.f2.strip().lstrip('-')) > rlen:
                    self.reason = '숫자 상수를 자리 맞춤으로 옮기는 문장이라 규칙으로 옮기지 않는다.'
                    return None
                return res, h.f2.strip(), ''
            else:
                s = self.f.finfo(f2u)
                src = self.opnd(h.f2, h.no)
                if src is None or s is None:
                    return None
                slen, sdec = s[0], s[1]
                if (sdec is None) != (rdec is None):
                    self.reason = '문자와 숫자 사이의 자리 옮김이다. 자릿수와 부호 처리를 해석해야 한다.'
                    return None
                if sdec is not None:
                    if sdec == rdec and slen <= rlen:
                        return res, src, ''
                    self.reason = '숫자 항목 사이의 자리 옮김인데 자릿수가 다르다(%d,%d 에서 %d,%d).' % (slen, sdec, rlen, rdec)
                    return None
            tobe_res = self.nm.name(res)
            side = '왼쪽 맞춤' if op == 'MOVEL' else '오른쪽 맞춤'
            if slen == rlen:
                return res, src, ''
            if op == 'MOVEL':
                if slen > rlen:
                    return res, 'SUBSTR(%s, 1, %d)' % (src, rlen), '%s %d 자에서 앞 %d 자' % (side, slen, rlen)
                return res, '%s || SUBSTR(%s, %d)' % (src, tobe_res, slen + 1), \
                    '%s %d 자를 %d 자 항목 앞에, 뒤 %d 자는 그대로' % (side, slen, rlen, rlen - slen)
            if slen > rlen:
                return res, 'SUBSTR(%s, %d, %d)' % (src, slen - rlen + 1, rlen), '%s %d 자에서 뒤 %d 자' % (side, slen, rlen)
            return res, 'SUBSTR(%s, 1, %d) || %s' % (tobe_res, rlen - slen, src), \
                '%s %d 자를 %d 자 항목 뒤에, 앞 %d 자는 그대로' % (side, slen, rlen, rlen - slen)
        if rdec is None:
            self.reason = '문자 항목이 계산 결과를 받는 문장이다.'
            return None
        if op in ('Z-ADD', 'Z-SUB'):
            b = self.opnd(h.f2, h.no)
            db = self.dec_of(h.f2)
            if b is None or db is None:
                return None
            e = b if op == 'Z-ADD' else '0 - %s' % b
            if db > rdec:
                return res, 'TRUNC(%s, %d)' % (e, rdec), '결과 소수 %d 자리, 남는 소수는 버린다' % rdec
            return res, e, ''
        if op in ('ADD', 'SUB', 'MULT', 'DIV'):
            f1 = h.f1.strip() or res
            a, b = self.opnd(f1, h.no), self.opnd(h.f2, h.no)
            da, db = self.dec_of(f1), self.dec_of(h.f2)
            if a is None or b is None or da is None or db is None:
                return None
            sym = {'ADD': '+', 'SUB': '-', 'MULT': '*', 'DIV': '/'}[op]
            e = '%s %s %s' % (a, sym, b)
            exact = (op in ('ADD', 'SUB') and max(da, db) <= rdec) or (op == 'MULT' and da + db <= rdec)
            if h.half:
                if exact:
                    return res, e, ''
                p10 = 10 ** rdec
                if rdec:
                    e2 = 'SIGN(%s) * TRUNC(ABS(%s) * %d + 0.5) / %d' % (e, e, p10, p10)
                else:
                    e2 = 'SIGN(%s) * TRUNC(ABS(%s) + 0.5)' % (e, e)
                return res, e2, '반올림 표시 H, 결과 소수 %d 자리' % rdec
            if exact:
                return res, e, ''
            return res, 'TRUNC(%s, %d)' % (e, rdec), '결과 항목 %d,%d 자리, 남는 소수는 버린다' % (rlen, rdec)
        return None

    # ---------------------------------------------------------------- 문장과 블록
    def stmt(self, s):
        self.reason, self.reason_def = '', False
        op = s.op
        if s.kind == 'sql':
            return self.hold(s.lines, T_SQL)
        if s.kind in ('none', 'cont'):
            return self.hold(s.lines, T_ETC, '연산 자리가 빈 줄이다.')
        if op in ('BEGSR', 'ENDSR'):
            for n in s.lines:
                self.ledger[n] = ('이관', self.cur_no, '노드 %s 의 머리와 끝' % self.cur_no)
            return
        if op == 'PLIST':
            if s.f1.upper() == '*ENTRY':
                for n in s.lines:
                    self.ledger[n] = ('이관', '1', '진입 매개변수. 파라메터 절이 받는다')
                return
            return self.hold(s.lines, T_CALL, '호출 매개변수 목록 %s.' % s.f1)
        if op == 'KLIST':
            return self.hold(s.lines, T_KEY)
        if op in ('DEFN', 'DEFINE'):
            for n in s.lines:
                self.ledger[n] = ('이관', '1', '항목 정의. 작업 변수 선언이 받는다')
            return
        if s.cond or s.lvl:
            return self.hold(s.lines, T_IND, '조건 표시등 %s.' % (s.cond or s.lvl))
        if op in IO_OPS:
            return self.hold(s.lines, T_IO)
        if op in ('CALL', 'CALLB', 'CALLP', 'PARM'):
            return self.hold(s.lines, T_CALL, '대상 %s.' % (s.f2 or s.ext).strip())
        if op in ('GOTO', 'TAG', 'ITER', 'LEAVE', 'LEAVESR') or op.startswith('CAB'):
            return self.hold(s.lines, T_JUMP)
        if s.rind and op not in ('SETON', 'SETOF', 'SETOFF'):
            return self.hold(s.lines, T_IND, '결과 표시등 %s 를 켜는 문장이다.' % s.rind)
        if op == 'EXSR':
            tgt = s.f2.upper()
            if tgt not in self.nodeno:
                return self.hold(s.lines, T_ETC, '부르는 서브루틴 %s 를 소스에서 찾지 못했다.' % tgt)
            no, name = self.nodeno[tgt]
            self.rt_checks.append(('호출', s.no, tgt, name))
            return self.code('EXEC %s %s' % (no, name), s.lines, why='EXEC %s %s' % (no, name))
        if op in ('RETRN', 'RETURN') and not s.ext.strip():
            return self.code('RETURN', s.lines)
        if op in ('SETON', 'SETOF', 'SETOFF'):
            if s.rind.replace(' ', '') == 'LR' and op == 'SETON':
                for n in s.lines:
                    self.ledger[n] = ('무관', '-', '프로그램 종료 표시등 LR 이다. 새 서비스는 처리가 끝나면 그대로 끝난다')
                return
            return self.hold(s.lines, T_IND, '표시등 %s 를 바꾸는 문장이다.' % s.rind)
        if op in ('MOVE', 'MOVEL', 'Z-ADD', 'Z-SUB', 'ADD', 'SUB', 'MULT', 'DIV', 'EVAL', 'EVALR', 'CLEAR'):
            got = self.assign(s)
            if got is None:
                return self.hold(s.lines, T_DEF if self.reason_def else T_ETC, self.reason)
            res, rhs, note = got
            tobe = self.nm.name(res)
            self.used.setdefault(res, s.no)
            self.assigned.add(res)
            self.code('%s := %s' % (tobe, rhs), s.lines, note)
            self.rt_checks.append(('대입', s.no, res, tobe))
            key = '계산' if op in ('ADD', 'SUB', 'MULT', 'DIV', 'EVAL', 'EVALR', 'Z-ADD', 'Z-SUB') else '대입'
            self.risk[key].append((s.lines, '%s := %s' % (tobe, rhs), note or '같은 값을 같은 항목에 넣는다'))
            return
        return self.hold(s.lines, T_ETC, '연산 %s.' % op)

    def walk(self, nodes):
        for n in nodes:
            if n[0] == 's':
                self.stmt(n[1])
                continue
            kind, head, parts, end = n[1], n[2], n[3], n[4]
            self.reason, self.reason_def = '', False
            if kind in ('DO', 'CAS'):
                self.hold(node_lines(n), T_LOOP if kind == 'DO' else T_JUMP)
                continue
            if head.cond or head.lvl:
                self.hold(node_lines(n), T_IND, '조건 표시등 %s 가 붙은 구간이다.' % (head.cond or head.lvl))
                continue
            if kind == 'IF':
                c = self.cond_of(head)
                if c is None or any(sep is not None and sep.op == 'ELSEIF' for sep, _ in parts):
                    title = T_DEF if self.reason_def else (T_IND if '*IN' in (head.ext + head.f1 + head.f2).upper() else T_ETC)
                    self.hold(node_lines(n), title, self.reason or '조건식을 규칙으로 옮기지 못했다.')
                    continue
                self.code('IF (%s)' % c, head.lines)
                self.risk['조건'].append((head.lines, 'IF (%s)' % c, '비교 연산자와 양쪽 항목을 그대로 옮겼다'))
                self.branches.append((head.lines, c))
                self.rt_checks.append(('분기', head.no, len(parts), len(parts)))
                for sep, kids in parts:
                    if sep is not None:
                        self.code('ELSE', sep.lines)
                    self.ind += 4
                    self.walk(kids)
                    self.ind -= 4
                self.code('ENDIF', end.lines)
                continue
            # SELECT : 겹친 IF / ELSE 로 편다
            whens = [(sep, kids) for sep, kids in parts if sep is not None]
            conds = []
            for sep, kids in whens:
                conds.append('' if sep.op == 'OTHER' else self.cond_of(sep))
            if any(c is None for c in conds) or parts[0][1] or not whens:
                self.hold(node_lines(n), T_DEF if self.reason_def else T_ETC, self.reason or '갈래 조건을 규칙으로 옮기지 못했다.')
                continue
            for n0 in head.lines:
                self.ledger[n0] = ('이관', self.cur_no, '여러 갈래의 머리. 아래 IF 와 ELSE 가 받는다')
            depth = 0
            base = self.ind
            for i, ((sep, kids), c) in enumerate(zip(whens, conds)):
                if c:
                    if i:
                        self.code('ELSE', sep.lines, why='앞 갈래가 아니면')
                        self.ind += 4
                        self.cur_body.append(dict(t='code', code=' ' * self.ind + 'IF (%s)' % c, cmt=anchor(sep.lines),
                                                  lines=sep.lines))
                    else:
                        self.code('IF (%s)' % c, sep.lines)
                    depth += 1
                    self.branches.append((sep.lines, c))
                    self.risk['조건'].append((sep.lines, 'IF (%s)' % c, '갈래 조건을 그대로 옮겼다'))
                else:
                    self.code('ELSE', sep.lines, why='나머지 갈래')
                self.ind += 4
                self.walk(kids)
                self.ind -= 4
            for i in range(depth):
                self.code('ENDIF', end.lines)
                if i < depth - 1:
                    self.ind -= 4
            self.ind = base

    # ---------------------------------------------------------------- 전체 조립
    def build(self, merge=None):
        """merge : {서브루틴 이름: 합쳐질 곳(서브루틴 이름 또는 None=메인라인)} — 노드로 세우지 않을 서브루틴."""
        p, f = self.p, self.f
        merge = dict(merge or {})
        order, dead = rpgparse.call_tree(p)
        merge = {k: v for k, v in merge.items() if k in p.subs and k not in dead}
        last_name = next((n for n in p.sub_order if n.upper() in ('@LAST', 'LAST')), None)

        def nname(n):
            n2 = re.sub(r'[^A-Z0-9]', '', n.upper())
            if not n2 or n2[0].isdigit():
                n2 = 'S' + n2                    # 노드명은 @ 뒤가 영문자로 시작해야 한다(검증기 규약)
            return '@' + n2

        plan = [('1', '@START', 0, None), ('2', '@MAIN', 0, None)]
        counters = {'2': 0}
        parent_no = {None: '2'}
        for name, depth, parent in order:
            if name == last_name:
                continue
            if name in merge:
                parent_no[name] = parent_no.get(parent, '2')
                continue
            pno = parent_no.get(parent, '2')
            counters[pno] = counters.get(pno, 0) + 1
            no = '%s.%d' % (pno, counters[pno])
            parent_no[name] = no
            plan.append((no, nname(name), no.count('.'), name))
            self.nodeno[name] = (no, nname(name))
        plan.append(('3', '@LAST', 0, last_name))
        if last_name:
            self.nodeno[last_name] = ('3', '@LAST')
        plan.sort(key=lambda x: [int(t) for t in x[0].split('.')])

        bodies = {}
        for no, name, depth, sub in plan:
            self.cur_no, self.cur_body, self.ind = no, [], 4
            if no == '1':
                bodies[no] = self.cur_body
                continue
            r = p.main if no == '2' else (p.subs.get(sub) if sub else None)
            if r is not None:
                t = tree(r.stmts)
                if t is None:
                    self.hold([n for s in r.stmts for n in s.lines], T_ETC, '블록의 시작과 끝 짝이 맞지 않는다.')
                    for s in r.stmts:
                        if s.op in ('BEGSR', 'ENDSR'):
                            self.ledger[s.no] = ('이관', no, '노드 %s 의 머리와 끝' % no)
                else:
                    self.walk(t)
            if no == '3' and not any(i.get('t') == 'code' and i['code'].strip() == 'RETURN' for i in self.cur_body):
                tail = (p.main.stmts[-1].lines if p.main.stmts else p.exec_lines[-1:])
                self.cur_body.append(dict(t='code', code='    RETURN', cmt='처리 끝 ' + anchor(tail[-1:]), lines=tail[-1:]))
            for mname, into in merge.items():
                host = self.nodeno.get(into, ('2', '@MAIN'))[0] if into else '2'
                if host == no:
                    self.ind = 4
                    self.hold([n for s in p.subs[mname].stmts for n in s.lines], T_ETC,
                              '서브루틴 %s 는 이 노드의 조회에 합칠 대상인데 합친 설계가 아직 없다.' % mname)
            bodies[no] = self.cur_body
        # 닿지 않는 서브루틴
        dead_rows = []
        for name in dead:
            if name == last_name:
                continue
            r = p.subs[name]
            ls = [n for s in r.stmts for n in s.lines]
            for n in ls:
                self.ledger[n] = ('사장', '-', '부르는 곳이 없는 서브루틴 %s. 덮어쓰는 줄 근거 대신 호출 0건을 근거로 적는다' % name)
            dead_rows.append(dict(lines=ls, what='서브루틴 %s 는 소스 어디에서도 부르지 않는다(EXSR 0건).' % name))
        for n in p.exec_lines:
            if n not in self.ledger:
                self.ledger[n] = ('보류', '이슈 #0', '분류하지 못한 줄')

        # ------------------------------------------------------------ 파라메터와 작업 변수
        pin, pout, pnames = [], [], set()
        for asis, line in p.entry:
            a = asis.upper()
            pnames.add(a)
            typ = f.ptype(a)
            row = dict(name=self.nm.name(a), type=typ or 'VARCHAR(1)', biz=f.biz(a), asis=a, line=line)
            if typ is None:
                self.issues.append(dict(no=len(self.issues) + 1, lines=[line], title=T_DEF, node='1', ask='DA',
                                        why='진입 매개변수 %s 의 길이 정의를 찾지 못했다. 타입 표기는 확정값이 아니다.' % a))
            (pout if a in self.assigned else pin).append(row)
        vars_ = []
        for a, first in sorted(self.used.items(), key=lambda x: x[1]):
            if a in pnames:
                continue
            d = f.finfo(a)
            tobe = self.nm.name(a)
            line = d[2] if (d and d[2]) else first
            if d[1] is None:
                kw, init = 'str', 'NULL'
            else:
                kw, init = 'num', ('0.' + '0' * d[1]) if d[1] else '0'
            vars_.append(dict(kw=kw, name=tobe, init=init, biz=f.biz(a), asis=a, line=line))

        nodes = []
        for no, name, depth, sub in plan:
            body = bodies[no]
            if no == '1':
                desc, head = '매개변수와 작업 변수 준비', ['이 프로그램이 쓰는 작업 변수를 둔다.']
            elif no == '2':
                desc = '원본 메인라인 L%04d-L%04d' % (p.main.begin, p.main.end) if p.main.stmts else '원본 메인라인'
                head = ['원본 메인라인을 문장 순서대로 옮겼다.']
            elif sub:
                r = p.subs[sub]
                desc = '원본 서브루틴 %s L%04d-L%04d' % (sub, r.begin, r.end)
                head = ['원본 %s 를 문장 순서대로 옮겼다.' % sub]
            else:
                desc, head = '종료 처리', ['처리를 끝낸다. 원본에는 이름이 같은 서브루틴이 없다.']
            nh = sum(1 for i in body if i.get('t') == 'hold')
            if nh:
                head.append('★ 확정해 쓰지 못한 구간 %d 곳은 원문을 그대로 실었다(보류). 빠뜨린 것이 아니다.' % nh)
            nodes.append(dict(no=no, name=name, depth=depth, desc=desc, asis=sub or '-', head=head, body=body))

        design = dict(
            pgm=p.pgm, name=p.title or p.pgm, mode='offline',
            params=dict(input=pin, output=pout, listmap=None), vars=vars_, nodes=nodes,
            ledger=self.ledger, issues=self.issues, dead=dead_rows,
            ambig=[], overview=dict(summary='', subr={}), intent=dict(summary='', rules=[]), merge=merge,
            compare=[], risk=[], branches=self.branches, backtrans=[], mismatch=0, proposals=[], lineage=[],
            memo={}, sql_rows=[],
        )
        for key in ('조건', '계산', '반복', '대입', '파일'):
            rows = self.risk[key][:6]
            if not rows:
                design['risk'].append(dict(type=key, lines=[], tobe='해당없음', why='이 유형의 문장이 없다'))
            for lines, tobe, why in rows:
                design['risk'].append(dict(type=key, lines=lines, tobe=tobe, why=why))
        self._backtrans(design)
        return design

    def _backtrans(self, d):
        """기계 재역변환 : 만든 의사코드를 다시 읽어 원본 문장과 맞댄다(확정 구간만)."""
        p = self.p
        heads = {h.no: h for h in p.heads}
        code = {}
        for nd in d['nodes']:
            for it in nd['body']:
                if it.get('t') == 'code':
                    for n in it['lines']:
                        code.setdefault(n, []).append(it['code'].strip())
        mism = []
        n_call = n_asg = n_if = 0
        for kind, line, a, b in self.rt_checks:
            texts = code.get(line, [])
            h = heads.get(line)
            if kind == '호출':
                n_call += 1
                ok = any(t.startswith('EXEC ') and t.split()[-1] == b for t in texts) and h is not None and h.f2.upper() == a
            elif kind == '대입':
                n_asg += 1
                ok = any(t.split(':=')[0].strip() == b for t in texts if ':=' in t)
            else:
                n_if += 1
                ok = any(t.startswith('IF (') for t in texts)
            if not ok:
                mism.append('L%04d %s' % (line, kind))
        n_open = sum(1 for nd in d['nodes'] for it in nd['body'] if it.get('t') == 'code' and it['code'].strip().startswith('IF ('))
        n_close = sum(1 for nd in d['nodes'] for it in nd['body'] if it.get('t') == 'code' and it['code'].strip() == 'ENDIF')
        if n_open != n_close:
            mism.append('IF %d 개와 ENDIF %d 개' % (n_open, n_close))
        n_par = len(d['params']['input']) + len(d['params']['output'])
        if n_par != len(p.entry):
            mism.append('진입 매개변수 %d 개와 파라메터 %d 개' % (len(p.entry), n_par))
        n_hold = sum(len(i['lines']) for i in d['issues'])
        ok = '일치' if not mism else '불일치'
        d['backtrans'] = [
            dict(item='입출력', asis='진입 매개변수 %d 개' % len(p.entry), tobe='파라메터 %d 개' % n_par, result=ok),
            dict(item='분기 참과 거짓', asis='옮긴 조건문 %d 개' % n_if, tobe='IF %d 개, ENDIF %d 개' % (n_open, n_close), result=ok),
            dict(item='경계값', asis='비교 연산자 %d 곳' % n_if, tobe='연산자를 바꾸지 않고 옮겼다', result=ok),
            dict(item='갱신 대상행', asis='파일 문장은 보류 구간에 있다(%d 줄)' % n_hold, tobe='확정 설계를 쓰지 않았다', result='대상 아님'),
            dict(item='오류 경로', asis='서브루틴 호출 %d 곳' % n_call, tobe='EXEC %d 곳, 대입 %d 곳의 받는 항목 대조' % (n_call, n_asg), result=ok),
        ]
        d['mismatch'] = len(mism)
        d['mismatch_detail'] = mism
