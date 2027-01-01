package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject

/**
 * 공기계 앱 설정(IFC-07). 공기계가 저장하고 RPi는 전달만 한다.
 * 비밀값(토큰)은 여기에 넣지 않는다. 토큰은 [com.homecam.cam.Secrets]에 따로 둔다.
 */
data class CamConfig(
    /** 바뀔 때마다 1씩 오른다(PUT /config의 동시 수정 방지). merge로는 바꾸지 않는다. */
    val version: Int = 0,
    // 화질(CAM-03). 바꾸면 촬영 파이프라인을 다시 시작한다.
    val hqWidth: Int = 1920,
    val hqHeight: Int = 1080,
    val hqBitrate: Int = 4_000_000,
    val lqWidth: Int = 720,
    val lqHeight: Int = 480,
    val lqBitrate: Int = 500_000,
    val fps: Int = 30,
    // 렌즈(CAM-11). lensId ""는 기본 렌즈. 렌즈를 바꾸면 파이프라인을 다시 시작하고, 줌만 바꾸면 다시 시작하지 않는다.
    val lensId: String = "",
    val zoom: Double = 1.0,
    // 초점(CAM-12). auto | point | far. 지점은 저화질 프레임(회전 적용 전) 기준 0~1. 바꿔도 파이프라인을 다시 시작하지 않는다.
    val focusMode: String = Focus.AUTO,
    val focusX: Double = 0.5,
    val focusY: Double = 0.5,
    /** 지점 초점의 AF 방식([Focus.AF_STRATEGIES]). 기본 once */
    val focusAf: String = Focus.AF_ONCE,
    /** 노이즈 제거([Noise.MODES], 사용자 결정 2026-12-29). auto는 템플릿 기본값. 바꿔도 파이프라인을 다시 시작하지 않는다 */
    val noiseMode: String = Noise.AUTO,
    /**
     * 야간 모드([Night.MODES], 사용자 결정 2026-12-29). off | on | auto(조도 센서). 바꿔도 파이프라인을 다시 시작하지 않는다.
     * auto: 조도가 [nightOnLux] 이하로 [nightHoldSeconds] 이어지면 켜고, [nightOffLux] 이상으로 이어지면 끈다
     */
    val nightMode: String = Night.OFF,
    val nightOnLux: Double = 5.0,
    val nightOffLux: Double = 15.0,
    val nightHoldSeconds: Int = 30,
    /** 야간 모드 밝기 소스([Night.SOURCES], 사용자 요청 2026-12-29). camera(카메라 추정) | sensor(조도 센서). 바꿔도 촬영을 다시 시작하지 않는다 */
    val nightSource: String = Night.SOURCE_CAMERA,
    // 녹화(CAM-04, CAM-05)
    val lqSegmentSeconds: Int = 60,
    val preBufferSeconds: Int = 5,
    val postRollSeconds: Int = 10,
    val maxEventSeconds: Int = 600,
    // 보관(REC-08, STO-02/03)
    val totalQuotaGb: Double = 64.0,
    val lqQuotaGb: Double = 38.0,
    val lqRetentionDays: Int = 7,
    val minFreeGb: Double = 2.0,
    // 감지(CAM-02, CAP-05)
    val motionEnabled: Boolean = true,
    val motionSensitivity: Int = 50,
    /** 8x6 격자의 감지 영역. 왼쪽 위부터 행 순서로 '1'=감지, '0'=제외. 48글자. */
    val motionZones: String = "1".repeat(ZONE_COLS * ZONE_ROWS),
    val soundEnabled: Boolean = true,
    val soundThresholdDbfs: Double = -35.0,
    val soundMinMs: Int = 500,
    /**
     * 녹음(사용자 결정). false면 녹화(저화질·고화질)와 실시간 스트림의 소리를 무음으로 바꾼다.
     * 오디오 트랙은 그대로 두므로 파일 구조·코덱 문자열이 바뀌지 않고, 바꿔도 파이프라인을 다시 시작하지 않는다.
     * 소리 감지([soundEnabled])와 영상통화는 계속 마이크를 쓴다
     */
    val recordAudio: Boolean = true,
    /**
     * 영상통화 받기(카메라별, 사용자 결정). false면 RPi의 허용(IFC-06 `call_enabled`)과 관계없이 offer를 거절한다.
     * 꺼도 진행 중인 통화는 끊지 않고 다음 offer부터 거절한다
     */
    val callAccept: Boolean = true,
    // 동작 유지(CAM-08)
    val thermalGuard: Boolean = true,
    /**
     * 호흡수 추정(시험판, 참고용·의료기기 아님). 기본 꺼짐. 꺼져 있으면 분석도, 손떨림 보정 변경도 하지 않는다.
     * 켜면 손떨림 보정(영상·광학)을 지원하는 렌즈에서 끈다. 바꿔도 촬영을 다시 시작하지 않는다
     */
    val breathEnabled: Boolean = false,
    /** 호흡을 찾을 범위 [x, y, w, h](분석 영상 기준 0~1, 회전 전). null이면 화면 전체 */
    val breathRoi: List<Double>? = null,
    /** 호흡 측정 시험 값([BreathTune]). 바꾼 키만. null이면 모두 기본값 */
    val breathTune: Map<String, Double>? = null,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("version", version)
        put("hq_width", hqWidth); put("hq_height", hqHeight); put("hq_bitrate", hqBitrate)
        put("lq_width", lqWidth); put("lq_height", lqHeight); put("lq_bitrate", lqBitrate)
        put("fps", fps)
        put("lens_id", lensId); put("zoom", zoom)
        put("focus_mode", focusMode); put("focus_x", focusX); put("focus_y", focusY); put("focus_af", focusAf)
        put("noise_mode", noiseMode)
        put("night_mode", nightMode); put("night_on_lux", nightOnLux); put("night_off_lux", nightOffLux)
        put("night_hold_s", nightHoldSeconds); put("night_source", nightSource)
        put("lq_segment_s", lqSegmentSeconds); put("pre_buffer_s", preBufferSeconds)
        put("post_roll_s", postRollSeconds); put("max_event_s", maxEventSeconds)
        put("total_quota_gb", totalQuotaGb); put("lq_quota_gb", lqQuotaGb)
        put("lq_retention_days", lqRetentionDays); put("min_free_gb", minFreeGb)
        put("motion_enabled", motionEnabled); put("motion_sensitivity", motionSensitivity)
        put("motion_zones", motionZones)
        put("sound_enabled", soundEnabled); put("sound_threshold_dbfs", soundThresholdDbfs)
        put("sound_min_ms", soundMinMs)
        put("record_audio", recordAudio)
        put("call_accept", callAccept)
        put("thermal_guard", thermalGuard)
        put("breath_enabled", breathEnabled)
        put("breath_roi", breathRoi?.let { JSONArray(it) } ?: JSONObject.NULL)
        put("breath_tune", BreathTune.toJson(breathTune))
    }

    /** 초점 설정이 바뀌었는지(파이프라인은 그대로, 반복 요청만 다시 건다) */
    fun focusChanged(other: CamConfig): Boolean =
        focusMode != other.focusMode || focusX != other.focusX || focusY != other.focusY || focusAf != other.focusAf

    /** 촬영 파이프라인을 다시 만들어야 하는 항목이 바뀌었는지. */
    fun needsPipelineRestart(other: CamConfig): Boolean =
        hqWidth != other.hqWidth || hqHeight != other.hqHeight || hqBitrate != other.hqBitrate ||
            lqWidth != other.lqWidth || lqHeight != other.lqHeight || lqBitrate != other.lqBitrate ||
            fps != other.fps || lensId != other.lensId

    val totalQuotaBytes: Long get() = (totalQuotaGb * GB).toLong()
    val lqQuotaBytes: Long get() = (lqQuotaGb * GB).toLong()
    val hqQuotaBytes: Long get() = totalQuotaBytes - lqQuotaBytes
    val minFreeBytes: Long get() = (minFreeGb * GB).toLong()

    fun zoneMask(): BooleanArray = BooleanArray(ZONE_COLS * ZONE_ROWS) { motionZones[it] == '1' }

    /**
     * 호흡용 움직임 판정의 구역: [breathRoi]에 조금이라도 겹치는 칸. 영역이 없으면 화면 전체.
     * 감지 이벤트에 쓰는 [motionZones]와는 관계없다
     */
    fun breathZoneMask(): BooleanArray {
        val r = breathRoi ?: return BooleanArray(ZONE_COLS * ZONE_ROWS) { true }
        return BooleanArray(ZONE_COLS * ZONE_ROWS) { i ->
            val c = i % ZONE_COLS
            val row = i / ZONE_COLS
            val x0 = c.toDouble() / ZONE_COLS; val x1 = (c + 1).toDouble() / ZONE_COLS
            val y0 = row.toDouble() / ZONE_ROWS; val y1 = (row + 1).toDouble() / ZONE_ROWS
            r[0] < x1 && r[0] + r[2] > x0 && r[1] < y1 && r[1] + r[3] > y0
        }
    }

    companion object {
        const val ZONE_COLS = 8
        const val ZONE_ROWS = 6
        const val GB = 1_000_000_000.0

        /**
         * [base]에 [patch]의 필드만 덮어쓴다(PUT /config는 일부 필드만 보내도 된다).
         * 모르는 필드나 범위를 벗어난 값이 있으면 [ConfigException]을 던지고 아무것도 바꾸지 않는다.
         */
        fun merge(base: CamConfig, patch: JSONObject): CamConfig {
            var c = base
            for (key in patch.keys()) {
                c = when (key) {
                    "hq_width" -> c.copy(hqWidth = patch.int(key, 320, 3840))
                    "hq_height" -> c.copy(hqHeight = patch.int(key, 240, 2160))
                    "hq_bitrate" -> c.copy(hqBitrate = patch.int(key, 200_000, 20_000_000))
                    "lq_width" -> c.copy(lqWidth = patch.int(key, 320, 1920))
                    "lq_height" -> c.copy(lqHeight = patch.int(key, 240, 1080))
                    "lq_bitrate" -> c.copy(lqBitrate = patch.int(key, 100_000, 4_000_000))
                    "fps" -> c.copy(fps = patch.int(key, 10, 30))
                    "lens_id" -> c.copy(lensId = patch.lensId(key))
                    // 고른 렌즈의 범위 검사는 렌즈 목록을 아는 CamApi가 한다
                    "zoom" -> c.copy(zoom = patch.dbl(key, 0.1, 100.0))
                    // 렌즈가 지원하는지는 렌즈 목록을 아는 CamApi가 검사한다
                    "focus_mode" -> c.copy(focusMode = patch.focusMode(key))
                    "focus_x" -> c.copy(focusX = patch.dbl(key, 0.0, 1.0))
                    "focus_y" -> c.copy(focusY = patch.dbl(key, 0.0, 1.0))
                    "focus_af" -> c.copy(focusAf = patch.choice(key, Focus.AF_STRATEGIES, "bad_focus_af"))
                    "noise_mode" -> c.copy(noiseMode = patch.choice(key, Noise.MODES, "bad_noise_mode"))
                    "night_mode" -> c.copy(nightMode = patch.choice(key, Night.MODES, "bad_night_mode"))
                    "night_on_lux" -> c.copy(nightOnLux = patch.dbl(key, 0.0, 1000.0))
                    "night_off_lux" -> c.copy(nightOffLux = patch.dbl(key, 0.0, 2000.0))
                    "night_hold_s" -> c.copy(nightHoldSeconds = patch.int(key, 5, 600))
                    "night_source" -> c.copy(nightSource = patch.choice(key, Night.SOURCES, "bad_night_source"))
                    "lq_segment_s" -> c.copy(lqSegmentSeconds = patch.int(key, 10, 600))
                    "pre_buffer_s" -> c.copy(preBufferSeconds = patch.int(key, 0, 15))
                    "post_roll_s" -> c.copy(postRollSeconds = patch.int(key, 2, 120))
                    "max_event_s" -> c.copy(maxEventSeconds = patch.int(key, 30, 3600))
                    "total_quota_gb" -> c.copy(totalQuotaGb = patch.dbl(key, 1.0, 1000.0))
                    "lq_quota_gb" -> c.copy(lqQuotaGb = patch.dbl(key, 0.5, 1000.0))
                    "lq_retention_days" -> c.copy(lqRetentionDays = patch.int(key, 1, 365))
                    "min_free_gb" -> c.copy(minFreeGb = patch.dbl(key, 0.5, 100.0))
                    "motion_enabled" -> c.copy(motionEnabled = patch.bool(key))
                    "motion_sensitivity" -> c.copy(motionSensitivity = patch.int(key, 0, 100))
                    "motion_zones" -> c.copy(motionZones = patch.zones(key))
                    "sound_enabled" -> c.copy(soundEnabled = patch.bool(key))
                    "sound_threshold_dbfs" -> c.copy(soundThresholdDbfs = patch.dbl(key, -90.0, 0.0))
                    "sound_min_ms" -> c.copy(soundMinMs = patch.int(key, 100, 10_000))
                    "record_audio" -> c.copy(recordAudio = patch.bool(key))
                    "call_accept" -> c.copy(callAccept = patch.bool(key))
                    "thermal_guard" -> c.copy(thermalGuard = patch.bool(key))
                    "breath_enabled" -> c.copy(breathEnabled = patch.bool(key))
                    "breath_roi" -> c.copy(breathRoi = patch.roi(key))
                    // 객체 전체를 바꾼다(키별로 합치지 않음)
                    "breath_tune" -> c.copy(breathTune = BreathTune.parse(patch.opt(key)))
                    // GET 응답에만 있는 읽기 전용 값
                    "breath_tune_spec" -> throw ConfigException("bad_tune:breath_tune_spec")
                    "version" -> c // 저장된 파일에서 읽을 때만 쓴다(fromJson)
                    else -> throw ConfigException("unknown_field:$key")
                }
            }
            if (c.lqQuotaGb >= c.totalQuotaGb) throw ConfigException("lq_quota_gb_must_be_less_than_total")
            // 끄는 기준이 켜는 기준보다 커야 한다(사이 값에서 상태 유지). 한 요청에 둘 다 오면 합친 결과로 본다
            if (c.nightOffLux <= c.nightOnLux) throw ConfigException("night_lux_order")
            return c
        }

        /**
         * 저장된 설정 파일을 읽는다. 앱이 바뀌어 지금은 없는 필드가 들어 있어도 그 필드만 버리고 읽는다.
         * (PUT /config는 [merge]를 그대로 써서 모르는 필드를 거절한다.)
         */
        fun fromJson(json: JSONObject): CamConfig {
            val known = CamConfig().toJson().keys().asSequence().toSet()
            val clean = JSONObject()
            for (k in json.keys()) if (k in known) clean.put(k, json.get(k))
            // 앱이 바뀌어 저장된 시험 값이 지금 범위를 벗어나면 시험 값만 버린다(설정 전체를 잃지 않게)
            if (clean.has("breath_tune")) try { BreathTune.parse(clean.opt("breath_tune")) } catch (e: ConfigException) { clean.remove("breath_tune") }
            return merge(CamConfig(), clean).copy(version = json.optInt("version", 0))
        }

        private fun JSONObject.int(key: String, min: Int, max: Int): Int {
            val v = opt(key)
            if (v !is Number || v.toDouble() != Math.floor(v.toDouble())) throw ConfigException("not_integer:$key")
            val i = v.toInt()
            if (i < min || i > max) throw ConfigException("out_of_range:$key")
            return i
        }

        private fun JSONObject.dbl(key: String, min: Double, max: Double): Double {
            val v = opt(key) as? Number ?: throw ConfigException("not_number:$key")
            val d = v.toDouble()
            if (d.isNaN() || d < min || d > max) throw ConfigException("out_of_range:$key")
            return d
        }

        private fun JSONObject.lensId(key: String): String {
            val s = opt(key) as? String ?: throw ConfigException("not_string:$key")
            if (s.length > 64 || !s.all { it in 'a'..'z' || it in '0'..'9' || it == '.' || it == '_' || it == '-' }) {
                throw ConfigException("lens_unknown")
            }
            return s
        }

        private fun JSONObject.focusMode(key: String): String {
            val s = opt(key) as? String ?: throw ConfigException("not_string:$key")
            if (s !in Focus.MODES) throw ConfigException("bad_focus_mode")
            return s
        }

        private fun JSONObject.choice(key: String, allowed: List<String>, error: String): String {
            val s = opt(key) as? String ?: throw ConfigException("not_string:$key")
            if (s !in allowed) throw ConfigException(error)
            return s
        }

        private fun JSONObject.bool(key: String): Boolean =
            opt(key) as? Boolean ?: throw ConfigException("not_boolean:$key")

        /** null 또는 [x, y, w, h]. 0~1 안이고 너비·높이는 0.05 이상 */
        private fun JSONObject.roi(key: String): List<Double>? {
            val v = opt(key)
            if (v == null || v == JSONObject.NULL) return null
            val a = v as? JSONArray ?: throw ConfigException("bad_roi:$key")
            if (a.length() != 4) throw ConfigException("bad_roi:$key")
            val d = (0 until 4).map { (a.opt(it) as? Number)?.toDouble() ?: throw ConfigException("bad_roi:$key") }
            if (d.any { it.isNaN() || it < 0 || it > 1 } || d[2] < 0.05 || d[3] < 0.05 || d[0] + d[2] > 1 + 1e-9 || d[1] + d[3] > 1 + 1e-9) {
                throw ConfigException("bad_roi:$key")
            }
            return d
        }

        private fun JSONObject.zones(key: String): String {
            val s = opt(key) as? String ?: throw ConfigException("not_string:$key")
            if (s.length != ZONE_COLS * ZONE_ROWS || s.any { it != '0' && it != '1' }) {
                throw ConfigException("bad_zones:$key")
            }
            return s
        }
    }
}

class ConfigException(val code: String) : Exception(code)
