"""실시간 중계: 영상·소리 트랙 시각(싱크 확인) 읽기."""

import struct
import unittest

from homecam import live


def box(typ: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), typ) + body


def full(typ: bytes, ver: int, flags: int, body: bytes) -> bytes:
    return box(typ, bytes([ver]) + flags.to_bytes(3, "big") + body)


def trak(tid: int, handler: bytes, timescale: int, sample_entry: bytes, elst_media_time=None) -> bytes:
    tkhd = full(b"tkhd", 0, 3, struct.pack(">III", 0, 0, tid) + b"\0" * 68)
    mdhd = full(b"mdhd", 0, 0, struct.pack(">IIII", 0, 0, timescale, 0) + b"\0" * 4)
    hdlr = full(b"hdlr", 0, 0, b"\0" * 4 + handler + b"\0" * 12 + b"\0")
    stsd = full(b"stsd", 0, 0, struct.pack(">I", 1) + sample_entry)
    mdia = box(b"mdia", mdhd + hdlr + box(b"minf", box(b"stbl", stsd)))
    edts = b""
    if elst_media_time is not None:
        edts = box(b"edts", full(b"elst", 0, 0, struct.pack(">IIi", 1, 0, elst_media_time) + b"\0" * 4))
    return box(b"trak", tkhd + edts + mdia)


def init_segment() -> bytes:
    avcc = box(b"avcC", bytes([1, 0x42, 0xC0, 0x1F]) + b"\0" * 3)
    avc1 = box(b"avc1", b"\0" * 78 + avcc)
    mp4a = box(b"mp4a", b"\0" * 28)
    trex_v = full(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, 3000, 0, 0))
    trex_a = full(b"trex", 0, 0, struct.pack(">IIIII", 2, 1, 1024, 0, 0))
    moov = box(b"moov", trak(1, b"vide", 90000, avc1) + trak(2, b"soun", 48000, mp4a, elst_media_time=1024)
               + box(b"mvex", trex_v + trex_a))
    return box(b"ftyp", b"isom\0\0\0\0") + moov


def traf(tid: int, base: int, durations=None, count=0) -> bytes:
    tfhd = full(b"tfhd", 0, 0x020000, struct.pack(">I", tid))
    tfdt = full(b"tfdt", 1, 0, struct.pack(">Q", base))
    if durations is not None:
        trun = full(b"trun", 0, 0x100, struct.pack(">I", len(durations)) + b"".join(struct.pack(">I", d) for d in durations))
    else:
        trun = full(b"trun", 0, 0, struct.pack(">I", count))   # 길이는 trex 기본값
    return box(b"traf", tfhd + tfdt + trun)


class AvTimesTest(unittest.TestCase):
    def test_init_tracks(self):
        info = live.InitInfo(init_segment())
        self.assertEqual(info.tracks[1]["kind"], "video")
        self.assertEqual(info.tracks[1]["timescale"], 90000)
        self.assertEqual(info.tracks[2]["edit"], (1, 1024))
        self.assertEqual(info.tracks[2]["default_dur"], 1024)

    def test_fragment_times_and_skew(self):
        info = live.InitInfo(init_segment())
        # 영상 0.1초(3000×3), 소리는 0.5초 늦게 시작(24000)하고 기본 길이 1024×5
        frag = box(b"moof", traf(1, 90000, durations=[3000, 3000, 3000]) + traf(2, 48000 + 24000, count=5)) + box(b"mdat", b"")
        t = live.fragment_times(frag, info.tracks)
        self.assertAlmostEqual(t["video"][0], 1.0)
        self.assertAlmostEqual(t["video"][1], 1.1)
        self.assertAlmostEqual(t["audio"][0], 1.5)
        self.assertAlmostEqual(t["audio"][1], 1.5 + 5 * 1024 / 48000)

        r = live.LiveRelay(cam=None, quality="lq")
        r.init = info
        with self.assertLogs("homecam.live", "INFO") as cm:
            r._fragment(frag)
        self.assertIn("차이 -0.500초", cm.output[0])
        a = r.av_info()
        self.assertAlmostEqual(a["skew"], 1.1 - (1.5 + 5 * 1024 / 48000), places=3)
        self.assertEqual(a["edits"], {"audio": (1, 1024)})


if __name__ == "__main__":
    unittest.main()
