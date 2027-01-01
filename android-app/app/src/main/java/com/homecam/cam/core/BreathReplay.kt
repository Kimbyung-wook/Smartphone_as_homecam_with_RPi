package com.homecam.cam.core

import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

/**
 * 점 움직임 기록(`.hcbr`)을 PC에서 되풀이한다(BRR-09, BRR-10). 점 추적 뒤의 계산을 그대로 쓴다.
 * 같은 설정이면 기기 판정과 비트까지 같다. 설정이 달라 점을 새로 고르는 때가 어긋나면 근사(BRR-02)로 잇고 그 횟수를 센다
 */
object BreathReplay {
    class Header(val json: JSONObject)
    sealed class Ev {
        class Config(val json: JSONObject) : Ev()
        class Refresh(val t: Double, val nMeas: Int, val x: FloatArray, val y: FloatArray, val q: FloatArray) : Ev()
        class Step(val ts: Long, val frames: Int, val external: Boolean, val luma: Float, val tracked: Boolean,
            val ok: BooleanArray, val dx: FloatArray, val dy: FloatArray, val state: Int, val reason: String?) : Ev()
        class Reset(val why: Int, val w: Int, val h: Int) : Ev()
        class Mark(val tNs: Long, val kind: Int, val value: Int) : Ev()
        class End(val stop: Int, val steps: Int, val digest: ByteArray) : Ev()
        /** 면 평균 움직임. [d1]·[d2]는 0.1초·0.2초 간격의 dx, dy(칸 순서로 번갈아, px. 못 풀면 NaN). 건너뛴 묶음은 [skipped] */
        class Grid(val skipped: Boolean, val cols: Int, val rows: Int, val d1: FloatArray?, val d2: FloatArray?) : Ev()
    }
    class Record(val header: Header, val events: List<Ev>) {
        val end: Ev.End? get() = events.lastOrNull() as? Ev.End
    }

    class BadRecord(msg: String) : Exception(msg)

    fun read(bytes: ByteArray): Record {
        val b = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        if (bytes.size < 10 || !bytes.copyOfRange(0, 4).contentEquals(BreathRecFormat.MAGIC)) throw BadRecord("magic")
        b.position(4)
        val v = b.short.toInt()
        if (v != BreathRecFormat.VERSION) throw BadRecord("version $v")
        val hl = b.int
        val hj = JSONObject(String(bytes, b.position(), hl, Charsets.UTF_8))
        b.position(b.position() + hl)
        val reasons = HashMap<Int, String>()
        val ev = ArrayList<Ev>()
        while (b.remaining() > 0) {
            if (b.remaining() < 5) throw BadRecord("truncated")
            val type = b.get().toInt() and 0xFF
            val len = b.int
            if (len < 0 || len > b.remaining()) throw BadRecord("truncated")
            val end = b.position() + len
            when (type) {
                BreathRecFormat.CONFIG -> ev += Ev.Config(JSONObject(String(bytes, b.position(), len, Charsets.UTF_8)))
                BreathRecFormat.REFRESH -> {
                    val t = b.double; val nm = b.short.toInt() and 0xFFFF; val n = b.short.toInt() and 0xFFFF
                    val x = FloatArray(n) { b.float }; val y = FloatArray(n) { b.float }; val q = FloatArray(n) { b.float }
                    ev += Ev.Refresh(t, nm, x, y, q)
                }
                BreathRecFormat.STEP -> {
                    val ts = b.long; val fr = b.short.toInt() and 0xFFFF; val ext = b.get().toInt() != 0; val luma = b.float
                    val tracked = b.get().toInt() != 0; val n = b.short.toInt() and 0xFFFF
                    val okb = ByteArray((n + 7) / 8).also { b.get(it) }
                    val ok = BooleanArray(n) { (okb[it / 8].toInt() shr (it % 8)) and 1 == 1 }
                    val dx = FloatArray(n) { b.float }; val dy = FloatArray(n) { b.float }
                    val st = b.get().toInt() and 0xFF; val rc = b.get().toInt() and 0xFF
                    ev += Ev.Step(ts, fr, ext, luma, tracked, ok, dx, dy, st, if (rc == 0) null else reasons[rc] ?: "?$rc")
                }
                BreathRecFormat.RESET -> ev += Ev.Reset(b.get().toInt() and 0xFF, b.short.toInt() and 0xFFFF, b.short.toInt() and 0xFFFF)
                BreathRecFormat.MARK -> ev += Ev.Mark(b.long, b.get().toInt() and 0xFF, b.short.toInt())
                BreathRecFormat.END -> ev += Ev.End(b.get().toInt() and 0xFF, b.int, ByteArray(32).also { b.get(it) })
                BreathRecFormat.GRID -> {
                    val fl = b.get().toInt() and 0xFF; val cols = b.get().toInt() and 0xFF; val rows = b.get().toInt() and 0xFF
                    b.get(); b.get()
                    val cells = cols * rows
                    val skipped = fl and BreathRecFormat.GRID_SKIPPED != 0
                    fun lag() = FloatArray(2 * cells) { GridFlow.unpack(b.short).toFloat() }
                    val d1 = if (fl and BreathRecFormat.GRID_LAG1 != 0) lag() else null
                    val d2 = if (fl and BreathRecFormat.GRID_LAG2 != 0) lag() else null
                    ev += Ev.Grid(skipped, cols, rows, d1, d2)
                }
                BreathRecFormat.REASON -> { val c = b.get().toInt() and 0xFF; reasons[c] = String(bytes, b.position(), len - 1, Charsets.UTF_8) }
                else -> {}
            }
            if (b.position() > end) throw BadRecord("record $type")
            b.position(end)
        }
        return Record(Header(hj), ev)
    }

    /** 재생한 한 단계 */
    class Out(val ts: Long, val r: BreathEstimator.Result, val eval: BreathEstimator.EvalStat?, val motion: BreathEstimator.MotionStat?, val devState: Int, val devReason: String?)

    class Run(val outs: List<Out>, val digestMatch: Boolean?, val codeMatch: Int, val approx: Int, val forced: Int, val missing: Int)

    /**
     * 한 설정으로 되풀이한다. [cfgOf]는 기록의 CONFIG(JSON)를 받아 쓸 설정을 준다(`device`면 그대로)
     * @param device 기기 설정 그대로인지(지문 비교)
     */
    fun run(rec: Record, device: Boolean, cfgOf: (JSONObject) -> BreathEstimator.Config): Run = run(rec, device, 0, cfgOf)

    /** [grid]가 0이면 점, 1·2면 면 평균 움직임(0.1초·0.2초 간격)의 칸을 점처럼 넣는다 */
    fun run(rec: Record, device: Boolean, grid: Int, cfgOf: (JSONObject) -> BreathEstimator.Config): Run {
        var est: BreathEstimator? = null
        var src: RecordTracks? = null
        var gsrc: GridTracks? = null
        var lastGrid: Ev.Grid? = null
        var w = 0; var h = 0
        val pend = ArrayList<Ev.Refresh>()
        val outs = ArrayList<Out>()
        val md = MessageDigest.getInstance("SHA-256")
        var buf = ByteBuffer.allocate(8192).order(ByteOrder.LITTLE_ENDIAN)
        var same = 0
        var approx = 0; var forced = 0; var missing = 0
        fun flush() {
            src?.let { approx += it.approx; forced += it.forced; missing += it.missing }
            gsrc?.let { missing += it.missing }
        }
        for (e in rec.events) when (e) {
            is Ev.Config -> {
                flush()
                val c = cfgOf(e.json)
                if (grid == 0) {
                    val s = RecordTracks()
                    est = BreathEstimator(c).also { it.source = s }
                    src = s
                } else {
                    val g = GridTracks(grid, c.roi).also { it.size(w, h) }
                    est = BreathEstimator(c).also { it.source = g }
                    gsrc = g
                }
                pend.clear()
            }
            is Ev.Reset -> { w = e.w; h = e.h; est?.replayReset(e.w, e.h); gsrc?.size(e.w, e.h) }
            is Ev.Refresh -> pend += e
            is Ev.Grid -> lastGrid = e
            is Ev.Step -> {
                val es = est ?: throw BadRecord("step before config")
                val r: BreathEstimator.Result
                if (grid == 0) {
                    val s = src!!
                    s.begin(e, pend.lastOrNull())
                    r = es.replayStep(e.ts, e.frames, e.external, e.luma)
                    s.end()
                } else {
                    gsrc!!.next(lastGrid)
                    r = es.replayStep(e.ts, e.frames, e.external, e.luma)
                }
                lastGrid = null
                pend.clear()
                if (r.state.ordinal == e.state && r.reason == e.reason) same++
                outs += Out(e.ts, r, es.lastEval, es.lastMotion, e.state, e.reason)
                buf = BreathRecFormat.digest(md, buf, r)
            }
            else -> {}
        }
        flush()
        val end = rec.end
        val dm = if (device && end != null) md.digest().contentEquals(end.digest) && end.steps == outs.size else null
        return Run(outs, dm, same, approx, forced, missing)
    }

    /**
     * 기록에서 점을 준다. 공기계의 점 묶음(gen)마다 기준 위치와, 마지막으로 따라간 이동을 안다.
     * - 재생이 고를 때 이번 단계에 공기계도 골랐으면 그 점(정확), 아니면 지금 공기계 점의 현재 자리를 새 기준으로(근사)
     * - 공기계가 새로 골랐는데 재생은 옛 점이면 다음 단계에 강제로 다시 고른다([stale])
     */
    internal class RecordTracks : TrackSource {
        private class Gen(val id: Int, val pts: List<Feature>, val nMeas: Int) {
            var dx = FloatArray(pts.size); var dy = FloatArray(pts.size); var ok = BooleanArray(pts.size) { true }
        }
        private class Rt(val gen: Int, override val points: List<Feature>, val offX: FloatArray?, val offY: FloatArray?, val mask: BooleanArray?) : PointTrack {
            override val dx = FloatArray(points.size)
            override val dy = FloatArray(points.size)
            override val ok = BooleanArray(points.size) { mask?.get(it) ?: true }
        }
        private var gens = 0
        private var dev: Gen? = null
        private var cur: Ev.Step? = null
        private var pend: Ev.Refresh? = null
        private var pendGen: Gen? = null
        var approx = 0; var forced = 0; var missing = 0

        fun begin(s: Ev.Step, refresh: Ev.Refresh?) {
            cur = s
            pend = refresh
            pendGen = null
        }

        /** 이번 단계의 공기계 추적을 반영하고, 공기계가 새로 골랐으면 그 점으로 바꾼다 */
        fun end() {
            val s = cur!!
            val d = dev
            if (d != null && s.tracked && s.dx.size == d.pts.size) { d.dx = s.dx; d.dy = s.dy; d.ok = s.ok }
            pend?.let { dev = pendGen ?: newGen(it) }
            cur = null; pend = null; pendGen = null
        }

        private fun newGen(r: Ev.Refresh) = Gen(++gens, List(r.x.size) { Feature(r.x[it], r.y[it], r.q[it]) }, r.nMeas)

        override fun stale(tr: PointTrack): Boolean {
            val s = (tr as Rt).gen != dev?.id
            if (s) forced++
            return s
        }

        override fun pick(pyr: Pyramid?, t: Double): Pair<PointTrack, Int> {
            val p = pend
            if (p != null) {
                val g = pendGen ?: newGen(p).also { pendGen = it }
                return Rt(g.id, g.pts, null, null, null) to g.nMeas
            }
            // 공기계는 이번에 고르지 않음: 지금 점의 현재 자리를 새 기준으로(잃은 점은 되살리지 못함)
            approx++
            val d = dev ?: return Rt(-1, emptyList(), null, null, null) to 0
            val s = cur
            val useCur = s != null && s.tracked && s.dx.size == d.pts.size
            val dx = if (useCur) s!!.dx else d.dx; val dy = if (useCur) s!!.dy else d.dy; val ok = if (useCur) s!!.ok else d.ok
            val pts = List(d.pts.size) { Feature(d.pts[it].x + dx[it], d.pts[it].y + dy[it], d.pts[it].quality) }
            return Rt(d.id, pts, dx.copyOf(), dy.copyOf(), ok.copyOf()) to d.nMeas
        }

        override fun track(tr: PointTrack, pyr: Pyramid?) {
            val t = tr as Rt
            val s = cur!!
            val n = t.points.size
            if (!s.tracked || s.dx.size != n) {
                missing++
                for (i in 0 until n) t.ok[i] = false
                return
            }
            val ox = t.offX; val oy = t.offY; val m = t.mask
            for (i in 0 until n) {
                // 정확한 점이면 기록 값 그대로(0을 빼지 않음)
                t.dx[i] = if (ox == null) s.dx[i] else s.dx[i] - ox[i]
                t.dy[i] = if (oy == null) s.dy[i] else s.dy[i] - oy[i]
                t.ok[i] = s.ok[i] && (m == null || m[i])
            }
        }
    }

    /**
     * 면 평균 움직임의 칸을 점처럼 준다(PC 견주기 전용). 칸 가운데를 점 자리로, 기준을 잡은 뒤의 누적 이동을 dx, dy로 한다.
     * 측정 영역이 있으면 영역 안 칸이 측정 점, 둘레(사방으로 영역 크기만큼) 칸이 기준 점이다. 영역이 없으면 화면 전체 칸이 측정 점
     * - [lag] 1: 0.1초 간격을 더해 감. 2: 0.2초 간격을 두 단계 앞 누적에 더함(기준 바로 뒤 한 단계는 0.1초 간격, 없으면 0.2초 간격의 반)
     * - 못 푼 칸은 그 세대 동안 놓친 점으로 둔다. 건너뛴 묶음은 이동 없음으로 두고 [missing]에 센다
     */
    internal class GridTracks(private val lag: Int, private val roi: FloatArray?) : TrackSource {
        private var w = 0
        private var h = 0
        private var g: Ev.Grid? = null
        var missing = 0

        fun size(width: Int, height: Int) { w = width; h = height }
        fun next(grid: Ev.Grid?) { g = grid }

        private class Rt(override val points: List<Feature>, val cell: IntArray) : PointTrack {
            override val dx = FloatArray(points.size)
            override val dy = FloatArray(points.size)
            override val ok = BooleanArray(points.size) { true }
            val p1x = FloatArray(points.size); val p1y = FloatArray(points.size)
            var steps = 0
        }

        override fun pick(pyr: Pyramid?, t: Double): Pair<PointTrack, Int> {
            val cols = g?.cols ?: GridFlow.COLS
            val rows = g?.rows ?: GridFlow.ROWS
            val cw = w.toFloat() / cols; val ch = h.toFloat() / rows
            val meas = ArrayList<Int>(); val ring = ArrayList<Int>()
            val r = roi
            for (ci in 0 until cols * rows) {
                val x = ((ci % cols) + 0.5f) * cw / w; val y = ((ci / cols) + 0.5f) * ch / h
                if (r == null) { meas += ci; continue }
                val inX = x >= r[0] && x < r[0] + r[2]; val inY = y >= r[1] && y < r[1] + r[3]
                if (inX && inY) meas += ci
                else if (x >= r[0] - r[2] && x < r[0] + 2 * r[2] && y >= r[1] - r[3] && y < r[1] + 2 * r[3]) ring += ci
            }
            val cells = (meas + ring).toIntArray()
            val pts = cells.map { ci -> Feature(((ci % cols) + 0.5f) * cw, ((ci / cols) + 0.5f) * ch, 0f) }
            return Rt(pts, cells) to meas.size
        }

        override fun track(tr: PointTrack, pyr: Pyramid?) {
            val t = tr as Rt
            val e = g
            t.steps++
            if (e == null || e.skipped) { missing++; return }
            val d1 = e.d1; val d2 = e.d2
            for ((k, ci) in t.cell.withIndex()) {
                if (!t.ok[k]) continue
                val cx = t.dx[k]; val cy = t.dy[k]
                var nx = Float.NaN; var ny = Float.NaN
                if (lag == 1) {
                    if (d1 != null) { nx = cx + d1[2 * ci]; ny = cy + d1[2 * ci + 1] }
                } else if (t.steps == 1) {
                    if (d1 != null) { nx = d1[2 * ci]; ny = d1[2 * ci + 1] }
                    else if (d2 != null) { nx = d2[2 * ci] / 2; ny = d2[2 * ci + 1] / 2 }
                } else if (d2 != null) { nx = t.p1x[k] + d2[2 * ci]; ny = t.p1y[k] + d2[2 * ci + 1] }
                if (nx.isNaN() || ny.isNaN()) { t.ok[k] = false; continue }
                t.p1x[k] = cx; t.p1y[k] = cy
                t.dx[k] = nx; t.dy[k] = ny
            }
        }
    }
}
