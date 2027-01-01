package com.homecam.cam

import android.media.Image
import android.util.Log
import com.homecam.cam.call.CallManager
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.DetectThrottle
import com.homecam.cam.core.EventTracker
import com.homecam.cam.core.MotionDetector
import com.homecam.cam.core.Recording
import com.homecam.cam.core.SoundDetector
import com.homecam.cam.http.Broadcast

/**
 * 분석 프레임과 소리로 감지한다(움직임, 소리 → 이벤트, SSE `detect`). 호흡 측정에 프레임과 움직임 판정을 넘긴다.
 *
 * 감지기(움직임·소리·알림 순번)는 서비스 객체와 수명이 같다(서비스 안에서 다시 시작해도 이어 간다. 나누기 전과 같음).
 * 스레드: [onFrame]은 분석 스레드, [onPcm]은 소리 스레드, [resetMotion]은 작업 스레드, [muteUntil]은 작업 스레드(야간 전환)
 */
internal class FrameAnalysis(
    private val cfg: () -> CamConfig,
    /** 서비스를 시작할 때마다 새로 만들므로 그때그때 읽는다 */
    private val call: () -> CallManager,
    private val breath: BreathWorker,
    private val night: NightControl,
    /** 서비스를 시작할 때마다 새로 만들므로 그때그때 읽는다 */
    private val tracker: () -> EventTracker,
    private val events: Broadcast,
) {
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
    /** 야간 전환 직후 밝기가 몇 프레임에 걸쳐 바뀌므로 이때까지 움직임 감지를 쉰다 */
    @Volatile private var motionMuteUntilMs = 0L
    @Volatile private var motionResetPending = false
    private var lastAnalysisUs = Long.MIN_VALUE
    private var frameCount = 0L
    private var yBuf = ByteArray(0)

    /** 야간 전환: [untilMs]까지 움직임 감지를 쉬고, 다음 분석 때 배경을 버린다 */
    fun muteUntil(untilMs: Long) {
        motionMuteUntilMs = untilMs
        motionResetPending = true
    }

    /** 촬영을 멈추면 움직임 감지의 배경을 버린다 */
    fun resetMotion() = motion.reset()

    fun onFrame(img: Image) {
        call().onFrame(img)
        // 호흡은 솎아내기 전 모든 프레임을 본다(빠른 진동이 호흡처럼 보이는 것을 막음). 꺼져 있으면 바로 돌아온다
        breath.offer(img)
        // 초당 10장 정도만 분석한다. 야간 모드에서는 fps가 바뀌므로 프레임 수가 아니라 시각(카메라 시계)으로 센다
        val tUs = img.timestamp / 1_000
        if (skip(lastAnalysisUs, tUs)) return
        lastAnalysisUs = tUs
        // 밝기 추정은 움직임 감지를 꺼도 한다(야간 모드 판단)
        try { night.meterLight(img, System.currentTimeMillis()) } catch (e: Exception) { Log.w(TAG, "light meter failed", e) }
        val c = cfg()
        // 호흡용 판정을 따로 쓸 때: 측정 영역이 있거나, 움직임 감지가 꺼져 있을 때
        val forBreath = forBreath(breath.enabled, c)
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

    fun onPcm(pcm: ShortArray, count: Int, rate: Int) {
        val c = cfg()
        if (!c.soundEnabled) return
        if (sound.process(pcm, count, rate, c.soundThresholdDbfs, c.soundMinMs)) {
            onDetect("sound", sound.lastDbfs.toInt())
        }
    }

    private fun onDetect(type: String, level: Int) {
        val now = System.currentTimeMillis()
        val tracker = tracker()
        val eventId = synchronized(tracker) {
            tracker.detect(type, now, cfg().maxEventSeconds * 1_000L)
            Recording.eventId(tracker.startMs)
        }
        val seq = throttle.next(type, now) ?: return
        events.publish(Broadcast.sse("detect", detectJson(type, seq, now, level, eventId)))
    }

    companion object {
        private const val TAG = "Homecam"
        /** 움직임 분석 간격(µs). 30fps에서 3장에 1장(초당 10장), 10fps에서는 모든 장. 시각 흔들림을 감안해 100ms보다 조금 짧게 */
        const val ANALYSIS_INTERVAL_US = 90_000L

        /** 지난 분석([lastUs], 처음이면 Long.MIN_VALUE)에서 분석 간격이 지나지 않았으면 이 장은 건너뛴다. 시계가 뒤로 가면 건너뛰지 않는다 */
        fun skip(lastUs: Long, tUs: Long): Boolean = lastUs != Long.MIN_VALUE && tUs - lastUs in 0 until ANALYSIS_INTERVAL_US

        /** 호흡용 움직임 판정을 따로 돌리는지: 호흡이 켜져 있고, 측정 영역이 있거나 움직임 감지가 꺼져 있을 때 */
        fun forBreath(breathOn: Boolean, c: CamConfig): Boolean = breathOn && (c.breathRoi != null || !c.motionEnabled)

        /**
         * IFC-02 감지 메시지. RPi는 새 `event_id`이거나 직전에 inactive였을 때만 `*_seq`를 올린다(NOTI-02).
         * 같은 이벤트 동안은 같은 `event_id`가 1초에 한 번까지 온다.
         */
        fun detectJson(type: String, seq: Long, ts: Long, level: Int, eventId: String) =
            """{"type":"$type","seq":$seq,"ts_ms":$ts,"level":$level,"event_id":"$eventId"}"""
    }
}
