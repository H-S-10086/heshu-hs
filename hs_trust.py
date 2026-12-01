# -*- coding: utf-8 -*-
"""设备信任库（T10）：把"这台手机被允许做什么"落到本地 JSON。

设计要点
--------
* 设备 ID 一律以 SHA-256 摘要存储：调用方可传 Android ``ANDROID_ID`` 原文，
  本模块取 SHA-256 前 16 字节（32 位十六进制）落盘，原文不落盘。
* token 只存前缀（默认 8 位），完整 token 仍由 ``link_service.PairingManager``
  持有；trust.json 里出现完整 token 视为泄露面，因此从不写入。
* 首次 ``bind()`` 视为新设备：写入默认权限并触发 ``on_new_device(record)``。
* 吊销是粘性的：再次 ``bind()`` 不会自动解封，只有主控在"用户确认配对成功"
  时显式传 ``reactivate=True`` 才恢复访问。
* 所有读写都在 RLock 内完成，写盘复用 ``hs_atomic`` 的原子写。
* 旧文件（列表形、``devices`` 映射、``paired_devices``）自动迁移；
  记录内未知字段直接丢弃，避免旧版本字段无限膨胀。

主控接入（main.py，可选）
------------------------
    import hs_trust
    app.trust_store = hs_trust.TrustStore(on_new_device=lambda rec: ...)
    app.trust_store.bind(token, device_id, name, ip)
    app.trust_store.is_allowed(device_id, "clipboard")

只依赖标准库与 ``hs_atomic``。
"""

import hashlib
import os
import threading
import time

import hs_atomic

SCHEMA_VERSION = 2

PERMISSION_KEYS = ("files", "clipboard", "notifications", "mic", "remote")
DEFAULT_PERMISSIONS = {
    "files": True,
    "clipboard": True,
    "notifications": True,
    "mic": True,
    "remote": True,
}

TOKEN_PREFIX_LEN = 8
DEVICE_ID_HEX_LEN = 32          # SHA-256 前 16 字节
MAX_DEVICES = 200
MAX_NAME = 64
MAX_IP = 45

_RECORD_FIELDS = ("device_id", "name", "ip", "last_seen", "bound_at",
                  "permissions", "token_prefix", "revoked")


def state_dir():
    """``%LOCALAPPDATA%\\HeShuHS``（每次调用重读环境，便于测试隔离）。"""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"),
            "AppData", "Local")
    return os.path.join(local, "HeShuHS")


def default_path():
    return os.path.join(state_dir(), "trust.json")


def normalize_device_id(raw):
    """把任意设备标识转成 32 位十六进制摘要；空值返回空串。

    已经是 32 位十六进制的值原样返回，避免二次哈希导致 id 漂移。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    low = text.lower()
    if len(low) == DEVICE_ID_HEX_LEN and all(c in "0123456789abcdef" for c in low):
        return low
    return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()[:DEVICE_ID_HEX_LEN]


def token_prefix(token, length=TOKEN_PREFIX_LEN):
    """token 只保留前缀用于界面识别。"""
    return str(token or "")[:max(0, int(length or 0))]


def _clean_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return bool(default)


def _clean_float(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if number < 0 or number != number:      # NaN 也算非法
        return float(default)
    return number


def _clean_text(value, limit):
    return str(value or "").strip()[:limit]


def _clean_permissions(value):
    """只保留五个已知能力，且强制为布尔；缺省项回落到默认权限。"""
    out = dict(DEFAULT_PERMISSIONS)
    if isinstance(value, dict):
        for key in PERMISSION_KEYS:
            if key in value:
                out[key] = _clean_bool(value.get(key), DEFAULT_PERMISSIONS[key])
    return out


def _clean_record(raw, fallback_id=""):
    """清洗一条设备记录；返回 (record 或 None, 是否有字段被丢弃/改写)。"""
    if not isinstance(raw, dict):
        return None, True
    changed = False
    source_id = raw.get("device_id")
    if not source_id:
        for legacy in ("id", "android_id", "device", "udid"):
            if raw.get(legacy):
                source_id = raw.get(legacy)
                changed = True
                break
    if not source_id:
        source_id = fallback_id
    device_id = normalize_device_id(source_id)
    if not device_id:
        return None, True

    name = _clean_text(raw.get("name") or raw.get("device_name"), MAX_NAME)
    if "device_name" in raw:
        changed = True
    ip = _clean_text(raw.get("ip") or raw.get("addr"), MAX_IP)
    if "addr" in raw:
        changed = True
    last_seen = _clean_float(raw.get("last_seen") or raw.get("seen_at"), time.time())
    if "seen_at" in raw:
        changed = True
    bound_at = _clean_float(raw.get("bound_at") or raw.get("paired_at"), last_seen)
    if "paired_at" in raw:
        changed = True

    perms = _clean_permissions(raw.get("permissions") or raw.get("perms"))
    if "perms" in raw:
        changed = True

    prefix = raw.get("token_prefix")
    if not prefix:
        token = raw.get("token")
        if token:
            prefix = token_prefix(token)
            changed = True
    prefix = _clean_text(prefix, TOKEN_PREFIX_LEN + 8)

    revoked = _clean_bool(raw.get("revoked"), False)

    record = {
        "device_id": device_id,
        "name": name,
        "ip": ip,
        "last_seen": last_seen,
        "bound_at": bound_at,
        "permissions": perms,
        "token_prefix": prefix,
        "revoked": revoked,
    }
    for key in raw:
        if key not in _RECORD_FIELDS and key not in (
                "id", "android_id", "device", "udid", "device_name", "addr",
                "seen_at", "paired_at", "perms", "token"):
            changed = True
    return record, changed


def _parse_store(raw):
    """把任意历史结构解析成 {device_id: record}；返回 (records, changed)。"""
    records, changed, items = {}, False, []
    legacy_mic = False

    if isinstance(raw, list):
        items = [(None, item) for item in raw]
        changed = True
    elif isinstance(raw, dict):
        source = raw.get("devices")
        if isinstance(source, list):
            items = [(None, item) for item in source]
            if any(k not in ("schema_version", "updated", "devices") for k in raw):
                changed = True
        elif isinstance(source, dict):
            items = list(source.items())
            changed = True
        else:
            for legacy in ("paired_devices", "trusted", "paired"):
                candidate = raw.get(legacy)
                if isinstance(candidate, list):
                    items = [(None, item) for item in candidate]
                    changed = True
                    break
                if isinstance(candidate, dict):
                    items = list(candidate.items())
                    changed = True
                    break
            if not items and (raw.get("device_id") or raw.get("id")):
                items = [(None, raw)]
                changed = True
        try:
            old_version = int(raw.get("schema_version") or 0)
            if old_version != SCHEMA_VERSION:
                changed = True
            # v1 默认关闭麦克风，导致老设备升级后仍然无法使用；v2 一次性放开，
            # 之后用户仍可在「设备信任」页手动关闭。
            legacy_mic = old_version < 2
        except (TypeError, ValueError):
            changed = True
            legacy_mic = True
    elif raw is not None:
        changed = True

    for fallback_id, item in items:
        record, dropped = _clean_record(item, fallback_id or "")
        if dropped:
            changed = True
        if record is None:
            continue
        if legacy_mic:
            record["permissions"]["mic"] = True
        existing = records.get(record["device_id"])
        if existing is None or record["last_seen"] >= existing["last_seen"]:
            records[record["device_id"]] = record
    return records, changed


class TrustStore(object):
    """线程安全的设备信任库；磁盘异常不抛给界面。"""

    SCHEMA_VERSION = SCHEMA_VERSION
    DEFAULT_PERMISSIONS = dict(DEFAULT_PERMISSIONS)

    def __init__(self, path=None, on_new_device=None):
        self.path = os.path.abspath(os.fspath(path) if path else default_path())
        self.on_new_device = on_new_device
        self._lock = threading.RLock()
        self._records = {}
        self.load()

    # ------------------------------------------------------------------
    # 读写
    # ------------------------------------------------------------------

    def load(self):
        raw = hs_atomic.read_json(self.path, None)
        records, changed = _parse_store(raw)
        with self._lock:
            self._records = records
        if changed:
            self.save()
        return self

    reload = load

    def save(self):
        with self._lock:
            rows = sorted(self._records.values(),
                          key=lambda r: r.get("last_seen") or 0, reverse=True)
            data = {
                "schema_version": SCHEMA_VERSION,
                "updated": time.time(),
                "devices": [dict(row) for row in rows],
            }
            try:
                return hs_atomic.write_json(self.path, data)
            except OSError:
                return self.path

    def _snapshot_value(self, record):
        record = dict(record)
        record["permissions"] = dict(record.get("permissions") or {})
        return record

    # ------------------------------------------------------------------
    # 绑定 / 心跳
    # ------------------------------------------------------------------

    def bind(self, token, device_id, name="", ip="", permissions=None,
             reactivate=False):
        """绑定（或更新）设备；返回设备记录副本。新设备触发 on_new_device。

        ``reactivate=True`` 用于"用户在电脑上确认配对成功"的场合：已吊销设备
        会重新启用并套用传入权限（缺省为默认权限）。默认不自动解封，
        避免旧 token 被重放时绕过吊销。
        """
        device_id = normalize_device_id(device_id)
        if not device_id:
            raise ValueError("device_id 不能为空")
        now = time.time()
        prefix = token_prefix(token)
        name = _clean_text(name, MAX_NAME)
        ip = _clean_text(ip, MAX_IP)
        fresh = None

        with self._lock:
            record = self._records.get(device_id)
            if record is None:
                record = {
                    "device_id": device_id,
                    "name": name or "未知设备",
                    "ip": ip,
                    "last_seen": now,
                    "bound_at": now,
                    "permissions": _clean_permissions(permissions),
                    "token_prefix": prefix,
                    "revoked": False,
                }
                self._records[device_id] = record
                fresh = self._snapshot_value(record)
                self._trim_locked()
            else:
                if name:
                    record["name"] = name
                if ip:
                    record["ip"] = ip
                if prefix:
                    record["token_prefix"] = prefix
                record["last_seen"] = now
                if record.get("revoked"):
                    if reactivate:
                        record["revoked"] = False
                        record["permissions"] = _clean_permissions(permissions)
                elif permissions is not None:
                    record["permissions"] = _clean_permissions(permissions)
            result = self._snapshot_value(record)

        self.save()
        if fresh is not None:
            self._fire_new_device(fresh)
        return result

    def touch(self, device_id, ip=None):
        """更新最后在线时间（可选更新 IP）；未知设备返回 False。"""
        device_id = normalize_device_id(device_id)
        if not device_id:
            return False
        with self._lock:
            record = self._records.get(device_id)
            if record is None:
                return False
            record["last_seen"] = time.time()
            if ip:
                record["ip"] = _clean_text(ip, MAX_IP)
        self.save()
        return True

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def get(self, device_id):
        device_id = normalize_device_id(device_id)
        with self._lock:
            record = self._records.get(device_id)
            return self._snapshot_value(record) if record is not None else None

    def list_devices(self):
        """按最后在线倒序返回；id 与 device_id 同值，便于前端统一取用。"""
        with self._lock:
            rows = [self._snapshot_value(r) for r in self._records.values()]
        rows.sort(key=lambda r: r.get("last_seen") or 0, reverse=True)
        for row in rows:
            row["id"] = row["device_id"]
            row["last_seen_text"] = _time_text(row.get("last_seen"))
            row["status"] = "已吊销" if row.get("revoked") else "已信任"
        return rows

    def count(self):
        with self._lock:
            return len(self._records)

    def stats(self):
        rows = self.list_devices()
        return {
            "total": len(rows),
            "active": len([r for r in rows if not r.get("revoked")]),
            "revoked": len([r for r in rows if r.get("revoked")]),
            "path": self.path,
        }

    # ------------------------------------------------------------------
    # 权限 / 吊销
    # ------------------------------------------------------------------

    def set_permissions(self, device_id, permissions):
        """整体替换五类权限；未知能力键被忽略。"""
        device_id = normalize_device_id(device_id)
        if not device_id or not isinstance(permissions, dict):
            return False
        with self._lock:
            record = self._records.get(device_id)
            if record is None:
                return False
            record["permissions"] = _clean_permissions(permissions)
        self.save()
        return True

    def is_allowed(self, device_id, capability):
        """capability 必须是五类之一；未知/已吊销/未授权一律 False。"""
        key = str(capability or "").strip().lower()
        if key not in PERMISSION_KEYS:
            return False
        device_id = normalize_device_id(device_id)
        with self._lock:
            record = self._records.get(device_id)
            if record is None or record.get("revoked"):
                return False
            return bool((record.get("permissions") or {}).get(key))

    def revoke(self, device_id):
        """吊销设备：同时清空全部权限，保留记录用于审计。"""
        device_id = normalize_device_id(device_id)
        if not device_id:
            return False
        with self._lock:
            record = self._records.get(device_id)
            if record is None:
                return False
            record["revoked"] = True
            record["permissions"] = {key: False for key in PERMISSION_KEYS}
            record["last_seen"] = record.get("last_seen") or time.time()
        self.save()
        return True

    def revoke_all(self):
        """吊销全部设备；返回受影响数量。"""
        with self._lock:
            count = 0
            for record in self._records.values():
                if not record.get("revoked"):
                    record["revoked"] = True
                    record["permissions"] = {key: False for key in PERMISSION_KEYS}
                    count += 1
        if count:
            self.save()
        return count

    def remove(self, device_id):
        """彻底删除记录（吊销之外的手工清理入口）。"""
        device_id = normalize_device_id(device_id)
        with self._lock:
            if device_id not in self._records:
                return False
            self._records.pop(device_id, None)
        self.save()
        return True

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _trim_locked(self):
        if len(self._records) <= MAX_DEVICES:
            return
        rows = sorted(self._records.values(),
                      key=lambda r: r.get("last_seen") or 0, reverse=True)
        keep = {row["device_id"] for row in rows[:MAX_DEVICES]}
        for device_id in list(self._records):
            if device_id not in keep:
                self._records.pop(device_id, None)

    def _fire_new_device(self, record):
        callback = self.on_new_device
        if callback is None:
            return
        try:
            callback(dict(record))
        except Exception:
            try:
                import hs_log
                hs_log.log_exception("trust on_new_device failed")
            except Exception:
                pass

    def set_on_new_device(self, callback):
        self.on_new_device = callback
        return self

    def __repr__(self):
        return "<TrustStore %s devices=%d>" % (self.path, self.count())


def _time_text(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


__all__ = ["TrustStore", "PERMISSION_KEYS", "DEFAULT_PERMISSIONS",
           "SCHEMA_VERSION", "default_path", "state_dir",
           "normalize_device_id", "token_prefix", "_time_text"]
