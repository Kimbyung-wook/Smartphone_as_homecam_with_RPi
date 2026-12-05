package com.homecam.cam.core

import org.json.JSONObject

/**
 * 자동 시작 진단 기록(IFC-05 `last_auto_start`, PM 결정). adb 없이 자동 시작이 어느 단계에서 멈췄는지 가린다.
 * 단계: 시스템 알림 수신([trigger]) → 화면 띄우기 요청([launch]) → 화면이 받음([activityMs]) → 서비스 시작([serviceMs])
 * - [launch]: `ok`(요청함. Android는 막혀도 알려 주지 않으므로 다음 단계 시각으로 확인), `no_overlay`, `failed:<예외 이름>`
 * - [notified]: "눌러서 시작" 알림을 띄웠는지(알림 권한이 꺼져 있으면 false)
 * - [serviceReason]: 서비스를 시작한 까닭([StartReason]). 알림이나 화면의 "시작"으로 켰으면 manual
 */
data class AutoStartTrace(
    val trigger: String,
    val receivedMs: Long,
    val launch: String? = null,
    val notified: Boolean = false,
    val activityMs: Long? = null,
    val serviceMs: Long? = null,
    val serviceReason: String? = null,
) {
    /** 화면이 자동 시작 요청을 처음 받은 시각을 남긴다 */
    fun withActivity(nowMs: Long) = if (activityMs == null) copy(activityMs = nowMs) else this

    /** 이 기록 뒤 처음 시작한 서비스를 남긴다 */
    fun withService(nowMs: Long, reason: String) =
        if (serviceMs == null) copy(serviceMs = nowMs, serviceReason = reason) else this

    fun toJson(): JSONObject = JSONObject()
        .put("trigger", trigger).put("received_ms", receivedMs)
        .put("launch", launch ?: JSONObject.NULL).put("notified", notified)
        .put("activity_ms", activityMs ?: JSONObject.NULL)
        .put("service_ms", serviceMs ?: JSONObject.NULL)
        .put("service_reason", serviceReason ?: JSONObject.NULL)

    companion object {
        fun fromJson(o: JSONObject) = AutoStartTrace(
            trigger = o.getString("trigger"),
            receivedMs = o.getLong("received_ms"),
            launch = o.optStr("launch"),
            notified = o.optBoolean("notified", false),
            activityMs = o.optLongOrNull("activity_ms"),
            serviceMs = o.optLongOrNull("service_ms"),
            serviceReason = o.optStr("service_reason"),
        )

        /** 화면 띄우기 결과 문자열. 예외는 이름만 남긴다(메시지에 값이 섞일 수 있음) */
        fun launchResult(overlay: Boolean, error: Throwable?): String = when {
            !overlay -> "no_overlay"
            error != null -> "failed:${error.javaClass.simpleName}"
            else -> "ok"
        }
    }
}

/**
 * 마지막 비정상 종료(IFC-05 `last_crash`). 예외 이름과 앱 코드의 첫 위치만 남긴다. 메시지는 넣지 않는다(토큰 등이 섞일 수 있음).
 */
data class CrashRecord(val tsMs: Long, val type: String, val where: String?) {
    fun toJson(): JSONObject = JSONObject().put("ts_ms", tsMs).put("type", type).put("where", where ?: JSONObject.NULL)

    companion object {
        fun of(e: Throwable, nowMs: Long, pkg: String = "com.homecam.cam"): CrashRecord {
            var root = e
            while (root.cause != null && root.cause !== root) root = root.cause!!
            val frame = (root.stackTrace.firstOrNull { it.className.startsWith(pkg) } ?: root.stackTrace.firstOrNull())
            val where = frame?.let { "${it.className.substringAfterLast('.')}.${it.methodName}:${it.lineNumber}" }
            return CrashRecord(nowMs, root.javaClass.simpleName, where)
        }

        fun fromJson(o: JSONObject) = CrashRecord(o.getLong("ts_ms"), o.getString("type"), o.optStr("where"))
    }
}

private fun JSONObject.optStr(k: String): String? = if (isNull(k)) null else optString(k)
private fun JSONObject.optLongOrNull(k: String): Long? = if (isNull(k)) null else optLong(k)
