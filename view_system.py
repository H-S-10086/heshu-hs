# -*- coding: utf-8 -*-
"""电脑体检视图。"""
import tkinter as tk
from tkinter import ttk, messagebox
from app_constants import (Theme, _health_mod, _disktrend_mod, _hardware_mod,
                           _drivers_mod, _startup_mod, _network_mod)
from scanner import format_size


class ViewSystemMixin(object):
    def _show_checkup(self):
        self.section_title(self.content, "电脑体检",
                           "从空间、内存、垃圾、启动项、硬盘健康、温度、系统维护七个维度综合评分，"
                           "给出可执行的优化建议。")

        top = self.card(self.content, pady=(0, 10))
        inner = tk.Frame(top, bg=Theme.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=14)

        # 评分圆环
        self.gauge_canvas = tk.Canvas(inner, width=170, height=170, bg=Theme.CARD_BG,
                                      highlightthickness=0)
        self.gauge_canvas.pack(side=tk.LEFT, padx=(0, 24))
        self._draw_gauge(0, "#cccccc", "待体检")

        right = tk.Frame(inner, bg=Theme.CARD_BG)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.checkup_summary = tk.Label(right, text="点击「开始体检」检查电脑状态",
                                        bg=Theme.CARD_BG, fg=Theme.TEXT,
                                        font=("Microsoft YaHei", 12), justify=tk.LEFT,
                                        wraplength=700, anchor=tk.W)
        self.checkup_summary.pack(anchor=tk.W, pady=(6, 12))

        btn_row = tk.Frame(right, bg=Theme.CARD_BG)
        btn_row.pack(anchor=tk.W)
        self.checkup_btn = self.button(btn_row, "🩺 开始体检", self._run_checkup)
        self.checkup_btn.pack(side=tk.LEFT)
        self.button(btn_row, "仅快速体检（跳过温度与硬盘）",
                    lambda: self._run_checkup(include_slow=False),
                    kind="ghost").pack(side=tk.LEFT, padx=8)

        prog_holder = tk.Frame(right, bg=Theme.CARD_BG)
        prog_holder.pack(fill=tk.X, pady=(12, 0))
        prog_frame = tk.Frame(prog_holder, bg=Theme.CARD_BG)
        prog_frame.pack(fill=tk.X)
        self.checkup_progress = ttk.Progressbar(prog_frame, mode="determinate")
        self.checkup_progress.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.checkup_progress_label = tk.Label(prog_frame, text="0%", bg=Theme.CARD_BG,
                                                fg=Theme.PRIMARY,
                                                font=("Microsoft YaHei", 9, "bold"), width=5)
        self.checkup_progress_label.pack(side=tk.LEFT, padx=8)

        # 结果表格
        self.section_title(self.content, "检查明细", "")
        table_holder = tk.Frame(self.content, bg=Theme.BG)
        table_holder.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 10))
        self.checkup_tree, _ = self.make_table(
            table_holder,
            ("name", "status", "detail", "suggestion"),
            (130, 80, 420, 340),
            headings=("检查项", "状态", "详情", "建议"),
            height=8)
        try:
            self.checkup_tree.tag_configure("bad", foreground=Theme.DANGER)
            self.checkup_tree.tag_configure("warn", foreground=Theme.WARNING)
            self.checkup_tree.tag_configure("ok", foreground=Theme.ACCENT)
        except Exception:
            pass

    def _draw_gauge(self, score, color, grade):
        """绘制评分圆环"""
        c = self.gauge_canvas
        c.delete("all")
        c.create_oval(16, 16, 154, 154, outline="#eef2f6", width=14)
        if score > 0:
            extent = -359.9 * min(score, 100) / 100.0
            c.create_arc(16, 16, 154, 154, start=90, extent=extent,
                         style="arc", outline=color, width=14)
        c.create_text(85, 76, text=str(score), fill=color,
                      font=("Microsoft YaHei", 30, "bold"))
        c.create_text(85, 112, text=grade, fill=Theme.TEXT_LIGHT,
                      font=("Microsoft YaHei", 11))

    def _run_checkup(self, include_slow=True):
        if not _health_mod:
            self.show_error("模块缺失", "health.py 未能加载，无法执行体检。")
            return
        self.checkup_btn.config(state=tk.DISABLED, text="体检中...")

        def work(progress_cb):
            engine = _health_mod.HealthEngine(progress_cb)
            return engine.run_checkup(include_slow=include_slow)

        def on_progress(percent, _msg):
            self.checkup_progress["value"] = percent
            self.checkup_progress_label.config(text=f"{percent}%")

        def on_done(result):
            self.checkup_btn.config(state=tk.NORMAL, text="🩺 重新体检")
            self._render_checkup(result)

        self.run_async(work, on_done=on_done, on_progress=on_progress)

    def _render_checkup(self, result):
        score = result.get("score", 0)
        grade = result.get("grade", "未知")
        color = (Theme.ACCENT if score >= 75 else
                 Theme.PRIMARY if score >= 60 else
                 Theme.WARNING if score >= 40 else Theme.DANGER)
        self._draw_gauge(score, color, grade)

        items = result.get("items", [])
        actions = result.get("actions", [])
        text = f"健康评分 {score} 分（{grade}）　检查时间 {result.get('checked_at', '')}\n"
        if actions:
            text += "需要优先处理：" + "、".join(a["name"] for a in actions[:4])
        else:
            text += "各项指标均处于健康范围，继续保持。"
        self.checkup_summary.config(text=text)

        for row in self.checkup_tree.get_children():
            self.checkup_tree.delete(row)
        for it in items:
            ratio = it["score"] / max(it["max_score"], 1)
            tag = "ok" if ratio >= 0.75 else ("warn" if ratio >= 0.45 else "bad")
            self.checkup_tree.insert("", tk.END,
                                     values=(it["name"], it["status"], it["detail"],
                                             it["suggestion"]),
                                     tags=(tag,))
