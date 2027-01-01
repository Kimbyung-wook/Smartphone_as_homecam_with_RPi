package com.homecam.cam

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.media.MediaMetadataRetriever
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
import com.homecam.cam.core.BreathRecorder
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.EventTracker
import com.homecam.cam.core.StartReason
import com.homecam.cam.core.Packet
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recorder
import com.homecam.cam.core.Recording
import com.homecam.cam.core.RecordingIndex
import com.homecam.cam.core.Retention
import com.homecam.cam.core.SegmentFactory
import com.homecam.cam.core.ThermalGuard
import com.homecam.cam.core.UpdateStage
import com.homecam.cam.core.UpdateState
import com.homecam.cam.http.Broadcast
import com.homecam.cam.http.CallResult
import com.homecam.cam.http.CamApi
import com.homecam.cam.http.CamBackend
import com.homecam.cam.http.LiveSource
import com.homecam.cam.media.CameraPipeline
import com.homecam.cam.http.AccessGuard
import com.homecam.cam.http.AccessRecord
import com.homecam.cam.media.LensProbe
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Recovery
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.Focus
import com.homecam.cam.core.FocusSetting
import com.homecam.cam.core.Night
import android.hardware.camera2.CameraManager
import com.homecam.cam.media.LiveHub
import com.homecam.cam.media.MuxerSegment
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * 공기계 앱 본체. 포그라운드 서비스(camera|microphone)로 돌며 화면이 꺼져도 멈추지 않는다(CAM-08, REL-02).
 * - 촬영·인코딩(CameraPipeline) → 녹화(Recorder), 실시간(LiveHub)
 * - 감지([FrameAnalysis]) → 이벤트(EventTracker) → 고화질 녹화, RPi 알림(SSE)
 * - 보관 정리(Retention), 과열 관리(ThermalGuard)
 * - IFC 서버([ServerBinder] + CamApi), 영상통화(CallManager)
 * - 야간 모드([NightControl]), 자동 회전([OrientationWatch]), 상태 JSON([StatusReport])
 * 이 클래스에는 생명 주기, 설정 적용, 파이프라인 시작과 멈춤, 주기 작업, CamBackend가 남는다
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
    private val thermal = ThermalGuard()
    // 접속 기록(SSE access)이 썸네일 여러 장처럼 한꺼번에 몰려도 넘치지 않게 넉넉히 둔다
    override val events = Broadcast(queueSize = 256)
    /** 호흡수 추정(시험판, 참고용·의료기기 아님). 꺼져 있으면 아무것도 하지 않는다 */
    private val breath = BreathWorker(
        publish = { j -> events.publish(Broadcast.sse("breath", j.toString())) },
        mediaOrigin = { lqHub?.originPtsUs to hqHub?.originPtsUs },
        recContext = { JSONObject().put("zoom", cfg.zoom).put("lens_id", lensChoice?.lens?.id ?: JSONObject.NULL) },
    )
    /** 점 움직임 기록(BRR-05). 메모리에만 두고, 앱을 다시 시작하면 사라진다 */
    private val breathRec = BreathRecorder(
        clockNs = SystemClock::elapsedRealtimeNanos,
        later = { ms, f -> if (::workHandler.isInitialized) workHandler.postDelayed(f, ms) },
        header = { JSONObject().put("app_version", BuildConfig.VERSION_NAME).put("version_code", BuildConfig.VERSION_CODE) },
    ).also { breath.recorder = it; it.busy = breath::behind }

    private lateinit var worker: HandlerThread
    private lateinit var workHandler: Handler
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
    /** 쓸 수 있는 렌즈(CAM-11). 시험이 끝나기 전에는 null */
    @Volatile private var lensList: List<LensInfo>? = null
    /** 지금 파이프라인이 쓰는 렌즈와 줌, 설정한 렌즈를 못 써서 기본 렌즈로 바꿨는지 */
    @Volatile private var lensChoice: Lenses.Choice? = null
    /** 이번 실행에서 계속 실패해 막은 렌즈 */
    private val blockedLenses = HashSet<String>()
    /** 공기계 자세(자동 회전) */
    private val orient = OrientationWatch(this) { pushStatusIfRotationChanged() }
    /** 야간 모드(CAM-15) */
    private val night: NightControl = NightControl(this, { cfg }, { pipeline }, { lensChoice }, ::pushStatus,
        muteMotion = { until -> analysis.muteUntil(until) }, resetBreath = { breath.requestReset(it) })
    /** 감지(움직임·소리)와 호흡 쪽 움직임 판정 */
    private val analysis: FrameAnalysis = FrameAnalysis({ cfg }, { call }, breath, night, { tracker }, events)
    /** HTTP 서버를 Wi-Fi 주소와 루프백에 연다(SECR-02) */
    private val binder = ServerBinder(this, { workHandler }, { running }, { secrets.port },
        { CamApi(this, { secrets.token }, guard, ::onAccess) })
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
            binder.start()
            lensList = try { withFocusSupport(LensProbe(this).loadOrProbe(cfg)) } catch (e: Exception) {
                Log.e(TAG, "lens probe failed", e)
                null
            }
            breath.configure(cfg.breathEnabled, cfg.breathRoi, cfg.breathTune)
            startPipeline()
            workHandler.postDelayed(::tick, TICK_MS)
        }
        orient.start(secrets, workHandler)
        night.start(workHandler)
    }

    /** 회전 값이 바뀌었으면 호흡을 새로 재고 상태를 보낸다(작업 스레드) */
    private fun pushStatusIfRotationChanged() {
        if (orient.rotationChanged(pipeline)) {
            breath.requestReset("rotation")
            pushStatus()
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

    /** 설정과 렌즈 지원으로 실제 노이즈 제거 방식을 정한다(지원하지 않으면 auto) */
    private fun noiseMode(c: CamConfig, choice: Lenses.Choice?) = Night.noiseMode(c.noiseMode, night.active, choice?.lens?.noiseModes)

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
            pcmTap = analysis::onPcm,
            onFrame = analysis::onFrame,
            onError = { code -> workHandler.post { onPipelineError(code) } },
            cameraId = choice?.lens?.cameraId,
            zoom = choice?.zoom ?: 1.0,
            focus = focusSetting(c, choice),
            noiseMode = noiseMode(c, choice),
            night = night.active,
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
        night.clearMeter()
        p.stop()
        recorder.close()
        lqHub?.fragments?.closeAll()
        hqHub?.fragments?.closeAll()
        lqHub = null
        hqHub = null
        analysis.resetMotion()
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
        night.evaluate()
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

    override fun status(): JSONObject = StatusReport.build(statusInputs(), breath::status, update = { update.toStatus(it) })

    /** 상태 JSON의 재료를 읽는다(HTTP 스레드 등) */
    private fun statusInputs(): StatusInputs {
        val battery = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val pm = getSystemService(PowerManager::class.java)
        val pp = pipeline
        val c = cfg
        val lc = lensChoice
        return StatusInputs(
            appVersion = BuildConfig.VERSION_NAME,
            buildDate = BuildConfig.BUILD_DATE,
            model = Build.MODEL,
            uptimeS = (System.currentTimeMillis() - startedAtMs) / 1000,
            startReason = startReason,
            lastAutoStart = diag.autoStart?.toJson(),
            lastCrash = diag.crash?.toJson(),
            batteryTemp = battery?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0),
            batteryLevel = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1),
            batteryPlugged = battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0),
            thermalStatus = if (Build.VERSION.SDK_INT >= 29) pm.currentThermalStatus else -1,
            storageFreeBytes = freeBytes(),
            cfg = c,
            lqUsedBytes = index.usedBytes(Quality.LQ),
            hqUsedBytes = index.usedBytes(Quality.HQ),
            lqOldestMs = index.oldestMs(Quality.LQ),
            hqRecording = recorder.hqRecording,
            callEnabled = callEnabled,
            callActive = call.active,
            lqFps = lqFps,
            hqFps = hqFps,
            cam = pp?.statusCam(),
            deviceOrientation = orient.deviceOrientation,
            uprightRotation = orient.rotation(pp),
            orientationState = orient.state,
            orientationSource = orient.source,
            lens = lc,
            focus = focusSetting(c, lc),
            noiseMode = noiseMode(c, lc),
            encDiag = encDiag,
            nightActive = night.active,
            nightSensorLux = night.sensorLuxValue,
            nightCameraLux = night.cameraLux,
            nightReason = night.reason,
        )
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
            workHandler.post { night.evaluate() }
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

    override val breathRecorder: BreathRecorder get() = breathRec

    override fun breathOn(): Boolean = breath.enabled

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
        orient.stop()
        night.stop()
        breath.shutdown()
        binder.stopWatching()
        UpdateManager.state.onChange = null
        if (::workHandler.isInitialized) {
            workHandler.removeCallbacksAndMessages(null)
            workHandler.post {
                stopPipeline()
                binder.stopServer()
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
