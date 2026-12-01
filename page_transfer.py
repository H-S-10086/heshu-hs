# -*- coding: utf-8 -*-
"""
PC ↔ 手机 传输页面

手机上不用装任何 App：电脑起一个局域网服务，手机浏览器扫码或输入地址即可。
支持：手机上传文件到电脑、从电脑下载文件、双向发送文字。
App 扫码配对使用协议 v2：二维码带出 256-bit 会话密钥，6 位配对码仅作人工核对。
跨网络访问由显式确认 + UPnP 有限租约控制；麦克风接入需电脑端二次确认。
"""

import os
import re
import shutil
import socket
import struct
import ctypes
import subprocess
import threading
import time
import urllib.request
import urllib.parse
import tkinter as tk
from ctypes import wintypes
from tkinter import filedialog, ttk

from file_transfer import TransferEngine, get_local_ips, safe_filename, is_private_ip
import hs_netguard
import hs_hotspot
import upnp_nat
from upnp_nat import map_port, unmap_port, UpnpError
from page_base import PageBase, grade_buttons


def fetch_public_ip(timeout=4):
    """尽力探测本机公网出口 IP；失败返回空串（不阻塞主流程）"""
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "http://ip.3322.net"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                ip = r.read(64).decode("utf-8", "ignore").strip()
            if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
                return ip
        except Exception:
            continue
    return ""


def local_ipv6_addresses():
    """列出本机非链路本地 IPv6（用于跨网络直连）"""
    out = []
    # 首选源地址：UDP connect 不会发包，但能让系统选出可用的全局 IPv6
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        try:
            s.connect(("2001:4860:4860::8888", 80))
            ip = s.getsockname()[0].split("%")[0]
            if ip and ip != "::1" and not ip.lower().startswith("fe80") and ip not in out:
                out.append(ip)
        finally:
            s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6):
            ip = info[4][0].split("%")[0]
            if ip.startswith("fe80") or ip in ("::1",):
                continue
            if ip not in out:
                out.append(ip)
    except Exception:
        pass
    return out


_all_ipv4_cache = {"ts": 0.0, "ips": []}
_hotspot_running = False


def _wifi_qr_text(ssid, password):
    """标准 Wi-Fi 二维码内容（系统相机扫码即可入网）"""
    def esc(v):
        return (str(v).replace("\\", "\\\\").replace(";", "\\;")
                .replace(",", "\\,").replace(":", "\\:"))
    return "WIFI:T:WPA;S:%s;P:%s;;" % (esc(ssid), esc(password))


def stop_hotspot():
    """退出程序时关闭由本程序开启的 PC 热点。"""
    global _hotspot_running
    if not _hotspot_running:
        return
    try:
        hs_hotspot.stop()
    finally:
        _hotspot_running = False


def _is_local_ipv4(ip):
    """能 bind 成功才说明这个地址确实属于本机（排除网关/DNS 等 ipconfig 同行地址）"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((ip, 0))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def all_local_ipv4(force=False):
    """
    列出所有可用 IPv4（含 USB / 热点 / 多网卡 / Tailscale / ZeroTier）。
    额外解析一次 ipconfig，结果缓存 10 秒；force=True 时强制刷新。
    """
    now = time.time()
    cached = _all_ipv4_cache["ips"]
    if cached and not force and now - _all_ipv4_cache["ts"] < 10:
        return list(cached)
    ips = list(get_local_ips())
    if os.name == "nt":
        try:
            out = subprocess.run(["ipconfig"], capture_output=True, text=True,
                                 timeout=2, errors="ignore").stdout
            for m in re.finditer(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", out):
                ip = m.group(0)
                if ip.startswith("127.") or ip == "0.0.0.0" or ip in ips:
                    continue
                if ip.startswith("169.254."):
                    continue
                # ipconfig 同一段里还有网关/DNS，必须验证地址属于本机
                if is_private_ip(ip) and _is_local_ipv4(ip):
                    ips.append(ip)
        except Exception:
            pass
    _all_ipv4_cache["ts"] = now
    _all_ipv4_cache["ips"] = ips
    return list(ips)


# 全局共享的传输引擎：让服务在页面切换后继续运行，
# 否则用户一旦离开本页再回来，服务就断了，手机那边会突然失效。
_shared_engine = None
_shared_link = None
_shared_trust_store = None
# 浏览器 / App 共用的配对二维码记录：同一 IP:端口 复用，避免切页就换一个 token
# 键为 (二维码里的地址, 端口, 绑定的来源网段)：局域网码绑定本机 LAN IP，
# 跨网络码不绑定来源 IP（由客户端首次请求自动绑定），两者互不覆盖。
_pairing_qr_cache = {}


def set_shared_trust_store(store):
    """由主程序注入设备信任库；须在首次 get_shared_link 之前调用。"""
    global _shared_trust_store
    _shared_trust_store = store


def get_shared_engine():
    global _shared_engine
    if _shared_engine is None:
        _shared_engine = TransferEngine()
    return _shared_engine


def get_shared_link():
    """
    获取全局协同服务（WebSocket + UDP 发现 + 剪贴板同步）。
    「设备协同」页与「手机互传」页共用同一份，避免重复占端口。
    """
    global _shared_link
    if _shared_link is None:
        import link_service
        engine = get_shared_engine()
        _shared_link = link_service.LinkService(
            transfer_engine=engine, trust_store=_shared_trust_store)
        engine.link = _shared_link
    return _shared_link


def peek_shared_link():
    """只读取已创建的协同服务，不触发创建（主窗口全局轮询连接请求用）"""
    return _shared_link


def render_qr_to(canvas, text, size=240):
    """把任意文本画成二维码；供「手机互传」与「设备协同」共用"""
    canvas.delete("all")
    try:
        import qrcode_gen
        try:
            matrix = qrcode_gen.make_qr_matrix(text, ecc="M", border=2)
        except Exception:
            # v2 配对深链较长（token/key/nonce/udp），M 级容量不够时降到 L 级
            matrix = qrcode_gen.make_qr_matrix(text, ecc="L", border=2)
    except Exception:
        matrix = None
    if not matrix:
        canvas.create_rectangle(0, 0, size, size, fill="#fafafa", outline="")
        canvas.create_text(size / 2, size / 2, text="二维码生成失败",
                           fill="#faad14", font=("Microsoft YaHei", 10))
        return
    n = len(matrix)
    # 用整数像素绘制每个模块，避免长配对链接在 200~260px 时被抗锯齿糊掉
    cell = max(1, int((size - 16) // max(1, n)))
    total = cell * n
    offset = max(0, (int(size) - total) // 2)
    canvas.create_rectangle(0, 0, size, size, fill="#ffffff", outline="")
    for r in range(n):
        row = matrix[r]
        y0 = offset + r * cell
        for c in range(n):
            if row[c]:
                x0 = offset + c * cell
                canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell,
                                        fill="#000000", outline="")


def get_clipboard_files():
    """
    读取 Windows 剪贴板里“复制文件”得到的文件列表（CF_HDROP）。

    在资源管理器里选中任意文件按 Ctrl+C，本程序的消息框按 Ctrl+V 时
    会调用这里；返回空列表表示剪贴板里是普通文字，交给 Tk 正常粘贴。
    """
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT,
                                       wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT

    CF_HDROP = 15
    out = []
    try:
        if not user32.IsClipboardFormatAvailable(CF_HDROP):
            return out
        if not user32.OpenClipboard(None):
            return out
        try:
            handle = user32.GetClipboardData(CF_HDROP)
            if not handle:
                return out
            count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
            for i in range(min(int(count), 100)):
                length = shell32.DragQueryFileW(handle, i, None, 0)
                if not length:
                    continue
                buf = ctypes.create_unicode_buffer(length + 1)
                if shell32.DragQueryFileW(handle, i, buf, length + 1):
                    path = buf.value
                    if path and path not in out:
                        out.append(path)
        finally:
            user32.CloseClipboard()
    except Exception:
        return out
    return out


def copy_files_to_clipboard(paths):
    """
    把文件本体放进 Windows 剪贴板（CF_HDROP），效果等同资源管理器里 Ctrl+C：
    到别的文件夹/微信/邮件里可以直接 Ctrl+V 粘贴出这些文件。
    注意：文本复制用 tkinter 的 clipboard_append，这里必须走 Win32，
    因为 tkinter 只支持文本，不支持文件列表。
    """
    paths = [os.path.abspath(p) for p in (paths or []) if p and os.path.exists(p)]
    if not paths:
        return False

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

    GMEM_MOVEABLE = 0x0002
    CF_HDROP = 15

    # DROPFILES 头（20 字节）+ 以两个 \0 结尾的 UTF-16LE 路径列表
    file_list = "".join(p + "\x00" for p in paths) + "\x00"
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)   # pFiles, pt, fNC, fWide=True
    blob = header + file_list.encode("utf-16-le")

    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(blob))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return False
        ctypes.memmove(ptr, blob, len(blob))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_HDROP, handle):
            kernel32.GlobalFree(handle)
            return False
        return True          # 成功后句柄归系统所有，不能自己释放
    finally:
        user32.CloseClipboard()


def stop_shared_engine():
    """供主程序在退出时调用，确保端口被释放"""
    global _shared_engine, _shared_link
    if _shared_link is not None:
        try:
            _shared_link.stop()
        except Exception:
            pass
        _shared_link = None
    if _shared_engine is not None:
        try:
            _shared_engine.stop()
        except Exception:
            pass
        _shared_engine = None


def build(app, parent):
    return TransferPage(app, parent).build()


class TransferPage(PageBase):
    def __init__(self, app, parent):
        super().__init__(app, parent)
        self.engine = get_shared_engine()
        self._refresh_job = None
        self._qr_matrix = None
        self._last_msg_count = -1
        self._upnp_lease = None      # upnp_nat.LeaseManager（有限租约）
        self._pairing_rec = None     # 当前 v2 配对记录（同一二维码IP切换复用）
        self._pending_files = []     # 消息框里待随文字一起发送的附件
        self._target_devices = []    # 当前可选的目标手机名
        self._target_sig = None

    # ==================== 界面 ====================

    def build(self):
        T = self.app.THEME

        self.app.section_title(
            self.parent, "手机互传",
            "手机无需装 App：电脑开启服务后，手机浏览器扫描二维码或输入地址即可传文件、"
            "收发文字；装 App 可直接扫同一个二维码配对连接。数据不经过任何服务器。")

        # ============ 服务控制 + 二维码 ============
        top = self.app.card(self.parent, pady=(0, 10))
        inner = tk.Frame(top, bg=T.CARD_BG)
        inner.pack(fill=tk.X, padx=16, pady=14)

        # 左：二维码
        qr_holder = tk.Frame(inner, bg=T.CARD_BG)
        qr_holder.pack(side=tk.LEFT, padx=(0, 20))
        self.qr_canvas = tk.Canvas(qr_holder, width=200, height=200, bg="#ffffff",
                                   highlightthickness=1,
                                   highlightbackground=T.BORDER)
        self.qr_canvas.pack()
        tk.Label(qr_holder, text="浏览器 / App 扫码", bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                 font=("Microsoft YaHei", 8)).pack(pady=(5, 0))
        self._draw_qr_placeholder()

        # 右：控制区
        right = tk.Frame(inner, bg=T.CARD_BG)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.status_label = tk.Label(right, text="服务未启动", bg=T.CARD_BG,
                                     fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 11, "bold"),
                                     anchor=tk.W)
        self.status_label.pack(fill=tk.X, pady=(0, 6))

        self.url_label = tk.Label(right, text="点击下方按钮开启服务",
                                  bg=T.CARD_BG, fg=T.PRIMARY,
                                  font=("Consolas", 16, "bold"), anchor=tk.W)
        self.url_label.pack(fill=tk.X, pady=(0, 4))

        # 同一局域网不需要访问码；只有跨网络访问才需要
        self.pin_label = tk.Label(
            right, text="同一局域网免访问码，手机扫码即用",
            bg=T.CARD_BG, fg=T.TEXT_LIGHT,
            font=("Microsoft YaHei", 10), anchor=tk.W)
        self.pin_label.pack(fill=tk.X, pady=(0, 2))

        self.legacy_label = tk.Label(
            right, text="", bg=T.CARD_BG, fg=T.DANGER,
            font=("Microsoft YaHei", 9, "bold"), anchor=tk.W,
            justify=tk.LEFT, wraplength=520)
        self.legacy_label.pack(fill=tk.X, pady=(0, 6))
        if hs_netguard.allow_legacy():
            self.legacy_label.config(text=hs_netguard.legacy_warning())

        btn_row = tk.Frame(right, bg=T.CARD_BG)
        btn_row.pack(fill=tk.X, pady=(0, 8))
        self.start_btn = self.app.button(btn_row, "▶ 开启全部服务", self.toggle_service)
        self.start_btn.pack(side=tk.LEFT)
        self.app.button(btn_row, "📋 复制地址", self.copy_url, kind="ghost").pack(
            side=tk.LEFT, padx=8)
        self.app.button(btn_row, "📂 打开接收目录", self.open_folder, kind="ghost").pack(
            side=tk.LEFT)

        # App 扫码配对 / 多网卡地址（USB 网络共享、热点、蓝牙 PAN）
        app_row = tk.Frame(right, bg=T.CARD_BG)
        app_row.pack(fill=tk.X, pady=(0, 8))
        self.app.button(app_row, "📱 扫码连接", self.show_app_pair_qr,
                        kind="ghost").pack(side=tk.LEFT)
        self.app.button(app_row, "📶 PC 热点直连", self.show_hotspot_connect,
                        kind="ghost").pack(side=tk.LEFT, padx=8)
        self.app.button(app_row, "🌐 所有地址", self.show_addresses,
                        kind="ghost").pack(side=tk.LEFT)

        # 设置区
        set_row = tk.Frame(right, bg=T.CARD_BG)
        set_row.pack(fill=tk.X, pady=(4, 0))

        tk.Label(set_row, text="跨网络访问码：", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.pin_var = tk.StringVar(value="")
        tk.Entry(set_row, textvariable=self.pin_var, width=22,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(0, 12))

        tk.Label(set_row, text="保存目录：", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.dir_var = tk.StringVar(value=self.engine.save_dir)
        tk.Entry(set_row, textvariable=self.dir_var, width=34,
                 font=("Microsoft YaHei", 8)).pack(side=tk.LEFT)
        self.app.button(set_row, "浏览", self.browse_dir, kind="ghost").pack(
            side=tk.LEFT, padx=6)

        # 跨网络访问（默认关闭；开启必须设置访问码）
        wan_row = tk.Frame(right, bg=T.CARD_BG)
        wan_row.pack(fill=tk.X, pady=(6, 0))
        self.wan_var = tk.BooleanVar(value=bool(getattr(self.engine, "allow_wan", False)))
        tk.Checkbutton(
            wan_row, text="允许跨网络访问（必须设置访问码）", variable=self.wan_var,
            command=self.on_wan_toggle, bg=T.CARD_BG, fg=T.TEXT,
            activebackground=T.CARD_BG, selectcolor=T.CARD_BG,
            font=("Microsoft YaHei", 9),
        ).pack(side=tk.LEFT)
        self.app.button(wan_row, "🔌 自动映射", self.auto_map_port,
                        kind="ghost").pack(side=tk.LEFT, padx=(8, 0))
        self.app.button(wan_row, "🌐 公网地址", self.show_public_address,
                        kind="ghost").pack(side=tk.LEFT, padx=8)

        # 使用提示
        self.app.hint(
            self.parent,
            "使用步骤：① 手机和电脑连同一个 WiFi　② 手机扫二维码（或自动发现）即用，"
            "局域网内无需访问码　③ 在网页中选择上传文件 / 发送文字。"
            "「手机互传」与「设备协同」共用同一个服务，开启任一处即可。",
            color=T.TEXT_LIGHT)

        # ============ 会话区（像微信一样：文字和文件在同一条时间线上） ============
        chat_card = tk.Frame(self.parent, bg=T.CARD_BG, bd=0,
                             highlightbackground=T.BORDER, highlightthickness=1)
        chat_card.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 4))
        self.chat_card = chat_card

        head = tk.Frame(chat_card, bg=T.CARD_BG)
        head.pack(fill=tk.X, padx=12, pady=(8, 4))
        tk.Label(head, text="💬 和手机的消息", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        tk.Label(head, text="左边是手机发来的，右边是你发的；点消息旁的「复制」即可复制",
                 bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                 font=("Microsoft YaHei", 8)).pack(side=tk.LEFT, padx=10)
        self.app.button(head, "📂 接收目录", self.open_folder,
                        kind="ghost").pack(side=tk.RIGHT)
        self.app.button(head, "🗑 清空", self.clear_chat,
                        kind="ghost").pack(side=tk.RIGHT, padx=(0, 6))
        self.chat_expand_btn = self.app.button(
            head, "⛶ 展开", self.toggle_chat_expand, kind="ghost")
        self.chat_expand_btn.pack(side=tk.RIGHT, padx=(0, 6))
        tk.Label(head, text="发送给：", bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                 font=("Microsoft YaHei", 8)).pack(side=tk.RIGHT, padx=(8, 2))
        self.target_var = tk.StringVar(value="")
        self.target_combo = ttk.Combobox(
            head, textvariable=self.target_var, state="readonly", width=18,
            font=("Microsoft YaHei", 8))
        self.target_combo.pack(side=tk.RIGHT)

        chat_holder = tk.Frame(chat_card, bg="#f7f9fc")
        chat_holder.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))
        chat_scroll = tk.Scrollbar(chat_holder)
        chat_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.chat = tk.Text(chat_holder, wrap=tk.WORD, relief=tk.FLAT, bd=0,
                            bg="#f7f9fc", fg=T.TEXT, padx=14, pady=8,
                            font=("Microsoft YaHei", 9),
                            state=tk.DISABLED, cursor="arrow",
                            yscrollcommand=chat_scroll.set)
        self.chat.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        chat_scroll.config(command=self.chat.yview)
        self._chat_file_seq = 0
        self._init_chat_tags()

        # 附件区：在任意位置复制文件后，直接在消息框 Ctrl+V 即可附加
        self.attach_bar = tk.Frame(chat_card, bg=T.CARD_BG)
        self.attach_bar.pack(fill=tk.X, padx=10, pady=(0, 2))

        # 输入区
        bar = tk.Frame(chat_card, bg=T.CARD_BG)
        bar.pack(fill=tk.X, padx=10, pady=(0, 6))
        self.send_text = tk.Text(bar, height=3, font=("Microsoft YaHei", 9),
                                 wrap=tk.WORD, relief=tk.FLAT,
                                 highlightthickness=1,
                                 highlightbackground=T.BORDER,
                                 highlightcolor=T.PRIMARY)
        self.send_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.send_text.bind("<Control-Return>", self._on_ctrl_enter)
        self.send_text.bind("<Control-v>", self._on_input_paste)
        self.send_text.bind("<Control-V>", self._on_input_paste)
        self.send_text.bind("<Shift-Insert>", self._on_input_paste)
        btns = tk.Frame(bar, bg=T.CARD_BG)
        btns.pack(side=tk.LEFT, padx=(8, 0), fill=tk.Y)
        self.app.button(btns, "发送", self.do_send_text).pack(fill=tk.X, pady=(0, 4))
        self.app.button(btns, "📎 添加文件", self.pick_attachments,
                        kind="ghost").pack(fill=tk.X)
        self._render_attachments()

        tk.Label(chat_card,
                 text="Enter 换行 · Ctrl+Enter 发送 · 可直接 Ctrl+V 粘贴文件，"
                      "文字和附件会一起发送；双击文件消息可打开",
                 bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 8)).pack(
            anchor=tk.W, padx=12, pady=(0, 6))

        # 切页时销毁的是 parent 的直接子控件，必须盯住本页自己的根控件
        self.bind_page_destroy()
        grade_buttons(self.parent, self.app.THEME)
        self._schedule_refresh()
        # 共享服务由全局持有，切页/销毁页面都不停止；只在退出程序时统一停止
        # 麦克风确认由主窗口统一轮询，任意页面都能收到，避免切页后请求丢失

        # 若服务已在运行（从别的页面切回来），恢复显示
        link = self._try_link()
        if self.engine.is_running() or bool(link and link.is_running()):
            self._update_service_ui(True, self.engine.get_url())
        return self

    def _on_destroy(self, event=None):
        """兼容旧调用点；统一清理由 PageBase 负责。"""
        if self.is_alive() and (
                event is None or not self._root_widgets
                or event.widget in self._root_widgets):
            self._stop_upnp()
        super()._on_destroy(event)
        self._refresh_job = None

    # ==================== 二维码绘制 ====================

    def _render_qr_to(self, canvas, text, size=240):
        """把任意文本画成二维码（App 扫码配对弹窗用）"""
        return render_qr_to(canvas, text, size)

    @staticmethod
    def _pair_deeplink(ip, port, code, name, rec=None):
        """
        构造 App 配对深链。
        rec 非空时走协议 v2：二维码带出 token/key/nonce/udp_secret；
        rec 为空时保留旧版链接（仅供手工兼容测试，不主动使用）。
        """
        if rec:
            import qrcode_gen
            # 二维码容量有限：主机名过长/中文名会撑爆 v2 深链，显示名退化为「电脑」
            safe_name = str(name or "")
            if len(safe_name.encode("utf-8")) > 20:
                safe_name = "电脑"
            return qrcode_gen.pairing_v2_deeplink(
                ip, port, code, safe_name,
                rec["token"], rec["key"], rec["nonce"], rec["udp_secret"])
        query = urllib.parse.urlencode({
            "ip": ip, "port": int(port), "code": str(code), "name": name or "",
        })
        return "cmlink://pair?" + query

    def _ensure_pairing_qr(self, ip, port, bind_ip=None):
        """
        取得当前 IP:端口 对应的 v2 配对记录；服务重启/换网段/换用途时才换新。

        bind_ip：token 允许的来源网段。局域网码传本机 LAN IP（只允许同网段）；
        跨网络码传空串，让电脑按客户端首次请求的出口 IP 自动绑定。
        """
        link = self._try_link()
        if link is None or not link.is_running():
            return None
        bind = ip if bind_ip is None else bind_ip
        key = (str(ip), int(port), str(bind))
        rec = _pairing_qr_cache.get(key)
        if rec and rec.get("token"):
            return rec
        name = socket.gethostname() or "电脑"
        try:
            rec = link.issue_pairing_v2(device=name, ip=bind, name=name)
        except Exception:
            return None
        rec["ip"] = ip
        rec["port"] = int(port)
        _pairing_qr_cache[key] = rec
        return rec

    def _pair_qr_text(self, ip=None, port=None, wan=False):
        """浏览器 + App 共用的二维码内容；跨网络码会带上访问码。"""
        if not self.engine.is_running():
            return ""
        port = int(port or self._listen_port())
        ip = ip or (get_local_ips() or [""])[0]
        if not ip:
            return self.engine.get_url()
        rec = self._ensure_pairing_qr(ip, port, bind_ip="" if wan else None)
        if not rec:
            return self.engine.get_url()
        if wan:
            # 公网地址加入 Host 白名单，跨网络的浏览器/App 才能通过 Host 校验
            try:
                self.engine.add_wan_host(ip)
            except Exception:
                pass
        import qrcode_gen
        return qrcode_gen.pairing_browser_qr(
            ip, port, rec.get("code", ""), rec.get("token", ""),
            rec.get("key", ""), rec.get("nonce", ""), rec.get("udp_secret", ""),
            pin=(self.engine.pin or "") if wan else "")

    def show_app_pair_qr(self):
        """显示 App 深链配对二维码，支持多网卡地址切换"""
        link = self._try_link()
        if link is None or not link.is_running() or not self.engine.is_running():
            self.app.show_warning("提示", "请先开启服务，再让手机扫码配对")
            return
        ips = all_local_ipv4()
        v6s = local_ipv6_addresses()
        values = list(ips) + [a for a in v6s if a not in ips]
        if not values:
            self.app.show_warning("提示", "未获取到本机局域网地址，请检查网络连接")
            return

        T = self.app.THEME
        port = self._listen_port()
        name = socket.gethostname() or "电脑"
        ip_sel = values[0]
        rec = self._ensure_pairing_qr(ip_sel, port)
        if not rec:
            self.app.show_error("配对失败", "无法生成 v2 配对凭据")
            return
        code = rec["code"]

        win = tk.Toplevel(self.app.root)
        win.title("扫码连接")
        win.configure(bg=T.CARD_BG)
        win.transient(self.app.root)
        win.resizable(False, False)

        rec_box = tk.Frame(win, bg=T.CARD_BG)
        rec_box.pack(fill=tk.X, padx=16, pady=(8, 0))

        def use_hotspot():
            try:
                win.destroy()
            except Exception:
                pass
            self.show_hotspot_connect()

        def rec_done(res):
            res = res or {}
            try:
                if res.get("ok") and not hs_hotspot.uplink_is_wifi(res.get("uplink")):
                    tk.Label(rec_box,
                             text="推荐：手机就在电脑旁时，用「PC 热点直连」扫码可自动入网，"
                                  "不需要手机先连 Wi-Fi。",
                             bg=T.CARD_BG, fg=T.PRIMARY,
                             font=("Microsoft YaHei", 9), justify=tk.LEFT,
                             wraplength=420).pack(anchor=tk.W)
                    self.app.button(rec_box, "改用 PC 热点直连", use_hotspot,
                                    kind="ghost").pack(anchor=tk.W, pady=(4, 0))
                elif str(res.get("state")) == "On":
                    tk.Label(rec_box, text="PC 热点已开启，可直接查看热点二维码。",
                             bg=T.CARD_BG, fg=T.PRIMARY,
                             font=("Microsoft YaHei", 9)).pack(anchor=tk.W)
                    self.app.button(rec_box, "打开 PC 热点二维码", use_hotspot,
                                    kind="ghost").pack(anchor=tk.W, pady=(4, 0))
            except Exception:
                pass

        try:
            self.app.run_async(lambda _p: hs_hotspot.probe(),
                               on_done=self.guard(rec_done))
        except Exception:
            pass

        tk.Label(win, text="选择手机能访问的电脑地址：", bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 10)).pack(anchor=tk.W, padx=16, pady=(14, 4))
        ip_var = tk.StringVar(value=values[0])
        combo = ttk.Combobox(win, textvariable=ip_var, values=values, state="readonly",
                             width=40, font=("Consolas", 10))
        combo.pack(anchor=tk.W, padx=16, pady=(0, 8))

        wan_hint = tk.Label(win, text="", bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                            font=("Microsoft YaHei", 9), justify=tk.LEFT,
                            wraplength=380)
        wan_hint.pack(anchor=tk.W, padx=16, pady=(0, 6))
        if getattr(self.engine, "allow_wan", False):
            wan_hint.config(text="正在探测公网地址…（跨网络需路由器已把 TCP %d 映射到本机）"
                                 % port)
        else:
            wan_hint.config(text="跨网络连接：请先在「手机互传」页勾选「允许跨网络访问」"
                                 "并设置访问码")

        def add_public_ip(ip):
            if not ip:
                wan_hint.config(text="未探测到公网 IPv4；可先完成端口映射，"
                                     "或改用手机热点 / Tailscale 组网后选对应地址")
                return
            vals = list(combo["values"])
            if ip not in vals:
                vals.append(ip)
                combo["values"] = vals
            wan_hint.config(text="已发现公网地址 %s：选中它即可生成跨网络二维码"
                                 "（需路由器已映射 TCP %d）" % (ip, port))

        if getattr(self.engine, "allow_wan", False):
            try:
                self.app.run_async(lambda _p: fetch_public_ip(),
                                   on_done=self.guard(add_public_ip))
            except Exception:
                pass

        canvas = tk.Canvas(win, width=360, height=360, bg="#ffffff",
                           highlightthickness=1, highlightbackground=T.BORDER)
        canvas.pack(padx=16, pady=(4, 8))

        info = tk.Label(win, text="", bg=T.CARD_BG, fg=T.PRIMARY,
                        font=("Microsoft YaHei", 9), justify=tk.LEFT)
        info.pack(anchor=tk.W, padx=16, pady=(0, 6))

        pin_text = ("同一局域网扫码免访问码；跨网络二维码会把访问码放进 # 片段，"
                    "浏览器扫码后自动填入，App 扫码直接配对")
        tk.Label(win, text=pin_text, bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                 font=("Microsoft YaHei", 9), justify=tk.LEFT, wraplength=380).pack(
            anchor=tk.W, padx=16, pady=(0, 4))
        if hs_netguard.allow_legacy():
            tk.Label(win, text=hs_netguard.legacy_warning(), bg=T.CARD_BG,
                     fg=T.DANGER, font=("Microsoft YaHei", 9, "bold"),
                     justify=tk.LEFT, wraplength=380).pack(
                anchor=tk.W, padx=16, pady=(0, 4))

        tk.Label(win,
                 text="同一个二维码：手机相机扫 → 打开网页；App 内扫码 → 自动配对连接。\n"
                      "二维码含会话密钥，6 位配对码仅用于人工核对。\n"
                      "USB 网络共享 / 手机热点 / 蓝牙 PAN 下，请选择对应网段的地址。\n"
                      "电脑有公网 IPv6 时，下拉框会列出 IPv6 地址，可直接跨网络扫码。",
                 bg=T.CARD_BG, fg=T.TEXT_LIGHT, font=("Microsoft YaHei", 9),
                 justify=tk.LEFT).pack(anchor=tk.W, padx=16, pady=(0, 10))

        def current_link():
            ip_now = ip_var.get().strip()
            wan = bool(ip_now) and not is_private_ip(ip_now)
            return self._pair_qr_text(ip_now, port, wan=wan)

        def render(*_args):
            ip_now = ip_var.get().strip()
            wan = bool(ip_now) and not is_private_ip(ip_now)
            deep = current_link()
            self._render_qr_to(canvas, deep, 360)
            shown = ("[%s]:%d" % (ip_now, port)) if ":" in ip_now else (
                "%s:%d" % (ip_now, port))
            extra = ""
            if wan:
                if getattr(self.engine, "allow_wan", False):
                    extra = ("\n跨网络二维码：浏览器扫码会自动带上访问码；"
                             "App 扫码后直接配对")
                else:
                    extra = ("\n⚠ 跨网络地址需要先在「手机互传」页开启"
                             "「允许跨网络访问」并设置访问码")
            info.config(text="配对码（人工核对）：%s    地址：%s\n"
                             "浏览器与 App 通用；扫码一次即可长期连接，"
                             "直到在「设备信任」页移除%s"
                             % (code, shown, extra))

        def copy_link():
            # 链接内含会话密钥与 token，复制后可能进入剪贴板历史/同步；
            # 默认不提供静默复制，必须显式确认。
            if not self._confirm(
                    "复制配对链接的风险",
                    "配对链接包含会话密钥和访问凭据，复制到剪贴板后可能被剪贴板历史、"
                    "云同步或其它程序读取。\n\n只有确实需要通过安全渠道发送时才复制。"
                    "是否继续？"):
                return
            try:
                self.app.root.clipboard_clear()
                self.app.root.clipboard_append(current_link())
                self.app.set_status("已复制扫码连接地址（长期有效，可随时吊销）")
            except Exception:
                pass

        combo.bind("<<ComboboxSelected>>", render)
        bottom = tk.Frame(win, bg=T.CARD_BG)
        bottom.pack(fill=tk.X, padx=16, pady=(0, 14))
        self.app.button(bottom, "复制配对链接", copy_link,
                        kind="ghost").pack(side=tk.LEFT)
        self.app.button(bottom, "关闭", win.destroy,
                        kind="ghost").pack(side=tk.RIGHT)
        render()

    # ---------- PC 热点直连（手机扫码自动入网） ----------

    def show_hotspot_connect(self):
        """开启电脑热点，并给出 App 一键入网 / 浏览器入网两种二维码。"""
        link = self._try_link()
        if link is None or not link.is_running() or not self.engine.is_running():
            self.app.show_warning("提示", "请先开启服务，再使用「PC 热点直连」")
            return
        info = getattr(self, "_hotspot_info", {}) or {}
        if info.get("on") and info.get("ip") and info.get("password"):
            self._show_hotspot_qr(info)
            return

        def done(res):
            res = res or {}
            if not res.get("ok"):
                self.app.show_warning(
                    "PC 热点不可用",
                    "%s\n\n可以改用：\n"
                    "① 手机开热点，让电脑连上热点\n"
                    "② Tailscale / ZeroTier 组网\n"
                    "③ 公网 IPv4 / IPv6 地址扫码"
                    % (res.get("error") or "系统未提供移动热点"))
                return
            # 已经开着（例如切页后回来）：尝试直接复用
            if str(res.get("state")) == "On" and res.get("ssid") and res.get("password"):
                ips = all_local_ipv4(force=True)
                pref = [a for a in ips if a.startswith("192.168.137.")]
                if pref:
                    self._hotspot_info = {
                        "on": True, "ssid": res["ssid"],
                        "password": res["password"], "ip": pref[0]}
                    self.engine.add_wan_host(pref[0])
                    self._show_hotspot_qr(self._hotspot_info)
                    return
            if hs_hotspot.uplink_is_wifi(res.get("uplink")):
                if not self.app.ask_yes_no(
                        "可能断开当前 Wi-Fi",
                        "电脑正在用 Wi-Fi 上网，开启热点可能让电脑断开当前 Wi-Fi。\n\n"
                        "更稳妥：手机开热点让电脑连，或先插网线。\n\n仍要开启吗？"):
                    return
            if not self.app.ask_yes_no(
                    "开启 PC 热点",
                    "将开启电脑 Wi-Fi 热点（随机 SSID / 12 位密码）。\n"
                    "手机扫码后会自动加入热点并连接，不需要公网或路由器设置。\n\n"
                    "继续吗？"):
                return
            self.app.set_status("正在开启 PC 热点…")
            self.app.run_async(self._hotspot_start_work,
                               on_done=self.guard(self._hotspot_started))

        self.app.set_status("正在检查 PC 热点能力…")
        self.app.run_async(lambda _p: hs_hotspot.probe(),
                           on_done=self.guard(done))

    def _hotspot_start_work(self, _progress):
        global _hotspot_running
        before = set(all_local_ipv4(force=True))
        res = hs_hotspot.start()
        if not res.get("ok"):
            return res
        ip = ""
        for _ in range(8):
            time.sleep(1)
            after = all_local_ipv4(force=True)
            cand = [a for a in after if a not in before and is_private_ip(a)]
            pref = [a for a in cand if a.startswith("192.168.137.")]
            if pref or cand:
                ip = (pref or cand)[0]
                break
        if not ip:
            pref = [a for a in all_local_ipv4(force=True)
                    if a.startswith("192.168.137.")]
            if pref:
                ip = pref[0]
        res["ip"] = ip
        if res.get("ok") and ip:
            _hotspot_running = True
        return res

    def _hotspot_started(self, res):
        res = res or {}
        if not res.get("ok") or not res.get("ip"):
            try:
                hs_hotspot.stop()
            except Exception:
                pass
            self.app.show_warning(
                "热点开启失败",
                (res.get("error") or "没有获取到热点地址") +
                "\n\n可以改用手机热点或 Tailscale / ZeroTier。")
            return
        info = {"on": True, "ssid": res.get("ssid", ""),
                "password": res.get("password", ""), "ip": res.get("ip", "")}
        self._hotspot_info = info
        try:
            self.engine.add_wan_host(info["ip"])
        except Exception:
            pass
        self.app.set_status("PC 热点已开启：%s（%s）" % (info["ssid"], info["ip"]))
        self._show_hotspot_qr(info)

    def _show_hotspot_qr(self, info):
        """热点二维码：App 一键入网 + 浏览器/Wi-Fi 入网两种模式。"""
        T = self.app.THEME
        port = self._listen_port()
        name = socket.gethostname() or "电脑"
        rec = self._ensure_pairing_qr(info["ip"], port)
        if not rec:
            self.app.show_error("配对失败", "无法生成 v2 配对凭据")
            return
        code = rec["code"]
        safe_name = str(name or "电脑")
        if len(safe_name.encode("utf-8")) > 20:
            safe_name = "电脑"
        import qrcode_gen
        app_qr = qrcode_gen.pairing_v2_deeplink(
            info["ip"], port, code, safe_name,
            rec.get("token", ""), rec.get("key", ""),
            rec.get("nonce", ""), rec.get("udp_secret", ""),
            ssid=info["ssid"], pwd=info["password"])
        wifi_qr = _wifi_qr_text(info["ssid"], info["password"])
        url = "http://%s:%d/" % (info["ip"], port)

        win = tk.Toplevel(self.app.root)
        win.title("PC 热点直连")
        win.configure(bg=T.CARD_BG)
        win.transient(self.app.root)
        win.resizable(False, False)

        tk.Label(win, text="手机扫码后自动加入电脑热点并连接",
                 bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 11, "bold")).pack(
            anchor=tk.W, padx=16, pady=(14, 2))
        tk.Label(win, text="SSID：%s    密码：%s    地址：%s:%d"
                          % (info["ssid"], info["password"], info["ip"], port),
                 bg=T.CARD_BG, fg=T.PRIMARY,
                 font=("Consolas", 9)).pack(anchor=tk.W, padx=16, pady=(0, 8))

        canvas = tk.Canvas(win, width=340, height=340, bg="#ffffff",
                           highlightthickness=1, highlightbackground=T.BORDER)
        canvas.pack(padx=16, pady=(4, 6))

        hint = tk.Label(win, text="", bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                        font=("Microsoft YaHei", 9), justify=tk.LEFT,
                        wraplength=400)
        hint.pack(anchor=tk.W, padx=16, pady=(0, 6))

        def render_app():
            self._render_qr_to(canvas, app_qr, 340)
            hint.config(text="① 打开 App 首页「📷 扫码连接电脑」\n"
                             "② 扫描此码：自动加入热点并连接\n"
                             "（系统可能弹一次「加入网络」确认，点允许即可）")

        def render_wifi():
            self._render_qr_to(canvas, wifi_qr, 340)
            hint.config(text="① 用手机相机/浏览器扫此码，加入 Wi-Fi「%s」\n"
                             "② 加入后浏览器打开：%s\n"
                             "（App 用户可直接用左边的「App 一键连接」码）"
                        % (info["ssid"], url))

        mode_row = tk.Frame(win, bg=T.CARD_BG)
        mode_row.pack(fill=tk.X, padx=16, pady=(0, 8))
        self.app.button(mode_row, "App 一键连接（推荐）", render_app,
                        kind="ghost").pack(side=tk.LEFT)
        self.app.button(mode_row, "浏览器 / Wi-Fi 入网", render_wifi,
                        kind="ghost").pack(side=tk.LEFT, padx=8)

        def stop_and_close():
            global _hotspot_running

            def work(_p):
                return hs_hotspot.stop()

            def done(_res):
                global _hotspot_running
                _hotspot_running = False
                self._hotspot_info = {"on": False}
                self.app.set_status("PC 热点已关闭")
                try:
                    win.destroy()
                except Exception:
                    pass

            self.app.set_status("正在关闭 PC 热点…")
            self.app.run_async(work, on_done=self.guard(done))

        bottom = tk.Frame(win, bg=T.CARD_BG)
        bottom.pack(fill=tk.X, padx=16, pady=(0, 14))
        self.app.button(bottom, "关闭热点", stop_and_close,
                        kind="ghost").pack(side=tk.LEFT)
        self.app.button(bottom, "关闭窗口（保持热点）", win.destroy,
                        kind="ghost").pack(side=tk.RIGHT)
        render_app()

    def show_addresses(self):
        """列出所有网卡地址，便于 USB/热点/蓝牙 PAN 场景选择"""
        ips = all_local_ipv4()
        port = self._listen_port()
        if not ips:
            self.app.show_warning("提示", "未获取到本机局域网地址，请检查网络连接")
            return
        lines = ["本机监听端口：%d" % port, "", "手机能访问的地址："]
        for ip in ips:
            lines.append("  http://%s:%d" % (ip, port))
        lines += [
            "",
            "USB 网络共享 / 手机热点 / 蓝牙 PAN 建立后，这里会出现对应网段的地址。",
            "选择手机所在网段的地址，再用「App 扫码配对」生成二维码。",
            "没有 Wi-Fi 时：手机开启 USB 网络共享或热点，电脑连上后回到 App 点「自动发现」。",
        ]
        self.app.show_info("所有地址", "\n".join(lines))

    def _draw_qr_placeholder(self):
        c = self.qr_canvas
        c.delete("all")
        c.create_rectangle(0, 0, 200, 200, fill="#fafafa", outline="")
        c.create_text(100, 92, text="📱", font=("Segoe UI Emoji", 30))
        c.create_text(100, 130, text="开启服务后显示二维码",
                      fill="#bfbfbf", font=("Microsoft YaHei", 9))

    def _draw_qr(self, url):
        """生成并绘制二维码"""
        c = self.qr_canvas
        c.delete("all")

        if not url:
            self._draw_qr_placeholder()
            return

        matrix = None
        try:
            import qrcode_gen
            try:
                matrix = qrcode_gen.make_qr_matrix(url, ecc="M", border=2)
            except Exception:
                # 浏览器 / App 共用二维码较长，M 级放不下时自动降级 L
                matrix = qrcode_gen.make_qr_matrix(url, ecc="L", border=2)
        except Exception:
            matrix = None

        if not matrix:
            # 二维码模块不可用时降级：显示醒目文字地址
            c.create_rectangle(0, 0, 200, 200, fill="#fafafa", outline="")
            c.create_text(100, 76, text="二维码不可用", fill="#faad14",
                          font=("Microsoft YaHei", 10, "bold"))
            c.create_text(100, 106, text="请在手机浏览器手动输入\n下方显示的地址",
                          fill="#8c8c8c", font=("Microsoft YaHei", 8),
                          justify=tk.CENTER)
            return

        n = len(matrix)
        if n <= 0:
            return
        size = 200
        cell = max(1, int((size - 12) // max(1, n)))
        total = cell * n
        offset = max(0, (size - total) // 2)
        c.create_rectangle(0, 0, size, size, fill="#ffffff", outline="")
        for r in range(n):
            row = matrix[r]
            y0 = offset + r * cell
            for cc in range(n):
                if row[cc]:
                    x0 = offset + cc * cell
                    c.create_rectangle(x0, y0, x0 + cell, y0 + cell,
                                       fill="#000000", outline="")
        self._qr_matrix = matrix

    # ==================== 服务控制 ====================

    def toggle_service(self):
        link = self._try_link()
        running = self.engine.is_running() or bool(link and link.is_running())
        if running:
            ok, msg = self.engine.stop() if self.engine.is_running() else (True, "")
            # 传输服务和协同服务是一体的：关就一起关
            if link is not None and link.is_running():
                try:
                    link.stop()
                except Exception:
                    pass
            self._update_service_ui(False, "")
            self.app.set_status(msg or "服务已停止")
            return

        # 访问码只用于跨网络访问；留空时沿用默认值，局域网不受影响
        pin = self.pin_var.get().strip()
        if pin:
            self.engine.pin = pin

        target_dir = self.dir_var.get().strip()
        if target_dir and os.path.normcase(target_dir) != os.path.normcase(self.engine.save_dir):
            ok, res = self.engine.set_save_dir(target_dir)
            if not ok:
                self.app.show_error("目录无效", res)
                return

        ok, msg = self.engine.start()
        if not ok:
            self.app.show_error("启动失败", msg)
            return

        # 同时拉起协同服务（WebSocket / UDP 发现 / 配对），
        # 否则手机 App 只能访问网页接口，连不上实时通道。
        link = self._try_link()
        if link is not None and not link.is_running():
            ok2, msg2 = link.start()
            if not ok2:
                self.app.set_status("文件服务已启动，但协同服务失败：" + msg2)

        url = self.engine.get_url()
        self._update_service_ui(True, url)
        self.app.set_status(msg)

    def _try_link(self):
        """拿到共享的协同服务实例；audio/协议模块异常时不拖垮传输服务"""
        try:
            return get_shared_link()
        except Exception:
            return None

    def _on_link_event(self, kind, payload=None):
        """
        link_service 事件回调（由 PageBase.attach_link_events 转到主线程）。
        麦克风接入必须电脑端二次确认，未确认前不打开声卡。
        """
        if kind != "mic_request" or not isinstance(payload, dict):
            return
        rid = payload.get("requestId") or payload.get("request_id") or ""
        if not rid:
            return
        device = payload.get("device") or "手机"
        approved = self._confirm(
            "麦克风接入确认",
            "%s 请求使用电脑麦克风。\n允许后才会打开声卡并开始转播。\n\n是否允许？" % device)
        link = self._try_link()
        if link is None:
            return
        try:
            ok, msg = link.confirm_mic(rid, approved)
        except Exception as e:
            self._error("麦克风确认失败", str(e))
            return
        self._set_status(msg or ("已允许麦克风" if approved else "已拒绝麦克风"))
        if approved and ok:
            try:
                status = link.mic_status() or {}
                if status.get("needs_confirmation"):
                    # 立体声混音会把电脑正在播放的声音一起送出去，必须单独确认
                    mix_ok = self._confirm(
                        "立体声混音确认",
                        "当前没有检测到虚拟麦克风，若回退到「立体声混音」，"
                        "电脑正在播放的会议/音乐等声音也会被一并送入对端。\n\n"
                        "是否仍要开启？")
                    link.confirm_stereo_mix_route(bool(mix_ok))
            except Exception:
                pass

    def _update_service_ui(self, running, url):
        T = self.app.THEME
        if running:
            self.status_label.config(
                text="✓ 服务运行中（手机互传 + 设备协同共用）", fg=T.ACCENT)
            self.url_label.config(text=url or "未获取到局域网地址", fg=T.PRIMARY)
            self.start_btn.config(text="⏹ 停止全部服务", bg=T.DANGER, fg="white")
            if getattr(self.engine, "allow_wan", False):
                default_pin = hs_netguard.get_pin()
                pin = self.engine.pin or default_pin
                self.pin_label.config(text="跨网络访问码：%s" % pin, fg=T.WARNING)
            else:
                self.pin_label.config(text="同一局域网免访问码，手机扫码即用",
                                      fg=T.TEXT_LIGHT)
            if hs_netguard.allow_legacy():
                self.legacy_label.config(text=hs_netguard.legacy_warning(), fg=T.DANGER)
            qr_text = self._pair_qr_text()
            if qr_text.startswith("http://") and "#hs?" not in qr_text:
                qr_text += ("&" if "?" in qr_text else "?") + "v=3"
            self._draw_qr(qr_text)
        else:
            self.status_label.config(text="服务未启动", fg=T.TEXT_LIGHT)
            self.url_label.config(text="点击下方按钮开启服务", fg=T.TEXT_LIGHT)
            self.start_btn.config(text="▶ 开启全部服务", bg=T.PRIMARY, fg="white")
            self.pin_label.config(text="同一局域网免访问码，手机扫码即用",
                                  fg=T.TEXT_LIGHT)
            self._draw_qr_placeholder()

    def copy_url(self):
        url = self.engine.get_url() if self.engine.is_running() else ""
        if not url:
            self.app.show_warning("提示", "请先开启服务")
            return
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(url)
            self.app.set_status(f"已复制：{url}")
        except Exception:
            pass

    def open_folder(self):
        try:
            os.makedirs(self.engine.save_dir, exist_ok=True)
            os.startfile(self.engine.save_dir)
        except Exception as e:
            self.app.show_error("打开失败", str(e))

    def browse_dir(self):
        from tkinter import filedialog
        d = filedialog.askdirectory(title="选择接收文件的保存目录",
                                    initialdir=self.engine.save_dir)
        if not d:
            return
        # 立即应用并持久化：否则切页/重开后会回到默认目录
        ok, res = self.engine.set_save_dir(d)
        if ok:
            self.dir_var.set(self.engine.save_dir)
            self.app.set_status("接收目录已改为：" + self.engine.save_dir)
        else:
            self.app.show_error("目录无效", res)

    # ---------- 跨网络访问 ----------

    def on_wan_toggle(self):
        enabled = bool(self.wan_var.get())
        if enabled:
            pin = self.pin_var.get().strip()
            if len(pin) < 4:
                self.app.show_warning(
                    "需要访问码",
                    "跨网络访问必须设置 4 位以上访问码，\n"
                    "否则互联网上任何人都能访问这台电脑。\n\n"
                    "请先在上方「跨网络访问码」里填写，再回来勾选。")
                self.wan_var.set(False)
                return
            port = self._listen_port()
            if not self.app.ask_yes_no(
                    "开放公网访问",
                    "开启后，知道公网地址的人可以访问传输服务；\n"
                    "读写文件和文字仍需正确访问码或配对 token。\n\n"
                    "请确认：\n"
                    "① 路由器已把 TCP %d 映射到本机（可用下方「自动映射」一键完成）\n"
                    "② 只在可信网络下使用\n\n继续吗？" % port):
                self.wan_var.set(False)
                return
            # 立即生效，避免服务已启动时还沿用旧访问码
            self.engine.pin = pin
        else:
            # 关闭跨网络时停止租约续期线程 + 撤销映射，并关闭 UPnP 总开关
            self._stop_upnp()
        self.engine.allow_wan = enabled
        self.app.set_status("已" + ("开启" if enabled else "关闭") + "跨网络访问")
        self._update_service_ui(self.engine.is_running(), self.engine.get_url())

    def _stop_upnp(self):
        """停止 UPnP 租约并撤销映射；页面销毁时也会调用（D2）"""
        lease, self._upnp_lease = self._upnp_lease, None

        def work():
            if lease is not None:
                try:
                    lease.stop()
                except Exception:
                    pass
            else:
                try:
                    unmap_port(self._listen_port())
                except Exception:
                    pass
            try:
                upnp_nat.set_enabled(False)
            except Exception:
                pass

        t = threading.Thread(target=work, daemon=True)
        t.start()
        self.thread_register(t)

    def _listen_port(self):
        try:
            if self.engine._server is not None:
                return self.engine._server.server_address[1]
        except Exception:
            pass
        return self.engine.port or 8080

    def auto_map_port(self):
        """UPnP 一键把外网端口映射到本机（失败时给出替代方案）"""
        pin = self.pin_var.get().strip()
        if len(pin) < 4:
            self.app.show_warning(
                "需要访问码",
                "自动映射会把服务暴露到公网，必须先设置 4 位以上访问码。\n\n"
                "请先在上方「跨网络访问码」里填写，再点「自动映射」。")
            return
        port = self._listen_port()

        def work(_progress):
            # UPnP 默认禁用：只有用户点了「自动映射」才显式开启，
            # 并使用 1 小时有限租约，由 LeaseManager 负责续期/撤销。
            try:
                upnp_nat.set_enabled(True)
            except Exception as e:
                return {"error": "无法启用 UPnP：%s" % e}
            try:
                lease = upnp_nat.LeaseManager(port, lease_seconds=3600)
                ok, info = lease.start()
                if ok:
                    self._upnp_lease = lease
                    info["lease_seconds"] = 3600
                return info
            except UpnpError as e:
                upnp_nat.set_enabled(False)
                return {"error": str(e)}
            except Exception as e:
                upnp_nat.set_enabled(False)
                return {"error": "未预期错误：%s" % e}

        def done(result):
            result = result or {}
            if result.get("error"):
                self.app.show_warning(
                    "自动映射失败",
                    "%s\n\n可以改用下面的方式：\n"
                    "① 手动在路由器里把 TCP %d 映射到本机\n"
                    "② 两端都有 IPv6 时用 IPv6 地址直连（「扫码连接」里会列出）\n"
                    "③ ZeroTier / Tailscale 组网后按局域网地址连接\n"
                    "④ 最省事：手机开热点，电脑连上热点后按热点网段地址扫码"
                    "（无需公网或路由器设置）"
                    % (result["error"], port))
                return
            public_ip = result.get("public_ip") or ""
            local_ip = result.get("local_ip") or ""
            if public_ip and not public_ip.startswith(("100.", "0.0.0.0")):
                try:
                    self.engine.add_wan_host(public_ip)
                except Exception:
                    pass
            lines = ["路由器已把外网 TCP %d 转发到本机 %s（租约 %d 秒，自动续期）。"
                     % (port, local_ip or "?", result.get("lease_seconds") or 3600), ""]
            if public_ip and not public_ip.startswith(("100.", "0.0.0.0")):
                lines += [
                    "外网访问地址：",
                    "  http://%s:%d" % (public_ip, port),
                    "",
                    "手机 App 里手动填这个地址即可；网页访问需输入访问码。",
                ]
            elif public_ip:
                lines += [
                    "网关报告的外网 IP 是 %s，这属于运营商大内网（CGNAT），" % public_ip,
                    "端口映射对它无效。建议改用 ZeroTier / Tailscale 组网，",
                    "或两端走 IPv6 直连（可点「公网地址」查看 IPv6）。",
                ]
            else:
                lines += [
                    "映射已建立，但读取不到外网 IP。",
                    "可点「公网地址」查看本机公网 IP；若它与路由器 WAN 口",
                    "地址不一致，说明是运营商大内网。",
                ]
            lines += [
                "",
                "当前「允许跨网络访问」：%s" % ("已开启" if self.engine.allow_wan else "未开启"),
                "关闭跨网络访问时会自动撤销这条映射。",
            ]
            self.app.show_info("自动映射结果", "\n".join(lines))

        self.app.set_status("正在向路由器申请端口映射…")
        self.app.run_async(work, on_done=self.guard(done))

    def show_public_address(self):
        port = self._listen_port()
        locals_ = all_local_ipv4()
        v6 = local_ipv6_addresses()

        def done(ip):
            if ip:
                try:
                    self.engine.add_wan_host(ip)
                except Exception:
                    pass
            lines = ["本机监听端口：%d" % port, "", "局域网地址（同一 WiFi 可用）："]
            if locals_:
                for a in locals_:
                    lines.append("  http://%s:%d" % (a, port))
            else:
                lines.append("  未获取到局域网 IP")
            lines += ["", "公网地址（需要路由器端口映射）："]
            if ip:
                lines.append("  http://%s:%d" % (ip, port))
            else:
                lines.append("  获取失败（可能没有公网 IP，或被网络拦截）")
            if v6:
                lines += ["", "IPv6 地址（两端都有 IPv6 时可直连）："]
                for a in v6:
                    lines.append("  http://[%s]:%d" % (a, port))
            lines += [
                "",
                "使用前提：",
                "  1. 勾选「允许跨网络访问」并设置数字访问码",
                "  2. 点「🔌 自动映射」让路由器自动转发（或手动把 TCP %d 映射到本机）" % port,
                "  3. 打开「扫码连接」，在地址下拉框选择公网地址后扫码：",
                "     · 手机相机/浏览器扫码 → 网页自动填入访问码",
                "     · App 内扫码 → 直接跨网络配对连接",
                "",
                "没有公网 IP 时：可用 ZeroTier / Tailscale 等组网工具，",
                "把电脑和手机放进同一个虚拟局域网，再按局域网地址连接。",
            ]
            self.app.show_info("公网地址", "\n".join(lines))

        self.app.set_status("正在检测公网 IP…")
        self.app.run_async(fetch_public_ip, on_done=self.guard(done))

    # ==================== 记录刷新 ====================

    def _schedule_refresh(self):
        if not self.is_alive():
            return
        try:
            self._refresh_targets()
            self._refresh_records()
        except Exception:
            pass
        # 受管定时器：切页/销毁时由 PageBase.after_cancel_all 取消
        self._refresh_job = self.after(1500, self._schedule_refresh)

    def _refresh_targets(self):
        """刷新「发送给」下拉框；每台手机只看自己的会话，不再默认发公共频道。"""
        if not hasattr(self, "target_combo"):
            return
        link = self._try_link()
        devices = []
        if link is not None:
            try:
                for d in link.get_status().get("devices") or []:
                    name = d.get("device") or ""
                    if name and name not in devices:
                        devices.append(name)
            except Exception:
                devices = []
        sig = tuple(devices)
        if sig == self._target_sig:
            return
        self._target_sig = sig
        self._target_devices = devices
        try:
            self.target_combo.configure(
                values=devices or ["（无已连接设备）"])
            if devices:
                if self.target_var.get() not in devices:
                    self.target_var.set(devices[0])
            else:
                self.target_var.set("")
        except Exception:
            pass

    def _refresh_records(self):
        msgs = self.engine.get_messages(limit=300)
        if len(msgs) != self._last_msg_count:
            self._last_msg_count = len(msgs)
            self._render_chat(msgs)

    # ---------- 会话气泡 ----------

    def _init_chat_tags(self):
        self.chat.tag_configure("meta_l", justify=tk.LEFT, foreground="#8c8c8c",
                                font=("Microsoft YaHei", 8), spacing1=8)
        self.chat.tag_configure("meta_r", justify=tk.RIGHT, foreground="#8c8c8c",
                                font=("Microsoft YaHei", 8), spacing1=8)
        self.chat.tag_configure("copy", foreground="#1890ff", underline=True,
                                font=("Microsoft YaHei", 8))
        self.chat.tag_configure("bubble_l", justify=tk.LEFT, background="#ffffff",
                                lmargin1=6, lmargin2=6, rmargin=180,
                                spacing1=2, spacing3=6)
        self.chat.tag_configure("bubble_r", justify=tk.RIGHT, background="#d6e9ff",
                                lmargin1=180, lmargin2=180, rmargin=6,
                                spacing1=2, spacing3=6)
        self.chat.tag_configure("file_l", justify=tk.LEFT, background="#eef6ff",
                                lmargin1=6, lmargin2=6, rmargin=180,
                                spacing1=2, spacing3=6, foreground="#0958d9")
        self.chat.tag_configure("file_r", justify=tk.RIGHT, background="#c7e0ff",
                                lmargin1=180, lmargin2=180, rmargin=6,
                                spacing1=2, spacing3=6, foreground="#003a8c")

    def _display_messages(self, messages):
        """把同一 group 的文字和文件折叠成一条消息，避免文字、文件分两屏。"""
        groups = {}
        order = []
        for m in messages:
            group = m.get("group") or ""
            if group:
                if group not in groups:
                    groups[group] = []
                    order.append(("group", group))
                groups[group].append(m)
            else:
                order.append(("one", m))
        out = []
        for kind, obj in order:
            if kind == "one":
                out.append(obj)
                continue
            items = sorted(groups[obj], key=lambda x: x.get("ts") or 0)
            text_item = next((x for x in items if x.get("kind") == "text"), None)
            files = [x for x in items if x.get("kind") == "file"]
            base = text_item or (files[0] if files else {})
            out.append({
                "kind": "mixed",
                "dir": base.get("dir"),
                "device": base.get("device"),
                "text": (text_item or {}).get("text", ""),
                "files": files,
                "time": base.get("time", ""),
                "ts": min((x.get("ts") or 0) for x in items) if items else 0,
                "id": base.get("id", ""),
                "group": obj,
            })
        out.sort(key=lambda x: x.get("ts") or 0)
        return out

    def _render_chat(self, messages):
        if not hasattr(self, "chat"):
            return
        try:
            at_bottom = self.chat.yview()[1] >= 0.999
        except Exception:
            at_bottom = True
        display = self._display_messages(messages)
        self.chat.configure(state=tk.NORMAL)
        self.chat.delete("1.0", tk.END)
        self._chat_copy_map = {}
        if not display:
            self.chat.insert(
                tk.END,
                "还没有消息。\n在下面输入文字，或点「📎 添加文件」/ Ctrl+V 粘贴文件。",
                "meta_l")
        for idx, m in enumerate(display):
            mine = m.get("dir") == "pc->phone"
            who = "我 · " if mine else ("%s · " % (m.get("device") or "手机"))
            meta = who + m.get("time", "")
            align = "meta_r" if mine else "meta_l"
            files = m.get("files") if m.get("kind") == "mixed" else (
                [m] if m.get("kind") == "file" else [])
            self.chat.insert(tk.END, meta, align)

            if m.get("text"):
                ctag = "cp%d" % idx
                self._chat_copy_map[ctag] = m.get("text", "")
                self._bind_click(ctag, lambda c=ctag: self._copy_message(c))
                self.chat.insert(tk.END, "   [复制]", (align, "copy", ctag))
            dtag = "dl%d" % idx
            self.chat.insert(tk.END, "  [删除]", (align, "copy", dtag))
            self._bind_click(dtag, lambda mm=m: self.delete_message(mm))
            self.chat.insert(tk.END, "\n", align)

            bubble_tag = "bubble_r" if mine else "bubble_l"
            file_tag = "file_r" if mine else "file_l"
            if m.get("text"):
                self.chat.insert(tk.END, (m.get("text") or "") + "\n", bubble_tag)
            for fidx, f in enumerate(files):
                label_text = "📎 %s · %s" % (f.get("name", ""), f.get("size_text", ""))
                start = self.chat.index(tk.INSERT)
                self.chat.insert(tk.END, label_text, file_tag)
                end = self.chat.index(tk.INSERT)
                path = f.get("path", "")
                if path:
                    tag = "f%d_%d" % (self._chat_file_seq, fidx)
                    self._chat_file_seq += 1
                    self.chat.tag_add(tag, start, end)
                    self.chat.tag_bind(
                        tag, "<Double-1>",
                        lambda _e, p=path: self._open_chat_file(p))
                ctag = "ff%d_%d" % (idx, fidx)
                self.chat.insert(tk.END, "   [复制文件]", (file_tag, "copy", ctag))
                self._bind_click(ctag, lambda ff=f: self._copy_file_message(ff))
                stag = "fs%d_%d" % (idx, fidx)
                self.chat.insert(tk.END, "  [另存为]", (file_tag, "copy", stag))
                self._bind_click(stag, lambda ff=f: self.save_message_file(ff))
                self.chat.insert(tk.END, "\n", file_tag)
        self.chat.configure(state=tk.DISABLED)
        if at_bottom:
            try:
                self.chat.see(tk.END)
            except Exception:
                pass

    def delete_message(self, m):
        """删除一条消息（组合消息连同附件一起删）。"""
        try:
            ok = self.engine.delete_message(m)
        except Exception as exc:
            self.app.show_error("删除失败", str(exc))
            return
        if ok:
            self._last_msg_count = -1
            self._refresh_records()
            self.app.set_status("已删除该消息")
        else:
            self.app.set_status("该消息已不存在")

    def toggle_chat_expand(self):
        """会话卡片在页面内展开/还原，方便全屏查看长对话。"""
        if not hasattr(self, "chat_card"):
            return
        if not getattr(self, "_chat_expanded", False):
            self._chat_page_children = [
                (w, w.pack_info()) for w in self.parent.pack_slaves()]
            for widget, _info in self._chat_page_children:
                if widget is not self.chat_card:
                    widget.pack_forget()
            self.chat_card.pack_configure(fill=tk.BOTH, expand=True,
                                          padx=20, pady=(0, 4))
            self._chat_expanded = True
            if hasattr(self, "chat_expand_btn"):
                self.chat_expand_btn.config(text="⛶ 还原")
        else:
            for widget, info in getattr(self, "_chat_page_children", []):
                info = dict(info)
                info.pop("in", None)
                try:
                    widget.pack(**info)
                except Exception:
                    pass
            self._chat_expanded = False
            if hasattr(self, "chat_expand_btn"):
                self.chat_expand_btn.config(text="⛶ 展开")

    def clear_chat(self):
        if not self._confirm(
                "清空会话",
                "确定清空当前会话记录吗？\n\n只删除聊天记录，不会删除共享目录里的文件。"):
            return
        self.engine.clear_messages()
        self._last_msg_count = -1
        self._refresh_records()
        self.app.set_status("会话已清空")

    def _bind_click(self, tag, handler):
        """给会话里的文字链接触发点击事件，并处理手型光标"""
        self.chat.tag_bind(tag, "<Button-1>", lambda _e: handler())
        self.chat.tag_bind(tag, "<Enter>",
                           lambda _e: self.chat.config(cursor="hand2"))
        self.chat.tag_bind(tag, "<Leave>",
                           lambda _e: self.chat.config(cursor="arrow"))

    def _copy_message(self, tag):
        """点击文字消息旁的「复制」：复制正文"""
        payload = (getattr(self, "_chat_copy_map", {}) or {}).get(tag, "")
        if not payload:
            return
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(payload)
            self.app.set_status("已复制文字到剪贴板")
        except Exception:
            pass

    def _copy_file_message(self, m):
        """点击文件消息旁的「复制文件」：复制文件本体（可到其它地方 Ctrl+V）"""
        path = m.get("path", "")
        if not path or not os.path.exists(path):
            self.app.show_warning("提示", "文件不存在，无法复制（可能已被移动或删除）")
            return
        if copy_files_to_clipboard([path]):
            self.app.set_status("已复制文件，可直接在文件夹/聊天窗口里粘贴")
        else:
            self.app.show_error("复制失败", "无法写入剪贴板，可能被其它程序占用，请重试")

    def save_message_file(self, m):
        """点击「另存为」：把文件另存到用户选择的位置"""
        src = m.get("path", "")
        if not src or not os.path.exists(src):
            self.app.show_warning("提示", "文件不存在，无法另存为")
            return
        name = os.path.basename(src)
        dst = filedialog.asksaveasfilename(
            title="另存为", initialfile=name,
            defaultextension=os.path.splitext(name)[1])
        if not dst:
            return

        def worker():
            try:
                shutil.copy2(src, dst)
            except Exception as e:
                err = str(e)
                self.app.root.after(0, self.guard(
                    lambda: self.app.show_error("另存为失败", err)))
                return
            self.app.root.after(0, self.guard(
                lambda: self.app.set_status("已另存为：" + dst)))

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        self.thread_register(t)

    def _open_chat_file(self, path):
        if not path or not os.path.exists(path):
            self.app.show_warning("提示", "文件不存在（可能已被移动或删除）")
            return
        try:
            os.startfile(path)
        except Exception as e:
            self.app.show_error("打开失败", str(e))

    def _on_ctrl_enter(self, _event=None):
        self.do_send_text()
        return "break"

    # ---------- 消息附件（Ctrl+V 粘贴文件） ----------

    def _on_input_paste(self, _event=None):
        """Ctrl+V / Shift+Insert：剪贴板里是文件就附加，是文字就正常粘贴。"""
        try:
            files = get_clipboard_files()
        except Exception:
            files = []
        if files:
            self._add_attachments(files)
            return "break"
        return None

    def pick_attachments(self):
        paths = filedialog.askopenfilenames(title="添加附件（可多选）")
        if paths:
            self._add_attachments(paths)
            try:
                self.send_text.focus_set()
            except Exception:
                pass

    def _add_attachments(self, paths):
        limit = 20
        added = 0
        skipped_dir = 0
        for path in paths or []:
            try:
                full = os.path.abspath(path)
            except Exception:
                continue
            if not os.path.isfile(full):
                skipped_dir += 1
                continue
            if any(os.path.normcase(full) == os.path.normcase(p)
                   for p in self._pending_files):
                continue
            if len(self._pending_files) >= limit:
                break
            self._pending_files.append(full)
            added += 1
        self._render_attachments()
        if added:
            self.app.set_status("已添加 %d 个附件，可输入文字后一起发送" % added)
        if skipped_dir:
            self.app.show_warning("只支持文件", "文件夹暂不支持作为附件，请逐个选择文件。")
        elif len(self._pending_files) >= limit and added:
            self.app.show_warning("附件较多", "一次最多附带 %d 个文件。" % limit)

    def _remove_attachment(self, index):
        try:
            self._pending_files.pop(index)
        except (IndexError, TypeError):
            pass
        self._render_attachments()

    def _clear_attachments(self):
        self._pending_files.clear()
        self._render_attachments()

    def _render_attachments(self):
        if not hasattr(self, "attach_bar"):
            return
        T = self.app.THEME
        for child in self.attach_bar.winfo_children():
            child.destroy()
        if not self._pending_files:
            tk.Label(self.attach_bar,
                     text="📎 可直接 Ctrl+V 粘贴文件，和文字一起发送",
                     bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                     font=("Microsoft YaHei", 8)).pack(side=tk.LEFT, pady=2)
            return
        tk.Label(self.attach_bar, text="附件（%d）：" % len(self._pending_files),
                 bg=T.CARD_BG, fg=T.TEXT,
                 font=("Microsoft YaHei", 8, "bold")).pack(side=tk.LEFT)
        for index, path in enumerate(self._pending_files[:4]):
            name = os.path.basename(path)
            if len(name) > 18:
                name = name[:15] + "…"
            chip = tk.Frame(self.attach_bar, bg=T.GHOST_BG)
            chip.pack(side=tk.LEFT, padx=(0, 6), pady=1)
            tk.Label(chip, text=name, bg=T.GHOST_BG, fg=T.PRIMARY,
                     font=("Microsoft YaHei", 8)).pack(side=tk.LEFT,
                                                      padx=(6, 2), pady=2)
            close = tk.Label(chip, text="✕", bg=T.GHOST_BG, fg=T.DANGER,
                             cursor="hand2", font=("Microsoft YaHei", 8))
            close.pack(side=tk.LEFT, padx=(0, 6))
            close.bind("<Button-1>", lambda _e, i=index: self._remove_attachment(i))
        if len(self._pending_files) > 4:
            tk.Label(self.attach_bar,
                     text="等 %d 个" % len(self._pending_files),
                     bg=T.CARD_BG, fg=T.TEXT_LIGHT,
                     font=("Microsoft YaHei", 8)).pack(side=tk.LEFT, padx=(0, 6))
        clear = tk.Label(self.attach_bar, text="清空", bg=T.CARD_BG,
                         fg=T.DANGER, cursor="hand2",
                         font=("Microsoft YaHei", 8))
        clear.pack(side=tk.LEFT)
        clear.bind("<Button-1>", lambda _e: self._clear_attachments())

    # ---------- 电脑发文件给手机 ----------

    def send_files_to_phone(self):
        """
        选文件 → 复制进共享目录 → 通过 WebSocket 通知手机。
        手机端收到 {"type":"file"} 会立刻提示，并在「电脑文件」列表里出现。
        """
        paths = filedialog.askopenfilenames(title="选择要发送到手机的文件")
        if not paths:
            return
        return self.send_paths(paths)

    def send_paths(self, paths, group="", to_device="", to_token=None):
        """把指定路径发送到手机共享目录；供消息框与右键菜单 --send-to-phone 复用。"""
        paths = [p for p in (paths or []) if p]
        if not paths:
            return False
        if not self.engine.is_running():
            ok, _msg = self.engine.start()
            if not ok:
                self.app.show_warning("提示", "请先开启手机互传服务")
                return False

        def worker():
            sent = []
            failed = []
            for src in paths:
                try:
                    name = safe_filename(os.path.basename(src))
                    dst = self._unique_target(name)
                    shutil.copy2(src, dst)
                    size = os.path.getsize(dst)
                    sent.append((os.path.basename(dst), size, dst))
                    self.engine.record_sent_file(
                        os.path.basename(dst), size, dst,
                        group=group, to_device=to_device)
                except Exception as e:
                    failed.append("%s（%s）" % (os.path.basename(src), e))
            link = self._try_link()
            for name, size, _path in sent:
                if link is not None:
                    try:
                        link.push_file(name, size, group=group,
                                       to_device=to_device,
                                       to_token=to_token)
                    except Exception:
                        pass

            def report():
                if sent:
                    self._last_msg_count = -1      # 立刻重绘会话
                    self._refresh_records()
                    self.app.set_status(
                        "已发送 %d 个文件到共享目录，手机端会收到提示" % len(sent))
                if failed:
                    self.app.show_error("部分文件发送失败", "\n".join(failed))
            try:
                self.app.root.after(0, self.guard(report))
            except Exception:
                pass

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        self.thread_register(t)
        return True

    def _unique_target(self, name):
        """同名文件自动加序号，避免覆盖之前发给手机的文件"""
        save_dir = self.engine.save_dir
        base, ext = os.path.splitext(name)
        target = os.path.join(save_dir, name)
        i = 1
        while os.path.exists(target):
            target = os.path.join(save_dir, "%s (%d)%s" % (base, i, ext))
            i += 1
        return target

    def do_send_text(self):
        text = self.send_text.get("1.0", tk.END).strip()
        files = [p for p in self._pending_files if os.path.isfile(p)]
        missing = [p for p in self._pending_files if not os.path.isfile(p)]
        if missing:
            self._pending_files = files
            self._render_attachments()
            self.app.show_warning(
                "附件不可用",
                "以下文件已被移动或删除，已从附件中移除：\n"
                + "\n".join(os.path.basename(p) for p in missing[:6]))
        if not text and not files:
            self.app.show_warning("提示", "请输入文字，或先粘贴/添加文件附件")
            return

        target = self.target_var.get().strip()
        if target not in getattr(self, "_target_devices", []):
            target = ""
        group = ""
        if text and files:
            group = "g-%d" % int(time.time() * 1000)

        # 文字先入会话；附件随后异步复制到共享目录并通知手机
        if text:
            ok, msg = self.engine.add_outgoing_text(
                text, group=group, to_device=target)
            if not ok:
                self.app.show_warning("提示", msg)
                return

        started = True
        if files:
            started = self.send_paths(files, group=group, to_device=target)

        if not started:
            return

        self.send_text.delete("1.0", tk.END)
        self._pending_files = []
        self._render_attachments()
        self.app.set_status(
            "已发送" + ("（文字 + %d 个文件）" % len(files) if files and text
                        else "（%d 个文件）" % len(files) if files else ""))
        self._last_msg_count = -1  # 立刻重绘会话
        self._refresh_records()

    # ---------- 电脑发文件给手机 ----------
