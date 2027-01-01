package com.homecam.cam

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Handler
import android.util.Log
import com.homecam.cam.core.OrientationFilter
import com.homecam.cam.media.CameraPipeline

/**
 * 공기계 자세(자동 회전). 가속도 센서를 느리게(5Hz, 0.5초 묶어 받기) 읽는다.
 * - 등록·해제는 메인 스레드, 센서 콜백과 [rotationChanged]는 작업 스레드, [deviceOrientation]·[state]·[source]는 HTTP 스레드도 읽는다
 */
internal class OrientationWatch(
    private val context: Context,
    /** 자세가 바뀌면(작업 스레드) */
    private val onChanged: () -> Unit,
) {
    private lateinit var orientation: OrientationFilter
    private lateinit var secrets: Secrets
    @Volatile var deviceOrientation: Int? = null
        private set
    @Volatile var state = "waiting"
        private set
    private var lastRotation: Int? = null

    private val listener = object : SensorEventListener {
        override fun onSensorChanged(e: SensorEvent) {
// 유지 시간은 센서가 잰 시각으로 센다. 묶음이 도착한 시각으로 세면 확정이 다음 묶음까지 늦어진다
            val changed = orientation.update(e.values[0], e.values[1], e.values[2], OrientationFilter.eventMs(e.timestamp))
            val st = orientation.state
            if (st != state) {
                Log.i(TAG, "orientation state $state -> $st")
                state = st
            }
            if (changed) {
                deviceOrientation = orientation.orientation
                Log.i(TAG, "device orientation ${orientation.orientation}")
                // 다시 시작하거나 업데이트한 뒤 누워 있어도 이 값을 쓴다(사용자 결정)
                orientation.orientation?.let { secrets.lastOrientation = it }
                onChanged()
            }
        }
        override fun onAccuracyChanged(s: Sensor?, a: Int) {}
    }

    /** 센서 판정의 근거(IFC-05 `orientation_source`). 시작 전이면 null */
    val source: String? get() = if (::orientation.isInitialized) orientation.source else null

    /** 메인 스레드. 센서 콜백은 [handler]에서 돈다 */
    fun start(secrets: Secrets, handler: Handler) {
        this.secrets = secrets
        val saved = secrets.lastOrientation
        orientation = OrientationFilter(saved = saved)
        deviceOrientation = saved
        if (saved != null) Log.i(TAG, "device orientation $saved (saved)")
        val sm = context.getSystemService(SensorManager::class.java)
        val acc = sm?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        if (acc == null) {
            Log.w(TAG, "no accelerometer, rotation stays unknown")
            state = "no_sensor"
            return
        }
        val ok = sm.registerListener(listener, acc, PERIOD_US, BATCH_US, handler)
        Log.i(TAG, "accelerometer ${acc.name} registered=$ok fifo=${acc.fifoMaxEventCount}")
        if (!ok) state = "no_sensor"
    }

    fun stop() {
        try { context.getSystemService(SensorManager::class.java)?.unregisterListener(listener) } catch (_: Exception) {}
    }

    /** 자동 회전에 쓰는 값. 지금 렌즈의 센서 방향과 전면 여부를 반영한다 */
    fun rotation(p: CameraPipeline?): Int? {
        p ?: return null
        return OrientationFilter.rotation(p.sensorOrientation, p.isFront, deviceOrientation)
    }

    /** 회전 값이 지난번과 다른지(작업 스레드). 다르면 지금 값을 기억한다 */
    fun rotationChanged(p: CameraPipeline?): Boolean {
        val r = rotation(p)
        if (r == lastRotation) return false
        lastRotation = r
        return true
    }

    private companion object {
        const val TAG = "Homecam"
        const val PERIOD_US = 200_000
        const val BATCH_US = 500_000
    }
}
