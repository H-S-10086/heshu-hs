# -*- coding: utf-8 -*-
"""主题管理：light / dark / system 三态。

约束
----
* import 期不修改任何全局状态（不碰 ``app_constants.Theme``，不建 ttk.Style）。
* ``set_theme`` 才惰性 import ``app_constants`` 并改写 ``Theme`` 的类属性；
  主控随后重建窗口即可让所有页面生效。
* ``system`` 通过注册表读取 Windows 个性化设置；非 Windows 恒为浅色。
* 所有函数失败都降级返回，不让 UI 崩溃。
"""

import threading

MODES = ("light", "dark", "system")

_LOCK = threading.RLock()
_mode = "light"

LIGHT = {
    "BG": "#f0f4f8",
    "CARD_BG": "#ffffff",
    "CARD_ALT": "#f7f9fc",
    "PRIMARY": "#1890ff",
    "PRIMARY_DARK": "#096dd9",
    "ACCENT": "#52c41a",
    "WARNING": "#faad14",
    "DANGER": "#ff4d4f",
    "PURPLE": "#722ed1",
    "TEXT": "#262626",
    "TEXT_LIGHT": "#8c8c8c",
    "SIDEBAR": "#001529",
    "SIDEBAR_ITEM": "#d9d9d9",
    "SIDEBAR_HOVER": "#12263f",
    "SIDEBAR_ACTIVE": "#1890ff",
    "BORDER": "#e8e8e8",
    "GHOST_BG": "#e6f7ff",
    "TABLE_BG": "#ffffff",
    "TABLE_STRIPE": "#fafafa",
    "INPUT_BG": "#ffffff",
    "STATUS_BG": "#e6e6e6",
}

DARK = {
    "BG": "#12151a",
    "CARD_BG": "#1b2029",
    "CARD_ALT": "#232a35",
    "PRIMARY": "#2f7ee0",
    "PRIMARY_DARK": "#1c5fb0",
    "ACCENT": "#49aa19",
    "WARNING": "#d89614",
    "DANGER": "#dc4446",
    "PURPLE": "#8b5cf6",
    "TEXT": "#e6e8eb",
    "TEXT_LIGHT": "#8b96a5",
    "SIDEBAR": "#0b0e13",
    "SIDEBAR_ITEM": "#9aa4b2",
    "SIDEBAR_HOVER": "#1a222d",
    "SIDEBAR_ACTIVE": "#2f7ee0",
    "BORDER": "#2a313c",
    "GHOST_BG": "#16283c",
    "TABLE_BG": "#1b2029",
    "TABLE_STRIPE": "#20262f",
    "INPUT_BG": "#151a21",
    "STATUS_BG": "#191d24",
}

_THEME_ATTRS = tuple(LIGHT)


# ----------------------------------------------------------------------
# 系统主题探测
# ----------------------------------------------------------------------

def detect_system():
    """返回系统当前外观：``dark`` 或 ``light``。失败/非 Windows 返回 light。"""
    try:
        import winreg
    except Exception:
        return "light"
    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if int(value) else "dark"
    except Exception:
        return "light"


def resolve(mode=None):
    """把三态解析为实际的 ``light`` / ``dark``。"""
    name = (mode or current_mode() or "light").strip().lower()
    if name == "system":
        return detect_system()
    return "dark" if name == "dark" else "light"


# ----------------------------------------------------------------------
# 调色板
# ----------------------------------------------------------------------

def palette(mode=None):
    """返回完整颜色字典（含 ``MODE`` 表示实际生效模式）。"""
    actual = resolve(mode)
    colors = dict(DARK if actual == "dark" else LIGHT)
    colors["MODE"] = actual
    return colors


def color(name, mode=None, default=None):
    """取单个颜色；未知名称返回 default。"""
    return palette(mode).get(name, default)


def current_mode():
    """返回配置的模式（可能是 ``system``）。"""
    with _LOCK:
        return _mode


mode = current_mode


def is_dark():
    """当前实际外观是否为深色。"""
    return resolve() == "dark"


# ----------------------------------------------------------------------
# 应用主题
# ----------------------------------------------------------------------

def set_theme(name):
    """切换主题并改写 ``app_constants.Theme`` 类属性；返回实际模式。

    未知值抛 ``ValueError``；``app_constants`` 不可用时仅记录内存状态。
    """
    global _mode
    if not isinstance(name, str):
        raise ValueError("非法主题: %r" % (name,))
    norm = name.strip().lower()
    if norm not in MODES:
        raise ValueError("非法主题: %r" % (name,))
    actual = resolve(norm)
    colors = palette(actual)
    with _LOCK:
        _mode = norm
    try:
        import app_constants
        theme_cls = getattr(app_constants, "Theme", None)
        if theme_cls is not None:
            for attr in _THEME_ATTRS:
                try:
                    setattr(theme_cls, attr, colors[attr])
                except Exception:
                    pass
    except Exception:
        pass
    return actual


def restore_light():
    """恢复浅色调色板（测试与"恢复默认"入口使用）。"""
    return set_theme("light")


def snapshot(mode=None):
    """返回当前模式下的 Theme 属性快照（不修改全局）。"""
    colors = palette(mode)
    return {attr: colors[attr] for attr in _THEME_ATTRS}


# ----------------------------------------------------------------------
# ttk 样式
# ----------------------------------------------------------------------

def apply_ttk(root=None):
    """按当前调色板配置 ttk 样式；无显示环境返回 False。"""
    try:
        from tkinter import ttk
    except Exception:
        return False
    colors = palette()
    try:
        style = ttk.Style(root) if root is not None else ttk.Style()
    except Exception:
        return False
    try:
        try:
            style.theme_use("clam")
        except Exception:
            pass
        font = ("Microsoft YaHei", 9)
        style.configure(".", background=colors["BG"], foreground=colors["TEXT"],
                        fieldbackground=colors["INPUT_BG"], font=font)
        style.configure("TFrame", background=colors["BG"])
        style.configure("Card.TFrame", background=colors["CARD_BG"])
        style.configure("TLabel", background=colors["BG"], foreground=colors["TEXT"])
        style.configure("Card.TLabel", background=colors["CARD_BG"],
                        foreground=colors["TEXT"])
        style.configure("Muted.TLabel", background=colors["CARD_BG"],
                        foreground=colors["TEXT_LIGHT"])
        style.configure("TButton", font=font, padding=(10, 4))
        style.configure("TNotebook", background=colors["BG"],
                        bordercolor=colors["BORDER"])
        style.configure("TNotebook.Tab", font=font, padding=(14, 6),
                        background=colors["CARD_ALT"], foreground=colors["TEXT"])
        style.map("TNotebook.Tab",
                  background=[("selected", colors["CARD_BG"])],
                  foreground=[("selected", colors["PRIMARY"])])
        style.configure("Treeview", font=font, rowheight=26,
                        background=colors["TABLE_BG"], fieldbackground=colors["TABLE_BG"],
                        foreground=colors["TEXT"], bordercolor=colors["BORDER"])
        style.configure("Treeview.Heading", font=("Microsoft YaHei", 9, "bold"),
                        background=colors["CARD_ALT"], foreground=colors["TEXT"])
        style.map("Treeview",
                  background=[("selected", colors["PRIMARY"])],
                  foreground=[("selected", "#ffffff")])
        style.configure("TProgressbar", thickness=12,
                        background=colors["PRIMARY"], troughcolor=colors["CARD_ALT"])
        style.configure("TScrollbar", background=colors["CARD_ALT"],
                        troughcolor=colors["BG"], bordercolor=colors["BORDER"])
        style.configure("TSpinbox", fieldbackground=colors["INPUT_BG"],
                        foreground=colors["TEXT"], background=colors["CARD_ALT"])
        style.configure("TCheckbutton", background=colors["CARD_BG"],
                        foreground=colors["TEXT"])
        style.configure("TRadiobutton", background=colors["CARD_BG"],
                        foreground=colors["TEXT"])
        style.configure("TEntry", fieldbackground=colors["INPUT_BG"],
                        foreground=colors["TEXT"])
        return True
    except Exception:
        return False


def apply_tk(widget, role="BG"):
    """给普通 tk 控件设置背景色（小工具，失败静默）。"""
    try:
        widget.configure(bg=palette()[role])
        return True
    except Exception:
        return False
