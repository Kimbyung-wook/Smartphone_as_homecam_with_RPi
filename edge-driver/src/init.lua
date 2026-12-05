-- 공기계 홈캠 Edge 드라이버 (DRV-01~09)
--
-- 허브가 집 안 LAN의 RPi에서 GET /hub/status를 주기적으로 읽어
-- 움직임(motionSensor), 소리(soundSensor), 영상통화 허용(switch), 연결 이상(contactSensor)으로 보여 준다.
-- 영상통화 허용 스위치를 누르면 POST /hub/call-enable로 RPi에 전달한다.
-- 기기는 앱의 "주변 기기 검색"을 누를 때 하나만 만든다(LAN 검색 없음, DRV-02).

local Driver = require "st.driver"
local capabilities = require "st.capabilities"
local log = require "log"
local cosock = require "cosock"
local http = cosock.asyncify "socket.http"
local ltn12 = require "ltn12"
local hmac = require "hmac_sha256"

-- JSON 모듈 경로는 공식 문서에 없다. st.json을 먼저 쓰고, 없으면 dkjson을 쓴다(수집기 드라이버와 같음).
local json
do
  local ok, mod = pcall(require, "st.json")
  if ok and mod then
    json = mod
  else
    json = require "dkjson"
  end
end

-- 버전과 빌드 일자. 패키징 전에 tools/set-version.ps1이 저장소 루트 VERSION과 오늘 날짜로 바꾼다.
-- 이 두 줄의 모양(local 이름 = "값")을 바꾸지 않는다.
local DRIVER_VERSION = "0.3.3"
local BUILD_DATE = "2026-12-05"
local VERSION_TEXT = DRIVER_VERSION .. " (" .. BUILD_DATE .. ")"
local MODEL = "homecam-rpi"

local DEVICE_NETWORK_ID = "homecam-rpi-hub"
local PROFILE = "homecam.v1"
local STATUS_PATH = "/hub/status"
local CALL_PATH = "/hub/call-enable"
local HTTP_TIMEOUT_S = 5          -- 조회와 스위치 명령 모두 (DRV-07)
local DEFAULT_POLL_S = 5          -- DRV-04
local MIN_POLL_S = 3              -- ST-08 하한
local MAX_POLL_S = 600
local FAILS_BEFORE_ALERT = 3      -- 연속 조회 실패가 이 횟수에 이르면 contact 열림 (DRV-08)
local CMD_RETRY_DELAY_S = 1       -- 스위치 명령 재시도 전 대기 (DRV-07)
local FORCE_MIN_INTERVAL_S = 3    -- 새로고침을 이 간격 안에 다시 누르면 다시 읽지 않음
-- RPi 응답 검사 (SECR-08). /hub 응답은 200바이트 안팎이다.
local MAX_RESPONSE_BYTES = 16384  -- 넘으면 받기를 멈추고 응답을 버린다
local MAX_SEQ = 2147483647
local MAX_REMAINING_S = 86400     -- RPi call.allow_s 상한(3600)보다 넉넉히
-- 서명 (IFH 서명). 서명 문자열 형식을 바꾸면 v2로 올린다.
local SIGN_VERSION = "homecam-hub-v1"
local NONCE_REUSE_MAX_S = 60      -- 마지막 조회의 RPi nonce를 쓰기에 쓸 수 있는 시간(RPi 유효 시간 120초보다 짧게)
-- 영상통화 허용은 켠 뒤 RPi가 정한 시간(기본 60초)이 지나면 RPi가 스스로 끈다.
-- 드라이버는 만료 시각 + 여유만큼 지나면 한 번 더 조회해 꺼짐을 바로 보인다(표시용, 기준은 RPi 값).
local CALL_ALLOW_DEFAULT_S = 60   -- RPi가 남은 시간을 주지 않을 때 가정
local EXPIRY_MARGIN_S = 1
local EXPIRY_RESYNC_S = 2         -- 남은 시간이 예정과 이만큼 넘게 다르면 타이머를 다시 잡음

-- 공기계 연결 이상(camera_ok = false)도 contact 열림으로 보인다 (TBD-10, PM 확정, NOTI-03).
-- camera_ok가 null(RPi가 켜진 직후 15초, 아직 모름)이면 contact를 바꾸지 않는다.
local CAMERA_FAIL_OPENS_CONTACT = true

-- 마지막으로 보낸 값과 seq는 persist로 저장해 드라이버·허브 재시작 뒤에도 같은 값을 다시 올리지 않는다.
local PERSIST = { persist = true }
local CHANGE = { state_change = true }

---------------------------------------------------------------------------
-- 설정 읽기
---------------------------------------------------------------------------

-- 앞뒤 공백, http:// 와 끝의 / 를 떼고 "호스트[:포트]" 형태만 받는다.
local function clean_address(raw)
  if type(raw) ~= "string" then return nil end
  local addr = raw:gsub("^%s+", ""):gsub("%s+$", ""):gsub("^[Hh][Tt][Tt][Pp]://", ""):gsub("/+$", "")
  if addr:match("^[%w%.%-]+$") or addr:match("^[%w%.%-]+:%d+$") then
    return addr
  end
  return nil
end

local function poll_seconds(device)
  local v = tonumber(device.preferences.pollSeconds)
  if not v then return DEFAULT_POLL_S end
  v = math.floor(v)
  if v < MIN_POLL_S then return MIN_POLL_S end
  if v > MAX_POLL_S then return MAX_POLL_S end
  return v
end

local function hub_token(device)
  local t = device.preferences.hubToken
  if type(t) ~= "string" then return nil end
  t = t:gsub("^%s+", ""):gsub("%s+$", "")
  if t == "" then return nil end
  return t
end

---------------------------------------------------------------------------
-- HTTP
---------------------------------------------------------------------------

local function new_socket()
  local sock = cosock.socket.tcp()
  sock:settimeout(HTTP_TIMEOUT_S)
  return sock
end

-- 응답 본문을 chunks에 모으되 limit 바이트를 넘으면 받기를 멈춘다(SECR-08).
-- sink가 nil, 오류를 돌려주면 socket.http는 요청을 끊고 nil, 오류를 돌려준다.
local function limited_sink(chunks, limit, state)
  local size = 0
  return function(chunk)
    if chunk then
      size = size + #chunk
      if size > limit then
        state.too_big = true
        return nil, "too big"
      end
      chunks[#chunks + 1] = chunk
    end
    return 1
  end
end

---------------------------------------------------------------------------
-- 서명 (IFH 서명, SECR-08)
-- - 키는 기기 설정의 허브 토큰. 토큰 자체는 보내지 않는다.
-- - 조회: 드라이버가 매번 새 nonce를 X-Hub-Nonce로 보내고, RPi는 그 nonce와 응답 본문에 서명한다.
--   녹화해 둔 옛 응답은 nonce가 달라 검증에 실패한다(재전송 방지).
-- - 쓰기: 조회 응답의 RPi nonce(1회용)를 받아 요청에 서명한다. RPi는 쓴 nonce를 다시 받지 않는다.
-- - 서명이 없거나 틀린 응답은 버리고 실패로 센다.
---------------------------------------------------------------------------

local nonce_counter = 0
math.randomseed(os.time() ~ math.floor(os.clock() * 1000000))

-- 드라이버 nonce: 시각·카운터·난수·주소를 섞어 해시한 32자 hex. 같은 값이 다시 나오지 않으면 된다.
local function new_nonce()
  nonce_counter = nonce_counter + 1
  local seed = table.concat({ tostring(os.time()), tostring(os.clock()), tostring(nonce_counter),
    tostring(math.random(0, 0x7fffffff)), tostring(math.random(0, 0x7fffffff)), tostring({}) }, "|")
  return hmac.hex(hmac.sha256(seed)):sub(1, 32)
end

local function sign_text(method, path, nonce, body)
  return SIGN_VERSION .. "\n" .. method .. " " .. path .. "\n" .. nonce .. "\n" .. body
end

local function header(headers, name)
  if type(headers) ~= "table" then return nil end
  -- LuaSocket은 이름을 소문자로 준다. 다른 모양이어도 찾도록 대소문자를 무시한다.
  if headers[name] ~= nil then return headers[name] end
  for k, v in pairs(headers) do
    if type(k) == "string" and k:lower() == name then return v end
  end
  return nil
end

-- 응답을 받아 서명을 확인하고 JSON으로 풀어 돌려준다. 실패하면 nil, 이유, HTTP 코드.
-- sign = { key, method, path, nonce }
local function request_json(req, sign)
  local chunks, state = {}, {}
  req.sink = limited_sink(chunks, MAX_RESPONSE_BYTES, state)
  req.create = new_socket
  local ok, code, headers = http.request(req)
  if state.too_big then
    return nil, string.format("응답이 너무 커서 버림(%d바이트 초과)", MAX_RESPONSE_BYTES)
  end
  if not ok then
    return nil, "연결 실패: " .. tostring(code)
  end
  if code ~= 200 then
    return nil, "HTTP " .. tostring(code), code
  end
  local body = table.concat(chunks)
  local sig = header(headers, "x-hub-sig")
  if type(sig) ~= "string" then
    return nil, "서명 없음(RPi 버전 확인)", code
  end
  local want = hmac.hmac_hex(sign.key, sign_text(sign.method, sign.path, sign.nonce, body))
  if not hmac.equal(sig:lower(), want) then
    return nil, "서명 불일치(토큰 확인, 또는 RPi가 아닌 응답)", code
  end
  local decoded = json.decode(body)
  if type(decoded) ~= "table" then
    return nil, "응답 형식 오류", code
  end
  return decoded
end

-- 정수이고 lo..hi 안인지. JSON 숫자는 실수로 풀릴 수 있어 값으로 본다.
local function int_in(v, lo, hi)
  return type(v) == "number" and v == math.floor(v) and v >= lo and v <= hi
end

local function is_nonce(v)
  return type(v) == "string" and #v >= 16 and #v <= 64 and v:match("^%x+$") ~= nil
end

-- IFH-01 필드 형식과 범위 검사(SECR-08). 값이 없으면(null) 통과, 틀리면 필드 이름을 돌려준다.
local STATUS_FIELDS = {
  motion = function(v) return v == "active" or v == "inactive" end,
  sound = function(v) return v == "detected" or v == "not detected" end,
  motion_seq = function(v) return int_in(v, 0, MAX_SEQ) end,
  sound_seq = function(v) return int_in(v, 0, MAX_SEQ) end,
  call_enabled = function(v) return type(v) == "boolean" end,
  call_allow_remaining_s = function(v) return int_in(v, 0, MAX_REMAINING_S) end,
  camera_ok = function(v) return type(v) == "boolean" end,
  nonce = is_nonce,
}
local STATUS_ORDER = { "motion", "motion_seq", "sound", "sound_seq", "call_enabled", "call_allow_remaining_s", "camera_ok", "nonce" }

local function invalid_status_field(data)
  for _, name in ipairs(STATUS_ORDER) do
    local v = data[name]
    if v ~= nil and not STATUS_FIELDS[name](v) then
      return name
    end
  end
  return nil
end

local function fetch_status(addr, token)
  if not token then return nil, "허브 토큰 설정 없음" end
  local nonce = new_nonce()
  local data, err = request_json({
    url = "http://" .. addr .. STATUS_PATH,
    method = "GET",
    headers = { ["X-Hub-Nonce"] = nonce },
  }, { key = token, method = "GET", path = STATUS_PATH, nonce = nonce })
  if not data then return nil, err end
  if data.ok ~= true then
    return nil, "RPi가 ok=false로 응답"
  end
  -- 형식이 틀린 응답은 통째로 버린다(조회 실패로 셈). 값은 로그에 넣지 않고 필드 이름만 남긴다.
  local bad = invalid_status_field(data)
  if bad then
    return nil, "응답 값 오류: " .. bad
  end
  return data
end

-- 조회 응답의 RPi nonce를 쓰기용으로 둔다. 1회용이라 꺼내면 지운다.
local function keep_server_nonce(device, nonce)
  if nonce then
    device:set_field("srv_nonce", nonce)
    device:set_field("srv_nonce_at", os.time())
  end
end

local function take_server_nonce(device)
  local n, at = device:get_field("srv_nonce"), device:get_field("srv_nonce_at")
  device:set_field("srv_nonce", nil)
  device:set_field("srv_nonce_at", nil)
  if n and at and os.time() - at <= NONCE_REUSE_MAX_S then return n end
  return nil
end

-- 쓰기는 RPi nonce에 서명한다. 토큰은 보내지 않는다(SEC-05, 서명).
-- 마지막 조회의 nonce가 없거나 오래됐으면 먼저 조회해서 새로 받는다.
local function post_call_enable(device, addr, token, enabled)
  local nonce = take_server_nonce(device)
  if not nonce then
    local data, err = fetch_status(addr, token)
    if not data then return nil, "nonce 받기 실패: " .. tostring(err) end
    if not data.nonce then return nil, "조회 응답에 nonce 없음(RPi 버전 확인)" end
    nonce = data.nonce
  end
  local body = enabled and '{"enabled":true}' or '{"enabled":false}'
  local data, err, code = request_json({
    url = "http://" .. addr .. CALL_PATH,
    method = "POST",
    source = ltn12.source.string(body),
    headers = {
      ["Content-Type"] = "application/json",
      ["Content-Length"] = tostring(#body),
      ["X-Hub-Nonce"] = nonce,
      ["X-Hub-Sig"] = hmac.hmac_hex(token, sign_text("POST", CALL_PATH, nonce, body)),
    },
  }, { key = token, method = "POST", path = CALL_PATH, nonce = nonce })
  if not data then
    if code == 401 or code == 403 then
      err = err .. " (토큰·서명 확인)"
    end
    return nil, err
  end
  if type(data.enabled) ~= "boolean" then
    return nil, "응답에 enabled 없음"
  end
  local remaining = data.call_allow_remaining_s
  if remaining ~= nil and not int_in(remaining, 0, MAX_REMAINING_S) then
    log.warn("POST 응답의 call_allow_remaining_s 형식 오류, 기본 시간으로 만료 조회")
    remaining = nil
  end
  return data.enabled, remaining
end

---------------------------------------------------------------------------
-- 이벤트 보내기
---------------------------------------------------------------------------

local motion_events = {
  active = capabilities.motionSensor.motion.active,
  inactive = capabilities.motionSensor.motion.inactive,
}
local sound_events = {
  detected = capabilities.soundSensor.sound.detected,
  ["not detected"] = capabilities.soundSensor.sound.not_detected,
}
local switch_events = {
  on = capabilities.switch.switch.on,
  off = capabilities.switch.switch.off,
}
local contact_events = {
  open = capabilities.contactSensor.contact.open,
  closed = capabilities.contactSensor.contact.closed,
}

-- 마지막으로 보낸 값과 다르거나 force일 때만 보낸다(NOTI-02).
-- extra가 있으면 이벤트에 붙인다(state_change = true면 앱이 같은 값이어도 새 이벤트로 받음).
local function emit_state(device, key, events, value, force, extra)
  local make = events[value]
  if not make then return end
  local field = "sent_" .. key
  if not force and device:get_field(field) == value then return end
  device:set_field(field, value, PERSIST)
  device:emit_event(make(extra))
end

-- 움직임·소리 (DRV-05, ST-10)
-- - seq가 오르면 상태가 그대로여도 감지 이벤트를 한 번 더 보낸다(state_change).
-- - seq가 올랐는데 이미 inactive라면(조회 주기가 최소 유지 시간보다 긴 경우) active를 보낸 뒤 바로 inactive를 보낸다.
-- - seq가 줄면 RPi가 다시 시작한 것으로 보고 기준만 새로 잡는다.
local function update_detector(device, key, events, active_value, state, seq, force)
  local seq_field = "seq_" .. key
  local last_seq = device:get_field(seq_field)
  local bumped = false
  if type(seq) == "number" then
    if last_seq ~= nil and seq > last_seq then
      bumped = true
    elseif last_seq ~= nil and seq < last_seq then
      log.info(string.format("%s seq가 %d에서 %d로 줄어 기준을 새로 잡음 (RPi 재시작 추정)", key, last_seq, seq))
    end
    if seq ~= last_seq then
      device:set_field(seq_field, seq, PERSIST)
    end
  end

  if events[state] == nil then return end  -- null 등 알 수 없는 값은 보내지 않음

  if bumped then
    log.info(string.format("%s 감지 (seq %s → %s)", key, tostring(last_seq), tostring(seq)))
    emit_state(device, key, events, active_value, true, CHANGE)
    if state ~= active_value then
      emit_state(device, key, events, state, true)
    end
  else
    emit_state(device, key, events, state, force)
  end
end

local function set_contact(device, open, force)
  emit_state(device, "contact", contact_events, open and "open" or "closed", force)
end

---------------------------------------------------------------------------
-- 조회 (DRV-05, DRV-06, DRV-08)
---------------------------------------------------------------------------

local poll

local function cancel_expiry(device)
  local t = device:get_field("expiry_timer")
  if t then
    device.thread:cancel_timer(t)
    device:set_field("expiry_timer", nil)
    device:set_field("expiry_at", nil)
  end
end

-- 영상통화 허용 만료 조회 타이머. enabled가 true면 남은 시간 + 여유 뒤에 한 번 더 조회한다.
-- remaining이 없으면 이미 잡힌 타이머는 그대로 두고, 없을 때만 기본 60초로 잡는다.
local function track_expiry(device, enabled, remaining)
  if not enabled then
    cancel_expiry(device)
    return
  end
  local now = os.time()
  local have = device:get_field("expiry_timer") ~= nil
  local secs
  if type(remaining) == "number" and remaining >= 0 then
    secs = math.ceil(remaining)
    local at = device:get_field("expiry_at")
    if have and at and math.abs(at - (now + secs)) <= EXPIRY_RESYNC_S then return end
  elseif have then
    return
  else
    secs = CALL_ALLOW_DEFAULT_S
  end
  cancel_expiry(device)
  local timer = device.thread:call_with_delay(secs + EXPIRY_MARGIN_S, function()
    device:set_field("expiry_timer", nil)
    device:set_field("expiry_at", nil)
    poll(device)
  end, "homecam-call-expiry")
  device:set_field("expiry_timer", timer)
  device:set_field("expiry_at", now + secs)
end

poll = function(device, force)
  if device:get_field("polling") then return end  -- 앞 조회가 아직 끝나지 않음(느린 응답 + 짧은 주기)
  local addr = clean_address(device.preferences.rpiAddress)
  if not addr then
    if not device:get_field("warned_address") then
      log.warn("RPi 주소 설정이 비었거나 올바르지 않습니다. 기기 설정에서 IP:포트를 입력하세요")
      device:set_field("warned_address", true)
    end
    return
  end
  device:set_field("warned_address", nil)

  device:set_field("polling", true)
  local cmd_gen = device:get_field("cmd_gen") or 0
  local ok, data, err = pcall(fetch_status, addr, hub_token(device))
  device:set_field("polling", nil)
  if not ok then
    data, err = nil, "예외: " .. tostring(data)
  end

  if not data then
    if force then
      -- 새로고침의 실패는 실패 횟수에 넣지 않는다. 연결 이상 판단은 주기 조회에만 맡긴다.
      log.warn("새로고침: RPi 상태 읽기 실패: " .. tostring(err))
      return
    end
    local fails = (device:get_field("fails") or 0) + 1
    device:set_field("fails", fails)
    if fails <= FAILS_BEFORE_ALERT or fails % 60 == 0 then  -- 장애가 길어지면 로그를 줄인다
      log.warn(string.format("RPi 상태 읽기 실패 %d회: %s", fails, err))
    end
    if fails >= FAILS_BEFORE_ALERT then
      set_contact(device, true)
    end
    return
  end

  local fails = device:get_field("fails") or 0
  if fails >= FAILS_BEFORE_ALERT then
    log.info(string.format("RPi 상태 읽기 회복 (%d회 실패 뒤)", fails))
  end
  device:set_field("fails", 0)
  keep_server_nonce(device, data.nonce)

  if type(data.camera_ok) == "boolean" then
    set_contact(device, CAMERA_FAIL_OPENS_CONTACT and not data.camera_ok, force)
  elseif fails >= FAILS_BEFORE_ALERT then
    log.info("camera_ok가 아직 null이라 연결 이상 표시는 그대로 둠")
  end

  update_detector(device, "motion", motion_events, "active", data.motion, data.motion_seq, force)
  update_detector(device, "sound", sound_events, "detected", data.sound, data.sound_seq, force)

  -- 영상통화 허용은 RPi 값이 기준이다(REL-03).
  -- 스위치 명령을 처리하는 동안이나, 조회하는 사이에 명령이 끝난 경우(응답이 명령 전 값일 수 있음)에는 맞추지 않는다.
  local cmd_settled = not device:get_field("cmd_busy") and (device:get_field("cmd_gen") or 0) == cmd_gen
  if type(data.call_enabled) == "boolean" and cmd_settled then
    local before = device:get_field("sent_switch")
    local want = data.call_enabled and "on" or "off"
    if before ~= nil and before ~= want and not force then
      log.info("영상통화 허용을 RPi 값에 맞춤: " .. want)
    end
    emit_state(device, "switch", switch_events, want, force)
    track_expiry(device, data.call_enabled, data.call_allow_remaining_s)
  end
end

local function force_update(device)
  local now = os.time()
  local last = device:get_field("force_at")
  if last and now - last < FORCE_MIN_INTERVAL_S then
    log.info("새로고침: 방금 읽어서 건너뜀")
    return
  end
  device:set_field("force_at", now)
  poll(device, true)
end

local function start_polling(device)
  local old = device:get_field("timer")
  if old then
    device.thread:cancel_timer(old)
  end
  local interval = poll_seconds(device)
  local timer = device.thread:call_on_schedule(interval, function() poll(device) end, "homecam-poll")
  device:set_field("timer", timer)
  device.thread:call_with_delay(1, function() poll(device) end, "homecam-first-poll")
  log.info(string.format("홈캠 상태 읽기 시작: %d초 주기", interval))
end

---------------------------------------------------------------------------
-- 스위치 명령 (DRV-07)
---------------------------------------------------------------------------

local function set_call_enabled(device, enabled)
  local want = enabled and "on" or "off"
  local prev = device:get_field("sent_switch") or "off"

  local function revert(reason)
    log.error(string.format("영상통화 허용 %s 실패, %s로 되돌림: %s", want, prev, reason))
    emit_state(device, "switch", switch_events, prev, true, CHANGE)
  end

  local addr = clean_address(device.preferences.rpiAddress)
  if not addr then return revert("RPi 주소 설정 없음") end
  local token = hub_token(device)
  if not token then return revert("허브 토큰 설정 없음") end
  if device:get_field("cmd_busy") then return revert("앞 명령 처리 중") end

  device:set_field("cmd_busy", true)
  local result, err, remaining
  for attempt = 1, 2 do  -- 첫 시도 + 1회 재시도 (REL-04)
    local ok, r, e = pcall(post_call_enable, device, addr, token, enabled)
    if ok and r ~= nil then
      result, remaining = r, e  -- 성공: 반영된 값, 남은 허용 시간(없을 수 있음)
    elseif ok then
      result, err = nil, e
    else
      result, err = nil, "예외: " .. tostring(r)
    end
    if result ~= nil then break end
    log.warn(string.format("영상통화 허용 %s 요청 실패 %d회: %s", want, attempt, tostring(err)))
    if attempt == 1 then cosock.socket.sleep(CMD_RETRY_DELAY_S) end
  end
  device:set_field("cmd_busy", nil)
  device:set_field("cmd_gen", (device:get_field("cmd_gen") or 0) + 1)

  if result == nil then return revert(tostring(err)) end

  local applied = result and "on" or "off"
  if applied ~= want then
    log.warn("RPi가 요청과 다른 값을 반영함: " .. applied)
  elseif result then
    log.info(string.format("영상통화 허용 on (%s초 뒤 자동 꺼짐)", tostring(remaining or CALL_ALLOW_DEFAULT_S)))
  else
    log.info("영상통화 허용 off")
  end
  -- 응답 값대로 보낸다. 같은 값이어도 앱의 대기 표시를 끝내도록 state_change로 보낸다.
  emit_state(device, "switch", switch_events, applied, true, CHANGE)
  -- 다시 켜기(연장)면 RPi가 시간을 새로 시작하므로 타이머도 새로 잡는다.
  cancel_expiry(device)
  track_expiry(device, result, remaining)
end

local function handle_on(driver, device)
  set_call_enabled(device, true)
end

local function handle_off(driver, device)
  set_call_enabled(device, false)
end

local function handle_refresh(driver, device)
  force_update(device)
end

---------------------------------------------------------------------------
-- 수명 주기와 기기 생성
---------------------------------------------------------------------------

-- 기기 정보의 모델에 버전을 적는다(앱의 기기 정보 화면에 보일 것으로 추정, 미확인).
-- 버전이 바뀌었을 때만 한 번 요청한다. 실패해도 동작에는 영향이 없다.
local function update_version_metadata(device)
  local want = MODEL .. " " .. VERSION_TEXT
  if device:get_field("meta_model") == want then return end
  local ok, err = pcall(function()
    device:try_update_metadata({ model = want })
  end)
  if ok then
    device:set_field("meta_model", want, PERSIST)
  else
    log.warn("기기 정보에 버전 적기 실패: " .. tostring(err))
  end
end

local function device_init(driver, device)
  device:set_field("polling", nil)
  device:set_field("cmd_busy", nil)
  log.info("홈캠 기기 시작, 드라이버 " .. VERSION_TEXT)
  update_version_metadata(device)
  start_polling(device)
end

local function device_added(driver, device)
  -- 첫 읽기 전 기본값. 연결 이상은 연속 실패가 쌓일 때만 열림으로 바꾼다.
  set_contact(device, false, true)
  emit_state(device, "motion", motion_events, "inactive", true)
  emit_state(device, "sound", sound_events, "not detected", true)
  emit_state(device, "switch", switch_events, "off", true)
end

local function info_changed(driver, device, event, args)
  local old = (args and args.old_st_store and args.old_st_store.preferences) or {}
  if old.rpiAddress ~= device.preferences.rpiAddress or old.pollSeconds ~= device.preferences.pollSeconds then
    device:set_field("fails", 0)
    start_polling(device)
  end
end

local function device_removed(driver, device)
  local timer = device:get_field("timer")
  if timer then
    device.thread:cancel_timer(timer)
  end
  cancel_expiry(device)
end

-- 앱의 "주변 기기 검색"에서 호출된다. 이미 있으면 아무것도 하지 않는다.
local function discovery(driver, _, should_continue)
  for _, d in ipairs(driver:get_devices()) do
    if d.device_network_id == DEVICE_NETWORK_ID then
      return
    end
  end
  log.info("홈캠 기기를 만듭니다")
  local ok = driver:try_create_device({
    type = "LAN",
    device_network_id = DEVICE_NETWORK_ID,
    label = "홈캠",
    profile = PROFILE,
    manufacturer = "homecam",
    model = MODEL .. " " .. VERSION_TEXT,
    vendor_provided_label = "홈캠",
  })
  if not ok then
    log.error("기기 생성 요청 실패")
  end
end

local driver = Driver("homecam-rpi-hub", {
  discovery = discovery,
  lifecycle_handlers = {
    init = device_init,
    added = device_added,
    infoChanged = info_changed,
    removed = device_removed,
  },
  capability_handlers = {
    [capabilities.refresh.ID] = {
      [capabilities.refresh.commands.refresh.NAME] = handle_refresh,
    },
    [capabilities.switch.ID] = {
      [capabilities.switch.commands.on.NAME] = handle_on,
      [capabilities.switch.commands.off.NAME] = handle_off,
    },
  },
})

log.info("홈캠 Edge 드라이버 " .. VERSION_TEXT .. " 시작")
driver:run()
