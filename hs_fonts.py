# -*- coding: utf-8 -*-
"""全局字体缩放（设置里的「字体大小」）。

Tk 的界面文字大量使用显式字体元组，直接改 ttk 主题只能影响表格和标签页。
这里在创建控件时统一把 ``font=(family, size, ...)`` 的 size 按百分比缩放，
并记录原始字号；设置页点「确定」时可以重新遍历控件即时应用，无需重启。

覆盖范围：
  · Tk / ttk 控件的 font 选项
  · Canvas.create_text 创建的文字
  · Text.tag_configure 设置的标签字体
  · ttk.Style.configure 的字体与 Treeview 行高
  · Tk 命名字体（菜单、消息框、ttk 默认文字）
"""

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

MIN_PERCENT = 80
MAX_PERCENT = 160
DEFAULT_PERCENT = 100

_percent = DEFAULT_PERCENT
_patched = False
_named_bases = {}
_style_bases = {}
_orig_style_configure = None
_orig_text_tag = None


def clamp_percent(value):
    try:
        percent = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PERCENT
    return max(MIN_PERCENT, min(MAX_PERCENT, percent))


def percent():
    return _percent


def _scale_value(size):
    """缩放 Tk 字号；负数是像素单位，同样按比例缩放。"""
    try:
        size = int(size)
    except (TypeError, ValueError):
        return size
    if size == 0:
        return size
    if size < 0:
        return -max(1, int(round(abs(size) * _percent / 100.0)))
    return max(6, int(round(size * _percent / 100.0)))


def _scaled(spec):
    """缩放字体描述（元组/列表/字符串）。Font 对象与字体名原样返回。"""
    if _percent == DEFAULT_PERCENT:
        return spec
    if hasattr(spec, "actual"):          # tkinter.font.Font 实例
        return spec
    if isinstance(spec, (tuple, list)) and len(spec) >= 2:
        family, size = spec[0], spec[1]
        try:
            int(size)
        except (TypeError, ValueError):
            return spec
        new_size = _scale_value(size)
        return (family, new_size) + tuple(spec[2:])
    if isinstance(spec, str):
        parts = spec.rsplit(" ", 1)
        if len(parts) == 2:
            token = parts[1].lstrip("-")
            if token.isdigit():
                sign = -1 if parts[1].startswith("-") else 1
                return "%s %d" % (parts[0], sign * abs(_scale_value(int(parts[1]))))
    return spec


def _patch_widgets():
    """让所有新建的 Tk/ttk 控件自动按比例缩放 font 选项，并记录原始值。"""
    names = ("Label", "Button", "Checkbutton", "Radiobutton", "Entry",
             "Text", "Listbox", "Message", "LabelFrame", "Spinbox",
             "Scale", "Menubutton", "Menu")
    for name in names:
        cls = getattr(tk, name, None)
        if cls is None or getattr(cls, "_hs_font_patched", False):
            continue
        original = cls.__init__

        def make(old_init):
            def __init__(self, *args, **kwargs):
                if "font" in kwargs:
                    base = kwargs["font"]
                    try:
                        self._hs_font_base = base
                    except Exception:
                        pass
                    kwargs["font"] = _scaled(base)
                if "wraplength" in kwargs:
                    try:
                        wrap = int(kwargs["wraplength"])
                    except (TypeError, ValueError):
                        wrap = 0
                    if wrap > 0:
                        try:
                            self._hs_wrap_base = wrap
                        except Exception:
                            pass
                        kwargs["wraplength"] = max(
                            120, int(round(wrap * _percent / 100.0)))
                old_init(self, *args, **kwargs)
            return __init__

        cls.__init__ = make(original)
        cls._hs_font_patched = True

    ttk_names = ("Label", "Button", "Checkbutton", "Radiobutton", "Entry",
                 "Combobox", "Spinbox")
    for name in ttk_names:
        cls = getattr(ttk, name, None)
        if cls is None or getattr(cls, "_hs_font_patched", False):
            continue
        original = cls.__init__

        def make(old_init):
            def __init__(self, *args, **kwargs):
                if "font" in kwargs:
                    base = kwargs["font"]
                    try:
                        self._hs_font_base = base
                    except Exception:
                        pass
                    kwargs["font"] = _scaled(base)
                if "wraplength" in kwargs:
                    try:
                        wrap = int(kwargs["wraplength"])
                    except (TypeError, ValueError):
                        wrap = 0
                    if wrap > 0:
                        try:
                            self._hs_wrap_base = wrap
                        except Exception:
                            pass
                        kwargs["wraplength"] = max(
                            120, int(round(wrap * _percent / 100.0)))
                old_init(self, *args, **kwargs)
            return __init__

        cls.__init__ = make(original)
        cls._hs_font_patched = True

    if not getattr(tk.Canvas, "_hs_font_patched", False):
        old_create_text = tk.Canvas.create_text

        def create_text(self, *args, **kwargs):
            base = kwargs.get("font")
            if base is not None:
                kwargs["font"] = _scaled(base)
            item = old_create_text(self, *args, **kwargs)
            if base is not None:
                try:
                    self._hs_font_items = getattr(self, "_hs_font_items", {})
                    self._hs_font_items[item] = base
                except Exception:
                    pass
            return item

        tk.Canvas.create_text = create_text
        tk.Canvas._hs_font_patched = True

    if not getattr(tk.Text, "_hs_font_tag_patched", False):
        old_tag = tk.Text.tag_configure
        global _orig_text_tag
        _orig_text_tag = old_tag

        def tag_configure(self, tagName, *args, **kwargs):
            base = kwargs.get("font")
            if base is not None:
                kwargs["font"] = _scaled(base)
            result = old_tag(self, tagName, *args, **kwargs)
            if base is not None:
                try:
                    self._hs_tag_fonts = getattr(self, "_hs_tag_fonts", {})
                    self._hs_tag_fonts[tagName] = base
                except Exception:
                    pass
            return result

        tk.Text.tag_configure = tag_configure
        tk.Text._hs_font_tag_patched = True

    global _orig_style_configure
    if not getattr(ttk.Style, "_hs_font_patched", False):
        _orig_style_configure = ttk.Style.configure

        def configure(self, style, *args, **kwargs):
            font = kwargs.get("font")
            rowheight = kwargs.get("rowheight")
            if font is not None:
                kwargs["font"] = _scaled(font)
            if rowheight is not None:
                row_base = rowheight
            else:
                row_base = None
            result = _orig_style_configure(self, style, *args, **kwargs)
            try:
                key = (id(self), style)
                entry = _style_bases.get(key) or {}
                if font is not None:
                    entry["font"] = font
                if row_base is not None:
                    entry["rowheight"] = row_base
                if entry:
                    entry["style"] = self
                    entry["name"] = style
                    _style_bases[key] = entry
            except Exception:
                pass
            return result

        ttk.Style.configure = configure
        ttk.Style._hs_font_patched = True


def _apply_named_fonts(root):
    """缩放 Tk 默认命名字体（ttk 控件、菜单、消息框的基准字号）。"""
    for name in ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont",
                 "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
                 "TkIconFont", "TkTooltipFont"):
        try:
            font = tkfont.nametofont(name, root=root)
            if name not in _named_bases:
                _named_bases[name] = font.cget("size")
            font.configure(size=_scale_value(_named_bases[name]))
        except Exception:
            continue


def _apply_widget(widget):
    base = getattr(widget, "_hs_font_base", None)
    if base is not None:
        try:
            widget.configure(font=_scaled(base))
        except Exception:
            pass
    wrap_base = getattr(widget, "_hs_wrap_base", None)
    if wrap_base:
        try:
            widget.configure(wraplength=max(
                120, int(round(int(wrap_base) * _percent / 100.0))))
        except Exception:
            pass
    if isinstance(widget, tk.Canvas):
        for item, item_base in getattr(widget, "_hs_font_items", {}).items():
            try:
                widget.itemconfigure(item, font=_scaled(item_base))
            except Exception:
                continue
    if isinstance(widget, tk.Text) and _orig_text_tag is not None:
        for tag, tag_base in getattr(widget, "_hs_tag_fonts", {}).items():
            try:
                _orig_text_tag(widget, tag, font=_scaled(tag_base))
            except Exception:
                continue
    try:
        children = widget.winfo_children()
    except Exception:
        children = []
    for child in children:
        _apply_widget(child)


def _apply_styles():
    global _orig_style_configure
    if _orig_style_configure is None:
        return
    for entry in list(_style_bases.values()):
        style = entry.get("style")
        name = entry.get("name")
        if style is None or not name:
            continue
        kwargs = {}
        if "font" in entry:
            kwargs["font"] = _scaled(entry["font"])
        if "rowheight" in entry:
            try:
                kwargs["rowheight"] = max(
                    20, int(round(int(entry["rowheight"]) * _percent / 100.0)))
            except (TypeError, ValueError):
                pass
        if not kwargs:
            continue
        try:
            _orig_style_configure(style, name, **kwargs)
        except Exception:
            continue


def install(root, value=DEFAULT_PERCENT):
    """安装字体缩放；必须在建界面之前调用。"""
    global _percent, _patched
    _percent = clamp_percent(value)
    if not _patched:
        _patch_widgets()
        _patched = True
    _apply_named_fonts(root)
    return _percent


def apply(root, value):
    """设置页点「确定」后即时应用，不需要重启。"""
    global _percent
    target = clamp_percent(value)
    if target == _percent:
        return _percent
    _percent = target
    _apply_named_fonts(root)
    _apply_widget(root)
    _apply_styles()
    try:
        root.update_idletasks()
    except Exception:
        pass
    return _percent
