package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.BreathRecFormat
import com.homecam.cam.core.BreathReplay
import com.homecam.cam.core.BreathTune
import org.json.JSONObject
import org.junit.Test
import java.io.File

/**
 * 점 움직임 기록의 PC 재생 표(BRR-09, BRR-12). 참고용이며 의료기기가 아니다.
 * 기본 출력에는 측정 성공 비율, 막힌 까닭, 직접 센 값과의 차이, 진단 분포만 낸다.
 * 호흡수·센 값·주기·주파수와, 차이와 함께 두면 두 값을 거꾸로 풀 수 있는 값(비율 등)은 [raw]일 때만 낸다
 */
object BreathReplayReport {
    /**
     * 재생할 설정 하나. [over]가 null이면 기록 그대로(device)
     * @property grid 0: 점, 1·2: 면 평균 움직임(0.1초·0.2초 간격)의 칸을 점처럼 넣음
     */
    class Set(val name: String, val over: Map<String, Double>?, val grid: Int = 0) {
        /** 기기와 같은 계산(지문을 견줄 수 있음) */
        val device: Boolean get() = over == null && grid == 0
    }

    /** 지금 코드(도구가 도는 쪽) */
    class Code(val version: String?, val spec: Int, val dirty: Boolean?)

    /**
     * "device", 프리셋 이름, JSON 객체를 쉼표로 잇는다. 중괄호 안의 쉼표는 나누지 않는다. 기록 그대로의 시험 값에 바꾼 방식만 얹는 이름:
     * - `grid1`, `grid2`: 면 평균 움직임(0.1초·0.2초 간격)
     */
    fun parseSets(spec: String): List<Set> {
        val parts = ArrayList<String>()
        var depth = 0
        val cur = StringBuilder()
        for (c in spec) {
            if (c == '{') depth++
            if (c == '}') depth--
            if (c == ',' && depth == 0) { parts += cur.toString().trim(); cur.clear() } else cur.append(c)
        }
        if (cur.isNotBlank()) parts += cur.toString().trim()
        return parts.filter { it.isNotEmpty() }.map { p ->
            when {
                p == "device" -> Set("device", null)
                p == "grid1" -> Set(p, emptyMap(), grid = 1)
                p == "grid2" -> Set(p, emptyMap(), grid = 2)
                p.startsWith("{") -> {
                    val j = JSONObject(p)
                    val m = LinkedHashMap<String, Double>()
                    for (k in j.keys()) m[k] = j.getDouble(k)
                    Set(p, m)
                }
                else -> Set(p, BreathTune.PRESETS[p] ?: throw IllegalArgumentException("알 수 없는 설정: $p"))
            }
        }.onEach { s ->
            // 점 수는 점을 고르는 단계라 되풀이할 수 없다(BRR-01)
            if (s.over?.containsKey("points") == true) throw IllegalArgumentException("points는 재생으로 바꿀 수 없습니다: ${s.name}")
            s.over?.keys?.forEach { k -> if (BreathTune.KEYS.none { it.name == k }) throw IllegalArgumentException("알 수 없는 키: $k") }
        }
    }

    /** 기록의 CONFIG에 [s]를 덮어 쓸 설정 */
    fun config(cj: JSONObject, s: Set): BreathEstimator.Config {
        val tune = LinkedHashMap<String, Double>()
        cj.optJSONObject("tune")?.let { t -> for (k in t.keys()) tune[k] = t.getDouble(k) }
        s.over?.let { tune.putAll(it) }
        val roi = cj.optJSONArray("roi")?.let { a -> FloatArray(a.length()) { a.getDouble(it).toFloat() } }
        val cap = if (cj.isNull("points_cap")) null else cj.optInt("points_cap")
        return BreathTune.config(tune.ifEmpty { null }, roi, cap)
    }

    /** 센 구간: 시작·끝(카메라 시각 ns)과 센 횟수. 횟수가 붙지 않았거나 취소한 구간은 쓰지 않는다 */
    class Window(val t0: Long, val t1: Long, val n: Int)

    /** 기록 범위(첫 단계~마지막 단계 + 한 묶음) 안의 구간만. 멈춘 뒤 끝낸 세기처럼 범위를 벗어난 구간은 센 값과 재생이 견줄 수 없어 뺀다 */
    fun windowsInRange(rec: BreathReplay.Record): Pair<List<Window>, Int> {
        val steps = rec.events.filterIsInstance<BreathReplay.Ev.Step>()
        if (steps.isEmpty()) return emptyList<Window>() to windows(rec).size
        val lo = steps.first().ts
        val hi = steps.last().ts + 100_000_000L
        val (inR, out) = windows(rec).partition { it.t0 >= lo && it.t1 <= hi }
        return inR to out.size
    }

    fun windows(rec: BreathReplay.Record): List<Window> {
        val out = ArrayList<Window>()
        var open: Long? = null
        var closed: Pair<Long, Long>? = null
        for (e in rec.events) if (e is BreathReplay.Ev.Mark) when (e.kind) {
            BreathRecFormat.MARK_START -> { open = e.tNs; closed = null }
            BreathRecFormat.MARK_END -> { val o = open; if (o != null) closed = o to e.tNs; open = null }
            BreathRecFormat.MARK_CANCEL -> { open = null; closed = null }
            BreathRecFormat.MARK_COUNT -> { val c = closed; if (c != null && c.second > c.first) out += Window(c.first, c.second, e.value); closed = null }
        }
        return out
    }

    /** 표 두 개를 만든다. [summary]에는 견주기용 칸(기본 출력과 같은 범위)을 채운다 */
    fun build(rec: BreathReplay.Record, sets: List<Set>, code: Code, raw: Boolean, summary: MutableMap<String, String> = LinkedHashMap()): String {
        val sb = StringBuilder()
        val h = rec.header.json
        sb.append("점 움직임 기록 재생(참고용, 의료기기 아님)\n")
        sb.append("- 기록: 판 ${h.optString("app_version", "?")}, 명세 ${h.optInt("calc_spec", -1)}, 단계 ${rec.events.count { it is BreathReplay.Ev.Step }}\n")
        val (ws, outside) = windowsInRange(rec)
        sb.append("- 센 구간(횟수 있는 것만): ${ws.size}")
        if (outside > 0) sb.append(", 기록 범위를 벗어나 뺀 구간 $outside")
        sb.append("\n")
        val runs = sets.map { s -> s to BreathReplay.run(rec, s.device, s.grid) { config(it, s) } }
        // 기기 재현 판단(BRR-10)
        runs.firstOrNull { it.first.device }?.let { (_, r) ->
            val same = h.optString("app_version", "") == code.version && h.optInt("calc_spec", -1) == code.spec && code.dirty == false
            val share = pct(r.codeMatch, r.outs.size)
            val verdict = when {
                !same -> "기록 당시 코드와 다름(기록 ${h.optString("app_version", "?")}, 지금 ${code.version ?: "?"}${if (code.dirty != false) ", 작업 중 고침 있음" else ""}). 지문이 달라도 정상"
                r.digestMatch == true && r.codeMatch == r.outs.size -> "재현됨"
                else -> "재현 안 됨. 다른 설정의 결과도 믿지 마세요"
            }
            sb.append("- device 재현: $verdict / 상태·까닭 일치 $share / 지문 ${if (r.digestMatch == true) "같음" else "다름"}\n")
            summary["device.verdict"] = verdict.substringBefore('(').substringBefore('.')
            summary["device.code_match"] = share
        }
        sb.append("\n표 1. 설정별\n")
        for ((s, r) in runs) {
            val n = r.outs.size
            val meas = r.outs.count { it.r.state == BreathEstimator.State.MEASURING }
            val first = r.outs.firstOrNull { it.r.state == BreathEstimator.State.MEASURING }?.let { "%.1f초".format((it.ts - r.outs.first().ts) / 1e9) } ?: "없음"
            val byState = BreathEstimator.State.values().associateWith { st -> r.outs.count { it.r.state == st } }
            val blocked = r.outs.filter { it.r.state == BreathEstimator.State.NO_SIGNAL }.groupingBy { it.r.reason ?: "-" }.eachCount()
                .entries.sortedByDescending { it.value }.take(4).joinToString(", ") { "${it.key} ${pct(it.value, n)}" }
            sb.append("[${s.name}] MEASURING ${pct(meas, n)}, 처음 MEASURING $first, MOVING ${pct(byState.getValue(BreathEstimator.State.MOVING), n)}, WARMUP ${pct(byState.getValue(BreathEstimator.State.WARMUP), n)}\n")
            sb.append("  막힌 까닭: ${blocked.ifEmpty { "없음" }}\n")
            if (s.grid == 0) sb.append("  다시 고르기: 근사 ${r.approx}, 강제 ${r.forced}, 추적 없음 ${r.missing}\n")
            else sb.append("  면 평균: 없는 묶음(건너뜀·앞 영상 없음) ${r.missing}\n")
            summary["${s.name}.measuring"] = pct(meas, n)
            summary["${s.name}.blocked"] = blocked
            summary["${s.name}.approx_forced"] = "${r.approx}/${r.forced}/${r.missing}"
            for ((i, w) in ws.withIndex()) {
                val inW = r.outs.filter { it.ts in w.t0..w.t1 }
                val bpm = inW.mapNotNull { it.r.bpm }.sorted()
                val rate = w.n * 60.0 / ((w.t1 - w.t0) / 1e9)
                val diff = if (bpm.isEmpty()) "숫자 없음" else "%+.1f회/분".format(bpm[bpm.size / 2] - rate)
                val mv = inW.count { it.r.state == BreathEstimator.State.MOVING }
                sb.append("  센 구간 ${i + 1}: 차이 $diff, MEASURING ${pct(bpm.size, inW.size)}, MOVING ${pct(mv, inW.size)}")
                if (raw) sb.append(" [그대로: 재생 ${if (bpm.isEmpty()) "-" else "%.1f".format(bpm[bpm.size / 2])}, 센 값 ${"%.1f".format(rate)}회/분]")
                sb.append("\n")
                summary["${s.name}.w${i + 1}"] = "$diff ${pct(bpm.size, inW.size)}"
            }
        }
        sb.append("\n표 2. 진단 분포(판정 까닭별, 10·50·90 백분위)\n")
        for ((s, r) in runs) {
            sb.append("[${s.name}]\n")
            val ev = r.outs.mapNotNull { it.eval }
            for ((reason, l) in ev.groupBy { it.reason }.entries.sortedByDescending { it.value.size }) {
                sb.append("  $reason ${l.size}회\n")
                fun f(name: String, v: List<Double?>) {
                    val line = dist(v)
                    sb.append("    $name $line\n")
                    summary["${s.name}.$reason.$name"] = line
                }
                f("group", l.map { it.group.toDouble() })
                f("excluded", l.map { it.excluded.toDouble() })
                f("explained", l.map { it.explained })
                f("group_amp_px", l.map { it.groupAmpPx })
                f("still_amp_px", l.map { it.stillAmpPx })
                f("group/still", l.map { e -> e.groupAmpPx?.let { g -> e.stillAmpPx?.takeIf { it > 0 }?.let { g / it } } })
                f("back_px", l.map { it.backPx })
                f("outside_share", l.map { it.outsideShare })
                f("peak_ratio", l.map { it.peakRatio })
                f("autocorr", l.map { it.autocorr })
                f("ref_avg", l.map { it.refAvg })
                f("valid", l.map { it.valid.toDouble() })
                f("amp_pts", l.map { it.ampPts.toDouble() })
                f("ratio_pts", l.map { it.ratioPts.toDouble() })
            }
            val mo = r.outs.mapNotNull { it.motion }
            sb.append("  움직임: 움직인 점 비율 ${dist(mo.map { if (it.points > 0) it.moved.toDouble() / it.points else null })}, 공통 이동 px ${dist(mo.map { it.commonPx.toDouble() })}\n")
            val causes = mo.mapNotNull { it.cause }.groupingBy { it }.eachCount().entries.sortedByDescending { it.value }.joinToString(", ") { "${it.key} ${it.value}" }
            sb.append("  움직임 까닭: ${causes.ifEmpty { "없음" }}\n")
        }
        return sb.toString()
    }

    /** 앞서 저장한 요약과 견준다. 바뀐 칸만 */
    fun compare(old: Map<String, String>, now: Map<String, String>): String {
        val sb = StringBuilder("\n앞 요약과 견줌(바뀐 칸만)\n")
        var n = 0
        for (k in (old.keys + now.keys).distinct()) {
            val a = old[k]; val b = now[k]
            if (a != b) { sb.append("- $k: ${a ?: "없음"} → ${b ?: "없음"}\n"); n++ }
        }
        if (n == 0) sb.append("- 바뀐 칸 없음\n")
        return sb.toString()
    }

    private fun pct(a: Int, n: Int) = if (n == 0) "-" else "%.0f%%".format(100.0 * a / n)

    private fun dist(v: List<Double?>): String {
        val x = v.filterNotNull().filter { it.isFinite() }.sorted()
        val none = v.size - x.size
        if (x.isEmpty()) return "없음${if (none > 0) "(건넘 $none)" else ""}"
        fun q(p: Double) = x[((x.size - 1) * p).toInt()]
        return "%.3g / %.3g / %.3g".format(q(0.1), q(0.5), q(0.9)) + if (none > 0) " (건넘 $none)" else ""
    }
}

/**
 * PC 재생 도구(BRR-09). 환경 변수가 없으면 아무것도 하지 않는다(평소 시험에 영향 없음).
 * - HOMECAM_REPLAY_FILE: 기록 파일(저장소 밖)
 * - HOMECAM_REPLAY_SETS: 설정 목록(기본 `device,grid1,grid2`). 예: `device,big_breath,{"move_px":2.0}`
 * - HOMECAM_REPLAY_RAW=1: 호흡수와 센 값을 그대로도 낸다(사용자 혼자 볼 때만)
 * - HOMECAM_REPLAY_OUT: 표를 이 파일에도 쓴다(저장소 밖)
 * - HOMECAM_REPLAY_SAVE / HOMECAM_REPLAY_COMPARE: 요약을 저장하거나, 저장한 요약과 견준다(코드 전후)
 */
class BreathReplayRun {
    @Test fun replay() {
        val path = System.getenv("HOMECAM_REPLAY_FILE") ?: return
        val rec = BreathReplay.read(File(path).readBytes())
        val sets = BreathReplayReport.parseSets(System.getenv("HOMECAM_REPLAY_SETS") ?: "device,grid1,grid2")
        val version = File("../../VERSION").takeIf { it.exists() }?.readText()?.trim()
        val dirty = try {
            val files = listOf("src/main/java/com/homecam/cam/core", "src/main/java/com/homecam/cam/core/OpticalFlow.kt")
            val p = ProcessBuilder(listOf("git", "status", "--porcelain", "--") + files).redirectErrorStream(true).start()
            val out = p.inputStream.bufferedReader().readText()
            if (p.waitFor() == 0) out.lines().any { it.isNotBlank() } else null
        } catch (_: Exception) { null }
        val summary = LinkedHashMap<String, String>()
        var text = BreathReplayReport.build(rec, sets, BreathReplayReport.Code(version, BreathTune.SPEC_VERSION, dirty), System.getenv("HOMECAM_REPLAY_RAW") == "1", summary)
        System.getenv("HOMECAM_REPLAY_COMPARE")?.let { c ->
            val j = JSONObject(File(c).readText())
            text += BreathReplayReport.compare(j.keys().asSequence().associateWith { j.getString(it) }, summary)
        }
        System.getenv("HOMECAM_REPLAY_SAVE")?.let { File(it).writeText(JSONObject(summary as Map<*, *>).toString(1)) }
        System.getenv("HOMECAM_REPLAY_OUT")?.let { File(it).writeText(text) }
        println(text)
    }
}

