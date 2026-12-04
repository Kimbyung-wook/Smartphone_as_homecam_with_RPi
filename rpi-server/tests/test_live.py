"""실시간 중계: 시청자 정리와 "시청자 없음" 멈춤 조건."""

import time
import unittest

from homecam import live


class RelayIdleTest(unittest.TestCase):
    def relay(self):
        r = live.LiveRelay(cam=None, quality="hq")
        # 공기계 연결 스레드는 띄우지 않는다(돌고 있는 것처럼)
        r.thread = type("T", (), {"is_alive": lambda self: True})()
        return r

    def test_overflow_drop_is_not_idle(self):
        r = self.relay()
        v = r.join()
        v.started = True
        r.last_viewer = time.monotonic() - 60   # 오래전에 붙은 시청자
        for _ in range(live.VIEWER_QUEUE + 1):
            v.push(b"x")
        self.assertTrue(v.closed)
        self.assertEqual(v.reason, "따라오지 못함(대기열 넘침)")
        r._fragment(b"")                     # 죽은 시청자 정리
        self.assertEqual(r.viewer_count(), 0)
        # 끊긴 브라우저가 다시 붙을 시간(10초)이 있어야 한다
        self.assertFalse(r._idle())

    def test_reset_is_not_idle(self):
        r = self.relay()
        v = r.join()
        r.last_viewer = time.monotonic() - 60
        r._reset_viewers()
        self.assertEqual(v.reason, "공기계 연결 끊김")
        self.assertFalse(r._idle())

    def test_reset_without_viewers_stays_idle(self):
        # 시청자가 다 떠난 뒤 중계가 끝날 때 다시 공기계에 붙지 않아야 한다
        r = self.relay()
        r.last_viewer = time.monotonic() - 60
        r._reset_viewers()
        self.assertTrue(r._idle())

    def test_run_exit_clears_thread(self):
        # 멈춘 중계는 thread 를 비운다. 다음 시청자가 새 스레드를 띄울 수 있어야 한다(503 방지)
        class Cam:
            calls = 0
            def request(self, *a, **k):
                Cam.calls += 1
                raise live.CameraUnavailable("시험")
        r = live.LiveRelay(cam=Cam(), quality="lq")
        r.thread = object()
        r.last_viewer = time.monotonic() - 60
        r._run()
        self.assertIsNone(r.thread)
        self.assertEqual(Cam.calls, 0)

    def test_leave_keeps_first_reason(self):
        r = self.relay()
        v = r.join()
        v.close("서버가 끊음")
        r.leave(v, "브라우저가 끊음")
        self.assertEqual(v.reason, "서버가 끊음")
        self.assertEqual(r.viewer_count(), 0)


if __name__ == "__main__":
    unittest.main()
