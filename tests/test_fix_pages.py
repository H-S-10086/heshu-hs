# -*- coding: utf-8 -*-
"""页面层修复回归测试（D2 / D3 / D5 / D6 / v2 deeplink / 日志 / 加密向量）"""

import base64
import hashlib
import hmac
import os
import sys
import tkinter as tk
import unittest
from tkinter import ttk
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_crypto
import hs_log
import hs_netguard
import page_base
import page_link
import page_transfer
import qrcode_gen


class _Theme(object):
    BG = "#f0f4f8"
    CARD_BG = "#ffffff"
    PRIMARY = "#1890ff"
    PRIMARY_DARK = "#096dd9"
    ACCENT = "#52c41a"
    WARNING = "#faad14"
    DANGER = "#ff4d4f"
    PURPLE = "#722ed1"
    TEXT = "#262626"
    TEXT_LIGHT = "#8c8c8c"
    SIDEBAR = "#001529"
    SIDEBAR_ITEM = "#d9d9d9"
    SIDEBAR_HOVER = "#12263f"
    SIDEBAR_ACTIVE = "#1890ff"
    BORDER = "#e8e8e8"
    GHOST_BG = "#e6f7ff"


class FakeApp(object):
    """只提供页面构建需要的接口；run_async 同步执行便于断言。"""

    def __init__(self, root):
        self.root = root
        self.THEME = _Theme
        self.content = tk.Frame(root)
        self.messages = []
        self.answer = True

    def section_title(self, parent, title, desc=""):
        frame = tk.Frame(parent, bg=self.THEME.BG)
        frame.pack(fill=tk.X, padx=20, pady=(14, 8))
        tk.Label(frame, text=title, bg=self.THEME.BG,
                 fg=self.THEME.TEXT).pack(anchor=tk.W)
        return frame

    def card(self, parent, **kw):
        fill = kw.pop("fill", tk.X)
        padx = kw.pop("padx", 20)
        pady = kw.pop("pady", (0, 10))
        frame = tk.Frame(parent, bg=self.THEME.CARD_BG, bd=0,
                         highlightbackground=self.THEME.BORDER,
                         highlightthickness=1, **kw)
        frame.pack(fill=fill, padx=padx, pady=pady)
        return frame

    def button(self, parent, text, command, kind="primary", width=None):
        palette = {
            "primary": (self.THEME.PRIMARY, "white"),
            "success": (self.THEME.ACCENT, "white"),
            "danger": (self.THEME.DANGER, "white"),
            "warning": (self.THEME.WARNING, "white"),
            "ghost": (self.THEME.GHOST_BG, self.THEME.PRIMARY),
        }
        bg, fg = palette.get(kind, palette["primary"])
        return tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                         relief=tk.FLAT, font=("Microsoft YaHei", 9))

    def make_table(self, parent, columns, widths, headings=None, height=10):
        container = tk.Frame(parent, bg=self.THEME.BG)
        container.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(container, columns=list(columns), show="headings",
                            height=height)
        for i, col in enumerate(columns):
            tree.heading(col, text=(headings[i] if headings else col))
            tree.column(col, width=widths[i], anchor=tk.W)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        return tree, container

    def progress_row(self, parent):
        frame = tk.Frame(parent, bg=self.THEME.BG)
        frame.pack(fill=tk.X)
        bar = ttk.Progressbar(frame, mode="determinate")
        bar.pack(side=tk.LEFT, fill=tk.X, expand=True)
        label = tk.Label(frame, text="0%", bg=self.THEME.BG)
        label.pack(side=tk.LEFT)
        return bar, label

    def hint(self, parent, text, color=None):
        return tk.Label(parent, text=text, bg=self.THEME.BG,
                        fg=color or self.THEME.TEXT_LIGHT)

    def run_async(self, work, on_done=None, on_progress=None):
        try:
            result = work(on_progress or (lambda *_a: None))
        except Exception as e:
            result = {"_error": str(e)}
        if on_done:
            on_done(result)
        return result

    def _note(self, kind, title, msg):
        self.messages.append((kind, title, msg))

    def show_info(self, title, msg):
        self._note("info", title, msg)

    def show_error(self, title, msg):
        self._note("error", title, msg)

    def show_warning(self, title, msg):
        self._note("warn", title, msg)

    def ask_yes_no(self, title, msg):
        return self.answer

    def askyesno(self, title, msg):
        return self.answer

    def set_status(self, text):
        self._note("status", "", text)

    def format_size(self, value):
        return str(value)


class _GuiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
            cls.root.withdraw()
        except tk.TclError as e:
            raise unittest.SkipTest("no display available: %s" % e)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def setUp(self):
        self.app = FakeApp(self.root)
        self.parent = tk.Frame(self.root)
        self.parent.pack()

    def tearDown(self):
        try:
            self.parent.destroy()
        except Exception:
            pass
        try:
            self.app.content.destroy()
        except Exception:
            pass


class TestPageBuild(_GuiTestCase):
    """所有页面 build(app, parent) 都能无异常构建（page_startup 由其他代理负责）"""

    def _build(self, module_name):
        module = __import__(module_name)
        page = module.build(self.app, self.parent)
        self.assertIsNotNone(page)
        return page

    def test_build_transfer(self):
        self._build("page_transfer")

    def test_build_link(self):
        self._build("page_link")

    def test_build_shredder(self):
        self._build("page_shredder")

    def test_build_registry(self):
        self._build("page_registry")

    def test_build_popup(self):
        self._build("page_popup")

    def test_build_software(self):
        self._build("page_software")

    def test_build_diskmap(self):
        self._build("page_diskmap")

    def test_build_disktrend(self):
        self._build("page_disktrend")

    def test_build_drivers(self):
        self._build("page_drivers")

    def test_build_virtual(self):
        self._build("page_virtual")


class TestLifecycle(_GuiTestCase):
    def test_destroy_cancels_timers_and_guard_blocks_callback(self):
        page = page_transfer.TransferPage(self.app, self.parent)
        page._root_widgets = [self.parent]

        calls = []

        def job():
            calls.append("timer")

        page.after_register(self.root.after(1000, job))
        self.assertEqual(len(page._after_jobs), 1)

        guarded = page.guard(lambda: calls.append("callback"))
        guarded()
        self.assertEqual(calls, ["callback"])

        page._on_destroy(None)
        self.assertFalse(page.is_alive())
        self.assertEqual(page._after_jobs, set())
        guarded()
        self.assertEqual(calls, ["callback"], "销毁后守卫必须拦截回调")

    def test_on_hide_stops_only_hide_services(self):
        class Svc(object):
            def __init__(self):
                self.stopped = 0

            def stop(self):
                self.stopped += 1

        page = page_transfer.TransferPage(self.app, self.parent)
        hide_svc = page.service_register(Svc(), stop_on_hide=True)
        global_svc = page.service_register(Svc(), stop_on_hide=False)
        page.on_hide()
        self.assertEqual(hide_svc.stopped, 1)
        self.assertEqual(global_svc.stopped, 0)
        page.on_destroy()
        self.assertEqual(global_svc.stopped, 1)

    def test_page_destroy_bound_to_own_root(self):
        page = page_link.LinkPage(self.app, self.parent)
        child = tk.Frame(self.parent)
        child.pack()
        roots = page.bind_page_destroy([child])
        self.assertEqual(roots, [child])
        page.after_register(self.root.after(1000, lambda: None))
        child.destroy()
        self.assertFalse(page.is_alive())
        self.assertEqual(page._after_jobs, set())


class TestV2Deeplink(_GuiTestCase):
    REC = {
        "code": "123456",
        "token": "dG9rZW4",
        "key": "a2V5",
        "nonce": "bm9uY2U",
        "udp_secret": "c2VjcmV0",
    }

    def test_wifi_deeplink_uses_v2_parameters(self):
        expected = qrcode_gen.pairing_v2_deeplink(
            "192.168.1.5", 8080, "123456", "PC",
            self.REC["token"], self.REC["key"],
            self.REC["nonce"], self.REC["udp_secret"])
        got = page_transfer.TransferPage._pair_deeplink(
            "192.168.1.5", 8080, "123456", "PC", self.REC)
        self.assertEqual(got, expected)
        self.assertIn("v=2", got)
        self.assertIn("t=" + self.REC["token"], got)
        self.assertIn("k=" + self.REC["key"], got)

    def test_bt_deeplink_uses_v2_helper(self):
        info = {
            "mac": "00:11:22:33:44:55",
            "token": self.REC["token"],
            "name": "PC",
            "key": self.REC["key"],
            "nonce": self.REC["nonce"],
            "udp_secret": self.REC["udp_secret"],
        }
        expected = qrcode_gen.pairing_v2_bt_deeplink(
            info["mac"], info["token"], info["name"],
            info["key"], info["nonce"], info["udp_secret"])
        self.assertEqual(page_link.LinkPage._bt_deeplink(info), expected)

    def test_pin_display_and_legacy_warning(self):
        with mock.patch.object(hs_netguard, "get_pin", return_value="Abc12345"):
            with mock.patch.object(hs_netguard, "allow_legacy", return_value=False):
                page = page_transfer.TransferPage(self.app, self.parent)
                page.build()
                self.assertIn("免访问码", page.pin_label.cget("text"))
                self.assertEqual(page.legacy_label.cget("text"), "")

        with mock.patch.object(hs_netguard, "get_pin", return_value="Abc12345"):
            with mock.patch.object(hs_netguard, "allow_legacy", return_value=True):
                page2 = page_transfer.TransferPage(self.app, self.parent)
                page2.build()
                self.assertIn("兼容", page2.legacy_label.cget("text"))


class _SyncThread(object):
    """让后台线程在测试里同步执行，便于断言调用"""

    def __init__(self, target=None, args=(), daemon=False):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


class TestV2Services(_GuiTestCase):
    def test_upnp_lease_enabled_and_stopped(self):
        page = page_transfer.TransferPage(self.app, self.parent)
        page.build()
        page.pin_var.set("12345678")
        started = []

        class FakeLease(object):
            def __init__(self, port, lease_seconds=3600):
                started.append((port, lease_seconds))

            def start(self):
                return True, {"local_ip": "192.168.1.5", "public_ip": ""}

            def stop(self):
                started.append(("stop",))

        with mock.patch.object(page_transfer.upnp_nat, "set_enabled") as enabled:
            with mock.patch.object(page_transfer.upnp_nat, "LeaseManager", FakeLease):
                page.auto_map_port()
                self.assertTrue(enabled.called)
                self.assertEqual(enabled.call_args[0], (True,))
                self.assertEqual(started and started[0][1], 3600)

                with mock.patch.object(page_transfer.threading, "Thread", _SyncThread):
                    page._stop_upnp()
                self.assertIn(("stop",), started)
                self.assertEqual(enabled.call_args[0], (False,))

    def test_mic_request_confirmed_with_secondary_dialog(self):
        page = page_transfer.TransferPage(self.app, self.parent)
        page.app.answer = True
        link = mock.Mock()
        link.confirm_mic.return_value = (True, "ok")
        link.mic_status.return_value = {"needs_confirmation": True}
        with mock.patch.object(page, "_try_link", return_value=link):
            page._on_link_event("mic_request", {
                "requestId": "mic-1", "device": "测试手机"})
        link.confirm_mic.assert_called_once_with("mic-1", True)
        link.confirm_stereo_mix_route.assert_called_once_with(True)


class TestLogsAndCrypto(unittest.TestCase):
    def test_redact_token_pin_and_path(self):
        text = ("token=ABCDEFGHIJKLMNOPQRST pin=12345678 "
                r"C:\\Users\\Alice\\secret\\file.txt")
        redacted = hs_log.redact(text)
        self.assertNotIn("ABCDEFGHIJKLMNOPQRST", redacted)
        self.assertNotIn("12345678", redacted)
        self.assertIn("ABCDEFGH...MNOPQRST", redacted)

    def test_export_log_creates_file(self):
        import tempfile
        hs_log.setup()
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out.log")
            self.assertEqual(hs_log.export_log(dest), dest)
            self.assertTrue(os.path.isfile(dest))

    def test_hscrypto_vector_constants(self):
        # 规范 2.1/2.2 的固定向量：密钥/nonce/明文/seq 全部写死，
        # 用独立的 HMAC 计算期望密文，避免实现自证。
        key = bytes(range(32))
        nonce = bytes(range(16))
        plain = b"HS-V2-TEST-VECTOR"
        seq = 1

        blocks = []
        for i in range((len(plain) + 31) // 32):
            msg = (b"HS-ENC|" + nonce + seq.to_bytes(8, "big")
                   + i.to_bytes(4, "big"))
            blocks.append(hmac.new(key, msg, hashlib.sha256).digest())
        cipher = bytes(a ^ b for a, b in zip(plain, b"".join(blocks)))
        tag = hmac.new(
            key, b"HS-MAC|" + nonce + seq.to_bytes(8, "big") + cipher,
            hashlib.sha256).digest()[:16]
        expected = base64.urlsafe_b64encode(
            seq.to_bytes(8, "big") + cipher + tag).decode("ascii").rstrip("=")

        box = hs_crypto.HsCrypto(key, nonce)
        got = box.seal(plain, seq=seq)
        self.assertEqual(got.decode("ascii"), expected)
        self.assertEqual(box.open(got, expected_seq=seq), plain)


if __name__ == "__main__":
    unittest.main(verbosity=2)
