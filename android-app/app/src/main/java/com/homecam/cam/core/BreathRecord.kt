package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

/**
 * 점 움직임 기록 파일 형식(BRR-03, `.hcbr`). 참고용 시험 도구이며 의료기기가 아니다.
 * - 영상·사진·소리·밝기 무늬는 넣지 않는다. 점 위치와 이동, 평균 밝기 하나, 설정, 기기 상태·까닭 코드, 직접 센 표시만 넣는다
 * - 호흡수·신뢰도·파형은 넣지 않는다. 기기 결과는 전체를 합친 SHA-256 하나([END])로만 남긴다
 * - little-endian. 머리: `HCBR`, 형식 버전 u16, 길이(u32) 붙은 UTF-8 JSON. 그 뒤 레코드(종류 u8, 길이 u32, 내용)
 */
object BreathRecFormat {
    const val VERSION = 1
    val MAGIC = byteArrayOf('H'.code.toByte(), 'C'.code.toByte(), 'B'.code.toByte(), 'R'.code.toByte())

    /** 설정(JSON): `tune`, `roi`, `points_cap`, `zoom`, `lens_id`, `config`(실제 Config 값) */
    const val CONFIG = 1
    /** 점을 새로 고름: 시각(초) f64, 측정 점 수 u16, 전체 점 수 u16, x[n]·y[n]·quality[n] f32 */
    const val REFRESH = 2
    /** 0.1초 묶음: 시각 i64, 프레임 수 u16, 바깥 움직임 u8, 밝기 f32, 추적 u8, 점 수 u16, ok 비트열, dx[n]·dy[n] f32, 기기 상태 u8, 까닭 코드 u8 */
    const val STEP = 3
    /** 처음부터 다시 잼: 까닭 u8([BreathTap].RESET_*), 분석 영상 너비·높이 u16 */
    const val RESET = 4
    /** 직접 센 표시: 시각 i64(카메라 시각), 종류 u8([MARK_START] 등), 값 i16(센 횟수, 없으면 -1) */
    const val MARK = 5
    /** 끝: 멈춘 까닭 u8([STOP_USER] 등), STEP 수 u32, 기기 결과 지문(SHA-256 32바이트) */
    const val END = 6
    /** 까닭 코드표: 코드 u8(1~255), UTF-8 문자열. 처음 쓸 때 STEP 앞에 한 번 */
    const val REASON = 7
    /**
     * 면 평균 움직임([GridFlow]): 바로 뒤 STEP과 같은 묶음. 표시 u8(비트 0: 0.1초 간격 있음, 비트 1: 0.2초 간격 있음, 비트 7: 밀려서 건너뜀),
     * 칸 수 가로·세로 u8, 간격(묶음 수) u8 두 개. 그 뒤 있는 간격마다 dx·dy i16[칸 × 2](단위 0.001px, 못 풀면 -32768). 기울기 세기는 적지 않는다
     */
    const val GRID = 8
    const val GRID_LAG1 = 1
    const val GRID_LAG2 = 2
    const val GRID_SKIPPED = 0x80

    const val MARK_START = 1
    const val MARK_END = 2
    const val MARK_COUNT = 3
    const val MARK_CANCEL = 4

    const val STOP_USER = 1
    const val STOP_MAX = 2
    const val STOP_FULL = 3
    /** 기록 쪽 예외로 멈춤. 메모리가 모자랐으면 기록도 버린다(측정은 이어 감) */
    const val STOP_ERROR = 4
    val STOP_NAMES = mapOf(STOP_USER to "stop", STOP_MAX to "max", STOP_FULL to "full", STOP_ERROR to "error")

    /**
     * 결과 하나를 지문에 넣는다(기기와 PC 재생이 같은 방식). 상태, 까닭, 호흡수·신뢰도·남은 준비 시간의 비트, 영역, 점, 벡터, 파형, 궤적, 보는 점.
     * [buf]는 되쓴다(단계마다 새 버퍼를 만들지 않음). 모자라면 늘린 버퍼를 돌려준다
     */
    internal fun digest(md: MessageDigest, buf: ByteBuffer, r: BreathEstimator.Result): ByteBuffer {
        val need = 64 + 8 * ((r.region?.size ?: 0) + 2 * (r.points.size + r.vectors.size + r.watch.size)) + 4 * (r.wave?.v?.size ?: 0) +
            (r.tracks?.let { t -> 4 * t.idx.size + t.xy.sumOf { 4 * it.size + 4 } } ?: 0) + 2 * (r.reason?.length ?: 0) + 64
        var b = buf
        if (b.capacity() < need) b = ByteBuffer.allocate(maxOf(need, b.capacity() * 2)).order(ByteOrder.LITTLE_ENDIAN)
        b.clear()
        b.putLong(r.tsNs).put(r.state.ordinal.toByte())
        b.putLong(r.bpm?.let { java.lang.Double.doubleToRawLongBits(it) } ?: 0x7ff8dead_0000beefL)
        b.putLong(java.lang.Double.doubleToRawLongBits(r.confidence))
        b.putLong(r.warmupLeftS?.let { java.lang.Double.doubleToRawLongBits(it) } ?: 0x7ff8dead_0000beefL)
        val reason = r.reason?.toByteArray(Charsets.UTF_8)
        b.putInt(reason?.size ?: -1); reason?.let { b.put(it) }
        b.putInt(r.region?.size ?: -1); r.region?.forEach { b.putFloat(it) }
        fun pts(l: List<FloatArray>) { b.putInt(l.size); for (p in l) { b.putFloat(p[0]); b.putFloat(p[1]) } }
        pts(r.points); pts(r.vectors)
        val wv = r.wave
        if (wv == null) b.putInt(-1) else { b.putInt(wv.v.size); b.putLong(wv.endTsNs); b.putInt(wv.dtMs); wv.v.forEach { b.putFloat(it) } }
        val tk = r.tracks
        if (tk == null) b.putInt(-1) else {
            b.putInt(tk.idx.size); b.putLong(tk.endTsNs); b.putInt(tk.dtMs); tk.idx.forEach { b.putInt(it) }
            for (a in tk.xy) { b.putInt(a.size); a.forEach { b.putFloat(it) } }
        }
        pts(r.watch)
        md.update(b.array(), 0, b.position())
        return b
    }
}

/**
 * 점 움직임 기록(BRR-05, BRR-06). 메모리에만 둔다(파일·로그·허브에 쓰지 않음). 기본은 꺼짐.
 * - 관리자가 시작하면 최대 [max_s]초 기록하고 저절로 멈춘다. 상한 [LIMIT_BYTES]를 넘으면 `full`로 멈춘다
 * - 멈춘 뒤 30분, DELETE, 새 시작, 앱 다시 시작(메모리)에 지운다. 내려받아도 저절로 지우지 않는다(사용자가 PC에 저장됐는지 확인하고 화면에서 누르면 RPi가 DELETE ?id=를 보냄)
 * - [bind]와 [BreathTap] 호출은 호흡 스레드, 나머지는 HTTP 스레드에서 온다. 모두 this로 잠근다
 * @param now 벽시계(ms)
 * @param clockNs 단조 시계(ns). 표시 시각을 카메라 시각으로 옮길 때 쓴다
 * @param later [ms] 뒤에 한 번 부른다(최대 시간·만료 확인)
 * @param header 파일 머리에 넣을 것(`app_version`, `version_code`)
 */
class BreathRecorder(
    private val now: () -> Long = System::currentTimeMillis,
    private val clockNs: () -> Long = System::nanoTime,
    private val later: (Long, () -> Unit) -> Unit = { _, _ -> },
    private val header: () -> JSONObject = { JSONObject() },
    private val limitBytes: Int = LIMIT_BYTES,
) {
    /** API 응답. [body]는 JSON */
    class Reply(val status: Int, val body: String)

    /** 내려받기 한 번에 보낼 것. 지워져도 이미 만든 것은 끝까지 보낸다 */
    class Snapshot(val id: String, val length: Long, private val parts: List<ByteArray>, private val lastLen: Int, private val tail: ByteArray) {
        fun writeTo(out: OutputStream) {
            for ((i, p) in parts.withIndex()) out.write(p, 0, if (i == parts.size - 1) lastLen else p.size)
            out.write(tail)
        }
    }

    private class Mark(val tNs: Long, val kind: Int, var value: Int)

    private enum class St { IDLE, RECORDING, READY }

    private var st = St.IDLE
    private var id: String? = null
    private var maxS = MAX_S
    private var startMs = 0L
    private var endMs = 0L
    private var stopReason = 0
    private var configs = 0
    private val chunks = ArrayList<ByteArray>()
    private var lastLen = 0
    private var size = 0L
    private var steps = 0
    private val marks = ArrayList<Mark>()
    /** 열린 세기(count_start 뒤 아직 끝나지 않음) */
    private var openCount = false
    /** count_end로 닫혀 횟수를 기다리는 세기 */
    private var awaitCount = false
    private var md: MessageDigest = MessageDigest.getInstance("SHA-256")
    private var dbuf: ByteBuffer = ByteBuffer.allocate(8192).order(ByteOrder.LITTLE_ENDIAN)
    private var rbuf: ByteBuffer = ByteBuffer.allocate(16 * 1024).order(ByteOrder.LITTLE_ENDIAN)
    private val reasons = HashMap<String, Int>()
    /** 분석이 밀리고 있는지(호흡 스레드가 정함). 그러면 면 평균 움직임을 건너뛴다 */
    @Volatile var busy: () -> Boolean = { false }
    private var grid: GridFlow? = null
    /** 이번 묶음의 면 평균 움직임. null이면 없음(앞 영상 없음 등), [bGridSkipped]면 밀려서 건너뜀 */
    private var bGrid: GridFlow.Out? = null
    private var bGridSkipped = false
    private var gridSkipped = 0
    private var gridSteps = 0
    /** 0.1초 간격도 적는지. 상한을 넘을 것 같으면 긴 간격만 남긴다 */
    private var gridLag1 = true
    /** 고리를 끼운 추정기. 다른 추정기가 오면 새 CONFIG를 적는다 */
    private var bound: BreathEstimator? = null
    private val tap = Tap()

    // 이번 묶음(onBucket~onResult)
    private var bTs = 0L
    private var bFrames = 0
    private var bExt = false
    private var bLuma = 0f
    private var bN = -1
    private var bOk = BooleanArray(0)
    private var bDx = FloatArray(0)
    private var bDy = FloatArray(0)
    /** 마지막 묶음의 카메라 시각과 그때의 [clockNs] */
    private var lastTs = 0L
    private var lastAt = 0L

    val recording: Boolean @Synchronized get() = st == St.RECORDING

    @Synchronized
    fun start(maxSeconds: Int?, breathOn: Boolean): Reply {
        sweep()
        val m = maxSeconds ?: MAX_S
        if (m < MIN_S || m > MAX_S) return err(400, "bad_max_s")
        if (st == St.RECORDING) return err(409, "busy")
        if (!breathOn) return err(409, "breath_off")
        clear()
        st = St.RECORDING
        id = java.util.UUID.randomUUID().toString().replace("-", "").take(16)
        maxS = m
        startMs = now()
        val h = header().put("format", "homecam-breath-rec").put("v", BreathRecFormat.VERSION)
            .put("calc_spec", BreathTune.SPEC_VERSION).put("timebase", "camera")
        val hb = h.toString().toByteArray(Charsets.UTF_8)
        raw(ByteBuffer.allocate(10 + hb.size).order(ByteOrder.LITTLE_ENDIAN).put(BreathRecFormat.MAGIC).putShort(BreathRecFormat.VERSION.toShort()).putInt(hb.size).put(hb).array())
        val myId = id
        later(m * 1000L + 500) { synchronized(this) { if (st == St.RECORDING && id == myId) finish(BreathRecFormat.STOP_MAX) } }
        return Reply(200, JSONObject().put("id", id).put("max_s", m).toString())
    }

    @Synchronized
    fun stop(): Reply {
        sweep()
        if (st == St.RECORDING) finish(BreathRecFormat.STOP_USER)
        return Reply(200, statusJson().toString())
    }

    @Synchronized
    fun mark(kind: String?, n: Any?): Reply {
        sweep()
        val k = when (kind) { "count_start" -> BreathRecFormat.MARK_START; "count_end" -> BreathRecFormat.MARK_END
            "count" -> BreathRecFormat.MARK_COUNT; "count_cancel" -> BreathRecFormat.MARK_CANCEL; else -> return err(400, "bad_mark") }
        var v = -1
        if (k == BreathRecFormat.MARK_COUNT) {
            val c = (n as? Number)?.takeIf { it is Int || it is Long || (it.toDouble() == Math.floor(it.toDouble())) } ?: return err(400, "bad_mark")
            if (c.toDouble() < 0 || c.toDouble() > 300) return err(400, "bad_mark")
            v = c.toInt()
        }
        if (st == St.IDLE) return err(409, "not_recording")
        if (k == BreathRecFormat.MARK_START && st != St.RECORDING) return err(409, "not_recording")
        val t = markTime()
        when (k) {
            BreathRecFormat.MARK_START -> {
                // 열린 세기가 있으면 취소로 닫는다. 횟수를 기다리던 구간은 횟수 없이 남는다(재생에서 쓰지 않음)
                if (openCount) marks += Mark(t, BreathRecFormat.MARK_CANCEL, -1)
                openCount = true
                awaitCount = false
            }
            BreathRecFormat.MARK_END, BreathRecFormat.MARK_CANCEL -> {
                if (!openCount) return err(409, "no_count")
                openCount = false
                awaitCount = k == BreathRecFormat.MARK_END
            }
            BreathRecFormat.MARK_COUNT -> {
                // count_end로 닫혀 아직 횟수가 없는 마지막 구간에만 붙는다
                if (!awaitCount) return err(409, "no_count")
                awaitCount = false
            }
        }
        marks += Mark(t, k, v)
        return Reply(200, JSONObject().put("t_ns", t).toString())
    }

    @Synchronized
    fun status(): Reply {
        sweep()
        return Reply(200, statusJson().toString())
    }

    /** 내려받기. 기록 중이면 409, 없으면 404 */
    @Synchronized
    fun file(): Pair<Reply?, Snapshot?> {
        sweep()
        return when (st) {
            St.IDLE -> err(404, "none") to null
            St.RECORDING -> err(409, "recording") to null
            St.READY -> {
                val tail = tail()
                null to Snapshot(id!!, size + tail.size, ArrayList(chunks), lastLen, tail)
            }
        }
    }

    /** [want]가 있으면 지금 기록의 id와 같을 때만 지운다 */
    @Synchronized
    fun delete(want: String?): Reply {
        sweep()
        if (st == St.IDLE) return err(404, "none")
        if (want != null && want != id) return err(409, "other_id")
        clear()
        return Reply(200, """{"ok":true}""")
    }

    /**
     * 호흡 스레드에서 프레임마다 [BreathEstimator.addFrame] 전에 부른다. 기록 중이면 고리를 끼우고, 아니면 뺀다.
     * 새 추정기면 CONFIG를 적는다. 이미 프레임을 받은 추정기면 처음부터 다시 재게 해(reset) 기록이 깨끗한 상태에서 시작한다
     */
    fun bind(est: BreathEstimator, config: () -> JSONObject) {
        val fresh: Boolean
        try {
            synchronized(this) {
                if (st != St.RECORDING) {
                    if (est.tap != null) est.tap = null
                    if (bound != null) bound = null
                    return
                }
                if (bound === est && est.tap === tap) return
                bound = est
                configs++
                fresh = est.frameWidth == 0
                val b = config().toString().toByteArray(Charsets.UTF_8)
                rec(BreathRecFormat.CONFIG, b.size) { it.put(b) }
                est.tap = tap
            }
        } catch (e: Exception) {
            fail(e, est); return
        } catch (e: OutOfMemoryError) {
            fail(e, est); return
        }
        if (!fresh) est.reset()
    }

    /** 만료·최대 시간을 본다(요청마다, 잠근 채) */
    private fun sweep() {
        val t = now()
        if (st == St.RECORDING && t - startMs >= maxS * 1000L) finish(BreathRecFormat.STOP_MAX)
        if (st == St.READY && t - endMs >= KEEP_MS) clear()
    }

    private fun finish(reason: Int) {
        if (st != St.RECORDING) return
        st = St.READY
        stopReason = reason
        endMs = now()
        // 열린 세기는 닫지 않는다: 멈춘 뒤에도 count_end·count_cancel을 받는다(IFC-13). 재생은 기록 범위를 벗어난 구간을 쓰지 않는다
        bound = null
        val myId = id
        later(KEEP_MS + 500) { synchronized(this) { if (id == myId) sweep() } }
    }

    private fun clear() {
        st = St.IDLE
        id = null
        chunks.clear()
        lastLen = 0
        size = 0
        steps = 0
        marks.clear()
        openCount = false
        awaitCount = false
        configs = 0
        stopReason = 0
        reasons.clear()
        bound = null
        md = MessageDigest.getInstance("SHA-256")
        grid = null; bGrid = null; bGridSkipped = false; gridSkipped = 0; gridSteps = 0; gridLag1 = true
    }

    private fun statusJson(): JSONObject = JSONObject().apply {
        put("state", st.name.lowercase())
        put("id", id ?: JSONObject.NULL)
        val t = now()
        put("elapsed_s", when (st) { St.IDLE -> 0; St.RECORDING -> (t - startMs) / 1000; St.READY -> (endMs - startMs) / 1000 })
        put("max_s", if (st == St.IDLE) JSONObject.NULL else maxS)
        put("steps", steps)
        put("bytes", size + if (st == St.READY) tail().size else 0)
        put("stop_reason", BreathRecFormat.STOP_NAMES[stopReason] ?: JSONObject.NULL)
        put("expires_in_s", if (st == St.READY) maxOf(0L, (KEEP_MS - (t - endMs)) / 1000) else JSONObject.NULL)
        put("config_changed", configs > 1)
        put("grid_steps", gridSteps)
        put("grid_skipped", gridSkipped)
        put("grid_lags", if (gridLag1) JSONArray().put(1).put(2) else JSONArray().put(2))
        // 센 횟수는 넣지 않는다(파일에만)
        put("marks", JSONArray().apply {
            for (m in marks) put(JSONObject().put("kind", MARK_NAMES.getValue(m.kind)).put("t_ns", m.tNs))
        })
    }

    private fun markTime(): Long = if (lastAt == 0L) 0L else lastTs + (clockNs() - lastAt)

    /** 표시와 END. 파일을 만들 때 붙인다 */
    private fun tail(): ByteArray {
        val b = ByteBuffer.allocate(marks.size * (5 + 11) + 5 + 37).order(ByteOrder.LITTLE_ENDIAN)
        for (m in marks.sortedBy { it.tNs }) b.put(BreathRecFormat.MARK.toByte()).putInt(11).putLong(m.tNs).put(m.kind.toByte()).putShort(m.value.toShort())
        val d = (md.clone() as MessageDigest).digest()
        b.put(BreathRecFormat.END.toByte()).putInt(37).put(stopReason.toByte()).putInt(steps).put(d)
        return b.array().copyOf(b.position())
    }

    private fun err(status: Int, code: String) = Reply(status, """{"ok":false,"error":"$code"}""")

    /** 레코드 하나를 [rbuf]에 만들어 붙인다. 상한을 넘으면 `full`로 멈추고 버린다 */
    private inline fun rec(type: Int, len: Int, fill: (ByteBuffer) -> Unit) {
        if (rbuf.capacity() < len + 5) rbuf = ByteBuffer.allocate(len + 5 + 1024).order(ByteOrder.LITTLE_ENDIAN)
        val b = rbuf
        b.clear()
        b.put(type.toByte()).putInt(len)
        fill(b)
        check(b.position() == len + 5) { "record length" }
        if (size + b.position() + TAIL_RESERVE > limitBytes) { finish(BreathRecFormat.STOP_FULL); return }
        raw(b.array(), b.position())
    }

    private fun raw(a: ByteArray, n: Int = a.size) {
        var off = 0
        while (off < n) {
            if (chunks.isEmpty() || lastLen == CHUNK) { chunks += ByteArray(CHUNK); lastLen = 0 }
            val k = minOf(CHUNK - lastLen, n - off)
            System.arraycopy(a, off, chunks.last(), lastLen, k)
            lastLen += k
            off += k
        }
        size += n
    }

    private fun reasonCode(r: String?): Int {
        if (r == null) return 0
        reasons[r]?.let { return it }
        if (reasons.size >= 255) return 255
        val c = reasons.size + 1
        reasons[r] = c
        val b = r.toByteArray(Charsets.UTF_8)
        rec(BreathRecFormat.REASON, 1 + b.size) { it.put(c.toByte()).put(b) }
        return c
    }

    /** 칸 수 × 한 칸 바이트: 간격마다 dx·dy 4 */
    private fun gridBytes(lag1: Boolean) = 5 + 5 + GridFlow.COLS * GridFlow.ROWS * 4 * (if (lag1) 2 else 1)

    /**
     * 기록 쪽에서 예외가 나면 기록만 멈춘다(`error`). 추정기에는 예외를 넘기지 않아 측정은 이어 간다.
     * 메모리가 모자라면 모은 기록도 버려 메모리를 돌려준다(상태는 idle, `stop_reason` error)
     */
    private fun fail(e: Throwable, est: BreathEstimator? = null) {
        synchronized(this) {
            val oom = e is OutOfMemoryError
            if (st == St.RECORDING) finish(BreathRecFormat.STOP_ERROR)
            if (oom) { clear(); stopReason = BreathRecFormat.STOP_ERROR }
            grid = null; bGrid = null
            (est ?: bound)?.let { if (it.tap === tap) it.tap = null }
            bound = null
        }
    }

    private inline fun guard(block: () -> Unit) {
        try { block() } catch (e: Exception) { fail(e) } catch (e: OutOfMemoryError) { fail(e) }
    }

    private inner class Tap : BreathTap {
        override fun onImage(img: GrayImage) {
            guard {
                val g: GridFlow
                synchronized(this@BreathRecorder) {
                    if (st != St.RECORDING) return
                    g = grid ?: GridFlow().also { grid = it }
                    bGrid = null
                    bGridSkipped = false
                }
                // 측정이 밀리면 면 쪽을 먼저 건너뛴다. 간격이 어긋나지 않게 영상은 앞 영상 목록에 넣는다
                if (busy()) {
                    g.push(img)
                    synchronized(this@BreathRecorder) { bGridSkipped = true }
                    return
                }
                val out = g.step(img)
                synchronized(this@BreathRecorder) { if (grid === g) bGrid = out }
            }
        }

        override fun onReset(why: Int, w: Int, h: Int) {
            guard {
                synchronized(this@BreathRecorder) {
                    grid?.reset()
                    if (st != St.RECORDING) return
                    rec(BreathRecFormat.RESET, 5) { it.put(why.toByte()).putShort(w.toShort()).putShort(h.toShort()) }
                }
            }
        }

        override fun onBucket(tsNs: Long, frames: Int, external: Boolean, luma: Float) {
            guard {
                synchronized(this@BreathRecorder) {
                    bTs = tsNs; bFrames = frames; bExt = external; bLuma = luma; bN = -1
                    lastTs = tsNs; lastAt = clockNs()
                }
            }
        }

        override fun onTracked(tr: PointTrack) {
            guard {
                synchronized(this@BreathRecorder) {
                    val n = tr.points.size
                    if (bDx.size < n) { bDx = FloatArray(n); bDy = FloatArray(n); bOk = BooleanArray(n) }
                    System.arraycopy(tr.dx, 0, bDx, 0, n)
                    System.arraycopy(tr.dy, 0, bDy, 0, n)
                    System.arraycopy(tr.ok, 0, bOk, 0, n)
                    bN = n
                }
            }
        }

        override fun onRefresh(t: Double, tr: PointTrack, nMeas: Int) {
            guard {
                synchronized(this@BreathRecorder) {
                    if (st != St.RECORDING) return
                    val n = tr.points.size
                    // 남은 시간 동안 이 점 수와 두 간격으로 적으면 상한을 넘는지(넘으면 0.1초 간격을 그만 적는다)
                    if (gridLag1) {
                        val per = 5 + 20 + (n + 7) / 8 + 8 * n + gridBytes(true)
                        val left = maxOf(0L, maxS * 1000L - (now() - startMs))
                        if (size + per * (left / 100 + 1) + TAIL_RESERVE > limitBytes) gridLag1 = false
                    }
                    rec(BreathRecFormat.REFRESH, 12 + 12 * n) { b ->
                        b.putDouble(t).putShort(nMeas.toShort()).putShort(n.toShort())
                        for (p in tr.points) b.putFloat(p.x)
                        for (p in tr.points) b.putFloat(p.y)
                        for (p in tr.points) b.putFloat(p.quality)
                    }
                }
            }
        }

        override fun onResult(r: BreathEstimator.Result) {
            guard {
                synchronized(this@BreathRecorder) {
                    if (st != St.RECORDING) return
                    if (now() - startMs >= maxS * 1000L) { finish(BreathRecFormat.STOP_MAX); return }
                    val code = reasonCode(r.reason)
                    if (st != St.RECORDING) return
                    val gOut = bGrid
                    if (bGridSkipped || gOut != null) {
                        val cells = GridFlow.COLS * GridFlow.ROWS
                        val d1 = if (gridLag1) gOut?.d?.get(0) else null
                        val d2 = gOut?.d?.get(1)
                        val flags = (if (bGridSkipped) BreathRecFormat.GRID_SKIPPED else 0) or
                            (if (d1 != null) BreathRecFormat.GRID_LAG1 else 0) or (if (d2 != null) BreathRecFormat.GRID_LAG2 else 0)
                        val len = 5 + 4 * cells * ((if (d1 != null) 1 else 0) + (if (d2 != null) 1 else 0))
                        rec(BreathRecFormat.GRID, len) { b ->
                            b.put(flags.toByte()).put(GridFlow.COLS.toByte()).put(GridFlow.ROWS.toByte()).put(1).put(2)
                            d1?.let { for (v in it) b.putShort(v) }
                            d2?.let { for (v in it) b.putShort(v) }
                        }
                        if (st != St.RECORDING) return
                        if (bGridSkipped) gridSkipped++ else gridSteps++
                        bGrid = null; bGridSkipped = false
                    }
                    val n = maxOf(bN, 0)
                    val okBytes = (n + 7) / 8
                    rec(BreathRecFormat.STEP, 8 + 2 + 1 + 4 + 1 + 2 + okBytes + 8 * n + 2) { b ->
                        b.putLong(bTs).putShort(bFrames.toShort()).put((if (bExt) 1 else 0).toByte()).putFloat(bLuma)
                        b.put((if (bN >= 0) 1 else 0).toByte()).putShort(n.toShort())
                        for (i in 0 until okBytes) {
                            var v = 0
                            for (j in 0 until 8) { val k = i * 8 + j; if (k < n && bOk[k]) v = v or (1 shl j) }
                            b.put(v.toByte())
                        }
                        for (i in 0 until n) b.putFloat(bDx[i])
                        for (i in 0 until n) b.putFloat(bDy[i])
                        b.put(r.state.ordinal.toByte()).put(code.toByte())
                    }
                    if (st != St.RECORDING) return
                    steps++
                    dbuf = BreathRecFormat.digest(md, dbuf, r)
                }
            }
        }
    }

    companion object {
        const val MIN_S = 60
        const val MAX_S = 600
        const val KEEP_MS = 30 * 60 * 1000L
        const val LIMIT_BYTES = 40 * 1024 * 1024
        const val CHUNK = 1024 * 1024
        /** 표시와 END를 붙일 자리 */
        private const val TAIL_RESERVE = 64 * 1024
        val MARK_NAMES = mapOf(BreathRecFormat.MARK_START to "count_start", BreathRecFormat.MARK_END to "count_end",
            BreathRecFormat.MARK_COUNT to "count", BreathRecFormat.MARK_CANCEL to "count_cancel")
    }
}
