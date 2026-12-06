"""웹 HTTPS 시험(TBD-06). 웹은 HTTPS 포트, 허브 /hub/ 는 HTTP 포트로만 받는지 본다.

시험용 CA·서버 인증서를 임시 폴더에 openssl 로 만든다. openssl 이 없으면 건너뛴다.
"""

import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from homecam.auth import hash_password
from homecam.config import Config, check_ready
from homecam.server import App, make_server, make_tls_server

OPENSSL = shutil.which("openssl")


def make_certs(d: Path):
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}   # Git Bash 의 openssl 이 /CN= 을 경로로 바꾸지 않게

    def run(*args):
        subprocess.run([OPENSSL, *args], check=True, capture_output=True, env=env, cwd=d)

    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "ca.key")
    run("req", "-x509", "-new", "-key", "ca.key", "-sha256", "-days", "30", "-subj", "/CN=Test CA",
        "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign",
        "-out", "ca.crt")
    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "server.key")
    run("req", "-new", "-key", "server.key", "-subj", "/CN=Homecam", "-out", "server.csr")
    (d / "ext.cnf").write_text("basicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n"
                               "subjectAltName=IP:127.0.0.1\n")
    run("x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
        "-sha256", "-days", "20", "-extfile", "ext.cnf", "-out", "server.crt")


@unittest.skipUnless(OPENSSL, "openssl 없음")
class TlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        make_certs(d)
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=hash_password("pw-for-test"),
                         admin_password_hash=hash_password("admin-pw-for-test-12"),
                         hub_allow=["127.0.0.1"], hub_token="h" * 32, camera_token="c" * 32,
                         camera_base_url="http://127.0.0.1:9", tls_enabled=True,
                         tls_cert_file=str(d / "server.crt"), tls_key_file=str(d / "server.key"),
                         tls_ca_file=str(d / "ca.crt"))
        cls.app = App(cls.cfg)
        cls.tls_srv = make_tls_server(cls.app, port=0)
        cls.tls_port = cls.tls_srv.server_address[1]
        cls.cfg.tls_port = cls.tls_port      # HTTP → HTTPS 안내 주소에 쓰인다
        cls.srv = make_server(cls.app)
        cls.port = cls.srv.server_address[1]
        for s in (cls.srv, cls.tls_srv):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.ctx = ssl.create_default_context(cafile=str(d / "ca.crt"))   # IP 이름 검사까지 함

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv, cls.tls_srv):
            s.shutdown()
            s.server_close()
        cls.tmp.cleanup()

    def https(self, method, path, body=None, headers=None):
        c = http.client.HTTPSConnection("127.0.0.1", self.tls_port, context=self.ctx, timeout=5)
        headers = dict(headers or {})
        if method in ("POST", "PUT", "DELETE") and "Origin" not in headers:
            headers["Origin"] = f"https://127.0.0.1:{self.tls_port}"   # 브라우저처럼 같은 출처
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def http(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_ready_needs_files(self):
        self.assertEqual(check_ready(self.cfg), [])
        bad = Config(**{**self.cfg.__dict__, "tls_ca_file": str(Path(self.tmp.name) / "none.crt")})
        self.assertTrue(any("tls.ca_file" in p for p in check_ready(bad)))

    def test_https_web_and_http_redirect(self):
        r, _ = self.https("GET", "/login")
        self.assertEqual(r.status, 200)
        r, _ = self.http("GET", "/api/state?x=1")
        self.assertEqual((r.status, r.getheader("Location")),
                         (308, f"https://127.0.0.1:{self.tls_port}/api/state?x=1"))
        r, _ = self.http("GET", "/", headers={"Host": "[::1]:8080"})
        self.assertEqual(r.getheader("Location"), f"https://[::1]:{self.tls_port}/")
        r, _ = self.http("POST", "/api/login", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(r.status, 308)   # 비밀번호가 HTTP 로 처리되지 않는다
        r, _ = self.http("GET", "/", headers={"Host": "evil example"})
        self.assertEqual(r.status, 400)

    def test_hsts_only_on_https(self):
        # NET-06: 기본은 끔(센서 수집기와 같은 호스트, PM 결정). 켜면 HTTPS 응답에만 max-age 하나
        self.assertEqual(self.app.cfg.tls_hsts_max_age, 0)
        r, _ = self.https("GET", "/login")
        self.assertIsNone(r.getheader("Strict-Transport-Security"))
        self.app.cfg.tls_hsts_max_age = 31536000
        try:
            r, _ = self.https("GET", "/login")
            self.assertEqual(r.getheader("Strict-Transport-Security"), "max-age=31536000")   # includeSubDomains·preload 없음
            r, _ = self.https("GET", "/api/state")   # 로그인 전 401 도
            self.assertEqual(r.getheader("Strict-Transport-Security"), "max-age=31536000")
            for path in ("/hub/status", "/api/state"):
                r, _ = self.http("GET", path)
                self.assertIsNone(r.getheader("Strict-Transport-Security"), path)
            c = http.client.HTTPConnection("127.0.0.1", self.tls_port, timeout=5)   # HTTPS 포트에 평문
            c.request("GET", "/")
            r = c.getresponse()
            r.read()
            c.close()
            self.assertIsNone(r.getheader("Strict-Transport-Security"))
        finally:
            self.app.cfg.tls_hsts_max_age = 0

    def test_plain_http_on_tls_port_redirects(self):
        # 주소창에 "주소:8443"만 치면 브라우저가 http 로 붙는다. 끊지 말고 https 로 보낸다
        c = http.client.HTTPConnection("127.0.0.1", self.tls_port, timeout=5)
        c.request("GET", "/api/state?x=1")
        r = c.getresponse()
        r.read()
        c.close()
        self.assertEqual((r.status, r.getheader("Location")),
                         (308, f"https://127.0.0.1:{self.tls_port}/api/state?x=1"))
        self.assertIsNone(r.getheader("Set-Cookie"))
        # Host 가 이상하면 서버가 받은 주소로
        c = http.client.HTTPConnection("127.0.0.1", self.tls_port, timeout=5)
        c.request("GET", "/", headers={"Host": "evil example"})
        r = c.getresponse()
        r.read()
        c.close()
        self.assertEqual(r.getheader("Location"), f"https://127.0.0.1:{self.tls_port}/")
        # HTTP 가 아닌 것은 그냥 닫는다. 그 뒤에도 HTTPS 는 정상
        with socket.create_connection(("127.0.0.1", self.tls_port), timeout=5) as s:
            s.sendall(b"hello\r\n\r\n")
            self.assertEqual(s.recv(100), b"")
        r, _ = self.https("GET", "/login")
        self.assertEqual(r.status, 200)

    def test_hub_stays_http(self):
        r, data = self.http("GET", "/hub/status")
        self.assertEqual(r.status, 200)
        self.assertIn("call_allow_remaining_s", json.loads(data))
        r, _ = self.https("GET", "/hub/status")
        self.assertEqual(r.status, 404)   # 허브는 HTTP 포트만(PM 결정)

    def test_untrusted_client_rejected(self):
        c = http.client.HTTPSConnection("127.0.0.1", self.tls_port, context=ssl.create_default_context(), timeout=5)
        with self.assertRaises(ssl.SSLCertVerificationError):
            c.request("GET", "/")
        c.close()

    def test_secure_cookie_and_ca_download(self):
        r, _ = self.https("GET", "/api/ca.crt")
        self.assertEqual(r.status, 401)   # 로그인 뒤에만
        r, _ = self.https("POST", "/api/login", json.dumps({"password": "pw-for-test"}).encode(),
                          {"Content-Type": "application/json"})
        self.assertEqual(r.status, 200)
        cookie = r.getheader("Set-Cookie")
        self.assertIn("Secure", cookie)
        ck = {"Cookie": cookie.split(";")[0]}
        r, data = self.https("GET", "/api/ca.crt", headers=ck)
        self.assertEqual(r.status, 200)
        self.assertTrue(data.startswith(b"-----BEGIN CERTIFICATE-----"))
        self.assertNotIn(b"PRIVATE", data)
        self.assertIn("attachment", r.getheader("Content-Disposition"))
        r, data = self.https("GET", "/api/system", headers=ck)
        self.assertEqual(r.status, 403)   # 상태(시스템) 정보는 관리자만(손님 모드)
        r, _ = self.https("POST", "/api/elevate", json.dumps({"password": "admin-pw-for-test-12"}).encode(),
                          {**ck, "Content-Type": "application/json"})
        self.assertEqual(r.status, 200)
        self.assertIn("Secure", r.getheader("Set-Cookie"))
        ck = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
        r, data = self.https("GET", "/api/system", headers=ck)
        tls = json.loads(data)["tls"]
        self.assertTrue(tls["enabled"])
        self.assertIn(tls["cert_days_left"], (18, 19))
        self.assertEqual(len(tls["ca_sha256"].split(":")), 32)

    def test_garbage_handshake_does_not_block(self):
        import socket
        s = socket.create_connection(("127.0.0.1", self.tls_port))
        s.sendall(b"\x16\x03\x01\x00\x05hello")   # 깨진 ClientHello
        s.close()
        r, _ = self.https("GET", "/login")
        self.assertEqual(r.status, 200)


if __name__ == "__main__":
    unittest.main()
