package com.homecam.cam.media

import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.MediaCodec
import android.media.MediaFormat
import android.util.Range
import android.util.Size
import android.os.Build
import android.os.SystemClock
import android.util.Log
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.LensCandidate
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.SizeOption
import org.json.JSONObject
import java.io.File

/**
 * 공기계가 실제로 쓸 수 있는 렌즈를 찾는다(CAM-11).
 * - 후보: 공개 카메라, 논리 카메라의 물리 카메라, 공개 목록에 없는 번호(0~[HIDDEN_MAX]) 중 특성을 읽을 수 있는 것
 * - 같은 특성(방향, 초점거리, 센서 크기, 줌 범위)이면 하나만 남긴다(공개 카메라 우선)
 * - 각 후보를 실제로 열어 저화질·고화질 인코더 둘 다 영상이 나오는지 짧게 시험한다
 * - 고화질 크기 후보([HQ_SIZES] 중 지원하는 것)마다 저화질과 동시에 열어 본다. 저화질 크기는 지원 목록만 본다
 * 시험은 기기 빌드와 시험 방식([PROBE_VERSION])이 바뀔 때만 다시 하고 결과를 저장한다(앱 업데이트마다 하지 않음). 카메라를 다른 쪽이 쓰고 있지 않을 때(파이프라인 시작 전) 부른다.
 */
class LensProbe(private val context: Context) {
    private val file = File(context.filesDir, "lenses.json")
    private val key = "${Build.FINGERPRINT}|$PROBE_VERSION"

    fun loadCached(): List<LensInfo>? = try {
        if (file.exists()) Lenses.fromStore(JSONObject(file.readText()), key)?.takeIf { it.isNotEmpty() } else null
    } catch (e: Exception) {
        Log.w(TAG, "lens cache read failed", e)
        null
    }

    /** 저장된 목록이 있으면 그것을, 없으면 시험해서 만든다. 몇 초 걸린다. */
    fun loadOrProbe(cfg: CamConfig): List<LensInfo> {
        loadCached()?.let { return it }
        val list = probe(cfg)
        try {
            val tmp = File(file.path + ".tmp")
            tmp.writeText(Lenses.toStore(key, list).toString(2))
            tmp.renameTo(file)
        } catch (e: Exception) {
            Log.w(TAG, "lens cache write failed", e)
        }
        return list
    }

    private fun probe(cfg: CamConfig): List<LensInfo> {
        val t0 = SystemClock.elapsedRealtime()
        val cands = candidates()
        val passed = cands.mapNotNull { c -> testLens(c, cfg) }
        val list = Lenses.build(passed).ifEmpty {
            // 하나도 통과하지 못하면(시험 실패) 예전처럼 첫 공개 후면 카메라만 둔다
            Lenses.build(cands.filter { it.public }.take(1))
        }
        for (l in list) {
            Log.i(TAG, "lens ${l.id} ${l.facing} ${l.kind} x${l.opticalX} ${l.focalMm}mm zoom ${l.zoomMin}~${l.zoomMax}${if (l.isDefault) " default" else ""}")
        }
        Log.i(TAG, "lens probe: ${cands.size} candidates, ${list.size} usable, ${SystemClock.elapsedRealtime() - t0}ms")
        return list
    }

    private fun candidates(): List<LensCandidate> {
        val mgr = context.getSystemService(CameraManager::class.java)
        val public = mgr.cameraIdList.toList()
        val ids = LinkedHashSet<String>(public)
        for (id in public) {
            try { ids.addAll(mgr.getCameraCharacteristics(id).physicalCameraIds) } catch (_: Exception) {}
        }
        for (i in 0..HIDDEN_MAX) ids.add(i.toString())
        val out = ArrayList<LensCandidate>()
        val seen = HashSet<String>()
        for (id in ids) {
            val c = try { mgr.getCameraCharacteristics(id) } catch (_: Exception) { continue }
            val facing = when (c.get(CameraCharacteristics.LENS_FACING)) {
                CameraCharacteristics.LENS_FACING_BACK -> "back"
                CameraCharacteristics.LENS_FACING_FRONT -> "front"
                CameraCharacteristics.LENS_FACING_EXTERNAL -> "external"
                else -> continue
            }
            val size = c.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)
            val (zMin, zMax) = CameraPipeline.zoomRange(c)
            val cand = LensCandidate(
                cameraId = id, facing = facing,
                focalMm = c.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.firstOrNull()?.toDouble(),
                sensorWmm = size?.width?.toDouble(), sensorHmm = size?.height?.toDouble(),
                zoomMin = zMin, zoomMax = zMax, public = id in public,
            )
            if (!seen.add(cand.signature)) continue
            out.add(cand)
        }
        Log.i(TAG, "lens candidates: ${out.joinToString { "${it.cameraId}(${it.facing},${it.focalMm}mm${if (it.public) "" else ",hidden"})" }}")
        return out
    }

    /**
     * 지금 설정으로 먼저 열어 보고, 되면 다른 고화질 크기도 같은 저화질 크기와 함께 열어 본다.
     * 통과한 렌즈는 크기 목록을 채워 돌려주고, 안 되면 null.
     */
    private fun testLens(c: LensCandidate, cfg: CamConfig): LensCandidate? {
        val mgr = context.getSystemService(CameraManager::class.java)
        val chars = try { mgr.getCameraCharacteristics(c.cameraId) } catch (_: Exception) { return null }
        val hqSpec = specSizes(chars, HQ_SIZES)
        val lqSpec = specSizes(chars, LQ_SIZES)
        val first = test(c, cfg) ?: return null
        val (lqUsed, hqUsed) = first
        val hqOk = ArrayList<SizeOption>()
        for (o in hqSpec) {
            val ok = if (o.w == hqUsed.width && o.h == hqUsed.height) true else {
                val got = test(c, cfg.copy(hqWidth = o.w, hqHeight = o.h, lqWidth = lqUsed.width, lqHeight = lqUsed.height))
                got != null && got.second == Size(o.w, o.h)
            }
            if (ok) hqOk.add(o)
        }
        return c.copy(hqSizes = hqOk, lqSizes = lqSpec)
    }

    /**
     * [wanted] 중 이 카메라가 인코더용으로 내보낼 수 있고 인코더가 받을 수 있는 크기와, 그 크기에서 되는 fps.
     * fps는 고정 AE 범위([f, f])가 있고, 출력 최소 프레임 간격과 인코더 능력이 맞는 것만.
     */
    private fun specSizes(chars: CameraCharacteristics, wanted: List<Size>): List<SizeOption> {
        val map = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return emptyList()
        val outs = map.getOutputSizes(MediaCodec::class.java)?.toSet() ?: return emptyList()
        val ae = chars.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)?.toSet() ?: emptySet()
        val caps = encoderCaps ?: return emptyList()
        return wanted.filter { it in outs }.mapNotNull { sz ->
            val minDur = try { map.getOutputMinFrameDuration(MediaCodec::class.java, sz) } catch (_: Exception) { 0L }
            val fps = FPS_OPTIONS.filter { f ->
                Range(f, f) in ae && (minDur <= 0 || minDur <= 1_000_000_000L / f + 1_000) &&
                    caps.areSizeAndRateSupported(sz.width, sz.height, f.toDouble())
            }
            if (fps.isEmpty()) null else SizeOption(sz.width, sz.height, fps)
        }
    }

    private val encoderCaps by lazy {
        try {
            val c = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
            try { c.codecInfo.getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC).videoCapabilities } finally { c.release() }
        } catch (e: Exception) {
            Log.w(TAG, "encoder caps failed", e)
            null
        }
    }

    /** 카메라를 열어 저화질·고화질 영상이 [TEST_MS] 안에 둘 다 나오는지 본다. 되면 실제로 쓴 (저화질, 고화질) 크기. */
    private fun test(c: LensCandidate, cfg: CamConfig): Pair<Size, Size>? {
        var err: String? = null
        val p = try {
            CameraPipeline(
                context = context, cfg = cfg, withHq = true,
                hqSink = {}, lqSink = {}, audioSink = {}, pcmTap = { _, _, _ -> },
                onFrame = {}, onError = { err = it }, cameraId = c.cameraId, withAudio = false, probeCaps = false,
            )
        } catch (e: Exception) {
            Log.i(TAG, "lens ${c.cameraId}: create failed ${e.javaClass.simpleName}")
            return null
        }
        var ok = false
        try {
            p.start()
            val end = SystemClock.elapsedRealtime() + TEST_MS
            while (SystemClock.elapsedRealtime() < end && err == null) {
                if ((p.lq?.frames ?: 0) > 0 && (p.hq?.frames ?: 0) > 0) { ok = true; break }
                Thread.sleep(50)
            }
        } catch (e: Exception) {
            err = e.javaClass.simpleName
        } finally {
            try { p.stop() } catch (_: Exception) {}
        }
        Log.i(TAG, "lens ${c.cameraId}: ${if (ok) "ok" else "fail ${err ?: "timeout"}"} lq ${p.lqSize} hq ${p.hqSize}")
        Thread.sleep(300) // 카메라가 닫힐 시간
        val lq = p.lqSize
        val hq = p.hqSize
        return if (ok && lq != null && hq != null) lq to hq else null
    }

    companion object {
        private const val TAG = "HomecamLens"
        const val HIDDEN_MAX = 63
        /** 시험 방식이 바뀌면 올린다(저장된 목록을 버리고 다시 시험) */
        const val PROBE_VERSION = 2
        val HQ_SIZES = listOf(Size(3840, 2160), Size(2560, 1440), Size(1920, 1080), Size(1280, 720))
        val LQ_SIZES = listOf(
            Size(1280, 720), Size(960, 540), Size(854, 480), Size(848, 480), Size(720, 480),
            Size(640, 480), Size(640, 360), Size(320, 240),
        )
        val FPS_OPTIONS = listOf(10, 15, 20, 24, 25, 30)
        const val TEST_MS = 4_000L
    }
}
