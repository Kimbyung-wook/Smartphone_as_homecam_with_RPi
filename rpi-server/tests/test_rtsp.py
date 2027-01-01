"""RTSP(ST-04): 요청 파서 상한, 인증(Digest·Basic·잠금), 인증 전 시간 제한, 세션 상한, 허용 주소,
RTP 패킷 만들기, 퍼징 성격의 시험, 실제 ffmpeg 로 재생(공기계 시뮬레이터)."""

import base64
import hashlib
import random
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from homecam import rtsp
from homecam.audit import AuditLog
from homecam.auth import hash_password
from homecam.config import Config
from homecam.live import InitInfo, iter_boxes

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sim"))
import camsim  # noqa: E402

FFMPEG = camsim.find_ffmpeg()
PW = "rtsp-pass-1234"


def make_fmp4(seconds=2, audio=True) -> bytes:
    cmd = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=f=440:sample_rate=48000"]
    cmd += ["-t", str(seconds), "-c:v", "libx264", "-g", "15", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-ac", "1"]
    cmd += ["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "100000", "pipe:1"]
    return subprocess.run(cmd, capture_output=True, check=True).stdout


def split_init(data: bytes) -> tuple[bytes, list[bytes]]:
    boxes = [(t, s - 8, e) for t, s, e in iter_boxes(data)]
    init = b"".join(data[s:e] for t, s, e in boxes if t in (b"ftyp", b"moov"))
    frags, moof = [], None
    for t, s, e in boxes:
        if t == b"moof":
            moof = data[s:e]
        elif t == b"mdat" and moof:
            frags.append(moof + data[s:e])
            moof = None
    return init, frags


class FakeRelay:
    def __init__(self, init: bytes | None):
        self.init = InitInfo(init) if init else None
        self.joined = 0

    def warm(self):
        pass

    def join(self):
        from homecam.live import Viewer
        self.joined += 1
        v = Viewer()
        if self.init:
            v.push(self.init.data)
        return v

    def leave(self, v, reason=""):
        v.close(reason)


def fake_app(cfg: Config, init: bytes | None = None, cams=("cam1",)):
    units = {}
    for c in cams:
        units[c] = types.SimpleNamespace(
            id=c, name=c, live={"lq": FakeRelay(init)},
            state=types.SimpleNamespace(camera=types.SimpleNamespace(info={}, ok=lambda: True)))
    return types.SimpleNamespace(cfg=cfg, units=units, audit=AuditLog(None))


def rtsp_cfg(**kw) -> Config:
    base = dict(host="127.0.0.1", rtsp_enabled=True, rtsp_digest_ha1=rtsp.digest_ha1("homecam", PW),
                rtsp_password_hash="", hub_allow=["127.0.0.1"])
    base.update(kw)
    return Config(**base)


class Client:
    def __init__(self, port, timeout=5):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.buf = b""
        self.cseq = 0
        self.nonce = None
        self.port = port

    def close(self):
        self.s.close()

    def _read(self):
        b = self.s.recv(65536)
        if not b:
            raise EOFError
        self.buf += b

    def response(self):
        while b"\r\n\r\n" not in self.buf:
            self._read()
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        lines = head.decode().split("\r\n")
        status = int(lines[0].split(" ")[1])
        hdr = {}
        for ln in lines[1:]:
            k, _, v = ln.partition(":")
            hdr[k.strip().lower()] = v.strip()
        n = int(hdr.get("content-length", 0))
        while len(self.buf) < n:
            self._read()
        body, self.buf = self.buf[:n], self.buf[n:]
        if "www-authenticate" in hdr and 'nonce="' in hdr["www-authenticate"]:
            self.nonce = hdr["www-authenticate"].split('nonce="')[1].split('"')[0]
        return status, hdr, body.decode()

    def send(self, method, path, headers=None, password=None, user="homecam", basic=False):
        self.cseq += 1
        uri = f"rtsp://127.0.0.1:{self.port}{path}"
        h = {"CSeq": str(self.cseq)}
        if password is not None:
            if basic:
                h["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
            else:
                ha1 = rtsp.digest_ha1(user, password)
                ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
                resp = hashlib.md5(f"{ha1}:{self.nonce}:{ha2}".encode()).hexdigest()
                h["Authorization"] = (f'Digest username="{user}", realm="homecam", nonce="{self.nonce}", '
                                      f'uri="{uri}", response="{resp}"')
        h.update(headers or {})
        raw = f"{method} {uri} RTSP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n"
        self.s.sendall(raw.encode())
        return self.response()

    def auth(self, method, path, headers=None, password=PW):
        st, hdr, body = self.send(method, path, headers)
        if st == 401:
            st, hdr, body = self.send(method, path, headers, password=password)
        return st, hdr, body

    def closed_within(self, secs) -> bool:
        self.s.settimeout(secs)
        try:
            while True:
                if not self.s.recv(65536):
                    return True
        except socket.timeout:
            return False
        except OSError:
            return True


class ServerCase(unittest.TestCase):
    def start(self, cfg, init="class", cams=("cam1",)):
        if init == "class":
            init = getattr(self, "init", None)   # 공기계 영상(init)이 있는 중계. None 을 주면 영상 없음
        app = fake_app(cfg, init, cams)
        srv = rtsp.RtspServer(app, port=0)
        srv.start()
        self.addCleanup(srv.stop)
        return srv, app

    def client(self, srv, timeout=5):
        c = Client(srv.port, timeout)
        self.addCleanup(c.close)
        return c


class ParserTest(unittest.TestCase):
    def parse(self, raw: bytes):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.sendall(raw)
        a.shutdown(socket.SHUT_WR)
        return rtsp.read_request(rtsp.Reader(b))

    def status(self, raw: bytes) -> int:
        try:
            self.parse(raw)
        except rtsp.BadRequest as e:
            return e.status
        except rtsp.Closed:
            return -1
        return 0

    def test_ok(self):
        r = self.parse(b"OPTIONS rtsp://h/cam1 RTSP/1.0\r\nCSeq: 7\r\nUser-Agent: x\r\n\r\n")
        self.assertEqual((r.method, r.cseq, r.headers["user-agent"]), ("OPTIONS", "7", "x"))

    def test_limits(self):
        ok = b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n"
        self.assertEqual(self.status(b"OPTIONS /" + b"a" * 2000 + b" RTSP/1.0\r\nCSeq: 1\r\n\r\n"), 400)    # 줄 길이
        self.assertEqual(self.status(b"OPTIONS /" + b"a" * 600 + b" RTSP/1.0\r\nCSeq: 1\r\n\r\n"), 414)     # URI 길이
        many = ok + b"".join(b"X-%d: y\r\n" % i for i in range(40)) + b"\r\n"
        self.assertEqual(self.status(many), 431)                                                          # 헤더 개수
        self.assertEqual(self.status(ok + b"X-A: " + b"y" * 1100 + b"\r\n\r\n"), 400)                    # 헤더 한 줄
        self.assertEqual(self.status(ok + b"Content-Length: 5000\r\n\r\n"), 413)                         # 본문
        self.assertEqual(self.status(ok + b"Content-Length: -1\r\n\r\n"), 400)
        self.assertEqual(self.status(ok + b"CSeq: 2\r\n\r\n"), 400)                                     # 같은 헤더 두 번
        self.assertEqual(self.status(ok + b" folded\r\n\r\n"), 400)                                     # 이어 쓰기
        self.assertEqual(self.status(b"OPTIONS * RTSP/1.0\r\n\r\n"), 400)                               # CSeq 없음
        self.assertEqual(self.status(b"OPTIONS * HTTP/1.1\r\nCSeq: 1\r\n\r\n"), 505)
        self.assertEqual(self.status(b"OPT\x01ONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n"), 400)
        self.assertEqual(self.status(b"OPTIONS /a\x7fb RTSP/1.0\r\nCSeq: 1\r\n\r\n"), 400)
        self.assertEqual(self.status(ok + b"Bad Name: y\r\n\r\n"), 400)
        self.assertEqual(self.status(ok + b"X: a\x00b\r\n\r\n"), 400)
        self.assertEqual(self.status(ok), -1)                                                            # 머리가 끝나지 않음

    def test_auth_header(self):
        self.assertIsNone(rtsp.parse_auth("Basic !!!"))
        self.assertIsNone(rtsp.parse_auth("Bearer x"))
        self.assertIsNone(rtsp.parse_auth('Digest a="1", a="2"'))
        self.assertEqual(rtsp.parse_auth('Digest username="u", nonce=abc')[1], {"username": "u", "nonce": "abc"})


class RtpTest(unittest.TestCase):
    def test_fu_a_roundtrip(self):
        info = rtsp.TrackInfo("video", 1, 90000)
        t = rtsp.RtpTrack(info, 0)
        t.channel = 0
        nal = bytes([0x65]) + bytes(random.Random(1).randrange(256) for _ in range(5000))
        small = bytes([0x41, 1, 2, 3])
        pkts = t.h264([small, nal], 1234)
        rebuilt, cur, markers = [], None, []
        for p in pkts:
            self.assertEqual(p[:2], b"$\x00")
            self.assertEqual(struct.unpack(">H", p[2:4])[0], len(p) - 4)
            rtp_ = p[4:]
            self.assertLessEqual(len(rtp_) - 12, rtsp.RTP_MAX)
            markers.append(bool(rtp_[1] & 0x80))
            self.assertEqual(struct.unpack(">I", rtp_[4:8])[0], 1234)
            pl = rtp_[12:]
            if pl[0] & 0x1F == 28:
                if pl[1] & 0x80:
                    cur = bytes([(pl[0] & 0xE0) | (pl[1] & 0x1F)])
                cur += pl[2:]
                if pl[1] & 0x40:
                    rebuilt.append(cur)
            else:
                rebuilt.append(pl)
        self.assertEqual(rebuilt, [small, nal])
        self.assertEqual(markers, [False] * (len(pkts) - 1) + [True])   # 마지막 패킷에만 marker
        seqs = [struct.unpack(">H", p[6:8])[0] for p in pkts]
        self.assertEqual(seqs, [(seqs[0] + i) & 0xFFFF for i in range(len(seqs))])

    @unittest.skipUnless(FFMPEG, "ffmpeg 없음")
    def test_samples_from_ffmpeg_fmp4(self):
        init, frags = split_init(make_fmp4())
        tracks = rtsp.parse_init(init)
        kinds = sorted(t.kind for t in tracks.values())
        self.assertEqual(kinds, ["audio", "video"])
        v = next(t for t in tracks.values() if t.kind == "video")
        self.assertTrue(v.sps and v.pps)
        keys = 0
        last = {}
        for f in frags:
            for tid, pts, key, data in rtsp.fragment_samples(f, tracks):
                if tracks[tid].kind == "video":
                    nals = rtsp.split_nals(data, v.nal_len)
                    self.assertTrue(nals)
                    keys += key and any(n[0] & 0x1F == 5 for n in nals)
                else:
                    self.assertGreaterEqual(pts, last.get(tid, -1))
                    last[tid] = pts
        self.assertGreaterEqual(keys, 2)   # 2초, 키프레임 1초마다
        sdp = rtsp.sdp_for([rtsp.RtpTrack(t, i) for i, t in enumerate(tracks.values())], "cam1", "127.0.0.1")
        self.assertIn("sprop-parameter-sets=", sdp)
        self.assertIn("mpeg4-generic/48000/1", sdp)


@unittest.skipUnless(FFMPEG, "ffmpeg 없음")
class ProtocolTest(ServerCase):
    @classmethod
    def setUpClass(cls):
        cls.init, _ = split_init(make_fmp4(1))

    def test_options_without_auth_describe_needs_auth(self):
        srv, app = self.start(rtsp_cfg())
        c = self.client(srv)
        st, hdr, _ = c.send("OPTIONS", "/cam1")
        self.assertEqual(st, 200)
        self.assertIn("DESCRIBE", hdr["public"])
        st, hdr, _ = c.send("DESCRIBE", "/cam1")
        self.assertEqual(st, 401)
        self.assertTrue(hdr["www-authenticate"].startswith('Digest realm="homecam"'))
        st, hdr, body = c.send("DESCRIBE", "/cam1", password=PW)
        self.assertEqual(st, 200)
        self.assertIn("m=video", body)
        self.assertNotIn("m=audio", body)                              # 소리 기본 끔
        self.assertEqual(c.send("DESCRIBE", "/cam9", password=PW)[0], 404)   # 설정에 없는 카메라
        self.assertEqual(c.send("DESCRIBE", "/x/y/z", password=PW)[0], 404)
        self.assertEqual(c.send("ANNOUNCE", "/cam1", password=PW)[0], 501)   # 올리기는 받지 않음

    def test_audio_option_and_mute(self):
        srv, app = self.start(rtsp_cfg(rtsp_audio=True))
        c = self.client(srv)
        self.assertIn("m=audio", c.auth("DESCRIBE", "/cam1")[2])
        app.units["cam1"].state.camera.info["record_audio"] = False   # 소리 무음(CAP-09)
        c2 = self.client(srv)
        self.assertNotIn("m=audio", c2.auth("DESCRIBE", "/cam1")[2])

    def test_wrong_password_counts_and_locks(self):
        srv, app = self.start(rtsp_cfg())
        for i in range(5):
            c = self.client(srv)
            c.send("DESCRIBE", "/cam1")
            self.assertEqual(c.send("DESCRIBE", "/cam1", password="wrong-pass-999")[0], 401)
            c.close()                                                  # 맞히지 못하고 끝난 연결의 실패는 센다
        time.sleep(0.5)
        c = self.client(srv)
        st, hdr, _ = c.send("DESCRIBE", "/cam1")
        self.assertEqual(st, 403)                                      # 5번 틀리면 잠김(맞는 암호도)
        self.assertTrue(c.closed_within(2))
        evs = [e for e in app.audit.recent(50) if e["ev"] == "rtsp_denied"]
        self.assertEqual(sum(e.get("why") == "wrong" for e in evs), 5)
        self.assertTrue(any(e.get("why") == "locked_ip" for e in evs))

    def test_retry_on_same_connection_not_counted(self):
        """같은 연결에서 틀렸다가 곧 맞히면(클라이언트 재시도) 잠금에 세지 않는다(0.3.20 실기 시험)."""
        srv, _ = self.start(rtsp_cfg(), cams=("cam1", "cam2"))
        for _ in range(4):
            c = self.client(srv)
            c.send("DESCRIBE", "/cam1")
            self.assertEqual(c.send("DESCRIBE", "/cam1", password="wrong-pass-999")[0], 401)
            self.assertEqual(c.send("DESCRIBE", "/cam1", password="wrong-pass-998")[0], 401)
            self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW)[0], 200)
            c.close()
        time.sleep(0.3)
        self.assertEqual(srv.limiter.failures("127.0.0.1"), 0)
        self.assertEqual(len(srv.limiter._recent), 0)                 # 전체 잠금 수에도 들어가지 않음

    def test_many_wrong_on_one_connection_counted_at_once(self):
        srv, _ = self.start(rtsp_cfg())
        c = self.client(srv)
        c.send("DESCRIBE", "/cam1")
        for _ in range(rtsp.PENDING_FAILS):
            c.send("DESCRIBE", "/cam1", password="wrong-pass-999")
        self.assertEqual(srv.limiter.failures("127.0.0.1"), rtsp.PENDING_FAILS)   # 연결이 열려 있어도 바로 셈
        self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW)[0], 200)
        self.assertEqual(srv.limiter.failures("127.0.0.1"), 0)                    # 맞히면 주소별 실패는 지움

    def test_bad_shape_not_counted(self):
        """사용자 이름·realm·uri 가 다른 것은 암호 추측이 아니라 다시 묻기만 한다(세지 않음)."""
        srv, app = self.start(rtsp_cfg(), cams=("cam1", "cam2"))
        for _ in range(6):
            c = self.client(srv)
            c.send("DESCRIBE", "/cam1")
            self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW, user="admin")[0], 401)
            self.assertEqual(self.raw_describe(c, f"rtsp://127.0.0.1:{srv.port}/cam2",
                                               f"rtsp://127.0.0.1:{srv.port}/cam1")[0], 401)
            c.s.sendall(b"DESCRIBE /cam1 RTSP/1.0\r\nCSeq: 99\r\nAuthorization: Digest junk\r\n\r\n")
            self.assertEqual(c.response()[0], 401)
            c.close()
        time.sleep(0.3)
        self.assertIsNone(srv.limiter.blocked("127.0.0.1"))
        whys = {e.get("why") for e in app.audit.recent(50) if e["ev"] == "rtsp_denied"}
        self.assertTrue({"bad_user", "bad_uri"} <= whys, whys)
        self.assertNotIn("wrong", whys)

    def test_auth_log_rate_limited(self):
        """RTS-14: 인증 진단 로그는 주소·까닭마다 1분에 한 줄. 처음 나온 까닭은 꼭 남는다."""
        srv, _ = self.start(rtsp_cfg())
        with self.assertLogs("homecam.rtsp", level="DEBUG") as cm:   # 암호가 새지 않는지 DEBUG 까지 본다
            for _ in range(3):
                c = self.client(srv)
                c.send("DESCRIBE", "/cam1")
                for _ in range(4):
                    self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW, user="admin")[0], 401)
                self.assertEqual(c.send("DESCRIBE", "/cam1", password="wrong-pass-999")[0], 401)
                self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW)[0], 200)
                c.close()
            time.sleep(0.2)
        bad = [m for m in cm.output if "인증 형식이 맞지 않아" in m]
        wrong = [m for m in cm.output if "응답값이 맞지 않음" in m]
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("user", bad[0])
        self.assertIn("digest[", bad[0])                               # 처음 것은 모양까지 남는다
        self.assertEqual(len(wrong), 1, wrong)
        self.assertFalse([m for m in cm.output if PW in m or "wrong-pass-999" in m])   # 맞는·틀린 암호 모두 로그에 없다

    def test_log_slot_bounded(self):
        srv, _ = self.start(rtsp_cfg())
        self.assertEqual(srv.log_slot("10.0.0.1", "bad:user"), 0)
        self.assertIsNone(srv.log_slot("10.0.0.1", "bad:user"))
        self.assertIsNone(srv.log_slot("10.0.0.1", "bad:user"))
        self.assertEqual(srv.log_slot("10.0.0.1", "bad:uri"), 0)       # 까닭이 다르면 따로
        self.assertEqual(srv.log_slot("10.0.0.2", "bad:user"), 0)      # 주소가 다르면 따로
        srv.log_marks[("10.0.0.1", "bad:user")][0] = 0                 # 1분이 지난 셈
        self.assertEqual(srv.log_slot("10.0.0.1", "bad:user"), 2)      # 건너뛴 수를 알린다
        for i in range(rtsp.LOG_KEYS_MAX * 3):
            self.assertEqual(srv.log_slot(f"10.1.{i // 250}.{i % 250}", "wrong"), 0)   # 새 주소는 늘 남는다
            self.assertLessEqual(len(srv.log_marks), rtsp.LOG_KEYS_MAX)

    def test_auth_shape_value_chars(self):
        """RTS-15: algorithm·qop 값은 [A-Za-z0-9-] 만 남긴다."""
        auth = ('Digest username="homecam", realm="homecam", nonce="n", uri="rtsp://h/cam1", response="r", '
                'algorithm="MD5\\u001b[31m;rm -rf", qop="auth\\r\\nX: y"')
        shape = rtsp.auth_shape(rtsp.Request("DESCRIBE", "rtsp://h/cam1", {"authorization": auth}))
        alg = shape.split("algorithm=")[1].split(" ")[0]
        qop = shape.split("qop=")[1].split(" ")[0]
        self.assertRegex(alg, r"^[A-Za-z0-9-]{0,16}$")
        self.assertRegex(qop, r"^[A-Za-z0-9-]{0,16}$")
        self.assertTrue(alg.startswith("MD5"))
        self.assertIn("uri=같음", shape)

    def test_pending_fails_locked(self):
        """RTS-16: 여러 스레드가 commit_fails 를 함께 불러도 실패는 한 번씩만 센다. 교착 없음."""
        srv, _ = self.start(rtsp_cfg())
        counted = []
        cnt_lock = threading.Lock()

        class Lim:
            def failed(self, ip):
                with cnt_lock:
                    counted.append(ip)

        conn = rtsp.Conn.__new__(rtsp.Conn)
        conn.srv = type("S", (), {"limiter": Lim(), "who": staticmethod(lambda ip: "그 밖")})()
        conn.ip = "10.0.0.9"
        conn.fail_lock = threading.Lock()
        conn.state_lock = threading.Lock()
        for _ in range(20):
            conn.pending_fails = 500
            ts = [threading.Thread(target=conn.commit_fails) for _ in range(8)]
            with conn.state_lock:                                      # close 가 state_lock 을 잡은 사이에도 막히지 않는다
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(5)
            self.assertFalse(any(t.is_alive() for t in ts))
            self.assertEqual(conn.pending_fails, 0)
        self.assertEqual(len(counted), 20 * 500)
        self.assertFalse(conn.fail_lock.locked())

    def test_no_credentials_and_stale_nonce_do_not_count(self):
        srv, app = self.start(rtsp_cfg())
        c = self.client(srv)
        for _ in range(8):
            self.assertEqual(c.send("DESCRIBE", "/cam1")[0], 401)       # 자격 없음은 실패로 세지 않는다
        self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW, basic=True)[0], 401)   # Digest 모드의 Basic
        old = srv.nonce
        srv.nonce = lambda ip: f"{int(time.time()) - 1000:x}" + "0" * 32
        c.send("DESCRIBE", "/cam1")
        srv.nonce = old
        self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW)[0], 401)   # 위조·만료 nonce
        self.assertIsNone(srv.limiter.blocked("127.0.0.1"))
        self.assertEqual(self.client(srv).auth("DESCRIBE", "/cam1")[0], 200)

    def test_stale_nonce_flag(self):
        srv, _ = self.start(rtsp_cfg())
        t = f"{int(time.time()) - rtsp.NONCE_TTL_S - 5:x}"
        mac = rtsp.hmac.new(srv.nonce_key, f"{t}:127.0.0.1".encode(), hashlib.sha256).hexdigest()[:32]
        c = self.client(srv)
        c.nonce = t + mac
        st, hdr, _ = c.send("DESCRIBE", "/cam1", password=PW)
        self.assertEqual(st, 401)
        self.assertIn("stale=TRUE", hdr["www-authenticate"])

    def raw_describe(self, c, uri, digest_uri, password=PW):
        """요청 줄 URI 와 Digest uri 를 따로 정해 보낸다."""
        ha1 = rtsp.digest_ha1("homecam", password)
        ha2 = hashlib.md5(f"DESCRIBE:{digest_uri}".encode()).hexdigest()
        resp = hashlib.md5(f"{ha1}:{c.nonce}:{ha2}".encode()).hexdigest()
        auth = f'Digest username="homecam", realm="homecam", nonce="{c.nonce}", uri="{digest_uri}", response="{resp}"'
        c.cseq += 1
        c.s.sendall(f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: {c.cseq}\r\nAuthorization: {auth}\r\n\r\n".encode())
        return c.response()

    def test_digest_uri_must_match_request(self):
        """엿본 Digest 응답을 다른 카메라·경로 요청에 다시 쓰지 못한다(RT-03)."""
        srv, app = self.start(rtsp_cfg(), cams=("cam1", "cam2"))
        c = self.client(srv)
        c.send("DESCRIBE", "/cam1")
        uri1 = f"rtsp://127.0.0.1:{srv.port}/cam1"
        self.assertEqual(self.raw_describe(c, f"rtsp://127.0.0.1:{srv.port}/cam2", uri1)[0], 401)
        self.assertEqual(self.raw_describe(c, uri1 + "/", uri1)[0], 200)    # 끝의 / 만 다른 것은 같은 경로

    def test_response_headers_drop_userinfo(self):
        """요청 URI 에 넣은 user:pw 가 Content-Base·RTP-Info 로 되돌아가지 않는다(RT-04)."""
        self.assertEqual(rtsp.safe_host("rtsp://u:secret@10.0.0.2:8554/cam1"), "10.0.0.2:8554")
        self.assertEqual(rtsp.safe_host("rtsp://u:secret@[fe80::1]:8554/cam1"), "[fe80::1]:8554")
        self.assertEqual(rtsp.safe_host("rtsp://h%0d%0aX:1/cam1"), "")
        self.assertEqual(rtsp.safe_host("/cam1"), "")
        srv, _ = self.start(rtsp_cfg())
        c = self.client(srv)
        c.send("DESCRIBE", "/cam1")
        st, hdr, _ = c.send("DESCRIBE", "/cam1", password=PW)
        self.assertEqual((st, hdr["content-base"]), (200, f"rtsp://127.0.0.1:{srv.port}/cam1/"))
        raw_uri = f"rtsp://homecam:{PW}@127.0.0.1:{srv.port}/cam1"
        st, hdr, _ = self.raw_describe(c, raw_uri, raw_uri)
        self.assertEqual(st, 200)
        self.assertNotIn(PW, repr(hdr))

    def test_allow_empty_warns(self):
        with self.assertLogs("homecam.rtsp", "WARNING") as cm:
            self.start(rtsp_cfg())
        self.assertTrue(any("allow" in m for m in cm.output))

    def test_basic_mode(self):
        srv, _ = self.start(rtsp_cfg(rtsp_auth="basic", rtsp_password_hash=hash_password(PW)))
        c = self.client(srv)
        st, hdr, _ = c.send("DESCRIBE", "/cam1")
        self.assertEqual((st, hdr["www-authenticate"]), (401, 'Basic realm="homecam"'))
        self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW, basic=True)[0], 200)
        self.assertEqual(c.send("DESCRIBE", "/cam1", password="nope-nope-nope", basic=True)[0], 401)
        self.assertEqual(c.send("DESCRIBE", "/cam1", password=PW, basic=True, user="admin")[0], 401)

    def test_preauth_timeout(self):
        old = rtsp.PREAUTH_S
        rtsp.PREAUTH_S = 1.0
        self.addCleanup(setattr, rtsp, "PREAUTH_S", old)
        srv, _ = self.start(rtsp_cfg())
        c = self.client(srv)
        c.send("OPTIONS", "/cam1")                     # OPTIONS 는 인증이 아니라 시간을 늘리지 않는다
        self.assertTrue(c.closed_within(3))
        c2 = self.client(srv)
        c2.s.sendall(b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n")   # 머리를 끝내지 않고 버팀(느린 요청)
        self.assertTrue(c2.closed_within(3))

    def test_session_limits(self):
        srv, _ = self.start(rtsp_cfg(rtsp_max_per_cam=2, rtsp_max_sessions=3), self.init, cams=("cam1", "cam2"))
        tr = {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"}

        def setup(cam):
            c = self.client(srv)
            self.assertEqual(c.auth("DESCRIBE", f"/{cam}")[0], 200)
            return c, c.send("SETUP", f"/{cam}/trackID=0", tr, password=PW)[0]
        held = [setup("cam1"), setup("cam1")]
        self.assertEqual([s for _, s in held], [200, 200])
        self.assertEqual(setup("cam1")[1], 453)          # 카메라당 2
        held.append(setup("cam2"))
        self.assertEqual(held[-1][1], 200)
        self.assertEqual(setup("cam2")[1], 453)          # 전체 3
        held[0][0].close()
        time.sleep(0.5)
        self.assertEqual(setup("cam1")[1], 200)          # 닫으면 자리가 난다

    def test_setup_transport_and_state(self):
        srv, _ = self.start(rtsp_cfg(), self.init)
        c = self.client(srv)
        self.assertEqual(c.auth("SETUP", "/cam1/trackID=0", {"Transport": "RTP/AVP/TCP;interleaved=0-1"})[0], 455)  # DESCRIBE 전
        c.auth("DESCRIBE", "/cam1")
        self.assertEqual(c.send("SETUP", "/cam1/trackID=0", {"Transport": "RTP/AVP;unicast;client_port=5000-5001"},
                                password=PW)[0], 461)    # UDP 는 받지 않음
        self.assertEqual(c.send("SETUP", "/cam1/trackID=0", {"Transport": "RTP/AVP/TCP;interleaved=7-9"},
                                password=PW)[0], 461)
        self.assertEqual(c.send("SETUP", "/cam1/trackID=5", {"Transport": "RTP/AVP/TCP"}, password=PW)[0], 404)
        self.assertEqual(c.send("PLAY", "/cam1", {"Session": "nope"}, password=PW)[0], 454)
        st, hdr, _ = c.send("SETUP", "/cam1/trackID=0", {"Transport": "RTP/AVP/TCP;interleaved=0-1"}, password=PW)
        self.assertEqual(st, 200)
        sid = hdr["session"].split(";")[0]
        self.assertIn("timeout=60", hdr["session"])
        self.assertEqual(c.send("DESCRIBE", "/cam2", password=PW)[0], 404)
        self.assertEqual(c.send("GET_PARAMETER", "/cam1", {"Session": sid}, password=PW)[0], 200)
        self.assertEqual(c.send("TEARDOWN", "/cam1", {"Session": sid}, password=PW)[0], 200)
        self.assertTrue(c.closed_within(2))

    def test_camera_not_ready_503(self):
        old = rtsp.READY_WAIT_S
        rtsp.READY_WAIT_S = 0.3
        self.addCleanup(setattr, rtsp, "READY_WAIT_S", old)
        srv, _ = self.start(rtsp_cfg(), None)
        self.assertEqual(self.client(srv).auth("DESCRIBE", "/cam1")[0], 503)

    def test_blocked_hook(self):
        srv, _ = self.start(rtsp_cfg(), self.init)
        srv.blocked = lambda: "privacy"                 # 사생활 모드(SRV-09)가 쓸 자리
        self.assertEqual(self.client(srv).auth("DESCRIBE", "/cam1")[0], 503)

    def test_not_allowed_ip_closed(self):
        srv, app = self.start(rtsp_cfg(rtsp_allow=["10.0.0.0/8"]))
        c = self.client(srv)
        self.assertTrue(c.closed_within(2))
        self.assertTrue(any(e["ev"] == "rtsp_denied" and e.get("why") == "not_allowed" for e in app.audit.recent(10)))

    def test_connection_limit(self):
        srv, _ = self.start(rtsp_cfg())
        cs = [self.client(srv) for _ in range(rtsp.MAX_CONNS_PER_IP)]
        for c in cs:
            self.assertEqual(c.send("OPTIONS", "/cam1")[0], 200)
        extra = self.client(srv)
        self.assertTrue(extra.closed_within(2))

    def test_fuzz(self):
        """무작위로 깨뜨린 요청과 바이트를 보내도 서버가 죽지 않고, 그 뒤 정상 요청이 된다."""
        old = rtsp.PREAUTH_S
        rtsp.PREAUTH_S = 1.0
        self.addCleanup(setattr, rtsp, "PREAUTH_S", old)
        srv, _ = self.start(rtsp_cfg(), self.init)
        rnd = random.Random(20261208)
        seeds = [b"OPTIONS rtsp://h/cam1 RTSP/1.0\r\nCSeq: 1\r\n\r\n",
                 b"DESCRIBE rtsp://h/cam1 RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Digest username=\"homecam\", "
                 b"realm=\"homecam\", nonce=\"00\", uri=\"/\", response=\"00\"\r\n\r\n",
                 b"SETUP rtsp://h/cam1/trackID=0 RTSP/1.0\r\nCSeq: 3\r\nTransport: RTP/AVP/TCP;interleaved=0-1\r\n\r\n",
                 b"$\x00\x00\x10" + b"\x80" * 16,
                 b"GET_PARAMETER * RTSP/1.0\r\nCSeq: 4\r\nContent-Length: 10\r\n\r\n0123456789"]

        def mutate(b: bytes) -> bytes:
            b = bytearray(b)
            for _ in range(rnd.randint(1, 8)):
                op = rnd.randrange(5)
                i = rnd.randrange(len(b) + 1)
                if op == 0 and b:
                    b[min(i, len(b) - 1)] = rnd.randrange(256)
                elif op == 1:
                    b[i:i] = bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 40)))
                elif op == 2 and b:
                    del b[i:i + rnd.randint(1, 20)]
                elif op == 3:
                    b[i:i] = rnd.choice([b"\r\n", b":", b" ", b"\x00", b"$", b"Content-Length: 99999\r\n",
                                         b"A" * 1500, b"X: y\r\n" * 40])
                else:
                    b += rnd.choice(seeds)
            return bytes(b)

        for n in range(300):
            data = mutate(rnd.choice(seeds)) if n % 5 else bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 3000)))
            try:
                s = socket.create_connection(("127.0.0.1", srv.port), timeout=3)
                s.sendall(data)
                s.shutdown(socket.SHUT_WR)
                s.settimeout(3)
                while s.recv(65536):
                    pass
            except OSError:
                pass
            finally:
                s.close()
        time.sleep(0.3)
        with srv.lock:
            self.assertEqual((srv.nconn, srv.sessions), (0, {}))   # 연결·세션이 모두 정리됨
        srv.limiter = rtsp.LoginLimiter()                # 깨진 Digest 가 틀린 암호로 세어져 잠겼을 수 있다(그것도 의도)
        c = self.client(srv)
        self.assertEqual(c.send("OPTIONS", "/cam1")[0], 200)
        self.assertEqual(c.auth("DESCRIBE", "/cam1")[0], 200)


@unittest.skipUnless(FFMPEG, "ffmpeg 없음")
class PlaybackTest(unittest.TestCase):
    """공기계 시뮬레이터 → LiveRelay → RTSP → ffmpeg(실제 클라이언트). 웹 시청과 공기계 연결을 나눠 쓴다."""

    @classmethod
    def setUpClass(cls):
        from homecam.server import App
        cls.tmp = tempfile.TemporaryDirectory()
        fake = camsim.FakeCamera(1, Path(cls.tmp.name), FFMPEG)
        cs = ThreadingHTTPServer(("127.0.0.1", 0), camsim.make_handler(fake, "c" * 32))
        cs.daemon_threads = True
        threading.Thread(target=cs.serve_forever, daemon=True).start()
        cls.cam_srv = cs
        cls.cfg = Config(host="127.0.0.1", port=0, password_hash=hash_password("x" * 10), hub_allow=["127.0.0.1"],
                         hub_token="h" * 32, camera_token="c" * 32,
                         camera_base_url=f"http://127.0.0.1:{cs.server_address[1]}",
                         rtsp_enabled=True, rtsp_digest_ha1=rtsp.digest_ha1("homecam", PW), rtsp_audio=True)
        cls.app = App(cls.cfg)
        cls.app.start()
        cls.srv = rtsp.RtspServer(cls.app, port=0)
        cls.srv.start()
        cls.app.rtsp = cls.srv

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        cls.cam_srv.shutdown()
        cls.tmp.cleanup()

    def url(self, pw=PW):
        return f"rtsp://homecam:{pw}@127.0.0.1:{self.srv.port}/cam1"

    def test_ffmpeg_decodes_video_and_audio(self):
        r = subprocess.run([FFMPEG, "-v", "error", "-rtsp_transport", "tcp", "-i", self.url(), "-t", "4", "-map", "0",
                            "-f", "null", "-", "-progress", "pipe:1"], capture_output=True, text=True, timeout=60)
        frames = [int(l.split("=")[1]) for l in r.stdout.splitlines() if l.startswith("frame=")]
        self.assertTrue(frames and frames[-1] >= 30, r.stderr[-500:])
        self.assertEqual(r.stderr.strip(), "")                          # 디코드·시각 경고 없음
        evs = [e["ev"] for e in self.app.audit.recent(20)]
        self.assertIn("rtsp_start", evs)
        self.assertIn("rtsp_end", evs)

    def test_two_viewers_share_one_camera_connection(self):
        relay = self.app.primary.live["lq"]
        procs = [subprocess.Popen([FFMPEG, "-v", "error", "-rtsp_transport", "tcp", "-i", self.url(), "-t", "4",
                                   "-f", "null", "-"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                 for _ in range(2)]
        time.sleep(2.5)
        self.assertEqual(relay.viewer_count(), 2)                       # 두 시청자가 한 중계(공기계 연결 하나)에 붙음
        for p in procs:
            self.assertEqual(p.wait(60), 0)

    def test_hub_status_has_rtsp_paths(self):
        st = self.app.rtsp_status()
        self.assertEqual((st["enabled"], st["port"]), (True, self.cfg.rtsp_port))
        self.assertEqual([c["id"] for c in st["cams"]], ["cam1"])
        self.assertNotIn("path", st["cams"][0])
        self.assertNotIn(PW, repr(st))


class HubStatusOffTest(unittest.TestCase):
    def test_disabled(self):
        from homecam.server import App
        app = App(Config(host="127.0.0.1", hub_token="h" * 32, camera_token="c" * 32))
        st = app.rtsp_status()
        self.assertEqual((st["enabled"], st["port"]), (False, 0))
        self.assertFalse(any(c["ok"] for c in st["cams"]))
        # online: RTSP 를 꺼도 간다. 서버가 막 켜져 공기계 소식이 아직 없으면 null(모름)
        self.assertEqual([c["online"] for c in st["cams"]], [None])

    def test_name_cut_and_cam_limit(self):
        from homecam.config import CameraConfig
        from homecam.server import App
        cams = [CameraConfig(f"cam{i}", "가" * 40, "", "c" * 32) for i in range(10)]
        app = App(Config(host="127.0.0.1", hub_token="h" * 32, camera_token="c" * 32, cameras=cams))
        st = app.rtsp_status()
        self.assertEqual(len(st["cams"]), 8)                                   # 드라이버 한도
        self.assertTrue(all(len(c["name"].encode()) <= 64 for c in st["cams"]))
        self.assertEqual(st["cams"][0]["name"], "가" * 21)                     # 글자 중간에서 자르지 않음


if __name__ == "__main__":
    unittest.main()
