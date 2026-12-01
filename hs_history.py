# -*- coding: utf-8 -*-
"""会话历史持久化。标准库 sqlite3。
写穿透：消息产生时落库；启动时可 restore 回内存，重启不再失忆。
表结构保守，未知字段一律空串，读不出来不报错。"""
import os
import time
import sqlite3
import threading


def _db_dir():
    """历史库统一放 %LOCALAPPDATA%\\HeShuHS，避免继续使用旧品牌目录。"""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(os.environ.get("USERPROFILE", os.environ.get("TEMP", ".")),
                             "AppData", "Local")
    base = os.path.join(local, "HeShuHS")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        base = os.environ.get("TEMP", ".")
    return base


class HistoryStore:
    """线程安全；所有方法吞异常，持久化失败绝不影响消息收发主流程。"""

    def __init__(self):
        self._lock = threading.Lock()
        # 每次操作短连接：避免长期占用 hs_history.db 导致目录/文件无法移动或删除
        self.conn = None
        self.path = os.path.join(_db_dir(), "history.db")
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS messages ("
                        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                        " ts REAL, kind TEXT, dir TEXT, device TEXT,"
                        " text TEXT, name TEXT, size INTEGER, path TEXT,"
                        " time TEXT, sha256 TEXT, group_id TEXT, to_device TEXT)")
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_ts ON messages(ts)")
                    try:
                        cols = [r[1] for r in conn.execute(
                            "PRAGMA table_info(messages)").fetchall()]
                        if "group_id" not in cols:
                            conn.execute(
                                "ALTER TABLE messages ADD COLUMN group_id TEXT")
                        if "to_device" not in cols:
                            conn.execute(
                                "ALTER TABLE messages ADD COLUMN to_device TEXT")
                    except Exception:
                        pass
                    conn.commit()
                finally:
                    conn.close()
        except Exception:
            pass

    def add(self, kind, direction, device="", text="", name="",
            size=0, path="", when=None, sha256="", group="", to_device=""):
        when = when or time.time()
        time_str = time.strftime("%m-%d %H:%M:%S", time.localtime(when))
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    conn.execute(
                        "INSERT INTO messages "
                        "(ts,kind,dir,device,text,name,size,path,time,sha256,group_id,to_device) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (when, kind, direction, device, text, name,
                         int(size or 0), path, time_str, sha256,
                         group or "", to_device or ""))
                    conn.commit()
                finally:
                    conn.close()
        except Exception:
            pass

    def recent(self, limit=300):
        """按时间正序返回最近 limit 条，字段名与 get_messages 对齐"""
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    rows = conn.execute(
                        "SELECT ts,kind,dir,device,text,name,size,path,time,sha256,group_id,to_device "
                        "FROM messages ORDER BY ts DESC LIMIT ?",
                        (int(limit),)).fetchall()
                finally:
                    conn.close()
        except Exception:
            return []
        out = []
        for (ts, kind, d, device, text, name, size, path, t, sha,
             group, to_device) in reversed(rows):
            out.append({"kind": kind, "dir": d, "device": device or "手机",
                        "text": text, "name": name, "size": size,
                        "path": path, "time": t, "ts": ts, "sha256": sha,
                        "group": group or "", "to_device": to_device or ""})
        return out

    def search(self, keyword, limit=100):
        """按关键词模糊搜正文与文件名"""
        if not keyword:
            return []
        like = "%" + keyword + "%"
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    rows = conn.execute(
                        "SELECT ts,kind,dir,device,text,name,size,path,time,sha256,group_id,to_device "
                        "FROM messages WHERE text LIKE ? OR name LIKE ? "
                        "ORDER BY ts DESC LIMIT ?",
                        (like, like, int(limit))).fetchall()
                finally:
                    conn.close()
        except Exception:
            return []
        return [{"kind": k, "dir": d, "device": dev, "text": tx, "name": nm,
                 "size": sz, "path": p, "time": t, "ts": ts, "sha256": sha,
                 "group": group or "", "to_device": to_device or ""}
                for (ts, k, d, dev, tx, nm, sz, p, t, sha, group,
                     to_device) in rows]

    def delete(self, ts=None, kind="", direction="", name="", group=""):
        """删除单条/整组会话记录；返回删除条数。"""
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    if group:
                        cur = conn.execute(
                            "DELETE FROM messages WHERE group_id=?",
                            (group,))
                    else:
                        sql = ("DELETE FROM messages WHERE kind=? AND dir=? "
                               "AND ABS(ts-?)<0.01")
                        args = [kind or "", direction or "", float(ts or 0)]
                        if name:
                            sql += " AND name=?"
                            args.append(name)
                        cur = conn.execute(sql, args)
                    conn.commit()
                    return int(cur.rowcount or 0)
                finally:
                    conn.close()
        except Exception:
            return 0

    def clear(self):
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    conn.execute("DELETE FROM messages")
                    conn.commit()
                    return True
                finally:
                    conn.close()
        except Exception:
            return False

    def count(self):
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    return int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
                finally:
                    conn.close()
        except Exception:
            return 0

    def prune(self, keep_days=180):
        """删除早于 keep_days 的记录，返回删除条数。"""
        cutoff = time.time() - max(0, int(keep_days)) * 86400
        try:
            with self._lock:
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    cur = conn.execute("DELETE FROM messages WHERE ts < ?", (cutoff,))
                    conn.commit()
                    return int(cur.rowcount or 0)
                finally:
                    conn.close()
        except Exception:
            return 0


_DEFAULT = None


def _default_store():
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = HistoryStore()
    return _DEFAULT


def append(msg):
    """模块级便捷入口，兼容功能包里 append(dict) 的调用方式。"""
    m = msg or {}
    _default_store().add(
        m.get("kind", "text"), m.get("dir", ""), m.get("device", ""),
        text=m.get("text", ""), name=m.get("name", ""),
        size=m.get("size", 0), path=m.get("path", ""),
        when=m.get("ts"), sha256=m.get("sha256", ""),
        group=m.get("group", ""), to_device=m.get("to_device", ""))


def recent(limit=300):
    return _default_store().recent(limit)


def search(query, limit=200):
    return _default_store().search(query, limit)


def count():
    return _default_store().count()


def prune(keep_days=180):
    return _default_store().prune(keep_days)