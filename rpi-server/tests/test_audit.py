"""감사 로그(보안 사고 대비 접속·조회·변경 기록): 파일, 해시 체인, 보관, 다시 켜기."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from homecam.audit import AuditLog, session_id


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


if __name__ == "__main__":
    unittest.main()
