package com.homecam.cam

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.media.Image
import android.os.Handler
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.LuxMeter
import com.homecam.cam.core.LuxPushGate
import com.homecam.cam.core.Night
import com.homecam.cam.core.NightSwitch
import com.homecam.cam.core.SceneLight
import com.homecam.cam.core.SensorLux
import com.homecam.cam.media.CameraPipeline

/**
 * 야간 모드(CAM-15, IFC-07 `night_*`). 1초마다 판단한다. 밝기 소스는 설정 `night_source`로 고른다
 * - camera: 촬영 중인 카메라의 노출·ISO·조리개와 화면 평균 밝기로 추정한 장면 밝기([SceneLight])
 * - sensor: 조도 센서([SensorLux]). wake-up 조도 센서가 있으면 그것을 쓴다. 화면이 꺼지면 값이 멈추는 기종이 있어(S21U 실기)
 *   화면이 꺼지거나 켜지면 값을 지우고 센서를 다시 등록해 새 첫 값을 받는다
 * 어느 쪽을 골라도 두 값을 모두 재서 상태에 낸다(비교용)
 *
 * 스레드: [start]·[stop]과 화면 리시버는 메인, 센서 콜백·[registerLight]·[evaluate]는 작업 스레드, [meterLight]는 분석 스레드,
 * [active]·[reason]·[cameraLux]·[sensorLuxValue]는 HTTP 스레드도 읽는다
 */
internal class NightControl(
    private val context: Context,
    private val cfg: () -> CamConfig,
    private val pipeline: () -> CameraPipeline?,
    private val lensChoice: () -> Lenses.Choice?,
    private val pushStatus: () -> Unit,
    /** 야간 전환 직후 이때(ms)까지 움직임 감지를 쉬게 한다 */
    private val muteMotion: (untilMs: Long) -> Unit,
    private val resetBreath: (why: String) -> Unit,
) {
    private lateinit var handler: Handler
    private val nightSwitch = NightSwitch()
    private val luxMeter = LuxMeter()
    private val luxGate = LuxPushGate()
    /** 판단에 쓰는 카메라 추정값(최근 중앙값). 모르면 null */
    @Volatile var cameraLux: Double? = null
        private set
    /** 조도 센서 값. 화면이 꺼지거나 켜지면 지우고, 멈춘 값(예전 이벤트)은 거른다([SensorLux]) */
    private val sensorLux = SensorLux()
    @Volatile private var lightSensor: Sensor? = null
    /** 화면이 바뀐 뒤 진단 로그를 한 번씩만 남기려는 표시 */
    @Volatile private var loggedStale = false
    @Volatile private var loggedArrival = false
    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(ctx: Context, i: Intent) {
            sensorLux.onScreen(i.action == Intent.ACTION_SCREEN_ON, SystemClock.elapsedRealtimeNanos())
            loggedStale = false
            // 다시 등록하면 on-change 센서는 대개 지금 값을 첫 이벤트로 보낸다(화면이 꺼진 뒤에도 값을 얻을 수 있는지 실기에서 확인)
            handler.post { registerLight("screen ${if (i.action == Intent.ACTION_SCREEN_OFF) "off" else "on"}") }
        }
    }
    @Volatile var active = false
        private set
    @Volatile var reason = Night.REASON_OFF
        private set
    private val lightListener = object : SensorEventListener {
        override fun onSensorChanged(e: SensorEvent) {
            val now = SystemClock.elapsedRealtimeNanos()
            when (sensorLux.onEvent(now, e.timestamp, e.values[0])) {
                SensorLux.Result.STALE -> if (!loggedStale) {
                    loggedStale = true
                    Log.i(TAG, "light sensor: dropped old event ${e.values[0]} (measured ${(now - e.timestamp) / 1_000_000}ms ago, before screen change)")
                }
                SensorLux.Result.VALID_AFTER_OFF -> Log.i(TAG, "light sensor: valid again with screen off (${e.values[0]} lux)")
                else -> {}
            }
            if (sensorLux.useArrivalTime && !loggedArrival) {
                loggedArrival = true
                Log.w(TAG, "light sensor: event timestamps look like a different clock, using arrival time")
            }
        }
        override fun onAccuracyChanged(s: Sensor?, a: Int) {}
    }

    /** 조도 센서의 지금 값(상태 JSON) */
    val sensorLuxValue: Float? get() = sensorLux.value

    /** 조도 센서. wake-up 조도 센서(화면이 꺼져도 깨워서 알림)가 있으면 그것을, 없으면 기본 조도 센서를 쓴다(메인 스레드) */
    fun start(handler: Handler) {
        this.handler = handler
        val sm = context.getSystemService(SensorManager::class.java)
        val wake = sm?.getDefaultSensor(Sensor.TYPE_LIGHT, true)
        Log.i(TAG, "wake-up light sensor: ${wake?.let { "${it.name} reporting=${it.reportingMode}" } ?: "none"}")
        context.registerReceiver(screenReceiver, IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_SCREEN_ON)
        })
        val light = wake ?: sm?.getDefaultSensor(Sensor.TYPE_LIGHT)
        if (light == null) {
            Log.w(TAG, "no light sensor")
            return
        }
        lightSensor = light
        Log.i(TAG, "light sensor ${light.name} wakeUp=${light.isWakeUpSensor} reporting=${light.reportingMode} max=${light.maximumRange}")
        // 시작할 때의 화면 상태로 시작한다(운영 중엔 대개 꺼져 있음). 그 전에 잰 저장 이벤트는 거른다
        sensorLux.onScreen(context.getSystemService(PowerManager::class.java).isInteractive, SystemClock.elapsedRealtimeNanos())
        registerLight("start")
    }

    /** 센서 콜백과 화면 리시버를 푼다(메인 스레드) */
    fun stop() {
        try { context.getSystemService(SensorManager::class.java)?.unregisterListener(lightListener) } catch (_: Exception) {}
        try { context.unregisterReceiver(screenReceiver) } catch (_: Exception) {}
    }

    /** 조도 센서를 (다시) 등록한다(작업 스레드) */
    private fun registerLight(why: String) {
        val light = lightSensor ?: return
        val sm = context.getSystemService(SensorManager::class.java) ?: return
        try { sm.unregisterListener(lightListener) } catch (_: Exception) {}
        val ok = sm.registerListener(lightListener, light, SensorManager.SENSOR_DELAY_NORMAL, handler)
        Log.i(TAG, "light sensor registered=$ok ($why)")
    }

    /** 분석 영상 한 장으로 장면 밝기를 추정해 [luxMeter]에 넣는다(분석 스레드). 녹화·감지에는 손대지 않는다 */
    fun meterLight(img: Image, nowMs: Long) {
        val p = pipeline() ?: return
        val m = p.meterFor(img.timestamp)
        val plane = img.planes[0]
        val y = SceneLight.meanLuma(plane.buffer, img.width, img.height, plane.rowStride, plane.pixelStride)
        luxMeter.add(nowMs, SceneLight.lux(m?.exposureNs, m?.iso, m?.boost, m?.aperture, y), LuxMeter.aeSettled(m?.aeState))
    }

    /** 촬영을 멈추면 카메라 추정값을 버린다(작업 스레드) */
    fun clearMeter() = luxMeter.clear()

    /** 야간 모드를 다시 판단하고, 바뀌었으면 촬영 요청만 바꾼다(작업 스레드) */
    fun evaluate() {
        val c = cfg()
        val now = System.currentTimeMillis()
        cameraLux = if (pipeline() == null) null else luxMeter.median(now)
        if (sensorLux.tick(SystemClock.elapsedRealtimeNanos())) {
            Log.i(TAG, "light sensor: no new event after screen on, using last value ${sensorLux.value}")
        }
        val sensor = c.nightSource == Night.SOURCE_SENSOR
        // 판단값: 고른 소스의 값. 모르면 null(지금 상태 유지)
        // - camera: 추정에 필요한 값(노출 시간·ISO)을 주지 않는 기종이면 no_sensor. 카메라가 꺼져 있으면 값 없음
        // - sensor: 조도 센서가 없으면 no_sensor. 화면이 꺼진 뒤 새 이벤트가 없으면 값 없음
        val lux = if (sensor) sensorLux.value?.toDouble() else cameraLux
        val capable = if (sensor) lightSensor != null else pipeline()?.meterCapable != false
        val st = nightSwitch.update(now, c.nightMode, lux?.toFloat(), capable, c.nightOnLux, c.nightOffLux,
            c.nightHoldSeconds * 1_000L, c.nightSource)
        val reasonChanged = st.reason != reason
        reason = st.reason
        val shown = Night.luxRounded(lux?.toFloat())
        if (st.active == active) {
            // 밝기가 뚜렷이 바뀌면(25% 이상) 10초 주기를 기다리지 않고 보낸다. 많아도 2초에 한 번
            if (reasonChanged) { pushStatus(); luxGate.sent(now, shown) }
            else if (luxGate.shouldPush(now, shown)) pushStatus()
            return
        }
        active = st.active
        val noise = Night.noiseMode(c.noiseMode, active, lensChoice()?.lens?.noiseModes)
        Log.i(TAG, "night ${if (st.active) "on" else "off"} (${st.reason}, ${c.nightSource} lux $shown), noise $noise")
        // 전환하면 노출이 몇 프레임에 걸쳐 바뀐다. 조명 변화 무시(화면 80% 이상)는 한 번에 바뀔 때만 잡으므로 잠시 쉰다.
        // 밝기 추정도 이 동안은 재지 않는다(바뀌는 중인 노출과 화면이 어긋남)
        muteMotion(now + MOTION_MUTE_MS)
        luxMeter.pauseUntil(now + MOTION_MUTE_MS)
        pipeline()?.setNight(st.active, noise)
        resetBreath("night")
        pushStatus()
        luxGate.sent(now, shown)
    }

    private companion object {
        const val TAG = "Homecam"
        /** 야간 전환 뒤 움직임 감지를 쉬는 시간 */
        const val MOTION_MUTE_MS = 3_000L
    }
}
