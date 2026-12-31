"""줌을 바꾸면 호흡 측정 영역(IFC-07 breath_roi)을 같은 자리로 옮긴다. 공기계마다 따로 기억한다.

- 줌은 화면 가운데 기준 확대다. breath_roi [x, y, w, h]는 회전 전 분석 화면 비율(0~1)
  - k = 새 줌 / 기준 줌. x' = 0.5 + (x - 0.5)·k, y'도 같고, w' = w·k, h' = h·k. 화면 밖은 잘라 낸다
  - 늘 "사용자가 그린 영역과 그때의 줌·렌즈"(기준)에서 계산한다. 1배 → 1.5배 → 1배면 잘린 부분까지 처음 영역으로 돌아온다
- 기준을 바꾸는 때
  - 사용자가 새로 그리면(breath_roi 를 보냄) 그 영역과 지금 줌·렌즈. 지우면(null) 기억을 버린다
  - 공기계의 breath_roi 가 마지막으로 계산해 보낸 값과 다르면(다른 곳에서 바꿈) 기억을 버리고 지금 값을 기준으로
- 옮기지 못하는 때: 잘라 낸 뒤 너비·높이가 0.05(공기계 최소) 미만(too_small), 화면 밖(outside), 렌즈가 다름(lens)
  - 억지로 만들지 않는다. 같은 요청에 breath_roi null(영역 없음)을 넣고, 기준은 남겨 둔다
    (기준 줌·렌즈로 돌아오면 다시 옮겨진다). 관리자 화면에 "다시 그려 달라"를 보인다(redraw)
- 파일: <state_dir>/roi_follow.json(둘째 공기계부터 roi_follow-<id>.json). 바뀔 때만 쓴다. 못 쓰면 메모리에만
"""

from __future__ import annotations

import json
import logging
import math
import threading
from pathlib import Path

log = logging.getLogger(__name__)

MIN_SIDE = 0.05   # 공기계가 받는 최소 너비·높이(IFC-07 breath_roi)
EPS = 1e-6        # 공기계가 돌려준 값과 비교할 때 허용 차이(소수 표현 차이)
REASONS = ("too_small", "outside", "lens")


def valid_roi(r) -> bool:
    return (isinstance(r, list) and len(r) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in r)
            and all(0 <= v <= 1 for v in r) and r[2] > 0 and r[3] > 0)


def _zoom(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        return None
    return float(v)


def same_roi(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return valid_roi(a) and valid_roi(b) and all(abs(x - y) <= EPS for x, y in zip(a, b))


def scale_roi(roi: list, k: float) -> tuple[list | None, str | None]:
    """가운데 기준으로 k배. (새 영역, None) 또는 (None, 못 옮긴 까닭 too_small·outside)."""
    x0, y0 = 0.5 + (roi[0] - 0.5) * k, 0.5 + (roi[1] - 0.5) * k
    x1, y1 = 0.5 + (roi[0] + roi[2] - 0.5) * k, 0.5 + (roi[1] + roi[3] - 0.5) * k
    cx0, cy0, cx1, cy1 = max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)
    if cx1 <= cx0 or cy1 <= cy0:
        return None, "outside"
    # 소수 6자리로. 반올림으로 1을 넘지 않게 너비·높이를 남은 만큼으로 줄인다(공기계는 x + w ≤ 1 만 받음)
    x, y = round(cx0, 6), round(cy0, 6)
    w, h = min(round(cx1 - cx0, 6), round(1 - x, 6)), min(round(cy1 - cy0, 6), round(1 - y, 6))
    if w < MIN_SIDE or h < MIN_SIDE:
        return None, "too_small"
    return [x, y, w, h], None


class RoiFollow:
    def __init__(self, path: Path | None, label: str = ""):
        self.path, self.label = path, label
        self.lock = threading.Lock()   # 읽기 → 계산 → 공기계에 보내기 → 기억을 한 번에 하나씩(server 가 잡는다)
        self.base: dict | None = None  # {"roi", "zoom", "lens"}: 사용자가 그린 영역과 그때의 줌·렌즈
        self.sent = None               # 마지막으로 공기계에 보낸(공기계가 받아들인) breath_roi. null 이면 영역 없음
        self.redraw: str | None = None  # 옮기지 못한 까닭(REASONS). 다시 그리거나 다시 옮겨지면 None
        self._load()

    # ---- 파일 ----
    def _load(self):
        if not self.path:
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("측정 영역 기억%s을 읽지 못했습니다(기억 없음으로 시작): %s", self.label, e)
            return
        if not isinstance(obj, dict):
            return
        b = obj.get("base")
        if (isinstance(b, dict) and valid_roi(b.get("roi")) and _zoom(b.get("zoom"))
                and isinstance(b.get("lens"), str)):
            self.base = {"roi": [float(v) for v in b["roi"]], "zoom": float(b["zoom"]), "lens": b["lens"]}
            s = obj.get("sent")
            self.sent = [float(v) for v in s] if valid_roi(s) else None
            r = obj.get("redraw")
            self.redraw = r if r in REASONS else None

    def _save(self):
        if not self.path:
            return
        obj = {"base": self.base, "sent": self.sent, "redraw": self.redraw} if self.base else {}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("측정 영역 기억%s을 저장하지 못했습니다(메모리에만): %s", self.label, e)

    def _set(self, base, sent, redraw):
        if (base, sent, redraw) != (self.base, self.sent, self.redraw):
            self.base, self.sent, self.redraw = base, sent, redraw
            self._save()

    # ---- 계산 ----
    def plan(self, before: dict | None, body: dict) -> dict | None:
        """줌·렌즈를 바꾸는 요청이면 같이 보낼 breath_roi 를 정한다. 할 일이 없으면 None.
        {"roi": 보낼 값(list 또는 None), "reason": 못 옮긴 까닭 또는 None, "base": 계산에 쓴 기준, "zoom": 새 줌}"""
        if not isinstance(before, dict) or "breath_roi" in body or not ("zoom" in body or "lens_id" in body):
            return None
        cur_roi, cur_zoom, cur_lens = before.get("breath_roi"), _zoom(before.get("zoom")), before.get("lens_id")
        if not isinstance(cur_lens, str):
            return None
        base = self.base
        if base is None or not same_roi(cur_roi, self.sent):
            # 기억이 없거나 공기계 값이 마지막으로 보낸 값과 다르다: 지금 값을 기준으로
            if not valid_roi(cur_roi) or cur_zoom is None:
                return None   # 영역이 없거나(또는 모르는 값) 줌을 모르면 아무것도 하지 않는다
            base = {"roi": [float(v) for v in cur_roi], "zoom": cur_zoom, "lens": cur_lens}
        new_lens = body.get("lens_id", cur_lens)
        new_zoom = _zoom(body["zoom"]) if "zoom" in body else (cur_zoom if new_lens == cur_lens else None)
        if new_lens != base["lens"]:
            roi, reason = None, "lens"
        elif new_zoom is None:
            return None   # 줌 값이 이상하면 공기계가 거절한다. 영역은 건드리지 않는다
        elif new_zoom == base["zoom"]:
            roi, reason = list(base["roi"]), None   # 기준 줌으로 돌아옴: 처음 영역 그대로
        else:
            roi, reason = scale_roi(base["roi"], new_zoom / base["zoom"])
        return {"roi": roi, "reason": reason, "base": base, "zoom": new_zoom, "changed": not same_roi(roi, cur_roi)}

    def applied(self, plan: dict, result: dict):
        """공기계가 받아들인 뒤: 기준·보낸 값·안내를 기억한다."""
        self._set(plan["base"], result.get("breath_roi") if valid_roi(result.get("breath_roi")) else None,
                  plan["reason"])

    def drawn(self, roi, cfg: dict | None):
        """사용자가 새로 그리거나(roi) 지웠을 때(None). cfg 는 공기계가 돌려준 설정(그때의 줌·렌즈)."""
        z = _zoom(cfg.get("zoom")) if isinstance(cfg, dict) else None
        lens = cfg.get("lens_id") if isinstance(cfg, dict) else None
        if valid_roi(roi) and z is not None and isinstance(lens, str):
            self._set({"roi": [float(v) for v in roi], "zoom": z, "lens": lens}, [float(v) for v in roi], None)
        else:
            self._set(None, None, None)

    def view(self) -> dict:
        """관리자 상태(/api/state roi_follow). redraw: 다시 그려 달라고 보일 까닭(없으면 None)."""
        return {"redraw": self.redraw}
