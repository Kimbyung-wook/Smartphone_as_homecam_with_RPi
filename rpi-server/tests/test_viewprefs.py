"""화면 회전 저장(VIEW-10). 기본은 자동(공기계 자세를 따름)."""

import tempfile
import unittest
from pathlib import Path

from homecam.viewprefs import ViewPrefs

NOFLIP = {"flip_h": False, "flip_v": False}
AUTO0 = {"rotation": "auto", "effective": 0, "upright": None, "held": False, **NOFLIP}


class ViewPrefsTest(unittest.TestCase):
    def test_persist_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "view.json"
            v = ViewPrefs(p)
            self.assertEqual(v.get(), AUTO0)
            self.assertEqual(v.set(270), {"rotation": 270, "effective": 270, "upright": None, "held": False, **NOFLIP})
            self.assertTrue(p.exists())
            self.assertEqual(ViewPrefs(p).get()["rotation"], 270)
            v.set("auto")
            # 자동인데 자세를 모르면 직전에 돌렸던 270°를 유지한다
            self.assertEqual(ViewPrefs(p).get(), {"rotation": "auto", "effective": 270, "upright": None, "held": True, **NOFLIP})

    def test_auto_follows_upright(self):
        v = ViewPrefs(None)
        self.assertEqual(v.get(None), AUTO0)                 # 한 번도 자세를 받은 적이 없으면 0°
        self.assertEqual(v.get(90), {"rotation": "auto", "effective": 90, "upright": 90, "held": False, **NOFLIP})
        self.assertEqual(v.get(None), {"rotation": "auto", "effective": 90, "upright": None, "held": True, **NOFLIP})
        self.assertEqual(v.get(45)["effective"], 90)         # 이상한 값은 모르는 것으로
        v.set(180)
        self.assertEqual(v.get(90)["effective"], 180)        # 수동이면 고른 값
        v.set("auto")
        self.assertEqual(v.get(None)["effective"], 180)      # 수동에서 자동으로: 직전 각도 유지

    def test_last_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "view.json"
            ViewPrefs(p).get(270)                             # 자동으로 270° 돌려 봄
            w = ViewPrefs(p)                                  # 재시작, 공기계는 누워 있음
            self.assertEqual(w.get(None), {"rotation": "auto", "effective": 270, "upright": None, "held": True, **NOFLIP})
            self.assertEqual(w.get(0)["effective"], 0)        # 다시 세우면 따라감
            self.assertEqual(ViewPrefs(p).get(None)["effective"], 0)

    def test_bad_values(self):
        v = ViewPrefs(None)
        for bad in (45, -90, 360, "90", "Auto", True, None, 90.5, 90.0):
            self.assertIsNone(v.set(bad))
        self.assertEqual(v.get(), AUTO0)

    def test_flip(self):
        """좌우·상하 반전: 기본 끔, 보낸 값만 바꾸고, 저장해 다시 읽는다."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "view.json"
            v = ViewPrefs(p)
            out = v.set(flip_h=True)
            self.assertEqual((out["rotation"], out["flip_h"], out["flip_v"]), ("auto", True, False))
            v.set(90)                                         # 회전만 바꾸면 반전은 그대로
            self.assertEqual((v.get()["rotation"], v.get()["flip_h"]), (90, True))
            v.set(flip_v=True, flip_h=False)
            w = ViewPrefs(p).get()
            self.assertEqual((w["rotation"], w["flip_h"], w["flip_v"]), (90, False, True))
            for bad in ({"flip_h": 1}, {"flip_v": "true"}, {"flip_h": None}, {}, {"rotation": 45, "flip_h": True}):
                self.assertIsNone(v.set(**bad), bad)
            self.assertEqual((v.get()["rotation"], v.get()["flip_h"], v.get()["flip_v"]), (90, False, True))

    def test_old_file_without_flip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "view.json"
            p.write_text('{"rotation": 270, "last": 270}', encoding="utf-8")   # 반전이 없던 예전 파일
            self.assertEqual(ViewPrefs(p).get(), {"rotation": 270, "effective": 270, "upright": None, "held": False,
                                                  **NOFLIP})
            p.write_text('{"rotation": 0, "flip_h": 1, "flip_v": "yes"}', encoding="utf-8")   # 이상한 값은 끔
            self.assertEqual(ViewPrefs(p).get()["flip_h"], False)

    def test_broken_file_uses_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "view.json"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(ViewPrefs(p).get(), AUTO0)
            p.write_text('{"rotation": 45, "last": 45}', encoding="utf-8")
            self.assertEqual(ViewPrefs(p).get(), AUTO0)
            p.write_text('{"rotation": 90}', encoding="utf-8")    # 예전에 고른 수동 값은 그대로
            self.assertEqual(ViewPrefs(p).get()["rotation"], 90)


if __name__ == "__main__":
    unittest.main()
