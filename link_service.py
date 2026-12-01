# -*- coding: utf-8 -*-
r"""
跨设备协同服务（PC 端）

在已有的 HTTP 文件传输之上，补齐"真正协同"需要的三件事：

  1. UDP 局域网自动发现 —— 手机不用手输 IP，广播一下就能找到电脑
  2. 配对机制            —— 首次连接输入 6 位访问码，之后用 token 免输
  3. WebSocket 实时通道  —— 剪贴板双向同步、手机通知转发

图省事的对比
------------
浏览器方案只能"打开网页手动传文件"，而 App + WebSocket 才能做到：
手机上复制一段话，电脑上直接 Ctrl+V；手机来消息，电脑弹通知。

Windows 剪贴板
--------------
用 ctypes 调 user32 的剪贴板 API（OpenClipboard / GetClipboardData）。
必须显式声明 argtypes/restype，否则 64 位下句柄会被截断（这个坑之前踩过）。
"""

import os
import re
import json
import time
import uuid
import socket
import base64
import ctypes
import secrets
import threading
from datetime import datetime
from ctypes import wintypes

import hs_atomic
import hs_crypto
import hs_dpapi
import hs_netguard
from ws_server import WebSocketHub, WebSocketSession, OP_TEXT, OP_BINARY

# ==================== 协议常量 ====================

DISCOVERY_PORT = 47777
# UDP 发现魔数沿用旧值，仅为兼容既有客户端；新代码不应再依赖字符串里的品牌含义。
MAGIC_DISCOVER = "CMLINK_DISCOVER"
MAGIC_OFFER = "CMLINK_OFFER"
MAGIC_ANNOUNCE = "CMLINK_ANNOUNCE"
MAGIC_CONNECT_REQ = "CMLINK_CONNECT_REQ"
MAGIC_CONNECT_ACCEPT = "CMLINK_CONNECT_ACCEPT"
MAGIC_CONNECT_DENY = "CMLINK_CONNECT_DENY"
MAGIC_CONNECT_TOKEN = "CMLINK_CONNECT_TOKEN"
LINK_PROTOCOL_VERSION = 2

# 手机广播的有效期：超过这个时间没收到新广播就当作离线
PHONE_TTL = 12.0
# 连接请求等待对方确认的时长
CONNECT_REQ_TTL = 60.0
# token 有效期：长期有效，直到用户在「设备信任」页移除/吊销。
# 不再 8 小时过期，避免每次更新或隔天使用都要重新扫码。
TOKEN_TTL_SECONDS = 3650 * 86400
# 一次性 grant_code：60 秒有效、只能用一次
GRANT_TTL_SECONDS = 60

# 剪贴板轮询间隔（毫秒）。太快费 CPU，太慢手感差，500ms 比较平衡。
CLIPBOARD_POLL_MS = 500


# ==================== Windows 剪贴板 ====================

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

# 必须声明类型：默认 c_int 会把 64 位句柄截断成 32 位
_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]


def get_clipboard_text():
    """读取 Windows 剪贴板文本，失败返回 None"""
    if not _user32.OpenClipboard(None):
        return None
    try:
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        _user32.CloseClipboard()


def set_clipboard_text(text):
    """写入 Windows 剪贴板，成功返回 True"""
    if text is None:
        return False
    data = str(text)
    try:
        # 关键：缓冲区大小必须按 UTF-16LE 的**字节数**算，不能按 Python 字符数算。
        # Python 的 len() 数的是码点，而 emoji 等在 UTF-16 里占两个码元（代理对），
        # 按 len()*2 开缓冲区会把内容截断（实测 "内容🎉" 变成 "内容\ud83c"）。
        raw = data.encode("utf-16-le", errors="surrogatepass") + b"\x00\x00"
        buf_size = len(raw)
        if not _user32.OpenClipboard(None):
            return False
        try:
            if not _user32.EmptyClipboard():
                return False
            h = _kernel32.GlobalAlloc(GMEM_MOVEABLE, buf_size)
            if not h:
                return False
            ptr = _kernel32.GlobalLock(h)
            if not ptr:
                _kernel32.GlobalFree(h)
                return False
            try:
                ctypes.memmove(ptr, raw, buf_size)
            finally:
                _kernel32.GlobalUnlock(h)
            if not _user32.SetClipboardData(CF_UNICODETEXT, h):
                _kernel32.GlobalFree(h)
                return False
            return True
        finally:
            _user32.CloseClipboard()
    except Exception:
        return False


# ==================== UDP 发现服务 ====================

class DiscoveryResponder:
    """
    监听 UDP 广播，收到手机的发现请求后单播回复本机信息。

    为什么用广播：手机不知道电脑 IP，但知道"局域网里喊一嗓子"。
    """

    def __init__(self, get_info, port=DISCOVERY_PORT, udp_secret=b""):
        """
        get_info: 无参函数，返回 dict（要回复给手机的内容）
        udp_secret: v2 UDP HMAC 密钥；非空时所有发出的消息带 v/mac
        """
        self.get_info = get_info
        self.port = port
        if isinstance(udp_secret, str):
            udp_secret = hs_crypto.b64url_decode(udp_secret)
        self.udp_secret = bytes(udp_secret or b"")
        self._sock = None
        self._thread = None
        self._running = False
        # 扩展协议处理器：handler(msg, addr) -> True 表示已处理
        self._handler = None

    def set_handler(self, handler):
        """接管 DISCOVER 之外的扩展消息（手机广播 / 连接请求等）"""
        self._handler = handler

    def start(self):
        if self._running:
            return False, "发现服务已在运行"
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # Windows 下要允许端口复用，否则多实例会冲突
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except Exception:
                pass
            sock.bind(("0.0.0.0", self.port))
            sock.settimeout(1.0)
        except OSError as e:
            return False, f"UDP {self.port} 端口绑定失败：{e}"

        self._sock = sock
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True, f"设备发现已开启（UDP {self.port}）"

    def _loop(self):
        while self._running:
            try:
                data, addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                msg = json.loads(data.decode("utf-8", errors="ignore"))
            except Exception:
                continue
            if self._handler is not None:
                try:
                    if self._handler(msg, addr):
                        continue
                except Exception:
                    pass
            if msg.get("magic") != MAGIC_DISCOVER:
                continue
            try:
                reply = self.get_info()
                reply["magic"] = MAGIC_OFFER
                reply["v"] = LINK_PROTOCOL_VERSION
                if self.udp_secret:
                    reply = hs_crypto.udp_sign(reply, self.udp_secret)
                payload = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                self._sock.sendto(payload, addr)
            except Exception:
                continue

    def send(self, payload, addr, sign=True):
        """从发现端口发送一条 JSON（保持源端口 47777，手机才能直接回包）"""
        sock = self._sock
        if sock is None:
            return False
        try:
            if sign and self.udp_secret:
                payload = hs_crypto.udp_sign(payload, self.udp_secret)
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            sock.sendto(data, addr)
            return True
        except Exception:
            return False

    def stop(self):
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        return True, "设备发现已停止"

    def is_running(self):
        return self._running


# ==================== 配对管理 ====================

_STATE_MAGIC = b"HSP1"   # DPAPI 加密的配对状态文件前缀


def _app_state_dir():
    """本机状态目录：%LOCALAPPDATA%\\HeShuHS（与其它配置/历史一致）"""
    try:
        import hs_config
        return hs_config.state_dir()
    except Exception:
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            local = os.path.join(
                os.environ.get("USERPROFILE") or os.path.expanduser("~"),
                "AppData", "Local")
        return os.path.join(local, "HeShuHS")


def _legacy_state_file(name):
    """旧品牌目录（仅用于一次性迁移读取，不再写入）"""
    return os.path.join(
        os.environ.get("USERPROFILE", os.environ.get("TEMP", ".")),
        "CleanMasterBackup", name)


class PairingManager:
    """
    管理访问码与 token。

    流程：PC 界面显示 6 位随机码 → 用户在手机输入 → 手机换来一个长期 token。
    之后手机每次连接只带 token，不再需要输码。
    """

    def __init__(self, state_file=None, allow_legacy=None):
        self._lock = threading.RLock()
        self.code = self._new_code()
        self._code_born = time.time()   # 仅用于统计；配对码固定，不再轮换
        self._fails = 0                 # 连续失败次数（仅用于限流提示）
        self.tokens = {}          # token -> {"device":..., "paired_at":..., ...}
        self.v2 = {}              # token -> 完整 v2 配对记录（含 key/nonce/code）
        self.grants = {}          # grant_code -> {"ts":..., "device":...}
        self._on_revoke = None    # 吊销回调：由 LinkService 装填，用于即时断连
        self.allow_legacy = (hs_netguard.allow_legacy() if allow_legacy is None
                             else bool(allow_legacy))
        self.sig_verifier = hs_crypto.HttpSignatureVerifier()
        if state_file:
            self.state_file = os.path.abspath(state_file)
            self._legacy_state_file = None
        else:
            self.state_file = os.path.join(_app_state_dir(), "link_paired.json")
            self._legacy_state_file = _legacy_state_file("link_paired.json")
        self._load()

    def set_revoke_callback(self, callback):
        """token 被吊销/全部清除时立刻通知传输层关闭通道（不等 5s 轮询）"""
        self._on_revoke = callback

    def _fire_revoke(self, token):
        cb = self._on_revoke
        if cb is not None:
            try:
                cb(token)
            except Exception:
                pass

    @staticmethod
    def _new_code():
        """6 位数字，避免以 0 开头引起输入框消失"""
        return str(secrets.randbelow(900000) + 100000)

    def refresh_code(self):
        with self._lock:
            self.code = self._new_code()
            self._code_born = time.time()
            self._fails = 0
            self._save()
        return self.code

    def current_code(self):
        """读取固定配对码；跨重启、跨升级都不变，避免用户反复输入。"""
        with self._lock:
            return self.code

    def _load(self):
        path = self.state_file
        migrating = False
        if not os.path.exists(path) and self._legacy_state_file \
                and os.path.exists(self._legacy_state_file):
            # 旧品牌目录一次性迁移：只读旧文件，成功后写入新目录
            path = self._legacy_state_file
            migrating = True
        if not os.path.exists(path):
            self._save()
            return
        try:
            with open(path, "rb") as f:
                raw_bytes = f.read()
            if raw_bytes.startswith(_STATE_MAGIC):
                raw_bytes = hs_dpapi.unprotect(raw_bytes[len(_STATE_MAGIC):])
            data = json.loads(raw_bytes.decode("utf-8"))
            if isinstance(data, dict):
                saved_code = str(data.get("pair_code") or "").strip()
                if len(saved_code) == 6 and saved_code.isdigit():
                    self.code = saved_code
                raw = data.get("tokens", {}) or {}
                # 旧版本 token 没有过期时间：按"已过期"处理，强制重新配对。
                now = time.time()
                kept = {}
                for tok, info in raw.items():
                    if not isinstance(info, dict):
                        continue
                    try:
                        exp = float(info.get("expires_at") or 0)
                    except Exception:
                        exp = 0
                    if exp > now:
                        kept[tok] = info
                self.tokens = kept
                raw2 = data.get("v2", {}) or {}
                kept2 = {}
                for tok, info in raw2.items():
                    if not isinstance(info, dict):
                        continue
                    try:
                        exp2 = float(info.get("expires_at") or 0)
                    except Exception:
                        exp2 = 0
                    if exp2 > now:
                        kept2[tok] = info
                self.v2 = kept2
                if migrating or len(kept) != len(raw) or len(kept2) != len(raw2) \
                        or not data.get("pair_code"):
                    self._save()
        except Exception:
            self.tokens = {}
            self.v2 = {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            body = json.dumps({"tokens": self.tokens, "v2": self.v2,
                               "pair_code": self.code},
                              ensure_ascii=False).encode("utf-8")
            try:
                # DPAPI 绑定当前 Windows 用户；非 Windows 回退明文（仅测试环境）
                payload = _STATE_MAGIC + hs_dpapi.protect(body)
            except Exception:
                payload = body
            with open(self.state_file, "wb") as f:
                f.write(payload)
            try:
                os.chmod(self.state_file, 0o600)
            except Exception:
                pass
        except Exception:
            pass

    def verify_code(self, code, device="未知设备"):
        """
        校验访问码，成功返回 token（字符串），失败返回 None。
        配对码固定不轮换，便于长期使用；暴力枚举由外层 IP 限流拦截。
        """
        with self._lock:
            now = time.time()
            try:
                code_ok = bool(code) and secrets.compare_digest(
                    str(code).strip().encode("utf-8"), self.code.encode("utf-8"))
            except Exception:
                code_ok = False
            if not code_ok:
                self._fails += 1
                return None
            token = secrets.token_hex(16)
            self.tokens[token] = {
                "device": device,
                "paired_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "expires_at": now + TOKEN_TTL_SECONDS,
            }
            self._fails = 0
            self._save()
            return token

    def grant(self, device="未知设备"):
        """设备连线请求被同意后，直接签发一个 token（不需要输入访问码）"""
        with self._lock:
            token = secrets.token_hex(16)
            now = time.time()
            self.tokens[token] = {
                "device": device,
                "paired_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "expires_at": now + TOKEN_TTL_SECONDS,
            }
            self._save()
            return token

    # ---------- v2 配对：二维码带出 256-bit 会话密钥 ----------

    def issue_pairing_v2(self, device="未知设备", ip="", name=""):
        """
        生成一次 v2 配对：32B token / 32B key / 16B nonce / 6 位展示码。
        长期有效；注册进配对表并持久化（重启后仍可校验签名/解密旧帧）。
        返回的 dict 直接喂给 qrcode_gen.pairing_v2_deeplink。
        """
        with self._lock:
            now = time.time()
            token = hs_crypto.b64url_encode(secrets.token_bytes(32))
            key = hs_crypto.b64url_encode(secrets.token_bytes(32))
            nonce = hs_crypto.b64url_encode(secrets.token_bytes(16))
            code = self.code
            record = {
                "v": 2,
                "token": token,
                "key": key,
                "nonce": nonce,
                "udp_secret": hs_netguard.get_udp_secret(),
                "code": code,
                "device": device or "未知设备",
                "name": name or device or "",
                "ip": ip or "",
                "created_at": now,
                "expires_at": now + TOKEN_TTL_SECONDS,
                "paired_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "consumed": False,
            }
            self.tokens[token] = {
                "device": record["device"],
                "paired_at": record["paired_at"],
                "expires_at": record["expires_at"],
                "bound_ip": ip or "",
                "v2": True,
            }
            self.v2[token] = record
            self._save()
            return dict(record)

    def make_grant_code(self, device="", ip=""):
        """一次性 grant_code：60s TTL，仅经 UDP CONNECT_ACCEPT 发送"""
        with self._lock:
            code = uuid.uuid4().hex
            now = time.time()
            expired = [k for k, v in self.grants.items()
                       if now - float(v.get("ts") or 0) > GRANT_TTL_SECONDS]
            for k in expired:
                self.grants.pop(k, None)
            self.grants[code] = {"ts": now, "device": device or "",
                                 "ip": ip or ""}
            return code

    def redeem_grant_code(self, code, device="", ip=""):
        """兑换一次性 grant_code；成功返回新签发的 v2 记录，失败 None"""
        with self._lock:
            info = self.grants.pop(str(code or ""), None)
            if not info:
                return None
            if time.time() - float(info.get("ts") or 0) > GRANT_TTL_SECONDS:
                return None
            return self.issue_pairing_v2(
                device or info.get("device") or "手机", ip or info.get("ip") or "")

    def consume_pairing_code(self, code, device="", ip=""):
        """
        /api/pair 的 v2 路径：code 未消费时换出 token。
        v2 二维码流程已带出 token，Android 正常无需调用本方法。
        """
        with self._lock:
            code = str(code or "").strip()
            for _tok, rec in self.v2.items():
                if not rec.get("consumed") and secrets.compare_digest(
                        str(rec.get("code") or ""), code):
                    rec["consumed"] = True
                    rec["device"] = device or rec.get("device")
                    if ip and not rec.get("ip"):
                        rec["ip"] = ip
                        self.tokens[rec["token"]]["bound_ip"] = ip
                    self._save()
                    return dict(rec)
            return None

    def key_for_token(self, token):
        """HTTP 签名校验密钥：v2 直接取二维码里的 key32（协议 §3）"""
        with self._lock:
            rec = self.v2.get(token or "")
        if rec:
            return hs_crypto.b64url_decode(rec["key"])
        return hs_crypto.token_key(token, b"hs-http-v2")

    def frame_crypto_for_token(self, token, conn_nonce=b""):
        """
        WS/BS 帧加密用的有状态 CryptoBox（每方向独立实例）。

        ``conn_nonce`` 是客户端在 WS 握手中给出的 16 字节随机数；v2 会话必须提供，
        双方据此派生本连接专用密钥，避免重连时复用同一把钥匙流（两次一密）。
        不传时只用于 v1 兼容路径（浏览器/旧客户端）。
        """
        with self._lock:
            rec = self.v2.get(token or "")
        if rec:
            if not conn_nonce:
                raise hs_crypto.CryptoError("v2 会话缺少连接随机数")
            key, nonce = hs_crypto.derive_conn_material(
                hs_crypto.b64url_decode(rec["key"]),
                hs_crypto.b64url_decode(rec["nonce"]),
                conn_nonce)
            return hs_crypto.HsCrypto(key, nonce)
        raw = token.encode("utf-8") if isinstance(token, str) else (token or b"")
        key = hs_crypto.hkdf_like(raw, b"hs-frame-key")
        nonce = hs_crypto.hkdf_like(raw, b"hs-frame-nonce", length=16)
        if conn_nonce:
            key, nonce = hs_crypto.derive_conn_material(key, nonce, conn_nonce)
        return hs_crypto.HsCrypto(key, nonce)

    def record_for_token(self, token):
        with self._lock:
            rec = self.v2.get(token or "")
            return dict(rec) if rec else None

    def check_token(self, token, ip=None, bind=True, device_id=None):
        """
        校验 token：长期有效（移除/吊销即失效）+ 首次使用绑定源 IP（同 /24 宽松）。
        传入 ip 时自动绑定；换网段需要重新确认。

        ``device_id``（来自握手头 ``X-HS-Device``）非空且该 token 已绑定过
        设备时，ID 不一致直接拒绝（见 hs_trust）；未绑定则放行，由
        ``bind_device`` 在握手/欢迎阶段完成首次绑定（trust on first use）。
        """
        if not token:
            return False
        wanted = str(device_id or "").strip().lower()[:32]
        now = time.time()
        with self._lock:
            info = self.tokens.get(token)
            if not info:
                return False
            try:
                exp = float(info.get("expires_at") or 0)
            except Exception:
                exp = 0
            if exp <= now:
                # 过期即删除，避免长期驻留
                del self.tokens[token]
                self.v2.pop(token, None)
                self._save()
                return False
            if wanted:
                bound_device = str(info.get("device_id") or "")
                if bound_device and not secrets.compare_digest(bound_device, wanted):
                    return False
            if bind and ip:
                bound = str(info.get("bound_ip") or "")
                if bound:
                    if not hs_netguard.same_subnet(bound, ip):
                        return False
                else:
                    info["bound_ip"] = str(ip)
                    rec = self.v2.get(token)
                    if rec:
                        rec["ip"] = str(ip)
                    self._save()
            return True

    def device_of(self, token):
        with self._lock:
            info = self.tokens.get(token)
            return info.get("device", "未知设备") if info else ""

    def bind_device(self, token, device_id):
        """把 ``X-HS-Device`` 摘要记到 token 上（首次绑定）。

        已经绑定过其它设备时**拒绝改写**并返回空串：换设备必须重新扫码/重新信任，
        否则旧 token 被复制到另一台手机就能绕过设备绑定。返回绑定后的设备 ID。
        """
        did = str(device_id or "").strip().lower()
        if len(did) != 32 or any(c not in "0123456789abcdef" for c in did):
            return ""
        if not token:
            return ""
        with self._lock:
            info = self.tokens.get(token)
            if not info:
                return ""
            bound = str(info.get("device_id") or "")
            if bound:
                return bound if secrets.compare_digest(bound, did) else ""
            info["device_id"] = did
            rec = self.v2.get(token)
            if isinstance(rec, dict):
                rec["device_id"] = did
            self._save()
            return did

    def device_bound_to(self, token):
        """token 已绑定的设备 ID（未绑定返回空串）。"""
        with self._lock:
            info = self.tokens.get(token or "")
            return str((info or {}).get("device_id") or "")

    def revoke(self, token):
        with self._lock:
            if token in self.tokens:
                del self.tokens[token]
                self.v2.pop(token, None)
                self._save()
                self.sig_verifier.reset(token)
                self._fire_revoke(token)
                return True
        return False

    def revoke_all(self):
        with self._lock:
            tokens = list(self.tokens.keys())
            self.tokens.clear()
            self.v2.clear()
            self.grants.clear()
            self.sig_verifier.reset()
            self._save()
        for token in tokens:
            self._fire_revoke(token)

    def revoke_by_prefix(self, token_id):
        """
        按界面上展示的 8 位前缀移除一条配对记录，返回完整 token（用于踢掉在线连接）。
        前缀太短直接拒绝，避免误删。
        """
        token_id = (token_id or "").strip()
        if len(token_id) < 6:
            return ""
        with self._lock:
            for tok in list(self.tokens.keys()):
                if tok.startswith(token_id):
                    del self.tokens[tok]
                    self.v2.pop(tok, None)
                    self.sig_verifier.reset(tok)
                    self._save()
                    self._fire_revoke(tok)
                    return tok
        return ""

    def paired_devices(self):
        now = time.time()
        with self._lock:
            out = []
            for k, v in self.tokens.items():
                try:
                    exp = float(v.get("expires_at") or 0)
                except Exception:
                    exp = 0
                out.append({
                    "id": k[:8],
                    "device": v.get("device", ""),
                    "paired_at": v.get("paired_at", ""),
                    "expires_at": exp,
                    "remain_days": max(0, int((exp - now) // 86400)),
                    "remain_seconds": max(0, int(exp - now)),
                    "v2": bool(v.get("v2") or (k in self.v2)),
                })
            out.sort(key=lambda x: x.get("paired_at", ""), reverse=True)
            return out


# ==================== 协同服务主类 ====================

class LinkService:
    """
    跨设备协同服务。

    职责：
      · 启动/停止 UDP 发现
      · 管理 WebSocket 连接（剪贴板、通知、心跳）
      · Windows 剪贴板监听与双向同步
    """

    def __init__(self, transfer_engine=None, progress_callback=None,
                 event_callback=None, trust_store=None):
        self.engine = transfer_engine
        self.progress_callback = progress_callback
        self.event_callback = event_callback

        self.hub = WebSocketHub()
        self.pairing = PairingManager()
        self.pairing.set_revoke_callback(self._on_pairing_revoked)
        self.allow_legacy = self.pairing.allow_legacy
        self.udp_secret = hs_crypto.b64url_decode(hs_netguard.get_udp_secret())
        self.discovery = DiscoveryResponder(self._discovery_info,
                                            udp_secret=self.udp_secret)

        self.device_id = self._load_or_make_device_id()
        self.pc_name = socket.gethostname() or "这台电脑"

        self._running = False
        self._clipboard_thread = None
        self._clipboard_running = False
        self._keepalive_running = False
        # 隐私默认值：剪贴板同步默认关闭（与 PRIVACY.md / 设置页一致）
        self.clipboard_sync_enabled = False

        # 防回环：记录最近一次由"外部来源"写入剪贴板的内容
        self._last_from_phone = None
        self._last_seen = None

        self.notifications = []      # 收到的手机通知
        self.clipboard_log = []      # 剪贴板同步记录
        self.connected_clients = []  # 已连接设备信息

        # 设备信任 / 连续体验（惰性创建：模块缺失或落盘失败都只是降级）
        self.trust_store = trust_store
        self._trust_ready = trust_store is not None
        self._clipboard_history = None
        self._notification_center = None

        # 蓝牙 Classic 应急通道（按需启动，未启动时为 None）
        self.bluetooth = None

        # 局域网设备列表 / 连线确认（UDP 线程与界面线程共享，全部加锁）
        self._udp_lock = threading.Lock()
        self._discovered_phones = {}   # id -> {id,name,addr,last_seen}
        self._pending_connects = {}    # reqId -> {kind:"in"/"out", ...}
        self._connect_events = []      # 供界面轮询的提示消息
        self.discovery.set_handler(self._on_discovery_message)

        # 手机麦克风：PC 端接收与声卡输出
        self.mic = None
        self._mic_owner = None      # 当前占用麦克风的那条连接（多台手机只允许一台）
        self._mic_requests = {}     # requestId -> {"sid":..., "rate":..., ...}
        self._mic_request_seq = 0
        self._mic_trusted = set()   # 已确认允许麦克风的设备（重连后不再重复弹窗）
        self._mic_trust_file = self._mic_trust_path()
        try:
            import mic_receiver
            self.mic = mic_receiver.MicEngine()
        except Exception:
            self.mic = None
        # 上次已确认过的设备 / 立体声混音选择：升级或重启后不再反复询问
        self._load_mic_trust()

    # ---------- 基础 ----------

    def _load_or_make_device_id(self):
        path = os.path.join(_app_state_dir(), "link_device_id.txt")
        legacy = _legacy_state_file("link_device_id.txt")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            for candidate in (path, legacy):
                if not candidate or not os.path.exists(candidate):
                    continue
                with open(candidate, "r", encoding="utf-8") as f:
                    v = f.read().strip()
                if v:
                    if candidate != path:
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(v)
                    return v
            v = uuid.uuid4().hex
            with open(path, "w", encoding="utf-8") as f:
                f.write(v)
            return v
        except Exception:
            return uuid.uuid4().hex

    def _emit(self, percent, message):
        if self.progress_callback:
            try:
                self.progress_callback(percent, message)
            except Exception:
                pass

    def _notify(self, kind, payload=None):
        if self.event_callback:
            try:
                self.event_callback(kind, payload)
            except Exception:
                pass

    # ---------- 设备信任 / 能力权限（v3 增量） ----------

    def _trust(self):
        """惰性拿 TrustStore；模块缺失/磁盘异常返回 None（调用方按"默认允许"处理）。"""
        if self._trust_ready:
            return self.trust_store
        self._trust_ready = True
        try:
            import hs_trust
            self.trust_store = hs_trust.TrustStore()
        except Exception:
            self.trust_store = None
            try:
                import hs_log
                hs_log.log_exception("trust store unavailable")
            except Exception:
                pass
        return self.trust_store

    @staticmethod
    def _normalize_device(raw):
        text = str(raw or "").strip()
        if not text:
            return ""
        try:
            import hs_trust
            return hs_trust.normalize_device_id(text)
        except Exception:
            return text.lower()[:32]

    def device_name(self, device_id):
        """用设备摘要反查信任库里的手机名（HTTP 请求区分不同手机用）。"""
        store = self._trust()
        did = self._normalize_device(device_id)
        if store is None or not did:
            return ""
        try:
            record = store.get(did)
        except Exception:
            return ""
        return str((record or {}).get("name") or "")

    def device_allowed(self, device_id, capability):
        """能力判定：信任库控制；未知设备默认允许（兼容旧客户端）。"""
        key = str(capability or "").strip().lower()
        capability = {"file": "files", "files": "files",
                      "notification": "notifications",
                      "notifications": "notifications",
                      "clipboard": "clipboard", "mic": "mic",
                      "remote": "remote"}.get(key, "")
        if not capability:
            return True
        store = self._trust()
        if store is None:
            return True
        did = self._normalize_device(device_id)
        if not did:
            return True
        try:
            if store.get(did) is None:
                return True          # 未登记设备：保持旧行为，交给配对流程约束
            return bool(store.is_allowed(did, capability))
        except Exception:
            return True

    def _session_allowed(self, session, capability):
        try:
            device_id = (session.meta or {}).get("device_id") or ""
        except Exception:
            device_id = ""
        return self.device_allowed(device_id, capability)

    def bind_device(self, token, device_id, name="", ip="", permissions=None):
        """把手机关联到信任库，并把设备 ID 绑到 token；返回规范化设备 ID（失败空串）。

        token 已经绑定过**另一台**设备时直接拒绝（既不写信任库也不改 token），
        避免旧 token 被搬到新手机后顺带把新设备加进信任列表。
        """
        raw = str(device_id or "").strip()
        if not raw:
            return ""
        store = self._trust()
        if store is None:
            return ""
        did = self._normalize_device(raw)
        if not did:
            return ""
        if token:
            try:
                existing = self.pairing.device_bound_to(token)
            except Exception:
                existing = ""
            if existing and existing != did:
                return ""
        try:
            record = store.bind(token, did, name=str(name or "")[:64], ip=ip or "",
                                permissions=permissions if isinstance(permissions, dict) else None)
        except Exception:
            return ""
        bound = str((record or {}).get("device_id") or did)
        if token:
            try:
                self.pairing.bind_device(token, bound)
            except Exception:
                pass
        return bound

    def device_permissions(self, device_id):
        """返回该设备五类能力的布尔表；未知设备返回空 dict。"""
        store = self._trust()
        did = self._normalize_device(device_id)
        if store is None or not did:
            return {}
        try:
            record = store.get(did)
        except Exception:
            return {}
        if not record:
            return {}
        perms = dict(record.get("permissions") or {})
        if record.get("revoked"):
            perms = {key: False for key in perms}
        return perms

    def _touch_device(self, session, ip=None):
        """心跳/欢迎阶段刷新最后在线。"""
        try:
            device_id = (session.meta or {}).get("device_id") or ""
        except Exception:
            return False
        store = self._trust()
        if store is None or not device_id:
            return False
        try:
            return bool(store.touch(device_id, ip))
        except Exception:
            return False

    def _clipboard_store(self):
        """惰性创建 ClipboardHistory；不可用时返回 None。"""
        if self._clipboard_history is not None:
            return self._clipboard_history
        try:
            import hs_clipboard
            self._clipboard_history = hs_clipboard.ClipboardHistory()
        except Exception:
            self._clipboard_history = None
            try:
                import hs_log
                hs_log.log_exception("clipboard history unavailable")
            except Exception:
                pass
        return self._clipboard_history

    def _notification_store(self):
        """惰性创建 NotificationCenter；不可用时返回 None。"""
        if self._notification_center is not None:
            return self._notification_center
        try:
            import hs_notify
            self._notification_center = hs_notify.NotificationCenter()
        except Exception:
            self._notification_center = None
            try:
                import hs_log
                hs_log.log_exception("notification center unavailable")
            except Exception:
                pass
        return self._notification_center

    @property
    def clipboard_history(self):
        """供页面直接读取的剪贴板历史；不可用时返回 None。"""
        return self._clipboard_store()

    @property
    def notification_center(self):
        """供页面直接读取的通知中心；不可用时返回 None。"""
        return self._notification_store()

    def _on_pairing_revoked(self, token):
        """吊销回调：立即关闭所有使用该 token 的 WS/BS 通道（不等 keepalive）"""
        for sid, s in list(self.hub.all()):
            if (s.meta.get("token") or "") == token:
                try:
                    s.send_json({"type": "kick",
                                 "message": "凭据已吊销，连接已关闭"})
                except Exception:
                    pass
                try:
                    s.close(4001, "token revoked")
                except Exception:
                    pass
                self.hub.remove(sid)
                self.connected_clients = [
                    c for c in self.connected_clients if c.get("sid") != sid]
                self._notify("disconnected", s.meta.get("device") or "设备")

    def _http_port(self):
        """HTTP 传输服务实际监听的端口（未启动时退回默认 8080）"""
        try:
            if self.engine and getattr(self.engine, "_server", None):
                return self.engine._server.server_address[1]
        except Exception:
            pass
        return 8080

    def _discovery_info(self):
        """回复给手机广播的信息"""
        return {
            "name": self.pc_name,
            "port": self._http_port(),
            "id": self.device_id,
            # 语义修正：这里应该表示"本机要求配对"，而不是"本机还没有任何配对记录"。
            # 用后者会让新手机误以为不用配对，直接连接然后被 403 挡在门外
            # （手机上表现为一直"连接中…"无限重试）。本机的 WebSocket 永远要求 token，
            # 所以这里恒为 True，由手机端根据自己的 token 是否为空来决定是否弹配对框。
            "needPair": True,
        }

    # ---------- 局域网设备列表与连线确认 ----------

    @staticmethod
    def _is_lan(ip):
        try:
            from file_transfer import is_private_ip
            return is_private_ip(ip)
        except Exception:
            return ip.startswith(("192.168.", "10.", "127."))

    def _push_connect_event(self, text, ok=True):
        with self._udp_lock:
            self._connect_events.append({"text": text, "ok": bool(ok), "ts": time.time()})
            if len(self._connect_events) > 30:
                self._connect_events = self._connect_events[-30:]

    def _udp_message_ok(self, msg):
        """v2 UDP 消息必须带正确 mac；allow_legacy=false 时无 mac 一律丢弃"""
        if not isinstance(msg, dict):
            return False
        if hs_crypto.udp_verify(msg, self.udp_secret):
            return True
        if msg.get("v") == 2:
            return False
        return bool(self.allow_legacy)

    def _on_discovery_message(self, msg, addr):
        """
        处理扩展 UDP 消息。

        返回 True 表示已消费；返回 False 交给默认的 DISCOVER 回复逻辑。
        只接受局域网来源；v2 消息必须 HMAC 校验通过。
        """
        magic = msg.get("magic")
        if magic == MAGIC_DISCOVER:
            return False          # 保持原有"手机找电脑"逻辑
        try:
            ip = addr[0]
        except Exception:
            return True
        if not self._is_lan(ip):
            return True
        # 首次配对前手机没有会话密钥：发现/连接确认类消息允许不带 MAC。
        # 这些消息只用于展示设备与双向确认，真正建立会话仍需 token + 用户同意。
        unsigned_control = (
            MAGIC_ANNOUNCE, MAGIC_CONNECT_REQ,
            MAGIC_CONNECT_ACCEPT, MAGIC_CONNECT_DENY,
        )
        if magic not in unsigned_control and not self._udp_message_ok(msg):
            return True

        if magic == MAGIC_ANNOUNCE:
            if msg.get("role") != "phone":
                return True
            did = str(msg.get("id") or "").strip()[:64]
            name = str(msg.get("name") or "").strip()[:60]
            if not did or not name:
                return True
            try:
                port = int(msg.get("port") or DISCOVERY_PORT)
            except Exception:
                port = DISCOVERY_PORT
            if not (0 < port < 65536):
                port = DISCOVERY_PORT
            try:
                battery = int(msg.get("battery", -1))
            except Exception:
                battery = -1
            with self._udp_lock:
                self._discovered_phones[did] = {
                    "id": did, "name": name, "addr": ip, "port": port,
                    "last_seen": time.time(),
                    "battery": battery,
                    "charging": bool(msg.get("charging")),
                    "net": str(msg.get("net") or "")[:16],
                }
            return True

        if magic == MAGIC_CONNECT_REQ:
            # 手机过来请求连接：交给界面弹确认框
            if msg.get("from") != "phone":
                return True
            req_id = str(msg.get("reqId") or "").strip()[:64]
            did = str(msg.get("id") or "").strip()[:64]
            name = str(msg.get("name") or "").strip()[:60]
            target = str(msg.get("to") or "").strip()
            if not req_id or not did or not name:
                return True
            if target and target != self.device_id:
                return True
            now = time.time()
            with self._udp_lock:
                # 同一台手机的旧请求直接替换，避免确认框堆积
                for key, val in list(self._pending_connects.items()):
                    if val.get("kind") == "in" and val.get("device_id") == did:
                        self._pending_connects.pop(key, None)
                self._pending_connects[req_id] = {
                    "kind": "in", "reqId": req_id, "device_id": did,
                    "device": name, "addr": ip, "sport": addr[1], "ts": now,
                }
            self._notify("connect_request", {"reqId": req_id,
                                             "device": name, "addr": ip})
            return True

        if magic in (MAGIC_CONNECT_ACCEPT, MAGIC_CONNECT_DENY, MAGIC_CONNECT_TOKEN):
            req_id = str(msg.get("reqId") or "").strip()[:64]
            with self._udp_lock:
                pending = self._pending_connects.get(req_id)
            if not pending or pending.get("kind") != "out":
                return True
            if str(pending.get("addr")) != ip:
                return True
            if magic == MAGIC_CONNECT_DENY:
                with self._udp_lock:
                    self._pending_connects.pop(req_id, None)
                self._push_connect_event("「%s」拒绝了连接请求"
                                         % pending.get("device", "手机"), ok=False)
                return True
            if magic == MAGIC_CONNECT_ACCEPT:
                # 手机同意电脑的请求：只回一次性 grant_code（60s TTL），
                # token 不再经 UDP 明文传输；手机用 /api/pair 换取完整凭据。
                grant_code = self.pairing.make_grant_code(
                    pending.get("device") or "手机", ip)
                sent = self.discovery.send({
                    "magic": MAGIC_CONNECT_ACCEPT,
                    "v": LINK_PROTOCOL_VERSION,
                    "reqId": req_id,
                    "grant_code": grant_code,
                    "port": self._http_port(),
                    "name": self.pc_name,
                    "id": self.device_id,
                }, (ip, addr[1]))
                with self._udp_lock:
                    self._pending_connects.pop(req_id, None)
                if not sent:
                    self.pairing.grants.pop(grant_code, None)
                    self._push_connect_event("回复手机失败，请重试", ok=False)
                else:
                    self._push_connect_event("「%s」已同意，等待手机接入"
                                             % pending.get("device", "手机"), ok=True)
                return True
            return True           # TOKEN 是电脑发出的，忽略对端发来的

        return True               # 未知消息：丢弃

    def discoverable_devices(self):
        """局域网内正在广播、且尚未连接的手机列表"""
        now = time.time()
        connected = {c.get("device") for c in self.connected_clients}
        out = []
        with self._udp_lock:
            for did, info in list(self._discovered_phones.items()):
                if now - float(info.get("last_seen", 0)) > PHONE_TTL:
                    self._discovered_phones.pop(did, None)
                    continue
                if info.get("name") in connected:
                    continue
                out.append(dict(info))
        out.sort(key=lambda x: (x.get("name") or "", x.get("addr") or ""))
        return out

    def request_connect(self, device_id):
        """电脑端向列表里的手机发起连接请求（手机确认后才下发 token）"""
        if not self._running or not self.discovery.is_running():
            return False, "请先开启协同服务"
        with self._udp_lock:
            info = self._discovered_phones.get(str(device_id))
            info = dict(info) if info else None
        if not info:
            return False, "该设备已离线，请刷新列表"
        req_id = uuid.uuid4().hex          # 128 bit，取代可嗅探的 64 bit 随机串
        ok = self.discovery.send({
            "magic": MAGIC_CONNECT_REQ,
            "v": LINK_PROTOCOL_VERSION,
            "reqId": req_id,
            "from": "pc",
            "id": self.device_id,
            "name": self.pc_name,
            "port": self._http_port(),
            "to": info["id"],
        }, (str(info["addr"]), int(info.get("port") or DISCOVERY_PORT)))
        if not ok:
            return False, "发送请求失败，请重试"
        with self._udp_lock:
            self._pending_connects[req_id] = {
                "kind": "out", "reqId": req_id, "device_id": info["id"],
                "device": info["name"], "addr": info["addr"], "ts": time.time(),
            }
        return True, "已请求连接「%s」，等待对方确认" % info["name"]

    def pending_connect_requests(self):
        """待电脑确认的入站连接请求（界面轮询后弹确认框）"""
        now = time.time()
        out = []
        with self._udp_lock:
            for req_id, info in list(self._pending_connects.items()):
                if now - float(info.get("ts", 0)) > CONNECT_REQ_TTL:
                    self._pending_connects.pop(req_id, None)
                    if info.get("kind") == "out":
                        self._connect_events.append({
                            "text": "「%s」未确认，请求已超时"
                                    % info.get("device", "手机"),
                            "ok": False, "ts": now})
                    continue
                if info.get("kind") == "in":
                    out.append(dict(info))
        out.sort(key=lambda x: x.get("ts", 0))
        return out

    def respond_connect_request(self, req_id, allow):
        """电脑端同意 / 拒绝手机的连接请求"""
        with self._udp_lock:
            info = self._pending_connects.pop(str(req_id), None)
        if not info or info.get("kind") != "in":
            return False, "该请求已失效"
        addr = (str(info.get("addr")), int(info.get("sport") or DISCOVERY_PORT))
        if not allow:
            self.discovery.send({
                "magic": MAGIC_CONNECT_DENY, "v": LINK_PROTOCOL_VERSION,
                "reqId": req_id, "reason": "电脑端拒绝了连接",
            }, addr)
            self._push_connect_event("已拒绝「%s」的连接请求"
                                     % info.get("device", "手机"), ok=False)
            return True, "已拒绝"

        grant_code = self.pairing.make_grant_code(
            info.get("device") or "手机", str(info.get("addr") or ""))
        ok = self.discovery.send({
            "magic": MAGIC_CONNECT_ACCEPT, "v": LINK_PROTOCOL_VERSION,
            "reqId": req_id, "grant_code": grant_code,
            "port": self._http_port(), "name": self.pc_name,
            "id": self.device_id,
        }, addr)
        if not ok:
            self.pairing.grants.pop(grant_code, None)
            return False, "回复手机失败，请重试"
        self._push_connect_event("已允许「%s」连接" % info.get("device", "手机"), ok=True)
        return True, "已允许"

    def pop_connect_events(self):
        """取出并清空连接状态提示"""
        with self._udp_lock:
            events = self._connect_events
            self._connect_events = []
        return events

    # ---------- 启停 ----------

    def start(self):
        if self._running:
            return False, "协同服务已在运行"
        ok, msg = self.discovery.start()
        if not ok:
            return False, msg
        self._running = True
        self.start_clipboard_watch()
        self._start_keepalive()
        return True, msg

    def stop(self):
        self._running = False
        self._keepalive_running = False
        self.stop_clipboard_watch()
        self.discovery.stop()
        if self.bluetooth is not None:
            try:
                self.bluetooth.stop()
            except Exception:
                pass
        with self._udp_lock:
            self._discovered_phones.clear()
            self._pending_connects.clear()
        try:
            self.hub.close_all()
        except Exception:
            pass
        return True, "协同服务已停止"

    # ---------- 连接保活 ----------

    def _start_keepalive(self):
        """
        定期给所有连接发 ping，并清理"看着还连着、其实早断了"的半开连接。

        手机锁屏/切 Wi-Fi 时 TCP 不会有 FIN，PC 侧会一直以为还连着，
        剪贴板推送全写进黑洞。这里用 WS 控制帧探测：
          · 空闲 15 秒就 ping 一次（浏览器/OkHttp 都会自动回 pong）
          · 50 秒没有任何数据往来判定为死连接，主动关闭，让手机端立刻走重连
        """
        if self._keepalive_running:
            return
        self._keepalive_running = True

        def loop():
            while self._keepalive_running and self._running:
                time.sleep(5)
                now = time.time()
                for sid, s in self.hub.all():
                    # token 过期 / 被移除：立刻踢下线，避免长连接绕过有效期
                    tok = s.meta.get("token") or ""
                    # 蓝牙会话的 token 只是内部去重标记，不参与 30 天配对校验
                    if (tok and s.meta.get("transport") != "bt"
                            and not self.pairing.check_token(tok)):
                        try:
                            s.send_json({"type": "kick",
                                         "message": "连接凭据已过期，请重新连接"})
                            s.close(4001, "token expired")
                        except Exception:
                            pass
                        self.hub.remove(sid)
                        self.connected_clients = [
                            c for c in self.connected_clients
                            if c.get("sid") != sid]
                        self._notify("disconnected", s.meta.get("device") or "设备")
                        continue
                    idle = now - getattr(s, "last_active", now)
                    pending = getattr(s, "queue_pending", 0)
                    stale_send = now - getattr(s, "last_sent", now)
                    if pending > 128 or stale_send > 30:
                        # 慢客户端：发送队列积压或长时间发不出去，踢出避免拖垮广播
                        try:
                            s.close(1008, "slow client")
                        except Exception:
                            pass
                        self.hub.remove(sid)
                        continue
                    if idle > 50:
                        try:
                            s.close(1001, "idle timeout")
                        except Exception:
                            pass
                        self.hub.remove(sid)
                    elif idle > 15:
                        try:
                            s.ping()
                        except Exception:
                            pass

        t = threading.Thread(target=loop, name="cmlink-keepalive", daemon=True)
        t.start()

    def is_running(self):
        return self._running

    # ---------- 配对 ----------

    def get_pair_code(self):
        return self.pairing.current_code()

    def refresh_pair_code(self):
        return self.pairing.refresh_code()

    def pair(self, code, device="未知设备"):
        token = self.pairing.verify_code(code, device)
        if not token:
            return None
        return token

    # ---------- v2 对外 API（主控集成） ----------

    def issue_pairing_v2(self, device="未知设备", ip="", name=""):
        """生成长期有效的 v2 配对记录（token/key/nonce/udp_secret）"""
        return self.pairing.issue_pairing_v2(device, ip, name)

    def pairing_v2_deeplink(self, record, ip="", port=0, name="",
                            kind="wifi", mac=""):
        """把 issue_pairing_v2 的记录构造成 cmlink:// 二维码内容"""
        import qrcode_gen
        return qrcode_gen.pairing_v2_deeplink(
            ip or record.get("ip", ""), port or 0,
            record.get("code", ""), name or record.get("name", "") or record.get("device", ""),
            record.get("token", ""), record.get("key", ""),
            record.get("nonce", ""), record.get("udp_secret", ""),
            kind=kind, mac=mac)

    def http_key_for_token(self, token):
        """HTTP 签名校验密钥（供 file_transfer 调用）"""
        return self.pairing.key_for_token(token)

    def udp_secret(self):
        """每安装持久保存的 UDP HMAC 密钥（b64url）"""
        return hs_netguard.get_udp_secret()

    def revoke_token_now(self, token):
        """撤销单个 token 并立即关闭对应通道"""
        return self.pairing.revoke(token)

    def legacy_warning(self):
        """兼容模式警告文案（UI 红色提示）"""
        return hs_netguard.legacy_warning()

    # ---------- 麦克风：PC 端二次确认 / 常驻状态 ----------

    def _mic_trust_path(self):
        try:
            import hs_config
            base = hs_config.state_dir()
        except Exception:
            base = os.path.join(
                os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                "HeShuHS")
        return os.path.join(base, "mic_trust.json")

    def _load_mic_trust(self):
        """读取上次已同意的设备列表与立体声混音选择（跨重启生效）。"""
        try:
            data = hs_atomic.read_json(self._mic_trust_file, {}) or {}
        except Exception:
            data = {}
        if isinstance(data.get("devices"), list):
            self._mic_trusted = {str(x) for x in data["devices"] if str(x)}
        if self.mic is not None and bool(data.get("stereo_mix_confirmed")):
            self.mic.stereo_mix_confirmed = True

    def _save_mic_trust(self):
        try:
            payload = {
                "devices": sorted(self._mic_trusted)[-200:],
                "stereo_mix_confirmed": bool(
                    self.mic is not None and self.mic.stereo_mix_confirmed),
            }
            hs_atomic.write_json(self._mic_trust_file, payload)
        except Exception:
            pass

    def _mic_device_key(self, session):
        """设备稳定标识：优先 device_id，其次配对 token，最后来源地址。

        手机断线重连会换一条连接，但 device_id/token 不变，因此用它判断
        "是不是刚刚已经同意过的那台手机"，避免同一次使用里反复弹确认框。
        """
        try:
            meta = session.meta or {}
        except Exception:
            return ""
        if meta.get("device_id"):
            return "id:" + str(meta["device_id"])
        if meta.get("token"):
            return "tok:" + str(meta["token"])
        try:
            addr = session.client_addr or ("", 0)
            return "ip:" + str(addr[0])
        except Exception:
            return ""

    def _activate_mic(self, session, rate=16000, channels=1, bits=16,
                      request_id=None):
        """真正打开声卡并把该连接设为麦克风所有者"""
        ok, text = self.mic.start(rate=rate, channels=channels, bits=bits)
        if ok:
            session.meta["mic"] = True
            self._mic_owner = session
            key = self._mic_device_key(session)
            if key and key not in self._mic_trusted:
                self._mic_trusted.add(key)
                self._save_mic_trust()
        ack = {"type": "mic_ack", "ok": bool(ok),
               "rate": rate, "channels": channels, "bits": bits,
               "playing": bool(self.mic.session and self.mic.session.playing),
               "message": text}
        if request_id:
            ack["requestId"] = request_id
        session.send_json(ack)
        self._notify("mic", {"state": "start", "ok": ok, "message": text})
        return ok, text

    def request_mic(self, session, rate=16000, channels=1, bits=16):
        """手机发起 mic_start 时登记待确认请求，返回 requestId

        手机在等待用户确认期间会重发 mic_start 探活；同一连接复用同一条
        待确认请求，避免电脑端弹窗堆积、以及后面的请求把已批准的状态冲掉。
        """
        with self._udp_lock:
            sid = None
            for s_sid, s in self.hub.all():
                if s is session:
                    sid = s_sid
                    break
            if sid:
                for rid, req in self._mic_requests.items():
                    if req.get("sid") == sid:
                        req.update({
                            "rate": int(rate), "channels": int(channels),
                            "bits": int(bits), "ts": time.time(),
                        })
                        return rid
            self._mic_request_seq += 1
            rid = "mic-%d-%s" % (self._mic_request_seq, uuid.uuid4().hex[:8])
            self._mic_requests[rid] = {
                "sid": sid, "rate": int(rate), "channels": int(channels),
                "bits": int(bits), "ts": time.time(),
                "device": session.meta.get("device") or "手机",
            }
        self._notify("mic_request", {"requestId": rid,
                                     "device": session.meta.get("device") or "手机"})
        return rid

    def confirm_mic(self, request_id, approved=True):
        """PC 端二次确认：批准后才真正打开声卡，拒绝则只回执不启动"""
        with self._udp_lock:
            req = self._mic_requests.pop(str(request_id), None)
        if not req:
            return False, "该麦克风请求已失效"
        session = None
        for _sid, s in self.hub.all():
            if _sid == req.get("sid"):
                session = s
                break
        if session is None or session.closed:
            return False, "发起请求的手机已断开"
        if not approved or self.mic is None:
            session.send_json({"type": "mic_ack", "ok": False,
                               "requestId": request_id,
                               "message": "电脑端已拒绝麦克风请求"})
            return True, "已拒绝麦克风请求"
        if self.mic.is_active() and session is not self._mic_owner:
            session.send_json({"type": "mic_ack", "ok": False,
                               "requestId": request_id,
                               "message": "麦克风已被其它设备占用"})
            return False, "麦克风已被其它设备占用"
        return self._activate_mic(session, req["rate"], req["channels"],
                                  req["bits"], request_id=request_id)

    def deny_mic(self, request_id):
        return self.confirm_mic(request_id, approved=False)

    def pending_mic_requests(self):
        now = time.time()
        with self._udp_lock:
            for rid, req in list(self._mic_requests.items()):
                if now - float(req.get("ts") or 0) > 60:
                    self._mic_requests.pop(rid, None)
            out = [dict(v, requestId=k)
                   for k, v in self._mic_requests.items()]
        return out

    def request_phone_mic(self, device="", start=True):
        """电脑端请求手机开/关麦克风（手机 App 收到后执行并回执）。"""
        if not device:
            return False, "请先选择一台已连接的手机"
        payload = {
            "type": "mic_command",
            "action": "start" if start else "stop",
            "from": "pc",
            "ts": int(time.time() * 1000),
        }
        if self._send_to_device(device, payload):
            return True, ("已请求「%s」开启麦克风" if start
                          else "已请求「%s」关闭麦克风") % device
        return False, "手机不在线"

    def mic_status(self):
        """常驻转播状态：主控可定时读取显示"""
        out = self.mic.mic_relay_status() if self.mic is not None else {
            "active": False, "playing": False,
            "route_kind": "none", "needs_confirmation": False,
            "stereo_mix_confirmed": False, "mic_target": "", "note": ""}
        out["owner"] = (self._mic_owner.meta.get("device")
                        if self._mic_owner is not None else "")
        out["pending"] = self.pending_mic_requests()
        # 界面刷新只需要轻量数据，避免每次去枚举声卡设备（会拖慢主线程）
        if self.mic is not None and self.mic.session is not None:
            try:
                out["seconds"] = self.mic.session.audio_seconds()
                out["bytes"] = self.mic.session.bytes_received
            except Exception:
                pass
        return out

    def confirm_stereo_mix_route(self, approved=True):
        """确认/撤销立体声混音回退（无虚拟声卡时）"""
        if self.mic is None:
            return False, "PC 端音频模块不可用"
        self.mic.refresh_route()
        ok, msg = self.mic.confirm_stereo_mix(approved)
        self._save_mic_trust()      # 记住选择，重启后不再反复询问
        return ok, msg

    def firewall_guide(self, port=None):
        """首次启动防火墙引导（只返回命令，不执行）"""
        return hs_netguard.firewall_guide(port or self._http_port())

    # ---------- 蓝牙应急通道 ----------

    def start_bluetooth(self):
        if not self._running:
            return False, "请先开启协同服务，再开启蓝牙应急通道"
        if self.bluetooth is None:
            try:
                import bt_link
                self.bluetooth = bt_link.BluetoothLink(self)
            except Exception as e:
                return False, "蓝牙模块不可用：%s" % e
        return self.bluetooth.start()

    def stop_bluetooth(self):
        if self.bluetooth is None:
            return False, "蓝牙应急通道未开启"
        return self.bluetooth.stop()

    def bluetooth_status(self):
        if self.bluetooth is None:
            return {"running": False, "address": "", "channel": 0,
                    "clients": 0, "accepted": 0, "error": "", "note": ""}
        return self.bluetooth.status()

    def bluetooth_pair_info(self):
        if self.bluetooth is None:
            return None
        return self.bluetooth.pair_info()

    def push_bt_file(self, path, max_bytes=2 * 1024 * 1024):
        """把一个小文件通过蓝牙通道发给手机（base64 走同一 WebSocket 帧）"""
        if not path or not os.path.isfile(path):
            return False, "文件不存在"
        try:
            size = os.path.getsize(path)
            if size <= 0:
                return False, "空文件不发送"
            if size > max_bytes:
                return False, "蓝牙应急通道仅支持 2 MB 以内的文件"
            with open(path, "rb") as f:
                raw = f.read()
        except Exception as e:
            return False, "读取文件失败：%s" % e
        name = os.path.basename(path)
        payload = {
            "type": "bt_file",
            "name": name,
            "size": size,
            "data": base64.b64encode(raw).decode("ascii"),
            "from": "pc",
            "ts": int(time.time() * 1000),
        }
        sent = 0
        for _sid, s in self.hub.all():
            if s.closed or s.meta.get("transport") != "bt":
                continue
            if s.send_json(payload):
                sent += 1
        if sent and self.engine is not None:
            try:
                self.engine.record_sent_file(name, size, path)
            except Exception:
                pass
        if sent:
            return True, "已通过蓝牙发送「%s」" % name
        return False, "没有已连接的蓝牙设备"

    # ---------- WebSocket ----------

    def _crypto_for_session(self, token, transport, conn_nonce=b""):
        """为 WS/BS 会话构造独立 CryptoBox；BT 使用配对二维码里的 k/n"""
        if transport == "bt":
            bt = self.bluetooth
            rec = getattr(bt, "pairing", None) if bt is not None else None
            if rec and rec.get("key") and rec.get("nonce"):
                if not conn_nonce:
                    raise hs_crypto.CryptoError("蓝牙会话缺少连接随机数")
                mat = hs_crypto.derive_pair_material(
                    rec.get("token") or token, rec["key"], rec["nonce"],
                    rec.get("udp_secret", ""))
                key, nonce = hs_crypto.derive_conn_material(
                    mat["frame_key"], mat["frame_nonce"], conn_nonce)
                return hs_crypto.HsCrypto(key, nonce)
            return None
        return self.pairing.frame_crypto_for_token(token, conn_nonce)

    def attach_session(self, session: WebSocketSession, token="", device=None,
                       transport="wifi", device_id="", conn_nonce=b""):
        """
        接管一条刚完成握手的 WebSocket 连接。

        重要：这个方法会**阻塞**直到连接断开。
        原因是 BaseHTTPRequestHandler 在 do_GET 返回后会关闭 socket，
        如果只把消息循环丢到别的线程、自己立刻返回，连接就会马上被掐断
        （实测表现为：握手成功 → 连接数瞬间变 0 → 剪贴板全收不到）。
        ThreadingHTTPServer 本身给每个请求分配独立线程，所以阻塞在这里是安全的。

        transport="bt" 时表示蓝牙应急通道：device 由握手请求头带进来，
        token 只是内部去重标记，不参与 PairingManager 的有效期校验。

        ``device_id`` 来自握手头 ``X-HS-Device``：有值时在欢迎阶段绑定/更新
        信任库，并把 ID 记到会话与 token 上（后续 HTTP 请求据此校验）。

        ``conn_nonce`` 来自握手头 ``X-HS-Conn-Nonce``（16 字节）：v2/蓝牙会话
        必须提供，用于派生本条连接专用的帧密钥，避免跨连接钥匙流复用。
        """
        try:
            crypto = self._crypto_for_session(token, transport, conn_nonce)
        except hs_crypto.CryptoError:
            try:
                session.close(4003, "connection nonce required")
            except Exception:
                pass
            return False
        if crypto is None and not self.allow_legacy:
            # 没有会话密钥：拒绝明文连接（v1 只允许显式 allow_legacy）
            try:
                session.close(4003, "v2 encrypted frames required")
            except Exception:
                pass
            return False
        session.crypto = crypto
        session.meta["v2"] = bool(crypto)
        if crypto is not None:
            session.enable_send_queue()   # 慢客户端由发送队列 + keepalive 踢出
        device = device or self.pairing.device_of(token) or "未知设备"
        sid = self.hub.add(session)
        session.meta["device"] = device
        session.meta["token"] = token
        session.meta["transport"] = transport
        if transport == "bt":
            # 非空标记用于「不要把手机自己发的文字再回传给它」，
            # 但 keepalive 不会拿它去配对表里校验。
            session.meta["token"] = "bt:%d" % sid
        elif token:
            # 手机 App 进程重启后 HTTP 签名 seq 会重新从 1 开始计数。
            # 每次建立新会话时清掉该 token 的序号基线，避免后续请求
            # 被误判为「seq 不递增」而全部 403。
            # 只清 last_seq，不清 nonce 缓存：旧请求重放仍会被拒绝。
            try:
                self.pairing.sig_verifier.reset(token)
            except Exception:
                pass

        # 欢迎阶段：绑定/更新设备信任（任何异常都不阻断握手）
        raw_device = str(device_id or "").strip()
        client_ip = session.client_addr[0] if session.client_addr else ""
        if raw_device:
            try:
                bound = self.bind_device(
                    token if transport != "bt" else "", raw_device,
                    name=device, ip=client_ip)
            except Exception:
                bound = ""
            session.meta["device_id"] = bound or self._normalize_device(raw_device)
            session.meta["device_bound"] = bool(bound)
            self._touch_device(session, client_ip)
        addr_text = "%s:%s" % session.client_addr[:2]
        if transport == "bt":
            addr_text = "蓝牙 · %s" % (session.client_addr[0] if session.client_addr else "")
        close_reason = ""
        try:
            session.send_json({"type": "welcome", "server": self.pc_name})
            self._send_capabilities(session, denied=None)
            self.connected_clients.append({
                "sid": sid,
                "device": device,
                "addr": addr_text,
                "transport": transport,
                "since": datetime.now().strftime("%H:%M:%S"),
                "ts": time.time(),
                "battery": -1,
                "charging": False,
                "net": "",
                "device_id": session.meta.get("device_id") or "",
            })
            self._notify("connected", device)
            while True:
                op, data = session.recv()
                if op is None:
                    break
                if op == OP_BINARY:
                    # 二进制帧 = 手机麦克风的 PCM 音频流。
                    # 多台手机同时连时，只接收真正持有麦克风的那一台。
                    if (self.mic is not None and self.mic.is_active()
                            and session is self._mic_owner):
                        self.mic.feed(data)
                    continue
                if op != OP_TEXT:
                    continue
                try:
                    msg = session.decode_json(data)
                except hs_crypto.CryptoError:
                    # seq 错 / tag 篡改 / 重放：立即断开，不给二次机会
                    session.close(1008, "frame authentication failed")
                    break
                except Exception:
                    continue
                try:
                    action = self._handle_message(msg, session)
                except Exception:
                    # 单条消息处理失败不能把整条连接带走
                    import traceback
                    traceback.print_exc()
                    action = None
                if action == "close":
                    close_reason = "bye"
                    break
        finally:
            self.hub.remove(sid)
            # 手机是主动退出（bye）：立刻吊销它的 token，
            # 否则断开后它还能用旧 token 走 HTTP 收发消息。
            # 网络掉线不会走 bye，token 保留，方便锁屏/切网后自动重连。
            if close_reason == "bye" and token:
                try:
                    self.pairing.revoke(token)
                except Exception:
                    pass
            # 用 sid 精确移除：两台手机可能同名，按名字过滤会误删另一台
            self.connected_clients = [c for c in self.connected_clients
                                      if c.get("sid") != sid]
            if session is self._mic_owner:
                self._mic_owner = None
            # 录音中途掉线（手机锁屏/切网）时必须收尾：
            # 否则 WAV 文件句柄一直不关，音频数据也永远写不进去。
            if session.meta.get("mic") and self.mic is not None and self.mic.is_active():
                try:
                    ok, text = self.mic.stop()
                    text = "连接断开，录音已自动结束。" + text
                    self._notify("mic", {"state": "stop", "ok": ok, "message": text})
                except Exception:
                    pass
            self._notify("disconnected", device)
        return True

    def _update_client_meta(self, session, msg):
        """把心跳里的电量/网络类型写进已连接设备记录，供界面展示。"""
        try:
            battery = int(msg.get("battery", -1))
        except Exception:
            battery = -1
        net = str(msg.get("net") or "")[:16]
        charging = bool(msg.get("charging"))
        sid = None
        for s_sid, s in self.hub.all():
            if s is session:
                sid = s_sid
                break
        if sid is None:
            return
        for c in self.connected_clients:
            if c.get("sid") == sid:
                if battery >= 0:
                    c["battery"] = battery
                    c["charging"] = charging
                if net:
                    c["net"] = net
                break

    # ---------- v3：设备握手 / 能力 / 历史 / 回复 ----------

    def _session_device_id(self, session):
        try:
            return str((session.meta or {}).get("device_id") or "")
        except Exception:
            return ""

    def _send_capabilities(self, session, denied=None, permissions=None):
        """下发 ``capability_update``：当前设备权限 + 本次被拒的能力。"""
        device_id = self._session_device_id(session)
        perms = permissions if isinstance(permissions, dict) else \
            self.device_permissions(device_id)
        payload = {
            "type": "capability_update",
            "deviceId": device_id,
            "permissions": perms or {},
            "denied": list(denied or []),
        }
        try:
            return bool(session.send_json(payload))
        except Exception:
            return False

    def _deny_capability(self, session, capability, reason=""):
        """能力被拒时的统一反馈：不静默失败，让手机界面能提示用户。"""
        try:
            self._notify("capability_denied",
                         {"device": session.meta.get("device") or "",
                          "capability": capability, "reason": reason})
        except Exception:
            pass
        self._send_capabilities(session, denied=[capability])

    def _handle_device_hello(self, msg, session):
        """``device_hello``：记录设备身份、平台与权限，回 capability_update。"""
        raw = str(msg.get("deviceId") or msg.get("device_id") or "").strip()
        name = str(msg.get("name") or "").strip()[:64]
        platform = str(msg.get("platform") or "").strip()[:32]
        version = str(msg.get("version") or "").strip()[:32]
        if name:
            session.meta["device"] = name
        session.meta["platform"] = platform
        session.meta["version"] = version
        perms = msg.get("permissions")
        if not isinstance(perms, dict):
            perms = None
        if raw:
            client_ip = session.client_addr[0] if session.client_addr else ""
            bound = ""
            try:
                bound = self.bind_device(session.meta.get("token") or "", raw,
                                         name=name, ip=client_ip,
                                         permissions=perms)
            except Exception:
                bound = ""
            session.meta["device_id"] = bound or self._normalize_device(raw)
            session.meta["device_bound"] = bool(bound)
            self._touch_device(session, client_ip)
        # 同步已连接设备列表里的名字/平台，界面不必等重连
        for client in self.connected_clients:
            if client.get("sid") == self._sid_of(session):
                if name:
                    client["device"] = name
                client["platform"] = platform
                client["version"] = version
                client["device_id"] = session.meta.get("device_id") or ""
                break
        self._notify("device_hello", {
            "device": session.meta.get("device") or "",
            "platform": platform, "version": version,
            "deviceId": session.meta.get("device_id") or "",
            "permissions": self.device_permissions(session.meta.get("device_id") or ""),
        })
        self._send_capabilities(session)
        return None

    def _sid_of(self, session):
        for sid, s in self.hub.all():
            if s is session:
                return sid
        return None

    def _handle_clipboard_history(self, msg, session):
        """``clipboard_history``：带 items 表示并入历史，否则返回最近 N 条。"""
        if not self._session_allowed(session, "clipboard"):
            self._deny_capability(session, "clipboard", "该设备未获得剪贴板权限")
            return None
        store = self._clipboard_store()
        if store is None:
            try:
                session.send_json({"type": "clipboard_history", "items": [],
                                   "since": 0, "count": 0})
            except Exception:
                pass
            return None
        incoming = msg.get("items")
        if isinstance(incoming, list) and incoming:
            try:
                merged = store.merge_remote(incoming)
            except Exception:
                merged = 0
            if merged:
                self._notify("clipboard_sync", {"count": merged})
        try:
            limit = int(msg.get("limit") or 50)
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(200, limit))
        payload = store.sync_payload(limit)
        try:
            since = float(msg.get("since") or 0)
        except (TypeError, ValueError):
            since = 0.0
        if since > 0:
            payload["items"] = [i for i in payload["items"]
                                if float(i.get("time") or 0) > since]
            payload["since"] = since
            payload["count"] = len(payload["items"])
        try:
            session.send_json(payload)
        except Exception:
            pass
        return None

    def _handle_clipboard_pin(self, msg, session):
        """``clipboard_pin``：置顶/取消置顶某条历史。"""
        if not self._session_allowed(session, "clipboard"):
            self._deny_capability(session, "clipboard", "该设备未获得剪贴板权限")
            return None
        store = self._clipboard_store()
        item_id = str(msg.get("id") or msg.get("itemId") or "")
        pinned = bool(msg.get("pinned", True))
        ok = False
        if store is not None and item_id:
            try:
                ok = bool(store.pin(item_id, pinned))
            except Exception:
                ok = False
        try:
            session.send_json({"type": "clipboard_pin", "ok": ok,
                               "id": item_id, "pinned": pinned})
        except Exception:
            pass
        return None

    def _handle_notification_reply(self, msg, session):
        """手机侧回执/文本回复：记录到通知中心，供电脑端时间线展示。"""
        center = self._notification_store()
        nid = str(msg.get("notificationId") or msg.get("id") or "")
        text = str(msg.get("text") or "")
        ok = False
        if center is not None and nid:
            try:
                ok = bool(center.mark_replied(nid, text))
            except Exception:
                ok = False
        self._notify("notification_reply", {"notificationId": nid,
                                            "device": session.meta.get("device") or "",
                                            "ok": ok})
        return None

    def _handle_capability_update(self, msg, session):
        """``capability_update``：手机上报权限变更（例如用户在手机上撤回授权）。"""
        perms = msg.get("permissions")
        if not isinstance(perms, dict):
            return None
        device_id = self._session_device_id(session) or str(msg.get("deviceId") or "")
        store = self._trust()
        if store is not None and device_id:
            try:
                store.set_permissions(device_id, perms)
            except Exception:
                pass
        session.meta["permissions"] = dict(perms)
        self._notify("capability_update", {"deviceId": device_id,
                                           "permissions": dict(perms)})
        return None

    def _handle_message(self, msg, session):
        """处理手机发来的消息"""
        mtype = msg.get("type")

        # 协议契约校验：只拦截已知类型，未知/旧类型保持忽略以兼容旧客户端
        try:
            import hs_protocol
            if mtype in hs_protocol.MESSAGE_TYPES:
                errors = hs_protocol.validate_message(msg)
                if errors:
                    try:
                        import hs_log
                        hs_log.get_logger().warning(
                            "丢弃不合规消息 %s: %s", mtype, "; ".join(errors[:3]))
                    except Exception:
                        pass
                    return
        except Exception:
            pass

        if mtype == "ping":
            self._update_client_meta(session, msg)
            self._touch_device(session)
            session.send_json({"type": "pong"})
            return

        if mtype == "sheet_hello":
            return

        if mtype == "device_hello":
            self._handle_device_hello(msg, session)
            return

        if mtype == "clipboard_history":
            self._handle_clipboard_history(msg, session)
            return

        if mtype == "clipboard_pin":
            self._handle_clipboard_pin(msg, session)
            return

        if mtype == "notification_reply":
            self._handle_notification_reply(msg, session)
            return

        if mtype == "capability_update":
            self._handle_capability_update(msg, session)
            return

        if mtype == "clipboard":
            text = msg.get("text")
            if not text:
                return
            if not self._session_allowed(session, "clipboard"):
                self._deny_capability(session, "clipboard", "该设备未获得剪贴板权限")
                return
            self._apply_clipboard_from_phone(text, session)
            return

        if mtype == "text":
            # 手机发来的「文字互传」内容（不是剪贴板同步）
            text = (msg.get("text") or "").strip()
            if not text:
                return
            if not self._session_allowed(session, "files"):
                self._deny_capability(session, "files", "该设备未获得文件与文字权限")
                return
            device = session.meta.get("device") or "手机"
            item = {
                "text": text,
                "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                "ts": time.time(),
                "from": "phone",
                "device": device,
                # 手机把「文字 + 附件」放在同一个请求里时，这个 group 让
                # 电脑端把两者折叠成一条消息
                "group": str(msg.get("group") or "").strip()[:64],
            }
            eng = self.engine
            if eng is not None:
                if hasattr(eng, "record_received_text"):
                    eng.record_received_text(item)
                else:
                    eng.received_texts.append(item)
                    if len(eng.received_texts) > 200:
                        eng.received_texts = eng.received_texts[-200:]
            self._notify("text", item)
            # 转发给其它手机：手机之间也能互相发消息
            self.push_peer_text(text, device,
                                exclude_token=session.meta.get("token", ""))
            session.send_json({"type": "text_ack", "ok": True})
            return

        if mtype == "bt_file":
            if not self._session_allowed(session, "files"):
                self._receive_bt_file(msg, session, allowed=False)
                return
            self._receive_bt_file(msg, session)
            return

        if mtype == "bye":
            # 手机端主动退出：立刻结束会话，避免"已退出还收到消息"
            return "close"

        if mtype == "notification":
            if not self._session_allowed(session, "notifications"):
                self._deny_capability(session, "notifications",
                                      "该设备未获得通知同步权限")
                return
            item = {
                "app": msg.get("app", ""),
                "title": msg.get("title", ""),
                "text": msg.get("text", ""),
                "time": datetime.now().strftime("%H:%M:%S"),
                "raw_ts": msg.get("ts", 0),
                "device": session.meta.get("device") or "",
            }
            self.notifications.append(item)
            if len(self.notifications) > 300:
                self.notifications = self.notifications[-300:]
            center = self._notification_store()
            if center is not None:
                try:
                    stored = center.add({
                        "notificationId": msg.get("notificationId") or msg.get("id"),
                        "app": item["app"], "title": item["title"],
                        "text": item["text"], "device": item["device"],
                        "ts": msg.get("ts") or 0,
                    })
                    if stored:
                        item["id"] = stored.get("id")
                except Exception:
                    pass
            self._notify("notification", item)
            return

        # ---------- 手机麦克风 ----------
        if mtype == "mic_start":
            if not self._session_allowed(session, "mic"):
                self._deny_capability(session, "mic", "该设备未获得麦克风权限")
                session.send_json({"type": "mic_ack", "ok": False,
                                   "error": "该设备未获得麦克风权限"})
                return
            if self.mic is None:
                session.send_json({"type": "mic_ack", "ok": False,
                                   "error": "PC 端音频模块不可用"})
                return
            # 已经批准过（手机重连或重发 mic_start）：直接回成功，
            # 不再重复弹确认框，否则每次重连都要用户点一次。
            key = self._mic_device_key(session)
            active_owner = self._mic_owner if self.mic.is_active() else None
            if active_owner is not None and active_owner is not session:
                # 同一台手机断线重连：转播所有权交给新连接，不重复弹窗
                if key and self._mic_device_key(active_owner) == key:
                    try:
                        active_owner.meta["mic"] = False
                    except Exception:
                        pass
                    self._mic_owner = session
                    session.meta["mic"] = True
                    session.send_json({
                        "type": "mic_ack", "ok": True,
                        "rate": msg.get("rate", 16000),
                        "channels": msg.get("channels", 1),
                        "bits": msg.get("bits", 16),
                        "playing": bool(self.mic.session
                                        and self.mic.session.playing),
                        "message": "麦克风已恢复",
                    })
                    return
                # 另一台手机正在占用：直接回绝，不必再弹确认框
                session.send_json({
                    "type": "mic_ack", "ok": False,
                    "message": "麦克风已被其它设备占用",
                })
                return
            if active_owner is session:
                session.meta["mic"] = True
                session.send_json({
                    "type": "mic_ack", "ok": True,
                    "rate": msg.get("rate", 16000),
                    "channels": msg.get("channels", 1),
                    "bits": msg.get("bits", 16),
                    "playing": bool(self.mic.session and self.mic.session.playing),
                    "message": "麦克风已开启",
                })
                return
            # 这台手机在本次运行里已经同意过：直接开启，不再弹窗
            if key and key in self._mic_trusted:
                self._activate_mic(session, msg.get("rate", 16000),
                                   msg.get("channels", 1), msg.get("bits", 16))
                return
            # PC 端二次确认：先登记请求，不立即打开声卡
            rid = self.request_mic(
                session, msg.get("rate", 16000), msg.get("channels", 1),
                msg.get("bits", 16))
            session.send_json({
                "type": "mic_ack", "ok": False, "pending": True,
                "requestId": rid,
                "message": "等待电脑端用户确认是否开启麦克风转播",
            })
            return

        if mtype == "mic_stop":
            if self.mic is None:
                return
            if self._mic_owner is not None and session is not self._mic_owner:
                session.send_json({"type": "mic_stopped", "ok": False,
                                   "message": "麦克风不在你这边，无需停止"})
                return
            ok, text = self.mic.stop()
            session.meta["mic"] = False
            self._mic_owner = None
            session.send_json({"type": "mic_stopped", "ok": bool(ok), "message": text})
            self._notify("mic", {"state": "stop", "ok": ok, "message": text})
            return

    def _receive_bt_file(self, msg, session, allowed=True):
        """手机通过蓝牙通道发来的小文件：解码后落盘，并同步到会话流"""
        if not allowed:
            session.send_json({"type": "bt_file_ack", "ok": False,
                               "error": "该设备未获得文件传输权限"})
            return
        if self.engine is None:
            session.send_json({"type": "bt_file_ack", "ok": False,
                               "error": "电脑端文件服务不可用"})
            return
        try:
            raw = base64.b64decode(msg.get("data") or "")
        except Exception:
            session.send_json({"type": "bt_file_ack", "ok": False,
                               "error": "文件数据损坏"})
            return
        if not raw or len(raw) > 2 * 1024 * 1024:
            session.send_json({"type": "bt_file_ack", "ok": False,
                               "error": "蓝牙通道仅支持 2 MB 以内的文件"})
            return
        try:
            from file_transfer import safe_filename
            name = safe_filename(msg.get("name") or "蓝牙文件")
            os.makedirs(self.engine.save_dir, exist_ok=True)
            target = hs_netguard.unique_target(self.engine.save_dir, name)
            name = os.path.basename(target)
            with open(target, "wb") as f:
                f.write(raw)
        except Exception as e:
            session.send_json({"type": "bt_file_ack", "ok": False,
                               "error": "保存失败：%s" % e})
            return

        device = session.meta.get("device") or "手机"
        with self.engine._lock:
            self.engine.received_files.append({
                "name": name,
                "size": len(raw),
                "time": datetime.now().strftime("%m-%d %H:%M:%S"),
                "ts": time.time(),
                "device": device,
                "path": target,
            })
        try:
            self.engine._notify()
        except Exception:
            pass
        session.send_json({"type": "bt_file_ack", "ok": True,
                           "name": name, "size": len(raw)})
        # 让 Wi-Fi 上的其它手机也能看到（蓝牙会话拿不到 HTTP 下载，不重复推）
        try:
            self.push_file(name, len(raw), from_device=device,
                           exclude_token=session.meta.get("token", ""))
        except Exception:
            pass

    def _apply_clipboard_from_phone(self, text, session=None):
        """把手机剪贴板写入电脑，并防止回环"""
        if not self.clipboard_sync_enabled:
            return
        device = ""
        if session is not None:
            try:
                device = session.meta.get("device") or ""
            except Exception:
                device = ""
        self._record_clipboard(text, "phone", device)
        if text == self._last_seen:
            return
        self._last_from_phone = text
        ok = set_clipboard_text(text)
        self._last_seen = text
        item = {
            "dir": "手机→电脑",
            "ok": ok,
            "preview": text[:80].replace("\n", " "),
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        self.clipboard_log.append(item)
        if len(self.clipboard_log) > 200:
            self.clipboard_log = self.clipboard_log[-200:]
        self._notify("clipboard", item)

    def _record_clipboard(self, text, direction, device=""):
        """把一条剪贴板内容写进历史（失败只降级，不影响实时同步）。"""
        store = self._clipboard_store()
        if store is None or not text:
            return {}
        try:
            return store.add(text, direction, device)
        except Exception:
            return {}

    # ---------- 剪贴板监听 ----------

    def start_clipboard_watch(self):
        if self._clipboard_running:
            return
        # 记录当前剪贴板作为基线：否则手机一连上，就会立刻收到电脑上
        # 早已存在的那条旧内容，用户会觉得很突兀。
        try:
            self._last_seen = get_clipboard_text()
        except Exception:
            self._last_seen = None
        self._clipboard_running = True
        self._clipboard_thread = threading.Thread(
            target=self._clipboard_loop, daemon=True)
        self._clipboard_thread.start()

    def stop_clipboard_watch(self):
        self._clipboard_running = False

    def _clipboard_loop(self):
        """
        轮询电脑剪贴板，有变化就推给手机。

        注意防回环：如果当前内容正是"刚从手机写进来的"，就跳过，
        否则会形成 手机→电脑→手机→电脑… 的死循环。
        """
        while self._clipboard_running:
            try:
                if self.clipboard_sync_enabled and self.hub.count() > 0:
                    cur = get_clipboard_text()
                    if cur and cur != self._last_seen:
                        if cur == self._last_from_phone:
                            # 这是刚才从手机写进来的，不往回推
                            self._last_seen = cur
                        else:
                            self._last_seen = cur
                            self.hub.broadcast({
                                "type": "clipboard",
                                "text": cur,
                            })
                            self._record_clipboard(cur, "pc")
                            item = {
                                "dir": "电脑→手机",
                                "ok": True,
                                "preview": cur[:80].replace("\n", " "),
                                "time": datetime.now().strftime("%H:%M:%S"),
                            }
                            self.clipboard_log.append(item)
                            if len(self.clipboard_log) > 200:
                                self.clipboard_log = self.clipboard_log[-200:]
                            self._notify("clipboard", item)
            except Exception:
                pass
            time.sleep(CLIPBOARD_POLL_MS / 1000.0)

    def push_clipboard_to_phones(self, text):
        """桌面端主动把内容推到手机"""
        if not text:
            return False, "内容为空"
        self._record_clipboard(text, "pc")
        self._last_seen = text
        n = self.hub.broadcast({"type": "clipboard", "text": text})
        if n == 0:
            return False, "没有已连接的手机"
        item = {
            "dir": "电脑→手机",
            "ok": True,
            "preview": text[:80].replace("\n", " "),
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        self.clipboard_log.append(item)
        if len(self.clipboard_log) > 200:
            self.clipboard_log = self.clipboard_log[-200:]
        self._notify("clipboard", item)
        return True, f"已推送到 {n} 台设备"

    def push_text(self, text, to_token=None, group="", device="电脑",
                  to_device=""):
        """把电脑发出的文字实时推给手机；to_device 指定单台手机。"""
        if not text:
            return 0
        payload = {
            "type": "text",
            "text": text,
            "from": "pc",
            "device": device or "电脑",
            "group": group or "",
            "ts": int(time.time() * 1000),
        }
        if to_token:
            return 1 if self._send_to_token(to_token, payload) else 0
        if to_device:
            return 1 if self._send_to_device(to_device, payload) else 0
        return self.hub.broadcast(payload)

    def push_file(self, name, size=0, from_device="", exclude_token="",
                  to_token=None, group="", to_device=""):
        """文件已放进共享目录，通知手机；to_device/to_token 指定单台手机。"""
        if not name:
            return 0
        payload = {
            "type": "file",
            "name": name,
            "size": int(size or 0),
            "from": "peer" if from_device else "pc",
            "device": from_device or "",
            "group": group or "",
            "to_device": to_device or "",
            "ts": int(time.time() * 1000),
        }
        if to_token:
            return 1 if self._send_to_token(to_token, payload) else 0
        if to_device:
            return 1 if self._send_to_device(to_device, payload) else 0
        return self._broadcast_excluding_token(payload, exclude_token,
                                               skip_bt=True)

    def _send_to_token(self, token, payload):
        """只发给配对 token 对应的那台手机（多手机时不进入公共频道）"""
        token = str(token or "")
        if not token:
            return False
        for _sid, s in self.hub.all():
            if s.closed:
                continue
            if s.meta.get("token") == token:
                return bool(s.send_json(payload))
        return False

    def _send_to_device(self, device, payload):
        """按手机名定向发送；多台同名时只发第一台在线设备。"""
        device = str(device or "")
        if not device:
            return False
        for _sid, s in self.hub.all():
            if s.closed:
                continue
            if s.meta.get("device") == device:
                return bool(s.send_json(payload))
        return False

    def push_peer_text(self, text, device="", exclude_token=""):
        """把某台手机发的文字转发给其它手机（手机之间互发）"""
        if not text:
            return 0
        return self._broadcast_excluding_token({
            "type": "text",
            "text": text,
            "from": "phone",
            "device": device or "手机",
            "ts": int(time.time() * 1000),
        }, exclude_token)

    def _broadcast_excluding_token(self, payload, token, skip_bt=False):
        n = 0
        for _sid, s in self.hub.all():
            if s.closed:
                continue
            if skip_bt and s.meta.get("transport") == "bt":
                continue          # 蓝牙手机拿不到 HTTP 文件，改走 bt_file
            if token and s.meta.get("token") == token:
                continue          # 不回发给发送者自己
            if s.send_json(payload):
                n += 1
        return n

    def send_to_session(self, sid, payload):
        """只给某一台设备发消息（调试用）"""
        for s_sid, s in self.hub.all():
            if s_sid == sid and not s.closed:
                return bool(s.send_json(payload))
        return False

    # ---------- v3：通知回复 / 能力下发 ----------

    def send_notification_reply(self, notification_id, text):
        """PC→手机：把用户在电脑上输入的回复发回手机（Android 用 RemoteInput 回填）。

        返回 ``(ok, message)``；没有可用设备时返回 False，界面据此回退为"复制文本"。
        """
        center = self._notification_store()
        if center is None:
            return False, "通知中心不可用，请直接复制文本发送"
        try:
            payload = center.build_reply(notification_id, text)
        except Exception as exc:
            return False, "构造回复失败：%s" % exc
        if not payload.get("ok"):
            return False, payload.get("reason") or "回复内容无效"
        sent = 0
        for _sid, s in self.hub.all():
            if s.closed:
                continue
            try:
                if not self._session_allowed(s, "notifications"):
                    continue
                if s.send_json(payload):
                    sent += 1
            except Exception:
                continue
        if sent == 0:
            return False, "没有已连接且允许通知的设备，可复制文本手动发送"
        self._notify("notification_reply", {"notificationId": notification_id,
                                            "text": payload.get("text"),
                                            "count": sent})
        return True, "已发送到 %d 台设备" % sent

    def send_capability_update(self, device_id="", permissions=None, denied=None):
        """把能力变化推给手机；``device_id`` 为空时广播给所有会话。"""
        target = self._normalize_device(device_id)
        perms = permissions if isinstance(permissions, dict) else \
            (self.device_permissions(target) if target else {})
        payload = {
            "type": "capability_update",
            "deviceId": target,
            "permissions": perms or {},
            "denied": list(denied or []),
        }
        sent = 0
        for _sid, s in self.hub.all():
            if s.closed:
                continue
            try:
                if target and self._session_device_id(s) not in ("", target):
                    continue
                if s.send_json(payload):
                    sent += 1
            except Exception:
                continue
        return sent

    def clipboard_history_payload(self, limit=50):
        """供界面/HTTP 复用：最近 N 条剪贴板历史。"""
        store = self._clipboard_store()
        if store is None:
            return {"type": "clipboard_history", "items": [], "since": 0, "count": 0}
        try:
            return store.sync_payload(limit)
        except Exception:
            return {"type": "clipboard_history", "items": [], "since": 0, "count": 0}

    def notification_list(self, limit=100):
        """供界面复用：通知中心列表（不可用时退回内存缓冲区）。"""
        center = self._notification_store()
        if center is None:
            return self.recent_notifications(limit)
        try:
            return center.list(limit)
        except Exception:
            return self.recent_notifications(limit)

    def kick_session(self, sid):
        """从电脑端强制断开某台设备"""
        for s_sid, s in self.hub.all():
            if s_sid != sid:
                continue
            token = s.meta.get("token") or ""
            try:
                s.send_json({"type": "kick", "message": "电脑端已断开此设备"})
            except Exception:
                pass
            try:
                s.close(4000, "kicked by pc")
            except Exception:
                pass
            self.hub.remove(s_sid)
            # 断开后立即吊销 token：旧 token 不能再走 HTTP 收发消息
            if token:
                try:
                    self.pairing.revoke(token)
                except Exception:
                    pass
            self.connected_clients = [c for c in self.connected_clients
                                      if c.get("sid") != s_sid]
            if getattr(self, "_mic_owner", None) is s:
                try:
                    if self.mic is not None and self.mic.is_active():
                        self.mic.stop()
                except Exception:
                    pass
                self._mic_owner = None
            self._notify("disconnected", "已断开")
            return True
        return False

    def _clear_mic_trust(self):
        """吊销设备后清空麦克风免确认记录，重新配对必须再次确认。"""
        if self._mic_trusted:
            self._mic_trusted.clear()
            self._save_mic_trust()

    def revoke_paired(self, token_id):
        """从「已配对设备」里移除一条，并踢掉使用该 token 的在线连接"""
        token = self.pairing.revoke_by_prefix(token_id)
        if not token:
            return False, "该配对记录已不存在"
        self._clear_mic_trust()
        for sid, s in list(self.hub.all()):
            if s.meta.get("token") == token:
                self.kick_session(sid)
        return True, "已移除该设备"

    def revoke_all_paired(self):
        """移除全部配对设备，并立即断开所有在线通道（含蓝牙）"""
        self.pairing.revoke_all()      # 回调里同步关闭所有 WS/BS 会话
        self._clear_mic_trust()
        if self.bluetooth is not None:
            try:
                self.bluetooth.revoke_all()
            except Exception:
                pass
        return True, "已移除全部配对设备"

    # ---------- 状态 ----------

    def get_status(self):
        return {
            "running": self._running,
            "discovery": self.discovery.is_running(),
            "clients": self.hub.count(),
            "devices": list(self.connected_clients),
            "pair_code": self.get_pair_code(),
            "paired": self.pairing.paired_devices(),
            "clipboard_sync": self.clipboard_sync_enabled,
            "notifications": len(self.notifications),
            "bluetooth": self.bluetooth_status(),
        }

    def recent_notifications(self, limit=50):
        return list(reversed(self.notifications[-limit:]))

    def recent_clipboard(self, limit=50):
        return list(reversed(self.clipboard_log[-limit:]))
