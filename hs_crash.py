# -*- coding: utf-8 -*-
"""崩溃兜底与诊断包。

  * ``install()``：开启 faulthandler，把原生崩溃栈写入
    ``%LOCALAPPDATA%\\HeShuHS\\logs\\crash.log``，并写"运行中"标记
  * 正常退出调用 ``mark_clean()`` 删除标记；下次启动 ``last_crash()``
    仍看到标记，即说明上次未正常退出
  * ``export_report(dest)``：版本 / OS / 最后 50 行日志 / 崩溃标记，全部脱敏
    （复用 hs_log.redact：token、key、pin、路径只保留首尾）

主控接入（main.py）：
    import hs_crash
    hs_crash.install()
    # 正常退出路径（closeEvent / _on_close 末尾）：
    hs_crash.mark_clean()
"""

import faulthandler
import json
import os
import platform
import sys
import time

import hs_atomic
import hs_log

_TAIL_BYTES = 64 * 1024
_REPORT_LOG_LINES = 50
_MARKER_NAME = "crash_pending.json"
_state = {"installed": False, "file": None, "dir": ""}


def _local_appdata():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"),
            "AppData", "Local")
    return local


def logs_dir():
    path = os.path.join(_local_appdata(), "HeShuHS", "logs")
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def crash_log_path():
    return os.path.join(logs_dir(), "crash.log")


def marker_path():
    return os.path.join(logs_dir(), _MARKER_NAME)


def _version():
    try:
        from version import PC_VERSION
        return str(PC_VERSION)
    except Exception:
        return "unknown"


def _tail(path, lines):
    """读文件尾部若干行；文件不存在返回空列表。"""
    try:
        with open(path, "rb") as handle:
            try:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - _TAIL_BYTES), os.SEEK_SET)
            except OSError:
                handle.seek(0)
            raw = handle.read()
    except OSError:
        return []
    text = raw.decode("utf-8", errors="replace")
    rows = text.splitlines()
    return rows[-max(1, int(lines)):]


def install(all_threads=True, log_dir=None):
    """幂等开启 faulthandler；返回 crash.log 路径，失败返回空串。"""
    if _state["installed"] and _state["file"] is not None:
        return crash_log_path()
    directory = os.path.abspath(log_dir) if log_dir else logs_dir()
    if not hs_atomic.ensure_dir(directory):
        return ""
    path = os.path.join(directory, "crash.log")
    try:
        handle = open(path, "ab", buffering=0)
    except OSError:
        return ""
    try:
        faulthandler.enable(file=handle, all_threads=bool(all_threads))
    except (OSError, ValueError, RuntimeError):
        try:
            handle.close()
        except OSError:
            pass
        return ""
    _state["installed"] = True
    _state["file"] = handle
    _state["dir"] = directory
    marker = {
        "pid": os.getpid(),
        "started": time.time(),
        "version": _version(),
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    try:
        hs_atomic.write_json(os.path.join(directory, _MARKER_NAME), marker)
    except OSError:
        pass
    return path


def mark_clean(log_dir=None):
    """正常退出时删除崩溃标记；返回是否删除了标记。"""
    directory = os.path.abspath(log_dir) if log_dir else (
        _state.get("dir") or logs_dir())
    path = os.path.join(directory, _MARKER_NAME)
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def uninstall(mark=True):
    """关闭 faulthandler 并释放文件句柄（测试与退出时使用）。"""
    try:
        faulthandler.disable()
    except Exception:
        pass
    handle = _state.get("file")
    _state["file"] = None
    _state["installed"] = False
    if handle is not None:
        try:
            handle.close()
        except OSError:
            pass
    if mark:
        return mark_clean()
    return False


def last_crash():
    """读取运行标记；返回 dict（含日志尾部）或 None。"""
    marker = hs_atomic.read_json(marker_path(), None)
    if not isinstance(marker, dict):
        return None
    log_path = crash_log_path()
    tail = _tail(log_path, 20)
    return {
        "pid": marker.get("pid"),
        "started": marker.get("started"),
        "started_text": _fmt(marker.get("started")),
        "version": marker.get("version"),
        "python": marker.get("python"),
        "platform": marker.get("platform"),
        "crash_log": log_path,
        "crash_log_exists": os.path.exists(log_path),
        "log_tail": [hs_log.redact(line) for line in tail],
        "note": "上次运行未正常退出（未见正常退出标记）",
    }


def _fmt(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def _clean(value):
    """递归脱敏：字符串过 hs_log.redact，容器保持结构。"""
    if isinstance(value, str):
        return hs_log.redact(value)
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _build_report():
    log_tail = [hs_log.redact(line) for line in
                _tail(os.path.join(logs_dir(), "hs.log"), _REPORT_LOG_LINES)]
    crash_tail = [hs_log.redact(line) for line in
                  _tail(crash_log_path(), _REPORT_LOG_LINES)]
    report = {
        "schema": 1,
        "generated_at": _fmt(time.time()),
        "app_version": _version(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "log_dir": logs_dir(),
        "hs_log_tail": log_tail,
        "crash_log_tail": crash_tail,
        "last_crash": last_crash(),
    }
    return _clean(report)


def export_report(dest):
    """导出脱敏诊断包（JSON），返回目标路径。"""
    dest = os.path.abspath(os.fspath(dest))
    report = _build_report()
    text = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    return hs_atomic.write_bytes(dest, text.encode("utf-8"), mode=0o600)


__all__ = ["install", "uninstall", "mark_clean", "last_crash",
           "export_report", "crash_log_path", "logs_dir", "marker_path"]
