package com.homecam.cam.media

import android.media.MediaCodec
import android.media.MediaFormat
import android.media.MediaMuxer
import android.util.Log
import com.homecam.cam.core.Packet
import com.homecam.cam.core.SegmentOut
import java.io.File
import java.nio.ByteBuffer

/**
 * MediaMuxer로 MP4 파일 하나를 쓴다. 영상·음성 형식을 처음부터 알고 열기 때문에 바로 시작한다.
 * 첫 영상은 키프레임이어야 하고, 그 전의 음성은 버린다(재생이 깨지지 않게).
 */
class MuxerSegment(file: File, videoFormat: MediaFormat, audioFormat: MediaFormat) : SegmentOut {
    private val muxer = MediaMuxer(file.path, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
    private val videoTrack = muxer.addTrack(videoFormat)
    private val audioTrack = muxer.addTrack(audioFormat)
    private val info = MediaCodec.BufferInfo()
    private var sawKey = false
    private var firstUs = Long.MIN_VALUE
    private var bytes = 0L
    private val file = file

    init {
        muxer.start()
    }

    override fun write(p: Packet) {
        if (p.isVideo && !sawKey) {
            if (!p.isKey) return
            sawKey = true
            firstUs = p.ptsUs
        }
        if (!sawKey) return
        if (!p.isVideo && p.ptsUs < firstUs) return
        info.set(0, p.data.size, p.ptsUs, if (p.isVideo && p.isKey) MediaCodec.BUFFER_FLAG_KEY_FRAME else 0)
        try {
            muxer.writeSampleData(if (p.isVideo) videoTrack else audioTrack, ByteBuffer.wrap(p.data), info)
            bytes += p.data.size
        } catch (e: Exception) {
            Log.w("HomecamMux", "write failed", e)
        }
    }

    override fun close(): Long {
        try {
            if (sawKey) muxer.stop()
        } catch (e: Exception) {
            Log.w("HomecamMux", "stop failed", e)
            muxer.release()
            return -1
        }
        muxer.release()
        return if (sawKey) file.length() else -1
    }
}
