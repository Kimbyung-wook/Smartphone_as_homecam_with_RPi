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


class SetWebPasswordTest(unittest.TestCase):
    """웹(손님) 암호 명령: 10자 이상, 관리자 암호와 다르게, [web] password_hash 만 바꾸고 해시는 출력하지 않는다."""

    def run_cmd(self, path, a, b):
        import contextlib
        import getpass
        import io
        from homecam import __main__ as m
        it = iter([a, b])
        old = getpass.getpass
        getpass.getpass = lambda prompt="": next(it)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = m.main(["set-web-password", "--config", str(path)])
        finally:
            getpass.getpass = old
        self.assertNotIn("scrypt", out.getvalue() + err.getvalue())   # 해시를 화면에 내지 않는다
        return rc

    def test_set_web_password(self):
        import os
        import tempfile
        import tomllib
        from pathlib import Path
        from homecam.auth import hash_password, verify_password
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            text = (Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8")
            text = text.replace('admin_password_hash = ""', f'admin_password_hash = "{hash_password("admin-pass-12345")}"', 1)
            text = text.replace('password_hash = ""', f'password_hash = "{hash_password("old-web-pass")}"', 1)
            p.write_text(text, encoding="utf-8")
            before = tomllib.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(self.run_cmd(p, "short", "short"), 2)                       # 10자 미만
            self.assertEqual(self.run_cmd(p, "nine-char", "nine-char"), 2)               # 9자는 거절
            self.assertEqual(self.run_cmd(p, "new-web-pass", "new-web-pasX"), 2)         # 두 번이 다름
            self.assertEqual(self.run_cmd(p, "admin-pass-12345", "admin-pass-12345"), 2)  # 관리자 암호와 같음
            self.assertEqual(tomllib.loads(p.read_text(encoding="utf-8")), before)      # 거절하면 파일 그대로
            self.assertEqual(self.run_cmd(p, "new-web-pass", "new-web-pass"), 0)
            after = tomllib.loads(p.read_text(encoding="utf-8"))
            self.assertTrue(verify_password("new-web-pass", after["web"]["password_hash"]))
            self.assertFalse(verify_password("old-web-pass", after["web"]["password_hash"]))
            self.assertEqual(after["web"]["admin_password_hash"], before["web"]["admin_password_hash"])   # 관리자 암호는 그대로
            # [web] 밖은 한 글자도 바뀌지 않는다(주석 포함)
            new_text = p.read_text(encoding="utf-8")
            self.assertEqual([l for l in text.splitlines() if not l.startswith("password_hash")],
                             [l for l in new_text.splitlines() if not l.startswith("password_hash")])
            self.assertFalse(os.path.exists(str(p) + ".tmp"))
            if os.name == "posix":
                self.assertEqual(os.stat(p).st_mode & 0o777, 0o640)

    def test_web_hash_inserted_when_missing(self):
        import tempfile
        import tomllib
        from pathlib import Path
        from homecam.__main__ import set_web_hash
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text('[web]\nsession_days = 30\n[hub]\npassword_hash = "x"\n', encoding="utf-8")
            set_web_hash(str(p), "h1")
            raw = tomllib.loads(p.read_text(encoding="utf-8"))
            self.assertEqual((raw["web"]["password_hash"], raw["hub"]["password_hash"]), ("h1", "x"))   # 다른 표는 건드리지 않음


class ScriptPydirTest(unittest.TestCase):
    """암호 스크립트의 PYDIR 판정: 설치본(/opt/homecam)과 저장소 사본(deploy/) 모두 homecam 패키지 폴더를 찾는다."""

    def pydir(self, script, here):
        import re
        import shutil
        import subprocess
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("sh 없음")
        text = (Path(__file__).parent.parent / "deploy" / script).read_text(encoding="utf-8")
        block = re.search(r"# PYDIR 찾기 시작.*?# PYDIR 찾기 끝", text, re.S).group(0)
        r = subprocess.run([sh, "-c", f'HERE="{here.as_posix()}"\n{block}\necho "$PYDIR"'],
                           capture_output=True, text=True)
        return r.stdout.strip()

    def test_installed_and_repo_layouts(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            opt = d / "opt" / "homecam"          # 설치본: /opt/homecam/{homecam/__main__.py, *.sh}
            (opt / "homecam").mkdir(parents=True)
            (opt / "homecam" / "__main__.py").write_text("", encoding="utf-8")
            repo = d / "repo"                    # 저장소 사본: rpi-server/{homecam/__main__.py, deploy/*.sh}
            (repo / "homecam").mkdir(parents=True)
            (repo / "homecam" / "__main__.py").write_text("", encoding="utf-8")
            (repo / "deploy").mkdir()
            for script in ("set-admin-password.sh", "set-web-password.sh", "set-rtsp-password.sh"):
                self.assertEqual(self.pydir(script, opt), opt.as_posix(), script)            # /opt 가 아니라 /opt/homecam
                self.assertEqual(self.pydir(script, repo / "deploy"), (repo / "deploy").as_posix() + "/..", script)


class WebPasswordLengthTest(unittest.TestCase):
    """웹(손님) 암호 최소 길이 10자(사용자 결정 0.3.18). set-web-password 와 hash-password 가 같은 규칙."""

    def run_main(self, args, pw):
        import contextlib
        import getpass
        import io
        from homecam import __main__ as m
        old = getpass.getpass
        getpass.getpass = lambda prompt="": pw
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                return m.main(args), out.getvalue()
        finally:
            getpass.getpass = old

    def test_hash_password_9_rejected_10_ok(self):
        from homecam.auth import verify_password
        self.assertEqual(self.run_main(["hash-password"], "123456789")[0], 2)
        rc, out = self.run_main(["hash-password"], "1234567890")
        self.assertEqual(rc, 0)
        self.assertTrue(verify_password("1234567890", out.strip()))

    def test_set_web_password_10_ok(self):
        import tomllib
        from homecam.auth import hash_password, verify_password
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text('[web]\npassword_hash = "%s"\n' % hash_password("old-pass"), encoding="utf-8")   # 기존 8자 암호도 읽힘
            self.assertEqual(self.run_main(["set-web-password", "--config", str(p)], "123456789")[0], 2)
            self.assertEqual(self.run_main(["set-web-password", "--config", str(p)], "1234567890")[0], 0)
            self.assertTrue(verify_password("1234567890", tomllib.loads(p.read_text(encoding="utf-8"))["web"]["password_hash"]))


class ScriptBackupTest(unittest.TestCase):
    """설정을 바꾸는 스크립트의 백업: /root 에 600, 스크립트마다 다른 이름, 각자 최근 2개만(NET-08, R-06)."""

    SCRIPTS = {"add-camera.sh": "camera", "set-admin-password.sh": "admin", "set-web-password.sh": "web",
               "set-rtsp-password.sh": "rtsp"}

    def text(self, script):
        return (Path(__file__).parent.parent / "deploy" / script).read_text(encoding="utf-8")

    def test_backup_lines(self):
        import re
        for script, kind in self.SCRIPTS.items():
            t = self.text(script)
            self.assertIn(f"BAK=/root/homecam-config.{kind}.$(date +%Y%m%d-%H%M%S).bak", t, script)
            self.assertIn('(umask 077; cp "$CFG" "$BAK")', t, script)
            self.assertIn('chmod 0600 "$BAK"', t, script)
            self.assertNotIn("cp -p", t, script)   # 원래 파일 권한(0640 homecam 그룹)을 백업에 옮기지 않는다
            self.assertTrue(re.search(rf"ls -1 /root/homecam-config\.{kind}\.\*\.bak .*tail -n \+3", t), script)
        self.assertIn('chown root:root "$BAK"', self.text("add-camera.sh"))

    def test_prune_keeps_two_of_own_kind(self):
        import re
        import shutil
        import subprocess
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("sh 없음")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            names = ["homecam-config.20261201-000000.bak"]   # 옛 이름(지우지 않음)
            for kind in self.SCRIPTS.values():
                names += [f"homecam-config.{kind}.2026120{i}-000000.bak" for i in range(1, 5)]
            for n in names:
                (root / n).write_text("x", encoding="utf-8")
            for script, kind in self.SCRIPTS.items():
                line = re.search(r"^ls -1 /root/homecam-config\..*$", self.text(script), re.M).group(0)
                subprocess.run([sh, "-c", line.replace("/root/", root.as_posix() + "/")], check=True)
            left = sorted(p.name for p in root.iterdir())
            want = ["homecam-config.20261201-000000.bak"]
            for kind in self.SCRIPTS.values():
                want += [f"homecam-config.{kind}.20261203-000000.bak", f"homecam-config.{kind}.20261204-000000.bak"]
            self.assertEqual(left, sorted(want))


class RtspConfigTest(unittest.TestCase):
    """[rtsp](ST-04): 기본 끔, 값 확인, 켰는데 암호가 없으면 서비스로 돌리지 않음."""

    def test_default_off(self):
        c = cfg_of("[camera]\nbase_url = \"\"\n")
        self.assertEqual((c.rtsp_enabled, c.rtsp_port, c.rtsp_auth, c.rtsp_audio, c.rtsp_user), (False, 8554, "digest", False, "homecam"))

    def test_example_file_loads_off(self):
        c = load(Path(__file__).parent.parent / "config.example.toml")
        self.assertFalse(c.rtsp_enabled)

    def test_values(self):
        c = cfg_of('[camera]\nbase_url = ""\n[rtsp]\nenabled = true\nport = 8555\nauth = "basic"\n'
                   'allow = ["192.168.0.0/24", "10.0.0.5"]\ndigest_ha1 = "' + "A" * 32 + '"\n')
        self.assertEqual((c.rtsp_port, c.rtsp_auth, c.rtsp_allow, c.rtsp_digest_ha1),
                         (8555, "basic", ["192.168.0.0/24", "10.0.0.5/32"], "a" * 32))

    def test_bad(self):
        for text in ('auth = "md5"', "port = 8080", "port = 8081", 'allow = ["x"]', 'user = "a b"',
                     'digest_ha1 = "zz"', "max_sessions = 0", "max_per_cam = 9"):
            with self.assertRaises(ConfigError, msg=text):
                cfg_of('[camera]\nbase_url = ""\n[rtsp]\nenabled = true\n' + text + "\n")

    def test_ready_needs_secret(self):
        c = cfg_of('[camera]\nbase_url = ""\n[rtsp]\nenabled = true\n')
        self.assertTrue(any("rtsp.digest_ha1" in p for p in check_ready(c)))
        c = cfg_of('[camera]\nbase_url = ""\n[rtsp]\nenabled = true\nauth = "basic"\ndigest_ha1 = "' + "a" * 32 + '"\n')
        self.assertTrue(any("rtsp.password_hash" in p for p in check_ready(c)))
        c = cfg_of('[camera]\nbase_url = ""\n[rtsp]\nenabled = false\n')
        self.assertFalse(any("rtsp" in p for p in check_ready(c)))


class SetRtspPasswordTest(unittest.TestCase):
    """RTSP 전용 암호 명령: 12~64자·주소용 글자만, 웹·관리자 암호와 다르게, [rtsp] 만 바꾸고 켠다. 값을 화면에 내지 않는다."""

    def run_cmd(self, path, a, b):
        import contextlib
        import getpass
        import io
        from homecam import __main__ as m
        it = iter([a, b])
        old = getpass.getpass
        getpass.getpass = lambda prompt="": next(it)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = m.main(["set-rtsp-password", "--config", str(path)])
        finally:
            getpass.getpass = old
        text = out.getvalue() + err.getvalue()
        self.assertNotIn("scrypt", text)
        self.assertNotIn(a, text)
        return rc

    def example(self, d):
        from homecam.auth import hash_password
        p = Path(d) / "c.toml"
        text = (Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8")
        text = text.replace('admin_password_hash = ""', f'admin_password_hash = "{hash_password("admin-pass-12345")}"', 1)
        text = text.replace('password_hash = ""', f'password_hash = "{hash_password("web-pass-12345")}"', 1)
        p.write_text(text, encoding="utf-8")
        return p, text

    def test_set_rtsp_password(self):
        import os
        import tomllib
        from homecam.auth import verify_password
        from homecam.rtsp import digest_ha1
        with tempfile.TemporaryDirectory() as d:
            p, text = self.example(d)
            before = tomllib.loads(text)
            for bad in ("short-pw", "a" * 65, "has space 12345", "has@at-sign-123", "한글암호입니다한글암호"):
                self.assertEqual(self.run_cmd(p, bad, bad), 2, bad)
            self.assertEqual(self.run_cmd(p, "good-pass-1234", "good-pass-123X"), 2)    # 두 번이 다름
            self.assertEqual(self.run_cmd(p, "web-pass-12345", "web-pass-12345"), 2)    # 웹 암호와 같음
            self.assertEqual(self.run_cmd(p, "admin-pass-12345", "admin-pass-12345"), 2)
            self.assertEqual(tomllib.loads(p.read_text(encoding="utf-8")), before)      # 거절하면 그대로
            self.assertEqual(self.run_cmd(p, "good.pass_1234~", "good.pass_1234~"), 0)
            after = tomllib.loads(p.read_text(encoding="utf-8"))
            self.assertTrue(after["rtsp"]["enabled"])
            self.assertEqual(after["rtsp"]["digest_ha1"], digest_ha1("homecam", "good.pass_1234~"))
            self.assertTrue(verify_password("good.pass_1234~", after["rtsp"]["password_hash"]))
            self.assertEqual({k: v for k, v in after.items() if k != "rtsp"}, {k: v for k, v in before.items() if k != "rtsp"})
            self.assertNotIn("good.pass_1234~", p.read_text(encoding="utf-8"))
            load(p)   # 바꾼 파일을 그대로 읽을 수 있다
            self.assertFalse(os.path.exists(str(p) + ".tmp"))

    def test_rtsp_table_created_when_missing(self):
        import tomllib
        from homecam.__main__ import set_rtsp_secret
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text('[web]\npassword_hash = "x"\n[log]\nlevel = "INFO"', encoding="utf-8")   # 끝 줄바꿈 없음(옛 설정)
            set_rtsp_secret(str(p), "a" * 32, "h1")
            raw = tomllib.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(raw["rtsp"], {"digest_ha1": "a" * 32, "password_hash": "h1", "enabled": True})
            self.assertEqual((raw["web"], raw["log"]), ({"password_hash": "x"}, {"level": "INFO"}))

    def test_installed_layout_runs(self):
        """설치본 배치(/opt/homecam/homecam)에서 스크립트와 같은 방식(python3 -E -s, 작업 폴더 PYDIR)으로 돈다(OPS-07)."""
        import shutil
        import subprocess
        import sys
        import tomllib
        with tempfile.TemporaryDirectory() as d:
            opt = Path(d) / "opt" / "homecam"
            shutil.copytree(Path(__file__).parent.parent / "homecam", opt / "homecam",
                            ignore=shutil.ignore_patterns("__pycache__"))
            p, _ = self.example(d)
            r = subprocess.run([sys.executable, "-E", "-s", "-m", "homecam", "set-rtsp-password", "--help"],
                               cwd=opt, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr)
            code = ("import getpass, sys; it = iter(['inst-pass-12345'] * 2); "
                    "getpass.getpass = lambda prompt='': next(it); "
                    "import homecam.__main__ as m; assert m.__file__.startswith(sys.argv[2]), m.__file__; "
                    "sys.exit(m.main(['set-rtsp-password', '--config', sys.argv[1]]))")
            r = subprocess.run([sys.executable, "-E", "-s", "-c", code, str(p), str(opt)],
                               cwd=opt, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(tomllib.loads(p.read_text(encoding="utf-8"))["rtsp"]["enabled"])


class RtspReuseTest(unittest.TestCase):
    """웹·관리자 암호를 RTSP 암호와 같게 정하지 못한다(RT-02, 양방향)."""

    def run_main(self, args, pw):
        import contextlib
        import getpass
        import io
        from homecam import __main__ as m
        old = getpass.getpass
        getpass.getpass = lambda prompt="": pw
        err = io.StringIO()
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                return m.main(args), err.getvalue()
        finally:
            getpass.getpass = old

    def test_web_and_admin_reject_rtsp_password(self):
        from homecam.auth import hash_password
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text(f'[web]\npassword_hash = "{hash_password("web-pass-12345")}"\n'
                         f'admin_password_hash = "{hash_password("admin-pass-12345")}"\n'
                         f'[rtsp]\npassword_hash = "{hash_password("rtsp-pass-12345")}"\n', encoding="utf-8")
            before = p.read_text(encoding="utf-8")
            for cmd in ("set-web-password", "set-admin-password"):
                rc, err = self.run_main([cmd, "--config", str(p)], "rtsp-pass-12345")
                self.assertEqual(rc, 2, cmd)
                self.assertIn("RTSP 암호와 같습니다", err)
            self.assertEqual(p.read_text(encoding="utf-8"), before)
            self.assertEqual(self.run_main(["set-web-password", "--config", str(p)], "other-pass-12345")[0], 0)


class InstallRtspTest(unittest.TestCase):
    """install.sh 와 set-rtsp-password.sh 의 ufw: 집 대역에서만, 홈캠 규칙 이름, 8080 은 열지 않음."""

    def text(self, name):
        return (Path(__file__).parent.parent / "deploy" / name).read_text(encoding="utf-8")

    def test_ufw_lines(self):
        line = 'ufw allow from "$LAN" to any port "$RTSP_PORT" proto tcp comment homecam-rtsp'
        for name in ("install.sh", "set-rtsp-password.sh"):
            t = self.text(name)
            self.assertIn(line, t, name)
            self.assertNotIn("ufw default", t, name)
            self.assertNotIn("ufw enable", t, name)
        self.assertIn('install -m 0755 "$SRC/deploy/set-rtsp-password.sh" /opt/homecam/set-rtsp-password.sh',
                      self.text("install.sh"))
        self.assertIn('if [ "$RTSP_PORT" = 8080 ]', self.text("set-rtsp-password.sh"))

    def test_install_port_parse(self):
        """install.sh 의 포트 읽기: RTSP 꺼짐이면 0(규칙 없음), 켜짐이면 설정의 포트."""
        import re
        import shutil
        import subprocess
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("sh 없음")
        t = self.text("install.sh")
        py = re.search(r"PORTS=\$\(python3 - /etc/homecam/config.toml <<'PY'\n(.*?)\nPY\n", t, re.S).group(1)
        import sys
        for body, want in (("", "8081 8443 0"), ("[rtsp]\nenabled = true\nport = 8600\n", "8081 8443 8600")):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "c.toml"
                p.write_text(body, encoding="utf-8")
                r = subprocess.run([sys.executable, "-", str(p)], input=py, capture_output=True, text=True)
                self.assertEqual(r.stdout.split(), want.split())


class AuditConfigTest(unittest.TestCase):
    """감사 로그 용량: 기본 60MB(하루 약 680KB). 옛 설정의 max_mb 도 그대로 읽고, 범위 밖은 거절"""

    def test_default_and_written(self):
        from homecam.audit import AuditLog
        c = cfg_of("")
        self.assertEqual((c.audit_keep_days, c.audit_max_mb), (90, 60))
        self.assertEqual(AuditLog(None, c.audit_keep_days, c.audit_max_mb * 1024 * 1024).day_max // 1024, 682)
        self.assertEqual(cfg_of("[audit]\nmax_mb = 20\n").audit_max_mb, 20)
        for bad in ("max_mb = 0", "max_mb = 2000", "keep_days = 3"):
            with self.assertRaises(ConfigError):
                cfg_of("[audit]\n%s\n" % bad)

    def test_small_day_cap_warns(self):
        from homecam.audit import AuditLog
        with tempfile.TemporaryDirectory() as d:
            with self.assertLogs("homecam.audit", "WARNING") as logs:
                AuditLog(Path(d), 90, 20 * 1024 * 1024)
            self.assertIn("227 KB", logs.output[0])
            with self.assertNoLogs("homecam.audit", "WARNING"):
                AuditLog(Path(d), 90, 60 * 1024 * 1024)

    def test_example_matches_default(self):
        import tomllib
        ex = tomllib.loads((Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8"))
        self.assertEqual(ex["audit"], {"keep_days": 90, "max_mb": 60})


if __name__ == "__main__":
    unittest.main()
