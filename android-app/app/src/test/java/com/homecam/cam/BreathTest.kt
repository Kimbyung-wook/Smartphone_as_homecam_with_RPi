package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathDiag
import com.homecam.cam.core.BreathLoad
import com.homecam.cam.core.BreathReport
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.MotionDetector
import com.homecam.cam.core.StreamCrop
import com.homecam.cam.core.BreathEstimator.State
import com.homecam.cam.core.Corners
import com.homecam.cam.core.FlowTracker
import com.homecam.cam.core.GrayImage
import com.homecam.cam.core.PxRect
import com.homecam.cam.core.Pyramid
import org.json.JSONObject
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
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

/** 소수점 픽셀 이동을 정확히 만들 수 있도록 4배 크기로 그려 둔 무작위 무늬 */
private class Texture(seed: Long, private val contrast: Float) {
    private val img = synchronized(CACHE) { CACHE.getOrPut(seed) { load(seed) } }

    fun at(x: Float, y: Float) = 120 + contrast * img.sample((x + PAD) * 4, (y + PAD) * 4)

    companion object {
        private const val PAD = 20f
        private const val S = 1450
        /** 무늬 하나가 8MB라 최근 것 12개만 둔다 */
        private val CACHE = object : LinkedHashMap<Long, GrayImage>(16, 0.75f, true) {
            override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Long, GrayImage>?) = size > 12
        }

        /**
         * 만들기가 오래 걸려(1450x1450에 흐리기 40번) 한 번 만든 무늬는 build 폴더에 두고 함께 쓴다(fork끼리, 다음 실행).
         * 값은 만든 그대로 저장해 읽으므로 같다. 만드는 법을 바꾸면 [VERSION]을 올린다
         */
        private const val VERSION = 1
        private val DIR = java.io.File("build/tmp/homecam-texture")

        private val SIZE = S.toLong() * S * 4

        /** 온전한 파일이 있으면 읽고, 없거나 읽다 실패하면(다른 시험 JVM이 만드는 중 등) 직접 그린다 */
        private fun load(seed: Long): GrayImage {
            val f = java.io.File(DIR, "v$VERSION-$seed.bin")
            read(f)?.let { return GrayImage(S, S, it) }
            val g = draw(seed)
            // 온전한 파일이 이미 있으면 덮어쓰지 않는다
            if (f.length() == SIZE) return g
            try {
                val buf = java.nio.ByteBuffer.allocate(S * S * 4)
                buf.asFloatBuffer().put(g.px)
                DIR.mkdirs()
                val tmp = java.io.File.createTempFile("v$VERSION-$seed-", ".tmp", DIR)
                tmp.writeBytes(buf.array())
                if (f.length() == SIZE || !tmp.renameTo(f)) tmp.delete()
            } catch (_: java.io.IOException) {
                // 저장은 다음 실행을 빠르게 할 뿐이다. 실패해도 그린 무늬를 쓴다
            }
            return g
        }

        private fun read(f: java.io.File): FloatArray? = try {
            if (f.length() != SIZE) null
            else f.readBytes().takeIf { it.size.toLong() == SIZE }?.let { b -> FloatArray(S * S).also { java.nio.ByteBuffer.wrap(b).asFloatBuffer().get(it) } }
        } catch (_: java.io.IOException) { null }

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

/** 화면 위치(px)와 시각마다의 값. 화소마다 불리므로 Kotlin 함수형(값을 상자에 담아 넘김) 대신 기본형으로 받는다 */
private fun interface Field { fun at(t: Double, x: Float, y: Float): Float }
/** 화면 위치(px)마다의 배율 */
private fun interface Depth { fun at(x: Float, y: Float): Float }
/** 화면 위치(px)가 어느 쪽인지 */
private fun interface Area { fun has(x: Float, y: Float): Boolean }
/** 화면 위치(px)가 몇 번 면인지 */
private fun interface Zone { fun of(x: Float, y: Float): Int }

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
    val depth: Depth? = null,
    /** 기기 잡음 제거 세기(0~1, 시각마다). 3x3 평균과 섞는다. null이면 없음 */
    val smooth: ((Double) -> Double)? = null,
    /** 가슴·배 타원을 위에서부터 덮는 이불의 비율(타원 높이 기준 0~1, 시각마다). 이불은 움직이지 않는다 */
    val cover: ((Double) -> Double)? = null,
    /** 시각과 화면 위치(px)마다 더하는 이동(px). 방의 회전·원근처럼 위치마다 다른 흔들림. null이면 없음 */
    val fieldX: Field? = null,
    val fieldY: Field? = null,
    /** 가슴·배 타원의 크기 배율(가까이서 찍으면 크다) */
    val chestScale: Float = 1f,
    /**
     * 숨에 따른 옷의 움직임 모양. 0: 가운데가 가장 큰 위아래 이동, 1: 몸통 전체가 똑같이 위아래 이동,
     * 2: 위에서 찍을 때 가슴이 카메라 쪽으로 오르내려 화면 가운데에서 바깥쪽으로 퍼지는 움직임(가장 큰 점이 [chest] px)
     */
    val profile: Int = 0,
    /** 잡음을 이웃 화소와 섞어(실제 카메라처럼 덩어리진 잡음) 쓴다. 화소 하나의 표준편차는 [noise] 그대로 */
    val noiseCorr: Boolean = false,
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
        val nz = if (!noiseCorr) null else FloatArray(W * H) { GAUSS[(n0 + it) and MASK] }.let { a ->
            // 가로세로 [1,1,1]/3을 두 번: 표준편차가 0.235배가 되므로 되돌린다
            var g = a
            repeat(2) {
                val o = FloatArray(W * H)
                for (y in 0 until H) for (x in 0 until W) o[y * W + x] = (g[y * W + max(0, x - 1)] + g[y * W + x] + g[y * W + min(W - 1, x + 1)]) / 3
                val o2 = FloatArray(W * H)
                for (y in 0 until H) for (x in 0 until W) o2[y * W + x] = (o[max(0, y - 1) * W + x] + o[y * W + x] + o[min(H - 1, y + 1) * W + x]) / 3
                g = o2
            }
            for (i in g.indices) g[i] *= 4.26f
            g
        }
        for (y in 0 until H) for (x in 0 until W) {
            val k = depth?.at(x.toFloat(), y.toFloat()) ?: 1f
            val sx = x - cx * k - (fieldX?.at(t, x.toFloat(), y.toFloat()) ?: 0f)
            val sy = y - cy * k - (fieldY?.at(t, x.toFloat(), y.toFloat()) ?: 0f)
            val ex = (sx - b - 160) / (60 * chestScale)
            val ey = (sy - 120) / (45 * chestScale)
            val r = ex * ex + ey * ey
            // 가운데가 가장 크게 움직이고 가장자리로 갈수록 작다
            val v = if (chest != null && r < 1f && ey < -1f + 2f * cov) blanket.at(sx, sy)
            else if (chest != null && r < 1f) when (profile) {
                1 -> cloth.at(sx - b, sy - c)
                2 -> { val k2 = c * exp(-r) / (0.4289f * 60 * chestScale); cloth.at(sx - b - k2 * (sx - b - 160), sy - k2 * (sy - 120)) }
                else -> cloth.at(sx - b, sy - c * exp(-r))
            } else bed.at(sx, sy)
            out[y * W + x] = (v * g + (nz?.get(y * W + x) ?: GAUSS[(n0 + y * W + x) and MASK]) * noise).toInt().coerceIn(0, 255).toByte()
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

    /** 같은 장면을 추정기 여러 개(영역·설정만 다름)에 함께 넣는다. 프레임은 한 번만 그린다. 추정기는 프레임을 읽기만 하므로 따로 돌린 것과 같다 */
    fun runAll(seconds: Double, ests: List<BreathEstimator>, fps: Double = 30.0): List<List<BreathEstimator.Result>> {
        val out = ests.map { ArrayList<BreathEstimator.Result>() }
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            val f = frame(t)
            for ((k, est) in ests.withIndex()) est.addFrame(f, W, H, W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out[k] += it }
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
    /**
     * 예전의 알려진 한계(가까운 난간만 1Hz로 크게 흔들리면 분당 60회를 냄). 따로 노는 면이 숨 후보와 같은 주기로 움직이는지 보는
     * 검사(화면 가장자리 띠)를 넣은 뒤로는 숫자를 내지 않는다
     */
    @Test fun nearRailRockingIsNotMeasured() {
        val rail = { _: Float, y: Float -> if (y > 190f) 1f else 0.1f }
        assertNeverMeasures(Scene(cameraX = wave(1.0, 1.5), cameraY = wave(1.0, 0.5), depth = rail).run(40.0))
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

    /** BRS-05: 유한하지 않은 값이 있어도 예외 없이 만든다. bpm이 그러면 NO_SIGNAL, null을 받지 않는 목록에서는 그 항목을 뺀다 */
    @Test fun nonFiniteValuesAreDropped() {
        val nan = Float.NaN
        val inf = Float.POSITIVE_INFINITY
        val wave = BreathEstimator.Wave(1_900_000_000L, 100, floatArrayOf(0.1f, nan))
        val tracks = BreathEstimator.Tracks(1_900_000_000L, 200, intArrayOf(0), listOf(floatArrayOf(0.001f, inf)))
        val wall = { ns: Long -> ns / 1_000_000 }
        // bpm이 NaN이면 숫자 없이 NO_SIGNAL
        for (bpm in listOf(Double.NaN, Double.POSITIVE_INFINITY, null)) {
            val r = BreathEstimator.Result(2_000_000_000L, State.MEASURING, bpm = bpm, confidence = Double.NaN,
                points = listOf(floatArrayOf(0.4f, 0.5f)), vectors = listOf(floatArrayOf(0f, 1f)), wave = wave, tracks = tracks)
            val j = BreathReport.json(r, 5000, wall, 320, 240, roi = listOf(0.1, Double.NaN, 0.5, 0.5))
            assertEquals("NO_SIGNAL", j.getString("state"))
            assertEquals(BreathReport.INVALID, j.getString("reason"))
            assertTrue(j.isNull("bpm"))
            assertEquals(0.0, j.getDouble("confidence"), 0.0)
            assertTrue(j.isNull("wave")); assertTrue(j.isNull("tracks")); assertTrue(j.isNull("roi"))
            assertEquals(0, j.getJSONArray("vectors").length())
            assertEquals(BreathEstimator.State.NO_SIGNAL, BreathReport.state(r).first)
            j.toString()
        }
        // bpm은 맞고 다른 값이 유한하지 않으면: MEASURING은 그대로, 그 항목만 뺀다
        val r = BreathEstimator.Result(2_000_000_000L, State.MEASURING, bpm = 42.0, confidence = 0.8,
            region = floatArrayOf(0.1f, inf, 0.2f, 0.2f), points = listOf(floatArrayOf(0.4f, 0.5f), floatArrayOf(nan, 0.5f)),
            vectors = listOf(floatArrayOf(0f, 1f), floatArrayOf(0f, 1f)), wave = wave, tracks = tracks)
        val j = BreathReport.json(r, 5000, wall, 320, 240)
        assertEquals("MEASURING", j.getString("state"))
        assertEquals(42.0, j.getDouble("bpm"), 1e-9)
        assertTrue(j.isNull("region"))
        assertEquals(1, j.getJSONArray("points").length())
        assertEquals(0, j.getJSONArray("vectors").length())
        assertTrue(j.isNull("wave"))
        assertTrue(j.isNull("tracks"))
        // tracks 표본 하나만 무한대면 그 표본만 null
        val ok = BreathEstimator.Result(2_000_000_000L, State.MEASURING, bpm = 42.0, points = listOf(floatArrayOf(0.4f, 0.5f)), tracks = tracks)
        val xy = BreathReport.json(ok, 5000, wall, 320, 240).getJSONObject("tracks").getJSONArray("xy").getJSONArray(0)
        assertTrue(xy.isNull(1))
        // 준비 중 남은 시간, 따라가는 점
        val w = BreathEstimator.Result(2_000_000_000L, State.WARMUP, reason = "collecting", warmupLeftS = Double.NaN,
            watch = listOf(floatArrayOf(0.1f, 0.1f), floatArrayOf(inf, 0.1f)))
        val wj = BreathReport.json(w, 5000, wall, 320, 240)
        assertTrue(wj.isNull("warmup_left_s"))
        assertEquals(1, wj.getJSONArray("watch").length())
    }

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
     * - 덮이지 않은 곳에서 숨이 이어지면: 20%, 40%는 계속 잰다. 70%는 측정 불가(NO_SIGNAL)로 끝나도 된다(사용자 결정, 2026-12-30).
     *   덮기 전 가슴 위쪽의 점은 무늬가 바뀌어 놓치므로, 드러난 아래쪽의 위 띠에 정지한 점이 모자라 정지한 점에 둘러싸였다고 볼 수 없다.
     *   덮은 뒤 숫자를 내면 맞아야 한다(45±2)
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
            if (frac < 0.5) {
                assertEquals("$frac", State.MEASURING, keep.last().state)
                assertEquals(45.0, keep.last().bpm!!, 2.0)
            } else {
                assertEquals("$frac ${describe(keep)}", State.NO_SIGNAL, keep.last().state)
                assertNull(keep.last().bpm)
                assertTrue("$frac", keep.filter { keep.sec(it) >= 26 && it.state == State.MEASURING }.all { abs(it.bpm!! - 45.0) <= 2.0 })
            }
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
        assertEquals(0, j.getInt("evals"))
        assertTrue(j.isNull("last_eval"))
        assertEquals(1, j.getJSONObject("step_by").getInt("collecting"))
    }
}

/** 판정 단계 진단(IFC-05 `breath_diag`의 `eval_by`·`last_eval` 등) */
class BreathEvalDiagTest {
    private fun run(scene: Scene, seconds: Double, est: BreathEstimator = BreathEstimator()): Pair<List<BreathEstimator.EvalStat>, BreathDiag> {
        val d = BreathDiag(windowMs = 10_000)
        val evals = ArrayList<BreathEstimator.EvalStat>()
        for (i in 0 until (seconds * 30).toInt()) {
            val t = i / 30.0
            val r = est.addFrame(scene.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
            est.lastEval?.let { evals += it }
            d.add(r, est.lastMotion, est.lastLuma, est.lastBucketFrames, est.lastEval, est.lastRestart)
            d.onFrame()
            d.roll((t * 1000).toLong())
        }
        return evals to d
    }

    @Test fun breathingShowsMeasuringWithGroupAmplitude() {
        val (ev, d) = run(Scene(wave(0.7, 0.8)), 32.0)
        // 15초부터 1초마다 판정. 진단은 10초 구간마다 끊으므로 마지막 구간은 20~30초
        assertTrue("${ev.size}", ev.size in 14..19)
        val m = ev.last()
        assertEquals("measuring", m.reason)
        assertTrue(m.group >= 4)
        assertTrue("${m.groupAmpPx}", m.groupAmpPx!! in 0.2..1.0)
        assertTrue(m.ratioPts in m.group..m.ampPts)
        assertTrue(m.ampPts <= m.valid)
        assertEquals(false, m.peakAtEdge)
        assertTrue(m.autocorr!! >= 0.5 && m.peakRatio!! >= 0.6 && m.recentShare!! >= 0.45)
        assertTrue(m.refAvg > 0.8)
        val j = d.last!!
        assertTrue(j.getInt("evals") >= 9)
        assertEquals(j.getInt("evals"), j.getJSONObject("eval_by").let { b -> BreathDiag.EVAL_REASONS.sumOf { b.getInt(it) } })
        val le = j.getJSONObject("last_eval")
        assertEquals("measuring", le.getString("reason"))
        // 주파수(호흡수와 같은 뜻)는 내지 않는다
        for (k in le.keys()) assertFalse(k, k.contains("hz") || k.contains("bpm") || k.contains("freq"))
    }

    @Test fun emptyBedShowsWhereItStopped() {
        val (ev, d) = run(Scene(), 25.0)
        assertTrue(ev.isNotEmpty())
        assertTrue(ev.none { it.reason == "measuring" || it.reason == "confirming" })
        assertTrue(ev.all { it.reason in BreathDiag.EVAL_REASONS })
        assertEquals("no_periodic_motion", ev.last().reason)
        assertTrue(ev.last().group < 4)
        assertNull(ev.last().groupAmpPx)
        assertTrue(d.last!!.getJSONObject("eval_by").getInt("no_periodic_motion") >= 5)
    }

    @Test fun restartBeforeWindowIsCounted() {
        // 8초마다 크게 뒤척이면 15초를 채우지 못한다
        val (ev, d) = run(Scene(wave(0.7, 0.8), bodyShift = { t -> if (t % 8.0 < 0.3) 10.0 * (t % 8.0) / 0.3 else 0.0 }), 30.0)
        assertTrue(ev.isEmpty())
        assertTrue(d.last!!.getJSONObject("restart_by").getInt("motion") >= 1)
        assertTrue(d.last!!.getJSONObject("step_by").getInt("moving") >= 1)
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

/** 화면에 보여 줄 근거(roi, watch, tracks)와 측정 영역(breath_roi) */
class BreathRoiTest {
    private fun sq(a: Double): FloatArray { val s = sqrt(a).toFloat(); return floatArrayOf(0.5f - s / 2, 0.5f - s / 2, s, s) }
    private fun est(roi: FloatArray?) = BreathEstimator(BreathEstimator.Config(roi = roi))
    private val breathing = wave(0.75, 0.8)

    /** tracks는 점마다 실제로 잰 변위다. 합성 장면에서 준 가슴의 이동(세로)과 모양·크기가 맞는다 */
    @Test fun tracksMatchTrueDisplacement() {
        val rs = Scene(breathing).run(30.0)
        val r = rs.last()
        assertEquals(describe(rs), State.MEASURING, r.state)
        val tk = r.tracks!!
        assertEquals(200, tk.dtMs)
        assertEquals(min(12, r.points.size), tk.idx.size)
        assertTrue(tk.idx.withIndex().all { (k, i) -> k == i })
        val m = 16 // 3초를 0.2초 간격
        val end = tk.endTsNs / 1e9 - 1.0
        for ((k, i) in tk.idx.withIndex()) {
            val xy = tk.xy[k]
            assertEquals(2 * m, xy.size)
            assertTrue(xy.none { it.isNaN() })
            val px = r.points[i][0] * Scene.W
            val py = r.points[i][1] * Scene.H
            val ex = (px - 160) / 60
            val ey = (py - 120) / 45
            val gain = exp(-(ex * ex + ey * ey)) / Scene.H
            val truth = detrend(DoubleArray(m) { j -> breathing(end - (m - 1 - j) * 0.2) * gain })
            val dy = DoubleArray(m) { xy[2 * it + 1].toDouble() }
            val dx = DoubleArray(m) { xy[2 * it].toDouble() }
            val corr = truth.indices.sumOf { truth[it] * dy[it] } / sqrt(truth.sumOf { it * it } * dy.sumOf { it * it })
            assertTrue("점 $i 상관 $corr", corr > 0.9)
            val ratio = rms(dy) / rms(truth)
            assertTrue("점 $i 크기 비 $ratio", ratio in 0.6..1.4)
            // 가로로는 움직이지 않았다
            assertTrue("점 $i 가로 ${rms(dx)}", rms(dx) < 0.3 * rms(truth) * Scene.H / Scene.W + 1e-4)
        }
    }

    /** MEASURING이 아니면 tracks가 없고 watch(따라가는 점)가 있다. MEASURING이면 반대 */
    @Test fun watchAndTracksByState() {
        val rs = Scene(breathing).run(30.0) + Scene().run(30.0)
        for (r in rs) {
            if (r.state == State.MEASURING) {
                assertNotNull(r.tracks)
                assertTrue(r.watch.isEmpty())
            } else {
                assertNull(r.tracks)
            }
        }
        val warm = rs.filter { it.state == State.WARMUP || it.state == State.NO_SIGNAL }
        assertTrue(warm.all { it.watch.size in 1..BreathEstimator.MAX_SHOWN })
        assertTrue(warm.all { w -> w.watch.all { it[0] in 0f..1f && it[1] in 0f..1f } })
        // 화면에 고르게: 300점 중 40점이 화면 네 귀퉁이 쪽에도 있다
        val w = warm.first().watch
        assertTrue(w.any { it[0] < 0.3f && it[1] < 0.3f } && w.any { it[0] > 0.7f && it[1] > 0.7f })
        // 측정 영역이 있으면 영역 안의 점만
        val roi = floatArrayOf(0.1f, 0.1f, 0.3f, 0.3f)
        val inRoi = Scene(breathing).run(5.0, est(roi)).filter { it.watch.isNotEmpty() }
        assertTrue(inRoi.isNotEmpty())
        assertTrue(inRoi.all { r -> r.watch.all { it[0] in 0.09f..0.41f && it[1] in 0.09f..0.41f } })
    }

    @Test fun eventFields() {
        val rs = Scene(breathing).run(30.0)
        val wall = { ns: Long -> ns / 1_000_000 }
        val m = BreathReport.json(rs.last(), 5000, wall, 320, 240, 100L, 50L, listOf(0.1, 0.2, 0.5, 0.6))
        assertEquals(0.6, m.getJSONArray("roi").getDouble(3), 1e-9)
        assertEquals(0, m.getJSONArray("watch").length())
        val t = m.getJSONObject("tracks")
        assertEquals(200, t.getInt("dt_ms"))
        assertEquals(rs.last().tracks!!.endTsNs / 1_000_000, t.getLong("end_ts_ms"))
        assertEquals(rs.last().tracks!!.endTsNs / 1000 - 100, t.getLong("end_media_us"))
        assertEquals(rs.last().tracks!!.endTsNs / 1000 - 50, t.getLong("end_media_us_hq"))
        assertEquals(t.getJSONArray("idx").length(), t.getJSONArray("xy").length())
        assertEquals(32, t.getJSONArray("xy").getJSONArray(0).length())
        val w = BreathReport.json(rs.first(), 5000, wall, 320, 240)
        assertTrue(w.isNull("roi"))
        assertTrue(w.isNull("tracks"))
        assertTrue(w.getJSONArray("watch").length() > 0)
        // 놓친 표본은 null(이어 채우지 않음)
        val r = BreathEstimator.Result(2_000_000_000L, State.MEASURING, bpm = 42.0,
            tracks = BreathEstimator.Tracks(1_900_000_000L, 200, intArrayOf(0), listOf(floatArrayOf(0.001f, Float.NaN, 0.00123456f, -0.002f))))
        val xy = BreathReport.json(r, 5000, wall, 320, 240).getJSONObject("tracks").getJSONArray("xy").getJSONArray(0)
        assertTrue(xy.isNull(1))
        assertEquals(0.00123, xy.getDouble(2), 1e-9)
        // MEASURING이 아니면 tracks를 보내지 않는다(빈 침대의 잡음을 숨처럼 보이지 않게)
        val no = BreathEstimator.Result(2_000_000_000L, State.NO_SIGNAL, reason = "irregular", tracks = r.tracks)
        assertTrue(BreathReport.json(no, 5000, wall, 320, 240).isNull("tracks"))
    }

    @Test fun breathZoneMaskCoversRoi() {
        assertTrue(CamConfig().breathZoneMask().all { it })
        val m = CamConfig(breathRoi = listOf(0.3, 0.4, 0.2, 0.2)).breathZoneMask()
        // 가로 0.3~0.5 → 2~3열(0.25~0.5), 세로 0.4~0.6 → 2~3행(0.333~0.667)
        val on = m.indices.filter { m[it] }.map { it % 8 to it / 8 }
        assertEquals(listOf(2 to 2, 3 to 2, 2 to 3, 3 to 3), on)
    }

    /**
     * 측정 영역이 있으면 영역 밖의 움직임은 측정을 멈추지 않는다(호흡용 움직임 판정을 영역 칸으로만 돌림, CamService와 같은 연결).
     * 영역 안에서 뒤척이면 MOVING이다
     */
    @Test fun motionOutsideRoiDoesNotStop() {
        fun run(roi: List<Double>): List<BreathEstimator.Result> {
            val zones = CamConfig(breathRoi = roi).breathZoneMask()
            val det = MotionDetector()
            val est = est(roi.map { it.toFloat() }.toFloatArray())
            // 가운데 가슴·배가 26초에 오른쪽으로 25px 옮겨 간다(뒤척임)
            val scene = Scene(breathing, bodyShift = { t -> ((t - 26) / 1.0).coerceIn(0.0, 1.0) * 25 })
            val out = ArrayList<BreathEstimator.Result>()
            var ext = false
            for (i in 0 until 40 * 30) {
                val t = i / 30.0
                val f = scene.frame(t)
                if (i % 3 == 0) ext = det.process(f, Scene.W, Scene.H, Scene.W, 1, 50, zones)
                est.addFrame(f, Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong(), ext)?.let { out += it }
            }
            return out
        }
        // 가슴을 포함한 영역: 뒤척이면 멈춘다
        val inside = run(listOf(0.25, 0.25, 0.5, 0.5))
        assertTrue(describe(inside), inside.any { it.state == State.MEASURING && inside.sec(it) < 26 })
        assertTrue(describe(inside), inside.any { it.state == State.MOVING && inside.sec(it) in 26.0..29.0 })
        // 가슴 밖(왼쪽 위 침구)만 영역: 가운데의 뒤척임으로는 MOVING이 아니다
        val outside = run(listOf(0.0, 0.0, 0.25, 0.3))
        assertTrue(describe(outside), outside.none { it.state == State.MOVING })
    }

    /**
     * 영역을 가슴에 꼭 맞게 작게 그려도 잰다. 영역 둘레(사방으로 영역 크기만큼)의 점을 기준으로 흔들림을 구하므로 숨이 공통 흔들림으로 빠지지 않는다
     * (둘레 기준 점이 없던 때는 화면의 15% 이하 영역에서 background_same_rhythm으로 못 쟀다)
     */
    @Test fun tightRoiOnChestMeasuresWithRing() {
        for ((name, roi) in listOf("5%" to sq(0.05), "10%" to sq(0.10), "타원에 꼭 맞음" to floatArrayOf(0.3125f, 0.3125f, 0.375f, 0.375f), "25%" to sq(0.25))) {
            val rs = Scene(breathing).run(40.0, est(roi))
            assertEquals("$name ${describe(rs)}", State.MEASURING, rs.last().state)
            assertEquals(name, 45.0, rs.last().bpm!!, 2.0)
            // 기준 점은 화면(watch, points)에 내지 않는다
            assertTrue(rs.all { r -> (r.watch + r.points).all { it[0] >= roi[0] - 0.01f && it[0] <= roi[0] + roi[2] + 0.01f && it[1] >= roi[1] - 0.01f && it[1] <= roi[1] + roi[3] + 0.01f } })
        }
    }

    /** 확인: 영역을 그린 채 빈 침대에서 카메라가 흔들리거나 0.5~1Hz로 주기적으로 흔들려도(원근 포함) 숫자를 내지 않는다 */
    @Test fun roiWithShakeNeverMeasures() {
        val grad = { _: Float, y: Float -> 0.6f + y / 240f * 0.8f }
        val shake = { t: Double -> 0.6 * sin(2 * PI * 0.37 * t) + 0.4 * sin(2 * PI * 1.13 * t) }
        val scenes = listOf(
            "흔들림" to { Scene(cameraX = shake, cameraY = shake) },
            "0.5Hz" to { Scene(cameraX = wave(0.5, 1.5), cameraY = wave(0.5, 0.5)) },
            "1Hz" to { Scene(cameraX = wave(1.0, 1.5), cameraY = wave(1.0, 0.5)) },
            "0.75Hz 원근" to { Scene(cameraX = wave(0.75, 1.0), cameraY = wave(0.75, 0.4), depth = grad) },
        )
        for ((name, sc) in scenes) for (a in listOf(0.05, 0.10, 0.25)) {
            val rs = sc().run(40.0, est(sq(a)))
            assertTrue("$name $a ${describe(rs)}", rs.none { it.state == State.MEASURING })
        }
    }

    private fun detrend(v: DoubleArray): DoubleArray {
        val n = v.size
        val mx = (n - 1) / 2.0
        val my = v.average()
        val b = v.indices.sumOf { (it - mx) * (v[it] - my) } / v.indices.sumOf { (it - mx) * (it - mx) }
        return DoubleArray(n) { v[it] - (my + b * (it - mx)) }
    }

    private fun rms(v: DoubleArray) = sqrt(v.sumOf { it * it } / v.size)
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

/** 실제 숨처럼 들숨이 짧고 날숨이 길며, 숨마다 길이(jitter)와 크기가 조금씩 다르다 */
private class FieldBreath(val hz: Double, val amp: Double, val jitter: Double, seed: Long) : (Double) -> Double {
    private val st = ArrayList<Double>(); private val du = ArrayList<Double>(); private val am = ArrayList<Double>()
    init {
        val rnd = Random(seed)
        var t = -30.0
        while (t < 120) {
            val d = (1 / hz) * (1 + jitter * rnd.nextGaussian()).coerceIn(0.6, 1.6)
            st += t; du += d; am += amp * (1 + 0.2 * rnd.nextGaussian()).coerceIn(0.5, 1.5); t += d
        }
    }
    private fun k(x: Double) = st.binarySearch(x).let { if (it < 0) -it - 2 else it }.coerceIn(0, st.size - 1)
    override fun invoke(x: Double): Double {
        val k = k(x)
        val ph = ((x - st[k]) / du[k]).coerceIn(0.0, 1.0)
        val s = if (ph < 0.4) (1 - kotlin.math.cos(PI * ph / 0.4)) / 2 else (1 + kotlin.math.cos(PI * (ph - 0.4) / 0.6)) / 2
        return am[k] * (2 * s - 1)
    }
    private fun phase(x: Double) = k(x) + ((x - st[k(x)]) / du[k(x)]).coerceIn(0.0, 1.0)
    /** 최근 20초의 실제 호흡수(분당) */
    fun rate(t: Double) = (phase(t) - phase(t - 20)) * 3
}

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
/** 안전 시험 장면 하나. [group]은 기존 시험의 묶음 번호 */
private class SafetyCase(val label: String, val roi: FloatArray?, val seconds: Double, val group: Int, val scene: () -> Scene)

/** 느린 흔들림(0.1~0.3Hz) 빈 침대 77장면 × 영역 3가지 = 231장면. 대역 밖의 숨(분당 9·10회)도 넣었다. [noise]는 화소 잡음(덩어리진 잡음) */
private object SlowSweep {
    private fun sway(hz: Double, a: Double) = { t: Double -> a * sin(2 * PI * hz * t) }
    private val rois = listOf<Pair<String, FloatArray?>>("없음" to null, "가운데32x43" to floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f), "전체" to floatArrayOf(0f, 0f, 1f, 1f))

    fun cases(noise: Double): List<SafetyCase> {
        val sc = ArrayList<Pair<String, () -> Scene>>()
        fun add(name: String, make: () -> Scene) { sc += name to make }
        for (hz in listOf(0.1, 0.15, 0.2, 0.25, 0.3)) for (a in listOf(0.5, 2.0)) {
            add("카메라 흔들림 ${hz}Hz ${a}px") { Scene(null, cameraX = sway(hz, a), cameraY = sway(hz, a * 0.6), noise = noise, noiseCorr = true) }
            for ((ln, room) in listOf<Pair<String, Area>>("방 오른쪽25" to Area { x, _ -> x > 240 }, "방 아래30" to Area { _, y -> y > 168 }, "방 위+왼쪽" to Area { x, y -> y < 48 || x < 48 }))
                add("$ln ${hz}Hz ${a}px") { Scene(null, noise = noise, noiseCorr = true,
                    fieldX = { t, x, y -> if (room.has(x, y)) (a * sin(2 * PI * hz * t)).toFloat() else 0f },
                    fieldY = { t, x, y -> if (room.has(x, y)) (0.5 * a * sin(2 * PI * hz * t)).toFloat() else 0f }) }
            add("침대만 흔들림(방 오른쪽25 정지) ${hz}Hz ${a}px") { Scene(null, noise = noise, noiseCorr = true,
                fieldX = { t, x, _ -> if (x <= 240) (a * sin(2 * PI * hz * t)).toFloat() else 0f }) }
            add("원근 흔들림(아래가 1.6배) ${hz}Hz ${a}px") { Scene(null, cameraY = sway(hz, a), depth = { _, y -> 0.6f + y / 240f }, noise = noise, noiseCorr = true) }
        }
        for (hz in listOf(0.1, 0.15, 0.2, 0.25, 0.3)) for (d in listOf(0.03, 0.08))
            add("밝기 흔들림 ${hz}Hz ±${(d * 100).toInt()}%") { Scene(null, light = { t -> 1 + d * sin(2 * PI * hz * t) }, noise = noise, noiseCorr = true) }
        for (a in listOf(1.0, 3.0)) add("느린 밀림 ${a}px/40초") { Scene(null, cameraX = { t -> a * t / 40 }, cameraY = { t -> 0.5 * a * t / 40 }, noise = noise, noiseCorr = true) }
        add("느린 밀림+0.2Hz 흔들림") { Scene(null, cameraX = { t -> t / 40 + 0.5 * sin(2 * PI * 0.2 * t) }, noise = noise, noiseCorr = true) }
        for (hz in listOf(0.15, 0.17)) for (a in listOf(0.1, 0.3))
            add("대역 밖 숨 ${hz}Hz ${a}px") { Scene(FieldBreath(hz, a / 2, 0.1, 99), noise = noise, noiseCorr = true) }
        return sc.flatMap { (name, make) -> rois.map { r -> SafetyCase("느린 흔들림 잡음 $noise / $name / 영역 ${r.first}", r.second, 50.0, 0, make) } }
    }
}

/** 잡음만 있는 화면: 씨앗 8개 × 잡음1·잡음2 × 영역 3가지, 60초 */
private object NoiseOnly {
    fun cases(): List<SafetyCase> = buildList {
        for (nz in listOf(6.0, 8.0)) for (seed in 0L until 8L) {
            // 영역 세 가지가 같은 장면을 함께 쓴다(RefSafety가 프레임을 한 번만 그림)
            val make = { Scene(null, noise = nz, noiseCorr = true, seed = 40L + seed, contrast = if (seed % 2 == 0L) 25f else 12f) }
            for (r in listOf<FloatArray?>(null, floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f), floatArrayOf(0f, 0f, 1f, 1f)))
                add(SafetyCase("잡음만 $nz 씨앗 $seed 영역 ${r?.toList()}", r, 60.0, 0, make))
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

    /** 판정에 닿는 코드와 이 시험 파일의 지문 */
    private val print: String by lazy {
        val md = java.security.MessageDigest.getInstance("SHA-256")
        for (p in listOf("src/main/java/com/homecam/cam/core/BreathEstimator.kt", "src/main/java/com/homecam/cam/core/OpticalFlow.kt", "src/test/java/com/homecam/cam/BreathTest.kt"))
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

/**
 * 기준 영상 다시 잡기(`bad_reference`). 실기(10fps, 묶음당 1장)에서 움직임 뒤 기준과 맞는 점이 모자란 채 굳어 `no_reference`가 풀리지 않던 것.
 * 거치대가 부딪힌 뒤 천천히 기울어 자리 잡는 것(원근이 있어 공통 흔들림 모형으로 다 빠지지 않음)으로 재현한다. 고치기 전에는 끝까지 `no_reference`였다
 */
class BreathBadReferenceTest {
    private val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    private val breathing = wave(0.75, 0.8)
    private fun settle(t: Double, t0: Double, a: Double, tau: Double) = if (t < t0) 0.0 else a * (1 - exp(-(t - t0) / tau))
    private val bump = { t: Double -> ((t - 12) / 0.3).coerceIn(0.0, 1.0) * 8 }
    private val persp = { _: Float, y: Float -> 0.6f + y / 240f }

    private class Out(val rs: List<BreathEstimator.Result>, val restarts: Map<String, Int>)
    private fun run(sc: Scene, r: FloatArray?, seconds: Double): Out {
        val e = BreathEstimator(BreathEstimator.Config(roi = r))
        val out = ArrayList<BreathEstimator.Result>()
        val rb = HashMap<String, Int>()
        for (i in 0 until (seconds * 10).toInt()) {
            val t = i / 10.0
            e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out += it; e.lastRestart?.let { w -> rb.merge(w, 1, Int::plus) } }
        }
        return Out(out, rb)
    }

    @Test fun recoversAfterMountSettles() {
        val scenes = listOf(
            "움직임 뒤 기울어짐 4px(20초에 걸쳐)" to Scene(breathing, bodyShift = bump, noise = 4.0, noiseCorr = true, cameraY = { t -> settle(t, 12.3, 4.0, 20.0) }, depth = persp),
            "움직임 뒤 기울어짐 3px(10초에 걸쳐)" to Scene(breathing, bodyShift = bump, noise = 4.0, noiseCorr = true, cameraY = { t -> settle(t, 12.3, 3.0, 10.0) }, depth = persp),
            "거치대만 기울어짐 4px" to Scene(breathing, noise = 4.0, noiseCorr = true, cameraY = { t -> settle(t, 5.0, 4.0, 20.0) }, depth = persp),
        )
        for ((n, sc) in scenes) {
            val o = run(sc, roi, 130.0)
            val tail = o.rs.filter { o.rs.sec(it) >= 100 }
            assertTrue("$n: ${describe(tail)} 다시 잡음 ${o.restarts}", tail.all { it.state == State.MEASURING })
            assertTrue(n, tail.all { abs(it.bpm!! - 45) <= 2 })
            assertTrue("$n: ${o.restarts}", (o.restarts["bad_reference"] ?: 0) >= 1)
        }
    }

    /** 다시 잡지 않아도 되는 장면(움직임 뒤 가만함, 깨끗함)에서는 다시 잡지 않는다 */
    @Test fun doesNotRestartGoodReference() {
        for ((n, sc) in listOf("깨끗함" to Scene(breathing, noise = 4.0, noiseCorr = true), "움직임 뒤 가만함" to Scene(breathing, bodyShift = bump, noise = 4.0, noiseCorr = true))) {
            val o = run(sc, roi, 90.0)
            assertEquals("$n: ${o.restarts}", 0, o.restarts["bad_reference"] ?: 0)
            assertTrue("$n: ${describe(o.rs)}", o.rs.filter { o.rs.sec(it) >= 50 }.all { it.state == State.MEASURING })
        }
    }

    /** 방과 침대가 정말 따로 움직이면(거치대를 침대에 붙임) 다시 잡아도 숫자를 내지 않고, 다시 잡은 뒤에도 `no_reference`로 남는다(모으는 중이 오래 이어지지 않음) */
    @Test fun separateRoomStaysNoReference() {
        val bed = { x: Float, y: Float -> x in 90f..230f && y in 60f..180f }
        for ((n, chest) in listOf<Pair<String, ((Double) -> Double)?>>("빈 침대" to null, "숨" to breathing)) {
            val f = { t: Double -> sin(2 * PI * 0.3 * t) }
            val sc = Scene(chest, noise = 4.0, noiseCorr = true,
                fieldX = { t, x, y -> if (bed(x, y)) 0f else f(t).toFloat() },
                fieldY = { t, x, y -> if (bed(x, y)) 0f else (0.4 * f(t)).toFloat() })
            val o = run(sc, floatArrayOf(0.3f, 0.3f, 0.4f, 0.4f), 150.0)
            assertTrue("$n: ${describe(o.rs)}", o.rs.none { it.state == State.MEASURING })
            assertTrue("$n: ${o.restarts}", (o.restarts["bad_reference"] ?: 0) >= 2)
            val late = o.rs.filter { o.rs.sec(it) >= 40 }
            assertTrue("$n: ${describe(late)}", late.count { it.reason == "no_reference" } >= late.size * 0.9)
        }
    }
}
/** 디지털 줌 z로 찍은 것처럼: 가운데 1/z를 배율 1로 그려(잡음 포함) 320x240으로 늘린다(쌍선형). 잡음 덩어리도 z배로 커진다 */
private fun zoomedFrame(sc: Scene, z: Double, t: Double): ByteArray {
    val full = sc.frame(t)
    if (z == 1.0) return full
    val rw = kotlin.math.round(Scene.W / z).toInt(); val rh = kotlin.math.round(Scene.H / z).toInt()
    val x0 = (Scene.W - rw) / 2; val y0 = (Scene.H - rh) / 2
    val out = ByteArray(Scene.W * Scene.H)
    for (y in 0 until Scene.H) for (x in 0 until Scene.W) {
        val fx = ((x + 0.5) / z - 0.5).coerceIn(0.0, rw - 1.0); val fy = ((y + 0.5) / z - 0.5).coerceIn(0.0, rh - 1.0)
        val ix = min(rw - 2, fx.toInt()); val iy = min(rh - 2, fy.toInt()); val ax = fx - ix; val ay = fy - iy
        fun p(a: Int, b: Int) = (full[(y0 + b) * Scene.W + x0 + a].toInt() and 0xFF).toDouble()
        val v = (p(ix, iy) * (1 - ax) + p(ix + 1, iy) * ax) * (1 - ay) + (p(ix, iy + 1) * (1 - ax) + p(ix + 1, iy + 1) * ax) * ay
        out[y * Scene.W + x] = v.toInt().coerceIn(0, 255).toByte()
    }
    return out
}

/**
 * 흩어진 점의 튐과 뒤척임 가르기(IFC-07 `breath_*`). 실기 1.5배 줌에서 가만히 있어도 따로 튀는 점이 0.1초에 몇 개씩 생겨, 가끔 문턱 수(300점의 3%)에 닿아
 * MOVING과 15초 다시 모으기를 되풀이했다. 이웃에 움직인 점이 둘 이상 있는 점만 센다
 */
class BreathMovingClusterTest {
    private fun roiFor(z: Double): FloatArray { val rw = min(0.9, 0.32 * z).toFloat(); val rh = min(0.9, 0.43 * z).toFloat(); return floatArrayOf(0.5f - rw / 2, 0.5f - rh / 2, rw, rh) }
    private fun run(sc: Scene, z: Double, fps: Double, seconds: Double, cluster: Boolean = true): List<BreathEstimator.Result> {
        val e = BreathEstimator(BreathEstimator.Config(roi = roiFor(z), clusterMoved = cluster))
        val out = ArrayList<BreathEstimator.Result>()
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            e.addFrame(zoomedFrame(sc, z, t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out += it }
        }
        return out
    }

    /**
     * 재현(실기 1.5배 줌 진단의 모양): 10fps, 점 약 300개(문턱 9개), 가만히 있을 때 움직인 점 평균 3~4개·최대 10개 안팎, 공통 이동 0.2px 이하.
     * 옛 규칙은 가끔 문턱에 닿아 MOVING과 다시 모으기를 되풀이하고, 지금 규칙은 거의 없다
     */
    @Test fun scatteredJumpsUnderZoomAreNotMoving() {
        val roi = floatArrayOf(0.2f, 0.12f, 0.6f, 0.76f)
        for ((nz, con) in listOf(7.5 to 20f, 8.0 to 20f)) {
            fun go(cluster: Boolean): Pair<List<BreathEstimator.Result>, List<BreathEstimator.MotionStat>> {
                val sc = Scene(FieldBreath(0.6, 0.35, 0.1, 5), noise = nz, noiseCorr = true, contrast = con)
                val e = BreathEstimator(BreathEstimator.Config(roi = roi, clusterMoved = cluster))
                val rs = ArrayList<BreathEstimator.Result>(); val ms = ArrayList<BreathEstimator.MotionStat>()
                for (i in 0 until 120 * 10) {
                    val t = i / 10.0
                    val r = e.addFrame(zoomedFrame(sc, 1.5, t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
                    if (t < 10) continue
                    rs += r
                    e.lastMotion?.let { if (it.cause != "few_points") ms += it }
                }
                return rs to ms
            }
            val (old, om) = go(false)
            val (now, nm) = go(true)
            val rawAvg = nm.map { it.moved + it.scattered }.average()
            val rawMax = nm.maxOf { it.moved + it.scattered }
            val label = "잡음 $nz 대비 $con: 점 ${nm.last().points} 문턱 ${nm.last().limit} 움직인 점 평균 $rawAvg 최대 $rawMax 공통 평균 ${nm.map { it.commonPx.toDouble() }.average()}"
            // 장면이 실기 모양인지
            assertTrue(label, om.isNotEmpty() && nm.last().points >= 280 && nm.last().limit == 9 && rawAvg in 3.0..4.0 && rawMax in 8..16 && nm.map { it.commonPx.toDouble() }.average() <= 0.1)
            val o = old.count { it.state == State.MOVING }.toDouble() / old.size
            val n = now.count { it.state == State.MOVING }.toDouble() / now.size
            assertTrue("$label 옛 규칙 MOVING $o", o > 0.15)
            assertTrue("$label 지금 규칙 MOVING $n", n < 0.05)
        }
    }

    /**
     * 뒤척임·토닥임·짧은 뒤척임은 지금처럼 멈춘다. 1배·1.5배 줌, 30·10fps. 옛 규칙과 견줘
     * - 처음 MOVING은 옛 규칙보다 늦어도 한 단계(0.1초)까지
     * - 처음 MOVING부터 마지막 MOVING 뒤 15초까지 숫자가 없다(옛 숫자가 남지 않음). 다시 잰 첫 숫자는 맞는 값(옛 표본이 섞이지 않음)
     * - 알려진 한계(옛 규칙도 같음, 바꾸지 않음): 침대 전체를 흔들면 공통 흔들림으로 빠져 재기를 이어 간다. 손 크기 절반의 토닥임은 30fps 1배에서 잡지 못한다
     * - 천천히 시작하는 뒤척임은 0.1초 1.5px에 못 미치는 동안 두 규칙 모두 움직임으로 보지 않는다. 지금 규칙은 처음 넘는 한 단계에 넘은 점이 흩어져 있으면 세지 않아, 그 한 단계에 숫자가 한 번 더 나올 수 있다
     */
    @Test fun realMotionStillStops() {
        val br = wave(0.75, 0.8)
        val pat = { r: Double -> { t: Double, x: Float, y: Float -> if (t in 30.0..33.0 && hypot(x - 150.0, y - 110.0) < r) (4 * sin(2 * PI * 2 * t)).toFloat() else 0f } }
        val bed = { x: Float, y: Float -> x in 20f..300f && y in 15f..225f }
        class M(val name: String, val mustStop: Boolean, val mk: () -> Scene)
        val motions = listOf(
            M("뒤척임", true) { Scene(br, noise = 4.0, noiseCorr = true, bodyShift = { t -> ((t - 30) / 1.0).coerceIn(0.0, 1.0) * 25 }) },
            M("짧은 뒤척임(0.3초 6px)", true) { Scene(br, noise = 4.0, noiseCorr = true, bodyShift = { t -> ((t - 30) / 0.3).coerceIn(0.0, 1.0) * 6 }) },
            M("천천히 시작하는 뒤척임", true) { Scene(br, noise = 4.0, noiseCorr = true, bodyShift = { t -> val u = ((t - 30) / 1.5).coerceIn(0.0, 1.0); 25 * u * u }) },
            M("토닥임", true) { val p = pat(28.0); Scene(br, noise = 4.0, noiseCorr = true, fieldX = p, fieldY = { t, x, y -> 0.5f * p(t, x, y) }) },
            M("작은 토닥임(손 크기 절반)", false) { Scene(br, noise = 4.0, noiseCorr = true, fieldX = pat(14.0)) },
            M("침대 흔들기", false) { Scene(br, noise = 4.0, noiseCorr = true,
                fieldX = { t, x, y -> if (t in 30.0..34.0 && bed(x, y)) (3 * sin(2 * PI * 1.0 * t)).toFloat() else 0f }) },
        )
        fun sec(r: BreathEstimator.Result) = (r.tsNs - 1_000_000_000L) / 1e9
        val bad = ArrayList<String>()
        for (m in motions) for ((z, fps) in listOf(1.0 to 30.0, 1.0 to 10.0, 1.5 to 30.0)) {
            val label = "${m.name} ${z}배 ${fps.toInt()}fps"
            val now = run(m.mk(), z, fps, 55.0)
            val old = run(m.mk(), z, fps, 55.0, cluster = false)
            val fo = old.firstOrNull { sec(it) >= 29.9 && it.state == State.MOVING }?.let { sec(it) }
            val fn = now.firstOrNull { sec(it) >= 29.9 && it.state == State.MOVING }?.let { sec(it) }
            if (now.filter { sec(it) in 27.0..29.9 }.none { it.state == State.MEASURING }) bad += "$label: 움직이기 전에 재지 못함"
            if (fo != null && (fn == null || fn > fo + 0.11)) bad += "$label: 처음 MOVING 옛 $fo 지금 $fn"
            if (m.mustStop && fn == null) bad += "$label: MOVING 없음"
            if (fn != null) {
                val lastMove = now.last { it.state == State.MOVING }.let { sec(it) }
                val early = now.filter { sec(it) >= fn && sec(it) < lastMove + 15.0 && it.state == State.MEASURING }
                if (early.isNotEmpty()) bad += "$label: 움직임 뒤 15초 안에 숫자 ${early.size}번(${sec(early.first())}초)"
                val again = now.filter { sec(it) >= lastMove + 15.0 && it.state == State.MEASURING }.take(10)
                if (again.isEmpty()) bad += "$label: 다시 재지 못함"
                else if (again.any { abs(it.bpm!! - 45f) > 3f }) bad += "$label: 다시 잰 숫자 ${again.map { it.bpm }}"
            }
        }
        assertTrue(bad.joinToString("\n"), bad.isEmpty())
    }
}

/** 시험 값(IFC-07 `breath_tune`)이 실제로 판정에 들어가는지, 움직임 까닭·지난 시간(SSE `move_cause`·`moved_ago_ms`) */
class BreathTuneEffectTest {
    private val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    private fun est(json: String?) = BreathEstimator(BreathTune.config(json?.let { BreathTune.parse(JSONObject(it)) }, roi))
    private fun firstMeasuring(rs: List<BreathEstimator.Result>) = rs.first { it.state == State.MEASURING }.let { rs.sec(it) }

    /** 기본값을 모두 적어 넣어도 기본 설정과 판정이 하나하나 같다 */
    @Test fun explicitDefaultsGiveSameResults() {
        val all = JSONObject().apply { for (k in BreathTune.KEYS) put(k.name, if (k.bool) k.default != 0.0 else k.default) }.toString()
        for (sc in listOf<() -> Scene>({ Scene(wave(0.75, 0.8), noise = 4.0, noiseCorr = true) }, { Scene(null, noise = 6.0, noiseCorr = true, seed = 41) },
            { Scene(wave(0.75, 0.8), bodyShift = { t -> ((t - 20) / 1.0).coerceIn(0.0, 1.0) * 25 }) })) {
            val a = sc().run(45.0, BreathEstimator(BreathEstimator.Config(roi = roi)), 10.0).map { "${it.tsNs} ${it.state} ${it.reason} ${it.bpm}" }
            val b = sc().run(45.0, est(all), 10.0).map { "${it.tsNs} ${it.state} ${it.reason} ${it.bpm}" }
            assertEquals(a, b)
        }
    }

    @Test fun windowAndConfirmChangeWhenNumbersStart() {
        val sc = { Scene(wave(0.75, 0.8), noise = 3.0) }
        val base = firstMeasuring(sc().run(40.0, est(null)))
        val short = firstMeasuring(sc().run(40.0, est("""{"window_min_s":10}""")))
        val once = firstMeasuring(sc().run(40.0, est("""{"confirm":1}""")))
        assertTrue("기본 $base 짧은 구간 $short", short <= base - 4.5)
        assertTrue("기본 $base 확인 한 번 $once", once <= base - 1.5)
        // 숫자는 그대로 맞다
        for (j in listOf("""{"window_min_s":10}""", """{"confirm":1}""", """{"window_max_s":30}"""))
            assertTrue(j, sc().run(50.0, est(j)).filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 45) <= 2 })
    }

    @Test fun pointsAndMoveShareReachMotionCheck() {
        val sc = Scene(wave(0.75, 0.8), noise = 3.0)
        val e = est("""{"points":100,"move_share":0.15}""")
        sc.run(5.0, e)
        val m = e.lastMotion!!
        assertTrue("점 ${m.points}", m.points in 12..100)
        assertEquals(maxOf(3, Math.round(m.points * 0.15).toInt()), m.limit)
        val d = est(null); Scene(wave(0.75, 0.8), noise = 3.0).run(5.0, d)
        assertTrue(d.lastMotion!!.points > 100)
    }

    @Test fun bandLimitsWhatCountsAsBreath() {
        // 분당 45회 숨은 찾는 범위를 12~40으로 좁히면 숫자를 내지 않는다
        val rs = Scene(wave(0.75, 0.8), noise = 3.0).run(40.0, est("""{"bpm_max":40}"""))
        assertTrue(describe(rs), rs.none { it.state == State.MEASURING })
        // 분당 100회 숨은 기본(90까지)에서는 재지 않고, 120까지 넓히면 잰다
        val fast = { Scene(wave(100 / 60.0, 0.6), noise = 2.0) }
        assertTrue(fast().run(40.0, est(null)).none { it.state == State.MEASURING && abs(it.bpm!! - 100) <= 3 })
        val wide = fast().run(40.0, est("""{"bpm_max":120}"""))
        assertTrue(describe(wide), wide.any { it.state == State.MEASURING && abs(it.bpm!! - 100) <= 3 })
    }

    @Test fun calmWaitIsNotMovement() {
        // 뒤척임 0.5초. 실제로 움직인 단계에서만 까닭이 있고, 그친 뒤 calm_s 동안의 MOVING은 까닭이 없다
        for (calm in listOf(2.0, 4.0)) {
            val e = est("""{"calm_s":$calm}""")
            val sc = Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = { t -> ((t - 25) / 0.5).coerceIn(0.0, 1.0) * 20 })
            var lastCause = Double.NaN; var lastMoving = Double.NaN
            for (i in 0 until 40 * 30) {
                val t = i / 30.0
                val r = e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
                if (e.stepMoveCause != null) { assertEquals(State.MOVING, r.state); assertEquals("moved", e.stepMoveCause); lastCause = t }
                if (r.state == State.MOVING) lastMoving = t
            }
            assertTrue("까닭 $lastCause", lastCause in 25.0..25.8)
            assertEquals("calm $calm: 마지막 MOVING $lastMoving 마지막 움직임 $lastCause", calm, lastMoving - lastCause, 0.25)
        }
    }

    @Test fun wholeCameraShakeIsCommonNotMoved() {
        val e = BreathEstimator(BreathEstimator.Config(roi = roi))
        val sc = Scene(wave(0.75, 0.8), noise = 3.0, cameraX = { t -> if (t in 20.0..20.2) (t - 20) / 0.2 * 15 else if (t > 20.2) 15.0 else 0.0 })
        val causes = HashSet<String>()
        for (i in 0 until 25 * 30) {
            val t = i / 30.0
            e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong())
            e.stepMoveCause?.let { causes += it }
        }
        assertTrue("$causes", "common" in causes)
        assertFalse("$causes", "moved" in causes)
    }

    /** 영역·줌·렌즈·시험 값을 바꿔 다시 재면 MEASURING을 잇지 않고 다른 상태가 먼저 나가고, Gate가 그 상태를 보낸다(RPi가 앞 숫자를 "지난 값"으로 둠) */
    @Test fun restartSendsNonMeasuringFirst() {
        val sc = Scene(wave(0.75, 0.8), noise = 3.0)
        val e = est(null)
        val gate = BreathReport.Gate()
        val sent = ArrayList<String>()
        var restarted = false
        for (i in 0 until 60 * 30) {
            val t = i / 30.0
            // 30초에 다시 재기(BreathWorker는 줌·렌즈 등에서 reset, 영역·시험 값에서 새 추정기)
            if (!restarted && t >= 30.0) { e.reset(); restarted = true; sent += "|" }
            val r = e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
            val st = BreathReport.state(r).first.name
            if (gate.shouldSend((t * 1000).toLong(), st)) sent += st
        }
        val k = sent.indexOf("|")
        assertEquals("MEASURING", sent[k - 1])
        assertTrue(sent.toString(), sent[k + 1] != "MEASURING")
        assertTrue(sent.toString(), "MEASURING" in sent.drop(k + 1))
    }

    /** move_px를 4로 올려도 공통 흔들림 문턱(4.5px)은 그대로라 0.1초에 5~12px 통째 흔들림은 common */
    @Test fun commonShakeIgnoresMovePx() {
        for (step in listOf(5.0, 8.0, 12.0)) {
            val e = est("""{"move_px":4}""")
            assertEquals(4f, BreathTune.config(BreathTune.parse(JSONObject("""{"move_px":4}""")), roi).movePx, 0f)
            // 20초부터 0.1초에 step px씩 0.3초 동안 화면 전체가 옮겨 감
            val sc = Scene(wave(0.75, 0.8), noise = 3.0, cameraX = { t -> ((t - 20) / 0.1).coerceIn(0.0, 3.0) * step })
            val causes = HashSet<String>()
            for (i in 0 until 25 * 30) {
                val t = i / 30.0
                e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong())
                e.stepMoveCause?.let { causes += it }
            }
            assertTrue("$step px: $causes", "common" in causes)
        }
    }

    @Test fun reportCarriesTunedAndMove() {
        val r = BreathEstimator.Result(5_000_000_000L, State.MOVING, reason = "moving")
        val j = BreathReport.json(r, 5000, { it / 1_000_000 }, 320, 240, tuned = true, moveCause = "common", movedAgoMs = 1200)
        assertEquals(true, j.getBoolean("tuned"))
        assertEquals("common", j.getString("move_cause"))
        assertEquals(1200L, j.getLong("moved_ago_ms"))
        val n = BreathReport.json(r, 5000, { it / 1_000_000 }, 320, 240)
        assertEquals(false, n.getBoolean("tuned"))
        assertEquals(JSONObject.NULL, n.get("move_cause"))
        assertEquals(JSONObject.NULL, n.get("moved_ago_ms"))
        // MOVING이 아니면 까닭은 보내지 않고, 지난 시간은 보낸다
        val w = BreathReport.json(BreathEstimator.Result(5_000_000_000L, State.WARMUP, reason = "collecting"), 5000, { it / 1_000_000 }, 320, 240,
            moveCause = "moved", movedAgoMs = 3000)
        assertEquals(JSONObject.NULL, w.get("move_cause"))
        assertEquals(3000L, w.getLong("moved_ago_ms"))
    }
}

/**
 * 이어 재기(IFC-07 `breath_tune.join`). 숫자를 내던 중 짧게 움직였다 제자리로 돌아오면 앞 표본에 잇는다.
 * 오래 움직임·통째 흔들림·제자리로 돌아오지 않음·되풀이되는 움직임은 잇지 않고, 숨이 멈췄으면 이어도 숫자를 내지 않는다
 */
class BreathJoinTest {
    private val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    private class Run(val rs: List<BreathEstimator.Result>, val joins: List<Pair<Double, String>>) {
        fun sec(r: BreathEstimator.Result) = (r.tsNs - 1_000_000_000L) / 1e9
        fun firstMeasuringAfter(t: Double) = rs.firstOrNull { it.state == State.MEASURING && sec(it) > t }?.let(::sec)
    }
    private fun run(sc: Scene, seconds: Double, join: Boolean, fps: Double = 30.0): Run {
        val e = BreathEstimator(BreathTune.config(if (join) mapOf("join" to 1.0) else null, roi))
        val rs = ArrayList<BreathEstimator.Result>(); val js = ArrayList<Pair<Double, String>>()
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            val r = e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
            rs += r
            e.lastJoin?.let { js += t to it }
        }
        return Run(rs, js)
    }
    /** [t0]부터 [dur]초 동안 몸이 [amp]px 옮겨 갔다 제자리로 돌아옴 */
    private fun pat(t0: Double, amp: Double, dur: Double = 0.6) = { t: Double -> if (t in t0..t0 + dur) amp * sin(PI * (t - t0) / dur) else 0.0 }
    private fun breath() = wave(0.75, 0.8)

    @Test fun shortReturnJoinsAndRecoversSooner() {
        for (fps in listOf(30.0, 10.0)) {
            val sc = { Scene(breath(), noise = 3.0, bodyShift = pat(30.0, 8.0)) }
            val on = run(sc(), 55.0, join = true, fps = fps)
            assertTrue("$fps ${on.joins}", on.joins.any { it.second == "joined" })
            val back = on.firstMeasuringAfter(30.7)!!
            // 움직임 0.6초 + 잠잠 2초 + 이은 뒤 4초 + 확인 → 약 7~9초
            assertTrue("$fps 다시 숫자 $back", back <= 30.6 + 9.5)
            // 움직인 동안은 MOVING, 이은 뒤 숫자 전에 MEASURING이 아닌 상태가 먼저 나간다
            assertTrue(on.rs.any { on.sec(it) in 30.0..31.0 && it.state == State.MOVING })
            assertTrue(on.rs.filter { on.sec(it) > 30.0 && on.sec(it) < back }.none { it.state == State.MEASURING })
            assertTrue(describe(on.rs), on.rs.filter { it.state == State.MEASURING && on.sec(it) > 30.0 }.all { abs(it.bpm!! - 45) <= 2 })
            // 끄면 전처럼 15초를 새로 모은다
            val off = run(sc(), 55.0, join = false, fps = fps)
            assertTrue(off.joins.isEmpty())
            assertTrue("$fps 끔 ${off.firstMeasuringAfter(30.7)}", off.firstMeasuringAfter(30.7)!! >= 30.6 + 15)
        }
    }

    @Test fun movedAwayDoesNotJoin() {
        // 몸이 20px 옮겨 가 머묾: 제자리가 아니라 잇지 않는다
        val r = run(Scene(breath(), noise = 3.0, bodyShift = { t -> ((t - 30) / 0.5).coerceIn(0.0, 1.0) * 20 }), 55.0, join = true)
        assertTrue("${r.joins}", r.joins.isNotEmpty() && r.joins.none { it.second == "joined" })
        assertTrue("${r.firstMeasuringAfter(30.5)}", (r.firstMeasuringAfter(30.5) ?: 99.0) >= 30.5 + 15)
    }

    @Test fun rollOverDoesNotJoin() {
        // 뒤척여 몸이 25px 옮겨 가 머묾(영역 없음: 가만히 있는 침구 점이 대부분). 움직인 점이 제자리가 아니므로 잇지 않는다
        val shift = { t: Double -> ((t - 24) / 1.0).coerceIn(0.0, 1.0) * 25 }
        for (r in listOf<FloatArray?>(null, roi)) {
            val e = BreathEstimator(BreathEstimator.Config(roi = r, join = true))
            val rs = Scene(wave(0.7, 0.8), bodyShift = shift).run(52.0, e)
            assertTrue(rs.any { it.state == State.MEASURING && rs.sec(it) < 24 })
            assertTrue(describe(rs), rs.none { it.state == State.MEASURING && rs.sec(it) in 24.6..39.0 })
            assertEquals(State.MEASURING, rs.last().state)
        }
    }

    @Test fun longMotionDoesNotJoin() {
        val r = run(Scene(breath(), noise = 3.0, bodyShift = { t -> if (t in 30.0..35.0) 6 * sin(2 * PI * 1.0 * (t - 30)) else 0.0 }), 60.0, join = true)
        assertTrue("${r.joins}", r.joins.any { it.second == "long" })
        assertTrue(r.joins.none { it.second == "joined" })
        assertTrue("${r.firstMeasuringAfter(35.0)}", (r.firstMeasuringAfter(35.0) ?: 99.0) >= 35.0 + 15)
    }

    @Test fun wholeCameraShakeDoesNotJoin() {
        val r = run(Scene(breath(), noise = 3.0, cameraX = { t -> if (t in 30.0..30.4) 15 * sin(PI * (t - 30) / 0.4) else 0.0 }), 55.0, join = true)
        assertTrue("${r.joins}", r.joins.isNotEmpty() && r.joins.none { it.second == "joined" })
        assertTrue(r.joins.any { it.second == "common" })
    }

    @Test fun repeatedMotionJoinsOnlyOnce() {
        // 토닥임처럼 되풀이: 구간 안에 빈 구간은 하나만
        val r = run(Scene(breath(), noise = 3.0, bodyShift = { t -> pat(30.0, 8.0)(t) + pat(40.0, 8.0)(t) }), 60.0, join = true)
        assertEquals("${r.joins}", "joined", r.joins.first().second)
        assertTrue("${r.joins}", r.joins.any { it.second == "repeat" })
        assertTrue("${r.firstMeasuringAfter(40.6)}", (r.firstMeasuringAfter(40.6) ?: 99.0) >= 40.6 + 15)
    }

    @Test fun breathStoppedAfterShortMotionGivesNoNumber() {
        // 짧게 움직인 뒤 숨이 멈춤(아이를 안아 올린 것 등): 이어도 앞 숨으로 숫자를 내지 않는다
        val stopped = { t: Double -> if (t < 30.0) 0.8 * sin(2 * PI * 0.75 * t) else 0.0 }
        val r = run(Scene(stopped, noise = 3.0, bodyShift = pat(30.0, 8.0)), 55.0, join = true)
        assertTrue("${r.joins}", r.joins.isNotEmpty())
        // 움직임을 잡은 뒤부터 본다(움직임이 막 시작된 첫 0.1초는 아직 앞 숫자다)
        val moved = r.rs.first { r.sec(it) >= 30.0 && it.state == State.MOVING }.let { r.sec(it) }
        assertTrue("움직임 $moved", moved <= 30.3)
        val after = r.rs.filter { r.sec(it) > moved && it.state == State.MEASURING }
        assertTrue("멈춘 뒤 숫자 ${after.map { r.sec(it) }} 이음 ${r.joins} ${describe(r.rs.filter { r.sec(it) > 30.0 })}", after.isEmpty())
    }

    @Test fun joinsWhileCollecting() {
        // 모으는 중(8초째) 짧은 움직임: 앞 8초를 살려, 빈 구간을 뺀 실제 표본이 15초가 되면 판정한다
        val sc = { Scene(breath(), noise = 3.0, bodyShift = pat(8.0, 8.0)) }
        val on = run(sc(), 45.0, join = true)
        assertTrue("${on.joins}", on.joins.any { it.second == "joined" })
        val first = on.firstMeasuringAfter(8.7)!!
        // 움직임 0.6 + 잠잠 2초 + 빈 구간을 뺀 나머지 모으기 약 7초 + 확인
        assertTrue("첫 숫자 $first", first <= 8.6 + 2 + 7.5 + 3.5)
        // 실제 표본이 15초가 되기 전에는 판정하지 않는다(빈 구간은 모은 시간에 넣지 않음)
        assertTrue("첫 숫자 $first", first >= 8.6 + 2 + (15 - 8) - 0.5)
        assertTrue(describe(on.rs), on.rs.filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 45) <= 2 })
        val off = run(sc(), 45.0, join = false)
        assertTrue("끔 ${off.firstMeasuringAfter(8.7)}", off.firstMeasuringAfter(8.7)!! >= 8.6 + 2 + 15)
    }

    @Test fun shortStartDoesNotJoin() {
        // 앞부분이 5초보다 짧으면 잇지 않고 새로 모은다
        val r = run(Scene(breath(), noise = 3.0, bodyShift = pat(3.0, 8.0)), 30.0, join = true)
        assertTrue("${r.joins}", r.joins.isNotEmpty() && r.joins.all { it.second == "short_pre" })
    }
}

/**
 * 이어 재기를 켠 빈 장면(IFC-07 `breath_tune.join`). 짧은 움직임이 끼어든 빈 침대에서 숫자가 한 번도 나오지 않아야 한다.
 * 움직임: 한 번, 12초마다, 4초마다(숨과 비슷한 간격), 1.5초마다, 이불이 몇 초 동안 천천히 자리 잡음, 느린 흔들림 + 12초마다.
 * 크기 3·8px × 잡음 두 가지 × 씨앗 두 개 × 영역 세 가지, 60초, 10·30fps
 */
private object JoinSafety {
    const val PARTS = 4
    private fun pat(t0: Double, amp: Double, dur: Double = 0.6) = { t: Double -> if (t in t0..t0 + dur) amp * sin(PI * (t - t0) / dur) else 0.0 }
    private fun every(first: Double, gap: Double, amp: Double): (Double) -> Double = { t -> if (t < first) 0.0 else pat(first + Math.floor((t - first) / gap) * gap, amp)(t) }
    /** 움직인 뒤 [amp]/2px 어긋났다가 [tau]초에 걸쳐 제자리로 */
    private fun settle(gap: Double, amp: Double, tau: Double): (Double) -> Double = { t ->
        val k = Math.floor((t - 10) / gap); val t0 = 10 + k * gap
        if (t < 10) 0.0 else pat(t0, amp)(t) + if (t > t0 + 0.6) amp / 2 * exp(-(t - t0 - 0.6) / tau) else 0.0
    }
    private val rois = listOf<FloatArray?>(null, floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f), floatArrayOf(0f, 0f, 1f, 1f))

    fun cases(): List<SafetyCase> = buildList {
        var k = 0
        for (amp in listOf(3.0, 8.0)) for (nz in 0 until 2) for (seed in 0L until 2L) {
            val moves = listOf<Pair<String, (Double) -> Double>>(
                "한 번" to pat(20.0, amp), "12초마다" to every(10.0, 12.0, amp), "4초마다" to every(10.0, 4.0, amp),
                "1.5초마다" to every(10.0, 1.5, amp), "자리 잡음" to settle(15.0, amp, 3.0), "자리 잡음 느림" to settle(20.0, amp, 6.0))
            for ((name, mv) in moves) for (sway in listOf(false, true)) {
                if (sway && name != "12초마다" && name != "자리 잡음") continue
                val part = k++ % PARTS
                val make = {
                    Scene(null, noise = if (nz == 0) 3.0 else 6.0, noiseCorr = nz == 1, seed = 500L + seed, contrast = if (seed == 0L) 25f else 12f,
                        bodyShift = mv, cameraX = if (sway) { t -> 1.2 * sin(2 * PI * 0.33 * t) } else { _ -> 0.0 })
                }
                for (r in rois) add(SafetyCase("$name 크기 $amp 잡음 $nz 씨앗 $seed 흔들림 $sway 영역 ${r?.toList()}", r, 60.0, part, make))
            }
        }
    }

    fun run(part: Int, maxGaps: Int = 1) {
        val bad = ArrayList<String>()
        val groups = cases().filter { it.group == part }.groupBy { it.scene }.values
        for (fps in listOf(10.0, 30.0)) for (g in groups) {
            // 이어 재기만, 이어 재기 + 자리 잡힘 보기
            val ests = g.flatMap { c -> listOf(false, true).map { BreathEstimator(BreathEstimator.Config(roi = c.roi, join = true, joinMaxGaps = maxGaps, settle = it)) } }
            val rss = g[0].scene().runAll(g[0].seconds, ests, fps)
            for ((i, rs) in rss.withIndex()) {
                val n = rs.count { it.state == State.MEASURING }
                if (n > 0) bad += "${g[i / 2].label} settle=${i % 2 == 1} ${fps}fps: ${n}회 ${describe(rs)}"
            }
        }
        assertTrue(bad.joinToString("\n"), bad.isEmpty())
    }
}
class BreathJoinSafety0Test { @Test fun emptyBedWithShortMotionsNeverMeasures() = JoinSafety.run(0) }
class BreathJoinSafety1Test { @Test fun emptyBedWithShortMotionsNeverMeasures() = JoinSafety.run(1) }
class BreathJoinSafety2Test { @Test fun emptyBedWithShortMotionsNeverMeasures() = JoinSafety.run(2) }
class BreathJoinSafety3Test { @Test fun emptyBedWithShortMotionsNeverMeasures() = JoinSafety.run(3) }

/**
 * 실기와 비슷한 10분(합성): 숨 분당 36회·진폭 0.15px, 10~30초마다 0.5~2초 동안 0.3초짜리 움찔 1~3번(3~7px, 제자리로 돌아옴).
 * 이어 재기를 켜면 측정 중인 시간이 늘고, 숫자는 그대로 맞아야 한다
 */
class BreathJoinFieldTest {
    private fun shift(seed: Long): (Double) -> Double {
        val r = java.util.Random(seed)
        val kicks = ArrayList<Pair<Double, Double>>()
        var t = 10 + r.nextDouble() * 20
        while (t < 590) {
            val dur = 0.5 + r.nextDouble() * 1.5
            val n = 1 + r.nextInt(3)
            for (k in 0 until n) kicks += (t + dur * k / n) to (3 + r.nextDouble() * 4) * (if (r.nextBoolean()) 1 else -1)
            t += 10 + r.nextDouble() * 20
        }
        return { x -> var v = 0.0; for ((k0, a) in kicks) { if (x < k0) break; if (x <= k0 + 0.3) v += a * sin(PI * (x - k0) / 0.3) }; v }
    }

    @Test fun joinKeepsMeasuringThroughShortMotions() {
        val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
        val ests = listOf(BreathEstimator(BreathEstimator.Config(roi = roi)), BreathEstimator(BreathEstimator.Config(roi = roi, join = true)),
            BreathEstimator(BreathEstimator.Config(roi = roi, join = true, settle = true)))
        val rss = Scene(wave(0.6, 0.15), noise = 2.0, noiseCorr = true, seed = 701L, bodyShift = shift(1)).runAll(600.0, ests, 10.0)
        val share = rss.map { rs -> val a = rs.filter { it.tsNs >= 21_000_000_000L }; a.count { it.state == State.MEASURING }.toDouble() / a.size }
        assertTrue("끔 ${share[0]} 켬 ${share[1]}", share[1] >= share[0] + 0.2)
        // 자리 잡힘 보기를 더해도 나빠지지 않는다(이불이 바로 멎는 장면)
        assertTrue("이어 재기 ${share[1]} + 자리 잡힘 ${share[2]}", share[2] >= share[1] - 0.02)
        for (rs in rss) assertTrue(describe(rs), rs.filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 36) <= 3 })
    }
}

/** 자리 잡힘 보기(IFC-07 `breath_tune.settle`): 움직인 뒤 이불이 천천히 자리 잡는 것을 표본에 섞지 않는다. 바로 멎으면 늦어지지 않는다 */
class BreathSettleTest {
    private val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    private class Run(val rs: List<BreathEstimator.Result>, val joins: List<String>, val settles: List<String>) {
        fun sec(r: BreathEstimator.Result) = (r.tsNs - 1_000_000_000L) / 1e9
        fun firstMeasuringAfter(t: Double) = rs.firstOrNull { it.state == State.MEASURING && sec(it) > t }?.let(::sec)
    }
    private fun run(sc: Scene, seconds: Double, join: Boolean, settle: Boolean, fps: Double = 30.0): Run {
        val e = BreathEstimator(BreathEstimator.Config(roi = roi, join = join, settle = settle))
        val rs = ArrayList<BreathEstimator.Result>(); val js = ArrayList<String>(); val ss = ArrayList<String>()
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            val r = e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()) ?: continue
            rs += r
            e.lastJoin?.let { js += it }
            e.lastSettle?.let { ss += it }
        }
        return Run(rs, js, ss)
    }
    private fun pat(t0: Double, amp: Double, dur: Double = 0.6) = { t: Double -> if (t in t0..t0 + dur) amp * sin(PI * (t - t0) / dur) else 0.0 }
    /** [t0]에 움찔한 뒤 [res]px 어긋났다가 [tau]초에 걸쳐 제자리로 */
    private fun settling(t0: Double, amp: Double, res: Double, tau: Double) = { t: Double ->
        pat(t0, amp)(t) + if (t > t0 + 0.6) res * exp(-(t - t0 - 0.6) / tau) else 0.0
    }

    @Test fun stopsAtOnceIsNotLater() {
        // 분당 45·15·18회(느린 숨은 2초 묶음 평균에서 덜 지워진다)
        for ((hz, at) in listOf(0.75 to 30.0, 0.25 to 40.0, 0.3 to 40.0)) for (join in listOf(false, true)) {
            val sc = { Scene(wave(hz, 0.8), noise = 3.0, bodyShift = pat(at, 8.0)) }
            val off = run(sc(), at + 35, join, settle = false).firstMeasuringAfter(at + 0.7)
            val on = run(sc(), at + 35, join, settle = true).firstMeasuringAfter(at + 0.7)
            assertTrue("숨 ${hz}Hz join=$join 끔 $off 켬 $on", off != null && on != null && on <= off + 1.0)
        }
    }

    @Test fun settlingJoinsLate() {
        // 0.6초 움찔 뒤 3px 어긋났다가 τ 1.2초에 제자리: calm_s(2초)에는 아직 0.6px 넘게 어긋나 있고, 그 뒤 1~2초 안에 돌아온다
        val sc = { Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = settling(30.0, 8.0, 3.0, 1.2)) }
        val only = run(sc(), 60.0, join = true, settle = false)
        val both = run(sc(), 60.0, join = true, settle = true)
        assertTrue("${both.joins} ${both.settles}", "joined" in both.joins && "joined_late" in both.settles)
        assertTrue(both.rs.any { it.state == State.MOVING && it.reason == "settling" })
        val a = only.firstMeasuringAfter(30.7) ?: 99.0
        val b = both.firstMeasuringAfter(30.7)!!
        assertTrue("이어 재기만 $a, + 자리 잡힘 $b", b < a - 3)
        assertTrue(describe(both.rs), both.rs.filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 45) <= 2 })
    }

    @Test fun slowSettlingIsTrimmed() {
        // 실기처럼 작은 숨(0.15px). 움찔 뒤 2px 어긋났다가 τ 3초에 걸쳐 제자리: 새로 모은 앞부분을 버려 곡선을 섞지 않는다
        for (join in listOf(false, true)) {
            val sc = { Scene(wave(0.6, 0.15), noise = 2.0, noiseCorr = true, seed = 701L, bodyShift = settling(30.0, 8.0, 2.0, 3.0)) }
            val on = run(sc(), 75.0, join, settle = true)
            // 이어 재기를 켜면 제자리로 돌아오기를 기다렸다 이을 수도 있다
            assertTrue("join=$join ${on.settles}", "trimmed" in on.settles || (join && "joined_late" in on.settles))
            assertTrue(describe(on.rs), on.rs.filter { it.state == State.MEASURING }.all { abs(it.bpm!! - 36) <= 3 })
            val off = run(sc(), 75.0, join, settle = false).firstMeasuringAfter(30.7) ?: 99.0
            val b = on.firstMeasuringAfter(30.7)
            assertTrue("join=$join 끔 $off 켬 $b", b != null && b <= off + 1.0)
        }
    }

    @Test fun defaultOffDoesNothing() {
        val r = run(Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = settling(30.0, 8.0, 2.0, 3.0)), 60.0, join = false, settle = false)
        assertTrue(r.settles.isEmpty())
        assertTrue(r.rs.none { it.reason == "settling" })
    }
}

/** 추정기가 내는 까닭이 모두 진단 목록(IFC-05 `breath_diag`)에 있어야 실기 진단에 나온다. 자리 잡힘 보기를 켜고 이어 재기를 켜고 끈 채 여러 장면을 돌려 모은다 */
class BreathDiagListTest {
    @Test fun everyReasonIsListed() {
        val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
        fun pat(t0: Double, amp: Double) = { t: Double -> if (t in t0..t0 + 0.6) amp * sin(PI * (t - t0) / 0.6) else 0.0 }
        val scenes = listOf<Pair<String, () -> Scene>>(
            "짧게 앞" to { Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = pat(3.0, 8.0)) },
            "짧게 두 번" to { Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = { t -> pat(30.0, 8.0)(t) + pat(40.0, 8.0)(t) }) },
            "자리 잡음" to { Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = { t -> pat(30.0, 8.0)(t) + if (t > 30.6) 3 * exp(-(t - 30.6) / 1.2) else 0.0 }) },
            "천천히 자리 잡음" to { Scene(wave(0.6, 0.15), noise = 2.0, noiseCorr = true, seed = 701L, bodyShift = { t -> pat(30.0, 8.0)(t) + if (t > 30.6) 2 * exp(-(t - 30.6) / 3.0) else 0.0 }) },
            "뒤척임" to { Scene(wave(0.75, 0.8), bodyShift = { t -> ((t - 24) / 1.0).coerceIn(0.0, 1.0) * 25 }) },
            "오래 움직임" to { Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = { t -> if (t in 30.0..35.0) 6 * sin(2 * PI * (t - 30)) else 0.0 }) },
            "통째 흔들림" to { Scene(wave(0.75, 0.8), noise = 3.0, cameraX = { t -> if (t in 30.0..30.4) 15 * sin(PI * (t - 30) / 0.4) else 0.0 }) },
            "빈 침대" to { Scene(null, noise = 6.0, noiseCorr = true, seed = 41) },
            "어두움" to { Scene(wave(0.75, 0.8), light = { 0.1 }, noise = 3.0) })
        val joins = HashSet<String>(); val settles = HashSet<String>(); val restarts = HashSet<String>(); val causes = HashSet<String>(); val reasons = HashSet<String>()
        // 이어 재기를 끄면 자리 잡힘 보기가 앞부분을 버리는 쪽으로 간다
        for ((_, mk) in scenes) for (r in listOf<FloatArray?>(null, roi)) for (join in listOf(false, true)) {
            val e = BreathEstimator(BreathEstimator.Config(roi = r, join = join, settle = true))
            val sc = mk()
            for (i in 0 until 60 * 30) {
                val t = i / 30.0
                val res = e.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong(), externalMotion = false) ?: continue
                e.lastJoin?.let { joins += it }
                e.lastSettle?.let { settles += it }
                e.lastRestart?.let { restarts += it }
                e.lastMotion?.cause?.let { causes += it }
                res.reason?.let { reasons += it }
            }
        }
        assertTrue("$joins", BreathDiag.JOINS.containsAll(joins))
        assertTrue("$settles", BreathDiag.SETTLES.containsAll(settles))
        assertTrue("$restarts", BreathDiag.RESTARTS.containsAll(restarts))
        assertTrue("$causes", BreathDiag.CAUSES.containsAll(causes))
        assertTrue("$reasons", (BreathDiag.STEP_REASONS + BreathDiag.EVAL_REASONS).containsAll(reasons))
        // 이 장면들에서 나와야 하는 까닭(목록을 고쳤는데 장면이 그 까닭을 내지 않으면 이 시험이 잡지 못하므로)
        assertTrue("$joins", joins.containsAll(listOf("joined", "short_pre", "repeat", "long", "common", "offset")))
        assertTrue("$settles", settles.containsAll(listOf("joined_late", "trimmed")))
        assertTrue("$reasons", "settling" in reasons)
    }
}
