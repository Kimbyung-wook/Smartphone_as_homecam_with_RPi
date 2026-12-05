package com.homecam.cam.core

import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.roundToInt

/**
 * 가속도 센서 값으로 공기계 자세(세로 정방향 0, 시계 방향으로 돌린 각도 90·180·270)를 안정적으로 정한다(자동 회전).
 * - 저역 통과 필터로 흔들림을 줄인다
 * - 경계(45°)를 [HYSTERESIS_DEG]만큼 넘어야 다른 자세 후보가 된다
 * - 후보가 [stableMs] 동안 이어져야 자세를 바꾼다
 * - 누워 있으면(중력이 화면 쪽으로 쏠림) 마지막 자세를 유지한다
 * - [saved]: 지난번 실행에서 마지막으로 알았던 자세. 이번 실행에서 센서로 확인하기 전까지 이 값을 쓴다(사용자 결정)
 */
class OrientationFilter(private val stableMs: Long = 1_000, private val alpha: Float = 0.3f, saved: Int? = null) {
    private var gx = 0f
    private var gy = 0f
    private var gz = 0f
    private var primed = false
    private var candidate: Int? = null
    private var candidateSinceMs = 0L

    /** 받은 센서 값 개수 */
    var samples = 0L
        private set
    /** 마지막 값이 누운 자세였는지 */
    var flat = false
        private set

    /** 진단용 상태(IFC-05 `orientation_state`). 센서가 없는 경우(no_sensor)는 부르는 쪽이 정한다 */
    val state: String get() = when {
        samples == 0L -> "waiting"
        flat -> "flat"
        // 세워져 있지만 새 자세가 [stableMs] 이어지기를 기다리는 중(저장 값과 다른 자세 포함)
        orientation == null || !confirmed -> "waiting"
        else -> "ok"
    }

    /** 지금 확정된 자세. 아직 모르면 null */
    var orientation: Int? = saved
        private set

    /** 이번 실행에서 센서로 자세를 확인했는지. false면 [orientation]은 저장된 값 */
    var confirmed = false
        private set

    /** IFC-05 `orientation_source`: sensor | saved | null */
    val source: String? get() = when {
        orientation == null -> null
        confirmed -> "sensor"
        else -> "saved"
    }

    /** 센서 값(m/s², 기기 좌표)을 넣는다. 자세가 바뀌면 true */
    fun update(x: Float, y: Float, z: Float, nowMs: Long): Boolean {
        samples++
        if (!primed) {
            gx = x; gy = y; gz = z; primed = true
        } else {
            gx += alpha * (x - gx); gy += alpha * (y - gy); gz += alpha * (z - gz)
        }
        val raw = rawDegrees(gx, gy, gz)
        flat = raw == null
        if (raw == null) { candidate = null; return false }
        val next = quantize(raw, orientation)
        if (next == orientation) {
            candidate = null
            confirmed = true
            return false
        }
        if (next != candidate) { candidate = next; candidateSinceMs = nowMs; return false }
        if (nowMs - candidateSinceMs < stableMs) return false
        orientation = next
        confirmed = true
        candidate = null
        return true
    }

    companion object {
        const val HYSTERESIS_DEG = 15

        /** SensorEvent.timestamp(ns, elapsedRealtimeNanos 기준)를 [update]의 nowMs로 바꾼다 */
        fun eventMs(timestampNs: Long): Long = timestampNs / 1_000_000

        /**
         * Android OrientationEventListener와 같은 식. 기기가 시계 방향으로 돈 각도(0~359).
         * 누워 있으면(수평 성분이 수직 성분의 절반보다 작음) null.
         */
        fun rawDegrees(x: Float, y: Float, z: Float): Int? {
            val ax = -x; val ay = -y; val az = -z
            if ((ax * ax + ay * ay) * 4 < az * az) return null
            val angle = Math.toDegrees(atan2(-ay.toDouble(), ax.toDouble())).roundToInt()
            return ((90 - angle) % 360 + 360) % 360
        }

        /** 가장 가까운 90° 배수. 지금 자세가 있으면 그 자세 쪽 경계를 [HYSTERESIS_DEG]만큼 넓힌다. */
        fun quantize(deg: Int, current: Int?): Int {
            if (current != null && angleDiff(deg, current) <= 45 + HYSTERESIS_DEG) return current
            return ((deg + 45) / 90 % 4) * 90
        }

        private fun angleDiff(a: Int, b: Int): Int { val d = abs(a - b) % 360; return if (d > 180) 360 - d else d }

        /**
         * 영상을 똑바로 보려면 화면에서 시계 방향으로 돌릴 각도(JPEG_ORIENTATION과 같은 식).
         * 후면: (센서 방향 + 자세), 전면: (센서 방향 - 자세). 자세를 모르면 null.
         */
        fun rotation(sensorOrientation: Int, front: Boolean, device: Int?): Int? {
            if (device == null) return null
            return if (front) ((sensorOrientation - device) % 360 + 360) % 360 else (sensorOrientation + device) % 360
        }
    }
}
