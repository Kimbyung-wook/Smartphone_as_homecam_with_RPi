package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.max
import kotlin.math.min
import kotlin.math.round
import kotlin.math.sqrt

/** 렌즈 하나에서 쓸 수 있는 해상도와 fps(IFC-07 `hq_sizes`, `lq_sizes`) */
data class SizeOption(val w: Int, val h: Int, val fps: List<Int>) {
    fun toJson(): JSONObject = JSONObject().put("w", w).put("h", h).put("fps", JSONArray(fps))

    companion object {
        fun fromJson(o: JSONObject) = SizeOption(
            o.getInt("w"), o.getInt("h"),
            o.getJSONArray("fps").let { a -> (0 until a.length()).map { a.getInt(it) } },
        )

        fun listToJson(l: List<SizeOption>) = JSONArray().apply { l.forEach { put(it.toJson()) } }

        fun listFromJson(a: JSONArray?) = if (a == null) emptyList() else (0 until a.length()).map { fromJson(a.getJSONObject(it)) }

        /** 큰 것부터 */
        fun sorted(l: List<SizeOption>) = l.sortedWith(compareByDescending<SizeOption> { it.w * it.h }.thenByDescending { it.w })
    }
}

/**
 * 공기계가 실제로 쓸 수 있는 렌즈 하나(IFC-07 `lens_id`, `GET /lenses`).
 * 기종마다 렌즈 구성이 달라 고정 목록을 두지 않고, 앱이 카메라를 열어 시험한 것만 넣는다.
 */
data class LensInfo(
    /** `cam-<카메라 ID>`. 같은 기기면 앱을 다시 켜도 같다. */
    val id: String,
    val cameraId: String,
    /** back | front | external */
    val facing: String,
    /** ultrawide | wide | tele | other */
    val kind: String,
    val zoomMin: Double,
    val zoomMax: Double,
    val focalMm: Double? = null,
    /** 35mm 환산 초점거리 */
    val equivMm: Double? = null,
    /** 같은 방향 기본 렌즈 대비 광학 배율 */
    val opticalX: Double? = null,
    val isDefault: Boolean = false,
    /** 저화질과 동시에 실제로 열어 영상이 나온 고화질 크기 */
    val hqSizes: List<SizeOption> = emptyList(),
    /** 카메라·인코더가 지원한다고 알리는 저화질 크기 */
    val lqSizes: List<SizeOption> = emptyList(),
    /** 초점 지원(CAM-12). 카메라 특성에서 바로 읽으므로 저장하지 않는다(렌즈를 다시 시험할 필요 없음) */
    val focus: FocusSupport? = null,
    /** 노이즈 제거 지원([Noise.supported]). 초점 지원처럼 카메라 특성에서 바로 읽고 저장하지 않는다. /lenses에는 넣지 않는다 */
    val noiseModes: List<String>? = null,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("id", id); put("facing", facing); put("kind", kind)
        put("zoom_min", zoomMin); put("zoom_max", zoomMax)
        focalMm?.let { put("focal_mm", it) }
        equivMm?.let { put("equiv_mm", it) }
        opticalX?.let { put("optical_x", it) }
        put("default", isDefault)
        put("hq_sizes", SizeOption.listToJson(hqSizes))
        put("lq_sizes", SizeOption.listToJson(lqSizes))
        focus?.putTo(this)
    }

    /** 공기계 안 저장용(카메라 ID 포함, 초점 지원 제외). IFC 응답에는 [toJson]을 쓴다. */
    fun toStore(): JSONObject = copy(focus = null, noiseModes = null).toJson().put("camera_id", cameraId)

    fun clampZoom(z: Double): Double = min(zoomMax, max(zoomMin, z))

    companion object {
        fun idFor(cameraId: String) = "cam-" + cameraId.lowercase().replace(Regex("[^a-z0-9._-]"), "_")

        fun fromStore(o: JSONObject) = LensInfo(
            id = o.getString("id"), cameraId = o.getString("camera_id"),
            facing = o.getString("facing"), kind = o.getString("kind"),
            zoomMin = o.getDouble("zoom_min"), zoomMax = o.getDouble("zoom_max"),
            focalMm = o.optNum("focal_mm"), equivMm = o.optNum("equiv_mm"), opticalX = o.optNum("optical_x"),
            isDefault = o.optBoolean("default", false),
            hqSizes = SizeOption.listFromJson(o.optJSONArray("hq_sizes")),
            lqSizes = SizeOption.listFromJson(o.optJSONArray("lq_sizes")),
        )

        private fun JSONObject.optNum(k: String): Double? = if (has(k)) getDouble(k) else null
    }
}

/** 렌즈 시험 전에 카메라 특성에서 읽은 값(Android 의존 없이 계산하려고 따로 둔다). */
data class LensCandidate(
    val cameraId: String,
    val facing: String,
    val focalMm: Double?,
    val sensorWmm: Double?,
    val sensorHmm: Double?,
    val zoomMin: Double,
    val zoomMax: Double,
    /** 공개 목록(cameraIdList)에 있는지 */
    val public: Boolean,
    val hqSizes: List<SizeOption> = emptyList(),
    val lqSizes: List<SizeOption> = emptyList(),
) {
    val equivMm: Double?
        get() = if (focalMm != null && sensorWmm != null && sensorHmm != null && sensorWmm > 0 && sensorHmm > 0) {
            focalMm * DIAG_35MM / sqrt(sensorWmm * sensorWmm + sensorHmm * sensorHmm)
        } else null

    /** 같은 렌즈를 가리키는 다른 ID(숨김 논리 카메라 등)를 걸러 낼 때 쓴다. */
    val signature: String get() = "$facing/$focalMm/$sensorWmm/$sensorHmm/$zoomMin/$zoomMax"

    companion object {
        const val DIAG_35MM = 43.27
    }
}

object Lenses {
    /**
     * 시험을 통과한 후보로 목록을 만든다. 순서: 후면, 전면, 그 밖. 같은 방향 안에서는 넓은 화각부터.
     * 기본 렌즈: 공개 후면 카메라 중 첫 번째(예전 동작과 같음). 없으면 첫 렌즈.
     */
    fun build(passed: List<LensCandidate>): List<LensInfo> {
        if (passed.isEmpty()) return emptyList()
        val def = passed.firstOrNull { it.public && it.facing == "back" } ?: passed.first()
        val baseByFacing = passed.groupBy { it.facing }.mapValues { (f, l) ->
            (if (f == def.facing) def else l.firstOrNull { it.public } ?: l.first()).equivMm
        }
        val order = listOf("back", "front", "external")
        return passed
            .sortedWith(compareBy<LensCandidate>({ order.indexOf(it.facing).let { i -> if (i < 0) 9 else i } }, { it.equivMm ?: Double.MAX_VALUE }))
            .map { c ->
                val base = baseByFacing[c.facing]
                val x = if (c.equivMm != null && base != null && base > 0) r1(c.equivMm!! / base) else null
                LensInfo(
                    id = LensInfo.idFor(c.cameraId), cameraId = c.cameraId, facing = c.facing,
                    kind = kindOf(x), zoomMin = r2(c.zoomMin), zoomMax = r2(c.zoomMax),
                    focalMm = c.focalMm?.let(::r2), equivMm = c.equivMm?.let(::r1), opticalX = x,
                    isDefault = c === def,
                    hqSizes = SizeOption.sorted(c.hqSizes), lqSizes = SizeOption.sorted(c.lqSizes),
                )
            }
    }

    fun kindOf(opticalX: Double?): String = when {
        opticalX == null -> "other"
        opticalX < 0.8 -> "ultrawide"
        opticalX > 1.5 -> "tele"
        else -> "wide"
    }

    /** 실제로 쓸 렌즈와 줌. 설정한 렌즈가 목록에 없거나 실패로 막혔으면 기본 렌즈로 바꾸고 missing=true. */
    data class Choice(val lens: LensInfo, val zoom: Double, val missing: Boolean)

    fun resolve(list: List<LensInfo>, lensId: String, zoom: Double, blocked: Set<String> = emptySet()): Choice? {
        val def = list.firstOrNull { it.isDefault } ?: list.firstOrNull() ?: return null
        if (lensId.isEmpty()) return Choice(def, def.clampZoom(zoom), false)
        val l = list.firstOrNull { it.id == lensId && it.id !in blocked }
        return if (l != null) Choice(l, l.clampZoom(zoom), false) else Choice(def, def.clampZoom(1.0), true)
    }

    fun toJson(list: List<LensInfo>): JSONObject =
        JSONObject().put("lenses", JSONArray().apply { list.forEach { put(it.toJson()) } })

    fun toStore(key: String, list: List<LensInfo>): JSONObject =
        JSONObject().put("key", key).put("lenses", JSONArray().apply { list.forEach { put(it.toStore()) } })

    /** 저장된 목록. [key](기기 빌드·앱 버전)가 다르면 null(다시 시험). */
    fun fromStore(o: JSONObject, key: String): List<LensInfo>? {
        if (o.optString("key") != key) return null
        val a = o.getJSONArray("lenses")
        return (0 until a.length()).map { LensInfo.fromStore(a.getJSONObject(it)) }
    }

    private fun r1(v: Double) = round(v * 10) / 10
    private fun r2(v: Double) = round(v * 100) / 100
}
