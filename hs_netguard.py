# -*- coding: utf-8 -*-
"""
hs_netguard —— 合枢 HS 网络与文件名安全护栏（纯标准库）

提供：
  · host_ok / origin_ok：防 DNS Rebinding 与跨站写入
  · RateLimiter：配对码 / PIN 失败限流
  · secrets_compare：常数时间比较
  · is_lan_ip：局域网、Tailscale/CGNAT、IPv6 ULA 判定
  · safe_filename_v2：路径穿越、Windows 保留设备名、双向控制符清洗
  · unique_target：循环查重，避免同秒同名覆盖
  · disk_ok：上传前磁盘余量检查

设计原则：失败关闭、零第三方依赖、可在非 Windows 上单测。
"""

import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import threading
import time
from collections import deque

_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
_ip_cache = {"ts": 0.0, "ips": set()}
_ip_lock = threading.Lock()


def strip_host(value):
    """从 Host / Origin / Referer 里取出小写主机名（去掉协议、端口、路径）"""
    if not value:
        return ""
    v = str(value).strip()
    if "://" in v:
        v = v.split("://", 1)[1]
    v = v.split("/", 1)[0]
    if v.startswith("["):
        v = v[1:v.find("]")] if "]" in v else v[1:]
    elif v.count(":") == 1:
        v = v.split(":", 1)[0]
    v = v.split("%", 1)[0]          # IPv6 zone id
    return v.strip().lower()


# 兼容旧调用
_strip_host = strip_host


def machine_ips(refresh=False):
    """本机 IP 集合（缓存 30 秒；含 IPv4/IPv6，失败时返回空集）"""
    with _ip_lock:
        now = time.time()
        if not refresh and now - _ip_cache["ts"] < 30 and _ip_cache["ips"]:
            return set(_ip_cache["ips"])
        ips = set()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 80))
                ips.add(s.getsockname()[0])
            finally:
                s.close()
        except Exception:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None):
                ips.add(info[4][0].split("%")[0])
        except Exception:
            pass
        ips.discard("0.0.0.0")
        ips.discard("")
        _ip_cache.update(ts=now, ips=ips)
        return set(ips)


def local_aliases(extra=()):
    """本机可用主机名集合：主机名、FQDN、.local、IP、调用方额外项"""
    out = set(_LOCAL_NAMES)
    out.update(str(i).lower() for i in extra if i)
    out.update(str(i).split("%")[0].lower() for i in machine_ips())
    try:
        name = socket.gethostname().lower()
        if name:
            out.add(name)
            out.add(name + ".local")
        fqdn = socket.getfqdn().lower()
        if fqdn:
            out.add(fqdn)
    except Exception:
        pass
    return {i for i in out if i}


def host_ok(host_header, extra=()):
    """Host 必须是本机名/本机地址/调用方允许的地址"""
    host = strip_host(host_header)
    if not host:
        return False
    return host in local_aliases(extra)


def origin_ok(headers, extra=()):
    """
    浏览器写请求的 Origin/Referer 必须指向本机（或调用方明确允许的主机）。
    Origin: null 视为不可信（sandboxed iframe / file://）。
    """
    for key in ("Origin", "Referer"):
        val = headers.get(key)
        if not val:
            continue
        if str(val).strip().lower() == "null":
            return False
        if not host_ok(val, extra):
            return False
    return True


class RateLimiter:
    """简单滑动窗口：window 秒内失败超过 max_fails 次即拒绝"""

    def __init__(self, max_fails=5, window=60.0):
        self.max_fails = int(max_fails)
        self.window = float(window)
        self._fails = {}
        self._lock = threading.Lock()

    def allow(self, key):
        with self._lock:
            dq = self._fails.get(key)
            if not dq:
                return True
            now = time.time()
            while dq and now - dq[0] > self.window:
                dq.popleft()
            return len(dq) < self.max_fails

    def note_failure(self, key):
        with self._lock:
            dq = self._fails.setdefault(key, deque())
            dq.append(time.time())
            return len(dq) == self.max_fails

    def note_success(self, key):
        with self._lock:
            self._fails.pop(key, None)


PAIR_LIMITER = RateLimiter(max_fails=5, window=60.0)
PIN_LIMITER = RateLimiter(max_fails=8, window=60.0)
# 全局兜底：防止通过轮换来源 IP 绕过单 IP 限流
PAIR_GLOBAL_LIMITER = RateLimiter(max_fails=30, window=60.0)
PIN_GLOBAL_LIMITER = RateLimiter(max_fails=60, window=60.0)


def secrets_compare(a, b):
    try:
        return hmac.compare_digest(str(a or ""), str(b or ""))
    except Exception:
        return False


_V4_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "100.64.0.0/10")]
_V6_NETS = [ipaddress.ip_network(n) for n in ("::1/128", "fe80::/10", "fc00::/7")]


def is_lan_ip(ip):
    """局域网 / 本机 / Tailscale CGNAT / IPv6 ULA 判定"""
    if not ip:
        return False
    ip = str(ip).split("%")[0]
    if ip == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        mapped = addr.ipv4_mapped
        if mapped is not None:
            addr = mapped
        else:
            return any(addr in n for n in _V6_NETS)
    return any(addr in n for n in _V4_NETS)


_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    "COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}
_BIDI = {ord(c): None for c in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f"}


def safe_filename_v2(name):
    """文件名清洗：路径穿越、非法字符、保留设备名、双向控制符、长度"""
    if not name:
        return "unknown"
    name = str(name).replace("\\", "/").split("/")[-1]
    name = name.translate(_BIDI)
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    name = name.strip(" .")
    if not name or name in (".", ".."):
        return "unknown"
    stem = name.split(".")[0].upper()
    if stem in _RESERVED:
        name = "_" + name
    if len(name) > 180:
        stem_, ext = os.path.splitext(name)
        name = stem_[:170] + ext[:10]
    return name


def unique_target(directory, name):
    """在目录里找不冲突的文件名：a.txt -> a (1).txt -> ..."""
    base, ext = os.path.splitext(name)
    target = os.path.join(directory, name)
    i = 1
    while os.path.exists(target) and i <= 10000:
        target = os.path.join(directory, "%s (%d)%s" % (base, i, ext))
        i += 1
    if os.path.exists(target):
        target = os.path.join(directory, "%s_%d%s" % (base, time.time_ns(), ext))
    return target


def disk_ok(directory, need_bytes=0, reserve=512 * 1024 * 1024):
    """上传前检查剩余空间；无法读取时放行（不因系统接口异常阻断传输）"""
    try:
        usage = shutil.disk_usage(directory)
        return usage.free > reserve + int(need_bytes or 0)
    except Exception:
        return True


# ==================== v2 配置：默认 PIN / UDP 密钥 / 兼容模式 ====================
#
# 全部落盘在 %LOCALAPPDATA%\HeShuHS\config.json。测试可通过改写
# LOCALAPPDATA 环境变量指向临时目录。只使用标准库。

CONFIG_APP_DIR = "HeShuHS"
CONFIG_FILE = "config.json"
PIN_LENGTH = 16
PIN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉易混淆字符
DEFAULT_UPLOAD_QUOTA = 4 * 1024 * 1024 * 1024        # 4 GB 总上传配额
LEGACY_WARNING = "兼容模式仅用于调试，存在明文风险"


def config_path():
    r"""%LOCALAPPDATA%\HeShuHS\config.json（非 Windows 回退 USERPROFILE）"""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.environ.get("USERPROFILE") or os.path.expanduser("~"),
        "AppData", "Local")
    return os.path.join(base, CONFIG_APP_DIR, CONFIG_FILE)


def load_config():
    """读取配置；不存在或损坏时返回 {}（永不抛异常）"""
    try:
        with open(config_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(patch):
    """合并写入配置，返回合并后的 dict；失败时返回已合并的内存值"""
    data = load_config()
    data.update(patch or {})
    path = config_path()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.replace(tmp, path)
        except Exception:
            os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
    return data


def make_pin(length=PIN_LENGTH):
    """生成 16 位随机 PIN（ secrets，非伪随机 ）"""
    return "".join(secrets.choice(PIN_ALPHABET) for _ in range(int(length)))


def ensure_default_pin():
    """首次启动（配置里没有 pin 键）生成并持久化 PIN；已存在则原样返回"""
    cfg = load_config()
    if "pin" in cfg:
        return str(cfg.get("pin") or "")
    pin = make_pin()
    save_config({"pin": pin})
    return pin


def get_pin():
    """读取当前 PIN（不存在时自动生成并落盘）"""
    return ensure_default_pin()


def set_pin(pin):
    """设置跨网络访问码；留空表示仅允许局域网（局域网始终免码）。"""
    pin = "" if pin is None else str(pin).strip()
    if pin and (len(pin) > 64 or not pin.isalnum()):
        return False, "PIN 只支持字母数字且不超过 64 位"
    save_config({"pin": pin})
    return True, pin


def get_udp_secret():
    """每安装持久保存的 32 字节 UDP HMAC 密钥（b64url 字符串）"""
    from hs_crypto import b64url_encode, b64url_decode
    cfg = load_config()
    raw = str(cfg.get("udp_secret") or "")
    if raw:
        try:
            if len(b64url_decode(raw)) >= 32:
                return raw
        except Exception:
            pass
    raw = b64url_encode(secrets.token_bytes(32))
    save_config({"udp_secret": raw})
    return raw


def get_udp_secret_bytes():
    from hs_crypto import b64url_decode
    return b64url_decode(get_udp_secret())


def allow_legacy():
    """v1 兼容开关，默认 false；只有显式写入 true 才打开"""
    return bool(load_config().get("allow_legacy", False))


def set_allow_legacy(value):
    save_config({"allow_legacy": bool(value)})
    return bool(value)


def legacy_warning():
    """UI 兼容模式警告文案（供主控集成）"""
    return LEGACY_WARNING


def bind_address(pin=None):
    """绑定所有网卡：同一局域网直接可用；公网访问仍由 allow_wan + PIN 把关。"""
    return "0.0.0.0"


def udp_discovery_allowed(pin=None):
    """局域网发现不依赖访问码。"""
    return True


def upload_quota_bytes():
    """总上传配额（可写配置 upload_quota_bytes 覆盖）"""
    try:
        value = int(load_config().get("upload_quota_bytes") or DEFAULT_UPLOAD_QUOTA)
        return value if value > 0 else DEFAULT_UPLOAD_QUOTA
    except Exception:
        return DEFAULT_UPLOAD_QUOTA


def set_upload_quota_bytes(value):
    value = int(value)
    if value <= 0:
        return False, "配额必须为正数"
    save_config({"upload_quota_bytes": value})
    return True, value


def same_subnet(ip1, ip2, prefix=24):
    """宽松 IP 绑定：同 IP 或同一 /24（IPv6 /64）内允许"""
    if not ip1 or not ip2:
        return False
    try:
        a = ipaddress.ip_address(str(ip1).split("%")[0])
        b = ipaddress.ip_address(str(ip2).split("%")[0])
        # IPv4-mapped IPv6（::ffff:192.168.1.5）与 IPv4 视为同网段
        if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
            a = a.ipv4_mapped
        if isinstance(b, ipaddress.IPv6Address) and b.ipv4_mapped:
            b = b.ipv4_mapped
    except ValueError:
        return False
    if a.version != b.version:
        return False
    if a == b:
        return True
    bits = int(prefix) if prefix else (24 if a.version == 4 else 64)
    return ipaddress.ip_network("%s/%d" % (a, bits), strict=False) == \
           ipaddress.ip_network("%s/%d" % (b, bits), strict=False)


def safe_resolve_under(base, name):
    """
    下载/预览路径校验：拒绝符号链接、junction（Windows）以及 realpath 越界。
    合法时返回解析后的绝对路径，否则返回 None。
    """
    if not base or not name:
        return None
    safe = safe_filename_v2(name)
    candidate = os.path.join(base, safe)
    if os.path.islink(candidate):
        return None
    try:
        if os.path.isjunction(candidate):
            return None
    except Exception:
        pass
    base_real = os.path.realpath(base)
    real = os.path.realpath(candidate)
    try:
        if os.path.commonpath([base_real, real]) != base_real:
            return None
    except Exception:
        return None
    if not os.path.isfile(real):
        return None
    return real


def firewall_guide(port, exe_path=""):
    """
    首次启动防火墙引导 API：返回可直接展示给用户的 netsh 命令，不执行任何命令。
    主控可决定自动提权执行或让用户手动复制。
    """
    port = int(port)
    exe = exe_path or os.environ.get("HS_EXE_PATH") or "C:\\Program Files\\合枢HS\\合枢HS.exe"
    rule = "HeShuHS 传输服务 TCP %d" % port
    return {
        "port": port,
        "commands": [
            'netsh advfirewall firewall add rule name="%s" dir=in action=allow '
            'protocol=TCP localport=%d profile=private program="%s"'
            % (rule, port, exe),
        ],
        "remove": 'netsh advfirewall firewall delete rule name="%s"' % rule,
        "note": ("仅在用户确认后执行；规则限定专用网络与程序路径，"
                 "不要对 0.0.0.0/公网 profile 开放。"),
    }
