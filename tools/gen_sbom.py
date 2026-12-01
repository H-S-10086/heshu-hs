# -*- coding: utf-8 -*-
"""生成 CycloneDX 1.4 最小 SBOM（JSON）。

为什么需要 SBOM：清理工具能删文件、能常驻后台，用户与审计方需要一份
"这个二进制里到底有什么"的机器可读清单。PC 端零第三方运行时依赖；
Android 端仅内置 ZXing core 用于应用内扫码（Apache-2.0）。

用法：

    python tools/gen_sbom.py                          # 输出 sbom.cdx.json
    python tools/gen_sbom.py --out build/sbom.cdx.json
    python tools/gen_sbom.py --artifact dist/合枢HS/合枢HS.exe \
                             --artifact android/合枢HS.apk

输出内容：
  - 主组件（application）：合枢 HS + version.py 里的版本 + purl
  - 产物组件（file）：给定文件或自动发现的 dist/*.exe、android/*.apk 的 SHA-256
  - 供应链声明：PC 端 runtime_dependencies = none；Android 仅依赖 ZXing core
    （CycloneDX 中单独登记为 library 组件）

序列号用 uuid5(NAMESPACE_URL, "heshu-hs@<version>") 派生，
同版本重复生成得到同一 serialNumber，方便对比与去重。
"""

import os
import sys
import json
import uuid
import hashlib
import argparse
import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import version  # noqa: E402

SPEC_VERSION = "1.4"
SUPPLIER = "H-S-10086"
APP_NAME = "heshu-hs"

# 自动发现的候选产物（相对仓库根目录的 glob 目录 + 后缀）
DEFAULT_ARTIFACT_DIRS = (
    ("dist/合枢HS", (".exe",)),
    ("installer_output", (".exe",)),
    ("android", (".apk",)),
)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return path.replace(os.sep, "/")


def discover_artifacts():
    found = []
    for folder, suffixes in DEFAULT_ARTIFACT_DIRS:
        base = os.path.join(ROOT, folder)
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if name.lower().endswith(suffixes):
                found.append(os.path.join(base, name))
    return found


def app_component():
    return {
        "type": "application",
        "bom-ref": "pkg:generic/%s@%s" % (APP_NAME, version.PC_VERSION),
        "supplier": {"name": SUPPLIER},
        "name": APP_NAME,
        "version": version.PC_VERSION,
        "description": "合枢 HS - 开源 Windows 清理与设备协同工具（零遥测）",
        "licenses": [{"license": {"id": "Apache-2.0"}}],
        "purl": "pkg:generic/%s@%s" % (APP_NAME, version.PC_VERSION),
        "externalReferences": [
            {"type": "website",
             "url": "https://github.com/H-S-10086/heshu-hs"},
            {"type": "vcs",
             "url": "https://github.com/H-S-10086/heshu-hs.git"},
        ],
        "properties": [
            {"name": "hs:pc_version", "value": version.PC_VERSION},
            {"name": "hs:android_version", "value": version.ANDROID_VERSION},
            {"name": "hs:version_code", "value": str(version.VERSION_CODE)},
            {"name": "hs:release_channel",
             "value": getattr(version, "RELEASE_CHANNEL", "stable")},
            {"name": "hs:runtime_dependencies", "value": "none (stdlib only)"},            {"name": "hs:telemetry", "value": "none"},
        ],
    }


def file_component(path):
    digest = sha256_of(path)
    rel = _rel(path)
    return {
        "type": "file",
        "bom-ref": "file:%s" % rel,
        "name": os.path.basename(path),
        "version": version.PC_VERSION,
        "hashes": [{"alg": "SHA-256", "content": digest}],
        "properties": [
            {"name": "hs:path", "value": rel},
            {"name": "hs:bytes", "value": str(os.path.getsize(path))},
        ],
    }


def android_component():
    """Android 端作为独立组件登记（与 PC 成对发布）。"""
    return {
        "type": "application",
        "bom-ref": "pkg:apk/%s@%s?arch=universal" % ("io.heshu.hs", version.ANDROID_VERSION),
        "supplier": {"name": SUPPLIER},
        "name": "heshu-hs-android",
        "version": version.ANDROID_VERSION,
        "description": "合枢 HS Android 客户端（原生 Java，仅扫码使用 ZXing）",
        "licenses": [{"license": {"id": "Apache-2.0"}}],
        "purl": "pkg:apk/io.heshu.hs@%s" % version.ANDROID_VERSION,
        "properties": [
            {"name": "hs:version_code", "value": str(version.VERSION_CODE)},
            {"name": "hs:min_sdk", "value": "24"},
            {"name": "hs:target_sdk", "value": "34"},
        ],
    }


def zxing_component():
    """Android 应用内扫码使用的 ZXing core（唯一第三方库）。"""
    return {
        "type": "library",
        "bom-ref": "pkg:maven/com.google.zxing/core@3.5.3",
        "supplier": {"name": "ZXing"},
        "name": "zxing-core",
        "version": "3.5.3",
        "description": "Android 应用内二维码扫描（仅解码，不联网）",
        "licenses": [{"license": {"id": "Apache-2.0"}}],
        "purl": "pkg:maven/com.google.zxing/core@3.5.3",
    }


def build_bom(artifacts=None):
    artifacts = list(artifacts or discover_artifacts())
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    components = [app_component(), android_component(), zxing_component()]
    components.extend(file_component(p) for p in artifacts)

    android_ref = "pkg:apk/io.heshu.hs@%s?arch=universal" % version.ANDROID_VERSION
    zxing_ref = "pkg:maven/com.google.zxing/core@3.5.3"

    serial = uuid.uuid5(
        uuid.NAMESPACE_URL,
        "%s@%s+%s" % (APP_NAME, version.PC_VERSION, version.ANDROID_VERSION))

    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": "urn:uuid:%s" % serial,
        "version": 1,
        "metadata": {
            "timestamp": now,
            "tools": [{
                "vendor": SUPPLIER,
                "name": "tools/gen_sbom.py",
                "version": "1",
            }],
            "component": app_component(),
            "supplier": {"name": SUPPLIER},
            "properties": [
                {"name": "hs:license", "value": "Apache-2.0"},
                {"name": "hs:trademark", "value": "合枢 HS / HeShu HS (see TRADEMARK.md)"},
                {"name": "hs:privacy", "value": "zero telemetry (see PRIVACY.md)"},
            ],
        },
        "components": components,
        "dependencies": [
            {"ref": "pkg:generic/%s@%s" % (APP_NAME, version.PC_VERSION),
             "dependsOn": []},
            {"ref": android_ref, "dependsOn": [zxing_ref]},
            {"ref": zxing_ref, "dependsOn": []},
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成 CycloneDX 1.4 SBOM")
    parser.add_argument("--out", default=os.path.join(ROOT, "sbom.cdx.json"),
                        help="输出路径，默认仓库根目录 sbom.cdx.json")
    parser.add_argument("--artifact", action="append", default=[],
                        help="显式登记产物路径，可重复；缺省自动发现 dist/*.exe 等")
    parser.add_argument("--indent", type=int, default=2, help="JSON 缩进，默认 2")
    args = parser.parse_args(argv)

    artifacts = [os.path.abspath(p) for p in args.artifact]
    artifacts = [p for p in artifacts if os.path.isfile(p)]
    bom = build_bom(artifacts)

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(bom, f, ensure_ascii=False, indent=args.indent, sort_keys=False)
        f.write("\n")

    print("SBOM: %s" % out)
    print("版本: PC %s / Android %s (versionCode %s)"
          % (version.PC_VERSION, version.ANDROID_VERSION, version.VERSION_CODE))
    print("组件数: %d（含 %d 个产物）" % (len(bom["components"]), len(artifacts)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
