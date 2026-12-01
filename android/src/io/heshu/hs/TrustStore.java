package io.heshu.hs;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;

/**
 * 本地信任设备列表（已配对过的电脑）。
 *
 * 只记录"我们主动连过谁"：deviceId（PC 下发的或地址哈希）、显示名、地址、
 * 最后连接时间、权限快照、token 前缀（绝不存完整 token）、是否已撤销。
 * 删除某台设备时同时清掉本机保存的 token / 会话 key，下次必须重新扫码。
 *
 * 同样用 {@link Store} 抽象，便于 JVM 单测序列化。
 */
public final class TrustStore {

    private static final String PREF_FILE = "hs_trust";
    private static final String PREF_KEY = "devices_json";
    private static final int MAX_DEVICES = 32;

    public interface Store {
        String read();

        void write(String json);
    }

    public static final class Device {
        public String id = "";
        public String name = "";
        public String addr = "";
        public long lastSeen;
        public String permissions = "";
        public String tokenPrefix = "";
        public boolean revoked;

        public JSONObject toJson() {
            JSONObject o = new JSONObject();
            try {
                o.put("id", id);
                o.put("name", name);
                o.put("addr", addr);
                o.put("lastSeen", lastSeen);
                o.put("permissions", permissions == null ? "" : permissions);
                o.put("tokenPrefix", tokenPrefix == null ? "" : tokenPrefix);
                o.put("revoked", revoked);
            } catch (Exception ignored) {
            }
            return o;
        }

        public String lastSeenText() {
            if (lastSeen <= 0) {
                return "从未连接";
            }
            try {
                return new java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.US)
                        .format(new java.util.Date(lastSeen));
            } catch (Exception e) {
                return "";
            }
        }

        public String label() {
            String who = (name == null || name.isEmpty()) ? addr : name;
            return who + (revoked ? "（已撤销）" : "");
        }
    }

    private final Store store;
    private final List<Device> devices = new ArrayList<Device>();

    public TrustStore(Store store) {
        this.store = store;
        load();
    }

    private static volatile TrustStore sInstance;

    public static TrustStore get(Context context) {
        TrustStore hit = sInstance;
        if (hit != null) {
            return hit;
        }
        synchronized (TrustStore.class) {
            if (sInstance == null) {
                final Context app = context.getApplicationContext();
                sInstance = new TrustStore(new Store() {
                    @Override
                    public String read() {
                        try {
                            SharedPreferences sp = app.getSharedPreferences(
                                    PREF_FILE, Context.MODE_PRIVATE);
                            return sp.getString(PREF_KEY, "");
                        } catch (Exception e) {
                            return "";
                        }
                    }

                    @Override
                    public void write(String json) {
                        try {
                            app.getSharedPreferences(PREF_FILE, Context.MODE_PRIVATE)
                                    .edit().putString(PREF_KEY, json).apply();
                        } catch (Exception ignored) {
                        }
                    }
                });
            }
            return sInstance;
        }
    }

    public synchronized List<Device> list() {
        return new ArrayList<Device>(devices);
    }

    public synchronized int size() {
        return devices.size();
    }

    public synchronized Device find(String id) {
        if (id == null || id.isEmpty()) {
            return null;
        }
        for (Device d : devices) {
            if (id.equals(d.id)) {
                return d;
            }
        }
        return null;
    }

    /** 连接成功后写入/刷新一条记录，返回该条（永不返回 null） */
    public synchronized Device touch(String id, String name, String addr,
                                     String permissionsJson, String tokenPrefix) {
        String key = id == null ? "" : id.trim();
        if (key.isEmpty()) {
            key = keyFor(addr, name);
        }
        Device d = find(key);
        if (d == null) {
            d = new Device();
            d.id = key;
            devices.add(d);
        }
        if (name != null && !name.isEmpty()) {
            d.name = name.length() > 64 ? name.substring(0, 64) : name;
        }
        if (addr != null && !addr.isEmpty()) {
            d.addr = addr.length() > 64 ? addr.substring(0, 64) : addr;
        }
        d.lastSeen = System.currentTimeMillis();
        if (permissionsJson != null && !permissionsJson.isEmpty()) {
            d.permissions = permissionsJson;
        }
        if (tokenPrefix != null && !tokenPrefix.isEmpty()) {
            d.tokenPrefix = TrustStore.tokenPrefix(tokenPrefix);
        }
        d.revoked = false;
        while (devices.size() > MAX_DEVICES) {
            devices.remove(0);
        }
        save();
        return d;
    }

    /** 删除一条记录；返回是否真的删掉了 */
    public synchronized boolean remove(String id) {
        Device d = find(id);
        if (d == null) {
            return false;
        }
        devices.remove(d);
        save();
        return true;
    }

    public synchronized void clear() {
        devices.clear();
        save();
    }

    /** PC 没下发 deviceId 时，用地址+名字派生一个稳定的本地键 */
    public static String keyFor(String addr, String name) {
        String raw = (addr == null ? "" : addr) + "|" + (name == null ? "" : name);
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(raw.getBytes("UTF-8"));
            StringBuilder sb = new StringBuilder(32);
            for (int i = 0; i < 16; i++) {
                int v = digest[i] & 0xFF;
                sb.append(Character.forDigit(v >>> 4, 16));
                sb.append(Character.forDigit(v & 0x0F, 16));
            }
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    /** token 只留前 6 位用于界面辨认 */
    public static String tokenPrefix(String token) {
        if (token == null || token.isEmpty()) {
            return "";
        }
        return token.length() <= 6 ? token : token.substring(0, 6);
    }

    private void load() {
        devices.clear();
        String raw = store == null ? "" : store.read();
        if (raw == null || raw.isEmpty()) {
            return;
        }
        try {
            JSONObject root = new JSONObject(raw);
            JSONArray arr = root.optJSONArray("items");
            if (arr == null) {
                return;
            }
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) {
                    continue;
                }
                Device d = new Device();
                d.id = o.optString("id", "");
                if (d.id.isEmpty()) {
                    continue;
                }
                d.name = o.optString("name", "");
                d.addr = o.optString("addr", "");
                d.lastSeen = o.optLong("lastSeen", 0L);
                d.permissions = o.optString("permissions", "");
                d.tokenPrefix = o.optString("tokenPrefix", "");
                d.revoked = o.optBoolean("revoked", false);
                devices.add(d);
            }
        } catch (Exception ignored) {
            devices.clear();
        }
    }

    private void save() {
        if (store == null) {
            return;
        }
        try {
            JSONArray arr = new JSONArray();
            for (Device d : devices) {
                arr.put(d.toJson());
            }
            JSONObject root = new JSONObject();
            root.put("schema_version", 1);
            root.put("items", arr);
            store.write(root.toString());
        } catch (Exception ignored) {
        }
    }
}
