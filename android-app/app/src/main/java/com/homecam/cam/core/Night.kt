package com.homecam.cam.core

/**
 * 야간 모드(IFC-07 `night_*`, 사용자 결정 2026-12-29). 어두우면 AE 범위를 가변으로 넓혀 노출을 늘리고, 노이즈 제거를 강하게 한다.
 * 촬영은 다시 시작하지 않는다(반복 요청만 다시 건다). 이 파일은 Android 없이 도는 판단만 담는다.
 */
object Night {
    const val OFF = "off"
    const val ON = "on"
    const val AUTO = "auto"
    val MODES = listOf(OFF, ON, AUTO)

    /** IFC-05 `night_reason` */
    const val REASON_OFF = "off"
    const val REASON_MANUAL = "manual"
    const val REASON_AUTO = "auto"
    const val REASON_NO_SENSOR = "no_sensor"

    /** 가변 범위 아래쪽의 최저 fps */
    const val MIN_FPS = 10

    /**
     * 야간에 쓸 AE 범위. 위쪽은 [fps], 아래쪽은 렌즈가 지원하는 범위(CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES) 중
     * 위쪽이 [fps]이고 아래쪽이 [MIN_FPS] 이상 [fps] 미만인 것 가운데 가장 낮은 값. 맞는 범위가 없으면 null(고정 범위 그대로)
     * @param available [아래, 위] 쌍 목록
     */
    fun pickRange(available: List<IntArray>, fps: Int): IntArray? =
        available.filter { it.size == 2 && it[1] == fps && it[0] in MIN_FPS until fps }
            .minByOrNull { it[0] }?.let { intArrayOf(it[0], it[1]) }

    /** 야간·설정·렌즈 지원으로 실제로 쓸 노이즈 제거. 설정이 auto면 야간에만 high, off·high를 골랐으면 그 값 */
    fun noiseMode(setting: String, active: Boolean, supported: List<String>?): String {
        val want = if (active && setting == Noise.AUTO) Noise.HIGH else setting
        return Noise.applied(want, supported)
    }

    /** 조도를 소수 한 자리로(상태 표시용) */
    fun luxRounded(lux: Float?): Double? = lux?.let { Math.round(it * 10.0) / 10.0 }
}

/**
 * 야간 모드 켜고 끄기 판단.
 * - off: 끔, on: 켬(사람이 정함)
 * - auto: 조도가 [onLux] 이하로 [holdMs] 이어지면 켜고, [offLux] 이상으로 이어지면 끈다. 둘 사이 값에서는 지금 상태를 유지한다
 *   - 조도 센서는 값이 바뀔 때만 알려 주므로, 마지막 값이 계속 그대로라고 보고 주기적으로 다시 판단한다([update]를 1초마다 부름)
 *   - 센서가 없으면 켜지 않는다(no_sensor). 아직 값이 없으면 지금 상태 그대로
 * - on에서 auto로 바꾸면 켠 상태에서 판단을 시작한다(바로 꺼지지 않고 밝음이 [holdMs] 이어져야 꺼짐)
 */
class NightSwitch {
    data class State(val active: Boolean, val reason: String)

    var active = false
        private set
    var reason = Night.REASON_OFF
        private set
    /** 지금 상태를 바꿀 조건이 처음 맞은 시각. 조건이 깨지면 null */
    private var pendingSinceMs: Long? = null

    fun update(
        nowMs: Long, mode: String, lux: Float?, hasSensor: Boolean,
        onLux: Double, offLux: Double, holdMs: Long,
    ): State {
        when (mode) {
            Night.ON -> { active = true; reason = Night.REASON_MANUAL; pendingSinceMs = null }
            Night.AUTO -> if (!hasSensor) {
                active = false; reason = Night.REASON_NO_SENSOR; pendingSinceMs = null
            } else {
                reason = Night.REASON_AUTO
                val flip = when {
                    lux == null -> false
                    active -> lux >= offLux
                    else -> lux <= onLux
                }
                if (!flip) {
                    pendingSinceMs = null
                } else {
                    val since = pendingSinceMs ?: nowMs.also { pendingSinceMs = it }
                    if (nowMs - since >= holdMs) {
                        active = !active
                        pendingSinceMs = null
                    }
                }
            }
            else -> { active = false; reason = Night.REASON_OFF; pendingSinceMs = null }
        }
        return State(active, reason)
    }
}
