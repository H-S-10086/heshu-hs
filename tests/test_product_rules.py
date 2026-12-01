# -*- coding: utf-8 -*-
"""产品版 3.0 规则/洞察模块测试。

覆盖：hs_ed25519 向量与拒绝篡改、规则包签名/静态分析/dry-run/回滚、
hs_devclean 临时目录扫描、hs_forecast 回归样本、hs_recipes dry-run、
hs_advisor 规则回退、page_rules / page_insights 构建冒烟。

隔离约定
--------
* LOCALAPPDATA / USERPROFILE / TEMP / TMP 全部重定向到临时目录。
* 测试签名用的种子是 RFC 8032 7.1 TEST 3 的**公开**测试种子；
  测试在临时目录注入对应公钥，仓库分发的 rules/trusted_publishers.json
  默认为空，不含任何真实或公开的信任锚。
* 任何用例都不删除临时目录以外的文件；页面测试没有显示环境时自动跳过。
"""

import hashlib
import json
import os
import sys
import tempfile
import threading
import tkinter as tk
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_advisor
import hs_devclean
import hs_ed25519
import hs_forecast
import hs_pathguard
import hs_recipes
import hs_rules_market

_ENV_KEYS = ("LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP")
_RFC_SEED = "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7"
# RFC 8032 7.1 TEST 3 对应的公钥；只注入临时信任库，不进随包分发的信任锚。
TEST_PUBLIC_KEY = "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025"


def _write_test_publishers(home):
    """在临时目录生成测试用发布者白名单，避免随包分发测试公钥。"""
    path = os.path.join(home, "test_publishers.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({
            "schema": 1,
            "publishers": [{
                "id": "hs-test",
                "name": "测试发布者",
                "key": TEST_PUBLIC_KEY,
                "algorithm": "ed25519",
            }],
        }, handle)
    return path


# ======================================================================
# 测试用签名器（仅用于构造 fixture；产品模块不含私钥操作）
# ======================================================================

def _clamp(seed):
    """RFC 8032 5.1.5 的私钥钳位（只在测试里出现，产品模块没有私钥路径）。"""
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= (1 << 254)
    return scalar, digest[32:]


def _keypair(seed_hex=_RFC_SEED):
    scalar, prefix = _clamp(bytes.fromhex(seed_hex))
    public = hs_ed25519._encode(hs_ed25519._base_mult(scalar))
    return scalar, prefix, public


def _sign(msg, seed_hex=_RFC_SEED):
    scalar, prefix, public = _keypair(seed_hex)
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % hs_ed25519.L
    r_point = hs_ed25519._encode(hs_ed25519._base_mult(r))
    k = int.from_bytes(
        hashlib.sha512(r_point + public + msg).digest(), "little") % hs_ed25519.L
    s = (r + k * scalar) % hs_ed25519.L
    return r_point + s.to_bytes(32, "little"), public


def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


def _signed_pack(pack, seed_hex=_RFC_SEED):
    body = dict(pack)
    body.pop("signature", None)
    sig, _public = _sign(hs_rules_market.canonical_bytes(body), seed_hex)
    body["signature"] = sig.hex()
    return body


class TempCase(unittest.TestCase):
    """把用户目录与配置目录搬到临时目录。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self._old_env = {key: os.environ.get(key) for key in _ENV_KEYS}
        for key in _ENV_KEYS:
            os.environ[key] = self.home
        hs_pathguard.clear_cache()

    def tearDown(self):
        hs_pathguard.clear_cache()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def path(self, *parts):
        return os.path.join(self.home, *parts)

    def mkdir(self, *parts):
        path = self.path(*parts)
        os.makedirs(path, exist_ok=True)
        return path

    def write(self, rel, data=b"x" * 1024):
        path = self.path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(data)
        return path


# ======================================================================
# Ed25519
# ======================================================================

class Ed25519Test(unittest.TestCase):

    def test_rfc8032_vectors(self):
        for vec in hs_ed25519.RFC8032_VECTORS:
            with self.subTest(vec=vec["name"]):
                self.assertTrue(hs_ed25519.verify(
                    bytes.fromhex(vec["public"]),
                    bytes.fromhex(vec["message"]),
                    bytes.fromhex(vec["signature"])))

    def test_self_test_counts(self):
        self.assertEqual(hs_ed25519.self_test(), (3, 3))

    def test_tampered_signature_rejected(self):
        vec = hs_ed25519.RFC8032_VECTORS[1]
        sig = bytearray.fromhex(vec["signature"])
        sig[10] ^= 0x01
        self.assertFalse(hs_ed25519.verify(bytes.fromhex(vec["public"]),
                                           bytes.fromhex(vec["message"]), bytes(sig)))

    def test_tampered_message_rejected(self):
        vec = hs_ed25519.RFC8032_VECTORS[2]
        self.assertFalse(hs_ed25519.verify(bytes.fromhex(vec["public"]), b"\xaf\x83",
                                           bytes.fromhex(vec["signature"])))

    def test_wrong_lengths_rejected(self):
        vec = hs_ed25519.RFC8032_VECTORS[0]
        pk = bytes.fromhex(vec["public"])
        sig = bytes.fromhex(vec["signature"])
        self.assertFalse(hs_ed25519.verify(pk[:31], b"", sig))
        self.assertFalse(hs_ed25519.verify(pk, b"", sig[:63]))
        self.assertFalse(hs_ed25519.verify(pk + b"\x00", b"", sig))

    def test_non_canonical_scalar_rejected(self):
        vec = hs_ed25519.RFC8032_VECTORS[0]
        pk = bytes.fromhex(vec["public"])
        sig = bytes.fromhex(vec["signature"])
        for bad in (hs_ed25519.L, hs_ed25519.L + 1, (1 << 256) - 1):
            crafted = sig[:32] + bad.to_bytes(32, "little")
            self.assertFalse(hs_ed25519.verify(pk, b"", crafted),
                             msg="S=%d 应被拒绝" % bad)

    def test_non_canonical_public_key_rejected(self):
        vec = hs_ed25519.RFC8032_VECTORS[0]
        sig = bytes.fromhex(vec["signature"])
        self.assertFalse(hs_ed25519.verify(b"\xff" * 32, b"", sig))

    def test_small_order_public_key_rejected(self):
        vec = hs_ed25519.RFC8032_VECTORS[0]
        sig = bytes.fromhex(vec["signature"])
        identity = bytes([1] + [0] * 31)
        self.assertFalse(hs_ed25519.verify(identity, b"", sig))

    def test_hex_entry_and_never_raises(self):
        vec = hs_ed25519.RFC8032_VECTORS[0]
        self.assertTrue(hs_ed25519.verify_hex(vec["public"], b"", vec["signature"]))
        self.assertFalse(hs_ed25519.verify_hex("zz", b"", vec["signature"]))
        for weird in (None, 1, object(), b"", bytearray(64)):
            self.assertFalse(hs_ed25519.verify(weird, b"", weird))


# ======================================================================
# 规则市场
# ======================================================================

class RuleMarketTest(TempCase):

    def setUp(self):
        TempCase.setUp(self)
        self.root = self.path("rules")
        self.publishers = _write_test_publishers(self.home)
        self.market = hs_rules_market.RuleMarket(root=self.root,
                                                 publishers_path=self.publishers)
        self.junk = self.mkdir("junk")
        self.write("junk/a.tmp", b"a" * 2048)
        self.write("junk/b.tmp", b"b" * 1024)

    def make_pack(self, version="1.0.0", pack_id="dev-junk", include=None,
                  extra=None):
        pack = {
            "schema": 1,
            "id": pack_id,
            "name": "开发者垃圾测试包",
            "version": version,
            "publisher": "hs-test",
            "rules": [{
                "id": pack_id + "-tmp",
                "name": "测试临时文件",
                "category": "应用缓存",
                "include": include or [os.path.join(self.junk, "*.tmp")],
                "risk": "low",
                "note": "pytest fixture",
            }],
        }
        pack.update(extra or {})
        return _signed_pack(pack)

    # -------------------- 基础 --------------------

    def test_canonical_json_is_stable(self):
        data = {"b": 1, "a": [1, 2], "signature": "deadbeef"}
        self.assertEqual(hs_rules_market.canonical_bytes(data), b'{"a":[1,2],"b":1}')
        self.assertEqual(hs_rules_market.canonical_bytes({"a": "\u4e2d"}),
                         '{"a":"\u4e2d"}'.encode("utf-8"))

    def test_signature_roundtrip_and_tamper(self):
        pack = self.make_pack()
        ok, why = self.market.signature_ok(pack)
        self.assertTrue(ok, why)
        pack["rules"][0]["include"] = [os.path.join(self.junk, "*.log")]
        ok, why = self.market.signature_ok(pack)
        self.assertFalse(ok)

    def test_unknown_publisher_rejected(self):
        pack = self.make_pack()
        pack["publisher"] = "nobody"
        result = self.market.install_pack(pack)
        self.assertFalse(result["ok"])
        self.assertIn("公钥", "".join(result["errors"]))

    def test_bad_json_rejected(self):
        result = self.market.install_pack(b"{ not json")
        self.assertFalse(result["ok"])
        self.assertIn("JSON", "".join(result["errors"]))

    # -------------------- 静态分析 --------------------

    def test_static_analysis_root_wildcard(self):
        for pattern in ("C:\\*", "*", "C:\\**"):
            pack = self.make_pack(include=[pattern])
            errors = self.market.validate(pack)
            self.assertTrue(any("根级通配" in e for e in errors), msg=pattern)

    def test_static_analysis_drive_root_and_dotdot(self):
        errors = self.market.validate(self.make_pack(include=["C:\\"]))
        self.assertTrue(any("盘符根" in e for e in errors))
        errors = self.market.validate(
            self.make_pack(include=[os.path.join(self.junk, "..", "*")]))
        self.assertTrue(any(".." in e for e in errors))

    def test_static_analysis_max_matches(self):
        pack = self.make_pack()
        pack["rules"][0]["max_matches"] = 501
        errors = self.market.validate(pack)
        self.assertTrue(any("max_matches" in e for e in errors))
        pack["rules"][0]["max_matches"] = 500
        self.assertEqual([e for e in self.market.validate(pack)
                          if "max_matches" in e], [])

    def test_static_analysis_rule_count_limit(self):
        pack = self.make_pack()
        template = pack["rules"][0]
        pack["rules"] = [dict(template, id="r%d" % i) for i in range(501)]
        errors = self.market.validate(pack)
        self.assertTrue(any("规则总数" in e for e in errors))

    def test_remove_self_requires_declaration(self):
        target = os.path.join(ROOT, "hs_rules.py")
        pack = self.make_pack(include=[target])
        errors = self.market.validate(pack)
        self.assertTrue(any("REMOVESELF" in e for e in errors))
        pack["remove_self"] = True
        errors = self.market.validate(pack)
        self.assertEqual([e for e in errors if "REMOVESELF" in e], [])

    # -------------------- 安装 / 启停 / 回滚 --------------------

    def test_install_writes_version_layout(self):
        result = self.market.install_pack(self.make_pack())
        self.assertTrue(result["ok"], result)
        target = os.path.join(self.root, "dev-junk", "1.0.0.json")
        self.assertTrue(os.path.isfile(target))
        with open(target, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["id"], "dev-junk")
        self.assertTrue(result["dry_run"]["ok"])

    def test_list_enable_disable(self):
        self.market.install_pack(self.make_pack())
        packs = self.market.list_packs()
        self.assertEqual(len(packs), 1)
        self.assertTrue(packs[0]["enabled"])
        self.market.enable("dev-junk", False)
        self.assertFalse(self.market.list_packs()[0]["enabled"])
        self.assertEqual(self.market.active_rules(), [])
        self.market.enable("dev-junk", True)
        self.assertEqual(len(self.market.active_rules()), 1)

    def test_rollback_keeps_previous_version(self):
        self.market.install_pack(self.make_pack(version="1.0.0"))
        self.market.install_pack(self.make_pack(version="1.1.0"))
        packs = self.market.list_packs()
        self.assertEqual(packs[0]["version"], "1.1.0")
        self.assertEqual(packs[0]["versions"], ["1.0.0", "1.1.0"])
        result = self.market.rollback("dev-junk")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["version"], "1.0.0")
        self.assertEqual(self.market.list_packs()[0]["version"], "1.0.0")
        self.assertTrue(os.path.isfile(
            os.path.join(self.root, "dev-junk", "1.1.0.json")))

    def test_remove_pack(self):
        self.market.install_pack(self.make_pack())
        result = self.market.remove("dev-junk")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.market.list_packs(), [])
        self.assertFalse(os.path.isdir(os.path.join(self.root, "dev-junk")))

    def test_get_pack_and_active_rules(self):
        self.market.install_pack(self.make_pack())
        data = self.market.get_pack("dev-junk")
        self.assertIsNotNone(data)
        self.assertEqual(data["rules"][0]["id"], "dev-junk-tmp")
        self.assertIsNone(self.market.get_pack("missing"))

    # -------------------- dry-run --------------------

    def test_dry_run_is_read_only(self):
        pack = self.make_pack()
        before = sorted(os.listdir(self.junk))
        result = self.market.dry_run(pack)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["hits"], 2)
        self.assertGreaterEqual(result["bytes"], 3072)
        self.assertEqual(result["unsafe"], 0)
        self.assertEqual(sorted(os.listdir(self.junk)), before)
        self.assertIn("未删除", result["text"])

    def test_dry_run_unsafe_bucket(self):
        outside = os.path.join(os.path.dirname(self.home), "hs-not-safe-%d" % os.getpid())
        os.makedirs(outside, exist_ok=True)
        victim = os.path.join(outside, "x.tmp")
        with open(victim, "wb") as handle:
            handle.write(b"x" * 512)
        self.addCleanup(shutil_rmtree, outside)
        result = self.market.dry_run(self.make_pack(include=[outside + "\\*.tmp"]))
        self.assertTrue(result["ok"])
        self.assertEqual(result["hits"], 0)
        self.assertEqual(result["unsafe"], 1)


# ======================================================================
# 开发者清理
# ======================================================================

class DevCleanTest(TempCase):

    def build_tree(self):
        root = self.mkdir("devroot")
        self.write("devroot/proj/node_modules/pkg/index.js")
        self.write("devroot/proj/__pycache__/mod.pyc", b"p" * 512)
        self.write("devroot/proj/package.json", b"{}")
        self.write("devroot/proj/build/out.bin", b"b" * 4096)
        self.write("devroot/proj/.pytest_cache/v/cache/x", b"c" * 128)
        self.write("devroot/.venv/pyvenv.cfg", b"home = x")
        self.write("devroot/no_marker/build/keep.bin", b"k" * 128)
        return root

    def test_scan_finds_developer_junk(self):
        root = self.build_tree()
        results = hs_devclean.DevCleanScanner(roots=[root], max_seconds=10).scan()
        kinds = {getattr(r, "kind", "") for r in results}
        self.assertIn("node_modules", kinds)
        self.assertIn("pycache", kinds)
        self.assertIn("venv", kinds)
        self.assertIn("build", kinds)
        self.assertIn("pytest_cache", kinds)
        for item in results:
            self.assertEqual(item.category, "开发者清理")
            self.assertIn(item.risk, ("medium", "high"))

    def test_build_dir_needs_marker(self):
        root = self.build_tree()
        results = hs_devclean.DevCleanScanner(roots=[root], max_seconds=10).scan()
        build = next(r for r in results if getattr(r, "kind", "") == "build")
        self.assertTrue(all("no_marker" not in p for p in build.paths))
        self.assertTrue(any("proj" in p for p in build.paths))

    def test_docker_and_wsl_are_hint_only(self):
        self.write("Docker/wsl/data/ext4.vhdx", b"d" * 1024)
        self.write("Packages/Ubuntu/LocalState/ext4.vhdx", b"w" * 1024)
        results = hs_devclean.DevCleanScanner(roots=[self.mkdir("empty")],
                                              max_seconds=5).scan()
        docker = [r for r in results if getattr(r, "kind", "") == "docker"]
        wsl = [r for r in results if getattr(r, "kind", "") == "wsl"]
        self.assertTrue(docker and wsl)
        for item in docker + wsl:
            self.assertFalse(item.cleanable)
            self.assertIn("仅提示", item.description)
            self.assertTrue(item.requires_confirm)

    def test_cancel_flag_stops_early(self):
        root = self.build_tree()
        flag = threading.Event()
        flag.set()
        results = hs_devclean.scan(roots=[root], stop_flag=flag)
        self.assertEqual(results, [])

    def test_progress_callback_and_module_entry(self):
        root = self.build_tree()
        seen = []
        results = hs_devclean.scan(progress_cb=lambda p, m: seen.append(p),
                                   roots=[root])
        self.assertTrue(results)
        self.assertTrue(seen)

    def test_stop_is_safe_and_reset_next_scan(self):
        scanner = hs_devclean.DevCleanScanner(roots=[self.build_tree()])
        scanner.stop()
        scanner.stop()
        self.assertTrue(scanner.scan())


# ======================================================================
# 空间预测
# ======================================================================

def _history(drive_series):
    """{drive: [(day_index, used_gb, total_gb)]} -> disktrend 存储结构。"""
    from datetime import datetime, timedelta
    base = datetime(2026, 1, 1, 9, 0, 0)
    out = {}
    for drive, series in drive_series.items():
        points = []
        for day, used, total in series:
            when = (base + timedelta(days=day)).isoformat(timespec="seconds")
            used_b = int(used * hs_forecast.GB)
            total_b = int(total * hs_forecast.GB)
            points.append({"t": when, "total": total_b, "used": used_b,
                           "free": total_b - used_b, "reason": "test"})
        out[drive] = points
    return out


class ForecastTest(unittest.TestCase):

    def test_unknown_with_two_samples(self):
        data = _history({"C": [(0, 50.0, 100.0), (1, 51.0, 100.0)]})
        result = hs_forecast.forecast("C", history=data)
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["days_to_full"])
        self.assertIn("样本", result["text"])

    def test_linear_slope_and_days_to_full(self):
        data = _history({"C": [(i, 50.0 + 2 * i, 100.0) for i in range(6)]})
        result = hs_forecast.forecast("C", days=30, history=data)
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["slope_gb_per_day"], 2.0, places=2)
        self.assertAlmostEqual(result["current_gb"], 60.0, places=1)
        self.assertAlmostEqual(result["days_to_full"], 20.0, delta=0.5)
        self.assertAlmostEqual(result["r2"], 1.0, places=2)
        self.assertEqual(result["confidence"], "high")
        self.assertIn("C 盘", result["text"])

    def test_shrinking_disk_has_no_full_date(self):
        data = _history({"D": [(i, 40.0 - i, 100.0) for i in range(5)]})
        result = hs_forecast.forecast("D", history=data)
        self.assertEqual(result["status"], "ok")
        self.assertLess(result["slope_gb_per_day"], 0)
        self.assertIsNone(result["days_to_full"])

    def test_multi_drive_and_summary(self):
        data = _history({
            "C": [(i, 50.0 + i, 100.0) for i in range(4)],
            "D": [(i, 10.0, 200.0) for i in range(4)],
        })
        items = hs_forecast.forecast_all(history=data)
        self.assertEqual([x["drive"] for x in items], ["C", "D"])
        text = hs_forecast.summary_text(items)
        self.assertIn("C 盘", text)
        self.assertEqual(hs_forecast.list_drives(history=data), ["C", "D"])

    def test_missing_history_file(self):
        result = hs_forecast.forecast("C", history_dir=self._empty_dir())
        self.assertEqual(result["status"], "unknown")

    def _empty_dir(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return temp.name


# ======================================================================
# 剧本
# ======================================================================

class RecipeTest(TempCase):

    def setUp(self):
        TempCase.setUp(self)
        self.devroot = self.mkdir("devroot")
        self.write("devroot/proj/node_modules/pkg/i.js")
        self.runner = hs_recipes.RecipeRunner(root=self.path("recipes"),
                                              options={"roots": [self.devroot]})

    def test_builtin_recipes_listed(self):
        ids = [r["id"] for r in self.runner.list()]
        self.assertEqual(len(hs_recipes.BUILTIN_RECIPES), 3)
        for rid in ("dev_space_reclaim", "weekend_maintenance", "privacy_cleanup"):
            self.assertIn(rid, ids)
        for recipe in self.runner.list():
            self.assertEqual(hs_recipes.validate_recipe(recipe), [])

    def test_preview_is_dry_run_and_keeps_files(self):
        node_modules = os.path.join(self.devroot, "proj", "node_modules")
        result = self.runner.preview("dev_space_reclaim")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["dry_run"])
        self.assertGreater(result["estimated_bytes"], 0)
        self.assertTrue(os.path.isdir(node_modules))
        self.assertIn("预览", result["text"])

    def test_run_whitelist_rejects_unknown_action(self):
        recipe = {"id": "evil", "name": "坏剧本", "risk": "low",
                  "steps": [{"action": "rm_rf", "params": {}}]}
        errors = hs_recipes.validate_recipe(recipe)
        self.assertTrue(any("白名单" in e for e in errors))
        self.runner.save({"id": "evil", "name": "坏剧本", "risk": "low",
                          "steps": [{"action": "rm_rf", "params": {}}]})
        result = self.runner.run("evil", dry_run=True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["errors"])

    def test_unknown_recipe_id(self):
        result = self.runner.run("not-exist", dry_run=True)
        self.assertFalse(result["ok"])
        self.assertIn("未找到", result["text"])

    def test_save_and_reload_user_recipe(self):
        recipe = {"id": "my_recipe", "name": "自定义", "risk": "low",
                  "steps": [{"action": "scan", "params": {"scope": "developer"}}]}
        self.assertTrue(self.runner.save(recipe)["ok"])
        ids = [r["id"] for r in self.runner.list()]
        self.assertIn("my_recipe", ids)
        result = self.runner.run("my_recipe", dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["steps"][0]["action"], "scan")


# ======================================================================
# 本地顾问
# ======================================================================

class _FakeConfig(object):
    def __init__(self, url=""):
        self.url = url

    def get(self, key, default=None):
        return self.url if key == "llm_url" else default


class AdvisorTest(TempCase):

    def test_weekly_report_structure(self):
        report = hs_advisor.weekly_report(days=7)
        for key in ("space", "batches", "duplicates", "startup", "suggestions", "text"):
            self.assertIn(key, report)
        self.assertFalse(report["space"]["available"])
        self.assertEqual(len(report["suggestions"]), 3)
        self.assertIn("建议", report["text"])

    def test_weekly_report_with_history(self):
        history = _history({"C": [(i, 50.0 + i, 100.0) for i in range(5)]})
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with open(os.path.join(temp.name, "disk_history.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(history, handle)
        report = hs_advisor.weekly_report(days=7, history_dir=temp.name)
        self.assertTrue(report["space"]["available"])
        self.assertEqual(report["space"]["drives"][0]["drive"], "C")

    def test_explain_file(self):
        target = self.write("junk/report.tmp", b"z" * 4096)
        data = hs_advisor.explain(target)
        self.assertTrue(data["ok"])
        self.assertTrue(data["exists"])
        self.assertFalse(data["is_dir"])
        self.assertEqual(data["size"], 4096)
        self.assertIn("体积", data["text"])
        self.assertIn("risk", data)

    def test_explain_missing_path(self):
        data = hs_advisor.explain(self.path("nope", "missing.bin"))
        self.assertTrue(data["ok"])
        self.assertFalse(data["exists"])
        self.assertIn("不存在", data["text"])

    def test_ask_rule_fallback(self):
        result = hs_advisor.ask("C 盘还能撑多久")
        self.assertEqual(result["source"], "rules")
        self.assertEqual(result["intent"], "forecast")
        self.assertFalse(result["llm"]["used"])
        self.assertTrue(result["answer"])

    def test_ask_rejects_public_llm_url(self):
        result = hs_advisor.ask("清理建议", config=_FakeConfig("http://example.com:11434"))
        self.assertEqual(result["source"], "rules")
        self.assertFalse(result["llm"]["used"])
        self.assertIn("拒绝", result["llm"]["error"])

    def test_ask_empty_question(self):
        result = hs_advisor.ask("   ")
        self.assertFalse(result["ok"])
        self.assertIn("请先输入", result["text"])


# ======================================================================
# 页面构建冒烟
# ======================================================================

class _Theme(object):
    BG = "#f0f4f8"
    CARD_BG = "#ffffff"
    PRIMARY = "#1890ff"
    PRIMARY_DARK = "#096dd9"
    ACCENT = "#52c41a"
    WARNING = "#faad14"
    DANGER = "#ff4d4f"
    PURPLE = "#722ed1"
    TEXT = "#262626"
    TEXT_LIGHT = "#8c8c8c"
    BORDER = "#e8e8e8"
    GHOST_BG = "#e6f7ff"


class _FakeApp(object):
    def __init__(self, root):
        self.root = root
        self.THEME = _Theme
        self.messages = []
        self.answer = True

    def section_title(self, parent, title, desc=""):
        frame = tk.Frame(parent, bg=self.THEME.BG)
        frame.pack(fill=tk.X)
        tk.Label(frame, text=title, bg=self.THEME.BG).pack(anchor=tk.W)
        return frame

    def card(self, parent, **kw):
        # 与 app_shell.card 完全同签名：只接受 fill/padx/pady + tk.Frame 选项，
        # 传 expand=True 会像真实主控一样抛 TypeError。
        fill = kw.pop("fill", tk.X)
        padx = kw.pop("padx", 20)
        pady = kw.pop("pady", (0, 10))
        frame = tk.Frame(parent, bg=self.THEME.CARD_BG, bd=0, **kw)
        frame.pack(fill=fill, padx=padx, pady=pady)
        return frame

    def button(self, parent, text, command, kind="primary", width=None):
        return tk.Button(parent, text=text, command=command, bg=self.THEME.PRIMARY)

    def make_table(self, parent, columns, widths, headings=None, height=10):
        container = tk.Frame(parent, bg=self.THEME.BG)
        container.pack(fill=tk.BOTH, expand=True)
        from tkinter import ttk
        tree = ttk.Treeview(container, columns=list(columns), show="headings",
                            height=height)
        for i, col in enumerate(columns):
            tree.heading(col, text=(headings[i] if headings else col))
            tree.column(col, width=widths[i])
        tree.pack(fill=tk.BOTH, expand=True)
        return tree, container

    def run_async(self, work, on_done=None, on_progress=None):
        try:
            result = work(on_progress or (lambda *_a: None))
        except Exception as exc:
            result = {"_error": str(exc)}
        if on_done:
            on_done(result)
        return result

    def _note(self, kind, title, msg):
        self.messages.append((kind, title, msg))

    def show_info(self, title, msg):
        self._note("info", title, msg)

    def show_error(self, title, msg):
        self._note("error", title, msg)

    def show_warning(self, title, msg):
        self._note("warn", title, msg)

    def ask_yes_no(self, title, msg):
        return self.answer

    askyesno = ask_yes_no

    def set_status(self, text):
        self._note("status", "", text)


class _GuiCase(TempCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
            cls.root.withdraw()
        except tk.TclError as exc:
            raise unittest.SkipTest("no display available: %s" % exc)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def setUp(self):
        TempCase.setUp(self)
        self.app = _FakeApp(self.root)
        self.parent = tk.Frame(self.root)
        self.parent.pack()

    def tearDown(self):
        try:
            self.parent.destroy()
        except Exception:
            pass
        TempCase.tearDown(self)


class PageRulesTest(_GuiCase):

    def test_build_empty_state(self):
        import page_rules
        market = hs_rules_market.RuleMarket(
            root=self.path("rules"),
            publishers_path=_write_test_publishers(self.home))
        page = page_rules.RulesPage(self.app, self.parent, market=market)
        page.build()
        self.assertIsNotNone(page.tree)
        self.assertIn("还没有安装", page._detail.get("1.0", tk.END))

    def test_build_with_installed_pack(self):
        import page_rules
        market = hs_rules_market.RuleMarket(
            root=self.path("rules"),
            publishers_path=_write_test_publishers(self.home))
        junk = self.mkdir("junk")
        self.write("junk/x.tmp", b"x" * 512)
        pack = _signed_pack({
            "schema": 1, "id": "smoke-pack", "name": "冒烟包", "version": "2.0.0",
            "publisher": "hs-test",
            "rules": [{"id": "smoke", "name": "冒烟规则", "category": "应用缓存",
                       "include": [os.path.join(junk, "*.tmp")], "risk": "low"}],
        })
        self.assertTrue(market.install_pack(pack)["ok"])
        page = page_rules.RulesPage(self.app, self.parent, market=market)
        page.build()
        self.assertEqual(len(page.tree.get_children()), 1)
        self.assertEqual(page.tree.item("smoke-pack")["values"][0], "已启用")
        page.tree.selection_set("smoke-pack")
        page.dry_run()
        self.assertIn("dry-run 完成", " ".join(
            str(m[2]) for m in self.app.messages))


class PageInsightsTest(_GuiCase):

    def test_build_tabs_and_empty_forecast(self):
        import page_insights
        runner = hs_recipes.RecipeRunner(root=self.path("recipes"),
                                          options={"roots": [self.mkdir("dev")]})
        page = page_insights.InsightsPage(self.app, self.parent, runner=runner)
        page.build()
        self.assertIsNotNone(page.forecast_text)
        text = page.forecast_text.get("1.0", tk.END)
        self.assertTrue(text.strip())
        self.assertEqual(len(page.recipe_tree.get_children()), 3)

    def test_report_and_recipe_preview(self):
        import page_insights
        runner = hs_recipes.RecipeRunner(root=self.path("recipes"),
                                          options={"roots": [self.mkdir("dev")]})
        page = page_insights.InsightsPage(self.app, self.parent, runner=runner)
        page.build()
        page.refresh_report()
        self.assertIn("周报", page.report_text.get("1.0", tk.END))
        page.question_var.set("C 盘还能撑多久")
        page.ask_advisor()
        self.assertIn("答", page.report_text.get("1.0", tk.END))
        page.recipe_tree.selection_set("dev_space_reclaim")
        page.preview_recipe()
        self.assertIn("预览", page.recipe_text.get("1.0", tk.END))


if __name__ == "__main__":
    unittest.main()
