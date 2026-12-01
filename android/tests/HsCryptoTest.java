package io.heshu.hs;

import org.json.JSONObject;

/**
 * 纯 JVM 单测：HsCrypto 与 PC hs_crypto.py 的固定向量逐字节核对。
 *
 * 运行（无需 Android SDK）：
 *   javac -encoding UTF-8 -d /tmp/hs-test \
 *     src/io/heshu/hs/HsCrypto.java \
 *     tests/stubs/org/json/*.java tests/HsCryptoTest.java
 *   java -cp /tmp/hs-test io.heshu.hs.HsCryptoTest
 */
public final class HsCryptoTest {

    private static final byte[] KEY = bytes(0, 32);
    private static final byte[] NONCE = bytes(0, 16);
    private static final byte[] PLAIN = ascii("{\"type\":\"ping\"}");
    private static final long SEQ = 1;

    private static int checks = 0;

    public static void main(String[] args) throws Exception {
        // ---------- seal 向量 ----------
        byte[] stream = HsCrypto.stream(KEY, NONCE, SEQ, PLAIN.length);
        eq("STREAM_HEX", "251ba5e9ea2a8a8c66bbae9a5104d8", hex(stream));

        byte[] ct = new byte[PLAIN.length];
        for (int i = 0; i < PLAIN.length; i++) {
            ct[i] = (byte) (PLAIN[i] ^ stream[i]);
        }
        eq("CT_HEX", "5e39d1909a4fa8b644cbc7f43626a5", hex(ct));

        javax.crypto.Mac mac = javax.crypto.Mac.getInstance("HmacSHA256");
        mac.init(new javax.crypto.spec.SecretKeySpec(KEY, "HmacSHA256"));
        byte[] macMsg = concat(ascii("HS-MAC|"), NONCE,
                new byte[]{0, 0, 0, 0, 0, 0, 0, 1}, ct);
        byte[] tag = new byte[16];
        System.arraycopy(mac.doFinal(macMsg), 0, tag, 0, 16);
        eq("TAG_HEX", "786f00755335df1cdddca2fc1aa53dd9", hex(tag));

        String blob = HsCrypto.sealBytes(PLAIN, KEY, NONCE, SEQ);
        eq("BLOB_B64U", "AAAAAAAAAAFeOdGQmk-otkTLx_Q2JqV4bwB1UzXfHN3covwapT3Z", blob);
        eq("BLOB_HEX", "00000000000000015e39d1909a4fa8b644cbc7f43626a5786f00755335df1cdddca2fc1aa53dd9",
                hex(HsCrypto.b64urlDecode(blob)));
        eq("PLAIN_OPEN", "{\"type\":\"ping\"}",
                new String(HsCrypto.openBytes(blob, KEY, NONCE, SEQ), "UTF-8"));

        // ---------- b64url ----------
        eq("B64_ROUNDTRIP", "Zv8", HsCrypto.b64urlEncode(new byte[]{(byte) 0x66, (byte) 0xff}));
        eq("B64_DECODE", "66ff", hex(HsCrypto.b64urlDecode("Zv8")));
        expectCryptoError("B64_BAD_CHAR", new Runnable() {
            public void run() {
                try {
                    HsCrypto.b64urlDecode("not@base64");
                } catch (HsCrypto.CryptoError e) {
                    throw new RuntimeException(e);
                }
            }
        });

        // ---------- seq / tag 严格性 ----------
        expectCryptoError("SEQ_MISMATCH", new Runnable() {
            public void run() {
                try {
                    HsCrypto.openBytes(blob, KEY, NONCE, 2);
                } catch (HsCrypto.CryptoError e) {
                    throw new RuntimeException(e);
                }
            }
        });
        char[] bad = blob.toCharArray();
        bad[bad.length - 1] = bad[bad.length - 1] == 'A' ? 'B' : 'A';
        expectCryptoError("TAG_TAMPER", new Runnable() {
            public void run() {
                try {
                    HsCrypto.openBytes(new String(bad), KEY, NONCE, 1);
                } catch (HsCrypto.CryptoError e) {
                    throw new RuntimeException(e);
                }
            }
        });

        // ---------- 有状态封包器 ----------
        HsCrypto tx = new HsCrypto(KEY, NONCE);
        HsCrypto rx = new HsCrypto(KEY, NONCE);
        String w1 = tx.seal("one");
        String w2 = tx.seal("two");
        eq("STATE_OPEN1", "one", rx.open(w1));
        eq("STATE_OPEN2", "two", rx.open(w2));
        eq("STATE_TX_SEQ", "3", String.valueOf(tx.getTxSeq()));
        eq("STATE_RX_SEQ", "3", String.valueOf(rx.getRxSeq()));

        // ---------- 跨连接密钥派生（与 PC hs_crypto.derive_conn_material 契约） ----------
        final HsCrypto connA = HsCrypto.deriveConnection(KEY, NONCE, bytes(16, 16));
        final HsCrypto connB = HsCrypto.deriveConnection(KEY, NONCE, bytes(32, 16));
        String connWire = connA.seal("hello");
        eq("CONN_SEAL_VECTOR", "AAAAAAAAAAFCYxJsG9Sy1AAZk9WHD7NGGb_cL24", connWire);
        check("CONN_CIPHERTEXT_DIFFERS", !connWire.equals(connB.seal("hello")));
        expectCryptoError("CONN_CROSS_OPEN_FAIL", new Runnable() {
            public void run() {
                try {
                    connB.open(connWire);
                } catch (HsCrypto.CryptoError e) {
                    throw new RuntimeException(e);
                }
            }
        });
        expectCryptoError("CONN_NONCE_LENGTH", new Runnable() {
            public void run() {
                try {
                    HsCrypto.deriveConnection(KEY, NONCE, bytes(16, 15));
                } catch (HsCrypto.CryptoError e) {
                    throw new RuntimeException(e);
                }
            }
        });

        // ---------- HTTP 签名 ----------
        String sig = HsCrypto.httpSignHeader(KEY, "GET", "/api/files", new byte[0],
                1, 1700000000L, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
        eq("HTTP_SIG",
                "1;1700000000;aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa;"
                        + "2b8d568f7b1ce8ec3011a07d14afbfa70055f3a1ad9414a29b68b8acbaae91d0",
                sig);

        // ---------- UDP canonical JSON + MAC ----------
        JSONObject obj = new JSONObject();
        obj.put("magic", "CMLINK_ANNOUNCE");
        obj.put("name", "PC");
        obj.put("port", 47777);
        JSONObject signed = HsCrypto.udpSign(obj, KEY);
        eq("UDP_CANON", "{\"magic\":\"CMLINK_ANNOUNCE\",\"name\":\"PC\",\"port\":47777,\"v\":2}",
                HsCrypto.canonicalJson(stripMac(signed)));
        eq("UDP_MAC", "fefa4f9e8e3a430e2f0278848097ac6e", String.valueOf(signed.opt("mac")));
        check("UDP_VERIFY", HsCrypto.udpVerify(signed, KEY));
        check("UDP_VERIFY_WRONG_KEY", !HsCrypto.udpVerify(signed, bytes(1, 32)));

        System.out.println("===== HsCrypto 跨端测试向量（供 PC 端核对） =====");
        System.out.println("KEY_HEX=" + hex(KEY));
        System.out.println("NONCE_HEX=" + hex(NONCE));
        System.out.println("SEQ=" + SEQ);
        System.out.println("PLAIN_HEX=" + hex(PLAIN));
        System.out.println("STREAM_HEX=" + hex(stream));
        System.out.println("CIPHERTEXT_HEX=" + hex(ct));
        System.out.println("TAG_HEX=" + hex(tag));
        System.out.println("BLOB_B64U=" + blob);
        System.out.println("BLOB_HEX=" + hex(HsCrypto.b64urlDecode(blob)));
        System.out.println("HTTP_SIG=" + sig);
        System.out.println("UDP_CANON=" + HsCrypto.canonicalJson(stripMac(signed)));
        System.out.println("UDP_MAC=" + signed.opt("mac"));
        System.out.println("===== " + checks + " checks passed =====");
    }

    private static JSONObject stripMac(JSONObject o) {
        JSONObject out = new JSONObject();
        java.util.Iterator<String> it = o.keys();
        while (it.hasNext()) {
            String k = it.next();
            if (!"mac".equals(k)) {
                out.put(k, o.opt(k));
            }
        }
        return out;
    }

    private static byte[] bytes(int start, int len) {
        byte[] b = new byte[len];
        for (int i = 0; i < len; i++) {
            b[i] = (byte) (start + i);
        }
        return b;
    }

    private static byte[] ascii(String s) {
        try {
            return s.getBytes("UTF-8");
        } catch (Exception e) {
            throw new RuntimeException(e);
        }
    }

    private static byte[] concat(byte[] a, byte[] b, byte[] c, byte[] d) {
        byte[] out = new byte[a.length + b.length + c.length + d.length];
        int off = 0;
        for (byte[] x : new byte[][]{a, b, c, d}) {
            System.arraycopy(x, 0, out, off, x.length);
            off += x.length;
        }
        return out;
    }

    private static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder(b.length * 2);
        for (byte x : b) {
            String h = Integer.toHexString(x & 0xFF);
            if (h.length() == 1) {
                sb.append('0');
            }
            sb.append(h);
        }
        return sb.toString();
    }

    private static void eq(String name, String expected, String actual) {
        checks++;
        if (!expected.equals(actual)) {
            throw new AssertionError(name + ": expected=" + expected + " actual=" + actual);
        }
    }

    private static void check(String name, boolean ok) {
        checks++;
        if (!ok) {
            throw new AssertionError(name + " failed");
        }
    }

    private static void expectCryptoError(String name, Runnable r) {
        checks++;
        try {
            r.run();
        } catch (RuntimeException e) {
            if (e.getCause() instanceof HsCrypto.CryptoError) {
                return;
            }
            throw e;
        }
        throw new AssertionError(name + ": expected CryptoError");
    }
}
