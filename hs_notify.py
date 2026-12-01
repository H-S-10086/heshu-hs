# -*- coding: utf-8 -*-
r"""通知中心（连续体验）。

手机通知在电脑上不该只是"弹一下就消失"：本模块把通知落成可回看的列表，
并保留"从电脑直接回复"所需的最小状态。

设计要点
--------
* 落盘 ``%LOCALAPPDATA%\HeShuHS\notifications.json``，默认 **100 条 / 7 天**，
  超限从最旧的未读之外淘汰（先淘汰已读，再淘汰最旧）。
* **脱敏**：正文入库前统一调用 ``hs_clipboard.mask_sensitive``（验证码、token、
  密钥），回复内容只存脱敏预览；真正发出去的 ``notification_reply`` 帧保持原文。
* **回复**：``build_reply()`` 产出协议帧 ``{"type":"notification_reply",
  "notificationId":..., "text":..., "ts":...}``，由 ``link_service`` 交给
  Android 用 ``RemoteInput`` 回填；失败时 UI 回退为"复制文本"。
* 线程安全 + ``hs_atomic`` 原子写；磁盘异常只降级为内存模式。

协议对接（link_service）
------------------------
    center.add({"app": "微信", "title": "张三", "text": "在吗"})
    session.send_json(center.build_reply(nid, "在的"))

只依赖标准库与 ``hs_atomic``；``hs_clipboard`` 缺失时使用本地退回实现。
"""

import os
import threading
import time
import uuid

import hs_atomic

try:
    from hs_clipboard import mask_sensitive
except Exception:      # pragma: no cover - hs_clipboard 总会存在
    def mask_sensitive(text):
        return ("" if text is None else str(text)), False

SCHEMA_VERSION = 1

DEFAULT_LIMIT = 100
RETENTION_DAYS = 7
MAX_TITLE = 120
MAX_TEXT = 1000
MAX_APP = 48
MAX_DEVICE = 64
MAX_REPLY = 500
PREVIEW_CHARS = 90


def state_dir():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"),
            "AppData", "Local")
    return os.path.join(local, "HeShuHS")


def default_path():
    return os.path.join(state_dir(), "notifications.json")


def _preview(text):
    flat = " ".join(str(text or "").split())
    if len(flat) > PREVIEW_CHARS:
        return flat[:PREVIEW_CHARS] + "…"
    return flat


def _time_text(ts):
    try:
        return time.strftime("%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def _clean_text(value, limit):
    return str(value or "").strip()[:limit]


def _clean_record(raw):
    """把磁盘/手机来的通知洗成合法结构；没有正文则返回 None。"""
    if not isinstance(raw, dict):
        return None
    text = _clean_text(raw.get("text") or raw.get("content"), MAX_TEXT)
    title = _clean_text(raw.get("title"), MAX_TITLE)
    if not text and not title:
        return None
    masked, hit = mask_sensitive(text)
    masked = masked[:MAX_TEXT]
    try:
        ts = float(raw.get("time") or raw.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts > 1e12:              # 手机常见毫秒时间戳
        ts = ts / 1000.0
    if ts <= 0:
        ts = time.time()
    raw_id = raw.get("notificationId") or raw.get("nid") or raw.get("id")
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:16])[:32],
        "notification_id": _clean_text(raw_id, 64),
        "time": ts,
        "app": _clean_text(raw.get("app"), MAX_APP),
        "title": title,
        "text": masked,
        "preview": _preview(masked or title),
        "device": _clean_text(raw.get("device"), MAX_DEVICE),
        "read": _as_bool(raw.get("read")),
        "replied": _as_bool(raw.get("replied")),
        "reply": _clean_text(raw.get("reply"), MAX_REPLY),
        "masked": bool(raw.get("masked") or hit),
    }


class NotificationCenter(object):
    """线程安全的通知中心；磁盘异常不抛给界面。"""

    def __init__(self, path=None, limit=DEFAULT_LIMIT,
                 retention_days=RETENTION_DAYS):
        self.path = os.path.abspath(os.fspath(path) if path else default_path())
        try:
            self.limit = max(1, int(limit))
        except (TypeError, ValueError):
            self.limit = DEFAULT_LIMIT
        try:
            self.retention_days = max(1, int(retention_days))
        except (TypeError, ValueError):
            self.retention_days = RETENTION_DAYS
        self._lock = threading.RLock()
        self._items = []          # 新→旧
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
            record = _clean_record(row)
            if record is not None:
                items.append(record)
        items.sort(key=lambda r: r.get("time") or 0, reverse=True)
        with self._lock:
            self._items = items
            self._prune_locked()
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

    def add(self, payload):
        """新增一条通知；``notification_id`` 已存在时合并更新。"""
        if not isinstance(payload, dict):
            return {}
        record = _clean_record(payload)
        if record is None:
            return {}
        with self._lock:
            if record["notification_id"]:
                for item in self._items:
                    if item.get("notification_id") == record["notification_id"]:
                        item.update({
                            "time": record["time"],
                            "app": record["app"] or item.get("app"),
                            "title": record["title"] or item.get("title"),
                            "text": record["text"] or item.get("text"),
                            "preview": record["preview"] or item.get("preview"),
                            "device": record["device"] or item.get("device"),
                            "masked": bool(item.get("masked") or record["masked"]),
                        })
                        result = dict(item)
                        break
                else:
                    result = self._insert_locked(record)
            else:
                result = self._insert_locked(record)
            self._prune_locked()
        self.save()
        return result

    def _insert_locked(self, record):
        self._items.insert(0, record)
        return dict(record)

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def list(self, limit=100, unread_only=False):
        """按时间倒序返回通知副本。"""
        try:
            limit = max(0, int(limit))
        except (TypeError, ValueError):
            limit = 100
        with self._lock:
            rows = [dict(i) for i in self._items
                    if (not unread_only or not i.get("read"))]
        rows.sort(key=lambda r: r.get("time") or 0, reverse=True)
        return rows[:limit]

    items = list

    def get(self, notification_id):
        key = str(notification_id or "")
        if not key:
            return None
        with self._lock:
            for item in self._items:
                if key in (item.get("id"), item.get("notification_id")):
                    return dict(item)
        return None

    def unread_count(self):
        with self._lock:
            return len([i for i in self._items if not i.get("read")])

    # ------------------------------------------------------------------
    # 状态流转
    # ------------------------------------------------------------------

    def mark_read(self, ids=None):
        """标记已读；``ids`` 为空表示全部。返回受影响条数。"""
        if ids is None or ids == "" or ids == []:
            return self.mark_all_read()
        if isinstance(ids, str):
            ids = [ids]
        wanted = set(str(i) for i in ids if i)
        if not wanted:
            return 0
        changed = 0
        with self._lock:
            for item in self._items:
                if item.get("read"):
                    continue
                if item.get("id") in wanted or item.get("notification_id") in wanted:
                    item["read"] = True
                    changed += 1
        if changed:
            self.save()
        return changed

    def mark_all_read(self):
        changed = 0
        with self._lock:
            for item in self._items:
                if not item.get("read"):
                    item["read"] = True
                    changed += 1
        if changed:
            self.save()
        return changed

    def mark_replied(self, notification_id, text=""):
        """记录"已回复"及脱敏后的回复预览。"""
        key = str(notification_id or "")
        if not key:
            return False
        masked, _hit = mask_sensitive(text)
        masked = str(masked)[:MAX_REPLY]
        with self._lock:
            for item in self._items:
                if key in (item.get("id"), item.get("notification_id")):
                    item["replied"] = True
                    item["read"] = True
                    item["reply"] = masked
                    break
            else:
                return False
        self.save()
        return True

    def clear(self, keep_unread=False):
        """清空通知；``keep_unread=True`` 时保留未读。返回删除条数。"""
        with self._lock:
            before = len(self._items)
            if keep_unread:
                self._items = [i for i in self._items if not i.get("read")]
            else:
                self._items = []
            removed = before - len(self._items)
        self.save()
        return removed

    # ------------------------------------------------------------------
    # 回复
    # ------------------------------------------------------------------

    def build_reply(self, notification_id, text):
        """构造 PC→手机的 ``notification_reply`` 帧。

        返回的 dict 可直接 ``session.send_json``；``ok`` 为 False 时
        ``reason`` 说明原因（界面据此回退为"复制文本"）。
        """
        key = str(notification_id or "")
        body = str(text or "").strip()
        if not key:
            return {"type": "notification_reply", "ok": False,
                    "reason": "缺少通知 ID", "notificationId": "", "text": ""}
        if not body:
            return {"type": "notification_reply", "ok": False,
                    "reason": "回复内容为空", "notificationId": key, "text": ""}
        record = self.get(key)
        payload = {
            "type": "notification_reply",
            "ok": True,
            "notificationId": (record or {}).get("notification_id") or key,
            "id": key,
            "text": body[:MAX_REPLY],
            "ts": int(time.time() * 1000),
        }
        self.mark_replied(key, body)
        return payload

    # ------------------------------------------------------------------
    # 统计 / 清理
    # ------------------------------------------------------------------

    def stats(self):
        with self._lock:
            rows = list(self._items)
        return {
            "count": len(rows),
            "unread": len([r for r in rows if not r.get("read")]),
            "replied": len([r for r in rows if r.get("replied")]),
            "limit": self.limit,
            "retention_days": self.retention_days,
            "path": self.path,
        }

    def prune(self):
        """按保留天数与条数上限清理；返回删除条数。"""
        with self._lock:
            before = len(self._items)
            self._prune_locked()
            removed = before - len(self._items)
        if removed:
            self.save()
        return removed

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _prune_locked(self):
        """先按 7 天过期，再按 100 条上限淘汰最旧的已读条目。"""
        cutoff = time.time() - self.retention_days * 86400
        kept = [i for i in self._items if (i.get("time") or 0) >= cutoff]
        self._items = kept
        while len(self._items) > self.limit:
            victim = None
            for item in reversed(self._items):      # 从最旧的开始找已读
                if item.get("read"):
                    victim = item
                    break
            if victim is None:
                victim = self._items[-1]            # 全是未读：迟到者被淘汰
            self._items.remove(victim)

    def __repr__(self):
        return "<NotificationCenter %s items=%d>" % (self.path, len(self._items))


__all__ = ["NotificationCenter", "mask_sensitive", "DEFAULT_LIMIT",
           "RETENTION_DAYS", "SCHEMA_VERSION", "default_path", "state_dir"]
