-- 홈캠 SmartThings 영상 시험 드라이버(ST-04 재검토 1단계, 시험 전용)
-- 질문 하나: 우리 Edge 드라이버가 RTSP 주소를 videoStream 으로 넘기면 SmartThings 앱의 카메라 그룹에서 재생되는가.
-- - 기기 설정 rtspUrl 의 주소를 startStream 때 stream.InHomeURL 로 낸다(참고: toddaustin07/Edge-ONVIF-Driver handle_stream)
-- - 카메라 그룹은 카메라가 두 대 이상이어야 만들 수 있어, 주변 기기 검색 한 번에 시험 기기 하나씩(최대 4대) 만든다
-- - 주소에 id:pw 가 들어 있을 수 있으므로 로그에는 주소를 그대로 찍지 않는다
local capabilities = require "st.capabilities"
local Driver = require "st.driver"
local log = require "log"

local MAX_DEVICES = 4
local PREFIX = "homecam-st-video-test-"

local function redact(url)
  if type(url) ~= "string" or url == "" then return "(비어 있음)" end
  local scheme, rest = url:match("^(%a[%w+.-]*)://(.*)$")
  if not scheme then return "(rtsp:// 형식 아님)" end
  rest = rest:gsub("^.*@", "***@")                -- id:pw 가림. 마지막 @ 까지(비밀번호에 / 나 @ 가 있어도 안 보이게)
  local host = rest:match("^([^/]*)") or ""
  return scheme .. "://" .. host .. "/..."
end

local function valid(url)
  return type(url) == "string" and url:match("^rtsps?://[^%s]+$") ~= nil
end

local function emit_stream(device, url)
  device:emit_event(capabilities.videoStream.stream(
    { InHomeURL = url or "", OutHomeURL = "" },   -- 집 밖 주소는 쓰지 않는다(시험 범위)
    { visibility = { displayed = false } }))
end

local function handle_stream(_, device, command)
  local url = device.preferences.rtspUrl
  if command.command == "startStream" then
    if valid(url) then
      log.info(string.format("[%s] startStream → %s", device.label, redact(url)))
      emit_stream(device, url)
    else
      log.warn(string.format("[%s] startStream: 설정의 RTSP URL이 비었거나 형식이 아닙니다", device.label))
      emit_stream(device, "")
    end
  else
    log.info(string.format("[%s] %s", device.label, command.command))
    emit_stream(device, "")
  end
end

local function discovery(driver, _, should_continue)
  local used = {}
  for _, d in ipairs(driver:get_devices()) do used[d.device_network_id] = true end
  for i = 1, MAX_DEVICES do
    local dni = PREFIX .. i
    if not used[dni] then
      log.info("시험 카메라 만들기: " .. i)
      driver:try_create_device({
        type = "LAN",
        device_network_id = dni,
        label = "영상 시험 " .. i,
        profile = "homecam-st-video-test.v1",
        manufacturer = "homecam-test",
        model = "st-video-test",
        vendor_provided_label = "Homecam ST Video Test",
      })
      return   -- 검색 한 번에 한 대
    end
  end
  log.info("시험 카메라가 이미 " .. MAX_DEVICES .. "대입니다")
end

local function device_init(_, device)
  log.info(string.format("[%s] init, RTSP URL %s", device.label, redact(device.preferences.rtspUrl)))
end

local function info_changed(_, device, _, args)
  local old = args.old_st_store and args.old_st_store.preferences or {}
  if old.rtspUrl ~= device.preferences.rtspUrl then
    log.info(string.format("[%s] RTSP URL 바뀜: %s", device.label, redact(device.preferences.rtspUrl)))
  end
end

local driver = Driver("homecam-st-video-test", {
  discovery = discovery,
  lifecycle_handlers = { init = device_init, infoChanged = info_changed },
  supported_capabilities = { capabilities.videoStream },
  capability_handlers = {
    [capabilities.videoStream.ID] = {
      [capabilities.videoStream.commands.startStream.NAME] = handle_stream,
      [capabilities.videoStream.commands.stopStream.NAME] = handle_stream,
    },
  },
})

driver:run()
