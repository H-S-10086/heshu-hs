package io.heshu.hs;

import org.json.JSONObject;

/**
 * NotificationReply 纯 JVM 单测：最近通知环形记录、回执帧字段、RemoteInput 网关。
 */
public final class NotificationReplyTest {

    private static int checks = 0;

    public static void main(String[] args) {
        NotificationReply.clear();
        eq("EMPTY", 0, NotificationReply.size());

        // ---------- 记录 + 查找 ----------
        NotificationReply.remember("n1", "微信", "张三", "在吗", 1700000000000L, true);
        eq("REMEMBER", 1, NotificationReply.size());
        check("FIND", NotificationReply.find("n1") != null);
        check("FIND_MISS", NotificationReply.find("nope") == null);
        eq("RECENT_FIRST", "n1", NotificationReply.recent(5).get(0).id);
        check("REPLYABLE", NotificationReply.recent(5).get(0).hasRemoteInput);
        eq("RECENT_JSON", "n1",
                NotificationReply.recentJson(5).optJSONObject(0).optString("id", ""));

        // 空 id 不入库
        NotificationReply.remember("", "app", "t", "b", 0L, false);
        eq("SKIP_EMPTY_ID", 1, NotificationReply.size());

        // ---------- 上限淘汰 ----------
        for (int i = 0; i < 60; i++) {
            NotificationReply.remember("x" + i, "app", "title", "body", i, false);
        }
        eq("MAX_RECORDS", 50, NotificationReply.size());
        check("EVICT_OLDEST", NotificationReply.find("n1") == null);
        check("KEEP_LATEST", NotificationReply.find("x59") != null);

        // ---------- RemoteInput 网关 ----------
        check("DELIVER_NO_GATEWAY", !NotificationReply.deliver("x59", "hi"));
        check("DELIVER_EMPTY_ID", !NotificationReply.deliver("", "hi"));

        final String[] captured = new String[2];
        NotificationReply.setGateway(new NotificationReply.Gateway() {
            @Override
            public boolean reply(String notificationId, String text) {
                captured[0] = notificationId;
                captured[1] = text;
                return true;
            }
        });
        check("DELIVER_OK", NotificationReply.deliver("x59", "  hello  "));
        eq("DELIVER_ID", "x59", captured[0]);
        eq("DELIVER_TEXT_TRIMMED", "hello", captured[1]);
        NotificationReply.setGateway(null);
        check("DELIVER_AFTER_CLEAR", !NotificationReply.deliver("x59", "hi"));

        // ---------- 回执帧 ----------
        JSONObject ok = NotificationReply.buildReceipt("n9", true, "收到", null);
        eq("RECEIPT_TYPE", "notification_reply", ok.optString("type", ""));
        eq("RECEIPT_ID", "n9", ok.optString("notificationId", ""));
        eq("RECEIPT_ID2", "n9", ok.optString("id", ""));
        check("RECEIPT_OK", ok.optBoolean("ok", false));
        eq("RECEIPT_TEXT", "收到", ok.optString("text", ""));
        check("RECEIPT_TS", ok.optLong("ts", 0L) > 0L);
        check("RECEIPT_NO_REASON", !ok.has("reason"));

        JSONObject fail = NotificationReply.buildReceipt("n9", false, null, "无 RemoteInput");
        check("RECEIPT_FAIL", !fail.optBoolean("ok", true));
        eq("RECEIPT_REASON", "无 RemoteInput", fail.optString("reason", ""));
        check("RECEIPT_NO_TEXT", !fail.has("text"));

        // 超长回复被截断到协议上限
        StringBuilder big = new StringBuilder();
        for (int i = 0; i < 2000; i++) {
            big.append('a');
        }
        JSONObject cut = NotificationReply.buildReceipt("n9", true, big.toString(), null);
        eq("RECEIPT_TRUNCATE", NotificationReply.MAX_REPLY_TEXT,
                cut.optString("text", "").length());

        NotificationReply.clear();
        eq("CLEARED", 0, NotificationReply.size());

        System.out.println("===== NotificationReply " + checks + " checks passed =====");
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
