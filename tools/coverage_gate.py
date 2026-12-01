#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/coverage_gate.py -- 用 coverage 跑 unittest 并卡总覆盖率。

用法::

    python tools/coverage_gate.py                     # 阈值 55%，详细测试输出
    python tools/coverage_gate.py --fail-under 60
    python tools/coverage_gate.py --quiet             # 只打印覆盖率
    python tools/coverage_gate.py --pattern test_product_protocol.py

行为约定
--------
* 未安装 ``coverage`` 时**不阻断**：打印安装提示并返回 0（CI 里 coverage
  属于可选增强，缺依赖不应把整条流水线判红）。
* 覆盖率低于阈值返回 1；测试失败返回 1（测试失败时覆盖率没有参考价值）。
* 只统计仓库源码，跳过 ``tests`` / ``bench`` / ``tools`` / ``android``
  与临时目录，避免分母被测试代码稀释。
"""

import argparse
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
OMIT = [
    os.path.join(ROOT, "tests", "*"),
    os.path.join(ROOT, "bench", "*"),
    os.path.join(ROOT, "tools", "*"),
    os.path.join(ROOT, "android", "*"),
    "*/site-packages/*",
    "*/temp*",
]

INSTALL_HINT = (
    "未安装 coverage，跳过覆盖率门槛。\n"
    "安装方式：\"%s\" -m pip install coverage\n"
    % sys.executable
)


def _ensure_path():
    for path in (ROOT, TESTS):
        if path not in sys.path:
            sys.path.insert(0, path)


def run_tests(pattern, verbosity):
    """用 unittest 跑 tests/ 下的用例，返回 (ok, suite_summary)。"""
    loader = unittest.TestLoader()
    # tests/ 不是包（没有 __init__.py），因此不能指定 top_level_dir=ROOT；
    # 与官方命令 `python -m unittest discover -s tests` 保持一致。
    suite = loader.discover(TESTS, pattern=pattern)
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    ok = result.wasSuccessful()
    summary = {
        "tests": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
    }
    return ok, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="coverage gate for HeShu HS")
    parser.add_argument("--fail-under", type=float, default=55.0,
                        help="总覆盖率下限（百分比，默认 55）")
    parser.add_argument("--pattern", default="test_*.py",
                        help="unittest discover 的文件模式")
    parser.add_argument("--quiet", action="store_true",
                        help="不打印逐条测试，只输出覆盖率结论")
    args = parser.parse_args(argv)

    _ensure_path()
    try:
        import coverage
    except ImportError:
        sys.stdout.write(INSTALL_HINT)
        return 0

    verbosity = 0 if args.quiet else 2
    cov = coverage.Coverage(source=[ROOT], omit=OMIT, branch=False)
    cov.start()
    try:
        ok, summary = run_tests(args.pattern, verbosity)
    finally:
        cov.stop()
        cov.save()

    sys.stdout.write("\n覆盖率统计：tests=%d failures=%d errors=%d skipped=%d\n"
                     % (summary["tests"], summary["failures"],
                        summary["errors"], summary["skipped"]))
    try:
        total = cov.report(show_missing=False, file=sys.stdout)
    except coverage.CoverageException as exc:      # 没有采集到数据
        sys.stdout.write("无法生成覆盖率报告：%s\n" % exc)
        return 1 if ok else 1
    sys.stdout.write("总覆盖率：%.2f%%（阈值 %.2f%%）\n" % (total, args.fail_under))

    if not ok:
        sys.stdout.write("测试未全部通过，覆盖率门槛判定失败。\n")
        return 1
    if total + 1e-9 < args.fail_under:
        sys.stdout.write("覆盖率低于阈值：%.2f%% < %.2f%%\n"
                         % (total, args.fail_under))
        return 1
    sys.stdout.write("覆盖率门槛通过。\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
