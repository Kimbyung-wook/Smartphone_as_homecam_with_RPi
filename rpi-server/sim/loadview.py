"""부하 시험용 시청 흉내(브라우저 없이). 공기계 여러 대 0단계 부하 시험(RT-31 변형)에 쓴다.

- RPi 홈캠 서버에 로그인하고 실시간 영상(/api/live)을 받아 버린다. 녹화 재생은 실제 속도로 천천히 받는다
- 영상을 풀지 않으므로 지연은 재지 못한다. 지연은 실제 브라우저 한 개로 따로 잰다
- 10초마다 흐름별 받은 속도(Mbps)를 찍고, 끝나면 흐름별 평균·가장 긴 공백·멈춤(2초 넘게 데이터 없음)·다시 연결 횟수를 찍는다
- 비밀번호는 명령줄에 쓰지 않는다. 환경 변수 HOMECAM_PW 가 없으면 시작할 때 묻는다(화면에 안 보임)

예) 서버 하나에 공기계 3대(cam id: cam1, b, c). 저화질 시청 2명씩, 첫 공기계는 고화질 1명 + 녹화 재생 1명 더
  python -X utf8 sim/loadview.py --ca .dev-tls/ca.crt --seconds 600 \\
    --live https://<RPi>:8443,lq,2 --live https://<RPi>:8443,lq,2,b --live https://<RPi>:8443,lq,2,c \\
    --live https://<RPi>:8443,hq,1 --media https://<RPi>:8443,1
  넷째 값(공기계 id)을 빼면 첫 공기계
"""

from __future__ import annotations

import argparse
import getpass
import http.client
import json
import os
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit

STALL_S = 2.0
PASSWORD = ""


def make_ctx(ca: str | None, insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context(cafile=ca) if ca else None


class Server:
    def __init__(self, url: str, ctx):
        u = urlsplit(url)
        self.url, self.host, self.port, self.tls = url, u.hostname, u.port, u.scheme == "https"
        self.ctx = ctx
        self.cookie = None
        self.lock = threading.Lock()

    def conn(self, timeout=10):
        if self.tls:
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self.ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def login(self):
        with self.lock:
            if self.cookie:
                return self.cookie
            c = self.conn()
            c.request("POST", "/api/login", json.dumps({"password": PASSWORD}),
                      {"Content-Type": "application/json",
                       "Origin": f"{'https' if self.tls else 'http'}://{self.host}:{self.port}"})   # 같은 출처 확인(SECR-12)
            r = c.getresponse()
            r.read()
            if r.status != 200:
                raise SystemExit(f"{self.url} 로그인 실패: {r.status}")
            self.cookie = r.getheader("Set-Cookie").split(";")[0]
            c.close()
            return self.cookie

    def get_json(self, path):
        c = self.conn()
        c.request("GET", path, headers={"Cookie": self.login()})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, (json.loads(body) if body else None)


class Flow:
    def __init__(self, name: str):
        self.name = name
        self.bytes = 0
        self.window = 0
        self.max_gap = 0.0
        self.stalls = 0
        self.reconnects = 0
        self.errors: dict[str, int] = {}
        self.last = None

    def got(self, n: int):
        now = time.monotonic()
        if self.last is not None:
            gap = now - self.last
            self.max_gap = max(self.max_gap, gap)
            if gap > STALL_S:
                self.stalls += 1
        self.last = now
        self.bytes += n
        self.window += n

    def err(self, what: str):
        self.errors[what] = self.errors.get(what, 0) + 1


def cam_q(cam: str | None) -> str:
    return f"&cam={cam}" if cam else ""


AGG_MS = 0   # --agg: 실시간 조각 모아 받기(서버 /api/live?agg=)


def live_worker(srv: Server, q: str, flow: Flow, stop: threading.Event, cam: str | None = None):
    first = True
    while not stop.is_set():
        if not first:
            flow.reconnects += 1
            time.sleep(1)
        first = False
        try:
            c = srv.conn(timeout=20)
            c.request("GET", f"/api/live?q={q}{cam_q(cam)}{f'&agg={AGG_MS}' if AGG_MS else ''}",
                      headers={"Cookie": srv.login()})
            r = c.getresponse()
            if r.status != 200:
                r.read()
                flow.err(f"HTTP {r.status}")
                c.close()
                continue
            flow.last = time.monotonic()
            while not stop.is_set():
                chunk = r.read1(65536)
                if not chunk:
                    flow.err("서버가 끊음")
                    break
                flow.got(len(chunk))
            c.close()
        except (OSError, http.client.HTTPException) as e:
            flow.err(type(e).__name__)


def media_worker(srv: Server, flow: Flow, stop: threading.Event, rate_bps: int, cam: str | None = None):
    """가장 최근의 끝난 저화질 녹화를 실제 재생 속도(rate_bps)로 받는다. 끝나면 처음부터 다시."""
    first = True
    while not stop.is_set():
        if not first:
            flow.reconnects += 1
        first = False
        try:
            now = int(time.time() * 1000)
            s, j = srv.get_json(f"/api/timeline?from={now - 3_600_000}&to={now}{cam_q(cam)}")
            segs = [x for x in (j or {}).get("segments", []) if x.get("id") and x.get("end_ms", now) < now - 5000]
            if s != 200 or not segs:
                flow.err(f"타임라인 {s}")
                time.sleep(5)
                continue
            seg = segs[-1]
            c = srv.conn(timeout=20)
            c.request("GET", f"/api/media/{seg['id']}{('?cam=' + cam) if cam else ''}", headers={"Cookie": srv.login()})
            r = c.getresponse()
            if r.status not in (200, 206):
                r.read()
                flow.err(f"HTTP {r.status}")
                c.close()
                time.sleep(5)
                continue
            flow.last = time.monotonic()
            t0, got = time.monotonic(), 0
            while not stop.is_set():
                chunk = r.read1(32768)
                if not chunk:
                    break
                flow.got(len(chunk))
                got += len(chunk)
                ahead = got * 8 / rate_bps - (time.monotonic() - t0)
                if ahead > 0:
                    time.sleep(min(ahead, 1.0))
            c.close()
        except (OSError, http.client.HTTPException) as e:
            flow.err(type(e).__name__)
            time.sleep(1)


def main():
    ap = argparse.ArgumentParser(description="부하 시험용 시청 흉내")
    ap.add_argument("--live", action="append", default=[], help="URL,화질(lq|hq),시청 수[,공기계 id]")
    ap.add_argument("--media", action="append", default=[], help="URL,재생 수[,공기계 id](저화질 녹화를 실제 속도로)")
    ap.add_argument("--media-mbps", type=float, default=1.0, help="녹화 재생 속도(Mbps)")
    ap.add_argument("--seconds", type=int, default=600)
    ap.add_argument("--ca", help="RPi CA 인증서 파일")
    ap.add_argument("--insecure", action="store_true", help="인증서 확인 안 함(이 PC 시험용)")
    ap.add_argument("--agg", type=int, default=0, help="실시간 조각을 서버에서 모아 받는 간격(ms, 격자 보기 흉내)")
    args = ap.parse_args()
    global AGG_MS
    AGG_MS = args.agg
    global PASSWORD
    PASSWORD = os.environ.get("HOMECAM_PW") or getpass.getpass("웹 비밀번호: ")
    ctx = make_ctx(args.ca, args.insecure)
    servers: dict[str, Server] = {}
    stop = threading.Event()
    flows: list[Flow] = []
    threads = []
    for spec in args.live:
        url, q, n, *rest = spec.split(",")
        cam = rest[0] if rest else None
        srv = servers.setdefault(url, Server(url, ctx))
        for i in range(int(n)):
            f = Flow(f"{srv.port}{'/' + cam if cam else ''} 실시간 {q} #{i + 1}")
            flows.append(f)
            threads.append(threading.Thread(target=live_worker, args=(srv, q, f, stop, cam), daemon=True))
    for spec in args.media:
        url, n, *rest = spec.split(",")
        cam = rest[0] if rest else None
        srv = servers.setdefault(url, Server(url, ctx))
        for i in range(int(n)):
            f = Flow(f"{srv.port}{'/' + cam if cam else ''} 녹화 재생 #{i + 1}")
            flows.append(f)
            threads.append(threading.Thread(target=media_worker, args=(srv, f, stop, int(args.media_mbps * 1e6), cam),
                                            daemon=True))
    for s in servers.values():
        s.login()
    t_start = time.monotonic()
    for t in threads:
        t.start()
    try:
        while time.monotonic() - t_start < args.seconds:
            time.sleep(10)
            el = int(time.monotonic() - t_start)
            parts = [f"{f.window * 8 / 10 / 1e6:.2f}" for f in flows]
            total = sum(f.window for f in flows) * 8 / 10 / 1e6
            for f in flows:
                f.window = 0
            print(f"[{el:4d}초] 합계 {total:.2f}Mbps | " + " ".join(parts), flush=True)
    except KeyboardInterrupt:
        pass
    stop.set()
    el = time.monotonic() - t_start
    print("\n흐름 | 평균 Mbps | 가장 긴 공백(초) | 멈춤(2초 넘게) | 다시 연결 | 오류")
    for f in flows:
        print(f"{f.name} | {f.bytes * 8 / el / 1e6:.2f} | {f.max_gap:.1f} | {f.stalls} | {f.reconnects} | "
              f"{json.dumps(f.errors, ensure_ascii=False) if f.errors else '-'}")
    print(f"합계 {sum(f.bytes for f in flows) * 8 / el / 1e6:.2f}Mbps, {el:.0f}초")


if __name__ == "__main__":
    main()
