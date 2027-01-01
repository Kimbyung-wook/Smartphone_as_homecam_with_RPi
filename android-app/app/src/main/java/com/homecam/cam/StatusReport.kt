package com.homecam.cam

import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.DeviceModel
import com.homecam.cam.core.Focus
import com.homecam.cam.core.FocusSetting
import com.homecam.cam.core.FocusSupport
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.Night
import com.homecam.cam.core.Noise
import com.homecam.cam.core.StreamCrop
import com.homecam.cam.media.CameraPipeline
import org.json.JSONArray
import org.json.JSONObject

/**
 * 상태 JSON(IFC-05 `status`, SSE `status`)의 재료. 안드로이드에서 읽은 값만 담아, JSON은 [StatusReport.build]가 만든다
 */
internal class StatusInputs(
    val appVersion: String,
    val buildDate: String,
    /** Build.MODEL 그대로 */
    val model: String?,
    val uptimeS: Long,
    val startReason: String,
    val lastAutoStart: JSONObject?,
    val lastCrash: JSONObject?,
    /** 배터리 정보(ACTION_BATTERY_CHANGED)가 없으면 null. 온도는 0.1°C 단위 */
    val batteryTemp: Int?,
    val batteryLevel: Int?,
    val batteryPlugged: Int?,
    /** 과열 상태. Android 9(API 28)에서는 -1 */
    val thermalStatus: Int,
    val storageFreeBytes: Long,
    val cfg: CamConfig,
    val lqUsedBytes: Long,
    val hqUsedBytes: Long,
    val lqOldestMs: Long?,
    val hqRecording: Boolean,
    val callEnabled: Boolean,
    val callActive: Boolean,
    val lqFps: Double,
    val hqFps: Double,
    /** 카메라가 꺼져 있으면 null */
    val cam: Cam?,
    val deviceOrientation: Int?,
    val uprightRotation: Int?,
    val orientationState: String,
    val orientationSource: String?,
    val lens: Lenses.Choice?,
    /** 실제로 쓰는 초점 설정(렌즈가 지원하지 않으면 auto) */
    val focus: FocusSetting,
    /** 실제로 쓰는 노이즈 제거 방식 */
    val noiseMode: String,
    val encDiag: JSONObject?,
    val nightActive: Boolean,
    val nightSensorLux: Float?,
    val nightCameraLux: Double?,
    val nightReason: String,
) {
    /** 촬영 중인 파이프라인에서 읽은 값 */
    class Cam(
        val hqEnabled: Boolean,
        /** 마이크가 없으면 null */
        val audioMuted: Boolean?,
        val hqWidth: Int?, val hqHeight: Int?, val lqWidth: Int?, val lqHeight: Int?,
        val fps: Int,
        val afState: Int?,
        val focusDistance: Float?,
        val afModeResult: Int?,
        val afRegionRequested: IntArray?,
        val afRegionResult: IntArray?,
        /** left, top, right, bottom */
        val afFov: IntArray?,
        val cropRegion: IntArray?,
        val zoomRatioResult: Float?,
        val afTriggerMs: Long?,
        val noiseResult: Int?,
        val exposureNs: Long?,
        val iso: Int?,
        val caps: JSONObject?,
        val fpsRange: IntArray,
        val stabilizationDisabled: List<String>,
        val streamFov: Map<String, FloatArray>?,
    )
}

internal object StatusReport {
    /**
     * 상태 JSON. 키 순서는 IFC-05 표와 같게 둔다(시험이 고정)
     * @param breath 호흡 상태를 넣는다([BreathWorker.status])
     * @param update 업데이트 상태를 넣는다(맨 뒤)
     * @param into 채울 객체(시험에서 넣는 순서를 보려고 바꾼다)
     */
    fun build(s: StatusInputs, breath: (JSONObject, List<String>) -> Unit, update: (JSONObject) -> Unit, into: JSONObject = JSONObject()): JSONObject {
        val pp = s.cam
        val cfg = s.cfg
        return into.apply {
            put("ok", true)
            put("app_version", s.appVersion)
            put("build_date", s.buildDate)
            // 공기계 모델의 짧은 이름(예: S21U, Note8). 표에 없으면 Build.MODEL 그대로
            put("device_model", DeviceModel.shortName(s.model))
            put("uptime_s", s.uptimeS)
            put("start_reason", s.startReason)
            put("last_auto_start", s.lastAutoStart ?: JSONObject.NULL)
            put("last_crash", s.lastCrash ?: JSONObject.NULL)
            put("battery_temp_c", (s.batteryTemp ?: 0) / 10.0)
            put("battery_pct", s.batteryLevel ?: -1)
            put("plugged", (s.batteryPlugged ?: 0) != 0)
            // Android 9(API 28)에는 과열 상태 API가 없어 -1(모름). 그때 판정 근거는 battery_temp_c
            put("thermal_status", s.thermalStatus)
            put("storage_free_bytes", s.storageFreeBytes)
            put("quota_bytes", cfg.totalQuotaBytes)
            put("lq_used_bytes", s.lqUsedBytes)
            put("hq_used_bytes", s.hqUsedBytes)
            put("lq_oldest_ms", s.lqOldestMs ?: JSONObject.NULL)
            put("hq_recording", s.hqRecording)
            put("hq_enabled", pp?.hqEnabled ?: false)
            // 녹음 켜기/끄기의 실제 적용 값(IFC-07 `record_audio`). 마이크가 없으면(파이프라인 꺼짐) 설정값
            put("record_audio", pp?.audioMuted?.let { !it } ?: cfg.recordAudio)
            put("call_accept", cfg.callAccept)
            put("call_enabled", s.callEnabled)
            put("call_active", s.callActive)
            put("lq_fps", s.lqFps)
            put("hq_fps", s.hqFps)
            put("camera_running", pp != null)
            // 실제로 쓰는 크기·fps(설정한 크기를 지원하지 않으면 바뀐 값). 카메라가 꺼져 있으면 null
            put("hq_width", pp?.hqWidth ?: JSONObject.NULL)
            put("hq_height", pp?.hqHeight ?: JSONObject.NULL)
            put("lq_width", pp?.lqWidth ?: JSONObject.NULL)
            put("lq_height", pp?.lqHeight ?: JSONObject.NULL)
            put("fps", pp?.fps ?: JSONObject.NULL)
            put("device_orientation", s.deviceOrientation ?: JSONObject.NULL)
            put("upright_rotation", s.uprightRotation ?: JSONObject.NULL)
            put("orientation_state", s.orientationState)
            put("orientation_source", s.orientationSource ?: JSONObject.NULL)
            val lc = s.lens
            put("lens_id", lc?.lens?.id ?: JSONObject.NULL)
            put("zoom", lc?.zoom ?: JSONObject.NULL)
            put("lens_missing", lc?.missing ?: false)
            // 초점(CAM-12): 실제 방식(렌즈가 지원하지 않으면 auto), 지점, 지금 렌즈가 지원하는 방식, AF 상태, 초점 거리
            val fs = s.focus
            put("focus_mode", fs.mode)
            put("focus_x", fs.x)
            put("focus_y", fs.y)
            put("focus_modes", JSONArray((lc?.lens?.focus ?: FocusSupport.NONE).modes))
            put("focus_state", Focus.stateName(pp?.afState) ?: JSONObject.NULL)
            put("focus_distance_dpt", pp?.focusDistance?.let { Math.round(it * 100) / 100.0 } ?: JSONObject.NULL)
            put("focus_af", fs.af)
            put("focus_diag", focusDiag(pp))
            // 노이즈 제거: 지금 렌즈가 지원하는 값(auto는 항상)과 실제로 쓰는 값(지원하지 않으면 auto)
            put("noise_modes", JSONArray(lc?.lens?.noiseModes ?: listOf(Noise.AUTO)))
            put("noise_mode", s.noiseMode)
            put("capture_diag", captureDiag(pp))
            // 카메라 능력(지금 렌즈): 분석용 큰 스트림을 더할 수 있는지 보는 값. 촬영을 시작한 뒤 한 번 조회한다
            put("camera_caps", pp?.caps ?: JSONObject.NULL)
            put("enc_diag", s.encDiag ?: JSONObject.NULL)
            // 야간 모드: 지금 야간으로 찍는지, 마지막 조도(off여도 보임), 이유, 요청한 AE 범위
            put("night_active", s.nightActive)
            // 판단에 쓰는 값(고른 소스), 소스, 두 소스의 값(비교용). 카메라 추정값과 조도 센서는 숫자가 다르다
            val sensorV = Night.luxRounded(s.nightSensorLux)
            val cameraV = Night.luxRounded(s.nightCameraLux?.toFloat())
            put("night_source", cfg.nightSource)
            put("night_lux", (if (cfg.nightSource == Night.SOURCE_SENSOR) sensorV else cameraV) ?: JSONObject.NULL)
            put("night_camera_lux", cameraV ?: JSONObject.NULL)
            put("night_sensor_lux", sensorV ?: JSONObject.NULL)
            put("night_reason", s.nightReason)
            put("night_fps_range", pp?.fpsRange?.let { JSONArray(it.toList()) } ?: JSONObject.NULL)
            // 호흡수 추정(관리자용): 상태, 처리 시간(0.1초 분석 한 번), 바쁜 비율, 건너뛴 프레임, 끈 손떨림 보정
            breath(this, pp?.stabilizationDisabled ?: emptyList())
            // 스트림마다 화각 중 쓰는 영역(계산값). 호흡 점을 실시간 영상 위에 그릴 때 쓴다
            val fov = pp?.streamFov
            fun arr4(r: FloatArray) = JSONArray(r.map { Math.round(it * 10_000) / 10_000.0 })
            put("stream_fov", fov?.let { m -> JSONObject().also { o -> m.forEach { (k, r) -> o.put(k, arr4(r)) } } } ?: JSONObject.NULL)
            // 분석 영상(0~1)이 저화질·고화질 영상 안의 어느 사각형인지(그 영상 기준 0~1). stream_fov에서 계산
            put("breath_view", fov?.get("analysis")?.let { a ->
                JSONObject().also { o -> fov.forEach { (k, r) -> if (k != "analysis") o.put(k, arr4(StreamCrop.viewIn(a, r))) } }
            } ?: JSONObject.NULL)
            update(this)
        }
    }

    /** 초점 진단(IFC-05 `focus_diag`). 카메라가 꺼져 있으면 null */
    fun focusDiag(p: StatusInputs.Cam?): Any {
        p ?: return JSONObject.NULL
        fun arr(v: IntArray?) = v?.let { JSONArray(it.toList()) } ?: JSONObject.NULL
        return JSONObject()
            .put("af_mode", Focus.afModeName(p.afModeResult) ?: JSONObject.NULL)
            .put("af_region_requested", arr(p.afRegionRequested))
            .put("af_region_result", arr(p.afRegionResult))
            .put("af_fov", arr(p.afFov))
            .put("crop_region", arr(p.cropRegion))
            .put("zoom_ratio", p.zoomRatioResult?.toDouble() ?: JSONObject.NULL)
            .put("af_trigger_ms", p.afTriggerMs ?: JSONObject.NULL)
    }

    /**
     * 촬영 진단(IFC-05 `capture_diag`): 카메라가 실제로 쓴 노이즈 제거 방식, 노출 시간(ms), ISO. 카메라가 꺼져 있으면 null.
     * 어두운 곳에서 fps를 낮추면 노출이 정말 길어지는지 보려는 값. 프레임마다 바뀌므로 상태 주기(10초)에만 실린다
     */
    fun captureDiag(p: StatusInputs.Cam?): Any {
        p ?: return JSONObject.NULL
        return JSONObject()
            .put("noise_reduction", Noise.resultName(p.noiseResult) ?: JSONObject.NULL)
            .put("exposure_ms", Noise.exposureMs(p.exposureNs) ?: JSONObject.NULL)
            .put("iso", p.iso ?: JSONObject.NULL)
    }
}

/** 촬영 중인 파이프라인의 값을 한 번에 읽는다(상태 JSON) */
internal fun CameraPipeline.statusCam(): StatusInputs.Cam {
    fun rect(r: android.graphics.Rect?) = r?.let { intArrayOf(it.left, it.top, it.right, it.bottom) }
    return StatusInputs.Cam(
        hqEnabled = hq != null,
        audioMuted = audio?.muted,
        hqWidth = hqSize?.width, hqHeight = hqSize?.height, lqWidth = lqSize?.width, lqHeight = lqSize?.height,
        fps = fps,
        afState = afState,
        focusDistance = focusDistance,
        afModeResult = afModeResult,
        afRegionRequested = afRegionRequested,
        afRegionResult = afRegionResult,
        afFov = rect(afFov),
        cropRegion = rect(cropResult),
        zoomRatioResult = zoomRatioResult,
        afTriggerMs = afTriggerMs,
        noiseResult = noiseResult,
        exposureNs = exposureNs,
        iso = iso,
        caps = caps,
        fpsRange = fpsRange,
        stabilizationDisabled = stabilizationDisabled,
        streamFov = streamFov(),
    )
}
