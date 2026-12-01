HeShu HS fixed development signing key
======================================

Files:
  heshu-dev.jks   固定开发签名密钥（alias: cleanmaster）
  heshu-dev.pass  对应口令（公开，仅用于本项目构建）

Why:
  Android 强制要求 APK 签名，而且覆盖安装必须使用同一把密钥。
  为了让任何 clone 构建出的开发包签名一致、便于本地覆盖安装，
  项目内置这套固定的“公开开发密钥”。

Scope:
  只用于 io.heshu.hs.dev 开发包与本地构建。
  官方 Release（io.heshu.hs）使用私有发布密钥，私钥只存放在
  GitHub Actions Secrets（HS_KEYSTORE_B64 / HS_KS_PASS）与维护者离线备份中，
  不进入仓库。官方证书 SHA-256 指纹见仓库根目录 SECURITY.md。

Security:
  口令是公开的，任何人都能签出 io.heshu.hs.dev 包；开发包与官方包
  包名不同，不能互相覆盖。请只从官方 Release 安装官方包。

Do not:
  - 不要用 --new-key 重建开发密钥（会导致开发包无法覆盖安装）；
  - 不要把此密钥用于 Google Play / 应用商店或任何官方分发。
