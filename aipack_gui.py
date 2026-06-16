#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Small Tkinter GUI for AIPack OSS Clean."""
from __future__ import annotations

import json
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Dict, Optional

from aipack_project_texts import (
    run_project_texts_pack,
    run_project_texts_check,
    run_project_texts_restore,
    run_project_texts_roundtrip_check,
    run_project_texts_file_roundtrip_check,
    inspect_project_texts,
)


def _short_json(data: Dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)[:12000]


class AIPackGUI:
    def __init__(self) -> None:
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
        self.tk = tk
        self.ttk = ttk
        self.filedialog = filedialog
        self.messagebox = messagebox
        self.window = tk.Tk()
        self.window.title("AIPack v3.12 OSS Clean")
        self.window.geometry("900x620")
        self.mode = tk.StringVar(value="folder")
        self.source = tk.StringVar()
        self.texts = tk.StringVar()
        self.restore_out = tk.StringVar()
        self.max_texts = tk.StringVar(value="3")
        self.max_mb = tk.StringVar(value="")
        self.status = tk.StringVar(value="Ready")
        self._busy = False
        self._build()

    def _build(self) -> None:
        ttk = self.ttk
        root = ttk.Frame(self.window, padding=12)
        root.pack(fill="both", expand=True)
        ttk.Label(root, text="AIPack：项目 / ZIP / 文件 → 少量 TXT → 检查 → 无损还原", font=("Segoe UI", 13, "bold")).pack(anchor="w")
        ttk.Label(root, text="本工具不联网、不调用模型、不是加密工具；完整 TXT 分片持有人可以还原。", foreground="#555").pack(anchor="w", pady=(4, 10))

        src_box = ttk.LabelFrame(root, text="1. 选择来源")
        src_box.pack(fill="x", pady=6)
        row = ttk.Frame(src_box, padding=6); row.pack(fill="x")
        ttk.Radiobutton(row, text="项目文件夹", variable=self.mode, value="folder").pack(side="left")
        ttk.Radiobutton(row, text="ZIP / 单文件", variable=self.mode, value="file").pack(side="left", padx=(12,0))
        ttk.Entry(row, textvariable=self.source).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(row, text="选择", command=self.choose_source).pack(side="left")

        opt = ttk.Frame(src_box, padding=(6,0,6,6)); opt.pack(fill="x")
        ttk.Label(opt, text="TXT数量").pack(side="left")
        ttk.Entry(opt, textvariable=self.max_texts, width=6).pack(side="left", padx=(4,12))
        ttk.Label(opt, text="单个TXT最大MB（可空）").pack(side="left")
        ttk.Entry(opt, textvariable=self.max_mb, width=8).pack(side="left", padx=(4,0))

        out_box = ttk.LabelFrame(root, text="2. TXT 包 / 还原位置")
        out_box.pack(fill="x", pady=6)
        row2 = ttk.Frame(out_box, padding=6); row2.pack(fill="x")
        ttk.Label(row2, text="TXT包").pack(side="left")
        ttk.Entry(row2, textvariable=self.texts).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(row2, text="选择TXT包", command=self.choose_texts).pack(side="left")
        row3 = ttk.Frame(out_box, padding=(6,0,6,6)); row3.pack(fill="x")
        ttk.Label(row3, text="还原到").pack(side="left")
        ttk.Entry(row3, textvariable=self.restore_out).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(row3, text="选择输出", command=self.choose_restore_out).pack(side="left")

        btn = ttk.Frame(root); btn.pack(fill="x", pady=8)
        ttk.Button(btn, text="生成 TXT", command=self.make_texts).pack(side="left", padx=(0,8))
        ttk.Button(btn, text="检查 TXT", command=self.check_texts).pack(side="left", padx=(0,8))
        ttk.Button(btn, text="智能还原", command=self.restore_texts).pack(side="left", padx=(0,8))
        ttk.Button(btn, text="一键往返验收", command=self.roundtrip).pack(side="left", padx=(0,8))

        ttk.Label(root, textvariable=self.status).pack(anchor="w")
        self.log = self.tk.Text(root, height=20, wrap="word")
        self.log.pack(fill="both", expand=True, pady=(6,0))

    def _append(self, text: str) -> None:
        self.log.insert("end", text.rstrip()+"\n")
        self.log.see("end")

    def choose_source(self) -> None:
        if self.mode.get() == "folder":
            p = self.filedialog.askdirectory(title="选择项目文件夹")
        else:
            p = self.filedialog.askopenfilename(title="选择 ZIP / 单文件")
        if p: self.source.set(p)

    def choose_texts(self) -> None:
        p = self.filedialog.askdirectory(title="选择 AIPack TXT 输出文件夹")
        if p: self.texts.set(p)

    def choose_restore_out(self) -> None:
        if self.mode.get() == "file":
            p = self.filedialog.asksaveasfilename(title="还原输出文件")
        else:
            p = self.filedialog.askdirectory(title="选择还原父目录，或取消后自动生成")
        if p: self.restore_out.set(p)

    def _parse(self) -> tuple[int, Optional[float]]:
        mt = int(self.max_texts.get().strip() or "3")
        raw = self.max_mb.get().strip()
        mb = float(raw) if raw else None
        return mt, mb

    def _run(self, title: str, fn, after=None) -> None:
        if self._busy:
            self.messagebox.showinfo("正在运行", "当前任务未结束")
            return
        self._busy = True
        self.status.set("Running: " + title)
        self._append(">>> " + title)
        def work():
            try:
                report = fn()
                self.window.after(0, lambda: self._done(report, after))
            except Exception as exc:
                self.window.after(0, lambda: self._err(exc))
        threading.Thread(target=work, daemon=True).start()

    def _done(self, report: Dict[str, Any], after=None) -> None:
        self._busy = False
        self.status.set(("GREEN: " if report.get("ok", True) else "RED: ") + str(report.get("decision", "DONE")))
        self._append(_short_json(report))
        if after: after(report)

    def _err(self, exc: Exception) -> None:
        self._busy = False
        self.status.set("RED: failed")
        self._append(f"ERROR {type(exc).__name__}: {exc}")
        self._append(traceback.format_exc())

    def make_texts(self) -> None:
        src = self.source.get().strip()
        if not src:
            self.messagebox.showinfo("缺少来源", "请先选择项目文件夹、ZIP 或单文件")
            return
        def job():
            mt, mb = self._parse()
            return run_project_texts_pack(Path(src), max_texts=mt, max_mb_per_text=mb, clean=True, force=True)
        def after(report):
            if report.get("out_dir"): self.texts.set(str(report["out_dir"]))
            if report.get("upload_dir"):
                self._append("只上传这个目录里的TXT：" + str(report["upload_dir"]))
        self._run("生成 TXT", job, after)

    def check_texts(self) -> None:
        src = self.texts.get().strip()
        if not src:
            self.messagebox.showinfo("缺少TXT包", "请先选择 TXT 包目录")
            return
        self._run("检查 TXT", lambda: run_project_texts_check(Path(src)))

    def restore_texts(self) -> None:
        src = self.texts.get().strip()
        if not src:
            self.messagebox.showinfo("缺少TXT包", "请先选择 TXT 包目录")
            return
        def job():
            info = inspect_project_texts(Path(src))
            is_file = info.get("recommended_restore") == "file"
            out_raw = self.restore_out.get().strip()
            out = Path(out_raw) if out_raw else None
            return run_project_texts_restore(Path(src), out=out, extract=not is_file, force=True)
        self._run("智能还原", job)

    def roundtrip(self) -> None:
        src = self.source.get().strip()
        if not src:
            self.messagebox.showinfo("缺少来源", "请先选择项目文件夹、ZIP 或单文件")
            return
        def job():
            mt, mb = self._parse()
            p = Path(src)
            if p.is_file() or self.mode.get() == "file":
                return run_project_texts_file_roundtrip_check(p, max_texts=mt, max_mb_per_text=mb, clean=True)
            return run_project_texts_roundtrip_check(p, max_texts=mt, max_mb_per_text=mb, clean=True)
        self._run("一键往返验收", job)

    def run(self) -> None:
        self.window.mainloop()


def main() -> int:
    if "--selftest" in sys.argv:
        print("AIPACK_GUI_SELFTEST_PASS")
        return 0
    AIPackGUI().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
