package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToLong

/**
 * IFC-02 `breath` 이벤트 만들기와 보내는 때 고르기. **참고용이며 의료기기가 아니다.**
 * - 1초에 한 번, 상태가 바뀌면 바로 보낸다
 * - bpm, vectors, wave는 MEASURING일 때만 싣는다(다른 상태에서는 null 또는 빈 배열)
 */
object BreathReport {
    const val OFF = "OFF"

    /**
     * @param wallMs 입력 프레임 시계(ns)를 벽시계(ms)로 바꾼다
     * @param frameW 분석 영상 크기(회전·반전 전)
     */
    fun json(
        r: BreathEstimator.Result, tsMs: Long, wallMs: (Long) -> Long, frameW: Int, frameH: Int,
        lqOriginUs: Long? = null, hqOriginUs: Long? = null,
    ): JSONObject {
        val measuring = r.state == BreathEstimator.State.MEASURING
        return JSONObject().apply {
            put("ts_ms", tsMs)
            put("state", r.state.name)
            put("bpm", if (measuring && r.bpm != null) round(r.bpm, 10.0) else JSONObject.NULL)
            put("confidence", round(r.confidence, 100.0))
            put("reason", if (measuring) JSONObject.NULL else r.reason ?: JSONObject.NULL)
            put("region", r.region?.let { arr(it, 10_000.0) } ?: JSONObject.NULL)
            put("points", JSONArray().also { a -> r.points.forEach { a.put(arr(it, 10_000.0)) } })
            put("vectors", JSONArray().also { a -> if (measuring) r.vectors.forEach { a.put(arr(it, 1000.0)) } })
            val w = if (measuring) r.wave else null
            put("wave", w?.let {
                JSONObject().put("end_ts_ms", wallMs(it.endTsNs)).put("dt_ms", it.dtMs).put("v", arr(it.v, 1000.0)).apply {
                    // 실시간 fMP4 시각(tfdt를 µs로 바꾼 값)과 같은 기준. 인코더 pts는 카메라 시각(img.timestamp)과 같다
                    lqOriginUs?.let { o -> put("end_media_us", it.endTsNs / 1000 - o) }
                    hqOriginUs?.let { o -> put("end_media_us_hq", it.endTsNs / 1000 - o) }
                }
            } ?: JSONObject.NULL)
            put("frame", JSONArray().put(frameW).put(frameH))
        }
    }

    /** 끄는 순간 한 번 보낸다 */
    fun off(tsMs: Long): JSONObject = JSONObject().put("ts_ms", tsMs).put("state", OFF)

    private fun round(v: Double, k: Double) = (v * k).roundToLong() / k

    private fun arr(v: FloatArray, k: Double) = JSONArray().also { a -> v.forEach { a.put(round(it.toDouble(), k)) } }

    /** 보낼 때인지: 상태가 바뀌었거나 [intervalMs]가 지났을 때 */
    class Gate(private val intervalMs: Long = 1000) {
        private var lastState: String? = null
        private var lastMs = Long.MIN_VALUE

        fun shouldSend(nowMs: Long, state: String): Boolean {
            val due = state != lastState || lastMs == Long.MIN_VALUE || nowMs - lastMs >= intervalMs
            if (due) { lastState = state; lastMs = nowMs }
            return due
        }

        fun clear() { lastState = null; lastMs = Long.MIN_VALUE }
    }
}

/**
 * 호흡 분석 부하(IFC-05 `breath_*`). [windowMs]마다 끊어 앞 구간 값을 보여 준다.
 * [onStep]·[onFrame]·[roll]은 분석 스레드 하나에서, [onSkip]은 어느 스레드에서나 부른다.
 */
class BreathLoad(private val windowMs: Long = 10_000) {
    class Snapshot(
        /** 0.1초 분석 한 번(평가 포함)의 평균·최대 처리 시간(ms) */
        val stepMsAvg: Double,
        val stepMsMax: Double,
        /** 분석 스레드가 일한 시간 비율(%) */
        val busyPct: Double,
        /** 넣은 프레임 수, 밀려서 건너뛴 프레임 수 */
        val frames: Int,
        val skipped: Int,
    )

    @Volatile var last: Snapshot? = null
        private set
    @Volatile var skippedTotal = 0L
        private set
    private val skippedNow = java.util.concurrent.atomic.AtomicInteger()
    private var start = Long.MIN_VALUE
    private var steps = 0
    private var stepSum = 0.0
    private var stepMax = 0.0
    private var busy = 0.0
    private var frames = 0

    fun onStep(ms: Double) { steps++; stepSum += ms; if (ms > stepMax) stepMax = ms }

    fun onFrame(busyMs: Double) { frames++; busy += busyMs }

    fun onSkip() { skippedNow.incrementAndGet() }

    fun roll(nowMs: Long) {
        if (start == Long.MIN_VALUE) { start = nowMs; return }
        val span = nowMs - start
        if (span < windowMs) return
        val sk = skippedNow.getAndSet(0)
        skippedTotal += sk
        last = Snapshot(if (steps > 0) stepSum / steps else 0.0, stepMax, 100.0 * busy / span, frames, sk)
        start = nowMs
        steps = 0; stepSum = 0.0; stepMax = 0.0; busy = 0.0; frames = 0
    }

    fun clear() {
        last = null
        skippedTotal = 0
        skippedNow.set(0)
        start = Long.MIN_VALUE
        steps = 0; stepSum = 0.0; stepMax = 0.0; busy = 0.0; frames = 0
    }
}

/**
 * 스트림마다 화각(센서에서 쓰는 영역) 중 어디를 쓰는지(IFC-05 `stream_fov`). Camera2 규칙에 따른 계산값이다.
 * - RAW가 아닌 스트림은 화각(SCALER_CROP_REGION, 줌 비율을 쓰면 배열 전체) 안에서 자기 가로세로비로 가장 큰 가운데 사각형을 잘라 크기를 맞춘다
 * - 손떨림 보정(영상)이 켜져 있으면 기기가 더 잘라 낼 수 있다(호흡 측정을 켜면 끈다)
 */
object StreamCrop {
    /** 분석 영상(0~1)이 스트림 영상 안의 어느 사각형인지 [x, y, w, h](스트림 기준 0~1. 잘린 쪽은 0~1을 벗어남) */
    fun viewIn(analysis: FloatArray, stream: FloatArray) = floatArrayOf(
        (analysis[0] - stream[0]) / stream[2], (analysis[1] - stream[1]) / stream[3], analysis[2] / stream[2], analysis[3] / stream[3],
    )

    /** 화각 [fovW]×[fovH] 안에서 [w]×[h] 스트림이 쓰는 영역 [x, y, w, h](화각 기준 0~1) */
    fun rect(fovW: Int, fovH: Int, w: Int, h: Int): FloatArray {
        val fa = fovW.toDouble() / fovH
        val sa = w.toDouble() / h
        return if (sa >= fa) {
            val ch = (fa / sa).toFloat()
            floatArrayOf(0f, (1 - ch) / 2, 1f, ch)
        } else {
            val cw = (sa / fa).toFloat()
            floatArrayOf((1 - cw) / 2, 0f, cw, 1f)
        }
    }
}
