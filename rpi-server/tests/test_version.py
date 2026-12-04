import tempfile
import unittest
from pathlib import Path

from homecam import version


class VersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = self.root / "rpi-server"
        self.base.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_repo_layout_is_dev(self):
        (self.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        self.assertEqual(version.read(self.base), {"version": "0.1.0", "build_date": "dev"})

    def test_installed_layout(self):
        (self.base / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        (self.base / "BUILD_DATE").write_text("2026-12-04\n", encoding="utf-8")
        (self.root / "VERSION").write_text("9.9.9\n", encoding="utf-8")  # 설치본의 것이 먼저
        self.assertEqual(version.read(self.base), {"version": "0.2.0", "build_date": "2026-12-04"})

    def test_missing_or_bad(self):
        self.assertEqual(version.read(self.base), {"version": "unknown", "build_date": "dev"})
        (self.base / "VERSION").write_text("<script>\n", encoding="utf-8")
        (self.base / "BUILD_DATE").write_text("yesterday\n", encoding="utf-8")
        self.assertEqual(version.read(self.base), {"version": "unknown", "build_date": "dev"})

    def test_real_repo(self):
        info = version.read()
        self.assertRegex(info["version"], version.VERSION_RE)
        self.assertEqual(info["build_date"], "dev")


if __name__ == "__main__":
    unittest.main()
