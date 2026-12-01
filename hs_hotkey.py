# -*- coding: utf-8 -*-
"""全局热键（RegisterHotKey）实现。

* 组合键解析：``ctrl`` / ``alt`` / ``shift`` / ``win`` + 字母、数字、F1-F24、
  space / tab / esc / enter 等常见键。
* 在独立线程里 ``RegisterHotKey(None, ...)`` 并跑 ``GetMessageW`` 循环；
  热键消息属于注册线程，因此注册与消息循环必须同线程。
* 触发时优先调用 ``app.show_window()``，再调 ``app._switch_view("quick_scan")``；
  缺失则降级为 ``root.deiconify()``。
* 非 Windows / 注册失败（被占用）返回 False 并记录，不影响主程序。

主控接入（main.py）::

    import hs_hotkey
    self.hotkey = hs_hotkey.Hotkey(self, "ctrl+alt+h")
    self.hotkey.start()
    ...
    self.hotkey.stop()
"""

import itertools
import sys
import threading
import time

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "meta": MOD_WIN,
    "super": MOD_WIN,
}

_NAMED_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "enter": 0x0D,
    "return": 0x0D,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "pause": 0x13,
}

_api_lock = threading.Lock()
_api_cache = None
_id_lock = threading.Lock()
_id_counter = itertools.count(0xB001)


def available():
    return sys.platform == "win32"


def _log(message):
    try:
        import hs_log
        hs_log.get_logger().warning(message)
    except Exception:
        pass


def _build_api():
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int,
                                      wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL

    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL

    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int

    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                          wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    return {
        "ctypes": ctypes,
        "wintypes": wintypes,
        "user32": user32,
        "kernel32": kernel32,
    }


def _api():
    global _api_cache
    with _api_lock:
        if _api_cache is None:
            try:
                _api_cache = _build_api() or False
            except Exception:
                _api_cache = False
        return _api_cache or None


def _named_vk(token):
    if token in _NAMED_KEYS:
        return _NAMED_KEYS[token]
    if len(token) == 2 and token[0] == "f":
        try:
            num = int(token[1])
        except ValueError:
            return None
        if 1 <= num <= 9:
            return 0x6F + num        # F1 = 0x70
        return None
    if len(token) == 3 and token[0] == "f" and token[1:].isdigit():
        num = int(token[1:])
        if 10 <= num <= 24:
            return 0x6F + num
        return None
    if len(token) == 1:
        char = token.upper()
        if "A" <= char <= "Z" or "0" <= char <= "9":
            return ord(char)
    return None


def parse(sequence):
    """解析组合键，返回 ``(modifiers, vk)``；非法抛 ValueError。

    >>> parse("ctrl+alt+h") == (3, 0x48)
    True
    """
    if not isinstance(sequence, str) or not sequence.strip():
        raise ValueError("热键不能为空")
    parts = [p.strip().lower() for p in sequence.replace(" ", "").split("+")]
    parts = [p for p in parts if p]
    if not parts:
        raise ValueError("热键不能为空: %r" % (sequence,))
    mods = 0
    key = None
    for token in parts:
        if token in _MODIFIERS:
            if key is not None:
                raise ValueError("修饰键必须写在按键之前: %r" % (sequence,))
            mods |= _MODIFIERS[token]
            continue
        if key is not None:
            raise ValueError("只支持单个主键: %r" % (sequence,))
        key = token
    if key is None:
        raise ValueError("缺少主键: %r" % (sequence,))
    vk = _named_vk(key)
    if vk is None:
        raise ValueError("无法识别的按键: %r" % (sequence,))
    if mods == 0:
        raise ValueError("至少需要一个修饰键: %r" % (sequence,))
    return mods, vk


class Hotkey(object):
    """全局热键；线程安全，可反复 start/stop。"""

    def __init__(self, app, sequence="ctrl+alt+h", callback=None):
        self.app = app
        self.sequence = sequence
        self.callback = callback
        self.hotkey_id = next(_id_counter)
        self.error = ""
        self._lock = threading.RLock()
        self._thread = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._ok = False

    @property
    def running(self):
        with self._lock:
            return self._ok and self._thread is not None and self._thread.is_alive()

    def start(self):
        """注册并开始监听；成功 True，失败 False（不抛异常）。"""
        if not available():
            self.error = "unsupported-platform"
            _log("热键：当前平台不支持")
            return False
        if self.running:
            return True
        api = _api()
        if api is None:
            self.error = "win32-unavailable"
            return False
        try:
            mods, vk = parse(self.sequence)
        except ValueError as exc:
            self.error = str(exc)
            _log("热键：" + str(exc))
            return False
        self.error = ""
        self._ready.clear()
        self._stop.clear()
        with self._lock:
            thread = threading.Thread(target=self._run, args=(api, mods, vk),
                                      name="hs-hotkey", daemon=True)
            self._thread = thread
        thread.start()
        self._ready.wait(5.0)
        with self._lock:
            return bool(self._ok)

    def stop(self):
        """注销并结束线程；幂等、不抛异常。"""
        self._stop.set()
        with self._lock:
            thread = self._thread
            tid = self._thread_id
            self._thread = None
            self._ok = False
            self._thread_id = 0
        api = _api()
        if tid and api:
            try:
                api["user32"].PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            try:
                thread.join(2.0)
            except Exception:
                pass
        self._ready.set()

    # ------------------------------------------------------------------

    def _run(self, api, mods, vk):
        ctypes = api["ctypes"]
        wt = api["wintypes"]
        user32 = api["user32"]
        kernel32 = api["kernel32"]
        self._thread_id = int(kernel32.GetCurrentThreadId())
        registered = False
        try:
            registered = bool(user32.RegisterHotKey(
                None, self.hotkey_id, mods | MOD_NOREPEAT, vk))
        except Exception:
            registered = False
        if not registered:
            self.error = "register-failed"
            _log("热键：注册失败（可能被占用）%s" % self.sequence)
            with self._lock:
                self._ok = False
            self._ready.set()
            return
        with self._lock:
            self._ok = True
        self._ready.set()

        msg = wt.MSG()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_HOTKEY and int(msg.wParam or 0) == self.hotkey_id:
                    self._fire()
        finally:
            try:
                user32.UnregisterHotKey(None, self.hotkey_id)
            except Exception:
                pass
            with self._lock:
                self._ok = False
            self._thread_id = 0

    def _fire(self):
        callback = self.callback
        if callable(callback):
            try:
                callback(self.sequence)
                return
            except Exception:
                pass
        self._default_action()

    def _default_action(self):
        app = self.app
        root = getattr(app, "root", None) if app is not None else None
        if root is not None:
            try:
                root.after(0, self._action_on_ui)
                return
            except Exception:
                pass
        self._action_on_ui()

    def _action_on_ui(self):
        app = self.app
        if app is None:
            return False
        show = getattr(app, "show_window", None)
        if callable(show):
            try:
                show()
            except Exception:
                pass
        else:
            root = getattr(app, "root", None)
            if root is not None:
                try:
                    root.deiconify()
                    root.lift()
                    root.focus_force()
                except Exception:
                    pass
        switch = getattr(app, "_switch_view", None)
        if callable(switch):
            try:
                switch("quick_scan")
                return True
            except Exception:
                pass
        return False


def run_for_test(sequence="ctrl+alt+h", seconds=0.1):
    """内部自检：注册后立即注销，返回是否成功。"""
    hotkey = Hotkey(None, sequence)
    ok = hotkey.start()
    time.sleep(max(0.0, seconds))
    hotkey.stop()
    return ok
