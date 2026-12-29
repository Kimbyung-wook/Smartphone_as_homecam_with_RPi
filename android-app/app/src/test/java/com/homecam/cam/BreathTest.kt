package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathLoad
import com.homecam.cam.core.BreathReport
import com.homecam.cam.core.StreamCrop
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
    /** 화면 위치(x, y px)마다 카메라 흔들림이 보이는 배율. 가까운 곳이 더 크게 움직인다(원근). null이면 어디나 1 */
    val depth: ((Float, Float) -> Float)? = null,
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
            val k = depth?.invoke(x.toFloat(), y.toFloat()) ?: 1f
            val sx = x - cx * k
            val sy = y - cy * k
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

/**
 * 원근 흔들림: 거치대가 침대와 붙어 있어 침대가 흔들리면 공기계도 흔들린다.
 * 가까운 곳은 크게, 먼 곳은 작게 움직이므로 화면 전체의 공통 움직임(이동·회전·확대)으로 다 빠지지 않는다. 빈 침대만 본다.
 */
class BreathParallaxTest {
    private fun assertNeverMeasures(rs: List<BreathEstimator.Result>) {
        assertTrue(describe(rs), rs.none { it.state == State.MEASURING })
        assertTrue(rs.all { it.bpm == null })
    }

    /** 아래(가까운 곳)로 갈수록 크게 움직인다 */
    private val gradient = { _: Float, y: Float -> 0.3f + 1.2f * y / Scene.H }
    /** 침대(화면 대부분)는 가깝고 가장자리 바닥은 멀다 */
    private val bedNear = { x: Float, y: Float -> if (x in 40f..280f && y in 30f..210f) 1f else 0.25f }
    /** 화면 아래 절반이 가깝다 */
    private val half = { _: Float, y: Float -> if (y > 120f) 1f else 0.2f }

    /** [until]초까지 [hz]로 흔들고, 그 뒤 [ringHz]로 잦아드는 잔진동(시간 상수 [tau]초) */
    private fun ring(until: Double, hz: Double, amp: Double, tau: Double, ringHz: Double): (Double) -> Double = { t ->
        if (t < until) amp * sin(2 * PI * hz * t) else amp * exp(-(t - until) / tau) * sin(2 * PI * ringHz * t)
    }

    @Test fun rockedAt1HzWithParallax() {
        for (d in listOf(gradient, bedNear, half)) {
            assertNeverMeasures(Scene(cameraX = wave(1.0, 1.5), cameraY = wave(1.0, 0.5), depth = d).run(40.0))
            assertNeverMeasures(Scene(cameraX = wave(1.0, 0.6), cameraY = wave(1.0, 0.3), depth = d).run(40.0))
        }
    }

    @Test fun ringDownAfterRocking() {
        assertNeverMeasures(Scene(cameraX = ring(8.0, 1.0, 1.5, 4.0, 1.0), cameraY = ring(8.0, 1.0, 0.5, 4.0, 1.0), depth = gradient).run(45.0))
        for (d in listOf(gradient, bedNear)) {
            assertNeverMeasures(Scene(cameraX = ring(8.0, 1.0, 1.5, 8.0, 1.2), cameraY = ring(8.0, 1.0, 0.5, 8.0, 1.2), depth = d).run(45.0))
        }
        // 작게 오래 남는 잔진동
        assertNeverMeasures(Scene(cameraX = ring(8.0, 1.0, 0.8, 15.0, 0.8), cameraY = ring(8.0, 1.0, 0.3, 15.0, 0.8), depth = bedNear).run(45.0))
        assertNeverMeasures(Scene(cameraX = ring(8.0, 1.0, 0.8, 15.0, 1.0), cameraY = ring(8.0, 1.0, 0.3, 15.0, 1.0), depth = half).run(45.0))
    }

    /**
     * 알려진 한계. 가까운 물체(침대 난간 등)가 화면 아래 20%만 차지하고 나머지는 거의 움직이지 않으면,
     * 그 부분의 1Hz 흔들림을 호흡(분당 60회)으로 잰다. 한곳만 규칙적으로 움직이는 경우([BreathSafetyTest.knownLimitLocalRhythmLooksLikeBreathing])와 같다.
     * 구별하는 방법을 넣으면 기대값을 뒤집는다.
     */
    @Test fun knownLimitNearRailRockingLooksLikeBreathing() {
        val rail = { _: Float, y: Float -> if (y > 190f) 1f else 0.1f }
        val rs = Scene(cameraX = wave(1.0, 1.5), cameraY = wave(1.0, 0.5), depth = rail).run(40.0)
        assertEquals(State.MEASURING, rs.last().state)
        assertEquals(60.0, rs.last().bpm!!, 2.0)
    }

    @Test fun ringDownOnNearRailIsNotMeasured() {
        val rail = { _: Float, y: Float -> if (y > 190f) 1f else 0.1f }
        assertNeverMeasures(Scene(cameraX = ring(8.0, 1.0, 1.5, 8.0, 1.2), cameraY = ring(8.0, 1.0, 0.5, 8.0, 1.2), depth = rail).run(45.0))
    }
}

/** 화면에 보여 줄 점·방향·신호(vectors, wave)와 reset */
class BreathDisplayTest {
    /** 가슴 가운데의 실제 세로 이동(px). Scene은 가슴 무늬를 c × exp(-r)만큼 아래로 민다 */
    private fun chestAt(t: Double) = 0.8 * sin(2 * PI * 0.7 * t)

    private fun corr(a: DoubleArray, b: DoubleArray): Double {
        val ma = a.average(); val mb = b.average()
        var ab = 0.0; var aa = 0.0; var bb = 0.0
        for (i in a.indices) { ab += (a[i] - ma) * (b[i] - mb); aa += (a[i] - ma) * (a[i] - ma); bb += (b[i] - mb) * (b[i] - mb) }
        return ab / sqrt(aa * bb)
    }

    /** wave의 표본 시각(Scene 초) */
    private fun waveTimes(w: BreathEstimator.Wave) = DoubleArray(w.v.size) { (w.endTsNs - 1_000_000_000L) / 1e9 - (w.v.size - 1 - it) * w.dtMs / 1000.0 }

    @Test fun vectorsAndWaveOnlyWhenMeasuring() {
        val rs = Scene(wave(0.7, 0.8)).run(28.0)
        val m = rs.filter { it.state == State.MEASURING }
        assertTrue(describe(rs), m.size > 50)
        for (r in m) {
            assertTrue(r.points.size in 4..BreathEstimator.MAX_SHOWN)
            assertEquals(r.points.size, r.vectors.size)
            assertEquals(1.0, r.vectors.maxOf { Math.hypot(it[0].toDouble(), it[1].toDouble()) }, 1e-4)
            val w = r.wave!!
            assertEquals(100, w.dtMs)
            assertEquals(30, w.v.size)
            assertTrue(w.v.all { it in -1f..1f })
            assertTrue(w.endTsNs <= r.tsNs)
        }
        for (r in rs.filter { it.state != State.MEASURING }) {
            assertNull(r.bpm)
            assertTrue(r.vectors.isEmpty())
            assertNull(r.wave)
        }
    }

    @Test fun vectorsTimesWaveFollowsChest() {
        // 가슴은 위아래로 움직인다. 방향은 대부분 세로이고, 가장 큰 점의 vectors × wave가 실제 이동과 같은 쪽으로 움직여야 한다
        val m = Scene(wave(0.7, 0.8)).run(28.0).filter { it.state == State.MEASURING }
        for (r in m) {
            val vertical = r.vectors.count { abs(it[1]) > abs(it[0]) }
            assertTrue("$vertical/${r.vectors.size}", vertical >= r.vectors.size * 0.8)
            val big = r.vectors.maxBy { Math.hypot(it[0].toDouble(), it[1].toDouble()) }
            val w = r.wave!!
            val shown = DoubleArray(w.v.size) { (big[1] * w.v[it]).toDouble() }
            val truth = waveTimes(w).map { chestAt(it) }.toDoubleArray()
            assertTrue(corr(shown, truth) > 0.8)
        }
    }

    @Test fun waveSignStaysContinuous() {
        // 주성분의 부호는 임의다. 평가마다 뒤집히지 않아야 화면의 점이 튀지 않는다
        val m = Scene(wave(0.7, 0.8)).run(40.0).filter { it.state == State.MEASURING }
        assertTrue(m.size > 100)
        val signs = m.map { r -> Math.signum(corr(r.wave!!.v.map { it.toDouble() }.toDoubleArray(), waveTimes(r.wave!!).map { chestAt(it) }.toDoubleArray())) }
        assertEquals(signs.toString(), 1, signs.distinct().size)
    }

    @Test fun resetClearsOldMeasurement() {
        val est = BreathEstimator()
        assertEquals(State.MEASURING, Scene(wave(0.7, 0.8)).run(25.0, est).last().state)
        assertNotNull(est.last.bpm)
        est.reset()
        assertEquals(State.WARMUP, est.last.state)
        assertNull(est.last.bpm)
        assertTrue(est.last.points.isEmpty())
        assertNull(est.last.wave)
    }
}

/** IFC-02 breath 이벤트와 부하 집계 */
class BreathReportTest {
    private fun res(state: State) = BreathEstimator.Result(
        2_000_000_000L, state, bpm = if (state == State.MEASURING) 42.04 else null, confidence = 0.8123,
        reason = if (state == State.MEASURING) null else "irregular",
        region = floatArrayOf(0.4f, 0.3f, 0.2f, 0.2f), points = listOf(floatArrayOf(0.45f, 0.35f)),
        vectors = listOf(floatArrayOf(0f, 1f)), wave = BreathEstimator.Wave(1_900_000_000L, 100, floatArrayOf(-1f, 0.5f)),
    )

    @Test fun measuringEvent() {
        val j = BreathReport.json(res(State.MEASURING), 5000, { it / 1_000_000 + 1000 }, 640, 480)
        assertEquals(5000, j.getLong("ts_ms"))
        assertEquals("MEASURING", j.getString("state"))
        assertEquals(42.0, j.getDouble("bpm"), 1e-9)
        assertEquals(0.81, j.getDouble("confidence"), 1e-9)
        assertTrue(j.isNull("reason"))
        assertEquals(4, j.getJSONArray("region").length())
        assertEquals(0.45, j.getJSONArray("points").getJSONArray(0).getDouble(0), 1e-9)
        assertEquals(1.0, j.getJSONArray("vectors").getJSONArray(0).getDouble(1), 1e-9)
        val w = j.getJSONObject("wave")
        assertEquals(2900, w.getLong("end_ts_ms"))
        assertEquals(100, w.getInt("dt_ms"))
        assertEquals(2, w.getJSONArray("v").length())
        assertEquals("[640,480]", j.getJSONArray("frame").toString())
    }

    @Test fun otherStatesHaveNoNumberVectorsOrWave() {
        for (s in listOf(State.WARMUP, State.MOVING, State.NO_SIGNAL)) {
            val j = BreathReport.json(res(s), 5000, { it / 1_000_000 }, 640, 480)
            assertTrue(j.isNull("bpm"))
            assertEquals(0, j.getJSONArray("vectors").length())
            assertTrue(j.isNull("wave"))
            assertEquals("irregular", j.getString("reason"))
        }
        val off = BreathReport.off(7000)
        assertEquals("OFF", off.getString("state"))
        assertEquals(7000, off.getLong("ts_ms"))
    }

    @Test fun gateSendsEverySecondOrOnStateChange() {
        val g = BreathReport.Gate()
        assertTrue(g.shouldSend(0, "WARMUP"))
        assertFalse(g.shouldSend(100, "WARMUP"))
        assertFalse(g.shouldSend(999, "WARMUP"))
        assertTrue(g.shouldSend(1000, "WARMUP"))
        assertTrue(g.shouldSend(1100, "MEASURING"))
        assertFalse(g.shouldSend(1200, "MEASURING"))
        assertTrue(g.shouldSend(1300, "MOVING"))
    }

    @Test fun loadSummarizesWindow() {
        val l = BreathLoad(windowMs = 10_000)
        l.roll(0)
        repeat(300) { l.onFrame(1.0) }
        l.onStep(10.0); l.onStep(30.0)
        l.onSkip(); l.onSkip()
        l.roll(5_000)
        assertNull(l.last)
        l.roll(10_000)
        val s = l.last!!
        assertEquals(20.0, s.stepMsAvg, 1e-9)
        assertEquals(30.0, s.stepMsMax, 1e-9)
        assertEquals(3.0, s.busyPct, 1e-9)
        assertEquals(300, s.frames)
        assertEquals(2, s.skipped)
        assertEquals(2, l.skippedTotal)
        l.onSkip()
        l.roll(20_000)
        assertEquals(0, l.last!!.frames)
        assertEquals(1, l.last!!.skipped)
        assertEquals(3, l.skippedTotal)
    }

    @Test fun streamCropFollowsCamera2Rule() {
        // 4:3 센서: 분석(640x480)은 전체, 저화질 720x480(3:2)은 위아래를 1/18씩, 고화질 16:9는 1/8씩 잘라 낸다
        val a = StreamCrop.rect(4000, 3000, 640, 480)
        assertEquals("[0.0, 0.0, 1.0, 1.0]", a.toList().toString())
        val lq = StreamCrop.rect(4000, 3000, 720, 480)
        assertEquals(0f, lq[0], 1e-6f); assertEquals(1f / 18, lq[1], 1e-6f); assertEquals(1f, lq[2], 1e-6f); assertEquals(8f / 9, lq[3], 1e-6f)
        val hq = StreamCrop.rect(4000, 3000, 1920, 1080)
        assertEquals(0.125f, hq[1], 1e-6f); assertEquals(0.75f, hq[3], 1e-6f)
        // 16:9 센서라면 분석(4:3)이 좌우를 잘라 낸다
        val a169 = StreamCrop.rect(4000, 2250, 640, 480)
        assertEquals(0.125f, a169[0], 1e-6f); assertEquals(0.75f, a169[2], 1e-6f); assertEquals(1f, a169[3], 1e-6f)
    }

    @Test fun waveMediaTimeAndView() {
        val r = BreathEstimator.Result(2_000_000_000L, State.MEASURING, bpm = 40.0, points = listOf(floatArrayOf(0.5f, 0.5f)),
            vectors = listOf(floatArrayOf(0f, 1f)), wave = BreathEstimator.Wave(1_900_000_000L, 100, floatArrayOf(0f)))
        val w = BreathReport.json(r, 0, { 0 }, 640, 480, lqOriginUs = 1_000_000L, hqOriginUs = 1_200_000L).getJSONObject("wave")
        assertEquals(900_000L, w.getLong("end_media_us"))
        assertEquals(700_000L, w.getLong("end_media_us_hq"))
        assertFalse(BreathReport.json(r, 0, { 0 }, 640, 480).getJSONObject("wave").has("end_media_us"))
        // 4:3 분석 영상은 720x480 저화질 안에서 위아래로 넘친다
        val v = StreamCrop.viewIn(StreamCrop.rect(4000, 3000, 640, 480), StreamCrop.rect(4000, 3000, 720, 480))
        assertEquals(0f, v[0], 1e-6f); assertEquals(-0.0625f, v[1], 1e-6f); assertEquals(1f, v[2], 1e-6f); assertEquals(1.125f, v[3], 1e-6f)
    }
}
