"""얼굴 잡힘 세기 중계(BRE-08 1단계) 시험. 관리자에게만, 손님·허브·로그·디스크에 새지 않음, 정해진 키·형만."""

import http.client
import json
import logging
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam.config import Config
from homecam.handlers import facecount
from homecam.server import App, make_server
from tests.test_server import ADMIN_HASH, ADMIN_PW, CAM_TOKEN, FFMPEG, HUB_TOKEN, PW_HASH, camsim, start, wait_for

GROW = 4321   # 시험에서 늘리는 프레임 수. 로그·허브·손님 응답·디스크 어디에도 나오면 안 된다


class FaceCountTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.state_dir = Path(cls.tmp.name) / "state"
        cls.state_dir.mkdir()
        cls.fake = camsim.FakeCamera(1, Path(cls.tmp.name), FFMPEG)
        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(cls.fake, CAM_TOKEN))
        cam_srv.daemon_threads = True
        cam_port = start(cam_srv)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=f"http://127.0.0.1:{cam_port}", state_dir=str(cls.state_dir))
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
        logging.getLogger("homecam").setLevel(logging.DEBUG)   # INFO·DEBUG 로 새는 것도 본다
        cls.admin = cls.login(True)
        cls.guest = cls.login(False)

    @classmethod
    def tearDownClass(cls):
        logging.getLogger("homecam").removeHandler(cls.grab)
        logging.getLogger("homecam").setLevel(cls.old_level)
        camsim.SIM_FACE_OLD = False
        cls.app.stop()
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        camsim.SIM_FACE_OLD = False
        self.fake.face.forced = None
        self.fake.face.zero("start")

    @classmethod
    def raw(cls, method, path, body=None, cookie=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=15)
        h = {"Origin": f"http://127.0.0.1:{cls.port}"} if method in ("POST", "PUT", "DELETE") else {}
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
        r, raw = self.raw(method, path, body, self.admin if cookie is None else cookie)
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def enable(self, on=True):
        ver = self.call("GET", "/api/config")[1]["version"]
        self.assertEqual(self.call("PUT", "/api/config", {"version": ver, "face_count_enabled": on})[0], 200)

    def grow(self, n=GROW, night=False):
        with self.fake.face.lock:
            self.fake.face.tick(True, night, False, n)

    def test_admin_flow(self):
        self.enable(False)
        s, j = self.call("GET", "/api/face-count")
        self.assertEqual(s, 200)
        self.assertEqual((j["face_modes"], j["face_max"]), (["off", "simple", "full"], 5))
        self.enable(True)
        self.grow()
        s, j = self.call("GET", "/api/face-count")
        f = j["face_count"]
        self.assertEqual(set(j), {"face_count", "face_modes", "face_max"})
        self.assertEqual(set(f), {"state", "mode", "reset_reason", "frames", "face_frames", "weak_frames", "multi_frames",
                                  "longest_run_ms", "counted_ms", "day", "night", "size_edges", "size_frames", "roi",
                                  "score_min", "score_max", "check"})
        self.assertEqual((f["state"], f["mode"], f["reset_reason"]), ("on", "simple", "enable"))
        self.assertGreaterEqual(f["frames"], GROW)
        self.assertEqual(len(f["size_frames"]), len(f["size_edges"]) + 1)
        n0 = len([x for x in self.app.audit.recent(500) if x.get("ev") == "face_count_reset"])
        s, j = self.call("POST", "/api/face-count/reset", {"ignored": 1})
        self.assertEqual((s, j["face_count"]["frames"], j["face_count"]["reset_reason"]), (200, 0, "user"))
        self.assertTrue(wait_for(lambda: len([x for x in self.app.audit.recent(500) if x.get("ev") == "face_count_reset"]) > n0))
        a = [x for x in self.app.audit.recent(500) if x.get("ev") == "face_count_reset"][0]
        self.assertEqual((a.get("result"), a.get("role")), (200, "admin"))
        # 줌을 바꾸면 0 부터(reset_reason zoom)
        self.grow(500)
        ver = self.call("GET", "/api/config")[1]["version"]
        self.call("PUT", "/api/config", {"version": ver, "zoom": 2.0})
        f = self.call("GET", "/api/face-count")[1]["face_count"]
        self.assertEqual(f["reset_reason"], "zoom")
        self.assertLess(f["frames"], 500)
        self.enable(False)
        self.assertEqual(self.call("GET", "/api/face-count")[1]["face_count"]["state"], "stopped")
        s, j = self.call("PUT", "/api/config", {"face_count_enabled": "yes"})
        self.assertEqual((s, j.get("code")), (400, "not_boolean:face_count_enabled"))

    def test_roles(self):
        for m, p in (("GET", "/api/face-count"), ("POST", "/api/face-count/reset")):
            body = {} if m == "POST" else None
            self.assertEqual(self.call(m, p, body, self.guest)[0], 403, p)
            self.assertEqual(self.call(m, p, body, "")[0], 401, p)
        r, _ = self.raw("POST", "/api/face-count/reset", {}, self.admin, {"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)                                   # 같은 출처 확인
        self.assertEqual(self.raw("POST", "/api/face-count/reset", {}, self.admin, {"Origin": ""})[0].status, 403)

    def test_not_leaked(self):
        """face_count 는 RPi 상태에 두지 않는다: 손님·관리자 상태, 허브, 로그, 디스크에 없다. 얼굴 능력은 관리자 camera_caps 에만"""
        self.logs.clear()
        self.enable(True)
        self.grow()
        self.call("GET", "/api/face-count")
        self.call("POST", "/api/face-count/reset", {})
        self.grow()
        self.app.events.refresh_status()   # GET /status 를 읽어 상태에 반영(여기에 face_count 가 들어 있다)
        self.assertTrue(wait_for(lambda: "face_max" in json.dumps(self.app.state.camera.info), 5))
        guest = self.call("GET", "/api/state", cookie=self.guest)[1]
        admin = self.call("GET", "/api/state")[1]
        hub = json.loads(self.raw("GET", "/hub/status", headers={"X-Hub-Token": HUB_TOKEN})[1])
        self.assertNotIn("face", json.dumps(guest))
        self.assertNotIn("face", json.dumps(hub))
        self.assertNotIn("face_count", json.dumps(admin))
        self.assertNotIn("face_frames", json.dumps(self.app.state.camera.info))
        self.assertEqual(admin["camera"]["camera_caps"]["face_max"], 5)   # 관리자에게는 능력만
        text = "\n".join(self.logs) + json.dumps(self.app.audit.recent(500))
        self.assertNotIn("face_frames", text)
        self.assertNotIn("face_count\"", text.replace("face_count_reset", "").replace("face_count_enabled", ""))
        self.assertNotRegex(text, rf"\b{GROW}\b")   # 숫자 전체가 같을 때만(기록 시각 ms 안에 우연히 들어간 것은 아님)
        for p in self.state_dir.rglob("*"):
            if p.is_file():
                self.assertNotIn(b"face_frames", p.read_bytes(), p)

    def test_old_app(self):
        camsim.SIM_FACE_OLD = True
        s, j = self.call("GET", "/api/face-count")
        self.assertEqual((s, j["face_count"], j["face_modes"], j["face_max"]), (200, None, None, None))
        s, j = self.call("POST", "/api/face-count/reset", {})
        self.assertEqual((s, j.get("code")), (404, "not_found"))

    def test_states_and_types(self):
        self.fake.face.forced = "not_applied"
        self.assertEqual(self.call("GET", "/api/face-count")[1]["face_count"]["state"], "not_applied")
        bad = {"state": "<b>", "mode": "face_priority", "reset_reason": "x", "frames": -1, "face_frames": True,
               "weak_frames": 1.5, "multi_frames": "3", "longest_run_ms": None, "counted_ms": 10,
               "day": {"frames": 3, "face_frames": "x"}, "night": "bad",
               "size_edges": [0.05, 2], "size_frames": [1, 2, 3], "roi": {"in": 1, "out": -2, "rect": [1, 2]},
               "score_min": 101, "score_max": 40, "check": {"scene_mode": "Face Priority!", "control_mode": "auto"},
               "rects": [[1, 2, 3, 4]], "landmarks": [1]}
        self.assertEqual(facecount.face_count_view(bad), {
            "state": None, "mode": None, "reset_reason": None, "frames": None, "face_frames": None, "weak_frames": None,
            "multi_frames": None, "longest_run_ms": None, "counted_ms": 10,
            "day": {"frames": 3, "face_frames": None}, "night": {"frames": None, "face_frames": None},
            "size_edges": [], "size_frames": [], "roi": {"in": 1, "out": None, "none": None},
            "score_min": None, "score_max": 40, "check": {"scene_mode": None, "control_mode": "auto"}})
        self.assertIsNone(facecount.face_count_view("x"))
        self.assertEqual(facecount.face_caps_view({"face_modes": ["simple", "evil"], "face_max": -1}),
                         {"face_modes": ["simple"], "face_max": None})


if __name__ == "__main__":
    unittest.main()
