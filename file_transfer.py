# -*- coding: utf-8 -*-
r"""
PC ↔ 手机 文件与文字传输引擎

实现方式
--------
在 PC 上启动一个局域网 HTTP 服务，手机用浏览器访问即可，**手机端不需要装任何 App**。
界面上显示地址（附带二维码），手机扫码直达。

支持的能力：
  · 手机 → PC：上传文件（支持多选、大文件流式落盘）
  · PC → 手机：把共享目录里的文件列出来供下载
  · 手机 → PC：发送文字（自动进入接收列表，可一键复制）
  · PC → 手机：桌面端发文字，手机端在网页上读取

安全设计
--------
  1. 只允许**局域网私有地址**访问（10./172.16-31./192.168./127./fe80::），
     外网来源一律拒绝
  2. 可选 PIN 码保护：设置后必须在网页输入正确 PIN 才能操作
  3. 上传大小上限可配置，防止塞满磁盘
  4. 文件名做安全清洗，杜绝 ../ 之类的路径穿越
  5. 服务默认只监听局域网，停止时立即关闭 socket

技术说明
--------
仅用标准库（http.server / socketserver / json / mimetypes 等）。
上传采用**流式 multipart 解析**，边收边写磁盘，不会把整个文件读进内存。
"""

import os
import io
import re
import json
import time
import socket
import hashlib
import tempfile
import threading
import mimetypes
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ws_server import is_websocket_request, perform_handshake
import hs_crypto
import hs_netguard
from hs_history import HistoryStore


# ==================== 配置常量 ====================

DEFAULT_PORT = 8080
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024      # 单次上传上限 4GB
CHUNK = 64 * 1024
MAX_TEXT_LEN = 200 * 1024                      # 单条文字上限 200KB
MAX_CONNECTIONS = 64                           # 全局连接上限
GC_INTERVAL = 3600                             # .hs-partial GC 周期（秒）

# 必须 HTTP 签名（且失败时不执行业务逻辑）的路径
SIGNED_GET_PREFIXES = ("/download/", "/api/preview/")
SIGNED_GET_PATHS = ("/api/files", "/api/messages", "/api/texts")
SIGNED_POST_PATHS = ("/api/text", "/api/upload", "/api/upload_begin",
                     "/api/upload_chunk", "/api/upload_finish", "/api/revoke",
                     "/api/message_delete", "/api/messages_clear")


def is_private_ip(ip):
    """
    判断是否为局域网/本机地址。只允许这些来源访问传输服务。
    委托 hs_netguard：覆盖 Tailscale/CGNAT 100.64/10、IPv6 ULA 与 IPv4-mapped。
    """
    return hs_netguard.is_lan_ip(ip)


def port_in_use(port):
    """
    探测端口是否已有服务在监听。

    Windows 上 SO_REUSEADDR 允许两个进程同时绑定同一端口（静默"抢占"），
    仅靠 bind 失败无法发现冲突：先 bind 成功、请求却可能被旧进程接走。
    因此这里改用"能否连通"来判断，可靠区分"有人在听"和"残留 TIME_WAIT"。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.25)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def safe_filename(name):
    """
    清洗文件名，防止路径穿越、Windows 保留设备名与双向控制符伪装。
    """
    return hs_netguard.safe_filename_v2(name)


def get_local_ips():
    """
    获取本机的局域网 IPv4 地址列表（优先返回看起来"最像主网卡"的那个）。
    做法：向一个外部地址做 UDP connect（不会真的发包），从而拿到默认出口网卡 IP。
    """
    ips = []
    # 主出口 IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and primary != "0.0.0.0":
                ips.append(primary)
        finally:
            s.close()
    except Exception:
        pass
    # 补充：解析主机名
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and is_private_ip(ip) and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def local_host_aliases():
    """Host 校验允许的本机名/地址集合（含多网卡、USB 共享、热点、Tailscale）"""
    try:
        return hs_netguard.local_aliases(get_local_ips())
    except Exception:
        return hs_netguard.local_aliases()


class DualStackHTTPServer(ThreadingHTTPServer):
    """优先 IPv6 双栈监听；不支持时由调用方回退 IPv4"""

    address_family = socket.AF_INET6

    def server_bind(self):
        if hasattr(socket, "IPV6_V6ONLY"):
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except Exception:
                pass
        return ThreadingHTTPServer.server_bind(self)


# ==================== 流式 multipart 解析 ====================

class _MultipartStream:
    """
    流式 multipart/form-data 解析器。

    只负责"边读边写"，绝不把整个请求体读进内存，因此能处理大文件。
    使用方式：
        mp = _MultipartStream(rfile, boundary, content_length)
        while True:
            headers = mp.next_part()
            if headers is None:
                break
            filename = ...
            mp.stream_to(fileobj)   # 把当前 part 的内容写入文件
    """

    def __init__(self, rfile, boundary, content_length):
        self.rfile = rfile
        self.delim = b"\r\n--" + boundary.encode("latin-1")
        self.remaining = int(content_length)
        self.buf = b""
        self._started = False

    def _fill(self, at_least=1):
        """从底层读一些数据到缓冲区"""
        if self.remaining <= 0:
            return False
        want = min(CHUNK, self.remaining)
        try:
            chunk = self.rfile.read(want)
        except Exception:
            return False
        if not chunk:
            self.remaining = 0
            return False
        self.remaining -= len(chunk)
        self.buf += chunk
        return True

    def _read_headers(self):
        """
        读取一个 part 的头部（到空行为止），返回解析后的 dict。
        返回 None 表示流结束。
        """
        # 确保缓冲区里有 \r\n\r\n，或者流已耗尽
        while b"\r\n\r\n" not in self.buf:
            if not self._fill():
                break
        idx = self.buf.find(b"\r\n\r\n")
        if idx < 0:
            return None
        raw = self.buf[:idx]
        self.buf = self.buf[idx + 4:]
        headers = {}
        try:
            text = raw.decode("utf-8", errors="ignore")
        except Exception:
            text = ""
        for line in text.split("\r\n"):
            if ":" in line:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
        return headers

    def next_part(self):
        """
        前进到下一个 part，返回其头部 dict；没有更多 part 时返回 None。
        """
        if not self._started:
            # 第一段以 "--boundary" 开头（没有前置 CRLF）。
            # 注意：self.delim = b"\r\n--" + boundary，
            # 所以 delim[2:] 正好就是 b"--" + boundary，不能再补一根 "--"。
            head_delim = self.delim[2:]
            while len(self.buf) < len(head_delim):
                if not self._fill():
                    return None
            if self.buf.startswith(head_delim):
                self.buf = self.buf[len(head_delim):]
            self._started = True
            # 结束后可能是 \r\n（还有 part）或 --（结束）
            while len(self.buf) < 2:
                if not self._fill():
                    return None
            if self.buf.startswith(b"--"):
                return None
            if self.buf.startswith(b"\r\n"):
                self.buf = self.buf[2:]
            return self._read_headers()

        # 后续 part：此时 buf 应该以 "--" 或 "\r\n" 开头（已在上次 stream 后定位）
        while len(self.buf) < 2:
            if not self._fill():
                return None
        if self.buf.startswith(b"--"):
            return None
        if self.buf.startswith(b"\r\n"):
            self.buf = self.buf[2:]
        return self._read_headers()

    def stream_to(self, out_file, progress_cb=None):
        """
        把当前 part 的内容写入 out_file，直到遇到下一个 boundary。
        返回写入的字节数。
        """
        written = 0
        tail_len = len(self.delim)
        while True:
            idx = self.buf.find(self.delim)
            if idx >= 0:
                # boundary 之前的内容就是本 part 的数据
                data = self.buf[:idx]
                if data:
                    out_file.write(data)
                    written += len(data)
                # 定位到 boundary 之后，交给 next_part 处理
                self.buf = self.buf[idx + tail_len:]
                return written
            # 没找到 boundary：把安全的部分写出去，保留可能跨块的尾部
            if len(self.buf) > tail_len:
                data = self.buf[:-tail_len]
                out_file.write(data)
                written += len(data)
                self.buf = self.buf[-tail_len:]
            if not self._fill():
                # 流结束仍未遇到 boundary，把剩余全写出
                if self.buf:
                    out_file.write(self.buf)
                    written += len(self.buf)
                    self.buf = b""
                return written
            if progress_cb:
                progress_cb(written)


class _FieldBuffer(io.BytesIO):
    """普通表单字段的缓冲区：只保留前 64 KiB，防止超大字段占满内存。"""

    MAX_FIELD = 64 * 1024

    def write(self, b):
        room = self.MAX_FIELD - self.tell()
        if room <= 0:
            return len(b)
        if len(b) > room:
            super().write(b[:room])
            return len(b)
        return super().write(b)


def parse_content_disposition(value):
    """
    从 Content-Disposition 里解析 filename 和 name。
    兼容 filename*=UTF-8''xxx 的写法。
    """
    filename = ""
    field = ""
    if not value:
        return field, filename
    m = re.search(r'name="([^"]*)"', value)
    if m:
        field = m.group(1)
    m = re.search(r"filename\*=(?:UTF-8|utf-8)''([^;]+)", value)
    if m:
        try:
            filename = urllib.parse.unquote(m.group(1))
        except Exception:
            filename = m.group(1)
    if not filename:
        m = re.search(r'filename="([^"]*)"', value)
        if m:
            filename = m.group(1)
    return field, filename


# ==================== 手机端网页 ====================

MOBILE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>合枢 HS · 手机互传</title>
<style>
:root{
  --brand:#2563eb;--brand2:#06b6d4;--bg:#f4f7fb;--card:#ffffff;
  --text:#0f172a;--sub:#64748b;--line:#e2e8f0;--soft:#f8fafc;
  --ok:#10b981;--warn:#f59e0b;--danger:#ef4444;--radius:18px;
  --shadow:0 10px 30px rgba(15,23,42,.07);
}
@media (prefers-color-scheme:dark){
  :root{--bg:#0b1220;--card:#121a2b;--text:#e8eefc;--sub:#93a4c1;
        --line:#22304a;--soft:#0f1828;--shadow:0 10px 30px rgba(0,0,0,.35)}
}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;padding:0}
body{
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
  background:
    radial-gradient(1100px 500px at 8% -8%,rgba(37,99,235,.16),transparent 60%),
    radial-gradient(900px 500px at 100% 0%,rgba(6,182,212,.14),transparent 55%),
    var(--bg);
  color:var(--text);min-height:100vh;
  padding:calc(16px + env(safe-area-inset-top)) 14px calc(28px + env(safe-area-inset-bottom));
}
.app{max-width:760px;margin:0 auto}
.topbar{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:2px 4px 18px}
.brand{display:flex;align-items:center;gap:12px;min-width:0}
.logo{width:46px;height:46px;border-radius:15px;flex:0 0 auto;
  background:linear-gradient(135deg,var(--brand),var(--brand2));color:#fff;
  display:flex;align-items:center;justify-content:center;font-size:22px;font-weight:800;
  box-shadow:0 8px 20px rgba(37,99,235,.28)}
.brand h1{font-size:18px;margin:0;letter-spacing:.2px}
.brand p{margin:3px 0 0;font-size:11px;color:var(--sub)}
.status{display:inline-flex;align-items:center;gap:6px;font-size:11px;color:var(--ok);
  background:rgba(16,185,129,.1);border:1px solid rgba(16,185,129,.25);
  padding:6px 10px;border-radius:999px;white-space:nowrap}
.status i{width:7px;height:7px;border-radius:50%;background:var(--ok);display:block}
.tabs{display:grid;grid-template-columns:repeat(2,1fr);gap:4px;background:var(--card);
  border:1px solid var(--line);border-radius:16px;padding:5px;margin-bottom:14px;
  box-shadow:var(--shadow);position:sticky;top:8px;z-index:20}
.tab{text-align:center;padding:11px 2px;font-size:13px;color:var(--sub);cursor:pointer;
  border-radius:12px;transition:.18s;user-select:none;white-space:nowrap}
.tab.on{color:#fff;font-weight:700;
  background:linear-gradient(135deg,var(--brand),var(--brand2));
  box-shadow:0 6px 16px rgba(37,99,235,.25)}
.panel{display:none;animation:fade .18s ease-out}
.panel.on{display:block}
@keyframes fade{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
  padding:16px;margin-bottom:12px;box-shadow:var(--shadow)}
.hero{padding:18px 16px 14px}
.hero-title{font-size:17px;font-weight:750;letter-spacing:.2px}
.hero-sub{font-size:12px;color:var(--sub);margin:4px 0 12px}
textarea{width:100%;height:138px;border:1px solid var(--line);border-radius:14px;
  padding:12px;font-size:15px;font-family:inherit;resize:vertical;outline:none;
  background:var(--soft);color:var(--text)}
textarea:focus,.search:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(37,99,235,.12)}
button{width:100%;min-height:46px;padding:12px;border:0;border-radius:14px;
  background:linear-gradient(135deg,var(--brand),var(--brand2));color:#fff;
  font-size:15px;font-weight:700;margin-top:10px;cursor:pointer;
  box-shadow:0 8px 18px rgba(37,99,235,.22);transition:.15s}
button:active{transform:scale(.985);box-shadow:0 4px 10px rgba(37,99,235,.18)}
button.gray{background:var(--soft);color:var(--text);border:1px solid var(--line);box-shadow:none}
button:disabled{opacity:.55;box-shadow:none}
.filebox{border:1.5px dashed rgba(37,99,235,.45);border-radius:16px;padding:28px 16px;
  text-align:center;color:var(--sub);font-size:13px;position:relative;
  background:linear-gradient(180deg,rgba(37,99,235,.05),transparent)}
.filebox .big{font-size:34px;margin-bottom:8px}
.filebox input{position:absolute;inset:0;opacity:0;width:100%;height:100%;cursor:pointer}
.item{display:flex;align-items:center;justify-content:space-between;padding:11px 0;
  border-bottom:1px solid var(--line);font-size:14px}
.item:last-child{border-bottom:0}
.item .nm{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-right:10px}
.item .sz{color:var(--sub);font-size:12px;margin-right:10px;flex-shrink:0}
.item a{color:var(--brand);text-decoration:none;font-size:13px;flex-shrink:0}
.txtitem{background:var(--soft);border:1px solid var(--line);border-radius:12px;
  padding:11px 12px;margin-bottom:8px;font-size:14px;word-break:break-all;white-space:pre-wrap}
.txtitem .t{color:var(--sub);font-size:11px;margin-bottom:5px}
.empty{text-align:center;color:var(--sub);font-size:13px;padding:24px 0}
.bar{height:8px;background:var(--soft);border-radius:999px;overflow:hidden;margin-top:12px;display:none}
.bar .in{height:100%;width:0;border-radius:999px;
  background:linear-gradient(90deg,var(--brand),var(--brand2));transition:width .2s}
.toast{position:fixed;left:50%;bottom:34px;transform:translateX(-50%) translateY(8px);
  background:rgba(15,23,42,.92);color:#fff;padding:11px 18px;border-radius:999px;
  font-size:13px;opacity:0;transition:.25s;pointer-events:none;z-index:99;
  max-width:86vw;text-align:center;backdrop-filter:blur(8px)}
.toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
.pin{margin-bottom:12px;display:none}
.pin-show{display:block}
.pin .tip{font-size:12px;color:var(--sub);margin-bottom:8px;text-align:center}
.pin input{width:100%;padding:13px;border:1px solid var(--line);border-radius:14px;
  font-size:16px;text-align:center;letter-spacing:1px;outline:none;
  background:var(--soft);color:var(--text)}
.search{width:100%;padding:12px 14px;border:1px solid var(--line);border-radius:14px;
  font-size:14px;outline:none;margin-bottom:10px;background:var(--soft);color:var(--text)}
.chips{display:flex;gap:8px;overflow-x:auto;padding:2px 2px 10px;margin-bottom:2px;
  scrollbar-width:none}
.chips::-webkit-scrollbar{display:none}
.chip{flex:0 0 auto;padding:8px 15px;border-radius:999px;background:var(--card);
  border:1px solid var(--line);color:var(--sub);font-size:13px;cursor:pointer;
  white-space:nowrap;transition:.15s}
.chip.on{background:linear-gradient(135deg,var(--brand),var(--brand2));color:#fff;
  border-color:transparent;box-shadow:0 6px 14px rgba(37,99,235,.2)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.timeline{display:flex;flex-direction:column;gap:8px}
.fcard{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:13px;
  box-shadow:var(--shadow);cursor:pointer;transition:.15s}
.fcard:active{transform:scale(.985)}
.fcard .ic{width:42px;height:42px;border-radius:12px;background:rgba(37,99,235,.09);
  display:flex;align-items:center;justify-content:center;font-size:22px;margin-bottom:10px}
.fcard .fn{font-size:13px;line-height:1.4;word-break:break-all;display:-webkit-box;
  -webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:36px;font-weight:600}
.fcard .meta{display:flex;justify-content:space-between;align-items:center;margin-top:9px;
  font-size:11px;color:var(--sub)}
.fcard .dl{background:rgba(37,99,235,.1);color:var(--brand);border-radius:999px;
  padding:5px 10px;font-size:12px;text-decoration:none;flex-shrink:0;font-weight:600}
.ov{position:fixed;inset:0;background:rgba(3,7,18,.96);z-index:200;display:none;
  flex-direction:column}
.ov.on{display:flex}
.ov .hd{display:flex;align-items:center;justify-content:space-between;padding:
  calc(14px + env(safe-area-inset-top)) 16px 14px;color:#fff;font-size:14px;gap:10px}
.ov .hd .nm{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ov .hd .x{font-size:26px;line-height:1;padding:0 8px;cursor:pointer;opacity:.9}
.ov .bd{flex:1;overflow:auto;display:flex;align-items:center;justify-content:center;padding:8px}
.ov .bd img,.ov .bd video{max-width:100%;max-height:100%;object-fit:contain;border-radius:8px}
.ov .bd audio{width:92%}
.ov .bd pre{color:#dbe6ff;font-size:12px;line-height:1.65;white-space:pre-wrap;
  word-break:break-all;margin:0;padding:12px;align-self:flex-start;width:100%}
.ov .bd iframe{width:100%;height:100%;border:0;background:#fff;border-radius:8px}
.ov .ft{padding:12px 16px calc(20px + env(safe-area-inset-bottom));display:flex;gap:10px;
  align-items:center}
.ov .ft a{flex:1;text-align:center;padding:13px;border-radius:14px;
  background:linear-gradient(135deg,var(--brand),var(--brand2));color:#fff;
  text-decoration:none;font-size:15px;font-weight:700}
.ov .ft .info{flex:0 0 auto;color:#93a4c1;font-size:12px}
.hint{text-align:center;color:var(--sub);font-size:12px;padding:10px 0}
.foot{text-align:center;color:var(--sub);font-size:11px;padding:18px 0 4px;opacity:.8}
@media (max-width:380px){
  .tabs{grid-template-columns:repeat(2,1fr)}
  .tab{font-size:12px}
  .brand p{display:none}
}
</style>
</head>
<body>
<div class="app">
<header class="topbar">
  <div class="brand">
    <div class="logo">合</div>
    <div><h1>合枢 HS</h1><p>局域网直连 · 免登录 · 文件即传</p></div>
  </div>
  <span class="status" id="connStatus"><i></i><b id="connText">连接中…</b></span>
</header>

<div class="tabs">
  <div class="tab on" data-t="down">💻 电脑发来</div>
  <div class="tab" data-t="up">📤 手机上传</div>
</div>

<div class="panel on" id="p-down">
  <div class="card hero">
    <div class="hero-title">电脑发来的内容</div>
    <div class="hero-sub">文字与文件按时间合并显示，只包含电脑主动发给你的内容</div>
    <input class="search" id="q" placeholder="搜索文字或文件名…" oninput="renderItems()">
  </div>
  <div class="chips" id="chips">
    <div class="chip on" data-k="all">全部</div>
    <div class="chip" data-k="image">图片</div>
    <div class="chip" data-k="video">视频</div>
    <div class="chip" data-k="doc">文档</div>
    <div class="chip" data-k="audio">音频</div>
    <div class="chip" data-k="other">其他</div>
  </div>
  <div class="timeline" id="timeline"></div>
  <div id="downmsg" class="hint">加载中...</div>
  <button class="gray" onclick="loadItems()">刷新</button>
</div>

<div class="panel" id="p-up">
  <div class="card">
    <div class="hero-title">把文件发到电脑</div>
    <div class="hero-sub">支持多选；上传进度会实时显示</div>
    <div class="filebox">
      <div class="big">📄</div>
      <div>点击选择文件（可多选）</div>
      <input type="file" id="file" multiple onchange="doUpload()">
    </div>
    <div class="bar" id="upbar"><div class="in" id="upin"></div></div>
    <div id="upmsg" class="hint"></div>
  </div>
  <div class="card hero">
    <div class="hero-title">发送文字到电脑</div>
    <div class="hero-sub">粘贴一段文字，电脑端会立即收到</div>
    <textarea id="txt" placeholder="在这里输入或粘贴文字…"></textarea>
    <button onclick="sendText()">发送到电脑</button>
    <div class="hint" style="padding:6px 0 0">
      电脑发来的文字与文件会合并显示在「💻 电脑发来」页。
    </div>
  </div>
</div>

<div class="panel" id="p-mic">
  <div class="card" id="micpair">
    <div class="hero-title" style="font-size:14px">连接手机麦克风</div>
    <div class="hero-sub">输入电脑「设备协同」页显示的固定配对码</div>
    <input class="search" id="linkcode" type="tel" inputmode="numeric" maxlength="6"
           placeholder="6 位配对码" style="text-align:center;letter-spacing:4px">
    <button onclick="pairLink()">配对</button>
  </div>
  <div class="card" id="micpanel" style="display:none">
    <div style="text-align:center;padding:8px 0 2px">
      <div style="font-size:40px">🎤</div>
      <div id="mictime" style="font-size:32px;font-weight:750;margin:8px 0">00:00</div>
      <div id="micst" style="font-size:13px;color:var(--sub)">未开始</div>
      <div class="bar" id="micbar" style="display:block;margin-top:12px">
        <div class="in" id="micin" style="width:0%"></div>
      </div>
    </div>
    <button id="micbtn" onclick="toggleMic()">开始录音</button>
    <div id="michint" style="font-size:12px;color:var(--sub);margin-top:10px;line-height:1.7;
         text-align:left">
      声音只做实时传输，不会保存成文件。<br>
      若在电脑端选择了输出设备（如 VB-Cable 虚拟声卡），其它软件就能把手机当麦克风。
    </div>
  </div>
</div>

<footer class="foot">合枢 HS · 局域网直连 · 数据不经过云端</footer>
</div>

<div class="ov" id="ov">
  <div class="hd"><span class="nm" id="ovname"></span>
    <span class="x" onclick="closeOv()">×</span></div>
  <div class="bd" id="ovbody"></div>
  <div class="ft" id="ovfoot"></div>
</div>

<div class="toast" id="toast"></div>

<script>
var PIN = localStorage.getItem('cm_pin') || '';

function toast(m){
  var t=document.getElementById('toast'); t.textContent=m; t.classList.add('on');
  clearTimeout(window._tt); window._tt=setTimeout(function(){t.classList.remove('on')},1900);
}
function setConn(ok, text){
  var s=document.getElementById('connStatus'), t=document.getElementById('connText');
  if(!s || !t) return;
  t.textContent=text || (ok?'已连接电脑':'未连接');
  s.style.color=ok?'var(--ok)':'var(--warn)';
  s.style.background=ok?'rgba(16,185,129,.1)':'rgba(245,158,11,.12)';
  s.style.borderColor=ok?'rgba(16,185,129,.25)':'rgba(245,158,11,.3)';
  var dot=s.querySelector('i');
  if(dot) dot.style.background=ok?'var(--ok)':'var(--warn)';
}
function setPinCookie(value){
  if(!value){ return; }
  document.cookie = 'cm_pin=' + encodeURIComponent(value) + '; path=/; SameSite=Strict';
}
function savePin(){
  PIN=document.getElementById('pin').value.trim();
  localStorage.setItem('cm_pin',PIN);
  setPinCookie(PIN);
  location.reload();
}
// PIN 只放在 SameSite=Strict 的 Cookie 里，不再拼进 URL（避免历史/Referer 泄露）
function q(url){ return url; }
if(PIN){ setPinCookie(PIN); }
// 跨网络二维码：#hs?pin=xxxx 自动填入访问码，并从地址栏移除包含凭据的片段
(function(){
  var h=location.hash||'';
  var i=h.indexOf('hs?');
  if(i<0){ return; }
  try{
    var p=new URLSearchParams(h.slice(i+3));
    var pin=p.get('pin');
    if(pin){
      PIN=pin;
      localStorage.setItem('cm_pin',pin);
      setPinCookie(pin);
    }
  }catch(e){}
  try{ history.replaceState(null,'',location.pathname+location.search); }catch(e){}
})();

document.querySelectorAll('.tab').forEach(function(el){
  el.onclick=function(){
    document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('on')});
    document.querySelectorAll('.panel').forEach(function(x){x.classList.remove('on')});
    el.classList.add('on');
    document.getElementById('p-'+el.dataset.t).classList.add('on');
    if(el.dataset.t==='down') loadItems();
    if(el.dataset.t==='mic') refreshMicUi();
  };
});

function doUpload(){
  var f=document.getElementById('file').files;
  if(!f.length) return;
  var fd=new FormData();
  for(var i=0;i<f.length;i++) fd.append('file', f[i]);
  var bar=document.getElementById('upbar'), inn=document.getElementById('upin');
  var msg=document.getElementById('upmsg');
  bar.style.display='block'; inn.style.width='0%'; msg.textContent='上传中...';
  var xhr=new XMLHttpRequest();
  xhr.open('POST', q('/api/upload'));
  xhr.upload.onprogress=function(e){
    if(e.lengthComputable){ inn.style.width=Math.round(e.loaded/e.total*100)+'%'; }
  };
  xhr.onload=function(){
    if(xhr.status===200){
      inn.style.width='100%';
      try{ var r=JSON.parse(xhr.responseText);
        msg.textContent='已上传 '+r.count+' 个文件'; toast('上传成功');
      }catch(e){ msg.textContent='上传成功'; toast('上传成功'); }
      document.getElementById('file').value='';
      setTimeout(function(){ bar.style.display='none'; },1200);
    } else if(xhr.status===401){
      showPin(); toast('需要访问码');
    } else {
      msg.textContent='上传失败（'+xhr.status+'）'; toast('上传失败');
    }
  };
  xhr.onerror=function(){ msg.textContent='网络错误'; toast('网络错误'); };
  xhr.send(fd);
}

function sendText(){
  var t=document.getElementById('txt').value;
  if(!t.trim()){ toast('内容为空'); return; }
  fetch(q('/api/text'),{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({text:t})})
  .then(function(r){
    if(r.status===401){ showPin(); toast('需要访问码'); return null; }
    return r.json();
  })
  .then(function(d){
    if(d){ document.getElementById('txt').value=''; toast('已发送到电脑'); }
  }).catch(function(){ toast('发送失败'); });
}

/* ==================== 电脑发来的内容（文字 + 文件合并） ==================== */

var ITEMS=[], KIND='all';

function iconOf(t){
  var m={image:'🖼️',video:'🎬',audio:'🎵',text:'📄',pdf:'📕'};
  return m[t]||'📦';
}
function fileType(name){
  var ext=(String(name||'').split('.').pop()||'').toLowerCase();
  if(['jpg','jpeg','png','gif','webp','bmp','heic','svg'].indexOf(ext)>=0) return 'image';
  if(['mp4','mov','mkv','webm','avi','m4v'].indexOf(ext)>=0) return 'video';
  if(['mp3','wav','m4a','aac','flac','ogg','opus'].indexOf(ext)>=0) return 'audio';
  if(ext==='pdf') return 'pdf';
  if(['txt','md','log','json','csv','xml','html','htm','js','css','py','java','c','cpp','h']
      .indexOf(ext)>=0) return 'text';
  return 'other';
}
function kindOf(t){ return (t==='text'||t==='pdf') ? 'doc' : t; }
function itemFiles(it){
  if(!it) return [];
  if(it.kind==='file') return [it];
  return it.files||[];
}
/* 同一个 group 的文字与文件折叠成一条，和 App / PC 会话保持一致 */
function foldGroups(items){
  var out=[], map={};
  items.forEach(function(it){
    var g=it.group||'';
    if(!g){ out.push(it); return; }
    var agg=map[g];
    if(!agg){
      agg={kind:'mixed',group:g,text:'',files:[],time:it.time||''};
      map[g]=agg; out.push(agg);
    }
    if(it.kind==='text'){
      if(it.text) agg.text=it.text;
      if(!agg.time) agg.time=it.time;
    } else {
      agg.files.push(it);
      if(!agg.time) agg.time=it.time;
    }
  });
  return out;
}

function loadItems(){
  fetch(q('/api/messages')).then(function(r){
    if(r.status===401){ setConn(false,'需要访问码'); showPin(); return null; }
    setConn(true,'已连接电脑');
    return r.json();
  }).then(function(d){
    if(!d) return;
    // 服务端按时间正序返回；手机页面最新在上
    ITEMS=foldGroups((d.items||[]).slice().reverse());
    renderItems();
  }).catch(function(){
    document.getElementById('timeline').innerHTML='';
    document.getElementById('downmsg').textContent='加载失败，请点下方刷新';
  });
}

document.querySelectorAll('#chips .chip').forEach(function(c){
  c.onclick=function(){
    document.querySelectorAll('#chips .chip').forEach(function(x){x.classList.remove('on')});
    c.classList.add('on');
    KIND=c.dataset.k;
    renderItems();
  };
});

function matchKind(it,k){
  if(k==='all') return true;
  if(k==='doc' && (it.kind==='text' || it.text)) return true;
  return itemFiles(it).some(function(f){ return kindOf(fileType(f.name))===k; });
}
function matchKey(it,key){
  if(!key) return true;
  if(it.text && it.text.toLowerCase().indexOf(key)>=0) return true;
  return itemFiles(it).some(function(f){
    return String(f.name||'').toLowerCase().indexOf(key)>=0;
  });
}

function renderItems(){
  var box=document.getElementById('timeline');
  var msg=document.getElementById('downmsg');
  var key=(document.getElementById('q').value||'').trim().toLowerCase();
  var list=ITEMS.filter(function(it){
    return matchKind(it,KIND) && matchKey(it,key);
  });
  if(!list.length){
    box.innerHTML='';
    msg.textContent = ITEMS.length ? '没有匹配的内容' : '电脑还没有给你发过内容';
    return;
  }
  msg.textContent='共 '+list.length+' 条内容，点文件可预览';
  box.innerHTML=list.map(function(it){
    var i=ITEMS.indexOf(it), html='';
    if(it.text){
      html+='<div class="txtitem"><div class="t">💻 电脑 · '+
        esc(it.time||'')+'</div>'+esc(it.text)+'</div>';
    }
    itemFiles(it).forEach(function(f,fi){
      var t=fileType(f.name);
      html+='<div class="fcard" onclick="openOv('+i+','+fi+')">'+
        '<div style="display:flex;align-items:center;gap:10px">'+
        '<div class="ic" style="margin:0;width:38px;height:38px;font-size:20px">'+
        iconOf(t)+'</div>'+
        '<div style="min-width:0;flex:1"><div class="fn">'+esc(f.name)+'</div>'+
        '<div class="meta"><span>'+esc(f.size_text||'')+
        ((f.time)?' · '+esc(f.time):'')+'</span></div></div>'+
        '<a class="dl" href="'+q('/download/'+encodeURIComponent(f.name))+
        '" download onclick="event.stopPropagation()">下载</a></div></div>';
    });
    return html;
  }).join('');
}

function openOv(i, fi){
  var it=ITEMS[i]; if(!it) return;
  var fs=itemFiles(it); var f=fs[fi||0]; if(!f) return;
  var t=fileType(f.name);
  var enc=encodeURIComponent(f.name);
  var inlineUrl=q('/download/'+enc+'?inline=1');
  var dlUrl=q('/download/'+enc);
  var body=document.getElementById('ovbody');
  var foot=document.getElementById('ovfoot');
  document.getElementById('ovname').textContent=f.name;
  body.innerHTML='';
  foot.innerHTML='';

  if(t==='image'){
    body.innerHTML='<img src="'+inlineUrl+'" alt="预览">';
  } else if(t==='video'){
    body.innerHTML='<video src="'+inlineUrl+'" controls playsinline '+
                   'preload="metadata" style="max-width:100%;max-height:100%"></video>';
  } else if(t==='audio'){
    body.innerHTML='<audio src="'+inlineUrl+'" controls preload="metadata"></audio>';
  } else if(t==='pdf'){
    body.innerHTML='<iframe src="'+inlineUrl+'"></iframe>';
  } else if(t==='text'){
    body.innerHTML='<pre>加载中…</pre>';
    fetch(q('/api/preview?name='+enc)).then(function(r){return r.json();})
    .then(function(d){
      if(d && d.content!==undefined && d.content!==null){
        body.innerHTML='<pre>'+esc(d.content)+
          (d.truncated?'\\n\\n…… 仅显示前 8KB，完整内容请下载':'')+'</pre>';
      } else {
        body.innerHTML='<pre>无法预览该文件</pre>';
      }
    }).catch(function(){ body.innerHTML='<pre>加载失败</pre>'; });
  } else {
    body.innerHTML='<div style="color:#8c8c8c;font-size:14px;text-align:center">'+
      '<div style="font-size:44px;margin-bottom:12px">'+iconOf(t)+'</div>'+
      '该类型不支持在线预览<br>可下载到手机后查看</div>';
  }

  foot.innerHTML='<span class="info">'+esc(f.size_text||'')+'</span>'+
    '<a href="'+dlUrl+'" download>下载到手机</a>';
  document.getElementById('ov').classList.add('on');
}

function closeOv(){
  document.getElementById('ov').classList.remove('on');
  document.getElementById('ovbody').innerHTML='';
  document.getElementById('ovfoot').innerHTML='';
}

/* ==================== 手机当麦克风（浏览器录音 → 电脑） ==================== */

var TOKEN = localStorage.getItem('cm_token') || '';
var MIC = {ws:null, ctx:null, stream:null, node:null, on:false, t0:0, timer:null};

function refreshMicUi(){
  document.getElementById('micpair').style.display = TOKEN ? 'none' : 'block';
  document.getElementById('micpanel').style.display = TOKEN ? 'block' : 'none';
  // 浏览器只在安全上下文（https / localhost）里才允许录音，
  // 局域网 http 访问时直接说清楚，避免用户点了没反应以为是坏了。
  if(!window.isSecureContext){
    var h=document.getElementById('michint'), b=document.getElementById('micbtn');
    if(h){ h.innerHTML='<span style="color:#fa8c16">⚠️ 当前是 HTTP 访问，'+
      '手机浏览器出于安全限制不允许录音。<br>请改用手机 App（已支持麦克风录音）。</span>'; }
    if(b){ b.disabled=true; b.textContent='浏览器不支持记录（请用 App）'; }
  }
}

function pairLink(){
  var code=(document.getElementById('linkcode').value||'').trim();
  if(!code){ toast('请输入访问码'); return; }
  fetch(q('/api/pair'),{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({code:code,device:'手机浏览器'})})
  .then(function(r){ return r.json().then(function(d){ return {s:r.status,d:d}; }); })
  .then(function(x){
    if(x.s===200 && x.d.token){
      TOKEN=x.d.token; localStorage.setItem('cm_token',TOKEN);
      toast('配对成功'); refreshMicUi();
    } else {
      toast(x.d.error || '配对失败');
    }
  }).catch(function(){ toast('配对失败'); });
}

function toggleMic(){ if(MIC.on) stopMic(); else startMic(); }

function startMic(){
  if(!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia){
    toast('该浏览器不支持录音（需要 https 或 localhost）'); return;
  }
  navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,
      noiseSuppression:true,autoGainControl:true}})
  .then(function(stream){
    MIC.stream=stream;
    var AC = window.AudioContext || window.webkitAudioContext;
    var ctx = new AC();
    MIC.ctx=ctx;
    var rate = Math.round(ctx.sampleRate) || 16000;
    var src = ctx.createMediaStreamSource(stream);
    var node = ctx.createScriptProcessor(4096,1,1);
    MIC.node = node;

    var wsUrl=(location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws';
    // token 放在 Sec-WebSocket-Protocol 里，避免进入 URL / 历史记录 / 代理日志
    var ws=new WebSocket(wsUrl, TOKEN ? ['cmlink', TOKEN] : ['cmlink']);
    MIC.ws=ws;

    ws.onopen=function(){
      ws.send(JSON.stringify({type:'mic_start',rate:rate,channels:1,bits:16}));
      MIC.on=true; MIC.t0=Date.now();
      document.getElementById('micbtn').textContent='停止录音';
      document.getElementById('micst').textContent='录音中 · '+rate+' Hz';
      MIC.timer=setInterval(function(){
        var s=Math.floor((Date.now()-MIC.t0)/1000);
        document.getElementById('mictime').textContent=
          ('0'+Math.floor(s/60)).slice(-2)+':'+('0'+(s%60)).slice(-2);
      },500);
    };
    ws.onmessage=function(ev){
      try{
        var m=JSON.parse(ev.data);
        if(m.type==='mic_ack'){
          if(!m.ok){ toast(m.message||'电脑端无法开始录音'); stopMic(); }
          else if(m.playing){ document.getElementById('micst').textContent=
            '录音中 · 已同时输出到电脑声卡'; }
        }
      }catch(e){}
    };
    ws.onerror=function(){ toast('麦克风连接失败，请检查配对'); };
    ws.onclose=function(){ if(MIC.on){ toast('连接已断开'); stopMic(); } };

    var pcm=new Int16Array(4096);
    node.onaudioprocess=function(e){
      var inp=e.inputBuffer.getChannelData(0), n=inp.length, peak=0, i, v;
      for(i=0;i<n;i++){
        v=inp[i];
        if(v>1)v=1; else if(v<-1)v=-1;
        if(v<0 ? -v>peak : v>peak) peak = v<0?-v:v;
        pcm[i] = v<0 ? v*32768 : v*32767;
      }
      document.getElementById('micin').style.width=
        Math.min(100, Math.round(peak*140))+'%';
      if(MIC.on && ws.readyState===1 && ws.bufferedAmount<262144){
        ws.send(pcm.buffer);
      }
    };

    var mute=ctx.createGain();
    mute.gain.value=0;            // 静音接到 output，仅用于驱动 ScriptProcessor
    src.connect(node);
    node.connect(mute);
    mute.connect(ctx.destination);
    if(ctx.state==='suspended'){ ctx.resume(); }
  }).catch(function(err){
    toast('无法打开麦克风：'+((err&&err.message)||err));
  });
}

function stopMic(){
  MIC.on=false;
  if(MIC.timer){ clearInterval(MIC.timer); MIC.timer=null; }
  try{ if(MIC.ws && MIC.ws.readyState===1){
        MIC.ws.send(JSON.stringify({type:'mic_stop'})); } }catch(e){}
  try{ if(MIC.ws) MIC.ws.close(); }catch(e){}
  try{ if(MIC.node) MIC.node.disconnect(); }catch(e){}
  try{ if(MIC.stream){ MIC.stream.getTracks().forEach(function(t){t.stop();}); } }catch(e){}
  try{ if(MIC.ctx) MIC.ctx.close(); }catch(e){}
  MIC.ws=null; MIC.node=null; MIC.stream=null; MIC.ctx=null;
  var b=document.getElementById('micbtn');
  if(b) b.textContent='开始录音';
  var s=document.getElementById('micst');
  if(s) s.textContent='已停止';
  var i=document.getElementById('micin');
  if(i) i.style.width='0%';
}

function esc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
                  .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function showPin(){
  var box=document.getElementById('pinbox');
  if(!box){
    box=document.createElement('div');
    box.id='pinbox'; box.className='card pin';
    box.innerHTML='<div class="tip">跨网络访问需要访问码（同一 Wi-Fi 不需要）</div>'+
      '<input id="pin" type="text" maxlength="64" placeholder="输入访问码">'+
      '<button onclick="savePin()">确认并继续</button>';
    var app=document.querySelector('.app'), tabs=document.querySelector('.tabs');
    if(app && tabs){ app.insertBefore(box, tabs); } else if(app){ app.appendChild(box); }
  }
  box.style.display='block';
}

if(window.__NEED_PIN__){ showPin(); }
loadItems();
refreshMicUi();
setInterval(function(){
  // 只在停留在「电脑发来」且接近顶部时刷新，避免用户翻看旧内容时被新消息顶走
  if(document.getElementById('p-down').classList.contains('on') && window.scrollY < 80){
    loadItems();
  }
},5000);
</script>
</body>
</html>
"""


# ==================== 传输引擎 ====================

class TransferEngine:
    """局域网文件与文字传输服务"""

    def __init__(self, save_dir=None, port=DEFAULT_PORT, pin=None,
                 progress_callback=None, event_callback=None):
        """
        save_dir       : 接收文件的保存目录
        port           : 监听端口，0 表示自动选择空闲端口
        pin            : 访问码；None=读取默认值，留空表示同一局域网仍免码，
                         只有跨网络访问时才要求输入
        progress_callback : 进度回调 (percent, message)
        event_callback : 事件回调，收到文件/文字时触发，用于桌面端刷新
        """
        self.save_dir = save_dir or self._load_saved_dir() or self._default_save_dir()
        self.port = port
        self.pin = hs_netguard.get_pin() if pin is None else str(pin or "").strip()
        self.progress_callback = progress_callback
        self.event_callback = event_callback

        self._server = None
        self._thread = None
        self._running = False
        self._lock = threading.Lock()

        self.received_files = []     # [{"name","size","time","path"}]
        self.received_texts = []     # [{"text","time"}]
        self.outgoing_texts = []     # 桌面端发给手机的文字
        self.sent_files = []         # 桌面端主动发给手机的文件记录
        self.allow_wan = False       # 是否允许公网来源访问（仍需 Host/签名校验）
        self.wan_hosts = set()       # 对外公布过的公网地址（Host/Origin 白名单）
        self.link = None             # 由 LinkService 注入（配对 + WebSocket）
        self.allow_legacy = hs_netguard.allow_legacy()

        # 上传总配额：可配置，跨请求累计；中断的分片由 GC 清理
        self.upload_quota_bytes = hs_netguard.upload_quota_bytes()
        self.used_upload_bytes = 0
        self._resume_reserved = {}     # sid -> 已预留配额
        self._conn_lock = threading.Lock()
        self._active_connections = 0
        self._gc_thread = None
        self._gc_running = False

        # 会话历史：写穿透 SQLite；读失败不影响收发
        self.history = None
        try:
            self.history = HistoryStore()
            self._restore_history()
            self.history.prune(180)   # 会话历史保留 180 天，避免无限增长
        except Exception:
            self.history = None

    def _restore_history(self):
        """把上次会话恢复到内存列表，重启后聊天记录不丢。"""
        if self.history is None:
            return
        for m in self.history.recent(300):
            kind = m.get("kind")
            direction = m.get("dir")
            ts = m.get("ts") or 0
            when = m.get("time") or ""
            if kind == "text":
                item = {"text": m.get("text", ""), "time": when, "ts": ts,
                        "group": m.get("group", ""),
                        "to_device": m.get("to_device", "")}
                if direction == "phone->pc":
                    item["device"] = m.get("device") or "手机"
                    self.received_texts.append(item)
                elif direction == "pc->phone":
                    item["from"] = "pc"
                    self.outgoing_texts.append(item)
            elif kind == "file":
                item = {"name": m.get("name", ""),
                        "size": int(m.get("size") or 0),
                        "path": m.get("path", ""), "time": when, "ts": ts,
                        "group": m.get("group", ""),
                        "to_device": m.get("to_device", "")}
                if direction == "phone->pc":
                    item["device"] = m.get("device") or "手机"
                    self.received_files.append(item)
                elif direction == "pc->phone":
                    self.sent_files.append(item)
        self.received_texts = self.received_texts[-200:]
        self.outgoing_texts = self.outgoing_texts[-200:]
        self.received_files = self.received_files[-300:]
        self.sent_files = self.sent_files[-300:]

    def record_received_text(self, item):
        """手机发来的文字：落内存 + 写历史；供 HTTP 与 WebSocket 共用。"""
        with self._lock:
            self.received_texts.append(item)
            if len(self.received_texts) > 200:
                self.received_texts = self.received_texts[-200:]
        if self.history is not None:
            try:
                self.history.add("text", "phone->pc", item.get("device", ""),
                                 text=item.get("text", ""), when=item.get("ts"),
                                 group=item.get("group", ""))
            except Exception:
                pass

    # ---------- 基础 ----------

    @staticmethod
    def _default_save_dir():
        """默认保存到 用户目录\\Downloads\\合枢HS接收"""
        base = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                            "Downloads", "合枢HS接收")
        try:
            os.makedirs(base, exist_ok=True)
        except Exception:
            base = os.environ.get("TEMP", ".")
        return base

    @staticmethod
    def _settings_path():
        """接收目录等设置存放位置（%LOCALAPPDATA%\\HeShuHS，与配对数据同级）"""
        try:
            import hs_config
            base = hs_config.state_dir()
        except Exception:
            base = os.path.join(
                os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                "HeShuHS")
        return os.path.join(base, "transfer_settings.json")

    @staticmethod
    def _legacy_settings_path():
        """旧品牌目录：只读兼容，不再写入"""
        return os.path.join(
            os.environ.get("USERPROFILE", os.path.expanduser("~")),
            "CleanMasterBackup", "transfer_settings.json")

    def _load_saved_dir(self):
        """读取上次选择的接收目录；目录不存在时回退默认目录"""
        for path in (self._settings_path(), self._legacy_settings_path()):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                saved = (data.get("save_dir") or "").strip()
                if saved and os.path.isdir(saved):
                    if path != self._settings_path():
                        self._save_saved_dir()      # 迁移到新目录
                    return saved
            except Exception:
                continue
        return ""

    def _save_saved_dir(self):
        try:
            path = self._settings_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"save_dir": self.save_dir}, f,
                          ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _emit(self, percent, message):
        if self.progress_callback:
            try:
                self.progress_callback(percent, message)
            except Exception:
                pass

    def _notify(self):
        if self.event_callback:
            try:
                self.event_callback()
            except Exception:
                pass

    def set_save_dir(self, path):
        """修改保存目录，并持久化到本机设置，下次启动/切页不再重置"""
        if not path:
            return False, "目录不能为空"
        path = os.path.abspath(os.path.expanduser(str(path).strip()))
        try:
            os.makedirs(path, exist_ok=True)
        except Exception as e:
            return False, f"无法创建目录：{e}"
        self.save_dir = path
        self._save_saved_dir()
        return True, path

    # ---------- v2 安全配置 API ----------

    def set_upload_quota(self, total_bytes):
        """设置总上传配额（字节），返回 (ok, 值)"""
        try:
            value = int(total_bytes)
        except Exception:
            return False, "配额必须是整数"
        if value <= 0:
            return False, "配额必须为正数"
        self.upload_quota_bytes = value
        hs_netguard.set_upload_quota_bytes(value)
        return True, value

    def reserve_upload(self, size):
        """占用上传配额；返回 (ok, 剩余字节)"""
        size = int(size or 0)
        with self._conn_lock:
            if self.used_upload_bytes + size > self.upload_quota_bytes:
                return False, max(0, self.upload_quota_bytes - self.used_upload_bytes)
            self.used_upload_bytes += size
            return True, self.upload_quota_bytes - self.used_upload_bytes

    def release_upload(self, size):
        with self._conn_lock:
            self.used_upload_bytes = max(0, self.used_upload_bytes - int(size or 0))

    def gc_partials(self, max_age=None):
        """立即清理过期的 .hs-partial 分片/元数据"""
        import hs_resume
        store = hs_resume.ResumeStore(self.save_dir)
        store.gc(max_age if max_age is not None else hs_resume.GC_AGE)
        for sid in list(self._resume_reserved):
            if not store.exists(sid):
                self.release_upload(self._resume_reserved.pop(sid, 0))
        return True

    def _gc_loop(self):
        while self._gc_running:
            time.sleep(GC_INTERVAL)
            if not self._gc_running:
                break
            self.gc_partials()

    def acquire_connection(self):
        """全局连接上限：超过即拒绝，防止连接耗尽"""
        with self._conn_lock:
            if self._active_connections >= MAX_CONNECTIONS:
                return False
            self._active_connections += 1
            return True

    def release_connection(self):
        with self._conn_lock:
            self._active_connections = max(0, self._active_connections - 1)

    def host_ok(self, headers):
        """GET / WS 握手统一 Host/Origin 校验（跨网 allow_wan 也必须通过）"""
        extra = set(local_host_aliases())
        # 明确对外公布过的地址（公网 IP / PC 热点地址）始终放行；
        # 公网来源仍由 _client_ok 的 allow_wan + PIN 把关。
        extra.update(getattr(self, "wan_hosts", set()))
        # 绝不能把请求自带的 Host 加入白名单：否则 DNS rebinding 可绕过校验
        if not hs_netguard.host_ok(headers.get("Host") if headers else "",
                                   extra=extra):
            return False
        return hs_netguard.origin_ok(headers or {}, extra=extra)

    def add_wan_host(self, host):
        """登记对外公布的公网地址，供跨网络请求的 Host/Origin 校验使用。"""
        h = hs_netguard.strip_host(host)
        if not h or len(h) > 255 or "/" in h or "\\" in h or " " in h:
            return
        self.wan_hosts.add(h)
        if len(self.wan_hosts) > 16:
            self.wan_hosts = set(sorted(self.wan_hosts)[-16:])

    # ---------- 服务控制 ----------

    def get_url(self):
        """返回供手机访问的地址（取第一个局域网 IP）"""
        ips = get_local_ips()
        if not ips:
            return ""
        port = self._server.server_address[1] if self._server else self.port
        return f"http://{ips[0]}:{port}"

    def start(self):
        """启动服务，返回 (成功, 提示信息)"""
        if self._running:
            return False, "服务已在运行"

        engine = self

        class Handler(_TransferHandler):
            pass

        Handler.engine = engine

        # 端口选择：port=0 交给系统分配；否则从指定端口往后找空闲端口。
        # 必须跳过"已被监听"的端口 —— Windows 的 SO_REUSEADDR 会让 bind 静默成功，
        # 结果请求被旧进程接走、新服务形同虚设。
        if self.port:
            candidates = [self.port] + [p for p in range(DEFAULT_PORT, DEFAULT_PORT + 20)
                                        if p != self.port]
        else:
            candidates = [0] + list(range(DEFAULT_PORT, DEFAULT_PORT + 20))

        last_err = ""
        bind6 = "::"
        bind4 = hs_netguard.bind_address(self.pin)
        # 局域网访问不需要访问码；公网访问由 _client_ok 的 allow_wan + PIN 把关。
        servers = ((DualStackHTTPServer, bind6), (ThreadingHTTPServer, bind4))
        for try_port in candidates:
            if try_port and port_in_use(try_port):
                last_err = f"端口 {try_port} 已被占用"
                continue
            for server_cls, host in servers:
                try:
                    httpd = server_cls((host, try_port), Handler)
                    httpd.daemon_threads = True
                    self._server = httpd
                    break
                except OSError as e:
                    last_err = str(e)
                    continue
            if self._server is not None:
                break

        if self._server is None:
            return False, f"端口被占用，启动失败：{last_err}"

        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        self._gc_running = True
        self._gc_thread = threading.Thread(target=self._gc_loop,
                                           name="hs-upload-gc", daemon=True)
        self._gc_thread.start()

        url = self.get_url()
        pin_hint = ("，跨网络访问码 %s" % self.pin) if self.allow_wan and self.pin else ""
        return True, f"服务已启动：{url}{pin_hint}"

    def _serve(self):
        try:
            self._server.serve_forever(poll_interval=0.5)
        except Exception:
            pass
        finally:
            self._running = False

    def stop(self):
        """停止服务"""
        if not self._server:
            return False, "服务未运行"
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass
        self._server = None
        self._running = False
        self._gc_running = False
        self._gc_thread = None
        return True, "服务已停止"

    def is_running(self):
        return self._running

    # ---------- 文字 ----------

    def add_outgoing_text(self, text, group="", to_device="", to_token=None):
        """桌面端发文字给手机；to_device 为空表示历史兼容的广播。"""
        text = (text or "").strip()
        if not text:
            return False, "文字不能为空"
        if len(text.encode("utf-8")) > MAX_TEXT_LEN:
            return False, "文字过长"
        now = time.time()
        self.outgoing_texts.append({
            "text": text,
            "time": datetime.now().strftime("%m-%d %H:%M:%S"),
            "ts": now,
            "from": "pc",
            "group": group or "",
            "to_device": to_device or "",
        })
        if len(self.outgoing_texts) > 200:
            self.outgoing_texts = self.outgoing_texts[-200:]
        if self.history is not None:
            try:
                self.history.add("text", "pc->phone", "电脑", text=text,
                                 when=now, group=group or "",
                                 to_device=to_device or "")
            except Exception:
                pass
        # 实时推给目标手机（App 立刻能看到，不必等轮询）
        link = self.link
        if link is not None:
            try:
                link.push_text(text, to_token=to_token or None,
                               group=group or "", device="电脑",
                               to_device=to_device or "")
            except Exception:
                pass
        return True, "已发送"

    def record_sent_file(self, name, size, path="", group="", to_device=""):
        """电脑主动发给手机的文件：只做记录，文件本身已在共享目录"""
        now = time.time()
        self.sent_files.append({
            "name": name,
            "size": int(size or 0),
            "path": path,
            "time": datetime.now().strftime("%m-%d %H:%M:%S"),
            "ts": now,
            "group": group or "",
            "to_device": to_device or "",
        })
        if len(self.sent_files) > 300:
            self.sent_files = self.sent_files[-300:]
        if self.history is not None:
            try:
                self.history.add("file", "pc->phone", "电脑", name=name,
                                 size=int(size or 0), path=path, when=now,
                                 group=group or "", to_device=to_device or "")
            except Exception:
                pass

    def get_messages(self, limit=200, for_device=None):
        """
        统一的会话流：文字和文件按时间合并在一条时间线上。
        dir: "pc->phone" 表示自己发出的，"phone->pc" 表示手机发来的。
        for_device 非空时只返回这台手机与电脑的交互（不包含其它手机的公共频道）。
        """
        msgs = []

        def message_id(kind, direction, ts, device, text, name):
            raw = "%s|%s|%.3f|%s|%s|%s" % (
                kind, direction, float(ts or 0), device or "",
                text or "", name or "")
            return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]

        def keep(direction, device, to_device):
            if not for_device:
                return True
            if direction == "phone->pc":
                return (device or "") == for_device
            # 电脑发出的：目标为空视为旧版广播，保持可见；定向消息只给目标手机
            return (not to_device) or (to_device == for_device)

        for t in self.received_texts:
            device = t.get("device") or "手机"
            if not keep("phone->pc", device, ""):
                continue
            ts = t.get("ts", 0)
            msgs.append({"kind": "text", "dir": "phone->pc",
                         "device": device,
                         "text": t.get("text", ""), "time": t.get("time", ""),
                         "ts": ts, "group": t.get("group", ""),
                         "to_device": t.get("to_device", ""),
                         "id": message_id("text", "phone->pc", ts, device,
                                          t.get("text", ""), "")})
        for t in self.outgoing_texts:
            to_device = t.get("to_device", "")
            if not keep("pc->phone", "电脑", to_device):
                continue
            ts = t.get("ts", 0)
            msgs.append({"kind": "text", "dir": "pc->phone", "device": "电脑",
                         "text": t.get("text", ""), "time": t.get("time", ""),
                         "ts": ts, "group": t.get("group", ""),
                         "to_device": to_device,
                         "id": message_id("text", "pc->phone", ts, "电脑",
                                          t.get("text", ""), "")})
        for f in self.received_files:
            device = f.get("device") or "手机"
            if not keep("phone->pc", device, ""):
                continue
            ts = f.get("ts", 0)
            msgs.append({"kind": "file", "dir": "phone->pc",
                         "device": device,
                         "name": f.get("name", ""), "size": f.get("size", 0),
                         "size_text": self._human_size(f.get("size", 0)),
                         "path": f.get("path", ""), "time": f.get("time", ""),
                         "ts": ts, "group": f.get("group", ""),
                         "to_device": f.get("to_device", ""),
                         "id": message_id("file", "phone->pc", ts, device,
                                          "", f.get("name", ""))})
        for f in self.sent_files:
            to_device = f.get("to_device", "")
            if not keep("pc->phone", "电脑", to_device):
                continue
            ts = f.get("ts", 0)
            msgs.append({"kind": "file", "dir": "pc->phone", "device": "电脑",
                         "name": f.get("name", ""), "size": f.get("size", 0),
                         "size_text": self._human_size(f.get("size", 0)),
                         "path": f.get("path", ""), "time": f.get("time", ""),
                         "ts": ts, "group": f.get("group", ""),
                         "to_device": to_device,
                         "id": message_id("file", "pc->phone", ts, "电脑",
                                          "", f.get("name", ""))})
        msgs.sort(key=lambda x: x.get("ts") or 0)
        return msgs[-limit:]

    @staticmethod
    def _human_size(n):
        try:
            n = float(n)
        except Exception:
            return "—"
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
            n /= 1024.0
        return "%.1f TB" % n

    def clear_messages(self):
        """清空当前会话记录（不删除共享目录里的文件本体）。"""
        with self._lock:
            self.received_texts = []
            self.outgoing_texts = []
            self.received_files = []
            self.sent_files = []
        if self.history is not None:
            try:
                self.history.clear()
            except Exception:
                pass
        self._notify()
        return True

    def delete_message(self, msg):
        """删除一条会话消息；同 group 的文字+附件会一起删除。返回是否删除。"""
        if not isinstance(msg, dict):
            return False
        group = str(msg.get("group") or "")
        kind = str(msg.get("kind") or "")
        direction = str(msg.get("dir") or "")
        try:
            ts = float(msg.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        text = msg.get("text", "")
        name = msg.get("name", "")
        files = msg.get("files") or []
        removed = False
        with self._lock:
            if group:
                self.received_texts = [x for x in self.received_texts
                                       if x.get("group") != group]
                self.outgoing_texts = [x for x in self.outgoing_texts
                                       if x.get("group") != group]
                self.received_files = [x for x in self.received_files
                                       if x.get("group") != group]
                self.sent_files = [x for x in self.sent_files
                                   if x.get("group") != group]
                removed = True
            else:
                def same(item, field=""):
                    try:
                        if abs(float(item.get("ts") or 0) - ts) >= 0.01:
                            return False
                    except (TypeError, ValueError):
                        return False
                    if field == "text":
                        return (item.get("text") or "") == (text or "")
                    if field == "name":
                        return (item.get("name") or "") == (name or "")
                    return True

                if kind == "text":
                    target = (self.received_texts if direction == "phone->pc"
                              else self.outgoing_texts)
                    kept = [x for x in target if not same(x, "text")]
                    if len(kept) != len(target):
                        removed = True
                        if direction == "phone->pc":
                            self.received_texts = kept
                        else:
                            self.outgoing_texts = kept
                elif kind == "file":
                    target = (self.received_files if direction == "phone->pc"
                              else self.sent_files)
                    kept = [x for x in target if not same(x, "name")]
                    if len(kept) != len(target):
                        removed = True
                        if direction == "phone->pc":
                            self.received_files = kept
                        else:
                            self.sent_files = kept
                elif kind == "mixed":
                    # 组合消息正常情况下都带 group，由上面的整组删除处理
                    removed = False
        if self.history is not None:
            try:
                if group:
                    self.history.delete(group=group)
                elif kind in ("text", "file"):
                    self.history.delete(ts=ts, kind=kind, direction=direction,
                                        name=name if kind == "file" else "")
            except Exception:
                pass
        if removed:
            self._notify()
        return removed

    def get_all_texts(self, limit=50):
        """合并手机发来与电脑发出的文字，按时间倒序"""
        merged = []
        for t in self.received_texts:
            merged.append({"text": t["text"], "time": t["time"], "from": "phone"})
        for t in self.outgoing_texts:
            merged.append({"text": t["text"], "time": t["time"], "from": "pc"})
        merged.sort(key=lambda x: x["time"], reverse=True)
        return merged[:limit]

    # ---------- 文件列表 ----------

    def list_shared_files(self):
        """列出接收目录里的文件，供手机下载"""
        items = []
        try:
            with os.scandir(self.save_dir) as it:
                for e in it:
                    if not e.is_file(follow_symlinks=False):
                        continue
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    items.append({
                        "name": e.name,
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                    })
        except (OSError, PermissionError):
            return []
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    def list_sent_files(self):
        """
        电脑主动发给手机的文件（浏览器扫码页只允许看这些，不暴露整个接收目录）。
        以共享目录里的实际文件为准，同名只保留最新一条。
        """
        seen = {}
        for f in self.sent_files:
            name = os.path.basename(str(f.get("name") or ""))
            if not name:
                continue
            full = hs_netguard.safe_resolve_under(self.save_dir, safe_filename(name))
            if not full:
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            old = seen.get(name)
            if old is None or st.st_mtime >= old["mtime"]:
                seen[name] = {"name": name, "size": st.st_size,
                              "mtime": st.st_mtime}
        return sorted(seen.values(), key=lambda x: x["mtime"], reverse=True)

    def is_sent_file(self, name):
        """浏览器能否访问该文件：必须是电脑主动发送过的"""
        safe = safe_filename(name or "")
        if not safe:
            return False
        for f in self.sent_files:
            if safe_filename(str(f.get("name") or "")) == safe:
                return True
        return False

    def get_outgoing_texts(self, limit=50):
        """电脑主动发给手机的文字（浏览器只显示这些）"""
        merged = [{"text": t["text"], "time": t["time"], "from": "pc"}
                  for t in self.outgoing_texts]
        merged.sort(key=lambda x: x["time"], reverse=True)
        return merged[:limit]


# ==================== HTTP 处理器 ====================

class _TransferHandler(BaseHTTPRequestHandler):
    """处理手机端的 HTTP 请求"""

    engine = None            # 由 TransferEngine.start 注入
    server_version = "HeShuHS/1.0"

    # 必须声明 HTTP/1.1：
    #   1) WebSocket 升级要求 HTTP/1.1，HTTP/1.0 的 101 响应会被 OkHttp 等
    #      严格客户端直接拒绝，导致手机端连不上实时通道
    #   2) 配合 Content-Length 正确设置，keep-alive 才能正常工作
    protocol_version = "HTTP/1.1"
    timeout = 60          # 慢速连接防护；WS 有 15 秒心跳，不受影响

    # 关闭默认的日志输出，避免刷屏
    def log_message(self, fmt, *args):
        pass

    def handle(self):
        """全局连接上限：每个 TCP 连接只占用一个槽位"""
        eng = getattr(self, "engine", None)
        if eng is not None and not eng.acquire_connection():
            try:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except Exception:
                pass
            return
        try:
            super().handle()
        finally:
            if eng is not None:
                eng.release_connection()

    def _security_headers(self, allow_inline=False):
        if allow_inline:
            # 手机网页是单文件：内联 CSS/JS 与 onclick 处理器必须放行，
            # 否则浏览器会执行 script-src 'none'，页面永远停在“加载中”。
            csp = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
                   "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                   "media-src 'self' blob:; frame-src 'self'; connect-src 'self'")
        else:
            csp = "default-src 'self'; script-src 'none'"
        for key, value in (
                ("X-Content-Type-Options", "nosniff"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Frame-Options", "DENY"),
                ("Cache-Control", "no-store"),
                ("Content-Security-Policy", csp),
                ("X-HS-Device-Bound", getattr(self, "_device_bound", "") or "0")):
            try:
                self.send_header(key, value)
            except Exception:
                pass

    # ---------- v3：设备绑定 / 能力 ----------

    def _device_header(self):
        """握手/请求头里的设备 ID（Android DeviceIdentity 产出）。"""
        try:
            return (self.headers.get("X-HS-Device") or "").strip()
        except Exception:
            return ""

    def _bind_device(self, token=""):
        """把 ``X-HS-Device`` 交给信任库绑定/更新；返回绑定后的设备 ID（失败空串）。

        只做"登记 + 绑定到 token"，不做鉴权：鉴权在 ``check_token`` 里按
        已绑定设备 ID 比对，未绑定的 token 走首次信任（TOFU）。
        """
        did = self._device_header()
        if not did:
            self._device_bound = ""
            return ""
        link = getattr(self.engine, "link", None)
        if link is None:
            return ""
        token = token or (self.headers.get("X-Transfer-Token", "") or "")
        if not token:
            # 没有配对凭据（浏览器 PIN 路径）时不写入信任库，避免被未授权请求污染
            self._device_bound = ""
            return ""
        name = ""
        try:
            name = (self.headers.get("X-HS-Device-Name") or "").strip()
            if name:
                name = urllib.parse.unquote(name)
        except Exception:
            name = ""
        ip = self.client_address[0] if self.client_address else ""
        try:
            bound = link.bind_device(token, did, name=name, ip=ip)
        except Exception:
            bound = ""
        self._device_bound = bound or ""
        return self._device_bound

    def _device_allowed(self, capability):
        """按信任库判断能力；浏览器 PIN 路径与旧部署一律放行。"""
        link = getattr(self.engine, "link", None)
        fn = getattr(link, "device_allowed", None) if link is not None else None
        if fn is None:
            return True
        if not self._device_header():
            return True
        if not (self.headers.get("X-Transfer-Token", "") or ""):
            return True          # 没有 token 说明走的是浏览器 PIN 认证
        try:
            return bool(fn(self._device_header(), capability))
        except Exception:
            return True

    # ---------- 工具 ----------

    def _client_ok(self):
        """只允许局域网访问；跨网分支也必须通过 Host/Origin 校验"""
        try:
            ip = self.client_address[0]
        except Exception:
            return False
        allow_wan = bool(getattr(self.engine, "allow_wan", False))
        if not self.engine.host_ok(self.headers):
            return False
        if is_private_ip(ip):
            return True
        # 跨网络：必须显式开启 allow_wan 且设置了 PIN（不允许公网空 PIN）
        return bool(allow_wan and getattr(self.engine, "pin", ""))

    def _is_app_client(self):
        """识别手机 App（浏览器不带这个标识）"""
        if (self.headers.get("X-Client", "") or "").strip().lower() == "app":
            return True
        ua = self.headers.get("User-Agent", "") or ""
        return "CleanMasterLink" in ua

    def _is_browser_view(self):
        """
        浏览器扫码页：没有 App 的 token / 设备标识。
        这类请求只能看到电脑主动发送给手机的文件与文字，不暴露整个接收目录。
        """
        if (self.headers.get("X-Transfer-Token") or "").strip():
            return False
        return not bool(self._device_header())

    def _signed_request(self):
        """v2 请求必须带签名；浏览器 UI 路径继续走 PIN。

        注意：只要出现 X-Transfer-Token，就视为 v2 会话请求，
        不能依赖 X-Client/User-Agent 判断，否则攻击者去掉 App 标识即可绕过签名。
        """
        return bool(self.headers.get("X-HS-Sig")) or \
            bool((self.headers.get("X-Transfer-Token") or "").strip())

    def _signed_path(self, method, path):
        if method == "GET":
            return (path in SIGNED_GET_PATHS
                    or any(path.startswith(p) for p in SIGNED_GET_PREFIXES))
        return path in SIGNED_POST_PATHS

    def _pin_ok(self, query):
        """校验访问码 / App token；?token= 默认拒绝（仅 allow_legacy 允许）"""
        # App 已配对时优先用 token 认证；token 只能走请求头，不进 URL
        link = getattr(self.engine, "link", None)
        tok = self.headers.get("X-Transfer-Token", "") or ""
        if not tok and getattr(self.engine, "allow_legacy", False):
            tok = (query.get("token") or [""])[0]
        if link is not None and tok:
            ip = self.client_address[0] if self.client_address else ""
            if link.pairing.check_token(tok, ip=ip,
                                        device_id=self._device_header()):
                return True
            # 带了 token 但已被吊销 / 失效 / 设备不匹配：直接拒绝
            return False

        # App 必须持有有效 token
        if self._is_app_client():
            return False

        # 同一局域网直接放行：开源、简单，不再要求输入访问码。
        # 跨网络（公网 / 跨网段）仍必须设置并输入访问码。
        try:
            if is_private_ip(self.client_address[0]):
                return True
        except Exception:
            pass

        pin = getattr(self.engine, "pin", "") or ""
        if not pin:
            return True
        # 从 query 或 header 里取
        given = ""
        if "pin" in query:
            given = (query.get("pin") or [""])[0]
        if not given:
            given = self.headers.get("X-Transfer-Pin", "")
        if not given:
            # 从 cookie 里取
            cookie = self.headers.get("Cookie", "") or ""
            m = re.search(r"cm_pin=([^;]+)", cookie)
            if m:
                given = urllib.parse.unquote(m.group(1))
        if not given:
            return False
        # 按来源 IP 限流 + 常数时间比较；空 PIN 不计失败，避免网页首次加载被误锁
        ip = self.client_address[0] if self.client_address else ""
        if not hs_netguard.PIN_LIMITER.allow(ip):
            return False
        if not hs_netguard.PIN_GLOBAL_LIMITER.allow("__global__"):
            return False
        ok = hs_netguard.secrets_compare(given, pin)
        if ok:
            hs_netguard.PIN_LIMITER.note_success(ip)
            hs_netguard.PIN_GLOBAL_LIMITER.note_success("__global__")
        else:
            hs_netguard.PIN_LIMITER.note_failure(ip)
            hs_netguard.PIN_GLOBAL_LIMITER.note_failure("__global__")
        return ok

    def _buffer_body(self):
        """
        把请求体缓冲到 SpooledTemporaryFile（>8MB 落磁盘），边读边算 SHA-256。
        签名校验成功后自头部重放，业务逻辑仍可按流式方式读取。
        """
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except Exception:
            length = 0
        if length < 0 or length > MAX_UPLOAD_BYTES:
            return None
        digest = hashlib.sha256()
        spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        left = length
        while left > 0:
            chunk = self.rfile.read(min(CHUNK, left))
            if not chunk:
                break
            digest.update(chunk)
            spool.write(chunk)
            left -= len(chunk)
        spool.seek(0)
        self.rfile = spool
        self._cached_body = spool
        return digest.hexdigest()

    def _signature_ok(self, method, path):
        """
        v2 签名校验：token → TTL/IP → 时钟/nonce/seq → HMAC。
        任一步失败返回 False，调用方立即 401/403 且不执行业务逻辑。
        """
        link = getattr(self.engine, "link", None)
        if link is None:
            self._send_json({"error": "协同服务未启用"}, 503)
            return False
        token = self.headers.get("X-Transfer-Token", "") or ""
        if not token:
            self._send_json({"error": "缺少会话凭据"}, 401)
            return False
        ip = self.client_address[0] if self.client_address else ""
        if not link.pairing.check_token(token, ip=ip,
                                        device_id=self._device_header()):
            self._send_json({"error": "凭据无效、来自其他网段或设备不匹配",
                             "needPair": True}, 401)
            return False
        body_hex = "" if method == "GET" else self._buffer_body()
        if body_hex is None:
            self._send_json({"error": "请求体过大"}, 413)
            return False
        ok, _seq, reason = link.pairing.sig_verifier.verify(
            token, self.headers.get("X-HS-Sig"),
            link.pairing.key_for_token(token), method, path, b"",
            body_sha256=body_hex)
        if not ok:
            status = 403 if reason != "timestamp out of window" else 401
            self._send_json({"error": "请求签名校验失败：%s" % reason}, status)
            return False
        return True

    def _auth_gate(self, method, path, query):
        """True=可以继续；False=已发出错误响应且不得执行业务逻辑"""
        if (query.get("token") and not getattr(self.engine, "allow_legacy", False)):
            self._send_json({"error": "URL token 已废弃，请使用请求头"}, 403)
            return False
        if not self._signed_path(method, path) or not self._signed_request():
            return True
        return self._signature_ok(method, path)

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _send_html(self, html, status=200):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # 手机浏览器会长期缓存旧页面，升级后必须强制重新拉取
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self._security_headers(allow_inline=True)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _read_body(self, limit):
        """读取请求体，超过上限返回 None"""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            return None
        if length <= 0 or length > limit:
            return None
        return length

    @staticmethod
    def _size_text(n):
        """人类可读的体积"""
        try:
            n = float(n)
        except Exception:
            return "—"
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024.0
        return f"{n:.1f} TB"

    # ---------- 路由 ----------

    def do_GET(self):
        if not self._client_ok():
            self._send_json({"error": "仅允许局域网访问"}, 403)
            return

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # WebSocket 实时通道（剪贴板 / 通知）
        if path == "/ws" and is_websocket_request(self.headers):
            self._handle_ws(query)
            return

        # 首页不需要 PIN（先让页面打开，再由页面提示输入）
        if path in ("/", "/index.html"):
            self._send_html(MOBILE_HTML)
            return

        if not self._auth_gate("GET", path, query):
            return
        if self._signed_path("GET", path) and self._signed_request():
            pass   # 签名校验已覆盖 token 鉴权，无需再走 PIN
        elif not self._pin_ok(query):
            self._send_json({"error": "需要访问码", "need_pin": True}, 401)
            return

        if path == "/api/files":
            self._bind_device()
            if not self._device_allowed("files"):
                self._send_json({"error": "该设备未获得文件传输权限",
                                 "capability": "files"}, 403)
                return
            # 浏览器扫码页只能看到电脑主动发过的文件；App 仍可浏览整个接收目录
            if self._is_browser_view():
                items = self.engine.list_sent_files()
            else:
                items = self.engine.list_shared_files()
            out = []
            for i in items:
                out.append({
                    "name": i["name"],
                    "size": i["size"],
                    "size_text": self._size_text(i["size"]),
                    "type": self._file_kind(i["name"]),
                    "mime": (mimetypes.guess_type(i["name"])[0]
                             or "application/octet-stream"),
                    "mtime": int(i.get("mtime", 0)),
                })
            self._send_json({"items": out})
            return

        if path == "/api/preview":
            name = (query.get("name") or [""])[0]
            if self._is_browser_view() and not self.engine.is_sent_file(name):
                self._send_json({"error": "浏览器只能查看电脑发送的文件"}, 403)
                return
            self._send_preview(name)
            return

        if path == "/api/texts":
            # 浏览器只显示电脑发出去的文字；App 仍可看完整往来
            if self._is_browser_view():
                items = self.engine.get_outgoing_texts()
            else:
                items = self.engine.get_all_texts()
            self._send_json({"items": items})
            return

        if path == "/api/messages":
            # 统一会话流：文字 + 文件，按时间正序（客户端直接顺序渲染）
            # App 请求按设备隔离，只返回该手机与电脑的交互；浏览器只保留电脑发出的内容
            device = ""
            if self._device_header():
                try:
                    link = getattr(self.engine, "link", None)
                    if link is not None:
                        device = link.device_name(self._device_header())
                except Exception:
                    device = ""
            items = self.engine.get_messages(
                limit=300, for_device=device or None)
            if self._is_browser_view():
                # 浏览器只保留电脑发出去的内容，且不暴露本机磁盘路径
                items = [dict((k, v) for k, v in m.items() if k != "path")
                         for m in items if m.get("dir") == "pc->phone"]
            self._send_json({"items": items})
            return

        if path.startswith("/download/"):
            name = urllib.parse.unquote(path[len("/download/"):])
            if self._is_browser_view() and not self.engine.is_sent_file(name):
                self._send_json({"error": "浏览器只能下载电脑发送的文件"}, 403)
                return
            inline = (query.get("inline") or ["0"])[0] in ("1", "true", "yes")
            self._serve_file(name, inline=inline)
            return

        if path == "/api/status":
            self._send_json({
                "running": self.engine.is_running(),
                "files": len(self.engine.received_files),
                "texts": len(self.engine.received_texts),
            })
            return

        if path == "/api/upload_status":
            sid = (query.get("id") or [""])[0]
            try:
                import hs_resume
                st = hs_resume.ResumeStore(self.engine.save_dir).status(sid)
            except Exception:
                st = None
            if not st:
                self._send_json({"error": "会话不存在或已过期"}, 404)
                return
            self._send_json({"id": sid, "offset": st.get("offset", 0),
                             "size": st.get("size", 0), "name": st.get("name", "")})
            return

        self._send_json({"error": "未找到"}, 404)

    @staticmethod
    def _file_kind(name):
        """
        按扩展名归类，供手机端决定用什么方式预览。
        手机端拿到 type 后：image 用图片查看器、video 用播放器、
        text 拉 /api/preview 显示前几 KB、audio 用播放器、other 才提示下载。
        """
        ext = os.path.splitext(name)[1].lower()
        image = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif")
        video = (".mp4", ".mkv", ".avi", ".mov", ".3gp", ".webm", ".m4v")
        audio = (".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".amr")
        text = (".txt", ".md", ".log", ".json", ".xml", ".csv", ".ini",
                ".py", ".js", ".java", ".c", ".cpp", ".h", ".html", ".css", ".bat")
        if ext in image:
            return "image"
        if ext in video:
            return "video"
        if ext in audio:
            return "audio"
        if ext in text:
            return "text"
        if ext == ".pdf":
            return "pdf"
        return "other"

    def _send_preview(self, name):
        """返回文本文件的前几 KB，供手机端直接预览（不必先下载整份）"""
        safe = safe_filename(name)
        full = hs_netguard.safe_resolve_under(self.engine.save_dir, safe)
        if not full:
            self._send_json({"error": "文件不存在或不允许通过符号链接访问"}, 404)
            return
        kind = self._file_kind(safe)
        if kind != "text":
            self._send_json({"error": "该类型不支持文本预览", "type": kind}, 400)
            return
        try:
            size = os.path.getsize(full)
            with open(full, "rb") as f:
                raw = f.read(8192)
        except OSError as e:
            self._send_json({"error": str(e)}, 500)
            return

        content = self._decode_text(raw)
        self._send_json({
            "name": safe,
            "type": kind,
            "size": size,
            "truncated": size > 8192,
            "content": content,
        })

    @staticmethod
    def _decode_text(raw):
        """
        猜测编码并解码。

        注意：预览只读前 8KB，末尾很可能把一个多字节字符切成两半，
        严格解码会整体失败并退化成 latin-1（中文全乱）。
        所以针对 utf-8 / gbk 各试 0~3 字节的尾部截断。
        """
        if raw.startswith(b"\xef\xbb\xbf"):
            return raw[3:].decode("utf-8", errors="replace")
        for enc in ("utf-8", "gbk"):
            for cut in range(0, 4):
                try:
                    return raw[:len(raw) - cut].decode(enc)
                except Exception:
                    continue
        return raw.decode("latin-1")

    def _serve_file(self, name, inline=False):
        """
        把共享目录里的文件发给手机（分块发送）。

        支持 Range 断点：手机播放视频、拖动进度条、iOS Safari 内联播放
        都要求服务端返回 206 Partial Content，否则只能"点击就下载"。
        inline=True 时用 inline 让浏览器直接渲染，否则按附件下载。
        """
        safe = safe_filename(name)
        full = hs_netguard.safe_resolve_under(self.engine.save_dir, safe)
        if not full:
            self._send_json({"error": "文件不存在或不允许通过符号链接访问"}, 404)
            return
        try:
            size = os.path.getsize(full)
        except OSError:
            self._send_json({"error": "无法读取"}, 500)
            return

        ctype = mimetypes.guess_type(safe)[0] or "application/octet-stream"
        if ctype.startswith("text/") and "charset" not in ctype:
            ctype += "; charset=utf-8"

        start, end, status = 0, size - 1, 200
        rng = self.headers.get("Range", "") or ""
        if size > 0 and rng.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.split(",")[0].strip())
            if m:
                a, b = m.group(1), m.group(2)
                if a:
                    start = int(a)
                    end = int(b) if b else size - 1
                elif b:                       # bytes=-N：最后 N 字节
                    start = max(0, size - int(b))
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = max(0, end - start + 1)

        quoted = urllib.parse.quote(safe)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Disposition",
                         ("inline" if inline else "attachment")
                         + "; filename*=UTF-8''" + quoted)
        self.send_header("Accept-Ranges", "bytes")
        self._security_headers()
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        try:
            with open(full, "rb") as f:
                if start:
                    f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except Exception:
            pass

    def _handle_ws(self, query):
        """
        处理 WebSocket 升级请求。

        token 优先取请求头 X-Transfer-Token；浏览器用
        Sec-WebSocket-Protocol: cmlink, <token>。旧的 ?token= 仅为兼容保留。
        没配对的连接直接拒绝，避免局域网内任何设备都能同步剪贴板。
        """
        link = getattr(self.engine, "link", None)
        if link is None:
            self._send_json({"error": "协同服务未启用"}, 503)
            return

        token = self.headers.get("X-Transfer-Token", "") or ""
        if not token and getattr(self.engine, "allow_legacy", False):
            token = (query.get("token") or [""])[0]
        if not token:
            # 浏览器无法自定义请求头，用子协议携带 token（不进 URL）
            proto = self.headers.get("Sec-WebSocket-Protocol", "") or ""
            for part in proto.split(","):
                part = part.strip()
                if part and part != "cmlink":
                    token = part
                    break
        ip = self.client_address[0] if self.client_address else ""
        device_id = self._device_header()
        if not link.pairing.check_token(token, ip=ip, device_id=device_id):
            self._send_json({"error": "未配对、token 无效或设备不匹配，请先在电脑上配对",
                             "needPair": True}, 403)
            return

        # 每连接随机数：双方据此派生本连接专用帧密钥，避免重连复用钥匙流。
        conn_nonce = b""
        raw_conn_nonce = (self.headers.get("X-HS-Conn-Nonce") or "").strip()
        if raw_conn_nonce:
            try:
                conn_nonce = hs_crypto.b64url_decode(raw_conn_nonce)
            except Exception:
                self._send_json({"error": "连接随机数格式错误"}, 400)
                return
            if len(conn_nonce) != 16:
                self._send_json({"error": "连接随机数必须是 16 字节"}, 400)
                return
        v2_record = link.pairing.record_for_token(token)
        if v2_record and not conn_nonce:
            # 旧客户端不带连接随机数：拒绝建立加密会话，避免钥匙流跨连接复用。
            self._send_json({"error": "客户端版本过旧，请升级 App 后重新连接",
                             "needUpdate": True}, 426)
            return

        # 设备绑定放在握手前：101 响应里带上绑定结果，手机可据此提示"信任状态"
        bound = self._bind_device(token)
        session = perform_handshake(
            self, host_check=self.engine.host_ok,
            extra_headers={"X-HS-Device-Bound": bound or "0"})
        if session is None:
            return
        self.close_connection = True
        link.attach_session(session, token, device_id=device_id,
                            conn_nonce=conn_nonce)

    def do_POST(self):
        if not self._client_ok():
            self._send_json({"error": "仅允许局域网访问"}, 403)
            return

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if not self._auth_gate("POST", path, query):
            return
        if path == "/api/pair":
            self._handle_pair()
            return

        if self._signed_path("POST", path) and self._signed_request():
            pass
        elif not self._pin_ok(query):
            self._send_json({"error": "需要访问码", "need_pin": True}, 401)
            return

        if path == "/api/text":
            self._handle_text()
            return
        if path == "/api/upload":
            self._handle_upload()
            return
        if path == "/api/upload_begin":
            self._handle_upload_begin()
            return
        if path == "/api/upload_chunk":
            self._handle_upload_chunk(query)
            return
        if path == "/api/upload_finish":
            self._handle_upload_finish()
            return
        if path == "/api/revoke":
            self._handle_revoke()
            return
        if path == "/api/message_delete":
            self._handle_message_delete()
            return
        if path == "/api/messages_clear":
            self._handle_messages_clear()
            return

        self._send_json({"error": "未找到"}, 404)

    def _read_json_body(self, limit=8192):
        length = self._read_body(limit)
        if length is None:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8", "ignore") or "{}")
        except Exception:
            return None

    def _resume_store(self):
        import hs_resume
        return hs_resume.ResumeStore(self.engine.save_dir)

    def _handle_upload_begin(self):
        self._bind_device()
        if not self._device_allowed("files"):
            self._send_json({"error": "该设备未获得文件传输权限",
                             "capability": "files"}, 403)
            return
        data = self._read_json_body()
        if not data:
            self._send_json({"error": "格式错误"}, 400)
            return
        try:
            size = int(data.get("size", 0) or 0)
        except Exception:
            size = 0
        ok, left = self.engine.reserve_upload(size)
        if not ok:
            self._send_json({"error": "上传总配额已满，剩余 %d 字节" % left}, 413)
            return
        try:
            info, err = self._resume_store().begin(
                data.get("name", ""), size, data.get("sha256", ""))
        except Exception as e:
            self.engine.release_upload(size)
            self._send_json({"error": str(e)}, 500)
            return
        if err:
            self.engine.release_upload(size)
            self._send_json({"error": err}, 400)
            return
        self.engine._resume_reserved[info["id"]] = size
        self._send_json(info)

    def _handle_upload_chunk(self, query):
        sid = (query.get("id") or [""])[0]
        try:
            offset = int((query.get("offset") or ["0"])[0])
        except Exception:
            offset = 0
        length = self._read_body(8 * 1024 * 1024)
        if length is None:
            self._send_json({"error": "分片为空或过大（单次上限 8MB）"}, 413)
            return
        try:
            data = self.rfile.read(length)
            info, err = self._resume_store().append(sid, offset, data)
        except Exception as e:
            self._send_json({"error": str(e)}, 500)
            return
        if err:
            self._send_json({"error": err, "offset": (info or {}).get("offset", 0)}, 409)
            return
        self._send_json(info)

    def _handle_upload_finish(self):
        data = self._read_json_body()
        if not data:
            self._send_json({"error": "格式错误"}, 400)
            return
        sid = str(data.get("id", "") or "")
        reserved = self.engine._resume_reserved.pop(sid, 0)
        try:
            info, err = self._resume_store().finish(
                sid, data.get("sha256", ""))
        except Exception as e:
            self.engine.release_upload(reserved)
            self._send_json({"error": str(e)}, 500)
            return
        if err:
            self.engine.release_upload(reserved)
            self._send_json({"error": err}, 400)
            return
        device, token = self._sender_identity()
        now = time.time()
        with self.engine._lock:
            self.engine.received_files.append({
                "name": info["name"], "size": info["size"],
                "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                "ts": now, "device": device, "path": info["path"],
                "sha256": info.get("sha256", ""),
            })
        if getattr(self.engine, "history", None) is not None:
            try:
                self.engine.history.add("file", "phone->pc", device,
                                        name=info["name"], size=info["size"],
                                        path=info["path"], when=now,
                                        sha256=info.get("sha256", ""))
            except Exception:
                pass
        link = getattr(self.engine, "link", None)
        # 不再把上传文件广播给其它手机：每台手机只看到自己与电脑的会话
        self.engine._notify()
        out = {"ok": True}
        out.update(info)
        self._send_json(out)

    def _handle_pair(self):
        """
        配对接口：
          v1: 6 位访问码换 token（限流 + 成功后立即换码）
          v2: grant_code 一次性兑换，或 二维码 token+code 验签后确认
        """
        link = getattr(self.engine, "link", None)
        if link is None:
            self._send_json({"ok": False, "error": "协同服务未启用"}, 503)
            return

        # 按 IP 限流，阻断 6 位码暴力枚举
        ip = self.client_address[0] if self.client_address else ""
        if (not hs_netguard.PAIR_LIMITER.allow(ip)
                or not hs_netguard.PAIR_GLOBAL_LIMITER.allow("__global__")):
            self._send_json({"ok": False, "error": "尝试过于频繁，请稍后再试"}, 429)
            return

        length = self._read_body(8192)
        if length is None:
            self._send_json({"ok": False, "error": "请求为空"}, 400)
            return
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8", errors="ignore") or "{}")
        except Exception:
            self._send_json({"ok": False, "error": "格式错误"}, 400)
            return

        device = str(data.get("device", "未知设备"))[:60]
        if int(data.get("v") or 0) == 2:
            grant_code = str(data.get("grant_code") or "").strip()
            if grant_code:
                # UDP CONNECT_ACCEPT 带来的一次性凭据：60s + 单用 + IP 绑定
                rec = link.pairing.redeem_grant_code(grant_code, device, ip)
            else:
                token = str(data.get("token") or "").strip()
                rec = None
                if token:
                    body_hex = hashlib.sha256(raw).hexdigest()
                    ok, _seq, _reason = link.pairing.sig_verifier.verify(
                        token, self.headers.get("X-HS-Sig"),
                        link.pairing.key_for_token(token), "POST", "/api/pair",
                        b"", body_sha256=body_hex)
                    if ok:
                        claimed = link.pairing.consume_pairing_code(
                            data.get("code", ""), device, ip)
                        if claimed and claimed.get("token") == token:
                            rec = claimed
            if not rec:
                hs_netguard.PAIR_LIMITER.note_failure(ip)
                hs_netguard.PAIR_GLOBAL_LIMITER.note_failure("__global__")
                self._send_json({"ok": False, "error": "配对凭据无效或已过期"}, 403)
                return
            hs_netguard.PAIR_LIMITER.note_success(ip)
            hs_netguard.PAIR_GLOBAL_LIMITER.note_success("__global__")
            self._send_json({
                "ok": True, "v": 2, "token": rec["token"],
                "key": rec["key"], "nonce": rec["nonce"],
                "udp_secret": rec["udp_secret"], "expires_at": rec["expires_at"],
            })
            return

        code = str(data.get("code", "")).strip()
        token = link.pair(code, device)
        if not token:
            # PairingManager 内部会在连续失败 5 次时自动换码
            hs_netguard.PAIR_LIMITER.note_failure(ip)
            hs_netguard.PAIR_GLOBAL_LIMITER.note_failure("__global__")
            self._send_json({"ok": False, "error": "访问码错误"}, 403)
            return
        hs_netguard.PAIR_LIMITER.note_success(ip)
        hs_netguard.PAIR_GLOBAL_LIMITER.note_success("__global__")
        self._send_json({"ok": True, "token": token})

    def _handle_message_delete(self):
        """删除单条会话消息（组合消息会连同附件一起删）。"""
        data = self._read_json_body(16384)
        if not data:
            self._send_json({"ok": False, "error": "格式错误"}, 400)
            return
        ok = self.engine.delete_message(data)
        device, _token = self._sender_identity()
        self._send_json({
            "ok": bool(ok),
            "items": self.engine.get_messages(limit=300, for_device=device or None),
        })

    def _handle_messages_clear(self):
        """清空会话记录（不删除共享目录里的文件本体）。"""
        self.engine.clear_messages()
        device, _token = self._sender_identity()
        self._send_json({
            "ok": True,
            "items": self.engine.get_messages(limit=300, for_device=device or None),
        })

    def _handle_revoke(self):
        """签名保护的吊销入口：撤销 token 并立即关闭该设备所有通道"""
        link = getattr(self.engine, "link", None)
        if link is None:
            self._send_json({"error": "协同服务未启用"}, 503)
            return
        token = self.headers.get("X-Transfer-Token", "") or ""
        if not token:
            self._send_json({"error": "缺少会话凭据"}, 401)
            return
        ok = bool(link.pairing.revoke(token))
        self._send_json({"ok": True, "revoked": ok})

    def _handle_text(self):
        """接收手机发来的文字"""
        self._bind_device()
        if not self._device_allowed("files"):
            self._send_json({"error": "该设备未获得文件与文字权限",
                             "capability": "files"}, 403)
            return
        length = self._read_body(MAX_TEXT_LEN)
        if length is None:
            self._send_json({"error": "内容为空或过大"}, 400)
            return
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8", errors="ignore") or "{}")
        except Exception:
            self._send_json({"error": "格式错误"}, 400)
            return

        text = str(data.get("text", "") or "").strip()
        if not text:
            self._send_json({"error": "内容为空"}, 400)
            return

        device, token = self._sender_identity()
        self.engine.record_received_text({
            "text": text,
            "time": datetime.now().strftime("%m-%d %H:%M:%S"),
            "ts": time.time(),
            "device": device,
            "group": str(data.get("group", "") or "").strip()[:64],
        })
        # 不再把一台手机的文字转发给其它手机：每台手机只看到自己的会话
        self.engine._notify()
        self._send_json({"ok": True})

    def _sender_identity(self):
        """从请求头 token / 设备摘要反查设备名；?token= 默认拒绝（仅 allow_legacy）"""
        token = self.headers.get("X-Transfer-Token", "") or ""
        if not token and getattr(self.engine, "allow_legacy", False):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            token = (query.get("token") or [""])[0]
        device = ""
        link = getattr(self.engine, "link", None)
        device_id = self._device_header()
        if link is not None and device_id:
            try:
                device = link.device_name(device_id) or ""
            except Exception:
                device = ""
        if not device and link is not None and token:
            try:
                device = link.pairing.device_of(token) or ""
            except Exception:
                device = ""
        return (device or "网页设备"), token

    def _handle_upload(self):
        """接收手机上传的文件（流式落盘）"""
        self._bind_device()
        if not self._device_allowed("files"):
            self._send_json({"error": "该设备未获得文件传输权限",
                             "capability": "files"}, 403)
            return
        ctype = self.headers.get("Content-Type", "") or ""
        if "multipart/form-data" not in ctype.lower():
            self._send_json({"error": "需要 multipart/form-data"}, 400)
            return

        m = re.search(r'boundary="?([^";]+)"?', ctype)
        if not m:
            self._send_json({"error": "缺少 boundary"}, 400)
            return
        boundary = m.group(1)

        length = self._read_body(MAX_UPLOAD_BYTES)
        if length is None:
            self._send_json({"error": "文件过大或请求体为空"}, 413)
            return

        try:
            os.makedirs(self.engine.save_dir, exist_ok=True)
        except Exception as e:
            self._send_json({"error": f"无法创建保存目录：{e}"}, 500)
            return
        # 上传前留出 512MB 余量，避免把系统盘写满
        if not hs_netguard.disk_ok(self.engine.save_dir, need_bytes=length):
            self._send_json({"error": "磁盘剩余空间不足，已停止接收"}, 507)
            return

        ok_quota, left = self.engine.reserve_upload(length)
        if not ok_quota:
            self._send_json({"error": "上传总配额已满，剩余 %d 字节" % left}, 413)
            return

        mp = _MultipartStream(self.rfile, boundary, length)
        device, token = self._sender_identity()
        saved = []
        written_paths = []
        group = ""
        pending_text = ""
        try:
            while True:
                try:
                    headers = mp.next_part()
                except Exception:
                    break
                if headers is None:
                    break
                disp = headers.get("content-disposition", "")
                field, filename = parse_content_disposition(disp)
                if not filename:
                    # 普通表单字段：group/text 用于「文字 + 附件」合并发送，
                    # 其余字段直接丢弃内容
                    if field in ("group", "text"):
                        buf = _FieldBuffer()
                        try:
                            mp.stream_to(buf)
                        except Exception:
                            break
                        raw = buf.getvalue()
                        if field == "group":
                            group = raw.decode("utf-8", errors="ignore").strip()[:64]
                        else:
                            pending_text = raw.decode(
                                "utf-8", errors="ignore").strip()[:MAX_TEXT_LEN]
                    else:
                        try:
                            mp.stream_to(io.BytesIO())
                        except Exception:
                            break
                    continue

                safe = safe_filename(filename)
                # 循环查重，避免同秒同名覆盖；不再用时间戳硬拼
                target = hs_netguard.unique_target(self.engine.save_dir, safe)
                safe = os.path.basename(target)
                written_paths.append(target)

                written = 0
                try:
                    with open(target, "wb") as f:
                        written = mp.stream_to(f)
                except Exception as e:
                    self._send_json({"error": f"写入失败：{e}"}, 500)
                    return

                if written <= 0:
                    # 空文件也保留（有些场景确实传空文件），但记录一下
                    pass

                now = time.time()
                with self.engine._lock:
                    self.engine.received_files.append({
                        "name": safe,
                        "size": written,
                        "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                        "ts": now,
                        "device": device,
                        "path": target,
                        "group": group,
                    })
                if getattr(self.engine, "history", None) is not None:
                    try:
                        self.engine.history.add("file", "phone->pc", device,
                                                name=safe, size=written, path=target,
                                                when=now, group=group)
                    except Exception:
                        pass
                # 其它手机也能实时看到这个文件（手机之间互发）
                link = getattr(self.engine, "link", None)
                if link is not None:
                    try:
                        link.push_file(safe, written, from_device=device,
                                       exclude_token=token)
                    except Exception:
                        pass
                saved.append({"name": safe, "size": written})

            # 文字与附件在同一个请求里：等文件全部落盘后再记文字，
            # 电脑端会话里就是一条合并消息，不会出现「只有文字、文件丢了」
            if pending_text and saved:
                self.engine.record_received_text({
                    "text": pending_text,
                    "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                    "ts": time.time(),
                    "device": device,
                    "group": group,
                })
        finally:
            # 中断/异常：清理未完成的落盘文件，避免写满磁盘
            if not saved or len(saved) < len(written_paths):
                for path in written_paths[len(saved):]:
                    try:
                        os.remove(path)
                    except Exception:
                        pass
            # 配额只用于限制同一时刻的占用：请求结束就归还。
            # 否则累计上传几个大文件后，之后所有上传都会报「配额已满」。
            self.engine.release_upload(length)

        self.engine._notify()
        self._send_json({"ok": True, "count": len(saved), "files": saved})
