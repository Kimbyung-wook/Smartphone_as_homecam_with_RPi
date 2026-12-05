package com.homecam.cam

import com.homecam.cam.core.AnnexB
import com.homecam.cam.core.Fmp4Writer
import com.homecam.cam.core.LiveFragmenter
import com.homecam.cam.core.Packet
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer

/** MP4 상자를 읽어 (종류, 시작 위치, 크기) 목록을 돌려준다. */
fun boxes(data: ByteArray, from: Int = 0, to: Int = data.size): List<Triple<String, Int, Int>> {
    val out = ArrayList<Triple<String, Int, Int>>()
    var i = from
    while (i + 8 <= to) {
        val size = ByteBuffer.wrap(data, i, 4).int
        val type = String(data, i + 4, 4, Charsets.US_ASCII)
        require(size >= 8 && i + size <= to) { "bad box $type at $i size $size" }
        out += Triple(type, i, size)
        i += size
    }
    require(i == to) { "trailing bytes" }
    return out
}

fun child(data: ByteArray, parent: Triple<String, Int, Int>, header: Int = 8) =
    boxes(data, parent.second + header, parent.second + parent.third)

class Fmp4Test {
    private val sps = byteArrayOf(0x67, 0x64, 0x00, 0x28, 0x11, 0x22)
    private val pps = byteArrayOf(0x68, 0x33, 0x44)
    private val asc = byteArrayOf(0x11, 0x88.toByte()) // AAC-LC 48kHz 모노
    private val writer = Fmp4Writer(848, 480, sps, pps, asc, 48_000, 1)

    @Test fun annexBToAvcc() {
        val annexB = byteArrayOf(0, 0, 0, 1, 0x67, 1, 2, 0, 0, 1, 0x68, 3, 0, 0, 0, 1, 0x65, 9, 9, 9)
        val nals = AnnexB.splitNals(annexB)
        assertEquals(3, nals.size)
        assertArrayEquals(byteArrayOf(0x65, 9, 9, 9), nals[2])
        assertArrayEquals(
            byteArrayOf(0, 0, 0, 3, 0x67, 1, 2, 0, 0, 0, 2, 0x68, 3, 0, 0, 0, 4, 0x65, 9, 9, 9),
            AnnexB.toAvcc(annexB),
        )
        assertArrayEquals(sps, Fmp4Writer.stripStartCode(byteArrayOf(0, 0, 0, 1) + sps))
    }

    @Test fun initSegmentStructure() {
        val init = writer.initSegment()
        val top = boxes(init)
        assertEquals(listOf("ftyp", "moov"), top.map { it.first })
        val moov = child(init, top[1])
        assertEquals(listOf("mvhd", "trak", "trak", "mvex"), moov.map { it.first })
        assertEquals(listOf("trex", "trex"), child(init, moov[3]).map { it.first })
        assertEquals("avc1.640028,mp4a.40.2", writer.codecs)
        // avcC 안에 SPS·PPS가 그대로 들어 있다.
        val s = String(init, Charsets.ISO_8859_1)
        assertTrue(s.contains("avcC"))
        assertTrue(s.contains(String(sps, Charsets.ISO_8859_1)))
        assertTrue(s.contains("esds"))
    }

    @Test fun fragmentOffsetsAreConsistent() {
        val samples = (0 until 30).map { Packet(true, 1_000_000L + it * 33_333L, ByteArray(100 + it), it == 0) }
        val frag = writer.fragment(true, samples, 1_000_000, 2_000_000)
        val top = boxes(frag)
        assertEquals(listOf("moof", "mdat"), top.map { it.first })
        assertEquals(8 + samples.sumOf { it.data.size }, top[1].third)
        val traf = child(frag, top[0]).single { it.first == "traf" }
        val trun = child(frag, traf).single { it.first == "trun" }
        val bb = ByteBuffer.wrap(frag, trun.second + 8, trun.third - 8)
        assertEquals(0x000701, bb.int)
        assertEquals(30, bb.int)
        // data_offset는 moof 시작에서 mdat 내용까지의 거리
        assertEquals(top[0].third + 8, bb.int)
        // 길이 합이 1초(90000)
        var total = 0L
        repeat(30) { total += bb.int; bb.int; bb.int }
        assertEquals(90_000L, total)
        val tfdt = child(frag, traf).single { it.first == "tfdt" }
        assertEquals(0L, ByteBuffer.wrap(frag, tfdt.second + 12, 8).long)
    }

    @Test fun liveFragmenterEmitsPerGopStartingWithKeyframe() {
        val out = ArrayList<Pair<ByteArray, Boolean>>()
        val lf = LiveFragmenter(writer, maxFragmentUs = 500_000) { d, k -> out += d to k }
        val start = byteArrayOf(0, 0, 0, 1, 0x65)
        // 첫 키프레임 전의 프레임과 음성은 버린다.
        lf.onPacket(Packet(true, 0, start + 1, false))
        lf.onPacket(Packet(false, 0, ByteArray(5), true))
        for (f in 1..75) {
            val us = f * 33_333L
            lf.onPacket(Packet(true, us, start + 2, f % 30 == 0))
            lf.onPacket(Packet(false, us, ByteArray(5), true))
        }
        // 키프레임 30, 60. 0.5초(15프레임)마다 끊으므로 30~44(키), 45~59, 60~74(키)가 끝났다.
        assertEquals(listOf(true, false, true), out.map { it.second })
        val top = boxes(out[0].first)
        assertEquals(listOf("moof", "mdat", "moof", "mdat"), top.map { it.first })
        // 영상 조각 하나가 0.5초(45000)를 넘지 않는다.
        val traf = child(out[1].first, top[0]).single { it.first == "traf" }
        val trun = child(out[1].first, traf).single { it.first == "trun" }
        val bb = ByteBuffer.wrap(out[1].first, trun.second + 12, trun.third - 12)
        val n = bb.int; bb.int
        var total = 0L
        repeat(n) { total += bb.int; bb.int; bb.int }
        assertTrue(total <= 45_000)
    }

    @Test fun liveFragmenterDefaultIsShortForLowLatency() {
        val out = ArrayList<Pair<ByteArray, Boolean>>()
        val lf = LiveFragmenter(writer) { d, k -> out += d to k }
        val start = byteArrayOf(0, 0, 0, 1, 0x65)
        for (f in 0..30) lf.onPacket(Packet(true, f * 33_333L, start + 2, f % 30 == 0))
        // 기본 0.1초: 3프레임씩 끊는다. 0~29가 10조각, 키프레임 조각은 첫 번째만.
        assertEquals(10, out.size)
        assertEquals(listOf(true) + List(9) { false }, out.map { it.second })
        for ((data, _) in out) {
            val top = boxes(data)
            val traf = child(data, top[0]).single { it.first == "traf" }
            val trun = child(data, traf).single { it.first == "trun" }
            val bb = ByteBuffer.wrap(data, trun.second + 12, trun.third - 12)
            val n = bb.int; bb.int
            var total = 0L
            repeat(n) { total += bb.int; bb.int; bb.int }
            assertTrue("fragment ${total}", total <= 9_000)
        }
    }

    @Test fun liveFragmenterKeepsAudioThatArrivesBeforeKeyframe() {
        val out = ArrayList<ByteArray>()
        val lf = LiveFragmenter(writer) { d, _ -> out += d }
        val frame = byteArrayOf(0, 0, 0, 1, 0x65, 1, 2)
        val aac = byteArrayOf(1, 2, 3, 4)
        // 영상 인코더가 늦어서, 키프레임(1.0초)보다 같은 시각대의 음성이 먼저 도착한다.
        lf.onPacket(Packet(false, 980_000, aac, true))   // 키프레임 앞: 버림
        lf.onPacket(Packet(false, 1_001_000, aac, true)) // 키프레임 뒤: 첫 조각에 들어가야 함
        lf.onPacket(Packet(false, 1_022_000, aac, true))
        for (f in 0..3) lf.onPacket(Packet(true, 1_000_000 + f * 33_333L, frame, f == 0))
        assertEquals(1, out.size)
        // 영상 moof+mdat 뒤에 음성 moof+mdat이 붙는다.
        val top = boxes(out[0])
        assertEquals(listOf("moof", "mdat", "moof", "mdat"), top.map { it.first })
        val traf = child(out[0], top[2]).single { it.first == "traf" }
        val trun = child(out[0], traf).single { it.first == "trun" }
        val n = ByteBuffer.wrap(out[0], trun.second + 12, 4).int
        assertEquals(2, n)
    }
}
