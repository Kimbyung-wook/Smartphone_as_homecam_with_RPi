package com.homecam.cam

import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.ConfigException
import com.homecam.cam.core.Focus
import com.homecam.cam.core.FocusSupport
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Lenses
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class FocusTest {
    private fun near(a: Pair<Double, Double>, x: Double, y: Double) {
        assertEquals(x, a.first, 1e-9); assertEquals(y, a.second, 1e-9)
    }

    @Test fun displayFrameRoundTripAllRotations() {
        for (r in listOf(0, 90, 180, 270, -90, 450)) {
            val f = Focus.displayToFrame(0.2, 0.7, r)
            near(Focus.frameToDisplay(f.first, f.second, r), 0.2, 0.7)
        }
        // 시계 방향 90°로 돌려 보이면 프레임 왼쪽 위(0,0)는 화면 오른쪽 위(1,0)에 보인다
        near(Focus.frameToDisplay(0.0, 0.0, 90), 1.0, 0.0)
        near(Focus.displayToFrame(1.0, 0.0, 90), 0.0, 0.0)
        near(Focus.frameToDisplay(0.0, 0.0, 270), 0.0, 1.0)
        near(Focus.frameToDisplay(0.0, 0.0, 180), 1.0, 1.0)
        near(Focus.displayToFrame(0.3, 0.4, 0), 0.3, 0.4)
    }

    @Test fun frameToFovHandlesAspectCrop() {
        // 720x480(3:2)은 4:3 화각에서 위아래가 잘린다
        near(Focus.frameToFov(0.5, 0.5, 720, 480, 4000, 3000), 0.5, 0.5)
        near(Focus.frameToFov(0.0, 0.0, 720, 480, 4000, 3000), 0.0, 0.5 - 0.5 * (4.0 / 3) / 1.5)
        // 16:9도 위아래
        near(Focus.frameToFov(1.0, 1.0, 1920, 1080, 4000, 3000), 1.0, 0.5 + 0.5 * (4.0 / 3) / (16.0 / 9))
        // 1:1이면 좌우가 잘린다
        near(Focus.frameToFov(0.0, 0.0, 480, 480, 4000, 3000), 0.5 - 0.5 * 1.0 / (4.0 / 3), 0.0)
    }

    @Test fun regionStaysInsideFov() {
        assertArrayEquals(intArrayOf(1800, 1350, 2200, 1650), Focus.region(0.5, 0.5, 0, 0, 4000, 3000))
        // 가장자리는 안으로 밀어 넣는다
        assertArrayEquals(intArrayOf(0, 0, 400, 300), Focus.region(0.0, 0.0, 0, 0, 4000, 3000))
        assertArrayEquals(intArrayOf(3600, 2700, 4000, 3000), Focus.region(1.0, 1.0, 0, 0, 4000, 3000))
        // 크롭 영역(원점이 0이 아님)
        assertArrayEquals(intArrayOf(1000, 750, 1200, 900), Focus.region(0.0, 0.0, 1000, 750, 2000, 1500))
    }

    @Test fun supportAndApplied() {
        val full = FocusSupport(1, true, true)
        assertEquals(listOf("auto", "point", "far"), full.modes)
        assertEquals(listOf("auto"), FocusSupport(0, true, false).modes)
        assertEquals(listOf("auto", "far"), FocusSupport(0, false, true).modes)
        assertEquals("point", Focus.applied("point", full))
        assertEquals("auto", Focus.applied("far", FocusSupport(1, true, false)))
        assertEquals("auto", Focus.applied("point", null))
        assertEquals("inactive", Focus.stateName(0))
        assertEquals("focused", Focus.stateName(2))
        assertEquals(null, Focus.stateName(null))
    }

    @Test fun configFields() {
        val c = CamConfig.merge(CamConfig(), JSONObject("""{"focus_mode":"point","focus_x":0.25,"focus_y":1.0}"""))
        assertEquals("point", c.focusMode)
        assertEquals(0.25, c.focusX, 0.0)
        assertTrue(c.focusChanged(CamConfig()))
        assertFalse(c.needsPipelineRestart(CamConfig()))
        assertEquals(c, CamConfig.fromJson(c.toJson()))
        for (bad in listOf("""{"focus_mode":"macro"}""", """{"focus_x":1.5}""", """{"focus_y":-0.1}""", """{"focus_mode":1}""")) {
            try { CamConfig.merge(CamConfig(), JSONObject(bad)); fail(bad) } catch (_: ConfigException) {}
        }
        // 지점 초점 AF 방식
        val af = CamConfig.merge(CamConfig(), JSONObject("""{"focus_af":"video"}"""))
        assertEquals("video", af.focusAf)
        assertTrue(af.focusChanged(CamConfig()))
        assertEquals("once", CamConfig().focusAf)
        try { CamConfig.merge(CamConfig(), JSONObject("""{"focus_af":"fast"}""")); fail() } catch (e: ConfigException) { assertEquals("bad_focus_af", e.code) }
        assertEquals("auto", Focus.afModeName(1))
        assertEquals("continuous_video", Focus.afModeName(3))
        // 예전 설정 파일(초점 필드 없음)은 기본값
        val old = CamConfig.fromJson(JSONObject("""{"fps":24}"""))
        assertEquals("auto", old.focusMode)
        assertEquals(0.5, old.focusX, 0.0)
    }

    @Test fun lensJsonHasFocusButStoreDoesNot() {
        val l = Lenses.build(LensTest.S21_LIKE).first().copy(focus = FocusSupport(1, true, true))
        val j = l.toJson()
        assertEquals(3, j.getJSONArray("focus_modes").length())
        assertEquals(1, j.getInt("af_regions"))
        assertTrue(j.getBoolean("manual_focus"))
        val s = l.toStore()
        assertFalse(s.has("focus_modes"))
        assertEquals(null, LensInfo.fromStore(s).focus)
    }
}
