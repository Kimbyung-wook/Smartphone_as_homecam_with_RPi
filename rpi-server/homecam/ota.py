"""공기계 앱 업데이트(OTA). RPi가 배포 서버 노릇을 한다.

- PM이 새 APK를 <state_dir>/ota 에 올린다(deploy/publish-apk.sh): app.apk + offer.json
  offer.json = {"version", "version_code", "build_date", "size", "sha256"}
- 공기계 앱 버전이 더 낮으면 제안을 보낸다: PUT /update/offer (공기계 연결 때마다, 새 APK 가 올라오면)
- 사람이 공기계 화면에서 승인하면 공기계 상태 update_state 가 "requested" 가 된다.
  그때 APK 를 보낸다: PUT /update/apk (Content-Length, X-Update-Sha256). 공기계가 크기·해시를 다시 확인한다
- 인증은 다른 공기계 요청과 같다(X-Cam-Token, 집 안 HTTP)
- 웹 상태 탭(WEB-05)에는 "새 버전 있음"과 진행 상태만 보인다. 웹에서 시작하는 버튼은 없다
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import re
import threading
import time
from pathlib import Path

from .camclient import CameraUnavailable

log = logging.getLogger(__name__)

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_SIZE = 100 * 1024 * 1024     # 공기계 앱과 같은 한도
RECHECK_S = 30                   # offer.json 이 바뀌었는지 보는 간격
UPLOAD_TIMEOUT_S = 60            # 소켓 한 번 읽기·쓰기 시간 제한


def version_code(version) -> int:
    """앱 빌드(build.gradle.kts)와 같은 계산: 주×10000 + 부×100 + 수. 형식이 틀리면 -1."""
    if not isinstance(version, str) or not VERSION_RE.match(version):
        return -1
    a, b, c = (int(x) for x in version.split("."))
    if b >= 100 or c >= 100:
        return -1
    return a * 10_000 + b * 100 + c


def check_offer(obj) -> dict | None:
    """offer.json 내용 검사. 맞으면 정리한 dict, 아니면 None."""
    if not isinstance(obj, dict):
        return None
    v = obj.get("version")
    code = obj.get("version_code")
    size = obj.get("size")
    sha = obj.get("sha256")
    date = obj.get("build_date")
    if version_code(v) < 0 or code != version_code(v):
        return None
    if not isinstance(date, str) or not DATE_RE.match(date):
        return None
    if type(size) is not int or not 0 < size <= MAX_SIZE:
        return None
    if not isinstance(sha, str) or not SHA_RE.match(sha.lower()):
        return None
    return {"version": v, "version_code": code, "build_date": date, "size": size, "sha256": sha.lower()}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class Ota:
    def __init__(self, cam, state, directory: Path | None):
        self.cam = cam
        self.state = state
        self.dir = directory
        self.lock = threading.Lock()
        self.offer: dict | None = None
        self._mtime: tuple | None = None
        self._checked = 0.0
        self._offered: str | None = None     # 이번 연결에서 공기계에 제안한 sha256
        self._sending = False
        self._last_send: str | None = None   # 마지막으로 보낸 결과(웹 표시용)
        self._busy = False                   # 제안 보내는 중
        self._retry_at = 0.0                 # 보내기에 실패하면 30초 뒤에야 다시 보낸다

    @property
    def _audit(self):
        return getattr(self.cam, "audit", None)   # 감사 로그(시험용 가짜 공기계에는 없음)

    # ---------- 올린 APK ----------
    def reload(self, force: bool = False):
        """offer.json·app.apk 가 바뀌었으면 다시 읽는다. 크기·해시가 맞을 때만 제안으로 쓴다."""
        if not self.dir:
            return
        now = time.monotonic()
        if not force and now - self._checked < RECHECK_S:
            return
        self._checked = now
        meta, apk = self.dir / "offer.json", self.dir / "app.apk"
        try:
            mt = (meta.stat().st_mtime_ns, apk.stat().st_mtime_ns, apk.stat().st_size)
        except OSError:
            if self.offer:
                log.info("공기계 앱 업데이트 파일이 없어졌습니다")
            with self.lock:
                self.offer, self._mtime = None, None
            return
        if mt == self._mtime:
            return
        offer = None
        try:
            offer = check_offer(json.loads(meta.read_text(encoding="utf-8")))
            if offer is None:
                log.warning("공기계 앱 업데이트: offer.json 형식이 틀립니다")
            elif apk.stat().st_size != offer["size"] or sha256_file(apk) != offer["sha256"]:
                log.warning("공기계 앱 업데이트: app.apk 크기·해시가 offer.json 과 다릅니다")
                offer = None
        except (OSError, ValueError) as e:
            log.warning("공기계 앱 업데이트 파일을 읽지 못했습니다: %s", e)
            offer = None
        with self.lock:
            self.offer, self._mtime = offer, mt
            self._offered = None
        if offer:
            log.info("공기계 앱 업데이트 준비: %s (빌드 %s, %d바이트)",
                     offer["version"], offer["build_date"], offer["size"])
            if self._audit:
                self._audit.write("ota_published", version=offer["version"], size=offer["size"])

    # ---------- 공기계 상태에 따라 ----------
    def on_connect(self):
        """공기계 이벤트 스트림이 (다시) 붙었다. 앱이 다시 켜졌을 수 있으니 제안을 다시 보낸다."""
        with self.lock:
            self._offered = None

    def on_camera_status(self, info: dict):
        """공기계 상태(IFC-05)가 들어올 때마다 부른다(이벤트 스트림 스레드)."""
        self.reload()
        with self.lock:
            offer = self.offer
            if not offer:
                return
            cam_code = version_code(info.get("app_version"))
            newer = cam_code >= 0 and offer["version_code"] > cam_code
            need_offer = newer and self._offered != offer["sha256"] and not self._busy
            want_apk = (newer and info.get("update_state") == "requested"
                        and info.get("update_version") == offer["version"] and not self._sending
                        and time.monotonic() >= self._retry_at)
            if (newer and info.get("update_state") == "requested" and info.get("update_version") == offer["version"]
                    and self._audit and self._audit.once(("ota_approved", offer["sha256"]), 86400)):
                self._audit.write("ota_approved", version=offer["version"])   # 공기계에서 설치를 승인함
            if self._audit:
                # 설치 결과: 실패(공기계가 알린 오류 코드)와 새 버전으로 바뀐 것
                if info.get("update_state") == "failed" and self._audit.once(
                        ("ota_failed", offer["sha256"], str(info.get("update_error"))), 86400):
                    self._audit.write("ota_failed", version=offer["version"], error=info.get("update_error"))
                if (cam_code >= 0 and cam_code == offer["version_code"] and self._offered == offer["sha256"]
                        and self._audit.once(("ota_installed", offer["sha256"]), 86400 * 30)):
                    self._audit.write("ota_installed", version=offer["version"])
            if need_offer:
                self._busy = True
            if want_apk:
                self._sending = True
        if need_offer:
            threading.Thread(target=self._send_offer, args=(offer,), name="ota-offer", daemon=True).start()
        if want_apk:
            threading.Thread(target=self._send_apk, args=(offer,), name="ota-apk", daemon=True).start()

    def _send_offer(self, offer: dict):
        try:
            status, obj = self.cam.json("PUT", "/update/offer", body=offer)
            if status == 200:
                with self.lock:
                    self._offered = offer["sha256"]
                log.info("공기계에 앱 업데이트(%s)를 알렸습니다(%s)", offer["version"],
                         obj.get("state") if isinstance(obj, dict) else "-")
                if self._audit:
                    self._audit.write("ota_offered", version=offer["version"])
            else:
                log.warning("공기계가 앱 업데이트 제안을 거절했습니다: %s %s", status,
                            obj.get("error") if isinstance(obj, dict) else "")
        except CameraUnavailable as e:
            log.info("앱 업데이트 제안을 보내지 못했습니다: %s", e)
        finally:
            with self.lock:
                self._busy = False

    def _send_apk(self, offer: dict):
        apk = self.dir / "app.apk"
        t0 = time.monotonic()
        result = "실패"
        try:
            host, port = self.cam._target
            conn = http.client.HTTPConnection(host, port, timeout=UPLOAD_TIMEOUT_S)
            try:
                with apk.open("rb") as f:
                    conn.request("PUT", "/update/apk", body=f, headers={
                        "X-Cam-Token": self.cam.token,
                        "Content-Type": "application/vnd.android.package-archive",
                        "Content-Length": str(offer["size"]),
                        "X-Update-Sha256": offer["sha256"],
                    })
                resp = conn.getresponse()
                body = resp.read(4096)
            finally:
                conn.close()
            if resp.status == 200:
                result = "보냄"
                log.info("공기계에 앱 파일(%s)을 보냈습니다(%.1f초). 공기계에서 설치를 확인하세요",
                         offer["version"], time.monotonic() - t0)
            else:
                try:
                    err = json.loads(body or b"{}").get("error")
                except ValueError:
                    err = None
                result = f"거절({err or resp.status})"
                log.warning("공기계가 앱 파일을 거절했습니다: %s %s", resp.status, err or "")
        except (OSError, http.client.HTTPException, TypeError) as e:
            result = "연결 실패"
            log.warning("공기계에 앱 파일을 보내지 못했습니다: %s", type(e).__name__)
        finally:
            with self.lock:
                self._sending = False
                self._last_send = result
                self._retry_at = 0.0 if result == "보냄" else time.monotonic() + 30
            if self._audit:
                self._audit.write("ota_apk_sent", version=offer["version"], result=result)

    # ---------- 웹 상태(WEB-05) ----------
    def web_status(self, info: dict) -> dict:
        self.reload()
        with self.lock:
            offer = self.offer
            cam_code = version_code(info.get("app_version"))
            available = offer["version"] if offer and cam_code >= 0 and offer["version_code"] > cam_code else None
            return {
                "available": available,
                "build_date": offer["build_date"] if available else None,
                "state": info.get("update_state"),
                "error": info.get("update_error"),
                "sending": self._sending,
                "last_send": self._last_send if available else None,
            }
