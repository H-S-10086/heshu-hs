# -*- coding: utf-8 -*-
"""连续体验（hs_clipboard / hs_notify / 协议增量 / page_continuity）测试。

覆盖：
  * ClipboardHistory：增删、环形淘汰、置顶保留、脱敏、搜索、导出、远端合并
  * NotificationCenter：保留期、条数上限、已读、回复帧
  * link_service 消息分支：device_hello / clipboard / clipboard_history /
    clipboard_pin / notification / notification_reply / capability_update
    （全部用假 session，不启网络、不碰真实用户目录）
  * page_continuity 构建冒烟与关键动作

所有状态目录重定向到 tempfile；页面用例在无显示环境自动 skip。
"""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_clipboard
import hs_notify
import hs_trust

_ENV_KEYS = ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PROGRAMDATA",
             "ALLUSERSPROFILE")


class TempHomeCase(unittest.TestCase):
    """把状态目录整体搬到 tempfile，避免污染真实用户目录。"""

    def setUp(self):
        # TEMP/TMP 会被指到该临时目录；外部工具（如 PowerShell）可能在目录里
        # 留下短暂占用的 __PSScriptPolicyTest_*.ps1，cleanup 不应因此让测试失败。
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = self._tmp.name
        self._old_env = {key: os.environ.get(key) for key in _ENV_KEYS}
        for key in ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP"):
            os.environ[key] = self.home
        os.environ["PROGRAMDATA"] = self.path("programdata")
        os.environ.pop("ALLUSERSPROFILE", None)

    def tearDown(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def path(self, *parts):
        return os.path.join(self.home, *parts)

    def new_history(self, **kw):
        return hs_clipboard.ClipboardHistory(path=self.path("clip.json"), **kw)

    def new_center(self, **kw):
        return hs_notify.NotificationCenter(path=self.path("notify.json"), **kw)


# ===========================================================================
# ClipboardHistory
# ===========================================================================

class ClipboardHistoryTest(TempHomeCase):
    def test_add_and_list_newest_first(self):
        store = self.new_history()
        store.add("第一条", "pc")
        store.add("第二条", "phone", "Pixel")
        rows = store.list(10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "第二条")
        self.assertEqual(rows[0]["direction"], "phone")
        self.assertEqual(rows[0]["device"], "Pixel")
        self.assertEqual(rows[1]["direction"], "pc")
        for key in ("id", "time", "preview", "text_hash", "pinned"):
            self.assertIn(key, rows[0])

    def test_blank_text_ignored(self):
        store = self.new_history()
        self.assertEqual(store.add("   ", "pc"), {})
        self.assertEqual(store.stats()["count"], 0)

    def test_dedupe_same_text_within_window(self):
        store = self.new_history()
        first = store.add("同一条内容", "phone")
        time.sleep(0.01)
        again = store.add("同一条内容", "phone")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(store.stats()["count"], 1)
        store.add("同一条内容", "pc")      # 方向不同：新增
        self.assertEqual(store.stats()["count"], 2)

    def test_mask_sensitive_patterns(self):
        masked, hit = hs_clipboard.mask_sensitive("token=abcd1234efgh")
        self.assertTrue(hit)
        self.assertIn("****", masked)
        self.assertNotIn("abcd1234efgh", masked)
        self.assertIn("****", hs_clipboard.mask_sensitive("api_key: sk-live-9f8e7d")[0])
        self.assertIn("****", hs_clipboard.mask_sensitive("PIN：889900")[0])
        self.assertIn("****", hs_clipboard.mask_sensitive("验证码 123456")[0])
        plain = "今天下午三点开会，记得带上资料"
        self.assertEqual(hs_clipboard.mask_sensitive(plain)[0], plain)
        self.assertFalse(hs_clipboard.mask_sensitive(plain)[1])

    def test_add_masks_stored_text_and_preview(self):
        store = self.new_history()
        row = store.add("登录 token=abcdef123456 请勿外传", "phone")
        self.assertTrue(row["masked"])
        self.assertNotIn("abcdef123456", row["text"])
        self.assertNotIn("abcdef123456", store.list(1)[0]["preview"])

    def test_max_items_evicts_oldest_unpinned(self):
        store = self.new_history(max_items=3)
        for index in range(5):
            store.add("内容-%d" % index, "pc")
            time.sleep(0.005)
        rows = store.list(10)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["text"] for r in rows],
                         ["内容-4", "内容-3", "内容-2"])

    def test_pinned_survives_eviction(self):
        store = self.new_history(max_items=3)
        oldest = store.add("要保住的内容", "pc")
        store.pin(oldest["id"])
        for index in range(4):
            store.add("新内容-%d" % index, "pc")
            time.sleep(0.005)
        texts = [r["text"] for r in store.list(10)]
        self.assertEqual(len(texts), 3)
        self.assertIn("要保住的内容", texts)

    def test_max_bytes_evicts(self):
        store = self.new_history(max_items=50, max_bytes=900)
        for index in range(8):
            store.add(("长内容%d-" % index) + "x" * 120, "pc")
            time.sleep(0.005)
        stats = store.stats()
        self.assertLessEqual(stats["bytes"], 900 + 200)
        self.assertLess(stats["count"], 8)

    def test_search_matches_text_and_device(self):
        store = self.new_history()
        store.add("发票号 A12345", "phone", "Pixel")
        store.add("会议纪要", "pc")
        self.assertEqual(len(store.search("发票")), 1)
        self.assertEqual(len(store.search("pixel")), 1)
        self.assertEqual(len(store.search("不存在的词")), 0)
        self.assertEqual(len(store.search("")), 2)

    def test_export_and_reload_persistence(self):
        store = self.new_history()
        store.add("持久化内容", "phone", "Pixel")
        dest = self.path("out", "clip.json")
        written = store.export(dest)
        self.assertTrue(os.path.isfile(written))
        with open(written, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["items"][0]["text"], "持久化内容")
        again = self.new_history()
        self.assertEqual(again.list(5)[0]["text"], "持久化内容")
        self.assertEqual(again.list(5)[0]["device"], "Pixel")

    def test_clear_keep_pinned(self):
        store = self.new_history()
        keep = store.add("保留", "pc")
        store.pin(keep["id"])
        store.add("删除", "pc")
        removed = store.clear(keep_pinned=True)
        self.assertEqual(removed, 1)
        self.assertEqual([r["text"] for r in store.list(5)], ["保留"])
        self.assertEqual(store.clear(), 1)
        self.assertEqual(store.list(5), [])

    def test_merge_remote_dedupes(self):
        store = self.new_history()
        now = time.time()
        items = [{"text": "远端内容", "time": now, "direction": "phone",
                  "device": "Pixel"}]
        self.assertEqual(store.merge_remote(items), 1)
        self.assertEqual(store.merge_remote(items), 0)
        row = store.list(5)[0]
        self.assertEqual(row["direction"], "phone")
        self.assertEqual(row["text"], "远端内容")

    def test_sync_payload_shape(self):
        store = self.new_history()
        store.add("同步内容", "phone", "Pixel")
        payload = store.sync_payload(10)
        self.assertEqual(payload["type"], "clipboard_history")
        self.assertEqual(payload["count"], 1)
        self.assertGreater(payload["since"], 0)
        self.assertIn("text", payload["items"][0])

    def test_corrupt_file_recovers_empty(self):
        path = self.path("clip.json")
        with open(path, "wb") as handle:
            handle.write(b"{broken")
        store = hs_clipboard.ClipboardHistory(path=path)
        self.assertEqual(store.stats()["count"], 0)
        store.add("恢复后写入", "pc")
        self.assertEqual(store.stats()["count"], 1)


# ===========================================================================
# NotificationCenter
# ===========================================================================

class NotificationCenterTest(TempHomeCase):
    def test_add_and_list_unread(self):
        center = self.new_center()
        first = center.add({"app": "微信", "title": "张三",
                            "text": "在吗", "device": "Pixel"})
        center.add({"app": "短信", "title": "10086", "text": "余额提醒"})
        self.assertTrue(first["id"])
        rows = center.list(10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "10086")
        self.assertEqual(center.unread_count(), 2)
        self.assertEqual(len(center.list(10, unread_only=True)), 2)

    def test_notification_masks_sensitive(self):
        center = self.new_center()
        row = center.add({"app": "短信", "title": "银行",
                          "text": "您的验证码 654321，请勿泄露"})
        self.assertNotIn("654321", row["text"])
        self.assertTrue(row["masked"])

    def test_empty_payload_ignored(self):
        center = self.new_center()
        self.assertEqual(center.add({}), {})
        self.assertEqual(center.add(None), {})
        self.assertEqual(center.stats()["count"], 0)

    def test_retention_prunes_old(self):
        center = self.new_center(retention_days=7)
        old = time.time() - 9 * 86400
        center.add({"app": "旧应用", "title": "旧", "text": "旧通知", "ts": old})
        center.add({"app": "新应用", "title": "新", "text": "新通知"})
        rows = center.list(10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["app"], "新应用")

    def test_limit_prunes_read_before_unread(self):
        center = self.new_center(limit=3)
        first = center.add({"app": "A", "title": "1", "text": "第一条"})
        time.sleep(0.005)
        center.add({"app": "B", "title": "2", "text": "第二条"})
        time.sleep(0.005)
        center.add({"app": "C", "title": "3", "text": "第三条"})
        center.mark_read([first["id"]])
        time.sleep(0.005)
        center.add({"app": "D", "title": "4", "text": "第四条"})
        titles = [r["app"] for r in center.list(10)]
        self.assertEqual(len(titles), 3)
        self.assertNotIn("A", titles)
        self.assertIn("D", titles)

    def test_mark_read_and_clear(self):
        center = self.new_center()
        one = center.add({"app": "A", "title": "1", "text": "内容一"})
        center.add({"app": "B", "title": "2", "text": "内容二"})
        self.assertEqual(center.mark_read([one["id"]]), 1)
        self.assertEqual(center.unread_count(), 1)
        self.assertEqual(center.mark_all_read(), 1)
        self.assertEqual(center.unread_count(), 0)
        self.assertEqual(center.clear(), 2)
        self.assertEqual(center.list(10), [])

    def test_build_reply_and_mark_replied(self):
        center = self.new_center()
        row = center.add({"notificationId": "n-100", "app": "微信",
                          "title": "张三", "text": "晚上一起吃饭？"})
        payload = center.build_reply(row["id"], "好的，七点见")
        self.assertEqual(payload["type"], "notification_reply")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["notificationId"], "n-100")
        self.assertEqual(payload["text"], "好的，七点见")
        stored = center.get(row["id"])
        self.assertTrue(stored["replied"])
        self.assertTrue(stored["read"])
        self.assertEqual(stored["reply"], "好的，七点见")

    def test_build_reply_requires_id_and_text(self):
        center = self.new_center()
        self.assertFalse(center.build_reply("", "内容")["ok"])
        row = center.add({"app": "A", "title": "1", "text": "内容"})
        self.assertFalse(center.build_reply(row["id"], "  ")["ok"])

    def test_reply_preview_masked(self):
        center = self.new_center()
        row = center.add({"app": "A", "title": "1", "text": "内容"})
        payload = center.build_reply(row["id"], "我的 token=secret123456")
        self.assertIn("secret123456", payload["text"])   # 发出去的是原文
        self.assertNotIn("secret123456", center.get(row["id"])["reply"])

    def test_persistence_roundtrip(self):
        center = self.new_center()
        center.add({"app": "微信", "title": "张三", "text": "落盘内容"})
        again = self.new_center()
        rows = again.list(5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "落盘内容")


# ===========================================================================
# link_service 消息分支
# ===========================================================================

class FakeSession(object):
    """最小 WS 会话替身：只记录 send_json 的载荷。"""

    def __init__(self, device="Pixel", device_id=""):
        self.meta = {"device": device, "token": "tok-test"}
        if device_id:
            self.meta["device_id"] = device_id
        self.sent = []
        self.closed = False
        self.client_addr = ("192.168.1.9", 5000)

    def send_json(self, obj):
        self.sent.append(obj)
        return True

    def types(self):
        return [m.get("type") for m in self.sent]

    def last(self, mtype):
        for item in reversed(self.sent):
            if item.get("type") == mtype:
                return item
        return None


class LinkServiceMessageTest(TempHomeCase):
    """不启网络：直接调用 _handle_message，验证新增协议分支。"""

    def setUp(self):
        TempHomeCase.setUp(self)
        try:
            import link_service
        except Exception as exc:      # pragma: no cover - 非 Windows
            raise unittest.SkipTest("链路服务需要 Windows 环境：%s" % exc)
        self.link_service = link_service
        self.link = link_service.LinkService()
        self.link.mic = None
        self.history = hs_clipboard.ClipboardHistory(
            path=self.path("clip.json"))
        self.center = hs_notify.NotificationCenter(
            path=self.path("notify.json"))
        self.link._clipboard_history = self.history
        self.link._notification_center = self.center
        self.trust = hs_trust.TrustStore(path=self.path("trust.json"))
        self.link.trust_store = self.trust
        self.link._trust_ready = True
        self._patcher = mock.patch.object(link_service, "set_clipboard_text",
                                          lambda text: True)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        TempHomeCase.tearDown(self)

    def _bind(self, device_id="device-raw-1", permissions=None):
        record = self.trust.bind("tok-test", device_id, "Pixel", "192.168.1.9",
                                 permissions=permissions)
        return record["device_id"]

    def test_device_hello_binds_and_replies_capabilities(self):
        session = FakeSession()
        self.link._handle_message({
            "type": "device_hello", "deviceId": "11111111111111111111111111111111",
            "name": "Pixel 8", "platform": "android", "version": "3.0.0",
        }, session)
        self.assertTrue(session.meta.get("device_id"))
        self.assertEqual(len(session.meta["device_id"]), 32)
        self.assertEqual(self.trust.count(), 1)
        ack = session.last("capability_update")
        self.assertIsNotNone(ack)
        self.assertEqual(ack["deviceId"], session.meta["device_id"])
        self.assertIn("permissions", ack)

    def test_device_hello_records_permissions(self):
        session = FakeSession()
        self.link._handle_message({
            "type": "device_hello", "deviceId": "22222222222222222222222222222222",
            "name": "Pixel", "platform": "android", "version": "3.0.0",
            "permissions": {"clipboard": True, "mic": True},
        }, session)
        device_id = session.meta["device_id"]
        self.assertTrue(self.trust.is_allowed(device_id, "mic"))
        self.assertEqual(self.link.device_permissions(device_id)["mic"], True)

    def test_clipboard_message_records_history(self):
        device_id = self._bind()
        session = FakeSession(device_id=device_id)
        # 剪贴板同步默认关闭（隐私默认值）；记录历史需显式开启
        self.link.clipboard_sync_enabled = True
        self.link._handle_message({"type": "clipboard", "text": "来自手机"},
                                  session)
        rows = self.history.list(5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "来自手机")
        self.assertEqual(rows[0]["direction"], "phone")

    def test_clipboard_denied_when_permission_off(self):
        device_id = self._bind(permissions={"clipboard": False})
        session = FakeSession(device_id=device_id)
        self.link._handle_message({"type": "clipboard", "text": "不该入库"},
                                  session)
        self.assertEqual(self.history.list(5), [])
        ack = session.last("capability_update")
        self.assertIsNotNone(ack)
        self.assertIn("clipboard", ack["denied"])

    def test_clipboard_history_request_returns_items(self):
        self.history.add("历史一", "pc")
        self.history.add("历史二", "phone", "Pixel")
        session = FakeSession()
        self.link._handle_message({"type": "clipboard_history", "limit": 5},
                                  session)
        payload = session.last("clipboard_history")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(len(payload["items"]), 2)

    def test_clipboard_history_since_filter(self):
        old = self.history.add("旧内容", "pc")
        time.sleep(0.02)
        newer = self.history.add("新内容", "pc")
        session = FakeSession()
        self.link._handle_message({
            "type": "clipboard_history", "limit": 10,
            "since": old["time"] + 0.001,
        }, session)
        payload = session.last("clipboard_history")
        texts = [i["text"] for i in payload["items"]]
        self.assertEqual(texts, [newer["text"]])

    def test_clipboard_history_merges_incoming(self):
        session = FakeSession()
        self.link._handle_message({
            "type": "clipboard_history",
            "items": [{"text": "手机历史", "time": time.time(),
                       "direction": "phone", "device": "Pixel"}],
        }, session)
        texts = [r["text"] for r in self.history.list(5)]
        self.assertIn("手机历史", texts)

    def test_clipboard_pin_message(self):
        row = self.history.add("要置顶", "pc")
        session = FakeSession()
        self.link._handle_message({"type": "clipboard_pin", "id": row["id"]},
                                  session)
        self.assertTrue(self.history.get(row["id"])["pinned"])
        self.assertTrue(session.last("clipboard_pin")["ok"])

    def test_notification_message_records_center(self):
        session = FakeSession()
        self.link._handle_message({
            "type": "notification", "app": "微信", "title": "张三",
            "text": "晚上一起吃饭？", "ts": int(time.time()),
        }, session)
        rows = self.center.list(5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["app"], "微信")
        self.assertEqual(len(self.link.notifications), 1)

    def test_notification_reply_inbound_marks_replied(self):
        row = self.center.add({"notificationId": "n-1", "app": "微信",
                               "title": "张三", "text": "在吗"})
        session = FakeSession()
        self.link._handle_message({
            "type": "notification_reply", "notificationId": "n-1",
            "text": "在的",
        }, session)
        self.assertTrue(self.center.get(row["id"])["replied"])

    def test_capability_update_sets_permissions(self):
        device_id = self._bind()
        session = FakeSession(device_id=device_id)
        self.link._handle_message({
            "type": "capability_update",
            "permissions": {"mic": True, "clipboard": True},
        }, session)
        self.assertTrue(self.trust.is_allowed(device_id, "mic"))

    def test_send_notification_reply_broadcasts(self):
        row = self.center.add({"notificationId": "n-9", "app": "微信",
                               "title": "张三", "text": "在吗"})
        session = FakeSession()
        self.link.hub.add(session)
        ok, message = self.link.send_notification_reply(row["id"], "在路上")
        self.assertTrue(ok, message)
        payload = session.last("notification_reply")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["notificationId"], "n-9")
        self.assertEqual(payload["text"], "在路上")

    def test_send_notification_reply_without_device(self):
        row = self.center.add({"app": "微信", "title": "张三", "text": "在吗"})
        ok, message = self.link.send_notification_reply(row["id"], "收到")
        self.assertFalse(ok)
        self.assertTrue(message)

    def test_unknown_message_ignored(self):
        session = FakeSession()
        self.assertIsNone(self.link._handle_message({"type": "mystery"}, session))
        self.assertEqual(session.sent, [])

    def test_check_token_rejects_device_mismatch(self):
        rec = self.link.issue_pairing_v2("Pixel", "192.168.1.9")
        token = rec["token"]
        bound = self.link.bind_device(token, "device-raw-3", name="Pixel",
                                      ip="192.168.1.9")
        self.assertTrue(bound)
        self.assertTrue(self.link.pairing.check_token(
            token, ip="192.168.1.9", device_id=bound))
        self.assertFalse(self.link.pairing.check_token(
            token, ip="192.168.1.9", device_id="f" * 32))
        # 不带设备头的旧客户端保持兼容
        self.assertTrue(self.link.pairing.check_token(token, ip="192.168.1.9"))

    def test_bind_device_refuses_rebinding(self):
        rec = self.link.issue_pairing_v2("Pixel", "192.168.1.9")
        token = rec["token"]
        first = self.link.bind_device(token, "device-raw-4", name="Pixel")
        self.assertTrue(first)
        # 已绑定其它设备：拒绝改写，也不把新设备写进信任库
        self.assertEqual(self.link.bind_device(token, "device-raw-5", name="Other"), "")
        self.assertEqual(self.link.pairing.device_bound_to(token), first)
        self.assertEqual(self.link._trust().count(), 1)


# ===========================================================================
# page_continuity 冒烟
# ===========================================================================

class FakeLink(object):
    def __init__(self):
        self.connected_clients = [{"device_id": "a" * 32, "device": "Pixel"}]
        self.pushed = ""
        self.replied = ()

    def device_permissions(self, device_id):
        return {"files": True, "clipboard": True, "notifications": True,
                "mic": False, "remote": True}

    def device_allowed(self, device_id, capability):
        return True

    def push_clipboard_to_phones(self, text):
        self.pushed = text
        return True, "已推送到 1 台设备"

    def send_notification_reply(self, notification_id, text):
        self.replied = (notification_id, text)
        return True, "已发送到 1 台设备"


class PageGuiCase(TempHomeCase):
    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
            from tkinter import ttk
        except Exception as exc:      # pragma: no cover
            raise unittest.SkipTest("tkinter 不可用：%s" % exc)
        try:
            cls.root = tk.Tk()
        except Exception as exc:      # pragma: no cover
            raise unittest.SkipTest("无显示环境：%s" % exc)
        cls.root.withdraw()
        cls.tk = tk
        cls.ttk = ttk

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def setUp(self):
        TempHomeCase.setUp(self)
        self.messages = []
        self.answer = False
        self.switched = []
        self.frame = self.tk.Frame(self.root)
        self.frame.pack()
        self.page = None
        self._patcher = mock.patch(
            "link_service.set_clipboard_text", lambda text: True)
        self._patcher.start()
        self.app = self._fake_app()

    def tearDown(self):
        self._patcher.stop()
        if self.page is not None:
            try:
                self.page.on_destroy()
            except Exception:
                pass
        try:
            self.frame.destroy()
        except Exception:
            pass
        TempHomeCase.tearDown(self)

    def _fake_app(self):
        tk, ttk, outer = self.tk, self.ttk, self
        theme = __import__("app_constants").Theme

        class FakeApp(object):
            THEME = theme

            def __init__(self):
                self.root = outer.root
                self.status = ""

            def section_title(self, parent, title, desc=""):
                frame = tk.Frame(parent, bg=theme.BG)
                frame.pack(fill="x")
                tk.Label(frame, text=title, bg=theme.BG).pack(anchor="w")
                return frame

            def card(self, parent, **kw):
                frame = tk.Frame(parent, bg=theme.CARD_BG)
                frame.pack(fill="x")
                return frame

            def button(self, parent, text, command, kind="primary", width=None):
                return tk.Button(parent, text=text, command=command)

            def make_table(self, parent, columns, widths, headings=None,
                           height=10):
                holder = tk.Frame(parent)
                holder.pack(fill="both", expand=True)
                tree = ttk.Treeview(holder, columns=list(columns),
                                    show="headings", height=height)
                for index, column in enumerate(columns):
                    tree.heading(column, text=(headings or columns)[index])
                tree.pack(fill="both", expand=True)
                return tree, holder

            def hint(self, parent, text, color=None):
                label = tk.Label(parent, text=text)
                label.pack(anchor="w")
                return label

            def set_status(self, text):
                self.status = text

            def show_info(self, title, msg):
                outer.messages.append(("info", title, msg))

            def show_warning(self, title, msg):
                outer.messages.append(("warn", title, msg))

            def show_error(self, title, msg):
                outer.messages.append(("error", title, msg))

            def ask_yes_no(self, title, msg):
                return outer.answer

            askyesno = ask_yes_no

            def _switch_view(self, key):
                outer.switched.append(key)
                return True

        return FakeApp()

    def _build(self, history=None, notifications=None, link=None):
        import page_continuity
        page = page_continuity.ContinuityPage(
            self.app, self.frame,
            history=history if history is not None else self.new_history(),
            notifications=(notifications if notifications is not None
                           else self.new_center()),
            link=link)
        page.build()
        self.page = page
        return page

    # ---------- 构建 / 空态 ----------

    def test_build_three_tabs(self):
        page = self._build()
        titles = [page.notebook.tab(tab, "text") for tab in page.notebook.tabs()]
        self.assertEqual(len(titles), 3)
        self.assertIn("剪贴板历史", titles)
        self.assertIn("通知中心", titles)
        self.assertIn("设备能力", titles)

    def test_empty_state_labels(self):
        page = self._build()
        self.assertEqual(page.cb_empty.winfo_manager(), "pack")
        self.assertEqual(page.nt_empty.winfo_manager(), "pack")
        self.assertEqual(page.cap_empty.winfo_manager(), "pack")
        self.assertIn("0 条", page.cb_summary.cget("text"))

    def test_lists_clipboard_and_notifications(self):
        history = self.new_history()
        history.add("今天要交的报告", "phone", "Pixel")
        center = self.new_center()
        center.add({"app": "微信", "title": "张三", "text": "在吗"})
        page = self._build(history=history, notifications=center)
        self.assertEqual(len(page.clipboard_tree.get_children()), 1)
        self.assertEqual(len(page.notify_tree.get_children()), 1)
        self.assertEqual(page.cb_empty.winfo_manager(), "")
        values = page.clipboard_tree.item(
            page.clipboard_tree.get_children()[0], "values")
        self.assertEqual(values[1], "手机→电脑")
        self.assertEqual(values[2], "Pixel")

    # ---------- 剪贴板动作 ----------

    def test_pin_selected_updates_store(self):
        history = self.new_history()
        row = history.add("置顶我", "pc")
        page = self._build(history=history)
        page.clipboard_tree.selection_set(page.clipboard_tree.get_children()[0])
        self.assertTrue(page.pin_selected())
        self.assertTrue(history.get(row["id"])["pinned"])
        page.clipboard_tree.selection_set(page.clipboard_tree.get_children()[0])
        self.assertTrue(page.pin_selected())
        self.assertFalse(history.get(row["id"])["pinned"])

    def test_copy_selected_puts_text(self):
        history = self.new_history()
        history.add("复制内容", "pc")
        page = self._build(history=history)
        page.clipboard_tree.selection_set(page.clipboard_tree.get_children()[0])
        self.assertTrue(page.copy_selected())
        self.assertIn("已复制", self.app.status)

    def test_clear_clipboard_confirms_and_keeps_pinned(self):
        history = self.new_history()
        keep = history.add("保留", "pc")
        history.pin(keep["id"])
        history.add("删除", "pc")
        page = self._build(history=history)
        self.answer = True          # 保留置顶
        removed = page.clear_clipboard()
        self.assertEqual(removed, 1)
        self.assertEqual([r["text"] for r in history.list(5)], ["保留"])

    def test_sync_to_phone_calls_link(self):
        history = self.new_history()
        history.add("同步我", "pc")
        link = FakeLink()
        page = self._build(history=history, link=link)
        page.clipboard_tree.selection_set(page.clipboard_tree.get_children()[0])
        self.assertTrue(page.sync_to_phone())
        self.assertEqual(link.pushed, "同步我")

    # ---------- 通知动作 ----------

    def test_mark_and_clear_notifications(self):
        center = self.new_center()
        center.add({"app": "微信", "title": "张三", "text": "在吗"})
        page = self._build(notifications=center)
        self.assertEqual(page.mark_all_read(), 1)
        self.assertEqual(center.unread_count(), 0)
        self.answer = True
        self.assertEqual(page.clear_notifications(), 1)
        self.assertEqual(center.list(5), [])

    def test_send_reply_with_link(self):
        center = self.new_center()
        row = center.add({"notificationId": "n-7", "app": "微信",
                          "title": "张三", "text": "在吗"})
        link = FakeLink()
        page = self._build(notifications=center, link=link)
        page.notify_tree.selection_set(page.notify_tree.get_children()[0])
        page.reply_var.set("在的")
        self.assertTrue(page.send_reply())
        self.assertEqual(link.replied[0], row["id"])
        self.assertEqual(link.replied[1], "在的")
        self.assertEqual(page.reply_var.get(), "")

    def test_send_reply_without_link_falls_back(self):
        center = self.new_center()
        center.add({"app": "微信", "title": "张三", "text": "在吗"})
        page = self._build(notifications=center, link=None)
        page.notify_tree.selection_set(page.notify_tree.get_children()[0])
        page.reply_var.set("手动回复")
        self.assertFalse(page.send_reply())
        self.assertTrue(any(kind == "warn" for kind, _t, _m in self.messages))

    def test_send_reply_requires_selection(self):
        page = self._build()
        page.reply_var.set("没有选中任何通知")
        self.assertFalse(page.send_reply())
        self.assertTrue(any("未选择" in title for _k, title, _m in self.messages))

    # ---------- 设备能力 ----------

    def test_capabilities_with_device(self):
        page = self._build(link=FakeLink())
        self.assertEqual(len(page.cap_rows), 5)
        self.assertEqual(page.cap_empty.winfo_manager(), "")
        states = dict((r["key"], r["state"]) for r in page.cap_rows)
        self.assertEqual(states["files"], "允许")
        self.assertEqual(states["mic"], "未授予")
        self.assertIn("只读", page.cap_summary.cget("text"))

    def test_open_devices_page_navigates(self):
        page = self._build()
        self.assertTrue(page.open_devices_page())
        self.assertEqual(self.switched, ["page:page_devices"])


if __name__ == "__main__":
    unittest.main()
