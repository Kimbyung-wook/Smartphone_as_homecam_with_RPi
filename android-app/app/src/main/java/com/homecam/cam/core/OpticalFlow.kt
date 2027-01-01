package com.homecam.cam.core

import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/*
 * 희소 광류(sparse optical flow). OpenCV 없이 순수 Kotlin으로 만들어 PC에서 단위 시험을 할 수 있다.
 * - 특징점: Shi-Tomasi(최소 고유값)
 * - 추적: 피라미드 Lucas-Kanade(역합성 방식)
 */

/** 실수 휘도 영상 */
class GrayImage(val w: Int, val h: Int, val px: FloatArray = FloatArray(w * h)) {
    init { require(px.size >= w * h) }

    /** 쌍선형 보간. 부르는 쪽이 0 <= x < w-1, 0 <= y < h-1 을 지킨다. */
    fun sample(x: Float, y: Float): Float {
        val x0 = x.toInt()
        val y0 = y.toInt()
        val fx = x - x0
        val fy = y - y0
        val i = y0 * w + x0
        val top = px[i] + (px[i + 1] - px[i]) * fx
        val bottom = px[i + w] + (px[i + w + 1] - px[i + w]) * fx
        return top + (bottom - top) * fy
    }

    /** 3x3 이항 필터(1-2-1). 센서 잡음을 줄인다. */
    fun blurred(): GrayImage {
        val tmp = FloatArray(w * h)
        for (y in 0 until h) {
            val r = y * w
            for (x in 0 until w) {
                val l = px[r + max(0, x - 1)]
                val g = px[r + min(w - 1, x + 1)]
                tmp[r + x] = (l + 2 * px[r + x] + g) * 0.25f
            }
        }
        val out = GrayImage(w, h)
        for (y in 0 until h) {
            val u = max(0, y - 1) * w
            val r = y * w
            val d = min(h - 1, y + 1) * w
            for (x in 0 until w) out.px[r + x] = (tmp[u + x] + 2 * tmp[r + x] + tmp[d + x]) * 0.25f
        }
        return out
    }

    /** 가로세로 절반(2x2 평균) */
    fun half(): GrayImage {
        val out = GrayImage(w / 2, h / 2)
        for (y in 0 until out.h) {
            val a = 2 * y * w
            for (x in 0 until out.w) {
                val i = a + 2 * x
                out.px[y * out.w + x] = (px[i] + px[i + 1] + px[i + w] + px[i + w + 1]) * 0.25f
            }
        }
        return out
    }
}

/** 영상 피라미드. 0단계가 원본 크기다. */
class Pyramid(val levels: List<GrayImage>) {
    companion object {
        fun build(img: GrayImage, count: Int = 3): Pyramid {
            val out = ArrayList<GrayImage>(count)
            out += img.blurred()
            while (out.size < count && min(out.last().w, out.last().h) >= 48) out += out.last().blurred().half()
            return Pyramid(out)
        }
    }
}

/** 픽셀 좌표 사각형. right, bottom은 포함하지 않는다. */
data class PxRect(val left: Int, val top: Int, val right: Int, val bottom: Int) {
    val width get() = right - left
    val height get() = bottom - top
}

class Feature(val x: Float, val y: Float, val quality: Float)

object Corners {
    private const val R = 3

    /**
     * [area] 안에서 추적하기 좋은 점을 최대 [maxPoints]개 고른다.
     * 화면을 칸으로 나눠 칸마다 가장 좋은 점 하나만 고른다. 품질 순으로만 고르면 무늬가 강한 침구가
     * 점을 다 차지해 무늬가 약한 옷에는 점이 안 잡힌다.
     * @param minQuality 최소 고유값 문턱(픽셀당 기울기 제곱). 민무늬와 센서 잡음을 거른다
     */
    fun detect(img: GrayImage, area: PxRect, maxPoints: Int, minQuality: Float = 1f, margin: Int = 12): List<Feature> {
        val l = max(area.left, margin)
        val t = max(area.top, margin)
        val r = min(area.right, img.w - margin)
        val b = min(area.bottom, img.h - margin)
        if (r - l < 8 || b - t < 8) return emptyList()
        val cell = max(10, ceil(sqrt((r - l).toDouble() * (b - t) / maxPoints)).toInt())
        val out = ArrayList<Feature>()
        val w = img.w
        val p = img.px
        var cy = t
        while (cy < b) {
            var cx = l
            while (cx < r) {
                var best = 0f
                var bx = 0
                var by = 0
                var y = cy
                while (y < min(cy + cell, b)) {
                    var x = cx
                    while (x < min(cx + cell, r)) {
                        var xx = 0f
                        var yy = 0f
                        var xy = 0f
                        for (dy in -R..R) {
                            var i = (y + dy) * w + x - R
                            for (dx in -R..R) {
                                val gx = (p[i + 1] - p[i - 1]) * 0.5f
                                val gy = (p[i + w] - p[i - w]) * 0.5f
                                xx += gx * gx
                                yy += gy * gy
                                xy += gx * gy
                                i++
                            }
                        }
                        val half = (xx - yy) * 0.5f
                        val q = ((xx + yy) * 0.5f - sqrt(half * half + xy * xy)) / ((2 * R + 1) * (2 * R + 1))
                        if (q > best) { best = q; bx = x; by = y }
                        x += 2
                    }
                    y += 2
                }
                if (best >= minQuality) out += Feature(bx.toFloat(), by.toFloat(), best)
                cx += cell
            }
            cy += cell
        }
        return if (out.size <= maxPoints) out else out.sortedByDescending { it.quality }.take(maxPoints)
    }
}

/**
 * 기준 영상 하나에서 뽑은 점들을 다음 영상들에서 따라간다.
 * 항상 기준 영상과 비교하므로 프레임 사이 오차가 쌓이지 않는다. 밝기의 이득·오프셋 변화(자동 노출)는 창마다 맞춘다.
 */
class FlowTracker(ref: Pyramid, override val points: List<Feature>) : PointTrack {
    /** 기준 위치에서 움직인 거리(px)와 추적 성공 여부. [track]이 채운다. */
    override val dx = FloatArray(points.size)
    override val dy = FloatArray(points.size)
    override val ok = BooleanArray(points.size) { true }

    private class Patch(val x: Float, val y: Float, val t: FloatArray, val gx: FloatArray, val gy: FloatArray,
        val std: Float, val ixx: Float, val ixy: Float, val iyy: Float)

    private val patches: List<Array<Patch?>> = points.map { f -> Array(ref.levels.size) { l -> patch(ref.levels[l], f, l) } }
    private val cur = FloatArray(N)

    private fun patch(img: GrayImage, f: Feature, level: Int): Patch? {
        val s = 1f / (1 shl level)
        val x = (f.x + 0.5f) * s - 0.5f
        val y = (f.y + 0.5f) * s - 0.5f
        if (!inside(img, x, y, 1)) return null
        val t = FloatArray(N)
        val gx = FloatArray(N)
        val gy = FloatArray(N)
        var i = 0
        for (v in -R..R) for (u in -R..R) {
            t[i] = img.sample(x + u, y + v)
            gx[i] = (img.sample(x + u + 1, y + v) - img.sample(x + u - 1, y + v)) * 0.5f
            gy[i] = (img.sample(x + u, y + v + 1) - img.sample(x + u, y + v - 1)) * 0.5f
            i++
        }
        val std = normalize(t)
        center(gx)
        center(gy)
        var a = 0f
        var b = 0f
        var c = 0f
        for (k in 0 until N) { a += gx[k] * gx[k]; b += gx[k] * gy[k]; c += gy[k] * gy[k] }
        val det = a * c - b * b
        if (std < 0.5f || det < 1e-3f * (a + c) * (a + c) || det <= 0f) return null
        return Patch(x, y, t, gx, gy, std, c / det, -b / det, a / det)
    }

    /** 새 영상에서 모든 점을 찾는다. 직전 결과를 시작값으로 쓴다. */
    fun track(img: Pyramid) {
        for (i in points.indices) {
            val ps = patches[i]
            if (ps[0] == null) { ok[i] = false; continue }
            // 직전에 놓친 점은 기준 위치에서 다시 찾는다
            var x = if (ok[i]) dx[i] else 0f
            var y = if (ok[i]) dy[i] else 0f
            var good = true
            for (l in min(ps.size, img.levels.size) - 1 downTo 0) {
                val p = ps[l] ?: continue
                val s = (1 shl l).toFloat()
                var u = x / s
                var v = y / s
                var err = 0f
                var inside = true
                for (it in 0 until ITERATIONS) {
                    if (!read(img.levels[l], p.x + u, p.y + v)) { inside = false; break }
                    val std = normalize(cur)
                    val g = if (std > 0.1f) p.std / std else 0f
                    var bx = 0f
                    var by = 0f
                    err = 0f
                    for (k in 0 until N) {
                        val e = cur[k] * g - p.t[k]
                        bx += p.gx[k] * e
                        by += p.gy[k] * e
                        err += e * e
                    }
                    val du = p.ixx * bx + p.ixy * by
                    val dv = p.ixy * bx + p.iyy * by
                    u -= du
                    v -= dv
                    if (abs(du) < EPS && abs(dv) < EPS) break
                }
                if (!inside) { if (l == 0) good = false; continue }
                x = u * s
                y = v * s
                // 정규화한 두 창의 평균제곱차 → 상관계수. 가려지거나 모양이 바뀐 점을 거른다
                if (l == 0) good = 1f - err / (2f * N * p.std * p.std) >= MIN_NCC
            }
            ok[i] = good && x.isFinite() && y.isFinite()
            if (ok[i]) { dx[i] = x; dy[i] = y }
        }
    }

    private fun read(img: GrayImage, x: Float, y: Float): Boolean {
        if (!inside(img, x, y, 0)) return false
        var i = 0
        for (v in -R..R) for (u in -R..R) cur[i++] = img.sample(x + u, y + v)
        return true
    }

    companion object {
        private const val R = 7
        private const val N = (2 * R + 1) * (2 * R + 1)
        private const val ITERATIONS = 12
        private const val EPS = 0.003f
        private const val MIN_NCC = 0.8f

        private fun inside(img: GrayImage, x: Float, y: Float, pad: Int): Boolean =
            x.isFinite() && y.isFinite() && floor(x) - R - pad >= 0 && floor(y) - R - pad >= 0 &&
                x + R + pad < img.w - 1 && y + R + pad < img.h - 1

        private fun center(a: FloatArray) {
            var m = 0f
            for (v in a) m += v
            m /= a.size
            for (i in a.indices) a[i] -= m
        }

        /** 평균을 빼고 표준편차를 돌려준다. */
        private fun normalize(a: FloatArray): Float {
            center(a)
            var s = 0f
            for (v in a) s += v * v
            return sqrt(s / a.size)
        }
    }
}
