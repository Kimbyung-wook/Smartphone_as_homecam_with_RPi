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

    def test_incomplete_read_is_one_info_line(self):
        # 공기계가 응답 중간에 끊으면(앱 업데이트 재시작) 트레이스백 없이 INFO 한 줄, 시청자는 다시 붙게 끊는다
        import http.client
        r = self.relay()
        v = r.join()

        def stream():
            r._idle = lambda: True           # 다음 바퀴에서 멈춤
            raise http.client.IncompleteRead(b"x" * 10, 20)
        r._stream = stream
        with self.assertLogs("homecam.live", "INFO") as cm:
            r._run()
        self.assertEqual(v.reason, "공기계 연결 끊김")
        self.assertTrue(any("연결 끊김: IncompleteRead" in m for m in cm.output))
        self.assertFalse(any("Traceback" in m for m in cm.output))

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

    def test_warm_connects_then_stops_without_viewers(self):
        # 웹 화면을 열면 공기계에 미리 붙고, 시청자가 오지 않으면 IDLE_CLOSE_S 뒤 멈춘다
        class Cam:
            calls = 0
            def request(self, *a, **k):
                Cam.calls += 1
                raise live.CameraUnavailable("시험")
        old = live.IDLE_CLOSE_S
        live.IDLE_CLOSE_S = 0.3
        try:
            r = live.LiveRelay(cam=Cam(), quality="lq")
            r.warm()
            self.assertIsNotNone(r.thread)
            deadline = time.monotonic() + 5
            while r.thread is not None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertIsNone(r.thread)
            self.assertGreaterEqual(Cam.calls, 1)
        finally:
            live.IDLE_CLOSE_S = old

    def test_byte_limit_and_take(self):
        v = live.Viewer()
        chunk = b"x" * (1024 * 1024)
        for _ in range(8):
            self.assertTrue(v.push(chunk))
        # 밀린 조각은 WRITE_MAX_BYTES 까지 모아서 나온다
        out = v.take(timeout=1)
        self.assertEqual(len(out), live.WRITE_MAX_BYTES)
        self.assertEqual(v.qbytes, 7 * 1024 * 1024)
        self.assertTrue(v.push(chunk))           # 꺼낸 만큼 다시 들어간다
        self.assertFalse(v.push(chunk))          # 8MB 를 넘으면 끊는다
        self.assertEqual(v.reason, "따라오지 못함(대기열 넘침)")
        self.assertIsNone(v.take(timeout=1))

    def test_take_joins_small_fragments(self):
        v = live.Viewer()
        for i in range(10):
            v.push(bytes([i]) * 10)
        self.assertEqual(len(v.take(timeout=1)), 100)
        v.close("서버가 끊음")
        self.assertIsNone(v.take(timeout=1))

    def test_leave_keeps_first_reason(self):
        r = self.relay()
        v = r.join()
        v.close("서버가 끊음")
        r.leave(v, "브라우저가 끊음")
        self.assertEqual(v.reason, "서버가 끊음")
        self.assertEqual(r.viewer_count(), 0)



def _box(typ: bytes, body: bytes) -> bytes:
    import struct
    return struct.pack(">I4s", 8 + len(body), typ) + body


def _tkhd(track_id: int, w: int, h: int, ver: int = 0, matrix=None) -> bytes:
    import struct
    m = matrix or (1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30)
    if ver == 1:
        head = struct.pack(">B3sQQIIQ", 1, b"\0\0\x07", 0, 0, track_id, 0, 0)
    else:
        head = struct.pack(">B3sIIIII", 0, b"\0\0\x07", 0, 0, track_id, 0, 0)
    return _box(b"tkhd", head + bytes(8) + struct.pack(">hhhH", 0, 0, 0, 0) + struct.pack(">9i", *m)
                + struct.pack(">II", w << 16, h << 16))


def _trak(track_id: int, handler: bytes, w=640, h=480, ver=0, matrix=None) -> bytes:
    hdlr = _box(b"hdlr", bytes(8) + handler + bytes(12) + b"\0")
    return _box(b"trak", _tkhd(track_id, w, h, ver, matrix) + _box(b"mdia", hdlr))


def _init(**kw) -> bytes:
    return _box(b"ftyp", b"isom\0\0\0\0isom") + _box(b"moov", _trak(1, b"vide", **kw) + _trak(2, b"soun", 0, 0))


def _matrix(data: bytes, track: int = 0):
    import struct
    found = list(live.find(data, [b"moov", b"trak", b"tkhd"]))[track]
    s = found[0]
    return struct.unpack_from(">9i", data, s + (52 if data[s] == 1 else 40))


class OrientInitTest(unittest.TestCase):
    """진짜 전체 화면: init 영상 트랙 행렬에 회전·반전을 넣는다. CSS scale(fx, fy) rotate(rot) 와 같은 화면이어야 한다"""

    def css(self, rot, fx, fy, p, q):
        import math
        a = math.radians(rot)
        x, y = p * math.cos(a) - q * math.sin(a), p * math.sin(a) + q * math.cos(a)   # 화면 y 아래쪽: rotate 는 시계 방향
        return round(x * fx), round(y * fy)

    def test_all_combos_match_css(self):
        W, H = 640, 480
        for ver in (0, 1):
            src = _init(ver=ver)
            for rot in (0, 90, 180, 270):
                for fh in (False, True):
                    for fv in (False, True):
                        with self.subTest(ver=ver, rot=rot, fh=fh, fv=fv):
                            out = live.orient_init(src, rot, fh, fv)
                            self.assertEqual(len(out), len(src))
                            a, b, _, c, d, _, tx, ty, w = _matrix(out)
                            self.assertEqual(w, 1 << 30)
                            F = 1 << 16
                            # 가운데 기준 점 이동이 CSS 와 같다(행렬은 이동 tx·ty 를 더해 출력이 0 부터 시작)
                            for p, q in ((W / 2, 0), (0, H / 2), (W / 2, H / 2)):
                                got = (round((a * p + c * q) / F), round((b * p + d * q) / F))
                                self.assertEqual(got, self.css(rot, -1 if fh else 1, -1 if fv else 1, p, q))
                            xs = [(a * p + c * q + tx) / F for p, q in ((0, 0), (W, 0), (0, H), (W, H))]
                            ys = [(b * p + d * q + ty) / F for p, q in ((0, 0), (W, 0), (0, H), (W, H))]
                            self.assertEqual((min(xs), min(ys)), (0, 0))
                            self.assertEqual(_matrix(out, 1), _matrix(src, 1))     # 소리 트랙은 그대로
            self.assertEqual(_matrix(src), (1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30))   # 원본은 그대로

    def test_refuse(self):
        src = _init()
        self.assertIsNone(live.orient_init(src, 45, False, False))
        turned = live.orient_init(src, 90, False, False)
        self.assertIsNone(live.orient_init(turned, 90, False, False))   # 이미 돌아간 행렬에는 겹쳐 넣지 않는다
        no_video = _box(b"ftyp", b"isom\0\0\0\0") + _box(b"moov", _trak(2, b"soun"))
        self.assertIsNone(live.orient_init(no_video, 90, False, False))
        self.assertTrue(live.is_init(src))
        self.assertTrue(live.is_init(_box(b"moov", b"")))
        self.assertFalse(live.is_init(_box(b"moof", b"") + _box(b"mdat", b"")))

    def test_zero_is_same_and_size(self):
        for ver in (0, 1):
            src = _init(ver=ver)
            self.assertEqual(live.orient_init(src, 0, False, False), src)   # 0°·반전 없음: 바이트까지 같다
            self.assertEqual(live.track_size(src), (640, 480))               # 돌리기 전 크기(영상 트랙)
            self.assertEqual(live.track_size(live.orient_init(src, 90, False, False)), (640, 480))
        no_video = _box(b"ftyp", b"isom\0\0\0\0") + _box(b"moov", _trak(2, b"soun"))
        self.assertIsNone(live.track_size(no_video))


if __name__ == "__main__":
    unittest.main()
