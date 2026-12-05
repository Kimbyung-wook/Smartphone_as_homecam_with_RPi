package com.homecam.cam.core

/**
 * 인코더가 내보낸 압축 프레임 하나. 버퍼를 복사해 두므로 여러 곳(녹화, 사전 버퍼, 실시간)에서 함께 쓴다.
 * @param ptsUs 카메라 타임스탬프와 같은 시계의 시각(마이크로초)
 */
class Packet(
    val isVideo: Boolean,
    val ptsUs: Long,
    val data: ByteArray,
    val isKey: Boolean,
)

/** 패킷을 받는 쪽. 인코더 스레드에서 불리므로 오래 막으면 안 된다. */
fun interface PacketSink {
    fun onPacket(p: Packet)
}

/**
 * 고화질 사전 버퍼(CAM-04, REC-04). 최근 [keepUs]만큼의 영상·음성 패킷을 키프레임 단위로 들고 있는다.
 * 이벤트가 시작되면 [snapshotFrom]으로 감지 시각보다 앞선 키프레임부터 꺼내 파일 앞에 붙인다.
 */
class PreBuffer(private var keepUs: Long) {
    private val packets = ArrayDeque<Packet>()

    @Synchronized
    fun setKeepUs(us: Long) {
        keepUs = us
    }

    @Synchronized
    fun add(p: Packet) {
        packets.addLast(p)
        prune(p.ptsUs)
    }

    /**
     * 남아 있는 영상 중 가장 오래된 키프레임을 [keepUs]보다 앞으로 두지 않는 선에서 지운다.
     * 항상 키프레임으로 시작하도록 유지한다.
     */
    private fun prune(nowUs: Long) {
        val limit = nowUs - keepUs
        while (true) {
            // 두 번째 키프레임이 limit 이전이면 첫 GOP 전체를 버려도 limit 이후를 덮을 수 있다.
            val idx = secondKeyIndex() ?: break
            if (packets[idx].ptsUs > limit) break
            repeat(idx) { packets.removeFirst() }
        }
        // 맨 앞이 키프레임이 아닌 영상이면(시작 직후) 키프레임까지 버린다.
        while (packets.isNotEmpty() && packets.first().isVideo && !packets.first().isKey) packets.removeFirst()
        // 첫 영상 키프레임보다 앞선 음성은 쓸 수 없으므로 버린다.
        val firstKey = packets.indexOfFirst { it.isVideo && it.isKey }
        if (firstKey > 0) {
            val keyPts = packets[firstKey].ptsUs
            val it = packets.iterator()
            var i = 0
            val keep = ArrayDeque<Packet>()
            while (it.hasNext()) {
                val p = it.next()
                if (i >= firstKey || p.ptsUs >= keyPts) keep.addLast(p)
                i++
            }
            packets.clear()
            packets.addAll(keep)
        }
    }

    private fun secondKeyIndex(): Int? {
        var seen = 0
        for (i in packets.indices) {
            val p = packets[i]
            if (p.isVideo && p.isKey) {
                seen++
                if (seen == 2) return i
            }
        }
        return null
    }

    /** [fromUs] 이전 또는 같은 마지막 키프레임부터 끝까지. 그런 키프레임이 없으면 가장 오래된 키프레임부터. */
    @Synchronized
    fun snapshotFrom(fromUs: Long): List<Packet> {
        var start = -1
        for (i in packets.indices) {
            val p = packets[i]
            if (p.isVideo && p.isKey) {
                if (p.ptsUs <= fromUs || start < 0) start = i
                if (p.ptsUs > fromUs) break
            }
        }
        if (start < 0) return emptyList()
        val keyPts = packets[start].ptsUs
        return packets.drop(start).filter { it.isVideo || it.ptsUs >= keyPts }
    }

    @Synchronized
    fun clear() = packets.clear()

    @Synchronized
    fun spanUs(): Long = if (packets.isEmpty()) 0 else packets.last().ptsUs - packets.first().ptsUs

    @Synchronized
    fun size(): Int = packets.size
}

/** H.264 Annex-B(시작 코드) ↔ 길이 접두(AVCC) 변환. */
object AnnexB {
    /** 시작 코드로 구분된 NAL 단위들을 꺼낸다(시작 코드 제외). */
    fun splitNals(data: ByteArray): List<ByteArray> {
        val starts = ArrayList<Pair<Int, Int>>() // (NAL 시작 위치, 시작 코드 길이)
        var i = 0
        while (i + 2 < data.size) {
            if (data[i].toInt() == 0 && data[i + 1].toInt() == 0) {
                if (data[i + 2].toInt() == 1) {
                    starts += (i + 3) to 3; i += 3; continue
                }
                if (i + 3 < data.size && data[i + 2].toInt() == 0 && data[i + 3].toInt() == 1) {
                    starts += (i + 4) to 4; i += 4; continue
                }
            }
            i++
        }
        if (starts.isEmpty()) return if (data.isEmpty()) emptyList() else listOf(data)
        val out = ArrayList<ByteArray>()
        for (k in starts.indices) {
            val s = starts[k].first
            val e = if (k + 1 < starts.size) starts[k + 1].first - starts[k + 1].second else data.size
            if (e > s) out += data.copyOfRange(s, e)
        }
        return out
    }

    /** 각 NAL 앞에 4바이트 길이를 붙인다(MP4 표본 형식). */
    fun toAvcc(data: ByteArray): ByteArray {
        val nals = splitNals(data)
        val out = ByteArray(nals.sumOf { it.size + 4 })
        var o = 0
        for (n in nals) {
            out[o] = (n.size ushr 24).toByte(); out[o + 1] = (n.size ushr 16).toByte()
            out[o + 2] = (n.size ushr 8).toByte(); out[o + 3] = n.size.toByte()
            System.arraycopy(n, 0, out, o + 4, n.size)
            o += 4 + n.size
        }
        return out
    }
}

/**
 * 음성 표본 시각. 표본 수로 세어 항상 늘어나게 하되, 실제 시계와 [maxDriftUs] 넘게 어긋나면
 * 실제 시계에 다시 맞춘다(통화로 마이크를 넘겨받거나 돌려줄 때 생기는 틈 보정).
 */
class PtsClock(private val sampleRate: Int, private val maxDriftUs: Long = 80_000) {
    private var baseUs = Long.MIN_VALUE
    private var samples = 0L
    private var lastUs = Long.MIN_VALUE

    /** 이번 블록 첫 표본의 시각. [count]는 이번 블록의 표본 수. */
    fun next(count: Int, nowUs: Long): Long =
        // 블록을 다 읽은 시점이 now이므로 블록 첫 표본은 그만큼 앞이다.
        nextAt(count, nowUs - count * 1_000_000L / sampleRate)

    /** [expectedStart]: 이번 블록 첫 표본의 실제 시각(마이크 타임스탬프 등으로 구한 값) */
    fun nextAt(count: Int, expectedStart: Long): Long {
        if (baseUs == Long.MIN_VALUE) {
            baseUs = expectedStart
            samples = 0
        }
        var t = baseUs + samples * 1_000_000L / sampleRate
        if (kotlin.math.abs(t - expectedStart) > maxDriftUs) {
            baseUs = maxOf(expectedStart, lastUs + 1)
            samples = 0
            t = baseUs
        }
        samples += count
        lastUs = t
        return t
    }
}
