package com.homecam.cam

import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.Packet
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recorder
import com.homecam.cam.core.RecordingIndex
import com.homecam.cam.core.SegmentFactory
import com.homecam.cam.core.SegmentOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** MediaMuxer 대신 받은 패킷을 기록만 하는 가짜. */
class FakeOut(private val file: File) : SegmentOut {
    val packets = ArrayList<Packet>()
    override fun write(p: Packet) { packets += p }
    override fun close(): Long {
        file.writeBytes(ByteArray(packets.size))
        return packets.size.toLong()
    }
}

class RecorderTest {
    private val base = 1_733_300_000_000L // 벽시계 기준(ms)
    private val root = Files.createTempDirectory("rec").toFile()
    private val index = RecordingIndex(root)
    private val opened = ArrayList<Pair<Quality, FakeOut>>()
    private var cfg = CamConfig(lqSegmentSeconds = 60, preBufferSeconds = 5)
    private val rec = Recorder(root, index, SegmentFactory { f, q -> FakeOut(f).also { opened += q to it } },
        { us -> base + us / 1000 }, { cfg })

    /** 30fps 영상과 약 47Hz 음성을 [fromS]~[toS]초 동안 넣는다. 키프레임 1초 간격. */
    private fun feed(fromS: Double, toS: Double, hq: Boolean = true, onTime: ((Long) -> Unit)? = null) {
        var f = (fromS * 30).toLong()
        while (f < toS * 30) {
            val us = f * 1_000_000 / 30
            val v = Packet(true, us, ByteArray(10), f % 30 == 0L)
            val a = Packet(false, us + 5_000, ByteArray(3), true)
            rec.onLq(v); rec.onLq(a)
            if (hq) { rec.onHq(Packet(true, us, ByteArray(40), v.isKey)); rec.onHq(a) }
            onTime?.invoke(us)
            f++
        }
    }

    @Test fun lqSplitsAtKeyframeAfterSegmentLength() {
        feed(0.0, 150.0)
        rec.close()
        val lq = index.all(Quality.LQ)
        assertEquals(3, lq.size)
        assertEquals(listOf(base, base + 60_000, base + 120_000), lq.map { it.startMs })
        assertEquals(base + 60_000, lq[0].endMs)
        assertTrue(lq.all { index.file(it).exists() })
        // 각 파일은 키프레임으로 시작한다.
        assertTrue(opened.filter { it.first == Quality.LQ }.all { it.second.packets.first().let { p -> p.isVideo && p.isKey } })
        assertTrue(root.walk().none { it.name.endsWith(".part") })
    }

    @Test fun hqEventIncludesPreBufferFromKeyframe() {
        feed(0.0, 20.0)
        rec.startEvent("motion", 17_300_000, base + 17_300) // 감지 17.3초 → 12.3초 이전 키프레임(12초)부터
        feed(20.0, 25.0)
        rec.addTrigger("sound")
        rec.endEvent()
        val hq = index.all(Quality.HQ).single()
        assertEquals(base + 12_000, hq.startMs)
        assertEquals(setOf("motion", "sound"), hq.triggers)
        assertEquals("ev_${base + 17_300}", hq.eventId)
        val out = opened.single { it.first == Quality.HQ }.second
        val video = out.packets.filter { it.isVideo }
        assertTrue(video.first().isKey)
        assertEquals(12_000_000, video.first().ptsUs)
        // 중복 없이 시각 순서대로
        assertEquals(video.map { it.ptsUs }.distinct(), video.map { it.ptsUs })
        assertEquals((25 - 12) * 30, video.size)
    }

    @Test fun hqEventWithoutPreBufferStartsAtNextKeyframe() {
        rec.startEvent("sound", 0, base)
        feed(0.5, 3.0)
        rec.endEvent()
        val out = opened.single { it.first == Quality.HQ }.second
        assertEquals(1_000_000, out.packets.first { it.isVideo }.ptsUs)
        assertEquals(1, index.all(Quality.HQ).size)
    }

    @Test fun hqEventWithNoVideoLeavesNothing() {
        rec.startEvent("motion", 0, base)
        rec.endEvent()
        assertEquals(0, index.all(Quality.HQ).size)
    }
}
