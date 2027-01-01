package com.homecam.cam.core

import com.homecam.cam.core.BreathEstimator.Companion.RING_POINTS
import com.homecam.cam.core.BreathEstimator.Config
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** 따라가는 점들. 기준 위치([points])에서 움직인 거리(px)와 추적 성공 여부 */
internal interface PointTrack {
    val points: List<Feature>
    val dx: FloatArray
    val dy: FloatArray
    val ok: BooleanArray
}

/** 점 고르기와 추적. 평소에는 영상에서([LiveTracks]), PC 재생에서는 기록에서 준다 */
internal interface TrackSource {
    /** 새 점을 골라 추적기를 만든다. 두 번째 값은 측정 점 수(앞쪽). 나머지는 측정 영역 둘레의 기준 점 */
    fun pick(pyr: Pyramid?, t: Double): Pair<PointTrack, Int>
    fun track(tr: PointTrack, pyr: Pyramid?)
    /** 재생에서 공기계가 점을 새로 골라 [tr]로 더 따라갈 수 없으면 true. 평소에는 언제나 false */
    fun stale(tr: PointTrack): Boolean = false
}

/** 영상에서 점을 고르고 따라간다(공기계). 계산은 나누기 전 [BreathEstimator]의 점 고르기와 같다 */
internal class LiveTracks(private val cfg: Config, private val geo: BreathGeom) : TrackSource {
    override fun pick(pyr: Pyramid?, t: Double): Pair<PointTrack, Int> {
        pyr!!
        val w = geo.w
        val h = geo.h
        val r = cfg.roi
        val area = if (r == null) PxRect(0, 0, w, h)
        else PxRect((r[0] * w).toInt(), (r[1] * h).toInt(), ((r[0] + r[2]) * w).toInt(), ((r[1] + r[3]) * h).toInt())
        val meas = Corners.detect(pyr.levels[0], area, cfg.maxPoints)
        // 측정 영역이 있으면 영역 둘레(사방으로 영역 크기만큼)의 점도 기준으로 따라간다. 영역이 가슴에 꼭 맞아도 둘레의 침구로 흔들림을 구한다
        val ring = if (r == null) emptyList() else {
            val ra = PxRect(max(0, 2 * area.left - area.right), max(0, 2 * area.top - area.bottom), min(w, 2 * area.right - area.left), min(h, 2 * area.bottom - area.top))
            val all = (ra.right - ra.left).toDouble() * (ra.bottom - ra.top)
            val inner = (area.right - area.left).toDouble() * (area.bottom - area.top)
            if (all - inner < 1) emptyList()
            else Corners.detect(pyr.levels[0], ra, (RING_POINTS * all / (all - inner)).roundToInt().coerceAtMost(4 * RING_POINTS))
                .filter { it.x < area.left || it.x >= area.right || it.y < area.top || it.y >= area.bottom }
        }
        return FlowTracker(pyr, meas + ring) to meas.size
    }

    override fun track(tr: PointTrack, pyr: Pyramid?) = (tr as FlowTracker).track(pyr!!)
}

/**
 * 점 움직임 기록의 고리(BRR-03). [BreathEstimator.tap]에 끼우면 분석 스레드에서 차례로 부른다.
 * 영상·밝기 무늬는 넘기지 않는다. 끼우지 않으면(기본) 추정기는 아무것도 부르지 않는다
 */
internal interface BreathTap {
    /** 처음부터 다시 잼. [why]는 RESET_*, [w]·[h]는 그 뒤 분석 영상 크기 */
    fun onReset(why: Int, w: Int, h: Int)
    /** 0.1초 묶음 하나의 분석을 시작함 */
    fun onBucket(tsNs: Long, frames: Int, external: Boolean, luma: Float)
    /** 이번 묶음에서 점을 따라감(새로 고르기 전의 점) */
    fun onTracked(tr: PointTrack)
    /** 점을 새로 고름(이번 묶음의 추적 뒤). [t]는 초 */
    fun onRefresh(t: Double, tr: PointTrack, nMeas: Int)
    /** 이번 묶음의 결과 */
    fun onResult(r: BreathEstimator.Result)
    /** 이번 묶음의 평균 영상(0.1초). 기록기는 면 평균 움직임만 구하고 영상은 남기지 않는다. [onBucket] 앞에 부른다 */
    fun onImage(img: GrayImage) {}

    companion object {
        const val RESET_REQUEST = 1
        const val RESET_SIZE = 2
        const val RESET_GAP = 3
    }
}
