package android.content;

import java.util.HashMap;
import java.util.Map;

/** JVM 单测用的 SharedPreferences 内存替身（每个实例独立存储）。 */
public class SharedPreferences {

    private final Map<String, Object> values = new HashMap<String, Object>();

    public String getString(String key, String defValue) {
        Object v = values.get(key);
        return (v instanceof String) ? (String) v : defValue;
    }

    public boolean getBoolean(String key, boolean defValue) {
        Object v = values.get(key);
        return (v instanceof Boolean) ? ((Boolean) v).booleanValue() : defValue;
    }

    public int getInt(String key, int defValue) {
        Object v = values.get(key);
        return (v instanceof Number) ? ((Number) v).intValue() : defValue;
    }

    public long getLong(String key, long defValue) {
        Object v = values.get(key);
        return (v instanceof Number) ? ((Number) v).longValue() : defValue;
    }

    public Editor edit() {
        return new Editor(this);
    }

    public static class Editor {
        private final SharedPreferences target;
        private final Map<String, Object> pending = new HashMap<String, Object>();

        Editor(SharedPreferences target) {
            this.target = target;
        }

        public Editor putString(String key, String value) {
            pending.put(key, value);
            return this;
        }

        public Editor putBoolean(String key, boolean value) {
            pending.put(key, Boolean.valueOf(value));
            return this;
        }

        public Editor putInt(String key, int value) {
            pending.put(key, Integer.valueOf(value));
            return this;
        }

        public Editor putLong(String key, long value) {
            pending.put(key, Long.valueOf(value));
            return this;
        }

        public Editor remove(String key) {
            pending.put(key, null);
            return this;
        }

        public void apply() {
            commit();
        }

        public boolean commit() {
            for (Map.Entry<String, Object> e : pending.entrySet()) {
                if (e.getValue() == null) {
                    target.values.remove(e.getKey());
                } else {
                    target.values.put(e.getKey(), e.getValue());
                }
            }
            pending.clear();
            return true;
        }
    }
}
