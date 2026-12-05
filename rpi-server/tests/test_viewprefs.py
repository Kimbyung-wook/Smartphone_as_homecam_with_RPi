"""화면 회전 저장(VIEW-10)."""

import tempfile
import unittest
from pathlib import Path

from homecam.viewprefs import ViewPrefs


class ViewPrefsTest(unittest.TestCase):
    def test_persist_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "view.json"
            v = ViewPrefs(p)
            self.assertEqual(v.get(), {"rotation": 0})
            self.assertEqual(v.set(270), {"rotation": 270})
            self.assertTrue(p.exists())
            self.assertEqual(ViewPrefs(p).get(), {"rotation": 270})

    def test_bad_values(self):
        v = ViewPrefs(None)
        for bad in (45, -90, 360, "90", True, None, 90.5, 90.0):
            self.assertIsNone(v.set(bad))
        self.assertEqual(v.get(), {"rotation": 0})

    def test_broken_file_uses_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "view.json"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(ViewPrefs(p).get(), {"rotation": 0})
            p.write_text('{"rotation": 45}', encoding="utf-8")
            self.assertEqual(ViewPrefs(p).get(), {"rotation": 0})


if __name__ == "__main__":
    unittest.main()
