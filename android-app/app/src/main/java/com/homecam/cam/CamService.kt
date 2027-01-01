package com.homecam.cam

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.media.Image
import android.media.MediaMetadataRetriever
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.PowerManager
import android.os.StatFs
import android.os.SystemClock
import android.util.Log
import android.util.LruCache
import com.homecam.cam.call.CallManager
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.DetectThrottle
import com.homecam.cam.core.DeviceModel
import com.homecam.cam.core.EventTracker
import com.homecam.cam.core.StartReason
import com.homecam.cam.core.MotionDetector
import com.homecam.cam.core.Packet
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recorder
import com.homecam.cam.core.Recording
import com.homecam.cam.core.RecordingIndex
import com.homecam.cam.core.Retention
import com.homecam.cam.core.SegmentFactory
import com.homecam.cam.core.SoundDetector
import com.homecam.cam.core.ThermalGuard
import com.homecam.cam.core.UpdateStage
import com.homecam.cam.core.UpdateState
import com.homecam.cam.http.Broadcast
import com.homecam.cam.http.CallResult
import com.homecam.cam.http.CamApi
import com.homecam.cam.http.CamBackend
import com.homecam.cam.http.HttpServer
import com.homecam.cam.http.LiveSource
import com.homecam.cam.media.CameraPipeline
import com.homecam.cam.http.AccessGuard
import com.homecam.cam.http.AccessRecord
import java.net.Inet4Address
import java.net.InetAddress
import com.homecam.cam.media.LensProbe
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.OrientationFilter
import com.homecam.cam.core.Recovery
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.Focus
import com.homecam.cam.core.FocusSetting
import com.homecam.cam.core.FocusSupport
import com.homecam.cam.core.Night
import com.homecam.cam.core.NightSwitch
import com.homecam.cam.core.SensorLux
import com.homecam.cam.core.StreamCrop
import com.homecam.cam.core.LuxMeter
import com.homecam.cam.core.LuxPushGate
import com.homecam.cam.core.SceneLight
import com.homecam.cam.core.Noise
import android.hardware.camera2.CameraManager
import com.homecam.cam.media.LiveHub
import com.homecam.cam.media.MuxerSegment
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * 공기계 앱 본체. 포그라운드 서비스(camera|microphone)로 돌며 화면이 꺼져도 멈추지 않는다(CAM-08, REL-02).
 * - 촬영·인코딩(CameraPipeline) → 녹화(Recorder), 실시간(LiveHub)
 * - 감지(MotionDetector, SoundDetector) → 이벤트(EventTracker) → 고화질 녹화, RPi 알림(SSE)
 * - 보관 정리(Retention), 과열 관리(ThermalGuard)
 * - IFC 서버(HttpServer + CamApi), 영상통화(CallManager)
 */
class CamService : Service(), CamBackend {

    companion object {
        const val ACTION_START = "com.homecam.cam.START"
        const val ACTION_STOP = "com.homecam.cam.STOP"
        /** 시작 까닭([StartReason]) */
        const val EXTRA_REASON = "start_reason"
        private const val TAG = "Homecam"
        private const val CHANNEL_ID = "homecam"
        private const val TICK_MS = 1_000L
        /** 움직임 분석 간격(µs). 30fps에서 3장에 1장(초당 10장), 10fps에서는 모든 장. 시각 흔들림을 감안해 100ms보다 조금 짧게 */
        private const val ANALYSIS_INTERVAL_US = 90_000L
        /** 야간 전환 뒤 움직임 감지를 쉬는 시간 */
        private const val NIGHT_MOTION_MUTE_MS = 3_000L
        private const val ORIENTATION_PERIOD_US = 200_000
        private const val ORIENTATION_BATCH_US = 500_000

        /** 화면에 보여줄 현재 상태(MainActivity가 1초마다 읽는다). */
        @Volatile var statusText: String = "대기"
        @Volatile var running = false
            private set
    }

    private lateinit var secrets: Secrets
    private lateinit var configStore: ConfigStore
    @Volatile private var cfg = CamConfig()
    private lateinit var recRoot: File
    private lateinit var index: RecordingIndex
    private lateinit var recorder: Recorder
    private lateinit var tracker: EventTracker
    private lateinit var call: CallManager
    private val motion = MotionDetector()
    /**
     * 호흡 측정용으로만 돌리는 움직임 판정. 감지 이벤트·녹화·알림은 만들지 않는다. 배경이 섞이지 않게 [motion]과 따로 둔다.
     * - 측정 영역(`breath_roi`)이 있으면 영역에 겹치는 칸만 본다. 영역 밖의 움직임으로는 측정을 멈추지 않는다
     * - 영역이 없고 움직임 감지를 꺼 두었으면 화면 전체를 본다
     * - 민감도는 설정값
     */
    private val breathMotion = MotionDetector()
    private var breathMotionActive = false
    /** [breathMotion]이 지금 보는 영역. 바뀌면 배경을 버린다 */
    private var breathMotionRoi: List<Double>? = null
    private val sound = SoundDetector()
    private val throttle = DetectThrottle()
    private val thermal = ThermalGuard()
    // 접속 기록(SSE access)이 썸네일 여러 장처럼 한꺼번에 몰려도 넘치지 않게 넉넉히 둔다
    override val events = Broadcast(queueSize = 256)
    /** 호흡수 추정(시험판, 참고용·의료기기 아님). 꺼져 있으면 아무것도 하지 않는다 */
    private val breath = BreathWorker(
        publish = { j -> events.publish(Broadcast.sse("breath", j.toString())) },
        mediaOrigin = { lqHub?.originPtsUs to hqHub?.originPtsUs },
    )

    private lateinit var worker: HandlerThread
    private lateinit var workHandler: Handler
    private var server: HttpServer? = null
    @Volatile private var pipeline: CameraPipeline? = null
    /** 허용 IP·토큰 실패 제한(SECR-02). 서버를 다시 열어도 실패 횟수를 이어 간다 */
    private val guard by lazy {
        AccessGuard({ secrets.allowedIps }, { ip ->
            secrets.allowedIps = setOf(ip)
            Log.i(TAG, "allowed ip learned from first authorized request")
        })
    }
    private val accessLog by lazy { AccessLog(filesDir) }
    private val lastFailEventMs = HashMap<String, Long>()
    /** 지금 서버가 받는 주소(Wi-Fi 주소 + 루프백) */
    private var boundAddrs: List<InetAddress> = emptyList()
    private var netCallback: ConnectivityManager.NetworkCallback? = null
    /** 쓸 수 있는 렌즈(CAM-11). 시험이 끝나기 전에는 null */
    @Volatile private var lensList: List<LensInfo>? = null
    /** 지금 파이프라인이 쓰는 렌즈와 줌, 설정한 렌즈를 못 써서 기본 렌즈로 바꿨는지 */
    @Volatile private var lensChoice: Lenses.Choice? = null
    /** 이번 실행에서 계속 실패해 막은 렌즈 */
    private val blockedLenses = HashSet<String>()
    /** 공기계 자세(자동 회전). 가속도 센서를 느리게(5Hz, 0.5초 묶어 받기) 읽는다 */
    private lateinit var orientation: OrientationFilter
    @Volatile private var deviceOrientation: Int? = null
    @Volatile private var orientationState = "waiting"
    private var lastRotation: Int? = null
    private val orientationListener = object : SensorEventListener {
        override fun onSensorChanged(e: SensorEvent) {
// 유지 시간은 센서가 잰 시각으로 센다. 묶음이 도착한 시각으로 세면 확정이 다음 묶음까지 늦어진다
            val changed = orientation.update(e.values[0], e.values[1], e.values[2], OrientationFilter.eventMs(e.timestamp))
            val st = orientation.state
            if (st != orientationState) {
                Log.i(TAG, "orientation state $orientationState -> $st")
                orientationState = st
            }
            if (changed) {
                deviceOrientation = orientation.orientation
                Log.i(TAG, "device orientation ${orientation.orientation}")
                // 다시 시작하거나 업데이트한 뒤 누워 있어도 이 값을 쓴다(사용자 결정)
                orientation.orientation?.let { secrets.lastOrientation = it }
                pushStatusIfRotationChanged()
            }
        }
        override fun onAccuracyChanged(s: Sensor?, a: Int) {}
    }
    /**
     * 야간 모드(CAM-15, IFC-07 `night_*`). 1초마다 판단한다. 밝기 소스는 설정 `night_source`로 고른다
     * - camera: 촬영 중인 카메라의 노출·ISO·조리개와 화면 평균 밝기로 추정한 장면 밝기([SceneLight])
     * - sensor: 조도 센서([SensorLux]). wake-up 조도 센서가 있으면 그것을 쓴다. 화면이 꺼지면 값이 멈추는 기종이 있어(S21U 실기)
     *   화면이 꺼지거나 켜지면 값을 지우고 센서를 다시 등록해 새 첫 값을 받는다
     * 어느 쪽을 골라도 두 값을 모두 재서 상태에 낸다(비교용)
     */
    private val nightSwitch = NightSwitch()
    private val luxMeter = LuxMeter()
    private val luxGate = LuxPushGate()
    /** 판단에 쓰는 카메라 추정값(최근 중앙값). 모르면 null */
    @Volatile private var cameraLux: Double? = null
    /** 조도 센서 값. 화면이 꺼지거나 켜지면 지우고, 멈춘 값(예전 이벤트)은 거른다([SensorLux]) */
    private val sensorLux = SensorLux()
    @Volatile private var lightSensor: Sensor? = null
    /** 화면이 바뀐 뒤 진단 로그를 한 번씩만 남기려는 표시 */
    @Volatile private var loggedStale = false
    @Volatile private var loggedArrival = false
    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(ctx: Context, i: Intent) {
            sensorLux.onScreen(i.action == Intent.ACTION_SCREEN_ON, SystemClock.elapsedRealtimeNanos())
            loggedStale = false
            // 다시 등록하면 on-change 센서는 대개 지금 값을 첫 이벤트로 보낸다(화면이 꺼진 뒤에도 값을 얻을 수 있는지 실기에서 확인)
            workHandler.post { registerLight("screen ${if (i.action == Intent.ACTION_SCREEN_OFF) "off" else "on"}") }
        }
    }
    @Volatile private var nightActive = false
    @Volatile private var nightReason = Night.REASON_OFF
    /** 야간 전환 직후 밝기가 몇 프레임에 걸쳐 바뀌므로 이때까지 움직임 감지를 쉰다 */
    @Volatile private var motionMuteUntilMs = 0L
    @Volatile private var motionResetPending = false
    private var lastAnalysisUs = Long.MIN_VALUE
    private val lightListener = object : SensorEventListener {
        override fun onSensorChanged(e: SensorEvent) {
            val now = SystemClock.elapsedRealtimeNanos()
            when (sensorLux.onEvent(now, e.timestamp, e.values[0])) {
                SensorLux.Result.STALE -> if (!loggedStale) {
                    loggedStale = true
                    Log.i(TAG, "light sensor: dropped old event ${e.values[0]} (measured ${(now - e.timestamp) / 1_000_000}ms ago, before screen change)")
                }
                SensorLux.Result.VALID_AFTER_OFF -> Log.i(TAG, "light sensor: valid again with screen off (${e.values[0]} lux)")
                else -> {}
            }
            if (sensorLux.useArrivalTime && !loggedArrival) {
                loggedArrival = true
                Log.w(TAG, "light sensor: event timestamps look like a different clock, using arrival time")
            }
        }
        override fun onAccuracyChanged(s: Sensor?, a: Int) {}
    }
    @Volatile private var lqHub: LiveHub? = null
    @Volatile private var hqHub: LiveHub? = null
    @Volatile private var wallOffsetUs = 0L
    @Volatile private var callEnabled = false
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var startedAtMs = 0L
    private var startReason = StartReason.MANUAL
    private val diag by lazy { DiagStore(this) }
    private var ticks = 0L
    private var frameCount = 0L
    private var yBuf = ByteArray(0)
    private var pipelineErrors = 0
    private var lastFramesLq = 0L
    private var lastFramesHq = 0L
    @Volatile private var lqFps = 0.0
    @Volatile private var hqFps = 0.0
    private var lastBytesLq = 0L
    private var lastBytesHq = 0L
    /** 지난 10초의 실제 인코더 출력(IFC-05 `enc_diag`): kbps, 프레임당 kbit, 가장 긴 키프레임 간격(ms) */
    @Volatile private var encDiag: JSONObject? = null
    private val thumbs = LruCache<String, ByteArray>(200)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        DiagStore.installCrashHandler(this)
        when (intent?.action) {
            ACTION_STOP -> {
                secrets = Secrets(this)
                secrets.autoStart = false
                Watchdog.cancel(this)
                shutdown("사용자 중지")
                return START_NOT_STICKY
            }
            ACTION_START -> if (!running) {
                startReason = StartReason.of(intent.getStringExtra(EXTRA_REASON))
                startAll()
            }
            else -> {
                // 시스템이 서비스를 다시 살린 경우. 백그라운드에서는 카메라를 열 수 없으므로 화면을 통해 다시 시작한다.
                if (!running) {
                    Launcher.launchActivity(this, StartReason.RESTART)
                    stopSelf()
                    return START_NOT_STICKY
                }
            }
        }
        return START_STICKY
    }

    private fun startAll() {
        startForegroundCompat()
        running = true
        startedAtMs = System.currentTimeMillis()
        diag.updateAutoStart { it.withService(startedAtMs, startReason) }
        Launcher.cancelTapToStart(this)
        secrets = Secrets(this)
        secrets.autoStart = true
        // 앱이 죽거나 시스템이 정리해도 사람 손 없이 다시 살린다(Recovery)
        Watchdog.schedule(this, Recovery.CHECK_MS)
        configStore = ConfigStore(this)
        cfg = configStore.load()
        recRoot = File(getExternalFilesDir(null), "rec").apply { mkdirs() }
        index = RecordingIndex(recRoot)
        call = CallManager(this, object : CallManager.MicHandoff {
            override fun onCallMic(taken: Boolean) {
                pipeline?.audio?.useExternal(taken)
                // 통화 시작·끝(`call_active`)을 RPi가 10초 주기를 기다리지 않고 바로 알게 한다(IFC-05).
                pushStatus()
            }
            override fun onPcm(pcm: ByteArray) { pipeline?.audio?.pushExternal(pcm) }
        })

        wakeLock = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "homecam:run").apply { acquire() }
        @Suppress("DEPRECATION")
        wifiLock = getSystemService(WifiManager::class.java)
            .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "homecam:wifi").apply { acquire() }

        worker = HandlerThread("homecam-work").apply { start() }
        workHandler = Handler(worker.looper)

        recorder = Recorder(recRoot, index, segmentFactory(), { (it + wallOffsetUs) / 1_000 }, { cfg })
        tracker = EventTracker(object : EventTracker.Listener {
            override fun onEventStart(startMs: Long, trigger: String) {
                val p = pipeline ?: return
                recorder.startEvent(trigger, p.clockUs(), startMs)
            }
            override fun onEventTrigger(trigger: String) = recorder.addTrigger(trigger)
            override fun onEventEnd(endMs: Long) = recorder.endEvent()
        })

        val u = UpdateManager.state
        if (u.stage != UpdateStage.DOWNLOADING && u.stage != UpdateStage.INSTALLING) UpdateManager.cleanup(this)
        u.onChange = ::onUpdateChange

        workHandler.post {
            index.scan()
            runRetention()
            startServer()
            lensList = try { withFocusSupport(LensProbe(this).loadOrProbe(cfg)) } catch (e: Exception) {
                Log.e(TAG, "lens probe failed", e)
                null
            }
            breath.configure(cfg.breathEnabled, cfg.breathRoi, cfg.breathTune)
            startPipeline()
            workHandler.postDelayed(::tick, TICK_MS)
        }
        startOrientation()
        startLight()
    }

    /** 조도 센서. wake-up 조도 센서(화면이 꺼져도 깨워서 알림)가 있으면 그것을, 없으면 기본 조도 센서를 쓴다 */
    private fun startLight() {
        val sm = getSystemService(SensorManager::class.java)
        val wake = sm?.getDefaultSensor(Sensor.TYPE_LIGHT, true)
        Log.i(TAG, "wake-up light sensor: ${wake?.let { "${it.name} reporting=${it.reportingMode}" } ?: "none"}")
        registerReceiver(screenReceiver, IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_SCREEN_ON)
        })
        val light = wake ?: sm?.getDefaultSensor(Sensor.TYPE_LIGHT)
        if (light == null) {
            Log.w(TAG, "no light sensor")
            return
        }
        lightSensor = light
        Log.i(TAG, "light sensor ${light.name} wakeUp=${light.isWakeUpSensor} reporting=${light.reportingMode} max=${light.maximumRange}")
        // 시작할 때의 화면 상태로 시작한다(운영 중엔 대개 꺼져 있음). 그 전에 잰 저장 이벤트는 거른다
        sensorLux.onScreen(getSystemService(PowerManager::class.java).isInteractive, SystemClock.elapsedRealtimeNanos())
        registerLight("start")
    }

    /** 조도 센서를 (다시) 등록한다(작업 스레드) */
    private fun registerLight(why: String) {
        val light = lightSensor ?: return
        val sm = getSystemService(SensorManager::class.java) ?: return
        try { sm.unregisterListener(lightListener) } catch (_: Exception) {}
        val ok = sm.registerListener(lightListener, light, SensorManager.SENSOR_DELAY_NORMAL, workHandler)
        Log.i(TAG, "light sensor registered=$ok ($why)")
    }

    /** 분석 영상 한 장으로 장면 밝기를 추정해 [luxMeter]에 넣는다(분석 스레드). 녹화·감지에는 손대지 않는다 */
    private fun meterLight(img: Image, nowMs: Long) {
        val p = pipeline ?: return
        val m = p.meterFor(img.timestamp)
        val plane = img.planes[0]
        val y = SceneLight.meanLuma(plane.buffer, img.width, img.height, plane.rowStride, plane.pixelStride)
        luxMeter.add(nowMs, SceneLight.lux(m?.exposureNs, m?.iso, m?.boost, m?.aperture, y), LuxMeter.aeSettled(m?.aeState))
    }

    /** 야간 모드를 다시 판단하고, 바뀌었으면 촬영 요청만 바꾼다(작업 스레드) */
    private fun evaluateNight() {
        val c = cfg
        val now = System.currentTimeMillis()
        cameraLux = if (pipeline == null) null else luxMeter.median(now)
        if (sensorLux.tick(SystemClock.elapsedRealtimeNanos())) {
            Log.i(TAG, "light sensor: no new event after screen on, using last value ${sensorLux.value}")
        }
        val sensor = c.nightSource == Night.SOURCE_SENSOR
        // 판단값: 고른 소스의 값. 모르면 null(지금 상태 유지)
        // - camera: 추정에 필요한 값(노출 시간·ISO)을 주지 않는 기종이면 no_sensor. 카메라가 꺼져 있으면 값 없음
        // - sensor: 조도 센서가 없으면 no_sensor. 화면이 꺼진 뒤 새 이벤트가 없으면 값 없음
        val lux = if (sensor) sensorLux.value?.toDouble() else cameraLux
        val capable = if (sensor) lightSensor != null else pipeline?.meterCapable != false
        val st = nightSwitch.update(now, c.nightMode, lux?.toFloat(), capable, c.nightOnLux, c.nightOffLux,
            c.nightHoldSeconds * 1_000L, c.nightSource)
        val reasonChanged = st.reason != nightReason
        nightReason = st.reason
        val shown = Night.luxRounded(lux?.toFloat())
        if (st.active == nightActive) {
            // 밝기가 뚜렷이 바뀌면(25% 이상) 10초 주기를 기다리지 않고 보낸다. 많아도 2초에 한 번
            if (reasonChanged) { pushStatus(); luxGate.sent(now, shown) }
            else if (luxGate.shouldPush(now, shown)) pushStatus()
            return
        }
        nightActive = st.active
        val noise = noiseMode(c, lensChoice)
        Log.i(TAG, "night ${if (st.active) "on" else "off"} (${st.reason}, ${c.nightSource} lux $shown), noise $noise")
        // 전환하면 노출이 몇 프레임에 걸쳐 바뀐다. 조명 변화 무시(화면 80% 이상)는 한 번에 바뀔 때만 잡으므로 잠시 쉰다.
        // 밝기 추정도 이 동안은 재지 않는다(바뀌는 중인 노출과 화면이 어긋남)
        motionMuteUntilMs = now + NIGHT_MOTION_MUTE_MS
        motionResetPending = true
        luxMeter.pauseUntil(now + NIGHT_MOTION_MUTE_MS)
        pipeline?.setNight(st.active, noise)
        breath.requestReset("night")
        pushStatus()
        luxGate.sent(now, shown)
    }

    private fun startOrientation() {
        val saved = secrets.lastOrientation
        orientation = OrientationFilter(saved = saved)
        deviceOrientation = saved
        if (saved != null) Log.i(TAG, "device orientation $saved (saved)")
        val sm = getSystemService(SensorManager::class.java)
        val acc = sm?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        if (acc == null) {
            Log.w(TAG, "no accelerometer, rotation stays unknown")
            orientationState = "no_sensor"
            return
        }
        val ok = sm.registerListener(orientationListener, acc, ORIENTATION_PERIOD_US, ORIENTATION_BATCH_US, workHandler)
        Log.i(TAG, "accelerometer ${acc.name} registered=$ok fifo=${acc.fifoMaxEventCount}")
        if (!ok) orientationState = "no_sensor"
    }

    /** 자동 회전에 쓰는 값. 지금 렌즈의 센서 방향과 전면 여부를 반영한다 */
    private fun rotation(): Int? {
        val p = pipeline ?: return null
        return OrientationFilter.rotation(p.sensorOrientation, p.isFront, deviceOrientation)
    }

    private fun pushStatusIfRotationChanged() {
        val r = rotation()
        if (r != lastRotation) {
            lastRotation = r
            breath.requestReset("rotation")
            pushStatus()
        }
    }

    /**
     * Wi-Fi 주소와 루프백에만 바인드한다(SECR-02: 모바일 데이터·핫스팟·IPv6 전역 주소 쪽 노출 차단).
     * 루프백은 adb forward 시험용이다. Wi-Fi 주소가 바뀌면 [watchWifi]가 다시 연다.
     */
    private fun startServer() {
        val api = CamApi(this, { secrets.token }, guard, ::onAccess)
        val addrs = listOfNotNull(wifiAddress()) + InetAddress.getLoopbackAddress()
        boundAddrs = addrs
        Log.i(TAG, "http bind: ${if (addrs.size > 1) "wifi + loopback" else "loopback only (no wifi)"}")
        server = HttpServer(secrets.port, api::handle, bindAddresses = addrs, streamBodyPaths = setOf("/update/apk"),
            onError = { e -> Log.w(TAG, "http connection error", e) }).also {
            try {
                it.start()
            } catch (e: Exception) {
                Log.e(TAG, "http start failed", e)
                statusText = "서버 시작 실패: 포트 ${secrets.port}"
            }
        }
        if (netCallback == null) watchWifi()
    }

    /** 지금 Wi-Fi 망의 IPv4 주소. 없으면 null */
    private fun wifiAddress(): InetAddress? {
        val cm = getSystemService(ConnectivityManager::class.java) ?: return null
        @Suppress("DEPRECATION")
        for (n in cm.allNetworks) {
            val caps = cm.getNetworkCapabilities(n) ?: continue
            if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) continue
            cm.getLinkProperties(n)?.linkAddresses?.map { it.address }?.firstOrNull { it is Inet4Address }?.let { return it }
        }
        return null
    }

    private fun watchWifi() {
        val cm = getSystemService(ConnectivityManager::class.java) ?: return
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) = recheckBind()
            override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) = recheckBind()
            override fun onLost(network: Network) = recheckBind()
        }
        try {
            cm.registerNetworkCallback(NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), cb)
            netCallback = cb
        } catch (e: Exception) {
            Log.w(TAG, "network callback failed", e)
        }
    }

    private fun recheckBind() {
        workHandler.post {
            if (!running) return@post
            val want = listOfNotNull(wifiAddress()) + InetAddress.getLoopbackAddress()
            if (want != boundAddrs) {
                Log.i(TAG, "wifi address changed (${boundAddrs.size} -> ${want.size} addrs), reopening http server")
                server?.stop()
                server = null
                startServer()
            }
        }
    }

    /** 접속 기록(SECR-02): 파일에 남기고 SSE `access`로 RPi에 보낸다. 실패는 같은 IP에서 1초에 한 번까지만 보낸다 */
    private fun onAccess(r: AccessRecord) {
        accessLog.add(r)
        if (r.result != "ok") {
            synchronized(lastFailEventMs) {
                val last = lastFailEventMs[r.ip] ?: 0L
                if (r.tsMs - last < 1_000) return
                lastFailEventMs[r.ip] = r.tsMs
                if (lastFailEventMs.size > 1000) lastFailEventMs.clear()
            }
        }
        events.publish(Broadcast.sse("access", r.toJson().toString()))
    }

    private fun segmentFactory() = SegmentFactory { file, q ->
        val p = pipeline ?: return@SegmentFactory null
        val vf = (if (q == Quality.LQ) p.lq else p.hq)?.outputFormat ?: return@SegmentFactory null
        val af = p.audio?.outputFormat ?: return@SegmentFactory null
        try { MuxerSegment(file, vf, af) } catch (e: Exception) {
            Log.w(TAG, "muxer open failed", e)
            null
        }
    }

    // ---- 촬영 파이프라인 ----

    /** 렌즈 목록에 초점 지원(CAM-12)을 붙인다. 카메라 특성만 읽으므로 빠르다 */
    private fun withFocusSupport(list: List<LensInfo>): List<LensInfo> {
        val mgr = getSystemService(CameraManager::class.java)
        return list.map { l ->
            val ch = try { mgr.getCameraCharacteristics(l.cameraId) } catch (_: Exception) { null }
            l.copy(
                focus = ch?.let { CameraPipeline.focusSupport(it) },
                noiseModes = ch?.let { CameraPipeline.noiseSupport(it) },
            )
        }
    }

    /** 초점 진단(IFC-05 `focus_diag`). 카메라가 꺼져 있으면 null */
    private fun focusDiag(p: CameraPipeline?): Any {
        p ?: return JSONObject.NULL
        fun arr(v: IntArray?) = v?.let { org.json.JSONArray(it.toList()) } ?: JSONObject.NULL
        fun rect(r: android.graphics.Rect?) = r?.let { org.json.JSONArray(listOf(it.left, it.top, it.right, it.bottom)) } ?: JSONObject.NULL
        return JSONObject()
            .put("af_mode", Focus.afModeName(p.afModeResult) ?: JSONObject.NULL)
            .put("af_region_requested", arr(p.afRegionRequested))
            .put("af_region_result", arr(p.afRegionResult))
            .put("af_fov", rect(p.afFov))
            .put("crop_region", rect(p.cropResult))
            .put("zoom_ratio", p.zoomRatioResult?.toDouble() ?: JSONObject.NULL)
            .put("af_trigger_ms", p.afTriggerMs ?: JSONObject.NULL)
    }

    /**
     * 촬영 진단(IFC-05 `capture_diag`): 카메라가 실제로 쓴 노이즈 제거 방식, 노출 시간(ms), ISO. 카메라가 꺼져 있으면 null.
     * 어두운 곳에서 fps를 낮추면 노출이 정말 길어지는지 보려는 값. 프레임마다 바뀌므로 상태 주기(10초)에만 실린다
     */
    private fun captureDiag(p: CameraPipeline?): Any {
        p ?: return JSONObject.NULL
        return JSONObject()
            .put("noise_reduction", Noise.resultName(p.noiseResult) ?: JSONObject.NULL)
            .put("exposure_ms", Noise.exposureMs(p.exposureNs) ?: JSONObject.NULL)
            .put("iso", p.iso ?: JSONObject.NULL)
    }

    /** 설정과 렌즈 지원으로 실제 노이즈 제거 방식을 정한다(지원하지 않으면 auto) */
    private fun noiseMode(c: CamConfig, choice: Lenses.Choice?) = Night.noiseMode(c.noiseMode, nightActive, choice?.lens?.noiseModes)

    /** 설정과 렌즈 지원으로 실제 초점 방식을 정한다(지원하지 않으면 auto) */
    private fun focusSetting(c: CamConfig, choice: Lenses.Choice?) =
        FocusSetting(Focus.applied(c.focusMode, choice?.lens?.focus), c.focusX, c.focusY, c.focusAf)

    private fun startPipeline() {
        val c = cfg
        val withHq = thermal.hqAllowed || !c.thermalGuard
        val choice = lensList?.let { Lenses.resolve(it, c.lensId, c.zoom, blockedLenses) }
        if (choice?.missing == true) Log.w(TAG, "lens ${c.lensId} not usable, using ${choice.lens.id}")
        val p = CameraPipeline(
            context = this, cfg = c, withHq = withHq,
            hqSink = { pk -> onHqPacket(pk) },
            lqSink = { pk -> onLqPacket(pk) },
            audioSink = { pk -> onAudioPacket(pk) },
            pcmTap = ::onPcm,
            onFrame = ::onFrame,
            onError = { code -> workHandler.post { onPipelineError(code) } },
            cameraId = choice?.lens?.cameraId,
            zoom = choice?.zoom ?: 1.0,
            focus = focusSetting(c, choice),
            noiseMode = noiseMode(c, choice),
            night = nightActive,
            stabilizationOff = breath.enabled,
        )
        breath.requestReset("pipeline")
        try {
            val changed = lensChoice != choice
            lensChoice = choice
            p.start()
            pipeline = p
            if (changed) pushStatus()
            // 렌즈(전면·후면, 센서 방향)가 바뀌면 회전 값도 바뀐다
            workHandler.post { pushStatusIfRotationChanged() }
            wallOffsetUs = System.currentTimeMillis() * 1_000 - p.clockUs()
            p.lq?.onFormat = { tryCreateHubs() }
            p.hq?.onFormat = { tryCreateHubs() }
            p.audio?.onFormat = { tryCreateHubs() }
            // 통화 중에 파이프라인을 다시 만든 경우(과열, 설정 변경): 마이크는 계속 통화 쪽 것을 쓴다.
            if (call.active) p.audio?.useExternal(true)
            tryCreateHubs()
            statusText = "동작 중: 고화질 ${if (withHq) p.hqSize else "꺼짐(과열)"}, 저화질 ${p.lqSize}"
        } catch (e: Exception) {
            Log.e(TAG, "pipeline start failed", e)
            try { p.stop() } catch (_: Exception) {}
            onPipelineError("start_failed")
        }
    }

    private fun stopPipeline() {
        val p = pipeline ?: return
        pipeline = null
        luxMeter.clear()
        p.stop()
        recorder.close()
        lqHub?.fragments?.closeAll()
        hqHub?.fragments?.closeAll()
        lqHub = null
        hqHub = null
        motion.reset()
    }

    private fun restartPipeline() {
        stopPipeline()
        if (running) startPipeline()
    }

    private fun onPipelineError(code: String) {
        if (!running) return
        Log.w(TAG, "pipeline error: $code")
        pipelineErrors++
        // 기본이 아닌 렌즈가 계속 실패하면 이번 실행 동안 막고 기본 렌즈로 찍는다(status lens_missing)
        val lc = lensChoice
        if (lc != null && !lc.lens.isDefault && pipelineErrors >= 2 && blockedLenses.add(lc.lens.id)) {
            Log.w(TAG, "lens ${lc.lens.id} blocked after errors")
        }
        stopPipeline()
        val delay = minOf(60_000L, 5_000L * pipelineErrors)
        statusText = "카메라 오류($code). ${delay / 1000}초 뒤 다시 시도"
        workHandler.postDelayed({ if (running && pipeline == null) startPipeline() }, delay)
    }

    @Synchronized
    private fun tryCreateHubs() {
        val p = pipeline ?: return
        val af = p.audio?.outputFormat ?: return
        if (lqHub == null) p.lq?.outputFormat?.let { vf ->
            lqHub = runCatching { LiveHub(vf, af) { p.lq?.requestKeyFrame() } }.getOrNull()
        }
        if (hqHub == null) p.hq?.outputFormat?.let { vf ->
            hqHub = runCatching { LiveHub(vf, af) { p.hq?.requestKeyFrame() } }.getOrNull()
        }
    }

    private fun onLqPacket(p: Packet) {
        recorder.onLq(p)
        lqHub?.onPacket(p)
    }

    private fun onHqPacket(p: Packet) {
        recorder.onHq(p)
        hqHub?.onPacket(p)
    }

    private fun onAudioPacket(p: Packet) {
        recorder.onLq(p)
        if (pipeline?.hq != null) recorder.onHq(p)
        lqHub?.onPacket(p)
        hqHub?.onPacket(p)
    }

    // ---- 감지 ----

    private fun onFrame(img: Image) {
        call.onFrame(img)
        // 호흡은 솎아내기 전 모든 프레임을 본다(빠른 진동이 호흡처럼 보이는 것을 막음). 꺼져 있으면 바로 돌아온다
        breath.offer(img)
        // 초당 10장 정도만 분석한다. 야간 모드에서는 fps가 바뀌므로 프레임 수가 아니라 시각(카메라 시계)으로 센다
        val tUs = img.timestamp / 1_000
        if (lastAnalysisUs != Long.MIN_VALUE && tUs - lastAnalysisUs in 0 until ANALYSIS_INTERVAL_US) return
        lastAnalysisUs = tUs
        // 밝기 추정은 움직임 감지를 꺼도 한다(야간 모드 판단)
        try { meterLight(img, System.currentTimeMillis()) } catch (e: Exception) { Log.w(TAG, "light meter failed", e) }
        val c = cfg
        // 호흡용 판정을 따로 쓸 때: 측정 영역이 있거나, 움직임 감지가 꺼져 있을 때
        val forBreath = breath.enabled && (c.breathRoi != null || !c.motionEnabled)
        if (!c.motionEnabled && !forBreath) { breathMotionActive = false; return }
        // 쉬던 동안이나 다른 영역의 배경은 버린다
        if (forBreath && (!breathMotionActive || c.breathRoi != breathMotionRoi)) breathMotion.reset()
        breathMotionActive = forBreath
        breathMotionRoi = c.breathRoi
        frameCount++
        if (motionResetPending) { motionResetPending = false; motion.reset(); breathMotion.reset() }
        if (System.currentTimeMillis() < motionMuteUntilMs) return
        val plane = img.planes[0]
        val buf = plane.buffer
        val n = buf.remaining()
        if (yBuf.size < n) yBuf = ByteArray(n)
        buf.get(yBuf, 0, n)
        if (forBreath) {
            // 호흡용: 판정만 넘기고 감지 이벤트는 만들지 않는다
            breath.onDetector(img.timestamp, breathMotion.process(yBuf, img.width, img.height, plane.rowStride, plane.pixelStride, c.motionSensitivity, c.breathZoneMask()))
        }
        if (!c.motionEnabled) return
        val moving = motion.process(yBuf, img.width, img.height, plane.rowStride, plane.pixelStride, c.motionSensitivity, c.zoneMask())
        // 호흡 측정도 그때그때 판정을 따라 멈춘다(RPi의 30초 유지가 아님). 쉬는 동안(야간 전환 직후)은 알리지 않는다
        if (!forBreath) breath.onDetector(img.timestamp, moving)
        if (moving) onDetect("motion", motion.lastLevel)
    }

    private fun onPcm(pcm: ShortArray, count: Int, rate: Int) {
        val c = cfg
        if (!c.soundEnabled) return
        if (sound.process(pcm, count, rate, c.soundThresholdDbfs, c.soundMinMs)) {
            onDetect("sound", sound.lastDbfs.toInt())
        }
    }

    private fun onDetect(type: String, level: Int) {
        val now = System.currentTimeMillis()
        val eventId = synchronized(tracker) {
            tracker.detect(type, now, cfg.maxEventSeconds * 1_000L)
            Recording.eventId(tracker.startMs)
        }
        val seq = throttle.next(type, now) ?: return
        events.publish(Broadcast.sse("detect", detectJson(type, seq, now, level, eventId)))
    }

    /**
     * IFC-02 감지 메시지. RPi는 새 `event_id`이거나 직전에 inactive였을 때만 `*_seq`를 올린다(NOTI-02).
     * 같은 이벤트 동안은 같은 `event_id`가 1초에 한 번까지 온다.
     */
    private fun detectJson(type: String, seq: Long, ts: Long, level: Int, eventId: String) =
        """{"type":"$type","seq":$seq,"ts_ms":$ts,"level":$level,"event_id":"$eventId"}"""

    // ---- 주기 작업 ----

    /** SSE `status`를 지금 보낸다(10초 주기와 별도로, 상태가 바뀌었을 때). */
    private fun pushStatus() {
        try {
            events.publish(Broadcast.sse("status", status().toString()))
        } catch (e: Exception) {
            Log.w(TAG, "status push failed", e)
        }
    }

    private fun tick() {
        if (!running) return
        ticks++
        val c = cfg
        tracker.tick(System.currentTimeMillis(), c.postRollSeconds * 1_000L, c.maxEventSeconds * 1_000L)
        evaluateNight()
        if (ticks % 10 == 0L) {
            updateFps()
            checkThermal()
            pushStatus()
        }
        if (ticks % 60 == 0L) runRetention()
        // 업데이트를 미룬 사람에게 다시 묻는다(CAM-10). 알림은 제안이 있을 때만 뜬다.
        if (ticks % (UpdateManager.REASK_MS / TICK_MS) == 0L) UpdateManager.refreshNotification(this)
        if (ticks % 600 == 0L && pipeline != null) pipelineErrors = 0
        workHandler.postDelayed(::tick, TICK_MS)
    }

    private fun updateFps() {
        val p = pipeline
        val lqF = p?.lq?.frames ?: 0
        val hqF = p?.hq?.frames ?: 0
        lqFps = ((lqF - lastFramesLq).coerceAtLeast(0)) / 10.0
        hqFps = ((hqF - lastFramesHq).coerceAtLeast(0)) / 10.0
        lastFramesLq = lqF
        lastFramesHq = hqF
        val lqB = p?.lq?.bytes ?: 0
        val hqB = p?.hq?.bytes ?: 0
        fun one(e: com.homecam.cam.media.VideoEncoder?, bytes: Long, fps: Double): Any {
            e ?: return JSONObject.NULL
            val kbps = bytes * 8 / 10.0 / 1000
            return JSONObject()
                .put("kbps", Math.round(kbps))
                .put("kbit_per_frame", if (fps > 0) Math.round(kbps / fps * 10) / 10.0 else JSONObject.NULL)
                .put("key_max_ms", e.takeMaxKeyIntervalUs() / 1000)
        }
        encDiag = if (p == null) null else JSONObject()
            .put("lq", one(p.lq, (lqB - lastBytesLq).coerceAtLeast(0), lqFps))
            .put("hq", one(p.hq, (hqB - lastBytesHq).coerceAtLeast(0), hqFps))
        lastBytesLq = lqB
        lastBytesHq = hqB
    }

    private fun checkThermal() {
        if (!cfg.thermalGuard) return
        // 과열 상태 API는 Android 10(API 29)부터 있다. 9에서는 배터리 온도로 판정한다(45°C 끄기, 40°C 되살림)
        val status = if (Build.VERSION.SDK_INT >= 29) {
            getSystemService(PowerManager::class.java).currentThermalStatus
        } else {
            val b = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return
            ThermalGuard.statusFromBatteryTemp(b.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) / 10.0)
        }
        if (thermal.update(status, SystemClock.elapsedRealtime())) {
            Log.w(TAG, "thermal: hqAllowed=${thermal.hqAllowed} status=$status")
            recorder.resetHq()
            restartPipeline()
        }
    }

    private fun freeBytes(): Long = try { StatFs(recRoot.path).availableBytes } catch (_: Exception) { 0 }

    private fun runRetention() {
        val plan = Retention.plan(index.all(Quality.LQ), index.all(Quality.HQ), cfg, System.currentTimeMillis(), freeBytes())
        for (r in plan) {
            index.file(r).delete()
            index.remove(r)
            thumbs.remove(r.id)
        }
        if (plan.isNotEmpty()) Log.i(TAG, "retention: deleted ${plan.size}")
    }

    // ---- CamBackend(IFC) ----

    override fun status(): JSONObject {
        val battery = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val pm = getSystemService(PowerManager::class.java)
        return JSONObject().apply {
            put("ok", true)
            put("app_version", BuildConfig.VERSION_NAME)
            put("build_date", BuildConfig.BUILD_DATE)
            // 공기계 모델의 짧은 이름(예: S21U, Note8). 표에 없으면 Build.MODEL 그대로
            put("device_model", DeviceModel.shortName(Build.MODEL))
            put("uptime_s", (System.currentTimeMillis() - startedAtMs) / 1000)
            put("start_reason", startReason)
            put("last_auto_start", diag.autoStart?.toJson() ?: JSONObject.NULL)
            put("last_crash", diag.crash?.toJson() ?: JSONObject.NULL)
            put("battery_temp_c", (battery?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0) / 10.0)
            put("battery_pct", battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1)
            put("plugged", (battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0)
            // Android 9(API 28)에는 과열 상태 API가 없어 -1(모름). 그때 판정 근거는 battery_temp_c
            put("thermal_status", if (Build.VERSION.SDK_INT >= 29) pm.currentThermalStatus else -1)
            put("storage_free_bytes", freeBytes())
            put("quota_bytes", cfg.totalQuotaBytes)
            put("lq_used_bytes", index.usedBytes(Quality.LQ))
            put("hq_used_bytes", index.usedBytes(Quality.HQ))
            put("lq_oldest_ms", index.oldestMs(Quality.LQ) ?: JSONObject.NULL)
            put("hq_recording", recorder.hqRecording)
            put("hq_enabled", pipeline?.hq != null)
            // 녹음 켜기/끄기의 실제 적용 값(IFC-07 `record_audio`). 마이크가 없으면(파이프라인 꺼짐) 설정값
            put("record_audio", pipeline?.audio?.let { !it.muted } ?: cfg.recordAudio)
            put("call_accept", cfg.callAccept)
            put("call_enabled", callEnabled)
            put("call_active", call.active)
            put("lq_fps", lqFps)
            put("hq_fps", hqFps)
            put("camera_running", pipeline != null)
            // 실제로 쓰는 크기·fps(설정한 크기를 지원하지 않으면 바뀐 값). 카메라가 꺼져 있으면 null
            val pp = pipeline
            put("hq_width", pp?.hqSize?.width ?: JSONObject.NULL)
            put("hq_height", pp?.hqSize?.height ?: JSONObject.NULL)
            put("lq_width", pp?.lqSize?.width ?: JSONObject.NULL)
            put("lq_height", pp?.lqSize?.height ?: JSONObject.NULL)
            put("fps", pp?.fps ?: JSONObject.NULL)
            put("device_orientation", deviceOrientation ?: JSONObject.NULL)
            put("upright_rotation", rotation() ?: JSONObject.NULL)
            put("orientation_state", orientationState)
            put("orientation_source", if (::orientation.isInitialized) orientation.source ?: JSONObject.NULL else JSONObject.NULL)
            val lc = lensChoice
            put("lens_id", lc?.lens?.id ?: JSONObject.NULL)
            put("zoom", lc?.zoom ?: JSONObject.NULL)
            put("lens_missing", lc?.missing ?: false)
            // 초점(CAM-12): 실제 방식(렌즈가 지원하지 않으면 auto), 지점, 지금 렌즈가 지원하는 방식, AF 상태, 초점 거리
            val fs = focusSetting(cfg, lc)
            put("focus_mode", fs.mode)
            put("focus_x", fs.x)
            put("focus_y", fs.y)
            put("focus_modes", org.json.JSONArray((lc?.lens?.focus ?: FocusSupport.NONE).modes))
            put("focus_state", Focus.stateName(pp?.afState) ?: JSONObject.NULL)
            put("focus_distance_dpt", pp?.focusDistance?.let { Math.round(it * 100) / 100.0 } ?: JSONObject.NULL)
            put("focus_af", fs.af)
            put("focus_diag", focusDiag(pp))
            // 노이즈 제거: 지금 렌즈가 지원하는 값(auto는 항상)과 실제로 쓰는 값(지원하지 않으면 auto)
            put("noise_modes", org.json.JSONArray(lc?.lens?.noiseModes ?: listOf(Noise.AUTO)))
            put("noise_mode", noiseMode(cfg, lc))
            put("capture_diag", captureDiag(pp))
            // 카메라 능력(지금 렌즈): 분석용 큰 스트림을 더할 수 있는지 보는 값. 촬영을 시작한 뒤 한 번 조회한다
            put("camera_caps", pp?.caps ?: JSONObject.NULL)
            put("enc_diag", encDiag ?: JSONObject.NULL)
            // 야간 모드: 지금 야간으로 찍는지, 마지막 조도(off여도 보임), 이유, 요청한 AE 범위
            put("night_active", nightActive)
            // 판단에 쓰는 값(고른 소스), 소스, 두 소스의 값(비교용). 카메라 추정값과 조도 센서는 숫자가 다르다
            val sensorV = Night.luxRounded(sensorLux.value)
            val cameraV = Night.luxRounded(cameraLux?.toFloat())
            put("night_source", cfg.nightSource)
            put("night_lux", (if (cfg.nightSource == Night.SOURCE_SENSOR) sensorV else cameraV) ?: JSONObject.NULL)
            put("night_camera_lux", cameraV ?: JSONObject.NULL)
            put("night_sensor_lux", sensorV ?: JSONObject.NULL)
            put("night_reason", nightReason)
            put("night_fps_range", pp?.fpsRange?.let { org.json.JSONArray(it.toList()) } ?: JSONObject.NULL)
            // 호흡수 추정(관리자용): 상태, 처리 시간(0.1초 분석 한 번), 바쁜 비율, 건너뛴 프레임, 끈 손떨림 보정
            breath.status(this, pp?.stabilizationDisabled ?: emptyList())
            // 스트림마다 화각 중 쓰는 영역(계산값). 호흡 점을 실시간 영상 위에 그릴 때 쓴다
            val fov = pp?.streamFov()
            fun arr4(r: FloatArray) = org.json.JSONArray(r.map { Math.round(it * 10_000) / 10_000.0 })
            put("stream_fov", fov?.let { m -> JSONObject().also { o -> m.forEach { (k, r) -> o.put(k, arr4(r)) } } } ?: JSONObject.NULL)
            // 분석 영상(0~1)이 저화질·고화질 영상 안의 어느 사각형인지(그 영상 기준 0~1). stream_fov에서 계산
            put("breath_view", fov?.get("analysis")?.let { a ->
                JSONObject().also { o -> fov.forEach { (k, r) -> if (k != "analysis") o.put(k, arr4(StreamCrop.viewIn(a, r))) } }
            } ?: JSONObject.NULL)
            update.toStatus(this)
        }
    }

    override fun config(): CamConfig = cfg

    override fun applyConfig(c: CamConfig) {
        val old = cfg
        cfg = c
        configStore.save(c)
        if (old.needsPipelineRestart(c) || old.thermalGuard != c.thermalGuard) {
            if (old.lensId != c.lensId) workHandler.post { blockedLenses.clear() }
            workHandler.post { restartPipeline() }
        } else if (old.zoom != c.zoom) {
            // 줌만 바뀌면 파이프라인을 다시 만들지 않는다
            workHandler.post {
                val lc = lensChoice ?: return@post
                val z = if (lc.missing) lc.zoom else lc.lens.clampZoom(c.zoom)
                pipeline?.setZoom(z)
                breath.requestReset("zoom")
                lensChoice = lc.copy(zoom = z)
                pushStatus()
            }
        }
        if (!old.needsPipelineRestart(c) && old.thermalGuard == c.thermalGuard && old.focusChanged(c)) {
            // 초점만 바뀌면 파이프라인을 다시 만들지 않는다(CAM-12)
            workHandler.post {
                pipeline?.setFocus(focusSetting(c, lensChoice))
                breath.requestReset("focus")
                pushStatus()
            }
        }
        if (!old.needsPipelineRestart(c) && old.thermalGuard == c.thermalGuard && old.noiseMode != c.noiseMode) {
            // 노이즈 제거만 바뀌면 파이프라인을 다시 만들지 않는다(녹화·실시간 유지)
            workHandler.post {
                pipeline?.setNoise(noiseMode(c, lensChoice))
                Log.i(TAG, "noise mode ${c.noiseMode} -> ${noiseMode(c, lensChoice)}")
                pushStatus()
            }
        }
        if (old.nightMode != c.nightMode || old.nightOnLux != c.nightOnLux || old.nightOffLux != c.nightOffLux ||
            old.nightHoldSeconds != c.nightHoldSeconds || old.nightSource != c.nightSource) {
            // 야간 설정은 촬영을 다시 시작하지 않는다. off·on은 바로, auto는 유지 시간을 지켜 바뀐다
            workHandler.post { evaluateNight() }
        }
        if (old.recordAudio != c.recordAudio) {
            // 녹음 켜기/끄기는 무음으로 바꾸기만 하므로 파이프라인을 다시 시작하지 않는다(실시간 연결 유지)
            pipeline?.audio?.muted = !c.recordAudio
            Log.i(TAG, "record audio ${c.recordAudio}")
            // RPi가 10초 주기를 기다리지 않고 바로 알게 한다(IFC-05 `record_audio`)
            workHandler.post { pushStatus() }
        }
        if (old.breathEnabled != c.breathEnabled || old.breathRoi != c.breathRoi || old.breathTune != c.breathTune) {
            // 촬영을 다시 시작하지 않는다. 손떨림 보정은 호흡을 켤 때만 끄고, 끌 때 템플릿 기본값으로 돌린다
            workHandler.post {
                breath.configure(c.breathEnabled, c.breathRoi, c.breathTune)
                if (old.breathEnabled != c.breathEnabled) {
                    pipeline?.setStabilizationOff(c.breathEnabled)
                    breath.requestReset("stabilization")
                }
                Log.i(TAG, "breath ${c.breathEnabled} roi ${c.breathRoi} tuned ${BreathTune.tuned(c.breathTune)}")
                pushStatus()
            }
        }
        if (old.callAccept != c.callAccept) {
            // 진행 중인 통화는 끊지 않는다. 다음 offer부터 거절한다([callOffer])
            Log.i(TAG, "call accept ${c.callAccept}")
            workHandler.post { pushStatus() }
        }
        workHandler.post { runRetention() }
    }

    override fun lenses(): List<LensInfo>? = lensList

    override fun callEnabled(): Boolean = callEnabled

    override fun setCallEnabled(enabled: Boolean) {
        callEnabled = enabled
        call.setEnabled(enabled)
    }

    override fun recordings(q: Quality, fromMs: Long, toMs: Long): List<Recording> = index.query(q, fromMs, toMs)

    override fun recordingFile(id: String): File? = index.find(id)?.let { index.file(it) }?.takeIf { it.exists() }

    override fun thumbnail(id: String): ByteArray? {
        thumbs.get(id)?.let { return it }
        val f = recordingFile(id) ?: return null
        val mmr = MediaMetadataRetriever()
        return try {
            mmr.setDataSource(f.path)
            val bmp = mmr.getFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC) ?: return null
            val w = 320
            val h = bmp.height * w / bmp.width
            val small = Bitmap.createScaledBitmap(bmp, w, h, true)
            val out = ByteArrayOutputStream()
            small.compress(Bitmap.CompressFormat.JPEG, 70, out)
            out.toByteArray().also { thumbs.put(id, it) }
        } catch (e: Exception) {
            null
        } finally {
            mmr.release()
        }
    }

    override fun live(q: Quality): LiveSource? = if (q == Quality.LQ) lqHub else hqHub

    override fun eventsHello(): ByteArray = Broadcast.sse("status", status().toString())

    /** 통화 받기(IFC-07 `call_accept`)가 꺼져 있으면 RPi가 허용했어도 거절한다(이중 확인) */
    override fun callOffer(sdp: String): CallResult =
        if (!cfg.callAccept) CallResult.NotAllowed else call.offer(sdp)

    override fun callHangup() = call.hangup()

    // ---- 앱 업데이트(IFC-12) ----

    override val update: UpdateState get() = UpdateManager.state

    override fun updateApkFile(): File = UpdateManager.apkFile(this)

    override fun installUpdate(apk: File) {
        workHandler.post { UpdateManager.install(this, apk) }
    }

    /** 업데이트 상태가 바뀌면: 사람이 눌렀으면 RPi에 `update_request`, 상태 SSE, 알림 갱신. */
    private fun onUpdateChange() {
        val u = update
        val o = u.offer
        if (u.stage == UpdateStage.REQUESTED && o != null) {
            events.publish(Broadcast.sse("update_request", JSONObject().put("version", o.version).put("sha256", o.sha256).toString()))
        }
        pushStatus()
        UpdateManager.refreshNotification(this)
    }

    // ---- 종료 ----

    private fun shutdown(reason: String) {
        if (!running) {
            stopSelf()
            return
        }
        running = false
        Log.i(TAG, "stop: $reason")
        try { getSystemService(SensorManager::class.java)?.unregisterListener(orientationListener) } catch (_: Exception) {}
        try { getSystemService(SensorManager::class.java)?.unregisterListener(lightListener) } catch (_: Exception) {}
        try { unregisterReceiver(screenReceiver) } catch (_: Exception) {}
        breath.shutdown()
        netCallback?.let { cb -> try { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) } catch (_: Exception) {} }
        netCallback = null
        UpdateManager.state.onChange = null
        if (::workHandler.isInitialized) {
            workHandler.removeCallbacksAndMessages(null)
            workHandler.post {
                stopPipeline()
                server?.stop()
                call.release()
                events.closeAll()
            }
            worker.quitSafely()
            worker.join(5_000)
        }
        wakeLock?.let { if (it.isHeld) it.release() }
        wifiLock?.let { if (it.isHeld) it.release() }
        statusText = "중지: $reason"
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        shutdown("서비스 종료")
        super.onDestroy()
    }

    private fun startForegroundCompat() {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, "홈캠", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        val n = Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("홈캠 동작 중")
            .setContentText("녹화와 감지를 하고 있습니다")
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        // 서비스 종류를 주는 호출은 Android 10(API 29)부터 있다. 9에는 종류 제한이 없어 그냥 시작한다
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(1, n)
        }
    }
}
