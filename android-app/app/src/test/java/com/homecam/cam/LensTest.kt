package com.homecam.cam

import com.homecam.cam.core.LensCandidate
import com.homecam.cam.core.Lenses
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LensTest {
    companion object {
        /** Galaxy S21 Ultra와 비슷한 구성(센서 크기는 대략값) */
        val S21_LIKE = listOf(
            LensCandidate("0", "back", 6.7, 9.6, 7.2, 1.0, 8.0, public = true),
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
}
