"""감사 로그: 누가 언제 어디서 접속해 무엇을 봤고 바꿨는지(보안 사고 대비).

- 일반 로그(journald)와 따로 <state_dir>/audit/audit-YYYY-MM-DD.jsonl 에 한 줄에 하나씩(JSON) 덧붙인다.
  전역 journald 설정은 건드리지 않는다(센서 프로젝트와 같이 씀)
- 토큰·비밀번호·쿠키 값은 받지도 쓰지도 않는다. 세션은 쿠키에서 만든 짧은 별명(sid)만 남긴다
- 위변조 확인: 줄마다 앞 줄 해시를 넣은 해시 체인(h = sha256(앞 h + 이 줄 내용)). 중간 줄을 고치거나
  지우면 verify() 가 그 자리를 찾는다. 파일을 통째로 지우거나 끝을 잘라 내는 것은 막지 못한다
  쓰는 쪽(서비스)이 체인을 다시 만들 수 있으므로, 날마다 마지막 해시를 일반 로그(journald)에 남기고
  웹 상태 탭에 보여 준다(따로 적어 두면 나중에 대조할 수 있음)
- 보관: keep_days 지난 파일과, 합계가 max_bytes 를 넘으면 오래된 파일부터 지운다(오늘 파일은 남김, 경고 로그).
  지운 파일은 감사에도 한 줄(audit_pruned) 남긴다
- 하루 상한(AUD-01): day_max = max_bytes // keep_days(기본 60MB/90일 ≈ 680KB). 보관 기간을 다 채워도 합계가 상한 안이라
  오늘 넘친 것 때문에 지난 날이 지워지지 않는다. 사건마다 쓸 수 있는 몫(오늘 쓴 양 기준):
  · 보통 사건: DAY_NORMAL(60%)까지
  · 중요한 사건(로그인·로그아웃, 기기·서버의 큰 일 등): DAY_IMPORTANT(80%)까지
  · 관리자 변경(관리자 세션이 성공한 변경·명령, 관리자로 올림·내림): DAY_ADMIN(95%)까지.
    손님이 로그인·로그아웃을 되풀이해 중요한 몫을 다 써도 그날 관리자의 변경은 남는다
  쓰지 않은 줄은 세어 두었다가 "audit_skipped n"으로 1분에 한 줄(상한 100%까지). 다시 켜면 오늘 파일 크기에서 이어 센다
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
# 제어 문자(C0·DEL·C1)와 글의 방향을 바꾸는 문자(AUD-03: 감사 보기 한 줄의 순서가 뒤집혀 보이지 않게)
CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
MAX_STR = 200
GENESIS = "0" * 64
DAY_MIN = 16 * 1024        # 하루 상한의 바닥(아주 작은 설정에서도 하루 기록이 남게)
DAY_NORMAL = 0.6           # 하루 상한에서 모든 사건을 쓰는 몫
DAY_IMPORTANT = 0.8        # 중요한 사건까지 쓰는 몫
DAY_ADMIN = 0.95           # 관리자 변경까지 쓰는 몫. 나머지는 생략 줄(audit_skipped) 몫
DAY_WARN = 256 * 1024      # 하루 상한이 이보다 작으면 켤 때 경고(설정의 max_mb 가 작거나 keep_days 가 큼)
SKIP_LINE_S = 60           # 생략 줄 간격
ONCE_MAX = 5000            # once 표 최대 크기(만료 안 된 키가 이만큼 넘으면 곧 끝날 것부터 버림)
# 하루 상한을 넘어도 쓰는 사건: 로그인·역할·설정을 바꾼 일과 기기·서버의 큰 일. 암호 실패도 넣는다. 그 밖의 거절은 넣지 않는다
IMPORTANT = frozenset({
    "login_fail", "login_blocked", "elevate_fail", "elevate_blocked",   # 암호 추측(잠금이 양을 묶음, AUD-05)
    "server_start", "server_stop", "login_ok", "logout", "logout_others", "elevate_ok", "elevate_session_revoked",
    "demote", "admin_extend", "audit_download", "hub_call_enable", "call_allow_off", "call_start", "call_hangup",
    "ota_published", "ota_offered", "ota_approved", "ota_apk_sent", "ota_failed", "ota_installed",
    "cam_connected", "cam_disconnected", "cam_crash", "cam_auto_start", "face_count_reset",
    "breath_rec_start", "breath_rec_stop", "breath_rec_download", "breath_rec_delete", "breath_series_clear", "audit_pruned",
})
CHANGE_EVENTS = frozenset({"config_change", "view_change"})   # 성공(result 200)일 때만 중요
# 관리자 변경 몫을 쓰는 사건: 관리자 세션(role admin)이 성공한 것. elevate_ok 는 관리자 암호를 맞힌 것이라 역할과 상관없이
ADMIN_OPS = frozenset({
    "demote", "elevate_session_revoked", "admin_extend", "logout_others", "audit_download", "config_change",
    "view_change", "call_start", "face_count_reset", "breath_rec_start", "breath_rec_stop", "breath_rec_download",
    "breath_rec_delete", "breath_series_clear",
})


def _ok(fields: dict) -> bool:
    r = fields.get("result")
    return r is None or r in (200, "ok")


def important(ev: str, fields: dict) -> bool:
    if ev in CHANGE_EVENTS:
        return fields.get("result") == 200
    return ev in IMPORTANT and _ok(fields)


def admin_change(ev: str, fields: dict) -> bool:
    if ev == "elevate_ok":
        return True
    if ev in CHANGE_EVENTS and fields.get("result") != 200:
        return False
    return ev in ADMIN_OPS and fields.get("role") == "admin" and _ok(fields)


def day_share(ev: str, fields: dict) -> float:
    """하루 상한에서 이 사건이 쓸 수 있는 몫"""
    if admin_change(ev, fields):
        return DAY_ADMIN
    return DAY_IMPORTANT if important(ev, fields) else DAY_NORMAL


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
    def __init__(self, directory: Path | None, keep_days: int = 90, max_bytes: int = 60 * 1024 * 1024,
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
        self.day_max = max(DAY_MIN, max_bytes // max(1, keep_days))
        if directory and self.day_max < DAY_WARN:
            log.warning("감사 로그 하루 상한이 %d KB 입니다(audit.max_mb ÷ keep_days). 하루 기록이 이보다 많으면 보통 기록부터 "
                        "빠집니다. max_mb 를 올리거나 keep_days 를 줄이세요", self.day_max // 1024)
        self.day_bytes = 0           # 오늘 파일에 쓴 양(다시 켜면 파일 크기에서 이어 셈)
        self.skipped = 0             # 하루 상한으로 쓰지 않은 줄(생략 줄에 적으면 0)
        self._skip_at = 0.0          # 마지막 생략 줄 시각
        self._once_skip: dict[tuple, int] = {}   # once_n 이 막은 횟수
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
        try:
            self.day_bytes = os.fstat(fd).st_size   # 다시 켜도 오늘 쓴 양을 이어서 센다
        except OSError:
            self.day_bytes = 0
        self._pruned = self._prune(day)
        return self._fh

    def _prune(self, today: str) -> list[tuple[str, str]]:
        """보관 기간·용량 상한으로 지운다. 지운 (날, 까닭) 목록을 돌려준다(쓰는 쪽이 감사에 한 줄씩 남김)."""
        removed = []
        files = self._files()
        cutoff = time.strftime("%Y-%m-%d", time.localtime(self.clock() - self.keep_days * 86400))
        for p in files:
            day = FILE_RE.match(p.name).group(1)
            if day < cutoff and day != today and self._unlink(p):
                removed.append((day, "days"))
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
                removed.append((FILE_RE.match(p.name).group(1), "size"))
        return removed

    def _unlink(self, p: Path) -> bool:
        try:
            p.unlink()
            log.info("오래된 감사 로그를 지웠습니다: %s", p.name)
            return True
        except OSError as e:
            log.warning("감사 로그를 지우지 못했습니다: %s", e)
            return False

    # ---------- 쓰기 ----------
    def _body(self, now: float, ev: str, ip, fields: dict) -> dict:
        body = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)), "ms": int(now * 1000), "ev": ev}
        if ip:
            body["ip"] = _clean(ip)
        for k, v in fields.items():
            if v is not None:
                body[k] = _clean(v)
        return body

    def _append(self, body: dict, fh) -> None:
        """체인에 잇고 메모리·파일에 쓴다(잠금 안에서)."""
        self.prev_before = self.prev
        self.seq += 1
        body["seq"] = self.seq
        body["h"] = _line_hash(self.prev, body)
        self.prev = body["h"]
        self.recent_items.append(body)
        if fh is None:
            return
        line = json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n"
        fh.write(line)
        fh.flush()
        self.day_bytes += len(line.encode("utf-8"))

    def write(self, ev: str, ip: str | None = None, **fields) -> dict:
        """한 줄 남긴다. 하루 상한에 닿으면 쓰지 않고 세어 둔다(생략 줄). 돌려주는 값: 만든 줄(쓰지 않았으면 seq 없음)."""
        now = self.clock()
        body = self._body(now, ev, ip, fields)
        pruned = []
        with self.lock:
            fh = None
            if self.dir:
                try:
                    fh = self._open_for(time.strftime("%Y-%m-%d", time.localtime(now)))
                    pruned, self._pruned = getattr(self, "_pruned", []), []
                except OSError as e:
                    self._write_failed(e)
            cap = self.day_max * day_share(ev, fields)
            try:
                if fh is not None and self.day_bytes >= cap:
                    self.skipped += 1
                    if self.skipped and now - self._skip_at >= SKIP_LINE_S and self.day_bytes < self.day_max:
                        self._skip_at = now
                        note = self._body(now, "audit_skipped", None, {"n": self.skipped, "day_bytes": self.day_bytes})
                        self.skipped = 0
                        self._append(note, fh)
                    return body
                if fh is not None and self.skipped and now - self._skip_at >= SKIP_LINE_S:
                    # 전에 생략한 줄(어제 것 포함)을 다음에 쓰는 줄 앞에 알린다
                    self._skip_at = now
                    note = self._body(now, "audit_skipped", None, {"n": self.skipped, "day_bytes": self.day_bytes})
                    self.skipped = 0
                    self._append(note, fh)
                self._append(body, fh)
                if fh is not None and not self.write_ok:
                    log.info("감사 로그를 다시 쓸 수 있습니다")
                if fh is not None:
                    self.write_ok = True
            except OSError as e:
                self._write_failed(e)
        for day, why in pruned:   # 지운 파일도 감사에 한 줄(잠금 밖에서)
            self.write("audit_pruned", day=day, why=why)
        return body

    def _write_failed(self, e: OSError):
        if self.write_ok:
            log.warning("감사 로그를 쓰지 못했습니다(메모리에만 둠): %s", e)
        self.write_ok = False
        self._fh, self._day = None, None

    def once(self, key: tuple, window_s: float) -> bool:
        """같은 key 는 window_s 안에 한 번만 True(자주 생기는 일을 줄일 때)."""
        return self.once_n(key, window_s) is not None

    def once_n(self, key: tuple, window_s: float) -> int | None:
        """once 와 같되, 지나갈 때 그동안 막은 횟수를 돌려준다(막으면 None). 표는 ONCE_MAX 를 넘지 않는다"""
        now = self.clock()
        with self.lock:
            if len(self._once) > 2000:
                self._once = {k: t for k, t in self._once.items() if t > now}
                self._once_skip = {k: n for k, n in self._once_skip.items() if k in self._once}
                if len(self._once) > ONCE_MAX:   # 만료 안 된 키가 너무 많음: 곧 끝날 것부터 버린다
                    keep = sorted(self._once.items(), key=lambda kv: kv[1])[-ONCE_MAX // 2:]
                    self._once = dict(keep)
                    self._once_skip = {k: n for k, n in self._once_skip.items() if k in self._once}
            if self._once.get(key, 0) > now:
                self._once_skip[key] = self._once_skip.get(key, 0) + 1
                return None
            self._once[key] = now + window_s
            return self._once_skip.pop(key, 0)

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
    # 손님 쿠키는 다섯 칸, 관리자 쿠키는 여섯 칸(올린 때). 역할이 바뀌면 nonce 도 바뀐다(연장은 nonce 그대로)
    nonce = parts[1] if len(parts) in (3, 5, 6) else token
    return hashlib.sha256(b"homecam-audit\0" + nonce.encode()).hexdigest()[:10]
