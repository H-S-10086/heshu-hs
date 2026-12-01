package io.heshu.hs;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.Dialog;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ComponentName;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.MediaPlayer;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.Uri;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.net.wifi.WifiNetworkSpecifier;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Message;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * 主界面：连接卡片 / 配对 / 两个同步开关 / 文件卡片 / 手机麦克风 / 事件日志。
 *
 * 全部用代码构建布局（ScrollView + LinearLayout），
 * 不依赖 RecyclerView、AndroidX、Material 等任何第三方库。
 *
 * 监听器说明：
 *   按钮点击、筛选切换、文件卡片操作都统一交给本 Activity 自己处理，
 *   通过 View 的 tag 携带参数（筛选类型 / 文件对象 / 要关闭的 Dialog），
 *   这样能避免产生几十个匿名内部类，构建时 d8 的命令行也不会超长。
 */
public class MainActivity extends Activity
        implements View.OnClickListener, CompoundButton.OnCheckedChangeListener,
        View.OnLongClickListener, View.OnTouchListener,
        DialogInterface.OnClickListener, Handler.Callback, LanDiscovery.Listener {

    private static final int REQ_PICK_FILES = 2001;
    private static final int REQ_NOTIF_PERM = 2002;
    private static final int REQ_RECORD_AUDIO = 2003;
    private static final int REQ_BT_CONNECT = 2004;
    private static final int REQ_SCAN_QR = 2005;
    private static final int REQ_CAMERA_PERM = 2006;
    private static final int REQ_WIFI_JOIN = 2007;

    /** 通知点击后直接定位到「会话」列表 */
    public static final String EXTRA_OPEN_FILES = "open_files";

    private static final int MSG_POLL = 1;
    private static final int MSG_UI_POLL = 2;
    private static final int MSG_UI_SEND = 3;
    private static final int MSG_SCROLL = 4;
    /** 局域网回调（LanDiscovery 在后台线程触发，统一切到主线程处理） */
    private static final int MSG_LAN_REQ = 5;
    private static final int MSG_LAN_READY = 6;
    private static final int MSG_LAN_DENY = 7;
    private static final int MSG_LAN_TIMEOUT = 8;
    /** 搜索等待结束，读取 LanDiscovery 的设备列表 */
    private static final int MSG_SEARCH_DONE = 9;
    private static final long POLL_INTERVAL = 5000;
    private static final long SEARCH_WAIT_MS = 2500;

    private static final String MSG_CHANNEL_ID = "cmlink_msg";
    private static final int NOTIF_MSG_ID = 1002;

    /**
     * 颜色全部来自 {@link AppTheme}（深色 / 浅色 / 跟随系统），在 applyPalette() 里赋值。
     * 旧版是 static final 硬编码，深色模式下会半黑半白，这里统一改为实例字段。
     */
    private int COLOR_TEXT;
    private int COLOR_SUB;
    private int COLOR_OK;
    private int COLOR_OK_GREEN;
    private int COLOR_WARN;
    private int COLOR_ERR;
    private int COLOR_BG;
    private int COLOR_CARD;
    private int COLOR_DIVIDER;
    private int COLOR_INPUT_BG;
    private int COLOR_LOG_BG;
    private int COLOR_BUBBLE_MINE;
    private int COLOR_SMALL_BTN;
    private int COLOR_ON_ACCENT;

    /** 设置区入口按钮（用文字区分点击行为，避免额外匿名类） */
    private TextView btnTheme;
    private TextView btnConsent;
    private TextView btnHistory;
    private TextView btnDevices;

    private ScrollView page;
    private LinearLayout pageRoot;
    private boolean convExpanded = false;
    private TextView btnConvExpand;
    private LinearLayout.LayoutParams savedMsgLp;
    private final java.util.Map<View, Integer> convHiddenStates =
            new java.util.HashMap<View, Integer>();
    private TextView tvNewBanner;
    private TextView tvMicBanner;
    private TextView tvStatus;
    private TextView tvPcName;
    private TextView tvAddr;
    private TextView tvLog;
    private ScrollView logScroll;
    private LinearLayout pairBox;
    private EditText etCode;
    private Button btnPair;
    private Button btnDiscover;
    private Button btnScan;
    private Button btnReconnect;
    private Switch swClip;
    private Switch swNotify;

    // 会话卡片（文件 + 文字合并成一条时间线）
    private LinearLayout convCard;
    private ScrollView msgScroll;
    private LinearLayout msgBox;
    private TextView tvMsgHint;
    private EditText etInput;
    /** 全屏编辑对话框里的控件（同时只存在一个） */
    private EditText etFullEdit;
    private TextView tvFullCount;
    /** 服务端会话（正序，旧→新） */
    private final List<HttpApi.MsgItem> messages = new ArrayList<>();
    /** 已发送但服务端尚未回传的本地消息（乐观插入） */
    private final List<HttpApi.MsgItem> localPending = new ArrayList<>();
    /** 已选好、还没发出去的文件：可以和输入框文字合并成一条消息 */
    private final List<Uri> pendingFiles = new ArrayList<>();
    private LinearLayout attachBox;
    private boolean uploadInFlight = false;

    /** 扫码得到的 PC 热点凭据：连接前先自动加入该 Wi-Fi */
    private String pendingWifiSsid = "";
    private String pendingWifiPwd = "";
    private ConnectivityManager.NetworkCallback wifiJoinCallback;
    private Network wifiJoinNetwork;

    // 新内容提示（轮询 / WS 对比）
    private Handler pollHandler;
    private boolean polling = false;
    private boolean pollInFlight = false;
    private boolean pollQueued = false;
    private volatile List<HttpApi.MsgItem> pendingMsgs;
    private volatile boolean pendingMsgsOk = false;
    private volatile boolean sendOk = false;
    private volatile String sendError = "";
    private volatile String sendingText = "";
    private boolean sendInFlight = false;
    private final Set<String> seenMsgs = new LinkedHashSet<>();
    private boolean msgsSeenReady = false;
    private int bannerFiles = 0;
    private int bannerTexts = 0;

    /** 当前弹出操作对话框的消息（同一时刻只会有一个） */
    private HttpApi.MsgItem dialogMsg;

    /** 剪贴板历史对话框（同一时刻只开一个） */
    private AlertDialog historyDialog;
    private LinearLayout historyBox;
    private EditText historySearch;

    /** 等待用户在弹框里允许 / 拒绝的电脑连接请求 */
    private LanDiscovery.ConnectRequest pendingConnectReq;

    /** v2 二维码已带出凭据：点「确认配对」只建立连接，不再 POST /api/pair */
    private boolean pendingV2Pair = false;

    // 手机麦克风卡片
    private Button btnMic;
    private TextView tvMicStatus;
    private TextView tvMicStat;
    private MicSender micSender;
    /** 电脑端「请求手机开麦/关麦」：服务收到 mic_command 后转给界面执行 */
    private final BroadcastReceiver micCommandReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null
                    || !LinkService.ACTION_MIC_COMMAND.equals(intent.getAction())) {
                return;
            }
            String action = intent.getStringExtra(LinkService.EXTRA_MIC_ACTION);
            boolean running = micSender != null
                    && micSender.getState() != MicSender.State.IDLE;
            if ("start".equals(action)) {
                if (!running) {
                    toggleMic();
                }
            } else if ("stop".equals(action)) {
                if (running) {
                    toggleMic();
                }
            }
        }
    };

    private ClipboardWatcher watcher;
    private boolean resumed = false;
    private boolean receiverRegistered = false;

    private final BroadcastReceiver evtReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            String action = intent == null ? null : intent.getAction();
            if (AppLog.ACTION_LOG.equals(action)) {
                refreshLog();
            } else if (LinkService.ACTION_STATE.equals(action)) {
                refreshState();
                if (intent.getBooleanExtra(LinkService.EXTRA_NEED_PAIR, false)) {
                    showPairBox(false);
                }
                if (intent.getBooleanExtra(LinkService.EXTRA_KICKED, false)) {
                    onKicked(intent.getStringExtra(LinkService.EXTRA_KICK_MSG));
                }
                if (LinkService.isConnected()) {
                    // 连接成功后立刻拉一次会话，保证一进来就能看到消息
                    schedulePoll(0);
                } else {
                    // 断开 / 被踢 / 服务停止：取消已排队的轮询，禁止继续请求 /api/messages
                    stopPolling();
                }
            } else if (LinkService.ACTION_TEXT.equals(action)) {
                if (LinkService.isBluetooth()) {
                    // 蓝牙模式下没有 HTTP 接口，直接插入实时文字
                    appendRemoteText(intent.getStringExtra(LinkService.EXTRA_TEXT),
                            intent.getStringExtra(LinkService.EXTRA_TEXT_TIME),
                            intent.getStringExtra(LinkService.EXTRA_TEXT_FROM),
                            intent.getStringExtra(LinkService.EXTRA_TEXT_DEVICE));
                } else {
                    // 电脑刚发来文字：立刻拉一次统一会话流
                    schedulePoll(0);
                }
            } else if (LinkService.ACTION_FILE.equals(action)) {
                if (LinkService.isBluetooth()) {
                    toast("已通过蓝牙接收："
                            + intent.getStringExtra(LinkService.EXTRA_FILE_NAME));
                } else {
                    schedulePoll(0);
                }
            } else if (LinkService.ACTION_CAPS.equals(action)) {
                onCapabilityChanged(intent.getStringExtra(LinkService.EXTRA_DENIED));
            } else if (LinkService.ACTION_HISTORY.equals(action)) {
                // 历史对话框开着时刷新列表
                if (historyDialog != null && historyDialog.isShowing()) {
                    renderHistoryList();
                }
            }
        }
    };

    // ==================== 生命周期 ====================

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        // 主题必须在 setContentView 之前定好；切换主题后走 recreate()
        setTheme(AppTheme.themeRes(this));
        super.onCreate(savedInstanceState);
        AppLog.init(this);
        SecurePrefs.init(this);
        applyPalette();
        // 所有 HTTP 请求带上配对 token + 稳定设备 ID，电脑端据此绑定信任
        HttpApi.setToken(Prefs.getToken(this));
        HttpApi.setSigningKey(Prefs.getFrameKey(this));
        HttpApi.setDeviceId(DeviceIdentity.get(this));
        HttpApi.setUserAgent("hs-android-v2/" + getString(R.string.app_version));
        pollHandler = new Handler(Looper.getMainLooper(), this);
        polling = true;
        loadSeenState();
        buildUi();
        ensureMsgChannel();
        try {
            IntentFilter micFilter = new IntentFilter(
                    LinkService.ACTION_MIC_COMMAND);
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(micCommandReceiver, micFilter,
                        Context.RECEIVER_NOT_EXPORTED);
            } else {
                registerReceiver(micCommandReceiver, micFilter);
            }
        } catch (Exception ignored) {
        }
        AppTheme.applyActivity(this);

        watcher = new ClipboardWatcher(this, new ClipboardWatcher.Listener() {
            @Override
            public void onLocalClipboard(String text) {
                // 隐私同意 + PC 未拒绝，两者都满足才采集
                if (LinkService.canUseClipboard(MainActivity.this)) {
                    LinkService.sendClipboard(text);
                }
            }
        });

        // 未配对时直接把配对卡片显示出来
        if (!Prefs.getIp(this).isEmpty() && Prefs.getToken(this).isEmpty()
                && Prefs.isNeedPair(this)) {
            showPairBox(false);
        }

        requestNotificationPermission();
        refreshState();
        refreshLog();
        handleLaunchIntent(getIntent());

        if (PrivacyConsent.firstRunPending(this) && page != null) {
            page.post(new Runnable() {
                @Override
                public void run() {
                    showConsentDialog(true);
                }
            });
        }
    }

    /** 按当前主题取色，供所有界面元素使用 */
    private void applyPalette() {
        COLOR_TEXT = AppTheme.text(this);
        COLOR_SUB = AppTheme.sub(this);
        COLOR_OK = AppTheme.accent(this);
        COLOR_OK_GREEN = AppTheme.ok(this);
        COLOR_WARN = AppTheme.warn(this);
        COLOR_ERR = AppTheme.err(this);
        COLOR_BG = AppTheme.bg(this);
        COLOR_CARD = AppTheme.card(this);
        COLOR_DIVIDER = AppTheme.divider(this);
        COLOR_INPUT_BG = AppTheme.inputBg(this);
        COLOR_LOG_BG = AppTheme.logBg(this);
        COLOR_BUBBLE_MINE = AppTheme.bubbleMine(this);
        COLOR_SMALL_BTN = AppTheme.smallBtnBg(this);
        COLOR_ON_ACCENT = AppTheme.onAccent(this);
    }

    @Override
    protected void onStart() {
        super.onStart();
        IntentFilter f = new IntentFilter();
        f.addAction(AppLog.ACTION_LOG);
        f.addAction(LinkService.ACTION_STATE);
        f.addAction(LinkService.ACTION_TEXT);
        f.addAction(LinkService.ACTION_FILE);
        f.addAction(LinkService.ACTION_CAPS);
        f.addAction(LinkService.ACTION_HISTORY);
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(evtReceiver, f, Context.RECEIVER_NOT_EXPORTED);
            } else {
                registerReceiver(evtReceiver, f);
            }
            receiverRegistered = true;
        } catch (Exception ignored) {
        }
        refreshState();
        refreshLog();

        polling = true;
        schedulePoll(400);

        // Activity 可见期间才做局域网广播；onStop 立即停止
        LanDiscovery lan = LanDiscovery.get(this);
        lan.setListener(this);
        lan.start(this);
        lan.searchNow();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleLaunchIntent(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        syncWatcher();
        refreshState();
    }

    @Override
    protected void onPause() {
        resumed = false;
        syncWatcher();       // 退到后台立即摘掉监听：Android 10+ 后台读不到剪贴板
        super.onPause();
    }

    @Override
    protected void onStop() {
        // 轮询不停：退到后台后仍要靠它发现电脑新传来的文件并发系统通知。
        // 真正停止放在 onDestroy（Activity 被回收时）。
        if (receiverRegistered) {
            try {
                unregisterReceiver(evtReceiver);
            } catch (Exception ignored) {
            }
            receiverRegistered = false;
        }
        // 不可见就不再广播 ANNOUNCE（电脑 12 秒收不到即视为离线）
        LanDiscovery lan = LanDiscovery.get(this);
        lan.setListener(null);
        lan.stop();
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        polling = false;
        pendingConnectReq = null;
        releaseWifiJoin();
        try {
            unregisterReceiver(micCommandReceiver);
        } catch (Exception ignored) {
        }
        if (pollHandler != null) {
            pollHandler.removeCallbacksAndMessages(null);
            pollHandler = null;
        }
        LanDiscovery lan = LanDiscovery.get(this);
        lan.setListener(null);
        lan.stop();
        // C5：Activity 销毁时解绑回调并 join 录音线程，避免麦克风残留
        if (micSender != null) {
            try {
                micSender.stopAndJoin(2000);
            } catch (Exception ignored) {
            }
            micSender = null;
        }
        super.onDestroy();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_SCAN_QR) {
            if (resultCode == RESULT_OK && data != null) {
                handleQrText(data.getStringExtra(QrScanActivity.EXTRA_RESULT));
            }
            return;
        }
        if (requestCode != REQ_PICK_FILES || resultCode != RESULT_OK || data == null) {
            return;
        }
        List<Uri> uris = new ArrayList<>();
        ClipData clip = data.getClipData();
        if (clip != null) {
            for (int i = 0; i < clip.getItemCount(); i++) {
                Uri u = clip.getItemAt(i).getUri();
                if (u != null) {
                    uris.add(u);
                }
            }
        } else if (data.getData() != null) {
            uris.add(data.getData());
        }
        if (!uris.isEmpty()) {
            // 先放进待发送附件区：用户可以继续输入文字，点「发送」时一起发出
            addPendingFiles(uris);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_NOTIF_PERM && grantResults.length > 0
                && grantResults[0] != PackageManager.PERMISSION_GRANTED) {
            AppLog.add("通知权限被拒绝，前台服务通知可能不显示");
        } else if (requestCode == REQ_CAMERA_PERM) {
            if (grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                startQrScan();
            } else {
                toast("需要相机权限才能扫码");
            }
        } else if (requestCode == REQ_RECORD_AUDIO) {
            if (grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                startMic();
            } else {
                AppLog.add("麦克风权限被拒绝，手机麦克风不可用");
                dialog("需要录音权限",
                        "手机麦克风功能需要使用手机的「录音」权限。\n"
                                + "如果刚才选择了「不再询问」，请到：\n"
                                + "系统设置 → 应用 → 手机互传 → 权限 → 麦克风，手动开启。");
            }
        } else if (requestCode == REQ_BT_CONNECT) {
            if (grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                startBluetoothService();
            } else {
                AppLog.add("蓝牙权限被拒绝，应急通道不可用");
                toast("需要蓝牙权限才能使用应急通道");
            }
        } else if (requestCode == REQ_WIFI_JOIN) {
            boolean allGranted = grantResults.length > 0;
            for (int r : grantResults) {
                if (r != PackageManager.PERMISSION_GRANTED) {
                    allGranted = false;
                    break;
                }
            }
            if (allGranted) {
                joinPcHotspotThenConnect();
            } else {
                toast("未授予 Wi-Fi 权限，请在系统 Wi-Fi 中手动连接热点");
                AppLog.add("Wi-Fi 入网权限被拒绝");
                clearPendingWifi();
            }
        }
    }

    /** 扫码后启动前台服务，连接循环会自动改走蓝牙 RFCOMM */
    private void startBluetoothService() {
        try {
            boolean wasRunning = LinkService.isRunning();
            LinkService.start(this);
            AppLog.add("蓝牙应急通道已启用，正在连接 "
                    + Prefs.getBtName(this));
            if (wasRunning) {
                // 服务已在 Wi-Fi 上运行：稍后打断旧连接，让循环改读蓝牙配置。
                // 新启动的服务不能打断，否则会掐掉刚建立的蓝牙握手。
                new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {
                    @Override
                    public void run() {
                        LinkService.reconnectNow();
                    }
                }, 600);
            }
        } catch (Exception e) {
            AppLog.add("启动蓝牙服务失败：" + e.getMessage());
        }
        refreshState();
    }

    // ==================== UI 构建 ====================

    private void buildUi() {
        page = new ScrollView(this);
        page.setBackgroundColor(COLOR_BG);

        LinearLayout root = new LinearLayout(this);
        pageRoot = root;
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(14), dp(14), dp(14), dp(28));
        page.addView(root, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = label("合枢 HS · 手机互传", 20);
        title.setTypeface(null, Typeface.BOLD);
        title.setTextColor(COLOR_OK);
        title.setGravity(Gravity.CENTER_HORIZONTAL);
        root.addView(title, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // ---- 新内容提示条 ----
        tvNewBanner = new TextView(this);
        tvNewBanner.setTextSize(13);
        tvNewBanner.setTextColor(COLOR_ON_ACCENT);
        tvNewBanner.setGravity(Gravity.CENTER_VERTICAL);
        tvNewBanner.setPadding(dp(12), dp(9), dp(12), dp(9));
        tvNewBanner.setBackground(roundBg(COLOR_WARN));
        tvNewBanner.setVisibility(View.GONE);
        tvNewBanner.setOnClickListener(this);
        LinearLayout.LayoutParams bannerLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        bannerLp.bottomMargin = dp(10);
        root.addView(tvNewBanner, bannerLp);

        // ---- 麦克风录音提示条（常驻，防止用户不知道正在采音） ----
        tvMicBanner = new TextView(this);
        tvMicBanner.setText("● 麦克风正在录音 · 声音实时发送到电脑");
        tvMicBanner.setTextSize(13);
        tvMicBanner.setTextColor(COLOR_ON_ACCENT);
        tvMicBanner.setGravity(Gravity.CENTER_VERTICAL);
        tvMicBanner.setPadding(dp(12), dp(9), dp(12), dp(9));
        tvMicBanner.setBackground(roundBg(COLOR_ERR));
        tvMicBanner.setVisibility(View.GONE);
        LinearLayout.LayoutParams micBannerLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        micBannerLp.bottomMargin = dp(10);
        root.addView(tvMicBanner, micBannerLp);

        // ---- 连接卡片 ----
        LinearLayout connCard = card();
        tvStatus = label("状态：未连接", 17);
        tvStatus.setTypeface(null, Typeface.BOLD);
        tvStatus.setTextColor(COLOR_SUB);
        // 状态每秒都会随重连倒计时刷新：固定单行，避免文字变长换行把整页顶来顶去
        tvStatus.setSingleLine(true);
        tvStatus.setEllipsize(TextUtils.TruncateAt.END);
        tvPcName = label("电脑：—", 14);
        tvPcName.setSingleLine(true);
        tvPcName.setEllipsize(TextUtils.TruncateAt.END);
        tvAddr = label("地址：—", 14);
        // 第二行固定预留给「最近错误 / 权限限制」，没有内容时也占位，
        // 这样断线重连期间卡片高度恒定，下方内容不会上下跳动
        tvAddr.setLines(2);
        tvAddr.setEllipsize(TextUtils.TruncateAt.END);
        connCard.addView(tvStatus);
        connCard.addView(tvPcName);
        connCard.addView(tvAddr);

        // 被电脑踢下线后才出现；点击重新走一遍连接流程
        btnReconnect = button("重新连接");
        btnReconnect.setOnClickListener(this);
        btnReconnect.setVisibility(View.GONE);
        LinearLayout.LayoutParams recLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        recLp.topMargin = dp(6);
        connCard.addView(btnReconnect, recLp);

        TextView btnKeepAlive = smallButton("后台保活设置");
        btnKeepAlive.setOnClickListener(this);
        LinearLayout.LayoutParams kaLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        kaLp.topMargin = dp(6);
        connCard.addView(btnKeepAlive, kaLp);
        TextView kaHint = label("锁屏掉线？允许忽略电池优化与自启动", 11);
        kaHint.setTextColor(COLOR_SUB);
        connCard.addView(kaHint);

        root.addView(connCard);

        // ---- 扫码连接（最快捷：电脑上打开配对二维码，手机扫一下） ----
        btnScan = button("📷 扫码连接电脑");
        btnScan.setTextColor(0xFFFFFFFF);
        btnScan.setBackground(roundBg(COLOR_OK));
        btnScan.setOnClickListener(this);
        LinearLayout.LayoutParams scanLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        scanLp.bottomMargin = dp(10);
        root.addView(btnScan, scanLp);

        // ---- 第一排按钮 ----
        LinearLayout row1 = new LinearLayout(this);
        row1.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams rowLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rowLp.bottomMargin = dp(10);
        row1.setLayoutParams(rowLp);

        btnDiscover = button("自动发现");
        btnDiscover.setOnClickListener(this);
        row1.addView(btnDiscover, weight(1));

        Button btnManual = button("手动输入 IP");
        btnManual.setOnClickListener(this);
        row1.addView(btnManual, weightWithLeft(1));

        Button btnDisconnect = button("断开");
        btnDisconnect.setOnClickListener(this);
        row1.addView(btnDisconnect, weightWithLeft(1));

        root.addView(row1);

        // ---- 连接方式（无 Wi-Fi 时的兜底） ----
        Button btnTransport = button("连接方式（USB / 热点 / 蓝牙）");
        btnTransport.setOnClickListener(this);
        LinearLayout.LayoutParams trLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        trLp.bottomMargin = dp(10);
        root.addView(btnTransport, trLp);

        // ---- 配对卡片 ----
        pairBox = card();
        pairBox.setVisibility(View.GONE);
        pairBox.addView(label("输入电脑上显示的 6 位配对码（同网络可改用「自动发现」免输码）",
                13));
        LinearLayout pairRow = new LinearLayout(this);
        pairRow.setOrientation(LinearLayout.HORIZONTAL);
        etCode = new EditText(this);
        etCode.setHint("6 位访问码");
        etCode.setInputType(InputType.TYPE_CLASS_NUMBER);
        etCode.setTextSize(16);
        pairRow.addView(etCode, weight(1));
        btnPair = button("确认配对");
        btnPair.setOnClickListener(this);
        LinearLayout.LayoutParams pairBtnLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        pairBtnLp.leftMargin = dp(8);
        pairRow.addView(btnPair, pairBtnLp);
        pairBox.addView(pairRow);
        root.addView(pairBox);

        // ---- 会话卡片（文件 + 文字合并，像微信一样的单条时间线） ----
        convCard = card();

        LinearLayout convHead = new LinearLayout(this);
        convHead.setOrientation(LinearLayout.HORIZONTAL);
        convHead.setGravity(Gravity.CENTER_VERTICAL);
        TextView convTitle = label("💬 会话", 16);
        convTitle.setTypeface(null, Typeface.BOLD);
        convHead.addView(convTitle, weight(1));
        TextView btnConvRefresh = smallButton("刷新");
        btnConvRefresh.setOnClickListener(this);
        convHead.addView(btnConvRefresh);
        TextView btnConvClear = smallButton("清空");
        btnConvClear.setOnClickListener(this);
        LinearLayout.LayoutParams clearLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        clearLp.leftMargin = dp(6);
        convHead.addView(btnConvClear, clearLp);
        btnConvExpand = smallButton("展开");
        btnConvExpand.setOnClickListener(this);
        LinearLayout.LayoutParams expandLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        expandLp.leftMargin = dp(6);
        convHead.addView(btnConvExpand, expandLp);
        convCard.addView(convHead);

        TextView convHint = label("点文字复制 · 点文件预览 · 长按可删除", 11);
        convHint.setTextColor(COLOR_SUB);
        convCard.addView(convHint);

        // 消息区固定 380dp 高、内部滚动，避免把下面的输入栏顶走
        msgScroll = new ScrollView(this);
        msgScroll.setBackgroundColor(COLOR_INPUT_BG);
        msgScroll.setVerticalScrollBarEnabled(true);
        // 让消息区优先响应用户拖动，避免外层页面把滚动抢走
        msgScroll.setOnTouchListener(this);
        msgBox = new LinearLayout(this);
        msgBox.setOrientation(LinearLayout.VERTICAL);
        msgBox.setPadding(dp(6), dp(6), dp(6), dp(6));
        msgScroll.addView(msgBox, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams msgLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(380));
        msgLp.topMargin = dp(6);
        convCard.addView(msgScroll, msgLp);

        tvMsgHint = label("暂无消息，发一条试试", 12);
        tvMsgHint.setTextColor(COLOR_SUB);
        tvMsgHint.setGravity(Gravity.CENTER);
        tvMsgHint.setPadding(0, dp(20), 0, dp(20));
        msgBox.addView(tvMsgHint, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // 待发送附件区：选好文件先挂在这里，点「发送」时和文字合并成一条
        attachBox = new LinearLayout(this);
        attachBox.setOrientation(LinearLayout.VERTICAL);
        attachBox.setVisibility(View.GONE);
        LinearLayout.LayoutParams attachBoxLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        attachBoxLp.topMargin = dp(6);
        convCard.addView(attachBox, attachBoxLp);

        // 输入栏：多行输入 + 发送 + 选择文件
        LinearLayout inputBar = new LinearLayout(this);
        inputBar.setOrientation(LinearLayout.HORIZONTAL);
        inputBar.setGravity(Gravity.BOTTOM);
        LinearLayout.LayoutParams inputLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        inputLp.topMargin = dp(8);

        etInput = new EditText(this);
        etInput.setHint("输入消息…");
        etInput.setTextSize(14);
        etInput.setMinLines(2);
        etInput.setMaxLines(6);
        etInput.setGravity(Gravity.TOP | Gravity.START);
        etInput.setVerticalScrollBarEnabled(true);
        etInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        inputBar.addView(etInput, weight(1));

        Button btnSendMsg = button("发送");
        btnSendMsg.setOnClickListener(this);
        LinearLayout.LayoutParams sendLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(44));
        sendLp.leftMargin = dp(6);
        inputBar.addView(btnSendMsg, sendLp);

        TextView btnAttach = smallButton("📎");
        btnAttach.setTextSize(18);
        btnAttach.setPadding(dp(10), dp(8), dp(10), dp(8));
        btnAttach.setOnClickListener(this);
        LinearLayout.LayoutParams attachLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        attachLp.leftMargin = dp(6);
        inputBar.addView(btnAttach, attachLp);

        TextView btnFull = smallButton("全屏");
        btnFull.setOnClickListener(this);
        LinearLayout.LayoutParams fullLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        fullLp.leftMargin = dp(6);
        inputBar.addView(btnFull, fullLp);

        convCard.addView(inputBar, inputLp);
        root.addView(convCard);

        // ---- 手机麦克风卡片 ----
        LinearLayout micCard = card();
        TextView micTitle = label("🎤 手机麦克风", 16);
        micTitle.setTypeface(null, Typeface.BOLD);
        micCard.addView(micTitle);

        btnMic = button("🎤 开启手机麦克风");
        btnMic.setTextSize(17);
        btnMic.setOnClickListener(this);
        LinearLayout.LayoutParams micBtnLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(52));
        micBtnLp.topMargin = dp(6);
        micCard.addView(btnMic, micBtnLp);

        tvMicStatus = label("未开启", 14);
        tvMicStatus.setTextColor(COLOR_SUB);
        tvMicStat = label("已传输 0.0 秒 · 0 B", 12);
        tvMicStat.setTextColor(COLOR_SUB);
        micCard.addView(tvMicStatus);
        micCard.addView(tvMicStat);
        micCard.addView(label("说明：声音实时送到电脑，不保存文件。电脑上其它软件把麦克风"
                + "选成对应设备即可（无需装虚拟驱动）。", 11));
        root.addView(micCard);

        // ---- 同步开关卡片（放在会话下方，保持原有能力） ----
        LinearLayout swCard = card();
        swClip = new Switch(this);
        swClip.setText("剪贴板同步");
        swClip.setTextSize(15);
        swClip.setChecked(Prefs.isClipboardOn(this));
        swClip.setOnCheckedChangeListener(this);
        swCard.addView(swClip);
        swCard.addView(label("说明：Android 10 起系统禁止后台应用读取剪贴板，"
                + "只有本 App 停留在前台时才能自动同步手机剪贴板。", 11));

        swNotify = new Switch(this);
        swNotify.setText("通知转发");
        swNotify.setTextSize(15);
        swNotify.setChecked(Prefs.isNotifyOn(this));
        swNotify.setOnCheckedChangeListener(this);
        swCard.addView(swNotify);

        Button btnNotifSetting = button("打开「通知使用权」设置");
        btnNotifSetting.setOnClickListener(this);
        LinearLayout.LayoutParams nslp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        nslp.topMargin = dp(4);
        swCard.addView(btnNotifSetting, nslp);
        root.addView(swCard);

        // ---- 设置卡片：主题 / 隐私 / 剪贴板历史 / 已配对设备 ----
        LinearLayout setCard = card();
        TextView setTitle = label("⚙ 设置", 16);
        setTitle.setTypeface(null, Typeface.BOLD);
        setCard.addView(setTitle);

        btnTheme = smallButton(themeButtonText());
        btnTheme.setOnClickListener(this);
        setCard.addView(btnTheme);

        btnConsent = smallButton(consentButtonText());
        btnConsent.setOnClickListener(this);
        LinearLayout.LayoutParams consentLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        consentLp.topMargin = dp(6);
        setCard.addView(btnConsent, consentLp);

        btnHistory = smallButton("剪贴板历史");
        btnHistory.setOnClickListener(this);
        LinearLayout.LayoutParams histLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        histLp.topMargin = dp(6);
        setCard.addView(btnHistory, histLp);

        btnDevices = smallButton("已配对设备");
        btnDevices.setOnClickListener(this);
        LinearLayout.LayoutParams devLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        devLp.topMargin = dp(6);
        setCard.addView(btnDevices, devLp);

        setCard.addView(label("隐私项可随时撤回；撤回后立即停止采集并清空本地缓存。", 11));
        root.addView(setCard);

        // ---- 日志卡片 ----
        LinearLayout logCard = card();
        logCard.addView(label("事件日志（最近 50 条）", 13));
        logScroll = new ScrollView(this);
        LinearLayout.LayoutParams logLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(180));
        tvLog = new TextView(this);
        tvLog.setTextSize(11);
        tvLog.setTextColor(COLOR_TEXT);
        tvLog.setTypeface(Typeface.MONOSPACE);
        tvLog.setTextIsSelectable(true);
        tvLog.setPadding(dp(6), dp(6), dp(6), dp(6));
        logScroll.setBackgroundColor(COLOR_LOG_BG);
        logScroll.addView(tvLog, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        logCard.addView(logScroll, logLp);
        root.addView(logCard);

        setContentView(page);
        renderMessages();
    }

    // ==================== 统一事件分发 ====================

    @Override
    public void onClick(View v) {
        Object tag = v.getTag();
        // 关闭按钮：tag 是它要关闭的 Dialog
        if (tag instanceof Dialog) {
            try {
                ((Dialog) tag).dismiss();
            } catch (Exception ignored) {
            }
            return;
        }
        // 会话气泡：文字→复制，文件→预览
        if (tag instanceof HttpApi.MsgItem) {
            openMessage((HttpApi.MsgItem) tag);
            return;
        }
        // 剪贴板历史条目：单击复制回剪贴板
        if (tag instanceof ClipboardHistory.Item) {
            ClipboardHistory.Item it = (ClipboardHistory.Item) tag;
            if (it.text != null && !it.text.isEmpty()) {
                ClipboardWatcher.applyRemote(this, it.text);
                toast("已复制到剪贴板");
            }
            return;
        }
        // 待发送附件：点一下从列表里移除
        if (tag instanceof Integer) {
            int index = (Integer) tag;
            if (index >= 0 && index < pendingFiles.size()) {
                pendingFiles.remove(index);
                renderAttachBox();
            }
            return;
        }
        if (v == tvNewBanner) {
            openConversationFromBanner();
            return;
        }
        if (v == btnDiscover) {
            doDiscover();
        } else if (v == btnScan) {
            startQrScan();
        } else if (v == btnPair) {
            if (pendingV2Pair) {
                // v2 二维码已预注册 token：只建立连接，不再走网络配对
                pendingV2Pair = false;
                if (etCode != null) {
                    etCode.setEnabled(true);
                }
                connectNow();
            } else {
                doPair();
            }
        } else if (v == btnMic) {
            toggleMic();
        } else if (v instanceof Button) {
            // 其余无 tag 的普通按钮按文字区分，避免为每个按钮写匿名类
            CharSequence text = ((Button) v).getText();
            String s = text == null ? "" : text.toString();
            if ("手动输入 IP".equals(s)) {
                showManualDialog();
            } else if ("断开".equals(s)) {
                doDisconnect();
            } else if ("重新连接".equals(s)) {
                btnReconnect.setVisibility(View.GONE);
                connectNow();
            } else if ("发送".equals(s)) {
                sendTextNow();
            } else if ("打开「通知使用权」设置".equals(s)) {
                openNotificationAccess();
            }
        } else if (v instanceof TextView) {
            CharSequence text = ((TextView) v).getText();
            String s = text == null ? "" : text.toString();
            if ("刷新".equals(s)) {
                schedulePoll(0);
            } else if ("清空".equals(s)) {
                confirmClearMessages();
            } else if ("展开".equals(s) || "收起".equals(s)) {
                toggleConversationExpand();
            } else if ("📎".equals(s)) {
                pickFiles();
            } else if ("全屏".equals(s)) {
                showFullEditor();
            } else if ("后台保活设置".equals(s)) {
                showKeepAliveDialog();
            } else if ("连接方式（USB / 热点 / 蓝牙）".equals(s)) {
                showTransportDialog();
            } else if ("剪贴板历史".equals(s)) {
                showClipboardHistory();
            } else if ("已配对设备".equals(s)) {
                showTrustedDevices();
            } else if (s.startsWith("主题：")) {
                toggleTheme();
            } else if (s.startsWith("隐私与同意")) {
                showConsentDialog(false);
            }
        }
    }

    @Override
    public void onCheckedChanged(CompoundButton buttonView, boolean isChecked) {
        if (buttonView == swClip) {
            if (isChecked && !PrivacyConsent.isGranted(this, PrivacyConsent.CLIPBOARD)) {
                swClip.setChecked(false);
                toast("请先在「隐私与同意」里允许剪贴板同步");
                showConsentDialog(false);
                return;
            }
            PrivacyConsent.setGranted(this, PrivacyConsent.CLIPBOARD, isChecked);
            syncWatcher();
            AppLog.add(isChecked ? "剪贴板同步已开启（仅 App 在前台时生效）" : "剪贴板同步已关闭");
        } else if (buttonView == swNotify) {
            if (isChecked && !PrivacyConsent.isGranted(this, PrivacyConsent.NOTIFICATIONS)) {
                swNotify.setChecked(false);
                toast("请先在「隐私与同意」里允许通知转发");
                showConsentDialog(false);
                return;
            }
            PrivacyConsent.setGranted(this, PrivacyConsent.NOTIFICATIONS, isChecked);
            if (isChecked && !hasNotificationAccess()) {
                toast("请先授予「通知使用权」");
                openNotificationAccess();
            }
            AppLog.add(isChecked ? "通知转发已开启" : "通知转发已关闭");
        }
    }

    /** 长按：文件气泡弹「预览 / 下载到手机 / 取消」，文字气泡弹「复制 / 取消」 */
    @Override
    public boolean onLongClick(View v) {
        Object tag = v.getTag();
        if (tag instanceof HttpApi.MsgItem) {
            showMessageActions((HttpApi.MsgItem) tag);
            return true;
        }
        // 长按历史条目：置顶 / 取消置顶（同时通知电脑）
        if (tag instanceof ClipboardHistory.Item) {
            ClipboardHistory.Item it = (ClipboardHistory.Item) tag;
            boolean next = !it.pinned;
            LinkService.pinClipboard(it.id, next);
            toast(next ? "已置顶" : "已取消置顶");
            renderHistoryList();
            return true;
        }
        return false;
    }

    /** 消息区触摸时禁止外层页面拦截手势，保证内层可以独立滚动 */
    @Override
    public boolean onTouch(View v, MotionEvent event) {
        if (v == msgScroll && v.getParent() != null) {
            int action = event.getActionMasked();
            if (action == MotionEvent.ACTION_DOWN
                    || action == MotionEvent.ACTION_MOVE) {
                v.getParent().requestDisallowInterceptTouchEvent(true);
            } else if (action == MotionEvent.ACTION_UP
                    || action == MotionEvent.ACTION_CANCEL) {
                v.getParent().requestDisallowInterceptTouchEvent(false);
            }
        }
        return false;
    }

    /** 全屏编辑 / 会话气泡操作对话框 / 电脑连接请求的选项回调 */
    @Override
    public void onClick(DialogInterface dialog, int which) {
        if (pendingConnectReq != null
                && (which == DialogInterface.BUTTON_POSITIVE
                || which == DialogInterface.BUTTON_NEGATIVE)) {
            final LanDiscovery.ConnectRequest req = pendingConnectReq;
            pendingConnectReq = null;
            LanDiscovery lan = LanDiscovery.get(this);
            if (which == DialogInterface.BUTTON_POSITIVE) {
                lan.acceptRequest(req);
                if (tvStatus != null) {
                    tvStatus.setText("状态：等待电脑下发凭据…");
                    tvStatus.setTextColor(COLOR_WARN);
                }
                AppLog.add("已允许电脑「" + req.pcName + "」连接，等待电脑确认…");
            } else {
                lan.denyRequest(req, "手机端拒绝了连接");
                AppLog.add("已拒绝电脑「" + req.pcName + "」的连接请求");
                toast("已拒绝");
            }
            return;
        }
        if (etFullEdit != null) {
            EditText ed = etFullEdit;
            etFullEdit = null;
            tvFullCount = null;
            if (which == DialogInterface.BUTTON_POSITIVE && etInput != null) {
                // 只写回输入框，不自动发送
                etInput.setText(ed.getText().toString());
                etInput.setSelection(etInput.getText().length());
            }
            return;
        }
        if (dialogMsg == null) {
            return;
        }
        HttpApi.MsgItem m = dialogMsg;
        dialogMsg = null;
        if ("mixed".equals(m.kind)) {
            boolean hasText = m.text != null && !m.text.isEmpty();
            if (hasText && which == 0) {
                copyMessage(m);
            } else if ((hasText && which == 1) || (!hasText && which == 0)) {
                deleteMessageOnServer(m);
            }
            return;
        }
        if ("file".equals(m.kind)) {
            if (which == 0) {
                previewFile(toFileItem(m));
            } else if (which == 1) {
                downloadFile(m.name);
            } else if (which == 2) {
                deleteMessageOnServer(m);
            }
        } else if (which == 0) {
            copyMessage(m);
        } else if (which == 1) {
            deleteMessageOnServer(m);
        }
    }

    @Override
    public boolean handleMessage(Message msg) {
        if (msg.what == MSG_POLL) {
            startPoll();
            return true;
        }
        if (msg.what == MSG_UI_POLL) {
            pollInFlight = false;
            if (!LinkService.isConnected()) {
                // 已经断开：丢弃这一轮结果，也不再排队
                pendingMsgs = null;
                pendingMsgsOk = false;
                stopPolling();
                return true;
            }
            applyPollResult();
            if (pollQueued) {
                pollQueued = false;
                schedulePoll(0);
            } else {
                schedulePoll(POLL_INTERVAL);
            }
            return true;
        }
        if (msg.what == MSG_UI_SEND) {
            applySendResult();
            return true;
        }
        if (msg.what == MSG_SCROLL) {
            try {
                msgScroll.fullScroll(View.FOCUS_DOWN);
            } catch (Exception ignored) {
            }
            return true;
        }
        if (msg.what == MSG_LAN_REQ) {
            Object o = msg.obj;
            if (o instanceof LanDiscovery.ConnectRequest) {
                showConnectRequest((LanDiscovery.ConnectRequest) o);
            }
            return true;
        }
        if (msg.what == MSG_LAN_READY) {
            Object o = msg.obj;
            if (o instanceof LanDiscovery.Computer) {
                String token = msg.getData() == null
                        ? "" : msg.getData().getString("token", "");
                applyPcReady((LanDiscovery.Computer) o, token);
            }
            return true;
        }
        if (msg.what == MSG_LAN_DENY) {
            applyPcDenied(msg.obj == null ? "" : msg.obj.toString());
            return true;
        }
        if (msg.what == MSG_LAN_TIMEOUT) {
            applyRequestTimeout();
            return true;
        }
        if (msg.what == MSG_SEARCH_DONE) {
            onSearchFinished();
            return true;
        }
        return false;
    }

    // ==================== LanDiscovery 回调（后台线程 -> 主线程） ====================

    @Override
    public void onPcConnectRequest(LanDiscovery.ConnectRequest request) {
        Handler h = pollHandler;
        if (h == null) {
            return;
        }
        Message m = h.obtainMessage(MSG_LAN_REQ);
        m.obj = request;
        h.sendMessage(m);
    }

    @Override
    public void onPcReady(LanDiscovery.Computer pc, String token) {
        Handler h = pollHandler;
        if (h == null) {
            return;
        }
        Message m = h.obtainMessage(MSG_LAN_READY);
        m.obj = pc;
        Bundle b = new Bundle();
        b.putString("token", token == null ? "" : token);
        m.setData(b);
        h.sendMessage(m);
    }

    @Override
    public void onPcDenied(String reqId, String reason) {
        Handler h = pollHandler;
        if (h == null) {
            return;
        }
        Message m = h.obtainMessage(MSG_LAN_DENY);
        m.obj = reason;
        h.sendMessage(m);
    }

    @Override
    public void onRequestTimeout(String reqId) {
        Handler h = pollHandler;
        if (h == null) {
            return;
        }
        h.sendEmptyMessage(MSG_LAN_TIMEOUT);
    }

    // ==================== 视图小工具 ====================

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density + 0.5f);
    }

    private TextView label(String text, int sp) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextSize(sp);
        tv.setTextColor(COLOR_TEXT);
        tv.setPadding(0, dp(4), 0, dp(4));
        tv.setLineSpacing(dp(2), 1f);
        return tv;
    }

    private Button button(String text) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(14);
        return b;
    }

    /** 白底圆角卡片 */
    private LinearLayout card() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        l.setPadding(dp(14), dp(10), dp(14), dp(12));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(COLOR_CARD);
        bg.setCornerRadius(dp(10));
        l.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.bottomMargin = dp(10);
        l.setLayoutParams(lp);
        return l;
    }

    private LinearLayout.LayoutParams weight(float w) {
        return new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, w);
    }

    private LinearLayout.LayoutParams weightWithLeft(float w) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, w);
        lp.leftMargin = dp(8);
        return lp;
    }

    /** 浅蓝底的小号文字按钮（比系统 Button 紧凑很多，适合卡片内的操作） */
    private TextView smallButton(String text) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextSize(12);
        tv.setTextColor(COLOR_OK);
        tv.setPadding(dp(10), dp(5), dp(10), dp(5));
        tv.setGravity(Gravity.CENTER);
        tv.setBackground(roundBg(COLOR_SMALL_BTN));
        tv.setClickable(true);
        return tv;
    }

    private GradientDrawable roundBg(int color) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(color);
        g.setCornerRadius(dp(6));
        return g;
    }

    // ==================== 文件类型辅助 ====================

    private static String typeOf(HttpApi.FileItem f) {
        return (f == null || f.type == null || f.type.isEmpty()) ? "other" : f.type;
    }

    private static String typeLabel(String type) {
        if ("image".equals(type)) {
            return "图片";
        }
        if ("video".equals(type)) {
            return "视频";
        }
        if ("audio".equals(type)) {
            return "音频";
        }
        if ("text".equals(type)) {
            return "文本";
        }
        if ("pdf".equals(type)) {
            return "PDF";
        }
        return "其他";
    }

    private static String sizeOf(HttpApi.FileItem f) {
        if (f.sizeText != null && !f.sizeText.isEmpty()) {
            return f.sizeText;
        }
        return formatSize(f.size);
    }

    private static String formatSize(long bytes) {
        if (bytes < 1024) {
            return bytes + " B";
        }
        if (bytes < 1024 * 1024) {
            return String.format(Locale.US, "%.1f KB", bytes / 1024.0);
        }
        if (bytes < 1024L * 1024 * 1024) {
            return String.format(Locale.US, "%.1f MB", bytes / (1024.0 * 1024.0));
        }
        return String.format(Locale.US, "%.2f GB", bytes / (1024.0 * 1024.0 * 1024.0));
    }

    /** 中间省略的超长文件名，保证能看到扩展名 */
    private static String ellipsizeMiddle(String name, int max) {
        if (name == null) {
            return "";
        }
        if (name.length() <= max) {
            return name;
        }
        int head = max * 2 / 3;
        int tail = max - head - 1;
        if (tail < 1) {
            tail = 1;
        }
        return name.substring(0, head) + "…" + name.substring(name.length() - tail);
    }

    // ==================== 状态刷新 ====================

    private void refreshState() {
        if (tvStatus == null) {
            return;
        }
        int st = LinkService.getState();

        String statusText;
        int statusColor;
        if (LinkService.isConnected()) {
            statusText = LinkService.isBluetooth()
                    ? "状态：已连接（蓝牙应急）" : "状态：已连接";
            statusColor = COLOR_OK_GREEN;
        } else if (st == LinkService.STATE_RECONNECTING) {
            // 只显示倒计时，不再拼「第 N 次」：文字越短越不容易换行，
            // 重连次数在事件日志里完整保留
            int sec = LinkService.getReconnectRemainSec();
            statusText = sec > 0
                    ? "状态：重连中 · " + sec + " 秒后重试" : "状态：重连中…";
            statusColor = COLOR_ERR;
        } else if (st == LinkService.STATE_CONNECTING || LinkService.isRunning()) {
            statusText = "状态：连接中…";
            statusColor = COLOR_WARN;
        } else {
            statusText = "状态：未连接";
            statusColor = COLOR_SUB;
        }
        // 文本/颜色没变就不动控件，避免无意义的 requestLayout
        if (!statusText.contentEquals(tvStatus.getText())) {
            tvStatus.setText(statusText);
        }
        if (tvStatus.getCurrentTextColor() != statusColor) {
            tvStatus.setTextColor(statusColor);
        }

        // 麦克风录音时顶部常驻红色提示条，避免用户不知道正在采音
        if (tvMicBanner != null) {
            int vis = LinkService.isMicActive() ? View.VISIBLE : View.GONE;
            if (tvMicBanner.getVisibility() != vis) {
                tvMicBanner.setVisibility(vis);
            }
        }

        String pc = LinkService.getServerName();
        if (pc == null || pc.isEmpty()) {
            pc = Prefs.getPcName(this);
        }
        String pcText = "电脑：" + (pc == null || pc.isEmpty() ? "—" : pc);
        if (!pcText.contentEquals(tvPcName.getText())) {
            tvPcName.setText(pcText);
        }

        String ip = Prefs.getIp(this);
        String addrLine;
        if (LinkService.isBluetooth()) {
            String btName = Prefs.getBtName(this);
            addrLine = "地址：蓝牙" + (btName == null || btName.isEmpty()
                    ? "通道" : " · " + btName);
        } else {
            addrLine = "地址：" + (ip.isEmpty() ? "—" : ip + ":" + Prefs.getPort(this));
        }
        String err = LinkService.getLastError();
        String note = "";
        if (!LinkService.isConnected() && err != null && !err.isEmpty()) {
            note = "最近错误：" + err;
        } else {
            String capNotice = LinkService.getCapabilityNotice();
            if (capNotice != null && !capNotice.isEmpty()) {
                note = "限制：" + capNotice;
            }
        }
        String addrText = addrLine + "\n" + note;
        if (!addrText.contentEquals(tvAddr.getText())) {
            tvAddr.setText(addrText);
        }

        // 已连上就收起「重新连接」；被踢下线的状态则重新显示出来
        if (btnReconnect != null) {
            int vis = View.GONE;
            if (!LinkService.isConnected() && err != null && err.contains("已被电脑断开")) {
                vis = View.VISIBLE;
            }
            if (btnReconnect.getVisibility() != vis) {
                btnReconnect.setVisibility(vis);
            }
        }
    }

    private void refreshLog() {
        if (tvLog == null) {
            return;
        }
        List<String> lines = AppLog.snapshot();
        if (lines.isEmpty()) {
            tvLog.setText("暂无事件");
            return;
        }
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < lines.size(); i++) {
            sb.append(lines.get(i));
            if (i != lines.size() - 1) {
                sb.append('\n');
            }
        }
        tvLog.setText(sb.toString());
        logScroll.post(new Runnable() {
            @Override
            public void run() {
                logScroll.fullScroll(View.FOCUS_DOWN);
            }
        });
    }

    // ==================== 剪贴板 ====================

    /**
     * 只在 Activity 处于前台时挂载监听。
     * 这是 Android 10+ 的系统限制：后台 App 无法读取剪贴板，
     * 前台服务也不豁免，所以不要试图在 Service 里一直挂着。
     */
    private void syncWatcher() {
        if (watcher == null) {
            return;
        }
        if (resumed && Prefs.isClipboardOn(this) && LinkService.canUseClipboard(this)) {
            watcher.attach();
        } else {
            watcher.detach();
        }
    }

    // ==================== 发现 / 连接 ====================

    /** 打开应用内扫码；没有相机权限时先申请。 */
    private void startQrScan() {
        if (checkSelfPermission(Manifest.permission.CAMERA)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.CAMERA},
                    REQ_CAMERA_PERM);
            return;
        }
        try {
            startActivityForResult(new Intent(this, QrScanActivity.class), REQ_SCAN_QR);
        } catch (Exception e) {
            toast("无法打开相机：" + e.getMessage());
        }
    }

    /** 扫码结果：只接受 heshu://pair / cmlink://pair 深链。 */
    private void handleQrText(String text) {
        if (text == null) {
            return;
        }
        String raw = text.trim();
        if (raw.isEmpty()) {
            return;
        }
        Uri uri = Uri.parse(raw);
        String scheme = uri.getScheme();
        if ("heshu".equalsIgnoreCase(scheme) || "cmlink".equalsIgnoreCase(scheme)) {
            handleLaunchIntent(new Intent(Intent.ACTION_VIEW, uri));
            if (pendingV2Pair) {
                // 用户主动扫的就是配对二维码，直接建立连接，省掉再点一次「确认」
                pendingV2Pair = false;
                if (pairBox != null) {
                    pairBox.setVisibility(View.GONE);
                }
                toast("已读取配对信息，正在连接…");
                connectNow();
            }
            return;
        }
        if (raw.startsWith("http://") || raw.startsWith("https://")) {
            final Uri web = Uri.parse(raw);
            // 浏览器 / App 共用二维码：地址的 #hs? 片段里带着 v2 配对凭据。
            // 相机扫时浏览器会忽略片段直接打开网页；App 扫时在这里识别并配对。
            // 某些扫码器会把 # 编码成 %23，这里直接按原始文本兜底提取一次。
            String frag = "";
            int hash = raw.indexOf("#hs?");
            if (hash >= 0) {
                frag = raw.substring(hash + 1);
            } else {
                String decoded = Uri.decode(raw);
                hash = decoded.indexOf("#hs?");
                if (hash >= 0) {
                    frag = decoded.substring(hash + 1);
                }
            }
            if (frag.startsWith("hs?")) {
                String host = web.getHost();
                int port = web.getPort();
                if (port <= 0) {
                    port = 80;
                }
                Uri pair = Uri.parse("heshu://pair?" + frag.substring(3)
                        + "&ip=" + Uri.encode(host == null ? "" : host)
                        + "&port=" + port);
                handleLaunchIntent(new Intent(Intent.ACTION_VIEW, pair));
                if (pendingV2Pair) {
                    pendingV2Pair = false;
                    if (pairBox != null) {
                        pairBox.setVisibility(View.GONE);
                    }
                    toast("已读取配对信息，正在连接…");
                    connectNow();
                }
                return;
            }
            final String host = web.getHost();
            final int port = web.getPort() > 0 ? web.getPort() : 80;
            // 片段被扫码器丢掉时，已配对的手机仍然可以直接连这台电脑，
            // 不再一律跳浏览器（这是共用二维码最容易踩的坑）。
            if (isValidPrivateIp(host) && !Prefs.getToken(this).isEmpty()) {
                AppTheme.builder(this)
                        .setTitle("连接这台电脑？")
                        .setMessage("二维码指向电脑 " + host + ":" + port + "。\n\n"
                                + "可以直接用 App 连接；也可以改用浏览器打开网页版。")
                        .setPositiveButton("连接电脑", new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface d, int which) {
                                Prefs.setIp(MainActivity.this, host);
                                Prefs.setPort(MainActivity.this, port);
                                Prefs.setPcName(MainActivity.this, host);
                                connectNow();
                            }
                        })
                        .setNeutralButton("浏览器打开", new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface d, int which) {
                                openBrowser(web);
                            }
                        })
                        .setNegativeButton("取消", null)
                        .show();
                return;
            }
            AppTheme.builder(this)
                    .setTitle("这是电脑网页地址")
                    .setMessage("这个二维码用于手机浏览器传文件。\n"
                            + "是否用浏览器打开？\n\n"
                            + "App 连接请用 App 首页的「扫码连接电脑」扫同一个二维码。")
                    .setPositiveButton("用浏览器打开", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface d, int which) {
                            openBrowser(web);
                        }
                    })
                    .setNegativeButton("取消", null)
                    .show();
            return;
        }
        toast("不是合枢 HS 的配对二维码");
    }

    private void openBrowser(Uri web) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, web));
        } catch (Exception e) {
            toast("没有可用浏览器");
        }
    }

    /**
     * 搜索按钮：触发 LanDiscovery 立即广播，2.5 秒后读它的电脑列表。
     * 同一时间只有 LanDiscovery 一套绑定 47777 的实现。
     */
    private void doDiscover() {
        if (LinkService.isConnected()) {
            toast("已连接电脑，如需切换请先断开");
            return;
        }
        btnDiscover.setEnabled(false);
        tvStatus.setText("状态：正在搜索同一 Wi-Fi 的电脑…");
        tvStatus.setTextColor(COLOR_WARN);
        AppLog.add("开始局域网搜索…");

        LanDiscovery lan = LanDiscovery.get(this);
        lan.setListener(this);
        lan.start(this);
        lan.searchNow();
        if (pollHandler != null) {
            pollHandler.removeMessages(MSG_SEARCH_DONE);
            pollHandler.sendEmptyMessageDelayed(MSG_SEARCH_DONE, SEARCH_WAIT_MS);
        }
    }

    /** 搜索等待结束 */
    private void onSearchFinished() {
        if (btnDiscover != null) {
            btnDiscover.setEnabled(true);
        }
        refreshState();
        List<LanDiscovery.Computer> found = LanDiscovery.get(this).getComputers();
        if (found.isEmpty()) {
            AppLog.add("未发现电脑");
            dialog("未发现电脑",
                    "请确认：\n1. 电脑端已启动「手机互传」服务\n"
                            + "2. 手机与电脑连接同一个 Wi-Fi（同一网络免输入配对码）\n"
                            + "3. 路由器未开启 AP 隔离/访客网络\n\n"
                            + "如果手机和电脑不在同一个网络，请改用「手动输入 IP」，"
                            + "并输入电脑上显示的配对码。");
        } else {
            AppLog.add("发现 " + found.size() + " 台电脑");
            showDeviceDialog(found);
        }
    }

    private void showDeviceDialog(final List<LanDiscovery.Computer> devices) {
        String[] names = new String[devices.size()];
        for (int i = 0; i < devices.size(); i++) {
            names[i] = devices.get(i).label();
        }
        AppTheme.builder(this)
                .setTitle("选择要连接的电脑（同一 Wi-Fi 免输码）")
                .setItems(names, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        connectToPc(devices.get(which));
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    /** 选中列表里的电脑：发 CONNECT_REQ，等电脑确认后自动连接 */
    private void connectToPc(LanDiscovery.Computer pc) {
        if (pc == null) {
            return;
        }
        LanDiscovery lan = LanDiscovery.get(this);
        lan.setListener(this);
        boolean ok = lan.requestConnect(pc);
        if (ok) {
            tvStatus.setText("状态：等待电脑确认…");
            tvStatus.setTextColor(COLOR_WARN);
            AppLog.add("已请求连接「" + (pc.name == null || pc.name.isEmpty() ? pc.ip : pc.name)
                    + "」，等待电脑确认…");
            toast("等待电脑确认…");
        } else if (lan.isWaiting()) {
            toast("正在等待电脑确认…");
        } else {
            AppLog.add("连接请求发送失败");
            toast("连接请求发送失败，请重试");
        }
    }

    /** 电脑在弹框里允许 / 拒绝后，电脑回 ACCEPT（手机发起）或 TOKEN（电脑发起） */
    private void showConnectRequest(final LanDiscovery.ConnectRequest req) {
        if (req == null) {
            return;
        }
        if (LinkService.isConnected()) {
            LanDiscovery.get(this).denyRequest(req, "手机已连接");
            return;
        }
        if (pendingConnectReq != null) {
            // 同一时间只处理一个确认框
            LanDiscovery.get(this).denyRequest(req, "手机端正在处理其它连接请求");
            return;
        }
        pendingConnectReq = req;
        try {
            AppTheme.builder(this)
                    .setTitle("连接请求")
                    .setMessage("电脑「" + (req.pcName == null || req.pcName.isEmpty()
                            ? req.ip : req.pcName) + "」请求连接，是否允许？")
                    .setPositiveButton("允许", this)
                    .setNegativeButton("拒绝", this)
                    .setCancelable(false)
                    .show();
        } catch (Exception e) {
            pendingConnectReq = null;
            toast("无法弹出连接确认框");
            return;
        }
        AppLog.add("电脑「" + req.pcName + "」请求连接，等待确认…");
    }

    /** 拿到 token / grant_code：保存配置后直接连接（不再弹配对码） */
    private void applyPcReady(final LanDiscovery.Computer pc, String token) {
        if (pc == null) {
            return;
        }
        if (token != null && !token.isEmpty()) {
            savePcAndConnect(pc, token, null);
            return;
        }
        final String grantCode = pc.grantCode == null ? "" : pc.grantCode;
        if (grantCode.isEmpty()) {
            toast("电脑未返回配对凭据，请重试");
            return;
        }
        toast("电脑已同意，正在换取配对凭据…");
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    final HttpApi.PairResult res = HttpApi.pairGrant(
                            pc.ip, pc.port, grantCode, Prefs.getDeviceName(MainActivity.this));
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            if (!res.ok) {
                                String msg = res.error == null || res.error.isEmpty()
                                        ? "配对失败，请重试" : res.error;
                                AppLog.add("自动发现配对失败：" + msg);
                                toast(msg);
                                return;
                            }
                            savePcAndConnect(pc, res.token, res);
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            AppLog.add("自动发现配对异常：" + e.getMessage());
                            toast("配对失败，请重试");
                        }
                    });
                }
            }
        }, "hs-grant-pair").start();
    }

    private void savePcAndConnect(LanDiscovery.Computer pc, String token,
                                  HttpApi.PairResult cred) {
        Prefs.setIp(this, pc.ip);
        Prefs.setPort(this, pc.port);
        Prefs.setPcName(this, pc.name == null ? "" : pc.name);
        if (cred != null) {
            Prefs.setPairCredentials(this, token, cred.key, cred.nonce, cred.udpSecret);
            HttpApi.setSigningKey(cred.key);
            LanDiscovery.get(this).reloadUdpKey(this);
        } else {
            Prefs.setToken(this, token);
        }
        Prefs.setNeedPair(this, false);
        HttpApi.setToken(token);
        AppLog.add("电脑「" + (pc.name == null || pc.name.isEmpty() ? pc.ip : pc.name)
                + "」已同意连接，正在建立长连接…");
        toast("电脑已同意，正在连接…");
        refreshState();
        connectNow();
    }

    /** 电脑拒绝了本机的请求 */
    private void applyPcDenied(String reason) {
        refreshState();
        String msg = reason == null || reason.isEmpty() ? "电脑端拒绝了连接" : reason;
        AppLog.add(msg);
        toast(msg);
        if (tvStatus != null && !LinkService.isConnected()) {
            tvStatus.setText("状态：未连接");
            tvStatus.setTextColor(COLOR_SUB);
        }
        if (btnDiscover != null) {
            btnDiscover.setEnabled(true);
        }
    }

    /** 45 秒内电脑没确认 */
    private void applyRequestTimeout() {
        refreshState();
        AppLog.add("等待电脑确认超时，请重试");
        toast("等待电脑确认超时，请重试");
        if (btnDiscover != null) {
            btnDiscover.setEnabled(true);
        }
        if (tvStatus != null && !LinkService.isConnected()) {
            tvStatus.setText("状态：未连接");
            tvStatus.setTextColor(COLOR_SUB);
        }
    }

    private void showPairBox(boolean focus) {
        pairBox.setVisibility(View.VISIBLE);
        if (focus) {
            etCode.requestFocus();
        }
    }

    private void connectNow() {
        // 二维码里带了 PC 热点凭据：先自动加入热点，再连接
        if (!pendingWifiSsid.isEmpty()) {
            joinPcHotspotThenConnect();
            return;
        }
        connectNowDirect();
    }

    /** 扫码后自动加入 PC 热点（Android 10+），成功后再走正常连接流程 */
    private void joinPcHotspotThenConnect() {
        final String ssid = pendingWifiSsid;
        final String pwd = pendingWifiPwd;
        if (ssid.isEmpty()) {
            connectNowDirect();
            return;
        }
        // 已经连在该热点上：直接连接
        try {
            WifiManager wm = (WifiManager) getApplicationContext()
                    .getSystemService(Context.WIFI_SERVICE);
            WifiInfo wi = wm == null ? null : wm.getConnectionInfo();
            String cur = wi == null ? null : wi.getSSID();
            if (cur != null && cur.length() > 2
                    && cur.startsWith("\"") && cur.endsWith("\"")) {
                cur = cur.substring(1, cur.length() - 1);
            }
            if (ssid.equals(cur)) {
                AppLog.add("已连接 PC 热点 " + ssid + "，直接连接电脑");
                clearPendingWifi();
                connectNowDirect();
                return;
            }
        } catch (Exception ignored) {
        }
        if (Build.VERSION.SDK_INT < 29) {
            clearPendingWifi();
            toast("请先在系统 Wi-Fi 中连接「" + ssid + "」，再点连接");
            connectNowDirect();
            return;
        }
        List<String> need = new ArrayList<>();
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                != PackageManager.PERMISSION_GRANTED) {
            need.add(Manifest.permission.ACCESS_FINE_LOCATION);
            // Android 12+ 要求 FINE 与 COARSE 一起申请，否则系统直接忽略
            need.add(Manifest.permission.ACCESS_COARSE_LOCATION);
        }
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission("android.permission.NEARBY_WIFI_DEVICES")
                != PackageManager.PERMISSION_GRANTED) {
            need.add("android.permission.NEARBY_WIFI_DEVICES");
        }
        if (!need.isEmpty()) {
            requestPermissions(need.toArray(new String[0]), REQ_WIFI_JOIN);
            return;
        }
        try {
            final ConnectivityManager cm = (ConnectivityManager)
                    getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) {
                clearPendingWifi();
                connectNowDirect();
                return;
            }
            releaseWifiJoin();
            WifiNetworkSpecifier spec = new WifiNetworkSpecifier.Builder()
                    .setSsid(ssid)
                    .setWpa2Passphrase(pwd)
                    .build();
            NetworkRequest req = new NetworkRequest.Builder()
                    .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                    .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .setNetworkSpecifier(spec)
                    .build();
            wifiJoinCallback = new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    wifiJoinNetwork = network;
                    try {
                        cm.bindProcessToNetwork(network);
                    } catch (Exception ignored) {
                    }
                    AppLog.add("已加入 PC 热点 " + ssid);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            clearPendingWifi();
                            toast("已连接 PC 热点，正在连接电脑…");
                            connectNowDirect();
                        }
                    });
                }

                @Override
                public void onUnavailable() {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            AppLog.add("加入 PC 热点失败：" + ssid);
                            toast("无法自动加入热点「" + ssid + "」，请在系统 Wi-Fi 里手动连接");
                            clearPendingWifi();
                            connectNowDirect();
                        }
                    });
                }

                @Override
                public void onLost(Network network) {
                    wifiJoinNetwork = null;
                    try {
                        cm.bindProcessToNetwork(null);
                    } catch (Exception ignored) {
                    }
                }
            };
            toast("正在加入 PC 热点「" + ssid + "」…");
            AppLog.add("请求加入 PC 热点 " + ssid);
            cm.requestNetwork(req, wifiJoinCallback, 30000);
        } catch (Exception e) {
            AppLog.add("加入 PC 热点失败：" + e.getMessage());
            clearPendingWifi();
            connectNowDirect();
        }
    }

    private void clearPendingWifi() {
        pendingWifiSsid = "";
        pendingWifiPwd = "";
    }

    /** 取消热点网络绑定并释放系统回调 */
    private void releaseWifiJoin() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    getSystemService(Context.CONNECTIVITY_SERVICE);
            if (wifiJoinCallback != null && cm != null) {
                try {
                    cm.unregisterNetworkCallback(wifiJoinCallback);
                } catch (Exception ignored) {
                }
                try {
                    cm.bindProcessToNetwork(null);
                } catch (Exception ignored) {
                }
            }
        } catch (Exception ignored) {
        }
        wifiJoinCallback = null;
        wifiJoinNetwork = null;
    }

    private void connectNowDirect() {
        String ip = Prefs.getIp(this);
        if (ip == null || ip.isEmpty()) {
            toast("请先选择或输入电脑地址");
            return;
        }
        pairBox.setVisibility(View.GONE);
        AppLog.add("正在连接 " + ip + ":" + Prefs.getPort(this) + " …");
        if (LinkService.isRunning()) {
            // 已经在连别的电脑：先停掉旧实例，稍后按新配置重新拉起
            LinkService.stop(this);
            pairBox.postDelayed(new Runnable() {
                @Override
                public void run() {
                    LinkService.start(MainActivity.this);
                    refreshState();
                }
            }, 800);
        } else {
            LinkService.start(this);
        }
        refreshState();
    }

    private void doDisconnect() {
        // 先停轮询，避免服务销毁过程中还去请求 /api/messages
        stopPolling();
        pollQueued = false;
        LinkService.stop(this);
        releaseWifiJoin();
        AppLog.add("已断开连接");
        if (tvStatus != null) {
            tvStatus.setText("状态：未连接");
            tvStatus.setTextColor(COLOR_SUB);
        }
        if (btnReconnect != null) {
            btnReconnect.setVisibility(View.GONE);
        }
        if (btnDiscover != null) {
            btnDiscover.setEnabled(true);
        }
        messages.clear();
        localPending.clear();
        renderMessages();
        refreshState();
        dismissLater();
    }

    /** 服务销毁是异步的，稍后再刷一次状态 */
    private void dismissLater() {
        if (tvStatus == null) {
            return;
        }
        tvStatus.postDelayed(new Runnable() {
            @Override
            public void run() {
                refreshState();
            }
        }, 600);
    }

    private void showTransportDialog() {
        AppTheme.builder(this)
                .setTitle("选择连接方式")
                .setItems(new String[]{"Wi-Fi（自动发现）", "USB 网络共享", "手机热点",
                                "蓝牙 PAN", "蓝牙应急通道（扫码）", "关闭蓝牙模式"},
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface d, int which) {
                                if (which == 0) {
                                    doDiscover();
                                } else if (which == 1) {
                                    openSettingsActions(new String[]{
                                            "android.settings.TETHER_SETTINGS",
                                            Settings.ACTION_WIRELESS_SETTINGS});
                                    toast("开启 USB 网络共享后，回到 App 点「自动发现」");
                                } else if (which == 2) {
                                    openSettingsActions(new String[]{
                                            "android.settings.TETHER_SETTINGS",
                                            Settings.ACTION_WIRELESS_SETTINGS});
                                    toast("开启热点并让电脑连上后，回到 App 点「自动发现」");
                                } else if (which == 3) {
                                    openSettingsActions(new String[]{
                                            Settings.ACTION_BLUETOOTH_SETTINGS,
                                            "android.settings.TETHER_SETTINGS"});
                                    toast("蓝牙配对后开启蓝牙网络共享，电脑加入个人区域网");
                                } else if (which == 4) {
                                    dialog("蓝牙应急通道",
                                            "完全点对点，不依赖 Wi-Fi 或路由器。\n\n"
                                                    + "① 电脑「设备协同」→ 开启蓝牙通道 → 配对二维码\n"
                                                    + "② 手机先在系统蓝牙里与电脑完成配对\n"
                                                    + "③ 用系统相机扫描二维码\n\n"
                                                    + "仅支持文字、剪贴板和 2 MB 以内的小文件。");
                                    openSettingsActions(new String[]{
                                            Settings.ACTION_BLUETOOTH_SETTINGS});
                                } else {
                                    Prefs.clearBt(MainActivity.this);
                                    LinkService.stop(MainActivity.this);
                                    AppLog.add("已关闭蓝牙模式，请用 Wi-Fi 重新连接");
                                    refreshState();
                                    toast("已关闭蓝牙模式");
                                }
                            }
                        })
                .setNegativeButton("取消", null)
                .show();
    }

    private void openSettingsActions(String[] actions) {
        for (String action : actions) {
            try {
                Intent i = new Intent(action);
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return;
            } catch (Exception ignored) {
            }
        }
        try {
            startActivity(new Intent(Settings.ACTION_SETTINGS));
        } catch (Exception ignored) {
        }
    }

    private void showKeepAliveDialog() {
        boolean ignoring = false;
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            ignoring = pm != null && pm.isIgnoringBatteryOptimizations(getPackageName());
        } catch (Exception ignored) {
        }
        String status = ignoring ? "当前状态：已忽略电池优化" : "当前状态：仍受电池优化限制";
        AppTheme.builder(this)
                .setTitle("后台保活")
                .setMessage("锁屏后要保持连接与麦克风，请完成两项设置：\n"
                        + "1. 允许本应用忽略电池优化\n"
                        + "2. 在系统设置中允许自启动 / 后台运行\n\n"
                        + status + "\n\n"
                        + "部分手机还需要在最近任务里锁定本应用。")
                .setPositiveButton("忽略电池优化", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        openBatteryOptimization();
                    }
                })
                .setNeutralButton("自启动设置", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        openAutoStartSettings();
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private void openBatteryOptimization() {
        try {
            Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName()));
            startActivity(i);
        } catch (Exception e) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception e2) {
                toast("无法打开电池优化设置，请手动到系统设置中允许后台运行");
            }
        }
    }

    private void openAutoStartSettings() {
        String[][] targets = {
                {"com.miui.securitycenter",
                        "com.miui.permcenter.autostart.AutoStartManagementActivity"},
                {"com.huawei.systemmanager",
                        "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity"},
                {"com.coloros.safecenter",
                        "com.coloros.safecenter.permission.startup.StartupAppListActivity"},
                {"com.vivo.permissionmanager",
                        "com.vivo.permissionmanager.activity.BgStartUpManagerActivity"},
        };
        for (String[] t : targets) {
            try {
                Intent i = new Intent();
                i.setComponent(new ComponentName(t[0], t[1]));
                startActivity(i);
                return;
            } catch (Exception ignored) {
            }
        }
        try {
            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
            toast("请在应用详情里允许自启动 / 后台运行");
        } catch (Exception e) {
            toast("无法打开自启动设置，请手动到系统设置中允许后台运行");
        }
    }

    private void showManualDialog() {
        final EditText et = new EditText(this);
        et.setHint("例如 192.168.1.8 或 192.168.1.8:8080");
        String ip = Prefs.getIp(this);
        if (!ip.isEmpty()) {
            et.setText(ip + ":" + Prefs.getPort(this));
        }
        et.setInputType(InputType.TYPE_CLASS_TEXT);
        et.setSelection(et.getText().length());

        AppTheme.builder(this)
                .setTitle("手动输入电脑 IP（不同网络）")
                .setMessage("同一 Wi-Fi 请直接用「自动发现」，选中电脑后由电脑点「允许」即可，"
                        + "免输配对码。\n不同网络时才在这里输入电脑 IP，再用电脑上显示的"
                        + " 6 位配对码配对。")
                .setView(et)
                .setPositiveButton("确定", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        applyManualAddress(et);
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    /** 解析「IP 或 IP:端口」并更新配置 */
    private void applyManualAddress(EditText et) {
        String raw = et.getText().toString().trim();
        if (raw.isEmpty()) {
            return;
        }
        String ipPart = raw;
        int port = 8080;
        int idx = raw.lastIndexOf(':');
        if (idx > 0) {
            ipPart = raw.substring(0, idx).trim();
            try {
                port = Integer.parseInt(raw.substring(idx + 1).trim());
            } catch (Exception e) {
                port = 8080;
            }
        }
        if (ipPart.isEmpty() || port <= 0 || port > 65535) {
            toast("地址格式不正确");
            return;
        }
        boolean same = ipPart.equals(Prefs.getIp(this))
                && port == Prefs.getPort(this);
        if (!same) {
            Prefs.setToken(this, "");
            HttpApi.setToken("");
            Prefs.setNeedPair(this, true);
            Prefs.setPcName(this, "");
        }
        Prefs.setIp(this, ipPart);
        Prefs.setPort(this, port);
        refreshState();
        if (Prefs.getToken(this).isEmpty()) {
            showPairBox(true);
        } else {
            connectNow();
        }
    }

    // ==================== 配对 ====================

    private void doPair() {
        if (!Prefs.isLegacyMode(this)) {
            toast("仅 v2 二维码配对可用；v1 网络配对需在兼容模式中显式开启");
            return;
        }
        final String code = etCode.getText().toString().trim();
        if (!code.matches("\\d{6}")) {
            toast("请输入电脑上显示的 6 位配对码");
            return;
        }
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        if (ip.isEmpty()) {
            toast("请先选择或输入电脑地址");
            return;
        }
        btnPair.setEnabled(false);
        AppLog.add("正在配对…");

        runBg(new Runnable() {
            @Override
            public void run() {
                final HttpApi.PairResult result;
                try {
                    result = HttpApi.pair(ip, port, code, Prefs.getDeviceName(MainActivity.this));
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            btnPair.setEnabled(true);
                            AppLog.add("配对失败：" + e.getMessage());
                            toast("配对失败，请检查网络");
                        }
                    });
                    return;
                }
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        btnPair.setEnabled(true);
                        if (result.ok) {
                            Prefs.setToken(MainActivity.this, result.token);
                            HttpApi.setToken(result.token);
                            Prefs.setNeedPair(MainActivity.this, false);
                            etCode.setText("");
                            pairBox.setVisibility(View.GONE);
                            AppLog.add("配对成功");
                            connectNow();
                        } else {
                            AppLog.add("配对失败：" + result.error);
                            toast(result.error);
                        }
                    }
                });
            }
        });
    }

    // ==================== 文件 ====================

    private void pickFiles() {
        Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
        intent.setType("*/*");
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        try {
            startActivityForResult(Intent.createChooser(intent, "选择要发送的文件"),
                    REQ_PICK_FILES);
        } catch (Exception e) {
            toast("没有可用的文件选择器");
        }
    }

    /** 把选好的文件放进待发送区（不立即上传，便于和文字合并发送） */
    private void addPendingFiles(List<Uri> uris) {
        if (uris == null || uris.isEmpty()) {
            return;
        }
        int added = 0;
        for (Uri u : uris) {
            if (u == null) {
                continue;
            }
            boolean exists = false;
            for (Uri old : pendingFiles) {
                if (old.toString().equals(u.toString())) {
                    exists = true;
                    break;
                }
            }
            if (!exists) {
                pendingFiles.add(u);
                added++;
            }
        }
        renderAttachBox();
        if (added > 0) {
            toast("已添加 " + added + " 个文件，输入文字后点「发送」一起发出");
        }
    }

    /** 待发送附件列表：点一条即可移除 */
    private void renderAttachBox() {
        if (attachBox == null) {
            return;
        }
        attachBox.removeAllViews();
        if (pendingFiles.isEmpty()) {
            attachBox.setVisibility(View.GONE);
            return;
        }
        attachBox.setVisibility(View.VISIBLE);
        TextView head = label("待发送附件（点一下移除）", 11);
        head.setTextColor(COLOR_SUB);
        attachBox.addView(head);
        for (int i = 0; i < pendingFiles.size(); i++) {
            Uri u = pendingFiles.get(i);
            String name = HttpApi.displayName(this, u);
            TextView chip = new TextView(this);
            chip.setText("📎 " + (name == null || name.isEmpty() ? "文件" : name) + "   ✕");
            chip.setTextSize(12);
            chip.setTextColor(AppTheme.accent(this));
            chip.setMaxLines(2);
            chip.setEllipsize(TextUtils.TruncateAt.END);
            chip.setPadding(dp(8), dp(5), dp(8), dp(5));
            chip.setBackground(bubbleBg(COLOR_INPUT_BG, COLOR_DIVIDER));
            chip.setTag(Integer.valueOf(i));
            chip.setOnClickListener(this);
            LinearLayout.LayoutParams chipLp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT);
            chipLp.topMargin = dp(4);
            attachBox.addView(chip, chipLp);
        }
    }

    /** 蓝牙模式：没有 HTTP 上传接口，改为逐个小文件放进 bt_file 帧 */
    private void uploadFilesByBluetooth(final List<Uri> uris) {
        AppLog.add("开始通过蓝牙发送 " + uris.size() + " 个文件…");
        runBg(new Runnable() {
            @Override
            public void run() {
                int ok = 0;
                String err = "";
                final List<Uri> sentUris = new ArrayList<>();
                for (Uri u : uris) {
                    try {
                        byte[] data = readUriBytes(u, 2 * 1024 * 1024);
                        String name = displayNameOf(u);
                        if (data.length == 0) {
                            err = "文件为空：" + name;
                            continue;
                        }
                        if (LinkService.sendBtFile(name, data)) {
                            ok++;
                            sentUris.add(u);
                        } else {
                            err = "发送失败，蓝牙可能已断开";
                            break;
                        }
                    } catch (Exception e) {
                        err = e.getMessage() == null ? "读取文件失败" : e.getMessage();
                        break;
                    }
                }
                final int n = ok;
                final String finalErr = err;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        if (n > 0) {
                            // 成功的附件从待发送区移除，失败的留着可直接重试
                            pendingFiles.removeAll(sentUris);
                            renderAttachBox();
                            AppLog.add("蓝牙已发送 " + n + " 个文件");
                            toast("已通过蓝牙发送 " + n + " 个文件");
                        }
                        if (!finalErr.isEmpty()) {
                            AppLog.add("蓝牙发送：" + finalErr);
                            toast(finalErr);
                        }
                    }
                });
            }
        });
    }

    private byte[] readUriBytes(Uri uri, int max) throws IOException {
        InputStream is = getContentResolver().openInputStream(uri);
        if (is == null) {
            throw new IOException("无法读取文件");
        }
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int total = 0;
        try {
            int n;
            while ((n = is.read(buf)) > 0) {
                total += n;
                if (total > max) {
                    throw new IOException("蓝牙通道仅支持 2 MB 以内的文件");
                }
                bos.write(buf, 0, n);
            }
        } finally {
            try {
                is.close();
            } catch (Exception ignored) {
            }
        }
        return bos.toByteArray();
    }

    private String displayNameOf(Uri uri) {
        try {
            android.database.Cursor c = getContentResolver().query(
                    uri, null, null, null, null);
            if (c != null) {
                try {
                    if (c.moveToFirst()) {
                        int idx = c.getColumnIndex(
                                android.provider.OpenableColumns.DISPLAY_NAME);
                        if (idx >= 0) {
                            String name = c.getString(idx);
                            if (name != null && !name.isEmpty()) {
                                return name;
                            }
                        }
                    }
                } finally {
                    c.close();
                }
            }
        } catch (Exception ignored) {
        }
        String name = uri.getLastPathSegment();
        return (name == null || name.isEmpty()) ? "蓝牙文件" : name;
    }

    // ==================== 会话渲染 ====================

    /** 重建消息列表：服务端消息 + 尚未被服务端确认的本地乐观消息 */
    private void renderMessages() {
        if (msgBox == null) {
            return;
        }
        boolean stick = isNearBottom();
        msgBox.removeAllViews();
        if (messages.isEmpty() && localPending.isEmpty()) {
            if (tvMsgHint.getParent() == null) {
                msgBox.addView(tvMsgHint, new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            }
            return;
        }
        for (HttpApi.MsgItem m : groupMessages(messages)) {
            msgBox.addView(messageRow(m));
        }
        for (HttpApi.MsgItem m : localPending) {
            msgBox.addView(messageRow(m));
        }
        if (stick) {
            scrollMessagesToBottom();
        }
    }

    /** 同一 group 的文字与文件合并成一条气泡；多手机会话不会混在一起。 */
    private List<HttpApi.MsgItem> groupMessages(List<HttpApi.MsgItem> src) {
        List<HttpApi.MsgItem> out = new ArrayList<HttpApi.MsgItem>();
        java.util.Map<String, HttpApi.MsgItem> groups =
                new java.util.LinkedHashMap<String, HttpApi.MsgItem>();
        for (HttpApi.MsgItem m : src) {
            String group = m.group == null ? "" : m.group;
            if (group.isEmpty()) {
                out.add(m);
                continue;
            }
            HttpApi.MsgItem aggregate = groups.get(group);
            if (aggregate == null) {
                aggregate = new HttpApi.MsgItem();
                aggregate.kind = "mixed";
                aggregate.group = group;
                aggregate.dir = m.dir;
                aggregate.device = m.device;
                aggregate.time = m.time;
                aggregate.ts = m.ts;
                aggregate.id = m.id;
                groups.put(group, aggregate);
                out.add(aggregate);
            }
            if (aggregate.time == null || aggregate.time.isEmpty()) {
                aggregate.time = m.time;
            }
            if (aggregate.device == null || aggregate.device.isEmpty()) {
                aggregate.device = m.device;
            }
            if ("text".equals(m.kind)) {
                if (aggregate.text == null || aggregate.text.isEmpty()) {
                    aggregate.text = m.text;
                }
            } else if ("file".equals(m.kind)) {
                aggregate.files.add(m);
            }
        }
        return out;
    }

    /** 用户当前是否在底部附近；在底部才自动跟随新消息，避免看历史时被拽走。 */
    private boolean isNearBottom() {
        if (msgScroll == null) {
            return true;
        }
        View child = msgScroll.getChildAt(0);
        if (child == null) {
            return true;
        }
        return msgScroll.getScrollY() + msgScroll.getHeight()
                >= child.getMeasuredHeight() - dp(48);
    }

    /**
     * 一条消息：右侧（我，浅蓝） / 左侧（电脑或其它手机，白底细边框），
     * 宽度最多约 78% 屏宽。
     */
    private View messageRow(final HttpApi.MsgItem m) {
        boolean mine = isMine(m);
        String who = senderLabel(m);
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(mine ? Gravity.END : Gravity.START);
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rlp.topMargin = dp(4);
        row.setLayoutParams(rlp);

        int maxW = (int) (getResources().getDisplayMetrics().widthPixels * 0.78);

        LinearLayout bubble = new LinearLayout(this);
        bubble.setOrientation(LinearLayout.VERTICAL);
        bubble.setPadding(dp(10), dp(7), dp(10), dp(7));
        bubble.setBackground(mine ? roundBg(COLOR_BUBBLE_MINE)
                : bubbleBg(COLOR_CARD, COLOR_DIVIDER));

        if ("mixed".equals(m.kind)) {
            if (m.text != null && !m.text.isEmpty()) {
                TextView body = new TextView(this);
                body.setText(m.text);
                body.setTextSize(13);
                body.setTextColor(COLOR_TEXT);
                body.setLineSpacing(dp(2), 1f);
                body.setMaxWidth(maxW - dp(24));
                bubble.addView(body);
            }
            for (final HttpApi.MsgItem f : m.files) {
                TextView fileLine = new TextView(this);
                fileLine.setText("📎 " + f.name
                        + (f.sizeText == null || f.sizeText.isEmpty()
                        ? "" : " · " + f.sizeText));
                fileLine.setTextSize(13);
                fileLine.setTextColor(AppTheme.accent(this));
                fileLine.setMaxLines(2);
                fileLine.setEllipsize(android.text.TextUtils.TruncateAt.END);
                fileLine.setMaxWidth(maxW - dp(24));
                fileLine.setPadding(0, dp(4), 0, 0);
                fileLine.setOnClickListener(new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        openMessage(f);
                    }
                });
                // 文件行本身可点击，会吃掉长按事件；补一个长按菜单，否则长按没反应
                fileLine.setTag(f);
                fileLine.setOnLongClickListener(this);
                bubble.addView(fileLine);
            }
            TextView meta = new TextView(this);
            meta.setText(who + (m.time == null || m.time.isEmpty() ? "" : " · " + m.time));
            meta.setTextSize(10);
            meta.setTextColor(COLOR_SUB);
            meta.setGravity(mine ? Gravity.END : Gravity.START);
            meta.setPadding(0, dp(3), 0, 0);
            bubble.addView(meta);
        } else if ("file".equals(m.kind)) {
            TextView name = new TextView(this);
            name.setText("📎 " + m.name);
            name.setTextSize(13);
            name.setTextColor(COLOR_TEXT);
            name.setMaxLines(2);
            name.setEllipsize(android.text.TextUtils.TruncateAt.END);
            name.setMaxWidth(maxW - dp(24));
            bubble.addView(name);

            TextView meta = new TextView(this);
            meta.setText(fileMeta(m, who));
            meta.setTextSize(10);
            meta.setTextColor(COLOR_SUB);
            meta.setGravity(mine ? Gravity.END : Gravity.START);
            meta.setPadding(0, dp(3), 0, 0);
            bubble.addView(meta);
        } else {
            TextView body = new TextView(this);
            body.setText(m.text);
            body.setTextSize(13);
            body.setTextColor(COLOR_TEXT);
            body.setLineSpacing(dp(2), 1f);
            body.setMaxWidth(maxW - dp(24));
            bubble.addView(body);

            TextView meta = new TextView(this);
            meta.setText(who + (m.time == null || m.time.isEmpty() ? "" : " · " + m.time));
            meta.setTextSize(10);
            meta.setTextColor(COLOR_SUB);
            meta.setGravity(mine ? Gravity.END : Gravity.START);
            meta.setPadding(0, dp(3), 0, 0);
            bubble.addView(meta);
        }

        bubble.setTag(m);
        bubble.setOnClickListener(this);
        bubble.setOnLongClickListener(this);
        row.addView(bubble);
        return row;
    }

    private static String fileMeta(HttpApi.MsgItem m, String who) {
        String size = (m.sizeText == null || m.sizeText.isEmpty())
                ? formatSize(m.size) : m.sizeText;
        return who + " · " + size
                + (m.time == null || m.time.isEmpty() ? "" : " · " + m.time);
    }

    /**
     * 是不是「我」发的：dir=phone->pc 且 device 等于本机设备名。
     * device 为空视为历史遗留（旧版没有该字段），按本机处理，避免旧消息全跑到左边。
     */
    private boolean isMine(HttpApi.MsgItem m) {
        if (m == null || !"phone->pc".equals(m.dir)) {
            return false;
        }
        String mine = Prefs.getDeviceName(this);
        return m.device == null || m.device.isEmpty() || m.device.equals(mine);
    }

    /** 气泡上方的发送方标签 */
    private String senderLabel(HttpApi.MsgItem m) {
        if (m == null) {
            return "";
        }
        if ("pc->phone".equals(m.dir)) {
            return "💻 电脑";
        }
        if (isMine(m)) {
            return "我";
        }
        return "📱 " + (m.device == null || m.device.isEmpty() ? "手机" : m.device);
    }

    /**
     * 是否需要提示的新内容：
     *   · 电脑发的（pc->phone）
     *   · 其它手机发的（phone->pc 且 device 不是本机）
     * 自己发的不算；device 为空的旧数据也不算，避免升级后一启动就刷屏。
     */
    private boolean isIncoming(HttpApi.MsgItem m) {
        if (m == null) {
            return false;
        }
        if ("pc->phone".equals(m.dir)) {
            return true;
        }
        if ("phone->pc".equals(m.dir)) {
            return m.device != null && !m.device.isEmpty()
                    && !m.device.equals(Prefs.getDeviceName(this));
        }
        return false;
    }

    /** 白底 + 细边框气泡 */
    private GradientDrawable bubbleBg(int fill, int stroke) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(dp(10));
        g.setStroke(dp(1), stroke);
        return g;
    }

    private void scrollMessagesToBottom() {
        if (pollHandler == null) {
            return;
        }
        pollHandler.removeMessages(MSG_SCROLL);
        pollHandler.sendEmptyMessageDelayed(MSG_SCROLL, 60);
    }

    /** 单击气泡：文字复制，文件预览 */
    private void openMessage(HttpApi.MsgItem m) {
        if (m == null) {
            return;
        }
        if ("file".equals(m.kind)) {
            previewFile(toFileItem(m));
        } else if ("mixed".equals(m.kind)) {
            if (m.text != null && !m.text.isEmpty()) {
                copyMessage(m);
            } else if (m.files != null && !m.files.isEmpty()) {
                previewFile(toFileItem(m.files.get(0)));
            }
        } else {
            copyMessage(m);
        }
    }

    private void copyMessage(HttpApi.MsgItem m) {
        if (m == null || m.text == null || m.text.isEmpty()) {
            return;
        }
        // 用 applyRemote 写入剪贴板，登记为「电脑内容」，避免剪贴板同步再发回电脑
        ClipboardWatcher.applyRemote(this, m.text);
        toast("已复制到剪贴板");
    }

    private void showMessageActions(HttpApi.MsgItem m) {
        // 同时只允许一个对话框：清掉全屏编辑的残留引用
        etFullEdit = null;
        tvFullCount = null;
        dialogMsg = m;
        String title = "文字消息";
        String[] items;
        if ("file".equals(m.kind)) {
            title = ellipsizeMiddle(m.name, 30);
            items = new String[]{"预览", "下载到手机", "删除这条", "取消"};
        } else if ("mixed".equals(m.kind)) {
            title = "消息";
            items = (m.text != null && !m.text.isEmpty())
                    ? new String[]{"复制文字", "删除这条", "取消"}
                    : new String[]{"删除这条", "取消"};
        } else {
            items = new String[]{"复制", "删除这条", "取消"};
        }
        try {
            AppTheme.builder(this)
                    .setTitle(title)
                    .setItems(items, this)
                    .show();
        } catch (Exception e) {
            dialogMsg = null;
            toast("无法打开操作菜单");
        }
    }

    /** 删除单条消息（组合消息会连同附件一起删除） */
    private void deleteMessageOnServer(final HttpApi.MsgItem m) {
        if (m == null) {
            return;
        }
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        final String token = Prefs.getToken(this);
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    final List<HttpApi.MsgItem> items = HttpApi.deleteMessage(
                            ip, port, token, m);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            if (items != null) {
                                messages.clear();
                                messages.addAll(items);
                                renderMessages();
                            }
                            toast("已删除");
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            toast("删除失败：" + e.getMessage());
                        }
                    });
                }
            }
        }, "hs-delete-msg").start();
    }

    /** 会话展开：隐藏其它卡片，把消息区拉到接近全屏，方便查看历史。 */
    private void toggleConversationExpand() {
        if (pageRoot == null || msgScroll == null || convCard == null) {
            return;
        }
        convExpanded = !convExpanded;
        if (btnConvExpand != null) {
            btnConvExpand.setText(convExpanded ? "收起" : "展开");
        }
        if (convExpanded) {
            convHiddenStates.clear();
            for (int i = 0; i < pageRoot.getChildCount(); i++) {
                View child = pageRoot.getChildAt(i);
                if (child == convCard) {
                    continue;
                }
                convHiddenStates.put(child, child.getVisibility());
                child.setVisibility(View.GONE);
            }
            savedMsgLp = (LinearLayout.LayoutParams) msgScroll.getLayoutParams();
            int height = Math.max(dp(320),
                    getResources().getDisplayMetrics().heightPixels - dp(230));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, height);
            lp.topMargin = dp(6);
            msgScroll.setLayoutParams(lp);
        } else {
            for (java.util.Map.Entry<View, Integer> e : convHiddenStates.entrySet()) {
                try {
                    e.getKey().setVisibility(e.getValue());
                } catch (Exception ignored) {
                }
            }
            convHiddenStates.clear();
            if (savedMsgLp != null) {
                msgScroll.setLayoutParams(savedMsgLp);
                savedMsgLp = null;
            }
        }
        renderMessages();
    }

    private void confirmClearMessages() {
        AppTheme.builder(this)
                .setTitle("清空会话")
                .setMessage("确定清空当前会话吗？\n\n只删除聊天记录，不会删除电脑共享目录里的文件。")
                .setPositiveButton("清空", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        clearMessagesOnServer();
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private void clearMessagesOnServer() {
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        final String token = Prefs.getToken(this);
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    final List<HttpApi.MsgItem> items = HttpApi.clearMessages(
                            ip, port, token);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            messages.clear();
                            if (items != null) {
                                messages.addAll(items);
                            }
                            renderMessages();
                            toast("会话已清空");
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            toast("清空失败：" + e.getMessage());
                        }
                    });
                }
            }
        }, "hs-clear-msg").start();
    }

    /** 会话里的文件消息转成预览 / 下载所需的 FileItem（类型按扩展名推断） */
    private static HttpApi.FileItem toFileItem(HttpApi.MsgItem m) {
        HttpApi.FileItem f = new HttpApi.FileItem();
        f.name = m.name;
        f.size = m.size;
        f.sizeText = m.sizeText;
        f.type = typeFromName(m.name);
        return f;
    }

    /** 与电脑端 _file_kind 一致：按扩展名判断预览方式 */
    private static String typeFromName(String name) {
        String n = name == null ? "" : name.toLowerCase(Locale.US);
        if (n.endsWith(".jpg") || n.endsWith(".jpeg") || n.endsWith(".png")
                || n.endsWith(".gif") || n.endsWith(".bmp") || n.endsWith(".webp")
                || n.endsWith(".heic") || n.endsWith(".heif")) {
            return "image";
        }
        if (n.endsWith(".mp4") || n.endsWith(".mkv") || n.endsWith(".avi")
                || n.endsWith(".mov") || n.endsWith(".3gp") || n.endsWith(".webm")
                || n.endsWith(".m4v")) {
            return "video";
        }
        if (n.endsWith(".mp3") || n.endsWith(".wav") || n.endsWith(".flac")
                || n.endsWith(".aac") || n.endsWith(".ogg") || n.endsWith(".m4a")
                || n.endsWith(".amr")) {
            return "audio";
        }
        if (n.endsWith(".txt") || n.endsWith(".md") || n.endsWith(".log")
                || n.endsWith(".json") || n.endsWith(".xml") || n.endsWith(".csv")
                || n.endsWith(".ini") || n.endsWith(".py") || n.endsWith(".js")
                || n.endsWith(".java") || n.endsWith(".c") || n.endsWith(".cpp")
                || n.endsWith(".h") || n.endsWith(".html") || n.endsWith(".css")
                || n.endsWith(".bat")) {
            return "text";
        }
        if (n.endsWith(".pdf")) {
            return "pdf";
        }
        return "other";
    }

    // ==================== 文件预览 ====================

    /** 按类型分流预览 */
    private void previewFile(final HttpApi.FileItem f) {
        String type = typeOf(f);
        if ("text".equals(type)) {
            previewText(f);
        } else if ("image".equals(type)) {
            previewToCache(f, false);
        } else if ("video".equals(type) || "audio".equals(type)) {
            previewToCache(f, true);
        } else {
            toast("该类型不支持预览，长按气泡可下载");
        }
    }

    /** 文本：走 /api/preview，只展示前 8KB */
    private void previewText(final HttpApi.FileItem f) {
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        AppLog.add("预览文本：" + f.name);
        runBg(new Runnable() {
            @Override
            public void run() {
                try {
                    final HttpApi.PreviewResult pr = HttpApi.preview(ip, port, f.name);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            showTextDialog(f, pr);
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            AppLog.add("文本预览失败：" + e.getMessage());
                            toast("预览失败：" + e.getMessage());
                        }
                    });
                }
            }
        });
    }

    private void showTextDialog(final HttpApi.FileItem f, HttpApi.PreviewResult pr) {
        try {
            LinearLayout box = new LinearLayout(this);
            box.setOrientation(LinearLayout.VERTICAL);
            box.setPadding(dp(16), dp(8), dp(16), dp(4));

            TextView info = new TextView(this);
            info.setTextSize(11);
            info.setTextColor(pr.truncated ? COLOR_WARN : COLOR_SUB);
            info.setText(sizeOf(f) + " · " + typeLabel(typeOf(f)) + " · "
                    + (pr.truncated ? "内容过长，仅显示前 8KB，完整内容请下载" : "完整内容"));
            box.addView(info);

            TextView content = new TextView(this);
            content.setText(pr.content == null || pr.content.isEmpty() ? "（空文件）" : pr.content);
            content.setTextSize(13);
            content.setTextColor(COLOR_TEXT);
            content.setTextIsSelectable(true);
            content.setPadding(dp(2), dp(6), dp(2), dp(6));
            ScrollView sv = new ScrollView(this);
            sv.addView(content);
            box.addView(sv, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(340)));

            AppTheme.builder(this)
                    .setTitle(f.name)
                    .setView(box)
                    .setPositiveButton("下载", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface d, int which) {
                            downloadFile(f.name);
                        }
                    })
                    .setNegativeButton("关闭", null)
                    .show();
        } catch (Exception e) {
            toast("预览失败：" + e.getMessage());
        }
    }

    /** 图片 / 音视频：先下载到缓存目录，再本地预览 */
    private void previewToCache(final HttpApi.FileItem f, final boolean media) {
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        AppLog.add("准备预览：" + f.name + "（先下载到缓存）");
        runBg(new Runnable() {
            @Override
            public void run() {
                try {
                    final File file = HttpApi.downloadToCache(MainActivity.this, ip, port, f.name);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            if (media) {
                                showPlayerDialog(file, "video".equals(typeOf(f)), f.name);
                            } else {
                                showImageDialog(file);
                            }
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            AppLog.add("预览下载失败：" + e.getMessage());
                            toast("预览失败：" + e.getMessage());
                        }
                    });
                }
            }
        });
    }

    /** 全屏图片预览，支持双指缩放 */
    private void showImageDialog(final File file) {
        final Bitmap bm;
        try {
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(file.getAbsolutePath(), opts);
            int sample = 1;
            while (opts.outWidth / sample > 2048 || opts.outHeight / sample > 2048) {
                sample *= 2;
            }
            BitmapFactory.Options real = new BitmapFactory.Options();
            real.inSampleSize = sample;
            bm = BitmapFactory.decodeFile(file.getAbsolutePath(), real);
        } catch (Exception e) {
            toast("图片解码失败：" + e.getMessage());
            return;
        }
        if (bm == null) {
            toast("图片解码失败，请下载后用其它应用查看");
            return;
        }
        try {
            final Dialog d = new Dialog(this, android.R.style.Theme_Black_NoTitleBar_Fullscreen);
            FrameLayout root = new FrameLayout(this);
            root.setBackgroundColor(0xFF000000);

            final ImageView iv = new ImageView(this);
            iv.setImageBitmap(bm);
            iv.setScaleType(ImageView.ScaleType.FIT_CENTER);
            root.addView(iv, new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

            final float[] scale = {1f};
            final ScaleGestureDetector sgd = new ScaleGestureDetector(this,
                    new ScaleGestureDetector.SimpleOnScaleGestureListener() {
                        @Override
                        public boolean onScale(ScaleGestureDetector detector) {
                            scale[0] *= detector.getScaleFactor();
                            if (scale[0] < 0.5f) {
                                scale[0] = 0.5f;
                            }
                            if (scale[0] > 6f) {
                                scale[0] = 6f;
                            }
                            iv.setScaleX(scale[0]);
                            iv.setScaleY(scale[0]);
                            return true;
                        }
                    });
            iv.setOnTouchListener(new View.OnTouchListener() {
                @Override
                public boolean onTouch(View v, MotionEvent event) {
                    sgd.onTouchEvent(event);
                    return true;
                }
            });

            TextView close = smallButton("关闭");
            close.setTag(d);
            close.setOnClickListener(this);
            FrameLayout.LayoutParams clp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                    Gravity.TOP | Gravity.RIGHT);
            clp.topMargin = dp(28);
            clp.rightMargin = dp(16);
            root.addView(close, clp);

            d.setContentView(root);
            d.show();
        } catch (Exception e) {
            toast("图片预览失败：" + e.getMessage());
        }
    }

    /** 音视频：用 MediaPlayer 内嵌播放（不依赖第三方库 / FileProvider） */
    private void showPlayerDialog(final File file, boolean video, String name) {
        try {
            final Dialog d = new Dialog(this);
            LinearLayout box = new LinearLayout(this);
            box.setOrientation(LinearLayout.VERTICAL);
            box.setPadding(dp(12), dp(10), dp(12), dp(10));

            TextView title = label(name, 14);
            title.setTypeface(null, Typeface.BOLD);
            box.addView(title);

            final TextView status = label("正在准备播放…", 12);
            status.setTextColor(COLOR_SUB);
            final MediaPlayer mp = new MediaPlayer();
            mp.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                @Override
                public void onPrepared(MediaPlayer player) {
                    try {
                        player.start();
                        status.setText("正在播放…");
                    } catch (Exception e) {
                        status.setText("播放失败：" + e.getMessage());
                    }
                }
            });
            mp.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                @Override
                public boolean onError(MediaPlayer player, int what, int extra) {
                    status.setText("播放失败（格式可能不受支持）");
                    return true;
                }
            });

            if (video) {
                final SurfaceView sv = new SurfaceView(this);
                box.addView(sv, new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, dp(220)));
                box.addView(status);
                sv.getHolder().addCallback(new SurfaceHolder.Callback() {
                    @Override
                    public void surfaceCreated(SurfaceHolder holder) {
                        try {
                            mp.setDataSource(file.getAbsolutePath());
                            mp.setDisplay(holder);
                            mp.prepareAsync();
                        } catch (Exception e) {
                            status.setText("播放失败：" + e.getMessage());
                        }
                    }

                    @Override
                    public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
                    }

                    @Override
                    public void surfaceDestroyed(SurfaceHolder holder) {
                    }
                });
            } else {
                box.addView(status);
                try {
                    mp.setDataSource(file.getAbsolutePath());
                    mp.prepareAsync();
                } catch (Exception e) {
                    status.setText("播放失败：" + e.getMessage());
                }
            }

            TextView close = smallButton("关闭播放");
            close.setTag(d);
            close.setOnClickListener(this);
            LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            clp.topMargin = dp(8);
            box.addView(close, clp);

            d.setOnDismissListener(new DialogInterface.OnDismissListener() {
                @Override
                public void onDismiss(DialogInterface dialog) {
                    try {
                        mp.release();
                    } catch (Exception ignored) {
                    }
                }
            });
            d.setContentView(box);
            d.show();
        } catch (Exception e) {
            toast("无法播放：" + e.getMessage());
        }
    }

    // ==================== 手机麦克风 ====================

    private void toggleMic() {
        if (!LinkService.canUseMic(this)) {
            if (!PrivacyConsent.isGranted(this, PrivacyConsent.MIC)) {
                toast("请先允许「手机麦克风」隐私项");
                showConsentDialog(false);
            } else {
                toast("麦克风已被电脑端禁用");
            }
            return;
        }
        if (micSender != null && micSender.getState() != MicSender.State.IDLE) {
            btnMic.setEnabled(false);
            btnMic.setText("正在停止…");
            tvMicStatus.setText("正在关闭麦克风…");
            tvMicStatus.setTextColor(COLOR_WARN);
            micSender.stop();
            return;
        }
        if (!LinkService.isConnected()) {
            toast("请先连接电脑，麦克风需要与电脑保持连接");
            return;
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_RECORD_AUDIO);
            return;
        }
        startMic();
    }

    private void startMic() {
        if (btnMic == null) {
            return;
        }
        // C5：防重复实例（STARTING 阶段也拒绝）
        if (micSender != null && micSender.getState() != MicSender.State.IDLE) {
            return;
        }
        btnMic.setEnabled(true);
        btnMic.setText("⏹ 停止麦克风");
        tvMicStatus.setText("正在开启麦克风…");
        tvMicStatus.setTextColor(COLOR_WARN);
        tvMicStat.setText("已传输 0.0 秒 · 0 B");

        MicSender sender = new MicSender();
        if (!sender.start(this, new MicSender.Listener() {
            @Override
            public void onReady() {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        tvMicStatus.setText("麦克风已开启 · 说话即可");
                        tvMicStatus.setTextColor(COLOR_OK_GREEN);
                        AppLog.add("手机麦克风已开始采集并发送");
                    }
                });
            }

            @Override
            public void onProgress(final long millis, final long bytes) {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        tvMicStat.setText("已传输 "
                                + String.format(Locale.US, "%.1f", millis / 1000.0)
                                + " 秒 · " + formatSize(bytes));
                    }
                });
            }

            @Override
            public void onStopped(final String message) {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        resetMicUi("麦克风已停止"
                                + (message == null || message.isEmpty() ? "" : "，" + message));
                        AppLog.add("手机麦克风已停止");
                    }
                });
            }

            @Override
            public void onError(final String message) {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        resetMicUi("录音失败");
                        toast(message);
                        AppLog.add("麦克风错误：" + message);
                    }
                });
            }
        })) {
            resetMicUi("麦克风启动失败");
            return;
        }
        micSender = sender;
    }

    private void resetMicUi(String status) {
        if (btnMic == null) {
            return;
        }
        tvMicStatus.setText(status);
        tvMicStatus.setTextColor(COLOR_SUB);
        btnMic.setEnabled(true);
        btnMic.setText("🎤 开启手机麦克风");
    }

    private void downloadFile(final String name) {
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        AppLog.add("开始下载：" + name);
        runBg(new Runnable() {
            @Override
            public void run() {
                try {
                    final String where = HttpApi.download(MainActivity.this, ip, port, name);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            AppLog.add("下载完成：" + where);
                            toast("已保存到 " + where);
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            AppLog.add("下载失败：" + e.getMessage());
                            toast("下载失败");
                        }
                    });
                }
            }
        });
    }

    // ==================== 文字 / 附件发送 ====================

    /**
     * 点击「发送」：
     *   · 只有文字  → WS（失败回退 HTTP）
     *   · 只有附件  → 上传
     *   · 文字+附件 → 放在同一个请求里，电脑端按同一 group 合并成一条消息
     */
    private void sendTextNow() {
        if (sendInFlight || uploadInFlight) {
            toast("正在发送，请稍候");
            return;
        }
        if (etInput == null) {
            return;
        }
        final String text = etInput.getText().toString().trim();
        final List<Uri> files = new ArrayList<>(pendingFiles);
        if (text.isEmpty() && files.isEmpty()) {
            toast("请输入消息内容或添加文件");
            return;
        }
        if (files.isEmpty()) {
            sendTextOnly(text);
            return;
        }
        if (LinkService.isBluetooth()) {
            sendMergedByBluetooth(text, files);
            return;
        }
        final String ip = Prefs.getIp(this);
        final int port = Prefs.getPort(this);
        if (!LinkService.isConnected() || ip == null || ip.isEmpty()) {
            toast("未连接电脑，请先连接");
            return;
        }
        uploadInFlight = true;
        // 文字与附件共用一个 group：电脑端折叠成一条，失败时整条重试
        final String group = text.isEmpty()
                ? "" : ("g-" + System.currentTimeMillis());
        AppLog.add("开始发送 " + files.size() + " 个文件"
                + (text.isEmpty() ? "…" : "（含文字）…"));
        runBg(new Runnable() {
            @Override
            public void run() {
                try {
                    int count = HttpApi.upload(MainActivity.this, ip, port, files,
                            new HttpApi.Progress() {
                                private int last = -10;

                                @Override
                                public void onProgress(int percent, String message) {
                                    if (percent >= last + 10 || percent == 100) {
                                        last = percent;
                                        AppLog.add("发送进度 " + percent + "%");
                                    }
                                }
                            }, null, text, group);
                    final int n = count;
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            uploadInFlight = false;
                            if (etInput != null
                                    && text.equals(etInput.getText().toString().trim())) {
                                etInput.setText("");
                            }
                            // 只移除本次已发出的附件；发送期间新加的文件保留
                            pendingFiles.removeAll(files);
                            renderAttachBox();
                            AppLog.add("发送完成，共 " + n + " 个文件");
                            toast("已发送到电脑");
                            // 拉一次会话，让右侧出现合并后的气泡
                            schedulePoll(0);
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            uploadInFlight = false;
                            String msg = e.getMessage();
                            if (msg == null || msg.isEmpty()) {
                                msg = "网络错误";
                            }
                            AppLog.add("发送失败：" + msg);
                            toast("发送失败，附件已保留，可直接重试："
                                    + shortError(msg));
                        }
                    });
                }
            }
        });
    }

    /** 只发文字：WS 优先，失败回退 HTTP；断开时不允许发送 */
    private void sendTextOnly(final String text) {
        if (LinkService.sendText(text)) {
            etInput.setText("");
            addLocalMessage(text);
            toast("已发送到电脑");
            // 稍后拉一次，让服务端数据替换本地乐观气泡
            schedulePoll(800);
            return;
        }
        if (!LinkService.isConnected()) {
            toast("未连接电脑，请先连接");
            return;
        }
        final String ip = Prefs.getIp(this);
        if (ip == null || ip.isEmpty()) {
            toast("未连接电脑，请先连接");
            return;
        }
        sendInFlight = true;
        sendingText = text;
        sendOk = false;
        sendError = "";
        new Thread(new NetTask(this, NetTask.SEND_TEXT, text), "cmlink-send-text").start();
    }

    /** 蓝牙应急通道没有 HTTP 上传，文字与文件只能分两次送；附件保留到发送结束 */
    private void sendMergedByBluetooth(String text, List<Uri> files) {
        if (!text.isEmpty()) {
            if (!LinkService.sendText(text)) {
                toast("未连接电脑，请先连接");
                return;
            }
            if (etInput != null && text.equals(etInput.getText().toString().trim())) {
                etInput.setText("");
            }
            addLocalMessage(text);
        }
        AppLog.add("蓝牙模式暂不支持合并发送，文字与文件分开发送");
        toast("蓝牙模式：文字已发出，文件将逐个发送");
        uploadFilesByBluetooth(new ArrayList<>(files));
    }

    private static String shortError(String msg) {
        if (msg == null) {
            return "网络错误";
        }
        return msg.length() > 120 ? msg.substring(0, 120) + "…" : msg;
    }

    /** NetTask 在后台线程调用：HTTP 回退发送 */
    void sendTextInBg(String text) {
        String ip = Prefs.getIp(this);
        int port = Prefs.getPort(this);
        String token = Prefs.getToken(this);
        try {
            sendOk = HttpApi.sendText(ip, port, token, text);
            if (!sendOk) {
                sendError = "电脑端未确认收到";
            }
        } catch (Exception e) {
            sendOk = false;
            String m = e.getMessage();
            sendError = (m == null || m.isEmpty()) ? "网络错误" : m;
        }
        Handler h = pollHandler;
        if (h != null) {
            h.sendEmptyMessage(MSG_UI_SEND);
        }
    }

    private void applySendResult() {
        sendInFlight = false;
        if (sendOk) {
            if (etInput != null && sendingText.equals(etInput.getText().toString().trim())) {
                etInput.setText("");
            }
            addLocalMessage(sendingText);
            toast("已发送到电脑");
            AppLog.add("文字已通过 HTTP 发送");
            schedulePoll(800);
        } else {
            toast("发送失败" + (sendError.isEmpty() ? "" : "：" + sendError));
            AppLog.add("文字发送失败：" + sendError);
        }
    }

    /** 发送成功后立刻在右侧插入一条本地气泡（下一次轮询用服务端数据替换） */
    private void addLocalMessage(String text) {
        if (text == null || text.isEmpty()) {
            return;
        }
        HttpApi.MsgItem m = new HttpApi.MsgItem();
        m.kind = "text";
        m.dir = "phone->pc";
        m.device = Prefs.getDeviceName(this);
        m.text = text;
        m.time = new java.text.SimpleDateFormat("HH:mm:ss", Locale.US)
                .format(new java.util.Date());
        m.ts = System.currentTimeMillis() / 1000.0;
        localPending.add(m);
        renderMessages();
    }

    /**
     * 蓝牙模式下没有 HTTP 轮询，电脑推来的文字直接写入会话列表。
     * 只对最近几条做去重，避免重连时同一条消息被插两次。
     */
    private void appendRemoteText(String text, String time, String from,
                                  String device) {
        if (text == null || text.isEmpty()) {
            return;
        }
        for (int i = messages.size() - 1; i >= Math.max(0, messages.size() - 4); i--) {
            HttpApi.MsgItem x = messages.get(i);
            if ("text".equals(x.kind) && "pc->phone".equals(x.dir)
                    && text.equals(x.text)) {
                return;
            }
        }
        HttpApi.MsgItem m = new HttpApi.MsgItem();
        m.kind = "text";
        m.dir = "pc->phone";
        m.device = (device == null || device.isEmpty()) ? "电脑" : device;
        m.text = text;
        m.time = (time == null || time.isEmpty())
                ? new java.text.SimpleDateFormat("HH:mm:ss", Locale.US)
                        .format(new java.util.Date())
                : time;
        m.ts = System.currentTimeMillis() / 1000.0;
        messages.add(m);
        renderMessages();
        scrollMessagesToBottom();
    }

    // ==================== 全屏编辑 ====================

    /** 全屏编辑：大号输入框 + 字数统计；确定后只写回输入框，不自动发送 */
    private void showFullEditor() {
        if (etInput == null) {
            return;
        }
        dialogMsg = null;
        String current = etInput.getText().toString();

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(16), dp(6), dp(16), dp(4));

        etFullEdit = new EditText(this);
        etFullEdit.setText(current);
        etFullEdit.setSelection(current.length());
        etFullEdit.setTextSize(15);
        etFullEdit.setGravity(Gravity.TOP | Gravity.START);
        etFullEdit.setMinLines(10);
        etFullEdit.setVerticalScrollBarEnabled(true);
        etFullEdit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        box.addView(etFullEdit, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(300)));

        tvFullCount = label("", 11);
        tvFullCount.setTextColor(COLOR_SUB);
        tvFullCount.setGravity(Gravity.END);
        tvFullCount.setText(current.length() + " 字");
        box.addView(tvFullCount, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        etFullEdit.addTextChangedListener(new android.text.TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }

            @Override
            public void onTextChanged(CharSequence s, int start, int before, int count) {
            }

            @Override
            public void afterTextChanged(android.text.Editable s) {
                if (tvFullCount != null) {
                    int n = s == null ? 0 : s.length();
                    tvFullCount.setText(n + " 字");
                }
            }
        });

        try {
            AppTheme.builder(this)
                    .setTitle("编辑文字")
                    .setView(box)
                    .setPositiveButton("确定", this)
                    .setNegativeButton("取消", this)
                    .show();
        } catch (Exception e) {
            etFullEdit = null;
            tvFullCount = null;
            toast("无法打开编辑框");
        }
    }

    /** 被电脑踢下线：显示「重新连接」入口并提示 */
    private void onKicked(String msg) {
        stopPolling();
        if (btnReconnect != null) {
            btnReconnect.setVisibility(View.VISIBLE);
        }
        if (tvStatus != null) {
            tvStatus.setText("状态：已被电脑断开");
            tvStatus.setTextColor(COLOR_ERR);
        }
        toast("已被电脑断开" + (msg == null || msg.isEmpty() ? "" : "：" + msg));
    }

    // ==================== 新内容轮询 / 提示 ====================

    private void loadSeenState() {
        seenMsgs.addAll(Prefs.getSeenMessages(this));
        msgsSeenReady = Prefs.isMessagesSeenReady(this);
    }

    private void saveSeenMsgs() {
        trimSeen(seenMsgs, 400);
        Prefs.setSeenMessages(this, seenMsgs);
    }

    /** 集合只保留最近 max 条，避免 SharedPreferences 无限膨胀 */
    private static void trimSeen(Set<String> set, int max) {
        while (set.size() > max) {
            java.util.Iterator<String> it = set.iterator();
            if (!it.hasNext()) {
                return;
            }
            it.remove();
        }
    }

    /** 新内容指纹：kind + dir + ts + 内容；服务端 ts 稳定，重复内容也能区分 */
    private static String msgFingerprint(HttpApi.MsgItem m) {
        if (m == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder();
        sb.append(m.kind).append('|').append(m.dir).append('|')
                .append(m.ts).append('|');
        if ("file".equals(m.kind)) {
            sb.append(m.name);
        } else {
            sb.append(m.text);
        }
        return sb.toString();
    }

    private void schedulePoll(long delay) {
        if (!polling || pollHandler == null) {
            return;
        }
        pollHandler.removeMessages(MSG_POLL);
        // 蓝牙模式没有 HTTP 接口，消息由 WebSocket 实时推进来
        if (LinkService.isBluetooth()) {
            stopPolling();
            return;
        }
        // 只有真正连着电脑才允许轮询；断开 / 被踢 / 服务停止后不再请求 /api/messages
        if (!LinkService.isConnected()) {
            return;
        }
        pollHandler.sendEmptyMessageDelayed(MSG_POLL, delay);
    }

    /** 取消已排队的轮询（断开、被踢、onDestroy 时调用） */
    private void stopPolling() {
        pollQueued = false;
        if (pollHandler != null) {
            pollHandler.removeMessages(MSG_POLL);
        }
    }

    private void startPoll() {
        if (!polling) {
            return;
        }
        if (!LinkService.isConnected() || LinkService.isBluetooth()) {
            stopPolling();
            return;
        }
        String ip = Prefs.getIp(this);
        if (ip == null || ip.isEmpty()) {
            stopPolling();
            return;
        }
        if (pollInFlight) {
            // 正在拉取：等这一轮结束后立刻再拉一次（WS 实时消息用）
            pollQueued = true;
            return;
        }
        pollInFlight = true;
        new Thread(new NetTask(this, NetTask.POLL, null), "cmlink-poll").start();
    }

    /** NetTask 在后台线程调用：拉统一会话流 */
    void pollInBg() {
        String ip = Prefs.getIp(this);
        int port = Prefs.getPort(this);
        pendingMsgsOk = false;
        pendingMsgs = null;
        if (ip == null || ip.isEmpty()) {
            postUiPoll();
            return;
        }
        try {
            pendingMsgs = HttpApi.listMessages(ip, port);
            pendingMsgsOk = true;
        } catch (Exception ignored) {
            // 电脑端暂时不可用：静默失败，下一轮再试
        }
        postUiPoll();
    }

    private void postUiPoll() {
        Handler h = pollHandler;
        if (h != null) {
            h.sendEmptyMessage(MSG_UI_POLL);
        }
    }

    private void applyPollResult() {
        if (!LinkService.isConnected() || LinkService.isBluetooth()) {
            // 断开后 / 蓝牙模式下到达的旧 HTTP 结果直接丢弃
            pendingMsgs = null;
            pendingMsgsOk = false;
            return;
        }
        List<HttpApi.MsgItem> list = pendingMsgs;
        if (pendingMsgsOk && list != null) {
            // 1) 乐观插入去重：服务端回传的同内容消息替换本地气泡
            boolean[] used = new boolean[list.size()];
            boolean pendingChanged = false;
            for (int i = localPending.size() - 1; i >= 0; i--) {
                HttpApi.MsgItem local = localPending.get(i);
                int best = -1;
                double bestDiff = 0;
                for (int j = 0; j < list.size(); j++) {
                    if (used[j]) {
                        continue;
                    }
                    HttpApi.MsgItem s = list.get(j);
                    if (!"text".equals(s.kind) || !"phone->pc".equals(s.dir)) {
                        continue;
                    }
                    // 服务端返回的设备名必须与本机一致（旧版无 device 时容忍为空）
                    if (s.device != null && !s.device.isEmpty()
                            && !s.device.equals(local.device)) {
                        continue;
                    }
                    if (!s.text.equals(local.text)) {
                        continue;
                    }
                    double diff = Math.abs(s.ts - local.ts);
                    // 同一段文字 + 发送方向 + 10 分钟内，视为服务端已确认这条乐观消息
                    if (diff <= 600 && (best < 0 || diff < bestDiff)) {
                        best = j;
                        bestDiff = diff;
                    }
                }
                if (best >= 0) {
                    used[best] = true;
                    localPending.remove(i);
                    pendingChanged = true;
                }
            }

            // 2) 新内容判断：电脑发来的 + 其它手机发来的；自己发的不算
            int newFiles = 0;
            int newTexts = 0;
            String newFileDevice = "";
            if (!msgsSeenReady) {
                // 首次启动：现有内容全部记为已见，不提示
                for (HttpApi.MsgItem m : list) {
                    if (isIncoming(m)) {
                        seenMsgs.add(msgFingerprint(m));
                    }
                }
                msgsSeenReady = true;
                Prefs.setMessagesSeenReady(this, true);
                saveSeenMsgs();
            } else {
                for (HttpApi.MsgItem m : list) {
                    if (!isIncoming(m)) {
                        continue;
                    }
                    if (seenMsgs.add(msgFingerprint(m))) {
                        if ("file".equals(m.kind)) {
                            newFiles++;
                            newFileDevice = m.device == null ? "" : m.device;
                        } else {
                            newTexts++;
                        }
                    }
                }
                if (newFiles + newTexts > 0) {
                    saveSeenMsgs();
                }
            }

            // 3) 更新会话列表
            boolean changed = !sameMsgs(messages, list);
            messages.clear();
            messages.addAll(list);
            if (changed || pendingChanged) {
                renderMessages();
            }

            if (newFiles > 0 || newTexts > 0) {
                showNewBanner(newFiles, newTexts);
                notifyNewContent(newFiles, newTexts, newFileDevice);
            }
        }
        pendingMsgs = null;
    }

    private static boolean sameMsgs(List<HttpApi.MsgItem> a, List<HttpApi.MsgItem> b) {
        if (a.size() != b.size()) {
            return false;
        }
        for (int i = 0; i < a.size(); i++) {
            HttpApi.MsgItem x = a.get(i);
            HttpApi.MsgItem y = b.get(i);
            if (!x.kind.equals(y.kind) || !x.dir.equals(y.dir) || x.ts != y.ts
                    || !x.device.equals(y.device)
                    || !x.text.equals(y.text) || !x.name.equals(y.name)
                    || x.size != y.size) {
                return false;
            }
        }
        return true;
    }

    private void showNewBanner(int files, int texts) {
        if (tvNewBanner == null) {
            return;
        }
        bannerFiles += files;
        bannerTexts += texts;
        tvNewBanner.setText(bannerText(bannerFiles, bannerTexts) + "，点击查看");
        tvNewBanner.setVisibility(View.VISIBLE);
    }

    private static String bannerText(int files, int texts) {
        if (files > 0 && texts > 0) {
            return "收到 " + files + " 个新文件，" + texts + " 条新文字";
        }
        if (files > 0) {
            return "收到 " + files + " 个新文件";
        }
        return "收到 " + texts + " 条新文字";
    }

    /** 点提示条 / 通知：清掉提示并定位到会话列表底部 */
    private void openConversationFromBanner() {
        bannerFiles = 0;
        bannerTexts = 0;
        if (tvNewBanner != null) {
            tvNewBanner.setVisibility(View.GONE);
        }
        if (page != null && convCard != null) {
            page.smoothScrollTo(0, convCard.getTop());
        }
        scrollMessagesToBottom();
    }

    /** 通知点击进入会话（从 onCreate / onNewIntent 读取） */
    private void handleLaunchIntent(Intent intent) {
        if (intent == null) {
            return;
        }
        Uri data = intent.getData();
        String scheme = data == null ? "" : data.getScheme();
        // 主 scheme heshu://，同时兼容旧链接 cmlink://（二维码字段完全一致）
        if ("heshu".equalsIgnoreCase(scheme) || "cmlink".equalsIgnoreCase(scheme)) {
            if ("bt".equals(data.getHost())) {
                handleBtDeeplink(data);
                return;
            }
            if ("pair".equals(data.getHost())) {
                handlePairDeeplink(data);
                return;
            }
        }
        try {
            if (intent.getBooleanExtra(EXTRA_OPEN_FILES, false)) {
                intent.removeExtra(EXTRA_OPEN_FILES);
                openConversationFromBanner();
            }
        } catch (Exception ignored) {
        }
    }

    /** heshu://pair（兼容 cmlink://pair）：严格校验 IP / 端口 / 6 位码；v2 直接取凭据，不自动配对 */
    private void handlePairDeeplink(Uri data) {
        String ip = data.getQueryParameter("ip");
        String portText = data.getQueryParameter("port");
        String code = data.getQueryParameter("code");
        String name = data.getQueryParameter("name");
        String v = data.getQueryParameter("v");

        String token = data.getQueryParameter("t");
        String key = data.getQueryParameter("k");
        String nonce = data.getQueryParameter("n");
        String udp = data.getQueryParameter("u");
        String ssid = data.getQueryParameter("ssid");
        String wifiPwd = data.getQueryParameter("pwd");
        boolean v2 = "2".equals(v)
                && validB64uLen(token, 32) && validB64uLen(key, 32)
                && validB64uLen(nonce, 16) && validB64uLen(udp, 32);

        // 内网地址任何时候都允许；公网 IPv4 / IPv6 只允许携带完整 v2 密钥的二维码，
        // 电脑端仍会校验 allow_wan + 访问码/签名 + Host 白名单。
        boolean hostOk = isValidPrivateIp(ip) || (v2 && isValidHost(ip));
        if (!hostOk) {
            toast("二维码地址非法" + (v2 ? "" : "或不是内网地址"));
            AppLog.add("拒绝二维码：地址不合法（v2=" + v2 + "）");
            return;
        }
        int port;
        try {
            port = Integer.parseInt(portText);
        } catch (Exception e) {
            toast("二维码端口非法");
            return;
        }
        if (port < 1 || port > 65535) {
            toast("二维码端口非法");
            return;
        }
        if (code == null || !code.matches("\\d{6}")) {
            toast("二维码配对码必须是 6 位数字");
            return;
        }

        Prefs.setIp(this, ip);
        // PC 热点码：先自动加入 Wi-Fi，再连接；普通二维码会清掉旧热点凭据
        if (v2 && ssid != null && !ssid.isEmpty() && ssid.length() <= 32
                && wifiPwd != null && wifiPwd.length() >= 8 && wifiPwd.length() <= 63) {
            pendingWifiSsid = ssid;
            pendingWifiPwd = wifiPwd;
            AppLog.add("二维码包含 PC 热点：" + ssid);
        } else {
            clearPendingWifi();
        }
        Prefs.setPort(this, port);
        Prefs.setPcName(this, name == null ? "" : name);
        if (etCode != null) {
            etCode.setText(code);
            etCode.setEnabled(!v2);   // v2 的 code 只展示，不参与配对
        }
        if (pairBox != null) {
            pairBox.setVisibility(View.VISIBLE);
        }

        if (v2) {
            Prefs.setPairCredentials(this, token, key, nonce, udp);
            Prefs.setNeedPair(this, false);
            HttpApi.setToken(token);
            HttpApi.setSigningKey(key);
            pendingV2Pair = true;
            AppLog.add("已读取 v2 配对二维码，等待用户确认");
            toast("已读取配对信息，请点「确认配对」");
        } else {
            pendingV2Pair = false;
            Prefs.setToken(this, "");
            Prefs.clearPairCredentials(this);
            HttpApi.setToken("");
            HttpApi.setSigningKey("");
            Prefs.setNeedPair(this, true);
            if (!Prefs.isLegacyMode(this)) {
                showLegacyWarningDialog();
            } else {
                toast("已读取 v1 配对信息，请点「确认配对」");
            }
        }
        refreshState();
    }

    /** v1 默认拒绝：必须用户显式开启兼容模式（仅调试） */
    private void showLegacyWarningDialog() {
        AppTheme.builder(this)
                .setTitle("v1 兼容模式默认关闭")
                .setMessage("该二维码是旧版 v1 配对，使用明文配对码，存在风险。\n"
                        + "v2 需要两端同时升级。如确需连接旧版电脑，请显式开启兼容模式。")
                .setPositiveButton("开启兼容模式（仅调试）", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        Prefs.setLegacyMode(MainActivity.this, true);
                        toast("已开启 v1 兼容模式，请点「确认配对」");
                    }
                })
                .setNegativeButton("取消", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        if (pairBox != null) {
                            pairBox.setVisibility(View.GONE);
                        }
                    }
                })
                .show();
    }

    /** heshu://bt（兼容 cmlink://bt）：MAC 正则 + v2 读取 k/n/u；同样需要用户点确认 */
    private void handleBtDeeplink(Uri data) {
        String mac = data.getQueryParameter("mac");
        String token = data.getQueryParameter("token");
        String name = data.getQueryParameter("name");
        String v = data.getQueryParameter("v");
        String key = data.getQueryParameter("k");
        String nonce = data.getQueryParameter("n");
        String udp = data.getQueryParameter("u");

        if (mac == null || !mac.matches("(?i)^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$")) {
            toast("蓝牙二维码 MAC 地址非法");
            return;
        }
        if (!validB64uLen(token, 32)) {
            toast("蓝牙二维码 token 非法");
            return;
        }
        boolean v2 = "2".equals(v);
        if (v2 && (!validB64uLen(key, 32) || !validB64uLen(nonce, 16)
                || !validB64uLen(udp, 32))) {
            toast("v2 蓝牙二维码缺少密钥信息");
            return;
        }
        Prefs.setBtPairCredentials(this, mac, token, v2 ? key : "",
                v2 ? nonce : "", v2 ? udp : "", name);
        Prefs.setBtMode(this, true);
        Prefs.setPcName(this, name == null ? "" : name);
        Prefs.setNeedPair(this, false);
        HttpApi.setToken(token);
        HttpApi.setSigningKey(v2 ? key : "");
        AppLog.add("蓝牙扫码：" + mac + "（v=" + (v2 ? 2 : 1) + "）");
        refreshState();

        AppTheme.builder(this)
                .setTitle("确认蓝牙配对")
                .setMessage("电脑「" + (name == null || name.isEmpty() ? mac : name)
                        + "」的配对信息已读取，是否启用蓝牙应急通道？")
                .setPositiveButton("确认配对", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        if (Build.VERSION.SDK_INT >= 31
                                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
                                != PackageManager.PERMISSION_GRANTED) {
                            requestPermissions(
                                    new String[]{Manifest.permission.BLUETOOTH_CONNECT},
                                    REQ_BT_CONNECT);
                        } else {
                            startBluetoothService();
                        }
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private static boolean isValidPrivateIp(String ip) {
        if (ip == null || !ip.matches("^\\d{1,3}(\\.\\d{1,3}){3}$")) {
            return false;
        }
        String[] p = ip.split("\\.");
        int[] a = new int[4];
        for (int i = 0; i < 4; i++) {
            try {
                a[i] = Integer.parseInt(p[i]);
            } catch (Exception e) {
                return false;
            }
            if (a[i] < 0 || a[i] > 255) {
                return false;
            }
        }
        return a[0] == 10
                || a[0] == 127
                || (a[0] == 172 && a[1] >= 16 && a[1] <= 31)
                || (a[0] == 192 && a[1] == 168)
                || (a[0] == 169 && a[1] == 254);
    }

    /** 合法的 IPv4 / IPv6 字面量（v2 二维码允许公网地址时使用） */
    private static boolean isValidHost(String ip) {
        if (ip == null || ip.isEmpty() || ip.length() > 64) {
            return false;
        }
        String h = ip.trim();
        if (h.matches("^\\d{1,3}(\\.\\d{1,3}){3}$")) {
            for (String part : h.split("\\.")) {
                try {
                    int v = Integer.parseInt(part);
                    if (v < 0 || v > 255) {
                        return false;
                    }
                } catch (Exception e) {
                    return false;
                }
            }
            return true;
        }
        if (h.indexOf(':') < 0) {
            return false;
        }
        if (h.startsWith("[") && h.endsWith("]")) {
            h = h.substring(1, h.length() - 1);
        }
        // 只允许十六进制、冒号与内嵌 IPv4 的点；带 %zone 的地址拒绝
        return h.matches("^[0-9a-fA-F:.]+$");
    }

    private static boolean validB64uLen(String s, int expectedBytes) {
        if (s == null || s.isEmpty()) {
            return false;
        }
        try {
            return HsCrypto.b64urlDecode(s).length == expectedBytes;
        } catch (Exception e) {
            return false;
        }
    }

    private void ensureMsgChannel() {
        if (Build.VERSION.SDK_INT < 26) {
            return;
        }
        try {
            NotificationManager nm =
                    (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) {
                return;
            }
            NotificationChannel ch = new NotificationChannel(MSG_CHANNEL_ID,
                    "新内容提醒", NotificationManager.IMPORTANCE_DEFAULT);
            ch.setDescription("电脑传来新文件或文字时提醒");
            nm.createNotificationChannel(ch);
        } catch (Exception ignored) {
        }
    }

    /** 通知正文：文件优先按发送方设备名描述 */
    private static String notifyText(int files, int texts, String device) {
        if (files > 0) {
            String who = (device == null || device.isEmpty()) ? "电脑" : device;
            String s = who + " 发来" + (files > 1 ? " " + files + " 个文件" : "文件");
            if (texts > 0) {
                s += "，另有 " + texts + " 条新文字";
            }
            return s;
        }
        return "收到 " + texts + " 条新文字";
    }

    private void notifyNewContent(int files, int texts, String fileDevice) {
        try {
            NotificationManager nm =
                    (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) {
                return;
            }
            Intent launch = new Intent(this, MainActivity.class);
            launch.putExtra(EXTRA_OPEN_FILES, true);
            launch.setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) {
                flags |= PendingIntent.FLAG_IMMUTABLE;
            }
            PendingIntent pi = PendingIntent.getActivity(this, 1, launch, flags);

            Notification.Builder b;
            if (Build.VERSION.SDK_INT >= 26) {
                b = new Notification.Builder(this, MSG_CHANNEL_ID);
            } else {
                b = new Notification.Builder(this);
            }
            b.setSmallIcon(android.R.drawable.stat_sys_download_done)
                    .setContentTitle("手机互传")
                    .setContentText(notifyText(files, texts, fileDevice))
                    .setAutoCancel(true)
                    .setContentIntent(pi);
            nm.notify(NOTIF_MSG_ID, b.build());
        } catch (Exception ignored) {
        }
    }

    // ==================== 通知授权 / 权限 ====================

    private boolean hasNotificationAccess() {
        try {
            String flat = Settings.Secure.getString(getContentResolver(),
                    "enabled_notification_listeners");
            return flat != null && flat.contains(getPackageName());
        } catch (Exception e) {
            return false;
        }
    }

    private void openNotificationAccess() {
        try {
            startActivity(new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS));
        } catch (Exception e) {
            try {
                startActivity(new Intent(
                        "android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS"));
            } catch (Exception e2) {
                toast("无法打开系统设置页，请手动到「通知使用权」里开启");
            }
        }
    }

    private void requestNotificationPermission() {
        try {
            if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(
                        new String[]{android.Manifest.permission.POST_NOTIFICATIONS},
                        REQ_NOTIF_PERM);
            }
        } catch (Exception ignored) {
        }
    }

    // ==================== 主题 / 隐私 / 剪贴板历史 / 信任设备 ====================

    private String themeButtonText() {
        return "主题：" + AppTheme.modeLabel(this, AppTheme.getMode(this));
    }

    private String consentButtonText() {
        int on = 0;
        for (String cap : PrivacyConsent.all()) {
            if (PrivacyConsent.isGranted(this, cap)) {
                on++;
            }
        }
        return "隐私与同意（已开启 " + on + "/3）";
    }

    /** 浅色 -> 深色 -> 跟随系统 三态循环；recreate 让所有界面按新主题重建 */
    private void toggleTheme() {
        int next = AppTheme.nextMode(AppTheme.getMode(this));
        AppTheme.setMode(this, next);
        AppLog.add("主题切换为：" + AppTheme.modeLabel(this, next));
        recreate();
    }

    /**
     * 隐私同意对话框：剪贴板 / 通知 / 麦克风 三项分别开关，默认全关。
     * 首启弹一次（firstRun=true），之后从设置区随时打开修改（可撤回）。
     */
    private void showConsentDialog(final boolean firstRun) {
        final Switch swC = new Switch(this);
        swC.setText("剪贴板同步（复制内容可同步到电脑）");
        swC.setTextSize(14);
        swC.setChecked(PrivacyConsent.isGranted(this, PrivacyConsent.CLIPBOARD));

        final Switch swN = new Switch(this);
        swN.setText("通知转发与回复（需要「通知使用权」）");
        swN.setTextSize(14);
        swN.setChecked(PrivacyConsent.isGranted(this, PrivacyConsent.NOTIFICATIONS));

        final Switch swM = new Switch(this);
        swM.setText("手机麦克风（声音实时发送到电脑）");
        swM.setTextSize(14);
        swM.setChecked(PrivacyConsent.isGranted(this, PrivacyConsent.MIC));

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(16), dp(6), dp(16), dp(4));
        TextView tip = label("三项默认关闭，可分别开启；随时可撤回，撤回后立即停止采集"
                + "并清空本地缓存。", 11);
        tip.setTextColor(COLOR_SUB);
        box.addView(tip);
        box.addView(swC);
        box.addView(swN);
        box.addView(swM);

        try {
            AppTheme.builder(this)
                    .setTitle(firstRun ? "使用前请确认隐私项" : "隐私与同意")
                    .setView(box)
                    .setPositiveButton("保存", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface d, int which) {
                            PrivacyConsent.setGranted(MainActivity.this,
                                    PrivacyConsent.CLIPBOARD, swC.isChecked());
                            PrivacyConsent.setGranted(MainActivity.this,
                                    PrivacyConsent.NOTIFICATIONS, swN.isChecked());
                            PrivacyConsent.setGranted(MainActivity.this,
                                    PrivacyConsent.MIC, swM.isChecked());
                            if (firstRun) {
                                PrivacyConsent.markAsked(MainActivity.this);
                            }
                            LinkService.pushPermissions(MainActivity.this);
                            if (swClip != null) {
                                swClip.setChecked(swC.isChecked());
                            }
                            if (swNotify != null) {
                                swNotify.setChecked(swN.isChecked());
                            }
                            if (btnConsent != null) {
                                btnConsent.setText(consentButtonText());
                            }
                            syncWatcher();
                            refreshState();
                            AppLog.add("隐私同意已更新："
                                    + (swC.isChecked() ? "剪贴板 " : "")
                                    + (swN.isChecked() ? "通知 " : "")
                                    + (swM.isChecked() ? "麦克风" : ""));
                            if (swN.isChecked() && !hasNotificationAccess()) {
                                openNotificationAccess();
                            }
                        }
                    })
                    .setNegativeButton(firstRun ? "暂不开启" : "取消",
                            new DialogInterface.OnClickListener() {
                                @Override
                                public void onClick(DialogInterface d, int which) {
                                    if (firstRun) {
                                        PrivacyConsent.markAsked(MainActivity.this);
                                    }
                                }
                            })
                    .show();
        } catch (Exception e) {
            AppLog.add("隐私弹窗失败：" + e.getMessage());
        }
    }

    /** 剪贴板历史：搜索 / 置顶（长按）/ 复制（单击）/ 清空 */
    private void showClipboardHistory() {
        if (!PrivacyConsent.isGranted(this, PrivacyConsent.CLIPBOARD)) {
            toast("请先允许剪贴板同步");
            showConsentDialog(false);
            return;
        }
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(14), dp(6), dp(14), dp(4));

        historySearch = new EditText(this);
        historySearch.setHint("搜索历史内容");
        historySearch.setTextSize(14);
        historySearch.setSingleLine(true);
        box.addView(historySearch, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        historyBox = new LinearLayout(this);
        historyBox.setOrientation(LinearLayout.VERTICAL);
        historyBox.setPadding(0, dp(6), 0, dp(6));
        ScrollView sv = new ScrollView(this);
        sv.setBackgroundColor(COLOR_INPUT_BG);
        sv.addView(historyBox, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        box.addView(sv, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(320)));

        historySearch.addTextChangedListener(new android.text.TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }

            @Override
            public void onTextChanged(CharSequence s, int start, int before, int count) {
            }

            @Override
            public void afterTextChanged(android.text.Editable s) {
                renderHistoryList();
            }
        });

        try {
            AlertDialog d = AppTheme.builder(this)
                    .setTitle("剪贴板历史（最近 100 条）")
                    .setView(box)
                    .setPositiveButton("清空", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dlg, int which) {
                            int n = ClipboardHistory.get(MainActivity.this).clear(true);
                            AppLog.add("已清空剪贴板历史 " + n + " 条（保留置顶）");
                            toast("已清空（置顶条目保留）");
                        }
                    })
                    .setNeutralButton("立即同步", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dlg, int which) {
                            LinkService.requestClipboardHistory(50);
                            toast("已请求电脑同步历史");
                        }
                    })
                    .setNegativeButton("关闭", null)
                    .create();
            historyDialog = d;
            d.show();
            renderHistoryList();
        } catch (Exception e) {
            toast("无法打开剪贴板历史");
        }
    }

    private void renderHistoryList() {
        if (historyBox == null) {
            return;
        }
        historyBox.removeAllViews();
        String q = historySearch == null ? "" : historySearch.getText().toString();
        List<ClipboardHistory.Item> list = ClipboardHistory.get(this).search(q, 100);
        if (list.isEmpty()) {
            TextView empty = label("暂无记录", 12);
            empty.setTextColor(COLOR_SUB);
            empty.setPadding(dp(8), dp(10), dp(8), dp(10));
            historyBox.addView(empty);
            return;
        }
        for (ClipboardHistory.Item it : list) {
            TextView tv = new TextView(this);
            String dir = "pc".equals(it.direction) ? "电脑 → 手机" : "手机 → 电脑";
            tv.setText((it.pinned ? "📌 " : "") + it.preview + "\n" + dir
                    + " · " + it.timeText());
            tv.setTextSize(12);
            tv.setTextColor(COLOR_TEXT);
            tv.setPadding(dp(8), dp(6), dp(8), dp(6));
            tv.setLineSpacing(dp(2), 1f);
            tv.setBackground(roundBg(COLOR_CARD));
            tv.setTag(it);
            tv.setOnClickListener(this);
            tv.setOnLongClickListener(this);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.topMargin = dp(4);
            historyBox.addView(tv, lp);
        }
    }

    /** 已配对设备：查看 / 删除（删除时清 token 与 key） */
    private void showTrustedDevices() {
        final List<TrustStore.Device> list = TrustStore.get(this).list();
        if (list.isEmpty()) {
            dialog("已配对设备", "还没有记录。扫码配对成功后，电脑会出现在这里。");
            return;
        }
        String[] names = new String[list.size()];
        for (int i = 0; i < list.size(); i++) {
            TrustStore.Device d = list.get(i);
            names[i] = d.label() + "\n" + (d.addr.isEmpty() ? "—" : d.addr)
                    + " · " + d.lastSeenText();
        }
        try {
            AppTheme.builder(this)
                    .setTitle("已配对设备")
                    .setItems(names, new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dlg, int which) {
                            confirmRemoveDevice(list.get(which));
                        }
                    })
                    .setNegativeButton("关闭", null)
                    .show();
        } catch (Exception e) {
            toast("无法打开设备列表");
        }
    }

    private void confirmRemoveDevice(final TrustStore.Device device) {
        if (device == null) {
            return;
        }
        AppTheme.builder(this)
                .setTitle("删除设备")
                .setMessage("删除「" + device.label() + "」后需要重新扫码配对。"
                        + "如果它正是当前连接的电脑，本机保存的 token 与会话密钥会一并清除。")
                .setPositiveButton("删除", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dlg, int which) {
                        TrustStore.get(MainActivity.this).remove(device.id);
                        if (isCurrentTarget(device)) {
                            Prefs.clearPairCredentials(MainActivity.this);
                            Prefs.setNeedPair(MainActivity.this, true);
                            HttpApi.setToken("");
                            HttpApi.setSigningKey("");
                            LinkService.stop(MainActivity.this);
                        }
                        AppLog.add("已删除信任设备：" + device.label());
                        toast("已删除，需重新配对");
                        refreshState();
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private boolean isCurrentTarget(TrustStore.Device device) {
        if (device == null) {
            return false;
        }
        String addr = Prefs.getIp(this) + ":" + Prefs.getPort(this);
        if (addr.equals(device.addr)) {
            return true;
        }
        String bt = "bluetooth:" + Prefs.getBtMac(this);
        return bt.equals(device.addr);
    }

    /** capability_update：提示并停掉对应功能 */
    private void onCapabilityChanged(String notice) {
        boolean clipboardBlocked = notice != null && notice.contains("剪贴板");
        boolean micBlocked = notice != null && notice.contains("麦克风");
        if (clipboardBlocked && swClip != null && swClip.isChecked()) {
            // 只是"本次会话被电脑拒绝"，不代表用户撤回同意：不要触发清缓存
            swClip.setOnCheckedChangeListener(null);
            swClip.setChecked(false);
            swClip.setOnCheckedChangeListener(this);
        }
        if (micBlocked && micSender != null
                && micSender.getState() != MicSender.State.IDLE) {
            micSender.stop();
        }
        if (notice != null && !notice.isEmpty()) {
            AppLog.add("电脑端能力限制：" + notice);
            toast("电脑端限制：" + notice);
        }
        syncWatcher();
        refreshState();
    }

    // ==================== 杂项 ====================

    private void runBg(final Runnable task) {
        Thread t = new Thread(task, "cmlink-ui-bg");
        t.setDaemon(true);
        t.start();
    }

    private void toast(String msg) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show();
    }

    private void dialog(String title, String message) {
        try {
            AppTheme.builder(this)
                    .setTitle(title)
                    .setMessage(message)
                    .setPositiveButton("知道了", null)
                    .show();
        } catch (Exception ignored) {
        }
    }
}
