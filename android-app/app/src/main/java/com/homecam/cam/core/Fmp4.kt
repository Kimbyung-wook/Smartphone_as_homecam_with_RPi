package com.homecam.cam.core

import java.io.ByteArrayOutputStream
import java.io.DataOutputStream

/**
 * 실시간 영상용 조각 MP4(fMP4) 만들기(IFC-01). MediaMuxer는 조각 MP4를 못 만들어 직접 쓴다.
 * - 트랙 1: H.264 영상, 트랙 2: AAC 음성
 * - 브라우저 MSE(Media Source Extensions)에서 바로 재생할 수 있는 형식이다.
 */
class Fmp4Writer(
    val width: Int,
    val height: Int,
    private val sps: ByteArray,
    private val pps: ByteArray,
    private val audioConfig: ByteArray,
    val sampleRate: Int,
    private val channels: Int,
) {
    private var sequence = 0

    /** MSE `addSourceBuffer`에 넘길 코덱 문자열. 예: `avc1.640028,mp4a.40.2` */
    val codecs: String
        get() = "avc1.%02x%02x%02x,mp4a.40.2".format(sps[1].toInt() and 0xFF, sps[2].toInt() and 0xFF, sps[3].toInt() and 0xFF)

    val mime: String get() = "video/mp4; codecs=\"$codecs\""

    fun initSegment(): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(box("ftyp") {
            writeAscii("isom"); writeInt(0x200); writeAscii("isom"); writeAscii("iso6"); writeAscii("avc1"); writeAscii("mp41")
        })
        out.write(box("moov") {
            write(fullBox("mvhd", 0, 0) {
                writeInt(0); writeInt(0); writeInt(1000); writeInt(0)
                writeInt(0x00010000); writeShort(0x0100); writeShort(0); writeInt(0); writeInt(0)
                writeMatrix()
                repeat(6) { writeInt(0) }
                writeInt(3) // 다음 트랙 ID
            })
            write(videoTrak())
            write(audioTrak())
            write(box("mvex") {
                write(trex(VIDEO_TRACK))
                write(trex(AUDIO_TRACK))
            })
        })
        return out.toByteArray()
    }

    private fun trex(track: Int) = fullBox("trex", 0, 0) {
        writeInt(track); writeInt(1); writeInt(0); writeInt(0); writeInt(0)
    }

    private fun tkhd(track: Int, audio: Boolean) = fullBox("tkhd", 0, 0x3) {
        writeInt(0); writeInt(0); writeInt(track); writeInt(0); writeInt(0)
        writeInt(0); writeInt(0)
        writeShort(0); writeShort(if (audio) 1 else 0)
        writeShort(if (audio) 0x0100 else 0); writeShort(0)
        writeMatrix()
        writeInt(if (audio) 0 else width shl 16); writeInt(if (audio) 0 else height shl 16)
    }

    private fun mdhd(timescale: Int) = fullBox("mdhd", 0, 0) {
        writeInt(0); writeInt(0); writeInt(timescale); writeInt(0)
        writeShort(0x55C4) // 언어 "und"
        writeShort(0)
    }

    private fun hdlr(type: String, name: String) = fullBox("hdlr", 0, 0) {
        writeInt(0); writeAscii(type); writeInt(0); writeInt(0); writeInt(0)
        write(name.toByteArray()); writeByte(0)
    }

    private fun dinf() = box("dinf") {
        write(fullBox("dref", 0, 0) {
            writeInt(1)
            write(fullBox("url ", 0, 1) {})
        })
    }

    private fun emptyTables() = listOf(
        fullBox("stts", 0, 0) { writeInt(0) },
        fullBox("stsc", 0, 0) { writeInt(0) },
        fullBox("stsz", 0, 0) { writeInt(0); writeInt(0) },
        fullBox("stco", 0, 0) { writeInt(0) },
    )

    private fun videoTrak() = box("trak") {
        write(tkhd(VIDEO_TRACK, audio = false))
        write(box("mdia") {
            write(mdhd(VIDEO_TIMESCALE))
            write(hdlr("vide", "Video"))
            write(box("minf") {
                write(fullBox("vmhd", 0, 1) { writeShort(0); writeShort(0); writeShort(0); writeShort(0) })
                write(dinf())
                write(box("stbl") {
                    write(fullBox("stsd", 0, 0) {
                        writeInt(1)
                        write(box("avc1") {
                            repeat(6) { writeByte(0) }; writeShort(1)
                            writeShort(0); writeShort(0); repeat(3) { writeInt(0) }
                            writeShort(width); writeShort(height)
                            writeInt(0x00480000); writeInt(0x00480000); writeInt(0); writeShort(1)
                            repeat(32) { writeByte(0) }
                            writeShort(0x18); writeShort(-1)
                            write(box("avcC") {
                                writeByte(1); writeByte(sps[1].toInt()); writeByte(sps[2].toInt()); writeByte(sps[3].toInt())
                                writeByte(0xFF); writeByte(0xE1)
                                writeShort(sps.size); write(sps)
                                writeByte(1); writeShort(pps.size); write(pps)
                            })
                        })
                    })
                    emptyTables().forEach { write(it) }
                })
            })
        })
    }

    private fun audioTrak() = box("trak") {
        write(tkhd(AUDIO_TRACK, audio = true))
        write(box("mdia") {
            write(mdhd(sampleRate))
            write(hdlr("soun", "Sound"))
            write(box("minf") {
                write(fullBox("smhd", 0, 0) { writeShort(0); writeShort(0) })
                write(dinf())
                write(box("stbl") {
                    write(fullBox("stsd", 0, 0) {
                        writeInt(1)
                        write(box("mp4a") {
                            repeat(6) { writeByte(0) }; writeShort(1)
                            writeInt(0); writeInt(0)
                            writeShort(channels); writeShort(16); writeShort(0); writeShort(0)
                            writeInt(sampleRate shl 16)
                            write(esds())
                        })
                    })
                    emptyTables().forEach { write(it) }
                })
            })
        })
    }

    private fun esds() = fullBox("esds", 0, 0) {
        val dsi = descriptor(0x05, audioConfig)
        val dcd = descriptor(0x04, ByteArrayOutputStream().also { b ->
            DataOutputStream(b).apply {
                writeByte(0x40); writeByte(0x15) // AAC, 음성 스트림
                writeByte(0); writeShort(0) // 버퍼 크기
                writeInt(128_000); writeInt(96_000)
                write(dsi)
            }
        }.toByteArray())
        val sl = descriptor(0x06, byteArrayOf(0x02))
        write(descriptor(0x03, ByteArrayOutputStream().also { b ->
            DataOutputStream(b).apply { writeShort(AUDIO_TRACK); writeByte(0); write(dcd); write(sl) }
        }.toByteArray()))
    }

    private fun descriptor(tag: Int, body: ByteArray): ByteArray {
        val b = ByteArrayOutputStream()
        b.write(tag)
        // 길이는 4바이트 가변 길이 형식으로 쓴다(브라우저 호환성이 가장 좋다).
        val n = body.size
        b.write(0x80 or ((n ushr 21) and 0x7F)); b.write(0x80 or ((n ushr 14) and 0x7F))
        b.write(0x80 or ((n ushr 7) and 0x7F)); b.write(n and 0x7F)
        b.write(body)
        return b.toByteArray()
    }

    /**
     * 한 트랙의 조각(moof+mdat)을 만든다.
     * @param samples 시각 순서의 표본. 영상은 AVCC 형식이어야 한다.
     * @param originUs 스트림 기준 시각. 모든 트랙이 같은 값을 써야 영상과 소리가 맞는다.
     * @param endUs 마지막 표본이 끝나는 시각(다음 조각의 첫 표본 시각). 모르면 null.
     */
    fun fragment(video: Boolean, samples: List<Packet>, originUs: Long, endUs: Long?): ByteArray {
        require(samples.isNotEmpty())
        val track = if (video) VIDEO_TRACK else AUDIO_TRACK
        val timescale = if (video) VIDEO_TIMESCALE else sampleRate
        fun ts(us: Long) = (us - originUs) * timescale / 1_000_000L
        val defaultDur = if (video) VIDEO_TIMESCALE / 30L else 1024L
        val durations = LongArray(samples.size) { i ->
            val next = if (i + 1 < samples.size) ts(samples[i + 1].ptsUs) else endUs?.let { ts(it) }
            val d = if (next != null) next - ts(samples[i].ptsUs) else defaultDur
            if (d > 0) d else defaultDur
        }
        sequence++
        val trunSize = 12 + 8 + samples.size * 12
        val tfhdSize = 16
        val tfdtSize = 20
        val trafSize = 8 + tfhdSize + tfdtSize + trunSize
        val mfhdSize = 16
        val moofSize = 8 + mfhdSize + trafSize
        val dataOffset = moofSize + 8

        val out = ByteArrayOutputStream()
        val d = DataOutputStream(out)
        d.writeInt(moofSize); d.writeAscii("moof")
        d.writeInt(mfhdSize); d.writeAscii("mfhd"); d.writeInt(0); d.writeInt(sequence)
        d.writeInt(trafSize); d.writeAscii("traf")
        d.writeInt(tfhdSize); d.writeAscii("tfhd"); d.writeInt(0x020000); d.writeInt(track)
        d.writeInt(tfdtSize); d.writeAscii("tfdt"); d.writeInt(0x01000000); d.writeLong(maxOf(0L, ts(samples[0].ptsUs)))
        d.writeInt(trunSize); d.writeAscii("trun"); d.writeInt(0x000701); d.writeInt(samples.size); d.writeInt(dataOffset)
        for (i in samples.indices) {
            val s = samples[i]
            d.writeInt(durations[i].toInt())
            d.writeInt(s.data.size)
            d.writeInt(
                when {
                    !video -> 0x02000000
                    s.isKey -> 0x02000000
                    else -> 0x01010000
                },
            )
        }
        d.writeInt(8 + samples.sumOf { it.data.size }); d.writeAscii("mdat")
        samples.forEach { d.write(it.data) }
        d.flush()
        return out.toByteArray()
    }

    companion object {
        const val VIDEO_TRACK = 1
        const val AUDIO_TRACK = 2
        const val VIDEO_TIMESCALE = 90_000

        private fun DataOutputStream.writeAscii(s: String) = write(s.toByteArray(Charsets.US_ASCII))

        private fun DataOutputStream.writeMatrix() {
            writeInt(0x00010000); writeInt(0); writeInt(0)
            writeInt(0); writeInt(0x00010000); writeInt(0)
            writeInt(0); writeInt(0); writeInt(0x40000000)
        }

        fun box(type: String, body: DataOutputStream.() -> Unit): ByteArray {
            val b = ByteArrayOutputStream()
            DataOutputStream(b).body()
            val payload = b.toByteArray()
            val out = ByteArrayOutputStream(payload.size + 8)
            DataOutputStream(out).apply { writeInt(payload.size + 8); writeAscii(type); write(payload) }
            return out.toByteArray()
        }

        fun fullBox(type: String, version: Int, flags: Int, body: DataOutputStream.() -> Unit): ByteArray =
            box(type) { writeInt((version shl 24) or (flags and 0xFFFFFF)); body() }

        /** 인코더의 csd-0(SPS)·csd-1(PPS)은 시작 코드가 붙어 있다. 떼어낸 NAL을 돌려준다. */
        fun stripStartCode(csd: ByteArray): ByteArray = AnnexB.splitNals(csd).firstOrNull() ?: csd
    }
}

/**
 * 실시간 스트림 하나(화질 하나). 패킷을 받아 조각(moof+mdat)을 만들어 [onFragment]로 내보낸다.
 * - 키프레임에서 항상 새 조각을 시작하고, 키프레임 사이에서도 [maxFragmentUs](기본 0.5초)마다 끊는다.
 *   조각이 짧을수록 시청 지연이 줄어든다(VIEW-03).
 * - [onFragment]의 두 번째 인자는 조각이 키프레임으로 시작하는지다. 새 시청자는 [initSegment]를 받고,
 *   키프레임으로 시작하는 조각부터 받아야 한다.
 */
class LiveFragmenter(
    private val writer: Fmp4Writer,
    /** 조각 최대 길이. 짧을수록 실시간 지연이 준다(조각이 다 차야 보내므로). 기본 0.1초(30fps에서 3프레임). */
    private val maxFragmentUs: Long = 100_000,
    private val onFragment: (ByteArray, Boolean) -> Unit,
) {
    private val video = ArrayList<Packet>()
    private val audio = ArrayList<Packet>()
    @Volatile private var originUs = Long.MIN_VALUE
    private var started = false
    /** tfdt 0에 해당하는 영상 pts(µs). 첫 키프레임 전에는 null. 조각 시각(µs) = pts − 이 값 */
    val originPtsUs: Long? get() = originUs.takeIf { it != Long.MIN_VALUE }

    val initSegment: ByteArray by lazy { writer.initSegment() }
    val mime: String get() = writer.mime

    @Synchronized
    fun onPacket(p: Packet) {
        if (p.isVideo) {
            if (p.isKey) {
                if (started) flush(p.ptsUs)
                else audio.removeAll { it.ptsUs < p.ptsUs } // 키프레임 전에 미리 온 음성 중 키프레임 앞 것은 버린다
                started = true
                if (originUs == Long.MIN_VALUE) originUs = p.ptsUs
            } else if (started && video.isNotEmpty()) {
                // 이 프레임까지 넣으면 조각 길이가 한 프레임 더 늘어난다. 그러면 한도를 넘을 때 여기서 끊는다.
                val interval = p.ptsUs - video.last().ptsUs
                if (p.ptsUs - video[0].ptsUs + interval > maxFragmentUs) flush(p.ptsUs)
            }
            if (started) video += Packet(true, p.ptsUs, AnnexB.toAvcc(p.data), p.isKey)
        } else if (started) {
            if (p.ptsUs >= originUs) audio += p
        } else {
            // 시작 전: 영상 인코더가 음성보다 늦게 나오므로, 키프레임보다 먼저 도착하는 같은 시각의 음성을 잠시 들고 있는다.
            audio += p
            while (audio.size > 1 && p.ptsUs - audio[0].ptsUs > PRE_AUDIO_US) audio.removeAt(0)
        }
    }

    /** 모아 둔 것을 버리고 다음 키프레임부터 다시 시작한다(시청자가 없을 때). 시각 기준은 유지한다. */
    @Synchronized
    fun reset() {
        video.clear()
        audio.clear()
        started = false
    }

    private companion object {
        /** 시작 전에 들고 있는 음성 길이 */
        const val PRE_AUDIO_US = 2_000_000L
    }

    private fun flush(nextUs: Long) {
        if (video.isNotEmpty()) {
            val key = video[0].isKey
            val frag = writer.fragment(true, video.toList(), originUs, nextUs)
            video.clear()
            val a = audio.filter { it.ptsUs < nextUs }
            audio.removeAll(a.toSet())
            val audioFrag = if (a.isNotEmpty()) writer.fragment(false, a, originUs, null) else null
            onFragment(if (audioFrag != null) frag + audioFrag else frag, key)
        }
    }
}
