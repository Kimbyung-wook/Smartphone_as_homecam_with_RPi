package com.homecam.cam.core

/**
 * 공기계 모델의 짧은 이름(사용자 요청: 앱 화면과 IFC-05 `device_model`에서 어떤 공기계인지 알아보게).
 * - `Build.MODEL` 앞부분으로 찾는다. 같은 모델의 지역판(끝 글자 N, U, B 등)을 함께 잡는다
 * - 표에 없으면 `Build.MODEL`을 그대로 쓴다. 비어 있으면 "unknown"
 */
object DeviceModel {
    private val SHORT = listOf(
        "SM-G998" to "S21U",
        "SM-N950" to "Note8",
        "SM-G950" to "S8",
    )

    fun shortName(model: String?): String {
        val m = model?.trim().orEmpty()
        if (m.isEmpty()) return "unknown"
        return SHORT.firstOrNull { m.startsWith(it.first, ignoreCase = true) }?.second ?: m
    }
}
