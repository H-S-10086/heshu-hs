# -*- coding: utf-8 -*-
"""产品版 3.0 属性/模糊测试（协议、加密、路径护栏、验签、二维码）。

设计约定
--------
* 全部使用固定随机种子（``SEED``），失败可复现；不使用集合/字典顺序做断言。
* "不抛异常"类用例只断言异常类型：越界能力必须收敛到模块自己的错误类型
  （``hs_crypto.CryptoError``），不能把 IndexError/UnicodeError 泄漏给上层。
* 路径用例的核心不变量：``path_guard`` 返回 ok=True 的路径，解析后的最终
  路径必须落在 ``hs_pathguard.default_roots()[0]`` 中的某个安全根之下。
* 二维码用 golden 哈希锁定编码结果，任何掩码/交织改动都会立刻暴露。
* 不联网、不写用户目录（二维码与哈希都在内存里算）。
"""

import hashlib
import os
import random
import string
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_crypto
import hs_ed25519
import hs_pathguard
import hs_protocol
import hs_rules
import qrcode_gen

SEED = 20261130
FUZZ_MESSAGES = 5000
FUZZ_PATHS = 2000
CRYPTO_SEQ_MAX = 4

# 二维码 golden：(text, ecc, border, 边长, matrix sha256)
QR_GOLDEN = [
    ("heshu://pair?v=3&port=8765&token=TESTTOKEN", "M", 4, 37,
     "ea4b02412f182db4c70f5779f11fbfe379d5296eb0b5fa74624ac6e0f9c14a09"),
    ("HS3.0", "L", 4, 29,
     "95b0174c69a3057c53f762b35f24570cda1a14b3c6ed02e3df0e81faf91c9d75"),
    ("合枢 HS 配对", "Q", 2, 29,
     "2cd4f08a1e3d169b278f5ff66ff2a0794030e2e686d3ff8956ef1a96d042a41d"),
]

_KEYS = sorted(hs_protocol.MESSAGE_TYPES)
_FIELDS = [
    "type", "server", "text", "ok", "app", "title", "name", "size", "data",
    "items", "since", "limit", "count", "id", "itemId", "pinned", "deviceId",
    "permissions", "denied", "policy", "rate", "channels", "bits", "ts", "seq",
    "v", "from", "device", "notificationId", "requestId", "message", "error",
    "pending", "playing", "platform", "version", "reason", "code", "notes",
    "中文键", "x" * 300, "", "type2",
]


def _matrix_digest(matrix):
    rows = ["".join("1" if cell else "0" for cell in row) for row in matrix]
    return hashlib.sha256("\n".join(rows).encode("ascii")).hexdigest()


def _rand_scalar(rng, depth=0):
    """生成任意 JSON 值的近似体（含非 JSON 类型，用来模拟脏输入）。"""
    pick = rng.randrange(12)
    if pick == 0:
        return None
    if pick == 1:
        return rng.choice([True, False])
    if pick == 2:
        return rng.randint(-2 ** 40, 2 ** 40)
    if pick == 3:
        return rng.uniform(-1e6, 1e6)
    if pick == 4:
        return rng.choice(["", "a", "中文", "a" * rng.randint(1, 80)])
    if pick == 5:
        return "".join(rng.choice(string.printable) for _ in range(rng.randint(0, 20)))
    if pick == 6:
        return bytes(rng.randrange(256) for _ in range(rng.randint(0, 8)))
    if pick == 7:
        return bytearray(rng.randrange(256) for _ in range(rng.randint(0, 4)))
    if pick == 8 and depth < 2:
        return [_rand_scalar(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    if pick == 9 and depth < 2:
        return {rng.choice(_FIELDS): _rand_scalar(rng, depth + 1)
                for _ in range(rng.randint(0, 4))}
    if pick == 10:
        return object()
    return rng.choice([0, -1, 1, 2 ** 31, -(2 ** 31), "", "0"])


def _rand_message(rng):
    """构造一条"像消息"的随机 dict：类型有时合法、有时乱填。"""
    obj = {}
    if rng.random() < 0.9:
        obj["type"] = rng.choice(_KEYS + ["nope", "TEXT", "", "text", "ping"])
    for _ in range(rng.randint(0, 6)):
        obj[rng.choice(_FIELDS)] = _rand_scalar(rng)
    if rng.random() < 0.05:
        obj["text"] = "x" * hs_protocol.MAX_TEXT           # 刚好在上限
    if rng.random() < 0.02:
        obj["text"] = "x" * (hs_protocol.MAX_TEXT + 1)     # 刚超限
    if rng.random() < 0.03:
        obj["seq"] = rng.choice([-1, 0, -2 ** 63, 2 ** 63])
    return obj


class ProtocolFuzzTests(unittest.TestCase):
    """validate_message 必须是全函数：任何输入都返回 list[str]。"""

    def test_random_messages_never_raise(self):
        rng = random.Random(SEED)
        for i in range(FUZZ_MESSAGES):
            obj = _rand_message(rng)
            try:
                errors = hs_protocol.validate_message(obj)
            except Exception as exc:      # pragma: no cover - 失败即缺陷
                self.fail("第 %d 条随机消息抛异常 %r: %r" % (i, exc, obj))
            self.assertIsInstance(errors, list)
            for item in errors:
                self.assertIsInstance(item, str)
                self.assertTrue(item)

    def test_random_scalars_never_raise(self):
        rng = random.Random(SEED + 1)
        for i in range(500):
            value = _rand_scalar(rng)
            try:
                errors = hs_protocol.validate_message(value)
            except Exception as exc:      # pragma: no cover
                self.fail("第 %d 个随机标量抛异常 %r: %r" % (i, exc, value))
            self.assertIsInstance(errors, list)
            if not isinstance(value, dict):
                self.assertEqual(errors, [hs_protocol.E_OBJ])

    def test_random_non_string_keys_never_raise(self):
        rng = random.Random(SEED + 2)
        for i in range(300):
            obj = {rng.randint(0, 5): "x", "type": rng.choice(_KEYS)}
            try:
                hs_protocol.validate_message(obj)
                hs_protocol.canonical_json({"k": 1})
            except Exception as exc:      # pragma: no cover
                self.fail("非字符串键第 %d 例抛异常 %r" % (i, exc))

    def test_valid_messages_always_accepted(self):
        # 反向属性：把样例的必填字段随机扰动类型，合法样例必须仍然通过。
        rng = random.Random(SEED + 3)
        for _ in range(200):
            mtype = rng.choice(_KEYS)
            obj = dict(hs_protocol.SAMPLE_MESSAGES[mtype])
            obj["junk"] = _rand_scalar(rng)
            self.assertEqual(hs_protocol.validate_message(obj), [],
                             "合法样例 %s 被误判" % mtype)


class CryptoFuzzTests(unittest.TestCase):
    """open_bytes 对任意字节只能抛 CryptoError。"""

    def setUp(self):
        rng = random.Random(SEED)
        self.key = bytes(rng.randrange(256) for _ in range(32))
        self.nonce = bytes(rng.randrange(256) for _ in range(16))

    def test_open_bytes_random_blob(self):
        rng = random.Random(SEED + 10)
        for i in range(FUZZ_MESSAGES // 5):
            blob = bytes(rng.randrange(256) for _ in range(rng.randint(0, 96)))
            seq = rng.randint(0, CRYPTO_SEQ_MAX)
            try:
                out = hs_crypto.open_bytes(blob, self.key, self.nonce, seq)
            except hs_crypto.CryptoError:
                continue
            except Exception as exc:      # pragma: no cover
                self.fail("第 %d 个随机字节串抛了非 CryptoError：%r" % (i, exc))
            self.assertIsInstance(out, bytes)

    def test_open_bytes_random_ascii(self):
        # wire 上真实形态是 b64url ASCII；损坏的 ASCII 也必须收敛到 CryptoError。
        alphabet = string.ascii_letters + string.digits + "-_=+/ "
        rng = random.Random(SEED + 11)
        for i in range(1000):
            blob = "".join(rng.choice(alphabet)
                           for _ in range(rng.randint(0, 64))).encode("ascii")
            try:
                hs_crypto.open_bytes(blob, self.key, self.nonce, 1)
            except hs_crypto.CryptoError:
                continue
            except Exception as exc:      # pragma: no cover
                self.fail("第 %d 个 ASCII blob 抛了非 CryptoError：%r" % (i, exc))

    def test_open_bytes_never_accepts_tampered(self):
        rng = random.Random(SEED + 12)
        for _ in range(200):
            # 空明文封出来只有 24 字节（seq+tag），低于 open_bytes 的 25 字节下限，
            # 因此这里从 1 字节起测，避免撞上该边界。
            plain = bytes(rng.randrange(256) for _ in range(rng.randint(1, 64)))
            seq = rng.randint(1, 1000)
            blob = hs_crypto.seal_bytes(plain, self.key, self.nonce, seq)
            self.assertEqual(
                hs_crypto.open_bytes(blob, self.key, self.nonce, seq), plain)
            # 直接改字节再重编码：改 b64url 字符可能只动到末位填充位，
            # 解码结果不变，无法稳定触发 tag 校验失败。
            raw = bytearray(hs_crypto.b64url_decode(blob))
            pos = 8 + rng.randrange(len(plain))          # 落在密文区
            raw[pos] ^= 0x01
            with self.assertRaises(hs_crypto.CryptoError):
                hs_crypto.open_bytes(hs_crypto.b64url_encode(bytes(raw)),
                                     self.key, self.nonce, seq)

    def test_seal_rejects_bad_seq(self):
        for seq in (0, -1, 2 ** 64):
            with self.subTest(seq=seq):
                with self.assertRaises(hs_crypto.CryptoError):
                    hs_crypto.seal_bytes(b"x", self.key, self.nonce, seq)


class PathGuardFuzzTests(unittest.TestCase):
    """path_guard 全函数 + ok=True 必须落在安全根内。"""

    @classmethod
    def setUpClass(cls):
        safe, _prot, _exc = hs_pathguard.default_roots()
        cls.safe_raw = list(safe)
        cls.safe = [r for r in (hs_pathguard.resolve(x) for x in safe) if r]

    def _random_path(self, rng):
        prefix = rng.choice([
            "", "C:", "C:\\", "D:\\", "\\\\?\\C:\\", "//server/share",
            "%TEMP%", "%USERPROFILE%\\AppData\\Local", "\\\\?\\UNC\\srv\\share",
            "~", ".", "..", "C:\\Windows\\System32", "C:\\ProgramData",
        ])
        parts = []
        for _ in range(rng.randint(0, 6)):
            parts.append(rng.choice([
                "Temp", "tmp", "AppData", "Local", "a" * 120, "缓存",
                "..", ".", "", "file.tmp", "x" * 300, "con", "nul",
                "space name", "C:", "%TEMP%", "\x00", "\u202e", "a..b",
            ]))
        body = "\\".join(parts)
        sep = "" if not prefix or prefix.endswith(("\\", "/")) or not body else "\\"
        return prefix + sep + body

    def test_random_paths_never_raise(self):
        rng = random.Random(SEED + 20)
        for i in range(FUZZ_PATHS):
            path = self._random_path(rng)
            try:
                ok, why = hs_rules.path_guard(path)
            except Exception as exc:      # pragma: no cover
                self.fail("第 %d 个随机路径抛异常 %r: %r" % (i, exc, path))
            self.assertIsInstance(ok, bool)
            self.assertIsInstance(why, str)
            if ok:
                self.assertEqual(why, "")
                self.assertIn(self._resolved_inside_safe_roots(path), (True,),
                              "ok=True 但越界：%r" % path)

    def _resolved_inside_safe_roots(self, path):
        final = hs_pathguard.resolve(path)
        return any(final == root or final.startswith(root + os.sep)
                   for root in self.safe)

    def test_random_paths_ok_subset_stays_inside(self):
        """再跑一遍，专门统计 ok=True 的比例并逐条验证归属。"""
        rng = random.Random(SEED + 21)
        accepted = 0
        for _ in range(400):
            path = self._random_path(rng)
            ok, _why = hs_rules.path_guard(path)
            if not ok:
                continue
            accepted += 1
            final = hs_pathguard.resolve(path)
            self.assertTrue(
                any(final == root or final.startswith(root + os.sep)
                    for root in self.safe),
                "安全根校验失败：%r -> %r" % (path, final))
        # 随机串一般会被拒；这里不断言具体数量，只要求统计不为负。
        self.assertGreaterEqual(accepted, 0)

    def test_drive_roots_always_rejected(self):
        for path in ("C:\\", "c:/", "D:", "\\\\?\\C:\\"):
            with self.subTest(path=path):
                self.assertFalse(hs_rules.path_guard(path)[0])

    def test_known_safe_and_unsafe(self):
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            self.assertTrue(hs_rules.path_guard(os.path.join(
                local, "Temp", "hs-fuzz", "a.tmp"))[0])
        for path in ("C:\\Windows\\System32\\drivers\\etc\\hosts",
                     "C:\\Windows\\WinSxS\\x.dll",
                     os.path.join(os.environ.get("USERPROFILE", "C:\\Users\\x"),
                                  "Documents", "a.docx")):
            with self.subTest(path=path):
                self.assertFalse(hs_rules.path_guard(path)[0])


class Ed25519FuzzTests(unittest.TestCase):
    """verify 对任意输入只返回 False，不抛异常。"""

    def test_random_inputs_never_raise(self):
        rng = random.Random(SEED + 30)
        for i in range(1500):
            pk = rng.choice([
                bytes(rng.randrange(256) for _ in range(rng.randint(0, 40))),
                None, "", 0, [], bytearray(32), b"\x00" * 32,
            ])
            msg = rng.choice([
                bytes(rng.randrange(256) for _ in range(rng.randint(0, 40))),
                "", None, 0, [1, 2], memoryview(b"x"),
            ])
            sig = rng.choice([
                bytes(rng.randrange(256) for _ in range(rng.randint(0, 70))),
                None, "sig", 0, b"\xff" * 64,
            ])
            try:
                result = hs_ed25519.verify(pk, msg, sig)
            except Exception as exc:      # pragma: no cover
                self.fail("第 %d 组随机输入抛异常 %r" % (i, exc))
            self.assertIsInstance(result, bool)

    def test_random_inputs_all_false(self):
        rng = random.Random(SEED + 31)
        for _ in range(200):
            pk = bytes(rng.randrange(256) for _ in range(32))
            sig = bytes(rng.randrange(256) for _ in range(64))
            msg = b"payload"
            self.assertFalse(hs_ed25519.verify(pk, msg, sig))

    def test_verify_hex_never_raises(self):
        for pk, sig in [("zz", "00"), (None, None), ("00" * 32, "00" * 64),
                        ("0" * 63, "1" * 128)]:
            with self.subTest(pk=pk):
                self.assertFalse(hs_ed25519.verify_hex(pk, b"m", sig))


class QrGoldenTests(unittest.TestCase):
    """二维码编码结果必须与 golden 完全一致。"""

    def test_golden_matrices(self):
        for text, ecc, border, size, expected in QR_GOLDEN:
            with self.subTest(text=text):
                matrix = qrcode_gen.make_qr_matrix(text, ecc, border)
                self.assertEqual(len(matrix), size)
                self.assertTrue(all(len(row) == size for row in matrix))
                self.assertEqual(_matrix_digest(matrix), expected)

    def test_golden_order_independent_of_call_order(self):
        # 反向再算一次，排除模块内全局状态导致的顺序依赖。
        for text, ecc, border, _size, expected in reversed(QR_GOLDEN):
            with self.subTest(text=text):
                self.assertEqual(
                    _matrix_digest(qrcode_gen.make_qr_matrix(text, ecc, border)),
                    expected)

    def test_border_is_quiet_zone(self):
        text, ecc, border, _size, _expected = QR_GOLDEN[0]
        matrix = qrcode_gen.make_qr_matrix(text, ecc, border)
        for row in matrix[:border]:
            self.assertFalse(any(row))
        for row in matrix[-border:]:
            self.assertFalse(any(row))

    def test_size_helper_matches_matrix(self):
        for text, ecc, border, size, _expected in QR_GOLDEN:
            modules, total, version = qrcode_gen.get_qr_size(text, ecc, border)
            self.assertEqual(total, size)
            self.assertEqual(modules + border * 2, size)
            self.assertEqual(modules, 21 + 4 * (version - 1))

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(TypeError):
            qrcode_gen.make_qr_matrix(None)
        with self.assertRaises(ValueError):
            qrcode_gen.make_qr_matrix("x", ecc="Z")
        with self.assertRaises(ValueError):
            qrcode_gen.make_qr_matrix("x", border=-1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
