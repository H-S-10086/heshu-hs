# -*- coding: utf-8 -*-
"""把工作副本导出为可分发 zip，并生成 SHA256SUMS。

用法（在仓库根目录执行，也可从任意目录直接运行）：

    python tools/build_package.py
    python tools/build_package.py --out D:/exports

排除内容：
    .git / __pycache__ / 虚拟环境 / 构建产物（build、dist、installer_output、
    android/build、docs 构建产物 site）/ 签名密钥与证书 / APK / 可执行文件 /
    SBOM 与发布清单（build 产物，不入源码包）/ 日志与数据库等个人数据。

审核提示：zip 内必须能通过 `pip install -r requirements-dev.txt` 之外的方式直接运行
（本项目零第三方运行时依赖），因此不应把任何 wheel / 虚拟环境目录打进去。

输出位置默认为工作副本的上一级目录（即 _product/），避免把产物再次打进 zip。
"""

import os
import re
import sys
import zipfile
import hashlib
import argparse
import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import version  # noqa: E402

# 整目录排除（按目录名匹配，路径中任一级命中即排除）
EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "env", "node_modules",
    "build", "dist", "installer_output", "android_build",
    "site", ".mkdocs", "tools_output",
    ".idea", ".vscode", ".github_cache",
}

# 文件名排除（glob 风格，大小写不敏感）
EXCLUDE_FILE_PATTERNS = (
    "*.pyc", "*.pyo", "*.pyd",
    # 签名材料：私钥、密钥库、证书链、签名文件，一律不入包
    "*.keystore", "*.jks", "*.p12", "*.pfx", "*.pem", "*.key",
    "*.cer", "*.crt", "*.p7b", "*.sig", "*.minisig",
    "*.apk", "*.idsig", "*.aab",
    "*.exe", "*.msi", "*.dll", "*.so", "*.dylib",
    "*.log", "*.tmp", "*.db", "*.sqlite", "*.sqlite3",
    "*.swp", "*.bak", "*.orig", ".DS_Store", "Thumbs.db", "desktop.ini",
    ".dev_keystore_pass", ".env", "*.env",
    # 构建产物：校验和、SBOM、发布清单、APK 证书指纹
    "SHA256SUMS", "*.cdx.json", "RELEASE_MANIFEST-*.json",
    "APK-CERT-SHA256.txt",
)


def _excluded_dir(dirname):
    return dirname in EXCLUDE_DIRS or dirname.endswith("_build")


def _excluded_file(filename):
    lowered = filename.lower()
    for pattern in EXCLUDE_FILE_PATTERNS:
        if re.match(r"^" + re.escape(pattern).replace(r"\*", ".*") + r"$", lowered):
            return True
    return False


def collect_files():
    """返回 (绝对路径, zip 内相对路径) 列表，按相对路径排序保证可复现。"""
    items = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if not _excluded_dir(d))
        for name in sorted(filenames):
            if _excluded_file(name):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            if rel.startswith("tools/") and rel.endswith(".zip"):
                continue
            items.append((full, rel))
    items.sort(key=lambda pair: pair[1])
    return items


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d")
    zip_name = "heshu-hs-src-%s-%s-b%s-%s.zip" % (
        version.PC_VERSION, version.ANDROID_VERSION,
        version.VERSION_CODE, stamp)
    zip_path = os.path.join(out_dir, zip_name)

    items = collect_files()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for full, rel in items:
            zf.write(full, rel)

    checksum = sha256_of(zip_path)
    sums_path = os.path.join(out_dir, "SHA256SUMS")
    with open(sums_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("%s  %s\n" % (checksum, zip_name))

    print("已打包 %d 个文件" % len(items))
    print("ZIP: %s" % zip_path)
    print("SHA256SUMS: %s" % sums_path)
    print("SHA-256: %s" % checksum)
    return zip_path, sums_path


def main():
    parser = argparse.ArgumentParser(description="导出工作副本 zip 并生成 SHA256SUMS")
    parser.add_argument("--out", default=os.path.dirname(ROOT),
                        help="输出目录，默认为工作副本上一级目录")
    args = parser.parse_args()
    build(os.path.abspath(args.out))


if __name__ == "__main__":
    main()
