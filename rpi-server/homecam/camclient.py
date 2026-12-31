"""RPi → 공기계 호출. 공기계 앱은 HTTP 서버만 하고 RPi가 항상 클라이언트다(IFC).

- 요청·응답(목록, 녹화 파일, 설정, 상태, 영상통화 허용)
- 이벤트 스트림(SSE `GET /events/stream`): detect / status / heartbeat 를 받아 상태에 반영
"""

from __future__ import annotations

import http.client
import io
import json
import logging
import re
import threading
import time
import urllib.parse

from .state import call_accepts, caps_summary, hires_summary, noise_summary

log = logging.getLogger(__name__)

SSE_READ_TIMEOUT_S = 20   # heartbeat 가 5초마다 오므로 이만큼 조용하면 끊긴 것으로 본다
REFRESH_TRIES = 3         # 설정 변경 뒤 배경 상태 읽기: 읽는 사이 더 새 상태가 오면 다시 읽는 횟수(끼어든 응답은 버림)


class CameraUnavailable(Exception):
    pass


class CameraClient:
    def __init__(self, state, token: str, base_url: str, timeout_s: float = 4.0):
        self.state = state
        self.token = token
        self.base_url = base_url
        self.timeout_s = timeout_s
        u = urllib.parse.urlsplit(base_url) if base_url else None
        self._target = (u.hostname, u.port or 80) if u and u.hostname else None
        self._push_cv = threading.Condition()
        self._push_pending = False
        self._push_thread: threading.Thread | None = None
        self.audit = None   # 감사 로그(AuditLog). 공기계가 RPi 를 거절하면 남긴다
        self.label = ""     # 로그 표시. 둘째 공기계부터 "(id)"
        # 공기계가 RPi 를 거절하는 중이면 {status, code, since}(웹 상태에 보임). 성공 응답이 오면 지운다
        self.reject: dict | None = None
        self._reject_lock = threading.Lock()

    def request(self, method: str, path: str, params: dict | None = None, body=None,
                headers: dict | None = None, timeout: float | None = None):
        """응답 객체를 돌려준다(본문은 호출한 쪽이 읽고 resp._homecam_conn 을 닫는다)."""
        if not self._target:
            raise CameraUnavailable("공기계 주소(camera.base_url)가 없습니다")
        if params:
            path = f"{path}?{urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})}"
        h = {"X-Cam-Token": self.token, **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        # 연결은 짧게(timeout_s), 연결 뒤 읽기는 timeout(이벤트 스트림은 길게). 공기계가 꺼져 있거나
        # 다시 시작 중일 때 연결 시도 하나가 오래 걸리지 않게 한다
        conn = http.client.HTTPConnection(*self._target, timeout=min(self.timeout_s, timeout or self.timeout_s))
        try:
            conn.connect()
            conn.sock.settimeout(timeout or self.timeout_s)
            conn.request(method, path, body=data, headers=h)
            resp = conn.getresponse()
        except OSError as e:
            conn.close()
            raise CameraUnavailable(f"공기계 연결 실패: {type(e).__name__}") from e
        resp._homecam_conn = conn
        if resp.status in (401, 403, 429):
            self._rejected(resp, path.split("?")[0])
        elif 200 <= resp.status < 300 and self.reject:
            with self._reject_lock:
                was, self.reject = self.reject, None
            if was:
                log.info("공기계%s가 다시 RPi 요청을 받습니다", self.label)
        return resp

    def _rejected(self, resp, path: str):
        """공기계가 RPi 를 거절함: 401 토큰 틀림, 403 ip_not_allowed(허용 IP 밖), 429 too_many_failures.
        오류 코드를 보려고 작은 본문을 먼저 읽고, 호출한 쪽은 같은 본문을 그대로 읽게 한다."""
        try:
            raw = resp.read(4096)
        except OSError:
            raw = b""
        buf = io.BytesIO(raw)
        resp.read = lambda amt=None: buf.read() if amt is None else buf.read(amt)
        code = None
        try:
            obj = json.loads(raw or b"null")
            c = obj.get("error") if isinstance(obj, dict) else None
            code = c if isinstance(c, str) and re.fullmatch(r"[a-z_:]{1,64}", c) else None
        except ValueError:
            pass
        with self._reject_lock:
            new = self.reject is None or self.reject["status"] != resp.status or self.reject["code"] != code
            if new:
                self.reject = {"status": resp.status, "code": code, "since": time.time()}
        if new:
            log.warning("공기계%s가 RPi 요청을 거절합니다: %s %s(%s)", self.label, resp.status, code or "-", path)
        if self.audit and self.audit.once(("cam_auth", resp.status, code), 600):
            self.audit.write("cam_auth_rejected", status=resp.status, code=code, path=path)

    def reject_info(self) -> dict | None:
        """웹 상태용: 공기계가 RPi 를 거절하는 중이면 상태·코드·지속 시간."""
        r = self.reject
        if not r:
            return None
        return {"status": r["status"], "code": r["code"], "since_s": int(time.time() - r["since"])}

    def json(self, method: str, path: str, params=None, body=None) -> tuple[int, object]:
        resp = self.request(method, path, params, body)
        try:
            raw = resp.read(8 * 1024 * 1024)
        except OSError as e:
            raise CameraUnavailable("공기계 응답 읽기 실패") from e
        finally:
            resp._homecam_conn.close()
        try:
            return resp.status, json.loads(raw or b"null")
        except ValueError as e:
            raise CameraUnavailable("공기계 응답이 JSON 이 아닙니다") from e

    def push_call_enabled(self, enabled: bool | None = None):
        """영상통화 허용을 공기계에 알린다(IFC-06). 실패하면 다음 SSE 연결 때 다시 보낸다.

        보내는 일은 스레드 하나가 차례로 한다. 보낼 때마다 그 순간의 RPi 값을 읽으므로
        켜기·끄기가 빨리 이어져도 공기계에는 마지막 값이 남는다(순서 뒤바뀜 없음).
        """
        with self._push_cv:
            self._push_pending = True
            if self._push_thread is None:
                self._push_thread = threading.Thread(target=self._push_loop, name="call-push", daemon=True)
                self._push_thread.start()
            self._push_cv.notify()

    def _push_loop(self):
        while True:
            with self._push_cv:
                while not self._push_pending:
                    self._push_cv.wait()
                self._push_pending = False
            # 통화 받기가 꺼진 공기계(카메라별 설정)에는 허용 창이 열려 있어도 꺼짐으로 보낸다
            enabled = self.state.call_enabled and call_accepts(self.state.camera)
            try:
                status, _ = self.json("PUT", "/call-enable", body={"enabled": enabled})
                if status >= 300:
                    log.warning("공기계가 영상통화 허용 변경을 거절했습니다: %s", status)
            except CameraUnavailable as e:
                log.info("영상통화 허용 전달 실패(다시 연결될 때 보냄): %s", e)


def _after_s(a: dict, key: str) -> float | None:
    v, r = a.get(key), a.get("received_ms")
    if isinstance(v, int) and isinstance(r, int):
        return round((v - r) / 1000, 1)
    return None


def auto_start_result(a: dict) -> str:
    """IFC-05 last_auto_start 읽는 법.
    ok: 화면이 떴고 서비스가 trigger 이유로 시작 / blocked_manual: 화면이 막혀 사람이 켬 /
    waiting: 아직 서비스 시작 전 / other: 그 밖(예: 화면은 떴는데 사람이 켬)"""
    if a.get("service_ms") is None:
        return "waiting"
    if a.get("activity_ms") is not None and a.get("service_reason") == a.get("trigger"):
        return "ok"
    if a.get("activity_ms") is None and a.get("service_reason") == "manual":
        return "blocked_manual"
    return "other"


class CameraEvents:
    """SSE 이벤트 스트림을 붙잡고 있는 스레드. 끊기면 1→10초 간격으로 다시 붙는다."""

    def __init__(self, cam: CameraClient, state):
        self.cam = cam
        self.state = state
        self.stop = threading.Event()
        self.connected = False
        # 다시 붙기까지의 진단(끊긴 시각, 시도 횟수, 마지막 실패 이유). 붙으면 로그·감사 로그에 남긴다
        self._down_since: float | None = None
        self._tries = 0
        self._last_fail: str | None = None
        self._last_note = 0.0
        # 자동 시작·비정상 종료 기록을 감사 로그에 한 번씩 남기기 위해 마지막으로 남긴 시각(RPi 를 다시 켜면 한 번 더 남음)
        self._seen_auto_start: int | None = None
        self._seen_crash: int | None = None
        self._caps_logged: str | None = None   # 마지막으로 로그에 적은 카메라 능력 줄(같으면 다시 적지 않음)
        self._hires_logged: str | None = None  # 마지막으로 적은 분석 출력 키우기 줄
        self._noise_next = 0.0                 # 움직임 감지 평상시 수준을 다음에 적을 때(monotonic)
        self.on_connect = None   # 연결될 때마다(앱 업데이트 제안을 다시 보내기 위해)
        self.on_status = None    # 공기계 상태가 들어올 때마다(info dict)
        # 상태 반영 순서: 상태를 덮을 때마다 번호를 올린다(이벤트 스트림 status, 배경 읽기 둘 다). 배경 읽기는 요청 전 번호를
        # 기억했다가, 반영할 때 번호가 그대로일 때만 덮는다. 번호 확인과 덮기는 한 잠금 안에서 한다(사이에 끼어들지 못하게).
        # 잠금 안에서는 HTTP 요청·on_status·감사 기록을 하지 않는다(공기계가 느려도 이벤트 스트림이 멈추지 않게)
        self._st_lock = threading.Lock()
        self._st_gen = 0
        self.thread = threading.Thread(target=self._run, name="camera-events", daemon=True)
        self._bad_kinds: set[str] = set()   # 버린 이벤트의 예외 종류(로그를 한 번만 남김)

    @property
    def _audit(self):
        return getattr(self.cam, "audit", None)   # 감사 로그(시험용 가짜 공기계에는 없음)

    def start(self):
        self.thread.start()

    def _run(self):
        delay = 1.0
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self._session()
            except CameraUnavailable as e:
                reason = str(e)
                if self.connected or delay == 1.0:
                    log.info("공기계%s 이벤트 스트림 끊김: %s", self.cam.label, e)
            except (OSError, http.client.HTTPException) as e:
                reason = type(e).__name__
                log.info("공기계%s 이벤트 스트림 끊김: %s", self.cam.label, type(e).__name__)
            else:
                reason = "끝남"
            if self.connected and self._audit:
                self._audit.write("cam_disconnected", reason=reason)
            if self.connected or self._down_since is None:
                self._down_since, self._tries = time.monotonic(), 0
            self.connected = False
            self._tries += 1
            self._last_fail = reason
            now = time.monotonic()
            if now - self._down_since >= 30 and now - self._last_note >= 60:
                # 오래 못 붙으면 1분에 한 번 이유를 남긴다(앱 재시작·Wi-Fi·허용 IP 문제 구분)
                self._last_note = now
                log.info("공기계%s에 다시 붙는 중: %d초째, %d번 실패, 마지막 이유: %s", self.cam.label,
                         now - self._down_since, self._tries, reason)
            if time.monotonic() - started > 30:
                delay = 1.0
            self.stop.wait(delay)
            delay = min(delay * 2, 10.0)

    def _session(self):
        resp = self.cam.request("GET", "/events/stream", headers={"Accept": "text/event-stream"},
                                timeout=SSE_READ_TIMEOUT_S)
        conn = resp._homecam_conn
        try:
            if resp.status != 200:
                raise CameraUnavailable(f"상태 {resp.status}")
            self.connected = True
            down = round(time.monotonic() - self._down_since) if self._down_since is not None else None
            if down is None:
                log.info("공기계%s 이벤트 스트림 연결", self.cam.label)
            else:
                log.info("공기계%s 이벤트 스트림 연결(끊긴 지 %d초, %d번 실패, 마지막 이유: %s)", self.cam.label,
                         down, self._tries, self._last_fail)
            fail = dict(down_s=down, tries=self._tries if down is not None else None,
                        last_fail=self._last_fail if down is not None else None)
            self._down_since, self._tries, self._last_fail = None, 0, None
            self.state.camera.seen()
            if self.on_connect:
                self.on_connect()
            # 연결 직후: RPi 기준값을 공기계에 맞추고(REL-03), 상태를 한 번 읽는다
            self.cam.push_call_enabled(self.state.call_enabled)
            fresh = self._fetch_status()
            if self._audit:
                # start_reason: 앱이 마지막으로 켜진 이유(boot/update/restart/manual). 옛 앱이거나 상태를 못 읽으면 없음
                reason = self.state.camera.info.get("start_reason") if fresh else None
                self._audit.write("cam_connected", **fail, start_reason=reason)
            event, data = "message", []
            while not self.stop.is_set():
                line = resp.readline(64 * 1024)
                if not line:
                    raise CameraUnavailable("스트림이 끝났습니다")
                line = line.decode("utf-8", "replace").rstrip("\r\n")
                if not line:
                    if data:
                        self.handle(event, "\n".join(data))
                    event, data = "message", []
                elif line.startswith(":"):
                    self.state.camera.seen()
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
        finally:
            conn.close()

    def refresh_status(self):
        """설정을 바꾼 직후 상태를 바로 한 번 읽는다(백그라운드). 공기계 SSE status 는 10초마다라
        짧게 껐다 켠 소리 녹음(record_audio) 같은 변화가 빠질 수 있다(앱 0.3.9 는 바꿀 때 바로 보내지 않음).
        읽는 사이에 더 새 상태가 오면(이벤트 스트림, 겹친 다른 배경 읽기) 응답을 버리고 다시 읽는다(REFRESH_TRIES 번까지)"""
        threading.Thread(target=self._fetch_status, args=(REFRESH_TRIES,), name="camera-status", daemon=True).start()

    def _fetch_status(self, tries: int = 1) -> bool:
        """GET /status 를 읽어 상태에 반영한다. 읽는 사이에 다른 상태가 반영됐으면 이 응답은 더 옛 값일 수 있어 버리고
        다시 읽는다(tries 번까지, 모두 끼어들면 덮지 않음: 반영된 쪽이 더 새 값). 반환값: 공기계가 상태를 돌려줬는지
        (버린 것은 실패가 아니다). 공기계에 닿지 못하면 바로 그만둔다"""
        got = False
        for _ in range(max(1, tries)):
            if self.stop.is_set():
                break
            with self._st_lock:
                gen = self._st_gen
            try:
                status, obj = self.cam.json("GET", "/status")
            except CameraUnavailable:
                break
            if status != 200 or not isinstance(obj, dict):
                break
            got = True
            with self._st_lock:
                if self._st_gen != gen:
                    continue   # 그 사이 더 새 상태가 옴: 이 응답은 버리고 다시 읽는다
                self._st_gen += 1
                self.state.camera.update(obj)
            self._status_changed()
            break
        return got

    def _status_changed(self):
        self._audit_app_records(self.state.camera.info)
        self._log_caps(self.state.camera.info)
        self._log_hires(self.state.camera.info)
        if self.on_status:
            try:
                self.on_status(dict(self.state.camera.info))
            except Exception:
                log.exception("공기계 상태 처리 실패")

    def _log_caps(self, info: dict):
        """카메라 능력(IFC-05 camera_caps)이 처음 오거나 바뀌면 INFO 한 줄(PM 이 관리자 암호 없이 보려는 용도).
        고른 값만 검증해 적는다(state.caps_summary). null(카메라 꺼짐·아직 조회 전)은 적지 않고 마지막 줄도 지우지 않는다:
        카메라를 다시 켜도 능력이 같으면 다시 적지 않는다"""
        line = caps_summary(info.get("camera_caps"))
        if line is None or line == self._caps_logged:
            return
        self._caps_logged = line
        log.info("공기계%s 카메라 능력: %s", self.cam.label, line)

    NOISE_LOG_S = 60.0

    def _log_hires(self, info: dict, now: float | None = None):
        """분석 출력 키우기(IFC-05 breath_hires): 상태·까닭·크기가 처음 오거나 바뀌면 INFO 한 줄.
        움직임 감지 평상시 수준(motion_noise)은 켜기 전후를 견주려고, 그 상태가 바뀔 때와 그 뒤 약 1분에 한 번만 적는다.
        검증한 값만 적고(state.hires_summary·noise_summary) 호흡 값은 적지 않는다. null 은 적지 않고 마지막 줄도 지우지 않는다"""
        now = time.monotonic() if now is None else now
        line = hires_summary(info.get("breath_hires"), info.get("analysis_size"))
        changed = line is not None and line != self._hires_logged
        if changed:
            self._hires_logged = line
            log.info("공기계%s 호흡 분석 크게: %s", self.cam.label, line)
        noise = noise_summary(info.get("motion_noise"))
        if noise is not None and (changed or now >= self._noise_next):
            self._noise_next = now + self.NOISE_LOG_S
            log.info("공기계%s 움직임 감지 평상시: %s", self.cam.label, noise)

    def _audit_app_records(self, info: dict):
        """IFC-05 last_auto_start·last_crash 가 새로 바뀌었으면 감사 로그에 한 번 남긴다(received_ms·ts_ms 기준)."""
        a = info.get("last_auto_start")
        if isinstance(a, dict) and isinstance(a.get("received_ms"), int) and a["received_ms"] != self._seen_auto_start:
            self._seen_auto_start = a["received_ms"]
            if self._audit:
                self._audit.write("cam_auto_start", outcome=auto_start_result(a), trigger=a.get("trigger"),
                                  launch=a.get("launch"), notified=a.get("notified"),
                                  activity_s=_after_s(a, "activity_ms"), service_s=_after_s(a, "service_ms"),
                                  service_reason=a.get("service_reason"), received_ms=a["received_ms"])
        c = info.get("last_crash")
        if isinstance(c, dict) and isinstance(c.get("ts_ms"), int) and c["ts_ms"] != self._seen_crash:
            self._seen_crash = c["ts_ms"]
            if self._audit:
                self._audit.write("cam_crash", crash_ms=c["ts_ms"], type=c.get("type"), where=c.get("where"))

    def _access(self, obj: dict):
        """공기계 쪽 접속 기록(IFC SSE "access")을 감사 로그에 합친다. 공기계는 모든 요청을 보낸다.
        - 성공(result ok, 허용 IP = RPi): IP마다 하루에 한 번만(cam_access_ok). 새 IP가 보이면 바로 남는다
        - 실패: cam_access. 같은 IP·결과·경로는 1분에 한 번
        - 형식이 틀린 값은 버린다"""
        audit = self._audit
        if audit is None:
            return
        ip, method, path, status = obj.get("ip"), obj.get("method"), obj.get("path"), obj.get("status")
        if not (isinstance(ip, str) and 0 < len(ip) <= 45 and re.fullmatch(r"[0-9A-Fa-f:.]+", ip)):
            return
        if not (isinstance(method, str) and re.fullmatch(r"[A-Z]{1,8}", method)):
            return
        if not (isinstance(path, str) and path.startswith("/") and len(path) <= 200):
            return
        if type(status) is not int or not 100 <= status <= 599:
            return
        path = path.split("?", 1)[0]          # 쿼리(토큰이 들어올 수 있음)는 버린다
        result = obj.get("result")
        if not (isinstance(result, str) and re.fullmatch(r"[a-z_]{1,32}", result)):
            return
        ts = obj.get("ts_ms") if type(obj.get("ts_ms")) is int else None
        if result == "ok":
            if audit.once(("cam_access_ok", ip), 86400):
                audit.write("cam_access_ok", ip, port="cam", method=method, path=path, status=status, cam_ms=ts)
            return
        if audit.once(("cam_access", ip, result, method, path), 60):
            audit.write("cam_access", ip, port="cam", method=method, path=path, status=status,
                        result=result, cam_ms=ts)

    def handle(self, event: str, raw: str):
        """SSE 메시지 하나 처리(시험에서 직접 부르기도 한다).
        어떤 예외가 나도 그 메시지만 버리고 스트림은 계속 읽는다(BRS-01·02: 큰 정수·깊은 중첩으로 이벤트 스레드가 끝나
        감지·상태가 끊기지 않게). 로그는 예외 종류만, 같은 종류는 처음 한 번. 연결 종료(CameraUnavailable 등)는
        스트림을 읽는 쪽에서 나므로 여기서 가리지 않는다. Exception 만 잡아 중지 신호(KeyboardInterrupt 등)는 그대로 지나간다"""
        try:
            self._handle(event, raw)
        except Exception as e:
            kind = type(e).__name__
            if kind not in self._bad_kinds:
                self._bad_kinds.add(kind)
                log.warning("공기계%s 이벤트 하나를 버림(%s, %s). 같은 종류는 다시 남기지 않음", self.cam.label, event[:16], kind)

    def _handle(self, event: str, raw: str):
        self.state.camera.seen()
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            if event == "breath":
                self.state.camera.breath.reject()
            return
        if not isinstance(obj, dict):
            if event == "breath":
                self.state.camera.breath.reject()
            return
        if event == "detect":
            kind = obj.get("type")
            if kind not in ("motion", "sound"):
                return
            ts = obj.get("ts_ms")
            age_ms = 0
            if isinstance(ts, int):
                skew = time.time() * 1000 - ts
                # 시계 차이가 크면(1분 넘게) 받은 시각을 감지 시각으로 본다
                age_ms = int(skew) if 0 <= skew <= 60_000 else 0
            eid = obj.get("event_id")
            eid = eid if isinstance(eid, str) and 0 < len(eid) <= 64 else None
            self.state.report_detection(kind, eid, age_ms, obj.get("level"))
        elif event == "status":
            with self._st_lock:
                self._st_gen += 1
                self.state.camera.update(obj)
            self._status_changed()
        elif event == "access":
            self._access(obj)
        elif event == "breath":
            # 호흡수 추정(참고용): 형식·범위를 검사해 최신 값만 메모리에 둔다. 값은 로그에 남기지 않는다
            self.state.camera.breath.update(obj)
