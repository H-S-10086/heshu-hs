# -*- coding: utf-8 -*-
"""协议 v2 加密原语回归测试（hs_crypto / WS 帧）"""

import os
import io
import sys
import struct
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_crypto as hc
import ws_server as ws


class _FakeSock:
    def __init__(self):
        self.sent = bytearray()

    def sendall(self, data):
        self.sent.extend(data)

    def shutdown(self, *a):
        pass

    def close(self):
        pass


def _payload_from_frame(raw):
    """解析服务端发出的未掩码文本帧"""
    assert raw[0] == 0x81
    n = raw[1]
    off = 2
    if n == 126:
        n = struct.unpack(">H", raw[2:4])[0]
        off = 4
    elif n == 127:
        n = struct.unpack(">Q", raw[2:10])[0]
        off = 10
    return bytes(raw[off:off + n])


class CryptoPrimitiveTest(unittest.TestCase):
    def setUp(self):
        self.key = hc.hkdf_like(b"session-key", b"test")
        self.nonce = hc.hkdf_like(b"session-nonce", b"test", length=16)

    def test_b64url_roundtrip(self):
        for raw in (b"", b"a", b"\x00\xff\xab", bytes(range(32))):
            self.assertEqual(hc.b64url_decode(hc.b64url_encode(raw)), raw)
        self.assertEqual(hc.b64url_encode(b"f\xff"), "Zv8")
        with self.assertRaises(hc.CryptoError):
            hc.b64url_decode("not@base64")

    def test_conn_material_fixed_vector(self):
        """跨端契约：Java HsCrypto.deriveConnection 必须得到相同结果"""
        key = bytes(range(32))
        nonce = bytes(range(16))
        conn = bytes(range(16, 32))
        ck, cn = hc.derive_conn_material(key, nonce, conn)
        self.assertEqual(
            ck.hex(),
            "a29534f7269f489b6d2ab427b026d2f47c35a106c66e4641c7fcce167f4fa88c")
        self.assertEqual(cn.hex(), "d49a15f70636542fd9ba0a0913931171")
        self.assertEqual(
            hc.seal_bytes(b"hello", ck, cn, 1).decode(),
            "AAAAAAAAAAFCYxJsG9Sy1AAZk9WHD7NGGb_cL24")

    def test_conn_material_isolates_reconnects(self):
        """同一二维码重连时，不同 conn_nonce 不得复用同一把钥匙流"""
        key = bytes(range(32))
        nonce = bytes(range(16))
        a = hc.derive_conn_material(key, nonce, bytes(16))
        b = hc.derive_conn_material(key, nonce, bytes([1] * 16))
        self.assertNotEqual(a[0], b[0])
        self.assertNotEqual(a[1], b[1])
        box_a = hc.HsCrypto(*a)
        box_b = hc.HsCrypto(*b)
        wire = box_a.seal("同一段明文")
        self.assertNotEqual(wire, box_b.seal("同一段明文"))
        with self.assertRaises(hc.CryptoError):
            box_b.open(wire)      # 派生材料不同：tag 必须失败

    def test_conn_material_requires_16_byte_nonce(self):
        key = bytes(range(32))
        nonce = bytes(range(16))
        for bad in (b"", b"123456789012345", bytes(17)):
            with self.assertRaises(hc.CryptoError):
                hc.derive_conn_material(key, nonce, bad)

    def test_seal_open_roundtrip(self):
        box = hc.HsCrypto(self.key, self.nonce)
        for obj in ({"type": "ping"}, {"type": "text", "text": "中文和 emoji"},
                    {"n": 1}):
            wire = box.seal(json_obj=obj)
            self.assertIsInstance(wire, bytes)
            self.assertEqual(box.open_json(wire), obj)
        self.assertEqual(box.tx_seq, 4)
        self.assertEqual(box.rx_seq, 4)

    def test_replay_and_out_of_order(self):
        a = hc.HsCrypto(self.key, self.nonce)
        b = hc.HsCrypto(self.key, self.nonce)
        first = a.seal({"type": "one"})
        second = a.seal({"type": "two"})
        self.assertEqual(b.open_json(first)["type"], "one")
        with self.assertRaises(hc.CryptoError):          # 重放第一帧
            b.open(first)
        with self.assertRaises(hc.CryptoError):          # seq=1 却收到 2 之后
            b.open(second, expected_seq=1)
        self.assertEqual(b.open_json(second)["type"], "two")

    def test_tag_tamper(self):
        a = hc.HsCrypto(self.key, self.nonce)
        b = hc.HsCrypto(self.key, self.nonce)
        wire = bytearray(a.seal({"type": "secret"}))
        wire[-2] = wire[-2] ^ 0x01                       # 最后一个 tag 字符
        with self.assertRaises(hc.CryptoError):
            b.open(bytes(wire))
        self.assertEqual(b.rx_seq, 1)

    def test_short_blob_rejected(self):
        with self.assertRaises(hc.CryptoError):
            hc.open_bytes(hc.b64url_encode(b"short"), self.key, self.nonce, 1)

    def test_stream_is_deterministic(self):
        a = hc.stream(self.key, self.nonce, 7, 100)
        b = hc.stream(self.key, self.nonce, 7, 100)
        self.assertEqual(a, b)
        self.assertNotEqual(a, hc.stream(self.key, self.nonce, 8, 100))

    def test_hkdf_like_isolation(self):
        a = hc.hkdf_like(b"master", b"frame")
        b = hc.hkdf_like(b"master", b"http")
        self.assertEqual(len(a), 32)
        self.assertNotEqual(a, b)
        self.assertEqual(a, hc.hkdf_like(b"master", b"frame"))


class HttpSignatureTest(unittest.TestCase):
    def setUp(self):
        self.key = hc.hkdf_like(b"qr-key", b"hs-http-key")
        self.ts = 1700000000
        self.nonce = "a" * 32

    def _header(self, seq=1, ts=None, nonce=None, body=b""):
        return hc.http_sign_header(self.key, "GET", "/api/files", body,
                                   seq=seq, ts=self.ts if ts is None else ts,
                                   nonce=nonce or self.nonce)[0]

    def test_valid_signature(self):
        header = self._header()
        ok, seq, reason = hc.verify_http_sig(
            header, self.key, "GET", "/api/files", b"", now=self.ts)
        self.assertTrue(ok, reason)
        self.assertEqual(seq, 1)

    def test_tampered_body_fails(self):
        header = self._header()
        ok, _seq, reason = hc.verify_http_sig(
            header, self.key, "GET", "/api/files", b"other", now=self.ts)
        self.assertFalse(ok)
        self.assertIn("signature", reason)

    def test_timestamp_window(self):
        header = self._header(ts=self.ts - 301)
        ok, _seq, _reason = hc.verify_http_sig(
            header, self.key, "GET", "/api/files", b"", now=self.ts)
        self.assertFalse(ok)

    def test_verifier_replay_and_seq(self):
        v = hc.HttpSignatureVerifier()
        header = self._header(seq=1)
        ok, _seq, reason = v.verify("tok", header, self.key, "GET",
                                    "/api/files", b"", now=self.ts)
        self.assertTrue(ok, reason)
        ok, _seq, _reason = v.verify("tok", header, self.key, "GET",
                                     "/api/files", b"", now=self.ts)
        self.assertFalse(ok)                             # replay 被拒
        ok, _seq, _reason = v.verify("tok", self._header(seq=1, nonce="b" * 32),
                                     self.key, "GET", "/api/files", b"",
                                     now=self.ts)
        self.assertFalse(ok)                             # seq 不递增被拒
        ok, _seq, reason = v.verify("tok", self._header(seq=2, nonce="c" * 32),
                                    self.key, "GET", "/api/files", b"",
                                    now=self.ts)
        self.assertTrue(ok, reason)

    def test_post_body_digest(self):
        body = b'{"text":"hello"}'
        header = hc.http_sign_header(self.key, "POST", "/api/text", body,
                                     seq=1, ts=self.ts, nonce=self.nonce)[0]
        import hashlib
        ok, _seq, reason = hc.verify_http_sig(
            header, self.key, "POST", "/api/text", b"", now=self.ts,
            body_sha256=hashlib.sha256(body).hexdigest())
        self.assertTrue(ok, reason)


class UdpMacTest(unittest.TestCase):
    def test_canonical_and_mac(self):
        a = {"b": 2, "a": 1, "magic": "CMLINK_ANNOUNCE"}
        b = {"a": 1, "b": 2, "magic": "CMLINK_ANNOUNCE"}
        self.assertEqual(hc.canonical_json(a), hc.canonical_json(b))
        signed = hc.udp_sign(a, b"udp-key")
        self.assertEqual(signed["v"], 2)
        self.assertEqual(len(signed["mac"]), 32)
        self.assertTrue(hc.udp_verify(signed, b"udp-key"))
        self.assertFalse(hc.udp_verify(signed, b"wrong-key"))

    def test_tamper_and_missing_mac(self):
        signed = hc.udp_sign({"magic": "X", "reqId": "abc"}, b"udp-key")
        self.assertFalse(hc.udp_verify({"magic": "X", "v": 2}, b"udp-key"))
        tampered = dict(signed, reqId="def")
        self.assertFalse(hc.udp_verify(tampered, b"udp-key"))
        self.assertFalse(hc.udp_verify({"magic": "X", "mac": signed["mac"]},
                                       b"udp-key"))   # 版本不对也丢弃


class WsFrameCryptoTest(unittest.TestCase):
    def test_encrypted_json_frame(self):
        key = hc.hkdf_like(b"ws-key", b"frame")
        nonce = hc.hkdf_like(b"ws-nonce", b"nonce", length=16)
        tx = ws.WebSocketSession(_FakeSock(), io.BytesIO(b""))
        rx = ws.WebSocketSession(_FakeSock(), io.BytesIO(b""))
        rx.crypto = hc.HsCrypto(key, nonce)
        tx.crypto = hc.HsCrypto(key, nonce)
        self.assertTrue(tx.send_json({"type": "welcome", "server": "PC"}))
        raw = bytes(tx.sock.sent)
        self.assertNotIn(b"welcome", raw)               # 明文不出现在帧里
        payload = _payload_from_frame(raw)
        self.assertEqual(rx.decode_json(payload),
                         {"type": "welcome", "server": "PC"})
        bad = bytearray(payload)
        bad[-1] = bad[-1] ^ 0x01
        with self.assertRaises(hc.CryptoError):
            rx.decode_json(bytes(bad))

    def test_send_queue_isolates_slow_client(self):
        tx = ws.WebSocketSession(_FakeSock(), io.BytesIO(b""))
        tx.enable_send_queue()
        for _ in range(300):
            if tx.closed:
                break
            tx.send_json({"type": "ping"})
        self.assertTrue(tx.closed or tx.queue_pending <= ws.SEND_QUEUE_MAX)


if __name__ == "__main__":
    unittest.main()
