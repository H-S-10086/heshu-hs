package android.content;

/**
 * JVM 单测用的 android.content.Context 最小替身。
 * 只提供 DeviceIdentity / ClipboardHistory / TrustStore 需要的少数方法。
 */
public class Context {

    public static final int MODE_PRIVATE = 0;

    public Context getApplicationContext() {
        return this;
    }

    public String getPackageName() {
        return "io.heshu.hs";
    }

    public SharedPreferences getSharedPreferences(String name, int mode) {
        return new SharedPreferences();
    }

    public ContentResolver getContentResolver() {
        return new ContentResolver();
    }
}
