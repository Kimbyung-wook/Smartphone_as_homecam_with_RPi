"""보기·설정 처리: 화면 회전·반전(view), 공기계 설정 중계(호흡 측정 영역 따라 옮기기 포함), 렌즈 목록."""

from __future__ import annotations

import json
import logging
import re

from ..camclient import CameraUnavailable
from ..roifollow import same_roi, scale_roi

# 로그 이름은 나누기 전과 같게 둔다(로그 형식에 로거 이름이 들어감: "INFO homecam.server: ...")
log = logging.getLogger("homecam.server")

# 이 설정을 바꾸면 호흡 그래프에 경계를 남긴다. 지난 호흡수는 측정을 끌 때만 지운다(사용자 결정 2027-01-02)
BREATH_RESET_KEYS = ("breath_enabled", "breath_roi", "zoom", "lens_id", "breath_tune")
SECRET_KEY = re.compile(r"token|pass|secret|key$", re.I)   # 설정 변경 기록에서 값을 남기지 않을 키(허용 목록에 있어도)
# 설정 변경 기록에 값(이전 → 새)을 적어도 되는 공기계 설정(IFC-07). 여기 없는 키는 "***"(바뀜)만 적는다(기본은 안 적음).
# 측정값(호흡수 등)은 설정이 아니라 여기 올 일이 없다. 주소·토큰·기기 ID 같은 값은 넣지 않는다
CONFIG_LOG_VALUES = frozenset({
    "breath_enabled", "breath_hires", "breath_roi", "breath_tune", "call_accept", "face_count_enabled",
    "focus_af", "focus_mode", "focus_x", "focus_y", "fps", "hq_bitrate", "hq_height", "hq_width", "lens_id",
    "lq_bitrate", "lq_height", "lq_quota_gb", "lq_retention_days", "lq_segment_s", "lq_width", "max_event_s",
    "min_free_gb", "motion_enabled", "motion_sensitivity", "motion_zones", "night_hold_s", "night_mode",
    "night_off_lux", "night_on_lux", "night_source", "noise_mode", "post_roll_s", "pre_buffer_s", "record_audio",
    "sound_enabled", "sound_min_ms", "sound_threshold_dbfs", "thermal_guard", "total_quota_gb", "zoom",
})
LOG_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")   # 기록에 키 이름을 적는 모양. 아니면 "other" 개수로만
VIEW_KEYS = ("rotation", "flip_h", "flip_v")


class SettingsMixin:
    def view_get(self):
        upright = self.unit.state.camera.info.get("upright_rotation")
        return self.send_json(200, self.unit.view.get(upright))

    def view_put(self):
        upright = self.unit.state.camera.info.get("upright_rotation")
        body = self.read_json(1024)
        if body is None:   # 읽을 수 없는 본문(응답은 read_json 이 보냄). 거절도 남긴다
            return self.audit_op("view_change", "bad_body", sid=self.sid, keys=[], **self.op_tag)
        # 보낸 값만 바꾼다(회전만 보내는 예전 웹도 그대로 동작)
        sent = {k: body[k] for k in VIEW_KEYS if k in body} if isinstance(body, dict) else {}
        before = self.unit.view.get(upright)
        out = self.unit.view.set(upright=upright, **sent) if sent else None
        if out is None:
            # 거절: 잘못 보낸 값은 적지 않고 어떤 칸이었는지만
            self.audit_op("view_change", 400, sid=self.sid, keys=sorted(sent), **self.op_tag)
            return self.send_json(400, {"ok": False, "error": "회전은 auto, 0, 90, 180, 270 중 하나, "
                                        "반전(flip_h, flip_v)은 true 또는 false 입니다"})
        log.info("화면 회전%s %s, 좌우 반전 %s, 상하 반전 %s", self.unit.cam.label,
                 "자동" if out["rotation"] == "auto" else f"{out['rotation']}°",
                 "켬" if out["flip_h"] else "끔", "켬" if out["flip_v"] else "끔")
        changes = {k: [before.get(k), out[k]] for k in VIEW_KEYS if before.get(k) != out[k]}   # 실제로 바뀐 것만
        self.audit_op("view_change", 200, sid=self.sid, rotation=out["rotation"], flip_h=out["flip_h"],
                   flip_v=out["flip_v"], changes=changes, **self.op_tag)
        return self.send_json(200, out)

    def config_get(self):
        return self.cam_json("GET", "/config")

    def config_put(self):
        body = self.read_json(64 * 1024)
        if body is None:   # 읽을 수 없는 본문(응답은 read_json 이 보냄). 거절도 남긴다
            return self.audit_op("config_change", "bad_body", sid=self.sid, keys=[], **self.op_tag)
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
                # 측정 조건을 바꿈: 그래프 경계. 측정을 끈 때만 지난 호흡수(회색 숫자)를 지운다. 같은 값을 다시 보낸 것은 바뀐 것이 아님
                if any(k in send and send[k] != (before or {}).get(k) for k in BREATH_RESET_KEYS):
                    u.state.camera.breath.forget_bpm(stop=send.get("breath_enabled") is False)
                if "breath_roi" in body:
                    u.roi.drawn(obj.get("breath_roi"), obj)   # 새로 그림(또는 지움): 기억을 바꾼다
                elif plan:
                    obj, follow = self.follow_zoom(plan, obj)
            self.cam_reply(status, {**obj, "roi_follow": follow} if follow else obj)
        if status == 200:
            self.unit.events.refresh_status()   # 바뀐 값(소리 녹음 등)을 화면과 기록에 바로 반영
        extra = {"roi_follow": follow["result"]} if follow else {}
        if before is None:
            extra["before_unknown"] = True   # 바꾸기 전 설정을 읽지 못함: 이전 값은 null 로 두고 지어내지 않는다
        accepted = obj if status == 200 and isinstance(obj, dict) else None
        self.audit_op("config_change", status, sid=self.sid, keys=log_keys(send),
                      changes=config_changes(before, send, accepted), **self.op_tag, **extra)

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


def log_keys(body: dict) -> list:
    """보낸 키 이름(기록용). 모양이 이상한 키는 이름 대신 "other"."""
    keys = sorted({k if isinstance(k, str) and LOG_KEY.match(k) else "other" for k in body if k != "version"})
    return keys[:40]


def config_changes(before: dict | None, body: dict, accepted: dict | None = None) -> dict:
    """설정 변경 기록: 바뀐 키의 [이전, 새] 값.
    - 새 값: 공기계가 받아들인 설정(accepted, 성공일 때)에 있으면 그 값, 아니면 보낸 값(거절·실패면 하려던 값)
    - 실제로 바뀐 것만(이전과 같으면 뺌). 이전을 모르면(before None) null 로 두고 부르는 쪽이 before_unknown 을 남긴다
    - 허용 목록(CONFIG_LOG_VALUES)에 없거나 비밀값처럼 보이는 키는 값 대신 "***"(바뀜)
    - 모양이 이상한 키는 이름도 적지 않고 "other" 하나로"""
    out = {}
    for k in sorted((k for k in body if isinstance(k, str)), key=str)[:40]:
        if k == "version":
            continue
        new = accepted[k] if isinstance(accepted, dict) and k in accepted else body[k]
        old = before.get(k) if isinstance(before, dict) else None
        if isinstance(before, dict) and old == new:
            continue
        name = k if LOG_KEY.match(k) else "other"
        if name not in CONFIG_LOG_VALUES or SECRET_KEY.search(name):
            out[name] = "***"
        else:
            out[name] = [_short(old), _short(new)]
    if any(not isinstance(k, str) for k in body):
        out["other"] = "***"
    return out


def _short(v):
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    if isinstance(v, str) and len(v) > 60:
        return v[:60] + "…"
    if isinstance(v, float):
        return round(v, 4)
    return v
