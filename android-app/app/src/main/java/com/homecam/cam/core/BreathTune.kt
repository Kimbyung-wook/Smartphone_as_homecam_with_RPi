package com.homecam.cam.core

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * 호흡 측정 시험 값(IFC-07 `breath_tune`). 관리자가 실기에서 값을 바꿔 가며 견주려고 둔다.
 * - 바꾼 키만 담는다. 없는 키는 기본값이고, 기본값은 [BreathEstimator.Config]의 기본값과 같다
 * - "주변도 같은 박자" 검사와 공통 흔들림 검사의 값은 여기에 넣지 않는다(바꿀 수 없음)
 * - 기본값이 아닌 조합은 안전 시험을 통과했다고 볼 수 없다
 */
object BreathTune {
    /** @property int 정수만 받는다, [bool] 참·거짓만 받는다(안에서는 1·0) */
    class Key(val name: String, val default: Double, val min: Double, val max: Double, val int: Boolean = false, val bool: Boolean = false)

    val KEYS = listOf(
        Key("points", 300.0, 100.0, 600.0, int = true),
        Key("move_px", 1.5, 1.0, 4.0),
        Key("move_share", 0.03, 0.01, 0.15),
        Key("window_min_s", 15.0, 10.0, 20.0),
        Key("window_max_s", 20.0, 12.0, 40.0),
        Key("min_amp_px", 0.03, 0.01, 0.10),
        Key("min_ratio", 0.6, 0.4, 0.8),
        Key("min_autocorr", 0.5, 0.3, 0.7),
        Key("ref_min_share", 0.5, 0.3, 0.7),
        Key("calm_s", 2.0, 0.5, 5.0),
        Key("confirm", 3.0, 1.0, 5.0, int = true),
        Key("bpm_min", 12.0, 10.0, 30.0),
        Key("bpm_max", 90.0, 40.0, 150.0),
        Key("join", 0.0, 0.0, 1.0, bool = true),
        Key("settle", 0.0, 0.0, 1.0, bool = true),
    )
    private val BY_NAME = KEYS.associateBy { it.name }

    /** 앱이 알려 주는 규칙(설명용). [check]와 같은 내용 */
    val RULES = listOf("window_min_s<=window_max_s", "bpm_min<bpm_max", "window_min_s*bpm_min/60>=2")

    /**
     * 빠른 선택. 바꾸는 키만 담는다.
     * big_breath: 숨이 커서(2px 넘게) 움직임으로 잘못 보이는 장면. 합성 장면에서 고름(PM 확정)
     * small_breath: 실기 진단을 본 뒤 정한다(그때까지 비어 있음)
     */
    val PRESETS: Map<String, Map<String, Double>> = linkedMapOf("big_breath" to mapOf("move_px" to 3.0), "small_breath" to emptyMap())

    /** 키·값을 바꾸면 올린다(웹이 들고 있는 값이 낡았는지 알 수 있게) */
    const val SPEC_VERSION = 3

    /**
     * PUT /config의 `breath_tune`을 검사한다. null·빈 객체는 null(기본값). 키 순서는 [KEYS]대로 맞춘다.
     * 틀리면 [ConfigException]: 모르는 키·숫자 아님·범위 밖·정수 아님 `bad_tune:<키>`, 객체가 아니면 `bad_tune:breath_tune`,
     * 순서 `tune_order:window`·`tune_order:bpm`, 가장 느린 숨이 구간에 두 번 들어오지 않으면 `tune_order:cycles`
     */
    fun parse(v: Any?): Map<String, Double>? {
        if (v == null || v == JSONObject.NULL) return null
        val o = v as? JSONObject ?: throw ConfigException("bad_tune:breath_tune")
        val got = HashMap<String, Double>()
        for (k in o.keys()) {
            val key = BY_NAME[k] ?: throw ConfigException("bad_tune:$k")
            val n = o.opt(k)
            if (key.bool) {
                if (n !is Boolean) throw ConfigException("bad_tune:$k")
                got[k] = if (n) 1.0 else 0.0
                continue
            }
            if (n !is Number) throw ConfigException("bad_tune:$k")
            val d = n.toDouble()
            if (d.isNaN() || d.isInfinite() || d < key.min || d > key.max) throw ConfigException("bad_tune:$k")
            if (key.int && d != Math.floor(d)) throw ConfigException("bad_tune:$k")
            got[k] = d
        }
        check(got)
        if (got.isEmpty()) return null
        return LinkedHashMap<String, Double>().apply { for (k in KEYS) got[k.name]?.let { put(k.name, it) } }
    }

    private fun check(m: Map<String, Double>) {
        fun v(k: String) = m[k] ?: BY_NAME.getValue(k).default
        if (v("window_min_s") > v("window_max_s")) throw ConfigException("tune_order:window")
        if (v("bpm_min") >= v("bpm_max")) throw ConfigException("tune_order:bpm")
        if (v("window_min_s") * v("bpm_min") / 60 < 2 - 1e-9) throw ConfigException("tune_order:cycles")
    }

    /** 저장·응답용. 정수 키는 정수로 쓴다 */
    fun toJson(m: Map<String, Double>?): Any = m?.let {
        JSONObject().apply { for ((k, d) in it) { val key = BY_NAME.getValue(k); put(k, if (key.bool) d != 0.0 else if (key.int) d.roundToInt() else d) } }
    } ?: JSONObject.NULL

    /** 기본값과 다른 값이 하나라도 있는지(값으로 견줌. 기본값과 같은 값만 넣었으면 거짓) */
    fun tuned(m: Map<String, Double>?): Boolean = m != null && m.any { (k, d) -> d != BY_NAME.getValue(k).default }

    /** 지금 쓰는 값 전체(기본값 포함, IFC-05 `breath_diag.tune`) */
    fun effective(m: Map<String, Double>?): JSONObject = toJson(LinkedHashMap<String, Double>().apply { for (k in KEYS) put(k.name, m?.get(k.name) ?: k.default) }) as JSONObject

    /** 추정기 설정. 기본값이면 [BreathEstimator.Config] 기본값과 같다 */
    fun config(m: Map<String, Double>?, roi: FloatArray?, pointsCap: Int? = null): BreathEstimator.Config {
        fun v(k: String) = m?.get(k) ?: BY_NAME.getValue(k).default
        return BreathEstimator.Config(
            roi = roi,
            maxPoints = points(m, pointsCap),
            minHz = v("bpm_min") / 60,
            maxHz = v("bpm_max") / 60,
            movePx = v("move_px").toFloat(),
            moveShare = v("move_share"),
            minWindowS = v("window_min_s"),
            windowS = v("window_max_s"),
            minAmpPx = v("min_amp_px"),
            minRatio = v("min_ratio"),
            minAutocorr = v("min_autocorr"),
            refMinShare = v("ref_min_share").toFloat(),
            calmS = v("calm_s"),
            confirm = v("confirm").roundToInt(),
            join = v("join") >= 0.5,
            settle = v("settle") >= 0.5,
        )
    }

    /** 쓰는 점 수: 시험 값(없으면 300)과 [PointsGuard]가 줄인 값 가운데 작은 것 */
    fun points(m: Map<String, Double>?, cap: Int?): Int {
        val p = (m?.get("points") ?: BY_NAME.getValue("points").default).roundToInt()
        return if (cap == null) p else minOf(p, cap)
    }

    /**
     * 점을 기본(300)보다 많이 쓸 때 처리가 0.1초 묶음을 따라가지 못하면 스스로 줄인다(150개씩, 300까지). 기본 이하에서는 줄이지 않는다(기본 판정을 바꾸지 않음).
     * [BreathLoad] 창(10초)마다 본다. 첫 창은 시작 직후라 보지 않고, 0.1초 처리 평균이 [STEP_LIMIT_MS]를 넘거나 밀려 건너뛴 프레임이 [SKIP_LIMIT] 이상인 창이 [SLOW_WINDOWS]번 이어지면 줄인다
     */
    class PointsGuard {
        /** 줄인 점 수. null이면 줄이지 않음 */
        var cap: Int? = null
            private set
        private var bad = 0
        private var seen: BreathLoad.Snapshot? = null
        private var skipNext = true

        fun reset() { cap = null; bad = 0; seen = null; skipNext = true }

        /** 새 창을 보고, 점 수를 줄였으면 참. [points]는 지금 쓰는 점 수 */
        fun update(s: BreathLoad.Snapshot?, points: Int): Boolean {
            if (s == null || s === seen) return false
            seen = s
            if (skipNext) { skipNext = false; return false }
            val base = BY_NAME.getValue("points").default.roundToInt()
            if (points <= base) { bad = 0; return false }
            val all = s.frames + s.skipped
            val slow = s.stepMsAvg > STEP_LIMIT_MS || (all > 0 && s.skipped >= SKIP_LIMIT * all)
            bad = if (slow) bad + 1 else 0
            if (bad < SLOW_WINDOWS) return false
            bad = 0
            skipNext = true
            cap = maxOf(base, points - STEP_POINTS)
            return true
        }

        companion object {
            const val STEP_LIMIT_MS = 60.0
            const val SKIP_LIMIT = 0.05
            const val SLOW_WINDOWS = 3
            const val STEP_POINTS = 150
        }
    }

    /** IFC-07 `breath_tune_spec`(GET /config 응답, 읽기 전용) */
    fun spec(): JSONObject = JSONObject().apply {
        put("version", SPEC_VERSION)
        put("keys", JSONObject().apply {
            for (k in KEYS) put(k.name, JSONObject().apply {
                put("type", if (k.bool) "bool" else if (k.int) "int" else "float")
                if (k.bool) put("default", k.default != 0.0)
                else if (k.int) { put("default", k.default.roundToInt()); put("min", k.min.roundToInt()); put("max", k.max.roundToInt()) }
                else { put("default", k.default); put("min", k.min); put("max", k.max) }
            })
        })
        put("rules", JSONArray(RULES))
        put("presets", JSONObject().apply { for ((n, p) in PRESETS) put(n, toJson(p.ifEmpty { null }).let { it as? JSONObject ?: JSONObject() }) })
    }
}
