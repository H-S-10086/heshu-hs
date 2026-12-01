# -*- coding: utf-8 -*-
"""
设备协同页面（配合 Android App）

与「手机互传」页的区别：
  · 手机互传：手机用浏览器访问，零安装，适合临时传文件
  · 设备协同：手机装 App，能做事后剪贴板同步、通知转发这类浏览器做不到的事

本页负责：开启服务、显示 v2 配对码/二维码、查看已连接设备、剪贴板同步、通知列表。
Wi-Fi 与蓝牙二维码均使用协议 v2：会话密钥随二维码下发，配对码只用于人工核对。
"""

import os
import socket
import time
import urllib.parse
import tkinter as tk
from tkinter import ttk

from scanner import format_size
from page_base import PageBase, bind_tree_keyboard, grade_buttons


def build(app, parent):
    return LinkPage(app, parent).build()


class LinkPage(PageBase):
    def __init__(self, app, parent):
        super().__init__(app, parent)
        self._refresh_job = None
        self._last_notif = -1
        self._last_clip = -1
        self._device_sig = None
        self._device_dur_ts = 0.0
        self._mic_state_sig = None
        # 与「手机互传」页共用同一个传输引擎与协同服务
        try:
            import page_transfer
            self.transfer = page_transfer.get_shared_engine()
        except Exception:
            self.transfer = None
        self.link = None

    # ==================== 界面 ====================

    def build(self):
        T = self.app.THEME

        self.app.section_title(
            self.parent, "设备协同",
            "手机装 App 后可与电脑实时互联：同一 Wi-Fi 下会自动出现在「可连接的设备」里，"
            "选中后需对方点「允许」才建立连接。不同网络时用手动地址 + 配对码连接。")

        # 服务卡片
        card = self.app.card(self.parent, pady=(0, 8))
        inner = tk.Frame(card, bg=T.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=14)

        left = tk.Frame(inner, bg=T.CARD_BG)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.status = tk.Label(left, text="服务未启动", bg=T.CARD_BG,
                               fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 11, "bold"),
                               anchor=tk.W)
        self.status.pack(fill=tk.X, pady=(0, 8))

        btn_row = tk.Frame(left, bg=T.CARD_BG)
        btn_row.pack(fill=tk.X, pady=(0, 10))
        self.toggle_btn = self.app.button(btn_row, "▶ 开启全部服务", self.toggle)
        self.toggle_btn.pack(side=tk.LEFT)
        self.app.button(btn_row, "📂 打开接收目录", self.open_folder,
                        kind="ghost").pack(side=tk.LEFT, padx=8)

        # 配对码
        code_row = tk.Frame(left, bg=T.CARD_BG)
        code_row.pack(fill=tk.X, pady=(4, 0))
        tk.Label(code_row, text="配对码：", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10)).pack(side=tk.LEFT)
        self.code_label = tk.Label(code_row, text="------", bg=T.CARD_BG,
                                    fg=T.PRIMARY, font=("Consolas", 26, "bold"))
        self.code_label.pack(side=tk.LEFT, padx=(4, 12))
        tk.Label(code_row, text="固定配对码，仅手动输入时使用；扫码或自动发现无需输入",
                 bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)

        # 右侧：连接状态（只显示"已连接"，不显示已配对数量）
        right = tk.Frame(inner, bg=T.CARD_BG)
        right.pack(side=tk.RIGHT, padx=(20, 0))
        self.device_label = tk.Label(right, text="已连接设备：0", bg=T.CARD_BG,
                                      fg=T.ACCENT, font=("Microsoft YaHei", 10, "bold"),
                                      anchor=tk.E)
        self.device_label.pack(anchor=tk.E)
        tk.Label(right, text="右键设备可断开 / 调试", bg=T.CARD_BG,
                 fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 8),
                 anchor=tk.E).pack(anchor=tk.E)

        # 已连接设备明细：多台手机可以同时连同一台电脑
        self._devices_shown = False
        self.device_tree, self.device_table = self.app.make_table(
            card, ("device", "addr", "state", "dur"), (170, 140, 190, 90),
            headings=("已连接设备", "地址", "状态", "已连接时长"), height=3)
        self.device_tree.bind("<Button-3>", self._on_device_menu)
        self.device_table.pack_forget()

        # ============ 蓝牙应急通道（无 Wi-Fi / 无热点时的兜底） ============
        bt_card = self.app.card(self.parent, pady=(0, 8))
        bt_head = tk.Frame(bt_card, bg=T.CARD_BG)
        bt_head.pack(fill=tk.X, padx=16, pady=(10, 4))
        tk.Label(bt_head, text="🔵 蓝牙应急通道", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        self.bt_state = tk.Label(bt_head, text="未开启", bg=T.CARD_BG,
                                  fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 9))
        self.bt_state.pack(side=tk.LEFT, padx=10)
        self.bt_toggle_btn = self.app.button(bt_head, "开启蓝牙通道",
                                             self.toggle_bluetooth)
        self.bt_toggle_btn.pack(side=tk.RIGHT)
        self.app.button(bt_head, "配对二维码", self.show_bt_qr,
                        kind="ghost").pack(side=tk.RIGHT, padx=8)
        self.app.button(bt_head, "发送小文件", self.send_bt_file,
                        kind="ghost").pack(side=tk.RIGHT, padx=8)
        self.bt_hint = tk.Label(
            bt_card,
            text="手机需先在系统蓝牙中与电脑配对，再扫码进入。走点对点 RFCOMM，不依赖网络、不经过云。",
            bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 9),
            wraplength=900, justify=tk.LEFT)
        self.bt_hint.pack(fill=tk.X, padx=16, pady=(0, 10))

        # ============ 可连接的设备（同一 Wi-Fi 自动发现，选中后需对方同意） ============
        self._disc_sig = None
        disc_card = self.app.card(self.parent, pady=(0, 8))
        disc_head = tk.Frame(disc_card, bg=T.CARD_BG)
        disc_head.pack(fill=tk.X, padx=16, pady=(10, 4))

        tk.Label(disc_head, text="📶 可连接的设备", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        self.disc_hint = tk.Label(
            disc_head, text="同一 Wi-Fi 下打开手机 App 即可出现在这里",
            bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 9))
        self.disc_hint.pack(side=tk.LEFT, padx=10)

        self.app.button(disc_head, "请求连接", self._request_connect).pack(side=tk.RIGHT)
        self.app.button(disc_head, "刷新", self._refresh_discoverable,
                        kind="ghost").pack(side=tk.RIGHT, padx=8)

        self.disc_tree, self.disc_table = self.app.make_table(
            disc_card, ("name", "addr", "state"), (200, 150, 100),
            headings=("设备", "地址", "状态"), height=3)
        self.disc_table.pack(fill=tk.X, padx=16, pady=(0, 10))
        self.disc_tree.bind("<Double-1>", lambda _e: self._request_connect())

        # ============ 已配对设备（token 管理） ============
        self._paired_sig = None
        paired_card = self.app.card(self.parent, pady=(0, 8))
        paired_head = tk.Frame(paired_card, bg=T.CARD_BG)
        paired_head.pack(fill=tk.X, padx=16, pady=(10, 4))

        tk.Label(paired_head, text="🔐 已配对设备", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        self.paired_hint = tk.Label(
            paired_head, text="配对凭据长期有效，直到在这里手动移除",
            bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 9))
        self.paired_hint.pack(side=tk.LEFT, padx=10)

        self.app.button(paired_head, "移除选中", self._revoke_paired_selected,
                        kind="ghost").pack(side=tk.RIGHT)
        self.app.button(paired_head, "全部移除", self._revoke_all_paired,
                        kind="ghost").pack(side=tk.RIGHT, padx=8)

        self.paired_tree, self.paired_table = self.app.make_table(
            paired_card, ("device", "paired", "expire"), (200, 150, 120),
            headings=("设备", "配对时间", "有效期"), height=3)
        self.paired_table.pack(fill=tk.X, padx=16, pady=(0, 10))

        # 剪贴板同步卡片
        clip_card = self.app.card(self.parent, pady=(0, 8))
        clip_inner = tk.Frame(clip_card, bg=T.CARD_BG)
        clip_inner.pack(fill=tk.X, padx=16, pady=12)

        row1 = tk.Frame(clip_inner, bg=T.CARD_BG)
        row1.pack(fill=tk.X, pady=(0, 8))
        tk.Label(row1, text="📋 剪贴板同步", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        _link = getattr(self.app, "link", None)
        _clip_on = bool(getattr(_link, "clipboard_sync_enabled", False))
        self.clip_var = tk.BooleanVar(value=_clip_on)
        tk.Checkbutton(row1, text="启用", variable=self.clip_var,
                       command=self.on_clip_toggle, bg=T.CARD_BG, fg=T.TEXT,
                       activebackground=T.CARD_BG,
                       font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=10)

        row2 = tk.Frame(clip_inner, bg=T.CARD_BG)
        row2.pack(fill=tk.X)
        self.clip_entry = tk.Entry(row2, font=("Microsoft YaHei", 9))
        self.clip_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.app.button(row2, "发送到手机", self.push_clipboard).pack(
            side=tk.LEFT, padx=(8, 0))
        self.app.button(row2, "取当前剪贴板", self.grab_clipboard,
                        kind="ghost").pack(side=tk.LEFT, padx=6)

        self.app.hint(self.parent,
                      "说明：电脑上复制文字会自动同步到手机；手机上复制会写入电脑剪贴板。"
                      "手机端需已安装 App 并配对成功。浏览器访问的「手机互传」不做剪贴板同步。",
                      color=T.TEXT_LIGHT)

        # ============ 手机麦克风 ============
        mic_card = self.app.card(self.parent, pady=(0, 8))
        mic_inner = tk.Frame(mic_card, bg=T.CARD_BG)
        mic_inner.pack(fill=tk.X, padx=16, pady=12)

        mic_head = tk.Frame(mic_inner, bg=T.CARD_BG)
        mic_head.pack(fill=tk.X, pady=(0, 6))
        tk.Label(mic_head, text="🎤 手机麦克风（实时）", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        self.mic_state = tk.Label(mic_head, text="待机（在手机端点「麦克风」）",
                                   bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                                   font=("Microsoft YaHei", 9))
        self.mic_state.pack(side=tk.LEFT, padx=12)

        mic_row = tk.Frame(mic_inner, bg=T.CARD_BG)
        mic_row.pack(fill=tk.X)
        tk.Label(mic_row, text="声音接到：", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.mic_dev_var = tk.StringVar(value="自动（推荐）")
        self.mic_combo = ttk.Combobox(mic_row, textvariable=self.mic_dev_var,
                                      width=34, state="readonly",
                                      font=("Microsoft YaHei", 9))
        self.mic_combo.pack(side=tk.LEFT, padx=(0, 8))
        self.mic_combo.bind("<<ComboboxSelected>>", self.on_mic_device_change)

        mic_ctrl = tk.Frame(mic_inner, bg=T.CARD_BG)
        mic_ctrl.pack(fill=tk.X, pady=(6, 0))
        self.app.button(mic_ctrl, "▶ 请求手机开麦", self.request_phone_mic_start,
                        kind="ghost").pack(side=tk.LEFT)
        self.app.button(mic_ctrl, "⏹ 关闭手机麦克风", self.request_phone_mic_stop,
                        kind="ghost").pack(side=tk.LEFT, padx=8)

        self.mic_route_hint = tk.Label(mic_inner, text="", bg=T.CARD_BG,
                                       fg=T.TEXT_LIGHT, wraplength=760,
                                       justify=tk.LEFT,
                                       font=("Microsoft YaHei", 9))
        self.mic_route_hint.pack(fill=tk.X, pady=(6, 0))

        self.app.hint(self.parent,
                      "手机当麦克风：手机采集的声音实时送到电脑，其它软件（微信/QQ/会议/游戏）"
                      "把麦克风选成提示里那个设备即可。声音不落盘，只做实时传输。",
                      color=T.TEXT_LIGHT)

        # 双栏：通知 / 剪贴板记录
        body = tk.Frame(self.parent, bg=T.BG)
        body.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 10))

        ntf_card = tk.Frame(body, bg=T.CARD_BG, bd=0,
                            highlightbackground=T.BORDER, highlightthickness=1)
        ntf_card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))
        tk.Label(ntf_card, text="🔔 手机通知", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(anchor=tk.W,
                                                            padx=12, pady=(10, 4))
        self.notif_tree, _ = self.app.make_table(
            ntf_card, ("time", "app", "title", "text"), (70, 90, 110, 200),
            headings=("时间", "应用", "标题", "内容"), height=9)
        self.app.button(ntf_card, "清空通知", self.clear_notif,
                        kind="ghost").pack(anchor=tk.W, padx=12, pady=(4, 10))

        log_card = tk.Frame(body, bg=T.CARD_BG, bd=0,
                            highlightbackground=T.BORDER, highlightthickness=1)
        log_card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0))
        tk.Label(log_card, text="📋 剪贴板同步记录", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(anchor=tk.W,
                                                            padx=12, pady=(10, 4))
        self.clip_tree, _ = self.app.make_table(
            log_card, ("time", "dir", "ok", "preview"), (70, 90, 60, 240),
            headings=("时间", "方向", "状态", "内容预览"), height=9)
        tk.Label(log_card, text="双击记录可写回剪贴板", bg=T.CARD_BG,
                 fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 8)).pack(
            anchor=tk.W, padx=12, pady=(2, 10))

        # 切页时销毁的是 parent 的直接子控件（app.content 永不销毁），
        # 因此把 <Destroy> 绑在页面自己的根控件上，而不是 app.content。
        self.bind_page_destroy()
        grade_buttons(self.parent, self.app.THEME)
        # 从别的页面切回来时，服务可能已经在运行：先挂上共享实例再刷状态，
        # 否则会误显示"未启动"（两个页面必须是一体的）
        self._ensure_link()
        self._refresh_mic_devices()
        self._schedule_refresh()
        self._sync_ui()
        self._refresh_discoverable()
        self._refresh_paired()
        return self

    # ==================== 服务控制 ====================

    def _ensure_link(self):
        """确保传输引擎与协同服务都已创建并互相挂接"""
        try:
            import page_transfer
            if self.transfer is None:
                self.transfer = page_transfer.get_shared_engine()
            self.link = page_transfer.get_shared_link()
            self.transfer.link = self.link
            # 共享服务由全局持有，切页/销毁页面都不停止
            return self.link
        except Exception as e:
            self.app.show_error("初始化失败", str(e))
            return None

    def toggle(self):
        link = self._ensure_link()
        if link is None:
            return

        if link.is_running():
            link.stop()
            if self.transfer and self.transfer.is_running():
                self.transfer.stop()
            self._sync_ui()
            self.app.set_status("协同服务已停止")
            return

        # 先启动 HTTP（App 的文件传输与配对都走它），再启动协同
        if not self.transfer.is_running():
            ok, msg = self.transfer.start()
            if not ok:
                self.app.show_error("启动失败", msg)
                return
        ok, msg = link.start()
        if not ok:
            self.app.show_error("启动失败", msg)
            return
        self._sync_ui()
        self.app.set_status(msg)

    def open_folder(self):
        target = self.transfer.save_dir if self.transfer else ""
        if not target:
            return
        try:
            os.makedirs(target, exist_ok=True)
            os.startfile(target)
        except Exception as e:
            self.app.show_error("打开失败", str(e))

    def _sync_ui(self):
        T = self.app.THEME
        link = self.link
        if link is None:
            if self.status.cget("text") != "服务未启动":
                self.status.config(text="服务未启动", fg=T.TEXT_LIGHT)
                self.toggle_btn.config(text="▶ 开启全部服务",
                                       bg=T.PRIMARY, fg="white")
            return

        st = link.get_status()
        if st["running"]:
            head, head_fg = "✓ 服务运行中（手机互传 + 设备协同共用）", T.ACCENT
            btn_text, btn_bg = "⏹ 停止全部服务", T.DANGER
        else:
            head, head_fg = "服务未启动", T.TEXT_LIGHT
            btn_text, btn_bg = "▶ 开启全部服务", T.PRIMARY
        # 只在内容变化时改控件，避免每次刷新都重绘标题/按钮
        if self.status.cget("text") != head:
            self.status.config(text=head, fg=head_fg)
        if self.toggle_btn.cget("text") != btn_text:
            self.toggle_btn.config(text=btn_text, bg=btn_bg, fg="white")

        code = st["pair_code"]
        if self.code_label.cget("text") != code:
            self.code_label.config(text=code)

        devices = st.get("devices") or []
        label = "已连接设备：%d" % len(devices)
        if self.device_label.cget("text") != label:
            self.device_label.config(text=label)

        # 麦克风占用者：用于在「状态」列显示“麦克风使用中”
        mic_owner = ""
        try:
            if getattr(link, "mic", None) is not None and link.mic.is_active():
                mic_owner = (link.mic_status() or {}).get("owner") or ""
        except Exception:
            mic_owner = ""

        def _status(d):
            parts = ["蓝牙" if d.get("transport") == "bt" else "Wi-Fi"]
            battery = d.get("battery")
            if isinstance(battery, int) and battery >= 0:
                parts.append("%d%%" % battery
                             + (" 充电中" if d.get("charging") else ""))
            net = str(d.get("net") or "").strip()
            if net and net.lower() not in ("wifi", "wi-fi", "wlan"):
                parts.append(net)
            if mic_owner and mic_owner == d.get("device"):
                parts.append("麦克风使用中")
            return " · ".join(parts)

        # 设备集合/状态没变时不要清空重建整张表：旧实现每 1.5 秒删光再插入，
        # 使用麦克风时画面会持续闪烁/抽搐。这里改为按需重建、时长原地更新。
        sig = tuple((str(d.get("sid")), d.get("device"), d.get("addr"), _status(d))
                    for d in devices)
        now = time.time()

        def _dur(d):
            secs = int(max(0, now - float(d.get("ts") or now)))
            if secs >= 3600:
                return "%d:%02d:%02d" % (secs // 3600, secs % 3600 // 60, secs % 60)
            return "%02d:%02d" % (secs // 60, secs % 60)

        if sig != self._device_sig:
            self._device_sig = sig
            for row in self.device_tree.get_children():
                self.device_tree.delete(row)
            for d in devices:
                self.device_tree.insert("", tk.END, iid=str(d.get("sid")), values=(
                    d.get("device", "未知设备"), d.get("addr", ""),
                    _status(d), _dur(d)))
            self._device_dur_ts = now
        elif devices and now - self._device_dur_ts >= 5:
            # 时长时间原地更新，且最多每 5 秒一次，避免持续重排
            self._device_dur_ts = now
            for d in devices:
                iid = str(d.get("sid"))
                if not self.device_tree.exists(iid):
                    continue
                dur = _dur(d)
                vals = list(self.device_tree.item(iid, "values"))
                if len(vals) >= 4 and vals[3] != dur:
                    vals[3] = dur
                    self.device_tree.item(iid, values=vals)

        if devices and not self._devices_shown:
            self.device_table.pack(fill=tk.X, expand=False, padx=16, pady=(0, 10))
            self._devices_shown = True
        elif not devices and self._devices_shown:
            self.device_table.pack_forget()
            self._devices_shown = False

    # ==================== 可连接设备（发现 + 双向确认） ====================

    def _refresh_discoverable(self):
        """刷新「可连接的设备」列表（只在设备集合变化时重建，避免闪烁）"""
        link = self.link
        if link is None:
            return
        try:
            items = link.discoverable_devices()
        except Exception:
            items = []
        sig = tuple((d.get("id"), d.get("name"), d.get("addr"),
                     d.get("battery"), d.get("net")) for d in items)
        if sig == self._disc_sig:
            return
        self._disc_sig = sig
        for row in self.disc_tree.get_children():
            self.disc_tree.delete(row)
        for d in items:
            extra = ""
            b = d.get("battery")
            if isinstance(b, int) and b >= 0:
                extra += " · %d%%" % b
            net = d.get("net") or ""
            if net:
                extra += " · " + net
            self.disc_tree.insert("", tk.END, iid=str(d.get("id")),
                                  values=(d.get("name", "手机"),
                                          d.get("addr", ""), "在线" + extra))
        if items:
            self.disc_hint.config(
                text="选中设备后点「请求连接」，手机上点「允许」即可")
        elif link.is_running():
            self.disc_hint.config(
                text="暂未发现设备：请确认手机 App 已打开，且与本机在同一 Wi-Fi")
        else:
            self.disc_hint.config(text="同一 Wi-Fi 下打开手机 App 即可出现在这里")

    def _request_connect(self):
        """电脑主动请求连接选中的手机（手机确认后才会连上）"""
        link = self._ensure_link()
        if link is None:
            return
        sel = self.disc_tree.selection()
        if not sel:
            self.app.show_warning("提示", "请先在「可连接的设备」里选一台手机")
            return
        ok, msg = link.request_connect(sel[0])
        self.app.set_status(msg)
        if not ok:
            self.app.show_warning("无法连接", msg)
            return
        self.disc_hint.config(text=msg)
        self._sync_ui()

    # ==================== 蓝牙应急通道 ====================

    @staticmethod
    def _bt_deeplink(info):
        """
        蓝牙 v2 深链：mac/token/name 之外还要带出 key/nonce/udp_secret。
        info 缺少 v2 字段时降级为旧链接（仅兼容展示）。
        """
        key = info.get("key", "")
        nonce = info.get("nonce", "")
        secret = info.get("udp_secret", "")
        if key and nonce and secret:
            import qrcode_gen
            return qrcode_gen.pairing_v2_bt_deeplink(
                info.get("mac", ""), info.get("token", ""),
                info.get("name", ""), key, nonce, secret)
        query = urllib.parse.urlencode({
            "mac": info.get("mac", ""),
            "token": info.get("token", ""),
            "name": info.get("name", ""),
        })
        return "cmlink://bt?" + query

    def _ensure_bt_v2(self, link):
        """蓝牙通道开启后确保使用的是 link.issue_pairing_v2 签发的新记录"""
        bt = getattr(link, "bluetooth", None)
        if bt is None:
            return None
        try:
            if not link.bluetooth_status().get("running"):
                return None
        except Exception:
            return None
        rec = getattr(bt, "pairing", None)
        if rec and rec.get("key") and rec.get("nonce") and rec.get("udp_secret"):
            return rec
        try:
            name = socket.gethostname() or "电脑"
            rec = link.issue_pairing_v2(device=name, ip="bt", name=name)
        except Exception as e:
            self.app.show_error("配对失败", "无法生成蓝牙 v2 配对记录：%s" % e)
            return None
        try:
            bt.pairing = rec
            bt._token = rec["token"]
        except Exception:
            pass
        return rec

    def toggle_bluetooth(self):
        link = self._ensure_link()
        if link is None:
            return
        if not link.is_running():
            self.app.show_warning("提示", "请先开启协同服务，再开启蓝牙应急通道")
            return
        if link.bluetooth_status().get("running"):
            ok, msg = link.stop_bluetooth()
        else:
            ok, msg = link.start_bluetooth()
        self.app.set_status(msg)
        if not ok:
            self.app.show_error(
                "蓝牙通道启动失败",
                "%s\n\n常见原因：\n"
                "① Windows 蓝牙未打开\n"
                "② 电脑没有蓝牙适配器\n"
                "③ 蓝牙串口服务被其它程序占用" % msg)
        else:
            # 通道开启后确认 v2 配对记录已生效（长期有效，密钥随二维码下发）
            self._ensure_bt_v2(link)
        self._sync_bt_ui()
        self._sync_ui()

    def show_bt_qr(self):
        """显示 cmlink://bt 深链二维码：手机扫完即切到蓝牙应急通道"""
        link = self._ensure_link()
        if link is None:
            return
        self._ensure_bt_v2(link)
        info = link.bluetooth_pair_info()
        if not info:
            self.app.show_warning("提示", "请先开启蓝牙应急通道")
            return
        import page_transfer
        T = self.app.THEME
        deep = self._bt_deeplink(info)

        win = tk.Toplevel(self.app.root)
        win.title("蓝牙配对二维码")
        win.configure(bg=T.CARD_BG)
        win.transient(self.app.root)
        win.resizable(False, False)

        tk.Label(win, text="蓝牙应急通道 · 扫码接入", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 12, "bold")).pack(
            anchor=tk.W, padx=16, pady=(14, 4))
        canvas = tk.Canvas(win, width=260, height=260, bg="#ffffff",
                           highlightthickness=1, highlightbackground=T.BORDER)
        canvas.pack(padx=16, pady=(4, 8))
        page_transfer.render_qr_to(canvas, deep, 260)
        tk.Label(win, text="电脑蓝牙：%s    通道：%s"
                          % (info.get("mac", ""), info.get("channel", "")),
                 bg=T.CARD_BG, fg=T.PRIMARY,
                 font=("Consolas", 10)).pack(anchor=tk.W, padx=16)
        tk.Label(
            win,
            text="① 先在 Windows「设置 → 蓝牙和其他设备」里与手机完成配对。\n"
                 "② 用手机系统相机扫描上方二维码，App 会自动切换连接方式。\n"
                 "③ v2 会话密钥随二维码下发，配对长期有效；关闭蓝牙需重新扫码。\n"
                 "Windows 的 SDP 记录不会持久化，这是蓝牙通道的一级风险。",
            bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 9),
            justify=tk.LEFT).pack(anchor=tk.W, padx=16, pady=(6, 8))

        def copy_link():
            # 蓝牙 v2 链接含会话密钥和 token，默认不静默复制到剪贴板
            if not self._confirm(
                    "复制蓝牙配对链接的风险",
                    "该链接包含蓝牙会话密钥与访问凭据。复制到剪贴板后可能被剪贴板历史、"
                    "云同步或其它程序读取。是否继续？"):
                return
            try:
                self.app.root.clipboard_clear()
                self.app.root.clipboard_append(deep)
                self.app.set_status("已复制蓝牙配对链接（长期有效，可随时吊销）")
            except Exception:
                pass

        bottom = tk.Frame(win, bg=T.CARD_BG)
        bottom.pack(fill=tk.X, padx=16, pady=(0, 14))
        self.app.button(bottom, "复制配对链接", copy_link,
                        kind="ghost").pack(side=tk.LEFT)
        self.app.button(bottom, "关闭", win.destroy,
                        kind="ghost").pack(side=tk.RIGHT)

    def send_bt_file(self):
        """蓝牙通道发送小文件（≤2 MB），供完全没有网络时应急使用"""
        from tkinter import filedialog
        link = self._ensure_link()
        if link is None:
            return
        st = link.bluetooth_status()
        if not st.get("running"):
            self.app.show_warning("提示", "请先开启蓝牙应急通道")
            return
        if not st.get("clients"):
            self.app.show_warning("提示", "还没有手机通过蓝牙连上这台电脑")
            return
        path = filedialog.askopenfilename(
            title="选择要发送的小文件（≤2 MB）")
        if not path:
            return
        ok, msg = link.push_bt_file(path)
        self.app.set_status(msg)
        if not ok:
            self.app.show_warning("发送失败", msg)

    def _sync_bt_ui(self):
        if not hasattr(self, "bt_state"):
            return
        T = self.app.THEME
        link = self.link
        st = link.bluetooth_status() if link is not None else {}
        if st.get("running"):
            text = ("运行中 · %s · 通道 %s · 已连接 %d 台"
                    % (st.get("address", "?"), st.get("channel", "?"),
                       int(st.get("clients") or 0)))
            hint = ("手机需先在系统蓝牙中与电脑配对，再扫二维码。"
                    "注意：Windows 的 SDP 记录只存在于本次进程，"
                    "关闭蓝牙或重启程序后需重新开启。")
            btn_text, btn_bg = "关闭蓝牙通道", T.DANGER
            color = T.ACCENT
        else:
            err = st.get("error") or ""
            text = "未开启" + (" · " + err if err else "")
            hint = ("手机需先在系统蓝牙中与电脑配对，再扫码进入。"
                    "走点对点 RFCOMM，不依赖网络、不经过云。")
            btn_text, btn_bg = "开启蓝牙通道", T.PRIMARY
            color = T.DANGER if err else T.TEXT_LIGHT
        # 内容没变就不重绘，避免定时刷新让整块卡片持续闪动
        if self.bt_state.cget("text") != text:
            self.bt_state.config(text=text, fg=color)
        if self.bt_toggle_btn.cget("text") != btn_text:
            self.bt_toggle_btn.config(text=btn_text, bg=btn_bg, fg="white")
        if self.bt_hint.cget("text") != hint:
            self.bt_hint.config(text=hint, fg=T.TEXT_LIGHT)

    # ==================== 已配对设备（token 管理） ====================

    def _refresh_paired(self):
        """刷新已配对设备表（token 长期有效，可手动移除）"""
        link = self.link
        if link is None:
            return
        try:
            items = link.pairing.paired_devices()
        except Exception:
            items = []
        sig = tuple((d.get("id"), d.get("device"), int(d.get("expires_at") or 0))
                    for d in items)
        if sig == self._paired_sig:
            return
        self._paired_sig = sig
        for row in self.paired_tree.get_children():
            self.paired_tree.delete(row)
        for d in items:
            days = int(d.get("remain_days") or 0)
            if days > 1000:
                expire = "长期有效"
            elif days > 0:
                expire = "剩余 %d 天" % days
            else:
                expire = "今日到期"
            self.paired_tree.insert("", tk.END, iid=str(d.get("id")),
                                    values=(d.get("device", "") or "未知设备",
                                            d.get("paired_at", ""), expire))
        if items:
            self.paired_hint.config(text="配对凭据长期有效，直到在这里手动移除")
        else:
            self.paired_hint.config(text="暂无已配对设备")

    def _revoke_paired_selected(self):
        link = self._ensure_link()
        if link is None:
            return
        sel = self.paired_tree.selection()
        if not sel:
            self.app.show_warning("提示", "请先在「已配对设备」里选择一条记录")
            return
        if not self.app.ask_yes_no(
                "移除配对设备",
                "移除后该设备需要重新请求连接并得到允许，才能再次收发消息。\n\n确定移除吗？"):
            return
        ok, msg = link.revoke_paired(sel[0])
        self.app.set_status(msg)
        self._refresh_paired()
        self._sync_ui()

    def _revoke_all_paired(self):
        link = self._ensure_link()
        if link is None:
            return
        if not self.app.ask_yes_no(
                "移除全部配对设备",
                "所有手机都会被断开，并且需要重新连接、重新同意。\n\n确定继续吗？"):
            return
        ok, msg = link.revoke_all_paired()
        self.app.set_status(msg)
        self._refresh_paired()
        self._sync_ui()

    def _poll_connect_requests(self):
        """展示连接请求的处理结果（确认框由主窗口统一弹出，任意页面都能收到）"""
        link = self.link
        if link is None:
            return
        try:
            for ev in link.pop_connect_events():
                text = ev.get("text") or ""
                self.app.set_status(text)
                self.disc_hint.config(
                    text=text,
                    fg=self.app.THEME.ACCENT if ev.get("ok") else self.app.THEME.WARNING)
        except Exception:
            pass

    # ==================== 设备右键菜单 ====================

    def _on_device_menu(self, event):
        row = self.device_tree.identify_row(event.y)
        if not row:
            return
        self.device_tree.selection_set(row)
        values = self.device_tree.item(row, "values") or ()
        name = values[0] if values else "设备"
        addr = values[1] if len(values) > 1 else ""
        menu = tk.Menu(self.parent, tearoff=0, font=("Microsoft YaHei", 9))
        menu.add_command(label="查看详情",
                         command=lambda: self._device_info(row, name, addr))
        menu.add_command(label="发送测试消息",
                         command=lambda: self._device_test(row, name))
        menu.add_command(label="复制地址",
                         command=lambda: self._copy_device_addr(addr))
        menu.add_separator()
        menu.add_command(label="断开连接",
                         command=lambda: self._device_kick(row, name))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _device_snapshot(self, sid):
        link = self.link
        if link is None:
            return None
        for d in link.connected_clients:
            if str(d.get("sid")) == str(sid):
                return d
        return None

    def _device_info(self, sid, name, addr):
        d = self._device_snapshot(sid) or {}
        secs = int(max(0, time.time() - float(d.get("ts") or time.time())))
        self.app.show_info(
            "设备详情",
            "设备：%s\n地址：%s\n已连接：%d 分 %d 秒\n连接 ID：%s\n\n"
            "提示：右键菜单里可以发送调试消息或强制断开。"
            % (name, addr or d.get("addr", ""), secs // 60, secs % 60, sid))

    def _device_test(self, sid, name):
        link = self._ensure_link()
        if link is None:
            return
        try:
            ok = link.send_to_session(
                int(sid),
                {"type": "text", "text": "[调试] 来自电脑的测试消息",
                 "from": "pc", "ts": int(time.time() * 1000)})
        except Exception:
            ok = False
        self.app.set_status("测试消息已发往 %s" % name if ok
                            else "发送失败：%s 可能已断开" % name)

    def _copy_device_addr(self, addr):
        if not addr:
            return
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(addr)
            self.app.set_status("已复制地址：%s" % addr)
        except Exception:
            pass

    def _device_kick(self, sid, name):
        link = self._ensure_link()
        if link is None:
            return
        if not self.app.ask_yes_no(
                "断开设备", "确定要断开「%s」吗？\n断开后它需要重新连接。" % name):
            return
        try:
            ok = link.kick_session(int(sid))
        except Exception:
            ok = False
        self.app.set_status("已断开 %s" % name if ok else "该设备已不在线")
        self._sync_ui()

    # ==================== 剪贴板 ====================

    def on_clip_toggle(self):
        link = self._ensure_link()
        if link is None:
            return
        link.clipboard_sync_enabled = bool(self.clip_var.get())
        self.app.set_status("剪贴板同步已" + ("开启" if self.clip_var.get() else "关闭"))

    def push_clipboard(self):
        link = self._ensure_link()
        if link is None:
            return
        text = self.clip_entry.get().strip()
        if not text:
            self.app.show_warning("提示", "请先输入内容")
            return
        ok, msg = link.push_clipboard_to_phones(text)
        self.app.set_status(msg)

    def grab_clipboard(self):
        try:
            import link_service
            text = link_service.get_clipboard_text() or ""
            self.clip_entry.delete(0, tk.END)
            self.clip_entry.insert(0, text)
            self.app.set_status("已读取当前剪贴板")
        except Exception as e:
            self.app.show_error("读取失败", str(e))

    def clear_notif(self):
        if self.link:
            self.link.notifications = []
            self._last_notif = -1
            self._refresh_lists()

    # ==================== 手机麦克风 ====================

    def _refresh_mic_devices(self):
        """填充输出设备；第一项是自动选择最佳虚拟麦克风通路"""
        if not hasattr(self, "mic_combo"):
            return
        auto_label = "自动（推荐）"
        items = [auto_label, "不输出（只听不到）"]
        self._mic_dev_map = {auto_label: "auto", items[1]: None}
        try:
            import mic_receiver
            for d in mic_receiver.list_output_devices():
                label = d["name"]
                items.append(label)
                self._mic_dev_map[label] = d["index"]
        except Exception:
            pass
        try:
            self.mic_combo["values"] = items
            if self.mic_dev_var.get() not in items:
                self.mic_dev_var.set(auto_label)
        except Exception:
            pass
        self._update_mic_route_hint()

    def _update_mic_route_hint(self):
        if not hasattr(self, "mic_route_hint"):
            return
        try:
            import mic_receiver
            route = mic_receiver.detect_mic_route()
        except Exception as e:
            route = {"kind": "none", "note": "音频模块不可用：%s" % e}
        self._mic_route = route
        label = self.mic_dev_var.get()
        if label == "不输出（只听不到）":
            text = "当前选择不输出：手机声音不会送到电脑声卡。"
            color = self.app.THEME.TEXT_LIGHT
        elif label != "自动（推荐）":
            text = "声音将送到「%s」；麦克风传输中切换也会立即生效。" % label
            color = self.app.THEME.ACCENT
        elif route.get("kind") == "cable":
            text = "✅ " + route.get("note", "")
            color = self.app.THEME.ACCENT
        elif route.get("kind") == "stereo_mix":
            text = "⚠ " + route.get("note", "")
            color = "#d46b08"
        else:
            text = "✗ " + route.get("note", "")
            color = self.app.THEME.DANGER
        try:
            self.mic_route_hint.config(text=text, fg=color)
        except Exception:
            pass

    def on_mic_device_change(self, _event=None):
        label = self.mic_dev_var.get()
        link = self._ensure_link()
        if link is None or link.mic is None:
            return
        device = getattr(self, "_mic_dev_map", {}).get(label)
        ok, msg = link.mic.set_output_device(device)
        self._update_mic_route_hint()
        self.app.set_status(msg)

    def _mic_target_device(self):
        """选择电脑端要控制的手机：优先麦克风占用者，其次表格选中，最后第一台在线。"""
        link = self._ensure_link()
        if link is None:
            return ""
        try:
            owner = (link.mic_status() or {}).get("owner") or ""
            if owner:
                return owner
        except Exception:
            pass
        try:
            sel = self.device_tree.selection()
            if sel:
                vals = self.device_tree.item(sel[0], "values")
                if vals:
                    return str(vals[0])
        except Exception:
            pass
        try:
            devices = link.get_status().get("devices") or []
            if devices:
                return str(devices[0].get("device") or "")
        except Exception:
            pass
        return ""

    def request_phone_mic_start(self):
        link = self._ensure_link()
        if link is None:
            return
        target = self._mic_target_device()
        ok, msg = link.request_phone_mic(target, start=True)
        self.app.set_status(msg)
        if not ok:
            self.app.show_warning("无法控制麦克风", msg)

    def request_phone_mic_stop(self):
        link = self._ensure_link()
        if link is None:
            return
        target = self._mic_target_device()
        ok, msg = link.request_phone_mic(target, start=False)
        self.app.set_status(msg)
        if not ok:
            self.app.show_warning("无法控制麦克风", msg)

    def _refresh_mic_status(self):
        if not hasattr(self, "mic_state"):
            return
        T = self.app.THEME
        link = self.link
        if link is None or getattr(link, "mic", None) is None:
            text, color = "音频模块不可用", T.TEXT_LIGHT
        else:
            try:
                st = link.mic_status()
            except Exception:
                return
            if st.get("active"):
                secs = int(st.get("seconds") or 0)
                kb = int((st.get("bytes") or 0) / 1024.0)
                if st.get("playing"):
                    label = (self.mic_dev_var.get()
                             if hasattr(self, "mic_dev_var") else "")
                    target = (st.get("route") or {}).get("mic", "")
                    text = "● 已接入 · %d 秒 · %d KB" % (secs, kb)
                    if label and label not in ("自动（推荐）", "不输出（只听不到）"):
                        text += " · 输出到「%s」" % label
                    elif target:
                        text += " · 麦克风选「%s」" % target
                    else:
                        text += " · 实时输出中"
                    color = T.ACCENT
                else:
                    text = "● 已接入 · %d 秒 · %d KB（未输出声音）" % (secs, kb)
                    color = T.WARNING
            else:
                text, color = "待机（在手机端点「麦克风」）", T.TEXT_LIGHT
        sig = (text, color)
        if sig != self._mic_state_sig:
            self._mic_state_sig = sig
            self.mic_state.config(text=text, fg=color)

    # ==================== 刷新 ====================

    def _schedule_refresh(self):
        if not self.is_alive():
            return
        try:
            self._refresh_lists()
            self._sync_ui()
            self._refresh_discoverable()
            self._refresh_paired()
            self._poll_connect_requests()
            self._refresh_mic_status()
            self._sync_bt_ui()
        except Exception:
            pass
        # 受管定时器：页面销毁/on_hide 时由 PageBase.after_cancel_all 统一取消
        self._refresh_job = self.after(1000, self._schedule_refresh)

    def _refresh_lists(self):
        link = self.link
        if link is None:
            return

        notifs = link.recent_notifications(60)
        if len(notifs) != self._last_notif:
            self._last_notif = len(notifs)
            for row in self.notif_tree.get_children():
                self.notif_tree.delete(row)
            for n in notifs:
                self.notif_tree.insert("", tk.END, values=(
                    n["time"], n["app"], n["title"][:20], n["text"][:60]))

        clips = link.recent_clipboard(60)
        if len(clips) != self._last_clip:
            self._last_clip = len(clips)
            for row in self.clip_tree.get_children():
                self.clip_tree.delete(row)
            for c in clips:
                self.clip_tree.insert("", tk.END, values=(
                    c["time"], c["dir"], "成功" if c["ok"] else "失败",
                    c["preview"][:60]))

    def _on_destroy(self, event=None):
        """兼容旧调用点；真正的清理统一由 PageBase 完成。"""
        super()._on_destroy(event)
        self._refresh_job = None
