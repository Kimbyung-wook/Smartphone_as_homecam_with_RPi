"""웹 로그인(SRV-02): 비밀번호 해시, 서명된 세션 쿠키, 로그인 시도 제한.

- 세션 서명 키는 <state_dir>/session.key(0600)의 무작위 값과 비밀번호 해시로 만든다(SECR-07).
  설정 파일·해시만으로는 쿠키를 만들 수 없고, 비밀번호를 바꾸면 기존 세션이 모두 무효가 된다
- 로그아웃한 세션 목록은 <state_dir>/revoked.json 에 둔다(재시작 뒤에도 무효 유지)
- "다른 기기 모두 로그아웃"은 무작위 키를 새로 만든다(잃어버린 스마트폰의 세션 끊기)
- scrypt 는 한 번에 하나만 돈다(동시 로그인으로 메모리가 모자라지 않게, SECR-05)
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

    def __init__(self, password_hash: str, days: int, clock=time.time, state_dir: Path | None = None):
        self.password_hash = password_hash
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
        return hmac.new(self._rand, b"homecam-session\0" + self.password_hash.encode(), hashlib.sha256).digest()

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
            if len(self._revoked) > 5000:     # 비정상적으로 많으면 곧 만료될 것부터 버린다
                self._revoked = dict(sorted(self._revoked.items(), key=lambda kv: kv[1])[-5000:])
            self._save_revoked()


class LoginLimiter:
    """IP별로 연속 실패 5회면 5분 동안 막는다.
    모든 IP를 합쳐 1분에 20회 넘게 틀리면 잠시 모두 막는다(여러 기기에서 오는 시도, SECR-05)."""

    def __init__(self, max_attempts: int = 5, lock_s: float = 300, global_max: int = 20,
                 global_window_s: float = 60, clock=time.monotonic):
        self.max_attempts = max_attempts
        self.lock_s = lock_s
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
            self._fails[ip] = (n, now + self.lock_s)
            if len(self._fails) > 1000:
                self._fails.clear()
            self._recent.append(now)

    def succeeded(self, ip: str):
        with self._lock:
            self._fails.pop(ip, None)
