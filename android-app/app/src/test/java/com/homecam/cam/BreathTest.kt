package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathDiag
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
    /** 기기 잡음 제거 세기(0~1, 시각마다). 3x3 평균과 섞는다. null이면 없음 */
    val smooth: ((Double) -> Double)? = null,
    /** 가슴·배 타원을 위에서부터 덮는 이불의 비율(타원 높이 기준 0~1, 시각마다). 이불은 움직이지 않는다 */
    val cover: ((Double) -> Double)? = null,
) {
    private val bed = Texture(seed, contrast)
    private val cloth = Texture(seed + 100, contrast * 0.6f)
    private val blanket = Texture(seed + 200, contrast * 0.8f)
    private val rnd = Random(seed)

    fun frame(t: Double): ByteArray {
        val out = ByteArray(W * H)
        val cx = cameraX(t).toFloat()
        val cy = cameraY(t).toFloat()
        val c = chest?.invoke(t)?.toFloat() ?: 0f
        val b = bodyShift(t).toFloat()
        val g = light(t)
        val cov = cover?.invoke(t)?.toFloat() ?: 0f
        val n0 = rnd.nextInt(MASK)
        for (y in 0 until H) for (x in 0 until W) {
            val k = depth?.invoke(x.toFloat(), y.toFloat()) ?: 1f
            val sx = x - cx * k
            val sy = y - cy * k
            val ex = (sx - b - 160) / 60
            val ey = (sy - 120) / 45
            val r = ex * ex + ey * ey
            // 가운데가 가장 크게 움직이고 가장자리로 갈수록 작다
            val v = if (chest != null && r < 1f && ey < -1f + 2f * cov) blanket.at(sx, sy)
            else if (chest != null && r < 1f) cloth.at(sx - b, sy - c * exp(-r)) else bed.at(sx, sy)
            out[y * W + x] = (v * g + GAUSS[(n0 + y * W + x) and MASK] * noise).toInt().coerceIn(0, 255).toByte()
        }
        val k = smooth?.invoke(t)?.toFloat() ?: 0f
        if (k > 0f) {
            val src = out.copyOf()
            for (y in 1 until H - 1) for (x in 1 until W - 1) {
                var s = 0
                for (dy in -1..1) for (dx in -1..1) s += src[(y + dy) * W + x + dx].toInt() and 0xFF
                val o = src[y * W + x].toInt() and 0xFF
                out[y * W + x] = (o + (s / 9f - o) * k).toInt().coerceIn(0, 255).toByte()
            }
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

/**
 * 움직임 판정(MOVING): 진단 숫자, 기존 움직임 감지 연결, 놓친 점과 움직인 점 나누기([BreathEstimator.Config.separateLost], 기본 켬).
 * 실기(S21U) 첫 시험에서 가만히 있어도 MOVING이 나와, 그 원인을 합성 장면으로 재현한다
 */
class BreathMotionTest {
    private class Run(val results: List<BreathEstimator.Result>, val stats: List<BreathEstimator.MotionStat>)

    private fun run(scene: Scene, seconds: Double, est: BreathEstimator = BreathEstimator(), external: (Double) -> Boolean = { false }): Run {
        val rs = ArrayList<BreathEstimator.Result>()
        val ms = ArrayList<BreathEstimator.MotionStat>()
        for (i in 0 until (seconds * 30).toInt()) {
            val t = i / 30.0
            val r = est.addFrame(scene.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong(), external(t)) ?: continue
            rs += r
            est.lastMotion?.let { ms += it }
        }
        return Run(rs, ms)
    }

    private val weakNoisy = { Scene(contrast = 4f, noise = 6.0) }
    /** 옛 규칙(놓친 점도 움직임으로 셈). 실기 문제를 재현한 기록으로 남긴다 */
    private fun old() = BreathEstimator(BreathEstimator.Config(separateLost = false))
    private val dark = { Scene(contrast = 6f, noise = 10.0, light = { 0.4 }) }

    /** 옛 규칙 재현: 약한 무늬에 잡음이 섞이면, 실제로 움직인 점은 없는데 0.1초마다 놓친 점이 문턱(300점의 3% = 9)을 넘는다 */
    @Test fun noisyWeakTextureLooksMovingByLostPoints() {
        val r = run(weakNoisy(), 15.0, old())
        assertTrue(describe(r.results), r.results.count { it.state == State.MOVING } > r.results.size * 0.9)
        assertTrue(r.stats.all { it.moved == 0 })
        val causes = r.stats.mapNotNull { it.cause }.toSet()
        assertEquals(setOf("lost"), causes)
        assertEquals(9, r.stats.first { it.cause == "lost" }.limit)
    }

    /** 옛 규칙 재현: 어두워 무늬가 거의 없으면 고른 점을 처음부터 따라가지 못해 "점 부족"으로 MOVING이 이어진다 */
    @Test fun darkSceneLooksMovingByFewPoints() {
        val r = run(dark(), 10.0, old())
        assertTrue(describe(r.results), r.results.count { it.state == State.MOVING } > r.results.size * 0.9)
        assertEquals(setOf("few_points"), r.stats.mapNotNull { it.cause }.toSet())
    }

    /** 어두운 방(평균 휘도 약 18): 대비가 작고 잡음이 프레임마다 다르다. 야간 모드로 fps가 내려가면 0.1초 묶음에 한 장만 들어가 평균 효과도 없다 */
    private fun darkRoom(fps: Double, noise: Double) = Scene(contrast = 25f, noise = noise, light = { 0.15 }) to fps

    private fun runAt(sc: Pair<Scene, Double>, seconds: Double, est: BreathEstimator = BreathEstimator()): Run {
        val (scene, fps) = sc
        val rs = ArrayList<BreathEstimator.Result>()
        val ms = ArrayList<BreathEstimator.MotionStat>()
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            rs += est.addFrame(scene.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
            est.lastMotion?.let { ms += it }
        }
        return Run(rs, ms)
    }

    private val darkRooms get() = listOf(darkRoom(30.0, 8.0) to "30fps", darkRoom(10.0, 4.0) to "10fps", darkRoom(15.0, 6.0) to "15fps", darkRoom(10.0, 8.0) to "10fps n8")

    /**
     * 옛 규칙 재현(S21U 실기와 같은 모양): 어두운 방에서는 가만히 있어도 MOVING이 끝나지 않는다.
     * 점을 다시 고른 직후 첫 비교에서 점을 한꺼번에 많이 놓쳐(300점 중 70~180) MOVING → 다시 고름 → 또 놓침을 되풀이해, 2초 조용한 구간을 한 번도 채우지 못한다
     */
    @Test fun darkRoomStaysMoving() {
        for ((sc, label) in darkRooms) {
            val r = runAt(sc, 20.0, old())
            assertTrue("$label ${describe(r.results)}", r.results.count { it.state == State.MOVING } > r.results.size * 0.9)
            assertTrue(label, r.stats.all { it.moved == 0 })
            assertTrue(label, r.stats.mapNotNull { it.cause }.all { it == "lost" || it == "few_points" })
        }
    }

    /** 지금 규칙: 같은 어두운 방에서 MOVING이 없고 숫자도 내지 않는다. 따라갈 수 없을 만큼 어두우면 too_dark */
    @Test fun proposalDarkRoomIsNoSignalNotMoving() {
        for ((sc, label) in darkRooms) {
            val rs = runAt(sc, 40.0, BreathEstimator(BreathEstimator.Config(separateLost = true))).results
            assertTrue("$label ${describe(rs)}", rs.none { it.state == State.MOVING || it.state == State.MEASURING })
            assertEquals(label, State.NO_SIGNAL, rs.last().state)
        }
        val rs = runAt(darkRoom(10.0, 8.0), 10.0, BreathEstimator(BreathEstimator.Config(separateLost = true))).results
        assertEquals("too_dark", rs.last().reason)
    }

    /**
     * 측정 중에 이불이 가슴·배의 위쪽 20%, 40%, 70%(타원 높이 기준)를 덮는다. 이불은 가만히 있다.
     * - 덮이지 않은 곳도 숨이 멈추면: 옛 숫자가 6초 안에 사라진다([BreathSafetyTest.oldNumberDisappearsWhenMotionStops]와 같은 기준). 합성에서는 3초
     * - 덮이지 않은 곳에서 숨이 이어지면: 계속 잰다
     * 놓친 점으로는 MOVING을 만들지 않으므로, 덮는 순간 MOVING이 아니라 신호가 약해져 숫자가 사라진다
     */
    @Test fun blanketCoversPartOfChest() {
        for (frac in listOf(0.2, 0.4, 0.7)) {
            val stop = { t: Double -> if (t >= 26.0) 0.0 else 0.8 * sin(2 * PI * 0.75 * t) }
            val rs = Scene(stop, cover = { if (it >= 26.0) frac else 0.0 }).run(45.0)
            assertTrue("$frac ${describe(rs)}", rs.any { it.state == State.MEASURING && rs.sec(it) < 26 })
            val left = rs.sec(rs.last { it.state == State.MEASURING }) - 26
            assertTrue("$frac: 덮은 뒤 ${left}초 남음", left <= 6.0)
            assertEquals(State.NO_SIGNAL, rs.last().state)
            assertNull(rs.last().bpm)
            val keep = Scene(wave(0.75, 0.8), cover = { if (it >= 26.0) frac else 0.0 }).run(45.0)
            assertEquals("$frac", State.MEASURING, keep.last().state)
            assertEquals(45.0, keep.last().bpm!!, 2.0)
        }
    }

    @Test fun rollingOverIsMovedPointsNotLost() {
        val shift = { t: Double -> ((t - 24) / 1.0).coerceIn(0.0, 1.0) * 25 }
        val r = run(Scene(wave(0.7, 0.8), bodyShift = shift), 26.0)
        val first = r.stats.first { it.cause != null }
        assertEquals("moved", first.cause)
        assertTrue("lost ${first.lost}", first.lost <= 3)
        assertTrue("moved ${first.moved}", first.moved >= 2 * first.limit)
    }

    /** 지금 규칙: 놓친 점의 깜빡임과 따라가지 못하는 어두운 장면은 MOVING이 아니다. 뒤척임은 그대로 잡는다 */
    @Test fun proposalSeparatesLostFromMoved() {
        val p = { BreathEstimator(BreathEstimator.Config(separateLost = true)) }
        val weak = run(weakNoisy(), 30.0, p())
        assertTrue(describe(weak.results), weak.results.none { it.state == State.MOVING })
        assertTrue(weak.results.none { it.state == State.MEASURING })
        val d = run(dark(), 10.0, p())
        assertTrue(describe(d.results), d.results.none { it.state == State.MOVING })
        assertEquals("unstable_features", d.results.last().reason)
        val shift = { t: Double -> ((t - 24) / 1.0).coerceIn(0.0, 1.0) * 25 }
        val roll = run(Scene(wave(0.7, 0.8), bodyShift = shift), 52.0, p()).results
        assertTrue(roll.any { it.state == State.MOVING && roll.sec(it) in 24.0..24.6 })
        assertEquals(State.MEASURING, roll.last().state)
        // 안전 시험 전체([BreathSafetyTest])는 기본값(지금 규칙)으로 돈다
        assertTrue(run(Scene(seed = 2, noise = 3.0), 40.0, p()).results.none { it.state == State.MEASURING })
        assertTrue(run(Scene(cameraX = wave(1.0, 1.5), cameraY = wave(1.0, 0.5)), 35.0, p()).results.none { it.state == State.MEASURING })
    }

    /** 기존 움직임 감지가 움직임이라고 본 구간은 MOVING. 그 구간이 끝나면 다시 잰다 */
    @Test fun detectorMotionStopsMeasuring() {
        val r = run(Scene(wave(0.7, 0.8)), 50.0, external = { it in 25.0..26.0 })
        val rs = r.results
        assertTrue(rs.any { it.state == State.MEASURING && rs.sec(it) < 25 })
        val mv = rs.filter { it.state == State.MOVING }
        assertTrue(describe(rs), mv.isNotEmpty())
        assertTrue(rs.sec(mv.first()) in 25.0..25.2)
        assertTrue(rs.none { it.state == State.MEASURING && rs.sec(it) in 25.0..40.0 })
        assertEquals("detector", r.stats.first { it.cause != null }.cause)
        assertEquals(State.MEASURING, rs.last().state)
    }

    @Test fun diagSummarizesWindow() {
        val d = BreathDiag(windowMs = 10_000)
        d.roll(0)
        val mv = BreathEstimator.Result(0, State.MOVING, reason = "moving")
        val ok = BreathEstimator.Result(0, State.WARMUP, reason = "collecting")
        d.add(mv, BreathEstimator.MotionStat(300, 288, 0, 12, 0.1f, 9, "lost"), 20f, 3)
        d.add(ok, BreathEstimator.MotionStat(300, 296, 2, 4, 0.5f, 9, null), 18f, 3)
        d.add(mv, BreathEstimator.MotionStat(300, 0, 0, 0, 0f, 0, "few_points"), 16f, 1)
        d.add(mv, null, 18f, 1)
        repeat(150) { d.onFrame() }
        d.roll(10_000)
        val j = d.last!!
        assertEquals(15.0, j.getDouble("fps"), 1e-9)
        assertEquals(2.0, j.getDouble("bucket_frames_avg"), 1e-9)
        assertEquals(18.0, j.getDouble("luma_avg"), 1e-9)
        assertEquals(16.0, j.getDouble("luma_min"), 1e-9)
        assertEquals(4, j.getInt("steps"))
        assertEquals(3, j.getInt("moving_steps"))
        assertEquals(300.0, j.getDouble("points_avg"), 1e-9)
        assertEquals(292.0, j.getDouble("tracked_avg"), 1e-9)
        assertEquals(1.0, j.getDouble("moved_avg"), 1e-9)
        assertEquals(12, j.getInt("lost_max"))
        assertEquals(8.0, j.getDouble("lost_avg"), 1e-9)
        assertEquals(0.5, j.getDouble("common_px_max"), 1e-9)
        assertEquals(9, j.getInt("limit"))
        val by = j.getJSONObject("moving_by")
        assertEquals(1, by.getInt("lost")); assertEquals(1, by.getInt("few_points")); assertEquals(0, by.getInt("detector"))
    }
}


/** 준비 중 남은 시간(warmup_left_s) */
class BreathWarmupLeftTest {
    private val scene = Scene(wave(0.75, 0.8))

    private fun run(seconds: Double, external: (Double) -> Boolean = { false }): List<BreathEstimator.Result> {
        val est = BreathEstimator()
        val out = ArrayList<BreathEstimator.Result>()
        for (i in 0 until (seconds * 30).toInt()) {
            val t = i / 30.0
            est.addFrame(scene.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong(), external(t))?.let { out += it }
        }
        return out
    }

    private fun collecting(r: BreathEstimator.Result) = r.state == State.WARMUP && r.reason == "collecting"

    /** 처음 모으는 동안 15초에서 0 가까이까지 줄고, 지난 시각만큼 정확히 준다. 그 뒤 confirming과 MEASURING에서는 null */
    @Test fun countsDownToWindowFull() {
        val rs = run(30.0)
        val first = rs.takeWhile { it.state == State.WARMUP && it.reason != "confirming" }
        val left = first.filter { it.warmupLeftS != null }
        assertTrue(describe(rs), left.size > 100)
        assertEquals(15.0, left.first().warmupLeftS!!, 0.2)
        assertTrue(left.last().warmupLeftS!! <= 0.2)
        // 점을 막 고른 직후(표본 없음)는 15. 그 뒤로는 첫 표본 시각 기준
        for ((a, b) in left.drop(1).zipWithNext()) {
            assertTrue(b.warmupLeftS!! <= a.warmupLeftS!!)
            // 남은 시간 + 지난 시각이 그대로다(별도 타이머가 아니라 첫 표본 시각 기준)
            assertEquals(a.warmupLeftS!! + rs.sec(a), b.warmupLeftS!! + rs.sec(b), 1e-6)
        }
        assertTrue(rs.filter { !collecting(it) }.all { it.warmupLeftS == null })
        assertTrue(rs.any { it.reason == "confirming" })
        assertTrue(rs.any { it.state == State.MEASURING })
        // 구간이 찬 뒤 처음 나온 결과는 collecting이 아니다
        val after = rs[rs.indexOf(first.last()) + 1]
        assertTrue(after.reason == "confirming" || after.state == State.MEASURING)
    }

    /** 움직임이 나면 null, 움직임이 끝나고 다시 모으기 시작하면 15초부터 다시 센다 */
    @Test fun restartsAfterMoving() {
        val rs = run(20.0) { it in 8.0..8.5 }
        val moving = rs.filter { it.state == State.MOVING }
        assertTrue(describe(rs), moving.isNotEmpty())
        assertTrue(moving.all { it.warmupLeftS == null })
        val before = rs.last { collecting(it) && rs.sec(it) < 8.0 }
        val again = rs.first { collecting(it) && rs.sec(it) > rs.sec(moving.last()) }
        assertTrue(before.warmupLeftS!! < 8.0)
        assertEquals(15.0, again.warmupLeftS!!, 0.2)
        val later = rs.filter { collecting(it) && rs.sec(it) > rs.sec(again) }
        assertTrue(later.isNotEmpty())
        for ((a, b) in later.zipWithNext()) assertTrue(b.warmupLeftS!! <= a.warmupLeftS!!)
        assertTrue(later.last().warmupLeftS!! < before.warmupLeftS!!)
    }

    /** 이벤트: collecting에서만 소수 1자리로, 그 밖에는 null */
    @Test fun eventField() {
        fun ev(state: State, reason: String?, left: Double?) = BreathReport.json(
            BreathEstimator.Result(2_000_000_000L, state, reason = reason, warmupLeftS = left), 5000, { it / 1_000_000 }, 640, 480)
        assertEquals(7.3, ev(State.WARMUP, "collecting", 7.26).getDouble("warmup_left_s"), 1e-9)
        assertTrue(ev(State.WARMUP, "confirming", 3.0).isNull("warmup_left_s"))
        assertTrue(ev(State.MOVING, "moving", 3.0).isNull("warmup_left_s"))
        assertTrue(ev(State.WARMUP, "collecting", null).isNull("warmup_left_s"))
        assertTrue(BreathReport.json(BreathEstimator.Result(2_000_000_000L, State.MEASURING, bpm = 42.0), 5000, { it / 1_000_000 }, 640, 480).isNull("warmup_left_s"))
    }
}
