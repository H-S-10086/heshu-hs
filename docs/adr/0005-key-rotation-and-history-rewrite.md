# ADR-0005：签名密钥轮换与仓库历史重写

- 状态：已接受
- 日期：2026-12-02
- 相关：[SECURITY.md](https://github.com/H-S-10086/heshu-hs/blob/main/SECURITY.md)、[GOVERNANCE.md](https://github.com/H-S-10086/heshu-hs/blob/main/GOVERNANCE.md)、[RELEASE_CHECKLIST.md](https://github.com/H-S-10086/heshu-hs/blob/main/RELEASE_CHECKLIST.md)

## 背景

3.0.0 早期仓库内置了一套"公开开发密钥"
`android/keystore/heshu-dev.jks` 及其口令 `heshu-dev.pass`，用于保证任何
clone 构建出的开发包签名一致。该设计在 3.0.0 安全审计中被认定为供应链风险：

1. 公开私钥可以被任何人用来伪造 `io.heshu.hs.dev` 包；
2. 口令字面值随文件进入 git 历史，只删除当前文件无法阻止从旧提交检出；
3. 官方发布密钥也需与已公开材料彻底切割，避免用户混淆两类签名。

任何能读取旧历史的人都可以用旧密钥签名，因此"给旧 jks 换口令"没有意义，
必须同时轮换密钥并重写历史。

## 决策

1. **生成全新官方发布密钥**：RSA 4096、PKCS12，别名 `heshu`；
   私钥只存维护者离线加密备份与 GitHub Actions `release` 环境 Secrets
   （`HS_KEYSTORE_B64` / `HS_KS_PASS` / `HS_KS_ALIAS`）。旧官方密钥永久废弃。
2. **构建期临时解码**：CI 仅在签名步骤把 base64 解码到系统临时目录，
   签名完成后立即删除；签名材料不上传 artifact、不 echo、不入包。
3. **开发密钥移出仓库**：`python android/build_apk.py --new-key` 默认生成
   `~/.heshu/dev.jks` 与 `~/.heshu/dev.pass`；仓库内不再保留任何 jks/pass。
4. **历史重写**：使用 `git filter-repo` 从所有分支与 tag 中删除
   `android/keystore/heshu-dev.jks`、`heshu-dev.pass`，并用 `--replace-text`
   清除口令字面值；重写前先做 `git clone --mirror` 离线备份。
5. **验证门槛**：`git log --all --full-history` 与
   `git rev-list --all --objects` 均无 `heshu-dev` 输出，gitleaks 全历史扫描通过后，
   才允许 force push 所有分支与 tag。
6. **公告**：提前在仓库 Issue 与 Release Notes 说明历史重写、旧 clone/fork 失效、
   Android 需卸载重装。

## 备选方案

### 方案 A（选中）：轮换 + 历史重写 + force push
- 优点：旧密钥与口令从历史和远端彻底消失，审计可验证。
- 缺点：所有提交 SHA 变化，fork/clone 必须重建；已有安装需卸载重装。

### 方案 B：只删当前文件、保留历史
- 优点：无破坏性操作。
- 缺点：旧密钥仍可从历史检出，等于没有轮换；不可接受。

### 方案 C：保留旧密钥但更换口令
- 优点：改动最小。
- 缺点：公开私钥本身已泄露，换口令不改变"任何人都能签名"的事实。

## 后果

- 所有分支与 tag 的提交 SHA 改变，旧 clone/fork 无法直接快进合并，需重新 clone。
- Android 官方包签名变化：`io.heshu.hs` 无法覆盖安装旧包，用户必须先卸载；
  本地数据需提前导出。
- 旧镜像备份仅作离线取证/回滚用途，不再用于构建或分发。
- gitleaks 恢复 `fetch-depth: 0` 全历史扫描，后续任何密钥入库都会使 CI 变红。

## 复审触发条件

- 若 GitHub 提供无需重写历史的密钥吊销/签名迁移机制，可重新评估此流程；
- 若发布密钥发生疑似泄露，按 `RELEASE_CHECKLIST.md` 的密钥泄露预案执行，
  并新增 ADR 记录轮换范围与通知方式。
