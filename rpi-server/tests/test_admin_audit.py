"""관리자 조작 감사 기록 보강 시험: 바뀐 값(허용 목록), 비밀값 안 나감, 거절된 변경, 이전 값 모름, 기기 이름,
줄 길이·제어 문자, 손님·허브·일반 로그로 안 나감, 옛 기록 줄이 화면에서 그대로 보임."""

import http.client
import json
import logging
import re
import shutil
import subprocess
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam.config import Config
from homecam.handlers import settings
from homecam.server import App, Handler, make_server
from tests.test_server import ADMIN_HASH, ADMIN_PW, CAM_TOKEN, FFMPEG, HUB_TOKEN, PW_HASH, camsim, start, wait_for

NODE = shutil.which("node")
WEB = Path(__file__).resolve().parent.parent / "homecam" / "web"
UA = "AuditUA-test/1.0"
SECRET = "s3cret-value-zz"


class AdminAuditTest(unittest.TestCase):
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
        logging.getLogger("homecam").setLevel(logging.DEBUG)
        cls.admin = cls.login(True)
        cls.guest = cls.login(False)

    @classmethod
    def tearDownClass(cls):
        logging.getLogger("homecam").removeHandler(cls.grab)
        logging.getLogger("homecam").setLevel(cls.old_level)
        camsim.ZOOM_CLAMP = False
        cls.app.stop()
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        self.admin = self.login(True)   # 시험마다 새 세션(거절 기록은 세션마다 1분에 한 번이라 섞이지 않게)

    @classmethod
    def raw(cls, method, path, body=None, cookie=None, headers=None, data=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=15)
        h = {"Origin": f"http://127.0.0.1:{cls.port}", "User-Agent": UA} if method in ("POST", "PUT", "DELETE") else {}
        h.update(headers or {})
        if cookie:
            h["Cookie"] = cookie
        if body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            h["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw), r
        except ValueError:
            return r.status, raw, r

    @classmethod
    def login(cls, admin):
        s, _, r = cls.raw("POST", "/api/login", {"password": "pw-for-test"})
        ck = r.getheader("Set-Cookie").split(";")[0]
        if admin:
            s, _, r = cls.raw("POST", "/api/elevate", {"password": ADMIN_PW}, ck)
            assert s == 200
            ck = r.getheader("Set-Cookie").split(";")[0]
        return ck

    def put(self, body, **kw):
        """설정 바꾸기. 감사 기록은 응답 뒤에 남으므로 새 줄이 생길 때까지 기다린다(다음 비교와 섞이지 않게)"""
        n0 = len(self.evs("config_change"))
        out = self.raw("PUT", "/api/config", body, self.admin, **kw)
        self.assertTrue(wait_for(lambda: len(self.evs("config_change")) > n0))
        return out

    def view(self, body):
        n0 = len(self.evs("view_change"))
        out = self.raw("PUT", "/api/view", body, self.admin)
        self.assertTrue(wait_for(lambda: len(self.evs("view_change")) > n0))
        return out

    def last(self, ev, n0):
        self.assertTrue(wait_for(lambda: len(self.evs(ev)) > n0), ev)
        return self.evs(ev)[0]

    def evs(self, ev):
        return [x for x in self.app.audit.recent(500) if x.get("ev") == ev]

    def cfg_now(self):
        return self.raw("GET", "/api/config", cookie=self.admin)[1]

    def test_values_and_device(self):
        self.put({"zoom": 1.0, "record_audio": True})
        n0 = len(self.evs("config_change"))
        s, _, _ = self.put({"zoom": 1.5, "record_audio": True, "pre_buffer_s": self.cfg_now()["pre_buffer_s"]})
        self.assertEqual(s, 200)
        a = self.last("config_change", n0)
        self.assertEqual(a["changes"], {"zoom": [1.0, 1.5]})   # 실제로 바뀐 것만(같은 값은 뺌)
        self.assertEqual((a["result"], a["cam"], a["cam_name"], a["ua"], a["ip"], a["role"]),
                         (200, "cam1", self.app.primary.name, UA, "127.0.0.1", "admin"))
        self.assertNotIn("before_unknown", a)
        # 새 값은 공기계가 받아들인 값(범위로 잘라 받는 앱)
        camsim.ZOOM_CLAMP = True
        try:
            n0 = len(self.evs("config_change"))
            self.put({"zoom": 9.5})   # 렌즈 최대 8배: 잘라 받음
            got = self.cfg_now()["zoom"]
            self.assertEqual((got, self.last("config_change", n0)["changes"]["zoom"]), (8.0, [1.5, 8.0]))
        finally:
            camsim.ZOOM_CLAMP = False
        # 화면 회전·반전: 이전 → 새
        self.view({"rotation": 0, "flip_h": False})
        n0 = len(self.evs("view_change"))
        self.view({"rotation": 90, "flip_h": False})
        v = self.last("view_change", n0)
        self.assertEqual((v["changes"], v["cam_name"], v["ua"]), ({"rotation": [0, 90]}, self.app.primary.name, UA))

    def test_secrets_and_unknown_keys(self):
        self.logs.clear()
        n0 = len(self.evs("config_change"))
        s, j, _ = self.put({"rtsp_password": SECRET, "api_token": SECRET, "new_field": SECRET, "Bad Key\n": SECRET})
        self.assertEqual(s, 400)                                         # 공기계가 모르는 항목은 거절
        a = self.last("config_change", n0)
        self.assertEqual(a["changes"], {"rtsp_password": "***", "api_token": "***", "new_field": "***", "other": "***"})
        self.assertEqual(a["keys"], ["api_token", "new_field", "other", "rtsp_password"])
        self.assertEqual(a["result"], 400)
        files = "".join(p.read_text(encoding="utf-8") for p in (self.state_dir / "audit").glob("*.jsonl"))
        for text in (json.dumps(self.app.audit.recent(500)), files, "\n".join(self.logs)):
            self.assertNotIn(SECRET, text)
            self.assertNotIn("Bad Key", text)
        self.assertEqual(settings.config_changes({"zoom": 1}, {"zoom": 2, "hub_token": "x"}),
                         {"zoom": [1, 2], "hub_token": "***"})

    def test_rejected_change(self):
        before = self.cfg_now()
        n0 = len(self.evs("config_change"))
        s, j, _ = self.put({"night_on_lux": 50, "night_off_lux": 10})   # 켜는 밝기가 더 큼: 공기계가 거절
        self.assertEqual((s, j.get("code")), (400, "night_lux_order"))
        a = self.last("config_change", n0)
        self.assertEqual(a["result"], 400)
        self.assertEqual(a["changes"]["night_on_lux"], [before["night_on_lux"], 50])   # 하려던 값
        self.assertEqual(self.cfg_now()["night_on_lux"], before["night_on_lux"])       # 바뀌지 않음
        n0 = len(self.evs("config_change"))
        self.assertEqual(self.put(None, data=b"{not json")[0], 400)
        self.assertEqual(self.last("config_change", n0)["result"], "bad_body")
        n0 = len(self.evs("view_change"))
        self.view({"rotation": 45})
        v = self.last("view_change", n0)
        self.assertEqual((v["result"], v["keys"]), (400, ["rotation"]))
        self.assertNotIn("changes", v)

    def test_before_unknown(self):
        old = Handler.config_now
        Handler.config_now = lambda self: None   # 바꾸기 전 설정을 읽지 못함
        try:
            n0 = len(self.evs("config_change"))
            self.put({"sound_min_ms": 700})
            a = self.last("config_change", n0)
        finally:
            Handler.config_now = old
        self.assertEqual((a["changes"]["sound_min_ms"], a["before_unknown"]), ([None, 700], True))

    def test_line_length_and_control_chars(self):
        long = "가\n\x1b" * 30   # 값 하나 90자(본문 64KB 한도 안)
        body = {k: long for k in sorted(settings.CONFIG_LOG_VALUES)}
        body.update({f"x{i}_{'y' * 50}": long for i in range(60)})
        n0 = len(self.evs("config_change"))
        self.put(body)
        a = self.last("config_change", n0)
        line = json.dumps(a, ensure_ascii=False)
        self.assertLess(len(line.encode()), 12000, len(line))         # 항목 40개·값 60자로 잘림
        self.assertLessEqual(len(a["changes"]), 41)
        self.assertFalse(re.search(r"[\x00-\x1f\x7f]", "".join(str(v) for v in a["changes"].values())))
        last = sorted((self.state_dir / "audit").glob("*.jsonl"))[-1].read_text(encoding="utf-8").splitlines()
        self.assertTrue(all(json.loads(x) for x in last))               # 한 줄에 하나, 모두 읽힘
        self.assertEqual(self.raw("GET", "/api/audit?limit=1&verify=1", cookie=self.admin)[1]["chain"]["ok"], True)

    def test_not_to_guest_hub_or_log(self):
        self.logs.clear()
        self.put({"zoom": 1.25})
        self.assertEqual(self.raw("GET", "/api/audit", cookie=self.guest)[0], 403)
        hub = self.raw("GET", "/hub/status", headers={"X-Hub-Token": HUB_TOKEN})[1]
        guest = self.raw("GET", "/api/state", cookie=self.guest)[1]
        for text in (json.dumps(hub), json.dumps(guest), "\n".join(self.logs)):
            self.assertNotIn(UA, text)
            self.assertNotIn("config_change", text)

    def test_guest_path_variation_one_line(self):
        """AUD-01: 손님이 경로를 바꿔 가며 관리자 경로를 되풀이해도 (세션, 메서드)마다 10분에 한 줄. 경로는 첫 줄에만"""
        g = self.login(False)
        n0 = len(self.evs("role_denied"))
        for i in range(50):
            self.assertEqual(self.raw("GET", f"/api/config/{i}", cookie=g)[0], 403)
        wait_for(lambda: len(self.evs("role_denied")) > n0)
        got = self.evs("role_denied")[:len(self.evs("role_denied")) - n0]
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["path"], "/api/config/0")
        self.assertEqual(self.raw("POST", "/api/config/x", {}, g)[0], 403)   # 메서드가 다르면 따로 한 줄
        self.assertTrue(wait_for(lambda: len(self.evs("role_denied")) - n0 == 2))

    def test_admin_rejects_throttled_successes_kept(self):
        """AUD-02: 관리자의 거절은 (세션, 사건, 결과)마다 1분에 한 번 + 막은 수. 성공한 변경은 모두 남김"""
        ck = self.login(True)
        n0 = len(self.evs("config_change"))
        for _ in range(20):
            self.assertEqual(self.raw("PUT", "/api/config", cookie=ck, data=b"{bad")[0], 400)
        wait_for(lambda: len(self.evs("config_change")) > n0)
        import time
        time.sleep(0.3)
        self.assertEqual(len(self.evs("config_change")) - n0, 1)
        self.app.audit.clock = (lambda base=self.app.audit.clock: (lambda: base() + 61))()   # 1분 뒤
        try:
            self.raw("PUT", "/api/config", cookie=ck, data=b"{bad")
            self.assertTrue(wait_for(lambda: len(self.evs("config_change")) - n0 == 2))
            self.assertEqual(self.evs("config_change")[0]["skipped"], 19)
        finally:
            self.app.audit.clock = __import__("time").time
        n1 = len(self.evs("config_change"))
        for z in (1.1, 1.2, 1.3):
            self.raw("PUT", "/api/config", {"zoom": z}, ck)
        self.assertTrue(wait_for(lambda: len(self.evs("config_change")) - n1 == 3))
        self.assertEqual([x["result"] for x in self.evs("config_change")[:3]], [200, 200, 200])

    def test_missing_audits_filled(self):
        """빠졌던 관리자 명령: 기록 멈춤, 영상통화 거절, 기록 시작 거절"""
        for ev, m, p, b in (("breath_rec_stop", "POST", "/api/breath/rec/stop", {}),
                            ("call_start", "POST", "/api/call/offer", {"sdp": 1}),
                            ("breath_rec_start", "POST", "/api/breath/rec/start", {"max_s": 5})):
            n0 = len(self.evs(ev))
            self.raw(m, p, b, self.admin)
            a = self.last(ev, n0)
            self.assertEqual((a["cam"], a["ua"]), ("cam1", UA), ev)
            self.assertIn("result", a)


@unittest.skipUnless(NODE, "node 가 없음")
class AuditScreenTest(unittest.TestCase):
    """상태 탭 기록 한 줄(app-audit.js 의 auditDetail·auditCam·AUDIT_GROUP). DOM 없이 node 로"""

    def run_js(self, cases):
        src = (WEB / "app-audit.js").read_text(encoding="utf-8")
        a, b = src.index("const AUDIT_TEXT"), src.index("let auditItems")
        script = ("const fmtDay = () => '오늘', fmtTime = () => '12:00', fmtAgo = () => '', START_REASON = {};\n"
                  + src[a:b] + "\nconst run = (cs) => cs.map((it) => [auditDetail(it), auditCam(it), "
                  "AUDIT_GROUP.admin(it.ev, it), ownName(AUDIT_TEXT, it.ev) || it.ev]);\n"
                  "const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
                  "process.stdout.write(JSON.stringify(run(cases)));")
        r = subprocess.run([NODE, "-e", script], input=json.dumps(cases), capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        return json.loads(r.stdout)

    def test_lines(self):
        out = self.run_js([
            {"ev": "config_change", "role": "admin", "changes": {"zoom": [1, 1.5], "record_audio": [True, False]},
             "result": 200, "cam": "cam2", "cam_name": "방"},
            {"ev": "config_change", "role": "admin", "changes": {"sound_min_ms": [None, 700]}, "before_unknown": True,
             "result": 200, "cam": "cam1", "cam_name": "cam1"},
            {"ev": "config_change", "role": "admin", "changes": {"hub_token": "***"}, "result": 400, "cam": "cam1"},
            {"ev": "config_change", "changes": {"pre_buffer_s": [6, 5]}, "result": 200},      # 옛 기록(기기·역할 없음)
            {"ev": "view_change", "rotation": 90, "flip_h": True, "flip_v": False},           # 옛 기록(바뀐 값 없음)
            {"ev": "view_change", "role": "admin", "rotation": 90, "flip_h": False, "flip_v": False,
             "changes": {"rotation": ["auto", 90]}, "result": 200, "cam": "cam1", "cam_name": "거실"},
            {"ev": "config_change", "role": "admin", "keys": [], "result": "bad_body", "cam": "cam1", "cam_name": "cam1"},
            {"ev": "admin_extend", "role": "admin", "result": "ok"},
            {"ev": "breath_rec_start", "role": "admin", "max_s": 600, "result": 200, "cam": "cam1", "cam_name": "cam1"},
            {"ev": "live_start", "role": "admin", "q": "lq"},
        ])
        self.assertEqual(out[0][:3], ["줌 1배 → 1.5배, 소리 녹음 켬 → 끔", "방(cam2)", True])
        self.assertEqual(out[1][0], "문턱을 넘는 시간 모름 → 700ms (이전 값을 읽지 못함)")
        self.assertEqual(out[2][0], "hub_token 바뀜 · 거절·실패(결과 400)")
        self.assertEqual(out[3][:3], ["감지 전 저장 6초 → 5초", "", True])
        self.assertEqual(out[4][0], "90° · 좌우 반전")                              # 옛 줄은 전처럼
        self.assertEqual(out[5][:2], ["화면 회전 자동 → 90°", "거실(cam1)"])
        self.assertEqual(out[6][0], "항목: - · 읽을 수 없는 요청")
        self.assertEqual(out[7][3], "관리자 시간 30분 연장")
        self.assertEqual(out[8][0], "최대 10분")
        self.assertEqual(out[8][3], "점 움직임 기록 시작")
        self.assertFalse(out[9][2])                                                 # 시청은 관리자 조작 보기에 없음

    def test_odd_names_and_skips(self):
        """AUD-04: constructor 같은 키 이름도 영문 그대로. 줄인 기록의 수와 하루 한도 생략 줄도 보임"""
        out = self.run_js([
            {"ev": "config_change", "role": "admin", "changes": {"constructor": [1, 2], "toString": "***"},
             "result": 200, "cam": "cam1"},
            {"ev": "config_change", "role": "admin", "keys": ["__proto__", "hasOwnProperty"], "result": 400,
             "skipped": 19, "cam": "cam1"},
            {"ev": "audit_skipped", "n": 321, "day_bytes": 123456},
            {"ev": "audit_pruned", "day": "2026-05-01", "why": "days"},
            {"ev": "constructor"},
        ])
        self.assertEqual(out[0][0], "constructor 1 → 2, toString 바뀜")
        self.assertEqual(out[1][0], "항목: __proto__, hasOwnProperty · 같은 일 19번 더(기록 줄임) · 거절·실패(결과 400)")
        self.assertEqual(out[2][0], "321줄 생략(하루 기록 한도)")
        self.assertEqual(out[3][0], "2026-05-01 파일 · 보관 기간 지남")
        self.assertNotIn("undefined", json.dumps(out, ensure_ascii=False))

    def test_text_content_only(self):
        src = (WEB / "app-audit.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", src)
        self.assertIn('<option value="admin">관리자 조작</option>', (WEB / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
