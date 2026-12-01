package io.heshu.hs;

/**
 * TrustStore 纯 JVM 单测：序列化/反序列化、键派生、刷新、删除。
 */
public final class TrustStoreTest {

    private static int checks = 0;

    private static final class MemoryStore implements TrustStore.Store {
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

    public static void main(String[] args) {
        MemoryStore store = new MemoryStore();
        TrustStore ts = new TrustStore(store);
        eq("EMPTY", 0, ts.size());

        // ---------- 新增（PC 没给 deviceId，用地址+名字派生） ----------
        TrustStore.Device d = ts.touch("", "MyPC", "192.168.1.8:8080",
                "{\"clipboard\":true}", "abcdef123456");
        check("AUTO_ID", d != null && d.id.matches("[0-9a-f]{32}"));
        eq("KEY_VECTOR", "5c7d9c500a57f79371e81ec13794ed06",
                TrustStore.keyFor("192.168.1.8:8080", "MyPC"));
        eq("KEY_MATCH", TrustStore.keyFor("192.168.1.8:8080", "MyPC"), d.id);
        eq("COUNT_1", 1, ts.size());
        eq("TOKEN_PREFIX_STORED", "abcdef", d.tokenPrefix);
        eq("TOKEN_PREFIX_6", "abcdef", TrustStore.tokenPrefix("abcdef123456"));
        eq("TOKEN_PREFIX_SHORT", "abc", TrustStore.tokenPrefix("abc"));
        eq("TOKEN_PREFIX_EMPTY", "", TrustStore.tokenPrefix(""));

        // ---------- 反序列化 ----------
        TrustStore reloaded = new TrustStore(store);
        eq("PERSIST_COUNT", 1, reloaded.size());
        TrustStore.Device back = reloaded.list().get(0);
        eq("PERSIST_ID", d.id, back.id);
        eq("PERSIST_NAME", "MyPC", back.name);
        eq("PERSIST_ADDR", "192.168.1.8:8080", back.addr);
        eq("PERSIST_PERM", "{\"clipboard\":true}", back.permissions);
        check("PERSIST_SEEN", back.lastSeen > 0L);
        check("PERSIST_NOT_REVOKED", !back.revoked);

        // ---------- 同一设备刷新不新增 ----------
        reloaded.touch(d.id, "MyPC-2", "192.168.1.9:8080", "", "zzz");
        eq("UPDATE_COUNT", 1, reloaded.size());
        eq("UPDATE_NAME", "MyPC-2", reloaded.find(d.id).name);
        eq("UPDATE_ADDR", "192.168.1.9:8080", reloaded.find(d.id).addr);
        eq("UPDATE_PREFIX", "zzz", reloaded.find(d.id).tokenPrefix);
        eq("UPDATE_PERM_KEPT", "{\"clipboard\":true}",
                reloaded.find(d.id).permissions);

        // ---------- 第二台设备 ----------
        reloaded.touch("", "OtherPC", "10.0.0.2:8080", "", "q1");
        eq("COUNT_2", 2, reloaded.size());
        eq("RELOAD_COUNT_2", 2, new TrustStore(store).size());

        // ---------- 删除 ----------
        check("REMOVE", reloaded.remove(d.id));
        check("REMOVE_TWICE", !reloaded.remove(d.id));
        eq("AFTER_REMOVE", 1, reloaded.size());
        eq("AFTER_REMOVE_PERSIST", 1, new TrustStore(store).size());

        // ---------- 清空 ----------
        reloaded.clear();
        eq("CLEAR", 0, reloaded.size());
        eq("CLEAR_PERSIST", 0, new TrustStore(store).size());

        System.out.println("===== TrustStore " + checks + " checks passed =====");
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
