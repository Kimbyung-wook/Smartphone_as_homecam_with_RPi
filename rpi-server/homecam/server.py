"""홈캠 RPi 서버. 표준 라이브러리만 쓴다.

경로
- /hub/...     허브 Edge 드라이버(IFH). 허브 IP 허용 목록, 쓰기는 X-Hub-Token
- /api/...     스마트폰 웹 화면(IFW). 로그인 세션 쿠키
- 그 밖       웹 화면 정적 파일

공기계(IFC)는 HTTP 서버만 한다. RPi가 클라이언트로 붙는다(camclient.py, live.py).
"""

from __future__ import annotations

import hashlib
import http.cookies
import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import version
from .audit import AuditLog, session_id
from .auth import LoginLimiter, Sessions
from .camclient import CameraClient, CameraEvents
from . import live
from .live import LiveRelay
from .ota import Ota
from .roifollow import RoiFollow
from .viewprefs import ViewPrefs
from .audiolog import RecordAudioLog
from .config import CameraConfig, Config
from .state import CamState, State, call_accepts
from . import routes
from .handlers.breathrec import BreathRecMixin
from .handlers.facecount import FaceCountMixin
from .handlers.breathseries import BreathSeriesMixin
from .handlers.auth import ADMIN_S, ADMIN_SESSION_FAILS, COOKIE, AuthMixin  # noqa: F401 (밖에서 server.X 로 쓰던 이름)
from .handlers.hub import (HUB_NONCE, HUB_NONCE_KEEP, HUB_NONCE_TTL_S, HUB_SIG_VERSION, HUB_TAG,  # noqa: F401
                           HUB_WAIT_MAX_S, HUB_WAITERS_MAX, HubMixin, HubNonces, HubRejects, HubSeen)
from .handlers.media import MAX_TIMELINE_SPAN_MS, MEDIA_ID, PASS_MEDIA_HEADERS, SEGMENT_KEYS, MediaMixin, _items  # noqa: F401
from .handlers.settings import BREATH_RESET_KEYS, SECRET_KEY, SettingsMixin, _short, config_changes  # noqa: F401
from .handlers.status import (DIAG_LOG_CHARS, DIAG_MAX_BYTES, DIAG_MAX_PER_WINDOW, DIAG_WINDOW_S,  # noqa: F401
                              GUEST_CAMERA_KEYS, GUEST_CAMS_KEYS, StatusMixin, guest_camera)

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".webmanifest": "application/manifest+json"}
HOST_HEADER = re.compile(r"^[A-Za-z0-9.\-]{1,253}(:\d{1,5})?$|^\[[0-9A-Fa-f:.]{2,45}\](:\d{1,5})?$")
TLS_HANDSHAKE_TIMEOUT_S = 10
PLAIN_REDIRECT_TIMEOUT_S = 5     # HTTPS 포트에 온 평문 HTTP 요청의 머리를 읽는 시간 한도
PLAIN_REDIRECT_MAX_HEAD = 8192
DRAIN_LIMIT = 256 * 1024          # 한도를 넘은 본문도 이만큼까지는 읽어 버리고 413을 답한다
REQUEST_PATH = re.compile(r"^/[!-~]{0,2047}$")   # 공백·제어 문자 없는 경로
# 로그인 전 자원 고갈 막기(SECR-05)
IO_TIMEOUT_S = 10          # 소켓 읽기·쓰기 한 번의 시간 한도(유휴 keep-alive 도 이만큼 뒤 닫음)
STREAM_TIMEOUT_S = 30      # 실시간 영상·녹화를 흘려보낼 때 쓰기 한도
HEAD_DEADLINE_S = 15       # 연결이 요청 머리(줄+헤더)를 다 보내야 하는 시간(유휴 포함)
BODY_DEADLINE_S = 15       # 본문을 다 보내야 하는 시간
MAX_CONNECTIONS = 48       # 서버(포트)마다 동시 연결 상한
MAX_CONNECTIONS_PER_IP = 16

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
            # 호흡 그래프 값: 오늘 RAM, 지난 날 <state_dir>/breath/<공기계>/<날짜>.bin(0700·0600). 켤 때 오늘 파일을 읽어 이어 간다
            series = u.state.camera.breath.series
            series.label = "" if i == 0 else f"({conf.id})"
            series.trusted = ntp_synced   # 시계가 NTP 로 맞춰지기 전(False)에는 날짜로 지우지 않음. 알 수 없으면(None) 지움
            series.attach(sd / "breath" / conf.id if sd else None)   # conf.id 는 설정에서 [a-z0-9_-] 로 검사됨
            self.units[conf.id] = u
        self.primary = next(iter(self.units.values()))
        self.rtsp = None   # RTSP 서버(ST-04). __main__ 이 [rtsp] enabled 일 때 넣는다
        self.call_cam: str | None = None   # 마지막으로 영상통화를 건 공기계(끊기 요청에 cam 이 없을 때)
        self.diag_times: list[float] = []   # 웹 진단 로그 시각(너무 자주 남기지 않게)
        self.diag_lock = threading.Lock()
        self.breath_rec_lock = threading.Lock()   # 점 움직임 기록 내려받기는 모든 공기계를 통틀어 한 번에 하나(BRP-02)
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
        threading.Thread(target=self._breath_loop, name="breath-store", daemon=True).start()

    def _breath_loop(self):
        # 호흡 그래프: 날짜가 바뀌면 끝난 날을 SD 에 쓰고, 7일 밖 날짜 파일을 지운다(roll 이 1분 간격을 봄).
        # 값 받기·조회·허용 시간 확인과 따로 돌아 SD 가 느리거나 가득 차도 그쪽이 멈추지 않는다
        while True:
            time.sleep(30)
            for u in self.units.values():
                try:
                    u.state.camera.breath.series.roll()
                except Exception as e:
                    log.warning("호흡 그래프 정리 중 오류: %s", type(e).__name__)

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
        self.save_breath()

    def save_breath(self):
        """정상 종료: 공기계마다 오늘 호흡 그래프 값을 SD 에 쓴다. 실패·오류가 있어도 종료는 이어 간다(값은 로그에 넣지 않음)"""
        t0 = time.monotonic()
        for u in self.units.values():
            try:
                u.state.camera.breath.series.save_all()
            except Exception as e:
                log.warning("종료 때 호흡 그래프 저장 중 오류: %s", type(e).__name__)
        log.info("호흡 그래프 종료 저장 %.2f초", time.monotonic() - t0)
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


class Handler(HubMixin, AuthMixin, StatusMixin, SettingsMixin, MediaMixin, BreathRecMixin, FaceCountMixin, BreathSeriesMixin,
              BaseHTTPRequestHandler):
    """요청 처리. 연결·본문·응답 도우미와 문(허브·웹 API)은 여기, 경로별 처리 함수는 handlers/ 믹스인,
    누가 어느 경로를 쓰는지는 routes.ROUTES 표"""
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

    def audit_op(self, ev: str, result, **fields):
        """관리자 조작 기록. 성공(200·"ok")은 모두 남기고, 거절·실패는 (세션, 사건, 결과)마다 1분에 한 번 +
        그동안 막은 수(skipped)만(AUD-02: 거절을 되풀이해 기록을 채우지 못하게)"""
        if result in (200, "ok"):
            return self.audit(ev, result=result, **fields)
        n = self.app.audit.once_n((self.client_ip, "op_reject", self.sid, ev, str(result)), 60)
        if n is not None:
            self.audit(ev, result=result, skipped=n or None, **fields)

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
        """허브 문: 허용 주소만. 경로·처리 함수는 routes.ROUTES 의 HUB 줄(토큰·서명은 처리 함수가 본다)."""
        app = self.app
        if self.client_ip not in app.cfg.hub_allow:
            # 허용하지 않은 곳에서 온 허브 요청(같은 곳은 10분에 한 번만 남긴다)
            self.audit_once(("hub403",), 600, "hub_denied", path=path, ua=self.ua)
            app.hub_rejects.add(self.client_ip, "ip_not_allowed")
            return self.send_json(403, {"ok": False})
        app.hub_rejects.ok(self.client_ip, "ip_not_allowed")   # 허용 목록을 고친 뒤에는 경고를 지운다
        r = routes.find(method, path)
        if r is not None and r.role == routes.HUB:
            return getattr(self, r.handler)()
        self.send_json(404, {"ok": False})

    @property
    def cam_field(self) -> str | None:
        """감사 로그의 cam 필드. 첫 공기계면 남기지 않는다(1대 구성의 기록은 그대로)."""
        return None if self.unit is self.app.primary else self.unit.id

    @property
    def op_tag(self) -> dict:
        """관리자 조작 감사 기록에 붙이는 것: 어느 공기계(이름 cam1 등과 설정에 붙인 이름)와 브라우저(User-Agent).
        공기계 고유 ID·주소는 넣지 않는다. 접속 주소(ip)는 감사 기록이 늘 남긴다"""
        return {"cam": self.unit.id, "cam_name": self.unit.name, "ua": self.ua}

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
        """웹 API 문. 누가 어느 경로를 쓰는지는 routes.ROUTES 표 하나로 정한다(표에 없으면 거부).
        검사 순서: 같은 출처(쓰기) → 로그인(누구나 줄) → 세션 → 역할 → 공기계 고르기 → 처리 함수"""
        app = self.app
        if method in ("POST", "PUT", "DELETE") and not self.same_origin():
            self.audit_once(("origin",), 600, "origin_denied", path=path, ua=self.ua)
            return self.send_json(403, {"ok": False})
        r = routes.find(method, path)
        if r is not None and r.role == routes.ANYONE:
            return getattr(self, r.handler)()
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
        if not routes.allowed(r, self.role):
            where = re.sub(r"^(/api/(?:media|thumb)/).*", r"\1*", path)[:80]
            # 키에 경로를 넣지 않는다(AUD-01: 경로를 바꿔 가며 기록을 채우지 못하게). 경로는 첫 줄에만, 막은 수는 다음 줄에
            n = self.app.audit.once_n((self.client_ip, "role_denied", self.sid, method), 600)
            if n is not None:
                self.audit("role_denied", sid=self.sid, method=method, path=where, skipped=n or None)
            return self.send_json(403, {"ok": False, "elevate": True, "admin_set": bool(app.cfg.admin_password_hash),
                                        "error": "관리자 암호가 필요합니다"})
        if r is not None and not r.cam:
            return getattr(self, r.handler)()
        # 공기계 고르기(cam 인자, 모든 API). 없으면 첫 공기계
        cid = self.query.get("cam", [None])[0]
        self.unit = app.unit(cid)
        if self.unit is None:
            return self.send_json(404, {"ok": False, "error": "unknown_cam"})
        if r is None:
            return self.send_json(404, {"ok": False})
        return getattr(self, r.handler)()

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


routes.check(handler_cls=Handler)   # 표의 처리 함수가 모두 있는지(없으면 서버가 뜨지 않음)
