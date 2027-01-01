"use strict";
// 홈캠 웹 화면 5/12: 상태 화면.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
// ---------------- 상태 화면 ----------------
function kv(el, rows) {
  el.replaceChildren();
  for (const row of rows) {
    if (!row) continue;   // opt() 로 감춘 줄
    const [k, v] = row;
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = k; dd.textContent = v == null || v === "" ? "-" : v;
    el.append(dt, dd);
  }
}
// 값이 없으면 줄 자체를 감춘다(옛 앱이 보내지 않는 필드)
const opt = (k, v) => (v == null ? null : [k, v]);
const yesno = (v, y = "예", n = "아니오") => (v == null ? "-" : v ? y : n);
// 공기계 앱 업데이트(OTA). 승인은 사람이 공기계 앞에서 한다(웹에는 버튼이 없다)
const OTA_STAGE = {
  offered: "공기계 화면에서 승인을 기다리는 중",
  requested: "승인됨. RPi가 보내는 중",
  downloading: "공기계가 받는 중",
  installing: "공기계에서 설치 중(설치 확인 창을 누르세요)",
  failed: "실패",
};
function otaText(o, c) {
  if (!o || !o.available) {
    return c.update_state === "installing" ? OTA_STAGE.installing : "최신";
  }
  const head = `새 버전 ${o.available}${o.build_date ? ` (빌드 ${o.build_date})` : ""} 있음`;
  let stage = OTA_STAGE[c.update_state] || "공기계에 알리는 중";
  if (o.sending) stage = OTA_STAGE.requested;
  if (c.update_state === "failed") stage = `${OTA_STAGE.failed}(${c.update_error || "-"}). 공기계에서 다시 승인하세요`;
  return `${head} · ${stage}`;
}
// 공기계 자세(IFC-05 orientation_state·orientation_source). 0.3.2 처럼 필드가 없으면 줄을 감춘다
const ORIENT_STATE = {
  ok: "세워져 있음",
  flat: "누워 있어 방향을 알 수 없음",
  waiting: "자세 확인 중",
  no_sensor: "가속도 센서를 쓸 수 없음",
};
function orientText(c, view) {
  if (c.orientation_state == null) return null;
  let t = ORIENT_STATE[c.orientation_state] || c.orientation_state;
  if (typeof c.upright_rotation === "number") t += ` · ${c.upright_rotation}° 돌리면 똑바로`;
  if (c.orientation_source === "saved") t += " · 저장된 방향 사용 중";
  if (view && view.rotation === "auto" && c.upright_rotation == null && c.orientation_state !== "ok")
    t += view.held ? ` (화면은 직전 ${view.effective}° 유지, 맞지 않으면 수동 회전을 쓰세요)` : " (수동 회전을 쓰세요)";
  return t;
}
// 앱 시작 이유(IFC-05 start_reason). 필드가 없는 옛 앱이면 줄을 감춘다
const START_REASON = {
  boot: "공기계 부팅",
  update: "앱 업데이트",
  restart: "앱 다시 시작",
  manual: "직접 켬",
};
function startReasonText(c) {
  if (c.start_reason == null) return null;
  return START_REASON[c.start_reason] || c.start_reason;
}
// 자동 시작 기록(IFC-05 last_auto_start). 필드가 없는 옛 앱이면 줄을 감추고, null 이면 "요청 없음"
const AUTO_TRIGGER = { boot: "부팅", update: "앱 업데이트", restart: "앱 다시 시작" };
const secAfter = (a, k) => (typeof a[k] === "number" && typeof a.received_ms === "number"
  ? `${((a[k] - a.received_ms) / 1000).toFixed(1)}초 뒤` : null);
function autoStartText(c) {
  const a = c.last_auto_start;
  if (a === undefined) return null;
  if (a === null || typeof a !== "object") return "요청 없음";
  const when = typeof a.received_ms === "number" ? `${fmtDay(a.received_ms)} ${fmtTime(a.received_ms, false)}` : "-";
  const trig = AUTO_TRIGGER[a.trigger] || a.trigger || "-";
  const act = secAfter(a, "activity_ms"), svc = secAfter(a, "service_ms");
  const launch = a.launch === "no_overlay" ? "\"다른 앱 위에 표시\" 권한 없음"
    : typeof a.launch === "string" && a.launch.startsWith("failed:") ? `화면 띄우기 실패(${a.launch.slice(7)})` : null;
  let t;
  if (a.service_ms == null) t = `대기 중(${trig})${launch ? ` · ⚠ ${launch}` : ""}`;
  else if (a.activity_ms != null && a.service_reason === a.trigger) t = `성공(${trig}) · 화면 ${act} · 서비스 ${svc}`;
  else if (a.activity_ms == null && a.service_reason === "manual")
    t = `⚠ 자동 시작이 막혀 사람이 켬(${trig})${launch ? ` · ${launch}` : ""} · 서비스 ${svc}`;
  else t = `${trig} · 화면 ${act || "안 뜸"} · 서비스 ${svc}(${START_REASON[a.service_reason] || a.service_reason || "-"})`;
  if (a.notified === false) t += " · 알림 권한 꺼짐";
  return `${t} · ${when}`;
}
function crashText(c) {
  const x = c.last_crash;
  if (x === undefined) return null;
  if (x === null || typeof x !== "object") return "없음";
  const when = typeof x.ts_ms === "number" ? `${fmtDay(x.ts_ms)} ${fmtTime(x.ts_ms, false)}` : "-";
  return `⚠ ${when} · ${x.type || "-"}${x.where ? ` (${x.where})` : ""}`;
}
// 촬영 진단(IFC-05 capture_diag: 마지막 프레임의 노출 시간·ISO·실제 노이즈 제거). 공기계가 보낸 값이라 형을 확인한다.
// 값이 없으면(옛 앱, 카메라 꺼짐) 줄을 감춘다. 관리자 상태에만 실린다(손님 상태에는 camera.capture_diag 가 없음)
const NOISE_MODE = { auto: "자동", off: "끄기", high: "강하게" };
const diagOf = (c) => (c.capture_diag && typeof c.capture_diag === "object" && !Array.isArray(c.capture_diag) ? c.capture_diag : null);
function exposureText(c) {
  const d = diagOf(c);
  if (!d) return null;
  const ms = typeof d.exposure_ms === "number" && Number.isFinite(d.exposure_ms) && d.exposure_ms >= 0
    ? `${+d.exposure_ms.toFixed(1)}ms` : null;
  const iso = Number.isInteger(d.iso) && d.iso >= 0 ? `ISO ${d.iso}` : null;
  return ms || iso ? [ms, iso].filter(Boolean).join(" · ") : null;
}
function noiseText(c) {
  const d = diagOf(c);
  const mode = typeof c.noise_mode === "string" ? (NOISE_MODE[c.noise_mode] || c.noise_mode.slice(0, 16)) : null;
  const real = d && typeof d.noise_reduction === "string" && /^[A-Za-z0-9_-]{1,32}$/.test(d.noise_reduction)
    ? d.noise_reduction : null;
  if (!mode && !real) return null;
  return real ? `${mode || "-"}(카메라 실제: ${real})` : mode;
}
// 야간 모드(IFC-05 night_*): "켜짐(자동) · 1.2 lux · 프레임 10~30". 옛 앱(night_active 없음)이면 줄을 감춘다
const NIGHT_REASON = { off: "", manual: "항상", auto: "자동", no_sensor: "조도 센서 없음" };
const NIGHT_SRC = { camera: "카메라 약 ", sensor: "조도 센서 " };
function nightText(c) {
  if (typeof c.night_active !== "boolean") return null;
  const why = Object.prototype.hasOwnProperty.call(NIGHT_REASON, c.night_reason) ? NIGHT_REASON[c.night_reason] : "";
  const out = [`${c.night_active ? "켜짐" : "꺼짐"}${why ? `(${why})` : ""}`];
  if (typeof c.night_lux === "number" && Number.isFinite(c.night_lux) && c.night_lux >= 0)
    out.push(`${NIGHT_SRC[c.night_source] ?? ""}${+c.night_lux.toFixed(1)} lux`);   // 어느 소스의 값인지(옛 앱은 없음)
  else if (Object.hasOwn(NIGHT_SRC, c.night_source)) out.push(`${NIGHT_SRC[c.night_source].replace(" 약 ", " ").trim()} 모름`);   // 예: 조도 센서 모름(화면 꺼짐)
  const r = c.night_fps_range;
  if (Array.isArray(r) && r.length === 2 && r.every((x) => typeof x === "number" && Number.isFinite(x) && x > 0) && r[0] !== r[1])
    out.push(`프레임 ${+r[0].toFixed(1)}~${+r[1].toFixed(1)}`);
  return out.join(" · ");
}
// 인코더 실제 출력(IFC-05 enc_diag, 지난 10초): "480 / 3900 kbps · 프레임당 16 / 130 kbit · 키프레임 최대 1.0 / 1.0초".
// 고화질이 꺼져 있으면 그쪽은 "-". 형이 틀린 값은 "-", 둘 다 없으면(옛 앱, 카메라 꺼짐) 줄을 감춘다
function encText(c) {
  const d = c.enc_diag;
  if (!d || typeof d !== "object" || Array.isArray(d)) return null;
  const side = (k) => (d[k] && typeof d[k] === "object" && !Array.isArray(d[k]) ? d[k] : null);
  const lq = side("lq"), hq = side("hq");
  if (!lq && !hq) return null;
  const num = (o, k, f) => {
    const v = o?.[k];
    return typeof v === "number" && Number.isFinite(v) && v >= 0 ? f(v) : "-";
  };
  const pair = (k, f) => `${num(lq, k, f)} / ${num(hq, k, f)}`;
  return [`${pair("kbps", (v) => String(Math.round(v)))} kbps`,
          `프레임당 ${pair("kbit_per_frame", (v) => String(+v.toFixed(1)))} kbit`,
          `키프레임 최대 ${pair("key_max_ms", (v) => (v / 1000).toFixed(1))}초`].join(" · ");
}
// 초점(IFC-05 focus_*). 필드가 없는 옛 앱이면 줄을 감춘다
const FOCUS_MODE = { auto: "자동", point: "지점 지정", far: "먼 곳" };
const FOCUS_STATE = {
  inactive: "쉬는 중", scanning: "맞추는 중", focused: "맞음", unfocused: "못 맞춤",
  locked: "맞음", not_focused: "맞지 않음", unknown: "알 수 없음",   // locked: 맞춘 뒤 고정(once·먼 곳)
};
function focusText(c) {
  if (c.focus_mode == null) return null;
  let t = FOCUS_MODE[c.focus_mode] || c.focus_mode;
  if (c.focus_mode === "point" && typeof c.focus_x === "number" && typeof c.focus_y === "number")
    t += ` (${Math.round(c.focus_x * 100)}%, ${Math.round(c.focus_y * 100)}%)`;
  if (c.focus_state) t += ` · ${FOCUS_STATE[c.focus_state] || c.focus_state}`;
  if (typeof c.focus_distance_dpt === "number")
    t += ` · ${c.focus_distance_dpt <= 0 ? "무한대" : `약 ${(1 / c.focus_distance_dpt).toFixed(1)}m`}`;
  // 진단(IFC-05 focus_diag): 카메라가 실제로 쓴 AF 방식, 지점 초점 once 의 마지막 훑기
  const d = c.focus_diag && typeof c.focus_diag === "object" ? c.focus_diag : null;
  if (d && d.af_mode) t += ` · AF ${d.af_mode}`;
  if (c.focus_mode === "point" && d && typeof d.af_trigger_ms === "number")
    t += ` · 마지막 훑기 ${fmtAgo((Date.now() - d.af_trigger_ms) / 1000)}`;
  return t;
}
function renderStatus(s, sys) {
  if (s) {
    const c = s.camera || {};
    $("st-camera-title").textContent = camSel.name() ? `공기계 · ${camSel.name()}` : "공기계";
    const many = (s.cams || []).length > 1;
    $("st-cams-card").hidden = !many;
    if (many) kv($("st-cams"), s.cams.map((x) => [x.name, `${x.ok === true ? "정상" : x.ok === false ? "끊김" : "확인 중"}${x.call_accept === false ? " · 통화 받기 꺼짐" : ""}`]));
    kv($("st-camera"), [
      ["연결", c.ok === true ? "정상" : c.ok === false ? "끊김" : "확인 중"],
      ["RPi 허용", camRejectText(s.cam_reject)],
      ["마지막 소식", fmtAgo(c.last_seen_s)],
      ["배터리 온도", c.battery_temp_c != null ? `${c.battery_temp_c}℃` : null],
      ["발열 단계", thermalText(c.thermal_status)],
      ["배터리", c.battery_pct != null ? `${c.battery_pct}%${c.plugged ? " (전원 연결)" : ""}` : null],
      ["남은 저장 공간", fmtBytes(c.storage_free_bytes)],
      ["녹화 용량 한도", fmtBytes(c.quota_bytes)],
      ["저화질 사용량", fmtBytes(c.lq_used_bytes)],
      ["고화질 사용량", fmtBytes(c.hq_used_bytes)],
      ["가장 오래된 저화질", c.lq_oldest_ms ? `${fmtDay(c.lq_oldest_ms)} ${fmtTime(c.lq_oldest_ms, false)}` : null],
      ["렌즈", lensStatusText(c)],
      opt("초점", focusText(c)),
      opt("소리 무음", c.record_audio === false ? "켬(녹화·실시간 무음)" : c.record_audio === true ? "꺼짐" : null),
      opt("공기계 자세", orientText(c, s.view)),
      ["프레임(저화질 / 고화질)", c.lq_fps != null ? `${c.lq_fps} / ${c.hq_fps ?? "-"}` : null],
      opt("노출", exposureText(c)),
      opt("노이즈 제거", noiseText(c)),
      opt("야간 모드", nightText(c)),
      opt("인코더(저화질 / 고화질)", encText(c)),
      opt("카메라 능력", cameraCapsText(c)),
      ["고화질 이벤트 녹화", `${yesno(c.hq_enabled, "켜짐", "꺼짐")}${c.hq_recording ? " · 지금 녹화 중" : ""}`],
      opt("호흡수 추정 처리", breathLoadText(c)),
      opt("호흡 움직임 진단", breathDiagText(c)),
      opt("호흡 판정 진단", breathEvalText(c)),
      opt("호흡 분석 크게(시험용)", breathHiresText(c)),
      opt("움직임 감지 평상시", motionNoiseText(c)),
      // 형식이 틀려 버린 호흡 메시지 수(RPi 가 켜진 뒤, 고른 공기계). 0이면 숨김
      opt("호흡 메시지 버림", Number.isInteger(s.breath_dropped) && s.breath_dropped > 0 ? `${s.breath_dropped}번(형식이 틀림)` : null),
      ["영상통화", c.call_active == null ? null : c.call_active ? "통화 중" : "없음"],
      opt("기종", typeof c.device_model === "string" && c.device_model ? c.device_model : null),
      ["앱 버전", c.app_version ? `${c.app_version}${c.build_date ? ` · 빌드 ${c.build_date}` : ""}` : null],
      ["앱 업데이트", otaText(s.ota, c)],
      opt("앱 시작 이유", startReasonText(c)),
      opt("자동 시작", autoStartText(c)),
      opt("마지막 비정상 종료", crashText(c)),
    ]);
    kv($("st-detect"), [
      ["움직임", `${s.motion === "active" ? "감지됨" : "없음"} (누적 ${s.motion_seq})`],
      ["소리", `${s.sound === "detected" ? "감지됨" : "없음"} (누적 ${s.sound_seq})`],
      ["영상통화 허용", `${s.call_enabled ? `켜짐 (${s.call_allow_remaining_s}초 남음)` : "꺼짐"} · SmartThings에서 켬`],
      ["허브 요청", hubRejectText(s.hub_reject)],
      ["허브 마지막 조회", hubPollText(s.hub_last_poll_s)],
    ]);
    const camName = (id) => ((s.cams || []).find((x) => x.id === (id || (s.cams || [])[0]?.id)) || {}).name;
    kv($("st-recent"), (s.recent || []).slice(0, 10).map((r) => [
      `${fmtDay(r.time_ms)} ${fmtTime(r.time_ms)}`,
      `${r.kind === "motion" ? "움직임" : "소리"}${(s.cams || []).length > 1 ? ` · ${camName(r.cam)}` : ""}`,
    ]));
    if (!(s.recent || []).length) kv($("st-recent"), [["없음", ""]]);
  }
  if (sys) {
    kv($("st-rpi"), [
      ["CPU 온도", sys.cpu_temp_c != null ? `${sys.cpu_temp_c}℃` : null],
      ["부하(1분)", sys.load1],
      ["메모리 여유", sys.mem_available_bytes != null ? `${fmtBytes(sys.mem_available_bytes)} / ${fmtBytes(sys.mem_total_bytes)}` : null],
      ["서버 메모리", fmtBytes(sys.server_rss_bytes)],
      ["전압 부족 기록", sys.throttled == null ? null : sys.throttled === "0x0" ? "없음" : sys.throttled],
      ["켜진 시간", sys.uptime_s != null ? `${Math.floor(sys.uptime_s / 86400)}일 ${Math.floor(sys.uptime_s % 86400 / 3600)}시간` : null],
      ["손님 모드", !lastState?.role ? null : role.set ? "켜짐" : "꺼짐(관리자 암호 없음)"],
    ]);
    if (sys.version) $("app-version").textContent = `홈캠 ${sys.version} · 빌드 ${sys.build_date}`;
    const t = sys.tls || {};
    $("tls-card").hidden = !t.enabled;
    if (t.enabled) {
      kv($("st-tls"), [
        ["서버 인증서 남은 기간", t.cert_days_left == null ? null
          : `${t.cert_days_left}일${t.cert_days_left < 60 ? " (곧 만료, 갱신 필요)" : ""}`],
        ["CA 지문(SHA-256)", t.ca_sha256],
      ]);
    }
  }
}
async function refreshStatus() {
  renderStatus(lastState, null);
  try { renderStatus(null, await apiJson("/api/system")); } catch (_) {}
  refreshAudit();
}

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("status");   // 읽힘 표시(app-start.js 가 본다)
