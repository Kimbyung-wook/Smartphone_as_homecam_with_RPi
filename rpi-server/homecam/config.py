"""설정 파일(TOML) 읽기. 비밀값·IP는 모두 이 파일에서만 온다."""

from __future__ import annotations

import ipaddress
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


# 관리자 시간은 암호를 넣은 때부터 모두 합쳐 이만큼까지만 늘릴 수 있다("30분 연장", handlers/auth.py)
ADMIN_MAX_S = 4 * 3600


CAMERA_ID = re.compile(r"[a-z0-9_-]{1,16}")
RTSP_USER = re.compile(r"[A-Za-z0-9._-]{1,32}")


@dataclass
class CameraConfig:
    """공기계 하나. id 는 API 의 cam 인자(짧은 영문), name 은 화면 이름."""
    id: str
    name: str
    base_url: str
    token: str


@dataclass
class Config:
    # [server]
    host: str = "0.0.0.0"
    port: int = 8081
    # 웹 보기 설정(VIEW-10) 등 RPi가 저장하는 작은 값. 기본은 systemd StateDirectory(/var/lib/homecam)가
    # 알려 주는 $STATE_DIRECTORY. 비어 있으면(이 PC 시험) 메모리에만 둔다
    state_dir: str = ""
    # [web]
    password_hash: str = ""
    # 관리자 암호(손님 모드). 비어 있으면 모든 세션이 손님이고 관리자로 올릴 수 없다
    admin_password_hash: str = ""
    session_days: int = 30
    # [tls] 스마트폰 ↔ RPi 웹 HTTPS(TBD-06). 허브 /hub/ 는 HTTP 도 받는다
    tls_enabled: bool = False
    tls_port: int = 8443  # 웹 HTTPS 포트. HTTP 포트(server.port)는 허브 /hub/ 만
    tls_cert_file: str = ""
    tls_key_file: str = ""
    tls_ca_file: str = ""  # 스마트폰에 설치할 공개 CA 인증서(로그인 뒤 내려받기)
    # HTTPS 응답의 Strict-Transport-Security max-age(초, NET-06). 0 이면 보내지 않는다.
    # 자체 CA 환경이라 includeSubDomains·preload 는 넣지 않는다.
    # HSTS 는 포트가 아니라 호스트 단위라 같은 호스트의 다른 http 서비스(센서 수집기)가 막힐 수 있어 기본은 끔. 홈캠 전용 호스트 이름을 쓸 때만 켠다(PM 결정)
    tls_hsts_max_age: int = 0
    # [hub]
    hub_allow: list[str] = field(default_factory=list)
    hub_token: str = ""
    # true 면 허브 쓰기 요청은 서명(X-Hub-Sig)만 받는다. 드라이버를 서명 판으로 올린 뒤 켠다(SECR-08)
    hub_require_sig: bool = False
    # [camera]
    camera_token: str = ""
    camera_base_url: str = ""
    camera_timeout_s: float = 15.0
    camera_request_timeout_s: float = 4.0
    # 공기계 목록(여러 대 지원). 첫 공기계가 camera_token·camera_base_url 과 같다.
    # 옛 [camera] 하나 설정이면 id "cam1" 하나
    cameras: list[CameraConfig] = field(default_factory=list)
    # [detect]
    hold_s: float = 30.0
    # [call]
    call_allow_s: float = 60.0  # 허브 스위치를 켠 뒤 새 통화를 받는 시간
    # [audit] 감사 로그(<state_dir>/audit). 보관 일수와 전체 용량 상한(SD 카드 보호)
    audit_keep_days: int = 90
    audit_max_mb: int = 20
    # [rtsp] SmartThings 앱 카메라 그룹용 RTSP(ST-04, IFR-01·IFR-02). 기본 끔
    rtsp_enabled: bool = False
    rtsp_port: int = 8554
    rtsp_user: str = "homecam"
    rtsp_auth: str = "digest"        # digest(기본) / basic(앱이 Digest 를 못 할 때)
    rtsp_digest_ha1: str = ""        # MD5(user:homecam:암호). set-rtsp-password.sh 가 넣는다
    rtsp_password_hash: str = ""     # Basic 용 scrypt 해시. 같은 스크립트가 넣는다
    rtsp_audio: bool = False         # 소리(AAC) 트랙. 소리 무음(CAP-09) 공기계는 켜도 넣지 않는다
    rtsp_allow: list[str] = field(default_factory=list)   # 주소·CIDR. 비면 사설 대역
    rtsp_max_sessions: int = 8
    rtsp_max_per_cam: int = 4
    # [log]
    log_level: str = "INFO"
    log_live_debug: bool = False  # 실시간 시청 연결 시작·끝 로그(원인 조사용, 평소 끔)


def _ips(values, key: str) -> list[str]:
    out = []
    for v in values or []:
        try:
            out.append(str(ipaddress.ip_address(str(v).strip())))
        except ValueError as e:
            raise ConfigError(f"{key}: IP 주소가 아닙니다") from e
    return out


def _nets(values, key: str) -> list[str]:
    out = []
    for v in values or []:
        try:
            out.append(str(ipaddress.ip_network(str(v).strip(), strict=False)))
        except ValueError as e:
            raise ConfigError(f"{key}: 주소나 CIDR 이 아닙니다") from e
    return out


def _cameras(raw) -> list[CameraConfig]:
    """[camera] 하나(옛 설정) 또는 [[camera]] 여러 개. offline_after_s·request_timeout_s 는 첫 공기계 값을 모두에 쓴다."""
    if isinstance(raw, dict):
        return [CameraConfig("cam1", str(raw.get("name", "")),
                             str(raw.get("base_url", "")).rstrip("/"), str(raw.get("token", "")))]
    if not isinstance(raw, list) or not raw:
        raise ConfigError("camera 설정이 없습니다")
    out, seen = [], set()
    for i, e in enumerate(raw):
        cid = str(e.get("id", ""))
        if not CAMERA_ID.fullmatch(cid):
            raise ConfigError(f"camera[{i}].id 는 영문 소문자·숫자·-·_ 1~16자입니다")
        if cid in seen:
            raise ConfigError(f"camera.id 가 겹칩니다: {cid}")
        seen.add(cid)
        out.append(CameraConfig(cid, str(e.get("name", "")), str(e.get("base_url", "")).rstrip("/"),
                                str(e.get("token", ""))))
    return out


def load(path: str | Path) -> Config:
    p = Path(path)
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"설정 파일이 없습니다: {p}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"설정 파일 형식 오류: {e}") from e

    # 관리자 암호 해시는 [web] 에만 둔다. 다른 곳에 있으면 손님 모드가 꺼진 채로 도는 것을 막는다
    for where, tbl in [("맨 위", raw)] + [(k, v) for k, v in raw.items() if k != "web"]:
        rows = tbl if isinstance(tbl, list) else [tbl]
        if any(isinstance(r, dict) and "admin_password_hash" in r for r in rows):
            raise ConfigError(f"admin_password_hash 는 [web] 안에 두어야 합니다({where})")
    s, w, h = (raw.get(k, {}) for k in ("server", "web", "hub"))
    cams = _cameras(raw.get("camera", {}))
    c = raw["camera"][0] if isinstance(raw.get("camera"), list) and raw["camera"] else raw.get("camera", {})
    d, call, log, tls = (raw.get(k, {}) for k in ("detect", "call", "log", "tls"))
    au = raw.get("audit", {})
    rt = raw.get("rtsp", {})
    cfg = Config(
        host=str(s.get("host", "0.0.0.0")),
        port=int(s.get("port", 8081)),
        state_dir=str(s.get("state_dir") or os.environ.get("STATE_DIRECTORY", "")),
        password_hash=str(w.get("password_hash", "")),
        admin_password_hash=str(w.get("admin_password_hash", "")),
        session_days=int(w.get("session_days", 30)),
        tls_enabled=bool(tls.get("enabled", False)),
        tls_port=int(tls.get("port", 8443)),
        tls_cert_file=str(tls.get("cert_file", "")),
        tls_key_file=str(tls.get("key_file", "")),
        tls_ca_file=str(tls.get("ca_file", "")),
        tls_hsts_max_age=int(tls.get("hsts_max_age", 0)),
        hub_allow=_ips(h.get("allow"), "hub.allow"),
        hub_token=str(h.get("token", "")),
        hub_require_sig=bool(h.get("require_sig", False)),
        camera_token=cams[0].token,
        camera_base_url=cams[0].base_url,
        cameras=cams,
        camera_timeout_s=float(c.get("offline_after_s", 15)),
        camera_request_timeout_s=float(c.get("request_timeout_s", 4)),
        hold_s=float(d.get("hold_s", 30)),
        call_allow_s=float(call.get("allow_s", 60)),
        audit_keep_days=int(au.get("keep_days", 90)),
        audit_max_mb=int(au.get("max_mb", 20)),
        rtsp_enabled=bool(rt.get("enabled", False)),
        rtsp_port=int(rt.get("port", 8554)),
        rtsp_user=str(rt.get("user", "homecam")),
        rtsp_auth=str(rt.get("auth", "digest")).lower(),
        rtsp_digest_ha1=str(rt.get("digest_ha1", "")).lower(),
        rtsp_password_hash=str(rt.get("password_hash", "")),
        rtsp_audio=bool(rt.get("audio", False)),
        rtsp_allow=_nets(rt.get("allow"), "rtsp.allow"),
        rtsp_max_sessions=int(rt.get("max_sessions", 8)),
        rtsp_max_per_cam=int(rt.get("max_per_cam", 4)),
        log_level=str(log.get("level", "INFO")).upper(),
        log_live_debug=bool(log.get("live_debug", False)),
    )
    for cam in cfg.cameras:
        if cam.base_url and not cam.base_url.startswith("http://"):
            raise ConfigError(f"camera.base_url({cam.id}) 은 http://<공기계 주소>:<포트> 형식입니다")
    if cfg.tls_enabled and cfg.tls_port == cfg.port:
        raise ConfigError("tls.port 는 server.port(허브용 HTTP)와 달라야 합니다")
    if not 10 <= cfg.call_allow_s <= 3600:
        raise ConfigError("call.allow_s 는 10~3600 입니다")
    if not 1 <= cfg.hold_s <= 600:
        raise ConfigError("detect.hold_s 는 1~600 입니다")
    if not 7 <= cfg.audit_keep_days <= 3650:
        raise ConfigError("audit.keep_days 는 7~3650 입니다")
    if not 0 <= cfg.tls_hsts_max_age <= 63072000:
        raise ConfigError("tls.hsts_max_age 는 0~63072000(2년) 입니다")
    if not 1 <= cfg.audit_max_mb <= 1024:
        raise ConfigError("audit.max_mb 는 1~1024 입니다")
    if cfg.rtsp_auth not in ("digest", "basic"):
        raise ConfigError('rtsp.auth 는 "digest" 또는 "basic" 입니다')
    if not RTSP_USER.fullmatch(cfg.rtsp_user):
        raise ConfigError("rtsp.user 는 영문·숫자·._- 1~32자입니다")
    if cfg.rtsp_digest_ha1 and not re.fullmatch(r"[0-9a-f]{32}", cfg.rtsp_digest_ha1):
        raise ConfigError("rtsp.digest_ha1 형식이 아닙니다(set-rtsp-password.sh 로 넣으세요)")
    if not 1 <= cfg.rtsp_max_sessions <= 16 or not 1 <= cfg.rtsp_max_per_cam <= 8:
        raise ConfigError("rtsp.max_sessions 는 1~16, rtsp.max_per_cam 은 1~8 입니다")
    if cfg.rtsp_enabled:
        busy = {cfg.port, 8080} | ({cfg.tls_port} if cfg.tls_enabled else set())
        if not 1 <= cfg.rtsp_port <= 65535 or cfg.rtsp_port in busy:
            raise ConfigError("rtsp.port 는 1~65535 이고 server.port·tls.port·8080(센서 프로젝트)과 달라야 합니다")
    return cfg


def check_ready(cfg: Config) -> list[str]:
    """서비스로 돌리기 전에 반드시 채워야 하는 값. 비어 있으면 문제 목록을 돌려준다."""
    problems = []
    if not cfg.password_hash:
        problems.append("web.password_hash 가 비어 있습니다 (python -m homecam hash-password)")
    if not cfg.hub_token or len(cfg.hub_token) < 24:
        problems.append("hub.token 이 비었거나 짧습니다 (python -m homecam gen-token)")
    for cam in cfg.cameras:
        who = "" if len(cfg.cameras) == 1 else f"({cam.id})"
        if not cam.base_url:
            problems.append(f"camera.base_url{who} 이 비어 있습니다(공기계 주소, DHCP 예약으로 고정)")
        if not cam.token or len(cam.token) < 24:
            problems.append(f"camera.token{who} 이 비었거나 짧습니다 (python -m homecam gen-token)")
    if cfg.rtsp_enabled:
        if cfg.rtsp_auth == "digest" and not cfg.rtsp_digest_ha1:
            problems.append("rtsp.digest_ha1 이 비어 있습니다 (sudo sh /opt/homecam/set-rtsp-password.sh)")
        if cfg.rtsp_auth == "basic" and not cfg.rtsp_password_hash:
            problems.append("rtsp.password_hash 가 비어 있습니다 (sudo sh /opt/homecam/set-rtsp-password.sh)")
    if cfg.tls_enabled:
        for key, path in (("tls.cert_file", cfg.tls_cert_file), ("tls.key_file", cfg.tls_key_file),
                          ("tls.ca_file", cfg.tls_ca_file)):
            if not path or not Path(path).is_file():
                problems.append(f"{key} 파일이 없습니다 (sudo sh deploy/make-certs.sh init)")
    return problems
