package io.heshu.hs;

import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.BatteryManager;
import android.os.Build;

/** 电量与网络类型：供 UDP ANNOUNCE 与心跳携带，电脑端设备列表直接展示。 */
public final class DeviceInfo {
    private DeviceInfo() {}

    /** @return [百分比(0-100，未知为 -1), 是否充电(0/1)] */
    public static int[] battery(Context c) {
        try {
            IntentFilter f = new IntentFilter(Intent.ACTION_BATTERY_CHANGED);
            Intent i;
            if (Build.VERSION.SDK_INT >= 33) {
                i = c.registerReceiver(null, f, Context.RECEIVER_NOT_EXPORTED);
            } else {
                i = c.registerReceiver(null, f);
            }
            if (i == null) return new int[]{-1, 0};
            int level = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = i.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
            int status = i.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
            int pct = (level >= 0 && scale > 0) ? (level * 100 / scale) : -1;
            boolean charging = status == BatteryManager.BATTERY_STATUS_CHARGING
                    || status == BatteryManager.BATTERY_STATUS_FULL;
            return new int[]{pct, charging ? 1 : 0};
        } catch (Exception e) {
            return new int[]{-1, 0};
        }
    }

    public static String netType(Context c) {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    c.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return "";
            Network n = cm.getActiveNetwork();
            if (n == null) return "offline";
            NetworkCapabilities nc = cm.getNetworkCapabilities(n);
            if (nc == null) return "";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return "Wi-Fi";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) return "以太网";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) return "移动数据";
            if (nc.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return "VPN";
            return "其它";
        } catch (Exception e) {
            return "";
        }
    }
}