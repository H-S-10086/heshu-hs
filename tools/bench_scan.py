#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/bench_scan.py -- 合枢 HS 3.0 采集型性能基准（标准库，可执行）。

用法::

    python tools/bench_scan.py                # 默认 2000 文件 / 200 目录
    python tools/bench_scan.py --files 5000 --dirs 400
    python tools/bench_scan.py > bench.json   # JSON 只写 stdout

设计
----
* 在系统临时目录下建一棵一次性目录树（默认 200 个目录 × 10 个文件），
  结束即删除；不写 Documents/Desktop 等用户目录。
* 四个被测面：``scanner``（遍历统计）、``hs_pathguard``（归一化 + 裁决）、
  ``hs_crypto``（1 KiB 封包/解包）、``hs_protocol``（消息校验）。
* 输出 JSON 到 stdout，字段固定：``cases[].ops`` / ``seconds`` /
  ``ops_per_sec``，便于 CI 记录基线（本脚本不设硬门槛）。
* 任何异常都以 ``{"error": ...}`` + 退出码 1 结束，避免 CI 把失败当成功。
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hs_crypto
import hs_pathguard
import hs_protocol
import scanner

LAYOUT = "200 dirs x 10 files"          # 仅用于说明，实际由参数决定
TEXT = "x" * 1024


def build_tree(root, dirs, files_per_dir, payload=b"hs-bench\n"):
    """建 dirs 个目录、每目录 files_per_dir 个文件，返回文件路径列表。"""
    paths = []
    for d in range(dirs):
        sub = os.path.join(root, "d%03d" % d)
        os.makedirs(sub, exist_ok=True)
        for f in range(files_per_dir):
            path = os.path.join(sub, "f%03d.tmp" % f)
            with open(path, "wb") as fh:
                fh.write(payload)
            paths.append(path)
    return paths


def _case(name, ops, seconds, unit="op", **extra):
    seconds = max(seconds, 1e-9)
    row = {
        "name": name,
        "ops": ops,
        "unit": unit,
        "seconds": round(seconds, 6),
        "ops_per_sec": round(ops / seconds, 1),
        "us_per_op": round(seconds * 1e6 / max(ops, 1), 2),
    }
    row.update(extra)
    return row


def bench_scanner(root, n_files):
    started = time.perf_counter()
    total = scanner.get_size(root)
    elapsed = time.perf_counter() - started
    return _case("scanner.get_size", n_files, elapsed, unit="file",
                 bytes=total)


def bench_pathguard(paths):
    roots = hs_pathguard.default_roots()
    started = time.perf_counter()
    accepted = 0
    for path in paths:
        hs_pathguard.norm(path)
        ok, _why = hs_pathguard.safe_guard(path, roots)
        accepted += 1 if ok else 0
    elapsed = time.perf_counter() - started
    return _case("hs_pathguard.norm+safe_guard", len(paths), elapsed,
                 unit="path", accepted=accepted)


def bench_crypto(rounds):
    key = bytes(range(32))
    nonce = bytes(range(16))
    plain = TEXT.encode("utf-8")
    started = time.perf_counter()
    for i in range(rounds):
        seq = i + 1
        blob = hs_crypto.seal_bytes(plain, key, nonce, seq)
        hs_crypto.open_bytes(blob, key, nonce, seq)
    elapsed = time.perf_counter() - started
    return _case("hs_crypto.seal+open 1KiB", rounds, elapsed, unit="frame",
                 bytes_per_op=len(plain))


def bench_protocol(rounds):
    msgs = [dict(obj) for obj in hs_protocol.SAMPLE_MESSAGES.values()]
    errors = 0
    started = time.perf_counter()
    for i in range(rounds):
        msg = msgs[i % len(msgs)]
        if hs_protocol.validate_message(msg):
            errors += 1
    elapsed = time.perf_counter() - started
    return _case("hs_protocol.validate_message", rounds, elapsed, unit="msg",
                 errors=errors)


def run(files, dirs, verbose=False):
    per_dir = max(1, files // max(1, dirs))
    root = tempfile.mkdtemp(prefix="hs-bench-")
    result = {
        "schema": 1,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "layout": "%d dirs x %d files" % (dirs, per_dir),
        "root_temporary": True,
        "cases": [],
    }
    try:
        paths = build_tree(root, dirs, per_dir)
        result["files"] = len(paths)
        result["dirs"] = dirs
        result["cases"].append(bench_scanner(root, len(paths)))
        result["cases"].append(bench_pathguard(paths))
        result["cases"].append(bench_crypto(len(paths)))
        result["cases"].append(bench_protocol(len(paths)))
        if verbose:
            for row in result["cases"]:
                sys.stderr.write("%-32s %10.1f %s/s\n"
                                 % (row["name"], row["ops_per_sec"], row["unit"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="合枢 HS 3.0 scan/path/crypto/protocol benchmark")
    parser.add_argument("--files", type=int, default=2000,
                        help="临时文件总数（默认 2000）")
    parser.add_argument("--dirs", type=int, default=200,
                        help="临时目录总数（默认 200）")
    parser.add_argument("--verbose", action="store_true",
                        help="同时在 stderr 打印人读摘要")
    args = parser.parse_args(argv)
    if args.files < 1 or args.dirs < 1:
        sys.stdout.write(json.dumps({"error": "--files/--dirs 必须为正数"},
                                   ensure_ascii=False))
        return 2
    try:
        result = run(args.files, args.dirs, verbose=args.verbose)
    except Exception as exc:                      # pragma: no cover - 环境异常
        sys.stdout.write(json.dumps({
            "error": "%s: %s" % (type(exc).__name__, exc),
            "traceback": traceback.format_exc(limit=4),
        }, ensure_ascii=False, indent=2))
        return 1
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
