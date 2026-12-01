# -*- coding: utf-8 -*-
"""空间洞察页（page_insights）。

三个 Tab：
  预测   disk trend 线性回归：当前占用 / 每天增长 / 预计写满天 / 建议
  周报   近 N 天空间变化、清理批次、重复文件、启动项、3 条建议，可向顾问提问
  剧本   recipe 列表、只读预览（dry-run）、显式执行

全部只读或调用既有引擎 API；预测/周报在后台线程计算，页面销毁后回调自动丢弃。

主控接入（main.py / app_constants.py，本次不改）：
    NAV_GROUPS 增加 ("🔮  空间洞察", "page:page_insights")
    由现有 _show_page_module("page_insights") 动态加载。
"""

import tkinter as tk
from tkinter import ttk

from page_base import PageBase
import hs_advisor
import hs_forecast
import hs_recipes

_FONT = ("Microsoft YaHei", 9)


def _grow(widget):
    """card() 不支持 expand，这里对已 pack 的卡片补一次 expand。"""
    try:
        widget.pack_configure(expand=True)
    except Exception:
        pass
    return widget


def build(app, parent):
    return InsightsPage(app, parent).build()


class InsightsPage(PageBase):
    """空间洞察页；三个 Tab 各自独立刷新，互不阻塞。"""

    def __init__(self, app, parent, runner=None, advice=None):
        PageBase.__init__(self, app, parent)
        self.runner = runner or hs_recipes.RecipeRunner()
        self.advice = advice or hs_advisor
        self.drive_var = tk.StringVar(value="C")
        self.days_var = tk.StringVar(value="7")
        self.question_var = tk.StringVar(value="")
        self.recipes = []
        self.forecast_text = None
        self.report_text = None
        self.recipe_text = None
        self._forecast_cache = []

    # ==================== 界面 ====================

    def build(self):
        app, parent, T = self.app, self.parent, self.app.THEME
        app.section_title(
            parent, "空间洞察",
            "用本机历史快照做趋势预测，汇总周报，并把多步维护固化成可预览的剧本。"
            "所有计算都在本机完成。")

        notebook = ttk.Notebook(parent)
        notebook.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 12))
        self._build_forecast_tab(notebook, T)
        self._build_report_tab(notebook, T)
        self._build_recipe_tab(notebook, T)

        self.bind_page_destroy()
        self.refresh_forecast()
        self.refresh_recipes()
        return self

    # -------------------- 预测 --------------------

    def _build_forecast_tab(self, notebook, T):
        app = self.app
        tab = tk.Frame(notebook, bg=T.BG)
        notebook.add(tab, text="空间预测")

        card = app.card(tab, pady=(8, 8))
        bar = tk.Frame(card, bg=T.CARD_BG)
        bar.pack(fill=tk.X, padx=16, pady=10)
        tk.Label(bar, text="盘符：", bg=T.CARD_BG, fg=T.TEXT,
                 font=_FONT).pack(side=tk.LEFT)
        self.drive_box = ttk.Combobox(bar, textvariable=self.drive_var, width=4,
                                      state="readonly", values=["C"], font=_FONT)
        self.drive_box.pack(side=tk.LEFT, padx=(0, 12))
        app.button(bar, "🔁 重新预测", self.refresh_forecast).pack(side=tk.LEFT)
        app.button(bar, "📈 全部盘符", self.refresh_forecast_all,
                   kind="ghost").pack(side=tk.LEFT, padx=6)

        card2 = _grow(app.card(tab, pady=(0, 8), fill=tk.BOTH))
        self.forecast_text = tk.Text(card2, height=12, wrap=tk.WORD, bd=0,
                                     font=_FONT, bg=T.CARD_BG, fg=T.TEXT)
        self.forecast_text.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)

    # -------------------- 周报 --------------------

    def _build_report_tab(self, notebook, T):
        app = self.app
        tab = tk.Frame(notebook, bg=T.BG)
        notebook.add(tab, text="周报与建议")

        card = app.card(tab, pady=(8, 8))
        bar = tk.Frame(card, bg=T.CARD_BG)
        bar.pack(fill=tk.X, padx=16, pady=10)
        tk.Label(bar, text="统计天数：", bg=T.CARD_BG, fg=T.TEXT,
                 font=_FONT).pack(side=tk.LEFT)
        ttk.Combobox(bar, textvariable=self.days_var, width=4, state="readonly",
                     values=["7", "14", "30"], font=_FONT).pack(side=tk.LEFT,
                                                                padx=(0, 10))
        app.button(bar, "📝 生成周报", self.refresh_report).pack(side=tk.LEFT)
        tk.Label(bar, text="  问顾问：", bg=T.CARD_BG, fg=T.TEXT,
                 font=_FONT).pack(side=tk.LEFT)
        entry = tk.Entry(bar, textvariable=self.question_var, width=28,
                         font=_FONT, bd=1, relief=tk.SOLID)
        entry.pack(side=tk.LEFT, padx=(0, 6))
        entry.bind("<Return>", lambda _e: self.ask_advisor())
        app.button(bar, "提问", self.ask_advisor, kind="ghost").pack(side=tk.LEFT)

        card2 = _grow(app.card(tab, pady=(0, 8), fill=tk.BOTH))
        self.report_text = tk.Text(card2, height=14, wrap=tk.WORD, bd=0,
                                   font=_FONT, bg=T.CARD_BG, fg=T.TEXT)
        self.report_text.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)
        self._set_text(self.report_text,
                       "点「生成周报」查看近 7 天的空间变化、清理批次、重复文件、"
                       "启动项与建议。")

    # -------------------- 剧本 --------------------

    def _build_recipe_tab(self, notebook, T):
        app = self.app
        tab = tk.Frame(notebook, bg=T.BG)
        notebook.add(tab, text="清理剧本")

        bar_card = app.card(tab, pady=(8, 8))
        bar = tk.Frame(bar_card, bg=T.CARD_BG)
        bar.pack(fill=tk.X, padx=16, pady=10)
        app.button(bar, "🔁 刷新", self.refresh_recipes, kind="ghost").pack(side=tk.LEFT)
        app.button(bar, "🧪 预览（dry-run）", self.preview_recipe).pack(
            side=tk.LEFT, padx=6)
        app.button(bar, "▶ 执行", self.run_recipe, kind="warning").pack(side=tk.LEFT)

        table_card = _grow(app.card(tab, pady=(0, 8), fill=tk.BOTH))
        body = tk.Frame(table_card, bg=T.CARD_BG)
        body.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)
        self.recipe_tree, _container = app.make_table(
            body, ("name", "risk", "steps", "source"), (240, 80, 80, 80),
            headings=("剧本", "风险", "步骤数", "来源"), height=6)

        out_card = _grow(app.card(tab, pady=(0, 8), fill=tk.BOTH))
        self.recipe_text = tk.Text(out_card, height=10, wrap=tk.WORD, bd=0,
                                   font=_FONT, bg=T.CARD_BG, fg=T.TEXT)
        self.recipe_text.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)
        self._set_text(self.recipe_text, "选择一个剧本后点「预览」查看每一步的影响。")

    # ==================== 预测 ====================

    def refresh_forecast(self):
        try:
            self._forecast_cache = hs_forecast.forecast_all(days=30)
        except Exception as exc:
            self._set_text(self.forecast_text, "预测失败：%s" % exc)
            return
        drives = [item["drive"] for item in self._forecast_cache]
        try:
            self.drive_box.config(values=drives or ["C"])
        except Exception:
            pass
        if drives and self.drive_var.get() not in drives:
            self.drive_var.set(drives[0])
        drive = self.drive_var.get() or "C"
        item = next((x for x in self._forecast_cache if x["drive"] == drive), None)
        if item is None:
            history = hs_forecast.load_history()
            item = hs_forecast.forecast(drive=drive, history=history)
        self._render_forecast(item)

    def refresh_forecast_all(self):
        try:
            items = hs_forecast.forecast_all(days=30)
        except Exception as exc:
            self._set_text(self.forecast_text, "预测失败：%s" % exc)
            return
        if not items:
            self._set_text(self.forecast_text,
                           "还没有磁盘历史快照。程序每次启动和清理后都会记录，"
                           "积累 3 个以上样本即可预测。")
            return
        lines = [hs_forecast.summary_text(items), ""]
        for item in items:
            lines.append(item.get("text", ""))
            lines.append("")
        self._set_text(self.forecast_text, "\n".join(lines).strip())

    def _render_forecast(self, item):
        if not isinstance(item, dict):
            self._set_text(self.forecast_text, "没有可用的预测结果。")
            return
        if item.get("status") != "ok":
            self._set_text(self.forecast_text, item.get("text")
                           or "样本不足，暂时无法预测。")
            return
        days_to_full = item.get("days_to_full")
        head = ("%s 盘预测（置信度 %s）" % (item["drive"], item["confidence"]))
        lines = [
            head, "",
            "当前已用：%.1f GB / %.1f GB，剩余 %.1f GB"
            % (item["current_gb"], item["capacity_gb"], item["free_gb"]),
            "每天变化：%+.2f GB（R2=%.2f，%d 个样本 / %.1f 天）"
            % (item["slope_gb_per_day"], item["r2"], item["samples"],
               item["span_days"]),
            "预计写满：%s" % ("%.1f 天后" % days_to_full if days_to_full
                             is not None else "按当前趋势不会写满"),
            "30 天后预计剩余：%.1f GB" % item["projected_free_gb"],
            "",
            "建议：" + item["recommendation"],
            "",
            item["text"],
        ]
        self._set_text(self.forecast_text, "\n".join(lines))

    # ==================== 周报 ====================

    def refresh_report(self):
        days = self._days()
        self._set_text(self.report_text, "正在统计近 %d 天数据..." % days)
        self.app.run_async(lambda progress: self.advice.weekly_report(days=days),
                           on_done=self.guard(self._render_report))

    def _days(self):
        try:
            return max(1, int(self.days_var.get()))
        except (TypeError, ValueError):
            return 7

    def _render_report(self, report):
        if not isinstance(report, dict) or not report.get("text"):
            self._set_text(self.report_text, "周报生成失败：%s" % (report,))
            return
        self._set_text(self.report_text, report["text"])
        self._set_status("周报已生成")

    def ask_advisor(self):
        question = self.question_var.get().strip()
        if not question:
            self._set_status("请先输入问题")
            return
        self._set_text(self.report_text, "思考中：" + question)
        self.app.run_async(lambda progress: self.advice.ask(question),
                           on_done=self.guard(self._render_answer))

    def _render_answer(self, result):
        result = result or {}
        if not isinstance(result, dict) or not result.get("answer"):
            self._set_text(self.report_text, "没有获得回答：%s" % (result,))
            return
        source = "本机模型" if result.get("source") == "ollama" else "本地规则"
        lines = ["问：" + str(result.get("question", "")),
                 "答（%s）：" % source, "", str(result.get("answer"))]
        error = (result.get("llm") or {}).get("error")
        if error:
            lines += ["", "（模型未启用：%s，已回退本地规则）" % error]
        self._set_text(self.report_text, "\n".join(lines))

    # ==================== 剧本 ====================

    def refresh_recipes(self):
        try:
            self.recipes = self.runner.list()
        except Exception as exc:
            self._set_text(self.recipe_text, "读取剧本失败：%s" % exc)
            return
        try:
            for item in self.recipe_tree.get_children():
                self.recipe_tree.delete(item)
            for recipe in self.recipes:
                self.recipe_tree.insert("", tk.END, iid=recipe["id"], values=(
                    recipe.get("name", recipe["id"]),
                    recipe.get("risk", "medium"),
                    len(recipe.get("steps") or []),
                    "内置" if recipe.get("builtin") else "自定义"))
        except Exception:
            return
        if not self.recipes:
            self._set_text(self.recipe_text, "还没有可用剧本。")

    def _selected_recipe(self):
        try:
            selection = self.recipe_tree.selection()
        except Exception:
            return None
        if not selection:
            self._set_status("请先选择一个剧本")
            return None
        rid = selection[0]
        return next((r for r in self.recipes if r["id"] == rid), None)

    def preview_recipe(self):
        recipe = self._selected_recipe()
        if recipe is None:
            return
        self._set_text(self.recipe_text, "正在预览：%s ..." % recipe.get("name"))
        self.app.run_async(
            lambda progress: self.runner.run(recipe["id"], dry_run=True),
            on_done=self.guard(self._render_recipe_result))

    def run_recipe(self):
        recipe = self._selected_recipe()
        if recipe is None:
            return
        if not self._confirm("执行剧本",
                             "将真实执行「%s」，可能删除缓存并清空回收站。\n"
                             "建议先预览确认每一步。继续？" % recipe.get("name")):
            return
        self._set_text(self.recipe_text, "正在执行：%s ..." % recipe.get("name"))
        self.app.run_async(
            lambda progress: self.runner.run(recipe["id"], dry_run=False),
            on_done=self.guard(self._render_recipe_result))

    def _render_recipe_result(self, result):
        result = result or {}
        if not isinstance(result, dict):
            self._set_text(self.recipe_text, "剧本执行失败：%s" % (result,))
            return
        lines = [result.get("text") or "", ""]
        for step in result.get("steps") or []:
            flag = "OK" if step.get("ok") else "FAIL"
            lines.append("[%s] %d. %s：%s" % (flag, step.get("index", 0),
                                              step.get("label", step.get("action")),
                                              step.get("message", "")))
        errors = result.get("errors") or []
        if errors:
            lines += ["", "未完成："] + ["- " + str(e) for e in errors]
        self._set_text(self.recipe_text, "\n".join(lines))
        self._set_status(result.get("text") or "剧本执行完成")

    # ==================== 输出 ====================

    def _set_text(self, widget, text):
        if widget is None:
            return
        try:
            widget.config(state=tk.NORMAL)
            widget.delete("1.0", tk.END)
            widget.insert("1.0", str(text))
            widget.config(state=tk.DISABLED)
        except Exception:
            pass


__all__ = ["build", "InsightsPage"]
