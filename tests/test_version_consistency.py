# -*- coding: utf-8 -*-
"""版本一致性与文档完整性守卫。

报告曾指出 README / installer / AndroidManifest / 界面版本号会随迭代漂移。
这里把「同一版本必须处处一致」变成可被 CI 机器验证的约束，并以 version.py
作为唯一基准源（界面层直接 `from version import PC_VERSION`，不参与字面值比对）。

校验面：
  - README.md 的版本行
  - docs/index.md 的版本行
  - installer.iss 的 MyAppVersion（以及兼容升级依赖的 AppId / exe 名）
  - android/AndroidManifest.xml 的 versionName / versionCode
  - CHANGELOG.md 顶部的版本条目（含 Android 版本与 versionCode）
  - .github/ISSUE_TEMPLATE/bug_report.yml 的示例版本
  - android/build_apk.py 的 APP_VERSION / VERSION_CODE 常量
  - res/values/version.xml（若存在）

另外三组守卫：
  - 许可证与品牌：LICENSE 必须是 Apache-2.0，README 不得再宣称 MIT
  - 文档站结构：mkdocs.yml 里登记的页面必须存在
  - 文档链接：仓库内相对链接必须指向真实文件（外链与纯锚点跳过）
"""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import version  # noqa: E402  (必须在 ROOT 注入 sys.path 之后导入)

PC = version.PC_VERSION
ANDROID = version.ANDROID_VERSION
CODE = str(version.VERSION_CODE)

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
# README 用「电脑端」、docs/index 用「PC」，两种写法都接受
PAIR_RE = re.compile(
    r"(?:电脑端|PC)\s*(\d+\.\d+\.\d+)\s*/\s*Android\s*(\d+\.\d+\.\d+)"
    r"（versionCode\s*(\d+)）"
)
CHANGELOG_HEAD_RE = re.compile(r"^##\s*\[(\d+\.\d+\.\d+)\]", re.MULTILINE)

# 文档站必须存在的页面（验收清单，缺一个就算回归）
REQUIRED_DOCS = (
    "index.md",
    "user-guide.md",
    "admin-guide.md",
    "architecture.md",
    "threat-model.md",
    "protocol.md",
    "rules-format.md",
    "troubleshooting.md",
    "faq.md",
    os.path.join("adr", "index.md"),
    os.path.join("adr", "0001-open-source-license.md"),
    os.path.join("adr", "0002-custom-crypto.md"),
    os.path.join("adr", "0004-withdraw-old-releases.md"),
)

# 对外文案必须能点到的治理文件
REQUIRED_LINKS_IN_README = (
    "LICENSE",
    "TRADEMARK.md",
    "PRIVACY.md",
    "GOVERNANCE.md",
    "ROADMAP.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "CHANGELOG.md",
)

MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def _read(*parts):
    """读取仓库内文件；缺失时给出明确失败原因。"""
    path = os.path.join(ROOT, *parts)
    if not os.path.isfile(path):
        raise AssertionError("版本守卫所需文件不存在: " + os.path.join(*parts))
    with open(path, encoding="utf-8") as f:
        return f.read()


def _read_optional(*parts):
    path = os.path.join(ROOT, *parts)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


def _check_pair_text(test, text, where):
    match = PAIR_RE.search(text)
    test.assertIsNotNone(
        match,
        where + " 未找到『电脑端/PC x.y.z / Android x.y.z（versionCode n）』版本行")
    test.assertEqual(match.group(1), PC, where + " 的电脑端版本与 version.py 不一致")
    test.assertEqual(match.group(2), ANDROID, where + " 的 Android 版本与 version.py 不一致")
    test.assertEqual(match.group(3), CODE, where + " 的 versionCode 与 version.py 不一致")


class VersionSourceTest(unittest.TestCase):
    def test_version_py_is_valid_single_source(self):
        self.assertIsNotNone(SEMVER_RE.match(PC), "PC_VERSION 不是 x.y.z 格式")
        self.assertIsNotNone(SEMVER_RE.match(ANDROID),
                             "ANDROID_VERSION 不是 x.y.z 格式")
        self.assertTrue(CODE.isdigit() and int(CODE) > 0,
                        "VERSION_CODE 必须是正整数")
        self.assertGreaterEqual(int(CODE), 17,
                                "3.0.0 的 versionCode 不得低于 17（Android 不允许降级）")

    def test_release_channel_declared(self):
        self.assertTrue(getattr(version, "RELEASE_CHANNEL", ""),
                        "version.py 必须声明 RELEASE_CHANNEL")


class ReleaseSurfaceTest(unittest.TestCase):
    def test_readme_matches_version_py(self):
        _check_pair_text(self, _read("README.md"), "README.md")

    def test_docs_index_matches_version_py(self):
        _check_pair_text(self, _read("docs", "index.md"), "docs/index.md")

    def test_installer_matches_version_py(self):
        text = _read("installer.iss")
        match = re.search(r'#define\s+MyAppVersion\s+"(\d+\.\d+\.\d+)"', text)
        self.assertIsNotNone(match, "installer.iss 未找到 MyAppVersion")
        self.assertEqual(match.group(1), PC, "installer.iss 版本与 version.py 不一致")

    def test_installer_identity_and_legacy_migration(self):
        """3.0 起 PC 端彻底改名，但安装器必须能自动卸载旧品牌版本。"""
        text = _read("installer.iss")
        self.assertIn("AppId={{9F2C4E6A-7B1D-4C3E-A5F8-2D6B9E0C1A73}", text,
                      "installer.iss 未使用新的产品 AppId")
        self.assertIn('#define MyAppExeName "合枢HS.exe"', text,
                      "可执行文件名未切换为合枢HS.exe")
        self.assertIn("{B5C7E8A2-1F3D-4E6B-9C2A-7D8E1F3B5C7A}_is1", text,
                      "installer.iss 缺少旧版卸载键，无法自动迁移")
        self.assertIn("RemoveLegacyInstall", text,
                      "installer.iss 缺少旧版自动卸载逻辑")
        self.assertIn("合枢 HS", text, "installer.iss 显示名未使用新品牌")
        self.assertIn("H-S-10086", text, "installer.iss 的 Publisher 不是 H-S-10086")
        self.assertIn("HeShuSendToPhone", text,
                      "installer.iss 未登记右键菜单项的卸载清理")

    def test_android_manifest_matches_version_py(self):
        manifest = _read("android", "AndroidManifest.xml")
        name_match = re.search(r'android:versionName="(\d+\.\d+\.\d+)"', manifest)
        code_match = re.search(r'android:versionCode="(\d+)"', manifest)
        self.assertIsNotNone(name_match, "Manifest 未找到 versionName")
        self.assertIsNotNone(code_match, "Manifest 未找到 versionCode")
        self.assertEqual(name_match.group(1), ANDROID,
                         "AndroidManifest versionName 与 version.py 不一致")
        self.assertEqual(code_match.group(1), CODE,
                         "AndroidManifest versionCode 与 version.py 不一致")

    def test_changelog_top_matches_version_py(self):
        changelog = _read("CHANGELOG.md")
        head_match = CHANGELOG_HEAD_RE.search(changelog)
        self.assertIsNotNone(head_match, "CHANGELOG 顶部未找到版本条目")
        self.assertEqual(head_match.group(1), PC,
                         "CHANGELOG 顶部版本与 version.py 不一致")
        # 顶部条目必须同时声明成对的 Android 版本与 versionCode
        head = changelog[head_match.start():]
        next_head = CHANGELOG_HEAD_RE.search(head, 1)
        if next_head:
            head = head[:next_head.start()]
        self.assertIn(ANDROID, head, "CHANGELOG 顶部未声明 Android 版本")
        self.assertIn("versionCode " + CODE, head, "CHANGELOG 顶部未声明 versionCode")

    def test_bug_report_example_matches_version_py(self):
        template = _read(".github", "ISSUE_TEMPLATE", "bug_report.yml")
        expected = re.compile(r"例如\s*" + re.escape(PC) + r"\s*/\s*" + re.escape(ANDROID))
        self.assertIsNotNone(expected.search(template),
                             "Bug 模板示例版本应更新为 『例如 %s / %s』" % (PC, ANDROID))

    def test_build_apk_constants_match_version_py(self):
        script = _read("android", "build_apk.py")
        name_match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', script, re.MULTILINE)
        code_match = re.search(r'^VERSION_CODE\s*=\s*"([^"]+)"', script, re.MULTILINE)
        self.assertIsNotNone(name_match, "build_apk.py 未找到 APP_VERSION")
        self.assertIsNotNone(code_match, "build_apk.py 未找到 VERSION_CODE")
        self.assertEqual(name_match.group(1), ANDROID,
                         "build_apk.py APP_VERSION 与 version.py 不一致")
        self.assertEqual(code_match.group(1), CODE,
                         "build_apk.py VERSION_CODE 与 version.py 不一致")

    def test_version_xml_if_exists_matches_version_py(self):
        candidates = (
            ("android", "res", "values", "version.xml"),
            ("android", "build", "gen_res", "values", "version.xml"),
        )
        checked = 0
        for parts in candidates:
            text = _read_optional(*parts)
            if text is None:
                continue
            match = re.search(r'<string name="app_version">([^<]+)</string>', text)
            self.assertIsNotNone(match, os.path.join(*parts) + " 未找到 app_version")
            self.assertEqual(match.group(1), ANDROID,
                             os.path.join(*parts) + " 与 version.py 不一致")
            checked += 1
        if checked == 0:
            self.skipTest("res/values/version.xml 不存在，按约定跳过该校验面")

    def test_no_business_module_hardcodes_version(self):
        """业务 .py 不得再硬编码 x.y.z 版本串（version.py 是唯一来源）。"""
        offenders = []
        for name in sorted(os.listdir(ROOT)):
            if not name.endswith(".py") or name == "version.py":
                continue
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                text = f.read()
            if re.search(r'__version__\s*=\s*["\']', text) or \
                    re.search(r'VERSION\s*=\s*["\']' + re.escape(PC) + r'["\']', text):
                offenders.append(name)
        self.assertEqual(offenders, [],
                         "以下模块硬编码了版本号，应改为 from version import：%s"
                         % ", ".join(offenders))


class LicenseAndBrandTest(unittest.TestCase):
    def test_license_is_apache_2(self):
        text = _read("LICENSE")
        self.assertIn("Apache License", text, "LICENSE 不是 Apache-2.0")
        self.assertIn("Version 2.0, January 2004", text, "LICENSE 版本行缺失")
        self.assertIn("TERMS AND CONDITIONS", text, "LICENSE 正文不完整")
        self.assertNotIn("MIT License", text, "LICENSE 仍是 MIT")

    def test_readme_does_not_claim_mit(self):
        readme = _read("README.md")
        self.assertNotIn("MIT License", readme, "README 仍宣称 MIT")
        self.assertIn("Apache", readme, "README 未声明 Apache-2.0")
        self.assertIn("Apache License 2.0", readme, "README 许可证表述不明确")

    def test_trademark_and_governance_exist(self):
        for name in ("TRADEMARK.md", "GOVERNANCE.md", "ROADMAP.md", "PRIVACY.md",
                     "SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md",
                     "RELEASE_CHECKLIST.md"):
            self.assertTrue(os.path.isfile(os.path.join(ROOT, name)),
                            "缺少治理文件: " + name)

    def test_readme_links_governance_files(self):
        readme = _read("README.md")
        for name in REQUIRED_LINKS_IN_README:
            self.assertIn("](%s)" % name, readme,
                          "README 缺少指向 %s 的链接" % name)

    def test_readme_has_open_source_sections(self):
        readme = _read("README.md")
        for heading in ("为什么开源", "和 CCleaner / 360 有什么不同", "安装",
                        "安全承诺", "架构", "路线图", "参与贡献", "升级与兼容性"):
            self.assertIn(heading, readme, "README 缺少章节：" + heading)

    def test_privacy_covers_required_topics(self):
        text = _read("PRIVACY.md")
        for topic in ("剪贴板", "通知", "麦克风", "文件", "PIPL", "GDPR",
                      "保留", "撤回", "零遥测"):
            self.assertIn(topic, text, "PRIVACY.md 未覆盖：" + topic)


class DocsStructureTest(unittest.TestCase):
    def test_required_docs_exist(self):
        missing = [p for p in REQUIRED_DOCS
                   if not os.path.isfile(os.path.join(ROOT, "docs", p))]
        self.assertEqual(missing, [], "文档站缺少页面: %s" % ", ".join(missing))

    def test_mkdocs_config_lists_existing_pages(self):
        config = _read("mkdocs.yml")
        self.assertIn("docs_dir: docs", config, "mkdocs.yml 未指定 docs_dir")
        for page in REQUIRED_DOCS:
            rel = page.replace(os.sep, "/")
            self.assertIn(rel, config, "mkdocs.yml 导航未登记: " + rel)

    def test_docs_internal_links_resolve(self):
        """检查仓库内相对链接是否指向真实文件（外链与纯锚点跳过）。"""
        targets = ["README.md", "TRADEMARK.md", "GOVERNANCE.md", "ROADMAP.md",
                   "PRIVACY.md", "SECURITY.md", "CONTRIBUTING.md",
                   "RELEASE_CHECKLIST.md", "PROTOCOL_V2_SPEC.md", "CHANGELOG.md"]
        for page in REQUIRED_DOCS:
            targets.append(os.path.join("docs", page))
        targets.append(os.path.join("docs", "assets", "README.md"))

        broken = []
        for rel in targets:
            path = os.path.join(ROOT, rel)
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as f:
                text = f.read()
            for raw in MARKDOWN_LINK_RE.findall(text):
                link = raw.strip().strip("<>")
                if not link or link.startswith("#"):
                    continue
                if re.match(r"^(https?:|mailto:|tel:|ftp:)", link):
                    continue
                if link.startswith("/"):  # 站点绝对路径，跳过
                    continue
                target = link.split("#", 1)[0]
                if not target:
                    continue
                resolved = os.path.normpath(
                    os.path.join(os.path.dirname(path), target.replace("/", os.sep)))
                if not os.path.exists(resolved):
                    broken.append("%s -> %s" % (rel.replace(os.sep, "/"), link))
        self.assertEqual(broken, [], "存在失效的文档链接:\n  " + "\n  ".join(broken))


if __name__ == "__main__":
    unittest.main()
