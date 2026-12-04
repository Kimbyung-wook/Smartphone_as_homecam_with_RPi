package com.homecam.cam.core

import java.io.File

/** MP4 파일 하나에 패킷을 쓰는 쪽. 안드로이드에서는 MediaMuxer, 시험에서는 가짜를 쓴다. */
interface SegmentOut {
    fun write(p: Packet)
    /** 닫고 파일 크기를 돌려준다. */
    fun close(): Long
}

/** 파일을 열 수 없으면(인코더 형식을 아직 모름 등) null. */
fun interface SegmentFactory {
    fun open(file: File, quality: Quality): SegmentOut?
}

/**
 * 두 화질 녹화(CAM-03, CAM-04, CAM-05, REC-01/02/03/04).
 * - 저화질: 항상 쓴다. [CamConfig.lqSegmentSeconds]가 지난 뒤 첫 키프레임에서 다음 파일로 넘어간다.
 * - 고화질: 사전 버퍼에 늘 담아 두다가, 이벤트가 시작되면 감지 [CamConfig.preBufferSeconds]초 전 키프레임부터 파일로 쓴다.
 * 쓰는 동안은 `.part` 이름을 쓰고, 닫을 때 시작·끝 시각이 들어간 이름으로 바꾼 뒤 색인에 넣는다.
 * 음성 패킷은 호출한 쪽이 [onLq]와 [onHq]에 모두 넘긴다.
 *
 * @param wallMs 패킷 시각(카메라 시계, 마이크로초)을 벽시계 밀리초로 바꾼다.
 */
class Recorder(
    private val root: File,
    private val index: RecordingIndex,
    private val factory: SegmentFactory,
    private val wallMs: (Long) -> Long,
    private val config: () -> CamConfig,
) {
    private val lqLock = Any()
    private val hqLock = Any()

    private val preBuffer = PreBuffer((config().preBufferSeconds + 2) * 1_000_000L)

    // 저화질 현재 파일
    private var lqOut: SegmentOut? = null
    private var lqPart: File? = null
    private var lqStartUs = 0L
    private var lqLastUs = 0L

    // 고화질 이벤트 파일
    private var hqOut: SegmentOut? = null
    private var hqPart: File? = null
    private var hqStartUs = 0L
    private var hqLastUs = 0L
    private var hqLastVideoUs = Long.MIN_VALUE
    private var eventActive = false
    private var triggers = HashSet<String>()
    private var eventStartMs = 0L

    @Volatile var hqRecording = false
        private set

    /** 저화질 영상·음성 패킷. */
    fun onLq(p: Packet) = synchronized(lqLock) {
        if (p.isVideo && p.isKey) {
            val out = lqOut
            val segUs = config().lqSegmentSeconds * 1_000_000L
            if (out == null) {
                openLq(p.ptsUs)
            } else if (p.ptsUs - lqStartUs >= segUs) {
                finishLq(p.ptsUs)
                openLq(p.ptsUs)
            }
        }
        val out = lqOut ?: return
        if (p.ptsUs < lqStartUs) return
        out.write(p)
        if (p.ptsUs > lqLastUs) lqLastUs = p.ptsUs
    }

    private fun openLq(startUs: Long) {
        val part = partFile(Quality.LQ, startUs)
        val out = factory.open(part, Quality.LQ) ?: return
        lqOut = out
        lqPart = part
        lqStartUs = startUs
        lqLastUs = startUs
    }

    private fun finishLq(endUs: Long) {
        val out = lqOut ?: return
        val part = lqPart!!
        lqOut = null
        lqPart = null
        finalize(out, part, Recording(Quality.LQ, wallMs(lqStartUs), wallMs(endUs), 0))
    }

    /** 고화질 영상·음성 패킷. */
    fun onHq(p: Packet) = synchronized(hqLock) {
        val cfg = config()
        preBuffer.setKeepUs((cfg.preBufferSeconds + 2) * 1_000_000L)
        preBuffer.add(p)
        if (!eventActive) return
        if (hqOut == null) {
            // 사전 버퍼가 비어 있던 경우(고화질이 막 켜짐 등): 첫 키프레임에서 파일을 연다.
            if (p.isVideo && p.isKey) openHq(listOf(p)) else return
            return
        }
        writeHq(p)
    }

    private fun writeHq(p: Packet) {
        val out = hqOut ?: return
        if (p.isVideo && p.ptsUs <= hqLastVideoUs) return // 사전 버퍼에서 이미 쓴 것
        if (p.ptsUs < hqStartUs) return
        out.write(p)
        if (p.isVideo) hqLastVideoUs = p.ptsUs
        if (p.ptsUs > hqLastUs) hqLastUs = p.ptsUs
    }

    private fun openHq(first: List<Packet>) {
        val startUs = first.first().ptsUs
        val part = partFile(Quality.HQ, startUs)
        val out = factory.open(part, Quality.HQ) ?: return
        hqOut = out
        hqPart = part
        hqStartUs = startUs
        hqLastUs = startUs
        hqLastVideoUs = Long.MIN_VALUE
        hqRecording = true
        first.forEach { writeHq(it) }
    }

    /**
     * 이벤트 시작(EventTracker에서 부름).
     * @param nowUs 감지 시각(카메라 시계)
     * @param startMs 감지 시각(벽시계). 이벤트 ID와 고화질 파일 이름에 들어간다.
     */
    fun startEvent(trigger: String, nowUs: Long, startMs: Long) = synchronized(hqLock) {
        if (eventActive) {
            triggers += trigger
            return
        }
        eventActive = true
        eventStartMs = startMs
        triggers = hashSetOf(trigger)
        val snap = preBuffer.snapshotFrom(nowUs - config().preBufferSeconds * 1_000_000L)
        if (snap.isNotEmpty()) openHq(snap)
    }

    fun addTrigger(trigger: String) = synchronized(hqLock) {
        if (eventActive) triggers += trigger
    }

    fun endEvent() = synchronized(hqLock) {
        if (!eventActive) return
        eventActive = false
        val out = hqOut
        val part = hqPart
        hqOut = null
        hqPart = null
        hqRecording = false
        if (out == null || part == null) return
        finalize(out, part, Recording(Quality.HQ, wallMs(hqStartUs), wallMs(hqLastUs), 0, triggers.toSet(), eventStartMs))
    }

    /** 고화질 인코더가 멈출 때(과열, 설정 변경) 사전 버퍼를 비운다. */
    fun resetHq() = synchronized(hqLock) {
        preBuffer.clear()
    }

    /** 모두 닫는다(서비스 종료, 파이프라인 재시작). */
    fun close() {
        synchronized(lqLock) { finishLq(lqLastUs) }
        endEvent()
        synchronized(hqLock) { preBuffer.clear() }
    }

    private fun partFile(q: Quality, startUs: Long): File {
        val day = Recording.dayDir(wallMs(startUs))
        val dir = File(root, "${q.key}/$day").apply { mkdirs() }
        return File(dir, "${q.key}_${wallMs(startUs)}.mp4.part")
    }

    private fun finalize(out: SegmentOut, part: File, r0: Recording) {
        val bytes = try { out.close() } catch (_: Exception) { -1L }
        if (bytes <= 0 || r0.endMs <= r0.startMs) {
            part.delete()
            return
        }
        val r = r0.copy(bytes = bytes)
        val dest = index.file(r)
        dest.parentFile?.mkdirs()
        if (part.renameTo(dest)) index.add(r.copy(bytes = dest.length())) else part.delete()
    }
}
