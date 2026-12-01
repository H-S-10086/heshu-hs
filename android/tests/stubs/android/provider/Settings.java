package android.provider;

import android.content.ContentResolver;

/** JVM 单测用的 Settings 替身：只实现 ANDROID_ID 读取。 */
public final class Settings {

    private Settings() {
    }

    public static final class Secure {

        public static final String ANDROID_ID = "android_id";

        private Secure() {
        }

        public static String getString(ContentResolver resolver, String name) {
            return ANDROID_ID.equals(name) ? "stub-android-id" : null;
        }
    }
}
