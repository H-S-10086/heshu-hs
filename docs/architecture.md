# 架构

本文说明合枢 HS 的分层、模块职责、线程模型与数据流。目标读者是想改代码或做安全审计的人。

> 适用版本：PC 3.0.0。Android 端结构与 PC 对称，见第 8 节。
>
> **实现状态说明（3.0.0）**：本文描述的结构已落地。核心模块
> `hs_pathguard`、`hs_cleancore`、`hs_safety`、`hs_rules`、`hs_crypto`、
> `hs_log`、`hs_netguard`、`hs_undo`、`hs_impact`、`hs_trust`、
> `hs_ed25519`、`hs_rules_market`、`hs_protocol`、`hs_config`、`hs_atomic`、
> `hs_clipboard`、`hs_notify`、`hs_theme`、`hs_i18n`、`hs_tray`、`hs_hotkey`
> 均已实现并有回归测试。后续路线见 [ROADMAP](https://github.com/H-S-10086/heshu-hs/blob/main/ROADMAP.md)。

---

## 1. 设计约束（先看这个）

所有架构选择都服从四条硬约束：

| 约束 | 含义 | 代价 |
| --- | --- | --- |
| 零第三方运行时依赖 | PC 只用 CPython 标准库；Android 不用 AndroidX / OkHttp，仅扫码使用 ZXing core | 自研 WebSocket 分帧、自研加密 |
| 删除不可逆 → 必须可审计 | 每个删除动作经过统一入口，产出清单 | 调用链更长，不能"图省事直接 `os.remove`" |
| 局域网直连，无服务端 | 无账号、无云端、无遥测 | NAT 穿透要靠 UPnP / 组网工具 |
| PC / Android 协议对等 | 一份契约两端实现，交叉验证 | 协议变更需双端同步发布 |

违反约束的 PR 会被拒绝——这不是风格偏好，是产品承诺的技术底座。

---

## 2. 分层

```text
┌──────────────────────────────────────────────────────────────┐
│ L4 表现层   app_shell / view_* / page_* / hs_theme / hs_i18n │
│             只有这一层能碰 tkinter                            │
├──────────────────────────────────────────────────────────────┤
│ L3 编排层   main.py（组合根）/ scan_jobs / clean_dispatch     │
│             async_runner（线程 + 异常兜底）                   │
├──────────────────────────────────────────────────────────────┤
│ L2 引擎层   scanner / cleaner / registry_cleaner / sysreclaim │
│             diskmap / disktrend / software_manager / ...      │
│             纯逻辑，可无 UI 单测                              │
├──────────────────────────────────────────────────────────────┤
│ L1 安全层   hs_pathguard / hs_cleancore / hs_safety / hs_rules│
│             所有落盘删除必须经过这里                          │
├──────────────────────────────────────────────────────────────┤
│ L0 基础层   hs_crypto / hs_log / hs_atomic / hs_config        │
│             version.py（版本单一源）                          │
└──────────────────────────────────────────────────────────────┘

          协同子系统（横切 L0–L4）
          link_service（UDP 发现/配对）
          file_transfer（HTTP 传输）
          ws_server（WebSocket 实时通道）
          hs_crypto（帧加密 + 签名）
```

**依赖方向单向向下**：L4 可以调 L3/L2/L1，L1 永不 import L4。
`tests/test_fix_main_split.py` 检查分层没有被破坏。

---

## 3. 模块职责

### 3.1 表现层

| 模块 | 职责 |
| --- | --- |
| `app_shell.py` | 窗口骨架、侧边栏导航、页头/页脚、公共控件工厂 |
| `app_constants.py` | 主题常量、导航结构、可选引擎的导入探测 |
| `page_base.py` | 页面生命周期（`on_show` / `on_hide` / `destroy`）与公共 helper |
| `view_scan.py` / `view_system.py` / `view_maintenance.py` | 复用视图（扫描、体检、维护） |
| `page_*.py` | 各功能页（磁盘地图、注册表、启动项、粉碎、传输、协同…） |

`main.py` 是**组合根**：`CleanerApp` 由若干 mixin 拼装，不再承载业务逻辑。
拆分目的是让 2000+ 行的单文件变成可 review 的小块（见 ADR 之外的
`tests/test_fix_main_split.py` 约束）。

### 3.2 编排层

| 模块 | 职责 |
| --- | --- |
| `async_runner.py` | `run_async(work, on_done, on_progress)`：后台线程执行，`root.after` 回主线程；异常兜底，绝不让异常逃进 Tk 事件循环 |
| `scan_jobs.py` | 扫描任务注册表：`key -> (标题, 说明, fn(progress_cb))` |
| `clean_dispatch.py` | 清理分派：分类、备份、隔离区、清单、结果汇总 |

线程规则：**任何可能超过 50 ms 的操作必须走 `run_async`**。
tkinter 不是线程安全的，所有控件操作只能在主线程。

### 3.3 引擎层

只依赖标准库与 L0/L1，可脱离 UI 单测。

| 模块 | 职责 | 风险点 |
| --- | --- | --- |
| `scanner.py` | 常规/深度扫描，产出 `ScanResult` | 扫描范围过大导致卡顿（有 200 文件取样上限） |
| `cleaner.py` | 清理执行 | 必须走 `hs_cleancore`，不得直接删 |
| `registry_cleaner.py` | 注册表垃圾扫描与清理 | 删键前必须备份，备份失败即中止 |
| `sysreclaim.py` | Windows.old、组件存储、还原点 | 高风险，需二次确认 |
| `diskmap.py` | 磁盘空间分析与可恢复删除 | 遍历深度可控 |
| `disktrend.py` | 容量历史快照 + 线性回归 | 只存盘符与容量，不存文件名 |
| `software_manager.py` | 卸载、安装包压缩 | 强制卸载需校验路径合法性 |
| `startup_manager.py` | 启动项与计划任务 | 计划任务名固定 `合枢HS-自动清理` |
| `shredder.py` | 文件粉碎 | 接入路径护栏；不可逆，需强确认 |
| `hardware_info.py` / `network_tools.py` / `drivers.py` / `virtual_devices.py` | 只读诊断为主 | 驱动操作为高危，需提权 |
| `popup_blocker.py` | 弹窗拦截规则 | 修改系统设置需可回滚 |

### 3.4 安全层

| 模块 | 职责 |
| --- | --- |
| `hs_pathguard.py` | 解析**最终路径**（`GetFinalPathNameByHandleW` / `realpath`），拒绝 junction / 符号链接逃逸、系统关键目录、过长路径；提供 `critical_guard(path)` |
| `hs_cleancore.py` | 唯一的删除执行入口：`delete_path(...)`、`CleanReport`（按 unsafe/denied/locked/busy/gone/other 分类计数） |
| `hs_safety.py` | `Quarantine`（隔离区）+ `Manifest`（清单）+ 备份保留策略 + 还原点 + 注册表/服务/任务快照 |
| `hs_rules.py` | 声明式规则加载与路径展开，所有展开结果再过护栏 |
| `hs_winapp2.py` | winapp2.ini 导入：只解析 FileKey/ExcludeKey/Detect/RECURSE/REMOVESELF，限制最大命中数 |

**不变量**（由单测保护）：

1. 任何删除都经过 `delete_path`；
2. `delete_path` 内部先调 `guard(path)`，返回 False 直接归入 `unsafe`；
3. `Manifest` 的 `bytes` 只统计**真正释放**的字节，隔离区条目单独计数；
4. 恢复时再次调用护栏，防止清单被篡改后指向系统目录。

### 3.5 基础层

| 模块 | 职责 |
| --- | --- |
| `hs_crypto.py` | HMAC-SHA256 CTR 流加密 + 16B tag（Encrypt-then-MAC）；每连接 HKDF 派生；请求签名；UDP MAC |
| `hs_dpapi.py` | Windows DPAPI 封装：配对 token / 会话密钥加密落盘 |
| `hs_log.py` | 日志落盘、滚动、脱敏（token/剪贴板/通知首尾各 8 字符）、导出 |
| `hs_atomic.py`（3.x） | 原子写：同目录临时文件 + flush + fsync + `os.replace` |
| `hs_config.py`（3.x） | 配置读写、schema 迁移、默认值 |
| `hs_crash.py`（3.x） | `faulthandler` + 崩溃报告（含版本/OS/最后 50 行日志，不含 token） |
| `version.py` | 版本单一数据源，不 import 任何业务模块 |

### 3.6 协同子系统

| 模块 | 职责 | 端口 |
| --- | --- | --- |
| `link_service.py` | UDP 广播发现、连接请求/同意、配对 token 管理、设备列表 | UDP 47777 |
| `file_transfer.py` | HTTP 服务：文件上传下载、文字消息、会话列表、请求签名校验 | TCP 8080（可避让） |
| `ws_server.py` | WebSocket：实时消息、剪贴板、通知、麦克风音频；业务帧加密 | TCP 8080 |
| `bt_link.py` | 蓝牙 RFCOMM 应急通道（无网络时） | — |
| `upnp_nat.py` | 可选 UPnP 端口映射（跨网络） | — |
| `hs_netguard.py` | 只允许私有地址、请求频率限制 | — |

---

## 4. 线程模型

| 线程 | 数量 | 职责 | 生命周期 |
| --- | --- | --- | --- |
| Tk 主线程 | 1 | 所有 UI、事件循环 | 进程 |
| 任务线程 | 按需 | 扫描/清理/传输，由 `AsyncRunnerMixin` 创建 | 任务结束即退出 |
| HTTP 服务线程 | 1 + 每请求 1 | 处理上传下载 | 开启协同时 |
| WebSocket 读线程 | 每连接 1 | 读帧、解密、分发 | 连接期间 |
| WebSocket 写队列线程 | 每连接 1 | 串行化发送，避免并发写帧 | 连接期间 |
| UDP 发现线程 | 1 | 广播 + 收包 | 开启协同时 |
| 心跳线程 | 1 | token 过期清理、设备 last_seen | 开启协同时 |

**并发约定**：

- 共享状态用 `threading.Lock` 保护（`ws_server._lock` / `_send_lock`）；
- 发送串行化：所有写操作进队列，由单线程 drain，避免帧交错；
- 取消语义：任务线程检查 `cancel_event`，不做强制 kill；
- 程序退出：`_closing` 标志 + `root.after` 静默失败，避免关窗时的异常弹窗。

---

## 5. 关键数据流

### 5.1 一次清理

```mermaid
sequenceDiagram
    participant U as 用户
    participant V as view_scan
    participant D as clean_dispatch
    participant E as cleaner
    participant C as hs_cleancore
    participant G as hs_pathguard
    participant M as hs_safety.Manifest

    U->>V: 勾选 + 点"清理"
    V->>D: clean_selected(items)
    D->>D: 备份注册表/启动项（失败即中止）
    D->>D: 必要时创建还原点
    D->>E: clean_results(results)
    E->>C: delete_path(path, guard=critical_guard)
    C->>G: guard(path) → (ok, reason)
    alt 被拒绝
        C-->>E: 计入 unsafe/denied
    else 通过
        C->>C: 删除 或 移入隔离区
        C->>M: add_deleted(path, size, quarantine_path)
    end
    E-->>D: CleanReport（freed/skipped/quarantined）
    D->>M: finish() → 写清单 JSON
    D-->>V: 汇总（实际释放 / 跳过原因）
    V-->>U: 结果弹窗 + "撤销上次清理"
```

### 5.2 一次配对

```mermaid
sequenceDiagram
    participant P as PC(link_service)
    participant A as Android
    participant W as ws_server

    P->>P: 生成 k(32B) / token(32B) / nonce(16B) / u(32B)
    P->>P: 渲染二维码（heshu://pair?...）
    A->>A: 扫码解析，保存 k/token/u
    A->>P: UDP CONNECT_REQUEST（带 HMAC(u)）
    P->>A: UDP CONNECT_ACCEPT（grant_code，不含 token）
    A->>W: WS 握手 + X-Transfer-Token + X-HS-Device
    W->>W: 校验 token / 设备绑定 / 源 IP
    W-->>A: welcome（含协议版本、能力位）
    loop 会话期间
        A->>W: 加密帧(seq=n)
        W->>W: 解密 + 校验 tag + 检查 seq 单调
        W-->>A: 加密帧(seq=m)
    end
```

细节见 [协议](protocol.md)。

---

## 6. 数据存储

| 路径 | 内容 | 权限 | 生命周期 |
| --- | --- | --- | --- |
| `%LOCALAPPDATA%\HeShuHS\config.json` | 配置（theme/language/undo_days/…） | 0600 | 用户删除 |
| `%LOCALAPPDATA%\HeShuHS\logs\` | 滚动日志（5 个文件） | 0600 | 滚动覆盖 |
| `%LOCALAPPDATA%\HeShuHS\manifests\` | 清理清单 | 0600 | `undo_days`（默认 7 天） |
| `%LOCALAPPDATA%\HeShuHS\quarantine\` | 隔离区文件 | 0600 | 7 天 / 20 GB 配额 |
| `%LOCALAPPDATA%\HeShuHS\history.db` | 清理历史（sqlite） | 0600 | 滚动 |
| `%LOCALAPPDATA%\HeShuHS\link_paired.json` | 配对设备与 token（DPAPI 加密） | 0600 | 直到移除 |
| `%LOCALAPPDATA%\HeShuHS\backups\` | 注册表/启动项/hosts 备份 | 用户 | 保留策略 + SHA-256 sidecar |

**旧目录**：3.0 起所有新数据写入 `%LOCALAPPDATA%\HeShuHS`；旧版
`%USERPROFILE%\CleanMasterBackup` 只做一次性迁移读取，不再写入。

**原子写**：所有 JSON 通过 `hs_atomic.write_json`，避免断电产生半截文件。

---

## 7. 错误处理与可观测性

| 场景 | 策略 |
| --- | --- |
| 扫描中单文件失败 | 跳过并计数，不中断整体扫描 |
| 删除被占用 | 归入 `locked`/`busy`，提示"关闭占用程序后重试"，不强杀进程 |
| 注册表备份失败 | **中止**整个清理（宁可不清） |
| 网络中断 | 会话立即失效，UI 提示重连，不自动重试（避免凭据滥用） |
| 未捕获异常 | `hs_crash.install()` 捕获，写 `crash.log`，UI 提示"导出日志" |
| 页面切换后回调 | `_after` 静默失败，不抛异常 |
| 日志脱敏 | token/剪贴板/通知正文首尾各留 8 字符 |

**可观测性边界**：只写本地日志，不上报。所以排障依赖用户主动导出日志——
这是隐私优先的必然代价，在 Issue 模板里明确要求附日志。

---

## 8. Android 端结构

```text
android/
├── AndroidManifest.xml      包名 io.heshu.hs，targetSdk 34 / minSdk 24
├── build_apk.py             手工构建：aapt2 → javac → d8 → zipalign → apksigner
├── src/io/heshu/hs/         业务源码（原生 Java；仅扫码使用 ZXing）
│   ├── HsCrypto.java        与 PC hs_crypto 对齐的加密原语
│   ├── DeviceIdentity.java  ANDROID_ID 的 SHA-256 前 16 字节
│   ├── ClipboardHistory.java
│   ├── NotificationReply.java
│   └── MainActivity.java    会话 UI
├── res/                     资源（含 version.xml）
└── tests/                   HsCryptoTest（固定向量，与 Python 侧交叉验证）
```

**为什么不用 Gradle**：构建链路越短，可审计面越小，也不需要联网拉依赖。
代价是需要手工维护 SDK 路径与构建顺序，已在 `build_apk.py` 里封装。

---

## 9. 扩展点

| 扩展 | 机制 | 稳定性 |
| --- | --- | --- |
| 清理规则 | `rules/*.json` 声明式，见 [规则格式](rules-format.md) | 稳定（schema 1） |
| 规则包 | Ed25519 签名 + 静态分析 + dry-run | 3.x |
| 插件 | 进程内、权限声明，见 [RFC-0001](https://github.com/H-S-10086/heshu-hs/blob/main/rfcs/0001-plugin-api.md) | 提案（未实现） |
| 协议扩展 | 新增消息类型，未知类型忽略而非报错 | 向后兼容 |

---

## 10. 构建与发布

```text
源码 → compileall + unittest（3.10/3.11/3.12）
     → PyInstaller（合枢HS.spec，onedir）→ dist/合枢HS/合枢HS.exe
     → android/build_apk.py → android/合枢HS.apk（官方密钥）/ 合枢HS-dev.apk（开发密钥）
     → Inno Setup（installer.iss）→ installer_output/合枢HS_安装包.exe
     → tools/gen_sbom.py → sbom.cdx.json
     → tools/release.py → zip + SHA256SUMS + 发布清单
```

`tools/release.py` 读取 `version.py`，跑测试、打包、写校验和，避免"手抖漏一步"。
详见 [RELEASE_CHECKLIST.md](../RELEASE_CHECKLIST.md)。
