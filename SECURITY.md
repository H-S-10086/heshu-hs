# 安全策略（SECURITY）

## 支持版本

| 版本 | 协议 | 是否维护 |
| --- | --- | --- |
| PC 3.0.0 + Android 3.0.0（versionCode 17） | v2 | ✅ 当前版本 |
| PC 2.2.x + Android 2.0.x | v2 | ⚠️ 仅安全修复，至 3.1.0 发布后 90 天 |
| PC 2.1.x + Android 1.8.x | v1 | ❌ 默认拒绝连接，仅调试用兼容模式 |
| 1.x | v1 | ❌ |

PC 与 Android 必须成对升级：只有 PC 3.0.0 + Android 3.0.0 组合才被当前版本默认接受。
单独升级一端会被对方以协议版本不匹配拒绝（这是设计行为，不是缺陷）。

## 报告漏洞

请**不要**通过公开 Issue 报告安全问题。

报告渠道（按优先级）：

1. GitHub 私密漏洞报告：仓库 **Security → Report a vulnerability**，或直接访问
   <https://github.com/H-S-10086/heshu-hs/security/advisories/new>。
2. GitHub 私信联系维护者 [@H-S-10086](https://github.com/H-S-10086)。
   个人维护项目，无法承诺固定响应时限；P0 问题会尽力在 3 个工作日内首次回复，
   其余等级见下方"响应目标"。

> 行为准则相关的骚扰/不当行为**不属于**安全漏洞，请按
> [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) 处理；代码/协议漏洞请走私密渠道。

报告中请尽量包含：

- 受影响版本与平台（Windows / Android / 两者）
- 复现步骤或最小验证脚本（Python / ADB / 抓包均可）
- 影响范围：未授权读取文件、绕过配对、token 失效不彻底、提权、拒绝服务…
- 已知缓解方式（如有）
- 是否已公开（如已在别处披露，请说明时间线）

## 响应目标（尽力而为，不构成 SLA）

本项目由个人维护，无法承诺具有法律约束力的固定时限。以下为**目标值**，
会尽力遵守；安全修复优先于新功能。

| 等级 | 定义 | 首次响应目标 | 修复目标 |
| --- | --- | --- | --- |
| P0 严重 | 未授权访问文件/麦克风、远程代码执行、密钥泄露 | 3 个工作日（尽力） | 7 天（尽力） |
| P1 高 | 绕过配对/鉴权、token 不失效、明文泄露会话密钥 | 5 个工作日 | 30 天 |
| P2 中 | 本地权限提升、日志泄露敏感信息、路径穿越 | 10 个工作日 | 下一个 minor |
| P3 低 | 需物理接触、理论可行但利用成本极高 | 视排期 | 视排期 |

以上为目标值，逾期不构成违约或服务承诺；维护者会在 Issue/公告中同步实际进展。

修复发布前请勿公开细节。修复版本发布后，会在 `CHANGELOG.md` 标注
`Security` 小节，并按需申请 CVE 编号。致谢名单默认使用你的 GitHub ID，
如希望匿名请提前说明。

## 安全设计说明

- **协议 v2**：配对二维码携带 256-bit 会话密钥 `k`、32B token、16B nonce 与 UDP HMAC 密钥；
  业务帧采用 HMAC-SHA256 CTR 流加密 + 16B HMAC 标签（Encrypt-then-MAC，**非 AES-GCM**），
  仅用标准库实现。设计取舍见 [ADR-0002](docs/adr/0002-custom-crypto.md)。
- **token**：配对后长期有效，首次使用绑定源 IP（同 /24 宽松允许），
  撤销/移除设备后 1 秒内关闭所有通道。
- **UDP**：消息带 `HMAC_SHA256(u, canonical_json(...))[:32]`，无 MAC 或校验失败一律丢弃；
  `CONNECT_ACCEPT` 不再明文回传 token，改为一次性 `grant_code`。
- **HTTP**：敏感接口需 `X-Transfer-Token` + `X-HS-Sig`（method/path/ts/nonce/seq/body 摘要），
  容忍 ±300s 时钟偏差，校验失败不进入业务逻辑。
- **网络暴露面**：传输服务默认只接受局域网私有地址；跨网络访问默认关闭，开启后仍需有效凭据。
- **权限**：安装器与程序均需要管理员权限，程序启动时通过 UAC 提权；
  这样系统级清理与服务操作不受限，代价是链路服务常驻高权限（残余风险见威胁模型 T7）。
  这是当前版本明确接受的取舍，完整的最小权限拆分方案见
  [ADR-0003](docs/adr/0003-tls-and-privilege-broker.md)，计划在 4.0 落地。
- **删除安全**：路径护栏解析最终路径，拒绝 junction/符号链接逃逸与系统关键目录；
  清理走隔离区 + 清单，支持按批次回滚；中高风险项默认不勾选并要求二次确认。
- **凭据存储**：Android `allowBackup=false`，凭据用 AndroidKeyStore 加密；
  PC 端配对状态（token / 会话密钥）使用 **Windows DPAPI** 加密后落盘，
  文件权限 0600，位置 `%LOCALAPPDATA%\HeShuHS\link_paired.json`。
- **帧密钥隔离**：二维码里的长期密钥不会直接用于第二条连接；客户端每次 WS 握手
  生成 16 字节 `X-HS-Conn-Nonce`，双方 HKDF 派生本连接专用 key/nonce，
  没有该随机数的 v2 客户端会被拒绝（426）。详见 [协议 §4](docs/protocol.md)。
- **麦克风**：只做实时光传输，绝不落盘；接收端需二次确认。
- **上传文件**：文件名做安全清洗，杜绝路径穿越；大小上限可配。

完整威胁模型见 [docs/threat-model.md](docs/threat-model.md)，架构见
[docs/architecture.md](docs/architecture.md)。

## 发布产物验证

每个 Release 提供（文件名使用 ASCII，避免下载端编码问题）：

| 产物 | 说明 |
| --- | --- |
| `heshu-hs-<版本>-windows-setup.exe` | Windows 安装包（内置同版本 APK） |
| `heshu-hs-<版本>-android.apk` | Android 官方包（包名 `io.heshu.hs`，私有密钥签名） |
| `APK-CERT-SHA256.txt` | 本次 APK 的签名证书 SHA-256 指纹（机器可读） |
| `SHA256SUMS` | 每个分发文件的 SHA-256，格式 `<hash>  <filename>` |
| `sbom.cdx.json` | CycloneDX 1.4 最小 SBOM（组件 + 哈希） |
| `RELEASE_MANIFEST-<版本>.json` | 发布清单（构建来源、哈希、验证结果） |

### Android 签名与指纹

| 渠道 | 包名 | 签名密钥 | 证书 SHA-256 |
| --- | --- | --- | --- |
| 官方 Release | `io.heshu.hs` | 私有发布密钥（GitHub Actions `release` 环境 Secrets + 离线备份，**不入库**） | `36:73:10:57:20:0C:33:7D:7E:D0:91:07:E6:FD:CE:9C:43:04:A2:8F:E3:3E:AF:EC:74:12:4F:62:61:0C:75:A5` |
| 源码自构建 / CI 烟测 | `io.heshu.hs.dev` | 本地 `--new-key` 生成到 `~/.heshu/dev.jks`（**不入库**） | 每次生成不同，不公布固定指纹 |

- 开发包使用 `.dev` 包名，**不能**覆盖安装官方包，官方包也不能覆盖开发包。
- **2026-12-02 签名密钥轮换**：旧官方密钥与旧公开开发密钥均已永久废弃；
  仓库历史已重写，旧 clone / fork 需重新 clone。安装过旧版 `io.heshu.hs`
  的用户必须先卸载，再安装本次 Release 的 APK（签名不同，无法覆盖安装）。
- 核对方式：

  ```powershell
  & "$env:ANDROID_HOME\build-tools\34.0.0\apksigner.bat" verify --print-certs .\heshu-hs-3.0.0-android.apk
  # 输出的 Signer #1 certificate SHA-256 digest 应与上表官方指纹一致
  ```

校验示例（Windows PowerShell）：

```powershell
Get-FileHash .\heshu-hs-3.0.0-windows-setup.exe -Algorithm SHA256
# 与 SHA256SUMS 中的值逐字符比对（不区分大小写）
```

**Authenticode**：Windows 产物当前未做 Authenticode 签名（`NotSigned` 属已知情况）。
请以 `SHA256SUMS` + 本文指纹为最终依据；**SHA256 不匹配一定有问题**。

## 供应链

- CI：Python 3.10/3.11/3.12 矩阵 + compileall + unittest + 版本守卫；
  CodeQL（Python）+ gitleaks（密钥扫描）+ SBOM 生成。
- 依赖：PC 端**零第三方运行时依赖**（仅 Python 标准库）；Android 仅内置 ZXing core
  用于应用内扫码（Apache-2.0），不使用 AndroidX / OkHttp。
  构建期依赖（PyInstaller、Inno Setup、JDK、Android SDK）版本在
  `RELEASE_CHECKLIST.md` 固定。
- 发布密钥：**官方私钥不入库、不入包**，只存于 GitHub Actions `release` 环境
  Secrets（`HS_KEYSTORE_B64` / `HS_KS_PASS`）与维护者离线加密备份。
  构建时 base64 临时解码到系统临时目录，签名后立即删除；不上传 artifact、不打印。
  开发密钥由 `python android/build_apk.py --new-key` 生成到 `~/.heshu`，
  **仓库内不保留任何密钥或口令**。`.gitignore` 排除 `*.keystore`、`*.jks`、
  `*.p12`、`*.pfx`、`*.pass`。
- 可复现构建：源码 zip 由 `tools/build_package.py` 按相对路径排序生成，同输入同输出；
  APK 因签名时间戳不完全可复现。

## 已知限制（不视为漏洞）

1. 同一局域网内的被动监听者可以看到**设备名与 IP**（v2 的 UDP 发现为明文，仅带 HMAC 防篡改，
   不做加密）。这是可用性与隐私的取舍，已在隐私政策中披露。
2. 配对二维码包含完整会话凭据，**拍照/截屏泄露等同于泄露会话**。请勿在公开场合展示。
3. 具备本机管理员权限的攻击者可以读取 `%LOCALAPPDATA%` 下的配置与历史；
   配对凭据虽经 DPAPI 加密，但攻击者仍能以同一用户身份调用 DPAPI 解密。
   这是操作系统权限模型的边界，不属于本产品可修复范围。
4. 蓝牙应急通道依赖 Windows SDP 记录，进程重启后需重新开启；这属于平台限制。
5. 未签名的构建产物会被 SmartScreen 提示，属于预期行为。
