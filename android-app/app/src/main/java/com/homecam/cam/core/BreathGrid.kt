package com.homecam.cam.core

import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * 면 평균 움직임(점 움직임 기록에만 씀, 판정에는 쓰지 않음). 화면 전체를 [cols]×[rows] 칸으로 나눠, 칸마다 0.1초 묶음 영상끼리의
 * 이동 하나(dx, dy)를 구한다. 영상·밝기 무늬는 남기지 않는다: 칸마다 간격별 숫자 둘뿐이다.
 * 기울기의 세기는 남기지 않는다. 16×12칸이어도 옷과 침구의 무늬 차이로 몸의 윤곽이 드러나서다(세 단계로 줄여도 보임).
 * 기울기가 너무 약해 풀 수 없는 칸만 [NONE]으로 둔다
 * 계산: 칸 안의 밝기 기울기를 모아 최소제곱으로 이동 하나를 푼다(작은 미분 커널 [-1, 0, 1]/2).
 * [lags]는 비교 간격(묶음 수, 묶음 하나 0.1초). 기본은 0.1초와 0.2초
 */
internal class GridFlow(val cols: Int = COLS, val rows: Int = ROWS, val lags: IntArray = intArrayOf(1, 2)) {
    private val hist = ArrayDeque<GrayImage>()
    private val maxLag = lags.max()
    private val n = cols * rows
    // 칸마다 합: Ixx, Iyy, Ixy, 그리고 간격마다 IxIt, IyIt
    private val sxx = DoubleArray(n)
    private val syy = DoubleArray(n)
    private val sxy = DoubleArray(n)
    private val sxt = Array(lags.size) { DoubleArray(n) }
    private val syt = Array(lags.size) { DoubleArray(n) }
    private val cnt = IntArray(n)

    /** 한 묶음의 결과. [d]는 간격마다 칸 순서(가로 먼저)로 dx, dy를 번갈아 담는다(단위 [UNIT] px). 앞 영상이 없으면 null, 풀 수 없는 칸은 [NONE] */
    class Out(val cols: Int, val rows: Int, val d: Array<ShortArray?>)

    /** 크기가 바뀌거나 끊기면 앞 영상을 버린다 */
    fun reset() = hist.clear()

    /** 계산을 건너뛴 묶음: 간격이 어긋나지 않게 영상만 넣는다 */
    fun push(img: GrayImage) {
        if (hist.isNotEmpty() && (hist.last().w != img.w || hist.last().h != img.h)) hist.clear()
        hist.addLast(img)
        while (hist.size > maxLag) hist.removeFirst()
    }

    fun step(img: GrayImage): Out {
        if (hist.isNotEmpty() && (hist.last().w != img.w || hist.last().h != img.h)) hist.clear()
        val w = img.w
        val h = img.h
        val prev = Array(lags.size) { k -> if (hist.size >= lags[k]) hist[hist.size - lags[k]] else null }
        sxx.fill(0.0); syy.fill(0.0); sxy.fill(0.0); cnt.fill(0)
        for (k in lags.indices) { sxt[k].fill(0.0); syt[k].fill(0.0) }
        val p = img.px
        val nl = lags.size
        val pp = Array(nl) { prev[it]?.px }
        val ax = FloatArray(nl)
        val ay = FloatArray(nl)
        for (y in 1 until h - 1) {
            val cr = y * rows / h
            var x = 1
            while (x < w - 1) {
                val cc = x * cols / w
                val xEnd = minOf(w - 1, ((cc + 1) * w + cols - 1) / cols)
                var xx = 0f; var yy = 0f; var xy = 0f
                ax.fill(0f); ay.fill(0f)
                var c = 0
                var i = y * w + x
                while (x < xEnd) {
                    val gx = (p[i + 1] - p[i - 1]) * 0.5f
                    val gy = (p[i + w] - p[i - w]) * 0.5f
                    xx += gx * gx; yy += gy * gy; xy += gx * gy
                    for (k in 0 until nl) {
                        val q = pp[k] ?: continue
                        val gt = p[i] - q[i]
                        ax[k] += gx * gt; ay[k] += gy * gt
                    }
                    c++; x++; i++
                }
                val ci = cr * cols + cc
                sxx[ci] += xx.toDouble(); syy[ci] += yy.toDouble(); sxy[ci] += xy.toDouble(); cnt[ci] += c
                for (k in 0 until nl) { sxt[k][ci] += ax[k].toDouble(); syt[k][ci] += ay[k].toDouble() }
            }
        }
        val d = Array<ShortArray?>(nl) { k -> if (prev[k] == null) null else ShortArray(2 * n) }
        for (ci in 0 until n) {
            val m = cnt[ci].coerceAtLeast(1)
            val a = sxx[ci] / m; val b = sxy[ci] / m; val e = syy[ci] / m
            // 작은 고유값: 두 방향 모두 기울기가 있어야 이동을 믿을 수 있다
            val tr = a + e
            val lmin = tr / 2 - sqrt(((a - e) / 2) * ((a - e) / 2) + b * b)
            val det = a * e - b * b
            for (k in 0 until nl) {
                val out = d[k] ?: continue
                if (lmin < MIN_LAMBDA || det <= 0) { out[2 * ci] = NONE; out[2 * ci + 1] = NONE; continue }
                val bx = sxt[k][ci] / m; val by = syt[k][ci] / m
                // I − P ≈ −∇I·d 이므로 d = −A⁻¹b
                val dx = -(e * bx - b * by) / det
                val dy = -(a * by - b * bx) / det
                out[2 * ci] = pack(dx); out[2 * ci + 1] = pack(dy)
            }
        }
        hist.addLast(img)
        while (hist.size > maxLag) hist.removeFirst()
        return Out(cols, rows, d)
    }

    companion object {
        const val COLS = 16
        const val ROWS = 12
        /** 이동의 단위(px). i16이므로 ±32px까지. 넘으면 끝값 */
        const val UNIT = 1e-3
        const val NONE: Short = Short.MIN_VALUE
        /** 이보다 기울기가 약하면(픽셀당 작은 고유값) 이동을 풀지 않는다 */
        const val MIN_LAMBDA = 0.05

        fun pack(v: Double): Short = (v / UNIT).roundToInt().coerceIn(-32767, 32767).toShort()
        fun unpack(s: Short): Double = if (s == NONE) Double.NaN else s * UNIT
    }
}
