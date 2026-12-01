package io.heshu.hs;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 通知回复（3.x）。
 *
 * 分工：
 *   · 本类只做「最近通知记录 + 协议帧构造」的纯逻辑，不引用任何 android.*，
 *     因此可以在 JVM 下直接单测；
 *   · 真正把文本塞进 {@code RemoteInput} 并触发 PendingIntent 的动作由
 *     {@link NotifyListener} 实现，通过 {@link Gateway} 注入；
 *   · 收到 PC 的 {@code notification_reply} 时由 LinkService 调用
 *     {@link #deliver(String, String)}，返回 true 表示已回填到通知，
 *     false 时调用方回退为"复制文本到剪贴板"。
 *
 * 安全：只保存 标题/正文（最多 200 字）与通知 ID，不落盘、不写日志原文，
 * 进程结束即清空。
 */
public final class NotificationReply {

    public static final int MAX_RECORDS = 50;
    public static final int MAX_TEXT = 200;
    /** 与 hs_protocol.MAX_REPLY_TEXT（1024）对齐 */
    public static final int MAX_REPLY_TEXT = 1024;
    public static final int MAX_ID = 128;

    /** 由 NotifyListener 注入的 RemoteInput 回填通道 */
    public interface Gateway {
        boolean reply(String notificationId, String text);
    }

    public static final class Record {
        public String id = "";
        public String app = "";
        public String title = "";
        public String text = "";
        public long ts;
        public boolean hasRemoteInput;
    }

    private static final LinkedHashMap<String, Record> RECORDS =
            new LinkedHashMap<String, Record>();
    private static volatile Gateway gateway;

    private NotificationReply() {
    }

    public static void setGateway(Gateway g) {
        gateway = g;
    }

    /** 记录一条通知；id 为空或超出上限时丢弃最旧的。 */
    public static void remember(String id, String app, String title, String text,
                                long ts, boolean hasRemoteInput) {
        String key = trim(id, MAX_ID);
        if (key.isEmpty()) {
            return;
        }
        Record r = new Record();
        r.id = key;
        r.app = trim(app, 128);
        r.title = trim(title, 256);
        r.text = trim(text, MAX_TEXT);
        r.ts = ts;
        r.hasRemoteInput = hasRemoteInput;
        synchronized (RECORDS) {
            RECORDS.remove(key);
            RECORDS.put(key, r);
            Iterator<String> it = RECORDS.keySet().iterator();
            while (RECORDS.size() > MAX_RECORDS && it.hasNext()) {
                it.next();
                it.remove();
            }
        }
    }

    public static Record find(String id) {
        if (id == null || id.isEmpty()) {
            return null;
        }
        synchronized (RECORDS) {
            return RECORDS.get(id);
        }
    }

    public static List<Record> recent(int limit) {
        List<Record> out = new ArrayList<Record>();
        int max = limit <= 0 ? MAX_RECORDS : limit;
        synchronized (RECORDS) {
            Iterator<Map.Entry<String, Record>> it =
                    RECORDS.entrySet().iterator();
            List<Record> all = new ArrayList<Record>();
            while (it.hasNext()) {
                all.add(it.next().getValue());
            }
            for (int i = all.size() - 1; i >= 0 && out.size() < max; i--) {
                out.add(all.get(i));
            }
        }
        return out;
    }

    public static int size() {
        synchronized (RECORDS) {
            return RECORDS.size();
        }
    }

    public static void clear() {
        synchronized (RECORDS) {
            RECORDS.clear();
        }
    }

    /**
     * 尝试用 RemoteInput 回填；返回 false 表示无可用通道，
     * 调用方应回退为复制文本。
     */
    public static boolean deliver(String notificationId, String text) {
        String id = notificationId == null ? "" : notificationId.trim();
        String body = text == null ? "" : text.trim();
        if (id.isEmpty() || body.isEmpty()) {
            return false;
        }
        Gateway g = gateway;
        if (g == null) {
            return false;
        }
        try {
            return g.reply(id, body.length() > MAX_REPLY_TEXT
                    ? body.substring(0, MAX_REPLY_TEXT) : body);
        } catch (Exception e) {
            return false;
        }
    }

    /** 手机侧回执（PC 端 hs_protocol 允许 ok/ts/notificationId/id/text 字段） */
    public static JSONObject buildReceipt(String notificationId, boolean ok, String text,
                                          String reason) {
        JSONObject o = new JSONObject();
        String id = trim(notificationId, MAX_ID);
        try {
            o.put("type", "notification_reply");
            o.put("notificationId", id);
            o.put("id", id);
            o.put("ok", ok);
            o.put("ts", System.currentTimeMillis());
            if (text != null && !text.isEmpty()) {
                o.put("text", text.length() > MAX_REPLY_TEXT
                        ? text.substring(0, MAX_REPLY_TEXT) : text);
            }
            if (reason != null && !reason.isEmpty()) {
                o.put("reason", reason.length() > 128
                        ? reason.substring(0, 128) : reason);
            }
        } catch (Exception ignored) {
        }
        return o;
    }

    /** 通知列表帧（供界面展示，非协议必需） */
    public static JSONArray recentJson(int limit) {
        JSONArray arr = new JSONArray();
        for (Record r : recent(limit)) {
            JSONObject o = new JSONObject();
            try {
                o.put("id", r.id);
                o.put("app", r.app);
                o.put("title", r.title);
                o.put("text", r.text);
                o.put("ts", r.ts);
                o.put("replyable", r.hasRemoteInput);
            } catch (Exception ignored) {
            }
            arr.put(o);
        }
        return arr;
    }

    private static String trim(String s, int max) {
        if (s == null) {
            return "";
        }
        String v = s.length() > max ? s.substring(0, max) : s;
        return v;
    }
}
