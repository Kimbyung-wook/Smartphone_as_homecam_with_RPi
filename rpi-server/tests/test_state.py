import threading
import time
import unittest

from homecam.state import CameraLink, CamState, State, caps_summary, hires_summary, noise_summary


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class BatteryTest(unittest.TestCase):
    """공기계 배터리(허브 rtsp.cams[]·관리자 cams[]): 끊겼거나 모르거나 범위 밖이면 둘 다 None"""

    def test_null_conditions(self):
        clk = Clock()
        cam = CameraLink(15, clk)
        cam.update({"battery_pct": 82, "plugged": False})
        self.assertEqual(cam.battery(), (None, None))          # 아직 연결 소식 없음
        cam.seen()
        self.assertEqual(cam.battery(), (82, False))
        for pct in (-1, 101, 82.5, True, "82", None):
            cam.update({"battery_pct": pct, "plugged": True})
            self.assertEqual(cam.battery(), (None, None), pct)
        for pct in (0, 100):
            cam.update({"battery_pct": pct, "plugged": True})
            self.assertEqual(cam.battery(), (pct, True))
        cam.update({"battery_pct": 50, "plugged": "yes"})
        self.assertEqual(cam.battery(), (50, None))             # 전원 연결 여부만 모름
        cam.update({"battery_pct": 50})
        self.assertEqual(cam.battery(), (50, None))             # 옛 앱(plugged 없음)
        cam.update({"battery_pct": 30, "plugged": False})
        clk.t += 16
        self.assertEqual(cam.battery(), (None, None))           # 끊김: 옛 값을 지금 값처럼 보내지 않는다


CAPS = {"hardware_level": "level_3", "max_proc_streams": 3, "analysis_size": [640, 480], "three_streams": True,
        "yuv_4_3": [{"size": [1280, 960], "min_frame_ms": 33.3, "fps30": True, "four_streams": True},
                    {"size": [1920, 1440], "min_frame_ms": 33.33, "fps30": None, "four_streams": False}],
        "query_ms": 777, "error": None}


HIRES = {"state": "active", "reason": None, "size": [1440, 1080], "scale": 2.25, "crop": [200, 96, 1040, 888],
         "remembered": ["960x720:config_failed"], "analysis_fps": 30.0, "lq_fps": 30.0, "scaled_frames": 103,
         "scale_ms_avg": 2.1, "scale_ms_max": 4.0, "breath_copy_kb": 902.0}
NOISE = {"source": "scaled", "frames": 100, "cell_diff_avg": 0.62, "cell_diff_p95": 1.9, "level_avg": 0.0}
# 칸마다 넣어 보는 이상한 값: 글자, 목록, dict, 아주 큰 수, 음수, 참거짓, 무한·NaN, 태그·줄바꿈 글자
BAD_VALUES = ["level_3", "<b>\n", [1, 2], [[1]], {"a": 1}, 10**30, -1, True, float("inf"), float("nan"), 1e308]


class HiresSummaryTest(unittest.TestCase):
    """분석 출력 키우기·움직임 평상시 로그 한 줄: 검증한 값만, 매번 바뀌는 값은 빼고, 어느 칸에 무엇이 와도 예외가 없다"""

    def test_normal(self):
        self.assertEqual(hires_summary(HIRES, [1440, 1080]), "상태 active · 크기 1440x1080 · 분석 1440x1080")
        self.assertEqual(hires_summary({**HIRES, "state": "fallback", "reason": "too_slow", "size": None}, [640, 480]),
                         "상태 fallback · 까닭 too_slow · 분석 640x480")
        # fps·시간·장 수·복사 크기·잘라 쓰는 곳이 바뀌어도 같은 줄(되풀이해 적지 않게)
        moved = {**HIRES, "analysis_fps": 29.1, "lq_fps": 29.9, "scaled_frames": 99, "scale_ms_avg": 3.3, "crop": [0, 0, 1, 1],
                 "breath_copy_kb": 1.0}
        self.assertEqual(hires_summary(moved, [1440, 1080]), hires_summary(HIRES, [1440, 1080]))
        self.assertEqual(noise_summary(NOISE), "출처 scaled · 100장 · 칸 차이 평균 0.62 · 95% 1.9 · 바뀐 칸 0%")
        for v in (None, [], "off", 3):
            self.assertIsNone(hires_summary(v))
            self.assertIsNone(noise_summary(v))
        huge = noise_summary({k: 10 ** 400 for k in NOISE})   # float 로 못 바꾸는 큰 정수(JSON 으로 올 수 있음)
        self.assertEqual(huge, "출처 ? · ?장 · 칸 차이 평균 ? · 95% ? · 바뀐 칸 ?%")

    def test_bad_every_field(self):
        for base, fn in ((HIRES, lambda h: hires_summary(h, [640, 480])), (NOISE, noise_summary)):
            for k in base:
                for bad in BAD_VALUES:
                    with self.subTest(k=k, bad=repr(bad)[:20]):
                        line = fn({**base, k: bad})
                        self.assertIsInstance(line, str)
                        self.assertNotIn("<", line); self.assertNotIn("\n", line); self.assertNotIn("inf", line)
                        self.assertLess(len(line), 200)
        for bad in [b for b in BAD_VALUES if b != [1, 2]] + [[1, 2.5], [0, 480], [640]]:   # [1, 2] 는 맞는 크기(1x2)
            with self.subTest(analysis_size=repr(bad)[:20]):
                self.assertTrue(hires_summary(HIRES, bad).endswith("분석 ?"))
        self.assertEqual(hires_summary({"state": "<x>", "reason": ["a"], "size": [1e9, 1]}), "상태 ? · 까닭 ? · 크기 ?")
        self.assertEqual(hires_summary({"state": "new_state"}), "상태 new_state")    # 모르는 이름은 모양이 맞으면 그대로


class CapsSummaryTest(unittest.TestCase):
    """카메라 능력 로그 한 줄(camera_caps): 정해진 키만 검증해 적고, query_ms 는 넣지 않으며, 목록은 10개까지"""

    def test_normal_and_query_ms(self):
        line = caps_summary(CAPS)
        self.assertEqual(line, "수준 level_3 · 처리 스트림 3 · 분석 640x480 · 셋 구성 예 · 4:3 YUV 2개: "
                               "1280x960(33.3ms, 30fps 예, 넷째 예), 1920x1440(33.3ms, 30fps 모름, 넷째 아니오)")
        self.assertEqual(caps_summary({**CAPS, "query_ms": 999}), line)            # 조회 시간만 다르면 같은 줄
        self.assertNotIn("777", line)

    def test_null_and_bad(self):
        for v in (None, [], "level_3", 3):
            self.assertIsNone(caps_summary(v))
        self.assertEqual(caps_summary({}), "수준 ? · 처리 스트림 모름 · 분석 모름 · 셋 구성 모름 · 4:3 YUV 모름")   # 키가 빠진 값
        bad = caps_summary({"hardware_level": "<script>", "max_proc_streams": True, "analysis_size": [640, "480"],
                            "three_streams": "yes", "yuv_4_3": [{"size": [1280, 960.5]}, "x", {"size": [10**30, 1]}],
                            "error": "IllegalState\nlog injection"})
        self.assertEqual(bad, "수준 ? · 처리 스트림 모름 · 분석 모름 · 셋 구성 모름 · 4:3 YUV 3개: ?, ?, ? · 조회 실패 ?")
        self.assertEqual(caps_summary({"hardware_level": "17", "error": "CameraAccessException"}).split(" · ")[0], "수준 17")
        self.assertIn("조회 실패 CameraAccessException", caps_summary({"error": "CameraAccessException"}))
        for v in ([], {}, [1], 3, True, None):   # 목록·dict 는 set 비교에서 TypeError 가 나던 값
            self.assertEqual(caps_summary({"hardware_level": v, "max_proc_streams": v, "analysis_size": v, "yuv_4_3": [{"size": v, "min_frame_ms": v}],
                                           "error": v}).split(" · ")[0], "수준 ?")

    def test_huge_list(self):
        many = {**CAPS, "yuv_4_3": [{"size": [640 + i, 480], "min_frame_ms": 33.3, "fps30": True, "four_streams": None} for i in range(5000)]}
        line = caps_summary(many)
        self.assertIn("4:3 YUV 5000개:", line)
        self.assertEqual(line.count("넷째 모름"), 10)
        self.assertTrue(line.endswith(" 외 4990개"))
        self.assertLess(len(line), 700)


class OnlineTagTest(unittest.TestCase):
    """공기계마다의 연결(rtsp.cams[].online = CameraLink.ok())과 긴 조회 tag: online 이 바뀌면 tag 가 바뀌고,
    짧은 끊김(offline_after_s 안)과 배터리에는 안 바뀐다"""

    def setUp(self):
        self.clk = Clock()
        self.st = State(hold_s=30, offline_after_s=15, clock=self.clk, wall=lambda: 1.7e9)
        self.b = CamState(self.st, "b", 15)
        self.tag = lambda: self.st.hub_status()["tag"]
        self.online = lambda: (self.st.camera.ok(), self.b.camera.ok())

    def test_null_then_false_without_contact(self):
        t0 = self.tag()
        self.assertEqual(self.online(), (None, None))           # 막 켜짐: 모름
        self.clk.t += 14.9
        self.assertEqual((self.online(), self.tag()), ((None, None), t0))
        self.clk.t += 0.2                                        # 켜진 뒤 15초 넘게 소식 없음: null 로 남지 않음
        self.assertEqual(self.online(), (False, False))
        self.assertNotEqual(self.tag(), t0)

    def test_short_gap_and_battery_keep_tag(self):
        self.st.camera.seen(); self.b.camera.seen()
        t0 = self.tag()
        self.clk.t += 14                                         # heartbeat 두 번 빠짐(5초 주기): 아직 연결
        self.st.camera.seen(); self.b.camera.seen()
        self.assertEqual((self.online(), self.tag()), ((True, True), t0))
        self.st.camera.update({"battery_pct": 50, "plugged": True})
        self.b.camera.update({"battery_pct": 10, "plugged": False})
        self.assertEqual(self.tag(), t0)                         # 배터리는 tag 에 없음
        self.clk.t += 15                                         # 마지막 소식 뒤 딱 15초: 아직 연결
        self.assertEqual((self.online(), self.tag()), ((True, True), t0))
        self.clk.t += 0.01                                       # 15초를 넘음: 끊김
        self.assertEqual(self.online(), (False, False))
        self.assertNotEqual(self.tag(), t0)

    def test_one_cam_drops_others_kept(self):
        """한 대가 이미 끊긴 채 다른 한 대가 끊겨도(camera_ok 는 false 그대로) tag 가 바뀐다. 끊기지 않은 쪽 값은 그대로"""
        self.st.camera.seen(); self.b.camera.seen()
        self.clk.t += 10
        self.b.camera.seen()
        self.clk.t += 6                                          # 첫 공기계만 끊김
        self.assertEqual(self.online(), (False, True))
        s1 = self.st.hub_status()
        self.assertFalse(s1["camera_ok"])
        self.b.camera.seen()
        self.clk.t += 16                                         # 둘째도 끊김
        s2 = self.st.hub_status()
        self.assertEqual((self.online(), s2["camera_ok"]), ((False, False), False))
        self.assertNotEqual(s2["tag"], s1["tag"])
        self.st.camera.seen()                                    # 첫 공기계만 다시 붙음
        self.assertEqual(self.online(), (True, False))
        self.assertNotEqual(self.tag(), s2["tag"])


class DetectionTest(unittest.TestCase):
    def setUp(self):
        self.clk = Clock()
        self.st = State(hold_s=30, offline_after_s=15, clock=self.clk, wall=lambda: 1.7e9)

    def test_hold_and_seq(self):
        s = self.st.hub_status()
        self.assertEqual((s["motion"], s["motion_seq"]), ("inactive", 0))
        self.st.report_detection("motion", "e1", 0)
        s = self.st.hub_status()
        self.assertEqual((s["motion"], s["motion_seq"]), ("active", 1))
        self.clk.t += 29
        self.assertEqual(self.st.hub_status()["motion"], "active")
        self.clk.t += 2
        s = self.st.hub_status()
        self.assertEqual((s["motion"], s["motion_seq"]), ("inactive", 1))

    def test_per_camera_detection(self):
        """공기계별 감지(웹 배지): 감지한 공기계만 켜지고, 같은 hold_s 가 지나면 꺼진다. 허브 값은 합친 그대로"""
        door = CamState(self.st, "door", 15)
        self.assertEqual(self.st.cam_detecting(None), {"motion": False, "sound": False})
        door.report_detection("sound", "e1", 0)
        self.assertEqual(self.st.cam_detecting("door"), {"motion": False, "sound": True})
        self.assertEqual(self.st.cam_detecting(None), {"motion": False, "sound": False})   # 첫 공기계는 감지 안 함
        self.assertEqual(self.st.cam_detecting("nope"), {"motion": False, "sound": False})
        self.assertEqual(self.st.hub_status()["sound"], "detected")
        self.clk.t += 20
        self.st.report_detection("motion", "e1", 0)                                        # 첫 공기계(같은 번호여도 따로)
        self.assertEqual(self.st.cam_detecting(None), {"motion": True, "sound": False})
        self.clk.t += 10.5                                                                 # door 소리: 30초 지남
        self.assertEqual(self.st.cam_detecting("door"), {"motion": False, "sound": False})
        self.assertEqual(self.st.hub_status()["sound"], "not detected")
        self.assertEqual(self.st.cam_detecting(None)["motion"], True)
        self.clk.t += 20
        self.assertEqual(self.st.cam_detecting(None), {"motion": False, "sound": False})
        self.assertEqual(self.st.hub_status()["motion"], "inactive")

    def test_same_event_does_not_bump(self):
        self.st.report_detection("motion", "e1", 0)
        self.clk.t += 10
        self.st.report_detection("motion", "e1", 0)  # 진행 중 보고·재전송
        self.assertEqual(self.st.hub_status()["motion_seq"], 1)
        self.clk.t += 35  # 연장된 유지 시간(10+30) 이후
        self.assertEqual(self.st.hub_status()["motion"], "inactive")

    def test_new_event_while_active_bumps(self):
        self.st.report_detection("sound", "e1", 0)
        self.clk.t += 5
        self.st.report_detection("sound", "e2", 0)
        s = self.st.hub_status()
        self.assertEqual((s["sound"], s["sound_seq"]), ("detected", 2))

    def test_short_detection_between_polls_is_kept(self):
        """ST-10: 조회 사이에 시작되고 끝난 감지도 카운터로 남는다."""
        self.st.report_detection("motion", "e1", 0)
        self.clk.t += 60
        s = self.st.hub_status()
        self.assertEqual((s["motion"], s["motion_seq"]), ("inactive", 1))

    def test_stale_report_ignored(self):
        self.st.report_detection("motion", "e1", 31_000)
        self.assertEqual(self.st.hub_status()["motion_seq"], 0)

    def test_age_shortens_hold(self):
        self.st.report_detection("motion", "e1", 20_000)
        self.clk.t += 11
        self.assertEqual(self.st.hub_status()["motion"], "inactive")

    def test_camera_ok(self):
        self.assertIsNone(self.st.hub_status()["camera_ok"])  # 켜진 직후는 모름
        self.clk.t += 16
        self.assertFalse(self.st.hub_status()["camera_ok"])
        self.st.camera.seen()
        self.assertTrue(self.st.hub_status()["camera_ok"])
        self.clk.t += 16
        self.assertFalse(self.st.hub_status()["camera_ok"])

    def test_device_model_kept(self):
        """공기계 기종(device_model)은 웹 상태로 넘기고, 옛 앱처럼 없으면 키도 없다."""
        self.st.camera.update({"app_version": "0.3.12", "device_model": "Note8", "unknown_key": 1})
        cam = self.st.web_status()["camera"]
        self.assertEqual(cam["device_model"], "Note8")
        self.assertNotIn("unknown_key", cam)
        self.st.camera.update({"app_version": "0.3.11"})
        self.assertNotIn("device_model", self.st.web_status()["camera"])

    def test_camera_ok_many(self):
        """공기계 여러 대: 한 대라도 끊기면 false, 모두 모를 때만 null."""
        b = CamState(self.st, "b", 15)
        self.assertIsNone(self.st.hub_status()["camera_ok"])
        self.st.camera.seen()
        self.assertTrue(self.st.hub_status()["camera_ok"])     # 하나는 연결, 하나는 아직 모름
        self.clk.t += 10
        self.st.camera.seen()
        self.clk.t += 6                                          # b 는 켜진 뒤 16초째 소식 없음
        self.assertFalse(self.st.hub_status()["camera_ok"])
        b.camera.seen()
        self.assertTrue(self.st.hub_status()["camera_ok"])
        # 둘째 공기계 감지도 합쳐서 센다(이벤트 id 는 공기계 id 를 붙여 따로)
        self.st.report_detection("motion", "e1", 0)
        self.assertTrue(b.report_detection("motion", "e1", 0)["bumped"])
        self.assertEqual(self.st.hub_status()["motion_seq"], 2)
        self.assertEqual(self.st.recent[0]["cam"], "b")
        self.assertNotIn("cam", self.st.recent[1])

    def test_call_listener(self):
        got = []
        self.st.on_call_change(got.append)
        self.st.set_call_enabled(True)
        self.st.set_call_enabled(True)
        self.st.set_call_enabled(False)
        self.assertEqual(got, [True, False])

    def test_call_allow_window(self):
        """켜면 60초만 허용, 다시 켜면 60초 새로 시작, 끝나면 자동 꺼짐과 알림 한 번."""
        got = []
        self.st.on_call_change(got.append)
        s = self.st.hub_status()
        self.assertEqual((s["call_enabled"], s["call_allow_remaining_s"]), (False, 0))
        self.st.set_call_enabled(True)
        self.assertEqual(self.st.hub_status()["call_allow_remaining_s"], 60)
        self.clk.t += 40.5
        self.assertEqual(self.st.hub_status()["call_allow_remaining_s"], 20)   # 올림
        self.st.set_call_enabled(True)                                          # 연장
        self.clk.t += 59
        self.st.tick()
        s = self.st.hub_status()
        self.assertEqual((s["call_enabled"], s["call_allow_remaining_s"]), (True, 1))
        self.clk.t += 1
        self.assertFalse(self.st.hub_status()["call_enabled"])                 # 알림 전에도 false
        self.st.tick()
        self.st.tick()
        self.assertEqual(got, [True, False])
        self.st.set_call_enabled(True)
        self.st.set_call_enabled(False)                                         # 바로 끄기
        self.assertEqual(self.st.hub_status()["call_allow_remaining_s"], 0)
        self.assertEqual(got, [True, False, True, False])


class HubWaitStateTest(unittest.TestCase):
    """허브 기다리기의 State 쪽: 서버 종료 때 바로 돌려보내기, 공기계가 다시 붙으면 깨우기, 지문 기준"""

    def _start(self, st, rev):
        box = {}
        t = threading.Thread(target=lambda: box.update(r=st.hub_wait(rev, 20, 4)))
        t.start()
        for _ in range(200):
            if st.hub_waiting:
                break
            time.sleep(0.01)
        return t, box

    def test_stop_releases_waiter(self):
        st = State(hold_s=30, offline_after_s=15)
        rev = st.hub_status()["tag"]
        t, box = self._start(st, rev)
        t0 = time.monotonic()
        st.hub_stop()
        t.join(2)
        self.assertEqual(box["r"], "stopping")
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(st.hub_waiting, 0)
        self.assertEqual(st.hub_wait(rev, 20, 4), "stopping")   # 끝난 뒤의 요청도 바로

    def test_camera_up_wakes(self):
        st = State(hold_s=30, offline_after_s=15)
        rev = st.hub_status()["tag"]                             # camera_ok null(모름)
        t, box = self._start(st, rev)
        st.camera.seen()                                         # 연결 → camera_ok true
        t.join(2)
        self.assertEqual(box["r"], "changed")

    def test_one_cam_drop_wakes(self):
        """다른 공기계가 이미 끊긴 채(camera_ok false 그대로) 한 대가 끊겨도, 기다리던 조회가 끊김 판정 시각에 돌아온다"""
        st = State(hold_s=30, offline_after_s=0.4)
        b = CamState(st, "b", 0.4)
        st.camera.seen(); b.camera.seen()
        time.sleep(0.25)
        b.camera.seen()
        time.sleep(0.25)                                         # 첫 공기계 끊김, b 는 연결
        self.assertEqual((st.camera.ok(), b.camera.ok()), (False, True))
        rev = st.hub_status()["tag"]
        t0 = time.monotonic()
        t, box = self._start(st, rev)
        t.join(3)
        dt = time.monotonic() - t0
        self.assertEqual(box["r"], "changed")
        self.assertFalse(b.camera.ok())
        self.assertLess(dt, 1.0)                                 # b 의 마지막 소식 + 0.4초 무렵(20초 기다림 끝이 아님)

    def test_busy_and_supersede(self):
        st = State(hold_s=30, offline_after_s=15)
        rev = st.hub_status()["tag"]
        box = {}

        def run(key, ip):
            box[key] = st.hub_wait(rev, 20, 2, ip)
        ts = [threading.Thread(target=run, args=(k, ip)) for k, ip in (("a", "h1"), ("b", "h2"))]
        for t in ts:
            t.start()
        for _ in range(200):
            if st.hub_waiting == 2:
                break
            time.sleep(0.01)
        self.assertEqual(st.hub_wait(rev, 20, 2, "h3"), "busy")         # 다른 곳: 상한 넘음
        t3 = threading.Thread(target=run, args=("c", "h1"))            # 같은 곳(h1): 옛 것(a)을 대신함
        t3.start()
        ts[0].join(2)
        self.assertEqual(box["a"], "superseded")
        st.report_detection("motion", "x", 0)
        ts[1].join(2); t3.join(2)
        self.assertEqual((box["b"], box["c"]), ("changed", "changed"))
        self.assertEqual((st.hub_waiting, st._hub_latest), (0, {}))

    def test_rev_ignores_remaining_seconds(self):
        clk = Clock()
        st = State(hold_s=30, offline_after_s=15, clock=clk, wall=lambda: 1.7e9, call_allow_s=60)
        st.set_call_enabled(True)
        a = st.hub_status()
        clk.t += 5
        b = st.hub_status()
        self.assertNotEqual(a["call_allow_remaining_s"], b["call_allow_remaining_s"])
        self.assertEqual(a["tag"], b["tag"])                      # 남은 초만 바뀌면 같은 지문
        clk.t += 56
        self.assertNotEqual(st.hub_status()["tag"], a["tag"])     # 허용 시간 끝: 바뀜


if __name__ == "__main__":
    unittest.main()
