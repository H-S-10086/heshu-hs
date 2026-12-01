# -*- coding: utf-8 -*-
"""产品 UX 模块测试：i18n / theme / onboarding / tray / hotkey / shellmenu。

隔离策略
--------
* 所有配置写入都在 ``tempfile`` 中完成（LOCALAPPDATA / USERPROFILE 重定向）。
* 注册表测试全部走 mock，**绝不**触碰真实 ``HKCU``。
* 托盘 / 热键只测失败降级与纯逻辑，不在 CI 里注册真实热键。
"""

import contextlib
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app_constants
import hs_config
import hs_hotkey
import hs_i18n
import hs_onboarding
import hs_shellmenu
import hs_theme
import hs_tray

_ENV_KEYS = ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP")


class TempHomeCase(unittest.TestCase):
    """把配置目录搬到临时目录的基类。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = self._tmp.name
        self._old_env = {key: os.environ.get(key) for key in _ENV_KEYS}
        for key in _ENV_KEYS:
            os.environ[key] = self.home
        hs_i18n._forget_config()
        hs_onboarding._forget_config()
        hs_i18n.set_language("zh")

    def tearDown(self):
        hs_i18n._forget_config()
        hs_onboarding._forget_config()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        with hs_i18n.LOCK:
            hs_i18n._language = "zh"
        self._tmp.cleanup()

    def config(self, name="config.json"):
        return hs_config.Config(path=os.path.join(self.home, name), debounce=0)


# ======================================================================
# i18n
# ======================================================================

class I18nTest(TempHomeCase):

    def test_default_language_and_chinese_text(self):
        self.assertEqual(hs_i18n.get_language(), "zh")
        self.assertEqual(hs_i18n.t("page.undo.title"), "撤销与时间线")

    def test_switch_language_to_english(self):
        self.assertEqual(hs_i18n.set_language("en"), "en")
        self.assertEqual(hs_i18n.get_language(), "en")
        self.assertEqual(hs_i18n.t("page.devices.title"), "Device Trust")

    def test_unknown_key_returns_key(self):
        self.assertEqual(hs_i18n.t("no.such.key"), "no.such.key")
        self.assertEqual(hs_i18n.t(""), "")

    def test_missing_in_english_falls_back_to_chinese(self):
        hs_i18n.set_language("en")
        hs_i18n._ZH["test.zh.only"] = "仅中文"
        try:
            self.assertEqual(hs_i18n.t("test.zh.only"), "仅中文")
        finally:
            hs_i18n._ZH.pop("test.zh.only", None)

    def test_placeholder_formatting(self):
        hs_i18n.set_language("zh")
        text = hs_i18n.t("hotkey.registered", seq="ctrl+alt+h")
        self.assertIn("ctrl+alt+h", text)
        self.assertNotIn("{seq}", text)
        hs_i18n.set_language("en")
        self.assertIn("ctrl+alt+h", hs_i18n.t("hotkey.hint", seq="ctrl+alt+h"))

    def test_bad_placeholder_does_not_raise(self):
        self.assertEqual(hs_i18n.t("hotkey.registered"), "热键已注册：{seq}")
        self.assertTrue(hs_i18n.t("error.generic", other=1))

    def test_underscore_alias(self):
        self.assertIs(hs_i18n._, hs_i18n.t)
        self.assertEqual(hs_i18n._("app.ready"), "就绪")

    def test_nav_labels_cover_all_items(self):
        from app_constants import NAV_GROUPS
        keys = [key for _group, items in NAV_GROUPS for _text, key in items]
        self.assertGreaterEqual(len(hs_i18n.NAV_LABELS), 25)
        for key in keys:
            self.assertIn(key, hs_i18n.NAV_LABELS)
        for key, item in hs_i18n.NAV_LABELS.items():
            self.assertTrue(item["zh"].strip(), key)
            self.assertTrue(item["en"].strip(), key)
            self.assertIn("nav." + key, hs_i18n._ZH)
            self.assertIn("nav." + key, hs_i18n._EN)

    def test_nav_groups_translation_does_not_mutate_input(self):
        source = [("清理", [("🏠  首页", "home")])]
        zh = hs_i18n.nav_groups(source, "zh")
        en = hs_i18n.nav_groups(source, "en")
        self.assertEqual(zh[0][1][0][1], "home")
        self.assertEqual(en[0][0], "Cleanup")
        self.assertEqual(en[0][1][0][0], hs_i18n.NAV_LABELS["home"]["en"])
        self.assertEqual(source[0][0], "清理")

    def test_english_dictionary_is_complete(self):
        self.assertEqual(hs_i18n.missing_keys("en"), [])
        self.assertEqual(hs_i18n.extra_keys("en"), [])
        self.assertGreater(len(hs_i18n._ZH), 80)

    def test_language_persisted_to_config(self):
        hs_i18n.set_language("en")
        cfg = hs_config.Config(path=hs_config.default_path(), debounce=0)
        self.assertEqual(cfg.get("language"), "en")
        hs_i18n.set_language("zh")
        cfg = hs_config.Config(path=hs_config.default_path(), debounce=0)
        self.assertEqual(cfg.get("language"), "zh")

    def test_normalize_language_aliases(self):
        self.assertEqual(hs_i18n.normalize_language("zh-CN"), "zh")
        self.assertEqual(hs_i18n.normalize_language("EN_us"), "en")
        self.assertIsNone(hs_i18n.normalize_language("fr"))
        self.assertIsNone(hs_i18n.normalize_language(None))
        with self.assertRaises(ValueError):
            hs_i18n.set_language("fr")

    def test_thread_safety(self):
        errors = []

        def worker(code):
            try:
                for _ in range(20):
                    hs_i18n.set_language(code)
                    hs_i18n.t("page.rules.title")
                    hs_i18n.nav_text("home")
            except Exception as exc:      # pragma: no cover - 失败才断言
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(code,))
                   for code in ("zh", "en", "zh", "en")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(errors, [])
        self.assertIn(hs_i18n.get_language(), ("zh", "en"))


# ======================================================================
# theme
# ======================================================================

class ThemeTest(unittest.TestCase):

    def setUp(self):
        hs_theme.set_theme("light")
        self._original = {attr: getattr(app_constants.Theme, attr)
                          for attr in hs_theme._THEME_ATTRS}

    def tearDown(self):
        for attr, value in self._original.items():
            setattr(app_constants.Theme, attr, value)
        hs_theme.set_theme("light")

    def test_palette_covers_all_theme_attributes(self):
        missing = [attr for attr in hs_theme._THEME_ATTRS
                   if attr not in hs_theme.palette("light")]
        self.assertEqual(missing, [])
        self.assertEqual(hs_theme.palette("light")["MODE"], "light")
        self.assertEqual(hs_theme.palette("dark")["MODE"], "dark")
        self.assertNotEqual(hs_theme.palette("light")["BG"],
                            hs_theme.palette("dark")["BG"])

    def test_set_theme_dark_mutates_theme_class(self):
        actual = hs_theme.set_theme("dark")
        self.assertEqual(actual, "dark")
        self.assertEqual(app_constants.Theme.BG, hs_theme.DARK["BG"])
        self.assertTrue(hs_theme.is_dark())

    def test_set_theme_light_restores(self):
        hs_theme.set_theme("dark")
        self.assertEqual(hs_theme.set_theme("light"), "light")
        self.assertFalse(hs_theme.is_dark())
        self.assertEqual(app_constants.Theme.BG, self._original["BG"])

    def test_system_mode_resolves_to_actual(self):
        with mock.patch.object(hs_theme, "detect_system", return_value="dark"):
            actual = hs_theme.set_theme("system")
            self.assertTrue(hs_theme.is_dark())
        self.assertEqual(actual, "dark")
        self.assertEqual(hs_theme.current_mode(), "system")

    def test_invalid_mode_raises(self):
        with self.assertRaises(ValueError):
            hs_theme.set_theme("neon")
        with self.assertRaises(ValueError):
            hs_theme.set_theme(None)

    def test_apply_ttk_bad_master_returns_false(self):
        self.assertFalse(hs_theme.apply_ttk(_BrokenMaster()))

    def test_apply_ttk_with_real_root(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as exc:      # 无显示环境
            self.skipTest("no display: %s" % exc)
        try:
            root.withdraw()
            self.assertTrue(hs_theme.apply_ttk(root))
        finally:
            root.destroy()

    def test_import_does_not_change_theme(self):
        before = app_constants.Theme.BG
        import importlib
        importlib.reload(hs_theme)
        self.assertEqual(app_constants.Theme.BG, before)
        self.assertEqual(hs_theme.current_mode(), "light")


class _BrokenMaster(object):
    """没有 .tk 属性的假 master，用于验证 ttk 失败降级。"""

    tk = None


# ======================================================================
# onboarding
# ======================================================================

class OnboardingTest(TempHomeCase):

    def test_needed_true_for_fresh_config(self):
        cfg = self.config()
        self.assertTrue(hs_onboarding.needed(cfg))

    def test_mark_done_disables_wizard(self):
        cfg = self.config()
        self.assertTrue(hs_onboarding.mark_done(cfg))
        self.assertFalse(hs_onboarding.needed(cfg))
        self.assertTrue(cfg.get("onboarding_done"))

    def test_apply_default_choices_is_privacy_safe(self):
        cfg = self.config()
        written = hs_onboarding.apply_choices({}, cfg)
        self.assertIn("telemetry", written)
        self.assertFalse(cfg.get("telemetry"))
        self.assertTrue(cfg.get("onboarding_done"))
        self.assertEqual(cfg.get("undo_days"), 7)

    def test_apply_choices_clamps_undo_days(self):
        cfg = self.config()
        hs_onboarding.apply_choices({"undo_days": 9999}, cfg)
        self.assertEqual(cfg.get("undo_days"), 365)
        hs_onboarding.apply_choices({"undo_days": -5}, cfg)
        self.assertEqual(cfg.get("undo_days"), 1)

    def test_apply_choices_system_theme_is_resolved(self):
        cfg = self.config()
        with mock.patch.object(hs_theme, "detect_system", return_value="dark"):
            hs_onboarding.apply_choices({"theme": "system", "language": "en"}, cfg)
        self.assertEqual(cfg.get("theme"), "dark")
        self.assertEqual(cfg.get("language"), "en")

    def test_run_without_display_is_noop(self):
        cfg = self.config()
        called = []
        shown = hs_onboarding.run(None, lambda done: called.append(done), cfg)
        self.assertFalse(shown)
        self.assertEqual(called, [])
        self.assertTrue(hs_onboarding.needed(cfg))

    def test_run_when_already_done_calls_back_false(self):
        cfg = self.config()
        hs_onboarding.mark_done(cfg)
        called = []
        shown = hs_onboarding.run(None, lambda done: called.append(done), cfg)
        self.assertFalse(shown)
        self.assertEqual(called, [False])

    def test_class_wrapper_matches_module(self):
        cfg = self.config()
        self.assertEqual(hs_onboarding.Onboarding.needed(cfg), True)
        self.assertEqual(hs_onboarding.Onboarding.apply_choices({}, cfg),
                         hs_onboarding.apply_choices({}, cfg))


# ======================================================================
# tray
# ======================================================================

class _DummyApp(object):
    def __init__(self, root=None):
        self.root = root


class TrayTest(unittest.TestCase):

    def test_unavailable_platform_returns_false(self):
        with mock.patch.object(hs_tray, "available", return_value=False):
            tray = hs_tray.TrayIcon(_DummyApp())
            self.assertFalse(tray.start())
            self.assertFalse(tray.running)

    def test_start_without_win32_bindings_returns_false(self):
        with mock.patch.object(hs_tray, "_api", return_value=None):
            tray = hs_tray.TrayIcon(_DummyApp())
            self.assertFalse(tray.start())

    def test_stop_before_start_is_safe(self):
        tray = hs_tray.TrayIcon(_DummyApp())
        tray.stop()
        tray.stop()
        self.assertFalse(tray.running)

    def test_actions_degrade_without_root(self):
        tray = hs_tray.TrayIcon(_DummyApp())
        self.assertFalse(tray._action_open())
        self.assertFalse(tray._action_scan())
        self.assertFalse(tray._action_exit())

    def test_call_ui_uses_root_after(self):
        scheduled = []

        class Root(object):
            def after(self, delay, func):
                scheduled.append((delay, func))

        tray = hs_tray.TrayIcon(_DummyApp(root=Root()))
        self.assertTrue(tray._call_ui(lambda: None))
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][0], 0)

    def test_tooltip_falls_back_to_chinese(self):
        self.assertEqual(hs_tray._text("tray.open"), "打开主窗口")
        self.assertEqual(hs_tray._text("tray.unknown.key"), "tray.unknown.key")


# ======================================================================
# hotkey
# ======================================================================

class HotkeyTest(unittest.TestCase):

    def test_parse_basic_combination(self):
        self.assertEqual(hs_hotkey.parse("ctrl+alt+h"),
                         (hs_hotkey.MOD_CONTROL | hs_hotkey.MOD_ALT, ord("H")))
        self.assertEqual(hs_hotkey.parse("Shift+Win+1")[0],
                         hs_hotkey.MOD_SHIFT | hs_hotkey.MOD_WIN)

    def test_parse_function_and_named_keys(self):
        self.assertEqual(hs_hotkey.parse("ctrl+f1")[1], 0x70)
        self.assertEqual(hs_hotkey.parse("ctrl+f12")[1], 0x7B)
        self.assertEqual(hs_hotkey.parse("alt+space")[1], 0x20)

    def test_parse_invalid_combinations(self):
        for bad in ("", "h", "ctrl", "ctrl+", "ctrl+alt+h+j", "ctrl+alt+?"):
            with self.assertRaises(ValueError, msg=bad):
                hs_hotkey.parse(bad)

    def test_start_unsupported_platform(self):
        with mock.patch.object(hs_hotkey, "available", return_value=False):
            hotkey = hs_hotkey.Hotkey(_DummyApp(), "ctrl+alt+h")
            self.assertFalse(hotkey.start())
            self.assertEqual(hotkey.error, "unsupported-platform")

    def test_start_without_win32_bindings(self):
        with mock.patch.object(hs_hotkey, "_api", return_value=None):
            hotkey = hs_hotkey.Hotkey(_DummyApp())
            self.assertFalse(hotkey.start())

    def test_invalid_sequence_does_not_raise(self):
        hotkey = hs_hotkey.Hotkey(_DummyApp(), "ctrl+alt+???")
        self.assertFalse(hotkey.start())
        self.assertTrue(hotkey.error)

    def test_fire_invokes_callback(self):
        seen = []
        hotkey = hs_hotkey.Hotkey(_DummyApp(), "ctrl+alt+h",
                                  callback=lambda seq: seen.append(seq))
        hotkey._fire()
        self.assertEqual(seen, ["ctrl+alt+h"])

    def test_stop_without_start_is_safe(self):
        hotkey = hs_hotkey.Hotkey(_DummyApp())
        hotkey.stop()
        self.assertFalse(hotkey.running)


# ======================================================================
# shellmenu（注册表全部 mock）
# ======================================================================

class _FakeKey(dict):
    pass


class _FakeRegistry(object):
    def __init__(self):
        self.store = {}

    @contextlib.contextmanager
    def create(self, path):
        yield self.store.setdefault(path, _FakeKey())

    @contextlib.contextmanager
    def open(self, path):
        if path not in self.store:
            raise FileNotFoundError(path)
        yield self.store[path]

    def set_value(self, key, name, value):
        key[name] = value

    def delete(self, path):
        if path not in self.store:
            raise FileNotFoundError(path)
        self.store.pop(path)


class ShellMenuTest(unittest.TestCase):

    def setUp(self):
        self.fake = _FakeRegistry()
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.exe = os.path.join(self._tmp.name, "heshu.exe")
        with open(self.exe, "wb") as handle:
            handle.write(b"MZ")
        self.patches = [
            mock.patch.object(hs_shellmenu, "IS_WINDOWS", True),
            mock.patch.object(hs_shellmenu, "_create_key", self.fake.create),
            mock.patch.object(hs_shellmenu, "_open_key", self.fake.open),
            mock.patch.object(hs_shellmenu, "_delete_key", self.fake.delete),
            mock.patch.object(hs_shellmenu, "_set_value", self.fake.set_value),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self._tmp.cleanup()

    def test_install_writes_expected_registry_values(self):
        self.assertTrue(hs_shellmenu.install_send_to_phone(self.exe))
        key = self.fake.store[hs_shellmenu.KEY_PATH]
        self.assertEqual(key[""], "发送到合枢 HS 手机")
        self.assertEqual(key["MultiSelectModel"], "Player")
        self.assertTrue(key["Icon"].endswith("heshu.exe"))
        command = self.fake.store[hs_shellmenu.COMMAND_PATH][""]
        self.assertTrue(command.startswith('"'))
        self.assertIn('--send-to-phone "%1"', command)

    def test_install_then_is_installed_then_uninstall(self):
        self.assertFalse(hs_shellmenu.is_installed())
        self.assertTrue(hs_shellmenu.install_send_to_phone(self.exe))
        self.assertTrue(hs_shellmenu.is_installed())
        self.assertTrue(hs_shellmenu.uninstall_send_to_phone())
        self.assertFalse(hs_shellmenu.is_installed())
        self.assertEqual(self.fake.store, {})

    def test_install_rejects_invalid_path(self):
        self.assertFalse(hs_shellmenu.install_send_to_phone(""))
        self.assertFalse(hs_shellmenu.install_send_to_phone(None))
        self.assertFalse(hs_shellmenu.install_send_to_phone("   "))
        self.assertEqual(self.fake.store, {})

    def test_uninstall_when_missing_is_ok(self):
        self.assertTrue(hs_shellmenu.uninstall_send_to_phone())

    def test_non_windows_is_noop_and_never_touches_registry(self):
        with mock.patch.object(hs_shellmenu, "IS_WINDOWS", False), \
                mock.patch.object(hs_shellmenu, "_create_key",
                                  side_effect=AssertionError("must not call")):
            self.assertFalse(hs_shellmenu.install_send_to_phone(self.exe))
            self.assertFalse(hs_shellmenu.is_installed())
            self.assertFalse(hs_shellmenu.uninstall_send_to_phone())

    def test_argv_helpers(self):
        self.assertTrue(hs_shellmenu.is_send_to_phone_argv(
            ["--send-to-phone", "C:/a.txt"]))
        self.assertFalse(hs_shellmenu.is_send_to_phone_argv(["--auto-clean"]))
        self.assertEqual(hs_shellmenu.extract_send_paths(
            ["--send-to-phone", "C:/a.txt", "--send-to-phone", "C:/b.txt"]),
            ["C:/a.txt", "C:/b.txt"])
        self.assertEqual(hs_shellmenu.extract_send_paths([]), [])


# ======================================================================
# 导入安全
# ======================================================================

class ImportSafetyTest(unittest.TestCase):

    def test_all_ux_modules_import_standalone(self):
        names = ["hs_i18n", "hs_theme", "hs_onboarding",
                 "hs_tray", "hs_hotkey", "hs_shellmenu"]
        code = "import " + ", ".join(names) + "; print('ok')"
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
