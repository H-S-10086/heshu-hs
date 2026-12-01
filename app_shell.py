# -*- coding: utf-8 -*-
"""应用外壳：窗口骨架、主题、侧边导航、公共控件工厂。"""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from version import PC_VERSION
from app_constants import Theme, NAV_GROUPS
import hs_i18n
import hs_log


class AppShellMixin(object):
    def _build_ui(self):
        self._build_header()
        self._build_sidebar()
        self._build_content()
        self._build_statusbar()
        self._setup_styles()
        self._show_home()

    def _build_header(self):
        try:
            import hs_fonts
            pct = hs_fonts.percent()
        except Exception:
            pct = 100
        header = tk.Frame(self.root, bg=Theme.PRIMARY,
                          height=max(68, int(68 * pct / 100)))
        header.pack(side=tk.TOP, fill=tk.X)
        header.pack_propagate(False)
        self.header_bar = header

        tk.Label(header, text="🧹  合枢 HS", bg=Theme.PRIMARY, fg="white",
                 font=("Microsoft YaHei", 17, "bold")).pack(side=tk.LEFT, padx=20)

        tk.Label(header, text="清理系统盘 · 释放空间 · 手机互联",
                 bg=Theme.PRIMARY, fg="#b3d9ff",
                 font=("Microsoft YaHei", 10)).pack(side=tk.LEFT, pady=(10, 0))

        tk.Button(header, text="导出日志", bg=Theme.PRIMARY, fg="#b3d9ff",
                  font=("Microsoft YaHei", 9), bd=0, cursor="hand2",
                  command=self._export_log).pack(side=tk.RIGHT, padx=20)
        tk.Button(header, text="⛶ 全屏", bg=Theme.PRIMARY_DARK, fg="white",
                  font=("Microsoft YaHei", 9), bd=0, cursor="hand2",
                  command=self.toggle_fullscreen).pack(side=tk.RIGHT, padx=6)

    def toggle_fullscreen(self):
        """任意功能页都可一键全屏查看，再点一次还原。"""
        try:
            current = bool(self.root.attributes("-fullscreen"))
        except Exception:
            current = False
        try:
            self.root.attributes("-fullscreen", not current)
            if current:
                self.root.geometry("1200x800")
        except Exception:
            pass

    def _export_log(self):
        dest = filedialog.asksaveasfilename(
            title="导出日志", defaultextension=".log", initialfile="hs.log")
        if not dest:
            return
        try:
            result = hs_log.export_log(dest)
            if result:
                self.show_info("导出日志", "日志已导出到：\n%s" % result)
            else:
                self.show_warning("导出失败", "日志文件不存在或写入失败，详见 hs.log")
        except Exception as e:
            self.show_error("导出失败", str(e))

    def _build_sidebar(self):
        """可滚动的侧边导航"""
        try:
            import hs_fonts
            pct = hs_fonts.percent()
        except Exception:
            pct = 100
        nav_width = max(196, min(320, int(196 * pct / 100)))
        outer = tk.Frame(self.root, bg=Theme.SIDEBAR, width=nav_width)
        outer.pack(side=tk.LEFT, fill=tk.Y)
        outer.pack_propagate(False)
        self.sidebar_outer = outer

        canvas = tk.Canvas(outer, bg=Theme.SIDEBAR, highlightthickness=0,
                           width=nav_width)
        self.sidebar_canvas = canvas
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=Theme.SIDEBAR)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.configure(yscrollcommand=scrollbar.set)

        inner_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _on_config(_e):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfig(inner_id, width=canvas.winfo_width())

        inner.bind("<Configure>", _on_config)
        canvas.bind("<Configure>", _on_config)

        self._sidebar_canvas = canvas

        self.nav_buttons = {}
        try:
            nav_groups = hs_i18n.nav_groups(NAV_GROUPS)
        except Exception:
            nav_groups = NAV_GROUPS
        for group_name, items in nav_groups:
            tk.Label(inner, text=group_name, bg=Theme.SIDEBAR, fg="#5a6b7c",
                     font=("Microsoft YaHei", 8), anchor=tk.W).pack(
                fill=tk.X, padx=18, pady=(10, 2))
            for text, key in items:
                btn = tk.Button(inner, text=text, bg=Theme.SIDEBAR, fg=Theme.SIDEBAR_ITEM,
                                font=("Microsoft YaHei", 9), bd=0, anchor=tk.W,
                                padx=16, pady=6, activebackground=Theme.SIDEBAR_HOVER,
                                activeforeground="white", cursor="hand2",
                                command=lambda k=key: self._switch_view(k))
                btn.pack(fill=tk.X)
                # 悬停高亮
                btn.bind("<Enter>", lambda e, b=btn: self._nav_hover(b, True))
                btn.bind("<Leave>", lambda e, b=btn: self._nav_hover(b, False))
                self.nav_buttons[key] = btn

        footer = tk.Frame(inner, bg=Theme.SIDEBAR)
        footer.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=12)
        tk.Label(footer, text="合枢 HS  v" + PC_VERSION, bg=Theme.SIDEBAR, fg="#5a6b7c",
                 font=("Microsoft YaHei", 8), anchor=tk.W).pack(fill=tk.X)

    def _nav_hover(self, btn, entering):
        """悬停效果：仅对未选中的项生效"""
        key = None
        for k, b in self.nav_buttons.items():
            if b is btn:
                key = k
                break
        if key is None or key == getattr(self, "current_key", None):
            return
        btn.config(bg=Theme.SIDEBAR_HOVER if entering else Theme.SIDEBAR)

    def _highlight_nav(self, key):
        for k, btn in self.nav_buttons.items():
            if k == key:
                btn.config(bg=Theme.SIDEBAR_ACTIVE, fg="white")
            else:
                btn.config(bg=Theme.SIDEBAR, fg=Theme.SIDEBAR_ITEM)

    def _build_content(self):
        """页面内容区：垂直可滚动，字体放大后底部功能不会被挤出窗口。"""
        outer = tk.Frame(self.root, bg=Theme.BG)
        outer.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(outer, bg=Theme.BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.content = tk.Frame(canvas, bg=Theme.BG)
        self._content_canvas = canvas
        self._content_outer = outer
        self._content_window = canvas.create_window(
            (0, 0), window=self.content, anchor="nw")
        self._scroll_sync_job = None
        self._content_req = 0

        self.content.bind("<Configure>", self._on_content_configure)
        canvas.bind("<Configure>", self._on_content_configure)
        self.root.bind_all("<MouseWheel>", self._on_content_wheel, add="+")
        # 页面内容可能在异步加载后才撑高；定时对比一次，保证滚动条立刻可用
        self.root.after(300, self._watch_content_size)

    def _on_content_configure(self, _event=None):
        """内容尺寸变化时更新滚动范围，并让内容至少占满可视高度。"""
        if self._scroll_sync_job is not None:
            try:
                self.root.after_cancel(self._scroll_sync_job)
            except Exception:
                pass
        self._scroll_sync_job = self.root.after(30, self._sync_content_scroll)

    def _sync_content_scroll(self):
        self._scroll_sync_job = None
        try:
            canvas = self._content_canvas
            self.content.update_idletasks()
            width = max(1, canvas.winfo_width())
            height = max(1, canvas.winfo_height())
            req_h = self.content.winfo_reqheight()
            self._content_req = req_h
            canvas.itemconfigure(self._content_window, width=width,
                                 height=max(req_h, height))
            canvas.configure(scrollregion=(0, 0, width, max(req_h, height)))
        except Exception:
            pass

    def _schedule_content_sync(self):
        """页面刚构建/刚改完字号时，尽快重算一次滚动范围。"""
        if self._scroll_sync_job is not None:
            try:
                self.root.after_cancel(self._scroll_sync_job)
            except Exception:
                pass
        try:
            self._scroll_sync_job = self.root.after_idle(
                self._sync_content_scroll)
        except Exception:
            self._scroll_sync_job = None

    def _watch_content_size(self):
        """内容高度变化（异步列表、字体调整）后自动更新滚动条。"""
        try:
            if self.content is not None:
                req_h = self.content.winfo_reqheight()
                if req_h != self._content_req:
                    self._schedule_content_sync()
                self.root.after(500, self._watch_content_size)
        except Exception:
            pass

    def _widget_in_content(self, widget):
        try:
            current = widget
            while current is not None:
                if current is self.content or current is self._content_canvas:
                    return True
                current = current.master
        except Exception:
            return False
        return False

    def _on_content_wheel(self, event):
        """鼠标在内容区滚动页面；文本/列表/嵌套滚动画布内部仍滚动自身内容。"""
        widget = event.widget
        if isinstance(widget, (tk.Text, tk.Listbox, ttk.Treeview)):
            return None
        try:
            if self._widget_in(self._sidebar_canvas, widget):
                self._sidebar_canvas.yview_scroll(
                    int(-event.delta / 120), "units")
                return "break"
        except Exception:
            pass
        # 页面内部的独立滚动画布（如系统信息、磁盘分析）自己处理滚轮，
        # 否则外层的“内容区”会抢走事件，内层反而滚不动。
        try:
            cur = widget
            while cur is not None and cur is not self._content_canvas:
                if isinstance(cur, tk.Canvas):
                    try:
                        if str(cur.cget("yscrollcommand") or "").strip():
                            return None
                    except Exception:
                        pass
                cur = cur.master
        except Exception:
            pass
        if not self._widget_in_content(widget):
            return None
        try:
            self._content_canvas.yview_scroll(int(-event.delta / 120), "units")
        except Exception:
            pass
        return "break"

    def _widget_in(self, container, widget):
        try:
            current = widget
            while current is not None:
                if current is container:
                    return True
                current = current.master
        except Exception:
            return False
        return False

    def _scroll_content_to_top(self):
        try:
            self._content_canvas.yview_moveto(0)
        except Exception:
            pass

    def _build_statusbar(self):
        try:
            import hs_fonts
            pct = hs_fonts.percent()
        except Exception:
            pct = 100
        bar = tk.Frame(self.root, bg="#e6e6e6",
                       height=max(30, int(30 * pct / 100)))
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        bar.pack_propagate(False)
        self.status_bar = bar

        self.status_label = tk.Label(bar, text="就绪", bg="#e6e6e6", fg=Theme.TEXT,
                                     font=("Microsoft YaHei", 9), anchor=tk.W)
        self.status_label.pack(side=tk.LEFT, padx=14)

        self.size_label = tk.Label(bar, text="", bg="#e6e6e6", fg=Theme.PRIMARY,
                                   font=("Microsoft YaHei", 9, "bold"))
        self.size_label.pack(side=tk.RIGHT, padx=14)

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Treeview", font=("Microsoft YaHei", 9), rowheight=26,
                        background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=("Microsoft YaHei", 9, "bold"))
        style.configure("TNotebook.Tab", font=("Microsoft YaHei", 9), padding=(14, 6))
        style.configure("TProgressbar", thickness=12)

    def apply_font_scale(self):
        """设置页「确定并应用」后调整侧边栏/状态栏/最小窗口尺寸。"""
        try:
            import hs_fonts
            pct = hs_fonts.percent()
        except Exception:
            pct = 100
        try:
            width = max(196, min(320, int(196 * pct / 100)))
            if getattr(self, "sidebar_outer", None) is not None:
                self.sidebar_outer.configure(width=width)
            if getattr(self, "sidebar_canvas", None) is not None:
                self.sidebar_canvas.configure(width=width)
            if getattr(self, "status_bar", None) is not None:
                self.status_bar.configure(height=max(30, int(30 * pct / 100)))
            if getattr(self, "header_bar", None) is not None:
                self.header_bar.configure(height=max(68, int(68 * pct / 100)))
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            self.root.minsize(min(int(1050 * pct / 100), screen_w),
                              min(int(700 * pct / 100), screen_h))
            self._schedule_content_sync()
        except Exception:
            pass

    def set_status(self, text):
        """更新底部状态栏"""
        try:
            self.status_label.config(text=text)
            self.root.update_idletasks()
        except Exception:
            pass

    def set_size_hint(self, text):
        """更新右下角提示文字"""
        try:
            self.size_label.config(text=text)
        except Exception:
            pass

    def card(self, parent, **kw):
        """白色卡片容器（默认已 pack，可用 fill/padx/pady 覆盖）"""
        fill = kw.pop("fill", tk.X)
        padx = kw.pop("padx", 20)
        pady = kw.pop("pady", (0, 10))
        frame = tk.Frame(parent, bg=Theme.CARD_BG, bd=0,
                         highlightbackground=Theme.BORDER, highlightthickness=1, **kw)
        try:
            frame.pack(fill=fill, padx=padx, pady=pady)
        except Exception:
            pass
        return frame

    def make_table(self, parent, columns, widths, headings=None, height=10):
        """创建带滚动条的表格，返回 (tree, container)"""
        container = tk.Frame(parent, bg=Theme.BG)
        container.pack(fill=tk.BOTH, expand=True)

        tree = ttk.Treeview(container, columns=list(columns), show="headings", height=height)
        for i, c in enumerate(columns):
            text = headings[i] if headings and i < len(headings) else c
            tree.heading(c, text=text)
            width = widths[i] if i < len(widths) else 120
            tree.column(c, width=width, anchor=tk.W)
        if columns:
            # 第一列通常是勾选框或序号，居中显示
            tree.column(columns[0], anchor=tk.CENTER, width=widths[0] if widths else 60)

        vsb = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        return tree, container

    def button(self, parent, text, command, kind="primary", width=None):
        """统一样式的按钮"""
        palette = {
            "primary": (Theme.PRIMARY, "white"),
            "success": (Theme.ACCENT, "white"),
            "danger": (Theme.DANGER, "white"),
            "warning": (Theme.WARNING, "white"),
            "ghost": (Theme.GHOST_BG, Theme.PRIMARY),
        }
        bg, fg = palette.get(kind, palette["primary"])
        btn = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                        relief=tk.FLAT, font=("Microsoft YaHei", 9),
                        padx=14, pady=5, cursor="hand2",
                        activebackground=bg, activeforeground=fg)
        if width:
            btn.config(width=width)
        return btn

    def section_title(self, parent, title, desc=""):
        """页面标题区"""
        frame = tk.Frame(parent, bg=Theme.BG)
        frame.pack(fill=tk.X, padx=20, pady=(14, 8))
        tk.Label(frame, text=title, bg=Theme.BG, fg=Theme.TEXT,
                 font=("Microsoft YaHei", 15, "bold")).pack(anchor=tk.W)
        if desc:
            tk.Label(frame, text=desc, bg=Theme.BG, fg=Theme.TEXT_LIGHT,
                     font=("Microsoft YaHei", 9), wraplength=940,
                     justify=tk.LEFT).pack(anchor=tk.W, pady=(2, 0))
        return frame

    def progress_row(self, parent):
        """创建进度条 + 百分比标签，返回 (progressbar, label)"""
        frame = tk.Frame(parent, bg=Theme.BG)
        frame.pack(fill=tk.X, padx=20, pady=(0, 6))
        bar = ttk.Progressbar(frame, mode="determinate")
        bar.pack(side=tk.LEFT, fill=tk.X, expand=True)
        label = tk.Label(frame, text="0%", bg=Theme.BG, fg=Theme.PRIMARY,
                         font=("Microsoft YaHei", 9, "bold"), width=5)
        label.pack(side=tk.LEFT, padx=8)
        return bar, label

    def hint(self, parent, text, color=None):
        """一行提示文字"""
        label = tk.Label(parent, text=text, bg=Theme.BG, fg=color or Theme.TEXT_LIGHT,
                         font=("Microsoft YaHei", 9), wraplength=940, justify=tk.LEFT)
        label.pack(anchor=tk.W, padx=20, pady=(0, 6))
        return label

    def show_info(self, title, msg):
        messagebox.showinfo(title, msg)

    def show_error(self, title, msg):
        messagebox.showerror(title, msg)

    def show_warning(self, title, msg):
        messagebox.showwarning(title, msg)

    def ask_yes_no(self, title, msg):
        return messagebox.askyesno(title, msg)

    # 页面模块普遍使用 askyesno 命名，保留别名避免各页自行判断
    askyesno = ask_yes_no
