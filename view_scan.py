# -*- coding: utf-8 -*-
"""扫描视图、清理确认与清理分派。"""
import os
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from scanner import ScanEngine, format_size
from cleaner import CleanEngine
from app_constants import (Theme, WINAPP2_RULES, BUILTIN_RULES_PATH, get_size_safe,
                           _try_import, _diskmap_mod, _disktrend_mod, _sysreclaim_mod,
                           _software_mod, _registry_mod, _startup_mod, _hardware_mod,
                           _drivers_mod, _virtual_mod, _network_mod, _shredder_mod,
                           _popup_mod, _health_mod, _hs_rules_mod, _hs_syscache_mod,
                           _hs_cleanmgr_mod, _hs_winapp2_mod, _hs_safety_mod)
from scan_jobs import SCAN_JOBS
import hs_log


class ViewScanMixin(object):
    def _show_scan_view(self, job_key):
        if job_key not in SCAN_JOBS:
            self._show_home()
            return
        title, desc, _fn = SCAN_JOBS[job_key]
        self.scan_job_key = job_key

        self.section_title(self.content, title, desc)

        bar_card = self.card(self.content, pady=(0, 8))
        inner = tk.Frame(bar_card, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=12)

        self.scan_btn = self.button(inner, "🔍 开始扫描", self._start_scan)
        self.scan_btn.pack(side=tk.LEFT)

        self.clean_btn = self.button(inner, "🧹 一键清理", self._start_clean,
                                     kind="success")
        self.clean_btn.config(state=tk.DISABLED)
        self.clean_btn.pack(side=tk.LEFT, padx=8)

        self.button(inner, "↩ 撤销上次清理", self._restore_last_clean,
                    kind="ghost").pack(side=tk.LEFT, padx=4)

        self.select_all_var = tk.BooleanVar(value=False)
        tk.Checkbutton(inner, text="全选", variable=self.select_all_var,
                       bg=Theme.CARD_BG, fg=Theme.TEXT,
                       font=("Microsoft YaHei", 9),
                       activebackground=Theme.CARD_BG,
                       command=self._toggle_select_all).pack(side=tk.LEFT, padx=10)

        # 社交软件默认只清缓存/图片/视频；已接收文件需要用户显式勾选
        self.social_files_var = tk.BooleanVar(value=False)
        tk.Checkbutton(inner, text="包含已接收文件/附件", variable=self.social_files_var,
                       bg=Theme.CARD_BG, fg=Theme.TEXT,
                       font=("Microsoft YaHei", 9),
                       activebackground=Theme.CARD_BG).pack(side=tk.LEFT, padx=4)

        if job_key in ("app_rules", "cache_clean"):
            self.button(inner, "📥 导入 Winapp2.ini", self._import_winapp2,
                        kind="ghost").pack(side=tk.LEFT, padx=8)
        if job_key == "deep":
            self.button(inner, "🗂️ 注册表备份/还原",
                        lambda: self._switch_view("page:page_registry"),
                        kind="ghost").pack(side=tk.LEFT, padx=8)

        self.scan_summary = tk.Label(inner, text="尚未扫描", bg=Theme.CARD_BG,
                                     fg=Theme.TEXT_LIGHT,
                                     font=("Microsoft YaHei", 9))
        self.scan_summary.pack(side=tk.LEFT, padx=12)

        # 表格（勾选列 + 来源备注 + 说明）
        table_holder = tk.Frame(self.content, bg=Theme.BG)
        table_holder.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 6))
        self.tree, _ = self.make_table(
            table_holder,
            ("sel", "category", "source", "path", "size", "desc"),
            (50, 90, 230, 300, 90, 380),
            headings=("选择", "分类", "来源", "路径 / 位置", "大小", "说明与影响"),
            height=12)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<KeyPress-space>", self._on_tree_key)
        self.tree.bind("<KeyPress-Return>", self._on_tree_key)
        self.tree.bind("<Double-1>", self._explain_selected)

        self._scan_rows = []
        self._restore_scan_view(job_key)

    def _restore_scan_view(self, job_key):
        """切页回来后恢复该入口正在进行的任务或已有的扫描结果。"""
        results = getattr(self, "_scan_results_by_job", {}).get(job_key)
        if results is not None:
            try:
                self.scan_results = list(results)
                if results:
                    self._render_scan_results(results)
            except Exception:
                hs_log.log_exception("恢复扫描结果失败")
        try:
            if getattr(self, "cleaning", False):
                self.clean_btn.config(state=tk.DISABLED, text="清理中...")
                self.scan_btn.config(state=tk.DISABLED)
                p, msg = getattr(self, "clean_progress", (0, "清理中…"))
                self.scan_summary.config(text="清理中 %d%%　%s" % (p, msg))
                return
            if (getattr(self, "scanning", False)
                    and getattr(self, "scan_running_job", "") == job_key):
                self.scan_btn.config(text="⏹ 停止扫描", bg=Theme.DANGER,
                                     command=self._stop_scan)
                self.clean_btn.config(state=tk.DISABLED)
                p, msg = getattr(self, "scan_progress", (0, "扫描中…"))
                self.scan_summary.config(text="扫描中 %d%%　%s" % (p, msg))
            elif getattr(self, "scanning", False):
                self.scan_btn.config(state=tk.DISABLED)
                self.clean_btn.config(state=tk.DISABLED)
                self.scan_summary.config(text="另一个扫描任务正在运行（切页不会停止）")
            elif results:
                self.scan_btn.config(text="🔍 重新扫描", bg=Theme.PRIMARY,
                                     command=self._start_scan)
        except Exception:
            pass

    def _import_winapp2(self):
        """可选导入用户自备的 Winapp2.ini；规则不随包分发。"""
        from tkinter import filedialog
        if not _hs_winapp2_mod:
            self.show_warning("提示", "Winapp2 导入器不可用")
            return
        path = filedialog.askopenfilename(
            title="选择 winapp2.ini",
            filetypes=[("Winapp2 规则", "*.ini"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            rules, stats = _hs_winapp2_mod.import_file(path)
        except Exception as e:
            self.show_warning("导入失败", str(e))
            return
        WINAPP2_RULES[:] = rules
        pending = []
        try:
            pending = _hs_winapp2_mod.removeself_rules(rules)
        except Exception:
            pass
        if pending:
            detail = "\n".join("· %s" % rid for rid in pending[:12])
            if not self.ask_yes_no(
                    "REMOVESELF 二次确认",
                    "以下 %d 条规则要求删除目录本身（REMOVESELF），已默认降级为只清内容：\n%s\n\n"
                    "只有确认后才会允许删除目录本身。是否全部确认？"
                    % (len(pending), detail)):
                chosen = []
            else:
                chosen = pending
            try:
                confirmed = list(WINAPP2_RULES)
                for rid in chosen:
                    confirmed = _hs_winapp2_mod.confirm_removeself(confirmed, rid)
                WINAPP2_RULES[:] = confirmed
            except Exception:
                hs_log.log_exception("REMOVESELF 确认失败")
        self.show_info(
            "Winapp2 导入完成",
            "导入 %d 条；跳过注册表条目 %d 条；跳过不支持条目 %d 条；"
            "跳过根目录通配 %d 条。\n\n"
            "规则仍会逐条经过 path_guard 护栏，越界路径只会进入 unsafe 报告，不会被删除。"
            "中风险规则默认不勾选；REMOVESELF 规则默认只清内容。"
            % (stats.get("imported", 0), stats.get("skipped_reg", 0),
               stats.get("skipped_unsupported", 0),
               stats.get("skipped_root_wildcard", 0)))
        if self.scan_job_key in ("app_rules", "cache_clean"):
            self._start_scan()

    def _show_cleanmgr_view(self):
        """Windows 官方 cleanmgr 处理器视图；不可逆项必须二次确认。"""
        self.section_title(
            self.content, "Windows 官方清理",
            "调用 cleanmgr 的 VolumeCaches 处理器。只改写白名单内的处理器；"
            "不可逆项必须显式确认，否则拒绝执行。")
        if not _hs_cleanmgr_mod:
            self.hint(self.content, "cleanmgr 模块不可用。")
            return
        card = self.card(self.content, pady=(0, 10))
        inner = tk.Frame(card, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=12)
        tk.Label(inner, text="选择要运行的官方处理器：", bg=Theme.CARD_BG,
                 fg=Theme.TEXT, font=("Microsoft YaHei", 10, "bold")).pack(anchor=tk.W)
        self._cleanmgr_vars = {}
        for name, (label, desc, irreversible) in _hs_cleanmgr_mod.HANDLERS.items():
            var = tk.BooleanVar(value=not irreversible)
            self._cleanmgr_vars[name] = var
            text = "%s　%s%s" % (label, desc, "　[不可逆]" if irreversible else "")
            tk.Checkbutton(
                inner, text=text, variable=var, bg=Theme.CARD_BG,
                fg=Theme.DANGER if irreversible else Theme.TEXT,
                activebackground=Theme.CARD_BG, selectcolor=Theme.CARD_BG,
                font=("Microsoft YaHei", 9)).pack(anchor=tk.W, pady=1)
        row = tk.Frame(inner, bg=Theme.CARD_BG)
        row.pack(fill=tk.X, pady=(10, 0))
        self.button(row, "▶ 运行官方清理", self._run_cleanmgr).pack(side=tk.LEFT)
        self.button(row, "打开官方选择界面", self._open_cleanmgr,
                    kind="ghost").pack(side=tk.LEFT, padx=8)
        self.hint(
            self.content,
            "释放量以磁盘可用空间差值为参考值；其它程序同时写盘会影响该数字。"
            "「更新清理」「以前的 Windows 安装」「回收站」不可逆，未确认时会被拒绝执行。")

    def _open_cleanmgr(self):
        if not _hs_cleanmgr_mod:
            return
        ok, msg = _hs_cleanmgr_mod.open_sageset()
        (self.show_info if ok else self.show_warning)("官方清理", msg)

    def _run_cleanmgr(self):
        if not _hs_cleanmgr_mod:
            return
        selected = [n for n, v in self._cleanmgr_vars.items() if v.get()]
        if not selected:
            self.show_warning("提示", "请先勾选至少一个官方清理项")
            return
        bad = [n for n in selected if n in _hs_cleanmgr_mod.IRREVERSIBLE]
        confirm = False
        if bad:
            confirm = self.ask_yes_no(
                "不可逆操作确认",
                "以下项目不可逆，确认后无法回退：\n\n"
                + "\n".join("· " + _hs_cleanmgr_mod.HANDLERS[n][0] for n in bad)
                + "\n\n是否继续？")
            if not confirm:
                # 明确走拒绝路径：不带确认调用，验证护栏确实拒绝
                rep = _hs_cleanmgr_mod.run(selected, confirm_irreversible=False)
                self.show_info("已拒绝执行",
                               "\n".join(rep.summary_lines(format_size)))
                return

        def work(progress_cb):
            progress_cb(5, "正在运行 cleanmgr...")
            return _hs_cleanmgr_mod.run(selected, confirm_irreversible=confirm)

        def done(rep):
            self._record_disk_snapshot("官方清理后", force=True)
            self.show_info("官方清理结果",
                           "\n".join(rep.summary_lines(format_size)))

        self.run_async(work, on_done=done,
                       on_progress=lambda _p, msg: self.set_status(msg))

    def _on_tree_click(self, event):
        """点击第一列切换勾选"""
        try:
            region = self.tree.identify_region(event.x, event.y)
            col = self.tree.identify_column(event.x)
            if region == "cell" and col == "#1":
                item = self.tree.identify_row(event.y)
                if item:
                    cur = self.tree.set(item, "sel")
                    self.tree.set(item, "sel", "" if cur == "✓" else "✓")
        except Exception:
            pass

    def _on_tree_key(self, event):
        """空格/回车切换当前行的勾选，保证键盘用户也能完成勾选。"""
        try:
            if event.keysym not in ("space", "Return"):
                return
            item = self.tree.focus()
            if not item:
                sel = self.tree.selection()
                item = sel[0] if sel else ""
            if item:
                cur = self.tree.set(item, "sel")
                self.tree.set(item, "sel", "" if cur == "✓" else "✓")
            return "break"
        except Exception:
            return "break"

    def _explain_selected(self, _event=None):
        """双击扫描结果：解释为什么可清理、删了会怎样、谁可能在用。"""
        try:
            sel = self.tree.selection()
            if not sel:
                return
            idx = self.tree.index(sel[0])
            if not (0 <= idx < len(self._scan_rows)):
                return
            import hs_explain
            r = self._scan_rows[idx]
            text = hs_explain.explain_text(r, format_size)
            self.show_info("规则解释 · %s" % getattr(r, "category", ""), text)
        except Exception as e:
            self.show_error("无法显示解释", str(e))

    def _toggle_select_all(self):
        val = "✓" if self.select_all_var.get() else ""
        for item in self.tree.get_children():
            self.tree.set(item, "sel", val)

    def _start_scan(self):
        if self.scanning:
            return
        if getattr(self, "cleaning", False):
            self.show_warning("正在清理", "请等待当前清理完成，或先停止清理。")
            return
        self.scanning = True
        self.scan_running_job = self.scan_job_key
        self._scan_cancelled = False
        self.scan_progress = (0, "")
        self.scan_btn.config(text="⏹ 停止扫描", bg=Theme.DANGER, command=self._stop_scan)
        self.clean_btn.config(state=tk.DISABLED)
        for row in self.tree.get_children():
            self.tree.delete(row)
        self.scan_summary.config(text="扫描中...")
        try:
            import scanner as _scanner
            _scanner.set_social_include_files(bool(self.social_files_var.get()))
        except Exception:
            pass

        job_key = self.scan_job_key

        def work(progress_cb):
            _title, _desc, fn = SCAN_JOBS.get(job_key, SCAN_JOBS["quick"])
            # 扫描引擎实例由 SCAN_JOBS 内部创建；通过 scanner.stop_all() 停止真实实例
            return fn(progress_cb)

        def on_progress(percent, _msg):
            if getattr(self, "_scan_cancelled", False):
                return
            self.scan_progress = (percent, _msg)
            try:
                self.set_status(_msg)
                if self.scan_summary.winfo_exists():
                    self.scan_summary.config(text=f"扫描中 {percent}%　{_msg}")
            except Exception:
                pass

        def on_done(results):
            # 切到别的入口后，旧入口的完成回调不能覆盖当前界面
            if getattr(self, "scan_running_job", "") != job_key:
                return
            cancelled = getattr(self, "_scan_cancelled", False)
            self.scanning = False
            self._scan_cancelled = False
            self.scan_running_job = ""
            if cancelled:
                self.set_status("扫描已停止")
            else:
                data = list(results or [])
                if not isinstance(getattr(self, "_scan_results_by_job", None), dict):
                    self._scan_results_by_job = {}
                self._scan_results_by_job[job_key] = data
                self.scan_results = data
                try:
                    if (job_key == getattr(self, "scan_job_key", "")
                            and self.tree.winfo_exists()):
                        self._render_scan_results(data)
                except Exception:
                    hs_log.log_exception("扫描结果渲染失败")
            try:
                if (job_key != getattr(self, "scan_job_key", "")):
                    return
                if self.scan_btn.winfo_exists():
                    self.scan_btn.config(
                        text="🔍 重新扫描" if not cancelled else "🔍 开始扫描",
                        bg=Theme.PRIMARY, command=self._start_scan, state=tk.NORMAL)
                if self.clean_btn.winfo_exists():
                    self.clean_btn.config(state=tk.NORMAL if not cancelled
                                          else tk.DISABLED)
            except Exception:
                pass

        self.run_async(work, on_done=on_done, on_progress=on_progress)

    def _stop_scan(self):
        """立即停止扫描：取消进度刷新、置位引擎停止标志，并恢复按钮。"""
        self._scan_cancelled = True
        self.scanning = False
        self.scan_progress = (0, "")
        try:
            import scanner
            scanner.stop_all()          # 停止 SCAN_JOBS 实际创建的引擎
        except Exception:
            hs_log.log_exception("停止扫描失败")
        self.scan_running_job = ""
        try:
            if self.scan_btn.winfo_exists():
                self.scan_btn.config(text="🔍 开始扫描", bg=Theme.PRIMARY,
                                     command=self._start_scan, state=tk.NORMAL)
            if self.clean_btn.winfo_exists() and not getattr(self, "cleaning", False):
                self.clean_btn.config(state=tk.NORMAL)
        except Exception:
            pass
        self.set_status("已停止扫描")

    def _render_scan_results(self, results):
        self.scan_results = list(results)
        # 所有结果统一补齐 .risk，未知类别按中风险处理，绝不默认 low
        try:
            import hs_explain
            hs_explain.annotate(self.scan_results)
        except Exception:
            hs_log.log_exception("风险分级标注失败")
        total_size = sum(getattr(r, "size", 0) for r in self.scan_results
                         if getattr(r, "cleanable", True))

        if not self.scan_results:
            self.scan_summary.config(text="未发现可清理项目")
            self.set_size_hint("")
            self.set_status("扫描完成，未发现问题")
            return

        sorted_results = sorted(self.scan_results, key=lambda x: getattr(x, "size", 0),
                                reverse=True)
        self._scan_rows = sorted_results
        risky_count = 0
        for r in sorted_results:
            size = getattr(r, "size", 0)
            risk = getattr(r, "risk", "low")
            # 中/高风险规则默认不勾选，必须由用户显式选择
            selected = "✓" if risk == "low" and getattr(r, "cleanable", True) else ""
            if risk in ("medium", "high"):
                risky_count += 1
            self.tree.insert("", tk.END, values=(
                selected,
                getattr(r, "category", ""),
                getattr(r, "source", ""),
                getattr(r, "path", ""),
                format_size(size) if size else "—",
                getattr(r, "description", ""),
            ))

        counts = {}
        hint_count = 0
        for r in self.scan_results:
            counts[getattr(r, "category", "其他")] = counts.get(getattr(r, "category", "其他"), 0) + 1
            if not getattr(r, "cleanable", True):
                hint_count += 1
        detail = "、".join(f"{k} {v} 项" for k, v in counts.items())
        if hint_count:
            detail += f"（其中提示项 {hint_count} 项不参与清理）"
        if risky_count:
            detail += f"（中高风险 {risky_count} 项默认未勾选）"
        self.scan_summary.config(text=f"共 {len(self.scan_results)} 项：{detail}")
        self.set_size_hint(f"可清理: {format_size(total_size)}")
        self.set_status(f"扫描完成，共 {len(self.scan_results)} 项，可清理 {format_size(total_size)}")
        self.clean_btn.config(state=tk.NORMAL)

    def _selected_rows(self):
        """返回被勾选的 ScanResult 列表"""
        selected = []
        for i, item in enumerate(self.tree.get_children()):
            if self.tree.set(item, "sel") == "✓":
                if i < len(self._scan_rows):
                    selected.append(self._scan_rows[i])
        return selected

    def _restore_last_clean(self):
        """从隔离区恢复上一次被清理的文件。"""
        if not _hs_safety_mod:
            self.show_warning("提示", "安全模块不可用，无法撤销")
            return
        if not self.ask_yes_no(
                "撤销清理",
                "将把上一次隔离的文件恢复到原始路径。若原路径已有同名文件，将跳过该项。\n\n是否继续？"):
            return

        def work(_progress_cb):
            try:
                return _hs_safety_mod.restore_last()
            except Exception as e:
                hs_log.log_exception("撤销清理失败")
                return 0, [str(e)], ""

        def done(result):
            ok_count, failed, manifest_id = result
            msg = "已恢复 %d 个项目" % ok_count
            if manifest_id:
                msg += "（清单 %s）" % manifest_id
            if failed:
                msg += "\n失败 %d 项：\n%s" % (
                    len(failed), "\n".join("· %s" % x for x in failed[:8]))
            self.show_info("撤销结果", msg)
            self.set_status("撤销完成：恢复 %d 项" % ok_count)
            self._record_disk_snapshot("撤销清理后", force=True)

        self.run_async(work, on_done=done,
                       on_progress=lambda _p, msg: self.set_status(msg))

    def _start_clean(self):
        if self.cleaning or not self.scan_results:
            return
        to_clean = self._selected_rows()
        if not to_clean:
            self.show_warning("提示", "请先勾选要清理的项目")
            return

        total_size = sum(getattr(r, "size", 0) for r in to_clean
                         if getattr(r, "cleanable", True))
        if not self.ask_yes_no(
                "确认清理",
                f"即将处理 {len(to_clean)} 个项目，可清理项合计约 {format_size(total_size)}。\n\n"
                "· 文件类操作默认进入隔离区，可从「撤销上次清理」恢复\n"
                "· 注册表类操作会先自动备份，备份失败将跳过\n"
                "· 提示类项目（如硬件告警）不会被执行删除\n\n是否继续？"):
            return

        # 中高风险项必须独立二次确认，防止"一键扫描 + 一次确认"清掉不可逆项
        risky = [r for r in to_clean
                 if getattr(r, "risk", "medium") in ("medium", "high")]
        if risky:
            lines = []
            for r in risky[:15]:
                lines.append("· [%s] %s / %s" % (
                    getattr(r, "risk", "medium"),
                    getattr(r, "category", ""),
                    getattr(r, "source", "") or getattr(r, "path", "")))
            if len(risky) > 15:
                lines.append("… 其余 %d 项" % (len(risky) - 15))
            if not self.ask_yes_no(
                    "高风险项目二次确认",
                    "本次勾选包含 %d 个中/高风险项目，其中部分操作不可恢复：\n%s\n\n"
                    "请确认已逐项核对，继续吗？" % (len(risky), "\n".join(lines))):
                return

        self.cleaning = True
        self.clean_job_key = self.scan_job_key
        self.clean_progress = (0, "")
        self.clean_btn.config(state=tk.DISABLED, text="清理中...")
        try:
            self.scan_btn.config(state=tk.DISABLED)
        except Exception:
            pass

        def work(progress_cb):
            before = None
            try:
                import hs_cleancore
                before = hs_cleancore.disk_snapshot("C:\\")
            except Exception:
                hs_cleancore = None
            restore_note = ""
            if _hs_safety_mod is not None:
                try:
                    if _hs_safety_mod.needs_restore_point(to_clean):
                        ok, msg = _hs_safety_mod.ensure_restore_point()
                        restore_note = "清理前还原点：%s" % msg
                except Exception as e:
                    restore_note = "清理前还原点创建失败：%s" % e
            freed, logs = self._dispatch_clean(to_clean, progress_cb)
            if restore_note:
                logs.insert(0, restore_note)
            if before is not None:
                try:
                    after = hs_cleancore.disk_snapshot("C:\\")
                    if after and not any("磁盘可用空间变化" in x for x in logs):
                        d = after[2] - before[2]
                        logs.append(
                            "磁盘可用空间变化：%s%s（参考值，其它程序同时在写盘）"
                            % ("+" if d >= 0 else "-", format_size(abs(d))))
                except Exception:
                    pass
            return freed, logs

        def on_progress(percent, _msg):
            self.clean_progress = (percent, _msg)
            try:
                self.set_status(_msg)
                if self.scan_summary.winfo_exists():
                    self.scan_summary.config(text=f"清理中 {percent}%　{_msg}")
            except Exception:
                pass

        def on_done(result):
            self.cleaning = False
            self.clean_progress = (0, "")
            freed, logs = result
            self.set_status(f"清理完成，释放 {format_size(freed)}")
            # 清理完成后强制记录一次快照，让趋势图能体现本次清理释放了多少空间
            self._record_disk_snapshot("清理后", force=True)
            ui_ok = False
            try:
                ui_ok = bool(self.clean_btn.winfo_exists())
            except Exception:
                ui_ok = False
            if not ui_ok:
                return
            try:
                self.clean_btn.config(state=tk.NORMAL, text="🧹 一键清理")
                if self.scan_btn.winfo_exists():
                    self.scan_btn.config(state=tk.NORMAL)
            except Exception:
                pass
            failed_lines = [x for x in logs if "失败" in x or "跳过注册表" in x]
            summary = (
                ("清理完成（含 %d 项失败/跳过）\n\n" % len(failed_lines))
                if failed_lines else "清理完成！\n\n")
            summary += f"释放空间：{format_size(freed)}\n"
            if logs:
                summary += "\n执行记录：\n" + "\n".join(f"· {line}" for line in logs[:12])
                if len(logs) > 12:
                    summary += f"\n… 其余 {len(logs) - 12} 条略"
            summary += "\n\n部分更改（如休眠、虚拟内存相关）需重启后生效。"
            self.show_info("清理完成", summary)
            # 只刷新发起清理的那个入口，避免把当前入口的结果覆盖掉
            if getattr(self, "clean_job_key", "") == getattr(self, "scan_job_key", ""):
                self._start_scan()

        self.run_async(work, on_done=on_done, on_progress=on_progress)
