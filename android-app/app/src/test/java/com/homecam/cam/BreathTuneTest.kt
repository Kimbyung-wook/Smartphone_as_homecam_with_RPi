package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.ConfigException
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 호흡 측정 시험 값(IFC-07 `breath_tune`): 값 검사, 저장, 추정기 설정으로 옮기기 */
class BreathTuneTest {
    private fun err(json: String): String = try {
        CamConfig.merge(CamConfig(), JSONObject(json)); "통과"
    } catch (e: ConfigException) { e.message ?: "" }

    @Test fun defaultsMatchEstimator() {
        // 기본값이면 추정기 기본 설정과 같다(바꾸기 전과 판정이 같음)
        val a = BreathTune.config(null, null)
        val b = BreathEstimator.Config()
        assertEquals(b.maxPoints, a.maxPoints)
        assertEquals(b.minHz, a.minHz, 0.0)
        assertEquals(b.maxHz, a.maxHz, 0.0)
        assertEquals(b.movePx, a.movePx, 0f)
        assertEquals(4.5f, b.commonPx, 0f)
        assertEquals(3 * 1.5f, b.commonPx, 0f) // 옛 문턱(3 × movePx)과 같다
        // 공통 흔들림 문턱은 시험 값으로 바뀌지 않는다
        assertEquals(4.5f, BreathTune.config(BreathTune.parse(JSONObject("""{"move_px":4}""")), null).commonPx, 0f)
        assertEquals(b.moveShare, a.moveShare, 0.0)
        assertEquals(b.minWindowS, a.minWindowS, 0.0)
        assertEquals(b.windowS, a.windowS, 0.0)
        assertEquals(b.minAmpPx, a.minAmpPx, 0.0)
        assertEquals(b.minRatio, a.minRatio, 0.0)
        assertEquals(b.minAutocorr, a.minAutocorr, 0.0)
        assertEquals(b.refMinShare, a.refMinShare, 0f)
        assertEquals(b.calmS, a.calmS, 0.0)
        assertEquals(b.confirm, a.confirm)
        assertEquals(b.separateLost, a.separateLost)
        assertEquals(b.clusterMoved, a.clusterMoved)
        assertEquals(b.join, a.join)
        assertEquals(b.settle, a.settle)
        assertFalse(a.settle)
        assertFalse(a.join)
        // 기본값과 같은 값을 넣어도 같고, tuned는 거짓
        val same = BreathTune.parse(JSONObject("""{"points":300,"move_px":1.5,"bpm_min":12,"confirm":3}"""))
        assertFalse(BreathTune.tuned(same))
        assertEquals(b.minHz, BreathTune.config(same, null).minHz, 0.0)
        assertFalse(BreathTune.tuned(null))
    }

    @Test fun eachKeyReachesEstimator() {
        val m = BreathTune.parse(JSONObject("""{"points":450,"move_px":2.5,"move_share":0.05,"window_min_s":12,"window_max_s":30,
            "min_amp_px":0.02,"min_ratio":0.5,"min_autocorr":0.4,"ref_min_share":0.4,"calm_s":1,"confirm":2,"bpm_min":20,"bpm_max":120,"join":true,"settle":true}"""))
        assertTrue(BreathTune.tuned(m))
        val c = BreathTune.config(m, floatArrayOf(0.1f, 0.1f, 0.5f, 0.5f))
        assertEquals(450, c.maxPoints)
        assertEquals(2.5f, c.movePx, 0f)
        assertEquals(0.05, c.moveShare, 0.0)
        assertEquals(12.0, c.minWindowS, 0.0)
        assertEquals(30.0, c.windowS, 0.0)
        assertEquals(0.02, c.minAmpPx, 0.0)
        assertEquals(0.5, c.minRatio, 0.0)
        assertEquals(0.4, c.minAutocorr, 0.0)
        assertEquals(0.4f, c.refMinShare, 0f)
        assertEquals(1.0, c.calmS, 0.0)
        assertEquals(2, c.confirm)
        assertEquals(20.0 / 60, c.minHz, 1e-12)
        assertEquals(2.0, c.maxHz, 1e-12)
        assertTrue(c.join)
        assertTrue(c.settle)
        assertEquals(0.1f, c.roi!![0], 0f)
        // 진단에는 바꾸지 않은 키도 기본값으로 모두 들어간다
        val e = BreathTune.effective(BreathTune.parse(JSONObject("""{"confirm":1}""")))
        assertEquals(BreathTune.KEYS.size, e.length())
        assertEquals(1, e.getInt("confirm"))
        assertEquals(300, e.getInt("points"))
        assertEquals(1.5, e.getDouble("move_px"), 0.0)
    }

    @Test fun rejectsBadValuesAndChangesNothing() {
        assertEquals("bad_tune:speed", err("""{"breath_tune":{"speed":1}}"""))
        assertEquals("bad_tune:points", err("""{"breath_tune":{"points":99}}"""))
        assertEquals("bad_tune:points", err("""{"breath_tune":{"points":601}}"""))
        assertEquals("bad_tune:points", err("""{"breath_tune":{"points":300.5}}"""))
        assertEquals("bad_tune:confirm", err("""{"breath_tune":{"confirm":2.5}}"""))
        assertEquals("bad_tune:move_px", err("""{"breath_tune":{"move_px":"1.5"}}"""))
        assertEquals("bad_tune:move_px", err("""{"breath_tune":{"move_px":true}}"""))
        assertEquals("bad_tune:move_px", err("""{"breath_tune":{"move_px":null}}"""))
        assertEquals("bad_tune:bpm_min", err("""{"breath_tune":{"bpm_min":6}}"""))
        assertEquals("bad_tune:bpm_max", err("""{"breath_tune":{"bpm_max":151}}"""))
        assertEquals("bad_tune:min_amp_px", err("""{"breath_tune":{"min_amp_px":0.005}}"""))
        // join은 참·거짓만
        assertEquals("bad_tune:join", err("""{"breath_tune":{"join":1}}"""))
        assertEquals("bad_tune:join", err("""{"breath_tune":{"join":"true"}}"""))
        assertEquals("통과", err("""{"breath_tune":{"join":true}}"""))
        assertEquals("bad_tune:breath_tune", err("""{"breath_tune":[1]}"""))
        assertEquals("bad_tune:breath_tune", err("""{"breath_tune":5}"""))
        assertEquals("tune_order:window", err("""{"breath_tune":{"window_min_s":18,"window_max_s":16}}"""))
        // 기본 window_max_s 20보다 크면 순서가 틀림
        assertEquals("tune_order:window", err("""{"breath_tune":{"window_min_s":20,"window_max_s":19}}"""))
        assertEquals("통과", err("""{"breath_tune":{"window_min_s":20}}"""))
        // 가장 느린 숨이 두 번 들어와야 한다: 10초 × 분당 10회 / 60 < 2
        assertEquals("tune_order:cycles", err("""{"breath_tune":{"window_min_s":10,"bpm_min":10}}"""))
        assertEquals("통과", err("""{"breath_tune":{"window_min_s":12,"bpm_min":10}}"""))
        assertEquals("bad_tune:breath_tune_spec", err("""{"breath_tune_spec":{}}"""))
        // 틀린 값이 있으면 같은 요청의 다른 값도 바꾸지 않는다
        val base = CamConfig()
        try { CamConfig.merge(base, JSONObject("""{"motion_sensitivity":80,"breath_tune":{"points":50}}""")) } catch (_: ConfigException) {}
        assertEquals(50, base.motionSensitivity)
        assertNull(base.breathTune)
    }

    @Test fun storesOnlyGivenKeysAndEmptyIsNull() {
        val c = CamConfig.merge(CamConfig(), JSONObject("""{"breath_tune":{"min_ratio":0.5,"points":400}}"""))
        assertEquals(mapOf("points" to 400.0, "min_ratio" to 0.5), c.breathTune)
        val j = c.toJson().getJSONObject("breath_tune")
        assertEquals(2, j.length())
        assertEquals(400, j.get("points"))
        assertEquals(c, CamConfig.fromJson(c.toJson()))
        // 참·거짓 키는 참·거짓으로 저장하고 읽는다
        val jc = CamConfig.merge(CamConfig(), JSONObject("""{"breath_tune":{"join":true}}"""))
        assertEquals(mapOf("join" to 1.0), jc.breathTune)
        assertEquals(true, jc.toJson().getJSONObject("breath_tune").get("join"))
        assertEquals(jc, CamConfig.fromJson(jc.toJson()))
        assertEquals(true, BreathTune.effective(jc.breathTune).get("join"))
        assertTrue(BreathTune.tuned(jc.breathTune))
        assertFalse(BreathTune.tuned(BreathTune.parse(JSONObject("""{"join":false}"""))))
        // 객체 전체를 바꾼다
        val d = CamConfig.merge(c, JSONObject("""{"breath_tune":{"confirm":2}}"""))
        assertEquals(mapOf("confirm" to 2.0), d.breathTune)
        assertNull(CamConfig.merge(c, JSONObject("""{"breath_tune":{}}""")).breathTune)
        assertNull(CamConfig.merge(c, JSONObject("""{"breath_tune":null}""")).breathTune)
        assertEquals(JSONObject.NULL, CamConfig().toJson().get("breath_tune"))
        // 저장된 값이 지금 범위를 벗어나면 그 값만 버리고 나머지 설정은 읽는다
        val saved = CamConfig(motionSensitivity = 70).toJson().put("breath_tune", JSONObject("""{"points":5000}"""))
        val r = CamConfig.fromJson(saved)
        assertNull(r.breathTune)
        assertEquals(70, r.motionSensitivity)
    }

    @Test fun pointsGuardCutsOnlyAboveDefault() {
        fun snap(ms: Double, frames: Int = 100, skipped: Int = 0) = com.homecam.cam.core.BreathLoad.Snapshot(ms, ms, 50.0, frames, skipped)
        val g = BreathTune.PointsGuard()
        // 첫 창은 보지 않고, 느린 창이 세 번 이어져야 줄인다
        assertFalse(g.update(snap(90.0), 600))
        assertFalse(g.update(snap(90.0), 600))
        assertFalse(g.update(snap(90.0), 600))
        assertTrue(g.update(snap(90.0), 600))
        assertEquals(450, g.cap)
        assertEquals(450, BreathTune.points(mapOf("points" to 600.0), g.cap))
        // 줄인 뒤 첫 창은 보지 않는다. 밀린 프레임 5% 이상도 느림
        assertFalse(g.update(snap(10.0, 95, 5), 450))
        assertFalse(g.update(snap(10.0, 95, 5), 450))
        assertFalse(g.update(snap(10.0, 95, 5), 450))
        assertTrue(g.update(snap(10.0, 95, 5), 450))
        assertEquals(300, g.cap)
        // 기본(300) 이하는 줄이지 않는다
        repeat(6) { assertFalse(g.update(snap(200.0), 300)) }
        assertEquals(300, g.cap)
        // 느리지 않은 창이 끼면 다시 센다
        val h = BreathTune.PointsGuard()
        h.update(snap(90.0), 600)
        assertFalse(h.update(snap(90.0), 600)); assertFalse(h.update(snap(90.0), 600)); assertFalse(h.update(snap(30.0), 600)); assertFalse(h.update(snap(90.0), 600))
        assertNull(h.cap)
        // 같은 창을 두 번 보지 않는다
        val s = snap(90.0)
        val k = BreathTune.PointsGuard(); k.update(snap(1.0), 600)
        repeat(5) { assertFalse(k.update(s, 600)) }
        assertNull(k.cap)
        assertEquals(300, BreathTune.points(null, null))
        assertEquals(200, BreathTune.points(mapOf("points" to 200.0), 300))
    }

    @Test fun specListsEveryKey() {
        val s = BreathTune.spec()
        assertEquals(BreathTune.SPEC_VERSION, s.getInt("version"))
        val keys = s.getJSONObject("keys")
        assertEquals(BreathTune.KEYS.map { it.name }.toSet(), keys.keys().asSequence().toSet())
        val p = keys.getJSONObject("points")
        assertEquals("int", p.getString("type"))
        assertEquals(300, p.get("default"))
        val mp = keys.getJSONObject("move_px")
        assertEquals("float", mp.getString("type"))
        assertEquals(1.5, mp.getDouble("default"), 0.0)
        assertEquals(1.0, mp.getDouble("min"), 0.0)
        assertEquals(4.0, mp.getDouble("max"), 0.0)
        assertEquals(3, s.getJSONArray("rules").length())
        val jn = keys.getJSONObject("join")
        assertEquals("bool", jn.getString("type"))
        assertEquals(false, jn.get("default"))
        assertFalse(jn.has("min"))
        val ps = s.getJSONObject("presets")
        assertEquals(setOf("big_breath", "small_breath"), ps.keys().asSequence().toSet())
        assertEquals(3.0, ps.getJSONObject("big_breath").getDouble("move_px"), 0.0)
        assertEquals(1, ps.getJSONObject("big_breath").length())
        assertEquals(0, ps.getJSONObject("small_breath").length())
        // 빠른 선택 값은 그대로 breath_tune으로 보내도 받아들여진다
        for (n in ps.keys()) BreathTune.config(BreathTune.parse(ps.getJSONObject(n)), null)
        // 기본값은 범위 안이고 규칙을 지킨다
        val all = JSONObject().apply { for (k in BreathTune.KEYS) put(k.name, if (k.bool) k.default != 0.0 else k.default) }
        assertFalse(BreathTune.tuned(BreathTune.parse(all)))
    }
}
