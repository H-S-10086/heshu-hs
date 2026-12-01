# -*- coding: utf-8 -*-
"""产品版 3.0 协议契约测试（hs_protocol / protocol/v3.schema.json）。

覆盖方式
--------
* 每条 v3 消息至少 1 个正例 + 1 个反例（表驱动，subTest 定位到具体类型）。
* schema 文件可解析、是 draft-07、且与 ``hs_protocol.build_schema()`` 完全一致
  （防止手改 JSON 后代码与文档漂移）。
* ``hs_protocol.MESSAGE_TYPES`` 与 schema 的 ``type.enum`` / ``definitions`` 一致。
* 与 ``link_service.py`` 源码里实际收发的 ``type`` 字面量交叉核对：
  只读源码文本，不 import（避免拉起网络/线程）。

本文件不联网、不写用户目录、不依赖第三方库。
"""

import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_protocol as hp

SRC = ROOT
SCHEMA_PATH = os.path.join(SRC, "protocol", "v3.schema.json")

# link_service 里已废弃但仍被静默忽略的旧类型（收到后 return，不回复）。
LEGACY_IGNORED_TYPES = {"sheet_hello"}

POSITIVE = dict(hp.SAMPLE_MESSAGES)

NEGATIVE = {
    "welcome": {"type": "welcome"},
    "ping": {"type": "ping", "battery": 200},
    "pong": {"type": "pong", "ts": -1},
    "text": {"type": "text", "text": ""},
    "text_ack": {"type": "text_ack"},
    "clipboard": {"type": "clipboard"},
    "clipboard_history": {"type": "clipboard_history", "items": "nope"},
    "clipboard_pin": {"type": "clipboard_pin", "pinned": True},
    "notification": {"type": "notification", "app": ""},
    "notification_reply": {"type": "notification_reply", "text": "ok"},
    "file": {"type": "file", "name": "a" * 256},
    "bt_file": {"type": "bt_file", "name": "a.txt", "data": "@@@@"},
    "bt_file_ack": {"type": "bt_file_ack", "ok": "yes"},
    "mic_start": {"type": "mic_start", "rate": 12345},
    "mic_command": {"type": "mic_command", "action": 1},
    "mic_stop": {"type": "mic_stop", "reason": 1},
    "mic_ack": {"type": "mic_ack", "ok": False, "requestId": 5},
    "mic_stopped": {"type": "mic_stopped", "message": "x"},
    "device_hello": {"type": "device_hello", "deviceId": "abc"},
    "capability_update": {"type": "capability_update"},
    "bye": {"type": "bye", "reason": "r" * 65},
    "kick": {"type": "kick", "code": 100},
}


class SchemaTests(unittest.TestCase):
    """schema 文件本身的结构与一致性。"""

    @classmethod
    def setUpClass(cls):
        with open(SCHEMA_PATH, "r", encoding="utf-8") as fh:
            cls.raw = fh.read()
        cls.schema = json.loads(cls.raw)

    def test_schema_file_exists_and_parses(self):
        self.assertTrue(os.path.isfile(SCHEMA_PATH))
        self.assertIsInstance(self.schema, dict)
        self.assertGreater(len(self.raw), 1000)

    def test_schema_is_draft07(self):
        self.assertEqual(self.schema.get("$schema"),
                         "http://json-schema.org/draft-07/schema#")
        self.assertIn("$id", self.schema)

    def test_schema_matches_generated(self):
        # 唯一真源是 hs_protocol._SPEC；文件必须等于生成结果。
        self.assertEqual(self.schema, hp.build_schema())

    def test_schema_type_enum_matches_message_types(self):
        enum = set(self.schema["properties"]["type"]["enum"])
        self.assertEqual(enum, set(hp.MESSAGE_TYPES))
        self.assertEqual(len(enum), 22)

    def test_schema_definitions_match_message_types(self):
        defs = self.schema.get("definitions") or {}
        self.assertEqual(set(defs), set(hp.MESSAGE_TYPES))

    def test_schema_required_fields_match_validator(self):
        # 每条消息的 required 必须与 validator 认定的一致：
        # 只有 {"type": ...} 就应当被拒（除非该消息确实没有必填字段）。
        defs = self.schema["definitions"]
        for mtype, obj in POSITIVE.items():
            with self.subTest(mtype=mtype):
                declared = set(defs[mtype].get("required") or [])
                # 每条定义都必须锁定 type 常量，否则 oneOf 无从判断。
                self.assertIn("type", declared)
                self.assertEqual(defs[mtype]["properties"]["type"], {"const": mtype})
                required = declared - {"type"}
                minimal = hp.validate_message({"type": mtype})
                expect_ok = not required and mtype not in hp._ONE_OF
                self.assertEqual(not minimal, expect_ok,
                                 "%s 的必填字段声明与实际校验不一致" % mtype)
                for name in required:
                    broken = {k: v for k, v in obj.items() if k != name}
                    self.assertTrue(hp.validate_message(broken),
                                    "%s 缺 %s 应报错" % (mtype, name))

    def test_schema_additional_properties_allowed(self):
        for mtype, node in self.schema["definitions"].items():
            with self.subTest(mtype=mtype):
                self.assertTrue(node.get("additionalProperties") is True)

    def test_schema_one_of_lists_every_type(self):
        refs = [item.get("$ref") for item in self.schema.get("oneOf") or []]
        self.assertEqual(len(refs), len(hp.MESSAGE_TYPES))
        self.assertEqual({r.rsplit("/", 1)[-1] for r in refs},
                         set(hp.MESSAGE_TYPES))


class PositiveTests(unittest.TestCase):
    """每条消息的正例。"""

    def test_positive_samples_cover_all_types(self):
        self.assertEqual(set(POSITIVE), set(hp.MESSAGE_TYPES))

    def test_positive_all_types_pass(self):
        for mtype, obj in sorted(POSITIVE.items()):
            with self.subTest(mtype=mtype):
                self.assertEqual(hp.validate_message(obj), [])
                self.assertTrue(hp.is_valid(obj))
                self.assertEqual(hp.message_type(obj), mtype)
                self.assertIs(hp.assert_valid(obj), obj)

    def test_positive_with_extra_unknown_fields(self):
        obj = {"type": "ping", "futureField": {"a": [1, 2]}, "x": None}
        self.assertEqual(hp.validate_message(obj), [])

    def test_positive_with_explicit_version(self):
        self.assertEqual(hp.validate_message({"type": "pong", "v": 3}), [])
        self.assertEqual(hp.validate_message({"type": "pong", "v": hp.PROTOCOL_VERSION}), [])


class NegativeTests(unittest.TestCase):
    """每条消息的反例。"""

    def test_negative_table_covers_all_types(self):
        self.assertEqual(set(NEGATIVE), set(hp.MESSAGE_TYPES))

    def test_negative_all_types_rejected(self):
        for mtype, obj in sorted(NEGATIVE.items()):
            with self.subTest(mtype=mtype):
                errors = hp.validate_message(obj)
                self.assertTrue(errors, "%s 的反例应被拒绝" % mtype)
                self.assertIn(mtype, errors[0])
                with self.assertRaises(ValueError):
                    hp.assert_valid(obj)

    def test_missing_type(self):
        self.assertEqual(hp.validate_message({}), [hp.E_TYPE_MISSING])
        self.assertEqual(hp.validate_message({"text": "hi"}), [hp.E_TYPE_MISSING])

    def test_type_not_string(self):
        for value in (1, None, [], {}):
            with self.subTest(value=value):
                errors = hp.validate_message({"type": value})
                self.assertTrue(errors)
        self.assertEqual(hp.validate_message({"type": 5}), [hp.E_TYPE_KIND])

    def test_unknown_type(self):
        errors = hp.validate_message({"type": "teleport"})
        self.assertEqual(len(errors), 1)
        self.assertIn("teleport", errors[0])
        self.assertIn("未知消息类型", errors[0])

    def test_non_object_input(self):
        for value in (None, [], "ping", 42, b"{}"):
            with self.subTest(value=value):
                errors = hp.validate_message(value)
                self.assertEqual(errors, [hp.E_OBJ])
                self.assertEqual(hp.message_type(value), "")

    def test_overlong_text(self):
        ok = {"type": "text", "text": "a" * hp.MAX_TEXT}
        self.assertEqual(hp.validate_message(ok), [])
        errors = hp.validate_message({"type": "text", "text": "a" * (hp.MAX_TEXT + 1)})
        self.assertEqual(len(errors), 1)
        self.assertIn("长度超限", errors[0])
        self.assertIn(str(hp.MAX_TEXT), errors[0])

    def test_overlong_clipboard(self):
        errors = hp.validate_message({"type": "clipboard",
                                      "text": "x" * (hp.MAX_TEXT + 1)})
        self.assertTrue(errors)

    def test_null_field_rejected(self):
        self.assertIn("不允许为 null",
                      hp.validate_message({"type": "text", "text": None})[0])

    def test_illegal_base64(self):
        bad = ["@@@@", "a", "abc", "aGVsbG8", "===="]
        for data in bad:
            with self.subTest(data=data):
                errors = hp.validate_message({"type": "bt_file",
                                              "name": "a.bin", "data": data})
                self.assertTrue(errors, "%r 应被判定为非法 Base64" % data)
                self.assertIn("Base64", errors[0])

    def test_legal_base64_variants(self):
        for data in ("aGVsbG8=", "aGVsbG8h", "AA==", "AAAA"):
            with self.subTest(data=data):
                self.assertEqual(
                    hp.validate_message({"type": "bt_file", "name": "a", "data": data}),
                    [])

    def test_negative_seq(self):
        errors = hp.validate_message({"type": "ping", "seq": -1})
        self.assertEqual(len(errors), 1)
        self.assertIn("seq", errors[0])
        self.assertIn("-1", errors[0])

    def test_zero_seq_rejected(self):
        self.assertTrue(hp.validate_message({"type": "ping", "seq": 0}))

    def test_seq_kind(self):
        for value in ("1", 1.0, True, [1]):
            with self.subTest(value=value):
                self.assertTrue(hp.validate_message({"type": "ping", "seq": value}))

    def test_version_field_mismatch(self):
        errors = hp.validate_message({"type": "pong", "v": 2})
        self.assertEqual(errors, [hp.E_VERSION])
        self.assertTrue(hp.validate_message({"type": "pong", "v": "3"}))
        self.assertTrue(hp.validate_message({"type": "pong", "v": True}))

    def test_clipboard_pin_requires_id_or_item_id(self):
        self.assertTrue(hp.validate_message({"type": "clipboard_pin"}))
        self.assertEqual(hp.validate_message({"type": "clipboard_pin", "itemId": "x"}), [])
        self.assertEqual(hp.validate_message({"type": "clipboard_pin", "id": "x"}), [])

    def test_notification_reply_requires_id(self):
        errors = hp.validate_message({"type": "notification_reply", "text": "hi"})
        self.assertIn("必须至少提供一个", errors[-1])
        self.assertEqual(
            hp.validate_message({"type": "notification_reply", "id": "n", "text": "hi"}),
            [])

    def test_device_hello_device_id_pattern(self):
        ok = {"type": "device_hello", "deviceId": "a" * 32}
        self.assertEqual(hp.validate_message(ok), [])
        for bad in ("z" * 32, "a" * 31, "a" * 33, "g" * 32):
            with self.subTest(bad=bad):
                self.assertTrue(hp.validate_message(
                    {"type": "device_hello", "deviceId": bad}))

    def test_enum_from_field(self):
        self.assertEqual(hp.validate_message(
            {"type": "text", "text": "a", "from": "phone"}), [])
        errors = hp.validate_message({"type": "text", "text": "a", "from": "tablet"})
        self.assertIn("取值必须是", errors[0])

    def test_enum_mic_rate(self):
        for rate in (8000, 16000, 22050, 44100, 48000):
            with self.subTest(rate=rate):
                self.assertEqual(hp.validate_message({"type": "mic_start", "rate": rate}), [])
        self.assertTrue(hp.validate_message({"type": "mic_start", "rate": 96000}))

    def test_kick_code_range(self):
        self.assertEqual(hp.validate_message({"type": "kick", "code": 1000}), [])
        self.assertTrue(hp.validate_message({"type": "kick", "code": 999}))
        self.assertTrue(hp.validate_message({"type": "kick", "code": 5000}))

    def test_bool_field_is_strict(self):
        for value in (1, 0, "true", None):
            with self.subTest(value=value):
                self.assertTrue(hp.validate_message({"type": "text_ack", "ok": value}))

    def test_int_field_rejects_float_and_bool(self):
        self.assertTrue(hp.validate_message({"type": "ping", "battery": 80.5}))
        self.assertTrue(hp.validate_message({"type": "ping", "battery": True}))
        self.assertEqual(hp.validate_message({"type": "ping", "battery": 80}), [])

    def test_array_item_types(self):
        self.assertTrue(hp.validate_message({"type": "capability_update",
                                             "permissions": {},
                                             "denied": ["files", 1]}))
        self.assertTrue(hp.validate_message({"type": "capability_update",
                                             "permissions": {},
                                             "denied": ["f" * 65]}))
        self.assertEqual(hp.validate_message({"type": "capability_update",
                                              "permissions": {},"denied": ["files"]}), [])

    def test_array_of_objects(self):
        self.assertTrue(hp.validate_message({"type": "clipboard_history",
                                             "items": ["x"]}))
        self.assertEqual(hp.validate_message({"type": "clipboard_history",
                                              "items": [{"text": "x"}]}), [])

    def test_items_max(self):
        items = [{"text": "x"}] * (hp.MAX_ITEMS + 1)
        errors = hp.validate_message({"type": "clipboard_history", "items": items})
        self.assertIn("元素不能超过", errors[0])

    def test_object_field(self):
        self.assertTrue(hp.validate_message({"type": "capability_update",
                                             "permissions": ["files"]}))
        self.assertTrue(hp.validate_message({"type": "device_hello",
                                             "deviceId": "a" * 32,
                                             "permissions": "files"}))

    def test_notification_reply_max_length(self):
        ok = {"type": "notification_reply", "id": "n", "text": "x" * hp.MAX_REPLY_TEXT}
        self.assertEqual(hp.validate_message(ok), [])
        bad = dict(ok, text="x" * (hp.MAX_REPLY_TEXT + 1))
        self.assertTrue(hp.validate_message(bad))

    def test_text_ack_missing_ok(self):
        self.assertEqual(len(hp.validate_message({"type": "text_ack"})), 1)

    def test_error_messages_carry_field_prefix(self):
        errors = hp.validate_message({"type": "file", "name": ""})
        self.assertEqual(errors[0], "file.name: 长度不能小于 1（实际 0）")


class SerializationTests(unittest.TestCase):
    """canonical_json / message_hash。"""

    def test_canonical_json_sorted(self):
        self.assertEqual(hp.canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_canonical_json_no_spaces(self):
        text = hp.canonical_json({"type": "text", "text": "a b"})
        self.assertNotIn(", ", text)
        self.assertNotIn(": ", text)

    def test_canonical_json_keeps_unicode(self):
        text = hp.canonical_json({"text": "中文"})
        self.assertIn("中文", text)
        self.assertEqual(hp.canonical_bytes({"text": "中文"}).decode("utf-8"), text)

    def test_canonical_json_is_stable_across_key_order(self):
        a = hp.canonical_json({"type": "text", "text": "x", "ts": 1})
        b = hp.canonical_json({"ts": 1, "text": "x", "type": "text"})
        self.assertEqual(a, b)

    def test_message_hash_shape(self):
        digest = hp.message_hash({"type": "pong"})
        self.assertEqual(len(digest), 64)
        self.assertTrue(all(c in "0123456789abcdef" for c in digest))

    def test_message_hash_detects_change(self):
        base = hp.message_hash({"type": "text", "text": "a"})
        changed = hp.message_hash({"type": "text", "text": "b"})
        self.assertNotEqual(base, changed)

    def test_message_hash_ignores_key_order(self):
        self.assertEqual(hp.message_hash({"b": 1, "a": 2}),
                         hp.message_hash({"a": 2, "b": 1}))

    def test_message_hash_known_value(self):
        # canonical 文本 '{"a":1}' 的 SHA-256，用于防止序列化规则被悄悄改掉。
        self.assertEqual(
            hp.message_hash({"a": 1}),
            "015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862")

    def test_canonical_json_rejects_unserializable(self):
        with self.assertRaises(TypeError):
            hp.canonical_json({"x": object()})


class CrossCheckTests(unittest.TestCase):
    """与 link_service 源码的一致性（只读文本，不 import）。"""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(SRC, "link_service.py")
        with open(path, "r", encoding="utf-8") as fh:
            cls.source = fh.read()
        cls.sent = set(re.findall(r'"type"\s*:\s*"([a-z_]+)"', cls.source))
        cls.handled = set(re.findall(r'mtype\s*==\s*"([a-z_]+)"', cls.source))

    def test_every_protocol_type_appears_in_link_service(self):
        missing = sorted(set(hp.MESSAGE_TYPES) - (self.sent | self.handled))
        self.assertEqual(missing, [], "协议声明了 link_service 不处理的类型")

    def test_no_unknown_wire_type_in_link_service(self):
        extra = sorted((self.sent | self.handled) - set(hp.MESSAGE_TYPES)
                       - LEGACY_IGNORED_TYPES)
        self.assertEqual(extra, [], "link_service 收发了协议未声明的类型")

    def test_legacy_types_are_explicitly_ignored(self):
        for mtype in LEGACY_IGNORED_TYPES:
            with self.subTest(mtype=mtype):
                self.assertIn('mtype == "%s"' % mtype, self.source)
                self.assertNotIn(mtype, hp.MESSAGE_TYPES)

    def test_directions_cover_all_types(self):
        self.assertEqual(set(hp.DIRECTIONS), set(hp.MESSAGE_TYPES))
        for mtype, sides in hp.DIRECTIONS.items():
            with self.subTest(mtype=mtype):
                self.assertTrue(set(sides) <= {"pc", "phone"})
                self.assertTrue(sides)


class ModuleTests(unittest.TestCase):
    """模块级常量与自检。"""

    def test_protocol_version(self):
        self.assertEqual(hp.PROTOCOL_VERSION, 3)
        self.assertEqual(hp.protocol_version(), 3)

    def test_message_types_immutable(self):
        self.assertIsInstance(hp.MESSAGE_TYPES, frozenset)
        self.assertEqual(len(hp.MESSAGE_TYPES), 22)

    def test_message_types_exact_set(self):
        expected = {
            "welcome", "ping", "pong", "text", "text_ack", "clipboard",
            "clipboard_history", "clipboard_pin", "notification",
            "notification_reply", "file", "bt_file", "bt_file_ack",
            "mic_start", "mic_stop", "mic_ack", "mic_stopped", "mic_command",
            "device_hello", "capability_update", "bye", "kick",
        }
        self.assertEqual(set(hp.MESSAGE_TYPES), expected)

    def test_self_check(self):
        ok, errors = hp.self_check()
        self.assertTrue(ok, errors)
        self.assertEqual(errors, [])

    def test_schema_path_points_at_packaged_file(self):
        self.assertEqual(os.path.normcase(hp.schema_path()),
                         os.path.normcase(SCHEMA_PATH))
        self.assertEqual(hp.load_schema(), hp.build_schema())


if __name__ == "__main__":
    unittest.main(verbosity=2)
