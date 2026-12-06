package com.homecam.cam.core

/**
 * 앱이 죽거나 서비스가 멈췄을 때 사람 손 없이 다시 살리는 감시 주기(PM 요청: 0.3.7 실기에서 비정상 종료 뒤 11시간 멈춤).
 * - 비정상 종료 직후: [AFTER_CRASH_MS] 뒤에 다시 시작한다
 * - 비정상 종료가 [CRASH_LOOP_MS] 안에 되풀이되면 [AFTER_CRASH_LOOP_MS] 뒤로 늦춘다(계속 죽는 상황에서 공기계를 혹사하지 않게)
 * - 평소: [CHECK_MS]마다 서비스가 돌고 있는지 확인한다(시스템이 프로세스를 정리한 경우 등)
 * 알람은 잠자기(Doze) 중에도 울리는 부정확 알람이라 Android가 몇 분 늦출 수 있다.
 */
object Recovery {
    const val AFTER_CRASH_MS = 10_000L
    const val AFTER_CRASH_LOOP_MS = 5 * 60_000L
    const val CRASH_LOOP_MS = 10 * 60_000L
    const val CHECK_MS = 15 * 60_000L

    /** [prevCrashMs]: 이번 직전의 비정상 종료 시각(없으면 null) */
    fun delayAfterCrash(prevCrashMs: Long?, nowMs: Long): Long =
        if (prevCrashMs != null && nowMs - prevCrashMs in 0 until CRASH_LOOP_MS) AFTER_CRASH_LOOP_MS else AFTER_CRASH_MS
}
