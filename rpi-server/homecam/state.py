"""메모리 상태: 감지(SRV-04), 영상통화 허용(SRV-06, 켠 뒤 일정 시간만), 공기계 연결(SRV-07).

/hub/status 는 여기 값만 읽는다. 디스크를 읽지 않는다(REL-05).
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque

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

    def seen(self):
        self.last_seen = self.clock()

    def update(self, status: dict):
        self.info = {k: status.get(k) for k in CAMERA_INFO_KEYS if k in status} or self.info

    def ok(self) -> bool | None:
        now = self.clock()
        if self.last_seen is None:
            # 막 켜진 뒤 한 주기 동안은 아직 모른다(null). 그 뒤에도 소식이 없으면 false.
            return None if now - self.started < self.offline_after_s else False
        return now - self.last_seen <= self.offline_after_s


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
)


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
        self.camera = CameraLink(offline_after_s, clock)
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
            }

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
                "hub_last_poll_s": None if self.hub_last_poll is None else round(now - self.hub_last_poll, 1),
                "recent": list(self.recent)[:20],
            }


class CamState:
    """둘째 공기계부터의 상태. 연결(camera)만 따로 두고, 감지·영상통화 허용은 첫 공기계의 State 에 합친다.
    CameraClient·CameraEvents 는 State 대신 이것을 받는다."""

    def __init__(self, main: State, cam_id: str, offline_after_s: float):
        self.main = main
        self.cam_id = cam_id
        self.camera = CameraLink(offline_after_s, main.clock)
        main.extra_links.append(self.camera)

    def report_detection(self, kind: str, event_id: str | None, age_ms: int, level=None) -> dict:
        # 이벤트 id 는 공기계마다 따로 매기므로, 겹치지 않게 공기계 id 를 붙인다
        eid = f"{self.cam_id}:{event_id}" if event_id else None
        return self.main.report_detection(kind, eid, age_ms, level, cam=self.cam_id)

    @property
    def call_enabled(self) -> bool:
        return self.main.call_enabled
