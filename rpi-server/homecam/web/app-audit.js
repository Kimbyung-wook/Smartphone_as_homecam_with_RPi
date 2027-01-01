"use strict";
// 홈캠 웹 화면 6/13: 최근 접속 기록.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
// ---------------- 최근 접속 기록(감사 로그) ----------------
// RPi가 남긴 기록(/api/audit)을 그대로 보여 준다. 쿠키 대신 세션 별명(sid)으로 같은 기기를 묶어 본다
const AUDIT_TEXT = {
  server_start: "RPi 서버 시작", login_ok: "로그인", login_fail: "로그인 실패(비밀번호 틀림)",
  login_blocked: "로그인 막힘(실패가 많음)", logout: "로그아웃", no_session: "로그인 없이 접근",
  session_expired: "만료된 로그인으로 접근", session_bad: "잘못된 로그인 쿠키", session_revoked: "로그아웃한 로그인으로 접근",
  origin_denied: "다른 사이트에서 온 요청 거부", live_start: "실시간 시청 시작", live_end: "실시간 시청 끝",
  rec_view: "녹화 보기", config_change: "공기계 설정 변경", view_change: "화면 회전·반전 변경",
  call_start: "영상통화 걸기", call_hangup: "영상통화 끊기", ca_download: "인증서 받기",
  hub_seen: "허브 조회", hub_denied: "허용 안 된 곳의 허브 요청", hub_token_bad: "허브 토큰 틀림",
  hub_call_enable: "허브: 영상통화 허용", cam_connected: "공기계 연결", cam_disconnected: "공기계 끊김",
  cam_auto_start: "공기계 앱 자동 시작", cam_crash: "공기계 앱 비정상 종료",
  cam_auth_rejected: "공기계가 RPi 요청 거절", ota_published: "앱 업데이트 게시", ota_offered: "공기계에 앱 업데이트 알림",
  ota_approved: "공기계에서 앱 업데이트 승인", ota_apk_sent: "공기계에 앱 파일 보냄",
  ota_failed: "앱 업데이트 실패", ota_installed: "앱 업데이트 설치됨", server_stop: "RPi 서버 종료",
  thumb_view: "녹화 썸네일 보기", timeline_view: "녹화 타임라인 보기", logout_others: "다른 기기 모두 로그아웃",
  conn_limit: "동시 연결이 너무 많아 끊음", call_allow_off: "영상통화 허용 꺼짐", audit_download: "접속 기록 내려받기",
  cam_access: "공기계 접근 거절", cam_access_ok: "공기계 접근(정상, 하루 한 번)",
  rtsp_start: "SmartThings 앱 시청 시작(RTSP)", rtsp_end: "SmartThings 앱 시청 끝(RTSP)",
  rtsp_denied: "RTSP 접속 거절",
  elevate_ok: "관리자로 올림", elevate_fail: "관리자 암호 틀림", elevate_blocked: "관리자 암호 시도 막힘",
  elevate_session_revoked: "관리자 암호가 틀려 로그아웃", demote: "손님으로 내림", role_denied: "손님이 관리자 기능 요청(거절)",
  admin_extend: "관리자 시간 30분 연장", face_count_reset: "얼굴 잡힘 세기 다시 세기",
  breath_rec_start: "점 움직임 기록 시작", breath_rec_stop: "점 움직임 기록 멈춤",
  breath_rec_download: "점 움직임 기록 내려받기", breath_rec_delete: "점 움직임 기록 지우기",
  breath_series_clear: "호흡 그래프 지우기",
  audit_skipped: "기록 생략(하루 한도)", audit_pruned: "오래된 접속 기록 지움", admin_expired: "관리자 시간 끝남",
};
// 관리자 조작(보기 "관리자 조작"): 관리자 세션이 바꾸거나 명령한 일
const AUDIT_ADMIN_OPS = new Set(["config_change", "view_change", "call_start", "call_hangup", "logout_others", "admin_extend",
  "face_count_reset", "breath_rec_start", "breath_rec_stop", "breath_rec_download", "breath_rec_delete", "breath_series_clear", "audit_download",
  "elevate_ok", "demote"]);
// 설정 변경 기록(config_change·view_change changes)의 항목 이름과 값 모양. 모르는 항목은 영문 이름 그대로
const AUDIT_FIELD = {
  zoom: ["줌", "배"], lens_id: ["렌즈"], fps: ["fps"], lq_width: ["저화질 가로"], lq_height: ["저화질 세로"],
  hq_width: ["고화질 가로"], hq_height: ["고화질 세로"], lq_bitrate: ["저화질 비트레이트"], hq_bitrate: ["고화질 비트레이트"],
  lq_segment_s: ["저화질 파일 길이", "초"], pre_buffer_s: ["감지 전 저장", "초"], post_roll_s: ["감지 뒤 더 녹화", "초"],
  max_event_s: ["고화질 파일 최대 길이", "초"], lq_quota_gb: ["저화질 용량", "GB"], total_quota_gb: ["전체 녹화 용량", "GB"],
  min_free_gb: ["남길 빈 공간", "GB"], lq_retention_days: ["저화질 보관", "일"], motion_enabled: ["움직임 감지"],
  motion_sensitivity: ["움직임 민감도"], motion_zones: ["움직임 감지 구역"], sound_enabled: ["소리 감지"],
  sound_threshold_dbfs: ["소리 문턱", "dBFS"], sound_min_ms: ["문턱을 넘는 시간", "ms"], record_audio: ["소리 녹음"],
  night_mode: ["야간 모드"], night_source: ["야간 밝기 기준"], night_on_lux: ["야간 켜는 밝기", "lux"],
  night_off_lux: ["야간 끄는 밝기", "lux"], night_hold_s: ["야간 유지 시간", "초"], noise_mode: ["노이즈 제거"],
  focus_mode: ["초점 방식"], focus_af: ["초점 AF"], focus_x: ["초점 가로"], focus_y: ["초점 세로"],
  thermal_guard: ["과열 보호"], call_accept: ["통화 받기"], breath_enabled: ["호흡 측정"], breath_roi: ["호흡 측정 영역"],
  breath_tune: ["호흡 측정 시험 설정"], breath_hires: ["분석 출력 키우기"], face_count_enabled: ["얼굴 잡힘 세기"],
  rotation: ["화면 회전"], flip_h: ["좌우 반전"], flip_v: ["상하 반전"], other: ["알 수 없는 항목"],
};
// 표에서 이름 찾기: 표 자신의 키만(AUD-04: constructor·toString 같은 이름이 Object 속성을 읽지 않게)
const ownName = (table, k) => (typeof k === "string" && Object.hasOwn(table, k) ? table[k] : undefined);
const AUDIT_RESULT = { bad_body: "읽을 수 없는 요청", call_not_enabled: "영상통화 허용 꺼짐", call_not_accepted: "통화 받기 꺼짐" };
// 값 하나를 읽기 쉽게. null 은 이전 값을 모르면 "모름", 아니면 "없음". 글자는 길이를 자른다(화면에는 textContent 로만)
function auditValue(k, v, unknown) {
  if (v === null || v === undefined) return unknown ? "모름" : "없음";
  if (typeof v === "boolean") return v ? "켬" : "끔";
  if (k === "rotation") return v === "auto" ? "자동" : `${v}°`;
  const unit = (ownName(AUDIT_FIELD, k) || [])[1];
  if (typeof v === "number") return `${v}${unit || ""}`;
  return String(v).slice(0, 80);
}
function auditChanges(it) {
  const ch = it.changes;
  if (!ch || typeof ch !== "object" || Array.isArray(ch)) return null;
  const unknown = it.before_unknown === true;
  const parts = Object.entries(ch).slice(0, 40).map(([k, v]) => {
    const name = (ownName(AUDIT_FIELD, k) || [k])[0];
    return Array.isArray(v) && v.length === 2 ? `${name} ${auditValue(k, v[0], unknown)} → ${auditValue(k, v[1], false)}` : `${name} 바뀜`;
  });
  return parts.length ? parts.join(", ") + (unknown ? " (이전 값을 읽지 못함)" : "") : null;
}
// 어느 공기계: 설정에 붙인 이름(공기계 이름과 다르면 괄호에 cam1 등)
function auditCam(it) {
  if (typeof it.cam_name === "string" && it.cam_name) return it.cam && it.cam !== it.cam_name ? `${it.cam_name}(${it.cam})` : it.cam_name;
  return typeof it.cam === "string" ? it.cam : "";
}
// 공기계 접근 결과(IFC SSE access.result, 공기계가 RPi 를 거절한 오류 코드)
const CAM_RESULT = {
  ip_not_allowed: "허용 IP 밖", token_bad: "토큰 틀림", too_many_failures: "실패가 많아 막음", token_not_set: "공기계 토큰 미설정",
  token: "토큰 틀림",
};
// RPi 가 허브 요청을 거절하는 중(설정 실수 찾기). "RPi 허용" 줄과 같은 방식. 거절이 없으면 줄을 감춘다
function hubRejectText(r) {
  if (!r) return null;
  const why = r.why === "ip_not_allowed" ? `허용 목록에 없는 주소(${r.ip})에서 온 허브 요청을 RPi가 거절함(설정의 [hub] allow에 허브 주소 확인)`
    : r.why === "token_bad" ? `허브 토큰이 틀려 RPi가 거절함(${r.ip}, 드라이버와 RPi의 허브 토큰 확인)`
    : r.why === "sig_bad" ? `허브 서명이 틀려 RPi가 거절함(${r.ip}, 드라이버와 RPi의 허브 토큰 확인)`
    : r.why === "unsigned" ? `서명 없는 허브 요청을 RPi가 거절함(${r.ip}, 드라이버 업데이트 확인)`
    : `RPi가 허브 요청을 거절함(${r.why}, ${r.ip})`;
  return `⚠ ${why} · ${fmtAgo(r.since_s)}부터${r.count > 1 ? ` · ${r.count}번` : ""}`;
}
// 허브는 5초마다 조회한다. 1분 넘게 없으면 경고
// 호흡수 추정 처리 부담(IFC-05, 앞 10초 구간): 0.1초 분석 한 번의 평균·최대 처리 시간, 일한 비율, 넣은·건너뛴 프레임.
// 꺼져 있으면(breath_enabled 거짓) 칸을 보이지 않는다. 값을 모르는 옛 앱도 마찬가지
function breathLoadText(c) {
  if (c.breath_enabled !== true) return null;
  const n = (v, u) => (typeof v === "number" ? `${Math.round(v * 10) / 10}${u}` : null);
  const t = [n(c.breath_ms_avg, "ms 평균"), n(c.breath_ms_max, "ms 최대"), n(c.breath_busy_pct, "% 사용"),
             typeof c.breath_frames === "number" ? `${Math.round(c.breath_frames / 10)}fps` : null,
             typeof c.breath_skipped === "number" ? `건너뜀 ${c.breath_skipped}${typeof c.breath_skipped_total === "number" ? ` (누적 ${c.breath_skipped_total})` : ""}` : null,
             Array.isArray(c.breath_stabilization_off) && c.breath_stabilization_off.length
               ? `손떨림 보정 끔: ${c.breath_stabilization_off.map((k) => ({ video: "영상", optical: "광학" }[k] || k)).join("·")}` : null];
  return t.filter(Boolean).join(" · ") || "재는 중";
}
// 호흡 MOVING 까닭(IFC-05 breath_diag, 앞 10초): 숫자만 그대로. 숫자가 아닌 값은 보이지 않는다
function breathDiagText(c) {
  const d = c.breath_diag;
  if (c.breath_enabled !== true || !d || typeof d !== "object" || Array.isArray(d)) return null;
  const n = (k) => (typeof d[k] === "number" && Number.isFinite(d[k]) ? +d[k].toFixed(2) : "-");
  const by = d.moving_by && typeof d.moving_by === "object" ? d.moving_by : {};
  const b = (k) => (typeof by[k] === "number" && Number.isFinite(by[k]) ? by[k] : "-");
  return `분석 ${n("steps")}회 중 MOVING ${n("moving_steps")} · 점 ${n("points_avg")} (따라감 ${n("tracked_avg")}) · `
    + `움직인 점 평균 ${n("moved_avg")} 최대 ${n("moved_max")} · 놓친 점 평균 ${n("lost_avg")} 최대 ${n("lost_max")} · `
    + `공통 이동 최대 ${n("common_px_max")}px · 기준 ${n("limit")} · `
    + `${n("fps")}fps · 묶음당 ${n("bucket_frames_avg")}프레임 · 밝기 평균 ${n("luma_avg")} 최저 ${n("luma_min")} · `
    + `까닭: 움직임 ${b("moved")} · 놓침 ${b("lost")} · 공통 ${b("common")} · 점 부족 ${b("few_points")} · 움직임 감지 ${b("detector")}`;
}
// 호흡 판정 단계(IFC-05 breath_diag 의 step_by·evals·eval_by·restart_by·last_eval, 앱 다음 판, 앞 10초): 왜 숫자가 안 나오는지.
// 호흡수·주파수는 넣지 않는다. 0인 까닭은 뺀다. 모르는 까닭은 영문 소문자 이름만 그대로(그 밖의 키·숫자가 아닌 값은 버림).
// 옛 앱(이 필드가 하나도 없음)이면 줄을 숨긴다
const BREATH_EVAL_NAME = {
  measuring: "측정", confirming: "확인 중", collecting: "모으는 중", few_features: "점 부족", moving: "움직임",
  no_periodic_motion: "주기 없음", incoherent: "점마다 따로 움직임", irregular: "불규칙", signal_faded: "신호 약해짐",
  background_same_rhythm: "배경도 같은 리듬", unstable_features: "점 흔들림(잡음)", too_dark: "너무 어두움",
  no_reference: "흔들림 기준 부족", invalid_value: "계산 오류",
};
// 이어 재기(IFC-05 breath_diag.join_by)·자리 잡힘 보기(settle_by) 결과 이름(앱 BreathReport JOINS·SETTLES). 모르는 키는 영문 그대로.
// 0.3.38 앱의 not_measuring 은 늘 0이라 빠진다
const BREATH_JOIN_NAME = {
  joined: "이음", short_pre: "앞부분이 짧음", repeat: "되풀이", long: "오래 움직임", common: "통째 흔들림",
  few_points: "점이 적음", tracked: "점을 잃음", reference: "기준 어긋남", offset: "자리가 달라짐",
};
const BREATH_SETTLE_NAME = { joined_late: "늦게 이음", trimmed: "앞부분 버림", none: "버릴 것 없음" };
const BREATH_RESTART_NAME = { motion: "뒤척임·흔들림", stale: "기준 영상 낡음", lost_at_start: "처음부터 놓침", few_points: "점 부족", bad_reference: "기준 화면 어긋남" };
// 분석 출력 키우기(IFC-05 breath_hires, 관리자 시험판). 키가 없으면(옛 앱) 줄을 숨기고, null(카메라 꺼짐)은 "모름".
// 아는 이름은 한국어로, 모양이 맞는 모르는 이름은 그대로, 그 밖의 글자·목록·dict 는 "?". 숫자는 범위를 검사한다
const HIRES_STATE_NAME = { off: "꺼짐", standby: "기다림", active: "동작 중", scaled: "줄여서 동작", fallback: "되돌아감" };
const HIRES_REASON_NAME = {
  no_size: "맞는 크기 없음", not_supported: "기기가 구성을 지원하지 않음", config_failed: "세션 구성 실패",
  no_frames: "큰 화면이 프레임을 주지 않음", low_fps: "분석 프레임 부족", error: "처리 중 오류",
  remembered: "전에 실패한 크기뿐", thermal: "과열로 내려옴(앱을 다시 켜거나 설정을 껐다 켜야 다시 시도)",
  no_roi: "측정 영역 없음", crop_over_cap: "영역이 처리 한도를 넘음",   // crop_over_cap: 지금 후보 크기에서는 나오지 않음(IFC-05)
  too_slow: "분석이 버거워 한 단계 작게",
};
const HIRES_SHOW_MAX = 10;
const safeName = (v, names) => (typeof v === "string" && /^[a-z_]{1,32}$/.test(v) ? (Object.hasOwn(names, v) ? names[v] : v) : "?");
const numIn = (v, hi, nd = 1) => (typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= hi ? `${+v.toFixed(nd)}` : null);
const sizeIn = (v) => (Array.isArray(v) && v.length === 2 && v.every((x) => Number.isInteger(x) && x > 0 && x <= 100000) ? `${v[0]}x${v[1]}` : null);
function breathHiresText(c) {
  if (!("breath_hires" in c)) return null;
  const h = c.breath_hires;
  if (!h || typeof h !== "object" || Array.isArray(h)) return "모름";
  const t = [safeName(h.state, HIRES_STATE_NAME)];
  if (h.reason != null) t.push(`까닭: ${safeName(h.reason, HIRES_REASON_NAME)}`);
  if (h.size != null) {
    const sc = numIn(h.scale, 100, 2);
    t.push(`큰 화면 ${sizeIn(h.size) || "?"}${sc ? `(${sc}배)` : ""}`);
  }
  if (c.analysis_size != null) t.push(`지금 분석 ${sizeIn(c.analysis_size) || "?"}`);
  const af = numIn(h.analysis_fps, 1000), lf = numIn(h.lq_fps, 1000);
  if (af || lf) t.push(`분석 ${af ?? "?"}fps / 저화질 ${lf ?? "?"}fps`);
  const n = numIn(h.scaled_frames, 1e6, 0), avg = numIn(h.scale_ms_avg, 1e5), max = numIn(h.scale_ms_max, 1e5);
  if (n && n !== "0") t.push(`줄이기 ${n}장 · 평균 ${avg ?? "?"}ms · 최대 ${max ?? "?"}ms`);
  const kb = numIn(h.breath_copy_kb, 1e6);
  if (kb) t.push(`호흡 복사 ${kb}kB`);
  if (Array.isArray(h.remembered) && h.remembered.length) {
    const r = h.remembered.slice(0, HIRES_SHOW_MAX).map((x) => {
      const m = typeof x === "string" ? /^(\d{1,5}x\d{1,5}):([a-z_]{1,32})$/.exec(x) : null;
      return m ? `${m[1]} ${safeName(m[2], HIRES_REASON_NAME)}` : "?";
    });
    if (h.remembered.length > HIRES_SHOW_MAX) r.push(`외 ${h.remembered.length - HIRES_SHOW_MAX}개`);
    t.push(`기억한 실패: ${r.join(", ")}`);
  }
  return t.join(" · ");
}
// 움직임 감지 평상시 수준(IFC-05 motion_noise, 앞 10초). 키가 없으면 숨기고 null 은 "모름"
function motionNoiseText(c) {
  if (!("motion_noise" in c)) return null;
  const m = c.motion_noise;
  if (!m || typeof m !== "object" || Array.isArray(m)) return "모름";
  const src = { camera: "카메라 640x480", scaled: "줄인 640x480" }[typeof m.source === "string" ? m.source : ""] || "?";
  return `${src} · ${numIn(m.frames, 1e6, 0) ?? "?"}장 · 칸 차이 평균 ${numIn(m.cell_diff_avg, 255, 2) ?? "?"}`
    + ` · 95% ${numIn(m.cell_diff_p95, 255, 2) ?? "?"} · 바뀐 칸 ${numIn(m.level_avg, 100, 2) ?? "?"}%`;
}
function breathEvalText(c) {
  const d = c.breath_diag;
  if (c.breath_enabled !== true || !d || typeof d !== "object" || Array.isArray(d)) return null;
  if (!["step_by", "evals", "eval_by", "restart_by", "last_eval", "join_by", "settle_by", "trimmed_s_max"].some((k) => k in d)) return null;   // 옛 앱
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? +v.toFixed(2) : null);
  const name = (k, names) => names[k] || (/^[a-z_]{1,32}$/.test(k) ? k : null);
  const counts = (o, names) => {
    if (!o || typeof o !== "object" || Array.isArray(o)) return "";
    return Object.keys(o).map((k) => [name(k, names), num(o[k])]).filter(([n, v]) => n && v)   // 0·숫자 아님·이상한 키는 뺀다
      .map(([n, v]) => `${n} ${v}`).join(" · ");
  };
  const t = [];
  t.push(`판정 ${num(d.evals) ?? "-"}회`);
  const e = counts(d.eval_by, BREATH_EVAL_NAME); if (e) t.push(`결과: ${e}`);
  const st = counts(d.step_by, BREATH_EVAL_NAME); if (st) t.push(`판정 전 멈춤: ${st}`);
  const r = counts(d.restart_by, BREATH_RESTART_NAME); if (r) t.push(`다시 고름: ${r}`);
  const jn = counts(d.join_by, BREATH_JOIN_NAME); if (jn) t.push(`이어 재기: ${jn}`);
  const se = counts(d.settle_by, BREATH_SETTLE_NAME); if (se) t.push(`자리 잡기: ${se}`);
  const tr = num(d.trimmed_s_max); if (tr && tr > 0) t.push(`버린 길이 최대 ${tr}초`);   // 0·숫자 아님은 숨김
  const l = d.last_eval;
  if (l && typeof l === "object" && !Array.isArray(l)) {
    const v = (k) => num(l[k]) ?? "-";
    const why = typeof l.reason === "string" ? name(l.reason, BREATH_EVAL_NAME) : null;
    // still_amp_px: 무리 밖 점의 숨 주기 진폭(그 자리의 잡음). 옛 앱(키 없음)은 이 부분만 뺀다
    const still = "still_amp_px" in l ? ` · 주변 ${v("still_amp_px")}px` : "";
    t.push(`마지막 판정: ${why || "-"} · 무리 ${v("group")}점 진폭 ${v("group_amp_px")}px${still} · 봉우리 비율 ${v("peak_ratio")} · `
      + `자기상관 ${v("autocorr")} · 주성분 몫 ${v("explained")} · 뺀 무리 ${v("excluded")} · `
      + `진폭 점 ${v("amp_points")} · 비율 점 ${v("ratio_points")} · 기준 맞음 ${v("ref_avg")}`);
  } else if ("last_eval" in d) t.push("마지막 판정 없음");
  return t.join(" · ");
}
// 카메라 능력(IFC-05 camera_caps, 앱 다음 판, 지금 렌즈): 큰 분석 스트림을 더할 수 있는지 보는 값. 키가 없으면(옛 앱) 줄을 숨기고,
// null(카메라 꺼짐·조회 전)은 "모름". 숫자·참거짓·아는 이름만 쓰고 그 밖의 글자는 "?"로 둔다. 4:3 크기는 앞 10개까지(나머지는 개수)
const CAPS_SHOW_MAX = 10;
function cameraCapsText(c) {
  if (!("camera_caps" in c)) return null;
  const k = c.camera_caps;
  if (!k || typeof k !== "object" || Array.isArray(k)) return "모름";
  const int = (v, hi) => (Number.isInteger(v) && v >= 0 && v <= hi ? v : null);
  const size = (v) => (Array.isArray(v) && v.length === 2 && v.every((x) => int(x, 100000) > 0) ? `${v[0]}x${v[1]}` : null);
  const lv = k.hardware_level;
  const t = [typeof lv === "string" && /^([a-z_0-9]{1,16})$/.test(lv) ? lv : lv == null ? "수준 모름" : "?"];
  const mps = int(k.max_proc_streams, 64);
  t.push(mps != null ? `동시 처리 ${mps}개` : "동시 처리 모름");
  t.push(`지금 분석 ${size(k.analysis_size) || "모름"}`);
  if (k.three_streams === false) t.push("지금 구성 지원 안 함으로 답함");
  else if (k.three_streams == null) t.push("지금 구성 지원 모름");
  const yn = (v, a, b) => (v === true ? a : v === false ? b : "모름");
  if (Array.isArray(k.yuv_4_3)) {
    const ys = k.yuv_4_3.slice(0, CAPS_SHOW_MAX).map((y) => {
      const sz = y && typeof y === "object" ? size(y.size) : null;
      if (!sz) return "?";
      const fps = y.fps30 === true ? "30fps" : y.fps30 === false ? "30fps 안 됨" : "30fps 모름";
      return `${sz}(${fps}, 넷째 ${yn(y.four_streams, "가능", "불가")})`;
    });
    if (!ys.length) ys.push("4:3 크기 없음");
    if (k.yuv_4_3.length > CAPS_SHOW_MAX) ys.push(`외 ${k.yuv_4_3.length - CAPS_SHOW_MAX}개`);
    t.push(...ys);
  } else t.push("4:3 크기 모름");
  if (k.error != null) t.push(`조회 실패(${typeof k.error === "string" && /^[A-Za-z0-9_.$]{1,64}$/.test(k.error) ? k.error : "?"})`);
  return t.join(" · ");
}
function hubPollText(s) {
  if (s == null) return "아직 없음";
  return s > 60 ? `⚠ ${fmtAgo(s)} (허브가 조회하지 않음)` : fmtAgo(s);
}
function camRejectText(r) {
  if (!r) return null;
  const why = r.code === "ip_not_allowed" ? "공기계가 RPi 주소를 허용하지 않음(공기계 화면에서 허용 목록 확인)"
    : r.code === "too_many_failures" ? "공기계가 실패가 많다며 RPi를 잠시 막음(토큰 설정 확인)"
    : r.status === 401 ? "공기계가 RPi 토큰을 거절함(양쪽 토큰 설정 확인)"
    : `공기계가 RPi 요청을 거절함(${r.status}${r.code ? ` ${r.code}` : ""})`;
  return `⚠ ${why} · ${fmtAgo(r.since_s)}부터`;
}
const AUDIT_DENY = new Set(["login_fail", "login_blocked", "no_session", "session_expired", "session_bad",
  "session_revoked", "origin_denied", "hub_denied", "hub_token_bad", "cam_auth_rejected", "conn_limit", "ota_failed",
  "cam_access", "rtsp_denied"]);
const AUDIT_GROUP = {
  admin: (e, it) => AUDIT_ADMIN_OPS.has(e) && (!it || !it.role || it.role === "admin"),
  login: (e) => /^(login_|logout|session_|no_session)/.test(e),
  view: (e) => /^(live_|rtsp_start|rtsp_end|rec_view|thumb_view|timeline_view|call_start|call_hangup|ca_download|audit_download)/.test(e),
  change: (e) => /^(config_change|view_change|ota_|hub_call_enable|call_allow_off|logout_others)/.test(e),
  deny: (e) => AUDIT_DENY.has(e),
  device: (e) => /^(cam_|hub_|server_|ota_|conn_limit|audit_skipped|audit_pruned)/.test(e),
};
function uaShort(ua) {
  if (!ua) return "";
  const os = /Android/.test(ua) ? "Android" : /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad"
    : /Windows/.test(ua) ? "Windows" : /Mac OS X/.test(ua) ? "Mac" : /Linux/.test(ua) ? "Linux" : "";
  const br = /SamsungBrowser/.test(ua) ? "삼성 인터넷" : /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox"
    : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : ua.slice(0, 40);
  return [os, br].filter(Boolean).join(" ");
}
function auditDetail(it) {
  const out = [];
  if (it.q) out.push(it.q === "hq" ? "고화질" : "저화질");
  if (typeof it.secs === "number") out.push(it.secs >= 60 ? `${Math.floor(it.secs / 60)}분 ${it.secs % 60}초` : `${it.secs}초`);
  const changed = auditChanges(it);
  if (changed) out.push(changed);
  else if (Array.isArray(it.keys)) out.push(`항목: ${it.keys.map((k) => (ownName(AUDIT_FIELD, k) || [k])[0]).join(", ") || "-"}`);
  if (typeof it.max_s === "number") out.push(`최대 ${Math.round(it.max_s / 60)}분`);
  if (typeof it.frm === "number" && typeof it.to === "number")
    out.push(`${fmtDay(it.frm)} ${fmtTime(it.frm, false)} ~ ${fmtTime(it.to, false)}`);
  if (it.why === "global") out.push("여러 곳에서 실패가 많아 모두 막음");
  if (it.src === "timeout") out.push("허용 시간 끝");
  if (typeof it.result === "string") out.push(ownName(AUDIT_RESULT, it.result) || ownName(CAM_RESULT, it.result) || it.result);
  if (ownName(AUDIT_RESULT, it.why)) out.push(ownName(AUDIT_RESULT, it.why));
  if (it.code) out.push(ownName(CAM_RESULT, it.code) || it.code);
  if (typeof it.skipped === "number" && it.skipped > 0) out.push(`같은 일 ${it.skipped}번 더(기록 줄임)`);
  if (it.ev === "audit_skipped" && typeof it.n === "number") out.push(`${it.n}줄 생략(하루 기록 한도)`);
  if (it.ev === "audit_pruned") out.push(`${it.day || "?"} 파일 · ${it.why === "size" ? "용량 상한" : "보관 기간 지남"}`);
  if (it.method && it.path) out.push(`${it.method} ${it.path}`);
  if (typeof it.status === "number") out.push(`응답 ${it.status}`);
  if (it.error) out.push(String(it.error));
  if (it.ntp === false) out.push("⚠ 시계가 맞춰지지 않음");
  if (it.cfg_changed === true) out.push("설정 파일 바뀜");
  if (it.hub_allow_self === true) out.push("⚠ [hub] allow에 RPi 자신의 주소가 있음");
  if (it.hub_allow_empty === true) out.push("⚠ [hub] allow가 비어 있음");
  if (it.rotation !== undefined && !changed) {   // 옛 기록(changes 없음)은 바꾼 뒤 값만
    out.push(it.rotation === "auto" ? "자동" : `${it.rotation}°`);
    if (it.flip_h === true) out.push("좌우 반전");
    if (it.flip_v === true) out.push("상하 반전");
  }
  if (it.enabled !== undefined) out.push(it.enabled ? "켬" : "끔");
  if (it.id) out.push(it.id);
  if (it.version) out.push(it.version);
  if (typeof it.result === "number" && it.result !== 200) out.push(`거절·실패(결과 ${it.result})`);
  if (it.reason) out.push(it.reason);
  if (typeof it.down_s === "number") out.push(`끊긴 지 ${it.down_s}초 · ${it.tries ?? "-"}번 실패${it.last_fail ? ` (${it.last_fail})` : ""}`);
  if (it.start_reason) out.push(`앱 시작 이유: ${START_REASON[it.start_reason] || it.start_reason}`);
  if (it.ev === "cam_auto_start") out.push(autoStartText({ last_auto_start: {
    trigger: it.trigger, launch: it.launch, notified: it.notified, service_reason: it.service_reason,
    received_ms: it.received_ms,
    activity_ms: it.activity_s == null ? null : it.received_ms + it.activity_s * 1000,
    service_ms: it.service_s == null ? null : it.received_ms + it.service_s * 1000 } }));
  if (it.ev === "cam_crash") out.push(crashText({ last_crash: { ts_ms: it.crash_ms, type: it.type, where: it.where } }));
  if (it.path && !it.method && AUDIT_DENY.has(it.ev)) out.push(it.path);
  if (it.port === "hub") out.push("허브 포트");
  return out.join(" · ");
}
let auditItems = [];
function renderAudit() {
  const f = $("audit-filter").value, pick = AUDIT_GROUP[f];
  const items = auditItems.filter((it) => !pick || pick(it.ev, it)).slice(0, 100);
  const ul = $("audit-list");
  ul.replaceChildren(...items.map((it) => {
    const li = document.createElement("li");
    if (AUDIT_DENY.has(it.ev)) li.className = "deny";
    const t = Date.parse(it.t);
    const what = document.createElement("div"); what.className = "what";
    what.textContent = `${Number.isNaN(t) ? it.t : `${fmtDay(t)} ${fmtTime(t)}`} · ${ownName(AUDIT_TEXT, it.ev) || it.ev}`;
    const sub = document.createElement("div"); sub.className = "sub";
    // 관리자 조작은 바꾼 내용 · 공기계 · 접속 주소 · 브라우저 차례(모두 textContent)
    const cam = AUDIT_ADMIN_OPS.has(it.ev) ? auditCam(it) : "";
    sub.textContent = (cam || AUDIT_ADMIN_OPS.has(it.ev)
      ? [auditDetail(it), cam, it.ip, uaShort(it.ua), it.sid ? `세션 ${it.sid.slice(0, 6)}` : ""]
      : [it.ip, uaShort(it.ua), it.sid ? `세션 ${it.sid.slice(0, 6)}` : "", auditDetail(it)]).filter(Boolean).join(" · ");
    li.append(what, sub);
    return li;
  }));
  if (!items.length) { const li = document.createElement("li"); li.className = "empty"; li.textContent = "기록이 없습니다"; ul.append(li); }
}
async function refreshAudit() {
  try {
    const j = await apiJson("/api/audit?limit=300");
    auditItems = j.items || [];
    renderAudit();
    // 체인의 끝: 따로 적어 두면 나중에 기록이 통째로 다시 만들어졌는지 대조할 수 있다
    if (document.activeElement !== $("audit-day")) refreshAuditDays();
    $("audit-tail").textContent = j.tail && j.tail.seq ? `마지막 기록 ${j.tail.seq}번 · 해시 ${String(j.tail.h).slice(0, 16)}` : "";
    if (!j.stored) $("audit-verify-note").textContent = "저장 폴더가 없어 메모리에만 있습니다(다시 켜면 사라짐)";
    else if (!j.write_ok) $("audit-verify-note").textContent = "⚠ 기록 파일을 쓰지 못하고 있습니다(SD 카드 확인)";
  } catch (_) {}
}
$("audit-filter").addEventListener("change", renderAudit);
$("audit-verify").addEventListener("click", async () => {
  const n = $("audit-verify-note");
  n.textContent = "확인 중…";
  try {
    const c = (await apiJson("/api/audit?limit=1&verify=1")).chain;
    n.textContent = !c ? "확인하지 못했습니다" : c.ok ? `이상 없음(${c.checked}줄)` : `⚠ 고쳐지거나 지워진 기록이 있습니다(${c.broken})`;
  } catch (e) { n.textContent = `확인하지 못했습니다: ${e.message}`; }
});
setInterval(() => { if ($("tab-status").classList.contains("on")) refreshStatus(); }, 10000);
// 날짜별 내려받기: 그날 마지막 번호·해시를 같이 보여 준다(사본의 마지막 줄과 같아야 함)
let auditDays = [];
function renderAuditDay() {
  const day = $("audit-day").value;
  const d = auditDays.find((x) => x.day === day);
  $("audit-day-hash").textContent = d && d.last_h
    ? `${d.day} 마지막 ${d.last_seq}번 · 해시 ${d.last_h.slice(0, 16)}… · ${fmtBytes(d.bytes)}`
    : day ? "" : `${auditDays.length}일치`;
  $("audit-day-hash").title = d && d.last_h ? d.last_h : "";
}
async function refreshAuditDays() {
  try {
    auditDays = (await apiJson("/api/audit/days")).days || [];
  } catch (_) { return; }
  const sel = $("audit-day"), keep = sel.value;
  sel.replaceChildren(new Option("전체", ""), ...auditDays.map((d) => new Option(d.day, d.day)));
  sel.value = auditDays.some((d) => d.day === keep) ? keep : "";
  renderAuditDay();
}
$("audit-day").addEventListener("change", renderAuditDay);
$("audit-download").addEventListener("click", () => {
  const day = $("audit-day").value;
  location.href = day ? `/api/audit/download?day=${encodeURIComponent(day)}` : "/api/audit/download";
});
$("logout-others").addEventListener("click", async () => {
  const n = $("logout-others-note");
  if (!confirm("이 스마트폰만 남기고 다른 기기의 로그인을 모두 끊을까요? 다른 기기는 비밀번호를 다시 넣어야 합니다.")) return;
  try {
    const r = await api("/api/logout-others", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    n.textContent = r.ok ? "다른 기기를 모두 로그아웃했습니다" : `하지 못했습니다(${r.status})`;
  } catch (e) { n.textContent = `하지 못했습니다: ${e.message}`; }
});
$("logout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" }).catch(() => {});
  location.replace("/login");
});

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("audit");   // 읽힘 표시(app-start.js 가 본다)
