"""경로 x 메서드 x 역할 응답 대조. server.py 를 나누기 전(리팩토링 2단계) 응답을 routes_baseline.json 에 적어 두고,
지금 코드가 같은 상태 코드·헤더 이름·오류 본문을 내는지 본다. 없는 경로·틀린 메서드·Origin 없는 쓰기·없는 공기계도 넣는다.

- 역할: none(쿠키 없음), guest(로그인), admin(관리자로 올림), hub(허브 토큰만, 쿠키 없음)
- 쓰기 본문은 JSON 이 아닌 "x" 로 보낸다: 잠금·세션 끊기 같은 부수 효과 없이 본문 검사까지의 순서를 본다
- 요청마다 남긴 감사 기록(이벤트·필드 이름, 정해진 값만)과 로그(로거·수준·문구 틀)도 견준다\n- 암호·토큰·쿠키 값은 기록하지 않는다(헤더는 이름만, 본문은 300 이상 응답의 JSON 만)
- 다시 적기: HOMECAM_ROUTES_RECORD=1 (동작을 일부러 바꿀 때만)
"""

import http.client
import json
import logging
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam import routes
from homecam.config import Config
from homecam.server import App, make_server
from tests.test_server import ADMIN_HASH, ADMIN_PW, CAM_TOKEN, FFMPEG, HUB_TOKEN, PW_HASH, camsim, start, wait_for

BASELINE = Path(__file__).with_name("routes_baseline.json")
METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS")
API = ("/api/login", "/api/logout", "/api/logout-others", "/api/elevate", "/api/demote", "/api/cams",
       "/api/audit", "/api/audit/days", "/api/audit/download", "/api/state", "/api/diag", "/api/view",
       "/api/system", "/api/ca.crt", "/api/timeline", "/api/config", "/api/lenses",
       "/api/media/lq_1_2", "/api/media/bad", "/api/media/", "/api/thumb/lq_1_2", "/api/thumb/bad",
       "/api/live", "/api/call/offer", "/api/call/hangup",
       "/api/nope", "/api/", "/api", "/api/state/", "/api/login/x")
HUB = ("/hub/status", "/hub/call-enable", "/hub/nope", "/hub/")
STATIC = ("/", "/index.html", "/login", "/login.html", "/app-core.js", "/style.css", "/nope.js", "/app.js")
ROLES = ("none", "guest", "admin", "hub")
ENDS_SESSION = ("/api/logout", "/api/logout-others", "/api/demote")   # 200 이면 쿠키를 새로 받는다
SKIP_HEADERS = {"date", "content-length", "connection", "keep-alive"}


class RouteMatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = camsim.FakeCamera(6, Path(cls.tmp.name), FFMPEG)
        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(cls.fake, CAM_TOKEN))
        cam_srv.daemon_threads = True
        cam_port = start(cam_srv)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=f"http://127.0.0.1:{cam_port}")
        cls.app = App(cls.cfg)
        cls.srv = make_server(cls.app)
        cls.done = [0]                          # 이 서버에서 끝난 연결 처리 수(연결 하나에 스레드 하나)
        cls.busy = [0]                          # 기록을 모으는 중(대조하는 요청의 처리 동안)
        inner = cls.srv.process_request_thread

        cls.handlers = set()                     # 이 서버의 요청 처리 스레드

        def counted(request, client_address):
            cls.handlers.add(threading.get_ident())
            try:
                inner(request, client_address)
            finally:
                cls.handlers.discard(threading.get_ident())
                cls.done[0] += 1
        cls.srv.process_request_thread = counted
        cls.port = start(cls.srv)
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"
        assert wait_for(lambda: cls.app.primary.state.camera.ok()), "공기계 상태 안 옴"
        # 요청마다 남긴 감사 기록(이벤트 이름·필드 이름, 값은 정해진 것만)과 로그(로거 이름·수준·문구 틀)를 모은다
        cls.seen = []
        write = cls.app.audit.write

        def audit_write(ev, ip=None, **fields):
            if threading.get_ident() in cls.handlers and cls.busy[0]:
                keep = {k: fields[k] for k in ("port", "role", "path", "method", "why", "enabled", "signed") if k in fields}
                cls.seen.append(["audit", ev, sorted(fields), keep])
            return write(ev, ip, **fields)
        cls.app.audit.write = audit_write

        class Grab(logging.Handler):
            def emit(self, rec):
                if rec.thread in cls.handlers and rec.levelno >= logging.INFO and cls.busy[0]:
                    cls.seen.append(["log", rec.name, rec.levelname, str(rec.msg)])
        cls.grab = Grab()
        logging.getLogger("homecam").addHandler(cls.grab)
        cls.old_level = logging.getLogger("homecam").level
        logging.getLogger("homecam").setLevel(logging.INFO)

    @classmethod
    def tearDownClass(cls):
        logging.getLogger("homecam").removeHandler(cls.grab)
        logging.getLogger("homecam").setLevel(cls.old_level)
        cls.app.stop()
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def raw(self, method, path, headers, body=None):
        """상태 코드·헤더 이름·(300 이상이면) 본문. 흘려보내는 응답(실시간 영상)은 머리만 읽고 끊는다."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        out = {"s": r.status, "h": sorted({k.lower() for k, _ in r.getheaders()} - SKIP_HEADERS)}
        if r.status >= 300 and method != "HEAD":
            data = r.read(4096)
            try:
                out["b"] = json.loads(data)
            except ValueError:
                out["b"] = "(json 아님)"
        elif method != "HEAD" and "/api/live" not in path:
            r.read()   # 끝이 있는 본문은 다 읽는다(중간에 끊어 생기는 기록을 없앤다)
        c.close()
        return out

    def cookie_for(self, role, jar):
        if role in jar:
            return jar[role]
        h = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("POST", "/api/login", body=json.dumps({"password": "pw-for-test"}), headers=h)
        r = c.getresponse(); r.read()
        ck = r.getheader("Set-Cookie").split(";")[0]
        if role == "admin":
            c.request("POST", "/api/elevate", body=json.dumps({"password": ADMIN_PW}), headers={**h, "Cookie": ck})
            r = c.getresponse(); r.read()
            assert r.status == 200, r.status
            ck = r.getheader("Set-Cookie").split(";")[0]
        c.close()
        jar[role] = ck
        return ck

    def matrix(self) -> dict:
        out, jar = {}, {}
        origin = f"http://127.0.0.1:{self.port}"
        cases = []
        for path in API + HUB + STATIC:
            for m in METHODS:
                for role in ROLES:
                    cases.append(("", role, m, path))
        for path in API:                                     # 없는 공기계(cam 인자)
            for m in ("GET", "POST", "PUT"):
                for role in ("guest", "admin"):
                    cases.append(("cam", role, m, path + "?cam=zz"))
        for path in API:                                     # 같은 출처가 아닌 쓰기
            for m in ("POST", "PUT", "DELETE"):
                for role in ("none", "guest", "admin"):
                    cases.append(("noorigin", role, m, path))
                    cases.append(("cross", role, m, path))
        for path in HUB:                                     # 허브 허용 목록에 없는 주소
            for m in ("GET", "HEAD", "POST"):
                for role in ("none", "hub"):
                    cases.append(("hubip", role, m, path))
        allow = list(self.cfg.hub_allow)
        for variant, role, m, path in cases:
            self.cfg.hub_allow[:] = [] if variant == "hubip" else allow
            h = {}
            if role in ("guest", "admin"):
                h["Cookie"] = self.cookie_for(role, jar)
            if role == "hub":
                h["X-Hub-Token"] = HUB_TOKEN
            body = None
            # PATCH·OPTIONS 는 표준 처리(501)가 본문을 읽지 않고 닫아 Windows 에서 RST 가 날 수 있어 본문 없이 보낸다
            if m in ("POST", "PUT", "DELETE"):
                body = b"x"
                h["Content-Type"] = "application/json"
                if variant == "cross":
                    h["Origin"] = "http://evil.example"
                elif variant != "noorigin":
                    h["Origin"] = origin
            key = f"{variant or '-'} {role} {m} {path}"
            self.seen.clear()
            before = self.done[0]
            self.busy[0] = 1
            try:
                out[key] = self.raw(m, path, h, body)
            except OSError as e:
                raise AssertionError(f"{key}: {e!r}") from e
            end = time.monotonic() + 10               # 응답 뒤에 남는 기록까지(이 연결의 처리 스레드가 끝날 때)
            while self.done[0] <= before and time.monotonic() < end:
                time.sleep(0.001)
            self.busy[0] = 0
            if self.seen:
                out[key]["a"] = list(self.seen)
            if out[key]["s"] == 200 and path.split("?")[0] in ENDS_SESSION:
                jar.clear()
        self.cfg.hub_allow[:] = allow
        return out

    def test_matrix(self):
        got = self.matrix()
        if os.environ.get("HOMECAM_ROUTES_RECORD") == "1":
            BASELINE.write_text(json.dumps(got, ensure_ascii=False, indent=0, sort_keys=True) + "\n", encoding="utf-8")
            self.skipTest(f"기록함: {len(got)}개")
        want = json.loads(BASELINE.read_text(encoding="utf-8"))
        self.assertEqual(sorted(got), sorted(want))
        diff = [f"{k}: {want[k]} -> {got[k]}" for k in want if got[k] != want[k]]
        self.assertEqual(diff, [], "\n".join(diff[:40]))



class RouteTableTest(unittest.TestCase):
    """경로 표(routes.ROUTES): 기본 거부, 손님 줄은 나누기 전 GUEST_API 와 같음, 점검이 틀린 줄을 막음."""

    def test_guest_rows_same_as_before(self):
        guest = {(r.method, r.path) for r in routes.ROUTES if r.role == routes.GUEST}
        self.assertEqual(guest, {   # 나누기 전 server.GUEST_API
            ("POST", "/api/logout"), ("GET", "/api/cams"), ("GET", "/api/live"),
            ("GET", "/api/state"), ("HEAD", "/api/state"), ("GET", "/api/view"),
            ("GET", "/api/ca.crt"), ("POST", "/api/diag"),
            ("POST", "/api/elevate"), ("POST", "/api/demote"), ("POST", "/api/call/hangup")})
        self.assertEqual([(r.method, r.path) for r in routes.ROUTES if r.role == routes.ANYONE], [("POST", "/api/login")])
        self.assertEqual({r.path for r in routes.ROUTES if not r.cam}, {"/api/login", "/api/elevate", "/api/demote"})

    def test_default_deny(self):
        self.assertIsNone(routes.find("GET", "/api/nope"))
        self.assertIsNone(routes.find("DELETE", "/api/view"))
        self.assertIsNone(routes.find("HEAD", "/api/thumb/x"))
        self.assertEqual(routes.find("HEAD", "/api/media/x").handler, "media_file")
        self.assertFalse(routes.allowed(None, "guest"))
        self.assertTrue(routes.allowed(None, "admin"))                    # 관리자는 공기계 고르기 뒤 404
        bad = routes.Route("GET", "/api/x", "", "api_state")
        for role in ("guest", "admin", "", None):
            self.assertFalse(routes.allowed(bad, role))                     # 권한을 적지 않은 줄: 아무도 못 씀
            self.assertFalse(routes.allowed(routes.find("POST", "/api/login"), role))   # 누구나 줄은 세션 전에만
            self.assertFalse(routes.allowed(routes.find("GET", "/hub/status"), role))   # 허브 줄은 웹에서 못 씀
        self.assertFalse(routes.allowed(routes.find("GET", "/api/system"), "guest"))

    def test_check_rejects_bad_rows(self):
        from homecam.server import Handler
        routes.check(handler_cls=Handler)
        R = routes.Route
        for row in (R("GET", "/api/x", "", "api_state"), R("GET", "/api/x", "손님이", "api_state"),
                    R("PATCH", "/api/x", routes.GUEST, "api_state"), R("GET", "/api/x", routes.HUB, "hub_status"),
                    R("GET", "/hub/x", routes.ADMIN, "hub_status"), R("POST", "/api/x", routes.ANYONE, "login"),
                    R("GET", "/api/*/x", routes.ADMIN, "api_state")):
            with self.assertRaises(ValueError, msg=row):
                routes.check((row,))
        with self.assertRaises(ValueError):
            routes.check((R("GET", "/api/x", routes.ADMIN, "api_state"), R("GET", "/api/x", routes.GUEST, "api_state")))
        with self.assertRaises(ValueError):
            routes.check((R("GET", "/api/x", routes.ADMIN, "no_such_handler"),), Handler)


if __name__ == "__main__":
    unittest.main()
