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
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.hardware.camera2.params.MeteringRectangle
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.media.Image
import android.media.ImageReader
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.graphics.Rect
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import android.util.Range
import android.util.Size
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.CameraCaps
import com.homecam.cam.core.Focus
import com.homecam.cam.core.FocusSetting
import com.homecam.cam.core.FocusSupport
import com.homecam.cam.core.Night
import com.homecam.cam.core.Noise
import com.homecam.cam.core.PacketSink
import com.homecam.cam.core.StreamCrop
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
    /** 열 카메라 ID(CAM-11). null이면 공개 후면 카메라 중 첫 번째 */
    private val cameraId: String? = null,
    /** 줌 배율. 렌즈가 지원하는 범위로 맞춘다 */
    zoom: Double = 1.0,
    /** false면 마이크를 열지 않는다(렌즈 시험용) */
    private val withAudio: Boolean = true,
    /** 초점(CAM-12). 렌즈가 지원하는 방식으로 맞춘 값 */
    focus: FocusSetting = FocusSetting(),
    /** 노이즈 제거([Noise.MODES]). 렌즈가 지원하는 값으로 맞춘 것 */
    noiseMode: String = Noise.AUTO,
    /** 야간 모드(가변 AE 범위)로 시작할지 */
    night: Boolean = false,
    /** 손떨림 보정을 끌지(호흡 측정을 켰을 때만 true). false면 요청에 넣지 않아 템플릿 기본값 그대로 */
    stabilizationOff: Boolean = false,
    /** 카메라 능력 진단([caps])을 조회할지. 렌즈 시험용 파이프라인은 끈다 */
    private val probeCaps: Boolean = true,
) {
    @Volatile private var night = night
    @Volatile private var stabilizationOff = stabilizationOff
    /** 지금 요청에서 끈 손떨림 보정(IFC-05 `breath_stabilization`). 끄지 않았거나 렌즈가 지원하지 않으면 빈 목록 */
    @Volatile var stabilizationDisabled: List<String> = emptyList()
        private set
    /** 야간에 쓸 가변 AE 범위([Night.pickRange]). 렌즈가 맞는 범위를 지원하지 않으면 null(고정 범위 그대로) */
    @Volatile var nightRange: IntArray? = null
        private set
    /** 지금 요청한 AE 범위 [아래, 위](IFC-05 `night_fps_range`) */
    val fpsRange: IntArray get() = (if (night) nightRange else null) ?: intArrayOf(cfg.fps, cfg.fps)
    @Volatile private var zoom = zoom
    @Volatile private var focus = focus
    @Volatile private var noiseMode = noiseMode
    /** 마지막 프레임에서 카메라가 실제로 쓴 노이즈 제거 방식·노출 시간(ns)·ISO(진단용, IFC-05 `capture_diag`) */
    @Volatile var noiseResult: Int? = null
        private set
    @Volatile var exposureNs: Long? = null
        private set
    @Volatile var iso: Int? = null
        private set
    /** 마지막 프레임의 AF 상태(CONTROL_AF_STATE)와 초점 거리(디옵터, 0=무한대). 진단용 */
    @Volatile var afState: Int? = null
        private set
    @Volatile var focusDistance: Float? = null
        private set
    /** 마지막 프레임에서 카메라가 실제로 쓴 AF 방식·AF 영역·크롭·줌(진단용, IFC-05 `focus_diag`) */
    @Volatile var afModeResult: Int? = null
        private set
    @Volatile var afRegionResult: IntArray? = null
        private set
    @Volatile var cropResult: Rect? = null
        private set
    @Volatile var zoomRatioResult: Float? = null
        private set
    /** 앱이 요청한 AF 영역 [l, t, r, b]와 그 좌표계의 화각 사각형 */
    @Volatile var afRegionRequested: IntArray? = null
        private set
    @Volatile var afFov: Rect? = null
        private set
    /** 마지막으로 한 번 훑기(AF_TRIGGER_START)를 보낸 시각 */
    @Volatile var afTriggerMs: Long? = null
        private set
    private val resultCallback = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(s: CameraCaptureSession, r: CaptureRequest, result: TotalCaptureResult) {
            afState = result.get(CaptureResult.CONTROL_AF_STATE)
            focusDistance = result.get(CaptureResult.LENS_FOCUS_DISTANCE)
            afModeResult = result.get(CaptureResult.CONTROL_AF_MODE)
            afRegionResult = result.get(CaptureResult.CONTROL_AF_REGIONS)?.firstOrNull()?.let {
                intArrayOf(it.x, it.y, it.x + it.width, it.y + it.height, it.meteringWeight)
            }
            cropResult = result.get(CaptureResult.SCALER_CROP_REGION)
            if (Build.VERSION.SDK_INT >= 30) zoomRatioResult = result.get(CaptureResult.CONTROL_ZOOM_RATIO)
            noiseResult = result.get(CaptureResult.NOISE_REDUCTION_MODE)
            exposureNs = result.get(CaptureResult.SENSOR_EXPOSURE_TIME)
            iso = result.get(CaptureResult.SENSOR_SENSITIVITY)
            recordMeter(result)
        }
    }
    /** 밝기 추정(CAM-15)에 쓰는 프레임 하나의 촬영 값 */
    class Meter(val tsNs: Long, val exposureNs: Long?, val iso: Int?, val boost: Int?, val aperture: Double?, val aeState: Int?)
    private val meters = arrayOfNulls<Meter>(METER_RING)
    private var meterNext = 0
    private var meterResults = 0
    /** 장면 밝기를 추정할 수 있는 기종인지. 결과에 노출 시간·ISO가 오면 true, 30프레임 동안 안 오면 false, 그 전에는 null */
    @Volatile var meterCapable: Boolean? = null
        private set
    @Volatile private var apertureFallback: Double? = null

    private fun recordMeter(r: TotalCaptureResult) {
        val ts = r.get(CaptureResult.SENSOR_TIMESTAMP) ?: return
        val boost = r.get(CaptureResult.CONTROL_POST_RAW_SENSITIVITY_BOOST)
        val m = Meter(ts, r.get(CaptureResult.SENSOR_EXPOSURE_TIME), r.get(CaptureResult.SENSOR_SENSITIVITY), boost,
            r.get(CaptureResult.LENS_APERTURE)?.toDouble() ?: apertureFallback, r.get(CaptureResult.CONTROL_AE_STATE))
        synchronized(meters) {
            meters[meterNext] = m
            meterNext = (meterNext + 1) % METER_RING
        }
        if (m.exposureNs != null && m.iso != null) meterCapable = true
        else if (meterCapable == null && ++meterResults >= 30) meterCapable = false
    }

    /** 분석 영상과 같은 시각([tsNs], Image.timestamp)의 촬영 값. 없으면 가장 최근 것 */
    fun meterFor(tsNs: Long): Meter? = synchronized(meters) {
        meters.firstOrNull { it?.tsNs == tsNs } ?: meters[(meterNext - 1 + METER_RING) % METER_RING]
    }

    /**
     * 카메라 능력 진단(IFC-05 `camera_caps`). 세션이 열리고 반복 요청을 건 뒤 카메라 스레드에서 한 번 조회한다. 그 전이나 조회 중에는 null.
     * 값을 읽기만 한다. 넷 구성 지원 여부는 기기의 답일 뿐이고 실제로 열리는지는 따로 확인해야 한다
     */
    @Volatile var caps: org.json.JSONObject? = null
        private set

    private val resweep = Runnable { afterFocusChange() }
    private var chars: CameraCharacteristics? = null
    private var device: CameraDevice? = null
    private var surfaces: List<android.view.Surface> = emptyList()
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
    /** 카메라 센서 방향(SENSOR_ORIENTATION, 0·90·180·270)과 전면 여부. 자동 회전 계산에 쓴다 */
    @Volatile var sensorOrientation = 0
        private set
    @Volatile var isFront = false
        private set

    /** 이 파이프라인이 쓰는 fps */
    val fps: Int get() = cfg.fps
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
        val camId = cameraId ?: mgr.cameraIdList.first {
            mgr.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
        }
        val chars = mgr.getCameraCharacteristics(camId).also { this.chars = it }
        val aeRanges = chars.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
            ?.map { intArrayOf(it.lower, it.upper) } ?: emptyList()
        nightRange = Night.pickRange(aeRanges, cfg.fps)
        apertureFallback = chars.get(CameraCharacteristics.LENS_INFO_AVAILABLE_APERTURES)?.firstOrNull()?.toDouble()
        Log.i(TAG, "ae ranges ${aeRanges.joinToString { "[${it[0]},${it[1]}]" }}, night ${nightRange?.let { "[${it[0]},${it[1]}]" } ?: "none"}")
        sensorOrientation = chars.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0
        isFront = chars.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_FRONT
        val map = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)!!
        val sizes = map.getOutputSizes(MediaCodec::class.java).toList()
        val hqS = pickSize(sizes, listOf(Size(cfg.hqWidth, cfg.hqHeight), Size(1920, 1080), Size(1280, 720)))
        val lqS = pickSize(
            sizes,
            listOf(Size(cfg.lqWidth, cfg.lqHeight), Size(720, 480), Size(848, 480), Size(854, 480), Size(640, 360), Size(640, 480)),
        )
        hqSize = hqS
        lqSize = lqS

        // 저화질은 실시간 송출에도 쓰므로 브라우저 호환이 가장 좋은 Constrained Baseline을 우선한다.
        // 고화질은 녹화 전용이라 압축 효율이 좋은 High를 우선한다. 둘 다 B프레임 없음.
        val lqE = VideoEncoder("lq", lqS.width, lqS.height, cfg.lqBitrate, cfg.fps, { p -> calibrate(p.ptsUs); lqSink.onPacket(p) }, LQ_PROFILES).also { lq = it }
        val hqE = if (withHq) {
            VideoEncoder("hq", hqS.width, hqS.height, cfg.hqBitrate, cfg.fps, hqSink, HQ_PROFILES).also { hq = it }
        } else null
        if (withAudio) audio = AudioCapture(audioSink, clockUs, { clockIsRealtime }, pcmTap, muted = !cfg.recordAudio)

        val r = ImageReader.newInstance(ANALYSIS_W, ANALYSIS_H, ImageFormat.YUV_420_888, 3).also { reader = it }
        r.setOnImageAvailableListener({ rd ->
            val img = rd.acquireLatestImage() ?: return@setOnImageAvailableListener
            try { onFrame(img) } catch (e: Exception) { Log.w(TAG, "analysis failed", e) } finally { img.close() }
        }, analysisHandler)

        val surfaces = listOfNotNull(hqE?.surface, lqE.surface, r.surface).also { this.surfaces = it }
        val executor = Executor { handler.post(it) }
        running = true
        mgr.openCamera(camId, object : CameraDevice.StateCallback() {
            override fun onOpened(device: CameraDevice) {
                camera = device
                this@CameraPipeline.device = device
                val outputs = surfaces.map { OutputConfiguration(it) }
                val sc = SessionConfiguration(SessionConfiguration.SESSION_REGULAR, outputs, executor,
                    object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(s: CameraCaptureSession) {
                            session = s
                            if (!repeat()) onError("capture_request_failed") else {
                                afterFocusChange()
                                // 촬영을 시작한 뒤에 묻는다(카메라 시작을 늦추지 않음)
                                if (probeCaps) handler.post { if (running) queryCaps(device, chars) }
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

    /**
     * 카메라 능력을 읽어 [caps]에 둔다(카메라 스레드). 세션·요청은 바꾸지 않는다.
     * 넷 구성 지원 여부는 isSessionConfigurationSupported(API 29+)로 묻는다. 그 크기의 ImageReader를 잠깐 만들어 묻고 바로 닫는다.
     * 조회가 실패하거나 API 29 미만이면 그 값은 null(모름).
     * 어떤 실패도 밖으로 내보내지 않는다(카메라 스레드에서 나가면 앱이 멈춰 녹화까지 끊긴다). 메모리 부족(OutOfMemoryError)도 잡아 `error`만 남긴다
     */
    private fun queryCaps(device: CameraDevice, chars: CameraCharacteristics) {
        val t0 = SystemClock.elapsedRealtime()
        var error: String? = null
        var level: Int? = null
        var maxProc: Int? = null
        var three: Boolean? = null
        val yuv = ArrayList<CameraCaps.Yuv>()
        fun fail(e: Throwable) { if (error == null) error = e.javaClass.simpleName }
        try {
            level = try { chars.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL) } catch (e: Throwable) { fail(e); null }
            maxProc = try { chars.get(CameraCharacteristics.REQUEST_MAX_NUM_OUTPUT_PROC) } catch (e: Throwable) { fail(e); null }
            val map = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            val all = map?.getOutputSizes(ImageFormat.YUV_420_888)?.map { it.width to it.height } ?: emptyList()
            val targets = CameraCaps.queryTargets(all).toSet()
            fun supported(extra: Size?): Boolean? {
                if (Build.VERSION.SDK_INT < 29 || error != null || !running) return null
                var tmp: ImageReader? = null
                return try {
                    tmp = extra?.let { ImageReader.newInstance(it.width, it.height, ImageFormat.YUV_420_888, 2) }
                    val outs = (surfaces + listOfNotNull(tmp?.surface)).map { OutputConfiguration(it) }
                    device.isSessionConfigurationSupported(SessionConfiguration(SessionConfiguration.SESSION_REGULAR, outs, Executor { it.run() },
                        object : CameraCaptureSession.StateCallback() {
                            override fun onConfigured(s: CameraCaptureSession) {}
                            override fun onConfigureFailed(s: CameraCaptureSession) {}
                        }))
                } catch (e: Throwable) {
                    fail(e)
                    null
                } finally {
                    try { tmp?.close() } catch (_: Throwable) {}
                }
            }
            three = supported(null)
            for ((w, h) in CameraCaps.fourThree(all)) {
                val minNs = try { map?.getOutputMinFrameDuration(ImageFormat.YUV_420_888, Size(w, h))?.takeIf { it > 0 } } catch (e: Throwable) { fail(e); null }
                yuv += CameraCaps.Yuv(w, h, minNs, if ((w to h) in targets) supported(Size(w, h)) else null)
            }
        } catch (e: Throwable) {
            fail(e)
        }
        val ms = SystemClock.elapsedRealtime() - t0
        try {
            caps = CameraCaps.json(level, maxProc, ANALYSIS_W, ANALYSIS_H, yuv, three, ms, error)
            Log.i(TAG, "camera caps ${ms}ms: $caps")
        } catch (e: Throwable) {
            Log.w(TAG, "camera caps failed", e)
        }
    }

    /** 지금 설정(줌 포함)으로 반복 요청을 다시 건다. 카메라 스레드에서 부른다. */
    private fun repeat(): Boolean {
        val s = session ?: return false
        val d = device ?: return false
        return try {
            val req = d.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                surfaces.forEach { addTarget(it) }
                applyFpsRange(this)
                applyZoom(this)
                applyFocus(this)
                applyNoise(this)
                applyStabilization(this)
            }
            s.setRepeatingRequest(req.build(), resultCallback, handler)
            true
        } catch (e: Exception) {
            Log.w(TAG, "repeating request failed", e)
            false
        }
    }

    /** 줌만 바꾼다. 파이프라인을 다시 만들지 않아 녹화와 실시간이 끊기지 않는다. */
    fun setZoom(z: Double) {
        zoom = z
        // 화각이 바뀌므로 지점 초점이면 다시 훑는다
        handler.post { if (running && repeat() && focus.mode == Focus.POINT) afterFocusChange() }
    }

    /** 초점만 바꾼다(파이프라인은 그대로). */
    fun setFocus(f: FocusSetting) {
        focus = f
        handler.post { if (running && repeat()) afterFocusChange() }
    }

    /**
     * 반복 요청을 새 초점 설정으로 바꾼 뒤 부른다(카메라 스레드).
     * - point + once: AF를 취소하고 한 번 끝까지 훑게 한다(AF_TRIGGER_START). 끝나면 그 거리에 고정. [Focus.RESWEEP_MS] 뒤 다시 훑는다
     * - point + video/picture, auto: AF를 한 번 취소해 새 영역에서 바로 다시 맞추게 한다
     * - far: 아무것도 하지 않음
     */
    private fun afterFocusChange() {
        handler.removeCallbacks(resweep)
        if (!running) return
        val f = focus
        when {
            f.mode == Focus.FAR -> {}
            f.mode == Focus.POINT && pointAfMode() == CameraMetadata.CONTROL_AF_MODE_AUTO -> {
                trigger(CameraMetadata.CONTROL_AF_TRIGGER_CANCEL)
                if (trigger(CameraMetadata.CONTROL_AF_TRIGGER_START)) afTriggerMs = System.currentTimeMillis()
                handler.postDelayed(resweep, Focus.RESWEEP_MS)
            }
            else -> trigger(CameraMetadata.CONTROL_AF_TRIGGER_CANCEL)
        }
    }

    /** 지금 설정으로 AF 트리거 하나를 실은 요청을 한 번 보낸다 */
    private fun trigger(t: Int): Boolean = try {
        val s = session ?: throw IllegalStateException("no_session")
        val d = device ?: throw IllegalStateException("no_device")
        val req = d.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
            surfaces.forEach { addTarget(it) }
            applyFpsRange(this)
            applyZoom(this)
            applyFocus(this)
            applyNoise(this)
            applyStabilization(this)
            set(CaptureRequest.CONTROL_AF_TRIGGER, t)
        }
        s.capture(req.build(), resultCallback, handler)
        true
    } catch (e: Exception) {
        Log.w(TAG, "af trigger $t failed", e)
        false
    }

    /** 노이즈 제거만 바꾼다(파이프라인은 그대로, 반복 요청만 다시 건다). */
    fun setNoise(mode: String) {
        noiseMode = mode
        handler.post { if (running) repeat() }
    }

    /**
     * 야간 모드와 노이즈 제거를 함께 바꾼다(파이프라인은 그대로, 반복 요청만 다시 건다).
     * @param noise 야간 여부를 반영해 정한 실제 노이즈 제거([Night.noiseMode])
     */
    fun setNight(active: Boolean, noise: String) {
        night = active
        noiseMode = noise
        handler.post { if (running) repeat() }
    }

    /** 손떨림 보정 끄기만 바꾼다(파이프라인은 그대로, 반복 요청만 다시 건다). */
    fun setStabilizationOff(off: Boolean) {
        stabilizationOff = off
        handler.post { if (running) repeat() }
    }

    /**
     * 호흡 측정용으로 손떨림 보정을 끈다. 보정이 화면을 움직이면 호흡과 섞이기 때문이다.
     * 렌즈가 그 보정을 지원할 때(OFF 말고 다른 값이 있을 때)만 넣는다. 끄지 않을 때는 손대지 않는다(템플릿 기본값)
     */
    private fun applyStabilization(b: CaptureRequest.Builder) {
        if (!stabilizationOff) { stabilizationDisabled = emptyList(); return }
        val c = chars ?: return
        val off = ArrayList<String>(2)
        val video = c.get(CameraCharacteristics.CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES)
        if (video != null && video.any { it != CameraMetadata.CONTROL_VIDEO_STABILIZATION_MODE_OFF }) {
            b.set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CameraMetadata.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
            off += "video"
        }
        val ois = c.get(CameraCharacteristics.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION)
        if (ois != null && ois.any { it != CameraMetadata.LENS_OPTICAL_STABILIZATION_MODE_OFF }) {
            b.set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE, CameraMetadata.LENS_OPTICAL_STABILIZATION_MODE_OFF)
            off += "optical"
        }
        stabilizationDisabled = off
    }

    /** AE 범위를 요청에 넣는다. 낮에는 [fps, fps], 야간에는 [nightRange](없으면 고정 범위) */
    private fun applyFpsRange(b: CaptureRequest.Builder) {
        val r = fpsRange
        b.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(r[0], r[1]))
    }

    /** 노이즈 제거 방식을 요청에 넣는다. auto는 손대지 않음(TEMPLATE_RECORD 기본값) */
    private fun applyNoise(b: CaptureRequest.Builder) {
        Noise.requestValue(noiseMode)?.let { b.set(CaptureRequest.NOISE_REDUCTION_MODE, it) }
    }

    /** 지점 초점에 쓸 AF 방식. 고른 방식을 렌즈가 지원하지 않으면 연속 AF(동영상용)로 */
    private fun pointAfMode(): Int {
        val modes = chars?.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES)?.toSet() ?: emptySet()
        val want = when (focus.af) {
            Focus.AF_PICTURE -> CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_PICTURE
            Focus.AF_VIDEO -> CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO
            else -> CameraMetadata.CONTROL_AF_MODE_AUTO
        }
        return if (want in modes) want else CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO
    }

    /**
     * 초점 방식을 요청에 넣는다.
     * - auto: 손대지 않음(템플릿 기본, 연속 AF)
     * - point: [pointAfMode] + AF 영역. 저화질 프레임 좌표를 화각 좌표로 바꾼다(스트림은 화각 가운데를 자기 가로세로비로 자른 것)
     * - far: AF 끔 + 초점 거리 0(무한대)
     */
    private fun applyFocus(b: CaptureRequest.Builder) {
        val c = chars ?: return
        val f = focus
        when (f.mode) {
            Focus.POINT -> {
                val lq = lqSize ?: return
                b.set(CaptureRequest.CONTROL_AF_MODE, pointAfMode())
                val fov = fovRect(c)
                val (fx, fy) = Focus.frameToFov(f.x, f.y, lq.width, lq.height, fov.width(), fov.height())
                val r = Focus.region(fx, fy, fov.left, fov.top, fov.width(), fov.height())
                afRegionRequested = r
                afFov = fov
                b.set(CaptureRequest.CONTROL_AF_REGIONS, arrayOf(MeteringRectangle(r[0], r[1], r[2] - r[0], r[3] - r[1], MeteringRectangle.METERING_WEIGHT_MAX)))
            }
            Focus.FAR -> {
                afRegionRequested = null
                b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_OFF)
                b.set(CaptureRequest.LENS_FOCUS_DISTANCE, 0f)
            }
            else -> afRegionRequested = null
        }
    }

    /**
     * 스트림마다 화각 중 쓰는 영역 [x, y, w, h](화각 기준 0~1, IFC-05 `stream_fov`). 순서는 분석, 저화질, 고화질(없으면 뺌).
     * 웹이 분석 영상 좌표(호흡 점)를 실시간 영상 위에 그릴 때 쓴다. Camera2 규칙으로 계산한 값이다([StreamCrop])
     */
    fun streamFov(): Map<String, FloatArray>? {
        val c = chars ?: return null
        val f = fovRect(c)
        val out = LinkedHashMap<String, FloatArray>()
        out["analysis"] = StreamCrop.rect(f.width(), f.height(), ANALYSIS_W, ANALYSIS_H)
        lqSize?.let { out["lq"] = StreamCrop.rect(f.width(), f.height(), it.width, it.height) }
        if (hq != null) hqSize?.let { out["hq"] = StreamCrop.rect(f.width(), f.height(), it.width, it.height) }
        return out
    }

    /**
     * 3A 영역 좌표계에서 지금 화각이 차지하는 사각형.
     * - CONTROL_ZOOM_RATIO를 쓰면(Android 11+) 배열 전체가 줌 뒤 화각이다
     * - 아니면 SCALER_CROP_REGION(가운데 자르기)이 화각이다
     * 배열은 왜곡 보정을 쓰면 activeArraySize, 아니면 preCorrectionActiveArraySize(원점 0,0 기준)
     */
    private fun fovRect(c: CameraCharacteristics): Rect {
        val distortion = c.get(CameraCharacteristics.DISTORTION_CORRECTION_AVAILABLE_MODES)
            ?.any { it != CameraMetadata.DISTORTION_CORRECTION_MODE_OFF } == true
        val arr = (if (distortion) null else c.get(CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE))
            ?: c.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)
            ?: return Rect(0, 0, 1, 1)
        val w = arr.width()
        val h = arr.height()
        val ratio = Build.VERSION.SDK_INT >= 30 && c.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE) != null
        val z = zoom.coerceIn(zoomRange(c).first, zoomRange(c).second)
        if (ratio || z <= 1.0) return Rect(0, 0, w, h)
        val cw = (w / z).toInt()
        val ch = (h / z).toInt()
        return Rect((w - cw) / 2, (h - ch) / 2, (w - cw) / 2 + cw, (h - ch) / 2 + ch)
    }

    /** CONTROL_ZOOM_RATIO(Android 11+)를 우선 쓰고, 없으면 가운데를 잘라 낸다(SCALER_CROP_REGION). */
    private fun applyZoom(b: CaptureRequest.Builder) {
        val c = chars ?: return
        val range = zoomRange(c)
        val z = zoom.coerceIn(range.first, range.second)
        if (Build.VERSION.SDK_INT >= 30 && c.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE) != null) {
            b.set(CaptureRequest.CONTROL_ZOOM_RATIO, z.toFloat())
        } else if (z > 1.0) {
            val a = c.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE) ?: return
            val w = (a.width() / z).toInt()
            val h = (a.height() / z).toInt()
            val l = (a.width() - w) / 2
            val t = (a.height() - h) / 2
            b.set(CaptureRequest.SCALER_CROP_REGION, Rect(l, t, l + w, t + h))
        }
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

        /** 렌즈의 초점 지원(CAM-12) */
        fun focusSupport(c: CameraCharacteristics): FocusSupport {
            val afModes = c.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES)?.toSet() ?: emptySet()
            val caps = c.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES)?.toSet() ?: emptySet()
            val minFocus = c.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f
            val manual = minFocus > 0f && CameraMetadata.CONTROL_AF_MODE_OFF in afModes &&
                (CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MANUAL_SENSOR in caps ||
                    CaptureRequest.LENS_FOCUS_DISTANCE in c.availableCaptureRequestKeys)
            return FocusSupport(
                afRegions = c.get(CameraCharacteristics.CONTROL_MAX_REGIONS_AF) ?: 0,
                continuousAf = CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO in afModes,
                manualFocus = manual,
            )
        }

        /** 렌즈의 노이즈 제거 지원([Noise.supported]) */
        fun noiseSupport(c: CameraCharacteristics): List<String> =
            Noise.supported(c.get(CameraCharacteristics.NOISE_REDUCTION_AVAILABLE_NOISE_REDUCTION_MODES))

        /** 렌즈가 지원하는 줌 배율 범위 */
        fun zoomRange(c: CameraCharacteristics): Pair<Double, Double> {
            if (Build.VERSION.SDK_INT >= 30) {
                c.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE)?.let { return it.lower.toDouble() to it.upper.toDouble() }
            }
            val max = c.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM)?.toDouble() ?: 1.0
            return 1.0 to maxOf(1.0, max)
        }
        private const val METER_RING = 8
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
