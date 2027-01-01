"""SmartThings 라이브러리 스텁 위에 홈캠 Edge 드라이버(src/init.lua)를 올리는 공용 환경.

- Lua 5.3(lupa). stub_test.py(가짜 HTTP)와 rpi_test.py(실제 RPi 서버)가 함께 쓴다.
- HTTP 요청은 Lua에서 전역 py_request로 넘어온다. set_transport()로 바꿀 수 있다.
"""
import hashlib, hmac, json, os, secrets, sys
from lupa import lua53 as lupa_mod

SRC = os.environ.get("HOMECAM_DRIVER_SRC") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "init.lua")
lua = lupa_mod.LuaRuntime(unpack_returned_tuples=True)

# 가짜 HTTP 응답 대기열: (ok, code, body) 또는 (ok, code, body, opts)
# - opts["elapsed"]: 요청에 걸린 시간(가짜 시계), opts["during"]: True면 응답 전에 Lua 전역 DURING()을 부름
# - 200 응답은 가짜 RPi가 서명한다(키 HUB_KEY, 요청의 X-Hub-Nonce). opts["sig"]: "none"(서명 없음), "bad"(틀린 서명), 문자열(그대로)
responses = []
HUB_KEY = {"value": "tok"}
SIGN_VERSION = "homecam-hub-v1"

def sign(key, method, path, nonce, body):
    text = "\n".join([SIGN_VERSION, method + " " + path, nonce, body])
    return hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()

def _path(url, query=False):
    """서명에 쓰는 경로. 응답 서명에는 쿼리를 넣지 않고, 기다리는 요청의 서명에는 넣는다(query=True)."""
    p = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
    return p if query else p.split("?", 1)[0]

def response_headers(r, code, body, opts):
    """가짜 RPi 응답 헤더. r: url, method, headers(dict|None)"""
    if code != 200:
        return {}
    mode = (opts or {}).get("sig")
    if mode == "none":
        return {}
    nonce = (r.get("headers") or {}).get("X-Hub-Nonce", "")
    sig = sign(HUB_KEY["value"], r["method"], _path(r["url"]), nonce, body)
    if mode == "bad":
        sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    elif isinstance(mode, str):
        sig = mode
    return {"x-hub-sig": sig}

def is_post_item(item):
    return len(item) > 3 and bool(item[3]) and item[3].get("for") == "POST"

def for_post(*items):
    """쓰기(POST) 응답으로 표시한다. 드라이버가 그 앞에 nonce용 조회를 하면 가짜 RPi가 따로 답한다."""
    out = []
    for it in items:
        opts = dict(it[3]) if len(it) > 3 and it[3] else {}
        opts["for"] = "POST"
        out.append(tuple(it[:3]) + (opts,))
    return out

def check_request_sig(r):
    """POST 요청의 서명이 가짜 RPi 키로 맞는지 기록한다(r["sig_ok"])."""
    h = r.get("headers") or {}
    if "X-Hub-Sig" in h:
        r["sig_ok"] = hmac.compare_digest(h["X-Hub-Sig"], sign(HUB_KEY["value"], r["method"], _path(r["url"], True),
                                                               h.get("X-Hub-Nonce", ""), r.get("body") or ""))
requests = []
logs = []

def feed_sink(sink, body):
    """socket.http처럼 본문을 조각으로 sink에 넣는다. sink가 nil, 오류를 주면 요청 실패로 돌려준다."""
    for i in range(0, len(body), 4096):
        r = sink(body[i:i + 4096])
        if isinstance(r, tuple) and r[0] is None:
            return (None, r[1])
    sink(None)
    return None

def py_request(req):
    r = {"url": req["url"], "method": req["method"]}
    if req["headers"] is not None:
        r["headers"] = dict(req["headers"])
    if req["source"] is not None:
        r["body"] = req["source"]()
    check_request_sig(r)
    r["timeout"] = req["timeout"]
    requests.append(r)
    if not responses:
        return (None, "timeout")
    if r["method"] == "GET" and is_post_item(responses[0]):
        # 쓰기 응답이 기다리는데 드라이버가 nonce를 받으러 먼저 조회함 → 가짜 RPi가 기본 상태로 답함
        item = status()
    else:
        item = responses.pop(0)
    ok, code, body = item[:3]
    opts = item[3] if len(item) > 3 else None
    # opts["elapsed"]: 이 요청에 걸린 시간(가짜 시계를 넘김). opts["during"]: 응답 전에 부를 함수(기다리는 동안 온 명령 흉내)
    if opts and opts.get("elapsed"):
        pending["elapsed"] += opts["elapsed"]
    if opts and opts.get("during"):
        pending["during"] = True
    if not ok:
        return (None, code)
    fail = feed_sink(req["sink"], body)
    if fail:
        return fail
    return (1, code, lua.table_from(response_headers(r, code, body, opts)))

pending = {"elapsed": 0, "during": False}
def py_take_elapsed():
    v, pending["elapsed"] = pending["elapsed"], 0
    return v

def py_take_during():
    v, pending["during"] = pending["during"], False
    return v

def py_decode(s):
    try:
        v = json.loads(s)
    except Exception:
        return None
    def conv(x):
        if isinstance(x, dict):
            return lua.table_from({k: conv(v) for k, v in x.items() if v is not None})
        if isinstance(x, list):
            # JSON 배열 → Lua 배열(1부터). null은 dkjson처럼 nil이 되어 구멍이 생긴다
            return lua.table_from({i + 1: conv(v) for i, v in enumerate(x) if v is not None})
        return x
    return conv(v) if isinstance(v, dict) else None

def py_log(level, msg):
    logs.append((level, msg))

g = lua.globals()
g.py_request = py_request
g.py_decode = py_decode
g.py_log = py_log
g.py_take_elapsed = py_take_elapsed
g.py_take_during = py_take_during

def set_transport(fn):
    """fn(req) -> (ok, code_or_err, body). req: url, method, headers(dict|None), body(str|None)"""
    def bridge(req):
        r = {"url": req["url"], "method": req["method"], "timeout": req["timeout"],
             "headers": dict(req["headers"]) if req["headers"] is not None else None,
             "body": req["source"]() if req["source"] is not None else None}
        check_request_sig(r)
        requests.append(r)
        res = fn(r)
        ok, code, body = res[:3]
        if not ok:
            return (None, code)
        fail = feed_sink(req["sink"], body)
        if fail:
            return fail
        headers = res[3] if len(res) > 3 else response_headers(r, code, body, None)
        return (1, code, lua.table_from(headers))
    g.py_request = bridge

lua.execute(r'''
local function attr(cap, name, values)
  local a = { NAME = name }
  for _, v in ipairs(values) do
    local key = v:gsub(" ", "_")
    a[key] = function(extra)
      return { cap = cap, attr = name, value = v, state_change = extra and extra.state_change or false }
    end
  end
  return a
end
local caps = {
  motionSensor = { ID = "motionSensor", motion = attr("motionSensor", "motion", {"active", "inactive"}) },
  soundSensor = { ID = "soundSensor", sound = attr("soundSensor", "sound", {"detected", "not detected"}) },
  switch = { ID = "switch", switch = attr("switch", "switch", {"on", "off"}),
             commands = { on = { NAME = "on" }, off = { NAME = "off" } } },
  contactSensor = { ID = "contactSensor", contact = attr("contactSensor", "contact", {"open", "closed"}) },
  refresh = { ID = "refresh", commands = { refresh = { NAME = "refresh" } } },
  powerSource = { ID = "powerSource", powerSource = attr("powerSource", "powerSource", {"mains", "battery", "dc", "unknown"}) },
  battery = { ID = "battery", battery = function(v) return { cap = "battery", attr = "battery", value = v, state_change = false } end },
  videoStream = { ID = "videoStream",
                  stream = function(value, extra) return { cap = "videoStream", attr = "stream", value = value, extra = extra } end,
                  commands = { startStream = { NAME = "startStream" }, stopStream = { NAME = "stopStream" } } },
}
package.preload["st.capabilities"] = function() return caps end
package.preload["log"] = function()
  return { info = function(m) py_log("info", m) end, warn = function(m) py_log("warn", m) end,
           error = function(m) py_log("error", m) end }
end
package.preload["st.json"] = function() return { decode = function(s) return py_decode(s) end } end
package.preload["ltn12"] = function()
  return {
    sink = { table = function(t) return function(chunk) if chunk then table.insert(t, chunk) end return 1 end end },
    source = { string = function(s) return function() return s end end },
  }
end
SLEEPS = 0
package.preload["cosock"] = function()
  local http = { request = function(req)
    local r = { url = req.url, method = req.method, headers = req.headers,
                sink = req.sink, source = req.source }
    assert(type(req.create) == "function", "create 없음")
    req.create()  -- 소켓 제한 시간을 LAST_TIMEOUT에 남긴다
    r.timeout = LAST_TIMEOUT
    local res = table.pack(py_request(r))
    FAKE_NOW = FAKE_NOW + py_take_elapsed()  -- 코루틴 안에서는 Python이 Lua 전역을 바로 못 바꾸므로 여기서 넘김
    -- opts["during"]: 응답을 돌려주기 전에 Lua 함수 DURING을 부른다(기다리는 동안 온 명령 흉내). 코루틴 안이라 Lua에서 부른다
    if py_take_during() then local f = DURING; DURING = nil; if f then f() end end
    return table.unpack(res, 1, res.n)
  end }
  return {
    asyncify = function(name) assert(name == "socket.http"); return http end,
    -- 소켓 제한 시간은 LAST_TIMEOUT에 남긴다(요청마다 create가 불림)
    socket = { tcp = function() return { settimeout = function(_, s) LAST_TIMEOUT = s end } end,
               gettime = function() return FAKE_NOW end,
               -- cosock 작업(spawn) 안에서는 시계를 그만큼 넘기고 멈춘다(시험이 resume으로 다음 단계를 돌림)
               sleep = function(s)
                 if coroutine.isyieldable() then
                   table.insert(SLEPT, s); FAKE_NOW = FAKE_NOW + s; coroutine.yield(s)
                 else
                   SLEEPS = SLEEPS + 1
                 end
               end },
    spawn = function(fn, name)
      local t = { co = coroutine.create(fn), name = name }
      table.insert(TASKS, t)
      local ok, err = coroutine.resume(t.co)  -- 첫 sleep까지 돈다
      if not ok then error(err) end
      return t
    end,
  }
end
FAKE_NOW = 1000.0
SLEPT = {}
TASKS = {}
LAST_TIMEOUT = nil
DRIVER = nil
package.preload["st.driver"] = function()
  return function(name, tmpl)
    local d = { NAME = name, tmpl = tmpl, devices = {}, created = {} }
    function d:run() end
    function d:get_devices() return self.devices end
    function d:try_create_device(info) table.insert(self.created, info); return true end
    DRIVER = d
    return d
  end
end

function new_device(prefs, dni)
  local dev = { fields = {}, persisted = {}, preferences = prefs, events = {}, timers = {},
                device_network_id = dni or "homecam-rpi-hub" }
  function dev:get_field(k) return self.fields[k] end
  function dev:set_field(k, v, opt)
    self.fields[k] = v
    if opt and opt.persist then self.persisted[k] = true end
  end
  function dev:emit_event(e) table.insert(self.events, e) end
  -- 프로필에 없는 capability: dev.no_caps[ID] = true (프로필 갱신 전 기기 흉내)
  dev.no_caps = {}
  function dev:supports_capability_by_id(id) return not self.no_caps[id] end
  dev.metadata_updates = {}
  function dev:try_update_metadata(m) table.insert(self.metadata_updates, m) end
  dev.thread = {
    call_on_schedule = function(_, interval, fn, name) local t = { interval = interval, fn = fn, name = name }; table.insert(dev.timers, t); return t end,
    call_with_delay = function(_, delay, fn, name) local t = { delay = delay, fn = fn, name = name }; table.insert(dev.timers, t); return t end,
    cancel_timer = function(_, t) t.cancelled = true end,
  }
  return dev
end
''')
_HMAC_SRC = os.path.join(os.path.dirname(os.path.abspath(SRC)), "hmac_sha256.lua")
g0 = lua.globals()
g0.HMAC_SRC_TEXT = open(_HMAC_SRC, encoding="utf-8").read()
lua.execute('package.preload["hmac_sha256"] = function() return load(HMAC_SRC_TEXT, "hmac_sha256")() end')
lua.execute(open(SRC, encoding="utf-8").read())
D = g.DRIVER
T = D.tmpl
assert D.NAME == "homecam-rpi-hub"

def mkdev(**prefs):
    p = {"rpiAddress": "10.0.0.2:8080", "pollSeconds": 5, "hubToken": "tok"}
    p.update(prefs)
    return g.new_device(lua.table_from(p))

def mkcam(cid):
    """카메라 기기(네트워크 id homecam-cam-<id>). 설정 없음."""
    return g.new_device(lua.table_from({}), "homecam-cam-" + cid)

def set_devices(*devs):
    """driver:get_devices()가 돌려줄 기기 목록"""
    D.devices = lua.table_from(list(devs))

def streams(cam):
    """카메라 기기가 낸 stream 이벤트: (InHomeURL, OutHomeURL, displayed). 꺼내면 비운다."""
    out = [(e.value.InHomeURL, e.value.OutHomeURL, e.extra.visibility.displayed) for e in cam.events.values()]
    cam.events = lua.table()
    return out

def events(dev):
    out = [(e.attr, e.value, bool(e.state_change)) for e in dev.events.values()]
    dev.events = lua.table()
    return out

def status(**kw):
    d = {"ok": True, "nonce": secrets.token_hex(16), "motion": "inactive", "motion_seq": 0, "sound": "not detected",
         "sound_seq": 0, "call_enabled": False, "camera_ok": True}
    opts = {k[1:]: kw.pop(k) for k in ("_sig", "_elapsed", "_during") if k in kw}
    d.update(kw)
    return (True, 200, json.dumps(d), opts) if opts else (True, 200, json.dumps(d))

def poll(dev):
    """상태 읽기 작업을 한 단계 돌린다(쉬기에서 깨어나 요청 한 번, 반영, 다음 쉬기까지). 쉰 시간을 돌려준다."""
    t = dev.fields.lp_task
    r = lua.eval("function(co) return table.pack(coroutine.resume(co)) end")(t.co)
    if not r[1]:
        raise RuntimeError(r[2])
    return r[2] if r.n > 1 else None  # 작업이 끝났으면 None

def task_dead(dev):
    return lua.eval("coroutine.status")(dev.fields.lp_task.co) == "dead"

def cmd(dev, cap, name):
    T.capability_handlers[cap][name](D, dev, None)

failures = []
def check(label, got, want):
    ok = got == want
    print(("OK  " if ok else "FAIL"), label, "" if ok else f"\n     got={got}\n    want={want}")
    if not ok:
        failures.append(label)
