# 治理模型（GOVERNANCE）

本文说明合枢 HS 的决策权、提案流程与发布节奏。目标是：**单人可维护，多人可扩展**——
在只有一位维护者时保持决策效率，在出现第二位长期贡献者时自动转为多人共治，避免
"巴士因子 = 1" 演变成项目风险。

> **当前适用范围**：项目处于 1 人维护、0 star 的起步期，仅执行第 1 节 BDFL 与
> 第 2 节「安全修复例外」。委员会迁移、RFC 公示期、6 周发布节奏、LTS 等条款是
> **目标模型**，在达到第 1 节激活条件前不构成流程义务。

## 1. 角色

| 角色 | 产生方式 | 权限 |
| --- | --- | --- |
| 用户 User | 使用产品 | 提 Issue、参与讨论、提交 PR |
| 贡献者 Contributor | 有 ≥1 个被合并的 PR | 认领 `good first issue`、参与 RFC 讨论 |
| 审查者 Reviewer | 由维护者邀请，≥10 个被合并 PR 且持续 3 个月 | 审批 PR、打 `ready-to-merge` 标签 |
| 维护者 Maintainer | 由现任维护者一致同意 | 合并 PR、发版、管理密钥与发布渠道 |
| BDFL（终身仁慈独裁者） | 项目发起人，当前为 [@H-S-10086](https://github.com/H-S-10086) | 对争议提案做最终裁决、持有发布签名密钥 |

**当前状态：BDFL 阶段（1 位维护者）。**

升级条件（满足任一条即启动角色迁移）：

- 出现第 2 位连续 6 个月每月至少 5 次有效贡献的贡献者；
- 任一自然季度社区 RFC 数量 ≥ 10 且 BDFL 无法在 14 天内响应；
- BDFL 主动提名。

升级后进入 **维护者委员会阶段**：3 人以上维护者，技术决策以「懒共识（lazy consensus）」
推进，2/3 同意即可合并；BDFL 保留否决权，但否决必须在 Issue 中写明技术理由。

## 2. 决策分层

不同量级的改动走不同通道，避免小事开会、大事拍脑袋。

| 层级 | 适用范围 | 决策方式 | 时限 |
| --- | --- | --- | --- |
| L0 日常 | 文档修正、拼写、测试补充、依赖的无行为升级 | 任意 Reviewer 批准即可合并 | 无 |
| L1 常规 | 新功能、UI 调整、规则格式兼容扩展 | 1 位 Reviewer + CI 绿 | 5 个工作日无异议即合并 |
| L2 RFC | 协议变更、配置 schema 破坏性变更、插件 API、许可证/治理变更 | RFC 文档 + 公示 7 天 | 至少 1 位维护者批准 |
| L3 宪法级 | 更换许可证、商标转让、引入遥测、商业模式变更 | 维护者一致同意 + 社区公示 14 天 | 需 ADR 记录 |

**安全修复例外**：涉及已披露漏洞的修复可直接合并后补 RFC，但必须在 7 天内补交 ADR。

## 3. RFC 流程

1. **起草**：复制 `docs/adr/0000-template.md` 到 `docs/adr/` 之外，命名
   `rfcs/NNNN-<slug>.md`（`rfcs/` 目录在首个 RFC 提交时创建）。
2. **提交**：开 PR，标题 `RFC: <标题>`，正文包含：动机、现状、方案对比（≥2 个）、
   兼容性影响、回滚方式、测试计划。
3. **公示**：合并入 `rfcs/` 后公示 **7 个自然日**，在 Issue 与 Discussions 同步。
   涉及协议/安全的 RFC 公示 **14 天**。
4. **决议**：到期后由维护者给出 `accepted` / `rejected` / `deferred` 结论，
   理由写入 RFC 末尾的「决议」小节。
5. **落地**：accepted 的 RFC 拆成实现 PR；实现完成且发布后，把结论沉淀为
   `docs/adr/NNNN-*.md`（不可变的架构决策记录）。

**否决**必须给出可执行的反驳理由（例如"会让 v2 客户端无法降级"），
不接受"我不喜欢"。

## 4. 发布节奏（Release Cadence）

| 通道 | 频率 | 内容 | 版本号规则 |
| --- | --- | --- | --- |
| `stable` | 每 6 周一次，或积累 ≥3 个 P1 修复时提前 | 仅修 bug 与小改进 | `3.x.y` |
| `beta` | stable 前 1 周 | 候选版本，功能冻结 | `3.x.y-beta.N` |
| `nightly` | 每日（可选，仅源码 zip，不签名） | main 分支快照 | `3.x.y.dev<日期>` |
| 安全补丁 | 随时 | CVE / 高危漏洞 | `3.x.y+security.N` |

规则：

- **PC 与 Android 必须成对发布**。仅当协议未变且已在 ADR 说明时才允许单独发一端，
  且另一端必须在 2 周内跟进。
- 每个 stable 版本必须同时产出：安装包、APK、`SHA256SUMS`、SBOM（CycloneDX）、
  Release Notes（由 `CHANGELOG.md` 顶部条目生成）。
- 版本号唯一来源是 `version.py`，任何发布面漂移都会让 CI 失败（见
  `tests/test_version_consistency.py`）。
- 已发布版本原则上不删除；但涉及**商标/法律风险、供应链投毒、签名密钥泄露**时，
  维护者可下架对应 Release 资产（保留 git tag 与 ADR 记录，见
  [ADR-0004](docs/adr/0004-withdraw-old-releases.md)），并发布安全公告。
- 长期支持（LTS）：每 4 个 minor 版本指定一个 LTS，提供 12 个月安全修复。

## 5. 合并与审查

- 任何改动都需要 PR，包括维护者自己的改动（可由另一位 Reviewer 事后 review）。
- **必须两人审查**的改动：加密与协议（`hs_crypto.py`、`ws_server.py`、
  `link_service.py`）、删除逻辑（`hs_cleancore.py`、`shredder.py`）、
  权限与提权路径、CI 与发布脚本。
- 禁止自审自合上述模块（BDFL 阶段例外，但需在 PR 中留下自查清单）。
- CI 必须全绿：compileall、unittest（3.10/3.11/3.12）、版本守卫、CodeQL、
  gitleaks。

## 6. 发布权限与密钥

- **官方 Android 签名私钥**由 BDFL 独占持有：CI 只从 GitHub Actions `release`
  环境 Secrets（`HS_KEYSTORE_B64` / `HS_KS_PASS`）注入，另存离线加密备份；
  构建时临时解码到系统临时目录，签名后删除；私钥与口令**不入库、不入包、
  不上传 artifact、不打印**。
- **仓库不保留任何开发密钥**：本地首次构建运行
  `python android/build_apk.py --new-key`，密钥生成到 `~/.heshu/dev.jks`。
  开发包使用 `io.heshu.hs.dev`，不得用于官方分发；官方包与开发包包名不同，
  不能互相覆盖。
- 官方证书 SHA-256 指纹公布在 [SECURITY.md](SECURITY.md) 与 Release 附件
  `APK-CERT-SHA256.txt`；密钥轮换需 ADR 记录并同步更新这两处。
- 丢失密钥的处置：Android 因包名/签名变更**无法覆盖升级**，必须发布新包名并
  在旧版内置迁移提示（详见 `RELEASE_CHECKLIST.md` 的「密钥丢失预案」）。

## 7. 冲突解决

1. 技术分歧：先在 Issue 内对齐事实与约束，仍不一致则升级为 RFC。
2. 人际冲突：按 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) 处理。
3. 治理争议：BDFL 裁决，但裁决必须书面化并可被后续 RFC 推翻。

## 8. 修改本文件

GOVERNANCE.md 属于 L2 级变更：需 RFC + 公示 7 天 + 维护者批准。
