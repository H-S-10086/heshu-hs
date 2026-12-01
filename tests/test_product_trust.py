# -*- coding: utf-8 -*-
"""产品版信任 / 策略 / 企业审计 / 设备页 / 设置页测试。

所有状态目录（LOCALAPPDATA / USERPROFILE / PROGRAMDATA / TEMP）都重定向到
tempfile，绝不触碰真实用户目录；页面用例在无显示环境自动 skip。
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
import hs_trust

_ENV_KEYS = ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PROGRAMDATA",
             "ALLUSERSPROFILE")


def read_text(path, encoding="utf-8"):
    with open(path, "r", encoding=encoding) as handle:
        return handle.read()


class TempHomeCase(unittest.TestCase):
    """把三套状态目录整体搬到 tempfile。"""

    def setUp(self):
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

    def state(self, *parts):
        return self.path("HeShuHS", *parts)

    def write_manifest(self, batch_id, started, freed=2048, restored=False):
        directory = self.state("manifests")
        os.makedirs(directory, exist_ok=True)
        payload = {
            "id": batch_id,
            "started": started,
            "seconds": 1.2,
            "freed": freed,
            "restored": restored,
            "deleted": [{"path": "C:\\tmp\\demo.bin", "size": freed,
                         "quarantine": "", "rollback": False}],
        }
        target = os.path.join(directory, batch_id + ".json")
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        return target


# ===========================================================================
# TrustStore
# ===========================================================================

class TrustStoreTest(TempHomeCase):
    def make(self, **kw):
        return hs_trust.TrustStore(path=self.path("trust", "trust.json"), **kw)

    def test_bind_hashes_id_and_never_stores_full_token(self):
        store = self.make()
        token = "TOKEN-abcdef0123456789"
        record = store.bind(token, "ANDROID-RAW-ID", "Pixel 8", "192.168.1.8")
        self.assertEqual(len(record["device_id"]), 32)
        self.assertTrue(all(c in "0123456789abcdef" for c in record["device_id"]))
        self.assertEqual(record["token_prefix"], token[:8])
        self.assertNotIn(token, record)
        raw = read_text(store.path)
        self.assertNotIn(token, raw)
        self.assertNotIn("ANDROID-RAW-ID", raw)

    def test_bind_same_device_updates_without_duplicating(self):
        store = self.make()
        store.bind("tokaaaaa111", "device-x", "旧名字", "10.0.0.1")
        store.bind("tokbbbbb222", "device-x", "新名字", "10.0.0.2")
        rows = store.list_devices()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "新名字")
        self.assertEqual(rows[0]["ip"], "10.0.0.2")
        self.assertEqual(rows[0]["token_prefix"], "tokbbbbb")

    def test_bind_empty_device_id_rejected(self):
        store = self.make()
        with self.assertRaises(ValueError):
            store.bind("tok", "   ", "x", "1.1.1.1")

    def test_new_device_callback_fires_once(self):
        seen = []
        store = self.make(on_new_device=seen.append)
        store.bind("token111111", "dev-1", "A", "10.0.0.1")
        store.bind("token222222", "dev-1", "A", "10.0.0.1")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["name"], "A")

    def test_default_permissions_mic_on_but_root_off(self):
        store = self.make()
        store.bind("token111111", "dev-1", "A", "10.0.0.1")
        self.assertTrue(store.is_allowed("dev-1", "files"))
        self.assertTrue(store.is_allowed("dev-1", "clipboard"))
        self.assertTrue(store.is_allowed("dev-1", "mic"))
        self.assertFalse(store.is_allowed("dev-1", "root"))

    def test_set_permissions_filters_unknown_and_revoke_disables(self):
        store = self.make()
        store.bind("token111111", "dev-1", "A", "10.0.0.1")
        self.assertTrue(store.set_permissions(
            "dev-1", {"mic": True, "clipboard": False, "root": True}))
        self.assertTrue(store.is_allowed("dev-1", "mic"))
        self.assertFalse(store.is_allowed("dev-1", "clipboard"))
        self.assertFalse(store.is_allowed("dev-1", "root"))
        self.assertTrue(store.revoke("dev-1"))
        self.assertFalse(store.is_allowed("dev-1", "mic"))
        record = store.get("dev-1")
        self.assertTrue(record["revoked"])
        self.assertFalse(any(record["permissions"].values()))

    def test_revoke_unknown_returns_false(self):
        store = self.make()
        self.assertFalse(store.revoke("not-exist"))
        self.assertFalse(store.set_permissions("not-exist", {"files": True}))
        self.assertFalse(store.touch("not-exist"))

    def test_revoke_is_sticky_until_reactivated(self):
        store = self.make()
        store.bind("token111111", "dev-1", "A", "10.0.0.1")
        store.revoke("dev-1")
        store.bind("token222222", "dev-1", "A", "10.0.0.2")
        self.assertFalse(store.is_allowed("dev-1", "files"))
        store.bind("token333333", "dev-1", "A", "10.0.0.3", reactivate=True)
        self.assertTrue(store.is_allowed("dev-1", "files"))
        self.assertTrue(store.is_allowed("dev-1", "mic"))

    def test_persistence_roundtrip(self):
        store = self.make()
        store.bind("token111111", "dev-1", "A", "10.0.0.1",
                   permissions={"files": True, "mic": True})
        again = hs_trust.TrustStore(path=store.path)
        record = again.get("dev-1")
        self.assertIsNotNone(record)
        self.assertTrue(record["permissions"]["mic"])
        self.assertTrue(again.is_allowed("dev-1", "mic"))

    def test_touch_updates_last_seen_and_ip(self):
        store = self.make()
        record = store.bind("token111111", "dev-1", "A", "10.0.0.1")
        first = record["last_seen"]
        time.sleep(0.01)
        self.assertTrue(store.touch("dev-1", "10.0.0.9"))
        again = store.get("dev-1")
        self.assertGreaterEqual(again["last_seen"], first)
        self.assertEqual(again["ip"], "10.0.0.9")

    def test_legacy_mapping_migrated_and_unknown_dropped(self):
        store = self.make()
        os.makedirs(os.path.dirname(store.path), exist_ok=True)
        legacy = {
            "devices": {
                "legacy-raw-id": {
                    "name": "旧手机",
                    "addr": "10.0.0.5",
                    "token": "FULLTOKEN-abcdefgh",
                    "perms": {"mic": 1},
                    "mystery": "drop-me",
                }
            }
        }
        hs_atomic.write_json(store.path, legacy)
        reloaded = hs_trust.TrustStore(path=store.path)
        rows = reloaded.list_devices()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["name"], "旧手机")
        self.assertEqual(row["ip"], "10.0.0.5")
        self.assertEqual(row["token_prefix"], "FULLTOKE")
        self.assertTrue(row["permissions"]["mic"])
        raw = read_text(store.path)
        self.assertNotIn("mystery", raw)
        self.assertNotIn("FULLTOKEN-abcdefgh", raw)
        self.assertEqual(store.load().count(), 1)

    def test_corrupt_file_recovers_empty(self):
        store = self.make()
        os.makedirs(os.path.dirname(store.path), exist_ok=True)
        with open(store.path, "wb") as handle:
            handle.write(b"{not json")
        reloaded = hs_trust.TrustStore(path=store.path)
        self.assertEqual(reloaded.count(), 0)
        reloaded.bind("token111111", "dev-1", "A", "10.0.0.1")
        self.assertEqual(reloaded.count(), 1)

    def test_normalize_device_id_is_stable_for_hashed_input(self):
        digest = hs_trust.normalize_device_id("android-id")
        self.assertEqual(len(digest), 32)
        self.assertEqual(hs_trust.normalize_device_id(digest), digest)
        self.assertEqual(hs_trust.normalize_device_id(""), "")

    def test_revoke_all_counts_active_only(self):
        store = self.make()
        store.bind("token111111", "dev-1", "A", "10.0.0.1")
        store.bind("token222222", "dev-2", "B", "10.0.0.2")
        store.revoke("dev-2")
        self.assertEqual(store.revoke_all(), 1)
        self.assertEqual(store.stats()["revoked"], 2)


# ===========================================================================
# Policy
# ===========================================================================

class PageGuiCase(TempHomeCase):
    """整类共用一个隐藏根窗口，避免反复建 Tk 触发 ttk 主题重建告警。"""

    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
            from tkinter import ttk
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("tkinter 不可用：%s" % exc)
        try:
            cls.root = tk.Tk()
        except Exception as exc:  # pragma: no cover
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
        self.answer = True
        self.frame = self.tk.Frame(self.root)
        self.frame.pack()
        self.page = None
        self.app = self._fake_app()

    def tearDown(self):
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
                fill = kw.pop("fill", "x")
                padx = kw.pop("padx", 20)
                pady = kw.pop("pady", (0, 10))
                frame = tk.Frame(parent, bg=theme.CARD_BG,
                                 highlightbackground=theme.BORDER,
                                 highlightthickness=1, **kw)
                frame.pack(fill=fill, padx=padx, pady=pady)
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

            def run_async(self, work, on_done=None, on_progress=None):
                try:
                    result = work(on_progress or (lambda *_a: None))
                except Exception as exc:
                    result = exc
                if on_done is not None:
                    on_done(result)
                return result

        return FakeApp()


class DevicesPageTest(PageGuiCase):
    def _build(self, store):
        import page_devices
        page = page_devices.DevicesPage(self.app, self.frame, store=store)
        page.build()
        self.page = page
        return page

    def test_empty_state(self):
        store = hs_trust.TrustStore(path=self.path("trust", "trust.json"))
        page = self._build(store)
        self.assertEqual(page.devices, [])
        self.assertEqual(page.empty_label.winfo_manager(), "pack")
        self.assertIn("0 台", page.summary.cget("text"))

    def test_lists_device_with_permission_text(self):
        store = hs_trust.TrustStore(path=self.path("trust", "trust.json"))
        store.bind("token111111", "dev-1", "Pixel", "10.0.0.7",
                   permissions={"files": True, "clipboard": True, "mic": False})
        page = self._build(store)
        ids = page.tree.get_children()
        self.assertEqual(len(ids), 1)
        values = page.tree.item(ids[0], "values")
        self.assertEqual(values[0], "Pixel")
        self.assertIn("文件传输", str(values[4]))
        self.assertNotIn("麦克风", str(values[4]))
        self.assertEqual(values[5], "已信任")
        self.assertEqual(page.empty_label.winfo_manager(), "")

    def test_new_device_notification(self):
        store = hs_trust.TrustStore(path=self.path("trust", "trust.json"))
        page = self._build(store)
        store.bind("token111111", "dev-9", "新手机", "10.0.0.9")
        self.root.update()
        titles = [msg[1] for msg in self.messages]
        self.assertIn("发现新设备", titles)
        self.assertEqual(len(page.tree.get_children()), 1)

    def test_revoke_selected(self):
        store = hs_trust.TrustStore(path=self.path("trust", "trust.json"))
        store.bind("token111111", "dev-1", "Pixel", "10.0.0.7")
        page = self._build(store)
        page.tree.selection_set(page.tree.get_children()[0])
        self.assertTrue(page.revoke_selected())
        self.assertFalse(store.is_allowed("dev-1", "files"))
        values = page.tree.item(page.tree.get_children()[0], "values")
        self.assertEqual(values[5], "已吊销")

    def test_apply_permissions_without_dialog(self):
        store = hs_trust.TrustStore(path=self.path("trust", "trust.json"))
        store.bind("token111111", "dev-1", "Pixel", "10.0.0.7")
        page = self._build(store)
        self.assertTrue(page._apply_permissions("dev-1", {"mic": True}))
        self.assertTrue(store.is_allowed("dev-1", "mic"))


class SettingsPageTest(PageGuiCase):
    def _build(self, config=None):
        import page_settings
        cfg = config or hs_config.Config(
            path=self.path("cfg", "config.json"), debounce=0)
        page = page_settings.SettingsPage(self.app, self.frame, config=cfg)
        page.build()
        self.page = page
        return page

    def test_build_has_all_tabs(self):
        page = self._build()
        titles = [page.notebook.tab(tab, "text")
                  for tab in page.notebook.tabs()]
        self.assertEqual(len(titles), 4)
        for expected in ("外观与语言", "隐私", "清理", "实验"):
            self.assertIn(expected, titles)

    def test_telemetry_and_clipboard_written_to_config(self):
        cfg = hs_config.Config(path=self.path("cfg", "config.json"), debounce=0)
        page = self._build(cfg)
        page._vars["telemetry"].set(True)
        page._on_telemetry()
        self.assertTrue(cfg.get("telemetry"))
        page._vars["clipboard_limit"].set("5")
        page._on_clipboard_limit()
        self.assertEqual(cfg.get("clipboard_limit"), 10)
        page._vars["undo_days"].set("15")
        page._on_undo_days()
        self.assertEqual(cfg.get("undo_days"), 15)

    def test_notify_days_and_quota_extra(self):
        import page_settings
        page = self._build()
        page._vars["notify_days"].set("30")
        page._on_notify_days()
        page._vars["quarantine_quota"].set("40")
        page._on_quarantine_quota()
        extra = page_settings.load_extra()
        self.assertEqual(extra["notify_days"], 30)
        self.assertEqual(extra["quarantine_quota_gb"], 40)

    def test_theme_system_falls_back_to_extra_pref(self):
        import page_settings
        page = self._build()
        page._vars["theme"].set("system")
        page._on_theme()
        extra = page_settings.load_extra()
        self.assertEqual(extra["theme_pref"], "system")


if __name__ == "__main__":
    unittest.main()
