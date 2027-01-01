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
        """MEASURING 이 아니면 앱 메시지의 bpm·vectors·wave 를 빼서 옛 숫자가 지금 값으로 남지 않게 한다.
        (사용자 결정 2027-01-01로 화면은 마지막 숫자를 회색으로 남기지만, 그것은 BreathLink 가 따로 last 로 준다: test_last_bpm)"""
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

    def test_tuned(self):
        """tuned(시험 설정으로 재는 중): 참·거짓만 받고 틀리면 그 필드만 버린다. 손님에게도 간다(표시용)"""
        from homecam.breath import guest_view
        self.assertIs(validate(ev(tuned=True))["tuned"], True)
        self.assertIs(validate(ev(state="WARMUP", tuned=False))["tuned"], False)
        for bad in (1, "true", None, [True]):
            out = validate(ev(tuned=bad))
            self.assertIsNotNone(out)               # 이벤트는 살림
            self.assertNotIn("tuned", out)
        self.assertNotIn("tuned", validate(ev()))  # 옛 앱
        self.assertIs(guest_view(validate(ev(tuned=True)))["tuned"], True)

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
        self.assertLessEqual(set(v), {"state", "ts_ms", "age_ms", "since"})   # 숫자·점·화살표·물결 없음
        self.assertFalse(b.update(ev(bpm=999)))          # 틀린 값은 버리고 옛 값을 바꾸지 않음
        self.assertEqual(b.view()["state"], "OFFLINE")
        self.assertTrue(b.update({"ts_ms": 5, "state": "OFF"}))
        clk.t += 60
        self.assertEqual(b.view()["state"], "OFF")       # 끔은 더 오지 않으므로 그대로

    def test_since(self):
        """지난 시간: 마지막 측정(MEASURING)과 마지막 영역 안 움직임 중 더 최근 것을 RPi 시계로.
        움직임은 앱의 moved_ago_ms(앱이 common 등은 세지 않음)를 받을 때마다 RPi 시계로 바꾼다(계약 2027-01-01).
        필드가 없거나(옛 앱)·null·틀리면 지난 움직임 없음. 끔·앱 다시 시작(uptime_s 감소)이면 지운다. 공기계 ts_ms 와 관계없음"""
        from homecam.breath import guest_view
        clk = Clock()
        b = BreathLink(clk)
        ns = lambda **k: ev(state="NO_SIGNAL", bpm=None, reason="irregular", vectors=[], wave=None, **k)
        self.assertTrue(b.update(ev(state="WARMUP", bpm=None, reason="collecting", vectors=[], wave=None)))
        self.assertIsNone(b.view()["since"])                                   # 기록 없음
        b.update(ev(ts_ms=1))                                                  # 공기계 시계가 아주 틀려도
        clk.t += 40
        b.update(ns(moved_ago_ms=None))                                        # 움직인 적 없음
        self.assertEqual(b.view()["since"], {"kind": "measured", "ago_ms": 40000})
        b.update(ns(moved_ago_ms=50000))                                       # 측정보다 오래된 움직임
        self.assertEqual(b.view()["since"]["kind"], "measured")
        for bad in (-1, 1.5, "5", True, breath.MAX_MOVED_AGO_MS + 1):
            v = validate(ns(moved_ago_ms=bad))
            self.assertIsNotNone(v, bad)                                       # 이벤트는 살림
            self.assertNotIn("moved_ago_ms", v, bad)                           # 그 필드만 버림
        b.update(ns(moved_ago_ms=3000))                                        # 3초 전에 움직임
        self.assertEqual(b.view()["since"], {"kind": "moved", "ago_ms": 3000})
        clk.t += 10
        self.assertEqual(b.view()["since"], {"kind": "moved", "ago_ms": 13000})    # 새 메시지 없이도 RPi 시계로 늘어남
        b.update(ev(state="MOVING", bpm=None, reason="moving", vectors=[], wave=None, move_cause="common", moved_ago_ms=13500))
        self.assertEqual(b.view()["since"], {"kind": "moved", "ago_ms": 13500})    # 받을 때마다 다시 맞춤(앱 값 기준)
        self.assertEqual(b.view()["move_cause"], "common")
        b.update(ev(state="MOVING", bpm=None, reason="moving", vectors=[], wave=None, move_cause="bogus", moved_ago_ms=0))
        self.assertNotIn("move_cause", b.view())                               # 틀린 까닭은 그 필드만 버림
        clk.t += 10
        self.assertEqual(b.view()["since"], {"kind": "moved", "ago_ms": 10000})
        g = guest_view(b.view())
        self.assertEqual(g["since"], {"kind": "moved", "ago_ms": 10000})
        self.assertFalse({"move_cause", "moved_ago_ms"} & set(g))              # 손님에게 진단은 안 감
        clk.t += breath.STALE_S + 1
        self.assertEqual(b.view()["state"], "OFFLINE")
        self.assertEqual(b.view()["since"]["kind"], "moved")                  # 끊겨도 지난 시간은 이어서
        self.assertNotIn("move_cause", validate(ev(move_cause="moved")))      # MOVING 에서만
        b.update(ns())                                                         # 옛 앱(필드 없음): 지난 움직임을 보이지 않음
        self.assertEqual(b.view()["since"]["kind"], "measured")
        b.update(ns(moved_ago_ms=0))
        # 앱 다시 시작: uptime_s 가 줄면 지운다. 늘면 그대로
        b.note_uptime(100); b.note_uptime(200)
        self.assertIsNotNone(b.view()["since"])
        for bad in (True, -1, "5", None, 1.5):
            b.note_uptime(bad)
        self.assertIsNotNone(b.view()["since"])
        b.note_uptime(3)
        self.assertIsNone(b.view()["since"])
        b.update(ev()); b.update({"ts_ms": 5, "state": "OFF"})
        self.assertIsNone(b.view()["since"])                                   # 끔
        b.update(ev()); b.clear()
        b.update(ev(state="WARMUP", bpm=None, reason="collecting", vectors=[], wave=None))
        self.assertIsNone(b.view()["since"])                                   # 지움

    def test_status_uptime_resets_since(self):
        """공기계 상태(IFC-05)의 uptime_s 가 줄면(앱 다시 시작) 호흡 지난 시간 기록을 지운다"""
        from homecam.state import CameraLink
        clk = Clock()
        cam = CameraLink(10, clk)
        cam.update({"uptime_s": 500})
        cam.breath.update(ev())
        cam.update({"uptime_s": 600, "battery_pct": 80})
        self.assertIsNotNone(cam.breath.view()["since"])
        cam.update({"battery_pct": 80})                   # uptime_s 없는 상태: 그대로
        self.assertIsNotNone(cam.breath.view()["since"])
        cam.update({"uptime_s": 2})
        self.assertIsNone(cam.breath.view()["since"])

    def test_last_bpm(self):
        """지난 호흡수(last): MEASURING 이 아닐 때 마지막 숫자·시험 설정 여부·잰 뒤 지난 ms(늘 마지막 측정부터).
        60초가 지나도 남는다. 끔·설정에서 측정을 끔·끊김·앱 다시 시작이면 지운다.
        측정 영역·시험 설정·줌·렌즈를 바꿔도 남는다(사용자 결정 2027-01-02)"""
        from homecam.breath import guest_view
        clk = Clock()
        b = BreathLink(clk)
        ns = lambda **k: ev(state="NO_SIGNAL", bpm=None, reason="irregular", vectors=[], wave=None, **k)
        mv = lambda: ev(state="MOVING", bpm=None, reason="moving", vectors=[], wave=None, move_cause="moved", moved_ago_ms=0)
        b.update(ns())
        self.assertNotIn("last", b.view())                          # 잰 값 없음
        b.update(ev(bpm=31.4, tuned=True))
        self.assertNotIn("last", b.view())                          # 측정 중에는 지금 값만
        clk.t += 2
        b.update(mv())
        clk.t += 3
        b.update(ns(moved_ago_ms=3000))
        self.assertEqual(b.view()["last"], {"bpm": 31.4, "tuned": True, "dp": 1, "ago_ms": 5000})   # 움직임으로 0이 되지 않음
        self.assertEqual(b.view()["since"]["kind"], "moved")
        self.assertEqual(guest_view(b.view())["last"], {"bpm": 31.4, "tuned": True, "dp": 1, "ago_ms": 5000})
        for _ in range(100):                                        # 60초가 지나도 남음(새 값은 계속 옴)
            clk.t += 1
            b.update(ns(moved_ago_ms=1000))
        self.assertEqual(b.view()["last"]["ago_ms"], 105000)
        b.forget_bpm()                                              # 영역·시험 설정·줌 바꿈: 남음, 잰 뒤 시간도 그대로 흐름
        b.note_lens("0", 1.0); b.note_lens("0", 2.0); b.note_lens("1", 2.0)   # 줌·렌즈가 공기계 상태에서 바뀜: 남음
        clk.t += 1
        b.update(ns())
        self.assertEqual(b.view()["last"], {"bpm": 31.4, "tuned": True, "dp": 1, "ago_ms": 106000})
        def again():
            b.update(ev()); b.update(ns()); self.assertIn("last", b.view())
        b.forget_bpm(stop=True); self.assertNotIn("last", b.view())                                           # 설정에서 측정을 끔
        again(); b.update({"ts_ms": 5, "state": "OFF"}); b.update(ns()); self.assertNotIn("last", b.view())    # 끔(OFF)
        again(); b.note_uptime(50); b.note_uptime(10); self.assertNotIn("last", b.view())                     # 앱 다시 시작
        again(); clk.t += breath.STALE_S + 1
        self.assertEqual(b.view()["state"], "OFFLINE")
        self.assertNotIn("last", b.view())
        b.update(ns()); self.assertNotIn("last", b.view())         # 끊긴 뒤 다시 이어져도 남기지 않음
        again(); clk.t += breath.STALE_S + 1; b.update(ns())      # view 를 부르지 않고 끊겼다 이어져도
        self.assertNotIn("last", b.view())
        again(); b.clear(); b.update(ns()); self.assertNotIn("last", b.view())

    def test_late_measuring_after_change(self):
        """조건을 바꾼 직후 옛 조건으로 잰 MEASURING 이 늦게 와도 그 값과 시험 설정 표시를 그대로 지난 값으로 둔다.
        잰 뒤 시간은 그 값을 받은 때부터라 실제보다 새것처럼 보이지 않는다(받은 때 ≥ 잰 때, 차이는 1초 안팎)"""
        clk = Clock()
        b = BreathLink(clk)
        ws = lambda: ev(state="WARMUP", bpm=None, reason="collecting", vectors=[], wave=None)
        b.update(ev(bpm=40.0, tuned=True))
        b.forget_bpm()
        clk.t += 0.8
        b.update(ev(bpm=41.0, tuned=True))                  # 늦게 온 옛 조건의 측정
        clk.t += 4
        b.update(ws())                                      # 바뀐 조건으로 준비 중
        v = b.view()
        self.assertEqual(v["state"], "WARMUP")              # MEASURING 으로 보이지 않음
        self.assertEqual(v["last"], {"bpm": 41.0, "tuned": True, "dp": 1, "ago_ms": 4000})
        for _ in range(10):                                 # 앱은 1초마다 보냄
            clk.t += 1
            b.update(ws())
        self.assertEqual(b.view()["last"]["ago_ms"], 14000)
        b.update(ev(bpm=33.0))                              # 바뀐 조건으로 새로 잼
        b.update(ws())
        self.assertEqual(b.view()["last"], {"bpm": 33.0, "tuned": False, "dp": 1, "ago_ms": 0})


class DpTest(unittest.TestCase):
    """호흡수 자릿수(bpm_dp): 앱이 정수 1·2를 보내면 그 자리까지, 없거나 다른 값(옛 앱)은 첫째 자리"""

    def test_dp(self):
        cases = [({"bpm_dp": 2}, 34.753, 34.75, 2), ({}, 34.753, 34.8, 1), ({"bpm_dp": 1}, 34.75, 34.8, 1),
                 ({"bpm_dp": 3}, 34.753, 34.8, 1), ({"bpm_dp": "2"}, 34.753, 34.8, 1), ({"bpm_dp": True}, 34.753, 34.8, 1),
                 ({"bpm_dp": 2.0}, 34.753, 34.8, 1), ({"bpm_dp": None}, 34.753, 34.8, 1)]
        for extra, raw, want, dp in cases:
            v = validate(ev(bpm=raw, **extra))
            self.assertEqual((v["bpm"], v["bpm_dp"]), (want, dp), extra)

    def test_last_keeps_dp_and_guest(self):
        from homecam.breath import guest_view
        clk = Clock()
        b = BreathLink(clk)
        b.update(ev(bpm=34.75, bpm_dp=2))
        self.assertEqual(guest_view(b.view())["bpm_dp"], 2)
        b.update(ev(state="NO_SIGNAL", bpm=None, reason="irregular", vectors=[], wave=None))
        self.assertEqual((b.view()["last"]["bpm"], b.view()["last"]["dp"]), (34.75, 2))
        b.update(ev(bpm=34.7))                                      # 옛 앱
        b.update(ev(state="NO_SIGNAL", bpm=None, reason="irregular", vectors=[], wave=None))
        self.assertEqual(b.view()["last"]["dp"], 1)


if __name__ == "__main__":
    unittest.main()
