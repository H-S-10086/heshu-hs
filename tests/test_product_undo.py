# -*- coding: utf-8 -*-
"""产品版基础能力测试：原子写 / 配置迁移 / 撤销 / 影响模拟 / 崩溃诊断 / 撤销页。

所有用例都在 tempfile 中运行，通过 LOCALAPPDATA / USERPROFILE 环境变量
把 hs_safety / hs_undo / hs_crash 的状态目录隔离到临时目录，
绝不写入真实用户目录。
"""

import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_atomic
import hs_config
import hs_crash
import hs_impact
import hs_pathguard
import hs_undo

_ENV_KEYS = ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP")


class TempHomeCase(unittest.TestCase):
    """把状态目录整体搬到 tempfile 的基类。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self._old_env = {key: os.environ.get(key) for key in _ENV_KEYS}
        for key in ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP"):
            os.environ[key] = self.home
        hs_pathguard.clear_cache()

    def tearDown(self):
        hs_pathguard.clear_cache()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def path(self, *parts):
        return os.path.join(self.home, *parts)


class AtomicTest(TempHomeCase):
    def test_json_roundtrip(self):
        target = self.path("nested", "demo.json")
        hs_atomic.write_json(target, {"中文": "值", "n": 1})
        self.assertEqual(hs_atomic.read_json(target), {"中文": "值", "n": 1})
        self.assertTrue(os.path.isfile(target))

    def test_overwrite_leaves_no_temp(self):
        target = self.path("demo.json")
        hs_atomic.write_json(target, {"v": 1})
        hs_atomic.write_json(target, {"v": 2})
        self.assertEqual(hs_atomic.read_json(target), {"v": 2})
        leftovers = [n for n in os.listdir(self.home)
                     if n.startswith(".hsatomic-")]
        self.assertEqual(leftovers, [])

    def test_read_missing_returns_default(self):
        self.assertIsNone(hs_atomic.read_json(self.path("none.json")))
        self.assertEqual(hs_atomic.read_json(self.path("none.json"), {}), {})
        self.assertIsNone(hs_atomic.read_bytes(self.path("none.bin")))

    def test_corrupt_json_backs_up_and_returns_default(self):
        target = self.path("broken.json")
        with open(target, "wb") as handle:
            handle.write(b'{"a": 1, "b": ')
        result = hs_atomic.read_json(target, "fallback")
        self.assertEqual(result, "fallback")
        self.assertTrue(os.path.isfile(target + ".bad"))
        with open(target + ".bad", "rb") as handle:
            self.assertTrue(handle.read().startswith(b'{"a": 1'))

    def test_bytes_roundtrip_binary(self):
        target = self.path("blob.bin")
        payload = bytes(range(256))
        hs_atomic.write_bytes(target, payload)
        self.assertEqual(hs_atomic.read_bytes(target), payload)

    def test_write_bytes_rejects_partial_state(self):
        target = self.path("keep.txt")
        hs_atomic.write_bytes(target, b"first")
        hs_atomic.write_bytes(target, b"second")
        self.assertEqual(hs_atomic.read_bytes(target), b"second")


class ConfigTest(TempHomeCase):
    def make(self, **kw):
        return hs_config.Config(path=self.path("cfg", "config.json"),
                                debounce=kw.pop("debounce", 0), **kw)

    def test_creates_default_file_with_schema_3(self):
        cfg = self.make()
        self.assertTrue(os.path.isfile(cfg.path))
        data = hs_atomic.read_json(cfg.path, {})
        self.assertEqual(data.get("schema_version"), 3)
        for key in hs_config.DEFAULTS:
            self.assertIn(key, data)
        self.assertEqual(data["undo_days"], 7)
        self.assertEqual(data["theme"], "light")

    def test_set_persists_immediately(self):
        cfg = self.make()
        self.assertTrue(cfg.set("language", "en"))
        again = hs_config.Config(path=cfg.path, debounce=0)
        self.assertEqual(again.get("language"), "en")
        self.assertEqual(again.get("undo_days"), 7)

    def test_reject_unknown_key_and_bad_type(self):
        cfg = self.make()
        with self.assertRaises(KeyError):
            cfg.set("no_such_key", 1)
        with self.assertRaises(ValueError):
            cfg.set("undo_days", "abc")
        with self.assertRaises(ValueError):
            cfg.set("theme", "neon")
        with self.assertRaises(ValueError):
            cfg.set("llm_url", "file:///etc/passwd")
        with self.assertRaises(ValueError):
            cfg.set("undo_days", 9999)

    def test_bool_and_int_coercion(self):
        cfg = self.make()
        cfg.set("telemetry", "yes")
        cfg.set("undo_days", "15")
        self.assertIs(cfg.get("telemetry"), True)
        self.assertEqual(cfg.get("undo_days"), 15)

    def test_migrate_from_legacy_v2(self):
        path = self.path("cfg", "config.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        hs_atomic.write_json(path, {"schema_version": 2, "theme": "dark",
                                    "undo_days": "30", "legacy_flag": True})
        cfg = hs_config.Config(path=path, debounce=0)
        self.assertEqual(cfg.get("schema_version"), 3)
        self.assertEqual(cfg.get("theme"), "dark")
        self.assertEqual(cfg.get("undo_days"), 30)
        data = hs_atomic.read_json(path, {})
        self.assertEqual(data.get("schema_version"), 3)
        self.assertEqual(data.get("migrated_from"), 2)
        self.assertEqual(len(data), len(hs_config.DEFAULTS) + 2)
        self.assertNotIn("legacy_flag", data)

    def test_migrate_idempotent(self):
        path = self.path("cfg", "config.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        hs_atomic.write_json(path, {"schema_version": 2, "theme": "dark"})
        cfg = hs_config.Config(path=path, debounce=0)
        self.assertTrue(cfg.migrate() == [])
        before = hs_atomic.read_json(path, {})
        self.assertEqual(cfg.migrate(), [])
        self.assertEqual(hs_atomic.read_json(path, {}), before)

    def test_invalid_value_reset_on_load(self):
        path = self.path("cfg", "config.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        hs_atomic.write_json(path, {"schema_version": 3, "theme": "neon",
                                    "clipboard_limit": -5})
        cfg = hs_config.Config(path=path, debounce=0)
        self.assertEqual(cfg.get("theme"), "light")
        self.assertEqual(cfg.get("clipboard_limit"), 200)

    def test_default_path_follows_env(self):
        cfg = hs_config.Config(debounce=0)
        expected = os.path.join(self.home, "HeShuHS", "config.json")
        self.assertEqual(os.path.normcase(cfg.path), os.path.normcase(expected))
        self.assertTrue(os.path.isfile(expected))


def _make_batch(root, batch_id, started, items, freed, restored=False):
    """按 hs_safety.Manifest 的字段写一个批次清单。"""
    manifest_dir = os.path.join(root, "manifests")
    os.makedirs(manifest_dir, exist_ok=True)
    data = {
        "id": batch_id,
        "started": started,
        "seconds": 1.0,
        "restore_point": "",
        "disk_before": None,
        "disk_after": None,
        "freed": freed,
        "deleted": items,
        "skipped": [],
        "restored": restored,
    }
    hs_atomic.write_json(os.path.join(manifest_dir, batch_id + ".json"), data)
    return data


def _make_quarantine(root, batch_id, name, payload=b"x"):
    qdir = os.path.join(root, "quarantine", batch_id)
    os.makedirs(qdir, exist_ok=True)
    qpath = os.path.join(qdir, name)
    with open(qpath, "wb") as handle:
        handle.write(payload)
    return qpath


class UndoTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.root = self.path("HeShuHS")
        os.makedirs(self.root, exist_ok=True)

    def manager(self, **kw):
        kw.setdefault("retention_days", 7)
        kw.setdefault("quota_bytes", 20 * 1024 ** 3)
        return hs_undo.UndoManager(root=self.root, **kw)

    def test_list_batches_sorted_desc(self):
        _make_batch(self.root, "aaa111", time.time() - 100, [], 10)
        _make_batch(self.root, "bbb222", time.time() - 10, [], 20)
        rows = self.manager().list_batches()
        self.assertEqual([r["id"] for r in rows], ["bbb222", "aaa111"])
        self.assertIn("time_text", rows[0])
        self.assertGreater(rows[0]["expires"], rows[0]["time"])

    def test_restore_success(self):
        target = self.path("restore", "doc.txt")
        qpath = _make_quarantine(self.root, "ccc333", "doc.txt", b"hello")
        _make_batch(self.root, "ccc333", time.time(), [{
            "path": target, "size": 5, "quarantine": qpath, "rollback": True}], 5)
        restored, failed = self.manager().restore("ccc333")
        self.assertEqual(restored, 1)
        self.assertEqual(failed, [])
        self.assertTrue(os.path.isfile(target))
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"hello")
        record = hs_atomic.read_json(os.path.join(
            self.root, "manifests", "ccc333.json"), {})
        self.assertTrue(record.get("restored"))

    def test_restore_guard_failure_does_not_stop_others(self):
        good = self.path("restore", "ok.txt")
        qgood = _make_quarantine(self.root, "ddd444", "ok.txt")
        qbad = _make_quarantine(self.root, "ddd444", "bad.txt")
        _make_batch(self.root, "ddd444", time.time(), [
            {"path": "C:\\", "size": 1, "quarantine": qbad, "rollback": True},
            {"path": good, "size": 1, "quarantine": qgood, "rollback": True},
        ], 2)
        restored, failed = self.manager().restore("ddd444")
        self.assertEqual(restored, 1)
        self.assertEqual(len(failed), 1)
        self.assertIn("不合法", failed[0])
        self.assertTrue(os.path.isfile(good))

    def test_restore_missing_batch(self):
        restored, failed = self.manager().restore("nope")
        self.assertEqual(restored, 0)
        self.assertTrue(failed)

    def test_restore_skips_existing_target(self):
        target = self.path("restore", "dup.txt")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(b"original")
        qpath = _make_quarantine(self.root, "eee555", "dup.txt", b"new")
        _make_batch(self.root, "eee555", time.time(), [{
            "path": target, "size": 3, "quarantine": qpath, "rollback": True}], 3)
        restored, failed = self.manager().restore("eee555")
        self.assertEqual(restored, 0)
        self.assertIn("同名文件", failed[0])
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"original")

    def test_prune_expired_removes_quarantine(self):
        old = time.time() - 10 * 86400
        qpath = _make_quarantine(self.root, "fff666", "old.bin", b"0123456789")
        _make_batch(self.root, "fff666", old, [{
            "path": self.path("gone", "old.bin"), "size": 10,
            "quarantine": qpath, "rollback": True}], 10)
        removed, freed = self.manager().prune()
        self.assertEqual(removed, 1)
        self.assertGreaterEqual(freed, 10)
        self.assertFalse(os.path.exists(qpath))
        self.assertFalse(os.path.isfile(
            os.path.join(self.root, "manifests", "fff666.json")))

    def test_prune_respects_quota(self):
        now = time.time()
        for index, batch in enumerate(("q1", "q2")):
            qpath = _make_quarantine(self.root, batch, "f.bin", b"0" * 100)
            _make_batch(self.root, batch, now - 100 + index, [{
                "path": self.path("quota", batch + ".bin"), "size": 100,
                "quarantine": qpath, "rollback": True}], 100)
        removed, _freed = self.manager(quota_bytes=150).prune()
        self.assertEqual(removed, 1)
        left = [row["id"] for row in self.manager(quota_bytes=150).list_batches()]
        self.assertEqual(left, ["q2"])

    def test_stats_and_export(self):
        qpath = _make_quarantine(self.root, "sss777", "f.bin", b"abc")
        _make_batch(self.root, "sss777", time.time(), [{
            "path": self.path("exp", "f.bin"), "size": 3,
            "quarantine": qpath, "rollback": True}], 3)
        manager = self.manager()
        stats = manager.stats()
        self.assertEqual(stats["batches"], 1)
        self.assertEqual(stats["items"], 1)
        self.assertEqual(stats["bytes"], 3)
        self.assertEqual(stats["quota_bytes"], 20 * 1024 ** 3)
        dest = manager.export_report(self.path("report.csv"))
        self.assertTrue(os.path.isfile(dest))
        with open(dest, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
        self.assertIn("batch_id", text.splitlines()[0])
        self.assertIn("sss777", text)

    def test_restored_batch_visible_in_stats(self):
        qpath = _make_quarantine(self.root, "rrr888", "f.bin")
        _make_batch(self.root, "rrr888", time.time(), [{
            "path": self.path("done", "f.bin"), "size": 1,
            "quarantine": qpath, "rollback": True}], 1, restored=True)
        stats = self.manager().stats()
        self.assertEqual(stats["restored_batches"], 1)


class ImpactTest(TempHomeCase):
    def test_file_analysis(self):
        target = self.path("impact", "a.bin")
        os.makedirs(os.path.dirname(target))
        with open(target, "wb") as handle:
            handle.write(b"0123456789")
        item = hs_impact.analyze_paths([target])[0]
        self.assertTrue(item["exists"])
        self.assertEqual(item["size"], 10)
        self.assertIsInstance(item["locked_by"], list)
        self.assertIn(item["risk"], ("low", "medium"))
        self.assertTrue(item["last_write"])

    def test_missing_path(self):
        item = hs_impact.analyze_paths([self.path("nope", "x.bin")])[0]
        self.assertFalse(item["exists"])
        self.assertEqual(item["risk"], "none")
        self.assertEqual(item["locked_by"], [])

    def test_directory_sampling(self):
        folder = self.path("impact", "many")
        os.makedirs(folder)
        total = 0
        for index in range(5):
            name = os.path.join(folder, "f%d.txt" % index)
            with open(name, "wb") as handle:
                handle.write(b"abcd")
            total += 4
        item = hs_impact.analyze_paths([folder])[0]
        self.assertTrue(item["exists"])
        self.assertEqual(item["size"], total)
        self.assertEqual(item["sampled"], 5)
        self.assertIn("取样", item["note"])

    def test_weird_inputs_do_not_crash(self):
        items = hs_impact.analyze_paths([None, "", "Z:\\definitely\\missing"])
        self.assertEqual(len(items), 3)
        self.assertTrue(all(isinstance(it["locked_by"], list) for it in items))

    def test_analyze_respects_timeout(self):
        folder = self.path("impact", "many2")
        os.makedirs(folder)
        with open(os.path.join(folder, "a.txt"), "wb") as handle:
            handle.write(b"x")
        items = hs_impact.analyze_paths([folder], timeout=0)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["exists"])

    def test_summarize_verdicts(self):
        self.assertEqual(hs_impact.summarize([])["verdict"], "empty")
        missing = [{"exists": False, "locked_by": [], "risk": "none",
                    "size": 0}]
        self.assertEqual(hs_impact.summarize(missing)["verdict"], "gone")
        locked = [{"exists": True, "locked_by": ["app.exe (PID 1)"],
                   "risk": "high", "size": 10}]
        summary = hs_impact.summarize(locked)
        self.assertEqual(summary["verdict"], "blocked")
        self.assertEqual(summary["locked_count"], 1)
        safe = [{"exists": True, "locked_by": [], "risk": "low", "size": 10}]
        self.assertEqual(hs_impact.summarize(safe)["verdict"], "safe")
        self.assertEqual(summary["total_bytes"], 10)


class CrashTest(TempHomeCase):
    def tearDown(self):
        hs_crash.uninstall(mark=False)
        TempHomeCase.tearDown(self)

    def test_install_writes_log_and_marker(self):
        path = hs_crash.install()
        self.assertTrue(path.endswith("crash.log"))
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.path.isfile(hs_crash.marker_path()))
        info = hs_crash.last_crash()
        self.assertIsNotNone(info)
        self.assertEqual(info["pid"], os.getpid())
        self.assertTrue(info["note"])

    def test_mark_clean_clears_marker(self):
        hs_crash.install()
        self.assertTrue(hs_crash.mark_clean())
        self.assertIsNone(hs_crash.last_crash())

    def test_export_report_redacts_secrets(self):
        hs_crash.install()
        secret = "SUPERSECRETTOKEN123456"
        sensitive = "C:\\Users\\alice\\Desktop\\private.txt"
        log_path = os.path.join(hs_crash.logs_dir(), "hs.log")
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write("token=%s path=%s pin=987654\n" % (secret, sensitive))
        dest = hs_crash.export_report(self.path("report.json"))
        with open(dest, "r", encoding="utf-8") as handle:
            text = handle.read()
        report = json.loads(text)
        self.assertEqual(report["schema"], 1)
        self.assertIn("app_version", report)
        self.assertNotIn(secret, text)
        self.assertNotIn("alice", text)
        self.assertNotIn("private.txt", text)
        self.assertTrue(report["hs_log_tail"])

    def test_export_without_logs_still_works(self):
        dest = hs_crash.export_report(self.path("deep", "report.json"))
        self.assertTrue(os.path.isfile(dest))
        report = json.loads(hs_atomic.read_bytes(dest).decode("utf-8"))
        self.assertIn("platform", report)


class PageUndoSmokeTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        try:
            import tkinter as tk
            from tkinter import ttk
        except Exception as exc:  # pragma: no cover - 无 tkinter 的极简环境
            self.skipTest("tkinter 不可用：%s" % exc)
        try:
            self.root = tk.Tk()
        except Exception as exc:
            self.skipTest("无显示环境：%s" % exc)
        self.root.withdraw()
        self.tk = tk
        self.ttk = ttk
        self.page = None
        self.frame = tk.Frame(self.root)
        self.frame.pack()

    def tearDown(self):
        if self.page is not None:
            try:
                self.page.on_destroy()
            except Exception:
                pass
        try:
            self.root.destroy()
        except Exception:
            pass
        TempHomeCase.tearDown(self)

    def _fake_app(self):
        tk, ttk = self.tk, self.ttk
        outer = self

        class FakeApp(object):
            THEME = __import__("app_constants").Theme

            def __init__(self):
                self.root = outer.root
                self.status = ""

            def section_title(self, parent, title, desc=""):
                frame = tk.Frame(parent)
                frame.pack(fill="x")
                tk.Label(frame, text=title).pack(anchor="w")
                return frame

            def card(self, parent, **kw):
                frame = tk.Frame(parent)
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
                self.status = "info:" + title

            def show_warning(self, title, msg):
                self.status = "warn:" + title

            def show_error(self, title, msg):
                self.status = "error:" + title

        return FakeApp()

    def test_build_empty_state(self):
        import page_undo
        self.page = page_undo.UndoPage(
            self._fake_app(), self.frame,
            manager=hs_undo.UndoManager(root=self.path("HeShuHS")))
        self.page.build()
        self.assertEqual(self.page.batches, [])
        self.assertEqual(self.page.empty_label.winfo_manager(), "pack")
        self.assertIn("还没有", self.page.summary.cget("text"))

    def test_build_lists_batch(self):
        import page_undo
        root = self.path("HeShuHS")
        os.makedirs(root, exist_ok=True)
        qpath = _make_quarantine(root, "ppp999", "f.bin", b"xy")
        _make_batch(root, "ppp999", time.time(), [{
            "path": self.path("restored", "f.bin"), "size": 2,
            "quarantine": qpath, "rollback": True}], 2)
        self.page = page_undo.UndoPage(
            self._fake_app(), self.frame,
            manager=hs_undo.UndoManager(root=root))
        self.page.build()
        self.assertEqual(len(self.page.batches), 1)
        self.assertEqual(self.page.tree.get_children(), ("ppp999",))
        values = self.page.tree.item("ppp999", "values")
        self.assertEqual(str(values[1]), "1")


if __name__ == "__main__":
    unittest.main()
