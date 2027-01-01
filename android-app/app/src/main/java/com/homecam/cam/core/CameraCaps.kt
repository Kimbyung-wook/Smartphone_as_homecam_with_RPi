package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject

/**
 * 카메라 능력 진단(IFC-05 `camera_caps`). 분석용 큰 YUV 스트림을 더할 수 있는지 실기에서 보려는 값이다.
 * 값을 읽기만 하고 세션 구성은 바꾸지 않는다. 이 파일은 Android 없이 도는 정리만 담는다.
 */
object CameraCaps {
    /** 넷 구성 지원 여부를 물어볼 4:3 크기의 범위(가로 px)와 개수 상한. 조회 시간을 묶어 둔다 */
    const val QUERY_MIN_W = 960
    const val QUERY_MAX_W = 2560
    const val QUERY_MAX = 6
    /** 30fps 한 프레임 간격(ns). 측정 오차를 조금 봐준다 */
    private const val FRAME_30_NS = 33_340_000L

    /**
     * YUV 출력 크기 하나.
     * @property minFrameNs 그 크기의 최소 프레임 간격(ns). 기기가 주지 않거나 0이면 null
     * @property fourStreams 지금 출력 셋에 이 크기를 더한 넷 구성을 기기가 지원한다고 답했는지. 묻지 않았거나 조회 실패면 null(모름)
     */
    class Yuv(val w: Int, val h: Int, val minFrameNs: Long?, val fourStreams: Boolean? = null) {
        /** 30fps가 되는지. 최소 간격을 모르면 null */
        val fps30: Boolean? get() = minFrameNs?.let { it <= FRAME_30_NS }
    }

    /** INFO_SUPPORTED_HARDWARE_LEVEL 값의 이름. 모르는 값은 숫자 문자열, null이면 `unknown` */
    fun levelName(v: Int?): String = when (v) {
        null -> "unknown"
        0 -> "limited"
        1 -> "full"
        2 -> "legacy"
        3 -> "level_3"
        4 -> "external"
        else -> v.toString()
    }

    /** 4:3 크기만 작은 것부터 */
    fun fourThree(sizes: List<Pair<Int, Int>>): List<Pair<Int, Int>> =
        sizes.filter { (w, h) -> w > 0 && h > 0 && w * 3 == h * 4 }.distinct().sortedBy { it.first }

    /** 넷 구성을 물어볼 크기: 4:3, 분석(640x480)보다 크고 [QUERY_MIN_W]~[QUERY_MAX_W]. 작은 것부터 [QUERY_MAX]개 */
    fun queryTargets(sizes: List<Pair<Int, Int>>): List<Pair<Int, Int>> =
        fourThree(sizes).filter { it.first in QUERY_MIN_W..QUERY_MAX_W }.take(QUERY_MAX)

    /**
     * IFC-05 `camera_caps`.
     * @param threeStreams 지금 쓰는 출력 셋 구성을 기기가 지원한다고 답했는지(조회가 믿을 만한지 보는 기준). 모르면 null
     * @param error 조회가 중간에 실패했으면 까닭(예외 이름). 없으면 null
     */
    fun json(
        level: Int?, maxProc: Int?, analysisW: Int, analysisH: Int, yuv: List<Yuv>,
        threeStreams: Boolean?, queryMs: Long?, error: String?,
    ): JSONObject = JSONObject()
        .put("hardware_level", levelName(level))
        .put("max_proc_streams", maxProc ?: JSONObject.NULL)
        .put("analysis_size", JSONArray(listOf(analysisW, analysisH)))
        .put("three_streams", threeStreams ?: JSONObject.NULL)
        .put("yuv_4_3", JSONArray(yuv.map { y ->
            JSONObject()
                .put("size", JSONArray(listOf(y.w, y.h)))
                .put("min_frame_ms", y.minFrameNs?.let { Math.round(it / 100_000.0) / 10.0 } ?: JSONObject.NULL)
                .put("fps30", y.fps30 ?: JSONObject.NULL)
                .put("four_streams", y.fourStreams ?: JSONObject.NULL)
        }))
        .put("query_ms", queryMs ?: JSONObject.NULL)
        .put("error", error ?: JSONObject.NULL)
}
