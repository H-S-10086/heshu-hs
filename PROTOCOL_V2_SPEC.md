# 合枢 HS 链路协议 v2 统一实现规范（PC 与 Android 必须完全一致）

本文件是修复工作中 PC 端与 Android 端的**共同契约**。两端实现必须逐字遵循；任何偏离视为回归。

## 0. 设计原则

- v2 的安全根不是 6 位配对码，而是**二维码中带出的 256-bit 会话密钥** `key`。配对码只作为人工核对/兼容展示。
- 所有凭据、剪贴板、文字、通知、文件元数据、麦克风控制与音频，在 v2 会话中一律加密 + MAC。
- UDP 发现仍明文（只含设备名/IP，不含凭据），但所有**连接协商**消息必须带 HMAC。
- 保留 v1 兼容开关 `allow_legacy`，默认 **false**；v1 只能绑 `127.0.0.1`，且 UI 必须显著警告。

## 1. 数据结构

### 1.1 配对二维码（Wi-Fi）

```
cmlink://pair?ip=<ip>&port=<port>&code=<6digits>&name=<urlencoded>&v=2&t=<b64u>&k=<b64u>&n=<b64u>&u=<b64u>
```

- `t`: 32 字节 token（`secrets.token_bytes(32)`），b64url 无填充
- `k`: 32 字节会话密钥（`secrets.token_bytes(32)`）
- `n`: 16 字节会话 nonce（`secrets.token_bytes(16)`）
- `u`: 32 字节 UDP HMAC 密钥（每安装持久保存）
- `code`: 6 位数字，仅展示/人工核对，不再作为唯一凭据

PC 在生成二维码时即把 `(token, key, nonce, code, created_at, expires_at)` 注册进配对表；配对凭据**长期有效，直到设备被移除/吊销**；token 首次使用后**绑定源 IP**，换 IP 需重新确认（宽松绑定：同一 /24 内允许）。

### 1.2 蓝牙二维码

```
cmlink://bt?mac=<mac>&token=<b64u>&name=<urlencoded>&v=2&k=<b64u>&n=<b64u>&u=<b64u>
```

`token/k/n/u` 含义同上；v2 配对凭据长期有效，直到设备被移除/吊销。

### 1.3 b64url 定义

标准 Base64，字符 `+`→`-`、`/`→`_`，**去掉末尾 `=`**。解码时按 4 的倍数补 `=`。

## 2. 加密原语 `hs_crypto` / `HsCrypto`

仅用标准库：`hashlib.sha256` + `hmac`。**不使用 AES-GCM**（无第三方依赖），以 HMAC-SHA256 计数器模式流加密 + 独立 HMAC 标签达到等价的机密性与完整性（Encrypt-then-MAC）。需在文档中如实说明。

### 2.1 流密钥

```
stream(key32, nonce16, seq:uint64, length) =
    b"".join(HMAC_SHA256(key, b"HS-ENC|" + nonce16 + seq.to_bytes(8,"big") + i.to_bytes(4,"big"))
             for i in range(ceil(length/32)))[:length]
```

### 2.2 封包

```
seal(plaintext_bytes, seq) -> base64url( seq(8B big-endian) || ciphertext || tag(16B) )
ciphertext = plaintext XOR stream(key, nonce, seq, len(plaintext))
tag = HMAC_SHA256(key, b"HS-MAC|" + nonce + seq(8B) + ciphertext)[:16]
```

### 2.3 解包

```
open(blob, expected_seq) -> plaintext
```

- 解码失败、长度 < 25、seq != expected_seq、tag 常量时间比较失败 → 抛 `CryptoError`，调用方**立即断开连接**。
- 成功后 `expected_seq += 1`。重放/乱序一律拒绝。
- 两端 `seq` 从 **1** 开始，每个方向独立计数。

### 2.4 用途

- **所有 WS/BS 业务帧**（包括 `welcome`、`ping`、`pong`、`text`、`clipboard`、`notification`、`file`、`bt_file`、`mic_start`、`mic_ack`、`bye`、`kick`）的 JSON UTF-8 明文先 `seal` 后再作为帧载荷发送。接收端先 `open` 再 `json.loads`。
- 握手阶段的控制头仍为明文 HTTP 头（含 `X-Transfer-Token`）。

### 2.5 每连接密钥派生（必须）

二维码内的 `key32 / nonce16` 是长期凭据。**禁止**在多条连接上直接复用同一组
`key/nonce` 并从 `seq=1` 开始加密，否则构成两次一密（keystream reuse）。

客户端在 WS/蓝牙升级请求中必须携带：

```
X-HS-Conn-Nonce: <b64url(16 字节随机数)>
```

双方按 HKDF-like（salt=`HeShuHS-v2-HKDF-SALT`）派生：

```
conn_key    = hkdf(frame_key,   b"hs-conn-key|"   + conn_nonce, 32)
conn_nonce' = hkdf(frame_nonce, b"hs-conn-nonce|" + conn_nonce, 16)
```

- 之后的 `stream/seal/open` 使用 `conn_key / conn_nonce'`，`seq` 仍从 1 起；
- 服务端对 v2 token 缺少该头时返回 426（蓝牙同样），不得回退旧派生；
- 固定向量：`tests/test_fix_crypto.py`、`android/tests/HsCryptoTest.java`。

## 3. HTTP 请求签名

适用路径：`/api/files`、`/api/messages`、`/api/text`、`/api/upload`、`/download/...`、`/api/preview/...`、`/api/revoke`、`/api/pair`（v2）。浏览器 UI 路径沿用原 PIN 机制。

客户端请求头：

```
X-Transfer-Token: <token b64u>
X-HS-Sig: <seq>;<ts>;<nonce>;<sig>
X-HS-Client: hs-android-v2
```

- `seq`: 每客户端单调递增整数，从 1 开始（与 WS seq 独立）
- `ts`: Unix 秒（允许 ±300s 时钟偏差）
- `nonce`: 16 字节随机 hex
- `sig = HMAC_SHA256(key, "HSHTTP|" + method + "|" + path + "|" + ts + "|" + nonce + "|" + seq + "|" + sha256(body).hexdigest()).hex()`

服务端校验顺序：token → TTL/IP 绑定 → ts → nonce 未用（缓存 10 分钟）→ seq > last_seq → HMAC 常量时间比较。任一步失败返回 401/403，且**不执行业务逻辑**。

`/api/pair` 的 v2 请求也签名，body 包含 `{code, v:2}`，服务端验证 code 未消费且签名正确后返回 token；若 token 已由二维码带出，则 Android 直接跳过此步。

## 4. UDP 消息

所有 v2 UDP JSON 消息增加字段：

```
"v": 2, "mac": HMAC_SHA256(u, canonical_json(fields_without_mac)).hex()[:32]
```

`canonical_json` = `json.dumps(obj, sort_keys=True, separators=(",",":"), ensure_ascii=False)` 的 UTF-8 字节。

- 服务端对每条收到的 UDP 消息先校验版本与 MAC；无 `mac` 或 MAC 错误 → 丢弃（除非 `allow_legacy=true`）。
- `reqId` / `sessionId` 改为 `uuid.uuid4().hex`（128 bit）。
- **token 不再通过 UDP 传输**。`CONNECT_ACCEPT` 只携带 `grant_code`（一次性，60s TTL），Android 收到后用 `/api/pair` 用 `grant_code + code` 交换 token；v2 QR 配对流程不走 UDP 连接协商。
- 路由器/发现消息不携带 token、key、PIN。

## 5. 会话生命周期

- 配对凭据长期有效；只有移除设备、吊销或跨网段更换 IP 时才需要重新确认。
- 首次使用绑定源 IP；同 /24 内可继续使用，跨网段需重新确认。
- `POST /api/revoke` 或 `revoke_all` 撤销后 ≤1s 内关闭所有通道（立即遍历会话关闭，不依赖 5s 轮询）。
- 服务端维护 `last_seq`（HTTP 与 WS 各自），进程重启后从持久化状态恢复；如无法恢复则强制重新配对。
- 全局默认 PIN：首次启动生成 16 位随机 PIN 写入 `%LOCALAPPDATA%\HeShuHS\config.json` 并显示在界面；空 PIN 时 HTTP/WS 只绑 `127.0.0.1`，UDP 发现禁用。

## 6. 兼容性

- `allow_legacy=false`（默认）：拒绝所有 v1 客户端、无签名请求、无 MAC 的 UDP 消息。
- 显式打开 `allow_legacy=true` 时：v1 仅允许本机 `127.0.0.1`；UI 显示红色警告"兼容模式仅用于调试，存在明文风险"。
- CHANGELOG 与 README 必须说明 v2 需要两端同时升级；旧版 Android 无法连接新版 PC（除非手动开启兼容模式）。
