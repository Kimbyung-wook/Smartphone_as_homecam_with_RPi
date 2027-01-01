package com.homecam.cam

import android.media.Image
import android.os.Handler
import android.os.HandlerThread
import android.os.Process
import android.os.SystemClock
import android.util.Log
import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathDiag
import com.homecam.cam.core.BreathLoad
import com.homecam.cam.core.BreathReport
import com.homecam.cam.core.BreathRecorder
import com.homecam.cam.core.BreathTune
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ArrayBlockingQueue
import kotlin.math.abs

/**
 * 호흡수 추정을 실시간 영상·녹화·감지와 따로 돌린다(시험판, 참고용·의료기기 아님).
 * - 분석 스레드([offer])는 휘도만 복사해 넘긴다. 버퍼 위치는 바꾸지 않는다(다른 코드가 같은 버퍼를 읽는다)
 * - 호흡 스레드는 낮은 우선순위다. 빈 복사 버퍼가 없으면(분석이 밀림) 그 프레임은 호흡 분석만 건너뛴다
 * - [BreathEstimator]는 호흡 스레드에서만 부른다
 * - 꺼져 있으면 아무것도 하지 않는다(스레드도 만들지 않음)
 */
class BreathWorker(
    private val publish: (JSONObject) -> Unit,
    /** 저화질·고화질 실시간 스트림의 tfdt 0에 해당하는 pts(µs). 아직 없으면 null */
    private val mediaOrigin: () -> Pair<Long?, Long?> = { null to null },
    /** 점 움직임 기록의 CONFIG에 더할 것(줌, 렌즈) */
    private val recContext: () -> JSONObject = { JSONObject() },
) {
    private class Frame(var data: ByteArray, var w: Int, var h: Int, var rowStride: Int, var pixelStride: Int, var tsNs: Long, var wallOffsetMs: Long)

    @Volatile var enabled = false
        private set
    @Volatile private var roi: List<Double>? = null
    /** 호흡 측정 시험 값(IFC-07 `breath_tune`). null이면 기본값 */
    @Volatile private var tune: Map<String, Double>? = null
    /** 지금 쓰는 점 수와, 줄였으면 그 까닭(IFC-05 `breath_diag.points_used`·`points_cut`) */
    @Volatile private var pointsUsed = 0
    @Volatile private var pointsCut: String? = null
    @Volatile private var resetWhy: String? = null
    /** 마지막 결과의 상태 이름(IFC-05 `breath_state`). 꺼져 있으면 OFF */
    @Volatile var state = BreathReport.OFF
        private set
    val load = BreathLoad()
    val diag = BreathDiag()
    /** 프레임이 두 장 넘게 밀려 있는지(점 움직임 기록이 면 평균 움직임을 건너뛰는 기준) */
    fun behind(): Boolean = free.size < POOL - 2

    /** 점 움직임 기록(BRR-05). 기록 중일 때만 추정기에 고리를 끼운다 */
    @Volatile var recorder: BreathRecorder? = null
    /** 기존 움직임 감지가 마지막으로 움직임이라고 본 프레임의 카메라 시각(ns). 없으면 MIN_VALUE */
    @Volatile private var detectorMotionNs = Long.MIN_VALUE

    /** 켤 때마다 새로 만든다. 끈 뒤 남은 일이 다음에 켠 것과 섞이지 않게 한다. est·gate는 자기 스레드에서만 쓴다 */
    private class Session(val thread: HandlerThread, val handler: Handler) {
        var est: BreathEstimator? = null
        var estRoi: List<Double>? = null
        var estTune: Map<String, Double>? = null
        /** 측정 구간을 채우기 전에 다시 시작한 까닭 가운데 추정기 밖의 것(시험 값을 바꿈) */
        var restartNote: String? = null
        /** 마지막으로 실제 움직임을 잡은 까닭, 마지막으로 `moved`를 잡은 때(단조 시계 ms). 추정기를 새로 만들어도 남긴다 */
        var moveCause: String? = null
        var movedAtMs: Long? = null
        val guard = BreathTune.PointsGuard()
        var estPoints = 0
        val gate = BreathReport.Gate()
        @Volatile var live = true
    }

    @Volatile private var session: Session? = null
    private val free = ArrayBlockingQueue<Frame>(POOL)

    /** 설정을 반영한다(아무 스레드). 끄면 {"state":"OFF"}를 한 번 보낸다 */
    @Synchronized
    fun configure(on: Boolean, roi: List<Double>?, tune: Map<String, Double>? = null) {
        this.roi = roi
        this.tune = tune
        if (on == enabled) return
        enabled = on
        if (on) {
            val t = HandlerThread("breath", Process.THREAD_PRIORITY_BACKGROUND).apply { start() }
            while (free.size < POOL) free.offer(Frame(ByteArray(0), 0, 0, 0, 0, 0, 0))
            load.clear()
            diag.clear()
            resetWhy = null
            state = "WARMUP"
            session = Session(t, Handler(t.looper))
            Log.i(TAG, "breath on")
        } else {
            val s = session ?: return
            session = null
            s.live = false
            state = BreathReport.OFF
            s.handler.post {
                s.est = null
                publish(BreathReport.off(System.currentTimeMillis()))
            }
            s.thread.quitSafely()
            Log.i(TAG, "breath off")
        }
    }

    /** 줌, 렌즈, 초점, 회전, 야간 모드가 바뀌면 부른다. 다음 프레임 전에 처음부터 다시 잰다 */
    fun requestReset(why: String) {
        if (enabled) resetWhy = why
    }

    /**
     * 기존 움직임 감지(분석 스레드, 약 0.1초마다)의 그때그때 판정을 알린다. 움직임이면 그 프레임 시각부터 다음 판정까지
     * 호흡 측정을 MOVING으로 멈춘다. 감지가 꺼져 있거나 쉬는 동안은 부르지 않는다
     */
    fun onDetector(tsNs: Long, moving: Boolean) {
        if (!enabled) return
        detectorMotionNs = if (moving) tsNs else Long.MIN_VALUE
    }

    /** 분석 스레드에서 프레임마다 부른다(솎아내기 전). 휘도 평면만 복사한다 */
    fun offer(img: Image) {
        val s = session ?: return
        val f = free.poll()
        if (f == null) { load.onSkip(); return }
        val plane = img.planes[0]
        val src = plane.buffer.duplicate() // 위치를 바꾸지 않는다
        val n = src.remaining()
        if (f.data.size < n) f.data = ByteArray(n)
        src.get(f.data, 0, n)
        f.w = img.width; f.h = img.height
        f.rowStride = plane.rowStride; f.pixelStride = plane.pixelStride
        f.tsNs = img.timestamp
        f.wallOffsetMs = wallOffset(img.timestamp)
        if (!s.handler.post { process(s, f) }) free.offer(f)
    }

    /** 카메라 시각(img.timestamp)의 시계(부팅 뒤 경과 또는 monotonic)를 골라 벽시계와의 차이를 구한다 */
    private fun wallOffset(tsNs: Long): Long {
        val rt = SystemClock.elapsedRealtimeNanos()
        val mono = System.nanoTime()
        val base = if (abs(rt - tsNs) <= abs(mono - tsNs)) rt else mono
        return System.currentTimeMillis() - base / 1_000_000
    }

    private fun process(s: Session, f: Frame) {
        val t0 = System.nanoTime()
        try {
            if (!s.live) return
            val why = resetWhy
            val r = roi
            val tn = tune
            var est = s.est
            if (tn != s.estTune) s.guard.reset()
            val pts = BreathTune.points(tn, s.guard.cap)
            if (est == null || r != s.estRoi || tn != s.estTune || pts != s.estPoints) {
                // 시험 값을 바꾸거나 점을 줄이면 처음부터 다시 잰다(옛 숫자를 남기지 않음)
                if (est != null) s.restartNote = if (tn != s.estTune) "tune" else if (pts != s.estPoints) "too_slow" else null
                est = BreathEstimator(BreathTune.config(tn, r?.let { floatArrayOf(it[0].toFloat(), it[1].toFloat(), it[2].toFloat(), it[3].toFloat()) }, s.guard.cap))
                s.est = est
                s.estRoi = r
                s.estTune = tn
                s.estPoints = pts
                pointsUsed = pts
                pointsCut = if (s.guard.cap != null) "too_slow" else null
            } else if (why != null) {
                est.reset()
            }
            if (why != null) {
                resetWhy = null
                Log.i(TAG, "breath reset ($why)")
            }
            recorder?.bind(est) { recConfig(s, tn) }
            // 감지 판정은 프레임을 넘긴 뒤 나오므로, 판정한 프레임부터 0.2초 안의 프레임에 반영한다
            val dm = detectorMotionNs
            val ext = dm != Long.MIN_VALUE && f.tsNs >= dm - DETECTOR_LEAD_NS && f.tsNs - dm < DETECTOR_HOLD_NS
            val res = est.addFrame(f.data, f.w, f.h, f.rowStride, f.pixelStride, f.tsNs, ext)
            if (res != null) {
                load.onStep((System.nanoTime() - t0) / 1e6)
                diag.add(res, est.lastMotion, est.lastLuma, est.lastBucketFrames, est.lastEval, est.lastRestart ?: s.restartNote, est.lastJoin, est.lastSettle, est.lastTrimmedS)
                s.restartNote = null
                est.stepMoveCause?.let { s.moveCause = it; if (it == "moved") s.movedAtMs = SystemClock.elapsedRealtime() }
                val st = BreathReport.state(res).first.name
                if (s.live) state = st
                val now = System.currentTimeMillis()
                if (s.live && s.gate.shouldSend(now, st)) {
                    // 이벤트 하나를 만들거나 보내다 실패해도 그 회만 건너뛴다(측정은 이어 간다). 녹화·실시간·감지는 다른 스레드라 영향이 없다
                    try {
                        val off = f.wallOffsetMs
                        val (lqO, hqO) = mediaOrigin()
                        publish(BreathReport.json(res, now, { ns -> ns / 1_000_000 + off }, f.w, f.h, lqO, hqO, s.estRoi,
                            BreathTune.tuned(s.estTune), s.moveCause, s.movedAtMs?.let { SystemClock.elapsedRealtime() - it }))
                    } catch (e: Exception) {
                        Log.w(TAG, "breath event skipped", e)
                    }
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "breath failed", e)
            s.est = null
        } finally {
            load.onFrame((System.nanoTime() - t0) / 1e6)
            if (s.live) diag.onFrame()
            load.roll(SystemClock.elapsedRealtime())
            diag.roll(SystemClock.elapsedRealtime())
            // 점을 기본보다 많이 쓸 때 너무 느리면 줄인다(다음 프레임에 새로 잼)
            if (s.live) s.guard.update(load.last, s.estPoints)
            free.offer(f)
        }
    }

    /** 기록의 CONFIG: 시험 값, 측정 영역, 점 상한, 실제 쓰는 값 전체, 줌·렌즈 */
    private fun recConfig(s: Session, tn: Map<String, Double>?): JSONObject = recContext().apply {
        put("tune", tn?.let { m -> JSONObject().apply { for ((k, v) in m) put(k, v) } } ?: JSONObject.NULL)
        put("roi", s.estRoi?.let { r -> JSONArray().apply { r.forEach { put(it) } } } ?: JSONObject.NULL)
        put("points_cap", s.guard.cap ?: JSONObject.NULL)
        put("config", BreathTune.effective(tn))
    }

    /** IFC-05 상태(관리자용) */
    fun status(o: JSONObject, stabilizationOff: List<String>) {
        o.put("breath_enabled", enabled)
        o.put("breath_state", state)
        val s = load.last
        o.put("breath_ms_avg", s?.let { Math.round(it.stepMsAvg * 10) / 10.0 } ?: JSONObject.NULL)
        o.put("breath_ms_max", s?.let { Math.round(it.stepMsMax * 10) / 10.0 } ?: JSONObject.NULL)
        o.put("breath_busy_pct", s?.let { Math.round(it.busyPct * 10) / 10.0 } ?: JSONObject.NULL)
        o.put("breath_frames", s?.frames ?: JSONObject.NULL)
        o.put("breath_skipped", s?.skipped ?: JSONObject.NULL)
        o.put("breath_skipped_total", load.skippedTotal)
        o.put("breath_stabilization_off", org.json.JSONArray(stabilizationOff))
        val tn = tune
        o.put("breath_tuned", BreathTune.tuned(tn))
        // 쓰고 있는 시험 값 전체(기본값 포함)는 진단에만 둔다
        o.put("breath_diag", diag.last?.let {
            JSONObject(it.toString()).put("tune", BreathTune.effective(tn)).put("points_used", pointsUsed).put("points_cut", pointsCut ?: JSONObject.NULL)
        } ?: JSONObject.NULL)
    }

    fun shutdown() {
        enabled = false
        val s = session ?: return
        session = null
        s.live = false
        s.thread.quitSafely()
    }

    private companion object {
        const val TAG = "HomecamCam"
        /** 복사 버퍼 수. 평가(1초에 한 번)가 몇 프레임 걸려도 버티게 한다 */
        const val POOL = 4
        /** 감지가 움직임이라고 본 프레임 앞뒤로 호흡 쪽 프레임에 반영할 범위 */
        const val DETECTOR_LEAD_NS = 100_000_000L
        const val DETECTOR_HOLD_NS = 200_000_000L
    }
}
