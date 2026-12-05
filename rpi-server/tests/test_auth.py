"""세션 키·로그아웃 목록 저장(SECR-07), 로그인 시도 제한(SECR-05)."""

import os
import tempfile
import unittest
from pathlib import Path

from homecam.auth import LoginLimiter, Sessions, hash_password, verify_password


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class SessionsTest(unittest.TestCase):
    def test_key_is_random_not_from_hash(self):
        h = hash_password("pw-for-test")
        a, b = Sessions(h, 30), Sessions(h, 30)
        self.assertNotEqual(a.key, b.key)              # 해시만으로는 같은 키를 만들 수 없다
        self.assertEqual(b.check(a.create()), "bad")

    def test_key_and_revoked_survive_restart(self):
        h = hash_password("pw-for-test")
        with tempfile.TemporaryDirectory() as d:
            a = Sessions(h, 30, state_dir=Path(d))
            keep, gone = a.create(), a.create()
            a.revoke(gone)
            if os.name == "posix":
                self.assertEqual((Path(d) / "session.key").stat().st_mode & 0o777, 0o600)
            b = Sessions(h, 30, state_dir=Path(d))      # 재시작
            self.assertEqual(b.check(keep), "ok")
            self.assertEqual(b.check(gone), "revoked")   # 로그아웃한 쿠키는 재시작 뒤에도 무효
            # 비밀번호를 바꾸면 모두 무효
            self.assertEqual(Sessions(hash_password("other-pw"), 30, state_dir=Path(d)).check(keep), "bad")

    def test_rotate_logs_out_everyone(self):
        with tempfile.TemporaryDirectory() as d:
            a = Sessions("x", 30, state_dir=Path(d))
            old = a.create()
            a.rotate()
            self.assertEqual(a.check(old), "bad")
            new = a.create()
            self.assertEqual(Sessions("x", 30, state_dir=Path(d)).check(new), "ok")
            self.assertEqual(Sessions("x", 30, state_dir=Path(d)).check(old), "bad")

    def test_broken_key_file_makes_new(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "session.key").write_bytes(b"short")
            (Path(d) / "revoked.json").write_text("{bad", encoding="utf-8")
            s = Sessions("x", 30, state_dir=Path(d))
            self.assertEqual(s.check(s.create()), "ok")
            self.assertEqual(len((Path(d) / "session.key").read_bytes()), 32)


class LimiterTest(unittest.TestCase):
    def test_per_ip(self):
        c = Clock()
        lim = LoginLimiter(clock=c)
        for _ in range(5):
            self.assertIsNone(lim.blocked("192.0.2.1"))
            lim.failed("192.0.2.1")
        self.assertEqual(lim.blocked("192.0.2.1"), "ip")
        self.assertIsNone(lim.blocked("192.0.2.2"))
        c.t += 301
        self.assertIsNone(lim.blocked("192.0.2.1"))

    def test_global(self):
        c = Clock()
        lim = LoginLimiter(global_max=20, global_window_s=60, clock=c)
        for i in range(20):                              # 여러 IP에서 조금씩
            lim.failed(f"192.0.2.{i}")
        self.assertEqual(lim.blocked("192.0.2.200"), "global")
        c.t += 61
        self.assertIsNone(lim.blocked("192.0.2.200"))

    def test_long_password_rejected_fast(self):
        self.assertFalse(verify_password("a" * 5000, hash_password("pw-for-test")))


if __name__ == "__main__":
    unittest.main()
