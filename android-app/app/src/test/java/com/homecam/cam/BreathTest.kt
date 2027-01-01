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
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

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
 * [BreathEstimator.reset] 뒤에는 새로 만든 것과 똑같이 움직여야 한다(앞 장면의 상태가 남지 않음).
 * 숨·뒤척임·흔들림이 있는 장면을 돌리다 reset하고, 같은 뒤 장면을 새 추정기와 나란히 넣어 결과와 진단을 비트까지 비교한다
 */
class BreathResetTest {
    private val roi = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    private fun kick(t0: Double, amp: Double) = { t: Double -> if (t in t0..t0 + 0.6) amp * sin(PI * (t - t0) / 0.6) else 0.0 }
    private fun bits(v: Float) = java.lang.Float.floatToRawIntBits(v)
    private fun key(r: BreathEstimator.Result, e: BreathEstimator): String = buildString {
        append("${r.tsNs} ${r.state} ${r.reason} ${r.bpm?.toRawBits()} ${r.confidence?.toRawBits()} ${r.warmupLeftS?.toRawBits()} ")
        append(r.region?.map(::bits)); append(r.points.map { p -> p.map(::bits) }); append(r.vectors.map { p -> p.map(::bits) })
        append(r.wave?.let { w -> "${w.endTsNs} ${w.dtMs} ${w.v.map(::bits)}" }); append(r.tracks?.let { k -> "${k.endTsNs} ${k.idx.toList()} ${k.xy.map { a -> a.map(::bits) }}" })
        append(r.watch.map { p -> p.map(::bits) })
        append(e.lastMotion?.let { m -> "${m.points} ${m.tracked} ${m.moved} ${m.lost} ${bits(m.commonPx)} ${m.limit} ${m.cause} ${m.scattered}" })
        append(e.lastEval?.let { v -> "${v.reason} ${v.valid} ${v.ampPts} ${v.group} ${v.explained?.toRawBits()} ${v.peakRatio?.toRawBits()} ${v.excluded}" })
        append(" ${e.lastRestart} ${e.lastJoin} ${e.lastSettle} ${e.lastTrimmedS.toRawBits()} ${e.stepMoveCause} ${e.lastScattered} ${e.lastExcluded} ${e.lastOutsideShare.toRawBits()}")
    }

    @Test fun resetActsLikeNew() {
        val before = listOf(
            Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = kick(25.0, 8.0)),
            Scene(wave(0.6, 0.3), noise = 2.0, noiseCorr = true, seed = 11L, bodyShift = { t -> if (t > 30) 4.0 * exp(-(t - 30) / 2) else 0.0 }),
            Scene(wave(0.75, 0.8), cameraX = wave(1.0, 1.5)))
        val after = Scene(wave(0.7, 0.6), noise = 3.0, seed = 21L, bodyShift = kick(20.0, 6.0))
        val fps = 30.0
        var checked = 0
        for ((bi, b) in before.withIndex()) for (r in listOf<FloatArray?>(null, roi)) for (cut in listOf(33.33, 40.0)) {
            val cfgs = listOf(BreathEstimator.Config(roi = r), BreathEstimator.Config(roi = r, join = true, settle = true),
                BreathTune.config(mapOf("move_px" to 3.0), r))
            for ((ci, cfg) in cfgs.withIndex()) {
                val used = BreathEstimator(cfg)
                var i = 0
                while (i / fps < cut) { val t = i / fps; used.addFrame(b.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong()); i++ }
                used.reset()
                val fresh = BreathEstimator(cfg)
                val start = 1_000_000_000L + (cut * 1e9).toLong()
                var measured = 0
                for (k in 0 until (50 * fps).toInt()) {
                    val t = k / fps
                    val fr = after.frame(t)
                    val ts = start + (t * 1e9).toLong() + 40_000_000L
                    val a = used.addFrame(fr, Scene.W, Scene.H, Scene.W, 1, ts)
                    val n = fresh.addFrame(fr, Scene.W, Scene.H, Scene.W, 1, ts)
                    assertEquals("장면 $bi 영역 ${r != null} reset ${cut}초 설정 $ci ${"%.1f".format(t)}초", n?.let { key(it, fresh) }, a?.let { key(it, used) })
                    if (n?.state == State.MEASURING) measured++
                }
                checked++
                if (ci == 0) assertTrue("뒤 장면에서 숫자가 나와야 비교가 된다(장면 $bi)", measured > 0)
            }
        }
        assertEquals(36, checked)
    }
}
