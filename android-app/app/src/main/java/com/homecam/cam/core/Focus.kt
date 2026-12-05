package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** 렌즈 하나의 초점 지원(IFC-07 `GET /lenses`의 `focus_modes`, `af_regions`, `manual_focus`) */
data class FocusSupport(
    /** 동시에 지정할 수 있는 AF 영역 수(CONTROL_MAX_REGIONS_AF). 0이면 지점 초점 불가 */
    val afRegions: Int,
    /** 연속 AF(동영상용)가 있는지 */
    val continuousAf: Boolean,
    /** 초점 거리를 직접 정할 수 있는지(수동 초점) */
    val manualFocus: Boolean,
) {
    /** 이 렌즈에서 고를 수 있는 방식. auto는 늘 있다(고정 초점 렌즈면 아무것도 하지 않음) */
    val modes: List<String>
        get() = buildList {
            add(Focus.AUTO)
            if (afRegions > 0 && continuousAf) add(Focus.POINT)
            if (manualFocus) add(Focus.FAR)
        }

    fun putTo(o: JSONObject): JSONObject =
        o.put("focus_modes", JSONArray(modes)).put("af_regions", afRegions).put("manual_focus", manualFocus)

    companion object {
        val NONE = FocusSupport(0, false, false)
    }
}

/**
 * 초점 지정(CAM-12). 좌표는 저화질 실시간 영상 프레임(회전 적용 전) 기준 0~1이다.
 * 웹이 화면을 돌려 보여 주므로, 웹은 [displayToFrame]으로 바꿔 보낸다. 프레임 기준으로 저장하므로 웹의 회전(자동·수동)이 바뀌어도 같은 대상을 가리킨다.
 */
object Focus {
    const val AUTO = "auto"
    const val POINT = "point"
    const val FAR = "far"
    val MODES = listOf(AUTO, POINT, FAR)

    /**
     * 지점 초점의 AF 방식(IFC-07 `focus_af`)
     * - once(기본): AF 영역을 두고 한 번 끝까지 훑어 맞춘 뒤 그 거리에 고정. 설정을 바꿀 때, 카메라를 다시 열 때, 줌을 바꿀 때, [RESWEEP_MS]마다 다시 훑는다
     * - video: 연속 AF(동영상용). 천천히 조금씩 움직여 훑는 동작이 거의 없다
     * - picture: 연속 AF(사진용). 더 빨리 크게 움직여 영상에서 초점이 흔들려 보일 수 있다
     */
    const val AF_ONCE = "once"
    const val AF_VIDEO = "video"
    const val AF_PICTURE = "picture"
    val AF_STRATEGIES = listOf(AF_ONCE, AF_VIDEO, AF_PICTURE)
    const val RESWEEP_MS = 30 * 60_000L

    /** CONTROL_AF_MODE 값 → 이름(진단용) */
    fun afModeName(m: Int?): String? = when (m) {
        null -> null
        0 -> "off"
        1 -> "auto"
        2 -> "macro"
        3 -> "continuous_video"
        4 -> "continuous_picture"
        5 -> "edof"
        else -> "unknown"
    }

    /** 지점 초점 영역의 크기(화각 너비·높이에 대한 비율) */
    const val REGION_FRACTION = 0.1

    /** 렌즈가 지원하지 않는 방식이면 auto로 찍는다 */
    fun applied(mode: String, support: FocusSupport?): String =
        if (mode in (support ?: FocusSupport.NONE).modes) mode else AUTO

    /**
     * 웹 화면 좌표(u, v, 회전 적용 뒤) → 프레임 좌표(x, y). [rotation]은 웹이 프레임을 시계 방향으로 돌린 각도(0·90·180·270).
     */
    fun displayToFrame(u: Double, v: Double, rotation: Int): Pair<Double, Double> = when (((rotation % 360) + 360) % 360) {
        90 -> v to 1 - u
        180 -> 1 - u to 1 - v
        270 -> 1 - v to u
        else -> u to v
    }

    /** 프레임 좌표 → 웹 화면 좌표(표시용). [displayToFrame]의 역 */
    fun frameToDisplay(x: Double, y: Double, rotation: Int): Pair<Double, Double> = when (((rotation % 360) + 360) % 360) {
        90 -> 1 - y to x
        180 -> 1 - x to 1 - y
        270 -> y to 1 - x
        else -> x to y
    }

    /**
     * 프레임(스트림, [streamW]×[streamH]) 좌표 → 화각(크롭 영역, [fovW]×[fovH]) 좌표. 둘 다 0~1.
     * 스트림은 화각 가운데를 자기 가로세로비로 잘라 낸 것이다(Camera2 규칙).
     */
    fun frameToFov(x: Double, y: Double, streamW: Int, streamH: Int, fovW: Int, fovH: Int): Pair<Double, Double> {
        val sa = streamW.toDouble() / streamH
        val fa = fovW.toDouble() / fovH
        return if (sa > fa) x to 0.5 + (y - 0.5) * (fa / sa) else 0.5 + (x - 0.5) * (sa / fa) to y
    }

    /**
     * 화각 좌표(0~1)의 점을 가운데로 하는 영역을 [left, top, right, bottom] 픽셀로. 화각 사각형은 ([ox], [oy])에서 [w]×[h].
     * 영역은 화각 안으로 밀어 넣는다.
     */
    fun region(fx: Double, fy: Double, ox: Int, oy: Int, w: Int, h: Int, fraction: Double = REGION_FRACTION): IntArray {
        val rw = max(1, (w * fraction).roundToInt())
        val rh = max(1, (h * fraction).roundToInt())
        val cx = ox + (fx.coerceIn(0.0, 1.0) * w).roundToInt()
        val cy = oy + (fy.coerceIn(0.0, 1.0) * h).roundToInt()
        val l = min(max(ox, cx - rw / 2), ox + w - rw)
        val t = min(max(oy, cy - rh / 2), oy + h - rh)
        return intArrayOf(l, t, l + rw, t + rh)
    }

    /** CONTROL_AF_STATE 값 → IFC-05 `focus_state` */
    fun stateName(afState: Int?): String? = when (afState) {
        null -> null
        0 -> "inactive"
        1, 3 -> "scanning"
        2 -> "focused"
        4 -> "locked"
        5 -> "not_focused"
        6 -> "unfocused"
        else -> "unknown"
    }
}

/** 파이프라인에 넘기는 초점 설정. [mode]는 렌즈 지원을 반영한 실제 방식([Focus.applied]) */
data class FocusSetting(val mode: String = Focus.AUTO, val x: Double = 0.5, val y: Double = 0.5, val af: String = Focus.AF_ONCE)
