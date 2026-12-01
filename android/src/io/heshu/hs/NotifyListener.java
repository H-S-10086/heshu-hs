package io.heshu.hs;

import android.app.Notification;
import android.app.RemoteInput;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 通知转发 + RemoteInput 回复（3.x）。
 *
 * 用户授予「通知使用权」后，本服务接收所有应用的通知：
 *   · 过滤自己的通知、常驻通知、媒体通知、分组汇总、验证码类通知；
 *   · 只保留最近 30 条 {@link StatusBarNotification} 在内存里，供 RemoteInput 回填使用；
 *   · 同时把 应用名/标题/正文/notificationId 通过 WS 发给电脑；
 *   · PC 发来 {@code notification_reply} 时，{@link NotificationReply.Gateway} 回调到这里，
 *     用通知 Action 自带的 RemoteInput 填文本并触发 PendingIntent；
 *     没有 RemoteInput（或 PendingIntent 不可变）时返回 false，由 LinkService 回退为复制文本。
 *
 * 注意：本服务本身不需要 POST_NOTIFICATIONS 权限就能"读取"通知，
 * 但回执提示与界面提醒仍依赖该运行时权限（MainActivity 里申请）。
 */
public class NotifyListener extends NotificationListenerService {

    /** 进程内保留的可回复通知上限 */
    private static final int MAX_LIVE = 30;

    /** notificationId -> StatusBarNotification（仅内存，进程结束即失效） */
    private static final LinkedHashMap<String, StatusBarNotification> LIVE =
            new LinkedHashMap<String, StatusBarNotification>();

    private static volatile Context appContext;

    /** 包名 -> 应用名 缓存，避免每条通知都查一次 PackageManager */
    private final Map<String, String> appNameCache = new HashMap<>();

    @Override
    public void onCreate() {
        super.onCreate();
        appContext = getApplicationContext();
        NotificationReply.setGateway(new NotificationReply.Gateway() {
            @Override
            public boolean reply(String notificationId, String text) {
                return deliverReply(notificationId, text);
            }
        });
    }

    @Override
    public void onDestroy() {
        NotificationReply.setGateway(null);
        super.onDestroy();
    }

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        try {
            if (sbn == null) {
                return;
            }
            // 双重闸门：功能开关 + 隐私同意（默认关）
            if (!Prefs.isNotifyOn(this)
                    || !PrivacyConsent.isGranted(this, PrivacyConsent.NOTIFICATIONS)) {
                return;
            }
            Notification n = sbn.getNotification();
            if (n == null) {
                return;
            }
            String pkg = sbn.getPackageName();
            if (pkg == null || pkg.isEmpty() || getPackageName().equals(pkg)) {
                return;
            }
            // 分组汇总会把它包含的子通知再重复一次，直接丢弃
            if ((n.flags & Notification.FLAG_GROUP_SUMMARY) != 0) {
                return;
            }
            // 常驻通知（下载进度、音乐播放器等）没转发价值
            if ((n.flags & Notification.FLAG_ONGOING_EVENT) != 0) {
                return;
            }
            // 媒体通知：系统用 CATEGORY_TRANSPORT 或 extras 里的 mediaSession 标记
            if (Notification.CATEGORY_TRANSPORT.equals(n.category)) {
                return;
            }
            Bundle extras = n.extras;
            if (extras == null) {
                return;
            }
            if (extras.containsKey("android.mediaSession")) {
                return;
            }

            String title = charSeq(extras.getCharSequence(Notification.EXTRA_TITLE));
            String text = charSeq(extras.getCharSequence(Notification.EXTRA_TEXT));
            if (text.isEmpty()) {
                CharSequence[] lines =
                        extras.getCharSequenceArray(Notification.EXTRA_TEXT_LINES);
                if (lines != null && lines.length > 0) {
                    text = charSeq(lines[0]);
                }
            }
            if (title.isEmpty() && text.isEmpty()) {
                return;
            }
            if (looksSensitive(title, text)) {
                return;
            }

            String id = notificationId(sbn);
            if (id.isEmpty()) {
                return;
            }
            boolean replyable = hasRemoteInput(n);
            rememberLive(id, sbn);
            NotificationReply.remember(id, appName(pkg), title, text,
                    System.currentTimeMillis(), replyable);
            LinkService.sendNotificationEvent(appName(pkg), title, text, id);
        } catch (Exception ignored) {
            // 任何异常都不能让监听服务崩溃，否则会被系统停用
        }
    }

    @Override
    public void onNotificationRemoved(StatusBarNotification sbn) {
        try {
            if (sbn == null) {
                return;
            }
            String id = notificationId(sbn);
            synchronized (LIVE) {
                LIVE.remove(id);
            }
        } catch (Exception ignored) {
        }
    }

    /** 隐私撤回时清空进程内缓存 */
    public static void forgetAll() {
        synchronized (LIVE) {
            LIVE.clear();
        }
    }

    /** 通知的稳定 ID：优先用系统 key，缺失时用 包名:通知ID */
    public static String notificationId(StatusBarNotification sbn) {
        try {
            String key = sbn.getKey();
            if (key != null && !key.isEmpty()) {
                return key.length() > NotificationReply.MAX_ID
                        ? key.substring(0, NotificationReply.MAX_ID) : key;
            }
            return sbn.getPackageName() + ":" + sbn.getId();
        } catch (Exception e) {
            return "";
        }
    }

    /** 通知是否带可回复的 RemoteInput（快捷回复按钮） */
    public static boolean hasRemoteInput(Notification n) {
        if (n == null || n.actions == null) {
            return false;
        }
        for (Notification.Action action : n.actions) {
            if (action == null) {
                continue;
            }
            try {
                RemoteInput[] inputs = action.getRemoteInputs();
                if (inputs != null && inputs.length > 0) {
                    return true;
                }
            } catch (Exception ignored) {
            }
        }
        return false;
    }

    /**
     * 用通知自带的 Action + RemoteInput 回填文本。
     * 返回 false 表示没有可用通道（由调用方回退为复制文本）。
     */
    static boolean deliverReply(String id, String text) {
        StatusBarNotification sbn;
        synchronized (LIVE) {
            sbn = LIVE.get(id);
        }
        Context ctx = appContext;
        if (sbn == null || ctx == null) {
            return false;
        }
        Notification n = sbn.getNotification();
        if (n == null || n.actions == null) {
            return false;
        }
        for (Notification.Action action : n.actions) {
            if (action == null) {
                continue;
            }
            RemoteInput[] inputs;
            try {
                inputs = action.getRemoteInputs();
            } catch (Exception e) {
                continue;
            }
            if (inputs == null || inputs.length == 0) {
                continue;
            }
            Intent intent = new Intent();
            Bundle results = new Bundle();
            for (RemoteInput input : inputs) {
                if (input != null && input.getResultKey() != null) {
                    results.putCharSequence(input.getResultKey(), text);
                }
            }
            RemoteInput.addResultsToIntent(inputs, intent, results);
            try {
                // 目标通知的 PendingIntent 必须是 mutable（Android 12+ 由发送方声明）；
                // 若被系统拒绝会抛异常，这里直接尝试下一个 Action。
                action.actionIntent.send(ctx, 0, intent);
                return true;
            } catch (Exception ignored) {
            }
        }
        return false;
    }

    private static void rememberLive(String id, StatusBarNotification sbn) {
        synchronized (LIVE) {
            LIVE.remove(id);
            LIVE.put(id, sbn);
            Iterator<String> it = LIVE.keySet().iterator();
            while (LIVE.size() > MAX_LIVE && it.hasNext()) {
                it.next();
                it.remove();
            }
        }
    }

    private static String charSeq(CharSequence cs) {
        return cs == null ? "" : cs.toString();
    }

    /** 验证码/OTP/2FA 通知：带关键词且含 4-8 位纯数字，默认不转发。 */
    private static boolean looksSensitive(String title, String text) {
        String s = (title + " " + text).toLowerCase();
        boolean keyword = s.contains("验证码") || s.contains("校验码")
                || s.contains("动态码") || s.contains("verification code")
                || s.contains("one-time code") || s.contains("security code")
                || s.contains("otp") || s.contains("2fa") || s.contains("code");
        if (!keyword) {
            return false;
        }
        return s.matches(".*\\b\\d{4,8}\\b.*");
    }

    /** 包名映射成用户看得懂的应用名 */
    private String appName(String pkg) {
        String cached = appNameCache.get(pkg);
        if (cached != null) {
            return cached;
        }
        String name = pkg;
        try {
            PackageManager pm = getPackageManager();
            ApplicationInfo info = pm.getApplicationInfo(pkg, 0);
            CharSequence label = pm.getApplicationLabel(info);
            if (label != null && label.length() > 0) {
                name = label.toString();
            }
        } catch (Exception ignored) {
        }
        appNameCache.put(pkg, name);
        return name;
    }
}
