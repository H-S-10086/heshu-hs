# -*- coding: utf-8 -*-
r"""
蓝牙 Classic 应急通道（Windows 服务端）

为什么需要它
------------
Wi-Fi 全断、路由器不可用、只有一根数据线或一个已配对的蓝牙时，
仍然要能把文字、剪贴板、小文件送出去。蓝牙 RFCOMM 是点对点字节流，
不依赖 IP 网络，也不经过任何服务器。

架构
----
  · 用 Winsock 的 AF_BTH + BTHPROTO_RFCOMM 监听一个 RFCOMM 通道
  · 用 WSASetServiceW 向 Windows 蓝牙栈发布 SDP 记录（服务 UUID 见 SERVICE_UUID）
  · Android 端用 createRfcommSocketToServiceRecord(SERVICE_UUID) 找到通道并连接
  · 连接建立后复用现有 WebSocket 协议与 link_service.attach_session，
    因此文字、剪贴板、通知、麦克风、设备列表都不需要另写一套

认证
----
每次 start() 生成一次性随机 token，放在电脑端二维码里：
    cmlink://bt?mac=...&token=...&name=...
Android 在 WebSocket 握手请求头 X-Transfer-Token 里带回该 token。
蓝牙链路本身由系统配对（SSP）加密，token 解决"已配对设备里谁能连"的问题。
token 只存在于本次进程，不落盘。

一级工程风险：Windows SDP 记录不是持久化的
------------------------------------------
WSASetServiceW 注册的记录只活在当前进程 + 当前蓝牙无线电生命周期内：
  · 程序退出 / 关闭蓝牙 / 拔插蓝牙适配器 / 切换无线电后，记录都会消失
  · Windows 不会像 Linux 的 sdptool 那样把它写进系统配置
  · 因此每次 start() 都必须重新 bind + 重新注册；运行中检测到无线电消失时
    只能停止并提示用户重新开启，不能假装通道还在
这和我们依赖的蓝牙运行时权限是同一级别的风险，必须显式处理与提示。

限制
----
  · Classic RFCOMM 实测约 100–300 KB/s（受协议代际、编码、干扰影响），
    适合文字/剪贴板/小文件，不适合投屏或大文件
  · 需要手机与电脑先在系统蓝牙里完成配对；未配对时 Android 无法建 RFCOMM
"""

import ctypes
import hmac
import secrets
import threading
import time
import urllib.parse
import uuid
from ctypes import wintypes

from ws_server import WebSocketSession, compute_accept
import hs_crypto

# 与 Android 端 BtClient 保持一致的 128 位服务 UUID
SERVICE_UUID = "7d8f3a2e-6b1c-4f5a-9e0d-2c4b6a8f1e37"
SERVICE_NAME = "合枢 HS 蓝牙通道"

AF_BTH = 32
BTHPROTO_RFCOMM = 3
SOCK_STREAM = 1
BT_PORT_ANY = 0xFFFFFFFF      # ws2bth.h：0 是“不分配”，必须用 -1 才让系统选通道
NS_BTH = 16
RNRSERVICE_REGISTER = 0
RNRSERVICE_DELETE = 2
SOCKET_ERROR = -1
INVALID_SOCKET = 0xFFFFFFFFFFFFFFFF

_ws2 = ctypes.windll.ws2_32

# ==================== Winsock 结构 ====================


class WSADATA(ctypes.Structure):
    _fields_ = [
        ("wVersion", wintypes.WORD), ("wHighVersion", wintypes.WORD),
        ("szDescription", ctypes.c_char * 257),
        ("szSystemStatus", ctypes.c_char * 129),
        ("iMaxSockets", ctypes.c_ushort), ("iMaxUdpDg", ctypes.c_ushort),
        ("lpVendorInfo", ctypes.c_char_p),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8),
    ]


class SOCKADDR_BTH(ctypes.Structure):
    """ws2bth.h 里是 pack(1)，总长 30 字节"""
    _pack_ = 1
    _fields_ = [
        ("addressFamily", ctypes.c_ushort),
        ("btAddr", ctypes.c_ulonglong),
        ("serviceClassId", GUID),
        ("port", ctypes.c_ulong),
    ]


class SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p),
                ("iSockaddrLength", ctypes.c_int)]


class CSADDR_INFO(ctypes.Structure):
    _fields_ = [
        ("LocalAddr", SOCKET_ADDRESS), ("RemoteAddr", SOCKET_ADDRESS),
        ("iSocketType", ctypes.c_int), ("iProtocol", ctypes.c_int),
    ]


class BLOB(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong),
                ("pBlobData", ctypes.POINTER(ctypes.c_ubyte))]


class BTH_SET_SERVICE(ctypes.Structure):
    """ws2bth.h：WSASetService 的 lpBlob 必须指向这个头 + 原始 SDP 记录"""
    _fields_ = [
        ("pSdpVersion", ctypes.POINTER(ctypes.c_ulong)),
        ("pRecordHandle", ctypes.POINTER(ctypes.c_void_p)),
        ("fCodService", ctypes.c_ulong),
        ("Reserved", ctypes.c_ulong * 5),
        ("ulRecordLength", ctypes.c_ulong),
        ("pRecord", ctypes.c_ubyte * 1),
    ]


BTH_SDP_VERSION = 1
_SDP_RECORD_OFFSET = BTH_SET_SERVICE.pRecord.offset


class WSAQUERYSETW(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("lpszServiceInstanceName", ctypes.c_wchar_p),
        ("lpServiceClassId", ctypes.POINTER(GUID)),
        ("lpVersion", ctypes.c_void_p),
        ("lpszComment", ctypes.c_wchar_p),
        ("dwNameSpace", ctypes.c_ulong),
        ("lpNSProviderId", ctypes.POINTER(GUID)),
        ("lpszContext", ctypes.c_wchar_p),
        ("dwNumberOfProtocols", ctypes.c_ulong),
        ("lpafpProtocols", ctypes.c_void_p),
        ("lpszQueryString", ctypes.c_wchar_p),
        ("dwNumberOfCsAddrs", ctypes.c_ulong),
        ("lpcsaBuffer", ctypes.POINTER(CSADDR_INFO)),
        ("dwOutputFlags", ctypes.c_ulong),
        ("lpBlob", ctypes.POINTER(BLOB)),
    ]


class TIMEVAL(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_long)]


class FD_SET(ctypes.Structure):
    _fields_ = [("fd_count", ctypes.c_uint),
                ("fd_array", ctypes.c_uint64 * 64)]


# ==================== Winsock 绑定 ====================

_ws2.WSAStartup.argtypes = [wintypes.WORD, ctypes.POINTER(WSADATA)]
_ws2.WSAStartup.restype = ctypes.c_int
_ws2.WSACleanup.restype = ctypes.c_int
_ws2.WSAGetLastError.restype = ctypes.c_int
_ws2.WSASocketW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_void_p, ctypes.c_uint, ctypes.c_ulong]
_ws2.WSASocketW.restype = ctypes.c_uint64
_ws2.bind.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
_ws2.bind.restype = ctypes.c_int
_ws2.getsockname.argtypes = [ctypes.c_uint64, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_int)]
_ws2.getsockname.restype = ctypes.c_int
_ws2.listen.argtypes = [ctypes.c_uint64, ctypes.c_int]
_ws2.listen.restype = ctypes.c_int
_ws2.accept.argtypes = [ctypes.c_uint64, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_int)]
_ws2.accept.restype = ctypes.c_uint64
_ws2.closesocket.argtypes = [ctypes.c_uint64]
_ws2.closesocket.restype = ctypes.c_int
_ws2.shutdown.argtypes = [ctypes.c_uint64, ctypes.c_int]
_ws2.shutdown.restype = ctypes.c_int
_ws2.send.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int,
                      ctypes.c_int]
_ws2.send.restype = ctypes.c_int
_ws2.recv.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int,
                      ctypes.c_int]
_ws2.recv.restype = ctypes.c_int
_ws2.select.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.POINTER(TIMEVAL)]
_ws2.select.restype = ctypes.c_int
_ws2.WSASetServiceW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong]
_ws2.WSASetServiceW.restype = ctypes.c_int

_wsa_started = False
_wsa_lock = threading.Lock()


def _init_wsa():
    global _wsa_started
    with _wsa_lock:
        if _wsa_started:
            return
        data = WSADATA()
        rc = _ws2.WSAStartup(0x0202, ctypes.byref(data))
        if rc != 0:
            raise OSError("WSAStartup 失败：错误码 %d" % rc)
        _wsa_started = True


_BT_ERRORS = {
    10047: "当前蓝牙协议栈不支持 RFCOMM",
    10048: "蓝牙端口已被占用，请关闭其它蓝牙串口服务",
    10049: "蓝牙地址无效",
    10050: "蓝牙未开启或适配器不可用，请在 Windows 设置中打开蓝牙",
    10060: "蓝牙连接超时",
    10061: "蓝牙连接被拒绝（可能未配对）",
}


def _err_text(code):
    return _BT_ERRORS.get(code) or ("蓝牙错误码 %d" % code)


def format_bt_addr(value):
    """把 BTH_ADDR（小端 48 位）格式化成 AA:BB:CC:DD:EE:FF"""
    try:
        raw = int(value).to_bytes(8, "little")[:6]
        return ":".join("%02X" % b for b in reversed(raw))
    except Exception:
        return ""


def guid_from_uuid(text):
    u = uuid.UUID(str(text))
    g = GUID()
    g.Data1 = u.time_low
    g.Data2 = u.time_mid
    g.Data3 = u.time_hi_version
    for i, b in enumerate(u.bytes[8:]):
        g.Data4[i] = b
    return g


# ==================== SDP 记录编码 ====================

def _seq(payload):
    n = len(payload)
    if n < 0x100:
        return bytes([0x35, n]) + payload
    if n < 0x10000:
        return bytes([0x36, n >> 8, n & 0xFF]) + payload
    return bytes([0x37]) + n.to_bytes(4, "big") + payload


def _u8(v):
    return bytes([0x08, v & 0xFF])


def _u16(v):
    return bytes([0x09]) + int(v).to_bytes(2, "big")


def _u32(v):
    return bytes([0x0A]) + int(v).to_bytes(4, "big")


def _uuid16(v):
    return bytes([0x19]) + int(v).to_bytes(2, "big")


def _uuid128(text):
    return bytes([0x1C]) + uuid.UUID(str(text)).bytes


def _text(s):
    raw = str(s).encode("utf-8")
    if len(raw) < 0x100:
        return bytes([0x25, len(raw)]) + raw
    return bytes([0x26]) + len(raw).to_bytes(2, "big") + raw


def build_sdp_record(channel, name=SERVICE_NAME):
    """
    构造一个最小但完整的 SPP 风格 SDP 记录。

    包含：ServiceRecordHandle / ServiceClassIDList / ProtocolDescriptorList /
    BrowseGroupList / LanguageBaseAttributeIDList / BluetoothProfileDescriptorList /
    ServiceName。channel 会写进 RFCOMM 协议描述符，必须与真实监听通道一致。
    """
    # 与微软示例一致：ServiceRecordHandle 交给蓝牙栈分配，不写进记录；
    # 服务类只放自定义 UUID，避免被 Windows 当作普通串口而自动建 COM 口。
    service_classes = _seq(_uuid128(SERVICE_UUID))
    protocols = _seq(
        _seq(_uuid16(0x0100)) +
        _seq(_uuid16(0x0003) + _u8(int(channel)))
    )
    browse = _seq(_uuid16(0x1002))
    lang = _seq(_u16(0x656E) + _u16(0x006A) + _u16(0x0100))
    attrs = (
        _u16(0x0001) + service_classes +
        _u16(0x0004) + protocols +
        _u16(0x0005) + browse +
        _u16(0x0006) + lang +
        _u16(0x0100) + _text(name)
    )
    return _seq(attrs)


# ==================== 底层句柄封装 ====================

def _wait_readable(sock, timeout):
    fdset = FD_SET()
    fdset.fd_count = 1
    fdset.fd_array[0] = int(sock)
    tv = TIMEVAL(int(timeout), int((timeout % 1) * 1000000))
    try:
        rc = _ws2.select(0, ctypes.byref(fdset), None, None, ctypes.byref(tv))
    except Exception:
        return False
    return rc > 0


def _set_socket_timeout(sock, seconds=15.0):
    """给 RFCOMM 客户端设置收发超时，防止慢/死客户端永久占用线程"""
    SOL_SOCKET = 0xFFFF
    SO_RCVTIMEO = 0x1006
    SO_SNDTIMEO = 0x1005
    tv = TIMEVAL(int(seconds), int((seconds % 1) * 1000000))
    for opt in (SO_RCVTIMEO, SO_SNDTIMEO):
        try:
            _ws2.setsockopt(ctypes.c_uint64(sock), SOL_SOCKET, opt,
                            ctypes.byref(tv), ctypes.sizeof(tv))
        except Exception:
            pass


def _recv_some(sock, n=4096):
    buf = ctypes.create_string_buffer(n)
    rc = _ws2.recv(ctypes.c_uint64(sock), ctypes.cast(buf, ctypes.c_void_p),
                   n, 0)
    if rc <= 0:
        return b""
    return buf.raw[:rc]


def _send_all(sock, data):
    if not data:
        return True
    total = 0
    while total < len(data):
        chunk = data[total:total + 16384]
        buf = ctypes.create_string_buffer(chunk, len(chunk))
        rc = _ws2.send(ctypes.c_uint64(sock), ctypes.cast(buf, ctypes.c_void_p),
                       len(chunk), 0)
        if rc == SOCKET_ERROR or rc <= 0:
            return False
        total += rc
    return True


class BthSocket:
    """把 Winsock SOCKET 包装成 WebSocketSession 需要的 socket 形状"""

    def __init__(self, handle):
        self.handle = int(handle)
        self.closed = False

    def sendall(self, data):
        if self.closed:
            raise OSError("蓝牙连接已关闭")
        if not _send_all(self.handle, data):
            self.closed = True
            raise OSError("蓝牙发送失败")

    def shutdown(self, how):
        try:
            _ws2.shutdown(ctypes.c_uint64(self.handle), int(how))
        except Exception:
            pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            _ws2.shutdown(ctypes.c_uint64(self.handle), 2)
        except Exception:
            pass
        try:
            _ws2.closesocket(ctypes.c_uint64(self.handle))
        except Exception:
            pass


class BthReader:
    """WebSocketSession 只用到 read(n)，这里按字节流补齐"""

    def __init__(self, handle):
        self.handle = int(handle)
        self.closed = False

    def read(self, n=-1):
        if n is None or n < 0:
            n = 65536
        if self.closed:
            return b""
        out = bytearray()
        while len(out) < n:
            chunk = _recv_some(self.handle, n - len(out))
            if not chunk:
                self.closed = True
                break
            out += chunk
        return bytes(out)


def _read_http_headers(handle, timeout=10.0):
    """读取 HTTP 升级请求头，返回 (method, path, headers) 或 None"""
    buf = b""
    end = time.time() + timeout
    while b"\r\n\r\n" not in buf:
        if time.time() > end:
            return None
        if not _wait_readable(handle, 0.5):
            continue
        chunk = _recv_some(handle, 4096)
        if not chunk:
            return None
        buf += chunk
        if len(buf) > 16384:
            return None
    try:
        head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        lines = head.split("\r\n")
        parts = lines[0].split()
        if len(parts) < 2:
            return None
        headers = {}
        for line in lines[1:]:
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        return parts[0], parts[1], headers
    except Exception:
        return None


# ==================== 服务 ====================

class BluetoothLink:
    """PC 端蓝牙 RFCOMM 服务"""

    def __init__(self, service):
        self.service = service
        self._lock = threading.Lock()
        self._running = False
        self._thread = None
        self._listen = None
        self._channel = 0
        self._address = ""
        self._token = ""
        self.pairing = None       # v2 配对记录（token/key/nonce/udp_secret，长期有效）
        self._error = ""
        self._clients = set()
        self._started_at = 0.0
        self._accepted = 0
        # 以下引用必须一直持有，否则 WSASetService 注册的指针会悬空
        self._sdp_qs = None
        self._sdp_blob = None
        self._sdp_buf = None
        self._sdp_version = None
        self._sdp_handle = None

    # ---------- 启停 ----------

    def start(self):
        with self._lock:
            if self._running:
                return False, "蓝牙应急通道已在运行"
            try:
                _init_wsa()
                handle = self._open_socket()
                # 一拿到句柄就挂到 self._listen：后续 bind / SDP 失败时
                # _cleanup_locked 才能把它关掉，避免句柄泄漏。
                self._listen = handle
                local = self._bind_and_listen(handle)
                channel = int(local.port)
                address = format_bt_addr(local.btAddr) or self._radio_address()
                if not address:
                    raise RuntimeError("未能读取本机蓝牙地址，请确认蓝牙已打开")
                record = build_sdp_record(channel, SERVICE_NAME)
                self._register_sdp(record)
                self._channel = channel
                self._address = address
                self._token = secrets.token_urlsafe(24)
                self.pairing = None
                try:
                    rec = self.service.issue_pairing_v2(
                        device="蓝牙设备", ip="bt", name="蓝牙")
                    self.pairing = rec
                    self._token = rec["token"]   # v2 token 为 b64url 32 字节
                except Exception:
                    pass
                self._error = ""
                self._started_at = time.time()
                self._running = True
                self._thread = threading.Thread(
                    target=self._accept_loop, name="hs-bt-accept", daemon=True)
                self._thread.start()
                return True, "蓝牙应急通道已开启（%s，通道 %d）" % (address, channel)
            except Exception as e:
                self._error = str(e)
                self._cleanup_locked()
                return False, "蓝牙通道启动失败：%s" % e

    def stop(self):
        with self._lock:
            if not self._running and self._listen is None:
                return False, "蓝牙应急通道未运行"
            self._running = False
            listen = self._listen
            self._listen = None
            self._unregister_sdp()
            if listen is not None:
                try:
                    _ws2.shutdown(ctypes.c_uint64(listen), 2)
                except Exception:
                    pass
                try:
                    _ws2.closesocket(ctypes.c_uint64(listen))
                except Exception:
                    pass
            self._token = ""
            self.pairing = None
            self._clients.clear()
            thread = self._thread
            self._thread = None
            if thread is not None:
                thread.join(timeout=2.0)
            return True, "蓝牙应急通道已关闭"

    def is_running(self):
        return self._running

    def status(self):
        return {
            "running": self._running,
            "address": self._address,
            "channel": self._channel,
            "clients": len(self._clients),
            "accepted": self._accepted,
            "error": self._error,
            "note": ("Windows 的蓝牙 SDP 记录只存在于本次进程；关闭蓝牙或重启程序后需重新开启。"
                     if self._running else self._error),
        }

    def pair_info(self):
        """生成二维码所需的完整信息；未运行时返回 None"""
        if not self._running or not self._address:
            return None
        pc_name = getattr(self.service, "pc_name", "") or "电脑"
        rec = self.pairing or {}
        out = {
            "mac": self._address,
            "token": self._token,
            "name": pc_name,
            "uuid": SERVICE_UUID,
            "channel": self._channel,
            "v": 2 if rec else 1,
        }
        if rec:
            out.update({
                "key": rec.get("key", ""),
                "nonce": rec.get("nonce", ""),
                "udp_secret": rec.get("udp_secret", ""),
                "expires_at": rec.get("expires_at", 0),
            })
        return out

    def revoke_all(self):
        """revoke_all 时立即失效 BT token 并关闭所有 RFCOMM 客户端"""
        with self._lock:
            self._token = ""
            self.pairing = None
            clients = list(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                _ws2.shutdown(ctypes.c_uint64(client), 2)
            except Exception:
                pass
            try:
                _ws2.closesocket(ctypes.c_uint64(client))
            except Exception:
                pass
        return True

    # ---------- 套接字 ----------

    @staticmethod
    def _open_socket():
        handle = _ws2.WSASocketW(AF_BTH, SOCK_STREAM, BTHPROTO_RFCOMM,
                                 None, 0, 0)
        if handle == INVALID_SOCKET:
            raise RuntimeError(_err_text(_ws2.WSAGetLastError()))
        return handle

    @staticmethod
    def _bind_and_listen(handle):
        sa = SOCKADDR_BTH()
        sa.addressFamily = AF_BTH
        sa.btAddr = 0
        sa.port = BT_PORT_ANY
        if _ws2.bind(ctypes.c_uint64(handle), ctypes.byref(sa),
                     ctypes.sizeof(sa)) != 0:
            raise RuntimeError(_err_text(_ws2.WSAGetLastError()))
        local = SOCKADDR_BTH()
        ln = ctypes.c_int(ctypes.sizeof(local))
        if _ws2.getsockname(ctypes.c_uint64(handle), ctypes.byref(local),
                            ctypes.byref(ln)) != 0:
            raise RuntimeError(_err_text(_ws2.WSAGetLastError()))
        if not int(local.port):
            raise RuntimeError("未能分配蓝牙 RFCOMM 通道")
        if _ws2.listen(ctypes.c_uint64(handle), 2) != 0:
            raise RuntimeError(_err_text(_ws2.WSAGetLastError()))
        return local

    @staticmethod
    def _radio_address():
        """getsockname 没给出地址时，回退到 BluetoothGetRadioInfo"""
        try:
            bth = ctypes.WinDLL("bthprops.cpl")
        except Exception:
            return ""

        class BTH_ADDR(ctypes.Union):
            _fields_ = [("ullLong", ctypes.c_ulonglong),
                        ("rgBytes", ctypes.c_ubyte * 6)]

        class RADIO_INFO(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_ulong),
                ("address", BTH_ADDR),
                ("szName", ctypes.c_wchar * 248),
                ("ulClassofDevice", ctypes.c_ulong),
                ("lmpSubversion", ctypes.c_ushort),
                ("manufacturer", ctypes.c_ushort),
            ]

        try:
            bth.BluetoothFindFirstRadio.argtypes = [ctypes.c_void_p,
                                                    ctypes.POINTER(ctypes.c_void_p)]
            bth.BluetoothFindFirstRadio.restype = ctypes.c_void_p
            bth.BluetoothGetRadioInfo.argtypes = [ctypes.c_void_p,
                                                  ctypes.POINTER(RADIO_INFO)]
            bth.BluetoothGetRadioInfo.restype = ctypes.c_ulong
            bth.BluetoothFindRadioClose.argtypes = [ctypes.c_void_p]
            h = ctypes.c_void_p()
            find = bth.BluetoothFindFirstRadio(None, ctypes.byref(h))
            if not find or not h.value:
                return ""
            info = RADIO_INFO()
            info.dwSize = ctypes.sizeof(info)
            rc = bth.BluetoothGetRadioInfo(h, ctypes.byref(info))
            try:
                bth.BluetoothFindRadioClose(find)
            except Exception:
                pass
            if rc != 0:
                return ""
            return format_bt_addr(int(info.address.ullLong))
        except Exception:
            return ""

    # ---------- SDP ----------

    def _register_sdp(self, record):
        """
        按 ws2bth.h 的要求组装 BTH_SET_SERVICE + 原始 SDP 记录，
        再交给 WSASetService。直接把裸 SDP 放进 BLOB 是无效的。
        """
        version = ctypes.c_ulong(BTH_SDP_VERSION)
        record_handle = ctypes.c_void_p(0)
        total = _SDP_RECORD_OFFSET + len(record)
        buf = ctypes.create_string_buffer(total)
        bth = ctypes.cast(buf, ctypes.POINTER(BTH_SET_SERVICE)).contents
        bth.pSdpVersion = ctypes.pointer(version)
        bth.pRecordHandle = ctypes.pointer(record_handle)
        bth.fCodService = 0
        bth.ulRecordLength = len(record)
        ctypes.memmove(ctypes.byref(buf, _SDP_RECORD_OFFSET),
                       record, len(record))
        blob = BLOB(total,
                    ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        qs = WSAQUERYSETW()
        qs.dwSize = ctypes.sizeof(WSAQUERYSETW)
        qs.dwNameSpace = NS_BTH
        qs.lpBlob = ctypes.pointer(blob)

        rc = _ws2.WSASetServiceW(ctypes.byref(qs), RNRSERVICE_REGISTER, 0)
        if rc != 0:
            err = _ws2.WSAGetLastError()
            raise RuntimeError("蓝牙 SDP 注册失败（%s）" % _err_text(err))

        self._sdp_qs = qs
        self._sdp_blob = blob
        self._sdp_buf = buf
        self._sdp_version = version
        self._sdp_handle = record_handle

    def _unregister_sdp(self):
        qs = self._sdp_qs
        if qs is None:
            return
        try:
            _ws2.WSASetServiceW(ctypes.byref(qs), RNRSERVICE_DELETE, 0)
        except Exception:
            pass
        self._sdp_qs = None
        self._sdp_blob = None
        self._sdp_buf = None
        self._sdp_version = None
        self._sdp_handle = None

    # ---------- 接入 ----------

    def _accept_loop(self):
        while True:
            with self._lock:
                if not self._running:
                    return
                listen = self._listen
            if listen is None:
                return
            if not _wait_readable(listen, 1.0):
                continue
            addr_buf = (ctypes.c_ubyte * 64)()
            addr_len = ctypes.c_int(64)
            client = _ws2.accept(ctypes.c_uint64(listen),
                                 ctypes.byref(addr_buf),
                                 ctypes.byref(addr_len))
            if client == INVALID_SOCKET:
                code = _ws2.WSAGetLastError()
                with self._lock:
                    if not self._running:
                        return
                    if code in (10050, 10038, 10022):
                        self._error = (
                            "蓝牙已关闭或适配器被移除；Windows 不会保留 SDP 记录，"
                            "请重新开启蓝牙通道")
                        self._cleanup_locked()
                        return
                continue
            remote = "蓝牙设备"
            try:
                if addr_len.value >= ctypes.sizeof(SOCKADDR_BTH):
                    remote_sa = ctypes.cast(
                        addr_buf, ctypes.POINTER(SOCKADDR_BTH)).contents
                    remote = format_bt_addr(remote_sa.btAddr) or remote
            except Exception:
                pass
            with self._lock:
                if len(self._clients) >= 3:
                    try:
                        _ws2.closesocket(ctypes.c_uint64(client))
                    except Exception:
                        pass
                    continue
                self._clients.add(client)
                self._accepted += 1
            thread = threading.Thread(
                target=self._handle_client, args=(client, remote),
                name="hs-bt-client", daemon=True)
            thread.start()

    def _handle_client(self, client, remote):
        session = None
        _set_socket_timeout(client, 15.0)
        try:
            parsed = _read_http_headers(client, timeout=10.0)
            if parsed is None:
                _send_all(client, b"HTTP/1.1 400 Bad Request\r\n"
                                  b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            method, path, headers = parsed
            token = headers.get("x-transfer-token", "")
            if not token or not hmac.compare_digest(token, self._token):
                _send_all(client, b"HTTP/1.1 403 Forbidden\r\n"
                                  b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if self.pairing and time.time() > float(
                    self.pairing.get("expires_at") or 0):
                _send_all(client, b"HTTP/1.1 403 Forbidden\r\n"
                                  b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            key = headers.get("sec-websocket-key", "")
            if not key:
                _send_all(client, b"HTTP/1.1 400 Bad Request\r\n"
                                  b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            # 每连接随机数必须在 101 之前校验；缺失/非法直接拒绝，避免钥匙流复用。
            conn_nonce = b""
            raw_conn_nonce = (headers.get("x-hs-conn-nonce") or "").strip()
            if raw_conn_nonce:
                try:
                    conn_nonce = hs_crypto.b64url_decode(raw_conn_nonce)
                except Exception:
                    _send_all(client, b"HTTP/1.1 400 Bad Request\r\n"
                                      b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                    return
                if len(conn_nonce) != 16:
                    _send_all(client, b"HTTP/1.1 400 Bad Request\r\n"
                                      b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                    return
            if not conn_nonce:
                _send_all(client, b"HTTP/1.1 426 Upgrade Required\r\n"
                                  b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            accept = compute_accept(key)
            response = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: %s\r\n\r\n" % accept
            ).encode("latin-1")
            if not _send_all(client, response):
                return
            device = urllib.parse.unquote_plus(
                headers.get("x-device-name-enc", "")) or ("蓝牙 " + remote)
            session = WebSocketSession(BthSocket(client), BthReader(client),
                                       client_addr=(remote, 0))
            session.meta["transport"] = "bt"
            self.service.attach_session(session, token="", device=device,
                                        transport="bt",
                                        conn_nonce=conn_nonce)
        except Exception:
            pass
        finally:
            with self._lock:
                self._clients.discard(client)
            if session is not None:
                # session.close 会通过 BthSocket 关闭句柄，不能再关一次
                try:
                    session.close(1001, "bt closed")
                except Exception:
                    pass
            else:
                try:
                    _ws2.shutdown(ctypes.c_uint64(client), 2)
                except Exception:
                    pass
                try:
                    _ws2.closesocket(ctypes.c_uint64(client))
                except Exception:
                    pass

    def _cleanup_locked(self):
        self._running = False
        listen = self._listen
        self._listen = None
        self._unregister_sdp()
        if listen is not None:
            try:
                _ws2.closesocket(ctypes.c_uint64(listen))
            except Exception:
                pass
        self._token = ""
