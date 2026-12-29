package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathEstimator.State
import com.homecam.cam.core.Corners
import com.homecam.cam.core.FlowTracker
import com.homecam.cam.core.GrayImage
import com.homecam.cam.core.PxRect
import com.homecam.cam.core.Pyramid
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.sin
import kotlin.math.sqrt

/** 소수점 픽셀 이동을 정확히 만들 수 있도록 4배 크기로 그려 둔 무작위 무늬 */
private class Texture(seed: Long, private val contrast: Float) {
    private val img = CACHE.getOrPut(seed) { draw(seed) }

    fun at(x: Float, y: Float) = 120 + contrast * img.sample((x + PAD) * 4, (y + PAD) * 4)

    companion object {
        private const val PAD = 20f
        private const val S = 1450
        private val CACHE = HashMap<Long, GrayImage>()

        private fun draw(seed: Long): GrayImage {
            val rnd = Random(seed)
            var g = GrayImage(S, S, FloatArray(S * S) { rnd.nextGaussian().toFloat() })
            repeat(40) { g = g.blurred() }
            val sd = sqrt(g.px.sumOf { (it * it).toDouble() } / g.px.size).toFloat()
            for (i in g.px.indices) g.px[i] /= sd
            return g
        }
    }
}

/**
 * 합성 침대 영상(320x240). 화면 전체의 침구와, 가운데 타원 모양의 가슴·배.
 * 함수는 모두 시각(초)을 받아 픽셀 단위 이동을 돌려준다.
 */
private class Scene(
    val chest: ((Double) -> Double)? = null,
    val cameraX: (Double) -> Double = { 0.0 },
    val cameraY: (Double) -> Double = { 0.0 },
    val light: (Double) -> Double = { 1.0 },
    val bodyShift: (Double) -> Double = { 0.0 },
    val noise: Double = 2.0,
    contrast: Float = 25f,
    seed: Long = 1,
) {
    private val bed = Texture(seed, contrast)
    private val cloth = Texture(seed + 100, contrast * 0.6f)
    private val rnd = Random(seed)

    fun frame(t: Double): ByteArray {
        val out = ByteArray(W * H)
        val cx = cameraX(t).toFloat()
        val cy = cameraY(t).toFloat()
        val c = chest?.invoke(t)?.toFloat() ?: 0f
        val b = bodyShift(t).toFloat()
        val g = light(t)
        val n0 = rnd.nextInt(MASK)
        for (y in 0 until H) for (x in 0 until W) {
            val sx = x - cx
            val sy = y - cy
            val ex = (sx - b - 160) / 60
            val ey = (sy - 120) / 45
            val r = ex * ex + ey * ey
            // 가운데가 가장 크게 움직이고 가장자리로 갈수록 작다
            val v = if (chest != null && r < 1f) cloth.at(sx - b, sy - c * exp(-r)) else bed.at(sx, sy)
            out[y * W + x] = (v * g + GAUSS[(n0 + y * W + x) and MASK] * noise).toInt().coerceIn(0, 255).toByte()
        }
        return out
    }

    fun run(seconds: Double, est: BreathEstimator = BreathEstimator(), fps: Double = 30.0): List<BreathEstimator.Result> {
        val out = ArrayList<BreathEstimator.Result>()
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            est.addFrame(frame(t), W, H, W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out += it }
        }
        return out
    }

    companion object {
        const val W = 320
        const val H = 240
        /** 프레임마다 새로 뽑으면 느려서 미리 만들어 두고 시작 위치만 바꾼다 */
        private const val MASK = (1 shl 20) - 1
        private val GAUSS = Random(9).let { r -> FloatArray(MASK + 1) { r.nextGaussian().toFloat() } }
    }
}

private fun wave(hz: Double, amp: Double): (Double) -> Double = { amp * sin(2 * PI * hz * it) }
private fun List<BreathEstimator.Result>.sec(r: BreathEstimator.Result) = (r.tsNs - 1_000_000_000L) / 1e9
private fun describe(rs: List<BreathEstimator.Result>) = rs.groupingBy { "${it.state}/${it.reason}" }.eachCount().toString()

/** 광류: 특징점 고르기와 추적 */
class OpticalFlowTest {
    private fun image(tex: Texture, dx: Float, dy: Float, gain: Float = 1f, offset: Float = 0f): Pyramid {
        val g = GrayImage(320, 240)
        for (y in 0 until 240) for (x in 0 until 320) g.px[y * 320 + x] = tex.at(x - dx, y - dy) * gain + offset
        return Pyramid.build(g)
    }

    private fun track(dx: Float, dy: Float, gain: Float = 1f, offset: Float = 0f): Triple<Float, Float, Float> {
        val tex = Texture(5, 25f)
        val ref = image(tex, 0f, 0f)
        val tr = FlowTracker(ref, Corners.detect(ref.levels[0], PxRect(0, 0, 320, 240), 200, margin = 24))
        tr.track(image(tex, dx, dy, gain, offset))
        val idx = tr.ok.indices.filter { tr.ok[it] }
        val errs = idx.map { maxOf(abs(tr.dx[it] - dx), abs(tr.dy[it] - dy)) }.sorted()
        return Triple(idx.size.toFloat() / tr.points.size, errs[errs.size / 2], errs[errs.size * 9 / 10])
    }

    @Test fun findsNoFeatureOnFlatImage() {
        val flat = Pyramid.build(GrayImage(320, 240, FloatArray(320 * 240) { 100f }))
        assertTrue(Corners.detect(flat.levels[0], PxRect(0, 0, 320, 240), 200).isEmpty())
    }

    @Test fun featuresAreSpreadAndStayInArea() {
        val area = PxRect(80, 60, 240, 180)
        val f = Corners.detect(image(Texture(5, 25f), 0f, 0f).levels[0], area, 60)
        assertTrue("n=${f.size}", f.size in 30..60)
        assertTrue(f.all { it.x >= 80 && it.x < 240 && it.y >= 60 && it.y < 180 })
        for (qx in 0..1) for (qy in 0..1) {
            assertTrue(f.count { (it.x >= 160) == (qx == 1) && (it.y >= 120) == (qy == 1) } >= 5)
        }
    }

    @Test fun findsCornerNotEdge() {
        val g = GrayImage(100, 100)
        for (y in 0 until 100) for (x in 0 until 100) g.px[y * 100 + x] = if (x >= 50 && y >= 50) 200f else 50f
        val best = Corners.detect(g.blurred(), PxRect(0, 0, 100, 100), 100).maxBy { it.quality }
        assertEquals(50f, best.x, 4f)
        assertEquals(50f, best.y, 4f)
    }

    @Test fun tracksSubpixelMotion() {
        for ((dx, dy) in listOf(0.1f to 0f, 0.3f to -0.2f, 0.05f to 0.5f, 1.4f to 0.7f)) {
            val (ok, med, p90) = track(dx, dy)
            assertTrue("$dx,$dy ok=$ok", ok > 0.95f)
            assertTrue("$dx,$dy median=$med p90=$p90", med < 0.03f && p90 < 0.06f)
        }
    }

    @Test fun tracksLargeMotionWithPyramid() {
        val (ok, med, _) = track(5f, -3f)
        assertTrue("ok=$ok median=$med", ok > 0.95f && med < 0.05f)
    }

    @Test fun tooLargeMotionMayLosePointsButNeverLies() {
        // 0.1초에 9픽셀 넘게 튀면 일부는 놓쳐도 된다(뒤척임으로 처리). 남긴 점의 위치가 틀리면 안 된다
        val (ok, _, p90) = track(9f, -6f)
        assertTrue("ok=$ok p90=$p90", ok > 0.5f && p90 < 0.06f)
    }

    @Test fun exposureChangeIsNotMotion() {
        val (ok, med, _) = track(0f, 0f, gain = 0.8f, offset = 15f)
        assertTrue("ok=$ok median=$med", ok > 0.95f && med < 0.02f)
    }

    @Test fun coveredPointIsLostThenFoundAgain() {
        val tex = Texture(5, 25f)
        val ref = image(tex, 0f, 0f)
        val tr = FlowTracker(ref, Corners.detect(ref.levels[0], PxRect(0, 0, 320, 240), 200))
        tr.track(image(Texture(77, 25f), 0f, 0f))
        assertTrue("wrongly kept ${tr.ok.count { it }}/${tr.points.size}", tr.ok.count { it } < tr.points.size * 0.1)
        tr.track(ref)
        assertTrue(tr.ok.count { it } > tr.points.size * 0.95)
    }
}

/** 호흡 추정: 재야 할 때 재는지 */
class BreathMeasureTest {
    private fun assertMeasures(rs: List<BreathEstimator.Result>, bpm: Double, tol: Double = 2.0) {
        val m = rs.filter { it.state == State.MEASURING }
        assertTrue(describe(rs), m.size > 50)
        for (r in m) assertEquals(bpm, r.bpm!!, tol)
        assertEquals(State.MEASURING, rs.last().state)
    }

    @Test fun measuresNewbornRange() {
        for (hz in listOf(0.4, 0.7, 1.0, 1.3)) assertMeasures(Scene(wave(hz, 0.8)).run(28.0), hz * 60)
    }

    @Test fun measuresSmallMotion() = assertMeasures(Scene(wave(0.7, 0.3)).run(28.0), 42.0)

    @Test fun choosesPointsOnChestByItself() {
        val r = Scene(wave(0.7, 0.8)).run(25.0).last()
        assertEquals(State.MEASURING, r.state)
        assertTrue(r.points.size >= 4)
        val inside = r.points.count {
            val x = (it[0] * Scene.W - 160) / 66
            val y = (it[1] * Scene.H - 120) / 51
            x * x + y * y <= 1
        }
        assertTrue("$inside/${r.points.size}", inside >= r.points.size * 0.9)
        assertNotNull(r.region)
    }

    @Test fun cameraVibrationIsRemoved() {
        // 9.3Hz 진동: 초당 10장으로 그냥 솎으면 0.7Hz(분당 42회)로 보인다. 실제 호흡은 분당 54회
        val rs = Scene(wave(0.9, 0.8), cameraX = wave(9.3, 1.0), cameraY = wave(9.3, 0.7)).run(28.0)
        assertMeasures(rs, 54.0)
    }

    @Test fun slowCameraSwayIsRemoved() {
        val rs = Scene(wave(0.9, 0.8), cameraX = wave(0.45, 1.5)).run(28.0)
        assertMeasures(rs, 54.0)
    }

    @Test fun worksAtNightFrameRate() = assertMeasures(Scene(wave(0.7, 0.8), noise = 5.0).run(28.0, fps = 15.0), 42.0)

    @Test fun manualRoiLimitsSearch() {
        // 침대 전체를 포함하되 화면 왼쪽만 보게 하면 가슴(가운데)을 재지 않는다
        val left = BreathEstimator(BreathEstimator.Config(roi = floatArrayOf(0f, 0f, 0.28f, 1f)))
        assertTrue(Scene(wave(0.7, 0.8)).run(25.0, left).none { it.state == State.MEASURING })
    }
}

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
