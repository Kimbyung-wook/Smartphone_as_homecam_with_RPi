"use strict";
// 홈캠 웹 화면 7/13: 설정 화면, 렌즈, 실제 적용 값 알림, 호흡 측정 시험 설정.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
// ---------------- 설정 화면 (CFG-02) ----------------
// 필드 이름·범위·기본값은 IFC-07(android-app/IFC.md) 표와 같다. 값 검사는 공기계가 한다.
// 숫자는 직접 치지 않고 목록에서 고른다. 지금 값이 목록에 없으면 "848×480 (지금)"처럼 맨 위에 두어 그대로 둘 수 있다.
// 목록 칸은 화면 폭의 절반쯤이라 항목은 짧게 쓰고, 설명은 칸 아래 작은 글씨로 둔다
const GB = 1e9;
const RES_COMMON = [[640, 360], [720, 480], [1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]];
// 웹에서 고를 수 있는 가장 큰 고화질. 4K 는 장시간 발열·용량 시험 전이라 공기계가 알려 줘도 숨긴다.
// 시험을 마치면 [3840, 2160] 으로 바꾼다
const HQ_WEB_MAX = [1920, 1080];
const num = (x) => String(+Number(x).toFixed(2));
const mbps = (v) => `${num(v / 1e6)} Mbps`;
const secText = (v) => v >= 60 && v % 60 === 0 ? `${v / 60}분` : `${v}초`;
// 해상도 한 칸 = 가로·세로 두 필드
// 목록은 지금 렌즈의 hq_sizes·lq_sizes(공기계가 시험한 크기), 없으면 일반 목록
const res = (pre, def, max) => ({ paths: [`${pre}_width`, `${pre}_height`], def, caps: true,
  options: (ctx) => (ctx[`${pre}Sizes`]?.map((x) => [x.w, x.h]) || RES_COMMON).filter(([w, h]) => w <= max[0] && h <= max[1]),
  text: ([w, h]) => `${w}×${h}` });
const one = (path, def, list, text = num, limit = null) => ({ paths: [path], def: [def],
  options: (ctx) => list.filter((v) => !limit || limit(v, ctx)).map((v) => [v]), text: ([v]) => text(v) });
const SETTINGS = [
  ["저화질 (항상 녹화)", [
    ["해상도", res("lq", [720, 480], [1920, 1080])],
    ["비트레이트", one("lq_bitrate", 500000, [250000, 500000, 750000, 1000000, 1500000, 2000000], mbps)],
    ["파일 길이", one("lq_segment_s", 60, [30, 60, 120, 300], secText)],
  ]],
  ["고화질 (이벤트 녹화)", [
    ["해상도", res("hq", [1920, 1080], HQ_WEB_MAX)],
    ["비트레이트", one("hq_bitrate", 4000000, [2000000, 3000000, 4000000, 6000000, 8000000, 10000000], mbps)],
    ["감지 전 저장", one("pre_buffer_s", 5, [0, 3, 5, 10, 15], secText)],
    ["감지 뒤 더 녹화", one("post_roll_s", 10, [5, 10, 20, 30, 60, 120], secText)],
    ["파일 최대 길이", one("max_event_s", 600, [60, 180, 300, 600, 1200, 1800, 3600], secText)],
  ]],
  ["공통", [
    // fps 는 고른 고화질·저화질 크기 둘 다 되는 값만(공기계가 알려 준 경우)
    ["프레임", { ...one("fps", 30, [10, 15, 20, 24, 25, 30], (v) => `${v} fps`, (v, c) => !c.fps || c.fps.includes(v)), caps: true }],
    ["thermal_guard", "과열 시 고화질 끄기"],
    // 소리 무음(CAP-09): 화면은 "무음"을 켜는 스위치로 보이고 공기계 값 record_audio 는 반대(켬 = record_audio false).
    // 녹화 파일·실시간 보기의 소리만 무음. 소리 감지·영상통화는 그대로
    ["record_audio", "소리 무음 (켜면 녹화·실시간 무음, 소리 감지는 유지)", true],
    // 통화 받기(카메라별, call_accept). 공기계 앱이 이 값을 모르면 칸이 나오지 않는다
    ["call_accept", "통화 받기 (영상통화 허용이 켜진 동안 이 공기계로 통화)"],
    // 노이즈 제거(IFC-07 noise_mode). 지금 렌즈가 지원하지 않는 값은 고를 수 없다(IFC-05 noise_modes).
    // 공기계 앱이 이 값을 모르면(옛 앱) 칸이 나오지 않는다
    ["노이즈 제거", { str: "noise_mode", modes: "noise_modes", def: "auto",
      options: NOISE_MODE,
      note: "강하게는 어두운 곳의 색 노이즈를 줄이지만 세부가 뭉개지거나 프레임이 떨어질 수 있음" }],
  ]],
  // 야간 모드(IFC-07 night_*). 새 앱은 카메라가 잰 밝기(추정), 옛 앱은 조도 센서로 켜고 끈다. 밝기·유지 시간은 "자동"일 때만 고른다.
  // 끄는 밝기는 켜는 밝기보다 큰 값만(공기계도 아니면 400 night_lux_order). 옛 앱이면 묶음이 나오지 않는다
  ["야간 모드", [
    ["야간 모드", { str: "night_mode", def: "off",
      options: { off: "끄기", on: "항상 켜기", auto: "자동 (밝기에 따라)" } }],
    // 조도 소스(IFC-07 night_source, 0.3.27~). 모르는 앱(0.3.26 이하)이면 칸이 나오지 않는다. "자동"일 때만 고른다
    ["조도 소스", { str: "night_source", def: "camera", options: { camera: "카메라로 잰 밝기", sensor: "내장 조도 센서" } }],
    ["켜는 밝기 (이하가 이어지면)", one("night_on_lux", 5, [0.5, 1, 2, 3, 5, 10, 20, 50], (v) => `${v} lux`)],
    ["끄는 밝기 (이상이 이어지면)", one("night_off_lux", 15, [2, 3, 5, 10, 15, 30, 50, 100], (v) => `${v} lux`,
      (v, c) => typeof c.nightOn !== "number" || v > c.nightOn)],
    ["유지 시간", one("night_hold_s", 30, [10, 30, 60, 300], secText)],
  ]],
  // 호흡수 추정(참고용, 공기계별 breath_enabled). 모르는 앱(옛 앱)이면 묶음이 나오지 않는다. 영역은 영상 위에서 그린다
  ["호흡수 추정 (참고용)", [
    ["breath_enabled", "호흡수 추정 켜기 (참고용, 의료기기 아님)"],
    // 분석 출력 키우기(IFC-07 breath_hires, 관리자 시험판, 기본 끔). 상태에 breath_hires 키가 없는 옛 앱이면 숨긴다
    ["breath_hires", "호흡 분석 화면 크게(시험용)"],
  ]],
  ["감지", [
    ["motion_enabled", "움직임 감지"],
    ["움직임 민감도", one("motion_sensitivity", 50, [10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
      (v) => `${v}${v <= 30 ? " (둔감)" : v >= 80 ? " (민감)" : ""}`)],
    ["sound_enabled", "소리 감지"],
    ["소리 문턱", one("sound_threshold_dbfs", -35, [-60, -50, -45, -40, -35, -30, -25, -20],
      (v) => `${v} dBFS${v <= -50 ? " (민감)" : v >= -25 ? " (둔감)" : ""}`)],
    ["문턱을 넘는 시간", one("sound_min_ms", 500, [200, 500, 1000, 2000, 5000], (v) => v >= 1000 ? `${v / 1000}초` : `${v}ms`)],
  ]],
  ["보관", [
    // 용량은 공기계에 녹화로 쓸 수 있는 공간(남은 공간 + 지금 녹화가 차지한 공간) 안의 단계만
    ["전체 녹화 용량", one("total_quota_gb", 64, [8, 16, 32, 64, 128, 256, 512], (v) => `${v} GB`, (v, c) => !c.space || v * GB <= c.space)],
    ["저화질 용량", one("lq_quota_gb", 38, [4, 8, 16, 24, 32, 38, 48, 64, 128, 256], (v) => `${v} GB`, (v, c) => !c.space || v * GB <= c.space)],
    ["저화질 보관", one("lq_retention_days", 7, [1, 3, 7, 14, 30, 60, 90], (v) => `${v}일`)],
    ["최소 여유 공간", one("min_free_gb", 2, [0.5, 1, 2, 4, 8], (v) => `${v} GB`)],
  ]],
];
const BREATH_HIRES_NOTE = "작은 숨을 더 세밀하게 봅니다. 켜거나 끌 때, 켠 채로 호흡 측정을 켜거나 끌 때 실시간과 녹화가 잠깐 끊깁니다. "
  + "측정 영역을 그려야 동작합니다.";
// 목록 칸 하나. 값은 [필드 값들]을 JSON 으로 담고, 저장 때 필드별로 나눈다.
// pick: 지금 고른 값(목록을 다시 만들 때). 없으면 공기계 설정 값
function choiceSelect(spec, ctx, pick) {
  const saved = spec.paths.map((p) => settingsData[p]);
  const cur = pick || saved;
  const key = (vals) => JSON.stringify(vals.map(Number));
  const sel = document.createElement("select");
  sel.dataset.paths = JSON.stringify(spec.paths); sel.dataset.kind = "multi";
  const opts = spec.options(ctx);
  const add = (vals, text, first) => {
    const o = document.createElement("option"); o.value = key(vals); o.textContent = text;
    first ? sel.prepend(o) : sel.append(o);
  };
  // 기본값이 이 공기계에서 안 되는 값(지원 안 하는 해상도, 공간보다 큰 용량)이면 목록에 넣지 않는다
  // 공기계가 설정과 다른 값으로 찍고 있으면(지원하지 않아 바꿈) 설정 값 칸에 실제 값을 같이 적는다
  // 실제 값이 다르다는 설명은 칸 아래 작은 글씨(loadSettings)로 둔다
  const savedText = `${spec.text(saved)} (지금)`;
  for (const o of opts) {
    const isSaved = key(o) === key(saved);
    add(o, `${spec.text(o)}${key(o) === key(spec.def) ? " (기본)" : ""}`);
  }
  if (!opts.some((o) => key(o) === key(cur)))
    add(cur, key(cur) === key(saved) ? savedText : `${spec.text(cur)} (안 됨)`, true);
  sel.value = key(cur);
  return sel;
}
// 문자열 값 고르기 칸(노이즈 제거, 야간 모드). 항목 글자는 여기서 늘 넣는다(0.3.25 까지 글자를 fillStr 에만 맡겨
// modes 가 없는 야간 모드 칸이 빈 글자였다). 웹이 모르는 값(새 앱)은 "값 (지금)"으로 맨 아래에 두어 그대로 둘 수 있다.
// 렌즈 지원 여부 표시는 fillStr 이 이 글자 뒤에 덧붙인다
function strText(spec, v) {
  return (Object.hasOwn(spec.options, v) ? spec.options[v] : `${v} (지금)`) + (v === spec.def ? " (기본)" : "");
}
function strSelect(spec, saved) {
  const sel = document.createElement("select");
  sel.dataset.path = spec.str; sel.dataset.kind = "str";
  const keys = Object.keys(spec.options);
  if (!Object.hasOwn(spec.options, String(saved))) keys.push(String(saved));
  for (const v of keys) {
    const o = document.createElement("option"); o.value = v; o.textContent = strText(spec, v); sel.append(o);
  }
  sel.value = String(saved);
  return sel;
}
// 렌즈의 지원 크기 목록(IFC-07 GET /lenses 의 hq_sizes·lq_sizes: [{w, h, fps:[…]}])
function sizeList(x) {
  if (!Array.isArray(x)) return null;
  const s = x.filter((e) => Number.isInteger(e?.w) && Number.isInteger(e?.h) && e.w > 0 && e.h > 0)
    .map((e) => ({ w: e.w, h: e.h, fps: Array.isArray(e.fps) ? e.fps.filter(Number.isInteger) : null }))
    .sort((a, b) => a.w * a.h - b.w * b.h);
  return s.length ? s : null;
}
// 고른 두 크기의 fps 교집합. 모르면 null(일반 목록)
function fpsFor(ctx, hq, lq) {
  let out = null;
  for (const [list, [w, h]] of [[ctx.hqSizes, hq], [ctx.lqSizes, lq]]) {
    const f = list?.find((e) => e.w === w && e.h === h)?.fps;
    if (f && f.length) out = out ? out.filter((v) => f.includes(v)) : f;
  }
  return out;
}
async function settingsContext() {
  const ctx = {};
  try {
    const c = (await apiJson("/api/state")).camera || {};
    if (typeof c.storage_free_bytes === "number")
      ctx.space = c.storage_free_bytes + (c.lq_used_bytes || 0) + (c.hq_used_bytes || 0);
    // 공기계가 실제로 쓰는 값(IFC-05). 설정과 다르면 칸 아래에 알린다
    ctx.actual = { hq_width: c.hq_width, hq_height: c.hq_height, lq_width: c.lq_width, lq_height: c.lq_height, fps: c.fps };
    // 지금 렌즈가 지원하는 노이즈 제거 값과 실제로 쓰는 값(IFC-05). 모르면 null
    ctx.noise_modes = Array.isArray(c.noise_modes) ? c.noise_modes.filter((x) => typeof x === "string") : null;
    ctx.noise_now = typeof c.noise_mode === "string" ? c.noise_mode : null;
    ctx.hiresKnown = "breath_hires" in c;   // 분석 출력 키우기를 아는 앱인지(IFC-05)
  } catch (_) {}
  return ctx;
}
// ---------------- 렌즈 선택 ----------------
// 목록은 공기계가 알려 준 것만 보여 준다(기종마다 다름). 고른 값은 설정(IFC-07)의 lens_id·zoom 으로 저장한다
const LENS_KIND = { wide: "광각", ultrawide: "초광각", tele: "망원", other: "기타" };
const LENS_FACING = { back: "후면", front: "전면", external: "외부" };
let lensList = null;
const ZOOM_STEPS = [1, 1.5, 2, 3, 4, 6, 8];   // 마지막으로 읽은 목록(상태 탭 이름 표시에도 씀)
// 이름: "후면 망원 3배"처럼 면·종류·광학 배율(optical_x, 기본 렌즈 대비)
function lensName(l) {
  const x = typeof l.optical_x === "number" && l.optical_x !== 1 ? ` ${+l.optical_x.toFixed(1)}배` : "";
  return `${LENS_FACING[l.facing] || l.facing || ""} ${LENS_KIND[l.kind] || l.kind || ""}${x}`.trim() || l.id;
}
function lensLabel(l) {
  return `${lensName(l)}${l.default ? " (기본)" : ""}`;   // 줌 범위는 줌 목록에 보인다
}
// 발열 단계(Android PowerManager 0~6). 음수(-1)는 공기계가 알려 주지 않음(Android 9 이하). 그때 앱은 배터리 온도로 판단한다
const THERMAL_NAMES = ["없음", "약함", "보통", "심함", "위험", "긴급", "종료 직전"];
function thermalText(v) {
  if (typeof v !== "number") return null;
  if (v < 0) return "모름 (이 공기계는 알려 주지 않음, 배터리 온도로 판단)";
  return THERMAL_NAMES[v] ? `${v} (${THERMAL_NAMES[v]})` : String(v);
}
function lensStatusText(c) {
  if (c.lens_id == null && c.zoom == null) return null;
  const l = (lensList || []).find((x) => x.id === c.lens_id);
  const name = l ? lensName(l) : (c.lens_id || "기본 렌즈");
  const z = c.zoom != null ? ` · 줌 ${c.zoom}배` : "";
  return c.lens_missing ? `⚠ 선택한 렌즈를 쓸 수 없어 기본 렌즈로 촬영 중 (${name}${z})` : `${name}${z}`;
}
async function lensCard() {
  const fs = document.createElement("fieldset"), lg = document.createElement("legend");
  lg.textContent = "카메라 렌즈"; fs.append(lg);
  const card = document.createElement("div"); card.className = "card"; card.style.margin = "0 16px"; card.append(fs);
  const wrap = document.createElement("div"); wrap.style.marginTop = "12px"; wrap.append(card);
  const note = document.createElement("p"); note.className = "note";
  try {
    lensList = (await apiJson("/api/lenses")).lenses;
    if (!Array.isArray(lensList)) throw new Error("형식");
  } catch (e) {
    lensList = null;
    note.textContent = e.code === "lenses_not_ready"
      ? "공기계가 처음 시작하며 렌즈를 시험하는 중입니다. 잠시 뒤 설정 탭을 다시 열어 주세요"
      : "공기계에서 렌즈 목록을 읽지 못했습니다. 공기계 앱을 업데이트해야 할 수 있습니다";
    fs.append(note);
    return wrap;
  }
  const cur = settingsData.lens_id || "";
  const sel = document.createElement("select");
  sel.dataset.path = "lens_id"; sel.dataset.kind = "str";
  const add = (value, text) => { const o = document.createElement("option"); o.value = value; o.textContent = text; sel.append(o); };
  const def = lensList.find((l) => l.default);
  add("", def ? `기본 (${lensName(def)})` : "기본 렌즈");
  for (const l of lensList) add(l.id, lensLabel(l));
  if (cur && !lensList.some((l) => l.id === cur)) add(cur, `${cur} (없음)`);
  sel.value = cur;
  // 줌은 렌즈 범위 안의 단계만. 지금 값이 단계에 없으면 "지금 값"으로 맨 위에 둔다
  const zoom = document.createElement("select");
  zoom.dataset.path = "zoom"; zoom.dataset.kind = "num";
  const lensOf = () => lensList.find((x) => x.id === sel.value) || def || lensList[0];
  const fill = (z) => {
    const l = lensOf();
    const lo = l ? Number(l.zoom_min) : 1, hi = l ? Number(l.zoom_max) : 1;
    let steps = ZOOM_STEPS.filter((x) => x >= lo && x <= hi);
    if (!steps.length) steps = [lo];
    zoom.replaceChildren();
    const add = (v, text, first) => { const o = document.createElement("option"); o.value = String(v); o.textContent = text; first ? zoom.prepend(o) : zoom.append(o); };
    for (const v of steps) add(v, `${v}배${v === 1 ? " (기본)" : ""}`);
    if (!steps.includes(z)) add(z, `${num(z)}배 (지금)`, true);
    zoom.value = String(z);
  };
  // 렌즈를 바꾸면 줌은 1배(범위 밖이면 가장 가까운 단계)로 돌아간다(공기계 앱 규칙과 같게)
  sel.addEventListener("change", () => {
    const l = lensOf(), steps = ZOOM_STEPS.filter((x) => l && x >= l.zoom_min && x <= l.zoom_max);
    fill(steps.includes(1) ? 1 : steps[0] ?? Number(l?.zoom_min ?? 1));
    onLensChange(l);
  });
  fill(Number(settingsData.zoom ?? 1));
  const rows = [["렌즈", sel], ["줌 배율", zoom]];
  // 초점(IFC-07 focus_mode). 고른 렌즈가 지원하지 않는 방식은 고를 수 없다. 지점은 보기 탭에서 영상을 눌러 정한다
  let focus = null;
  if (settingsData.focus_mode !== undefined) {
    focus = document.createElement("select");
    focus.dataset.path = "focus_mode"; focus.dataset.kind = "str";
    for (const [v, text] of Object.entries(FOCUS_MODE)) {
      const o = document.createElement("option"); o.value = v; o.textContent = text; focus.append(o);
    }
    focus.value = settingsData.focus_mode;
    rows.push(["초점", focus]);
  }
  const fillFocus = () => {
    if (!focus) return;
    const l = lensOf(), modes = Array.isArray(l?.focus_modes) ? l.focus_modes : ["auto"];
    for (const o of focus.options) {
      o.disabled = !modes.includes(o.value);
      o.textContent = FOCUS_MODE[o.value] + (o.disabled ? " (이 렌즈는 지원 안 함)" : "");
    }
    if (focus.selectedOptions[0]?.disabled) focus.value = "auto";   // 공기계 앱도 auto 로 바꾼다
  };
  sel.addEventListener("change", fillFocus);
  fillFocus();
  for (const [label, input] of rows) {
    const row = document.createElement("label"); row.className = "field";
    const span = document.createElement("span"); span.textContent = label;
    row.append(span, input); fs.append(row);
  }
  note.textContent = "공기계가 실제로 쓸 수 있는 렌즈만 보입니다. \"기본\"은 공기계 앱이 고르는 렌즈입니다. 렌즈를 바꾸면 공기계가 촬영을 다시 시작해 녹화가 3초쯤 끊기고 실시간 영상이 잠깐 끊깁니다. 줌만 바꾸면 끊기지 않습니다" +
    (focus ? ". 초점: \"자동\"은 공기계가 알아서 맞추고, \"먼 곳\"은 멀리(무한대)에 고정합니다. \"지점 지정\"은 보기 탭 영상 오른쪽 위 초점 버튼을 누른 뒤 영상에서 맞출 곳을 누르면 바로 적용됩니다(촬영은 끊기지 않음)" : "");
  fs.append(note);
  return wrap;
}

let settingsData = null;
let onLensChange = () => {};

// ---------------- 실제 적용 값 알림 ----------------
// 공기계가 설정과 다른 값으로 찍고 있으면(지원하지 않는 크기·fps, 고른 렌즈를 못 엶) 팝업으로 알린다.
// 문구는 그때 받은 값으로 만든다. 같은 차이는 이 기기에서 한 번만 띄우고, 차이가 없어지면 기록을 지운다
const MISMATCH_KEY = "homecam.mismatchSeen";
function camMismatch(cam, cfg) {
  const out = [];
  const size = (pre) => [cam[`${pre}_width`], cam[`${pre}_height`]];
  for (const [pre, name] of [["lq", "저화질 해상도"], ["hq", "고화질 해상도"]]) {
    const [w, h] = size(pre), [cw, ch] = [cfg[`${pre}_width`], cfg[`${pre}_height`]];
    if (typeof w === "number" && typeof h === "number" && typeof cw === "number" && (w !== cw || h !== ch))
      out.push(`${name}: 설정 ${cw}×${ch} → 실제 ${w}×${h}`);
  }
  // 야간 모드(가변 프레임)에서도 상태 fps 는 설정한 위쪽 값 그대로다. 실제로 낮아진 프레임(lq_fps·night_fps_range)은 보지 않는다
  if (typeof cam.fps === "number" && typeof cfg.fps === "number" && cam.fps !== cfg.fps)
    out.push(`프레임: 설정 ${cfg.fps} fps → 실제 ${cam.fps} fps`);
  if (cam.lens_missing === true) {
    const nm = (id) => { const l = (lensList || []).find((x) => x.id === id); return l ? lensName(l) : (id || "기본 렌즈"); };
    out.push(`렌즈: 고른 렌즈(${nm(cfg.lens_id)})를 열 수 없어 ${nm(cam.lens_id)}로 촬영`);
  }
  return out;
}
function showMismatch(items) {
  const sig = JSON.stringify(items);
  let seen = null;
  try { seen = localStorage.getItem(MISMATCH_KEY); } catch (_) {}
  if (!items.length) { try { localStorage.removeItem(MISMATCH_KEY); } catch (_) {} return; }
  if (sig === seen) return;
  try { localStorage.setItem(MISMATCH_KEY, sig); } catch (_) {}
  const ul = $("mismatch-list");
  ul.replaceChildren(...items.map((t) => { const li = document.createElement("li"); li.textContent = t; return li; }));
  const dlg = $("mismatch-dialog");
  if (dlg.showModal) { if (!dlg.open) dlg.showModal(); } else dlg.setAttribute("open", "");
}
$("mismatch-ok").addEventListener("click", () => { const d = $("mismatch-dialog"); d.close ? d.close() : d.removeAttribute("open"); });
async function checkMismatchNow() {
  if (!settingsData) return;
  try { showMismatch(camMismatch((await apiJson("/api/state")).camera || {}, settingsData)); } catch (_) {}
}
// 저장 뒤: 공기계가 촬영을 다시 시작하는 동안은 예전 값이 보이므로 바로 띄우지 않는다.
// 3초 뒤부터 2초마다 보고, 차이가 없으면 끝, 같은 차이가 세 번 이어지면 알린다(최대 약 25초)
let mismatchWatch = 0;
function watchMismatchAfterSave() {
  const my = ++mismatchWatch;
  let last = null, same = 0, tries = 0;
  const tick = async () => {
    if (my !== mismatchWatch || !settingsData) return;
    let items = null;
    try { items = camMismatch((await apiJson("/api/state")).camera || {}, settingsData); } catch (_) {}
    if (items) {
      if (!items.length) return showMismatch(items);
      const sig = JSON.stringify(items);
      same = sig === last ? same + 1 : 1; last = sig;
      if (same >= 3) return showMismatch(items);
    }
    if (++tries < 12) setTimeout(tick, 2000);
  };
  setTimeout(tick, 3000);
}
const SAVE_HINT = "공기계 설정은 저장을 눌러야 적용됩니다. 맨 아래 화면 카드는 고르면 바로 적용됩니다";
// 공기계 설정과 다른 칸만 모은다(IFC-07: 바뀐 필드와 읽은 때의 version 만 보낸다)
function canonJson(v) {
  return JSON.stringify(v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, v[k]])) : v);
}
function settingsChanges() {
  const out = {};
  const form = $("settings-form");
  for (const el of form.querySelectorAll("[data-path]")) {
    const k = el.dataset.kind;
    const v = k === "bool" ? el.checked : k === "boolneg" ? !el.checked : k === "num" ? Number(el.value)
      : k === "json" ? JSON.parse(el.value || "null") : el.value;
    // json(breath_tune): 객체는 키 순서와 관계없이 같은 값이면 같다고 본다
    const changed = k === "json" ? canonJson(v) !== canonJson(settingsData[el.dataset.path] ?? null) : v !== settingsData[el.dataset.path];
    if (changed) out[el.dataset.path] = v;
    el.closest(".field")?.classList.toggle("changed", changed);
  }
  for (const el of form.querySelectorAll("[data-paths]")) {
    const paths = JSON.parse(el.dataset.paths), vals = JSON.parse(el.value);
    let changed = false;
    paths.forEach((p, i) => { if (vals[i] !== settingsData[p]) { out[p] = vals[i]; changed = true; } });
    el.closest(".field")?.classList.toggle("changed", changed);
  }
  return out;
}
// 저장 버튼: 바꾼 값이 없으면 흐리게, 있으면 개수 표시
function updateSaveBar(msg) {
  // 개수는 바꾼 칸 수(해상도는 가로·세로 두 필드지만 한 칸)
  if (settingsData) settingsChanges();
  const n = settingsData ? $("settings-form").querySelectorAll(".field.changed").length : 0;
  const save = $("settings-save");
  save.disabled = n === 0;
  save.textContent = n ? `저장 (${n})` : "저장";
  $("settings-note").textContent = msg ?? (n ? `바꾼 값 ${n}개 · 저장을 눌러야 적용됩니다` : SAVE_HINT);
}
// 야간 모드 묶음: 밝기·유지 시간은 "자동"일 때만 고를 수 있다. 켜는 밝기를 바꾸면 끄는 밝기 목록을 다시 만들고,
// 고른 끄는 밝기가 켜는 밝기 이하가 되면 칸 아래에 알리고 저장을 막는다(공기계도 400 night_lux_order)
const nightForm = {
  bad: false,
  sel(form, p) { return form.querySelector(`select[data-paths='${JSON.stringify([p])}']`); },
  refresh(form, ctx) {
    const mode = form.querySelector('select[data-path="night_mode"]');
    const on = this.sel(form, "night_on_lux"), off = this.sel(form, "night_off_lux");
    this.bad = false;
    if (!mode || !on || !off) return;
    ctx.nightOn = JSON.parse(on.value)[0];
    const spec = SETTINGS.find(([t]) => t === "야간 모드")[1].find(([, b]) => b.paths?.[0] === "night_off_lux")[1];
    const nu = choiceSelect(spec, ctx, JSON.parse(off.value));
    off.replaceWith(nu);
    const auto = mode.value === "auto";
    for (const s of [form.querySelector('select[data-path="night_source"]'),
                     ...["night_on_lux", "night_off_lux", "night_hold_s"].map((p) => this.sel(form, p))]) {
      if (s) { s.disabled = !auto; s.closest(".field")?.classList.toggle("off", !auto); }
    }
    this.bad = !(JSON.parse(nu.value)[0] > ctx.nightOn);
    const warn = $("night-order");
    if (warn) warn.hidden = !this.bad;
  },
};
// ---------------- 호흡 측정 시험 설정(IFC-07 breath_tune, 관리자만) ----------------
// breath_tune: null(모두 기본) 또는 바꾼 값만 담은 객체. 기본값과 다른 값이 하나라도 있으면 호흡 메시지에 tuned: true.
// 종류·기본값·범위·빠른 선택은 공기계가 GET /config 의 breath_tune_spec(읽기 전용)으로 알려 준다(앱 담당 계약 2027-01-01).
// 웹에는 이름·설명·칸의 증가 단위만 둔다. 웹이 모르는 키, spec 에 없는 키의 칸은 숨긴다
const TUNE = [
  { k: "points", name: "점 개수", desc: "숨을 찾으려고 따라가는 점의 수", step: 10 },
  { k: "move_px", name: "움직임으로 보는 크기", desc: "점 하나가 이만큼(px) 넘게 움직이면 숨이 아니라 몸의 움직임으로 봄", step: 0.1 },
  { k: "move_share", name: "움직임으로 보는 점의 비율", desc: "이 비율 넘게 점이 움직이면 측정을 멈춤", step: 0.01 },
  { k: "window_min_s", name: "모으는 시간(최소)", desc: "숫자를 내기 전에 모으는 가장 짧은 시간(초)", step: 1 },
  { k: "window_max_s", name: "모으는 시간(최대)", desc: "한 번에 보는 가장 긴 시간(초)", step: 1 },
  { k: "min_amp_px", name: "숨으로 보는 최소 크기", desc: "오르내림이 이보다(px) 작으면 숨으로 보지 않음", step: 0.01 },
  { k: "min_ratio", name: "같이 움직이는 점의 비율", desc: "같은 박자로 오르내리는 점이 이 비율 이상이어야 함", step: 0.05 },
  { k: "min_autocorr", name: "규칙성", desc: "오르내림이 일정하게 되풀이되는 정도(0~1). 높을수록 엄격", step: 0.05 },
  { k: "ref_min_share", name: "기준 점의 비율", desc: "흔들림 기준으로 쓰는 둘레의 점이 이 비율 이상 남아야 함", step: 0.05 },
  { k: "calm_s", name: "움직인 뒤 기다림", desc: "움직임이 멈춘 뒤 다시 재기까지 기다리는 시간(초)", step: 0.5 },
  { k: "confirm", name: "연속 확인 횟수", desc: "같은 결과가 이만큼 이어져야 숫자를 냄", step: 1 },
  { k: "bpm_min", name: "호흡수 범위(최소)", desc: "이보다 느린 결과는 숫자로 내지 않음(회/분)", step: 1 },
  { k: "bpm_max", name: "호흡수 범위(최대)", desc: "이보다 빠른 결과는 숫자로 내지 않음(회/분)", step: 1 },
  { k: "join", name: "짧은 움직임 이어 재기", desc: "잠깐 움직인 뒤 처음부터 다시 모으지 않고 앞 측정에 이어 붙임", step: null },
  { k: "settle", name: "이불이 가라앉을 때까지 살피기", desc: "움직인 뒤 이불이 천천히 움직인 부분을 빼고 잼", step: null },
];
// 빠른 선택 버튼과 spec.presets 의 이름. 값이 없으면(빈 객체 등) 버튼은 눌리지 않는다("값 준비 중")
const TUNE_PRESETS = [["큰 숨", "big_breath"], ["작은 숨", "small_breath"]];
const TUNE_WARN = "기준을 느슨하게 하면 빈 침대에서도 숫자가 나올 수 있습니다";
const TUNE_SLOW_BPM = 12;   // bpm_min 을 이보다 낮추면 느린 흔들림도 숫자가 될 수 있다고 그 칸에 알린다
const TUNE_SLOW_WARN = "12보다 낮추면 숨이 아닌 느린 흔들림도 숫자가 될 수 있습니다";
const TUNE_CYCLES_WARN = "모으는 시간이 짧아 숨이 두 번도 들어가지 않습니다. 모으는 시간이나 최소 호흡수를 올려 주세요";
const tuneNum = (v) => (Number.isInteger(v) ? String(v) : String(+v.toFixed(4)));
// spec 의 키 하나를 칸 정보로. 형식이 틀리면 null(그 칸은 숨김)
function tuneKeySpec(e) {
  if (!e || typeof e !== "object") return null;
  const fin = (v) => typeof v === "number" && Number.isFinite(v);
  if (e.type === "bool") return typeof e.default === "boolean" ? { bool: true, def: e.default } : null;
  if (e.type !== "int" && e.type !== "float") return null;
  if (!fin(e.default) || !fin(e.min) || !fin(e.max) || e.min > e.max) return null;
  return { int: e.type === "int", def: e.default, min: e.min, max: e.max };
}
// 웹이 아는 키 가운데 spec 에 맞는 형식으로 있는 것만, 이름·설명과 합쳐서. spec 자체가 틀리면 null(앱 업데이트 안내)
function tuneRows(spec) {
  if (!spec || typeof spec !== "object" || !spec.keys || typeof spec.keys !== "object" || Array.isArray(spec.keys)) return null;
  const out = [];
  for (const t of TUNE) {
    const k = Object.prototype.hasOwnProperty.call(spec.keys, t.k) ? tuneKeySpec(spec.keys[t.k]) : null;
    if (k) out.push({ ...t, ...k });
  }
  return out;
}
const tuneForm = {
  bad: "",
  rows: [], el: null, keep: {}, defs: {},
  // 설정 탭 호흡 묶음 아래(접힘). saved: 공기계의 지금 값(null 또는 객체), spec: breath_tune_spec, list: tuneRows(spec)
  build(fs, saved, spec, list) {
    const box = document.createElement("details"); box.className = "tune"; box.id = "breath-tune";
    const sum = document.createElement("summary"); sum.className = "field";
    const title = document.createElement("span"); title.textContent = "호흡 측정 시험 설정";
    const count = document.createElement("span"); count.className = "tune-count"; count.id = "tune-count";
    const hid = Object.assign(document.createElement("input"), { type: "hidden" });
    hid.dataset.path = "breath_tune"; hid.dataset.kind = "json"; hid.id = "tune-value";
    sum.append(title, count, hid);
    const warn = document.createElement("p"); warn.className = "note warn"; warn.textContent = TUNE_WARN;
    const what = document.createElement("p"); what.className = "note";
    what.textContent = "시험할 때만 바꾸세요. 기본값과 다른 값이 있으면 숫자 옆에 \"시험 설정\"이 붙습니다. 빈 칸은 앱 기본값입니다";
    const btns = document.createElement("div"); btns.className = "tune-btns";
    const presets = spec.presets && typeof spec.presets === "object" ? spec.presets : {};
    const shown = new Set(list.map((t) => t.k));
    for (const [name, key] of [["기본", null], ...TUNE_PRESETS]) {
      let vals = key === null ? {} : presets[key];
      // 빠른 선택 값: 보이는 칸의 키만. 값이 없거나 비었으면 "값 준비 중"
      vals = vals && typeof vals === "object" && !Array.isArray(vals)
        ? Object.fromEntries(Object.entries(vals).filter(([k]) => shown.has(k))) : null;
      if (key !== null && vals && !Object.keys(vals).length) vals = null;
      const b = Object.assign(document.createElement("button"), { type: "button", textContent: name });
      b.disabled = vals === null; b.dataset.preset = key || "default";
      if (vals === null) b.title = "값 준비 중";
      b.addEventListener("click", () => this.fill(vals));
      btns.append(b);
    }
    const reset = Object.assign(document.createElement("button"), { type: "button", textContent: "모두 기본값으로", id: "tune-reset" });
    reset.addEventListener("click", () => this.fill({}));
    btns.append(reset);
    box.append(sum, warn, what, btns);
    this.rows = [];
    const cur = saved && typeof saved === "object" && !Array.isArray(saved) ? saved : {};
    // 칸이 없는(웹이 모름·spec 형식이 틀림) 저장 값은 보이지 않게 그대로 둔다(저장해도 빠지지 않게)
    this.keep = Object.fromEntries(Object.entries(cur).filter(([k]) => !shown.has(k)));
    this.defs = Object.fromEntries(list.map((t) => [t.k, t.def]));
    for (const t of list) {
      const row = document.createElement("label"); row.className = "field tune-row"; row.dataset.key = t.k;
      const span = document.createElement("span"), b = document.createElement("b"), sm = document.createElement("small");
      b.textContent = t.name;
      const def = t.bool ? (t.def ? "켬" : "끔") : tuneNum(t.def);
      sm.textContent = `${t.desc} · 기본 ${def}${t.bool ? "" : ` · 범위 ${tuneNum(t.min)}~${tuneNum(t.max)}`}`;
      span.append(b, sm);
      let hint = null;
      if (t.k === "bpm_min") {   // 느린 흔들림 안내: 12보다 낮출 때만
        hint = document.createElement("small"); hint.className = "tune-hint"; hint.textContent = TUNE_SLOW_WARN; hint.hidden = true;
        span.append(hint);
      }
      let input;
      if (t.bool) {
        input = document.createElement("select");
        for (const [v, text] of [["", "기본"], ["true", "켬"], ["false", "끔"]]) input.append(new Option(text, v));
        input.value = typeof cur[t.k] === "boolean" ? String(cur[t.k]) : "";
      } else {
        input = Object.assign(document.createElement("input"), { type: "number", min: t.min, max: t.max, step: t.step || "any",
          placeholder: tuneNum(t.def), inputMode: "decimal" });
        input.value = typeof cur[t.k] === "number" ? tuneNum(cur[t.k]) : "";
      }
      input.setAttribute("aria-label", t.name);
      input.addEventListener("input", () => this.update());
      input.addEventListener("change", () => this.update());
      row.append(span, input); box.append(row);
      this.rows.push({ t, input, row, hint });
    }
    const bad = document.createElement("p"); bad.className = "note warn"; bad.id = "tune-bad"; bad.hidden = true;
    box.append(bad);
    fs.append(box);
    this.el = { hid, count, bad };   // 아직 문서에 붙기 전이라 id 로 찾지 않는다
    this.update();
  },
  fill(vals) {
    for (const { t, input } of this.rows) {
      const v = vals[t.k];
      input.value = v === undefined ? "" : t.bool ? String(v) : tuneNum(v);
    }
    this.update(); updateSaveBar();
  },
  // 칸 → 보낼 값(바꾼 값만 + 칸 없는 저장 값, 하나도 없으면 null). 범위·순서가 틀리면 msg. 순서는 기본값과 합친 실제 값으로 본다
  value() {
    const out = { ...this.keep }, bad = [];
    for (const { t, input } of this.rows) {
      if (input.value === "") continue;
      if (t.bool) { out[t.k] = input.value === "true"; continue; }
      const v = Number(input.value);
      if (!Number.isFinite(v) || v < t.min || v > t.max || (t.int && !Number.isInteger(v))) { bad.push(t.name); continue; }
      out[t.k] = v;
    }
    const pick = (k) => (typeof out[k] === "number" ? out[k] : typeof this.defs[k] === "number" ? this.defs[k] : null);
    let msg = bad.length ? `범위를 벗어난 값: ${bad.join(", ")}` : "";
    const wmin = pick("window_min_s"), wmax = pick("window_max_s"), bmin = pick("bpm_min"), bmax = pick("bpm_max");
    if (!msg && wmin !== null && wmax !== null && wmin > wmax) msg = "모으는 시간은 최소가 최대보다 길 수 없습니다";
    if (!msg && bmin !== null && bmax !== null && bmin >= bmax) msg = "호흡수 범위는 최소가 최대보다 작아야 합니다";
    if (!msg && wmin !== null && bmin !== null && wmin * bmin / 60 < 2) msg = TUNE_CYCLES_WARN;
    return { obj: Object.keys(out).length ? out : null, msg };
  },
  update() {
    const { hid, count, bad: badEl } = this.el || {};
    if (!hid) { this.bad = ""; return; }
    const { obj, msg } = this.value();
    hid.value = JSON.stringify(obj);
    this.bad = msg;
    let n = 0;
    for (const { input, row, hint } of this.rows) {
      const on = input.value !== ""; row.classList.toggle("tune-set", on); if (on) n++;
      if (hint) hint.hidden = !(on && Number(input.value) < TUNE_SLOW_BPM);
    }
    setText(count, n ? `바꾼 값 ${n}개` : "모두 기본");
    badEl.hidden = !msg; setText(badEl, msg);
  },
};
// 설정 탭 야간 모드 묶음 위: 공기계가 잰 밝기(1초마다 /api/state 로 갱신. 공기계는 10초마다 알린다)
const nightLux = {
  update(c) {
    const el = $("night-lux-now");
    if (!el || !c) return;
    el.textContent = nightLuxText(c);
  },
};
// 고른 소스(night_source)의 값 night_lux 를 앞에, 다른 쪽을 참고로 뒤에 둔다.
// - camera: 카메라로 잰 밝기(추정) · 조도 센서 값(공기계 화면이 켜져 있을 때만). 0.3.26 앱도 이 모양(night_camera_lux 없음)
// - sensor(0.3.27~): 조도 센서 값 · 카메라 추정값(night_camera_lux). 센서 값이 없으면 화면이 꺼져 있을 수 있다고 알린다
// - 옛 앱(night_source 없음): 조도 센서 값. 공기계 화면이 꺼지면 센서 값이 멈출 수 있어 그렇게 알린다
function nightLuxText(c) {
  const ok = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0;
  const t = (v) => `${+v.toFixed(1)} lux`;
  if (c.night_source === "camera") {
    return `지금 카메라로 잰 밝기: ${ok(c.night_lux) ? `약 ${t(c.night_lux)}` : "모름"}`
      + (ok(c.night_sensor_lux) ? ` · 조도 센서 ${t(c.night_sensor_lux)}` : "");
  }
  if (c.night_source === "sensor") {
    return `지금 조도 센서로 잰 밝기: ${ok(c.night_lux) ? t(c.night_lux) : "모름(공기계 화면이 꺼져 있을 수 있음)"}`
      + (ok(c.night_camera_lux) ? ` · 카메라 약 ${t(c.night_camera_lux)}` : "");
  }
  if (c.night_reason === "no_sensor") return "이 공기계에서는 조도 센서를 쓸 수 없습니다";
  return `지금 이 공기계가 잰 밝기: ${ok(c.night_lux) ? t(c.night_lux) : "모름"} (공기계 화면이 꺼져 있으면 바뀌지 않을 수 있음)`;
}
async function loadSettings() {
  const form = $("settings-form");
  $("settings-save").disabled = true; $("settings-save").textContent = "저장";
  $("settings-note").textContent = "공기계에서 읽는 중…";
  try {
    settingsData = await apiJson("/api/config");
  } catch (e) {
    settingsData = null;
    form.replaceChildren(); $("settings-note").textContent = e.message === "login" ? "" : `읽지 못했습니다: ${e.message}`; return;
  }
  form.replaceChildren();
  const lens = settingsData.lens_id !== undefined ? await lensCard() : null;   // 렌즈를 지원하는 공기계 앱일 때만
  const ctx = await settingsContext();
  // 지금 렌즈(없으면 기본 렌즈)의 지원 해상도·fps
  const setLens = (l) => { ctx.lens = l; ctx.hqSizes = sizeList(l?.hq_sizes); ctx.lqSizes = sizeList(l?.lq_sizes); };
  setLens((lensList || []).find((l) => l.id === settingsData.lens_id) || (lensList || []).find((l) => l.default));
  ctx.lens0 = ctx.lens;   // 지금 공기계가 쓰는 렌즈(상태의 지원 목록은 이 렌즈 기준)
  if (lens) form.append(lens);
  const capRows = [];   // 렌즈·해상도에 따라 목록이 바뀌는 칸
  const strRows = [];   // 렌즈가 지원하는 값만 고를 수 있는 문자열 칸(노이즈 제거)
  // 지원 목록은 공기계 상태(IFC-05, 지금 렌즈 기준)에만 있다(/lenses 에는 없음). 그래서
  // - 지금 렌즈 그대로면: 상태 목록에 없는 값은 고를 수 없다(모르면 기본값만)
  // - 렌즈를 바꿔 고르는 중이면: 새 렌즈의 목록을 아직 몰라 모든 값을 고를 수 있게 둔다.
  //   앱은 지원하지 않는 값도 저장하고 기본값(auto)으로 동작하므로 막을 까닭이 없다
  // - 저장된 값은 지원하지 않아도 그대로 둔다(앱이 auto 로 동작 중이고, 다른 렌즈로 돌아가면 다시 쓰임)
  const fillStr = (r) => {
    const k = r.spec.modes, saved = settingsData[r.spec.str];
    const modes = ctx.lens !== ctx.lens0 ? null : ctx[k] || [r.spec.def];
    for (const o of r.input.options) {
      const no = modes && !modes.includes(o.value);
      o.disabled = no && o.value !== saved;
      o.textContent = strText(r.spec, o.value)
        + (no ? (o.value === saved ? " (이 렌즈는 지원 안 함, 자동으로 동작)" : " (이 렌즈는 지원 안 함)") : "");
    }
    if (r.input.selectedOptions[0]?.disabled) r.input.value = saved;
  };
  const pickOf = (paths) => {
    const r = capRows.find((x) => x.spec.paths[0] === paths[0]);
    return r ? JSON.parse(r.row.querySelector("select").value) : paths.map((p) => settingsData[p]);
  };
  const refreshCaps = () => {
    const hq = pickOf(["hq_width", "hq_height"]), lq = pickOf(["lq_width", "lq_height"]);
    for (const r of capRows) {
      if (r.spec.paths[0] === "fps") ctx.fps = fpsFor(ctx, hq, lq);
      const old = r.row.querySelector("select");
      const nu = choiceSelect(r.spec, ctx, JSON.parse(old.value));
      old.replaceWith(nu);
    }
  };
  ctx.nightOn = settingsData.night_on_lux;   // 끄는 밝기 목록은 켜는 밝기보다 큰 값만
  for (const [title, fields] of SETTINGS) {
    const fs = document.createElement("fieldset"), lg = document.createElement("legend");
    lg.textContent = title; fs.append(lg);
    if (title === "야간 모드" && settingsData.night_mode !== undefined) {
      const now = document.createElement("p"); now.className = "night-now"; now.id = "night-lux-now";
      now.setAttribute("role", "status");
      fs.append(now);
    }
    const card = document.createElement("div"); card.className = "card"; card.style.margin = "0 16px"; card.append(fs);
    for (const [a, b, invert] of fields) {
      let label, input;
      if (typeof b === "string") {   // 켜고 끄기
        if (settingsData[a] === undefined) continue;
        if (a === "breath_hires" && !ctx.hiresKnown) continue;
        label = b; input = document.createElement("input"); input.type = "checkbox";
        input.checked = invert ? !settingsData[a] : !!settingsData[a];
        input.dataset.path = a; input.dataset.kind = invert ? "boolneg" : "bool";
      } else if (b.str) {   // 문자열 값 고르기(초점 방식 칸과 같은 방식)
        if (settingsData[b.str] === undefined) continue;
        label = a; input = strSelect(b, settingsData[b.str]);
      } else {
        if (b.paths.some((p) => settingsData[p] === undefined)) continue;
        if (b.paths[0] === "fps")
          ctx.fps = fpsFor(ctx, pickOf(["hq_width", "hq_height"]), pickOf(["lq_width", "lq_height"]));
        label = a; input = choiceSelect(b, ctx);
      }
      const row = document.createElement("label"); row.className = "field";
      const span = document.createElement("span"); span.textContent = label;
      row.append(span, input); fs.append(row);
      if (a === "breath_hires") {
        const p = document.createElement("p"); p.className = "note";
        p.textContent = BREATH_HIRES_NOTE; fs.append(p);
      }
      if (typeof b !== "string") {
        if (b.caps) capRows.push({ spec: b, row });
        if (b.str && b.modes) {
          const r = { spec: b, input };
          strRows.push(r); fillStr(r);
        }
        if (b.str && b.note) {
          const p = document.createElement("p"); p.className = "note";
          const now = b.str === "noise_mode" ? ctx.noise_now : null;
          p.textContent = b.note + (b.modes ? ". 렌즈가 지원하지 않는 값은 자동으로 동작합니다" : "")
            + (now && now !== settingsData[b.str] ? ` · 지금 실제로 쓰는 값: ${b.options[now] || now}` : "");
          fs.append(p);
        }
      }
    }
    if (fs.querySelector(".field") === null) continue;   // 공기계 앱이 이 묶음의 값을 하나도 모름(옛 앱)
    if (title === "야간 모드") {
      const warn = document.createElement("p"); warn.className = "note warn"; warn.id = "night-order"; warn.hidden = true;
      warn.textContent = "끄는 밝기는 켜는 밝기보다 커야 합니다. 끄는 밝기를 다시 고르세요(이대로는 저장되지 않음)";
      const what = document.createElement("p"); what.className = "note";
      what.textContent = "어두우면 프레임을 낮춰 빛을 더 받고 노이즈 제거를 강하게 합니다. 움직임이 더 번질 수 있습니다";
      const ref = document.createElement("p"); ref.className = "note";
      ref.textContent = "대략 1 이하는 거의 깜깜한 방, 1~5는 수면등, 10~50은 어두운 조명, 100 이상은 보통 실내등입니다. "
        + (settingsData.night_source !== undefined   // 조도 소스를 고를 수 있으면(0.3.27~) 바꿔도 맞는 문구
          ? "카메라로 잰 밝기는 추정값이라 조도계와 다를 수 있고, 조도 센서 값은 놓는 방향과 기종에 따라 다릅니다. 위에 보이는 값을 보고 공기계마다 기준을 맞추세요"
          : lastState?.camera?.night_source === "camera"
          ? "밝기는 카메라가 비추는 곳을 보고 추정한 값이라 조도계와 다를 수 있습니다. 위에 보이는 값을 보고 공기계마다 기준을 맞추세요"
          : "센서는 보통 화면 쪽에 있어 놓는 방향과 기종에 따라 값이 다르니, 위에 보이는 값을 보고 공기계마다 맞추세요");   // 옛 앱
      fs.append(warn, what, ref);
      if (settingsData.night_source !== undefined) {   // 조도 소스 칸이 있을 때만(0.3.27~)
        for (const text of ["조도 센서는 공기계 화면이 꺼지면 값이 멈출 수 있고, 그때는 야간 모드를 지금 상태 그대로 둡니다",
                            "두 방식은 같은 곳에서도 숫자가 다릅니다. 조도 소스를 바꾸면 켜는·끄는 밝기도 위 값을 보고 다시 맞추세요"]) {
          const p = document.createElement("p"); p.className = "note"; p.textContent = text; fs.append(p);
        }
      }
    }
    if (title === "호흡수 추정 (참고용)") {
      // 켤 때 안내(늘 보임)
      for (const [text, warn] of [["참고용 추정값이며 의료기기가 아닙니다. 무호흡을 알려 주지 않고, 알림도 보내지 않습니다", true],
                                  ["공기계와 충전선은 아기 침대에서 떼어 벽이나 튼튼한 거치대에 두세요(침대에서 1m 이상). 아기에게 스티커나 물건을 붙이지 마세요", true],
                                  ["켜면 실시간 화면에 고른 점과 영역이 보입니다. 점이 가슴·배에 있는지 확인하고, 아니면 영상 위에서 영역을 그리세요", false]]) {
        const p = document.createElement("p"); p.className = warn ? "note warn breath-warn" : "note"; p.textContent = text;
        fs.append(p);
      }
      // 시험 설정(접힘). breath_tune 을 모르는 앱이면 칸 대신 앱 업데이트 안내.
      // breath_tune 은 있는데 spec 이 없거나 틀리면 같은 안내(기본값·범위를 모름). spec 은 읽기 전용이라 저장할 때 보내지 않는다
      const tuneList = settingsData.breath_tune !== undefined ? tuneRows(settingsData.breath_tune_spec) : null;
      if (tuneList) tuneForm.build(fs, settingsData.breath_tune, settingsData.breath_tune_spec, tuneList);
      else {
        tuneForm.rows = []; tuneForm.el = null; tuneForm.keep = {}; tuneForm.defs = {};
        const p = document.createElement("p"); p.className = "note"; p.id = "tune-old";
        p.textContent = "호흡 측정 시험 설정은 공기계 앱을 업데이트해야 쓸 수 있습니다"; fs.append(p);
      }
      recPanel.build(fs);   // 점 움직임 기록(시험용, app-breathrec.js). 읽기 전에는 부르지 않는다(이 함수는 시작 뒤에만 불림)
      facePanel.build(fs);  // 얼굴 잡힘 세기(시험용, app-breathrec.js)
    }
    const wrap = document.createElement("div"); wrap.style.marginTop = "12px"; wrap.append(card); form.append(wrap);
  }
  nightForm.refresh(form, ctx);
  nightLux.update(lastState?.camera);
  onLensChange = (l) => { setLens(l); refreshCaps(); strRows.forEach(fillStr); updateSaveBar(); };
  form.onchange = (e) => {
    if (e.target.dataset.paths && /_(width|height)/.test(e.target.dataset.paths)) refreshCaps();
    if (e.target.dataset.path === "night_mode" || /night_on_lux/.test(e.target.dataset.paths || "")) nightForm.refresh(form, ctx);
    updateSaveBar();
  };
  updateSaveBar();
  checkMismatchNow();   // 설정 탭을 열 때 차이가 있으면 알림(같은 차이는 한 번만)
}
$("settings-reload").addEventListener("click", loadSettings);
$("settings-save").addEventListener("click", async () => {
  if (!settingsData) return;
  const out = { version: settingsData.version, ...settingsChanges() };
  if (Object.keys(out).length === 1) return updateSaveBar();
  if (nightForm.bad) return updateSaveBar("야간 모드: 끄는 밝기를 켜는 밝기보다 크게 고른 뒤 저장하세요");
  if ("breath_tune" in out && tuneForm.bad) return updateSaveBar(`호흡 측정 시험 설정: ${tuneForm.bad}`);
  updateSaveBar("저장 중…"); $("settings-save").disabled = true;
  const restart = ["lens_id", "hq_width", "hq_height", "lq_width", "lq_height", "fps", "hq_bitrate", "lq_bitrate"].some((k) => k in out);
  try {
    settingsData = await apiJson("/api/config", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(out) });
    // 줌·렌즈를 바꾸면 서버가 호흡 측정 영역도 같이 옮긴다(roi_follow: 서버가 붙인 결과, 공기계 설정 아님)
    const rf = settingsData.roi_follow; delete settingsData.roi_follow;
    const roiMsg = rf?.result === "moved" ? "호흡 측정 영역도 줌에 맞춰 옮겼습니다"
      : rf?.result === "redraw" ? ROI_REDRAW[rf.reason] || ROI_REDRAW.too_small : "";
    updateSaveBar((restart ? "저장했습니다. 공기계가 촬영을 다시 시작합니다(실시간 잠깐 끊김)" : "저장했습니다") + (roiMsg ? ` · ${roiMsg}` : ""));
    if (rf) pollState();
    if (restart) watchMismatchAfterSave();
  } catch (e) {
    updateSaveBar(e.message === "login" ? "" : e.status === 409
      ? "다른 곳에서 먼저 바꿨습니다. 다시 읽기를 누른 뒤 저장하세요"
      : e.code === "lenses_not_ready" ? "공기계가 렌즈를 시험하는 중입니다. 잠시 뒤 다시 저장하세요"
      : e.code === "night_lux_order" ? "야간 모드: 끄는 밝기는 켜는 밝기보다 커야 합니다"
      : e.elevate ? "관리자 시간이 끝나 저장하지 못했습니다. 관리자 암호를 다시 넣은 뒤 저장하세요(고친 값은 남아 있음)"
      : `저장하지 못했습니다: ${e.code || e.message}`);
  }
});
// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("settings");   // 읽힘 표시(app-start.js 가 본다)
