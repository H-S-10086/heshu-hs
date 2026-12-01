package org.json;

/** JVM 单测用的 org.json 数组最小实现（与 JSONObject 存根配套）。 */
public class JSONArray {

    final java.util.ArrayList<Object> list = new java.util.ArrayList<Object>();

    public JSONArray() {
    }

    public JSONArray(String text) throws JSONException {
        if (text == null || text.trim().isEmpty()) {
            throw new JSONException("empty json");
        }
        Object parsed = new JSONObject.Parser(text).parseValue();
        if (!(parsed instanceof JSONArray)) {
            throw new JSONException("not an array");
        }
        list.addAll(((JSONArray) parsed).list);
    }

    public JSONArray put(Object v) {
        list.add(v);
        return this;
    }

    public JSONArray put(int v) {
        return put((Object) Integer.valueOf(v));
    }

    public JSONArray put(long v) {
        return put((Object) Long.valueOf(v));
    }

    public JSONArray put(double v) {
        return put((Object) Double.valueOf(v));
    }

    public JSONArray put(boolean v) {
        return put((Object) Boolean.valueOf(v));
    }

    public int length() {
        return list.size();
    }

    public Object opt(int i) {
        return (i < 0 || i >= list.size()) ? null : list.get(i);
    }

    public Object get(int i) throws JSONException {
        if (i < 0 || i >= list.size()) {
            throw new JSONException("index out of range");
        }
        return list.get(i);
    }

    public JSONObject optJSONObject(int i) {
        Object v = opt(i);
        return (v instanceof JSONObject) ? (JSONObject) v : null;
    }

    public JSONArray optJSONArray(int i) {
        Object v = opt(i);
        return (v instanceof JSONArray) ? (JSONArray) v : null;
    }

    public String optString(int i, String fallback) {
        Object v = opt(i);
        if (v == null || v == JSONObject.NULL) {
            return fallback;
        }
        return String.valueOf(v);
    }

    @Override
    public String toString() {
        StringBuilder sb = new StringBuilder();
        sb.append('[');
        for (int i = 0; i < list.size(); i++) {
            if (i > 0) {
                sb.append(',');
            }
            JSONObject.value(list.get(i), sb);
        }
        sb.append(']');
        return sb.toString();
    }
}
