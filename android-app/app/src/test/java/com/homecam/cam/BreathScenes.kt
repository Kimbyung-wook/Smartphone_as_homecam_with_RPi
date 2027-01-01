package com.homecam.cam

import com.homecam.cam.core.BreathEstimator
import com.homecam.cam.core.GrayImage
import java.util.Random
import kotlin.math.PI
import kotlin.math.exp
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

/** 소수점 픽셀 이동을 정확히 만들 수 있도록 4배 크기로 그려 둔 무작위 무늬 */
internal class Texture(seed: Long, private val contrast: Float) {
    private val img = synchronized(CACHE) { CACHE.getOrPut(seed) { load(seed) } }

    fun at(x: Float, y: Float) = 120 + contrast * img.sample((x + PAD) * 4, (y + PAD) * 4)

    companion object {
        private const val PAD = 20f
        private const val S = 1450
        /** 무늬 하나가 8MB라 최근 것 12개만 둔다 */
        private val CACHE = object : LinkedHashMap<Long, GrayImage>(16, 0.75f, true) {
            override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Long, GrayImage>?) = size > 12
        }

        /**
         * 만들기가 오래 걸려(1450x1450에 흐리기 40번) 한 번 만든 무늬는 build 폴더에 두고 함께 쓴다(fork끼리, 다음 실행).
         * 값은 만든 그대로 저장해 읽으므로 같다. 만드는 법을 바꾸면 [VERSION]을 올린다
         */
        private const val VERSION = 1
        private val DIR = java.io.File("build/tmp/homecam-texture")

        private val SIZE = S.toLong() * S * 4

        /** 온전한 파일이 있으면 읽고, 없거나 읽다 실패하면(다른 시험 JVM이 만드는 중 등) 직접 그린다 */
        private fun load(seed: Long): GrayImage {
            val f = java.io.File(DIR, "v$VERSION-$seed.bin")
            read(f)?.let { return GrayImage(S, S, it) }
            val g = draw(seed)
            // 온전한 파일이 이미 있으면 덮어쓰지 않는다
            if (f.length() == SIZE) return g
            try {
                val buf = java.nio.ByteBuffer.allocate(S * S * 4)
                buf.asFloatBuffer().put(g.px)
                DIR.mkdirs()
                val tmp = java.io.File.createTempFile("v$VERSION-$seed-", ".tmp", DIR)
                tmp.writeBytes(buf.array())
                if (f.length() == SIZE || !tmp.renameTo(f)) tmp.delete()
            } catch (_: java.io.IOException) {
                // 저장은 다음 실행을 빠르게 할 뿐이다. 실패해도 그린 무늬를 쓴다
            }
            return g
        }

        private fun read(f: java.io.File): FloatArray? = try {
            if (f.length() != SIZE) null
            else f.readBytes().takeIf { it.size.toLong() == SIZE }?.let { b -> FloatArray(S * S).also { java.nio.ByteBuffer.wrap(b).asFloatBuffer().get(it) } }
        } catch (_: java.io.IOException) { null }

        private fun draw(seed: Long): GrayImage {
            val rnd = Random(seed)
            var g = GrayImage(S, S, FloatArray(S * S) { rnd.nextGaussian().toFloat() })
            repeat(40) { g = g.blurred() }
            val sd = sqrt(g.px.sumOf { (it * it).toDouble() } / g.px.size).toFloat()
            for (i in g.px.indices) g.px[i] /= sd
            return g
        }
    }
}

/** 화면 위치(px)와 시각마다의 값. 화소마다 불리므로 Kotlin 함수형(값을 상자에 담아 넘김) 대신 기본형으로 받는다 */
internal fun interface Field { fun at(t: Double, x: Float, y: Float): Float }
/** 화면 위치(px)마다의 배율 */
internal fun interface Depth { fun at(x: Float, y: Float): Float }
/** 화면 위치(px)가 어느 쪽인지 */
internal fun interface Area { fun has(x: Float, y: Float): Boolean }
/** 화면 위치(px)가 몇 번 면인지 */
internal fun interface Zone { fun of(x: Float, y: Float): Int }

/**
 * 합성 침대 영상(320x240). 화면 전체의 침구와, 가운데 타원 모양의 가슴·배.
 * 함수는 모두 시각(초)을 받아 픽셀 단위 이동을 돌려준다.
 */
internal class Scene(
    val chest: ((Double) -> Double)? = null,
    val cameraX: (Double) -> Double = { 0.0 },
    val cameraY: (Double) -> Double = { 0.0 },
    val light: (Double) -> Double = { 1.0 },
    val bodyShift: (Double) -> Double = { 0.0 },
    val noise: Double = 2.0,
    contrast: Float = 25f,
    seed: Long = 1,
    /** 화면 위치(x, y px)마다 카메라 흔들림이 보이는 배율. 가까운 곳이 더 크게 움직인다(원근). null이면 어디나 1 */
    val depth: Depth? = null,
    /** 기기 잡음 제거 세기(0~1, 시각마다). 3x3 평균과 섞는다. null이면 없음 */
    val smooth: ((Double) -> Double)? = null,
    /** 가슴·배 타원을 위에서부터 덮는 이불의 비율(타원 높이 기준 0~1, 시각마다). 이불은 움직이지 않는다 */
    val cover: ((Double) -> Double)? = null,
    /** 시각과 화면 위치(px)마다 더하는 이동(px). 방의 회전·원근처럼 위치마다 다른 흔들림. null이면 없음 */
    val fieldX: Field? = null,
    val fieldY: Field? = null,
    /** 가슴·배 타원의 크기 배율(가까이서 찍으면 크다) */
    val chestScale: Float = 1f,
    /**
     * 숨에 따른 옷의 움직임 모양. 0: 가운데가 가장 큰 위아래 이동, 1: 몸통 전체가 똑같이 위아래 이동,
     * 2: 위에서 찍을 때 가슴이 카메라 쪽으로 오르내려 화면 가운데에서 바깥쪽으로 퍼지는 움직임(가장 큰 점이 [chest] px)
     */
    val profile: Int = 0,
    /** 잡음을 이웃 화소와 섞어(실제 카메라처럼 덩어리진 잡음) 쓴다. 화소 하나의 표준편차는 [noise] 그대로 */
    val noiseCorr: Boolean = false,
) {
    private val bed = Texture(seed, contrast)
    private val cloth = Texture(seed + 100, contrast * 0.6f)
    private val blanket = Texture(seed + 200, contrast * 0.8f)
    private val rnd = Random(seed)

    fun frame(t: Double): ByteArray {
        val out = ByteArray(W * H)
        val cx = cameraX(t).toFloat()
        val cy = cameraY(t).toFloat()
        val c = chest?.invoke(t)?.toFloat() ?: 0f
        val b = bodyShift(t).toFloat()
        val g = light(t)
        val cov = cover?.invoke(t)?.toFloat() ?: 0f
        val n0 = rnd.nextInt(MASK)
        val nz = if (!noiseCorr) null else FloatArray(W * H) { GAUSS[(n0 + it) and MASK] }.let { a ->
            // 가로세로 [1,1,1]/3을 두 번: 표준편차가 0.235배가 되므로 되돌린다
            var g = a
            repeat(2) {
                val o = FloatArray(W * H)
                for (y in 0 until H) for (x in 0 until W) o[y * W + x] = (g[y * W + max(0, x - 1)] + g[y * W + x] + g[y * W + min(W - 1, x + 1)]) / 3
                val o2 = FloatArray(W * H)
                for (y in 0 until H) for (x in 0 until W) o2[y * W + x] = (o[max(0, y - 1) * W + x] + o[y * W + x] + o[min(H - 1, y + 1) * W + x]) / 3
                g = o2
            }
            for (i in g.indices) g[i] *= 4.26f
            g
        }
        for (y in 0 until H) for (x in 0 until W) {
            val k = depth?.at(x.toFloat(), y.toFloat()) ?: 1f
            val sx = x - cx * k - (fieldX?.at(t, x.toFloat(), y.toFloat()) ?: 0f)
            val sy = y - cy * k - (fieldY?.at(t, x.toFloat(), y.toFloat()) ?: 0f)
            val ex = (sx - b - 160) / (60 * chestScale)
            val ey = (sy - 120) / (45 * chestScale)
            val r = ex * ex + ey * ey
            // 가운데가 가장 크게 움직이고 가장자리로 갈수록 작다
            val v = if (chest != null && r < 1f && ey < -1f + 2f * cov) blanket.at(sx, sy)
            else if (chest != null && r < 1f) when (profile) {
                1 -> cloth.at(sx - b, sy - c)
                2 -> { val k2 = c * exp(-r) / (0.4289f * 60 * chestScale); cloth.at(sx - b - k2 * (sx - b - 160), sy - k2 * (sy - 120)) }
                else -> cloth.at(sx - b, sy - c * exp(-r))
            } else bed.at(sx, sy)
            out[y * W + x] = (v * g + (nz?.get(y * W + x) ?: GAUSS[(n0 + y * W + x) and MASK]) * noise).toInt().coerceIn(0, 255).toByte()
        }
        val k = smooth?.invoke(t)?.toFloat() ?: 0f
        if (k > 0f) {
            val src = out.copyOf()
            for (y in 1 until H - 1) for (x in 1 until W - 1) {
                var s = 0
                for (dy in -1..1) for (dx in -1..1) s += src[(y + dy) * W + x + dx].toInt() and 0xFF
                val o = src[y * W + x].toInt() and 0xFF
                out[y * W + x] = (o + (s / 9f - o) * k).toInt().coerceIn(0, 255).toByte()
            }
        }
        return out
    }

    fun run(seconds: Double, est: BreathEstimator = BreathEstimator(), fps: Double = 30.0): List<BreathEstimator.Result> {
        val out = ArrayList<BreathEstimator.Result>()
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            est.addFrame(frame(t), W, H, W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out += it }
        }
        return out
    }

    /** 같은 장면을 추정기 여러 개(영역·설정만 다름)에 함께 넣는다. 프레임은 한 번만 그린다. 추정기는 프레임을 읽기만 하므로 따로 돌린 것과 같다 */
    fun runAll(seconds: Double, ests: List<BreathEstimator>, fps: Double = 30.0): List<List<BreathEstimator.Result>> {
        val out = ests.map { ArrayList<BreathEstimator.Result>() }
        for (i in 0 until (seconds * fps).toInt()) {
            val t = i / fps
            val f = frame(t)
            for ((k, est) in ests.withIndex()) est.addFrame(f, W, H, W, 1, 1_000_000_000L + (t * 1e9).toLong())?.let { out[k] += it }
        }
        return out
    }

    companion object {
        const val W = 320
        const val H = 240
        /** 프레임마다 새로 뽑으면 느려서 미리 만들어 두고 시작 위치만 바꾼다 */
        private const val MASK = (1 shl 20) - 1
        private val GAUSS = Random(9).let { r -> FloatArray(MASK + 1) { r.nextGaussian().toFloat() } }
    }
}

internal fun wave(hz: Double, amp: Double): (Double) -> Double = { amp * sin(2 * PI * hz * it) }
internal fun List<BreathEstimator.Result>.sec(r: BreathEstimator.Result) = (r.tsNs - 1_000_000_000L) / 1e9
internal fun describe(rs: List<BreathEstimator.Result>) = rs.groupingBy { "${it.state}/${it.reason}" }.eachCount().toString()

/** 실제 숨처럼 들숨이 짧고 날숨이 길며, 숨마다 길이(jitter)와 크기가 조금씩 다르다 */
internal class FieldBreath(val hz: Double, val amp: Double, val jitter: Double, seed: Long) : (Double) -> Double {
    private val st = ArrayList<Double>(); private val du = ArrayList<Double>(); private val am = ArrayList<Double>()
    init {
        val rnd = Random(seed)
        var t = -30.0
        while (t < 120) {
            val d = (1 / hz) * (1 + jitter * rnd.nextGaussian()).coerceIn(0.6, 1.6)
            st += t; du += d; am += amp * (1 + 0.2 * rnd.nextGaussian()).coerceIn(0.5, 1.5); t += d
        }
    }
    private fun k(x: Double) = st.binarySearch(x).let { if (it < 0) -it - 2 else it }.coerceIn(0, st.size - 1)
    override fun invoke(x: Double): Double {
        val k = k(x)
        val ph = ((x - st[k]) / du[k]).coerceIn(0.0, 1.0)
        val s = if (ph < 0.4) (1 - kotlin.math.cos(PI * ph / 0.4)) / 2 else (1 + kotlin.math.cos(PI * (ph - 0.4) / 0.6)) / 2
        return am[k] * (2 * s - 1)
    }
    private fun phase(x: Double) = k(x) + ((x - st[k(x)]) / du[k(x)]).coerceIn(0.0, 1.0)
    /** 최근 20초의 실제 호흡수(분당) */
    fun rate(t: Double) = (phase(t) - phase(t - 20)) * 3
}

/** 안전 시험 장면 하나. [group]은 기존 시험의 묶음 번호 */
internal class SafetyCase(val label: String, val roi: FloatArray?, val seconds: Double, val group: Int, val scene: () -> Scene)

/** 느린 흔들림(0.1~0.3Hz) 빈 침대 77장면 × 영역 3가지 = 231장면. 대역 밖의 숨(분당 9·10회)도 넣었다. [noise]는 화소 잡음(덩어리진 잡음) */
internal object SlowSweep {
    private fun sway(hz: Double, a: Double) = { t: Double -> a * sin(2 * PI * hz * t) }
    private val rois = listOf<Pair<String, FloatArray?>>("없음" to null, "가운데32x43" to floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f), "전체" to floatArrayOf(0f, 0f, 1f, 1f))

    fun cases(noise: Double): List<SafetyCase> {
        val sc = ArrayList<Pair<String, () -> Scene>>()
        fun add(name: String, make: () -> Scene) { sc += name to make }
        for (hz in listOf(0.1, 0.15, 0.2, 0.25, 0.3)) for (a in listOf(0.5, 2.0)) {
            add("카메라 흔들림 ${hz}Hz ${a}px") { Scene(null, cameraX = sway(hz, a), cameraY = sway(hz, a * 0.6), noise = noise, noiseCorr = true) }
            for ((ln, room) in listOf<Pair<String, Area>>("방 오른쪽25" to Area { x, _ -> x > 240 }, "방 아래30" to Area { _, y -> y > 168 }, "방 위+왼쪽" to Area { x, y -> y < 48 || x < 48 }))
                add("$ln ${hz}Hz ${a}px") { Scene(null, noise = noise, noiseCorr = true,
                    fieldX = { t, x, y -> if (room.has(x, y)) (a * sin(2 * PI * hz * t)).toFloat() else 0f },
                    fieldY = { t, x, y -> if (room.has(x, y)) (0.5 * a * sin(2 * PI * hz * t)).toFloat() else 0f }) }
            add("침대만 흔들림(방 오른쪽25 정지) ${hz}Hz ${a}px") { Scene(null, noise = noise, noiseCorr = true,
                fieldX = { t, x, _ -> if (x <= 240) (a * sin(2 * PI * hz * t)).toFloat() else 0f }) }
            add("원근 흔들림(아래가 1.6배) ${hz}Hz ${a}px") { Scene(null, cameraY = sway(hz, a), depth = { _, y -> 0.6f + y / 240f }, noise = noise, noiseCorr = true) }
        }
        for (hz in listOf(0.1, 0.15, 0.2, 0.25, 0.3)) for (d in listOf(0.03, 0.08))
            add("밝기 흔들림 ${hz}Hz ±${(d * 100).toInt()}%") { Scene(null, light = { t -> 1 + d * sin(2 * PI * hz * t) }, noise = noise, noiseCorr = true) }
        for (a in listOf(1.0, 3.0)) add("느린 밀림 ${a}px/40초") { Scene(null, cameraX = { t -> a * t / 40 }, cameraY = { t -> 0.5 * a * t / 40 }, noise = noise, noiseCorr = true) }
        add("느린 밀림+0.2Hz 흔들림") { Scene(null, cameraX = { t -> t / 40 + 0.5 * sin(2 * PI * 0.2 * t) }, noise = noise, noiseCorr = true) }
        for (hz in listOf(0.15, 0.17)) for (a in listOf(0.1, 0.3))
            add("대역 밖 숨 ${hz}Hz ${a}px") { Scene(FieldBreath(hz, a / 2, 0.1, 99), noise = noise, noiseCorr = true) }
        return sc.flatMap { (name, make) -> rois.map { r -> SafetyCase("느린 흔들림 잡음 $noise / $name / 영역 ${r.first}", r.second, 50.0, 0, make) } }
    }
}

/** 잡음만 있는 화면: 씨앗 8개 × 잡음1·잡음2 × 영역 3가지, 60초 */
internal object NoiseOnly {
    fun cases(): List<SafetyCase> = buildList {
        for (nz in listOf(6.0, 8.0)) for (seed in 0L until 8L) {
            // 영역 세 가지가 같은 장면을 함께 쓴다(RefSafety가 프레임을 한 번만 그림)
            val make = { Scene(null, noise = nz, noiseCorr = true, seed = 40L + seed, contrast = if (seed % 2 == 0L) 25f else 12f) }
            for (r in listOf<FloatArray?>(null, floatArrayOf(0.34f, 0.285f, 0.32f, 0.43f), floatArrayOf(0f, 0f, 1f, 1f)))
                add(SafetyCase("잡음만 $nz 씨앗 $seed 영역 ${r?.toList()}", r, 60.0, 0, make))
        }
    }
}

/** 디지털 줌 z로 찍은 것처럼: 가운데 1/z를 배율 1로 그려(잡음 포함) 320x240으로 늘린다(쌍선형). 잡음 덩어리도 z배로 커진다 */
internal fun zoomedFrame(sc: Scene, z: Double, t: Double): ByteArray {
    val full = sc.frame(t)
    if (z == 1.0) return full
    val rw = kotlin.math.round(Scene.W / z).toInt(); val rh = kotlin.math.round(Scene.H / z).toInt()
    val x0 = (Scene.W - rw) / 2; val y0 = (Scene.H - rh) / 2
    val out = ByteArray(Scene.W * Scene.H)
    for (y in 0 until Scene.H) for (x in 0 until Scene.W) {
        val fx = ((x + 0.5) / z - 0.5).coerceIn(0.0, rw - 1.0); val fy = ((y + 0.5) / z - 0.5).coerceIn(0.0, rh - 1.0)
        val ix = min(rw - 2, fx.toInt()); val iy = min(rh - 2, fy.toInt()); val ax = fx - ix; val ay = fy - iy
        fun p(a: Int, b: Int) = (full[(y0 + b) * Scene.W + x0 + a].toInt() and 0xFF).toDouble()
        val v = (p(ix, iy) * (1 - ax) + p(ix + 1, iy) * ax) * (1 - ay) + (p(ix, iy + 1) * (1 - ax) + p(ix + 1, iy + 1) * ax) * ay
        out[y * Scene.W + x] = v.toInt().coerceIn(0, 255).toByte()
    }
    return out
}
