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


def load_text(text):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "c.toml"
        p.write_text(text, encoding="utf-8")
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

    def test_admin_hash_only_in_web(self):
        cam = '[camera]\nbase_url = "http://a:1"\n'
        self.assertEqual(cfg_of(cam).admin_password_hash, "")
        good = load_text('[web]\npassword_hash = "x"\nadmin_password_hash = "y"\n' + cam)
        self.assertEqual(good.admin_password_hash, "y")
        # [web] 밖(맨 위, 다른 표, [[camera]] 안)에 두면 손님 모드가 꺼진 채로 돌지 않게 시작을 막는다
        for text in ('admin_password_hash = "y"\n[web]\npassword_hash = "x"\n' + cam,
                     '[web]\npassword_hash = "x"\n[hub]\nadmin_password_hash = "y"\n' + cam,
                     '[web]\npassword_hash = "x"\n[[camera]]\nid = "a"\nadmin_password_hash = "y"\n'):
            with self.assertRaises(ConfigError) as cm:
                load_text(text)
            self.assertIn("[web]", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


class SetAdminPasswordTest(unittest.TestCase):
    """관리자 암호(손님 모드) 명령: 12자 이상, 웹 암호와 다르게, 설정 [web] 에 해시만 쓴다."""

    def run_cmd(self, path, a, b):
        import getpass
        from homecam import __main__ as m
        it = iter([a, b])
        old = getpass.getpass
        getpass.getpass = lambda prompt="": next(it)
        try:
            return m.main(["set-admin-password", "--config", str(path)])
        finally:
            getpass.getpass = old

    def test_set_admin_password(self):
        import tempfile
        import tomllib
        from pathlib import Path
        from homecam.auth import hash_password, verify_password
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text((Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8")
                         .replace('password_hash = ""', f'password_hash = "{hash_password("web-pass-1234567")}"', 1),
                         encoding="utf-8")
            self.assertEqual(self.run_cmd(p, "short", "short"), 2)
            self.assertEqual(self.run_cmd(p, "web-pass-1234567", "web-pass-1234567"), 2)
            self.assertEqual(self.run_cmd(p, "admin-pass-12345", "admin-pass-1234X"), 2)
            self.assertEqual(tomllib.loads(p.read_text(encoding="utf-8"))["web"]["admin_password_hash"], "")
            self.assertEqual(self.run_cmd(p, "admin-pass-12345", "admin-pass-12345"), 0)
            self.assertEqual(self.run_cmd(p, "admin-pass-67890", "admin-pass-67890"), 0)   # 바꾸기
            web = tomllib.loads(p.read_text(encoding="utf-8"))["web"]
            self.assertTrue(verify_password("admin-pass-67890", web["admin_password_hash"]))
            self.assertTrue(verify_password("web-pass-1234567", web["password_hash"]))       # 웹 암호는 그대로
