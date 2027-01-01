"""상태·기록 처리: 공기계 목록, 웹 상태(손님·관리자), 시스템, 감사 기록 보기·내려받기, 웹 진단, CA 인증서."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from .. import sysinfo
from ..breath import guest_view as breath_guest_view, guest_view_rect as breath_guest_rect
from ..state import call_accepts
from .auth import admin_more

# 로그 이름은 나누기 전과 같게 둔다(로그 형식에 로거 이름이 들어감: "INFO homecam.server: ...")
log = logging.getLogger("homecam.server")

# 손님용 /api/state 에 남기는 공기계 값(실시간 보기에 필요한 것만). 배터리·앱·기종·OTA·감지 이력 등은 뺀다
# breath_view: 호흡 점을 보는 영상 위에 맞춰 그리는 보정값(분석 영상이 저화질·고화질 영상 안의 어디인지). 사용자 결정 2026-12-30
GUEST_CAMERA_KEYS = ("ok", "record_audio", "upright_rotation", "orientation_state", "breath_view")
# motion·sound: 지금 감지 중인지(영상 위 배지). 사용자 결정 2026-12-30 으로 손님도 본다.
# 녹화 중(rec)·통화 받기(call_accept)·감지 기록·민감도·구역·수치는 계속 뺀다
GUEST_CAMS_KEYS = ("id", "name", "ok", "rot", "flip_h", "flip_v", "motion", "sound")
DIAG_MAX_BYTES = 16 * 1024      # 웹 진단 본문 한도
DIAG_LOG_CHARS = 6000
DIAG_WINDOW_S = 600              # 10분에 DIAG_MAX_PER_WINDOW 번까지만 로그에 남긴다
DIAG_MAX_PER_WINDOW = 20


def guest_camera(cam: dict) -> dict:
    """손님용 공기계 값: GUEST_CAMERA_KEYS 만. breath_view 는 모양을 다시 검사해 숫자만 남긴다."""
    out = {k: cam[k] for k in GUEST_CAMERA_KEYS if k in cam}
    if "breath_view" in out:
        out["breath_view"] = breath_guest_rect(out["breath_view"])
    return out


class StatusMixin:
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

    def api_cams(self):
        cams = self.cams() if self.role == "admin" else [{k: c[k] for k in GUEST_CAMS_KEYS} for c in self.cams()]
        return self.send_json(200, {"cams": cams})

    def api_state(self):
        app = self.app
        # view: 웹 보기 설정(VIEW-10). 1초마다 읽으므로 다른 시청자가 바꿔도 곧 같아진다
        # camera·view·ota·cam_reject 는 고른 공기계(cam), 감지·허브·영상통화 허용은 전체를 합친 값
        u = self.unit
        st = app.state.web_status(u.state.camera)
        view = u.view.get(st["camera"].get("upright_rotation"))
        role = {"role": self.role, "admin_left_s": self.admin_left_s,
                "admin_set": bool(app.cfg.admin_password_hash)}
        if self.role == "admin":   # "30분 연장"으로 늘릴 수 있는 초(0 이면 단추를 막는다)
            s = self.sess
            role["admin_more_s"] = admin_more(s["admin_until"], s.get("admin_since"), s["exp"])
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

    def api_system(self):
        app = self.app
        return self.send_json(200, {**sysinfo.snapshot(), **app.version, "tls": app.tls_info})

    def audit_list(self):
        app = self.app
        out = {"items": app.audit.recent(self._int_q("limit") or 100), "stored": app.audit.dir is not None,
               "write_ok": app.audit.write_ok, "tail": app.audit.tail()}
        if self.query.get("verify", [""])[0] == "1":
            out["chain"] = app.audit.verify()
        return self.send_json(200, out)

    def audit_days(self):
        app = self.app
        return self.send_json(200, {"days": app.audit.days(), "tail": app.audit.tail()})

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
