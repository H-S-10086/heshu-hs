# 管理员手册

面向小规模/单机部署：静默安装、端口与权限说明、卸载与排障。

> **范围说明**：3.0 不提供 MDM/SCCM/Intune 集成、集中策略下发或企业级审计/SLA。
> 文中涉及的组策略与批量部署仅是可参考的通用 Windows 做法，不构成产品功能承诺；
> 企业级能力在后续版本评估。适用版本：PC 3.0.0。Android 端在受管设备上使用时，
> 通知使用权与麦克风属于敏感权限，请先评估合规要求。

---

## 1. 部署前评估

### 1.1 会碰什么、不会碰什么

| 项目 | 行为 | 是否可关 |
| --- | --- | --- |
| 监听 TCP 8080 | 文件传输 + WebSocket 协同服务（未开启协同时不监听） | ✅ 默认不监听，需手动"开启协同服务" |
| 监听 UDP 47777 | 局域网设备发现广播 | ✅ 同上 |
| 写 `%LOCALAPPDATA%\HeShuHS` | 配置 / 日志 / 隔离区 / 历史 | ⚠️ 可用便携版改写路径 |
| 写 `%LOCALAPPDATA%\HeShuHS\backups` | 注册表、启动项、hosts 备份 | ✅ 不执行相关功能则不写 |
| 创建计划任务 | 「自动清理」，仅在你主动创建时 | ✅ 默认无 |
| 修改注册表 | 仅注册表清理 / 右键菜单 / 关联项 | ✅ 均可关闭或不使用 |
| 提权 | 启动时通过 UAC 获取管理员权限 | ⚠️ 系统级功能需要；拒绝 UAC 则无法运行 |
| 外联互联网 | **无**。无更新检查、无遥测、无账号 | — |

### 1.2 端口与网段

| 方向 | 端口/协议 | 用途 | 建议 |
| --- | --- | --- | --- |
| 入站 | TCP 8080（可自动避让到 8081+） | HTTP 传输、WebSocket | 仅在需要的子网放行 |
| 入站 | UDP 47777 | 发现 / 连接确认 | 限制在同一广播域 |
| 出站 | 无 | — | 不需要放行任何外网 |

> 端口被占用时程序会自动向上避让，因此防火墙规则建议按**进程**而不是按端口配置。
> 跨网段使用时，需显式开启「允许跨网络访问」并设置访问码；
> 建议优先用 ZeroTier / Tailscale 组网，而不是把 8080 暴露到公网。

---

## 2. 静默安装与卸载

```bat
:: 静默安装（Release 附件名为 ASCII；默认当前用户，Program Files 需管理员）
heshu-hs-3.0.0-windows-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="C:\temp\hs-install.log"

:: 指定安装目录
heshu-hs-3.0.0-windows-setup.exe /VERYSILENT /DIR="D:\Apps\HeShuHS"

:: 不创建桌面图标（跳过 desktopicon 任务）
heshu-hs-3.0.0-windows-setup.exe /VERYSILENT /MERGETASKS="!desktopicon"

:: 静默卸载
"%ProgramFiles%\合枢HS\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```

参数说明：

| 参数 | 作用 |
| --- | --- |
| `/VERYSILENT` | 无界面安装 |
| `/SUPPRESSMSGBOXES` | 抑制所有消息框 |
| `/LOG="路径"` | 写安装日志，排障必备 |
| `/DIR="路径"` | 自定义安装目录（升级时**不要**改，否则会装出两份） |
| `/MERGETASKS="!desktopicon"` | 取消桌面图标 |

**升级**：3.0 起 PC 端使用新的 `AppId`、`合枢HS.exe` 与 `%ProgramFiles%\合枢HS`。
安装器会检测旧名版本 `C盘清理大师` 并静默卸载，再安装新版；
旧配置目录 `%LOCALAPPDATA%\HeShuHS` 与备份目录保持不动。

**分发建议**：

- 用 Intune / SCCM / PDQ Deploy 推送 `.exe` 时，命令写
  `heshu-hs-3.0.0-windows-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="%TEMP%\hs.log"`。
- 校验：部署前用 `Get-FileHash` 比对 Release 的 `SHA256SUMS`，
  并在内部软件库记录 SBOM（`sbom.cdx.json`）哈希，便于资产盘点。
- 若企业禁用未签名二进制：3.0 的发布产物可能未签名（见 Release Notes），
  此时应先用内部证书重签再分发，并保留原始 SHA256 记录。

---

## 3. 策略与约束

### 3.1 当前可用（3.0）

| 需求 | 做法 |
| --- | --- |
| 禁止使用协同功能 | 不下发 APK、不开启协同服务；或用防火墙阻断 TCP 8080 / UDP 47777 |
| 禁止通知/麦克风 | Android 端在 MDM 中禁用对应权限（`POST_NOTIFICATIONS`、`RECORD_AUDIO`） |
| 禁止自动清理 | 不创建计划任务；检查 `schtasks /Query /TN "合枢HS-自动清理"` |
| 固定清理范围 | 通过白名单文件（设置页"白名单"）加入不允许清理的路径 |
| 保证可追溯 | 保留 `%LOCALAPPDATA%\HeShuHS\manifests\` 下的清理清单 |

### 3.2 组策略 / MDM 建议

| 平台 | 建议配置 |
| --- | --- |
| Windows GPO | 用"软件限制策略"或 AppLocker 白名单允许 `合枢HS.exe`；用防火墙规则限制 8080/47777 |
| Intune | Win32 app 打包 `.intunewin`，检测规则用文件版本 3.0.0.0 |
| Android MDM | 关闭 `RECORD_AUDIO`、`POST_NOTIFICATIONS`；禁止安装未知来源；用受管配置下发服务器地址 |

---

## 4. 审计与留痕

| 数据 | 位置 | 保留 | 用途 |
| --- | --- | --- | --- |
| 清理清单 | `%LOCALAPPDATA%\HeShuHS\manifests\*.json` | 由 `undo_days` 决定（默认 7 天） | 谁在什么时候删了什么 |
| 清理历史 | `hs_history` 数据库 | 滚动 | 释放量与批次统计 |
| 运行日志 | `%LOCALAPPDATA%\HeShuHS\logs\` | 最近 5 个文件 | 排障 |
| 设备配对 | `link_paired.json` | 直到移除 | 谁连过这台机器 |
| 崩溃日志 | `logs\crash.log` | 滚动 | 排障（不含 token / 路径明文） |

**集中采集**：程序不主动上传。可用以下方式收集（示例）：

```powershell
# 每日归档日志到共享目录（示例，按需调整）
$src = "$env:LOCALAPPDATA\HeShuHS\logs"
$dst = "\\fileserver\audit\heshu\$env:COMPUTERNAME"
Copy-Item "$src\*.log" $dst -Force
```

---

## 5. 安全基线

| 项 | 要求 | 检查方式 |
| --- | --- | --- |
| 二进制来源 | 仅来自官方 Release 或内部重签仓库 | `Get-AuthenticodeSignature` + `Get-FileHash` |
| 权限 | 以管理员权限启动（UAC）；安装器同样要求管理员 | 任务管理器「以管理员身份运行」列 / UAC 提示 |
| 端口暴露 | 8080/47777 不出内网 | 防火墙规则审计 |
| 跨网络访问 | 关闭；必须开启时用组网工具而非端口映射 | 设置页 / `config.json` |
| 配对设备 | 定期清理不再使用的设备 | 「已配对设备」列表 |
| 数据目录 | 备份或按保留策略删除 | `%LOCALAPPDATA%\HeShuHS` |
| 版本一致性 | PC 与 Android 均为 3.0.0 | 界面版本号 / `version.py` |
| 供应链 | 记录 SBOM 与产物哈希 | `sbom.cdx.json` |

> 程序以管理员权限常驻运行，链路服务也随之处于高权限。请只在可信局域网内开启协同，
> 限制 8080/47777 的暴露范围，并保持系统与依赖更新。

---

## 6. 卸载与数据清理

1. 先在「已配对设备」移除所有设备（让对端立即失效）。
2. 静默卸载（见第 2 节）。
3. 按需清理数据：

```powershell
Remove-Item "$env:LOCALAPPDATA\HeShuHS" -Recurse -Force          # 配置/日志/隔离区
Remove-Item "$env:LOCALAPPDATA\HeShuHS\backups" -Recurse -Force  # 清理备份（不可恢复）
schtasks /Delete /TN "合枢HS-自动清理" /F                     # 计划任务
reg delete "HKCU\Software\Classes\*\shell\HeShuSendToPhone" /f     # 右键菜单（3.0 卸载会自动删）
```

4. 验证无残留：`schtasks /Query | findstr 合枢`、`reg query "HKCU\Software\Classes\*\shell" | findstr HeShu`。

---

## 7. 版本与支持周期

| 版本 | 状态 | 安全修复截止 |
| --- | --- | --- |
| 3.0.x | 当前 | 3.1.0 发布后 90 天 |
| 2.2.x | 维护 | 同上 |
| 2.1.x 及更早 | EOL | 不再修复 |

发版节奏为每 6 周一个 stable（见 [GOVERNANCE.md](https://github.com/H-S-10086/heshu-hs/blob/main/GOVERNANCE.md)）。
企业环境建议跟随 stable，并在内部测试 1–2 周后再推送。

---

## 8. 常见部署问题

| 现象 | 原因 | 处置 |
| --- | --- | --- |
| 安装后被 SmartScreen 拦截 | 未签名 | 内部重签，或加白名单哈希 |
| 升级后出现两个入口 | 用了 `/DIR` 改了目录 | 卸载旧目录版本，重新按默认路径安装 |
| 协同服务连不上 | 防火墙阻断 / 不在同一广播域 | 按进程放行；跨网段用组网工具 |
| 提示"版本不匹配" | PC 与 Android 未成对升级 | 两端都升到 3.0.0 |
| 计划任务仍存在 | 卸载不删计划任务（设计如此） | 手动 `schtasks /Delete` |
| 日志里有完整路径 | 旧版本未脱敏 | 升级到 3.0；反馈时自行脱敏 |
