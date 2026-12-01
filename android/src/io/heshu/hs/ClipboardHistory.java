package io.heshu.hs;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 本地剪贴板历史（最近 100 条），与 PC 端 {@code hs_clipboard.ClipboardHistory} 对齐。
 *
 *   · 存储：SharedPreferences 里一段 JSON（100 条上限，量很小，无需 SQLite）；
 *   · 去重：同方向 + 同文本哈希 + 5 秒内只更新时间，不刷屏；
 *   · 淘汰：超出 100 条时先丢最旧的未置顶条目，置顶永不淘汰；
 *   · 隐私：本地保留原文（供"复制"回填），同步给 PC 的副本统一脱敏
 *     （token=/验证码/JWT/云厂商密钥打码），与 PC 端 mask_sensitive 语义一致；
 *   · 采集开关在 {@link PrivacyConsent}，未授权时调用方不得调用 {@link #add}。
 *
 * 纯逻辑部分通过 {@link Store} 注入，可在 JVM 下用内存实现单测。
 */
public final class ClipboardHistory {

    public static final int MAX_ITEMS = 100;
    public static final int MAX_TEXT_CHARS = 8000;
    public static final int PREVIEW_CHARS = 80;
    public static final long DEDUPE_WINDOW_MS = 5000L;

    private static final String PREF_FILE = "hs_clipboard";
    private static final String PREF_KEY = "history_json";
    private static final String MASK = "****";

    private static final Pattern KV_RE = Pattern.compile(
            "(?i)\\b(token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key|"
                    + "auth[_-]?key|auth[_-]?token|bearer|pin|otp|passcode)\\b"
                    + "(\\s*[:=：]\\s*)(\\S+)");
    private static final Pattern CODE_RE = Pattern.compile(
            "(验证码|校验码|动态码|短信码|verification code|code)\\s*[:：]?\\s*(\\d{4,8})",
            Pattern.CASE_INSENSITIVE);
    private static final Pattern JWT_RE = Pattern.compile(
            "\\beyJ[A-Za-z0-9_\\-]{8,}(?:\\.[A-Za-z0-9_\\-]{4,}){0,2}\\b");
    private static final Pattern KEY_RE = Pattern.compile(
            "(?i)\\b(?:sk|pk|rk|ghp|gho|ghs|xox[abprs])[-_][A-Za-z0-9_\\-]{8,}\\b");

    /** 存储抽象：生产用 SharedPreferences，单测用内存实现。 */
    public interface Store {
        String read();

        void write(String json);
    }

    /** 一条历史记录（字段名与协议 items 一一对应）。 */
    public static final class Item {
        public String id = "";
        /** epoch 秒（与 PC 端 time.time() 一致，便于 since 增量同步） */
        public double time;
        public String direction = "unknown";
        public String device = "";
        public String preview = "";
        public String textHash = "";
        public boolean pinned;
        public String text = "";
        public int size;
        public boolean masked;

        public JSONObject toJson(boolean mask) {
            JSONObject o = new JSONObject();
            String body = text == null ? "" : text;
            String prev = preview == null ? "" : preview;
            boolean hit = masked;
            if (mask && !body.isEmpty()) {
                String m = maskSensitive(body);
                hit = hit || !m.equals(body);
                body = m;
                prev = previewOf(m);
            }
            try {
                o.put("id", id);
                o.put("time", time);
                o.put("direction", direction);
                o.put("device", device);
                o.put("preview", prev);
                o.put("text_hash", textHash);
                o.put("pinned", pinned);
                o.put("text", body);
                o.put("size", size);
                o.put("masked", hit);
            } catch (Exception ignored) {
            }
            return o;
        }

        public String timeText() {
            try {
                return new SimpleDateFormat("MM-dd HH:mm", Locale.US)
                        .format(new Date((long) (time * 1000.0)));
            } catch (Exception e) {
                return "";
            }
        }
    }

    private final Store store;
    private final List<Item> items = new ArrayList<Item>();
    private final Map<String, Long> lastAdded = new HashMap<String, Long>();

    public ClipboardHistory(Store store) {
        this.store = store;
        load();
    }

    // ==================== 生产入口 ====================

    private static volatile ClipboardHistory sInstance;

    public static ClipboardHistory get(Context context) {
        ClipboardHistory hit = sInstance;
        if (hit != null) {
            return hit;
        }
        synchronized (ClipboardHistory.class) {
            if (sInstance == null) {
                final Context app = context.getApplicationContext();
                sInstance = new ClipboardHistory(new Store() {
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

    /** 隐私撤回时清空并让下次重新从磁盘加载 */
    public static void resetInstance() {
        sInstance = null;
    }

    // ==================== 读写 ====================

    public synchronized Item add(String text, String direction, String device) {
        String raw = text == null ? "" : text;
        if (raw.trim().isEmpty()) {
            return null;
        }
        if (raw.length() > MAX_TEXT_CHARS) {
            raw = raw.substring(0, MAX_TEXT_CHARS);
        }
        String dir = cleanDirection(direction);
        String hash = hash32(raw);
        long now = System.currentTimeMillis();
        String key = dir + "|" + hash;

        Long last = lastAdded.get(key);
        if (last != null && now - last <= DEDUPE_WINDOW_MS) {
            for (int i = 0; i < items.size(); i++) {
                Item it = items.get(i);
                if (hash.equals(it.textHash) && dir.equals(it.direction)) {
                    it.time = now / 1000.0;
                    if (device != null && !device.isEmpty()) {
                        it.device = device;
                    }
                    lastAdded.put(key, now);
                    sort();
                    save();
                    return it;
                }
            }
        }

        Item it = new Item();
        it.id = newId();
        it.time = now / 1000.0;
        it.direction = dir;
        it.device = device == null ? "" : device;
        it.text = raw;
        it.preview = previewOf(raw);
        it.textHash = hash;
        it.size = utf8Length(raw);
        it.pinned = false;
        it.masked = false;
        items.add(0, it);
        lastAdded.put(key, now);
        trim();
        sort();
        save();
        return it;
    }

    public synchronized List<Item> list(int limit) {
        List<Item> out = new ArrayList<Item>();
        int max = limit <= 0 ? MAX_ITEMS : limit;
        for (Item it : items) {
            if (out.size() >= max) {
                break;
            }
            out.add(it);
        }
        return out;
    }

    public synchronized List<Item> search(String q, int limit) {
        String needle = q == null ? "" : q.trim().toLowerCase(Locale.US);
        if (needle.isEmpty()) {
            return list(limit);
        }
        List<Item> out = new ArrayList<Item>();
        int max = limit <= 0 ? MAX_ITEMS : limit;
        for (Item it : items) {
            String hay = ((it.preview == null ? "" : it.preview) + " "
                    + (it.text == null ? "" : it.text) + " "
                    + (it.device == null ? "" : it.device)).toLowerCase(Locale.US);
            if (hay.contains(needle)) {
                out.add(it);
                if (out.size() >= max) {
                    break;
                }
            }
        }
        return out;
    }

    public synchronized Item find(String id) {
        if (id == null || id.isEmpty()) {
            return null;
        }
        for (Item it : items) {
            if (id.equals(it.id)) {
                return it;
            }
        }
        return null;
    }

    public synchronized boolean pin(String id, boolean pinned) {
        Item it = find(id);
        if (it == null) {
            return false;
        }
        it.pinned = pinned;
        sort();
        trim();
        save();
        return true;
    }

    /** 清空历史；keepPinned=true 时保留置顶条目。返回删除条数。 */
    public synchronized int clear(boolean keepPinned) {
        int before = items.size();
        if (keepPinned) {
            List<Item> kept = new ArrayList<Item>();
            for (Item it : items) {
                if (it.pinned) {
                    kept.add(it);
                }
            }
            items.clear();
            items.addAll(kept);
        } else {
            items.clear();
        }
        lastAdded.clear();
        save();
        return before - items.size();
    }

    /** 合并远端（PC 推来的 clipboard_history.items / 请求的应答）。返回新增条数。 */
    public synchronized int merge(JSONArray array) {
        if (array == null) {
            return 0;
        }
        int added = 0;
        long now = System.currentTimeMillis();
        for (int i = 0; i < array.length(); i++) {
            JSONObject o = array.optJSONObject(i);
            if (o == null) {
                continue;
            }
            String text = o.optString("text", "");
            if (text == null || text.trim().isEmpty()) {
                continue;
            }
            if (text.length() > MAX_TEXT_CHARS) {
                text = text.substring(0, MAX_TEXT_CHARS);
            }
            String dir = cleanDirection(o.optString("direction",
                    o.optString("dir", "pc")));
            String hash = o.optString("text_hash", "");
            if (hash.length() != 32) {
                hash = hash32(text);
            }
            boolean dup = false;
            for (Item it : items) {
                if (hash.equals(it.textHash) && dir.equals(it.direction)) {
                    dup = true;
                    break;
                }
            }
            if (dup) {
                continue;
            }
            double ts = o.optDouble("time", 0);
            if (ts <= 0) {
                ts = o.optDouble("ts", 0);
            }
            if (ts <= 0) {
                ts = now / 1000.0;
            }
            Item it = new Item();
            it.id = o.optString("id", "");
            if (it.id.length() > 32) {
                it.id = it.id.substring(0, 32);
            }
            if (it.id.isEmpty()) {
                it.id = newId();
            }
            it.time = Math.min(ts, now / 1000.0);
            it.direction = dir;
            it.device = o.optString("device", "");
            it.text = text;
            it.preview = o.optString("preview", previewOf(text));
            it.textHash = hash;
            it.pinned = o.optBoolean("pinned", false);
            it.size = o.optInt("size", utf8Length(text));
            it.masked = o.optBoolean("masked", false);
            items.add(it);
            added++;
        }
        if (added > 0) {
            trim();
            sort();
            save();
        }
        return added;
    }

    /** 供 clipboard_history 请求/应答使用的脱敏数组 */
    public synchronized JSONArray exportJson(int limit) {
        JSONArray arr = new JSONArray();
        for (Item it : list(limit)) {
            arr.put(it.toJson(true));
        }
        return arr;
    }

    public synchronized int size() {
        return items.size();
    }

    // ==================== 内部 ====================

    private void load() {
        items.clear();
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
                String text = o.optString("text", "");
                if (text.isEmpty()) {
                    continue;
                }
                Item it = new Item();
                it.id = o.optString("id", "");
                it.time = o.optDouble("time", 0);
                it.direction = cleanDirection(o.optString("direction", "unknown"));
                it.device = o.optString("device", "");
                it.preview = o.optString("preview", previewOf(text));
                it.textHash = o.optString("text_hash", hash32(text));
                it.pinned = o.optBoolean("pinned", false);
                it.text = text;
                it.size = o.optInt("size", utf8Length(text));
                it.masked = o.optBoolean("masked", false);
                items.add(it);
            }
        } catch (Exception ignored) {
            items.clear();
        }
        trim();
        sort();
    }

    private void save() {
        if (store == null) {
            return;
        }
        try {
            JSONArray arr = new JSONArray();
            for (Item it : items) {
                arr.put(it.toJson(false));
            }
            JSONObject root = new JSONObject();
            root.put("schema_version", 1);
            root.put("items", arr);
            store.write(root.toString());
        } catch (Exception ignored) {
        }
    }

    /** 置顶优先，其次时间倒序 */
    private void sort() {
        java.util.Collections.sort(items, new java.util.Comparator<Item>() {
            @Override
            public int compare(Item a, Item b) {
                if (a.pinned != b.pinned) {
                    return a.pinned ? -1 : 1;
                }
                return Double.compare(b.time, a.time);
            }
        });
    }

    /** 超过上限时优先丢最旧的未置顶条目 */
    private void trim() {
        while (items.size() > MAX_ITEMS) {
            int victim = -1;
            double oldest = Double.MAX_VALUE;
            for (int i = 0; i < items.size(); i++) {
                Item it = items.get(i);
                if (it.pinned) {
                    continue;
                }
                if (it.time < oldest) {
                    oldest = it.time;
                    victim = i;
                }
            }
            if (victim < 0) {
                victim = items.size() - 1;
            }
            items.remove(victim);
        }
    }

    private static String newId() {
        byte[] buf = new byte[8];
        new java.security.SecureRandom().nextBytes(buf);
        StringBuilder sb = new StringBuilder(16);
        for (byte b : buf) {
            int v = b & 0xFF;
            sb.append(Character.forDigit(v >>> 4, 16));
            sb.append(Character.forDigit(v & 0x0F, 16));
        }
        return sb.toString();
    }

    public static String cleanDirection(String direction) {
        String key = direction == null ? "" : direction.trim().toLowerCase(Locale.US);
        if ("phone".equals(key) || "phone->pc".equals(key)) {
            return "phone";
        }
        if ("pc".equals(key) || "pc->phone".equals(key)) {
            return "pc";
        }
        return "unknown";
    }

    public static String hash32(String text) {
        String raw = text == null ? "" : text;
        try {
            byte[] digest = java.security.MessageDigest.getInstance("SHA-256")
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

    public static String previewOf(String text) {
        String flat = text == null ? "" : text.replaceAll("\\s+", " ").trim();
        if (flat.length() > PREVIEW_CHARS) {
            return flat.substring(0, PREVIEW_CHARS) + "…";
        }
        return flat;
    }

    /** 与 PC hs_clipboard.mask_sensitive 同语义的轻量脱敏（用于同步出去的副本） */
    public static String maskSensitive(String text) {
        if (text == null || text.isEmpty()) {
            return "";
        }
        String out = text;
        try {
            out = KV_RE.matcher(out).replaceAll("$1$2" + MASK);
            out = CODE_RE.matcher(out).replaceAll("$1 " + MASK);
            out = JWT_RE.matcher(out).replaceAll(MASK);
            out = KEY_RE.matcher(out).replaceAll(MASK);
        } catch (Exception ignored) {
            return MASK;
        }
        return out;
    }

    private static int utf8Length(String s) {
        try {
            return s.getBytes("UTF-8").length;
        } catch (Exception e) {
            return s.length();
        }
    }
}
