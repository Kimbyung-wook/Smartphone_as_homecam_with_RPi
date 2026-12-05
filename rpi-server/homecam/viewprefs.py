"""웹 보기 설정(VIEW-10 화면 회전). RPi에 저장해 모든 시청자에게 같게 보인다.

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


class ViewPrefs:
    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.rotation = 0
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
        if type(rot) is int and rot in ROTATIONS:
            self.rotation = rot

    def get(self) -> dict:
        with self.lock:
            return {"rotation": self.rotation}

    def set(self, rotation) -> dict | None:
        """바꾼 값을 돌려준다. 값이 잘못되면 None."""
        if type(rotation) is not int or rotation not in ROTATIONS:
            return None
        with self.lock:
            if rotation != self.rotation:
                self.rotation = rotation
                self._save()
            return {"rotation": self.rotation}

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"rotation": self.rotation}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("보기 설정을 저장하지 못했습니다(메모리에만 둠): %s", e)
