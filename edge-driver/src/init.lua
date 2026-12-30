-- 공기계 홈캠 Edge 드라이버 (DRV-01~09)
--
-- 허브가 집 안 LAN의 RPi에서 GET /hub/status를 읽어(RPi가 지원하면 바뀔 때까지 기다리는 조회, 아니면 주기 조회)
-- 움직임(motionSensor), 소리(soundSensor), 영상통화 허용(switch), 연결 이상(contactSensor)으로 보여 준다.
-- 영상통화 허용 스위치를 누르면 POST /hub/call-enable로 RPi에 전달한다.
-- 기기는 앱의 "주변 기기 검색"을 누를 때 하나만 만든다(LAN 검색 없음, DRV-02).
-- 카메라 기기(ST-04): /hub/status의 rtsp.cams[]에 공기계가 있으면 공기계마다 카메라 기기를 하나씩 만들고,
-- startStream이 오면 RPi RTSP 주소를 videoStream의 InHomeURL로 낸다. 감지와 스위치는 홈캠 기기 하나가 맡는다.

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
local DRIVER_VERSION = "0.3.31"
local BUILD_DATE = "2026-12-30"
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

-- 카메라 기기 (ST-04). 1단계 시험에서 카메라 그룹 재생이 확인된 LAN 기기 + videoStream 형식을 따른다.
local CAMERA_PROFILE = "homecam-camera.v1"
local CAMERA_DNI_PREFIX = "homecam-cam-"   -- 뒤에 RPi 공기계 id(rtsp.cams[].id)를 붙여 짝짓는다
local CAMERA_MODEL = "homecam-camera"
local MAX_CAMS = 8
local MAX_CAM_NAME_BYTES = 64
local DEFAULT_RTSP_USER = "homecam"
local RTSP_PW_MIN, RTSP_PW_MAX = 12, 64   -- RPi set-rtsp-password와 같은 규칙(영문·숫자·._~-)
local STALE_POLLS = 2                     -- 마지막 조회가 조회 주기의 이 배수보다 오래면 startStream 때 다시 읽는다

-- 기다리는 조회. RPi가 요청을 잡고 있다가 감지 상태가 바뀌면 바로 답한다.
-- - 기다릴 시간은 조회 주기와 같게 둔다(최대 25초). RPi가 꺼지면 잡힌 연결은 제한 시간까지 아무 신호가 없으므로,
--   이렇게 해야 연결 이상(contact) 판단 시간과 요청 수가 예전 주기 조회보다 늘지 않는다.
-- - RPi가 대기를 지원하지 않으면(응답에 tag·wait_s 없음) 예전처럼 조회 주기마다 읽는다.
local LP_MAX_WAIT_S = 25
local LP_MIN_GAP_S = 1           -- 바뀜 응답이 연달아 바로 와도 요청 시작 간격을 이만큼은 둔다
local LP_FIRST_DELAY_S = 1       -- 시작 뒤 첫 조회까지

local driver  -- 맨 아래에서 만든다. 조회 중 카메라 기기를 만들 때 쓴다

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

local function socket_with_timeout(secs)
  return function()
    local sock = cosock.socket.tcp()
    sock:settimeout(secs)
    return sock
  end
end
local new_socket = socket_with_timeout(HTTP_TIMEOUT_S)

-- 1초보다 잘게 재는 시계(대기 간격 계산용). 없으면 os.time.
local now_s
do
  local gettime = cosock.socket.gettime
  if not gettime then
    local ok, sock = pcall(require, "socket")
    gettime = ok and type(sock) == "table" and sock.gettime or nil
  end
  now_s = gettime or os.time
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
local function request_json(req, sign, timeout_s)
  local chunks, state = {}, {}
  req.sink = limited_sink(chunks, MAX_RESPONSE_BYTES, state)
  req.create = timeout_s and socket_with_timeout(timeout_s) or new_socket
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
  -- 기다리는 조회: 감지 상태 표시값(같은 상태면 같은 값). RPi와 같은 규칙 ^[0-9a-f]{16}$ (LPS-05)
  tag = function(v) return type(v) == "string" and #v == 16 and v:match("^[0-9a-f]+$") ~= nil end,
  wait_s = function(v) return int_in(v, 0, LP_MAX_WAIT_S) end,  -- 기다리는 조회: RPi가 적용한 대기 시간
}
local STATUS_ORDER = { "motion", "motion_seq", "sound", "sound_seq", "call_enabled", "call_allow_remaining_s", "camera_ok", "nonce",
  "tag", "wait_s" }

local function invalid_status_field(data)
  for _, name in ipairs(STATUS_ORDER) do
    local v = data[name]
    if v ~= nil and not STATUS_FIELDS[name](v) then
      return name
    end
  end
  return nil
end

-- wait, since: 기다리는 조회(since는 직전 응답의 tag). 없으면 바로 답을 받는다.
-- - 기다리는 요청은 쿼리까지 넣어 서명한다(X-Hub-Sig, 본문 없음). RPi는 서명이 맞는 요청만 잡고 있는다.
-- - 응답 서명은 쿼리와 상관없이 "GET /hub/status"로 한다(옛 RPi와 같음). 옛 RPi는 쿼리를 무시하고 바로 답한다.
local function fetch_status(addr, token, wait, since)
  if not token then return nil, "허브 토큰 설정 없음" end
  local nonce = new_nonce()
  local target, timeout_s = STATUS_PATH, nil
  local headers = { ["X-Hub-Nonce"] = nonce }
  if wait and wait > 0 and since then
    target = string.format("%s?wait=%d&since=%s", STATUS_PATH, wait, since)
    timeout_s = wait + HTTP_TIMEOUT_S   -- 소켓 제한 시간은 기다릴 시간보다 길게
    headers["X-Hub-Sig"] = hmac.hmac_hex(token, sign_text("GET", target, nonce, ""))
  end
  local data, err = request_json({
    url = "http://" .. addr .. target,
    method = "GET",
    headers = headers,
  }, { key = token, method = "GET", path = STATUS_PATH, nonce = nonce }, timeout_s)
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
-- 카메라 기기 (ST-04)
---------------------------------------------------------------------------

local function is_camera(device)
  local dni = device.device_network_id
  return type(dni) == "string" and dni:sub(1, #CAMERA_DNI_PREFIX) == CAMERA_DNI_PREFIX
end

local function camera_id(device)
  return device.device_network_id:sub(#CAMERA_DNI_PREFIX + 1)
end

local function find_device(dni)
  for _, d in ipairs(driver:get_devices()) do
    if d.device_network_id == dni then return d end
  end
  return nil
end

local function is_array(t)
  if type(t) ~= "table" then return false end
  local n = 0
  for _ in pairs(t) do n = n + 1 end
  return n == #t
end

local RTSP_OFF = { enabled = false, cams = {}, order = {} }

-- /hub/status의 rtsp 검사(SECR-08). 틀리면 nil, 필드 이름.
-- - 없으면(RTSP 이전 RPi) 꺼짐으로 본다
-- - 주소 경로는 id로만 만든다. path가 "/" .. id와 다르면 틀린 응답으로 본다
-- - name은 기기 이름에만 쓰므로 틀려도 막지 않고 버린다
local function parse_rtsp(r)
  if r == nil then return RTSP_OFF end
  if type(r) ~= "table" then return nil, "rtsp" end
  if type(r.enabled) ~= "boolean" then return nil, "rtsp.enabled" end
  -- 꺼져 있으면 RPi는 port를 0으로 보낸다. 꺼져 있을 때는 port를 보지 않는다
  if r.enabled and not int_in(r.port, 1, 65535) then return nil, "rtsp.port" end
  local cams = r.cams
  if cams == nil then cams = {} end
  if not is_array(cams) or #cams > MAX_CAMS then return nil, "rtsp.cams" end
  local out = { enabled = r.enabled, port = r.enabled and math.tointeger(r.port) or nil, cams = {}, order = {} }
  for i, c in ipairs(cams) do
    local where = "rtsp.cams[" .. i .. "]"
    if type(c) ~= "table" then return nil, where end
    local id = c.id
    if type(id) ~= "string" or #id > 16 or not id:match("^[a-z0-9_-]+$") or out.cams[id] then
      return nil, where .. ".id"
    end
    if c.path ~= nil and c.path ~= "/" .. id then return nil, where .. ".path" end
    if c.ok ~= nil and type(c.ok) ~= "boolean" then return nil, where .. ".ok" end
    local name = c.name
    if type(name) ~= "string" or name == "" or #name > MAX_CAM_NAME_BYTES or name:find("%c") then
      name = nil
    end
    -- 배터리 잔량: 정수 0~100만 쓴다. null·없음(옛 RPi)·형식 틀림은 값 없음으로 보고 내지 않는다(응답은 버리지 않음)
    -- 연결(online)·전원(plugged): true/false만 쓴다. null·없음(옛 RPi)은 내지 않는다. 다른 형식은 값 없음으로 본다
    local bad = {}
    local battery = c.battery
    if battery ~= nil and not int_in(battery, 0, 100) then table.insert(bad, "battery"); battery = nil end
    if battery ~= nil then battery = math.tointeger(battery) end
    local online, plugged = c.online, c.plugged
    if online ~= nil and type(online) ~= "boolean" then table.insert(bad, "online"); online = nil end
    if plugged ~= nil and type(plugged) ~= "boolean" then table.insert(bad, "plugged"); plugged = nil end
    out.cams[id] = { ok = c.ok, name = name, battery = battery, online = online, plugged = plugged,
                     bad = #bad > 0 and table.concat(bad, ", ") or nil }
    table.insert(out.order, id)
  end
  return out
end

-- 주소에는 RTSP 암호가 들어 있다. 앱 기록에는 보이지 않게 하고(displayed = false), 로그에는 찍지 않는다.
local function emit_stream(cam, url)
  cam:emit_event(capabilities.videoStream.stream(
    { InHomeURL = url, OutHomeURL = "" },   -- 집 밖 주소는 쓰지 않는다
    { visibility = { displayed = false } }))
  cam:set_field("stream_set", url ~= "" or nil)
end

local function create_camera(id, name)
  log.info("카메라 기기 만들기: " .. id)
  local ok, err = pcall(function()
    driver:try_create_device({
      type = "LAN",
      device_network_id = CAMERA_DNI_PREFIX .. id,
      label = "홈캠 " .. (name or id),
      profile = CAMERA_PROFILE,
      manufacturer = "homecam",
      model = CAMERA_MODEL .. " " .. VERSION_TEXT,
      vendor_provided_label = "홈캠 카메라",
    })
  end)
  if not ok then log.error("카메라 기기 " .. id .. " 만들기 요청 실패: " .. tostring(err)) end
end

local power_events = {
  mains = capabilities.powerSource.powerSource.mains,
  battery = capabilities.powerSource.powerSource.battery,
}

-- 카메라 기기의 프로필에 capability가 있는지.
-- 없으면(프로필 갱신 전) capability마다 한 번 경고하고, 드라이버가 시작된 뒤 기기마다 한 번만 같은 프로필을 다시 붙여 본다.
-- - 같은 이름의 프로필을 고친 패키지는 기존 기기도 따라간다고 알려져 있다(공식 문서 미확인). 따라가지 않았을 때의 대비책이다
-- - try_update_metadata의 profile은 공식 문서상 LAN 기기도 지원한다. 기기는 그대로 둔다(지우거나 새로 만들지 않음)
local function cam_supports(cam, id, cap)
  if cam:supports_capability_by_id(cap.ID) then return true end
  if not cam:get_field("missing_" .. cap.ID) then
    cam:set_field("missing_" .. cap.ID, true)
    log.warn("카메라 " .. id .. ": 기기 프로필에 " .. cap.ID .. "가 없어 내지 않음(프로필 갱신 전)")
  end
  if not cam:get_field("profile_retry") then
    cam:set_field("profile_retry", true)
    log.info("카메라 " .. id .. ": 같은 프로필을 다시 붙여 봄")
    local ok, err = pcall(function() cam:try_update_metadata({ profile = CAMERA_PROFILE }) end)
    if not ok then log.warn("카메라 " .. id .. ": 프로필 다시 붙이기 요청 실패: " .. tostring(err)) end
  end
  return false
end

-- 카메라 기기의 공기계 상태: 배터리 잔량(battery), 끊김(contactSensor, 열림 = 끊김), 충전기(powerSource mains/battery).
-- - 값이 바뀔 때만 낸다. 보낸 값은 persist로 저장해 드라이버가 다시 시작해도 같은 값을 다시 내지 않는다
-- - 값이 없으면(null, 옛 RPi, 형식 틀림) 내지 않아 앱에는 마지막 값이 남는다. 형식이 틀리면 카메라마다 한 번 경고한다
local function update_cam_status(cam, id, c)
  if c.bad and cam:get_field("bad_logged") ~= c.bad then
    log.warn("카메라 " .. id .. ": RPi의 " .. c.bad .. " 값 형식 오류, 무시함")
    cam:set_field("bad_logged", c.bad)
  elseif not c.bad then
    cam:set_field("bad_logged", nil)
  end
  if c.online ~= nil then
    local want = c.online and "closed" or "open"
    if cam:get_field("sent_contact") ~= want and cam_supports(cam, id, capabilities.contactSensor) then
      if c.online == false then log.info("카메라 " .. id .. ": 공기계 연결 끊김(열림)") end
      emit_state(cam, "contact", contact_events, want)
    end
  end
  if c.plugged ~= nil then
    local want = c.plugged and "mains" or "battery"
    if cam:get_field("sent_power") ~= want and cam_supports(cam, id, capabilities.powerSource) then
      emit_state(cam, "power", power_events, want)
    end
  end
  local pct = c.battery
  if pct ~= nil and cam:get_field("sent_battery") ~= pct and cam_supports(cam, id, capabilities.battery) then
    cam:emit_event(capabilities.battery.battery(pct))
    cam:set_field("sent_battery", pct, PERSIST)
  end
end

-- RPi를 읽지 못할 때(연속 실패가 홈캠 기기의 연결 이상 기준에 이름, 또는 RPi 주소가 없음) 카메라 기기도 모두 열림으로 한다.
-- 닫힘을 낸 적이 있는 기기만 바꾼다. online을 보내지 않는 옛 RPi의 카메라 기기는 건드리지 않는다.
-- 실패 횟수는 저장하지 않으므로 드라이버가 다시 시작한 직후에는 열지 않는다.
local function open_cameras(why)
  for _, d in ipairs(driver:get_devices()) do
    if is_camera(d) and d:get_field("sent_contact") == "closed" then
      log.info("카메라 " .. camera_id(d) .. ": " .. why .. " → 연결 끊김(열림)")
      pcall(emit_state, d, "contact", contact_events, "open")
    end
  end
end

-- 조회가 끝날 때마다 카메라 기기를 RPi 값에 맞춘다.
-- - RTSP가 켜져 있고 처음 보는 id면 카메라 기기를 만든다. 만든 id와 이미 있는 기기의 id는 기억해 두고(cams_known),
--   사용자가 지운 카메라 기기는 다시 만들지 않는다(홈캠 기기 새로 고침이나 주변 기기 검색 때만 다시 만든다).
-- - 기기는 자동으로 지우지 않는다(카메라 그룹이 깨지지 않게). 영상을 낼 수 없게 된 카메라가 주소를 내고 있으면 빈 값으로 지운다.
local function sync_cameras(parent, rtsp)
  parent:set_field("rtsp", rtsp)
  parent:set_field("rtsp_at", os.time())
  local known = parent:get_field("cams_known") or {}
  local changed = false
  local existing = {}
  for _, d in ipairs(driver:get_devices()) do
    if is_camera(d) then
      local id = camera_id(d)
      existing[id] = true
      if not known[id] then  -- 있는 기기도 기억해야 나중에 지워졌을 때 다시 만들지 않는다
        known[id] = true
        changed = true
      end
      if d:get_field("stream_set") and not (rtsp.enabled and rtsp.cams[id]) then
        log.info("카메라 " .. id .. ": RPi에서 영상을 낼 수 없게 되어 주소를 지움")
        emit_stream(d, "")
      end
      local c = rtsp.cams[id]
      if c then
        local ok_b, err_b = pcall(update_cam_status, d, id, c)
        if not ok_b then log.error("카메라 " .. id .. " 상태 내기 실패: " .. tostring(err_b)) end
      end
    end
  end
  for _, id in ipairs(rtsp.enabled and rtsp.order or {}) do
    if not existing[id] and not known[id] then
      known[id] = true
      changed = true
      create_camera(id, rtsp.cams[id].name)
    end
  end
  if changed then parent:set_field("cams_known", known, PERSIST) end
end

-- 지운 카메라 기기를 다시 만들 수 있게 한다(새로 고침, 주변 기기 검색).
local function allow_camera_recreate(parent)
  parent:set_field("cams_known", nil, PERSIST)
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

-- 동시에 돈 요청의 응답이 이미 반영한 응답보다 오래된 것으로 보이는지(LPS-04).
-- 기다리는 조회와 새로고침·만료 조회·startStream 조회는 함께 돌 수 있어, 먼저 만든 응답이 늦게 도착할 수 있다.
-- - seq가 하나라도 줄었으면 오래된 응답(RPi 재시작으로 보고 기준을 다시 잡으면 다음 응답에서 같은 감지가 한 번 더 나간다)
-- - seq가 하나라도 올랐으면 새 응답
-- - seq가 같은데 tag가 다르면 어느 쪽이 새것인지 모른다(유지 시간 끝 등). 반영하지 않고 바로 다시 읽는다
local function stale_concurrent(device, data)
  local lower, higher = false, false
  for _, key in ipairs({ "motion", "sound" }) do
    local seq, last = data[key .. "_seq"], device:get_field("seq_" .. key)
    if type(seq) == "number" and last ~= nil then
      if seq < last then lower = true elseif seq > last then higher = true end
    end
  end
  if lower then return true end
  if higher then return false end
  local applied = device:get_field("applied_tag")
  return data.tag ~= nil and applied ~= nil and data.tag ~= applied
end

-- 상태를 한 번 읽어 반영한다. 성공하면 true, 응답 표를 돌려준다.
-- 동시에 돈 요청 때문에 버린 응답이면 false, nil, true.
-- lp: 기다리는 조회 작업이 부를 때만 준다 { wait, since, gen }. 이때는 한 번에 하나만 도는 작업이라 polling 표시를 쓰지 않고,
--     응답이 오는 사이 작업이 바뀌었으면(설정 변경, 기기 삭제) 버린다.
poll = function(device, force, lp)
  if not lp and device:get_field("polling") then return false end  -- 앞 한 번 조회가 아직 끝나지 않음
  local addr = clean_address(device.preferences.rpiAddress)
  if not addr then
    if not device:get_field("warned_address") then
      log.warn("RPi 주소 설정이 비었거나 올바르지 않습니다. 기기 설정에서 IP:포트를 입력하세요(연결 이상으로 표시)")
      device:set_field("warned_address", true)
    end
    -- 주소가 없으면 알림이 오지 않으므로 연결 이상으로 보인다(기기를 새로 만든 직후 포함)
    set_contact(device, true)
    open_cameras("RPi 주소 없음")
    return false
  end
  device:set_field("warned_address", nil)

  if not lp then device:set_field("polling", true) end
  local cmd_gen = device:get_field("cmd_gen") or 0
  local apply_no = device:get_field("apply_no") or 0   -- 이 요청이 도는 사이 다른 응답이 반영됐는지 본다
  local ok, data, err = pcall(fetch_status, addr, hub_token(device), lp and lp.wait, lp and lp.since)
  if not lp then device:set_field("polling", nil) end
  if not ok then
    data, err = nil, "예외: " .. tostring(data)
  end
  if lp and device:get_field("lp_gen") ~= lp.gen then return false end  -- 옛 작업의 응답

  if not data then
    device:set_field("lp_tag", nil)  -- 다음 기다리는 조회는 바로 답을 받는다
    if force then
      -- 새로고침의 실패는 실패 횟수에 넣지 않는다. 연결 이상 판단은 주기 조회에만 맡긴다.
      log.warn("새로고침: RPi 상태 읽기 실패: " .. tostring(err))
      return false
    end
    local fails = (device:get_field("fails") or 0) + 1
    device:set_field("fails", fails)
    if fails <= FAILS_BEFORE_ALERT or fails % 60 == 0 then  -- 장애가 길어지면 로그를 줄인다
      log.warn(string.format("RPi 상태 읽기 실패 %d회: %s", fails, err))
    end
    if fails >= FAILS_BEFORE_ALERT then
      set_contact(device, true)
      open_cameras("RPi 읽기 실패")
    end
    return false
  end

  if (device:get_field("apply_no") or 0) ~= apply_no and stale_concurrent(device, data) then
    log.info((force and "새로고침: " or "") .. "함께 돈 조회의 응답이 더 새것이라 이 응답은 버림(바로 다시 읽음)")
    device:set_field("lp_tag", nil)  -- 다음 기다리는 조회는 바로 답을 받아 맞춘다
    return false, nil, true
  end
  device:set_field("apply_no", (device:get_field("apply_no") or 0) + 1)
  device:set_field("applied_tag", data.tag)

  local fails = device:get_field("fails") or 0
  if fails >= FAILS_BEFORE_ALERT then
    log.info(string.format("RPi 상태 읽기 회복 (%d회 실패 뒤)", fails))
  end
  device:set_field("fails", 0)
  keep_server_nonce(device, data.nonce)
  -- 대기를 지원하는 RPi면 tag와 wait_s가 함께 온다. 다음 기다리는 조회에 since로 보낸다.
  local supported = data.tag ~= nil and data.wait_s ~= nil
  device:set_field("lp_tag", supported and data.tag or nil)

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

  -- 카메라 기기(ST-04). rtsp 값이 틀려도 감지·스위치는 위에서 이미 반영했다. 영상만 꺼짐으로 본다.
  local rtsp, bad = parse_rtsp(data.rtsp)
  if not rtsp then
    if device:get_field("rtsp_bad") ~= bad then
      log.warn("응답 값 오류: " .. bad .. " (카메라 영상 주소를 내지 않음)")
    end
    rtsp = { enabled = false, cams = {}, order = {}, bad = bad }
  end
  device:set_field("rtsp_bad", rtsp.bad)
  local ok_sync, sync_err = pcall(sync_cameras, device, rtsp)
  if not ok_sync then
    log.error("카메라 기기 맞추기 실패: " .. tostring(sync_err))
  end
  return true, data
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

-- 홈캠 기기 설정의 RTSP 계정·암호. RPi set-rtsp-password와 같은 글자 규칙이라 주소에 그대로 넣는다.
local function rtsp_credentials(parent)
  local user = parent.preferences.rtspUser
  if type(user) ~= "string" then user = "" end
  user = user:gsub("^%s+", ""):gsub("%s+$", "")
  if user == "" then user = DEFAULT_RTSP_USER end
  if #user > 32 or not user:match("^[A-Za-z0-9._-]+$") then
    return nil, "RTSP 계정 이름 형식 오류(영문·숫자·._- 1~32자)"
  end
  local pw = parent.preferences.rtspPassword
  if type(pw) ~= "string" or pw == "" then return nil, "RTSP 암호 설정 없음" end
  if #pw < RTSP_PW_MIN or #pw > RTSP_PW_MAX or not pw:match("^[A-Za-z0-9._~-]+$") then
    return nil, string.format("RTSP 암호 형식 오류(%d~%d자, 영문·숫자·._~-)", RTSP_PW_MIN, RTSP_PW_MAX)
  end
  return user, pw
end

local function rtsp_fresh(parent)
  local at = parent:get_field("rtsp_at")
  return parent:get_field("rtsp") ~= nil and at ~= nil and os.time() - at <= STALE_POLLS * poll_seconds(parent)
end

-- 카메라의 RTSP 주소. 성공: 주소, 로그용(암호 가림) / 실패: nil, 까닭
local function stream_url(cam)
  local parent = find_device(DEVICE_NETWORK_ID)
  if not parent then return nil, "홈캠 기기 없음" end
  if not rtsp_fresh(parent) then
    poll(parent)
    if not rtsp_fresh(parent) then return nil, "RPi 상태를 읽지 못함" end
  end
  local rtsp = parent:get_field("rtsp")
  local id = camera_id(cam)
  if rtsp.bad then return nil, "RPi 응답 값 오류: " .. rtsp.bad end
  if not rtsp.enabled then return nil, "RPi의 RTSP가 꺼져 있음" end
  if not rtsp.cams[id] then return nil, "RPi 설정에 없는 카메라" end
  local addr = clean_address(parent.preferences.rpiAddress)
  if not addr then return nil, "RPi 주소 설정 없음" end
  local host = addr:match("^[^:]+")
  local user, pw = rtsp_credentials(parent)
  if not user then return nil, pw end
  return string.format("rtsp://%s:%s@%s:%d/%s", user, pw, host, rtsp.port, id),
         string.format("rtsp://***@%s:%d/%s", host, rtsp.port, id)
end

local function handle_start_stream(_, cam)
  if not is_camera(cam) then return end
  local ok, url, shown = pcall(stream_url, cam)
  if ok and url then
    -- 이벤트 값에 암호가 든 주소가 있다. 오류 메시지에 값이 섞일 수 있어 고정 문구만 남긴다(RTS-10)
    if pcall(emit_stream, cam, url) then
      log.info(string.format("카메라 %s startStream → %s", camera_id(cam), shown))
      return
    end
    log.error(string.format("카메라 %s startStream: 주소 이벤트를 내지 못해 빈 주소를 냄", camera_id(cam)))
    emit_stream(cam, "")
    return
  end
  local why = ok and tostring(shown) or "예외"
  if not ok then log.error("startStream 처리 중 예외: " .. tostring(url)) end
  log.warn(string.format("카메라 %s startStream: 빈 주소를 냄 (%s)", camera_id(cam), why))
  emit_stream(cam, "")
end

local function handle_stop_stream(_, cam)
  if not is_camera(cam) then return end
  log.info("카메라 " .. camera_id(cam) .. " stopStream")
  emit_stream(cam, "")
end

-- 다음 조회까지 쉴 시간. elapsed: 이번 요청에 걸린 시간
-- - 실패, 대기 미지원: 요청 시작 간격을 조회 주기로(예전 주기 조회와 같음). 시간 초과로 이미 오래 걸렸으면 바로
-- - 바뀜 응답: 바로 다시 건다. 바로바로 답이 와도 시작 간격은 LP_MIN_GAP_S 이상
-- - 바뀐 것 없이 기다릴 시간보다 일찍 온 답(대기를 제대로 하지 않는 RPi): 조회 주기로
local function next_delay(device, ok, data, sent_wait, since, elapsed)
  local interval = poll_seconds(device)
  local by_interval = math.max(0, interval - elapsed)
  if not ok or not device:get_field("lp_tag") then return by_interval end
  if since then
    -- RPi가 기다리기를 거절함(wait_s 0: 동시 기다림 상한, 서명 없음 등). 까닭(wait_result)은 바뀔 때만 로그에 남긴다
    if data.wait_s == 0 then
      local why = type(data.wait_result) == "string" and data.wait_result:sub(1, 32):gsub("[^%w_%-]", "?") or "?"
      if device:get_field("lp_refused") ~= why then
        log.warn("RPi가 기다리는 조회를 받지 않음(" .. why .. "), 조회 주기로 읽음")
        device:set_field("lp_refused", why)
      end
      return by_interval
    end
    device:set_field("lp_refused", nil)
    if data.tag == since and elapsed < sent_wait - 1 then return by_interval end
  end
  return math.max(0, LP_MIN_GAP_S - elapsed)
end

-- 기다리는 조회 작업. 기기 스레드와 따로 돈다(cosock 작업). 그래서 기다리는 동안에도
-- 스위치 명령, 새로고침, startStream은 기기 스레드에서 바로 처리된다.
-- gen이 바뀌면(설정 변경, 기기 삭제) 지금 요청이 끝나는 대로 멈춘다. 그 응답은 반영하지 않는다.
local function poll_loop(device, gen)
  local function alive() return device:get_field("lp_gen") == gen end
  cosock.socket.sleep(LP_FIRST_DELAY_S)
  while alive() do
    local started = now_s()
    local since = device:get_field("lp_tag")
    local wait = since and math.min(poll_seconds(device), LP_MAX_WAIT_S) or 0
    local ok_call, ok, data, stale = pcall(poll, device, false, { wait = wait, since = since, gen = gen })
    if not ok_call then
      log.error("상태 읽기 작업 오류: " .. tostring(ok))
      ok, stale = false, false
      device:set_field("lp_tag", nil)
    end
    if not alive() then break end
    local elapsed = now_s() - started
    -- 동시에 돈 조회 때문에 버린 응답: 바로(시작 간격만 지켜) 기다리지 않는 조회로 맞춘다
    local delay = stale and math.max(0, LP_MIN_GAP_S - elapsed) or next_delay(device, ok, data, wait, since, elapsed)
    if delay > 0 then cosock.socket.sleep(delay) end
  end
end

local function stop_polling(device)
  device:set_field("lp_gen", (device:get_field("lp_gen") or 0) + 1)
end

local function start_polling(device)
  stop_polling(device)  -- 옛 작업은 지금 요청이 끝나면 멈춘다
  local gen = device:get_field("lp_gen")
  device:set_field("lp_tag", nil)
  device:set_field("lp_task", cosock.spawn(function() poll_loop(device, gen) end, "homecam-poll"))
  log.info(string.format("홈캠 상태 읽기 시작: 최대 %d초 간격(바뀌면 바로)", poll_seconds(device)))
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
  if is_camera(device) then return end
  allow_camera_recreate(device)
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
  if is_camera(device) then
    log.info("카메라 기기 시작: " .. camera_id(device))
    return
  end
  device:set_field("polling", nil)
  device:set_field("cmd_busy", nil)
  log.info("홈캠 기기 시작, 드라이버 " .. VERSION_TEXT)
  update_version_metadata(device)
  start_polling(device)
end

local function device_added(driver, device)
  if is_camera(device) then
    emit_stream(device, "")
    return
  end
  -- 첫 읽기 전 기본값. 연결 이상은 RPi 주소가 없거나(새로 만든 직후 포함) 연속 실패가 쌓일 때 열림으로 바꾼다.
  set_contact(device, not clean_address(device.preferences.rpiAddress), true)
  emit_state(device, "motion", motion_events, "inactive", true)
  emit_state(device, "sound", sound_events, "not detected", true)
  emit_state(device, "switch", switch_events, "off", true)
end

local function info_changed(driver, device, event, args)
  if is_camera(device) then return end
  local old = (args and args.old_st_store and args.old_st_store.preferences) or {}
  local p = device.preferences
  if old.rpiAddress ~= p.rpiAddress or old.pollSeconds ~= p.pollSeconds or old.hubToken ~= p.hubToken then
    device:set_field("fails", 0)
    start_polling(device)
  end
end

local function device_removed(driver, device)
  if is_camera(device) then
    log.info("카메라 기기 지워짐: " .. camera_id(device) .. " (홈캠 기기 새로 고침이나 주변 기기 검색 때 다시 만듦)")
    return
  end
  stop_polling(device)
  cancel_expiry(device)
end

-- 앱의 "주변 기기 검색"에서 호출된다.
-- 홈캠 기기가 이미 있으면 지운 카메라 기기를 다시 만들 수 있게 하고, 마지막 조회 값으로 바로 맞춘다.
local function discovery(driver, _, should_continue)
  local parent = find_device(DEVICE_NETWORK_ID)
  if parent then
    allow_camera_recreate(parent)
    local rtsp = parent:get_field("rtsp")
    if rtsp then
      local ok, err = pcall(sync_cameras, parent, rtsp)
      if not ok then log.error("카메라 기기 맞추기 실패: " .. tostring(err)) end
    end
    return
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

driver = Driver("homecam-rpi-hub", {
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
    [capabilities.videoStream.ID] = {
      [capabilities.videoStream.commands.startStream.NAME] = handle_start_stream,
      [capabilities.videoStream.commands.stopStream.NAME] = handle_stop_stream,
    },
  },
})

log.info("홈캠 Edge 드라이버 " .. VERSION_TEXT .. " 시작")
driver:run()
