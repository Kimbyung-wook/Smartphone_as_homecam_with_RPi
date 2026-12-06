package com.homecam.cam.core

import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.sqrt

/**
 * 움직임 감지(CAM-02, CAP-03, CAP-05). 휘도(Y) 평면을 작은 격자로 줄여 배경과 비교한다.
 * - 배경은 천천히 따라가는 이동 평균이라 해가 지는 정도의 느린 밝기 변화는 무시한다.
 * - 화면 대부분이 한꺼번에 바뀌면 조명 변화로 보고 배경만 다시 잡는다.
 * - 두 번 연속 넘으면 감지로 본다(잡음 억제).
 */
class MotionDetector(
    private val gridW: Int = 64,
    private val gridH: Int = 48,
) {
    private var background: FloatArray? = null
    private var consecutive = 0

    /** 마지막 프레임에서 바뀐 칸의 비율(감지 영역 안, 0~100). 상태 표시용. */
    var lastLevel = 0
        private set

    fun reset() {
        background = null
        consecutive = 0
    }

    /**
     * @param y 휘도 평면. [rowStride] 간격, 픽셀 간격 [pixelStride]
     * @return 이번 프레임에서 움직임으로 판정했는지
     */
    fun process(
        y: ByteArray, width: Int, height: Int, rowStride: Int, pixelStride: Int,
        sensitivity: Int, zones: BooleanArray,
    ): Boolean {
        val small = downsample(y, width, height, rowStride, pixelStride)
        val bg = background
        if (bg == null) {
            background = small
            return false
        }
        // 민감도 0~100 → 칸 밝기 차 문턱 40~8, 바뀐 칸 비율 문턱 8%~0.5%
        val pixelThr = 40f - sensitivity * 0.32f
        val areaThr = 8.0 - sensitivity * 0.075
        var changed = 0
        var counted = 0
        var changedAll = 0
        for (gy in 0 until gridH) {
            val zr = gy * CamConfig.ZONE_ROWS / gridH
            for (gx in 0 until gridW) {
                val i = gy * gridW + gx
                val diff = abs(small[i] - bg[i]) > pixelThr
                if (diff) changedAll++
                val zc = gx * CamConfig.ZONE_COLS / gridW
                if (zones[zr * CamConfig.ZONE_COLS + zc]) {
                    counted++
                    if (diff) changed++
                }
            }
        }
        val total = gridW * gridH
        if (changedAll > total * 0.8) {
            // 조명이 켜지거나 꺼진 경우. 배경만 다시 잡는다.
            background = small
            consecutive = 0
            lastLevel = 0
            return false
        }
        for (i in bg.indices) bg[i] = bg[i] * 0.95f + small[i] * 0.05f
        val pct = if (counted == 0) 0.0 else changed * 100.0 / counted
        lastLevel = pct.toInt()
        consecutive = if (pct >= areaThr) consecutive + 1 else 0
        return consecutive >= 2
    }

    private fun downsample(y: ByteArray, width: Int, height: Int, rowStride: Int, pixelStride: Int): FloatArray {
        val out = FloatArray(gridW * gridH)
        val bw = width / gridW
        val bh = height / gridH
        // 칸마다 4x4 표본만 읽어 평균을 낸다(CPU 절약).
        val stepX = maxOf(1, bw / 4)
        val stepY = maxOf(1, bh / 4)
        for (gy in 0 until gridH) {
            for (gx in 0 until gridW) {
                var sum = 0
                var n = 0
                var yy = gy * bh
                while (yy < (gy + 1) * bh) {
                    var xx = gx * bw
                    val row = yy * rowStride
                    while (xx < (gx + 1) * bw) {
                        val idx = row + xx * pixelStride
                        if (idx < y.size) {
                            sum += y[idx].toInt() and 0xFF
                            n++
                        }
                        xx += stepX
                    }
                    yy += stepY
                }
                out[gy * gridW + gx] = if (n == 0) 0f else sum.toFloat() / n
            }
        }
        return out
    }
}

/**
 * 소리 감지(CAM-02, CAP-04). 1차 구현은 음량 기준이다(TBD-14 1차 승인).
 * 16비트 PCM의 RMS를 dBFS로 바꿔, 문턱을 [minMs] 이상 계속 넘으면 감지로 본다.
 */
class SoundDetector {
    private var aboveMs = 0L

    /** 마지막 블록의 음량(dBFS). 상태 표시용. */
    @Volatile var lastDbfs = -120.0
        private set

    /** @return 이번 블록에서 새로 감지됐는지(넘는 동안 [minMs]마다 한 번씩 true) */
    fun process(pcm: ShortArray, count: Int, sampleRate: Int, thresholdDbfs: Double, minMs: Int): Boolean {
        if (count <= 0) return false
        val db = rmsDbfs(pcm, count)
        lastDbfs = db
        val blockMs = count * 1000L / sampleRate
        if (db >= thresholdDbfs) {
            aboveMs += blockMs
            if (aboveMs >= minMs) {
                aboveMs = 0
                return true
            }
        } else {
            aboveMs = 0
        }
        return false
    }

    companion object {
        fun rmsDbfs(pcm: ShortArray, count: Int): Double {
            var sum = 0.0
            for (i in 0 until count) {
                val s = pcm[i] / 32768.0
                sum += s * s
            }
            val rms = sqrt(sum / count)
            return if (rms <= 1e-6) -120.0 else 20 * log10(rms)
        }
    }
}

/**
 * 감지 결과를 이벤트 구간으로 묶는다(CAM-04).
 * - 첫 감지에서 시작하고, 마지막 감지 뒤 [postRollMs]가 지나면 끝난다.
 * - [maxMs]를 넘으면 끝내고, 감지가 이어지면 바로 다음 이벤트를 시작한다.
 * 고화질 녹화 시작·종료는 공기계가 이 판단으로 정한다(TBD-03 승인).
 */
class EventTracker(
    private val listener: Listener,
) {
    interface Listener {
        fun onEventStart(startMs: Long, trigger: String)
        fun onEventTrigger(trigger: String)
        fun onEventEnd(endMs: Long)
    }

    var active = false
        private set
    /** 진행 중(또는 마지막) 이벤트의 첫 감지 시각. 이벤트 ID(`ev_<ms>`)를 만든다. */
    var startMs = 0L
        private set
    private var lastDetectMs = 0L

    @Synchronized
    fun detect(trigger: String, nowMs: Long, maxMs: Long) {
        if (active && nowMs - startMs >= maxMs) {
            active = false
            listener.onEventEnd(nowMs)
        }
        lastDetectMs = nowMs
        if (!active) {
            active = true
            startMs = nowMs
            listener.onEventStart(nowMs, trigger)
        } else {
            listener.onEventTrigger(trigger)
        }
    }

    /** 주기적으로 불러 끝난 이벤트를 닫는다. */
    @Synchronized
    fun tick(nowMs: Long, postRollMs: Long, maxMs: Long) {
        if (!active) return
        if (nowMs - lastDetectMs >= postRollMs || nowMs - startMs >= maxMs) {
            active = false
            listener.onEventEnd(nowMs)
        }
    }
}

/** RPi에 보낼 감지 메시지(IFC-02)를 종류별로 1초에 한 번까지만 내보낸다. */
class DetectThrottle(private val minIntervalMs: Long = 1_000) {
    private val last = HashMap<String, Long>()
    private val seq = HashMap<String, Long>()

    /** 보내야 하면 새 번호를, 아니면 null을 돌려준다. */
    @Synchronized
    fun next(type: String, nowMs: Long): Long? {
        val prev = last[type]
        if (prev != null && nowMs - prev < minIntervalMs) return null
        last[type] = nowMs
        val n = (seq[type] ?: 0L) + 1
        seq[type] = n
        return n
    }
}

/**
 * 과열 관리(CAM-08, HW-01). 심한 발열이 이어지면 고화질 인코더를 끄고, 충분히 식으면 다시 켠다.
 * thermal_status: 0 없음, 1 약함, 2 보통, 3 심함, 4 이상 위험.
 */
class ThermalGuard(
    private val offStatus: Int = 3,
    private val offAfterMs: Long = 30_000,
    private val onStatus: Int = 1,
    private val onAfterMs: Long = 300_000,
) {
    var hqAllowed = true
        private set
    private var since = -1L

    /** @return 고화질 허용 여부가 바뀌었으면 true */
    fun update(status: Int, nowMs: Long): Boolean {
        val wantChange = if (hqAllowed) status >= offStatus else status <= onStatus
        if (!wantChange) {
            since = -1
            return false
        }
        if (since < 0) since = nowMs
        val need = if (hqAllowed) offAfterMs else onAfterMs
        if (nowMs - since >= need) {
            hqAllowed = !hqAllowed
            since = -1
            return true
        }
        return false
    }

    companion object {
        /** 배터리 온도로 고화질을 끄는 문턱(°C). Android 9(API 28)에는 과열 상태 API가 없어 대신 쓴다(PM 결정) */
        const val BATTERY_OFF_C = 45.0
        /** 배터리 온도로 고화질을 되살리는 문턱(°C) */
        const val BATTERY_ON_C = 40.0

        /**
         * 배터리 온도를 [update]에 넣을 과열 단계로 바꾼다. 문턱 이상이면 3(심함), 되살림 문턱 이하면 1(약함), 사이는 2(보통, 그대로 유지).
         * 끄기 30초·되살리기 5분 유지 조건은 과열 상태 API와 같다
         */
        fun statusFromBatteryTemp(tempC: Double): Int = when {
            tempC >= BATTERY_OFF_C -> 3
            tempC <= BATTERY_ON_C -> 1
            else -> 2
        }
    }
}

/** 코덱 이름 판정(Android 9에서 하드웨어 코덱 여부를 알려 주는 API가 없어서 쓴다) */
object Codecs {
    /** Android 기본 소프트웨어 코덱 이름이면 true */
    fun isSoftwareName(name: String): Boolean {
        val n = name.lowercase()
        return n.startsWith("omx.google.") || n.startsWith("c2.android.") || n.startsWith("omx.ffmpeg.")
    }
}
