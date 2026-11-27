# -*- coding: utf-8 -*-
"""입력 세 가지(RPG 소스, PF/LF 정의, 매핑)를 맞대어 「사실」을 만든다.
   사실은 해석이 들어가지 않은 것만 담는다 : 파일과 테이블, 키, 필드 정의, 이름 대응, 실행행."""
import re
import unicodedata

from . import rpgparse
from .mapping import Namer, sql_type, NUMT

# 원문 인용에 들어 있으면 내장 검증기가 걸리는 낱말(검증기와 같은 목록)
QUOTE_BAD = ['등등', '이하 동일', 'TODO', '쿼리결과', '해당값', '위 SQL 참조', '위에서 정의한', '여기서 처리',
             '설명 생략', '이 부분은 생략', '…', '추정', '추측', '유추', '편의상', '으로 보인다', '로 보인다',
             '일 것으로', '아마', '임의로 정', '것으로 판단하여 진행', '짐작', 'ROUND(']
# 새로 쓰는 글(설명, 주석)에 나오면 안 되는 낱말과 구분자
TEXT_BAD = QUOTE_BAD + ['·', '→', '⇒', '・', 'ㆍ']
BAD_TOKENS = QUOTE_BAD


def dw(s):
    return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in s)


def anchor(lines, name=None):
    """라인 목록 -> '[AS-IS L0054-0055]' (떨어진 줄은 괄호를 나눈다)"""
    ls = sorted(set(int(x) for x in lines))
    runs, a, b = [], None, None
    for n in ls:
        if a is None:
            a = b = n
        elif n == b + 1:
            b = n
        else:
            runs.append((a, b))
            a = b = n
    if a is not None:
        runs.append((a, b))
    pre = ('%s ' % name) if name else ''
    return ' '.join('[AS-IS %sL%04d%s]' % (pre, x, ('-%04d' % y) if y != x else '') for x, y in runs)


def lref(lines):
    """분석서 표 안에서 쓰는 맨 라인 표기 'L0054-0055, L0060'"""
    return anchor(lines).replace('[AS-IS ', '').replace(']', '').replace(' L', ', L')


class Facts(object):
    def __init__(self, prog, dds, mapping, log=None, names=None):
        self.p, self.dds, self.m = prog, (dds if dds is not None else {}), mapping
        self.log = log or (lambda s: None)
        self.files = []           # 표 행 dict
        self.tables = []          # 프로그램이 쓰는 TO-BE 테이블(매핑에 실재)
        self.rec2file = {}
        self.fieldsrc = {}        # 파일 필드 -> (길이, 소수|None, 설명, 파일)
        self.unresolved = []      # 정의를 찾지 못한 파일
        self._files()
        self.namer = Namer(mapping, self.tables, names)
        self.quote_cut = set()

    # ---------------------------------------------------------------- 파일과 테이블
    def _files(self):
        p = self.p
        for nm, f in p.files.items():
            if f.device not in ('DISK', ''):
                self.files.append(dict(name=nm, use=f.ftype, kind=f.device, base='-', keys='-', table='-',
                                       owner='-', tkind='-', line=f.no, ops=f.ops, note='화면 또는 출력 장치'))
                continue
            d = self.dds.get(nm)
            base, kind, keys, note = nm, '-', '-', ''
            if d is not None:
                kind = d.kind
                base = d.base
                keys = ', '.join(k + (' 내림차순' if desc else '') for k, desc in d.keys) or '-'
                if d.record:
                    self.rec2file[d.record] = nm
                src = d if d.fields else self.dds.get(base)
                if src is not None:
                    for fn, (ln, dt, dc, tx) in src.fields.items():
                        self.fieldsrc.setdefault(fn, (ln, dc, tx, nm))
                elif kind == 'LF':
                    note = '기반 물리파일 %s 의 정의 미확보' % base
            else:
                note = 'PF/LF 정의 미확보'
            t = self.m.table(base)
            if t is None:
                self.unresolved.append(nm)
                self.files.append(dict(name=nm, use=f.ftype, kind=kind, base=base, keys=keys, table='-', owner='-',
                                       tkind='매핑 없음', line=f.no, ops=f.ops,
                                       note=(note + ' ' if note else '') + '매핑문서에 테이블 %s 없음' % base))
                continue
            if base not in self.tables:
                self.tables.append(base)
            self.files.append(dict(name=nm, use=f.ftype, kind=kind, base=base, keys=keys, table=base,
                                   owner=t['owner'], tkind=t['tkind'], line=f.no, ops=f.ops, note=note or '-'))
            if d is None or (d.kind == 'LF' and not self.dds.get(base)):
                for ac, c in t['acols'].items():       # 정의가 없으면 매핑의 AS-IS 정의를 쓴다
                    if c.alen.isdigit():
                        isnum = c.atype in NUMT
                        self.fieldsrc.setdefault(ac, (int(c.alen), (int(c.adec) if c.adec.isdigit() else 0)
                                                      if isnum else None, c.attr, nm))

    # ---------------------------------------------------------------- 필드 정의
    def finfo(self, name):
        """(길이, 소수|None, 정의 라인|None, 근거) 또는 None"""
        name = name.upper()
        d = self.p.defs.get(name)
        if d and d[0] is not None:
            return d
        f = self.fieldsrc.get(name)
        if f and f[0] is not None:
            return (f[0], f[1], None, 'F')
        return None

    def biz(self, asis):
        """업무명 : 매핑 속성명, 없으면 DDS 설명, 그것도 없으면 AS-IS 이름."""
        tobe, kind, col = self.namer.info(asis)
        t = (col.attr if col is not None else '') or (self.fieldsrc.get(asis.upper(), (0, 0, '', ''))[2])
        t = re.sub(r'[.,:;()\[\]]', ' ', t or '').strip()
        t = re.sub(r'\s+', ' ', t)
        while dw(t) > 20:
            t = t[:-1]
        return t or asis.upper()

    def ptype(self, asis):
        tobe, kind, col = self.namer.info(asis)
        if col is not None and kind in ('A', 'B'):
            return sql_type(col)
        d = self.finfo(asis)
        if d is None:
            return None
        if d[1] is None:
            return 'VARCHAR(%d)' % d[0]
        return 'NUMBER(%d,%d)' % (d[0], d[1]) if d[1] else 'NUMBER(%d)' % d[0]

    # ---------------------------------------------------------------- 원문 인용
    def quote(self, no):
        """원본 그 줄을 그대로. 금지 낱말이 주석 자리에 있으면 코드 자리까지만 인용한다."""
        raw = self.p.src(no).rstrip()
        if no in self.quote_cut or any(b in raw for b in BAD_TOKENS):
            from .rpgparse import expand, unfill
            cut = unfill(expand(raw)[:80 if self.p.fmt == 'IV' else 59]).rstrip()
            self.quote_cut.add(no)
            return cut
        return raw
