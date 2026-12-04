"""홈캠 Edge 드라이버(src/init.lua)를 실제 RPi 서버(rpi-server)와 공기계 시뮬레이터(camsim)에 붙여 보는 시험.

- 드라이버 Lua는 스텁 위에서 돌고, HTTP 요청만 Python http.client로 실제 서버에 보낸다.
  드라이버가 만든 URL, 헤더, 본문을 서버가 받아 주는지와 서버 응답을 드라이버가 제대로 읽는지 확인한다.
- 감지는 이 시험이 띄운 camsim 표준 입력(m, s)으로 넣는다. camsim은 같은 event_id로 1초 간격 3번 보고한다.
- 허브의 Lua 소켓 동작(RISK-05)은 확인하지 못한다. 그건 허브 logcat으로 본다.
- 준비
  - python -m pip install lupa
  - 시험용 RPi 설정: [hub] allow = ["127.0.0.1"], [detect] hold_s = 4, [call] allow_s = 6,
    [camera] base_url = "http://127.0.0.1:<빈 포트>"
  - RPi 서버를 그 설정으로 켠다. camsim은 이 시험이 켠다(같은 설정 파일)
- 실행 (토큰은 환경 변수로 준다. 명령줄과 로그에 남기지 않는다)
  - $env:HOMECAM_HUB_TOKEN = "<hub.token>"
  - python -X utf8 edge-driver/tests/rpi_test.py --addr 127.0.0.1:8080 --config <설정 파일> --hold 4 --allow 6
"""
import argparse, http.client, json, os, subprocess, sys, time, urllib.parse

ap = argparse.ArgumentParser()
ap.add_argument("--addr", required=True, help="RPi 서버 IP:포트")
ap.add_argument("--config", required=True, help="RPi 서버 설정 파일(camsim도 같이 씀)")
ap.add_argument("--hold", type=float, default=30, help="서버의 detect.hold_s")
ap.add_argument("--allow", type=float, default=60, help="서버의 call.allow_s")
ap.add_argument("--offline", type=float, default=15, help="서버의 camera.offline_after_s")
ap.add_argument("--no-detect", action="store_true", help="감지 시험을 건너뜀(camsim 감지가 안 될 때)")
args = ap.parse_args()
HUB_TOKEN = os.environ["HOMECAM_HUB_TOKEN"]
CAMSIM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "rpi-server", "sim", "camsim.py")

from stub_env import lua, g, D, T, set_transport, requests, logs, failures, check, events, poll, cmd  # noqa: E402


def real_http(r):
    u = urllib.parse.urlsplit(r["url"])
    conn = http.client.HTTPConnection(u.netloc, timeout=5)
    try:
        body = r["body"].encode() if r["body"] is not None else None
        conn.request(r["method"], u.path, body=body, headers=r["headers"] or {})
        resp = conn.getresponse()
        return (True, resp.status, resp.read().decode("utf-8", "replace"))
    except OSError as e:
        return (False, str(e), None)
    finally:
        conn.close()


def rpi_status():
    conn = http.client.HTTPConnection(args.addr, timeout=5)
    conn.request("GET", "/hub/status")
    d = json.loads(conn.getresponse().read())
    conn.close()
    return d


def wait_until(pred, limit):
    end = time.time() + limit
    while time.time() < end:
        if pred(rpi_status()):
            return True
        time.sleep(0.5)
    return False


class Camsim:
    def __init__(self):
        self.p = None

    def start(self):
        # 앞 실행의 camsim 연결이 RPi에 아직 남아 있으면(camera_ok true) 끊긴 것을 먼저 확인한다.
        # 그러지 않으면 새 camsim이 붙기 전에 감지를 넣어 감지가 빠질 수 있다.
        if rpi_status()["camera_ok"] is True:
            wait_until(lambda s: s["camera_ok"] is not True, args.offline + 10)
        self.p = subprocess.Popen([sys.executable, "-X", "utf8", CAMSIM, "--config", args.config, "--hours", "1"],
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  text=True)
        assert wait_until(lambda s: s["camera_ok"] is True, args.offline + 10), "camsim 연결 안 됨"

    def send(self, c):
        self.p.stdin.write(c + "\n")
        self.p.stdin.flush()

    def stop(self):
        if self.p:
            self.p.kill()
            self.p.wait()
            self.p = None


def live(d, name):
    return [t for t in d.timers.values() if t.name == name and not t.cancelled]


def fire_expiry(d):
    ts = live(d, "homecam-call-expiry")
    assert len(ts) == 1, ts
    ts[0].cancelled = True
    ts[0].fn()


cam = Camsim()
try:
    cam.start()
    set_transport(real_http)
    dev = g.new_device(lua.table_from({"rpiAddress": args.addr, "pollSeconds": 3, "hubToken": HUB_TOKEN}))
    T.lifecycle_handlers.added(D, dev)
    events(dev)
    T.lifecycle_handlers.init(D, dev)

    # 시작 상태: 감지 유지가 끝나고 영상통화 허용이 꺼진 상태
    wait_until(lambda s: s["motion"] == "inactive" and s["sound"] == "not detected", args.hold + 5)
    poll(dev)
    cmd(dev, "switch", "off")
    events(dev)
    base = rpi_status()
    print("시작 상태:", {k: base[k] for k in ("motion_seq", "sound_seq", "call_enabled", "camera_ok")})

    poll(dev)
    check("조회 성공, 공기계 연결됨 → 닫힘", (dev.fields.sent_contact, dev.fields.fails), ("closed", 0))

    # 감지: camsim은 같은 event_id로 1초 간격 3번 보고한다
    if not args.no_detect:
        seq0 = rpi_status()["motion_seq"]
        cam.send("m")
        wait_until(lambda s: s["motion_seq"] > seq0, 5)
        poll(dev)
        check("움직임 감지 → active(state_change)", events(dev), [("motion", "active", True)])
        time.sleep(2.5)
        poll(dev)
        check("같은 event_id 재보고(1초 간격 2번 더) → 이벤트 없음", (events(dev), rpi_status()["motion_seq"]), ([], seq0 + 1))

        # 공기계 이벤트가 끝나기 전의 움직임은 같은 event_id로 이어져 RPi seq가 오르지 않는다(camsim post_roll).
        # 소리는 이 이벤트에서 처음이라 seq가 오른다. 드라이버는 RPi seq가 오른 것만 보낸다.
        s0 = rpi_status()
        cam.send("m")
        cam.send("s")
        wait_until(lambda s: s["sound_seq"] > s0["sound_seq"], 5)
        time.sleep(1)
        s1 = rpi_status()
        poll(dev)
        want = ([("motion", "active", True)] if s1["motion_seq"] > s0["motion_seq"] else []) + [("sound", "detected", True)]
        check("진행 중 이벤트에 움직임 + 소리 → RPi seq가 오른 것만 한 번씩 (motion_seq %d→%d)" % (s0["motion_seq"], s1["motion_seq"]),
              events(dev), want)

        wait_until(lambda s: s["motion"] == "inactive" and s["sound"] == "not detected", args.hold + 5)
        poll(dev)
        check("유지 시간 뒤 → inactive, not detected", events(dev),
              [("motion", "inactive", False), ("sound", "not detected", False)])

        s0 = rpi_status()
        cam.send("m")
        wait_until(lambda s: s["motion_seq"] > s0["motion_seq"], 5)
        wait_until(lambda s: s["motion"] == "inactive", args.hold + 5)
        poll(dev)
        check("조회 사이 짧은 감지 → active 뒤 inactive", events(dev),
              [("motion", "active", True), ("motion", "inactive", False)])

    # 영상통화 허용
    requests.clear()
    cmd(dev, "switch", "on")
    exp = [t.delay for t in live(dev, "homecam-call-expiry")]
    st = rpi_status()
    check("켜기 → RPi 반영 → on", (events(dev), len(requests), st["call_enabled"]), ([("switch", "on", True)], 1, True))
    check("POST 응답의 남은 시간으로 만료 타이머", exp, [int(args.allow) + 1])
    check("POST 헤더", sorted(requests[-1]["headers"].keys()), ["Content-Length", "Content-Type", "X-Hub-Token"])
    poll(dev)
    check("다음 조회 → 스위치 이벤트 없음, 타이머 하나", ([e for e in events(dev) if e[0] == "switch"], len(live(dev, "homecam-call-expiry"))), ([], 1))

    time.sleep(args.allow / 2)
    cmd(dev, "switch", "on")
    check("켜진 상태에서 다시 켜기 → RPi가 시간 새로 시작", (events(dev), rpi_status()["call_allow_remaining_s"] >= args.allow - 1),
          ([("switch", "on", True)], True))
    t_on = time.time()
    delay = live(dev, "homecam-call-expiry")[0].delay
    time.sleep(max(0, t_on + delay - time.time()))
    fire_expiry(dev)
    check("만료 타이머 시각에 조회 → RPi가 끔 → off", (events(dev), rpi_status()["call_enabled"], live(dev, "homecam-call-expiry")),
          ([("switch", "off", False)], False, []))

    cmd(dev, "switch", "on")
    events(dev)
    dev.preferences.hubToken = "wrong-token"
    logs.clear()
    requests.clear()
    cmd(dev, "switch", "off")
    check("틀린 토큰 → 401 두 번, on으로 되돌림",
          (events(dev), len(requests), any("HTTP 401 (토큰 확인)" in m for _, m in logs), rpi_status()["call_enabled"]),
          ([("switch", "on", True)], 2, True, True))
    dev.preferences.hubToken = HUB_TOKEN
    cmd(dev, "switch", "off")
    check("끄기 → off, 만료 타이머 취소", (events(dev), rpi_status()["call_enabled"], live(dev, "homecam-call-expiry")),
          ([("switch", "off", True)], False, []))

    # RPi 쪽에서 바뀐 값에 맞추기(REL-03): 드라이버 밖에서 직접 켠다
    conn = http.client.HTTPConnection(args.addr, timeout=5)
    b = '{"enabled": true}'
    conn.request("POST", "/hub/call-enable", body=b, headers={"X-Hub-Token": HUB_TOKEN, "Content-Type": "application/json"})
    conn.getresponse().read()
    conn.close()
    poll(dev)
    check("RPi 값이 바뀜 → 스위치 on, 만료 타이머 잡음", ([e for e in events(dev) if e[0] == "switch"], len(live(dev, "homecam-call-expiry"))),
          ([("switch", "on", False)], 1))

    # 허브 재시작 중 만료: 저장된 스위치는 on, 타이머는 없음 → 첫 조회에서 off
    dev2 = g.new_device(lua.table_from({"rpiAddress": args.addr, "pollSeconds": 3, "hubToken": HUB_TOKEN}))
    dev2.fields.sent_switch = "on"
    wait_until(lambda s: s["call_enabled"] is False, args.allow + 3)
    T.lifecycle_handlers.init(D, dev2)
    live(dev2, "homecam-first-poll")[0].fn()
    check("허브 재시작 중 만료 → 첫 조회에서 off", [e for e in events(dev2) if e[0] == "switch"], [("switch", "off", False)])

    # 공기계 소식 끊김 → 열림, 회복 → 닫힘
    cam.stop()
    assert wait_until(lambda s: s["camera_ok"] is False, args.offline + 10), "camera_ok가 false가 되지 않음"
    poll(dev)
    check("공기계 끊김 → 열림", [e for e in events(dev) if e[0] == "contact"], [("contact", "open", False)])
    cam.start()
    poll(dev)
    check("공기계 회복 → 닫힘", [e for e in events(dev) if e[0] == "contact"], [("contact", "closed", False)])
finally:
    cam.stop()

print("\n실패:", failures if failures else "없음")
raise SystemExit(1 if failures else 0)
