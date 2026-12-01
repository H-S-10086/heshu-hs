# -*- coding: utf-8 -*-
"""
合枢 HS - 主程序
面向 Windows 的空间清理、设备连续与本地优先的电脑管家。

已整合的引擎模块：
    scanner            垃圾扫描（系统垃圾 / 微信 / QQ / 隐私痕迹 / 大文件）
    cleaner            清理执行（目录清空 / 回收站 / 休眠 / 虚拟内存 / 碎片整理 / 压缩）
    diskmap            磁盘空间分析（Treemap / 目录树 / 文件类型 / 重复文件）
    sysreclaim         深层空间回收（Windows.old / WinSxS / 旧驱动 / 还原点 / 空文件夹 / 右键菜单）
    software_manager   软件管理（卸载 / 残留扫描 / 软件搬家）
    registry_cleaner   注册表清理（无效项 / 备份还原 / 还原点 / 隐私开关）
    startup_manager    启动项与服务管理（自启项 / 服务 / 计划任务 / 开机耗时）
    hardware_info      硬件信息与磁盘健康（温度 / SMART / TRIM / 电池）
    network_tools      网络工具（网络信息 / LSP 修复 / hosts / 连通性诊断）
    shredder           文件粉碎与空闲空间擦除
    popup_blocker      弹窗拦截
    health             一键体检评分

UI 页面模块（各自独立，通过 build(app, parent) 挂载）：
    page_diskmap / page_disktrend / page_drivers / page_link /
    page_popup / page_registry / page_shredder / page_software /
    page_startup / page_systeminfo / page_transfer / page_virtual
"""

import os
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from scanner import ScanEngine, format_size
from cleaner import CleanEngine
from app_constants import (Theme, NAV_GROUPS, WINAPP2_RULES, BUILTIN_RULES_PATH,
                           get_size_safe, _try_import, _disktrend_mod)
from scan_jobs import SCAN_JOBS
from app_shell import AppShellMixin
from async_runner import AsyncRunnerMixin
from view_scan import ViewScanMixin
from clean_dispatch import CleanDispatchMixin
from view_system import ViewSystemMixin
from view_maintenance import ViewMaintenanceMixin
import hs_log
import hs_config
import hs_crash
import hs_trust
import hs_theme
import hs_tray
import hs_hotkey
import hs_onboarding
import hs_shellmenu
import hs_i18n

hs_log.setup()
hs_log.install_excepthook()
hs_crash.install()


class CleanerApp(AppShellMixin, AsyncRunnerMixin, ViewScanMixin,
                 CleanDispatchMixin, ViewSystemMixin, ViewMaintenanceMixin):
    def __init__(self, root):
        self.root = root
        self.root.title("合枢 HS - 电脑清理与设备互联")
        self.root.geometry("1200x800")
        self.root.minsize(1050, 700)

        # 配置、主题、语言必须在建 UI 之前就位
        try:
            self.config = hs_config.Config(debounce=0)
        except Exception:
            self.config = None
            hs_log.log_exception("加载配置失败，使用默认值")
        # 字体缩放要早于主题/控件：ttk 样式的基准字号也会一起缩放
        try:
            import hs_fonts
            hs_fonts.install(
                self.root,
                self.config.get("ui_font_percent", 100)
                if self.config is not None else 100)
        except Exception:
            hs_log.log_exception("应用字体缩放失败")
        try:
            theme_pref = (self.config.get("theme", "light")
                          if self.config is not None else "light")
            hs_theme.set_theme(theme_pref)
            hs_theme.apply_ttk(root)
        except Exception:
            hs_log.log_exception("应用主题失败")
        try:
            lang = (self.config.get("language", "zh")
                    if self.config is not None else "zh")
            hs_i18n.set_language(lang)
        except Exception:
            pass
        self.root.configure(bg=Theme.BG)

        # 设备信任
        try:
            self.trust_store = hs_trust.TrustStore(
                on_new_device=self._on_new_device)
        except Exception:
            self.trust_store = None
            hs_log.log_exception("设备信任库不可用")
        try:
            import page_transfer
            page_transfer.set_shared_trust_store(self.trust_store)
        except Exception:
            pass

        # 扫描/清理状态
        self.scan_engine = ScanEngine()
        # 普通文件删除默认进入隔离区，可从设置或环境变量关闭
        quarantine_default = os.environ.get("HESHU_QUARANTINE", "1") != "0"
        self.clean_engine = CleanEngine(quarantine=quarantine_default)
        self.scan_results = []
        self.scanning = False
        self.cleaning = False
        # 各扫描入口的结果互相独立；切页回来后恢复对应入口的进度/结果
        self._scan_results_by_job = {}
        self.scan_running_job = ""
        self.scan_progress = (0, "")
        self._scan_cancelled = False
        self.clean_progress = (0, "")
        self.clean_job_key = ""
        self.scan_job_key = "quick"
        self._progress_value = 0
        self._active_engine = None       # 当前真正运行的扫描引擎（停止按钮使用）
        self._async_tasks = []            # 运行中的线程引用，退出时统一回收
        self.current_page = None          # 当前挂载的页面实例

        # 供页面模块使用的接口别名
        self.THEME = Theme
        self.format_size = staticmethod(format_size)

        self._build_ui()
        try:
            self.apply_font_scale()
        except Exception:
            pass

        # 关闭窗口时释放后台资源（如手机互传占用的端口）
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # 启动后在后台记录一次磁盘占用快照（用于"磁盘占用趋势"功能）
        self.root.after(800, lambda: self._record_disk_snapshot("启动"))

        # 手机连接请求可能在任意页面到达：由主窗口统一轮询弹窗
        self._closing = False
        self._link_req_dialog_open = False
        self._mic_dialog_open = False
        self.root.after(1000, self._poll_link_requests)

        # 托盘 / 全局热键 / 首次引导 / 右键菜单（失败均静默降级）
        self.tray = hs_tray.TrayIcon(self)
        if self.config is None or self.config.get("tray_enabled", True):
            try:
                self.tray.start()
            except Exception:
                hs_log.log_exception("托盘启动失败")
        self.hotkey = hs_hotkey.Hotkey(
            self, (self.config.get("hotkey", "ctrl+alt+h")
                   if self.config is not None else "ctrl+alt+h"))
        try:
            self.hotkey.start()
        except Exception:
            hs_log.log_exception("全局热键注册失败")
        self.root.after(300, self._maybe_onboarding)

    def _maybe_onboarding(self):
        try:
            hs_onboarding.run(self.root, self._after_onboarding, self.config)
        except Exception:
            hs_log.log_exception("首次引导失败")

    def _after_onboarding(self, choices=None):
        if choices and self.config is not None:
            try:
                self.config.update(choices)
                self.config.save()
            except Exception:
                pass

    def _on_new_device(self, device):
        """新设备首次绑定：状态栏提示 + 非阻塞弹窗。"""
        name = (device or {}).get("name") or (device or {}).get("id") or "新设备"
        try:
            self.set_status("新设备已配对：%s（可在「设备信任」中管理权限）" % name)
        except Exception:
            pass
        try:
            messagebox.showinfo(
                "新设备已配对",
                "「%s」已与本机建立信任关系。\n\n"
                "可在「设备与信任」页查看权限、最后在线时间或随时吊销。" % name,
                parent=self.root)
        except Exception:
            pass

    def show_window(self):
        """从托盘/热键恢复主窗口。"""
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            self.root.attributes("-topmost", True)
            self.root.after(200, lambda: self.root.attributes("-topmost", False))
        except Exception:
            pass

    def _poll_link_requests(self):
        """
        不管当前停留在哪个页面，都及时弹出手机的连接确认框。

        连接请求原本只在「设备协同」页轮询，用户在「手机互传」页时会漏掉；
        这里挂在主窗口上，两个页面（以及其它页面）都能收到。
        """
        if getattr(self, "_closing", False):
            return
        try:
            import page_transfer
            link = page_transfer.peek_shared_link()
        except Exception:
            link = None

        if link is not None and link.is_running() and not self._link_req_dialog_open:
            try:
                reqs = link.pending_connect_requests()
            except Exception:
                reqs = []
            if reqs:
                req = reqs[0]
                self._link_req_dialog_open = True
                try:
                    allow = messagebox.askyesno(
                        "设备请求连接",
                        "「%s」（%s）请求连接这台电脑。\n\n"
                        "允许后它会出现在「已连接设备」里，可以互发消息和文件。\n\n"
                        "是否允许？" % (req.get("device", "手机"), req.get("addr", "")),
                        parent=self.root)
                finally:
                    self._link_req_dialog_open = False
                try:
                    _ok, msg = link.respond_connect_request(req.get("reqId"), bool(allow))
                    self.set_status(msg)
                except Exception:
                    pass

        # 手机麦克风请求：同样由主窗口统一确认，切换页面不会丢
        if link is not None and link.is_running() and not self._mic_dialog_open:
            try:
                mic_reqs = link.pending_mic_requests()
            except Exception:
                mic_reqs = []
            if mic_reqs:
                req = mic_reqs[0]
                self._mic_dialog_open = True
                try:
                    allow = messagebox.askyesno(
                        "手机麦克风请求",
                        "「%s」请求使用电脑声卡播放手机麦克风。\n\n"
                        "允许后才会打开声卡并开始转播；声音不落盘。\n\n是否允许？"
                        % req.get("device", "手机"),
                        parent=self.root)
                finally:
                    self._mic_dialog_open = False
                try:
                    ok, msg = link.confirm_mic(req.get("requestId"), bool(allow))
                    self.set_status(msg)
                    if allow and ok:
                        status = link.mic_status() or {}
                        if status.get("needs_confirmation"):
                            mix_ok = messagebox.askyesno(
                                "立体声混音确认",
                                "当前没有检测到虚拟麦克风，若回退到「立体声混音」，"
                                "电脑正在播放的声音也会被一并送入对端。\n\n是否仍要开启？",
                                parent=self.root)
                            mix_ok, mix_msg = link.confirm_stereo_mix_route(
                                bool(mix_ok))
                            self.set_status(mix_msg or msg)
                except Exception:
                    pass

        try:
            self.root.after(1000, self._poll_link_requests)
        except Exception:
            pass

    def _on_close(self):
        """退出前清理后台资源：定时器、后台线程、网络服务与日志。"""
        self._closing = True
        if self._active_engine is not None:
            try:
                self._active_engine.stop()
            except Exception:
                pass
        try:
            import page_transfer
            page_transfer.stop_hotspot()
            page_transfer.stop_shared_engine()
        except Exception:
            hs_log.log_exception("停止共享传输服务失败")
        for t in list(self._async_tasks):
            if t is not threading.current_thread():
                # daemon 线程无法强制 join 太久，给一小段时间让文件句柄正常收尾
                try:
                    t.join(timeout=0.2)
                except Exception:
                    pass
        for name in ("hotkey", "tray"):
            obj = getattr(self, name, None)
            try:
                if obj is not None:
                    obj.stop()
            except Exception:
                pass
        try:
            if getattr(self, "config", None) is not None:
                self.config.flush()
        except Exception:
            pass
        try:
            hs_crash.mark_clean()
        except Exception:
            pass
        try:
            hs_log.shutdown()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def _record_disk_snapshot(self, reason="启动", force=False):
        """在后台记录一次系统盘占用快照（不影响启动速度）"""
        if not _disktrend_mod:
            return

        def work(_progress_cb):
            try:
                engine = _disktrend_mod.DiskTrendEngine()
                return engine.record_snapshot("C", force=force, reason=reason)
            except Exception:
                return None

        def on_done(result):
            if result and result.get("recorded"):
                self.set_status(result.get("message", ""))

        self.run_async(work, on_done=on_done)

    def _clear_content(self):
        for w in self.content.winfo_children():
            w.destroy()
        try:
            self._scroll_content_to_top()
        except Exception:
            pass

    def _switch_view(self, key):
        self.current_key = key
        self._highlight_nav(key)
        self._clear_content()
        self.set_size_hint("")
        try:
            self._schedule_content_sync()
        except Exception:
            pass

        # 页面模块
        if key.startswith("page:"):
            module_name = key.split(":", 1)[1]
            self._show_page_module(module_name)
            return

        # 内置视图
        if key == "home":
            self._show_home()
        elif key == "checkup":
            self._show_checkup()
        elif key == "c_clean":
            self._show_scan_view("all")
        elif key == "c_slim":
            # 兼容旧入口：C盘瘦身已并入 C盘清理
            self._show_scan_view("all")
        elif key == "quick_scan":
            self._show_scan_view("quick")
        elif key == "deep_clean":
            self._show_scan_view("deep")
        elif key == "deep_reclaim":
            # 兼容旧入口：深层空间回收已并入深度清理
            self._show_scan_view("deep")
        elif key == "cache_clean":
            self._show_scan_view("cache_clean")
        elif key == "syscache" or key == "app_rules":
            # 兼容旧入口：应用缓存 + 系统缓存已合并
            self._show_scan_view("cache_clean")
        elif key == "targeted":
            self._show_scan_view("targeted")
        elif key == "official_clean":
            self._show_cleanmgr_view()
        elif key == "wechat" or key == "qq":
            # 兼容旧入口：微信/QQ 专清已合并
            self._show_scan_view("targeted")
        elif key == "privacy":
            self._show_scan_view("privacy")
        elif key == "compress":
            self._show_compress_view()
        elif key == "defrag":
            self._show_defrag_view()
        elif key == "pagefile":
            self._show_pagefile_view()
        elif key == "memory":
            self._show_memory_view()
        else:
            self._show_home()

    def _show_page_module(self, module_name):
        """动态挂载界面页面模块"""
        # 重复文件页指向同一模块的另一个标签页
        target = "page_diskmap" if module_name == "page_diskmap_dup" else module_name
        mod = _try_import(target)
        if mod is None or not hasattr(mod, "build"):
            self._show_missing_module(target)
            return
        try:
            self.current_page = mod.build(self, self.content)
        except Exception as e:
            self.current_page = None
            self._show_missing_module(target, str(e))

        # 重复文件：渲染后自动切到第 2 个标签页
        if module_name == "page_diskmap_dup":
            try:
                for child in self.content.winfo_children():
                    if isinstance(child, ttk.Notebook) and len(child.tabs()) >= 2:
                        child.select(1)
            except Exception:
                pass

    def _show_missing_module(self, module_name, error=""):
        """页面模块不可用时的占位提示"""
        self.section_title(self.content, "模块暂不可用",
                           f"页面模块 {module_name}.py 未能加载。")
        card = self.card(self.content, pady=(6, 10))
        tk.Label(card, text=f"缺失或加载失败的模块：{module_name}.py",
                 bg=Theme.CARD_BG, fg=Theme.DANGER,
                 font=("Microsoft YaHei", 11, "bold")).pack(padx=16, pady=(14, 6))
        if error:
            tk.Label(card, text=f"错误信息：{error}", bg=Theme.CARD_BG, fg=Theme.TEXT_LIGHT,
                     font=("Microsoft YaHei", 9), wraplength=860,
                     justify=tk.LEFT).pack(padx=16, pady=(0, 14))
        tk.Label(card, text="该模块的文件应位于程序同目录下。请确认文件未丢失、未被安全软件拦截。",
                 bg=Theme.CARD_BG, fg=Theme.TEXT_LIGHT,
                 font=("Microsoft YaHei", 9)).pack(padx=16, pady=(0, 14))

    def _show_home(self):
        self.current_key = "home"
        self._highlight_nav("home")

        frame = tk.Frame(self.content, bg=Theme.BG)
        frame.pack(fill=tk.BOTH, expand=True)

        # 欢迎区
        card = self.card(frame, pady=(16, 10))
        tk.Label(card, text="欢迎使用 合枢 HS", bg=Theme.CARD_BG, fg=Theme.TEXT,
                 font=("Microsoft YaHei", 18, "bold")).pack(pady=(16, 4))
        tk.Label(card,
                 text="清理系统盘空间，解决系统盘空间不足、磁盘碎片、垃圾堆积、虚拟内存占用等问题，"
                      "提升电脑运行速度。\n"
                      "所有清理项都会标注来源与影响说明，清理前可逐项确认。",
                 bg=Theme.CARD_BG, fg=Theme.TEXT_LIGHT, font=("Microsoft YaHei", 9),
                 justify=tk.CENTER).pack(pady=(0, 14))

        btn_row = tk.Frame(card, bg=Theme.CARD_BG)
        btn_row.pack(pady=(0, 16))
        self.button(btn_row, "⚡ 一键扫描", lambda: self._switch_view("quick_scan")).pack(side=tk.LEFT, padx=6)
        self.button(btn_row, "🩺 电脑体检", lambda: self._switch_view("checkup"),
                    kind="success").pack(side=tk.LEFT, padx=6)
        self.button(btn_row, "🗺️ 磁盘空间分析", lambda: self._switch_view("page:page_diskmap"),
                    kind="ghost").pack(side=tk.LEFT, padx=6)

        # 功能网格
        grid_holder = tk.Frame(frame, bg=Theme.BG)
        grid_holder.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 12))

        features = [
            ("⚡ 一键扫描", "快速找出可清理垃圾", "quick_scan", Theme.PRIMARY),
            ("🩺 电脑体检", "百秒健康评分与建议", "checkup", Theme.ACCENT),
            ("🧹 C盘清理", "系统垃圾/缓存/隐私一次扫", "c_clean", "#13c2c2"),
            ("🔍 深度清理", "深层占用 + 注册表无效项", "deep_clean", Theme.WARNING),
            ("🧩 缓存清理", "应用缓存 + 系统缓存", "cache_clean", "#722ed1"),
            ("🎯 定向专清", "微信 + QQ 缓存", "targeted", Theme.PURPLE),
            ("🪟 官方清理", "cleanmgr 处理器", "official_clean", "#1890ff"),
            ("🗺️ 磁盘空间分析", "树图看清空间去向", "page:page_diskmap", "#fa541c"),
            ("♻️ 重复文件", "哈希比对找出重复", "page:page_diskmap_dup", "#a0d911"),
            ("📋 软件管理", "卸载/残留/软件搬家", "page:page_software", "#1890ff"),
            ("🚀 启动项管理", "自启项/服务/计划任务", "page:page_startup", "#fadb14"),
            ("💿 碎片整理", "优化文件存储布局", "defrag", "#b37feb"),
            ("🔄 虚拟内存转移", "把 pagefile 移出C盘", "pagefile", "#36cfc9"),
            ("🔥 文件粉碎", "覆写删除敏感文件（SSD 不保证不可恢复）", "page:page_shredder", Theme.DANGER),
            ("🔒 隐私清理", "使用痕迹与缓存痕迹", "privacy", "#597ef7"),
            ("🛡️ 弹窗拦截", "让电脑安静下来", "page:page_popup", "#ffc53d"),
            ("🖥️ 系统信息", "硬件/硬盘健康/网络", "page:page_systeminfo", "#8c8c8c"),
        ]

        cols = 6
        for i, (title, desc, key, color) in enumerate(features):
            r, c = divmod(i, cols)
            f = tk.Frame(grid_holder, bg=Theme.CARD_BG, bd=0,
                         highlightbackground=Theme.BORDER, highlightthickness=1,
                         cursor="hand2")
            f.grid(row=r, column=c, padx=6, pady=6, sticky="nsew")
            grid_holder.columnconfigure(c, weight=1)
            tk.Label(f, text=title, bg=Theme.CARD_BG, fg=color,
                     font=("Microsoft YaHei", 10, "bold")).pack(pady=(12, 2))
            tk.Label(f, text=desc, bg=Theme.CARD_BG, fg=Theme.TEXT_LIGHT,
                     font=("Microsoft YaHei", 8)).pack(pady=(0, 12))
            for widget in (f,) + tuple(f.winfo_children()):
                widget.bind("<Button-1>", lambda e, k=key: self._switch_view(k))
        try:
            import page_base
            page_base.grade_home(self, frame, Theme)
        except Exception:
            hs_log.log_exception("首页视觉分级失败")


def main():
    # 无人值守模式：计划任务在打包为 exe 后同样可用
    #   "合枢HS.exe" --auto-clean         快速清理（只清系统垃圾）
    #   "合枢HS.exe" --auto-clean --full  完整扫描（默认仍只清系统垃圾）
    #   追加 --include-social 才会清理微信/QQ 缓存（且只清 30 天前的文件）
    if "--auto-clean" in sys.argv:
        full = "--full" in sys.argv
        include_social = "--include-social" in sys.argv
        empty_recycle = "--empty-recycle-bin" in sys.argv
        try:
            days = 30
            for arg in sys.argv:
                if arg.startswith("--recycle-min-age-days="):
                    days = int(arg.split("=", 1)[1])
            import auto_clean_runner
            return auto_clean_runner.run(
                mode="full" if full else "quick", quiet=True,
                include_social=include_social,
                empty_recycle_bin=empty_recycle,
                recycle_bin_min_age_days=days)
        except Exception as e:
            # 无控制台环境下无法打印，写入日志文件便于排查
            try:
                log_dir = os.path.join(
                    os.environ.get("LOCALAPPDATA", os.environ.get("USERPROFILE", ".")),
                    "HeShuHS", "logs")
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, "auto_clean.log"), "a", encoding="utf-8") as f:
                    from datetime import datetime
                    f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 自动清理启动失败：{e}\n")
            except Exception:
                pass
            return 1

    root = tk.Tk()
    try:
        # Per-Monitor DPI Awareness V2：跨不同缩放比例显示器拖动不模糊
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            from ctypes import windll
            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    app = CleanerApp(root)
    pending = hs_shellmenu.extract_send_paths()
    if pending:
        def _send_pending():
            try:
                app._switch_view("page:page_transfer")
                root.update_idletasks()
                page = app.current_page
                if page is not None and hasattr(page, "send_paths"):
                    page.send_paths(pending)
                else:
                    app.show_warning("发送失败", "手机互传页面未就绪")
            except Exception as exc:
                hs_log.log_exception("右键发送到手机失败")
                try:
                    app.show_error("发送失败", str(exc))
                except Exception:
                    pass
        root.after(600, _send_pending)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
