"""홈캠 Edge 드라이버(src/init.lua)를 SmartThings 라이브러리 스텁과 가짜 HTTP 위에서 돌려 보는 시험.

- 준비: python -m pip install lupa
- 실행: python -X utf8 edge-driver/tests/stub_test.py
"""
import json, sys
from stub_env import *  # noqa: F401,F403
from stub_env import lua, g, D, T, responses, requests, logs, failures, for_post

# 버전 표기: 저장소 루트 VERSION과 init.lua 상수가 맞는지, 시작 로그와 기기 정보에 나오는지
import os, re
_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
_version = open(os.path.join(_root, "VERSION"), encoding="utf-8").read().strip()
_src = open(os.path.join(_root, "edge-driver", "src", "init.lua"), encoding="utf-8").read()
_m = re.search(r'^local DRIVER_VERSION = "([^"]*)"$', _src, re.M)
_d = re.search(r'^local BUILD_DATE = "(\d{4}-\d{2}-\d{2})"$', _src, re.M)
check("init.lua 버전 = 루트 VERSION, 빌드 일자 형식", (_m and _m.group(1), bool(_d)), (_version, True))
VERSION_TEXT = "%s (%s)" % (_version, _d.group(1))
check("드라이버 시작 로그 1줄", [m for _, m in logs if "드라이버 " + VERSION_TEXT + " 시작" in m and m.startswith("홈캠 Edge")],
      ["홈캠 Edge 드라이버 %s 시작" % VERSION_TEXT])

# 기기 생성
T.discovery(D, None, None)
check("discovery: 기기 1개 생성", (len(D.created), D.created[1].device_network_id, D.created[1].profile),
      (1, "homecam-rpi-hub", "homecam.v1"))
check("새 기기 모델에 버전", D.created[1].model, "homecam-rpi " + VERSION_TEXT)
_vd = mkdev()
logs.clear()
T.lifecycle_handlers.init(D, _vd)
check("기기 시작 로그에 버전", any(m == "홈캠 기기 시작, 드라이버 " + VERSION_TEXT for _, m in logs), True)
check("기기 정보 모델에 버전(한 번)", [m.model for m in _vd.metadata_updates.values()], ["homecam-rpi " + VERSION_TEXT])
T.lifecycle_handlers.init(D, _vd)
check("다시 시작해도 같은 버전이면 다시 요청하지 않음", len(_vd.metadata_updates), 1)
_vd.fields.meta_model = "homecam-rpi 0.0.9 (2026-11-01)"
T.lifecycle_handlers.init(D, _vd)
check("버전이 바뀌면 다시 요청", len(_vd.metadata_updates), 2)
D.devices = lua.table(mkdev())
T.discovery(D, None, None)
check("discovery: 이미 있으면 안 만듦", len(D.created), 1)

dev = mkdev()
T.lifecycle_handlers.added(D, dev)
check("added: 기본값", events(dev), [("contact", "closed", False), ("motion", "inactive", False),
                                     ("sound", "not detected", False), ("switch", "off", False)])
T.lifecycle_handlers.init(D, dev)
sched = [t for t in dev.timers.values() if t.interval]
check("init: 5초 주기", sched[0].interval, 5)

responses.append(status())
poll(dev)
check("첫 조회: 바뀐 것 없음", events(dev), [])
check("GET 경로", requests[-1]["url"], "http://10.0.0.2:8080/hub/status")

responses.append(status(motion="active", motion_seq=1))
poll(dev)
check("움직임 감지", events(dev), [("motion", "active", True)])

responses.append(status(motion="active", motion_seq=2))
poll(dev)
check("유지 중 seq 증가 → 한 번 더", events(dev), [("motion", "active", True)])

responses.append(status(motion="active", motion_seq=2))
poll(dev)
check("변화 없음 → 이벤트 없음", events(dev), [])

responses.append(status(motion="inactive", motion_seq=2))
poll(dev)
check("감지 끝", events(dev), [("motion", "inactive", False)])

responses.append(status(motion="inactive", motion_seq=3))
poll(dev)
check("조회 사이 짧은 감지 → active 후 inactive", events(dev),
      [("motion", "active", True), ("motion", "inactive", False)])

responses.append(status(motion="inactive", motion_seq=0))
poll(dev)
check("seq 감소(RPi 재시작) → 이벤트 없음", events(dev), [])
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1))
poll(dev)
check("재시작 뒤 감지 + 소리", events(dev), [("motion", "active", True), ("sound", "detected", True)])

responses.append(status(motion=None, motion_seq=None, sound=None, sound_seq=None, call_enabled=None, camera_ok=None))
poll(dev)
check("null 값 → 이벤트 없음", events(dev), [])

# 연결 이상
for i in range(2):
    poll(dev)  # 응답 없음 → timeout
check("실패 2회 → 아직 닫힘", events(dev), [])
poll(dev)
check("실패 3회 → 열림", events(dev), [("contact", "open", False)])
poll(dev)
check("실패 계속 → 다시 보내지 않음", events(dev), [])
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1))
poll(dev)
check("회복 → 닫힘", events(dev), [("contact", "closed", False)])
responses.append((True, 200, json.dumps({"ok": False})))
poll(dev)
responses.append((True, 500, "x"))
poll(dev)
responses.append((True, 200, "not json"))
poll(dev)
check("ok=false, 500, 깨진 JSON 3회 → 열림", events(dev), [("contact", "open", False)])
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1, camera_ok=False))
poll(dev)
check("RPi 회복했지만 camera_ok=false → 열림 유지", events(dev), [])
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1))
poll(dev)
check("camera_ok=true → 닫힘", events(dev), [("contact", "closed", False)])

# RPi 재시작: 3회 실패(열림) 뒤 seq 0, camera_ok null, call_enabled false로 돌아옴
poll(dev); poll(dev); poll(dev)
check("RPi 꺼짐 → 열림", events(dev), [("contact", "open", False)])
responses.append(status(camera_ok=None))
poll(dev)
check("RPi 재시작 직후(camera_ok null) → 열림 유지, seq 감소는 이벤트 없이 상태만",
      events(dev), [("motion", "inactive", False), ("sound", "not detected", False)])
check("seq 기준 새로 잡음", (dev.fields.seq_motion, dev.fields.seq_sound), (0, 0))
responses.append(status())
poll(dev)
check("camera_ok true가 되면 닫힘", events(dev), [("contact", "closed", False)])
responses.append(status(camera_ok=None))
poll(dev)
check("정상 중 camera_ok null → 닫힘 유지", events(dev), [])
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1))
poll(dev)
events(dev)  # 아래 시험의 기준 상태로 되돌림

# 영상통화 허용 동기화
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1, call_enabled=True))
poll(dev)
check("call_enabled=true → 스위치 켜짐(REL-03)", events(dev), [("switch", "on", False)])

# 스위치 명령 성공
requests.clear()
responses.extend(for_post((True, 200, json.dumps({"enabled": False}))))
cmd(dev, "switch", "off")
check("off 명령 → off(state_change)", events(dev), [("switch", "off", True)])
r = requests[-1]
check("POST 요청 모양: 서명·nonce 헤더, 토큰은 보내지 않음",
      (r["url"], r["method"], r["body"], "X-Hub-Token" in r["headers"], len(r["headers"]["X-Hub-Nonce"]), r.get("sig_ok"),
       r["headers"]["Content-Type"], r["headers"]["Content-Length"]),
      ("http://10.0.0.2:8080/hub/call-enable", "POST", '{"enabled":false}', False, 32, True, "application/json", "17"))
check("토큰이 URL·헤더 값에 없음", "tok" in r["url"] or "tok" in "".join(r["headers"].values()), False)

# 첫 시도 실패, 재시도 성공
responses.extend(for_post((False, "timeout", None), (True, 200, json.dumps({"enabled": True}))))
g.SLEEPS = 0
cmd(dev, "switch", "on")
check("재시도 성공 → on", (events(dev), g.SLEEPS), ([("switch", "on", True)], 1))

# 두 번 다 실패 → 되돌림
responses.extend(for_post((True, 500, "x"), (True, 500, "x")))
requests.clear()
cmd(dev, "switch", "off")
check("2회 실패 → 이전(on)으로 되돌림, POST 2번", (events(dev), [q["method"] for q in requests if q["method"] == "POST"]),
      ([("switch", "on", True)], ["POST", "POST"]))

# 401
logs.clear()
responses.extend(for_post((True, 401, ""), (True, 401, "")))
cmd(dev, "switch", "off")
check("401 → 되돌림 + 토큰·서명 확인 로그", (events(dev), any("토큰·서명 확인" in m for _, m in logs)),
      ([("switch", "on", True)], True))
check("로그에 토큰 값 없음", any("tok" in m.replace("토큰", "") for _, m in logs), False)

# 토큰 없음
dev2 = mkdev(hubToken="  ")
T.lifecycle_handlers.added(D, dev2); events(dev2)
requests.clear()
cmd(dev2, "switch", "on")
check("토큰 없음 → 요청 없이 되돌림", (events(dev2), len(requests)), ([("switch", "off", True)], 0))

# 응답에 enabled 없음
responses.extend(for_post((True, 200, "{}"), (True, 200, "{}")))
cmd(dev, "switch", "off")
check("enabled 없는 응답 → 실패로 보고 되돌림", events(dev), [("switch", "on", True)])

# 영상통화 허용 1분 자동 꺼짐
def expiry_timers(d):
    return [t for t in d.timers.values() if t.name == "homecam-call-expiry" and not t.cancelled]

def fire_expiry(d):
    ts = expiry_timers(d)
    assert len(ts) == 1, ts
    ts[0].cancelled = True  # 1회성 타이머: 실행되면 끝남
    ts[0].fn()

ON = dict(motion="active", motion_seq=1, sound="detected", sound_seq=1)
responses.extend(for_post((True, 200, json.dumps({"enabled": True, "call_allow_remaining_s": 60}))))
cmd(dev, "switch", "on")
check("켜기 → on, 61초 뒤 만료 조회 타이머 1개", (events(dev), [t.delay for t in expiry_timers(dev)]),
      ([("switch", "on", True)], [61]))
responses.append(status(**ON, call_enabled=True, call_allow_remaining_s=59))
poll(dev)
check("조회 남은 시간이 예정과 맞음 → 타이머 그대로", [t.delay for t in expiry_timers(dev)], [61])
responses.append(status(**ON, call_enabled=True, call_allow_remaining_s=30))
poll(dev)
check("남은 시간이 예정과 다름 → 31초로 다시 잡음", [t.delay for t in expiry_timers(dev)], [31])
responses.extend(for_post((True, 200, json.dumps({"enabled": True, "call_allow_remaining_s": 60}))))
cmd(dev, "switch", "on")
check("켜진 상태에서 다시 켜기(연장) → POST, 타이머 61초로 새로", (events(dev), requests[-1]["body"], [t.delay for t in expiry_timers(dev)]),
      ([("switch", "on", True)], '{"enabled":true}', [61]))
responses.append(status(**ON, call_enabled=False, call_allow_remaining_s=0))
fire_expiry(dev)
check("만료 조회 → RPi가 끔 → off, 타이머 없음", (events(dev), expiry_timers(dev)), ([("switch", "off", False)], []))

responses.extend(for_post((True, 200, json.dumps({"enabled": True}))))
cmd(dev, "switch", "on")
check("응답에 남은 시간 없음 → 기본 60초 가정", (events(dev), [t.delay for t in expiry_timers(dev)]), ([("switch", "on", True)], [61]))
responses.append(status(**ON, call_enabled=True, call_allow_remaining_s=0))
fire_expiry(dev)
check("만료 조회 때 RPi가 아직 켬(시계 차이) → on 유지, 1초 뒤 다시", (events(dev), [t.delay for t in expiry_timers(dev)]), ([], [1]))
responses.extend(for_post((True, 200, json.dumps({"enabled": False, "call_allow_remaining_s": 0}))))
cmd(dev, "switch", "off")
check("끄기 → 타이머 취소", (events(dev), expiry_timers(dev)), ([("switch", "off", True)], []))

# 허브 재시작 중 만료: 저장된 스위치는 on, 타이머는 사라짐 → 첫 조회에서 RPi 값(off)에 맞춤
dev5 = mkdev()
dev5.fields.sent_switch = "on"
T.lifecycle_handlers.init(D, dev5)
responses.append(status(call_enabled=False, call_allow_remaining_s=0))
[t for t in dev5.timers.values() if t.name == "homecam-first-poll"][0].fn()
check("허브 재시작 중 만료 → 첫 조회에서 off", [e for e in events(dev5) if e[0] == "switch"], [("switch", "off", False)])
dev6 = mkdev()
dev6.fields.sent_switch = "on"
T.lifecycle_handlers.init(D, dev6)
responses.append(status(call_enabled=True, call_allow_remaining_s=20))
[t for t in dev6.timers.values() if t.name == "homecam-first-poll"][0].fn()
check("허브 재시작 뒤 아직 허용 중 → 남은 20초로 타이머", [t.delay for t in expiry_timers(dev6)], [21])

# 아래 시험의 기준 상태(스위치 on)로 되돌림
responses.append(status(**ON, call_enabled=True))
poll(dev)
events(dev)

# 새로고침
responses.append(status(motion="active", motion_seq=1, sound="detected", sound_seq=1, call_enabled=True))
cmd(dev, "refresh", "refresh")
check("새로고침 → 모두 다시 보냄", sorted(events(dev)),
      sorted([("contact", "closed", False), ("motion", "active", False), ("sound", "detected", False), ("switch", "on", False)]))
cmd(dev, "refresh", "refresh")
check("새로고침 연타 → 건너뜀", events(dev), [])

# 주소 설정
dev3 = mkdev(rpiAddress="")
T.lifecycle_handlers.init(D, dev3)
requests.clear()
poll(dev3); poll(dev3); poll(dev3)
check("주소 없음 → 요청 없음, 열림 아님", (len(requests), events(dev3)), (0, []))
dev4 = mkdev(rpiAddress=" http://10.0.0.3:8080/ ", pollSeconds=1)
T.lifecycle_handlers.init(D, dev4)
responses.append(status())
poll(dev4)
check("주소 정리 + 주기 하한 3초", (requests[-1]["url"], [t.interval for t in dev4.timers.values() if t.interval][0]),
      ("http://10.0.0.3:8080/hub/status", 3))

# 설정 변경 → 타이머 다시
old = lua.table_from({"preferences": lua.table_from({"rpiAddress": "10.0.0.3:8080", "pollSeconds": 1})})
dev4.preferences.pollSeconds = 10
T.lifecycle_handlers.infoChanged(D, dev4, None, lua.table_from({"old_st_store": old}))
live = [t.interval for t in dev4.timers.values() if t.interval and not t.cancelled]
check("주기 변경 → 새 타이머 10초", live, [10])

# 응답 크기 상한과 필드 검사 (SECR-08)
dev5 = mkdev()
T.lifecycle_handlers.added(D, dev5)
T.lifecycle_handlers.init(D, dev5)
events(dev5)
responses.append(status())
poll(dev5)
events(dev5)

def warns(text):
    return [m for lv, m in logs if lv == "warn" and text in m]

logs.clear()
responses.append(status(pad="x" * 10000))
poll(dev5)
check("16KB 안의 응답(모르는 필드 포함) → 받음", (dev5.fields.fails, events(dev5)), (0, []))
responses.append(status(motion="active", motion_seq=1, pad="x" * 20000))
poll(dev5)
check("16KB 넘는 응답 → 버림, 실패 1회, 이벤트 없음",
      (dev5.fields.fails, events(dev5), len(warns("응답이 너무 커서 버림(16384바이트 초과)"))), (1, [], 1))
responses.append(status())
poll(dev5)
events(dev5)

bad_cases = [
    ("motion", {"motion": "moving"}),
    ("motion_seq", {"motion_seq": -1}),
    ("motion_seq", {"motion_seq": 1.5}),
    ("motion_seq", {"motion_seq": "3"}),
    ("sound", {"sound": 1}),
    ("sound_seq", {"sound_seq": 2 ** 40}),
    ("call_enabled", {"call_enabled": "true"}),
    ("call_allow_remaining_s", {"call_allow_remaining_s": -5}),
    ("camera_ok", {"camera_ok": "yes"}),
]
got = []
for field, kw in bad_cases:
    logs.clear()
    kw = dict(kw)
    if field != "motion":
        kw.setdefault("motion", "active")  # 검사가 없으면 감지 이벤트가 나갈 값
    kw.setdefault("motion_seq", 9) if field != "motion_seq" else None
    responses.append(status(**kw))
    poll(dev5)
    evs = [e for e in events(dev5) if e[0] != "contact"]
    got.append((field, dev5.fields.fails, len(warns("응답 값 오류: " + field)), evs))
    responses.append(status())  # 실패 횟수를 되돌려 다음 경우의 로그도 보이게(3회 넘으면 로그를 줄임)
    poll(dev5)
    events(dev5)
check("형식·범위가 틀린 필드 → 응답을 버리고(실패 1회) 필드 이름만 로그", got, [(f, 1, 1, []) for f, _ in bad_cases])
for _ in range(3):
    responses.append(status(motion="moving"))
    poll(dev5)
check("틀린 응답이 3회 이어짐 → 연결 이상 열림", events(dev5), [("contact", "open", False)])
responses.append(status(camera_ok=None, motion=None, motion_seq=None))
poll(dev5)
check("null 필드는 통과(값 없음), 조회 성공으로 셈", dev5.fields.fails, 0)
responses.append(status())
poll(dev5)
check("정상 응답 → 닫힘", events(dev5), [("contact", "closed", False)])

responses.extend(for_post((True, 200, '{"ok":true,"enabled":true,"call_allow_remaining_s":"60"}')))
logs.clear()
cmd(dev5, "switch", "on")
exp = [t.delay for t in dev5.timers.values() if t.name == "homecam-call-expiry" and not t.cancelled]
check("POST 응답 남은 시간 형식 오류 → on, 기본 60초로 만료 조회, 경고",
      (events(dev5), exp, len(warns("call_allow_remaining_s 형식 오류"))), ([("switch", "on", True)], [61], 1))

# 서명과 재전송 방지 (IFH 서명, SECR-08)
from stub_env import sign, HUB_KEY
dev7 = mkdev()
T.lifecycle_handlers.added(D, dev7)
T.lifecycle_handlers.init(D, dev7)
events(dev7)
requests.clear()
responses.append(status()); poll(dev7)
responses.append(status()); poll(dev7)
n1, n2 = (q["headers"]["X-Hub-Nonce"] for q in requests[-2:])
check("조회: 32자 hex nonce를 매번 새로, 토큰은 보내지 않음",
      (len(n1), all(c in "0123456789abcdef" for c in n1), n1 != n2, "X-Hub-Token" in requests[-1]["headers"]),
      (32, True, True, False))
events(dev7)

def last_warn():
    w = [m for lv, m in logs if lv == "warn"]
    return w[-1] if w else None

logs.clear()
responses.append(status(motion="active", motion_seq=1, _sig="none"))
poll(dev7)
check("서명 없는 응답 → 버림(실패 1회), 이벤트 없음", (dev7.fields.fails, events(dev7), "서명 없음" in last_warn()), (1, [], True))
responses.append(status(motion="active", motion_seq=1, _sig="bad"))
poll(dev7)
check("틀린 서명 → 버림(실패 2회)", (dev7.fields.fails, events(dev7), "서명 불일치" in last_warn()), (2, [], True))
responses.append(status())
poll(dev7)
events(dev7)

# 재전송: 지난 조회의 진짜 응답(본문+서명)을 그대로 다시 보냄 → 이번 nonce와 맞지 않아 버림
old = status(motion="active", motion_seq=1)
responses.append(old)
poll(dev7)
old_sig = sign(HUB_KEY["value"], "GET", "/hub/status", requests[-1]["headers"]["X-Hub-Nonce"], old[2])
check("진짜 응답 → 받음", events(dev7), [("motion", "active", True)])
responses.append((True, 200, old[2], {"sig": old_sig}))
logs.clear()
poll(dev7)
check("녹화한 옛 응답 재전송 → 버림, 이벤트 없음", (dev7.fields.fails, events(dev7), "서명 불일치" in last_warn()), (1, [], True))
responses.append(status(motion="active", motion_seq=1))
poll(dev7)
events(dev7)

# 토큰이 RPi와 다름 → 조회 서명이 맞지 않음
dev8 = mkdev(hubToken="wrong")
T.lifecycle_handlers.added(D, dev8); T.lifecycle_handlers.init(D, dev8); events(dev8)
for _ in range(3):
    responses.append(status())
    poll(dev8)
check("기기 토큰이 RPi와 다름 → 조회 3회 실패, 연결 이상 열림", (dev8.fields.fails, events(dev8)), (3, [("contact", "open", False)]))
dev9 = mkdev(hubToken="")
T.lifecycle_handlers.added(D, dev9); T.lifecycle_handlers.init(D, dev9); events(dev9)
requests.clear(); logs.clear()
poll(dev9)
check("토큰 설정 없음 → 요청 없이 조회 실패", (len(requests), dev9.fields.fails, "허브 토큰 설정 없음" in last_warn()), (0, 1, True))

responses.append(status(nonce="xyz"))
poll(dev7)
check("nonce 형식 오류 → 응답 값 오류: nonce", "응답 값 오류: nonce" in last_warn(), True)
responses.append(status(motion="active", motion_seq=1))
poll(dev7)
events(dev7)

# 쓰기: 마지막 조회의 RPi nonce를 쓴다(추가 조회 없음)
srv = "ab" * 16
responses.append(status(motion="active", motion_seq=1, nonce=srv))
poll(dev7)
requests.clear()
responses.extend(for_post((True, 200, json.dumps({"enabled": True, "call_allow_remaining_s": 60}))))
cmd(dev7, "switch", "on")
check("쓰기: 마지막 조회의 RPi nonce로 서명, 추가 조회 없음",
      ([(q["method"], q["headers"].get("X-Hub-Nonce")) for q in requests], requests[-1].get("sig_ok"), events(dev7)),
      ([("POST", srv)], True, [("switch", "on", True)]))
requests.clear()
responses.extend(for_post((True, 200, json.dumps({"enabled": False, "call_allow_remaining_s": 0}))))
cmd(dev7, "switch", "off")
check("바로 다음 쓰기: nonce는 1회용 → 먼저 조회해 새 nonce를 받음",
      ([q["method"] for q in requests], requests[-1]["headers"]["X-Hub-Nonce"] != srv, requests[-1].get("sig_ok"), events(dev7)),
      (["GET", "POST"], True, True, [("switch", "off", True)]))
responses.append(status(motion="active", motion_seq=1, nonce=srv))
poll(dev7)
dev7.fields.srv_nonce_at = dev7.fields.srv_nonce_at - 61
requests.clear()
responses.extend(for_post((True, 200, json.dumps({"enabled": False}))))
cmd(dev7, "switch", "off")
check("마지막 조회 nonce가 60초 넘음 → 먼저 조회", [q["method"] for q in requests], ["GET", "POST"])
events(dev7)

logs.clear()
responses.extend(for_post((True, 200, json.dumps({"enabled": True}), {"sig": "bad"}),
                          (True, 200, json.dumps({"enabled": True}), {"sig": "none"})))
cmd(dev7, "switch", "on")
check("쓰기 응답 서명이 틀림·없음 → 2회 실패, off로 되돌림", (events(dev7), sum("서명" in m for lv, m in logs if lv == "warn")),
      ([("switch", "off", True)], 2))

# persist 확인
check("보낸 값·seq persist", all(dev.persisted[k] for k in ["sent_motion", "sent_switch", "seq_motion", "sent_contact"]), True)

print("\n실패:", failures if failures else "없음")
sys.exit(1 if failures else 0)
