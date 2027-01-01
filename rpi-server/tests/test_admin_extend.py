"""관리자 시간 연장("30분 연장") 시험. 시각은 세션 시계(sessions.clock)를 바꿔 흉내 낸다(실제로 기다리지 않음)."""

import http.client
import json
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam.config import ADMIN_MAX_S, Config
from homecam.handlers.auth import ADMIN_S
from homecam.server import App, make_server
from tests.test_server import ADMIN_HASH, ADMIN_PW, CAM_TOKEN, FFMPEG, HUB_TOKEN, PW_HASH, camsim, start, wait_for


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class AdminExtendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = camsim.FakeCamera(1, Path(cls.tmp.name), FFMPEG)
        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(cls.fake, CAM_TOKEN))
        cam_srv.daemon_threads = True
        cam_port = start(cam_srv)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=f"http://127.0.0.1:{cam_port}")
        cls.app = App(cls.cfg)
        cls.clock = Clock(float(int(cls.app.sessions.clock())))
        cls.app.sessions.clock = cls.clock
        cls.srv = make_server(cls.app)
        cls.port = start(cls.srv)
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def raw(self, method, path, body=None, cookie=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        h = {"Origin": f"http://127.0.0.1:{self.port}"} if method in ("POST", "PUT", "DELETE") else {}
        h.update(headers or {})
        if cookie:
            h["Cookie"] = cookie
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            h["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            j = json.loads(raw)
        except ValueError:
            j = None
        ck = r.getheader("Set-Cookie")
        return r.status, j, (ck.split(";")[0] if ck else None)

    def guest(self):
        s, _, ck = self.raw("POST", "/api/login", {"password": "pw-for-test"})
        self.assertEqual(s, 200)
        return ck

    def admin(self):
        s, _, ck = self.raw("POST", "/api/elevate", {"password": ADMIN_PW}, self.guest())
        self.assertEqual(s, 200)
        return ck

    def left(self, ck):
        j = self.raw("GET", "/api/state", cookie=ck)[1]
        return j["role"], j["admin_left_s"], j.get("admin_more_s")

    def extend(self, ck, body=None):
        return self.raw("POST", "/api/admin/extend", {} if body is None else body, ck)

    def audits(self):
        return [x for x in self.app.audit.recent(500) if x.get("ev") == "admin_extend"]

    def test_extend_resets_to_30min_from_now(self):
        ck = self.admin()
        self.assertEqual(self.left(ck), ("admin", ADMIN_S, ADMIN_MAX_S - ADMIN_S))
        self.clock.t += 20 * 60
        n0 = len(self.audits())
        s, j, new = self.extend(ck, {"seconds": 99999, "admin_left_s": 99999})   # 본문의 시간은 읽지 않는다
        self.assertEqual((s, j["admin_left_s"]), (200, ADMIN_S))                 # 남은 10분에 더하지 않고 지금부터 30분
        self.assertEqual(j["admin_more_s"], ADMIN_MAX_S - 20 * 60 - ADMIN_S)
        self.assertTrue(new)
        self.assertEqual(self.left(new)[:2], ("admin", ADMIN_S))
        self.assertTrue(wait_for(lambda: len(self.audits()) > n0))
        a = self.audits()[0]
        self.assertEqual((a.get("result"), a.get("role")), ("ok", "admin"))
        self.assertFalse({"seconds", "admin_left_s", "until"} & set(a))          # 값은 결과만
        # 바로 다시 눌러도 줄지 않는다
        s, j, _ = self.extend(new)
        self.assertEqual((s, j["admin_left_s"]), (200, ADMIN_S))

    def test_four_hour_limit(self):
        ck = self.admin()
        for _ in range(8):   # 25분마다 8번(200분까지)
            self.clock.t += 25 * 60
            s, j, ck2 = self.extend(ck)
            self.assertEqual(s, 200)
            ck = ck2 or ck
        self.assertEqual(self.left(ck)[1], ADMIN_S)
        self.assertEqual(self.left(ck)[2], 10 * 60)   # 200분에 늘려 230분까지: 한도(240분)까지 10분
        self.clock.t += 15 * 60   # 215분: 지금부터 30분이면 245분이라 한도 240분까지만(남은 만큼만)
        s, j, ck = self.extend(ck)
        self.assertEqual((s, j["admin_left_s"], j["admin_more_s"]), (200, 25 * 60, 0))
        self.assertEqual(self.left(ck)[2], 0)
        s, j, none = self.extend(ck)
        self.assertEqual((s, j.get("code"), none), (409, "extend_limit", None))
        self.assertEqual(self.audits()[0].get("result"), "limit")
        self.clock.t += 25 * 60   # 한도에 닿으면 손님으로(다시 암호)
        self.assertEqual(self.left(ck)[0], "guest")
        self.assertEqual(self.extend(ck)[0], 403)

    def test_expired_guest_cross_origin_refused(self):
        ck = self.admin()
        self.clock.t += ADMIN_S + 1
        s, j, _ = self.extend(ck)
        self.assertEqual((s, j.get("elevate")), (403, True))   # 시간이 지났으면 전처럼 암호를 다시
        self.assertEqual(self.extend(self.guest())[0], 403)
        self.assertEqual(self.extend(None)[0], 401)
        ck = self.admin()
        for origin in ("http://evil.example", ""):
            self.assertEqual(self.raw("POST", "/api/admin/extend", {}, ck, {"Origin": origin})[0], 403)

    def test_other_session_unchanged(self):
        a, b = self.admin(), self.admin()
        self.clock.t += 10 * 60
        _, _, a2 = self.extend(a)
        self.assertEqual(self.left(a2)[1], ADMIN_S)
        self.assertEqual(self.left(b)[1], ADMIN_S - 10 * 60)

    def test_logout_and_demote_cut_extended(self):
        ck = self.admin()
        self.clock.t += 60
        _, _, ext = self.extend(ck)
        self.assertEqual(self.raw("POST", "/api/logout", {}, ck)[0], 200)   # 연장 전 쿠키로 로그아웃해도 같은 세션
        self.assertEqual(self.extend(ext)[0], 401)
        self.assertEqual(self.raw("GET", "/api/state", cookie=ext)[0], 401)
        ck = self.admin()
        _, _, ext = self.extend(ck)
        s, _, g = self.raw("POST", "/api/demote", {}, ext)
        self.assertEqual(s, 200)
        self.assertEqual(self.raw("GET", "/api/state", cookie=ext)[0], 401)
        self.assertEqual(self.extend(g)[0], 403)

    def test_logout_others_keeps_limit(self):
        ck = self.admin()
        self.clock.t += 60
        s, _, mine = self.raw("POST", "/api/logout-others", {}, ck)
        self.assertEqual(s, 200)
        self.assertEqual(self.left(mine)[2], ADMIN_MAX_S - ADMIN_S - 0)   # 올린 때를 잃지 않는다
        self.clock.t += ADMIN_MAX_S
        self.assertEqual(self.left(mine)[0], "guest")

    def test_forged_and_old_cookies(self):
        s = self.app.sessions
        now = int(self.clock())
        exp = now + 86400
        old = "homecam_session=" + s.create("a", now + ADMIN_S, exp)   # 이 판 전의 관리자 쿠키(올린 때 없음)
        self.assertEqual(self.left(old)[2], ADMIN_MAX_S - ADMIN_S)
        self.assertEqual(self.extend(old)[0], 200)
        self.assertEqual(s.check(s.create("a", now, exp, admin_since=now + 1)), "bad")   # 올린 때가 끝보다 늦음
        tok = s.create("a", now + 60, exp, admin_since=now)
        parts = tok.split(".")
        parts[4] = str(now - 10 * ADMIN_MAX_S)   # 서명 밖에서 올린 때를 바꾸면 서명이 틀린다
        self.assertEqual(s.check(".".join(parts)), "bad")
        g = s.create("g", 0, exp)
        self.assertEqual(len(g.split(".")), 5)   # 손님 쿠키 모양은 그대로


    def test_clock_goes_back(self):
        """AXT-02(전부터, 그대로 두기로 함): 세션 시계는 벽시계라 뒤로 가면 남은 시간이 그만큼 늘어난다.
        지금 동작을 적어 둔다. 연장은 끝 시각을 줄이지 않고, 한도까지 남은 초(admin_more_s)는 끝 시각 기준이라 그대로다"""
        ck = self.admin()
        self.clock.t -= 60 * 60   # 시계가 1시간 뒤로
        self.assertEqual(self.left(ck), ("admin", ADMIN_S + 3600, ADMIN_MAX_S - ADMIN_S))
        s, j, new = self.extend(ck)   # 지금+30분이 끝 시각보다 이르므로 그대로(줄이지 않음)
        self.assertEqual((s, j["admin_left_s"], j["admin_more_s"]), (200, ADMIN_S + 3600, ADMIN_MAX_S - ADMIN_S))
        self.clock.t += 60 * 60   # 시계가 돌아옴: 늘어난 것은 사라진다
        self.assertEqual(self.left(new or ck)[:2], ("admin", ADMIN_S))

    def test_old_cookie_logout_others_then_extend(self):
        """다섯 칸(이 판 전) 관리자 쿠키로 다른 기기 로그아웃을 한 뒤 연장해도 한도가 늘지 않는다.
        다섯 칸은 "끝 시각 - 30분"에 올린 것으로 보고, 다른 기기 로그아웃은 끝 시각을 그대로 이어 쓴다"""
        t0 = int(self.clock())
        old = "homecam_session=" + self.app.sessions.create("a", t0 + ADMIN_S, t0 + 86400)   # t0 에 올린 옛 쿠키
        self.clock.t += 20 * 60
        s, _, mine = self.raw("POST", "/api/logout-others", {}, old)
        self.assertEqual(s, 200)
        self.assertEqual(len(mine.split("=", 1)[1].split(".")), 5)   # 올린 때를 모르는 채로 이어 쓴다(새로 지어내지 않음)
        self.assertEqual(self.left(mine), ("admin", ADMIN_S - 20 * 60, ADMIN_MAX_S - ADMIN_S))
        ck, step = mine, 5 * 60   # 남은 10분 안에 처음 누르고, 그 뒤 25분마다 눌러 한도까지
        while True:
            self.clock.t += step
            step = 25 * 60
            s, j, new = self.extend(ck)
            ck = new or ck
            if s != 200 or j["admin_more_s"] == 0:
                break
        self.assertEqual(s, 200)
        self.assertEqual(int(self.clock()) + j["admin_left_s"], t0 + ADMIN_MAX_S)   # 끝은 처음 올린 때 + 4시간
        self.assertEqual(self.extend(ck)[0], 409)
        s, _, again = self.raw("POST", "/api/logout-others", {}, ck)   # 한도에 닿은 뒤 다시 해도 늘지 않음
        self.assertEqual((s, self.left(again)[2]), (200, 0))
        self.assertEqual(self.extend(again)[0], 409)


if __name__ == "__main__":
    unittest.main()
