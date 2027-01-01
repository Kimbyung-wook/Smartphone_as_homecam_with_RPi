"""홈캠 Edge 드라이버(src/init.lua)를 실제 RPi 서버(rpi-server)에 붙여 보는 시험.

- 드라이버 Lua는 스텁 위에서 돌고, HTTP 요청만 Python http.client로 실제 서버에 보낸다.
  드라이버가 만든 URL, 헤더, 본문을 서버가 받아 주는지와 서버 응답을 드라이버가 제대로 읽는지 확인한다.
- 허브의 Lua 소켓 동작(RISK-05)은 확인하지 못한다. 그건 허브 logcat으로 본다.
- 공기계 쪽은 두 가지 모드가 있다.
  - camsim 모드(기본): 이 시험이 공기계 시뮬레이터(rpi-server/sim/camsim.py)를 켜고 끈다.
    감지는 camsim 표준 입력(m, s)으로 넣는다. camsim은 같은 event_id로 1초 간격 3번 보고한다.
  - 실제 앱 모드(--camera-url): 이미 떠 있는 공기계 앱(에뮬레이터 + adb forward 등)과 RPi 서버를 쓴다.
    앱을 켜거나 끄지 않는다. 감지는 앱 설정(IFC-07)의 소리 문턱을 잠깐 -90 dBFS로 낮춰 만들고, 끝나면 되돌린다.
    camsim 조작이 필요한 시험은 SKIP으로 출력한다.
- 비밀값과 시간 값은 RPi 개발 설정 파일(--config, 저장소에 올리지 않음)에서 읽는다.
  - [hub] token, [camera] token, [camera] base_url, [detect] hold_s, [call] allow_s, [camera] offline_after_s
  - 환경 변수 HOMECAM_HUB_TOKEN, HOMECAM_CAM_TOKEN이 있으면 그 값을 먼저 쓴다. 토큰은 출력하지 않는다.
- 실행 예
  - camsim:   python -X utf8 edge-driver/tests/rpi_test.py --addr 127.0.0.1:8080 --config <설정 파일>
  - 실제 앱:  python -X utf8 edge-driver/tests/rpi_test.py --addr 127.0.0.1:8080 --config rpi-server/config.dev-emu.toml --camera-url http://127.0.0.1:8090
"""
import argparse, http.client, json, os, secrets, subprocess, sys, time, tomllib, urllib.parse

ap = argparse.ArgumentParser()
ap.add_argument("--addr", required=True, help="RPi 서버의 허브용 HTTP 주소 IP:포트")
ap.add_argument("--config", required=True, help="RPi 개발 설정 파일(토큰, 시간 값. camsim 모드는 camsim도 같이 씀)")
ap.add_argument("--camera-url", help="실제 앱 모드: 이미 떠 있는 공기계 앱 주소(예: http://127.0.0.1:8090). 주지 않으면 camsim 모드")
ap.add_argument("--hold", type=float, help="서버의 detect.hold_s (기본: 설정 파일 값)")
ap.add_argument("--allow", type=float, help="서버의 call.allow_s (기본: 설정 파일 값)")
ap.add_argument("--offline", type=float, help="서버의 camera.offline_after_s (기본: 설정 파일 값)")
ap.add_argument("--adb", help="실제 앱 모드: adb 경로. 주면 에뮬레이터 회전(adb emu rotate)으로 움직임 감지를 만든다")
ap.add_argument("--no-detect", action="store_true", help="감지 시험을 모두 건너뜀")
args = ap.parse_args()

with open(args.config, "rb") as f:
    CFG = tomllib.load(f)
HUB_TOKEN = os.environ.get("HOMECAM_HUB_TOKEN") or CFG.get("hub", {}).get("token", "")
CAM_TOKEN = os.environ.get("HOMECAM_CAM_TOKEN") or CFG.get("camera", {}).get("token", "")
HOLD = args.hold if args.hold is not None else float(CFG.get("detect", {}).get("hold_s", 30))
ALLOW = args.allow if args.allow is not None else float(CFG.get("call", {}).get("allow_s", 60))
OFFLINE = args.offline if args.offline is not None else float(CFG.get("camera", {}).get("offline_after_s", 15))
APP_MODE = bool(args.camera_url)
if not HUB_TOKEN:
    sys.exit("허브 토큰이 없습니다: 설정 파일 [hub] token 또는 HOMECAM_HUB_TOKEN")
if APP_MODE and not CAM_TOKEN:
    sys.exit("공기계 토큰이 없습니다: 설정 파일 [camera] token 또는 HOMECAM_CAM_TOKEN")
CAMSIM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "rpi-server", "sim", "camsim.py")

from stub_env import lua, g, D, T, set_transport, requests, logs, failures, check, events, poll, cmd, sign, HUB_KEY, mkcam, set_devices  # noqa: E402
HUB_KEY["value"] = HUB_TOKEN  # 드라이버 POST 서명 확인(sig_ok)에 씀

skipped = []


def skip(label, reason):
    print("SKIP", label, "—", reason)
    skipped.append(label)


def real_http(r):
    u = urllib.parse.urlsplit(r["url"])
    # 드라이버가 정한 소켓 제한 시간(기다리는 조회는 기다림 + 5초)과 쿼리를 그대로 쓴다
    conn = http.client.HTTPConnection(u.netloc, timeout=r.get("timeout") or 5)
    try:
        body = r["body"].encode() if r["body"] is not None else None
        target = u.path + ("?" + u.query if u.query else "")
        conn.request(r["method"], target, body=body, headers=r["headers"] or {})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
        return (True, resp.status, body, {k.lower(): v for k, v in resp.getheaders()})
    except OSError as e:
        return (False, str(e), None)
    finally:
        conn.close()


def rpi_status():
    conn = http.client.HTTPConnection(args.addr, timeout=5)
    conn.request("GET", "/hub/status", headers={"X-Hub-Nonce": secrets.token_hex(16)})  # 서명은 보지 않음(시험 관찰용)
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
    """camsim 모드: 시험이 camsim을 켜고 끈다."""
    controllable = True

    def __init__(self):
        self.p = None

    def start(self):
        # 앞 실행의 camsim 연결이 RPi에 아직 남아 있으면(camera_ok true) 끊긴 것을 먼저 확인한다.
        # 그러지 않으면 새 camsim이 붙기 전에 감지를 넣어 감지가 빠질 수 있다.
        if rpi_status()["camera_ok"] is True:
            wait_until(lambda s: s["camera_ok"] is not True, OFFLINE + 10)
        self.p = subprocess.Popen([sys.executable, "-X", "utf8", CAMSIM, "--config", args.config, "--hours", "1"],
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  text=True)
        assert wait_until(lambda s: s["camera_ok"] is True, OFFLINE + 10), "camsim 연결 안 됨"

    def send(self, c):
        self.p.stdin.write(c + "\n")
        self.p.stdin.flush()

    def stop(self):
        if self.p:
            self.p.kill()
            self.p.wait()
            self.p = None


class RealApp:
    """실제 앱 모드: 앱을 켜고 끄지 않는다. 설정(IFC-07)만 잠깐 바꿨다가 되돌린다."""
    controllable = False

    def __init__(self, url):
        self.base = urllib.parse.urlsplit(url).netloc
        self.saved = None

    def _req(self, method, path, body=None):
        conn = http.client.HTTPConnection(self.base, timeout=5)
        try:
            data = json.dumps(body).encode() if body is not None else None
            headers = {"X-Cam-Token": CAM_TOKEN}
            if data is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"null")
        finally:
            conn.close()

    def start(self):
        st, _ = self._req("GET", "/status")
        assert st == 200, f"공기계 앱 /status {st} (주소·토큰·adb forward 확인)"
        assert wait_until(lambda s: s["camera_ok"] is True, OFFLINE + 10), "RPi가 공기계 앱에 붙어 있지 않음(camera_ok)"

    def sound_on(self):
        st, cfg = self._req("GET", "/config")
        assert st == 200, f"공기계 앱 GET /config {st}"
        self.saved = {k: cfg[k] for k in ("sound_enabled", "sound_threshold_dbfs", "sound_min_ms")}
        st, _ = self._req("PUT", "/config", {"sound_enabled": True, "sound_threshold_dbfs": -90, "sound_min_ms": 100})
        assert st == 200, f"공기계 앱 PUT /config {st}"

    def restore(self):
        if self.saved is not None:
            st, _ = self._req("PUT", "/config", self.saved)
            print("공기계 앱 소리 설정 되돌림:", "성공" if st == 200 else f"실패 HTTP {st} — 앱 설정을 직접 확인하세요", self.saved)
            self.saved = None

    def stop(self):
        self.restore()


def live(d, name):
    return [t for t in d.timers.values() if t.name == name and not t.cancelled]


def fire_expiry(d):
    ts = live(d, "homecam-call-expiry")
    assert len(ts) == 1, ts
    ts[0].cancelled = True
    ts[0].fn()


def only(evs, kind):
    return [e for e in evs if e[0] == kind]


def detect_tests_camsim(dev):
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

    wait_until(lambda s: s["motion"] == "inactive" and s["sound"] == "not detected", HOLD + 5)
    poll(dev)
    check("유지 시간 뒤 → inactive, not detected", events(dev),
          [("motion", "inactive", False), ("sound", "not detected", False)])

    s0 = rpi_status()
    cam.send("m")
    wait_until(lambda s: s["motion_seq"] > s0["motion_seq"], 5)
    wait_until(lambda s: s["motion"] == "inactive", HOLD + 5)
    poll(dev)
    check("조회 사이 짧은 감지 → active 뒤 inactive", events(dev),
          [("motion", "active", True), ("motion", "inactive", False)])


def adb_rotate(times):
    for _ in range(times):
        subprocess.run([args.adb, "emu", "rotate"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        time.sleep(1)


def motion_test_app(dev):
    # 에뮬레이터 화면을 두 번 돌리면(180도) 가상 카메라 장면이 바뀌어 움직임이 감지된다.
    s0 = rpi_status()
    adb_rotate(2)
    try:
        got = wait_until(lambda s: s["motion_seq"] > s0["motion_seq"], 15)
    finally:
        adb_rotate(2)  # 원래 방향으로
    if not got:
        skip("움직임 감지 → active", "adb emu rotate 뒤 15초 안에 움직임 감지가 없음")
        return
    s1 = rpi_status()
    poll(dev)
    check("움직임 감지(adb emu rotate) → active(state_change), RPi motion_seq %d→%d" % (s0["motion_seq"], s1["motion_seq"]),
          only(events(dev), "motion"), [("motion", "active", True)])
    ok = wait_until(lambda s: s["motion"] == "inactive", HOLD + 130)
    poll(dev)
    if ok:
        check("유지 시간이 지나면 → inactive", only(events(dev), "motion"), [("motion", "inactive", False)])
    else:
        skip("움직임 해제 → inactive", "움직임 감지가 이어짐(장면 변화)")


def detect_tests_app(dev):
    # 움직임: --adb가 있으면 에뮬레이터 회전으로 만든다. 없으면 원하는 때 만들 수 없다.
    if args.adb:
        motion_test_app(dev)
    else:
        skip("움직임 감지 → active", "실제 앱 모드: --adb 없음(에뮬레이터 회전으로 움직임을 만듦)")
    skip("같은 event_id 재보고 → 이벤트 없음", "실제 앱 모드: camsim의 같은 event_id 3번 보고에 기댐")
    skip("조회 사이 짧은 감지 → active 뒤 inactive", "실제 앱 모드: 감지 길이를 정할 수 없음")

    # 소리: 문턱을 -90 dBFS, 최소 100 ms로 낮춰 에뮬레이터 마이크 바닥 소음으로 감지를 만든다.
    s0 = rpi_status()
    cam.sound_on()
    try:
        got = wait_until(lambda s: s["sound_seq"] > s0["sound_seq"], 20)
    finally:
        cam.restore()
    if not got:
        skip("소리 감지 → detected", "문턱을 -90 dBFS로 낮춰도 20초 안에 감지가 없음(에뮬레이터 마이크 입력 확인)")
        return
    s1 = rpi_status()
    poll(dev)
    evs = events(dev)
    check("소리 감지(앱 문턱 조정) → detected(state_change), RPi sound_seq %d→%d" % (s0["sound_seq"], s1["sound_seq"]),
          only(evs, "sound"), [("sound", "detected", True)])
    if s1["motion_seq"] > s0["motion_seq"]:
        print("참고: 같은 시간에 움직임도 감지됨(에뮬레이터 장면). motion 이벤트:", only(evs, "motion"))

    # 문턱을 되돌린 뒤 이벤트가 끝나고(post_roll) 유지 시간이 지나면 해제
    ok = wait_until(lambda s: s["sound"] == "not detected", HOLD + 130)
    poll(dev)
    if ok:
        check("문턱 되돌린 뒤 유지 시간이 지나면 → not detected", only(events(dev), "sound"), [("sound", "not detected", False)])
    else:
        skip("소리 해제 → not detected", "되돌린 뒤에도 소리 감지가 이어짐(주변 소음)")


cam = RealApp(args.camera_url) if APP_MODE else Camsim()
print("모드:", "실제 앱(%s)" % urllib.parse.urlsplit(args.camera_url).netloc if APP_MODE else "camsim",
      "| hold_s=%g allow_s=%g offline_after_s=%g" % (HOLD, ALLOW, OFFLINE))
try:
    cam.start()
    set_transport(real_http)
    dev = g.new_device(lua.table_from({"rpiAddress": args.addr, "pollSeconds": 3, "hubToken": HUB_TOKEN}))
    T.lifecycle_handlers.added(D, dev)
    events(dev)
    T.lifecycle_handlers.init(D, dev)

    # 시작 상태: 감지 유지가 끝나고 영상통화 허용이 꺼진 상태
    if not wait_until(lambda s: s["motion"] == "inactive" and s["sound"] == "not detected", HOLD + 5):
        print("참고: 시작할 때 감지가 이어지는 중(주변 움직임·소리)")
    poll(dev)
    cmd(dev, "switch", "off")
    events(dev)
    base = rpi_status()
    print("시작 상태:", {k: base[k] for k in ("motion_seq", "sound_seq", "call_enabled", "camera_ok")})

    poll(dev)
    check("조회 성공, 공기계 연결됨 → 닫힘", (dev.fields.sent_contact, dev.fields.fails), ("closed", 0))

    if args.no_detect:
        skip("감지 시험 전체", "--no-detect")
    elif APP_MODE:
        detect_tests_app(dev)
    else:
        detect_tests_camsim(dev)
    events(dev)

    # 영상통화 허용. 실제 앱 모드에서는 감지 이벤트가 섞일 수 있어 스위치 이벤트만 본다.
    requests.clear()
    cmd(dev, "switch", "on")
    exp = [t.delay for t in live(dev, "homecam-call-expiry")]
    st = rpi_status()
    check("켜기 → RPi 반영 → on", (only(events(dev), "switch"), len(requests), st["call_enabled"]), ([("switch", "on", True)], 1, True))
    check("POST 응답의 남은 시간으로 만료 타이머", exp, [int(ALLOW) + 1])
    check("POST 헤더: 서명·nonce, 토큰 없음", (sorted(requests[-1]["headers"].keys()), requests[-1].get("sig_ok")),
          (["Content-Length", "Content-Type", "X-Hub-Nonce", "X-Hub-Sig"], True))
    poll(dev)
    check("다음 조회 → 스위치 이벤트 없음, 타이머 하나", (only(events(dev), "switch"), len(live(dev, "homecam-call-expiry"))), ([], 1))

    time.sleep(ALLOW / 2)
    cmd(dev, "switch", "on")
    check("켜진 상태에서 다시 켜기 → RPi가 시간 새로 시작", (only(events(dev), "switch"), rpi_status()["call_allow_remaining_s"] >= ALLOW - 1),
          ([("switch", "on", True)], True))
    t_on = time.time()
    delay = live(dev, "homecam-call-expiry")[0].delay
    time.sleep(max(0, t_on + delay - time.time()))
    fire_expiry(dev)
    check("만료 타이머 시각에 조회 → RPi가 끔 → off", (only(events(dev), "switch"), rpi_status()["call_enabled"], live(dev, "homecam-call-expiry")),
          ([("switch", "off", False)], False, []))

    cmd(dev, "switch", "on")
    poll(dev)  # 새 RPi nonce를 받아 둠
    events(dev)
    dev.preferences.hubToken = "wrong-token"
    logs.clear()
    requests.clear()
    cmd(dev, "switch", "off")
    # 첫 시도: 틀린 키로 서명한 POST → RPi 401. 재시도: nonce를 받으러 조회 → 응답 서명이 맞지 않음
    check("틀린 토큰 → POST 401, 재시도 조회는 서명 불일치, on으로 되돌림",
          (only(events(dev), "switch"), [q["method"] for q in requests], any("HTTP 401 (토큰·서명 확인)" in m for _, m in logs),
           any("서명 불일치" in m for _, m in logs), rpi_status()["call_enabled"]),
          ([("switch", "on", True)], ["POST", "GET"], True, True, True))
    dev.preferences.hubToken = HUB_TOKEN
    cmd(dev, "switch", "off")
    check("끄기 → off, 만료 타이머 취소", (only(events(dev), "switch"), rpi_status()["call_enabled"], live(dev, "homecam-call-expiry")),
          ([("switch", "off", True)], False, []))

    # RPi 쪽에서 바뀐 값에 맞추기(REL-03): 드라이버 밖에서 직접 켠다
    n = rpi_status()["nonce"]
    b = '{"enabled": true}'
    conn = http.client.HTTPConnection(args.addr, timeout=5)
    conn.request("POST", "/hub/call-enable", body=b, headers={
        "X-Hub-Nonce": n, "X-Hub-Sig": sign(HUB_TOKEN, "POST", "/hub/call-enable", n, b), "Content-Type": "application/json"})
    assert conn.getresponse().status == 200, "직접 켜기 실패"
    conn.close()
    poll(dev)
    check("RPi 값이 바뀜 → 스위치 on, 만료 타이머 잡음", (only(events(dev), "switch"), len(live(dev, "homecam-call-expiry"))),
          ([("switch", "on", False)], 1))

    # 허브 재시작 중 만료: 저장된 스위치는 on, 타이머는 없음 → 첫 조회에서 off
    dev2 = g.new_device(lua.table_from({"rpiAddress": args.addr, "pollSeconds": 3, "hubToken": HUB_TOKEN}))
    dev2.fields.sent_switch = "on"
    wait_until(lambda s: s["call_enabled"] is False, ALLOW + 3)
    T.lifecycle_handlers.init(D, dev2)
    poll(dev2)  # 시작 뒤 첫 조회
    check("허브 재시작 중 만료 → 첫 조회에서 off", only(events(dev2), "switch"), [("switch", "off", False)])

    # 공기계 배터리·연결·충전기 → 카메라 기기 battery·contactSensor·powerSource (rtsp.cams[])
    camdev = None
    cams = (rpi_status().get("rtsp") or {}).get("cams") or []
    if not cam.controllable:
        skip("배터리", "실제 앱 모드: 배터리 값을 바꿀 수 없음")
    elif not cams or "battery" not in cams[0]:
        skip("배터리", "RPi가 rtsp.cams[].battery를 보내지 않음(옛 서버)")
    else:
        cid = cams[0]["id"]
        camdev = mkcam(cid)
        set_devices(dev, camdev)
        T.lifecycle_handlers.init(D, camdev)
        events(camdev)

        def set_battery(pct, plugged=True):
            conn = http.client.HTTPConnection(urllib.parse.urlsplit(CFG["camera"]["base_url"]).netloc, timeout=5)
            b = json.dumps({"pct": pct, "plugged": plugged})
            conn.request("POST", "/sim/battery", body=b, headers={"X-Cam-Token": CAM_TOKEN, "Content-Type": "application/json"})
            assert conn.getresponse().status == 200, "camsim 배터리 바꾸기 실패"
            conn.close()

        def bat_now():
            return next(c.get("battery") for c in rpi_status()["rtsp"]["cams"] if c["id"] == cid)

        def cam_ev():
            evs = events(camdev)
            return tuple([e[1] for e in only(evs, k)] for k in ("battery", "contact", "powerSource"))

        has_online = "online" in cams[0]
        set_battery(80)
        assert wait_until(lambda s: bat_now() == 80, 10), "RPi 배터리 80 안 됨"
        poll(dev)
        check("배터리·연결·충전기: RPi 값 → 카메라 기기 battery 80, 닫힘, mains",
              cam_ev(), ([80], ["closed"] if has_online else [], ["mains"]))
        poll(dev)
        check("배터리·연결·충전기: 같은 값 → 다시 내지 않음", cam_ev(), ([], [], []))
        set_battery(42, False)
        assert wait_until(lambda s: bat_now() == 42, 10), "RPi 배터리 42 안 됨"
        poll(dev)
        check("배터리 42, 충전기 빠짐 → battery 42, powerSource battery", cam_ev(), ([42], [], ["battery"]))
        set_battery(-1)
        assert wait_until(lambda s: bat_now() is None, 10), "RPi 배터리 null 안 됨"
        poll(dev)
        check("배터리: 앱이 모름(-1) → RPi null → 내지 않음, 마지막 값 유지", (cam_ev(), camdev.fields.sent_battery), (([], [], []), 42))
        set_battery(80)
        if not has_online:
            skip("카메라 기기 끊김·회복", "RPi가 rtsp.cams[].online을 보내지 않음")
            camdev = None
            set_devices(dev)

    # 공기계 소식 끊김 → 열림, 회복 → 닫힘
    if cam.controllable:
        cam.stop()
        assert wait_until(lambda s: s["camera_ok"] is False, OFFLINE + 10), "camera_ok가 false가 되지 않음"
        poll(dev)
        check("공기계 끊김 → 열림", only(events(dev), "contact"), [("contact", "open", False)])
        if camdev is not None:
            check("공기계 끊김 → 카메라 기기도 열림(online false)", only(events(camdev), "contact"), [("contact", "open", False)])
        cam.start()
        poll(dev)
        check("공기계 회복 → 닫힘", only(events(dev), "contact"), [("contact", "closed", False)])
        if camdev is not None:
            check("공기계 회복 → 카메라 기기도 닫힘", only(events(camdev), "contact"), [("contact", "closed", False)])
    else:
        skip("공기계 끊김 → 열림", "실제 앱 모드: 앱을 끄지 않음")
        skip("공기계 회복 → 닫힘", "실제 앱 모드: 앱을 끄지 않음")
finally:
    cam.stop()

print("\n건너뜀:", len(skipped), "개" + ("" if not skipped else " — " + ", ".join(skipped)))
print("실패:", failures if failures else "없음")
raise SystemExit(1 if failures else 0)
