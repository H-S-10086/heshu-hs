package io.heshu.hs;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Locale;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * 凭据安全存储（最低 API 24）：
 *
 * 主方案：AndroidKeyStore 生成 2048-bit RSA 密钥对（不可导出），用它包裹一把随机
 * AES-256 数据密钥；数据密钥只在内存中解包一次，所有长期凭据用 AES/GCM/NoPadding
 * 加密后写入 SharedPreferences，密文为 base64(IV12||ciphertext||tag16)。
 *
 * 兜底：若设备 Keystore 异常（极少数定制 ROM），退化为「安装期随机盐 + SHA256 派生流
 * 异或混淆」存储，并加 OBF: 前缀标识。该方案不是密码学强保护，但保证 SharedPreferences
 * 里不出现任何明文 token/key/nonce/udp_secret；日志与错误消息不输出凭据。
 */
public final class SecurePrefs {

    private static final String FILE = "cmlink_secure";
    private static final String ALIAS = "cmlink_rsa_v2";
    private static final String KEY_WRAPPED = "aes_wrapped";
    private static final String KEY_SALT = "obfuscation_salt";
    private static final String OBF_PREFIX = "OBF:";
    private static final int IV_LEN = 12;

    private static volatile Context app;
    private static volatile byte[] cachedAes;
    private static volatile byte[] obfMask;
    private static volatile boolean keystoreTried;
    private static volatile boolean keystoreOk;

    private SecurePrefs() {
    }

    public static synchronized void init(Context context) {
        if (context == null) {
            return;
        }
        app = context.getApplicationContext();
        SharedPreferences sp = sp();
        byte[] salt = b64(sp.getString(KEY_SALT, ""));
        if (salt == null || salt.length < 16) {
            salt = new byte[32];
            new SecureRandom().nextBytes(salt);
            sp.edit().putString(KEY_SALT, b64e(salt)).apply();
        }
        try {
            obfMask = deriveMask(salt);
        } catch (Exception e) {
            obfMask = salt;
        }
        migrateLegacy();
        ensureAesKey();
    }

    private static SharedPreferences sp() {
        if (app == null) {
            throw new IllegalStateException("SecurePrefs 未初始化");
        }
        return app.getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    /** 把旧版明文凭据迁入安全存储，并从旧 prefs 中删除 */
    private static void migrateLegacy() {
        SharedPreferences old = app.getSharedPreferences("cmlink", Context.MODE_PRIVATE);
        String[] keys = {"token", "bt_token"};
        for (String k : keys) {
            String plain = old.getString(k, "");
            if (plain != null && !plain.isEmpty()) {
                set(k, plain);
                old.edit().remove(k).apply();
            }
        }
    }

    private static void ensureAesKey() {
        if (keystoreTried) {
            return;
        }
        keystoreTried = true;
        try {
            KeyPair kp = loadOrCreateKeyPair();
            Cipher wrap = Cipher.getInstance("RSA/ECB/PKCS1Padding");
            String wrapped = sp().getString(KEY_WRAPPED, "");
            byte[] aes;
            if (wrapped == null || wrapped.isEmpty()) {
                aes = new byte[32];
                new SecureRandom().nextBytes(aes);
                wrap.init(Cipher.ENCRYPT_MODE, kp.getPublic());
                sp().edit().putString(KEY_WRAPPED, b64e(wrap.doFinal(aes))).apply();
            } else {
                wrap.init(Cipher.DECRYPT_MODE, kp.getPrivate());
                aes = wrap.doFinal(b64(wrapped));
                if (aes == null || aes.length < 16) {
                    throw new IllegalStateException("无效的包裹密钥");
                }
            }
            cachedAes = aes;
            keystoreOk = true;
        } catch (Exception e) {
            keystoreOk = false;
            cachedAes = null;
            AppLog.add("Keystore 不可用，凭据改用混淆存储");
        }
    }

    private static KeyPair loadOrCreateKeyPair() throws Exception {
        java.security.KeyStore ks = java.security.KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        if (ks.containsAlias(ALIAS)) {
            java.security.KeyStore.Entry e = ks.getEntry(ALIAS, null);
            if (e instanceof java.security.KeyStore.PrivateKeyEntry) {
                java.security.KeyStore.PrivateKeyEntry pe =
                        (java.security.KeyStore.PrivateKeyEntry) e;
                return new KeyPair(pe.getCertificate().getPublicKey(), pe.getPrivateKey());
            }
        }
        KeyPairGenerator kpg = KeyPairGenerator.getInstance(
                KeyProperties.KEY_ALGORITHM_RSA, "AndroidKeyStore");
        kpg.initialize(new KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(2048)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_RSA_PKCS1)
                .build());
        return kpg.generateKeyPair();
    }

    private static byte[] deriveMask(byte[] salt) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        byte[] base = salt;
        String pkg = app == null ? "cmlink" : app.getPackageName();
        md.update(base);
        md.update(pkg.getBytes("UTF-8"));
        return md.digest();
    }

    public static synchronized String get(String key) {
        String raw = sp().getString(key, "");
        if (raw == null || raw.isEmpty()) {
            return "";
        }
        try {
            if (raw.startsWith(OBF_PREFIX)) {
                byte[] enc = b64(raw.substring(OBF_PREFIX.length()));
                return new String(xor(enc, obfMask), "UTF-8");
            }
            if (!keystoreOk || cachedAes == null) {
                return "";
            }
            byte[] all = b64(raw);
            if (all == null || all.length < IV_LEN + 16) {
                return "";
            }
            byte[] iv = new byte[IV_LEN];
            byte[] ct = new byte[all.length - IV_LEN];
            System.arraycopy(all, 0, iv, 0, IV_LEN);
            System.arraycopy(all, IV_LEN, ct, 0, ct.length);
            Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.DECRYPT_MODE, new SecretKeySpec(cachedAes, "AES"),
                    new GCMParameterSpec(128, iv));
            return new String(c.doFinal(ct), "UTF-8");
        } catch (Exception e) {
            return "";
        }
    }

    public static synchronized void set(String key, String value) {
        String v = value == null ? "" : value;
        if (v.isEmpty()) {
            sp().edit().remove(key).apply();
            return;
        }
        String out;
        try {
            byte[] plain = v.getBytes("UTF-8");
            if (keystoreOk && cachedAes != null) {
                byte[] iv = new byte[IV_LEN];
                new SecureRandom().nextBytes(iv);
                Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
                c.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(cachedAes, "AES"),
                        new GCMParameterSpec(128, iv));
                byte[] ct = c.doFinal(plain);
                byte[] all = new byte[iv.length + ct.length];
                System.arraycopy(iv, 0, all, 0, iv.length);
                System.arraycopy(ct, 0, all, iv.length, ct.length);
                out = b64e(all);
            } else {
                out = OBF_PREFIX + b64e(xor(plain, obfMask));
            }
            sp().edit().putString(key, out).apply();
        } catch (Exception e) {
            // 绝不写明文：加密失败时直接不保存
            AppLog.add("凭据保存失败：" + e.getClass().getSimpleName());
        }
    }

    public static synchronized void remove(String key) {
        sp().edit().remove(key).apply();
    }

    public static long getLong(String key, long fallback) {
        String s = get(key);
        if (s.isEmpty()) {
            return fallback;
        }
        try {
            return Long.parseLong(s);
        } catch (Exception e) {
            return fallback;
        }
    }

    public static void setLong(String key, long value) {
        set(key, String.format(Locale.US, "%d", value));
    }

    private static byte[] xor(byte[] data, byte[] mask) {
        byte[] out = new byte[data.length];
        for (int i = 0; i < data.length; i++) {
            out[i] = (byte) (data[i] ^ mask[i % mask.length]);
        }
        return out;
    }

    private static String b64e(byte[] b) {
        return Base64.encodeToString(b, Base64.NO_WRAP);
    }

    private static byte[] b64(String s) {
        if (s == null || s.isEmpty()) {
            return null;
        }
        try {
            return Base64.decode(s, Base64.NO_WRAP);
        } catch (Exception e) {
            return null;
        }
    }
}
