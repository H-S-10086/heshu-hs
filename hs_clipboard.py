# -*- coding: utf-8 -*-
r"""剪贴板历史（连续体验）。

把"手机复制 → 电脑粘贴"这种一闪而过的动作变成可回溯的列表：
环形存储默认 200 条 / 2 MB，落盘 ``%LOCALAPPDATA%\HeShuHS\clipboard.json``，
敏感内容（token / key / pin / 验证码）入库前打码。

设计要点
--------
* **原子写**：所有变更走 ``hs_atomic.write_json``，断电不会留下半截 JSON。
* **环形淘汰**：超出条数或体积时从最旧的**未置顶**条目开始丢；置顶永不淘汰
  （全部置顶时宁可暂时超限，也不删用户明确保住的内容）。
* **脱敏**：``mask_sensitive()`` 在入库、导出、同步前统一调用；只打码"键值型"
  秘密与 JWT/云厂商密钥，不碰普通中文/英文正文，避免误伤。
* **线程安全**：所有读写都在 ``RLock`` 内；磁盘异常只降级为"仅内存可用"。
* **去重**：同一方向、同一文本哈希、5 秒内的重复复制只更新时间，不刷屏。

协议对接（link_service）
------------------------
    history.add(text, "phone", device)      # 手机发来的 clipboard 帧
    history.add(text, "pc")                 # 电脑剪贴板变化
    session.send_json(history.sync_payload(50))   # 应答 clipboard_history
    history.merge_remote(items)             # 手机推来的历史合并

只依赖标准库与 ``hs_atomic``。
"""

import hashlib
import os
import re
import threading
import time
import uuid

import hs_atomic

SCHEMA_VERSION = 1

DEFAULT_MAX_ITEMS = 200
DEFAULT_MAX_BYTES = 2 * 1024 * 1024      # 2 MB
MAX_TEXT_CHARS = 8000                    # 单条入库上限，避免一条大文本吃满配额
PREVIEW_CHARS = 80
DEDUPE_WINDOW = 5.0                      # 秒

DIRECTIONS = ("phone", "pc", "unknown")

# ---------------------------------------------------------------------------
# 脱敏
# ---------------------------------------------------------------------------

# 键值型秘密：token=xxx / api_key: xxx / PIN：xxxx
_KV_RE = re.compile(
    r"(?i)\b(token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key|"
    r"auth[_-]?key|auth[_-]?token|bearer|pin|otp|passcode)\b"
    r"(\s*[:=：]\s*)(\S+)")

# 中文验证码 / 校验码：验证码 123456
_CODE_RE = re.compile(
    r"(验证码|校验码|动态码|短信码|verification code|code)\s*[:：]?\s*(\d{4,8})",
    re.IGNORECASE)

# JWT / 云厂商密钥 / 常见 token 前缀
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]{4,}){0,2}\b")
_KEY_RE = re.compile(r"(?i)\b(?:sk|pk|rk|ghp|gho|ghs|xox[abprs])[-_][A-Za-z0-9_\-]{8,}\b")

_MASK = "****"


def mask_sensitive(text):
    """把敏感片段替换为 ``****``；返回 (脱敏文本, 是否命中)。

    宁可少打码也不误伤正文：只处理"键 + 分隔符 + 值"、验证码、JWT、
    云厂商密钥这四类明确模式。
    """
    raw = "" if text is None else str(text)
    if not raw:
        return raw, False
    out = raw
    for pattern, repl in ((_KV_RE, r"\1\2" + _MASK),
                          (_CODE_RE, r"\1 " + _MASK),
                          (_JWT_RE, _MASK),
                          (_KEY_RE, _MASK)):
        try:
            out = pattern.sub(repl, out)
        except re.error:      # pragma: no cover - 正则固定，理论上不会触发
            continue
    return out, out != raw


def text_hash(text):
    """文本指纹：去重与检索用，不落原文。"""
    raw = "" if text is None else str(text)
    return hashlib.sha256(raw.encode("utf-8", "ignore")).hexdigest()[:32]


def state_dir():
    """``%LOCALAPPDATA%\\HeShuHS``（每次重读环境，便于测试隔离）。"""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"),
            "AppData", "Local")
    return os.path.join(local, "HeShuHS")


def default_path():
    return os.path.join(state_dir(), "clipboard.json")


def _preview(text):
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(flat) > PREVIEW_CHARS:
        return flat[:PREVIEW_CHARS] + "…"
    return flat


def _clean_direction(direction):
    key = str(direction or "").strip().lower()
    if key in ("phone", "phone->pc", "手机→电脑", "in"):
        return "phone"
    if key in ("pc", "pc->phone", "电脑→手机", "out"):
        return "pc"
    return "unknown"


def _time_text(ts):
    try:
        return time.strftime("%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def _item_bytes(item):
    """估算一条记录的存储占用（UTF-8 字节 + 固定字段开销）。"""
    size = 96
    for key in ("text", "preview", "device"):
        value = item.get(key)
        if value:
            size += len(str(value).encode("utf-8", "ignore"))
    return size


def _clean_item(raw):
    """把磁盘/远端来的任意记录洗成合法结构；非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    text = raw.get("text")
    if text is None:
        text = raw.get("content") or raw.get("value") or ""
    text = str(text)
    if not text:
        return None
    text = text[:MAX_TEXT_CHARS]
    digest = str(raw.get("text_hash") or "").strip().lower()
    if len(digest) != 32:
        digest = text_hash(text)
    try:
        ts = float(raw.get("time") or raw.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts <= 0:
        ts = time.time()
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:16])[:32],
        "time": ts,
        "direction": _clean_direction(raw.get("direction") or raw.get("dir")),
        "device": str(raw.get("device") or "")[:64],
        "preview": str(raw.get("preview") or _preview(text))[:PREVIEW_CHARS + 8],
        "text_hash": digest,
        "pinned": bool(raw.get("pinned")),
        "text": text,
        "size": int(raw.get("size") or len(text.encode("utf-8", "ignore"))),
        "masked": bool(raw.get("masked")),
    }


class ClipboardHistory(object):
    """线程安全的剪贴板历史环形存储；磁盘异常不抛给界面。"""

    def __init__(self, path=None, max_items=DEFAULT_MAX_ITEMS,
                 max_bytes=DEFAULT_MAX_BYTES):
        self.path = os.path.abspath(os.fspath(path) if path else default_path())
        try:
            self.max_items = max(1, int(max_items))
        except (TypeError, ValueError):
            self.max_items = DEFAULT_MAX_ITEMS
        try:
            self.max_bytes = max(1024, int(max_bytes))
        except (TypeError, ValueError):
            self.max_bytes = DEFAULT_MAX_BYTES
        self._lock = threading.RLock()
        self._items = []          # 新→旧
        self._last_added = {}
        self.load()

    # ------------------------------------------------------------------
    # 读写
    # ------------------------------------------------------------------

    def load(self):
        raw = hs_atomic.read_json(self.path, None)
        rows = []
        if isinstance(raw, dict):
            rows = raw.get("items") or []
        elif isinstance(raw, list):
            rows = raw
        items = []
        for row in rows if isinstance(rows, list) else []:
            item = _clean_item(row)
            if item is not None:
                items.append(item)
        items.sort(key=lambda r: r.get("time") or 0, reverse=True)
        with self._lock:
            self._items = items
            self._trim_locked()
        return self

    reload = load

    def save(self):
        with self._lock:
            data = {
                "schema_version": SCHEMA_VERSION,
                "updated": time.time(),
                "items": [dict(item) for item in self._items],
            }
        try:
            return hs_atomic.write_json(self.path, data)
        except OSError:
            return self.path

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def add(self, text, direction="pc", device=""):
        """入库一条剪贴板内容；返回记录副本（空文本返回空 dict）。

        同方向、同哈希、5 秒内重复出现时只刷新时间，不新增条目。
        """
        raw = "" if text is None else str(text)
        if not raw.strip():
            return {}
        masked, hit = mask_sensitive(raw)
        masked = masked[:MAX_TEXT_CHARS]
        digest = text_hash(raw)
        now = time.time()
        direction = _clean_direction(direction)
        device = str(device or "")[:64]

        with self._lock:
            key = (direction, digest)
            last = self._last_added.get(key)
            if last and (now - last) <= DEDUPE_WINDOW:
                for item in self._items:
                    if item.get("text_hash") == digest and \
                            item.get("direction") == direction:
                        item["time"] = now
                        item["device"] = device or item.get("device") or ""
                        self._sort_locked()
                        self._last_added[key] = now
                        result = dict(item)
                        break
                else:
                    result = self._insert_locked(raw, masked, hit, direction,
                                                 device, digest, now)
            else:
                result = self._insert_locked(raw, masked, hit, direction,
                                             device, digest, now)
            self._trim_locked()
        self.save()
        return result

    def _insert_locked(self, raw, masked, hit, direction, device, digest, now):
        item = {
            "id": uuid.uuid4().hex[:16],
            "time": now,
            "direction": direction,
            "device": device,
            "preview": _preview(masked),
            "text_hash": digest,
            "pinned": False,
            "text": masked,
            "size": len(raw.encode("utf-8", "ignore")),
            "masked": bool(hit),
        }
        self._items.insert(0, item)
        self._last_added[(direction, digest)] = now
        return dict(item)

    def merge_remote(self, items, direction="phone"):
        """合并手机推来的历史；返回新增条数（去重后）。"""
        added = 0
        if isinstance(items, dict):
            items = items.get("items") or []
        if not isinstance(items, list):
            return 0
        now = time.time()
        with self._lock:
            seen = set((str(i.get("text_hash") or ""),
                        int(float(i.get("time") or 0))) for i in self._items)
            for row in items[:500]:
                item = _clean_item(row)
                if item is None:
                    continue
                if not item.get("direction") or item["direction"] == "unknown":
                    item["direction"] = _clean_direction(direction)
                if not item.get("text_hash"):
                    item["text_hash"] = text_hash(item["text"])
                stamp = (item["text_hash"], int(item["time"]))
                if stamp in seen:
                    continue
                if any(i.get("text_hash") == item["text_hash"]
                       and abs(float(i.get("time") or 0) - item["time"]) < DEDUPE_WINDOW
                       for i in self._items):
                    continue
                item["time"] = min(item["time"], now)
                self._items.append(dict(item))
                seen.add(stamp)
                added += 1
            if added:
                self._sort_locked()
                self._trim_locked()
        if added:
            self.save()
        return added

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def list(self, limit=100, pinned_only=False):
        """按时间倒序返回记录副本（默认 100 条）。"""
        try:
            limit = max(0, int(limit))
        except (TypeError, ValueError):
            limit = 100
        with self._lock:
            rows = [dict(i) for i in self._items
                    if (i.get("pinned") or not pinned_only)]
        rows.sort(key=lambda r: (bool(r.get("pinned")),
                                 r.get("time") or 0), reverse=True)
        return rows[:limit]

    # 界面层习惯的名字
    items = list

    def search(self, q, limit=50):
        """关键词检索：命中预览/正文/设备名，忽略大小写。"""
        needle = str(q or "").strip().lower()
        try:
            limit = max(0, int(limit))
        except (TypeError, ValueError):
            limit = 50
        if not needle:
            return self.list(limit)
        with self._lock:
            rows = []
            for item in self._items:
                haystack = " ".join([
                    str(item.get("preview") or ""),
                    str(item.get("text") or ""),
                    str(item.get("device") or ""),
                ]).lower()
                if needle in haystack:
                    rows.append(dict(item))
        rows.sort(key=lambda r: (bool(r.get("pinned")),
                                 r.get("time") or 0), reverse=True)
        return rows[:limit]

    def get(self, item_id):
        item_id = str(item_id or "")
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    return dict(item)
        return None

    def pin(self, item_id, pinned=True):
        """置顶/取消置顶；返回是否找到该条。"""
        item_id = str(item_id or "")
        if not item_id:
            return False
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    item["pinned"] = bool(pinned)
                    self._sort_locked()
                    self._trim_locked()
                    break
            else:
                return False
        self.save()
        return True

    def remove(self, item_id):
        item_id = str(item_id or "")
        with self._lock:
            before = len(self._items)
            self._items = [i for i in self._items if i.get("id") != item_id]
            removed = before - len(self._items)
        if removed:
            self.save()
        return bool(removed)

    def clear(self, keep_pinned=False):
        """清空历史；``keep_pinned=True`` 时保留置顶条目。返回删除条数。"""
        with self._lock:
            before = len(self._items)
            if keep_pinned:
                self._items = [i for i in self._items if i.get("pinned")]
            else:
                self._items = []
            self._last_added.clear()
            removed = before - len(self._items)
        self.save()
        return removed

    # ------------------------------------------------------------------
    # 同步 / 导出 / 统计
    # ------------------------------------------------------------------

    def sync_payload(self, limit=50):
        """构造 ``clipboard_history`` 帧：items 为脱敏后的记录。"""
        try:
            limit = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limit = 50
        rows = self.list(limit)
        since = min([r.get("time") or 0 for r in rows], default=0)
        return {
            "type": "clipboard_history",
            "items": rows,
            "since": since,
            "count": len(rows),
        }

    def export(self, dest):
        """导出为 JSON（含脱敏文本），返回目标路径；失败返回空串。"""
        if not dest:
            return ""
        with self._lock:
            payload = {
                "schema_version": SCHEMA_VERSION,
                "exported_at": time.time(),
                "count": len(self._items),
                "items": [dict(item) for item in self._items],
            }
        try:
            target = os.path.abspath(os.fspath(dest))
            hs_atomic.write_json(target, payload, mode=0o600)
            return target
        except OSError:
            return ""

    def stats(self):
        with self._lock:
            rows = list(self._items)
        return {
            "count": len(rows),
            "pinned": len([r for r in rows if r.get("pinned")]),
            "bytes": sum(_item_bytes(r) for r in rows),
            "max_items": self.max_items,
            "max_bytes": self.max_bytes,
            "masked": len([r for r in rows if r.get("masked")]),
            "path": self.path,
        }

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _sort_locked(self):
        self._items.sort(key=lambda r: r.get("time") or 0, reverse=True)

    def _trim_locked(self):
        """超条数/超体积时淘汰最旧的未置顶条目。"""
        if not self._items:
            return 0
        removed = 0
        while len(self._items) > self.max_items:
            victim = self._oldest_unpinned_locked()
            if victim is None:
                break
            self._items.remove(victim)
            removed += 1
        total = sum(_item_bytes(r) for r in self._items)
        while total > self.max_bytes and len(self._items) > 1:
            victim = self._oldest_unpinned_locked()
            if victim is None:
                break
            total -= _item_bytes(victim)
            self._items.remove(victim)
            removed += 1
        return removed

    def _oldest_unpinned_locked(self):
        candidate = None
        for item in self._items:
            if item.get("pinned"):
                continue
            if candidate is None or (item.get("time") or 0) < (candidate.get("time") or 0):
                candidate = item
        return candidate

    def __repr__(self):
        return "<ClipboardHistory %s items=%d>" % (self.path, len(self._items))


__all__ = ["ClipboardHistory", "mask_sensitive", "text_hash",
           "DEFAULT_MAX_ITEMS", "DEFAULT_MAX_BYTES", "MAX_TEXT_CHARS",
           "SCHEMA_VERSION", "default_path", "state_dir", "DIRECTIONS"]
