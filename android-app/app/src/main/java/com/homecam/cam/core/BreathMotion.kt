package com.homecam.cam.core

import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.roundToInt
import kotlin.math.sqrt
import com.homecam.cam.core.BreathEstimator.Config
import com.homecam.cam.core.BreathEstimator.MotionStat
import com.homecam.cam.core.BreathMath.median
import com.homecam.cam.core.BreathEstimator.Companion.MIN_POINTS
import com.homecam.cam.core.BreathEstimator.Companion.REF_TOL_PX
import com.homecam.cam.core.BreathEstimator.Companion.SHAKE_FIT
import com.homecam.cam.core.BreathEstimator.Companion.SHAKE_HOLD_S
import com.homecam.cam.core.BreathEstimator.Companion.SHAKE_PX

/** 지금 분석 영상의 크기와 측정 점 수. [BreathEstimator]가 바꾸고 나머지는 읽는다 */
internal class BreathGeom {
    var w = 0
    var h = 0
    var nMeas = 0
}

/** 측정 점(앞쪽 [n]개) 가운데 지금 따라간 점 수 */
internal fun FlowTracker.okCount(n: Int) = (0 until n).count { ok[it] }

/** 점끼리 이어졌다고 볼 거리(px). 측정 영역의 점 밀도에 맞춘다 */
internal fun reach(cfg: Config, w: Int, h: Int): Float {
    val area = (cfg.roi?.let { it[2] * it[3] } ?: 1f) * w * h
    return 2.5f * max(10f, sqrt(area / cfg.maxPoints))
}

/** 움직임 판정: 공통 흔들림을 빼고([removeCommonMotion]), 뒤척임·큰 흔들림인지 본다([moved]). [BreathEstimator]에서 떼어 냈다 */
internal class MotionCheck(private val cfg: Config, private val geo: BreathGeom) {
    private val w: Int get() = geo.w
    private val h: Int get() = geo.h
    private val nMeas: Int get() = geo.nMeas
    /** 마지막 [moved]의 판정 재료 */
    var stat: MotionStat? = null
        private set
    /** 이번 0.1초에 움직였지만 이웃에 움직인 점이 없어 세지 않은 점 수(진단용) */
    var lastScattered = 0
        private set
    /** 앞 0.1초에 움직인 점(점 번호). 기준 영상을 다시 잡으면 지운다 */
    private var moverFlags: BooleanArray? = null

    /** 기준 영상을 다시 잡으면 앞 0.1초에 움직인 점을 지운다 */
    fun clearMovers() { moverFlags = null }

    /**
     * 점 대부분이 함께 한 이동·회전·확대를 구해 뺀다. 따로 움직이는 점은 가중치를 낮춘다(IRLS).
     * 가슴이 화면 대부분을 차지하면 호흡까지 빠지지만, 그때는 신호가 사라져 측정 불가가 된다.
     */
    fun removeCommonMotion(tr: FlowTracker, t: Double): Sample? {
        val idx = tr.ok.indices.filter { tr.ok[it] }
        if (okMeas(tr) < MIN_POINTS) return null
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
        var fit = 0
        for (i in idx) {
            val x = tr.points[i].x - cx
            val y = tr.points[i].y - cy
            val ex = tr.dx[i] - (a * x - b * y + tx)
            val ey = tr.dy[i] - (b * x + a * y + ty)
            if (hypot(ex, ey) <= REF_TOL_PX) fit++
            rx[i] = ex; ry[i] = ey
        }
        return Sample(t, rx, ry, tx, ty, fit.toFloat() / idx.size)
    }

    private fun okMeas(tr: FlowTracker) = tr.okCount(nMeas)

    /** 마지막으로 흔들림을 본 시각(초) */
    var lastShakeT = Double.NEGATIVE_INFINITY

    /**
     * 기존 움직임 감지(화면 차이)가 움직임이라고 봤지만 흔들림으로 설명되는지. 기준을 믿을 수 있고, 최근 1초에 흔들림이 있었고,
     * 흔들림을 뺀 뒤 움직인 점이 문턱 아래(이 함수를 부를 때 이미 그렇다)면 MOVING으로 만들지 않는다
     */
    fun explainedByShake(s: Sample) = s.ref >= cfg.refMinShare && s.t - lastShakeT < SHAKE_HOLD_S

    /** 뒤척임·큰 흔들림이면 그 까닭(common, lost, moved), 아니면 null. 판정 재료는 [stat]에 남긴다 */
    fun moved(s: Sample, prev: Sample?, prev2: Sample?, wasOk: BooleanArray, tr: FlowTracker, firstStep: Boolean): String? {
        var mv = 0
        var lost = 0
        val mover = ArrayList<Int>()
        for (i in 0 until nMeas) {
            if (!tr.ok[i]) { if (wasOk[i]) lost++; continue }
            val px = prev?.x?.get(i) ?: 0f
            val py = prev?.y?.get(i) ?: 0f
            if (px.isNaN()) continue
            if (hypot(s.x[i] - px, s.y[i] - py) > cfg.movePx) { mv++; mover += i }
        }
        lastScattered = 0
        if (cfg.clusterMoved) {
            // 따로 튄 점은 세지 않는다. 세는 점: 이웃에 움직인 점이 둘 이상이거나, 앞 0.1초에도 움직였고 두 단계 앞 자리로 돌아가지 않은 점(이어서 움직임)
            val r = reach(cfg, w, h)
            val r2 = r * r
            val was = moverFlags
            val now = BooleanArray(tr.points.size)
            var kept = 0
            for (i in mover) {
                now[i] = true
                val xi = tr.points[i].x + tr.dx[i]; val yi = tr.points[i].y + tr.dy[i]
                var nb = 0
                for (j in mover) {
                    if (j == i) continue
                    val ddx = tr.points[j].x + tr.dx[j] - xi; val ddy = tr.points[j].y + tr.dy[j] - yi
                    if (ddx * ddx + ddy * ddy <= r2 && ++nb >= 2) break
                }
                val stays = was != null && i < was.size && was[i] && prev2 != null && !prev2.x[i].isNaN() &&
                    hypot(s.x[i] - prev2.x[i], s.y[i] - prev2.y[i]) > cfg.movePx
                if (nb >= 2 || stays) kept++
            }
            moverFlags = now
            lastScattered = mv - kept
            mv = kept
        }
        val common = hypot(s.gx - (prev?.gx ?: 0f), s.gy - (prev?.gy ?: 0f))
        val limit = max(3, (nMeas * cfg.moveShare).roundToInt())
        val cause = when {
            common > cfg.commonPx -> "common"
            cfg.separateLost -> when {
                mv >= limit -> "moved"
                else -> null
            }
            mv + lost >= limit -> if (lost > mv) "lost" else "moved"
            else -> null
        }
        stat = MotionStat(nMeas, okMeas(tr), mv, lost, common, limit, cause, lastScattered)
        // 흔들림이 있었는지(공통 이동, 또는 기준과 따로 노는 점이 많음). 기존 감지의 판정을 흔들림으로 설명할 때 쓴다
        if (common >= SHAKE_PX || s.ref < SHAKE_FIT) lastShakeT = s.t
        return cause
    }
}
