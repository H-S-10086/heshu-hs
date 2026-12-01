# -*- coding: utf-8 -*-
"""原子文件读写（P0：断电/杀进程不产生半截 JSON）。

写入流程固定为：
  1. 在目标同目录创建唯一临时文件（O_EXCL，权限尽量 0o600）
  2. write -> flush -> os.fsync
  3. os.replace 覆盖目标（Windows 上同样可覆盖）

读取流程：文件缺失/为空返回默认值；JSON 损坏时把原始字节备份到
``<path>.bad``，再返回默认值，绝不把异常抛给界面。

本模块不依赖项目内其它模块，可被任意层安全导入。
"""

import json
import os
import time
import uuid

IS_WINDOWS = os.name == "nt"
_LONG_PREFIX = "\\\\?\\"
_TMP_PREFIX = ".hsatomic-"


def _native(path):
    """Windows 长路径前缀；os.replace/open 均接受 \\\\?\\ 形式。"""
    p = os.fspath(path)
    if not IS_WINDOWS or not p:
        return p
    if p.startswith(_LONG_PREFIX):
        return p
    raw = os.path.abspath(p)
    if len(raw) >= 240:
        return _LONG_PREFIX + raw
    return raw


def _parent(path):
    parent = os.path.dirname(os.path.abspath(os.fspath(path)))
    return parent or "."


def ensure_dir(path):
    """创建目录（含多级），返回是否可用。"""
    try:
        d = os.path.abspath(os.fspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        return True
    except OSError:
        return False


def _chmod_private(path, mode):
    """Windows 上 os.chmod 只影响只读位，尽力而为，失败不阻断。"""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _fsync_dir(directory):
    """目录 fsync 仅 POSIX 有效；Windows 打开目录会失败，静默跳过。"""
    if IS_WINDOWS:
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _write_temp(target, data, mode):
    """写入同目录临时文件并 fsync，返回临时文件绝对路径。"""
    directory = _parent(target)
    if not ensure_dir(directory):
        raise OSError("无法创建目录：%s" % directory)
    name = "%s%s.%d.%s.tmp" % (_TMP_PREFIX, os.path.basename(os.fspath(target)),
                               os.getpid(), uuid.uuid4().hex[:8])
    tmp = os.path.join(directory, name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(_native(tmp), flags, mode)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("写入临时文件失败")
            view = view[written:]
        os.fsync(fd)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.remove(_native(tmp))
        except OSError:
            pass
        raise
    os.close(fd)
    _chmod_private(tmp, mode)
    return tmp


def _replace(tmp, target):
    """os.replace 覆盖；被杀软短暂占用时做少量重试。"""
    last = None
    for attempt in range(3):
        try:
            os.replace(_native(tmp), _native(target))
            return
        except OSError as exc:
            last = exc
            if attempt < 2:
                time.sleep(0.05)
    try:
        os.remove(_native(tmp))
    except OSError:
        pass
    raise last


def write_bytes(path, data, mode=0o600):
    """原子写入字节，返回目标绝对路径。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    elif not isinstance(data, (bytes, bytearray, memoryview)):
        data = bytes(data)
    target = os.path.abspath(os.fspath(path))
    tmp = _write_temp(target, bytes(data), mode)
    _replace(tmp, target)
    _chmod_private(target, mode)
    _fsync_dir(_parent(target))
    return target


def read_bytes(path, default=None):
    """读取全部字节；缺失或不可读返回 default。"""
    try:
        with open(_native(path), "rb") as handle:
            return handle.read()
    except (OSError, ValueError):
        return default


def write_json(path, obj, mode=0o600, indent=1):
    """原子写入 JSON（UTF-8，不转义中文），返回目标绝对路径。"""
    text = json.dumps(obj, ensure_ascii=False, indent=indent,
                      sort_keys=False, default=str)
    return write_bytes(path, text.encode("utf-8"), mode=mode)


def _backup_bad(path, raw):
    """把损坏内容另存为 <path>.bad，保留现场供排查。"""
    target = os.path.abspath(os.fspath(path)) + ".bad"
    try:
        with open(_native(target), "wb") as handle:
            handle.write(raw)
        return target
    except OSError:
        return ""


def read_json(path, default=None, keep_bad=True):
    """读取 JSON；损坏时备份 .bad 并返回 default。"""
    raw = read_bytes(path, None)
    if raw is None:
        return default
    if not raw.strip():
        return default
    try:
        text = raw.decode("utf-8-sig")
        return json.loads(text)
    except (UnicodeDecodeError, ValueError, RecursionError):
        if keep_bad:
            _backup_bad(path, raw)
        return default


__all__ = ["write_json", "read_json", "write_bytes", "read_bytes",
           "ensure_dir", "IS_WINDOWS"]
