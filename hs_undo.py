# -*- coding: utf-8 -*-
"""撤销与时间线：把 hs_safety.Manifest 落盘的清理批次变成可查询/可恢复的记录。

数据来源（两处都扫，兼容 3.0 目录规划与 2.x 既有 install）：
  * ``%LOCALAPPDATA%\\HeShuHS\\manifests\\*.json``  —— hs_safety.Manifest 实际写入位置
  * ``%LOCALAPPDATA%\\HeShuHS\\undo\\*.json``       —— 规范约定的新位置

Manifest 字段（只读不改格式）：
  id / started / freed / restored / deleted[{path,size,quarantine,rollback}]

保留策略：默认 7 天、20GB 配额；prune() 删除过期批次，并清理该批次
位于隔离区内的副本（仅在目录名等于批次 id 且位于 quarantine 下时才删）。
"""

import csv
import os
import shutil
import threading
import time

import hs_atomic
import hs_pathguard

DEFAULT_RETENTION_DAYS = 7
DEFAULT_QUOTA_BYTES = 20 * 1024 ** 3
_MAX_ERRORS = 50


def state_dir():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"),
            "AppData", "Local")
    return os.path.join(local, "HeShuHS")


def _text(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def _int(value, default=0):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


class UndoManager(object):
    """扫描/恢复/清理清理批次；所有磁盘操作失败都转成返回值，不抛给界面。"""

    def __init__(self, root=None, retention_days=DEFAULT_RETENTION_DAYS,
                 quota_bytes=DEFAULT_QUOTA_BYTES):
        self.root = os.path.abspath(os.fspath(root) if root else state_dir())
        self.retention_days = max(1, _int(retention_days, DEFAULT_RETENTION_DAYS))
        self.quota_bytes = max(0, _int(quota_bytes, DEFAULT_QUOTA_BYTES))
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # 扫描
    # ------------------------------------------------------------------

    def _dirs(self):
        out = []
        for name in ("undo", "manifests"):
            out.append(os.path.join(self.root, name))
        out.append(self.root)
        seen, result = set(), []
        for d in out:
            key = os.path.normcase(os.path.abspath(d))
            if key in seen:
                continue
            seen.add(key)
            result.append(d)
        return result

    def _scan(self):
        """返回 [(record, path)]，同一 id 只保留 mtime 最新的一份。"""
        seen = {}
        for directory in self._dirs():
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            for name in names:
                if not name.lower().endswith(".json"):
                    continue
                path = os.path.join(directory, name)
                try:
                    if not os.path.isfile(path):
                        continue
                    mtime = os.path.getmtime(path)
                except OSError:
                    continue
                record = hs_atomic.read_json(path, None)
                if not isinstance(record, dict):
                    continue
                batch_id = record.get("id")
                if not isinstance(batch_id, str) or not batch_id:
                    continue
                if not isinstance(record.get("deleted"), list):
                    continue
                try:
                    float(record.get("started"))
                except (TypeError, ValueError):
                    continue
                prev = seen.get(batch_id)
                if prev is None or mtime > prev[0]:
                    seen[batch_id] = (mtime, record, path)
        return [(record, path) for (_m, record, path) in seen.values()]

    def _summarize(self, record, path):
        started = float(record.get("started") or 0)
        deleted = record.get("deleted") or []
        rollback = [it for it in deleted
                    if it.get("quarantine") and it.get("rollback", True)]
        size = _int(record.get("freed"))
        if not size:
            size = sum(_int(it.get("size")) for it in deleted)
        return {
            "id": record.get("id"),
            "time": started,
            "time_text": _text(started),
            "items": len(deleted),
            "rollback_items": len(rollback),
            "bytes": size,
            "restored": bool(record.get("restored")),
            "expires": started + self.retention_days * 86400,
            "path": path,
            "errors": list(record.get("restore_errors") or [])[:_MAX_ERRORS],
        }

    def list_batches(self, limit=None):
        """按 started 倒序返回批次摘要；字段见 _summarize。"""
        with self._lock:
            rows = [self._summarize(rec, path) for rec, path in self._scan()]
        rows.sort(key=lambda r: r["time"], reverse=True)
        if limit is not None:
            try:
                rows = rows[:max(0, int(limit))]
            except (TypeError, ValueError):
                pass
        return rows

    # ------------------------------------------------------------------
    # 恢复
    # ------------------------------------------------------------------

    def restore(self, batch_id):
        """逐项恢复；任何一项失败只记录，不中断其余项。返回 (成功数, 失败说明)。"""
        batch_id = str(batch_id or "")
        record, path = None, ""
        with self._lock:
            for rec, rec_path in self._scan():
                if rec.get("id") == batch_id:
                    record, path = rec, rec_path
                    break
        if record is None:
            return 0, ["批次不存在：%s" % (batch_id or "(空)")]

        restored, failed = 0, []
        for item in record.get("deleted") or []:
            target = str(item.get("path") or "")
            quarantine = str(item.get("quarantine") or "")
            if not target:
                failed.append("(空路径): 清单缺少原始路径")
                continue
            if not quarantine:
                failed.append("%s: 无隔离副本，无法恢复" % target)
                continue
            if not os.path.exists(quarantine):
                failed.append("%s: 隔离副本已丢失" % target)
                continue
            good, why = hs_pathguard.critical_guard(target)
            if not good:
                failed.append("%s: 恢复目标不合法（%s）" % (target, why))
                continue
            low = hs_pathguard.norm(target)
            if "heshuhs-quarantine" in low or "\\quarantine\\" in low:
                failed.append("%s: 恢复目标位于隔离区内部" % target)
                continue
            if os.path.exists(target):
                failed.append("%s: 原位置已有同名文件，未覆盖" % target)
                continue
            try:
                parent = os.path.dirname(target)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                shutil.move(quarantine, target)
                restored += 1
            except OSError as exc:
                failed.append("%s: %s" % (target, exc))

        record["restored"] = bool(restored and not failed)
        record["restore_errors"] = failed[:_MAX_ERRORS]
        record["restored_at"] = time.time()
        record["restored_items"] = _int(record.get("restored_items")) + restored
        if path:
            try:
                hs_atomic.write_json(path, record)
            except OSError:
                pass
        return restored, failed

    # ------------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------------

    def prune(self):
        """删除过期批次，再按配额从最旧开始删；返回 (批次数, 释放字节)。"""
        removed, freed = 0, 0
        now = time.time()
        retention_seconds = self.retention_days * 86400

        with self._lock:
            batches = [(rec, path) for rec, path in self._scan()]

        for record, path in batches:
            try:
                started = float(record.get("started") or 0)
            except (TypeError, ValueError):
                continue
            if started + retention_seconds < now:
                freed += self._drop(record, path)
                removed += 1

        remaining = []
        with self._lock:
            for record, path in self._scan():
                remaining.append((float(record.get("started") or 0), record, path))
        remaining.sort(key=lambda row: row[0])  # 最旧优先
        usage = sum(self._estimate_bytes(rec) for _t, rec, _p in remaining)
        for _started, record, path in remaining:
            if usage <= self.quota_bytes:
                break
            size = self._estimate_bytes(record)
            freed += self._drop(record, path)
            removed += 1
            usage = max(0, usage - size)
        return removed, freed

    def _estimate_bytes(self, record):
        deleted = record.get("deleted") or []
        total = sum(_int(it.get("size")) for it in deleted
                    if it.get("quarantine") and it.get("rollback", True))
        return total or _int(record.get("freed"))

    def _quarantine_roots(self, record):
        """找出该批次在隔离区里的根目录（目录名必须等于批次 id）。"""
        batch_id = str(record.get("id") or "")
        roots = []
        if not batch_id:
            return roots
        for item in record.get("deleted") or []:
            current = str(item.get("quarantine") or "")
            if not current:
                continue
            current = os.path.abspath(current)
            for _ in range(12):
                parent = os.path.dirname(current)
                if not parent or parent == current:
                    break
                if os.path.basename(current) == batch_id:
                    if self._valid_quarantine_root(current, batch_id):
                        roots.append(current)
                    break
                current = parent
        return list(dict.fromkeys(roots))

    @staticmethod
    def _valid_quarantine_root(path, batch_id):
        norm = os.path.normcase(os.path.abspath(path))
        if not os.path.isdir(norm):
            return False
        if os.path.basename(norm.rstrip("\\/")) != batch_id.lower():
            return False
        if "quarantine" not in norm:
            return False
        tail = os.path.splitdrive(norm)[1].strip("\\/")
        if not tail:
            return False
        good, _why = hs_pathguard.critical_guard(norm)
        return good

    def _drop(self, record, path):
        """删除批次清单与其隔离副本；返回释放的字节数。"""
        freed = 0
        for root in self._quarantine_roots(record):
            try:
                freed += self._tree_bytes(root)
                shutil.rmtree(root, ignore_errors=True)
            except OSError:
                pass
        try:
            freed += os.path.getsize(path)
        except OSError:
            pass
        try:
            os.remove(path)
        except OSError:
            pass
        return freed

    @staticmethod
    def _tree_bytes(root):
        total = 0
        for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda e: None):
            for name in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    continue
        return total

    # ------------------------------------------------------------------
    # 统计与导出
    # ------------------------------------------------------------------

    def stats(self):
        """汇总配额使用情况；quota_used 为按清单记录体积估算，避免遍历大目录卡顿。"""
        rows = self.list_batches()
        now = time.time()
        total_bytes = sum(r["bytes"] for r in rows)
        expired = len([r for r in rows if r["expires"] < now])
        return {
            "batches": len(rows),
            "items": sum(r["items"] for r in rows),
            "rollback_items": sum(r["rollback_items"] for r in rows),
            "bytes": total_bytes,
            "restored_batches": len([r for r in rows if r["restored"]]),
            "expired": expired,
            "oldest": min([r["time"] for r in rows]) if rows else None,
            "newest": max([r["time"] for r in rows]) if rows else None,
            "retention_days": self.retention_days,
            "quota_bytes": self.quota_bytes,
            "quota_used": total_bytes,
            "quota_free": max(0, self.quota_bytes - total_bytes),
            "root": self.root,
        }

    def export_report(self, dest):
        """导出 CSV（UTF-8-BOM，Excel 可直接打开），返回文件路径。"""
        dest = os.path.abspath(os.fspath(dest))
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with self._lock:
            records = {str(rec.get("id")): rec for rec, _p in self._scan()}
        header = ("batch_id", "started", "started_text", "original_path",
                  "size_bytes", "rollback", "quarantine", "batch_restored",
                  "batch_items", "expires_text")
        with open(dest, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for row in self.list_batches():
                record = records.get(str(row["id"]))
                if record is None:
                    continue
                deleted = record.get("deleted") or []
                if not deleted:
                    writer.writerow([row["id"], row["time"], row["time_text"],
                                     "", 0, "", "", int(row["restored"]),
                                     row["items"], _text(row["expires"])])
                    continue
                for item in deleted:
                    writer.writerow([
                        row["id"], row["time"], row["time_text"],
                        item.get("path") or "", _int(item.get("size")),
                        int(bool(item.get("quarantine"))),
                        item.get("quarantine") or "",
                        int(row["restored"]), row["items"],
                        _text(row["expires"]),
                    ])
        return dest

    def _find(self, batch_id):
        with self._lock:
            for record, path in self._scan():
                if record.get("id") == batch_id:
                    return record, path
        return None, ""


__all__ = ["UndoManager", "state_dir", "DEFAULT_RETENTION_DAYS",
           "DEFAULT_QUOTA_BYTES"]
