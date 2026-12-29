"""SmartThings 앱 카메라 그룹용 RTSP(ST-04, IFR-01·IFR-02).

- 공기계 저화질(lq) 실시간 중계(LiveRelay)에 시청자로 붙어, fMP4 조각의 H.264(와 설정하면 AAC)를
  다시 인코딩하지 않고 RTP 로 싸서 보낸다. 공기계 연결은 웹 시청과 합쳐 카메라마다 하나다
- 경로는 rtsp://<RPi>:<포트>/<카메라 id>. 재생(DESCRIBE·SETUP·PLAY)만 받는다
- 전송은 TCP interleaved 만(UDP 는 461). 열 포트가 하나로 끝난다
- 인증은 RTSP 전용 계정 하나. 기본 Digest(설정에는 HA1 만), 앱이 Digest 를 못 하면 Basic(설정 auth = "basic")
- 바깥 입력 지키기: 요청 줄·헤더 길이와 개수 상한, 본문 상한, 인증 전 시간 제한, 동시 연결·세션 상한,
  허용 주소(기본 사설 대역), 틀린 암호 잠금(IP 15분부터 두 배, 최대 24시간)
- 사생활 모드(SRV-09)를 구현하면 blocked() 가 이유를 돌려주게 하고, 켜질 때 close_all() 을 부른다
- 로그와 감사 로그에는 주소 대신 "허브 / 그 밖"만 일반 로그에 남긴다(감사 로그는 다른 기록처럼 IP 를 남김)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import itertools
import logging
import queue
import re
import secrets
import socket
import struct
import threading
import time
import urllib.parse

from .auth import LoginLimiter, verify_password
from .live import Mp4Error, find, iter_boxes

log = logging.getLogger(__name__)

REALM = "homecam"
MAX_LINE = 1024            # 요청 줄·헤더 한 줄(CRLF 포함)
MAX_HEADERS = 32
MAX_HEAD = 8192            # 요청 머리 전체
MAX_BODY = 1024            # GET_PARAMETER 등의 본문(읽고 버림)
MAX_URI = 512
PREAUTH_S = 10.0           # 연결 뒤 이 안에 인증을 통과하지 못하면 끊는다
IDLE_S = 60                # 세션 시간 제한(Session: ;timeout=). 인증 뒤 이만큼 요청·RTCP 가 없으면 끊는다
IO_TIMEOUT_S = 10.0        # 쓰기가 이만큼 막히면 끊는다(읽기는 위 마감 시각으로 따로 본다)
READY_WAIT_S = 8.0         # DESCRIBE 때 공기계 영상(init)을 기다리는 시간(웹 시청과 같음)
TAKE_TIMEOUT_S = 15.0      # 보내는 중 이만큼 조각이 없으면 끊는다(웹 시청과 같음)
NONCE_TTL_S = 300
PENDING_FAILS = 3          # 한 연결에서 이만큼 틀리면 바로 잠금에 센다
LOG_EVERY_S = 60           # 인증 진단 로그는 주소·까닭마다 이 간격에 한 줄(RTS-14)
LOG_KEYS_MAX = 256         # 진단 로그 제한이 기억하는 (주소, 까닭) 수 상한
MAX_CONNS = 16
MAX_CONNS_PER_IP = 8
RTP_MAX = 1400             # RTP 본문 최대(FU-A 로 나눔)
SR_EVERY_S = 5.0
PT_VIDEO, PT_AUDIO = 96, 97
PUBLIC = "OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER"
TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}")
HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}")
CAM_PATH = re.compile(r"/([a-z0-9_-]{1,16})(?:/(?:trackID=(\d{1,2}))?)?/?")
PRIVATE_NETS = [ipaddress.ip_network(n) for n in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fc00::/7", "fe80::/10")]
REASONS = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 413: "Request Entity Too Large", 414: "Request-URI Too Long",
           431: "Request Header Fields Too Large", 453: "Not Enough Bandwidth", 454: "Session Not Found",
           455: "Method Not Valid in This State", 459: "Aggregate Operation Not Allowed",
           461: "Unsupported Transport", 500: "Internal Server Error", 501: "Not Implemented",
           503: "Service Unavailable", 505: "RTSP Version Not Supported"}


class BadRequest(Exception):
    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status = status


class Closed(Exception):
    pass


def digest_ha1(user: str, password: str) -> str:
    """설정 파일에 넣는 Digest 값. 암호 대신 이것만 둔다(이 값으로도 로그인할 수 있으니 설정 파일 권한으로 지킨다)."""
    return hashlib.md5(f"{user}:{REALM}:{password}".encode()).hexdigest()


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def norm_ip(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        return str(a.ipv4_mapped)
    return str(a)


def allow_nets(values) -> list:
    """설정 [rtsp] allow(주소나 CIDR). 비어 있으면 사설 대역."""
    if not values:
        return list(PRIVATE_NETS)
    return [ipaddress.ip_network(str(v).strip(), strict=False) for v in values]


def ip_allowed(ip: str, nets) -> bool:
    try:
        a = ipaddress.ip_address(norm_ip(ip))
    except ValueError:
        return False
    return any(a.version == n.version and a in n for n in nets)


# ---------------------------------------------------------------- 요청 읽기

class Reader:
    """소켓에서 요청 머리와 interleaved 프레임을 읽는다. 읽기 마감 시각은 부르는 쪽이 정한다."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = bytearray()
        self.deadline = time.monotonic() + PREAUTH_S

    def _fill(self):
        while True:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise Closed("시간 초과")
            try:
                self.sock.settimeout(min(left, IO_TIMEOUT_S))
                b = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as e:
                raise Closed(str(e)) from e
            if not b:
                raise Closed("상대가 닫음")
            self.buf += b
            return

    def peek(self) -> int:
        while not self.buf:
            self._fill()
        return self.buf[0]

    def read(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def line(self, limit: int) -> str:
        while True:
            i = self.buf.find(b"\n", 0, limit)
            if i >= 0:
                raw = bytes(self.buf[:i + 1])
                del self.buf[:i + 1]
                return raw.decode("latin-1").rstrip("\r\n")
            if len(self.buf) >= limit:
                raise BadRequest(400, "줄이 너무 깁니다")
            self._fill()


class Request:
    def __init__(self, method: str, uri: str, headers: dict[str, str]):
        self.method, self.uri, self.headers = method, uri, headers
        self.cseq = headers.get("cseq")


def read_request(r: Reader) -> Request:
    first = r.line(MAX_LINE)
    while first == "":            # 요청 사이의 빈 줄은 건너뛴다(개수 제한은 없고 읽기 마감 시각이 막는다)
        first = r.line(MAX_LINE)
    parts = first.split(" ")
    if len(parts) != 3:
        raise BadRequest(400, "요청 줄 형식")
    method, uri, ver = parts
    if not TOKEN.fullmatch(method):
        raise BadRequest(400, "메서드 형식")
    if ver != "RTSP/1.0":
        raise BadRequest(505, "RTSP 판")
    if not uri or len(uri) > MAX_URI or any(ord(c) < 0x21 or ord(c) > 0x7e for c in uri):
        raise BadRequest(414 if len(uri) > MAX_URI else 400, "URI 형식")
    headers: dict[str, str] = {}
    total = len(first)
    while True:
        ln = r.line(MAX_LINE)
        if ln == "":
            break
        total += len(ln) + 2
        if len(headers) >= MAX_HEADERS or total > MAX_HEAD:
            raise BadRequest(431, "헤더가 너무 많습니다")
        if ln[0] in " \t":
            raise BadRequest(400, "헤더 이어 쓰기는 받지 않음")
        name, sep, value = ln.partition(":")
        if not sep or not HEADER_NAME.fullmatch(name):
            raise BadRequest(400, "헤더 형식")
        value = value.strip()
        if any(ord(c) < 0x20 and c != "\t" for c in value):
            raise BadRequest(400, "헤더 값 형식")
        key = name.lower()
        if key in headers:
            raise BadRequest(400, "같은 헤더가 두 번")
        headers[key] = value
    cl = headers.get("content-length")
    if cl is not None:
        if not cl.isdigit() or len(cl) > 6:
            raise BadRequest(400, "Content-Length 형식")
        n = int(cl)
        if n > MAX_BODY:
            raise BadRequest(413, "본문이 너무 큽니다")
        r.read(n)   # 버린다
    cseq = headers.get("cseq")
    if cseq is None or not cseq.isdigit() or len(cseq) > 10:
        raise BadRequest(400, "CSeq 형식")
    return Request(method, uri, headers)


def uri_path(uri: str) -> str | None:
    """요청 URI 의 경로(절대 URI 면 경로만). 끝의 / 는 같게 본다. 해석하지 못하면 None."""
    try:
        path = urllib.parse.urlsplit(uri).path if "://" in uri else uri
    except ValueError:
        return None
    return path.rstrip("/") or "/"


HOSTNAME = re.compile(r"[A-Za-z0-9.-]{1,253}|[0-9A-Fa-f:.]{2,45}")


def safe_host(uri: str) -> str:
    """응답 헤더(Content-Base, RTP-Info)에 넣을 호스트:포트. URI 의 user:pw@ 는 버리고 다시 만든다(RT-04)."""
    if "://" not in uri:
        return ""
    try:
        u = urllib.parse.urlsplit(uri)
        host, port = u.hostname, u.port
    except ValueError:
        return ""
    if not host or not HOSTNAME.fullmatch(host):
        return ""
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


SHAPE_VALUE = re.compile(r"[^A-Za-z0-9-]")


def auth_shape(req: "Request") -> str:
    """진단용: Authorization 헤더의 방식과 칸 이름(값은 빼고). algorithm·qop 값과 uri 가 요청과 같은지만 덧붙인다."""
    value = req.headers.get("authorization", "")
    parsed = parse_auth(value) if value else None
    if not parsed:
        return "형식 없음" if value else "헤더 없음"
    scheme, data = parsed
    if scheme == "basic":
        return "basic"
    keys = ",".join(sorted(data))
    extra = []
    for k in ("algorithm", "qop"):
        v = data.get(k)
        if v is not None:
            extra.append(f"{k}={SHAPE_VALUE.sub('', v)[:16]}")   # 바깥 값이라 글자를 좁혀 남긴다(RTS-15)
    if "uri" in data:
        extra.append("uri=" + ("같음" if uri_path(data["uri"]) == uri_path(req.uri) else "다름"))
    return f"digest[{keys}] " + " ".join(extra)


def parse_auth(value: str) -> tuple[str, dict[str, str] | str] | None:
    """Authorization 헤더. ("digest", {...}) 또는 ("basic", "user:pw") 또는 None."""
    scheme, _, rest = value.partition(" ")
    scheme = scheme.lower()
    if scheme == "basic":
        try:
            raw = base64.b64decode(rest.strip(), validate=True)
            return "basic", raw.decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    if scheme != "digest":
        return None
    out: dict[str, str] = {}
    for m in re.finditer(r'\s*([A-Za-z]+)\s*=\s*(?:"([^"]*)"|([^\s,]*))\s*,?', rest):
        k = m.group(1).lower()
        if k in out or len(out) >= 12:
            return None
        out[k] = m.group(2) if m.group(2) is not None else m.group(3)
    return "digest", out


# ---------------------------------------------------------------- fMP4 → 표본

class TrackInfo:
    def __init__(self, kind: str, track_id: int, timescale: int):
        self.kind, self.track_id, self.timescale = kind, track_id, timescale
        self.default_dur = 0
        self.default_size = 0
        # 영상
        self.nal_len = 4
        self.sps: list[bytes] = []
        self.pps: list[bytes] = []
        # 소리
        self.asc = b""
        self.rate = 0
        self.channels = 0


def _descriptor(buf: bytes, i: int) -> tuple[int, int, int]:
    """MPEG-4 기술자(tag, 본문 시작, 본문 끝)."""
    tag = buf[i]
    i += 1
    size = 0
    for _ in range(4):
        b = buf[i]
        i += 1
        size = (size << 7) | (b & 0x7F)
        if not b & 0x80:
            break
    return tag, i, i + size


def _asc_from_esds(buf: bytes, s: int, e: int) -> bytes:
    i = s + 4                                   # 판·플래그
    tag, ds, de = _descriptor(buf, i)           # ES_Descriptor
    if tag != 0x03:
        return b""
    flags = buf[ds + 2]
    j = ds + 3
    if flags & 0x80:
        j += 2
    if flags & 0x40:
        j += 1 + buf[j]
    if flags & 0x20:
        j += 2
    tag, cs, ce = _descriptor(buf, j)           # DecoderConfigDescriptor
    if tag != 0x04:
        return b""
    k = cs + 13
    while k < ce:
        tag, ss, se = _descriptor(buf, k)
        if tag == 0x05:
            return bytes(buf[ss:min(se, e)])
        k = se
    return b""


AAC_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]


def parse_init(data: bytes) -> dict[int, TrackInfo]:
    """init 세그먼트(ftyp+moov)에서 H.264·AAC 트랙 정보를 읽는다."""
    tracks: dict[int, TrackInfo] = {}
    for s, e in find(data, [b"moov", b"trak"]):
        tid = handler = timescale = None
        for ts, _ in find(data, [b"tkhd"], s, e):
            tid = struct.unpack_from(">I", data, ts + (20 if data[ts] == 1 else 12))[0]
        for hs, _ in find(data, [b"mdia", b"hdlr"], s, e):
            handler = data[hs + 8:hs + 12]
        for ms, _ in find(data, [b"mdia", b"mdhd"], s, e):
            timescale = struct.unpack_from(">I", data, ms + (20 if data[ms] == 1 else 12))[0]
        if tid is None or not timescale:
            continue
        for ss, se in find(data, [b"mdia", b"minf", b"stbl", b"stsd"], s, e):
            for typ, es, ee in iter_boxes(data, ss + 8, se):
                if handler == b"vide" and typ in (b"avc1", b"avc3"):
                    t = TrackInfo("video", tid, timescale)
                    for t2, cs, ce in iter_boxes(data, es + 78, ee):
                        if t2 != b"avcC":
                            continue
                        t.nal_len = (data[cs + 4] & 3) + 1
                        i = cs + 5
                        n = data[i] & 0x1F
                        i += 1
                        for _ in range(n):
                            ln = struct.unpack_from(">H", data, i)[0]
                            t.sps.append(bytes(data[i + 2:i + 2 + ln]))
                            i += 2 + ln
                        n = data[i]
                        i += 1
                        for _ in range(n):
                            ln = struct.unpack_from(">H", data, i)[0]
                            t.pps.append(bytes(data[i + 2:i + 2 + ln]))
                            i += 2 + ln
                    if t.sps and t.pps:
                        tracks[tid] = t
                elif handler == b"soun" and typ == b"mp4a":
                    t = TrackInfo("audio", tid, timescale)
                    for t2, cs, ce in iter_boxes(data, es + 28, ee):
                        if t2 == b"esds":
                            t.asc = _asc_from_esds(data, cs, ce)
                    if len(t.asc) >= 2:
                        obj = t.asc[0] >> 3
                        idx = ((t.asc[0] & 7) << 1) | (t.asc[1] >> 7)
                        t.channels = (t.asc[1] >> 3) & 0xF
                        if obj == 2 and idx < len(AAC_RATES) and t.channels:
                            t.rate = AAC_RATES[idx]
                            tracks[tid] = t
    for s, _ in find(data, [b"moov", b"mvex", b"trex"]):
        tid, dur, size = struct.unpack_from(">I4xII", data, s + 4)
        if tid in tracks:
            tracks[tid].default_dur, tracks[tid].default_size = dur, size
    return tracks


def fragment_samples(frag: bytes, tracks: dict[int, TrackInfo]):
    """moof+mdat 조각의 표본을 (트랙 id, 표시 시각(트랙 단위), 키프레임 여부, 데이터)로 낸다."""
    moof_s = 0
    moof_end = None
    for typ, s, e in iter_boxes(frag):
        if typ == b"moof":
            moof_s, moof_end = s - 8, e
            break
    if moof_end is None:
        raise Mp4Error("moof 없음")
    out = []
    next_pos = None
    for s, e in find(frag, [b"moof", b"traf"]):
        tid = None
        default_dur = default_size = default_flags = None
        base_off = moof_s
        for ts, _ in find(frag, [b"tfhd"], s, e):
            flags = int.from_bytes(frag[ts + 1:ts + 4], "big")
            tid = struct.unpack_from(">I", frag, ts + 4)[0]
            o = ts + 8
            if flags & 0x1:
                o += 8              # base-data-offset 는 파일 기준이라 스트림에서는 쓰지 않는다(moof 기준으로 봄)
            if flags & 0x2:
                o += 4
            if flags & 0x8:
                default_dur = struct.unpack_from(">I", frag, o)[0]
                o += 4
            if flags & 0x10:
                default_size = struct.unpack_from(">I", frag, o)[0]
                o += 4
            if flags & 0x20:
                default_flags = struct.unpack_from(">I", frag, o)[0]
        info = tracks.get(tid)
        base = None
        for ds, _ in find(frag, [b"tfdt"], s, e):
            base = struct.unpack_from(">Q" if frag[ds] == 1 else ">I", frag, ds + 4)[0]
        for rs, _ in find(frag, [b"trun"], s, e):
            ver = frag[rs]
            flags = int.from_bytes(frag[rs + 1:rs + 4], "big")
            count = struct.unpack_from(">I", frag, rs + 4)[0]
            o = rs + 8
            if flags & 0x1:
                pos = base_off + struct.unpack_from(">i", frag, o)[0]
                o += 4
            else:
                pos = next_pos if next_pos is not None else moof_end + 8
            first_flags = None
            if flags & 0x4:
                first_flags = struct.unpack_from(">I", frag, o)[0]
                o += 4
            t = base or 0
            for i in range(count):
                dur = default_dur if default_dur is not None else (info.default_dur if info else 0)
                size = default_size if default_size is not None else (info.default_size if info else 0)
                sflags = first_flags if (i == 0 and first_flags is not None) else default_flags
                cts = 0
                if flags & 0x100:
                    dur = struct.unpack_from(">I", frag, o)[0]
                    o += 4
                if flags & 0x200:
                    size = struct.unpack_from(">I", frag, o)[0]
                    o += 4
                if flags & 0x400:
                    sflags = struct.unpack_from(">I", frag, o)[0]
                    o += 4
                if flags & 0x800:
                    cts = struct.unpack_from(">i" if ver == 1 else ">I", frag, o)[0]
                    o += 4
                if pos < 0 or pos + size > len(frag):
                    raise Mp4Error("표본 위치 오류")
                if info is not None and base is not None:
                    key = sflags is not None and not (sflags & 0x10000)
                    out.append((tid, t + cts, key, frag[pos:pos + size]))
                pos += size
                t += dur
            next_pos = pos
    return out


def split_nals(sample: bytes, nal_len: int) -> list[bytes]:
    out, i, n = [], 0, len(sample)
    while i + nal_len <= n:
        ln = int.from_bytes(sample[i:i + nal_len], "big")
        i += nal_len
        if ln == 0 or i + ln > n:
            break
        out.append(sample[i:i + ln])
        i += ln
    return out


# ---------------------------------------------------------------- RTP

class RtpTrack:
    def __init__(self, info: TrackInfo, index: int):
        self.info = info
        self.index = index
        self.pt = PT_VIDEO if info.kind == "video" else PT_AUDIO
        self.clock = 90000 if info.kind == "video" else info.rate
        self.ssrc = secrets.randbits(32)
        self.seq = secrets.randbits(16)
        self.ts0 = secrets.randbits(32)
        self.channel: int | None = None
        self.packets = 0
        self.octets = 0
        self.last_ts = self.ts0
        self.last_rel = 0.0   # 마지막으로 보낸 표본의 시각(초, 세션 첫 표본 기준)

    def header(self, marker: bool, ts: int) -> bytes:
        h = struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | self.pt, self.seq, ts, self.ssrc)
        self.seq = (self.seq + 1) & 0xFFFF
        return h

    def frame(self, payload: bytes, marker: bool, ts: int) -> bytes:
        pkt = self.header(marker, ts) + payload
        self.packets += 1
        self.octets += len(payload)
        self.last_ts = ts
        return b"$" + bytes([self.channel]) + struct.pack(">H", len(pkt)) + pkt

    def h264(self, nals: list[bytes], ts: int) -> list[bytes]:
        out = []
        for k, nal in enumerate(nals):
            last = k == len(nals) - 1
            if len(nal) <= RTP_MAX:
                out.append(self.frame(nal, last, ts))
                continue
            ind = (nal[0] & 0xE0) | 28
            typ = nal[0] & 0x1F
            body = nal[1:]
            step = RTP_MAX - 2
            for off in range(0, len(body), step):
                start, end = off == 0, off + step >= len(body)
                hdr = bytes([ind, (0x80 if start else 0) | (0x40 if end else 0) | typ])
                out.append(self.frame(hdr + body[off:off + step], last and end, ts))
        return out

    def aac(self, frame: bytes, ts: int) -> list[bytes]:
        if len(frame) >= 1 << 13:
            return []
        return [self.frame(struct.pack(">HH", 16, len(frame) << 3) + frame, True, ts)]

    def sender_report(self, wall0: float) -> bytes:
        """RTCP SR. 벽시계 = 첫 표본을 보낸 시각 + 미디어 시각. 트랙끼리 같은 기준이라 영상·소리 맞춤이 흔들리지 않는다."""
        now = wall0 + self.last_rel + 2208988800
        sec = int(now)
        frac = int((now - sec) * (1 << 32)) & 0xFFFFFFFF
        pkt = struct.pack(">BBHIIIIII", 0x80, 200, 6, self.ssrc, sec & 0xFFFFFFFF, frac,
                          self.last_ts & 0xFFFFFFFF, self.packets & 0xFFFFFFFF, self.octets & 0xFFFFFFFF)
        return b"$" + bytes([self.channel + 1]) + struct.pack(">H", len(pkt)) + pkt


def sdp_for(tracks: list[RtpTrack], cam_id: str, server_ip: str) -> str:
    fam = "IP6" if ":" in server_ip else "IP4"
    lines = ["v=0", f"o=- {secrets.randbits(31)} 1 IN {fam} {server_ip}", f"s=homecam {cam_id}",
             f"c=IN {fam} {'::' if fam == 'IP6' else '0.0.0.0'}", "t=0 0", "a=control:*", "a=range:npt=0-"]
    for t in tracks:
        i = t.info
        if i.kind == "video":
            sps = i.sps[0]
            plid = sps[1:4].hex().upper() if len(sps) >= 4 else "42E01F"
            sets = ",".join(base64.b64encode(x).decode() for x in (i.sps[:1] + i.pps[:1]))
            lines += [f"m=video 0 RTP/AVP {t.pt}", f"a=rtpmap:{t.pt} H264/90000",
                      f"a=fmtp:{t.pt} packetization-mode=1;profile-level-id={plid};sprop-parameter-sets={sets}"]
        else:
            lines += [f"m=audio 0 RTP/AVP {t.pt}", f"a=rtpmap:{t.pt} mpeg4-generic/{i.rate}/{i.channels}",
                      f"a=fmtp:{t.pt} streamtype=5;profile-level-id=15;mode=AAC-hbr;config={i.asc.hex()};"
                      "sizelength=13;indexlength=3;indexdeltalength=3"]
        lines.append(f"a=control:trackID={t.index}")
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------- 서버

_conn_ids = itertools.count(1)


class RtspServer:
    def __init__(self, app, host: str | None = None, port: int | None = None):
        self.app = app
        cfg = app.cfg
        self.cfg = cfg
        self.nets = allow_nets(cfg.rtsp_allow)
        self.hub_ips = set(cfg.hub_allow)
        self.limiter = LoginLimiter(max_attempts=5, lock_s=900, global_max=30, global_window_s=900, max_lock_s=86400)
        self.nonce_key = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.conns: dict[str, int] = {}
        self.nconn = 0
        self.sessions: dict[str, "Conn"] = {}
        self.blocked = lambda: None   # 사생활 모드(SRV-09)를 넣을 때 이유 문자열을 돌려주게 한다
        self.basic_ok: dict[str, float] = {}   # Basic: 맞은 헤더 값의 해시 → 시각(매 요청 scrypt 를 피함)
        self.log_marks: dict[tuple, list] = {}   # (주소, 까닭) → [다음에 남길 수 있는 시각, 그동안 건너뛴 수]
        host = cfg.host if host is None else host
        fam = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.sock = socket.socket(fam, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, cfg.rtsp_port if port is None else port))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self._stop = False

    def start(self):
        if not self.cfg.rtsp_allow:
            # 암호가 클라우드를 거치므로(RISK-12) 집 안 허용 목록이 마지막 방어선이다(RT-01)
            log.warning("RTSP: [rtsp] allow 가 비어 있어 사설 대역 전부에서 받습니다. "
                        "실제로 붙는 곳(허브 등)을 확인한 뒤 그 주소로 좁히세요")
        threading.Thread(target=self._accept_loop, name="rtsp", daemon=True).start()
        log.info("RTSP 시작: 포트 %s, 인증 %s, 소리 %s", self.port, self.cfg.rtsp_auth,
                 "켬" if self.cfg.rtsp_audio else "끔")

    def stop(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.close_all("서버 멈춤")

    def close_all(self, reason: str):
        with self.lock:
            conns = list(self.sessions.values())
        for c in conns:
            c.close(reason)

    def log_slot(self, ip: str, why: str) -> int | None:
        """인증 진단 로그를 남겨도 되면 그동안 건너뛴 수(0 이상), 아니면 None(RTS-14).
        주소·까닭마다 LOG_EVERY_S 에 한 번. 처음 나온 까닭은 늘 남는다. 기억하는 수는 LOG_KEYS_MAX 까지."""
        now = time.monotonic()
        key = (ip, why)
        with self.lock:
            mark = self.log_marks.get(key)
            if mark is not None and mark[0] > now:
                mark[1] += 1
                return None
            skipped = mark[1] if mark else 0
            if mark is None and len(self.log_marks) >= LOG_KEYS_MAX:
                self.log_marks = {k: v for k, v in self.log_marks.items() if v[0] > now}
                if len(self.log_marks) >= LOG_KEYS_MAX:
                    self.log_marks.clear()   # 가득 차면 비운다(새 까닭이 늘 먼저 남게)
            self.log_marks[key] = [now + LOG_EVERY_S, 0]
            return skipped

    def who(self, ip: str) -> str:
        return "허브" if ip in self.hub_ips else "그 밖"

    def _accept_loop(self):
        while not self._stop:
            try:
                s, addr = self.sock.accept()
            except OSError:
                if self._stop:
                    return
                time.sleep(0.2)
                continue
            ip = norm_ip(addr[0])
            if not ip_allowed(ip, self.nets):
                if self.app.audit.once(("rtsp_not_allowed", ip), 600):
                    self.app.audit.write("rtsp_denied", ip, why="not_allowed")
                    log.warning("RTSP: 허용 목록 밖 주소의 연결을 끊음")
                _close(s)
                continue
            with self.lock:
                over = self.nconn >= MAX_CONNS or self.conns.get(ip, 0) >= MAX_CONNS_PER_IP
                if not over:
                    self.nconn += 1
                    self.conns[ip] = self.conns.get(ip, 0) + 1
            if over:
                if self.app.audit.once(("rtsp_conn_limit", ip), 600):
                    self.app.audit.write("conn_limit", ip, port="rtsp")
                _close(s)
                continue
            threading.Thread(target=self._serve, args=(s, ip), name="rtsp-conn", daemon=True).start()

    def _serve(self, s: socket.socket, ip: str):
        c = Conn(self, s, ip)
        try:
            c.run()
        finally:
            c.close(c.reason or "끝")
            with self.lock:
                self.nconn -= 1
                n = self.conns.get(ip, 0) - 1
                if n > 0:
                    self.conns[ip] = n
                else:
                    self.conns.pop(ip, None)

    # ---- 세션 상한
    def add_session(self, c: "Conn") -> bool:
        with self.lock:
            same = sum(1 for x in self.sessions.values() if x.cam_id == c.cam_id)
            if len(self.sessions) >= self.cfg.rtsp_max_sessions or same >= self.cfg.rtsp_max_per_cam:
                return False
            self.sessions[c.session] = c
            return True

    def drop_session(self, c: "Conn"):
        with self.lock:
            if c.session and self.sessions.get(c.session) is c:
                del self.sessions[c.session]

    # ---- 인증
    def nonce(self, ip: str) -> str:
        t = f"{int(time.time()):x}"
        mac = hmac.new(self.nonce_key, f"{t}:{ip}".encode(), hashlib.sha256).hexdigest()[:32]
        return f"{t}{mac}"

    def nonce_state(self, nonce: str, ip: str) -> str:
        """ok / stale / bad"""
        if not re.fullmatch(r"[0-9a-f]{8,12}[0-9a-f]{32}", nonce or ""):
            return "bad"
        t, mac = nonce[:-32], nonce[-32:]
        want = hmac.new(self.nonce_key, f"{t}:{ip}".encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(mac, want):
            return "bad"
        return "ok" if time.time() - int(t, 16) <= NONCE_TTL_S else "stale"

    def challenge(self, ip: str, stale: bool = False) -> str:
        if self.cfg.rtsp_auth == "basic":
            return f'Basic realm="{REALM}"'
        return f'Digest realm="{REALM}", nonce="{self.nonce(ip)}"' + (", stale=TRUE" if stale else "")

    def check(self, req: Request, ip: str) -> str:
        """ok / none(자격 없음) / stale / wrong(암호가 틀림, 잠금에 셈) / bad:<까닭>(형식이 안 맞음, 세지 않음).
        잠금에는 사용자 이름·realm·uri 가 맞고 응답값만 틀린 경우(암호 추측)만 센다. 그 밖은 클라이언트 동작
        (재시도·미리 보낸 헤더·이름 없는 첫 시도 등)일 수 있어 다시 묻기만 한다(0.3.20 실기 시험: 시청마다 "틀림" 3번)."""
        value = req.headers.get("authorization")
        if not value:
            return "none"
        parsed = parse_auth(value)
        if parsed is None:
            return "bad:parse"
        scheme, data = parsed
        user = self.cfg.rtsp_user
        if self.cfg.rtsp_auth == "basic":
            if scheme != "basic":
                return "none"
            key = hashlib.sha256(value.encode()).hexdigest()
            with self.lock:
                if self.basic_ok.get(key, 0) > time.monotonic():
                    return "ok"
            u, _, pw = data.partition(":")
            if u != user:
                return "bad:user"
            if self.cfg.rtsp_password_hash and verify_password(pw, self.cfg.rtsp_password_hash):
                with self.lock:
                    if len(self.basic_ok) > 64:
                        self.basic_ok.clear()
                    self.basic_ok[key] = time.monotonic() + 600
                return "ok"
            return "wrong"
        if scheme != "digest":
            return "none"
        d = data
        if d.get("username") != user:
            return "bad:user"
        if d.get("realm") != REALM:
            return "bad:realm"
        if not d.get("uri") or not d.get("response"):
            return "bad:fields"
        want_path = uri_path(req.uri)
        if len(d["uri"]) > MAX_URI or want_path is None or uri_path(d["uri"]) != want_path:
            return "bad:uri"   # 엿본 응답을 다른 경로·카메라 요청에 다시 쓰지 못하게(RTS-03). 받지 않되 암호 추측은 아니다
        st = self.nonce_state(d.get("nonce", ""), ip)
        if st != "ok":
            return "stale" if st == "stale" else "none"
        ha1 = self.cfg.rtsp_digest_ha1
        if not ha1:
            return "wrong"
        ha2 = _md5(f"{req.method}:{d['uri']}")
        qop = d.get("qop")
        if qop:
            if qop != "auth" or not d.get("nc") or not d.get("cnonce"):
                return "bad:qop"
            want = _md5(f"{ha1}:{d['nonce']}:{d['nc']}:{d['cnonce']}:{qop}:{ha2}")
        else:
            want = _md5(f"{ha1}:{d['nonce']}:{ha2}")
        return "ok" if hmac.compare_digest(want, d["response"].lower()) else "wrong"


def _close(s: socket.socket):
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        s.close()
    except OSError:
        pass


class Conn:
    def __init__(self, srv: RtspServer, sock: socket.socket, ip: str):
        self.srv, self.sock, self.ip = srv, sock, ip
        self.id = next(_conn_ids)
        self.reader = Reader(sock)
        self.wlock = threading.Lock()       # 응답과 RTP 가 섞이지 않게
        self.state_lock = threading.Lock()  # 닫기(쓰기 중에도 바로 닫을 수 있게 wlock 과 따로)
        self.authed = False
        self.fail_lock = threading.Lock()   # pending_fails 만 지킨다(잡은 채로 다른 잠금을 잡지 않음)
        self.pending_fails = 0   # 이 연결에서 아직 잠금에 넣지 않은 "틀림"(같은 연결에서 곧 맞히면 세지 않음)
        self.cam_id: str | None = None
        self.unit = None
        self.tracks: list[RtpTrack] = []
        self.session: str | None = None
        self.playing = False
        self.relay = None
        self.viewer = None
        self.closed = False
        self.reason: str | None = None
        self.started: float | None = None
        self.sent = 0

    # ---- 쓰기
    def send(self, data: bytes):
        with self.wlock:
            if self.closed:
                raise Closed("닫힘")
            try:
                self.sock.settimeout(IO_TIMEOUT_S)
                self.sock.sendall(data)
            except OSError as e:
                raise Closed(f"쓰기 실패: {e}") from e

    def reply(self, req: Request | None, status: int, headers: dict | None = None, body: str = ""):
        lines = [f"RTSP/1.0 {status} {REASONS.get(status, 'Error')}"]
        if req is not None and req.cseq:
            lines.append(f"CSeq: {req.cseq}")
        lines.append("Server: homecam")
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        raw = body.encode()
        if raw:
            lines.append(f"Content-Length: {len(raw)}")
        self.send(("\r\n".join(lines) + "\r\n\r\n").encode() + raw)

    def commit_fails(self):
        """미뤄 둔 실패를 잠금에 넣는다."""
        with self.fail_lock:   # 읽기 스레드와 보내기 스레드(close)가 함께 부를 수 있다(RTS-16). 다른 잠금은 잡지 않는다
            n, self.pending_fails = self.pending_fails, 0
        if n:
            for _ in range(n):
                self.srv.limiter.failed(self.ip)
            log.warning("RTSP: 암호가 틀림 %d번(%s)", n, self.srv.who(self.ip))

    def close(self, reason: str):
        self.commit_fails()
        with self.state_lock:
            if self.reason is None:
                self.reason = reason
            if self.closed:
                return
            self.closed = True
        _close(self.sock)   # 막힌 쓰기·읽기를 푼다
        if self.viewer is not None and self.relay is not None:
            self.relay.leave(self.viewer, f"RTSP: {self.reason}")
        self.srv.drop_session(self)
        if self.started is not None:
            secs = round(time.monotonic() - self.started)
            self.srv.app.audit.write("rtsp_end", self.ip, cam=self.cam_id, src=self.srv.who(self.ip),
                                     secs=secs, bytes=self.sent, reason=self.reason)
            log.info("RTSP 시청 끝(%s, %s): %s, %d초", self.cam_id, self.srv.who(self.ip), self.reason, secs)

    # ---- 읽기 고리
    def run(self):
        try:
            while not self.closed:
                if self.reader.peek() == 0x24:           # '$' interleaved(클라이언트 RTCP). 읽고 버린다
                    hdr = self.reader.read(4)
                    self.reader.read(struct.unpack(">H", hdr[2:4])[0])
                    if self.authed:
                        self.refresh()
                    continue
                try:
                    req = read_request(self.reader)
                except BadRequest as e:
                    log.info("RTSP: 잘못된 요청(%s)으로 끊음", e)
                    try:
                        self.reply(None, e.status, {"Connection": "close"})
                    except Closed:
                        pass
                    self.reason = "잘못된 요청"
                    return
                self.handle(req)
        except Closed as e:
            if self.reason is None:
                self.reason = "시간 초과" if str(e) == "시간 초과" else "연결 끊김"
        except Exception:   # noqa: BLE001 - 한 연결의 오류가 서버를 멈추지 않게
            log.exception("RTSP 처리 오류")
            self.reason = "처리 오류"

    def handle(self, req: Request):
        m = req.method
        if m == "OPTIONS":
            return self.reply(req, 200, {"Public": PUBLIC})
        if m not in ("DESCRIBE", "SETUP", "PLAY", "TEARDOWN", "GET_PARAMETER"):
            return self.reply(req, 501, {"Public": PUBLIC})
        ip = self.ip
        why = self.srv.limiter.blocked(ip)
        if why:
            if self.srv.app.audit.once(("rtsp_locked", ip, why), 60):
                self.srv.app.audit.write("rtsp_denied", ip, why="locked_" + why)
            self.reply(req, 403, {"Connection": "close"})
            self.reason = "잠김"
            raise Closed("잠김")
        st = self.srv.check(req, ip)
        if st != "ok":
            if st == "wrong":
                # 같은 연결에서 곧 맞히는 클라이언트 재시도는 잠금에 넣지 않는다. 연결당 PENDING_FAILS 번이 넘거나,
                # 맞히지 못하고 연결이 끝나면 모두 넣는다(추측은 결국 다 센다)
                with self.fail_lock:
                    self.pending_fails += 1
                    full = self.pending_fails >= PENDING_FAILS
                self.srv.app.audit.write("rtsp_denied", ip, why="wrong", src=self.srv.who(ip), method=req.method)
                skipped = self.srv.log_slot(ip, "wrong")
                if skipped is not None:
                    log.info("RTSP: 응답값이 맞지 않음(%s, %s, %s)%s", self.srv.who(ip), req.method, auth_shape(req),
                             f", 앞 {LOG_EVERY_S}초 동안 {skipped}번 더" if skipped else "")
                if full:
                    self.commit_fails()
            elif st.startswith("bad:"):
                # 세지 않는다. 원인을 알 수 있게 모양만 남긴다(값·암호는 남기지 않음)
                if self.srv.app.audit.once(("rtsp_bad_auth", ip, st), 600):
                    self.srv.app.audit.write("rtsp_denied", ip, why=st.replace(":", "_"), src=self.srv.who(ip),
                                             method=req.method)
                skipped = self.srv.log_slot(ip, st)
                if skipped is not None:
                    log.info("RTSP: 인증 형식이 맞지 않아 다시 물음(%s, %s, %s, %s)%s", st[4:], self.srv.who(ip),
                             req.method, auth_shape(req), f", 앞 {LOG_EVERY_S}초 동안 {skipped}번 더" if skipped else "")
            return self.reply(req, 401, {"WWW-Authenticate": self.srv.challenge(ip, st == "stale")})
        with self.fail_lock:
            dropped, self.pending_fails = self.pending_fails, 0
        if dropped:
            log.info("RTSP: 같은 연결의 앞선 실패 %d번은 클라이언트 재시도로 보고 세지 않음", dropped)
        if not self.authed:
            self.srv.limiter.succeeded(ip)
            self.authed = True
        self.refresh()
        if m == "GET_PARAMETER":
            return self.reply(req, 200, self._sess_hdr())
        if m == "TEARDOWN":
            self.reply(req, 200)
            self.reason = "TEARDOWN"
            raise Closed("TEARDOWN")
        path = urllib.parse.urlsplit(req.uri).path if "://" in req.uri else req.uri
        pm = CAM_PATH.fullmatch(path or "")
        if not pm:
            # 1단계 시험에서 앱이 다른 경로로 두 번 붙어 보았다. 무엇을 찾는지 알 수 있게 경로 앞부분만 남긴다(주소·암호는 없음)
            log.info("RTSP: 모르는 경로 요청(%s, %s): %r", self.srv.who(ip), m, (path or "")[:64])
            return self.reply(req, 404)
        cam, track = pm.group(1), pm.group(2)
        unit = self.srv.app.units.get(cam)
        if unit is None:
            log.info("RTSP: 설정에 없는 카메라 요청(%s)", self.srv.who(ip))
            return self.reply(req, 404)
        if self.cam_id is not None and cam != self.cam_id:
            return self.reply(req, 455)
        if m == "DESCRIBE":
            return self.describe(req, unit)
        if m == "SETUP":
            return self.setup(req, unit, track)
        return self.play(req)

    def refresh(self):
        """인증 뒤 읽기 마감 시각. 보는 중에는 끊지 않는다(유지 신호·RTCP 를 안 보내는 클라이언트가 있음.
        죽은 연결은 쓰기 시간 제한으로 끊긴다)."""
        self.reader.deadline = time.monotonic() + (86400 if self.playing else IDLE_S)

    def _sess_hdr(self) -> dict:
        return {"Session": f"{self.session};timeout={IDLE_S}"} if self.session else {}

    def describe(self, req: Request, unit):
        if self.playing:
            return self.reply(req, 455)
        why = self.srv.blocked()
        if why:
            return self.reply(req, 503)
        relay = unit.live["lq"]
        end = time.monotonic() + READY_WAIT_S
        init = None
        while time.monotonic() < end:
            relay.warm()
            init = relay.init
            if init is not None:
                break
            time.sleep(0.1)
        if init is None:
            log.info("RTSP(%s): 공기계 영상 없음(503)", unit.id)
            return self.reply(req, 503)
        try:
            infos = parse_init(init.data)
        except (Mp4Error, struct.error, IndexError):
            return self.reply(req, 503)
        video = [t for t in infos.values() if t.kind == "video"]
        audio = [t for t in infos.values() if t.kind == "audio"]
        if not video:
            return self.reply(req, 503)
        chosen = [video[0]]
        if self.srv.cfg.rtsp_audio and audio and unit.state.camera.info.get("record_audio") is not False:
            chosen.append(audio[0])   # 소리 무음(CAP-09)인 공기계는 소리 트랙을 넣지 않는다
        self.tracks = [RtpTrack(t, i) for i, t in enumerate(chosen)]
        self.cam_id, self.unit = unit.id, unit
        try:
            server_ip = norm_ip(self.sock.getsockname()[0])
        except OSError:
            server_ip = "0.0.0.0"
        host = safe_host(req.uri)
        base = f"rtsp://{host}/{unit.id}/" if host else f"/{unit.id}/"
        self.reply(req, 200, {"Content-Base": base, "Content-Type": "application/sdp"},
                   sdp_for(self.tracks, unit.id, server_ip))

    def setup(self, req: Request, unit, track: str | None):
        if not self.tracks or self.playing:
            return self.reply(req, 455)
        idx = int(track) if track is not None else (0 if len(self.tracks) == 1 else -1)
        if not 0 <= idx < len(self.tracks):
            return self.reply(req, 404)
        if self.session and req.headers.get("session", "").split(";")[0] != self.session:
            return self.reply(req, 454)
        spec = None
        for part in req.headers.get("transport", "").split(","):
            if part.strip().upper().startswith("RTP/AVP/TCP"):
                spec = part.strip()
                break
        if spec is None:
            return self.reply(req, 461)
        ch = None
        m = re.search(r"interleaved=(\d{1,3})-(\d{1,3})", spec)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > 254 or b != a + 1:
                return self.reply(req, 461)
            ch = a
        else:
            ch = idx * 2
        used = {t.channel for t in self.tracks if t.channel is not None and t.index != idx}
        if ch in used or ch + 1 in used:
            return self.reply(req, 461)
        if self.session is None:
            self.session = secrets.token_hex(8)
            if not self.srv.add_session(self):
                log.warning("RTSP: 동시 세션 상한(%s)", unit.id)
                self.session = None
                return self.reply(req, 453)
        t = self.tracks[idx]
        t.channel = ch
        self.reply(req, 200, {"Transport": f"RTP/AVP/TCP;unicast;interleaved={ch}-{ch + 1};ssrc={t.ssrc:08X}",
                              **self._sess_hdr()})

    def play(self, req: Request):
        if not self.session or req.headers.get("session", "").split(";")[0] != self.session:
            return self.reply(req, 454)
        ready = [t for t in self.tracks if t.channel is not None]
        if not ready:
            return self.reply(req, 455)
        if self.playing:
            return self.reply(req, 200, self._sess_hdr())
        if self.srv.blocked():
            return self.reply(req, 503)
        self.tracks = ready
        self.relay = self.unit.live["lq"]
        self.viewer = self.relay.join()
        host = safe_host(req.uri)
        info = ",".join(f"url=rtsp://{host}/{self.cam_id}/trackID={t.index};seq={t.seq};rtptime={t.ts0}"
                        for t in self.tracks) if host else None
        hdr = {**self._sess_hdr(), "Range": "npt=0.000-"}
        if info:
            hdr["RTP-Info"] = info
        self.reply(req, 200, hdr)
        self.playing = True
        self.refresh()
        self.started = time.monotonic()
        self.srv.app.audit.write("rtsp_start", self.ip, cam=self.cam_id, src=self.srv.who(self.ip),
                                 audio=len(self.tracks) > 1)
        log.info("RTSP 시청 시작(%s, %s)", self.cam_id, self.srv.who(self.ip))
        threading.Thread(target=self._pump, name=f"rtsp-send-{self.id}", daemon=True).start()

    # ---- 보내기
    def _pump(self):
        try:
            self._pump_inner()
        except Closed as e:
            if self.reason is None:
                self.reason = str(e) or "보내기 끝"
        except Exception:   # noqa: BLE001
            log.exception("RTSP 보내기 오류")
            self.reason = "보내기 오류"
        finally:
            self.close(self.reason or "보내기 끝")

    def _pump_inner(self):
        by_tid = {t.info.track_id: t for t in self.tracks}
        infos: dict[int, TrackInfo] = {t.info.track_id: t.info for t in self.tracks}
        buf = bytearray()
        pending = None
        base_sec = None
        wall0 = 0.0
        last_sr = 0.0
        while not self.closed:
            try:
                item = self.viewer.take(timeout=TAKE_TIMEOUT_S)
            except queue.Empty:
                raise Closed("15초 동안 영상 조각 없음")
            if item is None:
                raise Closed(self.viewer.reason or "공기계 연결 끊김")
            buf += item
            i = 0
            out = []
            while len(buf) - i >= 8:
                size, typ = struct.unpack_from(">I4s", buf, i)
                hdr = 8
                if size == 1:
                    if len(buf) - i < 16:
                        break
                    size = struct.unpack_from(">Q", buf, i + 8)[0]
                    hdr = 16
                if size < hdr or size > 64 * 1024 * 1024:
                    raise Closed("박스 크기 오류")
                if len(buf) - i < size:
                    break
                box = bytes(buf[i:i + size])
                i += size
                if typ == b"moov":
                    try:
                        new = parse_init(box)
                    except (Mp4Error, struct.error, IndexError):
                        raise Closed("init 해석 실패")
                    for tid, ti in new.items():   # 공기계가 다시 붙으면 SPS·PPS 가 바뀔 수 있다
                        if tid in infos and ti.kind == infos[tid].kind:
                            infos[tid].sps, infos[tid].pps = ti.sps or infos[tid].sps, ti.pps or infos[tid].pps
                            infos[tid].default_dur, infos[tid].default_size = ti.default_dur, ti.default_size
                elif typ == b"moof":
                    pending = box
                elif typ == b"mdat" and pending is not None:
                    frag = pending + box
                    pending = None
                    try:
                        samples = fragment_samples(frag, infos)
                    except (Mp4Error, struct.error, IndexError):
                        continue
                    for tid, pts, key, data in samples:
                        t = by_tid.get(tid)
                        if t is None:
                            continue
                        sec = pts / t.info.timescale
                        if base_sec is None:
                            base_sec, wall0 = sec, time.time()
                        t.last_rel = sec - base_sec
                        ts = (t.ts0 + round(t.last_rel * t.clock)) & 0xFFFFFFFF
                        if t.info.kind == "video":
                            nals = [n for n in split_nals(data, t.info.nal_len) if n[0] & 0x1F != 9]
                            if any(n[0] & 0x1F == 5 for n in nals) and not any(n[0] & 0x1F == 7 for n in nals):
                                nals = t.info.sps[:1] + t.info.pps[:1] + nals   # 중간에 붙는 플레이어 대비
                            if nals:
                                out += t.h264(nals, ts)
                        else:
                            out += t.aac(data, ts)
            del buf[:i]
            if len(buf) > 16 * 1024 * 1024:
                raise Closed("버퍼 넘침")
            now = time.monotonic()
            if now - last_sr >= SR_EVERY_S and any(t.packets for t in self.tracks):
                out += [t.sender_report(wall0) for t in self.tracks if t.packets]
                last_sr = now
            if out:
                data = b"".join(out)
                self.send(data)
                self.sent += len(data)
