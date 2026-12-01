# 贡献指南

感谢你愿意为「合枢 HS」做贡献。报 Bug、提需求、写规则、补文档、做翻译、改代码
都很有价值——本项目由一个人维护起步，任何一份帮助都是实际的减负。

> 先读三份文件再动手：[GOVERNANCE.md](GOVERNANCE.md)（怎么决策）、
> [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)（怎么相处）、
> [SECURITY.md](SECURITY.md)（安全问题怎么报）。

---

## 1. 提交 Issue

- 先搜索是否已有相同问题，避免重复。
- Bug 反馈用 [Bug 模板](.github/ISSUE_TEMPLATE/bug_report.yml)，
  附版本号（`3.0.0 / 3.0.0`）、系统版本、复现步骤与导出日志。
- 需求建议用 [功能模板](.github/ISSUE_TEMPLATE/feature_request.yml)，
  说明**使用场景**而不是只给结论（"我想要一个清理按钮"不如"我在 XX 场景下需要…"）。
- 路线图相关请先看 [ROADMAP.md](ROADMAP.md)，用 `roadmap` 标签讨论。
- **安全问题不要公开提 Issue**，按 [SECURITY.md](SECURITY.md) 私下报告。

---

## 2. 提交 Pull Request

1. Fork 并从 `main` 拉分支，命名建议 `feat/xxx`、`fix/xxx`、`docs/xxx`、`rules/xxx`。
2. 一个 PR 只做一件事，避免夹带无关格式化或重构（review 成本会翻倍）。
3. 提交信息用 [Conventional Commits](https://www.conventionalcommits.org/)：
   - `feat: 新增撤销批次列表`
   - `fix: 修复断开后仍能轮询消息`
   - `docs: 补充规则格式的排除示例`
   - `refactor: 拆分 UDP 发送线程`
4. PR 描述里写清验证方式（跑了什么命令、手工点了哪些路径）。

### 需要两位审查的改动

以下模块改动**必须**两人 review（BDFL 阶段需在 PR 中附自查清单）：

- 加密与协议：`hs_crypto.py`、`ws_server.py`、`link_service.py`、`HsCrypto.java`
- 删除逻辑：`hs_cleancore.py`、`shredder.py`、`cleaner.py`、`registry_cleaner.py`
- 权限与提权路径、`installer.iss`、`.github/workflows/**`、`tools/release.py`

理由见 [GOVERNANCE.md](GOVERNANCE.md) 第 5 节。

### 提交即同意许可证

本项目使用 **Apache-2.0**。按第 5 条，你提交的贡献自动按 Apache-2.0 授权，
**不需要签署 CLA**。请确认你有权提交这些代码（尤其是雇主拥有作品权利的情况）。

---

## 3. 开发环境

### 3.1 电脑端

- Windows 10/11 x64
- Python **3.10 / 3.11 / 3.12**（CI 三版本矩阵）
- **仅标准库**，不引入第三方运行时依赖
- 打包：PyInstaller；安装包：Inno Setup 6

```bash
python main.py
python -m compileall -q .
python -m unittest discover -s tests -v
```

提交前跑后两条，与 CI 一致。

> **打安装包时的语言包**：Inno Setup 官方发行版**不包含** `ChineseSimplified.isl`
> （属社区翻译）。`installer.iss` 会依次查找
> `编译器\Languages\ChineseSimplified.isl` 与 `installer\Languages\ChineseSimplified.isl`，
> 都没有时自动回落到纯英文界面并给出编译期提示（不会导致编译失败）。
> 需要中文安装界面的，把该文件放到上述任一位置即可。

### 3.2 手机端

- JDK 17（`JAVA_HOME`）
- Android SDK Platform 34、Build-Tools 34.0.0（`ANDROID_SDK_ROOT` 或 `ANDROID_HOME`）
- 无 Gradle，链路为 `aapt2 → javac → d8 → zipalign → apksigner`

```bash
python android/build_apk.py --clean
```

### 3.3 文档站

```bash
pip install mkdocs mkdocs-material pymdown-extensions jieba
mkdocs serve            # http://127.0.0.1:8000
mkdocs build --strict   # 链接错误会失败，提交前请跑
```

文档源码在 `docs/`，导航在 `mkdocs.yml`。新增页面要同时改导航，
否则 `tests/test_version_consistency.py` 的结构检查会失败。

---

## 4. 代码约定

- 电脑端保持标准库实现；**新增运行时依赖需要先提 Issue 讨论**（多数会被拒绝）。
- 界面文案中文，代码注释中文，解释「为什么」而不是复述代码。
- 耗时操作必须走 `run_async`，禁止阻塞 tkinter 主线程。
- Android 端避免 lambda（d8 命令行有长度上限），网络与 UDP 发送必须在子线程。
- 涉及清理、删除、注册表修改的逻辑，必须标注来源并遵守
  **「宁可漏清理，不可误删」**。
- 新模块加 3 个以上单测；`tests/` 下按 `test_<主题>.py` 命名。
- 不要用 `print` 调试；用 `hs_log`。

### 分层约束

L4 界面层可以调 L1–L3；**L1 安全层永不 import L4**。
`tests/test_fix_main_split.py` 会检查分层没被破坏。

---

## 5. 改版本号

**只改 `version.py`。**

```python
PC_VERSION = "3.0.1"
ANDROID_VERSION = "3.0.1"
VERSION_CODE = 18      # Android 必须递增，否则拒绝升级
```

然后按守卫报错同步以下发布面（守卫会逐条检查）：

| 发布面 | 文件 |
| --- | --- |
| README 版本行 | `README.md` |
| 文档站首页版本行 | `docs/index.md` |
| 安装包版本 | `installer.iss` |
| CHANGELOG 顶部 | `CHANGELOG.md` |
| Issue 模板示例 | `.github/ISSUE_TEMPLATE/bug_report.yml` |
| Android 版本 | `android/AndroidManifest.xml`、`android/build_apk.py` |

> PC 与 Android **必须成对升级**。仅升级一端会被对方以版本不匹配拒绝
> （这是设计行为）。

---

## 6. 写清理规则

规则是低门槛、高价值的贡献方式。步骤：

1. 读 [规则格式](docs/rules-format.md)（字段表 + 安全约束 + 示例）。
2. 在 `rules/` 下加条目或新建 JSON，跑：

   ```bash
   python -m unittest tests.test_clean_rules -v
   ```

3. 自查清单（文档末尾有完整版）：
   - [ ] 用环境变量而非硬编码用户名/盘符
   - [ ] 没有根级通配（`C:\*`、`%USERPROFILE%\*`）
   - [ ] `note` 写清"删了会怎样"
   - [ ] `risk` 与后果匹配（要重新下载 → 至少 `medium`）
   - [ ] 真机 dry-run 过一遍，命中数量符合预期

> 规则只描述"想删什么"，能不能删由 `hs_pathguard` 独立裁决。
> 所以写错规则不会造成越界删除，但会产生 `unsafe` 噪声。

---

## 7. CI 检查项

提交后 CI 会跑：

| 工作流 | 内容 | 失败常见原因 |
| --- | --- | --- |
| `ci.yml` | 3.10/3.11/3.12 × compileall + unittest + 版本守卫 | 版本面漂移、单测失败 |
| `codeql.yml` | Python 静态安全分析（security-extended） | 未处理的外部输入、路径拼接 |
| `gitleaks.yml` | 密钥扫描 + 签名材料检查 | 误提交 `.keystore` / `.pem` / `.env` |
| `sbom.yml` | 生成 CycloneDX SBOM | `version.py` 与发布面不一致 |

本地可先跑前两项：

```bash
python -m compileall -q .
python -m unittest discover -s tests -v
python -m unittest tests.test_version_consistency -v
```

---

## 8. 不要提交的内容

- `android/*.keystore`、`*.jks`、`*.p12`、`*.pfx`、`*.pem`、`*.key`
- `.dev_keystore_pass`、`.env`
- `build/`、`dist/`、`installer_output/`、`android/build/`、`site/`
- `sbom.cdx.json`、`SHA256SUMS`、`RELEASE_MANIFEST-*.json`（构建产物）
- 安装包、APK、日志、个人路径、token 或访问码

`tools/build_package.py` 与 `.gitignore` 都已排除这些，但**提交前请自己再看一眼**。

---

## 9. 发布流程（仅维护者）

见 [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)。机械步骤：

```bash
python tools/release.py        # 跑测试 + 打包 + SHA256SUMS + 发布清单
python tools/gen_sbom.py       # CycloneDX SBOM
```

签名、商店提交、Release Notes 撰写仍需人工完成。

---

## 10. 行为准则

参与本项目即表示同意遵守 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
技术分歧请对事不对人；人身攻击、歧视性言论会被直接移出讨论。
