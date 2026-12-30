import threading
import time
import unittest

from homecam.state import CameraLink, CamState, State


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
