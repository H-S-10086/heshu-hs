# -*- coding: utf-8 -*-
"""
合枢 HS 统一日志（E4）

  * 标准库 logging，文件 %LOCALAPPDATA%/HeShuHS/logs/hs.log
  * RotatingFileHandler：5MB x 3 备份
  * sys.excepthook / threading.excepthook 兜底捕获未处理异常
  * 脱敏：token / key / PIN / 配对码 / 路径只保留首尾 8 字符
  * export_log(dest) 供主控做"导出日志"入口

主控接入（main.py）：
    import hs_log
    hs_log.setup()
    hs_log.install_excepthook()
    # 退出前：hs_log.shutdown()
"""

import logging
import os
import re
import shutil
import sys
import tempfile
import threading
from logging.handlers import RotatingFileHandler

LOG_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local"),
    "HeShuHS", "logs")
LOG_FILE = os.path.join(LOG_DIR, "hs.log")
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 3

_LOGGER_NAME = "heshu.hs"
_lock = threading.RLock()
_configured = False
_original_excepthook = None
_original_thread_excepthook = None


# ---------------------------------------------------------------------------
# 脱敏
# ---------------------------------------------------------------------------

def _mask(value):
    """只保留首尾 8 个字符；短值整体打码"""
    text = str(value or "")
    if len(text) <= 16:
        return "*" * len(text) if text else ""
    return text[:8] + "..." + text[-8:]


_SECRET_RE = re.compile(
    r"(?i)\b(token|key|nonce|secret|pin|password|passwd|pwd|accesscode|"
    r"paircode|code|凭据|密码|访问码|配对码)"
    r"(\s*[\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9+/=_\-\.]{4,})")
_QUERY_SECRET_RE = re.compile(r"(?i)([?&])([tknu])=([^&\s]+)")
_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/][^\s\"'|;:]*|\\\\[^\s\"'|;:]+)")
_DEEPLINK_RE = re.compile(r"cmlink://[^\s]+")


def redact(message):
    """对一条日志文本做脱敏；可重复调用（幂等）"""
    text = str(message or "")

    def _secret_sub(m):
        return m.group(1) + m.group(2) + _mask(m.group(3))

    text = _SECRET_RE.sub(_secret_sub, text)

    def _query_sub(m):
        return m.group(1) + m.group(2) + "=" + _mask(m.group(3))

    text = _QUERY_SECRET_RE.sub(_query_sub, text)
    text = _DEEPLINK_RE.sub(lambda m: _mask(m.group(0)), text)
    text = _PATH_RE.sub(lambda m: _mask(m.group(0)), text)
    return text


class _RedactFilter(logging.Filter):
    def filter(self, record):
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:
            record.msg = "[log redaction failed]"
            record.args = ()
        return True


# ---------------------------------------------------------------------------
# 初始化
# ---------------------------------------------------------------------------

def setup(level=logging.INFO):
    """幂等初始化；返回 logger。日志目录不可写时降级到临时目录。"""
    global _configured
    with _lock:
        if _configured:
            return logging.getLogger(_LOGGER_NAME)

        logger = logging.getLogger(_LOGGER_NAME)
        logger.setLevel(level)
        logger.propagate = False

        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            path = LOG_FILE
        except Exception:
            path = os.path.join(tempfile.gettempdir(), "hs.log")

        handler = RotatingFileHandler(
            path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))
        handler.addFilter(_RedactFilter())
        logger.addHandler(handler)
        _configured = True
        logger.info("hs_log initialized: %s", path)
        return logger


def get_logger():
    if not _configured:
        return setup()
    return logging.getLogger(_LOGGER_NAME)


def log_exception(context=""):
    """在 except 分支里调用，写完整堆栈（同样经过脱敏）"""
    logger = get_logger()
    try:
        logger.exception("unhandled error: %s", context or "unknown")
    except Exception:
        pass


def install_excepthook():
    """安装 sys / threading 的未捕获异常兜底；可重复调用。"""
    global _original_excepthook, _original_thread_excepthook
    with _lock:
        setup()
        if _original_excepthook is None:
            _original_excepthook = sys.excepthook

            def hook(exc_type, exc, tb):
                try:
                    get_logger().error(
                        "uncaught exception: %s: %s",
                        exc_type.__name__, exc, exc_info=(exc_type, exc, tb))
                except Exception:
                    pass
                if _original_excepthook is not None:
                    _original_excepthook(exc_type, exc, tb)

            sys.excepthook = hook

        if _original_thread_excepthook is None and hasattr(threading, "excepthook"):
            _original_thread_excepthook = threading.excepthook

            def thread_hook(args):
                try:
                    get_logger().error(
                        "uncaught thread exception: %s: %s",
                        args.exc_type.__name__, args.exc_value,
                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
                except Exception:
                    pass
                if _original_thread_excepthook is not None:
                    _original_thread_excepthook(args)

            threading.excepthook = thread_hook
    return sys.excepthook


def uninstall_excepthook():
    global _original_excepthook, _original_thread_excepthook
    with _lock:
        if _original_excepthook is not None:
            sys.excepthook = _original_excepthook
            _original_excepthook = None
        if (_original_thread_excepthook is not None
                and hasattr(threading, "excepthook")):
            threading.excepthook = _original_thread_excepthook
            _original_thread_excepthook = None


def shutdown():
    """主控退出前调用，flush 并释放文件句柄"""
    global _configured
    with _lock:
        if not _configured:
            return
        for h in list(logging.getLogger(_LOGGER_NAME).handlers):
            try:
                h.flush()
                h.close()
            except Exception:
                pass
            logging.getLogger(_LOGGER_NAME).removeHandler(h)
        _configured = False


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def export_log(dest):
    """
    导出日志到 dest（文件或目录）。轮转文件按旧到新顺序拼接，
    并返回最终文件路径；失败返回空串。
    """
    setup()
    try:
        dest = os.fspath(dest)
        if os.path.isdir(dest):
            dest = os.path.join(dest, "hs.log")
        parent = os.path.dirname(os.path.abspath(dest))
        if parent:
            os.makedirs(parent, exist_ok=True)

        sources = []
        for i in range(BACKUP_COUNT, 0, -1):
            candidate = LOG_FILE + "." + str(i)
            if os.path.isfile(candidate):
                sources.append(candidate)
        if os.path.isfile(LOG_FILE):
            sources.append(LOG_FILE)

        with open(dest, "wb") as out:
            for src in sources:
                with open(src, "rb") as inp:
                    shutil.copyfileobj(inp, out)
        return dest
    except Exception:
        get_logger().exception("export_log failed")
        return ""
