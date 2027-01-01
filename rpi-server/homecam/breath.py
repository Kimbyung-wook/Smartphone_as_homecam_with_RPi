"""호흡수 추정 결과(공기계 앱 SSE breath 이벤트)를 검사하고 최신 값 하나만 메모리에 둔다.

- 참고용 값이다. 의료기기가 아니며, 호흡 상태로 알림·허브 이벤트를 만들지 않는다.
- 디스크·로그에 남기지 않는다(값을 로그 문자열에 넣지 않음).
- 웹 상태에 준다. 손님에게는 표시용 필드만(guest_view, 사용자 결정 2026-12-30).
  허브 응답(IFH-01), 허브 긴 조회 tag 에는 넣지 않는다.
- 5초 넘게 새 값이 없으면(연결 끊김 포함) OFFLINE 으로 보고 숫자·점·화살표·물결을 지운다.
- 지난 시간(since): 마지막으로 숫자를 받은 때(measured)와 영역 안 움직임(moved)을 받은 때 중 더 최근 것.
  RPi 시계(monotonic)로 받은 때만 메모리에 둔다(공기계와 RPi 시계 차이와 관계없음). 디스크·로그·허브 응답에 넣지 않는다.
  움직임은 앱이 보내는 moved_ago_ms(마지막 영역 안 움직임 뒤 지난 ms, 앱이 common 등은 세지 않음)를 받을 때마다 RPi 시계로
  바꿔 둔다. 필드가 없거나(옛 앱) 틀리거나 null 이면 지난 움직임은 없다. 끔(OFF), RPi·앱 다시 시작(uptime_s 가 줄어듦)이면 지운다
- 지난 호흡수(last, 사용자 결정 2027-01-01): MEASURING 이 아닐 때 마지막으로 잰 숫자와 잰 뒤 지난 시간(ago_ms, 늘 마지막 측정부터)을
  화면에 회색으로 남기도록 같이 준다. 앱 메시지 규칙은 그대로(MEASURING 이 아니면 앱은 숫자를 보내지 않음). 메모리에만 둔다.
  바로 지우는 때: 끔(OFF, 또는 설정에서 측정을 끔), 연결 끊김(5초 넘게 새 값 없음, OFFLINE), RPi·앱 다시 시작.
  측정 영역·줌·렌즈·시험 설정을 바꿔도 지우지 않는다(사용자 결정 2027-01-02: 바꿔도 이전 값이 사라지는 것은 아님).
  바꾸기 직전 조건으로 잰 값이 늦게 와도 그 값과 받은 시각(잰 시각과 1초 안팎)·시험 설정 여부를 그대로 둔다
- 자릿수(bpm_dp): 앱이 호흡 메시지에 bpm_dp(정수 1 또는 2)를 보내면 그 자리까지 둔다. 없거나 다른 값이면 1(옛 앱).
  옛 앱의 첫째 자리 값을 "34.70"처럼 없는 정밀도로 보이지 않게, 화면은 이 자릿수로 그린다
- 호흡 그래프 값(series, breathstore.BreathStore, 사용자 결정 2027-01-02): MEASURING 숫자를 1초 값 그대로 최근 7일.
  오늘은 RAM, 지난 6일은 SD 의 날짜별 파일(정상 종료 때 오늘 것도 씀). 관리자 경로로만 나가고 로그·감사·허브·손님·/api/state 에는 없음.
  측정을 꺼도 남는다(관리자 지우기로 지움). 측정 영역·줌·렌즈·시험 설정을 바꾸거나 앱이 다시 시작하면 그 시각에 경계만 남긴다
"""
from __future__ import annotations

import math
import threading
import time

from .breathstore import BreathStore

STATES = ("WARMUP", "MEASURING", "MOVING", "NO_SIGNAL", "OFF")
STALE_S = 5.0          # 이만큼 새 값이 없으면 OFFLINE
MAX_POINTS = 40
MAX_WAVE = 60          # 3초 ÷ 0.1초 = 30 예상. 넉넉히
MAX_REASON = 64
MAX_WARMUP_LEFT_S = 60.0
MAX_TRACKS = 12        # 궤적을 보내는 점 수(앱: 최대 12)
MAX_MOVED_AGO_MS = 30 * 24 * 3600 * 1000   # moved_ago_ms 상한(30일). 넘으면 틀린 값
MOVE_CAUSES = ("moved", "common", "few_points", "detector", "lost")   # MOVING 을 일으킨 까닭(IFC-05 breath_diag.moving_by 와 같은 이름)
MAX_TRACK_N = 30       # 점 하나의 표본 수(앱: 16 = 3초, 0.2초 간격). 넉넉히 30까지 받는다
RECT_EPS = 1e-3        # 앱이 좌표를 소수 4자리로 반올림해 x+w 가 1을 조금 넘을 수 있음
BPM_DPS = (1, 2)       # 앱이 보낼 수 있는 호흡수 자릿수(bpm_dp). 그 밖·없음은 1


def _num(v, lo: float, hi: float) -> bool:
    """lo~hi 의 유한한 수인지. 정수는 float 로 바꾸지 않고 비교한다(아주 큰 정수에서 math.isfinite 가 OverflowError, BRS-01)."""
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return lo <= v <= hi
    return isinstance(v, float) and math.isfinite(v) and lo <= v <= hi


def _pt(v, lo=0.0, hi=1.0) -> bool:
    return isinstance(v, list) and len(v) == 2 and all(_num(x, lo, hi) for x in v)


def _rect(v) -> bool:
    return (isinstance(v, list) and len(v) == 4 and all(_num(x, 0.0, 1.0) for x in v)
            and v[2] > 0 and v[3] > 0 and v[0] + v[2] <= 1 + RECT_EPS and v[1] + v[3] <= 1 + RECT_EPS)


def _tracks(v, n_points: int) -> dict | None:
    """MEASURING 의 점별 실제 변위 궤적. 형식이 틀리면 None(이 필드만 버림).
    xy[i] = [dx0, dy0, dx1, dy1, ...] (0~1 좌표의 변위, 확대 안 함), 놓친 표본은 dx·dy 둘 다 null."""
    if not isinstance(v, dict):
        return None
    end, dt, idx, xy = v.get("end_ts_ms"), v.get("dt_ms"), v.get("idx"), v.get("xy")
    if not (isinstance(end, int) and not isinstance(end, bool) and 0 < end < 10 ** 14 and _num(dt, 10, 1000)):
        return None
    if not (isinstance(idx, list) and isinstance(xy, list) and len(idx) == len(xy) <= MAX_TRACKS):
        return None
    if not all(isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n_points for i in idx) or len(set(idx)) != len(idx):
        return None
    for t in xy:
        if not (isinstance(t, list) and len(t) % 2 == 0 and len(t) <= 2 * MAX_TRACK_N):
            return None
        for k in range(0, len(t), 2):
            a, b = t[k], t[k + 1]
            if not ((a is None and b is None) or (_num(a, -1.0, 1.0) and _num(b, -1.0, 1.0))):
                return None
    media = {k: v[k] for k in ("end_media_us", "end_media_us_hq") if v.get(k) is not None}
    if not all(isinstance(m, int) and not isinstance(m, bool) and 0 <= m < 10 ** 15 for m in media.values()):
        return None
    return {"end_ts_ms": end, "dt_ms": dt, "idx": idx, "xy": xy, **media}


def validate(obj) -> dict | None:
    """breath 이벤트 하나를 검사해 쓸 필드만 돌려준다. 형식·범위가 틀리면 None(이벤트를 버림).
    bpm·vectors·wave 는 MEASURING 에서만 받는다(다른 상태면 버리지 않고 뺀다)."""
    if not isinstance(obj, dict):
        return None
    st = obj.get("state")
    if st not in STATES:
        return None
    ts = obj.get("ts_ms")
    if not (isinstance(ts, int) and not isinstance(ts, bool) and 0 < ts < 10 ** 14):
        return None
    out: dict = {"ts_ms": ts, "state": st}
    if st == "OFF":
        return out
    conf = obj.get("confidence")
    if conf is not None and not _num(conf, 0.0, 1.0):
        return None
    out["confidence"] = conf
    reason = obj.get("reason")
    if reason is not None and not (isinstance(reason, str) and len(reason) <= MAX_REASON and reason.isprintable()):
        return None
    out["reason"] = reason
    region = obj.get("region")
    if region is not None and not _rect(region):
        return None
    out["region"] = region
    points = obj.get("points")
    if points is None:
        points = []
    if not (isinstance(points, list) and len(points) <= MAX_POINTS and all(_pt(p) for p in points)):
        return None
    out["points"] = points
    frame = obj.get("frame")
    if frame is not None and not (isinstance(frame, list) and len(frame) == 2
                                  and all(isinstance(x, int) and not isinstance(x, bool) and 0 < x <= 8192 for x in frame)):
        return None
    out["frame"] = frame
    # roi: 적용 중인 측정 영역(OFF 를 뺀 모든 상태), watch: 따라가는 점(WARMUP·MOVING·NO_SIGNAL).
    # 새 필드라 틀리면 이 필드만 버리고 이벤트는 살린다. 옛 앱은 없음
    roi = obj.get("roi")
    if "roi" in obj and (roi is None or _rect(roi)):
        out["roi"] = roi
    # tuned: 시험 설정(IFC-07 breath_tune)으로 재는 중. 참·거짓만 받고 틀리면 이 필드만 버린다. 옛 앱은 없음
    if isinstance(obj.get("tuned"), bool):
        out["tuned"] = obj["tuned"]
    # move_cause: MOVING 을 일으킨 까닭. 지난 시간의 "마지막 움직임"은 moved 만 센다. 틀리면 이 필드만 버린다
    if st == "MOVING" and obj.get("move_cause") in MOVE_CAUSES:
        out["move_cause"] = obj["move_cause"]
    # moved_ago_ms: 마지막 영역 안 움직임 뒤 지난 ms(앱이 메시지를 만든 때 기준). null 은 "없었음". 틀리면 이 필드만 버린다
    if "moved_ago_ms" in obj:
        m = obj["moved_ago_ms"]
        if m is None or (type(m) is int and 0 <= m <= MAX_MOVED_AGO_MS):
            out["moved_ago_ms"] = m
    if st in ("WARMUP", "MOVING", "NO_SIGNAL"):
        watch = obj.get("watch")
        if isinstance(watch, list) and len(watch) <= MAX_POINTS and all(_pt(p) for p in watch):
            out["watch"] = watch
    if st == "WARMUP":
        # 측정 구간이 찰 때까지 남은 초(앱 0~15). 틀린 값은 이 필드만 버리고 이벤트는 살린다. 옛 앱은 없음
        left = obj.get("warmup_left_s")
        if _num(left, 0.0, MAX_WARMUP_LEFT_S):
            out["warmup_left_s"] = round(float(left), 1)
    if st == "MEASURING":
        bpm = obj.get("bpm")
        if not _num(bpm, 1.0, 200.0):
            return None
        vectors = obj.get("vectors")
        if vectors is None:
            vectors = []
        if not (isinstance(vectors, list) and len(vectors) in (0, len(points))
                and all(_pt(v, -1.0, 1.0) for v in vectors)):
            return None
        wave = obj.get("wave")
        if wave is not None:
            if not isinstance(wave, dict):
                return None
            end, dt, v = wave.get("end_ts_ms"), wave.get("dt_ms"), wave.get("v")
            # end_media_us: 저화질 실시간 fMP4 시각(µs), end_media_us_hq: 고화질. 그 스트림이 시작 전이면 없음
            media = {k: wave[k] for k in ("end_media_us", "end_media_us_hq") if wave.get(k) is not None}
            if not (isinstance(end, int) and not isinstance(end, bool) and 0 < end < 10 ** 14
                    and _num(dt, 10, 1000) and isinstance(v, list) and len(v) <= MAX_WAVE
                    and all(_num(x, -1.0, 1.0) for x in v)):
                return None
            if not all(isinstance(m, int) and not isinstance(m, bool) and 0 <= m < 10 ** 15 for m in media.values()):
                return None
            wave = {"end_ts_ms": end, "dt_ms": dt, "v": v, **media}
        dp = obj.get("bpm_dp")
        dp = dp if type(dp) is int and dp in BPM_DPS else 1   # 없거나 다른 값(옛 앱)은 첫째 자리
        out.update(bpm=round(float(bpm), dp), bpm_dp=dp, vectors=vectors, wave=wave)
        # tracks: MEASURING 에서만(다른 상태면 뺌). 틀리면 이 필드만 버린다
        if obj.get("tracks") is not None:
            tracks = _tracks(obj.get("tracks"), len(points))
            if tracks is not None:
                out["tracks"] = tracks
    return out


# 손님에게 주는 호흡 필드(사용자 결정 2026-12-30: 손님도 영상 위 호흡 표시를 봄). 화면 표시에 쓰는 검사된 값만.
# 진단(breath_diag)·처리 부담·설정값은 공기계 상태(camera)에 있어 여기 오지 않는다. 새 필드는 일부러 넣지 않으면 손님에게 가지 않는다
GUEST_KEYS = ("state", "ts_ms", "age_ms", "confidence", "reason", "region", "points", "frame",
              "warmup_left_s", "bpm", "bpm_dp", "vectors", "wave", "roi", "watch", "tracks", "tuned", "since", "last")
GUEST_WAVE_KEYS = ("end_ts_ms", "dt_ms", "v", "end_media_us", "end_media_us_hq")
GUEST_TRACK_KEYS = ("end_ts_ms", "dt_ms", "idx", "xy", "end_media_us", "end_media_us_hq")


def guest_view(v: dict | None) -> dict | None:
    """view() 값에서 손님용 필드만 골라 새로 만든다(관리자 값을 통째로 넘기지 않음)."""
    if v is None:
        return None
    out = {k: v[k] for k in GUEST_KEYS if k in v}
    if isinstance(out.get("wave"), dict):
        out["wave"] = {k: out["wave"][k] for k in GUEST_WAVE_KEYS if k in out["wave"]}
    if isinstance(out.get("tracks"), dict):
        out["tracks"] = {k: out["tracks"][k] for k in GUEST_TRACK_KEYS if k in out["tracks"]}
    return out


def guest_view_rect(v) -> dict | None:
    """공기계 상태 breath_view 를 손님용으로: {"lq":[x,y,w,h], "hq":[...]} 의 숫자 4개만. 모양이 틀리면 그 화질은 뺀다."""
    if not isinstance(v, dict):
        return None
    ok = lambda r: isinstance(r, list) and len(r) == 4 and all(_num(x, -100.0, 100.0) for x in r)
    return {q: [float(x) for x in v[q]] for q in ("lq", "hq") if ok(v.get(q))}


class BreathLink:
    """공기계 한 대의 최신 호흡 값. 앱이 이 기능을 한 번도 보내지 않았으면(옛 앱·꺼짐) 없음(None)."""

    def __init__(self, clock=time.monotonic, wall=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.series = BreathStore(None, wall)   # 관리자 그래프 값(오늘 RAM + 지난 날 SD). 폴더는 App 이 붙인다. 자기 잠금을 쓴다
        self.last: dict | None = None
        self.at: float | None = None
        self.dropped = 0   # 형식이 틀려 통째로 버린 이벤트 수(BRS-03, 관리자 상태 탭). 값은 남기지 않는다
        self.measured_at: float | None = None   # 마지막으로 숫자(MEASURING)를 받은 RPi 시각(monotonic)
        self.moved_at: float | None = None      # 마지막 영역 안 움직임의 RPi 시각(앱 moved_ago_ms 로 환산)
        self.uptime: int | None = None          # 공기계 앱이 켜진 뒤 지난 초(IFC-05 uptime_s). 줄면 앱이 다시 시작함
        self.last_bpm: tuple[float, bool, int] | None = None   # 마지막으로 잰 (숫자, 시험 설정 여부, 자릿수). 잰 때는 measured_at
        self.lens: tuple | None = None          # 공기계 상태의 (lens_id, zoom). 바뀌면 그래프에 경계만 남긴다

    def reject(self):
        with self.lock:
            self.dropped += 1

    def update(self, obj) -> bool:
        try:
            v = validate(obj)
        except (ValueError, TypeError, OverflowError, RecursionError):   # 숫자 변환 오류도 틀린 값(BRS-01·02)
            v = None
        if v is None:
            self.reject()
            return False
        with self.lock:
            now = self.clock()
            if self.at is not None and now - self.at > STALE_S:
                self.last_bpm = None   # 끊겼다 다시 이어짐: 끊기기 전 숫자는 남기지 않는다
            self.last, self.at = v, now
            if v["state"] == "MEASURING":
                self.measured_at = now
                if isinstance(v.get("bpm"), (int, float)) and not isinstance(v.get("bpm"), bool):
                    self.last_bpm = (v["bpm"], v.get("tuned") is True, v.get("bpm_dp", 1))
                    self.series.add(v["bpm"], v.get("bpm_dp", 1), v.get("tuned") is True)
            if v["state"] != "OFF":   # 받을 때마다 RPi 시계로 바꿈. 필드가 없거나 null 이면 지난 움직임 없음
                ma = v.get("moved_ago_ms")
                self.moved_at = None if ma is None else now - ma / 1000
            else:
                self.measured_at = self.moved_at = None
                self.last_bpm = None   # 측정을 꺼도 그래프 값은 7일 동안 남는다(사용자 결정 2027-01-02)
        return True

    def forget_bpm(self, stop: bool = False):
        """측정 조건을 설정에서 바꿈. 측정을 끈 것(stop)이면 지난 호흡수를 바로 지운다.
        영역·줌·렌즈·시험 설정만 바꾼 것이면 지난 호흡수는 남기고(사용자 결정 2027-01-02), 그래프에 경계만 남긴다"""
        if stop:
            with self.lock:
                self.last_bpm = None
        self.series.mark()

    def note_uptime(self, up):
        """공기계 상태의 uptime_s. 앞보다 줄었으면 앱이 다시 시작한 것이라 지난 시간 기록과 지난 호흡수를 지운다."""
        if isinstance(up, bool) or not isinstance(up, int) or up < 0:
            return
        with self.lock:
            restarted = self.uptime is not None and up < self.uptime
            if restarted:
                self.measured_at = self.moved_at = None
                self.last_bpm = None
            self.uptime = up
        if restarted:
            self.series.mark()   # 앱이 다시 시작함: 앞뒤를 잇지 않는다

    def note_lens(self, lens_id, zoom):
        """공기계 상태의 렌즈·줌. 앞과 다르면(다른 곳에서 바꿈 포함) 그래프에 경계만 남긴다(지난 호흡수는 둠)."""
        cur = (lens_id, zoom)
        with self.lock:
            changed = self.lens is not None and cur != self.lens
            self.lens = cur
        if changed:
            self.series.mark()

    def _since(self) -> dict | None:
        """{"kind": "measured"·"moved", "ago_ms"}: 둘 중 더 최근 것. 기록이 없으면 None. self.lock 안에서 부른다"""
        cands = [(t, k) for t, k in ((self.measured_at, "measured"), (self.moved_at, "moved")) if t is not None]
        if not cands:
            return None
        t, k = max(cands)
        return {"kind": k, "ago_ms": max(0, int((self.clock() - t) * 1000))}

    def view(self) -> dict | None:
        """웹에 줄 값. age_ms: RPi 가 받은 뒤 지난 시간. 5초 넘게 새 값이 없으면 OFFLINE(숫자·점 없음).
        OFF(끔)는 더 오지 않으므로 그대로 둔다."""
        with self.lock:
            last, at, since = self.last, self.at, self._since()
        if last is None:
            return None
        age = self.clock() - at
        if last["state"] != "OFF" and age > STALE_S:
            with self.lock:
                self.last_bpm = None   # 연결 끊김: 지난 호흡수는 바로 지운다
            return {"state": "OFFLINE", "ts_ms": last["ts_ms"], "age_ms": int(age * 1000), "since": since}
        out = {**last, "age_ms": int(age * 1000), "since": since}
        if last["state"] not in ("MEASURING", "OFF"):
            with self.lock:
                lb, mt = self.last_bpm, self.measured_at
            if lb is not None and mt is not None:
                out["last"] = {"bpm": lb[0], "tuned": lb[1], "dp": lb[2], "ago_ms": max(0, int((self.clock() - mt) * 1000))}
        return out

    def clear(self):
        with self.lock:
            self.last = self.at = None
            self.measured_at = self.moved_at = None
            self.last_bpm = None
