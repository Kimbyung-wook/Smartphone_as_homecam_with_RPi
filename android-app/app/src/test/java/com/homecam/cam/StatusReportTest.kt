package com.homecam.cam

import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.FocusSetting
import com.homecam.cam.core.FocusSupport
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.Night
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private fun JSONArray.items() = (0 until length()).map { get(it) }
private fun JSONObject.keyset() = keys().asSequence().toSet()

/** 상태 JSON(IFC-05): CamService에서 떼어 낸 뒤에도 키 순서와 값이 같은지 */
class StatusReportTest {
    /** 넣은 순서를 기억한다(안드로이드의 JSONObject는 넣은 순서로 보내지만, 시험의 org.json은 순서를 지키지 않음) */
    private class Ordered : JSONObject() {
        val order = ArrayList<String>()
        override fun put(key: String, value: Any?): JSONObject { if (key !in order) order += key; return super.put(key, value) }
    }

    /** 나누기 전(cae02ad) CamService.status()의 put 순서. 호흡 상태는 night_fps_range 뒤, 업데이트 상태는 맨 뒤 */
    private val before = listOf("ok", "app_version", "build_date", "device_model", "uptime_s", "start_reason", "last_auto_start", "last_crash",
        "battery_temp_c", "battery_pct", "plugged", "thermal_status", "storage_free_bytes", "quota_bytes", "lq_used_bytes", "hq_used_bytes",
        "lq_oldest_ms", "hq_recording", "hq_enabled", "record_audio", "call_accept", "call_enabled", "call_active", "lq_fps", "hq_fps",
        "camera_running", "hq_width", "hq_height", "lq_width", "lq_height", "fps", "device_orientation", "upright_rotation", "orientation_state",
        "orientation_source", "lens_id", "zoom", "lens_missing", "focus_mode", "focus_x", "focus_y", "focus_modes", "focus_state",
        "focus_distance_dpt", "focus_af", "focus_diag", "noise_modes", "noise_mode", "capture_diag", "camera_caps", "enc_diag", "night_active",
        "night_source", "night_lux", "night_camera_lux", "night_sensor_lux", "night_reason", "night_fps_range",
        "<breath>", "stream_fov", "breath_view", "<update>")

    private val lens = LensInfo("cam-2", "2", "back", "wide", 1.0, 8.0, isDefault = false,
        focus = FocusSupport(afRegions = 1, continuousAf = true, manualFocus = true), noiseModes = listOf("auto", "off", "fast"))

    private fun cam(audioMuted: Boolean? = true) = StatusInputs.Cam(
        hqEnabled = true, audioMuted = audioMuted, hqWidth = 1920, hqHeight = 1080, lqWidth = 640, lqHeight = 360, fps = 30,
        afState = 2, focusDistance = 1.2345f, afModeResult = 3, afRegionRequested = intArrayOf(1, 2, 3, 4, 1000), afRegionResult = null,
        afFov = intArrayOf(0, 0, 4000, 3000), cropRegion = intArrayOf(10, 20, 30, 40), zoomRatioResult = 2.0f, afTriggerMs = 1234L,
        noiseResult = 1, exposureNs = 33_333_333L, iso = 800, caps = JSONObject().put("x", 1), fpsRange = intArrayOf(10, 30),
        stabilizationDisabled = listOf("video"),
        streamFov = linkedMapOf("analysis" to floatArrayOf(0.1f, 0.2f, 0.5f, 0.6f), "lq" to floatArrayOf(0f, 0.125f, 1f, 0.75f)))

    private fun inputs(cam: StatusInputs.Cam?, cfg: CamConfig = CamConfig(), battery: Boolean = true, lc: Lenses.Choice? = Lenses.Choice(lens, 2.0, true)) = StatusInputs(
        appVersion = "9.9.9", buildDate = "2027-01-01", model = "SM-G998N", uptimeS = 42, startReason = "boot",
        lastAutoStart = JSONObject().put("a", 1), lastCrash = null,
        batteryTemp = if (battery) 315 else null, batteryLevel = if (battery) 80 else null, batteryPlugged = if (battery) 2 else null,
        thermalStatus = 1, storageFreeBytes = 5_000L, cfg = cfg, lqUsedBytes = 10L, hqUsedBytes = 20L, lqOldestMs = null,
        hqRecording = true, callEnabled = true, callActive = false, lqFps = 9.9, hqFps = 29.5, cam = cam,
        deviceOrientation = 90, uprightRotation = 180, orientationState = "steady", orientationSource = null,
        lens = lc, focus = FocusSetting("point", 0.3, 0.7, "continuous"), noiseMode = "fast",
        encDiag = JSONObject().put("lq", JSONObject.NULL), nightActive = true, nightSensorLux = 3.456f, nightCameraLux = 12.34, nightReason = "dark")

    private fun build(i: StatusInputs): Pair<JSONObject, List<String>> {
        val o = Ordered()
        var stab: List<String>? = null
        StatusReport.build(i, { j, st -> stab = st; j.put("<breath>", st.size) }, { j -> j.put("<update>", 1) }, o)
        assertTrue(stab != null)
        return o to o.order
    }

    @Test fun keyOrderSameAsBefore() {
        assertEquals(before, build(inputs(cam())).second)
        assertEquals(before, build(inputs(null, battery = false, lc = null)).second)
    }

    @Test fun valuesWithCamera() {
        val c = CamConfig()
        val (o, _) = build(inputs(cam(), c))
        assertEquals(true, o.get("ok"))
        assertEquals("9.9.9", o.get("app_version"))
        assertEquals("S21U", o.get("device_model"))
        assertEquals(42L, o.getLong("uptime_s"))
        assertEquals("boot", o.get("start_reason"))
        assertEquals(1, o.getJSONObject("last_auto_start").getInt("a"))
        assertEquals(JSONObject.NULL, o.get("last_crash"))
        assertEquals(31.5, o.getDouble("battery_temp_c"), 0.0)
        assertEquals(80, o.getInt("battery_pct"))
        assertEquals(true, o.get("plugged"))
        assertEquals(1, o.getInt("thermal_status"))
        assertEquals(c.totalQuotaBytes, o.getLong("quota_bytes"))
        assertEquals(JSONObject.NULL, o.get("lq_oldest_ms"))
        assertEquals(true, o.get("hq_enabled"))
        // 마이크를 무음으로 두었으면 녹음은 꺼짐
        assertEquals(false, o.get("record_audio"))
        assertEquals(c.callAccept, o.get("call_accept"))
        assertEquals(true, o.get("camera_running"))
        assertEquals(1920, o.getInt("hq_width")); assertEquals(360, o.getInt("lq_height")); assertEquals(30, o.getInt("fps"))
        assertEquals(90, o.getInt("device_orientation")); assertEquals(180, o.getInt("upright_rotation"))
        assertEquals("steady", o.get("orientation_state")); assertEquals(JSONObject.NULL, o.get("orientation_source"))
        assertEquals("cam-2", o.get("lens_id")); assertEquals(2.0, o.getDouble("zoom"), 0.0); assertEquals(true, o.get("lens_missing"))
        assertEquals("point", o.get("focus_mode")); assertEquals(0.3, o.getDouble("focus_x"), 0.0); assertEquals("continuous", o.get("focus_af"))
        assertEquals(listOf("auto", "point", "far"), o.getJSONArray("focus_modes").items())
        assertEquals(1.23, o.getDouble("focus_distance_dpt"), 0.0)
        val fd = o.getJSONObject("focus_diag")
        assertEquals(listOf(1, 2, 3, 4, 1000), fd.getJSONArray("af_region_requested").items())
        assertEquals(JSONObject.NULL, fd.get("af_region_result"))
        assertEquals(listOf(0, 0, 4000, 3000), fd.getJSONArray("af_fov").items())
        assertEquals(listOf(10, 20, 30, 40), fd.getJSONArray("crop_region").items())
        assertEquals(2.0, fd.getDouble("zoom_ratio"), 0.0)
        assertEquals(1234L, fd.getLong("af_trigger_ms"))
        assertEquals(setOf("af_mode", "af_region_requested", "af_region_result", "af_fov", "crop_region", "zoom_ratio", "af_trigger_ms"), fd.keyset())
        assertEquals(listOf("auto", "off", "fast"), o.getJSONArray("noise_modes").items())
        assertEquals("fast", o.get("noise_mode"))
        val cd = o.getJSONObject("capture_diag")
        assertEquals(33.3, cd.getDouble("exposure_ms"), 0.0)
        assertEquals(800, cd.getInt("iso"))
        assertEquals(setOf("noise_reduction", "exposure_ms", "iso"), cd.keyset())
        assertEquals(1, o.getJSONObject("camera_caps").getInt("x"))
        assertEquals(true, o.get("night_active"))
        assertEquals(c.nightSource, o.get("night_source"))
        val cameraV = Night.luxRounded(12.34f); val sensorV = Night.luxRounded(3.456f)
        assertEquals(cameraV!!, o.getDouble("night_camera_lux"), 0.0)
        assertEquals(sensorV!!, o.getDouble("night_sensor_lux"), 0.0)
        assertEquals(if (c.nightSource == Night.SOURCE_SENSOR) sensorV else cameraV, o.getDouble("night_lux"), 0.0)
        assertEquals("dark", o.get("night_reason"))
        assertEquals(listOf(10, 30), o.getJSONArray("night_fps_range").items())
        assertEquals(1, o.getInt("<breath>"))
        assertEquals(listOf(0.1, 0.2, 0.5, 0.6), o.getJSONObject("stream_fov").getJSONArray("analysis").items().map { (it as Number).toDouble() })
        val bv = o.getJSONObject("breath_view")
        assertEquals(setOf("lq"), bv.keyset())
        assertEquals(listOf(0.1, 0.1, 0.5, 0.8), bv.getJSONArray("lq").items().map { (it as Number).toDouble() })
    }

    @Test fun valuesWithoutCamera() {
        val c = CamConfig()
        val (o, _) = build(inputs(null, c, battery = false, lc = null))
        assertEquals(0.0, o.getDouble("battery_temp_c"), 0.0)
        assertEquals(-1, o.getInt("battery_pct"))
        assertEquals(false, o.get("plugged"))
        assertEquals(false, o.get("hq_enabled"))
        assertEquals(c.recordAudio, o.get("record_audio"))
        assertEquals(false, o.get("camera_running"))
        for (k in listOf("hq_width", "hq_height", "lq_width", "lq_height", "fps", "lens_id", "zoom", "focus_state", "focus_distance_dpt",
            "focus_diag", "capture_diag", "camera_caps", "night_fps_range", "stream_fov", "breath_view")) assertEquals(k, JSONObject.NULL, o.get(k))
        assertEquals(false, o.get("lens_missing"))
        assertEquals(listOf("auto"), o.getJSONArray("focus_modes").items())
        assertEquals(listOf("auto"), o.getJSONArray("noise_modes").items())
        assertEquals(0, o.getInt("<breath>"))
    }

    @Test fun recordAudioFollowsMicWhenCameraRuns() {
        assertEquals(true, build(inputs(cam(audioMuted = false))).first.get("record_audio"))
        // 마이크가 없으면 설정값
        val c = CamConfig()
        assertEquals(c.recordAudio, build(inputs(cam(audioMuted = null), c)).first.get("record_audio"))
    }

}

/** 분석 프레임(FrameAnalysis): 떼어 내면서 JVM에서 볼 수 있게 된 규칙 */
class FrameAnalysisTest {
    @Test fun analysesAboutTenFramesPerSecond() {
        fun count(fps: Double, seconds: Double): Int {
            var last = Long.MIN_VALUE; var n = 0
            for (i in 0 until (fps * seconds).toInt()) {
                val t = (i * 1_000_000 / fps).toLong()
                if (FrameAnalysis.skip(last, t)) continue
                last = t; n++
            }
            return n
        }
        assertEquals(100, count(30.0, 10.0))
        assertEquals(100, count(10.0, 10.0))
        assertEquals(50, count(5.0, 10.0))
    }

    @Test fun clockGoingBackDoesNotStopAnalysis() {
        assertFalse(FrameAnalysis.skip(Long.MIN_VALUE, 0))
        assertTrue(FrameAnalysis.skip(1_000_000, 1_050_000))
        assertFalse(FrameAnalysis.skip(1_000_000, 1_090_000))
        assertFalse(FrameAnalysis.skip(1_000_000, 900_000))
    }

    @Test fun breathDetectorRule() {
        val roi = listOf(0.1, 0.1, 0.5, 0.5)
        assertFalse(FrameAnalysis.forBreath(false, CamConfig(breathRoi = roi, motionEnabled = false)))
        assertTrue(FrameAnalysis.forBreath(true, CamConfig(breathRoi = roi, motionEnabled = true)))
        assertTrue(FrameAnalysis.forBreath(true, CamConfig(breathRoi = null, motionEnabled = false)))
        assertFalse(FrameAnalysis.forBreath(true, CamConfig(breathRoi = null, motionEnabled = true)))
    }

    @Test fun detectMessage() {
        val j = JSONObject(FrameAnalysis.detectJson("motion", 7, 1_700_000_000_000, 35, "ev-1"))
        assertEquals(listOf("type", "seq", "ts_ms", "level", "event_id").toSet(), j.keyset())
        assertEquals("motion", j.get("type")); assertEquals(7L, j.getLong("seq")); assertEquals(1_700_000_000_000, j.getLong("ts_ms"))
        assertEquals(35, j.getInt("level")); assertEquals("ev-1", j.get("event_id"))
        assertEquals("""{"type":"sound","seq":1,"ts_ms":2,"level":-30,"event_id":"e"}""", FrameAnalysis.detectJson("sound", 1, 2, -30, "e"))
    }
}
