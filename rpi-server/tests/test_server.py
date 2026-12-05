"""서버 경로 시험. 실제 HTTP 서버와 공기계 시뮬레이터를 이 프로세스 안에서 띄운다."""

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam.auth import hash_password
from homecam.config import Config
from homecam.server import App, make_server

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sim"))
import camsim  # noqa: E402

HUB_TOKEN = "h" * 32
CAM_TOKEN = "c" * 32
FFMPEG = camsim.find_ffmpeg()


def start(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = camsim.FakeCamera(6, Path(cls.tmp.name), FFMPEG)
        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(cls.fake, CAM_TOKEN))
        cam_srv.daemon_threads = True
        cam_port = start(cam_srv)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=hash_password("pw-for-test"),
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=f"http://127.0.0.1:{cam_port}")
        cls.app = App(cls.cfg)
        cls.port = start(make_server(cls.app))
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"

    def req(self, method, path, body=None, headers=None, timeout=10):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        c.request(method, path, body=data, headers=headers or {})
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw), r
        except ValueError:
            return r.status, raw, r

    def login(self):
        s, _, r = self.req("POST", "/api/login", {"password": "pw-for-test"}, {"Content-Type": "application/json"})
        self.assertEqual(s, 200)
        return {"Cookie": r.getheader("Set-Cookie").split(";")[0]}

    def hub(self):
        return self.req("GET", "/hub/status")[1]

    # ---- IFH ----
    def test_hub_status_shape(self):
        s, j, _ = self.req("GET", "/hub/status")
        self.assertEqual(s, 200)
        self.assertEqual(set(j), {"ok", "motion", "motion_seq", "sound", "sound_seq", "call_enabled", "call_allow_remaining_s", "camera_ok"})
        self.assertTrue(j["camera_ok"])

    def test_hub_ip_allowlist(self):
        self.app.cfg.hub_allow = ["192.0.2.1"]
        try:
            self.assertEqual(self.req("GET", "/hub/status")[0], 403)
        finally:
            self.app.cfg.hub_allow = ["127.0.0.1"]

    def test_call_enable_token_and_push(self):
        h = {"Content-Type": "application/json"}
        self.assertEqual(self.req("POST", "/hub/call-enable", {"enabled": True}, h)[0], 401)
        self.assertEqual(self.req("POST", f"/hub/call-enable?token={HUB_TOKEN}", {"enabled": True}, h)[0], 401)
        s, j, _ = self.req("POST", "/hub/call-enable", {"enabled": True}, {**h, "X-Hub-Token": HUB_TOKEN})
        self.assertEqual((s, j), (200, {"ok": True, "enabled": True, "call_allow_remaining_s": 60}))
        self.assertTrue(self.hub()["call_enabled"])
        self.assertTrue(wait_for(lambda: self.fake.call_enabled is True))   # 공기계에 바로 전달(IFC-06)
        self.assertEqual(self.req("POST", "/hub/call-enable", {"enabled": "yes"},
                                  {**h, "X-Hub-Token": HUB_TOKEN})[0], 400)
        s, j, _ = self.req("POST", "/hub/call-enable", {"enabled": False}, {**h, "X-Hub-Token": HUB_TOKEN})
        self.assertEqual(j, {"ok": True, "enabled": False, "call_allow_remaining_s": 0})
        self.assertTrue(wait_for(lambda: self.fake.call_enabled is False))

    def test_call_allow_expires_and_call_survives(self):
        """허용 시간이 지나면 RPi가 끄고 공기계에 알린다. 새 통화는 403, 진행 중 통화는 끊지 않는다."""
        ck = self.login()
        jh = {**ck, "Content-Type": "application/json"}
        st = self.app.state
        st.call_allow_s = 1.0
        try:
            st.set_call_enabled(True)
            self.assertTrue(wait_for(lambda: self.fake.call_enabled is True))
            self.assertEqual(self.req("POST", "/api/call/offer", {"sdp": "v=0"}, jh)[0], 200)
            self.assertTrue(wait_for(lambda: self.fake.call_enabled is False, 4))   # 자동 꺼짐 전달
            self.assertFalse(self.hub()["call_enabled"])
            self.assertTrue(self.fake.call_active)          # RPi는 진행 중 통화를 끊지 않는다
            self.assertEqual(self.req("POST", "/api/call/offer", {"sdp": "v=0"}, jh)[0], 403)
            self.assertEqual(self.req("POST", "/api/call/hangup", {}, jh)[0], 200)   # 꺼져 있어도 끊기는 된다
            self.assertFalse(self.fake.call_active)
        finally:
            st.call_allow_s = 60.0
            st.set_call_enabled(False)
            self.fake.call_active = False

    # ---- IFC: SSE 감지 ----
    def test_detect_via_sse_counts_events_not_messages(self):
        before = self.hub()["sound_seq"]
        self.fake.detect("sound")   # 같은 event_id 로 1초 간격 3번
        self.assertTrue(wait_for(lambda: self.hub()["sound"] == "detected"))
        time.sleep(2.5)
        self.assertEqual(self.hub()["sound_seq"], before + 1)

    def test_status_from_camera(self):
        ck = self.login()
        self.assertTrue(wait_for(lambda: "battery_pct" in self.req("GET", "/api/state", headers=ck)[1]["camera"]))
        cam = self.req("GET", "/api/state", headers=ck)[1]["camera"]
        self.assertRegex(cam["app_version"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(cam["build_date"], r"^\d{4}-\d{2}-\d{2}$")

    # ---- IFW ----
    def test_api_requires_login(self):
        self.assertEqual(self.req("GET", "/api/state")[0], 401)
        self.assertEqual(self.req("GET", "/api/system")[0], 401)
        self.assertEqual(self.req("GET", "/api/media/lq_1")[0], 401)
        self.assertEqual(self.req("GET", "/api/live")[0], 401)

    def test_system_has_version(self):
        s, j, _ = self.req("GET", "/api/system", headers=self.login())
        self.assertEqual(s, 200)
        self.assertRegex(j["version"], r"^\d+\.\d+\.\d+")
        self.assertEqual(j["build_date"], "dev")

    def test_view_rotation(self):
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        self.assertEqual(self.req("GET", "/api/view")[0], 401)
        # 기본은 자동: 공기계가 알려 준 자세(camsim 0°)로 돌린다
        s, j, _ = self.req("GET", "/api/view", headers=ck)
        self.assertEqual((s, j["rotation"], j["effective"]), (200, "auto", 0))
        s, j, _ = self.req("PUT", "/api/view", {"rotation": 90}, js)
        self.assertEqual((s, j["rotation"], j["effective"]), (200, 90, 90))
        s, j, _ = self.req("GET", "/api/state", headers=ck)
        self.assertEqual((j["view"]["rotation"], j["view"]["effective"]), (90, 90))
        for bad in (45, "90", "Auto", True, None):
            self.assertEqual(self.req("PUT", "/api/view", {"rotation": bad}, js)[0], 400)
        port = int(self.cfg.camera_base_url.rsplit(":", 1)[1])

        def orient(rot):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", "/sim/orientation", body=json.dumps({"rotation": rot}),
                      headers={"X-Cam-Token": CAM_TOKEN, "Content-Type": "application/json"})
            c.getresponse().read()
            c.close()

        try:
            s, j, _ = self.req("PUT", "/api/view", {"rotation": "auto"}, js)
            self.assertEqual((s, j["rotation"]), (200, "auto"))
            orient(270)   # 공기계를 돌려 세움 → 자동이면 따라 돈다
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["view"]["effective"] == 270))
            s, j, _ = self.req("PUT", "/api/view", {"rotation": 180}, js)
            self.assertEqual(j["effective"], 180)                 # 수동이면 자세와 상관없이 고른 값
            orient(None)  # 공기계를 눕힘: 자세를 모름
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["view"]["upright"] is None))
            s, j, _ = self.req("PUT", "/api/view", {"rotation": "auto"}, js)
            # 자동인데 자세를 모르면 직전에 돌렸던 각도(수동 180°)를 유지한다
            self.assertEqual(j, {"rotation": "auto", "effective": 180, "upright": None, "held": True})
        finally:
            orient(0)
            self.req("PUT", "/api/view", {"rotation": "auto"}, js)

    def test_audit_trail(self):
        """감사 로그: 로그인 실패·성공, 로그인 없는 접근, 설정 변경, 허브 거부가 남고 비밀값은 없다."""
        h = {"Content-Type": "application/json"}
        self.app.audit._once.clear()   # 다른 시험이 같은 출발지로 먼저 남겼어도 이 시험에서 다시 남게
        self.req("POST", "/api/login", {"password": "wrong-pw-xyz"}, h)
        ck = self.login()
        self.req("GET", "/api/state", headers={"Cookie": "homecam_session=1.2.3"})   # 위조 쿠키
        self.req("GET", "/api/timeline?from=0&to=1")                                  # 쿠키 없음
        self.req("PUT", "/api/config", {"pre_buffer_s": 6}, {**ck, **h})
        self.req("PUT", "/api/config", {"pre_buffer_s": 5}, {**ck, **h})
        self.app.cfg.hub_allow = ["192.0.2.1"]
        try:
            self.req("GET", "/hub/status")
        finally:
            self.app.cfg.hub_allow = ["127.0.0.1"]
        self.assertEqual(self.req("GET", "/api/audit")[0], 401)
        s, j, _ = self.req("GET", "/api/audit?limit=200&verify=1", headers=ck)
        self.assertEqual(s, 200)
        evs = [x["ev"] for x in j["items"]]
        for ev in ("login_fail", "login_ok", "config_change", "hub_denied"):
            self.assertIn(ev, evs)
        self.assertTrue({"session_bad", "no_session"} & set(evs))
        cfg = next(x for x in j["items"] if x["ev"] == "config_change")
        self.assertEqual((cfg["keys"], cfg["result"], cfg["ip"]), (["pre_buffer_s"], 200, "127.0.0.1"))
        raw = json.dumps(j)
        cookie = ck["Cookie"].split("=", 1)[1]
        for secret in ("wrong-pw-xyz", "pw-for-test", cookie, cookie.split(".")[1], HUB_TOKEN, CAM_TOKEN):
            self.assertNotIn(secret, raw)
        self.assertTrue(j["chain"]["ok"])

    def test_lens_select(self):
        # 렌즈 목록은 공기계 것을 그대로, 선택은 설정(lens_id·zoom), 상태에 지금 렌즈와 lens_missing
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        port = int(self.cfg.camera_base_url.rsplit(":", 1)[1])

        def sim(path, body):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", path, body=json.dumps(body),
                      headers={"X-Cam-Token": CAM_TOKEN, "Content-Type": "application/json"})
            c.getresponse().read()
            c.close()

        self.assertEqual(self.req("GET", "/api/lenses")[0], 401)
        s, j, _ = self.req("GET", "/api/lenses", headers=ck)
        self.assertEqual(s, 200)
        self.assertEqual([l["id"] for l in j["lenses"]], [l["id"] for l in camsim.SIM_LENSES])
        self.assertEqual(sum(1 for l in j["lenses"] if l["default"]), 1)
        s, j, _ = self.req("PUT", "/api/config", {"lens_id": "nope"}, js)
        self.assertEqual((s, j.get("code")), (400, "lens_unknown"))
        s, j, _ = self.req("PUT", "/api/config", {"lens_id": "cam-2", "zoom": 3.0}, js)
        self.assertEqual((s, j.get("code")), (400, "out_of_range:zoom"))   # 초광각은 2배까지
        s, j, _ = self.req("PUT", "/api/config", {"lens_id": "cam-3", "zoom": 2.5}, js)
        self.assertEqual((s, j["lens_id"], j["zoom"]), (200, "cam-3", 2.5))
        s, j, _ = self.req("PUT", "/api/config", {"lens_id": "cam-2"}, js)
        self.assertEqual((s, j["lens_id"], j["zoom"]), (200, "cam-2", 1.0))   # 렌즈만 바꾸면 줌 1.0
        self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"].get("lens_id") == "cam-2"))
        saved = [dict(l) for l in camsim.SIM_LENSES]
        try:
            # 첫 시작 렌즈 시험 중에는 503을 그대로 넘긴다
            sim("/sim/lenses-ready", {"ready": False})
            s, j, _ = self.req("GET", "/api/lenses", headers=ck)
            self.assertEqual(s, 503)
            s, j, _ = self.req("PUT", "/api/config", {"lens_id": "cam-0"}, js)
            self.assertEqual((s, j.get("code")), (503, "lenses_not_ready"))
            sim("/sim/lenses-ready", {"ready": True})
            # 공기계 흉내에서 그 렌즈를 쓸 수 없게 만든다
            sim("/sim/lens-remove", {"id": "cam-2"})
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"].get("lens_missing") is True))
        finally:
            camsim.LENSES_READY = True
            camsim.SIM_LENSES[:] = saved
            self.req("PUT", "/api/config", {"lens_id": "", "zoom": 1.0}, js)

    def test_web_diag_logged(self):
        # 첫 화면 진단: 로그인한 화면만, INFO 한 줄(제어 문자 없음), 크기 제한
        self.assertEqual(self.req("POST", "/api/diag", {"x": 1}, {"Content-Type": "application/json"})[0], 401)
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        with self.assertLogs("homecam.server", "INFO") as cm:
            s, _, _ = self.req("POST", "/api/diag", {"ua": "시험\n브라우저", "timing": {"playing": 1.2}}, js)
        self.assertEqual(s, 200)
        line = [m for m in cm.output if "웹 진단" in m][0]
        self.assertNotIn("\n", line)
        self.assertIn('"playing":1.2', line)
        s, _, _ = self.req("POST", "/api/diag", {"x": "a" * 20000}, js)
        self.assertEqual(s, 413)

    def test_login_wrong_password(self):
        s, _, _ = self.req("POST", "/api/login", {"password": "nope"}, {"Content-Type": "application/json"})
        self.assertEqual(s, 401)

    def test_timeline_and_config(self):
        ck = self.login()
        now = int(time.time() * 1000)
        s, j, _ = self.req("GET", f"/api/timeline?from={now - 6 * 3600_000}&to={now}", headers=ck)
        self.assertEqual(s, 200)
        self.assertGreater(len(j["segments"]), 30)
        if j["events"]:
            e = j["events"][0]
            self.assertEqual(e["hq_id"], e["id"])
            self.assertTrue(e["event_id"].startswith("ev_"))
            self.assertTrue(e["kinds"])
        s, cfg, _ = self.req("GET", "/api/config", headers=ck)
        self.assertEqual(s, 200)
        s, j, _ = self.req("PUT", "/api/config", {"pre_buffer_s": 9}, {**ck, "Content-Type": "application/json"})
        self.assertEqual((s, j["pre_buffer_s"]), (200, 9))
        s, j, _ = self.req("PUT", "/api/config", {"fps": 99}, {**ck, "Content-Type": "application/json"})
        self.assertEqual((s, j.get("code")), (400, "out_of_range:fps"))   # 공기계 오류 코드를 웹에 넘김
        s, _, _ = self.req("PUT", "/api/config", {"version": -1}, {**ck, "Content-Type": "application/json"})
        self.assertEqual(s, 409)
        s, _, _ = self.req("PUT", "/api/config", {}, {**ck, "Content-Type": "application/json",
                                                      "Origin": "http://evil.example"})
        self.assertEqual(s, 403)
        self.assertEqual(self.req("GET", f"/api/timeline?from=0&to={now}", headers=ck)[0], 400)

    def test_call_offer_blocked_when_disabled(self):
        ck = self.login()
        self.app.state.set_call_enabled(False)
        s, _, _ = self.req("POST", "/api/call/offer", {"sdp": "v=0"}, {**ck, "Content-Type": "application/json"})
        self.assertEqual(s, 403)

    def test_call_offer_relay(self):
        """IFV-01: 로그인·출처·허용 확인 뒤 공기계 answer를 그대로 전달, 통화 중이면 409."""
        ck = self.login()
        jh = {**ck, "Content-Type": "application/json"}
        self.assertEqual(self.req("POST", "/api/call/offer", {"sdp": "v=0"}, {"Content-Type": "application/json"})[0], 401)
        self.app.state.set_call_enabled(True)
        try:
            self.assertTrue(wait_for(lambda: self.fake.call_enabled is True))   # 공기계 전달은 비동기
            self.assertEqual(self.req("POST", "/api/call/offer", {"sdp": "v=0"},
                                      {**jh, "Origin": "http://evil.example"})[0], 403)
            self.assertEqual(self.req("POST", "/api/call/offer", {"sdp": 1}, jh)[0], 400)
            s, j, _ = self.req("POST", "/api/call/offer", {"sdp": "v=0"}, jh)
            self.assertEqual(s, 200)
            self.assertTrue(j["sdp"].startswith("v=0"))
            self.assertEqual(self.req("POST", "/api/call/offer", {"sdp": "v=0"}, jh)[0], 409)
            self.assertEqual(self.req("POST", "/api/call/hangup", {}, jh)[0], 200)
            self.assertFalse(self.fake.call_active)
        finally:
            self.app.state.set_call_enabled(False)
            self.fake.call_active = False

    def test_media_id_checked(self):
        ck = self.login()
        self.assertEqual(self.req("GET", "/api/media/..%2Fetc", headers=ck)[0], 400)
        self.assertEqual(self.req("GET", "/api/media/nope-1", headers=ck)[0], 404)

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_media_range(self):
        ck = self.login()
        seg = self.fake.lq_list(0, int(time.time() * 1000))[-3]
        s, body, r = self.req("GET", f"/api/media/{seg['id']}", headers={**ck, "Range": "bytes=0-99"}, timeout=120)
        self.assertEqual(s, 206)
        self.assertEqual(len(body), 100)
        self.assertTrue(r.getheader("Content-Range").startswith("bytes 0-99/"))

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_live_relay_two_viewers(self):
        ck = self.login()
        got = {}

        def watch(name):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            c.request("GET", "/api/live?q=lq", headers=ck)
            r = c.getresponse()
            got[name] = (r.status, r.getheader("X-Homecam-Mime"), r.read(200_000))
            c.close()
        ts = [threading.Thread(target=watch, args=(n,)) for n in ("a", "b")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        for name in ("a", "b"):
            status, mime, data = got[name]
            self.assertEqual(status, 200)
            self.assertIn("avc1.", mime)
            self.assertIn("mp4a.40.2", mime)
            self.assertEqual(data[4:8], b"ftyp")   # init 세그먼트부터 시작
            self.assertIn(b"moof", data)

    def test_static(self):
        s, body, r = self.req("GET", "/")
        self.assertEqual(s, 200)
        self.assertIn(b"<title>", body)
        self.assertIn("default-src 'self'", r.getheader("Content-Security-Policy"))


if __name__ == "__main__":
    unittest.main()
