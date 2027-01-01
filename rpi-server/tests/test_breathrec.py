"""점 움직임 기록 중계(BRP-01~04) 시험. 공기계 흉내(camsim FakeBreathRec)의 합성 기록만 쓴다."""

import http.client
import json
import logging
import re
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam.config import Config
from homecam.handlers import breathrec
from homecam.server import App, make_server
from tests.test_server import ADMIN_HASH, ADMIN_PW, CAM_TOKEN, FFMPEG, HUB_TOKEN, PW_HASH, camsim, start, wait_for

COUNT = 173   # 시험에서 보내는 센 횟수. 로그·감사·응답 어디에도 나오면 안 된다


class BreathRecTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = camsim.FakeCamera(1, Path(cls.tmp.name), FFMPEG)
        cls.fake.config["breath_enabled"] = True
        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(cls.fake, CAM_TOKEN))
        cam_srv.daemon_threads = True
        cam_port = start(cam_srv)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=f"http://127.0.0.1:{cam_port}")
        cls.app = App(cls.cfg)
        cls.srv = make_server(cls.app)
        cls.port = start(cls.srv)
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"
        cls.logs = []

        class Grab(logging.Handler):
            def emit(self, rec):
                cls.logs.append(rec.getMessage())
        cls.grab = Grab(level=logging.DEBUG)
        logging.getLogger("homecam").addHandler(cls.grab)
        cls.old_level = logging.getLogger("homecam").level
        logging.getLogger("homecam").setLevel(logging.DEBUG)   # 실제 서버는 INFO 도 남긴다. 기본값(WARNING)이면 새는 것을 놓친다
        cls.admin = cls.login(True)
        cls.guest = cls.login(False)

    @classmethod
    def tearDownClass(cls):
        logging.getLogger("homecam").removeHandler(cls.grab)
        logging.getLogger("homecam").setLevel(cls.old_level)
        cls.app.stop()
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def tearDown(self):
        # 흘려보내는 처리가 끝날 때까지(잠금은 감사 기록을 남긴 뒤 풀린다). 다음 시험과 섞이지 않게
        self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked(), 30))

    def setUp(self):
        self.n_dl = len(self.audits("breath_rec_download"))
        r = self.fake.rec
        r.reset()
        r.log.update(starts=0, deletes=[], served=[], marks=[])
        r.sim.update(bytes=64 * 1024, chunk_delay_s=0.0, no_length=False, claim_bytes=None, short_by=0, expire_s=1800)

    @classmethod
    def raw(cls, method, path, body=None, cookie=None, timeout=15, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=timeout)
        h = {"Origin": f"http://127.0.0.1:{cls.port}"} if method in ("POST", "PUT", "DELETE") else {}
        h.update(headers or {})
        if cookie:
            h["Cookie"] = cookie
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r, raw

    @classmethod
    def login(cls, admin):
        r, _ = cls.raw("POST", "/api/login", {"password": "pw-for-test"})
        ck = r.getheader("Set-Cookie").split(";")[0]
        if admin:
            r, _ = cls.raw("POST", "/api/elevate", {"password": ADMIN_PW}, ck)
            assert r.status == 200
            ck = r.getheader("Set-Cookie").split(";")[0]
        return ck

    def call(self, method, path, body=None, cookie=None):
        r, raw = self.raw(method, path, body, cookie or self.admin)
        try:
            return r.status, json.loads(raw), r
        except ValueError:
            return r.status, raw, r

    def audits(self, ev):
        return [x for x in self.app.audit.recent(500) if x.get("ev") == ev]

    def last_audit(self, ev, n0):
        """n0 개 뒤에 새로 남은 ev 가운데 가장 최근 것(내려받기 기록은 응답을 다 보낸 뒤에 남는다)."""
        self.assertTrue(wait_for(lambda: len(self.audits(ev)) > n0), ev)
        return self.audits(ev)[0]

    def record_ready(self, nbytes=64 * 1024):
        self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked(), 30))   # 앞 내려받기의 지우기·감사까지
        self.fake.rec.sim["bytes"] = nbytes
        s, j, _ = self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        self.assertEqual(s, 200, j)
        s, j, _ = self.call("POST", "/api/breath/rec/stop")
        self.assertEqual((s, j["state"]), (200, "ready"))
        return j["id"]

    # ---------- 흐름 ----------
    def test_flow(self):
        n0 = len(self.audits("breath_rec_start"))
        s, j, _ = self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        self.assertEqual(s, 200)
        self.assertEqual(set(j), {"id", "max_s"})
        a = self.last_audit("breath_rec_start", n0)
        self.assertEqual((a.get("max_s"), a.get("result"), a.get("role")), (60, 200, "admin"))
        for body in ({"kind": "count_start"}, {"kind": "count_end"}, {"kind": "count", "n": COUNT},
                     {"kind": "count_start"}, {"kind": "count_cancel"}):
            s, j, _ = self.call("POST", "/api/breath/rec/mark", body)
            self.assertEqual((s, set(j)), (200, {"t_ns"}), body)
        s, j, _ = self.call("GET", "/api/breath/rec/status")
        self.assertEqual(s, 200)
        self.assertEqual(set(j), set(breathrec.REC_STATUS_KEYS) | {"marks"})
        self.assertEqual([m["kind"] for m in j["marks"]], ["count_start", "count_end", "count", "count_start", "count_cancel"])
        self.assertTrue(all(set(m) == {"kind", "t_ns"} for m in j["marks"]))   # 센 횟수는 돌려주지 않는다
        self.assertEqual(self.fake.rec.log["marks"][2]["n"], COUNT)              # 공기계 기록 파일에는 간다
        s, j, _ = self.call("POST", "/api/breath/rec/stop")
        self.assertEqual((s, j["state"], j["stop_reason"]), (200, "ready", "stop"))
        rid = j["id"]
        s, body, r = self.call("GET", "/api/breath/rec/file")
        self.assertEqual(s, 200)
        self.assertEqual(body, camsim.FakeBreathRec.content(64 * 1024))
        self.assertEqual(r.getheader("Content-Type"), "application/octet-stream")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertRegex(r.getheader("Content-Disposition"), r'^attachment; filename="breath-rec-\d{8}-\d{6}\.hcbr"$')
        self.assertIsNone(r.getheader("X-Rec-Id"))   # 공기계 id 는 웹에 넘기지 않는다
        d = self.last_audit("breath_rec_download", self.n_dl)
        self.assertEqual((d["complete"], d["bytes"], d["result"]), (True, 64 * 1024, 200))
        self.assertNotIn("deleted", d)
        # 받기는 지우지 않는다(BRX-03). 화면이 PC 저장을 확인한 뒤 그 id 로 지운다
        self.assertEqual(self.fake.rec.log["deletes"], [])
        self.assertEqual(self.call("GET", "/api/breath/rec/status")[1]["state"], "ready")
        n_del = len(self.audits("breath_rec_delete"))
        s, j, _ = self.call("DELETE", f"/api/breath/rec?id={rid}")
        self.assertEqual((s, j), (200, {"ok": True}))
        self.assertEqual(self.fake.rec.log["deletes"], [(rid, True)])
        self.assertEqual(self.call("GET", "/api/breath/rec/status")[1]["state"], "idle")
        self.assertEqual(self.last_audit("breath_rec_delete", n_del)["result"], 200)

    def test_nothing_left(self):
        """센 횟수·파일 바이트·기록 내용은 로그·감사에 없다. 감사는 정해진 필드만"""
        self.logs.clear()
        self.record_ready()
        self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        self.call("POST", "/api/breath/rec/mark", {"kind": "count_start"})
        self.call("POST", "/api/breath/rec/mark", {"kind": "count_end"})
        self.assertEqual(self.call("POST", "/api/breath/rec/mark", {"kind": "count", "n": COUNT})[0], 200)
        self.call("POST", "/api/breath/rec/stop")
        self.call("GET", "/api/breath/rec/file")
        self.call("DELETE", "/api/breath/rec")
        time.sleep(0.3)   # 감사 기록은 응답 뒤에 남는다
        items = [x for x in self.app.audit.recent(500) if x.get("ev", "").startswith("breath_rec")]
        allowed = {"t", "ms", "ts", "ev", "ip", "port", "role", "sid", "cam", "cam_name", "ua", "max_s", "result", "bytes", "complete", "deleted",
                   "secs", "seq", "h", "prev"}
        for x in items:
            self.assertLessEqual(set(x), allowed, x)
        text = json.dumps(items) + "\n".join(self.logs)
        # 시각·포트·sid·걸린 시간에는 같은 숫자가 우연히 섞일 수 있어 그 칸은 빼고, 로그는 따로 선 숫자만 본다
        chance = {"t", "ms", "ts", "port", "sid", "secs", "seq", "h", "prev"}
        fixed = json.dumps([{k: v for k, v in x.items() if k not in chance} for x in items])
        alone = r"(?<![0-9A-Za-z.])%d(?![0-9A-Za-z])" % COUNT
        self.assertNotRegex(fixed, alone)
        self.assertNotRegex("\n".join(self.logs), alone)
        self.assertNotIn("HCBR", text)
        self.assertNotIn("t_ns", text)
        self.assertFalse([x for x in self.app.audit.recent(500) if x.get("ev", "") == "breath_rec_mark"])   # 표시는 남기지 않음(BRP-04)
        self.assertTrue([x for x in self.app.audit.recent(500) if x.get("ev", "") == "breath_rec_stop"])     # 멈춤은 사실만(관리자 조작)
        s, j, _ = self.call("GET", "/api/state")
        self.assertFalse([k for k in j if k == "rec" or k.startswith("breath_rec")])   # 웹 상태에는 기록 칸이 없다

    # ---------- 본문 검사 ----------
    def test_bodies(self):
        sent = []
        cam = self.app.primary.cam
        orig = cam.json

        def spy(method, path, params=None, body=None):
            sent.append((method, path, params, body))
            return orig(method, path, params, body)
        cam.json = spy
        try:
            for b in ({"max_s": 30}, {"max_s": 601}, {"max_s": "60"}, {"max_s": True}, {"max_s": 60.5}):
                self.assertEqual(self.call("POST", "/api/breath/rec/start", b)[0], 400, b)
            self.assertEqual(self.fake.rec.log["starts"], 0)
            self.assertEqual(self.call("POST", "/api/breath/rec/start", {"max_s": 120, "points": 900})[0], 200)
            self.assertEqual(sent[-1][3], {"max_s": 120})                                   # 정해진 키만
            for b in ({"kind": "x"}, {"kind": "count"}, {"kind": "count", "n": 301}, {"kind": "count", "n": -1},
                      {"kind": "count", "n": True}, {"kind": "count", "n": "3"}, {"kind": "count", "n": 2.0}, {}):
                s, j, _ = self.call("POST", "/api/breath/rec/mark", b)
                self.assertEqual((s, j.get("code")), (400, "bad_mark"), b)
            self.assertEqual(self.call("POST", "/api/breath/rec/mark", {"kind": "count_start"})[0], 200)
            self.assertEqual(self.call("POST", "/api/breath/rec/mark", {"kind": "count_end", "n": 5})[0], 200)
            self.assertEqual(sent[-1][3], {"kind": "count_end"})                              # n 은 count 만
            self.assertEqual(self.call("POST", "/api/breath/rec/mark", {"kind": "count", "n": 0, "note": "z"})[0], 200)
            self.assertEqual(sent[-1][3], {"kind": "count", "n": 0})
            s, j, _ = self.call("POST", "/api/breath/rec/start", {"max_s": 60})
            self.assertEqual((s, j.get("code")), (409, "busy"))
            self.assertEqual(self.call("DELETE", "/api/breath/rec?id=../x")[0], 400)
        finally:
            cam.json = orig

    def test_breath_off_and_codes(self):
        self.fake.config["breath_enabled"] = False
        try:
            s, j, _ = self.call("POST", "/api/breath/rec/start", {})
            self.assertEqual((s, j.get("code")), (409, "breath_off"))
        finally:
            self.fake.config["breath_enabled"] = True
        s, j, _ = self.call("POST", "/api/breath/rec/mark", {"kind": "count_start"})
        self.assertEqual((s, j.get("code")), (409, "not_recording"))
        s, j, _ = self.call("GET", "/api/breath/rec/file")
        self.assertEqual((s, j.get("code")), (404, "none"))
        self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        s, j, _ = self.call("GET", "/api/breath/rec/file")
        self.assertEqual((s, j.get("code")), (409, "recording"))
        s, j, _ = self.call("DELETE", "/api/breath/rec?id=deadbeef00000000")
        self.assertEqual((s, j.get("code")), (409, "other_id"))   # 다른 기록은 지우지 않는다
        self.assertEqual(self.fake.rec.status()["state"], "recording")

    def test_app_names(self):
        """IFC-13 이름: stop_reason(stop·max·error)은 그대로 넘기고, grid_* 는 넘기지 않는다.
        앱 오류는 {"ok":false,"error":"<코드>"} 의 error 칸. RPi 는 그것을 웹의 code 칸으로 옮긴다"""
        st = lambda: self.call("GET", "/api/breath/rec/status")[1]
        self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        self.assertIn("grid_steps", self.fake.rec.status())                  # 공기계 흉내에는 있다
        self.assertFalse([k for k in st() if k.startswith("grid")])            # 웹에는 정해진 키만
        self.fake.rec.t0 -= 61                                                 # 최대 시간이 지남
        self.assertEqual((st()["state"], st()["stop_reason"]), ("ready", "max"))
        self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        self.fake.rec.fail()
        self.assertEqual(st()["stop_reason"], "error")
        rid = st()["id"]
        self.assertEqual(self.call("DELETE", f"/api/breath/rec?id={rid}")[0], 200)
        s, j, _ = self.call("DELETE", f"/api/breath/rec?id={rid}")             # 기록 없음
        self.assertEqual((s, j.get("code")), (404, "none"))
        _, raw = self.fake.rec.delete(None)                                    # 앱 모양: error 칸에 코드
        self.assertEqual(raw, {"ok": False, "error": "none"})

    def test_count_rules(self):
        """세기 규칙은 공기계가 지키고 RPi 는 코드를 그대로 넘긴다(앱 설계 2027-01-01)"""
        mark = lambda kind, **kw: self.call("POST", "/api/breath/rec/mark", {"kind": kind, **kw})[:2]
        self.call("POST", "/api/breath/rec/start", {"max_s": 60})
        self.assertEqual(mark("count_end")[1].get("code"), "no_count")       # 열린 세기 없음
        self.assertEqual(mark("count_cancel")[1].get("code"), "no_count")
        self.assertEqual(mark("count", n=3)[1].get("code"), "no_count")      # 닫힌 구간 없음
        mark("count_start"); mark("count_start")                              # 앞 구간은 취소로 닫힘
        self.assertEqual(mark("count", n=3)[1].get("code"), "no_count")      # 취소된 구간
        self.assertEqual(mark("count_end")[0], 200)
        self.call("POST", "/api/breath/rec/stop")                             # 멈춘 직후(ready)
        self.assertEqual(mark("count", n=4)[0], 200)                          # 끝·횟수는 받는다
        self.assertEqual(mark("count_start")[1].get("code"), "not_recording")
        self.assertEqual(self.call("GET", "/api/breath/rec/status")[1]["max_s"], 60)
        self.call("DELETE", "/api/breath/rec")
        self.assertEqual(mark("count_end")[1].get("code"), "not_recording")  # 기록 없음

    def test_guest_denied(self):
        for m, p in (("POST", "/api/breath/rec/start"), ("POST", "/api/breath/rec/stop"), ("POST", "/api/breath/rec/mark"),
                     ("GET", "/api/breath/rec/status"), ("GET", "/api/breath/rec/file"), ("DELETE", "/api/breath/rec")):
            self.assertEqual(self.call(m, p, {} if m == "POST" else None, self.guest)[0], 403, p)
            self.assertEqual(self.raw(m, p, {} if m == "POST" else None)[0].status, 401, p)
        self.assertEqual(self.fake.rec.log["starts"], 0)

    # ---------- 내려받기 한도 ----------
    def test_bad_file_responses(self):
        rid = self.record_ready()
        self.fake.rec.sim["no_length"] = True
        s, j, _ = self.call("GET", "/api/breath/rec/file")
        self.assertEqual(s, 502)
        self.fake.rec.sim.update(no_length=False, claim_bytes=breathrec.REC_MAX_BYTES + 1)
        s, j, _ = self.call("GET", "/api/breath/rec/file")
        self.assertEqual(s, 502)
        self.fake.rec.sim.update(claim_bytes=None, short_by=1000)       # 길이보다 덜 보냄
        with self.assertRaises(http.client.IncompleteRead):
            self.call("GET", "/api/breath/rec/file")
        time.sleep(0.3)
        self.assertEqual(self.fake.rec.log["deletes"], [])              # 끝까지 못 보냈으면 지우지 않는다
        self.assertEqual(self.fake.rec.status()["state"], "ready")
        self.assertEqual(self.fake.rec.status()["id"], rid)
        d = self.last_audit("breath_rec_download", self.n_dl)
        self.assertFalse(d["complete"])

    def test_one_at_a_time(self):
        self.record_ready(640 * 1024)
        self.fake.rec.sim["chunk_delay_s"] = 0.2
        out = {}
        t = threading.Thread(target=lambda: out.update(first=self.call("GET", "/api/breath/rec/file")[0]))
        t.start()
        self.assertTrue(wait_for(lambda: self.app.breath_rec_lock.locked()))
        s, j, _ = self.call("GET", "/api/breath/rec/file")
        self.assertEqual((s, j.get("code")), (409, "download_busy"))
        t.join(20)
        self.assertEqual(out["first"], 200)

    def test_pc_disconnect_keeps_record(self):
        rid = self.record_ready(2 * 1024 * 1024)
        self.fake.rec.sim["chunk_delay_s"] = 0.05
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("GET", "/api/breath/rec/file", headers={"Cookie": self.admin})
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        r.read(100 * 1024)
        r.close()   # PC 가 도중에 끊음
        c.close()
        # 공기계는 다 보냈다고 지우지 않는다(계약 1). RPi 는 PC 가 끊기면 공기계 연결을 닫고 DELETE 를 보내지 않는다
        self.assertTrue(wait_for(lambda: self.fake.rec.log["served"], 20))
        self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked(), 20))
        self.assertEqual(self.fake.rec.log["deletes"], [])
        self.assertEqual(self.fake.rec.status()["id"], rid)
        self.assertFalse(self.app.breath_rec_lock.locked())
        self.fake.rec.sim["chunk_delay_s"] = 0.0
        s, body, _ = self.call("GET", "/api/breath/rec/file")           # 다시 받을 수 있다
        self.assertEqual((s, len(body)), (200, 2 * 1024 * 1024))

    def test_rate_and_total_limit(self):
        self.record_ready(512 * 1024)
        old = breathrec.REC_RATE_BPS, breathrec.REC_TOTAL_S
        try:
            breathrec.REC_RATE_BPS = 256 * 1024
            t0 = time.monotonic()
            s, body, _ = self.call("GET", "/api/breath/rec/file")
            took = time.monotonic() - t0
            self.assertEqual((s, len(body)), (200, 512 * 1024))
            self.assertGreater(took, 1.5)                                  # 초당 256KB 로 512KB
            self.record_ready(1024 * 1024)
            n_del = len(self.fake.rec.log["deletes"])
            breathrec.REC_RATE_BPS, breathrec.REC_TOTAL_S = 10 ** 9, 0.5
            self.fake.rec.sim["chunk_delay_s"] = 0.2
            with self.assertRaises(http.client.IncompleteRead):
                self.call("GET", "/api/breath/rec/file")
            time.sleep(0.5)
            self.assertEqual(len(self.fake.rec.log["deletes"]), n_del)    # 시간 초과면 지우지 않음
        finally:
            breathrec.REC_RATE_BPS, breathrec.REC_TOTAL_S = old

    def test_download_keeps_record(self):
        """받기는 몇 번이든 되고 지우지 않는다. ?id= 가 지금 기록과 다르면 보내지 않는다(받은 파일과 지울 id 가 같게)"""
        rid = self.record_ready()
        for _ in range(2):
            s, body, _ = self.call("GET", f"/api/breath/rec/file?id={rid}")
            self.assertEqual((s, len(body)), (200, 64 * 1024))
            self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked()))
        self.assertEqual(self.fake.rec.log["deletes"], [])
        self.assertEqual(self.fake.rec.status()["id"], rid)
        served = len(self.fake.rec.log["served"])
        s, j, _ = self.call("GET", "/api/breath/rec/file?id=0000000000000000")
        self.assertEqual((s, j.get("code")), (409, "other_id"))
        self.assertEqual(self.call("GET", "/api/breath/rec/file?id=../x")[0], 400)
        self.assertEqual(self.fake.rec.log["deletes"], [])
        s, j, _ = self.call("DELETE", "/api/breath/rec?id=0000000000000000")
        self.assertEqual((s, j.get("code")), (409, "other_id"))
        self.assertEqual(self.fake.rec.status()["id"], rid)
        self.assertLessEqual(len(self.fake.rec.log["served"]), served + 1)

    def test_cross_site_download(self):
        """BRX-01: Sec-Fetch-Site 가 있으면 same-origin·none 만(다른 사이트에서 연 내려받기는 403, 공기계에 묻지도 않음)"""
        self.record_ready()
        for site in ("cross-site", "same-site", "bogus"):
            r, raw = self.raw("GET", "/api/breath/rec/file", cookie=self.admin, headers={"Sec-Fetch-Site": site})
            self.assertEqual((r.status, json.loads(raw).get("code")), (403, "cross_site"), site)
        self.assertEqual(self.fake.rec.log["served"], [])
        for site in ("same-origin", "none"):
            r, raw = self.raw("GET", "/api/breath/rec/file", cookie=self.admin, headers={"Sec-Fetch-Site": site})
            self.assertEqual((r.status, len(raw)), (200, 64 * 1024), site)
            self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked()))

    def test_reader_that_does_not_read(self):
        """BRX-02: 읽지 않는 PC 도 전체 한도 안에 잠금을 놓는다(쓰기 대기가 한도에 든다)"""
        import socket
        self.record_ready(30 * 1024 * 1024)
        old = breathrec.REC_RATE_BPS, breathrec.REC_TOTAL_S
        breathrec.REC_RATE_BPS, breathrec.REC_TOTAL_S = 10 ** 10, 1.5
        sk = socket.socket()
        try:
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sk.connect(("127.0.0.1", self.port))
            sk.sendall(f"GET /api/breath/rec/file HTTP/1.1\r\nHost: x\r\nCookie: {self.admin}\r\n\r\n".encode())
            self.assertTrue(wait_for(lambda: self.app.breath_rec_lock.locked(), 5))
            t0 = time.monotonic()
            self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked(), 10))
            self.assertLess(time.monotonic() - t0, 4.0)   # 고치기 전에는 쓰기 한도(30초)까지 쥠
        finally:
            sk.close()
            breathrec.REC_RATE_BPS, breathrec.REC_TOTAL_S = old
        d = self.last_audit("breath_rec_download", self.n_dl)
        self.assertFalse(d["complete"])
        self.assertEqual(self.fake.rec.log["deletes"], [])

    def test_status_types(self):
        """BRX-04: 공기계 상태 값은 정해진 형만 넘긴다"""
        orig = self.fake.rec.status
        self.fake.rec.status = lambda: {
            "state": "<b>x</b>", "id": "a b", "elapsed_s": "5", "max_s": True, "steps": 1.5, "bytes": [1],
            "stop_reason": "Bad Reason!", "expires_in_s": {"x": 1}, "config_changed": "yes",
            "marks": [{"kind": "count", "t_ns": "1", "n": 9}, {"kind": "evil", "t_ns": 1}, "x"], "extra": 1}
        try:
            s, j, _ = self.call("GET", "/api/breath/rec/status")
        finally:
            self.fake.rec.status = orig
        self.assertEqual(s, 200)
        self.assertEqual(j, {"state": None, "id": None, "elapsed_s": None, "max_s": None, "steps": None, "bytes": None,
                             "stop_reason": None, "expires_in_s": None, "config_changed": None,
                             "marks": [{"kind": "count", "t_ns": None}]})
        ok = breathrec.rec_status({"state": "ready", "id": "ab12", "elapsed_s": 12.3, "max_s": 600, "steps": 3.0, "bytes": 10,
                                   "stop_reason": "max", "expires_in_s": 1799, "config_changed": False,
                                   "marks": [{"kind": "count_end", "t_ns": 5}]})
        self.assertEqual(ok, {"state": "ready", "id": "ab12", "elapsed_s": 12.3, "max_s": 600, "steps": 3, "bytes": 10,
                              "stop_reason": "max", "expires_in_s": 1799, "config_changed": False,
                              "marks": [{"kind": "count_end", "t_ns": 5}]})


if __name__ == "__main__":
    unittest.main()
