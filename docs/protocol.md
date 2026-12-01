# 协议

本文是**实现者视角**的协议摘要。逐字契约以 [PROTOCOL_V2_SPEC.md](https://github.com/H-S-10086/heshu-hs/blob/main/PROTOCOL_V2_SPEC.md) 为准；
本文负责讲清"为什么这样设计、怎么扩展、哪些地方容易写错"。

> 协议版本：**v2**（3.0 PC 与 3.0 Android 共同实现）。
> v3 指的是 3.x 系列在 v2 之上的**向后兼容扩展**，不是新的协议大版本。

---

## 1. 三条通道

| 通道 | 传输 | 默认端口 | 加密 | 用途 |
| --- | --- | --- | --- | --- |
| 发现 | UDP 广播 | 47777 | 明文 + HMAC | 设备名/IP 广播、连接协商 |
| 控制/传输 | HTTP | 8080（可避让） | TLS 无（局域网）+ 请求签名 | 文件上传下载、会话列表、文字消息 |
| 实时 | WebSocket | 8080（同端口复用） | 帧级加密 + MAC | 消息、剪贴板、通知、麦克风 |
| 应急 | 蓝牙 RFCOMM | — | 帧级加密 + MAC | 无网络时的降级通道 |

**为什么 UDP 不加密**：发现消息需要在双方还不共享密钥时广播（首次配对前）。
所以只放设备名与 IP，且带 HMAC 防篡改（密钥 `u` 是每安装持久的，随二维码分发）。
隐私影响已在 [PRIVACY.md](https://github.com/H-S-10086/heshu-hs/blob/main/PRIVACY.md) 披露。

---

## 2. 深链（配对二维码）

3.0 起主 scheme 为 `heshu://`，**保留 `cmlink://` 作为兼容**（旧二维码仍可识别）。

```text
heshu://pair?ip=<ip>&port=<port>&code=<6digits>&name=<urlencoded>
             &v=2&t=<b64u>&k=<b64u>&n=<b64u>&u=<b64u>
heshu://bt?mac=<mac>&token=<b64u>&name=<urlencoded>&v=2&k=<b64u>&n=<b64u>&u=<b64u>
```

| 字段 | 长度 | 含义 |
| --- | --- | --- |
| `t` | 32 B | token（`secrets.token_bytes(32)`），b64url 无填充 |
| `k` | 32 B | 会话密钥，所有帧加密与 HTTP 签名共用 |
| `n` | 16 B | 会话 nonce，参与流密钥派生 |
| `u` | 32 B | UDP HMAC 密钥，每安装持久 |
| `code` | 6 位数字 | **仅人工核对**，不再是唯一凭据 |
| `v` | — | 协议版本，当前 `2` |

`b64url`：标准 Base64，`+`→`-`、`/`→`_`，去掉尾部 `=`；解码时按 4 的倍数补 `=`。

> 兼容注意：Android 解析时**必须**同时接受 `heshu://` 与 `cmlink://`，
> 且对未知参数忽略而不报错（未来加字段不至于让旧客户端崩）。

---

## 3. 握手

```mermaid
sequenceDiagram
    participant A as Android
    participant L as PC link_service
    participant W as PC ws_server

    A->>L: UDP CONNECT_REQUEST {v:2, reqId, device, mac}
    L->>L: 校验 MAC、版本、私有地址
    L-->>A: UDP CONNECT_ACCEPT {v:2, grant_code, mac}   %% 不含 token
    A->>W: GET /ws  Upgrade
    Note over A,W: Header: X-Transfer-Token / X-HS-Device / X-HS-Client / X-HS-Conn-Nonce
    W->>W: token → 有效期 → IP 绑定 → 设备绑定 → 连接随机数
    W-->>A: welcome {v:2, proto:2, server, caps:[...]}
    A->>W: device_hello {device_id, name, app_version}   %% 3.x 扩展
    W-->>A: hello_ack {trusted:true, permissions:{...}}
```

要点：

- **token 不经 UDP**。`CONNECT_ACCEPT` 只给一次性 `grant_code`（60 s TTL），
  Android 用 `/api/pair` 换 token；二维码流程则直接带 token，跳过此步。
- 握手头是**明文 HTTP 头**（含 `X-Transfer-Token`）。局域网内可被看到，
  因此 token 首次使用绑定源 IP（同 /24）+ 可选设备 ID 绑定；这也是"不要在公共 Wi-Fi 用"的原因。
  token 本身长期有效，泄露后请立即在「已配对设备」移除。
- `welcome.caps` 是能力位数组，用于**优雅降级**：对端不支持某能力时不发对应消息。

---

## 4. 帧格式

### 4.1 WebSocket 业务帧

```text
base64url( seq(8B, big-endian) || ciphertext || tag(16B) )
```

```text
stream(key, nonce, seq, len) =
    concat( HMAC_SHA256(key, "HS-ENC|" + nonce + seq_be8 + i_be4) for i in 0..ceil(len/32) )[:len]

ciphertext = plaintext XOR stream(...)
tag        = HMAC_SHA256(key, "HS-MAC|" + nonce + seq_be8 + ciphertext)[:16]
```

- 明文是 UTF-8 JSON；
- `seq` 从 **1** 开始，每方向独立递增；
- 接收端 `seq != expected` → 立即断连（防重放/乱序）；
- tag 用**常量时间比较**；
- 解码失败 / 长度 < 25 → `CryptoError` → 断连。

#### 4.1.1 每连接密钥派生（防钥匙流复用）

二维码里的 `k/n` 是长期凭据。若每条连接都直接用它并从 `seq=1` 起加密，
重连会复用同一把钥匙流（两次一密）。因此 v2 客户端**必须**在 WS/蓝牙握手时
生成 16 字节随机 `X-HS-Conn-Nonce`（b64url 无填充），双方按下面派生：

```text
conn_key    = HKDF(frame_key,    "hs-conn-key|"   || conn_nonce, 32)
conn_nonce' = HKDF(frame_nonce,  "hs-conn-nonce|" || conn_nonce, 16)
```

- 后续 `stream/`seal/open` 全部使用 `conn_key / conn_nonce'`，seq 仍从 1 起；
- 服务端收到 v2 token 但缺少 `X-HS-Conn-Nonce`：HTTP 返回 426（WS 4003），
  不再退回旧派生；
- 蓝牙通道同样要求该头，缺失直接 426；
- 跨端固定向量见 `tests/test_fix_crypto.py` 与 `android/tests/HsCryptoTest.java`。

### 4.2 HTTP 请求签名

```text
X-Transfer-Token: <token b64u>
X-HS-Sig: <seq>;<ts>;<nonce>;<sig>
X-HS-Client: hs-android-v2
X-HS-Device: <device_id_hash>       %% 3.x
```

```text
sig = HMAC_SHA256(key,
      "HSHTTP|" + method + "|" + path + "|" + ts + "|" + nonce + "|" + seq + "|" +
      sha256(body).hexdigest()).hex()
```

服务端校验顺序（**任一步失败直接 401/403，不执行业务逻辑**）：

1. token 存在且未过期；
2. IP 绑定匹配（同 /24 宽松）；
3. `|now - ts| <= 300`；
4. `nonce` 未用过（缓存 10 分钟）；
5. `seq > last_seq`；
6. HMAC 常量时间比较。

### 4.3 UDP 消息

```json
{"v": 2, "type": "CONNECT_REQUEST", "reqId": "<uuid4hex>", "...": "...", "mac": "<32 hex>"}
```

```text
mac = HMAC_SHA256(u, canonical_json(fields_without_mac)).hex()[:32]
canonical_json = json.dumps(obj, sort_keys=True, separators=(",",":"), ensure_ascii=False)
```

无 `mac` 或校验失败 → **静默丢弃**（不回错误，避免被用作探测）。

---

## 5. 消息类型

### 5.1 v2 基线（两端必须实现）

| 类型 | 方向 | 载荷要点 | 说明 |
| --- | --- | --- | --- |
| `welcome` | PC→A | `v, proto, server, caps` | 握手成功；`caps` 决定后续可用功能 |
| `ping` / `pong` | 双向 | `ts` | 心跳；3 次无 pong 视为断线 |
| `text` | 双向 | `text, from, ts, id` | 文字消息 |
| `clipboard` | 双向 | `text, direction, ts` | 剪贴板同步（仅文本） |
| `notification` | A→PC | `app, title, body, ts, id` | 通知转发 |
| `file` | 双向 | `name, size, sha256, ticket` | 文件元数据；正文走 HTTP |
| `bt_file` | 双向 | `name, size, data(b64)` | 蓝牙通道小文件（≤2 MB） |
| `mic_request` | PC→A | `mode` | 请求开麦 |
| `mic_start` / `mic_stop` | 双向 | `rate, channels` | 麦克风开关 |
| `mic_ack` | A→PC | `ok, reason` | 开麦确认 |
| `mic_state` | A→PC | `state` | 状态回报（供 UI 显示） |
| `bye` | 双向 | `reason` | 主动退出，立即吊销会话 |
| `kick` | PC→A | `reason` | 服务端踢下线 |

### 5.2 3.x 扩展（v2 兼容，可选）

| 类型 | 方向 | 载荷要点 | 降级行为 |
| --- | --- | --- | --- |
| `device_hello` | A→PC | `device_id, name, app_version, caps` | 对端不认识 → 忽略，退回仅 token 鉴权 |
| `hello_ack` | PC→A | `trusted, permissions` | 同上 |
| `notification_reply` | PC→A | `notification_id, text` | 失败 → 复制文本到剪贴板 |
| `clipboard_history` | 双向 | `items[], cursor` | 不支持 → 只同步当前剪贴板 |

**扩展规则**（写进协议契约，避免以后争论）：

1. 新增消息类型：接收方遇到未知 `type` 必须**忽略并记日志**，不得断连、不得报错。
2. 新增字段：接收方必须忽略未知字段（JSON 天然支持）。
3. 删除字段/改语义：**不允许**在 3.x 内发生；需要走协议 v3 大版本。
4. `caps` 里声明能力 ID（小写下划线），能力缺失时发送方自行降级。

---

## 6. 错误码

| 码 | 含义 | 客户端处置 |
| --- | --- | --- |
| `1001` | token 无效/不存在 | 重新扫码配对 |
| `1002` | token 过期 | 重新扫码配对 |
| `1003` | IP 绑定不匹配 | 确认网络未切换；必要时重新配对 |
| `1004` | 签名校验失败 | 检查时钟偏差；重试一次后放弃 |
| `1005` | seq 回退/重放 | **立即断连**，不重试 |
| `1006` | 协议版本不支持 | 提示"两端需成对升级" |
| `2001` | 设备已被移除 | 重新配对 |
| `2002` | 权限不足（capability 未授权） | 在 PC 端「已配对设备」调整权限 |
| `3001` | 文件过大 | 拆分或改用 HTTP 分片 |
| `3002` | 文件名非法 | 重命名后重试 |
| `4001` | 内部错误 | 附日志反馈 |

错误码通过加密帧返回（`{"type":"error","code":1002,"msg":"..."}`），
**不区分"token 不存在"与"token 格式错"** 的细节，避免枚举。

---

## 7. 会话生命周期

| 事件 | 行为 |
| --- | --- |
| 生成二维码 | 注册 `(token, key, nonce, code, created, expires)`；凭据长期有效，直到在「已配对设备」移除 |
| 首次使用 token | 绑定源 IP（同 /24 宽松）+ 设备 ID（3.x） |
| 心跳失败 3 次 | 关闭连接，保留 token（可重连） |
| `bye` / `kick` | 立即吊销 token，≤1 s 关闭所有通道 |
| `POST /api/revoke` | 同上，可批量 |
| token 过期 | 拒绝新连接；已建立连接在下一次校验时断开 |
| 进程重启 | 从持久化恢复 `last_seq`；无法恢复 → 强制重新配对 |

**为什么"撤销后 1 秒内关闭"**：不能依赖轮询（原实现 5 s 轮询，撤销后仍可收发 5 秒）。
改为撤销时直接遍历会话并关闭 socket。

---

## 8. 兼容模式（`allow_legacy`）

- 默认 `false`：拒绝所有 v1 客户端、无签名请求、无 MAC 的 UDP 消息。
- 显式 `true` 时：v1 **只能绑 `127.0.0.1`**，UI 显示红色警告条。
- 兼容模式仅用于本地调试（例如临时抓包对比），**不要在日常网络使用**——
  v1 的帧是明文。

---

## 9. 实现陷阱（踩过的坑）

1. **canonical JSON 必须两端一致**：`sort_keys=True`、无空格分隔符、`ensure_ascii=False`。
   任何一项不同都会导致 MAC 对不上，且报错信息极难定位。
2. **b64url 去填充**：Python 侧 `rstrip("=")`，Java 侧 `Base64.getUrlEncoder().withoutPadding()`。
   解码时 Java 的 `getUrlDecoder()` 能容忍缺失填充，Python 需手动补。
3. **seq 起点是 1**，不是 0。曾经因为 0/1 不一致导致首帧必失败。
4. **Windows 上 `time.time()` 精度**足够，但不要用 `time.monotonic()` 做 `ts`（跨进程无意义）。
5. **JSON 数字精度**：麦克风时间戳用整数毫秒，不要用浮点秒。
6. **WebSocket 分帧**：单帧上限 1 MB；更大的数据走 HTTP，不要硬塞。
7. **常量时间比较**：用 `hmac.compare_digest`，不要 `==`。

---

## 10. 一致性验证

| 层 | 方式 | 文件 |
| --- | --- | --- |
| Python 侧 | 构造每条消息 → `validate_message` | `hs_protocol.py`（3.x） |
| Java 侧 | 固定向量测试 | `android/tests/HsCryptoTest.java` |
| 交叉 | 同一向量两端跑，结果逐字节比对 | CI |
| 契约 | `protocol/v3.schema.json` | 3.x |

改动协议必须同时更新：`PROTOCOL_V2_SPEC.md`（若涉及 v2 语义）、本文、
`hs_crypto.py`、`HsCrypto.java`、两侧测试向量。漏一处 CI 会红。
