"""로그인·역할 처리: 로그인, 관리자로 올리기·내리기, 로그아웃, 세션 쿠키 만들기."""

from __future__ import annotations

import logging
import time

from ..audit import session_id
from ..auth import verify_password
from ..config import ADMIN_MAX_S

# 로그 이름은 나누기 전과 같게 둔다(로그 형식에 로거 이름이 들어감: "INFO homecam.server: ...")
log = logging.getLogger("homecam.server")

COOKIE = "homecam_session"
ADMIN_S = 30 * 60          # 관리자로 올린 뒤 유지 시간(절대). 지나면 손님으로 내려간다
ADMIN_SESSION_FAILS = 1    # 한 세션에서 관리자 암호를 이만큼 틀리면 그 세션을 끊는다(사용자 결정: 한 번)


def admin_cap(until: int, since: int | None, exp: int) -> int:
    """관리자 시간의 끝(암호를 넣은 때 + ADMIN_MAX_S, 세션 만료 가운데 이른 쪽)."""
    if since is None:   # 이 판 전에 만든 관리자 쿠키: 올린 때를 적지 않았다. 올린 뒤 ADMIN_S 만큼 준 것으로 본다
        since = max(0, until - ADMIN_S)
    return min(since + ADMIN_MAX_S, exp)


def admin_more(until: int, since: int | None, exp: int) -> int:
    """한도까지 더 늘릴 수 있는 초(0 이면 한도에 닿음). 화면이 단추를 막고 까닭을 보이는 데 쓴다"""
    return max(0, admin_cap(until, since, exp) - until)


class AuthMixin:
    def cookie(self, value: str, max_age: int) -> str:
        parts = [f"{COOKIE}={value}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
        if self.is_tls:
            parts.append("Secure")
        return "; ".join(parts)

    def login(self):
        app = self.app
        ip = self.client_ip
        body = self.read_json(4096)
        if body is None:
            return
        t0 = time.monotonic()
        # 차단 확인·비밀번호 확인(scrypt)·실패 기록을 한 번에 하나씩 한다(동시 요청이 차단을 건너뛰지 못하게)
        with app.login_lock:
            why = app.limiter.blocked(ip)
            if why is None:
                pw = body.get("password")
                ok = isinstance(pw, str) and bool(app.cfg.password_hash) and verify_password(pw, app.cfg.password_hash)
                if ok:
                    app.limiter.succeeded(ip)
                else:
                    app.limiter.failed(ip)
        if why is not None:
            if why == "global":
                log.warning("로그인 실패가 너무 많아 잠시 모든 로그인을 막습니다(마지막 시도 %s)", ip)
            self.audit_once(("login429", why), 60, "login_blocked", why=why, ua=self.ua)
            return self.send_json(429, {"ok": False, "error": "잠시 뒤에 다시 시도하세요"})
        if not ok:
            log.warning("로그인 실패: %s", ip)
            # 입력한 비밀번호는 남기지 않는다
            self.audit("login_fail", ua=self.ua, ms_taken=int((time.monotonic() - t0) * 1000))
            return self.send_json(401, {"ok": False, "error": "비밀번호가 맞지 않습니다"})
        token = app.sessions.create()
        self.audit("login_ok", sid=session_id(token), ua=self.ua, role="guest")
        self.warm_live()
        self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie(token, app.sessions.max_age)})

    def elevate(self):
        """관리자로 올리기(손님 모드). 유효한 손님 세션에서만. 성공하면 새 nonce 의 관리자 쿠키를 주고
        이전 쿠키는 무효로 한다(세션 고정 방지). 관리자 시간은 ADMIN_S(절대)."""
        app = self.app
        ip = self.client_ip
        body = self.read_json(4096)
        if body is None:
            return
        old = self.session_token()
        if self.role == "admin":
            return self.send_json(200, {"ok": True, "admin_left_s": self.admin_left_s})
        if not app.cfg.admin_password_hash:
            log.warning("관리자 암호가 없어 관리자로 올릴 수 없습니다(set-admin-password.sh)")
            self.audit_once(("elevate_unset",), 600, "elevate_fail", sid=self.sid, why="unset", ua=self.ua)
            return self.send_json(403, {"ok": False, "admin_set": False, "error": "관리자 암호가 정해지지 않았습니다"})
        nonce = self.sess["nonce"]
        fails = 0
        before = app.admin_limiter.failures(ip)   # 이 주소의 직전 연속 실패 횟수(맞혀 낸 흔적, 감사 로그)
        with app.login_lock:   # 로그인과 같은 잠금: scrypt 는 한 번에 하나만
            why = app.admin_limiter.blocked(ip)
            if why is None:
                pw = body.get("password")
                ok = isinstance(pw, str) and 0 < len(pw) <= 1024 and verify_password(pw, app.cfg.admin_password_hash)
                if ok:
                    app.admin_limiter.succeeded(ip)
                    app.admin_fails.pop(nonce, None)
                else:
                    app.admin_limiter.failed(ip)
                    if len(app.admin_fails) > 1000:
                        app.admin_fails.clear()
                    fails = app.admin_fails[nonce] = app.admin_fails.get(nonce, 0) + 1
        if why is not None:
            left = app.admin_limiter.remaining(ip)
            if self.app.audit.once(("admin_lock_log", ip, why), 60):
                log.warning("관리자 암호 시도 잠김(%s, %d초 남음): %s", "전체" if why == "global" else "IP", left, ip)
            self.audit_once(("elevate429", why), 60, "elevate_blocked", sid=self.sid, why=f"locked_{why}",
                            lock_s=left, ua=self.ua)
            return self.send_json(429, {"ok": False, "lock_s": left, "error": "잠시 뒤에 다시 시도하세요"})
        if not ok:
            log.warning("관리자 암호 틀림: %s", ip)
            self.audit("elevate_fail", sid=self.sid, why="wrong", fails=fails, ua=self.ua)
            if fails >= ADMIN_SESSION_FAILS:
                app.sessions.revoke(old)
                app.admin_fails.pop(nonce, None)
                self.audit("elevate_session_revoked", sid=self.sid, why="locked_session", fails=fails, ua=self.ua)
                return self.send_json(401, {"ok": False, "login": True, "why": "admin_wrong",
                                            "error": "관리자 암호가 틀려 로그아웃되었습니다"},
                                      {"Set-Cookie": self.cookie("", 0)})
            return self.send_json(403, {"ok": False, "error": "관리자 암호가 맞지 않습니다",
                                        "left": ADMIN_SESSION_FAILS - fails})
        now = int(app.sessions.clock())
        until = now + ADMIN_S
        token = app.sessions.create("a", until, self.sess["exp"], admin_since=now)
        app.sessions.revoke(old)
        self.audit("elevate_ok", sid=self.sid, new_sid=session_id(token), fails=before, ua=self.ua)
        log.info("관리자로 올림: %s", ip)
        self.send_json(200, {"ok": True, "admin_left_s": ADMIN_S, "admin_more_s": admin_more(until, now, self.sess["exp"])},
                       {"Set-Cookie": self.cookie(token, max(0, self.sess["exp"] - int(app.sessions.clock())))})

    def admin_extend(self):
        """관리자 시간 연장("30분 연장"). 관리자일 때만(경로 표 ADMIN). 지금부터 ADMIN_S 로 다시 맞춘다(남은 시간에 더하지 않음).
        암호를 넣은 때부터 ADMIN_MAX_S 까지, 세션 만료까지만. 본문의 값은 읽지 않는다(시간은 서버가 정함).
        같은 nonce 로 새 쿠키를 준다: 누른 세션만 바뀌고, 로그아웃·손님으로 내리기·다른 기기 로그아웃은 전처럼 끊는다"""
        app = self.app
        self.read_body(1024)
        info = self.sess
        now = int(app.sessions.clock())
        since = info.get("admin_since")
        if since is None:
            since = max(0, info["admin_until"] - ADMIN_S)   # admin_cap 과 같은 기준
        cap = admin_cap(info["admin_until"], since, info["exp"])
        if cap <= info["admin_until"]:
            self.audit("admin_extend", sid=self.sid, result="limit", ua=self.ua)
            return self.send_json(409, {"ok": False, "code": "extend_limit", "admin_left_s": self.admin_left_s,
                                        "admin_more_s": 0,
                                        "error": f"관리자 시간은 암호를 넣은 때부터 {ADMIN_MAX_S // 3600}시간까지만 늘릴 수 있습니다"})
        until = max(info["admin_until"], min(now + ADMIN_S, cap))   # 줄이지는 않는다(막 올린 뒤 누르면 그대로)
        token = app.sessions.create("a", until, info["exp"], admin_since=since, nonce=info["nonce"])
        self.audit("admin_extend", sid=self.sid, result="ok", ua=self.ua)
        self.send_json(200, {"ok": True, "admin_left_s": until - now, "admin_more_s": admin_more(until, since, info["exp"])},
                       {"Set-Cookie": self.cookie(token, max(0, info["exp"] - now))})

    def demote(self):
        """손님으로 내리기. 새 손님 쿠키를 주고 관리자 쿠키는 무효로 한다."""
        app = self.app
        self.read_body(1024)
        if self.sess["role"] != "a":
            return self.send_json(200, {"ok": True})
        old = self.session_token()
        token = app.sessions.create("g", 0, self.sess["exp"])
        app.sessions.revoke(old)
        self.audit("demote", sid=self.sid, new_sid=session_id(token))
        self.send_json(200, {"ok": True},
                       {"Set-Cookie": self.cookie(token, max(0, self.sess["exp"] - int(app.sessions.clock())))})

    def logout(self):
        app = self.app
        self.audit("logout", sid=self.sid)
        app.sessions.revoke(self.session_token())
        return self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie("", 0)})

    def logout_others(self):
        app = self.app
        info = self.sess
        # 다른 기기 모두 로그아웃(잃어버린 스마트폰 등, SECR-07). 이 기기는 새 쿠키로 계속 쓴다
        self.read_body(1024)
        app.sessions.rotate()
        # 이 기기는 지금 역할(관리자)과 관리자 만료를 그대로 이어 쓴다
        token = app.sessions.create("a", info["admin_until"], info["exp"], admin_since=info.get("admin_since"))
        self.audit("logout_others", sid=session_id(token), ua=self.ua)
        log.warning("다른 기기 모두 로그아웃")
        return self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie(token, app.sessions.max_age)})

    def warm_live(self):
        """웹 화면이 곧 실시간 영상(기본 저화질)을 요청한다. 공기계 연결을 미리 시작한다(첫 화면 단축)."""
        relay = self.app.live.get("lq")
        if relay is not None:
            relay.warm()
