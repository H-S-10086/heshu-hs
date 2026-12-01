package io.heshu.hs;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * ClipboardHistory 纯 JVM 单测：去重、上限、置顶、持久化、远端合并、脱敏。
 */
public final class ClipboardHistoryTest {

    private static int checks = 0;

    /** 内存存储，替代 SharedPreferences */
    private static final class MemoryStore implements ClipboardHistory.Store {
        private String data = "";

        @Override
        public String read() {
            return data;
        }

        @Override
        public void write(String json) {
            data = json;
        }
    }

    public static void main(String[] args) throws Exception {
        // ---------- 去重 ----------
        MemoryStore store = new MemoryStore();
        ClipboardHistory h = new ClipboardHistory(store);
        eq("EMPTY", 0, h.size());

        ClipboardHistory.Item first = h.add("hello world", "phone", "Pixel");
        check("ADD_RETURNS_ITEM", first != null);
        eq("ADD_COUNT", 1, h.size());
        eq("ADD_ID_LEN", 16, first.id.length());

        h.add("hello world", "phone", "Pixel");       // 5 秒内同方向同文本：只更新时间
        eq("DEDUPE", 1, h.size());

        h.add("hello world", "pc", "PC");             // 方向不同：算新条目
        eq("DEDUPE_BY_DIRECTION", 2, h.size());

        h.add("   ", "phone", "");                    // 空白不入库
        eq("SKIP_BLANK", 2, h.size());

        eq("DIRECTION_NORMALIZE", "phone",
                ClipboardHistory.cleanDirection("phone->pc"));
        eq("DIRECTION_UNKNOWN", "unknown",
                ClipboardHistory.cleanDirection("weird"));

        // ---------- 上限 100 ----------
        ClipboardHistory cap = new ClipboardHistory(new MemoryStore());
        for (int i = 0; i < 130; i++) {
            cap.add("text-" + i, "phone", "d");
        }
        eq("CAP_100", 100, cap.size());
        eq("CAP_NEWEST_FIRST", "text-129", cap.list(1).get(0).preview);

        // ---------- 置顶不淘汰 ----------
        ClipboardHistory.Item oldest = cap.list(100).get(99);
        check("PIN_SMALL", cap.pin(oldest.id, true));
        eq("PIN_FIRST", oldest.id, cap.list(1).get(0).id);
        for (int i = 0; i < 120; i++) {
            cap.add("more-" + i, "phone", "d");
        }
        eq("CAP_AFTER_MORE", 100, cap.size());
        check("PIN_KEPT", cap.find(oldest.id) != null && cap.find(oldest.id).pinned);

        // ---------- 清空（保留置顶） ----------
        int removed = cap.clear(true);
        eq("CLEAR_KEEP_PIN", 1, cap.size());
        check("CLEAR_REMOVED", removed >= 99);
        int removedAll = cap.clear(false);
        eq("CLEAR_ALL", 0, cap.size());
        check("CLEAR_ALL_REMOVED", removedAll >= 1);

        // ---------- 持久化 ----------
        MemoryStore pStore = new MemoryStore();
        ClipboardHistory p1 = new ClipboardHistory(pStore);
        p1.add("persist me", "pc", "PC");
        ClipboardHistory p2 = new ClipboardHistory(pStore);
        eq("PERSIST_COUNT", 1, p2.size());
        eq("PERSIST_TEXT", "persist me", p2.list(1).get(0).text);
        eq("PERSIST_DIR", "pc", p2.list(1).get(0).direction);

        // ---------- 远端合并 ----------
        JSONArray arr = new JSONArray();
        arr.put(remote("remote one", 1700000000.0, "pc"));
        arr.put(remote("remote one", 1700000001.0, "pc"));   // 同哈希同方向：去重
        arr.put(remote("remote two", 1700000002.0, "phone"));
        eq("MERGE_ADDED", 2, p2.merge(arr));
        eq("MERGE_COUNT", 3, p2.size());
        eq("MERGE_NOOP", 0, p2.merge(arr));

        // ---------- 同步副本脱敏 ----------
        ClipboardHistory m = new ClipboardHistory(new MemoryStore());
        m.add("token=abcdef1234567890", "phone", "d");
        JSONArray out = m.exportJson(10);
        String masked = out.optJSONObject(0).optString("text", "");
        check("MASK_TOKEN", masked.contains("****")
                && !masked.contains("abcdef1234567890"));
        eq("MASK_PLAIN", "普通文本", ClipboardHistory.maskSensitive("普通文本"));
        eq("HASH32", "2cf24dba5fb0a30e26e83b2ac5b9e29e",
                ClipboardHistory.hash32("hello"));

        // ---------- 搜索 ----------
        eq("SEARCH_HIT", 1, p2.search("remote two", 10).size());
        eq("SEARCH_MISS", 0, p2.search("not-there", 10).size());

        System.out.println("===== ClipboardHistory " + checks + " checks passed =====");
    }

    private static JSONObject remote(String text, double time, String dir) throws Exception {
        JSONObject o = new JSONObject();
        o.put("text", text);
        o.put("time", time);
        o.put("direction", dir);
        o.put("text_hash", ClipboardHistory.hash32(text));
        return o;
    }

    private static void eq(String name, int expected, int actual) {
        eq(name, String.valueOf(expected), String.valueOf(actual));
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
}
