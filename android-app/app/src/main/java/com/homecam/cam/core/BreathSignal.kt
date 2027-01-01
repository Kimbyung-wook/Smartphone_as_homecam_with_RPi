package com.homecam.cam.core

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt
import com.homecam.cam.core.BreathEstimator.Companion.RATE

/** 호흡 추정의 상태 없는 계산(중앙값, 제곱평균, 추세 빼기). [BreathEstimator]에서 떼어 냈다. 계산은 그대로다 */
internal object BreathMath {
    fun median(v: List<Float>): Float = v.sorted()[v.size / 2]

    fun rms(s: FloatArray): Double = sqrt(s.sumOf { (it * it).toDouble() } / s.size)

    /** 평균과 직선 추세를 뺀다. */
    fun detrended(s: FloatArray): FloatArray {
        val m = (s.size - 1) / 2.0
        var a = 0.0
        var b = 0.0
        var d = 0.0
        for (i in s.indices) { a += s[i]; b += (i - m) * s[i]; d += (i - m) * (i - m) }
        a /= s.size
        b /= d
        return FloatArray(s.size) { (s[it] - a - b * (it - m)).toFloat() }
    }

    /** [detrended]와 같되 [skip]인 칸은 추세를 구할 때 빼고 0으로 둔다 */
    fun detrendedMasked(s: FloatArray, skip: BooleanArray): FloatArray {
        val m = (s.size - 1) / 2.0
        var c = 0; var a = 0.0; var xm = 0.0
        for (i in s.indices) if (!skip[i]) { c++; a += s[i]; xm += i - m }
        if (c < 2) return detrended(s)
        a /= c; xm /= c
        var b = 0.0; var d = 0.0
        for (i in s.indices) if (!skip[i]) { b += (i - m - xm) * (s[i] - a); d += (i - m - xm) * (i - m - xm) }
        b = if (d > 0) b / d else 0.0
        return FloatArray(s.size) { if (skip[it]) 0f else (s[it] - a - b * (it - m - xm)).toFloat() }
    }
}

/** 한(Hann) 창을 씌운 직접 푸리에 변환. 표본이 200개뿐이라 필요한 주파수만 계산한다. */
internal class Spectrum(private val n: Int, private val first: Double) {
    /** [first]~3.0Hz */
    private val count = ((LAST - first) / STEP).roundToInt() + 1
    private fun hz(k: Int) = first + k * STEP
    private val win = DoubleArray(n) { 0.5 - 0.5 * cos(2 * PI * it / (n - 1)) }
    private val gain = 2 / win.sum()
    private val c = Array(count) { k -> FloatArray(n) { (win[it] * cos(2 * PI * hz(k) * it / RATE)).toFloat() } }
    private val s = Array(count) { k -> FloatArray(n) { (win[it] * sin(2 * PI * hz(k) * it / RATE)).toFloat() } }

    /** 주파수마다 진폭(px)의 제곱 */
    fun power(x: FloatArray) = DoubleArray(count) { k ->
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
        private const val LAST = 3.0
    }
}
