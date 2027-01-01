package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathDiag
import com.homecam.cam.core.BreathReport
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.BreathEstimator.State
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.sin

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
