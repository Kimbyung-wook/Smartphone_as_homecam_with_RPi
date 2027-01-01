package com.homecam.cam.core

import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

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
 *
 * 나눈 파일(계산은 나누기 전과 같다)
 * - BreathSamples.kt: 표본([Sample])과 측정 구간([SampleWindow])
 * - BreathMotion.kt: 공통 흔들림 빼기와 움직임 판정([MotionCheck])
 * - BreathJoin.kt: 이어 재기와 자리 잡힘 보기([JoinControl])
 * - BreathEvaluate.kt: 주기 판정([Evaluator])
 * - BreathSignal.kt: 스펙트럼([Spectrum])과 상태 없는 계산([BreathMath])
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
    val lastScattered: Int get() = motion.lastScattered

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
    val lastEval: EvalStat? get() = eval.lastEval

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
    val lastSettle: String? get() = joins.lastSettle
    val lastTrimmedS: Double get() = joins.lastTrimmedS
    /** 마지막 평가에서 숨 후보 밖을 보는 점 가운데 숨 주기로 크게 움직인 점의 비율. 진단·시험용 */
    val lastOutsideShare: Double get() = eval.lastOutsideShare
    /** 마지막 평가에서 둘러싸이지 않아 뺀 무리 수. 진단·시험용 */
    val lastExcluded: Int get() = eval.lastExcluded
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
    /** 분석 영상 크기와 측정 점 수(나눈 클래스들과 함께 본다) */
    private val geo = BreathGeom()
    private var w: Int
        get() = geo.w
        set(v) { geo.w = v }
    private var h: Int
        get() = geo.h
        set(v) { geo.h = v }
    private var bucketN = 0
    private var bucketStart = 0L
    private var bucketTs = 0L
    private var prevTs = 0L

    private var tracker: PointTrack? = null
    /**
     * [tracker]의 앞쪽 이 수만큼이 측정 점(호흡 후보, 움직인 점 판정, 화면 표시). 나머지는 측정 영역 둘레의 기준 점으로,
     * 공통 흔들림을 구하는 데만 쓴다. 영역이 없으면 모두 측정 점
     */
    private var nMeas: Int
        get() = geo.nMeas
        set(v) { geo.nMeas = v }
    private var refT = 0.0
    private val win = SampleWindow(cfg)
    private val samples = win.samples
    private val motion = MotionCheck(cfg, geo)
    private val joins = JoinControl(cfg, geo, win)
    private val eval = Evaluator(cfg, geo, win)
    /** 점 고르기와 추적. 평소에는 영상에서, PC 재생([BreathReplay])에서는 기록에서 */
    internal var source: TrackSource = LiveTracks(cfg, geo)
    /** 점 움직임 기록(BRR-03). null이면 아무것도 하지 않는다(기본) */
    internal var tap: BreathTap? = null
    /** 지금 분석 영상 너비. 아직 프레임을 받지 않았으면 0 */
    internal val frameWidth: Int get() = w
    private var moving = false
    private var lastMoveT = 0.0
    private var nextEvalT = 0.0

    fun reset() {
        tap?.onReset(BreathTap.RESET_REQUEST, w, h)
        clear()
    }

    private fun clear() {
        bucketN = 0
        tracker = null
        motion.clearMovers()
        samples.clear()
        joins.clearJoin()
        moving = false
        eval.streak = 0
        staleRefreshes = 0
        badRefT = Double.NEGATIVE_INFINITY
        afterBadRef = false
        badRefRepeat = false
        motion.lastShakeT = Double.NEGATIVE_INFINITY
        nextEvalT = 0.0
        // 옛 측정값을 남기지 않는다
        last = Result(last.tsNs, State.WARMUP, reason = "collecting")
        eval.clearSign()
    }

    /**
     * 프레임 하나를 넣는다. 모든 프레임을 넣어야 진동을 거를 수 있다(미리 솎아내지 않는다).
     * @param externalMotion 이 프레임에서 바깥(공기계의 기존 움직임 감지)이 움직임이라고 봤는지. 그 구간은 MOVING으로 멈춘다
     * @return 새 결과가 나왔으면 그 결과, 아니면 null
     */
    fun addFrame(y: ByteArray, width: Int, height: Int, rowStride: Int, pixelStride: Int, tsNs: Long, externalMotion: Boolean = false): Result? {
        if (width != w || height != h) {
            tap?.onReset(BreathTap.RESET_SIZE, width, height)
            clear()
            w = width
            h = height
            sum = IntArray(w * h)
        } else if (prevTs != 0L && (tsNs <= prevTs || tsNs - prevTs > GAP_NS)) {
            // 프레임이 끊기면 앞뒤를 이어 붙이지 않는다
            tap?.onReset(BreathTap.RESET_GAP, w, h)
            clear()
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
        val luma = (ls / ((w * h + 15) / 16)).toFloat()
        val frames = bucketN
        val ts = bucketStart + bucketTs / bucketN
        bucketN = 0
        tap?.onImage(img)
        return finishStep(Pyramid.build(img), ts, frames, bucketMotion, luma)
    }

    /** 0.1초 묶음 하나를 분석한다. [pyr]는 재생([replayStep])에서 null */
    private fun finishStep(pyr: Pyramid?, ts: Long, frames: Int, external: Boolean, luma: Float): Result {
        lastLuma = luma
        lastBucketFrames = frames
        tap?.onBucket(ts, frames, external, luma)
        lastMotion = null
        eval.lastEval = null
        lastRestart = null
        lastJoin = null
        joins.lastSettle = null
        joins.lastTrimmedS = 0.0
        return step(pyr, ts, external).let { r ->
            if (r.state == State.MEASURING || r.watch.isNotEmpty()) r else r.withWatch(watchPoints())
        }.also { last = it; tap?.onResult(it) }
    }

    /** PC 재생: 기록의 묶음 하나를 분석한다. 점은 [source]가 기록에서 준다 */
    internal fun replayStep(ts: Long, frames: Int, external: Boolean, luma: Float): Result = finishStep(null, ts, frames, external, luma)

    /** PC 재생: 기록의 처음부터 다시 잼(크기 바뀜·끊김·요청). 공기계의 [reset]·[addFrame]과 같은 정리를 한다 */
    internal fun replayReset(width: Int, height: Int) {
        clear()
        w = width
        h = height
    }

    private fun step(pyr: Pyramid?, ts: Long, external: Boolean = false): Result {
        stepMoveCause = null
        val t = ts / 1e9
        val tr = tracker
        if (tr == null) {
            refresh(pyr, t)
            return waiting(ts)
        }
        if (source.stale(tr)) {
            // 재생만: 공기계가 점을 새로 골라 지금 점으로는 더 따라갈 수 없음(BRR-02 강제)
            refresh(pyr, t, "replay")
            return waiting(ts)
        }
        if (nMeas < MIN_POINTS) {
            if (t - refT >= 2) refresh(pyr, t, "few_points")
            return waiting(ts)
        }
        val wasOk = tr.ok.copyOf()
        val g = joins.gap
        val prev = if (g != null) g.last else samples.lastOrNull()
        val prev2 = if (g != null) g.last2 else samples.getOrNull(samples.size - 2)
        val firstStep = g == null && samples.isEmpty()
        source.track(tr, pyr)
        tap?.onTracked(tr)
        val s = motion.removeCommonMotion(tr, t)?.let(joins::shifted)
        if (s == null && cfg.separateLost && firstStep) {
            // 고른 점을 처음부터 따라가지 못함(어둡거나 무늬가 약함). 움직임이 아니라 잴 수 없음
            lastMotion = MotionStat(nMeas, okMeas(tr), 0, (0 until nMeas).count { wasOk[it] } - okMeas(tr), 0f, 0, null)
            if (t - refT >= 2) refresh(pyr, t, "lost_at_start")
            eval.streak = 0
            return unstable(ts)
        }
        val cause = if (s == null) {
            lastMotion = MotionStat(nMeas, okMeas(tr), 0, 0, 0f, 0, "few_points")
            "few_points"
        } else {
            motion.moved(s, prev, prev2, wasOk, tr, firstStep).also { lastMotion = motion.stat } ?: if (external && !motion.explainedByShake(s)) "detector" else null
        }
        if (cause != null && lastMotion?.cause == null) lastMotion = lastMotion?.let { MotionStat(it.points, it.tracked, it.moved, it.lost, it.commonPx, it.limit, cause, it.scattered) }
        if (cause != null) {
            stepMoveCause = cause
            val first = !moving
            moving = true
            lastMoveT = t
            eval.streak = 0
            if (g != null) {
                // 이어 재기 중 다시 움직임: 짧고 같은 종류면 계속 기다리고, 아니면 버리고 새로 모은다
                val why = joins.joinBreak(cause, t, g)
                if (why == null) { g.push(s!!); g.post.clear(); return Result(ts, State.MOVING, reason = "moving") }
                lastJoin = why
                joins.gap = null
            } else if (cfg.join && first) {
                // 움직임이 막 시작될 때만 판단한다(잠잠해지기를 기다리는 중의 움직임은 전처럼 다시 고름)
                val why = joins.joinStart(cause, t)
                if (why == null) {
                    val pre = samples.filter { t - it.t <= joins.levelS() }
                    joins.gap = Gap(t, (0 until nMeas).count { wasOk[it] }, FloatArray(nMeas) { i -> level(pre) { it.x[i] } }, FloatArray(nMeas) { i -> level(pre) { it.y[i] } })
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
            val why = joins.join(tr, g, post)
            if (why == "joined") { eval.streak = 0; nextEvalT = 0.0 }
            if (why == "offset" && cfg.settle && late + SETTLE_STEP_S <= SETTLE_JOIN_S + 1e-9 && (before.isNaN() || g.offMed < before - SETTLE_SHRINK_PX)) {
                // 제자리로 돌아오는 중: 0.5초 뒤 다시 본다
                g.nextCheckT = t + SETTLE_STEP_S
                return Result(ts, State.MOVING, reason = "settling")
            }
            joins.gap = null
            moving = false
            lastJoin = why
            if (why != "joined") { refresh(pyr, t, "motion"); joins.watchTrim(t); return waiting(ts) }
            if (late > 1e-9) joins.lastSettle = "joined_late"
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
            joins.watchTrim(t)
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
                return if (again) eval.fail(ts, "no_reference") else waiting(ts)
            }
            // 다시 잡은 기준에서도 모자라면 모으는 중이 아니라 no_reference
            if (afterBadRef && allLow > REF_LOW_LIMIT) return eval.fail(ts, "no_reference")
            badRefRepeat = false
        } else if (afterBadRef && badRefRepeat) {
            return eval.fail(ts, "no_reference")
        }
        if (cfg.separateLost && staleRefreshes >= 2 && span(t) < cfg.minWindowS) return unstable(ts)
        if (span(t) >= cfg.minWindowS) staleRefreshes = 0
        if (cfg.settle && joins.trimSettling(t)) eval.streak = 0
        if (span(t) < cfg.minWindowS) return waiting(ts, t)
        if (t - joins.joinPostT < JOIN_POST_S) return joinWaiting(ts, t)
        if (!joins.joinRefined) joins.refineJoin()
        if (t < nextEvalT) return last.at(ts)
        nextEvalT = t + 1.0 - 0.01
        return eval.evaluate(tr, ts)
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

    /** 점을 믿고 따라갈 수 없음([Config.separateLost]). 어두우면 too_dark */
    private fun unstable(ts: Long): Result {
        eval.streak = 0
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

    private fun refresh(pyr: Pyramid?, t: Double, why: String? = null) {
        // bad_reference는 구간이 찼어도 센다(진단)
        if (why != null && (why == "bad_reference" || samples.isEmpty() || span(t) < cfg.minWindowS)) lastRestart = why
        afterBadRef = why == "bad_reference"
        badRefRepeat = false
        val (tr, nm) = source.pick(pyr, t)
        tracker = tr
        joins.clearJoin()
        motion.clearMovers()
        nMeas = nm
        refT = t
        samples.clear()
        eval.streak = 0
        nextEvalT = 0.0
        tap?.onRefresh(t, tr, nm)
    }


    /** 이은 뒤 최근 [JOIN_POST_S]초가 모두 움직인 뒤 표본이 될 때까지 WARMUP(남은 초를 알림) */
    private fun joinWaiting(ts: Long, t: Double): Result =
        Result(ts, State.WARMUP, reason = "collecting",
            warmupLeftS = max(JOIN_POST_S - (t - joins.joinPostT), cfg.minWindowS - span(t)).coerceIn(0.0, cfg.minWindowS))

    private fun okMeas(tr: PointTrack) = tr.okCount(nMeas)
    private fun span(t: Double) = win.span(t)
    private fun trim(t: Double) = win.trim(t)
    private fun lowShare(t: Double, span: Double) = win.lowShare(t, span)

    companion object {
        internal const val BUCKET_NS = 95_000_000L
        internal const val GAP_NS = 500_000_000L
        /** 분석용으로 맞추는 표본 속도(Hz) */
        internal const val RATE = 10.0
        internal const val RECENT_S = 4.0
        /** 이어 재기: 처음 움직인 때부터 이만큼(초) 안에 그친 움직임만 잇는다 */
        internal const val JOIN_MAX_S = 3.0
        /** 움직임이 그치고 이만큼(초) 지난 표본부터 이은 뒤 표본으로 쓴다(그 앞은 자리 잡는 중) */
        internal const val JOIN_SETTLE_S = 0.5
        /** 이은 뒤 숫자를 내기 전에 모을 길이(초). 판정의 최근 구간([RECENT_S])이 모두 움직인 뒤 표본이 되게 한다 */
        internal const val JOIN_POST_S = RECENT_S
        internal const val JOIN_MIN_POST = 10
        /** 움직이기 전 모은 실제 표본이 이보다 짧으면(초) 잇지 않고 새로 모은다 */
        internal const val JOIN_MIN_PRE_S = 5.0
        /** 0.1초 분석 간격(초). 빈 구간 길이를 셀 때 한 간격은 표본 사이로 본다 */
        internal const val STEP_S = 0.1
        /** 움직이기 전 따라가던 측정 점 가운데 이 비율 넘게 다시 찾아야 한다 */
        internal const val JOIN_TRACKED = 0.8
        /** 움직이기 전과 뒤의 점 자리 차이: 가운데값이 이 이하(px), [JOIN_FAR_PX]를 넘는 점이 [JOIN_FAR_SHARE] 이하 */
        internal const val JOIN_OFFSET_PX = 0.6f
        internal const val JOIN_FAR_PX = 1.5f
        internal const val JOIN_FAR_SHARE = 0.2
        /** 자리 잡힘 보기: 이어 재기에서 calmS 뒤 더 기다리는 최대(초), 다시 보는 간격(초), 늦게 볼 때 자리를 재는 최근 길이(초), 줄어든다고 볼 최소(px) */
        internal const val SETTLE_JOIN_S = 3.0
        internal const val SETTLE_STEP_S = 0.5
        internal const val SETTLE_LEVEL_S = 1.05
        internal const val SETTLE_SHRINK_PX = 0.02f
        /** 자리 잡힘 보기: 새로 모으기 시작한 뒤 앞부분 버리기를 보는 길이(초), 이동 평균 차이의 최소 문턱(px), 숨 진폭 추정에 곱하는 문턱 배율 */
        internal const val TRIM_WATCH_S = 10.0
        internal const val TRIM_PX = 0.2f
        internal const val TRIM_AMP_K = 0.7f
        internal const val MIN_POINTS = 12
        internal const val MIN_GROUP = 4
        /** 숨 후보를 둘러쌌다고 볼, 상하좌우 띠마다의 정지한 점 수. 둘러싸이지 않아 뺀 무리가 이보다 많으면 no_reference */
        internal const val ENCLOSE_MIN = 2
        internal const val MAX_EXCLUDED = 4
        /** 점을 찾는 가장자리 여백(12px)에 더한, 화면 끝에 닿았다고 볼 거리(px) */
        internal const val EDGE_PX = 16f
        /** 측정 영역 둘레에서 고를 기준 점 수 */
        internal const val RING_POINTS = 150
        /** 공통 흔들림과 맞는 점으로 볼 차이(px)와, 그런 점이 이 비율 미만인 시각이 잦으면 no_reference */
        internal const val REF_TOL_PX = 0.5f
        /** 기준과 맞는 점이 모자란 표본이 측정 구간에서 이 비율을 넘으면 no_reference */
        internal const val REF_LOW_LIMIT = 0.2
        /** 기준 영상 다시 잡기(`bad_reference`): 최근 이 시간(초) 표본의 이 비율 넘게 기준과 맞는 점이 모자라면, 이 간격(초) 이상으로 */
        internal const val BAD_REF_S = 5.0
        internal const val BAD_REF_SHARE = 0.8
        internal const val BAD_REF_GAP_S = 30.0
        /** 영역이 없을 때 따로 노는 면을 볼 화면 가장자리 띠(가로·세로 비율)와, 그 점의 이 비율 넘게 숨 주기로 움직이면 숫자를 내지 않음 */
        internal const val BAND = 0.15f
        internal const val OUTSIDE_SHARE = 0.15
        /** 흔들림으로 볼 0.1초 사이 공통 이동(px)과, 기준과 맞는 점이 이 비율 미만일 때. 본 뒤 이 시간(초) 동안 기존 감지의 판정을 흔들림으로 설명한다 */
        internal const val SHAKE_PX = 0.2f
        internal const val SHAKE_FIT = 0.75f
        internal const val SHAKE_HOLD_S = 1.0
        internal const val MIN_POINT_RATIO = 0.4
        internal const val MIN_EXPLAINED = 0.5
        internal const val PEAK_HALF_HZ = 0.11
        /** 결과에 싣는 점 수 */
        const val MAX_SHOWN = 40
        /** "어두움"(too_dark)으로 볼 평균 휘도(0~255) */
        internal const val DARK_LUMA = 40f
        /** [Wave]에 싣는 최근 신호 길이(초) */
        const val WAVE_S = 3.0
        /** [Tracks]에 싣는 점 수, 길이(초), 간격 */
        const val MAX_TRACKS = 12
        const val TRACK_S = 3.0
        const val TRACK_DT_MS = 200
        /** 부호 잇기에서 같은 점으로 볼 거리(0~1 좌표) */
        internal const val NEAR = 0.05f

    }
}
