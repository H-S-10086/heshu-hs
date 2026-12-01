# -*- coding: utf-8 -*-
"""高危清理的统一前置与可回滚记录：还原点(24h节流) / 隔离区(同盘rename) / 审计清单。
诚实边界：普通删除不可还原；只有进过隔离区的条目才真正可回滚。"""
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
import hs_pathguard

HIGH_RISK = {"深度回收", "深度清理", "注册表垃圾", "软件残留", "系统清理"}
MAX_BACKUPS = 10


def _state_dir():
    local = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.environ.get("USERPROFILE", "."), "AppData", "Local")
    d = os.path.join(local, "HeShuHS")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = os.environ.get("TEMP", ".")
    return d


def needs_restore_point(items):
    return any(getattr(r, "category", "") in HIGH_RISK for r in (items or []))


def ensure_restore_point(max_age_hours=24, force=False):
    path = os.path.join(_state_dir(), "last_restore.json")
    if not force:
        try:
            with open(path, "r", encoding="utf-8") as f:
                last = float(json.load(f).get("ts") or 0)
            if time.time() - last < max_age_hours * 3600:
                return True, "24 小时内已创建过还原点，本次跳过"
        except Exception:
            pass
    try:
        from registry_cleaner import RegistryEngine
        ok, msg = RegistryEngine().create_restore_point("合枢 HS-清理前自动备份")
    except Exception as e:
        return False, "还原点模块不可用：%s" % e
    if ok:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time()}, f)
        except Exception:
            pass
    return ok, msg


class Quarantine:
    """同盘 rename 移动（近乎零成本）；不可写时回退 LOCALAPPDATA。"""
    def __init__(self, session_id=None):
        self.sid = session_id or uuid.uuid4().hex[:12]
        self._roots = {}

    def _root_for(self, path):
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if drive in self._roots:
            return self._roots[drive]
        forced = os.environ.get("HESHU_QUARANTINE_ROOT")
        if forced:
            try:
                os.makedirs(forced, exist_ok=True)
                self._roots[drive] = forced
                return forced
            except Exception:
                pass
        cands = ([os.path.join(drive + os.sep, ".HeShuHS-Quarantine")] if drive else [])
        cands.append(os.path.join(_state_dir(), "quarantine"))
        chosen = None
        for c in cands:
            try:
                os.makedirs(c, exist_ok=True)
                probe = os.path.join(c, ".w")
                with open(probe, "w") as f:
                    f.write("x")
                os.remove(probe)
                chosen = c; break
            except Exception:
                continue
        self._roots[drive] = chosen
        return chosen

    def move(self, path):
        root = self._root_for(path)
        if not root:
            raise OSError("隔离区不可写")
        src = os.path.abspath(path)
        drive, tail = os.path.splitdrive(src)
        rel = tail.lstrip("\\/").replace(":", "_")
        dest = os.path.join(root, self.sid, drive.replace(":", "") or "nodrive", rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest):
            dest += "." + uuid.uuid4().hex[:6]
        shutil.move(src, dest)
        return dest


class Manifest:
    """一次清理的审计清单，落盘 JSON 供回滚界面读取。"""
    def __init__(self):
        self.sid = uuid.uuid4().hex[:12]
        self.started = time.time()
        self.deleted, self.skipped = [], []
        self.disk_before = self.disk_after = None
        self.restore_point = ""
        self.freed = 0

    def add_deleted(self, path, size, quarantine_path=""):
        self.deleted.append({"path": path, "size": int(size or 0),
                             "quarantine": quarantine_path, "rollback": bool(quarantine_path)})
        self.freed += int(size or 0)

    def add_skip(self, path, reason):
        self.skipped.append({"path": path, "reason": str(reason)})

    def finish(self):
        data = {"id": self.sid, "started": self.started,
                "seconds": round(time.time() - self.started, 2),
                "restore_point": self.restore_point, "disk_before": self.disk_before,
                "disk_after": self.disk_after, "freed": self.freed,
                "deleted": self.deleted, "skipped": self.skipped, "restored": False}
        try:
            d = os.path.join(_state_dir(), "manifests")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "%s.json" % self.sid), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        return data

    @staticmethod
    def load(sid):
        with open(os.path.join(_state_dir(), "manifests", "%s.json" % sid), "r", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def list_all(limit=50):
        d, out = os.path.join(_state_dir(), "manifests"), []
        try:
            names = [n for n in os.listdir(d) if n.endswith(".json")]
            for n in names:
                try:
                    with open(os.path.join(d, n), "r", encoding="utf-8") as f:
                        out.append(json.load(f))
                except Exception:
                    continue
        except Exception:
            pass
        # 清单 id 是随机十六进制，按文件名排序不等于时间顺序；按 started 排
        out.sort(key=lambda x: float(x.get("started") or 0), reverse=True)
        return out[:limit]

    @staticmethod
    def restore(sid):
        """P2：只有全部恢复成功才置 restored=True，并校验目标路径合法。"""
        try:
            data = Manifest.load(sid)
        except Exception as e:
            return 0, [("清单", str(e))]
        ok, failed = 0, []
        for it in data.get("deleted", []):
            q = it.get("quarantine")
            if not q or not os.path.exists(q):
                continue
            target = it.get("path")
            good, why = hs_pathguard.critical_guard(target)
            if not good:
                failed.append((str(target), "恢复目标不合法：" + why))
                continue
            low = hs_pathguard.norm(target)
            if "heshuhs-quarantine" in low or "\\quarantine\\" in low:
                failed.append((str(target), "恢复目标位于隔离区内部"))
                continue
            if os.path.exists(target):
                failed.append((target, "原位置已有同名文件，未覆盖"))
                continue
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.move(q, target)
                ok += 1
            except Exception as e:
                failed.append((target, str(e)))
        data["restored"] = bool(ok > 0 and not failed)
        data["restore_errors"] = [str(x) for x in failed]
        try:
            with open(os.path.join(_state_dir(), "manifests", "%s.json" % sid), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        return ok, failed


# ============================================================
# A4：可调用的隔离区清理 API
# ============================================================

def quarantine_delete(paths, log=None, guard=None, session_id=None):
    """把给定路径移入隔离区并生成 Manifest。永不永久删除。

    参数：
        paths      : 待清理的文件/目录路径列表
        log        : 可选 callable(str)，逐条记录结果
        guard      : 可选安全护栏 (path)->(ok, reason)；默认 critical_guard
        session_id : 可选会话 id，便于后续 restore

    返回 dict：
        {"id", "quarantined", "failed", "skipped", "bytes", "manifest"}
    """
    import hs_cleancore
    q = Quarantine(session_id)
    m = Manifest()
    if session_id:
        m.sid = q.sid
    rep = hs_cleancore.CleanReport()
    for p in paths or []:
        before = rep.quarantined_files
        hs_cleancore.delete_path(
            p, mode="self", report=rep,
            guard=guard or hs_pathguard.critical_guard,
            quarantine=q, manifest=m)
        if rep.quarantined_files > before:
            if log:
                log("已隔离：" + str(p))
        else:
            if log:
                log("未隔离：" + str(p))
    data = m.finish()
    data["quarantined"] = rep.quarantined_files
    data["bytes"] = rep.quarantined_bytes
    data["failed"] = [{"path": p, "reason": r}
                      for cat in ("unsafe", "denied", "locked", "busy", "other", "toolong")
                      for p, r in rep.buckets.get(cat, [])]
    data["skipped"] = [{"path": p, "reason": r}
                       for p, r in rep.buckets.get("gone", [])]
    data["manifest"] = data
    return data


def restore_last():
    """恢复最近一次可回滚清理，返回 (成功数, 失败列表, 清单 id)。"""
    items = Manifest.list_all(limit=1)
    if not items:
        return 0, [("清单", "没有可恢复的清理记录")], ""
    sid = items[0]["id"]
    ok, failed = Manifest.restore(sid)
    return ok, failed, sid


# ============================================================
# P2：备份保留策略 + SHA-256
# ============================================================

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_backup_sidecar(backup_path):
    """生成 <backup>.sha256 清单（含摘要与原始文件名），返回清单路径。"""
    digest = sha256_file(backup_path)
    sidecar = backup_path + ".sha256"
    with open(sidecar, "w", encoding="ascii") as f:
        f.write("%s  %s\n" % (digest, os.path.basename(backup_path)))
    return sidecar


def verify_backup(backup_path):
    """校验备份 SHA-256；返回 (是否有效, 说明)。"""
    sidecar = backup_path + ".sha256"
    try:
        with open(sidecar, "r", encoding="ascii") as f:
            expected = f.read().split()[0]
    except Exception as e:
        return False, "缺少校验清单：%s" % e
    try:
        actual = sha256_file(backup_path)
    except Exception as e:
        return False, "无法读取备份：%s" % e
    return (actual == expected, "摘要一致" if actual == expected else "摘要不匹配")


def prune_backups(directory, keep=MAX_BACKUPS, suffixes=(".reg",)):
    """P2：按修改时间保留最近 keep 份备份（校验清单同步删除）。"""
    removed = []
    try:
        names = [n for n in os.listdir(directory)
                 if n.endswith(tuple(suffixes))]
        names.sort(key=lambda n: os.path.getmtime(os.path.join(directory, n)),
                   reverse=True)
        for n in names[keep:]:
            p = os.path.join(directory, n)
            os.remove(p)
            removed.append(p)
            if os.path.exists(p + ".sha256"):
                os.remove(p + ".sha256")
    except Exception:
        pass
    return removed


# ============================================================
# P2：变更前的原值快照（隐私开关 / 服务 / 计划任务）
# ============================================================

def _snapshot_dir():
    d = os.path.join(_state_dir(), "snapshots")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def record_original(kind, key, value, restore_command=None, note=""):
    """记录修改前的原值，返回记录 id。

    kind: registry / service / task / other；restore_command 为可执行的还原命令
    列表（如 ["sc", "config", "X", "start=", "auto"]），优先用它还原。
    """
    sid = uuid.uuid4().hex[:12]
    data = {"id": sid, "kind": kind, "key": key, "value": value,
            "restore_command": list(restore_command or []), "note": note,
            "ts": time.time(), "restored": False}
    with open(os.path.join(_snapshot_dir(), "%s.json" % sid), "w",
              encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return sid


def snapshot_privacy_registry(hive, subkey, value_names, restore_command=None):
    """读取并记录注册表隐私开关原值，返回记录 id。"""
    import winreg
    values = {}
    for name in value_names:
        try:
            with winreg.OpenKey(hive, subkey) as k:
                values[name] = list(winreg.QueryValueEx(k, name))
        except Exception:
            values[name] = None
    return record_original("registry", "%s\\%s" % (hive, subkey), values,
                           restore_command, "隐私开关修改前原值")


def snapshot_service(name, restore_command=None):
    """记录服务启动类型原值，返回记录 id。"""
    out = ""
    try:
        proc = subprocess.run(["sc", "qc", name], capture_output=True,
                              timeout=30)
        out = (proc.stdout or b"").decode("gbk", errors="ignore")
    except Exception:
        pass
    return record_original("service", name, out, restore_command,
                           "服务配置修改前原值")


def snapshot_scheduled_task(name, restore_command=None):
    """记录计划任务 XML 原值，返回记录 id。"""
    out = ""
    try:
        proc = subprocess.run(["schtasks", "/Query", "/TN", name, "/XML"],
                              capture_output=True, timeout=30)
        out = (proc.stdout or b"").decode("gbk", errors="ignore")
    except Exception:
        pass
    return record_original("task", name, out, restore_command,
                           "计划任务修改前原值")


def restore_original(record_id):
    """按快照还原原值；返回 (成功, 说明)。"""
    try:
        with open(os.path.join(_snapshot_dir(), "%s.json" % record_id), "r",
                  encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return False, "快照不存在：%s" % e
    cmd = data.get("restore_command") or []
    if not cmd:
        return False, "该快照未记录可执行的还原命令，请按 key/value 手工还原"
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
    except Exception as e:
        return False, "还原命令执行失败：%s" % e
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("gbk", errors="ignore").strip()
        return False, "还原失败：%s" % err[:200]
    data["restored"] = True
    try:
        with open(os.path.join(_snapshot_dir(), "%s.json" % record_id), "w",
                  encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    return True, "已从快照还原"
