package com.homecam.cam

import com.homecam.cam.core.AutoStartTrace
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.CrashRecord
import com.homecam.cam.core.ConfigException
import com.homecam.cam.core.DetectThrottle
import com.homecam.cam.core.EventTracker
import com.homecam.cam.core.MotionDetector
import com.homecam.cam.core.Packet
import com.homecam.cam.core.PreBuffer
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recording
import com.homecam.cam.core.RecordingIndex
import com.homecam.cam.core.Retention
import com.homecam.cam.core.SoundDetector
import com.homecam.cam.core.StartReason
import com.homecam.cam.core.ThermalGuard
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.nio.file.Files
import kotlin.math.PI
import kotlin.math.sin

class ConfigTest {
    @Test fun defaultsMatchRequirements() {
        val c = CamConfig()
        assertEquals(64.0, c.totalQuotaGb, 0.0) // REC-08 기본 64GB
        assertEquals(7, c.lqRetentionDays) // REC-08 저화질 기본 7일
        assertEquals(26_000_000_000L, c.hqQuotaBytes)
        assertEquals(720, c.lqWidth) // 저화질 기본 720x480(PM 결정)
        assertEquals(480, c.lqHeight)
    }

    @Test fun roundTripAndPartialMerge() {
        val c = CamConfig.fromJson(CamConfig().toJson())
        assertEquals(CamConfig(), c)
        assertEquals(5, CamConfig.fromJson(CamConfig(version = 5).toJson()).version)
        val m = CamConfig.merge(c, JSONObject("""{"motion_sensitivity":80,"total_quota_gb":128}"""))
        assertEquals(80, m.motionSensitivity)
        assertEquals(128.0, m.totalQuotaGb, 0.0)
        assertEquals(c.lqRetentionDays, m.lqRetentionDays)
    }

    @Test fun recordAudioDefaultOnAndToggles() {
        val c = CamConfig()
        assertTrue(c.recordAudio)
        assertEquals(true, c.toJson().getBoolean("record_audio"))
        val off = CamConfig.merge(c, JSONObject("""{"record_audio":false}"""))
        assertFalse(off.recordAudio)
        // 소리 감지 설정과는 따로 움직인다
        assertTrue(off.soundEnabled)
        // 바꿔도 파이프라인을 다시 시작하지 않는다
        assertFalse(c.needsPipelineRestart(off))
        assertFalse(CamConfig.fromJson(off.toJson()).recordAudio)
        // 예전 파일(필드 없음)은 켬
        assertTrue(CamConfig.fromJson(JSONObject("""{"version":3}""")).recordAudio)
        try {
            CamConfig.merge(c, JSONObject("""{"record_audio":"no"}"""))
            fail("accepted string")
        } catch (e: ConfigException) {
            assertEquals("not_boolean:record_audio", e.code)
        }
    }

    @Test fun callAcceptDefaultOnAndToggles() {
        val c = CamConfig()
        assertTrue(c.callAccept)
        assertEquals(true, c.toJson().getBoolean("call_accept"))
        val off = CamConfig.merge(c, JSONObject("""{"call_accept":false}"""))
        assertFalse(off.callAccept)
        assertFalse(c.needsPipelineRestart(off))
        assertFalse(CamConfig.fromJson(off.toJson()).callAccept)
        // 예전 파일(필드 없음)은 켬
        assertTrue(CamConfig.fromJson(JSONObject("""{"version":3}""")).callAccept)
        try {
            CamConfig.merge(c, JSONObject("""{"call_accept":1}"""))
            fail("accepted number")
        } catch (e: ConfigException) {
            assertEquals("not_boolean:call_accept", e.code)
        }
    }

    @Test fun noiseModeConfig() {
        val c = CamConfig()
        assertEquals("auto", c.noiseMode)
        assertEquals("auto", c.toJson().getString("noise_mode"))
        val high = CamConfig.merge(c, JSONObject("""{"noise_mode":"high"}"""))
        assertEquals("high", high.noiseMode)
        // 파이프라인을 다시 만들지 않는다
        assertFalse(c.needsPipelineRestart(high))
        assertEquals("high", CamConfig.fromJson(high.toJson()).noiseMode)
        // 예전 파일(필드 없음)은 auto
        assertEquals("auto", CamConfig.fromJson(JSONObject("""{"version":3}""")).noiseMode)
        for ((body, code) in listOf("""{"noise_mode":"fast"}""" to "bad_noise_mode", """{"noise_mode":1}""" to "not_string:noise_mode")) {
            try {
                CamConfig.merge(c, JSONObject(body))
                fail("accepted $body")
            } catch (e: ConfigException) {
                assertEquals(code, e.code)
            }
        }
    }

    @Test fun nightConfig() {
        val c = CamConfig()
        assertEquals("off", c.nightMode)
        assertEquals(5.0, c.nightOnLux, 0.0)
        assertEquals(15.0, c.nightOffLux, 0.0)
        assertEquals(30, c.nightHoldSeconds)
        // 예전 파일(값 없음)은 기본값
        val old = CamConfig.fromJson(JSONObject("""{"version":3}"""))
        assertEquals("off", old.nightMode)
        assertEquals(30, old.nightHoldSeconds)
        val auto = CamConfig.merge(c, JSONObject("""{"night_mode":"auto","night_on_lux":2,"night_off_lux":8.5,"night_hold_s":60}"""))
        assertEquals("auto", auto.nightMode)
        assertEquals(8.5, auto.nightOffLux, 0.0)
        // 촬영을 다시 시작하지 않는다
        assertFalse(c.needsPipelineRestart(auto))
        assertEquals(auto, CamConfig.fromJson(auto.toJson()).copy(version = auto.version))
        // 한 요청에 둘 다 오면 합친 결과로 판단: 기존 off 15보다 큰 on 20도 off 30과 함께면 받는다
        assertEquals(20.0, CamConfig.merge(c, JSONObject("""{"night_on_lux":20,"night_off_lux":30}""")).nightOnLux, 0.0)
        for ((body, code) in listOf(
            """{"night_mode":"dark"}""" to "bad_night_mode",
            """{"night_on_lux":20}""" to "night_lux_order",
            """{"night_on_lux":10,"night_off_lux":10}""" to "night_lux_order",
            """{"night_on_lux":-1}""" to "out_of_range:night_on_lux",
            """{"night_off_lux":2001}""" to "out_of_range:night_off_lux",
            """{"night_hold_s":4}""" to "out_of_range:night_hold_s",
            """{"night_hold_s":5.5}""" to "not_integer:night_hold_s",
        )) {
            try {
                CamConfig.merge(c, JSONObject(body))
                fail("accepted $body")
            } catch (e: ConfigException) {
                assertEquals(body, code, e.code)
            }
        }
    }

    @Test fun nightSwitchAuto() {
        val s = com.homecam.cam.core.NightSwitch()
        fun u(t: Long, lux: Float?, mode: String = "auto", sensor: Boolean = true) =
            s.update(t * 1000, mode, lux, sensor, 5.0, 15.0, 30_000)
        // 아직 값이 없으면 그대로(꺼짐)
        assertFalse(u(0, null).active)
        assertEquals("auto", s.reason)
        // 어두워도 30초가 이어져야 켬
        assertFalse(u(1, 3f).active)
        assertFalse(u(30, 3f).active)
        // 잠깐 밝아지면(불빛이 스침) 처음부터 다시 센다
        assertFalse(u(20, 50f).active)
        assertFalse(u(21, 3f).active)
        assertFalse(u(50, 3f).active)
        assertTrue(u(51, 4.9f).active)
        // 기준 사이(5~15)에서는 켠 상태 유지
        assertTrue(u(100, 10f).active)
        assertTrue(u(1000, 10f).active)
        // 밝음(15 이상)이 30초 이어지면 끔. 이벤트가 없어도 마지막 값으로 판단한다
        assertTrue(u(1001, 15f).active)
        assertTrue(u(1030, 15f).active)
        assertFalse(u(1031, 15f).active)
        // 꺼진 뒤 기준 사이 값이면 꺼진 상태 유지
        assertFalse(u(2000, 10f).active)
        assertFalse(u(3000, 10f).active)
    }

    @Test fun nightSwitchModes() {
        val s = com.homecam.cam.core.NightSwitch()
        fun u(t: Long, mode: String, lux: Float? = 100f, sensor: Boolean = true) =
            s.update(t * 1000, mode, lux, sensor, 5.0, 15.0, 30_000)
        assertEquals(com.homecam.cam.core.NightSwitch.State(false, "off"), u(0, "off", 0f))
        assertEquals(com.homecam.cam.core.NightSwitch.State(true, "manual"), u(1, "on"))
        // on에서 auto로: 켠 상태에서 시작, 밝음이 이어져야 꺼짐
        assertTrue(u(2, "auto").active)
        assertFalse(u(32, "auto").active)
        // 센서가 없으면 auto에서도 켜지 않는다
        assertEquals(com.homecam.cam.core.NightSwitch.State(false, "no_sensor"), u(40, "auto", 0f, sensor = false))
        assertFalse(u(100, "auto", 0f, sensor = false).active)
        // on은 센서와 관계없이 켬
        assertTrue(u(101, "on", null, sensor = false).active)
        assertFalse(u(102, "off").active)
    }

    /**
     * 카메라 흉내: 장면 밝기 [lux]를 18% 회색 목표로 맞추되 노출 시간은 [tMaxS], ISO는 50~[isoMax] 안에서만 바꾼다.
     * 한계에 닿으면 화면이 그만큼 어둡다. 돌려주는 값: (노출 ns, ISO, 휘도 평균 0~255 정수)
     */
    private fun simCamera(lux: Double, tMaxS: Double, isoMax: Int = 3200, n: Double = 1.8): Triple<Long, Int, Double> {
        val sl = com.homecam.cam.core.SceneLight
        val tsNeeded = n * n * 100 * 2.5 / lux // 목표 밝기에 필요한 t × S
        val t = minOf(tMaxS, tsNeeded / 100)
        val s = (tsNeeded / t).coerceIn(50.0, isoMax.toDouble()).toInt()
        val lin = 0.18 * (t * s) / tsNeeded
        return Triple((t * 1e9).toLong(), s, Math.round(sl.gamma(lin)).toDouble())
    }

    @Test fun sceneLightFormula() {
        val sl = com.homecam.cam.core.SceneLight
        // f/1.8, 1/30초, ISO 3200, 화면이 18% 회색: EV100 = log2(3.24×30) − log2(32) ≈ 1.6, lux ≈ 2.5 × 2^1.6 ≈ 7.6
        val lux = sl.lux(33_333_333L, 3200, null, 1.8, sl.gamma(0.18))!!
        assertEquals(7.6, lux, 0.1)
        // 화면이 절반 밝기(선형)면 추정도 절반
        assertEquals(lux / 2, sl.lux(33_333_333L, 3200, null, 1.8, sl.gamma(0.09))!!, 0.05)
        // POST_RAW_SENSITIVITY_BOOST 200 = 감도 2배 → 절반
        assertEquals(lux / 2, sl.lux(33_333_333L, 3200, 200, 1.8, sl.gamma(0.18))!!, 0.05)
        // 조리개를 모르면 f/1.8로 본다
        assertEquals(lux, sl.lux(33_333_333L, 3200, null, null, sl.gamma(0.18))!!, 0.01)
        // 필요한 값이 없으면 null
        assertNull(sl.lux(null, 3200, null, 1.8, 100.0))
        assertNull(sl.lux(33_333_333L, null, null, 1.8, 100.0))
        assertNull(sl.lux(33_333_333L, 3200, null, 1.8, null))
        // 감마 왕복
        assertEquals(0.18, sl.linear(sl.gamma(0.18)), 1e-9)
    }

    @Test fun sceneLightSameWithNightExposure() {
        val sl = com.homecam.cam.core.SceneLight
        // 낮(1/30초까지)과 야간(1/10초까지) 노출로 같은 장면을 재면 거의 같은 값이어야 켜짐·꺼짐을 되풀이하지 않는다
        for (lux in listOf(0.5, 2.0, 4.9, 5.0, 10.0, 15.0, 50.0, 300.0)) {
            val (dt, ds, dy) = simCamera(lux, 1 / 30.0)
            val (nt, ns, ny) = simCamera(lux, 1 / 10.0)
            val day = sl.lux(dt, ds, null, 1.8, dy)!!
            val night = sl.lux(nt, ns, null, 1.8, ny)!!
            assertEquals("lux $lux day", lux, day, lux * 0.06)
            assertEquals("lux $lux night", lux, night, lux * 0.06)
        }
    }

    @Test fun nightFeedbackDoesNotOscillate() {
        val sl = com.homecam.cam.core.SceneLight
        // 켜는 기준(5) 바로 아래 장면: 한 번 켜지고, 야간 노출로 바뀐 뒤에도 꺼지지 않는다
        for ((lux, expectOn) in listOf(4.6 to true, 14.0 to false, 16.5 to false)) {
            val s = com.homecam.cam.core.NightSwitch()
            val meter = com.homecam.cam.core.LuxMeter()
            var flips = 0
            var active = false
            for (sec in 0 until 600) {
                // 1초에 10장
                for (k in 0 until 10) {
                    val (t, iso, y) = simCamera(lux, if (active) 1 / 10.0 else 1 / 30.0)
                    meter.add(sec * 1000L + k * 100, sl.lux(t, iso, null, 1.8, y), true)
                }
                val now = sec * 1000L + 999
                val st = s.update(now, "auto", meter.median(now)?.toFloat(), true, 5.0, 15.0, 30_000)
                if (st.active != active) {
                    flips++
                    active = st.active
                    meter.pauseUntil(now + 3_000)
                }
            }
            assertEquals("lux $lux", if (expectOn) 1 else 0, flips)
            assertEquals("lux $lux", expectOn, active)
        }
    }

    @Test fun luxMeterMedianAndExclusions() {
        val m = com.homecam.cam.core.LuxMeter(windowMs = 3_000, minSamples = 5)
        // 표본이 모자라면 모름
        repeat(4) { m.add(it * 100L, 10.0, true) }
        assertNull(m.median(400))
        // 불빛이 스친 한 장은 중앙값이 거른다
        m.add(500, 500.0, true)
        m.add(600, 10.0, true)
        assertEquals(10.0, m.median(600)!!, 0.0)
        // AE가 찾는 중인 프레임은 넣지 않는다
        repeat(10) { m.add(700L + it, 999.0, false) }
        assertEquals(10.0, m.median(800)!!, 0.0)
        // 3초가 지난 값은 빠진다
        assertNull(m.median(5_000))
        // 전환 직후는 재지 않고 그 전 값도 버린다
        repeat(5) { m.add(6_000L + it * 100, 20.0, true) }
        m.pauseUntil(9_000)
        assertNull(m.median(7_000))
        repeat(5) { m.add(8_000L + it * 100, 20.0, true) }
        assertNull(m.median(8_500))
        repeat(5) { m.add(9_000L + it * 100, 30.0, true) }
        assertEquals(30.0, m.median(9_500)!!, 0.0)
        assertTrue(com.homecam.cam.core.LuxMeter.aeSettled(2))
        assertTrue(com.homecam.cam.core.LuxMeter.aeSettled(4)) // 플래시 필요(노출 한계): 값은 쓴다
        assertTrue(com.homecam.cam.core.LuxMeter.aeSettled(null))
        assertFalse(com.homecam.cam.core.LuxMeter.aeSettled(1))
    }

    @Test fun luxPushGate() {
        val g = com.homecam.cam.core.LuxPushGate()
        g.sent(0, 10.0)
        // 25% 미만 변화는 보내지 않음
        assertFalse(g.shouldPush(5_000, 12.0))
        // 25% 이상이면 보냄, 2초 안에는 다시 보내지 않음
        assertTrue(g.shouldPush(5_000, 13.0))
        assertFalse(g.shouldPush(6_000, 30.0))
        assertTrue(g.shouldPush(7_000, 30.0))
        // 아주 어두울 때는 기준이 최소 1 lux(0.25 lux 이상 바뀌어야 함): 0.2 → 0.4는 보내지 않음
        g.sent(10_000, 0.2)
        assertFalse(g.shouldPush(13_000, 0.4))
        assertTrue(g.shouldPush(13_000, 0.6))
        // 값이 생기거나 없어지면 보냄
        assertTrue(g.shouldPush(16_000, null))
        assertFalse(g.shouldPush(19_000, null))
        assertTrue(g.shouldPush(21_000, 3.0))
    }

    @Test fun meanLumaSamplesGrid() {
        val sl = com.homecam.cam.core.SceneLight
        val w = 640; val h = 480; val stride = 704
        val buf = java.nio.ByteBuffer.allocate(stride * h)
        for (y in 0 until h) for (x in 0 until w) buf.put(y * stride + x, (if (x < w / 2) 40 else 200).toByte())
        assertEquals(120.0, sl.meanLuma(buf, w, h, stride, 1)!!, 0.0)
        assertEquals(0, buf.position())
    }

    @Test fun breathConfig() {
        val c = CamConfig()
        // 기본은 꺼짐, 범위 없음(화면 전체)
        assertFalse(c.breathEnabled)
        assertNull(c.breathRoi)
        assertTrue(c.toJson().isNull("breath_roi"))
        assertEquals(c, CamConfig.fromJson(c.toJson()))
        val on = CamConfig.merge(c, JSONObject("""{"breath_enabled":true,"breath_roi":[0.2,0.1,0.5,0.6]}"""))
        assertTrue(on.breathEnabled)
        assertEquals(listOf(0.2, 0.1, 0.5, 0.6), on.breathRoi)
        assertEquals(on.copy(version = 0), CamConfig.fromJson(on.toJson()).copy(version = 0))
        assertNull(CamConfig.merge(on, JSONObject("""{"breath_roi":null}""")).breathRoi)
        // 호흡 설정은 촬영을 다시 시작하지 않는다
        assertFalse(c.needsPipelineRestart(on))
        for (bad in listOf("[0.2,0.1,0.5]", "[0.6,0.1,0.5,0.5]", "[0.1,0.1,0.01,0.5]", "[-0.1,0,0.5,0.5]", "\"all\"", "[0,0,\"a\",1]")) {
            try {
                CamConfig.merge(c, JSONObject("""{"breath_roi":$bad}"""))
                fail(bad)
            } catch (e: ConfigException) {
                assertEquals("bad_roi:breath_roi", e.code)
            }
        }
    }

    @Test fun nightSourceConfig() {
        val c = CamConfig()
        assertEquals("camera", c.nightSource)
        assertEquals("camera", CamConfig.fromJson(JSONObject("""{"version":3}""")).nightSource)
        val s = CamConfig.merge(c, JSONObject("""{"night_source":"sensor"}"""))
        assertEquals("sensor", s.nightSource)
        assertFalse(c.needsPipelineRestart(s))
        assertEquals("sensor", CamConfig.fromJson(s.toJson()).nightSource)
        for ((body, code) in listOf("""{"night_source":"light"}""" to "bad_night_source", """{"night_source":1}""" to "not_string:night_source")) {
            try {
                CamConfig.merge(c, JSONObject(body))
                fail("accepted $body")
            } catch (e: ConfigException) {
                assertEquals(code, e.code)
            }
        }
    }

    @Test fun nightSwitchBySourceAndHoldRestart() {
        val s = com.homecam.cam.core.NightSwitch()
        fun u(t: Long, lux: Float?, source: String, sensor: Boolean = true) =
            s.update(t * 1000, "auto", lux, sensor, 5.0, 15.0, 30_000, source)
        // 조도 센서 소스로 판단: 어두움 30초 → 켬
        assertFalse(u(0, 2f, "sensor").active)
        assertTrue(u(30, 2f, "sensor").active)
        // 화면이 꺼져 센서 값이 없으면(null) 지금 상태 유지. 오래 없어도 끄지 않는다
        assertTrue(u(31, null, "sensor").active)
        assertTrue(u(500, null, "sensor").active)
        // 카메라 소스로 바꿈: 카메라 값이 밝아도 유지 시간을 처음부터 센다
        assertTrue(u(501, 40f, "camera").active)
        assertTrue(u(530, 40f, "camera").active)
        assertFalse(u(531, 40f, "camera").active)
        // 밝음이 29초 이어진 뒤 소스를 바꾸면 다시 0부터 센다(바꾸자마자 바뀌지 않음)
        assertFalse(u(600, 1f, "camera").active)
        assertFalse(u(629, 1f, "camera").active)
        assertFalse(u(630, 1f, "sensor").active)
        assertFalse(u(659, 1f, "sensor").active)
        assertTrue(u(660, 1f, "sensor").active)
        // 조도 센서가 없는 기종은 sensor에서 no_sensor
        assertEquals(com.homecam.cam.core.NightSwitch.State(false, "no_sensor"), u(700, 1f, "sensor", sensor = false))
    }

    private val S = 1_000_000_000L

    @Test fun sensorLuxDropsReplayedOldValue() {
        val v = com.homecam.cam.core.SensorLux()
        // 화면이 켜진 동안의 값(시각 100초)
        v.onScreen(true, 0)
        assertEquals(com.homecam.cam.core.SensorLux.Result.ACCEPTED, v.onEvent(100 * S, 100 * S, 5f))
        // 화면 꺼짐(200초) → 값을 지움. 다시 등록하자 저장된 예전 이벤트(100초에 잰 5)가 다시 옴 → 버림
        v.onScreen(false, 200 * S)
        assertNull(v.value)
        assertEquals(com.homecam.cam.core.SensorLux.Result.STALE, v.onEvent(200 * S + 5_000_000, 100 * S, 5f))
        assertNull(v.value)
        // 꺼진 뒤 잰 이벤트 하나로는 아직 쓰지 않음(그 뒤로 멈추는 기종 대비)
        assertEquals(com.homecam.cam.core.SensorLux.Result.WAITING, v.onEvent(201 * S, 201 * S, 5f))
        assertNull(v.value)
        // 같은 값이 다시 와도 살아 있다는 증거가 아님
        assertEquals(com.homecam.cam.core.SensorLux.Result.WAITING, v.onEvent(202 * S, 202 * S, 5f))
        assertNull(v.value)
        // 서로 다른 두 값이면 유효, 그 뒤 이벤트는 그대로 씀
        assertEquals(com.homecam.cam.core.SensorLux.Result.VALID_AFTER_OFF, v.onEvent(203 * S, 203 * S, 0.8f))
        assertEquals(0.8f, v.value!!, 0f)
        assertEquals(com.homecam.cam.core.SensorLux.Result.ACCEPTED, v.onEvent(204 * S, 204 * S, 0.6f))
        assertEquals(0.6f, v.value!!, 0f)
        // 이상한 값은 버림
        assertEquals(com.homecam.cam.core.SensorLux.Result.BAD, v.onEvent(205 * S, 205 * S, Float.NaN))
        assertEquals(com.homecam.cam.core.SensorLux.Result.BAD, v.onEvent(205 * S, 205 * S, -1f))
        assertEquals(0.6f, v.value!!, 0f)
    }

    @Test fun sensorLuxScreenOn() {
        val v = com.homecam.cam.core.SensorLux(staleFallbackNs = 10 * S)
        v.onScreen(false, 0)
        // 화면 켜짐: 새 이벤트 하나면 유효
        v.onScreen(true, 100 * S)
        assertEquals(com.homecam.cam.core.SensorLux.Result.ACCEPTED, v.onEvent(101 * S, 101 * S, 30f))
        assertEquals(30f, v.value!!, 0f)
        // 화면을 켠 뒤 예전 값만 오고 새 이벤트가 없으면, 10초 뒤 그 값을 씀(켜진 동안은 값이 바뀌면 이벤트가 오므로)
        v.onScreen(false, 200 * S)
        v.onScreen(true, 300 * S)
        assertEquals(com.homecam.cam.core.SensorLux.Result.STALE, v.onEvent(300 * S, 150 * S, 12f))
        assertFalse(v.tick(305 * S))
        assertNull(v.value)
        assertTrue(v.tick(310 * S))
        assertEquals(12f, v.value!!, 0f)
        // 화면이 꺼져 있을 때는 이렇게 쓰지 않음
        v.onScreen(false, 400 * S)
        assertEquals(com.homecam.cam.core.SensorLux.Result.STALE, v.onEvent(400 * S, 350 * S, 12f))
        assertFalse(v.tick(500 * S))
        assertNull(v.value)
    }

    @Test fun sensorLuxTimestampOddities() {
        val v = com.homecam.cam.core.SensorLux()
        v.onScreen(true, 100 * S)
        // 1초 넘게 미래인 시각은 받은 시각으로 바꿈
        assertEquals(com.homecam.cam.core.SensorLux.Result.ACCEPTED, v.onEvent(101 * S, 5_000 * S, 7f))
        // 다른 시계를 쓰는 기종: 새 이벤트가 늘 "예전"으로 보이지만 값이 계속 바뀜 → 두 번째 다른 값부터 받은 시각을 씀
        v.onScreen(true, 200 * S)
        assertEquals(com.homecam.cam.core.SensorLux.Result.STALE, v.onEvent(201 * S, 50 * S, 8f))
        assertFalse(v.useArrivalTime)
        assertEquals(com.homecam.cam.core.SensorLux.Result.ACCEPTED, v.onEvent(202 * S, 51 * S, 9f))
        assertTrue(v.useArrivalTime)
        assertEquals(9f, v.value!!, 0f)
    }

    @Test fun replayedOldSensorValueNeverTurnsNightOn() {
        val v = com.homecam.cam.core.SensorLux()
        val s = com.homecam.cam.core.NightSwitch()
        v.onScreen(true, 0)
        v.onEvent(10 * S, 10 * S, 50f)
        // 화면 꺼짐. 예전 값 5(켜는 기준 이하)가 다시 등록 때 오고, 그 뒤 센서가 멈춤
        v.onScreen(false, 100 * S)
        v.onEvent(100 * S, 90 * S, 5f)
        v.onEvent(101 * S, 101 * S, 5f) // 꺼진 직후 진짜 값 하나, 그 뒤 멈춤
        for (sec in 100L..1000L) {
            v.tick(sec * S)
            val st = s.update(sec * 1000, "auto", v.value, true, 5.0, 15.0, 30_000, "sensor")
            assertFalse("sec $sec", st.active)
        }
        assertNull(v.value)
    }

    @Test fun nightRangeAndNoise() {
        val n = com.homecam.cam.core.Night
        val ranges = listOf(intArrayOf(15, 15), intArrayOf(24, 24), intArrayOf(7, 30), intArrayOf(10, 30), intArrayOf(15, 30), intArrayOf(30, 30))
        // 위쪽 30, 아래쪽 10 이상에서 가장 낮은 값(7은 제외)
        assertEquals(listOf(10, 30), n.pickRange(ranges, 30)!!.toList())
        assertEquals(listOf(15, 30), n.pickRange(listOf(intArrayOf(15, 30), intArrayOf(30, 30)), 30)!!.toList())
        // 맞는 범위가 없으면 null(고정 범위 그대로)
        assertNull(n.pickRange(ranges, 24))
        assertNull(n.pickRange(listOf(intArrayOf(7, 30)), 30))
        assertNull(n.pickRange(emptyList(), 30))
        val all = listOf("auto", "off", "high")
        // auto면 야간에만 high(렌즈가 지원할 때)
        assertEquals("high", n.noiseMode("auto", true, all))
        assertEquals("auto", n.noiseMode("auto", false, all))
        assertEquals("auto", n.noiseMode("auto", true, listOf("auto", "off")))
        // 사람이 고른 값은 그대로
        assertEquals("off", n.noiseMode("off", true, all))
        assertEquals("high", n.noiseMode("high", false, all))
        assertEquals(3.2, n.luxRounded(3.24f)!!, 0.0)
        assertNull(n.luxRounded(null))
    }

    @Test fun noiseSupportAndApplied() {
        val n = com.homecam.cam.core.Noise
        // auto는 항상, off(0)·high_quality(2)만 설정 값으로 보인다
        assertEquals(listOf("auto", "off", "high"), n.supported(intArrayOf(0, 1, 2, 3)))
        assertEquals(listOf("auto", "off"), n.supported(intArrayOf(0, 1)))
        assertEquals(listOf("auto"), n.supported(null))
        // 지원하지 않거나 렌즈 정보가 없으면 auto
        assertEquals("high", n.applied("high", listOf("auto", "off", "high")))
        assertEquals("auto", n.applied("high", listOf("auto", "off")))
        assertEquals("auto", n.applied("off", null))
        // auto는 요청에 넣지 않는다(템플릿 기본값)
        assertNull(n.requestValue("auto"))
        assertEquals(0, n.requestValue("off"))
        assertEquals(2, n.requestValue("high"))
        assertEquals("fast", n.resultName(1))
        assertEquals("high_quality", n.resultName(2))
        assertEquals("9", n.resultName(9))
        assertNull(n.resultName(null))
        // 노출 시간은 ms 소수 한 자리
        assertEquals(33.3, n.exposureMs(33_333_333L)!!, 0.0)
        assertEquals(41.7, n.exposureMs(41_666_666L)!!, 0.0)
        assertNull(n.exposureMs(null))
    }

    @Test fun rejectsBadValues() {
        for ((body, code) in listOf(
            """{"nope":1}""" to "unknown_field:nope",
            """{"fps":60}""" to "out_of_range:fps",
            """{"fps":29.5}""" to "not_integer:fps",
            """{"motion_enabled":"yes"}""" to "not_boolean:motion_enabled",
            """{"motion_zones":"101"}""" to "bad_zones:motion_zones",
            """{"lq_quota_gb":70}""" to "lq_quota_gb_must_be_less_than_total",
        )) {
            try {
                CamConfig.merge(CamConfig(), JSONObject(body))
                fail("accepted $body")
            } catch (e: ConfigException) {
                assertEquals(code, e.code)
            }
        }
    }

    @Test fun savedFileWithRemovedFieldStillLoads() {
        // 예전 버전이 저장한 파일에 지금은 없는 필드가 있어도 나머지 값은 살린다.
        val saved = JSONObject("""{"version":4,"motion_sensitivity":77,"old_removed_field":true}""")
        val c = CamConfig.fromJson(saved)
        assertEquals(77, c.motionSensitivity)
        assertEquals(4, c.version)
        // PUT /config는 모르는 필드를 그대로 거절한다.
        try {
            CamConfig.merge(CamConfig(), JSONObject("""{"old_removed_field":true}"""))
            fail("accepted removed field")
        } catch (e: ConfigException) {
            assertEquals("unknown_field:old_removed_field", e.code)
        }
    }

    @Test fun pipelineRestartOnlyForVideoSettings() {
        val c = CamConfig()
        assertFalse(c.needsPipelineRestart(c.copy(motionSensitivity = 10)))
        assertTrue(c.needsPipelineRestart(c.copy(hqBitrate = 3_000_000)))
    }
}

class RecordingTest {
    @Test fun idRoundTrip() {
        val r = Recording(Quality.HQ, 1_733_300_000_000, 1_733_300_030_000, 10, setOf("motion", "sound"), 1_733_300_005_000)
        assertEquals("hq_1733300000000_1733300030000_ms_1733300005000", r.id)
        assertEquals("ev_1733300005000", r.eventId)
        assertEquals(r, Recording.parseId(r.id, 10))
        val l = Recording(Quality.LQ, 1_733_300_000_000, 1_733_300_060_000, 5)
        assertEquals("lq_1733300000000_1733300060000", l.id)
        assertEquals("lq/20241204/${l.id}.mp4", l.relativePath())
    }

    @Test fun rejectsBadIds() {
        for (id in listOf("lq_1_2", "../etc", "hq_1733300000000_1733300030000", "hq_1733300000000_1733300030000_m", "lq_1733300000000_1733300030000_m_1733300000000",
            "hq_1733300030000_1733300000000_m", "lq_1733300000000_1733300060000.mp4")) {
            assertNull(id, Recording.parseId(id))
        }
    }

    @Test fun indexScanQueryAndPartCleanup() {
        val root = Files.createTempDirectory("rec").toFile()
        val a = Recording(Quality.LQ, 1_000_000_000_000, 1_000_000_060_000, 0)
        val b = Recording(Quality.LQ, 1_000_000_060_000, 1_000_000_120_000, 0)
        val h = Recording(Quality.HQ, 1_000_000_070_000, 1_000_000_090_000, 0, setOf("sound"), 1_000_000_075_000)
        val idx = RecordingIndex(root)
        for (r in listOf(b, a, h)) idx.file(r).apply { parentFile.mkdirs(); writeBytes(ByteArray(100)) }
        val part = java.io.File(idx.file(a).parentFile, "lq_1000000120000.mp4.part").apply { writeBytes(ByteArray(5)) }
        idx.scan()
        assertFalse(part.exists())
        assertEquals(listOf(a.id, b.id), idx.all(Quality.LQ).map { it.id })
        assertEquals(200, idx.usedBytes(Quality.LQ))
        assertEquals(listOf(b.id), idx.query(Quality.LQ, 1_000_000_070_000, 1_000_000_080_000).map { it.id })
        assertEquals(setOf("sound"), idx.find(h.id)!!.triggers)
        idx.remove(idx.find(a.id)!!)
        assertEquals(1_000_000_060_000, idx.oldestMs(Quality.LQ))
    }
}

class RetentionTest {
    private val day = 86_400_000L
    private fun lq(i: Int, bytes: Long, now: Long) = Recording(Quality.LQ, now - (10 - i) * day, now - (10 - i) * day + 60_000, bytes)
    private fun hq(i: Int, bytes: Long, now: Long) = Recording(Quality.HQ, now - (10 - i) * day, now - (10 - i) * day + 30_000, bytes, setOf("motion"))

    @Test fun deletesLqOlderThanRetentionDays() {
        val now = 100 * day
        val list = (0 until 10).map { lq(it, 1, now) } // 10일 전 ~ 1일 전
        val plan = Retention.plan(list, emptyList(), CamConfig(), now, Long.MAX_VALUE)
        assertEquals(list.take(3), plan) // 10, 9, 8일 전
    }

    @Test fun enforcesQuotasPerQuality() {
        val now = 100 * day
        val cfg = CamConfig(totalQuotaGb = 10.0, lqQuotaGb = 6.0, lqRetentionDays = 365)
        val gb = 1_000_000_000L
        val l = (5 until 10).map { lq(it, 2 * gb, now) } // 10GB > 6GB
        val h = (5 until 10).map { hq(it, 1 * gb, now) } // 5GB > 4GB
        val plan = Retention.plan(l, h, cfg, now, Long.MAX_VALUE)
        assertEquals(l.take(2) + h.take(1), plan)
    }

    @Test fun keepsMinimumFreeSpaceOldestFirst() {
        val now = 100 * day
        val gb = 1_000_000_000L
        val l = listOf(lq(5, gb, now), lq(7, gb, now))
        val h = listOf(hq(6, gb, now))
        val plan = Retention.plan(l, h, CamConfig(minFreeGb = 2.0), now, 0)
        assertEquals(listOf(l[0], h[0]), plan)
    }
}

class PreBufferTest {
    private fun v(sec: Double, key: Boolean) = Packet(true, (sec * 1_000_000).toLong(), ByteArray(1), key)
    private fun a(sec: Double) = Packet(false, (sec * 1_000_000).toLong(), ByteArray(1), true)

    @Test fun keepsGopAlignedWindowAndSnapshot() {
        val pb = PreBuffer(5_000_000)
        var t = 0.0
        while (t < 20.0) {
            pb.add(v(t, t % 1.0 == 0.0))
            pb.add(a(t + 0.01))
            t += 0.5
        }
        // 마지막 시각 19.5초, 5초 유지 → 14초 키프레임 이전 GOP까지 남아 있으면 안 된다.
        val all = pb.snapshotFrom(0)
        assertTrue(all.first().isVideo && all.first().isKey)
        assertTrue(all.first().ptsUs >= 14_000_000 && all.first().ptsUs <= 14_500_000)
        // 감지 17.3초 - 사전 2초 = 15.3초 → 15초 키프레임부터
        val snap = pb.snapshotFrom(15_300_000)
        assertEquals(15_000_000, snap.first().ptsUs)
        assertTrue(snap.none { !it.isVideo && it.ptsUs < 15_000_000 })
    }

    @Test fun dropsLeadingNonKeyFrames() {
        val pb = PreBuffer(5_000_000)
        pb.add(v(0.0, false))
        pb.add(a(0.0))
        assertTrue(pb.snapshotFrom(0).isEmpty())
        pb.add(v(0.5, true))
        assertEquals(500_000, pb.snapshotFrom(0).first().ptsUs)
    }
}

class DetectorTest {
    private val w = 640
    private val h = 480
    private val all = BooleanArray(48) { true }

    private fun frame(boxX: Int = -1, base: Int = 100): ByteArray {
        val y = ByteArray(w * h) { base.toByte() }
        if (boxX >= 0) for (yy in 100 until 300) for (xx in boxX until boxX + 160) y[yy * w + xx] = 250.toByte()
        return y
    }

    @Test fun motionNeedsTwoChangedFramesAndRespectsZones() {
        val d = MotionDetector()
        assertFalse(d.process(frame(), w, h, w, 1, 50, all))
        assertFalse(d.process(frame(), w, h, w, 1, 50, all))
        assertFalse(d.process(frame(100), w, h, w, 1, 50, all)) // 첫 번째 변화
        assertTrue(d.process(frame(140), w, h, w, 1, 50, all)) // 두 번째 연속 변화

        // 움직임이 있는 왼쪽 절반을 감지 영역에서 빼면 감지하지 않는다.
        val right = BooleanArray(48) { (it % 8) >= 4 }
        val d2 = MotionDetector()
        d2.process(frame(), w, h, w, 1, 50, right)
        assertFalse(d2.process(frame(40), w, h, w, 1, 50, right))
        assertFalse(d2.process(frame(60), w, h, w, 1, 50, right))
    }

    @Test fun lightingChangeIsIgnored() {
        val d = MotionDetector()
        d.process(frame(base = 50), w, h, w, 1, 100, all)
        assertFalse(d.process(frame(base = 200), w, h, w, 1, 100, all))
        assertFalse(d.process(frame(base = 200), w, h, w, 1, 100, all))
    }

    @Test fun soundThresholdAndMinDuration() {
        val rate = 48_000
        val n = rate / 10
        val loud = ShortArray(n) { (sin(2 * PI * 440 * it / rate) * 16_000).toInt().toShort() } // 약 -9 dBFS
        val quiet = ShortArray(n) { (sin(2 * PI * 440 * it / rate) * 100).toInt().toShort() }
        val d = SoundDetector()
        assertFalse(d.process(quiet, n, rate, -35.0, 300))
        assertFalse(d.process(loud, n, rate, -35.0, 300))
        assertFalse(d.process(loud, n, rate, -35.0, 300))
        assertTrue(d.process(loud, n, rate, -35.0, 300))
        assertTrue(d.lastDbfs > -12 && d.lastDbfs < -6)
        assertFalse(d.process(quiet, n, rate, -35.0, 300))
    }

    @Test fun eventTrackerPostRollAndMaxLength() {
        val log = ArrayList<String>()
        val t = EventTracker(object : EventTracker.Listener {
            override fun onEventStart(startMs: Long, trigger: String) { log += "start@$startMs:$trigger" }
            override fun onEventTrigger(trigger: String) { log += "add:$trigger" }
            override fun onEventEnd(endMs: Long) { log += "end@$endMs" }
        })
        t.detect("motion", 0, 600_000)
        t.detect("sound", 5_000, 600_000)
        t.tick(14_000, 10_000, 600_000)
        t.tick(15_000, 10_000, 600_000)
        assertEquals(listOf("start@0:motion", "add:sound", "end@15000"), log)
        log.clear()
        t.detect("motion", 100_000, 30_000)
        t.detect("motion", 125_000, 30_000)
        t.detect("motion", 131_000, 30_000) // 최대 30초를 넘어 새 이벤트
        assertEquals(listOf("start@100000:motion", "add:motion", "end@131000", "start@131000:motion"), log)
    }

    @Test fun throttleOncePerSecondPerType() {
        val th = DetectThrottle()
        assertEquals(1L, th.next("motion", 0))
        assertNull(th.next("motion", 500))
        assertEquals(1L, th.next("sound", 500))
        assertEquals(2L, th.next("motion", 1_000))
    }

    @Test fun thermalGuardHysteresis() {
        val g = ThermalGuard()
        assertFalse(g.update(3, 0))
        assertFalse(g.update(3, 20_000))
        assertTrue(g.update(3, 30_000))
        assertFalse(g.hqAllowed)
        assertFalse(g.update(2, 100_000)) // 보통이면 아직 다시 켜지 않음
        assertFalse(g.update(1, 200_000))
        assertNotNull(g)
        assertTrue(g.update(1, 500_000))
        assertTrue(g.hqAllowed)
    }

    /** Android 9: 배터리 온도 45°C 이상이 30초 이어지면 끄고, 40°C 이하가 5분 이어지면 되살린다 */
    @Test fun thermalGuardFromBatteryTemp() {
        assertEquals(3, ThermalGuard.statusFromBatteryTemp(45.0))
        assertEquals(2, ThermalGuard.statusFromBatteryTemp(44.9))
        assertEquals(2, ThermalGuard.statusFromBatteryTemp(40.1))
        assertEquals(1, ThermalGuard.statusFromBatteryTemp(40.0))
        val g = ThermalGuard()
        fun at(t: Double, ms: Long) = g.update(ThermalGuard.statusFromBatteryTemp(t), ms)
        assertFalse(at(46.0, 0))
        assertTrue(at(46.0, 30_000))
        assertFalse(g.hqAllowed)
        // 42°C(사이)에서는 꺼진 채로 둔다
        assertFalse(at(42.0, 100_000))
        assertFalse(at(39.0, 200_000))
        assertFalse(at(39.0, 400_000))
        assertTrue(at(39.0, 500_000))
        assertTrue(g.hqAllowed)
    }

    @Test fun deviceModelShortName() {
        val d = com.homecam.cam.core.DeviceModel
        assertEquals("S21U", d.shortName("SM-G998N"))
        assertEquals("Note8", d.shortName("SM-N950N"))
        assertEquals("Note8", d.shortName("SM-N950F"))
        assertEquals("S8", d.shortName("SM-G950N"))
        // 표에 없으면 그대로, 비어 있으면 unknown
        assertEquals("Pixel 7", d.shortName("Pixel 7"))
        assertEquals("unknown", d.shortName(""))
        assertEquals("unknown", d.shortName(null))
    }

    @Test fun allowedIpsFieldRefill() {
        val f = com.homecam.cam.core.AllowedIpsField
        val rpi = setOf("10.0.0.2")
        // 처음 만든 화면은 빈칸, 그 뒤 서비스가 RPi를 기억함: 돌아오면 채운다
        assertEquals("10.0.0.2", f.refill("", rpi, focused = false))
        // 고치는 중이면 덮어쓰지 않는다
        assertNull(f.refill("", rpi, focused = true))
        // 이미 같으면 그대로
        assertNull(f.refill("10.0.0.2", rpi, focused = false))
        // 여러 개는 정렬해 쉼표로
        assertEquals("10.0.0.2, 10.0.0.3", f.text(setOf("10.0.0.3", "10.0.0.2")))
        // 목록이 비워졌으면 빈칸으로
        assertEquals("", f.refill("10.0.0.2", emptySet(), focused = false))
    }

    @Test fun softwareCodecNames() {
        assertTrue(com.homecam.cam.core.Codecs.isSoftwareName("OMX.google.h264.encoder"))
        assertTrue(com.homecam.cam.core.Codecs.isSoftwareName("c2.android.avc.encoder"))
        assertFalse(com.homecam.cam.core.Codecs.isSoftwareName("OMX.Exynos.AVC.Encoder"))
        assertFalse(com.homecam.cam.core.Codecs.isSoftwareName("OMX.qcom.video.encoder.avc"))
        assertFalse(com.homecam.cam.core.Codecs.isSoftwareName("c2.exynos.h264.encoder"))
    }
}

class PtsClockTest {
    @Test fun countsSamplesAndReanchorsAfterGap() {
        val c = com.homecam.cam.core.PtsClock(48_000)
        val n = 4_800 // 100ms
        assertEquals(1_000_000L, c.next(n, 1_100_000))
        // 작은 흔들림은 무시하고 표본 수로 센다
        assertEquals(1_100_000L, c.next(n, 1_230_000))
        assertEquals(1_200_000L, c.next(n, 1_290_000))
        // 마이크를 넘겨받느라 1초 비면 실제 시계로 다시 맞춘다
        assertEquals(2_300_000L, c.next(n, 2_400_000))
        assertEquals(2_400_000L, c.next(n, 2_500_000))
        // 시계가 뒤로 가도 시각은 줄지 않는다
        assertTrue(c.next(n, 1_000_000) > 2_400_000L)
    }

    @Test fun nextAtFollowsMicTimestampAndBoundsDrift() {
        val c = com.homecam.cam.core.PtsClock(48_000)
        val n = 960 // 20ms(나누어떨어지게)
        val d = n * 1_000_000L / 48_000
        assertEquals(500_000L, c.nextAt(n, 500_000))
        // 마이크 시계가 조금씩 늦어져도 80ms까지는 표본 수로 센다
        var t = 500_000L
        for (i in 1..10) t = c.nextAt(n, 500_000 + i * d + 2_000)
        assertEquals(500_000 + 10 * d, t)
        // 80ms 넘게 벌어지면 실제 시각으로 맞춘다
        assertEquals(500_000 + 11 * d + 90_000, c.nextAt(n, 500_000 + 11 * d + 90_000))
    }

    @Test
    fun startReasonFallsBackToManual() {
        for (r in listOf("boot", "update", "restart", "manual")) assertEquals(r, StartReason.of(r))
        assertEquals("manual", StartReason.of(null))
        assertEquals("manual", StartReason.of("BOOT"))
        assertEquals("manual", StartReason.of(""))
    }

    @Test
    fun autoStartTraceStepsAndJson() {
        var t = AutoStartTrace(trigger = "update", receivedMs = 1000)
        t = t.copy(launch = AutoStartTrace.launchResult(true, null), notified = true)
        t = t.withActivity(1500).withActivity(9999)
        t = t.withService(2000, "update").withService(9999, "manual")
        assertEquals(1500L, t.activityMs)
        assertEquals(2000L, t.serviceMs)
        assertEquals("update", t.serviceReason)
        assertEquals(t, AutoStartTrace.fromJson(t.toJson()))
        // 화면이 받지 못하고 사람이 알림으로 켠 경우
        val m = AutoStartTrace("update", 1000, "ok", true).withService(120_000, "manual")
        val j = m.toJson()
        assertTrue(j.isNull("activity_ms"))
        assertEquals("manual", j.getString("service_reason"))
        assertEquals(m, AutoStartTrace.fromJson(j))
        assertEquals("no_overlay", AutoStartTrace.launchResult(false, null))
        assertEquals("failed:IllegalStateException", AutoStartTrace.launchResult(true, IllegalStateException("x")))
    }

    @Test
    fun crashRecordKeepsTypeAndAppFrameOnly() {
        val e = RuntimeException("wrap", IllegalArgumentException("token=secret"))
        val c = CrashRecord.of(e, 5000, pkg = "com.homecam.cam")
        assertEquals("IllegalArgumentException", c.type)
        assertTrue(c.where!!.contains(".crashRecordKeepsTypeAndAppFrameOnly:"))
        assertFalse(c.toJson().toString().contains("secret"))
        assertEquals(c, CrashRecord.fromJson(c.toJson()))
    }
}
