"""영상 처리: 실시간 영상(fMP4 중계), 녹화 파일·썸네일, 타임라인, 영상통화 시그널링, 공기계 요청 도우미."""

from __future__ import annotations

import logging
import re
import time
import urllib.parse

from .. import live
from ..camclient import CameraUnavailable
from ..state import call_accepts

# 로그 이름은 나누기 전과 같게 둔다(로그 형식에 로거 이름이 들어감: "INFO homecam.server: ...")
log = logging.getLogger("homecam.server")

# 공기계 녹화 ID 형식(IFC). 경로 문자(., /)는 받지 않는다(SECR-15)
MEDIA_ID = re.compile(r"^(lq|hq)_\d{1,16}_\d{1,16}(_(m|s|ms)_\d{1,16})?$")
PASS_MEDIA_HEADERS = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                      "Last-Modified", "ETag")
SEGMENT_KEYS = ("id", "start_ms", "end_ms", "bytes")
MAX_TIMELINE_SPAN_MS = 2 * 86400 * 1000


class MediaMixin:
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

    def media_file(self):
        path = urllib.parse.urlsplit(self.path).path
        mid = path[len("/api/media/"):]
        if MEDIA_ID.match(mid):
            # 재생은 구간 요청이 여러 번 온다. 같은 세션·같은 파일은 30분에 한 번만 남긴다
            self.audit_once(("media", self.sid, self.unit.id, mid), 1800, "rec_view", sid=self.sid, id=mid,
                            cam=self.cam_field)
        return self.media(f"/recordings/{mid}.mp4", mid)

    def thumb_file(self):
        path = urllib.parse.urlsplit(self.path).path
        mid = path[len("/api/thumb/"):]
        if MEDIA_ID.match(mid):
            # 썸네일은 한꺼번에 많이 온다. 세션마다 30분에 한 번만 남긴다
            self.audit_once(("thumb", self.sid, self.unit.id), 1800, "thumb_view", sid=self.sid, id=mid,
                            cam=self.cam_field)
        return self.media(f"/recordings/{mid}/thumb.jpg", mid)

    def call_hangup(self):
        app = self.app
        self.read_body(1024)
        if self.role != "admin" and self.sess["nonce"] != app.call_nonce:
            # 손님은 자기 세션이 건 통화만 끊는다(관리자 시간이 통화 중에 끝난 경우)
            return self.send_json(403, {"ok": False, "elevate": True, "error": "관리자 암호가 필요합니다"})
        if "cam" not in self.query and app.call_cam in app.units:
            self.unit = app.units[app.call_cam]   # cam 을 주지 않으면 마지막으로 통화를 건 공기계
        self.audit("call_hangup", sid=self.sid, cam=self.cam_field)
        return self.cam_json("POST", "/call/hangup", {})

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
            return self.audit("call_start", sid=self.sid, result="bad_body", **self.op_tag)
        if not self.app.state.call_enabled:
            # 공기계도 막지만 RPi에서 먼저 막는다(VIEW-08)
            self.audit("call_start", sid=self.sid, result=403, why="call_not_enabled", **self.op_tag)
            return self.send_json(403, {"ok": False, "error": "영상통화가 허용되어 있지 않습니다"})
        if not call_accepts(self.unit.state.camera):
            self.audit("call_start", sid=self.sid, result=403, why="call_not_accepted", **self.op_tag)
            return self.send_json(403, {"ok": False, "error": "이 공기계는 통화 받기가 꺼져 있습니다", "code": "call_not_accepted"})
        sdp = body.get("sdp")
        if not isinstance(sdp, str) or len(sdp) > 60_000:
            self.audit("call_start", sid=self.sid, result=400, **self.op_tag)
            return self.send_json(400, {"ok": False})
        self.app.call_cam = self.unit.id
        self.app.call_nonce = self.sess["nonce"]
        status = self.cam_json("POST", "/call/offer", {"sdp": sdp})
        self.audit("call_start", sid=self.sid, result=status, **self.op_tag)


def _items(obj) -> list[dict]:
    """공기계 목록 응답: 배열 그대로이거나 {"recordings": [...]} / {"segments": [...]} 형태."""
    if isinstance(obj, dict):
        for k in ("recordings", "segments", "items", "events"):
            if isinstance(obj.get(k), list):
                obj = obj[k]
                break
    return [x for x in obj if isinstance(x, dict)] if isinstance(obj, list) else []
