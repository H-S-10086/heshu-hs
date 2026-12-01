# -*- coding: utf-8 -*-
"""安全加固回归测试（网络护栏 / WS 帧 / 扫描范围 / 配对码）"""

import io
import os
import struct
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_netguard as ng
import ws_server as ws


class NetguardTest(unittest.TestCase):
    def test_filename_traversal(self):
        self.assertEqual(ng.safe_filename_v2("..\\..\\windows\\x.dll"), "x.dll")
        self.assertEqual(ng.safe_filename_v2("C:\\evil\\ok.bin"), "ok.bin")

    def test_filename_reserved(self):
        for n in ("CON", "NUL.txt", "COM1.log", "aux", "LPT9"):
            self.assertTrue(ng.safe_filename_v2(n).startswith("_"), n)

    def test_filename_rlo(self):
        self.assertEqual(ng.safe_filename_v2("photo\u202egpj.exe"),
                         "photogpj.exe")

    def test_lan_ip(self):
        for ip in ("192.168.1.5", "10.0.0.1", "172.16.0.1", "127.0.0.1",
                   "100.101.102.103", "fd00::1", "fe80::1",
                   "::ffff:192.168.1.5", "169.254.9.9"):
            self.assertTrue(ng.is_lan_ip(ip), ip)
        for ip in ("8.8.8.8", "172.32.0.1", "1.1.1.1", "2001:4860::1"):
            self.assertFalse(ng.is_lan_ip(ip), ip)

    def test_host_ok(self):
        self.assertTrue(ng.host_ok("127.0.0.1:8080"))
        self.assertTrue(ng.host_ok("localhost"))
        self.assertTrue(ng.host_ok("[::1]:8080"))
        self.assertFalse(ng.host_ok("evil.rebind.com"))
        self.assertFalse(ng.host_ok(""))

    def test_origin_ok(self):
        self.assertTrue(ng.origin_ok({}))
        self.assertTrue(ng.origin_ok({"Origin": "http://127.0.0.1:8080"}))
        self.assertFalse(ng.origin_ok({"Origin": "http://evil.com"}))
        self.assertFalse(ng.origin_ok({"Referer": "http://evil.com/x"}))
        self.assertFalse(ng.origin_ok({"Origin": "null"}))

    def test_rate_limiter(self):
        rl = ng.RateLimiter(max_fails=3, window=60)
        self.assertTrue(rl.allow("k"))
        for _ in range(3):
            rl.note_failure("k")
        self.assertFalse(rl.allow("k"))
        rl.note_success("k")
        self.assertTrue(rl.allow("k"))

    def test_unique_target(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "a.txt"), "w").close()
            t1 = ng.unique_target(d, "a.txt")
            self.assertTrue(t1.endswith("a (1).txt"))
            open(t1, "w").close()
            self.assertTrue(ng.unique_target(d, "a.txt").endswith("a (2).txt"))


def _frame(op, payload, fin=True, mask=True, mkey=b"\x01\x02\x03\x04"):
    b0 = (0x80 if fin else 0) | op
    n = len(payload)
    flag = 0x80 if mask else 0
    if n <= 125:
        hdr = bytes([b0, flag | n])
    elif n <= 0xFFFF:
        hdr = bytes([b0, flag | 126]) + struct.pack(">H", n)
    else:
        hdr = bytes([b0, flag | 127]) + struct.pack(">Q", n)
    if mask:
        return hdr + mkey + bytes(b ^ mkey[i % 4] for i, b in enumerate(payload))
    return hdr + payload


class _FakeSock:
    def __init__(self):
        self.sent = bytearray()

    def sendall(self, b):
        self.sent += b

    def shutdown(self, *a):
        pass

    def close(self):
        pass


def _session(data):
    return ws.WebSocketSession(_FakeSock(), io.BytesIO(data))


class WsHardeningTest(unittest.TestCase):
    def test_text_roundtrip(self):
        s = _session(_frame(ws.OP_TEXT, "你好".encode("utf-8")))
        op, data = s.recv()
        self.assertEqual(op, ws.OP_TEXT)
        self.assertEqual(data.decode("utf-8"), "你好")

    def test_unmasked_rejected(self):
        s = _session(_frame(ws.OP_TEXT, b"x", mask=False))
        op, _ = s.recv()
        self.assertIsNone(op)
        self.assertTrue(s.closed)

    def test_fragment_ok(self):
        data = _frame(ws.OP_TEXT, b"hel", fin=False) + _frame(ws.OP_CONT, b"lo")
        op, payload = _session(data).recv()
        self.assertEqual(payload, b"hello")

    def test_fragment_total_cap(self):
        big = b"x" * (5 * 1024 * 1024)
        s = _session(_frame(ws.OP_TEXT, big, fin=False) + _frame(ws.OP_CONT, big))
        op, _ = s.recv()
        self.assertIsNone(op)
        self.assertTrue(s.closed)

    def test_single_frame_cap(self):
        s = _session(_frame(ws.OP_TEXT, b"x" * (9 * 1024 * 1024)))
        op, _ = s.recv()
        self.assertIsNone(op)

    def test_ping_flood_guard(self):
        s = _session(_frame(ws.OP_PING, b"") * 40 + _frame(ws.OP_TEXT, b"hi"))
        op, _ = s.recv()
        self.assertIsNone(op)
        self.assertTrue(s.closed)

    def test_few_pings_ok(self):
        s = _session(_frame(ws.OP_PING, b"") * 3 + _frame(ws.OP_TEXT, b"hi"))
        op, data = s.recv()
        self.assertEqual(data, b"hi")

    def test_continuation_violation(self):
        s = _session(_frame(ws.OP_TEXT, b"a", fin=False) + _frame(ws.OP_TEXT, b"b"))
        op, _ = s.recv()
        self.assertIsNone(op)

    def test_unmask_equivalence(self):
        import random
        rnd = random.Random(42)
        for n in (0, 1, 7, 8, 1023, 65536):
            data = bytes(rnd.randrange(256) for _ in range(n))
            mask = bytes(rnd.randrange(256) for _ in range(4))
            ref = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            self.assertEqual(ws._unmask(data, mask), ref)


class _FakeHeaders(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default


class _FakeWFile:
    def __init__(self):
        self.data = b""

    def write(self, b):
        self.data += b

    def flush(self):
        pass


class _FakeHandler:
    """只实现握手所需的 BaseHTTPRequestHandler 接口"""

    def __init__(self, headers):
        self.headers = _FakeHeaders(headers)
        self.wfile = _FakeWFile()
        self.sent = []
        self.connection = object()
        self.rfile = io.BytesIO(b"")
        self.client_address = ("127.0.0.1", 12345)

    def send_response(self, code, message=None):
        self.sent.append(("status", code))

    def send_header(self, key, value):
        self.sent.append((key, value))

    def end_headers(self):
        pass

    def send_error(self, code, message=None):
        self.sent.append(("error", code))


class WsHandshakeTest(unittest.TestCase):
    def test_subprotocol_echo(self):
        h = _FakeHandler({
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Protocol": "cmlink, tok123",
        })
        self.assertIsNotNone(ws.perform_handshake(h))
        self.assertIn(("status", 101), h.sent)
        self.assertIn(("Sec-WebSocket-Protocol", "cmlink"), h.sent)

    def test_without_subprotocol(self):
        h = _FakeHandler({
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Sec-WebSocket-Version": "13",
        })
        self.assertIsNotNone(ws.perform_handshake(h))
        keys = [k for k, _ in h.sent]
        self.assertNotIn("Sec-WebSocket-Protocol", keys)

    def test_bad_version(self):
        h = _FakeHandler({
            "Sec-WebSocket-Key": "x",
            "Sec-WebSocket-Version": "8",
        })
        self.assertIsNone(ws.perform_handshake(h))
        self.assertIn(("status", 400), h.sent)


class ScannerScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {k: os.environ.get(k) for k in ("LOCALAPPDATA", "APPDATA")}
        os.environ["LOCALAPPDATA"] = self.tmp.name
        os.environ["APPDATA"] = self.tmp.name
        self.exp = os.path.join(self.tmp.name, "Microsoft", "Windows", "Explorer")
        os.makedirs(self.exp)
        for name, size in (("thumbcache_1.db", 100),
                           ("iconcache_1.db", 50), ("important.dat", 999)):
            with open(os.path.join(self.exp, name), "wb") as f:
                f.write(b"x" * size)
        for prof in ("Default", "Profile 1"):
            for browser in (("Google", "Chrome"), ("Microsoft", "Edge")):
                p = os.path.join(self.tmp.name, *browser, "User Data", prof, "Cache")
                os.makedirs(p)
                with open(os.path.join(p, "c1"), "wb") as f:
                    f.write(b"x" * 10)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_thumbnail_exact_files(self):
        import scanner
        e = scanner.ScanEngine()
        e.scan_thumbnail_cache()
        r = [x for x in e.results if x.source == "资源管理器缩略图缓存"][0]
        self.assertEqual(r.paths, [os.path.join(self.exp, "thumbcache_1.db")])
        self.assertNotIn(self.exp, r.paths)

    def test_privacy_iconcache_exact(self):
        import scanner
        e = scanner.ScanEngine()
        e.scan_privacy_traces()
        r = [x for x in e.results if x.category == "隐私清理"][0]
        self.assertIn(os.path.join(self.exp, "iconcache_1.db"), r.paths)
        self.assertNotIn(self.exp, r.paths)

    def test_browser_multi_profile(self):
        import scanner
        e = scanner.ScanEngine()
        e.scan_browser_cache()
        r = [x for x in e.results if x.source == "浏览器缓存文件"][0]
        self.assertEqual(len(r.paths), 4)
        self.assertTrue(any("Profile 1" in p for p in r.paths))


class PairingHardeningTest(unittest.TestCase):
    def setUp(self):
        try:
            import link_service
            self.link_service = link_service
        except Exception:
            self.skipTest("link_service 需要 Windows 环境")

    def _pm(self):
        return self.link_service.PairingManager(
            state_file=os.path.join(tempfile.mkdtemp(), "p.json"))

    def test_fail_does_not_rotate(self):
        pm = self._pm()
        old = pm.code
        wrong = "000000" if old != "000000" else "111111"
        for _ in range(5):
            self.assertIsNone(pm.verify_code(wrong))
        self.assertEqual(pm.code, old)

    def test_code_is_stable_across_time_and_restart(self):
        pm = self._pm()
        old = pm.code
        pm._code_born = time.time() - 301
        self.assertTrue(pm.verify_code(old))
        again = self.link_service.PairingManager(state_file=pm.state_file)
        self.assertEqual(again.code, old)

    def test_success(self):
        pm = self._pm()
        tok = pm.verify_code(pm.current_code())
        self.assertTrue(tok)
        self.assertTrue(pm.check_token(tok))

    def test_state_file_encrypted_and_reloadable(self):
        """配对 token / 会话密钥不得以明文落盘（Windows 使用 DPAPI）"""
        pm = self._pm()
        rec = pm.issue_pairing_v2("手机", "192.168.1.5")
        with open(pm.state_file, "rb") as f:
            raw = f.read()
        self.assertNotIn(rec["token"].encode("utf-8"), raw)
        self.assertNotIn(rec["key"].encode("utf-8"), raw)
        again = self.link_service.PairingManager(state_file=pm.state_file)
        self.assertTrue(again.check_token(rec["token"]))
        self.assertIn(rec["token"], again.v2)


if __name__ == "__main__":
    unittest.main()
