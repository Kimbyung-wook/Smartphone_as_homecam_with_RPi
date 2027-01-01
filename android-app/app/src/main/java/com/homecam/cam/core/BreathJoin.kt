package com.homecam.cam.core

import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt
import com.homecam.cam.core.BreathEstimator.Config
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_FAR_PX
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_FAR_SHARE
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_MAX_S
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_MIN_POST
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_MIN_PRE_S
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_OFFSET_PX
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_POST_S
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_SETTLE_S
import com.homecam.cam.core.BreathEstimator.Companion.JOIN_TRACKED
import com.homecam.cam.core.BreathEstimator.Companion.MIN_POINTS
import com.homecam.cam.core.BreathEstimator.Companion.RATE
import com.homecam.cam.core.BreathEstimator.Companion.REF_LOW_LIMIT
import com.homecam.cam.core.BreathEstimator.Companion.TRIM_AMP_K
import com.homecam.cam.core.BreathEstimator.Companion.TRIM_PX
import com.homecam.cam.core.BreathEstimator.Companion.TRIM_WATCH_S

/** 이어 재기 중인 움직임. [startT] 처음 움직인 때, [tracked] 움직이기 직전 따라가던 측정 점 수 */
internal class Gap(val startT: Double, val tracked: Int, val preX: FloatArray, val preY: FloatArray) {
    /** 점마다 움직이기 전 자리에서 가장 멀리 벗어난 거리(px). 이것이 [Config.movePx]를 넘은 점이 움직인 점이다 */
    val maxDev = FloatArray(preX.size)
    /** 움직임 판정에 쓰는 앞 두 단계(표본 구간에는 넣지 않음) */
    var last: Sample? = null
    var last2: Sample? = null
    /** 움직임이 그친 뒤 [JOIN_SETTLE_S]가 지난 표본(이으면 구간에 넣음) */
    val post = ArrayList<Sample>()
    /** 자리 잡힘 보기: 다음에 잇기를 볼 때와, 앞에 본 움직인 점 어긋남의 가운데값(px) */
    var nextCheckT = Double.NEGATIVE_INFINITY
    var offMed = Float.NaN
    fun push(s: Sample) {
        last2 = last; last = s
        for (i in preX.indices) {
            if (s.x[i].isNaN() || preX[i].isNaN()) continue
            val d = hypot(s.x[i] - preX[i], s.y[i] - preY[i])
            if (d > maxDev[i]) maxDev[i] = d
        }
    }
}

/** 이어 재기([Config.join])와 자리 잡힘 보기([Config.settle]). [BreathEstimator]에서 떼어 냈다 */
internal class JoinControl(private val cfg: Config, private val geo: BreathGeom, private val win: SampleWindow) {
    private val nMeas: Int get() = geo.nMeas
    private val samples = win.samples
    private val gaps = win.gaps
    private fun span(t: Double) = win.span(t)
    private fun okMeas(tr: FlowTracker) = tr.okCount(nMeas)

    var gap: Gap? = null
    /** 이은 뒤 점마다 빼는 자리 차이(px, 점 번호 순 x·y). 점을 다시 고르면 버린다 */
    private var joinOffX: FloatArray? = null
    private var joinOffY: FloatArray? = null
    /** 마지막으로 이은 움직임의 시작과, 이은 뒤 첫 표본 시각 */
    private var joinGapStartT = Double.NEGATIVE_INFINITY
    var joinPostT = Double.NEGATIVE_INFINITY
        private set
    var joinRefined = true
        private set
    /** 자리 잡힘 보기: 움직임으로 새로 모으기 시작한 때부터 이때까지 앞부분 버리기를 본다. 이번에 버렸는지 */
    private var trimUntilT = Double.NEGATIVE_INFINITY
    private var trimmedNow = false
    private var trimCheckT = Double.NEGATIVE_INFINITY
    /** 이번 0.1초 분석의 자리 잡힘 결과(`joined_late`·`trimmed`·`none`, IFC-05 `breath_diag.settle_by`)와 버린 길이(초) */
    var lastSettle: String? = null
    var lastTrimmedS = 0.0

    fun clearJoin() {
        gap = null
        joinOffX = null
        joinOffY = null
        gaps.clear()
        trimUntilT = Double.NEGATIVE_INFINITY
        joinGapStartT = Double.NEGATIVE_INFINITY
        joinPostT = Double.NEGATIVE_INFINITY
        joinRefined = true
    }

    /** 이은 뒤 점마다 자리 차이를 뺀 표본 */
    fun shifted(s: Sample): Sample {
        val ox = joinOffX ?: return s
        val oy = joinOffY!!
        return Sample(s.t, FloatArray(s.x.size) { s.x[it] - ox[it] }, FloatArray(s.y.size) { s.y[it] - oy[it] }, s.gx, s.gy, s.ref)
    }

    /** 움직임이 시작될 때 이어 재기를 해 볼지. 해 보면 null, 아니면 그 까닭 */
    fun joinStart(cause: String, t: Double): String? = when {
        cause != "moved" && cause != "detector" -> cause
        // 앞부분이 짧으면 잇기보다 새로 모으는 편이 낫다
        span(t) < JOIN_MIN_PRE_S -> "short_pre"
        // 빈 구간은 측정 구간에 [Config.joinMaxGaps]개까지(토닥임처럼 되풀이되는 움직임을 이어 붙이지 않음)
        gaps.size >= cfg.joinMaxGaps -> "repeat"
        else -> null
    }

    /** 이어 재기를 기다리는 중 또 움직였을 때 그만둘지. 계속 기다리면 null */
    fun joinBreak(cause: String, t: Double, g: Gap): String? = when {
        cause != "moved" && cause != "detector" -> cause
        t - g.startT > JOIN_MAX_S -> "long"
        else -> null
    }

    /**
     * 움직임이 그치고 [Config.calmS]가 지났을 때 앞 표본에 이을지 본다. 이으면 "joined", 아니면 그 까닭.
     * 같은 기준 영상에서 같은 점을 다시 찾았고(따라가는 점), 공통 흔들림과 맞으며(기준), 점이 움직이기 전 자리로 돌아왔어야 한다(자리)
     */
    fun join(tr: FlowTracker, g: Gap, post: List<Sample> = g.post): String {
        if (okMeas(tr) < g.tracked * JOIN_TRACKED) return "tracked"
        if (post.size < JOIN_MIN_POST) return "tracked"
        if (post.count { it.ref < cfg.refMinShare } > post.size * REF_LOW_LIMIT) return "reference"
        val n = tr.points.size
        val pre = samples.filter { g.startT - it.t <= levelS() }
        val ox = FloatArray(n); val oy = FloatArray(n)
        val far = ArrayList<Float>()
        for (i in 0 until n) {
            val a = level(pre) { it.x[i] }; val b = level(post) { it.x[i] }
            val c = level(pre) { it.y[i] }; val d = level(post) { it.y[i] }
            if (a.isNaN() || b.isNaN() || c.isNaN() || d.isNaN()) { ox[i] = Float.NaN; oy[i] = Float.NaN; continue }
            ox[i] = b - a; oy[i] = d - c
            if (i < nMeas) far += hypot(ox[i], oy[i])
        }
        if (far.size < MIN_POINTS) return "tracked"
        far.sort()
        g.offMed = far[far.size / 2]
        if (far[far.size / 2] > JOIN_OFFSET_PX || far.count { it > JOIN_FAR_PX } > far.size * JOIN_FAR_SHARE) return "offset"
        // 움직인 점(움직이는 동안 movePx 넘게 벗어난 점)만 따로 본다. 가만히 있던 침구 점이 많으면 위의 가운데값으로는 몸이 옮겨 간 것을 놓친다
        val mv = (0 until nMeas).filter { g.maxDev[it] > cfg.movePx && !ox[it].isNaN() }.map { hypot(ox[it], oy[it]) }.sorted()
        g.offMed = if (mv.isEmpty()) far[far.size / 2] else maxOf(far[far.size / 2], mv[mv.size / 2])
        if (mv.isNotEmpty() && (mv[mv.size / 2] > JOIN_OFFSET_PX || mv.count { it > JOIN_FAR_PX } > mv.size * JOIN_FAR_SHARE)) return "offset"
        joinOffX = FloatArray(n) { (joinOffX?.get(it) ?: 0f) + ox[it] }
        joinOffY = FloatArray(n) { (joinOffY?.get(it) ?: 0f) + oy[it] }
        gaps.addLast(doubleArrayOf(samples.last().t, post.first().t))
        for (p in post) samples.addLast(Sample(p.t, FloatArray(n) { p.x[it] - ox[it] }, FloatArray(n) { p.y[it] - oy[it] }, p.gx, p.gy, p.ref))
        joinGapStartT = g.startT
        joinPostT = post.first().t
        joinRefined = false
        // 판정 연속 횟수와 다음 판정 시각은 부른 쪽이 되돌린다([BreathEstimator])
        return "joined"
    }

    /**
     * 이은 뒤 [JOIN_POST_S]가 지나면 자리 차이를 다시 구한다. 이을 때는 움직인 뒤 표본이 1.5초뿐이라 숨의 한 순간에 치우칠 수 있다.
     * 움직이기 전 [levelS]초와 이은 뒤 모은 표본의 가운데값을 맞춰, 이은 뒤 표본과 앞으로의 표본에서 그 차이를 더 뺀다
     */
    fun refineJoin() {
        joinRefined = true
        val ox = joinOffX ?: return
        val oy = joinOffY!!
        val pre = samples.filter { it.t <= joinGapStartT && joinGapStartT - it.t <= levelS() }
        val post = samples.filter { it.t >= joinPostT }
        if (pre.isEmpty() || post.isEmpty()) return
        for (i in ox.indices) {
            val dx = level(post) { it.x[i] } - level(pre) { it.x[i] }
            val dy = level(post) { it.y[i] } - level(pre) { it.y[i] }
            if (dx.isNaN() || dy.isNaN()) continue
            ox[i] += dx; oy[i] += dy
            for (p in post) { p.x[i] -= dx; p.y[i] -= dy }
        }
    }

    fun watchTrim(t: Double) {
        if (!cfg.settle) return
        trimUntilT = t + TRIM_WATCH_S
        trimmedNow = false
        trimCheckT = Double.NEGATIVE_INFINITY
    }

    /**
     * 자리 잡힘 보기(새로 모을 때): 점마다 가장 느린 숨 한 번 길이([levelS], 기본 5초)의 이동 평균 자리를 최근 같은 길이의 평균 자리와 견준다.
     * 이동 평균에서는 찾는 범위의 숨이 거의 지워지고(남아도 진폭의 약 0.2배), 천천히 자리 잡는 이불의 어긋남은 남는다.
     * 차이의 가운데값이 문턱(최소 [TRIM_PX]px, 숨 진폭 추정의 [TRIM_AMP_K]배)을 넘는 가장 늦은 때까지의 표본을 버린다.
     * 움직임으로 새로 모으기 시작한 뒤 [TRIM_WATCH_S]초 안의 표본만 버린다(느린 흔들림이 이어지는 장면에서 계속 버리지 않게). 1초마다 본다
     * @return 버렸으면 true(부른 쪽이 판정 연속 횟수를 되돌린다)
     */
    fun trimSettling(t: Double): Boolean {
        if (trimUntilT == Double.NEGATIVE_INFINITY || samples.isEmpty()) return false
        val len = levelS()
        // 살피는 길이가 지나고 그 끝을 견줄 평균까지 찼으면 끝낸다
        if (t >= trimUntilT + len) {
            if (!trimmedNow) lastSettle = "none"
            trimUntilT = Double.NEGATIVE_INFINITY
            return false
        }
        if (t < trimCheckT) return false
        trimCheckT = t + 1.0 - 0.01
        val f = samples.first().t
        if (f >= trimUntilT || t - f < len + 1.0) return false
        val n = nMeas
        val ss = samples.toList()
        fun mean(i: Int, a: Double, b: Double, y: Boolean): Float {
            var sum = 0.0; var c = 0
            for (q in ss) { if (q.t < a || q.t > b) continue; val v = if (y) q.y[i] else q.x[i]; if (!v.isNaN()) { sum += v; c++ } }
            return if (c * 2 < (b - a) * RATE) Float.NaN else (sum / c).toFloat()
        }
        val lx = FloatArray(n) { mean(it, t - len, t, false) }
        val ly = FloatArray(n) { mean(it, t - len, t, true) }
        // 숨 진폭 추정: 최근 평균에서 벗어난 정도의 제곱평균 × √2
        val amp = ArrayList<Float>()
        for (i in 0 until n) {
            if (lx[i].isNaN()) continue
            var sq = 0.0; var c = 0
            for (q in ss) { if (q.t < t - len || q.x[i].isNaN()) continue; val dx = q.x[i] - lx[i]; val dy = q.y[i] - ly[i]; sq += dx * dx + dy * dy; c++ }
            if (c > 0) amp += (sqrt(2 * sq / c)).toFloat()
        }
        if (amp.size < MIN_POINTS) return false
        amp.sort()
        val thr = max(TRIM_PX, TRIM_AMP_K * amp[amp.size / 2])
        var cut = Double.NEGATIVE_INFINITY
        var c = f + len / 2
        while (c < trimUntilT && c + len / 2 <= t - len / 2) {
            val d = ArrayList<Float>(n)
            for (i in 0 until n) {
                if (lx[i].isNaN()) continue
                val mx = mean(i, c - len / 2, c + len / 2, false); if (mx.isNaN()) continue
                val my = mean(i, c - len / 2, c + len / 2, true)
                d += hypot(mx - lx[i], my - ly[i])
            }
            if (d.size >= MIN_POINTS) { d.sort(); if (d[d.size / 2] > thr) cut = c + len / 2 }
            c += 0.5
        }
        if (cut == Double.NEGATIVE_INFINITY) return false
        val until = min(cut, trimUntilT)
        while (samples.size > 1 && samples.first().t < until) samples.removeFirst()
        while (gaps.isNotEmpty() && gaps.first()[0] < samples.first().t) gaps.removeFirst()
        lastSettle = "trimmed"
        lastTrimmedS = samples.first().t - f
        trimmedNow = true
        return true
    }

    /** 자리를 견줄 길이(초): 가장 느린 숨 한 번(최소 2초) */
    fun levelS() = max(2.0, 1.0 / cfg.minHz)
}
