HeShu HS fixed development signing key
======================================

Files:
  heshu-dev.jks   固定开发签名密钥（alias: cleanmaster）
  heshu-dev.pass  对应口令（公开，仅用于本项目构建）

Why:
  Android 强制要求 APK 签名，而且覆盖安装必须使用同一把密钥。
  如果把密钥只放在某台机器上，换机/重建时就会生成新密钥，导致
  INSTALL_FAILED_UPDATE_INCOMPATIBLE，用户必须先卸载。

  因此项目内置这套固定的“公开开发密钥”，让任何 clone 构建出的 APK
  都能覆盖安装。它不是应用商店发布密钥，不要用于上架或商业分发。

Security:
  口令是公开的，任何人都能签出同包名 APK。请只从你信任的来源安装；
  应用本身仍使用会话密钥、设备 token 与用户确认来保护连接。

Do not:
  - 不要用 --new-key 重建密钥（会导致老用户无法覆盖安装）；
  - 不要把此密钥用于 Google Play / 应用商店发布。
