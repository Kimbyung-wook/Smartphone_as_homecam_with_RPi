"""화면 회전 저장(VIEW-10). 기본은 자동(공기계 자세를 따름)."""

import tempfile
import unittest
from pathlib import Path

from homecam.viewprefs import ViewPrefs

AUTO0 = {"rotation": "auto", "effective": 0, "upright": None}


class ViewPrefsTest(unittest.TestCase):
    def test_persist_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "view.json"
            v = ViewPrefs(p)
            self.assertEqual(v.get(), AUTO0)
            self.assertEqual(v.set(270), {"rotation": 270, "effective": 270, "upright": None})
            self.assertTrue(p.exists())
            self.assertEqual(ViewPrefs(p).get()["rotation"], 270)
            v.set("auto")
            self.assertEqual(ViewPrefs(p).get(), AUTO0)

    def test_auto_follows_upright(self):
        v = ViewPrefs(None)
        self.assertEqual(v.get(90), {"rotation": "auto", "effective": 90, "upright": 90})
        self.assertEqual(v.get(None)["effective"], 0)        # 자세를 모르면 0°
        self.assertEqual(v.get(45)["effective"], 0)          # 이상한 값은 모르는 것으로
        v.set(180)
        self.assertEqual(v.get(90)["effective"], 180)        # 수동이면 고른 값

    def test_bad_values(self):
        v = ViewPrefs(None)
        for bad in (45, -90, 360, "90", "Auto", True, None, 90.5, 90.0):
            self.assertIsNone(v.set(bad))
        self.assertEqual(v.get(), AUTO0)

    def test_broken_file_uses_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "view.json"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(ViewPrefs(p).get(), AUTO0)
            p.write_text('{"rotation": 45}', encoding="utf-8")
            self.assertEqual(ViewPrefs(p).get(), AUTO0)
            p.write_text('{"rotation": 90}', encoding="utf-8")    # 예전에 고른 수동 값은 그대로
            self.assertEqual(ViewPrefs(p).get()["rotation"], 90)


if __name__ == "__main__":
    unittest.main()
