"""허브(IFH) 처리: 상태 조회(기다리기 포함)·통화 허용, 응답 서명, 요청 서명·토큰 확인, nonce."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
import urllib.parse

from ..auth import token_equal

# 로그 이름은 나누기 전과 같게 둔다(로그 형식에 로거 이름이 들어감: "INFO homecam.server: ...")
log = logging.getLogger("homecam.server")

# 허브 응답 서명(IFH, SECR-08): HMAC-SHA256(hub.token, "homecam-hub-v1\n<메서드> <경로>\n<nonce>\n<본문>")
HUB_SIG_VERSION = "homecam-hub-v1"
HUB_NONCE = re.compile(r"^[0-9a-f]{32}$")
HUB_NONCE_TTL_S = 120      # RPi 가 낸 nonce 를 POST 에 쓸 수 있는 시간
HUB_NONCE_KEEP = 16        # 최근에 낸 nonce 몇 개만 기억(재시작하면 사라져도 됨)
# 허브 기다리기(IFH-01): GET /hub/status?wait=<초>&since=<tag>. 요청 서명(X-Hub-Sig)이 맞을 때만 기다린다
HUB_WAIT_MAX_S = 25        # 한 번에 기다리는 시간 상한. 0~25 밖이거나 숫자가 아니면 기다리지 않음(wait_s 0)
HUB_WAITERS_MAX = 4        # 동시에 기다리는 요청 상한(넘으면 바로 답함, wait_s 0). 같은 IP 의 새 기다림은 옛 것을 대신함
HUB_TAG = re.compile(r"^[0-9a-f]{16}$")


class HubMixin:
    # ---------- 허브 (IFH) ----------
    def hub_status(self):
        app = self.app
        path = "/hub/status"
        # 허브가 5초마다 부른다. 정상 조회는 감사 로그에 남기지 않는다.
        # nonce: POST 에 쓸 1회용 값. 드라이버가 X-Hub-Nonce 를 보내면 응답에 서명한다
        # 기다리기(?wait=&since=): 서명이 맞으면 지문(rev)이 바뀌거나 시간이 다 될 때까지 답을 미룬다
        # wait_s: 실제로 적용한 기다림(초). 기다리지 않았으면 0. 이 필드가 있으면 기다리기를 지원하는 서버
        nonce = self.headers.get("X-Hub-Nonce")
        query = urllib.parse.urlsplit(self.path).query
        wait_s, result = self.hub_wait_params(path, query, nonce)
        if wait_s is None:
            return self.send_json(401, {"ok": False})
        if wait_s:
            if not app.hub_seen.add(nonce):
                wait_s, result = 0, "replay"   # 같은 요청을 다시 보냄: 기다리지 않는다
            else:
                result = app.state.hub_wait(self.hub_since, wait_s, HUB_WAITERS_MAX, self.client_ip)
                if result not in ("changed", "timeout"):
                    wait_s = 0   # busy·superseded·stopping: 드라이버가 조회 주기 뒤에 다시 건다
        obj = {**app.state.hub_status(), "rtsp": app.rtsp_status(), "nonce": app.hub_nonces.issue(),
               "wait_s": wait_s, **({"wait_result": result} if result else {})}
        if result in ("superseded", "stopping"):
            self.close_connection = True
        try:
            return self.send_hub(200, obj, "GET /hub/status", nonce)
        except OSError:
            self.close_connection = True   # 기다리는 사이 허브가 끊음
            return

    def hub_call_enable(self):
        app = self.app
        path = "/hub/call-enable"
        raw = self.read_body(1024)
        if raw is None:
            return
        nonce = self.hub_post_auth(path, raw)
        if nonce is False:
            return self.send_json(401, {"ok": False})
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            body = None
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            return self.send_json(400, {"ok": False})
        app.state.set_call_enabled(enabled)
        self.audit("hub_call_enable", enabled=enabled, signed=nonce is not None)
        return self.send_hub(200, {"ok": True, "enabled": app.state.call_enabled,
                                   "call_allow_remaining_s": app.state.call_allow_remaining_s()},
                             "POST /hub/call-enable", nonce)

    def hub_sig(self, what: str, nonce: str, body: bytes) -> str:
        msg = f"{HUB_SIG_VERSION}\n{what}\n{nonce}\n".encode() + body
        return hmac.new(self.app.cfg.hub_token.encode(), msg, hashlib.sha256).hexdigest()

    def send_hub(self, status: int, obj, what: str, nonce: str | None):
        """허브 응답. nonce 가 형식에 맞으면 본문 바이트 그대로에 서명해 X-Hub-Sig 로 붙인다."""
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if nonce and HUB_NONCE.match(nonce) and self.app.cfg.hub_token:
            self.send_header("X-Hub-Sig", self.hub_sig(what, nonce, body))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def hub_wait_params(self, path: str, query: str, nonce: str | None) -> tuple[int | None, str | None]:
        """기다리기 쿼리 해석. (적용할 초, 바로 답한 까닭). 서명이 틀리면 (None, None) → 401.
        wait 가 0~25 정수가 아니거나 since 가 tag 형식이 아니면 기다리지 않는다(0). 서명이 없으면 기다리지 않는다(0).
        서명 대상은 보낸 그대로의 쿼리를 포함한 경로("GET /hub/status?wait=5&since=<tag>")"""
        q = urllib.parse.parse_qs(query, keep_blank_values=True)
        w, since = (q.get("wait") or [""])[0], (q.get("since") or [""])[0]
        if not (w.isdigit() and 0 < int(w) <= HUB_WAIT_MAX_S and HUB_TAG.match(since)):
            return 0, ("bad_query" if "wait" in q and w != "0" else None)
        if self.headers.get("X-Hub-Sig") is None:
            return 0, "unsigned"
        if not self.hub_get_auth(f"GET {path}?{query}", nonce):
            return None, None
        self.hub_since = since
        return int(w), None

    def hub_get_auth(self, what: str, nonce: str | None) -> bool:
        """허브 기다리기 요청의 서명 확인: X-Hub-Sig = HMAC(hub.token, "<판>\n<what>\n<허브 nonce>\n")(본문 없음).
        what 은 보낸 그대로의 쿼리를 포함한 경로. nonce 는 드라이버가 매번 새로 만든 값(RPi nonce 가 아님)"""
        app = self.app
        sig = self.headers.get("X-Hub-Sig")
        ok = (isinstance(nonce, str) and isinstance(sig, str) and bool(HUB_NONCE.match(nonce))
              and bool(app.cfg.hub_token) and hmac.compare_digest(self.hub_sig(what, nonce, b""), sig.strip().lower()))
        if ok:
            app.hub_rejects.ok(self.client_ip)
            return True
        self.audit_once(("hub_sig",), 60, "hub_sig_bad", path="/hub/status")
        app.hub_rejects.add(self.client_ip, "sig_bad")
        return False

    def hub_post_auth(self, path: str, raw: bytes):
        """허브 쓰기 요청 확인. 서명(X-Hub-Nonce + X-Hub-Sig)이면 그 nonce, 예전 방식(X-Hub-Token)이면 None,
        실패면 False. 예전 방식은 hub.require_sig = true 면 받지 않는다(토큰이 평문으로 오가므로)."""
        app = self.app
        nonce, sig = self.headers.get("X-Hub-Nonce"), self.headers.get("X-Hub-Sig")
        if sig is not None:
            ok = (isinstance(nonce, str) and HUB_NONCE.match(nonce) and bool(app.cfg.hub_token)
                  and hmac.compare_digest(self.hub_sig(f"POST {path}", nonce, raw), sig.strip().lower())
                  and app.hub_nonces.use(nonce))
            if ok:
                app.hub_rejects.ok(self.client_ip)
                return nonce
            self.audit_once(("hub_sig",), 60, "hub_sig_bad", path=path)
            # 서명은 맞고 nonce 만 지난 경우는 드라이버가 다시 하면 되므로 화면 경고에서 뺀다
            mac_ok = (isinstance(nonce, str) and HUB_NONCE.match(nonce) and bool(app.cfg.hub_token)
                      and hmac.compare_digest(self.hub_sig(f"POST {path}", nonce, raw), sig.strip().lower()))
            if not mac_ok:
                app.hub_rejects.add(self.client_ip, "sig_bad")
            return False
        # 토큰은 헤더로만 받는다. 쿼리 문자열의 토큰은 보지 않는다(SEC-05)
        token_ok = token_equal(self.headers.get("X-Hub-Token"), app.cfg.hub_token)
        if token_ok and not app.cfg.hub_require_sig:
            app.hub_rejects.ok(self.client_ip)
            return None
        self.audit_once(("hub401",), 60, "hub_token_bad", path=path)
        app.hub_rejects.add(self.client_ip, "unsigned" if token_ok else "token_bad")
        return False


class HubRejects:
    """최근에 거절한 허브 요청(웹 상태 경고용). 같은 곳에서 허브 요청이 통하면 지우고, 10분 동안 없으면 감춘다.
    IP 는 여기와 감사 로그에만 둔다(일반 로그에는 쓰지 않음)."""
    SHOW_S = 600

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.last: dict | None = None

    def add(self, ip: str, why: str):
        now = self.clock()
        with self.lock:
            r = self.last
            if r and r["ip"] == ip and r["why"] == why and now - r["at"] <= self.SHOW_S:
                r["at"], r["count"] = now, r["count"] + 1
            else:
                self.last = {"ip": ip, "why": why, "since": now, "at": now, "count": 1}

    def ok(self, ip: str, why: str | None = None):
        """같은 곳의 요청이 통함: 경고를 지운다. why 를 주면 그 이유의 경고만 지운다."""
        with self.lock:
            if self.last and self.last["ip"] == ip and (why is None or self.last["why"] == why):
                self.last = None

    def info(self) -> dict | None:
        now = self.clock()
        with self.lock:
            r = self.last
            if not r or now - r["at"] > self.SHOW_S:
                return None
            return {"why": r["why"], "ip": r["ip"], "count": r["count"],
                    "since_s": int(now - r["since"]), "last_s": int(now - r["at"])}


class HubSeen:
    """허브 기다리기 요청에 쓴 허브 nonce 를 잠깐 기억한다. 같은 요청을 다시 보내 기다림을 쌓지 못하게"""
    KEEP, TTL_S = 64, HUB_NONCE_TTL_S

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, float] = {}

    def add(self, nonce: str) -> bool:
        """처음 보는 nonce 면 기억하고 True"""
        now = self.clock()
        with self.lock:
            for k in [k for k, t in self.items.items() if now - t > self.TTL_S]:
                del self.items[k]
            if nonce in self.items:
                return False
            self.items[nonce] = now
            while len(self.items) > self.KEEP:
                self.items.pop(next(iter(self.items)))
            return True


class HubNonces:
    """RPi 가 /hub/status 응답에 넣어 준 1회용 nonce. POST 서명에 한 번만, 낸 지 120초 안에만 쓸 수 있다."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, float] = {}

    def issue(self) -> str:
        n = secrets.token_hex(16)
        with self.lock:
            self.items[n] = self.clock()
            while len(self.items) > HUB_NONCE_KEEP:
                self.items.pop(next(iter(self.items)))
        return n

    def use(self, nonce: str) -> bool:
        with self.lock:
            t = self.items.pop(nonce, None)
        return t is not None and self.clock() - t <= HUB_NONCE_TTL_S
