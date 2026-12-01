# -*- coding: utf-8 -*-
"""A1-A14 与 P2 清理/数据安全修复的回归测试。

所有测试使用 tempfile + 环境变量隔离，绝不触碰真实用户目录。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import hs_cleancore
import hs_explain
import hs_pathguard
import hs_rules
import hs_safety
import hs_winapp2
import scanner
from cleaner import CleanEngine
from registry_cleaner import RegistryEngine, _extract_cmd_exe, _font_dirs
from shredder import ShredEngine, SSD_CAVEAT, _create_free_space_tmp, FREE_SPACE_TMP_NAME
from software_manager import SoftwareManager


_ENV_KEYS = ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
             "ProgramData", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)",
             "HESHU_QUARANTINE_ROOT")


class IsolatedEnvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hs_fix_",
                                                ignore_cleanup_errors=True)
        self.root = self.tmp.name
        self.old_env = {k: os.environ.get(k) for k in _ENV_KEYS}
        os.environ["USERPROFILE"] = os.path.join(self.root, "User")
        os.environ["LOCALAPPDATA"] = os.path.join(self.root, "User", "AppData", "Local")
        os.environ["APPDATA"] = os.path.join(self.root, "User", "AppData", "Roaming")
        os.environ["ProgramData"] = os.path.join(self.root, "ProgramData")
        os.environ["SystemRoot"] = os.path.join(self.root, "Windows")
        os.environ["ProgramFiles"] = os.path.join(self.root, "Program Files")
        os.environ["ProgramFiles(x86)"] = os.path.join(self.root, "Program Files (x86)")
        os.environ["TEMP"] = os.path.join(self.root, "tmp")
        os.environ["TMP"] = os.environ["TEMP"]
        os.environ["HESHU_QUARANTINE_ROOT"] = os.path.join(self.root, "quarantine")
        for d in (os.environ["USERPROFILE"], os.environ["LOCALAPPDATA"],
                  os.environ["APPDATA"], os.environ["ProgramData"],
                  os.environ["SystemRoot"], os.environ["TEMP"],
                  os.environ["HESHU_QUARANTINE_ROOT"]):
            os.makedirs(d, exist_ok=True)
        hs_pathguard.clear_cache()

    def tearDown(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        hs_pathguard.clear_cache()
        self.tmp.cleanup()

    def _touch(self, path, data=b"x"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return len(data)

    def _safe_cache(self):
        d = os.path.join(os.environ["LOCALAPPDATA"], "Foo", "Cache")
        os.makedirs(d, exist_ok=True)
        return d

    def _junction(self, link, target):
        if os.name != "nt":
            self.skipTest("junction 需要 Windows")
        proc = subprocess.run(["cmd", "/c", "mklink", "/J", link, target],
                              capture_output=True)
        if proc.returncode != 0:
            self.skipTest("mklink /J 不可用：" +
                          proc.stderr.decode("gbk", errors="ignore")[:120])


# ---------------- A1 ----------------

class A1PathGuardTest(IsolatedEnvTest):
    def test_junction_escape_blocked_by_guard_and_delete(self):
        cache = self._safe_cache()
        outside = os.path.join(os.environ["USERPROFILE"], "Documents", "Test")
        link = os.path.join(cache, "LinkToDocs")
        os.makedirs(outside, exist_ok=True)
        keep = os.path.join(outside, "keep.txt")
        self._touch(keep, b"keep-me")
        self._junction(link, outside)

        ok, why = hs_rules.path_guard(link)
        self.assertFalse(ok, why)
        ok, why = hs_pathguard.critical_guard(link)
        self.assertFalse(ok, why)
        rep = hs_cleancore.delete_path(cache, mode="contents",
                                       guard=hs_rules.path_guard)
        self.assertTrue(os.path.exists(keep), "junction 目标文件不得被删除")
        self.assertTrue(any("LinkToDocs" in p for p, _ in
                            rep.buckets.get("unsafe", [])), rep.buckets)

    def test_os_islink_is_false_but_isjunction_true(self):
        cache = self._safe_cache()
        outside = os.path.join(os.environ["USERPROFILE"], "Documents", "T2")
        link = os.path.join(cache, "J2")
        os.makedirs(outside, exist_ok=True)
        self._junction(link, outside)
        self.assertFalse(os.path.islink(link))
        self.assertTrue(hs_pathguard.is_junction(link))
        self.assertEqual(hs_pathguard.junction_ancestor(link), link)

    def test_scan_rules_puts_junction_into_unsafe_bucket(self):
        cache = self._safe_cache()
        outside = os.path.join(os.environ["USERPROFILE"], "Documents", "T3")
        link = os.path.join(cache, "J3")
        os.makedirs(outside, exist_ok=True)
        self._junction(link, outside)
        rules = [{"id": "j", "name": "j", "include": [link], "risk": "low"}]
        results = hs_rules.scan_rules(rules)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].paths, [])
        self.assertTrue(results[0].unsafe)

    def test_long_path_prefix_and_norm(self):
        p = os.path.join(os.environ["LOCALAPPDATA"], "Foo")
        lp = hs_pathguard.long_path(p)
        if os.name == "nt":
            self.assertTrue(lp.startswith("\\\\?\\"))
        self.assertEqual(hs_pathguard.norm(lp), hs_pathguard.norm(p))


# ---------------- A2 ----------------

class A2RiskTest(IsolatedEnvTest):
    def test_risk_of_never_defaults_low(self):
        r = scanner.ScanResult("未知类别", "x", "p", 1)
        self.assertEqual(hs_explain.risk_of(r), "medium")
        r2 = scanner.ScanResult("深度回收", "x", "p", 1)
        self.assertEqual(hs_explain.risk_of(r2), "high")
        r3 = scanner.ScanResult("系统垃圾", "x", "p", 1)
        self.assertEqual(hs_explain.risk_of(r3), "low")

    def test_explicit_risk_wins_and_annotate(self):
        r = scanner.ScanResult("系统垃圾", "x", "p", 1)
        r.risk = "\u9ad8"
        self.assertEqual(hs_explain.risk_of(r), "high")
        annotated = hs_explain.annotate([r, scanner.ScanResult("软件残留", "y", "q", 1)])
        self.assertEqual(annotated[0].risk, "high")
        self.assertEqual(annotated[1].risk, "high")

    def test_explain_exposes_canonical_level(self):
        r = scanner.ScanResult("微信专清", "x", "p", 1)
        self.assertEqual(hs_explain.explain(r)["risk_level"], "medium")
        self.assertEqual(hs_explain.explain(r)["risk"], "\u4e2d")


# ---------------- A3 ----------------

class A3RecycleBinTest(IsolatedEnvTest):
    def test_clean_results_skips_recycle_bin(self):
        r = scanner.ScanResult("系统垃圾", "回收站", "回收站(所有盘符)", 10)
        engine = CleanEngine()
        self.assertEqual(engine.clean_results([r]), 0)
        self.assertTrue(any("回收站" in why for _, why in engine.last_skipped))

    def test_age_gate_only_allows_old_items(self):
        engine = CleanEngine()
        old = (os.path.join(self.root, "I1"), time.time() - 40 * 86400)
        fresh = (os.path.join(self.root, "I2"), time.time())
        with mock.patch.object(CleanEngine, "recycle_bin_items", return_value=[old]), \
             mock.patch.object(CleanEngine, "empty_recycle_bin", return_value=1) as empty:
            ok, _msg, _n = engine.empty_recycle_bin_if_older_than(30)
            self.assertTrue(ok)
            empty.assert_called_once()
        with mock.patch.object(CleanEngine, "recycle_bin_items", return_value=[old, fresh]), \
             mock.patch.object(CleanEngine, "empty_recycle_bin", return_value=1) as empty:
            ok, msg, _n = engine.empty_recycle_bin_if_older_than(30)
            self.assertFalse(ok)
            self.assertIn("跳过", msg)
            empty.assert_not_called()

    def test_auto_clean_excludes_recycle_result(self):
        import auto_clean_runner as acr
        recycle = scanner.ScanResult("系统垃圾", "回收站", "回收站(所有盘符)", 10)
        normal = scanner.ScanResult("系统垃圾", "临时文件",
                                    os.path.join(self.root, "tmp", "a"), 1,
                                    paths=[os.path.join(self.root, "tmp", "a")])
        fake_scan = mock.Mock()
        fake_scan.scan_quick.return_value = [recycle, normal]
        seen = {}
        with mock.patch.object(acr, "ScanEngine", return_value=fake_scan), \
             mock.patch.object(CleanEngine, "clean_results",
                               side_effect=lambda rs, **kw: (
                                   seen.__setitem__("rs", rs) or 0)), \
             mock.patch.object(CleanEngine, "empty_recycle_bin_if_older_than",
                               side_effect=AssertionError("默认不得清空回收站")):
            log = os.path.join(self.root, "auto.log")
            acr.run(log_path=log, quiet=True)
        self.assertNotIn(recycle, seen["rs"])
        self.assertIn(normal, seen["rs"])


# ---------------- A4 ----------------

class A4QuarantineTest(IsolatedEnvTest):
    def test_quarantine_delete_and_restore_last(self):
        p = os.path.join(self._safe_cache(), "a.bin")
        self._touch(p, b"payload")
        data = hs_safety.quarantine_delete([p])
        self.assertEqual(data["quarantined"], 1)
        self.assertFalse(os.path.exists(p))
        ok, failed, sid = hs_safety.restore_last()
        self.assertEqual(ok, 1, failed)
        self.assertTrue(os.path.exists(p))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"payload")
        self.assertEqual(sid, data["id"])

    def test_clean_results_quarantine_does_not_report_freed(self):
        p = os.path.join(self._safe_cache(), "b.bin")
        self._touch(p, b"123456")
        r = scanner.ScanResult("应用缓存", "x", p, 6, paths=[p])
        engine = CleanEngine(quarantine=True)
        freed = engine.clean_results([r])
        self.assertEqual(freed, 0)
        self.assertEqual(engine.quarantined_bytes, 6)
        self.assertFalse(os.path.exists(p))
        self.assertTrue(os.listdir(os.environ["HESHU_QUARANTINE_ROOT"]))


# ---------------- A5 ----------------

class A5ShredderTest(IsolatedEnvTest):
    def test_rejects_critical_path(self):
        # 用户根目录本身作为粉碎目标必须拒绝（内含文件不能被批量覆写）
        root = os.environ["USERPROFILE"]
        p = os.path.join(root, "victim.bin")
        self._touch(p, b"DATA")
        result = ShredEngine().shred_files([root], dry_run=True)
        self.assertEqual(result["fail_count"], 1)
        self.assertTrue(os.path.exists(p))
        self.assertTrue(any("拒绝" in f["reason"] for f in result["failures"]))

    def test_rejects_junction_top(self):
        cache = self._safe_cache()
        outside = os.path.join(os.environ["USERPROFILE"], "Documents", "T5")
        link = os.path.join(cache, "J5")
        os.makedirs(outside, exist_ok=True)
        self._junction(link, outside)
        result = ShredEngine().shred_files([link], dry_run=True)
        self.assertEqual(result["fail_count"], 1)
        self.assertIn("junction", result["failures"][0]["reason"])

    def test_ssd_caveat_everywhere(self):
        self.assertIn("\u4e0d\u4fdd\u8bc1", SSD_CAVEAT)
        alg = ShredEngine().get_algorithms()[0]
        self.assertIn(SSD_CAVEAT, alg["desc"])
        out = ShredEngine().write_free_space(drive=self.root + os.sep,
                                             dry_run=True)
        self.assertIn(SSD_CAVEAT, out["message"])

    def test_free_space_tmp_uses_random_name_and_excl(self):
        fixed = os.path.join(self.root, FREE_SPACE_TMP_NAME + ".dat")
        self._touch(fixed, b"do-not-touch")
        fd1, p1 = _create_free_space_tmp(self.root)
        os.close(fd1)
        fd2, p2 = _create_free_space_tmp(self.root)
        os.close(fd2)
        self.assertNotEqual(p1, p2)
        self.assertTrue(os.path.exists(p1))
        self.assertTrue(os.path.exists(p2))
        with open(fixed, "rb") as f:
            self.assertEqual(f.read(), b"do-not-touch")


# ---------------- A6 / A7 ----------------

class A6A7BackupTest(IsolatedEnvTest):
    def test_registry_backup_failure_aborts(self):
        with mock.patch.object(RegistryEngine, "backup_registry",
                               return_value=(False, "fail")), \
             mock.patch.object(RegistryEngine, "clean_registry_items") as clean:
            cnt, logs = RegistryEngine().backup_then_clean([object()])
        self.assertEqual(cnt, 0)
        self.assertIn("备份失败", logs[0])
        clean.assert_not_called()

    def test_registry_backup_sidecar_and_prune(self):
        d = os.path.join(self.root, "backups")
        os.makedirs(d)
        for i in range(12):
            p = os.path.join(d, "b%02d.reg" % i)
            self._touch(p, b"x" * (i + 1))
            hs_safety.write_backup_sidecar(p)
        good, why = hs_safety.verify_backup(os.path.join(d, "b00.reg"))
        self.assertTrue(good, why)
        with open(os.path.join(d, "b00.reg"), "wb") as f:
            f.write(b"tampered")
        good, _why = hs_safety.verify_backup(os.path.join(d, "b00.reg"))
        self.assertFalse(good)
        removed = hs_safety.prune_backups(d, keep=5)
        self.assertEqual(len(removed), 7)

    def test_ghost_backup_failure_aborts(self):
        class Item:
            path = "HKEY_CURRENT_USER\\Software\\X"

        with mock.patch("registry_cleaner.RegistryEngine.backup_registry",
                        return_value=(False, "no backup")), \
             mock.patch("software_manager.winreg.DeleteKeyEx") as delete:
            cnt, failed = SoftwareManager().clean_ghost_registry_entries([Item()])
        self.assertEqual(cnt, 0)
        self.assertIn("备份失败", failed[0][1])
        delete.assert_not_called()


# ---------------- A8 ----------------

class A8PathParseTest(IsolatedEnvTest):
    def test_unquoted_path_with_spaces(self):
        d = os.path.join(self.root, "Program Files", "Foo")
        exe = os.path.join(d, "app.exe")
        self._touch(exe)
        self.assertEqual(_extract_cmd_exe(exe + " --flag --quiet"), exe)
        self.assertEqual(_extract_cmd_exe('"' + exe + '" --flag'), exe)

    def test_per_user_font_dirs(self):
        dirs = _font_dirs()
        self.assertTrue(any("Microsoft" in d and "Fonts" in d
                            for d in dirs[1:]), dirs)
        user_dir = os.path.join(os.environ["LOCALAPPDATA"],
                                "Microsoft", "Windows", "Fonts")
        self._touch(os.path.join(user_dir, "installed.ttf"))
        engine = RegistryEngine()
        self.assertFalse(engine._is_value_junk(
            "fonts_values", "installed", "installed.ttf", 1))
        self.assertTrue(engine._is_value_junk(
            "fonts_values", "missing", "missing.ttf", 1))


# ---------------- A9 ----------------

class A9SystemReclaimTest(IsolatedEnvTest):
    def test_windows_old_default_only(self):
        import sysreclaim
        with mock.patch.object(sysreclaim, "is_admin", return_value=True), \
             mock.patch.object(sysreclaim.os.path, "exists", return_value=True), \
             mock.patch.object(sysreclaim, "get_size", return_value=1), \
             mock.patch.object(sysreclaim, "_run", return_value=(True, "", "")), \
             mock.patch.object(sysreclaim.shutil, "rmtree") as rmtree:
            sysreclaim.SysReclaimEngine().delete_windows_old()
            self.assertEqual(rmtree.call_count, 1)
            self.assertEqual(rmtree.call_args[0][0], "C:\\Windows.old")
            rmtree.reset_mock()
            sysreclaim.SysReclaimEngine().delete_windows_old(
                targets=["C:\\$WinREAgent"])
            self.assertEqual(rmtree.call_count, 1)
            self.assertEqual(rmtree.call_args[0][0], "C:\\$WinREAgent")

    def test_shadow_copy_only_confirmed_system_restore(self):
        import sysreclaim
        engine = sysreclaim.SysReclaimEngine()
        copies = [
            {"id": "1111", "description": "System Restore Point", "install_date": ""},
            {"id": "2222", "description": "Third-party backup agent", "install_date": ""},
        ]
        with mock.patch.object(sysreclaim, "is_admin", return_value=True), \
             mock.patch.object(engine, "list_shadow_copies", return_value=copies), \
             mock.patch.object(sysreclaim, "_run", return_value=(True, "", "")) as run:
            ok, msg = engine.delete_restore_points()
            self.assertFalse(ok)
            run.assert_not_called()
            ok, msg = engine.delete_restore_points(
                confirm_system_restore_points=True)
            self.assertTrue(ok, msg)
            self.assertEqual(run.call_count, 1)
            self.assertIn("/shadow=1111", run.call_args[0][0])
            self.assertNotIn("/oldest", run.call_args[0][0])


# ---------------- A10 ----------------

class A10ForceUninstallTest(IsolatedEnvTest):
    def _software(self, loc):
        return {"hive": "HKCU", "key_path": "Software\\X", "install_location": loc}

    def test_force_uninstall_rejects_roots(self):
        bad = [os.path.splitdrive(self.root)[0] + os.sep,
               os.environ["USERPROFILE"],
               os.environ["SystemRoot"]]
        for loc in bad:
            with mock.patch("software_manager.winreg.DeleteKeyEx"), \
                 mock.patch("software_manager.shutil.rmtree") as rmtree:
                ok, msg = SoftwareManager().force_uninstall(self._software(loc))
            self.assertIn("校验失败", msg, (loc, msg))
            rmtree.assert_not_called()

    def test_safe_install_location_allows_real_app_dir(self):
        from software_manager import _safe_install_location
        ok, why = _safe_install_location(
            os.path.join(os.environ["ProgramFiles"], "Foo"))
        self.assertTrue(ok, why)


# ---------------- A11 ----------------

class A11Winapp2Test(IsolatedEnvTest):
    def test_root_wildcard_rejected(self):
        text = ("[Bad]\nDetectFile=%TEMP%\\ok\n"
                "FileKey1=%LOCALAPPDATA%\\*|RECURSE\n")
        rules, stats = hs_winapp2.parse_text(text)
        self.assertEqual(rules, [])
        self.assertEqual(stats.get("skipped_root_wildcard"), 1)

    def test_removeself_requires_confirmation(self):
        os.makedirs(os.path.join(os.environ["TEMP"], "ok"), exist_ok=True)
        text = ("[App]\nDetectFile=%TEMP%\\ok\n"
                "FileKey1=%TEMP%\\ok|*.*|REMOVESELF\n")
        rules, _stats = hs_winapp2.parse_text(text)
        self.assertEqual(len(rules), 1)
        rid = rules[0]["id"]
        self.assertEqual(rules[0]["delete_mode"], "contents")
        self.assertTrue(rules[0]["requires_confirm"])
        self.assertEqual(hs_winapp2.removeself_rules(rules), [rid])
        confirmed = hs_winapp2.confirm_removeself(rules, rid)
        self.assertEqual(confirmed[0]["delete_mode"], "self")
        self.assertFalse(confirmed[0]["requires_confirm"])
        self.assertEqual(rules[0]["delete_mode"], "contents")

    def test_max_matches_cap(self):
        cache = self._safe_cache()
        for i in range(6):
            self._touch(os.path.join(cache, "f%d.bin" % i))
        rules = [{"id": "cap", "name": "cap", "include": [cache + os.sep + "*"],
                  "risk": "low", "max_matches": 2}]
        results = hs_rules.scan_rules(rules)
        self.assertEqual(len(results), 1)
        self.assertLessEqual(len(results[0].paths), 2)
        ok, why = hs_rules.validate_rule(rules[0])
        self.assertTrue(ok, why)


# ---------------- A12 ----------------

class A12FrozenTaskTest(IsolatedEnvTest):
    def test_frozen_script_with_arguments(self):
        import auto_clean_runner as acr
        exe = os.path.join(self.root, "app.exe")
        self._touch(exe)
        script = '"%s" --auto-clean' % exe
        self.assertTrue(acr.validate_auto_clean_script(script, frozen=True)[0])
        self.assertFalse(acr.validate_auto_clean_script(script, frozen=False)[0])


# ---------------- A13 ----------------

class A13CtypesTest(IsolatedEnvTest):
    def test_all_ctypes_declared(self):
        import popup_blocker as pb
        from ctypes import wintypes
        self.assertEqual(pb._user32.GetWindowTextLengthW.argtypes,
                         [wintypes.HWND])
        self.assertTrue(pb._user32.GetWindowTextW.argtypes)
        self.assertTrue(pb._user32.EnumWindows.argtypes)
        self.assertTrue(pb._user32.PostMessageW.argtypes)
        self.assertEqual(pb._kernel32.OpenProcess.restype, wintypes.HANDLE)
        self.assertTrue(pb._kernel32.QueryFullProcessImageNameW.argtypes)
        self.assertTrue(pb._kernel32.CloseHandle.argtypes)


# ---------------- A14 ----------------

class A14DiskmapTest(IsolatedEnvTest):
    def test_delete_files_defaults_to_recycle(self):
        import diskmap
        p = os.path.join(self._safe_cache(), "dup.bin")
        self._touch(p, b"1234")
        with mock.patch.object(diskmap, "_send_to_recycle_bin",
                               return_value=(True, "ok")) as send:
            out = diskmap.DiskMapEngine().delete_files([p])
        self.assertEqual(out["deleted"], 1)
        self.assertEqual(out["recycled"], [p])
        self.assertTrue(os.path.exists(p))
        send.assert_called_once()

    def test_delete_files_guard_rejects_drive_root(self):
        import diskmap
        root = os.path.splitdrive(self.root)[0] + os.sep
        with mock.patch.object(diskmap, "_send_to_recycle_bin") as send:
            out = diskmap.DiskMapEngine().delete_files([root])
        self.assertEqual(out["deleted"], 0)
        self.assertTrue(out["failed"])
        send.assert_not_called()

    def test_temp_drive_root_not_safe_root(self):
        os.environ["TEMP"] = os.path.splitdrive(self.root)[0] + os.sep
        hs_pathguard.clear_cache()
        safe, _prot, _exc = hs_rules._roots()
        self.assertNotIn(hs_pathguard.norm(os.environ["TEMP"]), safe)


# ---------------- P2 ----------------

class P2MiscTest(IsolatedEnvTest):
    def test_rule_json_full_type_validation(self):
        d = os.path.join(self.root, "rules.json")
        with open(d, "w", encoding="utf-8") as f:
            json.dump([
                {"id": "ok", "include": ["%TEMP%\\x"], "risk": "low"},
                {"id": "bad", "include": 123},
                {"id": "bad2", "include": ["x"], "admin": "yes"},
                {"id": "bad3", "include": ["x"], "unknown": 1},
            ], f)
        rules, errors = hs_rules.load_rules_with_errors(d)
        self.assertEqual(len(rules), 1)
        self.assertEqual(len(errors), 3)
        self.assertEqual(len(hs_rules.load_rules(d)), 1)

    def test_manifest_restore_sets_flag_only_on_full_success(self):
        m = hs_safety.Manifest()
        q = os.path.join(os.environ["HESHU_QUARANTINE_ROOT"], "f.bin")
        self._touch(q, b"x")
        m.add_deleted(os.path.splitdrive(self.root)[0] + os.sep, 1, q)
        m.finish()
        ok, failed = hs_safety.Manifest.restore(m.sid)
        self.assertEqual(ok, 0)
        self.assertTrue(failed)
        data = hs_safety.Manifest.load(m.sid)
        self.assertFalse(data["restored"])

    def test_snapshot_record_and_restore(self):
        # 隔离环境把 SystemRoot 指向临时目录，而 Python 3.10 子进程初始化
        # （bcrypt 随机数）依赖真实 SystemRoot；还原命令要起子解释器，
        # 所以这一项临时换回宿主值，测完再恢复隔离值。
        real_root = self.old_env.get("SystemRoot")
        if real_root:
            os.environ["SystemRoot"] = real_root
        try:
            sid = hs_safety.record_original(
                "other", "unit", 1,
                restore_command=[sys.executable, "-c", "pass"])
            ok, msg = hs_safety.restore_original(sid)
        finally:
            os.environ["SystemRoot"] = os.path.join(self.root, "Windows")
        self.assertTrue(ok, msg)

    def test_common_cleanup_respects_guard(self):
        p = os.path.join(self._safe_cache(), "x.bin")
        self._touch(p, b"x")
        engine = CleanEngine(guard=lambda path: (False, "test guard"))
        self.assertEqual(engine.clean_directory_contents(self._safe_cache()), 0)
        self.assertTrue(os.path.exists(p))
        self.assertTrue(any("test guard" in why for _, why in engine.last_skipped))


if __name__ == "__main__":
    unittest.main()
