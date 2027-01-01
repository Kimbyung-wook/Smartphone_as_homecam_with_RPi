package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathEstimator.State
import com.homecam.cam.core.BreathRecFormat
import com.homecam.cam.core.BreathRecorder
import com.homecam.cam.core.BreathReplay
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.GrayImage
import com.homecam.cam.core.GridFlow
import com.homecam.cam.http.CamApi
import com.homecam.cam.http.CamBackend
import com.homecam.cam.http.Request
import com.homecam.cam.http.Response
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.PI
import kotlin.math.exp
import kotlin.math.sin

/** 합성 장면으로 점 움직임 기록을 만들고 되풀이한다. 실제 기록은 쓰지 않는다 */
internal object RecSim {
    val ROI = floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f)
    fun kick(t0: Double, amp: Double) = { t: Double -> if (t in t0..t0 + 0.6) amp * sin(PI * (t - t0) / 0.6) else 0.0 }
    fun settling(t0: Double, amp: Double, res: Double, tau: Double) = { t: Double -> kick(t0, amp)(t) + if (t > t0 + 0.6) res * exp(-(t - t0 - 0.6) / tau) else 0.0 }

    class Clock { var wallMs = 1_000L; var ns = 0L }

    /** 기록 하나와 그동안의 실시간 결과(결과, 진단 열쇠) */
    class Made(val bytes: ByteArray, val live: List<String>, val rec: BreathRecorder)

    fun cfgJson(tune: Map<String, Double>?, roi: FloatArray?): JSONObject = JSONObject()
        .put("tune", tune?.let { m -> JSONObject().apply { for ((k, v) in m) put(k, v) } } ?: JSONObject.NULL)
        .put("roi", roi?.let { r -> JSONArray().apply { r.forEach { put(it.toDouble()) } } } ?: JSONObject.NULL)
        .put("points_cap", JSONObject.NULL).put("config", BreathTune.effective(tune)).put("zoom", 1.0).put("lens_id", "0")

    /**
     * [scene]을 [seconds]초 돌린다. [warmS]초 뒤에 기록을 시작하고(그 앞은 기록 없이 돎), [marks]로 직접 센 표시를 넣는다
     */
    fun make(scene: Scene, seconds: Double, tune: Map<String, Double>?, roi: FloatArray?, fps: Double = 10.0, warmS: Double = 0.0,
             limit: Int = BreathRecorder.LIMIT_BYTES, busy: () -> Boolean = { false }, afterStop: (BreathRecorder, Clock) -> Unit = { _, _ -> },
             marks: (Double, BreathRecorder) -> Unit = { _, _ -> }): Made {
        val clk = Clock()
        val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns }, header = { JSONObject().put("app_version", "T").put("version_code", 1) }, limitBytes = limit)
        rec.busy = busy
        val est = BreathEstimator(BreathTune.config(tune, roi, null))
        val live = ArrayList<String>()
        var started = false
        var i = 0
        while (i / fps < seconds) {
            val t = i / fps
            val ts = 1_000_000_000L + (t * 1e9).toLong()
            clk.ns = ts
            clk.wallMs = 1_000L + (t * 1000).toLong()
            if (!started && t >= warmS) { assertEquals(200, rec.start(600, true).status); started = true }
            if (started) marks(t, rec)
            rec.bind(est) { cfgJson(tune, roi) }
            val r = est.addFrame(scene.frame(t), Scene.W, Scene.H, Scene.W, 1, ts)
            if (r != null && rec.recording) live += key(r, est)
            i++
        }
        rec.stop()
        afterStop(rec, clk)
        val (err, snap) = rec.file()
        assertNull(err)
        val out = ByteArrayOutputStream()
        snap!!.writeTo(out)
        assertEquals(snap.length, out.size().toLong())
        return Made(out.toByteArray(), live, rec)
    }

    private fun bits(v: Float) = java.lang.Float.floatToRawIntBits(v)
    fun key(r: BreathEstimator.Result, e: BreathEstimator) = key(r, e.lastEval, e.lastMotion)
    fun key(r: BreathEstimator.Result, ev: BreathEstimator.EvalStat?, m: BreathEstimator.MotionStat?): String = buildString {
        append("${r.tsNs} ${r.state} ${r.reason} ${r.bpm?.toRawBits()} ${r.confidence.toRawBits()} ${r.warmupLeftS?.toRawBits()} ")
        append(r.region?.map(::bits)); append(r.points.map { p -> p.map(::bits) }); append(r.vectors.map { p -> p.map(::bits) })
        append(r.wave?.let { w -> "${w.endTsNs} ${w.dtMs} ${w.v.map(::bits)}" }); append(r.tracks?.let { k -> "${k.endTsNs} ${k.idx.toList()} ${k.xy.map { a -> a.map(::bits) }}" })
        append(r.watch.map { p -> p.map(::bits) })
        append(m?.let { "${it.points} ${it.tracked} ${it.moved} ${it.lost} ${bits(it.commonPx)} ${it.limit} ${it.cause} ${it.scattered}" })
        append(ev?.let { v -> "${v.reason} ${v.valid} ${v.ampPts} ${v.ratioPts} ${v.group} ${v.excluded} ${v.explained?.toRawBits()} ${v.peakRatio?.toRawBits()} ${v.autocorr?.toRawBits()} ${v.groupAmpPx?.toRawBits()} ${v.stillAmpPx?.toRawBits()} ${v.backPx?.toRawBits()} ${v.outsideShare?.toRawBits()} ${v.refAvg.toRawBits()}" })
    }

    fun replayKeys(run: BreathReplay.Run) = run.outs.map { key(it.r, it.eval, it.motion) }

    val SCENES: List<Pair<String, () -> Scene>> = listOf(
        "숨" to { Scene(wave(0.75, 0.8), noise = 3.0) },
        "뒤척임" to { Scene(wave(0.75, 0.8), noise = 3.0, bodyShift = kick(25.0, 8.0)) },
        "자리 잡힘" to { Scene(wave(0.6, 0.3), noise = 2.0, noiseCorr = true, seed = 31L, bodyShift = settling(22.0, 8.0, 2.0, 2.0)) },
        "흔들림" to { Scene(wave(0.75, 0.8), cameraX = wave(1.0, 1.5)) },
    )
    val TUNES: List<Pair<String, Map<String, Double>?>> = listOf(
        "기본" to null, "join" to mapOf("join" to 1.0), "settle" to mapOf("settle" to 1.0),
        "둘 다" to mapOf("join" to 1.0, "settle" to 1.0), "big_breath" to BreathTune.PRESETS.getValue("big_breath"),
    )
}

/** 기록을 같은 설정으로 되풀이하면 공기계의 결과와 비트까지 같다(BRR-10) */
class BreathReplayExactTest {
    @Test fun replayEqualsLive() {
        var n = 0
        for ((sn, sc) in RecSim.SCENES) for (roi in listOf<FloatArray?>(null, RecSim.ROI)) for ((tn, tune) in RecSim.TUNES) {
            val label = "$sn 영역 ${roi != null} $tn"
            val m = RecSim.make(sc(), 45.0, tune, roi)
            val rec = BreathReplay.read(m.bytes)
            val run = BreathReplay.run(rec, true) { BreathReplayReport.config(it, BreathReplayReport.Set("device", null)) }
            assertEquals(label, m.live, RecSim.replayKeys(run))
            assertEquals(label, true, run.digestMatch)
            assertEquals(label, run.outs.size, run.codeMatch)
            assertEquals(label, 0, run.approx + run.forced + run.missing)
            n++
        }
        assertEquals(40, n)
    }

    /** 이미 돌던 추정기에서 기록을 시작해도(고리를 끼우며 처음부터 다시 잼) 같다 */
    @Test fun startMidStream() {
        for (roi in listOf<FloatArray?>(null, RecSim.ROI)) {
            val m = RecSim.make(RecSim.SCENES[1].second(), 60.0, mapOf("join" to 1.0), roi, warmS = 17.3)
            val run = BreathReplay.run(BreathReplay.read(m.bytes), true) { BreathReplayReport.config(it, BreathReplayReport.Set("device", null)) }
            assertEquals(m.live, RecSim.replayKeys(run))
            assertEquals(true, run.digestMatch)
            assertTrue(run.outs.any { it.r.state == State.MEASURING })
        }
    }

    /** 30fps(묶음당 3장)도 같다 */
    @Test fun thirtyFps() {
        val m = RecSim.make(RecSim.SCENES[2].second(), 40.0, mapOf("settle" to 1.0), RecSim.ROI, fps = 30.0)
        val run = BreathReplay.run(BreathReplay.read(m.bytes), true) { BreathReplayReport.config(it, BreathReplayReport.Set("device", null)) }
        assertEquals(m.live, RecSim.replayKeys(run))
        assertEquals(true, run.digestMatch)
    }
}

/** 다른 설정으로 되풀이: 점을 새로 고르는 때가 같으면 그 설정으로 공기계에서 잰 것과 같고, 어긋나면 근사·강제를 센다(BRR-02) */
class BreathReplayOtherTest {
    @Test fun otherConfigs() {
        var exactChecked = 0
        var divergent = 0
        for ((sn, sc) in RecSim.SCENES) for (roi in listOf<FloatArray?>(null, RecSim.ROI)) {
            val m = RecSim.make(sc(), 45.0, null, roi)
            val rec = BreathReplay.read(m.bytes)
            for ((tn, tune) in RecSim.TUNES.drop(1) + listOf("move_px 2" to mapOf("move_px" to 2.0), "min_amp 0.05" to mapOf("min_amp_px" to 0.05))) {
                val label = "$sn 영역 ${roi != null} → $tn"
                val set = BreathReplayReport.Set(tn, tune)
                val run = BreathReplay.run(rec, false) { BreathReplayReport.config(it, set) }
                assertEquals(label, rec.events.count { it is BreathReplay.Ev.Step }, run.outs.size)
                assertNull(label, run.digestMatch)
                if (run.approx + run.forced + run.missing == 0) {
                    // 어긋남이 없으면 그 설정으로 공기계에서 잰 것과 비트까지 같아야 한다
                    val live = RecSim.make(sc(), 45.0, tune, roi).live
                    assertEquals(label, live, RecSim.replayKeys(run))
                    exactChecked++
                } else divergent++
            }
        }
        assertTrue("어긋남 없는 경우를 비교해야 한다($exactChecked)", exactChecked >= 10)
        println("다른 설정 재생: 정확 $exactChecked, 근사·강제 $divergent")
    }

    /** 근사로 이어도 끝까지 돌고, 빈 장면(숨 없음)에서는 숫자를 내지 않는다 */
    @Test fun emptySceneStaysQuiet() {
        val m = RecSim.make(Scene(null, noise = 3.0, bodyShift = RecSim.kick(20.0, 8.0)), 45.0, null, null)
        val rec = BreathReplay.read(m.bytes)
        for (s in BreathReplayReport.parseSets("device,big_breath,{\"move_px\":2.5},{\"join\":1,\"settle\":1},grid1,grid2")) {
            val run = BreathReplay.run(rec, s.device, s.grid) { BreathReplayReport.config(it, s) }
            assertEquals(s.name, 0, run.outs.count { it.r.state == State.MEASURING })
        }
    }
}

/** 기록 파일 형식과 기록기의 규칙(BRR-03~06) */
class BreathRecordTest {
    private fun sized(bytes: ByteArray): Map<Int, Int> {
        // 머리 뒤 레코드를 직접 세어 파일에 다른 바이트가 없는지 본다
        val b = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        b.position(6)
        val hl = b.int
        b.position(10 + hl)
        val count = HashMap<Int, Int>()
        while (b.remaining() > 0) {
            val type = b.get().toInt()
            val len = b.int
            when (type) {
                BreathRecFormat.STEP -> {
                    val p = b.position()
                    val n = b.getShort(p + 16).toInt() and 0xFFFF
                    assertEquals(20 + (n + 7) / 8 + 8 * n, len)
                }
                BreathRecFormat.REFRESH -> { val n = b.getShort(b.position() + 10).toInt() and 0xFFFF; assertEquals(12 + 12 * n, len) }
                BreathRecFormat.RESET -> assertEquals(5, len)
                BreathRecFormat.MARK -> assertEquals(11, len)
                BreathRecFormat.END -> assertEquals(37, len)
                BreathRecFormat.GRID -> {
                    val fl = b.get(b.position()).toInt() and 0xFF
                    val cells = (b.get(b.position() + 1).toInt() and 0xFF) * (b.get(b.position() + 2).toInt() and 0xFF)
                    val lags = Integer.bitCount(fl and 3)
                    assertEquals(5 + 4 * cells * lags, len)
                }
                BreathRecFormat.CONFIG, BreathRecFormat.REASON -> {}
                else -> throw AssertionError("모르는 레코드 $type")
            }
            count[type] = (count[type] ?: 0) + 1
            b.position(b.position() + len)
        }
        return count
    }

    @Test fun formatAndSize() {
        val m = RecSim.make(RecSim.SCENES[1].second(), 40.0, null, RecSim.ROI)
        val c = sized(m.bytes)
        val rec = BreathReplay.read(m.bytes)
        assertEquals("homecam-breath-rec", rec.header.json.getString("format"))
        assertEquals(BreathTune.SPEC_VERSION, rec.header.json.getInt("calc_spec"))
        assertEquals(c[BreathRecFormat.STEP], rec.end!!.steps)
        assertEquals(1, c[BreathRecFormat.END])
        assertTrue((c[BreathRecFormat.REFRESH] ?: 0) >= 2)
        // 설정에는 영상·무늬가 없다: 정해진 키만
        val cfg = rec.events.filterIsInstance<BreathReplay.Ev.Config>().single().json
        assertEquals(setOf("tune", "roi", "points_cap", "config", "zoom", "lens_id"), cfg.keys().asSequence().toSet())
        // 단계당 어림: 점 (20 + 점 수 × 8) + 면 (10 + 칸 수 × 8) 남짓
        // 점 수는 다시 고를 때마다 조금씩 다르다: 위 어림은 가장 많은 때, 아래 어림은 가장 적은 때로
        val ns = rec.events.filterIsInstance<BreathReplay.Ev.Refresh>().map { it.x.size }
        val pts = ns.max()
        val ptsMin = ns.min()
        val perStep = m.bytes.size.toDouble() / rec.end!!.steps
        val grid = 10 + GridFlow.COLS * GridFlow.ROWS * 8
        assertTrue("단계당 ${perStep}바이트, 점 $pts", perStep < 20 + pts * 8.2 + 40 + grid)
        assertTrue("단계당 ${perStep}바이트, 점 $ptsMin", perStep > 20 + ptsMin * 8 + grid * 0.9)
    }

    @Test fun limitsAndLife() {
        val clk = RecSim.Clock()
        val jobs = ArrayList<Pair<Long, () -> Unit>>()
        val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns }, later = { ms, f -> jobs += (clk.wallMs + ms) to f })
        assertEquals(400, rec.start(59, true).status)
        assertEquals(400, rec.start(601, true).status)
        assertEquals(409, rec.start(null, false).status)
        assertEquals(404, rec.file().first!!.status)
        assertEquals(404, rec.delete(null).status)
        assertEquals(200, rec.start(60, true).status)
        assertEquals(409, rec.start(60, true).status)
        assertEquals(409, rec.file().first!!.status)
        // 60초 뒤 저절로 멈춤(프레임이 없어도 예약으로)
        clk.wallMs += 61_000
        jobs.filter { it.first <= clk.wallMs }.forEach { it.second() }
        val st = JSONObject(rec.status().body)
        assertEquals("ready", st.getString("state"))
        assertEquals("max", st.getString("stop_reason"))
        val id = st.getString("id")
        // 내려받아도 지우지 않는다. id가 다르면 409
        assertNotNull(rec.file().second)
        assertEquals("ready", JSONObject(rec.status().body).getString("state"))
        assertEquals(409, rec.delete("other").status)
        assertEquals(200, rec.delete(id).status)
        assertEquals("idle", JSONObject(rec.status().body).getString("state"))
        // 30분 만료. 만료 전에 만든 내려받기는 끝까지 보낸다
        assertEquals(200, rec.start(60, true).status)
        assertEquals(200, rec.stop().status)
        val snap = rec.file().second!!
        clk.wallMs += BreathRecorder.KEEP_MS + 1
        assertEquals("idle", JSONObject(rec.status().body).getString("state"))
        val out = ByteArrayOutputStream(); snap.writeTo(out)
        assertEquals(snap.length, out.size().toLong())
        BreathReplay.read(out.toByteArray())
    }

    @Test fun fullStops() {
        val m = RecSim.make(RecSim.SCENES[0].second(), 40.0, null, RecSim.ROI, limit = 300 * 1024)
        val st = JSONObject(m.rec.status().body)
        assertEquals("full", st.getString("stop_reason"))
        assertTrue(m.bytes.size <= 300 * 1024)
        BreathReplay.read(m.bytes)
    }

    @Test fun marks() {
        val clk = RecSim.Clock()
        val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns })
        assertEquals(409, rec.mark("count_start", null).status)
        rec.start(600, true)
        assertEquals(400, rec.mark("nope", null).status)
        assertEquals(400, rec.mark("count", 301).status)
        assertEquals(400, rec.mark("count", 1.5).status)
        assertEquals(409, rec.mark("count_end", null).status)
        assertEquals(409, rec.mark("count", 20).status)
        assertEquals(200, rec.mark("count_start", null).status)
        assertEquals(200, rec.mark("count_start", null).status) // 앞 구간은 취소로 닫힘
        assertEquals(200, rec.mark("count_cancel", null).status)
        assertEquals(409, rec.mark("count", 20).status) // 취소한 구간에는 붙지 않음
        assertEquals(200, rec.mark("count_start", null).status)
        assertEquals(200, rec.mark("count_end", null).status)
        rec.stop()
        // 멈춘 뒤에도 횟수는 받는다. count_start는 받지 않는다
        assertEquals(200, rec.mark("count", 21).status)
        assertEquals(409, rec.mark("count", 22).status)
        assertEquals(409, rec.mark("count_start", null).status)
        val st = rec.status().body
        assertFalse("상태에 센 횟수를 넣지 않는다", st.contains("21"))
        assertEquals(listOf("count_start", "count_cancel", "count_start", "count_cancel", "count_start", "count_end", "count"),
            JSONObject(st).getJSONArray("marks").let { a -> List(a.length()) { a.getJSONObject(it).getString("kind") } })
    }

    @Test fun offDoesNothing() {
        val rec = BreathRecorder()
        val est = BreathEstimator()
        rec.bind(est) { JSONObject() }
        val sc = Scene(wave(0.75, 0.8), noise = 3.0)
        for (i in 0 until 50) est.addFrame(sc.frame(i / 10.0), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + i * 100_000_000L)
        assertEquals("idle", JSONObject(rec.status().body).getString("state"))
        assertEquals(0, JSONObject(rec.status().body).getInt("bytes"))
    }
}

/** 재생 표의 범위(BRR-09): 기본 출력에 호흡수·센 값·비율이 없고, 코드가 다름과 재현 안 됨을 가른다 */
class BreathReplayReportTest {
    private fun marked(): RecSim.Made = RecSim.make(RecSim.SCENES[0].second(), 110.0, null, RecSim.ROI) { t, rec ->
        // 센 구간: 20~80초에 173회(쓰임), 85~95초 취소, 96~105초는 횟수 없음
        fun at(x: Double) = Math.abs(t - x) < 0.05
        if (at(20.0)) rec.mark("count_start", null)
        if (at(80.0)) { rec.mark("count_end", null); rec.mark("count", 173) }
        if (at(85.0)) rec.mark("count_start", null)
        if (at(95.0)) rec.mark("count_cancel", null)
        if (at(96.0)) rec.mark("count_start", null)
        if (at(105.0)) rec.mark("count_end", null)
    }

    @Test fun scopeOfOutput() {
        val m = marked()
        val rec = BreathReplay.read(m.bytes)
        val ws = BreathReplayReport.windows(rec)
        assertEquals(1, ws.size)
        assertEquals(173, ws[0].n)
        val sets = BreathReplayReport.parseSets("device,big_breath")
        val code = BreathReplayReport.Code("T", BreathTune.SPEC_VERSION, false)
        val text = BreathReplayReport.build(rec, sets, code, raw = false)
        val run = BreathReplay.run(rec, true) { BreathReplayReport.config(it, sets[0]) }
        val bpm = run.outs.filter { it.ts in ws[0].t0..ws[0].t1 }.mapNotNull { it.r.bpm }.sorted()
        assertTrue("숫자가 나와야 범위를 시험할 수 있다", bpm.isNotEmpty())
        val med = bpm[bpm.size / 2]
        val rate = 173 * 60.0 / ((ws[0].t1 - ws[0].t0) / 1e9)
        val forbidden = listOf("%.1f".format(med), "%.2f".format(med), "%.0f".format(rate), "%.1f".format(rate), "173")
        for (f in forbidden) assertFalse("기본 출력에 '$f'가 있다\n$text", Regex("(?<![0-9.])" + Regex.escape(f) + "(?![0-9])").containsMatchIn(text))
        assertFalse(text.contains("Hz") || text.contains("주기") || text.contains("비율(재생"))
        assertTrue(text.contains("차이 "))
        assertTrue(text.contains("재현됨"))
        val rawText = BreathReplayReport.build(rec, sets, code, raw = true)
        assertTrue(rawText.contains("%.1f".format(med)))
    }

    /** 점 방식(기기 그대로, 시험 값 바꿈)과 면 평균 방식을 한 표에 나란히 낸다 */
    @Test fun sideBySide() {
        val roi = floatArrayOf(120f / Scene.W, 90f / Scene.H, 80f / Scene.W, 60f / Scene.H)
        val m = RecSim.make(Scene(wave(0.6, 0.5), noise = 3.0, profile = 1, chestScale = 2.2f), 45.0, null, roi)
        val rec = BreathReplay.read(m.bytes)
        val sets = BreathReplayReport.parseSets("device,big_breath,grid1,grid2")
        val text = BreathReplayReport.build(rec, sets, BreathReplayReport.Code("T", BreathTune.SPEC_VERSION, false), raw = false)
        for (n in listOf("[device]", "[big_breath]", "[grid1]", "[grid2]")) assertTrue(n, text.contains(n))
        assertTrue(text.contains("면 평균: 없는 묶음"))
        assertTrue(text.contains("재현됨"))
        assertFalse(sets[1].device || sets[2].device)
    }

    @Test fun codeVersusBroken() {
        val m = RecSim.make(RecSim.SCENES[1].second(), 40.0, null, null)
        val rec = BreathReplay.read(m.bytes)
        val dev = listOf(BreathReplayReport.Set("device", null))
        assertTrue(BreathReplayReport.build(rec, dev, BreathReplayReport.Code("T", BreathTune.SPEC_VERSION, false), false).contains("재현됨"))
        assertTrue(BreathReplayReport.build(rec, dev, BreathReplayReport.Code("U", BreathTune.SPEC_VERSION, false), false).contains("기록 당시 코드와 다름"))
        assertTrue(BreathReplayReport.build(rec, dev, BreathReplayReport.Code("T", BreathTune.SPEC_VERSION, true), false).contains("기록 당시 코드와 다름"))
        // 지문을 바꾸면(같은 판) 재현 안 됨
        val bad = m.bytes.copyOf()
        bad[bad.size - 1] = (bad[bad.size - 1] + 1).toByte()
        assertTrue(BreathReplayReport.build(BreathReplay.read(bad), dev, BreathReplayReport.Code("T", BreathTune.SPEC_VERSION, false), false).contains("재현 안 됨"))
    }

    @Test fun setsParsing() {
        val s = BreathReplayReport.parseSets("device, big_breath ,{\"move_px\":2.0,\"join\":1}")
        assertEquals(listOf("device", "big_breath", "{\"move_px\":2.0,\"join\":1}"), s.map { it.name })
        assertEquals(mapOf("move_px" to 2.0, "join" to 1.0), s[2].over)
        assertTrue(runCatching { BreathReplayReport.parseSets("{\"points\":600}") }.isFailure)
        assertTrue(runCatching { BreathReplayReport.parseSets("{\"nope\":1}") }.isFailure)
        val a = mapOf("x" to "1", "y" to "2"); val b = mapOf("x" to "1", "y" to "3")
        assertTrue(BreathReplayReport.compare(a, b).contains("y: 2 → 3"))
        assertTrue(BreathReplayReport.compare(a, a).contains("바뀐 칸 없음"))
    }
}

/** IFC-13 경로(CamApi) */
class BreathRecApiTest {
    private fun api(rec: BreathRecorder, on: Boolean = true): CamApi {
        val b = object : CamBackend by FakeBackend() {
            override val breathRecorder: BreathRecorder get() = rec
            override fun breathOn(): Boolean = on
        }
        return CamApi(b, { "tok" })
    }
    private fun req(method: String, path: String, body: String = "", query: Map<String, String> = emptyMap()) =
        Request(method, path, query, mapOf("x-cam-token" to "tok", "content-length" to body.toByteArray().size.toString()), body.toByteArray(), null)

    private fun json(r: Response) = JSONObject(String((r as Response.Bytes).body))

    @Test fun routes() {
        val clk = RecSim.Clock()
        val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns })
        val a = api(rec)
        assertEquals(409, api(BreathRecorder(), on = false).handle(req("POST", "/breath/rec/start", "{}")).status)
        assertEquals(400, a.handle(req("POST", "/breath/rec/start", """{"max_s":"x"}""")).status)
        assertEquals(400, a.handle(req("POST", "/breath/rec/start", """{"max_s":10.5}""")).status)
        assertEquals(405, a.handle(req("GET", "/breath/rec/start")).status)
        val s = a.handle(req("POST", "/breath/rec/start", ""))
        assertEquals(200, s.status)
        val id = json(s).getString("id")
        assertEquals(600, json(s).getInt("max_s"))
        assertEquals(200, a.handle(req("POST", "/breath/rec/mark", """{"kind":"count_start"}""")).status)
        assertEquals(200, a.handle(req("POST", "/breath/rec/mark", """{"kind":"count_end"}""")).status)
        assertEquals(200, a.handle(req("POST", "/breath/rec/mark", """{"kind":"count","n":17}""")).status)
        assertEquals(409, a.handle(req("GET", "/breath/rec/file")).status)
        assertEquals("recording", json(a.handle(req("GET", "/breath/rec/status"))).getString("state"))
        assertEquals(200, a.handle(req("POST", "/breath/rec/stop")).status)
        val f = a.handle(req("GET", "/breath/rec/file"))
        assertTrue(f is Response.Sized)
        f as Response.Sized
        assertEquals(id, f.headers["X-Rec-Id"])
        val out = ByteArrayOutputStream(); f.writer(out)
        assertEquals(f.length, out.size().toLong())
        assertEquals(17, BreathReplay.read(out.toByteArray()).events.filterIsInstance<BreathReplay.Ev.Mark>().single { it.kind == BreathRecFormat.MARK_COUNT }.value)
        assertEquals(409, a.handle(req("DELETE", "/breath/rec", query = mapOf("id" to "x"))).status)
        assertEquals(200, a.handle(req("DELETE", "/breath/rec", query = mapOf("id" to id))).status)
        assertEquals(404, a.handle(req("DELETE", "/breath/rec")).status)
        assertEquals(404, CamApi(FakeBackend(), { "tok" }).handle(req("GET", "/breath/rec/status")).status)
        assertEquals(401, a.handle(Request("GET", "/breath/rec/status", emptyMap(), emptyMap(), ByteArray(0), null)).status)
    }
}

/** 면 평균 움직임(기록 전용): 알려진 이동을 되찾고, 기록에 칸 값만 들어간다 */
class BreathGridTest {
    private fun tex(w: Int, h: Int, ox: Double, oy: Double) = GrayImage(w, h, FloatArray(w * h) { i ->
        val x = i % w - ox; val y = i / w - oy
        (128 + 40 * sin(x * 0.31 + 0.7 * sin(y * 0.13)) + 30 * sin(y * 0.27 + 0.5 * sin(x * 0.17)) + 15 * sin((x + y) * 0.11)).toFloat()
    })

    @Test fun recoversShift() {
        val g = GridFlow()
        assertNull(g.step(tex(640, 480, 0.0, 0.0)).d[0])
        val o1 = g.step(tex(640, 480, 0.20, -0.10))
        val o2 = g.step(tex(640, 480, 0.35, -0.25))
        val d1 = o1.d[0]!!; val d2 = o2.d[1]!!
        val cells = GridFlow.COLS * GridFlow.ROWS
        for (ci in 0 until cells) {
            assertEquals(0.20, GridFlow.unpack(d1[2 * ci]), 0.02)
            assertEquals(-0.10, GridFlow.unpack(d1[2 * ci + 1]), 0.02)
            assertEquals(0.35, GridFlow.unpack(d2[2 * ci]), 0.03)
            assertEquals(-0.25, GridFlow.unpack(d2[2 * ci + 1]), 0.03)
        }
        // 평평한 면(기울기 없음)은 풀지 않는다
        val f = GridFlow()
        f.step(GrayImage(640, 480, FloatArray(640 * 480) { 100f }))
        val o = f.step(GrayImage(640, 480, FloatArray(640 * 480) { 100f }))
        assertTrue(o.d[0]!!.all { it == GridFlow.NONE })
    }

    @Test fun recordedAndReplayed() {
        val m = RecSim.make(RecSim.SCENES[0].second(), 30.0, null, RecSim.ROI)
        val rec = BreathReplay.read(m.bytes)
        val steps = rec.events.count { it is BreathReplay.Ev.Step }
        val grids = rec.events.filterIsInstance<BreathReplay.Ev.Grid>()
        assertTrue(grids.size >= steps - 1)
        assertTrue(grids.drop(2).all { it.d1 != null && it.d2 != null && !it.skipped })
        assertEquals(grids.size, JSONObject(m.rec.status().body).getInt("grid_steps"))
        // 면 평균 재생: 숨 쉬는 장면에서 끝까지 돌고, 점 재생 결과와 지문은 그대로
        for (lag in 1..2) {
            val run = BreathReplay.run(rec, false, lag) { BreathReplayReport.config(it, BreathReplayReport.Set("grid$lag", null)) }
            assertEquals(steps, run.outs.size)
        }
        val dev = BreathReplay.run(rec, true) { BreathReplayReport.config(it, BreathReplayReport.Set("device", null)) }
        assertEquals(true, dev.digestMatch)
        assertEquals(m.live, RecSim.replayKeys(dev))
    }

    @Test fun busySkipsGridOnly() {
        val clk = RecSim.Clock()
        val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns })
        var k = 0
        rec.busy = { k++ % 3 == 0 }
        val est = BreathEstimator(BreathTune.config(null, RecSim.ROI, null))
        val sc = RecSim.SCENES[0].second()
        rec.start(600, true)
        val live = ArrayList<String>()
        for (i in 0 until 300) {
            val t = i / 10.0
            clk.ns = 1_000_000_000L + (t * 1e9).toLong(); clk.wallMs = 1_000L + (t * 1000).toLong()
            rec.bind(est) { RecSim.cfgJson(null, RecSim.ROI) }
            est.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, clk.ns)?.let { live += RecSim.key(it, est) }
        }
        rec.stop()
        val st = JSONObject(rec.status().body)
        assertTrue(st.getInt("grid_skipped") > 50)
        val out = ByteArrayOutputStream(); rec.file().second!!.writeTo(out)
        val r = BreathReplay.read(out.toByteArray())
        assertEquals(st.getInt("grid_skipped"), r.events.count { it is BreathReplay.Ev.Grid && it.skipped })
        // 건너뛰어도 점 쪽은 그대로
        val dev = BreathReplay.run(r, true) { BreathReplayReport.config(it, BreathReplayReport.Set("device", null)) }
        assertEquals(true, dev.digestMatch)
    }

    @Test fun lag1DroppedWhenBudgetTight() {
        // 상한이 작으면 0.1초 간격을 빼고 0.2초 간격만 남긴다
        val m = RecSim.make(RecSim.SCENES[0].second(), 20.0, null, RecSim.ROI, limit = 700 * 1024)
        val st = JSONObject(m.rec.status().body)
        assertEquals(1, st.getJSONArray("grid_lags").length())
        val grids = BreathReplay.read(m.bytes).events.filterIsInstance<BreathReplay.Ev.Grid>()
        assertTrue(grids.drop(2).all { it.d1 == null && it.d2 != null })
    }
}

/** PM 고침: 멈춘 뒤의 세기 끝내기, 기록 쪽 예외 */
class BreathRecordStopTest {
    @Test fun countEndAfterStop() {
        val clk = RecSim.Clock()
        val jobs = ArrayList<Pair<Long, () -> Unit>>()
        val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns }, later = { ms, f -> jobs += (clk.wallMs + ms) to f })
        rec.start(60, true)
        assertEquals(200, rec.mark("count_start", null).status)
        // 세는 도중 최대 시간으로 멈춤
        clk.wallMs += 61_000
        jobs.filter { it.first <= clk.wallMs }.forEach { it.second() }
        assertEquals("max", JSONObject(rec.status().body).getString("stop_reason"))
        assertEquals(200, rec.mark("count_end", null).status)
        assertEquals(200, rec.mark("count", 30).status)
        assertEquals(409, rec.mark("count_end", null).status)
        // 멈춤 요청으로 멈춘 뒤 취소
        rec.start(60, true)
        rec.mark("count_start", null)
        rec.stop()
        assertEquals(200, rec.mark("count_cancel", null).status)
        assertEquals(409, rec.mark("count", 3).status)
        assertEquals(409, rec.mark("count_start", null).status)
    }

    /** 멈춘 뒤 끝낸 구간은 기록 범위를 벗어나 재생 표에서 쓰지 않는다. 범위 안 구간은 쓴다 */
    @Test fun outsideWindowNotUsed() {
        val m = RecSim.make(RecSim.SCENES[0].second(), 60.0, null, RecSim.ROI, marks = { t, rec ->
            if (Math.abs(t - 10.0) < 0.05) rec.mark("count_start", null)
            if (Math.abs(t - 40.0) < 0.05) { rec.mark("count_end", null); rec.mark("count", 18) }
            if (Math.abs(t - 45.0) < 0.05) rec.mark("count_start", null)
        }, afterStop = { rec, clk ->
            clk.ns += 20_000_000_000L
            assertEquals(200, rec.mark("count_end", null).status)
            assertEquals(200, rec.mark("count", 12).status)
        })
        val rec = BreathReplay.read(m.bytes)
        assertEquals(2, BreathReplayReport.windows(rec).size)
        val (inR, out) = BreathReplayReport.windowsInRange(rec)
        assertEquals(1, inR.size)
        assertEquals(18, inR[0].n)
        assertEquals(1, out)
        val text = BreathReplayReport.build(rec, BreathReplayReport.parseSets("device"), BreathReplayReport.Code("T", BreathTune.SPEC_VERSION, false), raw = false)
        assertTrue(text, text.contains("센 구간(횟수 있는 것만): 1, 기록 범위를 벗어나 뺀 구간 1"))
        assertTrue(text.contains("센 구간 1:"))
        assertFalse(text.contains("센 구간 2:"))
    }

    private fun liveOnly(seconds: Double): List<String> {
        val est = BreathEstimator(BreathTune.config(null, RecSim.ROI, null))
        val sc = RecSim.SCENES[1].second()
        val out = ArrayList<String>()
        var i = 0
        while (i / 10.0 < seconds) {
            val t = i / 10.0
            est.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out += RecSim.key(it, est) }
            i++
        }
        return out
    }

    /** 기록 쪽 예외는 기록만 멈추고(error), 측정은 그대로 이어 간다. 메모리가 모자라면 기록도 버린다 */
    @Test fun errorStopsOnlyRecording() {
        val base = liveOnly(40.0)
        for (oom in listOf(false, true)) {
            val clk = RecSim.Clock()
            val rec = BreathRecorder(now = { clk.wallMs }, clockNs = { clk.ns })
            var k = 0
            rec.busy = { if (++k == 50) { if (oom) throw OutOfMemoryError("test") else throw IllegalStateException("test") }; false }
            val est = BreathEstimator(BreathTune.config(null, RecSim.ROI, null))
            val sc = RecSim.SCENES[1].second()
            rec.start(600, true)
            val live = ArrayList<String>()
            var i = 0
            while (i / 10.0 < 40.0) {
                val t = i / 10.0
                clk.ns = 1_000_000_000L + (t * 1e9).toLong(); clk.wallMs = 1_000L + (t * 1000).toLong()
                rec.bind(est) { RecSim.cfgJson(null, RecSim.ROI) }
                est.addFrame(sc.frame(t), Scene.W, Scene.H, Scene.W, 1, clk.ns)?.let { live += RecSim.key(it, est) }
                i++
            }
            assertEquals("oom=$oom", base, live)
            assertNull(est.tap)
            val st = JSONObject(rec.status().body)
            assertEquals("error", st.getString("stop_reason"))
            if (oom) {
                assertEquals("idle", st.getString("state"))
                assertEquals(404, rec.file().first!!.status)
            } else {
                assertEquals("ready", st.getString("state"))
                val out = ByteArrayOutputStream(); rec.file().second!!.writeTo(out)
                val r = BreathReplay.read(out.toByteArray())
                assertEquals(BreathRecFormat.STOP_ERROR, r.end!!.stop)
                assertTrue(r.events.count { it is BreathReplay.Ev.Step } in 40..60)
            }
            // 다시 시작할 수 있다
            assertEquals(200, rec.start(600, true).status)
        }
    }
}
