"""감사 로그(보안 사고 대비 접속·조회·변경 기록): 파일, 해시 체인, 보관, 다시 켜기."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from homecam import audit as audit_mod
from homecam.audit import AuditLog, _clean, session_id


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class AuditTest(unittest.TestCase):
    def test_write_chain_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            a = AuditLog(Path(d))
            a.write("login_ok", "192.0.2.10", ua="시험\n브라우저", sid="abc")
            a.write("live_start", "192.0.2.10", q="lq")
            a.close()
            files = list(Path(d).glob("audit-*.jsonl"))
            self.assertEqual(len(files), 1)
            lines = [json.loads(x) for x in files[0].read_text(encoding="utf-8").splitlines()]
            self.assertEqual([x["ev"] for x in lines], ["login_ok", "live_start"])
            self.assertNotIn("\n", lines[0]["ua"])                  # 제어 문자는 지운다
            self.assertEqual(a.verify(), {"ok": True, "checked": 2, "broken": None})
            # 다시 켜면 체인과 번호를 이어 간다
            b = AuditLog(Path(d))
            self.assertEqual(b.recent(10)[0]["ev"], "live_start")
            b.write("logout", "192.0.2.10")
            b.close()
            self.assertTrue(b.verify()["ok"])
            self.assertEqual(b.recent(1)[0]["seq"], 3)
            self.assertNotIn("h", b.recent(1)[0])                   # 화면에는 해시를 내지 않는다

    def test_tamper_detected(self):
        with tempfile.TemporaryDirectory() as d:
            a = AuditLog(Path(d))
            for i in range(4):
                a.write("rec_view", "192.0.2.10", id=f"seg{i}")
            a.close()
            f = next(Path(d).glob("audit-*.jsonl"))
            lines = f.read_text(encoding="utf-8").splitlines()
            lines[2] = lines[2].replace("192.0.2.10", "192.0.2.99")   # 출발지를 고침
            f.write_text("\n".join(lines) + "\n", encoding="utf-8")
            r = a.verify()
            self.assertFalse(r["ok"])
            self.assertTrue(r["broken"].endswith(":3"))
            del lines[2]                                                # 한 줄을 지움
            f.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertFalse(a.verify()["ok"])

    def test_retention_days_and_size(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1)))
            a = AuditLog(Path(d), keep_days=7, max_bytes=10_000_000, clock=clock)
            a.write("login_ok", "192.0.2.10")
            clock.t += 3 * 86400
            a.write("login_ok", "192.0.2.10")
            clock.t += 6 * 86400                                        # 첫 파일은 9일 전
            a.write("login_ok", "192.0.2.10")
            days = sorted(p.name for p in Path(d).glob("audit-*.jsonl"))
            self.assertEqual(days, ["audit-2026-01-04.jsonl", "audit-2026-01-10.jsonl"])
            a.close()
            # 용량 상한: 오늘 파일은 남기고 오래된 것부터 지운다
            b = AuditLog(Path(d), keep_days=90, max_bytes=1, clock=clock)
            clock.t += 86400
            b.write("login_ok", "192.0.2.10")
            self.assertEqual([p.name for p in Path(d).glob("audit-*.jsonl")], ["audit-2026-01-11.jsonl"])
            b.close()

    def test_days_list_last_hash(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(time.mktime((2026, 3, 1, 12, 0, 0, 0, 0, -1)))
            a = AuditLog(Path(d), clock=clock)
            a.write("login_ok", "192.0.2.10")
            last1 = a.write("logout", "192.0.2.10")
            clock.t += 86400
            a.write("login_ok", "192.0.2.10")
            days = a.days()
            self.assertEqual([x["day"] for x in days], ["2026-03-02", "2026-03-01"])
            self.assertEqual((days[1]["last_seq"], days[1]["last_h"]), (2, last1["h"]))
            self.assertEqual([p.name for p in a.files("2026-03-01")], ["audit-2026-03-01.jsonl"])
            self.assertEqual(a.files("2026-03-09"), [])
            a.close()

    def test_memory_only_and_once(self):
        a = AuditLog(None)
        a.write("hub_seen", "192.0.2.5")
        self.assertEqual(a.recent(5)[0]["ev"], "hub_seen")
        self.assertTrue(a.once(("x",), 60))
        self.assertFalse(a.once(("x",), 60))
        self.assertEqual(a.verify(), {"ok": True, "checked": 0, "broken": None})

    def test_session_id_hides_cookie(self):
        tok = "1900000000.nonce123.signature"
        sid = session_id(tok)
        self.assertEqual(len(sid), 10)
        self.assertNotIn("nonce123", sid)
        self.assertEqual(sid, session_id("1900000000.nonce123.other"))   # 같은 세션이면 같은 별명
        self.assertIsNone(session_id(None))



class DayLimitTest(unittest.TestCase):
    """AUD-01: 하루 상한. 넘으면 중요한 사건만, 그것도 상한이 있고, 생략 줄은 1분에 한 줄. 지난 날은 지우지 않는다"""
    DAY = 20_000

    def make(self, d, clock):
        return AuditLog(Path(d), keep_days=90, max_bytes=90 * self.DAY, clock=clock)

    def day_file(self, d, day):
        return Path(d) / f"audit-{day}.jsonl"

    def lines(self, d, day):
        return [json.loads(x) for x in self.day_file(d, day).read_text(encoding="utf-8").splitlines()]

    def test_cap_keeps_important_and_chain(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(time.mktime((2026, 5, 1, 9, 0, 0, 0, 0, -1)))
            a = self.make(d, clock)
            self.assertEqual(a.day_max, self.DAY)
            for i in range(2000):   # 손님이 경로를 바꿔 가며 거절되는 요청을 되풀이한 것과 같은 양
                a.write("role_denied", "192.0.2.9", sid="abc", method="GET", path=f"/api/config/{i}")
                clock.t += 0.05
            size = self.day_file(d, "2026-05-01").stat().st_size
            self.assertLess(size, self.DAY * audit_mod.DAY_IMPORTANT)           # 보통 사건은 60%에서 멈춤
            a.write("login_ok", "192.0.2.10", role="guest")                     # 중요한 사건은 남는다
            a.write("config_change", "192.0.2.10", result=200, changes={"zoom": [1, 2]})
            a.write("config_change", "192.0.2.10", result=400, changes={"zoom": [1, 99]})   # 거절은 중요하지 않음
            got = self.lines(d, "2026-05-01")
            self.assertEqual([x["ev"] for x in got[-2:]], ["login_ok", "config_change"])
            skips = [x for x in got if x["ev"] == "audit_skipped"]
            self.assertTrue(skips and all(x["n"] > 0 for x in skips))
            self.assertLessEqual(len(skips), 2000 * 0.05 / 60 + 2)              # 1분에 한 줄
            for _ in range(3000):                                              # 중요한 사건도 끝없이는 아님
                a.write("login_ok", "192.0.2.10", role="guest")
                clock.t += 0.05
            self.assertLess(self.day_file(d, "2026-05-01").stat().st_size, self.DAY + 500)
            self.assertEqual(a.verify()["ok"], True)
            a.close()

    def test_admin_change_survives_login_flood(self):
        """로그인·로그아웃 되풀이로 중요한 몫(80%)을 다 써도 관리자 변경(95% 몫)은 남는다. 손님의 변경은 관리자 몫을 못 씀"""
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(time.mktime((2026, 5, 1, 9, 0, 0, 0, 0, -1)))
            a = self.make(d, clock)
            for i in range(3000):
                a.write("login_ok", "192.0.2.9", sid=f"s{i}", role="guest", ua="UA")
                a.write("logout", "192.0.2.9", sid=f"s{i}", role="guest")
                clock.t += 0.01
            size = self.day_file(d, "2026-05-01").stat().st_size
            self.assertGreaterEqual(size, self.DAY * audit_mod.DAY_IMPORTANT * 0.98)
            self.assertLess(size, self.DAY * audit_mod.DAY_ADMIN)
            a.write("config_change", "192.0.2.10", role="guest", result=200, changes={"zoom": [1, 3]})   # 관리자 아님
            a.write("config_change", "192.0.2.10", role="admin", result=400, changes={"zoom": [1, 99]})   # 거절
            a.write("elevate_ok", "192.0.2.10", sid="x", role="guest")
            a.write("config_change", "192.0.2.10", role="admin", result=200, changes={"zoom": [1, 2]})
            a.write("demote", "192.0.2.10", sid="x", role="admin")
            got = [x for x in self.lines(d, "2026-05-01") if x["ev"] not in ("login_ok", "logout", "audit_skipped")]
            self.assertEqual([(x["ev"], x.get("role"), x.get("result")) for x in got],
                             [("elevate_ok", "guest", None), ("config_change", "admin", 200), ("demote", "admin", None)])
            for _ in range(2000):                                              # 관리자 변경도 끝없이는 아님
                a.write("config_change", "192.0.2.10", role="admin", result=200, changes={"zoom": [1, 2]})
                clock.t += 0.01
            self.assertLess(self.day_file(d, "2026-05-01").stat().st_size, self.DAY + 500)
            self.assertTrue(a.verify()["ok"])
            a.close()

    def test_next_day_keeps_old_days_and_restart_counts(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(time.mktime((2026, 5, 1, 9, 0, 0, 0, 0, -1)))
            a = self.make(d, clock)
            a.write("login_ok", "192.0.2.10")
            clock.t += 86400
            for i in range(3000):                                              # 둘째 날을 꽉 채움(같은 1분 안)
                a.write("role_denied", "192.0.2.9", path=f"/x/{i}")
            self.assertGreater(a.skipped, 0)
            clock.t += 86400
            a.write("login_ok", "192.0.2.10")                                  # 다음 날: 어제 생략한 수를 먼저 알린다
            names = sorted(p.name for p in Path(d).glob("audit-*.jsonl"))
            self.assertEqual(names, ["audit-2026-05-01.jsonl", "audit-2026-05-02.jsonl", "audit-2026-05-03.jsonl"])
            self.assertEqual([x["ev"] for x in self.lines(d, "2026-05-03")], ["audit_skipped", "login_ok"])
            self.assertEqual(a.verify()["ok"], True)
            a.close()
            clock.t -= 86400   # 둘째 날로 돌아가 다시 켬: 오늘 쓴 양을 파일 크기에서 이어 센다
            b = self.make(d, clock)
            n0 = len(self.lines(d, "2026-05-02"))
            b.write("hub_seen", "192.0.2.5")
            self.assertGreaterEqual(b.day_bytes, self.DAY * audit_mod.DAY_NORMAL)
            got = self.lines(d, "2026-05-02")[n0:]
            self.assertEqual([(x["ev"], x.get("n")) for x in got], [("audit_skipped", 1)])   # hub_seen 은 쓰지 않고 셈만
            b.close()

    def test_pruned_file_is_logged(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1)))
            a = AuditLog(Path(d), keep_days=3, max_bytes=10_000_000, clock=clock)
            a.write("login_ok", "192.0.2.10")
            clock.t += 5 * 86400
            a.write("login_ok", "192.0.2.10")
            self.assertEqual([(x["ev"], x.get("day"), x.get("why")) for x in a.recent(5)][0],
                             ("audit_pruned", "2026-01-01", "days"))
            a.close()

    def test_clean_bidi_and_c1(self):
        self.assertEqual(_clean("a\u202eb\x85c\u2066d\u200fe\x9ff\x1bg"), "a b c d e f g")
        self.assertEqual(_clean({"k\u202e": "v\u2069"}), {"k ": "v "})

    def test_once_table_bounded_and_counts(self):
        clock = Clock(1000.0)
        a = AuditLog(None, clock=clock)
        self.assertEqual(a.once_n(("x",), 60), 0)
        self.assertIsNone(a.once_n(("x",), 60))
        self.assertIsNone(a.once_n(("x",), 60))
        clock.t += 61
        self.assertEqual(a.once_n(("x",), 60), 2)                             # 그동안 막은 수
        for i in range(20000):
            a.once((i,), 600)
        self.assertLessEqual(len(a._once), audit_mod.ONCE_MAX + 1)
        self.assertLessEqual(len(a._once_skip), audit_mod.ONCE_MAX + 1)

    def test_admin_cookie_sid_groups_by_nonce(self):
        self.assertEqual(session_id("1.abc.a.5.4.sig"), session_id("9.abc.a.7.4.other"))   # 연장해도 같은 세션


def test_password_failures_use_important_share():
    """암호 추측은 보통 몫이 다 차도 남는다(AUD-05)."""
    from homecam.audit import day_share
    for ev in ("login_fail", "login_blocked", "elevate_fail", "elevate_blocked"):
        assert day_share(ev, {}) == day_share("login_ok", {}) > day_share("live_start", {})


if __name__ == "__main__":
    unittest.main()
