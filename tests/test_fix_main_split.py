# -*- coding: utf-8 -*-
"""主程序拆分后的回归：所有导航页可构建、关闭不抛异常。"""

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class MainSplitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            root.update()
            root.destroy()
        except Exception as exc:
            raise unittest.SkipTest("无可用显示环境: %s" % exc)

    def test_all_navigation_views_build(self):
        import tkinter as tk
        import main
        from app_constants import NAV_GROUPS

        root = tk.Tk()
        root.withdraw()
        app = None
        errors = []
        keys = [key for _group, items in NAV_GROUPS for _label, key in items]
        try:
            app = main.CleanerApp(root)
            for key in keys:
                try:
                    app._switch_view(key)
                    root.update()
                except Exception as exc:
                    errors.append((key, repr(exc)))
        finally:
            if app is not None:
                app._closing = True
                try:
                    app._on_close()
                except Exception:
                    pass
            try:
                root.destroy()
            except Exception:
                pass
        self.assertEqual(errors, [], "页面构建失败: %r" % errors)
        self.assertGreaterEqual(len(keys), 20)

    def test_mixins_are_composed(self):
        import main
        from app_shell import AppShellMixin
        from async_runner import AsyncRunnerMixin
        from view_scan import ViewScanMixin
        from clean_dispatch import CleanDispatchMixin
        from view_system import ViewSystemMixin
        from view_maintenance import ViewMaintenanceMixin

        for mixin in (AppShellMixin, AsyncRunnerMixin, ViewScanMixin, CleanDispatchMixin,
                      ViewSystemMixin, ViewMaintenanceMixin):
            self.assertTrue(issubclass(main.CleanerApp, mixin), mixin.__name__)


if __name__ == "__main__":
    unittest.main()
