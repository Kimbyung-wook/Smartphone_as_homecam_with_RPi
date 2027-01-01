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
    /**
     * 보낼 상태. MEASURING인데 bpm이 없거나 유한하지 않으면(계산 오류) 숫자를 내지 않고 NO_SIGNAL(`invalid_value`)로 낸다
     */
    fun state(r: BreathEstimator.Result): Pair<BreathEstimator.State, String?> =
        if (r.state == BreathEstimator.State.MEASURING && (r.bpm == null || !r.bpm.isFinite())) BreathEstimator.State.NO_SIGNAL to INVALID
        else r.state to r.reason

    /**
     * 유한하지 않은 값(NaN, 무한대)은 보내지 않는다: bpm이 그러면 [state]대로 NO_SIGNAL, 점 목록은 그 항목을 빼고,
     * region·wave·roi는 null, tracks의 표본은 null, confidence는 0
     */
    fun json(
        r: BreathEstimator.Result, tsMs: Long, wallMs: (Long) -> Long, frameW: Int, frameH: Int,
        lqOriginUs: Long? = null, hqOriginUs: Long? = null, roi: List<Double>? = null,
        tuned: Boolean = false, moveCause: String? = null, movedAgoMs: Long? = null,
    ): JSONObject {
        val (state, reason) = state(r)
        val measuring = state == BreathEstimator.State.MEASURING
        return JSONObject().apply {
            put("ts_ms", tsMs)
            put("state", state.name)
            put("bpm", if (measuring) round(r.bpm!!, 10.0) else JSONObject.NULL)
            put("confidence", if (r.confidence.isFinite()) round(r.confidence, 100.0) else 0.0)
            put("reason", if (measuring) JSONObject.NULL else reason ?: JSONObject.NULL)
            val left = if (state == BreathEstimator.State.WARMUP && reason == "collecting") r.warmupLeftS?.takeIf { it.isFinite() } else null
            put("warmup_left_s", left?.let { round(it, 10.0) } ?: JSONObject.NULL)
            put("region", r.region?.takeIf { finite(it) }?.let { arr(it, 10_000.0) } ?: JSONObject.NULL)
            put("points", JSONArray().also { a -> r.points.filter { finite(it) }.forEach { a.put(arr(it, 10_000.0)) } })
            // vectors는 points와 같은 순서라 하나라도 유한하지 않으면 통째로 뺀다
            val vec = if (measuring && r.vectors.all { finite(it) } && r.points.all { finite(it) }) r.vectors else emptyList()
            put("vectors", JSONArray().also { a -> vec.forEach { a.put(arr(it, 1000.0)) } })
            val w = if (measuring) r.wave?.takeIf { finite(it.v) } else null
            put("wave", w?.let {
                JSONObject().put("end_ts_ms", wallMs(it.endTsNs)).put("dt_ms", it.dtMs).put("v", arr(it.v, 1000.0)).apply {
                    // 실시간 fMP4 시각(tfdt를 µs로 바꾼 값)과 같은 기준. 인코더 pts는 카메라 시각(img.timestamp)과 같다
                    lqOriginUs?.let { o -> put("end_media_us", it.endTsNs / 1000 - o) }
                    hqOriginUs?.let { o -> put("end_media_us_hq", it.endTsNs / 1000 - o) }
                }
            } ?: JSONObject.NULL)
            // 지금 적용 중인 측정 영역(분석 좌표 0~1). 없으면 null
            put("roi", roi?.takeIf { l -> l.all { it.isFinite() } }?.let { JSONArray().also { a -> it.forEach { v -> a.put(round(v, 10_000.0)) } } } ?: JSONObject.NULL)
            // 지금 따라가고 있는 점(제자리 표시용). MEASURING에서는 points·tracks를 쓴다
            put("watch", JSONArray().also { a -> if (!measuring) r.watch.filter { finite(it) }.forEach { a.put(arr(it, 10_000.0)) } })
            // tracks의 번호는 points의 번호라, points에서 뺀 항목이 있으면 보내지 않는다
            val tk = if (measuring && r.points.all { finite(it) }) r.tracks else null
            put("tracks", tk?.let {
                JSONObject().put("end_ts_ms", wallMs(it.endTsNs)).put("dt_ms", it.dtMs).apply {
                    lqOriginUs?.let { o -> put("end_media_us", it.endTsNs / 1000 - o) }
                    hqOriginUs?.let { o -> put("end_media_us_hq", it.endTsNs / 1000 - o) }
                    put("idx", JSONArray().also { a -> it.idx.forEach { i -> a.put(i) } })
                    // 0~1 좌표의 변위라 작다. 확대하지 않고 1e-5 단위로 보낸다. 놓친 표본은 null
                    put("xy", JSONArray().also { a -> it.xy.forEach { p ->
                        a.put(JSONArray().also { q -> p.forEach { v -> q.put(if (!v.isFinite()) JSONObject.NULL else round(v.toDouble(), 100_000.0)) } })
                    } })
                }
            } ?: JSONObject.NULL)
            put("frame", JSONArray().put(frameW).put(frameH))
            put("tuned", tuned)
            // 까닭은 MOVING일 때만. 지난 시간은 모든 상태에서(움직인 적이 없으면 null)
            put("move_cause", if (state == BreathEstimator.State.MOVING) moveCause ?: JSONObject.NULL else JSONObject.NULL)
            put("moved_ago_ms", movedAgoMs ?: JSONObject.NULL)
        }
    }

    /** 끄는 순간 한 번 보낸다 */
    fun off(tsMs: Long): JSONObject = JSONObject().put("ts_ms", tsMs).put("state", OFF)

    /** 측정 결과가 계산 오류로 유효하지 않을 때의 reason */
    const val INVALID = "invalid_value"

    private fun finite(v: FloatArray) = v.all { it.isFinite() }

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

/**
 * 호흡 측정이 왜 MOVING인지 숫자로 모은다(IFC-05 `breath_diag`). [windowMs]마다 끊어 앞 구간 값을 보여 준다.
 * 영상과 좌표는 넣지 않는다. 분석 스레드 하나에서만 부른다([last]는 어디서나 읽음).
 */
class BreathDiag(private val windowMs: Long = 10_000) {
    @Volatile var last: org.json.JSONObject? = null
        private set
    private var start = Long.MIN_VALUE
    private var steps = 0
    private var tracked = 0
    private var pointsSum = 0L
    private var trackedSum = 0L
    private var movedSum = 0L
    private var movedMax = 0
    private var scatteredSum = 0L
    private var scatteredMax = 0
    private var lostSum = 0L
    private var lostMax = 0
    private var commonMax = 0f
    private var limit = 0
    private var moving = 0
    private val by = LinkedHashMap<String, Int>()
    private val stepBy = LinkedHashMap<String, Int>()
    private val evalBy = LinkedHashMap<String, Int>()
    private val restartBy = LinkedHashMap<String, Int>()
    private val joinBy = LinkedHashMap<String, Int>()
    private val settleBy = LinkedHashMap<String, Int>()
    private var trimmedMax = 0.0
    private var evals = 0
    private var lastEval: BreathEstimator.EvalStat? = null
    private var lumaSum = 0.0
    private var lumaMin = Float.MAX_VALUE
    private var bucketFrames = 0L
    private var frames = 0

    /** 분석에 넣은 프레임 하나(실제 fps를 센다) */
    fun onFrame() { frames++ }

    /**
     * 0.1초 분석 한 번의 결과와 판정 재료
     * @param luma 그 묶음의 평균 휘도(0~255), [bucketN] 묶은 프레임 수
     * @param eval 이번에 판정했으면 그 재료([BreathEstimator.lastEval]), [restart] 측정 구간을 채우기 전에 다시 시작한 까닭([BreathEstimator.lastRestart])
     */
    fun add(r: BreathEstimator.Result, m: BreathEstimator.MotionStat?, luma: Float = 0f, bucketN: Int = 0,
            eval: BreathEstimator.EvalStat? = null, restart: String? = null, join: String? = null,
            settle: String? = null, trimmedS: Double = 0.0) {
        join?.let { joinBy[it] = (joinBy[it] ?: 0) + 1 }
        settle?.let { settleBy[it] = (settleBy[it] ?: 0) + 1 }
        if (trimmedS > trimmedMax) trimmedMax = trimmedS
        steps++
        if (eval != null) { evals++; evalBy[eval.reason] = (evalBy[eval.reason] ?: 0) + 1; lastEval = eval }
        else r.reason?.let { if (it in STEP_REASONS) stepBy[it] = (stepBy[it] ?: 0) + 1 }
        restart?.let { restartBy[it] = (restartBy[it] ?: 0) + 1 }
        lumaSum += luma
        if (luma < lumaMin) lumaMin = luma
        bucketFrames += bucketN
        if (r.state == BreathEstimator.State.MOVING) moving++
        if (m == null) return
        m.cause?.let { by[it] = (by[it] ?: 0) + 1 }
        if (m.cause == "few_points") return
        tracked++
        pointsSum += m.points
        trackedSum += m.tracked
        movedSum += m.moved; if (m.moved > movedMax) movedMax = m.moved
        scatteredSum += m.scattered; if (m.scattered > scatteredMax) scatteredMax = m.scattered
        lostSum += m.lost; if (m.lost > lostMax) lostMax = m.lost
        if (m.commonPx > commonMax) commonMax = m.commonPx
        limit = m.limit
    }

    fun roll(nowMs: Long) {
        if (start == Long.MIN_VALUE) { start = nowMs; return }
        if (nowMs - start < windowMs) return
        fun avg(s: Long) = if (tracked > 0) Math.round(s * 10.0 / tracked) / 10.0 else 0.0
        val span = nowMs - start
        last = org.json.JSONObject().apply {
            put("steps", steps)
            put("fps", Math.round(frames * 10_000.0 / span) / 10.0)
            put("bucket_frames_avg", if (steps > 0) Math.round(bucketFrames * 10.0 / steps) / 10.0 else 0.0)
            put("luma_avg", if (steps > 0) Math.round(lumaSum * 10 / steps) / 10.0 else JSONObject.NULL)
            put("luma_min", if (steps > 0) Math.round(lumaMin * 10.0) / 10.0 else JSONObject.NULL)
            put("moving_steps", moving)
            put("points_avg", avg(pointsSum))
            put("tracked_avg", avg(trackedSum))
            put("moved_avg", avg(movedSum)); put("moved_max", movedMax)
            put("scattered_avg", avg(scatteredSum)); put("scattered_max", scatteredMax)
            put("lost_avg", avg(lostSum)); put("lost_max", lostMax)
            put("common_px_max", Math.round(commonMax * 100) / 100.0)
            put("limit", limit)
            put("moving_by", org.json.JSONObject().apply {
                for (k in CAUSES) put(k, by[k] ?: 0)
            })
            put("step_by", org.json.JSONObject().apply { for (k in STEP_REASONS) put(k, stepBy[k] ?: 0) })
            put("evals", evals)
            put("eval_by", org.json.JSONObject().apply { for (k in EVAL_REASONS) put(k, evalBy[k] ?: 0) })
            put("restart_by", org.json.JSONObject().apply { for (k in RESTARTS) put(k, restartBy[k] ?: 0) })
            put("join_by", org.json.JSONObject().apply { for (k in JOINS) put(k, joinBy[k] ?: 0) })
            put("settle_by", org.json.JSONObject().apply { for (k in SETTLES) put(k, settleBy[k] ?: 0) })
            put("trimmed_s_max", Math.round(trimmedMax * 10) / 10.0)
            put("last_eval", lastEval?.let(::evalJson) ?: JSONObject.NULL)
        }
        start = nowMs
        steps = 0; tracked = 0; pointsSum = 0; trackedSum = 0; movedSum = 0; movedMax = 0; scatteredSum = 0; scatteredMax = 0
        lostSum = 0; lostMax = 0; commonMax = 0f; moving = 0; by.clear()
        lumaSum = 0.0; lumaMin = Float.MAX_VALUE; bucketFrames = 0; frames = 0
        stepBy.clear(); evalBy.clear(); restartBy.clear(); joinBy.clear(); settleBy.clear(); trimmedMax = 0.0; evals = 0; lastEval = null
    }

    fun clear() {
        stepBy.clear(); evalBy.clear(); restartBy.clear(); joinBy.clear(); settleBy.clear(); trimmedMax = 0.0; evals = 0; lastEval = null
        lumaSum = 0.0; lumaMin = Float.MAX_VALUE; bucketFrames = 0; frames = 0
        last = null
        start = Long.MIN_VALUE
        steps = 0; tracked = 0; pointsSum = 0; trackedSum = 0; movedSum = 0; movedMax = 0; scatteredSum = 0; scatteredMax = 0
        lostSum = 0; lostMax = 0; commonMax = 0f; moving = 0; limit = 0; by.clear()
    }

    companion object {
        val CAUSES = listOf("moved", "lost", "common", "few_points", "detector")
        /** 자리 잡힘 보기 결과 */
        val SETTLES = listOf("joined_late", "trimmed", "none")
        /** 이어 재기 결과: 이음, 또는 잇지 않은 까닭 */
        val JOINS = listOf("joined", "short_pre", "repeat", "long", "common", "few_points", "tracked", "reference", "offset")
        /** 판정 전에 멈춘 0.1초 분석의 까닭 */
        val STEP_REASONS = listOf("collecting", "few_features", "too_dark", "unstable_features", "moving", "settling")
        val EVAL_REASONS = listOf("measuring", "confirming", "no_periodic_motion", "incoherent", "irregular", "signal_faded",
            "background_same_rhythm", "no_reference")
        val RESTARTS = listOf("motion", "stale", "lost_at_start", "few_points", "bad_reference", "tune", "too_slow")

        private fun r2(v: Double?): Any = v?.takeIf { it.isFinite() }?.let { Math.round(it * 100) / 100.0 } ?: JSONObject.NULL
        private fun r3(v: Double?): Any = v?.takeIf { it.isFinite() }?.let { Math.round(it * 1000) / 1000.0 } ?: JSONObject.NULL

        /** 주파수(호흡수와 같은 뜻)는 넣지 않는다. 대역 끝에 붙었는지만 낸다 */
        fun evalJson(e: BreathEstimator.EvalStat) = org.json.JSONObject().apply {
            put("reason", e.reason)
            put("valid_points", e.valid)
            put("amp_points", e.ampPts)
            put("ratio_points", e.ratioPts)
            put("amp_max_px", r3(e.ampMaxPx))
            put("amp_median_px", r3(e.ampMedPx))
            put("group", e.group)
            put("group_amp_px", r3(e.groupAmpPx))
            put("peak_ratio", r2(e.peakRatio))
            put("peak_at_edge", e.peakAtEdge ?: JSONObject.NULL)
            put("autocorr", r2(e.autocorr))
            put("explained", r2(e.explained))
            put("excluded", e.excluded)
            put("recent_share", r2(e.recentShare))
            put("back_px", r3(e.backPx))
            put("outside_share", r2(e.outsideShare))
            put("ref_avg", r2(e.refAvg))
            put("still_amp_px", r3(e.stillAmpPx))
        }
    }
}
