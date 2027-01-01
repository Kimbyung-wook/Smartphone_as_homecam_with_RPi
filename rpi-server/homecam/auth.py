"""웹 로그인(SRV-02): 비밀번호 해시, 서명된 세션 쿠키, 로그인 시도 제한.

- 세션 서명 키는 <state_dir>/session.key(0600)의 무작위 값과 비밀번호 해시로 만든다(SECR-07).
  설정 파일·해시만으로는 쿠키를 만들 수 없고, 비밀번호를 바꾸면 기존 세션이 모두 무효가 된다
- 로그아웃한 세션 목록은 <state_dir>/revoked.json 에 둔다(재시작 뒤에도 무효 유지)
- "다른 기기 모두 로그아웃"은 무작위 키를 새로 만든다(잃어버린 스마트폰의 세션 끊기)
- scrypt 는 한 번에 하나만 돈다(동시 로그인으로 메모리가 모자라지 않게, SECR-05)
- 손님 모드: 쿠키 안에 역할(g 손님 / a 관리자)과 관리자 만료 시각을 넣고 서명이 모든 칸을 덮는다.
  관리자 암호 해시도 서명 키에 넣어, 두 암호 중 하나만 바꿔도 모든 쿠키가 무효가 된다.
  예전 세 칸 쿠키(만료.nonce.서명)는 손님으로 본다
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

_N, _R, _P = 2**14, 8, 1
_MAXMEM = 64 * 1024 * 1024


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(dk)}"


_SCRYPT_LOCK = threading.Lock()   # scrypt 한 번에 약 16MB. 동시에 하나만(SECR-05)


def verify_password(password: str, stored: str) -> bool:
    if len(password) > 1024:
        return False
    try:
        kind, n, r, p, salt, dk = stored.split("$")
        if kind != "scrypt":
            return False
        expected = _unb64(dk)
        with _SCRYPT_LOCK:
                actual = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p),
                                    maxmem=_MAXMEM, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def token_equal(given: str | None, expected: str) -> bool:
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode(), expected.encode())


def _write_private(path: Path, data: bytes):
    """0600 으로 새로 쓰고 바꿔 끼운다(쓰다 멈춰도 앞 파일이 남음)."""
    tmp = path.with_name(path.name + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


class Sessions:
    """서명된 쿠키. 키 = HMAC(무작위 키, 비밀번호 해시).
    - state_dir 이 있으면 무작위 키를 파일에 두어 재시작해도 로그인이 유지된다
    - state_dir 이 없으면(이 PC 시험) 메모리에만 둔다"""

    def __init__(self, password_hash: str, days: int, clock=time.time, state_dir: Path | None = None,
                 admin_hash: str = ""):
        self.password_hash = password_hash
        self.admin_hash = admin_hash
        self.max_age = days * 86400
        self.clock = clock
        self.dir = Path(state_dir) if state_dir else None
        self._revoked: dict[str, float] = {}
        self._lock = threading.Lock()
        self._rand = self._load_key()
        self.key = self._derive()
        self._load_revoked()

    # ---------- 키 ----------
    def _key_path(self) -> Path | None:
        return self.dir / "session.key" if self.dir else None

    def _load_key(self) -> bytes:
        p = self._key_path()
        if p:
            try:
                raw = p.read_bytes()
                if len(raw) == 32:
                    return raw
                log.warning("세션 키 파일 형식이 틀려 새로 만듭니다(모든 기기 다시 로그인)")
            except FileNotFoundError:
                log.info("세션 키를 새로 만듭니다(모든 기기 다시 로그인)")
            except OSError as e:
                log.warning("세션 키를 읽지 못했습니다(메모리 키 사용): %s", e)
                return secrets.token_bytes(32)
        return self._new_key()

    def _new_key(self) -> bytes:
        raw = secrets.token_bytes(32)
        p = self._key_path()
        if p:
            try:
                _write_private(p, raw)
            except OSError as e:
                log.warning("세션 키를 저장하지 못했습니다(재시작하면 다시 로그인): %s", e)
        return raw

    def _derive(self) -> bytes:
        extra = b"\0admin\0" + self.admin_hash.encode() if self.admin_hash else b""
        return hmac.new(self._rand, b"homecam-session\0" + self.password_hash.encode() + extra,
                        hashlib.sha256).digest()

    def rotate(self):
        """다른 기기 모두 로그아웃: 키를 바꾸면 지금까지 낸 쿠키가 모두 무효가 된다."""
        with self._lock:
            self._rand = self._new_key()
            self.key = self._derive()
            self._revoked = {}
            self._save_revoked()

    # ---------- 로그아웃 목록 ----------
    def _revoked_path(self) -> Path | None:
        return self.dir / "revoked.json" if self.dir else None

    def _load_revoked(self):
        p = self._revoked_path()
        if not p:
            return
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("로그아웃 목록을 읽지 못했습니다: %s", e)
            return
        now = self.clock()
        if isinstance(obj, dict):
            self._revoked = {k: float(v) for k, v in obj.items()
                             if isinstance(k, str) and isinstance(v, (int, float)) and v > now}

    def _save_revoked(self):
        p = self._revoked_path()
        if not p:
            return
        try:
            _write_private(p, json.dumps(self._revoked).encode())
        except OSError as e:
            log.warning("로그아웃 목록을 저장하지 못했습니다(재시작하면 사라짐): %s", e)

    # ---------- 쿠키 ----------
    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self.key, payload.encode(), hashlib.sha256).digest())

    def create(self, role: str = "g", admin_until: int = 0, expires: int | None = None,
               admin_since: int | None = None, nonce: str | None = None) -> str:
        """새 세션 쿠키. role: g 손님 / a 관리자(admin_until 까지). expires 를 주면 그 만료를 이어 쓴다.
        admin_since: 관리자 암호를 넣은 때(연장 한도의 기준). 주면 관리자 쿠키에 한 칸 더 적는다(서명 안).
        nonce: 주면 그 세션을 이어 쓴다(연장). 로그아웃·손님으로 내리기는 nonce 로 끊으므로 이어 쓴 쿠키도 함께 끊긴다"""
        if role not in ("g", "a"):
            raise ValueError(role)
        exp = int(expires) if expires else int(self.clock()) + self.max_age
        adm = int(admin_until) if role == "a" else 0
        payload = f"{exp}.{nonce or secrets.token_urlsafe(12)}.{role}.{adm}"
        if role == "a" and admin_since is not None:
            payload += f".{int(admin_since)}"
        return f"{payload}.{self._sign(payload)}"

    def valid(self, token: str | None) -> bool:
        return self.check(token) == "ok"

    def check(self, token: str | None) -> str:
        """ok / none(쿠키 없음) / bad(서명 틀림·형식 틀림) / expired(만료) / revoked(로그아웃한 세션)."""
        return self.parse(token)[0]

    def parse(self, token: str | None) -> tuple[str, dict | None]:
        """(check 결과, 세션 정보). 정보: exp, nonce, role(g/a), admin_until, admin_since(모르면 None).
        예전 세 칸 쿠키는 손님. 여섯 칸은 관리자 암호를 넣은 때가 적힌 관리자 쿠키"""
        if not token:
            return "none", None
        if len(token) > 200:
            return "bad", None
        parts = token.split(".")
        since_s = None
        if len(parts) == 3:
            exp_s, nonce, sig = parts
            role, adm_s = "g", "0"
            payload = f"{exp_s}.{nonce}"
        elif len(parts) == 5:
            exp_s, nonce, role, adm_s, sig = parts
            payload = f"{exp_s}.{nonce}.{role}.{adm_s}"
        elif len(parts) == 6:
            exp_s, nonce, role, adm_s, since_s, sig = parts
            payload = f"{exp_s}.{nonce}.{role}.{adm_s}.{since_s}"
        else:
            return "bad", None
        if not hmac.compare_digest(self._sign(payload), sig):
            return "bad", None
        # 서명이 맞아도 칸 모양을 엄격하게 본다(숫자·역할 값)
        if not (exp_s.isdigit() and adm_s.isdigit() and role in ("g", "a") and nonce):
            return "bad", None
        if role == "g" and adm_s != "0":
            return "bad", None
        if since_s is not None and not (role == "a" and since_s.isdigit() and int(since_s) <= int(adm_s)):
            return "bad", None
        info = {"exp": int(exp_s), "nonce": nonce, "role": role, "admin_until": int(adm_s),
                "admin_since": int(since_s) if since_s is not None else None}
        if info["exp"] <= self.clock():
            return "expired", info
        with self._lock:
            return ("revoked" if nonce in self._revoked else "ok"), info

    def admin_left(self, info: dict | None) -> int:
        """관리자 남은 초. 손님이거나 관리자 시간이 끝났으면 0."""
        if not info or info.get("role") != "a":
            return 0
        return max(0, int(info["admin_until"] - self.clock()))

    def revoke(self, token: str | None):
        if not self.valid(token):
            return
        parts = token.split(".")
        exp, nonce = parts[0], parts[1]
        with self._lock:
            now = self.clock()
            self._revoked = {k: v for k, v in self._revoked.items() if v > now}
            self._revoked[nonce] = float(exp)
            if len(self._revoked) > 5000:     # 비정상적으로 많으면 곧 만료될 것부터 버린다
                self._revoked = dict(sorted(self._revoked.items(), key=lambda kv: kv[1])[-5000:])
            self._save_revoked()


class LoginLimiter:
    """IP별로 연속 실패 5회면 5분 동안 막는다.
    모든 IP를 합쳐 1분에 20회 넘게 틀리면 잠시 모두 막는다(여러 기기에서 오는 시도, SECR-05)."""

    def __init__(self, max_attempts: int = 5, lock_s: float = 300, global_max: int = 20,
                 global_window_s: float = 60, clock=time.monotonic, max_lock_s: float | None = None):
        """max_lock_s 를 주면 같은 IP 가 다시 잠길 때마다 잠금 시간을 두 배로 늘린다(그 값까지). 성공하면 처음으로."""
        self.max_attempts = max_attempts
        self.lock_s = lock_s
        self.max_lock_s = max_lock_s
        self._strikes: dict[str, int] = {}
        self.global_max = global_max
        self.global_window_s = global_window_s
        self.clock = clock
        self._fails: dict[str, tuple[int, float]] = {}
        self._recent: collections.deque = collections.deque()
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> str | None:
        """막혔으면 이유("ip" / "global"), 아니면 None."""
        with self._lock:
            now = self.clock()
            n, until = self._fails.get(ip, (0, 0.0))
            if n >= self.max_attempts and now < until:
                return "ip"
            while self._recent and self._recent[0] <= now - self.global_window_s:
                self._recent.popleft()
            if len(self._recent) >= self.global_max:
                return "global"
            return None

    def failed(self, ip: str):
        with self._lock:
            now = self.clock()
            n, until = self._fails.get(ip, (0, 0.0))
            if n >= self.max_attempts and now >= until:
                n = 0
            n += 1
            lock = self.lock_s
            if self.max_lock_s and n >= self.max_attempts:
                # 다시 잠길 때마다 두 배(잠금이 걸리는 그 실패에서만 센다)
                k = self._strikes.get(ip, 0) + (1 if n == self.max_attempts else 0)
                self._strikes[ip] = k
                lock = min(self.lock_s * 2 ** max(0, k - 1), self.max_lock_s)
            elif self.max_lock_s and self._strikes.get(ip):
                lock = min(self.lock_s * 2 ** self._strikes[ip], self.max_lock_s)   # 풀린 뒤 실패도 넉넉히 기억
            self._fails[ip] = (n, now + lock)
            if len(self._fails) > 1000:
                self._fails.clear()
                self._strikes.clear()
            self._recent.append(now)

    def remaining(self, ip: str) -> int:
        """이 IP 가 막혀 있으면 남은 초(IP 잠금과 전체 잠금 중 긴 쪽), 아니면 0. 화면 표시용."""
        with self._lock:
            now = self.clock()
            left = 0.0
            n, until = self._fails.get(ip, (0, 0.0))
            if n >= self.max_attempts and now < until:
                left = until - now
            recent = [t for t in self._recent if t > now - self.global_window_s]
            if len(recent) >= self.global_max:
                left = max(left, recent[len(recent) - self.global_max] + self.global_window_s - now)
            return int(left + 0.999)

    def failures(self, ip: str) -> int:
        """이 IP 의 지금 연속 실패 횟수(감사 로그용)."""
        with self._lock:
            return self._fails.get(ip, (0, 0.0))[0]

    def succeeded(self, ip: str):
        with self._lock:
            self._fails.pop(ip, None)
            self._strikes.pop(ip, None)
