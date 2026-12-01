# -*- coding: utf-8 -*-
import os, sys, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import hs_cleancore as cc, hs_rules as hr, hs_winapp2 as wa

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
    def test_report_lines(self):
        rep = cc.CleanReport(); rep.add_clean(5); rep.add_skip("locked", "p", "r")
        self.assertTrue(any("已清理" in l for l in rep.finish().summary_lines()))
        rep.disk_before = (0, 0, 100)
        rep.disk_after = (0, 0, 200)
        self.assertTrue(any("参考值" in l for l in rep.finish().summary_lines()))

class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old = {k: os.environ.get(k) for k in ("LOCALAPPDATA","USERPROFILE","TEMP")}
        os.environ["LOCALAPPDATA"] = self.tmp.name
        os.environ["USERPROFILE"] = self.tmp.name
        # 把 TEMP 放到安全根之外，避免临时目录本身被 %TEMP% 安全根覆盖
        temp_root = os.path.join(self.tmp.name, "tmp")
        os.makedirs(temp_root, exist_ok=True)
        os.environ["TEMP"] = temp_root
    def tearDown(self):
        for k, v in self.old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        self.tmp.cleanup()
    def test_guard(self):
        ok, _ = hr.path_guard(os.path.join(self.tmp.name, "App", "Cache"))
        self.assertTrue(ok)
        ok, _ = hr.path_guard(self.tmp.name)          # 安全根本身不允许
        self.assertFalse(ok)
        ok, _ = hr.path_guard(r"C:\Windows\System32")
        self.assertFalse(ok)
    def test_scan_and_exclude(self):
        base = os.path.join(self.tmp.name, "App")
        os.makedirs(os.path.join(base, "Cache")); os.makedirs(os.path.join(base, "Keep"))
        open(os.path.join(base, "Cache", "a"), "wb").write(b"x")
        open(os.path.join(base, "Keep", "b"), "wb").write(b"x")
        rules = [{"id": "t", "name": "t", "include": [os.path.join(base, "*")],
                  "exclude": [os.path.join(base, "Keep")], "risk": "low"}]
        res = hr.scan_rules(rules)
        self.assertEqual(len(res), 1)
        self.assertTrue(all("Keep" not in p for p in res[0].paths))
    def test_program_files_goes_to_unsafe(self):
        target = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                              "hs_guard_test_never_exists")
        rep = cc.delete_path(target, guard=hr.path_guard)
        self.assertIn("unsafe", rep.buckets)
        self.assertEqual(rep.freed_bytes, 0)

class CleanmgrTest(unittest.TestCase):
    def test_irreversible_refused_without_confirm(self):
        import hs_cleanmgr as cm
        rep = cm.run(["Update Cleanup"], confirm_irreversible=False)
        self.assertIn("unsafe", rep.buckets)
        self.assertEqual(rep.freed_bytes, 0)


class Winapp2Test(unittest.TestCase):
    def test_skip_reg_and_parse(self):
        text = ("[Good]\nDetectFile=%TEMP%\\good\nFileKey1=%TEMP%\\good|*.*|RECURSE\n"
                "[Bad]\nRegKey1=HKLM\\X\nFileKey1=%TEMP%\\bad|*.*\n")
        rules, stats = wa.parse_text(text)
        self.assertEqual(stats["imported"], 1)
        self.assertEqual(stats["skipped_reg"], 1)
        self.assertEqual(rules[0]["risk"], "medium")

if __name__ == "__main__":
    unittest.main()