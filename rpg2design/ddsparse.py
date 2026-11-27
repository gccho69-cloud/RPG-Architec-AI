# -*- coding: utf-8 -*-
"""PF / LF 의 DDS(A 스펙) 파서. 파일 이름(확장자 제외)이 곧 파일명이다."""
import os
import re

from .rpgparse import read_text


class Dds(object):
    def __init__(self, name, path):
        self.name, self.path = name, path
        self.kind = 'PF'
        self.record = ''
        self.pfile = []           # LF 가 가리키는 물리파일
        self.fields = {}          # 이름 -> (길이, 타입, 소수|None, 설명)
        self.order = []
        self.keys = []            # (필드, 내림차순 여부)
        self.selects = []         # 선택 / 제외 원문
        self.unique = False
        self.text = ''

    @property
    def base(self):
        return self.pfile[0] if self.pfile else self.name


def parse(path):
    text, _ = read_text(path)
    d = Dds(os.path.splitext(os.path.basename(path))[0].upper(), path)
    pend = None
    for raw in text.replace('\r\n', '\n').split('\n'):
        if len(raw) < 7 or raw[6:7] == '*' or raw[5:6].upper() not in ('A', ' '):
            continue
        l = raw.ljust(80)
        ntype, name = l[16:17].upper(), l[18:28].strip().upper()
        length, dtype, dec = l[29:34].strip(), l[34:35].strip().upper(), l[35:37].strip()
        func = l[44:80].rstrip()
        if pend is not None:
            func = pend + func.strip()
            pend = None
        if func.endswith('+') or func.endswith('-'):
            pend = func[:-1]
            if not name and not ntype.strip():
                continue
        up = func.upper()
        if 'UNIQUE' in up and not name:
            d.unique = True
        m = re.search(r"TEXT\('([^']*)'", func, re.I)
        m2 = re.search(r"COLHDG\('([^']*)'", func, re.I)
        desc = (m.group(1) if m else (m2.group(1) if m2 else '')).strip()
        if ntype == 'R':
            d.record = name
            pf = re.search(r'\b(PFILE|JFILE)\(([^)]*)\)', up)
            if pf:
                d.kind = 'LF'
                d.pfile = [x.split('/')[-1] for x in pf.group(2).split()]
            if desc:
                d.text = desc
        elif ntype == 'K':
            d.keys.append((name, 'DESCEND' in up))
        elif ntype in ('S', 'O'):
            d.selects.append(('선택' if ntype == 'S' else '제외', name, func.strip()))
        elif ntype in ('', ' ') and name:
            if length.isdigit():
                n = int(length)
                isnum = dtype in ('P', 'S', 'B', 'F') or (dtype == '' and dec.isdigit())
                d.fields[name] = (n, dtype or ('S' if isnum else 'A'), int(dec) if (isnum and dec.isdigit()) else
                                  (0 if isnum else None), desc)
            else:
                d.fields.setdefault(name, (None, dtype, None, desc))
            d.order.append(name)
        else:
            pf = re.search(r'\b(PFILE|JFILE)\(([^)]*)\)', up)
            if pf:
                d.kind = 'LF'
                d.pfile = [x.split('/')[-1] for x in pf.group(2).split()]
    return d


class DdsIndex(object):
    """폴더를 훑어 파일 이름만 색인해 두고, 찾을 때 그 파일만 읽는다(정의 파일이 만 개를 넘어도 빠르다)."""

    EXT = ('.pf', '.lf', '.dds', '.txt', '.pfsrc', '.lfsrc', '.mbr')

    def __init__(self, paths):
        self.index, self.loaded = {}, {}
        files = []
        for p in paths or []:
            if os.path.isdir(p):
                for root, _, names in os.walk(p):
                    for n in names:
                        if n.lower().endswith(self.EXT) or '.' not in n:
                            files.append(os.path.join(root, n))
            elif os.path.isfile(p):
                files.append(p)
        # 같은 이름이 여러 곳에 있으면 임시 폴더(TEMP)보다 본 라이브러리 것을 쓴다
        for f in sorted(files, key=lambda x: ('TEMP' in x.upper().replace('\\', '/').split('/'), x)):
            self.index.setdefault(os.path.splitext(os.path.basename(f))[0].upper(), f)

    def get(self, name, default=None):
        name = (name or '').upper()
        if name in self.loaded:
            return self.loaded[name]
        f = self.index.get(name)
        d = None
        if f:
            try:
                d = parse(f)
                if not (d.record or d.fields or d.keys):
                    d = None
            except Exception:
                d = None
        self.loaded[name] = d
        return d if d is not None else default

    def __contains__(self, name):
        return self.get(name) is not None

    def __iter__(self):
        return iter(sorted(k for k, v in self.loaded.items() if v is not None))

    def __len__(self):
        return sum(1 for v in self.loaded.values() if v is not None)


def load_dir(paths):
    return DdsIndex(paths)
