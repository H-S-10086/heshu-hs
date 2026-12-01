# -*- coding: utf-8 -*-
"""磁盘维护视图：压缩、碎片整理、虚拟内存、内存清理。"""
import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from cleaner import CleanEngine, is_admin
from app_constants import Theme, get_size_safe
from scanner import format_size


class ViewMaintenanceMixin(object):
    def _show_compress_view(self):
        self.section_title(self.content, "软件压缩",
                           "使用 Windows NTFS 压缩功能压缩软件目录，在不影响使用的前提下节省磁盘空间。需要管理员权限。")

        card = self.card(self.content, pady=(0, 10))
        inner = tk.Frame(card, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=14)

        tk.Label(inner, text="选择要压缩的软件目录：", bg=Theme.CARD_BG, fg=Theme.TEXT,
                 font=("Microsoft YaHei", 10)).pack(anchor=tk.W)

        row = tk.Frame(inner, bg=Theme.CARD_BG)
        row.pack(fill=tk.X, pady=(6, 10))
        self.compress_path = tk.StringVar()
        tk.Entry(row, textvariable=self.compress_path, font=("Microsoft YaHei", 9),
                 width=64).pack(side=tk.LEFT, padx=(0, 8))
        self.button(row, "浏览...", self._browse_compress_dir,
                    kind="ghost").pack(side=tk.LEFT)

        quick = tk.Frame(inner, bg=Theme.CARD_BG)
        quick.pack(fill=tk.X, pady=(0, 8))
        tk.Label(quick, text="快捷选择：", bg=Theme.CARD_BG, fg=Theme.TEXT_LIGHT,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        for prog_dir in (r"C:\Program Files", r"C:\Program Files (x86)"):
            if not os.path.isdir(prog_dir):
                continue
            try:
                dirs = sorted([d for d in os.listdir(prog_dir)
                               if os.path.isdir(os.path.join(prog_dir, d))])[:10]
            except (OSError, PermissionError):
                dirs = []
            for d in dirs:
                full = os.path.join(prog_dir, d)
                self.button(quick, d[:18],
                            lambda p=full: self.compress_path.set(p),
                            kind="ghost").pack(side=tk.LEFT, padx=2, pady=2)

        self.compress_progress = ttk.Progressbar(inner, mode="determinate")
        self.compress_progress.pack(fill=tk.X, pady=(4, 6))
        self.compress_status = tk.Label(inner, text="就绪", bg=Theme.CARD_BG,
                                        fg=Theme.TEXT_LIGHT,
                                        font=("Microsoft YaHei", 9), anchor=tk.W)
        self.compress_status.pack(anchor=tk.W)

        self.compress_btn = self.button(inner, "🗜️ 开始压缩", self._start_compress)
        self.compress_btn.pack(anchor=tk.W, pady=(10, 0))
        if getattr(self, "compress_running", False):
            self.compress_btn.config(state=tk.DISABLED, text="压缩中...")
            self.compress_status.config(text=getattr(self, "compress_last_msg", "压缩中..."))
        elif getattr(self, "compress_last_msg", ""):
            self.compress_status.config(text=self.compress_last_msg)

        self.hint(self.content,
                  "说明：压缩后文件仍可正常读写，但 CPU 占用会略有增加。"
                  "对已在使用中的软件压缩，建议先关闭该软件。")

    def _browse_compress_dir(self):
        from tkinter import filedialog
        d = filedialog.askdirectory(title="选择要压缩的软件目录")
        if d:
            self.compress_path.set(d)

    def _start_compress(self):
        path = self.compress_path.get().strip()
        if not path or not os.path.isdir(path):
            self.show_warning("提示", "请选择有效的目录")
            return
        if not is_admin():
            self.show_warning("需要管理员权限",
                              "软件压缩需要管理员权限，请确认以管理员身份运行本程序后再试。")
            return

        self.compress_progress["value"] = 0
        self.compress_running = True
        try:
            self.compress_btn.config(state=tk.DISABLED, text="压缩中...")
        except Exception:
            pass

        def work(progress_cb):
            engine = CleanEngine(progress_callback=progress_cb)
            return engine.compress_software(path)

        def on_progress(percent, msg):
            self.compress_last_msg = msg
            try:
                if not self.compress_progress.winfo_exists():
                    return
                self.compress_progress["value"] = percent
                self.compress_status.config(text=msg)
            except Exception:
                pass

        def on_done(ok):
            self.compress_running = False
            text = "压缩完成" if ok else "压缩未完成，请检查权限或目录占用情况"
            self.compress_last_msg = text
            try:
                if not self.compress_btn.winfo_exists():
                    return
                self.compress_btn.config(state=tk.NORMAL, text="🗜️ 开始压缩")
                self.compress_status.config(text=text)
            except Exception:
                pass

        self.run_async(work, on_done=on_done, on_progress=on_progress)

    def _show_defrag_view(self):
        self.section_title(self.content, "磁盘碎片整理",
                           "整理磁盘碎片、优化文件存储布局。需要管理员权限，机械硬盘效果明显，SSD 一般无需整理。")

        card = self.card(self.content, pady=(0, 10))
        inner = tk.Frame(card, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=14)

        tk.Label(inner, text="选择盘符：", bg=Theme.CARD_BG, fg=Theme.TEXT,
                 font=("Microsoft YaHei", 10)).pack(anchor=tk.W)
        row = tk.Frame(inner, bg=Theme.CARD_BG)
        row.pack(anchor=tk.W, pady=(6, 10))
        self.defrag_drive = tk.StringVar(value="C")
        for drv in ("C", "D", "E", "F"):
            if os.path.exists(drv + ":\\"):
                tk.Radiobutton(row, text=f"{drv}: 盘", variable=self.defrag_drive,
                               value=drv, bg=Theme.CARD_BG, fg=Theme.TEXT,
                               font=("Microsoft YaHei", 9),
                               activebackground=Theme.CARD_BG).pack(side=tk.LEFT, padx=12)

        self.defrag_progress = ttk.Progressbar(inner, mode="indeterminate")
        self.defrag_progress.pack(fill=tk.X, pady=(4, 6))
        self.defrag_status = tk.Label(inner, text="就绪", bg=Theme.CARD_BG,
                                      fg=Theme.TEXT_LIGHT,
                                      font=("Microsoft YaHei", 9), anchor=tk.W)
        self.defrag_status.pack(anchor=tk.W)

        self.defrag_btn = self.button(inner, "💿 开始整理", self._start_defrag)
        self.defrag_btn.pack(anchor=tk.W, pady=(10, 0))
        if getattr(self, "defrag_running", False):
            self.defrag_btn.config(state=tk.DISABLED, text="整理中...")
            self.defrag_progress.start(10)
            self.defrag_status.config(text=getattr(self, "defrag_last_msg", "正在整理..."))
        elif getattr(self, "defrag_last_msg", ""):
            self.defrag_status.config(text=self.defrag_last_msg)

        self.hint(self.content,
                  "⚠ 碎片整理耗时较长（机械盘可能数十分钟），过程中请勿断电或强制关机。"
                  "若为固态硬盘，Windows 会自动执行 TRIM 而非传统整理。",
                  color=Theme.WARNING)

    def _start_defrag(self):
        if not is_admin():
            self.show_warning("需要管理员权限",
                              "碎片整理需要管理员权限，请确认以管理员身份运行本程序后再试。")
            return
        drive = self.defrag_drive.get()
        if not self.ask_yes_no("确认", f"即将整理 {drive}: 盘碎片，耗时可能较长。是否继续？"):
            return

        self.defrag_progress.start(10)
        self.defrag_status.config(text=f"正在整理 {drive}: 盘...", fg=Theme.PRIMARY)
        self.defrag_running = True
        try:
            self.defrag_btn.config(state=tk.DISABLED, text="整理中...")
        except Exception:
            pass

        def work(progress_cb):
            engine = CleanEngine(progress_callback=progress_cb)
            return engine.defragment(drive)

        def on_progress(_percent, msg):
            self.defrag_last_msg = msg
            try:
                if not self.defrag_status.winfo_exists():
                    return
                self.defrag_status.config(text=msg)
            except Exception:
                pass

        def on_done(ok):
            self.defrag_running = False
            text = "整理完成" if ok else "整理未完成或超时"
            self.defrag_last_msg = text
            try:
                if not self.defrag_btn.winfo_exists():
                    return
                self.defrag_progress.stop()
                self.defrag_btn.config(state=tk.NORMAL, text="💿 开始整理")
                self.defrag_status.config(text=text,
                                          fg=Theme.ACCENT if ok else Theme.DANGER)
                self.show_info("结果", "碎片整理完成！" if ok else "碎片整理未完成，请稍后重试。")
            except Exception:
                pass

        self.run_async(work, on_done=on_done, on_progress=on_progress)

    def _show_pagefile_view(self):
        self.section_title(self.content, "虚拟内存转移",
                           "把 pagefile.sys 从系统盘转移到其他盘，直接释放与物理内存同等量级的 C 盘空间。")

        card = self.card(self.content, pady=(0, 10))
        inner = tk.Frame(card, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=14)

        pagefile = "C:\\pagefile.sys"
        size = get_size_safe(pagefile)
        info = (f"C 盘虚拟内存文件当前大小：{format_size(size)}" if size > 0
                else "未检测到 C 盘的 pagefile.sys（可能已被转移到其他盘或已禁用）")
        tk.Label(inner, text=info, bg=Theme.CARD_BG, fg=Theme.PRIMARY,
                 font=("Microsoft YaHei", 11, "bold")).pack(anchor=tk.W, pady=(0, 12))

        tk.Label(inner, text="选择转移目标盘：", bg=Theme.CARD_BG, fg=Theme.TEXT,
                 font=("Microsoft YaHei", 10)).pack(anchor=tk.W)
        row = tk.Frame(inner, bg=Theme.CARD_BG)
        row.pack(anchor=tk.W, pady=(6, 12))
        self.pagefile_drive = tk.StringVar(value="D")
        for drv in ("D", "E", "F"):
            if os.path.exists(drv + ":\\"):
                tk.Radiobutton(row, text=f"{drv}: 盘", variable=self.pagefile_drive,
                               value=drv, bg=Theme.CARD_BG, fg=Theme.TEXT,
                               font=("Microsoft YaHei", 9),
                               activebackground=Theme.CARD_BG).pack(side=tk.LEFT, padx=12)
        if all(not os.path.exists(d + ":\\") for d in ("D", "E", "F")):
            tk.Label(row, text="未检测到其他可用磁盘，无法转移", bg=Theme.CARD_BG,
                     fg=Theme.DANGER, font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)

        self.button(inner, "🔄 转移虚拟内存", self._do_move_pagefile).pack(anchor=tk.W)

        self.hint(self.content,
                  "⚠ 转移后需要重启电脑才会生效。建议目标盘剩余空间大于物理内存容量。"
                  "修改前请确认已保存工作内容。",
                  color=Theme.WARNING)

    def _do_move_pagefile(self):
        if not is_admin():
            self.show_warning("需要管理员权限", "请确认以管理员身份运行本程序后再试。")
            return
        target = self.pagefile_drive.get()
        if not self.ask_yes_no("确认", f"即将把虚拟内存转移到 {target}: 盘，重启后生效。是否继续？"):
            return

        def work(progress_cb):
            engine = CleanEngine(progress_callback=progress_cb)
            return engine.move_pagefile(target)

        def on_done(ok):
            if ok:
                self.show_info("完成", f"虚拟内存已设置转移到 {target}: 盘，请重启电脑使设置生效。")
            else:
                self.show_error("失败", "转移失败。可尝试在「系统属性 > 高级 > 性能设置 > 高级 > 虚拟内存」中手动修改。")

        self.run_async(work, on_done=on_done)

    def _show_memory_view(self):
        self.section_title(self.content, "内存清理",
                           "释放被后台程序占用的物理内存，缓解卡顿。")

        card = self.card(self.content, pady=(0, 10))
        inner = tk.Frame(card, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=20)

        self.mem_status = tk.Label(inner, text="点击下方按钮开始清理内存",
                                   bg=Theme.CARD_BG, fg=Theme.TEXT,
                                   font=("Microsoft YaHei", 12))
        self.mem_status.pack(pady=(0, 16))

        self.button(inner, "🧠 一键清理内存", self._clean_memory,
                    kind="primary").pack()

        self.hint(self.content,
                  "说明：内存清理通过释放进程空闲工作集来实现，效果是暂时的。"
                  "若内存长期占用过高，建议在「启动项管理」中减少开机自启程序。")

    def _clean_memory(self):
        self.mem_status.config(text="正在清理内存...", fg=Theme.PRIMARY)

        def work(progress_cb):
            engine = CleanEngine(progress_callback=progress_cb)
            return engine.clean_memory()

        def on_done(result):
            ok = result.get("success")
            freed = result.get("freed_bytes", 0)
            procs = result.get("processes", 0)
            if ok:
                self.mem_status.config(
                    text=f"已回收 {procs} 个进程的工作集，可用内存增加约 {format_size(freed)}",
                    fg=Theme.ACCENT)
            else:
                self.mem_status.config(text=result.get("message", "内存清理未完成"),
                                       fg=Theme.DANGER)

        self.run_async(work, on_done=on_done)

