package com.homecam.cam.media

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.media.Image
import android.media.ImageReader
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import android.util.Range
import android.util.Size
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.PacketSink
import java.util.concurrent.Executor

/**
 * 카메라 1대에서 세 갈래로 나눈다(CAM-01, CAM-03).
 * - 고화질 인코더 Surface(과열로 막혔으면 뺀다)
 * - 저화질 인코더 Surface
 * - 분석용 ImageReader(YUV 640x480): 움직임 감지와 영상통화 영상에 함께 쓴다
 * 음성은 [AudioCapture] 하나가 맡는다.
 */
class CameraPipeline(
    private val context: Context,
    private val cfg: CamConfig,
    private val withHq: Boolean,
    private val hqSink: PacketSink,
    private val lqSink: PacketSink,
    private val audioSink: PacketSink,
    private val pcmTap: (ShortArray, Int, Int) -> Unit,
    private val onFrame: (Image) -> Unit,
    private val onError: (String) -> Unit,
) {
    private val thread = HandlerThread("camera").apply { start() }
    private val handler = Handler(thread.looper)
    private val analysisThread = HandlerThread("analysis").apply { start() }
    private val analysisHandler = Handler(analysisThread.looper)
    private var camera: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var reader: ImageReader? = null

    var hq: VideoEncoder? = null
        private set
    var lq: VideoEncoder? = null
        private set
    var audio: AudioCapture? = null
        private set
    var hqSize: Size? = null
        private set
    var lqSize: Size? = null
        private set

    /**
     * 인코더 영상 시각과 같은 시계(마이크로초). 음성 시각, 녹화 파일 이름, 이벤트 시작 계산에 쓴다.
     * 카메라 정보(SENSOR_INFO_TIMESTAMP_SOURCE)는 믿지 않는다. 센서가 REALTIME이어도 Android가 인코더 Surface로
     * 가는 영상 시각을 MONOTONIC으로 바꿔 넘기는 기기가 있다(Galaxy S21 Ultra에서 확인). 두 시계는 공기계가 잠든
     * 시간만큼 벌어지므로(실측 36초) 잘못 고르면 소리와 영상이 그만큼 어긋난다.
     * 그래서 MONOTONIC으로 시작하고, 첫 저화질 영상 패킷의 시각과 비교해 가까운 시계로 정한다([calibrate]).
     */
    @Volatile var clockIsRealtime = false
        private set
    val clockUs: () -> Long = { if (clockIsRealtime) SystemClock.elapsedRealtimeNanos() / 1_000 else System.nanoTime() / 1_000 }
    @Volatile private var calibrated = false

    private fun calibrate(ptsUs: Long) {
        if (calibrated) return
        calibrated = true
        val mono = System.nanoTime() / 1_000
        val rt = SystemClock.elapsedRealtimeNanos() / 1_000
        clockIsRealtime = kotlin.math.abs(rt - ptsUs) < kotlin.math.abs(mono - ptsUs)
        Log.i(TAG, "video clock: ${if (clockIsRealtime) "realtime" else "monotonic"} (realtime-monotonic ${(rt - mono) / 1000}ms)")
    }

    @Volatile var running = false
        private set

    @SuppressLint("MissingPermission")
    fun start() {
        val mgr = context.getSystemService(CameraManager::class.java)
        val camId = mgr.cameraIdList.first {
            mgr.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
        }
        val chars = mgr.getCameraCharacteristics(camId)
        val map = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)!!
        val sizes = map.getOutputSizes(MediaCodec::class.java).toList()
        val hqS = pickSize(sizes, listOf(Size(cfg.hqWidth, cfg.hqHeight), Size(1920, 1080), Size(1280, 720)))
        val lqS = pickSize(
            sizes,
            listOf(Size(cfg.lqWidth, cfg.lqHeight), Size(848, 480), Size(854, 480), Size(720, 480), Size(640, 360), Size(640, 480)),
        )
        hqSize = hqS
        lqSize = lqS

        // 저화질은 실시간 송출에도 쓰므로 브라우저 호환이 가장 좋은 Constrained Baseline을 우선한다.
        // 고화질은 녹화 전용이라 압축 효율이 좋은 High를 우선한다. 둘 다 B프레임 없음.
        val lqE = VideoEncoder("lq", lqS.width, lqS.height, cfg.lqBitrate, cfg.fps, { p -> calibrate(p.ptsUs); lqSink.onPacket(p) }, LQ_PROFILES).also { lq = it }
        val hqE = if (withHq) {
            VideoEncoder("hq", hqS.width, hqS.height, cfg.hqBitrate, cfg.fps, hqSink, HQ_PROFILES).also { hq = it }
        } else null
        audio = AudioCapture(audioSink, clockUs, { clockIsRealtime }, pcmTap)

        val r = ImageReader.newInstance(ANALYSIS_W, ANALYSIS_H, ImageFormat.YUV_420_888, 3).also { reader = it }
        r.setOnImageAvailableListener({ rd ->
            val img = rd.acquireLatestImage() ?: return@setOnImageAvailableListener
            try { onFrame(img) } catch (e: Exception) { Log.w(TAG, "analysis failed", e) } finally { img.close() }
        }, analysisHandler)

        val surfaces = listOfNotNull(hqE?.surface, lqE.surface, r.surface)
        val executor = Executor { handler.post(it) }
        running = true
        mgr.openCamera(camId, object : CameraDevice.StateCallback() {
            override fun onOpened(device: CameraDevice) {
                camera = device
                val outputs = surfaces.map { OutputConfiguration(it) }
                val sc = SessionConfiguration(SessionConfiguration.SESSION_REGULAR, outputs, executor,
                    object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(s: CameraCaptureSession) {
                            session = s
                            val req = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                                surfaces.forEach { addTarget(it) }
                                set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(cfg.fps, cfg.fps))
                            }
                            try {
                                s.setRepeatingRequest(req.build(), null, handler)
                            } catch (e: Exception) {
                                onError("capture_request_failed")
                            }
                        }

                        override fun onConfigureFailed(s: CameraCaptureSession) = onError("session_config_failed")
                    })
                try {
                    device.createCaptureSession(sc)
                } catch (e: Exception) {
                    onError("session_create_failed")
                }
            }

            override fun onDisconnected(device: CameraDevice) = onError("camera_disconnected")
            override fun onError(device: CameraDevice, error: Int) = onError("camera_error_$error")
        }, handler)
    }

    fun stop() {
        if (!running) return
        running = false
        try { session?.stopRepeating() } catch (_: Exception) {}
        try { session?.close() } catch (_: Exception) {}
        try { camera?.close() } catch (_: Exception) {}
        hq?.stop()
        lq?.stop()
        audio?.stop()
        reader?.close()
        thread.quitSafely()
        analysisThread.quitSafely()
    }

    private fun pickSize(supported: List<Size>, wanted: List<Size>): Size =
        wanted.firstOrNull { it in supported } ?: throw IllegalStateException("no_supported_size")

    companion object {
        private const val TAG = "HomecamCam"
        const val ANALYSIS_W = 640
        const val ANALYSIS_H = 480
        val LQ_PROFILES = listOf(
            MediaCodecInfo.CodecProfileLevel.AVCProfileConstrainedBaseline,
            MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline,
        )
        val HQ_PROFILES = listOf(
            MediaCodecInfo.CodecProfileLevel.AVCProfileHigh,
            MediaCodecInfo.CodecProfileLevel.AVCProfileMain,
        )
    }
}
