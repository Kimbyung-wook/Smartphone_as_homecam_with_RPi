"""얼굴 잡힘 세기 중계(BRE-08 1단계, 관리자 시험 도구). 관리자에게만(routes.ROUTES).

- 공기계는 face_count 를 GET /status 에만 싣는다(SSE status 에는 없음). RPi 는 이 값을 상태(state)에 두지 않고,
  관리자가 화면을 펼쳐 둔 동안에만 공기계에서 바로 읽어 정해진 키·형만 넘긴다
  → 손님 상태·허브 응답·로그·디스크에 들어갈 길이 없다
- 다시 세기(POST /face-count/reset)도 관리자만. 같은 출처·로그인·관리자 확인은 Handler.api 가 먼저 한다
- 켜고 끄기(face_count_enabled)는 기존 설정 저장(/api/config)으로 한다
"""

from __future__ import annotations

import re

FACE_STATES = ("off", "on", "stopped", "unsupported", "failed", "not_applied")
FACE_MODES = ("simple", "full")
FACE_RESET = ("start", "enable", "user", "lens", "zoom", "roi")
FACE_INT_KEYS = ("frames", "face_frames", "weak_frames", "multi_frames", "longest_run_ms", "counted_ms")
FACE_WORD = re.compile(r"^[a-z_]{1,32}$")
FACE_BINS_MAX = 10


def _int(v):
    """0 이상 정수만(bool 은 뺌). 아니면 None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 2 ** 53 else None


def _frac(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 else None


def face_count_view(obj) -> dict | None:
    """공기계 face_count 에서 정해진 키·형만. 숫자 합계와 정해진 이름뿐(얼굴 위치·모양은 계약에도 없고 넘기지도 않음)."""
    if not isinstance(obj, dict):
        return None
    out = {"state": obj.get("state") if obj.get("state") in FACE_STATES else None,
           "mode": obj.get("mode") if obj.get("mode") in FACE_MODES else None,
           "reset_reason": obj.get("reset_reason") if obj.get("reset_reason") in FACE_RESET else None}
    for k in FACE_INT_KEYS:
        out[k] = _int(obj.get(k))
    for half in ("day", "night"):
        h = obj.get(half) if isinstance(obj.get(half), dict) else {}
        out[half] = {"frames": _int(h.get("frames")), "face_frames": _int(h.get("face_frames"))}
    edges, bins = obj.get("size_edges"), obj.get("size_frames")
    edges = [_frac(x) for x in edges][:FACE_BINS_MAX] if isinstance(edges, list) else []
    bins = [_int(x) for x in bins][:FACE_BINS_MAX + 1] if isinstance(bins, list) else []
    ok = edges and None not in edges and len(bins) == len(edges) + 1 and None not in bins
    out["size_edges"], out["size_frames"] = (edges, bins) if ok else ([], [])
    roi = obj.get("roi") if isinstance(obj.get("roi"), dict) else {}
    out["roi"] = {k: _int(roi.get(k)) for k in ("in", "out", "none")}
    for k in ("score_min", "score_max"):
        v = obj.get(k)
        out[k] = v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100 else None
    chk = obj.get("check") if isinstance(obj.get("check"), dict) else {}
    out["check"] = {k: chk.get(k) if isinstance(chk.get(k), str) and FACE_WORD.match(chk.get(k)) else None
                    for k in ("scene_mode", "control_mode")}
    return out


def face_caps_view(caps) -> dict:
    """camera_caps 의 얼굴 찾기 능력만."""
    caps = caps if isinstance(caps, dict) else {}
    modes = caps.get("face_modes")
    modes = [m for m in modes if m in ("off",) + FACE_MODES][:3] if isinstance(modes, list) else None
    mx = caps.get("face_max")
    return {"face_modes": modes, "face_max": mx if isinstance(mx, int) and not isinstance(mx, bool) and 0 <= mx <= 100 else None}


class FaceCountMixin:
    def face_count_get(self):
        """GET /api/face-count: 공기계 GET /status 에서 face_count 와 얼굴 능력만. 옛 앱(키 없음)이면 face_count: null."""
        status, obj = self.cam_call("GET", "/status")
        if status != 200 or not isinstance(obj, dict):
            return self.cam_reply(status, obj)
        self.send_json(200, {"face_count": face_count_view(obj.get("face_count")),
                             **face_caps_view(obj.get("camera_caps"))})

    def face_count_reset(self):
        """POST /api/face-count/reset: 본문 없음(받아도 버림). 0 으로 돌린 face_count 만."""
        self.read_body(1024)
        status, obj = self.cam_call("POST", "/face-count/reset", {})
        if status != 200:
            code = self.cam_reply(status, obj)
        else:
            self.send_json(200, {"face_count": face_count_view(obj)})
            code = 200
        self.audit("face_count_reset", sid=self.sid, result=code, cam=self.cam_field)   # 한 일만(값 없음)
