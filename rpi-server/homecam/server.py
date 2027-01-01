"""홈캠 RPi 서버. 표준 라이브러리만 쓴다.

경로
- /hub/...     허브 Edge 드라이버(IFH). 허브 IP 허용 목록, 쓰기는 X-Hub-Token
- /api/...     스마트폰 웹 화면(IFW). 로그인 세션 쿠키
- 그 밖       웹 화면 정적 파일

공기계(IFC)는 HTTP 서버만 한다. RPi가 클라이언트로 붙는다(camclient.py, live.py).
"""

from __future__ import annotations

import hashlib
import hmac
import http.cookies
import ipaddress
import json
import logging
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import sysinfo, version
from .audit import AuditLog, session_id
from .breath import guest_view as breath_guest_view, guest_view_rect as breath_guest_rect
from .auth import LoginLimiter, Sessions, token_equal, verify_password
from .camclient import CameraClient, CameraEvents, CameraUnavailable
from . import live
from .live import LiveRelay
from .ota import Ota
from .roifollow import RoiFollow, same_roi, scale_roi
from .viewprefs import ViewPrefs
from .audiolog import RecordAudioLog
from .config import CameraConfig, Config
from .state import CamState, State, call_accepts

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
COOKIE = "homecam_session"
# 공기계 녹화 ID 형식(IFC). 경로 문자(., /)는 받지 않는다(SECR-15)
# 손님 모드: 손님 세션이 쓸 수 있는 웹 API(메서드, 경로). 여기 없는 경로는 모두 관리자 전용(기본 거부).
# 새 API 를 만들면 일부러 넣지 않는 한 관리자 전용이 된다.
# 통화 끊기는 손님도 된다: 관리자 시간이 통화 중에 끝나도 끊을 수 있어야 한다(끊기만 하고 걸지는 못함)
GUEST_API = frozenset({
    ("POST", "/api/logout"), ("GET", "/api/cams"), ("GET", "/api/live"),
    ("GET", "/api/state"), ("HEAD", "/api/state"), ("GET", "/api/view"),
    ("GET", "/api/ca.crt"), ("POST", "/api/diag"),
    ("POST", "/api/elevate"), ("POST", "/api/demote"), ("POST", "/api/call/hangup"),
})
ADMIN_S = 30 * 60          # 관리자로 올린 뒤 유지 시간(절대). 지나면 손님으로 내려간다
ADMIN_SESSION_FAILS = 1    # 한 세션에서 관리자 암호를 이만큼 틀리면 그 세션을 끊는다(사용자 결정: 한 번)
# 손님용 /api/state 에 남기는 공기계 값(실시간 보기에 필요한 것만). 배터리·앱·기종·OTA·감지 이력 등은 뺀다
# breath_view: 호흡 점을 보는 영상 위에 맞춰 그리는 보정값(분석 영상이 저화질·고화질 영상 안의 어디인지). 사용자 결정 2026-12-30
# 이 설정을 바꾸면 지난 호흡수를 지운다(사용자 결정 2027-01-01: 다른 조건에서 잰 숫자를 남기지 않음)
BREATH_RESET_KEYS = ("breath_enabled", "breath_roi", "zoom", "lens_id", "breath_tune")
GUEST_CAMERA_KEYS = ("ok", "record_audio", "upright_rotation", "orientation_state", "breath_view")
# motion·sound: 지금 감지 중인지(영상 위 배지). 사용자 결정 2026-12-30 으로 손님도 본다.
# 녹화 중(rec)·통화 받기(call_accept)·감지 기록·민감도·구역·수치는 계속 뺀다
GUEST_CAMS_KEYS = ("id", "name", "ok", "rot", "flip_h", "flip_v", "motion", "sound")


def guest_camera(cam: dict) -> dict:
    """손님용 공기계 값: GUEST_CAMERA_KEYS 만. breath_view 는 모양을 다시 검사해 숫자만 남긴다."""
    out = {k: cam[k] for k in GUEST_CAMERA_KEYS if k in cam}
    if "breath_view" in out:
        out["breath_view"] = breath_guest_rect(out["breath_view"])
    return out
MEDIA_ID = re.compile(r"^(lq|hq)_\d{1,16}_\d{1,16}(_(m|s|ms)_\d{1,16})?$")
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".webmanifest": "application/manifest+json"}
PASS_MEDIA_HEADERS = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                      "Last-Modified", "ETag")
SEGMENT_KEYS = ("id", "start_ms", "end_ms", "bytes")
MAX_TIMELINE_SPAN_MS = 2 * 86400 * 1000
HOST_HEADER = re.compile(r"^[A-Za-z0-9.\-]{1,253}(:\d{1,5})?$|^\[[0-9A-Fa-f:.]{2,45}\](:\d{1,5})?$")
TLS_HANDSHAKE_TIMEOUT_S = 10
PLAIN_REDIRECT_TIMEOUT_S = 5     # HTTPS 포트에 온 평문 HTTP 요청의 머리를 읽는 시간 한도
PLAIN_REDIRECT_MAX_HEAD = 8192
DIAG_MAX_BYTES = 16 * 1024      # 웹 진단 본문 한도
DIAG_LOG_CHARS = 6000
DIAG_WINDOW_S = 600              # 10분에 DIAG_MAX_PER_WINDOW 번까지만 로그에 남긴다
DIAG_MAX_PER_WINDOW = 20
DRAIN_LIMIT = 256 * 1024          # 한도를 넘은 본문도 이만큼까지는 읽어 버리고 413을 답한다
REQUEST_PATH = re.compile(r"^/[!-~]{0,2047}$")   # 공백·제어 문자 없는 경로
# 로그인 전 자원 고갈 막기(SECR-05)
IO_TIMEOUT_S = 10          # 소켓 읽기·쓰기 한 번의 시간 한도(유휴 keep-alive 도 이만큼 뒤 닫음)
STREAM_TIMEOUT_S = 30      # 실시간 영상·녹화를 흘려보낼 때 쓰기 한도
HEAD_DEADLINE_S = 15       # 연결이 요청 머리(줄+헤더)를 다 보내야 하는 시간(유휴 포함)
BODY_DEADLINE_S = 15       # 본문을 다 보내야 하는 시간
MAX_CONNECTIONS = 48       # 서버(포트)마다 동시 연결 상한
MAX_CONNECTIONS_PER_IP = 16
SECRET_KEY = re.compile(r"token|pass|secret|key$", re.I)   # 설정 변경 기록에서 값을 남기지 않을 키
# 허브 응답 서명(IFH, SECR-08): HMAC-SHA256(hub.token, "homecam-hub-v1\n<메서드> <경로>\n<nonce>\n<본문>")
HUB_SIG_VERSION = "homecam-hub-v1"
HUB_NONCE = re.compile(r"^[0-9a-f]{32}$")
HUB_NONCE_TTL_S = 120      # RPi 가 낸 nonce 를 POST 에 쓸 수 있는 시간
HUB_NONCE_KEEP = 16        # 최근에 낸 nonce 몇 개만 기억(재시작하면 사라져도 됨)
# 허브 기다리기(IFH-01): GET /hub/status?wait=<초>&since=<tag>. 요청 서명(X-Hub-Sig)이 맞을 때만 기다린다
HUB_WAIT_MAX_S = 25        # 한 번에 기다리는 시간 상한. 0~25 밖이거나 숫자가 아니면 기다리지 않음(wait_s 0)
HUB_WAITERS_MAX = 4        # 동시에 기다리는 요청 상한(넘으면 바로 답함, wait_s 0). 같은 IP 의 새 기다림은 옛 것을 대신함
HUB_TAG = re.compile(r"^[0-9a-f]{16}$")


def tls_context(cfg: Config) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cfg.tls_cert_file, cfg.tls_key_file)
    return ctx


def tls_info(cfg: Config) -> dict:
    """상태 화면용: 서버 인증서 남은 날, CA 지문(스마트폰에 설치한 것과 같은지 확인)."""
    info = {"enabled": cfg.tls_enabled, "cert_days_left": None, "ca_sha256": None}
    if not cfg.tls_enabled:
        return info
    try:
        not_after = ssl._ssl._test_decode_cert(cfg.tls_cert_file)["notAfter"]  # noqa: SLF001
        info["cert_days_left"] = int((ssl.cert_time_to_seconds(not_after) - time.time()) // 86400)
    except Exception:  # 표준 라이브러리 내부 함수라 실패해도 서버는 돈다
        log.warning("서버 인증서 만료일을 읽지 못했습니다")
    try:
        der = ssl.PEM_cert_to_DER_cert(Path(cfg.tls_ca_file).read_text(encoding="ascii"))
        h = hashlib.sha256(der).hexdigest().upper()
        info["ca_sha256"] = ":".join(h[i:i + 2] for i in range(0, len(h), 2))
    except (OSError, ValueError):
        log.warning("CA 인증서를 읽지 못했습니다")
    return info


def norm_ip(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        return str(a.ipv4_mapped)
    return str(a)


class CameraUnit:
    """공기계 하나에 딸린 것: 연결 상태, 공기계 요청, 이벤트 스트림, 실시간 중계, 앱 업데이트, 소리 녹음 기록, 화면 회전.
    첫 공기계는 App.state·App.cam·App.events·App.live·App.ota·App.view·App.audio_log 와 같은 객체다(1대 구성은 그대로).
    감지·영상통화 허용 창은 공기계 전체에서 하나다(App.state)."""

    def __init__(self, conf: CameraConfig, state, cam: CameraClient, events: CameraEvents,
                 live: dict[str, LiveRelay], ota: Ota, audio_log: RecordAudioLog, view: ViewPrefs):
        self.id, self.name = conf.id, conf.name or conf.id
        self.base_url = conf.base_url
        self.state, self.cam, self.events, self.live = state, cam, events, live
        self.ota, self.audio_log, self.view = ota, audio_log, view
        self.roi = RoiFollow(None)   # 줌에 맞춰 호흡 측정 영역 옮기기(공기계마다). App 이 파일 경로를 붙여 다시 만든다
        # 마지막으로 본 통화 받기. 처음에는 켬으로 본다(연결 직후 보낸 허용 값이 그 가정이므로, 끔이 보이면 다시 보냄)
        self._accept = True

    def on_status(self, info: dict):
        self.audio_log.note(info)
        self.ota.on_camera_status(info)
        accept = info.get("call_accept") is not False
        if accept != self._accept:
            self.cam.push_call_enabled()
        self._accept = accept

    def call_ok(self, app_state: State) -> bool:
        """지금 이 공기계로 영상통화를 걸 수 있는지(허용 창이 열려 있고 통화 받기가 켜짐)."""
        return app_state.call_enabled and call_accepts(self.state.camera)


class App:
    def __init__(self, cfg: Config, state: State | None = None):
        self.cfg = cfg
        self.state = state or State(cfg.hold_s, cfg.camera_timeout_s, cfg.call_allow_s)
        self.sessions = Sessions(cfg.password_hash or "unset", cfg.session_days,
                                 state_dir=Path(cfg.state_dir) if cfg.state_dir else None,
                                 admin_hash=cfg.admin_password_hash)
        self.limiter = LoginLimiter()
        # 관리자 암호 시도 제한(로그인과 따로): IP 5회면 15분 잠금, 다시 잠길 때마다 두 배(최대 24시간),
        # 전체 15분에 10회. 세션은 연속 3회 틀리면 끊는다
        self.admin_limiter = LoginLimiter(max_attempts=5, lock_s=900, global_max=10, global_window_s=900,
                                          max_lock_s=86400)
        self.admin_fails: dict[str, int] = {}
        self.call_nonce: str | None = None   # 마지막으로 영상통화를 건 세션(손님이 된 뒤에도 그 세션만 끊을 수 있게)
        if cfg.admin_password_hash:
            log.info("손님 모드 켜짐: 웹 암호는 손님(실시간 보기), 관리자 암호로 30분 동안 관리자")
        else:
            log.warning("손님 모드: 관리자 암호가 없어 모든 웹 세션이 손님입니다(녹화·통화·설정·상태를 쓸 수 없음). "
                        "복구: sudo sh /opt/homecam/set-admin-password.sh 로 암호를 넣으면 다시 시작합니다")
        self.login_lock = threading.Lock()   # 차단 확인 → 비밀번호 확인 → 실패 기록을 한 번에 하나씩
        self.hub_nonces = HubNonces()
        self.hub_seen = HubSeen()   # 기다리기 요청에 쓴 허브 nonce(다시 오면 기다리지 않음)
        self.hub_rejects = HubRejects()   # 웹 상태 경고용: 최근에 거절한 허브 요청(IP 는 로그인한 화면에만)
        self.cam = CameraClient(self.state, cfg.camera_token, cfg.camera_base_url, cfg.camera_request_timeout_s)
        self.state.on_call_change(self.cam.push_call_enabled)
        self.events = CameraEvents(self.cam, self.state)
        self.live = {q: LiveRelay(self.cam, q) for q in ("lq", "hq")}
        self.view = ViewPrefs(Path(cfg.state_dir) / "view.json" if cfg.state_dir else None)
        # 감사 로그(접속·조회·변경 기록, 보안 사고 대비). 일반 로그와 따로 <state_dir>/audit 에 남긴다
        self.audit = AuditLog(Path(cfg.state_dir) / "audit" if cfg.state_dir else None,
                              cfg.audit_keep_days, cfg.audit_max_mb * 1024 * 1024)
        self.cam.audit = self.audit
        sd = Path(cfg.state_dir) if cfg.state_dir else None
        # 공기계 앱 업데이트(OTA): PM이 <state_dir>/ota 에 올린 APK 를 공기계마다 제안하고 보낸다(올린 앱은 하나)
        self.ota = Ota(self.cam, self.state, sd / "ota" if sd else None)
        # 소리 녹음 꺼짐 구간(CAP-09): 녹화 재생 때 무음 구간 표시용
        self.audio_log = RecordAudioLog(sd / "record_audio.json" if sd else None)
        # 공기계 목록. 공기계마다 연결·상태·중계·업데이트·화면 회전을 따로 두고, 감지와 영상통화 허용 창은 합친다
        confs = cfg.cameras or [CameraConfig("cam1", "", cfg.camera_base_url, cfg.camera_token)]
        self.units: dict[str, CameraUnit] = {}
        for i, conf in enumerate(confs):
            if i == 0:
                u = CameraUnit(conf, self.state, self.cam, self.events, self.live, self.ota, self.audio_log, self.view)
            else:
                st = CamState(self.state, conf.id, cfg.camera_timeout_s)
                cc = CameraClient(st, conf.token, conf.base_url, cfg.camera_request_timeout_s)
                cc.audit = self.audit
                cc.label = f"({conf.id})"
                self.state.on_call_change(cc.push_call_enabled)
                # 파일 이름: 첫 공기계는 지금 그대로, 둘째부터 -<id>
                u = CameraUnit(conf, st, cc, CameraEvents(cc, st), {q: LiveRelay(cc, q, conf.id) for q in ("lq", "hq")},
                               Ota(cc, st, sd / "ota" if sd else None),
                               RecordAudioLog(sd / f"record_audio-{conf.id}.json" if sd else None, label=f"({conf.id})"),
                               ViewPrefs(sd / f"view-{conf.id}.json" if sd else None))
            u.roi = RoiFollow((sd / ("roi_follow.json" if i == 0 else f"roi_follow-{conf.id}.json")) if sd else None,
                              label="" if i == 0 else f"({conf.id})")
            u.events.on_connect = u.ota.on_connect
            u.events.on_status = u.on_status
            self.units[conf.id] = u
        self.primary = next(iter(self.units.values()))
        self.rtsp = None   # RTSP 서버(ST-04). __main__ 이 [rtsp] enabled 일 때 넣는다
        self.call_cam: str | None = None   # 마지막으로 영상통화를 건 공기계(끊기 요청에 cam 이 없을 때)
        self.diag_times: list[float] = []   # 웹 진단 로그 시각(너무 자주 남기지 않게)
        self.diag_lock = threading.Lock()
        self.tls_ctx = tls_context(cfg) if cfg.tls_enabled else None
        self.tls_info = tls_info(cfg)
        self.version = version.read()
        self.config_path: str | None = None   # __main__ 이 넣는다(설정 파일 해시 기록용)
        self.static = {}
        for p in WEB_DIR.iterdir():
            if p.is_file() and p.suffix in CONTENT_TYPES:
                self.static[p.name] = (p.read_bytes(), CONTENT_TYPES[p.suffix])
        # 웹 파일 묶음의 지문. 배포 전에 열어 둔 화면이 옛 화면 코드(app-*.js)를 계속 쓰지 않게, 웹이 바뀐 것을 보면 다시 읽는다
        h = hashlib.sha256()
        for name in sorted(self.static):
            h.update(name.encode()); h.update(self.static[name][0])
        self.web_build = h.hexdigest()[:12]

    def rtsp_status(self) -> dict:
        """허브 드라이버용 RTSP 정보(ST-04). 드라이버는 카메라마다 자식 기기를 두고 주소를 "/" + id 로 만든다.
        암호와 경로는 넣지 않는다. 드라이버 검사 규칙(Edge 담당과 맞춤): cams 최대 8개, id 는 설정 규칙(영문 소문자·숫자·-·_ 1~16자),
        name 은 64바이트 이하(넘으면 잘라 보냄)."""
        on = self.rtsp is not None

        def short(name: str) -> str:
            raw = name.encode("utf-8")[:64]
            return raw.decode("utf-8", "ignore")
        # battery(0~100)·plugged: 공기계 배터리(Edge 담당과 맞춤). RTSP 를 꺼도 보낸다. 긴 조회 tag 에는 넣지 않는다
        # (잔량이 바뀔 때마다 조회가 깨지지 않게, 다른 까닭으로 답할 때 같이 감). 끊겼거나 모르면 둘 다 null
        # online: 공기계 이벤트 연결(true/false, 서버가 막 켜져 모르면 null). CameraLink.ok() 그대로라 camera_ok 와 같은
        # 판정(마지막 소식 뒤 offline_after_s 가 지나면 false, 켜진 뒤 그동안 소식이 없어도 false). RTSP 를 꺼도 보내고,
        # 긴 조회 tag 에 들어간다(State._hub_rev). ok 는 RTSP 가 꺼지면 늘 false 라 연결 판단에 쓰지 않는다
        return {"enabled": on, "port": self.cfg.rtsp_port if on else 0,
                "cams": [{"id": u.id, "name": short(u.name), "ok": bool(on and u.state.camera.ok()),
                          "online": u.state.camera.ok(),
                          **dict(zip(("battery", "plugged"), u.state.camera.battery()))}
                         for u in list(self.units.values())[:8]]}

    def unit(self, cid: str | None) -> CameraUnit | None:
        """cam 인자로 공기계를 고른다. 없으면 첫 공기계, 모르는 id 면 None."""
        return self.primary if not cid else self.units.get(cid)

    def start(self):
        """공기계 이벤트 스트림 연결과 영상통화 허용 시간 확인을 시작한다."""
        cfg_hash, cfg_changed = self._config_hash()
        hub_self, hub_empty = self.hub_allow_check()
        self.audit.write("server_start", version=self.version.get("version"), cfg=cfg_hash,
                         cfg_changed=cfg_changed, ntp=ntp_synced(),
                         hub_allow_self=hub_self or None, hub_allow_empty=hub_empty or None,
                         guest_mode="on" if self.cfg.admin_password_hash else "no_admin_password")
        baseline, changes = self._password_changes()
        if baseline:
            # 비교할 기록이 없어 지금 값을 기준으로 잡았다(처음 시작, 또는 누가 지웠거나 깨짐). 이 앞의 변경은 알 수 없다
            self.audit.write("pw_baseline", why=baseline)
        for kind, how in changes:
            self.audit.write("pw_changed", kind=kind, how=how)
            log.warning("%s 암호가 바뀌었습니다(%s). 모든 기기가 다시 로그인해야 합니다",
                        "웹(손님)" if kind == "web" else "관리자", how)
        for u in self.units.values():
            u.ota.reload(force=True)
        for u in self.units.values():
            if u.base_url:
                u.events.start()
        threading.Thread(target=self._tick_loop, name="call-timer", daemon=True).start()

    def _tick_loop(self):
        # 허용 시간이 끝나면 꺼짐을 공기계에 알린다(늦어도 0.5초)
        while True:
            time.sleep(0.5)
            was = self.state.call_enabled
            self.state.tick()
            if was and not self.state.call_enabled:
                self.audit.write("call_allow_off", src="timeout")   # 허용 시간이 지나 꺼짐

    def hub_allow_check(self) -> tuple[bool, bool]:
        """설정 점검: hub.allow 에 RPi 자신의 주소가 있는지, 비어 있는지. 있으면 WARN(주소는 로그에 쓰지 않음).
        허브 주소 자리에 RPi 주소를 잘못 넣으면 허브 요청이 모두 403 이 된다."""
        allow = set(self.cfg.hub_allow)
        own = allow & own_ips(self.cfg)
        if own:
            log.warning("설정 점검: [hub] allow 에 RPi 자신의 주소가 %d개 있습니다. 허브(SmartThings Hub)의 주소를 "
                        "넣어야 합니다. 허브 요청이 거절되면 웹 상태 탭에 거절된 주소가 보입니다", len(own))
        if not allow:
            log.warning("설정 점검: [hub] allow 가 비어 있어 허브 요청을 모두 거절합니다")
        return bool(own), not allow

    def stop(self):
        self.state.hub_stop()
        self.audit.write("server_stop", version=self.version.get("version"))
        self.audit.close()

    def _config_hash(self) -> tuple[str | None, bool | None]:
        """설정 파일 내용의 해시 앞부분(값은 남기지 않음)과, 지난번 시작 때와 달라졌는지."""
        if not self.config_path:
            return None, None
        try:
            h = hashlib.sha256(Path(self.config_path).read_bytes()).hexdigest()[:16]
        except OSError:
            return None, None
        if not self.cfg.state_dir:
            return h, None
        mark = Path(self.cfg.state_dir) / "config.sha256"
        try:
            old = mark.read_text(encoding="ascii").strip()
        except OSError:
            old = None
        if old != h:
            try:
                mark.write_text(h, encoding="ascii")
            except OSError:
                pass
        return h, (None if old is None else old != h)

    def _password_changes(self) -> tuple[str | None, list[tuple[str, str]]]:
        """웹·관리자 암호 해시가 지난번 시작 때와 달라졌는지 본다. (baseline, [(kind, how)]) 를 돌려준다.
        - kind 는 web/admin, how 는 set/changed/cleared
        - baseline: 비교할 기록이 없어 지금 값을 기준으로 잡았으면 그 까닭(missing: 파일 없음, corrupt: 깨짐), 아니면 None
        상태 폴더에는 해시의 지문(sha256 앞 16자)만 둔다. 해시와 암호는 남기지 않는다."""
        if not self.cfg.state_dir:
            return None, []
        fp = lambda h: hashlib.sha256(h.encode()).hexdigest()[:16] if h else ""
        now = {"web": fp(self.cfg.password_hash), "admin": fp(self.cfg.admin_password_hash)}
        mark = Path(self.cfg.state_dir) / "passwords.sha256"
        baseline = None
        try:
            old = json.loads(mark.read_text(encoding="ascii"))
            if not (isinstance(old, dict) and set(old) == {"web", "admin"}
                    and all(isinstance(v, str) and re.fullmatch(r"(|[0-9a-f]{16})", v) for v in old.values())):
                old, baseline = None, "corrupt"
        except FileNotFoundError:
            old, baseline = None, "missing"
        except (OSError, ValueError):
            old, baseline = None, "corrupt"
        if old != now:
            try:
                mark.write_text(json.dumps(now), encoding="ascii")
            except OSError as e:
                # 쓰지 못하면 다음 시작에도 같은 변경이 또 기록된다. 원인(디스크 가득·권한)을 알 수 있게 남긴다
                log.warning("암호 지문 파일(passwords.sha256)을 쓰지 못했습니다: %s. 다음 시작에 같은 기록이 되풀이될 수 있습니다",
                            e.strerror or type(e).__name__)
        if old is None:
            return baseline, []
        out = []
        for kind in ("web", "admin"):
            a, b = old[kind], now[kind]
            if a != b:
                out.append((kind, "set" if not a else "cleared" if not b else "changed"))
        return None, out


def own_ips(cfg: Config) -> set[str]:
    """RPi 자신의 주소(루프백, 호스트 이름의 주소, 공기계로 나가는 쪽 주소, 설정의 host)."""
    out = {"127.0.0.1", "::1"}
    if cfg.host and cfg.host not in ("0.0.0.0", "::"):
        out.add(norm_ip(cfg.host))
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            out.add(norm_ip(info[4][0]))
    except OSError:
        pass
    host = urllib.parse.urlsplit(cfg.camera_base_url).hostname if cfg.camera_base_url else None
    if host:
        # UDP connect 는 패킷을 보내지 않고 나가는 쪽 주소만 정한다
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((host, 9))
                out.add(s.getsockname()[0])
        except OSError:
            pass
    return out


def ntp_synced() -> bool | None:
    """시계가 NTP 로 맞춰졌는지(systemd-timesyncd 표시 파일). 알 수 없으면 None."""
    d = Path("/run/systemd/timesync")
    if not d.is_dir():
        return None
    return (d / "synchronized").exists()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "homecam"
    sys_version = ""
    timeout = IO_TIMEOUT_S   # StreamRequestHandler.setup 이 소켓에 건다(TLS 포함, SECR-05)
    app: App  # 서버를 만들 때 넣는다

    def handle_one_request(self):
        # 요청 머리를 HEAD_DEADLINE_S 안에 다 보내지 않으면 서버가 끊는다(한 바이트씩 보내는 연결 막기)
        self.server.deadline_set(self.connection, HEAD_DEADLINE_S)
        try:
            super().handle_one_request()
        finally:
            self.server.deadline_clear(self.connection)

    def parse_request(self):
        ok = super().parse_request()
        self.server.deadline_clear(self.connection)
        return ok

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")   # 모든 응답(SECR-12)
        if self.is_tls and self.app.cfg.tls_hsts_max_age:
            # HTTPS 응답에만(NET-06). HTTP 응답에 넣으면 브라우저가 무시한다. 자체 CA 라 includeSubDomains·preload 는 넣지 않음
            self.send_header("Strict-Transport-Security", f"max-age={self.app.cfg.tls_hsts_max_age}")
        super().end_headers()

    def stream_timeout(self):
        """영상을 오래 흘려보내는 응답: 쓰기 한도를 늘린다."""
        try:
            self.connection.settimeout(STREAM_TIMEOUT_S)
        except OSError:
            pass

    # 허브가 5초마다 부르므로 접근 로그를 남기지 않는다(SD카드 쓰기 줄이기).
    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_ip, fmt % args)

    @property
    def client_ip(self) -> str:
        return norm_ip(self.client_address[0])

    # ---------- 감사 로그 ----------
    def audit(self, ev: str, **fields):
        """이 요청의 출발지·포트 종류와 함께 감사 로그에 남긴다. 토큰·비밀번호·쿠키 값은 넘기지 않는다.
        웹 요청은 세션 역할(guest/admin)을 같이 남긴다(손님 모드)."""
        port = "hub" if getattr(self, "path", "").startswith("/hub/") else "web"
        role = getattr(self, "role", None)
        if port == "web" and role and "role" not in fields:
            fields["role"] = role
        self.app.audit.write(ev, self.client_ip, port=port, **fields)

    def audit_once(self, key: tuple, window_s: float, ev: str, **fields):
        if self.app.audit.once((self.client_ip, *key), window_s):
            self.audit(ev, **fields)

    @property
    def ua(self) -> str:
        return (self.headers.get("User-Agent") or "")[:160]

    @property
    def sid(self) -> str | None:
        return session_id(self.session_token())

    # ---------- 응답 도우미 ----------
    def send_json(self, status: int, obj, headers: dict | None = None):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_bytes(self, status: int, body: bytes, ctype: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def read_body(self, limit: int) -> bytes | None:
        """본문을 읽는다. 길이가 없거나 너무 길면 응답을 보내고 None."""
        if self.headers.get("Transfer-Encoding"):
            self.send_json(411, {"ok": False})
            self.close_connection = True
            return None
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if n < 0 or n > limit:
            # 조금 넘친 본문은 읽어 버린 뒤 답한다. 다 받기 전에 닫으면 Windows 등은 연결 끊김(RST)으로
            # 받아 413을 못 본다. 아주 큰 본문은 읽지 않고 닫는다
            if 0 < n <= DRAIN_LIMIT:
                try:
                    self.rfile.read(n)
                except OSError:
                    pass
            self.send_json(413, {"ok": False})
            self.close_connection = True
            return None
        self._body_read = True
        if not n:
            return b""
        self.server.deadline_set(self.connection, BODY_DEADLINE_S)
        try:
            return self.rfile.read(n)
        finally:
            self.server.deadline_clear(self.connection)

    def read_json(self, limit: int):
        raw = self.read_body(limit)
        if raw is None:
            return None
        try:
            obj = json.loads(raw or b"null")
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            self.send_json(400, {"ok": False})
            return None
        return obj

    # ---------- 진입점 ----------
    def do_GET(self):
        self.route("GET")

    def do_HEAD(self):
        self.route("HEAD")

    def do_POST(self):
        self.route("POST")

    def do_PUT(self):
        self.route("PUT")

    def do_DELETE(self):
        self.route("DELETE")

    @property
    def is_tls(self) -> bool:
        return isinstance(self.connection, ssl.SSLSocket)

    def to_https(self) -> None:
        """HTTP 포트로 온 웹 요청: 같은 주소의 HTTPS 포트로 보낸다(TBD-06)."""
        host = self.headers.get("Host", "")
        if not HOST_HEADER.match(host):
            return self.send_json(400, {"ok": False})
        # 포트를 떼고 HTTPS 포트를 붙인다. IPv6 는 "[주소]" 까지가 이름
        name = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
        port = self.app.cfg.tls_port
        self.send_response(308)
        self.send_header("Location", f"https://{name}{'' if port == 443 else f':{port}'}{self.path}")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def route(self, method: str):
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        self._body_read = False
        self.query = urllib.parse.parse_qs(url.query)
        try:
            if self.app.tls_ctx and not self.is_tls and not path.startswith("/hub/"):
                # HTTP 포트는 허브 드라이버용 /hub/ 만. 웹 화면과 API 는 HTTPS 포트로 보낸다
                self.to_https()
            elif self.is_tls and path.startswith("/hub/"):
                # 허브는 HTTP 포트만 쓴다(PM 결정). HTTPS 포트에서는 받지 않는다
                self.send_json(404, {"ok": False})
            elif path.startswith("/hub/"):
                self.hub(method, path)
            elif path.startswith("/api/"):
                self.api(method, path)
            elif method in ("GET", "HEAD"):
                self.static_file(path)
            else:
                self.send_json(405, {"ok": False})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return
        except Exception:
            log.exception("요청 처리 실패: %s %s", method, path)
            try:
                self.send_json(500, {"ok": False})
            except OSError:
                pass
            self.close_connection = True
            return
        # 본문을 읽지 않고 응답한 경우(거절 등): 작은 본문은 읽어 버려 연결을 깨끗이 닫는다.
        # 읽지 않은 채 닫으면 Windows 등에서 RST가 나가 상대가 응답을 못 읽을 수 있다.
        if not self._body_read and not self.close_connection:
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                n = -1
            if 0 < n <= 64 * 1024:
                try:
                    self.rfile.read(n)
                except OSError:
                    self.close_connection = True
            elif n != 0:
                self.close_connection = True

    # ---------- 허브 (IFH) ----------
    def hub(self, method: str, path: str):
        app = self.app
        if self.client_ip not in app.cfg.hub_allow:
            # 허용하지 않은 곳에서 온 허브 요청(같은 곳은 10분에 한 번만 남긴다)
            self.audit_once(("hub403",), 600, "hub_denied", path=path, ua=self.ua)
            app.hub_rejects.add(self.client_ip, "ip_not_allowed")
            return self.send_json(403, {"ok": False})
        app.hub_rejects.ok(self.client_ip, "ip_not_allowed")   # 허용 목록을 고친 뒤에는 경고를 지운다
        if path == "/hub/status" and method in ("GET", "HEAD"):
            # 허브가 5초마다 부른다. 정상 조회는 감사 로그에 남기지 않는다.
            # nonce: POST 에 쓸 1회용 값. 드라이버가 X-Hub-Nonce 를 보내면 응답에 서명한다
            # 기다리기(?wait=&since=): 서명이 맞으면 지문(rev)이 바뀌거나 시간이 다 될 때까지 답을 미룬다
            # wait_s: 실제로 적용한 기다림(초). 기다리지 않았으면 0. 이 필드가 있으면 기다리기를 지원하는 서버
            nonce = self.headers.get("X-Hub-Nonce")
            query = urllib.parse.urlsplit(self.path).query
            wait_s, result = self.hub_wait_params(path, query, nonce)
            if wait_s is None:
                return self.send_json(401, {"ok": False})
            if wait_s:
                if not app.hub_seen.add(nonce):
                    wait_s, result = 0, "replay"   # 같은 요청을 다시 보냄: 기다리지 않는다
                else:
                    result = app.state.hub_wait(self.hub_since, wait_s, HUB_WAITERS_MAX, self.client_ip)
                    if result not in ("changed", "timeout"):
                        wait_s = 0   # busy·superseded·stopping: 드라이버가 조회 주기 뒤에 다시 건다
            obj = {**app.state.hub_status(), "rtsp": app.rtsp_status(), "nonce": app.hub_nonces.issue(),
                   "wait_s": wait_s, **({"wait_result": result} if result else {})}
            if result in ("superseded", "stopping"):
                self.close_connection = True
            try:
                return self.send_hub(200, obj, "GET /hub/status", nonce)
            except OSError:
                self.close_connection = True   # 기다리는 사이 허브가 끊음
                return
        if path == "/hub/call-enable" and method == "POST":
            raw = self.read_body(1024)
            if raw is None:
                return
            nonce = self.hub_post_auth(path, raw)
            if nonce is False:
                return self.send_json(401, {"ok": False})
            try:
                body = json.loads(raw or b"null")
            except ValueError:
                body = None
            enabled = body.get("enabled") if isinstance(body, dict) else None
            if not isinstance(enabled, bool):
                return self.send_json(400, {"ok": False})
            app.state.set_call_enabled(enabled)
            self.audit("hub_call_enable", enabled=enabled, signed=nonce is not None)
            return self.send_hub(200, {"ok": True, "enabled": app.state.call_enabled,
                                       "call_allow_remaining_s": app.state.call_allow_remaining_s()},
                                 "POST /hub/call-enable", nonce)
        self.send_json(404, {"ok": False})

    def hub_sig(self, what: str, nonce: str, body: bytes) -> str:
        msg = f"{HUB_SIG_VERSION}\n{what}\n{nonce}\n".encode() + body
        return hmac.new(self.app.cfg.hub_token.encode(), msg, hashlib.sha256).hexdigest()

    def send_hub(self, status: int, obj, what: str, nonce: str | None):
        """허브 응답. nonce 가 형식에 맞으면 본문 바이트 그대로에 서명해 X-Hub-Sig 로 붙인다."""
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if nonce and HUB_NONCE.match(nonce) and self.app.cfg.hub_token:
            self.send_header("X-Hub-Sig", self.hub_sig(what, nonce, body))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def hub_wait_params(self, path: str, query: str, nonce: str | None) -> tuple[int | None, str | None]:
        """기다리기 쿼리 해석. (적용할 초, 바로 답한 까닭). 서명이 틀리면 (None, None) → 401.
        wait 가 0~25 정수가 아니거나 since 가 tag 형식이 아니면 기다리지 않는다(0). 서명이 없으면 기다리지 않는다(0).
        서명 대상은 보낸 그대로의 쿼리를 포함한 경로("GET /hub/status?wait=5&since=<tag>")"""
        q = urllib.parse.parse_qs(query, keep_blank_values=True)
        w, since = (q.get("wait") or [""])[0], (q.get("since") or [""])[0]
        if not (w.isdigit() and 0 < int(w) <= HUB_WAIT_MAX_S and HUB_TAG.match(since)):
            return 0, ("bad_query" if "wait" in q and w != "0" else None)
        if self.headers.get("X-Hub-Sig") is None:
            return 0, "unsigned"
        if not self.hub_get_auth(f"GET {path}?{query}", nonce):
            return None, None
        self.hub_since = since
        return int(w), None

    def hub_get_auth(self, what: str, nonce: str | None) -> bool:
        """허브 기다리기 요청의 서명 확인: X-Hub-Sig = HMAC(hub.token, "<판>\n<what>\n<허브 nonce>\n")(본문 없음).
        what 은 보낸 그대로의 쿼리를 포함한 경로. nonce 는 드라이버가 매번 새로 만든 값(RPi nonce 가 아님)"""
        app = self.app
        sig = self.headers.get("X-Hub-Sig")
        ok = (isinstance(nonce, str) and isinstance(sig, str) and bool(HUB_NONCE.match(nonce))
              and bool(app.cfg.hub_token) and hmac.compare_digest(self.hub_sig(what, nonce, b""), sig.strip().lower()))
        if ok:
            app.hub_rejects.ok(self.client_ip)
            return True
        self.audit_once(("hub_sig",), 60, "hub_sig_bad", path="/hub/status")
        app.hub_rejects.add(self.client_ip, "sig_bad")
        return False

    def hub_post_auth(self, path: str, raw: bytes):
        """허브 쓰기 요청 확인. 서명(X-Hub-Nonce + X-Hub-Sig)이면 그 nonce, 예전 방식(X-Hub-Token)이면 None,
        실패면 False. 예전 방식은 hub.require_sig = true 면 받지 않는다(토큰이 평문으로 오가므로)."""
        app = self.app
        nonce, sig = self.headers.get("X-Hub-Nonce"), self.headers.get("X-Hub-Sig")
        if sig is not None:
            ok = (isinstance(nonce, str) and HUB_NONCE.match(nonce) and bool(app.cfg.hub_token)
                  and hmac.compare_digest(self.hub_sig(f"POST {path}", nonce, raw), sig.strip().lower())
                  and app.hub_nonces.use(nonce))
            if ok:
                app.hub_rejects.ok(self.client_ip)
                return nonce
            self.audit_once(("hub_sig",), 60, "hub_sig_bad", path=path)
            # 서명은 맞고 nonce 만 지난 경우는 드라이버가 다시 하면 되므로 화면 경고에서 뺀다
            mac_ok = (isinstance(nonce, str) and HUB_NONCE.match(nonce) and bool(app.cfg.hub_token)
                      and hmac.compare_digest(self.hub_sig(f"POST {path}", nonce, raw), sig.strip().lower()))
            if not mac_ok:
                app.hub_rejects.add(self.client_ip, "sig_bad")
            return False
        # 토큰은 헤더로만 받는다. 쿼리 문자열의 토큰은 보지 않는다(SEC-05)
        token_ok = token_equal(self.headers.get("X-Hub-Token"), app.cfg.hub_token)
        if token_ok and not app.cfg.hub_require_sig:
            app.hub_rejects.ok(self.client_ip)
            return None
        self.audit_once(("hub401",), 60, "hub_token_bad", path=path)
        app.hub_rejects.add(self.client_ip, "unsigned" if token_ok else "token_bad")
        return False

    def cams(self) -> list[dict]:
        """공기계 목록(웹 고르기·상태용). name 은 RPi 설정 파일 값(없으면 id)."""
        # rot: 실제로 돌려 보일 각도, flip_h·flip_v: 좌우·상하 반전(격자 보기 칸마다 씀)
        # rec: 고화질 이벤트 녹화 중(격자 칸의 붉은 점). 감지 상황을 드러내므로 손님에게는 뺀다(GUEST_CAMS_KEYS 에 없음)
        # motion·sound: 이 공기계가 지금 감지 중인지(true/false, 유지 시간 hold_s). 영상 위 감지 배지용. 손님도 본다(GUEST_CAMS_KEYS)
        # battery·plugged: 영상 옆 배터리 표시(관리자만, GUEST_CAMS_KEYS 에 없음). 끊겼거나 모르면 null
        out = []
        for u in self.app.units.values():
            v = u.view.get(u.state.camera.info.get("upright_rotation"))
            det = self.app.state.cam_detecting(None if u is self.app.primary else u.id)
            out.append({"id": u.id, "name": u.name, "ok": u.state.camera.ok(), "call_accept": call_accepts(u.state.camera),
                        "rot": v["effective"], "flip_h": v["flip_h"], "flip_v": v["flip_v"],
                        "rec": u.state.camera.info.get("hq_recording") is True,
                        "motion": det["motion"], "sound": det["sound"],
                        **dict(zip(("battery", "plugged"), u.state.camera.battery()))})
        return out

    @property
    def cam_field(self) -> str | None:
        """감사 로그의 cam 필드. 첫 공기계면 남기지 않는다(1대 구성의 기록은 그대로)."""
        return None if self.unit is self.app.primary else self.unit.id

    # ---------- 웹 API (IFW) ----------
    def session_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            c = http.cookies.SimpleCookie(raw)
        except http.cookies.CookieError:
            return None
        m = c.get(COOKIE)
        return m.value if m else None

    def same_origin(self) -> bool:
        """쓰기 요청은 같은 출처에서 온 것만(SECR-12). Origin 이 없으면 Sec-Fetch-Site: same-origin 이어야 한다."""
        origin = self.headers.get("Origin")
        if origin is None:
            return self.headers.get("Sec-Fetch-Site") == "same-origin"
        return urllib.parse.urlsplit(origin).netloc == self.headers.get("Host")

    def api(self, method: str, path: str):
        app = self.app
        if method in ("POST", "PUT", "DELETE") and not self.same_origin():
            self.audit_once(("origin",), 600, "origin_denied", path=path, ua=self.ua)
            return self.send_json(403, {"ok": False})
        if path == "/api/login" and method == "POST":
            return self.login()
        why, info = app.sessions.parse(self.session_token())
        if why != "ok":
            # 로그인 없이 온 요청(none)과 만료·위조·로그아웃한 쿠키. 같은 곳·같은 이유는 10분에 한 번만
            self.audit_once(("session", why), 600, "no_session" if why == "none" else f"session_{why}",
                            path=path, ua=self.ua)
            return self.send_json(401, {"ok": False, "login": True})
        # 손님 모드: 역할은 서명된 쿠키 안의 값만 본다(쿼리·헤더·본문의 역할 값은 보지 않음).
        # 관리자 암호가 없으면 모두 손님. 관리자 시간이 지난 쿠키는 손님으로 본다
        self.sess = info
        self.admin_left_s = app.sessions.admin_left(info) if app.cfg.admin_password_hash else 0
        self.role = "admin" if self.admin_left_s > 0 else "guest"
        if info["role"] == "a" and self.role == "guest":
            self.audit_once(("admin_expired", info["nonce"]), 86400, "admin_expired", sid=self.sid)
        if (method, path) not in GUEST_API and self.role != "admin":
            where = re.sub(r"^(/api/(?:media|thumb)/).*", r"\1*", path)[:80]
            self.audit_once(("role_denied", self.sid, method, where), 600, "role_denied", sid=self.sid,
                            method=method, path=where)
            return self.send_json(403, {"ok": False, "elevate": True, "admin_set": bool(app.cfg.admin_password_hash),
                                        "error": "관리자 암호가 필요합니다"})
        if path == "/api/elevate" and method == "POST":
            return self.elevate()
        if path == "/api/demote" and method == "POST":
            return self.demote()
        # 공기계 고르기(cam 인자, 모든 API). 없으면 첫 공기계
        cid = self.query.get("cam", [None])[0]
        self.unit = app.unit(cid)
        if self.unit is None:
            return self.send_json(404, {"ok": False, "error": "unknown_cam"})
        if path == "/api/cams" and method == "GET":
            cams = self.cams() if self.role == "admin" else [{k: c[k] for k in GUEST_CAMS_KEYS} for c in self.cams()]
            return self.send_json(200, {"cams": cams})
        if path == "/api/logout" and method == "POST":
            self.audit("logout", sid=self.sid)
            app.sessions.revoke(self.session_token())
            return self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie("", 0)})
        if path == "/api/logout-others" and method == "POST":
            # 다른 기기 모두 로그아웃(잃어버린 스마트폰 등, SECR-07). 이 기기는 새 쿠키로 계속 쓴다
            self.read_body(1024)
            app.sessions.rotate()
            # 이 기기는 지금 역할(관리자)과 관리자 만료를 그대로 이어 쓴다
            token = app.sessions.create("a", info["admin_until"], info["exp"])
            self.audit("logout_others", sid=session_id(token), ua=self.ua)
            log.warning("다른 기기 모두 로그아웃")
            return self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie(token, app.sessions.max_age)})
        if path == "/api/audit/download" and method == "GET":
            return self.audit_download()
        if path == "/api/audit/days" and method == "GET":
            return self.send_json(200, {"days": app.audit.days(), "tail": app.audit.tail()})
        if path == "/api/audit" and method == "GET":
            out = {"items": app.audit.recent(self._int_q("limit") or 100), "stored": app.audit.dir is not None,
                   "write_ok": app.audit.write_ok, "tail": app.audit.tail()}
            if self.query.get("verify", [""])[0] == "1":
                out["chain"] = app.audit.verify()
            return self.send_json(200, out)
        if path == "/api/state" and method in ("GET", "HEAD"):
            # view: 웹 보기 설정(VIEW-10). 1초마다 읽으므로 다른 시청자가 바꿔도 곧 같아진다
            # camera·view·ota·cam_reject 는 고른 공기계(cam), 감지·허브·영상통화 허용은 전체를 합친 값
            u = self.unit
            st = app.state.web_status(u.state.camera)
            view = u.view.get(st["camera"].get("upright_rotation"))
            role = {"role": self.role, "admin_left_s": self.admin_left_s,
                    "admin_set": bool(app.cfg.admin_password_hash)}
            if self.role != "admin":
                role["admin_lock_s"] = app.admin_limiter.remaining(self.client_ip)   # 관리자 시도 잠김(화면 표시)
            if self.role != "admin":
                # 손님: 실시간 보기에 필요한 값만. 감지 기록(재실 추정)·배터리·앱·기종·OTA·허브·통화 허용·거절 정보는 뺀다.
                # 지금의 움직임·소리(cams[].motion·sound)와 호흡 표시(breath, 손님용 필드만)는 보인다(사용자 결정 2026-12-30)
                return self.send_json(200, {
                    **role, "cam": u.id, "view": view, "web_build": app.web_build, "camera_ok": st["camera_ok"],
                    "cams": [{k: c[k] for k in GUEST_CAMS_KEYS} for c in self.cams()],
                    "breath": breath_guest_view(u.state.camera.breath.view()),
                    "camera": guest_camera(st["camera"])})
            # breath: 호흡수 추정(참고용). 앱이 보낸 적 없으면 null. 5초 넘게 새 값이 없으면 OFFLINE
            return self.send_json(200, {**st, **role, "cam": u.id, "cams": self.cams(), "call_ok": u.call_ok(app.state),
                                        "breath": u.state.camera.breath.view(),
                                        # 형식이 틀려 버린 호흡 메시지 수(BRS-03, 관리자만. 값은 남기지 않음)
                                        "breath_dropped": u.state.camera.breath.dropped,
                                        "view": view, "ota": u.ota.web_status(st["camera"]), "web_build": app.web_build,
                                        "cam_reject": u.cam.reject_info(),
                                        # 줌·렌즈를 바꿔 측정 영역을 옮기지 못했으면 그 까닭(관리자만, 다시 그려 달라는 안내)
                                        "roi_follow": u.roi.view(),
                                        "hub_reject": app.hub_rejects.info()})
        if path == "/api/diag" and method == "POST":
            return self.web_diag()
        if path == "/api/view":
            upright = self.unit.state.camera.info.get("upright_rotation")
            if method == "GET":
                return self.send_json(200, self.unit.view.get(upright))
            if method == "PUT":
                body = self.read_json(1024)
                if body is None:
                    return
                # 보낸 값만 바꾼다(회전만 보내는 예전 웹도 그대로 동작)
                keys = ("rotation", "flip_h", "flip_v")
                sent = {k: body[k] for k in keys if k in body} if isinstance(body, dict) else {}
                out = self.unit.view.set(upright=upright, **sent) if sent else None
                if out is None:
                    return self.send_json(400, {"ok": False, "error": "회전은 auto, 0, 90, 180, 270 중 하나, "
                                                "반전(flip_h, flip_v)은 true 또는 false 입니다"})
                log.info("화면 회전%s %s, 좌우 반전 %s, 상하 반전 %s", self.unit.cam.label,
                         "자동" if out["rotation"] == "auto" else f"{out['rotation']}°",
                         "켬" if out["flip_h"] else "끔", "켬" if out["flip_v"] else "끔")
                self.audit("view_change", sid=self.sid, rotation=out["rotation"], flip_h=out["flip_h"],
                           flip_v=out["flip_v"], cam=self.cam_field)
                return self.send_json(200, out)
        if path == "/api/system" and method == "GET":
            return self.send_json(200, {**sysinfo.snapshot(), **app.version, "tls": app.tls_info})
        if path == "/api/ca.crt" and method == "GET":
            return self.ca_cert()
        if path == "/api/timeline" and method == "GET":
            return self.timeline()
        if path == "/api/config":
            if method == "GET":
                return self.cam_json("GET", "/config")
            if method == "PUT":
                body = self.read_json(64 * 1024)
                if body is None:
                    return
                return self.put_config(body)
        if path == "/api/lenses" and method == "GET":
            # 공기계가 실제로 쓸 수 있는 렌즈 목록(기종마다 다름). 고른 값은 /api/config 의 lens_id·zoom 으로 보낸다
            return self.cam_json("GET", "/lenses")
        if path.startswith("/api/media/") and method in ("GET", "HEAD"):
            mid = path[len("/api/media/"):]
            if MEDIA_ID.match(mid):
                # 재생은 구간 요청이 여러 번 온다. 같은 세션·같은 파일은 30분에 한 번만 남긴다
                self.audit_once(("media", self.sid, self.unit.id, mid), 1800, "rec_view", sid=self.sid, id=mid,
                                cam=self.cam_field)
            return self.media(f"/recordings/{mid}.mp4", mid)
        if path.startswith("/api/thumb/") and method == "GET":
            mid = path[len("/api/thumb/"):]
            if MEDIA_ID.match(mid):
                # 썸네일은 한꺼번에 많이 온다. 세션마다 30분에 한 번만 남긴다
                self.audit_once(("thumb", self.sid, self.unit.id), 1800, "thumb_view", sid=self.sid, id=mid,
                                cam=self.cam_field)
            return self.media(f"/recordings/{mid}/thumb.jpg", mid)
        if path == "/api/live" and method == "GET":
            return self.live_stream()
        if path == "/api/call/offer" and method == "POST":
            return self.call_offer()
        if path == "/api/call/hangup" and method == "POST":
            self.read_body(1024)
            if self.role != "admin" and self.sess["nonce"] != app.call_nonce:
                # 손님은 자기 세션이 건 통화만 끊는다(관리자 시간이 통화 중에 끝난 경우)
                return self.send_json(403, {"ok": False, "elevate": True, "error": "관리자 암호가 필요합니다"})
            if "cam" not in self.query and app.call_cam in app.units:
                self.unit = app.units[app.call_cam]   # cam 을 주지 않으면 마지막으로 통화를 건 공기계
            self.audit("call_hangup", sid=self.sid, cam=self.cam_field)
            return self.cam_json("POST", "/call/hangup", {})
        self.send_json(404, {"ok": False})

    def cookie(self, value: str, max_age: int) -> str:
        parts = [f"{COOKIE}={value}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
        if self.is_tls:
            parts.append("Secure")
        return "; ".join(parts)

    def login(self):
        app = self.app
        ip = self.client_ip
        body = self.read_json(4096)
        if body is None:
            return
        t0 = time.monotonic()
        # 차단 확인·비밀번호 확인(scrypt)·실패 기록을 한 번에 하나씩 한다(동시 요청이 차단을 건너뛰지 못하게)
        with app.login_lock:
            why = app.limiter.blocked(ip)
            if why is None:
                pw = body.get("password")
                ok = isinstance(pw, str) and bool(app.cfg.password_hash) and verify_password(pw, app.cfg.password_hash)
                if ok:
                    app.limiter.succeeded(ip)
                else:
                    app.limiter.failed(ip)
        if why is not None:
            if why == "global":
                log.warning("로그인 실패가 너무 많아 잠시 모든 로그인을 막습니다(마지막 시도 %s)", ip)
            self.audit_once(("login429", why), 60, "login_blocked", why=why, ua=self.ua)
            return self.send_json(429, {"ok": False, "error": "잠시 뒤에 다시 시도하세요"})
        if not ok:
            log.warning("로그인 실패: %s", ip)
            # 입력한 비밀번호는 남기지 않는다
            self.audit("login_fail", ua=self.ua, ms_taken=int((time.monotonic() - t0) * 1000))
            return self.send_json(401, {"ok": False, "error": "비밀번호가 맞지 않습니다"})
        token = app.sessions.create()
        self.audit("login_ok", sid=session_id(token), ua=self.ua, role="guest")
        self.warm_live()
        self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie(token, app.sessions.max_age)})

    def elevate(self):
        """관리자로 올리기(손님 모드). 유효한 손님 세션에서만. 성공하면 새 nonce 의 관리자 쿠키를 주고
        이전 쿠키는 무효로 한다(세션 고정 방지). 관리자 시간은 ADMIN_S(절대)."""
        app = self.app
        ip = self.client_ip
        body = self.read_json(4096)
        if body is None:
            return
        old = self.session_token()
        if self.role == "admin":
            return self.send_json(200, {"ok": True, "admin_left_s": self.admin_left_s})
        if not app.cfg.admin_password_hash:
            log.warning("관리자 암호가 없어 관리자로 올릴 수 없습니다(set-admin-password.sh)")
            self.audit_once(("elevate_unset",), 600, "elevate_fail", sid=self.sid, why="unset", ua=self.ua)
            return self.send_json(403, {"ok": False, "admin_set": False, "error": "관리자 암호가 정해지지 않았습니다"})
        nonce = self.sess["nonce"]
        fails = 0
        before = app.admin_limiter.failures(ip)   # 이 주소의 직전 연속 실패 횟수(맞혀 낸 흔적, 감사 로그)
        with app.login_lock:   # 로그인과 같은 잠금: scrypt 는 한 번에 하나만
            why = app.admin_limiter.blocked(ip)
            if why is None:
                pw = body.get("password")
                ok = isinstance(pw, str) and 0 < len(pw) <= 1024 and verify_password(pw, app.cfg.admin_password_hash)
                if ok:
                    app.admin_limiter.succeeded(ip)
                    app.admin_fails.pop(nonce, None)
                else:
                    app.admin_limiter.failed(ip)
                    if len(app.admin_fails) > 1000:
                        app.admin_fails.clear()
                    fails = app.admin_fails[nonce] = app.admin_fails.get(nonce, 0) + 1
        if why is not None:
            left = app.admin_limiter.remaining(ip)
            if self.app.audit.once(("admin_lock_log", ip, why), 60):
                log.warning("관리자 암호 시도 잠김(%s, %d초 남음): %s", "전체" if why == "global" else "IP", left, ip)
            self.audit_once(("elevate429", why), 60, "elevate_blocked", sid=self.sid, why=f"locked_{why}",
                            lock_s=left, ua=self.ua)
            return self.send_json(429, {"ok": False, "lock_s": left, "error": "잠시 뒤에 다시 시도하세요"})
        if not ok:
            log.warning("관리자 암호 틀림: %s", ip)
            self.audit("elevate_fail", sid=self.sid, why="wrong", fails=fails, ua=self.ua)
            if fails >= ADMIN_SESSION_FAILS:
                app.sessions.revoke(old)
                app.admin_fails.pop(nonce, None)
                self.audit("elevate_session_revoked", sid=self.sid, why="locked_session", fails=fails, ua=self.ua)
                return self.send_json(401, {"ok": False, "login": True, "why": "admin_wrong",
                                            "error": "관리자 암호가 틀려 로그아웃되었습니다"},
                                      {"Set-Cookie": self.cookie("", 0)})
            return self.send_json(403, {"ok": False, "error": "관리자 암호가 맞지 않습니다",
                                        "left": ADMIN_SESSION_FAILS - fails})
        until = int(app.sessions.clock()) + ADMIN_S
        token = app.sessions.create("a", until, self.sess["exp"])
        app.sessions.revoke(old)
        self.audit("elevate_ok", sid=self.sid, new_sid=session_id(token), fails=before, ua=self.ua)
        log.info("관리자로 올림: %s", ip)
        self.send_json(200, {"ok": True, "admin_left_s": ADMIN_S},
                       {"Set-Cookie": self.cookie(token, max(0, self.sess["exp"] - int(app.sessions.clock())))})

    def demote(self):
        """손님으로 내리기. 새 손님 쿠키를 주고 관리자 쿠키는 무효로 한다."""
        app = self.app
        self.read_body(1024)
        if self.sess["role"] != "a":
            return self.send_json(200, {"ok": True})
        old = self.session_token()
        token = app.sessions.create("g", 0, self.sess["exp"])
        app.sessions.revoke(old)
        self.audit("demote", sid=self.sid, new_sid=session_id(token))
        self.send_json(200, {"ok": True},
                       {"Set-Cookie": self.cookie(token, max(0, self.sess["exp"] - int(app.sessions.clock())))})

    def warm_live(self):
        """웹 화면이 곧 실시간 영상(기본 저화질)을 요청한다. 공기계 연결을 미리 시작한다(첫 화면 단축)."""
        relay = self.app.live.get("lq")
        if relay is not None:
            relay.warm()

    def web_diag(self):
        """웹 화면이 보낸 첫 화면 진단(단계별 시간, video 이벤트, 브라우저 종류)을 INFO 로그에 한 줄로 남긴다.
        로그인한 화면만 보낸다. 크기·횟수를 제한하고, 제어 문자는 지운다."""
        body = self.read_json(DIAG_MAX_BYTES)
        if body is None:
            return
        now = time.monotonic()
        with self.app.diag_lock:
            times = [t for t in self.app.diag_times if now - t < DIAG_WINDOW_S]
            ok = len(times) < DIAG_MAX_PER_WINDOW
            if ok:
                times.append(now)
            self.app.diag_times = times
        if ok:
            # 중계가 본 트랙 시각(영상·소리 싱크 확인)을 같이 남긴다
            body["relay"] = {q: r.av_info() for q, r in self.app.live.items() if r.av}
            text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            text = re.sub(r"[\x00-\x1f\x7f]", " ", text)[:DIAG_LOG_CHARS]
            log.info("웹 진단: %s", text)
        self.send_json(200, {"ok": True})

    def put_config(self, body: dict):
        """설정 바꾸기(IFC-07 중계). 줌·렌즈를 바꾸면 호흡 측정 영역도 같은 요청에 넣어 같은 자리를 가리키게 한다(roifollow)."""
        u = self.unit
        with u.roi.lock:   # 읽기 → 계산 → 보내기 → 기억을 한 번에 하나씩(관리자 둘이 동시에 바꿔도 기억이 엇갈리지 않게)
            before = self.config_now()
            plan = u.roi.plan(before, body)
            send = body
            if plan and plan["changed"]:
                send = {**body, "breath_roi": plan["roi"]}
                if "version" not in send and isinstance(before.get("version"), int):
                    send["version"] = before["version"]   # 영역을 계산한 설정 그대로일 때만 받게
            status, obj = self.cam_call("PUT", "/config", send)
            follow = None
            if status == 200 and isinstance(obj, dict):
                # 측정 조건을 바꿈: 지난 호흡수(회색 숫자)를 바로 지운다. 같은 값을 다시 보낸 것은 바뀐 것이 아님
                if any(k in send and send[k] != (before or {}).get(k) for k in BREATH_RESET_KEYS):
                    u.state.camera.breath.forget_bpm()
                if "breath_roi" in body:
                    u.roi.drawn(obj.get("breath_roi"), obj)   # 새로 그림(또는 지움): 기억을 바꾼다
                elif plan:
                    obj, follow = self.follow_zoom(plan, obj)
            self.cam_reply(status, {**obj, "roi_follow": follow} if follow else obj)
        if status == 200:
            self.unit.events.refresh_status()   # 바뀐 값(소리 녹음 등)을 화면과 기록에 바로 반영
        extra = {"roi_follow": follow["result"]} if follow else {}
        self.audit("config_change", sid=self.sid, keys=sorted(k for k in send if k != "version")[:40],
                   changes=config_changes(before, send), result=status, cam=self.cam_field, **extra)

    def follow_zoom(self, plan: dict, obj: dict) -> tuple[dict, dict]:
        """줌·렌즈를 바꾼 뒤. 공기계가 실제로 받아들인 줌이 계산에 쓴 줌과 다르면(범위로 잘림) 그 줌으로 다시 계산해
        영역만 한 번 더 보낸다. 돌려주는 값: (공기계 설정, 웹에 알릴 결과 {result: moved·kept·redraw, reason})."""
        u, base = self.unit, plan["base"]
        got = obj.get("zoom")
        if plan["reason"] != "lens" and isinstance(got, (int, float)) and not isinstance(got, bool) \
                and plan["zoom"] is not None and abs(got - plan["zoom"]) > 1e-9 and got > 0:
            log.info("측정 영역%s: 공기계가 줌을 %s배로 받아 그 값으로 다시 맞춤(요청 %s배)", u.cam.label, got, plan["zoom"])
            k_roi, reason = (list(base["roi"]), None) if got == base["zoom"] else scale_roi(base["roi"], got / base["zoom"])
            plan = {**plan, "roi": k_roi, "reason": reason, "zoom": float(got)}
            if not same_roi(k_roi, obj.get("breath_roi")):
                try:
                    s2, o2 = u.cam.json("PUT", "/config", None, {"version": obj.get("version"), "breath_roi": k_roi})
                except CameraUnavailable:
                    s2, o2 = 502, None
                if s2 == 200 and isinstance(o2, dict):
                    obj = o2
                else:
                    log.warning("측정 영역%s: 잘린 줌에 맞춘 영역을 보내지 못했습니다(공기계 응답 %s)", u.cam.label, s2)
        u.roi.applied(plan, obj)
        if plan["reason"]:
            log.info("측정 영역%s: 옮기지 못해 비움, 다시 그려야 함(%s)", u.cam.label, plan["reason"])
            return obj, {"result": "redraw", "reason": plan["reason"]}
        if plan["changed"] or not same_roi(plan["roi"], obj.get("breath_roi")):
            log.info("측정 영역%s: 줌 %s배 기준 영역을 %s배에 맞춰 옮김", u.cam.label, base["zoom"], plan["zoom"])
            return obj, {"result": "moved", "reason": None}
        return obj, {"result": "kept", "reason": None}

    def config_now(self) -> dict | None:
        """설정 변경 기록용: 바꾸기 전 공기계 설정. 못 읽으면 None."""
        try:
            status, obj = self.unit.cam.json("GET", "/config", None, None)
        except CameraUnavailable:
            return None
        return obj if status == 200 and isinstance(obj, dict) else None

    def audit_download(self):
        """감사 로그를 jsonl 로 내려준다(사용자가 PC에 따로 보관, SEC-09). ?day=YYYY-MM-DD 면 그날만, 없으면 전부.
        파일을 통째로 지우거나 끝을 잘라 낸 것은 해시 체인으로 못 막으므로 사본이 대조 기준이 된다."""
        day = self.query.get("day", [None])[0]
        if day is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return self.send_json(400, {"ok": False})
        files = self.app.audit.files(day)
        if day is not None and not files:
            return self.send_json(404, {"ok": False})
        self.audit("audit_download", sid=self.sid, day=day, files=len(files))
        last = next((d for d in self.app.audit.days() if d["day"] == day), None) if day else None
        sizes = []
        for f in files:
            try:
                sizes.append(f.stat().st_size)
            except OSError:
                sizes.append(None)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        name = f"homecam-audit-{day}" if day else f"homecam-audit-all-{time.strftime('%Y-%m-%d')}"
        self.send_header("Content-Disposition", f'attachment; filename="{name}.jsonl"')
        if last and last.get("last_h"):
            # 그날 마지막 번호·해시. 사본의 마지막 줄과 같아야 한다(따로 적어 두면 나중에 대조)
            self.send_header("X-Audit-Last-Seq", str(last.get("last_seq")))
            self.send_header("X-Audit-Last-Hash", str(last["last_h"]))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.stream_timeout()
        for f, size in zip(files, sizes):
            if size is None:
                continue
            try:
                with open(f, "rb") as fh:
                    left = size     # 지금 크기까지만(쓰는 중인 오늘 파일)
                    while left > 0:
                        chunk = fh.read(min(64 * 1024, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except OSError:
                continue

    def cam_json(self, method: str, cam_path: str, body=None, params=None):
        status, obj = self.cam_call(method, cam_path, body, params)
        return self.cam_reply(status, obj)

    def cam_call(self, method: str, cam_path: str, body=None, params=None) -> tuple[int, object]:
        """공기계 요청. 연결하지 못하면 (0, None)."""
        try:
            return self.unit.cam.json(method, cam_path, params, body)
        except CameraUnavailable:
            return 0, None

    def cam_reply(self, status: int, obj) -> int:
        """공기계 응답을 웹에 그대로(오류는 정해진 모양으로) 보낸다. 웹에 보낸 상태 코드를 돌려준다."""
        if status == 0:
            self.send_json(502, {"ok": False, "error": "공기계에 연결할 수 없습니다"})
            return 502
        if status >= 400:
            err = {"ok": False, "error": "공기계가 요청을 거절했습니다"}
            code = obj.get("error") if isinstance(obj, dict) else None
            if isinstance(code, str) and re.fullmatch(r"[a-z_:]{1,64}", code):
                err["code"] = code   # 공기계 오류 코드(IFC 2장). 형식이 맞을 때만 넘긴다
            # 503(공기계가 아직 준비 중, 예: lenses_not_ready)은 그대로, 다른 5xx는 502
            out = 502 if status >= 500 and status != 503 else status
            self.send_json(out, err)
            return out
        self.send_json(200, obj)
        return 200

    def _int_q(self, name: str) -> int | None:
        try:
            return int(self.query.get(name, [""])[0])
        except ValueError:
            return None

    def timeline(self):
        frm, to = self._int_q("from"), self._int_q("to")
        if frm is None or to is None or not 0 < to - frm <= MAX_TIMELINE_SPAN_MS:
            return self.send_json(400, {"ok": False})
        # 타임라인은 화면이 자주 다시 묻는다. 세션·기간(시 단위)마다 10분에 한 번만 남긴다
        self.audit_once(("timeline", self.sid, self.unit.id, frm // 3_600_000, to // 3_600_000), 600, "timeline_view",
                        sid=self.sid, frm=frm, to=to, cam=self.cam_field)
        cam = self.unit.cam
        try:
            s1, lq = cam.json("GET", "/recordings", {"q": "lq", "from": frm, "to": to})
            s2, hq = cam.json("GET", "/recordings", {"q": "hq", "from": frm, "to": to})
        except CameraUnavailable as e:
            # 원인을 남긴다(연결 거부·시간 초과 등). 웹은 실패하면 간격을 늘려 다시 묻는다
            log.info("타임라인 실패: %s", e)
            return self.send_json(502, {"ok": False, "error": "공기계에 연결할 수 없습니다"})
        if s1 != 200 or s2 != 200:
            log.info("타임라인 실패: 공기계 응답 상태 lq=%s hq=%s", s1, s2)
            return self.send_json(502, {"ok": False, "error": "공기계 응답 오류"})
        self.send_json(200, {
            "from": frm, "to": to,
            "segments": [{k: x.get(k) for k in SEGMENT_KEYS} for x in _items(lq)],
            # 고화질 = 이벤트 하나에 파일 하나. 타임라인의 꺾쇠로 그린다(VIEW-04)
            "events": [{"id": x.get("id"), "event_id": x.get("event_id"),
                        "kinds": x.get("triggers") or x.get("kinds") or [],
                        "start_ms": x.get("start_ms"), "end_ms": x.get("end_ms"), "hq_id": x.get("id")}
                       for x in _items(hq)],
            # 소리 녹음이 꺼져 있던 구간(RPi가 공기계 상태로 기록, end_ms null = 지금도 꺼짐)
            "audio_off": self.unit.audio_log.off_ranges(frm, to),
        })

    def media(self, cam_path: str, media_id: str):
        """녹화 구간을 공기계에서 받아 그대로 흘려보낸다. RPi에 저장하지 않는다(REC-07)."""
        if not MEDIA_ID.match(media_id):
            return self.send_json(400, {"ok": False})
        headers = {}
        if self.headers.get("Range"):
            headers["Range"] = self.headers["Range"]
        try:
            resp = self.unit.cam.request(self.command, cam_path, headers=headers, timeout=10)
        except CameraUnavailable:
            return self.send_json(502, {"ok": False, "error": "공기계에 연결할 수 없습니다"})
        conn = resp._homecam_conn
        try:
            if resp.status not in (200, 206):
                resp.read(65536)
                return self.send_json(404 if resp.status == 404 else 502, {"ok": False})
            self.send_response(resp.status)
            for h in PASS_MEDIA_HEADERS:
                v = resp.getheader(h)
                if v:
                    self.send_header(h, v)
            length_known = resp.getheader("Content-Length") is not None
            if not length_known:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.send_header("Cache-Control", "private, no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            self.stream_timeout()
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        finally:
            conn.close()

    # ---------- 실시간 영상: fMP4 중계 (IFC-01 → IFW-01) ----------
    def live_stream(self):
        q = self.query.get("q", ["lq"])[0]
        # agg: 조각을 모아 쓰는 간격(ms, 0~500). 격자 보기가 쓴다. 지연이 그만큼 늘 수 있다
        agg = min(max(self._int_q("agg") or 0, 0), 500) / 1000
        relay = self.unit.live.get(q)
        if relay is None:
            return self.send_json(400, {"ok": False})
        # 웹 "진짜 전체 화면": rot(0·90·180·270)·fh·fv(0/1)를 주면 이 시청 연결의 init 행렬에 회전·반전을 넣어 보낸다
        # (live.orient_init). 넣었으면 X-Homecam-Rot 로 알리고 X-Homecam-Size 로 돌리기 전 크기를 알린다(웹이 브라우저가
        # 행렬을 따랐는지 맞춰 봄). 못 넣으면(공기계 행렬이 이미 돌아감) 원본 그대로 보낸다
        orient = None
        if "rot" in self.query:
            r = self._int_q("rot")
            if r not in (0, 90, 180, 270):
                return self.send_json(400, {"ok": False, "error": "bad_rot"})
            orient = (r, self.query.get("fh", ["0"])[0] == "1", self.query.get("fv", ["0"])[0] == "1")
        viewer = relay.join()
        reason = "브라우저가 끊음"
        started = None
        try:
            if not viewer.ready.wait(8) or viewer.closed or not viewer.mime:
                reason = "준비 안 됨(공기계 영상 없음)"
                # 503: 8초 안에 공기계 영상(init)이 오지 않았거나, 그 전에 공기계 연결이 끊겼다
                log.info("실시간 영상(%s) 준비 안 됨: 공기계 영상을 받지 못함(%s)", q,
                         "공기계 연결됨" if relay.connected else "공기계 연결 안 됨")
                return self.send_json(503, {"ok": False, "error": "실시간 영상이 없습니다"})
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("X-Homecam-Mime", viewer.mime)
            first = None
            if orient:
                # init 은 join 때(또는 처음 올 때) 맨 앞에 들어 있다. 헤더에 결과를 실으려고 먼저 하나 꺼내 고친다
                try:
                    first = viewer.take(timeout=8)
                except Exception:
                    first = None
                if first is not None and live.is_init(first):
                    fixed = live.orient_init(first, *orient)
                    if fixed is not None:
                        size = live.track_size(first)
                        first = fixed
                        self.send_header("X-Homecam-Rot", "%d,%d,%d" % (orient[0], orient[1], orient[2]))
                        if size:
                            self.send_header("X-Homecam-Size", "%d,%d" % size)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.stream_timeout()
            started = time.monotonic()
            self.audit("live_start", sid=self.sid, q=q, cam=self.cam_field)
            ended = False
            while not ended:
                if first is not None:
                    item, first = first, None
                else:
                    try:
                        item = viewer.take(timeout=15)
                    except Exception:
                        reason = "15초 동안 영상 조각 없음"
                        break
                    if orient and item is not None and live.is_init(item):
                        # 공기계가 다시 연결해 init 이 새로 오면 같은 회전을 넣는다(못 넣으면 원본: 웹은 다음 연결 때 CSS 로)
                        item = live.orient_init(item, *orient) or item
                if item is None:
                    reason = "서버가 끊음"
                    break
                if agg:
                    # 조각 모아 쓰기(격자 보기): agg 초 동안 온 조각을 한 번에 쓴다(쓰기·TLS 레코드 수를 줄임)
                    parts, until = [item], time.monotonic() + agg
                    while (left := until - time.monotonic()) > 0:
                        try:
                            nxt = viewer.take(timeout=left)
                        except Exception:
                            break
                        if nxt is None:
                            reason, ended = "서버가 끊음", True
                            break
                        parts.append(nxt)
                    item = b"".join(parts)
                try:
                    self.wfile.write(item)
                    self.wfile.flush()
                except OSError:
                    # 브라우저가 연결을 닫았다(탭 숨김·화질 바꾸기·새로고침 등). 오류가 아니다
                    self.close_connection = True
                    break
                viewer.sent += len(item)
        finally:
            relay.leave(viewer, reason)
            if started is not None:
                self.audit("live_end", sid=self.sid, q=q, secs=round(time.monotonic() - started),
                           bytes=viewer.sent, reason=reason, cam=self.cam_field)

    # ---------- 영상통화 시그널링 전달 (IFV-01) ----------
    def call_offer(self):
        body = self.read_json(64 * 1024)
        if body is None:
            return
        if not self.app.state.call_enabled:
            # 공기계도 막지만 RPi에서 먼저 막는다(VIEW-08)
            return self.send_json(403, {"ok": False, "error": "영상통화가 허용되어 있지 않습니다"})
        if not call_accepts(self.unit.state.camera):
            return self.send_json(403, {"ok": False, "error": "이 공기계는 통화 받기가 꺼져 있습니다", "code": "call_not_accepted"})
        sdp = body.get("sdp")
        if not isinstance(sdp, str) or len(sdp) > 60_000:
            return self.send_json(400, {"ok": False})
        self.app.call_cam = self.unit.id
        self.app.call_nonce = self.sess["nonce"]
        status = self.cam_json("POST", "/call/offer", {"sdp": sdp})
        self.audit("call_start", sid=self.sid, result=status, cam=self.cam_field)

    # ---------- CA 인증서 내려받기(로그인 뒤에만) ----------
    def ca_cert(self):
        path = self.app.cfg.tls_ca_file
        if not self.app.cfg.tls_enabled or not path:
            return self.send_json(404, {"ok": False})
        try:
            body = Path(path).read_bytes()
        except OSError:
            return self.send_json(404, {"ok": False})
        if b"PRIVATE KEY" in body or b"-----BEGIN CERTIFICATE-----" not in body:
            log.error("tls.ca_file 이 인증서가 아닙니다. 내려주지 않습니다")
            return self.send_json(500, {"ok": False})
        self.audit("ca_download", sid=self.sid)
        self.send_bytes(200, body, "application/x-x509-ca-cert", {
            "Content-Disposition": 'attachment; filename="homecam-ca.crt"',
            "Cache-Control": "no-store",
        })

    # ---------- 정적 파일 ----------
    def static_file(self, path: str):
        name = {"/": "index.html", "/login": "login.html"}.get(path, path.lstrip("/"))
        item = self.app.static.get(name)
        if item is None:
            return self.send_json(404, {"ok": False})
        body, ctype = item
        if name == "index.html" and self.command == "GET" and self.app.sessions.valid(self.session_token()):
            self.warm_live()
        self.send_bytes(200, body, ctype, {
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
                                       "style-src 'self'; script-src 'self'; frame-ancestors 'none'",
        })


class Server(ThreadingHTTPServer):
    """HTTP 서버. tls_ctx 가 있으면 HTTPS 서버.

    TLS 핸드셰이크는 요청마다 만든 스레드 안에서 한다(느린 상대가 다른 접속을 막지 않게).
    """
    daemon_threads = True
    allow_reuse_address = True
    tls_ctx: ssl.SSLContext | None = None
    audit: AuditLog | None = None

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._conn_lock = threading.Lock()
        self._conns: dict[str, int] = {}
        self._nconn = 0
        self._deadlines: dict = {}        # 소켓 → 마감 시각(요청 머리·본문)
        threading.Thread(target=self._reaper, name="deadline", daemon=True).start()

    # ---------- 동시 연결 상한(SECR-05) ----------
    def process_request(self, request, client_address):
        ip = norm_ip(client_address[0])
        with self._conn_lock:
            over = self._nconn >= MAX_CONNECTIONS or self._conns.get(ip, 0) >= MAX_CONNECTIONS_PER_IP
            if not over:
                self._nconn += 1
                self._conns[ip] = self._conns.get(ip, 0) + 1
        if over:
            log.warning("동시 연결이 너무 많아 끊음: %s", ip)
            if self.audit and self.audit.once(("conn_limit", ip), 600):
                self.audit.write("conn_limit", ip, port="web" if self.tls_ctx else "hub")
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._release(ip)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(norm_ip(client_address[0]))

    def _release(self, ip: str):
        with self._conn_lock:
            self._nconn -= 1
            n = self._conns.get(ip, 0) - 1
            if n > 0:
                self._conns[ip] = n
            else:
                self._conns.pop(ip, None)

    # ---------- 요청 머리·본문 마감 시각 ----------
    def deadline_set(self, sock, secs: float):
        with self._conn_lock:
            self._deadlines[sock] = time.monotonic() + secs

    def deadline_clear(self, sock):
        with self._conn_lock:
            self._deadlines.pop(sock, None)

    def _reaper(self):
        while True:
            time.sleep(1)
            now = time.monotonic()
            with self._conn_lock:
                late = [s for s, t in self._deadlines.items() if t <= now]
                for s in late:
                    self._deadlines.pop(s, None)
            for s in late:
                try:
                    socket.socket.shutdown(s, socket.SHUT_RDWR)   # 막힌 읽기를 풀어 스레드를 끝낸다
                except OSError:
                    pass

    def finish_request(self, request, client_address):
        if self.tls_ctx is None:
            return super().finish_request(request, client_address)
        try:
            request.settimeout(TLS_HANDSHAKE_TIMEOUT_S)
            first = request.recv(1, socket.MSG_PEEK)
        except OSError:
            self.shutdown_request(request)
            return
        if first != b"\x16":
            # TLS ClientHello 가 아니다. 주소창에 "주소:8443"만 치면 브라우저가 http 로 붙는다.
            # 연결을 그냥 끊으면 ERR_CONNECTION_RESET 이므로 https 로 보내 준다(빈 연결은 그냥 닫음)
            try:
                if first:
                    self.plain_redirect(request)
            finally:
                self.shutdown_request(request)
            return
        try:
            tls = self.tls_ctx.wrap_socket(request, server_side=True)
            # 시간 제한은 처리기(Handler.timeout)가 다시 건다. 없애지 않는다(SECR-05)
        except (OSError, ssl.SSLError):
            self.shutdown_request(request)
            return
        # 감싼 소켓은 원래 소켓과 다른 객체라 여기서 닫는다(원래 소켓은 감쌀 때 떼어짐)
        try:
            super().finish_request(tls, client_address)
        finally:
            self.shutdown_request(tls)

    def plain_redirect(self, sock: socket.socket):
        """평문 HTTP 요청 머리만 읽고 같은 호스트·경로의 https 로 308 을 보낸다. 다른 내용·쿠키는 주지 않는다."""
        deadline = time.monotonic() + PLAIN_REDIRECT_TIMEOUT_S
        head = b""
        try:
            while b"\r\n\r\n" not in head and len(head) < PLAIN_REDIRECT_MAX_HEAD:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                sock.settimeout(left)
                b = sock.recv(PLAIN_REDIRECT_MAX_HEAD - len(head))
                if not b:
                    return
                head += b
        except OSError:
            return
        lines = head.split(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
            return   # HTTP 요청이 아니다. 그냥 닫는다
        path = parts[1] if REQUEST_PATH.match(parts[1]) else "/"
        host = ""
        for ln in lines[1:]:
            k, _, v = ln.partition(":")
            if k.strip().lower() == "host":
                host = v.strip()
                break
        if HOST_HEADER.match(host):
            name = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
        else:
            # Host 가 없거나 이상하면 이 서버가 받은 주소로 보낸다
            ip = sock.getsockname()[0]
            name = f"[{ip}]" if ":" in ip else ip
        port = self.server_address[1]
        loc = f"https://{name}{'' if port == 443 else f':{port}'}{path}"
        resp = (f"HTTP/1.1 308 Permanent Redirect\r\nLocation: {loc}\r\nContent-Length: 0\r\n"
                "Cache-Control: no-store\r\nConnection: close\r\n\r\n")
        try:
            sock.sendall(resp.encode("ascii"))
        except OSError:
            return
        log.debug("HTTPS 포트에 온 평문 요청을 https 로 보냄")

    def handle_error(self, request, client_address):
        # 끊긴 연결(마감 시각으로 끊음, 상대가 닫음)은 오류 출력 없이 넘긴다
        import sys
        if isinstance(sys.exc_info()[1], (OSError, ssl.SSLError)):
            log.debug("연결 끊김: %s", client_address[0])
            return
        super().handle_error(request, client_address)

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        except (OSError, ssl.SSLError):
            pass


def make_server(app: App, host: str | None = None, port: int | None = None) -> Server:
    """HTTP 포트(server.port). HTTPS 를 켜면 허브 /hub/ 만 받고 나머지는 HTTPS 로 보낸다."""
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = Server((host or app.cfg.host, app.cfg.port if port is None else port), handler)
    srv.audit = app.audit
    return srv


def make_tls_server(app: App, host: str | None = None, port: int | None = None) -> Server:
    """HTTPS 포트(tls.port): 스마트폰 웹 화면과 /api/."""
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = Server((host or app.cfg.host, app.cfg.tls_port if port is None else port), handler)
    srv.tls_ctx = app.tls_ctx
    srv.audit = app.audit
    return srv


class HubRejects:
    """최근에 거절한 허브 요청(웹 상태 경고용). 같은 곳에서 허브 요청이 통하면 지우고, 10분 동안 없으면 감춘다.
    IP 는 여기와 감사 로그에만 둔다(일반 로그에는 쓰지 않음)."""
    SHOW_S = 600

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.last: dict | None = None

    def add(self, ip: str, why: str):
        now = self.clock()
        with self.lock:
            r = self.last
            if r and r["ip"] == ip and r["why"] == why and now - r["at"] <= self.SHOW_S:
                r["at"], r["count"] = now, r["count"] + 1
            else:
                self.last = {"ip": ip, "why": why, "since": now, "at": now, "count": 1}

    def ok(self, ip: str, why: str | None = None):
        """같은 곳의 요청이 통함: 경고를 지운다. why 를 주면 그 이유의 경고만 지운다."""
        with self.lock:
            if self.last and self.last["ip"] == ip and (why is None or self.last["why"] == why):
                self.last = None

    def info(self) -> dict | None:
        now = self.clock()
        with self.lock:
            r = self.last
            if not r or now - r["at"] > self.SHOW_S:
                return None
            return {"why": r["why"], "ip": r["ip"], "count": r["count"],
                    "since_s": int(now - r["since"]), "last_s": int(now - r["at"])}


class HubSeen:
    """허브 기다리기 요청에 쓴 허브 nonce 를 잠깐 기억한다. 같은 요청을 다시 보내 기다림을 쌓지 못하게"""
    KEEP, TTL_S = 64, HUB_NONCE_TTL_S

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, float] = {}

    def add(self, nonce: str) -> bool:
        """처음 보는 nonce 면 기억하고 True"""
        now = self.clock()
        with self.lock:
            for k in [k for k, t in self.items.items() if now - t > self.TTL_S]:
                del self.items[k]
            if nonce in self.items:
                return False
            self.items[nonce] = now
            while len(self.items) > self.KEEP:
                self.items.pop(next(iter(self.items)))
            return True


class HubNonces:
    """RPi 가 /hub/status 응답에 넣어 준 1회용 nonce. POST 서명에 한 번만, 낸 지 120초 안에만 쓸 수 있다."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, float] = {}

    def issue(self) -> str:
        n = secrets.token_hex(16)
        with self.lock:
            self.items[n] = self.clock()
            while len(self.items) > HUB_NONCE_KEEP:
                self.items.pop(next(iter(self.items)))
        return n

    def use(self, nonce: str) -> bool:
        with self.lock:
            t = self.items.pop(nonce, None)
        return t is not None and self.clock() - t <= HUB_NONCE_TTL_S


def config_changes(before: dict | None, body: dict) -> dict:
    """설정 변경 기록: 바뀐 키의 전후 값. 비밀값처럼 보이는 키는 값 대신 "***"."""
    out = {}
    for k in sorted(body)[:40]:
        if k == "version":
            continue
        old = before.get(k) if isinstance(before, dict) else None
        new = body[k]
        if old == new:
            continue
        if SECRET_KEY.search(k):
            out[k] = "***"
        else:
            out[k] = [_short(old), _short(new)]
    return out


def _short(v):
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    if isinstance(v, str) and len(v) > 60:
        return v[:60] + "…"
    return v


def _items(obj) -> list[dict]:
    """공기계 목록 응답: 배열 그대로이거나 {"recordings": [...]} / {"segments": [...]} 형태."""
    if isinstance(obj, dict):
        for k in ("recordings", "segments", "items", "events"):
            if isinstance(obj.get(k), list):
                obj = obj[k]
                break
    return [x for x in obj if isinstance(x, dict)] if isinstance(obj, list) else []
