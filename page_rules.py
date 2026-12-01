# -*- coding: utf-8 -*-
"""规则市场页（page_rules）。

功能：已安装规则包列表、启用/禁用、回滚、删除、导入文件、查看详情、
只读 dry-run 预演。导入走系统文件对话框；删除/回滚需要二次确认。

主控接入（main.py / app_constants.py，本次不改）：
    NAV_GROUPS 增加 ("🧩  规则市场", "page:page_rules")
    由现有 _show_page_module("page_rules") 动态加载。
"""

import os
import time
import tkinter as tk
from tkinter import filedialog, ttk

from page_base import PageBase
import hs_rules_market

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


def _grow(widget):
    """card() 不支持 expand，这里对已 pack 的卡片补一次 expand。"""
    try:
        widget.pack_configure(expand=True)
    except Exception:
        pass
    return widget


def _time_text(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "未知"


def build(app, parent):
    return RulesPage(app, parent).build()


class RulesPage(PageBase):
    """规则市场页控制器；耗时的签名校验/dry-run 全部走后台线程。"""

    def __init__(self, app, parent, market=None):
        PageBase.__init__(self, app, parent)
        self.market = market or hs_rules_market.RuleMarket()
        self.packs = []
        self._busy = False
        self._empty_label = None
        self._detail = None

    # ==================== 界面 ====================

    def build(self):
        app, parent, T = self.app, self.parent, self.app.THEME
        app.section_title(
            parent, "规则市场",
            "导入带 Ed25519 签名的规则包。安装前会先校验签名，再做静态分析与只读 "
            "dry-run；旧版本保留，可随时回滚。")

        bar_card = app.card(parent, pady=(0, 8))
        bar = tk.Frame(bar_card, bg=T.CARD_BG)
        bar.pack(fill=tk.X, padx=16, pady=10)
        app.button(bar, "📥 导入规则包", self.import_pack).pack(side=tk.LEFT)
        app.button(bar, "🔁 刷新", self.refresh, kind="ghost").pack(
            side=tk.LEFT, padx=6)
        app.button(bar, "📄 查看详情", self.show_detail, kind="ghost").pack(
            side=tk.LEFT, padx=6)
        app.button(bar, "🧪 试运行", self.dry_run, kind="ghost").pack(
            side=tk.LEFT, padx=6)
        app.button(bar, "✅ 启用", self.enable_selected, kind="success").pack(
            side=tk.LEFT, padx=6)
        app.button(bar, "⏸ 禁用", self.disable_selected, kind="warning").pack(
            side=tk.LEFT, padx=6)
        app.button(bar, "↩ 回滚", self.rollback_selected).pack(side=tk.LEFT, padx=6)
        app.button(bar, "🗑 删除", self.remove_selected, kind="danger").pack(
            side=tk.LEFT, padx=6)

        table_card = _grow(app.card(parent, pady=(0, 8), fill=tk.BOTH))
        body = tk.Frame(table_card, bg=T.CARD_BG)
        body.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)
        self.tree, _container = app.make_table(
            body, ("state", "name", "version", "publisher", "rules", "installed"),
            (70, 240, 80, 150, 70, 150),
            headings=("状态", "名称", "版本", "发布者", "规则数", "安装时间"),
            height=8)
        self.tree.bind("<Double-1>", lambda _e: self.show_detail())

        self._empty_label = tk.Label(
            body, text="还没有安装规则包。点「导入规则包」选择 .json 文件。",
            bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=_FONT)
        self._empty_label.pack(anchor=tk.W, pady=6)
        self._empty_label.pack_forget()

        out_card = _grow(app.card(parent, pady=(0, 8), fill=tk.BOTH))
        head = tk.Frame(out_card, bg=T.CARD_BG)
        head.pack(fill=tk.X, padx=16, pady=(10, 0))
        tk.Label(head, text="详情 / 预演结果", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 9, "bold")).pack(side=tk.LEFT)
        self._detail = tk.Text(out_card, height=10, wrap=tk.WORD,
                               font=_FONT, bd=0, bg=T.CARD_BG, fg=T.TEXT)
        self._detail.pack(fill=tk.BOTH, expand=True, padx=14, pady=(4, 12))
        self._write("等待操作。导入规则包后会在这里显示签名校验、静态分析与 "
                    "dry-run 结果。")

        self.bind_page_destroy()
        self.refresh()
        return self

    # ==================== 数据 ====================

    def refresh(self):
        if self._busy:
            return
        self._busy = True
        self._set_status("正在读取已安装规则包...")
        self.app.run_async(self._load_packs, on_done=self.guard(self._render))

    def _load_packs(self, _progress=None):
        return self.market.list_packs()

    def _render(self, packs):
        self._busy = False
        if not isinstance(packs, (list, tuple)):
            self._write("读取规则包失败：%s" % packs)
            self._set_status("读取规则包失败")
            return
        self.packs = list(packs)
        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
        except Exception:
            return
        for pack in self.packs:
            self.tree.insert("", tk.END, iid=pack["id"], values=(
                "已启用" if pack["enabled"] else "已禁用",
                pack["name"], pack["version"], pack["publisher"],
                pack["rules"], _time_text(pack["installed_at"])))
        if self.packs:
            try:
                self._empty_label.pack_forget()
            except Exception:
                pass
            self._set_status("已安装 %d 个规则包" % len(self.packs))
        else:
            try:
                self._empty_label.pack(anchor=tk.W, pady=6)
            except Exception:
                pass
            self._write("还没有安装规则包。\n\n"
                        "点「导入规则包」选择带签名的 .json 文件；安装前会校验签名、"
                        "做静态分析与只读 dry-run，失败不会落盘。")
            self._set_status("还没有安装规则包")

    def _selected(self):
        try:
            selection = self.tree.selection()
        except Exception:
            return None
        if not selection:
            self._warn("未选择", "请先在列表中选择一个规则包。")
            return None
        pack_id = selection[0]
        return next((p for p in self.packs if p["id"] == pack_id), None)

    # ==================== 动作 ====================

    def import_pack(self):
        path = filedialog.askopenfilename(
            title="选择规则包",
            filetypes=[("规则包 JSON", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        if not self._confirm("导入规则包",
                             "将校验签名并做只读 dry-run，不会删除任何文件。\n\n"
                             + os.path.basename(path) + "\n\n继续？"):
            return
        self._write("正在校验：" + path)
        self._busy = True
        self.app.run_async(lambda progress: self._install(path),
                           on_done=self.guard(self._installed))

    def _install(self, path):
        return self.market.install_pack(path)

    def _installed(self, result):
        self._busy = False
        result = result or {}
        if not isinstance(result, dict):
            self._error("导入失败", "返回结果异常")
            return
        if not result.get("ok"):
            errors = result.get("errors") or ["未知错误"]
            self._write("导入失败：\n- " + "\n- ".join(errors))
            self._error("导入失败", "\n".join(errors[:6]))
            return
        preview = result.get("dry_run") or {}
        lines = ["导入成功：%s v%s" % (result.get("pack_id"), result.get("version")),
                 "规则数：%s" % result.get("rules"),
                 "落盘：%s" % result.get("path"),
                 "替换旧版：%s" % ("是" if result.get("replaced") else "否"),
                 "",
                 preview.get("text") or "dry-run 无输出"]
        for item in preview.get("items") or []:
            lines.append("  · %s：%d 项 / %s（越界 %d）"
                         % (item.get("source"), item.get("hits"),
                            _size_text(item.get("bytes")), item.get("unsafe")))
        self._write("\n".join(lines))
        self._info("导入成功", "已安装 %s v%s，共 %d 条规则。"
                   % (result.get("pack_id"), result.get("version"),
                      result.get("rules") or 0))
        self.refresh()

    def show_detail(self):
        pack = self._selected()
        if pack is None:
            return
        data = self.market.get_pack(pack["id"], pack["version"]) or {}
        rules = data.get("rules") or []
        lines = ["%s（%s）" % (pack["name"], pack["id"]),
                 "版本：%s　发布者：%s　状态：%s"
                 % (pack["version"], pack["publisher"],
                    "已启用" if pack["enabled"] else "已禁用"),
                 "历史版本：%s" % "、".join(pack["versions"]),
                 "规则数：%d" % len(rules), ""]
        for rule in rules[:20]:
            lines.append("· %s [%s] %s"
                         % (rule.get("name") or rule.get("id"),
                            rule.get("category", "-"),
                            "；".join(rule.get("include") or [])[:120]))
        if len(rules) > 20:
            lines.append("… 其余 %d 条略" % (len(rules) - 20))
        self._write("\n".join(lines))

    def dry_run(self):
        pack = self._selected()
        if pack is None:
            return
        self._write("正在 dry-run：%s v%s ..." % (pack["name"], pack["version"]))
        self._busy = True

        def work(_progress):
            data = self.market.get_pack(pack["id"], pack["version"]) or {}
            return self.market.dry_run(data)

        self.app.run_async(work, on_done=self.guard(self._dry_done))

    def _dry_done(self, result):
        self._busy = False
        result = result or {}
        if not result.get("ok"):
            self._write("dry-run 失败：\n- " + "\n- ".join(
                result.get("errors") or ["未知错误"]))
            return
        lines = [result.get("text") or "",
                 "命中规则：%d　命中项：%d　越界拦截：%d　耗时：%.2fs"
                 % (result.get("matched_rules", 0), result.get("hits", 0),
                    result.get("unsafe", 0), float(result.get("seconds") or 0)),
                 ""]
        for item in result.get("items") or []:
            lines.append("· %s：%d 项 / %s（越界 %d，风险 %s）"
                         % (item.get("source"), item.get("hits"),
                            _size_text(item.get("bytes")), item.get("unsafe"),
                            item.get("risk")))
        if not result.get("items"):
            lines.append("（没有命中任何路径，可能相关目录不存在）")
        self._write("\n".join(lines))
        self._set_status("dry-run 完成，未删除任何文件")

    def enable_selected(self):
        self._toggle(True)

    def disable_selected(self):
        self._toggle(False)

    def _toggle(self, enabled):
        pack = self._selected()
        if pack is None:
            return
        result = self.market.enable(pack["id"], enabled)
        if not result.get("ok"):
            self._error("操作失败", "\n".join(result.get("errors") or []))
            return
        self._set_status("%s 已%s" % (pack["name"], "启用" if enabled else "禁用"))
        self.refresh()

    def rollback_selected(self):
        pack = self._selected()
        if pack is None:
            return
        if len(pack["versions"]) < 2:
            self._info("无法回滚", "该规则包只有 %s 一个版本。" % pack["version"])
            return
        if not self._confirm("回滚规则包",
                             "将 %s 从 %s 回滚到上一版本。\n继续？"
                             % (pack["name"], pack["version"])):
            return
        result = self.market.rollback(pack["id"])
        if not result.get("ok"):
            self._error("回滚失败", "\n".join(result.get("errors") or []))
            return
        self._write("已回滚：%s %s -> %s"
                    % (pack["name"], result.get("previous"), result.get("version")))
        self.refresh()

    def remove_selected(self):
        pack = self._selected()
        if pack is None:
            return
        if not self._confirm("删除规则包",
                             "将删除 %s 的全部版本（%s）及其启用状态。\n"
                             "此操作不可撤销，继续？"
                             % (pack["name"], "、".join(pack["versions"]))):
            return
        result = self.market.remove(pack["id"])
        if not result.get("ok"):
            self._error("删除失败", "\n".join(result.get("errors") or []))
            return
        self._write("已删除规则包：%s" % pack["name"])
        self.refresh()

    # ==================== 输出 ====================

    def _write(self, text):
        if self._detail is None:
            return
        try:
            self._detail.config(state=tk.NORMAL)
            self._detail.delete("1.0", tk.END)
            self._detail.insert("1.0", text)
            self._detail.config(state=tk.DISABLED)
        except Exception:
            pass


__all__ = ["build", "RulesPage"]
