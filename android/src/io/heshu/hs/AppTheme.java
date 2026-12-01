package io.heshu.hs;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.graphics.drawable.ColorDrawable;
import android.os.Build;
import android.view.Window;

/**
 * 主题（深色 / 浅色 / 跟随系统）。
 *
 * 所有界面颜色都从这里取，避免 MainActivity 里散落硬编码色值导致深色模式半黑半白。
 * 主题切换后调用 {@link #applyActivity(Activity)} + Activity.recreate() 即可整体生效。
 *
 * 只用 android.jar 里的 Material 主题，不引入 AppCompat / Material Components。
 */
public final class AppTheme {

    public static final int MODE_SYSTEM = 0;
    public static final int MODE_LIGHT = 1;
    public static final int MODE_DARK = 2;

    private static final String FILE = "hs_ui";
    private static final String KEY_MODE = "theme_mode";

    private AppTheme() {
    }

    private static SharedPreferences sp(Context c) {
        return c.getApplicationContext().getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    public static int getMode(Context c) {
        if (c == null) {
            return MODE_SYSTEM;
        }
        int mode;
        try {
            mode = sp(c).getInt(KEY_MODE, MODE_SYSTEM);
        } catch (Exception e) {
            mode = MODE_SYSTEM;
        }
        return (mode == MODE_LIGHT || mode == MODE_DARK) ? mode : MODE_SYSTEM;
    }

    public static void setMode(Context c, int mode) {
        if (c == null) {
            return;
        }
        int v = (mode == MODE_LIGHT || mode == MODE_DARK) ? mode : MODE_SYSTEM;
        try {
            sp(c).edit().putInt(KEY_MODE, v).apply();
        } catch (Exception ignored) {
        }
    }

    /** 设置区按钮：浅色 -> 深色 -> 跟随系统 三态循环 */
    public static int nextMode(int mode) {
        if (mode == MODE_LIGHT) {
            return MODE_DARK;
        }
        if (mode == MODE_DARK) {
            return MODE_SYSTEM;
        }
        return MODE_LIGHT;
    }

    public static String modeLabel(Context c, int mode) {
        if (mode == MODE_LIGHT) {
            return "浅色";
        }
        if (mode == MODE_DARK) {
            return "深色";
        }
        return "跟随系统";
    }

    public static boolean isDark(Context c) {
        int mode = getMode(c);
        if (mode == MODE_DARK) {
            return true;
        }
        if (mode == MODE_LIGHT) {
            return false;
        }
        try {
            int flags = c.getResources().getConfiguration().uiMode
                    & Configuration.UI_MODE_NIGHT_MASK;
            return flags == Configuration.UI_MODE_NIGHT_YES;
        } catch (Exception e) {
            return false;
        }
    }

    /** Activity 基础主题（无系统标题栏，把顶部空间留给内容） */
    public static int themeRes(Context c) {
        return isDark(c) ? android.R.style.Theme_Material_NoActionBar
                : android.R.style.Theme_Material_Light_NoActionBar;
    }

    /** 对话框主题（AlertDialog.Builder 两参构造） */
    public static int dialogThemeRes(Context c) {
        return isDark(c) ? android.R.style.Theme_Material_Dialog_Alert
                : android.R.style.Theme_Material_Light_Dialog_Alert;
    }

    /** 统一对话框入口：MainActivity 里所有弹窗都用它，保证深色下文字可读 */
    public static AlertDialog.Builder builder(Context c) {
        return new AlertDialog.Builder(c, dialogThemeRes(c));
    }

    /** 设置窗口背景 / 状态栏 / 导航栏颜色；必须在 setContentView 之后调用 */
    public static void applyActivity(Activity a) {
        if (a == null) {
            return;
        }
        boolean dark = isDark(a);
        try {
            Window w = a.getWindow();
            w.setBackgroundDrawable(new ColorDrawable(bg(a)));
            if (Build.VERSION.SDK_INT >= 21) {
                w.setStatusBarColor(dark ? 0xFF0A0A0A : 0xFFE8EEF5);
                w.setNavigationBarColor(dark ? 0xFF0A0A0A : 0xFFF0F4F8);
            }
        } catch (Exception ignored) {
        }
    }

    // ==================== 颜色 ====================

    public static int bg(Context c) {
        return isDark(c) ? 0xFF121212 : 0xFFF0F4F8;
    }

    public static int card(Context c) {
        return isDark(c) ? 0xFF1E1E1E : 0xFFFFFFFF;
    }

    public static int text(Context c) {
        return isDark(c) ? 0xFFE6E6E6 : 0xFF262626;
    }

    public static int sub(Context c) {
        return isDark(c) ? 0xFF9E9E9E : 0xFF8C8C8C;
    }

    public static int accent(Context c) {
        return isDark(c) ? 0xFF40A9FF : 0xFF1890FF;
    }

    public static int ok(Context c) {
        return isDark(c) ? 0xFF73D13D : 0xFF52C41A;
    }

    public static int warn(Context c) {
        return isDark(c) ? 0xFFFAAD14 : 0xFFFA8C16;
    }

    public static int err(Context c) {
        return isDark(c) ? 0xFFFF7875 : 0xFFF5222D;
    }

    public static int divider(Context c) {
        return isDark(c) ? 0xFF3A3A3A : 0xFFDDDDDD;
    }

    /** 会话区 / 输入框底色 */
    public static int inputBg(Context c) {
        return isDark(c) ? 0xFF181818 : 0xFFF5F7FA;
    }

    /** 日志区底色 */
    public static int logBg(Context c) {
        return isDark(c) ? 0xFF161616 : 0xFFF7F9FC;
    }

    /** 自己发的消息气泡 */
    public static int bubbleMine(Context c) {
        return isDark(c) ? 0xFF1B3A5C : 0xFFD6E9FF;
    }

    /** 对方消息气泡 */
    public static int bubbleOther(Context c) {
        return isDark(c) ? 0xFF242424 : 0xFFFFFFFF;
    }

    /** 小号文字按钮底色 */
    public static int smallBtnBg(Context c) {
        return isDark(c) ? 0xFF17334D : 0xFFE6F7FF;
    }

    /** 强调色底上的文字（提示条） */
    public static int onAccent(Context c) {
        return 0xFFFFFFFF;
    }
}
