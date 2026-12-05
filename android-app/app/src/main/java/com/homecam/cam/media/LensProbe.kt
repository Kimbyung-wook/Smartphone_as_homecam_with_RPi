package com.homecam.cam.media

import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.os.Build
import android.os.SystemClock
import android.util.Log
import com.homecam.cam.BuildConfig
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.LensCandidate
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Lenses
import org.json.JSONObject
import java.io.File

/**
 * 공기계가 실제로 쓸 수 있는 렌즈를 찾는다(CAM-11).
 * - 후보: 공개 카메라, 논리 카메라의 물리 카메라, 공개 목록에 없는 번호(0~[HIDDEN_MAX]) 중 특성을 읽을 수 있는 것
 * - 같은 특성(방향, 초점거리, 센서 크기, 줌 범위)이면 하나만 남긴다(공개 카메라 우선)
 * - 각 후보를 실제로 열어 저화질·고화질 인코더 둘 다 영상이 나오는지 짧게 시험한다
 * 시험은 기기 빌드·앱 버전마다 한 번만 하고 결과를 저장한다. 카메라를 다른 쪽이 쓰고 있지 않을 때(파이프라인 시작 전) 부른다.
 */
class LensProbe(private val context: Context) {
    private val file = File(context.filesDir, "lenses.json")
    private val key = "${Build.FINGERPRINT}|${BuildConfig.VERSION_CODE}"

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
        val passed = cands.filter { test(it, cfg) }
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

    /** 카메라를 열어 저화질·고화질 영상이 [TEST_MS] 안에 둘 다 나오는지 본다. */
    private fun test(c: LensCandidate, cfg: CamConfig): Boolean {
        var err: String? = null
        val p = try {
            CameraPipeline(
                context = context, cfg = cfg, withHq = true,
                hqSink = {}, lqSink = {}, audioSink = {}, pcmTap = { _, _, _ -> },
                onFrame = {}, onError = { err = it }, cameraId = c.cameraId, withAudio = false,
            )
        } catch (e: Exception) {
            Log.i(TAG, "lens ${c.cameraId}: create failed ${e.javaClass.simpleName}")
            return false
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
        return ok
    }

    companion object {
        private const val TAG = "HomecamLens"
        const val HIDDEN_MAX = 63
        const val TEST_MS = 4_000L
    }
}
