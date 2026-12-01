package io.heshu.hs;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.OpenableColumns;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.security.DigestOutputStream;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

/**
 * PC 端 HTTP 接口的封装：配对、列文件、上传、下载。
 * v2：所有请求带 X-Transfer-Token / X-HS-Sig / X-HS-Client（hs-android-v2）。
 * 所有方法都是阻塞的，必须在子线程调用。
 */
public final class HttpApi {

    private static final int CONNECT_TIMEOUT = 6000;
    private static final int READ_TIMEOUT = 15000;

    /** 默认标识；真实版本在 MainActivity.onCreate 用资源覆盖 */
    private static volatile String sUserAgent = "hs-android-v2";
    private static volatile String sToken = "";
    /** 3.x：稳定设备 ID（32 hex），每个请求都带 X-HS-Device 供 PC 绑定信任 */
    private static volatile String sDeviceId = "";
    private static volatile byte[] sSignKey;
    /** HTTP 签名 seq 与 WS seq 独立，从 1 开始单调递增 */
    private static final AtomicLong sSeq = new AtomicLong(1);
    /*
     * 注意：电脑端要求 X-HS-Sig 的 seq 严格递增。多个请求并发时，后发起的
     * 请求可能先被服务端校验，导致先发起（seq 更小）的上传被判「seq 不递增」
     * 而返回 403。所以所有真正发 HTTP 的方法都加 synchronized，一次只跑一个
     * 请求，保证 seq 顺序与服务端处理顺序一致（长上传期间轮询会稍等）。
     */

    private HttpApi() {
    }

    public static void setUserAgent(String ua) {
        sUserAgent = (ua == null || ua.isEmpty()) ? "hs-android-v2" : ua;
    }

    public static void setToken(String token) {
        sToken = token == null ? "" : token;
    }

    /** IPv6 字面量在 URL 里必须加方括号；域名 / IPv4 原样返回 */
    private static String hostForUrl(String ip) {
        String h = ip == null ? "" : ip.trim();
        if (h.startsWith("[") && h.endsWith("]")) {
            return h;
        }
        return h.indexOf(':') >= 0 ? "[" + h + "]" : h;
    }

    /** 由 DeviceIdentity.get(context) 设置；只上报哈希，不上报原始 ANDROID_ID */
    public static void setDeviceId(String deviceId) {
        sDeviceId = deviceId == null ? "" : deviceId;
    }

    /** 由二维码里的 b64url key32 设置 HTTP 签名密钥（不落明文） */
    public static void setSigningKey(String b64uKey) {
        try {
            sSignKey = (b64uKey == null || b64uKey.isEmpty())
                    ? null : HsCrypto.b64urlDecode(b64uKey);
        } catch (Exception e) {
            sSignKey = null;
        }
    }

    /** 所有请求统一加 App 标识、token、v2 签名头 */
    private static void applyHeaders(HttpURLConnection conn, String method, String path,
                                     byte[] body) throws IOException {
        applyHeaders(conn, method, path, body, null);
    }

    private static void applyHeaders(HttpURLConnection conn, String method, String path,
                                     byte[] body, String bodySha256Hex) throws IOException {
        conn.setRequestProperty("X-Client", "app");
        conn.setRequestProperty("User-Agent", sUserAgent);
        conn.setRequestProperty("X-HS-Client", "hs-android-v2");
        String did = sDeviceId;
        if (did != null && !did.isEmpty()) {
            conn.setRequestProperty("X-HS-Device", did);
        }
        String t = sToken;
        if (t != null && !t.isEmpty()) {
            conn.setRequestProperty("X-Transfer-Token", t);
        }
        byte[] key = sSignKey;
        if (key != null && key.length >= 16) {
            long seq = sSeq.getAndIncrement();
            try {
                String header = bodySha256Hex != null
                        ? HsCrypto.httpSignHeaderWithBodyHex(key, method, path,
                                bodySha256Hex, seq)
                        : HsCrypto.httpSignHeader(key, method, path,
                                body == null ? new byte[0] : body, seq);
                conn.setRequestProperty("X-HS-Sig", header);
            } catch (Exception e) {
                throw new IOException("请求签名失败", e);
            }
        }
    }

    public interface Progress {
        void onProgress(int percent, String message);
    }

    public static class PairResult {
        public boolean ok;
        public String token = "";
        public String key = "";
        public String nonce = "";
        public String udpSecret = "";
        public String error = "";
    }

    public static class FileItem {
        public String name = "";
        public long size;
        public String sizeText = "";
        public String type = "other";      // image / video / audio / text / pdf / other
        public String mime = "";
        public long mtime;
    }

    /** /api/preview 的返回结果（文本预览，最多前 8KB） */
    public static class PreviewResult {
        public String name = "";
        public String type = "text";
        public long size;
        public boolean truncated;
        public String content = "";
    }

    /**
     * /api/messages 里的一条会话消息。
     */
    public static class MsgItem {
        public String kind = "";
        public String dir = "";
        public String device = "";
        public String text = "";
        public String name = "";
        public long size;
        public String sizeText = "";
        public String path = "";
        public String time = "";
        public double ts;
        public String id = "";
        public String group = "";
        public String toDevice = "";
        /** 组合消息里的文件（由 group 聚合出来，不直接从 JSON 读取） */
        public java.util.List<MsgItem> files = new java.util.ArrayList<MsgItem>();
    }

    // ==================== 配对 ====================

    /**
     * v1 兼容配对：POST /api/pair。v2 二维码已预注册 token，不走此步。
     */
    public static synchronized PairResult pair(String ip, int port, String code, String device) throws IOException {
        PairResult res = new PairResult();
        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + "/api/pair").openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            JSONObject body = new JSONObject();
            try {
                body.put("code", code == null ? "" : code.trim());
                body.put("device", device == null ? "" : device);
                if (sSignKey != null) {
                    body.put("v", 2);
                }
            } catch (Exception e) {
                throw new IOException("构造请求失败");
            }
            byte[] data = body.toString().getBytes("UTF-8");
            applyHeaders(conn, "POST", "/api/pair", data);
            conn.setFixedLengthStreamingMode(data.length);

            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.flush();
            os.close();

            int httpCode = conn.getResponseCode();
            InputStream is = httpCode >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(is);
            try {
                JSONObject o = new JSONObject(text);
                res.ok = o.optBoolean("ok", false);
                res.token = o.optString("token", "");
                res.error = o.optString("error", "");
            } catch (Exception e) {
                res.ok = false;
                res.error = "响应格式错误(HTTP " + httpCode + ")";
            }
            if (res.ok && res.token.isEmpty()) {
                res.ok = false;
                res.error = "服务端未返回 token";
            }
            if (!res.ok && res.error.isEmpty()) {
                res.error = "配对失败(HTTP " + httpCode + ")";
            }
            return res;
        } finally {
            conn.disconnect();
        }
    }

    /**
     * v2 局域网自动发现配对：电脑同意连接后下发一次性 grant_code，
     * 手机用它换取 token + 会话密钥（60 秒内有效、单次使用、绑定来源 IP）。
     */
    public static synchronized PairResult pairGrant(String ip, int port, String grantCode,
                                       String device) throws IOException {
        PairResult res = new PairResult();
        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + "/api/pair").openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            JSONObject body = new JSONObject();
            try {
                body.put("v", 2);
                body.put("grant_code", grantCode == null ? "" : grantCode.trim());
                body.put("device", device == null ? "" : device);
            } catch (Exception e) {
                throw new IOException("构造请求失败");
            }
            byte[] data = body.toString().getBytes("UTF-8");
            applyHeaders(conn, "POST", "/api/pair", data);
            conn.setFixedLengthStreamingMode(data.length);

            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.flush();
            os.close();

            int httpCode = conn.getResponseCode();
            InputStream is = httpCode >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(is);
            try {
                JSONObject o = new JSONObject(text);
                res.ok = o.optBoolean("ok", false);
                res.token = o.optString("token", "");
                res.key = o.optString("key", "");
                res.nonce = o.optString("nonce", "");
                res.udpSecret = o.optString("udp_secret", "");
                res.error = o.optString("error", "");
            } catch (Exception e) {
                res.ok = false;
                res.error = "响应格式错误(HTTP " + httpCode + ")";
            }
            if (res.ok && (res.token.isEmpty() || res.key.isEmpty())) {
                res.ok = false;
                res.error = "服务端未返回完整配对凭据";
            }
            if (!res.ok && res.error.isEmpty()) {
                res.error = "配对失败(HTTP " + httpCode + ")";
            }
            return res;
        } finally {
            conn.disconnect();
        }
    }

    public static synchronized List<FileItem> listFiles(String ip, int port) throws IOException {
        List<FileItem> out = new ArrayList<FileItem>();
        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + "/api/files").openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("GET");
            applyHeaders(conn, "GET", "/api/files", new byte[0]);
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code + " " + readAll(conn.getErrorStream()));
            }
            String text = readAll(conn.getInputStream());
            JSONObject o = new JSONObject(text);
            JSONArray arr = o.optJSONArray("items");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject it = arr.optJSONObject(i);
                    if (it == null) {
                        continue;
                    }
                    FileItem f = new FileItem();
                    f.name = it.optString("name", "");
                    f.size = it.optLong("size", 0);
                    f.sizeText = it.optString("size_text", "");
                    f.type = it.optString("type", "");
                    if (f.type.isEmpty()) {
                        f.type = "other";
                    }
                    f.mime = it.optString("mime", "");
                    f.mtime = it.optLong("mtime", 0);
                    if (!f.name.isEmpty()) {
                        out.add(f);
                    }
                }
            }
            return out;
        } catch (org.json.JSONException e) {
            throw new IOException("文件列表格式错误");
        } finally {
            conn.disconnect();
        }
    }

    // ==================== 统一会话流 ====================

    public static synchronized List<MsgItem> listMessages(String ip, int port) throws IOException {
        List<MsgItem> out = new ArrayList<MsgItem>();
        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + "/api/messages").openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("GET");
            applyHeaders(conn, "GET", "/api/messages", new byte[0]);
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code + " " + readAll(conn.getErrorStream()));
            }
            JSONObject o = new JSONObject(readAll(conn.getInputStream()));
            out.addAll(parseMessages(o));
            return out;
        } catch (org.json.JSONException e) {
            throw new IOException("会话列表格式错误");
        } finally {
            conn.disconnect();
        }
    }

    /** 把 /api/messages 返回的 items 数组解析成消息列表 */
    private static List<MsgItem> parseMessages(JSONObject o) throws org.json.JSONException {
        List<MsgItem> out = new ArrayList<MsgItem>();
        JSONArray arr = o.optJSONArray("items");
        if (arr == null) {
            return out;
        }
        for (int i = 0; i < arr.length(); i++) {
            JSONObject it = arr.optJSONObject(i);
            if (it == null) {
                continue;
            }
            MsgItem m = new MsgItem();
            m.kind = it.optString("kind", "");
            m.dir = it.optString("dir", "");
            m.device = it.optString("device", "");
            m.text = it.optString("text", "");
            m.name = it.optString("name", "");
            m.size = it.optLong("size", 0);
            m.sizeText = it.optString("size_text", "");
            m.path = it.optString("path", "");
            m.time = it.optString("time", "");
            m.ts = it.optDouble("ts", 0);
            m.id = it.optString("id", "");
            m.group = it.optString("group", "");
            m.toDevice = it.optString("to_device", "");
            if ("text".equals(m.kind) && m.text.isEmpty()) {
                continue;
            }
            if ("file".equals(m.kind) && m.name.isEmpty()) {
                continue;
            }
            if (!"text".equals(m.kind) && !"file".equals(m.kind)) {
                continue;
            }
            out.add(m);
        }
        return out;
    }

    /** 删除一条消息；返回删除后的会话列表 */
    public static List<MsgItem> deleteMessage(String ip, int port, String token,
                                              MsgItem m) throws IOException {
        JSONObject body = new JSONObject();
        try {
            body.put("id", m == null ? "" : m.id);
            body.put("group", m == null ? "" : m.group);
            body.put("kind", m == null ? "" : m.kind);
            body.put("dir", m == null ? "" : m.dir);
            body.put("ts", m == null ? 0 : m.ts);
            body.put("name", m == null ? "" : m.name);
            body.put("text", m == null ? "" : m.text);
        } catch (org.json.JSONException e) {
            throw new IOException("构造请求失败");
        }
        return postMessageAction(ip, port, token, "/api/message_delete", body);
    }

    /** 清空会话；返回空列表 */
    public static List<MsgItem> clearMessages(String ip, int port,
                                              String token) throws IOException {
        JSONObject body = new JSONObject();
        try {
            body.put("all", true);
        } catch (org.json.JSONException e) {
            throw new IOException("构造请求失败");
        }
        return postMessageAction(ip, port, token, "/api/messages_clear", body);
    }

    private static synchronized List<MsgItem> postMessageAction(String ip, int port,
                                                   String token, String path,
                                                   JSONObject body)
            throws IOException {
        if (token != null && !token.isEmpty()) {
            sToken = token;
        }
        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + path).openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            byte[] data = body.toString().getBytes("UTF-8");
            applyHeaders(conn, "POST", path, data);
            conn.setFixedLengthStreamingMode(data.length);
            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.flush();
            os.close();
            int code = conn.getResponseCode();
            String text = readAll(code >= 400
                    ? conn.getErrorStream() : conn.getInputStream());
            if (code != 200) {
                throw new IOException("HTTP " + code + " " + text);
            }
            return parseMessages(new JSONObject(text));
        } catch (org.json.JSONException e) {
            throw new IOException("返回格式错误");
        } finally {
            conn.disconnect();
        }
    }

    // ==================== 文字互传 ====================

    public static synchronized boolean sendText(String ip, int port, String token, String text)
            throws IOException {
        if (token != null && !token.isEmpty()) {
            sToken = token;
        }
        String url = "http://" + hostForUrl(ip) + ":" + port + "/api/text";
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            JSONObject body = new JSONObject();
            try {
                body.put("text", text == null ? "" : text);
            } catch (Exception e) {
                throw new IOException("构造请求失败");
            }
            byte[] data = body.toString().getBytes("UTF-8");
            applyHeaders(conn, "POST", "/api/text", data);
            conn.setFixedLengthStreamingMode(data.length);

            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.flush();
            os.close();

            int code = conn.getResponseCode();
            String resp = readAll(code >= 400 ? conn.getErrorStream() : conn.getInputStream());
            if (code != 200) {
                throw new IOException("HTTP " + code + " " + resp);
            }
            try {
                return new JSONObject(resp).optBoolean("ok", true);
            } catch (Exception e) {
                return true;
            }
        } finally {
            conn.disconnect();
        }
    }

    // ==================== 文本预览 ====================

    public static synchronized PreviewResult preview(String ip, int port, String name) throws IOException {
        PreviewResult res = new PreviewResult();
        String url = "http://" + hostForUrl(ip) + ":" + port + "/api/preview?name="
                + URLEncoder.encode(name == null ? "" : name, "UTF-8");
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(READ_TIMEOUT);
            conn.setRequestMethod("GET");
            applyHeaders(conn, "GET", "/api/preview", new byte[0]);
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code + " " + readAll(conn.getErrorStream()));
            }
            JSONObject o = new JSONObject(readAll(conn.getInputStream()));
            res.name = o.optString("name", name);
            res.type = o.optString("type", "");
            res.size = o.optLong("size", 0);
            res.truncated = o.optBoolean("truncated", false);
            res.content = o.optString("content", "");
            return res;
        } catch (org.json.JSONException e) {
            throw new IOException("预览内容格式错误");
        } finally {
            conn.disconnect();
        }
    }

    // ==================== 预览用缓存下载 ====================

    public static synchronized File downloadToCache(Context context, String ip, int port, String name)
            throws IOException {
        String safe = sanitizeName(name);
        String path = "/download/" + encodePath(name);
        String url = "http://" + hostForUrl(ip) + ":" + port + path;
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(60000);
            conn.setRequestMethod("GET");
            applyHeaders(conn, "GET", path, new byte[0]);
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code);
            }
            InputStream in = conn.getInputStream();
            if (in == null) {
                throw new IOException("响应为空");
            }
            File dir = new File(context.getCacheDir(), "preview");
            if (!dir.exists() && !dir.mkdirs()) {
                throw new IOException("无法创建缓存目录");
            }
            File out = new File(dir, safe);
            long written = copy(in, new FileOutputStream(out));
            if (written <= 0) {
                throw new IOException("文件内容为空");
            }
            return out;
        } finally {
            conn.disconnect();
        }
    }

    // ==================== 上传 ====================

    public static int upload(Context context, String ip, int port,
                             List<Uri> uris, Progress progress) throws IOException {
        return upload(context, ip, port, uris, progress, null, null, null);
    }

    public static int upload(Context context, String ip, int port,
                             List<Uri> uris, Progress progress,
                             List<String> savedNames) throws IOException {
        return upload(context, ip, port, uris, progress, savedNames, null, null);
    }

    /**
     * 上传附件；text/group 非空时把「文字 + 文件」放进同一个 multipart 请求，
     * 电脑端据此合并成一条消息：要么整条成功，要么整条失败后重试。
     *
     * 请求体不再整体落到手机缓存再发送：先读一遍量出真实长度（顺带算签名摘要），
     * 再流式发送。这样大文件不会因缓存空间不足失败，也能纠正部分
     * 内容提供方 SIZE 字段不准确导致的长短不符。
     */
    public static synchronized int upload(Context context, String ip, int port,
                             List<Uri> uris, Progress progress,
                             List<String> savedNames, String text, String group)
            throws IOException {
        ContentResolver cr = context.getContentResolver();
        List<Part> parts = new ArrayList<Part>();

        if (uris != null) {
            for (Uri uri : uris) {
                if (uri == null) {
                    continue;
                }
                String name = queryName(cr, uri);
                String type = cr.getType(uri);
                if (type == null || type.isEmpty()) {
                    type = "application/octet-stream";
                }
                long size = querySize(cr, uri);
                if (size < 0) {
                    File tmp = new File(context.getCacheDir(), "cmlink_up_" + System.nanoTime());
                    InputStream in = cr.openInputStream(uri);
                    if (in == null) {
                        // 读不到就直接报错，不能悄悄少发一个文件
                        throw new IOException("无法读取所选文件");
                    }
                    long written = copy(in, new FileOutputStream(tmp));
                    parts.add(new Part(name, type, written, tmp, null));
                } else {
                    parts.add(new Part(name, type, size, null, uri));
                }
            }
        }

        String boundary = "----CMLinkBoundary" + System.currentTimeMillis()
                + "x" + Long.toHexString(System.nanoTime());
        byte[] fieldsPrefix = buildFields(boundary, text, group);
        if (parts.isEmpty() && fieldsPrefix.length == 0) {
            return 0;
        }
        byte[] tail = ("--" + boundary + "--\r\n").getBytes("UTF-8");
        for (Part p : parts) {
            p.header = ("--" + boundary + "\r\n"
                    + "Content-Disposition: form-data; name=\"file\"; filename=\""
                    + escapeFilename(p.name) + "\"\r\n"
                    + "Content-Type: " + p.type + "\r\n\r\n").getBytes("UTF-8");
        }

        long total;
        String digestHex = null;
        try {
            // 第一遍只读不写：量出真实请求体长度，需要签名时同时算出 SHA-256
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            DigestOutputStream sink = new DigestOutputStream(new NullOutputStream(), md);
            total = writeBody(sink, fieldsPrefix, parts, tail, cr, null, 0);
            sink.flush();
            if (sSignKey != null && sSignKey.length >= 16) {
                digestHex = hex(md.digest());
            }
        } catch (Exception e) {
            for (Part p : parts) {
                if (p.file != null) {
                    try {
                        p.file.delete();
                    } catch (Exception ignored) {
                    }
                }
            }
            String m = e.getMessage();
            throw new IOException("读取文件失败" + (m == null || m.isEmpty() ? "" : "：" + m), e);
        }

        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + "/api/upload").openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(120000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type",
                    "multipart/form-data; boundary=" + boundary);
            applyHeaders(conn, "POST", "/api/upload", null, digestHex);
            conn.setFixedLengthStreamingMode(total);
            OutputStream os = new BufferedOutputStream(conn.getOutputStream(), 64 * 1024);
            long sent = writeBody(os, fieldsPrefix, parts, tail, cr, progress, total);
            os.flush();
            os.close();
            if (sent != total) {
                throw new IOException("文件在发送过程中被修改，请重试");
            }

            int code = conn.getResponseCode();
            String resp = readAll(code >= 400
                    ? conn.getErrorStream() : conn.getInputStream());
            if (code != 200) {
                String reason = resp;
                try {
                    String err = new JSONObject(resp).optString("error", "");
                    if (!err.isEmpty()) {
                        reason = err;
                    }
                } catch (Exception ignored) {
                }
                throw new IOException("HTTP " + code
                        + (reason.isEmpty() ? "" : " " + reason));
            }
            try {
                JSONObject o = new JSONObject(resp);
                if (savedNames != null) {
                    JSONArray files = o.optJSONArray("files");
                    if (files != null) {
                        for (int i = 0; i < files.length(); i++) {
                            JSONObject it = files.optJSONObject(i);
                            String n = it == null ? "" : it.optString("name", "");
                            if (!n.isEmpty()) {
                                savedNames.add(n);
                            }
                        }
                    }
                }
                return o.optInt("count", parts.size());
            } catch (Exception e) {
                return parts.size();
            }
        } finally {
            conn.disconnect();
            for (Part p : parts) {
                if (p.file != null) {
                    try {
                        p.file.delete();
                    } catch (Exception ignored) {
                    }
                }
            }
        }
    }

    /** group/text 作为普通表单字段放在文件前面；电脑端按同一个 group 合并消息 */
    private static byte[] buildFields(String boundary, String text, String group)
            throws IOException {
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        if (group != null && !group.isEmpty()) {
            bos.write(("--" + boundary + "\r\n"
                    + "Content-Disposition: form-data; name=\"group\"\r\n\r\n"
                    + group + "\r\n").getBytes("UTF-8"));
        }
        if (text != null && !text.isEmpty()) {
            bos.write(("--" + boundary + "\r\n"
                    + "Content-Disposition: form-data; name=\"text\"\r\n\r\n"
                    + text + "\r\n").getBytes("UTF-8"));
        }
        return bos.toByteArray();
    }

    /**
     * 按 multipart 规则写出请求体，返回实际写入字节数。
     * prefix 是表单字段，parts 是文件，tail 是结束边界。
     */
    private static long writeBody(OutputStream out, byte[] prefix, List<Part> parts,
                                  byte[] tail, ContentResolver cr,
                                  Progress progress, long total) throws IOException {
        long sent = 0;
        out.write(prefix);
        sent += prefix.length;
        byte[] buf = new byte[64 * 1024];
        int lastPercent = -1;
        for (Part p : parts) {
            out.write(p.header);
            sent += p.header.length;
            InputStream src = p.file != null
                    ? new FileInputStream(p.file) : cr.openInputStream(p.uri);
            if (src == null) {
                throw new IOException("无法读取文件: " + p.name);
            }
            InputStream in = new BufferedInputStream(src, 64 * 1024);
            try {
                int n;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                    sent += n;
                    if (progress != null && total > 0) {
                        int percent = (int) (sent * 100 / total);
                        if (percent != lastPercent) {
                            lastPercent = percent;
                            progress.onProgress(percent, p.name);
                        }
                    }
                }
            } finally {
                try {
                    in.close();
                } catch (Exception ignored) {
                }
            }
            out.write(new byte[]{'\r', '\n'});
            sent += 2;
        }
        out.write(tail);
        return sent + tail.length;
    }

    private static final class NullOutputStream extends OutputStream {
        @Override
        public void write(int b) {
        }

        @Override
        public void write(byte[] b, int off, int len) {
        }
    }

    // ==================== 下载 ====================

    public static synchronized String download(Context context, String ip, int port, String name)
            throws IOException {
        String safe = sanitizeName(name);
        String path = "/download/" + encodePath(name);
        HttpURLConnection conn = (HttpURLConnection) new URL(
                "http://" + hostForUrl(ip) + ":" + port + path).openConnection();
        try {
            conn.setConnectTimeout(CONNECT_TIMEOUT);
            conn.setReadTimeout(60000);
            conn.setRequestMethod("GET");
            applyHeaders(conn, "GET", path, new byte[0]);

            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code);
            }
            InputStream in = conn.getInputStream();
            if (in == null) {
                throw new IOException("响应为空");
            }

            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.MediaColumns.DISPLAY_NAME, safe);
                cv.put(MediaStore.MediaColumns.MIME_TYPE, "application/octet-stream");
                cv.put(MediaStore.MediaColumns.RELATIVE_PATH,
                        Environment.DIRECTORY_DOWNLOADS + "/手机互传");
                Uri target = context.getContentResolver()
                        .insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                if (target == null) {
                    throw new IOException("无法创建下载文件");
                }
                OutputStream os = context.getContentResolver().openOutputStream(target);
                if (os == null) {
                    throw new IOException("无法写入下载文件");
                }
                copy(in, os);
                return "下载/手机互传/" + safe;
            } else {
                File dir = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                if (dir == null) {
                    dir = new File(context.getFilesDir(), "downloads");
                }
                if (!dir.exists() && !dir.mkdirs()) {
                    throw new IOException("无法创建目录");
                }
                File out = new File(dir, safe);
                copy(in, new FileOutputStream(out));
                return out.getAbsolutePath();
            }
        } finally {
            conn.disconnect();
        }
    }

    // ==================== 工具 ====================

    private static class Part {
        final String name;
        final String type;
        final long size;
        final File file;
        final Uri uri;
        byte[] header;

        Part(String name, String type, long size, File file, Uri uri) {
            this.name = name;
            this.type = type;
            this.size = size;
            this.file = file;
            this.uri = uri;
        }
    }

    public static String displayName(Context context, Uri uri) {
        if (context == null || uri == null) {
            return "";
        }
        return queryName(context.getContentResolver(), uri);
    }

    private static String queryName(ContentResolver cr, Uri uri) {
        Cursor c = null;
        try {
            c = cr.query(uri, null, null, null, null);
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) {
                    String n = c.getString(idx);
                    if (n != null && !n.isEmpty()) {
                        return n;
                    }
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) {
                try {
                    c.close();
                } catch (Exception ignored) {
                }
            }
        }
        String last = uri.getLastPathSegment();
        return last == null || last.isEmpty() ? "file" : last;
    }

    private static long querySize(ContentResolver cr, Uri uri) {
        Cursor c = null;
        try {
            c = cr.query(uri, null, null, null, null);
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(OpenableColumns.SIZE);
                if (idx >= 0 && !c.isNull(idx)) {
                    return c.getLong(idx);
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) {
                try {
                    c.close();
                } catch (Exception ignored) {
                }
            }
        }
        return -1;
    }

    private static String escapeFilename(String name) {
        if (name == null || name.isEmpty()) {
            return "file";
        }
        return name.replace("\"", "_").replace("\\", "_")
                .replace("\r", "_").replace("\n", "_");
    }

    private static String encodePath(String name) throws IOException {
        return URLEncoder.encode(name == null ? "" : name, "UTF-8").replace("+", "%20");
    }

    /** 所有本地写入路径共用的文件名净化 */
    public static String sanitizeName(String name) {
        String safe = name == null ? "" : name.replaceAll("[\\\\/:*?\"<>|]", "_").trim();
        if (safe.isEmpty() || ".".equals(safe) || "..".equals(safe)) {
            safe = "download_file";
        }
        if (safe.length() > 100) {
            String ext = "";
            int dot = safe.lastIndexOf('.');
            if (dot > 0 && safe.length() - dot <= 10) {
                ext = safe.substring(dot);
            }
            safe = safe.substring(0, 90) + ext;
        }
        return safe;
    }

    private static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder(b.length * 2);
        for (byte x : b) {
            String h = Integer.toHexString(x & 0xFF);
            if (h.length() == 1) {
                sb.append('0');
            }
            sb.append(h);
        }
        return sb.toString();
    }

    private static String readAll(InputStream in) throws IOException {
        if (in == null) {
            return "";
        }
        try {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) {
                bos.write(buf, 0, n);
                if (bos.size() > 1024 * 1024) {
                    break;
                }
            }
            return new String(bos.toByteArray(), "UTF-8");
        } finally {
            try {
                in.close();
            } catch (Exception ignored) {
            }
        }
    }

    private static long copy(InputStream in, OutputStream out) throws IOException {
        try {
            byte[] buf = new byte[64 * 1024];
            long total = 0;
            int n;
            while ((n = in.read(buf)) > 0) {
                out.write(buf, 0, n);
                total += n;
            }
            return total;
        } finally {
            try {
                in.close();
            } catch (Exception ignored) {
            }
            try {
                out.close();
            } catch (Exception ignored) {
            }
        }
    }
}
