package com.homecam.cam.call

import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.Image
import android.os.Build
import android.media.MediaRecorder
import android.os.SystemClock
import android.util.Log
import com.homecam.cam.http.CallResult
import org.webrtc.AudioSource
import org.webrtc.AudioTrack
import org.webrtc.DataChannel
import org.webrtc.DefaultVideoDecoderFactory
import org.webrtc.DefaultVideoEncoderFactory
import org.webrtc.EglBase
import org.webrtc.IceCandidate
import org.webrtc.JavaI420Buffer
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.RtpReceiver
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.VideoFrame
import org.webrtc.VideoSource
import org.webrtc.VideoTrack
import org.webrtc.audio.JavaAudioDeviceModule
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * 앱 내장 WebRTC 영상통화(CAM-07, VIEW-08, IFV).
 * - 시그널링은 RPi가 `POST /call/offer`로 전달한다(TBD-05 승인). trickle 없이 후보를 모두 모아 한 번에 답한다.
 * - 미디어는 스마트폰과 공기계가 집 안 LAN에서 직접 주고받는다(STUN/TURN 없음, host 후보만).
 * - 영상은 분석용 프레임(640x480)을 그대로 넘긴다. 녹화용 카메라 세션은 건드리지 않으므로 통화 중에도 녹화·감지가 계속된다.
 * - 허용 상태(RPi가 `PUT /call-enable`로 알려 줌)일 때만 새 통화를 받는다. 한 번에 한 통화만 받는다.
 * - 마이크는 한 곳만 연다. 통화 중에는 WebRTC가 마이크를 열고(VOICE_COMMUNICATION, 하드웨어 에코 제거),
 *   녹음한 PCM을 [mic]으로 넘겨 녹화·소리 감지가 그대로 이어지게 한다.
 * - 스마트폰 목소리는 공기계 스피커로 내보낸다(통화 모드 + 내장 스피커).
 */
class CallManager(private val context: Context, private val mic: MicHandoff) {

    /** 통화가 마이크를 넘겨받고 돌려주는 것을 녹화 쪽에 알린다. */
    interface MicHandoff {
        /** true: 녹화 쪽은 직접 연 마이크를 닫고 [onPcm]을 쓴다. false: 다시 직접 연다. */
        fun onCallMic(taken: Boolean)
        /** WebRTC가 녹음한 16비트 모노 PCM(48kHz) */
        fun onPcm(pcm: ByteArray)
    }

    private val audioManager = context.getSystemService(AudioManager::class.java)
    private var savedMode = AudioManager.MODE_NORMAL
    private var savedVolume = -1
    private var factory: PeerConnectionFactory? = null
    private var egl: EglBase? = null
    private var videoSource: VideoSource? = null
    private var audioSource: AudioSource? = null
    private var pc: PeerConnection? = null
    private var videoTrack: VideoTrack? = null
    private var audioTrack: AudioTrack? = null

    @Volatile var enabled = false
        private set
    @Volatile var active = false
        private set
    @Volatile private var lastFrameNs = 0L

    @Synchronized
    private fun ensureFactory(): PeerConnectionFactory {
        factory?.let { return it }
        PeerConnectionFactory.initialize(
            PeerConnectionFactory.InitializationOptions.builder(context.applicationContext).createInitializationOptions(),
        )
        val e = EglBase.create().also { egl = it }
        // 통화 중 마이크는 WebRTC만 연다. VOICE_COMMUNICATION이라야 하드웨어 에코 제거가 걸린다.
        // 하드웨어 에코 제거가 없으면 WebRTC 소프트웨어 에코 제거(AEC3)가 대신 동작한다.
        // 잡음 억제는 끈다(아기 울음 같은 소리가 녹화와 소리 감지에서 깎이지 않게).
        val adm = JavaAudioDeviceModule.builder(context)
            .setAudioSource(MediaRecorder.AudioSource.VOICE_COMMUNICATION)
            .setSampleRate(48_000)
            .setUseStereoInput(false)
            .setUseHardwareAcousticEchoCanceler(true)
            .setUseHardwareNoiseSuppressor(false)
            .setSamplesReadyCallback { s -> if (active) mic.onPcm(s.data) }
            .createAudioDeviceModule()
        val f = PeerConnectionFactory.builder()
            .setAudioDeviceModule(adm)
            .setVideoEncoderFactory(DefaultVideoEncoderFactory(e.eglBaseContext, true, true))
            .setVideoDecoderFactory(DefaultVideoDecoderFactory(e.eglBaseContext))
            .createPeerConnectionFactory()
        factory = f
        return f
    }

    /**
     * 허용 상태(IFC-06). 꺼지면 새 통화만 막고, 진행 중인 통화는 끊지 않는다(IFV-04, VIEW-08).
     * 허용 시간(스위치를 켠 뒤 1분)은 RPi가 재고, 끝나면 false를 보낸다.
     */
    fun setEnabled(on: Boolean) {
        enabled = on
    }

    fun offer(remoteSdp: String): CallResult {
        if (!enabled) return CallResult.NotAllowed
        synchronized(this) {
            if (active) return CallResult.Busy
            active = true
        }
        // WebRTC가 마이크를 열기 전에 녹화 쪽 마이크를 먼저 닫게 한다(ICE 연결 전까지 시간이 충분하다).
        mic.onCallMic(true)
        routeToSpeaker(true)
        val result = try {
            answer(remoteSdp)
        } catch (e: BadSdpException) {
            Log.w(TAG, "offer sdp rejected: ${e.message}")
            CallResult.BadSdp
        } catch (e: Exception) {
            Log.e(TAG, "call setup failed", e)
            CallResult.Failed("call_setup_failed")
        }
        // 응답을 만들지 못했으면 넘겨받은 마이크와 스피커를 돌려놓는다.
        if (result !is CallResult.Answer) hangup()
        return result
    }

    private fun answer(remoteSdp: String): CallResult {
        val f = ensureFactory()
        val gathered = CountDownLatch(1)
        val config = PeerConnection.RTCConfiguration(emptyList()).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            continualGatheringPolicy = PeerConnection.ContinualGatheringPolicy.GATHER_ONCE
        }
        val conn = f.createPeerConnection(config, object : PeerConnection.Observer {
            override fun onIceGatheringChange(s: PeerConnection.IceGatheringState) {
                if (s == PeerConnection.IceGatheringState.COMPLETE) gathered.countDown()
            }
            override fun onIceConnectionChange(s: PeerConnection.IceConnectionState) {
                if (s == PeerConnection.IceConnectionState.FAILED || s == PeerConnection.IceConnectionState.CLOSED ||
                    s == PeerConnection.IceConnectionState.DISCONNECTED
                ) {
                    // 콜백 스레드에서 바로 닫으면 교착이 생길 수 있어 따로 닫는다.
                    Thread { hangup() }.start()
                }
            }
            override fun onSignalingChange(s: PeerConnection.SignalingState) {}
            override fun onIceConnectionReceivingChange(b: Boolean) {}
            override fun onIceCandidate(c: IceCandidate) {}
            override fun onIceCandidatesRemoved(c: Array<out IceCandidate>) {}
            override fun onAddStream(s: MediaStream) {}
            override fun onRemoveStream(s: MediaStream) {}
            override fun onDataChannel(d: DataChannel) {}
            override fun onRenegotiationNeeded() {}
            override fun onAddTrack(r: RtpReceiver, s: Array<out MediaStream>) {}
        }) ?: return CallResult.Failed("peer_connection_failed")
        pc = conn

        val vs = f.createVideoSource(false).also { videoSource = it }
        vs.capturerObserver.onCapturerStarted(true)
        val vt = f.createVideoTrack("cam-video", vs).also { videoTrack = it }
        val asrc = f.createAudioSource(MediaConstraints()).also { audioSource = it }
        val at = f.createAudioTrack("cam-audio", asrc).also { audioTrack = it }
        conn.addTrack(vt, listOf("homecam"))
        conn.addTrack(at, listOf("homecam"))

        // 스마트폰 offer를 읽지 못하면 SDP 형식 오류(400 bad_sdp, IFV-01)로 돌려준다.
        try {
            await { obs -> conn.setRemoteDescription(obs, SessionDescription(SessionDescription.Type.OFFER, remoteSdp)) }
        } catch (e: IllegalStateException) {
            throw BadSdpException(e.message ?: "set_remote_failed")
        }
        val answer = AtomicReference<SessionDescription>()
        await { obs ->
            conn.createAnswer(object : SdpObserver by obs {
                override fun onCreateSuccess(sdp: SessionDescription) {
                    answer.set(sdp)
                    obs.onSetSuccess()
                }
            }, MediaConstraints())
        }
        await { obs -> conn.setLocalDescription(obs, answer.get()) }
        gathered.await(5, TimeUnit.SECONDS)
        val local = conn.localDescription ?: return CallResult.Failed("no_local_description")
        return CallResult.Answer(local.description)
    }

    /** SdpObserver 콜백을 기다린다. 실패하면 예외. */
    private fun await(block: (SdpObserver) -> Unit) {
        val latch = CountDownLatch(1)
        val err = AtomicReference<String?>()
        block(object : SdpObserver {
            override fun onCreateSuccess(sdp: SessionDescription) { latch.countDown() }
            override fun onSetSuccess() { latch.countDown() }
            override fun onCreateFailure(e: String?) { err.set(e ?: "create"); latch.countDown() }
            override fun onSetFailure(e: String?) { err.set(e ?: "set"); latch.countDown() }
        })
        if (!latch.await(5, TimeUnit.SECONDS)) throw IllegalStateException("sdp_timeout")
        err.get()?.let { throw IllegalStateException("sdp_failed: $it") }
    }

    private class BadSdpException(msg: String) : Exception(msg)

    /** 분석용 프레임을 통화 영상으로 보낸다(15fps로 줄임). 통화 중이 아니면 바로 돌아온다. */
    fun onFrame(img: Image) {
        if (!active) return
        synchronized(this) { sendFrame(img) }
    }

    private fun sendFrame(img: Image) {
        val vs = videoSource ?: return
        if (!active) return
        val now = SystemClock.elapsedRealtimeNanos()
        if (now - lastFrameNs < 66_000_000L) return
        lastFrameNs = now
        val w = img.width
        val h = img.height
        val buf = JavaI420Buffer.allocate(w, h)
        copyPlane(img.planes[0], w, h, buf.dataY, buf.strideY)
        copyPlane(img.planes[1], (w + 1) / 2, (h + 1) / 2, buf.dataU, buf.strideU)
        copyPlane(img.planes[2], (w + 1) / 2, (h + 1) / 2, buf.dataV, buf.strideV)
        val frame = VideoFrame(buf, 0, img.timestamp)
        vs.capturerObserver.onFrameCaptured(frame)
        frame.release()
    }

    private fun copyPlane(plane: Image.Plane, w: Int, h: Int, dst: java.nio.ByteBuffer, dstStride: Int) {
        val src = plane.buffer
        val rs = plane.rowStride
        val ps = plane.pixelStride
        val row = ByteArray(rs)
        for (y in 0 until h) {
            val base = y * rs
            src.position(base)
            val len = minOf(rs, src.remaining())
            src.get(row, 0, len)
            dst.position(y * dstStride)
            if (ps == 1) {
                dst.put(row, 0, minOf(w, len))
            } else {
                for (x in 0 until w) {
                    val i = x * ps
                    dst.put(if (i < len) row[i] else 0)
                }
            }
        }
    }

    @Synchronized
    fun hangup() {
        val wasActive = active
        // 분석 스레드가 프레임을 더 넘기지 않도록 먼저 내린다.
        active = false
        try { pc?.close() } catch (_: Exception) {}
        try { pc?.dispose() } catch (_: Exception) {}
        pc = null
        try { videoTrack?.dispose() } catch (_: Exception) {}
        try { audioTrack?.dispose() } catch (_: Exception) {}
        try { videoSource?.dispose() } catch (_: Exception) {}
        try { audioSource?.dispose() } catch (_: Exception) {}
        videoTrack = null; audioTrack = null; videoSource = null; audioSource = null
        if (wasActive) {
            routeToSpeaker(false)
            mic.onCallMic(false)
        }
    }

    /** 통화 소리를 공기계 내장 스피커로 크게 내보낸다. 통화가 끝나면 되돌린다. */
    private fun routeToSpeaker(on: Boolean) {
        try {
            val am = audioManager
            if (on) {
                savedMode = am.mode
                savedVolume = am.getStreamVolume(AudioManager.STREAM_VOICE_CALL)
                am.mode = AudioManager.MODE_IN_COMMUNICATION
                if (Build.VERSION.SDK_INT >= 31) {
                    am.availableCommunicationDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
                        ?.let { am.setCommunicationDevice(it) }
                } else {
                    @Suppress("DEPRECATION")
                    am.isSpeakerphoneOn = true
                }
                am.setStreamVolume(AudioManager.STREAM_VOICE_CALL, am.getStreamMaxVolume(AudioManager.STREAM_VOICE_CALL), 0)
            } else {
                if (Build.VERSION.SDK_INT >= 31) am.clearCommunicationDevice() else {
                    @Suppress("DEPRECATION")
                    am.isSpeakerphoneOn = false
                }
                if (savedVolume >= 0) am.setStreamVolume(AudioManager.STREAM_VOICE_CALL, savedVolume, 0)
                am.mode = savedMode
            }
        } catch (e: Exception) {
            Log.w(TAG, "audio routing failed", e)
        }
    }

    fun release() {
        hangup()
        factory?.dispose()
        factory = null
        egl?.release()
        egl = null
    }

    companion object {
        private const val TAG = "HomecamCall"
    }
}
