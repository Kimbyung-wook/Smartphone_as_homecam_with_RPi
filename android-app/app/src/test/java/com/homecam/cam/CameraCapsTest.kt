package com.homecam.cam

import com.homecam.cam.core.CameraCaps
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 카메라 능력 진단(IFC-05 `camera_caps`) 정리 */
class CameraCapsTest {
    private val sizes = listOf(4000 to 3000, 1920 to 1080, 640 to 480, 1280 to 960, 1440 to 1080, 1920 to 1440, 2560 to 1920,
        2048 to 1536, 960 to 720, 3264 to 2448, 320 to 240, 1280 to 960, 800 to 600, 1024 to 768)

    @Test fun levelNames() {
        assertEquals("limited", CameraCaps.levelName(0))
        assertEquals("full", CameraCaps.levelName(1))
        assertEquals("legacy", CameraCaps.levelName(2))
        assertEquals("level_3", CameraCaps.levelName(3))
        assertEquals("external", CameraCaps.levelName(4))
        assertEquals("9", CameraCaps.levelName(9))
        assertEquals("unknown", CameraCaps.levelName(null))
    }

    @Test fun keepsOnlyFourThreeSortedWithoutDuplicates() {
        val f = CameraCaps.fourThree(sizes)
        assertTrue(f.all { (w, h) -> w * 3 == h * 4 })
        assertFalse(1920 to 1080 in f)
        assertEquals(f.distinct(), f)
        assertEquals(f.sortedBy { it.first }, f)
        assertEquals(320 to 240, f.first())
    }

    @Test fun queryTargetsAreBoundedAndAboveAnalysis() {
        val q = CameraCaps.queryTargets(sizes)
        assertTrue(q.size <= CameraCaps.QUERY_MAX)
        assertTrue(q.all { it.first in CameraCaps.QUERY_MIN_W..CameraCaps.QUERY_MAX_W })
        assertTrue(1280 to 960 in q && 1440 to 1080 in q && 1920 to 1440 in q)
        assertFalse(640 to 480 in q)
        assertFalse(4000 to 3000 in q)
    }

    @Test fun fps30FromMinFrameDuration() {
        assertEquals(true, CameraCaps.Yuv(1280, 960, 33_333_333L).fps30)
        assertEquals(false, CameraCaps.Yuv(4000, 3000, 50_000_000L).fps30)
        assertNull(CameraCaps.Yuv(1280, 960, null).fps30)
    }

    @Test fun jsonKeepsUnknownAsNull() {
        val j = CameraCaps.json(3, null, 640, 480,
            listOf(CameraCaps.Yuv(1280, 960, 33_333_333L, true), CameraCaps.Yuv(4000, 3000, null, null)), null, 42L, "UnsupportedOperationException")
        assertEquals("level_3", j.getString("hardware_level"))
        assertTrue(j.isNull("max_proc_streams"))
        assertTrue(j.isNull("three_streams"))
        assertEquals(640, j.getJSONArray("analysis_size").getInt(0))
        val a = j.getJSONArray("yuv_4_3")
        assertEquals(33.3, a.getJSONObject(0).getDouble("min_frame_ms"), 1e-9)
        assertTrue(a.getJSONObject(0).getBoolean("four_streams"))
        assertTrue(a.getJSONObject(1).isNull("fps30"))
        assertTrue(a.getJSONObject(1).isNull("four_streams"))
        assertEquals(42L, j.getLong("query_ms"))
        assertEquals("UnsupportedOperationException", j.getString("error"))
        // 문자열로 바꿔도 같은 키가 남는다(웹이 그대로 읽는다)
        assertEquals(j.keys().asSequence().toSet(), JSONObject(j.toString()).keys().asSequence().toSet())
    }
}
