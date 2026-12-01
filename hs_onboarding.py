# -*- coding: utf-8 -*-
"""首次运行引导（3 步：安全承诺 / 隐私选择 / 完成）。

行为
----
* ``needed()`` 读 ``hs_config`` 的 ``onboarding_done``；配置不可读时返回 False，
  避免每次启动都弹窗。
* ``run(root, on_done)`` 用 Toplevel 展示向导，结束时把选择写入本机配置：
  遥测默认关闭、撤销天数、主题、语言，并置 ``onboarding_done = True``。
* 无显示（root 为 None / 没有 Tk）或创建窗口失败时静默 no-op，返回 False。
* 用户可「跳过」：跳过同样记录默认隐私安全选项并标记完成。

主控接入（main.py）::

    import hs_onboarding
    if hs_onboarding.needed():
        hs_onboarding.run(self.root, lambda done: self.set_status("..."))
"""

import threading

import hs_i18n

STEPS = 3

DEFAULT_CHOICES = {
    "telemetry": False,
    "undo_days": 7,
    "theme": "system",
    "language": "zh",
}

_LOCK = threading.RLock()
_config_obj = None
_config_path = None


# ----------------------------------------------------------------------
# 配置访问
# ----------------------------------------------------------------------

def _config(config=None):
    global _config_obj, _config_path
    if config is not None:
        return config
    try:
        import hs_config
        path = hs_config.default_path()
    except Exception:
        return None
    with _LOCK:
        if _config_obj is None or _config_path != path:
            try:
                _config_obj = hs_config.Config(path=path, debounce=0)
                _config_path = path
            except Exception:
                _config_obj = None
                _config_path = None
    return _config_obj


def _forget_config():
    """丢弃缓存配置对象（测试隔离用）。"""
    global _config_obj, _config_path
    with _LOCK:
        _config_obj = None
        _config_path = None


def needed(config=None):
    """是否需要展示引导；读不到配置时返回 False。"""
    cfg = _config(config)
    if cfg is None:
        return False
    try:
        return not bool(cfg.get("onboarding_done", False))
    except Exception:
        return False


def mark_done(config=None):
    """直接标记引导已完成（供"跳过/命令行"使用）。"""
    cfg = _config(config)
    if cfg is None:
        return False
    try:
        cfg.set("onboarding_done", True)
        return True
    except Exception:
        return False


def default_choices():
    """返回独立的默认选择字典。"""
    return dict(DEFAULT_CHOICES)


def apply_choices(choices, config=None):
    """把向导选择写进配置；返回实际写入的字段列表（失败返回 []）。"""
    cfg = _config(config)
    if cfg is None:
        return []
    data = default_choices()
    if isinstance(choices, dict):
        data.update({k: v for k, v in choices.items() if k in data})

    written = []
    try:
        cfg.set("telemetry", bool(data.get("telemetry", False)))
        written.append("telemetry")
    except Exception:
        pass
    try:
        days = int(data.get("undo_days", 7))
    except (TypeError, ValueError):
        days = 7
    days = max(1, min(365, days))
    try:
        cfg.set("undo_days", days)
        written.append("undo_days")
    except Exception:
        pass
    theme = str(data.get("theme", "system") or "system").lower()
    if theme == "system":
        try:
            import hs_theme
            theme = hs_theme.resolve("system")
        except Exception:
            theme = "light"
    if theme not in ("light", "dark"):
        theme = "light"
    try:
        cfg.set("theme", theme)
        written.append("theme")
    except Exception:
        pass
    lang = hs_i18n.normalize_language(data.get("language", "zh")) or "zh"
    try:
        cfg.set("language", lang)
        written.append("language")
    except Exception:
        pass
    try:
        cfg.set("onboarding_done", True)
        written.append("onboarding_done")
    except Exception:
        pass
    return written


# ----------------------------------------------------------------------
# 向导 UI
# ----------------------------------------------------------------------

def _ui_ok(root):
    if root is None:
        return False
    try:
        return bool(root.winfo_exists())
    except Exception:
        return False


def _safe_done(on_done, shown):
    if on_done is None:
        return
    try:
        on_done(bool(shown))
    except Exception:
        pass


def run(root, on_done=None, config=None):
    """展示 3 步向导；返回是否真的展示过。"""
    if not needed(config):
        _safe_done(on_done, False)
        return False
    if not _ui_ok(root):
        return False
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        return False

    try:
        win = tk.Toplevel(root)
    except Exception:
        return False

    state = {
        "index": 0,
        "telemetry": tk.BooleanVar(master=win, value=False),
        "undo_days": tk.IntVar(master=win, value=7),
        "theme": tk.StringVar(master=win, value="system"),
        "language": tk.StringVar(master=win, value=hs_i18n.get_language()),
        "closed": False,
    }

    thm = None
    try:
        import hs_theme
        thm = hs_theme.palette()
    except Exception:
        thm = None
    bg = thm["CARD_BG"] if thm else "#ffffff"
    fg = thm["TEXT"] if thm else "#262626"
    muted = thm["TEXT_LIGHT"] if thm else "#8c8c8c"

    def finish(show):
        if state["closed"]:
            return
        state["closed"] = True
        choices = {
            "telemetry": bool(state["telemetry"].get()),
            "undo_days": int(state["undo_days"].get() or 7),
            "theme": state["theme"].get(),
            "language": state["language"].get(),
        }
        apply_choices(choices, config)
        try:
            win.grab_release()
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            pass
        _safe_done(on_done, show)

    try:
        win.title(hs_i18n.t("onboarding.title"))
        win.configure(bg=bg)
        win.resizable(False, False)
        win.transient(root)
        try:
            win.grab_set()
        except Exception:
            pass
        win.protocol("WM_DELETE_WINDOW", lambda: finish(False))

        width, height = 520, 380
        try:
            root.update_idletasks()
            x = root.winfo_rootx() + max(0, (root.winfo_width() - width) // 2)
            y = root.winfo_rooty() + max(0, (root.winfo_height() - height) // 2)
            win.geometry("%dx%d+%d+%d" % (width, height, x, y))
        except Exception:
            win.geometry("%dx%d" % (width, height))

        title_label = tk.Label(win, text="", bg=bg, fg=fg,
                               font=("Microsoft YaHei", 14, "bold"), anchor="w")
        title_label.pack(fill="x", padx=24, pady=(20, 6))

        step_label = tk.Label(win, text="", bg=bg, fg=muted,
                              font=("Microsoft YaHei", 9), anchor="w")
        step_label.pack(fill="x", padx=24)

        body = tk.Frame(win, bg=bg)
        body.pack(fill="both", expand=True, padx=24, pady=12)

        # ---- 第 2 步的选项控件（只在第 2 步显示） ----
        options = tk.Frame(body, bg=bg)

        tk.Label(options, text=hs_i18n.t("settings.telemetry"), bg=bg, fg=fg,
                 font=("Microsoft YaHei", 9), anchor="w").pack(fill="x", pady=(6, 0))
        tk.Checkbutton(options, text=hs_i18n.t("settings.telemetry.note"),
                       variable=state["telemetry"], bg=bg, fg=muted,
                       activebackground=bg, selectcolor=bg, anchor="w",
                       justify="left", wraplength=440,
                       font=("Microsoft YaHei", 8)).pack(fill="x")

        row_days = tk.Frame(options, bg=bg)
        row_days.pack(fill="x", pady=(10, 0))
        tk.Label(row_days, text=hs_i18n.t("settings.undo_days"), bg=bg, fg=fg,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        tk.Spinbox(row_days, from_=1, to=365, width=6,
                   textvariable=state["undo_days"],
                   font=("Microsoft YaHei", 9)).pack(side="right")

        row_theme = tk.Frame(options, bg=bg)
        row_theme.pack(fill="x", pady=(10, 0))
        tk.Label(row_theme, text=hs_i18n.t("settings.theme"), bg=bg, fg=fg,
                 font=("Microsoft YaHei", 9)).pack(anchor="w")
        for value in ("system", "light", "dark"):
            tk.Radiobutton(row_theme, text=hs_i18n.t("theme." + value), value=value,
                           variable=state["theme"], bg=bg, fg=fg,
                           activebackground=bg, selectcolor=bg,
                           font=("Microsoft YaHei", 9)).pack(side="left", padx=(0, 12))

        row_lang = tk.Frame(options, bg=bg)
        row_lang.pack(fill="x", pady=(10, 0))
        tk.Label(row_lang, text=hs_i18n.t("settings.language"), bg=bg, fg=fg,
                 font=("Microsoft YaHei", 9)).pack(anchor="w")
        for value in ("zh", "en"):
            tk.Radiobutton(row_lang, text=hs_i18n.t("lang." + value), value=value,
                           variable=state["language"], bg=bg, fg=fg,
                           activebackground=bg, selectcolor=bg,
                           font=("Microsoft YaHei", 9)).pack(side="left", padx=(0, 12))

        # ---- 三页文本 ----
        text_holder = tk.Frame(body, bg=bg)
        text_holder.pack(fill="both", expand=True)
        page_text = tk.Label(text_holder, text="", bg=bg, fg=muted, anchor="nw",
                             justify="left", wraplength=452,
                             font=("Microsoft YaHei", 10))
        page_text.pack(fill="both", expand=True)

        texts = (
            ("onboarding.safety.title", "onboarding.safety.body"),
            ("onboarding.privacy.title", "onboarding.privacy.body"),
            ("onboarding.done.title", "onboarding.done.body"),
        )

        def render():
            index = state["index"]
            title_key, body_key = texts[index]
            title_label.config(text=hs_i18n.t(title_key))
            step_label.config(text=hs_i18n.t("onboarding.step", current=index + 1,
                                             total=STEPS))
            page_text.config(text=hs_i18n.t(body_key))
            if index == 1:
                text_holder.pack_forget()
                options.pack(fill="both", expand=True)
            else:
                options.pack_forget()
                text_holder.pack(fill="both", expand=True)
            prev_btn.config(state="normal" if index > 0 else "disabled")
            next_btn.config(text=hs_i18n.t("onboarding.finish") if index == STEPS - 1
                            else hs_i18n.t("onboarding.next"))

        def go_next():
            if state["index"] >= STEPS - 1:
                finish(True)
                return
            state["index"] += 1
            render()

        def go_prev():
            if state["index"] > 0:
                state["index"] -= 1
                render()

        bar = tk.Frame(win, bg=bg)
        bar.pack(fill="x", padx=24, pady=(0, 18))
        skip_btn = ttk.Button(bar, text=hs_i18n.t("onboarding.skip"),
                              command=lambda: finish(False))
        skip_btn.pack(side="left")
        next_btn = ttk.Button(bar, text=hs_i18n.t("onboarding.next"), command=go_next)
        next_btn.pack(side="right")
        prev_btn = ttk.Button(bar, text=hs_i18n.t("onboarding.prev"), command=go_prev)
        prev_btn.pack(side="right", padx=(0, 8))

        render()
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass
        return True
    except Exception:
        # 任何构建异常都按"跳过"收尾，绝不阻塞主窗口
        try:
            apply_choices(default_choices(), config)
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            pass
        state["closed"] = True
        _safe_done(on_done, False)
        return False


class Onboarding(object):
    """面向主控的类形式封装（与模块函数等价）。"""

    STEPS = STEPS

    @staticmethod
    def needed(config=None):
        return needed(config)

    @staticmethod
    def run(root, on_done=None, config=None):
        return run(root, on_done, config)

    @staticmethod
    def apply_choices(choices, config=None):
        return apply_choices(choices, config)

    @staticmethod
    def mark_done(config=None):
        return mark_done(config)
