"use strict";
// 홈캠 웹 화면 1/13: 공통 도구, 공기계 고르기, 손님 모드(역할), 탭, 첫 화면 진단.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====

const $ = (id) => document.getElementById(id);
const mins = (s) => Math.max(1, Math.ceil(s / 60));   // 남은 초 → 분(올림, 최소 1)
const MIN = 60 * 1000, HOUR = 60 * MIN;
// 실시간 재생 위치(VIEW-03). 재생 위치는 받은 끝보다 "버퍼 목표"만큼 뒤에 둔다.
// 버퍼 목표는 최근 10초 동안 데이터가 온 가장 긴 간격으로 정한다(조각 길이는 공기계가 정함: 0.1~0.5초,
// 와이파이 흔들림 포함). 간격보다 넉넉해야 조각 사이에 멈추지 않고, 짧을수록 지연이 적다
const LIVE_TARGET_MIN_S = 0.4, LIVE_TARGET_MAX_S = 1.5;
const LIVE_TARGET_START_S = 1.0;   // 간격을 재기 전(연결 직후)
const LIVE_FAST_OVER_S = 0.5;      // 목표보다 이만큼 더 밀리면 1.1배로 재생해 따라잡는다(건너뛰지 않아 멈칫 없음)
const LIVE_JUMP_S = 4.0;           // 이보다 밀리면(예: 끊겼다 다시 옴) 목표 위치로 건너뛴다
function liveTarget(gaps) {
  if (gaps.length < 5) return LIVE_TARGET_START_S;
  const worst = Math.max(...gaps.map((g) => g.d));
  return Math.min(LIVE_TARGET_MAX_S, Math.max(LIVE_TARGET_MIN_S, worst * 1.5 + 0.15));
}

// ---------------- 공기계 고르기(여러 대) ----------------
// 공기계마다 다른 API(영상·녹화·설정·상태·회전·통화)에는 고른 공기계를 cam 인자로 붙인다.
// 공기계가 한 대면 붙이지 않는다(1대 구성의 요청은 그대로). 고른 공기계는 보는 기기마다 기억한다
const CAM_API = /^\/api\/(live|media\/|thumb\/|timeline|state|config|lenses|view|call\/|breath\/rec|breath\/series|face-count)/;
const camSel = {
  id: null,      // 고른 공기계 id. null = 첫 공기계(cam 인자 없음)
  list: [],      // [{id, name, ok, call_accept}] (/api/state cams)
  init() {
    try { this.id = localStorage.getItem("homecam.cam") || null; } catch (_) { /* 기본: 첫 공기계 */ }
  },
  url(path) {
    if (!this.id || !CAM_API.test(path) || /[?&]cam=/.test(path)) return path;   // 공기계를 정해 보내는 요청(1분 세기)은 그대로
    return `${path}${path.includes("?") ? "&" : "?"}cam=${encodeURIComponent(this.id)}`;
  },
  name() {
    if (this.list.length < 2) return "";
    const c = this.list.find((x) => x.id === (this.id || this.list[0].id));
    return c ? c.name : "";
  },
  // /api/state 의 공기계 목록으로 고르기 칸을 맞춘다. 고른 공기계가 없어졌으면 첫 공기계로
  sync(cams) {
    const list = Array.isArray(cams) ? cams : [];
    const sel = $("cam-pick");
    const key = JSON.stringify(list.map((c) => [c.id, c.name]));
    if (key !== this.key) {
      this.key = key;
      sel.replaceChildren(...list.map((c) => new Option(c.name, c.id)));
      this.list = list;
      if (player.labelText) player.setLabel(player.labelText, player.labelLive);   // 이름을 붙여 다시 쓴다
    }
    this.list = list;
    sel.hidden = list.length < 2;
    for (const o of sel.options) {
      const c = list.find((x) => x.id === o.value);
      o.textContent = c ? `${c.name}${c.ok === false ? " (끊김)" : ""}` : o.textContent;
    }
    if (list.length < 2) { if (this.id) this.choose(null); return; }
    if (this.id && !list.some((c) => c.id === this.id)) return this.choose(list[0].id);
    sel.value = this.id || list[0].id;
    sel.disabled = !!call.pc;   // 통화 중에는 바꾸지 않는다
  },
  choose(id) {
    if (typeof grid !== "undefined" && grid.on) grid.exit();   // 격자 보기에서 고르면 그 공기계 한 대 보기
    if (id === this.id) return player.live();
    this.id = id;
    try { if (id) localStorage.setItem("homecam.cam", id); else localStorage.removeItem("homecam.cam"); } catch (_) { /* 기억 못 해도 동작 */ }
    lastState = null;
    detBadge.clear();   // 옛 공기계의 감지 배지를 바로 숨긴다
    batBadge.clear();
    breathView.clear();
    timeline.reset();
    renderEventList();
    liveWithView();
    pollState();
    if ($("tab-settings").classList.contains("on")) loadSettings();
  },
};
camSel.init();
$("cam-pick").addEventListener("change", (e) => camSel.choose(e.target.value));

async function api(path, opts = {}) {
  const r = await fetch(camSel.url(path), { credentials: "same-origin", ...opts });
  if (r.status === 401) {
    // 관리자 암호가 틀려 끊긴 경우 로그인 화면에 까닭을 보인다(주소에 넣지 않고 이 탭의 sessionStorage 로)
    const j = await r.clone().json().catch(() => ({}));
    if (j.why === "admin_wrong") try { sessionStorage.setItem("homecam.logoutWhy", "admin_wrong"); } catch (_) {}
    location.replace("/login");
    throw new Error("login");
  }
  return r;
}
async function apiJson(path, opts) {
  const r = await api(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(j.error || `오류 ${r.status}`), { status: r.status, code: j.code, elevate: !!j.elevate });
  return j;
}

// ---------------- 손님 모드(관리자 암호) ----------------
// 웹 암호로 로그인하면 손님(실시간 보기·소리·공기계 고르기·격자). 녹화·영상통화·설정·상태는 관리자 암호를 넣어야 쓴다.
// 역할은 RPi가 서명한 쿠키 안에만 있다(이 화면은 /api/state 의 role 로 알기만 함). 관리자는 30분 뒤 손님으로 돌아간다.
// "30분 연장"은 사람이 누를 때만 지금부터 30분으로 다시 맞춘다(RPi가 정함, 암호를 넣은 때부터 4시간까지). 저절로 늘리지 않는다
const ADMIN_SOON_S = 5 * 60;   // 남은 시간이 이보다 적으면 연장 단추를 눈에 띄게(설정을 고치다 끝나지 않게)
const role = {
  admin: false, set: true, leftS: 0, moreS: null, lockS: 0, after: null, extending: false,
  apply(s) {
    const was = this.admin;
    this.admin = s.role ? s.role === "admin" : true;   // 옛 RPi(역할 없음)는 모두 관리자
    this.set = s.role ? !!s.admin_set : true;
    this.leftS = s.admin_left_s || 0;
    document.body.classList.toggle("guest", !this.admin);
    $("admin-pill").hidden = !(this.admin && s.role);
    $("admin-left").textContent = `${Math.max(1, Math.ceil(this.leftS / 60))}분`;
    if (s.admin_more_s !== undefined) this.moreS = s.admin_more_s;
    this.paintExtend();
    this.lockS = s.admin_lock_s || 0;   // 관리자 암호를 여러 번 틀려 잠긴 남은 시간(RPi가 알려 줌)
    $("guest-bar-btn").hidden = !this.set;
    $("guest-bar-btn").disabled = this.lockS > 0;
    $("guest-bar-text").textContent = !this.set
      ? "관리자 암호가 아직 정해지지 않아 실시간 보기만 쓸 수 있습니다. "
        + "RPi에서 sudo sh /opt/homecam/set-admin-password.sh 로 암호를 넣으면 다시 시작합니다"
      : this.lockS > 0 ? `관리자 암호를 여러 번 틀려 잠겼습니다(${mins(this.lockS)}분 남음)`
      : "녹화·영상통화·설정·상태는 관리자 암호가 필요합니다";
    if (was && !this.admin) this.dropped();
  },
  paintExtend(why) {
    const btn = $("admin-extend"), note = $("admin-extend-why");
    const known = typeof this.moreS === "number";   // 옛 RPi(값 없음)는 단추를 숨긴다
    btn.hidden = !known;
    const full = known && this.moreS <= 0;
    btn.disabled = this.extending || full;
    btn.classList.toggle("soon", known && !full && this.leftS < ADMIN_SOON_S);
    const t = why || (full ? "암호를 넣은 때부터 4시간이 한도라 더 늘릴 수 없습니다" : "");
    note.hidden = !t; note.textContent = full ? "4시간 한도" : t;   // 자세한 까닭은 단추 title
    btn.title = t;
  },
  async extend() {   // 관리자 시간 연장. 화면(저장 안 한 설정, 탭, 스크롤)은 건드리지 않는다
    if (this.extending || !this.admin) return;
    this.extending = true; this.paintExtend();
    let r, j = {};
    try {
      r = await api("/api/admin/extend", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      j = await r.json().catch(() => ({}));
    } catch (e) {
      this.extending = false; this.paintExtend(e.message === "login" ? "" : "RPi에 연결하지 못했습니다");
      return;
    }
    this.extending = false;
    if (r.ok || j.code === "extend_limit") {
      this.apply({ role: "admin", admin_set: true, admin_left_s: j.admin_left_s || this.leftS, admin_more_s: j.admin_more_s ?? 0 });
      return;
    }
    this.paintExtend(j.error || `오류 ${r.status}`);
    pollState();   // 관리자 시간이 이미 끝났으면 전처럼 손님으로(다시 쓰려면 암호)
  },
  dropped() {   // 관리자 → 손님(시간 끝, 손님으로). 녹화 재생·설정·상태에서 실시간 보기로 돌아온다
    if (breathView.drawing) { breathView.stopDraw(); focusPick.hint("관리자 시간이 끝나 영역 그리기를 취소했습니다", 4000); }
    const view = document.querySelector('nav.tabs button[data-tab="view"]');
    if (!$("tab-view").classList.contains("on")) view.click();
    if (player.mode !== "live" && player.mode !== "grid" && !grid.on) player.live();
  },
  ask(after) {   // 관리자 암호 창. 맞으면 after() 를 부른다
    if (!this.set || this.lockS > 0) return;
    this.after = after || null;
    $("elevate-pw").value = "";
    $("elevate-msg").textContent = "";
    $("elevate-dialog").showModal();
    $("elevate-pw").focus();
  },
  async submit() {
    const msg = $("elevate-msg");
    msg.textContent = "확인 중…";
    let r, j = {};
    try {
      r = await api("/api/elevate", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: $("elevate-pw").value }) });
      j = await r.json().catch(() => ({}));
    } catch (e) {
      msg.textContent = e.message === "login" ? "" : "RPi에 연결하지 못했습니다";
      return;
    }
    $("elevate-pw").value = "";
    if (r.ok) {
      $("elevate-dialog").close();
      this.apply({ role: "admin", admin_set: true, admin_left_s: j.admin_left_s || 1800, admin_more_s: j.admin_more_s });
      pollState();
      const after = this.after; this.after = null;
      if (after) after();
      return;
    }
    if (r.status === 429 && j.lock_s) this.apply({ role: "guest", admin_set: this.set, admin_lock_s: j.lock_s });
    msg.textContent = r.status === 429
      ? (j.lock_s ? `여러 번 틀려 막혔습니다. ${mins(j.lock_s)}분 뒤에 다시 시도하세요` : "여러 번 틀려 잠시 막혔습니다. 잠시 뒤에 다시 시도하세요")
      : (j.error || `오류 ${r.status}`);
  },
  async demote() {
    try { await api("/api/demote", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); } catch (_) {}
    this.apply({ role: "guest", admin_set: this.set, admin_left_s: 0 });
    pollState();
  },
};
$("elevate-form").addEventListener("submit", (e) => { e.preventDefault(); role.submit(); });
$("elevate-cancel").addEventListener("click", () => { role.after = null; $("elevate-dialog").close(); });
$("guest-bar-btn").addEventListener("click", () => role.ask());
$("demote").addEventListener("click", () => role.demote());
$("admin-extend").addEventListener("click", () => role.extend());
const pad = (n) => String(n).padStart(2, "0");
function fmtTime(ms, withSec = true) {
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}${withSec ? ":" + pad(d.getSeconds()) : ""}`;
}
function fmtDay(ms) {
  const d = new Date(ms), t = new Date();
  if (d.toDateString() === t.toDateString()) return "오늘";
  const y = new Date(t); y.setDate(t.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return "어제";
  return `${d.getMonth() + 1}/${d.getDate()}`;
}
function fmtBytes(b) {
  if (b == null) return "-";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i >= 3 ? 1 : 0)} ${u[i]}`;
}
function fmtAgo(s) {
  if (s == null) return "-";
  if (s < 60) return `${Math.round(s)}초 전`;
  if (s < 3600) return `${Math.round(s / 60)}분 전`;
  return `${Math.round(s / 3600)}시간 전`;
}
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

// ---------------- 탭 ----------------
document.querySelectorAll("nav.tabs button").forEach((b) => b.addEventListener("click", () => {
  if (b.dataset.tab !== "view" && !role.admin) return role.ask(() => b.click());   // 설정·상태는 관리자만
  document.querySelectorAll("nav.tabs button").forEach((x) => x.classList.toggle("on", x === b));
  document.querySelectorAll("section.tab").forEach((s) => s.classList.toggle("on", s.id === `tab-${b.dataset.tab}`));
  if (b.dataset.tab === "settings") loadSettings();
  if (b.dataset.tab === "status") refreshStatus();
}));

// ---------------- 첫 화면 진단 ----------------
// 스마트폰 콘솔을 볼 수 없으므로 페이지 탐색·리소스·실시간 영상 단계를 RPi 로그로 보낸다(페이지마다 두 번).
// 1) "load": 페이지를 불러온 직후(TLS 연결·페이지 로드가 오래 걸렸는지)
// 2) "play": 첫 재생 1초 뒤. 첫 재생이 DIAG_NO_PLAY_S 초 안에 없으면 "timeout"으로 보낸다. 그 전에 화면을 떠나면 "leave"
// 비밀값·쿠키·주소는 담지 않는다(시각, 상태, 브라우저 종류만)
const DIAG_NO_PLAY_S = 15, DIAG_MAX_EVENTS = 60;
const diag = {
  ev: [], info: {}, done: false, loadSent: false, timer: null,
  add(kind, detail) {
    if (this.done || this.ev.length >= DIAG_MAX_EVENTS) return;
    const e = { t: +(performance.now() / 1000).toFixed(2), k: kind };
    const v = document.getElementById("video");
    if (v) {
      e.rs = v.readyState; e.ct = +v.currentTime.toFixed(2);
      const b = v.buffered;
      if (b.length) e.buf = [+b.start(0).toFixed(2), +b.end(b.length - 1).toFixed(2), b.length];
    }
    if (player.ms) e.ms = player.ms.readyState;
    try {
      const sbuf = player.sb && player.sb.buffered;
      if (sbuf && sbuf.length) e.sbuf = [+sbuf.start(0).toFixed(2), +sbuf.end(sbuf.length - 1).toFixed(2), sbuf.length];
    } catch (_) { /* SourceBuffer 가 없어짐 */ }
    if (detail) Object.assign(e, detail);
    this.ev.push(e);
  },
  // 탐색·리소스 시각은 페이지 시작(0)부터 초 단위. 연결을 다시 쓰면 connect·tls 는 0 이다
  timings(x) {
    const s = (v) => (v ? +(v / 1000).toFixed(3) : 0);
    return {
      start: s(x.startTime), dns: s(x.domainLookupEnd - x.domainLookupStart),
      connect: s(x.connectEnd - x.connectStart),
      tls: x.secureConnectionStart > 0 ? s(x.connectEnd - x.secureConnectionStart) : 0,
      req: s(x.requestStart), ttfb: s(x.responseStart), end: s(x.responseEnd), p: x.nextHopProtocol,
    };
  },
  body(stage) {
    const nav = performance.getEntriesByType("navigation")[0];
    const res = performance.getEntriesByType("resource")
      .filter((x) => /\/(app-core\.js|app-start\.js|style\.css|theme\.js|api\/live|api\/state)/.test(x.name))
      .slice(0, 12)
      .map((x) => ({ n: new URL(x.name).pathname + new URL(x.name).search, ...this.timings(x) }));
    const c = navigator.connection;
    let login = null;   // 바로 앞의 로그인 화면 연결 시간(login.js 가 남김)
    try {
      login = JSON.parse(sessionStorage.getItem("homecam.loginNav") || "null");
      if (login && Date.now() - login.at > 10 * 60 * 1000) login = null;
      if (login) delete login.at;
    } catch (_) { login = null; }
    return {
      stage, ua: navigator.userAgent.slice(0, 200), vis: document.visibilityState, login,
      timing: player.timing ? player.timing.T : null, info: this.info,
      nav: nav ? { ...this.timings(nav), type: nav.type, redirects: nav.redirectCount,
        dcl: +(nav.domContentLoadedEventEnd / 1000).toFixed(3), load: +(nav.loadEventEnd / 1000).toFixed(3) } : null,
      net: c ? { type: c.effectiveType, down: c.downlink, rtt: c.rtt } : null,
      res, ev: this.ev,
    };
  },
  post(stage) {
    const data = JSON.stringify(this.body(stage));
    const blob = new Blob([data], { type: "application/json" });
    if (!(navigator.sendBeacon && navigator.sendBeacon("/api/diag", blob))) {
      fetch("/api/diag", { method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "Content-Type": "application/json" }, body: data }).catch(() => {});
    }
  },
  sendLoad() {
    if (this.loadSent || this.done) return;
    this.loadSent = true;
    this.post("load");
  },
  finish(stage) {
    if (this.done) return;
    this.post(stage);
    try { sessionStorage.removeItem("homecam.loginNav"); } catch (_) { /* 없음 */ }
    this.done = true;
    clearTimeout(this.timer);
  },
  played() {
    if (this.done || this.timer === "play") return;
    clearTimeout(this.timer);
    this.timer = "play";
    setTimeout(() => this.finish("play"), 1000);
  },
};
window.addEventListener("load", () => setTimeout(() => diag.sendLoad(), 100));
diag.timer = setTimeout(() => diag.finish("timeout"), DIAG_NO_PLAY_S * 1000);
document.addEventListener("visibilitychange", () => {   // 그 전에 화면을 떠나도 남긴다
  if (document.hidden) { diag.sendLoad(); diag.finish("leave"); }
});

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("core");   // 읽힘 표시(app-start.js 가 본다)
