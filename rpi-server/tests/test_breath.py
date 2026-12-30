"""호흡수 추정 결과(breath 이벤트) 검사와 최신 값 보관(메모리만, 5초 넘으면 OFFLINE)."""
import unittest

from homecam import breath
from homecam.breath import BreathLink, validate


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def ev(**kw):
    base = {"ts_ms": 1_700_000_000_000, "state": "MEASURING", "bpm": 42.0, "confidence": 0.8, "reason": None,
            "region": [0.4, 0.3, 0.2, 0.2], "points": [[0.45, 0.35], [0.5, 0.4]],
            "vectors": [[0.0, -1.0], [0.1, -0.5]],
            "wave": {"end_ts_ms": 1_700_000_000_000, "dt_ms": 100, "v": [0.0, 0.5, 1.0, -1.0]}, "frame": [640, 480]}
    base.update(kw)
    return base


class ValidateTest(unittest.TestCase):
    def test_measuring_ok(self):
        v = validate(ev())
        self.assertEqual((v["state"], v["bpm"], len(v["points"]), len(v["vectors"]), v["frame"]), ("MEASURING", 42.0, 2, 2, [640, 480]))
        self.assertEqual(v["wave"]["v"], [0.0, 0.5, 1.0, -1.0])
        self.assertNotIn("end_media_us", v["wave"])
        w = validate(ev(wave={**ev()["wave"], "end_media_us": 123_456_789, "end_media_us_hq": 5}))["wave"]
        self.assertEqual((w["end_media_us"], w["end_media_us_hq"]), (123_456_789, 5))
        # 앱의 반올림으로 x+w 가 1을 조금 넘는 영역(1e-3 까지)은 받는다
        self.assertIsNotNone(validate(ev(region=[0.4, 0.3, 0.6004, 0.2])))
        self.assertIsNone(validate(ev(region=[0.4, 0.3, 0.602, 0.2])))

    def test_numbers_only_when_measuring(self):
        """MEASURING 이 아니면 bpm·vectors·wave 를 빼서 옛 숫자가 남지 않게 한다"""
        for st in ("WARMUP", "MOVING", "NO_SIGNAL"):
            v = validate(ev(state=st, bpm=None, vectors=[], wave=None, reason="collecting", confidence=0))
            self.assertIsNotNone(v, st)
            for k in ("bpm", "vectors", "wave"):
                self.assertNotIn(k, v, st)
            self.assertEqual(len(v["points"]), 2)   # 점·영역은 둔다(어디를 보는지 확인용)
        self.assertEqual(validate({"ts_ms": 1, "state": "OFF"}), {"ts_ms": 1, "state": "OFF"})

    def test_roi_watch_tracks(self):
        """측정 영역(roi)·따라가는 점(watch)·궤적(tracks): 틀리면 그 필드만 버리고 이벤트는 살린다"""
        tr = lambda **kw: {"end_ts_ms": 5, "dt_ms": 200, "end_media_us": 10, "idx": [0, 1],
                           "xy": [[0.0, 0.001, None, None, -0.002, 0.0], [0.01, -0.01]], **kw}
        v = validate(ev(roi=[0.1, 0.1, 0.5, 0.5], tracks=tr()))
        self.assertEqual((v["roi"], v["tracks"]["idx"], v["tracks"]["xy"][0][2]), ([0.1, 0.1, 0.5, 0.5], [0, 1], None))
        self.assertNotIn("watch", validate(ev(watch=[])))                     # MEASURING 의 watch(빈 배열)는 쓰지 않음
        self.assertNotIn("tracks", validate(ev(state="WARMUP", reason="collecting", tracks=None)))
        self.assertNotIn("roi", validate(ev()))                               # 옛 앱: 키 없음
        self.assertIsNone(validate(ev(roi=None))["roi"])
        bad_tracks = (tr(idx=[0, 2]), tr(idx=[0, 0]), tr(idx=[0]), tr(xy=[[0.0], [0.0, 0.0]]),
                      tr(xy=[[0.0, None], [0.0, 0.0]]), tr(xy=[[float("nan"), 0.0], [0.0, 0.0]]),
                      tr(xy=[[2.0, 0.0], [0.0, 0.0]]), tr(xy=[[0.0, 0.0] * 31, [0.0, 0.0]]), tr(dt_ms=0),
                      tr(end_media_us=-1), tr(end_ts_ms=True), "x", [])
        for bad in bad_tracks:
            v = validate(ev(tracks=bad))
            self.assertIsNotNone(v, bad)
            self.assertNotIn("tracks", v, bad)
        self.assertEqual(len(validate(ev(tracks=tr(xy=[[0.0, 0.0] * 30, [0.0, 0.0] * 16])))["tracks"]["xy"][0]), 60)   # 30표본까지
        self.assertEqual(len(validate(ev(points=[[0.5, 0.5]] * 12, vectors=[], tracks=tr(idx=list(range(12)), xy=[[0.0, 0.0]] * 12)))["tracks"]["idx"]), 12)
        for bad in ([0.9, 0.1, 0.3, 0.3], [0, 0, 0, 0.5], "x", [0.1, 0.1, 0.5]):
            v = validate(ev(state="NO_SIGNAL", reason="too_dark", roi=bad))
            self.assertIsNotNone(v, bad)
            self.assertNotIn("roi", v, bad)
        w = validate(ev(state="WARMUP", reason="collecting", roi=None, watch=[[0.2, 0.3]] * 40, tracks=tr()))
        self.assertEqual((len(w["watch"]), "tracks" in w, w["roi"]), (40, False, None))   # tracks 는 MEASURING 만
        for bad in ([[0.2, 0.3]] * 41, [[1.2, 0.3]], [[0.2]], "x"):
            v = validate(ev(state="MOVING", reason="moving", watch=bad))
            self.assertIsNotNone(v)
            self.assertNotIn("watch", v)
        self.assertEqual(validate({"ts_ms": 1, "state": "OFF", "roi": [0, 0, 1, 1]}), {"ts_ms": 1, "state": "OFF"})

    def test_huge_numbers(self):
        """BRS-01: 아주 큰 정수는 예외 없이 틀린 값. 통째로 버린 이벤트만 센다(BRS-03)"""
        from homecam.breath import BreathLink, guest_view_rect
        big = 10 ** 400
        self.assertIsNone(validate(ev(bpm=big)))
        self.assertIsNone(validate(ev(confidence=big)))
        self.assertIsNone(validate(ev(points=[[big, 0.5]], vectors=[])))
        self.assertNotIn("warmup_left_s", validate(ev(state="WARMUP", reason="collecting", warmup_left_s=big)))
        self.assertNotIn("tracks", validate(ev(tracks={"end_ts_ms": 5, "dt_ms": 200, "idx": [0], "xy": [[big, 0.0]]})))
        self.assertEqual(guest_view_rect({"lq": [big, 0, 1, 1], "hq": [0, 0, 1, 1]}), {"hq": [0.0, 0.0, 1.0, 1.0]})
        link = BreathLink()
        self.assertFalse(link.update(ev(bpm=big)))
        self.assertFalse(link.update("x"))
        self.assertTrue(link.update(ev()))
        self.assertTrue(link.update(ev(state="WARMUP", reason="collecting", warmup_left_s=big)))   # 필드만 버림: 세지 않음
        self.assertEqual(link.dropped, 2)

    def test_guest_view(self):
        """손님용: 정해 둔 필드만 새로 만든다(관리자 값에 다른 키가 있어도 따라가지 않음). breath_view 는 숫자 4개만"""
        from homecam.breath import guest_view, guest_view_rect
        v = {**validate(ev()), "age_ms": 5, "extra": 1}
        v["wave"] = {**v["wave"], "extra": 2}
        v["tracks"] = {"end_ts_ms": 5, "dt_ms": 200, "idx": [0], "xy": [[0.0, 0.0]], "extra": 3}
        v["roi"], v["watch"] = [0, 0, 1, 1], []
        g = guest_view(v)
        self.assertNotIn("extra", g)
        self.assertNotIn("extra", g["wave"])
        self.assertEqual(g["tracks"], {"end_ts_ms": 5, "dt_ms": 200, "idx": [0], "xy": [[0.0, 0.0]]})
        self.assertEqual((g["roi"], g["watch"]), ([0, 0, 1, 1], []))
        self.assertEqual(g["bpm"], v["bpm"])
        self.assertIsNone(guest_view(None))
        self.assertEqual(guest_view_rect({"lq": [0, 0, 1, 1], "hq": [0.1, 0, 0.8, 1], "x": [1, 2, 3, 4]}),
                         {"lq": [0.0, 0.0, 1.0, 1.0], "hq": [0.1, 0.0, 0.8, 1.0]})
        self.assertEqual(guest_view_rect({"lq": [0, 0, 1], "hq": [0, 0, "1", 1]}), {})
        self.assertEqual(guest_view_rect({"lq": [0, 0, float("inf"), 1], "hq": [0, True, 1, 1]}), {})
        self.assertIsNone(guest_view_rect("x"))

    def test_warmup_left(self):
        """준비 남은 시간: WARMUP 일 때만 0~60. 틀리면 이 필드만 버리고 이벤트는 살린다"""
        w = lambda v, st="WARMUP": validate(ev(state=st, bpm=None, vectors=[], wave=None, reason="collecting", warmup_left_s=v))
        self.assertEqual(w(12.34)["warmup_left_s"], 12.3)
        self.assertEqual(w(0)["warmup_left_s"], 0.0)
        for bad in (61, -1, "12", True, float("nan"), None):
            v = w(bad)
            self.assertIsNotNone(v, bad)
            self.assertNotIn("warmup_left_s", v, bad)
        for st in ("MEASURING", "MOVING", "NO_SIGNAL"):
            self.assertNotIn("warmup_left_s", validate(ev(state=st, warmup_left_s=5)), st)
        self.assertNotIn("warmup_left_s", validate(ev(state="MEASURING", warmup_left_s=5)) or {})

    def test_rejects(self):
        bad = [
            None, [], {"state": "MEASURING"}, ev(state="SLEEP"), ev(ts_ms="1"), ev(ts_ms=True),
            ev(bpm=None), ev(bpm=0), ev(bpm=250), ev(bpm=float("nan")), ev(bpm=True),
            ev(confidence=1.5), ev(reason="x" * 65), ev(reason="a\nb"),
            ev(region=[0.9, 0.3, 0.2, 0.2]), ev(region=[0.4, 0.3, 0, 0.2]), ev(region=[0.4, 0.3, 0.2]),
            ev(points=[[1.2, 0.5]]), ev(points=[[0.5, 0.5]] * 41), ev(points="x"),
            ev(vectors=[[0.0, -1.0]]),                      # 점 수와 다름
            ev(vectors=[[0.0, -1.5], [0, 0]]),
            ev(wave={"end_ts_ms": 1, "dt_ms": 100, "v": [1.5]}), ev(wave={"end_ts_ms": 1, "dt_ms": 100, "v": [0] * 61}),
            ev(wave={"end_ts_ms": 1, "dt_ms": 0, "v": []}), ev(wave={"end_ts_ms": 1, "dt_ms": 100, "v": [], "end_media_us": -1}),
            ev(wave={"end_ts_ms": 1, "dt_ms": 100, "v": [], "end_media_us_hq": 1.5}),
            ev(wave=[1, 2]), ev(frame=[640]), ev(frame=[0, 480]), ev(frame=[640.0, 480]),
        ]
        for b in bad:
            self.assertIsNone(validate(b), b if not isinstance(b, dict) else {k: b[k] for k in b if k != "wave"})


class LinkTest(unittest.TestCase):
    def test_stale_becomes_offline(self):
        clk = Clock()
        b = BreathLink(clk)
        self.assertIsNone(b.view())                      # 옛 앱·꺼짐: 없음
        self.assertTrue(b.update(ev()))
        self.assertEqual(b.view()["bpm"], 42.0)
        clk.t += breath.STALE_S - 0.1
        self.assertEqual(b.view()["state"], "MEASURING")
        clk.t += 0.2
        v = b.view()
        self.assertEqual(v["state"], "OFFLINE")
        self.assertLessEqual(set(v), {"state", "ts_ms", "age_ms"})   # 숫자·점·화살표·물결 없음
        self.assertFalse(b.update(ev(bpm=999)))          # 틀린 값은 버리고 옛 값을 바꾸지 않음
        self.assertEqual(b.view()["state"], "OFFLINE")
        self.assertTrue(b.update({"ts_ms": 5, "state": "OFF"}))
        clk.t += 60
        self.assertEqual(b.view()["state"], "OFF")       # 끔은 더 오지 않으므로 그대로


if __name__ == "__main__":
    unittest.main()
