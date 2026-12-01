package io.heshu.hs;

import android.content.Context;
import android.content.SharedPreferences;
import android.provider.Settings;

import java.security.MessageDigest;
import java.security.SecureRandom;

/**
 * 稳定设备标识（3.x）。
 *
 * 设计要点：
 *   · 只用系统公开的 {@code Settings.Secure.ANDROID_ID}，不申请任何电话/设备信息权限；
 *   · 与包名一起做 SHA-256，取前 16 字节 = 32 位小写 hex，与 PC 端
 *     {@code hs_protocol.device_hello.deviceId} 的 {@code ^[0-9a-f]{32}$} 约束一致；
 *   · 原始 ANDROID_ID 不出本机、不写日志、不上传，只上报哈希；
 *   · ANDROID_ID 为空（极少数定制 ROM）时退回本机持久化的随机种子，仍保持稳定。
 *
 * 所有哈希逻辑都是纯静态函数，可在 JVM 下单测。
 */
public final class DeviceIdentity {

    /** prefs 文件与旧版保持一致，避免升级后设备身份漂移 */
    private static final String PREF_FILE = "cmlink";
    private static final String KEY_SEED = "device_id_seed";

    private static volatile String cached;

    private DeviceIdentity() {
    }

    /**
     * SHA-256(androidId + "|" + packageName) 的前 16 字节，输出 32 位小写 hex。
     * 任一步失败返回空串（调用方自行降级），不抛异常。
     */
    public static String hash(String androidId, String packageName) {
        String raw = (androidId == null ? "" : androidId)
                + "|" + (packageName == null ? "" : packageName);
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(raw.getBytes("UTF-8"));
            char[] out = new char[32];
            for (int i = 0; i < 16; i++) {
                int v = digest[i] & 0xFF;
                out[i * 2] = HEX[v >>> 4];
                out[i * 2 + 1] = HEX[v & 0x0F];
            }
            return new String(out);
        } catch (Exception e) {
            return "";
        }
    }

    /** 本机稳定设备 ID（32 hex），进程内缓存；任意线程可调用。 */
    public static String get(Context context) {
        String hit = cached;
        if (hit != null && hit.length() == 32) {
            return hit;
        }
        if (context == null) {
            return "";
        }
        synchronized (DeviceIdentity.class) {
            if (cached != null && cached.length() == 32) {
                return cached;
            }
            Context app = context.getApplicationContext();
            String pkg = app == null ? "" : app.getPackageName();
            String androidId = "";
            try {
                androidId = Settings.Secure.getString(app.getContentResolver(),
                        Settings.Secure.ANDROID_ID);
            } catch (Exception ignored) {
                androidId = "";
            }
            String id = hash(androidId, pkg);
            if (id.isEmpty() || androidId == null || androidId.isEmpty()) {
                id = localFallback(app, pkg);
            }
            cached = id;
            return id;
        }
    }

    /** ANDROID_ID 不可用时的兜底：本机持久随机种子，保证重启后不变。 */
    private static String localFallback(Context app, String pkg) {
        try {
            SharedPreferences sp = app.getSharedPreferences(PREF_FILE, Context.MODE_PRIVATE);
            String seed = sp.getString(KEY_SEED, "");
            if (seed == null || seed.length() < 16) {
                byte[] buf = new byte[16];
                new SecureRandom().nextBytes(buf);
                StringBuilder sb = new StringBuilder(32);
                for (byte b : buf) {
                    int v = b & 0xFF;
                    sb.append(HEX[v >>> 4]).append(HEX[v & 0x0F]);
                }
                seed = sb.toString();
                sp.edit().putString(KEY_SEED, seed).apply();
            }
            String id = hash(seed, pkg);
            if (!id.isEmpty()) {
                return id;
            }
        } catch (Exception ignored) {
        }
        return hash("hs-fallback", pkg);
    }

    private static final char[] HEX = "0123456789abcdef".toCharArray();
}
