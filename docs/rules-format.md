# 规则格式

清理规则是**声明式**的：规则只描述"想删什么"，能不能删由路径护栏独立裁决。
这样即使规则写错（甚至恶意），也不会突破安全边界。

> 规则文件位置：`rules/*.json`。内置规则 `rules/builtin_apps.json`，
> 用户规则可通过设置页"规则管理"导入。
> 实现见 `hs_rules.py`；护栏见 `hs_pathguard.py`。

---

## 1. 文件结构

一个规则文件是 **JSON 数组**，或 `{"rules": [...]}` 对象。两种都接受：

```json
[
  {
    "id": "vscode",
    "name": "VS Code 缓存",
    "detect": ["%APPDATA%\\Code"],
    "include": ["%APPDATA%\\Code\\Cache", "%APPDATA%\\Code\\GPUCache"],
    "exclude": ["%APPDATA%\\Code\\Cache\\keep"],
    "risk": "low",
    "requires_close": ["Code.exe"],
    "delete_mode": "contents",
    "note": "不含 User 设置与工作区数据。"
  }
]
```

**加载是"逐条校验、跳过非法项"**：一条规则写错不会让整个文件失效，
错误会以 `(序号, 原因)` 形式返回（`load_rules_with_errors`），并在界面上提示。

---

## 2. 字段表

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | string | ✅ | — | 唯一标识，建议小写+下划线；重复会被后者覆盖（按加载顺序） |
| `name` | string | ✅（建议） | — | 界面展示名 |
| `category` | string | ❌ | — | 分组，用于界面折叠 |
| `detect` | string[] | ❌ | `[]` | 存在性探测；**全部不存在则跳过此规则**（避免给没装的软件建条目） |
| `include` | string[] | ✅ | — | 命中路径，支持环境变量与 `glob` 通配 |
| `exclude` | string[] | ❌ | `[]` | 排除路径，优先级高于 `include` |
| `risk` | `low`/`medium`/`high` | ❌ | `low` | 风险等级，决定默认是否勾选 |
| `requires_close` | string[] | ❌ | `[]` | 建议先关闭的进程名（仅提示，不自动杀进程） |
| `admin` | bool | ❌ | `false` | 是否需要管理员权限（界面打标；程序启动即管理员） |
| `delete_mode` | `contents`/`self` | ❌ | `contents` | `contents`=只清目录内容；`self`=连目录本身一起删 |
| `note` | string | ❌ | `""` | 说明"删了会怎样"，直接展示给用户 |
| `max_matches` | int ≥1 | ❌ | 全局 20000 | 该规则的最大命中数，超出截断（防通配炸盘） |
| `requires_confirm` | bool | ❌ | `false` | 强制二次确认（即使 risk=low） |

**未知字段会让整条规则被拒绝**（`未知字段：xxx`）。这是故意的：防止拼写错误
（`exlude`）导致排除规则静默失效。

---

## 3. 路径写法

### 3.1 环境变量

支持 `%VAR%` 与 `$VAR` 两种写法，按当前用户环境展开：

```json
"%LOCALAPPDATA%\\npm-cache"
"%APPDATA%\\Code\\Cache"
"%USERPROFILE%\\.gradle\\caches"
```

展开后若**仍含 `%`**（变量不存在），该条命中**直接放弃**，不会退化成相对路径。

可用变量：`%USERPROFILE%`、`%LOCALAPPDATA%`、`%APPDATA%`、`%ProgramData%`、
`%SystemRoot%`、`%TEMP%`、`%ProgramFiles%`、`%ProgramFiles(x86)%`。

> 规则**不应**硬编码用户名或盘符（`C:\Users\张三\...`），否则换机即失效。
> 硬编码盘符不是安全漏洞，但会被视为低质量规则。

### 3.2 通配

使用 Python `glob` 语义（`glob.glob(..., recursive=True)`）：

| 写法 | 含义 |
| --- | --- |
| `*` | 单层任意名 |
| `?` | 单字符 |
| `**` | 递归（谨慎使用，容易被 `max_matches` 截断） |
| `[abc]` | 字符集 |

```json
"%LOCALAPPDATA%\\JetBrains\\*\\caches"
"%LOCALAPPDATA%\\*\\EBWebView\\*\\Cache"
```

### 3.3 排除

`exclude` 同时支持通配与"子树包含"判断：

```json
{
  "include": ["%APPDATA%\\Code\\logs"],
  "exclude": ["%APPDATA%\\Code\\logs\\important.log"]
}
```

`exclude` 命中后，该路径连同其子树都不会进入清理列表。

---

## 4. 安全约束（重要）

规则不是"想删就能删"。每个命中路径都要过两道独立的闸：

### 4.1 第一道：安全根（`safe_guard`）

目标必须**严格位于**以下根内（规范化后比较，且解析 junction 最终路径）：

```text
%LOCALAPPDATA%
%APPDATA%
%USERPROFILE%\AppData\LocalLow
%ProgramData%
%SystemRoot%\Temp
%SystemRoot%\SoftwareDistribution\Download
%SystemRoot%\Logs
%SystemRoot%\Panther
%SystemRoot%\ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization
%USERPROFILE%\.cache
%USERPROFILE%\.nuget
%USERPROFILE%\.gradle
%USERPROFILE%\.m2
%USERPROFILE%\go\pkg
%USERPROFILE%\.cargo
%TEMP%
```

**不在安全根内 → 拒绝**，归入 `unsafe` 桶，界面上如实显示"已拦截"。

### 4.2 第二道：保护目录（`critical_guard`）

即使落在安全根内，以下位置也一律拒绝：

| 类型 | 路径 |
| --- | --- |
| 用户文档类（含子树） | `Documents`、`Desktop`、`Pictures`、`Music`、`Videos`、`Downloads`、`OneDrive` |
| 系统核心（含子树） | `Windows\System32`、`SysWOW64`、`WinSxS`、`Fonts` |
| 根目录（仅精确匹配） | `%USERPROFILE%`、`%SystemRoot%`、`%ProgramData%`、`Program Files`、`Program Files (x86)` |
| 系统数据（含子树） | `Roaming\Microsoft\Windows`、`Local\Microsoft\Windows`、`ProgramData\Microsoft\Windows`、`Windows Defender` |

> `Program Files\Foo` 这类子目录是**合法**清理目标（很多安装器把缓存放这里），
> 所以 `Program Files` 本身只做精确匹配拒绝，不封禁整棵子树。

### 4.3 第三条红线：不做根级通配

出现以下写法会被静态分析拒绝（导入时即报错，不进扫描）：

```json
"include": ["C:\\*"]          // 盘符根通配
"include": ["%USERPROFILE%\\*"] // 用户根通配
"include": ["**\\*"]          // 无锚点递归
```

原因：这类规则一旦匹配到 `Documents`，即使护栏拦住，也会产生海量 `unsafe` 噪声，
让用户误以为"程序想删我的文档"。

### 4.4 junction / 符号链接

护栏解析的是**最终路径**（`GetFinalPathNameByHandleW`）。
若 `%LOCALAPPDATA%\Foo` 是指向 `D:\Important` 的 junction，
则 `%LOCALAPPDATA%\Foo\*` 的命中会被解析成 `D:\Important\*`，
不在安全根内 → 拒绝。**这是刻意设计**：宁可漏清，不可误删。

---

## 5. 风险等级与默认勾选

| risk | 默认勾选 | 二次确认 | 典型例子 |
| --- | --- | --- | --- |
| `low` | ✅ | 否 | 浏览器缓存、着色器缓存、日志 |
| `medium` | ❌ | ✅ | npm/pip 缓存（删后要重下）、离线歌曲 |
| `high` | ❌ | ✅ + 输入确认词 | `pnpm store`（硬链接失效）、系统级数据 |

`risk` 影响的是**交互**，不影响护栏——高风险规则同样要过安全根检查。

写规则时的判断标准：

- 删了**立刻无感**（会自动重建）→ `low`
- 删了**要重新下载/重新登录/丢历史** → `medium`
- 删了**可能让已装项目/环境坏掉** → `high`

`note` 必须写清后果，不要写"清理缓存"这种废话。

---

## 6. 完整示例

### 6.1 简单缓存（低风险）

```json
{
  "id": "discord_cache",
  "name": "Discord 缓存",
  "detect": ["%APPDATA%\\discord"],
  "include": [
    "%APPDATA%\\discord\\Cache",
    "%APPDATA%\\discord\\Code Cache",
    "%APPDATA%\\discord\\GPUCache"
  ],
  "risk": "low",
  "requires_close": ["Discord.exe"],
  "delete_mode": "contents",
  "note": "首次启动会重新下载资源，短暂变慢。"
}
```

### 6.2 高风险 + 强制确认

```json
{
  "id": "pnpm_store",
  "name": "pnpm store",
  "detect": ["%LOCALAPPDATA%\\pnpm\\store"],
  "include": ["%LOCALAPPDATA%\\pnpm\\store"],
  "risk": "high",
  "requires_confirm": true,
  "delete_mode": "contents",
  "max_matches": 1,
  "note": "建议优先用 pnpm store prune；直接删除会使已装项目硬链接失效，需重装依赖。"
}
```

### 6.3 带排除

```json
{
  "id": "jetbrains_caches",
  "name": "JetBrains IDE 缓存",
  "detect": ["%LOCALAPPDATA%\\JetBrains"],
  "include": [
    "%LOCALAPPDATA%\\JetBrains\\*\\caches",
    "%LOCALAPPDATA%\\JetBrains\\*\\log"
  ],
  "exclude": ["%LOCALAPPDATA%\\JetBrains\\*\\caches\\index-keep"],
  "risk": "low",
  "requires_close": ["idea64.exe", "pycharm64.exe"],
  "delete_mode": "contents",
  "note": "不含 config 配置；重建索引会让首次打开项目变慢。"
}
```

---

## 7. Winapp2.ini 导入

「缓存清理」页支持导入外部 `winapp2.ini`。这是**兼容手段**，不是原生格式：

| 支持 | 不支持 |
| --- | --- |
| `[Section]`、`FileKey`、`ExcludeKey`、`Detect`、`DetectFile` | `RegKey`（不改注册表） |
| `RECURSE`、`REMOVESELF` | `LangSecRef`、`Warning`、`Default` 等元信息 |
| `%LocalAppData%` 等变量 | 相对路径、`|` 分隔的多路径组合（部分支持） |

转换规则：

- 每个 section 变成一条规则，`id` 加前缀 `winapp2_`；
- `REMOVESELF` **默认降级为 `delete_mode=contents`**，且 `requires_confirm=true`；
- 默认 `max_matches=2000`，防止某条通配规则炸盘；
- 导入后**先跑静态分析**，报错项不导入。

> **许可提醒**：winapp2.ini 及其衍生规则可能采用 CC BY-NC-SA / CC BY-SA。
> 本项目不随包分发任何 winapp2 规则文件；你导入的规则须遵守其原许可，
> 且不得视为本项目 Apache-2.0 授权的一部分。

---

## 8. 规则包（3.x）

单条规则之外，3.x 支持"规则包"，带签名与回滚：

```json
{
  "schema": 1,
  "id": "com.example.devclean",
  "name": "开发者缓存包",
  "version": "1.0.0",
  "publisher": "com.example",
  "rules": [ ... ],
  "signature": "<base64url(Ed25519(canonical_json_without_signature))>"
}
```

安装流程（缺一不可）：

1. 用管理员配置的发布者公钥（`rules/trusted_publishers.json`）验签；默认信任库为空，需先加入离线私钥对应的真实公钥；
2. 静态分析：根级通配、绝对路径、超量命中、`REMOVESELF`；
3. `dry_run(limit=200)`：列出前 200 条命中与总量，用户确认；
4. 安装并保留上一版本，支持一键 `rollback`。

签名只证明**来源**，不证明**意图善意**。所以 dry-run 不能省。

---

## 9. 校验清单（提交规则前自查）

- [ ] `id` 唯一、小写、无空格
- [ ] `include` 非空，且用环境变量而非硬编码用户名/盘符
- [ ] 命中路径落在[安全根](#41-第一道安全根safe_guard)内
- [ ] 没有根级通配（`C:\*`、`%USERPROFILE%\*`）
- [ ] `note` 写清"删了会怎样"，不是"清理缓存"
- [ ] `risk` 与后果匹配（要重新下载 → 至少 `medium`）
- [ ] 需要关软件的，填 `requires_close`
- [ ] 本地跑一遍：`python -m unittest tests.test_clean_rules -v`
- [ ] 在真机上试一次 dry-run，确认命中数量和预期一致

跑测试：

```bash
python -m unittest tests.test_clean_rules -v
```
