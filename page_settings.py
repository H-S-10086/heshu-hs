# -*- coding: utf-8 -*-
"""设置中心（page_settings）：外观、隐私、清理、实验项。

设计约定
--------
* 所有能映射到 ``hs_config.Config`` 的控件都直接写配置（主题、语言、遥测、
  剪贴板条数、撤销天数、LLM 地址、托盘、热键）。
* ``hs_config`` 当前 schema 还没有的三个字段（通知保留天数、隔离区配额、
  ``theme=system`` 偏好）落在同目录的 ``settings_extra.json``，只做补充，
  不绕过配置校验；等主控把字段并入 Config 后可直接迁走。
* 主题/语言模块（hs_theme / hs_i18n）一律惰性导入：
  缺失或异常时提示"重启后生效"，绝不阻塞设置页打开。

主控接入（main.py / app_constants.py）
-------------------------------------
    NAV_GROUPS 增加 ("⚙️  设置", "page:page_settings")
    可选：app.config = hs_config.Config()；缺省时页面自建（debounce=0）。
"""

import os
import tkinter as tk
from tkinter import filedialog, ttk

import hs_atomic
import hs_config
from page_base import PageBase

_EXTRA_FILE = "settings_extra.json"
_EXTRA_DEFAULTS = {
    "notify_days": 7,          # 通知保留天数（1..90）
    "quarantine_quota_gb": 20,  # 隔离区配额（GB，1..200）
    "theme_pref": "",          # theme=system 时的偏好备份
}

_THEME_CHOICES = (("light", "浅色"), ("dark", "深色"), ("system", "跟随系统"))
_LANG_CHOICES = (("zh", "简体中文"), ("en", "English"))


def extra_path():
    return os.path.join(hs_config.state_dir(), _EXTRA_FILE)


def load_extra():
    """读取扩展设置；损坏/缺失时回落默认值，未知键丢弃。"""
    raw = hs_atomic.read_json(extra_path(), None)
    out = dict(_EXTRA_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for key, default in _EXTRA_DEFAULTS.items():
        value = raw.get(key, default)
        if isinstance(default, int):
            try:
                out[key] = int(value)
            except (TypeError, ValueError):
                out[key] = default
        else:
            out[key] = str(value or "")
    return out


def save_extra(data):
    payload = dict(_EXTRA_DEFAULTS)
    for key in _EXTRA_DEFAULTS:
        if key in (data or {}):
            payload[key] = data[key]
    try:
        hs_atomic.write_json(extra_path(), payload)
        return True
    except OSError:
        return False


class SettingsPage(PageBase):
    """设置页控制器；每个分区一个 Notebook 标签。"""

    def __init__(self, app, parent, config=None):
        PageBase.__init__(self, app, parent)
        cfg = config if config is not None else getattr(app, "config", None)
        if cfg is None:
            cfg = hs_config.Config(debounce=0)
        self.config = cfg
        self.extra = load_extra()
        self._vars = {}

    # ==================== 界面 ====================

    def build(self):
        app, parent, th = self.app, self.parent, self.TH

        app.section_title(
            parent, "设置",
            "外观、隐私、清理保留与实验项。所有开关即时保存到本机配置，"
            "不会上传任何数据；遥测默认关闭。")

        bottom = app.card(parent, pady=(0, 10), fill=tk.X)
        bottom.pack_forget()
        bottom.pack(side=tk.BOTTOM, fill=tk.X, padx=20, pady=(6, 10))
        row = tk.Frame(bottom, bg=th.CARD_BG)
        row.pack(fill=tk.X, padx=16, pady=10)
        app.button(row, "📤 导出日志", self.export_log,
                   kind="ghost").pack(side=tk.LEFT)
        self.status = tk.Label(row, text="", bg=th.CARD_BG, fg=th.TEXT_LIGHT,
                               font=("Microsoft YaHei", 9), anchor=tk.W)
        self.status.pack(side=tk.LEFT, padx=12)
        app.button(row, "确定并应用", self.apply_settings).pack(side=tk.RIGHT)

        self.notebook = ttk.Notebook(parent)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 8))
        self._tab_appearance()
        self._tab_privacy()
        self._tab_cleanup()
        self._tab_experimental()

        self.bind_page_destroy([self.notebook, bottom])
        return self

    # ---- 通用行 ----

    def _tab(self, title):
        th = self.TH
        frame = tk.Frame(self.notebook, bg=th.CARD_BG)
        self.notebook.add(frame, text=title)
        inner = tk.Frame(frame, bg=th.CARD_BG)
        inner.pack(fill=tk.BOTH, expand=True, padx=18, pady=14)
        return inner

    def _row(self, parent, text, note=""):
        th = self.TH
        row = tk.Frame(parent, bg=th.CARD_BG)
        row.pack(fill=tk.X, pady=(0, 10))
        box = tk.Frame(row, bg=th.CARD_BG)
        box.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Label(box, text=text, bg=th.CARD_BG, fg=th.TEXT,
                 font=("Microsoft YaHei", 9), anchor="w").pack(fill=tk.X)
        if note:
            tk.Label(box, text=note, bg=th.CARD_BG, fg=th.TEXT_LIGHT,
                     font=("Microsoft YaHei", 8), anchor="w",
                     justify=tk.LEFT, wraplength=560).pack(fill=tk.X)
        return row

    def _radio_group(self, parent, variable, choices, command):
        th = self.TH
        box = tk.Frame(parent, bg=th.CARD_BG)
        box.pack(side=tk.RIGHT)
        for value, label in choices:
            tk.Radiobutton(box, text=label, value=value, variable=variable,
                           command=command, bg=th.CARD_BG, fg=th.TEXT,
                           activebackground=th.CARD_BG, selectcolor=th.CARD_BG,
                           font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))

    def _spin(self, parent, variable, low, high, command, step=1, width=8):
        th = self.TH
        box = tk.Spinbox(parent, from_=low, to=high, increment=step, width=width,
                         textvariable=variable, command=command,
                         font=("Microsoft YaHei", 9))
        box.bind("<FocusOut>", lambda _e: command())
        box.bind("<Return>", lambda _e: command())
        box.bind("<KP_Enter>", lambda _e: command())
        box.pack(side=tk.RIGHT)
        return box

    # ---- 外观与语言 ----

    def _tab_appearance(self):
        th = self.TH
        tab = self._tab("外观与语言")
        theme = self._current_theme()
        self._vars["theme"] = tk.StringVar(value=theme)
        row = self._row(tab, "主题",
                        "深色主题需要主控重建窗口；「跟随系统」依赖主题模块，"
                        "旧版本配置只接受 light/dark。")
        self._radio_group(row, self._vars["theme"], _THEME_CHOICES, self._on_theme)

        self._vars["language"] = tk.StringVar(
            value=self.config.get("language", "zh"))
        row = self._row(tab, "界面语言", "切换后部分旧页面仍为中文，重启后完全生效。")
        self._radio_group(row, self._vars["language"], _LANG_CHOICES, self._on_language)

        self._vars["ui_font_percent"] = tk.StringVar(
            value=str(self.config.get("ui_font_percent", 100)))
        row = self._row(tab, "字体大小",
                        "百分比 80-160，默认 100；输入或点箭头后点右下角「确定并应用」。")
        self._spin(row, self._vars["ui_font_percent"], 80, 160,
                   self._on_font_percent, step=10, width=6)

        tk.Label(tab, text="当前版本：%s" % _pc_version(), bg=th.CARD_BG,
                 fg=th.TEXT_LIGHT, font=("Microsoft YaHei", 8),
                 anchor="w").pack(fill=tk.X, pady=(6, 0))

    def _current_theme(self):
        value = self.config.get("theme", "light")
        pref = self.extra.get("theme_pref") or ""
        if pref in ("light", "dark", "system"):
            return pref
        return value if value in ("light", "dark") else "light"

    def _on_theme(self):
        value = self._vars["theme"].get()
        # system 不在 hs_config 的枚举内，保存失败时只记偏好，不阻断选择
        self._set_config("theme", value, quiet=True)
        self.extra["theme_pref"] = value
        save_extra(self.extra)
        try:
            import hs_theme
            hs_theme.set_theme(value)
        except Exception:
            self._info("主题", "主题模块暂不可用或需要重建窗口，重启后生效。")
        self._set_status("主题已设为：%s" % dict(_THEME_CHOICES).get(value, value))

    def _on_language(self):
        code = self._vars["language"].get()
        self._set_config("language", code)
        try:
            import hs_i18n
            hs_i18n.set_language(code)
        except Exception:
            self._info("语言", "语言模块暂不可用，重启后生效。")
        self._set_status("语言已设为：%s" % dict(_LANG_CHOICES).get(code, code))

    def _on_font_percent(self):
        number = _clamp(self._vars["ui_font_percent"].get(), 80, 160, 100)
        self._vars["ui_font_percent"].set(str(number))
        if self._set_config("ui_font_percent", number):
            try:
                import hs_fonts
                hs_fonts.apply(self.app.root, number)
                self.app.apply_font_scale()
            except Exception:
                pass
            self._set_status("字体大小：%d%%" % number)

    def apply_settings(self):
        """右下角「确定并应用」：保存当前控件并即时应用字体缩放。"""
        try:
            self._on_theme()
        except Exception:
            pass
        try:
            self._on_language()
        except Exception:
            pass
        try:
            self._on_font_percent()
        except Exception:
            pass
        try:
            self._on_clipboard_limit()
            self._on_undo_days()
            self._on_notify_days()
            self._on_quarantine_quota()
        except Exception:
            pass
        self._set_status("设置已应用")

    # ---- 隐私 ----

    def _tab_privacy(self):
        tab = self._tab("隐私")
        self._vars["telemetry"] = tk.BooleanVar(
            value=bool(self.config.get("telemetry", False)))
        row = self._row(tab, "匿名遥测",
                        "默认关闭。开启后只上报功能使用次数与错误类型，"
                        "不上传路径、文件名或任何内容。")
        tk.Checkbutton(row, text="开启", variable=self._vars["telemetry"],
                       command=self._on_telemetry, bg=self.TH.CARD_BG,
                       fg=self.TH.TEXT, activebackground=self.TH.CARD_BG,
                       selectcolor=self.TH.CARD_BG,
                       font=("Microsoft YaHei", 9)).pack(side=tk.RIGHT)

        self._vars["clipboard_limit"] = tk.StringVar(
            value=str(self.config.get("clipboard_limit", 200)))
        row = self._row(tab, "剪贴板历史条数", "范围 10-2000，超出后自动丢弃最旧记录。")
        self._spin(row, self._vars["clipboard_limit"], 10, 2000,
                   self._on_clipboard_limit, step=10)

        self._vars["notify_days"] = tk.StringVar(
            value=str(self.extra.get("notify_days", 7)))
        row = self._row(tab, "通知保留天数", "范围 1-90，到期自动清理通知正文。")
        self._spin(row, self._vars["notify_days"], 1, 90, self._on_notify_days)

        self._permission_note(tab, "麦克风权限",
                              "首次使用需电脑端确认；同一台手机之后重连会自动恢复，"
                              "不再反复弹窗。可在「设备信任」页逐台调整。")
        self._permission_note(tab, "剪贴板权限",
                              "首次配对默认允许，可在「设备信任」页逐台调整。")

    def _permission_note(self, parent, title, text):
        th = self.TH
        frame = tk.Frame(parent, bg=th.CARD_BG)
        frame.pack(fill=tk.X, pady=(0, 6))
        tk.Label(frame, text=title, bg=th.CARD_BG, fg=th.TEXT,
                 font=("Microsoft YaHei", 9, "bold"), anchor="w").pack(fill=tk.X)
        tk.Label(frame, text=text, bg=th.CARD_BG, fg=th.TEXT_LIGHT,
                 font=("Microsoft YaHei", 8), anchor="w", justify=tk.LEFT,
                 wraplength=760).pack(fill=tk.X)

    def _on_telemetry(self):
        value = bool(self._vars["telemetry"].get())
        if self._set_config("telemetry", value):
            self._set_status("遥测已%s" % ("开启" if value else "关闭"))

    def _on_clipboard_limit(self):
        number = _clamp(self._vars["clipboard_limit"].get(), 10, 2000, 200)
        self._vars["clipboard_limit"].set(str(number))
        if self._set_config("clipboard_limit", number):
            self._set_status("剪贴板历史上限：%d 条" % number)

    def _on_notify_days(self):
        number = _clamp(self._vars["notify_days"].get(), 1, 90, 7)
        self._vars["notify_days"].set(str(number))
        self.extra["notify_days"] = number
        if save_extra(self.extra):
            self._set_status("通知保留：%d 天" % number)

    # ---- 清理 ----

    def _tab_cleanup(self):
        tab = self._tab("清理")
        self._vars["undo_days"] = tk.StringVar(
            value=str(self.config.get("undo_days", 7)))
        row = self._row(tab, "撤销保留天数",
                        "范围 1-365。过期批次的隔离副本会被自动删除。")
        self._spin(row, self._vars["undo_days"], 1, 365, self._on_undo_days)

        self._vars["quarantine_quota"] = tk.StringVar(
            value=str(self.extra.get("quarantine_quota_gb", 20)))
        row = self._row(tab, "隔离区配额（GB）",
                        "范围 1-200，超出后按最旧批次清理。")
        self._spin(row, self._vars["quarantine_quota"], 1, 200,
                   self._on_quarantine_quota, step=5)


    def _on_undo_days(self):
        number = _clamp(self._vars["undo_days"].get(), 1, 365, 7)
        self._vars["undo_days"].set(str(number))
        if self._set_config("undo_days", number):
            self._set_status("撤销保留：%d 天" % number)

    def _on_quarantine_quota(self):
        number = _clamp(self._vars["quarantine_quota"].get(), 1, 200, 20)
        self._vars["quarantine_quota"].set(str(number))
        self.extra["quarantine_quota_gb"] = number
        if save_extra(self.extra):
            self._set_status("隔离区配额：%d GB" % number)

    # ---- 实验 ----

    def _tab_experimental(self):
        tab = self._tab("实验")
        self._vars["llm_url"] = tk.StringVar(
            value=self.config.get("llm_url", ""))
        row = self._row(tab, "本地 LLM 地址",
                        "例如 http://127.0.0.1:11434（Ollama）。留空表示只用本地规则，"
                        "不会向任何外部服务发送数据。")
        entry = tk.Entry(row, textvariable=self._vars["llm_url"], width=32,
                         font=("Microsoft YaHei", 9))
        entry.pack(side=tk.RIGHT)
        entry.bind("<Return>", lambda _e: self._on_llm_url())
        entry.bind("<FocusOut>", lambda _e: self._on_llm_url())

        self._vars["tray"] = tk.BooleanVar(
            value=bool(self.config.get("tray_enabled", True)))
        row = self._row(tab, "托盘图标", "托盘不可用时自动降级，不影响启动。")
        tk.Checkbutton(row, text="启用", variable=self._vars["tray"],
                       command=self._on_tray, bg=self.TH.CARD_BG,
                       fg=self.TH.TEXT, activebackground=self.TH.CARD_BG,
                       selectcolor=self.TH.CARD_BG,
                       font=("Microsoft YaHei", 9)).pack(side=tk.RIGHT)

        self._vars["hotkey"] = tk.StringVar(
            value=self.config.get("hotkey", "ctrl+alt+h"))
        row = self._row(tab, "呼出热键", "格式 ctrl+alt+h；冲突时系统会拒绝注册。")
        entry = tk.Entry(row, textvariable=self._vars["hotkey"], width=20,
                         font=("Microsoft YaHei", 9))
        entry.pack(side=tk.RIGHT)
        entry.bind("<Return>", lambda _e: self._on_hotkey())
        entry.bind("<FocusOut>", lambda _e: self._on_hotkey())

        tk.Label(tab, text="实验功能变更后建议重启应用。", bg=self.TH.CARD_BG,
                 fg=self.TH.TEXT_LIGHT, font=("Microsoft YaHei", 8),
                 anchor="w").pack(fill=tk.X, pady=(6, 0))

    def _on_llm_url(self):
        value = self._vars["llm_url"].get().strip()
        if self._set_config("llm_url", value):
            self._set_status("本地 LLM 地址已保存" if value else "已关闭本地 LLM")

    def _on_tray(self):
        value = bool(self._vars["tray"].get())
        if self._set_config("tray_enabled", value):
            self._set_status("托盘图标已%s" % ("启用" if value else "关闭"))

    def _on_hotkey(self):
        value = self._vars["hotkey"].get().strip()
        if self._set_config("hotkey", value):
            self._set_status("热键已保存：%s" % new_hotkey_text(value))

    # ==================== 导出 ====================

    def export_log(self):
        try:
            dest = filedialog.asksaveasfilename(
                parent=getattr(self.app, "root", None),
                title="导出日志", defaultextension=".log",
                initialfile="hs.log", filetypes=[("日志文件", "*.log"),
                                                 ("所有文件", "*.*")])
        except tk.TclError:
            return False
        if not dest:
            return False
        return self._do_export_log(dest)

    def _do_export_log(self, dest):
        try:
            import hs_log
            path = hs_log.export_log(dest)
        except Exception as exc:
            self._warn("导出失败", "日志导出失败：%s" % exc)
            return False
        if path and os.path.exists(path):
            self._info("导出日志", "日志已导出到：\n%s" % path)
            self._set_status("日志已导出")
            return True
        self._warn("导出失败", "日志文件不存在或写入失败。")
        return False

    # ==================== 小工具 ====================

    def _set_config(self, key, value, quiet=False):
        try:
            self.config.set(key, value)
            return True
        except Exception as exc:
            if not quiet:
                self._warn("保存失败", "配置项 %s 无法保存：%s" % (key, exc))
            return False

    def _set_status(self, text):
        try:
            self.status.config(text=text)
        except (AttributeError, tk.TclError):
            pass
        PageBase._set_status(self, text)

    def _run_async(self, work, on_done):
        runner = getattr(self.app, "run_async", None)
        if callable(runner):
            runner(work, on_done=on_done)
            return
        try:
            result = work(lambda *_a: None)
        except Exception as exc:
            if on_done is not None:
                on_done(exc)
            return
        if on_done is not None:
            on_done(result)


def _clamp(value, low, high, fallback):
    try:
        number = int(str(value).strip(), 10)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def _pc_version():
    try:
        from version import PC_VERSION
        return PC_VERSION
    except Exception:
        return "3.0.0"


def new_hotkey_text(value):
    return str(value or "").strip() or "(空)"


def build(app, parent):
    return SettingsPage(app, parent).build()


__all__ = ["SettingsPage", "build", "extra_path", "load_extra", "save_extra"]
