# 合枢 HS 文档

欢迎。这里是 **合枢 HS** 的完整文档：从"怎么用"到"为什么这样实现"。

> 当前版本：PC 3.0.0 / Android 3.0.0（versionCode 17）
> 许可证：Apache-2.0 · 零遥测 · 无广告 · 无捆绑

---

## 这是什么

合枢 HS 有两个能力域，装在一起：

1. **可信清理**：扫描 Windows 垃圾、缓存、注册表残留、大文件，**每一项标注来源与风险**，
   删除走隔离区，可整批回滚。
2. **设备协同**：同一局域网内把 Android 手机变成电脑的剪贴板、通知中心、麦克风与文件中转站，
   数据不经过任何服务器。

两端都是原生实现：PC 用 Python 标准库 + tkinter，Android 用原生 Java 且**不依赖 AndroidX**。

## 我该从哪读

| 你的身份 | 建议路径 | 预计耗时 |
| --- | --- | --- |
| 第一次用 | [用户手册](user-guide.md) → [常见问题](faq.md) | 15 分钟 |
| 装到公司电脑 | [管理员手册](admin-guide.md) → [隐私政策](https://github.com/H-S-10086/heshu-hs/blob/main/PRIVACY.md) | 20 分钟 |
| 想审计代码 | [架构](architecture.md) → [威胁模型](threat-model.md) → [ADR-0002](adr/0002-custom-crypto.md) | 40 分钟 |
| 想接协议 | [协议](protocol.md) → [PROTOCOL_V2_SPEC](https://github.com/H-S-10086/heshu-hs/blob/main/PROTOCOL_V2_SPEC.md) | 30 分钟 |
| 想写规则 | [规则格式](rules-format.md) | 10 分钟 |
| 想写插件 | [RFC-0001 插件 API](https://github.com/H-S-10086/heshu-hs/blob/main/rfcs/0001-plugin-api.md)（提案，未实现） | 20 分钟 |
| 出问题了 | [故障排查](troubleshooting.md) | 按需 |

## 版本与兼容性一览

| 组成 | 版本 | 备注 |
| --- | --- | --- |
| PC 端 | 3.0.0 | 可执行文件 `合枢HS.exe`；从旧名版本升级时安装器自动卸载旧版 |
| Android 端 | 3.0.0（versionCode 17） | 包名 `io.heshu.hs`，从 2.x 升级需卸载重装 |
| 链路协议 | v2（含 3.x 兼容扩展） | 见 [协议](protocol.md) |
| 规则 schema | 1 | 见 [规则格式](rules-format.md) |
| 配置 schema | 3 | 迁移器随 `hs_config` 落地（3.x） |
| 插件 API | 提案（未实现） | 见 [RFC-0001](https://github.com/H-S-10086/heshu-hs/blob/main/rfcs/0001-plugin-api.md) |

## 文档地图

```text
docs/
├── index.md                 ← 你在这里
├── user-guide.md            日常使用、清理、协同、撤销
├── admin-guide.md           批量部署、策略、审计、卸载
├── architecture.md          分层、模块职责、线程模型、数据流
├── threat-model.md          资产、威胁、缓解、残余风险
├── protocol.md              v2 契约摘要 + v3 扩展
├── rules-format.md          清理规则 JSON schema 与安全约束
├── troubleshooting.md       症状 → 原因 → 处置
├── faq.md                   高频问答（含"为什么不做某事"）
└── adr/                     架构决策记录（不可变）
    ├── 0001-open-source-license.md
    └── 0002-custom-crypto.md
```

## 本地构建文档站

```bash
pip install mkdocs-material
mkdocs serve            # http://127.0.0.1:8000
mkdocs build --clean    # CI 同款构建（站外链接警告不阻断）
```

在线站点：<https://h-s-10086.github.io/heshu-hs/>，由 `.github/workflows/docs.yml`
在 `docs/` 或 `mkdocs.yml` 变更时自动部署。
文档改动与代码改动同流程：一个 PR 一件事；发现文档与实现不一致，
**以代码为准并提 Issue 修文档**——文档漂移本身就是 bug。
