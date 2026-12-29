"""설정 변경 뒤 배경 상태 읽기(refresh_status)가 더 새 상태를 덮지 않는지.

배경 읽기는 요청 전 반영 번호를 기억하고, 반영할 때 번호가 그대로일 때만 덮는다.
그 사이 이벤트 스트림 status 나 겹친 다른 배경 읽기가 반영됐으면 응답을 버리고 다시 읽는다(REFRESH_TRIES 번까지).
"""
import json
import threading
import unittest

from homecam.camclient import REFRESH_TRIES, CameraEvents, CameraUnavailable
from homecam.state import State


class FakeCam:
    """GET /status 응답을 시험이 정한다. hold 가 있으면 그 응답은 release 될 때까지 멈춘다(늦게 오는 응답)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.replies = []      # [(obj, gate 또는 None)]
        self.calls = 0
        self.down = False

    def push(self, obj, gate=None):
        with self.lock:
            self.replies.append((obj, gate))

    def json(self, method, path, params=None, body=None):
        assert (method, path) == ("GET", "/status")
        if self.down:
            raise CameraUnavailable("down")
        with self.lock:
            self.calls += 1
            obj, gate = self.replies.pop(0)
        if gate is not None:
            sent, release = gate
            sent.set()          # 요청을 보냈다(공기계가 이 순간의 상태로 답함)
            release.wait(5)     # 응답이 늦게 온다
        return 200, obj


def st(lux, audio=True):
    return {"night_lux": lux, "record_audio": audio}


def gate():
    return threading.Event(), threading.Event()


class RefreshStatusTest(unittest.TestCase):
    def setUp(self):
        self.state = State(hold_s=30, offline_after_s=15)
        self.cam = FakeCam()
        self.ev = CameraEvents(self.cam, self.state)
        self.seen = []
        self.ev.on_status = lambda info: self.seen.append(info.get("night_lux"))

    def info(self):
        return self.state.camera.info

    def run_refresh(self):
        t = threading.Thread(target=self.ev._fetch_status, args=(REFRESH_TRIES,))
        t.start()
        return t

    def test_event_during_slow_refresh_keeps_new_value(self):
        """배경 읽기가 늦게 오는 사이 이벤트 스트림으로 새 값이 오면, 새 값이 남는다(다시 읽어 최신 값)."""
        g = gate()
        self.cam.push(st(10.0), g)          # 설정 변경 때의 상태(옛 값)
        self.cam.push(st(20.0))             # 다시 읽으면 지금 상태
        t = self.run_refresh()
        self.assertTrue(g[0].wait(5))
        self.ev.handle("status", json.dumps(st(20.0)))   # 그 사이 이벤트 스트림으로 새 값
        g[1].set()
        t.join(5)
        self.assertEqual(self.info()["night_lux"], 20.0)
        self.assertEqual(self.cam.calls, 2)              # 끼어든 응답은 버리고 한 번 더 읽음
        self.assertNotIn(10.0, self.seen)                # 옛 값은 한 번도 반영되지 않음

    def test_overlapping_refreshes_first_one_late(self):
        """겹친 배경 읽기 두 개에서 먼저 보낸 것이 늦게 오면, 늦은 옛 응답은 버리고 새 값이 남는다."""
        g = gate()
        self.cam.push(st(10.0), g)          # 첫 저장 뒤 읽기(늦게 옴)
        a = self.run_refresh()
        self.assertTrue(g[0].wait(5))
        self.cam.push(st(20.0))             # 둘째 저장 뒤 읽기(먼저 옴)
        b = self.run_refresh()
        b.join(5)
        self.assertEqual(self.info()["night_lux"], 20.0)
        self.cam.push(st(20.0))             # 첫 읽기가 다시 읽을 때의 지금 상태
        g[1].set()
        a.join(5)
        self.assertEqual(self.info()["night_lux"], 20.0)
        self.assertNotIn(10.0, self.seen)

    def test_no_interleave_applies_at_once(self):
        """끼어든 것이 없으면 지금처럼 한 번 읽어 바로 반영된다(바뀔 때 status 를 보내지 않는 record_audio)."""
        self.ev.handle("status", json.dumps(st(5.0, audio=True)))
        self.cam.push(st(5.0, audio=False))
        self.assertTrue(self.ev._fetch_status(REFRESH_TRIES))
        self.assertIs(self.info()["record_audio"], False)
        self.assertEqual(self.cam.calls, 1)

    def test_gives_up_after_tries_and_keeps_newer(self):
        """매번 끼어들면 REFRESH_TRIES 번 읽고 그만둔다. 덮지 않으므로 이벤트로 온 값이 남는다."""
        n = [0]
        orig = self.cam.json

        def interleaved(*a, **k):
            r = orig(*a, **k)
            n[0] += 1
            self.ev.handle("status", json.dumps(st(100.0 + n[0])))   # 응답이 오기 전에 매번 새 값
            return r

        self.cam.json = interleaved
        for _ in range(REFRESH_TRIES):
            self.cam.push(st(1.0))
        self.assertTrue(self.ev._fetch_status(REFRESH_TRIES))   # 공기계는 답했다(버린 것은 실패가 아님)
        self.assertEqual(self.cam.calls, REFRESH_TRIES)
        self.assertEqual(self.info()["night_lux"], 100.0 + REFRESH_TRIES)

    def test_camera_down_stops_at_once(self):
        """공기계에 닿지 못하면 다시 읽지 않고 바로 그만둔다(연결할 때 읽기의 반환값도 그대로 실패)."""
        self.cam.down = True
        self.assertFalse(self.ev._fetch_status(REFRESH_TRIES))
        self.assertFalse(self.ev._fetch_status())
        self.assertEqual(self.cam.calls, 0)


if __name__ == "__main__":
    unittest.main()
