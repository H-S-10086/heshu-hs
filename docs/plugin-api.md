# 插件 API（实验性 0.1）

> **状态：设计稿（0.1），尚未在 3.0 发布中启用。**
> 本页定义接口与安全边界，供社区提前评审（见 [ROADMAP](../ROADMAP.md) 9–12 月）。
> 实现落地前接口可能调整；不兼容变更会在 ADR 中记录。

---

## 1. 为什么需要插件

内置规则能覆盖 90% 的常见缓存，但覆盖不了：

- 垂直行业软件（CAD、医疗、财务）的私有缓存目录；
- 企业内部自研工具的临时文件；
- 小众语言/框架的构建缓存。

这些要么不值得进主线（维护成本高），要么只在特定组织内有意义。
插件让**第三方扩展扫描器**，而不必改核心代码、不必等发版。

---

## 2. 设计原则

| 原则 | 含义 |
| --- | --- |
| **无特权** | 插件不能绕过 `hs_pathguard`；不能直接调用删除 |
| **声明式优先** | 能用规则表达的需求不写代码（先看 [规则格式](rules-format.md)） |
| **失败隔离** | 插件崩溃/超时不能拖垮主程序 |
| **可审计** | 插件清单、权限、调用记录都可见 |
| **默认不装** | 不预装任何第三方插件 |

**反原则**：不做"插件可自定义 UI"。UI 扩展会让安全边界失控（任意代码 + tkinter 主线程），
收益远小于风险。插件只扩展**扫描与解释**，不扩展界面。

---

## 3. 插件形态

一个插件是一个目录（或 zip）：

```text
my-plugin/
├── plugin.json          # 清单（必需）
├── main.py              # 入口（必需）
├── rules/               # 可选：附带规则
│   └── extra.json
└── README.md            # 可选：说明与风险提示
```

### 3.1 清单 `plugin.json`

```json
{
  "schema": 1,
  "id": "com.example.cadcache",
  "name": "CAD 缓存清理",
  "version": "1.0.0",
  "author": "Example Inc.",
  "homepage": "https://example.com/heshu-plugin",
  "license": "MIT",
  "api": "0.1",
  "entry": "main.py",
  "permissions": ["scan", "explain"],
  "capabilities": ["scanner"],
  "min_host": "3.4.0",
  "description": "扫描 CAD 软件的临时渲染缓存。"
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `schema` | ✅ | 清单格式版本，当前 `1` |
| `id` | ✅ | 反向域名，全局唯一；**不能**以 `hs.` 开头（保留给官方） |
| `api` | ✅ | 目标 API 版本；主程序只加载 `api` 兼容的插件 |
| `entry` | ✅ | 入口文件，必须位于插件目录内 |
| `permissions` | ✅ | 权限声明，见第 4 节；未声明的权限调用即失败 |
| `capabilities` | ✅ | 能力类型：`scanner` / `explainer` |
| `min_host` | ❌ | 最低主程序版本（语义化版本） |

---

## 4. 权限模型

权限是**显式声明 + 运行时校验**的双层机制。清单里没写的能力，调用时直接抛错。

| 权限 | 允许做什么 | 不允许 |
| --- | --- | --- |
| `scan` | 读取目录列表与文件元数据（名/大小/mtime） | 读取文件内容 |
| `explain` | 为扫描项提供解释文本 | 修改扫描结果 |
| `measure` | 计算目录体积 | 打开文件句柄超过 200 个 |
| `rule` | 附带并注册规则 | 覆盖内置规则 |

**没有 `delete` 权限。** 插件永远不能删除文件——删除只能由用户在界面上确认后，
由核心 `hs_cleancore` 执行。插件只能**建议**（返回候选路径 + 风险 + 说明）。

这是最重要的一条：插件生态最大的风险是"以清理之名删用户数据"，
从权限上根除比事后审核更可靠。

---

## 5. 接口

### 5.1 扫描器

```python
# main.py
from hs_plugin import Scanner, Candidate, Risk

class CadCacheScanner(Scanner):
    id = "com.example.cadcache.scanner"
    name = "CAD 渲染缓存"

    def detect(self, ctx) -> bool:
        """快速探测：目标软件是否安装。必须 < 50 ms。"""
        return ctx.exists("%LOCALAPPDATA%\\ExampleCAD")

    def scan(self, ctx, progress) -> list[Candidate]:
        """返回候选列表。progress(percent, message) 用于上报进度。"""
        progress(0, "正在查找渲染缓存")
        out = []
        for path in ctx.glob("%LOCALAPPDATA%\\ExampleCAD\\RenderCache\\*"):
            if ctx.is_dir(path):
                out.append(Candidate(
                    path=path,
                    size=ctx.size(path),
                    risk=Risk.LOW,
                    category="CAD 缓存",
                    note="删除后首次渲染会重新生成，稍慢。",
                    requires_close=["ExampleCAD.exe"],
                ))
        progress(100, "完成")
        return out

def register(api):
    api.add_scanner(CadCacheScanner())
```

### 5.2 解释器

```python
class CadExplainer(Explainer):
    id = "com.example.cadcache.explainer"

    def explain(self, ctx, path) -> dict | None:
        if "ExampleCAD" not in path:
            return None
        return {
            "why": "CAD 渲染中间产物，可重建。",
            "impact": "首次打开图纸需重新渲染，约 10 秒。",
            "undo": "开启隔离区可还原。",
        }

def register(api):
    api.add_explainer(CadExplainer())
```

### 5.3 `ctx` 提供的能力（受权限约束）

| 方法 | 需要权限 | 说明 |
| --- | --- | --- |
| `ctx.exists(path)` | `scan` | 路径是否存在（展开环境变量） |
| `ctx.glob(pattern)` | `scan` | 通配匹配，**结果已过路径护栏** |
| `ctx.listdir(path)` | `scan` | 列目录（仅名与类型） |
| `ctx.size(path)` | `measure` | 递归计算体积（内部限流） |
| `ctx.is_dir(path)` / `ctx.is_file(path)` | `scan` | 类型判断 |
| `ctx.mtime(path)` | `scan` | 修改时间戳 |
| `ctx.log(msg)` | 无 | 写插件日志（自动带插件 id 前缀） |
| `ctx.config` | 无 | 只读配置视图（插件自己的 section） |

**`ctx.glob` 的结果已经过护栏**——插件拿不到安全根之外的路径。
即使插件写了 `C:\Windows\*`，也只会得到空列表，并记一条 `plugin.denied` 日志。

---

## 6. 生命周期

```text
发现 → 校验清单 → 检查 api/min_host → 校验签名（可选）
   → 导入模块（独立 try/except）→ register()
   → detect()  ─ 失败/超时 → 标记不可用，不加载
   → scan()    ─ 超时 30s / 异常 → 该插件本次结果为空，其他插件继续
   → 卸载（进程退出）
```

**隔离方式（0.1）**：同进程 + 受限 `ctx` + 超时 + 异常兜底。
**不做**进程级沙箱——Python 进程沙箱在 Windows 上不可靠，且会带来巨大的启动开销。
0.1 的立场是：**权限模型 + 代码审核 + 显式安装**，而不是假装有沙箱。

> 若未来要支持不可信插件，再引入子进程 + 只读 IPC（记为 1.0 的 RFC 议题）。

---

## 7. 安全边界

| 风险 | 控制 |
| --- | --- |
| 插件删用户文件 | 无 `delete` 权限；只能返回候选，由用户确认 |
| 插件读文件内容 | 无 `read` 权限；`ctx` 只暴露元数据 |
| 插件逃逸安全根 | `ctx.glob`/`listdir` 结果已过护栏 |
| 插件拖垮 UI | 超时（detect 50 ms / scan 30 s）+ 后台线程 |
| 插件窃取凭据 | 插件运行在受限 `ctx`，无网络/无文件读取；但**同进程仍可 import 标准库** |
| 插件冒充官方 | `id` 禁止 `hs.` 前缀；安装时显示作者与来源 |

**诚实的限制**：同进程执行意味着恶意插件理论上可以 `import os` 然后干任何事。
所以 0.1 的定位是**"信任的扩展"**，不是"任意第三方代码市场"。安装时会有明确警示：

> 安装插件等同于运行该插件的代码。请只安装你信任来源的插件。
> 本程序不提供沙箱隔离。

---

## 8. 分发与签名

- 插件包为 zip，内含 `plugin.json` 与 `main.py`；
- 可选 Ed25519 签名（与规则市场共用信任根），签名覆盖除 `signature` 外的 canonical JSON；
- 未签名插件安装时需二次确认，并在列表中标记"未签名"；
- 插件目录：`%LOCALAPPDATA%\HeShuHS\plugins\<id>\`；
- 禁用/删除插件即时生效，不需要重启。

---

## 9. 最小示例（可直接跑通设计稿）

```python
# plugin.json
{
  "schema": 1,
  "id": "com.example.hello",
  "name": "示例插件",
  "version": "0.1.0",
  "author": "you",
  "license": "MIT",
  "api": "0.1",
  "entry": "main.py",
  "permissions": ["scan"],
  "capabilities": ["scanner"]
}
```

```python
# main.py
from hs_plugin import Scanner, Candidate, Risk

class HelloScanner(Scanner):
    id = "com.example.hello.scanner"
    name = "示例：临时目录里的 .tmp 文件"

    def detect(self, ctx):
        return True

    def scan(self, ctx, progress):
        items = []
        for p in ctx.glob("%TEMP%\\*.tmp"):
            items.append(Candidate(
                path=p, size=ctx.size(p), risk=Risk.LOW,
                category="示例", note="仅演示，不会自动删除。"))
        return items

def register(api):
    api.add_scanner(HelloScanner())
```

---

## 10. 版本策略

| API 版本 | 兼容性承诺 |
| --- | --- |
| `0.1` | 实验性，可能不兼容变更（会发公告） |
| `1.0` | 冻结；破坏性变更需 major 升级 + 12 个月并行支持 |

插件声明 `api`，主程序加载时按**主版本号**匹配（`0.1` 插件可在 `0.2` 主机上加载并告警）。
