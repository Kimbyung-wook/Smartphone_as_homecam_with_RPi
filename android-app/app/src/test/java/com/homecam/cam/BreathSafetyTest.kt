package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.MotionDetector
import com.homecam.cam.core.BreathEstimator.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.min
import kotlin.math.sin

/** 호흡 추정: 재면 안 될 때 숫자를 내지 않는지. 이 시험이 더 중요하다 */
class BreathSafetyTest {
    private fun assertNeverMeasures(rs: List<BreathEstimator.Result>) {
        assertTrue(describe(rs), rs.none { it.state == State.MEASURING })
        assertTrue(rs.all { it.bpm == null })
    }

    @Test fun emptyBed() {
        for (seed in 1L..3L) assertNeverMeasures(Scene(seed = seed, noise = 3.0).run(40.0))
    }

    @Test fun emptyBedRocked() {
        assertNeverMeasures(Scene(cameraX = wave(1.0, 1.5), cameraY = wave(1.0, 0.5)).run(35.0))
    }

    @Test fun emptyBedVibrating() {
        assertNeverMeasures(Scene(cameraX = wave(9.3, 1.5), cameraY = wave(6.0, 0.8)).run(35.0))
    }

    @Test fun lightFlicker() {
        assertNeverMeasures(Scene(light = { 1 + 0.08 * sin(2 * PI * 0.8 * it) }).run(35.0))
    }

    @Test fun irregularBlanketMotion() {
        for (seed in 1L..3L) {
            val rnd = Random(seed)
            val f = DoubleArray(24) { 0.2 + 1.8 * rnd.nextDouble() }
            val p = DoubleArray(24) { 2 * PI * rnd.nextDouble() }
            val move = { t: Double -> f.indices.sumOf { 0.2 * sin(2 * PI * f[it] * t + p[it]) } }
            assertNeverMeasures(Scene(move, seed = seed).run(40.0))
        }
    }

    @Test fun rockingAtBreathRhythm() {
        assertNeverMeasures(Scene(wave(0.8, 0.8), cameraX = wave(0.8, 1.5)).run(35.0))
    }

    /**
     * 알려진 한계. 한곳만 규칙적으로 1Hz로 움직이면(가벼운 토닥임, 선풍기 바람에 떨리는 이불) 호흡과 구별하지 못하고 숫자를 낸다.
     * 이 시험은 그 동작이 옳다는 뜻이 아니다. 구별하는 방법을 넣으면 기대값을 뒤집는다.
     */
    @Test fun knownLimitLocalRhythmLooksLikeBreathing() {
        assertEquals(State.MEASURING, Scene(wave(1.0, 1.0)).run(25.0).last().state)
    }

    /**
     * 알려진 한계. 기기 잡음 제거가 1초마다 켜지고 꺼지면(0.5Hz) 빈 침대에서도 그 주기(분당 약 30회)로 숫자를 낸다.
     * 화면 전체의 화질이 규칙적으로 바뀌면 점 위치가 조금씩 같이 흔들리기 때문으로 본다. 실제 카메라가 이렇게 규칙적으로 바꾸는지는 모른다.
     * 이 시험은 그 동작이 옳다는 뜻이 아니다. 구별하는 방법을 넣으면 기대값을 뒤집는다.
     */
    @Test fun knownLimitPeriodicDenoiseLooksLikeBreathing() {
        val rs = Scene(noise = 6.0, smooth = { if ((it.toInt() % 2) == 0) 0.0 else 0.8 }).run(30.0)
        val m = rs.filter { it.state == State.MEASURING }
        assertTrue(describe(rs), m.isNotEmpty())
        for (r in m) assertEquals(30.0, r.bpm!!, 3.0)
    }

    @Test fun darkOrFlatImageHasNoFeatures() {
        val rs = Scene(wave(0.7, 0.8), contrast = 0.5f).run(20.0)
        assertNeverMeasures(rs)
        assertEquals("few_features", rs.last().reason)
    }

    @Test fun oldNumberDisappearsWhenMotionStops() {
        val rs = Scene({ t -> if (t < 26.0) 0.8 * sin(2 * PI * 0.75 * t) else 0.0 }).run(45.0)
        assertTrue(describe(rs), rs.any { it.state == State.MEASURING && rs.sec(it) < 26 })
        val lastSeen = rs.sec(rs.last { it.state == State.MEASURING })
        assertTrue("측정값이 멈춘 뒤 ${lastSeen - 26}초 동안 남음", lastSeen - 26 <= 6.0)
        assertEquals(State.NO_SIGNAL, rs.last().state)
        assertNull(rs.last().bpm)
    }

    @Test fun rollingOverStopsAndRestartsMeasuring() {
        val shift = { t: Double -> ((t - 24) / 1.0).coerceIn(0.0, 1.0) * 25 }
        val rs = Scene(wave(0.7, 0.8), bodyShift = shift).run(52.0)
        assertTrue(rs.any { it.state == State.MEASURING && rs.sec(it) < 24 })
        val move = rs.filter { it.state == State.MOVING }
        assertTrue(describe(rs), move.isNotEmpty())
        assertTrue("start ${rs.sec(move.first())}", rs.sec(move.first()) in 24.0..24.6)
        assertTrue(rs.none { it.state == State.MEASURING && rs.sec(it) in 24.6..39.0 })
        assertEquals(State.MEASURING, rs.last().state)
        assertEquals(42.0, rs.last().bpm!!, 2.0)
    }

    @Test fun frameGapStartsOver() {
        val est = BreathEstimator()
        val scene = Scene(wave(0.7, 0.8))
        assertEquals(State.MEASURING, scene.run(25.0, est).last().state)
        val t = 28.0
        for (i in 0..5) est.addFrame(scene.frame(t + i / 30.0), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + ((t + i / 30.0) * 1e9).toLong())
        assertFalse(est.last.state == State.MEASURING)
        assertNull(est.last.bpm)
    }
}

/**
 * 거치대를 침대에 붙인 카메라: 카메라와 침대가 함께 움직여 화면에서 침대는 가만히 있고 침대 밖의 방이 움직인다.
 * 방을 이루는 점이 한 덩어리로 주기 있게 움직이므로 숨으로 잘못 잴 수 있다(0.3.31에서 빈 침대에 방의 주기를 냄).
 * 빈 침대에서 숫자가 한 번이라도 나오면 실패다
 */
class BreathBedMountTest {
    private class Geo(val name: String, val bed: Area, val bedRoi: List<Double>)
    private val geos = listOf(
        Geo("가운데 침대(방 44%)", Area { x, y -> x in 40f..280f && y in 30f..210f }, listOf(0.125, 0.125, 0.75, 0.75)),
        Geo("방 오른쪽 10%", Area { x, _ -> x < 288f }, listOf(0.0, 0.0, 0.9, 1.0)),
        Geo("방 오른쪽 30%", Area { x, _ -> x < 224f }, listOf(0.0, 0.0, 0.7, 1.0)),
        Geo("방 위·왼쪽 37%", Area { x, y -> x > 60f && y > 50f }, listOf(0.19, 0.21, 0.81, 0.79)),
        Geo("방 55%(침대 왼쪽 아래)", Area { x, y -> x < 200f && y > 70f }, listOf(0.0, 0.29, 0.625, 0.71)),
    )
    /**
     * 방의 움직임. 시각마다 계수(a)를 한 번 구하고, 화면 위치마다 a로 이동을 만든다(프레임마다 수만 번 불리므로 가볍게)
     * @property kind 0 = 평행 이동(가로 a, 세로 0.4a 또는 [vy]배), 1 = 회전(a rad), 2 = 확대(a)
     */
    private class Mot(val name: String, val kind: Int, val vx: Double = 1.0, val vy: Double = 0.4, val a: (Double) -> Double)
    private val mots = listOf(
        Mot("이동 0.75Hz 2px", 0) { t -> 2 * sin(2 * PI * 0.75 * t) },
        Mot("이동 0.5Hz 0.5px(1px 미만)", 0) { t -> 0.5 * sin(2 * PI * 0.5 * t) },
        Mot("세로 1Hz 1px", 0, vx = 0.0, vy = 1.0) { t -> sin(2 * PI * t) },
        Mot("회전 1Hz", 1) { t -> 0.012 * sin(2 * PI * t) },
        Mot("원근(확대) 1Hz", 2) { t -> 0.012 * sin(2 * PI * t) },
        Mot("잦아듦 1Hz 3px", 0) { t -> 3 * exp(-t / 8) * sin(2 * PI * t) },
    )

    private fun scene(g: Geo, m: Mot, chest: ((Double) -> Double)?, seed: Long = 1, contrast: Float = 25f, shift: (Double) -> Double = { 0.0 }): Scene {
        var lastT = Double.NaN
        var a = 0.0
        fun coef(t: Double): Double { if (t != lastT) { lastT = t; a = m.a(t) }; return a }
        return Scene(chest, seed = seed, contrast = contrast, bodyShift = shift,
            fieldX = { t, x, y -> if (g.bed.has(x, y)) 0f else when (m.kind) { 0 -> (m.vx * coef(t)).toFloat(); 1 -> (-coef(t) * (y - 120)).toFloat(); else -> (coef(t) * (x - 160)).toFloat() } },
            fieldY = { t, x, y -> if (g.bed.has(x, y)) 0f else when (m.kind) { 0 -> (m.vy * coef(t)).toFloat(); 1 -> (coef(t) * (x - 160)).toFloat(); else -> (coef(t) * (y - 120)).toFloat() } })
    }

    /** 영역 [x, y, w, h]를 화면 안으로 자른다 */
    private fun clip(l: List<Double>): FloatArray {
        val x = l[0].coerceIn(0.0, 1.0); val y = l[1].coerceIn(0.0, 1.0)
        return floatArrayOf(x.toFloat(), y.toFloat(), min(l[2], 1 - x).toFloat(), min(l[3], 1 - y).toFloat())
    }

    private fun rois(g: Geo) = listOf<Pair<String, FloatArray?>>(
        "없음" to null,
        "침대" to clip(g.bedRoi),
        "방이 조금 걸침" to clip(listOf(g.bedRoi[0] - 0.03, g.bedRoi[1] - 0.03, g.bedRoi[2] + 0.06, g.bedRoi[3] + 0.06)),
        "25%" to clip(listOf(0.25, 0.25, 0.5, 0.5)),
        "5%" to clip(listOf(0.388, 0.388, 0.224, 0.224)),
    )

    /** 빈 침대 + 방 흔들림: 방의 넓이(10~55%), 흔들림(1px 미만, 세로, 회전, 원근, 잦아듦), 영역, 무늬(seed), 대비를 바꿔도 숫자를 내지 않는다 */
    @Test fun emptyBedNeverMeasures() {
        var k = 0
        for (g in geos) for (mi in 0 until 3) {
            val m = mots[(geos.indexOf(g) + 2 * mi) % mots.size]
            val seed = listOf(1L, 7L, 23L)[k % 3]
            val contrast = listOf(25f, 15f, 60f)[(k / 3) % 3]
            k++
            val rois = rois(g)
            val all = scene(g, m, null, seed, contrast).runAll(25.0, rois.map { BreathEstimator(BreathEstimator.Config(roi = it.second)) })
            for ((k, rs) in all.withIndex())
                assertTrue("${g.name} / ${m.name} / 영역 ${rois[k].first} / seed $seed / 대비 $contrast: ${describe(rs)}", rs.none { it.state == State.MEASURING })
        }
    }

    /**
     * 숨 0.75Hz + 방 흔들림: 숫자를 내면 맞아야 한다(±2). 방이 숨과 다른 주기면 영역을 그렸을 때 흔들리는 동안에도 잰다.
     * 방이 숨과 같은 주기면 숫자를 내지 않는다
     */
    @Test fun breathingWithRoomShakeIsRightOrSilent() {
        val g = geos[0]
        val shakes = listOf(Mot("이동 0.5Hz 2px", 0) { t -> 2 * sin(2 * PI * 0.5 * t) }, Mot("이동 1Hz 0.5px", 0) { t -> 0.5 * sin(2 * PI * t) }, mots[3], mots[5])
        val rs5 = rois(g)
        for (m in shakes) for ((k, rs) in scene(g, m, wave(0.75, 0.8)).runAll(40.0, rs5.map { BreathEstimator(BreathEstimator.Config(roi = it.second)) }).withIndex()) {
            val (rn, roi) = rs5[k]
            val label = "${m.name} / 영역 $rn: ${describe(rs)}"
            assertTrue(label, rs.filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 45.0) <= 2.0 })
            if (roi != null) assertTrue(label, rs.count { it.state == State.MEASURING && rs.sec(it) >= 16 } > rs.count { rs.sec(it) >= 16 } * 0.8)
        }
        val same = Mot("이동 0.75Hz 1px", 0) { t -> sin(2 * PI * 0.75 * t) }
        val r4 = rois(g).take(4)
        for ((k, rs) in scene(g, same, wave(0.75, 0.8)).runAll(40.0, r4.map { BreathEstimator(BreathEstimator.Config(roi = it.second)) }).withIndex())
            assertTrue("숨과 같은 주기 / 영역 ${r4[k].first}: ${describe(rs)}", rs.none { it.state == State.MEASURING })
    }

    /** 가까이서 찍어 가슴이 크게 보여도(타원 2배) 숨을 한 덩어리의 흔들림으로 빼지 않는다 */
    @Test fun closeUpChestStillMeasures() {
        for (est in listOf(BreathEstimator(), BreathEstimator(BreathEstimator.Config(roi = floatArrayOf(0.125f, 0.125f, 0.75f, 0.75f))))) {
            val rs = Scene(wave(0.75, 0.8), chestScale = 2f).run(40.0, est)
            assertEquals(describe(rs), State.MEASURING, rs.last().state)
            assertEquals(45.0, rs.last().bpm!!, 2.0)
        }
    }

    /** 영역 밖(방)에서 사람이 지나가도 측정이 이어지고 숫자가 틀어지지 않는다 */
    @Test fun personWalkingOutsideRoi() {
        val walker = { t: Double, x: Float, y: Float -> val wx = -40 + 40 * t; if (x in wx.toFloat()..(wx + 40).toFloat() && y in 20f..100f) 137f else 0f }
        val rs = Scene(wave(0.75, 0.8), fieldX = walker).run(40.0, BreathEstimator(BreathEstimator.Config(roi = floatArrayOf(0.25f, 0.25f, 0.5f, 0.5f))))
        val after = rs.filter { rs.sec(it) >= 16 }
        assertTrue(describe(rs), after.count { it.state == State.MEASURING } > after.size * 0.9)
        assertTrue(rs.filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 45.0) <= 2.0 })
    }

    /**
     * 기존 움직임 감지(화면 차이)가 방의 흔들림을 움직임으로 봐도(합성에서는 무늬 대비를 높여야 그렇게 봄), 기준(침대)을 믿을 수 있고
     * 흔들림을 뺀 뒤 움직인 점이 문턱 아래면 멈추지 않는다. 뒤척임처럼 뺀 뒤에도 움직인 점이 남으면 그대로 멈춘다.
     * 영역이 없으면 방의 점도 측정 점이라, 방이 0.1초에 1.5px([BreathEstimator.Config.movePx]) 넘게 움직이면 움직인 점으로 멈춘다(문턱은 그대로 둠)
     */
    @Test fun detectorShakeIsExplained() {
        val g = geos[0]
        val m = Mot("이동 1Hz 3px", 0, vy = 1.0 / 3) { t -> 3 * sin(2 * PI * t) }
        fun run(roi: List<Double>?, shift: (Double) -> Double): Pair<List<BreathEstimator.Result>, Double> {
            val sc = scene(g, m, wave(0.75, 0.8), contrast = 70f, shift = shift)
            val det = MotionDetector()
            val zones = CamConfig(breathRoi = roi).breathZoneMask()
            val est = BreathEstimator(BreathEstimator.Config(roi = roi?.map { it.toFloat() }?.toFloatArray()))
            val out = ArrayList<BreathEstimator.Result>()
            var ext = false
            var fired = 0
            for (i in 0 until 40 * 30) {
                val t = i / 30.0
                val f = sc.frame(t)
                if (i % 3 == 0) { ext = det.process(f, Scene.W, Scene.H, Scene.W, 1, 50, zones); if (ext) fired++ }
                est.addFrame(f, Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong(), ext)?.let { out += it }
            }
            return out to fired / 400.0
        }
        val (rs0, fired) = run(listOf(0.125, 0.125, 0.75, 0.75)) { 0.0 }
        assertTrue("감지기가 흔들림을 움직임으로 봄: $fired", fired > 0.3)
        assertTrue(describe(rs0), rs0.none { it.state == State.MOVING })
        assertEquals(describe(rs0), State.MEASURING, rs0.last().state)
        assertEquals(45.0, rs0.last().bpm!!, 2.0)
        // 영역 없음: 방의 점이 0.1초에 약 1.9px 움직여 움직인 점으로 멈춘다(알려진 한계, 숫자는 내지 않음)
        val (none, _) = run(null) { 0.0 }
        assertTrue(describe(none), none.none { it.state == State.MEASURING })
        // 뒤척임은 그대로 멈춘다
        val (rs, _) = run(listOf(0.125, 0.125, 0.75, 0.75)) { t -> ((t - 26) / 1.0).coerceIn(0.0, 1.0) * 25 }
        assertTrue(describe(rs), rs.any { it.state == State.MOVING && rs.sec(it) in 26.0..29.0 })
    }
}

/**
 * 거치대를 침대에 붙인 카메라의 빈 침대 안전 시험(PM이 만든 144회). 침대는 가만히 있고 방만 움직인다.
 * - 방의 자리 8가지(왼쪽 20%, 위 25%, 아래 35%, 좁은 테두리, 대각, 양옆, 방 70%, 오른쪽 45%)
 * - 흔들림 6가지(0.33~1.3Hz, 0.3~3px). 2배 주기 성분 25%가 섞이고, 절반은 벽과 바닥이 다른 크기로 움직인다
 * - 영역 6가지(없음, 화면 전체, 가운데 60%, 왼쪽 반, 오른쪽 아래, 작게), 대비 20/35/80, 잡음 1/3
 * 숫자가 한 번이라도 나오면 실패. 오래 걸려서 8묶음으로 나눠 동시에 돈다
 */
private object RoomSweep {
    private val beds = listOf<Pair<String, Area>>(
        "왼쪽20" to Area { x, _ -> x > 64f }, "위25" to Area { _, y -> y > 60f }, "아래35" to Area { _, y -> y < 156f },
        "테두리좁게" to Area { x, y -> x in 16f..304f && y in 12f..228f }, "대각" to Area { x, y -> x + y * 1.33f > 160f },
        "양옆" to Area { x, _ -> x in 70f..250f }, "방70" to Area { x, y -> x in 90f..230f && y in 60f..200f }, "오른쪽45" to Area { x, _ -> x < 176f })
    /** 이름, 주파수(Hz), 가로·세로 진폭(px) */
    private val mots = listOf(
        Triple("0.33Hz", 0.33, 1.5 to 0.3), Triple("0.6Hz", 0.6, 1.0 to 1.0), Triple("0.9Hz", 0.9, 0.7 to 0.2),
        Triple("1.3Hz", 1.3, 0.8 to 0.5), Triple("0.45Hz약", 0.45, 0.3 to 0.2), Triple("0.7Hz큼", 0.7, 3.0 to 1.0))
    private val rois = listOf<Pair<String, FloatArray?>>("없음" to null, "전체" to floatArrayOf(0f, 0f, 1f, 1f), "가운데60" to floatArrayOf(.2f, .2f, .6f, .6f),
        "왼쪽반" to floatArrayOf(0f, .1f, .5f, .8f), "오른쪽아래" to floatArrayOf(.45f, .4f, .5f, .55f), "작게" to floatArrayOf(.35f, .4f, .25f, .25f))

    /** 144장면. [SafetyCase.group]으로 8묶음에 나눈다 */
    fun cases(): List<SafetyCase> = buildList {
        for ((gi, g) in beds.withIndex()) for ((mi, m) in mots.withIndex()) {
            val part = (gi * mots.size + mi) % 8
            for (ri in 0 until 3) {
                val r = rois[(ri * 2 + gi + mi) % rois.size]
                val con = listOf(20f, 35f, 80f)[ri]
                val noise = listOf(1.0, 3.0)[(mi + ri) % 2]
                val two = (gi + ri) % 2 == 0
                val w = 2 * PI * m.second
                fun k(y: Float) = if (two && y > 130f) 1.6f else 1f
                add(SafetyCase("${g.first} ${m.first} 영역=${r.first} 대비=$con 잡음=$noise 두면=$two", r.second, 26.0, part) {
                    var lt = Double.NaN; var vx = 0f; var vy = 0f
                    fun c(t: Double) { if (t != lt) { lt = t; vx = (m.third.first * (sin(w * t) + 0.25 * sin(2 * w * t))).toFloat(); vy = (m.third.second * sin(w * t + 0.6)).toFloat() } }
                    Scene(null, seed = 1000L + part, contrast = con, noise = noise,
                        fieldX = { t, x, y -> if (g.second.has(x, y)) 0f else { c(t); vx * k(y) } },
                        fieldY = { t, x, y -> if (g.second.has(x, y)) 0f else { c(t); vy * k(y) } })
                })
            }
        }
    }

    fun run(part: Int) {
        val bad = ArrayList<String>()
        for (c in cases()) {
            if (c.group != part) continue
            val rs = c.scene().run(c.seconds, BreathEstimator(BreathEstimator.Config(roi = c.roi)))
            val n = rs.count { it.state == State.MEASURING }
            if (n > 0) bad += "${c.label}: ${n}회 ${describe(rs)}"
        }
        assertTrue(bad.joinToString("\n"), bad.isEmpty())
    }
}

class BreathRoomSweep0Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(0) }
class BreathRoomSweep1Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(1) }
class BreathRoomSweep2Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(2) }
class BreathRoomSweep3Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(3) }
class BreathRoomSweep4Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(4) }
class BreathRoomSweep5Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(5) }
class BreathRoomSweep6Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(6) }
class BreathRoomSweep7Test { @Test fun emptyBedNeverMeasures() = RoomSweep.run(7) }

/**
 * 방의 모양을 바꾼 빈 침대 안전 시험(RoomSweep과 다른 배치·주기·무늬). 침대는 가만히 있고 방만 움직인다.
 * - 방이 한쪽(오른쪽 25%, 아래 30%), 두 쪽(위+왼쪽), 모서리, 세 쪽, 사선, 두 면(벽마다 다른 주기)
 * - 흔들림: 3배 주기 성분, 1px 미만, 2.5px, 맥놀이, 숨과 같은 주기
 * - 영역: 없음, 전체, 오른쪽 반, 아래 반, 오른쪽 위(방이 10~50% 들어감), 침대 안쪽 16%·25%
 * 빈 침대에서 숫자가 나오면 실패. 숨이 있으면 숫자는 맞아야 하고, 방이 숨과 0.2Hz 넘게 다르면 침대 안쪽 영역에서 잰다
 */
private object RoomShape {
    /** 시험 클래스 수(fork마다 하나씩 돌므로, 한 클래스가 너무 길지 않게 나눈다) */
    const val PARTS = 8
    /** 0 = 침대, 1 = 방 면1, 2 = 방 면2(다른 주기) */
    class Lay(val name: String, val room: Zone, val chestInBed: Boolean)
    private val lays = listOf(
        Lay("오른쪽25", Zone { x, _ -> if (x > 240) 1 else 0 }, true),
        Lay("아래30", Zone { _, y -> if (y > 168) 1 else 0 }, true),
        Lay("위20+왼쪽15", Zone { x, y -> if (y < 48 || x < 48) 1 else 0 }, true),
        Lay("모서리(오른쪽위)", Zone { x, y -> if (x > 200 && y < 90) 1 else 0 }, false),
        Lay("세쪽(아래 빼고)", Zone { x, y -> if (x < 40 || x > 280 || y < 40) 1 else 0 }, true),
        Lay("두면(왼쪽벽·위벽)", Zone { x, y -> if (x < 60) 1 else if (y < 50) 2 else 0 }, true),
        Lay("사선(오른쪽아래)", Zone { x, y -> if (x * 0.5f + y > 230) 1 else 0 }, false),
        Lay("왼쪽35+아래15", Zone { x, y -> if (x < 112) 1 else if (y > 204) 2 else 0 }, false),
    )
    /** 면1의 가로 이동(세로는 vy배)과 주파수, 면2의 세로 이동 */
    class Mot(val name: String, val hz: Double, val a: (Double) -> Double, val b: (Double) -> Double, val vy: Double)
    private val mots = listOf(
        Mot("0.4Hz 1.2px+3배20%", 0.4, { t -> 1.2 * (sin(2 * PI * 0.4 * t) + 0.2 * sin(6 * PI * 0.4 * t)) }, { t -> 0.8 * sin(2 * PI * 0.55 * t) }, 0.5),
        Mot("0.55Hz 0.4px", 0.55, { t -> 0.4 * sin(2 * PI * 0.55 * t) }, { t -> 0.6 * sin(2 * PI * 1.1 * t) }, 0.7),
        Mot("0.8Hz 2.5px", 0.8, { t -> 2.5 * sin(2 * PI * 0.8 * t) }, { t -> 1.0 * sin(2 * PI * 0.4 * t) }, 0.2),
        Mot("1.1Hz 0.8px 맥놀이", 1.1, { t -> 0.8 * sin(2 * PI * 1.1 * t) * (0.6 + 0.4 * sin(2 * PI * 0.07 * t)) }, { t -> 0.5 * sin(2 * PI * 0.8 * t) }, 1.0),
        Mot("0.75Hz 1px(숨과 같음)", 0.75, { t -> sin(2 * PI * 0.75 * t) }, { t -> 0.7 * sin(2 * PI * 0.75 * t + 1) }, 0.4),
    )
    private val rois = listOf<Pair<String, FloatArray?>>("없음" to null, "전체" to floatArrayOf(0f, 0f, 1f, 1f), "오른쪽반" to floatArrayOf(.5f, 0f, .5f, 1f),
        "아래반" to floatArrayOf(0f, .5f, 1f, .5f), "오른쪽위" to floatArrayOf(.6f, 0f, .4f, .4f), "안쪽16%" to floatArrayOf(.3f, .3f, .4f, .4f), "안쪽25%" to floatArrayOf(.25f, .25f, .5f, .5f))

    private fun scene(l: Lay, m: Mot, chest: ((Double) -> Double)?, seed: Long, con: Float, noise: Double): Scene {
        var lt = Double.NaN; var va = 0.0; var vb = 0.0
        fun c(t: Double) { if (t != lt) { lt = t; va = m.a(t); vb = m.b(t) } }
        return Scene(chest, seed = seed, contrast = con, noise = noise,
            fieldX = { t, x, y -> when (l.room.of(x, y)) { 0 -> 0f; 1 -> { c(t); va.toFloat() }; else -> { c(t); (0.3 * vb).toFloat() } } },
            fieldY = { t, x, y -> when (l.room.of(x, y)) { 0 -> 0f; 1 -> { c(t); (m.vy * va).toFloat() }; else -> { c(t); vb.toFloat() } } })
    }

    /** 빈 침대 280장면(안전 시험 묶음용) */
    fun cases(): List<SafetyCase> = buildList {
        var k = 0
        for ((li, l) in lays.withIndex()) for ((mi, m) in mots.withIndex()) for ((ri, r) in rois.withIndex()) {
            val seed = 3000L + li * 7 + mi
            val con = listOf(18f, 45f, 90f)[(li + mi + ri) % 3]
            val noise = listOf(1.5, 2.5)[(li + ri) % 2]
            add(SafetyCase("${l.name} / ${m.name} / 영역 ${r.first} / 대비 $con 잡음 $noise", r.second, 26.0, (k++) % PARTS) { scene(l, m, null, seed, con, noise) })
        }
    }

    fun run(part: Int) {
        val bad = ArrayList<String>()
        var k = 0
        for ((li, l) in lays.withIndex()) for ((mi, m) in mots.withIndex()) for ((ri, r) in rois.withIndex()) {
            if ((k++) % PARTS != part) continue
            val seed = 3000L + li * 7 + mi
            val con = listOf(18f, 45f, 90f)[(li + mi + ri) % 3]
            val noise = listOf(1.5, 2.5)[(li + ri) % 2]
            val label = "${l.name} / ${m.name} / 영역 ${r.first} / 대비 $con 잡음 $noise"
            val e = scene(l, m, null, seed, con, noise).run(26.0, BreathEstimator(BreathEstimator.Config(roi = r.second)))
            if (e.any { it.state == State.MEASURING }) bad += "빈 침대 $label: ${describe(e)}"
            if (!l.chestInBed || ri < 5) continue
            val b = scene(l, m, wave(0.75, 0.8), seed, con, noise).run(36.0, BreathEstimator(BreathEstimator.Config(roi = r.second)))
            val after = b.filter { b.sec(it) >= 16 }
            val ms = after.filter { it.state == State.MEASURING }
            if (ms.any { abs(it.bpm!! - 45) > 2 }) bad += "숨 틀림 $label: ${ms.map { it.bpm!!.toInt() }.distinct()}"
            if (abs(m.hz - 0.75) >= 0.2 && l.name != "두면(왼쪽벽·위벽)" && ms.size < after.size * 0.8) bad += "숨 못 잼 $label: ${describe(after)}"
        }
        assertTrue(bad.joinToString("\n"), bad.isEmpty())
    }
}

class BreathRoomShape0Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(0) }
class BreathRoomShape1Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(1) }
class BreathRoomShape2Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(2) }
class BreathRoomShape3Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(3) }
class BreathRoomShape4Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(4) }
class BreathRoomShape5Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(5) }
class BreathRoomShape6Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(6) }
class BreathRoomShape7Test { @Test fun emptyBedNeverMeasures() = RoomShape.run(7) }

/**
 * 실기 수준 잡음(잡음1)에서의 안전 시험. 장면 320x240의 1px는 분석 영상 640x480의 2px다.
 * - 잡음1: 화소 잡음 6에 이웃 화소와 섞은 잡음. 점마다 1초 흔들림이 약 0.1px(640 기준)로 실기(가운데값 0.10px)와 같다
 * - 한계: 잡음1에서는 진폭 0.5px 미만(640 기준)의 숨을 잴 수 없다(주성분이 잡음에 묻혀 `incoherent`). 0.2px 이하는 어떤 방법으로도 이 잡음에서 숨과 잡음을 가르지 못했다
 * - 이웃 점 평균으로 잡음을 줄이는 안은 이 잡음에서 빈 침대에 숫자를 내서 넣지 않았다. 그때 숫자가 나온 두 장면을 여기서 계속 지킨다
 */
class BreathFieldNoiseTest {
    private val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    private fun noisy(chest: ((Double) -> Double)?, seed: Long, profile: Int = 0, contrast: Float = 25f,
                      fieldX: Field? = null, fieldY: Field? = null) =
        Scene(chest, noise = 6.0, noiseCorr = true, seed = seed, profile = profile, contrast = contrast, fieldX = fieldX, fieldY = fieldY)

    @Test
    fun noiseOnlyNeverMeasures() {
        val rois = listOf<FloatArray?>(null, roi, floatArrayOf(0f, 0f, 1f, 1f))
        for (seed in 0L until 4L) for ((k, rs) in noisy(null, 40L + seed, contrast = if (seed % 2 == 0L) 25f else 12f).runAll(60.0, rois.map { BreathEstimator(BreathEstimator.Config(roi = it)) }).withIndex())
            assertTrue("씨앗 $seed 영역 ${rois[k]?.toList()}: ${describe(rs)}", rs.none { it.state == State.MEASURING })
    }

    /** 영역 아래 1/3과 그 밖이 0.45Hz로 아주 작게(0.6px, 640 기준) 흔들리는 빈 침대. 이웃 평균을 켜면 씨앗 10개 중 5개에서 숫자가 나왔다 */
    @Test
    fun emptyBedWithFaintSwayInPartOfRoi() {
        val w = 2 * PI * 0.45
        for (seed in 0L until 10L) {
            val rs = noisy(null, 1000L + seed, contrast = 35f,
                fieldX = { t, _, y -> if (y < 156f) 0f else (0.3 * (sin(w * t) + 0.25 * sin(2 * w * t))).toFloat() },
                fieldY = { t, _, y -> if (y < 156f) 0f else (0.2 * sin(w * t + 0.6)).toFloat() })
                .run(26.0, BreathEstimator(BreathEstimator.Config(roi = floatArrayOf(.2f, .2f, .6f, .6f))))
            assertTrue("씨앗 $seed: ${describe(rs)}", rs.none { it.state == State.MEASURING })
        }
    }

    /** 영역 바로 바깥 테두리가 0.7Hz로 크게(6px, 640 기준) 흔들리는 빈 침대. 이웃 평균을 켜면 점 4~5개짜리 무리로 숫자가 나왔다 */
    @Test
    fun emptyBedWithShakingBorderOutsideRoi() {
        val w = 2 * PI * 0.7
        val bed = { x: Float, y: Float -> x in 16f..304f && y in 12f..228f }
        for (seed in 0L until 10L) for (nz in listOf(1.0 to false, 6.0 to true)) {
            fun k(y: Float) = if (y > 130f) 1.6f else 1f
            val rs = Scene(null, noise = nz.first, noiseCorr = nz.second, seed = 1000L + seed, contrast = 35f,
                fieldX = { t, x, y -> if (bed(x, y)) 0f else (3.0 * (sin(w * t) + 0.25 * sin(2 * w * t))).toFloat() * k(y) },
                fieldY = { t, x, y -> if (bed(x, y)) 0f else (1.0 * sin(w * t + 0.6)).toFloat() * k(y) })
                .run(26.0, BreathEstimator(BreathEstimator.Config(roi = floatArrayOf(.45f, .4f, .5f, .55f))))
            assertTrue("씨앗 $seed 잡음 ${nz.first}: ${describe(rs)}", rs.none { it.state == State.MEASURING })
        }
    }

    /** 범위(0.2Hz) 아래의 숨이 범위 끝 숫자(분당 12회)로 붙지 않는다. 낮은 잡음에서 0.17Hz 숨이 12로 붙던 장면을 포함한다 */
    @Test
    fun breathBelowBandIsNotSnappedToEdge() {
        for (hz in listOf(0.15, 0.17)) for (a in listOf(0.1, 0.5, 1.0)) for (nz in listOf(2.0 to false, 6.0 to true)) for (p in 0..1) {
            val br = FieldBreath(hz, a / 2, 0.1, 99)
            val rs = Scene(br, noise = nz.first, noiseCorr = nz.second, profile = p).run(50.0, BreathEstimator(BreathEstimator.Config(roi = roi)))
            assertTrue("${hz}Hz ${a}px 잡음 ${nz.first} 모양 $p: ${describe(rs)}", rs.none { it.state == State.MEASURING })
        }
    }

    /** 한계 기록: 잡음1에서 0.3px(640 기준) 숨은 잡지 못한다. 이 시험이 깨지면 한계가 바뀐 것이니 빈 침대 안전 시험을 모두 다시 확인하고 이 시험을 고친다 */
    @Test
    fun faintBreathUnderFieldNoiseIsBeyondLimit() {
        for (hz in listOf(0.4, 0.7)) for (p in 0..1) {
            val rs = noisy(FieldBreath(hz, 0.3 / 2, 0.1, 300L), 1L, profile = p).run(45.0, BreathEstimator(BreathEstimator.Config(roi = roi)))
            assertTrue("${hz}Hz 모양 $p: ${describe(rs)}", rs.none { it.state == State.MEASURING })
        }
    }
}
/**
 * 기준 영상 다시 잡기(`bad_reference`)를 넣은 뒤의 안전 시험. 빈 침대 424(침대 부착 144 + 방 모양 280), 느린 흔들림 231 × 잡음1·2, 잡음만 48을
 * 실기처럼 10fps·묶음당 1장으로 돌린다(30fps는 기존 시험이 돈다. 느린 흔들림·잡음만은 30fps도 돈다). 숫자가 한 번도 나오지 않아야 한다.
 * - 환경 변수 HOMECAM_SAFETY_FULL=1이면 전부, 아니면 8개 중 1개씩 고르게 뽑아 돈다
 * - HOMECAM_SAFETY_DONE=<폴더>이면 통과한 묶음을 그 폴더에 적고(코드 지문과 함께), 다음에 돌 때 같은 지문의 통과 묶음은 건너뛴다(앱이 다시 시작해 시험이 멈춰도 끝난 묶음은 다시 돌리지 않음)
 */
private object RefSafety {
    const val PARTS = 24
    private class Job(val c: SafetyCase, val fps: Double)
    private val jobs: List<Job> by lazy {
        val slow = SlowSweep.cases(6.0) + SlowSweep.cases(8.0) + NoiseOnly.cases()
        (RoomSweep.cases() + RoomShape.cases() + slow).map { Job(it, 10.0) } + slow.map { Job(it, 30.0) }
    }
    /** 같은 장면(만드는 함수가 같음)·길이·fps의 일들. 프레임을 한 번 그려 함께 쓴다 */
    private val groups: List<List<Job>> by lazy { jobs.groupBy { Triple(it.c.scene, it.c.seconds, it.fps) }.values.toList() }
    private val full = System.getenv("HOMECAM_SAFETY_FULL") == "1"
    private val doneDir = System.getenv("HOMECAM_SAFETY_DONE")?.let { java.io.File(it) }

    /** 판정에 닿는 코드와 호흡 시험 파일들의 지문 */
    private val print: String by lazy {
        val md = java.security.MessageDigest.getInstance("SHA-256")
        val core = listOf("BreathEstimator", "BreathSamples", "BreathMotion", "BreathJoin", "BreathEvaluate", "BreathSignal", "BreathTap", "OpticalFlow")
            .map { "src/main/java/com/homecam/cam/core/$it.kt" }
        val tests = listOf("BreathScenes", "BreathTest", "BreathSafetyTest", "BreathMotionTest", "BreathJoinTest").map { "src/test/java/com/homecam/cam/$it.kt" }
        for (p in core + tests)
            md.update(java.io.File(p).readBytes())
        md.digest().joinToString("") { "%02x".format(it) }.take(16)
    }

    fun run(part: Int) {
        val mark = doneDir?.let { java.io.File(it, "ref-safety-${if (full) "full" else "subset"}-$part-$print.ok") }
        if (mark != null && mark.exists()) { println("RefSafety part $part: 이미 통과(${mark.name})"); return }
        val step = if (full) PARTS else PARTS * 8
        val bad = ArrayList<String>()
        var n = 0
        for (i in part until groups.size step step) {
            val g = groups[i]
            val all = g[0].c.scene().runAll(g[0].c.seconds, g.map { BreathEstimator(BreathEstimator.Config(roi = it.c.roi)) }, g[0].fps)
            for ((k, rs) in all.withIndex()) {
                val j = g[k]
                n++
                val m = rs.count { it.state == State.MEASURING }
                if (m > 0) bad += "${j.fps.toInt()}fps / ${j.c.label}: ${m}회 ${describe(rs)}"
            }
        }
        println("RefSafety part $part: $n jobs, full=$full")
        assertTrue(bad.joinToString("\n"), bad.isEmpty())
        mark?.let { it.parentFile.mkdirs(); it.writeText("$n jobs\n") }
    }
}

class BreathRefSafety0Test { @Test fun neverMeasures() = RefSafety.run(0) }
class BreathRefSafety1Test { @Test fun neverMeasures() = RefSafety.run(1) }
class BreathRefSafety2Test { @Test fun neverMeasures() = RefSafety.run(2) }
class BreathRefSafety3Test { @Test fun neverMeasures() = RefSafety.run(3) }
class BreathRefSafety4Test { @Test fun neverMeasures() = RefSafety.run(4) }
class BreathRefSafety5Test { @Test fun neverMeasures() = RefSafety.run(5) }
class BreathRefSafety6Test { @Test fun neverMeasures() = RefSafety.run(6) }
class BreathRefSafety7Test { @Test fun neverMeasures() = RefSafety.run(7) }
class BreathRefSafety8Test { @Test fun neverMeasures() = RefSafety.run(8) }
class BreathRefSafety9Test { @Test fun neverMeasures() = RefSafety.run(9) }
class BreathRefSafety10Test { @Test fun neverMeasures() = RefSafety.run(10) }
class BreathRefSafety11Test { @Test fun neverMeasures() = RefSafety.run(11) }
class BreathRefSafety12Test { @Test fun neverMeasures() = RefSafety.run(12) }
class BreathRefSafety13Test { @Test fun neverMeasures() = RefSafety.run(13) }
class BreathRefSafety14Test { @Test fun neverMeasures() = RefSafety.run(14) }
class BreathRefSafety15Test { @Test fun neverMeasures() = RefSafety.run(15) }
class BreathRefSafety16Test { @Test fun neverMeasures() = RefSafety.run(16) }
class BreathRefSafety17Test { @Test fun neverMeasures() = RefSafety.run(17) }
class BreathRefSafety18Test { @Test fun neverMeasures() = RefSafety.run(18) }
class BreathRefSafety19Test { @Test fun neverMeasures() = RefSafety.run(19) }
class BreathRefSafety20Test { @Test fun neverMeasures() = RefSafety.run(20) }
class BreathRefSafety21Test { @Test fun neverMeasures() = RefSafety.run(21) }
class BreathRefSafety22Test { @Test fun neverMeasures() = RefSafety.run(22) }
class BreathRefSafety23Test { @Test fun neverMeasures() = RefSafety.run(23) }
