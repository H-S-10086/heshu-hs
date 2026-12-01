package io.heshu.hs;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.SurfaceTexture;
import android.hardware.Camera;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.TextureView;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import com.google.zxing.BinaryBitmap;
import com.google.zxing.DecodeHintType;
import com.google.zxing.LuminanceSource;
import com.google.zxing.MultiFormatReader;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.RGBLuminanceSource;
import com.google.zxing.Result;
import com.google.zxing.common.HybridBinarizer;

import java.io.InputStream;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 应用内扫码：相机预览 + ZXing 解码。
 *
 * 只识别二维码，成功后把原始文本回传给 MainActivity；
 * 由 MainActivity 负责校验 heshu://pair 等深链，避免把任意二维码当成配对凭据。
 */
public class QrScanActivity extends Activity
        implements TextureView.SurfaceTextureListener, Camera.PreviewCallback {

    public static final String EXTRA_RESULT = "qr_result";

    private static final long DECODE_INTERVAL_MS = 260;
    private static final int REQ_PICK_IMAGE = 101;

    private TextureView previewView;
    private SurfaceTexture surfaceTexture;
    private ScannerOverlay overlay;
    private TextView statusView;
    private Camera camera;
    private final MultiFormatReader reader = new MultiFormatReader();
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final AtomicBoolean decoding = new AtomicBoolean(false);
    private volatile long lastDecode = 0;
    private volatile boolean finished = false;
    private int previewWidth;
    private int previewHeight;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.BLACK);
        getWindow().setNavigationBarColor(Color.BLACK);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        previewView = new TextureView(this);
        previewView.setSurfaceTextureListener(this);
        root.addView(previewView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));

        overlay = new ScannerOverlay(this);
        root.addView(overlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));

        TextView hint = new TextView(this);
        hint.setText("将电脑上的二维码放入框内");
        hint.setTextColor(Color.WHITE);
        hint.setTextSize(15);
        hint.setGravity(Gravity.CENTER);
        hint.setShadowLayer(6, 0, 1, Color.BLACK);
        FrameLayout.LayoutParams hintLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM);
        hintLp.bottomMargin = dp(118);
        root.addView(hint, hintLp);

        statusView = new TextView(this);
        statusView.setTextColor(0xFFFFD666);
        statusView.setTextSize(13);
        statusView.setGravity(Gravity.CENTER);
        statusView.setPadding(dp(20), dp(6), dp(20), dp(6));
        statusView.setShadowLayer(6, 0, 1, Color.BLACK);
        FrameLayout.LayoutParams statusLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM);
        statusLp.bottomMargin = dp(88);
        root.addView(statusView, statusLp);

        TextView gallery = new TextView(this);
        gallery.setText("从相册选择二维码");
        gallery.setTextColor(Color.WHITE);
        gallery.setTextSize(14);
        gallery.setGravity(Gravity.CENTER);
        gallery.setPadding(dp(18), dp(10), dp(18), dp(10));
        gallery.setBackgroundColor(0x33FFFFFF);
        gallery.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pickFromGallery();
            }
        });
        FrameLayout.LayoutParams galleryLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        galleryLp.bottomMargin = dp(42);
        root.addView(gallery, galleryLp);

        TextView close = new TextView(this);
        close.setText("×");
        close.setTextColor(Color.WHITE);
        close.setTextSize(30);
        close.setGravity(Gravity.CENTER);
        close.setPadding(dp(12), 0, dp(16), dp(4));
        close.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                finish();
            }
        });
        FrameLayout.LayoutParams closeLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.RIGHT);
        closeLp.topMargin = dp(18);
        root.addView(close, closeLp);

        setContentView(root);

        Map<DecodeHintType, Object> hints = new EnumMap<DecodeHintType, Object>(
                DecodeHintType.class);
        hints.put(DecodeHintType.POSSIBLE_FORMATS,
                java.util.Collections.singletonList(com.google.zxing.BarcodeFormat.QR_CODE));
        hints.put(DecodeHintType.TRY_HARDER, Boolean.TRUE);
        hints.put(DecodeHintType.CHARACTER_SET, "UTF-8");
        reader.setHints(hints);
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density + 0.5f);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (camera == null && previewView != null
                && previewView.isAvailable() && surfaceTexture != null) {
            openCamera();
        }
    }

    @Override
    protected void onPause() {
        closeCamera();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    // ==================== 相机 ====================

    private void openCamera() {
        if (camera != null) {
            return;
        }
        if (surfaceTexture == null) {
            showStatus("相机尚未就绪…");
            return;
        }
        try {
            camera = openBestCamera();
        } catch (Exception e) {
            showStatus("相机不可用：" + e.getMessage() + "，可点下方从相册选择");
            return;
        }
        if (camera == null) {
            showStatus("未检测到可用相机，可点下方从相册选择");
            return;
        }
        try {
            Camera.Parameters params = camera.getParameters();
            params.setPreviewFormat(android.graphics.ImageFormat.NV21);
            Camera.Size best = pickPreviewSize(params.getSupportedPreviewSizes());
            if (best != null) {
                params.setPreviewSize(best.width, best.height);
            }
            List<String> focusModes = params.getSupportedFocusModes();
            if (focusModes != null
                    && focusModes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO)) {
                params.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO);
            }
            try {
                camera.setParameters(params);
            } catch (Exception ignored) {
                // 个别设备不接受组合参数：退回默认参数，保证至少能预览
                try {
                    camera.setParameters(camera.getParameters());
                } catch (Exception ignored2) {
                }
            }
            Camera.Size size = camera.getParameters().getPreviewSize();
            previewWidth = size == null ? 640 : size.width;
            previewHeight = size == null ? 480 : size.height;
            camera.setDisplayOrientation(90);
            camera.setPreviewTexture(surfaceTexture);
            camera.setPreviewCallback(this);
            camera.startPreview();
            showStatus("");
        } catch (Exception e) {
            showStatus("相机启动失败：" + e.getMessage() + "，可点下方从相册选择");
            closeCamera();
        }
    }

    private Camera openBestCamera() {
        int count = Camera.getNumberOfCameras();
        int backId = -1;
        int frontId = -1;
        Camera.CameraInfo info = new Camera.CameraInfo();
        for (int i = 0; i < count; i++) {
            Camera.getCameraInfo(i, info);
            if (info.facing == Camera.CameraInfo.CAMERA_FACING_BACK) {
                backId = i;
                break;
            }
            if (info.facing == Camera.CameraInfo.CAMERA_FACING_FRONT) {
                frontId = i;
            }
        }
        if (backId >= 0) {
            return Camera.open(backId);
        }
        if (frontId >= 0) {
            return Camera.open(frontId);
        }
        return count > 0 ? Camera.open(0) : null;
    }

    private Camera.Size pickPreviewSize(List<Camera.Size> sizes) {
        if (sizes == null || sizes.isEmpty()) {
            return null;
        }
        Camera.Size best = sizes.get(0);
        long bestScore = Long.MAX_VALUE;
        for (Camera.Size size : sizes) {
            long pixels = (long) size.width * size.height;
            if (pixels > 1920L * 1080L) {
                continue;
            }
            // 优先接近 1280x720 的尺寸，保证识别率又不过度耗电
            long score = Math.abs(pixels - 1280L * 720L);
            if (score < bestScore) {
                bestScore = score;
                best = size;
            }
        }
        return best;
    }

    private void closeCamera() {
        Camera c = camera;
        camera = null;
        if (c != null) {
            try {
                c.setPreviewCallback(null);
            } catch (Exception ignored) {
            }
            try {
                c.stopPreview();
            } catch (Exception ignored) {
            }
            try {
                c.release();
            } catch (Exception ignored) {
            }
        }
    }

    @Override
    public void onSurfaceTextureAvailable(SurfaceTexture surface, int width, int height) {
        surfaceTexture = surface;
        openCamera();
    }

    @Override
    public void onSurfaceTextureSizeChanged(SurfaceTexture surface, int width, int height) {
        if (camera == null) {
            openCamera();
            return;
        }
        try {
            camera.startPreview();
        } catch (Exception ignored) {
        }
    }

    @Override
    public boolean onSurfaceTextureDestroyed(SurfaceTexture surface) {
        closeCamera();
        surfaceTexture = null;
        return true;
    }

    @Override
    public void onSurfaceTextureUpdated(SurfaceTexture surface) {
        // 预览帧通过 Camera.PreviewCallback 处理，这里不需要额外动作
    }

    private void showStatus(String text) {
        if (statusView == null) {
            return;
        }
        statusView.setText(text == null ? "" : text);
    }

    // ==================== 相册兜底 ====================

    private void pickFromGallery() {
        try {
            Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
            intent.setType("image/*");
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            startActivityForResult(intent, REQ_PICK_IMAGE);
        } catch (Exception e) {
            toast("无法打开相册：" + e.getMessage());
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_PICK_IMAGE || resultCode != RESULT_OK || data == null) {
            return;
        }
        final Uri uri = data.getData();
        if (uri == null) {
            return;
        }
        showStatus("正在识别图片…");
        worker.execute(new Runnable() {
            @Override
            public void run() {
                Result result = decodeImage(uri);
                if (result != null) {
                    deliver(result.getText());
                } else {
                    main.post(new Runnable() {
                        @Override
                        public void run() {
                            showStatus("图片里没有识别到二维码，请换一张清晰截图");
                            toast("未识别到二维码");
                        }
                    });
                }
            }
        });
    }

    private Result decodeImage(Uri uri) {
        InputStream in = null;
        try {
            in = getContentResolver().openInputStream(uri);
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inJustDecodeBounds = true;
            BitmapFactory.decodeStream(in, null, opts);
            if (in != null) {
                in.close();
            }
            int sample = 1;
            while (opts.outWidth / sample > 1600 || opts.outHeight / sample > 1600) {
                sample *= 2;
            }
            opts.inJustDecodeBounds = false;
            opts.inSampleSize = sample;
            in = getContentResolver().openInputStream(uri);
            Bitmap bitmap = BitmapFactory.decodeStream(in, null, opts);
            if (bitmap == null) {
                return null;
            }
            int w = bitmap.getWidth();
            int h = bitmap.getHeight();
            int[] pixels = new int[w * h];
            bitmap.getPixels(pixels, 0, w, 0, 0, w, h);
            bitmap.recycle();
            RGBLuminanceSource source = new RGBLuminanceSource(w, h, pixels);
            return reader.decodeWithState(new BinaryBitmap(new HybridBinarizer(source)));
        } catch (Exception e) {
            reader.reset();
            return null;
        } finally {
            try {
                if (in != null) {
                    in.close();
                }
            } catch (Exception ignored) {
            }
        }
    }

    // ==================== 解码 ====================

    @Override
    public void onPreviewFrame(final byte[] data, Camera camera) {
        if (finished || data == null) {
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastDecode < DECODE_INTERVAL_MS) {
            return;
        }
        if (!decoding.compareAndSet(false, true)) {
            return;
        }
        lastDecode = now;
        final int width = previewWidth;
        final int height = previewHeight;
        final byte[] frame = data.clone();
        worker.execute(new Runnable() {
            @Override
            public void run() {
                try {
                    Result result = decodeFrame(frame, width, height);
                    if (result != null) {
                        deliver(result.getText());
                    }
                } finally {
                    decoding.set(false);
                }
            }
        });
    }

    private Result decodeFrame(byte[] data, int width, int height) {
        try {
            PlanarYUVLuminanceSource source = new PlanarYUVLuminanceSource(
                    data, width, height, 0, 0, width, height, false);
            Result r = tryDecode(source);
            if (r != null) {
                return r;
            }
            if (source.isRotateSupported()) {
                return tryDecode(source.rotateCounterClockwise());
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private Result tryDecode(LuminanceSource source) {
        try {
            return reader.decodeWithState(
                    new BinaryBitmap(new HybridBinarizer(source)));
        } catch (Exception ignored) {
            reader.reset();
            return null;
        }
    }

    private void deliver(final String text) {
        if (finished || text == null || text.trim().isEmpty()) {
            return;
        }
        finished = true;
        main.post(new Runnable() {
            @Override
            public void run() {
                Intent out = new Intent();
                out.putExtra(EXTRA_RESULT, text.trim());
                setResult(RESULT_OK, out);
                finish();
            }
        });
    }

    private void toast(String message) {
        try {
            Toast.makeText(this, message, Toast.LENGTH_SHORT).show();
        } catch (Exception ignored) {
        }
    }

    /** 取景框：半透明遮罩 + 四角白色线条，避免整屏二维码识别到屏幕边缘内容 */
    private static class ScannerOverlay extends View {
        private final Paint dim = new Paint();
        private final Paint line = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF frame = new RectF();

        ScannerOverlay(Activity context) {
            super(context);
            dim.setColor(0xA6000000);
            line.setColor(0xFFFFFFFF);
            line.setStyle(Paint.Style.STROKE);
            line.setStrokeWidth(dp(3));
        }

        private int dp(int value) {
            return (int) (value * getResources().getDisplayMetrics().density + 0.5f);
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            int w = getWidth();
            int h = getHeight();
            int side = Math.min(w, h) * 3 / 5;
            int left = (w - side) / 2;
            int top = (h - side) / 2;
            frame.set(left, top, left + side, top + side);

            canvas.drawRect(0, 0, w, top, dim);
            canvas.drawRect(0, top + side, w, h, dim);
            canvas.drawRect(0, top, left, top + side, dim);
            canvas.drawRect(left + side, top, w, top + side, dim);

            int corner = side / 7;
            // 左上
            canvas.drawLine(left, top, left + corner, top, line);
            canvas.drawLine(left, top, left, top + corner, line);
            // 右上
            canvas.drawLine(left + side, top, left + side - corner, top, line);
            canvas.drawLine(left + side, top, left + side, top + corner, line);
            // 左下
            canvas.drawLine(left, top + side, left + corner, top + side, line);
            canvas.drawLine(left, top + side, left, top + side - corner, line);
            // 右下
            canvas.drawLine(left + side, top + side, left + side - corner, top + side, line);
            canvas.drawLine(left + side, top + side, left + side, top + side - corner, line);
        }
    }
}
