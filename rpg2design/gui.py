# -*- coding: utf-8 -*-
"""화면(tkinter). 입력 경로를 고르고 실행하면 진행 기록이 아래에 찍힌다."""
import json
import os
import queue
import threading

CONF = os.path.join(os.path.expanduser('~'), '.rpg2design.json')
FIELDS = ['src', 'dds', 'maps', 'out', 'ver', 'prefix', 'names', 'rules', 'provider', 'model', 'base_url', 'use_llm']


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    from . import __version__, pipeline
    from .cli import sources

    root = tk.Tk()
    root.title('RPG 분석설계서 생성기  %s' % __version__)
    root.geometry('980x720')
    v = {k: tk.StringVar() for k in FIELDS}
    v['use_llm'] = tk.BooleanVar(value=False)
    key = tk.StringVar(value=os.environ.get('RPG2DESIGN_API_KEY', ''))
    v['out'].set(os.path.join(os.path.expanduser('~'), 'rpg2design_out'))
    v['ver'].set('1.0')
    v['prefix'].set('KCTC_NGERP')
    v['provider'].set('anthropic')
    try:
        saved = json.load(open(CONF, encoding='utf-8'))
        for k in FIELDS:
            if k in saved:
                v[k].set(saved[k])
    except Exception:
        pass

    frm = ttk.Frame(root, padding=10)
    frm.pack(fill='both', expand=True)
    frm.columnconfigure(1, weight=1)

    def pick(var, mode, multi=False):
        def f():
            if mode == 'dir':
                p = filedialog.askdirectory()
            elif multi:
                p = ';'.join(filedialog.askopenfilenames())
            else:
                p = filedialog.askopenfilename()
            if p:
                var.set(p)
        return f

    def row(r, label, var, mode=None, multi=False, extra=None):
        ttk.Label(frm, text=label).grid(row=r, column=0, sticky='w', pady=3)
        ttk.Entry(frm, textvariable=var).grid(row=r, column=1, sticky='ew', padx=6)
        col = 2
        if mode in ('file', 'both'):
            ttk.Button(frm, text='파일', width=6, command=pick(var, 'file', multi)).grid(row=r, column=col)
            col += 1
        if mode in ('dir', 'both'):
            ttk.Button(frm, text='폴더', width=6, command=pick(var, 'dir')).grid(row=r, column=col)
        if extra:
            ttk.Label(frm, text=extra, foreground='#666').grid(row=r, column=4, sticky='w', padx=6)

    row(0, 'RPG 소스 (파일 또는 폴더)', v['src'], 'both')
    row(1, 'PF/LF 정의 폴더', v['dds'], 'dir')
    row(2, '매핑 xlsx', v['maps'], 'file', multi=True, extra='여러 개는 ; 로 구분')
    row(3, '산출 폴더', v['out'], 'dir')
    row(4, '버전', v['ver'])
    row(5, '사양서 파일명 머리', v['prefix'])
    row(6, '이름 지정 파일 (선택)', v['names'], 'file')

    box = ttk.LabelFrame(frm, text='LLM 병용 (끄면 규칙 기반으로만 돈다. 켜면 원본 소스가 아래 주소로 전송된다)', padding=8)
    box.grid(row=7, column=0, columnspan=5, sticky='ew', pady=8)
    box.columnconfigure(3, weight=1)
    ttk.Checkbutton(box, text='LLM 사용', variable=v['use_llm']).grid(row=0, column=0, sticky='w')
    ttk.Label(box, text='방식').grid(row=0, column=1, padx=(12, 4))
    ttk.Combobox(box, textvariable=v['provider'], values=['anthropic', 'openai'], width=11, state='readonly').grid(row=0, column=2)
    ttk.Label(box, text='모델').grid(row=0, column=4, padx=(12, 4))
    ttk.Entry(box, textvariable=v['model'], width=24).grid(row=0, column=5)
    ttk.Label(box, text='API 주소 (비우면 기본)').grid(row=1, column=0, sticky='w', pady=4)
    ttk.Entry(box, textvariable=v['base_url']).grid(row=1, column=1, columnspan=3, sticky='ew', padx=4)
    ttk.Label(box, text='API 키').grid(row=1, column=4, padx=(12, 4))
    ttk.Entry(box, textvariable=key, show='*', width=24).grid(row=1, column=5)
    ttk.Label(box, text='규약 문서 (선택)').grid(row=2, column=0, sticky='w')
    ttk.Entry(box, textvariable=v['rules']).grid(row=2, column=1, columnspan=4, sticky='ew', padx=4)
    ttk.Button(box, text='파일', width=6, command=pick(v['rules'], 'file', True)).grid(row=2, column=5, sticky='w')

    bar = ttk.Frame(frm)
    bar.grid(row=8, column=0, columnspan=5, sticky='ew')
    btn = ttk.Button(bar, text='실행')
    btn.pack(side='left')
    status = ttk.Label(bar, text='')
    status.pack(side='left', padx=12)
    logw = scrolledtext.ScrolledText(frm, height=22, font=('Consolas', 9))
    logw.grid(row=9, column=0, columnspan=5, sticky='nsew', pady=8)
    frm.rowconfigure(9, weight=1)
    q = queue.Queue()

    def split(s):
        return [x.strip() for x in s.split(';') if x.strip()]

    def work(opts_list):
        ok = bad = 0
        for kw in opts_list:
            q.put('=' * 70)
            q.put(kw['src'])
            try:
                r = pipeline.run(pipeline.Options(log=q.put, **kw))
                ok += 1 if r.ok else 0
                bad += 0 if r.ok else 1
            except Exception as e:
                bad += 1
                q.put('오류 : %s' % e)
        q.put(('done', ok, bad))

    def start():
        if not v['src'].get() or not v['maps'].get():
            messagebox.showwarning('입력 확인', 'RPG 소스와 매핑 xlsx 는 꼭 있어야 한다.')
            return
        cfg = None
        if v['use_llm'].get():
            from .llm import Config
            if not key.get():
                messagebox.showwarning('입력 확인', 'LLM 을 쓰려면 API 키가 필요하다.')
                return
            cfg = Config(provider=v['provider'].get(), model=v['model'].get(), api_key=key.get(), base_url=v['base_url'].get())
        try:
            json.dump({k: v[k].get() for k in FIELDS}, open(CONF, 'w', encoding='utf-8'), ensure_ascii=False)
        except Exception:
            pass
        jobs = [dict(src=s, dds=split(v['dds'].get()), maps=split(v['maps'].get()), out=v['out'].get(),
                     version=v['ver'].get(), prefix=v['prefix'].get(), names=v['names'].get() or None, llm=cfg,
                     rules=split(v['rules'].get())) for s in sources(v['src'].get())]
        logw.delete('1.0', 'end')
        btn.config(state='disabled')
        status.config(text='처리 중')
        threading.Thread(target=work, args=(jobs,), daemon=True).start()

    def pump():
        try:
            while True:
                m = q.get_nowait()
                if isinstance(m, tuple):
                    btn.config(state='normal')
                    status.config(text='끝 : 통과 %d 본, 미통과 또는 오류 %d 본' % (m[1], m[2]))
                else:
                    logw.insert('end', str(m) + '\n')
                    logw.see('end')
        except queue.Empty:
            pass
        root.after(150, pump)

    btn.config(command=start)
    pump()
    root.mainloop()
    return 0
