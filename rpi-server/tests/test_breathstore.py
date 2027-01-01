"""호흡 그래프 값 보관(breathstore): 오늘 RAM + 지난 6일 SD 날짜별 파일, 1초 값, 종료 저장·이어 가기, 날짜로 지우기,
깨진 파일, 쓰기 실패, 시계가 뒤로 감, 지우기, 긴 기간 묶기."""

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from homecam import breathstore as bs
from homecam.breathstore import BreathStore, day_of


class Wall:
    def __init__(self, t):
        self.t = float(t)

    def __call__(self):
        return self.t


def noon(y, m, d):
    return time.mktime((y, m, d, 12, 0, 0, 0, 0, -1))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "breath" / "cam1"
        self.wall = Wall(noon(2027, 1, 2))

    def tearDown(self):
        self.tmp.cleanup()

    def store(self):
        s = BreathStore(None, self.wall)
        s.attach(self.dir)
        return s

    def feed(self, s, n, v=30.0, dp=2, step=1.0):
        for i in range(n):
            s.add(v + (i % 5) * 0.01, dp, False)
            self.wall.t += step

    def files(self):
        return sorted(p.name for p in self.dir.glob("*.bin"))

    def test_one_second_values(self):
        s = self.store()
        s.add(30.01, 2, False); s.add(30.05, 2, False)           # 같은 초: 마지막 것
        self.wall.t += 3                                          # 빠진 초는 채우지 않음
        s.add(31.2, 1, True)
        pts = s.view(600)["points"]
        self.assertEqual([p[1:] for p in pts], [[30.05, 30.05, 30.05, 1, 2, 0], [31.2, 31.2, 31.2, 1, 1, 1]])
        self.assertEqual(pts[1][0] - pts[0][0], 3000)
        self.assertEqual(s.view(7200)["step_s"], 1)
        self.assertEqual(self.files(), [])                        # 하루 중에는 SD 에 쓰지 않음(날짜 바뀜·종료 때만)

    def test_rollover_writes_and_empties_ram(self):
        s = self.store()
        self.feed(s, 100)
        self.wall.t = noon(2027, 1, 3)
        s.add(33.0, 2, False)
        s.roll(force=True)
        self.assertEqual(self.files(), ["2027-01-02.bin"])
        self.assertEqual(set(s.days), {"2027-01-03"})             # 끝난 날은 RAM 에서 비움
        self.assertEqual(len(s.view(86400)["points"]) > 0, True)  # 24시간에는 어제 파일도 보임
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.dir.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((self.dir / "2027-01-02.bin").stat().st_mode), 0o600)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_restart_continues_without_duplicates(self):
        s = self.store()
        self.feed(s, 50)
        self.assertTrue(s.save_all())                              # SIGTERM 등 정상 종료
        for _ in range(3):                                         # 여러 번 다시 켬
            s = self.store()
            self.assertEqual(len(s.days["2027-01-02"]), 50 + _ * 10)
            self.feed(s, 10)
            s.save_all()
        s = self.store()
        self.assertEqual(len(s.days["2027-01-02"]), 80)
        self.wall.t = noon(2027, 1, 3)
        s.roll(force=True)                                         # 날짜 바뀜: 합친 하루 치로 한 번에
        d = bs.read_day(self.dir / "2027-01-02.bin")
        self.assertEqual(len(d), 80)
        self.assertEqual(len(set(d.t)), 80)

    def test_prune_by_date_with_off_days(self):
        self.dir.mkdir(parents=True)
        for day in ("2026-12-20", "2026-12-26", "2026-12-27", "2027-01-01"):
            (self.dir / f"{day}.bin").write_bytes(bs.MAGIC)
        (self.dir / "2027-01-01.tmp").write_bytes(b"half")         # 쓰다 꺼진 임시 파일
        self.store()                                               # 켤 때 확인. 오늘 1/2 → 범위 12/27~1/2
        self.assertEqual(self.files(), ["2026-12-27.bin", "2027-01-01.bin"])
        self.assertEqual(list(self.dir.glob("*.tmp")), [])
        s = self.store()
        self.wall.t = noon(2027, 1, 9)                             # 며칠 꺼져 있었던 것처럼 훌쩍 지남
        s.roll(force=True)
        self.assertEqual(self.files(), [])

    def test_broken_files(self):
        self.dir.mkdir(parents=True)
        d = bs.DayBuf()
        d.add(int(noon(2027, 1, 1)), 3000, bs.F_DP2)
        good = bs._encode(d)
        (self.dir / "2027-01-01.bin").write_bytes(good)
        (self.dir / "2026-12-31.bin").write_bytes(good[:-3])                 # 끝이 잘림
        flip = bytearray(good); flip[len(bs.MAGIC) + 9] ^= 0xFF
        (self.dir / "2026-12-30.bin").write_bytes(bytes(flip))               # 값이 바뀜(CRC 틀림)
        (self.dir / "2026-12-29.bin").write_bytes(b"garbage")                # 머리가 틀림
        s = self.store()
        pts = s.view(7 * 86400)["points"]
        self.assertEqual([(p[1], p[4]) for p in pts], [(30.0, 1)])         # 깨진 파일은 건너뛰고 나머지는 보임

    def test_write_failure_keeps_ram_and_retries(self):
        s = self.store()
        self.feed(s, 20)
        self.wall.t = noon(2027, 1, 3)
        block = self.dir / "2027-01-02.tmp"
        block.mkdir()                                              # 임시 파일을 만들 수 없음(공간 부족 등 흉내)
        with self.assertLogs("homecam.breathstore", "WARNING") as logs:
            s.roll(force=True)
        self.assertIn("2027-01-02", s.days)                        # RAM 에 남음
        self.assertNotIn("30.0", "\n".join(logs.output))           # 값은 로그에 없음
        block.rmdir()
        self.wall.t += 61
        s.roll()                                                   # 1분 뒤 다시
        self.assertEqual(self.files(), ["2027-01-02.bin"])
        self.assertNotIn("2027-01-02", s.days)

    def test_ram_bounded_when_writes_keep_failing(self):
        s = BreathStore(None, self.wall)                           # 폴더 없음(쓰지 못함과 같음): 7일 범위만 RAM 에
        for d in range(10):
            self.wall.t = noon(2027, 1, 2 + d)
            s.add(30.0, 1, False)
            s.roll(force=True)
        self.assertEqual(sorted(s.days), [f"2027-01-{x:02d}" for x in range(5, 12)])

    def test_clock_back_merges_same_day(self):
        s = self.store()
        self.wall.t = noon(2027, 1, 2) + 3600
        s.add(31.0, 1, False)
        s.save_all()
        s = self.store()
        self.wall.t = noon(2027, 1, 2) - 3600                      # 시계가 한 시간 뒤로
        s.add(29.0, 1, False)
        self.wall.t = noon(2027, 1, 2) + 3600                      # 같은 초에 다시 옴: 마지막 것
        s.add(32.0, 1, False)
        pts = s.view(86400)["points"]
        self.assertEqual([p[1] for p in pts], [29.0, 32.0])                       # 시각 순, 같은 초는 마지막 것
        self.wall.t = noon(2027, 1, 3)
        s.roll(force=True)
        d = bs.read_day(self.dir / "2027-01-02.bin")
        self.assertEqual(list(d.t), sorted(d.t))
        self.assertEqual([v / 100 for v in d.v], [29.0, 32.0])     # 덮어쓰지 않고 합침(같은 초는 RAM 값)

    def test_clear(self):
        s = self.store()
        self.feed(s, 10)
        self.wall.t = noon(2027, 1, 3)
        self.feed(s, 10)
        s.roll(force=True)
        self.assertTrue(self.files())
        self.assertTrue(s.clear())
        self.assertEqual((self.files(), s.days, s.view(7 * 86400)["points"]), ([], {}, []))

    def test_long_spans_grouped(self):
        s = self.store()
        self.feed(s, 1800, step=1)                                 # 30분
        self.wall.t += 3600                                        # 한 시간 비움
        self.feed(s, 900, v=40.0)
        for span, step in ((43200, 60), (86400, 120), (7 * 86400, 900)):
            v = s.view(span)
            self.assertEqual(v["step_s"], step)
            self.assertTrue(all(p[0] % (step * 1000) == 0 for p in v["points"]))
            self.assertEqual(sum(p[4] for p in v["points"]), 2700)  # 빈 묶음은 없음, 점 수 합은 그대로
        last = s.view(43200)["points"][-1]
        self.assertTrue(40.0 <= last[2] <= last[1] <= last[3] <= 40.04)

    def test_since_only_new(self):
        s = self.store()
        self.feed(s, 30)
        full = s.view(7200)
        part = s.view(7200, full["points"][19][0])
        self.assertEqual(part["points"], full["points"][19:])
        self.assertEqual(part["since_ms"], full["points"][19][0])
        self.assertIsNone(s.view(43200, 1)["since_ms"])                  # 묶은 기간은 since 를 쓰지 않음

    def test_marks(self):
        s = self.store()
        s.mark()                                                   # 값이 없으면 경계도 없음
        self.feed(s, 5)
        s.mark()
        self.feed(s, 5)
        self.assertEqual(len(s.view(600)["marks"]), 1)
        s.save_all()
        self.assertEqual(len(self.store().view(600)["marks"]), 1)  # 파일에도 남음

    def test_seven_days_exact(self):
        s = self.store()
        s.add(30.0, 1, False)
        for d in range(1, 8):
            self.wall.t = noon(2027, 1, 2 + d)
            s.add(30.0 + d, 1, False)
            s.roll(force=True)
        v = s.view(7 * 86400)
        self.assertTrue(all(p[0] >= (self.wall.t - 7 * 86400) * 1000 - 900_000 for p in v["points"]))
        self.assertEqual(len(self.files()), 6)                      # 지난 6일 + 오늘(RAM)


class FixTest(StoreTest):
    """PM 지적·보안 검토(BGS-01~06)에 대한 시험"""

    def test_clear_between_pick_and_write(self):
        """BGS-02: roll·save_all 이 날을 고른 뒤, 쓰기 전에 지우기가 끝나도 지운 기록이 되살아나지 않는다"""
        for run in ("roll", "save_all"):
            s = self.store()
            self.feed(s, 50)
            self.wall.t = noon(2027, 1, 3)
            self.feed(s, 5)
            orig = s._write

            def late(day, buf, gen, orig=orig, s=s):
                self.assertTrue(s.clear())   # 고른 뒤 쓰기 전에 지움
                return orig(day, buf, gen)
            s._write = late
            s.roll(force=True) if run == "roll" else s.save_all()
            s._write = orig
            self.assertEqual((self.files(), s.days), ([], {}), run)
            self.assertEqual(s.view(7 * 86400)["points"], [], run)
            self.wall.t = noon(2027, 1, 2)

    def test_short_write_keeps_old_file(self):
        """지적 2: 일부만 써지면 마저 쓰고, 더 못 쓰면 실패로 보고 전 파일과 RAM 을 남긴다"""
        s = self.store()
        self.feed(s, 10)
        s.save_all()
        before = (self.dir / "2027-01-02.bin").read_bytes()
        self.feed(s, 10)
        real = os.write
        calls = []

        def half_then_stop(fd, b):
            calls.append(len(b))
            return real(fd, bytes(b)[:len(b) // 2]) if len(calls) == 1 else 0
        bs.os.write = half_then_stop
        try:
            with self.assertLogs("homecam.breathstore", "WARNING"):
                self.wall.t = noon(2027, 1, 3)
                s.roll(force=True)
        finally:
            bs.os.write = real
        self.assertEqual((self.dir / "2027-01-02.bin").read_bytes(), before)   # 멀쩡하던 파일 그대로
        self.assertIn("2027-01-02", s.days)                                   # RAM 에 남음
        self.assertEqual(list(self.dir.glob("*.tmp")), [])
        calls.clear()

        def in_pieces(fd, b):
            calls.append(len(b))
            return real(fd, bytes(b)[:max(1, len(b) // 3)])
        bs.os.write = in_pieces
        try:
            self.wall.t += 61
            s.roll()
        finally:
            bs.os.write = real
        self.assertGreater(len(calls), 1)                                     # 나눠 써도 끝까지
        self.assertEqual(len(bs.read_day(self.dir / "2027-01-02.bin")), 20)
        self.assertNotIn("2027-01-02", s.days)

    def test_clear_removes_tmp(self):
        """BGS-03"""
        s = self.store()
        (self.dir / "2027-01-01.tmp").write_bytes(b"half")
        self.assertTrue(s.clear())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_future_since_terminates(self):
        """BGS-01: since 가 다음 날 이후(먼 미래 포함)여도, 시계가 자정을 넘어 뒤로 가도 조회가 끝난다"""
        import threading
        s = self.store()
        self.wall.t = time.mktime((2027, 1, 2, 23, 59, 30, 0, 0, -1))
        self.feed(s, 20)
        out = []
        for since in (int(self.wall.t * 1000) + 60_000, int(self.wall.t * 1000) + 86400_000 * 3, 9_999_999_999_999):
            th = threading.Thread(target=lambda: out.append(s.view(600, since)), daemon=True)
            th.start(); th.join(2)
            self.assertFalse(th.is_alive(), since)
        self.assertTrue(all(o["points"] == [] or o["points"][-1][0] <= self.wall.t * 1000 for o in out))
        last_now = s.view(600)["now_ms"]
        self.wall.t = time.mktime((2027, 1, 2, 23, 58, 0, 0, 0, -1))     # 시계가 뒤로
        self.wall.t = time.mktime((2027, 1, 1, 23, 59, 0, 0, 0, -1))     # 자정을 넘어 뒤로
        th = threading.Thread(target=lambda: out.append(s.view(600, last_now - 60_000)), daemon=True)
        th.start(); th.join(2)
        self.assertFalse(th.is_alive())
        self.assertLess(out[-1]["now_ms"], last_now)                     # 화면은 이것을 보고 통째로 다시 받음

    def test_untrusted_clock_keeps_files(self):
        """지적 5·BGS-04: 시계를 믿을 수 없는 동안(NTP 맞추기 전) 앞으로 크게 튀어도 날짜로 지우지 않는다.
        믿을 수 있게 되면 7일 밖과 틀린 미래 날짜(파일·RAM)만 지운다"""
        s = self.store()
        self.feed(s, 10)
        self.wall.t = noon(2027, 1, 3)
        self.feed(s, 10)
        s.roll(force=True)
        self.assertEqual(self.files(), ["2027-01-02.bin"])
        s.trusted = lambda: False
        self.wall.t = noon(2028, 6, 1)                                    # 잘못된 미래
        self.feed(s, 5)                                                   # 틀린 시각으로 쌓인 값
        self.wall.t = noon(2028, 6, 2)
        s.roll(force=True)                                                # 틀린 날짜 파일이 생김
        self.assertIn("2027-01-02.bin", self.files())                     # 멀쩡한 기록은 남음
        self.assertIn("2028-06-01.bin", self.files())
        s.trusted = lambda: True
        self.wall.t = noon(2027, 1, 3) + 120                              # 시계가 맞춰짐
        s.roll(force=True)
        self.assertEqual(self.files(), ["2027-01-02.bin", "2027-01-03.bin"])   # 미래 날짜만 지움(오늘 것은 둠)
        self.assertEqual(s.days, {})
        self.assertEqual(sum(p[4] for p in s.view(7 * 86400)["points"]), 20)   # 틀린 시각 값은 안 보이고 진짜 값은 모두
        s.trusted = lambda: False                                         # 믿을 수 없어도 RAM 날짜 수는 상한
        for d in range(12):
            self.wall.t = noon(2030, 1, 1 + d)
            s.days.setdefault(day_of(self.wall.t), bs.DayBuf()).add(int(self.wall.t), 3000, 0)
        s.dir, d0 = None, s.dir
        s.roll(force=True)
        s.dir = d0
        self.assertLessEqual(len(s.days), bs.KEEP_DAYS + 1)

    def test_no_reread_after_attach(self):
        """BGS-06: 켤 때 오늘 파일을 RAM 에 합쳤으면 조회 때 다시 읽지 않는다. 파일이 바뀌면 다시 읽음"""
        s = self.store()
        self.feed(s, 10)
        s.save_all()
        s = self.store()
        real, n = bs.read_day, []
        bs.read_day = lambda p: (n.append(p.name), real(p))[1]
        try:
            self.assertEqual(len(s.view(600)["points"]), 10)
            self.assertEqual(n, [])
            (self.dir / "2027-01-02.bin").write_bytes(real(self.dir / "2027-01-02.bin") and bs._encode(bs.DayBuf()))
            s.view(600)
            self.assertEqual(n, ["2027-01-02.bin"])
        finally:
            bs.read_day = real


if __name__ == "__main__":
    unittest.main()
