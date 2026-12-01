package org.json;

/**
 * JVM 单测用的 org.json 最小实现（够用即可，不追求完备）。
 *
 * 编译 APK 时用的是 android.jar 里的真实实现，本文件只在 tests/ 下参与 javac，
 * 用来让 ClipboardHistory / TrustStore / NotificationReply 这类纯逻辑类
 * 可以在没有 Android 运行时的机器上直接跑单测。
 */
public class JSONObject {

    public static final Object NULL = new Object();

    final java.util.LinkedHashMap<String, Object> map =
            new java.util.LinkedHashMap<String, Object>();

    public JSONObject() {
    }

    public JSONObject(String text) throws JSONException {
        if (text == null || text.trim().isEmpty()) {
            throw new JSONException("empty json");
        }
        Object parsed = new Parser(text).parseValue();
        if (!(parsed instanceof JSONObject)) {
            throw new JSONException("not an object");
        }
        map.putAll(((JSONObject) parsed).map);
    }

    public JSONObject put(String key, Object value) {
        map.put(key, value == null ? NULL : value);
        return this;
    }

    public JSONObject put(String key, int value) {
        return put(key, (Object) Integer.valueOf(value));
    }

    public JSONObject put(String key, long value) {
        return put(key, (Object) Long.valueOf(value));
    }

    public JSONObject put(String key, double value) {
        return put(key, (Object) Double.valueOf(value));
    }

    public JSONObject put(String key, boolean value) {
        return put(key, (Object) Boolean.valueOf(value));
    }

    public Object remove(String key) {
        return map.remove(key);
    }

    public boolean has(String key) {
        return map.containsKey(key);
    }

    public int length() {
        return map.size();
    }

    public Object opt(String key) {
        return map.get(key);
    }

    public java.util.Iterator<String> keys() {
        return map.keySet().iterator();
    }

    public String optString(String key) {
        return optString(key, "");
    }

    public String optString(String key, String fallback) {
        Object v = map.get(key);
        if (v == null || v == NULL) {
            return fallback;
        }
        if (v instanceof String) {
            return (String) v;
        }
        return String.valueOf(v);
    }

    public int optInt(String key, int fallback) {
        Object v = map.get(key);
        if (v instanceof Number) {
            return ((Number) v).intValue();
        }
        return fallback;
    }

    public long optLong(String key, long fallback) {
        Object v = map.get(key);
        if (v instanceof Number) {
            return ((Number) v).longValue();
        }
        return fallback;
    }

    public double optDouble(String key, double fallback) {
        Object v = map.get(key);
        if (v instanceof Number) {
            return ((Number) v).doubleValue();
        }
        return fallback;
    }

    public boolean optBoolean(String key, boolean fallback) {
        Object v = map.get(key);
        if (v instanceof Boolean) {
            return ((Boolean) v).booleanValue();
        }
        return fallback;
    }

    public JSONArray optJSONArray(String key) {
        Object v = map.get(key);
        return (v instanceof JSONArray) ? (JSONArray) v : null;
    }

    public JSONObject optJSONObject(String key) {
        Object v = map.get(key);
        return (v instanceof JSONObject) ? (JSONObject) v : null;
    }

    @Override
    public String toString() {
        StringBuilder sb = new StringBuilder();
        sb.append('{');
        boolean first = true;
        for (java.util.Map.Entry<String, Object> e : map.entrySet()) {
            if (!first) {
                sb.append(',');
            }
            first = false;
            quote(e.getKey(), sb);
            sb.append(':');
            value(e.getValue(), sb);
        }
        sb.append('}');
        return sb.toString();
    }

    static void quote(String s, StringBuilder sb) {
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
                        sb.append(c);
                    }
            }
        }
        sb.append('"');
    }

    static void value(Object v, StringBuilder sb) {
        if (v == null || v == NULL) {
            sb.append("null");
        } else if (v instanceof JSONObject) {
            sb.append(v.toString());
        } else if (v instanceof JSONArray) {
            sb.append(v.toString());
        } else if (v instanceof Boolean) {
            sb.append(v.toString());
        } else if (v instanceof Double || v instanceof Float) {
            double d = ((Number) v).doubleValue();
            if (d == Math.rint(d) && !Double.isInfinite(d)) {
                sb.append((long) d).append(".0");
            } else {
                sb.append(d);
            }
        } else if (v instanceof Number) {
            sb.append(v.toString());
        } else {
            quote(String.valueOf(v), sb);
        }
    }

    /** 极简递归下降解析器：对象 / 数组 / 字符串 / 数字 / true / false / null */
    static final class Parser {
        private final String s;
        private int i;

        Parser(String s) {
            this.s = s;
        }

        Object parseValue() throws JSONException {
            skip();
            if (i >= s.length()) {
                throw new JSONException("unexpected end");
            }
            char c = s.charAt(i);
            if (c == '{') {
                return parseObject();
            }
            if (c == '[') {
                return parseArray();
            }
            if (c == '"') {
                return parseString();
            }
            if (s.startsWith("true", i)) {
                i += 4;
                return Boolean.TRUE;
            }
            if (s.startsWith("false", i)) {
                i += 5;
                return Boolean.FALSE;
            }
            if (s.startsWith("null", i)) {
                i += 4;
                return NULL;
            }
            return parseNumber();
        }

        private JSONObject parseObject() throws JSONException {
            JSONObject o = new JSONObject();
            i++; // {
            skip();
            if (peek() == '}') {
                i++;
                return o;
            }
            while (true) {
                skip();
                String key = parseString();
                skip();
                expect(':');
                Object v = parseValue();
                o.map.put(key, v);
                skip();
                char c = peek();
                i++;
                if (c == '}') {
                    return o;
                }
                if (c != ',') {
                    throw new JSONException("bad object separator");
                }
            }
        }

        private JSONArray parseArray() throws JSONException {
            JSONArray arr = new JSONArray();
            i++; // [
            skip();
            if (peek() == ']') {
                i++;
                return arr;
            }
            while (true) {
                arr.list.add(parseValue());
                skip();
                char c = peek();
                i++;
                if (c == ']') {
                    return arr;
                }
                if (c != ',') {
                    throw new JSONException("bad array separator");
                }
            }
        }

        private String parseString() throws JSONException {
            skip();
            expect('"');
            StringBuilder sb = new StringBuilder();
            while (i < s.length()) {
                char c = s.charAt(i++);
                if (c == '"') {
                    return sb.toString();
                }
                if (c != '\\') {
                    sb.append(c);
                    continue;
                }
                char e = s.charAt(i++);
                switch (e) {
                    case '"':
                        sb.append('"');
                        break;
                    case '\\':
                        sb.append('\\');
                        break;
                    case '/':
                        sb.append('/');
                        break;
                    case 'b':
                        sb.append('\b');
                        break;
                    case 'f':
                        sb.append('\f');
                        break;
                    case 'n':
                        sb.append('\n');
                        break;
                    case 'r':
                        sb.append('\r');
                        break;
                    case 't':
                        sb.append('\t');
                        break;
                    case 'u':
                        sb.append((char) Integer.parseInt(s.substring(i, i + 4), 16));
                        i += 4;
                        break;
                    default:
                        throw new JSONException("bad escape");
                }
            }
            throw new JSONException("unterminated string");
        }

        private Object parseNumber() throws JSONException {
            int start = i;
            boolean dot = false;
            while (i < s.length()) {
                char c = s.charAt(i);
                if (c == '-' || c == '+' || (c >= '0' && c <= '9')) {
                    i++;
                } else if (c == '.' || c == 'e' || c == 'E') {
                    dot = true;
                    i++;
                } else {
                    break;
                }
            }
            String num = s.substring(start, i);
            try {
                if (dot) {
                    return Double.valueOf(num);
                }
                return Long.valueOf(num);
            } catch (NumberFormatException e) {
                throw new JSONException("bad number: " + num);
            }
        }

        private void expect(char c) throws JSONException {
            if (i >= s.length() || s.charAt(i) != c) {
                throw new JSONException("expect '" + c + "'");
            }
            i++;
        }

        private char peek() throws JSONException {
            if (i >= s.length()) {
                throw new JSONException("unexpected end");
            }
            return s.charAt(i);
        }

        private void skip() {
            while (i < s.length() && Character.isWhitespace(s.charAt(i))) {
                i++;
            }
        }
    }
}
