"""SmartThings 라이브러리 스텁 위에 홈캠 Edge 드라이버(src/init.lua)를 올리는 공용 환경.

- Lua 5.3(lupa). stub_test.py(가짜 HTTP)와 rpi_test.py(실제 RPi 서버)가 함께 쓴다.
- HTTP 요청은 Lua에서 전역 py_request로 넘어온다. set_transport()로 바꿀 수 있다.
"""
import json, os, sys
from lupa import lua53 as lupa_mod

SRC = os.environ.get("HOMECAM_DRIVER_SRC") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "init.lua")
lua = lupa_mod.LuaRuntime(unpack_returned_tuples=True)

# 가짜 HTTP 응답 대기열: (ok, code, body) 또는 ('raise', msg)
responses = []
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
    requests.append(r)
    if not responses:
        return (None, "timeout")
    ok, code, body = responses.pop(0)
    if not ok:
        return (None, code)
    fail = feed_sink(req["sink"], body)
    if fail:
        return fail
    return (1, code)

def py_decode(s):
    try:
        v = json.loads(s)
    except Exception:
        return None
    def conv(x):
        if isinstance(x, dict):
            return lua.table_from({k: conv(v) for k, v in x.items() if v is not None})
        return x
    return conv(v) if isinstance(v, dict) else None

def py_log(level, msg):
    logs.append((level, msg))

g = lua.globals()
g.py_request = py_request
g.py_decode = py_decode
g.py_log = py_log

def set_transport(fn):
    """fn(req) -> (ok, code_or_err, body). req: url, method, headers(dict|None), body(str|None)"""
    def bridge(req):
        r = {"url": req["url"], "method": req["method"],
             "headers": dict(req["headers"]) if req["headers"] is not None else None,
             "body": req["source"]() if req["source"] is not None else None}
        requests.append(r)
        ok, code, body = fn(r)
        if not ok:
            return (None, code)
        fail = feed_sink(req["sink"], body)
        if fail:
            return fail
        return (1, code)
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
    return py_request(r)
  end }
  return {
    asyncify = function(name) assert(name == "socket.http"); return http end,
    socket = { tcp = function() return { settimeout = function() end } end,
               sleep = function(s) SLEEPS = SLEEPS + 1 end },
  }
end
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

function new_device(prefs)
  local dev = { fields = {}, persisted = {}, preferences = prefs, events = {}, timers = {},
                device_network_id = "homecam-rpi-hub" }
  function dev:get_field(k) return self.fields[k] end
  function dev:set_field(k, v, opt)
    self.fields[k] = v
    if opt and opt.persist then self.persisted[k] = true end
  end
  function dev:emit_event(e) table.insert(self.events, e) end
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
lua.execute(open(SRC, encoding="utf-8").read())
D = g.DRIVER
T = D.tmpl
assert D.NAME == "homecam-rpi-hub"

def mkdev(**prefs):
    p = {"rpiAddress": "10.0.0.2:8080", "pollSeconds": 5, "hubToken": "tok"}
    p.update(prefs)
    return g.new_device(lua.table_from(p))

def events(dev):
    out = [(e.attr, e.value, bool(e.state_change)) for e in dev.events.values()]
    dev.events = lua.table()
    return out

def status(**kw):
    d = {"ok": True, "motion": "inactive", "motion_seq": 0, "sound": "not detected",
         "sound_seq": 0, "call_enabled": False, "camera_ok": True}
    d.update(kw)
    return (True, 200, json.dumps(d))

def poll(dev):
    # 주기 타이머 함수 실행
    sched = [t for t in dev.timers.values() if t.interval and not t.cancelled]
    sched[-1].fn()

def cmd(dev, cap, name):
    T.capability_handlers[cap][name](D, dev, None)

failures = []
def check(label, got, want):
    ok = got == want
    print(("OK  " if ok else "FAIL"), label, "" if ok else f"\n     got={got}\n    want={want}")
    if not ok:
        failures.append(label)
