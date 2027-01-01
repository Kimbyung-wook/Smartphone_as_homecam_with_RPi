"""실시간 영상 중계(IFC-01 → IFW-01).

공기계의 `GET /live?q=lq` (fMP4 스트림) 에 연결 하나만 열고, 여러 스마트폰 브라우저에 나눠 보낸다(VIEW-05).
- init 세그먼트(ftyp+moov)와 마지막 키프레임부터의 조각(moof+mdat)을 메모리에만 둔다. 디스크에 쓰지 않는다.
- 새 시청자는 init + 키프레임 조각부터 받아 바로 재생을 시작한다.
- 보는 사람이 없으면 10초 뒤 공기계 연결을 닫는다.
- 따라오지 못하는 시청자는 끊는다(브라우저가 다시 연결한다).
- 시청 연결 하나하나의 시작·끝(이유, 시간, 보낸 양)은 DEBUG 로그로 남긴다([log] live_debug = true, 원인 조사용).
"""

from __future__ import annotations

import http.client
import itertools
import logging
import queue
import struct
import threading
import time

from .camclient import CameraUnavailable

log = logging.getLogger(__name__)

IDLE_CLOSE_S = 10
# 시청자 대기열 한도. 조각 길이는 공기계가 정한다(0.1~0.5초)므로 개수가 아니라 바이트로 잡는다.
# 8MB = 고화질(약 4.7Mbps) 약 14초, 저화질 약 50초. 이보다 밀린 시청자는 어차피 실시간이 아니다
VIEWER_MAX_BYTES = 8 * 1024 * 1024
VIEWER_QUEUE = 2000         # 조각 수 상한(0.1초 조각이면 약 3분, 바이트 한도가 먼저 걸린다)
WRITE_MAX_BYTES = 1024 * 1024   # 밀린 조각을 한 번에 모아 쓰는 양(쓰기 횟수를 줄인다)
AV_SKEW_LOG_S = 0.3           # 영상·소리 받은 끝 시각 차이가 이만큼 바뀌면 INFO 로 남긴다
GOP_LIMIT = 300             # 키프레임이 안 오면 쌓아 두는 조각 수 한도(0.1초 조각이면 30초)
CONTAINER = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"moof", b"traf", b"mvex", b"edts", b"dinf"}


class Mp4Error(Exception):
    pass


def iter_boxes(buf: bytes, start: int = 0, end: int | None = None):
    end = len(buf) if end is None else end
    i = start
    while i + 8 <= end:
        size, typ = struct.unpack_from(">I4s", buf, i)
        hdr = 8
        if size == 1:
            if i + 16 > end:
                raise Mp4Error("잘린 박스")
            size = struct.unpack_from(">Q", buf, i + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            raise Mp4Error("박스 크기 오류")
        yield typ, i + hdr, i + size
        i += size


def find(buf: bytes, path: list[bytes], start=0, end=None):
    """경로를 따라 모든 박스(본문 시작, 끝)를 찾는다."""
    if not path:
        yield start, end if end is not None else len(buf)
        return
    for typ, s, e in iter_boxes(buf, start, end):
        if typ == path[0]:
            yield from find(buf, path[1:], s, e)


class InitInfo:
    def __init__(self, data: bytes):
        self.data = data
        self.video_tracks: set[int] = set()
        self.tracks: dict[int, dict] = {}   # 트랙 ID → 종류(video/audio), timescale, 편집 목록, 기본 샘플 길이
        codecs = []
        for s, e in find(data, [b"moov", b"trak"]):
            track_id = None
            for ts, te in find(data, [b"tkhd"], s, e):
                ver = data[ts]
                track_id = struct.unpack_from(">I", data, ts + (20 if ver == 1 else 12))[0]
            handler = None
            for hs, he in find(data, [b"mdia", b"hdlr"], s, e):
                handler = data[hs + 8:hs + 12]
            for ss, se in find(data, [b"mdia", b"minf", b"stbl", b"stsd"], s, e):
                for typ, es, ee in iter_boxes(data, ss + 8, se):
                    if typ in (b"avc1", b"avc3"):
                        for t2, cs, ce in iter_boxes(data, es + 78, ee):
                            if t2 == b"avcC":
                                codecs.append("%s.%02X%02X%02X" % (typ.decode(), data[cs + 1], data[cs + 2], data[cs + 3]))
                    elif typ == b"mp4a":
                        codecs.append("mp4a.40.2")
            if handler == b"vide" and track_id is not None:
                self.video_tracks.add(track_id)
            # 소리·영상 맞춤 확인용: 트랙 종류, 시간 단위, 편집 목록(elst: 재생 시작을 미는 값)
            timescale = None
            for ms, me in find(data, [b"mdia", b"mdhd"], s, e):
                ver = data[ms]
                timescale = struct.unpack_from(">I", data, ms + (20 if ver == 1 else 12))[0]
            edit = None
            for es, ee in find(data, [b"edts", b"elst"], s, e):
                ver = data[es]
                count = struct.unpack_from(">I", data, es + 4)[0]
                if count:
                    if ver == 1:
                        dur, mtime = struct.unpack_from(">Qq", data, es + 8)
                    else:
                        dur, mtime = struct.unpack_from(">Ii", data, es + 8)
                    edit = (count, mtime)
            if track_id is not None and handler in (b"vide", b"soun") and timescale:
                self.tracks[track_id] = {"kind": "video" if handler == b"vide" else "audio",
                                         "timescale": timescale, "edit": edit, "default_dur": 0}
        for s, e in find(data, [b"moov", b"mvex", b"trex"]):
            tid, dur = struct.unpack_from(">I4xI", data, s + 4)
            if tid in self.tracks:
                self.tracks[tid]["default_dur"] = dur
        if not codecs:
            raise Mp4Error("코덱 정보 없음")
        self.mime = 'video/mp4; codecs="%s"' % ",".join(codecs)


_FX = 1 << 16
_IDENTITY = (_FX, 0, 0, 0, _FX, 0, 0, 0, 1 << 30)
# 표시 회전(시계 방향) → 행렬 (a, b, c, d): 점 (p, q) 는 (a·p + c·q, b·p + d·q) 로 간다(ISO 14496-12 tkhd matrix)
_ROT = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}


def orient_init(data: bytes, rot: int, flip_h: bool, flip_v: bool) -> bytes | None:
    """init 세그먼트의 영상 트랙 행렬(tkhd)에 표시 회전·반전을 넣은 복사본(시청 연결 하나용, 원본은 그대로).

    웹의 "진짜 전체 화면"(기기마다 켜고 끔, 기본 켬)이 쓴다. 브라우저(Chrome MSE 확인)가 행렬대로 돌려 그리므로 CSS 회전 없이 세로 영상이 되어
    전체 화면·PiP 도 똑바로 나온다. 반전은 CSS(scale(fx, fy) rotate(rot))와 같은 뜻: 돌린 뒤 보이는 화면의 좌우·상하.
    상하 반전은 180° 더 돌리고 좌우 반전한 것과 같아 그렇게 바꿔 넣는다(브라우저는 회전 + 좌우 반전만 안다).
    영상 트랙 행렬이 이미 단위행렬이 아니면(공기계가 회전을 넣음) 겹쳐 돌지 않게 None(고치지 않음)"""
    if rot not in _ROT:
        return None
    if flip_v:
        rot, flip_h = (rot + 180) % 360, not flip_h
    a, b, c, d = _ROT[rot]
    if flip_h:
        a, c = -a, -c
    out = bytearray(data)
    done = False
    for s, e in find(data, [b"moov", b"trak"]):
        if not any(data[hs + 8:hs + 12] == b"vide" for hs, _ in find(data, [b"mdia", b"hdlr"], s, e)):
            continue
        for ts, te in find(data, [b"tkhd"], s, e):
            o = ts + (52 if data[ts] == 1 else 40)
            if o + 44 > te or struct.unpack_from(">9i", data, o) != _IDENTITY:
                return None
            w, h = (x / _FX for x in struct.unpack_from(">II", data, o + 36))
            xs = [a * p + c * q for p, q in ((0, 0), (w, 0), (0, h), (w, h))]
            ys = [b * p + d * q for p, q in ((0, 0), (w, 0), (0, h), (w, h))]
            struct.pack_into(">9i", out, o, a * _FX, b * _FX, 0, c * _FX, d * _FX, 0,
                             round(-min(xs) * _FX), round(-min(ys) * _FX), 1 << 30)
            done = True
    return bytes(out) if done else None


def track_size(data: bytes) -> tuple[int, int] | None:
    """init 세그먼트 영상 트랙의 tkhd 너비·높이(돌리기 전, 정수 px). 없거나 0이면 None.
    웹이 브라우저가 행렬 회전을 따랐는지(videoWidth·videoHeight 가 바뀌었는지) 맞춰 보는 데 쓴다"""
    for s, e in find(data, [b"moov", b"trak"]):
        if not any(data[hs + 8:hs + 12] == b"vide" for hs, _ in find(data, [b"mdia", b"hdlr"], s, e)):
            continue
        for ts, te in find(data, [b"tkhd"], s, e):
            o = ts + (52 if data[ts] == 1 else 40) + 36
            if o + 8 > te:
                return None
            w, h = (x >> 16 for x in struct.unpack_from(">II", data, o))
            return (w, h) if w and h else None
    return None


def is_init(item: bytes) -> bool:
    """중계가 시청자에게 넣는 조각 하나가 init 세그먼트(ftyp/moov 로 시작)인지"""
    return item[4:8] in (b"ftyp", b"moov")


def fragment_is_key(buf: bytes, video_tracks: set[int]) -> bool:
    """moof 안의 영상 트랙 첫 샘플이 키프레임이면 True."""
    for s, e in find(buf, [b"moof", b"traf"]):
        track_id, default_flags = None, None
        for ts, te in find(buf, [b"tfhd"], s, e):
            flags = int.from_bytes(buf[ts + 1:ts + 4], "big")
            track_id = struct.unpack_from(">I", buf, ts + 4)[0]
            o = ts + 8
            if flags & 0x1:
                o += 8
            if flags & 0x2:
                o += 4
            if flags & 0x8:
                o += 4
            if flags & 0x10:
                o += 4
            if flags & 0x20:
                default_flags = struct.unpack_from(">I", buf, o)[0]
        if video_tracks and track_id not in video_tracks:
            continue
        for rs, re in find(buf, [b"trun"], s, e):
            flags = int.from_bytes(buf[rs + 1:rs + 4], "big")
            count = struct.unpack_from(">I", buf, rs + 4)[0]
            o = rs + 8
            if flags & 0x1:
                o += 4
            if flags & 0x4:
                first = struct.unpack_from(">I", buf, o)[0]
            elif flags & 0x400 and count:
                skip = (4 if flags & 0x100 else 0) + (4 if flags & 0x200 else 0)
                first = struct.unpack_from(">I", buf, o + skip)[0]
            elif default_flags is not None:
                first = default_flags
            else:
                return False
            return not (first & 0x10000)
    return False


def fragment_times(buf: bytes, tracks: dict[int, dict]) -> dict[str, tuple[float, float]]:
    """조각 안 트랙별 (시작, 끝) 디코드 시각(초). tfdt + 샘플 길이 합. 영상·소리가 어긋났는지 보는 데 쓴다."""
    out: dict[str, tuple[float, float]] = {}
    for s, e in find(buf, [b"moof", b"traf"]):
        tid, default_dur, base = None, None, None
        for ts, te in find(buf, [b"tfhd"], s, e):
            flags = int.from_bytes(buf[ts + 1:ts + 4], "big")
            tid = struct.unpack_from(">I", buf, ts + 4)[0]
            o = ts + 8
            if flags & 0x1:
                o += 8
            if flags & 0x2:
                o += 4
            if flags & 0x8:
                default_dur = struct.unpack_from(">I", buf, o)[0]
        info = tracks.get(tid)
        if not info:
            continue
        for ds, de in find(buf, [b"tfdt"], s, e):
            base = struct.unpack_from(">Q" if buf[ds] == 1 else ">I", buf, ds + 4)[0]
        if base is None:
            continue
        if default_dur is None:
            default_dur = info["default_dur"]
        total = 0
        for rs, re in find(buf, [b"trun"], s, e):
            flags = int.from_bytes(buf[rs + 1:rs + 4], "big")
            count = struct.unpack_from(">I", buf, rs + 4)[0]
            o = rs + 8 + (4 if flags & 0x1 else 0) + (4 if flags & 0x4 else 0)
            per = sum(4 for f in (0x100, 0x200, 0x400, 0x800) if flags & f)
            if flags & 0x100:
                for i in range(count):
                    total += struct.unpack_from(">I", buf, o + i * per)[0]
            else:
                total += count * default_dur
        ts_ = info["timescale"]
        start = base / ts_
        prev = out.get(info["kind"])
        end = start + total / ts_
        out[info["kind"]] = (min(start, prev[0]), max(end, prev[1])) if prev else (start, end)
    return out


_viewer_ids = itertools.count(1)


class Viewer:
    def __init__(self):
        self.id = next(_viewer_ids)
        self.t0 = time.monotonic()
        self.sent = 0                  # 브라우저로 보낸 바이트(디버그 로그용)
        self.reason: str | None = None  # 끝난 이유(처음 정한 것만 남김)
        self.q: queue.Queue = queue.Queue(VIEWER_QUEUE)
        self.qbytes = 0                # 대기열에 있는 바이트
        self.qlock = threading.Lock()
        self.mime: str | None = None
        self.closed = False
        self.started = False   # 키프레임 조각을 받았는지(그 전 조각은 보내지 않음)
        self.ready = threading.Event()

    def push(self, item) -> bool:
        if self.closed:
            return False
        with self.qlock:
            over = self.qbytes + len(item) > VIEWER_MAX_BYTES
            if not over:
                self.qbytes += len(item)
        if over:
            self.close("따라오지 못함(대기열 넘침)")
            return False
        try:
            self.q.put_nowait(item)
            return True
        except queue.Full:
            self.close("따라오지 못함(대기열 넘침)")
            return False

    def take(self, timeout: float) -> bytes | None:
        """보낼 데이터. 밀린 조각은 WRITE_MAX_BYTES 까지 모아 한 번에 준다.
        끝났으면 None. timeout 동안 아무것도 없으면 queue.Empty."""
        item = self.q.get(timeout=timeout)
        if item is None:
            return None
        parts = [item]
        size = len(item)
        while size < WRITE_MAX_BYTES:
            try:
                nxt = self.q.get_nowait()
            except queue.Empty:
                break
            if nxt is None:
                self.q.put_nowait(None)   # 끝 표시는 다음 take 에서 돌려준다
                break
            parts.append(nxt)
            size += len(nxt)
        with self.qlock:
            self.qbytes -= size
        return parts[0] if len(parts) == 1 else b"".join(parts)

    def close(self, reason: str | None = None):
        if self.reason is None and reason:
            self.reason = reason
        if self.closed:
            return
        self.closed = True
        self.ready.set()
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass


class LiveRelay:
    """화질 하나(lq 또는 hq)의 중계."""

    def __init__(self, cam, quality: str, name: str = ""):
        self.cam = cam
        self.quality = quality
        self.tag = f"{quality}/{name}" if name else quality   # 로그 표시(둘째 공기계부터 id 를 붙임)
        self.lock = threading.Lock()
        self.viewers: set[Viewer] = set()
        self.init: InitInfo | None = None
        self.gop: list[bytes] = []
        self.thread: threading.Thread | None = None
        self.last_viewer = time.monotonic()
        self.connected = False
        self.av: dict = {}   # 영상·소리 트랙 시각(싱크 확인, 공기계 연결마다 새로)

    def join(self) -> Viewer:
        v = Viewer()
        with self.lock:
            self.viewers.add(v)
            self.last_viewer = time.monotonic()
            log.debug("실시간(%s) 시청 #%d 시작, 시청자 %d", self.tag, v.id, len(self.viewers))
            if self.init:
                v.mime = self.init.mime
                v.push(self.init.data)
                for f in self.gop:
                    v.push(f)
                v.started = bool(self.gop)
                v.ready.set()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, name=f"live-{self.tag}", daemon=True)
                self.thread.start()
        return v

    def warm(self):
        """곧 시청자가 붙을 때(로그인한 웹 화면을 열 때) 공기계에 미리 붙는다.
        공기계는 다음 키프레임부터 보내므로(약 1초) 페이지를 불러오는 동안 그 시간을 겹쳐 쓴다.
        시청자가 오지 않으면 IDLE_CLOSE_S 뒤 멈춘다."""
        with self.lock:
            self.last_viewer = time.monotonic()
            if self.thread is None or not self.thread.is_alive():
                log.debug("실시간(%s) 미리 연결", self.tag)
                self.thread = threading.Thread(target=self._run, name=f"live-{self.tag}", daemon=True)
                self.thread.start()

    def leave(self, v: Viewer, reason: str = "브라우저가 끊음"):
        v.close(reason)
        with self.lock:
            self.viewers.discard(v)
            self.last_viewer = time.monotonic()
            left = len(self.viewers)
        dur = max(time.monotonic() - v.t0, 0.001)
        log.debug("실시간(%s) 시청 #%d 끝: %s, %.1f초, %.2fMbps, 남은 시청자 %d",
                  self.tag, v.id, v.reason, dur, v.sent * 8 / dur / 1e6, left)

    def viewer_count(self) -> int:
        with self.lock:
            return len(self.viewers)

    def _idle(self) -> bool:
        with self.lock:
            return not self.viewers and time.monotonic() - self.last_viewer > IDLE_CLOSE_S

    def _run(self):
        delay = 1.0
        while True:
            if self._idle():
                with self.lock:
                    # 멈추기로 정한 사이에 새 시청자가 붙었으면 계속한다.
                    # 그렇지 않으면 thread 를 비워 다음 join 이 새 스레드를 띄우게 한다
                    # (전에는 끝나 가는 스레드를 살아 있다고 보고 새 시청자가 8초 기다린 뒤 503 을 받았다)
                    if not self.viewers:
                        self.thread = None
                        break
            started = time.monotonic()
            try:
                self._stream()
            except (CameraUnavailable, OSError, Mp4Error, http.client.HTTPException) as e:
                # HTTPException: 공기계가 응답 중간에 끊음(앱 업데이트·재시작 때의 IncompleteRead 등). 예상된 경우라 한 줄만
                log.info("실시간 영상(%s) 연결 끊김: %s", self.tag, e)
            self.connected = False
            self._reset_viewers()
            if self._idle():
                continue
            if time.monotonic() - started > 30:
                delay = 1.0
            time.sleep(delay)
            delay = min(delay * 2, 10.0)
        log.info("실시간 영상(%s) 중계 멈춤(시청자 없음)", self.tag)

    def _reset_viewers(self):
        """공기계 쪽이 끊기면 init 이 바뀔 수 있으므로 시청자를 모두 끊는다(브라우저가 다시 붙음)."""
        with self.lock:
            for v in self.viewers:
                v.close("공기계 연결 끊김")
            if self.viewers:
                # 방금 끊은 시청자들이 다시 붙을 시간을 준다(바로 "시청자 없음"으로 멈추지 않게).
                # 시청자가 없었으면 건드리지 않는다(그러면 중계가 멈추지 않고 공기계에 계속 다시 붙는다)
                self.last_viewer = time.monotonic()
            self.viewers.clear()
            self.init = None
            self.gop = []

    def _stream(self):
        resp = self.cam.request("GET", "/live", {"q": self.quality}, timeout=10)
        conn = resp._homecam_conn
        try:
            if resp.status != 200:
                raise CameraUnavailable(f"상태 {resp.status}")
            self.connected = True
            log.info("실시간 영상(%s) 연결", self.tag)
            pending = b""
            init_parts: list[bytes] = []
            while True:
                if self._idle():
                    return
                hdr = _read_exact(resp, 8)
                size, typ = struct.unpack(">I4s", hdr)
                if size == 1:
                    ext = _read_exact(resp, 8)
                    size = struct.unpack(">Q", ext)[0]
                    hdr += ext
                if size < len(hdr) or size > 64 * 1024 * 1024:
                    raise Mp4Error("박스 크기 오류")
                box = hdr + _read_exact(resp, size - len(hdr))
                if self.init is None:
                    if typ == b"moof":
                        raise Mp4Error("init 세그먼트 없이 조각이 왔습니다")
                    init_parts.append(box)
                    if typ == b"moov":
                        info = InitInfo(b"".join(init_parts))
                        self._set_init(info)
                    continue
                if typ == b"moof":
                    pending = box
                elif typ == b"mdat" and pending:
                    self._fragment(pending + box)
                    pending = b""
                elif typ in (b"styp", b"sidx", b"prft"):
                    continue
        finally:
            conn.close()

    def _set_init(self, info: InitInfo):
        self.av = {}
        with self.lock:
            self.init = info
            self.gop = []
            for v in self.viewers:
                v.mime = info.mime
                v.push(info.data)
                v.ready.set()

    def _track_times(self, frag: bytes):
        """영상·소리 트랙 시각을 따라간다(싱크 확인). 처음 둘 다 보이면 시작 시각 차이를, 그 뒤로는 차이가 크게 바뀔 때만 INFO 로 남긴다."""
        if not self.init or not self.init.tracks:
            return
        try:
            times = fragment_times(frag, self.init.tracks)
        except (Mp4Error, struct.error, IndexError):
            return
        av = self.av
        for kind, (start, end) in times.items():
            av.setdefault(kind + "_first", start)
            av[kind + "_end"] = end
        if "video_end" not in av or "audio_end" not in av:
            return
        skew = av["video_end"] - av["audio_end"]   # +: 영상이 소리보다 앞선 시각까지 와 있음
        av["skew"] = round(skew, 3)
        if "logged_start" not in av:
            av["logged_start"] = True
            edits = {i["kind"]: i["edit"] for i in self.init.tracks.values() if i["edit"]}
            log.info("실시간 영상(%s) 트랙 시각: 영상 시작 %.3f초, 소리 시작 %.3f초(차이 %+.3f초), 편집 목록 %s",
                     self.tag, av["video_first"], av["audio_first"],
                     av["video_first"] - av["audio_first"], edits or "없음")
            av["logged_skew"] = skew
        elif abs(skew - av["logged_skew"]) > AV_SKEW_LOG_S:
            log.info("실시간 영상(%s) 영상·소리 받은 끝 시각 차이 %+.3f초(전 %+.3f초)",
                     self.tag, skew, av["logged_skew"])
            av["logged_skew"] = skew

    def av_info(self) -> dict:
        """진단용: 이번 공기계 연결의 트랙 시작 시각, 받은 끝 시각 차이(초)."""
        av = dict(self.av)
        out = {k: round(v, 3) for k, v in av.items() if k.endswith(("_first", "_end"))}
        if "skew" in av:
            out["skew"] = av["skew"]
        if self.init:
            out["edits"] = {i["kind"]: i["edit"] for i in self.init.tracks.values() if i["edit"]}
        return out

    def _fragment(self, frag: bytes):
        self._track_times(frag)
        key = fragment_is_key(frag, self.init.video_tracks if self.init else set())
        with self.lock:
            if key:
                self.gop = [frag]
            elif self.gop:
                self.gop.append(frag)
                if len(self.gop) > GOP_LIMIT:
                    self.gop = []
            dead = []
            for v in self.viewers:
                if not v.started:
                    if not key:
                        continue
                    v.started = True
                if not v.push(frag):
                    dead.append(v)
            for v in dead:
                self.viewers.discard(v)
            if dead:
                self.last_viewer = time.monotonic()
        for v in dead:
            log.info("실시간 영상(%s) 따라오지 못하는 시청자를 끊음(시청 #%d)", self.tag, v.id)


def _read_exact(resp, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        chunk = resp.read(n - len(out))
        if not chunk:
            raise CameraUnavailable("스트림이 끝났습니다")
        out += chunk
    return bytes(out)
