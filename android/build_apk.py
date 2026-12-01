# -*- coding: utf-8 -*-
r"""
Android APK 手工构建脚本（不依赖 Gradle / Android Studio）

为什么手工构建
--------------
本项目只需要一个不依赖 AndroidX 的轻量 App。Gradle 方案要下载 130MB Gradle
加数百 MB 的 AGP 依赖，在这台机器上实测网络限速严重、反复失败。
而 aapt2 / javac / d8 / apksigner 这几个工具在 Android SDK + JDK 里已经具备，
直接串起来用，构建过程完全可控、可复现。

构建流程
--------
  1. aapt2 compile   编译资源为 .flat
  2. aapt2 link      链接成基础 APK 并生成 R.java
  3. javac           编译 Java 源码 + R.java
  4. d8              把 .class 转成 classes.dex
  5. 合并            classes.dex 塞进基础 APK
  6. zipalign        4 字节对齐
  7. apksigner       签名（本机 ~/.heshu 开发密钥；缺失时需显式 --new-key）
  8. apksigner verify 校验签名

用法
----
    python build_apk.py            # 完整构建
    python build_apk.py --clean    # 清理后构建
    python build_apk.py --new-key  # 首次生成开发密钥（~/.heshu，不入库）
"""

import os
import sys
import glob
import shutil
import zipfile
import subprocess
import argparse
import re

# ==================== 路径配置 ====================

# 构建机必须显式提供环境变量，避免把作者本机路径写进脚本
JDK_HOME = os.environ.get("JAVA_HOME", "")
SDK_ROOT = (os.environ.get("ANDROID_SDK_ROOT")
            or os.environ.get("ANDROID_HOME")
            or "")
BUILD_TOOLS = os.path.join(SDK_ROOT, "build-tools", "34.0.0")
ANDROID_JAR = os.path.join(SDK_ROOT, "platforms", "android-34", "android.jar")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(PROJECT_DIR, "AndroidManifest.xml")
RES_DIR = os.path.join(PROJECT_DIR, "res")
SRC_DIR = os.path.join(PROJECT_DIR, "src")
LIBS_DIR = os.path.join(PROJECT_DIR, "libs")
BUILD_DIR = os.path.join(PROJECT_DIR, "build")

# 签名密钥策略
# ------------
# · 官方 Release：只从 GitHub Actions 环境 release 的 Secrets 注入
#   （HS_KEYSTORE_B64 = keystore 的 base64；HS_KS_PASS = 口令；HS_KS_ALIAS 可选）。
#   base64 只在构建时解码到系统临时目录，签名完成后立即删除；私钥绝不入库、
#   不入包、不上传 artifact、不打印。
# · 本地开发：密钥不入库，默认放在用户目录 ~/.heshu/dev.jks（口令 ~/.heshu/dev.pass）。
#   首次使用显式运行 --new-key 生成；开发包强制 .dev 包名，不能覆盖官方包。
_DEV_KEY_DIR = os.path.join(os.path.expanduser("~"), ".heshu")
_DEV_KEY = (os.environ.get("HS_DEV_KEYSTORE")
            or os.path.join(_DEV_KEY_DIR, "dev.jks"))
_DEV_PASS_FILE = (os.environ.get("HS_DEV_PASS_FILE")
                  or os.path.join(_DEV_KEY_DIR, "dev.pass"))
_RELEASE_KEY_B64 = (os.environ.get("HS_KEYSTORE_B64") or "").strip()
_RELEASE_KEY_PATH = (os.environ.get("HS_KEYSTORE") or "").strip()
_RELEASE_PASS = os.environ.get("HS_KS_PASS") or ""
_IS_RELEASE = bool((_RELEASE_KEY_B64 or _RELEASE_KEY_PATH) and _RELEASE_PASS)

_TEMP_KEYSTORE = ""
if _IS_RELEASE:
    KEYSTORE = _RELEASE_KEY_PATH
    KS_ALIAS = os.environ.get("HS_KS_ALIAS", "heshu")
else:
    KEYSTORE = _DEV_KEY
    KS_ALIAS = os.environ.get("HS_DEV_KS_ALIAS", "heshu")
KS_CN = "HeShu HS"
KS_ORG = "HeShu"
_ALLOW_NEW_KEY = False


def _keystore_password():
    """发布构建只接受 HS_KS_PASS；开发构建读取用户目录口令或显式生成。"""
    if _IS_RELEASE:
        if not _RELEASE_PASS:
            raise SystemExit("官方构建缺少 HS_KS_PASS")
        return _RELEASE_PASS
    env_pass = os.environ.get("HS_DEV_KS_PASS") or os.environ.get("HS_KS_PASS")
    if env_pass:
        return env_pass
    if os.path.isfile(_DEV_PASS_FILE):
        with open(_DEV_PASS_FILE, "r", encoding="utf-8") as f:
            value = f.read().strip()
        if value:
            return value
    if _ALLOW_NEW_KEY:
        import secrets
        value = secrets.token_urlsafe(32)
        os.makedirs(os.path.dirname(_DEV_PASS_FILE), exist_ok=True)
        with open(_DEV_PASS_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(value + "\n")
        try:
            os.chmod(_DEV_PASS_FILE, 0o600)
        except Exception:
            pass
        return value
    raise SystemExit(
        "缺少开发签名密钥 %s。\n"
        "密钥不入库；首次使用请显式生成：\n"
        "    python android/build_apk.py --new-key\n"
        "生成位置：%s（口令：%s）" % (KEYSTORE, _DEV_KEY_DIR, _DEV_PASS_FILE))


KS_PASS = ""

MIN_SDK = "24"
TARGET_SDK = "34"
# 版本单一常量：manifest versionName / versionCode 与 R.string.app_version 均由这里生成
APP_VERSION = "3.0.0"
VERSION_CODE = "17"
APP_PACKAGE = "io.heshu.hs" if _IS_RELEASE else "io.heshu.hs.dev"
APP_LABEL = "合枢 HS" if _IS_RELEASE else "合枢 HS Dev"
OUT_APK = os.path.join(PROJECT_DIR,
                       "合枢HS.apk" if _IS_RELEASE else "合枢HS-dev.apk")

AAPT2 = os.path.join(BUILD_TOOLS, "aapt2.exe")
D8 = os.path.join(BUILD_TOOLS, "d8.bat")
APKSIGNER = os.path.join(BUILD_TOOLS, "apksigner.bat")
ZIPALIGN = os.path.join(BUILD_TOOLS, "zipalign.exe")
JAVAC = os.path.join(JDK_HOME, "bin", "javac.exe")
KEYTOOL = os.path.join(JDK_HOME, "bin", "keytool.exe")


def log(msg):
    print(msg, flush=True)


def setup_env():
    """
    构建工具（d8.bat / apksigner.bat 等）是批处理脚本，内部依赖 JAVA_HOME。
    当前进程若没有该变量会直接失败，所以这里显式注入。
    """
    os.environ["JAVA_HOME"] = JDK_HOME
    java_bin = os.path.join(JDK_HOME, "bin")
    path = os.environ.get("PATH", "")
    if java_bin.lower() not in path.lower():
        os.environ["PATH"] = java_bin + os.pathsep + path
    os.environ["ANDROID_HOME"] = SDK_ROOT
    os.environ["ANDROID_SDK_ROOT"] = SDK_ROOT


def _mask_cmd(cmd):
    """日志中隐藏签名口令，避免 CI 日志泄密"""
    hidden = False
    out = []
    for part in cmd:
        if hidden:
            out.append("******")
            hidden = False
            continue
        out.append(part)
        if part in ("-storepass", "-keypass", "--ks-pass", "--key-pass"):
            hidden = True
    return out


def run(cmd, cwd=None, allow_fail=False):
    """执行命令，失败时打印完整输出"""
    log("  > " + " ".join(os.path.basename(c) if i == 0 else c
                         for i, c in enumerate(_mask_cmd(cmd))))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True)

    def _dec(raw):
        """JDK 工具在中文系统上输出 GBK，需做编码兜底"""
        if not raw:
            return ""
        for enc in ("utf-8", "gbk", "latin-1"):
            try:
                return raw.decode(enc)
            except (UnicodeDecodeError, Exception):
                continue
        return raw.decode("utf-8", errors="ignore")

    out = _dec(proc.stdout)
    err = _dec(proc.stderr)
    if proc.returncode != 0 and not allow_fail:
        log("  [失败] 退出码 %d" % proc.returncode)
        if out.strip():
            log("  --- stdout ---\n" + out[-3000:])
        if err.strip():
            log("  --- stderr ---\n" + err[-3000:])
        raise SystemExit(1)
    if out.strip() and proc.returncode == 0 and len(out) < 800:
        log("    " + out.strip()[:800])
    return out, err, proc.returncode


def check_tools():
    """检查构建所需工具是否齐全"""
    if not JDK_HOME:
        log("请设置 JAVA_HOME 指向 JDK 17（当前为空）")
        raise SystemExit(1)
    if not SDK_ROOT:
        log("请设置 ANDROID_SDK_ROOT 或 ANDROID_HOME（当前为空）")
        raise SystemExit(1)
    required = {
        "aapt2": AAPT2, "d8": D8, "apksigner": APKSIGNER,
        "zipalign": ZIPALIGN, "javac": JAVAC, "keytool": KEYTOOL,
        "android.jar": ANDROID_JAR,
    }
    missing = [k for k, v in required.items() if not os.path.exists(v)]
    if missing:
        log("缺少构建工具: " + ", ".join(missing))
        SystemExit(1)
    log("构建工具检查通过")


def clean():
    for d in (BUILD_DIR,):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
    for name in ("合枢HS.apk", "合枢HS-dev.apk"):
        f = os.path.join(PROJECT_DIR, name)
        if os.path.exists(f):
            os.remove(f)
    log("已清理 build 目录与旧 APK")


def prepare_version(build_dir):
    """从 APP_VERSION 单一常量生成 manifest 与 version.xml 资源"""
    gen_res = os.path.join(build_dir, "gen_res", "values")
    os.makedirs(gen_res, exist_ok=True)
    version_xml = os.path.join(gen_res, "version.xml")
    with open(version_xml, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n'
                '<resources>\n'
                '    <string name="app_version">%s</string>\n'
                '</resources>\n' % APP_VERSION)
    with open(MANIFEST, "r", encoding="utf-8") as f:
        manifest = f.read()
    manifest = re.sub(r'package="[^"]*"',
                      'package="%s"' % APP_PACKAGE, manifest, count=1)
    manifest = re.sub(r'android:versionCode="[^"]*"',
                      'android:versionCode="%s"' % VERSION_CODE, manifest)
    manifest = re.sub(r'android:versionName="[^"]*"',
                      'android:versionName="%s"' % APP_VERSION, manifest)
    linked_manifest = os.path.join(build_dir, "AndroidManifest.xml")
    with open(linked_manifest, "w", encoding="utf-8") as f:
        f.write(manifest)
    return version_xml, linked_manifest


def _cleanup_temp_keystore():
    """删除构建期临时解码出来的发布密钥。"""
    global _TEMP_KEYSTORE
    if _TEMP_KEYSTORE:
        shutil.rmtree(os.path.dirname(_TEMP_KEYSTORE), ignore_errors=True)
        _TEMP_KEYSTORE = ""


def ensure_keystore():
    """准备签名密钥。

    官方构建：从 HS_KEYSTORE_B64（环境 Secret）临时解码到系统临时目录，
    或使用 HS_KEYSTORE 指向的文件；缺失时直接失败，绝不生成新密钥。
    开发构建：使用 ~/.heshu/dev.jks；只有显式 --new-key 才生成。
    """
    global KEYSTORE, _TEMP_KEYSTORE
    if _IS_RELEASE:
        if _RELEASE_KEY_PATH:
            KEYSTORE = _RELEASE_KEY_PATH
            if not os.path.isfile(KEYSTORE):
                raise SystemExit("HS_KEYSTORE 指向的文件不存在")
            return
        if not _RELEASE_KEY_B64:
            raise SystemExit(
                "官方构建缺少签名密钥：请在 release 环境配置 "
                "HS_KEYSTORE_B64 与 HS_KS_PASS")
        import base64
        import tempfile
        try:
            raw = base64.b64decode(_RELEASE_KEY_B64, validate=True)
        except Exception:
            raise SystemExit("HS_KEYSTORE_B64 不是合法的 base64 数据")
        tmpdir = tempfile.mkdtemp(prefix="hs-release-ks-")
        KEYSTORE = os.path.join(tmpdir, "release.jks")
        with open(KEYSTORE, "wb") as f:
            f.write(raw)
        try:
            os.chmod(KEYSTORE, 0o600)
        except Exception:
            pass
        _TEMP_KEYSTORE = KEYSTORE
        return
    if os.path.exists(KEYSTORE):
        return
    if not _ALLOW_NEW_KEY:
        raise SystemExit(
            "缺少开发签名密钥 %s。\n"
            "首次使用请运行：python android/build_apk.py --new-key" % KEYSTORE)
    log("[0/8] 生成新的开发签名密钥（仅本机，不入库）...")
    os.makedirs(os.path.dirname(KEYSTORE), exist_ok=True)
    # 口令通过环境变量传给 keytool，不进入命令行
    os.environ["HS_KS_PASS"] = KS_PASS
    run([KEYTOOL, "-genkeypair", "-v",
         "-keystore", KEYSTORE,
         "-storetype", "PKCS12",
         "-alias", KS_ALIAS,
         "-keyalg", "RSA", "-keysize", "3072", "-validity", "10000",
         "-storepass:env", "HS_KS_PASS",
         "-keypass:env", "HS_KS_PASS",
         "-dname", "CN=%s, OU=Dev, O=%s, L=CN, ST=CN, C=CN" % (KS_CN, KS_ORG)])
    try:
        os.chmod(KEYSTORE, 0o600)
    except Exception:
        pass


def build():
    if not os.path.isdir(RES_DIR):
        log("找不到 res 目录")
        raise SystemExit(1)

    os.makedirs(BUILD_DIR, exist_ok=True)
    res_zip = os.path.join(BUILD_DIR, "resources.zip")
    gen_res_zip = os.path.join(BUILD_DIR, "gen_resources.zip")
    version_xml, linked_manifest = prepare_version(BUILD_DIR)
    base_apk = os.path.join(BUILD_DIR, "base.apk")
    gen_dir = os.path.join(BUILD_DIR, "gen")
    classes_dir = os.path.join(BUILD_DIR, "classes")
    dex_dir = os.path.join(BUILD_DIR, "dex")
    unaligned = os.path.join(BUILD_DIR, "unaligned.apk")
    aligned = os.path.join(BUILD_DIR, "aligned.apk")
    for d in (gen_dir, classes_dir, dex_dir):
        os.makedirs(d, exist_ok=True)

    # ---- 1. 编译资源 ----
    log("[1/8] aapt2 compile ...")
    run([AAPT2, "compile", "--dir", RES_DIR, "-o", res_zip])
    run([AAPT2, "compile", "--dir", os.path.dirname(os.path.dirname(version_xml)),
         "-o", gen_res_zip])

    # ---- 2. 链接资源 + 生成 R.java ----
    log("[2/8] aapt2 link ...")
    run([AAPT2, "link",
         "-o", base_apk,
         "-I", ANDROID_JAR,
         "--manifest", linked_manifest,
         "-R", res_zip,
         "-R", gen_res_zip,
         "--java", gen_dir,
         # 开发包 manifest package 带 .dev 后缀，但 Java 源码包名仍是 io.heshu.hs；
         # 固定 R 的生成包，避免源码里 unqualified R 解析失败。
         "--custom-package", "io.heshu.hs",
         "--min-sdk-version", MIN_SDK,
         "--target-sdk-version", TARGET_SDK,
         "--auto-add-overlay"])

    # ---- 3. 编译 Java ----
    log("[3/8] javac 编译 ...")
    sources = glob.glob(os.path.join(gen_dir, "**", "*.java"), recursive=True)
    sources += glob.glob(os.path.join(SRC_DIR, "**", "*.java"), recursive=True)
    if not sources:
        log("没有找到 Java 源码")
        raise SystemExit(1)
    log("    源文件 %d 个" % len(sources))
    jars = sorted(glob.glob(os.path.join(LIBS_DIR, "*.jar")))
    if not jars:
        log("缺少 android/libs/*.jar（应用内扫码需要 ZXing core）")
        raise SystemExit(1)
    classpath = os.pathsep.join([ANDROID_JAR] + jars)
    arg_file = os.path.join(BUILD_DIR, "sources.txt")
    with open(arg_file, "w", encoding="utf-8") as f:
        for s in sources:
            f.write('"%s"\n' % s.replace("\\", "\\\\"))
    # 注意：JDK 17 在 -source/-target >= 9 时不允许再用 -boot-class-path，
    # 而 Android 必须把 android.jar 当作引导类路径。因此这里用 8（JDK 17 仍支持），
    # 这也是 AGP 传统构建方式的等价做法。
    run([JAVAC, "-encoding", "UTF-8", "-source", "8", "-target", "8",
         "-bootclasspath", ANDROID_JAR,
         "-classpath", classpath,
         "-nowarn",
         "-d", classes_dir,
         "@" + arg_file])

    # ---- 4. d8 生成 dex ----
    log("[4/8] d8 生成 classes.dex ...")
    class_files = glob.glob(os.path.join(classes_dir, "**", "*.class"), recursive=True)
    if not class_files:
        log("没有编译出 class 文件")
        raise SystemExit(1)
    log("    class 文件 %d 个" % len(class_files))
    # 直接用命令行传所有 .class 会超过 Windows 的 32K 命令行上限。
    # 先打成一个 jar，再让 d8 处理单个输入，避免随功能增加再次爆掉。
    classes_jar = os.path.join(BUILD_DIR, "classes.jar")
    with zipfile.ZipFile(classes_jar, "w", zipfile.ZIP_DEFLATED) as z:
        for c in class_files:
            arc = os.path.relpath(c, classes_dir).replace("\\", "/")
            z.write(c, arc)
    d8_cmd = [D8, "--lib", ANDROID_JAR, "--min-api", MIN_SDK,
              "--output", dex_dir, classes_jar] + jars
    run(d8_cmd)

    dex_file = os.path.join(dex_dir, "classes.dex")
    if not os.path.exists(dex_file):
        log("d8 未生成 classes.dex")
        raise SystemExit(1)

    # ---- 5. 合并 dex 到 APK ----
    log("[5/8] 合并 classes.dex 到 APK ...")
    shutil.copyfile(base_apk, unaligned)
    with zipfile.ZipFile(unaligned, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(dex_file, "classes.dex")
    log("    classes.dex %.1f KB" % (os.path.getsize(dex_file) / 1024.0))

    # ---- 6. 对齐 ----
    log("[6/8] zipalign ...")
    run([ZIPALIGN, "-f", "4", unaligned, aligned])

    # ---- 7. 签名 ----
    log("[7/8] apksigner 签名 ...")
    # apksigner 是 JVM 程序：非中文系统上 JVM 的文件名编码（sun.jnu.encoding）
    # 表示不了中文路径，直接输出到「合枢HS.apk」会报 "Bad pathname"。
    # 因此先写 ASCII 临时文件，最后再用 Python（Unicode API）改名。
    signed = os.path.join(BUILD_DIR, "signed.apk")
    # 口令通过环境变量传给 apksigner（env:），不进入命令行/构建日志
    os.environ["HS_KS_PASS"] = KS_PASS
    run([APKSIGNER, "sign",
         "--ks", KEYSTORE,
         "--ks-pass", "env:HS_KS_PASS",
         "--key-pass", "env:HS_KS_PASS",
         "--ks-key-alias", KS_ALIAS,
         "--min-sdk-version", MIN_SDK,
         # 同时打 v1(JAR) 与 v2/v3：部分 ROM 的安装器只认 v1，
         # 只有 v2/v3 时会报「解析软件包时出现问题 / packageInfo is null」。
         "--v1-signing-enabled", "true",
         "--v2-signing-enabled", "true",
         "--v3-signing-enabled", "true",
         "--out", signed,
         aligned])

    # ---- 8. 校验 ----
    log("[8/8] 校验签名 ...")
    out, err, rc = run([APKSIGNER, "verify", "--verbose", signed], allow_fail=True)
    if rc != 0:
        log("  签名校验失败:\n" + (err or out)[-1500:])
        raise SystemExit(1)
    for line in (out or "").splitlines():
        if any(k in line for k in ("Verifies", "v1", "v2", "v3", "Number of signers")):
            log("    " + line.strip())

    # 公布签名证书 SHA-256 指纹（Release 附件），便于用户核对官方包
    cert_out, _cert_err, _cert_rc = run(
        [APKSIGNER, "verify", "--print-certs", signed], allow_fail=True)
    fingerprint = ""
    for line in (cert_out or "").splitlines():
        low = line.lower()
        if "sha-256" in low and "certificate" in low:
            fingerprint = line.split(":", 1)[-1].strip()
            break
    cert_path = os.path.join(PROJECT_DIR, "APK-CERT-SHA256.txt")
    try:
        with open(cert_path, "w", encoding="ascii") as f:
            f.write("package=%s\nmode=%s\nsha256=%s\n"
                    % (APP_PACKAGE, "release" if _IS_RELEASE else "dev",
                       fingerprint or "unknown"))
    except Exception:
        pass
    os.replace(signed, OUT_APK)
    # 签名完成即删除临时密钥；失败路径由 main() 的 finally 兜底
    _cleanup_temp_keystore()

    size_mb = os.path.getsize(OUT_APK) / (1024.0 * 1024.0)
    log("")
    log("=" * 56)
    log("构建成功: %s" % OUT_APK)
    log("APK 大小: %.2f MB" % size_mb)
    log("签名模式: %s（%s）" % (
        "官方" if _IS_RELEASE else "开发", APP_PACKAGE))
    if fingerprint:
        log("证书 SHA-256: %s" % fingerprint)
    log("=" * 56)


def main():
    global _ALLOW_NEW_KEY, KS_PASS
    ap = argparse.ArgumentParser(description="手工构建 Android APK")
    ap.add_argument("--clean", action="store_true", help="构建前清理")
    ap.add_argument("--new-key", action="store_true",
                    help="在 ~/.heshu 生成新的开发签名密钥（不入库）")
    args = ap.parse_args()
    _ALLOW_NEW_KEY = bool(args.new_key)
    KS_PASS = _keystore_password()

    log("=" * 56)
    log("%s APK 构建（%s）" % (APP_LABEL, APP_PACKAGE))
    log("版本 %s / versionCode %s" % (APP_VERSION, VERSION_CODE))
    log("=" * 56)
    setup_env()
    check_tools()
    if args.clean:
        clean()
    try:
        ensure_keystore()
        build()
    finally:
        _cleanup_temp_keystore()


if __name__ == "__main__":
    main()
