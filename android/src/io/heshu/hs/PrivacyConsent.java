package io.heshu.hs;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

/**
 * 隐私同意（剪贴板 / 通知 / 麦克风）。
 *
 * 规则（与 PRIVACY.md 一致）：
 *   · 三项**默认全部关闭**，首启弹窗逐项勾选，用户可以只开其中一项；
 *   · 授予状态存本机 SharedPreferences（`hs_privacy`），不上传、不参与 hs_config；
 *   · 撤回后立刻停止采集并清空本地缓存（剪贴板历史 / 通知记录），
 *     同时把 capability_update 同步给电脑，让 PC 端同步收手；
 *   · 采集点（ClipboardWatcher / NotifyListener / MicSender）必须先问本类。
 */
public final class PrivacyConsent {

    public static final String CLIPBOARD = "clipboard";
    public static final String NOTIFICATIONS = "notifications";
    public static final String MIC = "mic";

    private static final String FILE = "hs_privacy";
    private static final String KEY_PREFIX = "consent_";
    private static final String KEY_ASKED = "asked_v1";

    private PrivacyConsent() {
    }

    public static String[] all() {
        return new String[]{CLIPBOARD, NOTIFICATIONS, MIC};
    }

    public static String label(String capability) {
        if (CLIPBOARD.equals(capability)) {
            return "剪贴板同步";
        }
        if (NOTIFICATIONS.equals(capability)) {
            return "通知转发与回复";
        }
        if (MIC.equals(capability)) {
            return "手机麦克风";
        }
        return capability == null ? "" : capability;
    }

    private static SharedPreferences sp(Context c) {
        return c.getApplicationContext().getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    /** 默认 false：没有明确同意就不采集 */
    public static boolean isGranted(Context c, String capability) {
        if (c == null || capability == null) {
            return false;
        }
        try {
            return sp(c).getBoolean(KEY_PREFIX + capability, false);
        } catch (Exception e) {
            return false;
        }
    }

    public static boolean anyGranted(Context c) {
        for (String cap : all()) {
            if (isGranted(c, cap)) {
                return true;
            }
        }
        return false;
    }

    /** 授权 / 撤回；撤回时同步停采集 + 清缓存 */
    public static void setGranted(Context c, String capability, boolean granted) {
        if (c == null || capability == null) {
            return;
        }
        try {
            sp(c).edit().putBoolean(KEY_PREFIX + capability, granted).apply();
        } catch (Exception ignored) {
        }
        if (CLIPBOARD.equals(capability)) {
            Prefs.setClipboardOn(c, granted);
            if (!granted) {
                try {
                    ClipboardHistory.get(c).clear(false);
                } catch (Exception ignored) {
                }
            }
        } else if (NOTIFICATIONS.equals(capability)) {
            Prefs.setNotifyOn(c, granted);
            if (!granted) {
                try {
                    NotificationReply.clear();
                    NotifyListener.forgetAll();
                } catch (Exception ignored) {
                }
            }
        } else if (MIC.equals(capability)) {
            if (!granted) {
                try {
                    LinkService.stopMicStream();
                } catch (Exception ignored) {
                }
            }
        }
    }

    /** 撤回全部：用于"清除我的数据"入口 */
    public static void revokeAll(Context c) {
        for (String cap : all()) {
            setGranted(c, cap, false);
        }
    }

    /** 供 device_hello.permissions / capability_update.permissions 使用 */
    public static JSONObject permissions(Context c) {
        JSONObject o = new JSONObject();
        try {
            o.put(CLIPBOARD, isGranted(c, CLIPBOARD));
            o.put(NOTIFICATIONS, isGranted(c, NOTIFICATIONS));
            o.put(MIC, isGranted(c, MIC));
        } catch (Exception ignored) {
        }
        return o;
    }

    /** 首启是否还需要弹同意框 */
    public static boolean firstRunPending(Context c) {
        if (c == null) {
            return false;
        }
        try {
            return !sp(c).getBoolean(KEY_ASKED, false);
        } catch (Exception e) {
            return false;
        }
    }

    public static void markAsked(Context c) {
        if (c == null) {
            return;
        }
        try {
            sp(c).edit().putBoolean(KEY_ASKED, true).apply();
        } catch (Exception ignored) {
        }
    }
}
