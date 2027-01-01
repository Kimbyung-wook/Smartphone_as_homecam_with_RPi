"""메모리 상태: 감지(SRV-04), 영상통화 허용(SRV-06, 켠 뒤 일정 시간만), 공기계 연결(SRV-07).

/hub/status 는 여기 값만 읽는다. 디스크를 읽지 않는다(REL-05).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from collections import deque

from .breath import BreathLink

log = logging.getLogger(__name__)

KINDS = ("motion", "sound")
_ACTIVE = {"motion": ("active", "inactive"), "sound": ("detected", "not detected")}


class Detection:
    """감지 종류 하나(움직임 또는 소리)의 상태.

    - 마지막 감지 뒤 hold_s 동안 active (ST-10)
    - seq 는 새 이벤트마다 1 증가. 같은 event_id 의 반복 보고(진행 중 알림, 재전송)는 올리지 않는다.
      단, 유지 시간이 끝난 뒤 다시 온 보고는 새 감지로 본다.
    """

    def __init__(self, hold_s: float):
        self.hold_s = hold_s
        self.seq = 0
        self.until = 0.0  # monotonic
        self.last_event_id: str | None = None
        self._recent_ids: deque[str] = deque(maxlen=64)

    def active(self, now: float) -> bool:
        return now < self.until

    def report(self, event_id: str | None, detected_at: float, now: float) -> bool:
        """감지 보고 반영. seq 가 올랐으면 True."""
        was_active = self.active(now)
        new_until = detected_at + self.hold_s
        if new_until <= now:
            return False  # 너무 오래된 보고
        known = event_id is not None and event_id in self._recent_ids
        bumped = (not was_active) or (event_id is not None and not known)
        if bumped:
            self.seq += 1
        if event_id is not None and not known:
            self._recent_ids.append(event_id)
        self.last_event_id = event_id
        self.until = max(self.until, new_until)
        return bumped


class CameraLink:
    """공기계 이벤트 스트림으로 알게 된 연결 상태(IFC-08)와 공기계 상태값(IFC-05)."""

    def __init__(self, offline_after_s: float, clock=time.monotonic):
        self.offline_after_s = offline_after_s
        self.clock = clock
        self.started = clock()
        self.last_seen: float | None = None
        self.info: dict = {}
        self.on_up = None   # 끊김·모름 → 연결로 바뀔 때 부른다(허브 기다리기를 깨움). State 가 넣는다
        self.breath = BreathLink(clock)   # 호흡수 추정 최신 값(메모리만, 관리자 웹에만)

    def seen(self):
        """공기계 소식을 받음. State.lock 밖에서만 부른다(on_up 이 State.lock 을 잡으므로, 안에서 부르면 멈춘다. LPS-03)"""
        now = self.clock()
        was = self.last_seen is not None and now - self.last_seen <= self.offline_after_s
        self.last_seen = now
        if not was and self.on_up:
            self.on_up()

    def next_flip(self, now: float) -> float:
        """ok() 가 시간만으로 바뀌는 다음 시각(모름 → 끊김, 연결 → 끊김). 없으면 inf"""
        if self.last_seen is None:
            t = self.started + self.offline_after_s
        else:
            t = self.last_seen + self.offline_after_s + 0.01
        return t if t > now else math.inf

    def update(self, status: dict):
        self.info = {k: status.get(k) for k in CAMERA_INFO_KEYS if k in status} or self.info
        self.breath.note_uptime(status.get("uptime_s"))   # 앱이 다시 시작하면 호흡 지난 시간 기록을 지운다
        if "lens_id" in status or "zoom" in status:   # 렌즈·줌이 바뀌면 지난 호흡수를 지운다(공기계에서 바꾼 것 포함)
            self.breath.note_lens(status.get("lens_id"), status.get("zoom"))

    def ok(self) -> bool | None:
        now = self.clock()
        if self.last_seen is None:
            # 막 켜진 뒤 한 주기 동안은 아직 모른다(null). 그 뒤에도 소식이 없으면 false.
            return None if now - self.started < self.offline_after_s else False
        return now - self.last_seen <= self.offline_after_s

    def battery(self) -> tuple[int | None, bool | None]:
        """지금의 배터리 잔량(0~100)과 전원 연결 여부. 연결이 끊겼거나(옛 값을 지금 값처럼 보내지 않음),
        앱이 잔량을 모르거나(-1) 범위를 벗어나면 둘 다 None. 허브(rtsp.cams[])와 관리자 웹(cams[])이 같이 쓴다"""
        if self.ok() is not True:
            return None, None
        pct, plugged = self.info.get("battery_pct"), self.info.get("plugged")
        if type(pct) is not int or not 0 <= pct <= 100:
            return None, None
        return pct, plugged if type(plugged) is bool else None


# 공기계 GET /status 와 SSE status 의 필드(안드로이드 앱 담당 제안안)
CAMERA_INFO_KEYS = (
    "uptime_s", "battery_temp_c", "battery_pct", "plugged", "thermal_status",
    "storage_free_bytes", "quota_bytes", "lq_used_bytes", "hq_used_bytes", "lq_oldest_ms",
    "hq_recording", "hq_enabled", "call_active", "lq_fps", "hq_fps", "camera_running", "app_version",
    "build_date",
    # 앱 업데이트(OTA) 진행: none/offered/requested/downloading/installing/failed
    "update_state", "update_version", "update_error",
    # 렌즈: 지금 쓰는 렌즈·줌, 설정한 렌즈를 열 수 없어 기본 렌즈로 대신 찍는 중인지
    "lens_id", "zoom", "lens_missing",
    # 공기계가 실제로 쓰는 크기·fps(설정과 다를 수 있음)
    "hq_width", "hq_height", "lq_width", "lq_height", "fps",
    # 영상을 시계 방향으로 몇 도 돌리면 똑바로 보이는지(가속도 센서로 잰 공기계 자세, 화면 회전 자동에 씀)
    "upright_rotation",
    # 자세 진단(앱 다음 판): ok/flat/waiting/no_sensor, 자세 값의 출처 sensor/saved
    "orientation_state", "orientation_source",
    # 앱이 마지막으로 켜진 이유(앱 다음 판): boot/update/restart/manual. 재연결이 늦을 때 원인 구분에 씀
    "start_reason",
    # 자동 시작 단계 기록(trigger/received_ms/launch/notified/activity_ms/service_ms/service_reason)과
    # 마지막 비정상 종료(ts_ms/type/where). 없으면 null
    "last_auto_start", "last_crash",
    # 초점(CAP-08): 실제로 쓰는 방식 auto/point/far, 지점(저화질 프레임 회전 전 0~1), 지금 렌즈가 지원하는 방식,
    # 초점 상태, 초점 거리(디옵터, 0 = 무한대)
    "focus_mode", "focus_x", "focus_y", "focus_modes", "focus_state", "focus_distance_dpt",
    # 지점 초점의 AF 방식(once/video/picture)과 초점 진단(af_mode, af_trigger_ms 등, 카메라가 꺼져 있으면 null)
    "focus_af", "focus_diag", "record_audio",
    # 호흡수 추정 처리 부담(앱 담당과 맞춤, 켜져 있을 때만): 프레임 하나 평균·최대 ms, 넣은 프레임/초, 넘긴 프레임 수,
    # 분석 영상(0~1)이 저화질·고화질 영상 안의 어느 사각형인지 {"lq":[x,y,w,h], "hq":[...]}.
    # 이 가운데 breath_view 만 손님에게도 간다(점을 영상 위에 맞춰 그리는 데 필요, server.GUEST_CAMERA_KEYS)
    "breath_enabled", "breath_state", "breath_ms_avg", "breath_ms_max", "breath_busy_pct",
    "breath_frames", "breath_skipped", "breath_skipped_total", "breath_stabilization_off", "breath_diag", "breath_view", "stream_fov",
    # 노이즈 제거(IFC-07 noise_mode): 실제로 쓰는 값 auto/off/high, 지금 렌즈가 지원하는 값 목록. 없으면(옛 앱) 웹에 칸을 숨긴다
    "noise_mode", "noise_modes",
    # 촬영 진단(마지막 프레임): noise_reduction(카메라가 실제로 쓴 방식)·exposure_ms·iso. 카메라가 꺼져 있으면 null.
    # 관리자 상태에만 보낸다(손님 상태의 camera 는 GUEST_CAMERA_KEYS 만)
    "capture_diag",
    # 야간 모드(IFC-07 night_*): 켜졌는지, 판단에 쓰는 밝기 night_lux(lux, 소수 한 자리, 모르면 null),
    # 까닭 off/manual/auto/no_sensor, 실제 프레임 범위 [min, max](야간이면 가변).
    # night_source "camera": 새 앱(0.3.26~)은 카메라가 잰 밝기(추정)로 판단한다. 없으면 옛 앱이고 night_lux 는 조도 센서 값.
    # night_sensor_lux: 조도 센서 값(공기계 화면이 켜져 새 값이 올 때만, 아니면 null).
    # 조도 소스 설정(0.3.27~ night_source camera/sensor)이 있으면 night_source 는 고른 소스, night_lux 는 그 소스의 값,
    # night_camera_lux 는 소스와 상관없는 카메라 추정값(0.3.26 앱에는 없음). 모두 관리자 상태에만
    "night_active", "night_lux", "night_reason", "night_fps_range", "night_source", "night_sensor_lux",
    "night_camera_lux",
    # 인코더 실제 출력(지난 10초): {"lq": {kbps, kbit_per_frame, key_max_ms}, "hq": 같음 또는 null}. 카메라가 꺼져 있으면 null.
    # 관리자 상태에만
    "enc_diag",
    # 통화 받기(카메라별, IFC-07 call_accept). false 면 이 공기계로는 영상통화를 하지 않는다. 없으면(옛 앱) 켬으로 본다
    "call_accept",
    # 공기계 기종(앱 0.3.12부터, 예: "Note8"). 없으면(옛 앱) 웹에 줄을 숨긴다. 화면 이름은 RPi 설정의 name 을 쓴다
    "device_model",
    # 카메라 능력 진단(앱 다음 판, 지금 렌즈): 하드웨어 수준, 처리 스트림 수, 4:3 YUV 크기와 넷째 스트림 가능 여부.
    # 관리자 상태에만(손님 GUEST_CAMERA_KEYS·허브 응답에 없음). 로그에는 caps_summary 로 고른 값만(camclient)
    "camera_caps",
    # 분석 출력 키우기(IFC-05 breath_hires, 관리자 시험판)의 상태, 지금 분석 출력 크기, 움직임 감지 평상시 수준.
    # 관리자 상태에만(손님·허브에 없음). 로그에는 hires_summary·noise_summary 로 고른 값만(camclient)
    "breath_hires", "analysis_size", "motion_noise",
)


# ---- 카메라 능력(camera_caps) 로그 한 줄 ----
CAPS_LEVELS = {"legacy", "limited", "full", "level_3", "external", "unknown"}
CAPS_YUV_MAX = 10   # 로그에 적는 4:3 YUV 크기 수(넘으면 개수만)


def _caps_int(v, hi: int) -> int | None:
    return v if type(v) is int and 0 <= v <= hi else None


def _caps_bool(v) -> str:
    return "예" if v is True else "아니오" if v is False else "모름"


# ---- 분석 출력 키우기(breath_hires)·움직임 감지 평상시 수준(motion_noise) 로그 한 줄 ----
HIRES_STATES = {"off", "standby", "active", "scaled", "fallback"}
_NAME = re.compile(r"[a-z_]{1,32}")


def _name(v) -> str:
    """아는 모양(영문 소문자·_ 32자 이하)의 이름만 그대로, 아니면 "?". 글자가 아니면(목록·dict) 비교하지 않는다"""
    return v if isinstance(v, str) and _NAME.fullmatch(v) else "?"


def _num(v, hi: float, nd: int = 1) -> str | None:
    """참거짓이 아닌 유한한 숫자이고 0~hi 이면 소수 nd 자리 글자, 아니면 None"""
    # 범위 비교만으로 nan·inf 도 걸러진다. math.isfinite 는 아주 큰 정수에서 OverflowError 를 낸다
    if type(v) not in (int, float) or not 0 <= v <= hi:
        return None
    return f"{round(float(v), nd):g}" if nd else str(int(v))


def _size(v) -> str | None:
    if isinstance(v, list) and len(v) == 2 and all(type(x) is int and 0 < x <= 100000 for x in v):
        return f"{v[0]}x{v[1]}"
    return None


def hires_summary(h, analysis_size=None) -> str | None:
    """breath_hires 를 로그 한 줄로: 상태·까닭·큰 출력 크기·지금 분석 크기만(검증한 값). 매번 바뀌는 fps·시간·장 수는 넣지 않아
    같은 상태면 같은 줄이 된다. dict 가 아니면(null = 카메라 꺼짐, 옛 앱) None"""
    if not isinstance(h, dict):
        return None
    st = h.get("state")
    parts = [f"상태 {st if isinstance(st, str) and st in HIRES_STATES else _name(st)}"]
    if h.get("reason") is not None:
        parts.append(f"까닭 {_name(h.get('reason'))}")
    if h.get("size") is not None:
        parts.append(f"크기 {_size(h.get('size')) or '?'}")
    if analysis_size is not None:
        parts.append(f"분석 {_size(analysis_size) or '?'}")
    return " · ".join(parts)


def noise_summary(m) -> str | None:
    """motion_noise 를 로그 한 줄로(검증한 숫자만). dict 가 아니면 None"""
    if not isinstance(m, dict):
        return None
    src = m.get("source")
    q = lambda k, hi, nd=2: _num(m.get(k), hi, nd) or "?"
    return (f"출처 {src if src in ('camera', 'scaled') else '?'} · {q('frames', 100000, 0)}장 · 칸 차이 평균 {q('cell_diff_avg', 255)}"
            f" · 95% {q('cell_diff_p95', 255)} · 바뀐 칸 {q('level_avg', 100)}%")


def caps_summary(caps) -> str | None:
    """camera_caps 를 로그 한 줄로. 정해진 키만, 숫자·참거짓·아는 이름으로 검증한다(공기계 글자는 그대로 적지 않음).
    매번 달라질 수 있는 query_ms 는 넣지 않아 같은 능력이면 같은 줄이 된다. dict 가 아니면(null 포함) None"""
    if not isinstance(caps, dict):
        return None
    lv = caps.get("hardware_level")
    level = lv if isinstance(lv, str) and (lv in CAPS_LEVELS or re.fullmatch(r"[0-9]{1,4}", lv)) else "?"   # 글자가 아니면(목록 등) 비교하지 않는다

    def size(v):
        if isinstance(v, list) and len(v) == 2 and all(_caps_int(x, 100000) for x in v):
            return f"{v[0]}x{v[1]}"
        return None
    mps = _caps_int(caps.get("max_proc_streams"), 64)
    parts = [f"수준 {level}", f"처리 스트림 {mps if mps is not None else '모름'}",
             f"분석 {size(caps.get('analysis_size')) or '모름'}", f"셋 구성 {_caps_bool(caps.get('three_streams'))}"]
    yuv = caps.get("yuv_4_3")
    if isinstance(yuv, list):
        items = []
        for y in yuv[:CAPS_YUV_MAX]:
            sz = size(y.get("size")) if isinstance(y, dict) else None
            if not sz:
                items.append("?")
                continue
            ms = y.get("min_frame_ms")
            ms = f"{float(ms):.1f}ms" if type(ms) in (int, float) and 0 < ms < 100000 else "?ms"
            items.append(f"{sz}({ms}, 30fps {_caps_bool(y.get('fps30'))}, 넷째 {_caps_bool(y.get('four_streams'))})")
        more = f" 외 {len(yuv) - CAPS_YUV_MAX}개" if len(yuv) > CAPS_YUV_MAX else ""
        parts.append(f"4:3 YUV {len(yuv)}개: {', '.join(items) or '없음'}{more}")
    else:
        parts.append("4:3 YUV 모름")
    err = caps.get("error")
    if err is not None:
        parts.append(f"조회 실패 {err if isinstance(err, str) and re.fullmatch(r'[A-Za-z0-9_.$]{1,64}', err) else '?'}")
    return " · ".join(parts)


def call_accepts(link: CameraLink) -> bool:
    """이 공기계가 영상통화를 받는지(통화 받기 설정). 모르면 받는 것으로 본다."""
    return link.info.get("call_accept") is not False


class State:
    def __init__(self, hold_s: float, offline_after_s: float, call_allow_s: float = 60.0,
                 clock=time.monotonic, wall=time.time):
        self.clock = clock
        self.wall = wall
        self.lock = threading.Lock()
        self.det = {k: Detection(hold_s) for k in KINDS}
        # 공기계별 감지(웹 관리자 화면의 영상 위 배지용). 키: None = 첫 공기계, 그 밖에는 공기계 id.
        # 허브 응답(IFH-01)과 seq 는 위의 합친 값(self.det)만 쓴다. 유지 시간은 같은 hold_s
        self.hold_s = hold_s
        self.cam_det: dict[str | None, dict[str, Detection]] = {}
        # 허브 기다리기(IFH-01 wait): 바뀜 판단 값이 바뀌면 깨운다. 잠금은 self.lock 을 같이 쓴다
        self.changed = threading.Condition(self.lock)
        self.hub_waiting = 0
        self._hub_stop = False
        self._hub_seq = 0
        self._hub_latest: dict[str, int] = {}   # 허브 IP → 가장 최근 기다림 번호(옛 기다림은 돌려보냄)
        self.camera = CameraLink(offline_after_s, clock)
        self.camera.on_up = self._wake
        # 둘째 공기계부터의 연결 상태(공기계 여러 대). 허브 camera_ok 는 모든 공기계를 합친다
        self.extra_links: list[CameraLink] = []
        self.recent: deque[dict] = deque(maxlen=50)
        self.hub_last_poll: float | None = None
        self.started_wall = wall()
        # 영상통화 허용(IFC-06): 켜면 call_allow_s 동안만. RPi가 기준 시계(REL-03).
        # RPi가 다시 켜지면 항상 꺼짐. 디스크에 저장하지 않는다.
        self.call_allow_s = call_allow_s
        self._call_until: float | None = None  # monotonic. None = 꺼짐
        self._call_listeners = []

    # ---- 감지 ----
    def report_detection(self, kind: str, event_id: str | None, age_ms: int, level=None, cam: str | None = None) -> dict:
        """감지는 공기계 전체에서 하나로 합친다(한 대라도 감지하면 감지, seq 는 RPi 전체). cam 은 둘째 공기계부터."""
        with self.lock:
            now = self.clock()
            d = self.det[kind]
            at = now - max(0, age_ms) / 1000.0
            bumped = d.report(event_id, at, now)
            per = self.cam_det.setdefault(cam, {k: Detection(self.hold_s) for k in KINDS})
            per[kind].report(event_id, at, now)
            if bumped:
                self.recent.appendleft({
                    "kind": kind, "event_id": event_id, "time_ms": int((self.wall() - age_ms / 1000.0) * 1000),
                    "seq": d.seq, "level": level if isinstance(level, (int, float)) else None,
                    **({"cam": cam} if cam else {}),
                })
            self.changed.notify_all()
            return {"bumped": bumped, f"{kind}_seq": d.seq}

    def cam_detecting(self, cam: str | None = None) -> dict:
        """공기계 한 대가 지금 감지 중인지(마지막 감지 뒤 hold_s 동안). cam: None = 첫 공기계"""
        with self.lock:
            now = self.clock()
            per = self.cam_det.get(cam)
            return {k: bool(per and per[k].active(now)) for k in KINDS}

    # ---- 허브 응답 (IFH-01) ----
    def hub_status(self, mark_poll: bool = True) -> dict:
        with self.lock:
            now = self.clock()
            if mark_poll:
                self.hub_last_poll = now
            m, s = self.det["motion"], self.det["sound"]
            return {
                "ok": True,
                "motion": _ACTIVE["motion"][0 if m.active(now) else 1],
                "motion_seq": m.seq,
                "sound": _ACTIVE["sound"][0 if s.active(now) else 1],
                "sound_seq": s.seq,
                "call_enabled": self._call_on(now),
                "call_allow_remaining_s": self._call_remaining(now),
                "camera_ok": self._camera_ok(),
                "tag": self._hub_rev(now),
            }

    # ---- 허브 기다리기(바뀔 때까지 기다렸다 답하기) ----
    def _hub_rev(self, now: float) -> str:
        """바뀜 판단 값의 지문(16자 hex). call_allow_remaining_s 는 매초 바뀌므로 넣지 않는다.
        공기계마다의 연결(rtsp.cams[].online)도 넣는다: 한 대가 이미 끊긴 채 다른 한 대가 끊기면 합친 camera_ok 는
        그대로 false 라 그것만으로는 조회가 깨지지 않는다. 배터리(battery·plugged)는 넣지 않는다"""
        m, s = self.det["motion"], self.det["sound"]
        v = [m.active(now), m.seq, s.active(now), s.seq, self._call_on(now), self._camera_ok(),
             [x.ok() for x in [self.camera, *self.extra_links]]]
        return hashlib.sha256(json.dumps(v).encode()).hexdigest()[:16]

    def _next_change(self, now: float) -> float:
        """시간만으로 지문이 바뀔 수 있는 가장 이른 시각(유지 시간 끝, 통화 허용 끝, 공기계 끊김 판정)"""
        ts = [d.until for d in self.det.values() if d.active(now)]
        if self._call_on(now):
            ts.append(self._call_until)
        ts += [x.next_flip(now) for x in [self.camera, *self.extra_links]]
        return min(ts, default=math.inf)

    def _wake(self):
        with self.lock:
            self.changed.notify_all()

    def hub_wait(self, since: str, wait_s: float, max_waiters: int, ip: str = "") -> str:
        """지문이 since 와 다르면 바로, 같으면 바뀌는 순간 또는 wait_s 가 다 될 때 돌아온다(알림으로 깨움, 반복 확인 없음).
        같은 ip 에서 새 기다림이 오면 옛 것은 바로 돌아온다(드라이버를 다시 켜면 옛 연결이 남을 수 있음).
        반환: changed | timeout | busy(동시 기다림 상한) | superseded(같은 곳의 새 기다림) | stopping(서버 끝나는 중)"""
        with self.lock:
            if self._hub_stop:
                return "stopping"
            now = self.clock()
            if self._hub_rev(now) != since:
                return "changed"
            replacing = ip in self._hub_latest
            if self.hub_waiting >= max_waiters and not replacing:
                return "busy"
            self._hub_seq += 1
            me = self._hub_seq
            self._hub_latest[ip] = me
            if replacing:
                self.changed.notify_all()   # 같은 곳의 옛 기다림을 깨워 돌려보낸다
            self.hub_waiting += 1
            try:
                end = now + wait_s
                while True:
                    if self._hub_stop:
                        return "stopping"
                    if self._hub_latest.get(ip) != me:
                        return "superseded"
                    if self._hub_rev(now) != since:
                        return "changed"
                    if now >= end:
                        return "timeout"
                    self.changed.wait(max(0.01, min(end, self._next_change(now)) - now))
                    now = self.clock()
            finally:
                self.hub_waiting -= 1
                if self._hub_latest.get(ip) == me:
                    del self._hub_latest[ip]

    def hub_stop(self):
        """서버 종료: 기다리는 허브 요청을 모두 바로 돌려보낸다"""
        with self.lock:
            self._hub_stop = True
            self.changed.notify_all()

    def _camera_ok(self) -> bool | None:
        """모든 공기계를 합친 연결 상태: 한 대라도 끊기면 false, 모두 아직 모르면 null, 그 밖에는 true."""
        vals = [self.camera.ok()] + [x.ok() for x in self.extra_links]
        if False in vals:
            return False
        if all(v is None for v in vals):
            return None
        return True

    # ---- 영상통화 허용 (IFH-02, SRV-06) ----
    def on_call_change(self, fn):
        self._call_listeners.append(fn)

    def _call_on(self, now: float) -> bool:
        return self._call_until is not None and now < self._call_until

    def _call_remaining(self, now: float) -> int:
        """남은 허용 시간(정수 초, 올림). 꺼져 있으면 0."""
        return math.ceil(self._call_until - now) if self._call_on(now) else 0

    @property
    def call_enabled(self) -> bool:
        with self.lock:
            return self._call_on(self.clock())

    def call_allow_remaining_s(self) -> int:
        with self.lock:
            return self._call_remaining(self.clock())

    def set_call_enabled(self, enabled: bool) -> bool:
        """허브 스위치(IFH-02). 켜기는 지금부터 call_allow_s 동안(이미 켜져 있으면 새로 시작).
        끄기는 바로. 진행 중인 통화는 끊지 않는다(공기계가 새 통화만 막음)."""
        with self.lock:
            now = self.clock()
            was = self._call_on(now)
            self._call_until = now + self.call_allow_s if enabled else None
            self.changed.notify_all()
        if was != enabled:
            self._notify(enabled)
        return enabled

    def tick(self):
        """허용 시간이 끝났으면 끄고 알린다. App이 1초 안쪽 간격으로 부른다."""
        with self.lock:
            expired = self._call_until is not None and not self._call_on(self.clock())
            if expired:
                self._call_until = None
        if expired:
            self._notify(False)

    def _notify(self, enabled: bool):
        log.info("영상통화 허용 = %s", enabled)
        for fn in self._call_listeners:
            try:
                fn(enabled)
            except Exception:
                log.exception("영상통화 허용 전달 실패")

    # ---- 웹 상태 화면 ----
    def web_status(self, camera: CameraLink | None = None) -> dict:
        """camera: 보여 줄 공기계(없으면 첫 공기계). 감지·허브 값은 전체를 합친 값이다."""
        hub = self.hub_status(mark_poll=False)
        hub.pop("tag", None)
        with self.lock:
            now = self.clock()
            cam = camera or self.camera
            return {
                **hub,
                "camera": {
                    "ok": cam.ok(),
                    "last_seen_s": None if cam.last_seen is None else round(now - cam.last_seen, 1),
                    **cam.info,
                },
                # 허브가 기다리는 중이면 지금 조회 중으로 본다(기다리기는 최대 25초 동안 답이 없다)
                "hub_last_poll_s": 0.0 if self.hub_waiting else
                                   None if self.hub_last_poll is None else round(now - self.hub_last_poll, 1),
                "recent": list(self.recent)[:20],
            }


class CamState:
    """둘째 공기계부터의 상태. 연결(camera)만 따로 두고, 감지·영상통화 허용은 첫 공기계의 State 에 합친다.
    CameraClient·CameraEvents 는 State 대신 이것을 받는다."""

    def __init__(self, main: State, cam_id: str, offline_after_s: float):
        self.main = main
        self.cam_id = cam_id
        self.camera = CameraLink(offline_after_s, main.clock)
        self.camera.on_up = main._wake
        main.extra_links.append(self.camera)

    def report_detection(self, kind: str, event_id: str | None, age_ms: int, level=None) -> dict:
        # 이벤트 id 는 공기계마다 따로 매기므로, 겹치지 않게 공기계 id 를 붙인다
        eid = f"{self.cam_id}:{event_id}" if event_id else None
        return self.main.report_detection(kind, eid, age_ms, level, cam=self.cam_id)

    @property
    def call_enabled(self) -> bool:
        return self.main.call_enabled
