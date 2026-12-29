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

    /** 밝기 소스(IFC-07 `night_source`) */
    const val SOURCE_CAMERA = "camera"
    const val SOURCE_SENSOR = "sensor"
    val SOURCES = listOf(SOURCE_CAMERA, SOURCE_SENSOR)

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
 * 조도 센서 값(IFC-07 `night_source` sensor). 판단에 쓰는 값과 IFC-05 `night_sensor_lux`가 같다.
 * 시각은 모두 elapsedRealtimeNanos 기준(SensorEvent.timestamp와 같은 시계로 본다).
 *
 * 멈춘 값을 쓰지 않기
 * - 화면이 꺼지거나 켜지면 값을 지운다. 그 시각보다 먼저 잰 이벤트(SensorEvent.timestamp가 앞섬)는 버린다.
 *   on-change 센서는 다시 등록하면 Android가 저장해 둔 마지막 이벤트를 첫 이벤트로 줄 수 있고, 그 값은 화면이 꺼지기 전 것이다
 * - 화면이 꺼져 있을 때: 꺼진 뒤 잰 이벤트가 두 번 이상 오고 값이 서로 달라야 센서가 살아 있다고 보고 쓴다. 그전에는 null.
 *   꺼진 직후 진짜 새 값 하나가 오고 멈추는 기종이 있어도, 그 값 하나로 켜고 끄지 않는다
 * - 화면이 켜져 있을 때: 새 이벤트 하나면 쓴다. 화면을 켠 뒤 예전 값만 오고 [staleFallbackNs] 동안 새 이벤트가 없으면
 *   값이 그동안 바뀌지 않은 것으로 보고 그 예전 값을 쓴다(화면이 켜져 있으면 센서가 돌고, 값이 바뀌면 이벤트가 오므로)
 * - TYPE_LIGHT는 값이 바뀔 때만 이벤트가 오므로, 지우지 않은 값은 오래되어도 유효로 본다
 *
 * 시각이 이상할 때
 * - 지금보다 1초 넘게 미래인 timestamp는 믿지 않고 받은 시각으로 바꾼다
 * - 화면이 바뀐 뒤 "예전" 이벤트가 서로 다른 값으로 두 번 넘게 오면, 이 기종은 timestamp 시계가 다르다고 보고(예: 부팅 뒤 잠든 시간이 빠진 시계)
 *   그 뒤로는 받은 시각을 쓴다. 저장해 둔 이벤트를 다시 주는 것은 한 값뿐이기 때문이다
 */
class SensorLux(private val staleFallbackNs: Long = 10_000_000_000L) {
    enum class Result { ACCEPTED, STALE, WAITING, BAD, VALID_AFTER_OFF }

    @Volatile var value: Float? = null
        private set
    /** 값을 받은 시각(진단용, elapsedRealtime 기준 ns). 지우면 null */
    @Volatile var atNs: Long? = null
        private set
    /** 이 기종의 timestamp 시계를 믿지 않고 받은 시각을 쓰는지 */
    @Volatile var useArrivalTime = false
        private set
    private var screenOn = true
    private var changeNs = Long.MIN_VALUE
    private var offValues = ArrayList<Float>()
    private var aliveAfterOff = false
    private var staleValue: Float? = null
    private var staleDistinct = HashSet<Float>()

    /** 화면이 꺼지거나 켜짐. 값을 지우고 이 시각 이전 이벤트는 버린다 */
    @Synchronized
    fun onScreen(on: Boolean, nowNs: Long) {
        screenOn = on
        changeNs = nowNs
        value = null
        atNs = null
        offValues.clear()
        aliveAfterOff = false
        staleValue = null
        staleDistinct.clear()
    }

    @Synchronized
    fun onEvent(nowNs: Long, eventNs: Long, lux: Float): Result {
        if (lux.isNaN() || lux < 0f) return Result.BAD
        val ts = if (useArrivalTime || eventNs > nowNs + FUTURE_NS) nowNs else eventNs
        if (ts < changeNs) {
            staleDistinct += lux
            if (staleDistinct.size >= 2) {
                // 다시 주는 저장 이벤트는 한 값뿐이다. 서로 다른 값이 계속 "예전"으로 오면 시계가 다른 것
                useArrivalTime = true
                return onEvent(nowNs, nowNs, lux)
            }
            staleValue = lux
            return Result.STALE
        }
        if (screenOn) {
            value = lux; atNs = nowNs
            return Result.ACCEPTED
        }
        if (aliveAfterOff) {
            value = lux; atNs = nowNs
            return Result.ACCEPTED
        }
        offValues += lux
        if (offValues.size >= 2 && offValues.toSet().size >= 2) {
            aliveAfterOff = true
            value = lux; atNs = nowNs
            return Result.VALID_AFTER_OFF
        }
        return Result.WAITING
    }

    /** 1초마다 부른다. 화면이 켜진 뒤 예전 값만 오고 새 이벤트가 없으면 그 값을 쓴다. 썼으면 true */
    @Synchronized
    fun tick(nowNs: Long): Boolean {
        val v = staleValue ?: return false
        if (!screenOn || value != null || nowNs - changeNs < staleFallbackNs) return false
        value = v
        atNs = nowNs
        staleValue = null
        return true
    }

    private companion object {
        const val FUTURE_NS = 1_000_000_000L
    }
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

    /** 지난번 판단에 쓴 밝기 소스. 바뀌면 유지 시간을 처음부터 다시 센다 */
    private var lastSource: String? = null

    /**
     * @param source 밝기 소스([Night.SOURCES]). 바뀌면 유지 시간을 처음부터 센다(두 소스의 숫자가 달라 바꾸자마자 켜지거나 꺼지지 않게)
     * @param hasSensor 그 소스로 밝기를 잴 수 있는지(조도 센서가 있는지, 카메라가 노출 값을 주는지)
     */
    fun update(
        nowMs: Long, mode: String, lux: Float?, hasSensor: Boolean,
        onLux: Double, offLux: Double, holdMs: Long, source: String = Night.SOURCE_CAMERA,
    ): State {
        if (source != lastSource) {
            lastSource = source
            pendingSinceMs = null
        }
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
