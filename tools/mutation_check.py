#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/mutation_check.py -- 轻量变异检查（不依赖 mutmut）。

做法
----
1. 把 ``hs_crypto.py`` / ``hs_pathguard.py`` 复制到一次性临时目录；
2. 对副本做**一处**字符串替换（20 个预定义变异，见 ``MUTATIONS``）；
3. 在同目录放一份探测用例（``PROBES``，覆盖被变异点的行为契约），
   用子进程 ``python -m unittest probe_xxx`` 跑；
4. 用例失败 = 变异被杀死；用例通过 = 幸存（说明测试存在盲区）；
5. 先跑一遍未变异副本作为基线，基线不通过则整份报告判定无效。

优点：不碰工作树（并行开发安全）、不装第三方、零配置；
缺点：只覆盖预定义变异点，语句级覆盖率远低于 mutmut——够用作回归哨兵。

用法::

    python tools/mutation_check.py                 # 阈值 0.8
    python tools/mutation_check.py --fail-under 1.0
    python tools/mutation_check.py --only hs_crypto
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 预定义变异：old 必须在源码里**恰好**出现一次（replace count=1 后的自检）。
MUTATIONS = [
    # ---------------- hs_crypto ----------------
    {"id": "crypto-b64-padding", "module": "hs_crypto",
     "old": 'rstrip("=")', "new": 'rstrip("A")',
     "note": "b64url 不再去填充"},
    {"id": "crypto-b64-alphabet", "module": "hs_crypto",
     "old": "if any(c not in", "new": "if False and any(c not in",
     "note": "b64url 跳过字符集校验"},
    {"id": "crypto-hkdf-bound", "module": "hs_crypto",
     "old": "if length < 0 or length > 255 * 32:", "new": "if length < 0:",
     "note": "HKDF 长度上限失效"},
    {"id": "crypto-stream-prefix", "module": "hs_crypto",
     "old": 'b"HS-ENC|"', "new": 'b"HS-END|"',
     "note": "密钥流域分隔符被改"},
    {"id": "crypto-seal-seq-range", "module": "hs_crypto",
     "old": "if seq < 1 or seq > 0xFFFFFFFFFFFFFFFF:",
     "new": "if seq < 0:",
     "note": "封包允许 seq=0"},
    {"id": "crypto-tag-truncate", "module": "hs_crypto",
     "old": "tag = hmac.new(key, mac_msg, hashlib.sha256).digest()[:16]",
     "new": "tag = hmac.new(key, mac_msg, hashlib.sha256).digest()[:15]",
     "note": "封包 MAC 标签少 1 字节"},
    {"id": "crypto-open-min-len", "module": "hs_crypto",
     "old": "if len(raw) < 25:", "new": "if len(raw) < 8:",
     "note": "解包长度下限放宽"},
    {"id": "crypto-open-seq-check", "module": "hs_crypto",
     "old": "if seq != expected_seq:", "new": "if False:",
     "note": "解包不再校验 seq（重放可过）"},
    {"id": "crypto-open-tag-check", "module": "hs_crypto",
     "old": "if not hmac.compare_digest(tag, expect):", "new": "if False:",
     "note": "解包不再校验 MAC"},
    {"id": "crypto-http-method-case", "module": "hs_crypto",
     "old": '    body_hex = hashlib.sha256(body or b"").hexdigest()\n'
            '    msg = "HSHTTP|%s|%s|%s|%s|%s|%s" % (\n'
            '        str(method or "").upper(), path, ts, nonce, seq, body_hex)',
     "new": '    body_hex = hashlib.sha256(body or b"").hexdigest()\n'
            '    msg = "HSHTTP|%s|%s|%s|%s|%s|%s" % (\n'
            '        str(method or "").lower(), path, ts, nonce, seq, body_hex)',
     "note": "HTTP 签名方法大小写被改"},
    # ---------------- hs_pathguard ----------------
    {"id": "path-norm-normcase", "module": "hs_pathguard",
     "old": "return os.path.normcase(os.path.normpath(os.path.abspath(s)))",
     "new": "return os.path.normpath(os.path.abspath(s))",
     "note": "归一化不再统一大小写"},
    {"id": "path-under-prefix", "module": "hs_pathguard",
     "old": "(p == root or p.startswith(root + os.sep))",
     "new": "(p == root or p.startswith(root))",
     "note": "前缀判断失去分隔符边界"},
    {"id": "path-strict-disabled", "module": "hs_pathguard",
     "old": "if r == c or _under(r, c):", "new": "if False:",
     "note": "严格黑名单子树失效"},
    {"id": "path-exact-disabled", "module": "hs_pathguard",
     "old": "if r == c or _under(c, r):", "new": "if False:",
     "note": "用户根/系统根精确匹配失效"},
    {"id": "path-safe-root-check", "module": "hs_pathguard",
     "old": "if not any(_under(r, x) for x in safe):", "new": "if False:",
     "note": "不再要求落在安全根内"},
    {"id": "path-protected-check", "module": "hs_pathguard",
     "old": "if any(_under(r, x) for x in prot) and not any(_under(r, x) for x in exc):",
     "new": "if False:",
     "note": "受保护目录判断失效"},
    {"id": "path-safe-root-itself", "module": "hs_pathguard",
     "old": "if any(r == x for x in safe):", "new": "if False:",
     "note": "允许把安全根本身当清理目标"},
    {"id": "path-expanduser", "module": "hs_pathguard",
     "old": "s = os.path.expanduser(s)", "new": "s = s",
     "note": "~ 不再展开"},
    {"id": "path-unresolved-env", "module": "hs_pathguard",
     "old": 'if not isinstance(p, str) or not p or "%" in p:',
     "new": "if not isinstance(p, str) or not p:",
     "note": "未解析的 %VAR% 路径被放行"},
    {"id": "path-critical-documents", "module": "hs_pathguard",
     "old": 'for name in ("Documents", "Desktop", "Pictures", "Music", "Videos",',
     "new": 'for name in ("Desktop", "Pictures", "Music", "Videos",',
     "note": "Documents 从严格黑名单移除"},
]

PROBE_CRYPTO = '''# -*- coding: utf-8 -*-
"""hs_crypto 变异探测用例（由 tools/mutation_check.py 生成）。"""
import hashlib
import hmac
import unittest

import hs_crypto as c

KEY = bytes(range(32))
NONCE = bytes(range(16))
GOLDEN_SEAL = "__GOLDEN_SEAL__"
GOLDEN_SIG = "__GOLDEN_SIG__"


class CryptoProbe(unittest.TestCase):
    def test_b64url_roundtrip_and_padding(self):
        enc = c.b64url_encode(b"abcdef")
        self.assertNotIn("=", enc)
        self.assertEqual(c.b64url_decode(enc), b"abcdef")
        with self.assertRaises(c.CryptoError):
            c.b64url_decode("****")

    def test_hkdf_bounds(self):
        self.assertEqual(len(c.hkdf_like(b"k", b"i")), 32)
        with self.assertRaises(c.CryptoError):
            c.hkdf_like(b"k", b"i", 255 * 32 + 1)

    def test_seal_golden(self):
        got = c.seal_bytes(b"hello", KEY, NONCE, 7).decode("ascii")
        self.assertEqual(got, GOLDEN_SEAL)

    def test_seal_seq_rejected(self):
        for seq in (0, -1):
            with self.assertRaises(c.CryptoError):
                c.seal_bytes(b"x", KEY, NONCE, seq)

    def test_open_roundtrip(self):
        blob = c.seal_bytes(b"hello world", KEY, NONCE, 3)
        self.assertEqual(c.open_bytes(blob, KEY, NONCE, 3), b"hello world")

    def test_open_rejects_empty_ciphertext_short_blob(self):
        # 24 字节：seq + 合法 MAC，但长度为 0 的密文不合协议，必须按长度拒绝。
        seq = 1
        tag = hmac.new(KEY, b"HS-MAC|" + NONCE + seq.to_bytes(8, "big"),
                       hashlib.sha256).digest()[:16]
        blob = c.b64url_encode(seq.to_bytes(8, "big") + tag)
        with self.assertRaises(c.CryptoError):
            c.open_bytes(blob, KEY, NONCE, 1)

    def test_open_rejects_wrong_seq(self):
        blob = c.seal_bytes(b"payload", KEY, NONCE, 5)
        with self.assertRaises(c.CryptoError):
            c.open_bytes(blob, KEY, NONCE, 6)

    def test_open_rejects_tampered_tag(self):
        blob = c.seal_bytes(b"payload", KEY, NONCE, 5)
        raw = bytearray(c.b64url_decode(blob))
        raw[-1] ^= 0xFF
        with self.assertRaises(c.CryptoError):
            c.open_bytes(c.b64url_encode(bytes(raw)), KEY, NONCE, 5)

    def test_http_signature_golden(self):
        sig = c.http_signature(KEY, "POST", "/upload", 1700000000,
                               "nonce123", 9, b"body")
        self.assertEqual(sig, GOLDEN_SIG)

    def test_verify_http_sig_ok(self):
        header, _seq, _ts, _nonce = c.http_sign_header(
            KEY, "GET", "/ping", b"", seq=1, ts=1700000000, nonce="abcdefgh")
        ok, seq, reason = c.verify_http_sig(header, KEY, "GET", "/ping", b"",
                                            now=1700000001)
        self.assertTrue(ok, reason)
        self.assertEqual(seq, 1)
'''

PROBE_PATH = '''# -*- coding: utf-8 -*-
"""hs_pathguard 变异探测用例（由 tools/mutation_check.py 生成）。"""
import os
import unittest

import hs_pathguard as g


class PathProbe(unittest.TestCase):
    def setUp(self):
        self.home = os.environ.get("USERPROFILE") or ""
        self.local = os.environ.get("LOCALAPPDATA") or ""

    def test_norm_normcase(self):
        self.assertEqual(g.norm(r"C:\\Windows"), g.norm(r"c:\\windows"))
        self.assertEqual(g.norm(r"C:\\Windows"), g.norm(r"C:\\Windows").lower())

    def test_norm_expanduser(self):
        if not self.home:
            self.skipTest("no USERPROFILE")
        self.assertEqual(g.norm("~\\\\hs"), g.norm(os.path.join(self.home, "hs")))

    def test_under_boundary(self):
        root = g.norm(r"C:\\Windows")
        self.assertTrue(g._under(g.norm(r"C:\\Windows\\Temp"), root))
        self.assertFalse(g._under(g.norm(r"C:\\Windows2\\Temp"), root))

    def test_expand_env_case_insensitive(self):
        os.environ["hs_probe_env"] = "probe-value"
        try:
            self.assertEqual(g._expand("%hs_probe_env%"), "probe-value")
        finally:
            os.environ.pop("hs_probe_env", None)

    def test_unresolved_env_rejected(self):
        ok, _why = g.critical_guard(r"%TEMP%\\hs-probe\\a.tmp")
        self.assertFalse(ok)

    def test_drive_root_rejected(self):
        for path in ("C:\\\\", "D:"):
            ok, _why = g.critical_guard(path)
            self.assertFalse(ok, path)

    def test_documents_rejected(self):
        if not self.home:
            self.skipTest("no USERPROFILE")
        ok, _why = g.critical_guard(os.path.join(self.home, "Documents", "x.docx"))
        self.assertFalse(ok)

    def test_user_root_rejected(self):
        if not self.home:
            self.skipTest("no USERPROFILE")
        ok, _why = g.critical_guard(self.home)
        self.assertFalse(ok)

    def test_program_files_root_rejected(self):
        # Program Files 本身不是"某关键目录的祖先"，只能靠 exact 名单命中。
        pf = os.environ.get("ProgramFiles") or ""
        if not pf:
            self.skipTest("no ProgramFiles")
        ok, _why = g.critical_guard(pf)
        self.assertFalse(ok)

    def test_outside_safe_root_rejected(self):
        ok, _why = g.safe_guard(r"C:\\hs-mutation-probe\\not-a-safe-root\\a.tmp")
        self.assertFalse(ok)

    def test_safe_root_itself_rejected(self):
        safe, _prot, _exc = g.default_roots()
        if not safe:
            self.skipTest("no safe roots")
        ok, _why = g.safe_guard(safe[0])
        self.assertFalse(ok)

    def test_protected_inside_safe_root_rejected(self):
        if not self.local:
            self.skipTest("no LOCALAPPDATA")
        target = os.path.join(self.local, "Microsoft", "Windows", "hs-probe", "a.tmp")
        ok, _why = g.safe_guard(target)
        self.assertFalse(ok)
'''

PROBES = {
    "hs_crypto": ("probe_hs_crypto.py", PROBE_CRYPTO),
    "hs_pathguard": ("probe_hs_pathguard.py", PROBE_PATH),
}


def _goldens():
    """从当前（未变异）实现取 golden 值注入探测用例。"""
    import hs_crypto
    key = bytes(range(32))
    nonce = bytes(range(16))
    return {
        "__GOLDEN_SEAL__": hs_crypto.seal_bytes(b"hello", key, nonce, 7).decode("ascii"),
        "__GOLDEN_SIG__": hs_crypto.http_signature(
            key, "POST", "/upload", 1700000000, "nonce123", 9, b"body"),
    }


def _write_probe(tmp, module, goldens):
    name, source = PROBES[module]
    for key, value in goldens.items():
        source = source.replace(key, value)
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(source)
    return os.path.splitext(name)[0]


def _copy_module(tmp, module):
    src = os.path.join(ROOT, module + ".py")
    with open(src, "r", encoding="utf-8") as fh:
        return fh.read()


def _run_probe(tmp, probe_module, timeout):
    env = dict(os.environ)
    env["PYTHONPATH"] = tmp
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", probe_module, "-q"],
            cwd=tmp, env=env, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired:
        return 124, "timeout after %ss" % timeout
    out = proc.stdout.decode("utf-8", "replace").strip()
    return proc.returncode, out[-1200:]


def _apply(source, mutation):
    """返回 (mutated_source|None, reason)。要求 old 恰好出现一次。"""
    hits = source.count(mutation["old"])
    if hits != 1:
        return None, "old 片段出现 %d 次（要求恰好 1 次）" % hits
    return source.replace(mutation["old"], mutation["new"], 1), ""


def check_mutations(mutations, timeout, verbose=False):
    goldens = _goldens()
    tmp = tempfile.mkdtemp(prefix="hs-mut-")
    sources = {}
    rows = []
    started = time.perf_counter()
    try:
        for module in PROBES:
            sources[module] = _copy_module(tmp, module)
            _write_probe(tmp, module, goldens)

        # 基线：未变异副本必须让探测用例全绿，否则报告无效。
        baseline = {}
        for module, (filename, _src) in PROBES.items():
            probe = os.path.splitext(filename)[0]
            with open(os.path.join(tmp, module + ".py"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(sources[module])
            rc, out = _run_probe(tmp, probe, timeout)
            baseline[module] = rc == 0
            if not baseline[module]:
                rows.append({"id": "baseline-" + module, "module": module,
                             "status": "invalid", "detail": out})
                if verbose:
                    sys.stderr.write("基线失败 %s: %s\n" % (module, out))

        for mutation in mutations:
            module = mutation["module"]
            mutated, why = _apply(sources[module], mutation)
            row = {"id": mutation["id"], "module": module,
                   "note": mutation["note"]}
            if mutated is None:
                row.update({"status": "invalid", "detail": why})
                rows.append(row)
                continue
            with open(os.path.join(tmp, module + ".py"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(mutated)
            probe = os.path.splitext(PROBES[module][0])[0]
            rc, out = _run_probe(tmp, probe, timeout)
            row["status"] = "killed" if rc != 0 else "survived"
            row["detail"] = "" if rc != 0 else out[-400:]
            rows.append(row)
            if verbose:
                sys.stderr.write("%-28s %s\n" % (row["id"], row["status"]))
            # 复位，避免变异叠加
            with open(os.path.join(tmp, module + ".py"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(sources[module])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    killed = sum(1 for r in rows if r["status"] == "killed")
    survived = sum(1 for r in rows if r["status"] == "survived")
    invalid = sum(1 for r in rows if r["status"] == "invalid")
    total = len(rows)
    return {
        "schema": 1,
        "total": total,
        "killed": killed,
        "survived": survived,
        "invalid": invalid,
        "kill_rate": round(killed / total, 4) if total else 0.0,
        "baseline_ok": all(baseline.values()) if baseline else False,
        "seconds": round(time.perf_counter() - started, 3),
        "mutations": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="lightweight mutation check for hs_crypto/hs_pathguard")
    parser.add_argument("--fail-under", type=float, default=0.8,
                        help="杀死率下限（0..1，默认 0.8）")
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="单个变异的子进程超时（秒）")
    parser.add_argument("--only", default="",
                        help="只跑某个模块（hs_crypto / hs_pathguard）")
    parser.add_argument("--verbose", action="store_true",
                        help="把人读进度写到 stderr")
    args = parser.parse_args(argv)

    mutations = [m for m in MUTATIONS
                 if not args.only or m["module"] == args.only]
    if not mutations:
        sys.stdout.write(json.dumps({"error": "没有匹配的变异：%s" % args.only},
                                    ensure_ascii=False))
        return 2
    report = check_mutations(mutations, args.timeout, verbose=args.verbose)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if not report["baseline_ok"]:
        return 1
    return 0 if report["kill_rate"] + 1e-9 >= args.fail_under else 1


if __name__ == "__main__":
    sys.exit(main())
