package com.homecam.dualtest

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.media.MediaCodec
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import android.util.Range
import android.util.Size
import java.io.File
import java.io.PrintWriter
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executor

/**
 * 동시 인코딩 시험: 카메라 1대 → 고화질(1080p) + 저화질(480p) H.264 두 개를 동시에 인코딩하고,
 * 음성(AAC)을 두 파일에 함께 넣는다. 10초마다 프레임 수, 온도, 발열 상태를 stats.csv에 남긴다.
 * 화면이 꺼져도 계속 돌도록 포그라운드 서비스로 실행한다.
 */
class DualEncodeService : Service() {

    companion object {
        const val ACTION_START = "start"
        const val ACTION_STOP = "stop"
        const val EXTRA_MINUTES = "minutes"
        private const val TAG = "DualEncode"
        private const val CHANNEL_ID = "dual-encode"
        private const val FPS = 30
        private const val HQ_BITRATE = 4_000_000
        private const val LQ_BITRATE = 500_000
        private const val STATS_INTERVAL_MS = 10_000L

        /** 화면에 보여줄 현재 상태(Activity가 1초마다 읽는다). */
        @Volatile var status: String = "대기"
    }

    private lateinit var camThread: HandlerThread
    private lateinit var camHandler: Handler
    private var camera: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var hq: VideoEncoder? = null
    private var lq: VideoEncoder? = null
    private var audio: AudioCapture? = null
    private var hqMux: TrackMuxer? = null
    private var lqMux: TrackMuxer? = null
    private var stats: PrintWriter? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var startedAt = 0L
    private var lastHq = 0L
    private var lastLq = 0L
    private var running = false
    private var outDir: File? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> stopTest("사용자 중지")
            else -> if (!running) startTest(intent?.getIntExtra(EXTRA_MINUTES, 60) ?: 60)
        }
        return START_NOT_STICKY
    }

    private fun startTest(minutes: Int) {
        startForegroundCompat()
        running = true
        camThread = HandlerThread("camera").apply { start() }
        camHandler = Handler(camThread.looper)
        wakeLock = (getSystemService(POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "dualtest:run")
            .apply { acquire(minutes * 60_000L + 60_000L) }
        try {
            openCameraAndEncoders()
        } catch (e: Exception) {
            Log.e(TAG, "start failed", e)
            stopTest("시작 실패: $e")
            return
        }
        camHandler.postDelayed({ stopTest("${minutes}분 완료") }, minutes * 60_000L)
    }

    @SuppressLint("MissingPermission")
    private fun openCameraAndEncoders() {
        val mgr = getSystemService(CAMERA_SERVICE) as CameraManager
        val camId = mgr.cameraIdList.first {
            mgr.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) ==
                CameraCharacteristics.LENS_FACING_BACK
        }
        val chars = mgr.getCameraCharacteristics(camId)
        val map = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)!!
        val sizes = map.getOutputSizes(MediaCodec::class.java).toList()
        val hqSize = pickSize(sizes, listOf(Size(1920, 1080), Size(1280, 720)))
        val lqSize = pickSize(sizes, listOf(Size(848, 480), Size(854, 480), Size(720, 480), Size(640, 360), Size(640, 480)))

        // 음성 시각을 카메라 타임스탬프와 같은 시계로 맞춘다.
        val realtime = chars.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE) ==
            CameraMetadata.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME
        val clockUs: () -> Long =
            if (realtime) ({ SystemClock.elapsedRealtimeNanos() / 1_000 }) else ({ System.nanoTime() / 1_000 })

        val stamp = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        val dir = File(getExternalFilesDir(null), "test-$stamp").apply { mkdirs() }
        outDir = dir
        val hqM = TrackMuxer(File(dir, "hq.mp4").path).also { hqMux = it }
        val lqM = TrackMuxer(File(dir, "lq.mp4").path).also { lqMux = it }
        val hqE = VideoEncoder("hq", hqSize.width, hqSize.height, HQ_BITRATE, FPS, hqM).also { hq = it }
        val lqE = VideoEncoder("lq", lqSize.width, lqSize.height, LQ_BITRATE, FPS, lqM).also { lq = it }
        audio = AudioCapture(listOf(hqM, lqM), clockUs)

        stats = PrintWriter(File(dir, "stats.csv").bufferedWriter()).apply {
            println("# device=${Build.MODEL} android=${Build.VERSION.RELEASE} camera=$camId timestamp_realtime=$realtime")
            println("# hq=${hqSize} ${hqE.codecName} hw=${hqE.isHardware} lq=${lqSize} ${lqE.codecName} hw=${lqE.isHardware}")
            println("elapsed_s,hq_fps,lq_fps,hq_frames,lq_frames,audio_frames,hq_mb,lq_mb,battery_temp_c,battery_pct,plugged,thermal_status,thermal_headroom")
            flush()
        }

        val executor = Executor { camHandler.post(it) }
        mgr.openCamera(camId, object : CameraDevice.StateCallback() {
            override fun onOpened(device: CameraDevice) {
                camera = device
                val outputs = listOf(OutputConfiguration(hqE.surface), OutputConfiguration(lqE.surface))
                val cfg = SessionConfiguration(SessionConfiguration.SESSION_REGULAR, outputs, executor,
                    object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(s: CameraCaptureSession) {
                            session = s
                            val req = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                                addTarget(hqE.surface)
                                addTarget(lqE.surface)
                                set(android.hardware.camera2.CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(FPS, FPS))
                            }
                            s.setRepeatingRequest(req.build(), null, camHandler)
                            startedAt = SystemClock.elapsedRealtime()
                            camHandler.postDelayed(::logStats, STATS_INTERVAL_MS)
                            status = "녹화 중: hq=$hqSize lq=$lqSize"
                        }

                        override fun onConfigureFailed(s: CameraCaptureSession) {
                            stopTest("카메라 세션 구성 실패(두 출력 동시 사용 불가일 수 있음)")
                        }
                    })
                device.createCaptureSession(cfg)
            }

            override fun onDisconnected(device: CameraDevice) = stopTest("카메라 연결 끊김")
            override fun onError(device: CameraDevice, error: Int) = stopTest("카메라 오류 $error")
        }, camHandler)
    }

    private fun pickSize(supported: List<Size>, wanted: List<Size>): Size =
        wanted.firstOrNull { it in supported }
            ?: throw IllegalStateException("지원 크기 없음: $wanted / 지원 목록: $supported")

    private fun logStats() {
        if (!running) return
        val hqE = hq ?: return
        val lqE = lq ?: return
        val elapsed = (SystemClock.elapsedRealtime() - startedAt) / 1000.0
        val hqFps = (hqE.frames - lastHq) * 1000.0 / STATS_INTERVAL_MS
        val lqFps = (lqE.frames - lastLq) * 1000.0 / STATS_INTERVAL_MS
        lastHq = hqE.frames
        lastLq = lqE.frames
        val battery = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val tempC = (battery?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0) / 10.0
        val pct = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val plugged = (battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        val thermal = pm.currentThermalStatus
        val headroom = if (Build.VERSION.SDK_INT >= 30) pm.getThermalHeadroom(10) else Float.NaN
        val hqMb = (hqMux?.bytesWritten ?: 0) / 1_048_576.0
        val lqMb = (lqMux?.bytesWritten ?: 0) / 1_048_576.0
        stats?.apply {
            println(String.format(Locale.US, "%.0f,%.1f,%.1f,%d,%d,%d,%.1f,%.1f,%.1f,%d,%b,%d,%.2f",
                elapsed, hqFps, lqFps, hqE.frames, lqE.frames, audio?.frames ?: 0, hqMb, lqMb,
                tempC, pct, plugged, thermal, headroom))
            flush()
        }
        val err = hqE.error ?: lqE.error ?: audio?.error
        status = String.format(Locale.US, "%.0f초  hq %.1ffps  lq %.1ffps  배터리 %.1f℃  발열 %d%s",
            elapsed, hqFps, lqFps, tempC, thermal, if (err != null) "  오류: $err" else "")
        camHandler.postDelayed(::logStats, STATS_INTERVAL_MS)
    }

    private fun stopTest(reason: String) {
        if (!running) return
        running = false
        Log.i(TAG, "stop: $reason")
        if (::camHandler.isInitialized) camHandler.removeCallbacksAndMessages(null)
        try { session?.stopRepeating() } catch (_: Exception) {}
        session?.close()
        camera?.close()
        hq?.stop()
        lq?.stop()
        audio?.stop()
        hqMux?.close()
        lqMux?.close()
        stats?.apply { println("# 종료: $reason"); close() }
        wakeLock?.let { if (it.isHeld) it.release() }
        if (::camThread.isInitialized) camThread.quitSafely()
        status = "종료: $reason  결과: ${outDir?.path ?: "-"}"
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun startForegroundCompat() {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, "동시 인코딩 시험", NotificationManager.IMPORTANCE_LOW))
        val n = Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("동시 인코딩 시험 중")
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setOngoing(true)
            .build()
        startForeground(1, n,
            ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
    }

    override fun onDestroy() {
        stopTest("서비스 종료")
        super.onDestroy()
    }
}
