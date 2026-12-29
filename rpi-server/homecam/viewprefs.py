"""웹 보기 설정(VIEW-10 화면 회전, 좌우·상하 반전). RPi에 저장해 모든 시청자에게 같게 보인다.

- 회전: "auto"(기본) 또는 0·90·180·270. auto 면 공기계가 알려 주는 자세(IFC-05 upright_rotation)로 돌린다.
  공기계가 모르면(null: 처음부터 눕혀 둠, 옛 앱) 직전에 실제로 돌렸던 각도(last)를 유지한다.
  last 는 자동일 때 받은 자세와 수동으로 고른 각도 중 마지막 것. 한 번도 없으면 0°.
  last 는 바뀔 때만 파일에 쓴다
- 반전: flip_h(좌우)·flip_v(상하), 기본 끔. 회전을 적용한 뒤 보이는 화면 기준으로 뒤집는다.
  예전 파일(반전 값 없음)은 둘 다 끔으로 읽는다

- 공기계 촬영·녹화와 공기계 설정(IFC-07)에는 보내지 않는다. 웹이 표시만 돌린다
- 파일: <state_dir>/view.json. 바뀔 때만 쓴다(SD카드 쓰기 최소)
- 파일을 쓸 수 없으면 메모리에만 두고 경고를 남긴다(재시작하면 0°)
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)

ROTATIONS = (0, 90, 180, 270)
AUTO = "auto"
KEEP = object()   # set() 에서 보내지 않은 값(그대로 둠)


def valid(rot) -> bool:
    return rot == AUTO or (type(rot) is int and rot in ROTATIONS)


class ViewPrefs:
    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.rotation: int | str = AUTO
        self.last: int | None = None     # 직전에 실제로 돌렸던 각도(재시작 뒤에도 유지)
        self.flip_h = False
        self.flip_v = False
        self._load()

    def _load(self):
        if not self.path:
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("보기 설정을 읽지 못했습니다(기본값 사용): %s", e)
            return
        rot = obj.get("rotation") if isinstance(obj, dict) else None
        if valid(rot):
            self.rotation = rot
        last = obj.get("last") if isinstance(obj, dict) else None
        if type(last) is int and last in ROTATIONS:
            self.last = last
        for k in ("flip_h", "flip_v"):
            v = obj.get(k) if isinstance(obj, dict) else None
            if type(v) is bool:
                setattr(self, k, v)

    def get(self, upright=None) -> dict:
        """rotation: 고른 값, effective: 지금 실제로 돌릴 각도, upright: 공기계가 알려 준 자세(모르면 None),
        held: 자동인데 자세를 몰라 직전 각도(last)를 유지하는 중인지. flip_h·flip_v: 좌우·상하 반전."""
        up = upright if type(upright) is int and upright in ROTATIONS else None
        with self.lock:
            if self.rotation == AUTO and up is not None and up != self.last:
                self.last = up
                self._save()
            rot, last = self.rotation, self.last
            flips = {"flip_h": self.flip_h, "flip_v": self.flip_v}
        if rot != AUTO:
            return {"rotation": rot, "effective": rot, "upright": up, "held": False, **flips}
        if up is not None:
            return {"rotation": rot, "effective": up, "upright": up, "held": False, **flips}
        return {"rotation": rot, "effective": last or 0, "upright": None, "held": last is not None, **flips}

    def set(self, rotation=KEEP, upright=None, flip_h=KEEP, flip_v=KEEP) -> dict | None:
        """보낸 값만 바꾸고 결과를 돌려준다. 값이 잘못되거나 아무것도 보내지 않으면 None."""
        if rotation is KEEP and flip_h is KEEP and flip_v is KEEP:
            return None
        if rotation is not KEEP and not valid(rotation):
            return None
        if any(f is not KEEP and type(f) is not bool for f in (flip_h, flip_v)):
            return None
        with self.lock:
            changed = False
            if rotation is not KEEP and rotation != self.rotation:
                self.rotation = rotation
                if rotation != AUTO:
                    self.last = rotation
                changed = True
            for k, v in (("flip_h", flip_h), ("flip_v", flip_v)):
                if v is not KEEP and v != getattr(self, k):
                    setattr(self, k, v)
                    changed = True
            if changed:
                self._save()
        return self.get(upright)

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"rotation": self.rotation, "last": self.last,
                                       "flip_h": self.flip_h, "flip_v": self.flip_v}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("보기 설정을 저장하지 못했습니다(메모리에만 둠): %s", e)
