"""호흡수 추정 결과(공기계 앱 SSE breath 이벤트)를 검사하고 최신 값 하나만 메모리에 둔다.

- 참고용 값이다. 의료기기가 아니며, 호흡 상태로 알림·허브 이벤트를 만들지 않는다.
- 디스크·로그에 남기지 않는다(값을 로그 문자열에 넣지 않음).
- 관리자 웹 상태에만 준다. 손님 응답, 허브 응답(IFH-01), 허브 긴 조회 tag 에는 넣지 않는다.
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
RECT_EPS = 1e-3        # 앱이 좌표를 소수 4자리로 반올림해 x+w 가 1을 조금 넘을 수 있음


def _num(v, lo: float, hi: float) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi


def _pt(v, lo=0.0, hi=1.0) -> bool:
    return isinstance(v, list) and len(v) == 2 and all(_num(x, lo, hi) for x in v)


def _rect(v) -> bool:
    return (isinstance(v, list) and len(v) == 4 and all(_num(x, 0.0, 1.0) for x in v)
            and v[2] > 0 and v[3] > 0 and v[0] + v[2] <= 1 + RECT_EPS and v[1] + v[3] <= 1 + RECT_EPS)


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
    return out


class BreathLink:
    """공기계 한 대의 최신 호흡 값. 앱이 이 기능을 한 번도 보내지 않았으면(옛 앱·꺼짐) 없음(None)."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.last: dict | None = None
        self.at: float | None = None

    def update(self, obj) -> bool:
        v = validate(obj)
        if v is None:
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
