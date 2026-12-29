package com.homecam.cam.core

/**
 * 노이즈 제거 방식(IFC-07 `noise_mode`, 사용자 결정 2026-12-29). 어두운 곳의 고화질 색 노이즈를 줄이려는 설정.
 * - auto: NOISE_REDUCTION_MODE를 지정하지 않는다(TEMPLATE_RECORD 기본값). 이전과 같은 동작
 * - off: NOISE_REDUCTION_MODE_OFF
 * - high: NOISE_REDUCTION_MODE_HIGH_QUALITY
 * 렌즈가 지원하지 않는 값이면 auto로 동작한다. 바꿔도 파이프라인을 다시 만들지 않는다(반복 요청만 다시 건다).
 */
object Noise {
    const val AUTO = "auto"
    const val OFF = "off"
    const val HIGH = "high"
    val MODES = listOf(AUTO, OFF, HIGH)

    // android.hardware.camera2.CameraMetadata.NOISE_REDUCTION_MODE_* 값(단위 시험에서 Android 없이 쓰려고 숫자로 둔다)
    const val NR_OFF = 0
    const val NR_FAST = 1
    const val NR_HIGH_QUALITY = 2
    const val NR_MINIMAL = 3
    const val NR_ZERO_SHUTTER_LAG = 4

    /** 렌즈가 지원하는 값(NOISE_REDUCTION_AVAILABLE_NOISE_REDUCTION_MODES 기준). auto는 항상 넣는다 */
    fun supported(available: IntArray?): List<String> {
        val a = available?.toSet() ?: emptySet()
        return buildList {
            add(AUTO)
            if (NR_OFF in a) add(OFF)
            if (NR_HIGH_QUALITY in a) add(HIGH)
        }
    }

    /** 실제로 쓰는 값. 설정한 값을 렌즈가 지원하지 않거나 렌즈 정보가 없으면 auto */
    fun applied(setting: String, supported: List<String>?): String =
        if (supported != null && setting in supported) setting else AUTO

    /** 촬영 요청에 넣을 NOISE_REDUCTION_MODE. null이면 넣지 않는다(템플릿 기본값) */
    fun requestValue(mode: String): Int? = when (mode) {
        OFF -> NR_OFF
        HIGH -> NR_HIGH_QUALITY
        else -> null
    }

    /** CaptureResult의 NOISE_REDUCTION_MODE 이름(진단용). 모르는 값은 숫자 그대로 */
    fun resultName(v: Int?): String? = when (v) {
        null -> null
        NR_OFF -> "off"
        NR_FAST -> "fast"
        NR_HIGH_QUALITY -> "high_quality"
        NR_MINIMAL -> "minimal"
        NR_ZERO_SHUTTER_LAG -> "zero_shutter_lag"
        else -> v.toString()
    }

    /** 노출 시간(나노초)을 밀리초 소수 한 자리로. 상태 값이 프레임마다 잘게 흔들리지 않게 */
    fun exposureMs(ns: Long?): Double? = ns?.let { Math.round(it / 100_000.0) / 10.0 }
}
