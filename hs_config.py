# -*- coding: utf-8 -*-
"""用户配置（schema_version = 3）。

位置：``%LOCALAPPDATA%\\HeShuHS\\config.json``
特性：
  * 字段白名单 + 类型/取值范围校验，未知键不落盘
  * 缺失文件自动以默认值创建（兼容 2.x 无该文件的老用户）
  * ``migrate()`` 幂等：补齐默认项、纠正非法值、升级 schema
  * ``set()`` 后自动保存，可 debounce（默认 0.5s，线程安全）

主控接入（main.py）：
    import hs_config
    cfg = hs_config.Config()
    cfg.get("theme"); cfg.set("language", "en")
"""

import os
import re
import threading

import hs_atomic

SCHEMA_VERSION = 3

DEFAULTS = {
    "theme": "light",
    "language": "zh",
    "telemetry": False,
    "undo_days": 7,
    "clipboard_limit": 200,
    "llm_url": "",
    "onboarding_done": False,
    "tray_enabled": True,
    "hotkey": "ctrl+alt+h",
    "notify_days": 7,
    "quarantine_quota_gb": 20,
    "ui_font_percent": 100,
}

_TYPES = {
    "theme": str,
    "language": str,
    "telemetry": bool,
    "undo_days": int,
    "clipboard_limit": int,
    "llm_url": str,
    "onboarding_done": bool,
    "tray_enabled": bool,
    "hotkey": str,
    "notify_days": int,
    "quarantine_quota_gb": int,
    "ui_font_percent": int,
}

_CHOICES = {
    "theme": ("light", "dark", "system"),
    "language": ("zh", "en"),
}

_RANGES = {
    "undo_days": (1, 365),
    "clipboard_limit": (10, 2000),
    "notify_days": (1, 30),
    "quarantine_quota_gb": (1, 500),
    "ui_font_percent": (80, 160),
}

_BOOL_TEXT = {
    "true": True, "1": True, "yes": True, "on": True,
    "false": False, "0": False, "no": False, "off": False,
}

_HOTKEY_RE = re.compile(r"^(?:[a-z0-9]+\+)*[a-z0-9]+$")
_URL_RE = re.compile(r"^https?://\S+$")

_MAX_STR = 500


def state_dir():
    """%LOCALAPPDATA%\\HeShuHS（每次调用重新读取环境，便于测试隔离）。"""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"),
            "AppData", "Local")
    return os.path.join(local, "HeShuHS")


def default_path():
    return os.path.join(state_dir(), "config.json")


def backup_dir():
    """本机备份统一目录：%LOCALAPPDATA%\\HeShuHS\\backups"""
    return os.path.join(state_dir(), "backups")


class ConfigError(ValueError):
    """配置值非法。"""


class Config(object):
    """线程安全的配置对象；所有读写都在锁内完成。"""

    DEFAULTS = dict(DEFAULTS)
    SCHEMA_VERSION = SCHEMA_VERSION

    def __init__(self, path=None, debounce=0.5):
        self.path = os.path.abspath(os.fspath(path) if path else default_path())
        self.debounce = max(0.0, float(debounce or 0.0))
        self._lock = threading.RLock()
        self._data = {}
        self._dirty = False
        self._timer = None
        self.load()

    # ------------------------------------------------------------------
    # 读取 / 写盘
    # ------------------------------------------------------------------

    def load(self):
        raw = hs_atomic.read_json(self.path, None)
        existed = os.path.exists(self.path)
        with self._lock:
            self._data = dict(raw) if isinstance(raw, dict) else {}
        changes = self.migrate()
        if not existed and not changes:
            self.save()
        return self

    def reload(self):
        return self.load()

    def migrate(self):
        """补齐/校验字段并升级 schema；返回变更说明列表，二次调用为空。"""
        with self._lock:
            changes = self._migrate_locked()
            snapshot = dict(self._data)
        if changes:
            hs_atomic.write_json(self.path, snapshot)
            with self._lock:
                self._dirty = False
        return changes

    def _migrate_locked(self):
        changes = []
        data = dict(self._data) if isinstance(self._data, dict) else {}
        try:
            version = int(data.get("schema_version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version != SCHEMA_VERSION:
            changes.append("schema_version: %s -> %s" % (version, SCHEMA_VERSION))
            data["schema_version"] = SCHEMA_VERSION
            if 0 < version < SCHEMA_VERSION:
                data["migrated_from"] = version

        for key, default in DEFAULTS.items():
            if key not in data:
                data[key] = default
                changes.append("补充默认项: " + key)
                continue
            try:
                coerced = self._coerce(key, data[key])
            except ValueError:
                changes.append("重置非法项: " + key)
                data[key] = default
                continue
            if coerced != data[key]:
                changes.append("规范化: " + key)
            data[key] = coerced

        allowed = set(DEFAULTS) | {"schema_version", "migrated_from"}
        for key in list(data):
            if key not in allowed:
                changes.append("移除未知字段: " + str(key))
                data.pop(key, None)

        self._data = data
        return changes

    def save(self):
        """立即原子写盘；返回目标路径。"""
        with self._lock:
            self._cancel_timer()
            data = dict(self._data)
            data["schema_version"] = SCHEMA_VERSION
            self._dirty = False
        return hs_atomic.write_json(self.path, data)

    def flush(self):
        """把 debounce 中的改动立刻落盘。"""
        with self._lock:
            dirty = self._dirty
            self._cancel_timer()
        if dirty:
            return self.save()
        return self.path

    close = flush

    # ------------------------------------------------------------------
    # 键值访问
    # ------------------------------------------------------------------

    def get(self, key, default=None):
        with self._lock:
            if key == "schema_version":
                return self._data.get("schema_version", SCHEMA_VERSION)
            if key not in DEFAULTS:
                return default
            value = self._data.get(key, DEFAULTS[key])
        try:
            return self._coerce(key, value)
        except ValueError:
            return default if default is not None else DEFAULTS[key]

    def set(self, key, value):
        """校验后写入并（debounce）保存；未知键抛 KeyError，非法值抛 ValueError。"""
        if key not in DEFAULTS:
            raise KeyError("未知配置项: %s" % key)
        coerced = self._coerce(key, value)
        with self._lock:
            self._data[key] = coerced
            self._data["schema_version"] = SCHEMA_VERSION
            self._dirty = True
        self._schedule_save()
        return True

    def update(self, values):
        """批量写入；任一键非法则整体不写。"""
        if not isinstance(values, dict):
            raise TypeError("update 需要 dict")
        prepared = {}
        for key, value in values.items():
            if key not in DEFAULTS:
                raise KeyError("未知配置项: %s" % key)
            prepared[key] = self._coerce(key, value)
        with self._lock:
            self._data.update(prepared)
            self._data["schema_version"] = SCHEMA_VERSION
            self._dirty = True
        self._schedule_save()
        return sorted(prepared)

    def reset(self, key=None):
        """恢复单项或全部默认值。"""
        with self._lock:
            if key is None:
                self._data = dict(DEFAULTS)
                self._data["schema_version"] = SCHEMA_VERSION
            else:
                if key not in DEFAULTS:
                    raise KeyError("未知配置项: %s" % key)
                self._data[key] = DEFAULTS[key]
            self._dirty = True
        self._schedule_save()
        return True

    def as_dict(self):
        with self._lock:
            out = {k: self._data.get(k, v) for k, v in DEFAULTS.items()}
            out["schema_version"] = SCHEMA_VERSION
        return out

    # ------------------------------------------------------------------
    # 内部：校验与延迟保存
    # ------------------------------------------------------------------

    def _coerce(self, key, value):
        kind = _TYPES[key]
        if kind is bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            if isinstance(value, str):
                hit = _BOOL_TEXT.get(value.strip().lower())
                if hit is not None:
                    return hit
            raise ConfigError("%s 需要布尔值" % key)

        if kind is int:
            if isinstance(value, bool):
                raise ConfigError("%s 需要整数" % key)
            if isinstance(value, int):
                number = value
            elif isinstance(value, float) and value.is_integer():
                number = int(value)
            elif isinstance(value, str):
                text = value.strip()
                try:
                    number = int(text, 10)
                except ValueError:
                    raise ConfigError("%s 需要整数" % key)
            else:
                raise ConfigError("%s 需要整数" % key)
            low, high = _RANGES[key]
            if not (low <= number <= high):
                raise ConfigError("%s 需在 %d..%d 之间" % (key, low, high))
            return number

        if not isinstance(value, str):
            raise ConfigError("%s 需要字符串" % key)
        text = value.strip()
        if len(text) > _MAX_STR:
            raise ConfigError("%s 过长（上限 %d）" % (key, _MAX_STR))
        allowed = _CHOICES.get(key)
        if allowed is not None and text not in allowed:
            raise ConfigError("%s 只能是 %s" % (key, "/".join(allowed)))
        if key == "llm_url" and text:
            if not _URL_RE.match(text):
                raise ConfigError("llm_url 必须是 http(s) 地址")
        if key == "hotkey" and text and not _HOTKEY_RE.match(text.lower()):
            raise ConfigError("hotkey 格式应形如 ctrl+alt+h")
        if key == "hotkey":
            return text.lower()
        return text

    def _schedule_save(self):
        with self._lock:
            if self.debounce <= 0:
                immediate = True
            else:
                immediate = False
                self._cancel_timer()
                self._timer = threading.Timer(self.debounce, self._on_timer)
                self._timer.daemon = True
                self._timer.start()
        if immediate:
            self.save()

    def _on_timer(self):
        with self._lock:
            self._timer = None
            if not self._dirty:
                return
        try:
            self.save()
        except OSError:
            pass

    def _cancel_timer(self):
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def __repr__(self):
        return "<Config %s schema=%s>" % (self.path, SCHEMA_VERSION)


__all__ = ["Config", "ConfigError", "DEFAULTS", "SCHEMA_VERSION",
           "default_path", "state_dir"]
