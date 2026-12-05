package com.homecam.cam

import com.homecam.cam.core.OrientationFilter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OrientationTest {
    private val g = 9.8f

    @Test fun rawDegreesForUprightAndSides() {
        // 세로로 세움(위쪽이 하늘): 가속도 y = +g
        assertEquals(0, OrientationFilter.rawDegrees(0f, g, 0f))
        // 시계 방향으로 90° 돌림(왼쪽 옆면이 위): x = -g... OrientationEventListener 기준 90
        assertEquals(90, OrientationFilter.rawDegrees(-g, 0f, 0f))
        assertEquals(270, OrientationFilter.rawDegrees(g, 0f, 0f))
        assertEquals(180, OrientationFilter.rawDegrees(0f, -g, 0f))
        // 바닥에 누움
        assertNull(OrientationFilter.rawDegrees(0.5f, 0.5f, g))
    }

    @Test fun quantizeWithHysteresis() {
        assertEquals(0, OrientationFilter.quantize(40, null))
        assertEquals(90, OrientationFilter.quantize(50, null))
        assertEquals(0, OrientationFilter.quantize(350, null))
        // 지금 0이면 60°까지는 그대로, 넘으면 90
        assertEquals(0, OrientationFilter.quantize(58, 0))
        assertEquals(90, OrientationFilter.quantize(62, 0))
    }

    @Test fun changesOnlyAfterStableTime() {
        val f = OrientationFilter(stableMs = 2_000)
        var t = 0L
        repeat(15) { f.update(0f, g, 0f, t); t += 200 }
        assertEquals(0, f.orientation)
        // 가로로 돌렸다가 1초 만에 되돌리면 바뀌지 않음
        repeat(5) { f.update(-g, 0f, 0f, t); t += 200 }
        repeat(10) { f.update(0f, g, 0f, t); t += 200 }
        assertEquals(0, f.orientation)
        // 가로로 3초 두면 90으로 바뀜
        var changed = false
        repeat(15) { changed = f.update(-g, 0f, 0f, t) || changed; t += 200 }
        assertTrue(changed)
        assertEquals(90, f.orientation)
        // 바닥에 눕혀도 마지막 값 유지
        repeat(20) { assertFalse(f.update(0f, 0f, g, t)); t += 200 }
        assertEquals(90, f.orientation)
    }

    @Test fun stableTimeCountsSensorTimestamps() {
        assertEquals(1_234L, OrientationFilter.eventMs(1_234_567_890L))
        // 센서는 0.2초마다 재고, 값은 묶음으로 늦게 도착한다. 유지 시간은 잰 시각(이벤트 시각)으로 센다
        val f = OrientationFilter(stableMs = 2_000, saved = 0)
        var tNs = 10_000_000_000L
        repeat(5) { f.update(0f, g, 0f, OrientationFilter.eventMs(tNs)); tNs += 200_000_000L }
        // 90°로 돌린 뒤 몇 번째 값에서 바뀌는지 센다. 필터 지연(2~3개) + 2초(10개) 안쪽이어야 한다
        var changedAt = -1
        for (i in 0 until 30) {
            if (f.update(-g, 0f, 0f, OrientationFilter.eventMs(tNs)) && changedAt < 0) changedAt = i
            tNs += 200_000_000L
        }
        assertEquals(90, f.orientation)
        assertTrue("changedAt=$changedAt", changedAt in 10..13)
    }

    @Test fun defaultStableTimeIsOneSecond() {
        val f = OrientationFilter(saved = 0)
        var t = 0L
        repeat(5) { f.update(0f, g, 0f, t); t += 200 }
        // 0.6초 만에 되돌리면 바뀌지 않음
        repeat(3) { assertFalse(f.update(-g, 0f, 0f, t)); t += 200 }
        repeat(10) { assertFalse(f.update(0f, g, 0f, t)); t += 200 }
        assertEquals(0, f.orientation)
        // 계속 두면 필터 지연(2~3개) + 1초(5개) 안쪽에서 바뀜
        var changedAt = -1
        for (i in 0 until 20) {
            if (f.update(-g, 0f, 0f, t) && changedAt < 0) changedAt = i
            t += 200
        }
        assertEquals(90, f.orientation)
        assertTrue("changedAt=$changedAt", changedAt in 5..8)
    }

    @Test fun unknownUntilFirstStableReading() {
        val f = OrientationFilter()
        assertEquals("waiting", f.state)
        f.update(0f, 0f, g, 0)
        assertNull(f.orientation)
        assertEquals("flat", f.state)
        var t = 0L
        repeat(3) { f.update(0f, g, 0f, t); t += 300 }
        assertEquals("waiting", f.state)
        repeat(20) { f.update(0f, g, 0f, t); t += 200 }
        assertEquals("ok", f.state)
        repeat(20) { f.update(0f, 0f, g, t); t += 200 }
        assertEquals("flat", f.state)
        assertEquals(0, f.orientation)
    }

    @Test fun savedOrientationUsedUntilSensorConfirms() {
        val f = OrientationFilter(saved = 90)
        assertEquals(90, f.orientation)
        assertEquals("saved", f.source)
        var t = 0L
        // 처음부터 누워 있으면 저장 값을 그대로 쓴다
        repeat(20) { assertFalse(f.update(0f, 0f, g, t)); t += 200 }
        assertEquals(90, f.orientation)
        assertEquals("saved", f.source)
        assertEquals("flat", f.state)
        // 저장 값과 같은 자세로 세우면 바뀐 것은 없지만 센서로 확인됨
        repeat(3) { f.update(-g, 0f, 0f, t); t += 200 }
        assertEquals("sensor", f.source)
        assertEquals("ok", f.state)
        // 저장 값과 다르게 세우면 유지 시간 뒤 바뀜
        val g2 = OrientationFilter(saved = 90)
        t = 0
        g2.update(0f, g, 0f, t); t += 200
        assertEquals("waiting", g2.state)
        var changed = false
        repeat(20) { changed = g2.update(0f, g, 0f, t) || changed; t += 200 }
        assertTrue(changed)
        assertEquals(0, g2.orientation)
        assertEquals("sensor", g2.source)
        assertNull(OrientationFilter().source)
    }

    @Test fun rotationForBackAndFront() {
        // 후면 센서 90(대부분 스마트폰): 세로로 세우면 90, 시계 방향 90° 돌리면 180, 반시계(270)면 0
        assertEquals(90, OrientationFilter.rotation(90, false, 0))
        assertEquals(180, OrientationFilter.rotation(90, false, 90))
        assertEquals(0, OrientationFilter.rotation(90, false, 270))
        // 전면 센서 270
        assertEquals(270, OrientationFilter.rotation(270, true, 0))
        assertEquals(180, OrientationFilter.rotation(270, true, 90))
        assertNull(OrientationFilter.rotation(90, false, null))
    }
}
