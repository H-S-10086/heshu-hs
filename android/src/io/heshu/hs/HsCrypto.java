package io.heshu.hs;

import org.json.JSONArray;
import org.json.JSONObject;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.io.ByteArrayOutputStream;
import java.nio.charset.Charset;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Iterator;
import java.util.Map;
import java.util.TreeMap;

/**
 * 合枢 HS 链路协议 v2 的加密原语（与 PC 端 hs_crypto.py 逐字节一致）。
 *
 * 不使用 AES-GCM：HMAC-SHA256 计数器模式产生密钥流 + 独立 HMAC-SHA256 标签，
 * 等价于 Encrypt-then-MAC。标签取前 16 字节（128 bit），seq 严格单调。
 *
 * 本类只依赖 JDK 标准 API 与 org.json（Android 自带），因此可在纯 JVM 下单测。
 */
public final class HsCrypto {

    private static final Charset UTF8 = Charset.forName("UTF-8");
    private static final char[] B64 =
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".toCharArray();
    private static final int[] B64_INV = new int[128];

    static {
        for (int i = 0; i < B64_INV.length; i++) {
            B64_INV[i] = -1;
        }
        for (int i = 0; i < B64.length; i++) {
            B64_INV[B64[i]] = i;
        }
    }

    /** 解密 / 校验失败。调用方必须立即断开连接。 */
    public static class CryptoError extends Exception {
        public CryptoError(String message) {
            super(message);
        }
    }

    // ==================== b64url（无填充，手工实现兼容 API 24） ====================

    public static String b64urlEncode(byte[] raw) {
        if (raw == null || raw.length == 0) {
            return "";
        }
        StringBuilder sb = new StringBuilder((raw.length * 4 + 2) / 3);
        int i = 0;
        for (; i + 2 < raw.length; i += 3) {
            int v = ((raw[i] & 0xFF) << 16) | ((raw[i + 1] & 0xFF) << 8) | (raw[i + 2] & 0xFF);
            sb.append(B64[(v >>> 18) & 63]).append(B64[(v >>> 12) & 63])
                    .append(B64[(v >>> 6) & 63]).append(B64[v & 63]);
        }
        int rem = raw.length - i;
        if (rem == 1) {
            int v = (raw[i] & 0xFF) << 16;
            sb.append(B64[(v >>> 18) & 63]).append(B64[(v >>> 12) & 63]);
        } else if (rem == 2) {
            int v = ((raw[i] & 0xFF) << 16) | ((raw[i + 1] & 0xFF) << 8);
            sb.append(B64[(v >>> 18) & 63]).append(B64[(v >>> 12) & 63])
                    .append(B64[(v >>> 6) & 63]);
        }
        return sb.toString();
    }

    public static byte[] b64urlDecode(String text) throws CryptoError {
        if (text == null || text.length() == 0) {
            return new byte[0];
        }
        String s = text.trim();
        if (s.length() % 4 == 1) {
            throw new CryptoError("invalid base64url length");
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(s.length() * 3 / 4 + 1);
        int acc = 0;
        int bits = 0;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '=' || c >= 128 || B64_INV[c] < 0) {
                throw new CryptoError("invalid base64url character");
            }
            acc = (acc << 6) | B64_INV[c];
            bits += 6;
            if (bits >= 8) {
                bits -= 8;
                out.write((acc >>> bits) & 0xFF);
                acc &= (1 << bits) - 1;
            }
        }
        return out.toByteArray();
    }

    // ==================== 基础工具 ====================

    private static byte[] hmac(byte[] key, byte[] data) throws CryptoError {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(data);
        } catch (Exception e) {
            throw new CryptoError("HMAC-SHA256 不可用");
        }
    }

    private static byte[] concat(byte[]... parts) {
        int n = 0;
        for (byte[] p : parts) {
            n += p.length;
        }
        byte[] out = new byte[n];
        int off = 0;
        for (byte[] p : parts) {
            System.arraycopy(p, 0, out, off, p.length);
            off += p.length;
        }
        return out;
    }

    private static byte[] be64(long v) {
        byte[] b = new byte[8];
        for (int i = 7; i >= 0; i--) {
            b[i] = (byte) (v & 0xFF);
            v >>>= 8;
        }
        return b;
    }

    private static byte[] be32(int v) {
        byte[] b = new byte[4];
        b[0] = (byte) (v >>> 24);
        b[1] = (byte) (v >>> 16);
        b[2] = (byte) (v >>> 8);
        b[3] = (byte) v;
        return b;
    }

    private static long readBe64(byte[] b, int off) {
        long v = 0;
        for (int i = 0; i < 8; i++) {
            v = (v << 8) | (b[off + i] & 0xFFL);
        }
        return v;
    }

    private static boolean ctEqual(byte[] a, byte[] b) {
        if (a == null || b == null || a.length != b.length) {
            return false;
        }
        int diff = 0;
        for (int i = 0; i < a.length; i++) {
            diff |= a[i] ^ b[i];
        }
        return diff == 0;
    }

    private static String hex(byte[] data) {
        char[] out = new char[data.length * 2];
        for (int i = 0; i < data.length; i++) {
            int v = data[i] & 0xFF;
            out[i * 2] = "0123456789abcdef".charAt(v >>> 4);
            out[i * 2 + 1] = "0123456789abcdef".charAt(v & 15);
        }
        return new String(out);
    }

    // ==================== 流加密封包 ====================

    /** HMAC-SHA256 计数器模式密钥流（PROTOCOL_V2_SPEC 2.1） */
    public static byte[] stream(byte[] key, byte[] nonce, long seq, int length) throws CryptoError {
        if (length <= 0) {
            return new byte[0];
        }
        byte[] seqBytes = be64(seq);
        byte[] prefix = concat("HS-ENC|".getBytes(UTF8), nonce, seqBytes);
        ByteArrayOutputStream out = new ByteArrayOutputStream(length);
        int blocks = (length + 31) / 32;
        for (int i = 0; i < blocks; i++) {
            out.write(hmac(key, concat(prefix, be32(i))), 0, 32);
        }
        byte[] all = out.toByteArray();
        if (all.length == length) {
            return all;
        }
        byte[] res = new byte[length];
        System.arraycopy(all, 0, res, 0, length);
        return res;
    }

    /** seal(plaintext) -> b64url(seq(8B)||ciphertext||tag(16B)) */
    public static String sealBytes(byte[] plaintext, byte[] key, byte[] nonce, long seq)
            throws CryptoError {
        // uint64 上界 2^64-1 在 Java 有符号 long 中即 -1；本实现只使用正值区间，
        // 因此 seq < 1 已覆盖所有非法输入（负值等价于 >2^63 的 uint64）。
        if (seq < 1) {
            throw new CryptoError("seq out of range");
        }
        byte[] pt = plaintext == null ? new byte[0] : plaintext;
        byte[] ct = new byte[pt.length];
        byte[] ks = stream(key, nonce, seq, pt.length);
        for (int i = 0; i < pt.length; i++) {
            ct[i] = (byte) (pt[i] ^ ks[i]);
        }
        byte[] macMsg = concat("HS-MAC|".getBytes(UTF8), nonce, be64(seq), ct);
        byte[] tag = new byte[16];
        System.arraycopy(hmac(key, macMsg), 0, tag, 0, 16);
        return b64urlEncode(concat(be64(seq), ct, tag));
    }

    public static String sealText(String text, byte[] key, byte[] nonce, long seq)
            throws CryptoError {
        return sealBytes(text == null ? new byte[0] : text.getBytes(UTF8), key, nonce, seq);
    }

    /** open；失败一律抛 CryptoError（长度 / seq / tag / 编码） */
    public static byte[] openBytes(String blob, byte[] key, byte[] nonce, long expectedSeq)
            throws CryptoError {
        if (expectedSeq < 1) {
            throw new CryptoError("seq out of range");
        }
        byte[] raw;
        try {
            raw = b64urlDecode(blob);
        } catch (Exception e) {
            throw new CryptoError("decode failed");
        }
        if (raw.length < 25) {
            throw new CryptoError("blob too short");
        }
        long seq = readBe64(raw, 0);
        if (seq != expectedSeq) {
            throw new CryptoError("seq mismatch (replay or out of order)");
        }
        int ctLen = raw.length - 8 - 16;
        byte[] ct = new byte[ctLen];
        System.arraycopy(raw, 8, ct, 0, ctLen);
        byte[] tag = new byte[16];
        System.arraycopy(raw, raw.length - 16, tag, 0, 16);
        byte[] macMsg = concat("HS-MAC|".getBytes(UTF8), nonce, be64(seq), ct);
        byte[] expect = new byte[16];
        System.arraycopy(hmac(key, macMsg), 0, expect, 0, 16);
        if (!ctEqual(tag, expect)) {
            throw new CryptoError("tag mismatch");
        }
        byte[] ks = stream(key, nonce, seq, ctLen);
        byte[] pt = new byte[ctLen];
        for (int i = 0; i < ctLen; i++) {
            pt[i] = (byte) (ct[i] ^ ks[i]);
        }
        return pt;
    }

    public static String openText(String blob, byte[] key, byte[] nonce, long expectedSeq)
            throws CryptoError {
        return new String(openBytes(blob, key, nonce, expectedSeq), UTF8);
    }

    // ==================== 有状态封包器（每方向一个实例，seq 从 1 起） ====================

    private final byte[] key;
    private final byte[] nonce;
    private long txSeq = 1;
    private long rxSeq = 1;

    /** HKDF-like（与 PC hs_crypto.hkdf_like 一致，salt 固定） */
    private static byte[] hkdfLike(byte[] master, byte[] info, int length)
            throws CryptoError {
        byte[] salt = "HeShuHS-v2-HKDF-SALT".getBytes(UTF8);
        byte[] prk = hmac(salt, master == null ? new byte[0] : master);
        ByteArrayOutputStream out = new ByteArrayOutputStream(length);
        byte[] block = new byte[0];
        int counter = 1;
        while (out.size() < length) {
            block = hmac(prk, concat(block, info == null ? new byte[0] : info,
                    new byte[]{(byte) counter}));
            out.write(block, 0, block.length);
            counter++;
        }
        byte[] raw = out.toByteArray();
        byte[] trimmed = new byte[length];
        System.arraycopy(raw, 0, trimmed, 0, length);
        return trimmed;
    }

    /**
     * 为单条连接派生独立帧材料。
     *
     * 二维码里的 key/nonce 长期不变；若每条连接都从 seq=1 直接用，
     * 多次重连会复用同一把钥匙流（两次一密）。connNonce 由客户端在握手时
     * 随机生成（16 字节），双方派生本连接专用 key/nonce。
     */
    public static HsCrypto deriveConnection(byte[] key, byte[] nonce, byte[] connNonce)
            throws CryptoError {
        if (connNonce == null || connNonce.length != 16) {
            throw new CryptoError("connection nonce must be 16 bytes");
        }
        byte[] connKey = hkdfLike(key, concat("hs-conn-key|".getBytes(UTF8), connNonce), 32);
        byte[] connNonce2 = hkdfLike(nonce,
                concat("hs-conn-nonce|".getBytes(UTF8), connNonce), 16);
        return new HsCrypto(connKey, connNonce2);
    }

    public HsCrypto(byte[] key, byte[] nonce) throws CryptoError {
        if (key == null || key.length < 16) {
            throw new CryptoError("frame key too short");
        }
        if (nonce == null || nonce.length < 8) {
            throw new CryptoError("frame nonce too short");
        }
        this.key = key.clone();
        this.nonce = nonce.clone();
    }

    public synchronized String seal(String text) throws CryptoError {
        return sealText(text, key, nonce, txSeq++);
    }

    public synchronized String seal(byte[] data) throws CryptoError {
        return sealBytes(data, key, nonce, txSeq++);
    }

    public synchronized String open(String blob) throws CryptoError {
        String plain = openText(blob, key, nonce, rxSeq);
        rxSeq++;
        return plain;
    }

    public synchronized byte[] openRaw(String blob) throws CryptoError {
        byte[] plain = openBytes(blob, key, nonce, rxSeq);
        rxSeq++;
        return plain;
    }

    public synchronized long getTxSeq() {
        return txSeq;
    }

    public synchronized long getRxSeq() {
        return rxSeq;
    }

    // ==================== HTTP 请求签名 ====================

    public static String httpSignature(byte[] key, String method, String path, long ts,
                                       String nonce, long seq, byte[] body) throws CryptoError {
        byte[] bodyHash;
        try {
            bodyHash = MessageDigest.getInstance("SHA-256").digest(body == null ? new byte[0] : body);
        } catch (Exception e) {
            throw new CryptoError("SHA-256 不可用");
        }
        String msg = "HSHTTP|" + (method == null ? "" : method.toUpperCase())
                + "|" + path + "|" + ts + "|" + nonce + "|" + seq + "|" + hex(bodyHash);
        return hex(hmac(key, msg.getBytes(UTF8)));
    }

    /** 流式上传用：body 的 SHA-256 hex 已预先算好，避免再次缓存整个请求体 */
    public static String httpSignHeaderWithBodyHex(byte[] key, String method, String path,
                                                   String bodyHex, long seq) throws CryptoError {
        long ts = System.currentTimeMillis() / 1000L;
        byte[] nonceBytes = new byte[16];
        new SecureRandom().nextBytes(nonceBytes);
        return httpSignHeaderWithBodyHex(key, method, path, bodyHex, seq, ts, hex(nonceBytes));
    }

    public static String httpSignHeaderWithBodyHex(byte[] key, String method, String path,
                                                   String bodyHex, long seq, long ts,
                                                   String nonce) throws CryptoError {
        String msg = "HSHTTP|" + (method == null ? "" : method.toUpperCase())
                + "|" + path + "|" + ts + "|" + nonce + "|" + seq + "|" + bodyHex;
        return seq + ";" + ts + ";" + nonce + ";" + hex(hmac(key, msg.getBytes(UTF8)));
    }

    /** 生成 X-HS-Sig：seq;ts;nonce;hexsig（ts/nonce 自动生成） */
    public static String httpSignHeader(byte[] key, String method, String path,
                                        byte[] body, long seq) throws CryptoError {
        long ts = System.currentTimeMillis() / 1000L;
        byte[] nonceBytes = new byte[16];
        new SecureRandom().nextBytes(nonceBytes);
        return httpSignHeader(key, method, path, body, seq, ts, hex(nonceBytes));
    }

    /** 确定性版本，供跨端向量核对使用 */
    public static String httpSignHeader(byte[] key, String method, String path, byte[] body,
                                        long seq, long ts, String nonce) throws CryptoError {
        String sig = httpSignature(key, method, path, ts, nonce, seq, body);
        return seq + ";" + ts + ";" + nonce + ";" + sig;
    }

    // ==================== UDP canonical JSON + HMAC ====================

    /** Python json.dumps(sort_keys=True, separators=(',',':'), ensure_ascii=False) 等价 */
    public static String canonicalJson(JSONObject obj) {
        TreeMap<String, Object> sorted = new TreeMap<String, Object>();
        if (obj != null) {
            Iterator<String> it = obj.keys();
            while (it.hasNext()) {
                String k = it.next();
                sorted.put(k, obj.opt(k));
            }
        }
        StringBuilder sb = new StringBuilder();
        writeMap(sorted, sb);
        return sb.toString();
    }

    private static void writeMap(Map<String, Object> map, StringBuilder sb) {
        sb.append('{');
        boolean first = true;
        for (Map.Entry<String, Object> e : map.entrySet()) {
            if (!first) {
                sb.append(',');
            }
            first = false;
            quote(e.getKey(), sb);
            sb.append(':');
            writeValue(e.getValue(), sb);
        }
        sb.append('}');
    }

    private static void writeValue(Object v, StringBuilder sb) {
        if (v == null || v == JSONObject.NULL) {
            sb.append("null");
        } else if (v instanceof JSONObject) {
            writeMap(asSorted((JSONObject) v), sb);
        } else if (v instanceof JSONArray) {
            JSONArray arr = (JSONArray) v;
            sb.append('[');
            for (int i = 0; i < arr.length(); i++) {
                if (i > 0) {
                    sb.append(',');
                }
                writeValue(arr.opt(i), sb);
            }
            sb.append(']');
        } else if (v instanceof Boolean || v instanceof Number) {
            sb.append(String.valueOf(v));
        } else if (v instanceof Map) {
            Map<?, ?> m = (Map<?, ?>) v;
            TreeMap<String, Object> tm = new TreeMap<String, Object>();
            for (Map.Entry<?, ?> e : m.entrySet()) {
                tm.put(String.valueOf(e.getKey()), e.getValue());
            }
            writeMap(tm, sb);
        } else {
            quote(String.valueOf(v), sb);
        }
    }

    private static TreeMap<String, Object> asSorted(JSONObject o) {
        TreeMap<String, Object> tm = new TreeMap<String, Object>();
        Iterator<String> it = o.keys();
        while (it.hasNext()) {
            String k = it.next();
            tm.put(k, o.opt(k));
        }
        return tm;
    }

    private static void quote(String s, StringBuilder sb) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"':
                    sb.append("\\\"");
                    break;
                case '\\':
                    sb.append("\\\\");
                    break;
                case '\b':
                    sb.append("\\b");
                    break;
                case '\f':
                    sb.append("\\f");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                default:
                    if (c < 0x20) {
                        sb.append("\\u00");
                        String h = Integer.toHexString(c);
                        if (h.length() == 1) {
                            sb.append('0');
                        }
                        sb.append(h);
                    } else {
                        // 非 ASCII（含 UTF-16 代理对）原样写出，UTF-8 编码后与 Python 一致
                        sb.append(c);
                    }
            }
        }
        sb.append('"');
    }

    public static String udpMac(JSONObject obj, byte[] key) throws CryptoError {
        if (obj == null) {
            throw new CryptoError("udp message must be dict");
        }
        JSONObject clone = new JSONObject();
        Iterator<String> it = obj.keys();
        while (it.hasNext()) {
            String k = it.next();
            if (!"mac".equals(k)) {
                try {
                    clone.put(k, obj.opt(k));
                } catch (Exception e) {
                    throw new CryptoError("json put failed");
                }
            }
        }
        String canon = canonicalJson(clone);
        byte[] digest = hmac(key, canon.getBytes(UTF8));
        return hex(digest).substring(0, 32);
    }

    /** 返回带 v=2 / mac 的新对象（不修改入参） */
    public static JSONObject udpSign(JSONObject obj, byte[] key) throws CryptoError {
        if (obj == null) {
            throw new CryptoError("udp message must be dict");
        }
        JSONObject out = new JSONObject();
        try {
            Iterator<String> it = obj.keys();
            while (it.hasNext()) {
                String k = it.next();
                if (!"mac".equals(k)) {
                    out.put(k, obj.opt(k));
                }
            }
            out.put("v", 2);
        } catch (Exception e) {
            throw new CryptoError("json put failed");
        }
        try {
            out.put("mac", udpMac(out, key));
        } catch (Exception e) {
            throw new CryptoError("json put failed");
        }
        return out;
    }

    public static boolean udpVerify(JSONObject obj, byte[] key) {
        if (obj == null || obj.optInt("v", 0) != 2) {
            return false;
        }
        Object macObj = obj.opt("mac");
        if (!(macObj instanceof String)) {
            return false;
        }
        String mac = ((String) macObj).toLowerCase();
        if (mac.length() != 32 || !mac.matches("[0-9a-f]{32}")) {
            return false;
        }
        try {
            return ctEqual(mac.getBytes(UTF8), udpMac(obj, key).getBytes(UTF8));
        } catch (Exception e) {
            return false;
        }
    }
}
