package io.heshu.hs;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.Set;

/**
 * 设置存储：连接信息、设备名、两个同步开关。
 * 长期凭据（token / key / nonce / udp_secret）已迁移到 {@link SecurePrefs}，
 * 本类只保留非敏感配置与指向安全存储的委托。
 */
public final class Prefs {

    private static final String FILE = "cmlink";
    /** 配对凭据长期有效，直到用户移除设备或电脑端吊销 */
    public static final long TOKEN_TTL_MS = 3650L * 24 * 60 * 60 * 1000;

    private Prefs() {
    }

    private static SharedPreferences sp(Context c) {
        SecurePrefs.init(c);
        return c.getApplicationContext().getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    public static String getIp(Context c) {
        return sp(c).getString("ip", "");
    }

    public static void setIp(Context c, String ip) {
        sp(c).edit().putString("ip", ip == null ? "" : ip).apply();
    }

    public static int getPort(Context c) {
        return sp(c).getInt("port", 8080);
    }

    public static void setPort(Context c, int port) {
        sp(c).edit().putInt("port", port <= 0 ? 8080 : port).apply();
    }

    // ==================== 长期凭据（Keystore + AES-GCM） ====================

    public static String getToken(Context c) {
        SecurePrefs.init(c);
        return SecurePrefs.get("token");
    }

    public static void setToken(Context c, String token) {
        SecurePrefs.init(c);
        SecurePrefs.set("token", token);
        if (token != null && !token.isEmpty()) {
            setTokenCreatedAt(c, System.currentTimeMillis());
        }
    }

    public static String getFrameKey(Context c) {
        SecurePrefs.init(c);
        return SecurePrefs.get("frame_key");
    }

    public static void setFrameKey(Context c, String key) {
        SecurePrefs.init(c);
        SecurePrefs.set("frame_key", key);
    }

    public static String getFrameNonce(Context c) {
        SecurePrefs.init(c);
        return SecurePrefs.get("frame_nonce");
    }

    public static void setFrameNonce(Context c, String nonce) {
        SecurePrefs.init(c);
        SecurePrefs.set("frame_nonce", nonce);
    }

    public static String getUdpSecret(Context c) {
        SecurePrefs.init(c);
        return SecurePrefs.get("udp_secret");
    }

    public static void setUdpSecret(Context c, String secret) {
        SecurePrefs.init(c);
        SecurePrefs.set("udp_secret", secret);
    }

    /** v2 二维码一次性写入：token / key / nonce / udp_secret + 起始时间 */
    public static void setPairCredentials(Context c, String token, String key,
                                          String nonce, String udpSecret) {
        SecurePrefs.init(c);
        SecurePrefs.set("token", token);
        SecurePrefs.set("frame_key", key);
        SecurePrefs.set("frame_nonce", nonce);
        SecurePrefs.set("udp_secret", udpSecret);
        setTokenCreatedAt(c, System.currentTimeMillis());
    }

    public static void clearPairCredentials(Context c) {
        SecurePrefs.init(c);
        SecurePrefs.remove("token");
        SecurePrefs.remove("frame_key");
        SecurePrefs.remove("frame_nonce");
        SecurePrefs.remove("udp_secret");
        SecurePrefs.remove("token_created_at");
    }

    public static long getTokenCreatedAt(Context c) {
        SecurePrefs.init(c);
        return SecurePrefs.getLong("token_created_at", 0L);
    }

    public static void setTokenCreatedAt(Context c, long at) {
        SecurePrefs.init(c);
        SecurePrefs.setLong("token_created_at", at);
    }

    /** token 过期检查；配对凭据长期有效，createdAt 为 0 表示历史 v1 凭据，不强制过期 */
    public static boolean isTokenExpired(Context c, boolean bt) {
        SecurePrefs.init(c);
        long at = bt ? SecurePrefs.getLong("bt_token_created_at", 0L) : getTokenCreatedAt(c);
        if (at <= 0) {
            return false;
        }
        return System.currentTimeMillis() - at > TOKEN_TTL_MS;
    }

    /** 显式兼容模式开关（默认 false；v1 配对必须用户开启） */
    public static boolean isLegacyMode(Context c) {
        return sp(c).getBoolean("legacy_mode", false);
    }

    public static void setLegacyMode(Context c, boolean on) {
        sp(c).edit().putBoolean("legacy_mode", on).apply();
    }

    // ==================== 普通设置 ====================

    public static String getPcName(Context c) {
        return sp(c).getString("pc_name", "");
    }

    public static void setPcName(Context c, String name) {
        sp(c).edit().putString("pc_name", name == null ? "" : name).apply();
    }

    public static boolean isNeedPair(Context c) {
        return sp(c).getBoolean("need_pair", true);
    }

    public static void setNeedPair(Context c, boolean need) {
        sp(c).edit().putBoolean("need_pair", need).apply();
    }

    public static String getDeviceName(Context c) {
        String name = sp(c).getString("device", "");
        if (name == null || name.isEmpty()) {
            name = (Build.MANUFACTURER == null ? "" : Build.MANUFACTURER)
                    + " " + (Build.MODEL == null ? "" : Build.MODEL);
            name = name.trim();
            if (name.isEmpty()) {
                name = "Android";
            }
            sp(c).edit().putString("device", name).apply();
        }
        return name;
    }

    public static void setDeviceName(Context c, String name) {
        sp(c).edit().putString("device", name == null ? "" : name).apply();
    }

    // ==================== 蓝牙应急通道 ====================

    public static boolean isBtMode(Context c) {
        return sp(c).getBoolean("bt_mode", false);
    }

    public static void setBtMode(Context c, boolean on) {
        sp(c).edit().putBoolean("bt_mode", on).apply();
    }

    public static String getBtMac(Context c) {
        return sp(c).getString("bt_mac", "");
    }

    public static String getBtToken(Context c) {
        SecurePrefs.init(c);
        return SecurePrefs.get("bt_token");
    }

    public static void setBtToken(Context c, String token) {
        SecurePrefs.init(c);
        SecurePrefs.set("bt_token", token);
    }

    public static String getBtName(Context c) {
        return sp(c).getString("bt_name", "");
    }

    /** 蓝牙二维码：token / key / nonce / udp_secret 与起始时间 */
    public static void setBtPairCredentials(Context c, String mac, String token,
                                            String key, String nonce, String udpSecret,
                                            String name) {
        SecurePrefs.init(c);
        sp(c).edit()
                .putString("bt_mac", mac == null ? "" : mac)
                .putString("bt_name", name == null ? "" : name)
                .apply();
        SecurePrefs.set("bt_token", token);
        SecurePrefs.set("frame_key", key);
        SecurePrefs.set("frame_nonce", nonce);
        SecurePrefs.set("udp_secret", udpSecret);
        SecurePrefs.setLong("bt_token_created_at", System.currentTimeMillis());
    }

    public static void setBtInfo(Context c, String mac, String token, String name) {
        setBtPairCredentials(c, mac, token, "", "", "", name);
    }

    public static void clearBt(Context c) {
        sp(c).edit()
                .putBoolean("bt_mode", false)
                .remove("bt_mac")
                .remove("bt_name")
                .apply();
        SecurePrefs.init(c);
        SecurePrefs.remove("bt_token");
        SecurePrefs.remove("bt_token_created_at");
    }

    // ==================== 同步开关 / 提示状态 ====================

    public static boolean isClipboardOn(Context c) {
        // 3.x：默认关闭，必须先在隐私弹窗里显式同意
        return sp(c).getBoolean("clipboard", false);
    }

    public static void setClipboardOn(Context c, boolean on) {
        sp(c).edit().putBoolean("clipboard", on).apply();
    }

    public static boolean isNotifyOn(Context c) {
        return sp(c).getBoolean("notify", false);
    }

    public static void setNotifyOn(Context c, boolean on) {
        sp(c).edit().putBoolean("notify", on).apply();
    }

    public static Set<String> getSeenMessages(Context c) {
        return new LinkedHashSet<String>(sp(c).getStringSet(
                "seen_msgs", Collections.<String>emptySet()));
    }

    public static void setSeenMessages(Context c, Set<String> fingerprints) {
        sp(c).edit().putStringSet("seen_msgs", new LinkedHashSet<String>(fingerprints)).apply();
    }

    public static boolean isMessagesSeenReady(Context c) {
        return sp(c).getBoolean("seen_msgs_ready", false);
    }

    public static void setMessagesSeenReady(Context c, boolean ready) {
        sp(c).edit().putBoolean("seen_msgs_ready", ready).apply();
    }
}
