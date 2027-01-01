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
        cls.admin = cls.login(True)
        cls.guest = cls.login(False)

    @classmethod
    def tearDownClass(cls):
        logging.getLogger("homecam").removeHandler(cls.grab)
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
    def raw(cls, method, path, body=None, cookie=None, timeout=15):
        c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=timeout)
        h = {"Origin": f"http://127.0.0.1:{cls.port}"} if method in ("POST", "PUT", "DELETE") else {}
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
        self.assertEqual((s, j["state"], j["stop_reason"]), (200, "ready", "stopped"))
        rid = j["id"]
        s, body, r = self.call("GET", "/api/breath/rec/file")
        self.assertEqual(s, 200)
        self.assertEqual(body, camsim.FakeBreathRec.content(64 * 1024))
        self.assertEqual(r.getheader("Content-Type"), "application/octet-stream")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertRegex(r.getheader("Content-Disposition"), r'^attachment; filename="breath-rec-\d{8}-\d{6}\.hcbr"$')
        self.assertIsNone(r.getheader("X-Rec-Id"))   # 공기계 id 는 웹에 넘기지 않는다
        self.assertTrue(wait_for(lambda: self.fake.rec.log["deletes"] == [(rid, True)]))   # 끝까지 보낸 뒤 그 id 로 지움
        self.assertEqual(self.call("GET", "/api/breath/rec/status")[1]["state"], "idle")
        d = self.last_audit("breath_rec_download", self.n_dl)
        self.assertEqual((d["complete"], d["deleted"], d["bytes"], d["result"]), (True, True, 64 * 1024, 200))
        n_del = len(self.audits("breath_rec_delete"))
        s, j, _ = self.call("DELETE", "/api/breath/rec")
        self.assertEqual((s, j), (200, {"ok": True}))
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
        allowed = {"t", "ms", "ts", "ev", "ip", "port", "role", "sid", "cam", "max_s", "result", "bytes", "complete", "deleted",
                   "secs", "seq", "h", "prev"}
        for x in items:
            self.assertLessEqual(set(x), allowed, x)
        text = json.dumps(items) + "\n".join(self.logs)
        self.assertNotIn(str(COUNT), text)
        self.assertNotIn("HCBR", text)
        self.assertNotIn("t_ns", text)
        self.assertFalse([x for x in self.app.audit.recent(500) if x.get("ev", "") in ("breath_rec_mark", "breath_rec_stop")])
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
        self.assertEqual((d["complete"], d["deleted"]), (False, False))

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

    def test_delete_fails_after_download(self):
        self.record_ready()
        orig = self.fake.rec.delete
        self.fake.rec.delete = lambda rid: (500, {"ok": False, "error": "boom"})
        try:
            s, body, _ = self.call("GET", "/api/breath/rec/file")
            self.assertEqual(s, 200)
        finally:
            self.assertTrue(wait_for(lambda: not self.app.breath_rec_lock.locked(), 20))
            self.fake.rec.delete = orig
        d = self.last_audit("breath_rec_download", self.n_dl)
        self.assertEqual((d["complete"], d["deleted"]), (True, False))   # 30분 만료로 지워진다(공기계)


if __name__ == "__main__":
    unittest.main()
