# -*- coding: utf-8 -*-
"""合枢 HS 版本单一数据源（Single Source of Truth）。

本模块不导入任何业务模块，只保存版本号。所有需要版本号的地方必须从这里读取：

- PC 端界面版本号（app_shell.py 等界面层直接 `from version import PC_VERSION`）
- installer.iss 的 MyAppVersion（由版本守卫校验其字面值）
- README / docs/index.md / CHANGELOG 顶部版本行（由版本守卫校验）
- AndroidManifest.xml 的 versionName / versionCode（由版本守卫校验）
- android/build_apk.py 的 APP_VERSION / VERSION_CODE 常量（由版本守卫校验）
- .github/ISSUE_TEMPLATE/bug_report.yml 的示例版本（由版本守卫校验）
- res/values/version.xml 的 app_version（若存在，由版本守卫校验）

发布流程约定：PC 与 Android 必须成对升级。改动本文件后，运行
`python -m unittest discover -s tests -v`，由 tests/test_version_consistency.py
确认所有发布面一致；任一处漂移都会让 CI 变红。

3.0.0 说明：这是首个开源产品版（Apache-2.0）。PC 与 Android 版本号对齐为
3.0.0 / 3.0.0，versionCode 17。协议仍为 v2 契约（见 PROTOCOL_V2_SPEC.md），
3.x 只做向后兼容的扩展，不改变 v2 握手语义。
"""

PC_VERSION = "3.0.0"
ANDROID_VERSION = "3.0.0"
VERSION_CODE = 17

# 发布渠道标识，写入构建产物与更新检查清单，便于区分来源。
RELEASE_CHANNEL = "stable"

__all__ = ["PC_VERSION", "ANDROID_VERSION", "VERSION_CODE", "RELEASE_CHANNEL"]
