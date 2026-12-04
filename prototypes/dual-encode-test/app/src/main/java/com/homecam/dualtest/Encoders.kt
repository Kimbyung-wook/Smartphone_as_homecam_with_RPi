package com.homecam.dualtest

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import android.media.MediaRecorder
import android.util.Log
import android.view.Surface
import java.nio.ByteBuffer

private const val TAG = "DualEncode"

/**
 * MP4 파일 하나. 영상 트랙과 음성 트랙이 모두 준비되면 시작한다.
 * MediaMuxer는 스레드 안전하지 않으므로 모든 접근을 동기화한다.
 */
class TrackMuxer(path: String) {
    private val muxer = MediaMuxer(path, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
    private var videoTrack = -1
    private var audioTrack = -1
    private var started = false
    private var sawKeyFrame = false

    var bytesWritten = 0L
        private set

    @Synchronized
    fun setVideoFormat(format: MediaFormat) {
        if (videoTrack < 0) videoTrack = muxer.addTrack(format)
        maybeStart()
    }

    @Synchronized
    fun setAudioFormat(format: MediaFormat) {
        if (audioTrack < 0) audioTrack = muxer.addTrack(format)
        maybeStart()
    }

    private fun maybeStart() {
        if (!started && videoTrack >= 0 && audioTrack >= 0) {
            muxer.start()
            started = true
        }
    }

    @Synchronized
    fun writeVideo(buf: ByteBuffer, info: MediaCodec.BufferInfo) {
        if (!started) return
        // 시작 직후에는 키프레임부터 기록해야 재생이 깨지지 않는다.
        if (!sawKeyFrame) {
            if (info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME == 0) return
            sawKeyFrame = true
        }
        write(videoTrack, buf, info)
    }

    @Synchronized
    fun writeAudio(buf: ByteBuffer, info: MediaCodec.BufferInfo) {
        if (!started || !sawKeyFrame) return
        write(audioTrack, buf, info)
    }

    private fun write(track: Int, buf: ByteBuffer, info: MediaCodec.BufferInfo) {
        buf.position(info.offset)
        buf.limit(info.offset + info.size)
        muxer.writeSampleData(track, buf, info)
        bytesWritten += info.size
    }

    @Synchronized
    fun close() {
        try {
            if (started) muxer.stop()
        } catch (e: Exception) {
            Log.w(TAG, "muxer stop failed", e)
        }
        muxer.release()
        started = false
    }
}

/** 카메라 Surface 입력을 받는 H.264 하드웨어 인코더 하나. */
class VideoEncoder(
    val label: String,
    val width: Int,
    val height: Int,
    bitrate: Int,
    fps: Int,
    private val out: TrackMuxer,
) {
    private val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
    val surface: Surface
    val codecName: String get() = codec.name
    val isHardware: Boolean get() = codec.codecInfo.isHardwareAccelerated

    @Volatile var frames = 0L
        private set
    @Volatile var error: String? = null
        private set

    private val thread: Thread

    init {
        val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_FRAME_RATE, fps)
            // 키프레임 1초 간격: 이벤트 앞 구간(REC-04)을 잘라 쓰기 쉽게 한다.
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
        }
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        surface = codec.createInputSurface()
        codec.start()
        thread = Thread({ drain() }, "enc-$label").apply { start() }
    }

    private fun drain() {
        val info = MediaCodec.BufferInfo()
        try {
            while (true) {
                val idx = codec.dequeueOutputBuffer(info, 10_000)
                when {
                    idx == MediaCodec.INFO_TRY_AGAIN_LATER -> Unit
                    idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> out.setVideoFormat(codec.outputFormat)
                    idx >= 0 -> {
                        val buf = codec.getOutputBuffer(idx)
                        val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                        if (buf != null && !isConfig && info.size > 0) {
                            out.writeVideo(buf, info)
                            frames++
                        }
                        codec.releaseOutputBuffer(idx, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return
                    }
                }
            }
        } catch (e: Exception) {
            error = e.toString()
            Log.e(TAG, "$label encoder failed", e)
        }
    }

    fun stop() {
        try {
            codec.signalEndOfInputStream()
        } catch (e: Exception) {
            Log.w(TAG, "$label signalEndOfInputStream failed", e)
        }
        thread.join(3_000)
        try {
            codec.stop()
        } catch (e: Exception) {
            Log.w(TAG, "$label codec stop failed", e)
        }
        codec.release()
        surface.release()
    }
}

/**
 * 마이크 한 개를 AAC로 한 번만 인코딩하고, 결과를 두 파일(저화질/고화질)에 함께 기록한다.
 * @param clockUs 카메라 타임스탬프와 같은 기준의 현재 시각(마이크로초)
 */
@SuppressLint("MissingPermission")
class AudioCapture(
    private val outs: List<TrackMuxer>,
    private val clockUs: () -> Long,
) {
    private val sampleRate = 48_000
    private val record: AudioRecord
    private val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)

    @Volatile var frames = 0L
        private set
    @Volatile var error: String? = null
        private set
    @Volatile private var stopping = false
    private val thread: Thread

    init {
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
        )
        record = AudioRecord(
            MediaRecorder.AudioSource.CAMCORDER,
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            maxOf(minBuf, 8_192) * 2,
        )
        val format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, sampleRate, 1).apply {
            setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
            setInteger(MediaFormat.KEY_BIT_RATE, 96_000)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16_384)
        }
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        codec.start()
        record.startRecording()
        thread = Thread({ loop() }, "audio").apply { start() }
    }

    private fun loop() {
        val info = MediaCodec.BufferInfo()
        val startUs = clockUs()
        var samples = 0L
        var eosSent = false
        try {
            while (true) {
                if (!eosSent) {
                    val inIdx = codec.dequeueInputBuffer(10_000)
                    if (inIdx >= 0) {
                        val inBuf = codec.getInputBuffer(inIdx)!!
                        inBuf.clear()
                        val n = record.read(inBuf, inBuf.capacity())
                        val size = if (n > 0) n else 0
                        // 샘플 수로 시각을 계산해 항상 증가하도록 한다.
                        val pts = startUs + samples * 1_000_000L / sampleRate
                        samples += size / 2
                        val flags = if (stopping) MediaCodec.BUFFER_FLAG_END_OF_STREAM else 0
                        codec.queueInputBuffer(inIdx, 0, size, pts, flags)
                        if (stopping) eosSent = true
                    }
                }
                // 출력은 쌓인 만큼 모두 꺼낸다.
                while (true) {
                    val outIdx = codec.dequeueOutputBuffer(info, if (eosSent) 10_000 else 0)
                    if (outIdx == MediaCodec.INFO_TRY_AGAIN_LATER) break
                    if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                        val f = codec.outputFormat
                        outs.forEach { it.setAudioFormat(f) }
                        continue
                    }
                    if (outIdx < 0) continue
                    val buf = codec.getOutputBuffer(outIdx)
                    val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    if (buf != null && !isConfig && info.size > 0) {
                        outs.forEach { it.writeAudio(buf, info) }
                        frames++
                    }
                    codec.releaseOutputBuffer(outIdx, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return
                }
            }
        } catch (e: Exception) {
            error = e.toString()
            Log.e(TAG, "audio failed", e)
        }
    }

    fun stop() {
        stopping = true
        thread.join(3_000)
        try {
            record.stop()
        } catch (e: Exception) {
            Log.w(TAG, "record stop failed", e)
        }
        record.release()
        try {
            codec.stop()
        } catch (e: Exception) {
            Log.w(TAG, "audio codec stop failed", e)
        }
        codec.release()
    }
}
