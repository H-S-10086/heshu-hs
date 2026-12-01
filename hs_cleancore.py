# -*- coding: utf-8 -*-
"""清理执行内核：错误分类 + 可解释报告 + 磁盘差值。纯标准库，跨平台可 import。"""
import hashlib
import os
import stat
import subprocess
import threading
import time
import shutil

_WINERR = {
    2: ("gone", "文件已不存在"), 3: ("gone", "路径已不存在"),
    5: ("denied", "需管理员权限"),
    32: ("locked", "需关闭正在使用该文件的应用"),
    33: ("locked", "需关闭正在使用该文件的应用"),
    145: ("busy", "目录被占用，稍后重试"),
    206: ("toolong", "路径过长"),
}
CATEGORY_LABEL = {
    "cleaned": "已清理", "locked": "已跳过（被应用占用）",
    "denied": "已跳过（需管理员权限）", "busy": "已跳过（目录被占用）",
    "gone": "已跳过（文件已消失）", "toolong": "已跳过（路径过长）",
    "unsafe": "已跳过（超出安全范围）", "other": "已跳过（其它错误）",
}
CATEGORY_ADVICE = {
    "locked": "请关闭对应应用（浏览器/微信/QQ/播放器等）后重试。",
    "denied": "请确认以管理员身份运行本程序后重试。",
    "busy": "请稍后重试，或关闭正在浏览该目录的资源管理器窗口。",
    "unsafe": "该路径不在允许清理的范围内，已被安全护栏拦下。",
}


def classify_error(exc):
    code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    if code in _WINERR:
        return _WINERR[code]
    if isinstance(exc, FileNotFoundError):
        return ("gone", "文件已不存在")
    if isinstance(exc, PermissionError):
        return ("denied", "需管理员权限")
    return ("other", "%s: %s" % (type(exc).__name__, exc))


def disk_snapshot(path):
    try:
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        u = shutil.disk_usage(drive + os.sep if drive else os.sep)
        return (u.total, u.used, u.free)
    except Exception:
        return None


class HashingWriter:
    """边写边算 SHA-256 的文件包装器，供上传落盘时复用。"""

    def __init__(self, fh):
        self.fh = fh
        self.h = hashlib.sha256()
        self.n = 0

    def write(self, data):
        if data:
            self.h.update(data)
            self.n += len(data)
        return self.fh.write(data)

    def hexdigest(self):
        return self.h.hexdigest()

    def flush(self):
        try:
            self.fh.flush()
        except Exception:
            pass


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


_SHA_CACHE, _SHA_LOCK = {}, threading.Lock()


def cached_sha256(path):
    """按 (mtime,size) 缓存；文件变了自动失效。读不到返回空串。"""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    key, sig = os.path.normcase(os.path.abspath(path)), (int(st.st_mtime), st.st_size)
    with _SHA_LOCK:
        hit = _SHA_CACHE.get(key)
        if hit and hit[0] == sig:
            return hit[1]
    try:
        d = file_sha256(path)
    except OSError:
        return ""
    with _SHA_LOCK:
        if len(_SHA_CACHE) > 500:
            _SHA_CACHE.clear()
        _SHA_CACHE[key] = (sig, d)
    return d


_PROC = {"ts": 0.0, "set": set()}


def running_processes():
    """小写进程名集合，5 秒缓存；非 Windows 返回空集。"""
    if os.name != "nt":
        return set()
    now = time.time()
    if now - _PROC["ts"] < 5:
        return _PROC["set"]
    names = set()
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"],
                             capture_output=True, timeout=15).stdout
        for line in out.decode("gbk", errors="ignore").splitlines():
            if line.startswith('"'):
                names.add(line.split('"')[1].lower())
    except Exception:
        pass
    _PROC.update(ts=now, set=names)
    return names


class CleanReport:
    """freed_bytes 只统计真正删掉的字节；disk_delta 仅作参考（其它进程同时在写盘）。"""

    def __init__(self):
        self.freed_bytes = 0
        self.deleted_files = 0
        self.deleted_dirs = 0
        # A4：隔离区中的条目没有真正释放磁盘，单独计数，不并入 freed_bytes
        self.quarantined_bytes = 0
        self.quarantined_files = 0
        self.buckets = {}
        self.disk_before = None
        self.disk_after = None
        self._t0 = time.time()
        self.seconds = 0.0

    def add_skip(self, cat, path, reason):
        self.buckets.setdefault(cat, []).append((path, reason))

    def add_clean(self, n, is_dir=False):
        self.freed_bytes += int(n or 0)
        if is_dir:
            self.deleted_dirs += 1
        else:
            self.deleted_files += 1

    @property
    def disk_delta(self):
        if not self.disk_before or not self.disk_after:
            return None
        return self.disk_after[2] - self.disk_before[2]

    def finish(self):
        self.seconds = round(time.time() - self._t0, 2)
        return self

    def summary_lines(self, fmt=None):
        fmt = fmt or (lambda n: "%d B" % n)
        out = ["已清理：%d 个文件 / %d 个目录，实际释放 %s"
               % (self.deleted_files, self.deleted_dirs, fmt(self.freed_bytes))]
        if self.quarantined_files:
            out.append("已隔离：%d 个文件，占用 %s（可从隔离区恢复，未释放磁盘）"
                       % (self.quarantined_files, fmt(self.quarantined_bytes)))
        for cat in ("locked", "denied", "busy", "gone", "toolong", "unsafe", "other"):
            items = self.buckets.get(cat) or []
            if not items:
                continue
            out.append("%s：%d 项" % (CATEGORY_LABEL[cat], len(items)))
            if cat in CATEGORY_ADVICE:
                out.append("  → " + CATEGORY_ADVICE[cat])
            for p, r in items[:3]:
                out.append("  · %s（%s）" % (p, r))
            if len(items) > 3:
                out.append("  · … 其余 %d 项略" % (len(items) - 3))
        d = self.disk_delta
        if d is not None:
            out.append("磁盘可用空间变化：%s%s（参考值）"
                       % ("+" if d >= 0 else "-", fmt(abs(d))))
        out.append("耗时 %s 秒" % self.seconds)
        return out


def _long(p):
    """P2：Windows 长路径使用 \\\\?\\ 前缀，避免 260 字符限制。"""
    import hs_pathguard
    if os.name == "nt" and len(os.path.abspath(p)) > 250:
        return hs_pathguard.long_path(p)
    return p


def _size_of(path):
    try:
        return os.stat(path, follow_symlinks=False).st_size
    except (OSError, ValueError):
        return 0


def _remove_file(path, rep):
    size = _size_of(path)
    try:
        os.remove(_long(path))
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE)
            os.remove(_long(path))
        except (OSError, ValueError) as e:
            c, w = classify_error(e)
            rep.add_skip(c, path, w)
            return False
    except (OSError, ValueError) as e:
        c, w = classify_error(e)
        rep.add_skip(c, path, w)
        return False
    rep.add_clean(size)
    return True


def _quarantine_one(path, quarantine, rep, manifest):
    """A4：把单个条目移入隔离区并记入清单；不释放磁盘，不写 freed_bytes。"""
    size = _size_of(path)
    try:
        dest = quarantine.move(path)
    except Exception as e:
        c, w = classify_error(e)
        rep.add_skip(c, path, w)
        return False
    rep.quarantined_bytes += size
    rep.quarantined_files += 1
    if manifest is not None:
        manifest.add_deleted(path, size, dest)
    return True


def delete_path(target, mode="contents", report=None, min_age_days=0,
                guard=None, stop_flag=None, quarantine=None, manifest=None):
    """mode=contents 清空内容保留目录；mode=self 连目录一起删。guard 为安全护栏。

    A1：无论是否传入 guard，都先跑 hs_pathguard.critical_guard（解析 junction），
    并对 os.walk 的子目录剪掉 junction。
    A4：quarantine=True 时改走隔离区 + Manifest，不再永久删除。
    """
    import hs_pathguard
    rep = report if report is not None else CleanReport()
    ok, why = hs_pathguard.critical_guard(target)
    if not ok:
        rep.add_skip("unsafe", target, why)
        return rep
    if guard is not None:
        ok, why = guard(target)
        if not ok:
            rep.add_skip("unsafe", target, why)
            return rep
    if not os.path.exists(target):
        rep.add_skip("gone", target, "路径已不存在")
        return rep

    q = None
    if quarantine:
        if hasattr(quarantine, "move"):
            q = quarantine
        else:
            from hs_safety import Quarantine
            q = Quarantine()

    if os.path.isfile(target) or os.path.islink(target):
        if q is not None:
            _quarantine_one(target, q, rep, manifest)
        else:
            _remove_file(target, rep)
        return rep
    if not os.path.isdir(target):
        rep.add_skip("other", target, "不是文件也不是目录")
        return rep
    if hs_pathguard.is_junction(target):
        rep.add_skip("unsafe", target, "拒绝 junction / 目录重解析点作为清理目标")
        return rep
    cutoff = time.time() - min_age_days * 86400 if min_age_days > 0 else 0
    # topdown=True 才能剪掉 junction 子目录；收集后逆序处理等价于 bottom-up
    walked = []
    try:
        for root, dirs, files in os.walk(target, topdown=True,
                                         onerror=lambda e: None):
            if stop_flag is not None and stop_flag():
                break
            kept = []
            for name in dirs:
                full = os.path.join(root, name)
                if hs_pathguard.is_junction(full) or os.path.islink(full):
                    rep.add_skip("unsafe", full, "junction / 链接目录未遍历")
                else:
                    kept.append(name)
            dirs[:] = kept
            walked.append((root, files))
    except (OSError, ValueError) as e:
        c, w = classify_error(e)
        rep.add_skip(c, target, w)
        return rep

    for root, files in reversed(walked):
        if stop_flag is not None and stop_flag():
            break
        for name in files:
            full = os.path.join(root, name)
            if cutoff:
                try:
                    if os.stat(full, follow_symlinks=False).st_mtime > cutoff:
                        continue
                except OSError:
                    continue
            if q is not None:
                _quarantine_one(full, q, rep, manifest)
            else:
                _remove_file(full, rep)
        if stop_flag is not None and stop_flag():
            break
        if root == target:
            continue  # 目标目录本身由末尾的 mode=self 分支统一处理
        if q is not None and mode == "self":
            _quarantine_one(root, q, rep, manifest)
            continue
        try:
            os.rmdir(_long(root))
            rep.add_clean(0, is_dir=True)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            c, w = classify_error(e)
            if c != "gone":
                rep.add_skip(c, root, w)
    if mode == "self":
        if q is not None:
            _quarantine_one(target, q, rep, manifest)
            return rep
        try:
            os.rmdir(_long(target))
            rep.add_clean(0, is_dir=True)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            c, w = classify_error(e)
            rep.add_skip(c, target, w)
    return rep