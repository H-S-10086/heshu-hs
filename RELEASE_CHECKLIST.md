# 发版检查清单（3.0 起）

适用版本：PC **3.0.0** + Android **3.0.0**（versionCode **17**），协议 **v2 + 3.x 兼容扩展**。

> 发版由发布负责人逐项勾选，**任一项未通过不得发布**。
> 机械步骤尽量交给 `python tools/release.py`，本清单负责它做不了的部分
> （判断、签名、商店、回滚预案）。

---

## 0. 一键预检

```bash
python tools/release.py --no-zip       # 跑 compileall + unittest + 收集产物 + 写 SHA256SUMS
python tools/gen_sbom.py               # 生成 sbom.cdx.json
python -m compileall -q .
python -m unittest discover -s tests -v
```

- [ ] `tools/release.py` 无报错，且 `RELEASE_MANIFEST-3.0.0.json` 已生成
- [ ] `SHA256SUMS` 覆盖本次所有分发文件（安装包 / APK / 源码包 / SBOM）
- [ ] `sbom.cdx.json` 的 `metadata.component.version` = 3.0.0

---

## 1. 版本与发布面一致性

单一源：`version.py`。**只改这一处**，其余靠守卫校验。

- [ ] `version.py`：`PC_VERSION="3.0.0"`、`ANDROID_VERSION="3.0.0"`、`VERSION_CODE=17`
- [ ] `README.md` 版本行：`电脑端 3.0.0 / Android 3.0.0（versionCode 17）`
- [ ] `docs/index.md` 版本行：`PC 3.0.0 / Android 3.0.0（versionCode 17）`
- [ ] `installer.iss` 的 `#define MyAppVersion "3.0.0"`
- [ ] `android/AndroidManifest.xml`：`versionName="3.0.0"`、`versionCode="17"`
- [ ] `android/build_apk.py`：`APP_VERSION="3.0.0"`、`VERSION_CODE="17"`
- [ ] `CHANGELOG.md` 顶部为 `## [3.0.0]`，且条目内含 Android 版本与 `versionCode 17`
- [ ] `.github/ISSUE_TEMPLATE/bug_report.yml` 示例版本为 `3.0.0 / 3.0.0`
- [ ] `res/values/version.xml`（若存在）`app_version` = 3.0.0
- [ ] 版本守卫全绿：`python -m unittest tests.test_version_consistency -v`

> 若 `versionCode` 未递增，Android 会拒绝升级安装（`INSTALL_FAILED_VERSION_DOWNGRADE`）。

---

## 2. 品牌与文案

- [ ] 对外文案统一为「合枢 HS」，无残留 `CleanMaster` / 旧口号
- [ ] 技术兼容说明只保留必要旧名：旧数据目录仅作一次性迁移读取；
      exe / 安装目录 / 计划任务 / APK 均已切换为 `合枢HS.exe`、
      `%ProgramFiles%\合枢HS`、`合枢HS-自动清理`、`android/合枢HS.apk`
- [ ] `installer.iss`：`AppName=合枢 HS`、`AppPublisher=H-S-10086`、`AppPublisherURL` 指向仓库
- [ ] `installer.iss` 使用新 AppId、`MyAppExeName="合枢HS.exe"`，
      且 `RemoveLegacyInstall` 能识别旧 AppId `{B5C7E8A2-...}_is1` 并静默卸载
- [ ] 安装界面中英文案完整（`[CustomMessages]` 两种语言都有）
- [ ] 编译机存在 `ChineseSimplified.isl`（Inno 官方包不含，需放
      `编译器\Languages\` 或 `installer\Languages\`）；缺失时界面会回落为纯英文并打印编译期提示
- [ ] 截图/GIF 已按 `docs/assets/README.md` 打码（无真实用户名、路径、二维码、token）

---

## 3. 许可证与治理

- [ ] `LICENSE` 为 **Apache-2.0** 完整文本，版权行 `Copyright 2026 H-S-10086`
- [ ] 安装包内附带 `LICENSE`、`PRIVACY.md`、`TRADEMARK.md`、`README.md`
- [ ] `README` 的许可证小节链接到 `LICENSE` / `TRADEMARK.md` / `PRIVACY.md`
- [ ] `TRADEMARK.md` 存在且说明「名称与图标不随 Apache-2.0 授权」
- [ ] `GOVERNANCE.md` 存在（BDFL 阶段 + 升级条件 + RFC + 发布节奏）
- [ ] 第三方规则许可提示仍在（winapp2 的 CC BY-NC-SA / CC BY-SA）
- [ ] `ee/` 目录仍不存在，或已明确其商业许可边界

---

## 4. 隐私

- [ ] `PRIVACY.md` 覆盖四类数据：剪贴板 / 通知 / 麦克风 / 文件索引
- [ ] 每类都有：收集什么、为什么、存哪里、保留多久、怎么撤回
- [ ] PIPL 与 GDPR 权利对照表齐全（知情/同意/查阅/更正/删除/可携带/投诉）
- [ ] 「零遥测」可验证：`grep -rn "telemetry\|analytics\|sentry" --include=*.py .` 无上报调用
- [ ] 默认值确认：剪贴板同步关、剪贴板历史关、通知历史关；麦克风默认允许但每次请求需电脑端确认
- [ ] 卸载后保留的数据在 README / PRIVACY 中列出（配置目录、备份目录、计划任务）

---

## 5. 行为验收（抽检，不可只看测试）

| # | 动作 | 通过标准 | ✔ |
| --- | --- | --- | --- |
| B1 | 在 `%LOCALAPPDATA%\Foo\Cache` 建 junction 指向 `Documents\Test`，规则命中后清理 | `Documents\Test` 文件数不变，结果进 `unsafe` 桶 | [ ] |
| B2 | 深度扫描 | 高风险项（Windows.old、还原点、注册表残留）默认不勾选，勾选需二次确认 | [ ] |
| B3 | 开启隔离区后清理并撤销 | 文件回到原路径；关闭隔离区时 UI 明确提示"不可撤销" | [ ] |
| B4 | 未配对设备直接请求 `GET /api/files` | 返回 401/403，不执行业务逻辑 | [ ] |
| B5 | 抓包读 WS 帧 | 只能看到密文；篡改任一字节 → 断连 | [ ] |
| B6 | 二维码配对 | 扫码后可连；「移除设备」后 ≤1 秒断开 | [ ] |
| B7 | 版本不匹配（PC 3.0 + Android 2.0） | 明确提示"两端需成对升级"，不静默失败 | [ ] |
| B8 | 管理员权限启动 | 首次启动触发 UAC；界面无管理员状态/重启入口 | [ ] |
| B9 | 麦克风 | 首次需二次确认；手机常驻通知；音频不落盘 | [ ] |
| B10 | 卸载 | 右键菜单项被删除；配置/备份/计划任务保留 | [ ] |

---

## 6. 签名与供应链

- [ ] Windows 产物如需 Authenticode：使用发布证书签名并记录指纹；当前版本可未签名，
      但必须在 Release Notes 说明（`NotSigned`）
- [ ] APK 由 **私有发布密钥** 签名：CI 已配置 Secrets `HS_KEYSTORE_B64` / `HS_KS_PASS`
- [ ] `apksigner verify --print-certs` 的 SHA-256 与 `SECURITY.md` 官方指纹一致
- [ ] `android/APK-CERT-SHA256.txt` 已作为 Release 附件上传
- [ ] 未把开发包当官方包：官方 APK 包名为 `io.heshu.hs`；`io.heshu.hs.dev` 仅用于烟测
- [ ] 私钥材料未入库：`git ls-files | grep -Ei '\.(keystore|jks|p12|pfx|pem)$'`
      仅允许公开开发密钥 `android/keystore/heshu-dev.jks`
- [ ] gitleaks 工作流通过
- [ ] CodeQL 工作流通过（无 high/critical）
- [ ] SBOM 与产物哈希已上传到 Release
- [ ] `SHA256SUMS` 与实际文件逐行比对一致

```powershell
# 产物哈希
Get-ChildItem dist,installer_output,android -Include *.exe,*.apk -Recurse |
  Get-FileHash -Algorithm SHA256 | Format-Table Hash,Path
# 签名状态
Get-AuthenticodeSignature .\installer_output\合枢HS_安装包.exe | Format-List Status,SignerCertificate
# APK 证书
apksigner verify --print-certs .\android\合枢HS.apk
```

---

## 7. 商店与分发渠道

### 7.1 Microsoft Store

- [ ] MSIX/APPX 打包（3.0 首次提交用 EXE 安装包 + Store 包装，后续评估 MSIX）
- [ ] 商店列表：名称「合枢 HS」、Publisher `H-S-10086`、隐私政策 URL 指向 `PRIVACY.md` 的公开渲染页
- [ ] 年龄分级、分类（Utilities）、系统要求（Windows 10 1809+ / x64）
- [ ] 截图 6 张（1280×800）+ 商店图标（300×300、150×150、71×71…）
- [ ] 提交前确认不含任何广告 SDK、不请求无关权限

### 7.2 winget

- [ ] 生成 `H-S-10086.HeShuHS.yaml`（InstallerType: inno，Scope: user，InstallerSha256 与发布一致）
- [ ] 本地 `winget install --manifest` 验证通过
- [ ] 提交 PR 到 `microsoft/winget-pkgs`（首次需 1–2 周审核）

### 7.3 Scoop

- [ ] bucket 中更新 `heshu/hs.json`：version、url、hash
- [ ] `scoop install heshu/hs` 冒烟通过

### 7.4 GitHub Releases

- [ ] Tag：`v3.0.0`（与 `version.py` 一致）
- [ ] 附件：`heshu-hs-<版本>-windows-setup.exe`、`heshu-hs-<版本>-android.apk`、
      `APK-CERT-SHA256.txt`、`SHA256SUMS`、`sbom.cdx.json`、源码 zip
- [ ] Release Notes 由 `CHANGELOG.md` 顶部条目生成，**必须包含 Android 卸载重装提示**
- [ ] 标记 `Latest`

---

## 8. Android / F-Droid

- [ ] 包名 `io.heshu.hs`，`targetSdk 34`、`minSdk 24`，仅扫码使用 ZXing core（Apache-2.0）
- [ ] 主 scheme `heshu://`，保留 `cmlink://` 兼容
- [ ] `allowBackup=false`
- [ ] 权限清单只含必需项（INTERNET / 网络状态 / 前台服务 / 通知 / 录音 / 电池优化）
- [ ] 首次启动的隐私同意页可单独拒绝每一项
- [ ] F-Droid 专用：
  - [ ] 提供可复现构建脚本（F-Droid 用自己的 SDK 构建，不接收预编译 APK）
  - [ ] `build_apk.py` 支持 `--no-sign`（由 F-Droid 签名）
  - [ ] 元数据 `metadata/io.heshu.hs.yml`：License `Apache-2.0`、SourceCode、IssueTracker
  - [ ] 移除构建期自动生成密钥的逻辑（F-Droid 环境禁止写入）
  - [ ] AntiFeatures 声明：无（若保留"非自由网络服务"依赖才需声明）
- [ ] 自有渠道：APK 签名指纹与上一版一致，`versionCode` 递增

---

## 9. 回滚预案

发布前必须写好"出事怎么办"，否则等于没有预案。

### 9.1 代码级回滚

- [ ] 记录上一稳定版本 tag（`v2.2.0`）与产物哈希
- [ ] 确认 `git revert` 可行（无破坏性迁移时）
- [ ] 若配置 schema 已升级到 3，回退到 2.x 需能读旧配置：
      **降级前先备份 `%LOCALAPPDATA%\HeShuHS`**，并确认旧版能忽略新字段

### 9.2 分发级回滚

| 渠道 | 回滚方式 | 时限 |
| --- | --- | --- |
| GitHub Releases | 撤销 `Latest` 标记 + 发布 `3.0.1` 修复版；**不删除**旧 tag | 立即 |
| winget | 提交版本回退 PR（或直接移除该版本清单） | 1–3 天 |
| Scoop | bucket 回退 `version`/`url`/`hash` | 小时级 |
| Microsoft Store | 提交新版本覆盖（Store 不支持回退到旧版本号） | 1–3 天 |
| F-Droid | 提交新 build；旧版本保留可下载 | 数天 |

### 9.3 密钥丢失 / 泄露预案

- **泄露**：立即吊销证书、发布安全公告、所有平台下架受影响版本、发布新签名的新版本。
- **Android 签名密钥丢失**：**无法覆盖升级**（包名+签名是应用身份）。处置：
  1. 用新密钥发布（同包名会因签名不符无法安装）；
  2. 或改用新包名 `io.heshu.hs2`，在旧版内置"迁移到新版"提示；
  3. 在 Release Notes 与站内公告说明，并提供数据导出/导入路径。
- 预案演练：每年至少一次（记录在 `GOVERNANCE.md` 的发布节奏章节）。

### 9.4 严重缺陷回滚

- P0（数据丢失 / 未授权访问）：**7 天内**发补丁版（尽力而为）；同时在各渠道标注"请勿使用 3.0.0"。
- 已发布的 Release **不删除**，只标记为 `Pre-release` 或在描述顶部加警示。

---

## 10. 发布后 24 小时

- [ ] 监控 Issue / Discussions 的首批反馈
- [ ] 检查 winget / Scoop / Store 的安装成功率（若有数据）
- [ ] 确认 README 首页版本行与 Release 一致（缓存可能导致不一致，必要时提 PR 修正）
- [ ] 在 `CHANGELOG.md` 顶部补 `[3.0.0]` 的实际发布日期（若与计划不同）
- [ ] 归档本次 `RELEASE_MANIFEST-3.0.0.json` 到发布记录目录

---

## 附：本地快速核对命令

```bash
# 版本面
python -m unittest tests.test_version_consistency -v
# 全量测试
python -m unittest discover -s tests -v
# 语法
python -m compileall -q .
# 文档链接
python -m unittest tests.test_version_consistency.DocsStructureTest -v
# 发布打包
python tools/release.py
# SBOM
python tools/gen_sbom.py
```
