# -*- coding: utf-8 -*-
"""协议 v2 网络链路回归测试（PIN / token / UDP / HTTP / 配额 / 路径）"""

import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_crypto as hc
import hs_netguard as ng
import qrcode_gen
import upnp_nat


class _EnvGuard:
    def __init__(self, **kv):
        self.old = {k: os.environ.get(k) for k in kv}
        self.kv = kv

    def __enter__(self):
        for k, v in self.kv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class DefaultPinTest(unittest.TestCase):
    def test_generate_persist_and_bind(self):
        with tempfile.TemporaryDirectory(prefix="hs_pin_") as d, \
                _EnvGuard(LOCALAPPDATA=d):
            pin1 = ng.ensure_default_pin()
            self.assertEqual(len(pin1), 16)
            self.assertTrue(pin1.isalnum())
            path = ng.config_path()
            self.assertTrue(os.path.isfile(path))
            with open(path, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f)["pin"], pin1)
            self.assertEqual(ng.get_pin(), pin1)
            self.assertEqual(ng.bind_address(pin1), "0.0.0.0")
            self.assertTrue(ng.udp_discovery_allowed(pin1))

            ok, _msg = ng.set_pin("")
            self.assertTrue(ok)
            self.assertEqual(ng.get_pin(), "")
            # 局域网始终绑定所有网卡并允许发现；公网访问仍由 allow_wan + PIN 把关
            self.assertEqual(ng.bind_address(""), "0.0.0.0")
            self.assertTrue(ng.udp_discovery_allowed(""))

    def test_legacy_default_false_and_warning(self):
        with tempfile.TemporaryDirectory(prefix="hs_legacy_") as d, \
                _EnvGuard(LOCALAPPDATA=d):
            self.assertFalse(ng.allow_legacy())
            self.assertIn("明文风险", ng.legacy_warning())
            ng.set_allow_legacy(True)
            self.assertTrue(ng.allow_legacy())

    def test_same_subnet(self):
        self.assertTrue(ng.same_subnet("192.168.1.2", "192.168.1.99"))
        self.assertFalse(ng.same_subnet("192.168.1.2", "192.168.2.2"))
        self.assertFalse(ng.same_subnet("192.168.1.2", "8.8.8.8"))


class PairingV2Test(unittest.TestCase):
    def setUp(self):
        try:
            import link_service
        except Exception as e:
            self.skipTest("link_service 需要 Windows 环境：%s" % e)
        self.link_service = link_service
        self.tmp = tempfile.TemporaryDirectory(prefix="hs_pair_")
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            self.pm = link_service.PairingManager(
                state_file=os.path.join(self.tmp.name, "paired.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_issue_v2_record(self):
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.issue_pairing_v2("测试手机", "192.168.1.20")
        self.assertEqual(rec["v"], 2)
        for field in ("token", "key"):
            self.assertEqual(len(hc.b64url_decode(rec[field])), 32)
        self.assertEqual(len(hc.b64url_decode(rec["nonce"])), 16)
        self.assertEqual(len(hc.b64url_decode(rec["udp_secret"])), 32)
        self.assertEqual(len(rec["code"]), 6)
        # 配对凭据长期有效，不再 8 小时过期
        self.assertGreater(rec["expires_at"] - time.time(), 300 * 86400)

    def test_ttl_and_ip_binding(self):
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.issue_pairing_v2()
            tok = rec["token"]
            self.assertTrue(self.pm.check_token(tok, ip="192.168.1.5"))
            self.assertTrue(self.pm.check_token(tok, ip="192.168.1.99"))
            self.assertFalse(self.pm.check_token(tok, ip="10.0.0.5"))
            self.assertTrue(self.pm.check_token(tok))     # 不传 ip 仍可用
            self.pm.tokens[tok]["expires_at"] = time.time() - 1
            self.assertFalse(self.pm.check_token(tok))
            self.assertNotIn(tok, self.pm.tokens)

    def test_grant_code_one_time(self):
        code = self.pm.make_grant_code("手机", "192.168.1.5")
        self.assertEqual(len(code), 32)
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.redeem_grant_code(code, "手机", "192.168.1.5")
        self.assertTrue(rec)
        self.assertIsNone(self.pm.redeem_grant_code(code))
        self.pm.grants["expired"] = {"ts": time.time() - 61, "device": "x"}
        self.assertIsNone(self.pm.redeem_grant_code("expired"))

    def test_revoke_callback_immediate(self):
        fired = []
        self.pm.set_revoke_callback(fired.append)
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.issue_pairing_v2()
        self.assertTrue(self.pm.revoke(rec["token"]))
        self.assertEqual(fired, [rec["token"]])
        self.assertFalse(self.pm.check_token(rec["token"]))

    def test_frame_crypto_requires_conn_nonce(self):
        """v2 会话没有连接随机数必须拒绝，防止跨连接复用钥匙流"""
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.issue_pairing_v2("手机", "192.168.1.5")
        with self.assertRaises(hc.CryptoError):
            self.pm.frame_crypto_for_token(rec["token"])
        box = self.pm.frame_crypto_for_token(rec["token"], bytes(16))
        self.assertIsNotNone(box)

    def test_frame_crypto_isolated_per_connection(self):
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.issue_pairing_v2("手机", "192.168.1.5")
        a = self.pm.frame_crypto_for_token(rec["token"], bytes(16))
        b = self.pm.frame_crypto_for_token(rec["token"], bytes([7] * 16))
        wire = a.seal("同一段明文")
        self.assertNotEqual(wire, b.seal("同一段明文"))
        with self.assertRaises(hc.CryptoError):
            b.open(wire)

    def test_deeplink_v2_fields(self):
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            rec = self.pm.issue_pairing_v2("电脑", "192.168.1.5")
        url = qrcode_gen.pairing_v2_deeplink(
            "192.168.1.5", 8080, rec["code"], "测试电脑",
            rec["token"], rec["key"], rec["nonce"], rec["udp_secret"])
        self.assertTrue(url.startswith("cmlink://pair?"))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["v"], ["2"])
        self.assertEqual(q["t"], [rec["token"]])
        self.assertEqual(q["k"], [rec["key"]])
        self.assertEqual(q["n"], [rec["nonce"]])
        self.assertEqual(q["u"], [rec["udp_secret"]])
        bt = qrcode_gen.pairing_v2_bt_deeplink(
            "AA:BB:CC:DD:EE:FF", rec["token"], "电脑",
            rec["key"], rec["nonce"], rec["udp_secret"])
        self.assertTrue(bt.startswith("cmlink://bt?"))
        qb = urllib.parse.parse_qs(urllib.parse.urlparse(bt).query)
        self.assertEqual(qb["v"], ["2"])
        self.assertEqual(qb["token"], [rec["token"]])

    def test_browser_qr_wan_pin_and_ipv6(self):
        lan = qrcode_gen.pairing_browser_qr("192.168.1.5", 8080, "123456")
        self.assertNotIn("pin=", lan)
        wan = qrcode_gen.pairing_browser_qr(
            "1.2.3.4", 8080, "123456", "t", "k", "n", "u", pin="8888")
        self.assertTrue(wan.startswith("http://1.2.3.4:8080/#hs?"))
        self.assertIn("pin=8888", wan)
        v6 = qrcode_gen.pairing_browser_qr("2408:8207:1234::1", 8080, "1")
        self.assertTrue(v6.startswith("http://[2408:8207:1234::1]:8080/#hs?"))

    def test_hotspot_qr_and_script_parse(self):
        url = qrcode_gen.pairing_v2_deeplink(
            "192.168.137.1", 8080, "123456", "电脑",
            "t" * 43, "k" * 43, "n" * 22, "u" * 43,
            ssid="HeShu-HS-1", pwd="Abc12345678")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["ip"], ["192.168.137.1"])
        self.assertEqual(q["ssid"], ["HeShu-HS-1"])
        self.assertEqual(q["pwd"], ["Abc12345678"])
        import hs_hotspot
        data = hs_hotspot.parse_output(
            "UPLINK=6\nMAX=8\nSTATE=On\nSSID=HeShu-HS-1\nPASS=Abc12345678\nOK=1\n")
        self.assertTrue(data["ok"])
        self.assertEqual(data["state"], "On")
        self.assertEqual(data["uplink"], 6)
        self.assertEqual(data["ssid"], "HeShu-HS-1")
        self.assertEqual(data["password"], "Abc12345678")


class HostOriginTest(unittest.TestCase):
    def test_host_origin(self):
        self.assertTrue(ng.host_ok("127.0.0.1:8080", extra=["localhost"]))
        self.assertFalse(ng.host_ok("evil.example:8080"))
        self.assertTrue(ng.origin_ok({}))
        self.assertFalse(ng.origin_ok({"Origin": "http://evil.example"}))
        self.assertFalse(ng.origin_ok({"Origin": "null"}))

    def test_engine_host_ok_includes_origin(self):
        import file_transfer
        with tempfile.TemporaryDirectory(prefix="hs_host_") as d:
            engine = file_transfer.TransferEngine(save_dir=d, port=0, pin="X")
            self.assertTrue(engine.host_ok({"Host": "127.0.0.1:8080"}))
            self.assertFalse(engine.host_ok({"Host": "evil.example:8080"}))
            self.assertFalse(engine.host_ok({
                "Host": "127.0.0.1:8080",
                "Origin": "http://evil.example"}))


class QuotaAndPathTest(unittest.TestCase):
    def test_upload_quota(self):
        import file_transfer
        with tempfile.TemporaryDirectory(prefix="hs_quota_") as d:
            engine = file_transfer.TransferEngine(save_dir=d, port=0, pin="X")
            ok, _ = engine.set_upload_quota(100)
            self.assertTrue(ok)
            self.assertTrue(engine.reserve_upload(60)[0])
            self.assertFalse(engine.reserve_upload(50)[0])
            self.assertTrue(engine.reserve_upload(40)[0])
            engine.release_upload(100)
            self.assertEqual(engine.used_upload_bytes, 0)

    def test_partial_gc(self):
        import file_transfer
        import hs_resume
        with tempfile.TemporaryDirectory(prefix="hs_gc_") as d:
            engine = file_transfer.TransferEngine(save_dir=d, port=0, pin="X")
            store = hs_resume.ResumeStore(d)
            info, err = store.begin("a.txt", 10)
            self.assertFalse(err, err)
            meta = os.path.join(store.root, info["id"] + ".json")
            with open(meta, "r", encoding="utf-8") as f:
                m = json.load(f)
            m["ts"] = time.time() - 2 * 86400
            with open(meta, "w", encoding="utf-8") as f:
                json.dump(m, f)
            engine.gc_partials()
            self.assertFalse(store.exists(info["id"]))

    def test_realpath_escape_rejected(self):
        """模拟 junction/symlink 解析后越界：必须拒绝（无需管理员权限）"""
        from unittest import mock
        with tempfile.TemporaryDirectory(prefix="hs_real_") as d:
            inside = os.path.join(d, "a.txt")
            with open(inside, "w", encoding="utf-8") as f:
                f.write("x")
            outside = os.path.join(tempfile.gettempdir(), "hs_escape_target.txt")
            def fake_realpath(p):
                return outside if str(p).replace("/", "\\") == inside \
                    else os.path.normpath(p)
            with mock.patch("os.path.realpath", side_effect=fake_realpath):
                self.assertIsNone(ng.safe_resolve_under(d, "a.txt"))

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory(prefix="hs_link_") as d:
            inside = os.path.join(d, "ok.txt")
            outside_dir = tempfile.mkdtemp(prefix="hs_out_")
            outside = os.path.join(outside_dir, "secret.txt")
            for p in (inside, outside):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("data")
            self.assertIsNotNone(ng.safe_resolve_under(d, "ok.txt"))
            link = os.path.join(d, "link.txt")
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest("当前环境不支持创建符号链接")
            self.assertIsNone(ng.safe_resolve_under(d, "link.txt"))


class UpnpDefaultTest(unittest.TestCase):
    def test_disabled_by_default(self):
        old = upnp_nat.is_enabled()
        try:
            upnp_nat.set_enabled(False)
            with self.assertRaises(upnp_nat.UpnpError):
                upnp_nat.map_port(12345)
        finally:
            upnp_nat.set_enabled(old)

    def test_location_filter(self):
        self.assertFalse(upnp_nat._location_allowed(
            "http://8.8.8.8:80/desc.xml", "192.168.1.1"))
        self.assertFalse(upnp_nat._location_allowed(
            "https://192.168.1.1/desc.xml", "192.168.1.1"))


class HttpSignatureIntegrationTest(unittest.TestCase):
    def setUp(self):
        try:
            import file_transfer
            import link_service
        except Exception as e:
            self.skipTest("链路服务需要 Windows 环境：%s" % e)
        self.file_transfer = file_transfer
        self.link_service = link_service
        self.tmp = tempfile.TemporaryDirectory(prefix="hs_http_")
        self._env_guard = _EnvGuard(LOCALAPPDATA=self.tmp.name)
        self._env_guard.__enter__()
        ng.set_pin("PIN123")
        self.engine = file_transfer.TransferEngine(
            save_dir=self.tmp.name, port=0, pin="PIN123")
        self.link = link_service.LinkService(transfer_engine=self.engine)
        self.engine.link = self.link
        with _EnvGuard(LOCALAPPDATA=self.tmp.name):
            self.rec = self.link.issue_pairing_v2("测试手机", "127.0.0.1")
        self.token = self.rec["token"]
        self.key = self.link.pairing.key_for_token(self.token)
        ok, _msg = self.engine.start()
        if not ok:
            self.skipTest("本地端口启动失败：%s" % _msg)
        self.port = self.engine._server.server_address[1]
        self.base = "http://127.0.0.1:%d" % self.port

    def tearDown(self):
        try:
            self.engine.stop()
        except Exception:
            pass
        self._env_guard.__exit__(None, None, None)
        self.tmp.cleanup()

    def _request(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _signed_headers(self, path, seq=1, nonce=None, ts=None):
        body = b""
        header, _s, _ts, _n = hc.http_sign_header(
            self.key, "GET", path, body, seq=seq,
            ts=ts if ts is not None else int(time.time()),
            nonce=nonce or os.urandom(16).hex())
        return {"X-Transfer-Token": self.token, "X-HS-Sig": header,
                "X-HS-Client": "hs-android-v2"}

    def test_signed_request_ok_and_replay_rejected(self):
        path = "/api/files"
        status, body = self._request(path, self._signed_headers(path, seq=1))
        self.assertEqual(status, 200, body)
        signed = self._signed_headers(path, seq=2, nonce="fixednonce1")
        status, _body = self._request(path, signed)
        self.assertEqual(status, 200)
        status, _body = self._request(path, signed)      # nonce 重放
        self.assertEqual(status, 403)

    def test_bad_token_and_query_token_rejected(self):
        path = "/api/files"
        headers = self._signed_headers(path)
        headers["X-Transfer-Token"] = "invalid.token"
        status, _body = self._request(path, headers)
        self.assertEqual(status, 401)
        status, _body = self._request(path + "?token=" + self.token)
        self.assertEqual(status, 403)

    def test_unsigned_app_request_rejected(self):
        status, _body = self._request("/api/files",
                                      {"X-Client": "app",
                                       "X-Transfer-Token": self.token})
        self.assertIn(status, (401, 403))

    def test_browser_pin_path_still_works(self):
        status, body = self._request("/api/files?pin=PIN123")
        self.assertEqual(status, 200, body)

    def test_token_without_app_marker_cannot_bypass_signature(self):
        """去掉 X-Client/UA 也不能让 token 绕过签名校验。"""
        status, _body = self._request("/api/files",
                                      {"X-Transfer-Token": self.token})
        self.assertIn(status, (401, 403))


if __name__ == "__main__":
    unittest.main()
