package io.heshu.hs;

import android.util.Base64;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URLEncoder;
import java.security.MessageDigest;
import java.security.SecureRandom;

/**
 * 极简 WebSocket 客户端（RFC 6455），只用 JDK / Android 原生 API，不依赖 OkHttp。
 *
 * 支持：
 *   · 标准握手与 Sec-WebSocket-Accept 校验
 *   · 客户端发帧强制加掩码（协议要求），接收服务端无掩码帧
 *   · 125 / 126 / 127 三种长度编码、分片重组、ping / pong / close
 *
 * 线程模型：
 *   connect() 与 readLoop() 是阻塞调用，需要放在子线程；
 *   send() 可以被任意线程调用（内部加锁）。
 */
public class WsClient {

    private static final String WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    private static final int MAX_FRAME = 8 * 1024 * 1024;   // 单帧上限 8MB，防内存被打爆

    private static final int OP_CONT = 0x0;
    private static final int OP_TEXT = 0x1;
    private static final int OP_BINARY = 0x2;
    private static final int OP_CLOSE = 0x8;
    private static final int OP_PING = 0x9;
    private static final int OP_PONG = 0xA;

    /** 握手阶段 HTTP 鉴权失败，带真实状态码，供 LinkService 结构化处理 */
    public static class AuthException extends IOException {
        public final int code;

        public AuthException(int code, String status) {
            super("HTTP " + code + " " + (status == null ? "" : status));
            this.code = code;
        }
    }

    public interface Listener {
        void onOpen();

        void onMessage(String text);

        void onClosed(String reason);
    }

    private final String host;
    private final int port;
    private final String path;
    private final String token;
    private final Listener listener;
    private final SecureRandom random = new SecureRandom();
    private final Object writeLock = new Object();

    private Socket socket;
    private Closeable transport;
    private InputStream in;
    private OutputStream out;
    private InputStream presetIn;
    private OutputStream presetOut;
    private boolean streamMode = false;
    private String deviceName = "";
    /** 3.x：稳定设备 ID（32 hex），握手头 X-HS-Device 携带，供 PC 绑定信任 */
    private String deviceId = "";
    private volatile boolean closed = false;
    /** v2 会话帧加密器：握手成功后所有文本 JSON 帧 seal/open；二进制 PCM 不加密 */
    private volatile HsCrypto crypto;
    /** 二维码里的长期帧密钥；握手时用连接随机数派生本连接专用密钥 */
    private byte[] baseKey;
    private byte[] baseNonce;

    /**
     * 由 LinkService 在握手前注入（key/nonce 来自二维码）。
     * 真正的 CryptoBox 在握手时由 deriveConnection 派生，避免跨连接复用钥匙流。
     */
    public void enableCrypto(byte[] key, byte[] nonce) throws HsCrypto.CryptoError {
        if (key == null || nonce == null || key.length < 16 || nonce.length < 8) {
            throw new HsCrypto.CryptoError("frame key/nonce too short");
        }
        baseKey = key.clone();
        baseNonce = nonce.clone();
    }

    public WsClient(String host, int port, String path, Listener listener) {
        this(host, port, path, "", listener);
    }

    public WsClient(String host, int port, String path, String token, Listener listener) {
        this.host = host;
        this.port = port;
        this.path = (path == null || path.isEmpty()) ? "/ws" : path;
        this.token = token == null ? "" : token;
        this.listener = listener;
    }

    /**
     * 在已经连通的字节流上跑同一套 WebSocket 协议（蓝牙 RFCOMM 用）。
     * transport 会在 close 时一并关闭。
     */
    public static WsClient overStreams(InputStream input, OutputStream output,
                                       String token, Listener listener,
                                       Closeable transport) {
        WsClient c = new WsClient("bluetooth", 0, "/ws", token, listener);
        c.streamMode = true;
        c.presetIn = input instanceof BufferedInputStream
                ? input : new BufferedInputStream(input);
        c.presetOut = output;
        c.transport = transport;
        return c;
    }

    /** 机身名会通过 X-Device-Name-Enc 传给电脑，用于设备列表 */
    public void setDeviceName(String name) {
        deviceName = name == null ? "" : name;
    }

    /** 3.x 设备身份：握手头 X-HS-Device / X-HS-Device-Name（任意线程安全） */
    public void setDeviceIdentity(String id, String name) {
        deviceId = id == null ? "" : id;
        if (name != null && !name.isEmpty()) {
            deviceName = name;
        }
    }

    public boolean isClosed() {
        return closed;
    }

    /** 连接用的主机名：IPv6 字面量去掉方括号，交给 InetSocketAddress 解析 */
    private static String hostForSocket(String host) {
        String h = host == null ? "" : host.trim();
        if (h.startsWith("[") && h.endsWith("]") && h.length() > 2) {
            return h.substring(1, h.length() - 1);
        }
        return h;
    }

    /** HTTP Host 头：IPv6 必须写成 [addr]:port */
    private static String hostHeader(String host, int port) {
        String h = host == null ? "" : host.trim();
        if (h.startsWith("[") && h.endsWith("]")) {
            return h + ":" + port;
        }
        if (h.indexOf(':') >= 0) {
            return "[" + h + "]:" + port;
        }
        return h + ":" + port;
    }

    /** 发起 TCP 连接并完成 WebSocket 握手，失败抛 IOException */
    public void connect() throws IOException {
        if (streamMode) {
            in = presetIn;
            out = presetOut;
            connectStream();
            return;
        }
        Socket s = new Socket();
        s.connect(new InetSocketAddress(hostForSocket(host), port), 8000);
        s.setSoTimeout(8000);          // 握手阶段的读超时
        s.setTcpNoDelay(true);
        s.setKeepAlive(true);          // 让系统帮忙探测半开连接
        socket = s;
        in = new BufferedInputStream(s.getInputStream());
        out = s.getOutputStream();
        connectStream();
        // 握手完成后进入长连接：75 秒读超时，配合 30 秒心跳可以及时发现假死
        s.setSoTimeout(75000);
    }

    /** 对已有流做 HTTP Upgrade 握手（TCP 与蓝牙共用） */
    public void connectStream() throws IOException {
        if (in == null || out == null) {
            throw new IOException("连接未建立");
        }
        byte[] keyBytes = new byte[16];
        random.nextBytes(keyBytes);
        String key = Base64.encodeToString(keyBytes, Base64.NO_WRAP);
        // 每连接随机数：双方据此派生本连接专用帧密钥，避免重连复用钥匙流。
        byte[] connNonce = new byte[16];
        random.nextBytes(connNonce);
        String connHeader = "X-HS-Conn-Nonce: "
                + HsCrypto.b64urlEncode(connNonce) + "\r\n";

        String hostHeader = streamMode ? "bluetooth" : hostHeader(host, port);
        String nameHeader = "";
        if (!deviceName.isEmpty()) {
            nameHeader = "X-Device-Name-Enc: "
                    + URLEncoder.encode(deviceName, "UTF-8") + "\r\n";
        }
        // 3.x：设备身份头必须在握手阶段出现，PC 据此把 token 绑定到设备
        String idHeader = "";
        if (!deviceId.isEmpty()) {
            idHeader = "X-HS-Device: " + deviceId + "\r\n"
                    + "X-HS-Device-Name: " + asciiHeader(deviceName) + "\r\n";
        }
        String request = "GET " + path + " HTTP/1.1\r\n"
                + "Host: " + hostHeader + "\r\n"
                + "Upgrade: websocket\r\n"
                + "Connection: Upgrade\r\n"
                + "Sec-WebSocket-Key: " + key + "\r\n"
                + "Sec-WebSocket-Version: 13\r\n"
                + connHeader
                + (token.isEmpty() ? "" : "X-Transfer-Token: " + token + "\r\n")
                + idHeader
                + nameHeader
                + "\r\n";
        out.write(request.getBytes("UTF-8"));
        out.flush();

        String status = readHttpLine();
        if (status == null) {
            throw new IOException("握手无响应");
        }
        int statusCode = parseStatusLine(status);
        if (statusCode == 401 || statusCode == 403) {
            closeQuietly();
            throw new AuthException(statusCode, status);
        }
        if (statusCode != 101) {
            closeQuietly();
            throw new IOException("握手失败: " + status);
        }

        String accept = null;
        String line;
        while ((line = readHttpLine()) != null && !line.isEmpty()) {
            int idx = line.indexOf(':');
            if (idx > 0) {
                String k = line.substring(0, idx).trim().toLowerCase();
                if ("sec-websocket-accept".equals(k)) {
                    accept = line.substring(idx + 1).trim();
                }
            }
        }
        String expect = computeAccept(key);
        if (accept == null || !accept.equals(expect)) {
            closeQuietly();
            throw new IOException("Sec-WebSocket-Accept 校验失败");
        }
        if (baseKey != null) {
            try {
                crypto = HsCrypto.deriveConnection(baseKey, baseNonce, connNonce);
            } catch (HsCrypto.CryptoError e) {
                closeQuietly();
                throw new IOException("会话密钥派生失败：" + e.getMessage());
            }
        }
        listener.onOpen();
    }

    /**
     * 帧读取循环，连接断开时返回并通过 onClosed 回调。
     * 阻塞方法，必须放在子线程（LinkService 的读线程）。
     */
    public void readLoop() {
        String reason = "连接结束";
        ByteArrayOutputStream fragment = null;
        int fragmentOpcode = 0;

        try {
            while (!closed) {
                int b0 = in.read();
                if (b0 < 0) {
                    reason = "服务端断开";
                    break;
                }
                int b1 = readByte();

                boolean fin = (b0 & 0x80) != 0;
                int opcode = b0 & 0x0F;
                boolean masked = (b1 & 0x80) != 0;
                long len = b1 & 0x7F;

                if (len == 126) {
                    len = ((long) readByte() << 8) | readByte();
                } else if (len == 127) {
                    len = 0;
                    for (int i = 0; i < 8; i++) {
                        len = (len << 8) | readByte();
                    }
                }
                if (len < 0 || len > MAX_FRAME) {
                    reason = "帧过大";
                    break;
                }

                byte[] mask = null;
                if (masked) {                 // 服务端发的帧按协议不应带掩码，这里兼容处理
                    mask = new byte[4];
                    readFully(mask, 4);
                }
                byte[] payload = new byte[(int) len];
                if (len > 0) {
                    readFully(payload, (int) len);
                }
                if (mask != null) {
                    for (int i = 0; i < payload.length; i++) {
                        payload[i] ^= mask[i % 4];
                    }
                }

                if (opcode == OP_PING) {
                    sendFrame(OP_PONG, payload);
                    continue;
                }
                if (opcode == OP_PONG) {
                    continue;
                }
                if (opcode == OP_CLOSE) {
                    try {
                        sendFrame(OP_CLOSE, new byte[]{0x03, (byte) 0xE8});
                    } catch (Exception ignored) {
                    }
                    reason = "收到关闭帧";
                    break;
                }
                if (opcode == OP_CONT) {
                    if (fragment == null) {
                        reason = "协议错误：孤立 CONT 帧";
                        break;
                    }
                    if (fragment.size() + payload.length > MAX_FRAME) {
                        reason = "协议错误：分片累计超过 8MB";
                        break;
                    }
                    fragment.write(payload);
                    if (fin) {
                        try {
                            dispatch(fragmentOpcode, fragment.toByteArray());
                        } catch (HsCrypto.CryptoError e) {
                            reason = "帧校验失败";
                            break;
                        }
                        fragment = null;
                    }
                    continue;
                }
                if (opcode == OP_TEXT || opcode == OP_BINARY) {
                    if (!fin) {
                        fragment = new ByteArrayOutputStream();
                        fragment.write(payload);
                        fragmentOpcode = opcode;
                    } else {
                        try {
                            dispatch(opcode, payload);
                        } catch (HsCrypto.CryptoError e) {
                            reason = "帧校验失败";
                            break;
                        }
                    }
                }
            }
        } catch (SocketTimeoutException e) {
            reason = "心跳超时";
        } catch (Exception e) {
            reason = closed ? "已关闭" : ("读取异常: " + e.getMessage());
        } finally {
            closed = true;
            closeQuietly();
            try {
                listener.onClosed(reason);
            } catch (Exception ignored) {
            }
        }
    }

    private void dispatch(int opcode, byte[] payload) throws HsCrypto.CryptoError {
        if (opcode != OP_TEXT) {
            return;   // 麦克风二进制帧由 PC 端直接喂给虚拟声卡，不加密
        }
        String text;
        java.nio.charset.Charset utf8 = java.nio.charset.StandardCharsets.UTF_8;
        HsCrypto box = crypto;
        if (box != null) {
            text = box.open(new String(payload, utf8));  // 失败必须断开
        } else {
            text = new String(payload, utf8);
        }
        try {
            listener.onMessage(text);
        } catch (Exception ignored) {
        }
    }

    /** 发送一条文本消息，失败返回 false */
    public boolean send(String text) {
        if (closed || text == null) {
            return false;
        }
        try {
            HsCrypto box = crypto;
            byte[] payload = box == null
                    ? text.getBytes("UTF-8")
                    : box.seal(text).getBytes("US-ASCII");
            sendFrame(OP_TEXT, payload);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 发送一条二进制消息（麦克风 PCM 数据），失败返回 false。
     * 与文本帧共用同一把写锁，保证两种帧不会在 TCP 流里交错。
     */
    public boolean sendBinary(byte[] data) {
        if (closed || data == null || data.length == 0) {
            return false;
        }
        try {
            sendFrame(OP_BINARY, data);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /** 主动关闭 */
    public void close() {
        if (closed) {
            closeQuietly();
            return;
        }
        closed = true;
        try {
            sendFrame(OP_CLOSE, new byte[]{0x03, (byte) 0xE8});
        } catch (Exception ignored) {
        }
        closeQuietly();
    }

    // ==================== 底层实现 ====================

    /** 发送一帧，客户端必须加掩码 */
    private void sendFrame(int opcode, byte[] payload) throws IOException {
        if (out == null) {
            throw new IOException("连接未建立");
        }
        int len = payload == null ? 0 : payload.length;
        ByteArrayOutputStream frame = new ByteArrayOutputStream(len + 14);
        frame.write(0x80 | opcode);          // FIN=1
        if (len <= 125) {
            frame.write(0x80 | len);
        } else if (len <= 0xFFFF) {
            frame.write(0x80 | 126);
            frame.write((len >>> 8) & 0xFF);
            frame.write(len & 0xFF);
        } else {
            frame.write(0x80 | 127);
            long l = len;
            for (int i = 7; i >= 0; i--) {
                frame.write((int) ((l >>> (8 * i)) & 0xFF));
            }
        }
        byte[] mask = new byte[4];
        random.nextBytes(mask);
        frame.write(mask, 0, 4);
        for (int i = 0; i < len; i++) {
            frame.write(payload[i] ^ mask[i % 4]);
        }

        byte[] data = frame.toByteArray();
        synchronized (writeLock) {
            out.write(data);
            out.flush();
        }
    }

    private int readByte() throws IOException {
        int b = in.read();
        if (b < 0) {
            throw new IOException("连接已断开");
        }
        return b;
    }

    private void readFully(byte[] buf, int len) throws IOException {
        int off = 0;
        while (off < len) {
            int n = in.read(buf, off, len - off);
            if (n < 0) {
                throw new IOException("连接已断开");
            }
            off += n;
        }
    }

    /** 读取一行 HTTP 头（不含 CRLF）；流结束返回 null，空行返回 "" */
    private String readHttpLine() throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        int c;
        while ((c = in.read()) != -1) {
            if (c == '\n') {
                break;
            }
            if (c != '\r') {
                buf.write(c);
            }
        }
        if (c == -1 && buf.size() == 0) {
            return null;
        }
        return new String(buf.toByteArray(), "ISO-8859-1");
    }

    /** 从 "HTTP/1.1 403 Forbidden" 解析状态码 */
    private static int parseStatusLine(String line) {
        if (line == null) {
            return -1;
        }
        String[] parts = line.trim().split("\\s+");
        if (parts.length < 2) {
            return -1;
        }
        try {
            return Integer.parseInt(parts[1]);
        } catch (Exception e) {
            return -1;
        }
    }

    /** HTTP 头只能是 ASCII：非 ASCII / 控制字符替换为 '_'，最长 48 字符 */
    private static String asciiHeader(String s) {
        if (s == null || s.isEmpty()) {
            return "android";
        }
        StringBuilder sb = new StringBuilder(Math.min(s.length(), 48));
        for (int i = 0; i < s.length() && sb.length() < 48; i++) {
            char c = s.charAt(i);
            if (c >= 0x20 && c < 0x7F && c != '\r' && c != '\n') {
                sb.append(c);
            } else {
                sb.append('_');
            }
        }
        return sb.length() == 0 ? "android" : sb.toString();
    }

    private static String computeAccept(String key) {
        try {
            MessageDigest sha1 = MessageDigest.getInstance("SHA-1");
            byte[] digest = sha1.digest((key + WS_GUID).getBytes("UTF-8"));
            return Base64.encodeToString(digest, Base64.NO_WRAP);
        } catch (Exception e) {
            return "";
        }
    }

    private void closeQuietly() {
        try {
            if (socket != null) {
                socket.close();
            }
        } catch (Exception ignored) {
        }
        try {
            if (transport != null) {
                transport.close();
            }
        } catch (Exception ignored) {
        }
        socket = null;
        transport = null;
        in = null;
        out = null;
        presetIn = null;
        presetOut = null;
    }
}
