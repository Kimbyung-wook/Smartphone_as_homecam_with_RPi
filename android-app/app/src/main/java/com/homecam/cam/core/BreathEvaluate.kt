package com.homecam.cam.core

import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.roundToLong
import kotlin.math.sqrt
import com.homecam.cam.core.BreathEstimator.Config
import com.homecam.cam.core.BreathEstimator.EvalStat
import com.homecam.cam.core.BreathEstimator.Result
import com.homecam.cam.core.BreathEstimator.State
import com.homecam.cam.core.BreathEstimator.Tracks
import com.homecam.cam.core.BreathEstimator.Wave
import com.homecam.cam.core.BreathMath.detrended
import com.homecam.cam.core.BreathMath.rms
import com.homecam.cam.core.BreathEstimator.Companion.BAND
import com.homecam.cam.core.BreathEstimator.Companion.EDGE_PX
import com.homecam.cam.core.BreathEstimator.Companion.ENCLOSE_MIN
import com.homecam.cam.core.BreathEstimator.Companion.MAX_EXCLUDED
import com.homecam.cam.core.BreathEstimator.Companion.MAX_SHOWN
import com.homecam.cam.core.BreathEstimator.Companion.MAX_TRACKS
import com.homecam.cam.core.BreathEstimator.Companion.MIN_EXPLAINED
import com.homecam.cam.core.BreathEstimator.Companion.MIN_GROUP
import com.homecam.cam.core.BreathEstimator.Companion.MIN_POINT_RATIO
import com.homecam.cam.core.BreathEstimator.Companion.NEAR
import com.homecam.cam.core.BreathEstimator.Companion.OUTSIDE_SHARE
import com.homecam.cam.core.BreathEstimator.Companion.PEAK_HALF_HZ
import com.homecam.cam.core.BreathEstimator.Companion.RATE
import com.homecam.cam.core.BreathEstimator.Companion.RECENT_S
import com.homecam.cam.core.BreathEstimator.Companion.REF_LOW_LIMIT
import com.homecam.cam.core.BreathEstimator.Companion.TRACK_DT_MS
import com.homecam.cam.core.BreathEstimator.Companion.TRACK_S
import com.homecam.cam.core.BreathEstimator.Companion.WAVE_S

/** 주기 판정(1초에 한 번): 점 무리를 고르고 주성분으로 주기를 구해, 여러 조건을 모두 통과할 때만 숫자를 낸다. [BreathEstimator]에서 떼어 냈다 */
internal class Evaluator(private val cfg: Config, private val geo: BreathGeom, private val win: SampleWindow) {
    private val w: Int get() = geo.w
    private val h: Int get() = geo.h
    private val nMeas: Int get() = geo.nMeas
    private val samples = win.samples

    /** 판정이 이어진 횟수. 움직임·점 다시 고르기·이어 재기 등에서 [BreathEstimator]도 0으로 되돌린다 */
    var streak = 0
    var streakHz = 0.0

    // 부호 잇기: 앞 평가의 신호(0.1초 격자, 시작 시각)와 점·방향
    private var prevSig: FloatArray? = null
    private var prevT0 = 0.0
    private var prevPts: List<FloatArray> = emptyList()
    private var prevVec: List<FloatArray> = emptyList()

    /** 부호 잇기에 쓰는 앞 평가를 버린다 */
    fun clearSign() {
        prevSig = null
        prevPts = emptyList()
        prevVec = emptyList()
    }

    /** 이번 0.1초 분석에서 판정했으면 그 재료, 아니면 null(진단용) */
    var lastEval: EvalStat? = null

    /** 마지막 평가에서 숨 후보 밖을 보는 점 가운데 숨 주기로 크게 움직인 점의 비율. 진단·시험용 */
    var lastOutsideShare = 0.0
        private set

    /** 마지막 주성분이 설명한 몫(진단용) */
    private var lastExplained: Double? = null

    /** 마지막 평가에서 둘러싸이지 않아 뺀 무리 수. 진단·시험용 */
    var lastExcluded = 0
        private set

    /** 스펙트럼을 계산하는 가장 낮은 주파수. 호흡 대역 아래 끝보다 0.1Hz 낮게 잡아, 대역 끝에서 아래로 더 커지는 흐름을 봉우리로 보지 않는다 */
    private val first = Math.round((cfg.minHz - 0.1) / Spectrum.STEP) * Spectrum.STEP

    // ---- 주기 판정 ----

    fun evaluate(tr: FlowTracker, ts: Long): Result {
        val t0 = samples.first().t
        val n = ((samples.last().t - t0) * RATE).toInt() + 1
        val spec = Spectrum(n, first)
        // 진단 재료(lastEval). 계산한 단계까지만 채운다
        val refAvg = samples.sumOf { it.ref.toDouble() } / samples.size
        var dValid = 0; var dAmp = 0; var dRatio = 0; var dAmpMax: Double? = null; var dAmpMed: Double? = null
        var dGroup = 0; var dGroupAmp: Double? = null; var dRatioPk: Double? = null; var dAc: Double? = null; var dEdge: Boolean? = null
        var dExpl: Double? = null; var dRecent: Double? = null; var dBack: Double? = null; var dOut: Double? = null; var dStill: Double? = null
        var excluded = 0
        fun stat(reason: String) = EvalStat(reason, dValid, dAmp, dRatio, dAmpMax, dAmpMed, dGroup, dGroupAmp, dRatioPk, dAc, dEdge,
            dExpl, excluded, dRecent, dBack, dOut, refAvg, dStill)
        fun no(reason: String): Result { lastEval = stat(reason); return fail(ts, reason) }
        // 공통 흔들림을 믿을 수 있어야 한다. 기준이 된 점 대부분이 그 흔들림과 맞지 않는 때가 잦으면(침대와 방이 따로 움직이는 등) 잴 수 없다
        if (samples.count { it.ref < cfg.refMinShare } > samples.size * REF_LOW_LIMIT) return no("no_reference")
        val np = nMeas
        val sx = arrayOfNulls<FloatArray>(np)
        val sy = arrayOfNulls<FloatArray>(np)
        val hz = DoubleArray(np)
        val score = DoubleArray(np)
        val amps = ArrayList<Double>()
        val nAll = tr.points.size
        val rx = arrayOfNulls<FloatArray>(nAll)
        val ry = arrayOfNulls<FloatArray>(nAll)
        for (i in 0 until nAll) {
            if (samples.count { it.x[i].isNaN() } > samples.size * 0.1) continue
            rx[i] = win.resample(n, t0) { it.x[i] }
            ry[i] = win.resample(n, t0) { it.y[i] }
        }
        for (i in 0 until np) {
            val x = rx[i] ?: continue
            val y = ry[i]!!
            val p = spec.power(x)
            val q = spec.power(y)
            for (k in p.indices) p[k] += q[k]
            val pk = peak(p) ?: continue
            sx[i] = x
            sy[i] = y
            hz[i] = pk.hz
            val amp = sqrt(p[pk.index])
            amps += amp
            if (amp >= cfg.minAmpPx) { score[i] = pk.ratio; dAmp++; if (pk.ratio >= MIN_POINT_RATIO) dRatio++ }
        }
        dValid = amps.size
        if (amps.isNotEmpty()) { amps.sort(); dAmpMax = amps.last(); dAmpMed = amps[amps.size / 2] }
        // 따라가는 모든 점(측정 점 + 둘레 기준 점)의 움직임. 숨 후보가 정지한 점에 둘러싸였는지 볼 때 쓴다
        val ax = arrayOfNulls<FloatArray>(nAll)
        val ay = arrayOfNulls<FloatArray>(nAll)
        for (i in 0 until nAll) {
            if (i < np) { ax[i] = sx[i]; ay[i] = sy[i]; continue }
            ax[i] = rx[i]
            ay[i] = ry[i]
        }
        // 숨 후보는 침대 안의 국소적인 움직임이라 사방이 정지한 점에 둘러싸인다. 방(카메라를 침대에 붙였을 때)은 화면 끝까지 이어져
        // 둘러싸이지 않는다. 둘러싸이지 않은 무리는 그 무리와 이어져 같은 주기로 움직이는 점까지 통째로 빼고 다시 고른다
        val layerPts = ArrayList<Int>()
        var group: List<Int>
        var pc: Pair<FloatArray, DoubleArray>
        var pk: Peak
        var chest: Double
        while (true) {
            group = largestGroup(tr, hz, score)
            lastExcluded = excluded
            dGroup = group.size; dGroupAmp = null; dRatioPk = null; dEdge = null; dExpl = null
            if (group.size < MIN_GROUP) return no("no_periodic_motion")
            pc = principal(group.flatMap { listOf(sx[it]!!, sy[it]!!) }).also { dExpl = lastExplained } ?: return no("incoherent")
            val pw = spec.power(pc.first)
            pk = peak(pw) ?: return no("no_periodic_motion")
            val f = pk.hz
            dRatioPk = pk.ratio
            // 봉우리가 대역 끝 칸이거나 대역 아래(계산 범위)에 더 큰 힘이 있으면, 대역 밖의 숨이나 느린 흐름이 끝 숫자로 붙은 것일 수 있다
            val f0 = first + pk.index * Spectrum.STEP
            dEdge = f0 < cfg.minHz + Spectrum.STEP - 1e-9 || f0 > cfg.maxHz - Spectrum.STEP + 1e-9 ||
                pw.indices.any { first + it * Spectrum.STEP < cfg.minHz - 1e-9 && pw[it] > pw[pk.index] }
            if (dEdge == true) return no("no_periodic_motion")
            chest = group.map { hypot(spec.amplitude(sx[it]!!, f), spec.amplitude(sy[it]!!, f)) }.average()
            dGroupAmp = chest
            val comp = component(tr, group, ax, ay, spec, f, max(0.1, 0.5 * chest)) ?: break
            if (++excluded > MAX_EXCLUDED) { excluded--; lastExcluded = excluded; return no("no_reference") }
            for (i in comp) { if (i < np) score[i] = 0.0; layerPts += i }
        }
        lastExcluded = excluded
        run {
            val inG = group.toHashSet()
            val v = (0 until nAll).filter { ax[it] != null && it !in inG }.map { hypot(spec.amplitude(ax[it]!!, pk.hz), spec.amplitude(ay[it]!!, pk.hz)) }.sorted()
            dStill = if (v.isEmpty()) null else v[v.size / 2]
        }
        val signal = pc.first
        val ac = autocorrelation(signal, pk.hz)
        dAc = ac
        if (pk.ratio < cfg.minRatio || ac < cfg.minAutocorr) return no("irregular")

        // 분석 구간 20초에는 이미 끝난 움직임도 들어 있다. 최근 신호가 약해지면 옛 숫자를 계속 보여 주지 않는다
        val recent = (RECENT_S * RATE).toInt()
        dRecent = rms(detrended(signal.copyOfRange(n - recent, n))) / rms(signal)
        if (dRecent!! < 0.45) return no("signal_faded")

        // 배경(카메라·침대)도 같은 주기로 흔들리면 흔들림이 새어 들어온 것인지 구별할 수 없다
        val back = hypot(spec.amplitude(win.resample(n, t0) { it.gx }, pk.hz), spec.amplitude(win.resample(n, t0) { it.gy }, pk.hz))
        dBack = back
        if (back > max(0.1, 0.5 * chest)) return no("background_same_rhythm")
        // 침대와 따로 노는 면(카메라를 침대에 붙였을 때의 방 등)이 숨과 같은 주기로 움직이면 숫자를 내지 않는다.
        // 그 면을 보는 점: 측정 영역 둘레의 기준 점, 뺀 면의 점, 영역이 없으면 화면 가장자리 띠의 점(숨 후보 무리도 포함).
        // 이 점들 가운데 [OUTSIDE_SHARE] 넘게 숨 주기로 가슴의 절반 넘게 움직이면, 숨 후보가 그 면이거나 그 면의 흔들림이 새어 든 것일 수 있다
        val band = if (cfg.roi != null) emptyList() else (0 until nMeas).filter { i ->
            val p = tr.points[i]
            p.x < w * BAND || p.x > w * (1 - BAND) || p.y < h * BAND || p.y > h * (1 - BAND)
        }
        val outside = ((nMeas until tr.points.size) + layerPts + band).distinct()
            .filter { i -> samples.count { it.x[i].isNaN() } <= samples.size * 0.1 }
        val outThr = max(0.1, 0.5 * chest)
        val outMoving = outside.count { i ->
            hypot(spec.amplitude(win.resample(n, t0) { it.x[i] }, pk.hz), spec.amplitude(win.resample(n, t0) { it.y[i] }, pk.hz)) > outThr
        }
        lastOutsideShare = if (outside.isEmpty()) 0.0 else outMoving.toDouble() / outside.size
        dOut = lastOutsideShare
        if (outMoving >= MIN_GROUP && lastOutsideShare > OUTSIDE_SHARE) return no("background_same_rhythm")

        streak = if (streak > 0 && abs(pk.hz - streakHz) < 0.12) streak + 1 else 1
        streakHz = pk.hz
        val all = group.map { floatArrayOf(tr.points[it].x / w, tr.points[it].y / h) }
        val l = all.minOf { it[0] }
        val u = all.minOf { it[1] }
        val region = floatArrayOf(l, u, all.maxOf { it[0] } - l, all.maxOf { it[1] } - u)
        // 보여 줄 점: 점수가 높은 순으로 최대 MAX_SHOWN개. 방향은 주성분 계수(점마다 x, y)를 0~1 좌표계로 바꾼 것
        val shown = group.indices.sortedByDescending { score[group[it]] }.take(MAX_SHOWN)
        val pts = shown.map { all[it] }
        val coef = pc.second
        var vec = shown.map { floatArrayOf((coef[2 * it] / w).toFloat(), (coef[2 * it + 1] / h).toFloat()) }
        val len = vec.maxOf { hypot(it[0], it[1]) }
        if (len > 0) vec = vec.map { floatArrayOf(it[0] / len, it[1] / len) }
        var sig = signal
        if (sameSignAsBefore(sig, t0, pts, vec) < 0) {
            sig = FloatArray(sig.size) { -sig[it] }
            vec = vec.map { floatArrayOf(-it[0], -it[1]) }
        }
        prevSig = sig
        prevT0 = t0
        prevPts = pts
        prevVec = vec
        lastEval = stat(if (streak < cfg.confirm) "confirming" else "measuring")
        if (streak < cfg.confirm) return Result(ts, State.WARMUP, reason = "confirming", region = region, points = pts)
        val peakAbs = sig.maxOf { abs(it) }
        val k = (WAVE_S * RATE).toInt().coerceAtMost(n)
        val endTs = ((t0 + (n - 1) / RATE) * 1e9).toLong()
        val wave = Wave(endTs, (1000 / RATE).toInt(), FloatArray(k) { if (peakAbs > 0) sig[n - k + it] / peakAbs else 0f })
        // 점수가 높은 앞쪽 점(points의 0번부터)의 실제 움직임
        val tracks = tracks(shown.take(MAX_TRACKS).map { group[it] })
        return Result(ts, State.MEASURING, pk.hz * 60, min(pk.ratio, ac).coerceIn(0.0, 1.0), region = region, points = pts,
            vectors = vec, wave = wave, tracks = tracks)
    }

    /**
     * 주성분의 부호(임의)를 앞 평가와 맞춘다. 1 = 그대로, -1 = 뒤집기, 0 = 비교할 것이 없음.
     * - 앞 신호와 2초 넘게 겹치면 겹친 구간의 내적 부호
     * - 겹치지 않으면(점을 다시 고른 뒤) 가까운 옛 점과 방향의 내적 합 부호
     */
    private fun sameSignAsBefore(sig: FloatArray, t0: Double, pts: List<FloatArray>, vec: List<FloatArray>): Int {
        val ps = prevSig
        if (ps != null) {
            var dot = 0.0
            var cnt = 0
            for (i in sig.indices) {
                val j = ((t0 + i / RATE - prevT0) * RATE).roundToInt()
                if (j in ps.indices) { dot += sig[i] * ps[j]; cnt++ }
            }
            if (cnt >= 2 * RATE && dot != 0.0) return if (dot > 0) 1 else -1
        }
        var dot = 0.0
        for (i in pts.indices) {
            var best = -1
            var bestD = NEAR
            for (j in prevPts.indices) {
                val d = hypot(pts[i][0] - prevPts[j][0], pts[i][1] - prevPts[j][1])
                if (d < bestD) { bestD = d; best = j }
            }
            if (best >= 0) dot += vec[i][0] * prevVec[best][0] + vec[i][1] * prevVec[best][1]
        }
        return if (dot > 0) 1 else if (dot < 0) -1 else 0
    }

    fun fail(ts: Long, reason: String): Result {
        streak = 0
        return Result(ts, State.NO_SIGNAL, reason = reason)
    }

    /**
     * [Tracks]를 만든다. [TRACK_S]초를 [TRACK_DT_MS] 간격으로, 그 시각에 가장 가까운 표본(반 간격 안)의 값을 쓴다.
     * 없거나 놓친 표본은 NaN으로 두고 이어 채우지 않는다. 추세는 값이 있는 표본만으로 맞춘 직선이다
     */
    private fun tracks(ids: List<Int>): Tracks {
        val dt = TRACK_DT_MS / 1000.0
        val m = (TRACK_S / dt).roundToInt() + 1
        val end = samples.last().t
        val near = IntArray(m) { j ->
            val t = end - (m - 1 - j) * dt
            var best = -1
            var bd = dt / 2
            for (k in samples.indices.reversed()) {
                val d = abs(samples[k].t - t)
                if (d < bd) { bd = d; best = k }
                if (samples[k].t < t - dt) break
            }
            best
        }
        fun series(get: (Sample) -> Float, scale: Float): FloatArray {
            val v = FloatArray(m) { j -> if (near[j] < 0) Float.NaN else get(samples[near[j]]) / scale }
            var n = 0; var sx = 0.0; var sy = 0.0; var sxx = 0.0; var sxy = 0.0
            for (j in 0 until m) if (!v[j].isNaN()) { n++; sx += j; sy += v[j]; sxx += j * j; sxy += j * v[j] }
            if (n == 0) return v
            val den = n * sxx - sx * sx
            val b = if (n >= 2 && den != 0.0) (n * sxy - sx * sy) / den else 0.0
            val a = (sy - b * sx) / n
            for (j in 0 until m) if (!v[j].isNaN()) v[j] = (v[j] - (a + b * j)).toFloat()
            return v
        }
        val xy = ids.map { i ->
            val x = series({ it.x[i] }, w.toFloat())
            val y = series({ it.y[i] }, h.toFloat())
            FloatArray(2 * m) { if (it % 2 == 0) x[it / 2] else y[it / 2] }
        }
        return Tracks((end * 1e9).roundToLong(), TRACK_DT_MS, IntArray(ids.size) { it }, xy)
    }

    /**
     * 무리가 정지한 점에 사방이 둘러싸였으면 null, 아니면 무리와 이어진 움직이는 점 전체.
     * - 무리에서 시작해 [f]에서 [thr] px 넘게 움직이는 점을 이웃([reach] 안)으로 이어 덩어리를 만든다(측정 점과 둘레 기준 점 모두)
     * - 덩어리의 상하좌우 바깥 [reach] 폭 띠마다 정지한 점이 [ENCLOSE_MIN]개 이상 있어야 한다.
     *   화면 끝이나 둘레 기준 점 너머(점이 없는 곳)에 닿으면 둘러싸이지 않은 것이다
     * - 덩어리가 화면 가장자리([EDGE_PX] 안)에 닿아도 둘러싸이지 않은 것이다
     */
    private fun component(tr: FlowTracker, group: List<Int>, ax: Array<FloatArray?>, ay: Array<FloatArray?>, spec: Spectrum, f: Double, thr: Double): List<Int>? {
        val valid = ax.indices.filter { ax[it] != null }
        val moving = valid.filter { hypot(spec.amplitude(ax[it]!!, f), spec.amplitude(ay[it]!!, f)) > thr }.toHashSet()
        val rch = reach(cfg, w, h)
        val comp = ArrayList(group)
        val left = moving.toHashSet().apply { removeAll(group.toSet()) }
        var k = 0
        while (k < comp.size) {
            val p = tr.points[comp[k++]]
            val near = left.filter { hypot(tr.points[it].x - p.x, tr.points[it].y - p.y) <= rch }
            left -= near.toSet()
            comp += near
        }
        val x0 = comp.minOf { tr.points[it].x }; val x1 = comp.maxOf { tr.points[it].x }
        val y0 = comp.minOf { tr.points[it].y }; val y1 = comp.maxOf { tr.points[it].y }
        if (x0 < EDGE_PX || y0 < EDGE_PX || x1 > w - EDGE_PX || y1 > h - EDGE_PX) return comp
        val still = valid.filter { it !in moving }.map { tr.points[it] }
        val sides = listOf(
            still.count { it.x in (x0 - rch)..x0 && it.y in y0..y1 },
            still.count { it.x in x1..(x1 + rch) && it.y in y0..y1 },
            still.count { it.y in (y0 - rch)..y0 && it.x in x0..x1 },
            still.count { it.y in y1..(y1 + rch) && it.x in x0..x1 },
        )
        return if (sides.all { it >= ENCLOSE_MIN }) null else comp
    }

    /** 주기가 비슷하고 서로 가까운 점끼리 묶어 가장 점수가 큰 무리를 고른다. */
    private fun largestGroup(tr: FlowTracker, hz: DoubleArray, score: DoubleArray): List<Int> {
        val cand = score.indices.filter { score[it] >= MIN_POINT_RATIO }
        val reach = reach(cfg, w, h)
        val left = cand.toHashSet()
        var best = emptyList<Int>()
        var bestScore = 0.0
        for (seed in cand.sortedByDescending { score[it] }) {
            if (seed !in left) continue
            left -= seed
            val g = arrayListOf(seed)
            var k = 0
            while (k < g.size) {
                val p = tr.points[g[k++]]
                val near = left.filter {
                    abs(hz[it] - hz[seed]) <= 0.07 && hypot(tr.points[it].x - p.x, tr.points[it].y - p.y) <= reach
                }
                left -= near.toSet()
                g += near
            }
            val s = g.sumOf { score[it] }
            if (s > bestScore) { bestScore = s; best = g }
        }
        return best
    }

    /**
     * 여러 신호의 첫 번째 주성분. 서로 반대로 움직이는 점도 상쇄되지 않고 합쳐진다.
     * @return 주성분 신호 s와 신호마다의 계수 c(길이 1). 신호 k ≈ c[k] × s
     */
    private fun principal(ch: List<FloatArray>): Pair<FloatArray, DoubleArray>? {
        lastExplained = null
        val m = ch.size
        val n = ch[0].size
        val total = ch.sumOf { c -> c.sumOf { (it * it).toDouble() } }
        if (total <= 0) return null
        val start = ch.maxBy { c -> c.sumOf { (it * it).toDouble() } }
        var s = start.copyOf()
        val v = DoubleArray(m)
        val coef = DoubleArray(m)
        repeat(30) {
            var norm = 0.0
            for (k in 0 until m) {
                var d = 0.0
                for (i in 0 until n) d += ch[k][i] * s[i]
                v[k] = d
                norm += d * d
            }
            norm = sqrt(norm)
            if (norm <= 0) return null
            val o = FloatArray(n)
            for (k in 0 until m) {
                coef[k] = v[k] / norm
                val c = coef[k].toFloat()
                for (i in 0 until n) o[i] += c * ch[k][i]
            }
            s = o
        }
        val explained = s.sumOf { (it * it).toDouble() } / total
        lastExplained = explained
        return if (explained >= MIN_EXPLAINED) s to coef else null
    }

    private class Peak(val index: Int, val hz: Double, val ratio: Double)

    /** 호흡 대역의 봉우리. ratio는 0.2~3Hz 전체 중 봉우리와 그 2배 주파수가 차지하는 비율 */
    private fun peak(p: DoubleArray): Peak? {
        var k = -1
        for (i in 1 until p.size - 1) {
            val f = first + i * Spectrum.STEP
            if (f < cfg.minHz - 1e-9 || f > cfg.maxHz + 1e-9) continue
            if (p[i] >= p[i - 1] && p[i] >= p[i + 1] && (k < 0 || p[i] > p[k])) k = i
        }
        if (k < 0) return null
        var total = 0.0
        var part = 0.0
        val f0 = first + k * Spectrum.STEP
        for (i in p.indices) {
            val f = first + i * Spectrum.STEP
            total += p[i]
            if (abs(f - f0) <= PEAK_HALF_HZ || abs(f - 2 * f0) <= PEAK_HALF_HZ) part += p[i]
        }
        if (total <= 0) return null
        val d = p[k - 1] - 2 * p[k] + p[k + 1]
        val off = if (d < 0) 0.5 * (p[k - 1] - p[k + 1]) / d else 0.0
        return Peak(k, f0 + off.coerceIn(-0.5, 0.5) * Spectrum.STEP, part / total)
    }

    private fun autocorrelation(s: FloatArray, hz: Double): Double {
        var best = -1.0
        val c = RATE / hz
        for (lag in max(1, (c * 0.88).toInt())..min(s.size / 2, (c * 1.12).toInt() + 1)) {
            var ab = 0.0
            var aa = 0.0
            var bb = 0.0
            for (i in 0 until s.size - lag) {
                ab += s[i] * s[i + lag]
                aa += s[i] * s[i]
                bb += s[i + lag] * s[i + lag]
            }
            if (aa > 0 && bb > 0) best = max(best, ab / sqrt(aa * bb))
        }
        return best
    }
}
