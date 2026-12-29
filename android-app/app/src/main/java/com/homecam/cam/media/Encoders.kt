package com.homecam.cam.media

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.Surface
import com.homecam.cam.core.Packet
import com.homecam.cam.core.PacketSink
import com.homecam.cam.core.PtsClock
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

private const val TAG = "HomecamEnc"

/** 하드웨어 코덱인지. API 29부터는 Android가 알려 주고, 9에서는 이름으로 판정한다([com.homecam.cam.core.Codecs]) */
fun isHardwareCodec(info: MediaCodecInfo): Boolean =
    if (Build.VERSION.SDK_INT >= 29) info.isHardwareAccelerated
    else !com.homecam.cam.core.Codecs.isSoftwareName(info.name)

/**
 * 카메라 Surface 입력을 받는 H.264 하드웨어 인코더 하나(CAM-03). 시험 앱의 구조를 그대로 따른다.
 * 출력은 복사한 [Packet]으로 [sink]에 넘긴다.
 */
class VideoEncoder(
    val label: String,
    val width: Int,
    val height: Int,
    bitrate: Int,
    fps: Int,
    private val sink: PacketSink,
    /** 원하는 H.264 프로파일(앞에서부터 지원하는 것을 쓴다). 비우면 인코더 기본값. */
    profiles: List<Int> = emptyList(),
) {
    private val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
    val surface: Surface
    val codecName: String get() = codec.name
    val isHardware: Boolean get() = isHardwareCodec(codec.codecInfo)

    /** 인코더가 알려 준 출력 형식(csd-0/csd-1 포함). 첫 출력 전에는 null. */
    @Volatile var outputFormat: MediaFormat? = null
        private set
    @Volatile var frames = 0L
        private set
    /** 지금까지 내보낸 영상 바이트(실제 비트레이트 진단, IFC-05 `enc_diag`) */
    @Volatile var bytes = 0L
        private set
    @Volatile var error: String? = null
        private set
    var onFormat: ((MediaFormat) -> Unit)? = null

    private val thread: Thread
    /** 실제로 쓴 비트레이트 방식(로그용) */
    var bitrateMode = "default"
        private set

    init {
        fun buildFormat(cbr: Boolean) = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_FRAME_RATE, fps)
            // 키프레임 1초 간격: 사전 버퍼(REC-04), 저화질 분할, 실시간 조각을 키프레임에서 자른다.
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
            // B프레임을 쓰지 않는다. 브라우저 MSE·WebRTC 재생이 안정적이고 지연이 준다.
            // 이 키는 Android 10(API 29)부터 있다. 9에서는 넣지 않고, 출력에서 B프레임(시각 역전)이 보이면 로그로 알린다([drain])
            if (Build.VERSION.SDK_INT >= 29) setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
            // 고정 비트레이트(CBR)를 요청한다. 기본 방식에서 Exynos 인코더는 저화질 0.5Mbps 설정이 실제 약 1.24Mbps,
            // 고화질 4Mbps가 약 4.8Mbps로 나왔다(대부분 P프레임). 녹화 용량 계산(REC-08)이 설정 비트레이트 기준이다.
            // 이 인코더는 지원 목록에 CBR을 적지 않으므로, 지원 여부와 관계없이 넣어 보고 configure가 거절하면 빼고 다시 한다.
            if (cbr) setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR)
            val caps = codec.codecInfo.getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC).profileLevels
            for (want in profiles) {
                val match = caps.filter { it.profile == want }.maxByOrNull { it.level } ?: continue
                setInteger(MediaFormat.KEY_PROFILE, match.profile)
                setInteger(MediaFormat.KEY_LEVEL, match.level)
                break
            }
        }
        bitrateMode = try {
            codec.configure(buildFormat(cbr = true), null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            "cbr"
        } catch (e: Exception) {
            Log.w(TAG, "$label CBR refused, using default rate control")
            codec.reset()
            // removeKey는 API 29부터 있어, CBR을 뺀 형식을 새로 만든다
            codec.configure(buildFormat(cbr = false), null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            "default"
        }
        surface = codec.createInputSurface()
        codec.start()
        thread = Thread({ drain() }, "enc-$label").apply { start() }
        Log.i(TAG, "$label encoder ${codec.name} ${width}x$height ${bitrate / 1000}kbps $bitrateMode")
    }

    private var lastOutPtsUs = Long.MIN_VALUE
    /** 출력에서 B프레임(시각 역전)을 본 적이 있는지(진단용) */
    @Volatile var bFramesSeen = false
        private set
    @Volatile private var lastKeyRequestMs = 0L
    @Volatile private var lastKeyOutMs = 0L
    /** 마지막 키프레임의 시각(µs). 아직 없으면 MIN_VALUE */
    private var lastKeyPtsUs = Long.MIN_VALUE
    /** [takeMaxKeyIntervalUs] 이후 본 가장 긴 키프레임 간격(µs) */
    @Volatile private var maxKeyIntervalUs = 0L
    private var lastWatchRequestMs = 0L

    /** 지난번 부른 뒤로 본 가장 긴 키프레임 간격(µs, 진단용)을 돌려주고 0으로 되돌린다. 없으면 0 */
    fun takeMaxKeyIntervalUs(): Long {
        val v = maxKeyIntervalUs
        maxKeyIntervalUs = 0
        return v
    }

    /**
     * 다음 프레임을 키프레임으로 만들게 한다(새 실시간 시청자가 바로 볼 수 있게).
     * 0.5초 안에 다시 부르면 무시한다. 정기 키프레임(1초 간격)이 0.2초 안에 나올 때도 요청하지 않는다
     * (키프레임이 0.1초 간격으로 두 번 나오지 않게).
     */
    fun requestKeyFrame() {
        val now = SystemClock.elapsedRealtime()
        if (now - lastKeyRequestMs < 500) return
        if (now - lastKeyOutMs in 800..1_100) return
        lastKeyRequestMs = now
        try {
            codec.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) })
        } catch (e: IllegalStateException) {
            Log.w(TAG, "key frame request failed: $label")
        }
    }

    /**
     * 키프레임 간격을 시각으로 약 1초 안에 둔다(야간 모드의 가변 fps 대비).
     * KEY_I_FRAME_INTERVAL(1초)을 프레임 수(설정 fps × 1)로 세는 인코더는 실제 fps가 내려가면 간격이 길어진다.
     * 그러면 사전 버퍼·저화질 분할·실시간 첫 화면이 늦어지므로, 마지막 키프레임에서 1초가 지났는데 키프레임이 아니면
     * 다음 프레임을 키프레임으로 요청한다. 고정 fps에서는 정기 키프레임이 먼저 나오므로 요청하지 않는다.
     */
    private fun watchKeyInterval(ptsUs: Long, key: Boolean) {
        if (key) {
            if (lastKeyPtsUs != Long.MIN_VALUE) maxKeyIntervalUs = maxOf(maxKeyIntervalUs, ptsUs - lastKeyPtsUs)
            lastKeyPtsUs = ptsUs
            return
        }
        if (lastKeyPtsUs == Long.MIN_VALUE) return
        val gap = ptsUs - lastKeyPtsUs
        maxKeyIntervalUs = maxOf(maxKeyIntervalUs, gap)
        val now = SystemClock.elapsedRealtime()
        if (gap >= KEY_MAX_US && now - lastWatchRequestMs >= 500) {
            lastWatchRequestMs = now
            try {
                codec.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) })
            } catch (e: IllegalStateException) {
                Log.w(TAG, "key frame watch request failed: $label")
            }
        }
    }

    private fun drain() {
        val info = MediaCodec.BufferInfo()
        try {
            while (true) {
                val idx = codec.dequeueOutputBuffer(info, 10_000)
                when {
                    idx == MediaCodec.INFO_TRY_AGAIN_LATER -> Unit
                    idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                        val f = codec.outputFormat
                        outputFormat = f
                        onFormat?.invoke(f)
                    }
                    idx >= 0 -> {
                        val buf = codec.getOutputBuffer(idx)
                        val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                        if (buf != null && !isConfig && info.size > 0) {
                            val data = ByteArray(info.size)
                            buf.position(info.offset)
                            buf.get(data)
                            val key = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
                            if (key) lastKeyOutMs = SystemClock.elapsedRealtime()
                            watchKeyInterval(info.presentationTimeUs, key)
                            // 출력 시각이 거꾸로 가면 B프레임이다(Android 9는 B프레임 끄기 키가 없다). 처음 한 번만 알린다
                            if (info.presentationTimeUs < lastOutPtsUs && !bFramesSeen) {
                                bFramesSeen = true
                                Log.e(TAG, "$label encoder ${codec.name} emits B-frames (pts went backwards)")
                            }
                            lastOutPtsUs = info.presentationTimeUs
                            sink.onPacket(Packet(true, info.presentationTimeUs, data, key))
                            frames++
                            bytes += info.size
                        }
                        codec.releaseOutputBuffer(idx, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return
                    }
                }
            }
        } catch (e: Exception) {
            error = e.javaClass.simpleName
            Log.e(TAG, "$label encoder failed", e)
        }
    }

    fun stop() {
        try { codec.signalEndOfInputStream() } catch (e: Exception) { Log.w(TAG, "$label EOS failed", e) }
        thread.join(3_000)
        try { codec.stop() } catch (e: Exception) { Log.w(TAG, "$label stop failed", e) }
        codec.release()
        surface.release()
    }

    private companion object {
        /** 키프레임 간격 한도(µs). 이만큼 지나도 키프레임이 아니면 다음 프레임을 키프레임으로 요청한다 */
        const val KEY_MAX_US = 1_000_000L
    }
}

/**
 * 마이크 한 개를 AAC로 한 번만 인코딩해 [sink]로 넘긴다(두 화질 녹화와 실시간이 함께 쓴다).
 * 읽은 PCM은 [pcmTap]으로도 넘겨 소리 감지(CAP-04)에 쓴다.
 *
 * 마이크는 한 곳만 연다(CAM-07).
 * - 평소: 직접 연 AudioRecord(CAMCORDER)에서 읽는다.
 * - 영상통화 중: [useExternal]로 바꾸면 직접 연 AudioRecord를 멈추고, WebRTC가 녹음한 PCM을
 *   [pushExternal]로 받아 같은 AAC 인코더에 넣는다. 녹화와 감지는 끊기지 않는다.
 *   PCM이 늦게 오면 그 사이는 무음으로 채워 영상과 소리 시각을 맞춘다.
 * @param clockUs 카메라 타임스탬프와 같은 기준의 현재 시각(마이크로초)
 */
@SuppressLint("MissingPermission")
class AudioCapture(
    private val sink: PacketSink,
    private val clockUs: () -> Long,
    /** [clockUs]가 BOOTTIME(elapsedRealtime)이면 true, MONOTONIC(nanoTime)이면 false */
    private val clockIsRealtime: () -> Boolean,
    private val pcmTap: (ShortArray, Int, Int) -> Unit,
    muted: Boolean = false,
) {
    /**
     * true면 인코더에 무음을 넣는다(설정 `record_audio` false). 소리 감지([pcmTap])에는 실제 소리를 그대로 넘긴다.
     * 다음 AAC 프레임(약 21ms)부터 바로 적용되고, 트랙과 인코더는 그대로다
     */
    @Volatile var muted: Boolean = muted
    val sampleRate = SAMPLE_RATE
    private val record: AudioRecord
    private val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
    private val pts = PtsClock(sampleRate)
    private val audioTs = android.media.AudioTimestamp()
    /** 직접 연 AudioRecord에서 지금까지 읽은 표본 수(타임스탬프 계산용) */
    private var framesRead = 0L
    private val extQueue = LinkedBlockingQueue<ByteArray>(100)

    @Volatile var outputFormat: MediaFormat? = null
        private set
    @Volatile var frames = 0L
        private set
    @Volatile var error: String? = null
        private set
    var onFormat: ((MediaFormat) -> Unit)? = null
    @Volatile private var stopping = false
    @Volatile private var external = false
    private val thread: Thread

    init {
        val minBuf = AudioRecord.getMinBufferSize(sampleRate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        record = AudioRecord(
            MediaRecorder.AudioSource.CAMCORDER, sampleRate,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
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

    /** 통화가 마이크를 넘겨받을 때 true, 돌려줄 때 false. */
    fun useExternal(on: Boolean) {
        if (external == on) return
        extQueue.clear()
        external = on
    }

    /** WebRTC가 녹음한 16비트 모노 PCM(48kHz). 외부 모드가 아닐 때는 버린다. */
    fun pushExternal(pcm: ByteArray) {
        if (external) extQueue.offer(pcm)
    }

    /** 입력 버퍼를 채우고 채운 바이트 수를 돌려준다. */
    private fun fill(inBuf: ByteBuffer, recording: Boolean): Int {
        // AAC 프레임 하나(1024샘플, 48kHz에서 약 21ms)씩 넣는다. 크게 넣으면 음성이 덩어리로 늦게 나와
        // 실시간 조각(0.1초)에서 음성이 영상보다 뒤처진다.
        val want = minOf(inBuf.capacity(), AAC_FRAME_SAMPLES * 2)
        if (recording) {
            val n = record.read(inBuf, want)
            return if (n > 0) n else 0
        }
        // 외부 모드: 큐에 쌓인 만큼 붙인다. 한 블록 시간 동안 아무것도 없으면 그만큼 무음.
        val first = extQueue.poll(AAC_FRAME_SAMPLES * 1000L / sampleRate, TimeUnit.MILLISECONDS)
        if (first == null) {
            repeat(want) { inBuf.put(0) }
            return want
        }
        // 첫 덩어리가 입력 버퍼보다 크면(드묾) 들어가는 만큼만 넣는다.
        var size = minOf(first.size, want)
        inBuf.put(first, 0, size)
        while (true) {
            val next = extQueue.peek() ?: break
            if (size + next.size > want) break
            extQueue.poll()
            inBuf.put(next)
            size += next.size
        }
        return size
    }

    /**
     * 이번 블록 첫 표본이 마이크에 들어온 시각. 직접 연 AudioRecord면 AudioRecord.getTimestamp로 마이크 지연까지 반영한다.
     * 타임스탬프를 못 얻거나 값이 이상하면(0.2초 넘게 차이) 읽은 시각에서 블록 길이를 뺀 값을 쓴다.
     */
    private fun blockStartUs(count: Int, nowUs: Long, recording: Boolean): Long {
        val fallback = nowUs - count * 1_000_000L / sampleRate
        if (!recording) return fallback
        val base = if (clockIsRealtime()) android.media.AudioTimestamp.TIMEBASE_BOOTTIME else android.media.AudioTimestamp.TIMEBASE_MONOTONIC
        if (record.getTimestamp(audioTs, base) != AudioRecord.SUCCESS) return fallback
        val us = audioTs.nanoTime / 1_000 + (framesRead - audioTs.framePosition) * 1_000_000L / sampleRate
        return if (kotlin.math.abs(us - fallback) < 200_000) us else fallback
    }

    private fun loop() {
        val info = MediaCodec.BufferInfo()
        var eosSent = false
        var pcm = ShortArray(0)
        var recording = true
        try {
            while (true) {
                // 모드가 바뀌면 직접 연 AudioRecord를 멈추거나 다시 연다.
                val wantRecording = !external
                if (wantRecording != recording) {
                    if (wantRecording) record.startRecording() else record.stop()
                    recording = wantRecording
                    framesRead = 0
                }
                if (!eosSent) {
                    val inIdx = codec.dequeueInputBuffer(10_000)
                    if (inIdx >= 0) {
                        val inBuf = codec.getInputBuffer(inIdx)!!
                        inBuf.clear()
                        val size = fill(inBuf, recording)
                        if (size > 0) {
                            val count = size / 2
                            if (pcm.size < count) pcm = ShortArray(count)
                            val view = inBuf.duplicate().order(ByteOrder.LITTLE_ENDIAN)
                            view.position(0); view.limit(size)
                            view.asShortBuffer().get(pcm, 0, count)
                            pcmTap(pcm, count, sampleRate)
                            if (muted) for (i in 0 until size) inBuf.put(i, 0)
                        }
                        val count = size / 2
                        val nowUs = clockUs()
                        val t = pts.nextAt(count, blockStartUs(count, nowUs, recording))
                        if (recording) framesRead += count
                        val flags = if (stopping) MediaCodec.BUFFER_FLAG_END_OF_STREAM else 0
                        codec.queueInputBuffer(inIdx, 0, size, t, flags)
                        if (stopping) eosSent = true
                    }
                }
                while (true) {
                    val outIdx = codec.dequeueOutputBuffer(info, if (eosSent) 10_000 else 0)
                    if (outIdx == MediaCodec.INFO_TRY_AGAIN_LATER) break
                    if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                        val f = codec.outputFormat
                        outputFormat = f
                        onFormat?.invoke(f)
                        continue
                    }
                    if (outIdx < 0) continue
                    val buf: ByteBuffer? = codec.getOutputBuffer(outIdx)
                    val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    if (buf != null && !isConfig && info.size > 0) {
                        val data = ByteArray(info.size)
                        buf.position(info.offset)
                        buf.get(data)
                        sink.onPacket(Packet(false, info.presentationTimeUs, data, true))
                        frames++
                    }
                    codec.releaseOutputBuffer(outIdx, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return
                }
            }
        } catch (e: Exception) {
            error = e.javaClass.simpleName
            Log.e(TAG, "audio failed", e)
        }
    }

    fun stop() {
        stopping = true
        thread.join(3_000)
        try { record.stop() } catch (e: Exception) { Log.w(TAG, "record stop failed", e) }
        record.release()
        try { codec.stop() } catch (e: Exception) { Log.w(TAG, "audio codec stop failed", e) }
        codec.release()
    }

    companion object {
        const val SAMPLE_RATE = 48_000
        private const val AAC_FRAME_SAMPLES = 1024
    }
}
