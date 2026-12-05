"""웹 로그인(SRV-02): 비밀번호 해시, 서명된 세션 쿠키, 로그인 시도 제한. 디스크에 쓰지 않는다."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time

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


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, dk = stored.split("$")
        if kind != "scrypt":
            return False
        expected = _unb64(dk)
        actual = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p),
                                maxmem=_MAXMEM, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def token_equal(given: str | None, expected: str) -> bool:
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode(), expected.encode())


class Sessions:
    """서명된 쿠키. 키는 비밀번호 해시에서 유도한다.
    - 재시작해도 로그인이 유지된다(디스크 쓰기 없음).
    - 비밀번호를 바꾸면 기존 세션이 모두 무효가 된다."""

    def __init__(self, password_hash: str, days: int, clock=time.time):
        self.key = hashlib.sha256(b"homecam-session\0" + password_hash.encode()).digest()
        self.max_age = days * 86400
        self.clock = clock
        self._revoked: dict[str, float] = {}
        self._lock = threading.Lock()

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self.key, payload.encode(), hashlib.sha256).digest())

    def create(self) -> str:
        payload = f"{int(self.clock()) + self.max_age}.{secrets.token_urlsafe(12)}"
        return f"{payload}.{self._sign(payload)}"

    def valid(self, token: str | None) -> bool:
        return self.check(token) == "ok"

    def check(self, token: str | None) -> str:
        """ok / none(쿠키 없음) / bad(서명 틀림·형식 틀림) / expired(만료) / revoked(로그아웃한 세션)."""
        if not token:
            return "none"
        if len(token) > 200:
            return "bad"
        parts = token.split(".")
        if len(parts) != 3:
            return "bad"
        payload = f"{parts[0]}.{parts[1]}"
        if not hmac.compare_digest(self._sign(payload), parts[2]):
            return "bad"
        try:
            if int(parts[0]) <= self.clock():
                return "expired"
        except ValueError:
            return "bad"
        with self._lock:
            return "revoked" if parts[1] in self._revoked else "ok"

    def revoke(self, token: str | None):
        if not self.valid(token):
            return
        exp, nonce, _ = token.split(".")
        with self._lock:
            now = self.clock()
            self._revoked = {k: v for k, v in self._revoked.items() if v > now}
            self._revoked[nonce] = float(exp)


class LoginLimiter:
    """IP별로 연속 실패 5회면 5분 동안 막는다."""

    def __init__(self, max_attempts: int = 5, lock_s: float = 300, clock=time.monotonic):
        self.max_attempts = max_attempts
        self.lock_s = lock_s
        self.clock = clock
        self._fails: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self._lock:
            n, until = self._fails.get(ip, (0, 0.0))
            return n >= self.max_attempts and self.clock() < until

    def failed(self, ip: str):
        with self._lock:
            n, until = self._fails.get(ip, (0, 0.0))
            if n >= self.max_attempts and self.clock() >= until:
                n = 0
            n += 1
            self._fails[ip] = (n, self.clock() + self.lock_s)
            if len(self._fails) > 1000:
                self._fails.clear()

    def succeeded(self, ip: str):
        with self._lock:
            self._fails.pop(ip, None)
