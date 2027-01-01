"""줌에 맞춰 호흡 측정 영역 옮기기(roifollow) 계산·기억 시험."""

import json
import tempfile
import unittest
from pathlib import Path

from homecam.roifollow import RoiFollow, same_roi, scale_roi


def cfg(roi, zoom=1.0, lens=""):
    return {"version": 1, "breath_roi": roi, "zoom": zoom, "lens_id": lens}


class Step:
    """공기계 흉내: 받은 값을 그대로 저장한다(범위 검사 없음)."""

    def __init__(self, f: RoiFollow, roi, zoom=1.0, lens=""):
        self.f, self.c = f, cfg(roi, zoom, lens)

    def put(self, body):
        p = self.f.plan(self.c, body)
        send = {**body, "breath_roi": p["roi"]} if p and p["changed"] else body
        self.c = {**self.c, **send}
        if "breath_roi" in body:
            self.f.drawn(self.c["breath_roi"], self.c)
        elif p:
            self.f.applied(p, self.c)
        return p

    def draw(self, roi):
        return self.put({"breath_roi": roi})


def close(tc, a, b):
    tc.assertTrue(same_roi(a, b), f"{a} != {b}")


class ScaleTest(unittest.TestCase):
    def test_formula(self):
        close(self, scale_roi([0.3, 0.3, 0.2, 0.2], 2)[0], [0.1, 0.1, 0.4, 0.4])
        close(self, scale_roi([0.1, 0.1, 0.4, 0.4], 0.5)[0], [0.3, 0.3, 0.2, 0.2])

    def test_clip_and_limits(self):
        close(self, scale_roi([0.05, 0.1, 0.3, 0.3], 1.5)[0], [0, 0, 0.275, 0.35])   # 왼쪽·위가 잘림
        self.assertEqual(scale_roi([0.1, 0.4, 0.2, 0.2], 2.4), (None, "too_small"))   # 너비 0.02
        self.assertEqual(scale_roi([0.0, 0.4, 0.1, 0.2], 3), (None, "outside"))
        # 반올림해도 x + w ≤ 1(공기계 검사), 모두 0~1
        for k in (1.1, 1.7, 2.3, 3.9):
            r, _ = scale_roi([1 / 3, 1 / 7, 2 / 3, 6 / 7], k)
            self.assertLessEqual(r[0] + r[2], 1)
            self.assertLessEqual(r[1] + r[3], 1)
            self.assertTrue(all(0 <= v <= 1 for v in r))


class FollowTest(unittest.TestCase):
    def setUp(self):
        self.f = RoiFollow(None)

    def test_1_15_1_restores_clipped(self):
        R = [0.05, 0.1, 0.3, 0.3]
        s = Step(self.f, None)
        s.draw(R)
        s.put({"zoom": 1.5})
        close(self, s.c["breath_roi"], [0, 0, 0.275, 0.35])
        s.put({"zoom": 1.0})
        self.assertEqual(s.c["breath_roi"], R)   # 잘린 부분까지 처음 영역 그대로
        self.assertIsNone(self.f.view()["redraw"])

    def test_1_2_15_from_drawn(self):
        R = [0.1, 0.4, 0.2, 0.2]
        s = Step(self.f, None)
        s.draw(R)
        s.put({"zoom": 2.0})
        close(self, s.c["breath_roi"], [0, 0.3, 0.1, 0.4])
        s.put({"zoom": 1.5})
        close(self, s.c["breath_roi"], [0, 0.35, 0.2, 0.3])   # 2배 값을 줄인 [0.125, …] 가 아니라 그린 영역에서
        s.put({"zoom": 1.0})
        self.assertEqual(s.c["breath_roi"], R)

    def test_drawn_at_zoom(self):
        s = Step(self.f, None, zoom=2.0)
        s.draw([0.1, 0.1, 0.4, 0.4])     # 2배에서 그림
        s.put({"zoom": 1.0})
        close(self, s.c["breath_roi"], [0.3, 0.3, 0.2, 0.2])
        s.put({"zoom": 2.0})
        close(self, s.c["breath_roi"], [0.1, 0.1, 0.4, 0.4])

    def test_too_small_then_back(self):
        R = [0.1, 0.4, 0.2, 0.2]
        s = Step(self.f, None)
        s.draw(R)
        p = s.put({"zoom": 2.4})
        self.assertEqual((p["roi"], p["reason"]), (None, "too_small"))
        self.assertEqual((s.c["zoom"], s.c["breath_roi"]), (2.4, None))   # 줌은 바뀌고 영역은 비움
        self.assertEqual(self.f.view(), {"redraw": "too_small"})
        s.put({"zoom": 3.0})
        self.assertEqual(self.f.view(), {"redraw": "outside"})
        s.put({"zoom": 1.0})
        self.assertEqual(s.c["breath_roi"], R)   # 기준으로 돌아오면 다시 옮겨짐
        self.assertIsNone(self.f.view()["redraw"])

    def test_no_roi(self):
        s = Step(self.f, None)
        self.assertIsNone(s.put({"zoom": 2.0}))
        self.assertIsNone(s.c["breath_roi"])
        self.assertIsNone(self.f.base)

    def test_clear_drops_memory(self):
        s = Step(self.f, None)
        s.draw([0.1, 0.4, 0.2, 0.2])
        s.put({"zoom": 2.4})            # 옮기지 못함(기억은 남음)
        s.draw(None)                     # 지움
        self.assertEqual((self.f.base, self.f.view()["redraw"]), (None, None))
        s.put({"zoom": 1.0})
        self.assertIsNone(s.c["breath_roi"])

    def test_redraw_resets(self):
        s = Step(self.f, None)
        s.draw([0.1, 0.4, 0.2, 0.2])
        s.put({"zoom": 2.4})
        s.draw([0.3, 0.3, 0.3, 0.3])     # 2.4배에서 새로 그림
        self.assertIsNone(self.f.view()["redraw"])
        s.put({"zoom": 1.2})
        close(self, s.c["breath_roi"], scale_roi([0.3, 0.3, 0.3, 0.3], 0.5)[0])

    def test_changed_elsewhere_rebases(self):
        s = Step(self.f, None)
        s.draw([0.05, 0.1, 0.3, 0.3])
        s.put({"zoom": 1.5})
        s.c = {**s.c, "breath_roi": [0.4, 0.4, 0.2, 0.2]}   # 공기계에서 다른 값으로 바뀜
        s.put({"zoom": 1.0})
        close(self, s.c["breath_roi"], scale_roi([0.4, 0.4, 0.2, 0.2], 1 / 1.5)[0])   # 지금 값(1.5배)을 기준으로

    def test_lens_change(self):
        R = [0.3, 0.3, 0.2, 0.2]
        s = Step(self.f, None, lens="cam-0")
        s.draw(R)
        p = s.put({"lens_id": "cam-2"})
        self.assertEqual((p["roi"], p["reason"]), (None, "lens"))
        self.assertIsNone(s.c["breath_roi"])
        self.assertEqual(self.f.view(), {"redraw": "lens"})
        s.put({"zoom": 1.5})                       # 다른 렌즈에서 줌만 바꿔도 옮기지 않음
        self.assertEqual(self.f.view(), {"redraw": "lens"})
        s.put({"lens_id": "cam-0", "zoom": 1.0})   # 그린 렌즈·줌으로 돌아오면 다시
        self.assertEqual(s.c["breath_roi"], R)
        self.assertIsNone(self.f.view()["redraw"])

    def test_same_zoom_and_draw_with_zoom_untouched(self):
        s = Step(self.f, [0.3, 0.3, 0.2, 0.2])
        p = s.put({"zoom": 1.0})
        self.assertFalse(p["changed"])            # 같은 값은 다시 보내지 않음(공기계가 처음부터 다시 잼)
        self.assertIsNone(self.f.plan(s.c, {"zoom": 2.0, "breath_roi": [0.1, 0.1, 0.5, 0.5]}))   # 함께 그린 값이 우선
        self.assertIsNone(self.f.plan(s.c, {"night_mode": "on"}))
        self.assertIsNone(self.f.plan(None, {"zoom": 2.0}))
        self.assertIsNone(RoiFollow(None).plan({**s.c, "zoom": None}, {"zoom": 2.0}))   # 기억 없이 줌을 모름(렌즈 시험 전)

    def test_restart_keeps_memory(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "roi_follow.json"
            f = RoiFollow(path)
            s = Step(f, None)
            s.draw([0.05, 0.1, 0.3, 0.3])
            s.put({"zoom": 1.5})
            f2 = RoiFollow(path)             # 다시 시작
            self.assertEqual((f2.base, f2.sent, f2.redraw), (f.base, f.sent, f.redraw))
            s.f = f2
            s.put({"zoom": 1.0})
            self.assertEqual(s.c["breath_roi"], [0.05, 0.1, 0.3, 0.3])
            s.put({"zoom": 3.5})
            self.assertEqual(RoiFollow(path).view(), {"redraw": "outside"})
            s.draw(None)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {})
            path.write_text("{bad", encoding="utf-8")
            self.assertIsNone(RoiFollow(path).base)   # 깨진 파일은 기억 없음으로
            path.write_text(json.dumps({"base": {"roi": [0, 0, 2, 1], "zoom": 1, "lens": ""}}), encoding="utf-8")
            self.assertIsNone(RoiFollow(path).base)


if __name__ == "__main__":
    unittest.main()
