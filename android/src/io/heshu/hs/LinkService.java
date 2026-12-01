package io.heshu.hs;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothSocket;
import android.content.BroadcastReceiver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.provider.MediaStore;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Base64;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.UUID;

/**
 * 前台服务：维持与电脑的 WebSocket 长连接，并承担消息中转。
 *
 *   · 常驻通知栏（Android 8+ 需要 NotificationChannel），并显示当前连接状态
 *   · 断线自动重连，退避 2s / 4s / 8s / 16s / 30s（封顶）
 *   · 20 秒一次心跳；连续 2 个心跳周期收不到任何数据就主动断开重连（防假连接）
 *   · 网络恢复 / 切换时立即重连，不等退避计时
 *   · 与 Activity 的通信走应用内广播（AppLog + ACTION_STATE）
 *   · 收到电脑剪贴板 -> 写入手机剪贴板（ClipboardWatcher.applyRemote 负责防回环）
 *   · 麦克风：把 AudioRecord 采到的 PCM 以二进制帧转发给电脑
 */
public class LinkService extends Service {

    public static final String ACTION_STATE = "io.heshu.hs.action.STATE";
    public static final String EXTRA_NEED_PAIR = "needPair";
    /** 电脑端主动踢下线 */
    public static final String EXTRA_KICKED = "kicked";
    public static final String EXTRA_KICK_MSG = "kickMsg";

    /** 实时推来的文字（电脑或其它手机） */
    public static final String ACTION_TEXT = "io.heshu.hs.action.TEXT";
    public static final String EXTRA_TEXT = "text";
    public static final String EXTRA_TEXT_TIME = "textTime";
    public static final String EXTRA_TEXT_FROM = "textFrom";
    /** 发送方设备名 */
    public static final String EXTRA_TEXT_DEVICE = "textDevice";

    /** 电脑/其它手机发来文件（文件已在共享目录，界面收到后立即刷新） */
    public static final String ACTION_FILE = "io.heshu.hs.action.FILE";
    public static final String EXTRA_FILE_NAME = "fileName";
    public static final String EXTRA_FILE_SIZE = "fileSize";
    /** 发送方设备名 */
    public static final String EXTRA_FILE_DEVICE = "fileDevice";

    /** 能力变化（capability_update），界面据此提示并关闭对应功能 */
    public static final String ACTION_CAPS = "io.heshu.hs.action.CAPS";
    public static final String EXTRA_DENIED = "denied";

    /** 电脑端请求开/关手机麦克风 */
    public static final String ACTION_MIC_COMMAND = "io.heshu.hs.action.MIC_COMMAND";
    public static final String EXTRA_MIC_ACTION = "micAction";

    /** 剪贴板历史发生变化（并入 / 置顶 / 清空），界面刷新用 */
    public static final String ACTION_HISTORY = "io.heshu.hs.action.HISTORY";

    /** 连接状态：供界面用不同颜色展示 */
    public static final int STATE_IDLE = 0;          // 未连接
    public static final int STATE_CONNECTING = 1;    // 连接中…
    public static final int STATE_CONNECTED = 2;     // 已连接
    public static final int STATE_RECONNECTING = 3;  // 重连中(第N次, 倒计时)

    private static final String CHANNEL_ID = "cmlink_service";
    private static final int NOTIF_ID = 1001;

    /** 心跳间隔 20 秒；超过 2 个周期没收到任何数据判定为假连接 */
    private static final long HEARTBEAT_INTERVAL = 20000;
    private static final long HEARTBEAT_TIMEOUT = 42000;

    /** 与 PC 端 bt_link.py 完全一致的蓝牙 SPP 服务 UUID */
    private static final UUID BT_SERVICE_UUID = UUID.fromString(
            "7d8f3a2e-6b1c-4f5a-9e0d-2c4b6a8f1e37");

    /** 供 Activity / 通知监听模块查询与发送消息 */
    private static volatile LinkService sInstance;
    private static volatile boolean sConnected = false;
    /** 当前在线连接是否走蓝牙（而不是 Wi-Fi） */
    private static volatile boolean sBtTransport = false;
    private static volatile String sServerName = "";
    private static volatile int sState = STATE_IDLE;
    private static volatile int sReconnectAttempt = 0;
    private static volatile int sReconnectRemain = 0;
    private static volatile String sLastError = "";

    /** 麦克风状态（界面 / MicSender 共享） */
    private static volatile boolean sMicActive = false;
    private static volatile boolean sMicAckPending = false;
    private static volatile boolean sMicAckOk = false;
    /** 电脑端已回 pending：正在等用户点「允许」，继续等最终结果 */
    private static volatile boolean sMicWaitDecision = false;
    /** 电脑端明确拒绝（非 pending），本轮不再重试，避免反复弹确认框 */
    private static volatile boolean sMicDenied = false;
    private static volatile String sMicMessage = "";
    private static volatile long sMicBytes = 0;

    /**
     * 3.x 能力：PC 下发 capability_update 的 denied 列表。
     * 被拒的能力，手机侧必须真的停掉，不能只在 UI 上灰一下。
     */
    private static volatile boolean sDenyClipboard = false;
    private static volatile boolean sDenyMic = false;
    private static volatile String sDeniedText = "";

    private volatile boolean running = false;
    private volatile boolean authFailed = false;
    private volatile WsClient client;
    private Thread worker;
    private volatile Thread heartbeat;
    private volatile boolean heartbeatRun = false;

    /** 最近一次收到任何服务端数据的时间（心跳判断假连接用） */
    private volatile long lastRecv = 0;

    private final Object backoffLock = new Object();
    private volatile boolean backoffWake = false;
    private ConnectivityManager.NetworkCallback netCallback;
    private String lastNotifText = "";

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    /** 当前 FGS 是否含 microphone 类型，避免无谓的 stop/startForeground */
    private volatile boolean fgsMicType = false;

    /** 连接级息屏保活：CPU 与 Wi-Fi 都要锁住，否则锁屏后 Doze 会断网 */
    private PowerManager.WakeLock connWakeLock;
    private WifiManager.WifiLock wifiLock;

    // ==================== 静态入口 ====================

    public static boolean isRunning() {
        return sInstance != null;
    }

    public static boolean isConnected() {
        return sConnected;
    }

    /** 当前连接是否走蓝牙应急通道 */
    public static boolean isBluetooth() {
        return sConnected && sBtTransport;
    }

    public static String getServerName() {
        return sServerName;
    }

    public static int getState() {
        return sState;
    }

    public static int getReconnectAttempt() {
        return sReconnectAttempt;
    }

    public static int getReconnectRemainSec() {
        return sReconnectRemain;
    }

    public static String getLastError() {
        return sLastError;
    }

    public static boolean isMicActive() {
        return sMicActive;
    }

    public static String getMicMessage() {
        return sMicMessage;
    }

    public static long getMicBytes() {
        return sMicBytes;
    }

    /** 剪贴板是否可用：隐私同意 + PC 未拒绝 */
    public static boolean canUseClipboard(Context c) {
        return c != null
                && PrivacyConsent.isGranted(c, PrivacyConsent.CLIPBOARD)
                && !sDenyClipboard;
    }

    /** 麦克风是否可用：隐私同意 + PC 未拒绝 */
    public static boolean canUseMic(Context c) {
        return c != null
                && PrivacyConsent.isGranted(c, PrivacyConsent.MIC)
                && !sDenyMic;
    }

    /** 给界面看的一句话说明（空串表示没有限制） */
    public static String getCapabilityNotice() {
        return sDeniedText;
    }

    public static void start(Context context) {
        Intent i = new Intent(context, LinkService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(i);
            } else {
                context.startService(i);
            }
        } catch (Exception e) {
            AppLog.add("启动服务失败：" + e.getMessage());
        }
    }

    public static void stop(Context context) {
        try {
            context.stopService(new Intent(context, LinkService.class));
        } catch (Exception ignored) {
        }
    }

    /** 立即打断当前连接，让连接循环重新读取 Prefs（Wi-Fi ↔ 蓝牙切换用） */
    public static void reconnectNow() {
        LinkService s = sInstance;
        if (s == null) {
            return;
        }
        WsClient c = s.client;
        if (c != null) {
            c.close();
        }
        s.wakeBackoff();
    }

    /**
     * 主动退出前先发 {"type":"bye"}，电脑会立刻把本机从「已连接设备」里移除。
     * 只在连接仍可用时发送，失败无所谓。
     */
    public static void sendBye() {
        LinkService s = sInstance;
        if (s == null) {
            return;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed()) {
            return;
        }
        try {
            if (c.send("{\"type\":\"bye\"}")) {
                AppLog.add("→ 已发送 bye");
            }
        } catch (Exception ignored) {
        }
    }

    /** 手机剪贴板变化时调用（隐私同意 + 连接可用时才会真正发送） */
    public static void sendClipboard(String text) {
        LinkService s = sInstance;
        if (s == null || text == null || text.isEmpty()) {
            return;
        }
        if (!canUseClipboard(s)) {
            return;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected) {
            return;
        }
        s.recordHistory(text, "phone");
        try {
            JSONObject o = new JSONObject();
            o.put("type", "clipboard");
            o.put("text", text);
            o.put("from", "phone");
            o.put("device", Prefs.getDeviceName(s));
            o.put("ts", System.currentTimeMillis());
            if (c.send(o.toString())) {
                AppLog.add("→ 剪贴板：" + AppLog.preview(text));
            }
        } catch (Exception ignored) {
        }
    }

    /** 写入本地剪贴板历史并通知界面刷新（只在隐私同意时由调用方触发） */
    private void recordHistory(String text, String direction) {
        try {
            ClipboardHistory.get(this).add(text, direction, Prefs.getDeviceName(this));
            broadcastHistory();
        } catch (Exception ignored) {
        }
    }

    /** 请求 PC 同步剪贴板历史（连接建立后 / 用户手动刷新时） */
    public static void requestClipboardHistory(int limit) {
        LinkService s = sInstance;
        if (s == null || !sConnected) {
            return;
        }
        if (!canUseClipboard(s)) {
            return;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed()) {
            return;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("type", "clipboard_history");
            o.put("items", ClipboardHistory.get(s).exportJson(limit));
            o.put("limit", limit);
            o.put("since", 0);
            o.put("ts", System.currentTimeMillis());
            c.send(o.toString());
        } catch (Exception ignored) {
        }
    }

    /** 隐私同意变化后上报 capability_update（PC 端据此更新信任库里的权限快照） */
    public static void pushPermissions(Context c) {
        LinkService s = sInstance;
        if (s == null || c == null || !sConnected) {
            return;
        }
        WsClient cl = s.client;
        if (cl == null || cl.isClosed()) {
            return;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("type", "capability_update");
            o.put("deviceId", DeviceIdentity.get(c));
            o.put("permissions", PrivacyConsent.permissions(c));
            o.put("ts", System.currentTimeMillis());
            cl.send(o.toString());
        } catch (Exception ignored) {
        }
    }

    /** 置顶/取消置顶：先改本地，再通知 PC 合并 */
    public static void pinClipboard(String itemId, boolean pinned) {
        LinkService s = sInstance;
        if (s == null || itemId == null || itemId.isEmpty()) {
            return;
        }
        try {
            ClipboardHistory.get(s).pin(itemId, pinned);
            s.broadcastHistory();
        } catch (Exception ignored) {
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected) {
            return;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("type", "clipboard_pin");
            o.put("id", itemId);
            o.put("pinned", pinned);
            c.send(o.toString());
        } catch (Exception ignored) {
        }
    }

    /**
     * 「文字互传」：通过 WebSocket 发送一条文字。
     * 返回 false 表示当前没有可用连接（调用方应回退到 HTTP /api/text）。
     */
    public static boolean sendText(String text) {
        LinkService s = sInstance;
        if (s == null || text == null || text.isEmpty()) {
            return false;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected) {
            return false;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("type", "text");
            o.put("text", text);
            o.put("ts", System.currentTimeMillis());
            if (!c.send(o.toString())) {
                return false;
            }
            AppLog.add("→ 文字：" + AppLog.preview(text));
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 通过蓝牙应急通道发送小文件（≤2 MB）。
     * 数据走同一条 WebSocket 文本帧，base64 编码后由电脑端落盘。
     */
    public static boolean sendBtFile(String name, byte[] data) {
        LinkService s = sInstance;
        if (s == null || name == null || data == null || data.length == 0) {
            return false;
        }
        if (data.length > 2 * 1024 * 1024) {
            return false;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected || !sBtTransport) {
            return false;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("type", "bt_file");
            o.put("name", name);
            o.put("size", data.length);
            o.put("data", Base64.encodeToString(data, Base64.NO_WRAP));
            o.put("ts", System.currentTimeMillis());
            if (c.send(o.toString())) {
                AppLog.add("→ 蓝牙文件：" + name + "（" + data.length + " 字节）");
                return true;
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    /** 通知监听模块调用；notificationId 供 PC 回 notification_reply 时定位 */
    public static void sendNotificationEvent(String app, String title, String text,
                                             String notificationId) {
        LinkService s = sInstance;
        if (s == null) {
            return;
        }
        if (!PrivacyConsent.isGranted(s, PrivacyConsent.NOTIFICATIONS)) {
            return;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected) {
            return;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("type", "notification");
            o.put("app", app == null ? "" : app);
            o.put("title", title == null ? "" : title);
            o.put("text", text == null ? "" : text);
            if (notificationId != null && !notificationId.isEmpty()) {
                o.put("notificationId", notificationId);
            }
            o.put("device", Prefs.getDeviceName(s));
            o.put("ts", System.currentTimeMillis());
            if (c.send(o.toString())) {
                AppLog.add("→ 通知：" + app + " / " + AppLog.preview(title + " " + text));
            }
        } catch (Exception ignored) {
        }
    }

    // ==================== 麦克风 ====================

    /** 发送 mic_start，返回 false 表示当前连接不可用或麦克风被禁用 */
    public static boolean startMicStream(int rate, int channels, int bits) {
        LinkService s = sInstance;
        if (s == null) {
            return false;
        }
        if (!canUseMic(s)) {
            sMicMessage = "麦克风未授权，或已被电脑端禁用";
            AppLog.add("麦克风不可用：" + sMicMessage);
            return false;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected) {
            return false;
        }
        sMicAckPending = true;
        sMicAckOk = false;
        sMicWaitDecision = true;
        sMicDenied = false;
        sMicMessage = "";
        sMicBytes = 0;
        try {
            JSONObject o = new JSONObject();
            o.put("type", "mic_start");
            o.put("rate", rate);
            o.put("channels", channels);
            o.put("bits", bits);
            return c.send(o.toString());
        } catch (Exception e) {
            sMicAckPending = false;
            return false;
        }
    }

    /** 等待电脑端回 mic_ack；电脑回 pending=true 时继续等用户确认的最终结果 */
    public static boolean awaitMicAck(long timeoutMs) {
        long end = System.currentTimeMillis() + timeoutMs;
        while (System.currentTimeMillis() < end) {
            if (!sMicWaitDecision) {
                return sMicAckOk;
            }
            try {
                Thread.sleep(50);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                sMicWaitDecision = false;
                sMicAckPending = false;
                return false;
            }
        }
        sMicWaitDecision = false;
        sMicAckPending = false;
        return false;
    }

    /** 电脑端是否已明确拒绝本轮麦克风请求 */
    public static boolean micDeniedByPc() {
        return sMicDenied;
    }

    /** 发送 mic_stop */
    public static void stopMicStream() {
        LinkService s = sInstance;
        if (s == null) {
            return;
        }
        WsClient c = s.client;
        if (c != null && !c.isClosed() && c.send("{\"type\":\"mic_stop\"}")) {
            AppLog.add("→ 已发送 mic_stop");
        }
        sMicActive = false;
    }

    /** 发送一段 PCM 数据；失败返回 false（调用方据此结束录音） */
    public static boolean sendMicBinary(byte[] pcm) {
        LinkService s = sInstance;
        if (s == null || pcm == null || pcm.length == 0) {
            return false;
        }
        WsClient c = s.client;
        if (c == null || c.isClosed() || !sConnected) {
            return false;
        }
        if (!c.sendBinary(pcm)) {
            return false;
        }
        sMicBytes += pcm.length;
        return true;
    }

    // ==================== 生命周期 ====================

    /**
     * 连接级息屏保活。
     *
     * 前台服务只能防止进程被回收，不能阻止 CPU 休眠和 Wi-Fi 省电；
     * 锁屏后 Doze 会暂停网络，导致 WebSocket 心跳超时、整机断连。
     * 这里在服务运行期间持有 PARTIAL_WAKE_LOCK + WIFI_MODE_FULL_HIGH_PERF，
     * 代价是耗电增加，但换来锁屏后的持续连接与麦克风。
     */
    private void acquireConnectionLocks() {
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null) {
                if (connWakeLock == null) {
                    connWakeLock = pm.newWakeLock(
                            PowerManager.PARTIAL_WAKE_LOCK, "cmlink:conn");
                    connWakeLock.setReferenceCounted(false);
                }
                if (!connWakeLock.isHeld()) {
                    connWakeLock.acquire();
                }
            }
            WifiManager wm = (WifiManager) getApplicationContext()
                    .getSystemService(WIFI_SERVICE);
            if (wm != null) {
                if (wifiLock == null) {
                    wifiLock = wm.createWifiLock(
                            WifiManager.WIFI_MODE_FULL_HIGH_PERF, "cmlink:wifi");
                    wifiLock.setReferenceCounted(false);
                }
                if (!wifiLock.isHeld()) {
                    wifiLock.acquire();
                }
            }
            AppLog.add("已启用息屏保活（CPU + Wi-Fi 唤醒锁）");
        } catch (Exception e) {
            AppLog.add("息屏保活启用失败：" + e.getMessage());
        }
    }

    private void releaseConnectionLocks() {
        try {
            if (connWakeLock != null && connWakeLock.isHeld()) {
                connWakeLock.release();
            }
        } catch (Exception ignored) {
        }
        connWakeLock = null;
        try {
            if (wifiLock != null && wifiLock.isHeld()) {
                wifiLock.release();
            }
        } catch (Exception ignored) {
        }
        wifiLock = null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        sInstance = this;
        AppLog.init(this);
        // 服务可能被系统单独拉起（START_STICKY），这里补一次设备身份，
        // 保证任何 HTTP 请求都带 X-HS-Device
        HttpApi.setDeviceId(DeviceIdentity.get(this));
        sState = STATE_CONNECTING;
        sReconnectAttempt = 0;
        sReconnectRemain = 0;
        sLastError = "";

        createChannel();
        startForegroundCompat("正在连接电脑…");
        // C3：连接锁只在 welcome 到断连期间持有；服务启动阶段不持锁
        registerNetworkCallback();

        running = true;
        worker = new Thread(new Runnable() {
            @Override
            public void run() {
                connectLoop();
            }
        }, "cmlink-ws");
        worker.setDaemon(true);
        worker.start();

        AppLog.add("后台服务已启动");
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // START_STICKY：被系统回收后尽量重新拉起并恢复长连接
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        // 用户从最近任务里划掉 App 时，服务继续保活，不主动退出
        AppLog.add("App 任务被移除，后台服务继续保活");
        super.onTaskRemoved(rootIntent);
    }

    @Override
    public void onDestroy() {
        // 先礼貌告别，电脑端会立刻把本机从设备列表里移除
        sendBye();
        running = false;
        releaseConnectionLocks();
        authFailed = true;          // 阻止重连循环继续
        sConnected = false;
        sBtTransport = false;
        sServerName = "";
        sState = STATE_IDLE;
        sMicActive = false;
        sMicAckPending = false;
        sMicWaitDecision = false;
        sMicDenied = false;
        stopHeartbeat();
        unregisterNetworkCallback();

        WsClient c = client;
        client = null;
        if (c != null) {
            c.close();
        }
        if (worker != null) {
            worker.interrupt();
            worker = null;
        }
        sInstance = null;

        AppLog.add("后台服务已停止");
        broadcastState();
        try {
            stopForeground(true);
        } catch (Exception ignored) {
        }
        super.onDestroy();
    }

    /** v2：所有文本帧必须加密；缺少二维码 key/nonce 时拒绝连接并重新配对 */
    private void applyFrameCrypto(WsClient c) {        try {
            String kb = Prefs.getFrameKey(this);
            String nb = Prefs.getFrameNonce(this);
            if (kb == null || kb.isEmpty() || nb == null || nb.isEmpty()) {
                throw new HsCrypto.CryptoError("缺少会话密钥");
            }
            c.enableCrypto(HsCrypto.b64urlDecode(kb), HsCrypto.b64urlDecode(nb));
        } catch (Exception e) {
            authFailed = true;
            sLastError = "会话密钥缺失或无效，请重新扫码配对";
            sState = STATE_IDLE;
            AppLog.add(sLastError);
            broadcastNeedPair();
            stopSelfSafely();
        }
    }

    // ==================== 3.x 设备握手 / 能力 ====================

    /** 握手后的第一帧：设备身份 + 平台 + 版本 + 当前隐私权限 */
    private void sendDeviceHello(WsClient c) {
        try {
            String name = Prefs.getDeviceName(this);
            if (name == null) {
                name = "";
            }
            if (name.length() > 64) {
                name = name.substring(0, 64);   // hs_protocol.device_hello.name <= 64
            }
            JSONObject o = new JSONObject();
            o.put("type", "device_hello");
            o.put("deviceId", DeviceIdentity.get(this));
            o.put("name", name);
            o.put("platform", "android");
            o.put("version", appVersion());
            o.put("permissions", PrivacyConsent.permissions(this));
            o.put("ts", System.currentTimeMillis());
            if (c.send(o.toString())) {
                AppLog.add("→ device_hello（已上报设备身份与权限）");
            }
        } catch (Exception ignored) {
        }
    }

    private String appVersion() {
        String v = "";
        try {
            v = getString(R.string.app_version);
        } catch (Exception ignored) {
        }
        if (v == null || v.isEmpty()) {
            v = "3.0.0";
        }
        return v.length() > 32 ? v.substring(0, 32) : v;
    }

    /**
     * capability_update：PC 下发的权限。
     * denied 含 clipboard/mic 时，手机侧必须真的停掉对应功能（而不是只改 UI）。
     */
    private void applyCapabilityUpdate(JSONObject o) {
        boolean denyClipboard = false;
        boolean denyMic = false;
        StringBuilder names = new StringBuilder();
        try {
            org.json.JSONArray denied = o.optJSONArray("denied");
            if (denied != null) {
                for (int i = 0; i < denied.length(); i++) {
                    String cap = denied.optString(i, "");
                    if (cap == null || cap.isEmpty()) {
                        continue;
                    }
                    if ("clipboard".equals(cap)) {
                        denyClipboard = true;
                    } else if ("mic".equals(cap)) {
                        denyMic = true;
                    }
                    if (names.length() > 0) {
                        names.append('/');
                    }
                    names.append(cap);
                }
            }
        } catch (Exception ignored) {
            return;
        }
        sDenyClipboard = denyClipboard;
        sDenyMic = denyMic;

        StringBuilder msg = new StringBuilder();
        if (denyClipboard) {
            msg.append("剪贴板同步已停用");
        }
        if (denyMic) {
            if (msg.length() > 0) {
                msg.append("；");
            }
            msg.append("麦克风已停用");
        }
        sDeniedText = msg.toString();

        if (denyMic && (sMicActive || sMicAckPending)) {
            AppLog.add("电脑端禁用了麦克风，正在停止采集");
            stopMicStream();
            sMicAckPending = false;
        }
        if (!sDeniedText.isEmpty()) {
            AppLog.add("电脑端能力限制：" + sDeniedText
                    + (names.length() == 0 ? "" : "（denied=" + names + "）"));
        }
        broadcastCapabilities(sDeniedText);
    }

    private void broadcastCapabilities(final String notice) {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    Intent i = new Intent(ACTION_CAPS);
                    i.setPackage(getPackageName());
                    i.putExtra(EXTRA_DENIED, notice == null ? "" : notice);
                    sendBroadcast(i);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private void broadcastHistory() {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    Intent i = new Intent(ACTION_HISTORY);
                    i.setPackage(getPackageName());
                    sendBroadcast(i);
                } catch (Exception ignored) {
                }
            }
        });
    }

    // ==================== 连接循环 ====================

    private void connectLoop() {
        int attempt = 0;
        int failStreak = 0;

        while (running && !authFailed) {
            final boolean useBt = Prefs.isBtMode(this)
                    && !Prefs.getBtMac(this).isEmpty();
            // 配对凭据长期有效；只有用户移除设备/电脑端吊销才失效
            if (Prefs.isTokenExpired(this, useBt)) {
                AppLog.add("配对凭据已失效，请重新扫码");
                if (useBt) {
                    Prefs.clearBt(this);
                } else {
                    Prefs.clearPairCredentials(this);
                    HttpApi.setToken("");
                    HttpApi.setSigningKey("");
                }
                sState = STATE_IDLE;
                broadcastNeedPair();
                stopSelfSafely();
                return;
            }
            String ip = Prefs.getIp(this);
            int port = Prefs.getPort(this);
            String token;

            if (useBt) {
                token = Prefs.getBtToken(this);
                if (token == null || token.isEmpty()) {
                    AppLog.add("蓝牙令牌为空，请重新扫描电脑上的二维码");
                    sState = STATE_IDLE;
                    broadcastNeedPair();
                    stopSelfSafely();
                    return;
                }
            } else {
                if (ip == null || ip.isEmpty()) {
                    AppLog.add("未配置电脑地址，停止连接");
                    sState = STATE_IDLE;
                    broadcastNeedPair();
                    stopSelfSafely();
                    return;
                }
                token = Prefs.getToken(this);
                if (token == null || token.isEmpty()) {
                    // 电脑端要求配对时必须先拿到 token；不需要配对的电脑允许空 token 连接
                    if (Prefs.isNeedPair(this)) {
                        AppLog.add("尚未配对，请在界面输入访问码");
                        sState = STATE_IDLE;
                        broadcastNeedPair();
                        stopSelfSafely();
                        return;
                    }
                    token = "";
                }
            }

            WsClient c;
            if (useBt) {
                try {
                    BluetoothSocket bs = connectBluetooth(Prefs.getBtMac(this));
                    c = WsClient.overStreams(bs.getInputStream(),
                            bs.getOutputStream(), token, new WsListener(), bs);
                    c.setDeviceIdentity(DeviceIdentity.get(this),
                            Prefs.getDeviceName(this));
                    applyFrameCrypto(c);
                    if (authFailed) {
                        c.close();
                        return;
                    }
                    sBtTransport = true;
                } catch (Exception e) {
                    sBtTransport = false;
                    String msg = messageOf(e);
                    failStreak++;
                    sLastError = "蓝牙连接失败：" + msg;
                    AppLog.add(sLastError);
                    if (failStreak == 3) {
                        AppLog.add("蓝牙仍不可用：请确认电脑端已开启蓝牙通道，"
                                + "且手机已在系统蓝牙中与电脑完成配对");
                    }
                    long delay = reconnectDelay(attempt);
                    attempt++;
                    setState(STATE_RECONNECTING, attempt, (int) (delay / 1000));
                    sleepBackoff(delay, attempt);
                    continue;
                }
            } else {
                // token 放请求头（不再拼进 URL，避免出现在日志/代理历史里）。
                // 电脑端在 WebSocket 握手阶段校验 X-Transfer-Token。
                c = new WsClient(ip, port, "/ws", token, new WsListener());
                // C4：Wi-Fi 模式也带设备名；3.x 追加稳定设备 ID 供 PC 绑定信任
                c.setDeviceIdentity(DeviceIdentity.get(this), Prefs.getDeviceName(this));
                applyFrameCrypto(c);
                if (authFailed) {
                    c.close();
                    return;
                }
                sBtTransport = false;
            }

            client = c;
            setState(STATE_CONNECTING, attempt, 0);

            try {
                if (useBt) {
                    c.connectStream();
                } else {
                    c.connect();
                }
                attempt = 0;
                failStreak = 0;

                // 3.x：握手后第一帧必须是 device_hello，PC 据此绑定信任并回 capability_update。
                // 旧版 PC 不认识该类型会忽略，不影响后续 welcome（协议扩展规则 1）。
                sendDeviceHello(c);

                // PC v2 没有 hello 分支：握手成功后直接等服务端推送 welcome
                AppLog.add(useBt ? "蓝牙通道已打通，等待电脑确认…"
                        : "握手成功，等待电脑确认…");

                startHeartbeat(c);
                c.readLoop();
            } catch (WsClient.AuthException e) {
                // C4：按结构化状态码处理，不再 contains("403")
                authFailed = true;
                sState = STATE_IDLE;
                if (useBt) {
                    Prefs.clearBt(this);
                    sLastError = "蓝牙令牌已失效（HTTP " + e.code + "），请重新扫码";
                } else {
                    Prefs.clearPairCredentials(this);
                    HttpApi.setToken("");
                    HttpApi.setSigningKey("");
                    sLastError = "配对已失效（HTTP " + e.code + "），请重新扫码";
                }
                AppLog.add(sLastError);
                broadcastNeedPair();
            } catch (Exception e) {
                if (!authFailed) {
                    String raw = messageOf(e);
                    failStreak++;
                    String msg = useBt ? ("蓝牙连接失败：" + raw)
                            : classifyError(raw);
                    sLastError = msg;
                    AppLog.add("连接失败：" + msg);
                    if (failStreak == 5) {
                        AppLog.add("连续失败 5 次，请检查：①电脑端是否点击了「开启协同服务」"
                                + " ②手机与电脑是否连接同一 WiFi ③Windows 防火墙是否拦截");
                    }
                }
            } finally {
                releaseConnectionLocks();
                updateForegroundType(false);
                stopHeartbeat();
                // 连接断开时同步结束麦克风，避免录音线程对着死 socket 空转
                if (sMicActive || sMicAckPending) {
                    sMicActive = false;
                    sMicAckPending = false;
                    sMicWaitDecision = false;
                    AppLog.add("连接断开，麦克风已中止");
                }
                if (client == c) {
                    client = null;
                }
                c.close();
                sBtTransport = false;
                if (sConnected) {
                    sConnected = false;
                    AppLog.add("与电脑的连接已断开");
                    broadcastState();
                }
            }

            if (!running || authFailed) {
                break;
            }

            if (!sConnected) {
                // 走到这里说明本轮连接已结束，进入退避等待
                long delay = reconnectDelay(attempt);
                attempt++;
                AppLog.add((delay / 1000) + " 秒后重试连接…");
                setState(STATE_RECONNECTING, attempt, (int) (delay / 1000));
                sleepBackoff(delay, attempt);
            }
        }
    }

    /** 建立到电脑的蓝牙 RFCOMM 连接（要求系统里已经完成配对） */
    private BluetoothSocket connectBluetooth(String mac) throws IOException {
        if (Build.VERSION.SDK_INT >= 31
                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
                != PackageManager.PERMISSION_GRANTED) {
            throw new IOException("未授予蓝牙权限，请重新扫码并允许");
        }
        BluetoothManager bm =
                (BluetoothManager) getSystemService(BLUETOOTH_SERVICE);
        BluetoothAdapter adapter = bm == null ? null : bm.getAdapter();
        if (adapter == null) {
            throw new IOException("本机没有蓝牙适配器");
        }
        if (!adapter.isEnabled()) {
            throw new IOException("蓝牙未开启，请先在系统设置中打开蓝牙");
        }
        BluetoothDevice dev;
        try {
            dev = adapter.getRemoteDevice(mac);
        } catch (Exception e) {
            throw new IOException("蓝牙地址无效");
        }
        if (!ensureBonded(dev)) {
            throw new IOException("尚未与电脑配对，请在系统蓝牙弹窗中完成配对后重试");
        }
        BluetoothSocket s = dev.createRfcommSocketToServiceRecord(BT_SERVICE_UUID);
        try {
            s.connect();
            return s;
        } catch (IOException e) {
            try {
                s.close();
            } catch (Exception ignored) {
            }
            throw new IOException("蓝牙连接失败：" + messageOf(e));
        }
    }

    /**
     * createBond() 是异步的：注册 ACTION_BOND_STATE_CHANGED 等待系统配对完成后再返回，
     * 由连接循环自动重试 RFCOMM，不再要求用户手动点第二次连接。
     */
    private boolean ensureBonded(BluetoothDevice dev) {
        if (dev.getBondState() == BluetoothDevice.BOND_BONDED) {
            return true;
        }
        final Object lock = new Object();
        final int[] state = {dev.getBondState()};
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                if (intent == null || !dev.equals(
                        intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE))) {
                    return;
                }
                int s = intent.getIntExtra(BluetoothDevice.EXTRA_BOND_STATE,
                        BluetoothDevice.ERROR);
                synchronized (lock) {
                    state[0] = s;
                    lock.notifyAll();
                }
            }
        };
        IntentFilter filter = new IntentFilter(BluetoothDevice.ACTION_BOND_STATE_CHANGED);
        boolean registered = false;
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED);
            } else {
                registerReceiver(receiver, filter);
            }
            registered = true;
            dev.createBond();
            synchronized (lock) {
                long end = System.currentTimeMillis() + 15000;
                while (state[0] != BluetoothDevice.BOND_BONDED
                        && state[0] != BluetoothDevice.BOND_NONE) {
                    long left = end - System.currentTimeMillis();
                    if (left <= 0) {
                        break;
                    }
                    lock.wait(Math.min(1000, left));
                }
            }
        } catch (Exception e) {
            AppLog.add("蓝牙配对等待失败：" + messageOf(e));
        } finally {
            if (registered) {
                try {
                    unregisterReceiver(receiver);
                } catch (Exception ignored) {
                }
            }
        }
        if (dev.getBondState() == BluetoothDevice.BOND_BONDED) {
            AppLog.add("蓝牙配对完成，正在连接…");
            return true;
        }
        return false;
    }

    /** 指数退避：2s, 4s, 8s, 16s，之后固定 30s */
    private static long reconnectDelay(int attempt) {
        switch (attempt) {
            case 0:
                return 2000;
            case 1:
                return 4000;
            case 2:
                return 8000;
            case 3:
                return 16000;
            default:
                return 30000;
        }
    }

    /**
     * 退避等待。每秒刷新一次剩余秒数到界面；
     * 网络恢复时 wakeBackoff() 会立刻把它叫醒，直接进入下一次连接。
     */
    private void sleepBackoff(long totalMs, final int attempt) {
        long end = System.currentTimeMillis() + totalMs;
        synchronized (backoffLock) {
            backoffWake = false;
        }
        while (running && !authFailed) {
            long left = end - System.currentTimeMillis();
            if (left <= 0) {
                return;
            }
            synchronized (backoffLock) {
                if (backoffWake) {
                    backoffWake = false;
                    return;
                }
                try {
                    backoffLock.wait(Math.min(500, left));
                } catch (InterruptedException e) {
                    return;
                }
            }
            int sec = (int) ((end - System.currentTimeMillis() + 999) / 1000);
            if (sec < 0) {
                sec = 0;
            }
            if (sec != sReconnectRemain) {
                setState(STATE_RECONNECTING, attempt, sec);
            }
        }
    }

    /** 网络恢复 / 切换时立即打断退避 */
    private void wakeBackoff() {
        synchronized (backoffLock) {
            backoffWake = true;
            backoffLock.notifyAll();
        }
    }

    /** 把底层网络异常翻译成用户能看懂的提示 */
    private static String classifyError(String msg) {
        if (msg == null || msg.isEmpty()) {
            return "未知错误";
        }
        String lower = msg.toLowerCase();
        if (lower.contains("connection refused") || lower.contains("econnrefused")
                || msg.contains("拒绝")) {
            return "电脑端服务未开启（Connection refused）";
        }
        if (lower.contains("timeout") || lower.contains("timed out")
                || lower.contains("sockettimeout")) {
            return "网络不通（连接超时）";
        }
        if (lower.contains("no route to host") || lower.contains("unreachable")) {
            return "网络不通（主机不可达）";
        }
        return msg;
    }

    private void stopSelfSafely() {
        running = false;
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                stopSelf();
            }
        });
    }

    // ==================== 网络变化监听 ====================

    private void registerNetworkCallback() {
        try {
            ConnectivityManager cm =
                    (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) {
                return;
            }
            netCallback = new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    // 断网恢复 / WiFi 切换后会走到这里：立即重连，不等退避计时
                    AppLog.add("网络可用，立即尝试连接…");
                    wakeBackoff();
                }

                @Override
                public void onLost(Network network) {
                    AppLog.add("网络已断开，等待恢复…");
                    if (isBluetooth()) {
                        return;         // 蓝牙通道不依赖 IP 网络
                    }
                    WsClient c = client;
                    if (c != null) {
                        c.close();      // 触发读线程异常 -> 进入重连
                    }
                }
            };
            cm.registerDefaultNetworkCallback(netCallback);
        } catch (Exception e) {
            AppLog.add("网络监听注册失败：" + e.getMessage());
        }
    }

    private void unregisterNetworkCallback() {
        if (netCallback == null) {
            return;
        }
        try {
            ConnectivityManager cm =
                    (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm != null) {
                cm.unregisterNetworkCallback(netCallback);
            }
        } catch (Exception ignored) {
        }
        netCallback = null;
    }

    // ==================== 消息处理 ====================

    private class WsListener implements WsClient.Listener {
        @Override
        public void onOpen() {
            lastRecv = System.currentTimeMillis();
            AppLog.add("WebSocket 握手成功");
        }

        @Override
        public void onMessage(String text) {
            lastRecv = System.currentTimeMillis();
            handleMessage(text);
        }

        @Override
        public void onClosed(String reason) {
            if (!authFailed) {
                AppLog.add("连接关闭：" + reason);
            }
        }
    }

    private void handleMessage(String text) {
        try {
            JSONObject o = new JSONObject(text);
            String type = o.optString("type", "");

            if ("welcome".equals(type)) {
                sServerName = o.optString("server", "");
                sConnected = true;
                sLastError = "";
                sReconnectAttempt = 0;
                sReconnectRemain = 0;
                sState = STATE_CONNECTED;
                acquireConnectionLocks();   // C3：收到 welcome 才持有连接锁
                updateForegroundType(false);
                AppLog.add("已连接：" + (sServerName.isEmpty() ? "电脑" : sServerName));
                updateNotification("已连接 " + (sServerName.isEmpty() ? "电脑" : sServerName));
                // 3.x：记录信任设备（PC 没下发 deviceId 时用地址+名字派生）
                String addr = sBtTransport
                        ? ("bluetooth:" + Prefs.getBtMac(this))
                        : (Prefs.getIp(this) + ":" + Prefs.getPort(this));
                String tokenForPrefix = sBtTransport
                        ? Prefs.getBtToken(this) : Prefs.getToken(this);
                try {
                    TrustStore.get(this).touch(
                            o.optString("deviceId", ""),
                            sServerName.isEmpty() ? Prefs.getPcName(this) : sServerName,
                            addr,
                            PrivacyConsent.permissions(this).toString(),
                            TrustStore.tokenPrefix(tokenForPrefix));
                } catch (Exception ignored) {
                }
                broadcastState();
                // 剪贴板历史增量同步：请求里带本地条目，PC 合并后回应答
                if (canUseClipboard(this)) {
                    requestClipboardHistory(50);
                }
            } else if ("capability_update".equals(type)) {
                applyCapabilityUpdate(o);
            } else if ("clipboard".equals(type)) {
                String content = o.optString("text", "");
                if (canUseClipboard(this)) {
                    ClipboardWatcher.applyRemote(LinkService.this, content);
                    recordHistory(content, "pc");
                } else {
                    AppLog.add("已禁用剪贴板，忽略电脑下发的内容");
                }
                AppLog.add("收到剪贴板：" + AppLog.preview(content));
            } else if ("clipboard_history".equals(type)) {
                int merged = 0;
                if (canUseClipboard(this)) {
                    try {
                        merged = ClipboardHistory.get(this).merge(o.optJSONArray("items"));
                    } catch (Exception ignored) {
                    }
                }
                AppLog.add("剪贴板历史同步：" + merged + " 条（对方共 "
                        + o.optInt("count", 0) + " 条）");
                if (merged > 0) {
                    broadcastHistory();
                }
            } else if ("clipboard_pin".equals(type)) {
                String id = o.optString("id", o.optString("itemId", ""));
                boolean pinned = o.optBoolean("pinned", true);
                boolean ok = o.optBoolean("ok", true);
                if (id != null && !id.isEmpty()) {
                    try {
                        ClipboardHistory.get(this).pin(id, pinned);
                        broadcastHistory();
                    } catch (Exception ignored) {
                    }
                }
                AppLog.add(ok ? "剪贴板置顶已同步" : "电脑端未找到该置顶条目");
            } else if ("notification_reply".equals(type)) {
                handleNotificationReply(o);
            } else if ("text".equals(type)) {
                // 电脑 / 其它手机实时发来的文字：带上设备名转发给界面
                String content = o.optString("text", "");
                String from = o.optString("from", "pc");
                String time = o.optString("time", "");
                String device = o.optString("device", "");
                AppLog.add("收到文字" + (device.isEmpty() ? "" : "（" + device + "）")
                        + "：" + AppLog.preview(content));
                broadcastText(content, time, from, device);
                if (sBtTransport) {
                    // 蓝牙模式没有 HTTP 轮询，至少把内容写进常驻通知，退到后台也能看到
                    updateNotification("收到文字：" + AppLog.preview(content));
                }
            } else if ("text_ack".equals(type)) {
                boolean ok = o.optBoolean("ok", false);
                AppLog.add(ok ? "文字已送达电脑" : "电脑端未接收文字");
            } else if ("file".equals(type)) {
                // 电脑 / 其它手机发来的文件：文件已在共享目录里，通知界面立刻刷新
                String name = o.optString("name", "");
                long size = o.optLong("size", 0);
                String device = o.optString("device", "");
                AppLog.add("收到文件" + (device.isEmpty() ? "" : "（" + device + "）")
                        + "：" + name);
                broadcastFile(name, size, device);
            } else if ("bt_file".equals(type)) {
                // 蓝牙通道直接送来的小文件：解码后写入系统下载目录
                saveBtFile(o);
            } else if ("bt_file_ack".equals(type)) {
                boolean ok = o.optBoolean("ok", false);
                AppLog.add(ok ? "蓝牙文件已送达电脑"
                        : "蓝牙文件发送失败：" + o.optString("error", "未知错误"));
            } else if ("kick".equals(type)) {
                // 电脑主动踢下线：停止重连，等用户手动「重新连接」
                String msg = o.optString("message", "");
                authFailed = true;
                sConnected = false;
                sState = STATE_IDLE;
                sReconnectAttempt = 0;
                sReconnectRemain = 0;
                sLastError = "已被电脑断开" + (msg.isEmpty() ? "" : "：" + msg);
                AppLog.add(sLastError);
                updateNotification("已被电脑断开");
                broadcastKick(msg);
                WsClient wk = client;
                if (wk != null) {
                    wk.close();
                }
                stopSelfSafely();
            } else if ("pong".equals(type)) {
                // 心跳回应，lastRecv 已在 onMessage 里更新，无需处理
            } else if ("mic_command".equals(type)) {
                String action = o.optString("action", "");
                AppLog.add("电脑请求" + ("start".equals(action) ? "开麦" : "关麦"));
                Intent intent = new Intent(ACTION_MIC_COMMAND);
                intent.setPackage(getPackageName());
                intent.putExtra(EXTRA_MIC_ACTION, action);
                sendBroadcast(intent);
            } else if ("mic_ack".equals(type)) {
                boolean pending = o.optBoolean("pending", false);
                sMicAckPending = false;
                if (pending) {
                    // 电脑端还在等用户点「允许」：保持等待，不能当成拒绝
                    sMicMessage = o.optString("message", "等待电脑端确认");
                    AppLog.add("麦克风：" + sMicMessage);
                    return;
                }
                sMicWaitDecision = false;
                sMicAckOk = o.optBoolean("ok", false);
                sMicDenied = !sMicAckOk;
                sMicActive = sMicAckOk;
                sMicMessage = o.optString("message", "");
                updateForegroundType(sMicAckOk);   // C2：成功后才切 microphone 类型
                AppLog.add("麦克风：" + (sMicAckOk ? "电脑端已开始接收" : "电脑端拒绝")
                        + (sMicMessage.isEmpty() ? "" : "（" + sMicMessage + "）"));
                updateNotification(lastNotifText);
                broadcastState();
            } else if ("mic_stopped".equals(type)) {
                sMicActive = false;
                sMicMessage = o.optString("message", "");
                updateForegroundType(false);
                AppLog.add("麦克风已停止：" + (sMicMessage.isEmpty() ? "电脑端已保存" : sMicMessage));
                updateNotification(lastNotifText);
                broadcastState();
            } else if ("error".equals(type)) {
                String err = o.optString("error", o.optString("message", "未知错误"));
                AppLog.add("电脑端提示：" + err);
                if (err.contains("token") || err.contains("pair") || err.contains("配对")
                        || err.contains("访问码")) {
                    authFailed = true;
                    sState = STATE_IDLE;
                    broadcastNeedPair();
                    if (client != null) {
                        client.close();
                    }
                }
            } else {
                AppLog.add("收到消息：" + type);
            }
        } catch (Exception e) {
            AppLog.add("消息解析失败：" + AppLog.preview(text));
        }
    }

    /**
     * PC 发来 notification_reply：优先用 RemoteInput 回填到原通知，
     * 无可用 RemoteInput（或 PendingIntent 不可变）时回退为复制文本到剪贴板，
     * 最后把处理结果作为回执发回 PC。
     */
    private void handleNotificationReply(JSONObject o) {
        String id = o.optString("notificationId", o.optString("id", ""));
        String text = o.optString("text", "");
        boolean ok = false;
        String reason = "";
        if (id == null || id.isEmpty()) {
            reason = "缺少通知 ID";
        } else if (text == null || text.trim().isEmpty()) {
            reason = "回复内容为空";
        } else if (!PrivacyConsent.isGranted(this, PrivacyConsent.NOTIFICATIONS)) {
            reason = "手机未授权通知访问";
        } else {
            ok = NotificationReply.deliver(id, text);
            if (!ok) {
                ClipboardWatcher.applyRemote(this, text);
                reason = "该通知不支持直接回复，已复制到手机剪贴板";
            }
        }
        AppLog.add(ok ? "已回复通知：" + AppLog.preview(text)
                : "通知回复失败：" + reason);
        updateNotification(ok ? "已回复通知" : "通知回复失败");
        WsClient c = client;
        if (c != null && !c.isClosed()) {
            c.send(NotificationReply.buildReceipt(id, ok, text, reason).toString());
        }
    }

    /** 蓝牙小文件落盘：Android 10+ 走 MediaStore.Downloads，旧系统落到应用下载目录 */
    private void saveBtFile(JSONObject o) {
        String name = HttpApi.sanitizeName(o.optString("name", "蓝牙文件"));
        try {
            byte[] raw = Base64.decode(o.optString("data", ""), Base64.DEFAULT);
            if (raw.length == 0 || raw.length > 2 * 1024 * 1024) {
                AppLog.add("蓝牙文件无效或超过 2 MB");
                return;
            }
            String saved;
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
                cv.put(MediaStore.MediaColumns.MIME_TYPE, "application/octet-stream");
                cv.put(MediaStore.MediaColumns.RELATIVE_PATH,
                        Environment.DIRECTORY_DOWNLOADS + "/合枢HS");
                Uri uri = getContentResolver().insert(
                        MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                if (uri == null) {
                    throw new IOException("无法创建下载文件");
                }
                OutputStream os = getContentResolver().openOutputStream(uri);
                if (os == null) {
                    throw new IOException("无法写入下载文件");
                }
                try {
                    os.write(raw);
                } finally {
                    os.close();
                }
                saved = "下载/合枢HS/" + name;
            } else {
                File dir = new File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS),
                        "合枢HS");
                if (!dir.exists() && !dir.mkdirs()) {
                    throw new IOException("无法创建保存目录");
                }
                File f = new File(dir, name);
                FileOutputStream fos = new FileOutputStream(f);
                try {
                    fos.write(raw);
                } finally {
                    fos.close();
                }
                saved = f.getAbsolutePath();
            }
            AppLog.add("蓝牙收到文件：" + name + "（" + raw.length + " 字节）");
            updateNotification("已通过蓝牙接收：" + name);
            broadcastFile(name, raw.length, o.optString("device", ""));
            AppLog.add("文件已保存到：" + saved);
        } catch (Exception e) {
            AppLog.add("蓝牙文件保存失败：" + messageOf(e));
        }
    }

    /**
     * 心跳：每 20 秒发一次 {"type":"ping"}。
     * 若连续 2 个周期（约 40 秒）没有收到任何数据（包括 pong），
     * 说明 TCP 可能还活着但对端应用已死 —— 主动关闭 socket 触发重连。
     */
    private void startHeartbeat(final WsClient c) {
        lastRecv = System.currentTimeMillis();
        heartbeatRun = true;
        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                while (heartbeatRun && running && client == c) {
                    try {
                        Thread.sleep(HEARTBEAT_INTERVAL);
                    } catch (InterruptedException e) {
                        break;
                    }
                    if (!heartbeatRun || !running || client != c) {
                        break;
                    }
                    long idle = System.currentTimeMillis() - lastRecv;
                    if (idle >= HEARTBEAT_TIMEOUT) {
                        AppLog.add("心跳超时：已 " + (idle / 1000)
                                + " 秒无任何数据，判定为假连接，主动重连");
                        sLastError = "心跳超时，已主动重连";
                        c.close();
                        break;
                    }
                    try {
                        JSONObject ping = new JSONObject();
                        ping.put("type", "ping");
                        int[] b = DeviceInfo.battery(LinkService.this);
                        ping.put("battery", b[0]);
                        ping.put("charging", b[1] == 1);
                        ping.put("net", DeviceInfo.netType(LinkService.this));
                        c.send(ping.toString());
                    } catch (Exception e) {
                        c.send("{\"type\":\"ping\"}");
                    }
                }
            }
        }, "cmlink-heartbeat");
        t.setDaemon(true);
        heartbeat = t;
        t.start();
    }

    private void stopHeartbeat() {
        heartbeatRun = false;
        Thread t = heartbeat;
        heartbeat = null;
        if (t != null) {
            t.interrupt();
        }
    }

    /**
     * 更新连接状态并同步刷新通知栏文字。
     * 退避倒计时每秒调用一次，notification 文案只在状态切换时真正重设。
     */
    private void setState(int state, int attempt, int remainSec) {
        sState = state;
        sReconnectAttempt = attempt;
        sReconnectRemain = remainSec;
        String text;
        switch (state) {
            case STATE_CONNECTED:
                text = "已连接 " + (sServerName.isEmpty() ? "电脑" : sServerName);
                break;
            case STATE_CONNECTING:
                text = "正在连接电脑…";
                break;
            case STATE_RECONNECTING:
                text = "重连中（第 " + attempt + " 次）";
                break;
            default:
                text = "未连接";
                break;
        }
        if (!text.equals(lastNotifText)) {
            lastNotifText = text;
            updateNotification(text);
        }
        broadcastState();
    }

    private void broadcastState() {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    Intent i = new Intent(ACTION_STATE);
                    i.setPackage(getPackageName());
                    sendBroadcast(i);
                } catch (Exception ignored) {
                }
            }
        });
    }

    /** 文字消息不需要切主线程，直接从读线程发应用内广播即可 */
    private void broadcastText(String text, String time, String from, String device) {
        try {
            Intent i = new Intent(ACTION_TEXT);
            i.setPackage(getPackageName());
            i.putExtra(EXTRA_TEXT, text == null ? "" : text);
            i.putExtra(EXTRA_TEXT_TIME, time == null ? "" : time);
            i.putExtra(EXTRA_TEXT_FROM, from == null ? "" : from);
            i.putExtra(EXTRA_TEXT_DEVICE, device == null ? "" : device);
            sendBroadcast(i);
        } catch (Exception ignored) {
        }
    }

    /** 电脑 / 其它手机发来文件：让界面立刻刷新列表（不必等下一次轮询） */
    private void broadcastFile(String name, long size, String device) {
        try {
            Intent i = new Intent(ACTION_FILE);
            i.setPackage(getPackageName());
            i.putExtra(EXTRA_FILE_NAME, name == null ? "" : name);
            i.putExtra(EXTRA_FILE_SIZE, size);
            i.putExtra(EXTRA_FILE_DEVICE, device == null ? "" : device);
            sendBroadcast(i);
        } catch (Exception ignored) {
        }
    }

    /** 被电脑踢下线：单独广播，界面据此显示「重新连接」入口 */
    private void broadcastKick(String msg) {
        try {
            Intent i = new Intent(ACTION_STATE);
            i.setPackage(getPackageName());
            i.putExtra(EXTRA_KICKED, true);
            i.putExtra(EXTRA_KICK_MSG, msg == null ? "" : msg);
            sendBroadcast(i);
        } catch (Exception ignored) {
        }
    }

    private void broadcastNeedPair() {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    Intent i = new Intent(ACTION_STATE);
                    i.setPackage(getPackageName());
                    i.putExtra(EXTRA_NEED_PAIR, true);
                    sendBroadcast(i);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private static String messageOf(Exception e) {
        String msg = e.getMessage();
        if (msg == null || msg.isEmpty()) {
            msg = e.getClass().getSimpleName();
        }
        return msg;
    }

    // ==================== 通知栏 ====================

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm =
                    (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) {
                NotificationChannel ch = new NotificationChannel(CHANNEL_ID,
                        "连接服务", NotificationManager.IMPORTANCE_LOW);
                ch.setDescription("保持与电脑的实时连接");
                ch.setShowBadge(false);
                nm.createNotificationChannel(ch);
            }
        }
    }

    private Notification buildNotification(String text) {
        return buildNotification(text, sMicActive);
    }

    /**
     * 麦克风录制期间用红色标题 + 明确文案，让用户随时知道正在采音。
     */
    private Notification buildNotification(String text, boolean micActive) {
        Intent launch = new Intent(this, MainActivity.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pi = PendingIntent.getActivity(this, 0, launch, flags);

        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            b = new Notification.Builder(this, CHANNEL_ID);
        } else {
            b = new Notification.Builder(this);
        }
        b.setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle(micActive ? "手机互传 · 麦克风正在使用" : "手机互传")
                .setContentText(micActive ? "正在录音并实时发送到电脑，点此返回停止" : text)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setContentIntent(pi);
        if (Build.VERSION.SDK_INT >= 21) {
            b.setColor(micActive ? 0xFFFF4D4F : 0xFF1890FF);
        }
        return b.build();
    }

    /** C2：连接期只声明 dataSync，mic_start 成功后才切 dataSync|microphone */
    private static int foregroundType(boolean micActive) {
        if (Build.VERSION.SDK_INT < 29) {
            return 0;
        }
        int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC;
        if (micActive && Build.VERSION.SDK_INT >= 30) {
            type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
        }
        return type;
    }

    private void startForegroundCompat(String text) {
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIF_ID, buildNotification(text, false),
                        foregroundType(false));
            } else {
                startForeground(NOTIF_ID, buildNotification(text, false));
            }
            lastNotifText = text;
        } catch (Exception e) {
            AppLog.add("前台通知创建失败：" + e.getMessage());
        }
    }

    /** 动态切换 FGS 类型；API>=34 需要 stop/startForeground 组合 */
    private synchronized void updateForegroundType(boolean micActive) {
        if (fgsMicType == micActive) {
            return;
        }
        fgsMicType = micActive;
        try {
            Notification n = buildNotification(lastNotifText, micActive);
            if (Build.VERSION.SDK_INT >= 34) {
                stopForeground(Service.STOP_FOREGROUND_DETACH);
                startForeground(NOTIF_ID, n, foregroundType(micActive));
            } else if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIF_ID, n, foregroundType(micActive));
            } else {
                startForeground(NOTIF_ID, n);
            }
        } catch (Exception e) {
            AppLog.add("前台服务类型切换失败：" + e.getMessage());
        }
    }

    private void updateNotification(String text) {
        lastNotifText = text == null ? "" : text;
        try {
            NotificationManager nm =
                    (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.notify(NOTIF_ID, buildNotification(lastNotifText));
            }
        } catch (Exception ignored) {
        }
    }
}
