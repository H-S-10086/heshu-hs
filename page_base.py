# -*- coding: utf-8 -*-
"""
页面层公共生命周期基类（D2 / D3 / D6）

所有 page_*.py 页面继承或复用本模块提供的 helper：

  * 生命周期：on_show / on_hide / on_destroy / _on_destroy
  * 定时器：after / after_register / after_cancel_all
  * 异步回调存活守卫：guard()
  * 线程引用与后台服务注册：thread_register / service_register
  * 通用小工具：dialog / status / as_pair（消除四份重复实现）
  * 视觉分级：grade_buttons / grade_home（使用 app.THEME 现有色值）

设计要点：
  切页时 main._clear_content() 只销毁 content 的直接子控件，content 本身
  永不销毁。因此 <Destroy> 必须绑定在页面自己的根控件上，不能绑 app.content。
  没有单一根控件的页面用 bind_page_destroy() 自动抓取 parent 的直接子控件。
"""

import tkinter as tk

_DANGER_WORDS = ("粉碎", "删除", "卸载", "擦除", "不可恢复", "清空", "撤销", "移除")
_WARN_WORDS = ("停止", "终止", "中断", "重置")


class PageBase(object):
    """页面生命周期基类；__init__ 兼容现有 build(app, parent) 入口。"""

    def __init__(self, app, parent=None):
        self.app = app
        self.parent = parent
        self.TH = getattr(app, "THEME", None)

        self._alive = True
        self._page_dead = False
        self._after_jobs = set()
        self._threads = []
        self._services = []          # [(obj, stop_on_hide)]
        self._root_widgets = []
        self._active_engine = None   # D3：当前任务持有的局部引擎

        # link_service.event_callback 链式挂载（用完后恢复原回调）
        self._link_event_prev = None
        self._link_event_relay = None
        self._link_event_owner = None

    # ==================== 生命周期 ====================

    def on_show(self):
        """页面显示/重建时调用"""
        self._alive = True
        self._page_dead = False

    def on_hide(self):
        """
        页面切走时调用：取消全部定时器、置 _alive=False。
        只停止显式标记 stop_on_hide=True 的临时服务；
        共享传输引擎/协同服务由全局持有，不在切页时关闭。
        """
        self._alive = False
        self.after_cancel_all()
        self._stop_services(only_hide=True)
        self.cleanup_threads()

    def on_destroy(self):
        """页面销毁时调用：取消定时器、停止全部已注册服务、释放引用。"""
        self._alive = False
        self._page_dead = True
        self.after_cancel_all()
        self._stop_services(only_hide=False)
        self._detach_link_events()
        self.cleanup_threads()
        self._root_widgets = []
        self._active_engine = None

    def _on_destroy(self, event=None):
        """
        <Destroy> 处理器。只响应页面根控件的销毁事件；
        子控件销毁冒泡上来时直接忽略，避免误杀定时器。
        """
        if not self.is_alive():
            return
        if event is not None and self._root_widgets:
            if event.widget not in self._root_widgets:
                return
        self.on_destroy()

    def bind_page_destroy(self, widgets=None):
        """
        绑定页面自身根控件的 <Destroy>。
        widgets 为空时抓取 parent 当前全部直接子控件（适用于多卡片页面）。
        """
        if widgets is None:
            widgets = []
            try:
                if self.parent is not None:
                    widgets = list(self.parent.winfo_children())
            except Exception:
                widgets = []
        self._root_widgets = list(widgets)
        for w in self._root_widgets:
            try:
                w.bind("<Destroy>", self._on_destroy, add="+")
            except Exception:
                pass
        return self._root_widgets

    def is_alive(self):
        return bool(self._alive and not self._page_dead)

    def _ui_alive(self):
        """页面控件是否还活着（拦截迟到的后台回调）"""
        if not self.is_alive():
            return False
        try:
            return bool(self.parent is not None and self.parent.winfo_exists())
        except Exception:
            return False

    # ==================== 定时器 ====================

    def after_register(self, after_id):
        """登记一个由 tk.after 返回的 job id"""
        if after_id:
            self._after_jobs.add(after_id)
        return after_id

    def after(self, ms, fn, *args):
        """tk.after 的受管版本：页面销毁时统一取消，触发后自动出账。"""
        box = {}

        def run():
            self._after_jobs.discard(box.get("id"))
            if self.is_alive():
                fn(*args)

        after_id = self.app.root.after(ms, run)
        box["id"] = after_id
        return self.after_register(after_id)

    def after_cancel_all(self):
        """取消所有登记的定时器；重复调用安全。"""
        jobs = list(self._after_jobs)
        self._after_jobs.clear()
        for job in jobs:
            try:
                self.app.root.after_cancel(job)
            except Exception:
                pass
        return len(jobs)

    # ==================== 异步回调守卫 ====================

    def guard(self, fn=None):
        """
        存活守卫。用法：
            self.app.run_async(work, on_done=self.guard(done))
            @self.guard
            def on_progress(...): ...
        页面销毁后回调直接丢弃；回调自身异常写日志而不弹窗。
        """
        def decorate(callback):
            if callback is None:
                return None

            def wrapped(*args, **kwargs):
                if not self.is_alive():
                    return None
                try:
                    return callback(*args, **kwargs)
                except Exception:
                    try:
                        import hs_log
                        hs_log.log_exception("page callback failed")
                    except Exception:
                        pass
                    return None

            wrapped.__name__ = getattr(callback, "__name__", "guarded")
            return wrapped

        if fn is None:
            return decorate
        return decorate(fn)

    # ==================== 线程 / 服务注册 ====================

    def thread_register(self, thread):
        if thread is not None:
            self._threads.append(thread)
        return thread

    def service_register(self, obj, stop_on_hide=False):
        """注册拥有 stop() 方法的后台服务/引擎（按对象去重）"""
        if obj is not None:
            for existing, _ in self._services:
                if existing is obj:
                    return obj
            self._services.append((obj, bool(stop_on_hide)))
        return obj

    def _stop_services(self, only_hide=False):
        for obj, stop_on_hide in list(self._services):
            if only_hide and not stop_on_hide:
                continue
            try:
                obj.stop()
            except Exception:
                pass
        if not only_hide:
            self._services = []

    def cleanup_threads(self):
        """后台线程均为 daemon；退出时只释放引用，不阻塞 UI 线程。"""
        self._threads = []

    def stop_active_engine(self):
        """停止当前任务持有的局部引擎（D3）"""
        engine = self._active_engine
        if engine is None:
            return False
        try:
            engine.stop()
            return True
        except Exception:
            return False

    # ==================== link_service 事件（麦克风二次确认） ====================

    def attach_link_events(self, link):
        """
        链式挂接 link.event_callback；不覆盖主控已设置的回调。
        子类覆写 _on_link_event 处理 mic_request。
        """
        if link is None:
            return None
        prev = getattr(link, "event_callback", None)
        if (self._link_event_relay is not None
                and getattr(link, "event_owner_page", None) is self):
            return self._link_event_relay

        self._link_event_prev = prev
        owner = self

        def relay(kind, payload=None):
            if prev is not None:
                try:
                    prev(kind, payload)
                except Exception:
                    pass
            if not owner.is_alive():
                return
            try:
                owner.after(0, lambda: owner._on_link_event(kind, payload))
            except Exception:
                pass

        relay.event_owner_page = self
        self._link_event_relay = relay
        self._link_event_owner = link
        link.event_callback = relay
        return relay

    def _detach_link_events(self):
        link = self._link_event_owner
        if link is not None and getattr(link, "event_callback", None) is self._link_event_relay:
            try:
                link.event_callback = self._link_event_prev
            except Exception:
                pass
        self._link_event_relay = None
        self._link_event_prev = None
        self._link_event_owner = None

    def _on_link_event(self, kind, payload=None):
        """默认忽略；需要麦克风二次确认的页面覆写此方法。"""

    # ==================== 通用小工具（消除重复实现） ====================

    def _error(self, title, msg):
        try:
            self.app.show_error(title, msg)
        except Exception:
            pass

    def _warn(self, title, msg):
        try:
            self.app.show_warning(title, msg)
        except Exception:
            pass

    def _info(self, title, msg):
        try:
            self.app.show_info(title, msg)
        except Exception:
            pass

    def _confirm(self, title, msg):
        ask = getattr(self.app, "askyesno", None)
        if ask is None:
            ask = getattr(self.app, "ask_yes_no", None)
        if ask is None:
            return False
        try:
            return bool(ask(title, msg))
        except Exception:
            return False

    def _set_status(self, text):
        try:
            self.app.set_status(text)
        except Exception:
            pass

    @staticmethod
    def _as_pair(result):
        if isinstance(result, tuple) and len(result) == 2:
            return result[0], result[1]
        return None, None


def grade_buttons(widget, theme=None):
    """
    按文字给按钮分级：危险操作红底、中断类橙底、普通按钮保持主题原色。
    只改颜色/字重，不改布局，也不改 main.py。
    """
    palette = theme or (getattr(widget, "_theme_hint", None))
    danger = getattr(palette, "DANGER", "#ff4d4f") if palette else "#ff4d4f"
    warning = getattr(palette, "WARNING", "#faad14") if palette else "#faad14"
    count = {"danger": 0, "warning": 0}
    stack = [widget]
    seen = set()
    while stack:
        w = stack.pop()
        if id(w) in seen:
            continue
        seen.add(id(w))
        try:
            stack.extend(w.winfo_children())
        except Exception:
            pass
        if not isinstance(w, tk.Button):
            continue
        try:
            text = str(w.cget("text") or "")
        except Exception:
            continue
        if any(word in text for word in _DANGER_WORDS):
            w.config(bg=danger, fg="white", activebackground=danger,
                     activeforeground="white",
                     font=("Microsoft YaHei", 9, "bold"))
            count["danger"] += 1
        elif any(word in text for word in _WARN_WORDS):
            w.config(bg=warning, fg="white", activebackground=warning,
                     activeforeground="white",
                     font=("Microsoft YaHei", 9, "bold"))
            count["warning"] += 1
    return count


def grade_home(app, container, theme=None):
    """
    首页视觉分级入口（供主控在 main.py 的 _show_home 末尾调用）：
        page_base.grade_home(self, frame, Theme)
    普通功能卡片用 BORDER 细边框；危险功能卡片（文件粉碎等）用 DANGER 加粗边框。
    """
    th = theme or getattr(app, "THEME", None)
    muted = getattr(th, "BORDER", "#e8e8e8") if th else "#e8e8e8"
    card_bg = getattr(th, "CARD_BG", "#ffffff") if th else "#ffffff"
    graded = 0
    stack = [container]
    seen = set()
    while stack:
        w = stack.pop()
        if id(w) in seen:
            continue
        seen.add(id(w))
        try:
            stack.extend(w.winfo_children())
        except Exception:
            pass
        if not isinstance(w, tk.Frame):
            continue
        try:
            if str(w.cget("bg")) != card_bg:
                continue
            # 首页所有功能卡片统一细边框；不再按文字给危险功能加红框
            w.config(highlightbackground=muted, highlightthickness=1)
            graded += 1
        except Exception:
            pass
    grade_buttons(container, th)
    return graded


def bind_tree_keyboard(tree, toggle_callback):
    """
    让 Treeview 支持空格/回车勾选当前行（D5 无障碍）。
    toggle_callback(item_id) 由页面提供，负责切换第一列的 ✓ 标记。
    """
    def on_key(event):
        if event.keysym not in ("space", "Return"):
            return None
        try:
            item = tree.focus()
            if not item:
                selection = tree.selection()
                item = selection[0] if selection else ""
            if item:
                toggle_callback(item)
        except Exception:
            pass
        return "break"

    tree.bind("<space>", on_key, add="+")
    tree.bind("<Return>", on_key, add="+")
    return on_key
