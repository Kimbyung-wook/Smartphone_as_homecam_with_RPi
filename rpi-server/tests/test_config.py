"""설정 읽기: 옛 [camera] 하나와 [[camera]] 여러 대."""

import tempfile
import unittest
from pathlib import Path

from homecam.config import ConfigError, check_ready, load

BASE = """
[web]
password_hash = "x"
[hub]
token = "%s"
""" % ("h" * 32)


def cfg_of(text):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "c.toml"
        p.write_text(BASE + text, encoding="utf-8")
        return load(p)


class CameraConfigTest(unittest.TestCase):
    def test_single_legacy(self):
        c = cfg_of('[camera]\nbase_url = "http://cam:8080/"\ntoken = "%s"\noffline_after_s = 20\n' % ("c" * 32))
        self.assertEqual([(x.id, x.base_url) for x in c.cameras], [("cam1", "http://cam:8080")])
        self.assertEqual((c.camera_base_url, c.camera_token, c.camera_timeout_s), ("http://cam:8080", "c" * 32, 20.0))
        self.assertEqual([p for p in check_ready(c) if "camera" in p], [])

    def test_many(self):
        c = cfg_of('[[camera]]\nid = "living"\nname = "거실"\nbase_url = "http://a:1"\ntoken = "%s"\n'
                   '[[camera]]\nid = "door"\nbase_url = "http://b:2"\ntoken = "short"\n' % ("c" * 32))
        self.assertEqual([(x.id, x.name) for x in c.cameras], [("living", "거실"), ("door", "")])
        self.assertEqual((c.camera_base_url, c.camera_token), ("http://a:1", "c" * 32))   # 첫 공기계
        self.assertEqual([p for p in check_ready(c) if "camera" in p], ["camera.token(door) 이 비었거나 짧습니다 (python -m homecam gen-token)"])

    def test_bad(self):
        for text, msg in (('[[camera]]\nid = "A B"\n', "id"),
                          ('[[camera]]\nid = "a"\n[[camera]]\nid = "a"\n', "겹칩니다"),
                          ('[[camera]]\nid = "a"\nbase_url = "https://a"\n', "base_url")):
            with self.assertRaises(ConfigError) as cm:
                cfg_of(text)
            self.assertIn(msg, str(cm.exception))


if __name__ == "__main__":
    unittest.main()
