"""점 움직임 기록 중계(BRP-01~04, 시험용). 관리자에게만(routes.ROUTES), 공기계 API(BRR-06)를 그대로 잇는다.

- 기록 내용(점 이동·센 횟수)은 RPi 의 디스크·캐시·로그·허브 응답·/api/state 에 두지 않는다
- 본문은 정해진 키만 공기계로 보내고, 응답도 정해진 키만 웹에 보낸다(센 횟수 n 은 어디에도 돌려주지 않음)
- 내려받기: 한 번에 하나, 크기 상한 40MB, 시간 한도(쓰기·읽기 대기 포함), 속도 제한. 메모리에는 64KB 조각 하나만 둔다
  내려받기는 지우지 않는다(BRX-03: 마지막 조각이 커널 버퍼에만 들어가고 PC 가 끊기면 기록을 잃음).
  화면이 "PC 에 저장됐는지 확인한 뒤 지우기"로 DELETE ?id= 를 부른다(id 가 다르면 공기계가 409 other_id)
- 다른 사이트에서 연 내려받기는 받지 않는다(BRX-01, Sec-Fetch-Site)
- 감사 기록에는 시작·내려받기·지움이 있었다는 사실만 남긴다(값 없음)
"""

from __future__ import annotations

import json
import logging
import re
import time

from ..camclient import CameraUnavailable

# 로그 이름은 다른 처리 파일과 같게 둔다(로그 형식에 로거 이름이 들어감)
log = logging.getLogger("homecam.server")

REC_KINDS = ("count_start", "count_end", "count_cancel", "count")
REC_STATUS_KEYS = ("state", "id", "elapsed_s", "max_s", "steps", "bytes", "stop_reason", "expires_in_s", "config_changed")
REC_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
REC_MAX_BYTES = 40 * 1024 * 1024 + 64 * 1024   # 공기계 상한 40MB + 머리 여유
REC_CHUNK = 64 * 1024
REC_RATE_BPS = 2 * 1024 * 1024   # 초당 보내는 양. 코어 1개(AES 명령 없음)에서 영상 중계·센서 수집기 몫을 남긴다(BRP-03)
REC_READ_TIMEOUT_S = 10          # 공기계에서 한 번 읽기
REC_TOTAL_S = 120                # 내려받기 전체(공기계 읽기·PC 쓰기 대기 포함, BRX-02)
REC_WRITE_TIMEOUT_S = 30         # PC 쓰기 한 번(server.STREAM_TIMEOUT_S 와 같음). 남은 전체 시간보다 길게 두지 않는다
REC_FETCH_SITES = ("same-origin", "none")   # Sec-Fetch-Site 가 있으면 이것만(주소창·화면의 링크)
REC_STATES = ("idle", "recording", "ready")
REC_WORD = re.compile(r"^[a-z_]{1,32}$")
REC_COUNT_MAX = 300


def _num(v, integer=False):
    """정수(또는 유한한 수)만. bool·문자열·무한대는 None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return int(v) if integer and isinstance(v, float) and v.is_integer() else (v if not integer or isinstance(v, int) else None)


def rec_status(obj) -> dict:
    """공기계 상태에서 정해진 키만, 정해진 형만(BRX-04). marks 는 종류·시각만(센 횟수는 넣지 않음)."""
    obj = obj if isinstance(obj, dict) else {}
    rid, reason = obj.get("id"), obj.get("stop_reason")
    out = {"state": obj.get("state") if obj.get("state") in REC_STATES else None,
           "id": rid if isinstance(rid, str) and REC_ID.match(rid) else None,
           "elapsed_s": _num(obj.get("elapsed_s")),
           "max_s": _num(obj.get("max_s"), True),
           "steps": _num(obj.get("steps"), True),
           "bytes": _num(obj.get("bytes"), True),
           "stop_reason": reason if isinstance(reason, str) and REC_WORD.match(reason) else None,
           "expires_in_s": _num(obj.get("expires_in_s")),
           "config_changed": obj.get("config_changed") if isinstance(obj.get("config_changed"), bool) else None}
    marks = obj.get("marks")
    out["marks"] = [{"kind": m.get("kind"), "t_ns": _num(m.get("t_ns"), True)} for m in marks
                    if isinstance(m, dict) and m.get("kind") in REC_KINDS][:200] if isinstance(marks, list) else []
    return out


def _int_in(v, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


class BreathRecMixin:
    def _rec_reply(self, status: int, obj, keys=None) -> int:
        if status == 200:
            obj = rec_status(obj) if keys is None else {k: obj.get(k) for k in keys} if isinstance(obj, dict) else {}
        return self.cam_reply(status, obj)

    def breath_rec_start(self):
        body = self.read_json(1024)
        if body is None:
            return self.audit("breath_rec_start", sid=self.sid, result="bad_body", **self.op_tag)
        max_s = body.get("max_s")
        if "max_s" in body and not _int_in(max_s, 60, 600):
            self.audit("breath_rec_start", sid=self.sid, result=400, **self.op_tag)   # 잘못 보낸 값은 적지 않음
            return self.send_json(400, {"ok": False, "error": "max_s 는 60~600 사이 정수입니다"})
        status, obj = self.cam_call("POST", "/breath/rec/start", {"max_s": max_s} if "max_s" in body else {})
        code = self._rec_reply(status, obj, ("id", "max_s"))
        self.audit("breath_rec_start", sid=self.sid, max_s=max_s, result=code, **self.op_tag)

    def breath_rec_stop(self):
        self.read_body(1024)
        code = self._rec_reply(*self.cam_call("POST", "/breath/rec/stop", {}))
        self.audit("breath_rec_stop", sid=self.sid, result=code, **self.op_tag)

    def breath_rec_mark(self):
        """표시 남기기. 감사에 남기지 않는다(BRP-04: 1분 세기 표시와 센 횟수는 측정에 딸린 값. tests/test_routes AUDIT_EXEMPT)"""
        body = self.read_json(1024)
        if body is None:
            return
        kind, n = body.get("kind"), body.get("n")
        if kind not in REC_KINDS or (kind == "count" and not _int_in(n, 0, REC_COUNT_MAX)):
            return self.send_json(400, {"ok": False, "code": "bad_mark", "error": "kind 또는 n 이 맞지 않습니다"})
        send = {"kind": kind, **({"n": n} if kind == "count" else {})}
        self._rec_reply(*self.cam_call("POST", "/breath/rec/mark", send), ("t_ns",))

    def breath_rec_status(self):
        self._rec_reply(*self.cam_call("GET", "/breath/rec/status"))

    def breath_rec_delete(self):
        self.read_body(1024)
        rid = self.query.get("id", [None])[0]
        if rid is not None and not REC_ID.match(rid):
            self.audit("breath_rec_delete", sid=self.sid, result=400, **self.op_tag)
            return self.send_json(400, {"ok": False})
        params = {"id": rid} if rid else None
        status, obj = self.cam_call("DELETE", "/breath/rec", None, params)
        code = self.cam_reply(status, {"ok": True} if status == 200 else obj)
        self.audit("breath_rec_delete", sid=self.sid, result=code, **self.op_tag)

    def breath_rec_file(self):
        """기록 파일을 PC 로 흘려보낸다. 지우지 않는다(다시 받을 수 있음. 지우기는 화면에서 따로).
        ?id= 가 있으면 그 기록일 때만 보낸다(화면이 지울 id 와 받은 파일이 같게)."""
        site = self.headers.get("Sec-Fetch-Site")
        if site is not None and site not in REC_FETCH_SITES:
            return self.send_json(403, {"ok": False, "code": "cross_site", "error": "이 화면에서 연 내려받기만 받습니다"})
        want = self.query.get("id", [None])[0]
        if want is not None and not REC_ID.match(want):
            return self.send_json(400, {"ok": False})
        lock = self.app.breath_rec_lock
        if not lock.acquire(blocking=False):
            return self.send_json(409, {"ok": False, "code": "download_busy", "error": "다른 내려받기가 진행 중입니다"})
        t0 = time.monotonic()
        try:
            result, sent, complete = self._rec_stream(t0, want)
            self.audit("breath_rec_download", sid=self.sid, bytes=sent, complete=complete,
                       secs=round(time.monotonic() - t0, 1), result=result, **self.op_tag)
        finally:
            lock.release()   # 감사 기록까지 남긴 뒤 푼다

    def _left(self, t0: float) -> float:
        return REC_TOTAL_S - (time.monotonic() - t0)

    def _rec_stream(self, t0: float, want: str | None) -> tuple[int, int, bool]:
        """(웹 상태 코드, 보낸 바이트, 끝까지 보냄)."""
        try:
            resp = self.unit.cam.request("GET", "/breath/rec/file", timeout=REC_READ_TIMEOUT_S)
        except CameraUnavailable:
            return self.cam_reply(0, None), 0, False
        conn = resp._homecam_conn
        try:
            if resp.status != 200:
                try:
                    obj = json.loads(resp.read(65536) or b"null")
                except (ValueError, OSError):
                    obj = None
                return self.cam_reply(resp.status, obj), 0, False
            rid = resp.getheader("X-Rec-Id") or ""
            try:
                length = int(resp.getheader("Content-Length") or "")
            except ValueError:
                length = -1
            if not REC_ID.match(rid) or not 0 < length <= REC_MAX_BYTES:
                # 길이를 모르면 끝까지 받았는지 알 수 없다. 너무 크면 받지 않는다
                log.info("점 움직임 기록%s: 파일 응답이 맞지 않아 받지 않음(길이 %s)", self.unit.cam.label,
                         "없음" if length < 0 else ("0" if length == 0 else "상한 넘음"))
                self.send_json(502, {"ok": False, "error": "공기계 기록 파일이 맞지 않습니다"})
                return 502, 0, False
            if want is not None and rid != want:
                # 화면이 본 기록과 다르다(그사이 새로 기록함). 받은 파일과 지울 id 가 어긋나지 않게 보내지 않는다
                self.send_json(409, {"ok": False, "code": "other_id", "error": "기록이 바뀌었습니다. 상태를 다시 읽으세요"})
                return 409, 0, False
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Disposition",
                             f'attachment; filename="breath-rec-{time.strftime("%Y%m%d-%H%M%S")}.hcbr"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            sent, why = 0, None
            while sent < length:
                left = self._left(t0)
                if left <= 0:
                    why = "시간 초과"
                    break
                # 읽기·쓰기 대기도 전체 한도 안에(BRX-02). 읽지 않는 PC 가 잠금을 오래 쥐지 못하게 조각마다 남은 시간으로 맞춘다
                try:
                    self.connection.settimeout(max(0.05, min(REC_WRITE_TIMEOUT_S, left)))
                    if conn.sock is not None:
                        conn.sock.settimeout(max(0.05, min(REC_READ_TIMEOUT_S, left)))
                except OSError:
                    pass
                try:
                    chunk = resp.read(min(REC_CHUNK, length - sent))
                except OSError:
                    chunk, why = b"", "공기계 읽기 실패"
                if not chunk:
                    why = why or "공기계가 덜 보냄"
                    break
                try:
                    self.wfile.write(chunk)
                except OSError:
                    why = "PC 가 끊음"
                    break
                sent += len(chunk)
                ahead = sent / REC_RATE_BPS - (time.monotonic() - t0)
                if ahead > 0:
                    time.sleep(max(0.0, min(ahead, 1.0, self._left(t0))))
            complete = sent == length
            if complete:
                try:
                    self.wfile.flush()
                except OSError:
                    complete, why = False, "PC 가 끊음"
            if not complete:
                log.info("점 움직임 기록%s: 내려받기를 끝내지 못함(%s)", self.unit.cam.label, why)
            return 200, sent, complete
        finally:
            conn.close()   # PC 쪽이 끊겼으면 공기계 연결도 바로 끊는다(공기계가 다 보낸 것으로 알지 않게)
