package com.homecam.cam.core

import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

enum class Quality(val key: String) {
    LQ("lq"), HQ("hq");

    companion object {
        fun of(key: String?): Quality? = entries.firstOrNull { it.key == key }
    }
}

/**
 * 녹화 파일 하나(STO-01, TBD-07 승인).
 * - 저화질: `lq/<UTC 날짜>/lq_<시작ms>_<끝ms>.mp4` (기본 60초 단위)
 * - 고화질: `hq/<UTC 날짜>/hq_<시작ms>_<끝ms>_<원인>_<이벤트 시작ms>.mp4` (이벤트 하나에 파일 하나)
 *   - 원인: m=움직임, s=소리, ms=둘 다
 *   - 시작ms는 사전 버퍼를 포함한 녹화 시작, 이벤트 시작ms는 첫 감지 시각이다.
 *   - 이벤트 ID(IFC-02 detect의 `event_id`)는 `ev_<이벤트 시작ms>`다.
 * 파일 이름만으로 목록을 만들 수 있어 별도 DB가 필요 없다.
 * 쓰는 중인 파일은 `.part`로 끝나며 목록과 정리 대상에서 빠진다.
 */
data class Recording(
    val quality: Quality,
    val startMs: Long,
    val endMs: Long,
    val bytes: Long,
    val triggers: Set<String> = emptySet(),
    /** 고화질만: 이 녹화를 만든 이벤트의 첫 감지 시각. */
    val eventStartMs: Long = 0,
) {
    val id: String
        get() = when (quality) {
            Quality.LQ -> "lq_${startMs}_$endMs"
            Quality.HQ -> "hq_${startMs}_${endMs}_${triggerCode(triggers)}_$eventStartMs"
        }

    /** 고화질만: detect 메시지의 `event_id`와 같은 값. */
    val eventId: String get() = eventId(eventStartMs)

    fun relativePath(): String = "${quality.key}/${dayDir(startMs)}/$id.mp4"

    companion object {
        private val ID_RE = Regex("""^(lq|hq)_(\d{10,15})_(\d{10,15})(?:_(m|s|ms)_(\d{10,15}))?$""")

        /** 원인이 비어 있으면 움직임으로 적는다(형식을 항상 지키기 위함). */
        fun triggerCode(t: Set<String>): String = buildString {
            if ("motion" in t) append('m')
            if ("sound" in t) append('s')
        }.ifEmpty { "m" }

        /** 파일 이름(확장자 제외) 또는 ID를 해석한다. 형식이 틀리면 null. */
        fun parseId(id: String, bytes: Long = 0): Recording? {
            val m = ID_RE.matchEntire(id) ?: return null
            val q = Quality.of(m.groupValues[1]) ?: return null
            val start = m.groupValues[2].toLongOrNull() ?: return null
            val end = m.groupValues[3].toLongOrNull() ?: return null
            if (end < start) return null
            val code = m.groupValues[4]
            if (q == Quality.HQ && code.isEmpty()) return null
            if (q == Quality.LQ && code.isNotEmpty()) return null
            val triggers = buildSet {
                if ('m' in code) add("motion")
                if ('s' in code) add("sound")
            }
            val evStart = m.groupValues[5].toLongOrNull() ?: 0L
            return Recording(q, start, end, bytes, triggers, evStart)
        }

        fun eventId(eventStartMs: Long) = "ev_$eventStartMs"

        fun dayDir(ms: Long): String = SimpleDateFormat("yyyyMMdd", Locale.US)
            .apply { timeZone = TimeZone.getTimeZone("UTC") }
            .format(Date(ms))
    }
}

/**
 * 녹화 목록(IFC-03). 시작할 때 폴더를 한 번 훑고, 이후에는 메모리에서 더하고 뺀다.
 * 여러 스레드(녹화, HTTP, 정리)에서 부르므로 동기화한다.
 */
class RecordingIndex(private val root: File) {
    private val lists = mapOf(Quality.LQ to ArrayList<Recording>(), Quality.HQ to ArrayList<Recording>())

    @Synchronized
    fun scan() {
        lists.values.forEach { it.clear() }
        for (q in Quality.entries) {
            val qDir = File(root, q.key)
            qDir.listFiles()?.forEach { day ->
                day.listFiles()?.forEach { f ->
                    if (f.name.endsWith(".part")) {
                        // 앱이 비정상 종료되어 닫히지 않은 파일. 재생할 수 없으므로 지운다.
                        f.delete()
                    } else if (f.name.endsWith(".mp4")) {
                        Recording.parseId(f.name.removeSuffix(".mp4"), f.length())?.let { lists.getValue(it.quality).add(it) }
                    }
                }
            }
            lists.getValue(q).sortBy { it.startMs }
        }
    }

    @Synchronized
    fun add(r: Recording) {
        val list = lists.getValue(r.quality)
        val pos = list.binarySearchBy(r.startMs) { it.startMs }.let { if (it < 0) -it - 1 else it }
        list.add(pos, r)
    }

    @Synchronized
    fun remove(r: Recording) {
        lists.getValue(r.quality).remove(r)
    }

    /** [fromMs, toMs]와 겹치는 녹화. */
    @Synchronized
    fun query(q: Quality, fromMs: Long, toMs: Long, limit: Int = 5_000): List<Recording> =
        lists.getValue(q).asSequence().filter { it.endMs >= fromMs && it.startMs <= toMs }.take(limit).toList()

    @Synchronized
    fun all(q: Quality): List<Recording> = ArrayList(lists.getValue(q))

    @Synchronized
    fun usedBytes(q: Quality): Long = lists.getValue(q).sumOf { it.bytes }

    @Synchronized
    fun oldestMs(q: Quality): Long? = lists.getValue(q).firstOrNull()?.startMs

    fun file(r: Recording): File = File(root, r.relativePath())

    @Synchronized
    fun find(id: String): Recording? {
        val parsed = Recording.parseId(id) ?: return null
        return lists.getValue(parsed.quality).firstOrNull { it.id == id }
    }
}

/**
 * 보관 정책(CAM-05, REC-06, REC-08, STO-04). 지울 녹화를 고른다(실제 삭제는 호출한 쪽).
 * - 저화질: [CamConfig.lqRetentionDays]보다 오래됐거나 [CamConfig.lqQuotaBytes]를 넘으면 오래된 것부터
 * - 고화질: 전체 한도에서 저화질 한도를 뺀 몫을 넘으면 오래된 것부터
 * - 기기 남은 공간이 [CamConfig.minFreeBytes]보다 작으면 화질과 상관없이 가장 오래된 것부터
 * 저화질 한도는 일수와 용량 둘 다 적용하고 먼저 걸리는 쪽으로 지운다(TBD-08 승인).
 */
object Retention {
    fun plan(
        lq: List<Recording>, hq: List<Recording>, cfg: CamConfig, nowMs: Long, deviceFreeBytes: Long,
    ): List<Recording> {
        val out = ArrayList<Recording>()
        val lqSorted = lq.sortedBy { it.startMs }.toMutableList()
        val hqSorted = hq.sortedBy { it.startMs }.toMutableList()

        val cutoff = nowMs - cfg.lqRetentionDays * 86_400_000L
        var lqUsed = lqSorted.sumOf { it.bytes }
        while (lqSorted.isNotEmpty() && (lqSorted[0].endMs < cutoff || lqUsed > cfg.lqQuotaBytes)) {
            val r = lqSorted.removeAt(0)
            lqUsed -= r.bytes
            out += r
        }

        var hqUsed = hqSorted.sumOf { it.bytes }
        while (hqSorted.isNotEmpty() && hqUsed > cfg.hqQuotaBytes) {
            val r = hqSorted.removeAt(0)
            hqUsed -= r.bytes
            out += r
        }

        // 지울 예정인 만큼 여유가 늘어난다. 넘침을 막기 위해 미리 비교한다.
        val freed = out.sumOf { it.bytes }
        var free = if (deviceFreeBytes > Long.MAX_VALUE - freed) Long.MAX_VALUE else deviceFreeBytes + freed
        while (free < cfg.minFreeBytes && (lqSorted.isNotEmpty() || hqSorted.isNotEmpty())) {
            val takeLq = hqSorted.isEmpty() ||
                (lqSorted.isNotEmpty() && lqSorted[0].startMs <= hqSorted[0].startMs)
            val r = if (takeLq) lqSorted.removeAt(0) else hqSorted.removeAt(0)
            free += r.bytes
            out += r
        }
        return out
    }
}
