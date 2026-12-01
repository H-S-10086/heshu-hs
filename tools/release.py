# -*- coding: utf-8 -*-
"""一键发布：读版本 → 跑测试 → 打包 → 写校验和 → 输出发布清单。

把 RELEASE_CHECKLIST.md 里"容易漏"的机械步骤固化下来。它**不做**需要人来判断的事
（签名、改动说明撰写），只保证产物、哈希与清单彼此一致。

用法：

    python tools/release.py                 # 完整流程（跑测试 + 打包 + 校验和）
    python tools/release.py --skip-tests    # 已手工验证时跳过测试
    python tools/release.py --no-zip        # 只登记已有产物，不重新打源码包
    python tools/release.py --out D:/release

产物（输出目录默认为仓库根）：
    heshu-hs-src-<pc>-<android>-b<code>-<日期>.zip   源码包
    SHA256SUMS                                       所有登记产物的 SHA-256
    RELEASE_MANIFEST-<pc>.json                       发布清单（含版本/文件/哈希/校验结果）

安全约定：
  - 不读取、不打印任何签名口令；签名由人工或 CI secret 完成。
  - 密钥文件（*.keystore / *.jks / *.p12 / *.pfx / *.pem）永不登记。
"""

import os
import sys
import json
import glob
import time
import hashlib
import argparse
import subprocess
import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import version  # noqa: E402
import build_package  # noqa: E402  (同目录 tools/build_package.py)

# 参与发布的产物 glob（相对仓库根）。顺序决定 SHA256SUMS 的行顺序。
ARTIFACT_PATTERNS = (
    "installer_output/*.exe",
    "dist/合枢HS/*.exe",
    "android/*.apk",
    "android/APK-CERT-SHA256.txt",
    "sbom.cdx.json",
)

SECRET_SUFFIXES = (".keystore", ".jks", ".p12", ".pfx", ".pem", ".key")


def log(msg):
    print("[release] " + msg)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return path.replace(os.sep, "/")


def run(cmd, cwd=ROOT):
    log("$ " + " ".join(cmd))
    proc = subprocess.run(cmd, cwd=cwd)
    return proc.returncode


def check_tests(python_exe):
    """返回 (ok, 说明)。先 compileall 再 unittest，与 CI 顺序一致。"""
    code = run([python_exe, "-m", "compileall", "-q", "."])
    if code != 0:
        return False, "compileall 失败（退出码 %d）" % code
    code = run([python_exe, "-m", "unittest", "discover", "-s", "tests", "-v"])
    if code != 0:
        return False, "unittest 失败（退出码 %d）" % code
    return True, "compileall + unittest 通过"


def collect_artifacts():
    found = []
    for pattern in ARTIFACT_PATTERNS:
        for path in sorted(glob.glob(os.path.join(ROOT, pattern))):
            if os.path.isfile(path) and not path.lower().endswith(SECRET_SUFFIXES):
                found.append(os.path.abspath(path))
    # 去重并保持顺序
    seen, unique = set(), []
    for path in found:
        if path in seen:
            continue
        seen.add(path)
        unique.append(path)
    return unique


def write_sums(items, out_dir):
    path = os.path.join(out_dir, "SHA256SUMS")
    lines = ["%s  %s" % (sha, os.path.basename(p)) for p, sha in items]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    return path


def build_manifest(tests_ok, tests_note, items, zip_path):
    return {
        "product": "合枢 HS (HeShu HS)",
        "pc_version": version.PC_VERSION,
        "android_version": version.ANDROID_VERSION,
        "version_code": version.VERSION_CODE,
        "release_channel": getattr(version, "RELEASE_CHANNEL", "stable"),
        "generated_at": datetime.datetime.now(datetime.timezone.utc)
                                .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_by": "tools/release.py",
        "checks": {
            "tests": {"ok": tests_ok, "note": tests_note},
        },
        "source_zip": rel(zip_path) if zip_path else None,
        "artifacts": [
            {"file": rel(p), "bytes": os.path.getsize(p), "sha256": sha}
            for p, sha in items
        ],
        "manual_steps": [
            "用发布证书对 dist/*.exe 与 installer_output/*.exe 做 Authenticode 签名，并记录证书指纹（当前版本暂未签名）",
            "确认 android/*.apk 为官方包（io.heshu.hs），由 release 环境 Secrets HS_KEYSTORE_B64/HS_KS_PASS "
            "注入的私有密钥签名；本地开发密钥由 --new-key 生成到 ~/.heshu，仅用于 io.heshu.hs.dev",
            "把 SHA256SUMS / sbom.cdx.json / APK-CERT-SHA256.txt / RELEASE_MANIFEST 一并上传到 Release",
            "按 CHANGELOG 顶部条目撰写 Release Notes（Android 同一官方签名可直接覆盖升级）",
            "在 README 与 docs/index.md 确认版本行已随 version.py 更新",
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="合枢 HS 发布打包与校验")
    parser.add_argument("--out", default=ROOT, help="输出目录，默认仓库根")
    parser.add_argument("--skip-tests", action="store_true", help="跳过 compileall + unittest")
    parser.add_argument("--no-zip", action="store_true", help="不生成源码 zip")
    parser.add_argument("--python", default=sys.executable, help="用于跑测试的解释器")
    args = parser.parse_args(argv)

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)

    log("版本 PC %s / Android %s (versionCode %s)"
        % (version.PC_VERSION, version.ANDROID_VERSION, version.VERSION_CODE))

    start = time.time()
    if args.skip_tests:
        tests_ok, tests_note = True, "已跳过（--skip-tests）"
        log("跳过测试")
    else:
        tests_ok, tests_note = check_tests(args.python)
        if not tests_ok:
            log("失败：" + tests_note)
            log("发布中止。请先修复，或确认已手工验证后加 --skip-tests。")
            return 2
        log("通过：" + tests_note)

    zip_path = None
    if args.no_zip:
        log("跳过源码 zip（--no-zip）")
    else:
        zip_path, _sums = build_package.build(out_dir)
        log("源码包：%s" % zip_path)

    items = [(p, sha256_of(p)) for p in collect_artifacts()]
    if zip_path and os.path.isfile(zip_path):
        items.append((os.path.abspath(zip_path), sha256_of(zip_path)))

    sums_path = write_sums(items, out_dir)
    manifest = build_manifest(tests_ok, tests_note, items, zip_path)
    manifest_path = os.path.join(out_dir,
                                 "RELEASE_MANIFEST-%s.json" % version.PC_VERSION)
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")

    log("SHA256SUMS：%s（%d 个文件）" % (sums_path, len(items)))
    for path, sha in items:
        log("  %s  %s" % (sha[:16] + "...", rel(path)))
    log("发布清单：%s" % manifest_path)
    log("耗时 %.1fs" % (time.time() - start))
    log("下一步（需人工）：")
    for step in manifest["manual_steps"]:
        log("  - " + step)
    return 0


if __name__ == "__main__":
    sys.exit(main())
