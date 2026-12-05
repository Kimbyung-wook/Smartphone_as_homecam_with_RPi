package com.homecam.cam

import com.homecam.cam.core.LensCandidate
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.SizeOption
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LensTest {
    companion object {
        /** Galaxy S21 Ultra와 비슷한 구성(센서 크기는 대략값) */
        val S21_LIKE = listOf(
            LensCandidate(
                "0", "back", 6.7, 9.6, 7.2, 1.0, 8.0, public = true,
                hqSizes = listOf(SizeOption(1280, 720, listOf(15, 30)), SizeOption(3840, 2160, listOf(30)), SizeOption(1920, 1080, listOf(15, 24, 30))),
                lqSizes = listOf(SizeOption(640, 480, listOf(30)), SizeOption(720, 480, listOf(15, 30))),
            ),
            LensCandidate("1", "front", 3.2, 6.4, 4.8, 1.0, 4.0, public = true),
            LensCandidate("2", "back", 2.2, 5.6, 4.2, 1.0, 4.0, public = true),
            LensCandidate("50", "back", 9.0, 4.0, 3.0, 1.0, 4.0, public = false),
            LensCandidate("52", "back", 30.6, 4.0, 3.0, 10.0, 30.0, public = false),
        )
    }

    @Test fun buildOrdersAndClassifies() {
        val l = Lenses.build(S21_LIKE)
        assertEquals(listOf("cam-2", "cam-0", "cam-50", "cam-52", "cam-1"), l.map { it.id })
        assertEquals(listOf("ultrawide", "wide", "tele", "tele", "wide"), l.map { it.kind })
        assertEquals(1.0, l[1].opticalX!!, 0.0)
        assertTrue(l[1].isDefault)
        assertEquals(1, l.count { it.isDefault })
        // 전면은 전면 기본 렌즈 대비
        assertEquals(1.0, l[4].opticalX!!, 0.0)
        assertTrue(l[3].opticalX!! > 5)
    }

    @Test fun resolveFallsBackToDefault() {
        val l = Lenses.build(S21_LIKE)
        val d = Lenses.resolve(l, "", 3.0)!!
        assertEquals("cam-0", d.lens.id); assertEquals(3.0, d.zoom, 0.0); assertFalse(d.missing)
        val t = Lenses.resolve(l, "cam-52", 1.0)!!
        assertEquals("cam-52", t.lens.id); assertEquals(10.0, t.zoom, 0.0)
        val gone = Lenses.resolve(l, "cam-77", 5.0)!!
        assertEquals("cam-0", gone.lens.id); assertEquals(1.0, gone.zoom, 0.0); assertTrue(gone.missing)
        val blocked = Lenses.resolve(l, "cam-52", 12.0, setOf("cam-52"))!!
        assertTrue(blocked.missing)
        assertNull(Lenses.resolve(emptyList(), "", 1.0))
    }

    @Test fun storeRoundTripNeedsSameKey() {
        val l = Lenses.build(S21_LIKE)
        val o = Lenses.toStore("k1", l)
        assertEquals(l, Lenses.fromStore(o, "k1"))
        assertNull(Lenses.fromStore(o, "k2"))
        // IFC 응답에는 카메라 ID 대신 id만
        assertFalse(Lenses.toJson(l).getJSONArray("lenses").getJSONObject(0).has("camera_id"))
    }

    @Test fun sizesSortedLargestFirstAndSerialized() {
        val main = Lenses.build(S21_LIKE).first { it.isDefault }
        assertEquals(listOf(3840, 1920, 1280), main.hqSizes.map { it.w })
        assertEquals(listOf(720, 640), main.lqSizes.map { it.w })
        val j = main.toJson()
        assertEquals(1080, j.getJSONArray("hq_sizes").getJSONObject(1).getInt("h"))
        assertEquals(24, j.getJSONArray("hq_sizes").getJSONObject(1).getJSONArray("fps").getInt(1))
        // 크기 목록이 없는 렌즈도 빈 배열로
        assertEquals(0, Lenses.build(S21_LIKE).first { it.id == "cam-1" }.toJson().getJSONArray("lq_sizes").length())
    }
}
