"""웹 보기 설정(VIEW-10 화면 회전). RPi에 저장해 모든 시청자에게 같게 보인다.

- 회전: "auto"(기본) 또는 0·90·180·270. auto 면 공기계가 알려 주는 자세(IFC-05 upright_rotation)로 돌린다.
  공기계가 모르면(null: 처음부터 눕혀 둠, 옛 앱) 직전에 실제로 돌렸던 각도(last)를 유지한다.
  last 는 자동일 때 받은 자세와 수동으로 고른 각도 중 마지막 것. 한 번도 없으면 0°.
  last 는 바뀔 때만 파일에 쓴다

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


def valid(rot) -> bool:
    return rot == AUTO or (type(rot) is int and rot in ROTATIONS)


class ViewPrefs:
    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.rotation: int | str = AUTO
        self.last: int | None = None     # 직전에 실제로 돌렸던 각도(재시작 뒤에도 유지)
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

    def get(self, upright=None) -> dict:
        """rotation: 고른 값, effective: 지금 실제로 돌릴 각도, upright: 공기계가 알려 준 자세(모르면 None),
        held: 자동인데 자세를 몰라 직전 각도(last)를 유지하는 중인지."""
        up = upright if type(upright) is int and upright in ROTATIONS else None
        with self.lock:
            if self.rotation == AUTO and up is not None and up != self.last:
                self.last = up
                self._save()
            rot, last = self.rotation, self.last
        if rot != AUTO:
            return {"rotation": rot, "effective": rot, "upright": up, "held": False}
        if up is not None:
            return {"rotation": rot, "effective": up, "upright": up, "held": False}
        return {"rotation": rot, "effective": last or 0, "upright": None, "held": last is not None}

    def set(self, rotation, upright=None) -> dict | None:
        """바꾼 값을 돌려준다. 값이 잘못되면 None."""
        if not valid(rotation):
            return None
        with self.lock:
            if rotation != self.rotation:
                self.rotation = rotation
                if rotation != AUTO:
                    self.last = rotation
                self._save()
        return self.get(upright)

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"rotation": self.rotation, "last": self.last}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("보기 설정을 저장하지 못했습니다(메모리에만 둠): %s", e)
