# -*- coding: utf-8 -*-
"""撤销与时间线页面（page_undo）。

列出 hs_safety.Manifest 记录的清理批次，支持恢复选中批次、清理过期、
导出 CSV 报告。恢复是危险操作：二次确认 + 后台线程 + 逐项失败不中断。

主控接入（main.py / app_constants.py）：
    NAV_GROUPS 里增加 ("♻️  撤销与时间线", "page:page_undo")
    页面由 _show_page_module("page_undo") 动态加载，无需改 main.py 逻辑。
"""

import os
import time
import tkinter as tk

from page_base import PageBase
from hs_undo import UndoManager

_FONT = ("Microsoft YaHei", 9)


def _size_text(num):
    try:
        from scanner import format_size
        return format_size(int(num or 0))
    except Exception:
        value = float(num or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                return ("%d %s" % (value, unit)) if unit == "B" else (
                    "%.1f %s" % (value, unit))
            value /= 1024.0
        return "0 B"


def _retention_days():
    """优先读用户配置；读不到就用 7 天默认值，绝不因配置损坏影响页面。"""
    try:
        import hs_atomic
        import hs_config
        data = hs_atomic.read_json(hs_config.default_path(), None)
        if isinstance(data, dict):
            days = int(data.get("undo_days") or 0)
            if 1 <= days <= 365:
                return days
    except Exception:
        pass
    return 7


class UndoPage(PageBase):
    """撤销页控制器；所有耗时读写走后台线程。"""

    def __init__(self, app, parent, manager=None):
        PageBase.__init__(self, app, parent)
        self.manager = manager or UndoManager(retention_days=_retention_days())
        self.batches = []
        self.stats = {}
        self._busy = False

    # ==================== 界面 ====================

    def build(self):
        app, parent = self.app, self.parent
        app.section_title(
            parent, "撤销与时间线",
            "列出每次清理的批次与可恢复条目。只有进入过隔离区的文件才能恢复；"
            "恢复前会校验原路径，任何一项失败都不会影响其余条目。")

        bar_card = app.card(parent, pady=(0, 8))
        bar = tk.Frame(bar_card, bg=self.TH.CARD_BG)
        bar.pack(fill=tk.X, padx=16, pady=10)

        self.btn_refresh = app.button(bar, "🔄 刷新", self.refresh, kind="ghost")
        self.btn_refresh.pack(side=tk.LEFT)
        self.btn_restore = app.button(bar, "↩ 恢复选中", self.restore_selected,
                                      kind="primary")
        self.btn_restore.pack(side=tk.LEFT, padx=6)
        self.btn_prune = app.button(bar, "🧹 清理过期", self.prune_expired,
                                    kind="danger")
        self.btn_prune.pack(side=tk.LEFT)
        app.button(bar, "📤 导出报告", self.export_report,
                   kind="ghost").pack(side=tk.LEFT, padx=6)

        self.summary = tk.Label(bar_card, text="正在读取清理记录...",
                                bg=self.TH.CARD_BG, fg=self.TH.TEXT,
                                font=("Microsoft YaHei", 10), anchor=tk.W,
                                justify=tk.LEFT, wraplength=900)
        self.summary.pack(fill=tk.X, padx=16, pady=(0, 12))

        holder = tk.Frame(parent, bg=self.TH.BG)
        holder.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 10))
        self.tree, self.table_holder = app.make_table(
            holder,
            ("time", "items", "bytes", "state", "expires"),
            (180, 90, 110, 150, 180),
            headings=("清理时间", "条目数", "可恢复体积", "状态", "过期时间"),
            height=12)

        self.empty_label = tk.Label(
            holder,
            text="暂无可恢复的清理批次。\n清理时进入隔离区的文件会出现在这里；"
                 "永久删除的项目不会留下记录。",
            bg=self.TH.BG, fg=self.TH.TEXT_LIGHT, font=("Microsoft YaHei", 10),
            justify=tk.LEFT, anchor=tk.W, wraplength=820)
        self.empty_label.pack(fill=tk.X, pady=(8, 0))

        app.hint(parent,
                 "数据保存在 %LOCALAPPDATA%\\HeShuHS\\manifests，"
                 "默认保留 7 天、最多占用 20GB；过期批次会被自动清理。")

        self.bind_page_destroy([holder, bar_card])
        self.refresh()
        return self

    # ==================== 数据刷新 ====================

    def refresh(self):
        if self._busy:
            return False
        self._busy = True
        self._set_status("正在读取清理记录...")

        def work(_progress):
            return {"batches": self.manager.list_batches(),
                    "stats": self.manager.stats()}

        self._run_async(work, self.guard(self._render))
        return True

    def _render(self, data):
        self._busy = False
        if not isinstance(data, dict):
            return
        self.batches = data.get("batches") or []
        self.stats = data.get("stats") or {}
        self._fill_table()
        self._fill_summary()
        self._set_status("共 %d 个清理批次" % len(self.batches))

    def _fill_table(self):
        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
            for row in self.batches:
                state = "已恢复" if row.get("restored") else (
                    "已过期" if row.get("expires", 0) < time.time() else "可恢复")
                self.tree.insert(
                    "", "end", iid=row["id"],
                    values=(row.get("time_text") or "",
                            int(row.get("rollback_items") or 0),
                            _size_text(row.get("bytes")),
                            state,
                            time.strftime("%Y-%m-%d %H:%M",
                                          time.localtime(row.get("expires") or 0))))
            if self.batches:
                self.empty_label.pack_forget()
            else:
                self.empty_label.pack(fill=tk.X, pady=(8, 0))
        except tk.TclError:
            pass

    def _fill_summary(self):
        stats = self.stats or {}
        if not stats.get("batches"):
            text = "还没有可恢复的清理记录。"
        else:
            text = ("共 %d 个批次、%d 个条目，可恢复体积约 %s；"
                    "配额 %s，已用约 %s。") % (
                stats.get("batches", 0), stats.get("items", 0),
                _size_text(stats.get("bytes")),
                _size_text(stats.get("quota_bytes")),
                _size_text(stats.get("quota_used")))
            if stats.get("expired"):
                text += "其中 %d 个批次已过期，建议清理。" % stats["expired"]
        try:
            self.summary.config(text=text)
        except tk.TclError:
            pass

    # ==================== 操作 ====================

    def _selected_id(self):
        try:
            selection = self.tree.selection()
        except tk.TclError:
            return ""
        if not selection:
            return ""
        return str(selection[0])

    def restore_selected(self):
        batch_id = self._selected_id()
        if not batch_id:
            self._info("未选择批次", "请先在表格中选择一个清理批次。")
            return False
        row = next((r for r in self.batches if r["id"] == batch_id), None)
        if row is not None and row.get("restored"):
            self._info("无需恢复", "该批次的条目已全部恢复。")
            return False
        count = row.get("rollback_items", 0) if row else 0
        if count == 0:
            self._info("不可恢复", "该批次没有隔离副本，无法恢复。")
            return False
        if not self._confirm(
                "恢复前确认",
                "将把 %d 个条目移回原位置。\n"
                "若原位置已有同名文件，会跳过而不是覆盖。是否继续？" % count):
            return False
        if not self._confirm(
                "再次确认恢复",
                "恢复会修改磁盘上的真实文件，操作不可撤销。\n"
                "确认恢复批次 %s 吗？" % batch_id):
            return False

        self._set_busy(True, "正在恢复...")

        def work(_progress):
            return self.manager.restore(batch_id)

        self._run_async(work, self.guard(self._after_restore))
        return True

    def _after_restore(self, result):
        self._set_busy(False, "")
        restored, failed = self._as_pair(result)
        if restored is None:
            restored, failed = 0, ["恢复结果异常"]
        failed = list(failed or [])
        message = "已恢复 %d 项。" % int(restored or 0)
        if failed:
            message += "\n%d 项失败，前几条原因：\n" % len(failed)
            message += "\n".join(failed[:8])
        self._set_status(message.splitlines()[0])
        if failed:
            self._warn("恢复部分完成", message)
        else:
            self._info("恢复完成", message)
        self.refresh()

    def prune_expired(self):
        stats = self.stats or {}
        expired = int(stats.get("expired") or 0)
        if not expired:
            self._info("无需清理", "当前没有过期批次。")
            return False
        if not self._confirm(
                "清理过期批次",
                "将删除 %d 个过期批次及其隔离副本，删除后无法恢复。\n"
                "是否继续？" % expired):
            return False
        if not self._confirm(
                "再次确认",
                "确认永久删除这些过期批次吗？"):
            return False

        self._set_busy(True, "正在清理过期批次...")

        def work(_progress):
            return self.manager.prune()

        self._run_async(work, self.guard(self._after_prune))
        return True

    def _after_prune(self, result):
        self._set_busy(False, "")
        removed, freed = self._as_pair(result)
        removed = int(removed or 0)
        freed = int(freed or 0)
        self._info("清理完成",
                   "已删除 %d 个批次，释放约 %s。" % (removed, _size_text(freed)))
        self._set_status("已清理 %d 个批次" % removed)
        self.refresh()

    def export_report(self):
        from tkinter import filedialog
        try:
            dest = filedialog.asksaveasfilename(
                parent=getattr(self.app, "root", None),
                title="导出撤销报告",
                defaultextension=".csv",
                initialfile="heshu-undo-%s.csv" % time.strftime("%Y%m%d"),
                filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        except tk.TclError:
            return False
        if not dest:
            return False
        self._set_busy(True, "正在导出报告...")

        def work(_progress):
            return self.manager.export_report(dest)

        self._run_async(work, self.guard(self._after_export))
        return True

    def _after_export(self, path):
        self._set_busy(False, "")
        if path and os.path.exists(path):
            self._info("导出完成", "报告已保存到：\n%s" % path)
            self._set_status("报告已导出")
        else:
            self._warn("导出失败", "报告写入失败，请换一个目录重试。")

    # ==================== 小工具 ====================

    def _run_async(self, work, on_done):
        runner = getattr(self.app, "run_async", None)
        if callable(runner):
            runner(work, on_done=on_done)
            return
        try:
            result = work(lambda percent, msg: None)
        except Exception as exc:
            if on_done is not None:
                on_done(exc)
            return
        if on_done is not None:
            on_done(result)

    def _set_busy(self, busy, text):
        self._busy = bool(busy)
        state = tk.DISABLED if busy else tk.NORMAL
        for name in ("btn_refresh", "btn_restore", "btn_prune"):
            button = getattr(self, name, None)
            try:
                button.config(state=state)
            except (AttributeError, tk.TclError):
                pass
        if text:
            self._set_status(text)


def build(app, parent):
    return UndoPage(app, parent).build()


__all__ = ["UndoPage", "build"]
