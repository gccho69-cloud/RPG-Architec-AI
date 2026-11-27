# -*- coding: utf-8 -*-
"""AS-IS / TO-BE 매핑 워크북 적재와 변수 명명.

머리글은 두 판을 모두 받는다.
  새 판 : 테이블구분 컬럼구분 OWNER 테이블명 A_컬럼명 B_컬럼명 속성명 B_데이터타입 ... B_컬럼정의
  옛 판 : A_테이블명 B_테이블명 B_DB_OWNER B_컬럼유형(Drop) ...
워크북이 크므로(10MB 이상) 한 번 읽은 결과를 같은 폴더의 캐시 파일에 둔다.
"""
import hashlib
import os
import pickle
import re
import tempfile

PREFIX_RE = re.compile(r'^(WKR|WK|PM|P[1-9]|D[1-9])(?=[A-Z0-9#@$])')
COLSHAPE = re.compile(r'^[A-Z]{1,3}\d{2,3}[A-Z]{1,3}\d?$')
NUMT = ('NUMERIC', 'NUMBER', 'DECIMAL', 'INTEGER', 'INT', 'SMALLINT', 'BIGINT')
CACHE_VER = 3


def _s(v):
    if v is None:
        return ''
    v = str(v).strip()
    return v[:-2] if re.fullmatch(r'\d+\.0', v) else v


class Col(object):
    __slots__ = ('owner', 'table', 'tkind', 'ckind', 'acol', 'bcol', 'attr', 'btype', 'blen', 'bdec',
                 'atype', 'alen', 'adec', 'bpk', 'bdef', 'drop', 'entity')

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


class Mapping(object):
    def __init__(self):
        self.tables = {}        # 테이블명 -> {'owner','tkind','entity','cols':{bcol:Col},'acols':{acol:Col}}
        self.by_acol = {}       # A_컬럼명 -> [Col]
        self.rows = 0
        self.sources = []

    # ------------------------------------------------------------------ 적재
    @classmethod
    def load(cls, paths, log=None, use_cache=True):
        paths = [os.path.abspath(p) for p in paths]
        key = hashlib.sha1(('|'.join('%s:%s:%s' % (p, os.path.getmtime(p), os.path.getsize(p)) for p in paths)
                            + '|v%d' % CACHE_VER).encode('utf-8')).hexdigest()[:16]
        cache = os.path.join(tempfile.gettempdir(), 'rpg2design_map_%s.pkl' % key)
        if use_cache and os.path.exists(cache):
            try:
                with open(cache, 'rb') as f:
                    m = pickle.load(f)
                if log:
                    log('매핑 캐시 사용 : 테이블 %d개, 행 %d개' % (len(m.tables), m.rows))
                return m
            except Exception:
                pass
        import openpyxl
        m = cls()
        m.sources = paths
        for p in paths:
            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            for ws in wb.worksheets:
                it = ws.iter_rows(values_only=True)
                try:
                    hdr = next(it)
                except StopIteration:
                    continue
                H = {_s(h): i for i, h in enumerate(hdr) if h is not None}
                if 'B_컬럼명' not in H and 'A_컬럼명' not in H:
                    continue
                n0 = m.rows

                def g(r, k):
                    i = H.get(k)
                    return _s(r[i]) if (i is not None and i < len(r)) else ''

                for r in it:
                    tbl = (g(r, 'B_테이블명') or g(r, '테이블명') or g(r, 'A_테이블명')).upper()
                    if not tbl:
                        continue
                    m.rows += 1
                    c = Col()
                    c.owner = (g(r, 'B_DB_OWNER') or g(r, 'OWNER')).upper()
                    c.table = tbl
                    c.tkind = g(r, '테이블구분')
                    c.ckind = g(r, '컬럼구분')
                    c.acol = g(r, 'A_컬럼명').upper()
                    c.bcol = g(r, 'B_컬럼명').upper()
                    c.attr = g(r, '속성명')
                    c.btype = g(r, 'B_데이터타입').upper()
                    c.blen = g(r, 'B_데이터길이')
                    c.bdec = g(r, 'B_소수점')
                    c.atype = g(r, 'A_데이터타입').upper()
                    c.alen = g(r, 'A_데이터길이')
                    c.adec = g(r, 'A_소수점')
                    c.bpk = g(r, 'B_PK_YN').upper() == 'Y'
                    c.bdef = g(r, 'B_컬럼정의')
                    c.entity = g(r, '엔터티명')
                    c.drop = (c.ckind == '삭제' or g(r, 'B_컬럼유형').lower() == 'drop'
                              or c.owner.startswith('LDB') or c.tkind == '삭제')
                    t = m.tables.get(tbl)
                    if t is None or (t['tkind'] == '삭제' and c.tkind != '삭제'):
                        keep = t
                        t = {'owner': c.owner, 'tkind': c.tkind, 'entity': c.entity, 'cols': {}, 'acols': {}}
                        if keep is not None:
                            pass                      # 삭제본보다 유지본을 앞세운다
                        m.tables[tbl] = t
                    if c.tkind != '삭제' or t['tkind'] == '삭제':
                        if c.bcol and (c.bcol not in t['cols'] or t['cols'][c.bcol].drop):
                            t['cols'][c.bcol] = c
                        if c.acol and (c.acol not in t['acols'] or t['acols'][c.acol].drop):
                            t['acols'][c.acol] = c
                    if c.acol:
                        m.by_acol.setdefault(c.acol, []).append(c)
                if log:
                    log('매핑 시트 %s : %d행' % (ws.title, m.rows - n0))
            wb.close()
        if use_cache:
            try:
                with open(cache, 'wb') as f:
                    pickle.dump(m, f, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:
                pass
        if log:
            log('매핑 적재 : 테이블 %d개, 행 %d개' % (len(m.tables), m.rows))
        return m

    # ------------------------------------------------------------------ 조회
    def table(self, name):
        return self.tables.get((name or '').upper())

    def live(self, name):
        t = self.table(name)
        return bool(t) and t['tkind'] != '삭제' and not t['owner'].startswith('LDB')

    def fq(self, name):
        t = self.table(name)
        return '%s.%s' % (t['owner'], name.upper()) if t else name.upper()

    def find_col(self, acol, tables):
        """AS-IS 컬럼명을 지정 테이블 안에서 찾는다. (Col 또는 None)"""
        acol = acol.upper()
        for tn in tables:
            t = self.table(tn)
            if t and acol in t['acols']:
                return t['acols'][acol]
        return None

    def find_body(self, body, tables):
        """접두어를 뗀 본체가 가리키는 AS-IS 컬럼. 본체와 같거나, 앞에 한두 글자가 더 붙은 컬럼 하나."""
        body = body.upper()
        hits = []
        for tn in tables:
            t = self.table(tn)
            if not t:
                continue
            for ac, c in t['acols'].items():
                if ac == body or (ac.endswith(body) and 0 < len(ac) - len(body) <= 2 and len(body) >= 4):
                    hits.append(c)
        names = {c.bcol for c in hits}
        if len(names) == 1:
            exact = [c for c in hits if c.acol == body]
            return (exact or hits)[0]
        return None


def sql_type(c):
    """매핑 TO-BE 타입을 파라메터 표기(VARCHAR(n) / NUMBER(p[,s]))로."""
    if c.btype in NUMT:
        if c.bdec and c.bdec.isdigit() and int(c.bdec) > 0:
            return 'NUMBER(%s,%s)' % (c.blen, c.bdec)
        return 'NUMBER(%s)' % c.blen if c.blen else 'NUMBER'
    if c.btype in ('DATE', 'TIMESTAMP'):
        return 'VARCHAR(8)'
    return 'VARCHAR(%s)' % c.blen if c.blen else 'VARCHAR(1)'


class Namer(object):
    """AS-IS 이름 -> TO-BE 이름 (네 갈래 규칙).
       (A) 매핑된 컬럼             -> TO-BE 컬럼명
       (B) 접두어 + 매핑된 본체    -> 접두어_TO-BE 컬럼명
       (C) 접두어 + 매핑 없는 본체 -> 접두어_본체
       (D) 접두어도 매핑도 없음    -> AS-IS 이름 그대로
    """

    def __init__(self, mapping, tables, override=None):
        self.m = mapping
        self.override = {k.upper(): v.upper() for k, v in (override or {}).items()}
        self.tables = [t for t in tables if mapping.table(t)]
        self.cache = {}
        self.used = {}          # TO-BE 이름 -> AS-IS 이름 (충돌 감지)
        self.notes = []         # (asis, tobe, 갈래, 근거)

    def name(self, asis):
        asis = asis.upper()
        if asis in self.cache:
            return self.cache[asis][0]
        kind, col, tobe = 'D', None, asis
        c = self.m.find_col(asis, self.tables)
        if asis in self.override:
            kind, tobe = 'O', self.override[asis]
        elif c is not None and not c.drop and c.bcol:
            kind, col, tobe = 'A', c, c.bcol
        elif c is not None and c.drop:
            kind, col, tobe = 'X', c, asis                    # 삭제 컬럼 : 이름을 바꾸지 않고 차단 이슈로 올린다
        else:
            mp = PREFIX_RE.match(asis)
            if mp:
                # WKR 로 시작하면 WKR + 본체, WK + 본체 두 가지로 읽힌다. 본체가 매핑되는 쪽을 쓰고, 둘 다 아니면 WK 로 읽는다
                cands = [mp.group(1)] + (['WK'] if mp.group(1) == 'WKR' and len(asis) > 3 else [])
                hit = None
                for pfx in cands:
                    b = self.m.find_body(asis[len(pfx):], self.tables)
                    if b is not None and not b.drop and b.bcol:
                        hit = (pfx, b)
                        break
                if hit:
                    kind, col, tobe = 'B', hit[1], '%s_%s' % (hit[0], hit[1].bcol)
                else:
                    pfx = cands[-1]
                    kind, tobe = 'C', '%s_%s' % (pfx, asis[len(pfx):])
        if tobe in self.used and self.used[tobe] != asis:
            if col is not None and kind == 'A':
                tobe = '%s_%s' % (col.table[:-1] if col.table[-1:] in 'MT' else col.table, col.bcol)
            if tobe in self.used and self.used[tobe] != asis:
                tobe = asis
                kind = kind + '*'
        self.used[tobe] = asis
        self.cache[asis] = (tobe, kind, col)
        self.notes.append((asis, tobe, kind, col))
        return tobe

    def info(self, asis):
        self.name(asis)
        return self.cache[asis.upper()]
