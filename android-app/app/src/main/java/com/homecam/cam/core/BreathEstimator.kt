package com.homecam.cam.core

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.roundToLong
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * 영상으로 호흡수를 추정한다. **참고용이며 의료기기도 무호흡 경보기도 아니다.**
 * 규칙적으로 움직이는 것이 호흡인지 다른 것(선풍기 바람, 가벼운 토닥임, 모빌)인지는 영상만으로 확실히 가릴 수 없다.
 *
 * 1. 약 0.1초 동안 들어온 프레임을 평균 낸다. 잡음이 줄고, 빠른 진동이 느린 호흡처럼 보이는 것(에일리어싱)을 막는다.
 * 2. 화면 전체(또는 [Config.roi])에 특징점을 고르게 뿌리고 [FlowTracker]로 따라간다.
 * 3. 점 대부분이 함께 움직인 만큼(카메라·침대 흔들림)을 뺀다.
 * 4. 남은 움직임이 호흡 대역에서 주기적이고, 주기가 같고, 서로 가까운 점 무리를 자동으로 고른다.
 * 5. 고른 점들을 PCA로 합쳐 주기를 구하고, 여러 조건을 모두 통과할 때만 숫자를 낸다.
 *
 * 확실하지 않으면 숫자를 내지 않는다. [State.NO_SIGNAL]은 "호흡이 없다"가 아니라 "잴 수 없다"는 뜻이다.
 * 한 스레드에서만 부른다.
 */
class BreathEstimator(private val cfg: Config = Config()) {
    class Config(
        /** 찾을 범위 [왼쪽, 위, 너비, 높이](0~1). null이면 화면 전체 */
        val roi: FloatArray? = null,
        val maxPoints: Int = 300,
        val minHz: Double = 0.2,
        val maxHz: Double = 1.5,
        /** 0.1초 사이 이보다 많이 움직인 점을 뒤척임으로 본다(px) */
        val movePx: Float = 1.5f,
        /**
         * 0.1초 사이 공통 이동(카메라·침대가 통째로)이 이보다 크면 `common`으로 MOVING(px). [movePx]와 따로 둔다:
         * 시험 값(IFC-07 `breath_tune`)으로 바꿀 수 없고, 분석 영상 크기가 다를 때 그 크기에 맞춰 늘리는 것만 허용한다
         */
        val commonPx: Float = 4.5f,
        /**
         * 놓친 점과 움직인 점을 나눠 판정한다(기본 켬, 사용자 승인 2026-12-30). false는 옛 규칙(움직인 점 + 놓친 점을 함께 셈)으로 시험에서만 쓴다.
         * S21U 실기에서 어두운 방을 가만히 두어도 MOVING이 끝나지 않아 바꿨다
         * - 움직인 점만 [movePx] 문턱 수와 견준다. 놓친 점으로는 MOVING을 만들지 않는다
         *   (어두운 방의 잡음에서는 가만히 있어도 0.1초마다 점의 25% 넘게 놓쳤다 다시 찾는다. 뒤척임은 움직인 점으로 잡힌다)
         * - 점을 다시 고른 직후 첫 비교에서 놓친 점은 나쁜 점으로 보고 뺀다. 기준 영상이 낡았는지는 살아남은 점 수와 견준다
         * - 점이 흔들려 기준 영상을 측정 구간을 채우기 전에 두 번 넘게 다시 잡으면 NO_SIGNAL
         * - 점을 고른 뒤 한 번도 따라가지 못하고 점이 모자라면 MOVING이 아니라 NO_SIGNAL
         *   (평균 휘도가 [DARK_LUMA] 미만이면 `too_dark`, 아니면 `unstable_features`)
         */
        val separateLost: Boolean = true,
        /**
         * 움직인 점 가운데 이웃(점끼리 이어졌다고 볼 거리 안)에 움직인 점이 둘 이상 있거나, 앞 0.1초에 이어 계속 움직인 점만 센다(기본 켬). false는 옛 규칙(흩어진 점도 셈)으로 시험에서만 쓴다.
         * 줌하면 잡음 덩어리가 커져 따로 튀는 점이 늘어, 가만히 있어도 움직인 점이 문턱 수에 닿곤 했다. 뒤척임·토닥임은 이웃한 점이 함께 움직인다
         */
        val clusterMoved: Boolean = true,
        // 아래는 IFC-07 `breath_tune`으로 바꿀 수 있는 값. 기본값은 바꾸기 전 상수와 같다(같은 장면이면 판정이 하나하나 같음)
        /** 움직인 점이 측정 점의 이 비율 이상이면 움직임(최소 3개) */
        val moveShare: Double = 0.03,
        /** 측정 구간: 이만큼 모이면 판정하고([minWindowS]), 이보다 오래된 표본은 버린다([windowS]) */
        val minWindowS: Double = 15.0,
        val windowS: Double = 20.0,
        /** 점의 봉우리 진폭이 이보다 작으면 그 점은 숨으로 보지 않는다(px) */
        val minAmpPx: Double = 0.03,
        /** 묶음 봉우리의 뚜렷함과 자기상관이 이보다 작으면 irregular */
        val minRatio: Double = 0.6,
        val minAutocorr: Double = 0.5,
        /** 공통 흔들림과 맞는(기준과 맞는) 점이 이 비율 미만인 표본을 기준이 어긋난 표본으로 본다 */
        val refMinShare: Float = 0.5f,
        /** 움직임이 그친 뒤 이만큼 잠잠해야 다시 모은다(초) */
        val calmS: Double = 2.0,
        /** 판정이 이만큼 이어져야 숫자를 낸다 */
        val confirm: Int = 3,
        /**
         * 이어 재기(IFC-07 `breath_tune.join`, 기본 끔). 모으는 중이든 숫자를 내는 중이든 짧게 움직였다가 제자리로 돌아오면 앞 표본을 버리지 않고
         * 같은 기준 영상·같은 점으로 이어 모은다. 움직인 동안은 빈 구간으로 두고, 구간이 찼는지는 빈 구간을 뺀 실제 표본 길이로 본다
         */
        val join: Boolean = false,
        /**
         * 자리 잡힘 보기(IFC-07 `breath_tune.settle`, 기본 끔). 움직인 뒤 이불이 천천히 자리 잡는 것을 표본에 섞지 않는다.
         * - 이어 재기 중: 제자리로 돌아오는 중이면 0.5초마다 다시 보며 [calmS] 뒤 최대 [SETTLE_JOIN_S]초 기다린다(MOVING `settling`)
         * - 새로 모을 때: 기다리지 않고 모으되, 움직인 뒤 [TRIM_WATCH_S]초 안에 천천히 옮겨 간 앞부분이 드러나면 그 표본을 버린다
         */
        val settle: Boolean = false,
        /** 측정 구간에 둘 수 있는 빈 구간 수(시험 비교용, 시험 값으로 바꿀 수 없음) */
        val joinMaxGaps: Int = 1,
        /** 빈 구간을 고르게 다시 뽑을 때 채우는 방법(시험 비교용): false면 앞뒤를 직선으로, true면 그 점의 평균(0)으로 */
        val joinFillMean: Boolean = true,
    )

    enum class State { WARMUP, MEASURING, MOVING, NO_SIGNAL }

    /**
     * @property bpm 분당 호흡수 추정값. [State.MEASURING]일 때만 있다
     * @property confidence 0~1. 신호의 주기가 얼마나 뚜렷한지이며, 호흡이 맞을 확률이 아니다
     * @property reason 숫자를 내지 않는 까닭
     * @property region 자동으로 고른 영역 [왼쪽, 위, 너비, 높이](0~1). 화면에 보여 사람이 가슴·배가 맞는지 확인하게 한다
     * @property points 자동으로 고른 특징점 [x, y](0~1). 점수가 높은 순으로 최대 [MAX_SHOWN]개
     * @property vectors [points]와 같은 순서의 [dx, dy](0~1 좌표계). 고른 점이 함께 오르내리는 방향과 상대 크기(가장 큰 점이 길이 1).
     *   점의 순간 위치 변화 ≈ vectors × [Wave.v]. [State.MEASURING]일 때만 있다
     * @property wave 최근 [WAVE_S]초 신호. [State.MEASURING]일 때만 있다
     * @property watch 지금 따라가고 있는 점의 위치 [x, y](0~1). 화면에 고르게 최대 [MAX_SHOWN]개.
     *   [State.WARMUP], [State.MOVING], [State.NO_SIGNAL]에서만 있다(그 밖에는 빈 목록)
     * @property tracks [points] 앞쪽 최대 [MAX_TRACKS]개의 최근 움직임(점마다 실제로 잰 값). [State.MEASURING]일 때만 있다
     */
    class Result(
        val tsNs: Long,
        val state: State,
        val bpm: Double? = null,
        val confidence: Double = 0.0,
        val reason: String? = null,
        val region: FloatArray? = null,
        val points: List<FloatArray> = emptyList(),
        val vectors: List<FloatArray> = emptyList(),
        val wave: Wave? = null,
        /**
         * [State.WARMUP]·`collecting`일 때만: 이대로 가만히 있으면 측정 구간([Config.minWindowS])이 찰 때까지 남은 초(0~15).
         * 모아 둔 첫 표본의 시각으로 센다. 점을 막 다시 골라 표본이 없으면 15. 그 밖에는 null
         */
        val warmupLeftS: Double? = null,
        val watch: List<FloatArray> = emptyList(),
        val tracks: Tracks? = null,
    ) {
        /** 같은 내용에 시각만 바꾼다(평가 사이 0.1초마다 앞 결과를 이어 낼 때) */
        fun at(ts: Long) = Result(ts, state, bpm, confidence, reason, region, points, vectors, wave, warmupLeftS, watch, tracks)

        internal fun withWatch(w: List<FloatArray>) = Result(tsNs, state, bpm, confidence, reason, region, points, vectors, wave, warmupLeftS, w, tracks)
    }

    /**
     * 점마다 실제로 잰 최근 움직임. 공통 흔들림(이동·회전·확대)을 빼고, 점마다 구간의 직선 추세를 없앤 변위다.
     * 주성분으로 되만든 값이 아니다. 확대하지 않은 0~1 좌표의 변위 그대로다.
     * @property endTsNs 마지막 표본의 시각(입력 프레임과 같은 시계)
     * @property dtMs 표본 간격
     * @property idx [Result.points]의 번호
     * @property xy [idx]와 같은 순서. 점마다 [dx0, dy0, dx1, dy1, ...](오래된 것부터). 그 시각에 놓쳤으면 NaN
     */
    class Tracks(val endTsNs: Long, val dtMs: Int, val idx: IntArray, val xy: List<FloatArray>)

    /**
     * 고른 점들의 첫 주성분 신호. 0.1초 간격 표본이고, 분석 구간(최대 20초) 전체 신호의 최대 진폭으로 나눠 -1~1이다.
     * 부호는 앞 평가와 이어지게 맞춘다(들숨·날숨 방향은 영상만으로 정할 수 없다).
     * @property endTsNs 마지막 표본의 시각(입력 프레임과 같은 시계)
     */
    class Wave(val endTsNs: Long, val dtMs: Int, val v: FloatArray)

    /**
     * 한 시점의 추적 결과. x, y는 측정 점(앞쪽 [nMeas]개)의 공통 움직임을 뺀 값이고 놓친 점은 NaN.
     * [ref]는 공통 움직임을 구한 점 가운데 그 움직임과 맞는 점의 비율
     */
    private class Sample(val t: Double, val x: FloatArray, val y: FloatArray, val gx: Float, val gy: Float, val ref: Float)

    var last = Result(0, State.WARMUP, reason = "collecting")
        private set

    /**
     * 0.1초 분석 한 번의 움직임 판정 재료(진단용, IFC-05 `breath_diag`). 추적하지 않은 단계(점 고르기, 점 부족)는 null
     * @property points 추적 중인 점 수(놓친 점 포함), [tracked] 이번에 따라간 점 수
     * @property moved 0.1초 사이 [Config.movePx]보다 많이 움직인 점, [lost] 0.1초 사이 새로 놓친 점
     * @property commonPx 0.1초 사이 공통 이동(px)
     * @property limit moved가 이 값 이상이면 움직임(옛 규칙은 moved + lost)
     * @property cause MOVING을 새로 일으킨 까닭(moved, common, few_points, detector. 옛 규칙은 lost도). 아니면 null
     */
    class MotionStat(val points: Int, val tracked: Int, val moved: Int, val lost: Int, val commonPx: Float, val limit: Int, val cause: String?, val scattered: Int = 0)

    var lastMotion: MotionStat? = null
        private set
    /**
     * 이번 단계에서 실제로 움직임을 잡았으면 그 까닭(common, moved, few_points, detector. 옛 규칙은 lost도), 아니면 null.
     * 움직임이 그친 뒤 잠잠해지기를 기다리는 MOVING에서는 null이다(IFC-02 `move_cause`·`moved_ago_ms`)
     */
    var stepMoveCause: String? = null
        private set
    /** 이번 0.1초에 움직였지만 이웃에 움직인 점이 없어 세지 않은 점 수(진단용) */
    var lastScattered = 0
        private set
    /** 앞 0.1초에 움직인 점(점 번호). 기준 영상을 다시 잡으면 지운다 */
    private var moverFlags: BooleanArray? = null

    /**
     * 판정(1초에 한 번) 한 번의 재료(진단용, IFC-05 `breath_diag.last_eval`). 주파수는 호흡수와 같은 뜻이라 넣지 않는다.
     * @property reason 판정 결과(`measuring`, `confirming` 또는 NO_SIGNAL의 까닭)
     * @property valid 구간 내내 따라간 측정 점, [ampPts] 그중 제 봉우리 진폭이 [Config.minAmpPx] 이상, [ratioPts] 그중 봉우리 비율도 [MIN_POINT_RATIO] 이상(무리 후보)
     * @property ampMaxPx, [ampMedPx] 측정 점마다 호흡 대역 봉우리 진폭(px)의 최대·가운데값
     * @property group 마지막으로 고른 무리의 점 수(없으면 0), [groupAmpPx] 그 무리의 숨 주기 진폭 평균(px)
     * @property peakRatio 무리 신호의 봉우리 비율, [autocorr] 자기상관, [peakAtEdge] 봉우리가 호흡 대역 끝에 붙었는지
     * @property explained 주성분이 설명한 몫(0~1), [excluded] 둘러싸이지 않아 뺀 무리 수
     * @property recentShare 최근 4초 신호 크기 / 구간 전체(signal_faded 판정), [backPx] 공통 흔들림의 숨 주기 진폭(px)
     * @property outsideShare 숨 후보 밖을 보는 점 중 숨 주기로 크게 움직인 점의 비율, [refAvg] 기준과 맞는 점 비율의 구간 평균
     * @property stillAmpPx 무리 밖 점(측정 점과 둘레 기준 점)의 숨 주기 진폭 가운데값(px). 그 자리의 잡음 크기로 본다
     * 계산하지 못한 단계는 null
     */
    class EvalStat(
        val reason: String, val valid: Int, val ampPts: Int, val ratioPts: Int, val ampMaxPx: Double?, val ampMedPx: Double?,
        val group: Int, val groupAmpPx: Double?, val peakRatio: Double?, val autocorr: Double?, val peakAtEdge: Boolean?,
        val explained: Double?, val excluded: Int, val recentShare: Double?, val backPx: Double?, val outsideShare: Double?, val refAvg: Double,
        val stillAmpPx: Double? = null,
    )

    /** 이번 0.1초 분석에서 판정했으면 그 재료, 아니면 null(진단용) */
    var lastEval: EvalStat? = null
        private set

    /**
     * 이번 0.1초 분석에서 측정 구간(15초)을 채우기 전에 점을 다시 골랐으면 그 까닭, 아니면 null(진단용).
     * `motion`(뒤척임·흔들림), `stale`(점을 많이 놓쳐 기준 영상이 낡음), `lost_at_start`(고른 점을 처음부터 따라가지 못함),
     * `few_points`(고른 점이 12개 미만이라 다시 찾음). 움직임 뒤 기다리는 동안 다시 고르는 것은 세지 않는다
     */
    var lastRestart: String? = null
        private set
    /** 이번 0.1초 분석에서 이어 재기를 판단했으면 그 결과(`joined` 또는 잇지 않은 까닭, IFC-05 `breath_diag.join_by`), 아니면 null */
    var lastJoin: String? = null
        private set
    /** 이번 0.1초 분석의 자리 잡힘 결과(`joined_late`·`trimmed`·`none`, IFC-05 `breath_diag.settle_by`)와 버린 길이(초) */
    var lastSettle: String? = null
        private set
    var lastTrimmedS = 0.0
        private set
    /** 마지막 0.1초 묶음의 평균 휘도(0~255)와 묶은 프레임 수(진단용) */
    var lastLuma = 0f
        private set
    var lastBucketFrames = 0
        private set
    /** 점을 다시 고른 직후 첫 비교에서 살아남은 점 수(기준 영상이 낡았는지 볼 때 씀) */
    private var survivors = 0
    /** 측정 구간을 채우지 못하고 점이 낡아 다시 고른 횟수(이어서) */
    private var staleRefreshes = 0
    /** 마지막으로 기준 영상을 `bad_reference`로 다시 잡은 시각(초), 지금 기준이 그렇게 잡은 것인지 */
    private var badRefT = Double.NEGATIVE_INFINITY
    private var afterBadRef = false
    /** 다시 잡은 기준에서도 모자라 또 다시 잡았는지(그 뒤 5초가 모일 때까지도 no_reference로 알린다) */
    private var badRefRepeat = false
    /** 이번 0.1초 구간에 바깥(기존 움직임 감지)이 움직임이라고 본 프레임이 있었는지 */
    private var bucketMotion = false

    private var sum = IntArray(0)
    private var w = 0
    private var h = 0
    private var bucketN = 0
    private var bucketStart = 0L
    private var bucketTs = 0L
    private var prevTs = 0L

    private var tracker: FlowTracker? = null
    /**
     * [tracker]의 앞쪽 이 수만큼이 측정 점(호흡 후보, 움직인 점 판정, 화면 표시). 나머지는 측정 영역 둘레의 기준 점으로,
     * 공통 흔들림을 구하는 데만 쓴다. 영역이 없으면 모두 측정 점
     */
    private var nMeas = 0
    private var refT = 0.0
    private val samples = ArrayDeque<Sample>()

    /** 이어 재기 중인 움직임. [startT] 처음 움직인 때, [tracked] 움직이기 직전 따라가던 측정 점 수 */
    private class Gap(val startT: Double, val tracked: Int, val preX: FloatArray, val preY: FloatArray) {
        /** 점마다 움직이기 전 자리에서 가장 멀리 벗어난 거리(px). 이것이 [Config.movePx]를 넘은 점이 움직인 점이다 */
        val maxDev = FloatArray(preX.size)
        /** 움직임 판정에 쓰는 앞 두 단계(표본 구간에는 넣지 않음) */
        var last: Sample? = null
        var last2: Sample? = null
        /** 움직임이 그친 뒤 [JOIN_SETTLE_S]가 지난 표본(이으면 구간에 넣음) */
        val post = ArrayList<Sample>()
        /** 자리 잡힘 보기: 다음에 잇기를 볼 때와, 앞에 본 움직인 점 어긋남의 가운데값(px) */
        var nextCheckT = Double.NEGATIVE_INFINITY
        var offMed = Float.NaN
        fun push(s: Sample) {
            last2 = last; last = s
            for (i in preX.indices) {
                if (s.x[i].isNaN() || preX[i].isNaN()) continue
                val d = hypot(s.x[i] - preX[i], s.y[i] - preY[i])
                if (d > maxDev[i]) maxDev[i] = d
            }
        }
    }
    private var gap: Gap? = null
    /** 이은 뒤 점마다 빼는 자리 차이(px, 점 번호 순 x·y). 점을 다시 고르면 버린다 */
    private var joinOffX: FloatArray? = null
    private var joinOffY: FloatArray? = null
    /** 측정 구간 안의 빈 구간 [앞 마지막 표본 시각, 뒤 첫 표본 시각]. 오래된 것부터 */
    private val gaps = ArrayDeque<DoubleArray>()
    /** 마지막으로 이은 움직임의 시작과, 이은 뒤 첫 표본 시각 */
    private var joinGapStartT = Double.NEGATIVE_INFINITY
    private var joinPostT = Double.NEGATIVE_INFINITY
    private var joinRefined = true
    /** 자리 잡힘 보기: 움직임으로 새로 모으기 시작한 때부터 이때까지 앞부분 버리기를 본다. 이번에 버렸는지 */
    private var trimUntilT = Double.NEGATIVE_INFINITY
    private var trimmedNow = false
    private var trimCheckT = Double.NEGATIVE_INFINITY
    private var moving = false
    private var lastMoveT = 0.0
    private var nextEvalT = 0.0
    private var streak = 0
    private var streakHz = 0.0

    // 부호 잇기: 앞 평가의 신호(0.1초 격자, 시작 시각)와 점·방향
    private var prevSig: FloatArray? = null
    private var prevT0 = 0.0
    private var prevPts: List<FloatArray> = emptyList()
    private var prevVec: List<FloatArray> = emptyList()

    fun reset() {
        bucketN = 0
        tracker = null
        moverFlags = null
        samples.clear()
        clearJoin()
        moving = false
        streak = 0
        staleRefreshes = 0
        badRefT = Double.NEGATIVE_INFINITY
        afterBadRef = false
        badRefRepeat = false
        lastShakeT = Double.NEGATIVE_INFINITY
        nextEvalT = 0.0
        // 옛 측정값을 남기지 않는다
        last = Result(last.tsNs, State.WARMUP, reason = "collecting")
        prevSig = null
        prevPts = emptyList()
        prevVec = emptyList()
    }

    /**
     * 프레임 하나를 넣는다. 모든 프레임을 넣어야 진동을 거를 수 있다(미리 솎아내지 않는다).
     * @param externalMotion 이 프레임에서 바깥(공기계의 기존 움직임 감지)이 움직임이라고 봤는지. 그 구간은 MOVING으로 멈춘다
     * @return 새 결과가 나왔으면 그 결과, 아니면 null
     */
    fun addFrame(y: ByteArray, width: Int, height: Int, rowStride: Int, pixelStride: Int, tsNs: Long, externalMotion: Boolean = false): Result? {
        if (width != w || height != h) {
            reset()
            w = width
            h = height
            sum = IntArray(w * h)
        } else if (prevTs != 0L && (tsNs <= prevTs || tsNs - prevTs > GAP_NS)) {
            // 프레임이 끊기면 앞뒤를 이어 붙이지 않는다
            reset()
        }
        prevTs = tsNs
        var out: Result? = null
        if (bucketN > 0 && tsNs - bucketStart >= BUCKET_NS) out = finishBucket()
        if (bucketN == 0) {
            bucketStart = tsNs
            bucketTs = 0
            sum.fill(0)
            bucketMotion = false
        }
        if (externalMotion) bucketMotion = true
        for (r in 0 until h) {
            var i = r * rowStride
            val o = r * w
            for (c in 0 until w) {
                sum[o + c] += y[i].toInt() and 0xFF
                i += pixelStride
            }
        }
        bucketTs += tsNs - bucketStart
        bucketN++
        return out
    }

    private fun finishBucket(): Result {
        val img = GrayImage(w, h)
        val k = 1f / bucketN
        var ls = 0.0
        for (i in 0 until w * h) { img.px[i] = sum[i] * k; if (i and 15 == 0) ls += img.px[i] }
        lastLuma = (ls / ((w * h + 15) / 16)).toFloat()
        lastBucketFrames = bucketN
        val ts = bucketStart + bucketTs / bucketN
        bucketN = 0
        lastMotion = null
        lastEval = null
        lastRestart = null
        lastJoin = null
        lastSettle = null
        lastTrimmedS = 0.0
        return step(Pyramid.build(img), ts, bucketMotion).let { r ->
            if (r.state == State.MEASURING || r.watch.isNotEmpty()) r else r.withWatch(watchPoints())
        }.also { last = it }
    }

    private fun step(pyr: Pyramid, ts: Long, external: Boolean = false): Result {
        stepMoveCause = null
        val t = ts / 1e9
        val tr = tracker
        if (tr == null) {
            refresh(pyr, t)
            return waiting(ts)
        }
        if (nMeas < MIN_POINTS) {
            if (t - refT >= 2) refresh(pyr, t, "few_points")
            return waiting(ts)
        }
        val wasOk = tr.ok.copyOf()
        val g = gap
        val prev = if (g != null) g.last else samples.lastOrNull()
        val prev2 = if (g != null) g.last2 else samples.getOrNull(samples.size - 2)
        val firstStep = g == null && samples.isEmpty()
        tr.track(pyr)
        val s = removeCommonMotion(tr, t)?.let(::shifted)
        if (s == null && cfg.separateLost && firstStep) {
            // 고른 점을 처음부터 따라가지 못함(어둡거나 무늬가 약함). 움직임이 아니라 잴 수 없음
            lastMotion = MotionStat(nMeas, okMeas(tr), 0, (0 until nMeas).count { wasOk[it] } - okMeas(tr), 0f, 0, null)
            if (t - refT >= 2) refresh(pyr, t, "lost_at_start")
            streak = 0
            return unstable(ts)
        }
        val cause = if (s == null) {
            lastMotion = MotionStat(nMeas, okMeas(tr), 0, 0, 0f, 0, "few_points")
            "few_points"
        } else {
            moved(s, prev, prev2, wasOk, tr, firstStep) ?: if (external && !explainedByShake(s)) "detector" else null
        }
        if (cause != null && lastMotion?.cause == null) lastMotion = lastMotion?.let { MotionStat(it.points, it.tracked, it.moved, it.lost, it.commonPx, it.limit, cause, it.scattered) }
        if (cause != null) {
            stepMoveCause = cause
            val first = !moving
            moving = true
            lastMoveT = t
            streak = 0
            if (g != null) {
                // 이어 재기 중 다시 움직임: 짧고 같은 종류면 계속 기다리고, 아니면 버리고 새로 모은다
                val why = joinBreak(cause, t, g)
                if (why == null) { g.push(s!!); g.post.clear(); return Result(ts, State.MOVING, reason = "moving") }
                lastJoin = why
                gap = null
            } else if (cfg.join && first) {
                // 움직임이 막 시작될 때만 판단한다(잠잠해지기를 기다리는 중의 움직임은 전처럼 다시 고름)
                val why = joinStart(cause, t)
                if (why == null) {
                    val pre = samples.filter { t - it.t <= levelS() }
                    gap = Gap(t, (0 until nMeas).count { wasOk[it] }, FloatArray(nMeas) { i -> level(pre) { it.x[i] } }, FloatArray(nMeas) { i -> level(pre) { it.y[i] } })
                        .also { it.push(s!!) }
                    return Result(ts, State.MOVING, reason = "moving")
                }
                lastJoin = why
            }
            refresh(pyr, t, "motion")
            return Result(ts, State.MOVING, reason = "moving")
        }
        if (g != null) {
            g.push(s!!)
            if (t - lastMoveT >= JOIN_SETTLE_S) g.post += s
            if (t - lastMoveT < cfg.calmS) return Result(ts, State.MOVING, reason = "moving")
            if (t < g.nextCheckT) return Result(ts, State.MOVING, reason = "settling")
            val late = t - lastMoveT - cfg.calmS
            // 자리 잡힘 보기: 늦게 볼 때는 최근 표본만으로 자리를 잰다(앞은 아직 옮겨 가던 중)
            val post = if (cfg.settle && g.nextCheckT > Double.NEGATIVE_INFINITY) g.post.filter { t - it.t <= SETTLE_LEVEL_S } else g.post
            val before = g.offMed
            val why = join(tr, g, post)
            if (why == "offset" && cfg.settle && late + SETTLE_STEP_S <= SETTLE_JOIN_S + 1e-9 && (before.isNaN() || g.offMed < before - SETTLE_SHRINK_PX)) {
                // 제자리로 돌아오는 중: 0.5초 뒤 다시 본다
                g.nextCheckT = t + SETTLE_STEP_S
                return Result(ts, State.MOVING, reason = "settling")
            }
            gap = null
            moving = false
            lastJoin = why
            if (why != "joined") { refresh(pyr, t, "motion"); watchTrim(t); return waiting(ts) }
            if (late > 1e-9) lastSettle = "joined_late"
            trim(t)
            return joinWaiting(ts, t)
        }
        samples.addLast(s!!) // cause가 null이면 s도 null이 아니다
        if (firstStep) survivors = okMeas(tr)
        trim(t)

        if (moving) {
            if (t - lastMoveT < cfg.calmS) {
                if (t - refT >= 0.5) refresh(pyr, t)
                return Result(ts, State.MOVING, reason = "moving")
            }
            moving = false
            refresh(pyr, t)
            watchTrim(t)
            return waiting(ts)
        }
        if (okMeas(tr) < (if (cfg.separateLost) survivors else nMeas) * 0.6) {
            // 조명이 바뀌는 등으로 기준 영상이 낡았다
            val filled = span(t) >= cfg.minWindowS
            refresh(pyr, t, "stale")
            if (cfg.separateLost) {
                staleRefreshes = if (filled) 0 else staleRefreshes + 1
                if (staleRefreshes >= 2) return unstable(ts)
            }
            return waiting(ts)
        }
        // 움직임 없이 기준과 맞는 점이 모자란 때가 이어지면(흐린 기준, 거치대·침구가 천천히 자리 잡음) 기준 영상을 다시 잡는다.
        // 다시 잡아도 같으면(방과 침대가 따로 움직임) 모으는 중이 아니라 no_reference로 알린다. 판정 문턱은 그대로다
        // - 최근 5초의 80% 넘게 모자람(빨리 풀기), 또는 구간이 찼고 판정의 no_reference 조건(20% 넘게 모자람)과 같음
        val recentLow = lowShare(t, BAD_REF_S)
        if (recentLow != null) {
            val allLow = lowShare(t, cfg.windowS)!!
            val bad = recentLow > BAD_REF_SHARE || (span(t) >= cfg.minWindowS && allLow > REF_LOW_LIMIT)
            if (bad && t - badRefT >= BAD_REF_GAP_S) {
                val again = afterBadRef
                badRefT = t
                refresh(pyr, t, "bad_reference")
                badRefRepeat = again
                return if (again) fail(ts, "no_reference") else waiting(ts)
            }
            // 다시 잡은 기준에서도 모자라면 모으는 중이 아니라 no_reference
            if (afterBadRef && allLow > REF_LOW_LIMIT) return fail(ts, "no_reference")
            badRefRepeat = false
        } else if (afterBadRef && badRefRepeat) {
            return fail(ts, "no_reference")
        }
        if (cfg.separateLost && staleRefreshes >= 2 && span(t) < cfg.minWindowS) return unstable(ts)
        if (span(t) >= cfg.minWindowS) staleRefreshes = 0
        if (cfg.settle) trimSettling(t)
        if (span(t) < cfg.minWindowS) return waiting(ts, t)
        if (t - joinPostT < JOIN_POST_S) return joinWaiting(ts, t)
        if (!joinRefined) refineJoin()
        if (t < nextEvalT) return last.at(ts)
        nextEvalT = t + 1.0 - 0.01
        return evaluate(tr, ts)
    }

    /** 지금 따라가고 있는 점의 위치(0~1). 많으면 서로 가장 먼 점부터 골라 화면에 고르게 [MAX_SHOWN]개 */
    private fun watchPoints(): List<FloatArray> {
        val tr = tracker ?: return emptyList()
        val p = (0 until nMeas).filter { tr.ok[it] }.map { floatArrayOf((tr.points[it].x + tr.dx[it]) / w, (tr.points[it].y + tr.dy[it]) / h) }
        if (p.size <= MAX_SHOWN) return p
        val d = FloatArray(p.size) { Float.MAX_VALUE }
        val out = ArrayList<FloatArray>(MAX_SHOWN)
        var k = 0
        repeat(MAX_SHOWN) {
            out += p[k]
            var best = 0
            for (i in p.indices) {
                d[i] = min(d[i], hypot(p[i][0] - p[k][0], p[i][1] - p[k][1]))
                if (d[i] > d[best]) best = i
            }
            k = best
        }
        return out
    }

    /**
     * [Tracks]를 만든다. [TRACK_S]초를 [TRACK_DT_MS] 간격으로, 그 시각에 가장 가까운 표본(반 간격 안)의 값을 쓴다.
     * 없거나 놓친 표본은 NaN으로 두고 이어 채우지 않는다. 추세는 값이 있는 표본만으로 맞춘 직선이다
     */
    private fun tracks(ids: List<Int>): Tracks {
        val dt = TRACK_DT_MS / 1000.0
        val m = (TRACK_S / dt).roundToInt() + 1
        val end = samples.last().t
        val near = IntArray(m) { j ->
            val t = end - (m - 1 - j) * dt
            var best = -1
            var bd = dt / 2
            for (k in samples.indices.reversed()) {
                val d = abs(samples[k].t - t)
                if (d < bd) { bd = d; best = k }
                if (samples[k].t < t - dt) break
            }
            best
        }
        fun series(get: (Sample) -> Float, scale: Float): FloatArray {
            val v = FloatArray(m) { j -> if (near[j] < 0) Float.NaN else get(samples[near[j]]) / scale }
            var n = 0; var sx = 0.0; var sy = 0.0; var sxx = 0.0; var sxy = 0.0
            for (j in 0 until m) if (!v[j].isNaN()) { n++; sx += j; sy += v[j]; sxx += j * j; sxy += j * v[j] }
            if (n == 0) return v
            val den = n * sxx - sx * sx
            val b = if (n >= 2 && den != 0.0) (n * sxy - sx * sy) / den else 0.0
            val a = (sy - b * sx) / n
            for (j in 0 until m) if (!v[j].isNaN()) v[j] = (v[j] - (a + b * j)).toFloat()
            return v
        }
        val xy = ids.map { i ->
            val x = series({ it.x[i] }, w.toFloat())
            val y = series({ it.y[i] }, h.toFloat())
            FloatArray(2 * m) { if (it % 2 == 0) x[it / 2] else y[it / 2] }
        }
        return Tracks((end * 1e9).roundToLong(), TRACK_DT_MS, IntArray(ids.size) { it }, xy)
    }

    /** 점을 믿고 따라갈 수 없음([Config.separateLost]). 어두우면 too_dark */
    private fun unstable(ts: Long): Result {
        streak = 0
        return Result(ts, State.NO_SIGNAL, reason = if (lastLuma < DARK_LUMA) "too_dark" else "unstable_features")
    }

    /** @param t 지금 시각(초). 모아 둔 표본이 있으면 남은 준비 시간을 셀 때 쓴다 */
    private fun waiting(ts: Long, t: Double? = null): Result {
        val few = tracker == null || nMeas < MIN_POINTS
        if (few) return Result(ts, State.NO_SIGNAL, reason = "few_features")
        val left = if (samples.isEmpty() || t == null) cfg.minWindowS else (cfg.minWindowS - span(t)).coerceIn(0.0, cfg.minWindowS)
        return Result(ts, State.WARMUP, reason = "collecting", warmupLeftS = left)
    }

    /** 지금 영상을 새 기준으로 삼고 특징점을 다시 고른다. 모아 둔 신호는 버린다. */
    /** 최근 [span]초 표본 가운데 기준과 맞는 점이 [Config.refMinShare] 미만인 표본의 비율. 표본이 [BAD_REF_S]초만큼 모이지 않았으면 null */
    private fun lowShare(t: Double, span: Double): Double? {
        if (samples.isEmpty() || t - samples.first().t < BAD_REF_S) return null
        var n = 0
        var low = 0
        for (i in samples.indices.reversed()) {
            val s = samples[i]
            if (t - s.t > span) break
            n++
            if (s.ref < cfg.refMinShare) low++
        }
        return if (n > 0) low.toDouble() / n else null
    }

    private fun refresh(pyr: Pyramid, t: Double, why: String? = null) {
        // bad_reference는 구간이 찼어도 센다(진단)
        if (why != null && (why == "bad_reference" || samples.isEmpty() || span(t) < cfg.minWindowS)) lastRestart = why
        afterBadRef = why == "bad_reference"
        badRefRepeat = false
        val r = cfg.roi
        val area = if (r == null) PxRect(0, 0, w, h)
        else PxRect((r[0] * w).toInt(), (r[1] * h).toInt(), ((r[0] + r[2]) * w).toInt(), ((r[1] + r[3]) * h).toInt())
        val meas = Corners.detect(pyr.levels[0], area, cfg.maxPoints)
        // 측정 영역이 있으면 영역 둘레(사방으로 영역 크기만큼)의 점도 기준으로 따라간다. 영역이 가슴에 꼭 맞아도 둘레의 침구로 흔들림을 구한다
        val ring = if (r == null) emptyList() else {
            val ra = PxRect(max(0, 2 * area.left - area.right), max(0, 2 * area.top - area.bottom), min(w, 2 * area.right - area.left), min(h, 2 * area.bottom - area.top))
            val all = (ra.right - ra.left).toDouble() * (ra.bottom - ra.top)
            val inner = (area.right - area.left).toDouble() * (area.bottom - area.top)
            if (all - inner < 1) emptyList()
            else Corners.detect(pyr.levels[0], ra, (RING_POINTS * all / (all - inner)).roundToInt().coerceAtMost(4 * RING_POINTS))
                .filter { it.x < area.left || it.x >= area.right || it.y < area.top || it.y >= area.bottom }
        }
        tracker = FlowTracker(pyr, meas + ring)
        clearJoin()
        moverFlags = null
        nMeas = meas.size
        refT = t
        samples.clear()
        streak = 0
        nextEvalT = 0.0
    }

    // ---- 이어 재기(Config.join) ----

    private fun clearJoin() {
        gap = null
        joinOffX = null
        joinOffY = null
        gaps.clear()
        trimUntilT = Double.NEGATIVE_INFINITY
        joinGapStartT = Double.NEGATIVE_INFINITY
        joinPostT = Double.NEGATIVE_INFINITY
        joinRefined = true
    }

    /** 모은 표본의 실제 길이(초): 첫 표본부터 [t]까지에서 빈 구간을 뺀 것. 빈 구간이 없으면 t − 첫 표본 */
    private fun span(t: Double): Double {
        if (samples.isEmpty()) return 0.0
        var s = t - samples.first().t
        for (g in gaps) if (g[0] >= samples.first().t) s -= g[1] - g[0] - STEP_S
        return s
    }

    /** 오래된 표본을 버린다(실제 길이 [Config.windowS]까지). 구간 밖으로 나간 빈 구간도 버린다 */
    private fun trim(t: Double) {
        while (samples.size > 1 && span(t) > cfg.windowS) samples.removeFirst()
        while (gaps.isNotEmpty() && gaps.first()[0] < samples.first().t) gaps.removeFirst()
    }

    /** 이은 뒤 점마다 자리 차이를 뺀 표본 */
    private fun shifted(s: Sample): Sample {
        val ox = joinOffX ?: return s
        val oy = joinOffY!!
        return Sample(s.t, FloatArray(s.x.size) { s.x[it] - ox[it] }, FloatArray(s.y.size) { s.y[it] - oy[it] }, s.gx, s.gy, s.ref)
    }

    /** 움직임이 시작될 때 이어 재기를 해 볼지. 해 보면 null, 아니면 그 까닭 */
    private fun joinStart(cause: String, t: Double): String? = when {
        cause != "moved" && cause != "detector" -> cause
        // 앞부분이 짧으면 잇기보다 새로 모으는 편이 낫다
        span(t) < JOIN_MIN_PRE_S -> "short_pre"
        // 빈 구간은 측정 구간에 [Config.joinMaxGaps]개까지(토닥임처럼 되풀이되는 움직임을 이어 붙이지 않음)
        gaps.size >= cfg.joinMaxGaps -> "repeat"
        else -> null
    }

    /** 이어 재기를 기다리는 중 또 움직였을 때 그만둘지. 계속 기다리면 null */
    private fun joinBreak(cause: String, t: Double, g: Gap): String? = when {
        cause != "moved" && cause != "detector" -> cause
        t - g.startT > JOIN_MAX_S -> "long"
        else -> null
    }

    /**
     * 움직임이 그치고 [Config.calmS]가 지났을 때 앞 표본에 이을지 본다. 이으면 "joined", 아니면 그 까닭.
     * 같은 기준 영상에서 같은 점을 다시 찾았고(따라가는 점), 공통 흔들림과 맞으며(기준), 점이 움직이기 전 자리로 돌아왔어야 한다(자리)
     */
    private fun join(tr: FlowTracker, g: Gap, post: List<Sample> = g.post): String {
        if (okMeas(tr) < g.tracked * JOIN_TRACKED) return "tracked"
        if (post.size < JOIN_MIN_POST) return "tracked"
        if (post.count { it.ref < cfg.refMinShare } > post.size * REF_LOW_LIMIT) return "reference"
        val n = tr.points.size
        val pre = samples.filter { g.startT - it.t <= levelS() }
        val ox = FloatArray(n); val oy = FloatArray(n)
        val far = ArrayList<Float>()
        for (i in 0 until n) {
            val a = level(pre) { it.x[i] }; val b = level(post) { it.x[i] }
            val c = level(pre) { it.y[i] }; val d = level(post) { it.y[i] }
            if (a.isNaN() || b.isNaN() || c.isNaN() || d.isNaN()) { ox[i] = Float.NaN; oy[i] = Float.NaN; continue }
            ox[i] = b - a; oy[i] = d - c
            if (i < nMeas) far += hypot(ox[i], oy[i])
        }
        if (far.size < MIN_POINTS) return "tracked"
        far.sort()
        g.offMed = far[far.size / 2]
        if (far[far.size / 2] > JOIN_OFFSET_PX || far.count { it > JOIN_FAR_PX } > far.size * JOIN_FAR_SHARE) return "offset"
        // 움직인 점(움직이는 동안 movePx 넘게 벗어난 점)만 따로 본다. 가만히 있던 침구 점이 많으면 위의 가운데값으로는 몸이 옮겨 간 것을 놓친다
        val mv = (0 until nMeas).filter { g.maxDev[it] > cfg.movePx && !ox[it].isNaN() }.map { hypot(ox[it], oy[it]) }.sorted()
        g.offMed = if (mv.isEmpty()) far[far.size / 2] else maxOf(far[far.size / 2], mv[mv.size / 2])
        if (mv.isNotEmpty() && (mv[mv.size / 2] > JOIN_OFFSET_PX || mv.count { it > JOIN_FAR_PX } > mv.size * JOIN_FAR_SHARE)) return "offset"
        joinOffX = FloatArray(n) { (joinOffX?.get(it) ?: 0f) + ox[it] }
        joinOffY = FloatArray(n) { (joinOffY?.get(it) ?: 0f) + oy[it] }
        gaps.addLast(doubleArrayOf(samples.last().t, post.first().t))
        for (p in post) samples.addLast(Sample(p.t, FloatArray(n) { p.x[it] - ox[it] }, FloatArray(n) { p.y[it] - oy[it] }, p.gx, p.gy, p.ref))
        joinGapStartT = g.startT
        joinPostT = post.first().t
        joinRefined = false
        streak = 0
        nextEvalT = 0.0
        return "joined"
    }

    /**
     * 이은 뒤 [JOIN_POST_S]가 지나면 자리 차이를 다시 구한다. 이을 때는 움직인 뒤 표본이 1.5초뿐이라 숨의 한 순간에 치우칠 수 있다.
     * 움직이기 전 [levelS]초와 이은 뒤 모은 표본의 가운데값을 맞춰, 이은 뒤 표본과 앞으로의 표본에서 그 차이를 더 뺀다
     */
    private fun refineJoin() {
        joinRefined = true
        val ox = joinOffX ?: return
        val oy = joinOffY!!
        val pre = samples.filter { it.t <= joinGapStartT && joinGapStartT - it.t <= levelS() }
        val post = samples.filter { it.t >= joinPostT }
        if (pre.isEmpty() || post.isEmpty()) return
        for (i in ox.indices) {
            val dx = level(post) { it.x[i] } - level(pre) { it.x[i] }
            val dy = level(post) { it.y[i] } - level(pre) { it.y[i] }
            if (dx.isNaN() || dy.isNaN()) continue
            ox[i] += dx; oy[i] += dy
            for (p in post) { p.x[i] -= dx; p.y[i] -= dy }
        }
    }

    private fun watchTrim(t: Double) {
        if (!cfg.settle) return
        trimUntilT = t + TRIM_WATCH_S
        trimmedNow = false
        trimCheckT = Double.NEGATIVE_INFINITY
    }

    /**
     * 자리 잡힘 보기(새로 모을 때): 점마다 가장 느린 숨 한 번 길이([levelS], 기본 5초)의 이동 평균 자리를 최근 같은 길이의 평균 자리와 견준다.
     * 이동 평균에서는 찾는 범위의 숨이 거의 지워지고(남아도 진폭의 약 0.2배), 천천히 자리 잡는 이불의 어긋남은 남는다.
     * 차이의 가운데값이 문턱(최소 [TRIM_PX]px, 숨 진폭 추정의 [TRIM_AMP_K]배)을 넘는 가장 늦은 때까지의 표본을 버린다.
     * 움직임으로 새로 모으기 시작한 뒤 [TRIM_WATCH_S]초 안의 표본만 버린다(느린 흔들림이 이어지는 장면에서 계속 버리지 않게). 1초마다 본다
     */
    private fun trimSettling(t: Double) {
        if (trimUntilT == Double.NEGATIVE_INFINITY || samples.isEmpty()) return
        val len = levelS()
        // 살피는 길이가 지나고 그 끝을 견줄 평균까지 찼으면 끝낸다
        if (t >= trimUntilT + len) {
            if (!trimmedNow) lastSettle = "none"
            trimUntilT = Double.NEGATIVE_INFINITY
            return
        }
        if (t < trimCheckT) return
        trimCheckT = t + 1.0 - 0.01
        val f = samples.first().t
        if (f >= trimUntilT || t - f < len + 1.0) return
        val n = nMeas
        val ss = samples.toList()
        fun mean(i: Int, a: Double, b: Double, y: Boolean): Float {
            var sum = 0.0; var c = 0
            for (q in ss) { if (q.t < a || q.t > b) continue; val v = if (y) q.y[i] else q.x[i]; if (!v.isNaN()) { sum += v; c++ } }
            return if (c * 2 < (b - a) * RATE) Float.NaN else (sum / c).toFloat()
        }
        val lx = FloatArray(n) { mean(it, t - len, t, false) }
        val ly = FloatArray(n) { mean(it, t - len, t, true) }
        // 숨 진폭 추정: 최근 평균에서 벗어난 정도의 제곱평균 × √2
        val amp = ArrayList<Float>()
        for (i in 0 until n) {
            if (lx[i].isNaN()) continue
            var sq = 0.0; var c = 0
            for (q in ss) { if (q.t < t - len || q.x[i].isNaN()) continue; val dx = q.x[i] - lx[i]; val dy = q.y[i] - ly[i]; sq += dx * dx + dy * dy; c++ }
            if (c > 0) amp += (sqrt(2 * sq / c)).toFloat()
        }
        if (amp.size < MIN_POINTS) return
        amp.sort()
        val thr = max(TRIM_PX, TRIM_AMP_K * amp[amp.size / 2])
        var cut = Double.NEGATIVE_INFINITY
        var c = f + len / 2
        while (c < trimUntilT && c + len / 2 <= t - len / 2) {
            val d = ArrayList<Float>(n)
            for (i in 0 until n) {
                if (lx[i].isNaN()) continue
                val mx = mean(i, c - len / 2, c + len / 2, false); if (mx.isNaN()) continue
                val my = mean(i, c - len / 2, c + len / 2, true)
                d += hypot(mx - lx[i], my - ly[i])
            }
            if (d.size >= MIN_POINTS) { d.sort(); if (d[d.size / 2] > thr) cut = c + len / 2 }
            c += 0.5
        }
        if (cut == Double.NEGATIVE_INFINITY) return
        val until = min(cut, trimUntilT)
        while (samples.size > 1 && samples.first().t < until) samples.removeFirst()
        while (gaps.isNotEmpty() && gaps.first()[0] < samples.first().t) gaps.removeFirst()
        lastSettle = "trimmed"
        lastTrimmedS = samples.first().t - f
        trimmedNow = true
        streak = 0
    }

    /** 자리를 견줄 길이(초): 가장 느린 숨 한 번(최소 2초) */
    private fun levelS() = max(2.0, 1.0 / cfg.minHz)

    /** 표본들에서 한 점의 가운데값. 놓친 때는 뺀다. 절반 넘게 놓쳤으면 NaN */
    private inline fun level(ss: List<Sample>, get: (Sample) -> Float): Float {
        val v = ArrayList<Float>(ss.size)
        for (s in ss) { val a = get(s); if (!a.isNaN()) v += a }
        if (v.isEmpty() || v.size * 2 < ss.size) return Float.NaN
        v.sort()
        return v[v.size / 2]
    }

    /** 이은 뒤 최근 [JOIN_POST_S]초가 모두 움직인 뒤 표본이 될 때까지 WARMUP(남은 초를 알림) */
    private fun joinWaiting(ts: Long, t: Double): Result =
        Result(ts, State.WARMUP, reason = "collecting",
            warmupLeftS = max(JOIN_POST_S - (t - joinPostT), cfg.minWindowS - span(t)).coerceIn(0.0, cfg.minWindowS))

    /**
     * 점 대부분이 함께 한 이동·회전·확대를 구해 뺀다. 따로 움직이는 점은 가중치를 낮춘다(IRLS).
     * 가슴이 화면 대부분을 차지하면 호흡까지 빠지지만, 그때는 신호가 사라져 측정 불가가 된다.
     */
    private fun removeCommonMotion(tr: FlowTracker, t: Double): Sample? {
        val idx = tr.ok.indices.filter { tr.ok[it] }
        if (okMeas(tr) < MIN_POINTS) return null
        var tx = median(idx.map { tr.dx[it] })
        var ty = median(idx.map { tr.dy[it] })
        var a = 0f
        var b = 0f
        val cx = w / 2f
        val cy = h / 2f
        repeat(6) {
            val res = idx.map { i ->
                val x = tr.points[i].x - cx
                val y = tr.points[i].y - cy
                hypot(tr.dx[i] - (a * x - b * y + tx), tr.dy[i] - (b * x + a * y + ty))
            }
            val c = max(0.05f, 4f * median(res))
            var sw = 0.0; var sx = 0.0; var sy = 0.0; var su = 0.0; var sv = 0.0
            val wt = FloatArray(idx.size) { k -> val q = res[k] / c; if (q >= 1f) 0f else (1 - q * q) * (1 - q * q) }
            idx.forEachIndexed { k, i ->
                sw += wt[k]
                sx += wt[k] * (tr.points[i].x - cx)
                sy += wt[k] * (tr.points[i].y - cy)
                su += wt[k] * tr.dx[i]
                sv += wt[k] * tr.dy[i]
            }
            if (sw < 3) return@repeat
            val mx = sx / sw; val my = sy / sw; val mu = su / sw; val mv = sv / sw
            var den = 0.0; var na = 0.0; var nb = 0.0
            idx.forEachIndexed { k, i ->
                val x = tr.points[i].x - cx - mx
                val y = tr.points[i].y - cy - my
                val u = tr.dx[i] - mu
                val v = tr.dy[i] - mv
                den += wt[k] * (x * x + y * y)
                na += wt[k] * (x * u + y * v)
                nb += wt[k] * (x * v - y * u)
            }
            if (den > 1) { a = (na / den).toFloat(); b = (nb / den).toFloat() }
            tx = (mu - (a * mx - b * my)).toFloat()
            ty = (mv - (b * mx + a * my)).toFloat()
        }
        val n = tr.points.size
        val rx = FloatArray(n) { Float.NaN }
        val ry = FloatArray(n) { Float.NaN }
        var fit = 0
        for (i in idx) {
            val x = tr.points[i].x - cx
            val y = tr.points[i].y - cy
            val ex = tr.dx[i] - (a * x - b * y + tx)
            val ey = tr.dy[i] - (b * x + a * y + ty)
            if (hypot(ex, ey) <= REF_TOL_PX) fit++
            rx[i] = ex; ry[i] = ey
        }
        return Sample(t, rx, ry, tx, ty, fit.toFloat() / idx.size)
    }

    private fun okMeas(tr: FlowTracker) = (0 until nMeas).count { tr.ok[it] }

    /** 마지막으로 흔들림을 본 시각(초) */
    private var lastShakeT = Double.NEGATIVE_INFINITY

    /**
     * 기존 움직임 감지(화면 차이)가 움직임이라고 봤지만 흔들림으로 설명되는지. 기준을 믿을 수 있고, 최근 1초에 흔들림이 있었고,
     * 흔들림을 뺀 뒤 움직인 점이 문턱 아래(이 함수를 부를 때 이미 그렇다)면 MOVING으로 만들지 않는다
     */
    private fun explainedByShake(s: Sample) = s.ref >= cfg.refMinShare && s.t - lastShakeT < SHAKE_HOLD_S

    /** 뒤척임·큰 흔들림이면 그 까닭(common, lost, moved), 아니면 null. 판정 재료는 [lastMotion]에 남긴다 */
    private fun moved(s: Sample, prev: Sample?, prev2: Sample?, wasOk: BooleanArray, tr: FlowTracker, firstStep: Boolean): String? {
        var mv = 0
        var lost = 0
        val mover = ArrayList<Int>()
        for (i in 0 until nMeas) {
            if (!tr.ok[i]) { if (wasOk[i]) lost++; continue }
            val px = prev?.x?.get(i) ?: 0f
            val py = prev?.y?.get(i) ?: 0f
            if (px.isNaN()) continue
            if (hypot(s.x[i] - px, s.y[i] - py) > cfg.movePx) { mv++; mover += i }
        }
        lastScattered = 0
        if (cfg.clusterMoved) {
            // 따로 튄 점은 세지 않는다. 세는 점: 이웃에 움직인 점이 둘 이상이거나, 앞 0.1초에도 움직였고 두 단계 앞 자리로 돌아가지 않은 점(이어서 움직임)
            val r = reach()
            val r2 = r * r
            val was = moverFlags
            val now = BooleanArray(tr.points.size)
            var kept = 0
            for (i in mover) {
                now[i] = true
                val xi = tr.points[i].x + tr.dx[i]; val yi = tr.points[i].y + tr.dy[i]
                var nb = 0
                for (j in mover) {
                    if (j == i) continue
                    val ddx = tr.points[j].x + tr.dx[j] - xi; val ddy = tr.points[j].y + tr.dy[j] - yi
                    if (ddx * ddx + ddy * ddy <= r2 && ++nb >= 2) break
                }
                val stays = was != null && i < was.size && was[i] && prev2 != null && !prev2.x[i].isNaN() &&
                    hypot(s.x[i] - prev2.x[i], s.y[i] - prev2.y[i]) > cfg.movePx
                if (nb >= 2 || stays) kept++
            }
            moverFlags = now
            lastScattered = mv - kept
            mv = kept
        }
        val common = hypot(s.gx - (prev?.gx ?: 0f), s.gy - (prev?.gy ?: 0f))
        val limit = max(3, (nMeas * cfg.moveShare).roundToInt())
        val cause = when {
            common > cfg.commonPx -> "common"
            cfg.separateLost -> when {
                mv >= limit -> "moved"
                else -> null
            }
            mv + lost >= limit -> if (lost > mv) "lost" else "moved"
            else -> null
        }
        lastMotion = MotionStat(nMeas, okMeas(tr), mv, lost, common, limit, cause, lastScattered)
        // 흔들림이 있었는지(공통 이동, 또는 기준과 따로 노는 점이 많음). 기존 감지의 판정을 흔들림으로 설명할 때 쓴다
        if (common >= SHAKE_PX || s.ref < SHAKE_FIT) lastShakeT = s.t
        return cause
    }

    // ---- 주기 판정 ----

    private fun evaluate(tr: FlowTracker, ts: Long): Result {
        val t0 = samples.first().t
        val n = ((samples.last().t - t0) * RATE).toInt() + 1
        val spec = Spectrum(n, first)
        // 진단 재료(lastEval). 계산한 단계까지만 채운다
        val refAvg = samples.sumOf { it.ref.toDouble() } / samples.size
        var dValid = 0; var dAmp = 0; var dRatio = 0; var dAmpMax: Double? = null; var dAmpMed: Double? = null
        var dGroup = 0; var dGroupAmp: Double? = null; var dRatioPk: Double? = null; var dAc: Double? = null; var dEdge: Boolean? = null
        var dExpl: Double? = null; var dRecent: Double? = null; var dBack: Double? = null; var dOut: Double? = null; var dStill: Double? = null
        var excluded = 0
        fun stat(reason: String) = EvalStat(reason, dValid, dAmp, dRatio, dAmpMax, dAmpMed, dGroup, dGroupAmp, dRatioPk, dAc, dEdge,
            dExpl, excluded, dRecent, dBack, dOut, refAvg, dStill)
        fun no(reason: String): Result { lastEval = stat(reason); return fail(ts, reason) }
        // 공통 흔들림을 믿을 수 있어야 한다. 기준이 된 점 대부분이 그 흔들림과 맞지 않는 때가 잦으면(침대와 방이 따로 움직이는 등) 잴 수 없다
        if (samples.count { it.ref < cfg.refMinShare } > samples.size * REF_LOW_LIMIT) return no("no_reference")
        val np = nMeas
        val sx = arrayOfNulls<FloatArray>(np)
        val sy = arrayOfNulls<FloatArray>(np)
        val hz = DoubleArray(np)
        val score = DoubleArray(np)
        val amps = ArrayList<Double>()
        val nAll = tr.points.size
        val rx = arrayOfNulls<FloatArray>(nAll)
        val ry = arrayOfNulls<FloatArray>(nAll)
        for (i in 0 until nAll) {
            if (samples.count { it.x[i].isNaN() } > samples.size * 0.1) continue
            rx[i] = resample(n, t0) { it.x[i] }
            ry[i] = resample(n, t0) { it.y[i] }
        }
        for (i in 0 until np) {
            val x = rx[i] ?: continue
            val y = ry[i]!!
            val p = spec.power(x)
            val q = spec.power(y)
            for (k in p.indices) p[k] += q[k]
            val pk = peak(p) ?: continue
            sx[i] = x
            sy[i] = y
            hz[i] = pk.hz
            val amp = sqrt(p[pk.index])
            amps += amp
            if (amp >= cfg.minAmpPx) { score[i] = pk.ratio; dAmp++; if (pk.ratio >= MIN_POINT_RATIO) dRatio++ }
        }
        dValid = amps.size
        if (amps.isNotEmpty()) { amps.sort(); dAmpMax = amps.last(); dAmpMed = amps[amps.size / 2] }
        // 따라가는 모든 점(측정 점 + 둘레 기준 점)의 움직임. 숨 후보가 정지한 점에 둘러싸였는지 볼 때 쓴다
        val ax = arrayOfNulls<FloatArray>(nAll)
        val ay = arrayOfNulls<FloatArray>(nAll)
        for (i in 0 until nAll) {
            if (i < np) { ax[i] = sx[i]; ay[i] = sy[i]; continue }
            ax[i] = rx[i]
            ay[i] = ry[i]
        }
        // 숨 후보는 침대 안의 국소적인 움직임이라 사방이 정지한 점에 둘러싸인다. 방(카메라를 침대에 붙였을 때)은 화면 끝까지 이어져
        // 둘러싸이지 않는다. 둘러싸이지 않은 무리는 그 무리와 이어져 같은 주기로 움직이는 점까지 통째로 빼고 다시 고른다
        val layerPts = ArrayList<Int>()
        var group: List<Int>
        var pc: Pair<FloatArray, DoubleArray>
        var pk: Peak
        var chest: Double
        while (true) {
            group = largestGroup(tr, hz, score)
            lastExcluded = excluded
            dGroup = group.size; dGroupAmp = null; dRatioPk = null; dEdge = null; dExpl = null
            if (group.size < MIN_GROUP) return no("no_periodic_motion")
            pc = principal(group.flatMap { listOf(sx[it]!!, sy[it]!!) }).also { dExpl = lastExplained } ?: return no("incoherent")
            val pw = spec.power(pc.first)
            pk = peak(pw) ?: return no("no_periodic_motion")
            val f = pk.hz
            dRatioPk = pk.ratio
            // 봉우리가 대역 끝 칸이거나 대역 아래(계산 범위)에 더 큰 힘이 있으면, 대역 밖의 숨이나 느린 흐름이 끝 숫자로 붙은 것일 수 있다
            val f0 = first + pk.index * Spectrum.STEP
            dEdge = f0 < cfg.minHz + Spectrum.STEP - 1e-9 || f0 > cfg.maxHz - Spectrum.STEP + 1e-9 ||
                pw.indices.any { first + it * Spectrum.STEP < cfg.minHz - 1e-9 && pw[it] > pw[pk.index] }
            if (dEdge == true) return no("no_periodic_motion")
            chest = group.map { hypot(spec.amplitude(sx[it]!!, f), spec.amplitude(sy[it]!!, f)) }.average()
            dGroupAmp = chest
            val comp = component(tr, group, ax, ay, spec, f, max(0.1, 0.5 * chest)) ?: break
            if (++excluded > MAX_EXCLUDED) { excluded--; lastExcluded = excluded; return no("no_reference") }
            for (i in comp) { if (i < np) score[i] = 0.0; layerPts += i }
        }
        lastExcluded = excluded
        run {
            val inG = group.toHashSet()
            val v = (0 until nAll).filter { ax[it] != null && it !in inG }.map { hypot(spec.amplitude(ax[it]!!, pk.hz), spec.amplitude(ay[it]!!, pk.hz)) }.sorted()
            dStill = if (v.isEmpty()) null else v[v.size / 2]
        }
        val signal = pc.first
        val ac = autocorrelation(signal, pk.hz)
        dAc = ac
        if (pk.ratio < cfg.minRatio || ac < cfg.minAutocorr) return no("irregular")

        // 분석 구간 20초에는 이미 끝난 움직임도 들어 있다. 최근 신호가 약해지면 옛 숫자를 계속 보여 주지 않는다
        val recent = (RECENT_S * RATE).toInt()
        dRecent = rms(detrended(signal.copyOfRange(n - recent, n))) / rms(signal)
        if (dRecent!! < 0.45) return no("signal_faded")

        // 배경(카메라·침대)도 같은 주기로 흔들리면 흔들림이 새어 들어온 것인지 구별할 수 없다
        val back = hypot(spec.amplitude(resample(n, t0) { it.gx }, pk.hz), spec.amplitude(resample(n, t0) { it.gy }, pk.hz))
        dBack = back
        if (back > max(0.1, 0.5 * chest)) return no("background_same_rhythm")
        // 침대와 따로 노는 면(카메라를 침대에 붙였을 때의 방 등)이 숨과 같은 주기로 움직이면 숫자를 내지 않는다.
        // 그 면을 보는 점: 측정 영역 둘레의 기준 점, 뺀 면의 점, 영역이 없으면 화면 가장자리 띠의 점(숨 후보 무리도 포함).
        // 이 점들 가운데 [OUTSIDE_SHARE] 넘게 숨 주기로 가슴의 절반 넘게 움직이면, 숨 후보가 그 면이거나 그 면의 흔들림이 새어 든 것일 수 있다
        val band = if (cfg.roi != null) emptyList() else (0 until nMeas).filter { i ->
            val p = tr.points[i]
            p.x < w * BAND || p.x > w * (1 - BAND) || p.y < h * BAND || p.y > h * (1 - BAND)
        }
        val outside = ((nMeas until tr.points.size) + layerPts + band).distinct()
            .filter { i -> samples.count { it.x[i].isNaN() } <= samples.size * 0.1 }
        val outThr = max(0.1, 0.5 * chest)
        val outMoving = outside.count { i ->
            hypot(spec.amplitude(resample(n, t0) { it.x[i] }, pk.hz), spec.amplitude(resample(n, t0) { it.y[i] }, pk.hz)) > outThr
        }
        lastOutsideShare = if (outside.isEmpty()) 0.0 else outMoving.toDouble() / outside.size
        dOut = lastOutsideShare
        if (outMoving >= MIN_GROUP && lastOutsideShare > OUTSIDE_SHARE) return no("background_same_rhythm")

        streak = if (streak > 0 && abs(pk.hz - streakHz) < 0.12) streak + 1 else 1
        streakHz = pk.hz
        val all = group.map { floatArrayOf(tr.points[it].x / w, tr.points[it].y / h) }
        val l = all.minOf { it[0] }
        val u = all.minOf { it[1] }
        val region = floatArrayOf(l, u, all.maxOf { it[0] } - l, all.maxOf { it[1] } - u)
        // 보여 줄 점: 점수가 높은 순으로 최대 MAX_SHOWN개. 방향은 주성분 계수(점마다 x, y)를 0~1 좌표계로 바꾼 것
        val shown = group.indices.sortedByDescending { score[group[it]] }.take(MAX_SHOWN)
        val pts = shown.map { all[it] }
        val coef = pc.second
        var vec = shown.map { floatArrayOf((coef[2 * it] / w).toFloat(), (coef[2 * it + 1] / h).toFloat()) }
        val len = vec.maxOf { hypot(it[0], it[1]) }
        if (len > 0) vec = vec.map { floatArrayOf(it[0] / len, it[1] / len) }
        var sig = signal
        if (sameSignAsBefore(sig, t0, pts, vec) < 0) {
            sig = FloatArray(sig.size) { -sig[it] }
            vec = vec.map { floatArrayOf(-it[0], -it[1]) }
        }
        prevSig = sig
        prevT0 = t0
        prevPts = pts
        prevVec = vec
        lastEval = stat(if (streak < cfg.confirm) "confirming" else "measuring")
        if (streak < cfg.confirm) return Result(ts, State.WARMUP, reason = "confirming", region = region, points = pts)
        val peakAbs = sig.maxOf { abs(it) }
        val k = (WAVE_S * RATE).toInt().coerceAtMost(n)
        val endTs = ((t0 + (n - 1) / RATE) * 1e9).toLong()
        val wave = Wave(endTs, (1000 / RATE).toInt(), FloatArray(k) { if (peakAbs > 0) sig[n - k + it] / peakAbs else 0f })
        // 점수가 높은 앞쪽 점(points의 0번부터)의 실제 움직임
        val tracks = tracks(shown.take(MAX_TRACKS).map { group[it] })
        return Result(ts, State.MEASURING, pk.hz * 60, min(pk.ratio, ac).coerceIn(0.0, 1.0), region = region, points = pts,
            vectors = vec, wave = wave, tracks = tracks)
    }

    /**
     * 주성분의 부호(임의)를 앞 평가와 맞춘다. 1 = 그대로, -1 = 뒤집기, 0 = 비교할 것이 없음.
     * - 앞 신호와 2초 넘게 겹치면 겹친 구간의 내적 부호
     * - 겹치지 않으면(점을 다시 고른 뒤) 가까운 옛 점과 방향의 내적 합 부호
     */
    private fun sameSignAsBefore(sig: FloatArray, t0: Double, pts: List<FloatArray>, vec: List<FloatArray>): Int {
        val ps = prevSig
        if (ps != null) {
            var dot = 0.0
            var cnt = 0
            for (i in sig.indices) {
                val j = ((t0 + i / RATE - prevT0) * RATE).roundToInt()
                if (j in ps.indices) { dot += sig[i] * ps[j]; cnt++ }
            }
            if (cnt >= 2 * RATE && dot != 0.0) return if (dot > 0) 1 else -1
        }
        var dot = 0.0
        for (i in pts.indices) {
            var best = -1
            var bestD = NEAR
            for (j in prevPts.indices) {
                val d = hypot(pts[i][0] - prevPts[j][0], pts[i][1] - prevPts[j][1])
                if (d < bestD) { bestD = d; best = j }
            }
            if (best >= 0) dot += vec[i][0] * prevVec[best][0] + vec[i][1] * prevVec[best][1]
        }
        return if (dot > 0) 1 else if (dot < 0) -1 else 0
    }

    private fun fail(ts: Long, reason: String): Result {
        streak = 0
        return Result(ts, State.NO_SIGNAL, reason = reason)
    }

    /** 마지막 평가에서 숨 후보 밖을 보는 점 가운데 숨 주기로 크게 움직인 점의 비율. 진단·시험용 */
    var lastOutsideShare = 0.0
        private set

    /** 마지막 주성분이 설명한 몫(진단용) */
    private var lastExplained: Double? = null

    /** 마지막 평가에서 둘러싸이지 않아 뺀 무리 수. 진단·시험용 */
    var lastExcluded = 0
        private set

    /** 점끼리 이어졌다고 볼 거리(px). 측정 영역의 점 밀도에 맞춘다 */
    private fun reach(): Float {
        val area = (cfg.roi?.let { it[2] * it[3] } ?: 1f) * w * h
        return 2.5f * max(10f, sqrt(area / cfg.maxPoints))
    }

    /**
     * 무리가 정지한 점에 사방이 둘러싸였으면 null, 아니면 무리와 이어진 움직이는 점 전체.
     * - 무리에서 시작해 [f]에서 [thr] px 넘게 움직이는 점을 이웃([reach] 안)으로 이어 덩어리를 만든다(측정 점과 둘레 기준 점 모두)
     * - 덩어리의 상하좌우 바깥 [reach] 폭 띠마다 정지한 점이 [ENCLOSE_MIN]개 이상 있어야 한다.
     *   화면 끝이나 둘레 기준 점 너머(점이 없는 곳)에 닿으면 둘러싸이지 않은 것이다
     * - 덩어리가 화면 가장자리([EDGE_PX] 안)에 닿아도 둘러싸이지 않은 것이다
     */
    private fun component(tr: FlowTracker, group: List<Int>, ax: Array<FloatArray?>, ay: Array<FloatArray?>, spec: Spectrum, f: Double, thr: Double): List<Int>? {
        val valid = ax.indices.filter { ax[it] != null }
        val moving = valid.filter { hypot(spec.amplitude(ax[it]!!, f), spec.amplitude(ay[it]!!, f)) > thr }.toHashSet()
        val rch = reach()
        val comp = ArrayList(group)
        val left = moving.toHashSet().apply { removeAll(group.toSet()) }
        var k = 0
        while (k < comp.size) {
            val p = tr.points[comp[k++]]
            val near = left.filter { hypot(tr.points[it].x - p.x, tr.points[it].y - p.y) <= rch }
            left -= near.toSet()
            comp += near
        }
        val x0 = comp.minOf { tr.points[it].x }; val x1 = comp.maxOf { tr.points[it].x }
        val y0 = comp.minOf { tr.points[it].y }; val y1 = comp.maxOf { tr.points[it].y }
        if (x0 < EDGE_PX || y0 < EDGE_PX || x1 > w - EDGE_PX || y1 > h - EDGE_PX) return comp
        val still = valid.filter { it !in moving }.map { tr.points[it] }
        val sides = listOf(
            still.count { it.x in (x0 - rch)..x0 && it.y in y0..y1 },
            still.count { it.x in x1..(x1 + rch) && it.y in y0..y1 },
            still.count { it.y in (y0 - rch)..y0 && it.x in x0..x1 },
            still.count { it.y in y1..(y1 + rch) && it.x in x0..x1 },
        )
        return if (sides.all { it >= ENCLOSE_MIN }) null else comp
    }

    /** 주기가 비슷하고 서로 가까운 점끼리 묶어 가장 점수가 큰 무리를 고른다. */
    private fun largestGroup(tr: FlowTracker, hz: DoubleArray, score: DoubleArray): List<Int> {
        val cand = score.indices.filter { score[it] >= MIN_POINT_RATIO }
        val reach = reach()
        val left = cand.toHashSet()
        var best = emptyList<Int>()
        var bestScore = 0.0
        for (seed in cand.sortedByDescending { score[it] }) {
            if (seed !in left) continue
            left -= seed
            val g = arrayListOf(seed)
            var k = 0
            while (k < g.size) {
                val p = tr.points[g[k++]]
                val near = left.filter {
                    abs(hz[it] - hz[seed]) <= 0.07 && hypot(tr.points[it].x - p.x, tr.points[it].y - p.y) <= reach
                }
                left -= near.toSet()
                g += near
            }
            val s = g.sumOf { score[it] }
            if (s > bestScore) { bestScore = s; best = g }
        }
        return best
    }

    private inline fun resample(n: Int, t0: Double, get: (Sample) -> Float): FloatArray {
        val out = FloatArray(n)
        var j = 0
        var lastV = 0f
        val v = FloatArray(samples.size) { k -> val a = get(samples[k]); if (!a.isNaN()) lastV = a; lastV }
        for (i in 0 until n) {
            val t = t0 + i / RATE
            while (j < samples.size - 2 && samples[j + 1].t < t) j++
            val a = samples[j].t
            val b = samples[j + 1].t
            val f = ((t - a) / (b - a)).coerceIn(0.0, 1.0).toFloat()
            out[i] = v[j] + (v[j + 1] - v[j]) * f
        }
        if (gaps.isEmpty()) return detrended(out)
        // 이은 빈 구간: 직선으로 잇거나(joinFillMean 거짓), 빈 구간을 빼고 추세를 구한 뒤 그 점의 평균(0)으로 채운다
        val inGap = BooleanArray(n) { i -> val t = t0 + i / RATE; gaps.any { t > it[0] && t < it[1] } }
        if (!cfg.joinFillMean) return detrended(out)
        return detrendedMasked(out, inGap)
    }

    /** [detrended]와 같되 [skip]인 칸은 추세를 구할 때 빼고 0으로 둔다 */
    private fun detrendedMasked(s: FloatArray, skip: BooleanArray): FloatArray {
        val m = (s.size - 1) / 2.0
        var c = 0; var a = 0.0; var xm = 0.0
        for (i in s.indices) if (!skip[i]) { c++; a += s[i]; xm += i - m }
        if (c < 2) return detrended(s)
        a /= c; xm /= c
        var b = 0.0; var d = 0.0
        for (i in s.indices) if (!skip[i]) { b += (i - m - xm) * (s[i] - a); d += (i - m - xm) * (i - m - xm) }
        b = if (d > 0) b / d else 0.0
        return FloatArray(s.size) { if (skip[it]) 0f else (s[it] - a - b * (it - m - xm)).toFloat() }
    }

    /**
     * 여러 신호의 첫 번째 주성분. 서로 반대로 움직이는 점도 상쇄되지 않고 합쳐진다.
     * @return 주성분 신호 s와 신호마다의 계수 c(길이 1). 신호 k ≈ c[k] × s
     */
    private fun principal(ch: List<FloatArray>): Pair<FloatArray, DoubleArray>? {
        lastExplained = null
        val m = ch.size
        val n = ch[0].size
        val total = ch.sumOf { c -> c.sumOf { (it * it).toDouble() } }
        if (total <= 0) return null
        val start = ch.maxBy { c -> c.sumOf { (it * it).toDouble() } }
        var s = start.copyOf()
        val v = DoubleArray(m)
        val coef = DoubleArray(m)
        repeat(30) {
            var norm = 0.0
            for (k in 0 until m) {
                var d = 0.0
                for (i in 0 until n) d += ch[k][i] * s[i]
                v[k] = d
                norm += d * d
            }
            norm = sqrt(norm)
            if (norm <= 0) return null
            val o = FloatArray(n)
            for (k in 0 until m) {
                coef[k] = v[k] / norm
                val c = coef[k].toFloat()
                for (i in 0 until n) o[i] += c * ch[k][i]
            }
            s = o
        }
        val explained = s.sumOf { (it * it).toDouble() } / total
        lastExplained = explained
        return if (explained >= MIN_EXPLAINED) s to coef else null
    }

    private class Peak(val index: Int, val hz: Double, val ratio: Double)

    /** 호흡 대역의 봉우리. ratio는 0.2~3Hz 전체 중 봉우리와 그 2배 주파수가 차지하는 비율 */
    private fun peak(p: DoubleArray): Peak? {
        var k = -1
        for (i in 1 until p.size - 1) {
            val f = first + i * Spectrum.STEP
            if (f < cfg.minHz - 1e-9 || f > cfg.maxHz + 1e-9) continue
            if (p[i] >= p[i - 1] && p[i] >= p[i + 1] && (k < 0 || p[i] > p[k])) k = i
        }
        if (k < 0) return null
        var total = 0.0
        var part = 0.0
        val f0 = first + k * Spectrum.STEP
        for (i in p.indices) {
            val f = first + i * Spectrum.STEP
            total += p[i]
            if (abs(f - f0) <= PEAK_HALF_HZ || abs(f - 2 * f0) <= PEAK_HALF_HZ) part += p[i]
        }
        if (total <= 0) return null
        val d = p[k - 1] - 2 * p[k] + p[k + 1]
        val off = if (d < 0) 0.5 * (p[k - 1] - p[k + 1]) / d else 0.0
        return Peak(k, f0 + off.coerceIn(-0.5, 0.5) * Spectrum.STEP, part / total)
    }

    private fun autocorrelation(s: FloatArray, hz: Double): Double {
        var best = -1.0
        val c = RATE / hz
        for (lag in max(1, (c * 0.88).toInt())..min(s.size / 2, (c * 1.12).toInt() + 1)) {
            var ab = 0.0
            var aa = 0.0
            var bb = 0.0
            for (i in 0 until s.size - lag) {
                ab += s[i] * s[i + lag]
                aa += s[i] * s[i]
                bb += s[i + lag] * s[i + lag]
            }
            if (aa > 0 && bb > 0) best = max(best, ab / sqrt(aa * bb))
        }
        return best
    }

    /** 한(Hann) 창을 씌운 직접 푸리에 변환. 표본이 200개뿐이라 필요한 주파수만 계산한다. */
    /** 스펙트럼을 계산하는 가장 낮은 주파수. 호흡 대역 아래 끝보다 0.1Hz 낮게 잡아, 대역 끝에서 아래로 더 커지는 흐름을 봉우리로 보지 않는다 */
    private val first = Math.round((cfg.minHz - 0.1) / Spectrum.STEP) * Spectrum.STEP

    private class Spectrum(private val n: Int, private val first: Double) {
        /** [first]~3.0Hz */
        private val count = ((LAST - first) / STEP).roundToInt() + 1
        private fun hz(k: Int) = first + k * STEP
        private val win = DoubleArray(n) { 0.5 - 0.5 * cos(2 * PI * it / (n - 1)) }
        private val gain = 2 / win.sum()
        private val c = Array(count) { k -> FloatArray(n) { (win[it] * cos(2 * PI * hz(k) * it / RATE)).toFloat() } }
        private val s = Array(count) { k -> FloatArray(n) { (win[it] * sin(2 * PI * hz(k) * it / RATE)).toFloat() } }

        /** 주파수마다 진폭(px)의 제곱 */
        fun power(x: FloatArray) = DoubleArray(count) { k ->
            var a = 0f
            var b = 0f
            val ck = c[k]
            val sk = s[k]
            for (i in 0 until n) { a += x[i] * ck[i]; b += x[i] * sk[i] }
            (a * a + b * b) * gain * gain
        }

        fun amplitude(x: FloatArray, f: Double): Double {
            var a = 0.0
            var b = 0.0
            for (i in 0 until n) {
                a += x[i] * win[i] * cos(2 * PI * f * i / RATE)
                b += x[i] * win[i] * sin(2 * PI * f * i / RATE)
            }
            return hypot(a, b) * gain
        }

        companion object {
            const val STEP = 0.025
            private const val LAST = 3.0
        }
    }

    companion object {
        private const val BUCKET_NS = 95_000_000L
        private const val GAP_NS = 500_000_000L
        /** 분석용으로 맞추는 표본 속도(Hz) */
        private const val RATE = 10.0
        private const val RECENT_S = 4.0
        /** 이어 재기: 처음 움직인 때부터 이만큼(초) 안에 그친 움직임만 잇는다 */
        private const val JOIN_MAX_S = 3.0
        /** 움직임이 그치고 이만큼(초) 지난 표본부터 이은 뒤 표본으로 쓴다(그 앞은 자리 잡는 중) */
        private const val JOIN_SETTLE_S = 0.5
        /** 이은 뒤 숫자를 내기 전에 모을 길이(초). 판정의 최근 구간([RECENT_S])이 모두 움직인 뒤 표본이 되게 한다 */
        private const val JOIN_POST_S = RECENT_S
        private const val JOIN_MIN_POST = 10
        /** 움직이기 전 모은 실제 표본이 이보다 짧으면(초) 잇지 않고 새로 모은다 */
        private const val JOIN_MIN_PRE_S = 5.0
        /** 0.1초 분석 간격(초). 빈 구간 길이를 셀 때 한 간격은 표본 사이로 본다 */
        private const val STEP_S = 0.1
        /** 움직이기 전 따라가던 측정 점 가운데 이 비율 넘게 다시 찾아야 한다 */
        private const val JOIN_TRACKED = 0.8
        /** 움직이기 전과 뒤의 점 자리 차이: 가운데값이 이 이하(px), [JOIN_FAR_PX]를 넘는 점이 [JOIN_FAR_SHARE] 이하 */
        private const val JOIN_OFFSET_PX = 0.6f
        private const val JOIN_FAR_PX = 1.5f
        private const val JOIN_FAR_SHARE = 0.2
        /** 자리 잡힘 보기: 이어 재기에서 calmS 뒤 더 기다리는 최대(초), 다시 보는 간격(초), 늦게 볼 때 자리를 재는 최근 길이(초), 줄어든다고 볼 최소(px) */
        private const val SETTLE_JOIN_S = 3.0
        private const val SETTLE_STEP_S = 0.5
        private const val SETTLE_LEVEL_S = 1.05
        private const val SETTLE_SHRINK_PX = 0.02f
        /** 자리 잡힘 보기: 새로 모으기 시작한 뒤 앞부분 버리기를 보는 길이(초), 이동 평균 차이의 최소 문턱(px), 숨 진폭 추정에 곱하는 문턱 배율 */
        private const val TRIM_WATCH_S = 10.0
        private const val TRIM_PX = 0.2f
        private const val TRIM_AMP_K = 0.7f
        private const val MIN_POINTS = 12
        private const val MIN_GROUP = 4
        /** 숨 후보를 둘러쌌다고 볼, 상하좌우 띠마다의 정지한 점 수. 둘러싸이지 않아 뺀 무리가 이보다 많으면 no_reference */
        private const val ENCLOSE_MIN = 2
        private const val MAX_EXCLUDED = 4
        /** 점을 찾는 가장자리 여백(12px)에 더한, 화면 끝에 닿았다고 볼 거리(px) */
        private const val EDGE_PX = 16f
        /** 측정 영역 둘레에서 고를 기준 점 수 */
        private const val RING_POINTS = 150
        /** 공통 흔들림과 맞는 점으로 볼 차이(px)와, 그런 점이 이 비율 미만인 시각이 잦으면 no_reference */
        private const val REF_TOL_PX = 0.5f
        /** 기준과 맞는 점이 모자란 표본이 측정 구간에서 이 비율을 넘으면 no_reference */
        private const val REF_LOW_LIMIT = 0.2
        /** 기준 영상 다시 잡기(`bad_reference`): 최근 이 시간(초) 표본의 이 비율 넘게 기준과 맞는 점이 모자라면, 이 간격(초) 이상으로 */
        private const val BAD_REF_S = 5.0
        private const val BAD_REF_SHARE = 0.8
        private const val BAD_REF_GAP_S = 30.0
        /** 영역이 없을 때 따로 노는 면을 볼 화면 가장자리 띠(가로·세로 비율)와, 그 점의 이 비율 넘게 숨 주기로 움직이면 숫자를 내지 않음 */
        private const val BAND = 0.15f
        private const val OUTSIDE_SHARE = 0.15
        /** 흔들림으로 볼 0.1초 사이 공통 이동(px)과, 기준과 맞는 점이 이 비율 미만일 때. 본 뒤 이 시간(초) 동안 기존 감지의 판정을 흔들림으로 설명한다 */
        private const val SHAKE_PX = 0.2f
        private const val SHAKE_FIT = 0.75f
        private const val SHAKE_HOLD_S = 1.0
        private const val MIN_POINT_RATIO = 0.4
        private const val MIN_EXPLAINED = 0.5
        private const val PEAK_HALF_HZ = 0.11
        /** 결과에 싣는 점 수 */
        const val MAX_SHOWN = 40
        /** "어두움"(too_dark)으로 볼 평균 휘도(0~255) */
        private const val DARK_LUMA = 40f
        /** [Wave]에 싣는 최근 신호 길이(초) */
        const val WAVE_S = 3.0
        /** [Tracks]에 싣는 점 수, 길이(초), 간격 */
        const val MAX_TRACKS = 12
        const val TRACK_S = 3.0
        const val TRACK_DT_MS = 200
        /** 부호 잇기에서 같은 점으로 볼 거리(0~1 좌표) */
        private const val NEAR = 0.05f

        private fun median(v: List<Float>): Float = v.sorted()[v.size / 2]

        private fun rms(s: FloatArray): Double = sqrt(s.sumOf { (it * it).toDouble() } / s.size)

        /** 평균과 직선 추세를 뺀다. */
        private fun detrended(s: FloatArray): FloatArray {
            val m = (s.size - 1) / 2.0
            var a = 0.0
            var b = 0.0
            var d = 0.0
            for (i in s.indices) { a += s[i]; b += (i - m) * s[i]; d += (i - m) * (i - m) }
            a /= s.size
            b /= d
            return FloatArray(s.size) { (s[it] - a - b * (it - m)).toFloat() }
        }
    }
}
