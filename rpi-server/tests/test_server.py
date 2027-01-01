"""서버 경로 시험. 실제 HTTP 서버와 공기계 시뮬레이터를 이 프로세스 안에서 띄운다."""

import contextlib
import hashlib
import hmac
import http.client
import json
import logging
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam import breath as breath_mod
from homecam.auth import hash_password
from homecam.config import CameraConfig, Config
from homecam.server import App, make_server

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sim"))
import camsim  # noqa: E402


@contextlib.contextmanager
def all_logs(name="homecam"):
    """DEBUG 까지 모든 로그 줄(한 줄도 없어도 됨). 값이 새지 않는지 볼 때 쓴다.
    assertLogs(…, "WARNING")로 보면 INFO·DEBUG 로 새는 것을 놓친다"""
    lg, out = logging.getLogger(name), []

    class Grab(logging.Handler):
        def emit(self, rec):
            out.append(f"{rec.levelname}:{rec.name}:{rec.getMessage()}")
            if rec.exc_info:
                out.append(logging.Formatter().formatException(rec.exc_info))
    h, old = Grab(logging.DEBUG), lg.level
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    try:
        yield out
    finally:
        lg.removeHandler(h)
        lg.setLevel(old)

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


_NONE = "(없음)"


def wait_state(tc, get, want, timeout=5.0):
    """get() 이 돌려주는 상태(dict)가 want 의 키·값과 모두 같아질 때까지 기다린 뒤, 그 한 번 읽은 상태를 돌려준다.
    공기계 상태는 이벤트 스트림으로 차례대로 오므로, 다른 필드만 기다리면 앞서 나간 상태(설정 변경 때 보낸 것)를
    읽을 수 있다. 비교할 값 자체를 기다리고, 값들은 같은 한 번의 읽기에서 꺼낸다. 끝내 안 오면 마지막 값으로 실패한다"""
    last = {}

    def ok():
        last.clear()
        last.update(get())
        return all(last.get(k, _NONE) == v for k, v in want.items())

    wait_for(ok, timeout)
    tc.assertEqual({k: last.get(k, _NONE) for k in want}, want)
    return dict(last)


ADMIN_PW = "admin-pw-for-test-12"
PW_HASH = hash_password("pw-for-test")
ADMIN_HASH = hash_password(ADMIN_PW)

class ServerTest(unittest.TestCase):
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
        cls.port = start(make_server(cls.app))
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"

    def req(self, method, path, body=None, headers=None, timeout=10):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        headers = dict(headers or {})
        if method in ("POST", "PUT", "DELETE") and path.startswith("/api/") and "Origin" not in headers:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"   # 브라우저처럼 같은 출처(SECR-12)
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw), r
        except ValueError:
            return r.status, raw, r

    def login_guest(self):
        s, _, r = self.req("POST", "/api/login", {"password": "pw-for-test"}, {"Content-Type": "application/json"})
        self.assertEqual(s, 200)
        return {"Cookie": r.getheader("Set-Cookie").split(";")[0]}

    def login(self):
        """로그인한 뒤 관리자로 올린 쿠키(손님 모드 이전 시험은 모두 관리자 기능을 쓴다)."""
        ck = self.login_guest()
        s, _, r = self.req("POST", "/api/elevate", {"password": ADMIN_PW}, {**ck, "Content-Type": "application/json"})
        self.assertEqual(s, 200)
        return {"Cookie": r.getheader("Set-Cookie").split(";")[0]}

    def hub(self):
        return self.req("GET", "/hub/status")[1]

    # ---- IFH ----
    def test_hub_status_shape(self):
        s, j, _ = self.req("GET", "/hub/status")
        self.assertEqual(s, 200)
        self.assertEqual(set(j), {"ok", "motion", "motion_seq", "sound", "sound_seq", "call_enabled", "call_allow_remaining_s", "camera_ok",
                                  "rtsp", "nonce", "tag", "wait_s"})
        self.assertEqual(j["wait_s"], 0)                          # 기다리기 지원(옛 서버에는 없음). 안 기다렸으면 0
        self.assertRegex(j["tag"], r"^[0-9a-f]{16}$")
        self.assertTrue(j["camera_ok"])
        # RTSP(ST-04): 꺼져 있으면 enabled false·port null, 카메라 목록은 늘 있다(드라이버가 카메라 기기를 맞춤)
        self.assertEqual((j["rtsp"]["enabled"], j["rtsp"]["port"]), (False, 0))
        self.assertEqual([(c["id"], c["ok"]) for c in j["rtsp"]["cams"]], [("cam1", False)])
        # 경로는 넣지 않는다(드라이버가 id 로 만듦). battery·plugged: 공기계 배터리(RTSP 를 꺼도 감)
        # online: 공기계 이벤트 연결(RTSP 를 꺼도 감, ok 와 달리 연결 그대로)
        self.assertEqual(set(j["rtsp"]["cams"][0]), {"id", "name", "ok", "online", "battery", "plugged"})
        self.assertIs(j["rtsp"]["cams"][0]["online"], True)

    def test_breath_hires(self):
        """분석 출력 키우기(breath_hires)·analysis_size·motion_noise: 관리자 상태에만. 손님·허브에 없다.
        로그: 상태·까닭·크기가 바뀔 때만 한 줄, 평상시 수준은 바뀔 때와 그 뒤 약 1분에 한 번. 호흡 값은 적지 않는다"""
        ck = self.login()
        self.assertTrue(wait_for(lambda: isinstance(self.req("GET", "/api/state", headers=ck)[1]["camera"].get("breath_hires"), dict), 12))
        c = self.req("GET", "/api/state", headers=ck)[1]["camera"]
        self.assertEqual((c["breath_hires"]["state"], c["analysis_size"], c["motion_noise"]["source"]), ("off", [640, 480], "camera"))
        g = json.dumps(self.req("GET", "/api/state", headers=self.login_guest())[1])
        h = json.dumps(self.hub())
        for k in ("breath_hires", "analysis_size", "motion_noise", "cell_diff_avg", "scaled_frames"):
            self.assertNotIn(k, g); self.assertNotIn(k, h)
        ev = self.app.events
        old = (ev._hires_logged, ev._noise_next)
        self.addCleanup(lambda: (setattr(ev, "_hires_logged", old[0]), setattr(ev, "_noise_next", old[1])))
        ev._hires_logged, ev._noise_next = None, 0.0
        hi = {"state": "off", "reason": None, "size": None, "scale": None, "remembered": [], "analysis_fps": 30.0, "lq_fps": 30.0,
              "scaled_frames": 0, "scale_ms_avg": None, "scale_ms_max": None, "breath_copy_kb": 300.0}
        act = {**hi, "state": "active", "size": [1440, 1080], "scale": 2.25, "scaled_frames": 103}
        nz = lambda x: {"source": "camera", "frames": 100, "cell_diff_avg": x, "cell_diff_p95": 1.9, "level_avg": 0.0}
        st = lambda h, a, x: {"breath_hires": h, "analysis_size": a, "motion_noise": nz(x), "breath_state": "MEASURING",
                              "breath_diag": {"last_eval": {"group_amp_px": 0.12}}}
        with self.assertLogs("homecam.camclient", level="INFO") as logs:
            ev._log_hires(st(hi, [640, 480], 0.61), now=1000)          # 처음: 상태 + 평상시
            ev._log_hires(st({**hi, "analysis_fps": 29.0}, [640, 480], 0.62), now=1010)   # fps 만 다름: 없음
            ev._log_hires(st(hi, [640, 480], 0.63), now=1059)          # 1분 전: 없음
            ev._log_hires(st(hi, [640, 480], 0.64), now=1061)          # 1분 지남: 평상시만
            ev._log_hires(st(None, None, 0.65), now=1062)              # 카메라 꺼짐(null): 상태 줄 없음
            ev._log_hires(st(act, [1440, 1080], 0.66), now=1070)       # 켬: 상태 + 평상시(1분 안 됐어도)
            ev._log_hires(st({**act, "state": "fallback", "reason": "too_slow", "size": None}, [640, 480], 0.67), now=1080)
            ev._log_hires({"breath_hires": {"state": ["x"], "reason": {"a": 1}, "size": "big"}, "analysis_size": 10**30,
                           "motion_noise": {"source": "<x>", "frames": True, "cell_diff_avg": "1"}}, now=1090)   # 이상한 값
            ev._log_hires({}, now=2000)                                # 옛 앱: 아무것도 없음
        hires = [r for r in logs.output if "호흡 분석 크게" in r]
        noise = [r for r in logs.output if "움직임 감지 평상시" in r]
        self.assertEqual(len(hires), 4, hires)
        self.assertIn("상태 off · 분석 640x480", hires[0])
        self.assertIn("상태 active · 크기 1440x1080 · 분석 1440x1080", hires[1])
        self.assertIn("상태 fallback · 까닭 too_slow · 분석 640x480", hires[2])
        self.assertIn("상태 ? · 까닭 ? · 크기 ? · 분석 ?", hires[3])
        self.assertEqual([r.split("평균 ")[1].split(" ")[0] for r in noise], ["0.61", "0.64", "0.66", "0.67", "?"], noise)
        for r in logs.output:
            self.assertNotIn("MEASURING", r); self.assertNotIn("group_amp", r); self.assertNotIn("0.12", r); self.assertNotIn("<", r)

    def test_camera_caps(self):
        """카메라 능력(camera_caps): 관리자 상태에만. 손님·허브에 없다. 로그는 처음·바뀔 때만 한 줄(query_ms·null 로 되풀이하지 않음)"""
        ck = self.login()
        self.assertTrue(wait_for(lambda: isinstance(self.req("GET", "/api/state", headers=ck)[1]["camera"].get("camera_caps"), dict), 12))
        a = self.req("GET", "/api/state", headers=ck)[1]["camera"]["camera_caps"]
        self.assertEqual((a["hardware_level"], a["max_proc_streams"], len(a["yuv_4_3"])), ("level_3", 3, 2))
        g = self.req("GET", "/api/state", headers=self.login_guest())[1]
        self.assertNotIn("camera_caps", json.dumps(g))
        self.assertNotIn("camera_caps", json.dumps(self.hub()))
        ev = self.app.events
        old = ev._caps_logged
        self.addCleanup(lambda: setattr(ev, "_caps_logged", old))
        ev._caps_logged = None
        caps = dict(a)
        with self.assertLogs("homecam.camclient", level="DEBUG") as logs:   # 값이 새지 않는지 DEBUG 까지 본다
            for q in (11, 22, 33):
                ev._log_caps({"camera_caps": {**caps, "query_ms": q}})          # 조회 시간만 다름: 한 줄
            ev._log_caps({"camera_caps": None})                                 # 카메라 꺼짐: 적지 않음
            ev._log_caps({})                                                    # 옛 앱: 적지 않음
            ev._log_caps({"camera_caps": {**caps, "query_ms": 44}})             # 다시 켜도 같은 능력: 적지 않음
            ev._log_caps({"camera_caps": {**caps, "max_proc_streams": 2}})       # 바뀜: 한 줄
            ev._log_caps({"camera_caps": {**caps, "yuv_4_3": [{"size": [9, 9]}] * 100000}})   # 아주 큰 목록
        lines = [r for r in logs.output if "카메라 능력" in r]
        self.assertEqual(len(lines), 3, lines)
        self.assertIn("처리 스트림 3", lines[0]); self.assertIn("처리 스트림 2", lines[1])
        self.assertTrue(lines[2].endswith("외 99990개"))
        self.assertLess(max(map(len, lines)), 800)
        self.assertFalse([r for r in logs.output if "query_ms" in r or "breath" in r])

    def test_battery(self):
        """공기계 배터리: 허브 rtsp.cams[]·관리자 cams[] 에만. 손님에게 없음. 잔량은 긴 조회 tag 를 바꾸지 않는다"""
        cam = self.app.state.camera
        info0 = dict(cam.info)
        def back():   # 같은 서버를 쓰는 다른 시험에 남기지 않는다
            cam.info = info0
            cam.seen()
        self.addCleanup(back)
        def put(**kv):
            cam.update({**cam.info, **kv})
        put(battery_pct=82, plugged=False)
        hub0 = self.hub()
        c = hub0["rtsp"]["cams"][0]
        self.assertEqual((c["battery"], c["plugged"]), (82, False))
        self.assertFalse(hub0["rtsp"]["enabled"])                   # RTSP 꺼져 있어도 값이 간다
        ck = self.login()
        a = self.req("GET", "/api/state", headers=ck)[1]
        self.assertEqual([(x["battery"], x["plugged"]) for x in a["cams"]], [(82, False)])
        self.assertEqual(self.req("GET", "/api/cams", headers=ck)[1]["cams"][0]["battery"], 82)
        # 잔량·전원이 바뀌어도 tag 그대로(긴 조회를 깨지 않음). 값은 다음 응답에 실린다
        put(battery_pct=15, plugged=True)
        hub1 = self.hub()
        self.assertEqual(hub1["tag"], hub0["tag"])
        self.assertEqual((hub1["rtsp"]["cams"][0]["battery"], hub1["rtsp"]["cams"][0]["plugged"]), (15, True))
        # 앱이 모름(-1)·범위 밖: 둘 다 null
        for pct in (-1, 101):
            put(battery_pct=pct, plugged=True)
            c = self.hub()["rtsp"]["cams"][0]
            self.assertEqual((c["battery"], c["plugged"]), (None, None), pct)
        # 손님: 상태·목록 어디에도 배터리가 없다
        put(battery_pct=50, plugged=False)
        g = self.req("GET", "/api/state", headers=self.login_guest())[1]
        self.assertFalse([k for c in g["cams"] for k in c if k in ("battery", "plugged")])
        self.assertFalse([k for k in g["camera"] if "battery" in k or k == "plugged"])
        gc = self.req("GET", "/api/cams", headers=self.login_guest())[1]["cams"]
        self.assertFalse([k for c in gc for k in c if k in ("battery", "plugged")])
        # 끊김: 옛 값을 보내지 않는다
        cam.last_seen = cam.clock() - cam.offline_after_s - 1
        c = self.hub()["rtsp"]["cams"][0]
        self.assertEqual((c["battery"], c["plugged"], c["online"]), (None, None, False))
        self.assertEqual(self.req("GET", "/api/state", headers=ck)[1]["cams"][0]["battery"], None)

    @staticmethod
    def hub_sig(what, nonce, body: bytes) -> str:
        msg = f"homecam-hub-v1\n{what}\n{nonce}\n".encode() + body
        return hmac.new(HUB_TOKEN.encode(), msg, hashlib.sha256).hexdigest()

    def test_hub_signed_status_and_post(self):
        """IFH 서명(SECR-08): 상태 응답은 드라이버 nonce 에 묶여 서명되고, POST 는 RPi nonce 로 한 번만 받는다."""
        mine = "0123456789abcdef" * 2
        s, raw, r = self.req("GET", "/hub/status", headers={"X-Hub-Nonce": mine})
        # req 가 JSON 으로 풀었으므로 본문 바이트를 다시 받는다
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/hub/status", headers={"X-Hub-Nonce": mine})
        r = c.getresponse()
        body = r.read()
        c.close()
        self.assertEqual(r.getheader("X-Hub-Sig"), self.hub_sig("GET /hub/status", mine, body))
        self.assertNotEqual(r.getheader("X-Hub-Sig"), self.hub_sig("GET /hub/status", "f" * 32, body))   # 다른 nonce 면 다름
        self.assertIsNone(self.req("GET", "/hub/status")[2].getheader("X-Hub-Sig"))   # nonce 없으면 서명 없음
        rn = json.loads(body)["nonce"]

        def post(nonce, payload: bytes, sig=None, extra=None):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            h = {"Content-Type": "application/json", "X-Hub-Nonce": nonce,
                 "X-Hub-Sig": sig or self.hub_sig("POST /hub/call-enable", nonce, payload), **(extra or {})}
            c.request("POST", "/hub/call-enable", body=payload, headers=h)
            r = c.getresponse()
            data = r.read()
            c.close()
            return r, data

        payload = b'{"enabled":false}'
        r, data = post(rn, payload)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("X-Hub-Sig"), self.hub_sig("POST /hub/call-enable", rn, data))
        self.assertEqual(post(rn, payload)[0].status, 401)                       # 같은 nonce 다시: 재전송 거절
        self.assertEqual(post("a" * 32, payload)[0].status, 401)                 # RPi 가 내지 않은 nonce
        rn2 = self.req("GET", "/hub/status")[1]["nonce"]
        self.assertEqual(post(rn2, payload, sig="0" * 64)[0].status, 401)        # 서명 틀림
        self.assertEqual(post(rn2, b'{"enabled":true}', sig=self.hub_sig("POST /hub/call-enable", rn2, payload))[0].status, 401)
        # 예전 방식(토큰 평문)은 require_sig 를 켜면 거절
        self.app.cfg.hub_require_sig = True
        try:
            s, _, _ = self.req("POST", "/hub/call-enable", {"enabled": False},
                               {"Content-Type": "application/json", "X-Hub-Token": HUB_TOKEN})
            self.assertEqual(s, 401)
        finally:
            self.app.cfg.hub_require_sig = False

    def test_hub_nonce_expiry_and_limit(self):
        from homecam.server import HubNonces
        t = [0.0]
        n = HubNonces(clock=lambda: t[0])
        a = n.issue()
        t[0] = 121
        self.assertFalse(n.use(a))                      # 120초 지남
        first = n.issue()
        for _ in range(16):
            n.issue()
        self.assertFalse(n.use(first))                  # 최근 16개만 기억

    def test_hub_ip_allowlist(self):
        ck = self.login()
        self.app.cfg.hub_allow = ["192.0.2.1"]
        try:
            self.assertEqual(self.req("GET", "/hub/status")[0], 403)
            # 웹 상태에 거절된 주소가 보인다(로그인한 화면만)
            r = self.req("GET", "/api/state", headers=ck)[1]["hub_reject"]
            self.assertEqual((r["why"], r["ip"], r["count"]), ("ip_not_allowed", "127.0.0.1", 1))
            self.assertEqual(self.req("GET", "/hub/status")[0], 403)
            self.assertEqual(self.req("GET", "/api/state", headers=ck)[1]["hub_reject"]["count"], 2)
            self.assertEqual(self.req("GET", "/api/state")[0], 401)
        finally:
            self.app.cfg.hub_allow = ["127.0.0.1"]
        # 허용 목록을 고쳐 조회가 통하면 경고가 사라진다
        self.assertEqual(self.req("GET", "/hub/status")[0], 200)
        self.assertIsNone(self.req("GET", "/api/state", headers=ck)[1]["hub_reject"])

    def test_hub_reject_token_and_expiry(self):
        from homecam.server import HubRejects
        t = [1000.0]
        r = HubRejects(clock=lambda: t[0])
        r.add("192.0.2.5", "token_bad")
        t[0] += 30
        r.add("192.0.2.5", "token_bad")
        self.assertEqual({k: r.info()[k] for k in ("why", "count", "since_s", "last_s")},
                         {"why": "token_bad", "count": 2, "since_s": 30, "last_s": 0})
        r.ok("192.0.2.5", "ip_not_allowed")          # 다른 이유: 그대로
        self.assertIsNotNone(r.info())
        t[0] += 601
        self.assertIsNone(r.info())                  # 10분 동안 거절이 없으면 감춘다
        r.add("192.0.2.5", "sig_bad")
        r.ok("192.0.2.5")                            # 서명 요청이 통하면 지운다
        self.assertIsNone(r.info())
        # 예전 방식(토큰 평문)을 require_sig 로 거절하면 unsigned
        ck = self.login()
        self.app.cfg.hub_require_sig = True
        try:
            s, _, _ = self.req("POST", "/hub/call-enable", {"enabled": False},
                               {"Content-Type": "application/json", "X-Hub-Token": HUB_TOKEN})
            self.assertEqual(s, 401)
            self.assertEqual(self.req("GET", "/api/state", headers=ck)[1]["hub_reject"]["why"], "unsigned")
        finally:
            self.app.cfg.hub_require_sig = False
        s, _, _ = self.req("POST", "/hub/call-enable", {"enabled": False},
                           {"Content-Type": "application/json", "X-Hub-Token": "wrong"})
        self.assertEqual(self.req("GET", "/api/state", headers=ck)[1]["hub_reject"]["why"], "token_bad")
        s, _, _ = self.req("POST", "/hub/call-enable", {"enabled": False},
                           {"Content-Type": "application/json", "X-Hub-Token": HUB_TOKEN})
        self.assertEqual(s, 200)
        self.assertIsNone(self.req("GET", "/api/state", headers=ck)[1]["hub_reject"])

    def test_hub_allow_check(self):
        """시작할 때 설정 점검: hub.allow 에 RPi 자신의 주소가 있거나 비어 있으면 WARN."""
        old = self.app.cfg.hub_allow
        try:
            for allow, want in ((["127.0.0.1"], (True, False)), ([], (False, True)), (["192.0.2.1"], (False, False))):
                self.app.cfg.hub_allow = allow
                with all_logs() as out:
                    self.assertEqual(self.app.hub_allow_check(), want)
                self.assertEqual(any(x.startswith("WARNING:") for x in out), any(want), out)
                self.assertFalse([x for x in out if "127.0.0.1" in x or "192.0.2.1" in x])   # 일반 로그에는 주소를 쓰지 않는다(INFO·DEBUG 도)
        finally:
            self.app.cfg.hub_allow = old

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
    def test_camera_access_merged_into_audit(self):
        """공기계 쪽 접속 기록(event: access)을 감사 로그에 합친다. 형식이 틀리면 버리고, 쿼리는 지운다."""
        ev = self.app.events
        self.app.audit._once.clear()
        for _ in range(3):   # 같은 실패는 1분에 한 번만
            ev.handle("access", json.dumps({"ts_ms": 1, "ip": "192.0.2.77", "method": "GET",
                                            "path": "/recordings?token=zzz", "status": 403, "result": "ip_not_allowed"}))
        ev.handle("access", json.dumps({"ip": "not an ip", "method": "GET", "path": "/x", "status": 200, "result": "ok"}))
        ev.handle("access", json.dumps({"ip": "192.0.2.78", "method": "GET", "path": "/x", "status": "200", "result": "ok"}))
        ev.handle("access", json.dumps({"ip": "192.0.2.79", "method": "GET", "path": "/x", "status": 401}))   # result 없음
        for _ in range(5):   # RPi 자신의 정상 요청: IP마다 하루 한 번
            ev.handle("access", json.dumps({"ip": "192.0.2.10", "method": "GET", "path": "/status", "status": 200,
                                            "result": "ok"}))
        recent = self.app.audit.recent(100)
        items = [x for x in recent if x["ev"] == "cam_access"]
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual((it["ip"], it["port"], it["path"], it["status"], it["result"]),
                         ("192.0.2.77", "cam", "/recordings", 403, "ip_not_allowed"))
        self.assertNotIn("zzz", json.dumps(it))
        self.assertEqual([x["ip"] for x in recent if x["ev"] == "cam_access_ok" and x["ip"].startswith("192.0.2.")],
                         ["192.0.2.10"])

    def test_camera_rejects_rpi(self):
        """공기계가 RPi 를 거절하면(403 ip_not_allowed, 429) 웹 상태와 감사 로그에 보이고, 풀리면 지워진다."""
        ck = self.login()
        port = int(self.cfg.camera_base_url.rsplit(":", 1)[1])

        def sim(body):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", "/sim/reject", body=json.dumps(body),
                      headers={"X-Cam-Token": CAM_TOKEN, "Content-Type": "application/json"})
            c.getresponse().read()
            c.close()

        self.app.audit._once.clear()
        try:
            sim({"status": 403, "error": "ip_not_allowed"})
            s, j, _ = self.req("GET", "/api/config", headers=ck)
            self.assertEqual((s, j.get("code")), (403, "ip_not_allowed"))   # 본문을 먼저 읽어도 코드가 그대로 간다
            st = self.req("GET", "/api/state", headers=ck)[1]
            self.assertEqual((st["cam_reject"]["status"], st["cam_reject"]["code"]), (403, "ip_not_allowed"))
            evs = [x for x in self.app.audit.recent(50) if x["ev"] == "cam_auth_rejected"]
            self.assertEqual(evs[0]["code"], "ip_not_allowed")
            self.assertTrue(wait_for(lambda: any(x["ev"] == "cam_access" and x.get("result") == "ip_not_allowed"
                                                 for x in self.app.audit.recent(50))))
        finally:
            sim({"status": None})
        self.assertEqual(self.req("GET", "/api/config", headers=ck)[0], 200)
        self.assertIsNone(self.req("GET", "/api/state", headers=ck)[1]["cam_reject"])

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
        self.assertEqual(cam["start_reason"], "manual")   # 앱 시작 이유(IFC-05)
        # 연결 기록에 앱 시작 이유를 남긴다(상태를 읽은 뒤에 쓰므로 값이 있다)
        self.assertTrue(wait_for(lambda: any(x["ev"] == "cam_connected" for x in self.app.audit.recent(1000))))
        conn = [x for x in self.app.audit.recent(1000) if x["ev"] == "cam_connected"][0]
        self.assertEqual(conn.get("start_reason"), "manual")
        self.assertIsNone(cam["last_auto_start"])   # 자동 시작 요청 없음(IFC-05)
        self.assertIsNone(cam["last_crash"])

    def test_auto_start_and_crash_audit(self):
        """IFC-05 last_auto_start·last_crash: 읽는 법대로 결과를 정하고, 바뀌었을 때만 감사 로그에 한 번 남긴다."""
        from homecam.camclient import auto_start_result
        t = 1_733_300_000_000
        ok = {"trigger": "update", "received_ms": t, "launch": "ok", "notified": True,
              "activity_ms": t + 400, "service_ms": t + 600, "service_reason": "update"}
        blocked = {"trigger": "update", "received_ms": t + 1, "launch": "no_overlay", "notified": False,
                   "activity_ms": None, "service_ms": t + 45_001, "service_reason": "manual"}
        self.assertEqual(auto_start_result(ok), "ok")
        self.assertEqual(auto_start_result(blocked), "blocked_manual")
        self.assertEqual(auto_start_result({**ok, "service_ms": None, "service_reason": None}), "waiting")
        self.assertEqual(auto_start_result({**ok, "launch": "ok", "activity_ms": None}), "other")
        ev = self.app.events
        crash = {"ts_ms": t - 5000, "type": "IllegalStateException", "where": "CamService.startAll:210"}
        for _ in range(3):   # 같은 기록은 한 번만
            ev._audit_app_records({"last_auto_start": ok, "last_crash": crash})
        ev._audit_app_records({"last_auto_start": blocked, "last_crash": None})
        ev._audit_app_records({"last_auto_start": "bad", "last_crash": {"ts_ms": "x"}})   # 형식이 틀리면 버림
        recent = self.app.audit.recent(1000)
        autos = [x for x in recent if x["ev"] == "cam_auto_start" and x.get("received_ms") in (t, t + 1)]
        self.assertEqual(sorted((x["received_ms"], x["outcome"]) for x in autos),
                         [(t, "ok"), (t + 1, "blocked_manual")])
        b = next(x for x in autos if x["received_ms"] == t + 1)
        self.assertEqual((b["launch"], b["notified"], b.get("activity_s"), b["service_s"], b["service_reason"]),
                         ("no_overlay", False, None, 45.0, "manual"))
        crashes = [x for x in recent if x["ev"] == "cam_crash" and x.get("crash_ms") == t - 5000]
        self.assertEqual([(x["type"], x["where"]) for x in crashes], [("IllegalStateException", "CamService.startAll:210")])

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
            self.assertEqual(j, {"rotation": "auto", "effective": 180, "upright": None, "held": True,
                                 "flip_h": False, "flip_v": False})
        finally:
            orient(0)
            self.req("PUT", "/api/view", {"rotation": "auto"}, js)

    def test_view_flip(self):
        """좌우·상하 반전: 회전과 같이 /api/view 로 읽고 쓰고, 보낸 값만 바꾸고, 감사 로그에 남긴다."""
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        try:
            s, j, _ = self.req("GET", "/api/view", headers=ck)
            self.assertEqual((s, j["flip_h"], j["flip_v"]), (200, False, False))      # 기본 끔
            s, j, _ = self.req("PUT", "/api/view", {"rotation": 90}, js)
            s, j, _ = self.req("PUT", "/api/view", {"flip_h": True}, js)               # 반전만 보냄
            self.assertEqual((s, j["rotation"], j["flip_h"], j["flip_v"]), (200, 90, True, False))
            s, j, _ = self.req("PUT", "/api/view", {"rotation": 180}, js)              # 회전만 보내는 예전 웹
            self.assertEqual((s, j["rotation"], j["flip_h"]), (200, 180, True))       # 반전은 그대로
            s, j, _ = self.req("PUT", "/api/view", {"flip_v": True, "flip_h": False}, js)
            self.assertEqual((j["flip_h"], j["flip_v"]), (False, True))
            st = self.req("GET", "/api/state", headers=ck)[1]
            self.assertEqual((st["view"]["flip_h"], st["view"]["flip_v"]), (False, True))
            self.assertEqual((st["cams"][0]["rot"], st["cams"][0]["flip_h"], st["cams"][0]["flip_v"]), (180, False, True))
            for bad in ({}, {"flip_h": 1}, {"flip_v": "true"}, {"flip_h": None}, {"other": True},
                        {"rotation": 90, "flip_h": "x"}, b"[true]"):
                self.assertEqual(self.req("PUT", "/api/view", bad, js)[0], 400, bad)
            self.assertEqual(self.req("GET", "/api/view", headers=ck)[1]["rotation"], 180)   # 잘못된 요청은 아무것도 안 바꿈
            evs = [x for x in self.app.audit.recent(50) if x["ev"] == "view_change"]
            self.assertTrue(evs[0]["result"] in (400, "bad_body") and "rotation" not in evs[0])   # 거절도 남김(값은 적지 않음)
            ev = next(x for x in evs if x["result"] == 200)
            self.assertEqual((ev["rotation"], ev["flip_h"], ev["flip_v"]), (180, False, True))
            self.assertEqual((ev["cam"], ev["cam_name"]), ("cam1", self.app.primary.name))
        finally:
            self.req("PUT", "/api/view", {"rotation": "auto", "flip_h": False, "flip_v": False}, js)

    def test_night_mode(self):
        """야간 모드(IFC-07 night_*): 설정은 공기계에 그대로 넘기고, 상태 night_* 를 관리자에게 싣는다.
        야간이면 실제 프레임만 낮아지고 상태 fps 는 설정 값 그대로라 설정·실제 차이 알림이 뜨지 않는다."""
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        port = int(self.cfg.camera_base_url.rsplit(":", 1)[1])

        def lux(value, **kw):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", "/sim/lux", body=json.dumps({"lux": value, **kw}),
                      headers={"X-Cam-Token": CAM_TOKEN, "Content-Type": "application/json"})
            out = json.loads(c.getresponse().read())
            c.close()
            return out

        def cam():
            return self.req("GET", "/api/state", headers=ck)[1]["camera"]

        try:
            cfg = self.req("GET", "/api/config", headers=ck)[1]
            self.assertEqual([cfg[k] for k in ("night_mode", "night_on_lux", "night_off_lux", "night_hold_s")],
                             ["off", 5, 15, 30])
            wait_state(self, cam, {"night_reason": "off", "night_active": False, "night_fps_range": [cfg["fps"], cfg["fps"]]})
            for body, code in (({"night_mode": "dark"}, "bad_night_mode"), ({"night_mode": 1}, "not_string:night_mode"),
                               ({"night_hold_s": 3}, "out_of_range:night_hold_s"),
                               ({"night_hold_s": 30.5}, "not_integer:night_hold_s"),   # 앱 CamConfig 와 같은 코드
                               ({"night_hold_s": "30"}, "not_integer:night_hold_s"),
                               ({"night_on_lux": "5"}, "not_number:night_on_lux"),
                               ({"night_off_lux": 2500}, "out_of_range:night_off_lux"),
                               ({"night_on_lux": 20}, "night_lux_order"),
                               ({"night_on_lux": 10, "night_off_lux": 10}, "night_lux_order")):
                s, j, _ = self.req("PUT", "/api/config", body, js)
                self.assertEqual((s, j.get("code")), (400, code), body)
            s, j, _ = self.req("PUT", "/api/config", {"night_mode": "on", "night_hold_s": 60.0}, js)
            self.assertEqual((s, j["night_mode"], j["night_hold_s"]), (200, "on", 60))   # 60.0 은 정수로 받음
            c = wait_state(self, cam, {"night_reason": "manual", "night_active": True,
                                       "night_fps_range": [10, cfg["fps"]]})   # 가변 프레임
            self.assertLess(c["lq_fps"], cfg["fps"])                           # 실제 프레임은 낮아짐
            self.assertEqual(c["fps"], cfg["fps"])                             # 상태 fps 는 설정 값 그대로(알림 없음)
            self.assertEqual(set(c["enc_diag"]), {"lq", "hq"})                 # 인코더 진단(관리자)
            self.assertEqual(set(c["enc_diag"]["lq"]), {"kbps", "kbit_per_frame", "key_max_ms"})
            # 자동: 밝기가 켜는 밝기 이하로 이어지면 켠다(시험에서는 유지 시간을 건너뜀)
            self.req("PUT", "/api/config", {"night_mode": "auto", "night_on_lux": 2, "night_off_lux": 10}, js)
            self.assertEqual(lux(50.0, settle=True)["night_active"], False)
            self.assertEqual(lux(1.24, settle=True)["night_active"], True)
            # 센서 0.7: 조도 센서 참고값(화면 켜짐), 카메라 1.2: 카메라 추정값(소스와 상관없이)
            wait_state(self, cam, {"night_lux": 1.2, "night_active": True, "night_reason": "auto", "night_source": "camera",
                                   "night_sensor_lux": 0.7, "night_camera_lux": 1.2})
            self.assertEqual(lux(5.0, settle=True)["night_active"], True)    # 켜는·끄는 밝기 사이면 그대로(겹침 막기)
            self.assertEqual(lux(10.0, settle=True)["night_active"], False)
            # 조도 소스(0.3.27~): 설정은 그대로 넘기고, 잘못된 값은 공기계가 400
            self.assertEqual(cfg["night_source"], "camera")
            for body, code in (({"night_source": "light"}, "bad_night_source"), ({"night_source": 1}, "not_string:night_source")):
                s, j, _ = self.req("PUT", "/api/config", body, js)
                self.assertEqual((s, j.get("code")), (400, code), body)
            s, j, _ = self.req("PUT", "/api/config", {"night_source": "sensor"}, js)
            self.assertEqual((s, j["night_source"]), (200, "sensor"))
            self.assertEqual(lux(20.0, settle=True)["night_active"], False)    # 센서 12 lux ≥ 끄는 밝기 10
            wait_state(self, cam, {"night_source": "sensor", "night_lux": 12.0, "night_camera_lux": 20.0,
                                   "night_sensor_lux": 12.0})
            self.assertEqual(lux(3.0, settle=True)["night_active"], True)      # 센서 1.8 lux ≤ 켜는 밝기 2
            self.assertEqual(lux(50.0, screen=False, settle=True)["night_active"], True)   # 센서 값 없음: 지금 상태 유지
            wait_state(self, cam, {"night_lux": None, "night_camera_lux": 50.0, "night_sensor_lux": None,
                                   "night_active": True})
            self.req("PUT", "/api/config", {"night_source": "camera"}, js)
            self.assertEqual(lux(50.0, settle=True)["night_active"], False)
            # 공기계 화면이 꺼지면 센서 참고값만 없어지고, 카메라 밝기로 계속 판단한다
            self.assertEqual(lux(1.0, screen=False, settle=True)["night_active"], True)
            wait_state(self, cam, {"night_sensor_lux": None, "night_lux": 1.0, "night_reason": "auto", "night_source": "camera"})
            lux(None)                                                          # 카메라 밝기를 모름
            wait_state(self, cam, {"night_lux": None, "night_camera_lux": None})
            # 옛 앱(0.3.23~0.3.24): night_source 없음, 조도 센서로 판단, 센서 없으면 no_sensor
            lux(None, sensor=False, app="old")
            wait_state(self, cam, {"night_reason": "no_sensor", "night_source": _NONE, "night_lux": None})
            self.assertNotIn("night_source", self.req("GET", "/api/config", headers=ck)[1])   # 설정도 모름(웹은 칸을 숨김)
            # 0.3.26 앱: 카메라로만 판단, night_camera_lux 없음
            lux(4.0, app="v026")
            wait_state(self, cam, {"night_source": "camera", "night_lux": 4.0, "night_camera_lux": _NONE})
            chs = [x["changes"] for x in self.app.audit.recent(200) if x["ev"] == "config_change"]
            self.assertEqual(chs[0]["night_source"], ["sensor", "camera"])          # 조도 소스 바꾼 것도 기록
            self.assertEqual(next(c for c in chs if "night_mode" in c)["night_mode"], ["on", "auto"])
            guest = self.req("GET", "/api/state", headers=self.login_guest())[1]["camera"]
            self.assertFalse(any(k.startswith("night_") for k in guest))     # 손님에게는 싣지 않는다
            self.assertNotIn("enc_diag", guest)
        finally:
            lux(120.0)
            self.req("PUT", "/api/config", {"night_mode": "off", "night_on_lux": 5, "night_off_lux": 15,
                                            "night_hold_s": 30}, js)

    def test_noise_mode(self):
        """노이즈 제거(IFC-07 noise_mode): 설정은 공기계에 그대로 넘기고, 상태의 noise_mode·noise_modes 를 웹에 싣는다."""
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        try:
            self.assertEqual(self.req("GET", "/api/config", headers=ck)[1]["noise_mode"], "auto")
            camst = lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"]
            wait_state(self, camst, {"noise_mode": "auto", "noise_modes": ["auto", "off", "high"]})
            s, j, _ = self.req("PUT", "/api/config", {"noise_mode": "high"}, js)
            self.assertEqual((s, j["noise_mode"]), (200, "high"))
            wait_state(self, camst, {"noise_mode": "high",
                                     "capture_diag": {"noise_reduction": "high_quality", "exposure_ms": 33.3, "iso": 1600}})
            ch = [x for x in self.app.audit.recent(200) if x["ev"] == "config_change"][0]["changes"]
            self.assertEqual(ch["noise_mode"], ["auto", "high"])
            for body, code in (({"noise_mode": "max"}, "bad_noise_mode"), ({"noise_mode": 1}, "not_string:noise_mode")):
                s, j, _ = self.req("PUT", "/api/config", body, js)
                self.assertEqual((s, j.get("code")), (400, code))
            # 지원하지 않는 렌즈(전면)로 바꿔도 앱처럼 저장하고, 실제로는 auto 로 동작한다
            s, j, _ = self.req("PUT", "/api/config", {"lens_id": "cam-1", "noise_mode": "high"}, js)
            self.assertEqual((s, j["noise_mode"]), (200, "high"))
            nr = lambda: (lambda c: {**c, "noise_reduction": (c.get("capture_diag") or {}).get("noise_reduction")})(camst())
            wait_state(self, nr, {"noise_modes": ["auto", "off"], "noise_mode": "auto", "noise_reduction": "fast"})
            lenses = self.req("GET", "/api/lenses", headers=ck)[1]["lenses"]
            self.assertFalse(any("noise_modes" in l for l in lenses))              # 렌즈 목록에는 없다
        finally:
            self.req("PUT", "/api/config", {"lens_id": "", "zoom": 1.0, "noise_mode": "auto"}, js)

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
        self.assertEqual((cfg["keys"], cfg["result"], cfg["ip"], cfg["port"]), (["pre_buffer_s"], 200, "127.0.0.1", "web"))
        self.assertEqual(cfg["changes"], {"pre_buffer_s": [6, 5]})            # 바뀐 키의 전후 값
        self.assertEqual(next(x for x in j["items"] if x["ev"] == "hub_denied")["port"], "hub")
        self.assertIsInstance(j["items"][0]["ms"], int)
        self.assertEqual(j["tail"]["seq"], max(x["seq"] for x in j["items"]))
        # 내려받기: 파일이 없는 시험(메모리 모드)에서도 200, 비어 있음
        s, body, r = self.req("GET", "/api/audit/download", headers=ck)
        self.assertEqual((s, r.getheader("Content-Type").split(";")[0]), (200, "application/x-ndjson"))
        self.assertEqual(self.req("GET", "/api/audit/download?day=../x", headers=ck)[0], 400)
        self.assertEqual(self.req("GET", "/api/audit/download?day=2001-01-01", headers=ck)[0], 404)
        s, dj, _ = self.req("GET", "/api/audit/days", headers=ck)
        self.assertEqual((s, dj["days"]), (200, []))      # 메모리 모드: 파일 없음
        self.assertTrue(any(x["ev"] == "audit_download" for x in self.app.audit.recent(20)))
        raw = json.dumps(j)
        cookie = ck["Cookie"].split("=", 1)[1]
        for secret in ("wrong-pw-xyz", "pw-for-test", cookie, cookie.split(".")[1], HUB_TOKEN, CAM_TOKEN):
            self.assertNotIn(secret, raw)
        self.assertTrue(j["chain"]["ok"])

    def raw_req(self, method, path, headers):
        """도우미(req)가 Origin 을 붙이지 않게 직접 보낸다."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=b"{}", headers={"Content-Type": "application/json", **headers})
        r = c.getresponse()
        r.read()
        c.close()
        return r

    def test_write_needs_same_origin(self):
        """SECR-12: Origin 없는 쓰기 요청은 거절. Sec-Fetch-Site: same-origin 이면 받는다. 모든 응답에 nosniff."""
        ck = self.login()
        r = self.raw_req("POST", "/api/call/hangup", ck)
        self.assertEqual(r.status, 403)
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        r = self.raw_req("POST", "/api/call/hangup", {**ck, "Sec-Fetch-Site": "same-origin"})
        self.assertNotEqual(r.status, 403)
        r = self.raw_req("POST", "/api/call/hangup", {**ck, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.req("GET", "/hub/status")[2].getheader("X-Content-Type-Options"), "nosniff")

    def test_logout_others(self):
        """SECR-07: 다른 기기 모두 로그아웃. 누른 기기는 새 쿠키로 계속 쓴다."""
        a, b = self.login(), self.login()
        s, _, r = self.req("POST", "/api/logout-others", {}, {**a, "Content-Type": "application/json"})
        self.assertEqual(s, 200)
        c = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
        self.assertEqual(self.req("GET", "/api/state", headers=b)[0], 401)
        self.assertEqual(self.req("GET", "/api/state", headers=a)[0], 401)
        self.assertEqual(self.req("GET", "/api/state", headers=c)[0], 200)

    def test_slow_head_is_cut(self):
        """SECR-05: 요청 머리를 한 바이트씩 오래 보내는 연결은 마감 시각에 끊긴다."""
        import socket
        from homecam import server as srvmod
        old = srvmod.HEAD_DEADLINE_S
        srvmod.HEAD_DEADLINE_S = 1
        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall(b"GET /hub/status HTTP/1.1\r\n")
            t0 = time.time()
            closed = False
            while time.time() - t0 < 6:
                try:
                    s.sendall(b"X")
                    s.settimeout(0.3)
                    if s.recv(1024) == b"":
                        closed = True
                        break
                except socket.timeout:
                    continue
                except OSError:
                    closed = True
                    break
            s.close()
            self.assertTrue(closed)
            self.assertLess(time.time() - t0, 4)
        finally:
            srvmod.HEAD_DEADLINE_S = old

    def test_connection_cap_per_ip(self):
        """SECR-05: 한 곳에서 동시 연결이 상한을 넘으면 새 연결은 바로 닫는다. 다 닫으면 다시 받는다."""
        import socket
        from homecam import server as srvmod
        old = srvmod.MAX_CONNECTIONS_PER_IP
        srvmod.MAX_CONNECTIONS_PER_IP = 2
        held = []
        try:
            for _ in range(2):
                held.append(socket.create_connection(("127.0.0.1", self.port), timeout=5))
            time.sleep(0.3)
            extra = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            extra.sendall(b"GET /hub/status HTTP/1.1\r\nHost: x\r\n\r\n")
            try:
                got = extra.recv(1024)
            except OSError:
                got = b""
            extra.close()
            self.assertEqual(got, b"")
        finally:
            for h in held:
                h.close()
            srvmod.MAX_CONNECTIONS_PER_IP = old
        self.assertTrue(wait_for(lambda: self.req("GET", "/hub/status")[0] == 200))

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

    def test_focus_point(self):
        """초점(WEB-11, CAP-08): 설정을 공기계에 그대로 넘기고, 오류 코드를 넘기고, 변경을 감사 로그에 남긴다."""
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        try:
            s, j, _ = self.req("PUT", "/api/config", {"focus_mode": "point", "focus_x": 0.25, "focus_y": 0.75}, js)
            self.assertEqual((s, j["focus_mode"], j["focus_x"], j["focus_y"]), (200, "point", 0.25, 0.75))
            cam = wait_state(self, lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"],
                             {"focus_mode": "point", "focus_x": 0.25, "focus_y": 0.75, "focus_modes": ["auto", "point", "far"]})
            self.assertIn(cam["focus_state"], ("focused", "locked"))
            self.assertEqual((cam["focus_af"], cam["focus_diag"]["af_mode"]), ("once", "auto"))   # 진단(0.3.6)
            self.assertIsInstance(cam["focus_diag"]["af_trigger_ms"], int)
            ch = [x for x in self.app.audit.recent(200) if x["ev"] == "config_change"][0]["changes"]
            self.assertEqual((ch["focus_mode"], ch["focus_x"], ch["focus_y"]), (["auto", "point"], [0.5, 0.25], [0.5, 0.75]))
            for body, code in (({"focus_mode": "macro"}, "bad_focus_mode"), ({"focus_x": 1.5}, "out_of_range:focus_x"),
                               ({"focus_af": "fast"}, "bad_focus_af"),
                               ({"lens_id": "cam-2", "focus_mode": "point"}, "focus_unsupported")):
                s, j, _ = self.req("PUT", "/api/config", body, js)
                self.assertEqual((s, j.get("code")), (400, code))
            # 렌즈만 바꿔 새 렌즈가 지원하지 않으면 auto, 좌표는 그대로
            s, j, _ = self.req("PUT", "/api/config", {"lens_id": "cam-2"}, js)
            self.assertEqual((s, j["focus_mode"], j["focus_x"]), (200, "auto", 0.25))
        finally:
            self.req("PUT", "/api/config", {"lens_id": "", "zoom": 1.0, "focus_mode": "auto", "focus_x": 0.5, "focus_y": 0.5}, js)

    def test_web_build_in_state(self):
        """배포 뒤 열려 있던 화면이 다시 읽도록 웹 파일 지문을 상태에 싣는다(바뀌지 않으면 같은 값)."""
        ck = self.login()
        a = self.req("GET", "/api/state", headers=ck)[1]["web_build"]
        b = self.req("GET", "/api/state", headers=ck)[1]["web_build"]
        self.assertEqual(a, b)
        self.assertRegex(a, r"^[0-9a-f]{12}$")

    def test_record_audio(self):
        """소리 녹음(CAP-09): 설정을 공기계에 그대로 넘기고, 상태에 보이고, 누가 바꿨는지 감사 로그에 남긴다."""
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        try:
            # 공기계(camsim) 중계가 PC 부하로 잠깐 502 를 낼 수 있어(12번에 1번 KeyError) 200 이 올 때까지 기다린다
            got = {}
            self.assertTrue(wait_for(lambda: got.update(r=self.req("GET", "/api/config", headers=ck)) or got["r"][0] == 200),
                            got.get("r", [None])[0])
            self.assertIs(got["r"][1]["record_audio"], True)   # 기본 켬
            s, j, _ = self.req("PUT", "/api/config", {"record_audio": False}, js)
            if s == 502:
                s, j, _ = self.req("PUT", "/api/config", {"record_audio": False}, js)
            self.assertEqual((s, j.get("record_audio")), (200, False), j)
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"].get("record_audio") is False))
            ch = [x for x in self.app.audit.recent(200) if x["ev"] == "config_change"][0]["changes"]
            self.assertEqual(ch["record_audio"], [True, False])
            # 타임라인에 꺼짐 구간(지금도 꺼짐 = end_ms null)
            now = int(time.time() * 1000)
            s, j, _ = self.req("GET", f"/api/timeline?from={now - 60000}&to={now + 1000}", headers=ck)
            self.assertEqual(s, 200)
            self.assertEqual(j["audio_off"][-1]["end_ms"], None)
            self.assertLessEqual(now - j["audio_off"][-1]["start_ms"], 10000)
            s, j, _ = self.req("PUT", "/api/config", {"record_audio": "no"}, js)
            self.assertEqual((s, j.get("code")), (400, "not_boolean:record_audio"))
        finally:
            self.req("PUT", "/api/config", {"record_audio": True}, js)

    def test_record_audio_without_status_push(self):
        """앱 0.3.9 처럼 바꿔도 status 를 바로 보내지 않아도, RPi가 저장 직후 상태를 읽어 바로 반영한다."""
        ck = self.login()
        js = {**ck, "Content-Type": "application/json"}
        orig = self.fake.publish
        self.fake.publish = lambda ev, data: None if ev == "status" else orig(ev, data)
        try:
            self.assertEqual(self.req("PUT", "/api/config", {"record_audio": False}, js)[0], 200)
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"].get("record_audio") is False, 2.0))
            self.assertEqual(self.req("PUT", "/api/config", {"record_audio": True}, js)[0], 200)
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state", headers=ck)[1]["camera"].get("record_audio") is True, 2.0))
            # 짧게 껐다 켠 구간도 남는다
            now = int(time.time() * 1000)
            j = self.req("GET", f"/api/timeline?from={now - 60000}&to={now + 1000}", headers=ck)[1]
            self.assertIsInstance(j["audio_off"][-1]["end_ms"], int)
        finally:
            self.fake.publish = orig
            self.req("PUT", "/api/config", {"record_audio": True}, js)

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
        for bad in ("nope-1", "..", "lq_1_2..", "lq_1_2.mp4", "hq_1_2_x_3"):   # 공기계 ID 형식만(SECR-15)
            self.assertEqual(self.req("GET", f"/api/media/{bad}", headers=ck)[0], 400, bad)
            self.assertEqual(self.req("GET", f"/api/thumb/{bad}", headers=ck)[0], 400, bad)

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_media_range(self):
        ck = self.login()
        seg = self.fake.lq_list(0, int(time.time() * 1000))[-3]
        s, body, r = self.req("GET", f"/api/media/{seg['id']}", headers={**ck, "Range": "bytes=0-99"}, timeout=120)
        self.assertEqual(s, 206)
        self.assertEqual(len(body), 100)
        self.assertTrue(r.getheader("Content-Range").startswith("bytes 0-99/"))

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_live_orient(self):
        """진짜 전체 화면: rot·fh·fv 를 주면 그 연결의 init 행렬만 돌려 보내고 X-Homecam-Rot 로, 돌리기 전 크기를 X-Homecam-Size 로
        알린다. 없으면 원본. rot=0·반전 없음은 원본과 같은 init(웹은 이때 rot 를 붙이지 않지만, 붙여도 바뀌는 것이 없음)"""
        import struct
        from homecam import live
        ck = self.login()

        def get(qs):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            c.request("GET", "/api/live?q=lq" + qs, headers=ck)
            r = c.getresponse()
            out = (r.status, r.getheader("X-Homecam-Rot"), r.read(300_000) if r.status == 200 else r.read())
            sizes.append(r.getheader("X-Homecam-Size"))
            c.close()
            return out

        sizes = []

        def init_of(data):
            return data[:data.index(b"moof") - 4]

        def matrix(data):
            s0 = next(live.find(data, [b"moov", b"trak", b"tkhd"]))[0]
            return struct.unpack_from(">9i", data, s0 + (52 if data[s0] == 1 else 40))
        st, rot, plain = get("")
        self.assertEqual((st, rot), (200, None))
        self.assertEqual(matrix(plain), (1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30))
        st, rot, turned = get("&rot=270&fh=1&fv=0")
        self.assertEqual((st, rot), (200, "270,1,0"))
        F = 1 << 16
        self.assertEqual(matrix(turned)[:2] + matrix(turned)[3:5], (0, -F, -F, 0))
        self.assertIn(b"moof", turned)                   # 조각은 그대로 이어진다
        w, h = live.track_size(plain)
        self.assertEqual((sizes[0], sizes[1]), (None, f"{w},{h}"))   # 돌리기 전 크기(웹이 브라우저가 따랐는지 봄)
        self.assertGreater(w, h)                          # 흉내 공기계는 가로 영상
        st, rot, zero = get("&rot=0&fh=0&fv=0")
        self.assertEqual((st, rot), (200, "0,0,0"))
        self.assertEqual(init_of(zero), init_of(plain))   # 0°·반전 없음: init 이 바이트까지 같다
        self.assertEqual(get("&rot=45")[0], 400)
        self.assertEqual(get("&rot=abc")[0], 400)
        st, rot, again = get("")                         # 다른 시청자·다음 연결은 원본 그대로
        self.assertEqual(matrix(again), matrix(plain))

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

    def test_single_camera_cam_param(self):
        """옛 [camera] 하나 설정: 공기계 cam1 하나, cam 인자를 안 줘도 주어도 같게 동작, 모르는 id 는 404."""
        ck = self.login()
        s, j, _ = self.req("GET", "/api/cams", headers=ck)
        self.assertEqual((s, [c["id"] for c in j["cams"]]), (200, ["cam1"]))
        now = int(time.time() * 1000)
        a = self.req("GET", f"/api/timeline?from={now - 600000}&to={now}", headers=ck)[1]
        b = self.req("GET", f"/api/timeline?from={now - 600000}&to={now}&cam=cam1", headers=ck)[1]
        self.assertEqual(a["segments"], b["segments"])
        self.assertEqual(self.req("GET", "/api/config?cam=cam1", headers=ck)[0], 200)
        s, j, _ = self.req("GET", "/api/live?cam=nope", headers=ck)
        self.assertEqual((s, j["error"]), (404, "unknown_cam"))
        # 감사 로그에 cam 필드를 남기지 않는다(1대 구성의 기록은 그대로)
        tv = [x for x in self.app.audit.recent(200) if x["ev"] == "timeline_view"]
        self.assertTrue(tv and all("cam" not in x for x in tv))

    def test_static(self):
        s, body, r = self.req("GET", "/")
        self.assertEqual(s, 200)
        self.assertIn(b"<title>", body)
        self.assertIn("default-src 'self'", r.getheader("Content-Security-Policy"))


class GuestModeTest(unittest.TestCase):
    """손님 모드: 웹 암호로 로그인하면 손님, 관리자 암호로 그 세션을 관리자로 올린다(30분)."""
    setUpClass = classmethod(ServerTest.setUpClass.__func__)   # 같은 구성의 서버를 따로 띄운다
    req = ServerTest.req
    login = ServerTest.login
    login_guest = ServerTest.login_guest

    ADMIN_PATHS = [
        ("GET", "/api/timeline?from=0&to=1"), ("GET", "/api/media/lq_1_2"), ("HEAD", "/api/media/lq_1_2"),
        ("GET", "/api/thumb/lq_1_2"), ("POST", "/api/call/offer"), ("GET", "/api/config"), ("PUT", "/api/config"),
        ("GET", "/api/lenses"), ("GET", "/api/system"), ("GET", "/api/audit"), ("GET", "/api/audit/days"),
        ("GET", "/api/audit/download"), ("POST", "/api/logout-others"), ("PUT", "/api/view"),
        ("GET", "/api/no-such-api"),   # 표에 없는 경로는 관리자 전용(기본 거부)
    ]

    def elevate(self, ck, pw=ADMIN_PW):
        return self.req("POST", "/api/elevate", {"password": pw}, {**ck, "Content-Type": "application/json"})

    @staticmethod
    def ck_of(r):
        return {"Cookie": r.getheader("Set-Cookie").split(";")[0]}

    def test_guest_blocked_on_admin_paths(self):
        ck = self.login_guest()
        for method, path in self.ADMIN_PATHS:
            body = {} if method in ("POST", "PUT") else None
            s, j, _ = self.req(method, path, body, {**ck, "Content-Type": "application/json"})
            self.assertEqual(s, 403, (method, path))
            if method != "HEAD":
                self.assertTrue(j["elevate"], (method, path))
        # 손님에게 허용한 것
        for path in ("/api/cams", "/api/state", "/api/view"):
            self.assertEqual(self.req("GET", path, headers=ck)[0], 200, path)
        self.assertEqual(self.req("POST", "/api/diag", {"stage": "load"}, {**ck, "Content-Type": "application/json"})[0], 200)
        # 같은 세션·같은 메서드의 거부는 경로가 달라도 10분에 한 번만 남긴다(AUD-01). 경로는 첫 줄의 것
        sid = next(x["sid"] for x in self.app.audit.recent(300) if x["ev"] == "role_denied")
        denied = [x for x in self.app.audit.recent(300) if x["ev"] == "role_denied" and x.get("sid") == sid]
        methods = {m for m, _ in self.ADMIN_PATHS}
        self.assertEqual(sorted(x["method"] for x in denied), sorted(methods))
        self.assertEqual({x["method"]: x["path"] for x in denied},
                         {"GET": "/api/timeline", "HEAD": "/api/media/*", "POST": "/api/call/offer", "PUT": "/api/config"})
        self.assertTrue(all(x["role"] == "guest" for x in denied))

    def test_guest_state_is_reduced(self):
        ck = self.login_guest()
        j = self.req("GET", "/api/state", headers=ck)[1]
        self.assertEqual((j["role"], j["admin_left_s"], j["admin_set"]), ("guest", 0, True))
        for k in ("recent", "ota", "cam_reject", "hub_reject", "call_ok", "call_enabled", "call_allow_remaining_s",
                  "motion", "sound", "motion_seq", "hub_last_poll_s"):
            self.assertNotIn(k, j)
        # 손님 응답의 키를 고정한다(더 늘면 실패). breath·cams[].motion·sound·camera.breath_view 는 사용자 결정(2026-12-30)으로
        # 손님도 영상 위 감지·호흡 표시를 보게 되어 더했다
        self.assertEqual(set(j), {"role", "admin_left_s", "admin_set", "admin_lock_s", "cam", "view", "web_build",
                                  "camera_ok", "cams", "breath", "camera"})
        self.assertLessEqual(set(j["camera"]), {"ok", "record_audio", "upright_rotation", "orientation_state", "breath_view"})
        self.assertNotIn("capture_diag", j["camera"])                                      # 촬영 진단은 관리자만
        guest_cams = {"id", "name", "ok", "rot", "flip_h", "flip_v", "motion", "sound"}   # 반전도 같이 보여야 함
        self.assertEqual(set(j["cams"][0]), guest_cams)
        self.assertEqual(set(self.req("GET", "/api/cams", headers=ck)[1]["cams"][0]), guest_cams)   # 녹화 중(rec)·통화 받기는 빠짐
        self.assertNotIn("hq_recording", j["camera"])                                      # 녹화 중(붉은 점)은 관리자만
        full = self.req("GET", "/api/state", headers=self.login())[1]
        self.assertEqual(full["role"], "admin")
        self.assertIs(full["cams"][0]["rec"], False)                                          # 격자 칸 붉은 점(관리자)
        self.assertEqual({k: type(full["cams"][0][k]) for k in ("motion", "sound")}, {"motion": bool, "sound": bool})   # 감지 배지(관리자)
        self.assertGreater(full["admin_left_s"], 1790)
        self.assertIn("recent", full)
        self.assertIn("app_version", full["camera"])

    def test_elevate_rotates_cookie(self):
        guest = self.login_guest()
        s, j, r = self.elevate(guest)
        self.assertEqual(s, 200)
        admin = self.ck_of(r)
        self.assertNotEqual(admin, guest)
        self.assertEqual(self.req("GET", "/api/state", headers=guest)[0], 401)   # 이전(손님) 쿠키는 무효
        self.assertEqual(self.req("GET", "/api/system", headers=admin)[0], 200)
        ok = [x for x in self.app.audit.recent(50) if x["ev"] == "elevate_ok"][0]
        self.assertTrue(ok["new_sid"] and ok["sid"] and ok["sid"] != ok["new_sid"])
        # 손님으로 내리기: 새 손님 쿠키, 관리자 쿠키는 무효
        s, _, r = self.req("POST", "/api/demote", {}, {**admin, "Content-Type": "application/json"})
        self.assertEqual(s, 200)
        guest2 = self.ck_of(r)
        self.assertEqual(self.req("GET", "/api/system", headers=admin)[0], 401)
        self.assertEqual(self.req("GET", "/api/system", headers=guest2)[0], 403)
        self.assertEqual(self.req("GET", "/api/state", headers=guest2)[1]["role"], "guest")
        self.assertTrue([x for x in self.app.audit.recent(50) if x["ev"] == "demote"])

    def test_tampered_and_old_cookies(self):
        sess = self.app.sessions
        guest = self.login_guest()["Cookie"].split("=", 1)[1]
        exp, nonce, role, adm, sig = guest.split(".")
        forged = f"{exp}.{nonce}.a.{int(time.time()) + 1800}.{sig}"
        self.assertEqual(self.req("GET", "/api/state", headers={"Cookie": f"homecam_session={forged}"})[0], 401)
        # 예전(세 칸) 쿠키는 손님: 실시간 상태는 되고 관리자 경로는 403
        payload = f"{exp}.{nonce}x"
        old = {"Cookie": f"homecam_session={payload}.{sess._sign(payload)}"}
        self.assertEqual(self.req("GET", "/api/state", headers=old)[1]["role"], "guest")
        self.assertEqual(self.req("GET", "/api/system", headers=old)[0], 403)
        # 쿼리·헤더로 역할을 주어도 무시한다
        self.assertEqual(self.req("GET", "/api/system?role=admin", headers={**old, "X-Role": "admin"})[0], 403)

    def test_admin_expires_to_guest(self):
        sess = self.app.sessions
        tok = sess.create("a", int(time.time()) - 1)
        ck = {"Cookie": f"homecam_session={tok}"}
        self.assertEqual(self.req("GET", "/api/system", headers=ck)[0], 403)
        j = self.req("GET", "/api/state", headers=ck)[1]
        self.assertEqual((j["role"], j["admin_left_s"]), ("guest", 0))
        self.assertTrue([x for x in self.app.audit.recent(50) if x["ev"] == "admin_expired"])

    def test_wrong_admin_password_revokes_session(self):
        ck = self.login_guest()
        s, j, r = self.elevate(ck, "wrong-password-xx")   # 한 번만 틀려도 그 세션은 끊는다
        self.assertEqual((s, j["why"]), (401, "admin_wrong"))
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))
        self.assertEqual(self.req("GET", "/api/state", headers=ck)[0], 401)   # 세션이 끊겼다
        evs = [x["ev"] for x in self.app.audit.recent(20)]
        self.assertGreater(evs.index("elevate_fail"), evs.index("elevate_session_revoked"))   # 최근 것이 앞: 틀림 → 끊김 순서
        # 다시 로그인하면 손님으로는 쓸 수 있다(주소 제한은 따로 센다)
        self.assertEqual(self.req("GET", "/api/state", headers=self.login_guest())[1]["role"], "guest")
        self.app.admin_limiter.succeeded("127.0.0.1")
        # 맞는 암호라도 /api/login 으로는 관리자가 되지 않는다
        s, _, r = self.req("POST", "/api/login", {"password": ADMIN_PW}, {"Content-Type": "application/json"})
        self.assertEqual(s, 401)

    def test_ip_limit_429(self):
        lim = self.app.admin_limiter
        for _ in range(5):
            lim.failed("127.0.0.1")
        try:
            ck = self.login_guest()
            s, _, _ = self.elevate(ck)
            self.assertEqual(s, 429)
            self.assertTrue([x for x in self.app.audit.recent(20) if x["ev"] == "elevate_blocked"])
        finally:
            lim.succeeded("127.0.0.1")
            lim._recent.clear()

    def test_logout_others_keeps_admin(self):
        admin = self.login()
        s, _, r = self.req("POST", "/api/logout-others", {}, {**admin, "Content-Type": "application/json"})
        self.assertEqual(s, 200)
        me = self.ck_of(r)
        self.assertEqual(self.req("GET", "/api/system", headers=me)[0], 200)
        self.assertEqual(self.req("GET", "/api/state", headers=admin)[0], 401)

    def test_guest_other_methods_and_unknown_cam(self):
        ck = self.login_guest()
        h = {**ck, "Content-Type": "application/json"}
        # 표는 (메서드, 경로) 짝으로 본다. 손님 경로라도 다른 메서드는 관리자 전용
        for method, path in (("PUT", "/api/cams"), ("POST", "/api/state"), ("DELETE", "/api/view"), ("GET", "/api/elevate")):
            s, j, _ = self.req(method, path, {} if method != "GET" else None, h)
            self.assertEqual((s, j.get("elevate")), (403, True), (method, path))
        # GET 허용이 HEAD 까지 열지 않는다(HEAD 는 표에 따로 적은 /api/state 만)
        for path in ("/api/cams", "/api/view"):
            self.assertEqual(self.req("HEAD", path, headers=ck)[0], 403, path)
        self.assertEqual(self.req("HEAD", "/api/state", headers=ck)[0], 200)
        # 역할 검사가 공기계 고르기보다 먼저: 없는 공기계여도 404 가 아니라 403(공기계 목록을 떠보지 못함)
        for path in ("/api/system?cam=nope", "/api/timeline?from=0&to=1&cam=nope", "/api/config?cam=zz"):
            self.assertEqual(self.req("GET", path, headers=ck)[0], 403, path)

    def test_logout_invalidates_admin_cookie(self):
        admin = self.login()
        self.assertEqual(self.req("POST", "/api/logout", {}, {**admin, "Content-Type": "application/json"})[0], 200)
        self.assertEqual(self.req("GET", "/api/system", headers=admin)[0], 401)
        self.assertEqual(self.req("GET", "/api/state", headers=admin)[0], 401)

    def test_ip_lock_survives_relogin(self):
        lim = self.app.admin_limiter
        try:
            for _ in range(5):
                lim.failed("127.0.0.1")
            ck = self.login_guest()   # 새로 로그인해도(새 세션) 주소 잠금은 그대로
            s, j, _ = self.elevate(ck)
            self.assertEqual(s, 429)
            self.assertGreater(j["lock_s"], 800)
            self.assertGreater(self.req("GET", "/api/state", headers=ck)[1]["admin_lock_s"], 800)
            blk = [x for x in self.app.audit.recent(20) if x["ev"] == "elevate_blocked"][-1]
            self.assertEqual(blk["why"], "locked_ip")
            # 맞는 암호를 넣어도 잠긴 동안은 관리자가 되지 않는다
            self.assertEqual(self.req("GET", "/api/system", headers=ck)[0], 403)
        finally:
            lim.succeeded("127.0.0.1")
            lim._recent.clear()
        self.assertEqual(self.req("GET", "/api/state", headers=self.login_guest())[1]["admin_lock_s"], 0)

    def test_elevate_ok_records_fail_count(self):
        try:
            self.assertEqual(self.elevate(self.login_guest(), "wrong-password-xx")[0], 401)
            s, _, r = self.elevate(self.login_guest())   # 다시 로그인해 맞힘
        finally:
            self.app.admin_limiter._recent.clear()
        self.assertEqual(s, 200)
        ok = [x for x in self.app.audit.recent(50) if x["ev"] == "elevate_ok"][-1]
        self.assertEqual(ok["fails"], 1)
        self.assertEqual(self.app.admin_limiter.remaining("127.0.0.1"), 0)   # 성공하면 주소 실패 수도 지움

    def test_guest_hangup_only_own_call(self):
        app = self.app
        ck = self.login_guest()
        nonce = app.sessions.parse(ck["Cookie"].split("=", 1)[1])[1]["nonce"]
        saved = app.call_nonce
        try:
            app.call_nonce = "someone-else"
            s, j, _ = self.req("POST", "/api/call/hangup", {}, {**ck, "Content-Type": "application/json"})
            self.assertEqual((s, j.get("elevate")), (403, True))
            # 관리자 시간이 통화 중에 끝나 손님이 된 그 세션은 자기 통화를 끊을 수 있다
            app.call_nonce = nonce
            s, _, _ = self.req("POST", "/api/call/hangup", {}, {**ck, "Content-Type": "application/json"})
            self.assertNotEqual(s, 403)
        finally:
            app.call_nonce = saved

    def test_server_start_guest_mode(self):
        starts = [x for x in self.app.audit.recent(2000) if x["ev"] == "server_start"]
        self.assertTrue(starts)
        self.assertEqual(starts[0]["guest_mode"], "on")

    def test_no_admin_password_means_all_guest(self):
        cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN,
                     camera_token=CAM_TOKEN, camera_base_url="http://127.0.0.1:9")
        app = App(cfg)
        port = start(make_server(app))
        def req(method, path, body=None, headers=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            h = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json", **(headers or {})}
            c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"{}"), r
        s, _, r = req("POST", "/api/login", {"password": "pw-for-test"})
        ck = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
        self.assertEqual(req("GET", "/api/state", headers=ck)[1]["admin_set"], False)
        self.assertEqual(req("GET", "/api/system", headers=ck)[0], 403)
        s, j, _ = req("POST", "/api/elevate", {"password": ""}, ck)
        self.assertEqual((s, j["admin_set"]), (403, False))


class PasswordChangeAuditTest(unittest.TestCase):
    """웹·관리자 암호가 바뀐 것을 시작할 때 알아채 감사 로그 pw_changed 를 남긴다(해시·암호는 남기지 않음)."""

    def start_app(self, state, web, admin, ev="pw_changed"):
        cfg = Config(host="127.0.0.1", port=0, password_hash=web, admin_password_hash=admin, state_dir=state,
                     hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN, camera_base_url="")
        app = App(cfg)
        app.start()
        try:
            out = []
            for x in app.audit.recent(50):   # 최근 것부터. 이번 시작(server_start)까지만
                if x["ev"] == "server_start":
                    break
                if x["ev"] == ev:
                    out.append(x)
            return out
        finally:
            app.stop()

    def test_pw_changed(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.start_app(d, "w1", ""), [])          # 처음 시작은 바뀜 기록 없음(기준만 잡음)
            self.assertEqual(self.start_app(d, "w1", ""), [])          # 그대로면 없음
            ev = self.start_app(d, "w2", "a1")
            self.assertEqual(sorted((x["kind"], x["how"]) for x in ev), [("admin", "set"), ("web", "changed")])
            ev = self.start_app(d, "w2", "")
            self.assertEqual([(x["kind"], x["how"]) for x in ev], [("admin", "cleared")])
            mark = (Path(d) / "passwords.sha256").read_text(encoding="ascii")
            self.assertNotIn("w2", mark)                               # 해시 자체는 남기지 않음(지문만)
            self.assertEqual(len(json.loads(mark)["web"]), 16)
            # 감사 파일에도 해시가 없다
            self.assertFalse(any("w2" in p.read_text(encoding="utf-8", errors="ignore")
                                 for p in Path(d).rglob("*") if p.is_file() and p.name != "passwords.sha256"))

    def test_pw_baseline(self):
        """비교할 기록이 없으면 기준을 새로 잡고 pw_baseline 을 남긴다(그 앞의 변경은 알 수 없다는 표시)."""
        with tempfile.TemporaryDirectory() as d:
            mark = Path(d) / "passwords.sha256"
            self.assertEqual([x["why"] for x in self.start_app(d, "w1", "", "pw_baseline")], ["missing"])   # 처음
            self.assertEqual(self.start_app(d, "w1", "", "pw_baseline"), [])                            # 기록이 있으면 없음
            mark.unlink()   # 누가 지움 → 그 사이 변경은 pw_changed 가 아니라 pw_baseline 으로만 보인다
            self.assertEqual([x["why"] for x in self.start_app(d, "w2", "", "pw_baseline")], ["missing"])
            for bad in ("not json", "[]", '{"web": "w2"}', '{"web": "zz", "admin": ""}'):
                mark.write_text(bad, encoding="ascii")
                self.assertEqual([x["why"] for x in self.start_app(d, "w2", "", "pw_baseline")], ["corrupt"], bad)
                self.assertEqual(self.start_app(d, "w2", "", "pw_baseline"), [])   # 다시 쓴 뒤로는 정상

    def test_mark_write_failure_warns(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "passwords.sha256").mkdir()   # 같은 이름의 폴더라 읽기·쓰기 모두 실패
            with all_logs() as out:
                self.start_app(d, "w1", "")
            self.assertTrue(any(m.startswith("WARNING:") and "passwords.sha256" in m and "쓰지 못했습니다" in m for m in out))
            self.assertFalse(any("w1" in m for m in out))   # 암호는 어느 수준의 로그에도 없다


class BreathTest(unittest.TestCase):
    """호흡수 추정(참고용): 관리자 상태와 손님 상태(표시용 필드만), 허브·긴 조회 tag 에는 없음. camsim breath 이벤트로 끝까지"""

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
        cls.port = start(make_server(cls.app))
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"

    req = ServerTest.req
    login = ServerTest.login
    login_guest = ServerTest.login_guest

    def setUp(self):
        self.old_warm, self.old_stale = camsim.BREATH_WARMUP_S, breath_mod.STALE_S
        camsim.BREATH_WARMUP_S = 1.0
        self.fake.breath_force, self.fake.breath_pause, self.fake.breath_reason = None, False, None

    def tearDown(self):
        camsim.BREATH_WARMUP_S, breath_mod.STALE_S = self.old_warm, self.old_stale
        self.fake.breath_force, self.fake.breath_pause = None, False
        ck = self.login()
        self.req("PUT", "/api/config", {"breath_enabled": False, "breath_roi": None}, headers=ck)
        self.app.state.camera.breath.clear()

    def _raw(self, event: str, text: str):
        """공기계 SSE 로 원문 그대로 보낸다(json.dumps 로 만들 수 없는 깊은 중첩 등)"""
        msg = f"event: {event}\ndata: {text}\n\n".encode()
        with self.fake.lock:
            for q in list(self.fake.subscribers):
                q.put_nowait(msg)

    def test_breath_tune(self):
        """호흡 측정 시험 설정(breath_tune): 관리자만 읽고 바꾼다. 값은 공기계 설정으로만 가고, 손님에게는 tuned 참·거짓만.
        허브 응답에는 아무것도 없다. 설정 변경 기록에는 키와 값이 남는다(허용). breath_tune_spec(읽기 전용)은 관리자 설정 응답에만.
        tuned 는 기본값과 다른 값이 하나라도 있을 때만 참(앱 담당 계약 2027-01-01)"""
        ck, g = self.login(), self.login_guest()
        js = {**ck, "Content-Type": "application/json"}
        b = lambda h=ck: self.req("GET", "/api/state", headers=h)[1].get("breath") or {}
        try:
            cfg = self.req("GET", "/api/config", headers=ck)[1]
            self.assertIsNone(cfg["breath_tune"])
            spec = cfg["breath_tune_spec"]
            self.assertEqual(spec["keys"]["points"], {"type": "int", "default": 300, "min": 100, "max": 600})
            self.assertEqual((spec["version"], spec["keys"]["settle"], spec["presets"]),
                             (3, {"type": "bool", "default": False}, {"big_breath": {"move_px": 3.0}, "small_breath": {}}))
            self.assertEqual(self.req("PUT", "/api/config", {"breath_enabled": True}, js)[0], 200)
            self.assertTrue(wait_for(lambda: b().get("state") == "MEASURING", 5))
            self.assertIs(b()["tuned"], False)
            # 기본값과 같은 값만이면 tuned 거짓
            self.assertEqual(self.req("PUT", "/api/config", {"breath_tune": {"confirm": 3, "join": False}}, js)[0], 200)
            time.sleep(1.5)
            self.assertIs(b()["tuned"], False)
            tune = {"min_amp_px": 0.02, "confirm": 2, "join": True}
            s, j, _ = self.req("PUT", "/api/config", {"breath_tune": tune}, js)
            self.assertEqual((s, j["breath_tune"]), (200, tune))
            self.assertTrue(wait_for(lambda: b().get("tuned") is True, 5))
            self.assertTrue(wait_for(lambda: b(g).get("tuned") is True and b(g).get("state"), 5))   # 손님은 참·거짓만
            # 손님은 설정을 읽지도 바꾸지도 못한다
            self.assertEqual(self.req("GET", "/api/config", headers=g)[0], 403)
            self.assertEqual(self.req("PUT", "/api/config", {"breath_tune": None}, {**g, "Content-Type": "application/json"})[0], 403)
            gs = json.dumps(self.req("GET", "/api/state", headers=g)[1])
            self.assertNotIn("breath_tune", gs); self.assertNotIn("min_amp_px", gs); self.assertNotIn("big_breath", gs)
            # 허브 응답에는 없다
            hub = json.dumps(self.req("GET", "/hub/status")[1])
            self.assertNotIn("tune", hub); self.assertNotIn("breath", hub)
            # 틀린 값은 공기계 오류 코드 그대로(아무것도 안 바뀜)
            for bad, code in (({"confirm": 0}, "bad_tune:confirm"), ({"nope": 1}, "bad_tune:nope"),
                              # tune_order:bpm 은 지금 범위(bpm_min ≤ 30 < 40 ≤ bpm_max)로는 생기지 않는다(범위 오류가 먼저)
                              ({"bpm_max": 40, "bpm_min": 40}, "bad_tune:bpm_min"),
                              ({"window_min_s": 20, "window_max_s": 12}, "tune_order:window"),
                              ({"window_min_s": 10, "bpm_min": 11}, "tune_order:cycles"),   # 10초 × 11회/분 / 60 < 2
                              ({"points": 601}, "bad_tune:points"), ({"move_px": 0.5}, "bad_tune:move_px"),
                              ("x", "bad_tune:breath_tune")):
                s, j, _ = self.req("PUT", "/api/config", {"breath_tune": bad}, js)
                self.assertEqual((s, j.get("code")), (400, code), bad)
            s, j, _ = self.req("PUT", "/api/config", {"breath_tune_spec": {}}, js)
            self.assertEqual((s, j.get("code")), (400, "bad_tune:breath_tune_spec"))   # 읽기 전용
            self.assertEqual(self.req("GET", "/api/config", headers=ck)[1]["breath_tune"], tune)
            ev = [x for x in self.app.audit.recent(50) if x["ev"] == "config_change" and "breath_tune" in x.get("keys", [])]
            self.assertTrue(ev and ev[0]["result"] == 400 and "breath_tune" in ev[0]["changes"])   # 최신이 앞
            # 모두 기본(null): tuned 가 거짓으로
            s, j, _ = self.req("PUT", "/api/config", {"breath_tune": None}, js)
            self.assertEqual((s, j["breath_tune"]), (200, None))
            self.assertTrue(wait_for(lambda: b().get("tuned") is False, 5))
            # 모르는 앱: 설정에 키가 없다(웹은 앱 업데이트 안내)
            camsim.SIM_TUNE_OLD = True
            self.assertFalse({"breath_tune", "breath_tune_spec"} & set(self.req("GET", "/api/config", headers=ck)[1]))
            s, j, _ = self.req("PUT", "/api/config", {"breath_tune": {"confirm": 2}}, js)
            self.assertEqual((s, j.get("code")), (400, "unknown_field:breath_tune"))
        finally:
            camsim.SIM_TUNE_OLD = False
            self.req("PUT", "/api/config", {"breath_tune": None}, js)

    def test_bad_numbers_keep_event_thread(self):
        """BRS-01·02: 큰 정수·깊은 중첩·breath_view 의 큰 정수 뒤에도 이벤트 스레드가 살아 감지가 들어오고, 손님 상태가 200.
        버린 breath 이벤트 수(BRS-03)는 관리자 상태에만"""
        from homecam.server import guest_camera
        deep = "[" * 100000 + "]" * 100000
        for ev in ("breath", "detect", "status", "access"):
            self.app.events.handle(ev, deep)                                # BRS-02: 깊은 중첩도 그 이벤트만 버림(예외가 밖으로 안 나감)
        self.app.events.handle("breath", '{"ts_ms": 1, "state": "MEASURING", "bpm": 1%s}' % ("0" * 400))
        self.assertEqual(guest_camera({"ok": True, "breath_view": {"lq": [10 ** 400, 0, 1, 1]}}), {"ok": True, "breath_view": {}})
        ck = self.login()
        before = self.req("GET", "/api/state", headers=ck)[1].get("breath_dropped", 0)
        now = int(time.time() * 1000)
        big = "1" + "0" * 400
        self._raw("breath", '{"ts_ms": %d, "state": "MEASURING", "bpm": %s, "points": []}' % (now, big))
        self._raw("breath", '{"ts_ms": %d, "state": "WARMUP", "confidence": %s}' % (now, big))
        self._raw("breath", '{"ts_ms": %d, "state": "WARMUP", "warmup_left_s": %s, "confidence": 0.1}' % (now, big))
        self._raw("breath", '{"ts_ms": %d, "state": "WARMUP", "region": [%s, 0, 1, 1]}' % (now, big))
        self._raw("breath", "[" * 100000 + "]" * 100000)
        self._raw("breath", '{"ts_ms": %d, "state": "WARMUP", "x": %s%s}' % (now, "[" * 100000, "]" * 100000))
        self._raw("status", '{"ok": true, "breath_view": {"lq": [%s, 0, 1, 1], "hq": [0, 0, 1, 1]}}' % big)
        seq0 = self.app.state.det["motion"].seq
        self.fake.detect("motion")
        self.assertTrue(wait_for(lambda: self.app.state.det["motion"].seq > seq0, 5), "큰 숫자 뒤 감지가 안 들어옴(이벤트 스레드 끝남)")
        self.assertTrue(self.app.events.thread.is_alive())
        s, g, _ = self.req("GET", "/api/state", headers=self.login_guest())
        self.assertEqual(s, 200)
        self.assertEqual(g["camera"].get("breath_view"), {"hq": [0.0, 0.0, 1.0, 1.0]})   # 큰 정수인 화질만 뺌
        self.assertNotIn("breath_dropped", g)
        j = self.req("GET", "/api/state", headers=ck)[1]
        self.assertGreaterEqual(j["breath_dropped"] - before, 4)
        # 정상 값은 다시 들어온다
        self._raw("breath", json.dumps({"ts_ms": int(time.time() * 1000), "state": "WARMUP", "confidence": 0.2, "reason": "collecting"}))
        self.assertTrue(wait_for(lambda: (self.req("GET", "/api/state", headers=ck)[1]["breath"] or {}).get("confidence") == 0.2, 3))

    def test_handle_never_raises(self):
        """BRS-01: 처리 중 어떤 예외가 나도 그 메시지만 버린다. 로그는 예외 종류만, 같은 종류는 한 번"""
        link, ev = self.app.state.camera.breath, self.app.events
        def boom(_obj):
            raise ZeroDivisionError("값")
        old, link.update = link.update, boom
        ev._bad_kinds.discard("ZeroDivisionError")
        try:
            with all_logs() as out:
                for _ in range(3):
                    ev.handle("breath", '{"ts_ms": 1, "state": "OFF"}')
        finally:
            link.update = old
        warn = [x for x in out if x.startswith("WARNING:")]
        self.assertEqual(len(warn), 1, out)
        self.assertIn("ZeroDivisionError", warn[0])
        self.assertFalse([x for x in out if "값" in x], out)         # 예외 내용(값)은 어느 수준의 로그에도 남기지 않는다

    def test_old_app_has_no_breath(self):
        self.app.state.camera.breath.clear()
        j = self.req("GET", "/api/state", headers=self.login())[1]
        self.assertIn("breath", j)
        self.assertIsNone(j["breath"])                    # 이벤트를 보낸 적 없음: 화면은 지금과 같다
        self.assertIs(j["camera"].get("breath_enabled"), False)   # 새 앱은 꺼져 있어도 키를 보냄(값은 거짓·null)
        self.assertIsNone(j["camera"].get("breath_ms_avg"))

    def test_guest_display_only_not_hub(self):
        hub0 = self.req("GET", "/hub/status")[1]
        # 로그인은 먼저 해 둔다: 암호 확인이 느린 PC 에서 5초를 넘기면 호흡 값이 (맞게) OFFLINE 이 되어 시험이 흔들린다
        ack, gck = self.login(), self.login_guest()
        self.app.events.handle("breath", json.dumps({
            "ts_ms": int(time.time() * 1000), "state": "MEASURING", "bpm": 33.0, "confidence": 0.7, "reason": None,
            "region": [0.4, 0.3, 0.2, 0.2], "points": [[0.45, 0.35]], "vectors": [[0, -1]],
            "wave": {"end_ts_ms": int(time.time() * 1000), "dt_ms": 100, "v": [0.1, 0.2]}, "frame": [640, 480]}))
        j = self.req("GET", "/api/state", headers=ack)[1]
        self.assertEqual((j["breath"]["state"], j["breath"]["bpm"]), ("MEASURING", 33.0))
        # 손님: 사용자 결정(2026-12-30)으로 호흡 표시를 본다. 표시용 필드만, 키를 고정(더 늘면 실패)
        g = self.req("GET", "/api/state", headers=gck)[1]
        self.assertEqual(set(g["breath"]), {"state", "ts_ms", "age_ms", "confidence", "reason", "region", "points",
                                            "frame", "bpm", "bpm_dp", "vectors", "wave", "since"})
        self.assertEqual(g["breath"]["since"]["kind"], "measured")   # 지난 시간: 종류와 ms 만(진단 없음)
        self.assertEqual((g["breath"]["bpm"], g["breath"]["points"]), (33.0, [[0.45, 0.35]]))
        self.assertEqual(set(g["breath"]["wave"]), {"end_ts_ms", "dt_ms", "v"})
        # 진단·처리 부담·설정값(breath_enabled 등)·stream_fov 는 계속 손님에게 없다. breath_view(그리기 보정값)만 간다
        self.assertFalse([k for k in g["camera"] if (k.startswith("breath") and k != "breath_view") or k == "stream_fov"])
        for c in g["cams"]:
            self.assertFalse([k for k in c if "breath" in k])
        # 손님은 호흡 설정을 바꾸지 못한다(관리자 전용 경로, 값 그대로)
        before = self.req("GET", "/api/config", headers=ack)[1]
        for body in ({"breath_enabled": True}, {"breath_roi": [0.1, 0.1, 0.3, 0.3]}, {"breath_roi": None}):
            self.assertEqual(self.req("PUT", "/api/config", body, headers=gck)[0], 403, body)
        after = self.req("GET", "/api/config", headers=ack)[1]
        self.assertEqual((after["breath_enabled"], after["breath_roi"]), (before["breath_enabled"], before["breath_roi"]))
        self.assertEqual(self.req("GET", "/api/config", headers=gck)[0], 403)
        hub = self.req("GET", "/hub/status")[1]
        self.assertFalse([k for k in hub if "breath" in k])
        self.assertEqual(hub["tag"], hub0["tag"])        # 호흡 값은 긴 조회 tag 를 바꾸지 않는다
        # 틀린 값은 버린다(옛 값 그대로)
        self.app.events.handle("breath", json.dumps({"ts_ms": 1, "state": "MEASURING", "bpm": 999}))
        self.assertEqual(self.req("GET", "/api/state", headers=ack)[1]["breath"]["bpm"], 33.0)

    def test_eval_diag_admin_only(self):
        """판정 단계 진단(breath_diag 의 step_by·evals·eval_by·restart_by·last_eval): 관리자 상태에만. 손님 응답·로그·감사 기록에 없다"""
        ck = self.login()
        st = lambda: self.req("GET", "/api/state", headers=ck)[1]
        keys = {"step_by", "evals", "eval_by", "restart_by", "last_eval"}
        try:
            with self.assertLogs("homecam", level="DEBUG") as logs:
                self.assertEqual(self.req("PUT", "/api/config", {"breath_enabled": True}, headers=ck)[0], 200)
                self.assertTrue(wait_for(lambda: keys <= set((st()["camera"].get("breath_diag") or {})), 12))
                d = st()["camera"]["breath_diag"]
                self.assertEqual(d["last_eval"]["group"], 18)
                g = self.req("GET", "/api/state", headers=self.login_guest())[1]
                gc = self.req("GET", "/api/cams", headers=self.login_guest())[1]
            blob = json.dumps(g) + json.dumps(gc)
            self.assertEqual(d["last_eval"]["still_amp_px"], 0.04)
            for k in keys | {"breath_diag", "group_amp_px", "peak_ratio", "still_amp_px"}:
                self.assertNotIn(k, blob)                                                 # 손님 응답
                self.assertFalse([r for r in logs.output if k in r], k)                   # 로그
                self.assertFalse([x for x in self.app.audit.recent(500) if k in json.dumps(x)], k)   # 감사 기록(디스크에 남는 것)
            self.assertFalse([k for k in self.req("GET", "/hub/status")[1] if "breath" in k or k in keys])
        finally:
            self.req("PUT", "/api/config", {"breath_enabled": False}, headers=ck)

    def test_camsim_flow(self):
        """켜기 → WARMUP → MEASURING(bpm·물결·화살표) → 상태 바뀜 → 끊김 OFFLINE → 끄기 OFF. 처리 시간 값도 관리자 상태에"""
        ck = self.login()
        st = lambda: self.req("GET", "/api/state", headers=ck)[1]
        b = lambda: st()["breath"] or {}
        s, cfg, _ = self.req("PUT", "/api/config", {"breath_enabled": True}, headers=ck)
        self.assertEqual((s, cfg["breath_enabled"]), (200, True))
        self.assertTrue(wait_for(lambda: b().get("state") == "WARMUP", 4))
        self.assertNotIn("bpm", b())
        self.assertTrue(0 <= b().get("warmup_left_s", -1) <= camsim.BREATH_WARMUP_S)   # 준비 남은 시간
        w = b()
        self.assertEqual((w["roi"], len(w["watch"]), "tracks" in w), (None, 20, False))   # 측정 영역(없음)·따라가는 점
        g = self.req("GET", "/api/state", headers=self.login_guest())[1]
        self.assertIn(g["breath"]["state"], ("WARMUP", "MEASURING"))   # 손님도 준비 상태를 본다(사용자 결정 2026-12-30)
        self.assertFalse([k for k in self.req("GET", "/hub/status")[1] if "warmup" in k or "breath" in k])
        self.assertTrue(wait_for(lambda: b().get("state") == "MEASURING", 5))
        m = b()
        self.assertNotIn("warmup_left_s", m)
        self.assertNotIn("watch", m)
        self.assertEqual((m["tracks"]["idx"], m["tracks"]["dt_ms"], len(m["tracks"]["xy"][0])), (list(range(12)), 200, 32))   # 16표본
        self.assertEqual(m["tracks"]["xy"][1][20:22], [None, None])   # 놓친 표본
        self.assertEqual((m["bpm"], len(m["wave"]["v"]), len(m["vectors"]), len(m["points"]), m["frame"]),
                         (30.0, 30, 12, 12, [640, 480]))
        self.assertTrue(wait_for(lambda: isinstance(st()["camera"].get("breath_ms_avg"), (int, float)), 3))
        cam = st()["camera"]
        self.assertIn("lq", cam["breath_view"])
        self.assertIs(cam["breath_enabled"], True)
        self.assertIn(cam["breath_state"], ("WARMUP", "MEASURING"))   # 상태(status)는 켤 때와 10초마다 오므로 켤 때 값일 수 있음
        self.assertIn("analysis", cam["stream_fov"])
        self.assertEqual(set(cam["breath_diag"]["moving_by"]), {"moved", "lost", "common", "few_points", "detector"})
        g = self.req("GET", "/api/state", headers=self.login_guest())[1]
        self.assertEqual(g["breath"]["state"], "MEASURING")
        self.assertEqual(set(g["breath"]["tracks"]), {"end_ts_ms", "dt_ms", "idx", "xy"})   # 손님도 궤적(표시용)
        self.assertIn("roi", g["breath"])
        self.assertFalse([k for k in self.req("GET", "/hub/status")[1] if k in ("roi", "watch", "tracks") or "breath" in k])
        self.assertEqual(g["camera"]["breath_view"], {q: [float(x) for x in cam["breath_view"][q]] for q in ("lq", "hq") if q in cam["breath_view"]})
        # 진단(breath_diag)·처리 부담·설정값·stream_fov 는 손님에게 없다(breath_view 만 감)
        self.assertFalse([k for k in g["camera"] if (k.startswith("breath") and k != "breath_view") or k == "stream_fov"])
        # 영역을 정하면 그 안에서 고른다
        s, _, _ = self.req("PUT", "/api/config", {"breath_roi": [0.1, 0.1, 0.3, 0.3]}, headers=ck)
        self.assertEqual(s, 200)
        self.assertTrue(wait_for(lambda: b().get("region") == [0.1, 0.1, 0.3, 0.3], 3))
        self.assertEqual(b()["roi"], [0.1, 0.1, 0.3, 0.3])
        self.assertEqual(self.req("PUT", "/api/config", {"breath_roi": [0.9, 0.1, 0.3, 0.3]}, headers=ck)[0], 400)
        self.assertEqual(self.req("PUT", "/api/config", {"breath_roi": [0.1, 0.1, 0.04, 0.3]}, headers=ck)[0], 400)
        # 상태를 바꾸면 앱 메시지의 숫자(bpm)·물결·화살표는 바로 빠진다(앱 메시지 규칙은 그대로)
        self.assertTrue(wait_for(lambda: b().get("state") == "MEASURING", 5))   # 영역을 바꿔 지운 뒤 다시 잼
        self.fake.breath_force = "MOVING"
        self.assertTrue(wait_for(lambda: b().get("state") == "MOVING", 3))
        self.assertFalse({"bpm", "wave", "vectors"} & set(b()))
        # 예전에는 MEASURING 이 아니면 숫자가 하나도 없어야 했다. 사용자 결정(2027-01-01)으로 마지막 숫자를 회색으로 남기므로
        # 서버가 지난 값을 따로 last(숫자·시험 설정 여부·자릿수·잰 뒤 지난 ms)로 준다. 손님도 같은 네 값만. 허브에는 없음
        last = b()["last"]
        self.assertEqual((set(last), last["bpm"], last["tuned"]), ({"bpm", "tuned", "dp", "ago_ms"}, 30.0, False))
        gl = self.req("GET", "/api/state", headers=self.login_guest())[1]["breath"]["last"]
        self.assertEqual(set(gl), {"bpm", "tuned", "dp", "ago_ms"})   # dp: 자릿수(표시용)
        self.assertFalse([k for k in self.req("GET", "/hub/status")[1] if "breath" in k or k == "last"])
        # 측정 조건(영역·시험 설정)을 바꿔도 지난 값은 남는다(사용자 결정 2027-01-02). 측정을 끌 때만 지운다(test_breathseries)
        self.assertEqual(self.req("PUT", "/api/config", {"breath_roi": [0.1, 0.1, 0.3, 0.3]}, headers=ck)[0], 200)
        self.assertIn("last", b())
        self.assertEqual(self.req("PUT", "/api/config", {"breath_tune": {"confirm": 2}}, headers=ck)[0], 200)
        self.assertIn("last", b())
        self.assertEqual(b()["last"]["bpm"], last["bpm"])
        self.assertEqual(self.req("PUT", "/api/config", {"breath_tune": None}, headers=ck)[0], 200)
        # MOVING 의 settling(이불이 자리 잡기를 기다림)도 버리지 않고 관리자·손님에게 그대로
        self.fake.breath_reason = "settling"
        self.assertTrue(wait_for(lambda: b().get("reason") == "settling", 3))
        self.assertEqual(self.req("GET", "/api/state", headers=self.login_guest())[1]["breath"]["reason"], "settling")
        self.fake.breath_reason = None
        # 측정 불가 까닭(웹 배지 문구를 나눔)은 그대로 전해진다
        self.fake.breath_reason, self.fake.breath_force = "too_dark", "NO_SIGNAL"
        self.assertTrue(wait_for(lambda: b().get("reason") == "too_dark", 3))
        self.assertEqual(b()["state"], "NO_SIGNAL")
        self.fake.breath_reason = None
        # 끊김: 새 값이 STALE_S 넘게 없으면 OFFLINE(숫자·점 없음)
        breath_mod.STALE_S = 1.0
        self.fake.breath_pause = True
        self.assertTrue(wait_for(lambda: b().get("state") == "OFFLINE", 4))
        self.assertLessEqual(set(b()), {"state", "ts_ms", "age_ms", "since"})
        self.fake.breath_pause, self.fake.breath_force = False, None
        self.assertTrue(wait_for(lambda: b().get("state") in ("WARMUP", "MEASURING"), 4))
        # 끄면 OFF 한 번, 그 뒤 처리 시간 값도 빠진다
        self.req("PUT", "/api/config", {"breath_enabled": False}, headers=ck)
        self.assertTrue(wait_for(lambda: b().get("state") == "OFF", 4))
        self.assertTrue(wait_for(lambda: st()["camera"].get("breath_enabled") is False
                                 and st()["camera"].get("breath_ms_avg") is None, 3))


class HubWaitTest(unittest.TestCase):
    """허브 기다리기(GET /hub/status?wait=&since=<tag>): 바뀌면 바로, 아니면 시간이 다 될 때 답한다. 유지 시간 1초, 통화 허용 1.5초"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = camsim.FakeCamera(1, Path(cls.tmp.name), FFMPEG)
        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(cls.fake, CAM_TOKEN))
        cam_srv.daemon_threads = True
        cam_port = start(cam_srv)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=f"http://127.0.0.1:{cam_port}", hold_s=1.0, call_allow_s=1.5)
        cls.app = App(cls.cfg)
        cls.port = start(make_server(cls.app))
        cls.app.start()
        assert wait_for(lambda: cls.app.events.connected), "이벤트 스트림 연결 안 됨"

    req = ServerTest.req
    login = ServerTest.login
    login_guest = ServerTest.login_guest
    hub_sig = staticmethod(ServerTest.hub_sig)

    def setUp(self):
        # 앞 시험의 감지·통화 허용이 끝난 조용한 상태에서 시작한다
        st = self.app.state
        st.set_call_enabled(False)
        assert wait_for(lambda: self.req("GET", "/hub/status")[1]["motion"] == "inactive"
                        and self.req("GET", "/hub/status")[1]["sound"] == "not detected", 5)
        self.n = 0

    def nonce(self):
        self.n += 1
        return hashlib.sha256(f"{self.id()}-{self.n}-{time.time()}".encode()).hexdigest()[:32]

    def wait_req(self, wait, since, nonce=None, sig=None, timeout=40):
        """서명한 기다리기 요청. (상태, 본문, 걸린 초, 응답 서명이 맞는지)"""
        nonce = nonce or self.nonce()
        q = f"wait={wait}&since={since}"
        sig = sig if sig is not None else self.hub_sig(f"GET /hub/status?{q}", nonce, b"")
        t0 = time.monotonic()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        c.request("GET", f"/hub/status?{q}", headers={"X-Hub-Nonce": nonce, "X-Hub-Sig": sig})
        r = c.getresponse()
        raw = r.read()
        c.close()
        dt = time.monotonic() - t0
        j = json.loads(raw)
        return r.status, j, dt, r.getheader("X-Hub-Sig") == self.hub_sig("GET /hub/status", nonce, raw)

    def rev(self):
        return self.req("GET", "/hub/status")[1]["tag"]

    def in_bg(self, fn):
        box = {}
        t = threading.Thread(target=lambda: box.update(r=fn()), daemon=True)
        t.start()
        return t, box

    def test_immediate_when_different(self):
        s, j, dt, sig_ok = self.wait_req(20, "0" * 16)
        self.assertEqual((s, j["wait_result"], j["wait_s"], sig_ok), (200, "changed", 20, True))
        self.assertLess(dt, 1.0)
        s, j, dt, _ = self.wait_req(20, "")                         # since 가 없거나 틀리면 기다리지 않음
        self.assertEqual((s, j["wait_s"]), (200, 0))
        self.assertLess(dt, 1.0)

    def test_wakes_on_detection(self):
        rev = self.rev()
        t, box = self.in_bg(lambda: self.wait_req(20, rev))
        assert wait_for(lambda: self.app.state.hub_waiting == 1)
        t0 = time.perf_counter()   # Windows 의 monotonic 은 약 16ms 단위라 지연 측정에 perf_counter
        self.app.state.report_detection("motion", "wake-1", 0)
        t.join(5)
        lat = time.perf_counter() - t0
        s, j, _, sig_ok = box["r"]
        self.assertEqual((s, j["wait_result"], j["motion"], sig_ok), (200, "changed", "active", True))
        self.assertNotEqual(j["tag"], rev)
        self.assertLess(lat, 0.3, f"감지 → 응답 {lat:.3f}초")
        print(f"\n[허브 기다리기] 감지 → 응답 {lat * 1000:.1f}ms")

    def test_wakes_on_call_enable(self):
        rev = self.rev()
        t, box = self.in_bg(lambda: self.wait_req(20, rev))
        assert wait_for(lambda: self.app.state.hub_waiting == 1)
        self.app.state.set_call_enabled(True)
        t.join(5)
        self.assertEqual((box["r"][1]["wait_result"], box["r"][1]["call_enabled"]), ("changed", True))

    def test_timeout(self):
        s, j, dt, sig_ok = self.wait_req(1, self.rev())
        self.assertEqual((s, j["wait_result"], j["wait_s"], sig_ok), (200, "timeout", 1, True))
        self.assertGreaterEqual(dt, 0.95)
        self.assertLess(dt, 2.0)

    def test_hold_and_call_expiry_wake(self):
        """유지 시간이 끝나 inactive 가 되는 것, 통화 허용 시간이 끝나는 것도 바뀜으로 깨운다(시간 깨우기)"""
        self.app.state.report_detection("sound", "exp-1", 0)
        s, j, dt, _ = self.wait_req(20, self.rev())
        self.assertEqual((j["wait_result"], j["sound"]), ("changed", "not detected"))
        self.assertLess(dt, 1.6)
        self.app.state.set_call_enabled(True)
        s, j, dt, _ = self.wait_req(20, self.rev())
        self.assertEqual((j["wait_result"], j["call_enabled"]), ("changed", False))
        self.assertGreater(dt, 1.0)
        self.assertLess(dt, 2.2)

    def test_range_and_supersede(self):
        """wait 가 0~25 밖이면 기다리지 않고(wait_s 0), 같은 IP 의 새 기다림이 오면 옛 것은 바로 돌아간다"""
        rev = self.rev()
        for w in (0, 26, 600):
            s, j, dt, _ = self.wait_req(w, rev)
            self.assertEqual((s, j["wait_s"]), (200, 0), w)
            self.assertLess(dt, 1.0)
        t, box = self.in_bg(lambda: self.wait_req(20, rev))
        assert wait_for(lambda: self.app.state.hub_waiting == 1)
        t2, box2 = self.in_bg(lambda: self.wait_req(20, rev))   # 드라이버를 다시 켜 새로 건 경우
        t.join(2)
        self.assertEqual((box["r"][1]["wait_result"], box["r"][1]["wait_s"]), ("superseded", 0))
        self.assertTrue(wait_for(lambda: self.app.state.hub_waiting == 1))   # 새 것만 남음
        self.app.state.report_detection("motion", "sup-1", 0)
        t2.join(5)
        self.assertEqual((box2["r"][1]["wait_result"], box2["r"][1]["wait_s"]), ("changed", 20))
        self.assertEqual(self.app.state.hub_waiting, 0)

    def test_post_not_blocked_while_waiting(self):
        """기다리는 동안에도 다른 허브 요청(조회, 쓰기)은 바로 처리된다. 통화 허용을 켜면 기다리던 요청도 깨어난다"""
        rev = self.rev()
        t, box = self.in_bg(lambda: self.wait_req(20, rev))
        assert wait_for(lambda: self.app.state.hub_waiting == 1)
        t0 = time.perf_counter()
        st, j, r = self.req("GET", "/hub/status")
        rn = j["nonce"]
        payload = json.dumps({"enabled": True}).encode()
        s, _, _ = self.req("POST", "/hub/call-enable", payload,
                           {"Content-Type": "application/json", "X-Hub-Nonce": rn,
                            "X-Hub-Sig": self.hub_sig("POST /hub/call-enable", rn, payload)})
        self.assertEqual((st, s), (200, 200))
        self.assertLess(time.perf_counter() - t0, 1.0)
        t.join(5)
        self.assertEqual((box["r"][1]["wait_result"], box["r"][1]["call_enabled"]), ("changed", True))

    def test_bad_signature_and_replay(self):
        rev = self.rev()
        s, j, dt, _ = self.wait_req(20, rev, sig="0" * 64)           # 서명 틀림
        self.assertEqual(s, 401)
        self.assertLess(dt, 1.0)
        n = self.nonce()                                             # 서명 대상의 쿼리를 바꿔치기
        s, *_ = self.wait_req(20, rev, nonce=n, sig=self.hub_sig("GET /hub/status?wait=1&since=" + rev, n, b""))
        self.assertEqual(s, 401)
        self.assertTrue([x for x in self.app.audit.recent(200) if x["ev"] == "hub_sig_bad"])   # 감사 기록(1분에 한 번)
        self.assertEqual(self.app.hub_rejects.info()["why"], "sig_bad")                    # 웹 상태 경고
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)   # 서명 없음: 기다리지 않고 바로(옛 방식과 같음)
        c.request("GET", f"/hub/status?wait=20&since={rev}", headers={"X-Hub-Nonce": self.nonce()})
        r = c.getresponse()
        j = json.loads(r.read())
        c.close()
        self.assertEqual((r.status, j["wait_s"], j["wait_result"]), (200, 0, "unsigned"))
        j = self.req("GET", "/hub/status?wait=abc&since=x")[1]        # 형식 틀림: 바로
        self.assertEqual((j["wait_s"], j["wait_result"]), (0, "bad_query"))
        self.assertEqual(self.app.state.hub_waiting, 0)
        # 같은 nonce 로 다시 보내면 기다리지 않는다
        n = self.nonce()
        s, j, dt, _ = self.wait_req(1, rev, nonce=n)
        self.assertEqual(j["wait_result"], "timeout")
        s, j, dt, sig_ok = self.wait_req(20, rev, nonce=n)
        self.assertEqual((s, j["wait_result"], j["wait_s"], sig_ok), (200, "replay", 0, True))
        self.assertLess(dt, 1.0)

    def test_old_style_and_last_poll(self):
        s, j, r = self.req("GET", "/hub/status")
        self.assertEqual(s, 200)
        self.assertNotIn("wait_result", j)
        self.assertEqual(self.req("GET", "/hub/status?x=1")[1].get("wait_result"), None)   # 다른 쿼리는 무시(지금처럼)
        ck = self.login()
        rev = self.rev()
        t, box = self.in_bg(lambda: self.wait_req(3, rev))
        assert wait_for(lambda: self.app.state.hub_waiting == 1)
        time.sleep(1.2)
        self.assertEqual(self.req("GET", "/api/state", headers=ck)[1]["hub_last_poll_s"], 0.0)   # 기다리는 중 = 조회 중
        t.join(5)
        self.assertLess(self.req("GET", "/api/state", headers=ck)[1]["hub_last_poll_s"], 1.0)
        self.assertNotIn("tag", self.req("GET", "/api/state", headers=ck)[1])

    def test_disconnect_cleanup(self):
        """기다리는 사이 허브가 끊어도, 깨어날 때 조용히 정리되고 스레드·기다림 수가 남지 않는다"""
        import socket as so
        base = threading.active_count()
        rev, n = self.rev(), self.nonce()
        q = f"wait=20&since={rev}"
        s = so.create_connection(("127.0.0.1", self.port))
        s.sendall(f"GET /hub/status?{q} HTTP/1.1\r\nHost: x\r\nX-Hub-Nonce: {n}\r\n"
                  f"X-Hub-Sig: {self.hub_sig('GET /hub/status?' + q, n, b'')}\r\n\r\n".encode())
        assert wait_for(lambda: self.app.state.hub_waiting == 1)
        s.close()
        self.app.state.report_detection("motion", "dc-1", 0)
        self.assertTrue(wait_for(lambda: self.app.state.hub_waiting == 0, 3))
        self.assertTrue(wait_for(lambda: threading.active_count() <= base, 3))
        self.assertEqual(self.req("GET", "/hub/status")[0], 200)


class MultiCamTest(unittest.TestCase):
    """공기계 여러 대 1단계(실시간 중계·녹화 목록·재생만 공기계별). 공기계마다 토큰이 다르다."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        urls = []
        cls.fakes = []
        for i, tok in enumerate((CAM_TOKEN, "d" * 32)):
            fake = camsim.FakeCamera(6, Path(cls.tmp.name) / str(i), FFMPEG)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(fake, tok))
            srv.daemon_threads = True
            urls.append(f"http://127.0.0.1:{start(srv)}")
            cls.fakes.append(fake)
        cams = [CameraConfig("living", "거실", urls[0], CAM_TOKEN), CameraConfig("door", "", urls[1], "d" * 32)]
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=urls[0], cameras=cams)
        cls.app = App(cls.cfg)
        cls.port = start(make_server(cls.app))
        cls.app.start()
        assert wait_for(lambda: all(u.events.connected for u in cls.app.units.values())), "이벤트 스트림 연결 안 됨"

    req = ServerTest.req
    login = ServerTest.login
    login_guest = ServerTest.login_guest

    def test_cams_and_routing(self):
        ck = self.login()
        j = self.req("GET", "/api/cams", headers=ck)[1]
        self.assertEqual([(c["id"], c["name"]) for c in j["cams"]], [("living", "거실"), ("door", "door")])
        self.assertTrue(wait_for(lambda: all(c["ok"] for c in self.req("GET", "/api/cams", headers=ck)[1]["cams"])))
        # 둘째 공기계의 녹화 목록은 그 공기계 토큰으로 받는다(토큰이 틀리면 502)
        now = int(time.time() * 1000)
        s, j, _ = self.req("GET", f"/api/timeline?from={now - 3600000}&to={now}&cam=door", headers=ck)
        self.assertEqual(s, 200)
        self.assertTrue(j["segments"])
        seg = j["segments"][-1]["id"]
        s, _, r = self.req("GET", f"/api/thumb/{seg}?cam=door", headers=ck)
        self.assertIn(s, (200, 404))   # 썸네일이 없을 수 있음. 502(연결·토큰 오류)가 아니면 됨
        tv = [x for x in self.app.audit.recent(200) if x["ev"] == "timeline_view" and x.get("cam") == "door"]
        self.assertTrue(tv)
        # 둘째 공기계의 연결 상태는 따로 둔다(감지·허용 창만 합침)
        self.assertIsNot(self.app.units["door"].state.camera, self.app.state.camera)

    wait_req = HubWaitTest.wait_req
    nonce = HubWaitTest.nonce
    hub_sig = staticmethod(ServerTest.hub_sig)

    def test_online_one_cam_drops(self):
        """rtsp.cams[].online: 한 대만 끊기면 그 값만 false(배터리도 null), 다른 공기계 값은 그대로.
        기다리던 긴 조회는 바로 돌아온다(online 이 tag 에 들어감)"""
        self.n = 0
        st, door = self.app.state, self.app.units["door"].state.camera
        hub = lambda: {c["id"]: c for c in self.req("GET", "/hub/status")[1]["rtsp"]["cams"]}
        self.assertTrue(wait_for(lambda: [c["online"] for c in hub().values()] == [True, True]))
        before = hub()
        tag0 = self.req("GET", "/hub/status")[1]["tag"]
        door.seen = lambda: None            # 시험 동안 door 의 heartbeat 를 받지 않은 것으로 둔다
        def back():
            if "seen" in vars(door):
                del door.seen
                door.seen()
        self.addCleanup(back)
        box = {}
        t = threading.Thread(target=lambda: box.update(r=self.wait_req(20, tag0)), daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: st.hub_waiting == 1, 5))
        t0 = time.monotonic()
        door.last_seen = door.clock() - door.offline_after_s - 1   # door 끊김(마지막 소식 뒤 15초 넘음)
        st._wake()
        t.join(5)
        s, j, _, sig_ok = box["r"]
        self.assertEqual((s, j["wait_result"], sig_ok), (200, "changed", True))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertNotEqual(j["tag"], tag0)
        cams = {c["id"]: c for c in j["rtsp"]["cams"]}
        self.assertEqual((cams["door"]["online"], cams["door"]["battery"], cams["door"]["plugged"]), (False, None, None))
        self.assertEqual(cams["living"], before["living"])          # 끊기지 않은 공기계는 그대로
        self.assertFalse(j["camera_ok"])
        back()
        self.assertTrue(wait_for(lambda: hub()["door"]["online"] is True, 3))   # 다시 붙으면 true

    def test_config_per_camera(self):
        ck = self.login()
        a = self.req("GET", "/api/config", headers=ck)[1]
        s, b, _ = self.req("PUT", "/api/config?cam=door", {"record_audio": False}, headers=ck)
        self.assertEqual(s, 200)
        try:
            self.assertFalse(self.fakes[1].config["record_audio"])
            self.assertTrue(self.fakes[0].config["record_audio"])          # 첫 공기계는 그대로
            self.assertEqual(self.req("GET", "/api/config", headers=ck)[1]["version"], a["version"])
            ev = [x for x in self.app.audit.recent(50) if x["ev"] == "config_change"][0]
            self.assertEqual(ev.get("cam"), "door")
            # 상태(cam=door)는 그 공기계 값, 소리 녹음 기록도 공기계마다
            self.assertTrue(wait_for(lambda: self.req("GET", "/api/state?cam=door", headers=ck)[1]["camera"]
                                     .get("record_audio") is False))
            st = self.req("GET", "/api/state", headers=ck)[1]
            self.assertEqual((st["cam"], st["camera"].get("record_audio")), ("living", True))
            self.assertEqual([c["id"] for c in st["cams"]], ["living", "door"])
            now = int(time.time() * 1000)
            tl = self.req("GET", f"/api/timeline?from={now - 600000}&to={now}&cam=door", headers=ck)[1]
            self.assertTrue(tl["audio_off"])
            tl0 = self.req("GET", f"/api/timeline?from={now - 600000}&to={now}", headers=ck)[1]
            self.assertFalse(tl0["audio_off"])
        finally:
            self.req("PUT", "/api/config?cam=door", {"record_audio": True}, headers=ck)

    def test_view_per_camera(self):
        ck = self.login()
        s, j, _ = self.req("PUT", "/api/view?cam=door", {"rotation": 90}, headers=ck)
        try:
            self.assertEqual((s, j["rotation"]), (200, 90))
            self.assertEqual(self.req("GET", "/api/view", headers=ck)[1]["rotation"], "auto")
            self.assertEqual(self.req("GET", "/api/state?cam=door", headers=ck)[1]["view"]["rotation"], 90)
        finally:
            self.req("PUT", "/api/view?cam=door", {"rotation": "auto"}, headers=ck)

    def test_hub_merges_detection(self):
        before = self.req("GET", "/hub/status")[1]
        self.fakes[1].detect("motion")
        self.assertTrue(wait_for(lambda: self.req("GET", "/hub/status")[1]["motion_seq"] > before["motion_seq"]))
        hub = self.req("GET", "/hub/status")[1]
        self.assertEqual(hub["motion"], "active")
        self.assertTrue(hub["camera_ok"])
        r = self.app.state.recent[0]
        self.assertEqual(r["cam"], "door")
        self.assertTrue(r["event_id"].startswith("door:"))
        # 다른 공기계의 같은 이벤트 번호는 따로 센다
        n = hub["motion_seq"]
        eid = r["event_id"].split(":", 1)[1]
        self.app.state.report_detection("motion", eid, 0)
        time.sleep(0.2)
        self.assertEqual(self.req("GET", "/hub/status")[1]["motion_seq"], n + 1)

    def test_detection_per_camera(self):
        """영상 위 감지 배지: cams[].motion·sound 는 감지한 공기계에만. 손님도 같은 값(사용자 결정 2026-12-30), 허브 응답 모양은 그대로"""
        with self.app.state.lock:
            self.app.state.cam_det.clear()   # 다른 시험의 감지(유지 시간 30초)를 지운다
        ck = self.login()
        cams = lambda: {c["id"]: (c["motion"], c["sound"]) for c in self.req("GET", "/api/state", headers=ck)[1]["cams"]}
        self.assertEqual(cams(), {"living": (False, False), "door": (False, False)})
        self.fakes[1].detect("sound")
        self.assertTrue(wait_for(lambda: cams()["door"] == (False, True)))
        self.assertEqual(cams()["living"], (False, False))                                  # 감지 안 한 공기계는 꺼짐
        # cam=door 로 읽어도 cams 는 같다(공기계마다의 값)
        j = self.req("GET", "/api/state?cam=door", headers=ck)[1]
        self.assertEqual({c["id"]: c["sound"] for c in j["cams"]}, {"living": False, "door": True})
        hub = self.req("GET", "/hub/status")[1]
        self.assertEqual(set(hub), {"ok", "motion", "motion_seq", "sound", "sound_seq", "call_enabled",
                                    "call_allow_remaining_s", "camera_ok", "rtsp", "nonce", "tag", "wait_s"})
        self.assertEqual((hub["sound"], hub["motion"] in ("active", "inactive")), ("detected", True))   # 합친 값, 뜻 그대로
        g = self.req("GET", "/api/state", headers=self.login_guest())[1]
        # 손님: 지금의 움직임·소리(배지)만 본다(사용자 결정 2026-12-30). 녹화 중(rec)·감지 기록·합친 감지 값은 계속 없음
        for c in g["cams"]:
            self.assertEqual(set(c), {"id", "name", "ok", "rot", "flip_h", "flip_v", "motion", "sound"})
        self.assertEqual({c["id"]: c["sound"] for c in g["cams"]}, {"living": False, "door": True})
        for k in ("motion", "sound", "motion_seq", "sound_seq", "recent"):
            self.assertNotIn(k, g)

    def test_call_accept_per_camera(self):
        ck = self.login()
        self.app.state.set_call_enabled(True)
        try:
            self.assertTrue(wait_for(lambda: all(f.call_enabled for f in self.fakes)))
            s, _, _ = self.req("PUT", "/api/config?cam=door", {"call_accept": False}, headers=ck)
            self.assertEqual(s, 200)
            # 통화 받기를 끈 공기계에는 허용 창이 열려 있어도 꺼짐을 보낸다
            self.assertTrue(wait_for(lambda: not self.fakes[1].call_enabled))
            self.assertTrue(self.fakes[0].call_enabled)
            s, j, _ = self.req("POST", "/api/call/offer?cam=door", {"sdp": "v=0\r\n"}, headers=ck)
            self.assertEqual((s, j.get("code")), (403, "call_not_accepted"))
            st = self.req("GET", "/api/state?cam=door", headers=ck)[1]
            self.assertFalse(st["call_ok"])
            self.assertEqual([c["call_accept"] for c in st["cams"]], [True, False])
            self.req("PUT", "/api/config?cam=door", {"call_accept": True}, headers=ck)
            self.assertTrue(wait_for(lambda: self.fakes[1].call_enabled))
        finally:
            self.req("PUT", "/api/config?cam=door", {"call_accept": True}, headers=ck)
            self.app.state.set_call_enabled(False)

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_live_per_camera(self):
        ck = self.login()
        got = {}

        def watch(cam):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            c.request("GET", f"/api/live?q=lq&cam={cam}", headers=ck)
            r = c.getresponse()
            got[cam] = (r.status, r.read(100_000))
            c.close()
        ts = [threading.Thread(target=watch, args=(n,)) for n in ("living", "door")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        for cam in ("living", "door"):
            self.assertEqual(got[cam][0], 200)
            self.assertEqual(got[cam][1][4:8], b"ftyp")
        # 공기계마다 중계가 따로 붙었다
        self.assertTrue(self.app.units["door"].live["lq"].connected or self.app.units["door"].live["lq"].thread)
        self.assertIsNot(self.app.units["door"].live["lq"], self.app.live["lq"])
        ls = [x for x in self.app.audit.recent(200) if x["ev"] == "live_start"]
        self.assertLessEqual({"-", "door"}, {x.get("cam") or "-" for x in ls})

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_live_agg(self):
        """조각 모아 쓰기(agg): 데이터는 그대로 오고, 한 번에 쓰는 크기가 커진다."""
        ck = self.login()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("GET", "/api/live?q=lq&cam=door&agg=300", headers=ck)
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        data, t0 = b"", time.monotonic()
        while len(data) < 60_000 and time.monotonic() - t0 < 10:
            data += r.read1(65536)
        c.close()
        self.assertEqual(data[4:8], b"ftyp")
        self.assertGreaterEqual(len(data), 60_000)


class RoiFollowTest(unittest.TestCase):
    """줌을 바꾸면 호흡 측정 영역(breath_roi)을 같은 자리로 옮긴다(RPi, 공기계마다 따로 기억, 다시 시작해도 유지)."""

    @classmethod
    def setUpClass(cls):
        # 다시 시작 시험의 두 번째 App 이 감사 로그를 늦게 다시 열 수 있어(Windows 는 열린 파일을 못 지움) 정리 실패는 무시한다
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        urls, cls.fakes = [], []
        for i, tok in enumerate((CAM_TOKEN, "e" * 32)):
            fake = camsim.FakeCamera(6, Path(cls.tmp.name) / f"cam{i}", FFMPEG)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(fake, tok))
            srv.daemon_threads = True
            urls.append(f"http://127.0.0.1:{start(srv)}")
            cls.fakes.append(fake)
        cams = [CameraConfig("a", "", urls[0], CAM_TOKEN), CameraConfig("b", "", urls[1], "e" * 32)]
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=PW_HASH, admin_password_hash=ADMIN_HASH,
                         hub_allow=["127.0.0.1"], hub_token=HUB_TOKEN, camera_token=CAM_TOKEN,
                         camera_base_url=urls[0], cameras=cams, state_dir=str(Path(cls.tmp.name) / "state"))
        cls.app = App(cls.cfg)
        cls.port = start(make_server(cls.app))

    @classmethod
    def tearDownClass(cls):
        cls.app.audit.close()   # 감사 로그 파일을 닫아야 임시 폴더를 지울 수 있다(Windows)

    req = ServerTest.req
    login = ServerTest.login
    login_guest = ServerTest.login_guest

    def setUp(self):
        self.ck = self.login()
        self.js = {**self.ck, "Content-Type": "application/json"}
        for cam in ("a", "b"):
            self.put({"lens_id": "", "zoom": 1.0, "breath_roi": None}, cam)

    def put(self, body, cam="a", ver=True):
        if ver:
            body = {"version": self.req("GET", f"/api/config?cam={cam}", headers=self.ck)[1]["version"], **body}
        return self.req("PUT", f"/api/config?cam={cam}", body, self.js)

    def cfg_of(self, cam="a"):
        return self.req("GET", f"/api/config?cam={cam}", headers=self.ck)[1]

    def redraw(self, cam="a", ck=None):
        return self.req("GET", f"/api/state?cam={cam}", headers=ck or self.ck)[1].get("roi_follow", "(없음)")

    def close(self, a, b):
        self.assertEqual(len(a), 4)
        for x, y in zip(a, b):
            self.assertAlmostEqual(x, y, places=6, msg=f"{a} != {b}")

    def test_zoom_moves_and_restores(self):
        R = [0.05, 0.1, 0.3, 0.3]
        self.assertEqual(self.put({"breath_roi": R})[0], 200)
        s, j, _ = self.put({"zoom": 1.5})
        self.assertEqual((s, j["zoom"], j["roi_follow"]), (200, 1.5, {"result": "moved", "reason": None}))
        self.close(j["breath_roi"], [0, 0, 0.275, 0.35])          # 한 요청으로 줌과 영역이 함께 바뀜
        self.close(self.cfg_of()["breath_roi"], [0, 0, 0.275, 0.35])
        s, j, _ = self.put({"zoom": 1.0})
        self.assertEqual(j["breath_roi"], R)                       # 잘린 부분까지 처음 영역
        # 1 → 2 → 1.5: 늘 그린 영역에서 계산
        self.put({"breath_roi": [0.1, 0.4, 0.2, 0.2]})
        self.put({"zoom": 2.0})
        s, j, _ = self.put({"zoom": 1.5})
        self.close(j["breath_roi"], [0, 0.35, 0.2, 0.3])
        ev = [x for x in self.app.audit.recent(50) if x["ev"] == "config_change" and x.get("roi_follow")]
        self.assertEqual(ev[-1]["roi_follow"], "moved")
        self.assertIn("breath_roi", ev[-1]["keys"])                # 자동으로 넣은 영역도 기록에 남김
        # 다른 설정만 바꾸면 그대로, 응답에 roi_follow 없음
        s, j, _ = self.put({"pre_buffer_s": 6})
        self.assertNotIn("roi_follow", j)
        self.close(j["breath_roi"], [0, 0.35, 0.2, 0.3])
        self.put({"pre_buffer_s": 5})

    def test_too_small_and_guest(self):
        R = [0.1, 0.4, 0.2, 0.2]
        self.put({"breath_roi": R})
        s, j, _ = self.put({"zoom": 2.4})
        self.assertEqual((s, j["zoom"], j["breath_roi"]), (200, 2.4, None))   # 줌은 바뀌고 영역은 비움(억지로 안 만듦)
        self.assertEqual(j["roi_follow"], {"result": "redraw", "reason": "too_small"})
        self.assertEqual(self.redraw(), {"redraw": "too_small"})
        self.assertEqual(self.redraw(ck=self.login_guest()), "(없음)")       # 손님에게는 새로 보이는 것 없음
        self.put({"zoom": 4.0})
        self.assertEqual(self.redraw(), {"redraw": "outside"})
        s, j, _ = self.put({"zoom": 1.0})
        self.assertEqual((j["breath_roi"], j["roi_follow"]["result"]), (R, "moved"))   # 기준 줌으로 돌아오면 복원
        self.assertEqual(self.redraw(), {"redraw": None})
        # 다시 그리면 안내가 사라지고 그 영역이 기준
        self.put({"zoom": 2.4})
        self.put({"breath_roi": [0.3, 0.3, 0.3, 0.3]})
        self.assertEqual(self.redraw(), {"redraw": None})
        s, j, _ = self.put({"zoom": 1.2})
        self.close(j["breath_roi"], [0.4, 0.4, 0.15, 0.15])

    def test_no_roi_and_lens(self):
        s, j, _ = self.put({"zoom": 2.0})
        self.assertEqual((s, j["breath_roi"]), (200, None))
        self.assertNotIn("roi_follow", j)                           # 영역이 없으면 아무것도 안 함
        self.put({"zoom": 1.0})
        R = [0.3, 0.3, 0.2, 0.2]
        self.put({"breath_roi": R})
        s, j, _ = self.put({"lens_id": "cam-2"})                     # 렌즈를 바꾸면 옮기지 않고 다시 그리라고
        self.assertEqual((s, j["lens_id"], j["breath_roi"]), (200, "cam-2", None))
        self.assertEqual(j["roi_follow"], {"result": "redraw", "reason": "lens"})
        s, j, _ = self.put({"lens_id": "", "zoom": 1.0})
        self.assertEqual(j["breath_roi"], R)

    def test_camera_rejects_or_clamps(self):
        R = [0.45, 0.45, 0.05, 0.05]
        self.put({"breath_roi": R})
        # 범위 밖 줌(기본 렌즈 8배까지): 공기계가 거절하면 아무것도 안 바뀌고 기억도 그대로
        s, j, _ = self.put({"zoom": 9.0})
        self.assertEqual((s, j.get("code")), (400, "out_of_range:zoom"))
        c = self.cfg_of()
        self.assertEqual((c["zoom"], c["breath_roi"]), (1.0, R))
        # 버전이 엇갈리면 409, 아무것도 안 바뀜
        s, _, _ = self.req("PUT", "/api/config?cam=a", {"version": c["version"] - 1, "zoom": 2.0}, self.js)
        self.assertEqual(s, 409)
        self.assertEqual(self.cfg_of()["breath_roi"], R)
        # 잘라 받는 공기계(시험용): 받아들인 8배로 다시 계산해 영역만 한 번 더 보낸다
        camsim.ZOOM_CLAMP = True
        try:
            s, j, _ = self.put({"zoom": 9.0})
        finally:
            camsim.ZOOM_CLAMP = False
        self.assertEqual((s, j["zoom"]), (200, 8.0))
        self.close(j["breath_roi"], [0.1, 0.1, 0.4, 0.4])            # 9배 값 [0.05, 0.05, 0.45, 0.45] 이 아님
        self.close(self.cfg_of()["breath_roi"], [0.1, 0.1, 0.4, 0.4])
        s, j, _ = self.put({"zoom": 1.0})
        self.assertEqual(j["breath_roi"], R)

    def test_per_cam_and_restart(self):
        self.put({"breath_roi": [0.05, 0.1, 0.3, 0.3]}, "a")
        self.put({"breath_roi": [0.6, 0.6, 0.3, 0.3]}, "b")
        self.put({"zoom": 1.5}, "a")
        self.assertEqual(self.cfg_of("b")["breath_roi"], [0.6, 0.6, 0.3, 0.3])   # 다른 공기계는 그대로
        self.put({"zoom": 2.0}, "b")
        state = Path(self.cfg.state_dir)
        self.assertTrue((state / "roi_follow.json").exists() and (state / "roi_follow-b.json").exists())
        # RPi 다시 시작: 같은 state_dir 로 새 App. 기억이 남아 잘린 부분까지 돌아온다
        app2 = App(self.cfg)
        port2 = start(make_server(app2))
        try:
            old = self.port
            self.port = port2
            ck = self.login()
            self.ck, self.js = ck, {**ck, "Content-Type": "application/json"}
            s, j, _ = self.put({"zoom": 1.0}, "a")
            self.assertEqual(j["breath_roi"], [0.05, 0.1, 0.3, 0.3])
            s, j, _ = self.put({"zoom": 1.0}, "b")
            self.assertEqual(j["breath_roi"], [0.6, 0.6, 0.3, 0.3])
        finally:
            self.port = old
        # 공기계 값이 마지막으로 보낸 값과 다르면(다른 곳에서 바꿈) 기억을 버리고 지금 값 기준
        self.fakes[0].config["breath_roi"] = [0.4, 0.4, 0.2, 0.2]
        self.ck = self.login()
        self.js = {**self.ck, "Content-Type": "application/json"}
        s, j, _ = self.put({"zoom": 2.0}, "a")
        self.close(j["breath_roi"], [0.3, 0.3, 0.4, 0.4])            # 기억(그린 영역)이 아니라 공기계의 지금 값을 2배
        app2.audit.close()


class RoiFollowViewTest(unittest.TestCase):
    """옮긴 영역이 회전·반전 화면에서도 같은 자리(그린 영역을 보이는 화면 가운데 기준으로 k배 한 자리)에 그려지는지.
    웹은 영역을 회전 전 분석 좌표 그대로 frameToView 로 그린다(app.js)."""

    def test_display_position(self):
        from homecam.roifollow import scale_roi
        node = __import__("shutil").which("node")
        if not node:
            self.skipTest("node 없음")
        from tests.test_web_view import app_src   # 나눈 화면 코드(app-*.js)를 index.html 순서로 이은 것
        src = app_src()
        import re as _re
        fn = _re.search(r"^function frameToView\(x, y, v\) \{.*?^\}\n", src, _re.S | _re.M).group(0)
        R, k = [0.3, 0.35, 0.2, 0.25], 1.5
        M = scale_roi(R, k)[0]
        cases = [{"rot": r, "fx": fx, "fy": fy} for r in (0, 90, 180, 270) for fx in (1, -1) for fy in (1, -1)]
        script = fn + """
const cs = JSON.parse(require("fs").readFileSync(0, "utf8"));
const corners = (r) => [[r[0], r[1]], [r[0] + r[2], r[1]], [r[0], r[1] + r[3]], [r[0] + r[2], r[1] + r[3]]];
console.log(JSON.stringify(cs.c.map((c) => {
  const v = { W: 400, H: 700, vw: 720, vh: 480, ...c };
  return [corners(cs.R).map(([x, y]) => frameToView(x, y, v)), corners(cs.M).map(([x, y]) => frameToView(x, y, v))];
})));"""
        r = __import__("subprocess").run([node, "-e", script], input=json.dumps({"c": cases, "R": R, "M": M}),
                                         capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        for c, (orig, moved) in zip(cases, json.loads(r.stdout)):
            for a, b in zip(orig, moved):
                self.assertAlmostEqual(b["dx"], a["dx"] * k, places=6, msg=c)
                self.assertAlmostEqual(b["dy"], a["dy"] * k, places=6, msg=c)


if __name__ == "__main__":
    unittest.main()
