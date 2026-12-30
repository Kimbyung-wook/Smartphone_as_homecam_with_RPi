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
check("init: 상태 읽기 작업 시작, 1초 뒤 첫 조회", (dev.fields.lp_task.name, g.SLEPT[len(g.SLEPT)]), ("homecam-poll", 1))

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
poll(dev5)
check("허브 재시작 중 만료 → 첫 조회에서 off", [e for e in events(dev5) if e[0] == "switch"], [("switch", "off", False)])
dev6 = mkdev()
dev6.fields.sent_switch = "on"
T.lifecycle_handlers.init(D, dev6)
responses.append(status(call_enabled=True, call_allow_remaining_s=20))
poll(dev6)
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
check("주소 없음 → 요청 없음, 연결 이상 열림(한 번), 경고 한 번", (len(requests), events(dev3), len([m for lv, m in logs if lv == "warn" and "RPi 주소 설정이 비었거나" in m])),
      (0, [("contact", "open", False)], 1))
dev3b = mkdev(rpiAddress="")
T.lifecycle_handlers.added(D, dev3b)
check("새로 만든 기기, 주소 없음 → 처음부터 열림", events(dev3b)[0], ("contact", "open", False))
dev3.preferences.rpiAddress = "10.0.0.2:8080"
T.lifecycle_handlers.infoChanged(D, dev3, None, lua.table_from({"old_st_store": lua.table_from({"preferences": lua.table_from({"rpiAddress": "", "pollSeconds": 5, "hubToken": "tok"})})}))
responses.append(status()); poll(dev3)
check("주소를 넣고 조회 성공 → 닫힘", events(dev3)[0], ("contact", "closed", False))
dev4 = mkdev(rpiAddress=" http://10.0.0.3:8080/ ", pollSeconds=1)
T.lifecycle_handlers.init(D, dev4)
responses.append(status())
poll(dev4)
check("주소 정리 + 주기 하한 3초(대기 미지원 RPi → 3초 뒤 다음 조회)", (requests[-1]["url"], g.SLEPT[len(g.SLEPT)]),
      ("http://10.0.0.3:8080/hub/status", 3))

# 설정 변경 → 타이머 다시
old = lua.table_from({"preferences": lua.table_from({"rpiAddress": "10.0.0.3:8080", "pollSeconds": 1})})
dev4.preferences.pollSeconds = 10
old_task = dev4.fields.lp_task
T.lifecycle_handlers.infoChanged(D, dev4, None, lua.table_from({"old_st_store": old}))
responses.append(status()); poll(dev4)
check("주기 변경 → 새 작업, 10초 간격", (old_task != dev4.fields.lp_task, g.SLEPT[len(g.SLEPT)]), (True, 10))
_n = len(requests)
_r = lua.eval("function(t) return coroutine.resume(t.co) end")(old_task)
check("옛 작업은 깨어나면 요청 없이 끝남", (_r, len(requests), lua.eval("coroutine.status")(old_task.co)), (True, _n, "dead"))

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

# ---------------------------------------------------------------------------
# 카메라 기기 (ST-04): rtsp.cams[]로 만들기, startStream 주소, 검사(SECR-08), 암호 가림
# ---------------------------------------------------------------------------
PW = "Abcd-1234._~xyz"
def rtsp(enabled=True, port=8554, cams=("cam1", "cam2", "cam3"), **extra):
    # RPi 최종 모양: {enabled, port(꺼지면 0), cams[{id, name, ok}]}. path는 없다
    d = {"enabled": enabled, "port": port if enabled else 0,
         "cams": [{"id": c, "name": "Tp%d" % (22 - 2 * i), "ok": True} for i, c in enumerate(cams)]}
    d.update(extra)
    return d

def created_cams():
    return [(c.device_network_id, c.profile, c.label, c.type) for c in D.created.values()
            if c.device_network_id.startswith("homecam-cam-")]

def secret_in_logs():
    return any(PW in m for _, m in logs)

D.created = lua.table()
par = mkdev(rpiAddress="10.0.0.2:8081", rtspPassword=PW)
set_devices(par)
T.lifecycle_handlers.init(D, par)
logs.clear()
responses.append(status())
poll(par)
check("카메라: rtsp 없는 RPi → 카메라 기기 안 만듦, 경고 없음",
      (created_cams(), [m for lv, m in logs if lv == "warn"]), ([], []))

logs.clear()
responses.append(status(rtsp=rtsp(enabled=False)))
poll(par)
check("카메라: rtsp.enabled=false, port 0 → 안 만듦, 경고 없음",
      (created_cams(), [m for lv, m in logs if lv == "warn"]), ([], []))
c = rtsp(enabled=False); c["port"] = None
responses.append(status(rtsp=c)); poll(par)
check("카메라: 꺼짐 + port null도 받음(옛 RPi)", par.fields.rtsp_bad, None)

responses.append(status(rtsp=rtsp()))
poll(par)
check("카메라: 켜짐 + cams 3개 → 공기계마다 LAN 기기 하나, 이름은 공기계 이름",
      created_cams(),
      [("homecam-cam-cam1", "homecam-camera.v1", "홈캠 Tp22", "LAN"),
       ("homecam-cam-cam2", "homecam-camera.v1", "홈캠 Tp20", "LAN"),
       ("homecam-cam-cam3", "homecam-camera.v1", "홈캠 Tp18", "LAN")])
check("카메라: 만든 id는 persist로 기억", bool(par.persisted.cams_known), True)
responses.append(status(rtsp=rtsp()))
poll(par)
check("카메라: 기기가 아직 안 붙은 채로 다음 조회 → 다시 요청하지 않음", len(created_cams()), 3)

cam1, cam2, cam3 = mkcam("cam1"), mkcam("cam2"), mkcam("cam3")
set_devices(par, cam1, cam2, cam3)
T.lifecycle_handlers.added(D, cam1)
check("카메라 added → 빈 주소 하나", streams(cam1), [("", "", False)])
nt = len(cam1.timers)
T.lifecycle_handlers.init(D, cam1)
check("카메라 init → 조회 타이머 없음", len(cam1.timers), nt)

def start(cam):
    logs.clear()
    T.capability_handlers.videoStream.startStream(D, cam, None)
    return streams(cam)
def stop(cam):
    T.capability_handlers.videoStream.stopStream(D, cam, None)
    return streams(cam)

requests.clear()
check("startStream → InHomeURL=rtsp://homecam:<암호>@<RPi 호스트>:8554/cam1, 밖 주소 빈 값, 기록에 안 보임",
      start(cam1), [("rtsp://homecam:%s@10.0.0.2:8554/cam1" % PW, "", False)])
check("startStream: 최근 조회 값을 써서 추가 요청 없음", requests, [])
check("startStream 로그: 암호 없음, 가린 주소", (secret_in_logs(), any("rtsp://***@10.0.0.2:8554/cam1" in m for _, m in logs)), (False, True))
check("stopStream → 빈 주소", stop(cam1), [("", "", False)])

par.preferences.rtspUser = " viewer.1 "
check("rtspUser 설정(앞뒤 공백 무시)", start(cam2)[0][0], "rtsp://viewer.1:%s@10.0.0.2:8554/cam2" % PW)
for bad_user in ["a b", "x" * 33, "us@er"]:
    par.preferences.rtspUser = bad_user
    check("rtspUser 형식 오류(%r) → 빈 주소" % bad_user, start(cam2), [("", "", False)])
par.preferences.rtspUser = ""
check("rtspUser 비움 → homecam", start(cam2)[0][0].startswith("rtsp://homecam:"), True)

for bad_pw, why in [(None, "RTSP 암호 설정 없음"), ("", "RTSP 암호 설정 없음"), ("short-12", "형식 오류"),
                    ("x" * 65, "형식 오류"), ("has space 12345", "형식 오류"), ("pw@with:at/12345", "형식 오류")]:
    par.preferences.rtspPassword = bad_pw
    got = start(cam1)
    check("암호 %r → 빈 주소, 까닭 로그, 암호는 로그에 없음" % (bad_pw if bad_pw is None else bad_pw[:12],),
          (got, any(why in m for lv, m in logs if lv == "warn"), bad_pw is not None and bad_pw != "" and any(bad_pw in m for _, m in logs)),
          ([("", "", False)], True, False))
par.preferences.rtspPassword = PW

par.preferences.rpiAddress = "http://10.0.0.2"
check("RPi 주소에 포트가 없어도 호스트만 씀", start(cam1)[0][0], "rtsp://homecam:%s@10.0.0.2:8554/cam1" % PW)
par.preferences.rpiAddress = "10.0.0.2:8081"

cam9 = mkcam("cam9")
set_devices(par, cam1, cam2, cam3, cam9)
got = start(cam9)
check("RPi 목록에 없는 카메라 → 빈 주소", (got, any("없는 카메라" in m for _, m in logs)), ([("", "", False)], True))

# ok=false(공기계 끊김)여도 주소는 낸다(막는 것은 RPi 503)
c = rtsp(); c["cams"][0]["ok"] = False
responses.append(status(rtsp=c)); poll(par)
check("ok=false여도 주소를 냄", start(cam1)[0][0].endswith("/cam1"), True)

# 포트가 8554.0처럼 실수로 와도 정수로 씀
responses.append(status(rtsp=rtsp(port=8554.0))); poll(par)
check("port 8554.0 → :8554", start(cam1)[0][0], "rtsp://homecam:%s@10.0.0.2:8554/cam1" % PW)

# 주소를 낸 카메라는 RTSP가 꺼지거나 목록에서 빠지면 다음 조회 때 빈 값으로 지운다
streams(cam2)
responses.append(status(rtsp=rtsp(cams=("cam2", "cam3")))); poll(par)
check("목록에서 빠진 카메라(cam1, 주소 냄) → 빈 값으로 지움 / 안 낸 카메라는 그대로",
      (streams(cam1), streams(cam2)), ([("", "", False)], []))
responses.append(status(rtsp=rtsp())); poll(par)
start(cam1); start(cam2)
responses.append(status(rtsp=rtsp(enabled=False))); poll(par)
check("RTSP 꺼짐 → 주소 낸 카메라 모두 빈 값", (streams(cam1), streams(cam2), streams(cam3)),
      ([("", "", False)], [("", "", False)], []))
check("RTSP 꺼짐 → startStream 빈 주소, 까닭", (start(cam1), any("꺼져" in m for _, m in logs)), ([("", "", False)], True))
check("꺼진 뒤 다음 조회: 이미 지웠으면 다시 보내지 않음", (responses.append(status(rtsp=rtsp(enabled=False))), poll(par), streams(cam1))[2], [])

# rtsp 값 검사: 틀리면 rtsp만 버리고 감지는 반영
def bad_case(label, r, field):
    responses.append(status(rtsp=rtsp())); poll(par); events(par)
    start(cam1)
    logs.clear()
    responses.append(status(motion="active", motion_seq=par.fields.seq_motion + 1, rtsp=r)); poll(par)
    warned = [m for lv, m in logs if lv == "warn"]
    got = (any(e[0] == "motion" and e[1] == "active" for e in events(par)), streams(cam1),
           any(("응답 값 오류: " + field) in m for m in warned))
    check("rtsp 검사: %s → 감지는 반영, 주소 지움, 필드 이름 로그" % label, got, (True, [("", "", False)], True))
    got2 = start(cam1)
    check("rtsp 검사: %s → startStream 빈 주소" % label, (got2, any(("값 오류: " + field) in m for _, m in logs)), ([("", "", False)], True))

bad_case("rtsp가 문자열", "on", "rtsp")
bad_case("enabled 없음", {"port": 8554, "cams": []}, "rtsp.enabled")
bad_case("port 0", rtsp(port=0), "rtsp.port")
bad_case("port 문자열", rtsp(port="8554"), "rtsp.port")
bad_case("켜졌는데 port 없음", rtsp(port=None), "rtsp.port")
bad_case("cams가 객체", rtsp(cams=()) | {"cams": {"cam1": {}}}, "rtsp.cams")
bad_case("cams 9개", rtsp(cams=tuple("c%d" % i for i in range(9))), "rtsp.cams")
bad_case("cams 원소가 문자열", rtsp(cams=()) | {"cams": ["cam1"]}, "rtsp.cams[1]")
bad_case("id 대문자", rtsp(cams=("Cam1",)), "rtsp.cams[1].id")
bad_case("id 17자", rtsp(cams=("a" * 17,)), "rtsp.cams[1].id")
bad_case("id에 /", rtsp(cams=("../x",)), "rtsp.cams[1].id")
bad_case("id 중복", rtsp(cams=("cam1", "cam1")), "rtsp.cams[2].id")
c = rtsp(); c["cams"][1]["path"] = "/cam1"
bad_case("path가 있는데 id와 다름", c, "rtsp.cams[2].path")
c = rtsp(); c["cams"][1]["path"] = "/cam2"
responses.append(status(rtsp=c)); poll(par)
check("path가 있고 \"/\" .. id와 같으면 받음", par.fields.rtsp_bad, None)
c = rtsp(); c["cams"][0]["ok"] = "yes"
bad_case("ok 문자열", c, "rtsp.cams[1].ok")

responses.append(status(rtsp=rtsp())); poll(par)
logs.clear()
for _ in range(3):
    responses.append(status(rtsp=rtsp(port=0))); poll(par)
check("같은 rtsp 오류가 이어지면 경고는 한 번", sum("rtsp.port" in m for lv, m in logs if lv == "warn"), 1)

# 서명이 틀린 응답은 rtsp까지 통째로 버린다
D.created = lua.table()
set_devices(par, cam1, cam2, cam3)
allow = par.fields.cams_known
responses.append(status(rtsp=rtsp(cams=("cam4",)), _sig="bad")); poll(par)
check("서명 틀린 응답의 cams로는 기기를 만들지 않음", created_cams(), [])

# name이 틀리면 id로 이름을 짓고, 기기는 만든다
c = rtsp(cams=("cam4", "cam5", "cam6", "cam7"))
c["cams"][0]["name"] = "가" * 30
c["cams"][1]["name"] = "a\nb"
c["cams"][2]["name"] = 7
c["cams"][3]["name"] = ""
responses.append(status(rtsp=c)); poll(par)
check("name 64바이트 초과·제어 문자·숫자·빈 값 → '홈캠 <id>'",
      [x[2] for x in created_cams()], ["홈캠 cam4", "홈캠 cam5", "홈캠 cam6", "홈캠 cam7"])

# 사용자가 지운 카메라: 다시 만들지 않음 → 홈캠 기기 새로 고침 때 다시 만듦
D.created = lua.table()
set_devices(par, cam1, cam2)   # cam3을 지움
T.lifecycle_handlers.removed(D, cam3)
responses.append(status(rtsp=rtsp())); poll(par)
check("사용자가 지운 cam3 → 다음 조회에서 다시 만들지 않음", created_cams(), [])
requests.clear()
T.capability_handlers.refresh.refresh(D, cam1, None)
check("카메라 기기 새로 고침은 무시(요청 없음)", requests, [])
par.fields.force_at = None
responses.append(status(rtsp=rtsp()))
cmd(par, "refresh", "refresh")
check("홈캠 기기 새로 고침 → 지운 cam3 다시 만듦(cam1·cam2는 그대로)", [x[0] for x in created_cams()], ["homecam-cam-cam3"])
events(par)

# 주변 기기 검색: 홈캠 기기가 있으면 마지막 조회 값으로 지운 카메라를 다시 만든다
D.created = lua.table()
set_devices(par, cam1, cam3)   # cam2를 지움
responses.append(status(rtsp=rtsp())); poll(par)
check("cam2 지움 → 조회로는 안 만듦", created_cams(), [])
T.discovery(D, None, None)
check("주변 기기 검색 → 홈캠 기기는 그대로, cam2 다시 만듦",
      ([c.device_network_id for c in D.created.values()]), ["homecam-cam-cam2"])
set_devices(par, cam1, cam2, cam3)

# 조회 값이 오래됐으면 startStream 때 먼저 읽는다
par.fields.rtsp_at = par.fields.rtsp_at - 11
requests.clear()
responses.append(status(rtsp=rtsp()))
got = start(cam1)
check("마지막 조회가 조회 주기×2보다 오래됨 → 먼저 읽고 주소를 냄",
      ([q["method"] for q in requests], got[0][0].endswith("/cam1")), (["GET"], True))
par.fields.rtsp_at = par.fields.rtsp_at - 11
requests.clear()
got = start(cam1)   # 응답 없음(timeout)
check("오래됐는데 읽기 실패 → 빈 주소, 까닭", (got, any("읽지 못함" in m for _, m in logs)), ([("", "", False)], True))

set_devices(cam1)
check("홈캠 기기가 없음 → 빈 주소", (start(cam1), any("홈캠 기기 없음" in m for _, m in logs)), ([("", "", False)], True))
set_devices(par, cam1, cam2, cam3)

# RTS-10: 주소 이벤트를 내다 오류가 나면(오류 메시지에 값이 섞여도) 로그에는 고정 문구만, 빈 주소를 냄
camx = mkcam("cam1")
set_devices(par, camx)
lua.execute('''
  function make_failing(dev)
    local orig = dev.emit_event
    function dev:emit_event(e)
      if e.value.InHomeURL ~= "" then error("emit 실패: " .. e.value.InHomeURL) end
      return orig(self, e)
    end
  end
''')
g.make_failing(camx)
responses.append(status(rtsp=rtsp())); poll(par)
got = start(camx)
check("RTS-10: 주소 이벤트 오류 → 빈 주소, 로그에 암호 없음, 고정 문구",
      (got, any(PW in m for _, m in logs), any("주소 이벤트를 내지 못해" in m for lv, m in logs if lv == "error")),
      ([("", "", False)], False, True))
set_devices(par, cam1, cam2, cam3)
check("카메라 시험 전체: 로그에 RTSP 암호 없음", any(PW in m for _, m in logs), False)

# 기다리는 조회 (RPi가 tag·wait_s를 주면 감지가 바뀔 때까지 잡힌 요청으로 읽음)
print("\n# 기다리는 조회")
TA, TB, TC = "a" * 16, "b" * 16, "c" * 16
def lp(tag, **kw):
    kw.setdefault("wait_s", 5)
    return status(tag=tag, **kw)
def fail(elapsed=0, why="timeout"):
    return (False, why, "", {"elapsed": elapsed})
def contact_of(d):
    return [e for e in events(d) if e[0] == "contact"]
def last_url():
    return requests[-1]["url"]

lpd = mkdev()
set_devices(lpd)
T.lifecycle_handlers.added(D, lpd)
T.lifecycle_handlers.init(D, lpd)
events(lpd)
requests.clear()
responses.append(lp(TA, wait_s=0))
d1 = poll(lpd)
check("첫 조회: 기다리지 않음(쿼리 없음, 제한 5초), 지원 RPi → 1초 뒤 다음", (last_url(), g.LAST_TIMEOUT, d1),
      ("http://10.0.0.2:8080/hub/status", 5, 1))
responses.append(lp(TB, motion="active", motion_seq=1, _elapsed=0.3))
d2 = poll(lpd)
check("다음 조회: wait=조회 주기·since=tag, 소켓 제한 = 기다림 + 5초", (last_url(), g.LAST_TIMEOUT),
      ("http://10.0.0.2:8080/hub/status?wait=5&since=" + TA, 10))
check("바뀜 응답 → 감지 이벤트, 시작 간격 1초를 채우는 만큼만 쉼", (events(lpd), round(d2, 3)), ([("motion", "active", True)], 0.7))
check("쿼리가 붙어도 응답 서명 검증(경로만 서명) 통과", lpd.fields.fails, 0)
check("기다리는 요청은 쿼리까지 서명(X-Hub-Sig), 첫 조회는 서명 없음",
      (requests[-1].get("sig_ok"), "X-Hub-Sig" in requests[-2]["headers"]), (True, False))
responses.append(lp(TB, motion="active", motion_seq=1, _elapsed=5))
responses.append(lp(TC, motion="inactive", motion_seq=1, _elapsed=2))
n0 = len(requests)
d3 = poll(lpd)
# 바뀜 응답 뒤(이미 2초 걸림)에도 쉬지 않고 세 번째를 건다 → 가짜 응답이 없어 바로 실패, 조회 주기만큼 쉼
check("바뀐 것 없이 기다린 끝에 답 → 바로 다시 걸고, 다음 바뀜까지 받음", (len(requests) - n0, events(lpd), round(d3, 3)),
      (3, [("motion", "inactive", False)], 5))
check("(이어서) 응답 없는 요청은 실패로 셈", lpd.fields.fails, 1)

lpd.fields.fails = 0
responses.append(lp(TA, wait_s=0)); poll(lpd); events(lpd)
responses.append(lp(TA, _elapsed=0.1))
d4 = poll(lpd)
check("바뀐 것 없는데 바로 온 답(대기를 안 하는 RPi) → 조회 주기 간격", round(d4, 3), 4.9)
responses.append(lp(TB, sound="detected", sound_seq=1, _elapsed=0.05))
d5 = poll(lpd)
responses.append(lp(TC, sound="not detected", sound_seq=1, _elapsed=0.05))
d6 = poll(lpd)
check("바뀜 응답이 연달아 바로 와도 시작 간격 1초 이상", (round(d5, 2), round(d6, 2)), (0.95, 0.95))
events(lpd)
logs.clear()
got = []
for _ in range(2):
    responses.append(lp(TC, wait_s=0, wait_result="busy"))
    got.append(poll(lpd))
check("RPi가 기다리기를 거절(wait_s 0, busy) → 조회 주기 간격, 경고는 한 번",
      (got, len(warns("기다리는 조회를 받지 않음(busy)"))), ([5, 5], 1))
responses.append(lp(TC, wait_s=0, wait_result="x\ny"))
poll(lpd)
check("거절 까닭의 이상한 글자는 가려서 로그", len(warns("받지 않음(x?y)")), 1)

# 실패와 연결 이상: 잡힌 요청 중 RPi가 꺼짐 → 시간 초과(10초) 뒤 바로 짧은 조회, 이후 예전처럼 주기마다
t0 = g.FAKE_NOW
responses.append(fail(elapsed=10))
responses.append(fail(elapsed=5))
f1 = poll(lpd)
# 실패 2회째(제한 시간 5초를 다 씀) 뒤에도 쉬지 않고 3회째를 건다(가짜 응답 없음 → 바로 실패) → 조회 주기만큼 쉼
check("잡힌 요청 시간 초과 → since 없이 바로 다시(기다리지 않음, 제한 5초)",
      (requests[-3]["timeout"], last_url(), requests[-2]["timeout"], lpd.fields.fails, f1),
      (10, "http://10.0.0.2:8080/hub/status", 5, 3, 5))
check("실패 3회 → 열림", (lpd.fields.fails, contact_of(lpd)), (3, [("contact", "open", False)]))
check("RPi가 꺼진 뒤 연결 이상까지 걸린 시간 ≤ 예전 주기 조회(약 20초)", g.FAKE_NOW - t0 <= 20, True)
responses.append(fail(elapsed=0, why="connection refused"))
f2 = poll(lpd)
check("바로 오는 실패(연결 거부) → 조회 주기 간격으로 쉼", f2, 5)
for why in ("ok=false", "500"):
    responses.append((True, 200, json.dumps({"ok": False})) if why == "ok=false" else (True, 500, "x"))
    check("바로 오는 오류 응답(%s) → 조회 주기 간격" % why, poll(lpd), 5)
responses.append(lp(TA, wait_s=0))
poll(lpd)
check("회복 → 닫힘, 다시 기다리는 조회로", (contact_of(lpd), lpd.fields.lp_tag), ([("contact", "closed", False)], TA))

# 대기 미지원(옛 RPi): tag·wait_s 없음 → 쿼리를 붙여 보내도 무시되고, 조회 주기마다
responses.append(status(_elapsed=0.02))
check("옛 RPi 응답 → 다음은 조회 주기 간격", round(poll(lpd), 2), 4.98)
responses.append(status())
poll(lpd)
check("옛 RPi 다음 조회: 쿼리 없음", last_url(), "http://10.0.0.2:8080/hub/status")
responses.append(status(tag=TA))  # wait_s 없음
poll(lpd)
check("tag만 있고 wait_s 없음 → 미지원으로 봄", lpd.fields.lp_tag, None)

# 형식 검사
for name, kw in (("tag", {"tag": "xyz"}), ("wait_s", {"tag": TA, "wait_s": 26}), ("wait_s", {"tag": TA, "wait_s": 1.5})):
    logs.clear()
    responses.append(status(**kw))
    poll(lpd)
    check("응답 값 오류: %s %r → 버림" % (name, kw[name]), (lpd.fields.fails, len(warns("응답 값 오류: " + name))), (1, 1))
    responses.append(lp(TA, wait_s=0)); poll(lpd); events(lpd)

# 기다리는 동안 온 스위치 명령·새로고침은 막히지 않고, 명령 전 값의 응답이 스위치를 되돌리지 않음
responses.append(lp(TA, wait_s=0)); poll(lpd); events(lpd)
g.LPD = lpd
g.DURING = lua.eval('''function()
  local T = DRIVER.tmpl
  T.capability_handlers.switch.on(DRIVER, LPD, nil)
  LPD.fields.force_at = nil
  T.capability_handlers.refresh.refresh(DRIVER, LPD, nil)
end''')
responses.append(lp(TB, call_enabled=False, _during=True))  # 명령 전에 만든 값(off)이 늦게 도착
responses.extend(for_post((True, 200, '{"ok":true,"enabled":true,"call_allow_remaining_s":60}')))
responses.append(lp(TB, call_enabled=True, wait_s=0))       # 새로고침 응답
poll(lpd)
ev = events(lpd)
check("기다리는 중 스위치 on·새로고침 처리됨, 명령 전 값(off) 응답은 무시",
      ([e for e in ev if e[0] == "switch"], [q["method"] for q in requests[-3:]]),
      ([("switch", "on", True), ("switch", "on", False)], ["GET", "POST", "GET"]))
check("기다리는 조회는 polling 표시를 쓰지 않음(새로고침이 막히지 않음)", lpd.fields.polling, None)

# 기다릴 시간 상한 25초
lpd.preferences.pollSeconds = 60
old_task = lpd.fields.lp_task
T.lifecycle_handlers.infoChanged(D, lpd, None, lua.table_from({"old_st_store": lua.table_from({"preferences": lua.table_from({"rpiAddress": "10.0.0.2:8080", "pollSeconds": 5, "hubToken": "tok"})})}))
check("설정 변경 → since 지움, 새 작업", (lpd.fields.lp_tag, old_task != lpd.fields.lp_task), (None, True))
responses.append(lp(TA, wait_s=0)); poll(lpd)
responses.append(lp(TA, wait_s=25, _elapsed=25)); responses.append(fail(elapsed=0, why="connection refused"))
poll(lpd)
check("조회 주기 60초 → 기다림 25초, 소켓 제한 30초", (requests[-2]["url"].split("?")[1], requests[-2]["timeout"]),
      ("wait=25&since=" + TA, 30))
_n = len(requests)
check("옛 작업: 깨어나면 요청 없이 끝남", (lua.eval("function(t) return coroutine.resume(t.co) end")(old_task), len(requests) - _n,
      lua.eval("coroutine.status")(old_task.co)), (True, 0, "dead"))

# 옛 작업의 응답이 설정 변경 뒤에 도착 → 버림
responses.append(lp(TA, wait_s=0)); poll(lpd); events(lpd)
g.OLD_ARGS = lua.table_from({"old_st_store": lua.table_from({"preferences": lua.table_from({"rpiAddress": "10.0.0.9:8080", "pollSeconds": 60, "hubToken": "tok"})})})
g.DURING = lua.eval('function() DRIVER.tmpl.lifecycle_handlers.infoChanged(DRIVER, LPD, nil, OLD_ARGS) end')
stale_task = lpd.fields.lp_task
responses.append(lp(TB, motion="active", motion_seq=50, _during=True))
r = lua.eval("function(t) return table.pack(coroutine.resume(t.co)) end")(stale_task)
check("설정 변경 중 도착한 옛 작업의 응답 → 반영 안 함, 옛 작업 끝남",
      (events(lpd), lpd.fields.seq_motion != 50, lua.eval("coroutine.status")(stale_task.co)), ([], True, "dead"))

# 기기 삭제 → 작업 끝
responses.append(lp(TA, wait_s=0)); poll(lpd)
_n = len(requests)
T.lifecycle_handlers.removed(D, lpd)
poll(lpd)
check("기기 삭제 → 작업이 요청 없이 끝남", (len(requests) - _n, task_dead(lpd)), (0, True))

# 동시에 돈 조회의 순서 뒤바뀜 (LPS-04): 새로고침·만료 조회가 기다리는 조회와 함께 돌 때
print("\n# 동시 조회 (LPS-04)")
TD = "d" * 16
lpc = mkdev()
set_devices(lpc)
T.lifecycle_handlers.added(D, lpc)
T.lifecycle_handlers.init(D, lpc)
responses.append(lp(TA, wait_s=0, motion_seq=4)); poll(lpc); events(lpc)
g.LPC = lpc
REFRESH_IN_LP = lua.eval('''function()
  LPC.fields.force_at = nil
  DRIVER.tmpl.capability_handlers.refresh.refresh(DRIVER, LPC, nil)
end''')
def detections(evs):
    return [e for e in evs if e[0] == "motion" and e[1] == "active" and e[2]]

# 1) 기다리는 조회가 잡고 있는 사이 감지(seq 5) → 새로고침이 먼저 반영 → 늦게 온 옛 응답(seq 4)
g.DURING = REFRESH_IN_LP
responses.append(lp(TA, motion_seq=4, _during=True))              # 기다리는 조회의 옛 응답
responses.append(lp(TB, wait_s=0, motion="active", motion_seq=5))  # 새로고침 응답(새것)
logs.clear()
d = poll(lpc)
ev = events(lpc)
check("새로고침이 새 감지를 먼저 반영 → 늦은 옛 응답(seq 4)은 버림, 기준 seq 그대로",
      (len(detections(ev)), lpc.fields.seq_motion, any("이 응답은 버림" in m for _, m in logs)), (1, 5, True))
check("버린 뒤 바로(1초 간격) 기다리지 않는 조회로 다시 읽음", (round(d, 2), lpc.fields.lp_tag), (1, None))
responses.append(lp(TB, wait_s=0, motion="active", motion_seq=5))
poll(lpc)
check("다시 읽은 응답 → 감지 알림이 두 번 나가지 않음", detections(events(lpc)), [])

# 2) seq는 같고 유지 시간이 끝남(tag만 다름): 새로고침이 inactive를 먼저 반영 → 늦은 옛 응답(active)
g.DURING = REFRESH_IN_LP
responses.append(lp(TB, motion="active", motion_seq=5, _during=True))
responses.append(lp(TC, wait_s=0, motion="inactive", motion_seq=5))
poll(lpc)
ev = events(lpc)
check("seq 같고 tag 다른 늦은 응답 → 버림(inactive 뒤에 active가 다시 나가지 않음)",
      ([e for e in ev if e[0] == "motion"], lpc.fields.sent_motion), ([("motion", "inactive", False)], "inactive"))
responses.append(lp(TC, wait_s=0, motion="inactive", motion_seq=5)); poll(lpc); events(lpc)

# 3) 함께 돌았지만 기다리는 조회가 더 새것(seq 오름) → 반영
g.DURING = REFRESH_IN_LP
responses.append(lp(TD, motion="active", motion_seq=6, _during=True))
responses.append(lp(TC, wait_s=0, motion="inactive", motion_seq=5))
poll(lpc)
check("함께 돈 응답이라도 seq가 오르면 반영 → 감지 한 번", (len(detections(events(lpc))), lpc.fields.seq_motion), (1, 6))

# 4) 같은 상태(tag 같음)면 함께 돌아도 반영(새로고침은 다시 보냄)
g.DURING = REFRESH_IN_LP
responses.append(lp(TD, motion="active", motion_seq=6, _during=True))
responses.append(lp(TD, wait_s=0, motion="active", motion_seq=6))
logs.clear()
poll(lpc)
ev = events(lpc)
check("tag가 같으면 둘 다 반영, 감지 알림 없음, 버림 로그 없음",
      (detections(ev), ("motion", "active", False) in ev, any("버림" in m for _, m in logs)), ([], True, False))

# 5) 반대 순서: 새로고침이 잡혀 있는 사이 기다리는 조회가 새 값(seq 7)을 먼저 반영 → 늦은 새로고침 응답(seq 6)
g.LPC_TASK = lpc.fields.lp_task
g.DURING = lua.eval('function() coroutine.resume(LPC_TASK.co) end')
lpc.fields.force_at = None
responses.append(lp(TD, wait_s=0, motion="active", motion_seq=6, _during=True))   # 새로고침의 옛 응답
responses.append(lp(TA, motion="active", motion_seq=7))                           # 기다리는 조회(새것)
logs.clear()
cmd(lpc, "refresh", "refresh")
ev = events(lpc)
check("새로고침 응답이 늦게 옴(seq 6 < 7) → 버림, 감지는 한 번",
      (len(detections(ev)), lpc.fields.seq_motion, any("새로고침: 함께 돈 조회의 응답이 더 새것" in m for _, m in logs)), (1, 7, True))
check("동시 조회 시험: 실패 횟수 늘지 않음, 남은 가짜 응답 없음", (lpc.fields.fails, len(responses)), (0, 0))

# RPi 재시작(함께 돈 요청 없음)은 예전처럼 seq 기준을 다시 잡음
responses.append(lp(TB, wait_s=0, motion="inactive", motion_seq=0))
poll(lpc)
check("동시가 아닌 응답의 seq 감소 → RPi 재시작으로 기준 다시 잡음(버리지 않음)", lpc.fields.seq_motion, 0)

# tag 형식 (LPS-05): RPi와 같은 ^[0-9a-f]{16}$
got = []
for t in ("A" * 16, "a" * 15, "a" * 32, "g" * 16):
    responses.append(lp(t, wait_s=0)); poll(lpc)
    got.append(lpc.fields.fails)
    responses.append(lp(TA, wait_s=0)); poll(lpc)
check("tag: 대문자·15자·32자·hex 아님 → 응답 값 오류(실패)", got, [1, 1, 1, 1])
responses.append(lp("0123456789abcdef", wait_s=0)); poll(lpc)
check("tag: 소문자 hex 16자 → 받음", (lpc.fields.fails, lpc.fields.lp_tag), (0, "0123456789abcdef"))

# 공기계 배터리 잔량 (카메라 기기 battery)
print("\n# 배터리")
bpar = mkdev(rpiAddress="10.0.0.2:8081", rtspPassword=PW)
b1, b2, b3 = mkcam("cam1"), mkcam("cam2"), mkcam("cam3")
set_devices(bpar, b1, b2, b3)
T.lifecycle_handlers.init(D, bpar)
for c in (b1, b2, b3):
    events(c)
def brtsp(*bats, enabled=True):
    r = rtsp(enabled=enabled)
    for c, b in zip(r["cams"], bats):
        if b != "absent":
            c["battery"] = b
    return r
def bat(c):
    return [e[1] for e in events(c) if e[0] == "battery"]
n_created = len(D.created)
responses.append(status(rtsp=brtsp(80, 55, None))); poll(bpar)
check("배터리 값 → 카메라마다 battery 이벤트, null이면 안 냄", (bat(b1), bat(b2), bat(b3)), ([80], [55], []))
check("배터리: 기존 카메라 기기를 새로 만들지 않음", len(D.created), n_created)
responses.append(status(rtsp=brtsp(80, 55, None))); poll(bpar)
check("같은 값 반복 → 내지 않음", (bat(b1), bat(b2), bat(b3)), ([], [], []))
responses.append(status(rtsp=brtsp(79, None, "absent"))); poll(bpar)
check("값이 바뀐 것만 냄, null·없음 → 마지막 값 유지(안 냄)", (bat(b1), bat(b2), bat(b3)), ([79], [], []))
logs.clear()
responses.append(status(rtsp=brtsp(101, -1, 50.5))); poll(bpar)
check("범위 밖(101, -1)·정수 아님(50.5) → 무시, 카메라마다 경고 한 번", (bat(b1), bat(b2), bat(b3), len(warns("battery 값 형식 오류"))),
      ([], [], [], 3))
check("배터리 값이 틀려도 응답은 받음(감지·카메라 영향 없음)", bpar.fields.fails, 0)
responses.append(status(rtsp=brtsp("80", True, 0))); poll(bpar)
check("문자열·불리언 → 무시, 0은 냄, 같은 경고 다시 안 남김", (bat(b1), bat(b2), bat(b3), len(warns("battery 값 형식 오류"))),
      ([], [], [0], 3))
responses.append(status(rtsp=brtsp(79.0, 55, 0))); poll(bpar)
check("79.0(정수 값의 실수) → 79로 같은 값, 안 냄. 형식이 돌아오면 경고 표시 풀림",
      (bat(b1), bat(b2), b1.fields.bad_logged), ([], [], None))
responses.append(status(rtsp=brtsp(78, 54, 1, enabled=False))); poll(bpar)
check("RTSP가 꺼져 있어도 배터리는 냄", (bat(b1), bat(b2), bat(b3)), ([78], [54], [1]))
check("보낸 배터리 값 persist", (b1.fields.sent_battery, "sent_battery" in [k for k in b1.persisted.keys()]), (78, True))
responses.append(status()); poll(bpar)
check("옛 RPi(rtsp 없음) → 배터리 안 냄, 오류 없음", ([bat(c) for c in (b1, b2, b3)], bpar.fields.fails), ([[], [], []], 0))
responses.append(status(rtsp=rtsp())); poll(bpar)
check("옛 RPi(cams에 battery 없음) → 안 냄", [bat(c) for c in (b1, b2, b3)], [[], [], []])
# 프로필에 battery가 아직 없는 기기
b3.no_caps = lua.table_from({"battery": True})
logs.clear()
responses.append(status(rtsp=brtsp(78, 54, 9))); poll(bpar)
responses.append(status(rtsp=brtsp(78, 54, 8))); poll(bpar)
check("프로필에 battery 없는 기기 → 내지 않고 경고 한 번, 다른 기기는 그대로",
      (bat(b3), len(warns("기기 프로필에 battery가 없어")), b3.fields.sent_battery), ([], 1, 1))
check("프로필에 battery 없는 기기 → 같은 프로필 다시 붙이기를 한 번만 요청(기기는 새로 만들지 않음)",
      ([m.profile for m in b3.metadata_updates.values()], [m.profile for m in b1.metadata_updates.values()], len(D.created)),
      (["homecam-camera.v1"], [], n_created))
b3.no_caps = lua.table()
responses.append(status(rtsp=brtsp(78, 54, 8))); poll(bpar)
check("프로필 갱신 뒤 → 지금 값을 냄", bat(b3), [8])
check("배터리 시험: 로그에 RTSP 암호 없음", any(PW in m for _, m in logs), False)

# 공기계 연결(contactSensor)·충전기(powerSource)
print("\n# 카메라 연결·충전기")
cpar = mkdev(rpiAddress="10.0.0.2:8081", rtspPassword=PW)
k1, k2, k3 = mkcam("cam1"), mkcam("cam2"), mkcam("cam3")
set_devices(cpar, k1, k2, k3)
T.lifecycle_handlers.init(D, cpar)
for c in (k1, k2, k3):
    events(c)
def crtsp(*vals, enabled=True):
    # vals: 카메라마다 (online, plugged). "absent"면 키를 넣지 않는다
    r = rtsp(enabled=enabled)
    for c, (on, pl) in zip(r["cams"], vals):
        if on != "absent":
            c["online"] = on
        if pl != "absent":
            c["plugged"] = pl
    return r
def ev(c, kind):
    return [e[1] for e in events(c) if e[0] == kind] if kind != "*" else events(c)
def cp(c):
    evs = events(c)
    return ([e[1] for e in evs if e[0] == "contact"], [e[1] for e in evs if e[0] == "powerSource"])
n_created = len(D.created)
responses.append(status(rtsp=crtsp((True, True), (False, False), (None, None)))); poll(cpar)
check("online true/false → 닫힘/열림, plugged true/false → mains/battery, null → 안 냄",
      (cp(k1), cp(k2), cp(k3)), ((["closed"], ["mains"]), (["open"], ["battery"]), ([], [])))
check("연결·충전기: 기존 카메라 기기를 새로 만들지 않음", len(D.created), n_created)
check("홈캠 기기의 연결 이상은 camera_ok만 봄(공기계 한 대가 끊겨도 닫힘)", ev(cpar, "contact"), ["closed"])
responses.append(status(rtsp=crtsp((True, True), (False, False), (None, None)))); poll(cpar)
check("같은 값 반복 → 내지 않음", (cp(k1), cp(k2), cp(k3)), (([], []), ([], []), ([], [])))
responses.append(status(rtsp=crtsp((None, None), ("absent", "absent"), (True, False)))); poll(cpar)
check("null·필드 없음 → 마지막 값 유지(안 냄), 처음 값이 오면 냄", (cp(k1), cp(k2), cp(k3)),
      (([], []), ([], []), (["closed"], ["battery"])))
responses.append(status(rtsp=crtsp((False, False), (True, True), (True, False)))); poll(cpar)
check("값이 바뀐 것만 냄", (cp(k1), cp(k2), cp(k3)), ((["open"], ["battery"]), (["closed"], ["mains"]), ([], [])))
logs.clear()
responses.append(status(rtsp=crtsp(("yes", 1), (0, "true"), (True, False)))); poll(cpar)
check("true/false가 아님 → 무시, 카메라마다 경고 한 번, 응답은 받음",
      (cp(k1), cp(k2), len(warns("online, plugged 값 형식 오류")), cpar.fields.fails), (([], []), ([], []), 2, 0))
responses.append(status(rtsp=crtsp(("no", 0), (1, "false"), (True, False)))); poll(cpar)
check("같은 형식 오류 → 경고 다시 안 남김", len(warns("값 형식 오류")), 2)
responses.append(status(rtsp=crtsp((True, True), (True, True), (True, True), enabled=False))); poll(cpar)
check("RTSP가 꺼져 있어도 연결·충전기는 냄", (cp(k1), cp(k2), cp(k3)), ((["closed"], ["mains"]), ([], []), ([], ["mains"])))
check("연결·충전기 값 persist", all(k in list(k1.persisted.keys()) for k in ("sent_contact", "sent_power")), True)
check("카메라 연결 상태는 홈캠 기기 연결 이상과 따로(홈캠 기기 이벤트 더 없음)", ev(cpar, "contact"), [])

# RPi 조회 실패 → 카메라 기기도 열림(홈캠 기기와 같은 기준: 연속 3회)
logs.clear()
poll(cpar); poll(cpar)
check("조회 실패 2회 → 카메라 기기 그대로", (cp(k1), cp(k2), cp(k3), ev(cpar, "contact")), (([], []), ([], []), ([], []), []))
poll(cpar)
check("조회 실패 3회 → 홈캠 기기와 카메라 기기 모두 열림, 충전기 값은 그대로",
      (ev(cpar, "contact"), cp(k1), cp(k2), cp(k3)), (["open"], (["open"], []), (["open"], []), (["open"], [])))
poll(cpar)
check("실패가 이어져도 다시 내지 않음", (cp(k1), cp(k2), cp(k3)), (([], []), ([], []), ([], [])))
responses.append(status(camera_ok=True, rtsp=crtsp((True, True), (False, True), (None, True)))); poll(cpar)
check("회복 → RPi 값대로(닫힘/열림 그대로/null은 열림 유지)", (cp(k1), cp(k2), cp(k3)), ((["closed"], []), ([], []), ([], [])))
responses.append(status(rtsp=crtsp((True, True), (True, True), (True, True)))); poll(cpar)
for c in (k1, k2, k3):
    events(c)
events(cpar)
# 새로고침 실패는 실패 횟수에 넣지 않음(홈캠 기기와 같음)
for _ in range(4):
    T.capability_handlers.refresh.refresh(D, cpar, None)
check("새로고침 실패 → 카메라 기기 열지 않음", (cp(k1), cpar.fields.fails), (([], []), 0))
# 옛 RPi(online 없음)의 카메라 기기: 실패해도 건드리지 않음
old = mkcam("old1")
set_devices(cpar, k1, k2, k3, old)
poll(cpar); poll(cpar); poll(cpar)
check("online을 받은 적 없는 카메라 기기 → 조회 실패에도 내지 않음", (ev(old, "*"), cp(k1)), ([], (["open"], [])))
responses.append(status(rtsp=crtsp((True, True), (True, True), (True, True)))); poll(cpar)
set_devices(cpar, k1, k2, k3)
for c in (k1, k2, k3):
    events(c)
# RPi 주소 없음 → 홈캠 기기와 같이 열림
cpar.preferences.rpiAddress = ""
poll(cpar)
check("RPi 주소 없음 → 카메라 기기도 열림", (cp(k1), cp(k2), cp(k3)), ((["open"], []), (["open"], []), (["open"], [])))
cpar.preferences.rpiAddress = "10.0.0.2:8081"
responses.append(status(rtsp=crtsp((True, True), (True, True), (True, True)))); poll(cpar)
for c in (k1, k2, k3):
    events(c)

# 드라이버 다시 시작: persist 값만 남은 새 기기 객체로 흉내. 거짓 열림이 없어야 한다
def reborn(old_dev, new_dev):
    for k in list(old_dev.persisted.keys()):
        new_dev.fields[k] = old_dev.fields[k]
        new_dev.persisted[k] = True
    return new_dev
r1, r2, r3 = (reborn(c, mkcam(cid)) for c, cid in ((k1, "cam1"), (k2, "cam2"), (k3, "cam3")))
rpar = reborn(cpar, mkdev(rpiAddress="10.0.0.2:8081", rtspPassword=PW))
set_devices(rpar, r1, r2, r3)
for c in (r1, r2, r3):
    T.lifecycle_handlers.init(D, c)
T.lifecycle_handlers.init(D, rpar)
check("다시 시작 직후 → 카메라 기기 이벤트는 영상 주소뿐(연결·충전기 안 냄)",
      [[e[0] for e in events(c) if e[0] != "stream"] for c in (r1, r2, r3)], [[], [], []])
poll(rpar)
check("다시 시작 뒤 첫 조회 실패 1회 → 열지 않음", (cp(r1), cp(r2), cp(r3)), (([], []), ([], []), ([], [])))
responses.append(status(rtsp=crtsp((True, True), (True, True), (True, True)))); poll(rpar)
check("다시 시작 뒤 같은 값 → 다시 내지 않음", (cp(r1), cp(r2), cp(r3)), (([], []), ([], []), ([], [])))
new_cam = mkcam("cam9")
T.lifecycle_handlers.added(D, new_cam)
check("새로 만든 카메라 기기 → 연결·충전기 기본값을 내지 않음(거짓 열림 없음)", [e[0] for e in events(new_cam) if e[0] != "stream"], [])

# 영상(startStream)은 그대로
responses.append(status(rtsp=crtsp((False, False), (True, True), (True, True)))); poll(rpar)
events(r1)
got = start(r1)
check("공기계가 끊겨도 startStream은 주소를 냄(영상은 RPi가 판단), 추가 요청 없음",
      (len(got), got[0][0].startswith("rtsp://homecam:"), requests[-1]["method"] if requests else None) if got else got, (1, True, "GET"))

# 프로필에 contactSensor·powerSource가 아직 없는 기기
r3.no_caps = lua.table_from({"contactSensor": True, "powerSource": True})
r3.fields.profile_retry = None
logs.clear()
responses.append(status(rtsp=crtsp((True, True), (True, True), (False, False)))); poll(rpar)
responses.append(status(rtsp=crtsp((True, True), (True, True), (False, False)))); poll(rpar)
check("프로필에 없는 capability → 내지 않고 capability마다 경고 한 번, 프로필 다시 붙이기 한 번",
      (cp(r3), len(warns("기기 프로필에 contactSensor가 없어")), len(warns("기기 프로필에 powerSource가 없어")),
       [m.profile for m in r3.metadata_updates.values()]), (([], []), 1, 1, ["homecam-camera.v1"]))
r3.no_caps = lua.table()
responses.append(status(rtsp=crtsp((True, True), (True, True), (False, False)))); poll(rpar)
check("프로필 갱신 뒤 → 지금 값을 냄", cp(r3), (["open"], ["battery"]))
check("연결·충전기 시험: 로그에 RTSP 암호 없음", any(PW in m for _, m in logs), False)

print("\n실패:", failures if failures else "없음")
sys.exit(1 if failures else 0)
