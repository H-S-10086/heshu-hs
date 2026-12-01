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
  7. apksigner       签名（复用固定密钥；缺失时拒绝构建，需显式 --new-key）
  8. apksigner verify 校验签名

用法
----
    python build_apk.py            # 完整构建
    python build_apk.py --clean    # 清理后构建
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

# 开源环境优先读标准环境变量，找不到再回退到作者机器的默认路径
JDK_HOME = (os.environ.get("JAVA_HOME")
            or r"C:\Program Files\Microsoft\jdk-17.0.21.102-hotspot")
SDK_ROOT = (os.environ.get("ANDROID_SDK_ROOT")
            or os.environ.get("ANDROID_HOME")
            or r"E:\Android\Sdk")
BUILD_TOOLS = os.path.join(SDK_ROOT, "build-tools", "34.0.0")
ANDROID_JAR = os.path.join(SDK_ROOT, "platforms", "android-34", "android.jar")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(PROJECT_DIR, "AndroidManifest.xml")
RES_DIR = os.path.join(PROJECT_DIR, "res")
SRC_DIR = os.path.join(PROJECT_DIR, "src")
LIBS_DIR = os.path.join(PROJECT_DIR, "libs")
BUILD_DIR = os.path.join(PROJECT_DIR, "build")
OUT_APK = os.path.join(PROJECT_DIR, "合枢HS.apk")

# 签名密钥策略：Android 强制要求 APK 签名，且覆盖安装必须使用同一把密钥。
# 为了让开源构建/更新可复现，项目内置一把固定的公开开发密钥（android/keystore/），
# 任何 clone 构建出的 APK 签名都一致；它不是商店发布密钥，不能用于上架。
# 缺失时拒绝构建，只有显式 --new-key 才会生成（会导致旧版无法覆盖安装）。
_TRACKED_KEY = os.path.join(PROJECT_DIR, "keystore", "heshu-dev.jks")
_TRACKED_PASS = os.path.join(PROJECT_DIR, "keystore", "heshu-dev.pass")
KEYSTORE = os.environ.get("HS_KEYSTORE") or (
    _TRACKED_KEY if os.path.isfile(_TRACKED_KEY)
    else os.path.join(PROJECT_DIR, "cleanmaster.keystore"))
KS_ALIAS = os.environ.get("HS_KS_ALIAS", "cleanmaster")
KS_CN = "HeShu HS"
KS_ORG = "HeShu"
_PASS_FILE = _TRACKED_PASS if os.path.isfile(_TRACKED_PASS) else os.path.join(
    PROJECT_DIR, ".dev_keystore_pass")
_ALLOW_NEW_KEY = False


def _keystore_password():
    """口令只来自环境变量或本机 gitignored 文件；缺失时拒绝构建。"""
    env_pass = os.environ.get("HS_KS_PASS")
    if env_pass:
        return env_pass
    if os.environ.get("HS_KEYSTORE") and not env_pass:
        raise SystemExit("发布构建必须通过 HS_KS_PASS 提供签名口令")
    if os.path.isfile(_PASS_FILE):
        with open(_PASS_FILE, "r", encoding="utf-8") as f:
            value = f.read().strip()
        if value:
            return value
    if _ALLOW_NEW_KEY:
        import secrets
        value = secrets.token_urlsafe(24)
        with open(_PASS_FILE, "w", encoding="utf-8") as f:
            f.write(value)
        try:
            os.chmod(_PASS_FILE, 0o600)
        except Exception:
            pass
        return value
    raise SystemExit(
        "缺少签名口令文件 %s。\n"
        "为避免覆盖安装失败，构建脚本不会自动生成新口令。\n"
        "如确实要新建密钥，请显式运行：python build_apk.py --new-key" % _PASS_FILE)


KS_PASS = ""

MIN_SDK = "24"
TARGET_SDK = "34"
# 版本单一常量：manifest versionName / versionCode 与 R.string.app_version 均由这里生成
APP_VERSION = "3.0.0"
VERSION_CODE = "17"
APP_PACKAGE = "io.heshu.hs"
APP_LABEL = "合枢 HS"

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


def run(cmd, cwd=None, allow_fail=False):
    """执行命令，失败时打印完整输出"""
    log("  > " + " ".join(os.path.basename(c) if i == 0 else c
                         for i, c in enumerate(cmd)))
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
    for f in (OUT_APK,):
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


def ensure_keystore():
    """复用既有签名密钥；只有显式 --new-key 才生成（会破坏覆盖升级）。"""
    if os.path.exists(KEYSTORE):
        return
    if not _ALLOW_NEW_KEY:
        raise SystemExit(
            "缺少签名密钥 %s。\n"
            "Android 覆盖安装要求签名一致；自动换钥会让旧版无法升级。\n"
            "请找回旧密钥，或确认要放弃旧版后运行：python build_apk.py --new-key" % KEYSTORE)
    log("[0/8] 生成新的签名密钥（注意：旧版将无法覆盖安装）...")
    run([KEYTOOL, "-genkeypair", "-v",
         "-keystore", KEYSTORE,
         "-alias", KS_ALIAS,
         "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
         "-storepass", KS_PASS, "-keypass", KS_PASS,
         "-dname", "CN=%s, OU=Dev, O=%s, L=CN, ST=CN, C=CN" % (KS_CN, KS_ORG)])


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
    run([APKSIGNER, "sign",
         "--ks", KEYSTORE,
         "--ks-pass", "pass:" + KS_PASS,
         "--key-pass", "pass:" + KS_PASS,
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
    os.replace(signed, OUT_APK)

    size_mb = os.path.getsize(OUT_APK) / (1024.0 * 1024.0)
    log("")
    log("=" * 56)
    log("构建成功: %s" % OUT_APK)
    log("APK 大小: %.2f MB" % size_mb)
    log("=" * 56)


def main():
    global _ALLOW_NEW_KEY, KS_PASS
    ap = argparse.ArgumentParser(description="手工构建 Android APK")
    ap.add_argument("--clean", action="store_true", help="构建前清理")
    ap.add_argument("--new-key", action="store_true",
                    help="显式生成新签名密钥（旧版将无法覆盖安装）")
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
    ensure_keystore()
    build()


if __name__ == "__main__":
    main()
