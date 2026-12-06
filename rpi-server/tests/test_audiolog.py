"""소리 녹음 꺼짐 구간 기록(CAP-09)."""

import json
import tempfile
import unittest
from pathlib import Path

from homecam.audiolog import MAX_ENTRIES, RecordAudioLog


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class RecordAudioLogTest(unittest.TestCase):
    def test_ranges_and_persist(self):
        with tempfile.TemporaryDirectory() as d:
            p, c = Path(d) / "record_audio.json", Clock()
            log = RecordAudioLog(p, c)
            log.note({"record_audio": True})
            with self.assertLogs("homecam.audiolog", "INFO") as cm:
                c.t = 1010; log.note({"record_audio": False})
            self.assertIn("꺼짐(소리 무음)", cm.output[0])
            c.t = 1015; log.note({"record_audio": False})   # 같은 값은 남기지 않음
            c.t = 1020; log.note({"record_audio": True})
            c.t = 1030; log.note({"record_audio": False})
            log.note({})                                        # 옛 앱(필드 없음)
            log.note({"record_audio": "no"})                    # 형식이 틀린 값
            self.assertEqual(log.off_ranges(0, 2_000_000), [{"start_ms": 1_010_000, "end_ms": 1_020_000},
                                                            {"start_ms": 1_030_000, "end_ms": None}])
            # 겹치는 구간만
            self.assertEqual(log.off_ranges(1_020_000, 1_025_000), [{"start_ms": 1_010_000, "end_ms": 1_020_000}])
            self.assertEqual(log.off_ranges(1_021_000, 1_025_000), [])
            self.assertEqual(log.off_ranges(1_040_000, 1_050_000), [{"start_ms": 1_030_000, "end_ms": None}])
            # 재시작 뒤에도 유지
            self.assertEqual(RecordAudioLog(p, c).off_ranges(0, 2_000_000), log.off_ranges(0, 2_000_000))
            self.assertEqual(len(json.loads(p.read_text(encoding="utf-8"))), 4)

    def test_cap_and_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            p, c = Path(d) / "record_audio.json", Clock()
            log = RecordAudioLog(p, c)
            for i in range(MAX_ENTRIES + 10):
                c.t += 1; log.note({"record_audio": i % 2 == 0})
            self.assertEqual(len(log.entries), MAX_ENTRIES)
            p.write_text("{깨짐", encoding="utf-8")
            self.assertEqual(RecordAudioLog(p, c).entries, [])
            self.assertEqual(RecordAudioLog(None, c).off_ranges(0, 1), [])


if __name__ == "__main__":
    unittest.main()
