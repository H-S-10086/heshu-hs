# -*- coding: utf-8 -*-
"""功能模块回归测试（纯逻辑部分任意平台可跑；落地后先跑这个）"""
import os, sys, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import hs_cleancore as cc


class CoreTest(unittest.TestCase):
    def test_classify(self):
        e = OSError("x"); e.winerror = 32
        self.assertEqual(cc.classify_error(e)[0], "locked")
        e = OSError("x"); e.winerror = 5
        self.assertEqual(cc.classify_error(e)[0], "denied")
        self.assertEqual(cc.classify_error(FileNotFoundError())[0], "gone")

    def test_delete_contents_and_self(self):
        with tempfile.TemporaryDirectory() as d:
            sub = os.path.join(d, "cache"); os.makedirs(sub)
            open(os.path.join(sub, "a.bin"), "wb").write(b"x" * 10)
            rep = cc.delete_path(sub, mode="contents")
            self.assertEqual(rep.freed_bytes, 10)
            self.assertTrue(os.path.isdir(sub))
            cc.delete_path(sub, mode="self", report=rep)
            self.assertFalse(os.path.exists(sub))

    def test_hashing_writer(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.bin"); data = b"y" * 100003
            with open(p, "wb") as f:
                hw = cc.HashingWriter(f); hw.write(data[:50000]); hw.write(data[50000:])
            self.assertEqual(hw.hexdigest(), hashlib.sha256(data).hexdigest())
            self.assertEqual(cc.file_sha256(p), hw.hexdigest())


class GuardTest(unittest.TestCase):
    def setUp(self):
        import hs_rules
        self.hr = hs_rules
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {k: os.environ.get(k) for k in ("LOCALAPPDATA", "USERPROFILE")}
        os.environ["LOCALAPPDATA"] = self.tmp.name
        os.environ["USERPROFILE"] = self.tmp.name

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_guard(self):
        self.assertTrue(self.hr.path_guard(os.path.join(self.tmp.name, "App", "Cache"))[0])
        self.assertFalse(self.hr.path_guard(self.tmp.name)[0])
        self.assertFalse(self.hr.path_guard(r"C:\Windows\System32")[0])

    def test_scan_exclude(self):
        base = os.path.join(self.tmp.name, "App")
        os.makedirs(os.path.join(base, "Cache")); os.makedirs(os.path.join(base, "Keep"))
        open(os.path.join(base, "Cache", "a"), "wb").write(b"x")
        open(os.path.join(base, "Keep", "b"), "wb").write(b"x")
        rules = [{"id": "t", "name": "t", "include": [os.path.join(base, "*")],
                  "exclude": [os.path.join(base, "Keep")], "risk": "low"}]
        res = self.hr.scan_rules(rules)
        self.assertEqual(len(res), 1)
        self.assertTrue(all("Keep" not in p for p in res[0].paths))


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.tmp.name
        import importlib, hs_history
        importlib.reload(hs_history)
        self.h = hs_history

    def tearDown(self):
        if self.old is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = self.old
        self.tmp.cleanup()

    def test_append_search_prune(self):
        import time
        now = time.time()
        self.h.append({"kind": "text", "dir": "phone->pc", "text": "你好世界", "ts": now - 100})
        self.h.append({"kind": "file", "dir": "pc->phone", "name": "报表.xlsx", "size": 10, "ts": now - 200})
        self.assertEqual(len(self.h.recent(10)), 2)
        self.assertEqual(self.h.count(), 2)
        self.assertEqual(len(self.h.search("报表")), 1)
        self.h.append({"kind": "text", "dir": "x", "text": "old", "ts": now - 3 * 86400})
        self.assertEqual(self.h.prune(keep_days=1), 1)


class ResumeTest(unittest.TestCase):
    def test_resume_and_verify(self):
        import hs_resume
        with tempfile.TemporaryDirectory() as d:
            st = hs_resume.ResumeStore(d)
            info, err = st.begin("a.txt", 6)
            self.assertFalse(err)
            sid = info["id"]
            st.append(sid, 0, b"abc")
            again, _ = st.begin("a.txt", 6)
            self.assertEqual(again["id"], sid)
            self.assertEqual(again["offset"], 3)
            _i, e = st.append(sid, 0, b"xxx")
            self.assertTrue(e)
            st.append(sid, 3, b"def")
            got, err = st.finish(sid)
            self.assertFalse(err)
            self.assertEqual(open(got["path"], "rb").read(), b"abcdef")

    def test_bad_digest(self):
        import hs_resume
        with tempfile.TemporaryDirectory() as d:
            st = hs_resume.ResumeStore(d)
            info, _ = st.begin("b.txt", 3)
            st.append(info["id"], 0, b"abc")
            got, err = st.finish(info["id"], sha256="0" * 64)
            self.assertIsNone(got)
            self.assertIn("校验不一致", err)


class Winapp2Test(unittest.TestCase):
    def test_skip_reg(self):
        import hs_winapp2
        text = ("[Good]\nDetectFile=%TEMP%/good\nFileKey1=%TEMP%/good|*.*|RECURSE\n"
                "[Bad]\nRegKey1=HKLM\\X\nFileKey1=%TEMP%/bad|*.*\n")
        rules, stats = hs_winapp2.parse_text(text)
        self.assertEqual(stats["imported"], 1)
        self.assertEqual(stats["skipped_reg"], 1)
        self.assertEqual(rules[0]["risk"], "medium")


class ExplainTest(unittest.TestCase):
    def test_fields(self):
        import hs_explain
        from scanner import ScanResult
        r = ScanResult(category="微信专清", source="微信缓存",
                       path=r"C:\Users\a\Documents\WeChat Files\wx\Image", size=123, social=True)
        e = hs_explain.explain(r)
        self.assertEqual(e["risk"], "中")
        self.assertTrue(e["owner_candidates"])
        txt = hs_explain.explain_text(r)
        for kw in ("为什么它是垃圾", "删了会怎样", "能不能撤销"):
            self.assertIn(kw, txt)


if __name__ == "__main__":
    unittest.main()
