package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathDiag
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.BreathEstimator.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.sin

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
