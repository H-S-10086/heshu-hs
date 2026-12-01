# 合枢 HS

**一台电脑，一部手机，一个中枢。** 合枢 HS 是开源的 Windows 清理 + 设备协同工具：
清理系统垃圾时告诉你**每个文件为什么能被删、删了会怎样**，并把手机变成电脑的剪贴板、
通知中心与麦克风。

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20%C2%B7%20Android%207%2B-0078D4)](#安装)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache--2.0-blue)](LICENSE)
[![Telemetry](https://img.shields.io/badge/Telemetry-none-brightgreen)](PRIVACY.md)
[![Tests](https://img.shields.io/badge/tests-unittest-informational)](tests/)

当前版本：**电脑端 3.0.0 / Android 3.0.0（versionCode 17）**

---

## 目录

- [30 秒了解它](#30-秒了解它)
- [为什么开源](#为什么开源)
- [和 CCleaner / 360 有什么不同](#和-ccleaner--360-有什么不同)
- [安装](#安装)
- [安全承诺](#安全承诺)
- [截图](#截图)
- [架构](#架构)
- [路线图](#路线图)
- [参与贡献](#参与贡献)
- [升级与兼容性](#升级与兼容性)
- [许可证](#许可证)

---

## 30 秒了解它

**场景一：C 盘红了**

```
你：点"扫描" → 3 秒后列出 4.2 GB
     ├─ Windows 更新残留   1.8 GB   [低风险] 建议清理
     ├─ 浏览器缓存         0.9 GB   [低风险] 建议清理 · 会退出登录状态
     ├─ 微信视频缓存       1.1 GB   [中风险] 默认不勾选 · 影响历史视频查看
     └─ 某游戏日志         0.4 GB   [低风险] 建议清理
你：勾选前两项 → "清理" → 2.7 GB 释放，其余跳过
你：后悔了？「撤销上次清理」→ 按批次还原（隔离区默认开启，保留 7 天）
```

关键点不是"能扫出多少垃圾"，而是**每一项都标注了来源、风险等级与后果**，
中高风险默认不勾选；必要时删错了还能整批还原。

**场景二：手机在另一个房间**

```
手机复制一段地址  → 电脑 Ctrl+V 直接粘贴
手机收到验证码    → 电脑右下角弹出，可直接回复
手机当会议麦克风  → 电脑选"手机麦克风"，音频实时送达，不落盘
手机发文件到电脑  → 拖进去，走局域网直连，不经过任何服务器
```

> **Demo GIF 位**（`docs/assets/demo.gif`，约 8 秒：扫描 → 勾选 → 清理 → 撤销）。
> 录制脚本见 `docs/assets/README.md`；GIF 未合入前，可先按 [快速开始](#从源码运行) 本地跑一遍。

---

## 为什么开源

清理软件是**权限最高、最难验证**的一类桌面软件：它能删你的文件、能读你的注册表、
能在后台常驻。闭源产品要求你"信我"，而这个领域的商业史恰好证明这种信任经常被辜负
（捆绑安装、静默改主页、把用户数据当资产）。

开源不是为了"显得高尚"，而是解决三个具体问题：

1. **可审计的删除逻辑**。`hs_pathguard.py` 里每一行路径校验你都能读；
   `hs_cleancore.py` 里删了什么、跳过什么、为什么跳过，都有代码可查。
   你不必相信我们的宣传，你可以读代码。
2. **可验证的隐私承诺**。零遥测不是写在官网上的标语，而是"仓库里没有任何上报代码"。
   任何人都能 `grep` 验证。
3. **可持续的维护**。闭源产品的免费版通常靠广告或捆绑变现，最终走向"制造焦虑 → 卖会员"。
   Apache-2.0 让"分叉"成为真实的退出选项：如果维护者跑偏，社区可以带走代码。

我们也不假装开源能解决一切：它不能保证代码没 bug，不能保证维护者永远有空。
所以配套写了 [GOVERNANCE.md](GOVERNANCE.md)（决策规则）与
[ROADMAP.md](ROADMAP.md)（不做什么），把"人"的风险也摊开讲。

---

## 和 CCleaner / 360 有什么不同

| 维度 | 合枢 HS | CCleaner | 360 安全卫士 |
| --- | --- | --- | --- |
| 源码 | ✅ Apache-2.0 全量开源 | ❌ 闭源 | ❌ 闭源 |
| 遥测 | ✅ 零遥测（默认且无法开启） | ⚠️ 官方隐私政策披露遥测/使用数据，可在设置中调整 | ⚠️ 官方隐私政策披露多类数据收集，具体以官方为准 |
| 广告 / 推广 | ✅ 无 | ⚠️ 免费版含推广位（以实际版本为准） | ⚠️ 免费版含推广位（以实际版本为准） |
| 捆绑安装 | ✅ 安装包只含主程序 + APK | ⚠️ 历史上存在捆绑争议 | ⚠️ 安装器可能附带其它组件，请留意勾选项 |
| 清理可撤销 | ✅ 隔离区还原 + 批次清单 | ⚠️ 部分（回收站） | ⚠️ 以实际版本为准 |
| 中高风险默认不勾选 | ✅ 强制 | ⚠️ 以实际版本为准 | ⚠️ 以实际版本为准 |
| 被占用文件 | ✅ 跳过并逐项说明原因 | ⚠️ 以实际版本为准 | ⚠️ 以实际版本为准 |
| 手机 ↔ 电脑协同 | ✅ 剪贴板/通知/文件/麦克风 | ❌ 官方产品未提供同类局域网协同 | ⚠️ 需登录账号 + 云端 |
| 账号体系 | ✅ 不需要 | ⚠️ 部分功能需要 | ⚠️ 多数功能需要 |
| 数据是否离开设备 | ✅ 否（局域网直连） | ⚠️ 部分功能上云，具体见官方隐私政策 | ⚠️ 云端功能较多，具体见官方隐私政策 |
| 安全功能是否收费 | ✅ 永久免费 | ⚠️ 部分付费 | ⚠️ 部分付费 |

> 对比基于截至 2026-12 各产品**官方公开页面与默认安装行为**的主观整理，
> 不构成法律结论，也不代表对第三方产品的完整评测。参考来源：
> [CCleaner 隐私政策](https://www.ccleaner.com/legal/privacy-policy)、
> [CCleaner 产品页](https://www.ccleaner.com/ccleaner)、
> [360 安全卫士官网](https://weishi.360.cn/)。如与你的观察不符，欢迎提 Issue
> 指正，我们会更新表格而不是删掉它。

**我们不主张"我们更干净所以一定更好"**：CCleaner 的规则库更全，360 的国内软件适配更细。
合枢 HS 的取舍是：**宁可不清理，也不误删；宁可少功能，也不加广告**。

---

## 安装

### 方式一：Microsoft Store（推荐，自动更新）

> 商店上架进行中（见 [ROADMAP.md](ROADMAP.md) P4）。上架后此处会给出直达链接，
> 应用 ID 与签名指纹会同步写入 [SECURITY.md](SECURITY.md)（当前 APK 指纹已公布）。

### 方式二：winget

```powershell
winget install H-S-10086.HeShuHS
```

清单提交至 [microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs)；
未合并前可从 Release 附件下载 `H-S-10086.HeShuHS.yaml`，用
`winget install --manifest <清单所在目录>` 本地安装。

### 方式三：Scoop

```powershell
scoop bucket add heshu https://github.com/H-S-10086/scoop-bucket
scoop install heshu/hs
```

> bucket 与清单随 3.0 发布同步建立；尚未生效前请用 GitHub Releases 或安装包。

### 方式四：GitHub Releases（手动）

1. 打开 [Releases](https://github.com/H-S-10086/heshu-hs/releases/latest)，
   下载 `heshu-hs-<版本>-windows-setup.exe`、`heshu-hs-<版本>-android.apk`
   与 `SHA256SUMS`（附件名统一为 ASCII，避免下载端编码问题）。
2. 校验（强烈建议）：

   ```powershell
   Get-FileHash .\heshu-hs-3.0.0-windows-setup.exe -Algorithm SHA256
   # 与 SHA256SUMS 中的值比对
   ```

3. 双击安装。安装器与程序都需要管理员权限（写入 Program Files、执行系统级清理）；程序启动时由 UAC 提权，系统级功能直接可用。安装器会自动卸载旧名版本「C盘清理大师」后再安装，并写入 `合枢HS 局域网互传` 防火墙放行规则（卸载时删除）。
4. 手机端：安装包内已附带官方 `合枢HS.apk`（安装目录下），也可从同一 Release
   单独下载 `heshu-hs-<版本>-android.apk`。签名指纹见
   [SECURITY.md](SECURITY.md) 与 Release 附件 `APK-CERT-SHA256.txt`。
5. 手机与电脑连同一 Wi-Fi：电脑「🔗 设备协同」→「开启全部服务」，手机 App 点
   「📷 扫码连接电脑」扫二维码，或在「自动发现」里选中电脑。同一局域网免访问码。

### 方式五：免安装（拷贝整个程序文件夹）

```powershell
# 从安装目录或源码构建产物中拷贝整个 合枢HS 文件夹（含 _internal），不要只拷 exe
.\合枢HS\合枢HS.exe
```

双击即可运行，适合放 U 盘。注意两点：

- **配置仍写在 `%LOCALAPPDATA%\HeShuHS`**（不是程序目录），这样换目录或升级都不会丢配置；
- 不会注册右键菜单、不会创建计划任务，其余功能与安装版一致；
- 手机互联需要放行防火墙：首次运行时 Windows 询问请选"允许专用网络"，或手动为
  `合枢HS.exe` 放行 TCP/UDP 入站（安装版会自动写入规则）。

### 从源码运行

```powershell
git clone https://github.com/H-S-10086/heshu-hs.git
cd heshu-hs
python main.py            # 仅需 Python 3.10+，零第三方运行时依赖
```

构建与打包见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 安全承诺

这四条是**产品约束**，写在治理文件里，改它们需要走 L3 级 RFC（见 [GOVERNANCE.md](GOVERNANCE.md)）：

1. **无广告**。不弹窗、不推资讯、不做"软件推荐"。安装包里没有广告 SDK；
   唯一的第三方库是 Android 扫码用的 ZXing core（Apache-2.0，见
   `android/libs/README.txt`）。
2. **无捆绑**。安装包只包含主程序与配套 APK；不静默安装、不改浏览器主页、
   不修改 DNS、不添加计划任务以外的自启动项（且计划任务由你主动创建）。
3. **不卖数据**。零遥测、零账号、零云端中转。你的文件不离开你的设备，
   连"匿名统计"都没有——详见 [PRIVACY.md](PRIVACY.md)。
4. **安全功能不付费**。漏洞修复、签名验证、路径护栏、撤销、隐私开关永久免费，
   不存在"付费才能关闭上报"这类设计。

此外：

- 所有删除可预览并生成审计清单；开启隔离区后可按批次还原（默认保留 7 天）；
- 中高风险项默认不勾选，且需二次确认；
- 发布产物提供 `SHA256SUMS` 与 SBOM，可选 Authenticode 签名（见 [SECURITY.md](SECURITY.md)）。

---

## 截图

| 位置 | 文件 | 说明 |
| --- | --- | --- |
| 主界面 · 扫描结果 | `docs/assets/screenshot-scan.png` | 分项列出垃圾来源、大小、风险等级 |
| 清理确认 | `docs/assets/screenshot-confirm.png` | 逐项说明"删了会怎样"，可取消单项 |
| 撤销上次清理 | `docs/assets/screenshot-undo.png` | 按批次还原，显示剩余保留天数 |
| 设备协同 | `docs/assets/screenshot-link.png` | 二维码配对 + 已配对设备列表 |
| 手机端会话 | `docs/assets/screenshot-android.png` | 会话气泡，按设备名区分来源 |
| 深色主题 | `docs/assets/screenshot-dark.png` | 跟随系统 / 手动切换 |

> 截图位暂为空占位。贡献截图请遵循 `docs/assets/README.md` 的规范
> （1280×800、不含真实路径与 token、系统语言统一为简体中文）。

---

## 架构

```mermaid
flowchart TB
    subgraph PC["Windows 电脑端（Python 3.10+ / tkinter / 仅标准库）"]
        direction TB
        UI["界面层<br/>app_shell · page_* · view_*"]
        CORE["引擎层<br/>scanner · cleaner · registry_cleaner · sysreclaim"]
        SAFE["安全层<br/>hs_pathguard · hs_cleancore · hs_safety"]
        LINK["协同层<br/>link_service · file_transfer · ws_server"]
        CRYPTO["密码学<br/>hs_crypto（HMAC-SHA256 CTR + tag）"]
        UI --> CORE --> SAFE
        UI --> LINK
        LINK --> CRYPTO
    end

    subgraph PHONE["Android 手机端（原生 Java / 无 Gradle / 仅扫码使用 ZXing）"]
        direction TB
        AUI["界面层<br/>会话 · 设置 · 配对"]
        ABIZ["业务层<br/>DeviceIdentity · ClipboardHistory · NotificationReply"]
        ANET["网络层<br/>WebSocket · UDP 发现 · HsCrypto"]
        AUI --> ABIZ --> ANET
    end

    ANET <-->|"WebSocket · 8080/TCP<br/>加密帧 + MAC"| LINK
    ANET <-->|"UDP 广播 · 47777<br/>发现 + HMAC"| LINK
    ANET <-.->|"RFCOMM 应急通道<br/>（无网络时）"| LINK

    SAFE --> GUARD{{"路径护栏<br/>最终路径解析 · 拒绝 junction 逃逸"}}
    GUARD --> DISK[("磁盘<br/>隔离区 · 备份清单")]
```

**关键设计**：

- **零第三方运行时依赖**。PC 只用标准库；Android 不用 AndroidX、不用 OkHttp，
  仅内置 ZXing core 用于应用内扫码（Apache-2.0）。
  代价是自己实现了加密与 WebSocket 分帧，收益是供应链面极小、审计成本低。
- **明文协议 v2 契约**（[PROTOCOL_V2_SPEC.md](PROTOCOL_V2_SPEC.md)），
  PC 与 Android 各自实现并交叉验证（Python 契约测试 + Java 向量测试）。
- **安全层与引擎层分离**。删除动作必须经过 `hs_pathguard` → `hs_cleancore` → `hs_safety`，
  任何绕过路径护栏的调用都会被单测捕获。

更多细节见 [docs/architecture.md](docs/architecture.md) 与
[docs/threat-model.md](docs/threat-model.md)。

### 目录结构（节选）

```text
.
├── main.py                 # 组合根：CleanerApp 由各 mixin 组成
├── version.py              # 单一版本源：PC / Android / versionCode
├── hs_pathguard.py         # 路径护栏（最终路径解析、拒绝 junction 逃逸）
├── hs_cleancore.py         # 删除执行与结果分类
├── hs_safety.py            # 隔离区与清单（Quarantine / Manifest）
├── hs_crypto.py            # v2 加密原语（HMAC-SHA256 CTR + 16B tag）
├── hs_rules.py             # 声明式清理规则
├── link_service.py         # UDP 发现、配对与连接确认
├── file_transfer.py        # HTTP 传输服务
├── ws_server.py            # WebSocket 服务
├── page_*.py / view_*.py   # 功能页面
├── rules/builtin_apps.json # 内置应用缓存规则
├── installer.iss           # Inno Setup 安装脚本
├── 合枢HS.spec             # PyInstaller 配置
├── android/                # 手机端原生工程（无 Gradle）
├── docs/                   # 文档站（MkDocs）
├── tools/                  # 发布工程脚本（打包 / SBOM / 发布清单）
└── tests/                  # unittest 回归用例（含版本守卫）
```

---

## 路线图

| 阶段 | 主题 | 亮点 | 状态 |
| --- | --- | --- | --- |
| 3.0 | 把地基补完 | 撤销时间线、影响模拟、设备信任、规则市场、空间洞察、连续体验、设置中心、SBOM/CodeQL | ✅ 已交付 |
| 3.1 | 从能用到好用 | 商店上架、F-Droid、更多语言、Authenticode 签名 | 进行中 |
| 3.2 | 可运营 | 审计导出、远程管理、SLA | 规划 |
| 4.0 | 生态 | 插件 API、插件市场、v4 协议提案、TLS/证书固定 | 规划 |

完整版（含 Non-goals 与状态标记）见 [ROADMAP.md](ROADMAP.md)。
文档站：[docs/index.md](docs/index.md)（本地 `mkdocs serve` 预览）。

---

## 参与贡献

不需要会写代码也能帮忙：

- **报 Bug**：[Bug 模板](.github/ISSUE_TEMPLATE/bug_report.yml)（附日志更快定位）
- **提需求**：[功能模板](.github/ISSUE_TEMPLATE/feature_request.yml)（讲场景，别只给结论）
- **写规则**：按 [规则格式](docs/rules-format.md) 提交应用缓存规则
- **补文档**：`docs/` 下任何不清楚的地方都值得修
- **做翻译**：`hs_i18n` 目前覆盖中/英，其他语言欢迎 PR

代码贡献请先读 [CONTRIBUTING.md](CONTRIBUTING.md) 与
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)，治理规则见 [GOVERNANCE.md](GOVERNANCE.md)。
新手任务看 [`good first issue`](https://github.com/H-S-10086/heshu-hs/labels/good%20first%20issue)。

提交前请本地跑与 CI 相同的检查：

```powershell
python -m compileall -q .
python -m unittest discover -s tests -v
```

---

## 升级与兼容性

### PC：3.0 起彻底改名，安装器自动迁移

- 可执行文件改为 **`合枢HS.exe`**，安装目录改为 `%ProgramFiles%\合枢HS`，
  Inno Setup 使用新的 `AppId`，不再沿用旧产品标识。
- 安装器启动时会检测旧版 `C盘清理大师` 的卸载项，自动静默卸载旧版（含旧计划任务），
  再安装新版，避免出现两份程序。若自动卸载失败，安装器会提示先手动卸载。
- 显示名、开始菜单、桌面快捷方式、自动清理计划任务均改为「合枢 HS / 合枢HS」。
- 配置/历史/备份目录统一为 `%LOCALAPPDATA%\HeShuHS`；旧版
  `%USERPROFILE%\CleanMasterBackup` 只做一次性迁移读取，迁移后配置与会话历史不丢失。
- 若从 2.x 升级，配置按 `schema_version` 自动迁移，迁移前先备份；迁移器随 `hs_config` 落地（3.x）。

### Android：包名变更，必须卸载重装

- 包名由 `com.cleanmaster.link` 改为 **`io.heshu.hs`**。Android 把包名视为应用身份，
  包名变化意味着**系统认为这是另一个应用**，无法覆盖升级。
- **升级步骤**：卸载旧版 → 安装新版 → 重新扫码配对。
- 旧版的本地数据（剪贴板历史、通知历史、配对记录）不会迁移；如需保留，
  先在旧版导出，再在新版导入（3.0 起支持 JSON 导入）。
- 深链：主 scheme 改为 `heshu://`，**保留 `cmlink://` 作为兼容**，旧二维码仍可识别。
- 若你之前用自签名构建安装过，签名不同也会导致 `INSTALL_FAILED_UPDATE_INCOMPATIBLE`，
  同样需要卸载重装。
- Android 强制要求 APK 签名，且覆盖安装必须使用**同一把密钥**。
  官方 Release 由 CI 使用私有签名密钥（Secrets 注入，不入库）构建 `io.heshu.hs`；
  本地/CI 烟测使用仓库内公开开发密钥，构建出的包名是 `io.heshu.hs.dev`，
  与官方包不能互相覆盖。证书 SHA-256 指纹见 [SECURITY.md](SECURITY.md)。

### 协议：v2 不变，3.x 只做兼容扩展

3.0.0 仍实现协议 **v2**（[PROTOCOL_V2_SPEC.md](PROTOCOL_V2_SPEC.md)）。
新增消息类型（`device_hello` / `notification_reply` / `clipboard_history`）为**可选扩展**：
对端不支持时自动降级，不破坏既有握手。协议变更记录见 [docs/protocol.md](docs/protocol.md)。

**成对升级**：PC 3.0.0 与 Android 3.0.0 共同实现 v2 + 扩展；跨大版本混用会被拒绝。
「兼容模式」仅用于本地调试，存在明文风险，不要在日常网络使用。

---

## 更新日志

见 [CHANGELOG.md](CHANGELOG.md)。发版流程见 [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)。

---

## 许可证

- **代码**：[Apache License 2.0](LICENSE)，版权主体 `H-S-10086`。
- **商标**：`合枢 HS` / `HeShu HS` 名称与图标**不在** Apache-2.0 授权范围内，
  使用规则见 [TRADEMARK.md](TRADEMARK.md)。
- **隐私**：[PRIVACY.md](PRIVACY.md)（PIPL / GDPR 对照）。
- **安全**：[SECURITY.md](SECURITY.md)（漏洞报告与响应时限）。
- **企业功能边界**：`ee/` 目录（若存在）采用商业许可，本版未创建该目录；
  核心功能全部在 Apache-2.0 范围内，不存在"开源阉割版"。

**第三方规则许可提示**：「缓存清理」页的可选 **Winapp2.ini 导入**支持外部规则，
这些规则可能采用 CC BY-NC-SA / CC BY-SA 等许可。本项目**不随包分发**任何 winapp2 规则文件；
你自行导入的规则须遵守其原许可，且不得视为本项目 Apache-2.0 授权的一部分。
导入器仅解析 FileKey / ExcludeKey / Detect / RECURSE / REMOVESELF 字段，并逐条经过路径护栏。

---

## 免责声明

清理类功能可能删除文件或修改系统设置，属于不可逆操作。请在使用前备份重要数据，
并在理解每项操作含义后再执行。软件按 Apache-2.0 第 7、8 条「按原样」提供，
不附带任何明示或暗示担保。
