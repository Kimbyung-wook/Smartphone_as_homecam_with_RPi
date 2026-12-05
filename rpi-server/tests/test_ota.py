"""공기계 앱 업데이트(OTA): 제안 → 공기계에서 승인 → APK 보내기. 공기계는 camsim."""

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam import ota
from homecam.camclient import CameraClient
from homecam.state import State

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sim"))
import camsim  # noqa: E402

from tests.test_server import start, wait_for  # noqa: E402

TOKEN = "t" * 32


def write_offer(d: Path, version: str, data: bytes, **over):
    (d / "app.apk").write_bytes(data)
    offer = {"version": version, "version_code": ota.version_code(version), "build_date": "2026-12-05",
             "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), **over}
    (d / "offer.json").write_text(json.dumps(offer), encoding="utf-8")


class OtaUnitTest(unittest.TestCase):
    def test_version_code(self):
        self.assertEqual(ota.version_code("1.2.3"), 10203)
        for bad in ("1.2", "1.100.0", "a.b.c", None, 1):
            self.assertEqual(ota.version_code(bad), -1)

    def test_check_offer(self):
        ok = {"version": "0.4.0", "version_code": 400, "build_date": "2026-12-05", "size": 10, "sha256": "a" * 64}
        self.assertIsNotNone(ota.check_offer(ok))
        for k, v in (("version_code", 401), ("size", 0), ("size", 200 * 1024 * 1024), ("sha256", "x"),
                     ("build_date", "12/05"), ("version", "0.4")):
            self.assertIsNone(ota.check_offer({**ok, k: v}), k)

    def test_reload_rejects_mismatch(self):
        with tempfile.TemporaryDirectory() as d:
            write_offer(Path(d), "9.0.0", b"PK" + os.urandom(1000), sha256="0" * 64)
            o = ota.Ota(None, None, Path(d))
            o.reload(force=True)
            self.assertIsNone(o.offer)


class OtaFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = camsim.FakeCamera(1, Path(self.tmp.name) / "cache", None)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(self.fake, TOKEN))
        srv.daemon_threads = True
        port = start(srv)
        self.addCleanup(srv.shutdown)
        self.state = State(30, 15, 60)
        self.cam = CameraClient(self.state, TOKEN, f"http://127.0.0.1:{port}")
        self.dir = Path(self.tmp.name) / "ota"
        self.dir.mkdir()
        self.ota = ota.Ota(self.cam, self.state, self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def status(self):
        return {k: v for k, v in self.fake.status().items()}

    def test_offer_approve_send(self):
        data = b"PK" + os.urandom(300_000)
        write_offer(self.dir, "9.0.0", data)
        self.ota.reload(force=True)
        self.assertEqual(self.ota.offer["version"], "9.0.0")
        self.assertEqual(self.ota.web_status(self.status())["available"], "9.0.0")
        # 1. 제안
        self.ota.on_camera_status(self.status())
        self.assertTrue(wait_for(lambda: self.fake.update["state"] == "offered"))
        # 승인 전에는 보내지 않는다
        self.ota.on_camera_status(self.status())
        time.sleep(0.3)
        self.assertEqual(self.fake.update["state"], "offered")
        # 2. 사람이 공기계에서 승인
        self.fake.update["state"] = "requested"
        # 3. RPi가 APK 를 보낸다 → 공기계가 해시를 확인하고 설치
        self.ota.on_camera_status(self.status())
        self.assertTrue(wait_for(lambda: self.fake.app_version == "9.0.0", timeout=8))
        self.assertEqual(self.ota._last_send, "보냄")
        self.assertIsNone(self.ota.web_status(self.status())["available"])

    def test_no_offer_when_up_to_date(self):
        write_offer(self.dir, "0.0.1", b"PK" + os.urandom(100))
        self.ota.reload(force=True)
        self.ota.on_camera_status(self.status())
        time.sleep(0.3)
        self.assertEqual(self.fake.update["state"], "none")
        self.assertIsNone(self.ota.web_status(self.status())["available"])

    def test_reoffer_after_reconnect(self):
        write_offer(self.dir, "9.0.0", b"PK" + os.urandom(100))
        self.ota.reload(force=True)
        self.ota.on_camera_status(self.status())
        self.assertTrue(wait_for(lambda: self.ota._offered is not None))
        # 공기계 앱이 다시 켜져 제안을 잊음 → 다시 연결되면 다시 보낸다
        self.fake.update.update(state="none", offer=None)
        self.ota.on_connect()
        self.ota.on_camera_status(self.status())
        self.assertTrue(wait_for(lambda: self.fake.update["state"] == "offered"))


if __name__ == "__main__":
    unittest.main()
