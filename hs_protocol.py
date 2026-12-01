# -*- coding: utf-8 -*-
"""hs_protocol -- 合枢 HS 链路协议 v3 的消息契约校验（纯标准库）。

设计要点
--------
1. 唯一真源是本文件的 ``_SPEC`` 表：``build_schema()`` 由它生成 draft-07
   JSON Schema，``protocol/v3.schema.json`` 是生成结果的落盘副本。
   ``tests/test_product_protocol.py`` 断言两者字节级一致，防止文档漂移。
2. 校验器是手写的：不依赖 jsonschema，也不读取 schema 文件（避免运行期
   依赖工作目录）。错误信息带 ``消息类型.字段`` 前缀，便于手机端定位。
3. 未知字段一律放行（``additionalProperties: true``）——协议只增不改，
   旧客户端多发字段不能导致新客户端拒收。
4. 未知 ``type`` 直接判错：静默忽略未知类型会让"发错消息"变成"消息丢了"，
   排查成本远高于显式报错。

字段长度上限来源
----------------
* ``text`` / ``clipboard``: 64 KiB 字符级上限，与 link_service 的文本通道一致。
* ``notification.text``: 4096，Android 通知正文实际长度远小于此。
* ``notification_reply.text``: 1024，与 hs_notify.MAX_REPLY 对齐。
* ``bt_file.data``: 蓝牙小文件通道上限 2 MiB，Base64 膨胀 4/3 后取 4 MiB 字符。
"""

import base64
import hashlib
import json
import os
import re

PROTOCOL_VERSION = 3

MAX_TEXT = 64 * 1024
MAX_NOTIFICATION_TEXT = 4096
MAX_REPLY_TEXT = 1024
MAX_BT_FILE_CHARS = 4 * 1024 * 1024
MAX_NAME = 255
MAX_ITEMS = 200

_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")

# 错误文案集中在常量表，方便后续接 hs_i18n（本模块不 import 项目内模块）。
E_OBJ = "消息必须是 JSON 对象"
E_TYPE_MISSING = "type: 缺少必填字段 type"
E_TYPE_KIND = "type: 必须是字符串"
E_TYPE_UNKNOWN = "type: 未知消息类型 %r（v3 不支持）"
E_VERSION = "v: 协议版本必须是 %d" % PROTOCOL_VERSION
E_MISSING = "%s.%s: 缺少必填字段"
E_KIND = "%s.%s: 类型必须是 %s，实际 %s"
E_NULL = "%s.%s: 不允许为 null"
E_LEN_MIN = "%s.%s: 长度不能小于 %d（实际 %d）"
E_LEN_MAX = "%s.%s: 长度超限（最多 %d，实际 %d）"
E_ENUM = "%s.%s: 取值必须是 %s 之一，实际 %r"
E_RANGE = "%s.%s: 数值必须在 %s..%s 之间，实际 %r"
E_PATTERN = "%s.%s: 格式不合法（要求 %s）"
E_B64 = "%s.%s: 不是合法的 Base64（%s）"
E_ITEMS_MAX = "%s.%s: 数组元素不能超过 %d 个（实际 %d）"
E_ITEM_KIND = "%s.%s[%d]: 元素必须是 %s"
E_ONE_OF = "%s: 字段 %s 必须至少提供一个"

_KINDS = {
    "str": "字符串",
    "int": "整数",
    "num": "数值",
    "bool": "布尔值",
    "obj": "对象",
    "arr": "字符串数组",
    "arr_obj": "对象数组",
    "b64": "Base64 字符串",
}


def _f(kind, required=False, **kw):
    """构造一条字段规则。kw: min/max/enum/pattern/items/max_items。"""
    spec = {"kind": kind, "required": bool(required)}
    spec.update(kw)
    return spec


def _s(req=False, lo=0, hi=256, **kw):
    return _f("str", req, min=lo, max=hi, **kw)


def _i(req=False, lo=None, hi=None, **kw):
    return _f("int", req, min=lo, max=hi, **kw)


# ======================================================================
# v3 消息表（真源）
# ======================================================================

_SPEC = {
    "welcome": {
        "server": _s(True, 1, 128),
        "version": _s(False, 0, 32),
        "deviceId": _s(False, 0, 64),
    },
    "ping": {
        "ts": _i(False, 0, 2 ** 53),
        "battery": _i(False, -1, 100),
        "charging": _f("bool"),
        "net": _s(False, 0, 32),
    },
    "pong": {
        "ts": _i(False, 0, 2 ** 53),
    },
    "text": {
        "text": _s(True, 1, MAX_TEXT),
        "from": _s(False, 0, 16, enum=["pc", "phone"]),
        "device": _s(False, 0, 64),
        "ts": _i(False, 0, 2 ** 53),
    },
    "text_ack": {
        "ok": _f("bool", True),
        "error": _s(False, 0, 256),
        "message": _s(False, 0, 256),
    },
    "clipboard": {
        "text": _s(True, 1, MAX_TEXT),
        "from": _s(False, 0, 16, enum=["pc", "phone"]),
        "device": _s(False, 0, 64),
        "ts": _i(False, 0, 2 ** 53),
    },
    "clipboard_history": {
        "items": _f("arr_obj", max_items=MAX_ITEMS),
        "since": _f("num", min=0),
        "limit": _i(False, 1, MAX_ITEMS),
        "count": _i(False, 0, 100000),
        "ok": _f("bool"),
    },
    "clipboard_pin": {
        "id": _s(False, 0, 64),
        "itemId": _s(False, 0, 64),
        "pinned": _f("bool"),
        "ok": _f("bool"),
    },
    "notification": {
        "app": _s(True, 1, 128),
        "title": _s(False, 0, 256),
        "text": _s(False, 0, MAX_NOTIFICATION_TEXT),
        "notificationId": _s(False, 0, 128),
        "id": _s(False, 0, 128),
        "device": _s(False, 0, 64),
        "ts": _i(False, 0, 2 ** 53),
    },
    "notification_reply": {
        "notificationId": _s(False, 0, 128),
        "id": _s(False, 0, 128),
        "text": _s(True, 1, MAX_REPLY_TEXT),
        "ok": _f("bool"),
        "ts": _i(False, 0, 2 ** 53),
    },
    "file": {
        "name": _s(True, 1, MAX_NAME),
        "size": _i(False, 0, 10 ** 13),
        "from": _s(False, 0, 16, enum=["pc", "phone", "peer"]),
        "device": _s(False, 0, 64),
        "ts": _i(False, 0, 2 ** 53),
    },
    "bt_file": {
        "name": _s(True, 1, MAX_NAME),
        "data": _f("b64", True, max=MAX_BT_FILE_CHARS),
        "size": _i(False, 0, 2 * 1024 * 1024),
        "ts": _i(False, 0, 2 ** 53),
    },
    "bt_file_ack": {
        "ok": _f("bool", True),
        "name": _s(False, 0, MAX_NAME),
        "size": _i(False, 0, 2 * 1024 * 1024),
        "error": _s(False, 0, 256),
        "message": _s(False, 0, 256),
    },
    "mic_command": {
        "action": _s(True, 1, 8),
        "ts": _i(False, 0, 2 ** 53),
    },
    "mic_start": {
        "rate": _i(False, enum=[8000, 16000, 22050, 44100, 48000]),
        "channels": _i(False, enum=[1, 2]),
        "bits": _i(False, enum=[8, 16]),
    },
    "mic_stop": {
        "reason": _s(False, 0, 64),
    },
    "mic_ack": {
        "ok": _f("bool", True),
        "requestId": _s(False, 0, 64),
        "message": _s(False, 0, 256),
        "error": _s(False, 0, 256),
        "pending": _f("bool"),
        "playing": _f("bool"),
        "rate": _i(False, enum=[8000, 16000, 22050, 44100, 48000]),
        "channels": _i(False, enum=[1, 2]),
        "bits": _i(False, enum=[8, 16]),
    },
    "mic_stopped": {
        "ok": _f("bool", True),
        "message": _s(False, 0, 256),
        "error": _s(False, 0, 256),
    },
    "device_hello": {
        "deviceId": _s(True, 32, 32, pattern=_HEX32),
        "name": _s(False, 1, 64),
        "platform": _s(False, 0, 32),
        "version": _s(False, 0, 32),
        "permissions": _f("obj"),
    },
    "capability_update": {
        "permissions": _f("obj", True),
        "deviceId": _s(False, 0, 64),
        "denied": _f("arr", items_max=32),
        "policy": _f("obj"),
    },
    "bye": {
        "reason": _s(False, 0, 64),
    },
    "kick": {
        "message": _s(False, 0, 256),
        "reason": _s(False, 0, 64),
        "code": _i(False, 1000, 4999),
    },
}

# 二选一字段组：(类型, 候选字段元组)。例：clipboard_pin 传 id 或 itemId。
_ONE_OF = {
    "clipboard_pin": ("id", "itemId"),
    "notification_reply": ("notificationId", "id"),
}

# 所有消息共享的可选字段。``seq`` 不进加密信封（那由 hs_crypto 维护），
# 但部分客户端会在 JSON 里带一份用于排障，因此这里统一按"正整数"约束，
# 让负数/0 在入口就被挡住。
_COMMON = {
    "seq": _i(False, 1, 2 ** 63 - 1),
}
for _mtype in _SPEC:
    for _name, _rule in _COMMON.items():
        _SPEC[_mtype].setdefault(_name, _rule)

# 对外暴露的枚举（与 schema 的 type.enum 严格一致）。
MESSAGE_TYPES = frozenset(_SPEC)

# Android / PC 双方各自有方向性，这里只标注"谁能发"，供 UI 与测试复用。
DIRECTIONS = {
    "welcome": ("pc",),
    "pong": ("pc",),
    "text_ack": ("pc",),
    "clipboard": ("pc", "phone"),
    "clipboard_history": ("pc", "phone"),
    "clipboard_pin": ("pc", "phone"),
    "file": ("pc",),
    "bt_file_ack": ("pc",),
    "mic_ack": ("pc",),
    "mic_command": ("pc",),
    "mic_stopped": ("pc",),
    "capability_update": ("pc", "phone"),
    "kick": ("pc",),
    "ping": ("pc", "phone"),
    "text": ("pc", "phone"),
    "notification": ("phone",),
    "notification_reply": ("pc", "phone"),
    "bt_file": ("phone",),
    "mic_start": ("phone",),
    "mic_stop": ("phone",),
    "device_hello": ("phone",),
    "bye": ("phone",),
}


# ======================================================================
# 校验
# ======================================================================

def _kind_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _check_base64(text):
    """返回 '' 表示合法，否则返回原因。"""
    if not text:
        return "空字符串"
    if len(text) % 4 != 0:
        return "长度不是 4 的倍数"
    try:
        base64.b64decode(text.encode("ascii"), validate=True)
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        return str(exc) or "解码失败"
    return ""


def _check_field(mtype, name, rule, value):
    """校验单个已存在的字段，返回错误列表。"""
    prefix = "%s.%s" % (mtype, name)
    kind = rule["kind"]
    if value is None:
        return [E_NULL % (mtype, name)]
    if kind == "str" or kind == "b64":
        if not isinstance(value, str):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        n = len(value)
        lo = int(rule.get("min") or 0)
        hi = rule.get("max")
        if n < lo:
            return [E_LEN_MIN % (mtype, name, lo, n)]
        if hi is not None and n > hi:
            return [E_LEN_MAX % (mtype, name, hi, n)]
        if kind == "b64":
            why = _check_base64(value)
            return [E_B64 % (mtype, name, why)] if why else []
        enum = rule.get("enum")
        if enum is not None and value not in enum:
            return [E_ENUM % (mtype, name, "/".join(str(x) for x in enum), value)]
        pattern = rule.get("pattern")
        if pattern is not None and not pattern.match(value):
            return [E_PATTERN % (mtype, name, pattern.pattern)]
        return []
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        return _check_number(mtype, name, rule, value)
    if kind == "num":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        return _check_number(mtype, name, rule, value)
    if kind == "bool":
        if not isinstance(value, bool):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        return []
    if kind == "obj":
        if not isinstance(value, dict):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        return []
    if kind == "arr":
        if not isinstance(value, (list, tuple)):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        cap = rule.get("items_max")
        if cap is not None and len(value) > cap:
            return [E_ITEMS_MAX % (mtype, name, cap, len(value))]
        errors = []
        for i, item in enumerate(value):
            if not isinstance(item, str):
                errors.append(E_ITEM_KIND % (mtype, name, i, "字符串"))
            elif len(item) > 64:
                errors.append(E_LEN_MAX % (mtype, "%s[%d]" % (name, i), 64, len(item)))
        return errors
    if kind == "arr_obj":
        if not isinstance(value, (list, tuple)):
            return [E_KIND % (mtype, name, _KINDS[kind], _kind_name(value))]
        cap = rule.get("max_items")
        if cap is not None and len(value) > cap:
            return [E_ITEMS_MAX % (mtype, name, cap, len(value))]
        errors = []
        for i, item in enumerate(value):
            if not isinstance(item, dict):
                errors.append(E_ITEM_KIND % (mtype, name, i, "对象"))
        return errors
    return [E_KIND % (mtype, name, "未知类型", _kind_name(value))]


def _check_number(mtype, name, rule, value):
    lo = rule.get("min")
    hi = rule.get("max")
    if lo is not None and value < lo:
        return [E_RANGE % (mtype, name, lo, hi if hi is not None else "inf", value)]
    if hi is not None and value > hi:
        return [E_RANGE % (mtype, name, lo if lo is not None else "-inf", hi, value)]
    enum = rule.get("enum")
    if enum is not None and value not in enum:
        return [E_ENUM % (mtype, name, "/".join(str(x) for x in enum), value)]
    return []


def validate_message(obj):
    """校验一条 v3 消息，返回错误列表；空列表表示通过。

    纯函数，不抛异常：任何输入（None / list / 带非字符串键的 dict）都只会
    得到错误字符串。未知字段放行，未知 ``type`` 判错。
    """
    if not isinstance(obj, dict):
        return [E_OBJ]
    mtype = obj.get("type")
    if mtype is None:
        return [E_TYPE_MISSING]
    if not isinstance(mtype, str):
        return [E_TYPE_KIND]
    spec = _SPEC.get(mtype)
    if spec is None:
        return [E_TYPE_UNKNOWN % (mtype,)]

    errors = []
    version = obj.get("v")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, int) or \
                version != PROTOCOL_VERSION:
            errors.append(E_VERSION)

    for name, rule in spec.items():
        if name not in obj:
            if rule["required"]:
                errors.append(E_MISSING % (mtype, name))
            continue
        errors.extend(_check_field(mtype, name, rule, obj[name]))

    group = _ONE_OF.get(mtype)
    if group and not any(obj.get(k) for k in group):
        errors.append(E_ONE_OF % (mtype, "/".join(group)))
    return errors


def is_valid(obj):
    """便捷布尔入口（校验通过返回 True）。"""
    return not validate_message(obj)


def assert_valid(obj):
    """测试/调试用：不合法时抛 ValueError，消息为错误列表拼接。"""
    errors = validate_message(obj)
    if errors:
        raise ValueError("; ".join(errors))
    return obj


def message_type(obj):
    """取消息类型；非 dict 或类型非法时返回 ''。"""
    if not isinstance(obj, dict):
        return ""
    value = obj.get("type")
    return value if isinstance(value, str) and value in _SPEC else ""


# ======================================================================
# 规范化与哈希
# ======================================================================

def canonical_json(obj):
    """canonical JSON 文本：键排序、无多余空白、保留中文原字符。

    注意：hs_crypto.canonical_json 返回 bytes（用于 HMAC 输入），
    这里返回 str（用于日志/哈希/签名文本）。二者序列化规则一致。
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def canonical_bytes(obj):
    """canonical_json 的 UTF-8 字节形式。"""
    return canonical_json(obj).encode("utf-8")


def message_hash(obj):
    """消息 canonical JSON 的 SHA-256 十六进制摘要（64 字符小写）。"""
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def protocol_version():
    return PROTOCOL_VERSION


# ======================================================================
# JSON Schema（draft-07）生成
# ======================================================================

def _prop(rule):
    """字段规则 -> JSON Schema 属性片段。"""
    kind = rule["kind"]
    if kind == "str":
        node = {"type": "string"}
        if rule.get("min"):
            node["minLength"] = int(rule["min"])
        if rule.get("max") is not None:
            node["maxLength"] = int(rule["max"])
    elif kind == "b64":
        node = {"type": "string", "contentEncoding": "base64"}
        if rule.get("min"):
            node["minLength"] = int(rule["min"])
        if rule.get("max") is not None:
            node["maxLength"] = int(rule["max"])
    elif kind == "int":
        node = {"type": "integer"}
        if rule.get("min") is not None:
            node["minimum"] = rule["min"]
        if rule.get("max") is not None:
            node["maximum"] = rule["max"]
    elif kind == "num":
        node = {"type": "number"}
        if rule.get("min") is not None:
            node["minimum"] = rule["min"]
    elif kind == "bool":
        node = {"type": "boolean"}
    elif kind == "obj":
        node = {"type": "object"}
    elif kind == "arr":
        node = {"type": "array", "items": {"type": "string", "maxLength": 64}}
        if rule.get("items_max") is not None:
            node["maxItems"] = int(rule["items_max"])
    elif kind == "arr_obj":
        node = {"type": "array", "items": {"type": "object"}}
        if rule.get("max_items") is not None:
            node["maxItems"] = int(rule["max_items"])
    else:  # pragma: no cover - _SPEC 里不会出现
        node = {}
    if rule.get("enum") is not None:
        node["enum"] = list(rule["enum"])
    if rule.get("pattern") is not None:
        node["pattern"] = rule["pattern"].pattern
    if rule.get("max") is not None and kind in ("str", "b64"):
        node["maxLength"] = int(rule["max"])
    return node


def build_schema():
    """由 _SPEC 生成 draft-07 schema（dict）。

    oneOf 语义：``type`` 选择具体消息定义，因此用 oneOf + const 而不是
    enum，这样每个消息的必填字段可以独立声明。
    """
    defs = {}
    for mtype in sorted(_SPEC):
        spec = _SPEC[mtype]
        props = {name: _prop(rule) for name, rule in sorted(spec.items())}
        # 每条定义都锁定 type 常量：否则 oneOf 会同时命中多条定义
        # （例如 ping 与 pong 都没有必填字段），真实校验器会判为歧义。
        props["type"] = {"const": mtype}
        required = sorted(set(n for n, r in spec.items() if r["required"]) | {"type"})
        node = {
            "type": "object",
            "properties": props,
            "additionalProperties": True,
        }
        if required:
            node["required"] = required
        group = _ONE_OF.get(mtype)
        if group:
            node["anyOf"] = [
                {"required": [name]} for name in group
            ]
        defs[mtype] = node

    schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": "https://heshu.local/protocol/v3.schema.json",
        "title": "HeShu HS 3.x message extensions (over link protocol v2)",
        "description": "WS/HTTP message contract for the 3.x extension layer carried over "
                       "link protocol v2. 'v' is optional; when present it must be 3. "
                       "Unknown fields are allowed (additionalProperties).",
        "definitions": defs,
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "enum": sorted(_SPEC),
            },
            "v": {
                "type": "integer",
                "const": PROTOCOL_VERSION,
            },
        },
        "required": ["type"],
        "additionalProperties": True,
        "oneOf": [
            {"$ref": "#/definitions/%s" % mtype} for mtype in sorted(_SPEC)
        ],
    }
    return schema


def schema_path():
    """protocol/v3.schema.json 的绝对路径（不保证文件存在）。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "protocol", "v3.schema.json")


def load_schema(path=None):
    """读取落盘 schema（json），供契约测试比对。"""
    with open(path or schema_path(), "r", encoding="utf-8") as fh:
        return json.load(fh)


# ======================================================================
# 自检
# ======================================================================

SAMPLE_MESSAGES = {
    "welcome": {"type": "welcome", "server": "DESKTOP-HS"},
    "ping": {"type": "ping", "ts": 1700000000000, "battery": 88, "charging": True},
    "pong": {"type": "pong"},
    "text": {"type": "text", "text": "hello", "from": "pc", "ts": 1700000000000},
    "text_ack": {"type": "text_ack", "ok": True},
    "clipboard": {"type": "clipboard", "text": "copied"},
    "clipboard_history": {"type": "clipboard_history", "items": [], "since": 0,
                          "count": 0},
    "clipboard_pin": {"type": "clipboard_pin", "id": "abc", "pinned": True},
    "notification": {"type": "notification", "app": "WeChat", "title": "t",
                     "text": "body", "ts": 1},
    "notification_reply": {"type": "notification_reply", "notificationId": "n1",
                           "text": "ok", "ok": True},
    "file": {"type": "file", "name": "a.txt", "size": 12, "from": "pc"},
    "bt_file": {"type": "bt_file", "name": "a.txt", "data": "aGVsbG8="},
    "bt_file_ack": {"type": "bt_file_ack", "ok": True, "name": "a.txt"},
    "mic_start": {"type": "mic_start", "rate": 16000, "channels": 1, "bits": 16},
    "mic_command": {"type": "mic_command", "action": "start"},
    "mic_stop": {"type": "mic_stop"},
    "mic_ack": {"type": "mic_ack", "ok": True, "requestId": "r1"},
    "mic_stopped": {"type": "mic_stopped", "ok": True, "message": "stopped"},
    "device_hello": {"type": "device_hello",
                     "deviceId": "0123456789abcdef0123456789abcdef",
                     "name": "Pixel", "platform": "android", "version": "3.0.0"},
    "capability_update": {"type": "capability_update",
                          "permissions": {"files": True}, "denied": []},
    "bye": {"type": "bye"},
    "kick": {"type": "kick", "message": "closed by pc"},
}


def self_check():
    """返回 (ok, errors)：样例消息全部合法且 schema 与表一致。"""
    errors = []
    for mtype, obj in sorted(SAMPLE_MESSAGES.items()):
        for err in validate_message(obj):
            errors.append("%s: %s" % (mtype, err))
    schema = build_schema()
    defs = schema.get("definitions", {})
    if set(defs) != set(MESSAGE_TYPES):
        errors.append("schema definitions 与 MESSAGE_TYPES 不一致")
    if set(schema["properties"]["type"]["enum"]) != set(MESSAGE_TYPES):
        errors.append("schema type.enum 与 MESSAGE_TYPES 不一致")
    return (not errors), errors


if __name__ == "__main__":  # pragma: no cover
    ok, problems = self_check()
    print(json.dumps({"ok": ok, "errors": problems,
                      "types": sorted(MESSAGE_TYPES),
                      "version": PROTOCOL_VERSION},
                     ensure_ascii=False, indent=2))
