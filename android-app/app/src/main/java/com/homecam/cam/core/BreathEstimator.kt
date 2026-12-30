package com.homecam.cam.core

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * 영상으로 호흡수를 추정한다. **참고용이며 의료기기도 무호흡 경보기도 아니다.**
 * 규칙적으로 움직이는 것이 호흡인지 다른 것(선풍기 바람, 가벼운 토닥임, 모빌)인지는 영상만으로 확실히 가릴 수 없다.
 *
 * 1. 약 0.1초 동안 들어온 프레임을 평균 낸다. 잡음이 줄고, 빠른 진동이 느린 호흡처럼 보이는 것(에일리어싱)을 막는다.
 * 2. 화면 전체(또는 [Config.roi])에 특징점을 고르게 뿌리고 [FlowTracker]로 따라간다.
 * 3. 점 대부분이 함께 움직인 만큼(카메라·침대 흔들림)을 뺀다.
 * 4. 남은 움직임이 호흡 대역에서 주기적이고, 주기가 같고, 서로 가까운 점 무리를 자동으로 고른다.
 * 5. 고른 점들을 PCA로 합쳐 주기를 구하고, 여러 조건을 모두 통과할 때만 숫자를 낸다.
 *
 * 확실하지 않으면 숫자를 내지 않는다. [State.NO_SIGNAL]은 "호흡이 없다"가 아니라 "잴 수 없다"는 뜻이다.
 * 한 스레드에서만 부른다.
 */
class BreathEstimator(private val cfg: Config = Config()) {
    class Config(
        /** 찾을 범위 [왼쪽, 위, 너비, 높이](0~1). null이면 화면 전체 */
        val roi: FloatArray? = null,
        val maxPoints: Int = 300,
        val minHz: Double = 0.3,
        val maxHz: Double = 1.5,
        /** 0.1초 사이 이보다 많이 움직인 점을 뒤척임으로 본다(px) */
        val movePx: Float = 1.5f,
        /**
         * 놓친 점과 움직인 점을 나눠 판정한다(기본 켬, 사용자 승인 2026-12-30). false는 옛 규칙(움직인 점 + 놓친 점을 함께 셈)으로 시험에서만 쓴다.
         * S21U 실기에서 어두운 방을 가만히 두어도 MOVING이 끝나지 않아 바꿨다
         * - 움직인 점만 [movePx] 문턱 수와 견준다. 놓친 점으로는 MOVING을 만들지 않는다
         *   (어두운 방의 잡음에서는 가만히 있어도 0.1초마다 점의 25% 넘게 놓쳤다 다시 찾는다. 뒤척임은 움직인 점으로 잡힌다)
         * - 점을 다시 고른 직후 첫 비교에서 놓친 점은 나쁜 점으로 보고 뺀다. 기준 영상이 낡았는지는 살아남은 점 수와 견준다
         * - 점이 흔들려 기준 영상을 측정 구간을 채우기 전에 두 번 넘게 다시 잡으면 NO_SIGNAL
         * - 점을 고른 뒤 한 번도 따라가지 못하고 점이 모자라면 MOVING이 아니라 NO_SIGNAL
         *   (평균 휘도가 [DARK_LUMA] 미만이면 `too_dark`, 아니면 `unstable_features`)
         */
        val separateLost: Boolean = true,
    )

    enum class State { WARMUP, MEASURING, MOVING, NO_SIGNAL }

    /**
     * @property bpm 분당 호흡수 추정값. [State.MEASURING]일 때만 있다
     * @property confidence 0~1. 신호의 주기가 얼마나 뚜렷한지이며, 호흡이 맞을 확률이 아니다
     * @property reason 숫자를 내지 않는 까닭
     * @property region 자동으로 고른 영역 [왼쪽, 위, 너비, 높이](0~1). 화면에 보여 사람이 가슴·배가 맞는지 확인하게 한다
     * @property points 자동으로 고른 특징점 [x, y](0~1). 점수가 높은 순으로 최대 [MAX_SHOWN]개
     * @property vectors [points]와 같은 순서의 [dx, dy](0~1 좌표계). 고른 점이 함께 오르내리는 방향과 상대 크기(가장 큰 점이 길이 1).
     *   점의 순간 위치 변화 ≈ vectors × [Wave.v]. [State.MEASURING]일 때만 있다
     * @property wave 최근 [WAVE_S]초 신호. [State.MEASURING]일 때만 있다
     */
    class Result(
        val tsNs: Long,
        val state: State,
        val bpm: Double? = null,
        val confidence: Double = 0.0,
        val reason: String? = null,
        val region: FloatArray? = null,
        val points: List<FloatArray> = emptyList(),
        val vectors: List<FloatArray> = emptyList(),
        val wave: Wave? = null,
        /**
         * [State.WARMUP]·`collecting`일 때만: 이대로 가만히 있으면 측정 구간([MIN_WINDOW_S])이 찰 때까지 남은 초(0~15).
         * 모아 둔 첫 표본의 시각으로 센다. 점을 막 다시 골라 표본이 없으면 15. 그 밖에는 null
         */
        val warmupLeftS: Double? = null,
    ) {
        /** 같은 내용에 시각만 바꾼다(평가 사이 0.1초마다 앞 결과를 이어 낼 때) */
        fun at(ts: Long) = Result(ts, state, bpm, confidence, reason, region, points, vectors, wave, warmupLeftS)
    }

    /**
     * 고른 점들의 첫 주성분 신호. 0.1초 간격 표본이고, 분석 구간(최대 20초) 전체 신호의 최대 진폭으로 나눠 -1~1이다.
     * 부호는 앞 평가와 이어지게 맞춘다(들숨·날숨 방향은 영상만으로 정할 수 없다).
     * @property endTsNs 마지막 표본의 시각(입력 프레임과 같은 시계)
     */
    class Wave(val endTsNs: Long, val dtMs: Int, val v: FloatArray)

    /** 한 시점의 추적 결과. x, y는 공통 움직임을 뺀 값이고 놓친 점은 NaN */
    private class Sample(val t: Double, val x: FloatArray, val y: FloatArray, val gx: Float, val gy: Float)

    var last = Result(0, State.WARMUP, reason = "collecting")
        private set

    /**
     * 0.1초 분석 한 번의 움직임 판정 재료(진단용, IFC-05 `breath_diag`). 추적하지 않은 단계(점 고르기, 점 부족)는 null
     * @property points 추적 중인 점 수(놓친 점 포함), [tracked] 이번에 따라간 점 수
     * @property moved 0.1초 사이 [Config.movePx]보다 많이 움직인 점, [lost] 0.1초 사이 새로 놓친 점
     * @property commonPx 0.1초 사이 공통 이동(px)
     * @property limit moved가 이 값 이상이면 움직임(옛 규칙은 moved + lost)
     * @property cause MOVING을 새로 일으킨 까닭(moved, common, few_points, detector. 옛 규칙은 lost도). 아니면 null
     */
    class MotionStat(val points: Int, val tracked: Int, val moved: Int, val lost: Int, val commonPx: Float, val limit: Int, val cause: String?)

    var lastMotion: MotionStat? = null
        private set
    /** 마지막 0.1초 묶음의 평균 휘도(0~255)와 묶은 프레임 수(진단용) */
    var lastLuma = 0f
        private set
    var lastBucketFrames = 0
        private set
    /** 점을 다시 고른 직후 첫 비교에서 살아남은 점 수(기준 영상이 낡았는지 볼 때 씀) */
    private var survivors = 0
    /** 측정 구간을 채우지 못하고 점이 낡아 다시 고른 횟수(이어서) */
    private var staleRefreshes = 0
    /** 이번 0.1초 구간에 바깥(기존 움직임 감지)이 움직임이라고 본 프레임이 있었는지 */
    private var bucketMotion = false

    private var sum = IntArray(0)
    private var w = 0
    private var h = 0
    private var bucketN = 0
    private var bucketStart = 0L
    private var bucketTs = 0L
    private var prevTs = 0L

    private var tracker: FlowTracker? = null
    private var refT = 0.0
    private val samples = ArrayDeque<Sample>()
    private var moving = false
    private var lastMoveT = 0.0
    private var nextEvalT = 0.0
    private var streak = 0
    private var streakHz = 0.0

    // 부호 잇기: 앞 평가의 신호(0.1초 격자, 시작 시각)와 점·방향
    private var prevSig: FloatArray? = null
    private var prevT0 = 0.0
    private var prevPts: List<FloatArray> = emptyList()
    private var prevVec: List<FloatArray> = emptyList()

    fun reset() {
        bucketN = 0
        tracker = null
        samples.clear()
        moving = false
        streak = 0
        staleRefreshes = 0
        nextEvalT = 0.0
        // 옛 측정값을 남기지 않는다
        last = Result(last.tsNs, State.WARMUP, reason = "collecting")
        prevSig = null
        prevPts = emptyList()
        prevVec = emptyList()
    }

    /**
     * 프레임 하나를 넣는다. 모든 프레임을 넣어야 진동을 거를 수 있다(미리 솎아내지 않는다).
     * @param externalMotion 이 프레임에서 바깥(공기계의 기존 움직임 감지)이 움직임이라고 봤는지. 그 구간은 MOVING으로 멈춘다
     * @return 새 결과가 나왔으면 그 결과, 아니면 null
     */
    fun addFrame(y: ByteArray, width: Int, height: Int, rowStride: Int, pixelStride: Int, tsNs: Long, externalMotion: Boolean = false): Result? {
        if (width != w || height != h) {
            reset()
            w = width
            h = height
            sum = IntArray(w * h)
        } else if (prevTs != 0L && (tsNs <= prevTs || tsNs - prevTs > GAP_NS)) {
            // 프레임이 끊기면 앞뒤를 이어 붙이지 않는다
            reset()
        }
        prevTs = tsNs
        var out: Result? = null
        if (bucketN > 0 && tsNs - bucketStart >= BUCKET_NS) out = finishBucket()
        if (bucketN == 0) {
            bucketStart = tsNs
            bucketTs = 0
            sum.fill(0)
            bucketMotion = false
        }
        if (externalMotion) bucketMotion = true
        for (r in 0 until h) {
            var i = r * rowStride
            val o = r * w
            for (c in 0 until w) {
                sum[o + c] += y[i].toInt() and 0xFF
                i += pixelStride
            }
        }
        bucketTs += tsNs - bucketStart
        bucketN++
        return out
    }

    private fun finishBucket(): Result {
        val img = GrayImage(w, h)
        val k = 1f / bucketN
        var ls = 0.0
        for (i in 0 until w * h) { img.px[i] = sum[i] * k; if (i and 15 == 0) ls += img.px[i] }
        lastLuma = (ls / ((w * h + 15) / 16)).toFloat()
        lastBucketFrames = bucketN
        val ts = bucketStart + bucketTs / bucketN
        bucketN = 0
        lastMotion = null
        return step(Pyramid.build(img), ts, bucketMotion).also { last = it }
    }

    private fun step(pyr: Pyramid, ts: Long, external: Boolean = false): Result {
        val t = ts / 1e9
        val tr = tracker
        if (tr == null) {
            refresh(pyr, t)
            return waiting(ts)
        }
        if (tr.points.size < MIN_POINTS) {
            if (t - refT >= 2) refresh(pyr, t)
            return waiting(ts)
        }
        val wasOk = tr.ok.copyOf()
        val prev = samples.lastOrNull()
        val firstStep = samples.isEmpty()
        tr.track(pyr)
        val s = removeCommonMotion(tr, t)
        if (s == null && cfg.separateLost && firstStep) {
            // 고른 점을 처음부터 따라가지 못함(어둡거나 무늬가 약함). 움직임이 아니라 잴 수 없음
            lastMotion = MotionStat(tr.points.size, tr.ok.count { it }, 0, wasOk.count { it } - tr.ok.count { it }, 0f, 0, null)
            if (t - refT >= 2) refresh(pyr, t)
            streak = 0
            return unstable(ts)
        }
        val cause = if (s == null) {
            lastMotion = MotionStat(tr.points.size, tr.ok.count { it }, 0, 0, 0f, 0, "few_points")
            "few_points"
        } else {
            moved(s, prev, wasOk, tr, firstStep) ?: if (external) "detector" else null
        }
        if (cause != null && lastMotion?.cause == null) lastMotion = lastMotion?.let { MotionStat(it.points, it.tracked, it.moved, it.lost, it.commonPx, it.limit, cause) }
        if (cause != null) {
            moving = true
            lastMoveT = t
            streak = 0
            refresh(pyr, t)
            return Result(ts, State.MOVING, reason = "moving")
        }
        samples.addLast(s!!) // cause가 null이면 s도 null이 아니다
        if (firstStep) survivors = tr.ok.count { it }
        while (samples.size > 1 && t - samples.first().t > WINDOW_S) samples.removeFirst()

        if (moving) {
            if (t - lastMoveT < CALM_S) {
                if (t - refT >= 0.5) refresh(pyr, t)
                return Result(ts, State.MOVING, reason = "moving")
            }
            moving = false
            refresh(pyr, t)
            return waiting(ts)
        }
        if (tr.ok.count { it } < (if (cfg.separateLost) survivors else tr.points.size) * 0.6) {
            // 조명이 바뀌는 등으로 기준 영상이 낡았다
            val filled = t - samples.first().t >= MIN_WINDOW_S
            refresh(pyr, t)
            if (cfg.separateLost) {
                staleRefreshes = if (filled) 0 else staleRefreshes + 1
                if (staleRefreshes >= 2) return unstable(ts)
            }
            return waiting(ts)
        }
        if (cfg.separateLost && staleRefreshes >= 2 && t - samples.first().t < MIN_WINDOW_S) return unstable(ts)
        if (t - samples.first().t >= MIN_WINDOW_S) staleRefreshes = 0
        if (t - samples.first().t < MIN_WINDOW_S) return waiting(ts, t)
        if (t < nextEvalT) return last.at(ts)
        nextEvalT = t + 1.0 - 0.01
        return evaluate(tr, ts)
    }

    /** 점을 믿고 따라갈 수 없음([Config.separateLost]). 어두우면 too_dark */
    private fun unstable(ts: Long): Result {
        streak = 0
        return Result(ts, State.NO_SIGNAL, reason = if (lastLuma < DARK_LUMA) "too_dark" else "unstable_features")
    }

    /** @param t 지금 시각(초). 모아 둔 표본이 있으면 남은 준비 시간을 셀 때 쓴다 */
    private fun waiting(ts: Long, t: Double? = null): Result {
        val few = (tracker?.points?.size ?: 0) < MIN_POINTS
        if (few) return Result(ts, State.NO_SIGNAL, reason = "few_features")
        val first = samples.firstOrNull()?.t
        val left = if (first == null || t == null) MIN_WINDOW_S else (MIN_WINDOW_S - (t - first)).coerceIn(0.0, MIN_WINDOW_S)
        return Result(ts, State.WARMUP, reason = "collecting", warmupLeftS = left)
    }

    /** 지금 영상을 새 기준으로 삼고 특징점을 다시 고른다. 모아 둔 신호는 버린다. */
    private fun refresh(pyr: Pyramid, t: Double) {
        val r = cfg.roi
        val area = if (r == null) PxRect(0, 0, w, h)
        else PxRect((r[0] * w).toInt(), (r[1] * h).toInt(), ((r[0] + r[2]) * w).toInt(), ((r[1] + r[3]) * h).toInt())
        tracker = FlowTracker(pyr, Corners.detect(pyr.levels[0], area, cfg.maxPoints))
        refT = t
        samples.clear()
        streak = 0
        nextEvalT = 0.0
    }

    /**
     * 점 대부분이 함께 한 이동·회전·확대를 구해 뺀다. 따로 움직이는 점은 가중치를 낮춘다(IRLS).
     * 가슴이 화면 대부분을 차지하면 호흡까지 빠지지만, 그때는 신호가 사라져 측정 불가가 된다.
     */
    private fun removeCommonMotion(tr: FlowTracker, t: Double): Sample? {
        val idx = tr.ok.indices.filter { tr.ok[it] }
        if (idx.size < MIN_POINTS) return null
        var tx = median(idx.map { tr.dx[it] })
        var ty = median(idx.map { tr.dy[it] })
        var a = 0f
        var b = 0f
        val cx = w / 2f
        val cy = h / 2f
        repeat(6) {
            val res = idx.map { i ->
                val x = tr.points[i].x - cx
                val y = tr.points[i].y - cy
                hypot(tr.dx[i] - (a * x - b * y + tx), tr.dy[i] - (b * x + a * y + ty))
            }
            val c = max(0.05f, 4f * median(res))
            var sw = 0.0; var sx = 0.0; var sy = 0.0; var su = 0.0; var sv = 0.0
            val wt = FloatArray(idx.size) { k -> val q = res[k] / c; if (q >= 1f) 0f else (1 - q * q) * (1 - q * q) }
            idx.forEachIndexed { k, i ->
                sw += wt[k]
                sx += wt[k] * (tr.points[i].x - cx)
                sy += wt[k] * (tr.points[i].y - cy)
                su += wt[k] * tr.dx[i]
                sv += wt[k] * tr.dy[i]
            }
            if (sw < 3) return@repeat
            val mx = sx / sw; val my = sy / sw; val mu = su / sw; val mv = sv / sw
            var den = 0.0; var na = 0.0; var nb = 0.0
            idx.forEachIndexed { k, i ->
                val x = tr.points[i].x - cx - mx
                val y = tr.points[i].y - cy - my
                val u = tr.dx[i] - mu
                val v = tr.dy[i] - mv
                den += wt[k] * (x * x + y * y)
                na += wt[k] * (x * u + y * v)
                nb += wt[k] * (x * v - y * u)
            }
            if (den > 1) { a = (na / den).toFloat(); b = (nb / den).toFloat() }
            tx = (mu - (a * mx - b * my)).toFloat()
            ty = (mv - (b * mx + a * my)).toFloat()
        }
        val n = tr.points.size
        val rx = FloatArray(n) { Float.NaN }
        val ry = FloatArray(n) { Float.NaN }
        for (i in idx) {
            val x = tr.points[i].x - cx
            val y = tr.points[i].y - cy
            rx[i] = tr.dx[i] - (a * x - b * y + tx)
            ry[i] = tr.dy[i] - (b * x + a * y + ty)
        }
        return Sample(t, rx, ry, tx, ty)
    }

    /** 뒤척임·큰 흔들림이면 그 까닭(common, lost, moved), 아니면 null. 판정 재료는 [lastMotion]에 남긴다 */
    private fun moved(s: Sample, prev: Sample?, wasOk: BooleanArray, tr: FlowTracker, firstStep: Boolean): String? {
        var mv = 0
        var lost = 0
        for (i in s.x.indices) {
            if (!tr.ok[i]) { if (wasOk[i]) lost++; continue }
            val px = prev?.x?.get(i) ?: 0f
            val py = prev?.y?.get(i) ?: 0f
            if (px.isNaN()) continue
            if (hypot(s.x[i] - px, s.y[i] - py) > cfg.movePx) mv++
        }
        val common = hypot(s.gx - (prev?.gx ?: 0f), s.gy - (prev?.gy ?: 0f))
        val limit = max(3, (s.x.size * 0.03).roundToInt())
        val cause = when {
            common > 3 * cfg.movePx -> "common"
            cfg.separateLost -> when {
                mv >= limit -> "moved"
                else -> null
            }
            mv + lost >= limit -> if (lost > mv) "lost" else "moved"
            else -> null
        }
        lastMotion = MotionStat(s.x.size, tr.ok.count { it }, mv, lost, common, limit, cause)
        return cause
    }

    // ---- 주기 판정 ----

    private fun evaluate(tr: FlowTracker, ts: Long): Result {
        val t0 = samples.first().t
        val n = ((samples.last().t - t0) * RATE).toInt() + 1
        val spec = Spectrum(n)
        val np = tr.points.size
        val sx = arrayOfNulls<FloatArray>(np)
        val sy = arrayOfNulls<FloatArray>(np)
        val hz = DoubleArray(np)
        val score = DoubleArray(np)
        for (i in 0 until np) {
            if (samples.count { it.x[i].isNaN() } > samples.size * 0.1) continue
            val x = resample(n, t0) { it.x[i] }
            val y = resample(n, t0) { it.y[i] }
            val p = spec.power(x)
            val q = spec.power(y)
            for (k in p.indices) p[k] += q[k]
            val pk = peak(p) ?: continue
            sx[i] = x
            sy[i] = y
            hz[i] = pk.hz
            if (sqrt(p[pk.index]) >= MIN_AMP_PX) score[i] = pk.ratio
        }
        val group = largestGroup(tr, hz, score)
        if (group.size < MIN_GROUP) return fail(ts, "no_periodic_motion")

        val pc = principal(group.flatMap { listOf(sx[it]!!, sy[it]!!) }) ?: return fail(ts, "incoherent")
        val signal = pc.first
        val pk = peak(spec.power(signal)) ?: return fail(ts, "no_periodic_motion")
        val ac = autocorrelation(signal, pk.hz)
        if (pk.ratio < MIN_RATIO || ac < MIN_AUTOCORR) return fail(ts, "irregular")

        // 분석 구간 20초에는 이미 끝난 움직임도 들어 있다. 최근 신호가 약해지면 옛 숫자를 계속 보여 주지 않는다
        val recent = (RECENT_S * RATE).toInt()
        if (rms(detrended(signal.copyOfRange(n - recent, n))) < 0.45 * rms(signal)) return fail(ts, "signal_faded")

        // 배경(카메라·침대)도 같은 주기로 흔들리면 흔들림이 새어 들어온 것인지 구별할 수 없다
        val chest = group.map { hypot(spec.amplitude(sx[it]!!, pk.hz), spec.amplitude(sy[it]!!, pk.hz)) }.average()
        val back = hypot(spec.amplitude(resample(n, t0) { it.gx }, pk.hz), spec.amplitude(resample(n, t0) { it.gy }, pk.hz))
        if (back > max(0.1, 0.5 * chest)) return fail(ts, "background_same_rhythm")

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
        if (streak < CONFIRM) return Result(ts, State.WARMUP, reason = "confirming", region = region, points = pts)
        val peakAbs = sig.maxOf { abs(it) }
        val k = (WAVE_S * RATE).toInt().coerceAtMost(n)
        val endTs = ((t0 + (n - 1) / RATE) * 1e9).toLong()
        val wave = Wave(endTs, (1000 / RATE).toInt(), FloatArray(k) { if (peakAbs > 0) sig[n - k + it] / peakAbs else 0f })
        return Result(ts, State.MEASURING, pk.hz * 60, min(pk.ratio, ac).coerceIn(0.0, 1.0), region = region, points = pts,
            vectors = vec, wave = wave)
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

    private fun fail(ts: Long, reason: String): Result {
        streak = 0
        return Result(ts, State.NO_SIGNAL, reason = reason)
    }

    /** 주기가 비슷하고 서로 가까운 점끼리 묶어 가장 점수가 큰 무리를 고른다. */
    private fun largestGroup(tr: FlowTracker, hz: DoubleArray, score: DoubleArray): List<Int> {
        val cand = score.indices.filter { score[it] >= MIN_POINT_RATIO }
        val area = (cfg.roi?.let { it[2] * it[3] } ?: 1f) * w * h
        val reach = 2.5f * max(10f, sqrt(area / cfg.maxPoints))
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

    private inline fun resample(n: Int, t0: Double, get: (Sample) -> Float): FloatArray {
        val out = FloatArray(n)
        var j = 0
        var lastV = 0f
        val v = FloatArray(samples.size) { k -> val a = get(samples[k]); if (!a.isNaN()) lastV = a; lastV }
        for (i in 0 until n) {
            val t = t0 + i / RATE
            while (j < samples.size - 2 && samples[j + 1].t < t) j++
            val a = samples[j].t
            val b = samples[j + 1].t
            val f = ((t - a) / (b - a)).coerceIn(0.0, 1.0).toFloat()
            out[i] = v[j] + (v[j + 1] - v[j]) * f
        }
        return detrended(out)
    }

    /**
     * 여러 신호의 첫 번째 주성분. 서로 반대로 움직이는 점도 상쇄되지 않고 합쳐진다.
     * @return 주성분 신호 s와 신호마다의 계수 c(길이 1). 신호 k ≈ c[k] × s
     */
    private fun principal(ch: List<FloatArray>): Pair<FloatArray, DoubleArray>? {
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
        return if (explained >= MIN_EXPLAINED) s to coef else null
    }

    private class Peak(val index: Int, val hz: Double, val ratio: Double)

    /** 호흡 대역의 봉우리. ratio는 0.2~3Hz 전체 중 봉우리와 그 2배 주파수가 차지하는 비율 */
    private fun peak(p: DoubleArray): Peak? {
        var k = -1
        for (i in 1 until p.size - 1) {
            val f = Spectrum.hz(i)
            if (f < cfg.minHz - 1e-9 || f > cfg.maxHz + 1e-9) continue
            if (p[i] >= p[i - 1] && p[i] >= p[i + 1] && (k < 0 || p[i] > p[k])) k = i
        }
        if (k < 0) return null
        var total = 0.0
        var part = 0.0
        val f0 = Spectrum.hz(k)
        for (i in p.indices) {
            val f = Spectrum.hz(i)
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

    /** 한(Hann) 창을 씌운 직접 푸리에 변환. 표본이 200개뿐이라 필요한 주파수만 계산한다. */
    private class Spectrum(private val n: Int) {
        private val win = DoubleArray(n) { 0.5 - 0.5 * cos(2 * PI * it / (n - 1)) }
        private val gain = 2 / win.sum()
        private val c = Array(COUNT) { k -> FloatArray(n) { (win[it] * cos(2 * PI * hz(k) * it / RATE)).toFloat() } }
        private val s = Array(COUNT) { k -> FloatArray(n) { (win[it] * sin(2 * PI * hz(k) * it / RATE)).toFloat() } }

        /** 주파수마다 진폭(px)의 제곱 */
        fun power(x: FloatArray) = DoubleArray(COUNT) { k ->
            var a = 0f
            var b = 0f
            val ck = c[k]
            val sk = s[k]
            for (i in 0 until n) { a += x[i] * ck[i]; b += x[i] * sk[i] }
            (a * a + b * b) * gain * gain
        }

        fun amplitude(x: FloatArray, f: Double): Double {
            var a = 0.0
            var b = 0.0
            for (i in 0 until n) {
                a += x[i] * win[i] * cos(2 * PI * f * i / RATE)
                b += x[i] * win[i] * sin(2 * PI * f * i / RATE)
            }
            return hypot(a, b) * gain
        }

        companion object {
            const val STEP = 0.025
            private const val FIRST = 0.2
            private const val COUNT = 113 // 0.2~3.0Hz
            fun hz(i: Int) = FIRST + i * STEP
        }
    }

    companion object {
        private const val BUCKET_NS = 95_000_000L
        private const val GAP_NS = 500_000_000L
        /** 분석용으로 맞추는 표본 속도(Hz) */
        private const val RATE = 10.0
        private const val WINDOW_S = 20.0
        private const val MIN_WINDOW_S = 15.0
        private const val RECENT_S = 4.0
        private const val CALM_S = 2.0
        private const val MIN_POINTS = 12
        private const val MIN_GROUP = 4
        private const val MIN_AMP_PX = 0.03
        private const val MIN_POINT_RATIO = 0.4
        private const val MIN_RATIO = 0.6
        private const val MIN_AUTOCORR = 0.5
        private const val MIN_EXPLAINED = 0.5
        private const val PEAK_HALF_HZ = 0.11
        private const val CONFIRM = 3
        /** 결과에 싣는 점 수 */
        const val MAX_SHOWN = 40
        /** "어두움"(too_dark)으로 볼 평균 휘도(0~255) */
        private const val DARK_LUMA = 40f
        /** [Wave]에 싣는 최근 신호 길이(초) */
        const val WAVE_S = 3.0
        /** 부호 잇기에서 같은 점으로 볼 거리(0~1 좌표) */
        private const val NEAR = 0.05f

        private fun median(v: List<Float>): Float = v.sorted()[v.size / 2]

        private fun rms(s: FloatArray): Double = sqrt(s.sumOf { (it * it).toDouble() } / s.size)

        /** 평균과 직선 추세를 뺀다. */
        private fun detrended(s: FloatArray): FloatArray {
            val m = (s.size - 1) / 2.0
            var a = 0.0
            var b = 0.0
            var d = 0.0
            for (i in s.indices) { a += s[i]; b += (i - m) * s[i]; d += (i - m) * (i - m) }
            a /= s.size
            b /= d
            return FloatArray(s.size) { (s[it] - a - b * (it - m)).toFloat() }
        }
    }
}
