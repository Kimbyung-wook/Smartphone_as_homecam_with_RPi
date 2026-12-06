"""소리 녹음 꺼짐 구간 기록(CAP-09). 녹화 재생에서 그 구간이 무음으로 녹화됐는지 보여 주려고 쓴다.

- 공기계는 파일마다 소리 녹음 여부를 알려 주지 않는다. RPi가 공기계 상태(IFC-05 record_audio)가 바뀌는 것을 보고
  바뀐 시각을 남긴다. 공기계는 바꾸면 상태를 바로 보내므로 보통 1초 안쪽으로 맞다
- RPi가 꺼져 있거나 공기계와 끊긴 동안 바뀌면, 다시 연결되어 처음 본 시각이 경계가 된다(그 사이는 정확하지 않음)
- 상태에 record_audio 가 없으면(옛 앱) 아무것도 남기지 않는다
- 파일: <state_dir>/record_audio.json. 바뀔 때만 쓴다(SD카드 쓰기 최소). 최근 MAX_ENTRIES 개만 둔다
- 파일을 쓸 수 없으면 메모리에만 두고 경고를 남긴다
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

MAX_ENTRIES = 1000


class RecordAudioLog:
    def __init__(self, path: Path | None, clock=time.time, label: str = ""):
        self.path = path
        self.label = label   # 로그에 붙일 공기계 표시(둘째 공기계부터 "(id)")
        self.clock = clock
        self.lock = threading.Lock()
        self.entries: list[list] = []   # [바뀐 시각(ms), 켬/끔] 시간 순
        self._load()

    def _load(self):
        if not self.path:
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("소리 녹음 기록을 읽지 못했습니다(새로 시작): %s", e)
            return
        if isinstance(obj, list):
            self.entries = [[t, v] for t, v in (e for e in obj if isinstance(e, list) and len(e) == 2)
                            if type(t) is int and isinstance(v, bool)]

    def note(self, info: dict):
        """공기계 상태가 들어올 때마다 부른다. 값이 바뀌었을 때만 남긴다."""
        v = info.get("record_audio")
        if not isinstance(v, bool):
            return
        with self.lock:
            if self.entries and self.entries[-1][1] == v:
                return
            self.entries.append([int(self.clock() * 1000), v])
            log.info("공기계%s 소리 녹음: %s", self.label, "켬" if v else "꺼짐(소리 무음)")
            del self.entries[:-MAX_ENTRIES]
            self._save()

    def off_ranges(self, frm: int, to: int) -> list[dict]:
        """[frm, to] 와 겹치는 꺼짐 구간. end_ms 가 None 이면 지금도 꺼져 있다."""
        with self.lock:
            entries = list(self.entries)
        out, start = [], None
        for t, v in entries:
            if not v and start is None:
                start = t
            elif v and start is not None:
                if t >= frm and start <= to:
                    out.append({"start_ms": start, "end_ms": t})
                start = None
        if start is not None and start <= to:
            out.append({"start_ms": start, "end_ms": None})
        return out

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(self.entries), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("소리 녹음 기록을 저장하지 못했습니다(메모리에만 둠): %s", e)
