"""감사 로그: 누가 언제 어디서 접속해 무엇을 봤고 바꿨는지(보안 사고 대비).

- 일반 로그(journald)와 따로 <state_dir>/audit/audit-YYYY-MM-DD.jsonl 에 한 줄에 하나씩(JSON) 덧붙인다.
  전역 journald 설정은 건드리지 않는다(센서 프로젝트와 같이 씀)
- 토큰·비밀번호·쿠키 값은 받지도 쓰지도 않는다. 세션은 쿠키에서 만든 짧은 별명(sid)만 남긴다
- 위변조 확인: 줄마다 앞 줄 해시를 넣은 해시 체인(h = sha256(앞 h + 이 줄 내용)). 중간 줄을 고치거나
  지우면 verify() 가 그 자리를 찾는다. 파일을 통째로 지우거나 끝을 잘라 내는 것은 막지 못한다
  쓰는 쪽(서비스)이 체인을 다시 만들 수 있으므로, 날마다 마지막 해시를 일반 로그(journald)에 남기고
  웹 상태 탭에 보여 준다(따로 적어 두면 나중에 대조할 수 있음)
- 보관: keep_days 지난 파일과, 합계가 max_bytes 를 넘으면 오래된 파일부터 지운다(오늘 파일은 남김, 경고 로그)
- 파일 0600, 폴더 0700
- 자주 생기는 일(허브 5초 조회, 같은 녹화의 구간 요청 등)은 부르는 쪽이 once() 로 줄인다
- state_dir 이 없으면(이 PC 시험) 메모리에만 둔다
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

FILE_RE = re.compile(r"^audit-(\d{4}-\d{2}-\d{2})\.jsonl$")
CTRL = re.compile(r"[\x00-\x1f\x7f]")
MAX_STR = 200
GENESIS = "0" * 64


def _clean(v):
    if isinstance(v, str):
        return CTRL.sub(" ", v)[:MAX_STR]
    if isinstance(v, (bool, int, float)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in list(v)[:50]]
    if isinstance(v, dict):
        return {CTRL.sub(" ", str(k))[:60]: _clean(x) for k, x in list(v.items())[:50]}
    return _clean(str(v))


def _line_hash(prev: str, body: dict) -> str:
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256((prev + raw).encode()).hexdigest()


class AuditLog:
    def __init__(self, directory: Path | None, keep_days: int = 90, max_bytes: int = 20 * 1024 * 1024,
                 recent_max: int = 500, clock=time.time):
        self.dir = directory
        self.keep_days = keep_days
        self.max_bytes = max_bytes
        self.clock = clock
        self.lock = threading.Lock()
        self.recent_items: collections.deque = collections.deque(maxlen=recent_max)
        self.prev = GENESIS
        self.prev_before = GENESIS     # 이번 줄 바로 앞의 해시(하루 마감 기록용)
        self.seq = 0
        self._once: dict[tuple, float] = {}
        self._day = None
        self._fh = None
        self.write_ok = True
        if self.dir:
            self._load_tail()

    # ---------- 파일 ----------
    def _files(self) -> list[Path]:
        if not self.dir or not self.dir.is_dir():
            return []
        return sorted(p for p in self.dir.iterdir() if FILE_RE.match(p.name))

    def _load_tail(self):
        """다시 켜질 때: 체인을 이어 가고, 최근 기록을 메모리에 채운다."""
        lines: list[str] = []
        for p in reversed(self._files()):
            try:
                got = p.read_text(encoding="utf-8").splitlines()
            except OSError as e:
                log.warning("감사 로그를 읽지 못했습니다: %s", e)
                continue
            lines = got + lines
            if len(lines) >= self.recent_items.maxlen:
                break
        for raw in lines[-self.recent_items.maxlen:]:
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if isinstance(item, dict):
                self.recent_items.append(item)
        if self.recent_items:
            last = self.recent_items[-1]
            self.prev = str(last.get("h") or GENESIS)
            self.seq = int(last.get("seq") or 0)
            log.info("감사 로그 이어 쓰기: 마지막 번호 %s, 해시 %s", self.seq, self.prev)

    def _open_for(self, day: str):
        if self._day == day and self._fh:
            return self._fh
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
            # 하루가 끝남: 그날 마지막 해시를 일반 로그에 남긴다(나중에 체인과 대조)
            log.info("감사 로그 %s 마감: 마지막 번호 %s, 해시 %s", self._day, self.seq - 1, self.prev_before)
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.dir / f"audit-{day}.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self._fh = os.fdopen(fd, "a", encoding="utf-8")   # 덧붙이기만
        self._day = day
        self._prune(day)
        return self._fh

    def _prune(self, today: str):
        files = self._files()
        cutoff = time.strftime("%Y-%m-%d", time.localtime(self.clock() - self.keep_days * 86400))
        for p in files:
            day = FILE_RE.match(p.name).group(1)
            if day < cutoff and day != today:
                self._unlink(p)
        files = self._files()
        total = sum(p.stat().st_size for p in files if p.exists())
        if total > self.max_bytes:
            log.warning("감사 로그가 용량 상한(%d MB)을 넘어 오래된 날부터 지웁니다", self.max_bytes // (1024 * 1024))
        for p in files:
            if total <= self.max_bytes or FILE_RE.match(p.name).group(1) == today:
                break
            size = p.stat().st_size
            if self._unlink(p):
                total -= size

    def _unlink(self, p: Path) -> bool:
        try:
            p.unlink()
            log.info("오래된 감사 로그를 지웠습니다: %s", p.name)
            return True
        except OSError as e:
            log.warning("감사 로그를 지우지 못했습니다: %s", e)
            return False

    # ---------- 쓰기 ----------
    def write(self, ev: str, ip: str | None = None, **fields) -> dict:
        now = self.clock()
        body = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)), "ms": int(now * 1000), "ev": ev}
        if ip:
            body["ip"] = _clean(ip)
        for k, v in fields.items():
            if v is not None:
                body[k] = _clean(v)
        with self.lock:
            self.prev_before = self.prev
            self.seq += 1
            body["seq"] = self.seq
            body["h"] = _line_hash(self.prev, body)
            self.prev = body["h"]
            self.recent_items.append(body)
            if self.dir:
                try:
                    fh = self._open_for(time.strftime("%Y-%m-%d", time.localtime(now)))
                    fh.write(json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n")
                    fh.flush()
                    if not self.write_ok:
                        log.info("감사 로그를 다시 쓸 수 있습니다")
                    self.write_ok = True
                except OSError as e:
                    if self.write_ok:
                        log.warning("감사 로그를 쓰지 못했습니다(메모리에만 둠): %s", e)
                    self.write_ok = False
                    self._fh, self._day = None, None
        return body

    def once(self, key: tuple, window_s: float) -> bool:
        """같은 key 는 window_s 안에 한 번만 True(자주 생기는 일을 줄일 때)."""
        now = self.clock()
        with self.lock:
            if len(self._once) > 2000:
                self._once = {k: t for k, t in self._once.items() if t > now}
            if self._once.get(key, 0) > now:
                return False
            self._once[key] = now + window_s
            return True

    # ---------- 읽기 ----------
    def recent(self, limit: int = 100) -> list[dict]:
        with self.lock:
            items = list(self.recent_items)[-max(1, min(limit, len(self.recent_items) or 1)):]
        return [{k: v for k, v in it.items() if k != "h"} for it in reversed(items)]

    def tail(self) -> dict:
        """체인의 끝(번호와 해시). 웹 상태 탭에 보여 주어 따로 적어 둘 수 있게 한다."""
        with self.lock:
            return {"seq": self.seq, "h": self.prev}

    def files(self, day: str | None = None) -> list[Path]:
        """내려받기용 파일 목록(오래된 날부터). day 를 주면 그날 파일만."""
        with self.lock:
            if self._fh:
                try:
                    self._fh.flush()
                except OSError:
                    pass
        files = self._files()
        if day is not None:
            files = [p for p in files if FILE_RE.match(p.name).group(1) == day]
        return files

    def days(self) -> list[dict]:
        """날짜별 파일: 크기와 그날 마지막 번호·해시(내려받은 사본과 나중에 대조할 값). 최근 날부터."""
        out = []
        for p in reversed(self.files()):
            try:
                size = p.stat().st_size
                with open(p, "rb") as f:
                    f.seek(max(0, size - 8192))
                    tail = f.read().decode("utf-8", "replace").splitlines()
                last = json.loads(tail[-1]) if tail else {}
            except (OSError, ValueError):
                last = {}
                size = None
            out.append({"day": FILE_RE.match(p.name).group(1), "bytes": size,
                        "last_seq": last.get("seq") if isinstance(last, dict) else None,
                        "last_h": last.get("h") if isinstance(last, dict) else None})
        return out

    def verify(self) -> dict:
        """파일 체인을 처음부터 확인한다. 보관 기간으로 지운 앞부분은 첫 줄의 prev 를 그대로 믿는다."""
        prev = None
        checked = 0
        for p in self._files():
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except OSError:
                return {"ok": False, "checked": checked, "broken": p.name}
            for i, raw in enumerate(lines, 1):
                try:
                    item = json.loads(raw)
                    h = item.pop("h")
                except (ValueError, KeyError, AttributeError):
                    return {"ok": False, "checked": checked, "broken": f"{p.name}:{i}"}
                if prev is None:
                    # 남아 있는 첫 줄: 그 앞 해시를 모르므로 이 줄의 해시만 출발점으로 삼는다
                    prev = h
                    checked += 1
                    continue
                if _line_hash(prev, item) != h:
                    return {"ok": False, "checked": checked, "broken": f"{p.name}:{i}"}
                prev = h
                checked += 1
        return {"ok": True, "checked": checked, "broken": None}

    def close(self):
        with self.lock:
            if self._fh:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None


def session_id(token: str | None) -> str | None:
    """쿠키 값 대신 남기는 세션 별명(같은 기기의 여러 요청을 묶어 보는 용도). 쿠키를 되살릴 수 없다."""
    if not token:
        return None
    parts = token.split(".")
    nonce = parts[1] if len(parts) in (3, 5) else token   # 손님 모드 쿠키는 다섯 칸. 역할이 바뀌면 nonce 도 바뀐다
    return hashlib.sha256(b"homecam-audit\0" + nonce.encode()).hexdigest()[:10]
