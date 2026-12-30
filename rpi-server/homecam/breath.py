"""호흡수 추정 결과(공기계 앱 SSE breath 이벤트)를 검사하고 최신 값 하나만 메모리에 둔다.

- 참고용 값이다. 의료기기가 아니며, 호흡 상태로 알림·허브 이벤트를 만들지 않는다.
- 디스크·로그에 남기지 않는다(값을 로그 문자열에 넣지 않음).
- 웹 상태에 준다. 손님에게는 표시용 필드만(guest_view, 사용자 결정 2026-12-30).
  허브 응답(IFH-01), 허브 긴 조회 tag 에는 넣지 않는다.
- 5초 넘게 새 값이 없으면(연결 끊김 포함) OFFLINE 으로 보고 숫자·점·화살표·물결을 지운다.
"""
from __future__ import annotations

import math
import threading
import time

STATES = ("WARMUP", "MEASURING", "MOVING", "NO_SIGNAL", "OFF")
STALE_S = 5.0          # 이만큼 새 값이 없으면 OFFLINE
MAX_POINTS = 40
MAX_WAVE = 60          # 3초 ÷ 0.1초 = 30 예상. 넉넉히
MAX_REASON = 64
MAX_WARMUP_LEFT_S = 60.0
MAX_TRACKS = 12        # 궤적을 보내는 점 수(앱: 최대 12)
MAX_TRACK_N = 30       # 점 하나의 표본 수(앱: 16 = 3초, 0.2초 간격). 넉넉히 30까지 받는다
RECT_EPS = 1e-3        # 앱이 좌표를 소수 4자리로 반올림해 x+w 가 1을 조금 넘을 수 있음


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
        out.update(bpm=round(float(bpm), 1), vectors=vectors, wave=wave)
        # tracks: MEASURING 에서만(다른 상태면 뺌). 틀리면 이 필드만 버린다
        if obj.get("tracks") is not None:
            tracks = _tracks(obj.get("tracks"), len(points))
            if tracks is not None:
                out["tracks"] = tracks
    return out


# 손님에게 주는 호흡 필드(사용자 결정 2026-12-30: 손님도 영상 위 호흡 표시를 봄). 화면 표시에 쓰는 검사된 값만.
# 진단(breath_diag)·처리 부담·설정값은 공기계 상태(camera)에 있어 여기 오지 않는다. 새 필드는 일부러 넣지 않으면 손님에게 가지 않는다
GUEST_KEYS = ("state", "ts_ms", "age_ms", "confidence", "reason", "region", "points", "frame",
              "warmup_left_s", "bpm", "vectors", "wave", "roi", "watch", "tracks")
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

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.last: dict | None = None
        self.at: float | None = None
        self.dropped = 0   # 형식이 틀려 통째로 버린 이벤트 수(BRS-03, 관리자 상태 탭). 값은 남기지 않는다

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
            self.last, self.at = v, self.clock()
        return True

    def view(self) -> dict | None:
        """웹에 줄 값. age_ms: RPi 가 받은 뒤 지난 시간. 5초 넘게 새 값이 없으면 OFFLINE(숫자·점 없음).
        OFF(끔)는 더 오지 않으므로 그대로 둔다."""
        with self.lock:
            last, at = self.last, self.at
        if last is None:
            return None
        age = self.clock() - at
        if last["state"] != "OFF" and age > STALE_S:
            return {"state": "OFFLINE", "ts_ms": last["ts_ms"], "age_ms": int(age * 1000)}
        return {**last, "age_ms": int(age * 1000)}

    def clear(self):
        with self.lock:
            self.last = self.at = None
