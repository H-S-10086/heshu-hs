# -*- coding: utf-8 -*-
"""Win32 系统托盘（Shell_NotifyIconW）。

* 只用标准库 ctypes，所有用到的 API 都显式声明 ``argtypes`` / ``restype``。
* 托盘在独立线程里创建隐藏窗口并跑消息循环，右键菜单/双击回调通过
  ``root.after`` 切回 Tk 主线程。
* 非 Windows、ctypes 不可用或创建失败时 ``start()`` 返回 False 并记录日志，
  绝不影响主程序启动（降级为无托盘）。
* 模块 import 期不做任何 Win32 调用，可独立 import。

主控接入（main.py）::

    import hs_tray
    self.tray = hs_tray.TrayIcon(self)
    self.tray.start()          # False 表示无托盘，忽略即可
    ...                         # 退出时
    self.tray.stop()
"""

import itertools
import sys
import threading
import time

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY_CALLBACK = WM_APP + 1

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800

TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

IDI_APPLICATION = 32512
CS_HREDRAW = 0x0002
CS_VREDRAW = 0x0001
CW_USEDEFAULT = 0x80000000

ID_OPEN = 1001
ID_SCAN = 1002
ID_EXIT = 1003

_ERROR_CLASS_ALREADY_EXISTS = 1410

_api_lock = threading.Lock()
_api_cache = None
_instance_ids = itertools.count(1)


def available():
    """当前平台是否具备托盘能力（只做平台判断，不创建资源）。"""
    return sys.platform == "win32"


def _log(message):
    try:
        import hs_log
        hs_log.get_logger().warning(message)
    except Exception:
        pass


def _build_api():
    """在首次使用时构建 ctypes 绑定；任何异常返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    LRESULT = ctypes.c_ssize_t
    ULONG_PTR = wintypes.WPARAM

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    # ---- 显式声明函数签名 ----
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD

    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM

    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD,
                                          ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU

    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                   wintypes.WPARAM, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL

    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL

    user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HWND, wintypes.LPVOID]
    user32.TrackPopupMenu.restype = wintypes.UINT

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    return {
        "ctypes": ctypes,
        "wintypes": wintypes,
        "user32": user32,
        "shell32": shell32,
        "kernel32": kernel32,
        "LRESULT": LRESULT,
        "WNDPROC": WNDPROC,
        "WNDCLASSW": WNDCLASSW,
        "NOTIFYICONDATAW": NOTIFYICONDATAW,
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


class TrayIcon(object):
    """系统托盘图标；一个实例对应一个图标。"""

    def __init__(self, app, tooltip=None, icon_id=1):
        self.app = app
        self.icon_id = int(icon_id)
        self._tooltip = tooltip
        self._lock = threading.RLock()
        self._thread = None
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._ok = False
        self._hwnd = None
        self._wndproc = None
        self._hicon = None
        self._class_name = "HeShuHSTrayWindow_%d_%d" % (id(self), next(_instance_ids))
        self._taskbar_created = 0

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------

    @property
    def running(self):
        with self._lock:
            return self._ok and self._thread is not None and self._thread.is_alive()

    def start(self):
        """启动托盘；成功返回 True，失败返回 False（不抛异常）。"""
        if not available():
            _log("托盘：当前平台不支持，跳过")
            return False
        if self.running:
            return True
        if _api() is None:
            _log("托盘：Win32 绑定不可用，跳过")
            return False
        self._ready.clear()
        self._stopping.clear()
        with self._lock:
            thread = threading.Thread(target=self._run, name="hs-tray",
                                      daemon=True)
            self._thread = thread
        thread.start()
        # 最多等 5 秒；创建失败时线程会自己 set()
        self._ready.wait(5.0)
        with self._lock:
            return bool(self._ok)

    def stop(self):
        """移除图标并结束线程；幂等、不抛异常。"""
        self._stopping.set()
        with self._lock:
            thread = self._thread
            hwnd = self._hwnd
            self._thread = None
            self._ok = False
        api = _api()
        if hwnd and api:
            try:
                api["user32"].PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            try:
                thread.join(2.0)
            except Exception:
                pass
        self._hwnd = None
        self._hicon = None
        self._ready.set()

    # ------------------------------------------------------------------
    # 工作线程
    # ------------------------------------------------------------------

    def _run(self):
        api = _api()
        ok = False
        try:
            ok = self._create_window(api)
        except Exception:
            _log("托盘：创建窗口异常，降级为无托盘")
            ok = False
        if not ok:
            with self._lock:
                self._ok = False
            self._ready.set()
            return
        with self._lock:
            self._ok = True
        self._ready.set()
        try:
            self._message_loop(api)
        except Exception:
            _log("托盘：消息循环异常退出")
        finally:
            self._remove_icon(api)
            try:
                if self._hwnd:
                    api["user32"].DestroyWindow(self._hwnd)
            except Exception:
                pass
            self._hwnd = None
            with self._lock:
                self._ok = False

    def _create_window(self, api):
        ctypes = api["ctypes"]
        wt = api["wintypes"]
        user32 = api["user32"]
        kernel32 = api["kernel32"]
        WNDCLASSW = api["WNDCLASSW"]
        WNDPROC = api["WNDPROC"]

        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

        def on_message(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_TRAY_CALLBACK and int(wparam or 0) == self.icon_id:
                    self._on_tray_event(lparam)
                    return 0
                if msg == WM_COMMAND:
                    self._on_command(int(wparam or 0) & 0xFFFF)
                    return 0
                if self._taskbar_created and msg == self._taskbar_created:
                    self._add_icon(api)
                    return 0
                if msg == WM_CLOSE:
                    self._remove_icon(api)
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
            except Exception:
                pass
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(on_message)

        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.style = CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = self._wndproc
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = hinst
        wc.hIcon = 0
        wc.hCursor = 0
        wc.hbrBackground = 0
        wc.lpszMenuName = None
        wc.lpszClassName = self._class_name
        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            err = int(kernel32.GetLastError())
            if err not in (0, _ERROR_CLASS_ALREADY_EXISTS):
                _log("托盘：RegisterClass 失败（%s）" % err)
                return False

        hwnd = user32.CreateWindowExW(
            0, self._class_name, "HeShuHS Tray", 0,
            0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            _log("托盘：CreateWindowEx 失败")
            return False
        self._hwnd = hwnd

        # 系统默认应用图标（避免额外资源依赖）
        try:
            self._hicon = user32.LoadIconW(
                None, ctypes.cast(ctypes.c_void_p(IDI_APPLICATION),
                                  wt.LPCWSTR))
        except Exception:
            self._hicon = None
        return self._add_icon(api)

    def _add_icon(self, api):
        wt = api["wintypes"]
        user32 = api["user32"]
        NID = api["NOTIFYICONDATAW"]
        if not self._hwnd:
            return False
        nid = NID()
        nid.cbSize = api["ctypes"].sizeof(NID)
        nid.hWnd = self._hwnd
        nid.uID = self.icon_id
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        nid.hIcon = self._hicon or 0
        try:
            tip = self._tooltip or _tooltip_text()
            nid.szTip = str(tip)[:127]
        except Exception:
            nid.szTip = "HeShu HS"
        try:
            return bool(api["shell32"].Shell_NotifyIconW(
                NIM_ADD, api["ctypes"].byref(nid)))
        except Exception:
            return False

    def _remove_icon(self, api):
        NID = api["NOTIFYICONDATAW"]
        hwnd = self._hwnd
        if not hwnd:
            return
        nid = NID()
        nid.cbSize = api["ctypes"].sizeof(NID)
        nid.hWnd = hwnd
        nid.uID = self.icon_id
        try:
            api["shell32"].Shell_NotifyIconW(
                NIM_DELETE, api["ctypes"].byref(nid))
        except Exception:
            pass

    def _message_loop(self, api):
        wt = api["wintypes"]
        user32 = api["user32"]
        msg = wt.MSG()
        while not self._stopping.is_set():
            ret = user32.GetMessageW(api["ctypes"].byref(msg), None, 0, 0)
            if ret == 0 or ret == -1:
                break
            user32.TranslateMessage(api["ctypes"].byref(msg))
            user32.DispatchMessageW(api["ctypes"].byref(msg))

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def _on_tray_event(self, lparam):
        event = int(lparam or 0) & 0xFFFF
        if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
            self._show_menu()
        elif event in (WM_LBUTTONDBLCLK,):
            self._call_ui(self._action_open)
        elif event == WM_LBUTTONUP:
            # 单击只做轻微提示，避免误触打开窗口
            pass

    def _show_menu(self):
        api = _api()
        if not api:
            return
        ctypes = api["ctypes"]
        wt = api["wintypes"]
        user32 = api["user32"]
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            user32.AppendMenuW(hmenu, MF_STRING, ID_OPEN, _text("tray.open"))
            user32.AppendMenuW(hmenu, MF_STRING, ID_SCAN, _text("tray.scan"))
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, ID_EXIT, _text("tray.exit"))
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            hwnd = self._hwnd
            try:
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            flags = TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY
            cmd = user32.TrackPopupMenu(hmenu, flags, pt.x, pt.y, 0, hwnd, None)
            try:
                user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            except Exception:
                pass
            if cmd:
                self._on_command(int(cmd))
        finally:
            try:
                user32.DestroyMenu(hmenu)
            except Exception:
                pass

    def _on_command(self, cmd):
        if cmd == ID_OPEN:
            self._call_ui(self._action_open)
        elif cmd == ID_SCAN:
            self._call_ui(self._action_scan)
        elif cmd == ID_EXIT:
            self._call_ui(self._action_exit)

    def _call_ui(self, func):
        """把动作切回 Tk 主线程执行。"""
        root = getattr(self.app, "root", None)
        if root is not None:
            try:
                root.after(0, func)
                return True
            except Exception:
                pass
            return False
        try:
            func()
            return True
        except Exception:
            return False

    # ---- 具体动作（均为降级安全） ----

    def _action_open(self):
        app = self.app
        show = getattr(app, "show_window", None)
        if callable(show):
            try:
                show()
                return True
            except Exception:
                pass
        root = getattr(app, "root", None)
        if root is None:
            return False
        try:
            root.deiconify()
            root.lift()
            root.focus_force()
            return True
        except Exception:
            return False

    def _action_scan(self):
        app = self.app
        switch = getattr(app, "_switch_view", None)
        if callable(switch):
            try:
                switch("quick_scan")
                return True
            except Exception:
                pass
        return self._action_open()

    def _action_exit(self):
        app = self.app
        close = getattr(app, "_on_close", None)
        if callable(close):
            try:
                close()
                return True
            except Exception:
                pass
        root = getattr(app, "root", None)
        if root is None:
            return False
        try:
            root.destroy()
            return True
        except Exception:
            return False


# ----------------------------------------------------------------------
# 文案辅助（独立 import 时也不能失败）
# ----------------------------------------------------------------------

def _text(key):
    try:
        import hs_i18n
        return hs_i18n.t(key)
    except Exception:
        return {
            "tray.open": "打开主窗口",
            "tray.scan": "一键扫描",
            "tray.exit": "退出",
        }.get(key, key)


def _tooltip_text():
    return _text("tray.tooltip")


def run_for_test(seconds=0.2):
    """内部自检：创建再销毁托盘，返回是否创建成功（不供主控使用）。"""
    icon = TrayIcon(None)
    ok = icon.start()
    time.sleep(max(0.0, seconds))
    icon.stop()
    return ok
