package com.homecam.cam.core

import kotlin.math.abs
import kotlin.math.ln
import kotlin.math.pow

/**
 * 카메라로 잰 장면 밝기 추정(CAM-15 야간 모드 판단값, IFC-05 `night_lux`). Android 없이 도는 계산만 담는다.
 *
 * 추정식
 * - 화소의 선형 밝기는 장면 휘도 × 노출 시간 × 감도 / 조리개² 에 비례한다. 그래서 장면 밝기 ∝ Y선형 × N² / (t × S)
 * - 노출계 식으로 단위를 맞춘다: EV100 = log2(N²/t) - log2(S/100), 18% 회색이 목표 밝기일 때 lux ≈ 2.5 × 2^EV100
 * - 화면 평균이 목표(18% 회색)와 다르면 그 비율을 곱한다: lux ≈ 2.5 × 2^EV100 × (Y선형 / 0.18)
 *   - AE가 한계(최대 노출·ISO)에 닿아 화면이 어두우면 그만큼 낮게 나온다
 *   - 야간 모드로 노출이 길어지면 EV100은 내려가지만 화면이 밝아져(Y선형이 커져) 곱은 거의 그대로다. 그래서 켜짐·꺼짐을 되풀이하지 않는다
 * - S는 ISO(SENSOR_SENSITIVITY) × POST_RAW_SENSITIVITY_BOOST / 100
 * - Y는 분석 영상(YUV)의 휘도 평균(0~255)이다. sRGB 감마를 풀어 선형으로 바꾼다
 * 카메라는 비추는 곳에서 반사된 빛을 재므로 조도 센서와 숫자가 다르다. 절대값이 아니라 공기계별 기준과 비교하는 추정값이다.
 */
object SceneLight {
    /** 18% 회색의 선형 밝기(AE 목표로 본다) */
    const val MID_GREY = 0.18
    /** 입사광 노출계 상수(lux = 2.5 × 2^EV100) */
    const val INCIDENT_C = 2.5
    /** 거의 검은 화면에서 0으로 나누지 않게 둔 최저 휘도 */
    const val MIN_Y = 2.0
    /** 조리개 정보가 없는 기종에서 쓰는 값 */
    const val DEFAULT_APERTURE = 1.8

    /** sRGB 감마(0~255)를 선형(0~1)으로 */
    fun linear(y: Double): Double {
        val v = (y / 255.0).coerceIn(0.0, 1.0)
        return if (v <= 0.04045) v / 12.92 else ((v + 0.055) / 1.055).pow(2.4)
    }

    /** 선형(0~1)을 sRGB 감마(0~255)로(시험용) */
    fun gamma(lin: Double): Double {
        val v = lin.coerceIn(0.0, 1.0)
        return 255.0 * (if (v <= 0.0031308) v * 12.92 else 1.055 * v.pow(1 / 2.4) - 0.055)
    }

    fun ev100(exposureNs: Long, iso: Int, boost: Int?, aperture: Double): Double {
        val t = exposureNs / 1e9
        val s = iso * (boost ?: 100) / 100.0
        return log2(aperture * aperture / t) - log2(s / 100.0)
    }

    /**
     * 장면 밝기 추정(lux 비슷한 값). 필요한 값이 없거나 이상하면 null
     * @param boost POST_RAW_SENSITIVITY_BOOST(100 = 1배). 없으면 1배
     * @param meanY 분석 영상 휘도 평균(0~255)
     */
    fun lux(exposureNs: Long?, iso: Int?, boost: Int?, aperture: Double?, meanY: Double?): Double? {
        if (exposureNs == null || exposureNs <= 0 || iso == null || iso <= 0 || meanY == null) return null
        val n = aperture?.takeIf { it > 0 } ?: DEFAULT_APERTURE
        val ev = ev100(exposureNs, iso, boost?.takeIf { it > 0 }, n)
        val ratio = linear(maxOf(meanY, MIN_Y)) / MID_GREY
        return INCIDENT_C * 2.0.pow(ev) * ratio
    }

    /** 휘도 평면의 평균(0~255). 32×24 격자로 표본만 읽는다(CPU 절약). 버퍼 위치는 바꾸지 않는다 */
    fun meanLuma(buf: java.nio.ByteBuffer, width: Int, height: Int, rowStride: Int, pixelStride: Int): Double? {
        if (width <= 0 || height <= 0) return null
        val base = buf.position()
        var sum = 0L
        var n = 0
        for (gy in 0 until GRID_H) {
            val y = (gy * 2 + 1) * height / (GRID_H * 2)
            for (gx in 0 until GRID_W) {
                val x = (gx * 2 + 1) * width / (GRID_W * 2)
                val i = base + y * rowStride + x * pixelStride
                if (i >= buf.limit()) continue
                sum += buf.get(i).toInt() and 0xff
                n++
            }
        }
        return if (n == 0) null else sum.toDouble() / n
    }

    private const val GRID_W = 32
    private const val GRID_H = 24

    private fun log2(x: Double) = ln(x) / ln(2.0)
}

/**
 * 짧은 구간(기본 3초)의 추정값 중앙값. 불빛이 스치는 한두 프레임은 중앙값이 거르고, 더 긴 것은 `night_hold_s`가 거른다.
 * - AE가 수렴하지 않은 프레임(찾는 중)은 넣지 않는다
 * - 야간 전환 직후 [pauseUntil]까지는 넣지 않고, 그 전 값도 버린다(노출이 바뀌는 중)
 * - 표본이 [minSamples]보다 적으면 null(아직 모름)
 */
class LuxMeter(private val windowMs: Long = 3_000, private val minSamples: Int = 5) {
    private val samples = ArrayDeque<Pair<Long, Double>>()
    private var pausedUntilMs = 0L

    @Synchronized
    fun add(nowMs: Long, lux: Double?, aeSettled: Boolean) {
        prune(nowMs)
        if (lux == null || !aeSettled || nowMs < pausedUntilMs) return
        samples.addLast(nowMs to lux)
    }

    /** 노출이 바뀌는 동안(야간 전환 직후) 재지 않는다 */
    @Synchronized
    fun pauseUntil(untilMs: Long) {
        pausedUntilMs = untilMs
        samples.clear()
    }

    @Synchronized
    fun clear() = samples.clear()

    @Synchronized
    fun median(nowMs: Long): Double? {
        prune(nowMs)
        if (samples.size < minSamples) return null
        val v = samples.map { it.second }.sorted()
        val m = v.size / 2
        return if (v.size % 2 == 1) v[m] else (v[m - 1] + v[m]) / 2
    }

    private fun prune(nowMs: Long) {
        while (samples.isNotEmpty() && nowMs - samples.first().first > windowMs) samples.removeFirst()
    }

    companion object {
        // android.hardware.camera2.CameraMetadata.CONTROL_AE_STATE_* 값
        private const val AE_SEARCHING = 1
        private const val AE_PRECAPTURE = 5

        /** AE가 자리를 잡았는지. 찾는 중·사전 촬영이면 false. 값을 주지 않는 기종(null)은 true로 본다 */
        fun aeSettled(aeState: Int?): Boolean = aeState != AE_SEARCHING && aeState != AE_PRECAPTURE
    }
}

/**
 * 밝기가 뚜렷이 바뀌면 10초 주기를 기다리지 않고 상태를 보낸다(IFC-05 `night_lux`).
 * - 마지막으로 보낸 값에서 [ratio](기본 25%) 이상 바뀌면 보낸다. 아주 어두울 때 작은 흔들림으로 자주 보내지 않게 기준은 최소 [floorLux]
 * - 많아도 [minIntervalMs](기본 2초)에 한 번
 */
class LuxPushGate(
    private val ratio: Double = 0.25,
    private val floorLux: Double = 1.0,
    private val minIntervalMs: Long = 2_000,
) {
    private var lastValue: Double? = null
    private var lastPushMs = Long.MIN_VALUE / 2

    /** 다른 이유로 상태를 보냈을 때 부른다 */
    fun sent(nowMs: Long, value: Double?) {
        lastValue = value
        lastPushMs = nowMs
    }

    fun shouldPush(nowMs: Long, value: Double?): Boolean {
        if (nowMs - lastPushMs < minIntervalMs) return false
        val last = lastValue
        val changed = when {
            value == null && last == null -> false
            value == null || last == null -> true
            else -> abs(value - last) >= ratio * maxOf(last, floorLux)
        }
        if (changed) sent(nowMs, value)
        return changed
    }
}
