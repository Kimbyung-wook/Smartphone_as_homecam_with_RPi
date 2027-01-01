package com.homecam.cam.media

import android.media.MediaFormat
import com.homecam.cam.core.Fmp4Writer
import com.homecam.cam.core.LiveFragmenter
import com.homecam.cam.core.Packet
import com.homecam.cam.http.Broadcast
import com.homecam.cam.http.LiveSource

/**
 * 화질 하나의 실시간 스트림(IFC-01). 인코더 형식을 받은 뒤에 만든다.
 * 시청자가 없어도 GOP 하나만 들고 있으므로 부담이 작다.
 */
class LiveHub(
    videoFormat: MediaFormat,
    audioFormat: MediaFormat,
    /** 새 시청자가 붙으면 인코더에 키프레임을 요청한다. 다음 정기 키프레임(최대 1초)을 기다리지 않게 한다. */
    requestKeyFrame: () -> Unit = {},
) : LiveSource {
    private val writer = Fmp4Writer(
        width = videoFormat.getInteger(MediaFormat.KEY_WIDTH),
        height = videoFormat.getInteger(MediaFormat.KEY_HEIGHT),
        sps = Fmp4Writer.stripStartCode(videoFormat.bytes("csd-0")),
        pps = Fmp4Writer.stripStartCode(videoFormat.bytes("csd-1")),
        audioConfig = audioFormat.bytes("csd-0"),
        sampleRate = audioFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE),
        channels = audioFormat.getInteger(MediaFormat.KEY_CHANNEL_COUNT),
    )
    // 조각 하나가 약 0.1초(LiveFragmenter 기본값). 8초 넘게 밀리는 시청자는 끊는다.
    override val fragments = Broadcast(queueSize = 80, onSubscribe = requestKeyFrame)
    private val fragmenter = LiveFragmenter(writer) { data, key -> fragments.publish(data, key) }

    override val mime: String get() = writer.mime
    override val init: ByteArray get() = fragmenter.initSegment
    /** 이 실시간 스트림의 tfdt 0에 해당하는 영상 pts(µs, IFC-02 호흡 `wave.end_media_us`) */
    val originPtsUs: Long? get() = fragmenter.originPtsUs

    fun onPacket(p: Packet) {
        // 시청자가 없으면 조각을 만들지 않는다(CPU 절약). 새 시청자는 키프레임부터 받는다(붙을 때 요청한 키프레임).
        if (fragments.count == 0) {
            if (p.isVideo && p.isKey) fragmenter.reset()
            return
        }
        fragmenter.onPacket(p)
    }

    companion object {
        private fun MediaFormat.bytes(key: String): ByteArray {
            val b = getByteBuffer(key) ?: throw IllegalStateException("missing_$key")
            val d = b.duplicate()
            d.position(0)
            return ByteArray(d.remaining()).also { d.get(it) }
        }
    }
}
