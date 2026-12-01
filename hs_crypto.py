# -*- coding: utf-8 -*-
r"""
hs_crypto -- 合枢 HS 链路协议 v2 的加密原语（纯标准库）

严格遵循 PROTOCOL_V2_SPEC.md：
  * b64url 无填充
  * HMAC-SHA256 计数器模式流加密 + 独立 HMAC 标签（Encrypt-then-MAC）
  * HTTP 请求签名（seq / ts / nonce / body sha256）
  * UDP canonical JSON + HMAC
  * HKDF-like 密钥派生

安全说明
--------
项目约束是零第三方依赖，因此不使用 AES-GCM。这里用 HMAC-SHA256(CTR) 生成
密钥流，再用独立 HMAC-SHA256 标签做完整性保护，等价于 Encrypt-then-MAC：
机密性与完整性都由 SHA-256 的 PRF 性质保证。标签取前 16 字节（128 bit），
足以抵御在线伪造。seq 严格单调，重放/乱序/篡改一律拒绝。

所有函数均可在非 Windows 环境单测。
"""

import base64
import hashlib
import hmac
import json
import threading
import time


class CryptoError(Exception):
    """解密、校验失败。调用方必须立即断开连接。"""


# ==================== b64url ====================

def b64url_encode(raw):
    """bytes -> 标准 Base64 的 urlsafe 变体，去掉末尾 '='"""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return base64.urlsafe_b64encode(raw or b"").decode("ascii").rstrip("=")


def b64url_decode(text):
    """b64url -> bytes；损坏输入抛 CryptoError"""
    if not text:
        return b""
    if isinstance(text, bytes):
        try:
            text = text.decode("ascii")
        except Exception:
            raise CryptoError("invalid base64url input")
    s = str(text).strip()
    if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
           for c in s):
        raise CryptoError("invalid base64url character")
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except Exception:
        raise CryptoError("invalid base64url input")


# ==================== HKDF-like 派生 ====================

def hkdf_like(master, info, length=32, salt=b"HeShuHS-v2-HKDF-SALT"):
    """HKDF（extract + expand），只用 hmac/sha256。返回 bytes。"""
    if isinstance(master, str):
        master = master.encode("utf-8")
    if isinstance(info, str):
        info = info.encode("utf-8")
    length = int(length)
    if length < 0 or length > 255 * 32:
        raise CryptoError("invalid derived key length")
    prk = hmac.new(salt or b"", master or b"", hashlib.sha256).digest()
    out = bytearray()
    block = b""
    counter = 1
    while len(out) < length:
        block = hmac.new(prk, block + (info or b"") + bytes([counter]),
                         hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def token_key(token, context=b"hs-http-v2"):
    """token(b64url 或 str/bytes) -> 上下文隔离后的会话密钥"""
    raw = b64url_decode(token) if _looks_b64url(token) else (
        token.encode("utf-8") if isinstance(token, str) else (token or b""))
    return hkdf_like(raw, context)


def _looks_b64url(value):
    if not value:
        return False
    s = value if isinstance(value, str) else ""
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    return all(c in allowed for c in s)


def derive_pair_material(token, key, nonce, udp_secret=""):
    """
    二维码素材规范化。严格按协议：帧加密与 HTTP 签名都直接使用二维码里的
    key32 / nonce16 原文（不做额外派生）；udp_secret 亦为原文。
    返回的 seed 仅作为额外上下文备用，不参与协议规定的 HMAC 输入。
    """
    token_raw = token if isinstance(token, (bytes, bytearray)) else b64url_decode(token)
    key_raw = key if isinstance(key, (bytes, bytearray)) else b64url_decode(key)
    nonce_raw = nonce if isinstance(nonce, (bytes, bytearray)) else b64url_decode(nonce)
    udp_raw = (udp_secret if isinstance(udp_secret, (bytes, bytearray))
               else b64url_decode(udp_secret)) if udp_secret else b""
    return {
        "frame_key": bytes(key_raw),
        "frame_nonce": bytes(nonce_raw),
        "http_key": bytes(key_raw),
        "udp_key": bytes(udp_raw),
        "seed": hkdf_like(bytes(token_raw) + bytes(key_raw), b"pair-seed"),
    }


# ==================== 流加密封包 ====================

def derive_conn_material(key, nonce, conn_nonce):
    """
    为单条连接派生独立的帧密钥/随机数。

    二维码里的 key/nonce 是长期凭据；如果每条连接都直接用它并从 seq=1 开始，
    同一把钥匙流会在多次重连间重复（两次一密）。客户端在握手时生成 16 字节
    随机 conn_nonce，双方用 HKDF 派生本连接专用材料，即可保证连接间隔离。
    """
    conn = bytes(conn_nonce or b"")
    if len(conn) != 16:
        raise CryptoError("connection nonce must be 16 bytes")
    key = bytes(key)
    nonce = bytes(nonce)
    if len(key) < 16 or len(nonce) < 8:
        raise CryptoError("frame key/nonce too short")
    conn_key = hkdf_like(key, b"hs-conn-key|" + conn)
    conn_nonce2 = hkdf_like(nonce, b"hs-conn-nonce|" + conn, length=16)
    return conn_key, conn_nonce2


def stream(key, nonce, seq, length):
    """HMAC-SHA256 计数器模式密钥流（PROTOCOL_V2_SPEC 2.1）"""
    if length <= 0:
        return b""
    seq = int(seq)
    nonce = bytes(nonce)
    blocks = (length + 31) // 32
    out = bytearray()
    for i in range(blocks):
        msg = b"HS-ENC|" + nonce + seq.to_bytes(8, "big") + i.to_bytes(4, "big")
        out.extend(hmac.new(key, msg, hashlib.sha256).digest())
    return bytes(out[:length])


def _xor(data, keystream):
    return bytes(a ^ b for a, b in zip(data, keystream))


def seal_bytes(plaintext, key, nonce, seq):
    """封包，返回 b64url(seq||ciphertext||tag) 的 bytes（ASCII）"""
    seq = int(seq)
    if seq < 1 or seq > 0xFFFFFFFFFFFFFFFF:
        raise CryptoError("seq out of range")
    plaintext = bytes(plaintext or b"")
    ciphertext = _xor(plaintext, stream(key, nonce, seq, len(plaintext)))
    mac_msg = b"HS-MAC|" + bytes(nonce) + seq.to_bytes(8, "big") + ciphertext
    tag = hmac.new(key, mac_msg, hashlib.sha256).digest()[:16]
    return b64url_encode(seq.to_bytes(8, "big") + ciphertext + tag).encode("ascii")


def open_bytes(blob, key, nonce, expected_seq):
    """解包；失败一律抛 CryptoError（长度/seq/tag/编码）"""
    expected_seq = int(expected_seq)
    if expected_seq < 1:
        raise CryptoError("seq out of range")
    try:
        raw = b64url_decode(blob)
    except Exception:
        raise CryptoError("decode failed")
    if len(raw) < 25:
        raise CryptoError("blob too short")
    seq = int.from_bytes(raw[:8], "big")
    ciphertext = raw[8:-16]
    tag = raw[-16:]
    if seq != expected_seq:
        raise CryptoError("seq mismatch (replay or out of order)")
    mac_msg = b"HS-MAC|" + bytes(nonce) + seq.to_bytes(8, "big") + ciphertext
    expect = hmac.new(key, mac_msg, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(tag, expect):
        raise CryptoError("tag mismatch")
    return _xor(ciphertext, stream(key, nonce, seq, len(ciphertext)))


class HsCrypto:
    """
    有状态的封包器：每个通信方向一个实例，seq 从 1 开始且严格递增。

      box = HsCrypto(key32, nonce16)
      wire = box.seal({"type": "ping"})       # 自动使用并递增发送 seq
      obj = box.open(wire)                    # 自动校验并递增接收 seq

    也可以显式传 seq（用于测试向量或自定义计数）：
      box.seal(data, seq=7)
      obj = box.open(blob, expected_seq=7)
    """

    def __init__(self, key, nonce):
        self.key = bytes(key)
        if len(self.key) < 16:
            raise CryptoError("frame key too short")
        self.nonce = bytes(nonce)
        if len(self.nonce) < 8:
            raise CryptoError("frame nonce too short")
        self.tx_seq = 1
        self.rx_seq = 1
        self._lock = threading.Lock()

    def seal(self, plaintext=None, seq=None, json_obj=None):
        """seal(bytes 或可 JSON 序列化对象) -> b64url ASCII bytes"""
        if json_obj is not None:
            plaintext = json.dumps(json_obj, ensure_ascii=False,
                                   separators=(",", ":")).encode("utf-8")
        elif isinstance(plaintext, str):
            plaintext = plaintext.encode("utf-8")
        elif not isinstance(plaintext, (bytes, bytearray)):
            plaintext = json.dumps(plaintext, ensure_ascii=False,
                                   separators=(",", ":")).encode("utf-8")
        with self._lock:
            if seq is None:
                seq = self.tx_seq
                self.tx_seq += 1
            elif int(seq) >= self.tx_seq:
                self.tx_seq = int(seq) + 1
        return seal_bytes(plaintext, self.key, self.nonce, seq)

    def open(self, blob, expected_seq=None):
        """open(b64url bytes) -> plaintext bytes；自动推进 rx_seq"""
        with self._lock:
            if expected_seq is None:
                expected_seq = self.rx_seq
            plain = open_bytes(blob, self.key, self.nonce, expected_seq)
            self.rx_seq = int(expected_seq) + 1
            return plain

    def open_json(self, blob, expected_seq=None):
        """解包并 json.loads；失败抛 CryptoError"""
        return json.loads(self.open(blob, expected_seq).decode("utf-8"))


# ==================== HTTP 签名 ====================

def http_signature(key, method, path, ts, nonce, seq, body):
    """按规范计算 sig（hex 字符串）"""
    body_hex = hashlib.sha256(body or b"").hexdigest()
    msg = "HSHTTP|%s|%s|%s|%s|%s|%s" % (
        str(method or "").upper(), path, ts, nonce, seq, body_hex)
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def http_sign_header(key, method, path, body=b"", seq=None, ts=None, nonce=None):
    """客户端辅助：生成 X-HS-Sig 值，返回 (header, seq, ts, nonce)"""
    seq = int(seq or 1)
    ts = int(ts if ts is not None else time.time())
    nonce = nonce or __import__("secrets").token_hex(16)
    sig = http_signature(key, method, path, ts, nonce, seq, body)
    return ("%d;%d;%s;%s" % (seq, ts, nonce, sig), seq, ts, nonce)


def parse_http_sig(header):
    """解析 X-HS-Sig；失败抛 CryptoError"""
    if not header:
        raise CryptoError("missing signature")
    parts = str(header).strip().split(";")
    if len(parts) != 4:
        raise CryptoError("malformed signature")
    try:
        seq = int(parts[0])
        ts = int(parts[1])
    except Exception:
        raise CryptoError("malformed signature fields")
    nonce, sig = parts[2].strip(), parts[3].strip().lower()
    if seq < 1 or len(nonce) < 8 or len(sig) != 64:
        raise CryptoError("malformed signature fields")
    return seq, ts, nonce, sig


def verify_http_sig(header, key, method, path, body, last_seq=0,
                    now=None, tolerance=300, seen_nonces=None,
                    body_sha256=None):
    """
    无状态校验。返回 (ok, seq, reason)；成功时调用方负责推进 last_seq / nonce。
    校验顺序：格式 -> 时钟 -> nonce -> seq -> HMAC 常量时间比较。
    body_sha256: 可选，提前计算好的 body SHA-256 hex（流式上传用）。
    """
    try:
        seq, ts, nonce, sig = parse_http_sig(header)
    except CryptoError as e:
        return False, 0, str(e)
    now = int(time.time() if now is None else now)
    if abs(now - ts) > int(tolerance):
        return False, seq, "timestamp out of window"
    if seen_nonces is not None and nonce in seen_nonces:
        return False, seq, "nonce replay"
    if seq <= int(last_seq or 0):
        return False, seq, "seq not increasing"
    body_hex = body_sha256 or hashlib.sha256(body or b"").hexdigest()
    msg = "HSHTTP|%s|%s|%s|%s|%s|%s" % (
        str(method or "").upper(), path, ts, nonce, seq, body_hex)
    expect = hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return False, seq, "signature mismatch"
    return True, seq, ""


class HttpSignatureVerifier:
    """
    有状态校验器：每个 token 独立维护 last_seq 与 10 分钟 nonce 缓存。
    线程安全；校验通过前不执行任何业务逻辑。
    """

    NONCE_TTL = 600.0

    def __init__(self, nonce_ttl=None):
        self._ttl = float(nonce_ttl or self.NONCE_TTL)
        self._last = {}
        self._nonces = {}
        self._lock = threading.Lock()

    def last_seq(self, token):
        with self._lock:
            return int(self._last.get(token or "", 0))

    def reset(self, token=None):
        with self._lock:
            if token is None:
                self._last.clear()
                self._nonces.clear()
            else:
                self._last.pop(token, None)

    def verify(self, token, header, key, method, path, body, now=None,
               body_sha256=None):
        """返回 (ok, seq, reason)；成功后推进 seq 与 nonce 缓存"""
        now_ts = time.time() if now is None else now
        with self._lock:
            for n, exp in list(self._nonces.items()):
                if exp < now_ts:
                    self._nonces.pop(n, None)
            ok, seq, reason = verify_http_sig(
                header, key, method, path, body,
                last_seq=self._last.get(token or "", 0), now=now_ts,
                seen_nonces=self._nonces, body_sha256=body_sha256)
            if not ok:
                return False, seq, reason
            self._last[token or ""] = seq
            self._nonces[parse_http_sig(header)[2]] = now_ts + self._ttl
            return True, seq, ""


# ==================== UDP ====================

def canonical_json(obj):
    """PROTOCOL_V2_SPEC 4 的 canonical_json（UTF-8 bytes）"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def udp_mac(obj, key):
    """对除 mac 外的全部字段计算 canonical HMAC（取 32 位 hex）"""
    if not isinstance(obj, dict):
        raise CryptoError("udp message must be dict")
    clone = {k: v for k, v in obj.items() if k != "mac"}
    return hmac.new(key, canonical_json(clone), hashlib.sha256).hexdigest()[:32]


def udp_sign(obj, key):
    """返回带 v=2 / mac 的新 dict（不修改入参）"""
    if not isinstance(obj, dict):
        raise CryptoError("udp message must be dict")
    out = dict(obj)
    out.pop("mac", None)
    out["v"] = 2
    out["mac"] = udp_mac(out, key)
    return out


def udp_verify(obj, key):
    """校验 v=2 与 mac；无 mac / 版本错误 / 篡改一律 False"""
    if not isinstance(obj, dict) or obj.get("v") != 2:
        return False
    mac = obj.get("mac")
    if not isinstance(mac, str) or len(mac) != 32:
        return False
    try:
        expect = udp_mac(obj, key)
    except Exception:
        return False
    return hmac.compare_digest(mac.lower(), expect)


def udp_payload(obj, key):
    """签名并序列化为 UDP 报文字节"""
    return json.dumps(udp_sign(obj, key), ensure_ascii=False).encode("utf-8")
