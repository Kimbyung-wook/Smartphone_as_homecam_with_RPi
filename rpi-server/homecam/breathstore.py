"""호흡 추정 값 보관(관리자 그래프, 사용자 결정 2027-01-02). 관리자 화면에만 보인다.

- 공기계가 1초마다 보내는 MEASURING 호흡수를 그대로 한 점씩(시각·값·보낸 자릿수·시험 설정). 1초 안에 두 번 오면 마지막 것
  하나, 빠진 초는 채우지 않는다. 측정 조건을 바꾼 때(영역·줌·렌즈·시험 설정·앱 다시 시작)는 경계 점만 남긴다
- 오늘은 RAM(압축된 array: 시각 4바이트 + 값 2바이트 + 표시 1바이트 = 7바이트, 하루 최대 약 0.6MB. 쌓이는 만큼 늘어남)
- 지난 6일은 SD 의 날짜별 파일 하나씩: <state_dir>/breath/<공기계>/<YYYY-MM-DD>.bin (폴더 0700, 파일 0600).
  파일은 배열을 통째로(머리 + 시각·값·표시·경계 배열 + CRC32). 읽고 쓰는 데 점마다 파이썬을 돌지 않는다. CRC 가 틀리면 그 파일은 건너뜀
- 파일 쓰기·지우기는 App 의 breath-store 스레드(30초마다 roll)와 종료 저장에서만. 값 받기(이벤트 스레드)와 조회는 쓰지 않는다
  · 날짜가 바뀌면 끝난 날을 파일로 쓰고(임시 파일 → 이름 바꾸기), 쓰기가 확인되면 RAM 에서 그날 것을 비운다
  · 같은 날짜 파일이 이미 있으면(시계가 뒤로 감, 다시 켬) 덮어쓰지 않고 합친다(같은 초는 RAM 값)
  · 쓰기에 실패하면 RAM 에 둔 채 1분 뒤 다시(일반 로그에 한 번, 값은 넣지 않음). RAM 도 7일 범위 안만 둔다
  · 범위(오늘과 그 앞 6일) 밖 날짜 파일은 날짜로 판단해 지운다(꺼져 있던 날이 있어도). 켤 때와 1분마다 확인
- 정상 종료(다시 켜기·업데이트·SIGTERM) 때 오늘 것을 파일로 쓰고, 켤 때 오늘 파일을 읽어 RAM 에서 이어 간다.
  전원이 갑자기 끊기면 오늘 것은 잃는다
- 디스크 밖으로는 관리자 경로(/api/breath/series)로만 나간다. 일반 로그·감사·허브·손님·/api/state 에는 값을 넣지 않는다
- 시각은 RPi 벽시계(초). 시계가 뒤로 가도 날짜별 배열을 시각 순으로 끼워 넣어 순서가 깨지지 않는다
- 시계를 믿을 수 있을 때(trusted: RPi 는 NTP 맞춤 표시. 알 수 없으면 믿음)만 날짜로 지운다. RPi 는 시계 칩이 없어
  켠 직후 시각이 틀릴 수 있어, 한 번 튄 시각 때문에 멀쩡한 기록을 지우지 않게 한다. 믿을 수 있으면 7일 밖(지난 날)과
  오늘보다 뒤 날짜(틀린 미래 시각으로 만든 것)를 지운다. 믿을 수 없는 동안에도 RAM 날짜 수는 KEEP_DAYS+1 개까지
- 관리자 지우기는 세대 번호(gen)를 올린다. 지우기 전에 골라 둔 날은 쓰지 않는다(지운 기록이 되살아나지 않게)
"""
from __future__ import annotations

import logging
import os
import re
import struct
import sys
import threading
import time
import zlib
from array import array
from bisect import bisect_left, bisect_right
from pathlib import Path

log = logging.getLogger("homecam.breathstore")

KEEP_DAYS = 7                     # 오늘 + 앞 6일
DAY_CAP = 100_000                 # 하루 점 수 상한(86400 + 시계가 뒤로 간 여유)
MARK_CAP = 2_000                  # 하루 경계 수 상한
HEAD = struct.Struct("<II")       # 파일 머리(MAGIC 뒤): 점 수, 경계 수. 그 뒤 시각(I)·값(H)·표시(B)·경계(I) 배열, 끝에 CRC32
MAGIC = b"HCBR2\n"
F_DP2 = 1                         # 표시: 둘째 자리까지 보낸 값(없으면 첫째 자리)
F_TUNED = 2                       # 표시: 시험 설정으로 잰 값
F_MARK = 4                        # 표시: 경계(값 없음)
DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.bin$")
CAM_SAFE = re.compile(r"[^A-Za-z0-9_-]")
ROLL_S = 60                       # 날짜 바뀜·오래된 파일 확인 간격
# 기간(초) → 묶음(초). 1은 묶지 않음(1초 값 그대로)
SPANS = {600: 1, 7200: 1, 43200: 60, 86400: 120, 7 * 86400: 900}
CACHE_STEP = 900                  # 지난 날 묶음을 미리 만들어 두는 것은 7일 기간 것만(하루 96개, 작음). 나머지는 그때그때
_DP2 = bytes((1 if i & F_DP2 else 0) for i in range(256))
_TUNED = bytes((1 if i & F_TUNED else 0) for i in range(256))


def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _day_start(day: str) -> int:
    return int(time.mktime(time.strptime(day, "%Y-%m-%d")))


class DayBuf:
    """하루 치 점(시각 순). 값과 경계를 따로 둔다."""
    __slots__ = ("t", "v", "f", "m")

    def __init__(self):
        self.t, self.v, self.f = array("I"), array("H"), array("B")
        self.m = array("I")   # 경계 시각

    def __len__(self):
        return len(self.t)

    def add(self, t: int, v: int, f: int):
        t_, n = self.t, len(self.t)
        if n and t == t_[-1]:               # 같은 초: 마지막 것
            self.v[-1], self.f[-1] = v, f
        elif not n or t > t_[-1]:
            if n >= DAY_CAP:
                return
            t_.append(t); self.v.append(v); self.f.append(f)
        else:                                # 시계가 뒤로 감: 시각 순 자리에 끼우거나 바꾼다
            i = bisect_left(t_, t)
            if i < n and t_[i] == t:
                self.v[i], self.f[i] = v, f
            elif n < DAY_CAP:
                t_.insert(i, t); self.v.insert(i, v); self.f.insert(i, f)

    def mark(self, t: int):
        i = bisect_left(self.m, t)
        if (i < len(self.m) and self.m[i] == t) or len(self.m) >= MARK_CAP:
            return
        self.m.insert(i, t)

    def copy(self) -> "DayBuf":
        d = DayBuf()
        d.t, d.v, d.f, d.m = array("I", self.t), array("H", self.v), array("B", self.f), array("I", self.m)
        return d

    def merge_from(self, other: "DayBuf"):
        """other(파일에서 읽은 것)를 합친다. 같은 초는 self(RAM) 값을 둔다. 겹치지 않으면 배열째 붙인다"""
        if len(other.t):
            if not len(self.t) or other.t[0] > self.t[-1]:
                self.t.extend(other.t); self.v.extend(other.v); self.f.extend(other.f)
            elif other.t[-1] < self.t[0]:
                self.t, self.v, self.f = other.t + self.t, other.v + self.v, other.f + self.f
            else:   # 겹침(다시 켬·시계가 뒤로 감): 없는 초만 끼운다
                mine = set(self.t)
                for i in range(len(other.t)):
                    if other.t[i] not in mine:
                        self.add(other.t[i], other.v[i], other.f[i])
            if len(self.t) > DAY_CAP:
                del self.t[DAY_CAP:], self.v[DAY_CAP:], self.f[DAY_CAP:]
        for t in other.m:
            self.mark(t)

    def nbytes(self) -> int:
        return sum(a.buffer_info()[1] * a.itemsize for a in (self.t, self.v, self.f, self.m))


def _arr(code: str, b) -> array:
    a = array(code)
    a.frombytes(b)
    if sys.byteorder != "little":
        a.byteswap()
    return a


def read_day(p: Path) -> DayBuf | None:
    """날짜 파일을 읽는다. 머리·길이·CRC 가 틀리거나 시각 순이 아니면(깨짐) None: 그 파일은 건너뛴다"""
    try:
        raw = p.read_bytes()
    except OSError:
        return None
    m0 = len(MAGIC)
    if not raw.startswith(MAGIC) or len(raw) < m0 + HEAD.size + 4:
        return None
    n, k = HEAD.unpack_from(raw, m0)
    if n > DAY_CAP or k > MARK_CAP or len(raw) != m0 + HEAD.size + 7 * n + 4 * k + 4:
        return None
    if zlib.crc32(memoryview(raw)[:-4]) != int.from_bytes(raw[-4:], "little"):
        return None
    o = m0 + HEAD.size
    d = DayBuf()
    d.t = _arr("I", raw[o:o + 4 * n]); o += 4 * n
    d.v = _arr("H", raw[o:o + 2 * n]); o += 2 * n
    d.f = _arr("B", raw[o:o + n]); o += n
    d.m = _arr("I", raw[o:o + 4 * k])
    if any(d.t[i] >= d.t[i + 1] for i in range(0, n - 1, max(1, n // 64))):
        return None   # 시각 순 표본 검사(CRC 를 지났으면 사실상 일어나지 않음)
    return d


def _encode(d: DayBuf) -> bytes:
    parts = [MAGIC, HEAD.pack(len(d.t), len(d.m))]
    for a in (d.t, d.v, d.f, d.m):
        if sys.byteorder != "little":
            a = array(a.typecode, a); a.byteswap()
        parts.append(a.tobytes())
    body = b"".join(parts)
    return body + zlib.crc32(body).to_bytes(4, "little")


def _agg(t: array, v: array, f: array, lo: int, hi: int, step: int, out: list):
    """[lo, hi) 시각의 점을 step 초 묶음으로: [시작 ms, 가운데값, 최소, 최대, 개수, 자릿수, 시험 설정]. 빈 묶음은 뺀다"""
    i = bisect_left(t, lo)
    end = bisect_left(t, hi)
    while i < end:
        k = t[i] // step * step
        j = bisect_left(t, k + step, i, end)
        vs = sorted(v[i:j])
        n = len(vs)
        med = vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2
        fs = f[i:j].tobytes()
        dp = 2 if 0 not in fs.translate(_DP2) else 1
        tuned = 1 if 1 in fs.translate(_TUNED) else 0
        out.append([k * 1000, round(med / 100, dp), round(vs[0] / 100, dp), round(vs[-1] / 100, dp), n, dp, tuned])
        i = j


class BreathStore:
    """공기계 한 대의 호흡 값 보관. directory 가 없으면(이 PC 시험) 7일을 모두 RAM 에 둔다"""

    def __init__(self, directory: Path | None = None, clock=time.time, label: str = ""):
        self.dir = directory
        self.clock = clock
        self.label = label
        self.lock = threading.Lock()
        self.io_lock = threading.Lock()   # 파일 쓰기·지우기는 한 번에 하나(요청 처리와 1분 확인이 겹치지 않게)
        self.days: dict[str, DayBuf] = {}
        self.cache: dict[tuple, tuple] = {}   # (날짜, 묶음) → (파일 크기·시각, 묶은 점). 지난 날 파일만
        self.write_ok = True
        self._next_roll = 0.0
        self.gen = 0                 # 관리자 지우기 세대. 바뀌면 그 전에 골라 둔 날은 쓰지 않는다
        self.trusted = lambda: True  # 시계를 믿을 수 있는지(App 이 NTP 맞춤 표시로 바꿔 끼움)
        self.loaded: dict[str, tuple] = {}   # 날짜 → RAM 에 이미 합친 그날 파일의 (크기, 시각). 같으면 조회 때 다시 읽지 않음

    # ---------- 켜기·끄기 ----------
    def attach(self, directory: Path | None):
        """폴더를 정하고 오래된 파일을 지운 뒤 오늘 파일을 읽어 이어 간다(켤 때 한 번)"""
        self.dir = directory
        if not directory:
            return
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
            os.chmod(directory.parent, 0o700)
        except OSError as e:
            log.warning("호흡 그래프 폴더를 만들지 못했습니다%s: %s (메모리에만 둠)", self.label, e.strerror or e)
        self.roll(force=True)
        today = day_of(self.clock())
        p = directory / f"{today}.bin"
        got = read_day(p)
        if got is not None:
            with self.lock:
                buf = self.days.setdefault(today, DayBuf())
                buf.merge_from(got)
            self.loaded[today] = self._stamp(p)

    def save_all(self) -> bool:
        """정상 종료: RAM 의 모든 날(오늘 포함)을 파일로. 실패해도 종료를 막지 않는다(일반 로그에만)"""
        if not self.dir:
            return True
        with self.lock:
            days, gen = list(self.days.items()), self.gen
        ok = True
        for day, buf in days:
            ok = self._write(day, buf, gen) is not False and ok
        return ok

    # ---------- 쌓기 ----------
    def add(self, bpm: float, dp: int, tuned: bool):
        now = self.clock()
        v = max(100, min(20000, int(round(float(bpm) * 100))))
        f = (F_DP2 if dp == 2 else 0) | (F_TUNED if tuned else 0)
        with self.lock:
            self.days.setdefault(day_of(now), DayBuf()).add(int(now), v, f)

    def mark(self):
        """측정 조건을 바꿈: 경계. 오늘 값이 없으면 남기지 않는다"""
        now = self.clock()
        with self.lock:
            buf = self.days.get(day_of(now))
            if buf is not None and len(buf):
                buf.mark(int(now))

    # ---------- 날짜 바뀜·보관 기간 ----------
    def _cutoff(self, now: float) -> str:
        """보관하는 가장 오래된 날짜(오늘과 앞 6일)"""
        d = time.localtime(now)
        return day_of(time.mktime((d.tm_year, d.tm_mon, d.tm_mday - (KEEP_DAYS - 1), 12, 0, 0, 0, 0, -1)))

    def roll(self, force: bool = False):
        """1분마다: 오늘이 아닌 날을 파일로 쓰고 RAM 에서 비운다. 범위 밖 날짜는 RAM·파일 모두 지운다"""
        now = self.clock()
        if not force and now < self._next_roll:
            return
        self._next_roll = now + ROLL_S
        today, cut = day_of(now), self._cutoff(now)
        trusted = self.trusted() is not False
        with self.lock:
            if trusted:   # 7일 밖, 그리고 틀린 미래 시각으로 만든 날
                for day in [d for d in self.days if d < cut or d > today]:
                    del self.days[day]
            for day in sorted(self.days)[:-(KEEP_DAYS + 1)]:   # 믿을 수 없는 동안에도 RAM 상한
                del self.days[day]
            todo = [(d, b) for d, b in self.days.items() if d != today]
            gen = self.gen
        if self.dir:
            for day, buf in todo:
                if self._write(day, buf, gen) is True:
                    with self.lock:
                        if self.days.get(day) is buf:
                            del self.days[day]
                    self._day_agg(day, CACHE_STEP)   # 지난 날 묶음을 미리(7일을 처음 열 때 빨리)
            if trusted:
                self._prune_files(cut, today)
            else:
                self._prune_tmp()

    def _files(self) -> list[tuple[str, Path]]:
        if not self.dir:
            return []
        try:
            return sorted((m.group(1), p) for p in self.dir.iterdir() if (m := DAY_RE.match(p.name)))
        except OSError:
            return []

    def _prune_files(self, cut: str, today: str):
        """시계를 믿을 수 있을 때만: 7일 밖 날짜와 오늘보다 뒤 날짜(틀린 미래 시각) 파일, 쓰다 꺼진 임시 파일을 지운다"""
        with self.io_lock:
            for day, p in self._files():
                if day < cut or day > today:
                    try:
                        p.unlink()
                    except OSError as e:
                        log.warning("지난 호흡 그래프 파일을 지우지 못했습니다%s: %s", self.label, e.strerror or e)
            self._unlink_tmp()
        self.cache = {k: v for k, v in self.cache.items() if cut <= k[0] <= today}

    def _prune_tmp(self):
        with self.io_lock:
            self._unlink_tmp()

    def _unlink_tmp(self) -> bool:
        """쓰다 꺼진 임시 파일을 지운다(io_lock 안에서). 지우지 못한 것이 있으면 False"""
        ok = True
        for p in self.dir.glob("*.tmp") if self.dir else []:
            try:
                p.unlink()
            except OSError:
                ok = False
        return ok

    @staticmethod
    def _stamp(p: Path) -> tuple | None:
        try:
            st = p.stat()
        except OSError:
            return None
        return (st.st_size, st.st_mtime_ns)

    def _write(self, day: str, buf: DayBuf, gen: int) -> bool | None:
        """그날 파일에 합쳐 쓴다(임시 파일 → 이름 바꾸기). 성공 True, 실패 False.
        고른 뒤 관리자가 지웠으면(gen 이 바뀜) 쓰지 않고 None"""
        p = self.dir / f"{day}.bin"
        tmp = self.dir / f"{day}.tmp"
        with self.io_lock:
            try:
                with self.lock:
                    if self.gen != gen:
                        return None
                    merged = buf.copy()
                old = read_day(p)
                if old is not None:
                    merged.merge_from(old)   # 같은 초는 RAM 값
                data = _encode(merged)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
                try:
                    view = memoryview(data)
                    while view:   # 일부만 써지면(SD 가 거의 참) 마저 쓴다. 더 못 쓰면 실패(전 파일은 그대로)
                        n = os.write(fd, view)
                        if n <= 0:
                            raise OSError(28, "No space left on device")
                        view = view[n:]
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(tmp, p)
                try:   # 폴더 항목까지(이름 바꾸기가 남게). 안 되는 시스템은 넘어감
                    dfd = os.open(self.dir, os.O_RDONLY)
                    try:
                        os.fsync(dfd)
                    finally:
                        os.close(dfd)
                except OSError:
                    pass
            except OSError as e:
                if self.write_ok:
                    log.warning("호흡 그래프 파일을 쓰지 못했습니다%s: %s (메모리에 두고 1분 뒤 다시)", self.label, e.strerror or e)
                self.write_ok = False
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return False
        if not self.write_ok:
            log.info("호흡 그래프 파일을 다시 쓸 수 있습니다%s", self.label)
        self.write_ok = True
        self.cache = {k: v for k, v in self.cache.items() if k[0] != day}
        self.loaded[day] = self._stamp(p)   # 방금 쓴 파일은 RAM 의 그날 것을 모두 담음
        return True

    # ---------- 지우기 ----------
    def clear(self) -> bool:
        """관리자 지우기: RAM 과 파일 모두. 파일을 지우지 못한 것이 있으면 False"""
        with self.lock:
            self.days.clear()
            self.gen += 1   # 그 전에 골라 둔 쓰기는 하지 않는다(_write 가 io_lock 안에서 본다)
        self.cache = {}
        self.loaded = {}
        ok = True
        with self.io_lock:
            for _, p in self._files():
                try:
                    p.unlink()
                except OSError:
                    ok = False
            ok = self._unlink_tmp() and ok
        return ok

    # ---------- 읽기 ----------
    def _day_data(self, day: str) -> DayBuf | None:
        with self.lock:
            buf = self.days.get(day)
            if buf is not None:
                snap = buf.copy()
        p = self.dir / f"{day}.bin" if self.dir else None
        if buf is not None and p is not None and self.loaded.get(day) is not None and self.loaded.get(day) == self._stamp(p):
            return snap   # 그날 파일은 이미 RAM 에 합침(켤 때, 또는 쓴 뒤): 다시 읽지 않는다
        file_buf = read_day(p) if p else None
        if buf is None:
            return file_buf
        if file_buf is not None:   # 쓰기에 실패했거나 시계가 뒤로 가 파일과 RAM 에 같은 날이 있음
            snap.merge_from(file_buf)
        return snap

    def _day_agg(self, day: str, step: int) -> tuple[list, list]:
        """지난 날(RAM 에 없음) 파일의 묶음. 파일이 그대로면 다시 읽지 않는다"""
        p = self.dir / f"{day}.bin" if self.dir else None
        try:
            st = p.stat() if p else None
        except OSError:
            st = None
        stamp = (st.st_size, st.st_mtime_ns) if st else None
        hit = self.cache.get((day, step))
        if hit and hit[0] == stamp and stamp is not None:
            return hit[1], hit[2]
        d = read_day(p) if p and st else None
        rows: list = []
        marks: list = []
        if d is not None:
            s = _day_start(day)
            _agg(d.t, d.v, d.f, s, s + 2 * 86400, step, rows)
            marks = [m * 1000 for m in d.m]
        if stamp is not None and step == CACHE_STEP:
            self.cache[(day, step)] = (stamp, rows, marks)
        return rows, marks

    def view(self, span_s: int, since_ms: int | None = None) -> dict:
        """최근 span_s(정해진 기간)의 점과 경계. 1초 기간은 점 그대로(최소=최대=값, 개수 1), 긴 기간은 묶어서.
        since_ms(1초 기간만): 그 시각부터의 것만(화면이 10초마다 새로 온 것만 받게)"""
        step = SPANS[span_s]
        now = self.clock()
        lo = int(now) - span_s
        lo = max(lo, _day_start(self._cutoff(now)))   # 정확히 보관 범위 안만
        if step == 1 and since_ms is not None:
            lo = min(max(lo, since_ms // 1000), int(now))   # 미래 since 는 지금으로
        else:
            since_ms = None
        hi = int(now) + 1
        today = day_of(now)
        days = []
        t = lo
        for _ in range(KEEP_DAYS + 1):   # 유한한 반복: 보관 일수만큼
            d = day_of(t)
            if d > today:
                break
            if not days or days[-1] != d:
                days.append(d)
            if d == today:
                break
            t = _day_start(d) + 86400 + 3600   # 다음 날(서머타임 여유)
        with self.lock:
            in_ram = set(self.days)
        pts: list = []
        marks: list = []
        for d in days:
            if step > 1 and d not in in_ram:
                rows, ms = self._day_agg(d, step)
                pts += [r for r in rows if lo * 1000 <= r[0] < hi * 1000 or (r[0] < lo * 1000 < r[0] + step * 1000)]
                marks += [m for m in ms if lo * 1000 <= m < hi * 1000]
                continue
            buf = self._day_data(d)
            if buf is None:
                continue
            if step == 1:
                a, b = bisect_left(buf.t, lo), bisect_left(buf.t, hi)
                for i in range(a, b):
                    dp = 2 if buf.f[i] & F_DP2 else 1
                    val = round(buf.v[i] / 100, dp)
                    pts.append([buf.t[i] * 1000, val, val, val, 1, dp, 1 if buf.f[i] & F_TUNED else 0])
            else:
                _agg(buf.t, buf.v, buf.f, lo // step * step, hi, step, pts)
            marks += [m * 1000 for m in buf.m[bisect_left(buf.m, lo):bisect_right(buf.m, hi)]]
        pts.sort(key=lambda r: r[0])
        return {"now_ms": int(now * 1000), "step_s": step, "span_s": span_s, "keep_s": KEEP_DAYS * 86400,
                "since_ms": since_ms, "points": pts, "marks": sorted(marks)}

    def ram_bytes(self) -> int:
        with self.lock:
            return sum(b.nbytes() for b in self.days.values())
