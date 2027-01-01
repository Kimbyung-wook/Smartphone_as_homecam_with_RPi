package com.homecam.cam.core

import com.homecam.cam.core.BreathEstimator.Config
import com.homecam.cam.core.BreathMath.detrended
import com.homecam.cam.core.BreathMath.detrendedMasked
import com.homecam.cam.core.BreathEstimator.Companion.BAD_REF_S
import com.homecam.cam.core.BreathEstimator.Companion.RATE
import com.homecam.cam.core.BreathEstimator.Companion.STEP_S

/**
 * 한 시점의 추적 결과. x, y는 측정 점(앞쪽 [nMeas]개)의 공통 움직임을 뺀 값이고 놓친 점은 NaN.
 * [ref]는 공통 움직임을 구한 점 가운데 그 움직임과 맞는 점의 비율
 */
internal class Sample(val t: Double, val x: FloatArray, val y: FloatArray, val gx: Float, val gy: Float, val ref: Float)

/** 모아 둔 표본(측정 구간)과 그 안의 빈 구간. [BreathEstimator]·[JoinControl]·[Evaluator]가 같은 것을 본다 */
internal class SampleWindow(val cfg: Config) {
    val samples = ArrayDeque<Sample>()
    /** 측정 구간 안의 빈 구간 [앞 마지막 표본 시각, 뒤 첫 표본 시각]. 오래된 것부터 */
    val gaps = ArrayDeque<DoubleArray>()

    /** 모은 표본의 실제 길이(초): 첫 표본부터 [t]까지에서 빈 구간을 뺀 것. 빈 구간이 없으면 t − 첫 표본 */
    fun span(t: Double): Double {
        if (samples.isEmpty()) return 0.0
        var s = t - samples.first().t
        for (g in gaps) if (g[0] >= samples.first().t) s -= g[1] - g[0] - STEP_S
        return s
    }

    /** 오래된 표본을 버린다(실제 길이 [Config.windowS]까지). 구간 밖으로 나간 빈 구간도 버린다 */
    fun trim(t: Double) {
        while (samples.size > 1 && span(t) > cfg.windowS) samples.removeFirst()
        while (gaps.isNotEmpty() && gaps.first()[0] < samples.first().t) gaps.removeFirst()
    }

    /** 최근 [span]초 표본 가운데 기준과 맞는 점이 [Config.refMinShare] 미만인 표본의 비율. 표본이 [BAD_REF_S]초만큼 모이지 않았으면 null */
    fun lowShare(t: Double, span: Double): Double? {
        if (samples.isEmpty() || t - samples.first().t < BAD_REF_S) return null
        var n = 0
        var low = 0
        for (i in samples.indices.reversed()) {
            val s = samples[i]
            if (t - s.t > span) break
            n++
            if (s.ref < cfg.refMinShare) low++
        }
        return if (n > 0) low.toDouble() / n else null
    }

    inline fun resample(n: Int, t0: Double, get: (Sample) -> Float): FloatArray {
        // 부른 쪽에 펼쳐지므로 속성을 한 번만 읽는다(호흡 판정 함수가 커서 JIT가 컴파일하지 않아, 읽을 때마다 getter를 부름)
        val sm = samples
        val gp = gaps
        val out = FloatArray(n)
        var j = 0
        var lastV = 0f
        val v = FloatArray(sm.size) { k -> val a = get(sm[k]); if (!a.isNaN()) lastV = a; lastV }
        for (i in 0 until n) {
            val t = t0 + i / RATE
            while (j < sm.size - 2 && sm[j + 1].t < t) j++
            val a = sm[j].t
            val b = sm[j + 1].t
            val f = ((t - a) / (b - a)).coerceIn(0.0, 1.0).toFloat()
            out[i] = v[j] + (v[j + 1] - v[j]) * f
        }
        if (gp.isEmpty()) return detrended(out)
        // 이은 빈 구간: 직선으로 잇거나(joinFillMean 거짓), 빈 구간을 빼고 추세를 구한 뒤 그 점의 평균(0)으로 채운다
        val inGap = BooleanArray(n) { i -> val t = t0 + i / RATE; gp.any { t > it[0] && t < it[1] } }
        if (!cfg.joinFillMean) return detrended(out)
        return detrendedMasked(out, inGap)
    }
}

/** 표본들에서 한 점의 가운데값. 놓친 때는 뺀다. 절반 넘게 놓쳤으면 NaN */
internal inline fun level(ss: List<Sample>, get: (Sample) -> Float): Float {
    val v = ArrayList<Float>(ss.size)
    for (s in ss) { val a = get(s); if (!a.isNaN()) v += a }
    if (v.isEmpty() || v.size * 2 < ss.size) return Float.NaN
    v.sort()
    return v[v.size / 2]
}
