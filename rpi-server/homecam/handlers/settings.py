"""보기·설정 처리: 화면 회전·반전(view), 공기계 설정 중계(호흡 측정 영역 따라 옮기기 포함), 렌즈 목록."""

from __future__ import annotations

import json
import logging
import re

from ..camclient import CameraUnavailable
from ..roifollow import same_roi, scale_roi

# 로그 이름은 나누기 전과 같게 둔다(로그 형식에 로거 이름이 들어감: "INFO homecam.server: ...")
log = logging.getLogger("homecam.server")

# 이 설정을 바꾸면 지난 호흡수를 지운다(사용자 결정 2027-01-01: 다른 조건에서 잰 숫자를 남기지 않음)
BREATH_RESET_KEYS = ("breath_enabled", "breath_roi", "zoom", "lens_id", "breath_tune")
SECRET_KEY = re.compile(r"token|pass|secret|key$", re.I)   # 설정 변경 기록에서 값을 남기지 않을 키


class SettingsMixin:
    def view_get(self):
        upright = self.unit.state.camera.info.get("upright_rotation")
        return self.send_json(200, self.unit.view.get(upright))

    def view_put(self):
        upright = self.unit.state.camera.info.get("upright_rotation")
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

    def config_get(self):
        return self.cam_json("GET", "/config")

    def config_put(self):
        body = self.read_json(64 * 1024)
        if body is None:
            return
        return self.put_config(body)

    def lenses(self):
        # 공기계가 실제로 쓸 수 있는 렌즈 목록(기종마다 다름). 고른 값은 /api/config 의 lens_id·zoom 으로 보낸다
        return self.cam_json("GET", "/lenses")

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
