# ADR-0004：下架 2.x 旧品牌 Release 资产（治理例外）

- 状态：已接受
- 日期：2026-12-02
- 相关：[GOVERNANCE.md](https://github.com/H-S-10086/heshu-hs/blob/main/GOVERNANCE.md)、[TRADEMARK.md](https://github.com/H-S-10086/heshu-hs/blob/main/TRADEMARK.md)、[SECURITY.md](https://github.com/H-S-10086/heshu-hs/blob/main/SECURITY.md)

## 背景

2.0 / 2.1 的 Release 资产仍使用旧包名 `com.cleanmaster.link`、旧品牌
`CleanMasterLink.apk` 与旧协议，且这些版本与 3.x 的包名、签名、协议均不兼容，
已无法覆盖升级。继续在公网提供这些二进制，只会带来：

1. 与第三方知名产品名称混淆的商标/不正当竞争风险；
2. 旧协议与旧加密继续流通，安全修复无法覆盖；
3. 用户误装旧版后无法升级到 3.x，产生支持负担。

`GOVERNANCE.md` 原先规定"已发布版本永不删除"。该规则用于防止维护者随意撤包，
但不应阻止因法律或供应链风险进行的**下架**。

## 决策

1. 删除 GitHub Release 页面上的 v2.0.0 / v2.1.0 **资产**；
2. **保留**对应 git tag 与源码，历史可审计、可自行构建；
3. 在 `GOVERNANCE.md` 中为"商标/法律风险、供应链投毒、签名密钥泄露"增加下架例外；
4. 后续如需撤回版本，必须提交 ADR 并在 Release Notes / SECURITY 中说明原因。

## 后果

- 仍在使用 2.x 的用户无法从本仓库直接下载旧安装包；源码 tag 保留，可自行构建，
  但不再提供安全更新。
- 3.x 的官方 Release 不受影响；Android 3.0 使用新包名 `io.heshu.hs` 与私有签名密钥。
- 下架不等于删除历史：tag、CHANGELOG 与 ADR 均可追溯。

## 复审条件

- 若未来建立独立的旧版本归档（明确标注"不维护/不安全"），可重新提供只读下载；
- 若商标权属或品牌策略变化，重新评估是否恢复。
