# -*- coding: utf-8 -*-
"""清理影响模拟：清理前告诉用户"这些文件正被谁占用、风险多高"。

Windows 用 Restart Manager（Rstrtmgr.dll）查询占用进程；非 Windows、
DLL 缺失或调用失败时降级为"打开测试"，只给出保守提示，绝不让页面崩溃。

对外：
    analyze_paths(paths, timeout=2.0) -> list[dict]
    summarize(items) -> dict

每个 item：
    path, exists, size, last_access, last_write, locked_by[list[str]], risk, note
"""

import ctypes
import os
import time

MAX_SAMPLE_FILES = 200
_LARGE_BYTES = 1024 ** 3

_RM_ERROR_MORE_DATA = 234

# ---------------------------------------------------------------------------
# Restart Manager 结构体（显式 argtypes/restype，避免 64 位句柄被截断）
# ---------------------------------------------------------------------------


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32),
                ("dwHighDateTime", ctypes.c_uint32)]


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [("dwProcessId", ctypes.c_uint32),
                ("ProcessStartTime", _FILETIME)]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [
        ("Process", _RM_UNIQUE_PROCESS),
        ("strAppName", ctypes.c_wchar * 256),
        ("strServiceShortName", ctypes.c_wchar * 64),
        ("ApplicationType", ctypes.c_int),
        ("AppStatus", ctypes.c_uint32),
        ("TSSessionId", ctypes.c_uint32),
        ("bRestartable", ctypes.c_int),
    ]


_CCH_RM_SESSION_KEY = 32


def _load_rstrtmgr():
    if os.name != "nt":
        return None
    try:
        return ctypes.WinDLL("Rstrtmgr.dll", use_last_error=True)
    except OSError:
        try:
            return ctypes.WinDLL("Rstrtmgr", use_last_error=True)
        except OSError:
            return None


def _bind(rm):
    rm.RmStartSession.argtypes = [ctypes.POINTER(ctypes.c_uint32),
                                  ctypes.c_uint32, ctypes.c_wchar_p]
    rm.RmStartSession.restype = ctypes.c_uint32
    rm.RmRegisterResources.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_wchar_p)]
    rm.RmRegisterResources.restype = ctypes.c_uint32
    rm.RmGetList.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(_RM_PROCESS_INFO), ctypes.POINTER(ctypes.c_uint32)]
    rm.RmGetList.restype = ctypes.c_uint32
    rm.RmEndSession.argtypes = [ctypes.c_uint32]
    rm.RmEndSession.restype = ctypes.c_uint32


def _rm_locks(files):
    """查询这批文件的占用进程；返回 (names, ok)。ok=False 表示 API 不可用。"""
    rm = _load_rstrtmgr()
    if rm is None:
        return [], False
    files = [f for f in files if isinstance(f, str) and f]
    if not files:
        return [], True
    try:
        _bind(rm)
        handle = ctypes.c_uint32(0)
        key = ctypes.create_unicode_buffer(_CCH_RM_SESSION_KEY + 1)
        rc = rm.RmStartSession(ctypes.byref(handle), 0, key)
        if rc != 0:
            return [], False
        try:
            array = (ctypes.c_wchar_p * len(files))(*files)
            rc = rm.RmRegisterResources(handle, len(files), array,
                                        0, None, 0, None)
            if rc != 0:
                return [], False
            needed = ctypes.c_uint32(0)
            count = ctypes.c_uint32(0)
            reasons = ctypes.c_uint32(0)
            rc = rm.RmGetList(handle, ctypes.byref(needed),
                              ctypes.byref(count), None, ctypes.byref(reasons))
            if rc == _RM_ERROR_MORE_DATA and needed.value:
                size = int(needed.value)
                infos = (_RM_PROCESS_INFO * size)()
                count = ctypes.c_uint32(size)
                rc = rm.RmGetList(handle, ctypes.byref(needed),
                                  ctypes.byref(count), infos,
                                  ctypes.byref(reasons))
                if rc != 0:
                    return [], False
                names = []
                for index in range(int(count.value)):
                    info = infos[index]
                    name = (info.strAppName or "").strip()
                    service = (info.strServiceShortName or "").strip()
                    pid = int(info.Process.dwProcessId)
                    if not name and service:
                        name = service
                    if not name:
                        name = "PID %d" % pid
                    elif pid:
                        name = "%s (PID %d)" % (name, pid)
                    names.append(name)
                return list(dict.fromkeys(names)), True
            if rc == 0:
                return [], True
            return [], False
        finally:
            try:
                rm.RmEndSession(handle)
            except Exception:
                pass
    except (OSError, ValueError, ctypes.ArgumentError):
        return [], False


def _probe_locked(files):
    """降级打开测试：能独占打开则视为未占用。"""
    blocked = 0
    for path in files:
        try:
            if os.path.isdir(path):
                with os.scandir(path) as it:
                    next(it, None)
                continue
            try:
                with open(path, "rb+"):
                    pass
            except PermissionError:
                with open(path, "rb"):
                    pass
        except OSError:
            blocked += 1
    if blocked:
        return ["未知进程（打开测试失败）"], True
    return [], True


def _sample_files(top, limit=MAX_SAMPLE_FILES):
    """目录取样：广度有限、最多 limit 个文件，避免大目录卡死界面。"""
    out = []
    total = 0
    sampled = 0
    truncated = False
    stack = [top]
    while stack and not truncated:
        current = stack.pop(0)
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            total += int(stat.st_size)
            sampled += 1
            if len(out) < limit:
                out.append(entry.path)
            if sampled >= limit:
                truncated = True
                break
    return out, total, sampled, truncated


def _fmt_time(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def _empty_item(path, note):
    return {
        "path": path,
        "exists": False,
        "size": 0,
        "last_access": "",
        "last_write": "",
        "locked_by": [],
        "risk": "none",
        "note": note,
        "sampled": 0,
        "degraded": False,
    }


def _analyze_one(raw, deadline):
    if not isinstance(raw, str) or not raw.strip():
        return _empty_item(str(raw), "路径为空，已跳过")

    path = os.path.abspath(raw)
    try:
        exists = os.path.exists(path)
    except (OSError, ValueError):
        return _empty_item(path, "路径无效，已跳过")
    if not exists:
        return _empty_item(path, "路径不存在（可能已被清理）")

    try:
        stat = os.stat(path)
        is_dir = os.path.isdir(path)
    except OSError as exc:
        item = _empty_item(path, "无法读取路径信息：%s" % exc)
        item["exists"] = True
        item["risk"] = "medium"
        return item

    sample, total, sampled, truncated = [], int(stat.st_size), 0, False
    if is_dir:
        sample, total, sampled, truncated = _sample_files(path)
        files = sample
    else:
        files = [path]

    notes = []
    locked, degraded = [], False
    if files:
        if time.monotonic() >= deadline:
            notes.append("查询超时，未检查占用")
            degraded = True
        else:
            locked, ok = _rm_locks(files)
            if not ok:
                locked, _ = _probe_locked(files)
                degraded = True
                notes.append("Restart Manager 不可用，已降级为打开测试")
    if truncated:
        notes.append("目录仅取样前 %d 个文件" % MAX_SAMPLE_FILES)
    elif is_dir:
        notes.append("目录取样 %d 个文件" % sampled)
    if locked:
        notes.append("被 %d 个进程占用" % len(locked))

    if locked:
        risk = "high"
    elif total >= _LARGE_BYTES:
        risk = "medium"
        notes.append("体积超过 1GB，删除前建议确认")
    else:
        risk = "low"
    if not notes:
        notes.append("无人占用，可安全清理")

    return {
        "path": path,
        "exists": True,
        "size": total,
        "last_access": _fmt_time(getattr(stat, "st_atime", 0)),
        "last_write": _fmt_time(getattr(stat, "st_mtime", 0)),
        "locked_by": list(locked),
        "risk": risk,
        "note": "；".join(notes),
        "sampled": sampled,
        "degraded": degraded,
    }


def analyze_paths(paths, timeout=2.0):
    """批量分析；每项独立失败不中断，按输入顺序返回等长列表。"""
    try:
        budget = max(0.0, float(timeout if timeout is not None else 2.0))
    except (TypeError, ValueError):
        budget = 2.0
    deadline = time.monotonic() + budget
    items = []
    for raw in paths or []:
        try:
            items.append(_analyze_one(raw, deadline))
        except Exception as exc:  # 单条异常不拖垮整批
            items.append(_empty_item(str(raw), "分析失败：%s" % exc))
    return items


def summarize(items):
    """给出清理建议；verdict: empty/gone/safe/caution/blocked。"""
    items = list(items or [])
    if not items:
        return {"locked_count": 0, "high_risk": 0, "total_bytes": 0,
                "missing_count": 0, "degraded": False,
                "verdict": "empty", "verdict_text": "没有需要分析的项目"}
    locked_count = len([it for it in items if it.get("locked_by")])
    high_risk = len([it for it in items if it.get("risk") == "high"])
    missing = len([it for it in items if not it.get("exists")])
    total_bytes = sum(int(it.get("size") or 0) for it in items
                      if it.get("exists"))
    degraded = any(bool(it.get("degraded")) for it in items)

    if missing == len(items):
        verdict, text = "gone", "项目均已不存在，无需清理"
    elif locked_count:
        verdict = "blocked"
        text = "%d 项被进程占用，建议先关闭相关程序再清理" % locked_count
    elif any(it.get("risk") == "medium" for it in items):
        verdict, text = "caution", "无人占用，但存在大体积项目，请确认后再清理"
    else:
        verdict, text = "safe", "无人占用，可以安全清理"
    if degraded and verdict == "safe":
        text += "（占用检测已降级，结果仅供参考）"
    return {"locked_count": locked_count, "high_risk": high_risk,
            "total_bytes": total_bytes, "missing_count": missing,
            "degraded": degraded, "verdict": verdict, "verdict_text": text}


__all__ = ["analyze_paths", "summarize", "MAX_SAMPLE_FILES"]
