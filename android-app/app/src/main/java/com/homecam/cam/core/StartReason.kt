package com.homecam.cam.core

/**
 * 서비스가 이번에 왜 시작됐는지(IFC-05 `start_reason`). adb 없이 자동 시작이 됐는지 가리려는 진단 값(PM 결정).
 * - boot: 재부팅 뒤 자동 시작(BOOT_COMPLETED)
 * - update: 앱 업데이트 뒤 자동 시작(MY_PACKAGE_REPLACED)
 * - restart: 시스템이 서비스를 다시 살림
 * - manual: 사람이 공기계 화면에서 "시작"을 누름
 */
object StartReason {
    const val BOOT = "boot"
    const val UPDATE = "update"
    const val RESTART = "restart"
    const val MANUAL = "manual"
    private val ALL = setOf(BOOT, UPDATE, RESTART, MANUAL)

    /** 모르는 값이나 null이면 manual */
    fun of(s: String?): String = if (s in ALL) s!! else MANUAL
}
