"""공기계 시뮬레이터. 합의 IFC(`android-app/IFC.md`)대로 공기계 흉내를 낸다.

공기계는 HTTP 서버만 한다. RPi가 클라이언트로 붙는다.
- GET  /events/stream            SSE: detect, status(10초), heartbeat(5초)
- GET  /live?q=lq|hq             실시간 fMP4(H.264 + AAC). ffmpeg 필요
- GET  /recordings?q=lq|hq&from&to
- GET  /recordings/{id}.mp4      Range 지원. ffmpeg 가 있으면 요청 때 만들어 캐시
- GET  /status, GET/PUT /config, GET/PUT /call-enable, POST /call/offer, POST /call/hangup
- PUT  /update/offer, PUT /update/apk   앱 업데이트(OTA). 앱(UpdateState)과 같은 규칙
- POST /sim/update-approve          시뮬레이터 전용: 사람이 공기계에서 "업데이트"를 누른 흉내
- GET  /lenses                      렌즈 목록. 설정 lens_id·zoom, 상태 lens_id·zoom·lens_missing
- POST /sim/lens-remove {"id"}      시뮬레이터 전용: 렌즈 하나를 쓸 수 없게 됨(lens_missing 흉내)
- POST /sim/breath 의 move_cause: MOVING 까닭(moved·common·…, null 이면 보내지 않음)
- POST /sim/tune-old {"old": bool, "no_spec": bool}  시뮬레이터 전용: breath_tune 을 모르는 앱, spec 이 없는 앱 흉내
- POST /sim/tune-presets {"big_breath": {...}, ...}  시뮬레이터 전용: 빠른 선택 값
- POST /sim/breath 의 moved_ago: false 면 moved_ago_ms 를 보내지 않음(옛 앱)
- POST /sim/orientation {"rotation", "state"?, "source"?} 시뮬레이터 전용: 공기계 자세 흉내
  (status upright_rotation(null 가능), orientation_state, orientation_source)
- 초점(IFC-07): 설정 focus_mode(auto/point/far)·focus_x·focus_y, 렌즈 focus_modes·af_regions·manual_focus,
  상태 focus_mode·focus_x·focus_y·focus_modes·focus_state·focus_distance_dpt. 초점만 바꾸면 촬영을 다시 시작하지 않음
- 노이즈 제거(IFC-07): 설정 noise_mode(auto/off/high), 상태 noise_mode(실제 값)·noise_modes(지금 렌즈가 지원하는 값).
  전면 렌즈는 high 를 지원하지 않는 흉내. 앱처럼 지원하지 않는 값도 저장하고 실제로는 auto 로 동작한다(400 없음).
  /lenses 에는 noise_modes 를 싣지 않는다(상태에만). 상태 capture_diag(noise_reduction·exposure_ms·iso)
- 야간 모드(IFC-07): 설정 night_mode(off/on/auto)·night_on_lux·night_off_lux·night_hold_s,
  상태 night_active·night_lux·night_reason·night_fps_range·night_source·night_sensor_lux.
  켜지면 실제 프레임만 낮아진다(상태 fps 는 설정 값 그대로).
  새 앱(기본): 카메라가 잰 밝기(추정)로 판단한다. night_source "camera", night_lux = 카메라 추정값(모르면 null),
  night_sensor_lux = 조도 센서 참고값(센서가 있고 화면이 켜져 있을 때만, 아니면 null)
  조도 소스(IFC-07 night_source, 0.3.27~): 설정 camera(기본)/sensor, 잘못된 값은 400 bad_night_source.
  상태 night_source(지금 쓰는 소스)·night_lux(그 소스의 값)·night_camera_lux(카메라 추정값)·night_sensor_lux(조도 센서 값,
  화면이 꺼지면 null). 센서를 골랐는데 값이 없으면 지금 상태를 유지한다
- POST /sim/lux {"lux": 숫자|null, "sensor"?: bool, "screen"?: bool, "app"?: "old"|"v026"|"new", "settle"?: bool}
  시뮬레이터 전용: lux 는 카메라 추정값(조도 센서 값은 그 0.6배로 흉내). sensor false 면 조도 센서 없음,
  screen false 면 공기계 화면 꺼짐(센서 값 null). app "old" 면 옛 앱(0.3.23~0.3.24: night_source 없음,
  조도 센서로 판단, 센서 없으면 no_sensor), "v026" 이면 0.3.26 앱(카메라로만 판단, 설정 night_source·상태 night_camera_lux 없음).
  settle true 면 유지 시간을 기다리지 않고 바로 켜고 끈다
- POST /sim/detect {"kind": "motion"|"sound"} 시뮬레이터 전용: 표준 입력 m·s 와 같은 감지(고화질 이벤트 녹화 시작, status 바로 보냄)
- POST /sim/lenses-ready {"ready"}  시뮬레이터 전용: 첫 시작 렌즈 시험 중 흉내(false면 렌즈 503 lenses_not_ready)
- POST /sim/auto-start {"case": "ok"|"blocked"|null, "crash": bool} 시뮬레이터 전용: 자동 시작 기록·비정상 종료 흉내
- POST /sim/reject {"status": 403|429|null, "error"} 시뮬레이터 전용: 공기계가 RPi 를 거절하는 흉내
  (허용 IP 밖 403 ip_not_allowed, 실패 누적 429 too_many_failures). null 이면 풀림
- POST /sim/breath {"state"?: "MEASURING"|"MOVING"|"NO_SIGNAL"|"WARMUP"|null, "bpm"?: 숫자, "pause"?: bool, "reason"?: 문자열|null,
  "dp"?: 1|2(호흡수 자릿수. 2 = 새 앱(bpm_dp 2를 보냄), 1 = 옛 앱(bpm_dp 없이 첫째 자리)), "wobble"?: bool(호흡수를 조금씩 흔듦)}
  (WARMUP·collecting 이면 warmup_left_s 를 보냄. "warmup_s"?: 숫자 로 준비 시간을 바꾸고 처음부터)
  시뮬레이터 전용: 호흡수 추정 흉내. 설정 breath_enabled 가 켜져 있으면 SSE "breath" 를 1초마다 보낸다
  (켠 뒤 BREATH_WARMUP_S 동안 WARMUP, 그 뒤 MEASURING). state 로 상태를 고정(null 이면 풀림), pause 면 보내지 않음(끊김 흉내)
- 요청마다 SSE "access" 이벤트(ts_ms, ip, method, path(쿼리 없음), status, result)를 보낸다(IFC, SECR-02)
- 점 움직임 기록(BRR-06, 계약 2027-01-01): POST /breath/rec/start {"max_s"?} · stop · mark {"kind", "n"?},
  GET /breath/rec/status, GET /breath/rec/file(Content-Length·X-Rec-Id, 저절로 지우지 않음), DELETE /breath/rec?id=
  (기록 없으면 404 none, id 가 다르면 409 other_id). stop_reason 은 stop·max·full·error(IFC-13), 상태에 grid_* 도 있음. 세기 규칙: count_start 는 기록 중에만, 끝·횟수·취소는 멈춘 직후에도. 어기면 409 no_count, 틀린 본문 400 bad_mark. 내용은 합성 바이트(HCBR 머리 + 정해진 무늬)
- POST /sim/breath-rec {"bytes"?, "chunk_delay_s"?, "no_length"?, "claim_bytes"?, "short_by"?, "expire_s"?, "reset"?, "fail"?}
  시뮬레이터 전용: 기록 크기(기록 중 이 크기까지 늘어남)·보내는 속도·틀린 응답 흉내. 기록 상태는 GET /sim/breath-rec
- 얼굴 잡힘 세기(BRE-08 1단계, 관리자 시험): 설정 face_count_enabled, GET /status 에만 face_count(SSE 에는 없음),
  camera_caps 의 face_modes·face_max, POST /face-count/reset(0 으로, 꺼져 있어도 받음)
- POST /sim/face-count {"state"?, "old"?, "grow"?}  시뮬레이터 전용: 상태(unsupported/failed/not_applied 등),
  옛 앱(face_count 키 없음, reset 404), grow 만큼 센 값을 한 번에 늘림
- 모든 요청에 X-Cam-Token

표준 입력 명령: m = 움직임 감지, s = 소리 감지, q = 끝
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import queue
import random
import secrets
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 앱 버전은 저장소 루트 VERSION(IFC-05 app_version). 빌드 일자는 시뮬레이터를 띄운 날(한국 시각)
try:
    SIM_VERSION = (Path(__file__).resolve().parents[2] / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    SIM_VERSION = "0.0.0"
SIM_BUILD_DATE = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 3600))

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SEG_MS = 60_000
MIN = 60_000
# IFC-07: 필드 → (기본값, 최소, 최대). bool·str 은 범위 없음
CONFIG_FIELDS = {
    "hq_width": (1920, 320, 3840), "hq_height": (1080, 240, 2160), "hq_bitrate": (4_000_000, 200_000, 20_000_000),
    "lq_width": (720, 320, 1920), "lq_height": (480, 240, 1080), "lq_bitrate": (500_000, 100_000, 4_000_000),
    "fps": (30, 10, 30), "lq_segment_s": (60, 10, 600), "pre_buffer_s": (5, 0, 15), "post_roll_s": (10, 2, 120),
    "max_event_s": (600, 30, 3600), "total_quota_gb": (64, 1, 1000), "lq_quota_gb": (38, 0.5, 1000),
    "lq_retention_days": (7, 1, 365), "min_free_gb": (2, 0.5, 100),
    "motion_enabled": (True, None, None), "motion_sensitivity": (50, 0, 100), "motion_zones": ("1" * 48, None, None),
    "sound_enabled": (True, None, None), "sound_threshold_dbfs": (-35, -90, 0), "sound_min_ms": (500, 100, 10000),
    "thermal_guard": (True, None, None),
    "lens_id": ("", None, None), "zoom": (1.0, 0.5, 10.0),
    # 초점(IFC-07, CAP-08): auto/point/far, 지점은 저화질 프레임의 회전 적용 전 기준 0~1
    "focus_mode": ("auto", None, None), "focus_x": (0.5, 0.0, 1.0), "focus_y": (0.5, 0.0, 1.0),
    "focus_af": ("once", None, None),   # 지점 초점 AF 방식 once/video/picture(진단용)
    # 소리 녹음(IFC-07, CAP-09): 끄면 녹화 파일과 실시간 fMP4 의 소리를 무음으로 만든다. 오디오 트랙은 그대로
    "record_audio": (True, None, None),
    "call_accept": (True, None, None),   # 통화 받기(카메라별). false 면 영상통화를 받지 않음
    "noise_mode": ("auto", None, None),  # 노이즈 제거 auto(기본)/off/high
    # 야간 모드: off(기본)/on/auto. auto 면 night_on_lux 이하가 night_hold_s 동안 이어지면 켜고,
    # night_off_lux 이상이 이어지면 끈다. off_lux 는 on_lux 보다 커야 한다(아니면 night_lux_order)
    "night_mode": ("off", None, None), "night_on_lux": (5, 0, 1000), "night_off_lux": (15, 0, 2000),
    "night_hold_s": (30, 5, 600),
    "night_source": ("camera", None, None),   # 조도 소스 camera(기본)/sensor
    # 호흡수 추정(참고용): 기본 꺼짐. 영역은 분석 영상(640x480, 회전·반전 전) 기준 [x,y,w,h] 0~1, null 이면 화면 전체
    "breath_enabled": (False, None, None), "breath_roi": (None, None, None),
    # 분석 출력 키우기(관리자 시험판, 기본 끔). 켬 + 호흡 켬 + 영역 있음이면 active(가짜 값)
    "breath_hires": (False, None, None),
    # 호흡 측정 시험 설정(관리자): null 또는 바꾼 값만 담은 객체(BREATH_TUNE). 호흡 메시지에 tuned 참·거짓
    "breath_tune": (None, None, None),
    # 얼굴 잡힘 세기(BRE-08 1단계, 관리자 시험 도구, 기본 끔). 켜면 GET /status 의 face_count 가 늘어난다
    "face_count_enabled": (False, None, None),
}
# breath_tune 의 키·종류·기본값·범위(앱 담당 계약 2027-01-01). 앱은 GET /config 의 breath_tune_spec(읽기 전용)으로 알려 준다
BREATH_TUNE = {
    "points": ("int", 300, 100, 600), "move_px": ("float", 1.5, 1.0, 4.0), "move_share": ("float", 0.03, 0.01, 0.15),
    "window_min_s": ("float", 15.0, 10.0, 20.0), "window_max_s": ("float", 20.0, 12.0, 40.0),
    "min_amp_px": ("float", 0.03, 0.01, 0.10), "min_ratio": ("float", 0.6, 0.4, 0.8), "min_autocorr": ("float", 0.5, 0.3, 0.7),
    "ref_min_share": ("float", 0.5, 0.3, 0.7), "calm_s": ("float", 2.0, 0.5, 5.0), "confirm": ("int", 3, 1, 5),
    "bpm_min": ("int", 12, 10, 30), "bpm_max": ("int", 90, 40, 150),
    "join": ("bool", False, None, None),   # 앱 기본은 미정. 흉내는 거짓
    "settle": ("bool", False, None, None),   # 움직인 뒤 이불이 가라앉을 때까지 살피기(spec version 3)
}
# 빠른 선택(앱이 정함, spec version 3). 빈 객체인 작은 숨은 웹 버튼이 "값 준비 중". POST /sim/tune-presets 로 바꿀 수 있다
SIM_TUNE_PRESETS_DEFAULT = {"big_breath": {"move_px": 3.0}, "small_breath": {}}
SIM_TUNE_PRESETS: dict = {k: dict(v) for k, v in SIM_TUNE_PRESETS_DEFAULT.items()}
SIM_TUNE_OLD = False   # True: breath_tune 을 모르는 앱(설정에 키 없음, 보내면 unknown_field)
SIM_FACE_OLD = False   # True: 얼굴 세기를 모르는 앱(face_count·face_modes 없음, /face-count/reset 404)
SIM_TUNE_NO_SPEC = False   # True: breath_tune 은 알지만 spec 을 주지 않는 앱(웹은 앱 업데이트 안내)


def tune_spec() -> dict:
    """GET /config 의 breath_tune_spec(읽기 전용)."""
    keys = {}
    for k, (kind, d, lo, hi) in BREATH_TUNE.items():
        keys[k] = {"type": kind, "default": d} if kind == "bool" else {"type": kind, "default": d, "min": lo, "max": hi}
    return {"version": 3, "keys": keys,
            "rules": ["window_min_s <= window_max_s", "bpm_min < bpm_max", "window_min_s * bpm_min / 60 >= 2"],
            "presets": {k: dict(v) for k, v in SIM_TUNE_PRESETS.items()}}


def tune_merged(v) -> dict:
    """기본값에 바꾼 값을 덮은 실제 값."""
    out = {k: d for k, (_, d, _, _) in BREATH_TUNE.items()}
    out.update(v or {})
    return out


def tune_changed(v) -> bool:
    """기본값과 다른 값이 하나라도 있는지(SSE breath 의 tuned)."""
    return any(x != BREATH_TUNE[k][1] for k, x in (v or {}).items() if k in BREATH_TUNE)


def tune_error(v) -> str | None:
    """breath_tune 검사(앱 흉내). 오류 코드 또는 None."""
    if v is None:
        return None
    if not isinstance(v, dict):
        return "bad_tune:breath_tune"
    for k, x in v.items():
        if k not in BREATH_TUNE:
            return f"bad_tune:{k}"
        kind, _, lo, hi = BREATH_TUNE[k]
        if kind == "bool":
            if not isinstance(x, bool):
                return f"bad_tune:{k}"
            continue
        if isinstance(x, bool) or not isinstance(x, (int, float)) or x != x:
            return f"bad_tune:{k}"
        if kind == "int" and x != int(x):
            return f"bad_tune:{k}"
        if not lo <= x <= hi:
            return f"bad_tune:{k}"
    m = tune_merged(v)   # 순서 규칙은 기본값과 합친 실제 값으로 본다
    if m["window_min_s"] > m["window_max_s"]:
        return "tune_order:window"
    if m["bpm_min"] >= m["bpm_max"]:
        return "tune_order:bpm"
    if m["window_min_s"] * m["bpm_min"] / 60 < 2:
        return "tune_order:cycles"   # 모으는 시간에 숨이 두 번도 들어가지 않음
    return None
BREATH_WARMUP_S = 5.0   # 실제 앱은 최소 15초. 시험이 빨리 끝나게 짧게
BREATH_STATES = ("WARMUP", "MEASURING", "MOVING", "NO_SIGNAL")
NIGHT_MODES = ("off", "on", "auto")
NIGHT_SOURCES = ("camera", "sensor")
NIGHT_MIN_FPS = 10   # 야간이면 프레임을 이만큼까지 낮춘다(가변)
NOISE_MODES = ("auto", "off", "high")
FOCUS_AF = ("once", "video", "picture")
FOCUS_MODES = ("auto", "point", "far")
# 렌즈 목록(GET /lenses). 실제 공기계는 기종마다 다르다. POST /sim/lens-remove 로 하나를 없앨 수 있다
SIM_LENSES = [
    {"id": "cam-0", "facing": "back", "kind": "wide", "default": True, "optical_x": 1.0, "zoom_min": 1.0, "zoom_max": 8.0},
    {"id": "cam-2", "facing": "back", "kind": "ultrawide", "default": False, "optical_x": 0.6, "zoom_min": 1.0, "zoom_max": 2.0},
    {"id": "cam-3", "facing": "back", "kind": "tele", "default": False, "optical_x": 3.0, "zoom_min": 1.0, "zoom_max": 3.0},
    {"id": "cam-1", "facing": "front", "kind": "wide", "default": False, "optical_x": 1.0, "zoom_min": 1.0, "zoom_max": 4.0},
]
# 렌즈별 지원 크기(IFC-07 hq_sizes·lq_sizes, 큰 것부터). 실제 공기계는 렌즈 시험으로 정한다
_F = [15, 20, 24, 30]   # 실제 공기계(후면) 실측과 같게
_HQ = [{"w": 3840, "h": 2160, "fps": [30]}, {"w": 1920, "h": 1080, "fps": _F}, {"w": 1280, "h": 720, "fps": _F}]
_LQ = [{"w": w, "h": h, "fps": _F} for w, h in ((1280, 720), (720, 480), (640, 480), (640, 360), (320, 240))]
for _l in SIM_LENSES:
    _l["hq_sizes"] = _HQ if _l["id"] == "cam-0" else _HQ[1:]
    _l["lq_sizes"] = _LQ
    # 초점: 광각·망원(후면)은 셋 다, 초광각·전면은 고정 초점이라 auto 만(실제 기종에서 흔한 경우)
    _af = _l["kind"] in ("wide", "tele") and _l["facing"] == "back"
    _l["focus_modes"] = list(FOCUS_MODES) if _af else ["auto"]
    _l["af_regions"] = 1 if _af else 0
    _l["manual_focus"] = _af


# 렌즈별 노이즈 제거 지원 값(상태 noise_modes 에만 싣는다. /lenses 에는 없음)
NOISE_BY_LENS = {l["id"]: list(NOISE_MODES) if l["facing"] == "back" else ["auto", "off"] for l in SIM_LENSES}


def sim_lens(lens_id: str) -> dict | None:
    """설정 lens_id("" 이면 기본)로 실제 쓰는 렌즈."""
    if lens_id:
        hit = next((l for l in SIM_LENSES if l["id"] == lens_id), None)
        if hit:
            return hit
    return next((l for l in SIM_LENSES if l.get("default")), SIM_LENSES[0] if SIM_LENSES else None)


def applied_size(lens: dict | None, key: str, w: int, h: int) -> tuple[int, int]:
    """설정 크기를 렌즈가 지원하지 않으면 가까운(넓이가 같거나 작은 것 중 가장 큰) 크기로 바꿔 쓴다(실제 앱 흉내)."""
    sizes = (lens or {}).get(key) or []
    if not sizes or any(x["w"] == w and x["h"] == h for x in sizes):
        return w, h
    under = [x for x in sizes if x["w"] * x["h"] <= w * h]
    x = max(under, key=lambda x: x["w"] * x["h"]) if under else min(sizes, key=lambda x: x["w"] * x["h"])
    return x["w"], x["h"]


BATTERY = [80, True]
# 카메라 능력(IFC-05 camera_caps). OLD_APP 이면 키를 보내지 않는다(옛 앱), None 이면 null(카메라 꺼짐·조회 전)
OLD_APP = object()
CAMERA_CAPS = {"hardware_level": "level_3", "max_proc_streams": 3, "analysis_size": [640, 480], "three_streams": True,
               "yuv_4_3": [{"size": [1280, 960], "min_frame_ms": 33.3, "fps30": True, "four_streams": True},
                           {"size": [1920, 1440], "min_frame_ms": 33.3, "fps30": True, "four_streams": False}],
               "query_ms": 40, "error": None, "face_modes": ["off", "simple", "full"], "face_max": 5}   # 배터리 잔량·전원 연결(/sim/battery 로 바꿈)
UPRIGHT = 0   # 공기계 자세 흉내(IFC-05 upright_rotation). POST /sim/orientation {"rotation": 0|90|180|270|null}
ORIENT_STATE = "ok"        # ok/flat/waiting/no_sensor. state 를 안 주면 rotation 이 null 일 때 flat
ORIENT_SOURCE = "sensor"   # sensor/saved/null
START_REASON = "manual"    # boot/update/restart/manual. HOMECAM_SIM_START_REASON 으로 바꾸고, 빈 값이면 옛 앱처럼 필드를 뺀다
START_REASON = os.environ.get("HOMECAM_SIM_START_REASON", START_REASON) or None
AUTO_START = None   # IFC-05 last_auto_start 흉내. POST /sim/auto-start
CRASH = None        # IFC-05 last_crash 흉내
REJECT = None   # (상태, 오류 코드): 공기계가 RPi 를 거절하는 흉내. POST /sim/reject
SIM_LUX = 120.0       # 조도 센서 흉내(lux). POST /sim/lux
SIM_LUX_SENSOR = True # False: 조도 센서 없음
SIM_SCREEN_ON = True  # False: 공기계 화면 꺼짐(조도 센서 새 값 없음)
SIM_NIGHT_OLD = False # True: 옛 앱(조도 센서로 판단, night_source 없음)
SIM_NIGHT_V026 = False  # True: 0.3.26 앱(카메라로만 판단, 설정 night_source 없음)
LENSES_READY = True   # False: 첫 시작 렌즈 시험 중(GET /lenses, lens_id PUT 은 503 lenses_not_ready). POST /sim/lenses-ready
ZOOM_CLAMP = False   # True: 범위 밖 zoom 을 거절하지 않고 범위로 잘라 받는다(지금 앱은 400. RPi 영역 옮기기 시험용)


def config_error(body: dict) -> str | None:
    """모르는 필드나 범위 밖 값이면 오류 코드(IFC-07)."""
    for k, v in body.items():
        if k == "version":
            continue
        if k == "breath_tune_spec" and not SIM_TUNE_OLD and not SIM_TUNE_NO_SPEC:
            return f"bad_tune:{k}"   # 읽기 전용
        if k not in CONFIG_FIELDS:
            return f"unknown_field:{k}"
        default, lo, hi = CONFIG_FIELDS[k]
        if isinstance(default, bool):
            if not isinstance(v, bool):
                return f"not_boolean:{k}"   # 앱과 같은 오류 코드
        elif k == "lens_id":
            if v != "" and not any(l["id"] == v for l in SIM_LENSES):
                return "lens_unknown"
        elif k == "focus_mode":
            if v not in FOCUS_MODES:
                return "bad_focus_mode"
        elif k == "noise_mode":
            if not isinstance(v, str):
                return "not_string:noise_mode"
            if v not in NOISE_MODES:
                return "bad_noise_mode"
        elif k == "night_mode":
            if not isinstance(v, str):
                return "not_string:night_mode"
            if v not in NIGHT_MODES:
                return "bad_night_mode"
        elif k == "night_source":
            if SIM_NIGHT_OLD or SIM_NIGHT_V026:
                return f"unknown_field:{k}"   # 이 설정을 모르는 앱
            if not isinstance(v, str):
                return "not_string:night_source"
            if v not in NIGHT_SOURCES:
                return "bad_night_source"
        elif k == "night_hold_s":   # 앱(CamConfig.int)처럼: 정수가 아니면 not_integer(30.0 은 정수로 봄), 범위 밖은 out_of_range
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v != int(v):
                return "not_integer:night_hold_s"
            if not lo <= v <= hi:
                return "out_of_range:night_hold_s"
        elif k in ("night_on_lux", "night_off_lux"):   # 앱(CamConfig.dbl)처럼: 숫자가 아니면 not_number
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return f"not_number:{k}"
            if not lo <= v <= hi:
                return f"out_of_range:{k}"
        elif k == "breath_roi":
            if v is not None and not (isinstance(v, list) and len(v) == 4
                                      and all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1 for x in v)
                                      and v[2] >= 0.05 and v[3] >= 0.05 and v[0] + v[2] <= 1 and v[1] + v[3] <= 1):
                return "bad_roi:breath_roi"   # 앱(IFC-07)과 같은 코드
        elif k == "breath_tune":
            if SIM_TUNE_OLD:
                return f"unknown_field:{k}"
            err = tune_error(v)
            if err:
                return err
        elif k == "focus_af":
            if v not in FOCUS_AF:
                return "bad_focus_af"
        elif isinstance(default, str):
            if not (isinstance(v, str) and re.fullmatch(r"[01]{48}", v)):
                return f"out_of_range:{k}"
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            return f"out_of_range:{k}"
    return None


FAKE_ANSWER = "v=0\r\no=sim 0 0 IN IP4 0.0.0.0\r\ns=sim-answer\r\nt=0 0\r\n"  # 미디어 없는 가짜 answer


def now_ms() -> int:
    return int(time.time() * 1000)


def find_ffmpeg() -> str | None:
    env = os.environ.get("HOMECAM_FFMPEG")
    if env and Path(env).exists():
        return env
    for p in sorted((ROOT / ".tools").glob("**/ffmpeg*")):
        if p.is_file() and p.stem == "ffmpeg":
            return str(p)
    return shutil.which("ffmpeg")


CLOCK_FONTS = ("C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")


def clock_filter() -> str | None:
    """실시간 영상 왼쪽 위에 이 PC 시각(시:분:초.밀리초)을 찍는다. 지연 측정용(RT-31).
    -re 로 실시간 속도로 만들므로 pts + 시작 시각 = 벽시계에 가깝다. 글꼴이 없으면 찍지 않는다."""
    font = next((f for f in CLOCK_FONTS if Path(f).exists()), None)
    if not font:
        return None
    now = time.time()
    t = time.localtime(now)
    start = t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec + (now % 1)
    font = font.replace(":", "\\:")
    return (f"drawtext=fontfile='{font}':text='%{{pts\\:hms\\:{start:.3f}}}'"
            ":fontsize=h/14:fontcolor=white:box=1:boxcolor=black@0.6:x=w/40:y=h/40")


class FakeBreathRec:
    """점 움직임 기록 흉내(BRR-05·06). 메모리에만 둔다. 파일 내용은 합성 바이트."""
    KINDS = ("count_start", "count_end", "count_cancel", "count")

    def __init__(self):
        self.lock = threading.Lock()
        self.sim = {"bytes": 64 * 1024, "chunk_delay_s": 0.0, "no_length": False, "claim_bytes": None,
                    "short_by": 0, "expire_s": 1800}
        self.log = {"starts": 0, "deletes": [], "served": [], "marks": []}   # 시험이 본다(served: 끝까지 보냈는지)
        self.reset()

    def reset(self):
        self.state, self.id, self.t0, self.max_s, self.stopped, self.stop_reason = "idle", None, 0.0, 0, None, None
        self.marks: list = []
        self.segs: list = []   # 세기 구간 {open, cancel, n}
        self.config_changed = False

    def _tick(self):
        now = time.monotonic()
        if self.state == "recording" and now - self.t0 >= self.max_s:
            self.state, self.stopped, self.stop_reason = "ready", now, "max"
        if self.state == "ready" and now - self.stopped >= self.sim["expire_s"]:
            self.reset()

    def size(self) -> int:
        if self.state == "recording":
            return min(self.sim["bytes"], int(self.sim["bytes"] * (time.monotonic() - self.t0) / max(self.max_s, 1)))
        return self.sim["bytes"] if self.state == "ready" else 0

    def status(self) -> dict:
        with self.lock:
            self._tick()
            now = time.monotonic()
            return {"state": self.state, "id": self.id,
                    "elapsed_s": round((self.stopped or now) - self.t0, 1) if self.id else 0,
                    "max_s": self.max_s, "steps": int(((self.stopped or now) - self.t0) * 10) if self.id else 0,
                    "bytes": self.size(), "stop_reason": self.stop_reason,
                    "expires_in_s": max(0, round(self.sim["expire_s"] - (now - self.stopped))) if self.state == "ready" else None,
                    "config_changed": self.config_changed,
                    # 면 평균 움직임(IFC-13): 적은 묶음 수·건너뛴 묶음 수·비교 간격. 흉내는 0.1초마다 한 묶음
                    "grid_steps": int(((self.stopped or now) - self.t0) * 10) if self.id else 0, "grid_skipped": 0,
                    "grid_lags": [1, 2],
                    "marks": [{"kind": m["kind"], "t_ns": m["t_ns"]} for m in self.marks]}

    def start(self, max_s, breath_on: bool):
        with self.lock:
            self._tick()
            if self.state == "recording":
                return 409, {"ok": False, "error": "busy"}
            if not breath_on:
                return 409, {"ok": False, "error": "breath_off"}
            if max_s is None:
                max_s = 600
            if not isinstance(max_s, int) or isinstance(max_s, bool) or not 60 <= max_s <= 600:
                return 400, {"ok": False, "error": "bad_max_s"}
            self.reset()
            self.state, self.id, self.t0, self.max_s = "recording", secrets.token_hex(8), time.monotonic(), max_s
            self.log["starts"] += 1
            return 200, {"id": self.id, "max_s": max_s}

    def stop(self):
        with self.lock:
            self._tick()
            if self.state == "recording":
                self.state, self.stopped, self.stop_reason = "ready", time.monotonic(), "stop"
        return 200, self.status()

    def mark(self, body):
        kind = body.get("kind") if isinstance(body, dict) else None
        with self.lock:
            self._tick()
            if kind not in self.KINDS:
                return 400, {"ok": False, "error": "bad_mark"}
            n = body.get("n")
            if kind == "count" and (not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 300):
                return 400, {"ok": False, "error": "bad_mark"}
            # count_start 는 기록 중에만. 끝·횟수·취소는 저절로 멈춘 직후(ready)에도 받는다(앱 설계 2027-01-01)
            if self.state != "recording" and (kind == "count_start" or self.state != "ready"):
                return 409, {"ok": False, "error": "not_recording"}
            segs = self.segs
            if kind == "count_start":
                if segs and segs[-1]["open"]:
                    segs[-1].update(open=False, cancel=True)   # 열린 세기가 있으면 취소로 닫고 새로 연다
                segs.append({"open": True, "cancel": False, "n": None})
            elif kind in ("count_end", "count_cancel"):
                if not segs or not segs[-1]["open"]:
                    return 409, {"ok": False, "error": "no_count"}
                segs[-1].update(open=False, cancel=kind == "count_cancel")
            else:
                # 닫힌 구간 가운데 횟수가 없는 마지막 구간. 취소된 구간이면 no_count
                cand = [s for s in segs if not s["open"] and s["n"] is None]
                if not cand or cand[-1]["cancel"]:
                    return 409, {"ok": False, "error": "no_count"}
                cand[-1]["n"] = n
            m = {"kind": kind, "t_ns": time.monotonic_ns(), **({"n": n} if kind == "count" else {})}
            self.marks.append(m)
            self.log["marks"].append(dict(m))
            return 200, {"t_ns": m["t_ns"]}

    def fail(self):
        """기록 쪽 오류로 멈춘 흉내(stop_reason error)."""
        with self.lock:
            self._tick()
            if self.state == "recording":
                self.state, self.stopped, self.stop_reason = "ready", time.monotonic(), "error"

    def delete(self, rid):
        with self.lock:
            self._tick()
            if self.state == "idle":
                return 404, {"ok": False, "error": "none"}   # IFC-13: 기록 없음
            if rid is not None and rid != self.id:
                self.log["deletes"].append((rid, False))
                return 409, {"ok": False, "error": "other_id"}
            self.log["deletes"].append((rid, True))
            self.reset()
            return 200, {"ok": True}

    @staticmethod
    def content(n: int) -> bytes:
        """합성 내용: HCBR 머리 뒤에 0..255 되풀이(시험이 바이트를 견줄 수 있게)."""
        head = b"HCBR\x01\x00"
        body = bytes(range(256)) * (n // 256 + 1)
        return (head + body)[:n]


class FakeFaceCount:
    """얼굴 잡힘 세기 흉내(IFC-05 face_count). 합계 숫자만. 켜져 있는 동안 읽을 때마다 조금씩 늘어난다."""
    EDGES = [0.05, 0.1, 0.2, 0.4]

    def __init__(self):
        self.lock = threading.Lock()
        self.forced = None        # unsupported/failed/not_applied 흉내
        self.ever = False
        self.zero("start")
        self.t = None

    def zero(self, why):
        self.frames = self.face = self.weak = self.multi = 0
        self.day = [0, 0]; self.night = [0, 0]
        self.size = [0, 0, 0, 0, 0]; self.roi = {"in": 0, "out": 0, "none": 0}
        self.longest = self.counted = 0
        self.score = [None, None]
        self.reason = why

    def tick(self, on: bool, night: bool, has_roi: bool, frames: int | None = None):
        now = time.monotonic()
        if not on or self.forced:
            self.t = None
            return
        n = frames if frames is not None else (int((now - self.t) * 30) if self.t else 0)
        self.t = now
        for _ in range(min(n, 100000)):
            self.frames += 1
            half = self.night if night else self.day
            half[0] += 1
            r = random.random()
            if r < 0.3:
                self.face += 1; half[1] += 1
                self.size[random.choice([1, 2, 2, 3])] += 1
                self.roi["none" if not has_roi else ("in" if random.random() < 0.9 else "out")] += 1
                sc = random.randint(50, 100)
                self.score = [sc if self.score[0] is None else min(self.score[0], sc), sc if self.score[1] is None else max(self.score[1], sc)]
                if random.random() < 0.02:
                    self.multi += 1
            elif r < 0.35:
                self.weak += 1
        self.counted += n * 33
        self.longest = max(self.longest, min(self.counted, 4200 + self.frames))

    def status(self, on: bool) -> dict:
        state = self.forced or ("on" if on else ("stopped" if self.ever else "off"))
        return {"state": state, "mode": "simple" if state == "on" else None,
                "frames": self.frames, "face_frames": self.face, "weak_frames": self.weak, "multi_frames": self.multi,
                "day": {"frames": self.day[0], "face_frames": self.day[1]},
                "night": {"frames": self.night[0], "face_frames": self.night[1]},
                "size_edges": list(self.EDGES), "size_frames": list(self.size), "roi": dict(self.roi),
                "longest_run_ms": self.longest, "counted_ms": self.counted,
                "score_min": self.score[0], "score_max": self.score[1], "reset_reason": self.reason,
                "check": {"scene_mode": "disabled", "control_mode": "auto"}}


class FakeCamera:
    frag_ms = 100   # 실시간 조각 길이(실제 공기계 앱과 같게)
    start_delay_ms = 0   # 실시간 연결 뒤 첫 영상까지 기다리는 시간(실제 공기계는 다음 키프레임까지 약 1초)

    def __init__(self, hours: float, cache: Path, ffmpeg: str | None):
        self.lock = threading.Lock()
        self.rec = FakeBreathRec()
        self.face = FakeFaceCount()
        self.cache = cache
        self.ffmpeg = ffmpeg
        self.started = time.time()
        self.call_enabled = False
        self.call_active = False
        # 앱 업데이트(OTA): 앱의 UpdateState 와 같은 단계
        self.app_version = SIM_VERSION
        self.update = {"state": "none", "offer": None, "error": None}
        # IFC-07 설정 필드(IFC.md 표와 같은 기본값)
        self.config = {"version": 1, **{k: v[0] for k, v in CONFIG_FIELDS.items()}}
        now = now_ms()
        self.start_ms = (now - int(hours * 3600_000)) // SEG_MS * SEG_MS
        rnd = random.Random(self.start_ms)
        self.gaps = []   # 녹화가 끊긴 구간(재부팅 흉내)
        for _ in range(2):
            g = rnd.randrange(self.start_ms, max(self.start_ms + 1, now - 30 * MIN)) // SEG_MS * SEG_MS
            self.gaps.append((g, g + rnd.randint(3, 20) * SEG_MS))
        self.hq: dict[str, dict] = {}
        t = self.start_ms
        while True:   # 과거 이벤트: 평균 25분마다
            t += int(rnd.expovariate(1 / (25 * MIN)))
            if t > now - 2 * MIN:
                break
            if not self.in_gap(t):
                self.add_hq(t, t + rnd.randint(8, 70) * 1000,
                            rnd.choice([["motion"], ["motion"], ["sound"], ["motion", "sound"]]))
        self.current: dict | None = None   # 진행 중 이벤트
        self.subscribers: set[queue.Queue] = set()
        self.seq = {"motion": 0, "sound": 0}
        # 호흡수 추정 흉내: 켠 시각, 고정 상태, 보내기 멈춤, bpm
        self.breath_since: float | None = None
        self.breath_force: str | None = None
        self.breath_pause = False
        self.breath_bpm = 30.0
        self.breath_dp = 2          # 2: 새 앱(bpm_dp 2), 1: 옛 앱(bpm_dp 없음, 첫째 자리)
        self.breath_wobble = False  # True: 호흡수를 몇 분 주기로 ±1.5 흔든다(그래프 눈 확인용, POST /sim/breath wobble)
        self.breath_reason: str | None = None   # NO_SIGNAL·WARMUP 까닭을 고정(예: too_dark, confirming)
        self.breath_move_cause: str | None = "moved"   # MOVING 을 일으킨 까닭(move_cause). None 이면 보내지 않음(옛 앱)
        self.breath_moved_at: float | None = None      # 마지막 영역 안 움직임(moved) 시각. moved_ago_ms 로 보낸다
        self.breath_send_moved_ago = True              # False: moved_ago_ms 를 보내지 않는 옛 앱
        self.media_offset = False   # 켜면 실시간 fMP4 시각을 이 흉내를 켠 뒤 시간으로(실제 앱처럼 연결마다 같은 기준)
        threading.Thread(target=self._breath_loop, name="sim-breath", daemon=True).start()

    # ---- 호흡수 추정 흉내(SSE breath) ----
    def breath_event(self, now: float | None = None) -> dict | None:
        """지금 보낼 breath 이벤트(꺼져 있으면 None). 점은 영역(없으면 가운데) 안 격자, 오르내림은 대부분 세로"""
        if not self.config.get("breath_enabled"):
            return None
        now = time.time() if now is None else now
        if self.breath_since is None:
            self.breath_since = now
        st = self.breath_force or ("WARMUP" if now - self.breath_since < BREATH_WARMUP_S else "MEASURING")
        roi = self.config.get("breath_roi")
        x, y, w, h = roi if roi else (0.35, 0.35, 0.3, 0.3)
        pts = [[round(x + w * (i + 0.5) / 4, 4), round(y + h * (j + 0.5) / 3, 4)] for j in range(3) for i in range(4)]
        ev = {"ts_ms": int(now * 1000), "state": st, "bpm": None, "confidence": 0.0, "reason": None,
              "region": list(roi) if roi else None, "points": pts, "vectors": [], "wave": None, "frame": [640, 480],
              "roi": list(roi) if roi else None,   # roi: 적용 중인 측정 영역(OFF 를 뺀 모든 상태)
              "tuned": tune_changed(self.config.get("breath_tune"))}   # 기본값과 다른 시험 설정이 하나라도 있을 때만
        # watch: 따라가는 점(영역, 없으면 화면 전체의 격자 5×4). MEASURING 에서는 빈 배열. tracks: MEASURING 이 아니면 null
        wx, wy, ww, wh = roi if roi else (0.0, 0.0, 1.0, 1.0)
        ev["watch"] = [] if st == "MEASURING" else [[round(wx + ww * (i + 0.5) / 5, 4), round(wy + wh * (j + 0.5) / 4, 4)]
                                                    for j in range(4) for i in range(5)]
        ev["tracks"] = None
        if st == "MEASURING":
            f = self.breath_bpm / 60.0
            end = int(now * 1000) // 100 * 100
            v = [round(math.sin(2 * math.pi * f * (end - (29 - i) * 100) / 1000), 3) for i in range(30)]
            wave = {"end_ts_ms": end, "dt_ms": 100, "v": v}
            if self.media_offset:   # 실시간 fMP4 와 같은 기준(camsim 은 저화질·고화질 모두 켠 뒤 시간이라 같은 값)
                wave["end_media_us"] = wave["end_media_us_hq"] = int((end / 1000 - self.started) * 1e6)
            vectors = [[round(0.15 * ((i % 4) - 1.5) / 1.5, 3), round(-0.4 - 0.6 * (j / 2), 3)]
                       for j in range(3) for i in range(4)]
            # tracks: 점마다 최근 3초(0.2초 간격 16표본)의 실제 변위(0~1, 확대 안 함, 소수 5자리). 크기는 점마다 다르고(아래 줄일수록 큼)
            # 1번 점은 표본 하나를 놓친 것(null)으로 흉내 낸다. 끝 시각은 wave 와 최대 0.1초 다를 수 있다(앱과 같음)
            tend = int(now * 1000) // 200 * 200
            xy = []
            for k, (vx, vy) in enumerate(vectors):
                amp = 0.002 + 0.001 * (k // 4)
                t = []
                for i in range(16):
                    s = math.sin(2 * math.pi * f * (tend - (15 - i) * 200) / 1000)
                    t += [None, None] if (k == 1 and i == 10) else [round(amp * vx * s, 5), round(amp * vy * s, 5)]
                xy.append(t)
            tracks = {"end_ts_ms": tend, "dt_ms": 200, "idx": list(range(12)), "xy": xy}
            if self.media_offset:
                tracks["end_media_us"] = tracks["end_media_us_hq"] = int((tend / 1000 - self.started) * 1e6)
            bpm = self.breath_bpm + (1.5 * math.sin(now / 90) + 0.3 * math.sin(now / 7) if self.breath_wobble else 0)
            ev.update(bpm=round(bpm, self.breath_dp), confidence=0.8, wave=wave, vectors=vectors, tracks=tracks)
            if self.breath_dp == 2:
                ev["bpm_dp"] = 2
        elif st == "MOVING":
            ev["reason"] = self.breath_reason or "moving"   # settling: 움직인 뒤 이불이 자리 잡기를 기다림(settle 켬)
            if self.breath_move_cause:
                ev["move_cause"] = self.breath_move_cause   # moved(영역 안 움직임)·common(통째 흔들림) 등
            if self.breath_move_cause == "moved":
                self.breath_moved_at = now
        elif st == "NO_SIGNAL":
            ev["reason"] = self.breath_reason or "no_periodic_motion"
        else:   # WARMUP: 측정 구간이 찰 때까지 남은 초(warmup_left_s). reason 을 confirming 으로 고정하면 확인 단계 흉내
            ev["reason"] = self.breath_reason or "collecting"
            if ev["reason"] == "collecting":
                ev["warmup_left_s"] = round(max(0.0, BREATH_WARMUP_S - (now - self.breath_since)), 1)
        if self.breath_send_moved_ago:   # 마지막 영역 안 움직임 뒤 지난 ms(메시지를 만든 때 기준). 없었으면 null
            ev["moved_ago_ms"] = None if self.breath_moved_at is None else max(0, int((now - self.breath_moved_at) * 1000))
        return ev

    def _breath_loop(self):
        was_on = False
        while True:
            time.sleep(1.0)
            on = bool(self.config.get("breath_enabled"))
            if was_on and not on:
                self.breath_since = self.breath_moved_at = None
                if not self.breath_pause:
                    self.publish("breath", {"ts_ms": now_ms(), "state": "OFF"})   # 끈 순간 한 번
            was_on = on
            if on and not self.breath_pause:
                ev = self.breath_event()
                if ev:
                    self.publish("breath", ev)

    def breath_status(self) -> dict:
        # IFC-05: 꺼져 있어도 키는 있고 값은 null·0. 화각 값은 카메라가 켜져 있으면 늘 있음
        # 분석 영상(4:3, 센서 전체)이 저화질(3:2)·고화질(16:9) 영상 안의 어디인지: 둘 다 센서 가운데를 세로로 자름
        on = bool(self.config.get("breath_enabled"))
        st = "OFF"
        if on:
            ev = self.breath_event()
            st = ev["state"] if ev else "OFF"
        return {"breath_enabled": on, "breath_state": st,
                "breath_ms_avg": 6.5 if on else None, "breath_ms_max": 14.0 if on else None,
                "breath_busy_pct": 4.2 if on else None, "breath_frames": 300 if on else 0,
                "breath_skipped": 0, "breath_skipped_total": 0, "breath_stabilization_off": ["video"] if on else [],
                "breath_diag": {"steps": 100, "moving_steps": 100 if st == "MOVING" else 0, "points_avg": 300.0,
                                "tracked_avg": 289.4, "moved_avg": 0.0, "moved_max": 0, "lost_avg": 9.8, "lost_max": 16,
                                "common_px_max": 0.05, "limit": 9, "fps": 30.0, "bucket_frames_avg": 3.0,
                                "luma_avg": 118.4, "luma_min": 96.2,
                                "moving_by": {"moved": 0, "lost": 0, "common": 0, "few_points": 0,
                                              "detector": 5 if st == "MOVING" else 0},
                                # 판정 단계 진단(IFC-05, 앱 다음 판). 값은 문서 예를 본뜬 가짜
                                "step_by": {"collecting": 0, "few_features": 0, "too_dark": 0, "unstable_features": 0,
                                            "moving": 100 if st == "MOVING" else 0},
                                "evals": 0 if st == "MOVING" else 10,
                                "eval_by": {"measuring": 10 if st == "MEASURING" else 0, "confirming": 0,
                                            "irregular": 0 if st == "MEASURING" else 10},
                                "restart_by": {"motion": 3 if st == "MOVING" else 0, "stale": 0, "lost_at_start": 0, "few_points": 0},
                                # 이어 재기(join)·자리 잡힘 보기(settle) 결과별 횟수와 버린 앞부분 최대(IFC-05, 앱 BreathReport 와 같은 키)
                                "join_by": {"joined": 2, "short_pre": 1, "repeat": 0, "long": 1, "common": 0,
                                            "few_points": 0, "tracked": 0, "reference": 0, "offset": 1},
                                "settle_by": {"joined_late": 1, "trimmed": 2, "none": 0},
                                "trimmed_s_max": 3.4,
                                "last_eval": None if st == "MOVING" else {
                                    "reason": "measuring" if st == "MEASURING" else "irregular", "valid_points": 280,
                                    "amp_points": 120, "ratio_points": 30, "amp_max_px": 0.41, "amp_median_px": 0.05,
                                    "group": 18, "group_amp_px": 0.12, "peak_ratio": 0.48, "peak_at_edge": False,
                                    "autocorr": 0.31, "explained": 0.72, "excluded": 0, "recent_share": None,
                                    "back_px": None, "outside_share": None, "ref_avg": 0.93, "still_amp_px": 0.04}} if on else None,
                "breath_view": {"lq": [0, -0.0625, 1, 1.125], "hq": [0, -0.1667, 1, 1.3333]},
                "stream_fov": {"analysis": [0, 0, 1, 1], "lq": [0, 0.0556, 1, 0.8889], "hq": [0, 0.125, 1, 0.75]}}

    def in_gap(self, t: int) -> bool:
        return any(a <= t < b for a, b in self.gaps)

    def add_hq(self, start: int, end: int, triggers: list[str], first_ms: int | None = None) -> dict:
        # IFC(android-app/IFC.md): hq_<시작>_<끝>_<원인 m|s|ms>_<첫 감지>, event_id = ev_<첫 감지 ms>
        # 시작은 사전 버퍼를 포함한 녹화 시작
        first = start if first_ms is None else first_ms
        cause = ("m" if "motion" in triggers else "") + ("s" if "sound" in triggers else "")
        ev = {"id": f"hq_{start}_{end}_{cause}_{first}", "start_ms": start, "end_ms": end,
              "bytes": int((end - start) / 1000 * 4_000_000 / 8), "triggers": list(triggers),
              "event_id": f"ev_{first}"}
        self.hq[ev["id"]] = ev
        return ev

    def lq_list(self, frm: int, to: int) -> list[dict]:
        now = now_ms()
        out = []
        t = max(self.start_ms, frm // SEG_MS * SEG_MS)
        # 쓰는 중인 파일은 넣지 않는다(IFC-03): 끝난 60초 조각만
        while t + SEG_MS <= now and t < to:
            if not self.in_gap(t):
                end = t + SEG_MS
                out.append({"id": f"lq_{t}_{end}", "start_ms": t, "end_ms": end,
                            "bytes": int((end - t) / 1000 * 500_000 / 8)})
            t += SEG_MS
        return out

    def hq_list(self, frm: int, to: int) -> list[dict]:
        with self.lock:
            # 이벤트가 끝난 고화질 파일만(IFC-03)
            return sorted((dict(e) for e in self.hq.values()
                           if e["end_ms"] >= frm and e["start_ms"] <= to),
                          key=lambda e: e["start_ms"])

    def status(self) -> dict:
        lq_used = sum(s["bytes"] for s in self.lq_list(self.start_ms, now_ms()))
        return {"ok": True, "uptime_s": int(time.time() - self.started),
                "battery_temp_c": round(36 + random.random() * 3, 1), "battery_pct": BATTERY[0], "plugged": BATTERY[1],
                "thermal_status": 0, "storage_free_bytes": 120 * 1024**3, "quota_bytes": 64 * 1024**3,
                "lq_used_bytes": lq_used, "hq_used_bytes": sum(e["bytes"] for e in self.hq.values()),
                "lq_oldest_ms": self.start_ms, "hq_recording": self.current is not None, "hq_enabled": True,
                "call_enabled": self.call_enabled, "call_active": self.call_active,
                **self.night_status(),
                "camera_running": True,
                # 카메라 능력(앱 다음 판). query_ms 는 매번 달라지게 둔다(RPi 로그가 되풀이되지 않는지 보려고). CAMERA_CAPS = ... 로 바꿔 시험
                **({"camera_caps": ({**CAMERA_CAPS, "query_ms": random.randint(20, 80)} if isinstance(CAMERA_CAPS, dict) else CAMERA_CAPS)}
                   if CAMERA_CAPS is not OLD_APP else {}),
                "app_version": self.app_version, "build_date": SIM_BUILD_DATE, "device_model": "Sim",
                **({"start_reason": START_REASON, "last_auto_start": AUTO_START, "last_crash": CRASH}
                   if START_REASON else {}),
                "update_state": self.update["state"],
                "update_version": (self.update["offer"] or {}).get("version"),
                "update_error": self.update["error"],
                **self.breath_status(),
                **self.hires_status(),
                **self.lens_status()}

    def hires_status(self) -> dict:
        """IFC-05 breath_hires·analysis_size·motion_noise(가짜 값). motion_noise 숫자는 조금씩 흔들어
        RPi 로그가 상태가 바뀔 때와 약 1분에 한 번만 남는지 볼 수 있게 한다"""
        c = self.config
        if not c.get("breath_hires"):
            st = "off"
        elif c.get("breath_enabled") and c.get("breath_roi"):
            st = "active"
        else:
            st = "standby"
        big = st == "active"
        h = {"state": st, "reason": None, "size": [1440, 1080] if big else None, "scale": 2.25 if big else None,
             "crop": [200, 96, 1040, 888] if big else None, "remembered": [], "analysis_fps": 30.0, "lq_fps": 30.0,
             "scaled_frames": 103 if big else 0, "scale_ms_avg": 2.1 if big else None, "scale_ms_max": 4.0 if big else None,
             "breath_copy_kb": 902.0 if big else 300.0}
        noise = {"source": "scaled" if big else "camera", "frames": 100,
                 "cell_diff_avg": round(0.6 + random.random() * 0.1, 2), "cell_diff_p95": round(1.8 + random.random() * 0.2, 2),
                 "level_avg": 0.0}
        return {"breath_hires": h, "analysis_size": [1440, 1080] if big else [640, 480], "motion_noise": noise}

    def lens_status(self) -> dict:
        want = self.config.get("lens_id", "")
        have = any(l["id"] == want for l in SIM_LENSES) if want else True
        default = next((l["id"] for l in SIM_LENSES if l.get("default")), SIM_LENSES[0]["id"] if SIM_LENSES else "")
        lens = next((l for l in SIM_LENSES if l["id"] == (want if have and want else default)), None)
        cfg = self.config
        hw, hh = applied_size(lens, "hq_sizes", cfg["hq_width"], cfg["hq_height"])
        lw, lh = applied_size(lens, "lq_sizes", cfg["lq_width"], cfg["lq_height"])
        return {"hq_width": hw, "hq_height": hh, "lq_width": lw, "lq_height": lh, "fps": cfg["fps"],
                "upright_rotation": UPRIGHT,
                "orientation_state": ORIENT_STATE, "orientation_source": ORIENT_SOURCE,
                "lens_id": want if have and want else default,
                "zoom": self.config.get("zoom", 1.0) if have else 1.0, "lens_missing": not have,
                **self.focus_status(lens)}

    def night_status(self, settle: bool = False) -> dict:
        """IFC-05 야간 모드. 상태 fps 는 설정 값 그대로, 실제 프레임(lq_fps·hq_fps·night_fps_range)만 낮아진다."""
        cfg, now = self.config, time.monotonic()
        mode = cfg.get("night_mode", "off")
        n = self.__dict__.setdefault("night", {"active": False, "since": None})
        camera = round(SIM_LUX, 1) if SIM_LUX is not None else None
        # 조도 센서 값은 카메라 추정값과 다르게(센서는 화면 쪽을 본다). 옛 앱은 화면이 꺼져도 마지막 값을 낸다고 본다
        sensor = round(SIM_LUX * (1 if SIM_NIGHT_OLD else 0.6), 1) if (
            SIM_LUX is not None and SIM_LUX_SENSOR and (SIM_SCREEN_ON or SIM_NIGHT_OLD)) else None
        src = "sensor" if SIM_NIGHT_OLD else "camera" if SIM_NIGHT_V026 else cfg.get("night_source", "camera")
        judge = sensor if src == "sensor" else camera
        if mode == "off":
            n.update(active=False, since=None)
            reason = "off"
        elif mode == "on":
            n.update(active=True, since=None)
            reason = "manual"
        elif SIM_NIGHT_OLD and not SIM_LUX_SENSOR:
            n.update(active=False, since=None)
            reason = "no_sensor"
        elif src == "sensor" and sensor is None:
            n["since"] = None   # 센서 값이 없으면(화면 꺼짐) 지금 상태를 유지한다
            reason = "auto"
        elif judge is None:
            n.update(active=False, since=None)
            reason = "auto"
        else:
            reason = "auto"
            want = judge <= cfg["night_on_lux"] if not n["active"] else not judge >= cfg["night_off_lux"]
            if want == n["active"]:
                n["since"] = None
            elif settle or (n["since"] is not None and now - n["since"] >= cfg["night_hold_s"]):
                n.update(active=want, since=None)
            elif n["since"] is None:
                n["since"] = now
        fps = float(cfg["fps"])
        lo = float(min(NIGHT_MIN_FPS, fps)) if n["active"] else fps
        real = round(max(lo, min(fps, 12.0)), 1) if n["active"] else fps
        enc = lambda bps: {"kbps": round(bps / 1000), "kbit_per_frame": round(bps / 1000 / real, 1),
                           "key_max_ms": 1100 if n["active"] else 1000}
        out = {"enc_diag": {"lq": enc(cfg["lq_bitrate"]), "hq": enc(cfg["hq_bitrate"])},
               "night_active": n["active"], "night_reason": reason,
               "night_fps_range": [int(lo), int(fps)], "lq_fps": real, "hq_fps": real}
        if SIM_NIGHT_OLD:
            out["night_lux"] = sensor
        elif SIM_NIGHT_V026:
            out.update(night_source="camera", night_lux=camera, night_sensor_lux=sensor)
        else:
            out.update(night_source=src, night_lux=judge, night_camera_lux=camera, night_sensor_lux=sensor)
        return out

    def noise_status(self, lens: dict | None) -> dict:
        """IFC-05 노이즈 제거: 실제로 쓰는 값(렌즈가 지원하지 않으면 auto)과 지금 렌즈가 지원하는 값."""
        modes = NOISE_BY_LENS.get((lens or {}).get("id"), ["auto"])
        mode = self.config.get("noise_mode", "auto")
        mode = mode if mode in modes else "auto"
        nr = {"auto": "fast", "off": "off", "high": "high_quality"}[mode]
        return {"noise_mode": mode, "noise_modes": modes,
                "capture_diag": {"noise_reduction": nr, "exposure_ms": 33.3, "iso": 1600}}

    def focus_status(self, lens: dict | None) -> dict:
        """IFC-05 초점: 실제로 쓰는 방식(렌즈가 지원하지 않으면 auto), 지점, 지원 방식, 상태, 거리(디옵터)."""
        modes = (lens or {}).get("focus_modes") or ["auto"]
        mode = self.config.get("focus_mode", "auto")
        mode = mode if mode in modes else "auto"
        x, y = self.config.get("focus_x", 0.5), self.config.get("focus_y", 0.5)
        dpt = 0.0 if mode == "far" else round(0.5 + 2.5 * y, 2) if mode == "point" else 1.2
        af = self.config.get("focus_af", "once")
        af_mode = ("off" if mode == "far" else "continuous_picture" if mode == "auto"
                   else "auto" if af == "once" else f"continuous_{af}")
        return {"record_audio": self.config.get("record_audio", True), "call_accept": self.config.get("call_accept", True),
                **self.noise_status(lens),
                "focus_mode": mode, "focus_x": x, "focus_y": y, "focus_modes": modes,
                "focus_state": "locked" if mode == "far" else "focused", "focus_distance_dpt": dpt,
                "focus_af": af,
                "focus_diag": {"af_mode": af_mode, "af_region_requested": None, "af_region_result": None,
                               "af_fov": [0, 0, 4000, 3000], "crop_region": [0, 0, 4000, 3000],
                               "zoom_ratio": self.config.get("zoom", 1.0),
                               "af_trigger_ms": getattr(self, "af_trigger_ms", int(self.started * 1000)) if mode == "point" and af == "once" else None}}

    def set_update(self, state: str, error=None):
        self.update["state"], self.update["error"] = state, error
        print(f"[sim] 앱 업데이트 상태 = {state}{f' ({error})' if error else ''}")
        self.publish("status", self.status())

    # ---- SSE ----
    def publish(self, event: str, data: dict):
        msg = f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()
        with self.lock:
            for q in list(self.subscribers):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    self.subscribers.discard(q)

    def detect(self, kind: str):
        """감지 하나. 진행 중 이벤트가 있으면 늘리고 없으면 새로 만든다.
        감지가 이어지는 것처럼 같은 event_id 로 1초 간격 3번 보낸다(제안안: 1초에 한 번까지)."""
        with self.lock:
            now = now_ms()
            post = self.config["post_roll_s"] * 1000
            ev = self.current
            if ev and now <= ev["end_ms"]:
                ev["end_ms"] = now + post
                if kind not in ev["triggers"]:
                    ev["triggers"].append(kind)
            else:
                # 진행 중 이벤트는 목록에 넣지 않는다. 끝나면 id를 정해 목록에 넣는다(IFC-03)
                ev = {"start_ms": now - self.config["pre_buffer_s"] * 1000, "end_ms": now + post,
                      "triggers": [kind], "first_ms": now, "event_id": f"ev_{now}"}
                self.current = ev
        eid = ev["event_id"]

        def run():
            for _ in range(3):
                self.seq[kind] += 1
                self.publish("detect", {"type": kind, "seq": self.seq[kind], "ts_ms": now_ms(),
                                        "level": random.randint(20, 80), "event_id": eid})
                time.sleep(1)
        threading.Thread(target=run, daemon=True).start()
        print(f"[sim] 감지 {kind} event_id={eid}")

    def tick(self):
        """진행 중 이벤트가 끝났는지 본다."""
        with self.lock:
            ev = self.current
            if ev and now_ms() > ev["end_ms"]:
                self.current = None
                done = self.add_hq(ev["start_ms"], ev["end_ms"], ev["triggers"], ev["first_ms"])
                print(f"[sim] 고화질 이벤트 끝: {done['id']}")

    # ---- 녹화 파일 ----
    def media_file(self, media_id: str) -> Path | None:
        m = re.fullmatch(r"(lq|hq)_(\d+)(?:_.*)?", media_id)
        if not m or not self.ffmpeg:
            return None
        kind, start = m.group(1), int(m.group(2))
        if kind == "lq":
            dur = max(1, min(SEG_MS, now_ms() - start) // 1000)
        else:
            ev = self.hq.get(media_id)
            if not ev:
                return None
            dur = max(1, (min(ev["end_ms"], now_ms()) - ev["start_ms"]) // 1000)
        self.cache.mkdir(parents=True, exist_ok=True)
        mute = "" if self.config.get("record_audio", True) else "-mute"   # 파일을 만들 때의 설정
        path = self.cache / f"{media_id}-{dur}{mute}.mp4"
        if path.exists():
            return path
        size, br = ("720x480", "500k") if kind == "lq" else ("1280x720", "2500k")
        tmp = path.with_name(path.stem + ".tmp.mp4")
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
               "-f", "lavfi", "-i", self.audio_src(880 if kind == "hq" else 440),
               "-t", str(dur), "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
               "-b:v", br, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-ac", "1",
               "-movflags", "+faststart", str(tmp)]
        try:
            subprocess.run(cmd, check=True, timeout=180)
            os.replace(tmp, path)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[sim] ffmpeg 실패: {e}", file=sys.stderr)
            return None
        return path

    def audio_src(self, hz: int) -> str:
        """소리 녹음을 끄면 무음(트랙은 유지). 실시간은 송출을 시작할 때의 설정을 쓴다(실제 공기계는 바로 무음으로 바꿈)"""
        if self.config.get("record_audio", True):
            return f"sine=frequency={hz}:sample_rate=48000"
        return "anullsrc=channel_layout=mono:sample_rate=48000"

    def live_cmd(self, q: str) -> list[str]:
        # 크기·비트레이트는 설정 값(기본: 저화질 720x480 0.5Mbps, 고화질 1920x1080 4Mbps = 실제 공기계 기본값)
        c = self.config
        size = f"{c[q + '_width']}x{c[q + '_height']}"
        br = str(c[q + "_bitrate"])
        vf = clock_filter()
        # start_delay_ms 를 주면 실제 공기계처럼 처음부터 실시간 속도로만 보낸다(ffmpeg -re 는 기본으로 처음 0.5초를 몰아 보냄)
        burst = ["-readrate_initial_burst", "0"] if self.start_delay_ms else []
        return [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-re", *burst,
                "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                "-f", "lavfi", "-i", self.audio_src(440),
                *(["-vf", vf] if vf else []),
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-profile:v", "baseline" if q == "lq" else "high", "-bf", "0",
                "-g", "30", "-b:v", br, "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", "-ac", "1",
                "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "-frag_duration", str(self.frag_ms * 1000), "pipe:1"]


class TfdtShift:
    """실시간 fMP4 의 조각 시각(tfdt)에 offset_s 를 더한다(--media-offset). ffmpeg 의 mp4 출력은 시작을 늘 0으로 맞추므로
    (-output_ts_offset 가 tfdt 에 반영되지 않음) 상자를 읽으며 고친다. 크기는 그대로(32비트에 안 들어가면 고치지 않음)"""

    def __init__(self, offset_s: float):
        self.offset_s = offset_s
        self.buf = bytearray()
        self.scale: dict[int, int] = {}   # track_ID → timescale

    @staticmethod
    def _boxes(b, o: int, end: int):
        while o + 8 <= end:
            sz = int.from_bytes(b[o:o + 4], "big")
            if sz < 8 or o + sz > end:
                return
            yield o, sz, bytes(b[o + 4:o + 8])
            o += sz

    def _moov(self, b, o, end):
        for a, sz, t in self._boxes(b, o, end):
            if t == b"trak":
                tid = scale = None
                for a2, sz2, t2 in self._boxes(b, a + 8, a + sz):
                    if t2 == b"tkhd":
                        tid = int.from_bytes(b[a2 + 20:a2 + 24] if b[a2 + 8] == 0 else b[a2 + 28:a2 + 32], "big")
                    elif t2 == b"mdia":
                        for a3, _sz3, t3 in self._boxes(b, a2 + 8, a2 + sz2):
                            if t3 == b"mdhd":
                                k = a3 + (20 if b[a3 + 8] == 0 else 28)
                                scale = int.from_bytes(b[k:k + 4], "big")
                if tid is not None and scale:
                    self.scale[tid] = scale

    def _moof(self, b, o, end):
        for a, sz, t in self._boxes(b, o, end):
            if t != b"traf":
                continue
            tid = None
            for a2, _sz2, t2 in self._boxes(b, a + 8, a + sz):
                if t2 == b"tfhd":
                    tid = int.from_bytes(b[a2 + 12:a2 + 16], "big")
                elif t2 == b"tfdt" and tid in self.scale:
                    add = int(self.offset_s * self.scale[tid])
                    if b[a2 + 8] == 1:
                        v = int.from_bytes(b[a2 + 12:a2 + 20], "big") + add
                        b[a2 + 12:a2 + 20] = v.to_bytes(8, "big")
                    else:
                        v = int.from_bytes(b[a2 + 12:a2 + 16], "big") + add
                        if v < 2**32:
                            b[a2 + 12:a2 + 16] = v.to_bytes(4, "big")

    def feed(self, chunk: bytes) -> bytes:
        self.buf.extend(chunk)
        out, o, b = bytearray(), 0, self.buf
        while o + 8 <= len(b):
            sz = int.from_bytes(b[o:o + 4], "big")
            if sz < 8:   # 모르는 형식: 그대로 흘려보낸다
                out.extend(b[o:]); o = len(b); break
            if o + sz > len(b):
                break
            t = bytes(b[o + 4:o + 8])
            if t == b"moov":
                self._moov(b, o + 8, o + sz)
            elif t == b"moof":
                self._moof(b, o + 8, o + sz)
            out.extend(b[o:o + sz]); o += sz
        del b[:o]
        return bytes(out)


def sim_version_code(v) -> int:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", v or "") if isinstance(v, str) else None
    if not m or int(m.group(2)) >= 100 or int(m.group(3)) >= 100:
        return -1
    return int(m.group(1)) * 10_000 + int(m.group(2)) * 100 + int(m.group(3))


def make_handler(cam: FakeCamera, token: str):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def send_json(self, status, obj):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def access(self, status: int, result: str):
            cam.publish("access", {"ts_ms": int(time.time() * 1000), "ip": self.client_address[0],
                                   "method": self.command, "path": urllib.parse.urlsplit(self.path).path,
                                   "status": status, "result": result})

        def authed(self) -> bool:
            path = urllib.parse.urlsplit(self.path).path
            if REJECT and not path.startswith("/sim/"):
                self.read_json()
                self.send_json(REJECT[0], {"ok": False, "error": REJECT[1]})
                self.access(REJECT[0], REJECT[1])
                return False
            if self.headers.get("X-Cam-Token") != token:
                self.read_json()
                self.send_json(401, {"ok": False, "error": "token"})
                self.access(401, "token_bad")
                return False
            if not path.startswith("/sim/"):
                self.access(200, "ok")
            return True

        def q(self, name, default=None):
            return urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get(name, [default])[0]

        def read_json(self):
            n = int(self.headers.get("Content-Length", "0") or 0)
            try:
                return json.loads(self.rfile.read(n) or b"null")
            except ValueError:
                return None

        def do_GET(self):
            if not self.authed():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path == "/events/stream":
                return self.sse()
            if path == "/live":
                return self.live(self.q("q", "lq"))
            if path == "/recordings":
                frm, to = int(self.q("from") or 0), int(self.q("to") or 0)
                q = self.q("q", "lq")
                return self.send_json(200, {"ok": True, "q": q,
                                            "items": cam.lq_list(frm, to) if q == "lq" else cam.hq_list(frm, to)})
            m = re.fullmatch(r"/recordings/([A-Za-z0-9_.-]+)\.mp4", path)
            if m:
                return self.media(m.group(1))
            if path == "/status":
                st = cam.status()
                if SIM_FACE_OLD:
                    if isinstance(st.get("camera_caps"), dict):
                        st["camera_caps"] = {k: v for k, v in st["camera_caps"].items() if k not in ("face_modes", "face_max")}
                else:
                    with cam.face.lock:   # face_count 는 GET /status 에만(SSE status 에는 싣지 않음, IFC-05)
                        on = cam.config.get("face_count_enabled") is True
                        cam.face.tick(on, bool(st.get("night_active")), bool(cam.config.get("breath_roi")))
                        st["face_count"] = cam.face.status(on)
                return self.send_json(200, st)
            if path == "/config":
                drop = ({"night_source"} if SIM_NIGHT_OLD or SIM_NIGHT_V026 else set()) | ({"breath_tune"} if SIM_TUNE_OLD else set())
                out = {k: v for k, v in cam.config.items() if k not in drop}
                if not SIM_TUNE_OLD and not SIM_TUNE_NO_SPEC:
                    out["breath_tune_spec"] = tune_spec()   # 읽기 전용(설정으로 저장하지 않음)
                return self.send_json(200, out)
            if path == "/lenses" and SIM_LENSES:
                if not LENSES_READY:
                    return self.send_json(503, {"ok": False, "error": "lenses_not_ready"})
                return self.send_json(200, {"lenses": SIM_LENSES})
            if path == "/call-enable":
                return self.send_json(200, {"enabled": cam.call_enabled})
            if path == "/breath/rec/status":
                return self.send_json(200, cam.rec.status())
            if path == "/breath/rec/file":
                return self.rec_file()
            if path == "/sim/breath-rec":
                return self.send_json(200, {**cam.rec.log, "deletes": [list(d) for d in cam.rec.log["deletes"]],
                                            "state": cam.rec.status()["state"]})
            self.send_json(404, {"ok": False, "error": "not_found"})

        def do_HEAD(self):
            self.do_GET()

        def do_PUT(self):
            if not self.authed():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path == "/update/apk":
                return self.update_apk()
            body = self.read_json()
            if path == "/update/offer" and isinstance(body, dict):
                o = body
                code = sim_version_code(o.get("version"))
                if code < 0 or o.get("version_code") != code:
                    return self.send_json(400, {"ok": False, "error": "update_bad_version"})
                if not isinstance(o.get("size"), int) or not 0 < o["size"] <= 100 * 1024 * 1024:
                    return self.send_json(400, {"ok": False, "error": "update_bad_size"})
                if not re.fullmatch(r"[0-9a-f]{64}", str(o.get("sha256", ""))):
                    return self.send_json(400, {"ok": False, "error": "update_bad_sha256"})
                if code <= sim_version_code(cam.app_version):
                    return self.send_json(200, {"state": "up_to_date"})
                if cam.update["offer"] != o or cam.update["state"] == "none":
                    cam.update["offer"] = o
                    cam.set_update("offered")
                return self.send_json(200, {"state": "offered"})
            if path == "/call-enable" and isinstance(body, dict) and isinstance(body.get("enabled"), bool):
                changed = cam.call_enabled != body["enabled"]
                cam.call_enabled = body["enabled"]
                if changed:
                    print(f"[sim] 영상통화 허용 = {cam.call_enabled}")
                return self.send_json(200, {"enabled": cam.call_enabled})
            if path == "/config" and isinstance(body, dict):
                if "version" in body and body["version"] != cam.config["version"]:
                    return self.send_json(409, {"ok": False, "error": "config_version_conflict"})
                err = config_error(body)
                if err:
                    return self.send_json(400, {"ok": False, "error": err})
                on = body.get("night_on_lux", cam.config.get("night_on_lux", 5))
                off = body.get("night_off_lux", cam.config.get("night_off_lux", 15))
                if not off > on:
                    return self.send_json(400, {"ok": False, "error": "night_lux_order"})
                if "lens_id" in body and not LENSES_READY:
                    return self.send_json(503, {"ok": False, "error": "lenses_not_ready"})
                if "lens_id" in body and body["lens_id"] != cam.config.get("lens_id") and "zoom" not in body:
                    body = {**body, "zoom": 1.0}   # 렌즈만 바꾸면 줌은 1.0으로 돌아간다
                want = body.get("lens_id", cam.config.get("lens_id"))
                lens = next((l for l in SIM_LENSES if l["id"] == want), None) if want else                     next((l for l in SIM_LENSES if l.get("default")), None)
                z = body.get("zoom", cam.config.get("zoom", 1.0))
                if lens and not lens["zoom_min"] <= z <= lens["zoom_max"]:
                    if not ZOOM_CLAMP:
                        return self.send_json(400, {"ok": False, "error": "out_of_range:zoom"})
                    body = {**body, "zoom": min(lens["zoom_max"], max(lens["zoom_min"], z))}   # 잘라 받는 앱 흉내(시험용)
                if "focus_mode" in body:
                    if body["focus_mode"] != "auto" and not LENSES_READY:
                        return self.send_json(503, {"ok": False, "error": "lenses_not_ready"})
                    if lens and body["focus_mode"] not in lens["focus_modes"]:
                        return self.send_json(400, {"ok": False, "error": "focus_unsupported"})
                elif "lens_id" in body and lens and cam.config.get("focus_mode") not in lens["focus_modes"]:
                    body = {**body, "focus_mode": "auto"}   # 렌즈만 바꿔 새 렌즈가 지원하지 않으면 auto(좌표는 그대로)
                with cam.face.lock:   # 얼굴 세기: 다시 켜면 0부터, 렌즈·줌·영역이 바뀌면 0부터(reset_reason)
                    old = cam.config
                    if body.get("face_count_enabled") is True and old.get("face_count_enabled") is not True:
                        cam.face.zero("enable"); cam.face.ever = True; cam.face.t = None
                    else:
                        for key, why in (("lens_id", "lens"), ("zoom", "zoom"), ("breath_roi", "roi")):
                            if key in body and body[key] != old.get(key):
                                cam.face.zero(why)
                                break
                for k, v in body.items():
                    if k != "version":
                        cam.config[k] = v
                if "noise_mode" in body:
                    print(f"[sim] 노이즈 제거 = {cam.config['noise_mode']}")
                    cam.publish("status", cam.status())
                if "night_hold_s" in body:
                    cam.config["night_hold_s"] = int(body["night_hold_s"])   # 30.0 → 30(앱도 정수로 저장)
                if any(k.startswith("night_") for k in body):
                    print(f"[sim] 야간 모드 = {cam.config['night_mode']} ({cam.config['night_source']}, 켬 {cam.config['night_on_lux']} lux 이하,"
                          f" 끔 {cam.config['night_off_lux']} lux 이상, {cam.config['night_hold_s']}초 유지)")
                    cam.publish("status", cam.status())
                if any(k.startswith("focus_") for k in body):
                    cam.af_trigger_ms = int(time.time() * 1000)   # 지점을 바꾸면 다시 훑는다(once)
                    print(f"[sim] 초점 = {cam.config['focus_mode']} ({cam.config['focus_x']:.3f}, {cam.config['focus_y']:.3f})")
                    cam.publish("status", cam.status())
                if "record_audio" in body:
                    print(f"[sim] 소리 녹음 = {'켬' if cam.config['record_audio'] else '끔(무음)'}")
                    cam.publish("status", cam.status())
                if body.get("breath_tune") == {}:
                    cam.config["breath_tune"] = None   # 빈 객체는 null(모두 기본)
                if "breath_enabled" in body or "breath_roi" in body or "breath_tune" in body:
                    print(f"[sim] 호흡수 추정 = {'켬' if cam.config['breath_enabled'] else '끔'}, 영역 {cam.config['breath_roi']}"
                          f"{', 시험 설정' if cam.config.get('breath_tune') else ''}")
                    if "breath_roi" in body or "breath_tune" in body:
                        cam.breath_since = None   # 영역을 바꾸면 처음부터(실제 앱 reset)
                    cam.publish("status", cam.status())
                if "call_accept" in body:
                    print(f"[sim] 통화 받기 = {'켬' if cam.config['call_accept'] else '끔'}")
                    cam.publish("status", cam.status())
                if "lens_id" in body or "zoom" in body:
                    print(f"[sim] 렌즈 = {cam.config.get('lens_id') or '기본'}, 줌 {cam.config.get('zoom')}")
                    cam.publish("status", cam.status())
                cam.config["version"] += 1
                print(f"[sim] 설정 저장 (version {cam.config['version']})")
                return self.send_json(200, cam.config)
            self.send_json(400, {"ok": False, "error": "bad_request"})

        def do_POST(self):
            global SIM_FACE_OLD   # 얼굴 세기 흉내(/sim/face-count). 아래에서 읽기 전에 선언
            if not self.authed():
                return
            path = urllib.parse.urlsplit(self.path).path
            body = self.read_json()
            if path == "/call/offer":
                if not cam.call_enabled or not cam.config.get("call_accept", True):
                    return self.send_json(403, {"ok": False, "error": "call_not_enabled"})
                if cam.call_active:
                    return self.send_json(409, {"ok": False, "error": "call_busy"})
                if not isinstance(body, dict):
                    return self.send_json(400, {"ok": False, "error": "bad_json"})
                if not body.get("sdp"):
                    return self.send_json(400, {"ok": False, "error": "sdp_required"})
                if not isinstance(body["sdp"], str) or not body["sdp"].startswith("v=0"):
                    return self.send_json(400, {"ok": False, "error": "bad_sdp"})
                # 시뮬레이터는 미디어를 내지 않는다. 형식만 맞춘 가짜 answer
                cam.call_active = True
                print("[sim] 영상통화 offer 받음(가짜 answer)")
                return self.send_json(200, {"sdp": FAKE_ANSWER})
            if path == "/call/hangup":
                cam.call_active = False
                return self.send_json(200, {"ok": True})
            if path == "/sim/battery" and isinstance(body, dict):
                # 시험용 배터리 값(앱처럼 모르면 -1). 그대로 보내 RPi 검사를 시험한다
                BATTERY[0], BATTERY[1] = body.get("pct", 80), body.get("plugged", True)
                print(f"[sim] 배터리: {BATTERY[0]}%, 전원 연결 {BATTERY[1]}")
                cam.publish("status", cam.status())
                return self.send_json(200, {"pct": BATTERY[0], "plugged": BATTERY[1]})
            if path == "/sim/orientation" and isinstance(body, dict) and body.get("rotation") in (0, 90, 180, 270, None):
                global UPRIGHT, ORIENT_STATE, ORIENT_SOURCE
                UPRIGHT = body["rotation"]
                ORIENT_STATE = body.get("state") or ("flat" if UPRIGHT is None else "ok")
                ORIENT_SOURCE = body.get("source", None if UPRIGHT is None else "sensor")
                print(f"[sim] 공기계 자세: 똑바로 보려면 {UPRIGHT}° 돌림")
                cam.publish("status", cam.status())
                return self.send_json(200, {"rotation": UPRIGHT})
            if path == "/sim/lux" and isinstance(body, dict) and (
                    body.get("lux") is None or (isinstance(body.get("lux"), (int, float)) and body["lux"] >= 0)):
                global SIM_LUX, SIM_LUX_SENSOR, SIM_SCREEN_ON, SIM_NIGHT_OLD, SIM_NIGHT_V026
                SIM_LUX = None if body.get("lux") is None else float(body["lux"])
                SIM_LUX_SENSOR = body.get("sensor", True) is not False
                SIM_SCREEN_ON = body.get("screen", True) is not False
                SIM_NIGHT_OLD = body.get("app") == "old"
                SIM_NIGHT_V026 = body.get("app") == "v026"
                st = {**cam.status(), **cam.night_status(settle=body.get("settle") is True)}
                print(f"[sim] 밝기 = {SIM_LUX} lux{'' if SIM_LUX_SENSOR else ' (센서 없음)'}, 야간 {'켬' if st['night_active'] else '끔'}")
                cam.publish("status", st)
                return self.send_json(200, {"lux": SIM_LUX, "night_active": st["night_active"]})
            if path == "/sim/tune-old" and isinstance(body, dict) and isinstance(body.get("old"), bool):
                global SIM_TUNE_OLD, SIM_TUNE_NO_SPEC
                SIM_TUNE_OLD = body["old"]   # breath_tune 을 모르는 앱 흉내
                if isinstance(body.get("no_spec"), bool):
                    SIM_TUNE_NO_SPEC = body["no_spec"]   # breath_tune 은 알지만 spec 이 없는 앱
                return self.send_json(200, {"old": SIM_TUNE_OLD, "no_spec": SIM_TUNE_NO_SPEC})
            if path == "/sim/tune-presets" and isinstance(body, dict):
                SIM_TUNE_PRESETS.clear()
                SIM_TUNE_PRESETS.update({k: v for k, v in body.items() if isinstance(v, dict)})
                return self.send_json(200, tune_spec()["presets"])
            if path == "/sim/auto-start" and isinstance(body, dict) and body.get("case") in ("ok", "blocked", None):
                # ok: 업데이트 뒤 자동 시작 성공 / blocked: "다른 앱 위에 표시" 권한이 없어 막혀 사람이 켬
                global AUTO_START, CRASH, START_REASON
                t = int(time.time() * 1000) - 60_000
                if body["case"] == "ok":
                    AUTO_START = {"trigger": "update", "received_ms": t, "launch": "ok", "notified": True,
                                  "activity_ms": t + 400, "service_ms": t + 600, "service_reason": "update"}
                    START_REASON = "update"
                elif body["case"] == "blocked":
                    AUTO_START = {"trigger": "update", "received_ms": t, "launch": "no_overlay", "notified": True,
                                  "activity_ms": None, "service_ms": t + 45_000, "service_reason": "manual"}
                    START_REASON = "manual"
                else:
                    AUTO_START = None
                if "crash" in body:
                    CRASH = ({"ts_ms": t - 5_000, "type": "IllegalStateException", "where": "CamService.startAll:210"}
                             if body["crash"] else None)
                print(f"[sim] 자동 시작 기록: {body['case']}, 비정상 종료: {CRASH is not None}")
                cam.publish("status", cam.status())
                return self.send_json(200, {"ok": True})
            if path == "/sim/reject" and isinstance(body, dict) and body.get("status") in (403, 429, None):
                global REJECT
                REJECT = (body["status"], str(body.get("error") or "ip_not_allowed")) if body["status"] else None
                print(f"[sim] RPi 거절 흉내: {REJECT}")
                return self.send_json(200, {"ok": True})
            if path == "/sim/lenses-ready" and isinstance(body, dict) and isinstance(body.get("ready"), bool):
                global LENSES_READY
                LENSES_READY = body["ready"]
                return self.send_json(200, {"ready": LENSES_READY})
            if path == "/sim/lens-remove" and isinstance(body, dict):
                SIM_LENSES[:] = [l for l in SIM_LENSES if l["id"] != body.get("id")]
                cam.publish("status", cam.status())
                return self.send_json(200, {"lenses": SIM_LENSES})
            if path == "/sim/breath" and isinstance(body, dict):
                if "state" in body:
                    if body["state"] is not None and body["state"] not in BREATH_STATES:
                        return self.send_json(400, {"ok": False, "error": "bad_state"})
                    cam.breath_force = body["state"]
                if isinstance(body.get("bpm"), (int, float)) and 5 <= body["bpm"] <= 120:
                    cam.breath_bpm = float(body["bpm"])
                if isinstance(body.get("pause"), bool):
                    cam.breath_pause = body["pause"]
                if body.get("dp") in (1, 2) and type(body.get("dp")) is int:
                    cam.breath_dp = body["dp"]
                if isinstance(body.get("wobble"), bool):
                    cam.breath_wobble = body["wobble"]
                if isinstance(body.get("warmup_s"), (int, float)) and 1 <= body["warmup_s"] <= 60:
                    global BREATH_WARMUP_S
                    BREATH_WARMUP_S = float(body["warmup_s"])
                    cam.breath_since = None
                if isinstance(body.get("moved_ago"), bool):
                    cam.breath_send_moved_ago = body["moved_ago"]   # False: moved_ago_ms 없는 옛 앱
                if "move_cause" in body:
                    mc = body["move_cause"]
                    if mc is not None and mc not in ("moved", "common", "few_points", "detector", "lost"):
                        return self.send_json(400, {"ok": False, "error": "bad_move_cause"})
                    cam.breath_move_cause = mc
                if "reason" in body:
                    r = body["reason"]
                    if r is not None and not (isinstance(r, str) and re.fullmatch(r"[a-z_]{1,32}", r)):
                        return self.send_json(400, {"ok": False, "error": "bad_reason"})
                    cam.breath_reason = r
                ev = cam.breath_event()
                if ev and not cam.breath_pause:
                    cam.publish("breath", ev)   # 바뀐 상태를 바로 보낸다
                return self.send_json(200, {"state": ev and ev["state"], "pause": cam.breath_pause})
            if path == "/sim/detect" and isinstance(body, dict) and body.get("kind") in ("motion", "sound"):
                cam.detect(body["kind"])
                cam.publish("status", cam.status())
                return self.send_json(200, {"hq_recording": cam.current is not None})
            if path == "/face-count/reset" and not SIM_FACE_OLD:
                with cam.face.lock:
                    cam.face.zero("user")
                    return self.send_json(200, cam.face.status(cam.config.get("face_count_enabled") is True))
            if path == "/sim/face-count" and isinstance(body, dict):
                if "old" in body:
                    SIM_FACE_OLD = bool(body["old"])
                with cam.face.lock:
                    if "state" in body:
                        cam.face.forced = body["state"] if body["state"] in ("unsupported", "failed", "not_applied") else None
                    if body.get("grow"):
                        cam.face.tick(True, bool(body.get("night")), bool(cam.config.get("breath_roi")), int(body["grow"]))
                return self.send_json(200, {"ok": True})
            if path == "/breath/rec/start":
                return self.send_json(*cam.rec.start((body or {}).get("max_s") if isinstance(body, dict) else None,
                                                     cam.config.get("breath_enabled") is True))
            if path == "/breath/rec/stop":
                return self.send_json(*cam.rec.stop())
            if path == "/breath/rec/mark":
                return self.send_json(*cam.rec.mark(body))
            if path == "/sim/breath-rec" and isinstance(body, dict):
                if body.get("fail"):
                    cam.rec.fail()
                if body.get("reset"):
                    cam.rec.reset()
                    cam.rec.log.update(starts=0, deletes=[], served=[], marks=[])
                for k in ("bytes", "chunk_delay_s", "no_length", "claim_bytes", "short_by", "expire_s"):
                    if k in body:
                        cam.rec.sim[k] = body[k]
                return self.send_json(200, {"ok": True})
            if path == "/sim/update-approve":
                if not cam.update["offer"]:
                    return self.send_json(409, {"ok": False, "error": "no_offer"})
                cam.set_update("requested")
                return self.send_json(200, {"state": "requested"})
            self.send_json(404, {"ok": False, "error": "not_found"})

        def do_DELETE(self):
            if not self.authed():
                return
            path = urllib.parse.urlsplit(self.path).path
            self.read_json()
            if path == "/breath/rec":
                return self.send_json(*cam.rec.delete(self.q("id")))
            self.send_json(404, {"ok": False, "error": "not_found"})

        def rec_file(self):
            """기록 파일. 저절로 지우지 않는다(계약: RPi 가 끝까지 보낸 뒤 DELETE ?id=). 끝까지 보냈는지 기록한다"""
            r = cam.rec
            with r.lock:
                r._tick()
                state, rid, n = r.state, r.id, r.size()
            if state == "recording":
                return self.send_json(409, {"ok": False, "error": "recording"})
            if state != "ready":
                return self.send_json(404, {"ok": False, "error": "none"})
            sim = dict(r.sim)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            if not sim["no_length"]:
                self.send_header("Content-Length", str(sim["claim_bytes"] if sim["claim_bytes"] is not None else n))
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.send_header("X-Rec-Id", rid)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            data = FakeBreathRec.content(n - int(sim["short_by"] or 0))
            sent = 0
            try:
                for i in range(0, len(data), 64 * 1024):
                    self.wfile.write(data[i:i + 64 * 1024])
                    sent += len(data[i:i + 64 * 1024])
                    if sim["chunk_delay_s"]:
                        time.sleep(sim["chunk_delay_s"])
                self.wfile.flush()
            except OSError:
                self.close_connection = True
            r.log["served"].append({"id": rid, "sent": sent, "complete": sent == n})
            if sent < n:
                self.close_connection = True

        def update_apk(self):
            u = cam.update
            o = u["offer"]
            n = int(self.headers.get("Content-Length", "0") or 0)
            sha = (self.headers.get("X-Update-Sha256") or "").lower()
            if not o or u["state"] != "requested":
                self.rfile.read(n)
                return self.send_json(409, {"ok": False, "error": "update_not_requested"})
            if n != o["size"] or sha != o["sha256"]:
                self.rfile.read(n)
                return self.send_json(400, {"ok": False, "error": "update_mismatch"})
            cam.set_update("downloading")
            h, left = hashlib.sha256(), n
            while left > 0:
                b = self.rfile.read(min(65536, left))
                if not b:
                    break
                h.update(b)
                left -= len(b)
            if left or h.hexdigest() != o["sha256"]:
                cam.set_update("failed", "update_mismatch" if not left else "update_incomplete")
                return self.send_json(400, {"ok": False, "error": cam.update["error"]})
            cam.set_update("installing")

            def done():   # 설치 확인 창을 사람이 누른 흉내: 2초 뒤 새 버전으로 다시 켜짐
                time.sleep(2)
                cam.app_version = o["version"]
                cam.update.update(state="none", offer=None, error=None)
                print(f"[sim] 앱 {o['version']} 설치됨")
                cam.publish("status", cam.status())
            threading.Thread(target=done, daemon=True).start()
            return self.send_json(200, {"state": "installing"})

        def sse(self):
            q: queue.Queue = queue.Queue(200)
            with cam.lock:
                cam.subscribers.add(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            print("[sim] RPi 이벤트 스트림 연결")
            try:
                self.wfile.write(f"event: status\ndata: {json.dumps(cam.status())}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=30)
                    except queue.Empty:
                        continue
                    self.wfile.write(msg)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                with cam.lock:
                    cam.subscribers.discard(q)
                print("[sim] RPi 이벤트 스트림 끊김")

        def live(self, q: str):
            if not cam.ffmpeg or q not in ("lq", "hq"):
                return self.send_json(503, {"ok": False, "error": "no_live"})
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("X-Codecs", "avc1.42C01F,mp4a.40.2" if q == "lq" else "avc1.640028,mp4a.40.2")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            print(f"[sim] 실시간({q}) 송출 시작")
            if cam.start_delay_ms:
                time.sleep(cam.start_delay_ms / 1000)
            proc = subprocess.Popen(cam.live_cmd(q), stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
            shift = TfdtShift(time.time() - cam.started) if cam.media_offset else None
            try:
                while True:
                    chunk = proc.stdout.read1(65536)
                    if not chunk:
                        break
                    if shift:
                        chunk = shift.feed(chunk)
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                proc.kill()
                proc.wait()
                print(f"[sim] 실시간({q}) 송출 끝")

        def media(self, media_id: str):
            p = cam.media_file(media_id)
            if p is None:
                return self.send_json(404, {"ok": False, "error": "not_found"})
            size = p.stat().st_size
            start, end, status = 0, size - 1, 200
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

    return H


def background(cam: FakeCamera, auto: float):
    """heartbeat 5초, status 10초, 무작위 감지."""
    n = 0
    next_auto = time.time() + (random.expovariate(1 / auto) if auto > 0 else 1e18)
    while True:
        time.sleep(5)
        n += 1
        cam.tick()
        cam.publish("heartbeat", {"ts_ms": now_ms()})
        if n % 2 == 0:
            cam.publish("status", cam.status())
        if time.time() >= next_auto:
            cam.detect(random.choice(["motion", "motion", "sound"]))
            next_auto = time.time() + random.expovariate(1 / auto)


def main():
    # Windows 콘솔에서도 한글이 깨지지 않게 출력을 UTF-8로
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="공기계 시뮬레이터")
    ap.add_argument("--config", required=True, help="RPi 서버 설정 파일(camera.token, camera.base_url 을 같이 씀)")
    ap.add_argument("--hours", type=float, default=48, help="가짜 녹화가 있는 과거 시간")
    ap.add_argument("--auto", type=float, default=0, help="평균 이 초마다 무작위 감지(0이면 끔)")
    ap.add_argument("--cache", default=str(ROOT / ".sim-cache"))
    ap.add_argument("--frag-ms", type=int, default=100, help="실시간 fMP4 조각 길이(ms). 실제 공기계 앱과 같은 0.1초가 기본")
    ap.add_argument("--start-delay-ms", type=int, default=0,
                    help="실시간 연결 뒤 첫 영상까지 기다리는 시간(ms). 실제 공기계(다음 키프레임까지 약 1초) 흉내")
    ap.add_argument("--media-offset", action="store_true",
                    help="실시간 fMP4 시각을 흉내를 켠 뒤 시간으로(실제 앱처럼). 호흡 물결의 end_media_us 도 같이 보낸다")
    args = ap.parse_args()

    cam_cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8")).get("camera", {})
    token = cam_cfg.get("token", "")
    u = urllib.parse.urlsplit(cam_cfg.get("base_url") or "http://127.0.0.1:8090")
    ffmpeg = find_ffmpeg()
    print(f"[sim] ffmpeg: {ffmpeg or '없음(녹화 재생과 실시간 영상 없이 동작)'}")
    cam = FakeCamera(args.hours, Path(args.cache), ffmpeg)
    cam.frag_ms = max(20, args.frag_ms)
    cam.start_delay_ms = max(0, args.start_delay_ms)
    cam.media_offset = args.media_offset
    srv = ThreadingHTTPServer((u.hostname, u.port or 8090), make_handler(cam, token))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=background, args=(cam, args.auto), daemon=True).start()
    print(f"[sim] 공기계 HTTP 서버: {u.hostname}:{u.port or 8090}")
    print("[sim] 명령: m=움직임, s=소리, q=끝")
    try:
        for line in sys.stdin:
            c = line.strip().lower()
            if c == "m":
                cam.detect("motion")
            elif c == "s":
                cam.detect("sound")
            elif c == "q":
                return
        # 입력이 끝난 실행(백그라운드)이면 Ctrl+C 까지 계속 돈다
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
