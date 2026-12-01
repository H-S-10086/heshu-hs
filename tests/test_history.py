# -*- coding: utf-8 -*-
"""会话历史持久化与导航整合测试"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {k: os.environ.get(k) for k in ("USERPROFILE", "LOCALAPPDATA")}
        os.environ["USERPROFILE"] = self.tmp.name
        os.environ["LOCALAPPDATA"] = self.tmp.name
        self.engines = []

    def tearDown(self):
        for e in self.engines:
            try:
                if e.history and e.history.conn:
                    e.history.conn.close()
            except Exception:
                pass
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _engine(self):
        from file_transfer import TransferEngine
        e = TransferEngine(save_dir=self.tmp.name)
        self.engines.append(e)
        return e

    def test_messages_survive_restart(self):
        e1 = self._engine()
        e1.record_received_text({"text": "手机消息", "time": "11-29 10:00:00",
                                 "ts": 100.0, "device": "Pixel"})
        e1.add_outgoing_text("电脑回复")
        e1.record_sent_file("a.txt", 12, os.path.join(self.tmp.name, "a.txt"))
        e2 = self._engine()
        msgs = e2.get_messages(limit=100)
        texts = [m.get("text") for m in msgs if m.get("kind") == "text"]
        names = [m.get("name") for m in msgs if m.get("kind") == "file"]
        self.assertIn("手机消息", texts)
        self.assertIn("电脑回复", texts)
        self.assertIn("a.txt", names)
        self.assertTrue(any(m.get("device") == "Pixel" for m in msgs))

    def test_browser_only_sees_sent_content(self):
        """浏览器扫码页只应看到电脑主动发出的文件和文字"""
        e = self._engine()
        sent = os.path.join(self.tmp.name, "sent.txt")
        other = os.path.join(self.tmp.name, "other.txt")
        with open(sent, "wb") as f:
            f.write(b"abc")
        with open(other, "wb") as f:
            f.write(b"xyz")
        e.record_sent_file("sent.txt", 3, sent)
        e.record_received_text({"text": "手机发来的", "time": "10:00:00",
                                 "ts": 1.0, "device": "Pixel"})
        e.add_outgoing_text("电脑发出的")
        self.assertEqual([i["name"] for i in e.list_sent_files()], ["sent.txt"])
        self.assertTrue(e.is_sent_file("sent.txt"))
        self.assertFalse(e.is_sent_file("other.txt"))
        self.assertEqual([t["text"] for t in e.get_outgoing_texts()],
                         ["电脑发出的"])


class NavConsolidationTest(unittest.TestCase):
    def test_merged_navigation(self):
        import main
        keys = []
        for _group, items in main.NAV_GROUPS:
            keys.extend(k for _label, k in items)
        for old in ("c_slim", "deep_reclaim", "app_rules", "syscache",
                    "wechat", "qq", "page:page_registry", "page:page_palette"):
            self.assertNotIn(old, keys, old)
        for new in ("c_clean", "deep_clean", "cache_clean", "targeted"):
            self.assertIn(new, keys, new)


if __name__ == "__main__":
    unittest.main()
