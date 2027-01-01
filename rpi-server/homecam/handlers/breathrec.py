"""점 움직임 기록 중계(BRP-01~04, 시험용). 관리자에게만(routes.ROUTES), 공기계 API(BRR-06)를 그대로 잇는다.

- 기록 내용(점 이동·센 횟수)은 RPi 의 디스크·캐시·로그·허브 응답·/api/state 에 두지 않는다
- 본문은 정해진 키만 공기계로 보내고, 응답도 정해진 키만 웹에 보낸다(센 횟수 n 은 어디에도 돌려주지 않음)
- 내려받기: 한 번에 하나, 크기 상한 40MB, 시간 한도, 속도 제한. 메모리에는 64KB 조각 하나만 둔다
  PC 에 마지막 바이트까지 쓰면 그 기록의 id 로 DELETE 를 보낸다(계약 1: 지우는 주체는 RPi, id 가 다르면 공기계가 409)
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
REC_TOTAL_S = 120                # 내려받기 전체
REC_COUNT_MAX = 300


def rec_status(obj) -> dict:
    """공기계 상태에서 정해진 키만. marks 는 종류·시각만(센 횟수는 넣지 않음)."""
    obj = obj if isinstance(obj, dict) else {}
    out = {k: obj.get(k) for k in REC_STATUS_KEYS}
    marks = obj.get("marks")
    out["marks"] = [{"kind": m.get("kind"), "t_ns": m.get("t_ns")} for m in marks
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
            return
        max_s = body.get("max_s")
        if "max_s" in body and not _int_in(max_s, 60, 600):
            return self.send_json(400, {"ok": False, "error": "max_s 는 60~600 사이 정수입니다"})
        status, obj = self.cam_call("POST", "/breath/rec/start", {"max_s": max_s} if "max_s" in body else {})
        code = self._rec_reply(status, obj, ("id", "max_s"))
        self.audit("breath_rec_start", sid=self.sid, max_s=max_s, result=code, cam=self.cam_field)

    def breath_rec_stop(self):
        self.read_body(1024)
        self._rec_reply(*self.cam_call("POST", "/breath/rec/stop", {}))

    def breath_rec_mark(self):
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
            return self.send_json(400, {"ok": False})
        params = {"id": rid} if rid else None
        status, obj = self.cam_call("DELETE", "/breath/rec", None, params)
        code = self.cam_reply(status, {"ok": True} if status == 200 else obj)
        self.audit("breath_rec_delete", sid=self.sid, result=code, cam=self.cam_field)

    def breath_rec_file(self):
        """기록 파일을 PC 로 흘려보낸다. 끝까지 쓰면 그 id 로 지운다. 끊기면 지우지 않는다(다시 받을 수 있음)."""
        lock = self.app.breath_rec_lock
        if not lock.acquire(blocking=False):
            return self.send_json(409, {"ok": False, "code": "download_busy", "error": "다른 내려받기가 진행 중입니다"})
        t0 = time.monotonic()
        sent, complete, deleted, result = 0, False, False, 0
        try:
            result, sent, complete, rid = self._rec_stream(t0)
            if complete:
                s, _ = self.cam_call("DELETE", "/breath/rec", None, {"id": rid})
                deleted = s == 200
                if not deleted:
                    log.info("점 움직임 기록%s: 받은 뒤 지우지 못함(공기계 응답 %s, 30분 뒤 저절로 지워짐)", self.unit.cam.label, s)
            self.audit("breath_rec_download", sid=self.sid, bytes=sent, complete=complete, deleted=deleted,
                       secs=round(time.monotonic() - t0, 1), result=result, cam=self.cam_field)
        finally:
            lock.release()   # 감사 기록까지 남긴 뒤 푼다

    def _rec_stream(self, t0: float) -> tuple[int, int, bool, str | None]:
        """(웹 상태 코드, 보낸 바이트, 끝까지 보냄, 기록 id)."""
        try:
            resp = self.unit.cam.request("GET", "/breath/rec/file", timeout=REC_READ_TIMEOUT_S)
        except CameraUnavailable:
            return self.cam_reply(0, None), 0, False, None
        conn = resp._homecam_conn
        try:
            if resp.status != 200:
                try:
                    obj = json.loads(resp.read(65536) or b"null")
                except (ValueError, OSError):
                    obj = None
                return self.cam_reply(resp.status, obj), 0, False, None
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
                return 502, 0, False, None
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Disposition",
                             f'attachment; filename="breath-rec-{time.strftime("%Y%m%d-%H%M%S")}.hcbr"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.stream_timeout()
            sent, why = 0, None
            while sent < length:
                if time.monotonic() - t0 > REC_TOTAL_S:
                    why = "시간 초과"
                    break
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
                    time.sleep(min(ahead, 1.0))
            complete = sent == length
            if complete:
                try:
                    self.wfile.flush()
                except OSError:
                    complete, why = False, "PC 가 끊음"
            if not complete:
                log.info("점 움직임 기록%s: 내려받기를 끝내지 못함(%s). 지우지 않음", self.unit.cam.label, why)
            return 200, sent, complete, rid
        finally:
            conn.close()   # PC 쪽이 끊겼으면 공기계 연결도 바로 끊는다(공기계가 다 보낸 것으로 알지 않게)
