# -*- coding: utf-8 -*-
"""명령행 실행. 인자 없이 실행하면 화면(GUI)이 뜬다."""
import argparse
import os
import sys
import traceback

from . import __version__, pipeline

SRC_EXT = ('.rpgle', '.sqlrpgle', '.rpg', '.rpg3', '.rpg4', '.mbr', '.txt')


def build_parser():
    ap = argparse.ArgumentParser(
        prog='rpg2design',
        description='RPG 소스, PF/LF 정의, AS-IS/TO-BE 매핑으로 프로그램사양서(txt)와 분석서(docx)를 만든다.')
    ap.add_argument('--src', help='RPG 소스 파일 또는 폴더(폴더면 안의 소스를 차례로 처리)')
    ap.add_argument('--dds', nargs='*', default=[], help='PF/LF 정의(DDS) 폴더 또는 파일')
    ap.add_argument('--map', nargs='*', default=[], dest='maps', help='매핑 워크북(xlsx). 여러 개 가능')
    ap.add_argument('--out', default='out', help='산출 폴더 (기본 out)')
    ap.add_argument('--version', default='1.0', dest='ver', help='사양서 버전 표기 (기본 1.0)')
    ap.add_argument('--prefix', default='KCTC_NGERP', help='사양서 파일명 머리 (기본 KCTC_NGERP)')
    ap.add_argument('--title', default='', help='프로그램 한글 이름(소스 머리 주석에서 못 찾을 때)')
    ap.add_argument('--names', help='이름 지정 파일. 한 줄에 AS-IS이름=TO-BE이름')
    ap.add_argument('--keep-docx', action='store_true', help='검증에 쓴 사양서 docx 도 산출 폴더에 남긴다')
    g = ap.add_argument_group('LLM 병용 (주지 않으면 규칙 기반으로만 돈다)')
    g.add_argument('--llm', choices=['anthropic', 'openai', 'mock'], help='호출 방식. openai 는 호환 주소(사내 게이트웨이 포함)')
    g.add_argument('--model', default='', help='모델 이름')
    g.add_argument('--api-key', default='', help='API 키. 없으면 환경변수 RPG2DESIGN_API_KEY 를 읽는다')
    g.add_argument('--base-url', default='', help='API 주소. openai 방식은 /v1 까지 적는다')
    g.add_argument('--rules', nargs='*', default=[], help='LLM 에 덧붙일 규약 문서, 외부 모듈 인터페이스 문서(txt, md)')
    g.add_argument('--rounds', type=int, default=2, help='노드별 재질의 횟수 (기본 2)')
    g.add_argument('--max-tokens', type=int, default=16000)
    g.add_argument('--llm-save', default='', help='주고받은 내용을 남길 폴더')
    g.add_argument('--llm-mock', default='', help='--llm mock 일 때 응답 JSON 폴더(다시 돌리기)')
    ap.add_argument('--gui', action='store_true', help='화면으로 실행')
    ap.add_argument('-V', action='version', version='rpg2design ' + __version__)
    return ap


def llm_config(a):
    if not a.llm:
        return None
    from .llm import Config
    key = a.api_key or os.environ.get('RPG2DESIGN_API_KEY') or os.environ.get('ANTHROPIC_API_KEY', '')
    if a.llm != 'mock' and not key:
        raise ValueError('API 키가 없다. --api-key 또는 환경변수 RPG2DESIGN_API_KEY 를 준다.')
    if a.llm == 'openai' and not (a.base_url and a.model):
        raise ValueError('openai 방식은 --base-url 과 --model 이 필요하다.')
    return Config(provider=a.llm, model=a.model, api_key=key, base_url=a.base_url, max_tokens=a.max_tokens,
                  rounds=a.rounds, save_dir=a.llm_save, mock_dir=a.llm_mock)


def sources(path):
    if os.path.isdir(path):
        return sorted(os.path.join(path, n) for n in os.listdir(path)
                      if n.lower().endswith(SRC_EXT) and os.path.isfile(os.path.join(path, n)))
    return [path]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(errors='replace')      # 콘솔 문자 집합에 없는 글자가 있어도 멈추지 않는다
        except Exception:
            pass
    if not argv or '--gui' in argv:
        from . import gui
        return gui.main()
    a = build_parser().parse_args(argv)
    if not a.src:
        build_parser().error('--src 가 필요하다')
    try:
        cfg = llm_config(a)
    except ValueError as e:
        print('오류 : %s' % e)
        return 2
    srcs = sources(a.src)
    if not srcs:
        print('오류 : 소스 파일을 찾지 못했다 : %s' % a.src)
        return 2
    results = []
    for s in srcs:
        print('=' * 78)
        print(s)
        try:
            if cfg is not None and cfg.save_dir and len(srcs) > 1:
                cfg.save_dir = os.path.join(a.llm_save, os.path.splitext(os.path.basename(s))[0].upper())
            r = pipeline.run(pipeline.Options(src=s, dds=a.dds, maps=a.maps, out=a.out, version=a.ver, prefix=a.prefix,
                                              title=a.title if len(srcs) == 1 else '', llm=cfg, rules=a.rules,
                                              names=a.names, keep_work=a.keep_docx, log=print))
            results.append((os.path.basename(s), '통과' if r.ok else '미통과', r.exec_lines, r.issues))
        except Exception as e:
            print('오류 : %s' % e)
            if os.environ.get('RPG2DESIGN_DEBUG'):
                traceback.print_exc()
            results.append((os.path.basename(s), '오류', 0, 0))
    if len(results) > 1:
        print('=' * 78)
        for nm, st, n, i in results:
            print('%-28s %-6s 실행행 %5d  보류 %3d' % (nm, st, n, i))
    return 0 if all(r[1] == '통과' for r in results) else 1
