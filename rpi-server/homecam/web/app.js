"use strict";
// 홈캠 웹 화면: 실시간(fMP4·MSE), 저화질 타임라인과 이벤트 꺾쇠, 이벤트 고화질 재생, 영상통화(WebRTC), 설정, 상태.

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
const CAM_API = /^\/api\/(live|media\/|thumb\/|timeline|state|config|lenses|view|call\/)/;
const camSel = {
  id: null,      // 고른 공기계 id. null = 첫 공기계(cam 인자 없음)
  list: [],      // [{id, name, ok, call_accept}] (/api/state cams)
  init() {
    try { this.id = localStorage.getItem("homecam.cam") || null; } catch (_) { /* 기본: 첫 공기계 */ }
  },
  url(path) {
    if (!this.id || !CAM_API.test(path)) return path;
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
// 역할은 RPi가 서명한 쿠키 안에만 있다(이 화면은 /api/state 의 role 로 알기만 함). 관리자는 30분 뒤 손님으로 돌아간다
const role = {
  admin: false, set: true, leftS: 0, lockS: 0, after: null,
  apply(s) {
    const was = this.admin;
    this.admin = s.role ? s.role === "admin" : true;   // 옛 RPi(역할 없음)는 모두 관리자
    this.set = s.role ? !!s.admin_set : true;
    this.leftS = s.admin_left_s || 0;
    document.body.classList.toggle("guest", !this.admin);
    $("admin-pill").hidden = !(this.admin && s.role);
    $("admin-left").textContent = `${Math.max(1, Math.ceil(this.leftS / 60))}분`;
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
      this.apply({ role: "admin", admin_set: true, admin_left_s: j.admin_left_s || 1800 });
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
      .filter((x) => /\/(app\.js|style\.css|theme\.js|api\/live|api\/state)/.test(x.name))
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

// ---------------- 플레이어 ----------------
const video = $("video");
for (const k of ["waiting", "stalled", "playing", "pause", "emptied", "abort", "seeking", "canplay", "loadeddata"]) {
  video.addEventListener(k, () => diag.add(k));
}
video.addEventListener("error", () => diag.add("error", { code: video.error && video.error.code, msg: video.error && String(video.error.message).slice(0, 120) }));
// ---------------- 동작 중 표시(영상 왼쪽 위, 격자 칸) ----------------
// 새 프레임이 실제로 그려졌는지로 판단한다(requestVideoFrameCallback, 없는 브라우저는 currentTime 변화).
// 연결은 살아 있어도 화면이 멈추면 STALL_MS 뒤 "영상 멈춤"(회색 점, 시각도 멈춤). 야간 모드 약 10fps 는 0.1초 간격이라 충분히 짧다.
// 녹화 중(고화질 이벤트 녹화 hq_recording, 관리자 상태에만 있음): 붉은 점 깜빡임 + "녹화 중". 그 밖: 초록 점 맥박 + "실시간".
// 저화질은 늘 녹화되므로 붉은 점의 기준으로 쓰지 않는다. 손님 상태에는 hq_recording 이 없어 "실시간"·"영상 멈춤"만 보인다.
// 맥박·깜빡임은 새 프레임이 온 초마다 한 번 일으킨다. 움직임 줄이기 설정이면 일으키지 않고 색과 글자만 쓴다
const STALL_MS = 3000;
const reduceMotion = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
class FrameWatch {
  constructor(v, onSecond) {
    this.v = v; this.onSecond = onSecond; this.last = 0; this.sec = -1; this.lastWall = 0; this.pending = false; this.prevT = -1;
    this.rvfc = typeof v.requestVideoFrameCallback === "function";
    if (this.rvfc) for (const ev of ["loadeddata", "playing"]) v.addEventListener(ev, () => this.arm());
  }
  arm() {   // 콜백을 하나만 걸어 둔다(src 를 바꿔도 다시 건다)
    if (!this.rvfc || this.pending) return;
    this.pending = true;
    this.v.requestVideoFrameCallback(() => { this.pending = false; this.frame(); this.arm(); });
  }
  poll() {   // requestVideoFrameCallback 이 없으면 재생 위치가 움직였는지로 본다
    if (this.rvfc) { this.arm(); return; }
    const t = this.v.currentTime;
    if (t !== this.prevT && !this.v.paused) { this.prevT = t; this.frame(); }
  }
  frame() {
    this.last = performance.now(); this.lastWall = Date.now();
    const s = Math.floor(this.lastWall / 1000);
    if (s !== this.sec) { this.sec = s; this.onSecond(); }
  }
  reset() { this.last = 0; this.sec = -1; this.prevT = this.v.currentTime; }
  state(now = performance.now()) { return !this.last ? "wait" : now - this.last > STALL_MS ? "stall" : "ok"; }
}
// 점 하나를 맥박(초록) 또는 깜빡임(빨강)으로 한 번 움직인다
function beatDot(dot, rec) {
  if (reduceMotion.matches || !dot || !dot.animate) return;
  dot.animate(rec ? [{ opacity: 1 }, { opacity: 0.15 }, { opacity: 1 }]
                  : [{ transform: "scale(1.7)", opacity: 0.55 }, { transform: "scale(1)", opacity: 1 }],
              { duration: rec ? 900 : 600, easing: "ease-out" });
}
function setText(el, t) { if (el.textContent !== t) el.textContent = t; }
const liveBeat = {
  watch: null, state: "wait",
  init() { this.watch = new FrameWatch(video, () => this.second()); setInterval(() => this.tick(), 250); },
  rec() { return player.mode === "live" && lastState?.camera?.hq_recording === true; },
  second() { this.render(); if (this.state !== "wait" && this.state !== "stall") beatDot($("label").querySelector(".beat"), this.state === "rec"); },
  reset() { this.watch?.reset(); },
  tick() {
    for (const c of grid.cells.values()) {   // 격자 칸도 같은 규칙
      c.watch.poll();
      const w = c.watch.state(), s = w === "ok" && c.cam.rec === true ? "rec" : w;
      if (s !== c.state) c.paint();
    }
    detBadge.render();   // 녹화 재생으로 가거나 공기계를 바꾸면 바로 숨긴다
    breathView.tick();   // 호흡: 5초 넘게 새 값이 없으면 연결 끊김, 녹화 재생이면 숨김
    if (player.mode !== "live" || !player.labelLive) return;
    this.watch.poll();
    const s = this.calc();
    if (s !== this.state) this.render();
  },
  calc() {
    const w = this.watch ? this.watch.state() : "wait";
    return w === "ok" && this.rec() ? "rec" : w;
  },
  render() {
    const el = $("label"), live = !!player.labelLive && player.mode === "live";
    const s = live ? this.calc() : "";
    this.state = s || "wait";
    for (const c of ["ok", "rec", "stall", "wait"]) el.classList.toggle(c, c === s);
    const base = player.labelText || "";
    const text = !live ? base : s === "stall" ? "영상 멈춤" : s === "rec" ? base.replace(/^실시간/, "녹화 중") : base;
    const n = camSel.name();
    // 화면 읽기 프로그램(role="status")이 매번 읽지 않게, 글자가 실제로 바뀔 때만 고친다. 시각은 aria-hidden
    setText($("label-text"), n ? `${n} · ${text}` : text);
    // 시각: 마지막으로 새 프레임이 그려진 때(멈추면 그대로). 첫 프레임 전에는 비운다
    setText($("label-clock"), live && this.watch?.lastWall && s !== "wait" ? fmtTime(this.watch.lastWall) : "");
  },
};
// 실시간 영상 정지/재개(이 화면만, 기억하지 않음: 새로 고침하면 재생). 정지는 영상 받기를 실제로 끊는다(video.pause 가 아님).
// player.live()·LiveCell.start() 가 정지 중이면 붙지 않으므로, 창을 가렸다 돌아오기·화질·공기계 바꾸기·통화 뒤·격자 오가기에도 정지가 남는다.
// 다른 시청자·녹화·감지·SmartThings 영상은 RPi 쪽 일이라 상관없다(마지막 시청자면 RPi 중계도 쉰다)
const livePause = {
  on: false,
  set(on) {
    if (on === this.on) return;
    this.on = on;
    diag.add("pause", { on });
    if (grid.on) { for (const c of grid.cells.values()) c.start(); }
    else if (player.mode === "live" && !call.pc) player.live();
    this.render();
  },
  render() {
    const live = player.mode === "live", b = $("btn-pause");
    b.hidden = !live;   // 녹화 재생에는 브라우저의 재생 버튼을 쓴다
    b.setAttribute("aria-pressed", String(this.on));
    const t = this.on ? "실시간 영상 재개" : "실시간 영상 정지";
    b.title = t; b.setAttribute("aria-label", t);
    $("paused").hidden = !(this.on && live);
    $("grid-bar").hidden = !grid.on;
    $("grid-paused").hidden = !this.on;
    const g = $("grid-pause");
    g.textContent = this.on ? "모두 재개" : "모두 정지";
    g.setAttribute("aria-pressed", String(this.on));
    pipCtl.render();
  },
};
// ---------------- 진짜 전체 화면(이 기기만, 기본 켬) ----------------
// 돌린 영상(90°·180°·270°, 반전)을 CSS 로 돌리지 않고, RPi가 실시간 init 의 트랙 행렬(tkhd)에 회전·반전을 넣어 보낸다(/api/live?rot=&fh=&fv=,
// live.orient_init). 브라우저가 행렬대로 돌려 그리므로(PC Chrome 159, 스마트폰 팝업 화면, 갤럭시 탭 전체 화면 확인) 영상 틀 자체를
// 진짜 전체 화면으로 열고 팝업 화면(PiP)으로도 똑바로 넘길 수 있다. 0.3.33 의 화면 덮기(주소 표시줄이 남음)를 대신한다(사용자 결정 0.3.38)
// - 기본: 저장한 값이 없으면 켬(확인한 환경, NAT_SURE). 끄면 이 기기에 "0"을 저장한다. 손님도 보기 탭에서 끌 수 있다(서버 설정은 그대로)
// - 회전 0°이고 반전이 없으면 rot 를 요청하지 않는다(전과 같은 연결·같은 화면)
// - 한 대 실시간만. 격자·녹화 재생·통화는 지금 방식(CSS 회전) 그대로
// - 같은 연결 안에서는 회전을 바꿀 수 없다(Chrome 은 새 init 의 회전을 따르지 않음). 회전·반전이 바뀌면 다시 연결한다.
//   회전 "자동"으로 바뀐 것(공기계 자세)은 NAT_SETTLE_MS 동안 그대로일 때만 다시 연결한다(자세가 흔들려도 자주 끊지 않게). 직접 고른 값은 바로
// - RPi가 넣지 못하면(X-Homecam-Rot 없음) 그 연결은 지금 방식으로 보인다
// - 좌표(초점·측정 영역·호흡 점)는 viewGeom 이 CSS 회전과 같은 값으로 바꿔 주므로 두 번 돌지 않는다
// - 이번 페이지에서 지금 방식으로 돌아오는 때(broken)
//   - "ignored": 90°·270°인데 videoWidth·videoHeight 가 돌리기 전 크기(X-Homecam-Size)와 같은 방향(브라우저가 행렬을 따르지 않음)
//   - "stall": 진짜 전체 화면에서 데이터는 오는데 프레임이 4초 넘게 멈춤(natWatch)
//   - 화면에 그리는 단계(오버레이)에서만 까맣게 되는 것, 180°·반전만 무시하는 것은 JS 로 알 수 없다(그때는 사용자가 끈다)
const NAT_KEY = "homecam.realfull";
const NAT_SETTLE_MS = 2000;
// 확인한 환경: Chromium 계열(Chrome, 삼성 인터넷 등)이고 MediaSource 가 있음. 아이폰·아이패드(모든 브라우저가 WebKit, 영상 틀 전체 화면이 없고
// ManagedMediaSource), 맥 사파리, 파이어폭스는 확인하지 못해 기본 끔(설정에서 켤 수는 있음)
const NAT_SURE = (() => {
  const ua = navigator.userAgent || "", brands = navigator.userAgentData && navigator.userAgentData.brands;
  // brands 는 HTTPS 에서만 있고 비어 있을 수 있다(UA 바꾸기 등). 없거나 비면 UA 글자로 본다
  const chromium = Array.isArray(brands) && brands.length ? brands.some((b) => /Chromium/.test(b.brand)) : /Chrome\/|SamsungBrowser\//.test(ua);
  const apple = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  return chromium && !apple && typeof window.MediaSource === "function";
})();
const nat = {
  sure: NAT_SURE,
  on: (() => { try { const v = localStorage.getItem(NAT_KEY); return v === "1" || (v !== "0" && NAT_SURE); } catch (_) { return NAT_SURE; } })(),
  broken: null,    // 이번 페이지에서 지금 방식으로 돌아온 까닭("ignored"·"stall")
  act: null,       // { rot, fx, fy, gen, size }: 지금 실시간 연결이 행렬 회전으로 받는 값. size: 돌리기 전 [w, h]
  asked: null,     // 지금 연결을 요청할 때 고른 값(key). 바뀌면 다시 연결
  pend: undefined, timer: 0,   // 자동 회전이 바뀌어 기다리는 key(NAT_SETTLE_MS)
  want() { return this.on && !this.broken; },
  key() {
    if (!this.want() || (viewRot.rot === 0 && viewRot.fx === 1 && viewRot.fy === 1)) return null;
    return `${viewRot.rot},${viewRot.fx},${viewRot.fy}`;
  },
  query() {
    this.asked = this.key();
    return this.asked ? `&rot=${viewRot.rot}&fh=${viewRot.fx < 0 ? 1 : 0}&fv=${viewRot.fy < 0 ? 1 : 0}` : "";
  },
  cur() { const a = this.act; return a && player.mode === "live" && a.gen === player.gen ? a : null; },
  set(h, gen, size) {
    const m = typeof h === "string" ? /^(0|90|180|270),([01]),([01])$/.exec(h) : null;
    const z = typeof size === "string" ? /^([1-9]\d{0,4}),([1-9]\d{0,4})$/.exec(size) : null;
    this.act = m ? { rot: +m[1], fx: m[2] === "1" ? -1 : 1, fy: m[3] === "1" ? -1 : 1, gen, size: z ? [+z[1], +z[2]] : null } : null;
    this.render();
  },
  render() {
    playerEl.classList.toggle("nat-rot", !!this.cur());
    fitAll(); pipCtl.render();
  },
  // 브라우저가 행렬 회전을 따랐는지(90°·270°만 알 수 있음): 영상 크기를 처음 알았을 때와 바뀔 때
  verify() {
    const a = this.cur(), vw = video.videoWidth, vh = video.videoHeight;
    if (!a || !a.size || a.rot % 180 === 0 || a.size[0] === a.size[1] || !vw || !vh || vw === vh) return;
    if ((vw > vh) !== (a.size[0] > a.size[1])) return;   // 가로·세로가 바뀌었다: 따랐다
    this.fallback("ignored");
  },
  fallback(why) {
    this.broken = why; this.act = null; this.note();
    diag.add("realfull-fallback", { why, rot: viewRot.rot }); fullDiag.mark("nat-fallback");
    this.render(); this.check(true);   // 지금 방식으로 다시 연결
  },
  wait(k) {
    clearTimeout(this.timer); this.timer = 0; this.pend = k;
    if (k !== undefined) this.timer = setTimeout(() => { this.pend = undefined; this.timer = 0; this.check(true); }, NAT_SETTLE_MS);
  },
  // 회전·반전·켜기가 바뀌면 연결 중인 실시간을 다시 붙인다. now: 기다리지 않음(직접 바꿈, 켜고 끔, 되돌아옴)
  check(now) {
    pipCtl.render();
    const k = this.key();
    if (player.mode !== "live" || livePause.on || call.pc || !player.abort || this.asked === k) return this.wait(undefined);
    if (now === true || viewRot.choice !== "auto") { this.wait(undefined); diag.add("realfull-reconnect", { from: this.asked, to: k }); return player.live(); }
    if (this.pend !== k) this.wait(k);   // 자동 회전: 같은 값이 NAT_SETTLE_MS 동안 그대로면 다시 연결(매 상태마다 다시 재지 않음)
  },
  setOn(on) {
    this.on = on; this.broken = null;
    try { localStorage.setItem(NAT_KEY, on ? "1" : "0"); } catch (_) { /* 이 화면만 */ }
    for (const id of ["real-full", "real-full-guest"]) { const el = document.getElementById(id); if (el) el.checked = on; }
    diag.add("realfull", { on });
    this.note(); this.check(true);
  },
  note() {
    const t = this.broken === "stall" ? "전체 화면에서 영상이 멈춰 이번에는 지금 방식으로 돌아왔습니다(새로 고침하면 다시 시도)"
      : this.broken === "ignored" ? "이 브라우저는 영상 회전 정보를 따르지 않아 이번에는 지금 방식으로 보입니다(새로 고침하면 다시 시도)" : "";
    for (const n of document.querySelectorAll(".real-full-note")) n.textContent = t;
  },
};
// 데이터는 오는데 프레임이 멈추면(진짜 전체 화면 + 행렬 회전) 지금 방식으로 돌아온다
const NAT_STALL_S = 4;
const natWatch = {
  timer: null, frames: -1, end: -1, stuck: 0,
  sample() {
    const q = video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
    const b = video.buffered, end = b && b.length ? b.end(b.length - 1) : -1;
    return { frames: q ? q.totalVideoFrames : -1, end };
  },
  sync() {
    const want = bigView.isReal() && !!nat.cur();
    if (!want) { clearInterval(this.timer); this.timer = null; return; }
    if (this.timer) return;
    Object.assign(this, this.sample(), { stuck: 0 });
    this.timer = setInterval(() => this.tick(), 1000);
  },
  tick() {
    if (!(bigView.isReal() && nat.cur())) return this.sync();
    const s = this.sample();
    const moving = s.frames !== this.frames, fed = s.end > this.end + 0.2;
    const idle = video.paused || livePause.on || document.hidden || s.frames < 0;
    this.stuck = !idle && !moving && fed ? this.stuck + 1 : 0;
    this.frames = s.frames; this.end = s.end;
    if (this.stuck >= NAT_STALL_S) this.fallback();
  },
  async fallback() {
    clearInterval(this.timer); this.timer = null;
    const ex = document.exitFullscreen || document.webkitExitFullscreen;
    try { if (ex) await ex.call(document); } catch (_) { /* 이미 나옴 */ }
    nat.fallback("stall");   // 지금 방식으로 다시 연결
    if (viewRot.side && !bigView.isFull()) bigView.enterPseudo();
  },
};
// 팝업 화면(PiP, 화면 속 화면). 똑바로 나올 때만 버튼을 보인다: 행렬 회전을 받는 중이거나 돌리지도 뒤집지도 않은 영상.
// CSS 로 돌린 영상은 PiP 창이 원본 방향(옆으로 누움)으로 나온다(PC Chrome 확인)
const pipCtl = {
  ok() { return !!document.pictureInPictureEnabled && typeof video.requestPictureInPicture === "function"; },
  inPip() { return !!document.pictureInPictureElement && document.pictureInPictureElement === video; },
  upright() { return !!nat.cur() || (viewRot.rot === 0 && viewRot.fx === 1 && viewRot.fy === 1); },
  render() {
    const b = document.getElementById("btn-pip");
    if (!b) return;
    const show = this.ok() && (this.inPip()
      || (player.mode === "live" && !livePause.on && !grid.on && !call.pc && this.upright()));
    b.hidden = !show;
    b.setAttribute("aria-pressed", String(this.inPip()));
  },
  async toggle() {
    try {
      if (this.inPip()) await document.exitPictureInPicture();
      else await video.requestPictureInPicture();
    } catch (e) { diag.add("pip-fail", { name: e && e.name }); }
    this.render();
  },
};
const player = {
  mode: "live",         // live | lq | hq
  liveQ: (() => { try { return localStorage.getItem("homecam.q") === "hq" ? "hq" : "lq"; } catch (_) { return "lq"; } })(),
                        // 실시간 화질. 기본 저화질. 고른 화질은 보는 기기마다 기억한다
  retry: null, abort: null, objUrl: null, gen: 0,
  seg: null, ev: null, onMeta: null, seekDone: null,

  setLabel(text, live) {
    this.labelText = text; this.labelLive = live;
    $("label").classList.toggle("live", !!live);
    liveBeat.render();
    recMute.at = null; recMute.update();
    const q = $("quality");
    q.hidden = !live;
    q.textContent = this.liveQ === "lq" ? "고화질로 보기" : "저화질로 보기";
  },
  setMsg(text) { $("msg").textContent = text || ""; $("msg").style.display = text ? "flex" : "none"; },

  stopLive() {
    clearTimeout(this.retry); this.retry = null;
    video.playbackRate = 1;
    this.gen++;
    if (this.abort) { this.abort.abort(); this.abort = null; }
    if (this.objUrl) { URL.revokeObjectURL(this.objUrl); this.objUrl = null; }
    nat.render();   // 행렬 회전은 그 연결에만(녹화 재생·정지는 지금 방식)
  },

  async live() {
    diag.add("live", { q: this.liveQ, vis: document.visibilityState });
    this.stopLive();
    this.mode = "live"; this.seg = null; this.ev = null;
    video.removeAttribute("src"); video.load();
    liveBeat.reset();   // 새로 연결: 첫 프레임까지 회색
    if (livePause.on) {   // 정지 중: 붙지 않는다. 화질 버튼은 남겨 정지한 채 바꿀 수 있게
      this.setLabel("영상 정지됨", false); this.setMsg("");
      $("quality").hidden = false;
      timeline.followNow();
      livePause.render(); breathView.tick();
      return;
    }
    livePause.render();
    this.setLabel(this.liveQ === "hq" ? "실시간 · 고화질" : "실시간", true); this.setMsg("연결 중…");
    timeline.followNow();
    return this.liveFmp4();
  },

  // 공기계 fMP4 를 RPi가 나눠 주는 것을 MSE 로 재생한다(IFW-01)
  async liveFmp4() {
    const MS = window.ManagedMediaSource || window.MediaSource;
    if (!MS) { this.setMsg("이 브라우저는 실시간 영상(MSE)을 지원하지 않습니다"); return; }
    const gen = this.gen;
    const ctl = new AbortController(); this.abort = ctl;
    // 첫 화면까지 단계별 시간(초). 콘솔과 window.homecamLiveTiming 에 남긴다(현장 확인용)
    const t0 = performance.now(), T = { page: +(t0 / 1000).toFixed(2), q: this.liveQ };
    const mark = (k) => { if (T[k] == null) T[k] = +((performance.now() - t0) / 1000).toFixed(2); };
    this.timing = { gen, mark, T };
    let r;
    try {
      r = await api(`/api/live?q=${this.liveQ}${nat.query()}`, { signal: ctl.signal });
    } catch (e) {
      if (gen === this.gen && e.message !== "login") this.scheduleRetry("실시간 영상에 연결할 수 없습니다");
      return;
    }
    if (gen !== this.gen) { ctl.abort(); return; }
    mark("response");
    diag.add("response", { status: r.status });
    if (r.status !== 200) {
      const j = await r.json().catch(() => ({}));
      return this.scheduleRetry(j.error || "실시간 영상에 연결할 수 없습니다");
    }
    const mime = r.headers.get("X-Homecam-Mime") || "";
    nat.set(r.headers.get("X-Homecam-Rot"), gen, r.headers.get("X-Homecam-Size"));
    if (nat.asked) diag.add("realfull-live", { asked: nat.asked, got: r.headers.get("X-Homecam-Rot") });
    const supported = MS.isTypeSupported(mime);
    diag.info.mime = mime; diag.info.mse = MS === window.MediaSource ? "MediaSource" : "ManagedMediaSource";
    diag.info.supported = supported;
    if (!supported) { ctl.abort(); this.setMsg(`이 브라우저가 재생할 수 없는 형식입니다 (${mime})`); return; }
    if (navigator.mediaCapabilities && !diag.info.caps) {   // 진단: 이 기기가 이 코덱을 하드웨어로 부드럽게 푸는지
      const cs = (/codecs="([^"]+)"/.exec(mime) || [, ""])[1].split(",");
      const vc = cs.find((c) => c.startsWith("avc")), ac = cs.find((c) => c.startsWith("mp4a"));
      diag.info.caps = "pending";
      navigator.mediaCapabilities.decodingInfo({
        type: "media-source",
        video: { contentType: `video/mp4; codecs="${vc}"`, width: 720, height: 480, bitrate: 1000000, framerate: 30 },
        ...(ac ? { audio: { contentType: `audio/mp4; codecs="${ac}"`, channels: "1", bitrate: 64000, samplerate: 48000 } } : {}),
      }).then((x) => { diag.info.caps = { ok: x.supported, smooth: x.smooth, power: x.powerEfficient }; })
        .catch((e) => { diag.info.caps = { err: e.name }; });
    }
    const ms = new MS();
    this.ms = ms;
    video.disableRemotePlayback = true;
    video.preload = "auto";   // Android Chrome 기본값(metadata)일 때 미디어 파이프라인을 늦게 여는 일을 막는다
    video.srcObject = null;
    this.objUrl = URL.createObjectURL(ms);
    video.src = this.objUrl;
    await new Promise((res) => ms.addEventListener("sourceopen", res, { once: true }));
    diag.add("sourceopen", { gen: gen === this.gen });
    if (gen !== this.gen) return;
    const sb = ms.addSourceBuffer(mime);
    sb.mode = "segments";
    this.sb = sb;
    // 받은 구간은 SourceBuffer 에서 읽는다. video.buffered 는 Android Chrome 에서 메타데이터 전(readyState 0)에는
    // 비어 있을 수 있고, 그러면 재생 위치(0초)를 공기계 타임스탬프(앱 켠 뒤 시간, 수백~수천 초) 구간으로 옮기지 못한다
    const ranges = () => { try { return sb.buffered; } catch (_) { return video.buffered; } };
    let updates = 0;
    sb.addEventListener("error", () => diag.add("sb-error"));
    sb.addEventListener("abort", () => diag.add("sb-abort"));
    ms.addEventListener("sourceended", () => diag.add("ms-ended"));
    ms.addEventListener("sourceclose", () => diag.add("ms-close"));
    const pending = [];
    const gaps = [];   // 최근 10초 동안 데이터가 온 간격(초)
    let lastAt = 0;
    let started = false;
    let offsetSet = false;
    const pump = () => {
      if (gen !== this.gen || sb.updating || ms.readyState !== "open") return;
      const b = ranges();
      const target = liveTarget(gaps);
      // 재생 위치를 받은 끝보다 target 뒤에 둔다(VIEW-03: 1~2초).
      // 조금 밀리면 빨리 재생해 따라잡고, 많이 밀렸을 때만 건너뛴다
      if (b.length) {
        const end = b.end(b.length - 1), ahead = end - video.currentTime;
        if (ahead > LIVE_JUMP_S || video.currentTime < b.start(0)) {
          video.currentTime = Math.max(b.start(0), end - target);
          video.playbackRate = 1;
        } else if (ahead > target + LIVE_FAST_OVER_S) video.playbackRate = 1.1;
        else if (ahead < target + 0.15) video.playbackRate = 1;
        // 받은 구간 사이에 빈틈이 있으면(공기계 타임스탬프가 튐) 그 앞에서 멈추지 않게 다음 구간으로 넘어간다
        for (let i = 0; i < b.length - 1; i++) {
          if (video.currentTime >= b.end(i) - 0.1 && video.currentTime < b.start(i + 1)) {
            video.currentTime = b.start(i + 1);
            break;
          }
        }
        if (video.currentTime - b.start(0) > 30) { sb.remove(b.start(0), video.currentTime - 10); return; }
      }
      if (!pending.length) return;
      if (offsetSet === false) {
        // 첫 append 전: 트랙별 첫 조각 시각을 알 때까지 모았다가 그만큼 당겨 0초 근처에 놓는다(fmp4StartTime 설명)
        const head = pending.length === 1 ? pending[0] : concat(pending);
        pending.splice(0, pending.length, head);
        const t = fmp4StartTime(head);
        if (t === undefined && head.byteLength < 4 * 1024 * 1024) return;   // 더 받는다
        offsetSet = true;
        if (typeof t === "number" && t > 0) {
          try { sb.timestampOffset = -t; } catch (e) { diag.add("offset-fail", { name: e.name }); }
        }
        diag.info.tsStart = typeof t === "number" ? +t.toFixed(3) : String(t);
      }
      const chunk = pending.length === 1 ? pending.shift() : concat(pending.splice(0));
      if (diag.info.firstAppend == null) {   // 진단: 첫 append 크기와 앞 박스(ftyp 로 시작해야 함)
        const h = new DataView(chunk.buffer, chunk.byteOffset, Math.min(chunk.byteLength, 8));
        diag.info.firstAppend = { bytes: chunk.byteLength,
          box: chunk.byteLength >= 8 ? String.fromCharCode(...chunk.subarray(4, 8)) : "", size: chunk.byteLength >= 4 ? h.getUint32(0) : 0 };
      }
      try { sb.appendBuffer(chunk); } catch (e) {
        diag.add("append-fail", { name: e.name, msg: String(e.message).slice(0, 120) });
        this.scheduleRetry("실시간 영상 재생 오류. 다시 연결 중…");
      }
    };
    sb.addEventListener("updateend", () => {
      updates++;
      diag.info.updates = updates;
      if (updates === 1 || updates === 2 || updates === 10) diag.add("updateend", { n: updates });
      // 첫 데이터를 넣자마자 재생을 요청한다(음소거 자동 재생). 재생 시작 조건을 받은 구간에만 걸면
      // 재생 요청이 있어야 메타데이터를 읽는 브라우저(일부 Android Chrome)에서 서로 기다리며 멈춘다
      if (updates === 1) video.play().catch((e) => diag.add("play-fail", { name: e.name, early: true }));
      const b = ranges();
      // 처음에는 받은 끝보다 버퍼 목표만큼 뒤에서 시작한다(처음 받는 것은 키프레임부터라 끝보다 앞선다)
      const target = liveTarget(gaps);
      if (b.length && this.timing.T.frame == null) { mark("frame"); diag.add("frame"); }
      // 받은 구간이 생기면 바로 시작 위치로 옮기고 재생한다(첫 프레임이나 버퍼 쌓임을 기다리지 않는다.
      // 버퍼는 재생하면서 목표까지 자란다: 받은 끝 − 목표 가 구간 시작보다 앞이면 구간 시작에서 시작)
      if (!started && b.length) {
        started = true;
        video.currentTime = Math.max(b.start(0), b.end(b.length - 1) - target);
        diag.add("start");
        video.play().catch((e) => diag.add("play-fail", { name: e.name }));
      }
      pump();
    });
    try {
      const reader = r.body.getReader();
      for (;;) {
        const { value, done } = await reader.read();
        if (done || gen !== this.gen) break;
        pending.push(value);
        if (this.timing.T.data == null) diag.add("data", { bytes: value.byteLength });
        mark("data");
        diag.info.bytes = (diag.info.bytes || 0) + value.byteLength;
        const now = performance.now() / 1000;
        if (lastAt) gaps.push({ t: now, d: now - lastAt });
        lastAt = now;
        while (gaps.length && now - gaps[0].t > 10) gaps.shift();
        // 재생이 따라오지 못하면 조각을 버리지 말고 처음부터 다시 붙는다(버리면 MP4가 깨진다)
        if (pending.length > 200) { this.scheduleRetry("실시간 영상이 밀려 다시 연결 중…"); break; }
        pump();
      }
    } catch (e) { diag.add("read-end", { name: e && e.name }); }
    if (gen === this.gen) this.scheduleRetry("실시간 영상이 끊겼습니다. 다시 연결 중…");
  },

  scheduleRetry(msg) {
    if (this.mode !== "live") return;
    diag.add("retry", { msg });
    this.setMsg(msg);
    this.gen++;
    if (this.abort) { this.abort.abort(); this.abort = null; }
    clearTimeout(this.retry);
    this.retry = setTimeout(() => { if (this.mode === "live") this.live(); }, 3000);
  },

  // 파일을 새로 열 때와 같은 파일 안에서 옮길 때 모두, 옮기기가 끝날 때까지 타임라인이 영상 위치를 따라가지 않게 한다
  // (timeline.hold). 안 그러면 옛 위치·0초의 timeupdate가 타임라인을 되돌려 엉뚱한 곳을 재생한다
  playFile(url, startSec) {
    this.stopLive();   // 재생 속도도 1배로 돌린다
    timeline.hold = true;
    video.srcObject = null;
    if (this.onMeta) video.removeEventListener("loadedmetadata", this.onMeta);
    video.src = url;
    this.setMsg("불러오는 중…");
    const onMeta = () => {
      video.removeEventListener("loadedmetadata", onMeta);
      if (this.onMeta !== onMeta) return;
      this.onMeta = null;
      this.seekTo(startSec);
      video.play().catch(() => {});
    };
    this.onMeta = onMeta;
    video.addEventListener("loadedmetadata", onMeta);
  },

  seekTo(sec) {
    if (this.seekDone) { video.removeEventListener("seeked", this.seekDone); this.seekDone = null; }
    const to = isFinite(video.duration) ? Math.max(0, Math.min(sec, video.duration - 0.5)) : Math.max(0, sec);
    if (Math.abs(video.currentTime - to) < 0.05) { timeline.hold = false; return; }
    timeline.hold = true;
    const done = () => {
      video.removeEventListener("seeked", done);
      if (this.seekDone === done) { this.seekDone = null; timeline.hold = false; }
    };
    this.seekDone = done;
    video.addEventListener("seeked", done);
    video.currentTime = to;
  },

  segment(seg, atMs) {
    const sec = Math.max(0, (atMs - seg.start_ms) / 1000);
    const same = this.mode === "lq" && this.seg && this.seg.id === seg.id && !this.onMeta && video.readyState >= 1;
    this.mode = "lq"; this.seg = seg; this.ev = null;
    livePause.render();   // 녹화 재생: 정지 버튼·안내를 걷는다(정지 상태는 실시간으로 돌아오면 그대로)
    if (same) {   // 같은 파일 안: 다시 받지 않고 그 자리로 옮긴다
      this.seekTo(sec);
      video.play().catch(() => {});
      return;
    }
    this.setLabel(`녹화 · 저화질 · ${fmtDay(seg.start_ms)}`);
    this.playFile(camSel.url(`/api/media/${encodeURIComponent(seg.id)}`), sec);
  },

  event(ev) {
    clearTimeout(timeline.settleTimer);   // 타임라인에서 고른 자리를 기다리던 재생은 버린다
    if (!ev.hq_id) { this.setMsg("이 이벤트에는 고화질 녹화가 없습니다"); return; }
    this.mode = "hq"; this.ev = ev; this.seg = null;
    livePause.render();   // 녹화 재생: 정지 버튼·안내를 걷는다(정지 상태는 실시간으로 돌아오면 그대로)
    this.setLabel(`이벤트 · 고화질 · ${fmtDay(ev.start_ms)} ${fmtTime(ev.start_ms, false)}`);
    timeline.jump(ev.start_ms);
    this.playFile(camSel.url(`/api/media/${encodeURIComponent(ev.hq_id)}`), 0);
  },
};

// 공기계 fMP4 앞부분(init + 첫 조각들)에서 트랙별 첫 조각 시작 시각(초) 중 가장 이른 값을 찾는다.
// 공기계 타임스탬프는 앱을 켠 뒤 시간(수백~수천 초)이라, 그대로 넣으면 재생 위치 0초가 받은 구간 밖이다.
// 일부 Android Chrome 은 그 상태에서 첫 프레임을 내지 않아 시작 위치를 옮길 계기가 없다.
// 그래서 SourceBuffer.timestampOffset 으로 첫 조각을 0초 근처에 놓는다(영상·소리 같은 값만큼 옮기므로 싱크는 그대로).
// 반환: 초(찾음), undefined(데이터가 더 필요), null(찾을 수 없음)
function fmp4StartTime(u8) {
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  const type = (o) => String.fromCharCode(u8[o + 4], u8[o + 5], u8[o + 6], u8[o + 7]);
  const kids = (s, e, cb) => {   // 박스 [s,e) 안의 자식 박스
    for (let o = s; o + 8 <= e;) {
      const size = dv.getUint32(o);
      if (size < 8 || o + size > e) return;
      cb(type(o), o + 8, o + size);
      o += size;
    }
  };
  const scale = {}, first = {};
  let moov = false, moofs = 0;
  for (let o = 0; o + 8 <= u8.byteLength;) {
    const size = dv.getUint32(o), t = type(o);
    if (size < 8) return null;
    if (o + size > u8.byteLength) break;   // 아직 다 오지 않은 박스
    if (t === "moov") {
      moov = true;
      kids(o + 8, o + size, (tt, s, e) => {
        if (tt !== "trak") return;
        let id = null, ts = null;
        kids(s, e, (t2, s2, e2) => {
          if (t2 === "tkhd") id = dv.getUint32(s2 + (u8[s2] === 1 ? 20 : 12));
          if (t2 === "mdia") kids(s2, e2, (t3, s3) => { if (t3 === "mdhd") ts = dv.getUint32(s3 + (u8[s3] === 1 ? 20 : 12)); });
        });
        if (id != null && ts) scale[id] = ts;
      });
    } else if (t === "moof" && moov) {
      moofs++;
      kids(o + 8, o + size, (tt, s, e) => {
        if (tt !== "traf") return;
        let id = null, base = null;
        kids(s, e, (t2, s2) => {
          if (t2 === "tfhd") id = dv.getUint32(s2 + 4);
          if (t2 === "tfdt") base = u8[s2] === 1 ? Number(dv.getBigUint64(s2 + 4)) : dv.getUint32(s2 + 4);
        });
        if (id != null && base != null && scale[id] && first[id] == null) first[id] = base / scale[id];
      });
    }
    o += size;
  }
  const ids = Object.keys(scale), got = Object.values(first);
  if (moov && ids.length && got.length === ids.length) return Math.min(...got);   // 모든 트랙의 첫 조각을 봄
  if (moofs >= 8) return got.length ? Math.min(...got) : null;                     // 한 트랙만 오는 스트림
  return undefined;
}

function concat(parts) {
  const n = parts.reduce((a, p) => a + p.byteLength, 0), out = new Uint8Array(n);
  let o = 0; for (const p of parts) { out.set(p, o); o += p.byteLength; }
  return out;
}
video.addEventListener("playing", () => {
  player.setMsg("");
  const tm = player.timing;
  if (player.mode !== "live" || !tm || tm.gen !== player.gen || tm.T.playing != null) return;
  tm.mark("playing");
  diag.played();
  const T = tm.T;
  window.homecamLiveTiming = T;
  console.info(`실시간 첫 화면: 페이지 열고 ${(T.page + T.playing).toFixed(2)}초, 연결 요청부터 ${T.playing}초 ` +
    `(응답 ${T.response}, 첫 데이터 ${T.data}, 첫 프레임 ${T.frame}, 재생 ${T.playing})`);
});
video.addEventListener("error", () => {
  timeline.hold = false;
  if (player.mode !== "live") player.setMsg("녹화를 재생할 수 없습니다");
  else if (player.objUrl) player.scheduleRetry("실시간 영상 재생 오류. 다시 연결 중…");
});
video.addEventListener("timeupdate", () => {
  const base = player.mode === "lq" && player.seg ? player.seg.start_ms : player.mode === "hq" && player.ev ? player.ev.start_ms : null;
  if (base === null) return;
  timeline.follow(base + video.currentTime * 1000);
  recMute.at = base + video.currentTime * 1000; recMute.update();
});
video.addEventListener("ended", () => {
  if (player.mode !== "lq" || !player.seg) return;
  const next = timeline.segmentAfter(player.seg);
  if (next) player.segment(next, next.start_ms); else player.setMsg("녹화 끝");
});
$("unmute").addEventListener("click", () => {
  if (recMute.off) return;   // 공기계가 무음으로 보내는 중에는 바꾸지 않는다(고른 음소거 상태는 그대로 둠)
  video.muted = !video.muted;
  recMute.update();
  video.play().catch(() => {});
});
$("go-live").addEventListener("click", () => { clearTimeout(timeline.settleTimer); timeline.hold = false; player.live(); });
$("btn-pause").addEventListener("click", (e) => { e.stopPropagation(); livePause.set(!livePause.on); });
$("btn-pause").addEventListener("dblclick", (e) => e.stopPropagation());   // 영상 두 번 누르기(전체 보기)로 가지 않게
$("paused-resume").addEventListener("click", (e) => { e.stopPropagation(); livePause.set(false); });
$("paused-resume").addEventListener("dblclick", (e) => e.stopPropagation());
$("grid-pause").addEventListener("click", () => livePause.set(!livePause.on));
$("quality").addEventListener("click", () => {
  player.liveQ = player.liveQ === "lq" ? "hq" : "lq";
  try { localStorage.setItem("homecam.q", player.liveQ); } catch (_) { /* 기억 못 해도 동작 */ }
  player.live();
});

// ---------------- 타임라인 ----------------
const ZOOMS = [1000, 3000, 10000, 30000, 90000];   // 1px 당 ms
const CHUNK = 6 * HOUR;

const timeline = {
  canvas: $("timeline"),
  center: Date.now(), zoom: 2, live: true,
  segs: new Map(), evs: new Map(), audioOff: new Map(), chunks: new Map(),   // 청크: 0=불러오는 중, 1=완료, 시각=마지막으로 읽은(또는 실패한) 때
  fails: new Map(),   // 청크별 연속 실패 수. 실패할수록 다시 묻는 간격을 늘린다(15초 → 최대 5분)
  drag: null, settleTimer: null,
  hold: false,   // 사용자가 옮긴 자리로 재생을 옮기는 중. 이 동안 영상 위치를 따라가지 않는다

  msPerPx() { return ZOOMS[this.zoom]; },
  // 공기계를 바꾸면 받아 둔 녹화 목록을 비우고 실시간으로 돌아간다
  reset() {
    this.segs.clear(); this.evs.clear(); this.audioOff.clear(); this.chunks.clear(); this.fails.clear();
    clearTimeout(this.settleTimer); this.hold = false; this.drag = null;
    this.followNow(); this.ensure();
  },
  followNow() { this.live = true; this.center = Date.now(); this.draw(); },
  follow(t) { if (this.drag || this.hold) return; this.live = false; this.center = t; this.draw(); },
  jump(t) { this.live = false; this.center = t; this.ensure(); this.draw(); },

  range() {
    const w = this.canvas.clientWidth * this.msPerPx();
    return [this.center - w / 2, this.center + w / 2];
  },

  ensure() {
    if (!role.admin) return;   // 손님은 녹화 목록을 읽지 않는다(RPi도 403)
    const [a, b] = this.range();
    const now = Date.now();
    for (let c = Math.floor((a - CHUNK / 2) / CHUNK) * CHUNK; c < b + CHUNK / 2; c += CHUNK) {
      if (c > now) break;
      const st = this.chunks.get(c);
      const stale = c + CHUNK > now - MIN;   // 아직 끝나지 않은 청크는 1분마다 다시 읽는다
      if (st === 0) continue;
      if (st === 1 && !stale) continue;
      const n = this.fails.get(c) || 0;
      const wait = n ? Math.min(15000 * 2 ** (n - 1), 5 * MIN) : (stale ? MIN : 15000);
      if (typeof st === "number" && st > 1 && now - st < wait) continue;
      this.load(c);
    }
  },

  async load(c) {
    this.chunks.set(c, 0);
    try {
      const j = await apiJson(`/api/timeline?from=${c}&to=${c + CHUNK}`);
      for (const s of j.segments) if (s.id) this.segs.set(s.id, s);
      for (const e of j.events) if (e.id) this.evs.set(e.id, e);
      this.addAudioOff(j.audio_off);
      this.chunks.set(c, c + CHUNK > Date.now() - MIN ? Date.now() : 1);
      this.fails.delete(c);
      this.draw(); renderEventList();
    } catch (e) {
      this.chunks.set(c, Date.now());
      this.fails.set(c, (this.fails.get(c) || 0) + 1);
    }
  },

  visibleEvents() {
    const [a, b] = this.range();
    return [...this.evs.values()].filter((e) => e.end_ms >= a && e.start_ms <= b).sort((x, y) => y.start_ms - x.start_ms);
  },
  // 소리 녹음 꺼짐 구간(CAP-09). end_ms null = 지금도 꺼짐
  addAudioOff(list) {
    for (const r of list || []) if (typeof r.start_ms === "number") this.audioOff.set(r.start_ms, r.end_ms ?? null);
  },
  audioOffAt(t) {
    for (const [s, e] of this.audioOff) if (s <= t && (e === null || t < e)) return true;
    return false;
  },
  segmentAt(t) {
    for (const s of this.segs.values()) if (s.start_ms <= t && t < s.end_ms) return s;
    return null;
  },
  segmentAfter(seg) {
    let best = null;
    for (const s of this.segs.values())
      if (s.start_ms >= seg.end_ms - 1500 && s.id !== seg.id && (!best || s.start_ms < best.start_ms)) best = s;
    return best;
  },
  // 녹화가 없는 틈에 놓았을 때: 바로 뒤 구간의 처음을 먼저 고른다(앞 구간을 고르면 그 끝 0.5초만 틀고 끝남)
  nearestSegment(t) {
    let next = null;
    for (const s of this.segs.values())
      if (s.start_ms > t && s.start_ms - t < 5 * MIN && (!next || s.start_ms < next.start_ms)) next = s;
    if (next) return next;
    let best = null, bd = Infinity;
    for (const s of this.segs.values()) {
      const d = t < s.start_ms ? s.start_ms - t : (t >= s.end_ms ? t - s.end_ms : 0);
      if (d < bd) { bd = d; best = s; }
    }
    return bd < 5 * MIN ? best : null;
  },
  eventAtX(x) {
    const [a] = this.range(), mpp = this.msPerPx();
    let best = null, bd = 18;
    for (const e of this.evs.values()) {
      const ex = (e.start_ms - a) / mpp, ex2 = (e.end_ms - a) / mpp;
      const d = x < ex ? ex - x : (x > ex2 ? x - ex2 : 0);
      if (d < bd) { bd = d; best = e; }
    }
    return best;
  },

  // t 앞뒤 5분의 타임라인 청크를 다 받았는지(실패한 청크는 받은 것으로 침. 기다려도 오지 않으므로)
  loadedAround(t) {
    for (const x of [t - 5 * MIN, t, t + 5 * MIN]) {
      const c = Math.floor(x / CHUNK) * CHUNK;
      if (c > Date.now()) continue;
      const st = this.chunks.get(c);
      if (st === undefined || st === 0) return false;
    }
    return true;
  },

  playAtCenter(tries = 0) {
    if (this.center >= Date.now() - 5000) { this.hold = false; return player.live(); }
    if (!this.segmentAt(this.center) && !this.loadedAround(this.center) && tries < 40) {
      // 그 시각의 타임라인을 아직 받는 중: 받은 뒤 재생한다(안 그러면 "녹화 없음"이나 옆 구간으로 감)
      player.setMsg("불러오는 중…");
      this.ensure();
      this.settleTimer = setTimeout(() => this.playAtCenter(tries + 1), 250);
      return;
    }
    const s = this.segmentAt(this.center) || this.nearestSegment(this.center);
    if (s) return player.segment(s, Math.max(this.center, s.start_ms));
    if (player.mode !== "live") {   // 옛 자리를 계속 틀면(멈출 때의 timeupdate 포함) 타임라인이 그리로 돌아간다
      player.seg = player.ev = null;
      video.pause();
    }
    this.hold = false;
    player.setMsg("이 시각에는 녹화가 없습니다");
  },

  draw() {
    const cv = this.canvas, dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const g = cv.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    if (this.live) this.center = Date.now();
    const [a, b] = this.range(), mpp = this.msPerPx(), X = (t) => (t - a) / mpp;
    const ink = cssVar("--muted"), line = cssVar("--line"), acc = cssVar("--accent");
    const evc = cssVar("--event"), sdc = cssVar("--sound");
    const barY = 46, barH = 18;

    // 미래 구간
    const nowX = X(Date.now());
    if (nowX < w) { g.fillStyle = line; g.globalAlpha = .35; g.fillRect(Math.max(0, nowX), 0, w, h); g.globalAlpha = 1; }

    // 눈금
    const steps = [MIN, 5 * MIN, 15 * MIN, 30 * MIN, HOUR, 3 * HOUR, 6 * HOUR];
    const step = steps.find((s) => s / mpp >= 70) || 12 * HOUR;
    const tz = new Date().getTimezoneOffset() * MIN;
    g.font = "11px system-ui, sans-serif"; g.textBaseline = "top"; g.fillStyle = ink; g.strokeStyle = line;
    for (let t = Math.ceil((a - tz) / step) * step + tz; t <= b; t += step) {
      const x = Math.round(X(t)) + .5;
      g.beginPath(); g.moveTo(x, barY + barH + 4); g.lineTo(x, h - 16); g.stroke();
      const d = new Date(t);
      g.fillText(d.getHours() === 0 && d.getMinutes() === 0 ? fmtDay(t) : fmtTime(t, false), x + 3, h - 15);
    }

    // 저화질 구간
    g.fillStyle = acc;
    for (const s of this.segs.values()) {
      if (s.end_ms < a || s.start_ms > b) continue;
      const x1 = Math.max(0, X(s.start_ms)), x2 = Math.min(w, X(s.end_ms));
      g.fillRect(x1, barY, Math.max(1, x2 - x1 - (mpp < 5000 ? 1 : 0)), barH);
    }
    // 소리 녹음 꺼짐(무음 녹화) 구간: 저화질 띠 바로 아래 회색 줄
    g.fillStyle = ink;
    for (const [s, e0] of this.audioOff) {
      const e = e0 ?? Date.now();
      if (e < a || s > b) continue;
      const x1 = Math.max(0, X(s)), x2 = Math.min(w, X(e));
      g.fillRect(x1, barY + barH + 1, Math.max(2, x2 - x1), 4);
    }
    // 불러오는 중 표시
    for (const [c, st] of this.chunks) if (st === 0 && c + CHUNK > a && c < b) {
      g.fillStyle = ink; g.fillText("불러오는 중…", 8, 4);
      break;
    }

    // 이벤트: 구간 띠 + 꺾쇠(⌄) 표시
    for (const e of this.evs.values()) {
      if (e.end_ms < a || e.start_ms > b) continue;
      const col = (e.kinds || []).includes("motion") ? evc : sdc;
      const x1 = X(e.start_ms), x2 = Math.max(x1 + 2, X(e.end_ms));
      g.fillStyle = col; g.globalAlpha = .28; g.fillRect(x1, barY - 2, x2 - x1, barH + 4); g.globalAlpha = 1;
      g.strokeStyle = col; g.lineWidth = 2.5; g.lineJoin = "round"; g.lineCap = "round";
      const cx = x1, cy = barY - 12;
      g.lineWidth = 3;
      g.beginPath(); g.moveTo(cx - 8, cy - 8); g.lineTo(cx, cy); g.lineTo(cx + 8, cy - 8); g.stroke();
      g.beginPath(); g.moveTo(cx - 8, cy - 17); g.lineTo(cx, cy - 9); g.lineTo(cx + 8, cy - 17); g.stroke();
      g.lineWidth = 1;
    }

    // 가운데 재생 위치
    g.strokeStyle = cssVar("--ink"); g.lineWidth = 2;
    g.beginPath(); g.moveTo(w / 2, 6); g.lineTo(w / 2, h - 18); g.stroke(); g.lineWidth = 1;

    $("when").textContent = this.live ? `실시간 · ${fmtTime(Date.now())}` : `${fmtDay(this.center)} ${fmtTime(this.center)}`;
  },
};

(function bindTimeline() {
  const cv = timeline.canvas;
  cv.addEventListener("pointerdown", (e) => {
    cv.setPointerCapture(e.pointerId);
    timeline.drag = { x0: e.clientX, x: e.clientX, c0: timeline.center, moved: false };
    clearTimeout(timeline.settleTimer);
    timeline.hold = true;
  });
  cv.addEventListener("pointermove", (e) => {
    const d = timeline.drag; if (!d) return;
    d.x = e.clientX;
    if (Math.abs(d.x - d.x0) > 6) d.moved = true;
    if (d.moved) {
      timeline.live = false;
      timeline.center = Math.min(Date.now(), d.c0 - (d.x - d.x0) * timeline.msPerPx());
      timeline.ensure(); timeline.draw();
    }
  });
  const end = (e) => {
    const d = timeline.drag; if (!d) return;
    timeline.drag = null;
    if (!d.moved) {   // 누르기: 꺾쇠면 고화질, 아니면 그 시각의 저화질
      const rect = cv.getBoundingClientRect(), x = e.clientX - rect.left;
      const ev = timeline.eventAtX(x);
      if (ev && e.clientY - rect.top < 70) return player.event(ev);
      timeline.live = false;
      timeline.center = Math.min(Date.now(), timeline.range()[0] + x * timeline.msPerPx());
      timeline.draw();
    }
    timeline.settleTimer = setTimeout(() => timeline.playAtCenter(), 250);
  };
  cv.addEventListener("pointerup", end);
  cv.addEventListener("pointercancel", () => {   // 브라우저가 몸짓을 가져가도 옮긴 자리는 재생한다
    const d = timeline.drag; timeline.drag = null;
    if (d && d.moved) timeline.settleTimer = setTimeout(() => timeline.playAtCenter(), 250);
    else timeline.hold = false;
  });
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    timeline.live = false; timeline.hold = true;
    timeline.center = Math.min(Date.now(), timeline.center + (e.deltaX || e.deltaY) * timeline.msPerPx());
    timeline.ensure(); timeline.draw();
    clearTimeout(timeline.settleTimer);
    timeline.settleTimer = setTimeout(() => timeline.playAtCenter(), 400);
  }, { passive: false });
  $("zoom-in").addEventListener("click", () => { timeline.zoom = Math.max(0, timeline.zoom - 1); timeline.ensure(); timeline.draw(); renderEventList(); });
  $("zoom-out").addEventListener("click", () => { timeline.zoom = Math.min(ZOOMS.length - 1, timeline.zoom + 1); timeline.ensure(); timeline.draw(); renderEventList(); });
  window.addEventListener("resize", () => timeline.draw());
  setInterval(() => { if (timeline.live) timeline.draw(); timeline.ensure(); }, 1000);
})();

let lastListKey = "";
function renderEventList() {
  const evs = timeline.visibleEvents().slice(0, 30);
  const key = evs.map((e) => e.id).join(",");
  if (key === lastListKey) return;
  lastListKey = key;
  const ul = $("event-list");
  ul.replaceChildren();
  if (!evs.length) { const li = document.createElement("li"); li.className = "empty"; li.textContent = "보이는 구간에 이벤트가 없습니다"; ul.append(li); return; }
  for (const e of evs) {
    const li = document.createElement("li"), b = document.createElement("button");
    b.type = "button";
    const t = document.createElement("span");
    t.textContent = `${fmtDay(e.start_ms)} ${fmtTime(e.start_ms)} · ${Math.max(1, Math.round((e.end_ms - e.start_ms) / 1000))}초`;
    const k = document.createElement("span"); k.className = "kinds";
    k.textContent = (e.kinds || []).map((x) => ({ motion: "움직임", sound: "소리" }[x] || x)).join(" + ");
    b.append(t, k);
    b.addEventListener("click", () => player.event(e));
    li.append(b); ul.append(li);
  }
}
setInterval(renderEventList, 2000);

// ---------------- 상단 상태 표시 ----------------
function setDot(id, cls) { $(id).className = "dot" + (cls ? " " + cls : ""); }
let lastState = null;
// RPi 웹 파일이 바뀌면(배포) 화면을 다시 읽는다. 배포 전에 열어 둔 화면이 옛 app.js 로 계속 도는 것을 막는다.
// 영상통화 중이거나 저장하지 않은 설정이 있으면 미룬다
const webBuild = {
  first: null,
  check(b) {
    if (!b) return;
    if (this.first === null) { this.first = b; return; }
    if (b === this.first) return;
    if (call.pc || $("settings-form").querySelector(".field.changed")) return;
    diag.add("reload", { from: this.first, to: b });
    location.reload();
  },
};
// 공기계 소리 무음 표시(CAP-09, 소리 녹음 꺼짐). 실시간은 공기계 상태 record_audio, 녹화 재생은 RPi가 기록한 꺼짐 구간으로 판단.
// 오른쪽 아래 소리 켜기/끄기 버튼(브라우저 음소거)을 "소리 무음"으로 바꾸고 누르지 못하게 한다(소리가 나오는 것으로 착각하지 않게).
// 무음이 풀리면 사용자가 고른 음소거 상태(video.muted)대로 돌아간다. 버튼은 플레이어 안이라 크게 보기에서도 보인다
const recMute = {
  at: null,    // 녹화 재생 위치(ms). 실시간이면 null
  off: false,  // 지금 무음 표시 중인지
  update() {
    let off = false, seg = false;
    if (player.mode === "live") off = lastState?.camera?.record_audio === false;
    else if (this.at !== null) { off = timeline.audioOffAt(this.at); seg = true; }
    this.off = off;
    const b = $("unmute");
    b.disabled = off;
    b.classList.toggle("rec-off", off);
    $("unmute-icon").toggleAttribute("hidden", !off);   // svg 에는 .hidden 속성이 없다
    $("unmute-text").textContent = off ? (seg ? "소리 무음 구간" : "소리 무음") : video.muted ? "소리 켜기" : "소리 끄기";
    b.title = !off ? "" : seg ? "이 구간은 공기계 설정(소리 무음)으로 소리 없이 녹화됐습니다"
      : "공기계 설정 소리 무음: 소리 없이 보내는 중입니다. 설정 탭에서 무음을 끄면 다시 켤 수 있습니다";
  },
};
// 1초마다(화면 회전·감지 표시 반응, 평균 0.5초). 앞 요청이 아직 안 끝났거나 화면이 숨겨져 있으면 건너뛴다(RPi 부하)
let pollBusy = false;
// ---------------- 감지 배지(영상 위, 격자 칸) ----------------
// 보고 있는 공기계가 감지 중일 때만 "움직임"·"소리"를 글자와 색으로 보인다(cams[].motion·sound, 손님 상태에도 있음).
// 실시간일 때만 보이고, 녹화 재생·상태를 못 읽음·공기계를 바꿈이면 숨긴다. 옛 RPi 의 손님 상태에는 값이 없어 숨김.
// 화면 읽기 프로그램(aria-live)이 매초 읽지 않게, 보일 배지가 바뀔 때만 고친다
const detBadge = {
  det: null,   // {sel, motion, sound}: sel = 읽을 때 고른 공기계(camSel.id)
  set(s, sel) {
    const c = Array.isArray(s.cams) ? s.cams.find((x) => x.id === s.cam) : null;
    this.det = c && (typeof c.motion === "boolean" || typeof c.sound === "boolean")
      ? { sel, motion: c.motion === true, sound: c.sound === true } : null;
    this.render();
  },
  clear() { this.det = null; this.render(); },
  render() {
    const d = this.det, on = !!d && d.sel === camSel.id && player.mode === "live";
    const m = on && d.motion, so = on && d.sound;
    const key = `${m}${so}`;
    if (key === this.key) return;
    this.key = key;
    $("det-motion").hidden = !m; $("det-sound").hidden = !so;
    $("det-badges").hidden = !(m || so);
  },
};
// ---------------- 배터리(영상 위, 격자 칸) ----------------
// 공기계 배터리 잔량과 전원 연결(cams[].battery·plugged, 관리자 상태에만 있음. 끊겼거나 모르면 null → 숨김).
// 20% 이하이고 전원이 연결되지 않았으면(모름 포함) "낮음" 글자와 경고 표시로 눈에 띄게 한다(색만으로 구분하지 않음).
// 격자 보기 칸에는 낮을 때만 보인다
const BATTERY_LOW = 20;
function batteryInfo(c) {
  if (!c || !Number.isInteger(c.battery) || c.battery < 0 || c.battery > 100) return null;
  const low = c.battery <= BATTERY_LOW && c.plugged !== true;
  const plug = c.plugged === true ? "전원 연결" : c.plugged === false ? "전원 연결 안 됨" : "";
  return { low, text: `${low ? "배터리 낮음 " : "배터리 "}${c.battery}%${plug ? ` · ${plug}` : ""}` };
}
const batBadge = {
  key: "",
  set(s, sel) {
    const c = Array.isArray(s.cams) ? s.cams.find((x) => x.id === s.cam) : null;
    this.show(sel === camSel.id ? batteryInfo(c) : null);
  },
  clear() { this.show(null); },
  show(b) {
    const key = b ? `${b.low}|${b.text}` : "";
    if (key === this.key) return;
    this.key = key;
    const el = $("bat-badge");
    el.hidden = !b;
    el.classList.toggle("low", !!b && b.low);
    setText(el, b ? b.text : "");
  },
};
async function pollState() {
  if (pollBusy || document.hidden) return;
  pollBusy = true;
  try {
    const want = camSel.id;
    const s = await apiJson("/api/state");
    if (camSel.id !== want) return;   // 그사이 공기계를 바꿈. 옛 공기계 값은 버린다
    camSel.sync(s.cams);
    if (camSel.id !== want) return;
    grid.sync(camSel.list);
    lastState = s;
    detBadge.set(s, want);
    batBadge.set(s, want);
    breathView.set(s.breath, want);
    role.apply(s);
    recMute.update();
    webBuild.check(s.web_build);
    if (s.view) viewRot.apply(s.view);
    focusPick.sync(s.camera || {});
    nightLux.update(s.camera);
    setDot("dot-cam", s.camera_ok === true ? "ok" : s.camera_ok === false ? "bad" : "");
    setDot("dot-motion", s.motion === "active" ? "motion" : "ok");
    setDot("dot-sound", s.sound === "detected" ? "sound" : "ok");
    // 영상통화 허용(SmartThings에서 켬, RPi가 잰 남은 시간)
    $("pill-call").hidden = !s.call_enabled;
    $("call-left").textContent = s.call_enabled ? `${s.call_allow_remaining_s}초` : "";
    call.refreshButton();
    if ($("tab-status").classList.contains("on")) renderStatus(s, null);
  } catch (_) {
    setDot("dot-cam", "");
    detBadge.clear();   // 못 읽으면 옛 감지 값을 남기지 않는다
    batBadge.clear();   // 옛 잔량을 지금 값처럼 두지 않는다
    grid.clearDet();
  } finally {
    pollBusy = false;
  }
}
setInterval(pollState, 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollState(); });   // 돌아오면 바로 맞춘다

// ---------------- 영상통화 (WEB-03, IFV-01) ----------------
// 스마트폰 브라우저 ↔ 공기계 앱 WebRTC 직접 연결. RPi는 offer/answer 를 한 번 전달만 한다.
// - ICE 후보는 다 모은 뒤 SDP 하나로 보낸다(trickle 없음, STUN/TURN 없음: 집 안 host 후보만)
// - 마이크는 HTTPS 에서만 쓸 수 있다(TBD-06)
const call = {
  pc: null, local: null, offered: false, timer: null, startedAt: 0, lostTimer: null, ending: false,

  canStart() {
    // call_ok: 허용 창이 열려 있고 이 공기계의 통화 받기가 켜짐(옛 RPi 면 call_enabled 만)
    return !!(lastState && (lastState.call_ok ?? lastState.call_enabled)) && !this.pc;
  },

  refreshButton() {
    const btn = $("call-start"), hint = $("call-hint");
    if (this.pc) { btn.disabled = true; return; }
    if (hint.dataset.sticky && Date.now() < Number(hint.dataset.sticky)) { btn.disabled = !this.canStart(); return; }
    delete hint.dataset.sticky;
    if (!window.isSecureContext || !navigator.mediaDevices || !window.RTCPeerConnection) {
      btn.disabled = true;
      hint.textContent = "영상통화는 HTTPS 주소로 접속해야 합니다(마이크 사용 조건)";
      return;
    }
    btn.disabled = !this.canStart();
    const n = camSel.name();
    hint.textContent = lastState && lastState.call_enabled && lastState.call_ok === false
      ? `${n || "이 공기계"}는 통화 받기가 꺼져 있습니다(설정 탭)`
      : lastState && lastState.call_enabled
      ? `${n ? `${n}에 ` : ""}지금 걸 수 있습니다 (${lastState.call_allow_remaining_s}초 남음)`
      : "SmartThings에서 \"영상통화 허용\"을 켜면 1분 동안 걸 수 있습니다";
  },

  notice(text) {
    const hint = $("call-hint");
    hint.textContent = text;
    hint.dataset.sticky = String(Date.now() + 6000);
  },

  status(text) { $("call-status").textContent = text; },

  async getMedia() {
    const audio = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
    try {
      return await navigator.mediaDevices.getUserMedia({
        audio, video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 24 } },
      });
    } catch (e) {
      if (e.name === "NotAllowedError" || e.name === "SecurityError") throw e;
      return navigator.mediaDevices.getUserMedia({ audio });   // 카메라가 없거나 쓸 수 없으면 음성만 보낸다
    }
  },

  async start() {
    if (!this.canStart()) return;
    this.ending = false; this.offered = false;
    const pc = new RTCPeerConnection({ iceServers: [] });
    this.pc = pc;
    this.refreshButton();
    if (bigView.isFull()) bigView.exitFull();   // 전체 보기 위로는 통화 화면이 뜨지 못한다
    $("call").hidden = false;
    $("call-time").textContent = "";
    this.status("카메라·마이크 허락을 기다리는 중…");
    player.stopLive(); video.pause();
    try {
      this.local = await this.getMedia();
    } catch (e) {
      return this.end(e.name === "NotAllowedError" ? "마이크 사용을 허락해야 통화할 수 있습니다" : "마이크를 쓸 수 없습니다");
    }
    if (this.pc !== pc) return this.stopLocal();
    const hasVideo = this.local.getVideoTracks().length > 0;
    $("call-local").srcObject = hasVideo ? this.local : null;
    $("call-local").hidden = !hasVideo;
    $("call-cam").hidden = !hasVideo;
    $("call-mic").textContent = "마이크 끄기";
    $("call-cam").textContent = "카메라 끄기";
    for (const t of this.local.getTracks()) pc.addTrack(t, this.local);
    if (!hasVideo) pc.addTransceiver("video", { direction: "recvonly" });   // 공기계 영상은 받는다
    pc.addEventListener("track", (e) => {
      const rv = $("call-remote");
      rv.srcObject = e.streams[0] || new MediaStream([e.track]);
      rv.play().catch(() => {});
    });
    pc.addEventListener("connectionstatechange", () => this.onState());

    this.status("공기계에 거는 중…");
    try {
      await pc.setLocalDescription(await pc.createOffer());
      await waitIce(pc, 3000);
    } catch (_) {
      return this.end("통화를 준비하지 못했습니다");
    }
    if (this.pc !== pc) return;
    let r, j;
    try {
      r = await api("/api/call/offer", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sdp: pc.localDescription.sdp }),
      });
      j = await r.json().catch(() => ({}));
    } catch (e) {
      return this.end(e.message === "login" ? "" : "RPi에 연결할 수 없습니다");
    }
    if (this.pc !== pc) return;
    if (!r.ok) {
      const why = {
        403: "영상통화 허용이 꺼져 있습니다. SmartThings에서 켠 뒤 1분 안에 거세요",
        409: "다른 사람이 통화 중입니다",
        502: "공기계가 응답하지 않습니다",
      }[r.status] || `통화를 시작하지 못했습니다 (${j.code || r.status})`;
      return this.end(why);
    }
    this.offered = true;
    try {
      await pc.setRemoteDescription({ type: "answer", sdp: j.sdp });
    } catch (_) {
      return this.end("공기계의 응답을 읽지 못했습니다");
    }
    this.status("연결 중…");
  },

  onState() {
    const pc = this.pc;
    if (!pc) return;
    const st = pc.connectionState;
    if (st === "connected") {
      clearTimeout(this.lostTimer); this.lostTimer = null;
      if (!this.startedAt) {
        this.startedAt = Date.now();
        this.timer = setInterval(() => {
          const s = Math.floor((Date.now() - this.startedAt) / 1000);
          $("call-time").textContent = `${pad(Math.floor(s / 60))}:${pad(s % 60)}`;
        }, 1000);
      }
      this.status("통화 중");
    } else if (st === "disconnected") {
      this.status("연결이 불안정합니다…");
      clearTimeout(this.lostTimer);
      this.lostTimer = setTimeout(() => { if (this.pc === pc && pc.connectionState !== "connected") this.end("연결이 끊겼습니다"); }, 8000);
    } else if (st === "failed") {
      this.end(this.startedAt ? "연결이 끊겼습니다" : "공기계와 직접 연결하지 못했습니다(같은 Wi-Fi인지 확인하세요)");
    }
  },

  stopLocal() {
    if (this.local) { this.local.getTracks().forEach((t) => t.stop()); this.local = null; }
  },

  end(msg) {
    if (this.ending) return;
    this.ending = true;
    const pc = this.pc;
    this.pc = null;
    clearInterval(this.timer); clearTimeout(this.lostTimer);
    this.timer = null; this.lostTimer = null; this.startedAt = 0;
    if (pc) pc.close();
    this.stopLocal();
    $("call-remote").srcObject = null; $("call-local").srcObject = null;
    $("call").hidden = true;
    if (this.offered) this.hangup();
    this.offered = false;
    if (msg) this.notice(msg);
    this.refreshButton();
    if (player.mode === "live") player.live(); else video.play().catch(() => {});
  },

  hangup() {
    // 페이지를 닫는 중에도 가도록 keepalive. 허용이 꺼져 있어도 RPi가 전달한다
    fetch("/api/call/hangup", {
      method: "POST", credentials: "same-origin", keepalive: true,
      headers: { "Content-Type": "application/json" }, body: "{}",
    }).catch(() => {});
  },
};

function waitIce(pc, ms) {
  if (pc.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((res) => {
    const done = () => { if (pc.iceGatheringState === "complete") { pc.removeEventListener("icegatheringstatechange", done); res(); } };
    pc.addEventListener("icegatheringstatechange", done);
    setTimeout(res, ms);   // 다 모이지 않아도 그때까지 모은 후보로 보낸다
  });
}

$("call-start").addEventListener("click", () => call.start());
$("call-end").addEventListener("click", () => call.end("통화를 끊었습니다"));
$("call-mic").addEventListener("click", () => {
  const t = call.local && call.local.getAudioTracks()[0];
  if (!t) return;
  t.enabled = !t.enabled;
  $("call-mic").textContent = t.enabled ? "마이크 끄기" : "마이크 켜기";
  $("call-mic").classList.toggle("off", !t.enabled);
});
$("call-cam").addEventListener("click", () => {
  const t = call.local && call.local.getVideoTracks()[0];
  if (!t) return;
  t.enabled = !t.enabled;
  $("call-cam").textContent = t.enabled ? "카메라 끄기" : "카메라 켜기";
  $("call-cam").classList.toggle("off", !t.enabled);
});
window.addEventListener("pagehide", () => { if (call.pc && call.offered) call.hangup(); });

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
};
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
  login: (e) => /^(login_|logout|session_|no_session)/.test(e),
  view: (e) => /^(live_|rtsp_start|rtsp_end|rec_view|thumb_view|timeline_view|call_start|call_hangup|ca_download|audit_download)/.test(e),
  change: (e) => /^(config_change|view_change|ota_|hub_call_enable|call_allow_off|logout_others)/.test(e),
  deny: (e) => AUDIT_DENY.has(e),
  device: (e) => /^(cam_|hub_|server_|ota_|conn_limit)/.test(e),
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
  if (it.changes && typeof it.changes === "object" && Object.keys(it.changes).length) {
    out.push(Object.entries(it.changes).map(([k, v]) => Array.isArray(v) ? `${k} ${v[0] ?? "-"}→${v[1] ?? "-"}` : `${k} 바뀜`).join(", "));
  } else if (Array.isArray(it.keys)) out.push(`항목: ${it.keys.join(", ") || "-"}`);
  if (typeof it.frm === "number" && typeof it.to === "number")
    out.push(`${fmtDay(it.frm)} ${fmtTime(it.frm, false)} ~ ${fmtTime(it.to, false)}`);
  if (it.why === "global") out.push("여러 곳에서 실패가 많아 모두 막음");
  if (it.src === "timeout") out.push("허용 시간 끝");
  if (typeof it.result === "string") out.push(CAM_RESULT[it.result] || it.result);
  if (it.code) out.push(CAM_RESULT[it.code] || it.code);
  if (it.method && it.path) out.push(`${it.method} ${it.path}`);
  if (typeof it.status === "number") out.push(`응답 ${it.status}`);
  if (it.error) out.push(String(it.error));
  if (it.ntp === false) out.push("⚠ 시계가 맞춰지지 않음");
  if (it.cfg_changed === true) out.push("설정 파일 바뀜");
  if (it.hub_allow_self === true) out.push("⚠ [hub] allow에 RPi 자신의 주소가 있음");
  if (it.hub_allow_empty === true) out.push("⚠ [hub] allow가 비어 있음");
  if (it.rotation !== undefined) out.push(it.rotation === "auto" ? "자동" : `${it.rotation}°`);
  if (it.flip_h === true) out.push("좌우 반전");
  if (it.flip_v === true) out.push("상하 반전");
  if (it.enabled !== undefined) out.push(it.enabled ? "켬" : "끔");
  if (it.id) out.push(it.id);
  if (it.version) out.push(it.version);
  if (typeof it.result === "number" && it.result !== 200) out.push(`결과 ${it.result}`);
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
  const items = auditItems.filter((it) => !pick || pick(it.ev)).slice(0, 100);
  const ul = $("audit-list");
  ul.replaceChildren(...items.map((it) => {
    const li = document.createElement("li");
    if (AUDIT_DENY.has(it.ev)) li.className = "deny";
    const t = Date.parse(it.t);
    const what = document.createElement("div"); what.className = "what";
    what.textContent = `${Number.isNaN(t) ? it.t : `${fmtDay(t)} ${fmtTime(t)}`} · ${AUDIT_TEXT[it.ev] || it.ev}`;
    const sub = document.createElement("div"); sub.className = "sub";
    sub.textContent = [it.ip, uaShort(it.ua), it.sid ? `세션 ${it.sid.slice(0, 6)}` : "", auditDetail(it)].filter(Boolean).join(" · ");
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
// ---------------- 크게 보기(VIEW-09) · 화면 회전(VIEW-10) ----------------
// 둘 다 보여 주는 방식만 바꾼다. 실시간 연결(화질 바꾸기, 화면 숨김 때 끊기 WEB-01)은 그대로다
const playerEl = $("player");

// 화면 회전: RPi에 저장한 값(/api/view)을 모든 시청자가 같이 쓴다. 1초마다 /api/state 로 맞춘다.
// 고른 값(choice)은 "auto" 또는 0·90·180·270. 자동이면 RPi가 공기계 자세로 정한 effective 로 돌린다
// 반전(flip_h·flip_v): 돌린 뒤 보이는 화면의 좌우·상하. fx·fy 는 1(그대로) 또는 -1(뒤집음). 옛 RPi(값 없음)는 끔
// 영상 상자를 프레임 비율 그대로, 틀 안에 들어가는 가장 큰 크기로 정한다(VIEW-09·10).
// 예전에는 상자를 틀 크기(돌리면 가로세로를 바꾼 크기)로 두고 object-fit: contain 에 맡겼다. 그러면 상자 비율이 프레임과
// 달라(가로 화면 + 90° 전체 보기면 0.3배) object-fit 을 무시하고 상자에 맞춰 그리는 경로(안드로이드 Chrome 전체 화면 영상 등)에서
// 영상이 늘어난다. 상자 자체를 프레임 비율로 두면 어느 경로로 그려도 비율이 바뀌지 않는다. 남는 곳은 틀의 검은 바탕
// pw, ph: 틀 크기, vw, vh: 프레임 크기, rot: 표시 회전. 돌아가는 값은 돌리기 전 상자 크기(px). 모르면 null
function fitSize(pw, ph, vw, vh, rot) {
  if (!(pw > 0 && ph > 0 && vw > 0 && vh > 0)) return null;
  const side = rot % 180 !== 0;
  const s = Math.min(pw / (side ? vh : vw), ph / (side ? vw : vh));
  return { w: vw * s, h: vh * s };
}
function fitVideo(box, v, rot) {
  const f = fitSize(box.clientWidth, box.clientHeight, v.videoWidth, v.videoHeight, rot || 0);
  // 크기를 모르면(메타데이터 전) CSS 기본값(틀 크기 + object-fit)으로 둔다
  v.style.width = f ? `${f.w}px` : ""; v.style.height = f ? `${f.h}px` : "";
}
const fitAll = () => { fitVideo(playerEl, video, nat.cur() ? 0 : viewRot.rot); fitVideo($("call"), $("call-remote"), viewRot.rot); canvasView.update(); };

// ---------------- 90°·270° 전체 보기: canvas 로 그리기 ----------------
// 0.3.33 부터 기본으로는 쓰지 않는다(돌린 영상 전체 보기는 화면 덮기 + CSS 회전, bigView 위 fullMode 설명). 시험 값 ?fullmode=real 일 때만.
// 사용자 보고(0.3.24): 눕힌 스마트폰에서 세로 영상 전체 보기 → 처음엔 맞다가 몇 초 뒤 영상만 다시 늘어나거나 돌아감(웹 글자·버튼은 그대로).
// 상자 크기를 바꾸는 경로는 웹에 없어, 브라우저가 전체 화면 영상을 따로(하드웨어 오버레이 등) 그리면서
// CSS 회전·반전을 제대로 따르지 않는 것으로 짐작한다(확인 안 됨. fullDiag 로 가른다).
// 대책: 이때만 새 프레임마다(requestVideoFrameCallback) 회전·반전을 적용해 canvas 에 직접 그리고, canvas 를 video 위에 덮는다.
// - canvas 는 일반 웹 내용이라 브라우저가 영상 전용 경로로 넘기지 않는다.
// - video 는 숨기지 않고 같은 자리·같은 크기로 canvas 밑에 둔다. 숨기면(opacity 0, visibility hidden) 브라우저가 그리기를 건너뛰어
//   프레임 콜백이 줄거나 멈출 수 있다(확인 못 함). 자리를 그대로 두므로 초점 지점 고르기·누르기는 video 기준 계산을 그대로 쓴다(canvas 는 pointer-events: none).
// - 첫 프레임을 그린 뒤에만 canvas 를 보인다. requestVideoFrameCallback 이 없거나 그리기가 실패하면 지금처럼 video 를 그대로 보인다.
// - 전체 보기를 나오거나 가로 영상(0°·180°)이면 canvas 를 걷는다
// canvas 크기: 보이는 크기(돌린 뒤) × 화면 배율, 단 프레임보다 크게 만들지 않는다. 비율은 늘 돌린 프레임 비율
function canvasSize(W, H, vw, vh, dpr) {
  if (!(W > 0 && H > 0 && vw > 0 && vh > 0)) return null;
  const dw = H, dh = W;   // 90°·270°: video 상자(W×H)를 돌린 뒤 보이는 크기
  let k = Math.max(1, dpr || 1);
  if (dw * k > vh) k = vh / dw;   // 돌린 프레임 가로(vh)보다 크게 만들 까닭이 없다
  return { dw, dh, cw: Math.max(1, Math.round(dw * k)), ch: Math.max(1, Math.round(dh * k)) };
}
// total·rv·hides: 진단용 누적 값(hide 로 지우지 않음). draws 는 첫 프레임 뒤에 canvas 를 보이기 위한 값이라 새 영상마다 0
const canvasView = {
  el: null, ctx: null, on: false, draws: 0, broken: false, pending: false, meta: null, total: 0, rv: 0, hides: 0,
  want() {
    return !this.broken && typeof video.requestVideoFrameCallback === "function"
      && bigView.isFull() && viewRot.side && video.videoWidth > 0 && video.videoHeight > 0
      && bigView.isReal() && fullMode.canvas && !nat.cur();   // 진짜 전체 화면(시험 값 ?fullmode=real)에서만. 화면 덮기는 CSS 회전 그대로
  },
  update() {
    if (!this.want()) { if (this.on) this.stop(); return; }
    if (!this.el) {
      this.el = Object.assign(document.createElement("canvas"), { className: "rot-canvas" });
      this.el.setAttribute("aria-hidden", "true");
      video.after(this.el);
      this.ctx = this.el.getContext("2d", { alpha: false });
      if (!this.ctx) { this.broken = true; this.el.remove(); this.el = null; return; }
      for (const k of ["contextlost", "contextrestored"]) this.el.addEventListener(k, () => fullDiag.mark(k));
    }
    const z = canvasSize(video.offsetWidth, video.offsetHeight, video.videoWidth, video.videoHeight, window.devicePixelRatio);
    if (!z) return;
    if (this.el.width !== z.cw) this.el.width = z.cw;
    if (this.el.height !== z.ch) this.el.height = z.ch;
    this.el.style.width = `${z.dw}px`; this.el.style.height = `${z.dh}px`;
    if (!this.on) { this.on = true; this.draws = 0; this.arm(); }
    this.draw();   // 크기·회전·반전이 바뀌면 멈춘 화면(녹화 재생 일시 정지)도 바로 다시 그린다
  },
  arm() {
    if (!this.on || this.pending) return;
    this.pending = true;
    video.requestVideoFrameCallback((now, m) => {
      this.pending = false; this.rv++;
      if (m) this.meta = [m.width, m.height];
      this.draw(); this.arm();
    });
  },
  draw() {
    if (!this.on || video.readyState < 2) return;
    const c = this.el, x = this.ctx, vw = video.videoWidth, vh = video.videoHeight;
    const s = Math.min(c.width / vh, c.height / vw);
    try {
      x.setTransform(1, 0, 0, 1, 0, 0);
      x.fillStyle = "#000"; x.fillRect(0, 0, c.width, c.height);
      // CSS 와 같은 순서: scale(fx, fy) rotate(rot) — 먼저 돌리고, 돌린 화면의 좌우·상하로 뒤집는다
      x.translate(c.width / 2, c.height / 2);
      x.scale(viewRot.fx, viewRot.fy);
      x.rotate((viewRot.rot * Math.PI) / 180);
      x.drawImage(video, (-vw * s) / 2, (-vh * s) / 2, vw * s, vh * s);
      this.total++;
      if (++this.draws === 1) c.classList.add("on");
    } catch (e) {
      this.broken = true; diag.add("canvas-fail", { name: e && e.name }); this.stop();
    }
  },
  hide() {
    if (this.el && this.el.classList.contains("on")) { this.hides++; fullDiag.mark("hide"); }
    if (this.el) this.el.classList.remove("on");
    this.draws = 0;
  },   // 새 영상: 첫 프레임까지 video 를 보인다
  stop() { this.on = false; this.hide(); },
};
video.addEventListener("emptied", () => canvasView.hide());

// ---------------- 전체 보기 진단(웹 진단 stage "full") ----------------
// 전체 보기에 들어간 뒤 FULL_DIAG_S 초 동안 화면 배치가 바뀐 때만 적어 한 번 보낸다(페이지마다 FULL_DIAG_MAX 번).
// 상자 값이 그대로인데 늘어나 보이면 브라우저가 그리는 쪽 문제로 가를 수 있다. 주소·비밀값·기기 이름은 담지 않는다
// 1초마다 표본(s)도 남긴다(0.3.32 사용자 보고: 갤럭시 탭에서 돌린 전체 보기가 3~5초 뒤 까맣게 됨). 한 표본은 배열
// [t, canvas 누적 그리기, canvas 쪽 rVFC 누적, currentTime, readyState, paused(1/0), canvas 보임(1/0),
//  canvas 밝기 [평균, 최대], video 밝기 [평균, 최대], 디코딩 프레임 누적, 버린 프레임 누적, 화면 보임(1/0)]
// 밝기: 8×8 로 줄여 읽은 값(0~255, 숫자만. 그림은 보내지 않음). canvas 쪽은 canvas 에 실제로 그려진 값,
// video 쪽은 canvas 를 거치지 않고 video 에서 바로 읽은 값. 못 읽으면 오류 이름, canvas 를 안 쓰면 null.
// 둘 다 브라우저가 화면에 실제로 낸 그림(오버레이 포함)은 아니다. m: video waiting·stalled·error, canvas contextlost·contextrestored·hide
// 로그 한 줄 한도(서버 DIAG_LOG_CHARS 6000자) 안에 들게 s·m 을 앞에 두고, 넘치면 배치 기록(ev)을 뒤에서부터 덜어 낸다
const FULL_DIAG_S = 15, FULL_DIAG_MAX = 3, FULL_DIAG_EVENTS = 12, FULL_DIAG_MARKS = 16, FULL_DIAG_CHARS = 5500;
const lumaPad = { c: null, x: null };
function luma8(src) {
  try {
    if (!lumaPad.c) {
      lumaPad.c = Object.assign(document.createElement("canvas"), { width: 8, height: 8 });
      lumaPad.x = lumaPad.c.getContext("2d", { willReadFrequently: true });
    }
    const x = lumaPad.x;
    x.clearRect(0, 0, 8, 8);
    x.drawImage(src, 0, 0, 8, 8);
    const d = x.getImageData(0, 0, 8, 8).data;
    let sum = 0, max = 0;
    for (let i = 0; i < d.length; i += 4) {
      const y = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
      sum += y; if (y > max) max = y;
    }
    return [Math.round(sum / 64), Math.round(max)];
  } catch (e) {
    return (e && e.name) || "err";
  }
}
const fullDiag = {
  sent: 0, running: false, marks: null, t0: 0,
  mark(k) {
    if (this.running && this.marks.length < FULL_DIAG_MARKS) this.marks.push([+((performance.now() - this.t0) / 1000).toFixed(2), k]);
  },
  sample() {
    const q = typeof video.getVideoPlaybackQuality === "function" ? video.getVideoPlaybackQuality() : null;
    const cvOn = !!(canvasView.el && canvasView.el.classList.contains("on"));
    return [+((performance.now() - this.t0) / 1000).toFixed(1), canvasView.total, canvasView.rv, +video.currentTime.toFixed(2),
      video.readyState, video.paused ? 1 : 0, cvOn ? 1 : 0,
      canvasView.on && canvasView.el ? luma8(canvasView.el) : null,
      video.readyState >= 2 ? luma8(video) : null,
      q ? q.totalVideoFrames : null, q ? q.droppedVideoFrames : null, document.visibilityState === "visible" ? 1 : 0];
  },
  snap() {
    const r = (el) => { if (!el) return 0; const b = el.getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; };
    const real = (document.fullscreenElement || document.webkitFullscreenElement) === playerEl;
    const so = screen.orientation;
    return {
      kind: real ? "real" : bigView.pseudo ? "pseudo" : "none",
      o: so ? `${so.type}/${so.angle}` : null, win: [innerWidth, innerHeight],
      box: r(playerEl), vs: [video.style.width, video.style.height], vr: r(video),
      vf: [video.videoWidth, video.videoHeight], rot: viewRot.rot, flip: [viewRot.fx, viewRot.fy],
      nat: nat.cur() ? [nat.cur().rot, nat.cur().fx, nat.cur().fy] : null, pip: pipCtl.inPip(),
      cv: canvasView.on && canvasView.draws > 0 ? r(canvasView.el) : 0, meta: canvasView.meta || this.meta || null,
    };
  },
  start() {
    if (this.running || this.sent >= FULL_DIAG_MAX) return;
    this.running = true; this.sent++; this.meta = null; this.marks = [];
    const t0 = performance.now(), ev = [], smp = [];
    this.t0 = t0;
    let last = "";
    const take = (why) => {
      const s = this.snap(), key = JSON.stringify(s);
      if (key === last || ev.length >= FULL_DIAG_EVENTS) return;
      last = key; ev.push({ t: +((performance.now() - t0) / 1000).toFixed(2), why, ...s });
    };
    // 브라우저가 실제로 내놓은 프레임 크기(돌아간 프레임이 오는지)
    const watchMeta = () => {
      if (!this.running || typeof video.requestVideoFrameCallback !== "function") return;
      video.requestVideoFrameCallback((now, m) => { if (m) this.meta = [m.width, m.height]; take("frame"); watchMeta(); });
    };
    const on = (e) => take(e.type);
    const evs = ["resize", "orientationchange", "fullscreenchange", "webkitfullscreenchange"];
    for (const k of evs) window.addEventListener(k, on);
    const vmark = (e) => this.mark(e.type);
    const vevs = ["waiting", "stalled", "error"];
    for (const k of vevs) video.addEventListener(k, vmark);
    take("enter"); watchMeta(); smp.push(this.sample());
    let n = 0;
    const iv = setInterval(() => {
      take("tick");
      if (++n % 4 === 0) smp.push(this.sample());
      if (!bigView.isFull()) end("exit");
    }, 250);
    const timer = setTimeout(() => end("done"), FULL_DIAG_S * 1000);
    const end = (why) => {
      if (!this.running) return;
      this.running = false; clearInterval(iv); clearTimeout(timer);
      for (const k of evs) window.removeEventListener(k, on);
      for (const k of vevs) video.removeEventListener(k, vmark);
      const head = { stage: "full", end: why, mode: bigView.via || "none", trial: fullMode.name,
        realfull: nat.on ? (nat.broken ? `fallback-${nat.broken}` : nat.cur() ? "matrix" : "css") : "off", sure: nat.sure, ua: navigator.userAgent.slice(0, 200),
        dpr: window.devicePixelRatio, rvfc: typeof video.requestVideoFrameCallback === "function",
        canvas: { draws: canvasView.draws, total: canvasView.total, rv: canvasView.rv, hides: canvasView.hides, broken: canvasView.broken },
        s: smp, m: this.marks };
      let data = JSON.stringify({ ...head, ev });
      while (data.length > FULL_DIAG_CHARS && ev.length) { ev.pop(); data = JSON.stringify({ ...head, ev, ev_cut: true }); }
      const blob = new Blob([data], { type: "application/json" });
      if (!(navigator.sendBeacon && navigator.sendBeacon("/api/diag", blob))) {
        fetch("/api/diag", { method: "POST", credentials: "same-origin", keepalive: true,
          headers: { "Content-Type": "application/json" }, body: data }).catch(() => {});
      }
    };
  },
};
// 전체 보기 때 고정할 화면 방향. 세로 영상 + 지금 가로 화면이면 고정하지 않는다(null). 가로 영상은 지금처럼 가로로 고정
function lockTarget(side, landscapeNow) {
  if (side) return landscapeNow ? null : "portrait";
  return "landscape";
}
function isLandscapeNow() {
  const t = screen.orientation && screen.orientation.type;
  return typeof t === "string" ? t.startsWith("landscape") : window.innerWidth > window.innerHeight;
}
const viewRot = {
  rot: 0, side: false, applied: false, choice: "auto", fx: 1, fy: 1, flipH: false, flipV: false,
  apply(v) {
    if (!v) return;
    queueMicrotask(() => nat.check());   // 진짜 전체 화면: 회전·반전이 바뀌면 다시 연결(자동 회전은 잠깐 기다림)
    const sel = $("rotation");
    this.choice = v.rotation;
    if (document.activeElement !== sel) sel.value = String(v.rotation);
    this.flipH = v.flip_h === true; this.flipV = v.flip_v === true;
    for (const [id, on] of [["flip-h", this.flipH], ["flip-v", this.flipV]]) {
      const el = $(id);
      el.closest(".field").hidden = v.flip_h === undefined;   // 옛 RPi 는 반전을 모른다
      if (document.activeElement !== el) el.checked = on;
    }
    const fx = this.flipH ? -1 : 1, fy = this.flipV ? -1 : 1;
    if (fx !== this.fx || fy !== this.fy) {
      this.fx = fx; this.fy = fy;
      document.documentElement.style.setProperty("--fx", String(fx));
      document.documentElement.style.setProperty("--fy", String(fy));
    }
    const auto = v.rotation === "auto";
    // 지금 RPi에 저장된 값을 늘 보여 준다(저장 버튼 없이 바로 저장되므로)
    const flat = lastState && lastState.camera && lastState.camera.orientation_state === "flat";
    $("rotation-auto").textContent = !auto ? `저장된 값: ${v.rotation}° (직접 고름, 공기계 자세와 상관없이 고정)`
      : v.upright == null && v.held ? `저장된 값: 자동 · 공기계 자세를 몰라 직전 ${v.effective}° 유지`
      : v.upright == null ? "저장된 값: 자동 · 공기계가 자세를 알려 준 적이 없어 0°로 보입니다(공기계를 한 번 세우거나 각도를 직접 고르세요)"
      : `저장된 값: 자동 · 지금 ${v.effective}° 돌려 보는 중${flat ? "(공기계가 눕혀져 있어 마지막으로 잰 자세 기준)" : ""}`;
    const rot = v.effective;
    if (![0, 90, 180, 270].includes(rot) || (this.applied && rot === this.rot)) return;
    this.applied = true; this.rot = rot; this.side = rot === 90 || rot === 270;
    document.documentElement.style.setProperty("--rot", `${rot}deg`);
    for (const el of document.querySelectorAll(".rotatable")) el.classList.toggle("rot-side", this.side);
    fitAll();
    if (bigView.isFull()) { bigView.reconcile(); bigView.lockOrientation(); }
  },
};
// 회전·반전은 바꾼 값 하나만 보낸다(RPi는 보낸 값만 바꾼다)
async function putView(body, undo) {
  const note = $("rotation-note");
  note.textContent = "";
  try {
    const j = await apiJson("/api/view", {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    viewRot.apply(j);
    nat.check(true);   // 직접 바꿈: 진짜 전체 화면이면 기다리지 않고 다시 연결
    note.textContent = "✓ 저장했습니다";
    clearTimeout(viewRot.noteTimer);
    viewRot.noteTimer = setTimeout(() => { note.textContent = ""; }, 4000);
    // 아래 저장 막대는 공기계 설정용이라 흐린 채로 둔다. 헷갈리지 않게 거기에도 잠깐 알린다
    if (settingsData) updateSaveBar("화면 회전·반전은 고르자마자 저장했습니다(저장 버튼은 공기계 설정용)");
  } catch (err) {
    if (err.message !== "login") note.textContent = `저장하지 못했습니다: ${err.message}`;
    undo();
  }
}
$("rotation").addEventListener("change", (e) => putView(
  { rotation: e.target.value === "auto" ? "auto" : Number(e.target.value) },
  () => { e.target.value = String(viewRot.choice); }));
$("flip-h").addEventListener("change", (e) => putView({ flip_h: e.target.checked },
  () => { e.target.checked = viewRot.flipH; }));
$("flip-v").addEventListener("change", (e) => putView({ flip_v: e.target.checked },
  () => { e.target.checked = viewRot.flipV; }));

// 돌린 영상(90°·270°) 전체 보기는 화면 덮기(pseudo-full)로, canvas 없이 CSS 로 돌린 video 를 보인다.
// 까닭(0.3.32 사용자 보고): 갤럭시 탭에서 영상 틀 전체 화면(+canvas)은 3~5초 뒤 까맣게 됐고(그 전 판은 늘어남),
// 전체 화면 API·canvas 를 쓰지 않는 시네마 뷰는 멀쩡했다. 진짜 전체 화면이 되면 브라우저가 영상을 전용 경로(오버레이)로
// 넘기는 것으로 짐작한다(확인 안 됨). 주소 표시줄·시스템 바는 남고, 화면 방향 고정은 되지 않는다(기기 회전에 맡김).
// 가로 영상(0°·180°)은 지금처럼 진짜 전체 화면.
// 원인을 가르는 시험(실제 기기): 주소에 ?fullmode=real(옛 방식: 영상 틀 전체 화면 + canvas) 또는 real-nocanvas
// (전체 화면, canvas 없음). 기기에 기억하고 ?fullmode=off 로 되돌린다. 고른 값은 진단 stage "full" 의 trial 에 남는다
const FULL_MODE_KEY = "homecam.fullmode";
const fullMode = (() => {
  let v = null;
  try {
    v = new URLSearchParams(location.search).get("fullmode");
    if (v === "off" || v === "") { localStorage.removeItem(FULL_MODE_KEY); v = null; }
    else if (v !== null) localStorage.setItem(FULL_MODE_KEY, v);
    else v = localStorage.getItem(FULL_MODE_KEY);
  } catch (_) { /* 저장소를 못 쓰면 주소 값만 */ }
  if (v === "real") return { side: "real", canvas: true, name: v };
  if (v === "real-nocanvas") return { side: "real", canvas: false, name: v };
  return { side: "pseudo", canvas: false, name: null };
})();

const bigView = {
  pseudo: false,   // Fullscreen API 가 없을 때(아이폰 Safari 등) 화면을 덮는 방식
  via: null,       // 진단용: player | pseudo
  isCinema() { return document.body.classList.contains("cinema"); },
  setCinema(on) {
    document.body.classList.toggle("cinema", on);
    $("btn-cinema").setAttribute("aria-pressed", String(on));
    try { localStorage.setItem("homecam.cinema", on ? "1" : "0"); } catch (_) { /* 저장 못 해도 동작 */ }
    fitAll();   // ResizeObserver 를 기다리지 않고 바로 맞춘다(화면이 가려진 동안에는 관찰이 늦다)
  },
  // 시네마 뷰와 전체 보기는 하나만 켠다(사용자 요청). want: 마지막으로 고른 것("full" | "cinema" | null)
  // - 시네마에서 전체 보기: 시네마를 끄고 전체 보기. 나오면 보통 화면(시네마로 되돌리지 않음, 기억 값도 끔)
  // - 전체 보기에서 시네마: 전체 보기를 나오고 시네마. 켜진 것을 다시 누르면 보통 화면
  // - 둘 다 켜진 채가 되면(전체 화면이 늦게 됨 등) sync 가 마지막으로 고른 것만 남긴다
  want: null,
  // 시네마 뷰 버튼·t 키
  async toggleCinema() {
    if (this.isFull()) {
      this.want = "cinema";
      await this.exitFull(true);
      if (this.isFull()) { this.want = "full"; return; }   // 나오지 못함: 전체 보기 그대로
      if (this.want === "cinema") this.setCinema(true);    // 그사이 전체 보기를 다시 눌렀으면 따르지 않는다
      return;
    }
    const on = !this.isCinema();
    this.want = on ? "cinema" : null;
    this.setCinema(on);
  },
  isFull() {
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    return this.pseudo || fs === playerEl;
  },
  isReal() { return (document.fullscreenElement || document.webkitFullscreenElement) === playerEl; },
  async enterFull() {
    this.want = "full";
    if (this.isCinema()) this.setCinema(false);   // 시네마를 끄고 전체 보기(나오면 보통 화면)
    if (viewRot.side && fullMode.side === "pseudo" && !nat.cur()) return this.enterPseudo();
    const req = playerEl.requestFullscreen || playerEl.webkitRequestFullscreen;
    if (!req) return this.enterPseudo();
    // 앱 안 브라우저(웹뷰)는 요청에 답하지 않기도 한다. 1.5초 안에 안 되면 화면을 덮는 방식으로 대신한다
    const wait = new Promise((res) => setTimeout(() => res("timeout"), 1500));
    let r;
    try { r = await Promise.race([Promise.resolve(req.call(playerEl, { navigationUI: "hide" })), wait]); }
    catch (_) { r = "error"; }
    // 실패하거나 늦으면 화면 덮기로. 그사이 시네마를 골랐으면 덮지 않는다(둘 다 꺼진 채 남지 않음: 시네마가 켜져 있음)
    if (r === "timeout" || r === "error") { if (!this.isFull() && this.want === "full") this.enterPseudo(); return; }
    this.lockOrientation();
  },
  // 전체 보기 중 회전이 바뀌어 돌린 영상이 되면, 진짜 전체 화면에서 화면 덮기로 옮긴다(나오기에는 누르기가 필요 없음).
  // 반대(화면 덮기 중 가로 영상이 됨)는 그대로 둔다: 진짜 전체 화면에 들어가려면 누르기가 필요하고, 화면 덮기도 제대로 보인다
  async reconcile() {
    if (!(viewRot.side && fullMode.side === "pseudo" && this.isReal() && !nat.cur())) return;
    const ex = document.exitFullscreen || document.webkitExitFullscreen;
    try { if (ex) await ex.call(document); } catch (_) { /* 이미 나옴 */ }
    if (!this.isReal() && !this.pseudo) this.enterPseudo();
  },
  async exitFull(keep) {
    if (!keep) this.want = null;
    if (this.pseudo) return this.exitPseudo(false);
    const ex = document.exitFullscreen || document.webkitExitFullscreen;
    try { if (ex) await ex.call(document); } catch (_) { /* 이미 나옴 */ }
  },
  toggleFull() { return this.isFull() ? this.exitFull() : this.enterFull(); },
  enterPseudo() {
    this.pseudo = true;
    playerEl.classList.add("pseudo-full");
    document.body.classList.add("pseudo-full-on");
    history.pushState({ homecamFull: true }, "");   // 뒤로 가기로 나올 수 있게
    this.sync();
  },
  exitPseudo(fromHistory) {
    if (!this.pseudo) return;
    this.pseudo = false;
    playerEl.classList.remove("pseudo-full");
    document.body.classList.remove("pseudo-full-on");
    if (!fromHistory && history.state && history.state.homecamFull) history.back();
    this.sync();
  },
  // 스마트폰: 영상 방향에 맞춰 화면 방향을 고정한다. 안 되면(데스크톱, 아이폰 등) 기기 회전에 맡긴다.
  // 눕힌 스마트폰(화면이 이미 가로)에서 세로 영상이면 세로로 억지로 고정하지 않는다(lockTarget → null).
  // 고정이 거부되거나 늦으면 가로 화면에 세로 영상이 남고, 그때 기기가 영상을 늘려 보이는 일이 있었다(사용자 보고).
  // 가로 화면 가운데에 세로 영상을 비율대로 두고 양옆은 검은 띠. 사용자가 스마트폰을 세우면 그때 크게 보인다
  lockOrientation() {
    const o = screen.orientation;
    if (!o) return;
    const t = lockTarget(viewRot.side, isLandscapeNow());
    if (t === null) { try { o.unlock && o.unlock(); } catch (_) { /* 잠그지 않았음 */ } return; }
    if (o.lock) o.lock(t).catch(() => {});
  },
  // Esc, 뒤로 가기, 시스템 버튼으로 나와도 버튼 상태를 맞춘다
  sync() {
    // 늦게라도 진짜 전체 보기가 되면 대신하던 방식은 걷는다
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    if (this.pseudo && fs === playerEl) {
      this.pseudo = false;
      playerEl.classList.remove("pseudo-full");
      document.body.classList.remove("pseudo-full-on");
    }
    const full = this.isFull();
    // 시네마 뷰와 전체 보기가 둘 다 켜졌으면 마지막으로 고른 것만 남긴다
    if (full && this.isCinema()) {
      if (this.want === "cinema") { this.exitFull(true); return; }   // 나오면 다시 sync 가 불린다
      this.setCinema(false);
    }
    this.via = !full ? null : this.pseudo ? "pseudo" : "player";
    fitAll();
    if (full && !this.wasFull) fullDiag.start();   // 들어간 뒤 15초 배치 진단
    natWatch.sync();
    this.wasFull = full;
    $("btn-full").setAttribute("aria-pressed", String(full));
    const label = full ? "전체 보기 나가기 (f, Esc)" : "전체 보기 (f, 영상 두 번 누르기)";
    $("btn-full").title = label;
    $("btn-full").setAttribute("aria-label", label);
    if (!full && screen.orientation && screen.orientation.unlock) {
      try { screen.orientation.unlock(); } catch (_) { /* 잠그지 않았음 */ }
    }
  },
};
document.addEventListener("fullscreenchange", () => bigView.sync());
document.addEventListener("webkitfullscreenchange", () => bigView.sync());
window.addEventListener("popstate", () => bigView.exitPseudo(true));
$("btn-cinema").addEventListener("click", () => bigView.toggleCinema());
$("btn-full").addEventListener("click", () => bigView.toggleFull());
// 영상 두 번 누르기(마우스·터치 같이)
let lastTap = { t: 0, x: 0, y: 0 };
playerEl.addEventListener("pointerup", (e) => {
  if (e.target.closest("button")) return;
  if (focusPick.on) { focusPick.pick(e); return; }   // 초점 지점 고르기 중에는 두 번 누르기를 쓰지 않는다
  const near = Math.abs(e.clientX - lastTap.x) < 40 && Math.abs(e.clientY - lastTap.y) < 40;
  if (e.timeStamp - lastTap.t < 350 && near) { lastTap.t = 0; bigView.toggleFull(); }
  else lastTap = { t: e.timeStamp, x: e.clientX, y: e.clientY };
});
// ---------------- 초점 지점 고르기(WEB-11, CAP-08) ----------------
// 실수로 바뀌지 않게 버튼을 누른 뒤에만 영상을 눌러 정한다. 실시간 영상일 때만, 공기계가 지점 지정을 지원할 때만 버튼이 보인다.
// 좌표 기준(IFC-07): 저화질 실시간 프레임의 회전 적용 전, 왼쪽 위 (0,0) ~ 오른쪽 아래 (1,1).
// 화면은 영상을 CSS 로 돌리고 뒤집어 보여 주므로, 누른 점을 영상 가운데 기준으로 반전을 먼저 풀고 표시 회전만큼 거꾸로 돌린 뒤
// object-fit: contain 의 검은 띠를 빼서 프레임 좌표를 얻는다(회전 90°면 (u,v) → (v, 1−u) 와 같다)
// 아래 두 함수는 DOM 을 쓰지 않는다(tests/test_web_view.py 가 node 로 회전 4가지 × 반전 4가지를 시험)
// v: { dx, dy: 누른 점 - 영상 상자 가운데(화면 px), W, H: 돌리기 전 영상 상자 크기, vw, vh: 프레임 크기, rot, fx, fy }
// CSS 는 scale(fx, fy) rotate(rot) 이므로 보이는 점 = 반전(회전(영상 점)). 반전은 자기 자신이 역이다
// 좌표 계산(viewToFrame·frameToView)에 줄 값. CSS 회전이면 그대로. 행렬 회전(nat)이면 video 상자·videoWidth/Height 가 이미
// 돌린 뒤 값이므로 90°·270°일 때 가로세로를 바꿔 "돌리기 전 상자·프레임"으로 만든다. 가운데는 같아 결과가 CSS 회전과 같다
// W, H: video 상자(offsetWidth/Height), vw, vh: videoWidth/Height. a: 행렬 회전 값(없으면 nat.cur())
function viewGeom(W, H, vw, vh, a = nat.cur()) {
  if (!a) return { W, H, vw, vh, rot: viewRot.rot, fx: viewRot.fx, fy: viewRot.fy };
  const side = a.rot % 180 !== 0;
  return side ? { W: H, H: W, vw: vh, vh: vw, rot: a.rot, fx: a.fx, fy: a.fy } : { W, H, vw, vh, rot: a.rot, fx: a.fx, fy: a.fy };
}
function viewToFrame(v) {
  const a = (-v.rot * Math.PI) / 180, x = v.dx * v.fx, y = v.dy * v.fy;
  const lx = x * Math.cos(a) - y * Math.sin(a), ly = x * Math.sin(a) + y * Math.cos(a);
  const s = Math.min(v.W / v.vw, v.H / v.vh);
  const fx = lx / (v.vw * s) + 0.5, fy = ly / (v.vh * s) + 0.5;
  return fx < 0 || fx > 1 || fy < 0 || fy > 1 ? null : { x: fx, y: fy };
}
// 프레임 좌표(0~1) → 영상 상자 가운데 기준 화면 점(viewToFrame 의 거꾸로)
function frameToView(x, y, v) {
  const s = Math.min(v.W / v.vw, v.H / v.vh), lx = (x - 0.5) * v.vw * s, ly = (y - 0.5) * v.vh * s;
  const a = (v.rot * Math.PI) / 180;
  return { dx: (lx * Math.cos(a) - ly * Math.sin(a)) * v.fx, dy: (lx * Math.sin(a) + ly * Math.cos(a)) * v.fy };
}
const focusPick = {
  on: false, cam: {}, markTimer: null,
  supported() { return Array.isArray(this.cam.focus_modes) && this.cam.focus_modes.includes("point"); },
  // 고화질 실시간을 보는 중이면 고화질 프레임 좌표 ↔ 저화질 프레임 좌표 계수(IFC-07 "초점").
  // 둘 다 센서(4:3) 가운데를 잘라 내므로 x 는 같고, y 만 (저화질 가로세로비 / 고화질 가로세로비)배.
  // 두 크기가 모두 4:3 보다 가로로 넓을 때만 맞으므로 그 밖이거나 크기를 모르면 1(변환 없음)
  hqScale() {
    if (player.liveQ !== "hq") return 1;
    const c = this.cam, hq = c.hq_width / c.hq_height, lq = c.lq_width / c.lq_height;
    if (!(hq >= 4 / 3) || !(lq >= 4 / 3)) return 1;
    return lq / hq;
  },
  sync(cam) {
    this.cam = cam;
    const ok = this.supported() && player.mode === "live" && !call.pc && !livePause.on;
    $("btn-focus").hidden = !ok;
    if (!ok && this.on) this.stop();
  },
  start() {
    this.on = true;
    playerEl.classList.add("focus-pick"); $("btn-focus").setAttribute("aria-pressed", "true");
    this.hint("초점을 맞출 곳을 영상에서 누르세요 (버튼을 다시 누르면 취소)");
    // 지금 지점이 있으면 점선으로 보여 준다
    if (this.cam.focus_mode === "point") this.mark(this.toScreen(this.cam.focus_x, this.cam.focus_y), true);
  },
  stop() {
    this.on = false;
    playerEl.classList.remove("focus-pick"); $("btn-focus").setAttribute("aria-pressed", "false");
    this.hint("");
  },
  hint(text, ms) {
    const h = $("focus-hint");
    clearTimeout(this.hintTimer);
    h.textContent = text || ""; h.hidden = !text;
    if (text && ms) this.hintTimer = setTimeout(() => { h.hidden = true; }, ms);
  },
  // 화면 점(clientX, clientY) → 프레임 좌표(0~1). 영상 밖(검은 띠)이면 null
  toFrame(cx, cy) {
    const vw = video.videoWidth, vh = video.videoHeight, W = video.offsetWidth, H = video.offsetHeight;
    if (!vw || !vh || !W || !H) return null;
    const r = video.getBoundingClientRect();   // 돌리고 뒤집은 뒤의 상자. 가운데는 돌리거나 뒤집어도 같다
    const f = viewToFrame({ dx: cx - (r.left + r.width / 2), dy: cy - (r.top + r.height / 2), ...viewGeom(W, H, vw, vh) });
    if (!f) return null;
    const x = f.x, y = Math.min(1, Math.max(0, 0.5 + (f.y - 0.5) * this.hqScale()));   // 보는 화질 → 저화질 기준
    return { x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000 };
  },
  // 프레임 좌표 → 화면 점(표시용, toFrame 의 거꾸로)
  toScreen(x, y) {
    const vw = video.videoWidth, vh = video.videoHeight, W = video.offsetWidth, H = video.offsetHeight;
    if (typeof x !== "number" || typeof y !== "number" || !vw || !vh || !W || !H) return null;
    y = 0.5 + (y - 0.5) / this.hqScale();   // 저화질 기준 → 보는 화질. 고화질에서 잘린 곳이면 표시하지 않는다
    if (y < 0 || y > 1) return null;
    const d = frameToView(x, y, viewGeom(W, H, vw, vh));
    const r = video.getBoundingClientRect();
    return { cx: r.left + r.width / 2 + d.dx, cy: r.top + r.height / 2 + d.dy };
  },
  mark(p, now) {
    const m = $("focus-mark");
    clearTimeout(this.markTimer);
    if (!p) { m.hidden = true; return; }
    const pr = playerEl.getBoundingClientRect();
    m.style.left = `${p.cx - pr.left}px`; m.style.top = `${p.cy - pr.top}px`;
    m.classList.toggle("now", !!now); m.classList.remove("fade"); m.hidden = false;
    if (!now) this.markTimer = setTimeout(() => {
      m.classList.add("fade");
      this.markTimer = setTimeout(() => { m.hidden = true; m.classList.remove("fade"); }, 400);
    }, 1500);
  },
  async pick(e) {
    if (player.mode !== "live") { this.stop(); return; }   // 녹화 재생 중에는 고르지 않는다
    const f = this.toFrame(e.clientX, e.clientY);
    if (!f) { this.hint("영상 안을 누르세요 (버튼을 다시 누르면 취소)"); return; }
    this.stop();
    this.mark({ cx: e.clientX, cy: e.clientY }, false);
    this.hint("초점 지점을 보내는 중…");
    const send = async () => {
      const cfg = await apiJson("/api/config");   // 버전을 맞추려고 바로 전에 읽는다
      return apiJson("/api/config", { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: cfg.version, focus_mode: "point", focus_x: f.x, focus_y: f.y }) });
    };
    try {
      let out;
      try { out = await send(); } catch (err) { if (err.status !== 409) throw err; out = await send(); }   // 동시에 바뀌었으면 한 번 더
      this.hint("초점 지점을 바꿨습니다", 2500);
    } catch (err) {
      if (err.message === "login") return;
      const c = err.code || err.message;
      this.hint(c === "focus_unsupported" ? "지금 렌즈는 지점 지정을 지원하지 않습니다"
        : c === "lenses_not_ready" ? "공기계가 렌즈를 시험하는 중입니다. 잠시 뒤 다시 하세요"
        : `바꾸지 못했습니다: ${c}`, 5000);
    }
  },
};
$("btn-focus").addEventListener("click", () => (focusPick.on ? focusPick.stop() : focusPick.start()));
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
  if (e.target.closest("input, select, textarea, [contenteditable]")) return;
  if (!$("tab-view").classList.contains("on") || call.pc) return;
  const k = e.key.toLowerCase();
  if (k === "t") { e.preventDefault(); bigView.toggleCinema(); }
  else if (k === "f") { e.preventDefault(); bigView.toggleFull(); }
  else if (k === "escape" && bigView.pseudo) bigView.exitPseudo(false);
});
// ---------------- 호흡수 추정(참고용, 관리자 상태 breath) ----------------
// 의료기기가 아니다. "정상·안전·확인됨" 같은 말과 초록색 안심 표시를 쓰지 않는다. MEASURING 이 아니면 숫자·화살표·물결을 바로 지운다.
// 좌표는 분석 영상(0~1, 회전·반전 전) 기준. 분석 영상 → 보는 영상(저화질·고화질) 은 공기계 상태 breath_view(없으면 같은 범위로 봄),
// 보는 영상 → 화면 은 초점 지점과 같은 계산(frameToView). 90°·270° 전체 보기 canvas 면 canvas 상자를 기준으로 한다.
// 물결 시각 맞추기: wave.end_media_us(실시간 fMP4 와 같은 시간 기준)가 있으면 지금 보이는 프레임 시각에 정확히 맞추고,
// 없으면 "받은 뒤 지난 시간 + 버퍼 길이 + BREATH_PIPE_S" 로 어림한다(어긋남은 그만큼 생길 수 있음)
// 보이는 프레임 시각의 표본이 없으면(물결 끝보다 새 프레임 등) 물결을 이어 그리지 않는다. 주기 반복이나 bpm 으로 움직임을 만들지 않고,
// 점·영역만 제자리에 두고 화살표와 움직이는 점을 숨긴다. 화면에서 움직이는 것은 모두 실제로 잰 표본이다(PM 결정)
// 맞춘 비율(값은 빼고 비율만)은 웹 진단(/api/diag, stage "breath")으로 10분마다·화면을 떠날 때 남긴다
const BREATH_STALE_MS = 5000, BREATH_PIPE_S = 0.4, BREATH_ARROW_PX = 22;
// 궤적(tracks): 가장 크게 움직인 점의 변위가 화면에서 이 정도(px)가 되게 모든 점에 같은 배율을 쓴다(1·2·5 단위로 내림)
const BREATH_TRACK_PX = 16, BREATH_GAIN_MAX = 500, BREATH_ROI_HOLD_MS = 8000, BREATH_FRAME_MS = 33;
// 영역이 분석 화면 넓이의 이만큼보다 작으면 저장은 하되 작다고 알린다(합성 시험: 15% 이하는 못 잼, 20% 이상은 잼. 앱이 고치는 중이라 상수)
const BREATH_ROI_SMALL = 0.2;
function breathNiceGain(v) {   // v 이하의 가장 큰 1·2·5×10^k(1~BREATH_GAIN_MAX)
  if (!(v >= 1)) return 1;
  v = Math.min(v, BREATH_GAIN_MAX);
  const p = 10 ** Math.floor(Math.log10(v)), m = v / p;
  return (m >= 5 ? 5 : m >= 2 ? 2 : 1) * p;
}
// 왼쪽 위 배지 문구. 초록색·안심 문구는 쓰지 않는다
// 지난 시간(서버 breath.since): 마지막 측정(measured) 또는 마지막 영역 안 움직임(moved) 중 더 최근 것. 무엇이 기준인지 이름을 붙인다.
// ago_ms 는 서버가 상태를 만든 때까지, extraMs 는 그 뒤 이 화면에서 지난 시간. 기록이 없으면(서버·앱 다시 시작 등) 빈 글자
function breathAgo(s, extraMs) {
  if (!s || (s.kind !== "measured" && s.kind !== "moved") || typeof s.ago_ms !== "number" || !(s.ago_ms >= 0)) return "";
  return `${s.kind === "measured" ? "마지막 측정" : "마지막 움직임"} ${agoText(s.ago_ms + Math.max(0, extraMs || 0))} 전`;
}
// 지난 시간 글자: 60초 전까지 "40초", 60분 전까지 "3분", 그 뒤 "1시간 5분"(분이 0이면 "1시간")
function agoText(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  if (sec < 60) return `${sec}초`;
  if (sec < 3600) return `${Math.floor(sec / 60)}분`;
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return m ? `${h}시간 ${m}분` : `${h}시간`;
}
// 지난 호흡수(서버 breath.last, 사용자 결정 2027-01-01): 측정 중이 아닐 때 마지막으로 잰 숫자를 회색으로, 잰 시점을 꼭 붙여서.
// 시점은 늘 마지막 측정부터 센다(움직임으로 0이 되지 않음). 새 상태가 오지 않아도 화면에서 계속 늘어난다. 값이 틀리면 보이지 않는다
function breathLast(l, extraMs) {
  if (!l || typeof l.bpm !== "number" || !isFinite(l.bpm) || typeof l.ago_ms !== "number" || !(l.ago_ms >= 0)) return null;
  return { text: `호흡 추정 ${Math.round(l.bpm)}회/분 (${agoText(l.ago_ms + Math.max(0, extraMs || 0))} 전)`, tuned: l.tuned === true };
}
const BREATH_TEXT = { MEASURING: "호흡 측정 중", WARMUP: "호흡 측정 준비 중", MOVING: "호흡 측정 멈춤(움직임)", NO_SIGNAL: "호흡 측정 불가, 직접 확인",
                      OFFLINE: "호흡 연결 끊김, 직접 확인" };
// NO_SIGNAL 까닭별 문구. 목록에 없는 reason 은 위 기본 문구(원문은 화면에 내지 않음)
// 줌·렌즈를 바꿔 측정 영역을 옮기지 못했을 때(서버 roi_follow.redraw, 관리자만). 서버는 영역을 비워 둔다(화면 전체에서 고름)
const ROI_REDRAW = {
  too_small: "줌을 바꿔 측정 영역이 너무 작아져 옮기지 못했습니다. 영역을 다시 그려 주세요(지금은 화면 전체에서 고름)",
  outside: "줌을 바꿔 측정 영역이 화면 밖으로 나가 옮기지 못했습니다. 영역을 다시 그려 주세요(지금은 화면 전체에서 고름)",
  lens: "렌즈를 바꿔 측정 영역을 옮기지 못했습니다. 영역을 다시 그려 주세요(지금은 화면 전체에서 고름)",
};
function roiRedrawText(s) {
  const r = role.admin ? s?.roi_follow?.redraw : null;
  return r ? ROI_REDRAW[r] || ROI_REDRAW.too_small : "";
}
// MOVING·settling(시험 설정 settle 켬): 움직인 뒤 이불이 천천히 움직이는 동안 기다림. 손님 화면도 같다
const BREATH_SETTLING = "이불이 자리 잡기를 기다리는 중";
const BREATH_NO_SIGNAL = { too_dark: "호흡 측정 불가(너무 어두움), 직접 확인",
                           unstable_features: "호흡 측정 불가(화면 노이즈), 직접 확인",
                           no_reference: "호흡 측정 불가(흔들림 기준 부족), 직접 확인" };
const breathView = {
  b: null, sel: null, at: 0, raf: 0, drawing: null, sync: "none",
  stat: { ok: 0, miss: 0, t0: performance.now() },   // 물결을 그리려던 프레임 중 보이는 시각의 표본이 있던(ok)·없던(miss) 수
  show: (() => { try { return localStorage.getItem("homecam.breathShow") !== "0"; } catch (_) { return true; } })(),
  // 호흡 패널 접기: 보는 기기마다 기억. 고른 적이 없으면 접힘(버튼 하나). 손님도 "점 표시"·물결을 보려고 편다
  fold: (() => { try { return localStorage.getItem("homecam.breathFold") !== "0"; } catch (_) { return true; } })(),
  set(b, sel) {
    if (b === undefined) { this.clear(); return; }   // 옛 RPi 의 손님(값 없음)
    this.b = b; this.sel = sel; this.at = performance.now();
    this.tick();
  },
  clear() { this.b = null; this.tick(); },
  // 지금 보일 상태: 값이 없거나 OFF 면 null. 받은 뒤 5초 넘게 새 값이 없으면 OFFLINE(서버와 같은 규칙)
  cur() {
    const b = this.b;
    if (!b || b.state === "OFF" || this.sel !== camSel.id || player.mode !== "live" || livePause.on) return null;   // 정지 중: 옛 화면 위에 남기지 않음
    if (b.state === "OFFLINE" || (b.age_ms || 0) + (performance.now() - this.at) > BREATH_STALE_MS) return { state: "OFFLINE", since: b.since };
    return b;
  },
  tick() {
    const c = this.cur(), panel = $("breath-panel"), adm = role.admin;
    if (!adm && this.drawing) { this.stopDraw(); return; }   // 손님은 영역을 그리지 않는다(stopDraw 가 다시 tick)
    panel.hidden = !c;
    const folded = this.fold && !this.drawing;   // 그리는 중에는 "그리기 취소" 버튼이 보이게 편다
    panel.classList.toggle("folded", folded);
    // 손님은 설정을 바꾸지 못하므로 "호흡 설정"이 아니라 "호흡 표시"(점 표시는 이 기기에만 저장되는 화면 표시)
    const name = adm ? "호흡 설정" : "호흡 표시";
    setText($("breath-fold"), folded ? name : `${name} 닫기`);
    $("breath-fold").setAttribute("aria-expanded", String(!folded));
    // 확인 문구: 펼쳤을 때, 또는 점 표시가 켜져 있고 측정 중이면 접혀 있어도
    $("breath-check").hidden = !c || !(!folded || (this.show && c.state === "MEASURING"));
    // 그리는 중에는 같은 버튼이 "그리기 취소"(터치에는 Esc 가 없음)
    const roi = this.roiBtns(adm);
    if (roi) {
      roi.hidden = !c;
      setText(roi, this.drawing ? "그리기 취소" : "영역 그리기");
      $("breath-roi-clear").hidden = !c || !!this.drawing;
    }
    $("breath-show").setAttribute("aria-pressed", String(this.show));
    const redraw = c && !this.drawing ? roiRedrawText(lastState) : "";
    $("breath-redraw").hidden = !redraw;
    if (redraw) setText($("breath-redraw"), redraw);
    if (!c && this.drawing) this.stopDraw();
    // 왼쪽 위 배지: 숫자는 MEASURING 일 때만. 숫자가 있으면 "참고용, 의료기기 아님"을 바로 아래에 늘 보인다
    const num = !!c && c.state === "MEASURING" && typeof c.bpm === "number";
    $("breath-badge").hidden = !c;
    $("breath-ref").hidden = !c;   // "참고용, 의료기기 아님"은 배지가 있으면 늘
    const why = c && c.state === "NO_SIGNAL" && Object.prototype.hasOwnProperty.call(BREATH_NO_SIGNAL, c.reason) ? BREATH_NO_SIGNAL[c.reason]
      : c && c.state === "MOVING" && c.reason === "settling" ? BREATH_SETTLING : null;
    // 첫 줄: 호흡수. 측정 중이면 지금 값, 아니면 지난 값을 회색·작게 잰 시점과 함께(화면 읽기에는 "지난 값"), 잰 값이 없으면 "— 회/분"
    const extra = performance.now() - this.at;
    const old = c && !num ? breathLast(c.last, extra) : null;
    const rate = num ? `호흡 추정 ${Math.round(c.bpm)}회/분` : old ? old.text : "호흡 추정 — 회/분";
    // 시험 설정(breath_tune)으로 잰 숫자면 "시험 설정"을 둘째 줄에(지난 값이면 그 값을 잰 때의 것. 손님 화면도 같음). "참고용"은 늘
    const tuned = num ? c.tuned === true : !!old && old.tuned;
    // 둘째 줄: 상태(+ 준비 남은 시간) + 숫자가 없을 때 지난 시간(서버가 받은 시각 기준. 끊김이면 끊김 문구가 먼저).
    // 첫 줄에 지난 값이 있으면 "마지막 측정"은 겹치므로 빼고 "마지막 움직임"만.
    // 준비 남은 시간: 받은 값에서 그 뒤 지난 시간을 빼 1초마다 줄인다(새 이벤트가 오면 그 값에 맞춤, 다시 시작하면 늘어남).
    // 0이 되었거나 reason 이 confirming 이면 "호흡 신호 확인 중". 결과를 약속하는 문구는 쓰지 않는다.
    // 초·지난 시간은 aria-hidden 칸에 따로 두어 화면 읽기 프로그램은 상태가 바뀔 때만 읽는다
    let main = num ? BREATH_TEXT.MEASURING : why || (c && BREATH_TEXT[c.state]) || "", left = "";
    if (c && c.state === "WARMUP") {
      const rest = typeof c.warmup_left_s === "number"
        ? Math.ceil(c.warmup_left_s - ((c.age_ms || 0) + (performance.now() - this.at)) / 1000) : null;
      if (c.reason === "confirming" || (rest !== null && rest <= 0)) main = "호흡 신호 확인 중";
      else if (rest !== null) left = ` · 약 ${rest}초`;
    }
    const ago = c && !num && !(old && c.since?.kind === "measured") ? breathAgo(c.since, extra) : "";
    if (c) {
      setText($("breath-rate-text"), rate); setText($("breath-rate-sr"), old ? "지난 값: " : "");
      $("breath-rate").classList.toggle("old", !!old);
      setText($("breath-text"), main); setText($("breath-left"), left); setText($("breath-ago"), ago ? ` · ${ago}` : "");
      setText($("breath-note"), ` · 참고용${tuned ? " · 시험 설정" : ""}`);
    }
    // 움직이는 그림(그리는 중, 측정 중의 궤적·화살표)만 매 프레임 그린다. 영역·제자리 점은 이 tick(0.25초)마다 한 번
    const moving = !!c && c.state === "MEASURING" && (!!c.tracks || (Array.isArray(c.vectors) && c.vectors.length > 0));
    this.anim = !!c && (!!this.drawing || (this.show && moving));
    const still = !!c && this.show && c.state !== "OFFLINE"
      && (Array.isArray(c.points) && c.points.length || Array.isArray(c.watch) && c.watch.length || !!this.roiNow(c));
    if (this.anim) { if (!this.raf) this.raf = requestAnimationFrame(() => this.frame()); }
    else if (still) this.frame();
    else this.wipe();
    $("breath-wave-row").hidden = !(c && c.state === "MEASURING" && c.wave && c.wave.v?.length);
  },
  wipe() {
    if (this.raf) { cancelAnimationFrame(this.raf); this.raf = 0; }
    const l = $("breath-layer"); l.getContext("2d").clearRect(0, 0, l.width, l.height);
  },
  // 보는 영상 상자: 가운데(화면 px)와 frameToView 에 줄 크기. 모르면 null
  geo() {
    const vw = video.videoWidth, vh = video.videoHeight;
    if (!vw || !vh) return null;
    const base = { vw, vh, rot: viewRot.rot, fx: viewRot.fx, fy: viewRot.fy };
    if (nat.cur()) {   // 행렬 회전: 보이는 상자·프레임을 돌리기 전 값으로(viewGeom)
      const W0 = video.offsetWidth, H0 = video.offsetHeight, r = video.getBoundingClientRect();
      if (!W0 || !H0) return null;
      return { ...viewGeom(W0, H0, vw, vh), cx: r.left + r.width / 2, cy: r.top + r.height / 2 };
    }
    if (canvasView.on && canvasView.draws > 0 && canvasView.el) {   // 90°·270° 전체 보기: 돌린 그림을 담은 canvas
      const r = canvasView.el.getBoundingClientRect();
      return { ...base, cx: r.left + r.width / 2, cy: r.top + r.height / 2, W: r.height, H: r.width };
    }
    const W = video.offsetWidth, H = video.offsetHeight, r = video.getBoundingClientRect();
    if (!W || !H) return null;
    return { ...base, cx: r.left + r.width / 2, cy: r.top + r.height / 2, W, H };
  },
  viewRect() {   // 분석 영상이 보는 영상 안의 어디인지 [x,y,w,h](0~1 기준, 밖으로 나갈 수 있음)
    const r = lastState?.camera?.breath_view?.[player.liveQ];
    return Array.isArray(r) && r.length === 4 && r.every((v) => typeof v === "number") && r[2] > 0 && r[3] > 0 ? r : [0, 0, 1, 1];
  },
  // 분석 좌표 → 틀(player) 안 px. 보는 영상에서 잘린 곳이면 null
  toPx(x, y, g, pr) {
    const v = this.viewRect(), sx = v[0] + x * v[2], sy = v[1] + y * v[3];
    if (sx < 0 || sx > 1 || sy < 0 || sy > 1) return null;
    const d = frameToView(sx, sy, g);
    return { x: g.cx + d.dx - pr.left, y: g.cy + d.dy - pr.top };
  },
  // 분석 좌표 → 틀 안 px(잘림 검사 없음). 궤적처럼 점에서 조금 벗어난 자리용
  toPxRaw(x, y, g, pr) {
    const v = this.viewRect(), d = frameToView(v[0] + x * v[2], v[1] + y * v[3], g);
    return { x: g.cx + d.dx - pr.left, y: g.cy + d.dy - pr.top };
  },
  // 지금 보일 측정 영역: 저장한 직후에는 앱이 새 영역을 알려 줄 때까지(최대 8초) 저장한 값을 보인다
  roiNow(c) {
    const l = this.roiLocal;
    if (l && performance.now() - l.t < BREATH_ROI_HOLD_MS) {
      if (!("roi" in c) || JSON.stringify(c.roi) !== JSON.stringify(l.roi)) return l.roi;
    }
    this.roiLocal = null;
    return Array.isArray(c.roi) ? c.roi : null;
  },
  // 궤적(tracks, MEASURING): 점마다 최근 3초의 실제 변위를 꼬리로(오래될수록 흐리게), 보이는 프레임 시각의 자리에 밝은 점.
  // 모든 점에 같은 배율(gain). 보이는 시각의 표본이 없으면 그 점은 제자리 점만. 놓친 표본(null)에서는 선을 끊는다.
  // 앞으로의 표본(보이는 시각보다 뒤)은 그리지 않고, 예측하거나 반복해 잇지 않는다. 그린 점이 하나라도 있으면 true
  drawTracks(x, c, g, pr) {
    const t = c.tracks, dt = (t.dt_ms || 200) / 1000, lag = this.lagOf(t);
    let maxD = 0;
    for (const xy of t.xy) for (let s = 0; s + 1 < xy.length; s += 2) if (xy[s] !== null) maxD = Math.max(maxD, Math.hypot(xy[s], xy[s + 1]));
    const o = this.toPxRaw(0.5, 0.5, g, pr), ex = this.toPxRaw(0.51, 0.5, g, pr), ey = this.toPxRaw(0.5, 0.51, g, pr);
    const ppu = (Math.hypot(ex.x - o.x, ex.y - o.y) + Math.hypot(ey.x - o.x, ey.y - o.y)) / 0.02;   // 분석 좌표 1 = 화면 px
    const N = maxD > 0 && ppu > 0 ? breathNiceGain(BREATH_TRACK_PX / (maxD * ppu)) : 1;
    this.gain = N;
    let any = false;
    t.idx.forEach((pi, j) => {
      const pt = c.points[pi], xy = t.xy[j];
      const p0 = pt && this.toPx(pt[0], pt[1], g, pr);
      if (!p0) return;
      const n = xy.length / 2, i = n - 1 + lag / dt;
      const at = (s) => (s < 0 || s >= n || xy[2 * s] === null ? null : this.toPxRaw(pt[0] + xy[2 * s] * N, pt[1] + xy[2 * s + 1] * N, g, pr));
      let cur = null;
      if (n && i >= -0.5 && i <= n - 0.5) {
        const k = Math.min(n - 1, Math.max(0, i)), a = Math.floor(k), f = k - a, A = at(a), B = at(a + 1);
        cur = A && (f < 1e-6 || a + 1 >= n) ? A : A && B ? { x: A.x + (B.x - A.x) * f, y: A.y + (B.y - A.y) * f } : null;
        if (cur) {
          x.lineWidth = 1.5;
          for (let s = 1; s <= a; s++) {   // 꼬리: 보이는 시각까지의 표본만
            const P = at(s - 1), Q = at(s);
            if (!P || !Q) continue;   // 놓친 표본: 끊는다
            x.strokeStyle = `rgba(255,210,90,${(0.12 + 0.6 * (s / Math.max(1, a))).toFixed(2)})`;
            x.beginPath(); x.moveTo(P.x, P.y); x.lineTo(Q.x, Q.y); x.stroke();
          }
          if (f > 1e-6 && B) { x.strokeStyle = "rgba(255,210,90,.75)"; x.beginPath(); x.moveTo(A.x, A.y); x.lineTo(cur.x, cur.y); x.stroke(); }
        }
      }
      if (cur) {
        any = true;
        x.fillStyle = "#fff"; x.strokeStyle = "#ffd25a"; x.lineWidth = 1.5;
        x.beginPath(); x.arc(cur.x, cur.y, 3, 0, Math.PI * 2); x.fill(); x.stroke();
      } else {
        x.fillStyle = "rgba(255,255,255,.7)"; x.beginPath(); x.arc(p0.x, p0.y, 2, 0, Math.PI * 2); x.fill();
      }
    });
    return any;
  },
  // 작은 글자 줄들(어두운 바탕). 자리 후보를 차례로 보고, 틀 안이면서 왼쪽 위 배지·호흡 패널·영상 버튼을 가리지 않는 첫 자리에 둔다
  labels(x, lines, cands, pr) {
    x.font = "11px system-ui, sans-serif";
    const w = Math.max(...lines.map((t) => x.measureText(t).width)) + 8, h = 16 * lines.length;
    if (!this.obs || performance.now() - this.obs.t > 250) {   // 가릴 것들의 자리(0.25초마다 다시 잼, 매 프레임 레이아웃을 읽지 않게)
      this.obs = { t: performance.now(), r: ["#det-badges", "#breath-badge", "#breath-panel", ".vbtn", "#label", "#quality", "#unmute"]
        .flatMap((s) => [...playerEl.querySelectorAll(s)]).filter((e) => !e.hidden && e.offsetParent).map((e) => e.getBoundingClientRect())
        .filter((r) => r.width && r.height).map((r) => [r.left - pr.left, r.top - pr.top, r.right - pr.left, r.bottom - pr.top]) };
    }
    const obs = this.obs.r;
    // 후보 {x, y} 또는 {r, y}(r: 오른쪽 끝). 안 가리는 첫 자리, 없으면 가장 적게 가리는 자리
    const fit = (p) => [Math.max(2, Math.min(p.r !== undefined ? p.r - w : p.x, pr.width - w - 2)), Math.max(2, Math.min(p.y, pr.height - h - 2))];
    const hid = ([lx, ly]) => obs.reduce((s, o) => s + Math.max(0, Math.min(lx + w, o[2]) - Math.max(lx, o[0])) * Math.max(0, Math.min(ly + h, o[3]) - Math.max(ly, o[1])), 0);
    const at = cands.map(fit).map((p) => [p, hid(p)]).reduce((m, q) => (q[1] < m[1] ? q : m))[0];
    lines.forEach((t, i) => {
      x.fillStyle = "rgba(0,0,0,.55)"; x.fillRect(at[0], at[1] + 16 * i, w, 16);
      x.fillStyle = "#fff"; x.fillText(t, at[0] + 4, at[1] + 16 * i + 12);
    });
  },
  // 화면 점 → 분석 좌표(0~1로 자름). 영역 그리기용
  fromScreen(cx, cy, g) {
    const a = (-g.rot * Math.PI) / 180, x0 = (cx - g.cx) * g.fx, y0 = (cy - g.cy) * g.fy;
    const lx = x0 * Math.cos(a) - y0 * Math.sin(a), ly = x0 * Math.sin(a) + y0 * Math.cos(a);
    const s = Math.min(g.W / g.vw, g.H / g.vh), v = this.viewRect();
    const sx = lx / (g.vw * s) + 0.5, sy = ly / (g.vh * s) + 0.5;
    const clip = (t) => Math.min(1, Math.max(0, t));
    return { x: clip((sx - v[0]) / v[2]), y: clip((sy - v[1]) / v[3]) };
  },
  // 표본 묶음(wave·tracks: end_ts_ms, end_media_us(_hq))의 끝에서 지금 보이는 프레임까지 지난 초(+면 끝보다 뒤)
  lagOf(s) {
    const c = this.cur();
    const t0 = typeof diag.info.tsStart === "number" ? diag.info.tsStart : 0;
    // 저화질·고화질 실시간은 시각 기준점이 달라(스트림마다 첫 키프레임이 0) 보는 화질의 값을 쓴다
    const media = player.liveQ === "hq" ? s.end_media_us_hq : s.end_media_us;
    if (typeof media === "number" && video.readyState >= 2) {
      this.sync = "media";
      return video.currentTime + t0 - media / 1e6;
    }
    this.sync = "estimate";
    const b = video.buffered, ahead = b.length ? Math.max(0, b.end(b.length - 1) - video.currentTime) : 0;
    const camNow = c.ts_ms + (c.age_ms || 0) + (performance.now() - this.at);
    return (camNow - s.end_ts_ms) / 1000 - ahead - BREATH_PIPE_S;
  },
  // 지금 보이는 프레임 시각의 물결 값(-1~1). 시각을 맞출 수 없으면 null
  waveAt() {
    const c = this.cur(), w = c && c.wave;
    if (!w || !Array.isArray(w.v) || !w.v.length) return null;
    const n = w.v.length, dt = (w.dt_ms || 100) / 1000;
    const lagS = this.lagOf(w);   // wave 끝에서 지금 보이는 프레임까지
    const i = n - 1 + lagS / dt;
    this.offS = i < 0 ? i * dt : i > n - 1 ? (i - n + 1) * dt : 0;   // 물결 범위 밖으로 어긋난 정도(초)
    if (i < -0.5 || i > n - 0.5) return null;   // 표본 반 칸(0.05초) 넘게 범위 밖: 그 시각의 표본이 없음
    const k = Math.min(n - 1, Math.max(0, i)), a = Math.floor(k), f = k - a;
    this.idx = k;
    return w.v[a] + (w.v[Math.min(n - 1, a + 1)] - w.v[a]) * f;
  },
  frame() {
    this.raf = 0;
    const tNow = performance.now();
    if (this.anim && tNow - (this.lastDraw || 0) < BREATH_FRAME_MS) {   // 움직이는 그림도 초당 30번까지만(보는 스마트폰 부담)
      this.raf = requestAnimationFrame(() => this.frame());
      return;
    }
    this.lastDraw = tNow;
    const c = this.cur(), l = $("breath-layer"), pr = playerEl.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
    const W = Math.round(pr.width * dpr), H = Math.round(pr.height * dpr);
    if (l.width !== W) l.width = W;
    if (l.height !== H) l.height = H;
    const x = l.getContext("2d");
    x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, W, H); x.scale(dpr, dpr);
    const g = this.geo();
    // 영상이 멈췄거나 아직 첫 프레임 전이면 그리지 않는다(멈춘 화면 위에 움직이는 표시를 두지 않음)
    const live = c && g && liveBeat.watch && liveBeat.watch.state() === "ok";
    if (live && this.drawing && this.drawing.b) {   // 그리는 중인 영역
      const d = this.drawing;
      x.strokeStyle = "#ffd25a"; x.lineWidth = 2; x.setLineDash([6, 4]);
      x.strokeRect(Math.min(d.a.x, d.b.x) - pr.left, Math.min(d.a.y, d.b.y) - pr.top, Math.abs(d.b.x - d.a.x), Math.abs(d.b.y - d.a.y));
    }
    let labelAt = null;   // 글자("측정 영역", 확대 배율) 자리 후보. 점·궤적을 다 그린 뒤 맨 위에 쓴다
    if (live && this.show && !this.drawing && c.state !== "OFFLINE") {
      // 측정 영역(roi): 얇은 점선과 "측정 영역". 상태와 관계없이(앱이 알려 준 값, 저장 직후에는 저장한 값)
      const roi = this.roiNow(c);
      if (roi) {
        const [rx, ry, rw, rh] = roi;
        const q = [[rx, ry], [rx + rw, ry], [rx + rw, ry + rh], [rx, ry + rh]].map(([a, b]) => this.toPxRaw(a, b, g, pr));
        x.strokeStyle = "rgba(255,255,255,.85)"; x.lineWidth = 1; x.setLineDash([3, 3]);
        x.beginPath(); q.forEach((p, i) => (i ? x.lineTo(p.x, p.y) : x.moveTo(p.x, p.y))); x.closePath(); x.stroke();
        x.setLineDash([]);
        // 글자 자리 후보: 영역 안 왼쪽 위 → 안 왼쪽 아래 → 영역 바로 위 → 바로 아래(화면 기준)
        const xs = q.map((p) => p.x), ys = q.map((p) => p.y), L = Math.min(...xs), R = Math.max(...xs), T = Math.min(...ys), B = Math.max(...ys);
        labelAt = [{ x: L + 3, y: T + 3 }, { r: R - 3, y: T + 3 }, { x: L + 3, y: B - 37 }, { r: R - 3, y: B - 37 },
                   { x: L + 3, y: (T + B) / 2 - 16 }, { x: L, y: T - 36 }, { x: L, y: B + 3 }];
      }
      // 따라가는 점(watch): 작고 흐린 회색 점, 제자리에만
      if (c.state !== "MEASURING" && Array.isArray(c.watch)) {
        x.fillStyle = "rgba(190,190,190,.55)";
        for (const w of c.watch) {
          const p = this.toPx(w[0], w[1], g, pr);
          if (p) { x.beginPath(); x.arc(p.x, p.y, 1.6, 0, Math.PI * 2); x.fill(); }
        }
      }
    }
    if (live && this.show && !this.drawing && c.state !== "OFFLINE") {
      if (Array.isArray(c.region)) {   // 영역: 네 모서리를 이어 그린다(돌리면 사각형도 돈다)
        const [rx, ry, rw, rh] = c.region;
        const q = [[rx, ry], [rx + rw, ry], [rx + rw, ry + rh], [rx, ry + rh]].map(([a, b]) => this.toPx(a, b, g, pr));
        if (q.every(Boolean)) {
          x.strokeStyle = "rgba(255,255,255,.8)"; x.lineWidth = 1.5; x.setLineDash([5, 4]);
          x.beginPath(); q.forEach((p, i) => (i ? x.lineTo(p.x, p.y) : x.moveTo(p.x, p.y))); x.closePath(); x.stroke();
        }
      }
      x.setLineDash([]);
      if (c.state === "MEASURING" && c.tracks && Array.isArray(c.tracks.idx)) {   // 실제 궤적(새 앱): 화살표·물결 점 대신
        const ok = this.drawTracks(x, c, g, pr);
        this.stat[ok ? "ok" : "miss"]++;
        const tracked = new Set(c.tracks.idx);
        c.points.forEach((pt, i) => {   // 궤적이 없는 점은 제자리 점
          if (tracked.has(i)) return;
          const p = this.toPx(pt[0], pt[1], g, pr);
          if (p) { x.fillStyle = "rgba(255,255,255,.7)"; x.beginPath(); x.arc(p.x, p.y, 2, 0, Math.PI * 2); x.fill(); }
        });
        const gainText = `움직임 약 ${this.gain}배 확대`;
        if (labelAt) this.labels(x, ["측정 영역", gainText], labelAt, pr);
        else {   // 영역이 없으면 점들의 위·아래
          const ps = c.points.map((pt) => this.toPx(pt[0], pt[1], g, pr)).filter(Boolean);
          if (ps.length) {
            const L = Math.min(...ps.map((p) => p.x)), R = Math.max(...ps.map((p) => p.x));
            const T = Math.min(...ps.map((p) => p.y)), B = Math.max(...ps.map((p) => p.y));
            this.labels(x, [gainText], [{ x: L, y: T - 24 }, { r: R, y: T - 24 }, { x: L, y: B + 8 }, { r: R, y: B + 8 },
                                        { x: L, y: (T + B) / 2 - 8 }], pr);
          }
        }
        labelAt = null;
        this.drawWave(c);
        if (this.anim) this.raf = requestAnimationFrame(() => this.frame());
        return;
      }
      const m = c.state === "MEASURING" ? this.waveAt() : null;
      // 보이는 시각의 표본이 없으면 화살표·움직이는 점을 그리지 않는다(점만 제자리에)
      const want = c.state === "MEASURING" && Array.isArray(c.vectors) && c.vectors.length > 0 && !!c.wave;
      if (want) this.stat[m !== null ? "ok" : "miss"]++;
      const vec = want && m !== null ? c.vectors : [];
      c.points.forEach((pt, i) => {
        const p = this.toPx(pt[0], pt[1], g, pr);
        if (!p) return;
        const v = vec[i];
        if (v) {   // 오르내림(확대 표시): 화살표는 움직이는 방향과 크기, 점은 물결에 맞춰 그 위를 오간다
          const e = this.toPx(Math.min(1, Math.max(0, pt[0] + v[0] * 0.05)), Math.min(1, Math.max(0, pt[1] + v[1] * 0.05)), g, pr);
          if (e) {
            const dx = e.x - p.x, dy = e.y - p.y, len = Math.hypot(dx, dy) || 1;
            const k = (BREATH_ARROW_PX * Math.hypot(v[0], v[1])) / len, ux = dx * k, uy = dy * k;
            x.strokeStyle = "rgba(255,210,90,.55)"; x.lineWidth = 2;
            x.beginPath(); x.moveTo(p.x - ux, p.y - uy); x.lineTo(p.x + ux, p.y + uy); x.stroke();
            const hx = p.x + ux, hy = p.y + uy, an = Math.atan2(uy, ux);
            x.beginPath(); x.moveTo(hx, hy);
            x.lineTo(hx - 6 * Math.cos(an - 0.5), hy - 6 * Math.sin(an - 0.5));
            x.lineTo(hx - 6 * Math.cos(an + 0.5), hy - 6 * Math.sin(an + 0.5)); x.closePath();
            x.fillStyle = "rgba(255,210,90,.75)"; x.fill();
            x.fillStyle = "#ffd25a"; x.beginPath(); x.arc(p.x + ux * m, p.y + uy * m, 3.5, 0, Math.PI * 2); x.fill();
            return;
          }
        }
        x.fillStyle = "#fff"; x.strokeStyle = "rgba(0,0,0,.6)"; x.lineWidth = 1;
        x.beginPath(); x.arc(p.x, p.y, 2.5, 0, Math.PI * 2); x.fill(); x.stroke();
      });
    }
    if (labelAt) this.labels(x, ["측정 영역"], labelAt, pr);
    this.drawWave(c);
    if (this.anim) this.raf = requestAnimationFrame(() => this.frame());
  },
  drawWave(c) {   // 작은 물결 그래프(최근 3초)와 지금 보이는 프레임 자리
    const cv = $("breath-wave"), w = c && c.state === "MEASURING" ? c.wave : null;
    const x = cv.getContext("2d"); x.clearRect(0, 0, cv.width, cv.height);
    if (!w || !w.v?.length) return;
    const n = w.v.length, H = cv.height, Wd = cv.width;
    x.strokeStyle = "#ffd25a"; x.lineWidth = 1.5; x.beginPath();
    w.v.forEach((v, i) => { const px = (i / Math.max(1, n - 1)) * (Wd - 2) + 1, py = H / 2 - v * (H / 2 - 2); i ? x.lineTo(px, py) : x.moveTo(px, py); });
    x.stroke();
    if (this.waveAt() === null) return;
    const px = (this.idx / Math.max(1, n - 1)) * (Wd - 2) + 1;   // 지금 보이는 프레임의 자리
    x.strokeStyle = "rgba(255,255,255,.8)"; x.lineWidth = 1;
    x.beginPath(); x.moveTo(px, 1); x.lineTo(px, H - 1); x.stroke();
  },
  // 웹 진단: 물결을 맞춘 비율만(호흡수·점·물결 값은 넣지 않음). 센 것이 없으면 보내지 않는다
  report(why) {
    const { ok, miss, t0 } = this.stat, n = ok + miss;
    this.stat = { ok: 0, miss: 0, t0: performance.now() };
    if (!n) return;
    const data = JSON.stringify({ stage: "breath", why, ua: navigator.userAgent.slice(0, 200),
      breath_sync: { ok_pct: Math.round((ok / n) * 1000) / 10, frames: n, secs: Math.round((performance.now() - t0) / 1000),
                     q: player.liveQ, src: this.sync } });
    const blob = new Blob([data], { type: "application/json" });
    if (!(navigator.sendBeacon && navigator.sendBeacon("/api/diag", blob))) {
      fetch("/api/diag", { method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "Content-Type": "application/json" }, body: data }).catch(() => {});
    }
  },
  toggleShow() {
    this.show = !this.show;
    try { localStorage.setItem("homecam.breathShow", this.show ? "1" : "0"); } catch (_) { /* 기억 못 해도 동작 */ }
    this.tick();
  },
  // 영역 그리기: 버튼을 누른 뒤 영상 위를 끌어 사각형을 정한다. 놓으면 공기계 설정 breath_roi 로 보낸다
  // "영역 그리기"·"영역 지우기" 버튼은 관리자일 때만 만들고, 손님이 되면 없앤다(손님 화면에는 버튼이 없음). 관리자면 그리기 버튼을 돌려준다
  roiBtns(on) {
    let a = $("breath-roi");
    if (!on) { if (a) { a.remove(); $("breath-roi-clear")?.remove(); } return null; }
    if (!a) {
      const mk = (id, text, fn) => {
        const b = Object.assign(document.createElement("button"), { type: "button", id, textContent: text });
        b.addEventListener("click", fn);
        return b;
      };
      a = mk("breath-roi", "영역 그리기", () => {
        if (this.drawing) { this.stopDraw(); focusPick.hint(""); } else this.startDraw();
      });
      const c = mk("breath-roi-clear", "영역 지우기", () => this.sendRoi(null));
      c.hidden = true;
      document.querySelector("#breath-panel .breath-btns").append(a, c);
    }
    return a;
  },
  startDraw() {
    if (!this.cur() || !role.admin) return;
    this.drawing = { a: null, b: null, id: null };   // id: 그리는 손가락(pointerId). 다른 손가락은 무시
    playerEl.classList.add("breath-draw");   // 그리는 중에는 touch-action: none(끌기를 스크롤로 가져가지 않게)
    // 침대 밖(방)을 넣으면 침대에 붙은 카메라가 흔들릴 때 방이 움직이는 것을 숨으로 잘못 볼 수 있다(합성 시험)
    focusPick.hint("가슴·배 둘레의 이불까지 넉넉히, 침대 밖(바닥·벽)은 빼고 그리세요");
    this.tick();
  },
  stopDraw() {
    this.drawing = null; playerEl.classList.remove("breath-draw");
    this.tick();
  },
  async sendRoi(roi) {
    const send = async () => {
      const cfg = await apiJson("/api/config");
      return apiJson("/api/config", { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: cfg.version, breath_roi: roi }) });
    };
    try {
      try { await send(); } catch (err) { if (err.status !== 409) throw err; await send(); }
      this.roiLocal = { roi: roi || null, t: performance.now() };   // 앱이 새 영역을 알려 주기 전에도 바로 보인다
      const small = roi && roi[2] * roi[3] < BREATH_ROI_SMALL;
      focusPick.hint(small ? "영역이 작아 측정이 안 될 수 있습니다. 침대 안에서 더 넓게 그리세요"
        : roi ? "측정 영역을 정했습니다. 다시 재기 시작합니다" : "측정 영역을 지웠습니다(화면 전체에서 고름)", small ? 5000 : 3000);
      pollState();
    } catch (err) {
      if (err.message !== "login") focusPick.hint(`바꾸지 못했습니다: ${err.code || err.message}`, 5000);
    }
  },
};
// 영역 그리기 입력. 한 손가락(처음 누른 pointerId)만 따른다. 끌기가 취소되거나(pointercancel) 너무 작으면
// 그리기 상태는 그대로 두고 시작점만 지워 바로 다시 그릴 수 있게 한다. 끝내려면 "그리기 취소"(또는 Esc)
playerEl.addEventListener("pointerdown", (e) => {
  const d = breathView.drawing;
  if (!d || e.target.closest("button")) return;
  e.preventDefault(); e.stopPropagation();
  if (d.id !== null) return;   // 두 번째 손가락
  d.id = e.pointerId;
  d.a = { x: e.clientX, y: e.clientY }; d.b = { ...d.a };
  try { playerEl.setPointerCapture(e.pointerId); } catch (_) { /* 이미 떨어진 손가락 */ }
}, true);
playerEl.addEventListener("pointermove", (e) => {
  const d = breathView.drawing;
  if (!d || e.pointerId !== d.id || !d.a) return;
  e.preventDefault();
  d.b = { x: e.clientX, y: e.clientY };
}, true);
const breathDrawReset = (e) => {
  const d = breathView.drawing;
  if (!d || e.pointerId !== d.id) return;
  d.a = d.b = null; d.id = null;
  focusPick.hint("그리기가 끊겼습니다. 다시 끌어 그리세요");
};
playerEl.addEventListener("pointercancel", breathDrawReset, true);
playerEl.addEventListener("pointerup", (e) => {
  const d = breathView.drawing;
  if (!d || e.pointerId !== d.id || !d.a) return;
  e.preventDefault(); e.stopPropagation();
  const a = d.a, g = breathView.geo();
  d.a = d.b = null; d.id = null;
  if (!g) return;
  const p = breathView.fromScreen(a.x, a.y, g), q = breathView.fromScreen(e.clientX, e.clientY, g);
  const r4 = (t) => Math.round(t * 10000) / 10000;
  const x0 = Math.min(p.x, q.x), y0 = Math.min(p.y, q.y), w = Math.abs(q.x - p.x), h = Math.abs(q.y - p.y);
  if (w < 0.05 || h < 0.05) { focusPick.hint("영역이 너무 작습니다. 손가락을 떼지 말고 더 크게 끌어 다시 그리세요"); return; }
  breathView.stopDraw(); focusPick.hint("");
  breathView.sendRoi([r4(x0), r4(y0), r4(Math.min(w, 1 - x0)), r4(Math.min(h, 1 - y0))]);
}, true);
playerEl.addEventListener("click", (e) => { if (breathView.drawing && !e.target.closest("button")) { e.preventDefault(); e.stopPropagation(); } }, true);
playerEl.addEventListener("dblclick", (e) => { if (breathView.drawing) { e.preventDefault(); e.stopPropagation(); } }, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && breathView.drawing) { breathView.stopDraw(); focusPick.hint(""); } });
$("breath-show").addEventListener("click", () => breathView.toggleShow());
$("breath-fold").addEventListener("click", () => {
  breathView.fold = !breathView.fold;
  try { localStorage.setItem("homecam.breathFold", breathView.fold ? "1" : "0"); } catch (_) { /* 기억 못 해도 동작 */ }
  breathView.tick();
});
setInterval(() => breathView.report("interval"), 10 * 60 * 1000);
document.addEventListener("visibilitychange", () => { if (document.hidden) breathView.report("leave"); });
// 시네마 뷰 높이 계산에 쓰는 위 막대·아래 탭 높이(영상이 그 사이에 다 보이게)
function measureTop() {
  const st = document.documentElement.style;
  st.setProperty("--top-h", `${document.querySelector("header.top").offsetHeight}px`);
  st.setProperty("--nav-h", `${document.querySelector("nav.tabs").offsetHeight}px`);
}
window.addEventListener("resize", measureTop);
measureTop();
try { if (localStorage.getItem("homecam.cinema") === "1") bigView.setCinema(true); } catch (_) { /* 기본값 */ }

// ---------------- 테마(theme.js) ----------------
// 이 기기에만 기억한다. 화면 회전과 달리 RPi에 보내지 않는다
if (window.homecamTheme) {
  $("theme").value = window.homecamTheme.get();
  $("theme").addEventListener("change", () => window.homecamTheme.set($("theme").value));
}
document.addEventListener("homecam-theme", () => timeline.draw());   // 타임라인은 CSS 변수로 그린 캔버스

// ---------------- 격자 보기(공기계 여러 대, 저화질 실시간 4칸까지) ----------------
// 칸마다 저화질 실시간을 따로 받는다. 조각 모아 받기(서버 agg)는 PC 측정에서 부하 차이가 없어 쓰지 않는다(0).
// RPi 실측에서 효과가 보이면 GRID_AGG_MS 만 바꾸면 된다(지연이 그만큼 늘 수 있음).
// 소리는 끈다. 칸을 누르면 그 공기계 한 대 보기로 간다. 격자·한 대 보기는 보는 기기마다 기억한다
const GRID_MAX = 4, GRID_AGG_MS = 0;
class LiveCell {
  constructor(cam) {
    this.cam = cam; this.gen = 0; this.abort = null; this.objUrl = null; this.retry = null;
    this.el = document.createElement("button");
    this.el.type = "button"; this.el.className = "cell";
    this.video = Object.assign(document.createElement("video"), { muted: true, playsInline: true, autoplay: true });
    this.video.disableRemotePlayback = true;
    for (const ev of ["loadedmetadata", "resize"]) this.video.addEventListener(ev, () => this.fit());   // 프레임 크기를 안 뒤 맞춤
    this.label = Object.assign(document.createElement("span"), { className: "cell-name" });
    this.dot = Object.assign(document.createElement("span"), { className: "beat" });
    this.dot.setAttribute("aria-hidden", "true");
    this.name = document.createElement("span");
    this.label.append(this.dot, this.name);
    // 감지 배지(작게, 칸 이름 밑). 글자는 칸 버튼의 aria-label 에 붙인다
    this.det = Object.assign(document.createElement("span"), { className: "cell-det", hidden: true });
    this.det.setAttribute("aria-hidden", "true");
    this.detM = Object.assign(document.createElement("span"), { className: "det-badge motion", textContent: "움직임", hidden: true });
    this.detS = Object.assign(document.createElement("span"), { className: "det-badge sound", textContent: "소리", hidden: true });
    // 배터리 낮음(낮을 때만, 관리자). 감지 배지 줄 끝에 붙인다
    this.bat = Object.assign(document.createElement("span"), { className: "bat-badge low", hidden: true });
    this.det.append(this.detM, this.detS, this.bat);
    // 칸마다 같은 규칙의 작은 점(녹화 중 = cams[].rec, 관리자에게만 있음). 글자는 칸 이름 뒤에 짧게 붙인다
    this.watch = new FrameWatch(this.video, () => { this.paint(); if (this.state === "ok" || this.state === "rec") beatDot(this.dot, this.state === "rec"); });
    this.state = "wait";
    this.msg = Object.assign(document.createElement("span"), { className: "cell-msg", textContent: "연결 중…" });
    this.el.append(this.video, this.label, this.det, this.msg);
    this.el.addEventListener("click", () => grid.pick(this.cam.id));
    this.update(cam);
  }
  update(cam) {
    this.cam = cam;
    this.paint();
    const r = cam.rot || 0;   // 화면 회전·반전(공기계별, RPi 저장)
    const flip = `${cam.flip_h === true ? -1 : 1},${cam.flip_v === true ? -1 : 1}`;
    if (r !== this.rot || flip !== this.flip) { this.rot = r; this.flip = flip; this.fit(); }
  }
  paint() {   // 칸 이름과 점: 녹화 중(관리자) · 실시간 · 영상 멈춤 · 끊김
    const w = this.watch.state(), s = w === "ok" && this.cam.rec === true ? "rec" : w;
    this.state = s;
    for (const c of ["ok", "rec", "stall", "wait"]) this.el.classList.toggle(c, c === s);
    const extra = this.cam.ok === false ? " (끊김)" : s === "stall" ? " · 영상 멈춤" : s === "rec" ? " · 녹화 중" : "";
    setText(this.name, `${this.cam.name}${extra}`);
    const m = this.cam.motion === true, so = this.cam.sound === true;
    const b = batteryInfo(this.cam), low = !!b && b.low;
    this.detM.hidden = !m; this.detS.hidden = !so; this.bat.hidden = !low; this.det.hidden = !(m || so || low);
    if (low) setText(this.bat, `배터리 ${this.cam.battery}%`);
    const det = [m && "움직임", so && "소리"].filter(Boolean).join("·");
    const al = `${this.cam.name} 크게 보기${det ? ` (${det} 감지)` : ""}${low ? ` (${b.text})` : ""}`;
    if (this.el.getAttribute("aria-label") !== al) this.el.setAttribute("aria-label", al);
  }
  fit() {   // 칸 가운데에 프레임 비율 그대로 가장 크게(fitSize), 돌리고 뒤집는다. 반전은 돌린 뒤 보이는 화면 기준(scale 이 rotate 앞)
    const v = this.video, r = this.rot || 0, flip = this.flip || "1,1";
    const tf = `${flip === "1,1" ? "" : `scale(${flip}) `}${r ? `rotate(${r}deg)` : ""}`.trim();
    const w = this.el.clientWidth, h = this.el.clientHeight;
    const f = fitSize(w, h, v.videoWidth, v.videoHeight, r);
    if (!f && r % 180 === 0) { v.style.cssText = tf ? `transform: ${tf}` : ""; return; }   // 크기 모름: 칸 크기 + object-fit
    if (!f && (!w || !h)) return;   // 아직 화면에 없음(붙인 뒤 다시 부름)
    const all = `translate(-50%, -50%)${tf ? ` ${tf}` : ""}`;
    const [bw, bh] = f ? [f.w, f.h] : [h, w];   // 프레임 크기를 모르면 칸의 가로세로를 바꾼 상자(object-fit 이 맞춤)
    v.style.cssText = `position:absolute; left:50%; top:50%; width:${bw}px; height:${bh}px; transform: ${all}`;
  }
  setMsg(t) { this.msg.textContent = t || ""; this.msg.hidden = !t; }
  stop() {
    this.gen++;
    this.watch.reset();
    clearTimeout(this.retry); this.retry = null;
    if (this.abort) { this.abort.abort(); this.abort = null; }
    if (this.objUrl) { URL.revokeObjectURL(this.objUrl); this.objUrl = null; }
    this.video.removeAttribute("src"); this.video.load();
  }
  again(msg) {
    this.stop(); this.setMsg(msg);
    this.retry = setTimeout(() => this.start(), 3000);
  }
  async start() {
    this.stop();
    if (livePause.on) { this.setMsg("영상 정지됨"); return; }   // 정지 중(격자 전체): 붙지 않는다
    const gen = this.gen, v = this.video;
    const MS = window.ManagedMediaSource || window.MediaSource;
    if (!MS) { this.setMsg("이 브라우저는 실시간 영상을 지원하지 않습니다"); return; }
    const ctl = new AbortController(); this.abort = ctl;
    let r;
    try {
      r = await fetch(`/api/live?q=lq&cam=${encodeURIComponent(this.cam.id)}${GRID_AGG_MS ? `&agg=${GRID_AGG_MS}` : ""}`,
                      { credentials: "same-origin", signal: ctl.signal });
    } catch (_) { if (gen === this.gen) this.again("연결할 수 없습니다. 다시 연결 중…"); return; }
    if (gen !== this.gen) { ctl.abort(); return; }
    if (r.status === 401) { location.replace("/login"); return; }
    if (r.status !== 200) { ctl.abort(); return this.again("영상이 없습니다. 다시 연결 중…"); }
    const mime = r.headers.get("X-Homecam-Mime") || "";
    if (!MS.isTypeSupported(mime)) { ctl.abort(); this.setMsg("재생할 수 없는 형식입니다"); return; }
    const ms = new MS();
    this.objUrl = URL.createObjectURL(ms);
    v.src = this.objUrl;
    await new Promise((res) => ms.addEventListener("sourceopen", res, { once: true }));
    if (gen !== this.gen) return;
    const sb = ms.addSourceBuffer(mime);
    sb.mode = "segments";
    const ranges = () => { try { return sb.buffered; } catch (_) { return v.buffered; } };
    const pending = [];
    let offsetSet = false, started = false;
    const target = 1.0 + GRID_AGG_MS / 1000;   // 모아 받는 만큼 버퍼를 더 둔다
    const pump = () => {
      if (gen !== this.gen || sb.updating || ms.readyState !== "open") return;
      const b = ranges();
      if (b.length) {
        const end = b.end(b.length - 1), ahead = end - v.currentTime;
        if (ahead > LIVE_JUMP_S || v.currentTime < b.start(0)) { v.currentTime = Math.max(b.start(0), end - target); v.playbackRate = 1; }
        else if (ahead > target + LIVE_FAST_OVER_S) v.playbackRate = 1.1;
        else if (ahead < target + 0.15) v.playbackRate = 1;
        if (v.currentTime - b.start(0) > 30) { sb.remove(b.start(0), v.currentTime - 10); return; }
      }
      if (!pending.length) return;
      if (!offsetSet) {   // 첫 조각을 0초 근처로(fmp4StartTime 설명)
        const head = concat(pending.splice(0));
        pending.push(head);
        const t = fmp4StartTime(head);
        if (t === undefined && head.byteLength < 4 * 1024 * 1024) return;
        offsetSet = true;
        if (typeof t === "number" && t > 0) { try { sb.timestampOffset = -t; } catch (_) { /* 그대로 */ } }
      }
      try { sb.appendBuffer(pending.length === 1 ? pending.shift() : concat(pending.splice(0))); }
      catch (_) { this.again("재생 오류. 다시 연결 중…"); }
    };
    sb.addEventListener("updateend", () => {
      const b = ranges();
      if (!started && b.length) {
        started = true;
        v.currentTime = Math.max(b.start(0), b.end(b.length - 1) - target);
        v.play().catch(() => {});
        this.setMsg("");
      }
      pump();
    });
    try {
      const reader = r.body.getReader();
      for (;;) {
        const { value, done } = await reader.read();
        if (done || gen !== this.gen) break;
        pending.push(value);
        if (pending.length > 200) break;
        pump();
      }
    } catch (_) { /* 끊김 */ }
    if (gen === this.gen) this.again("끊겼습니다. 다시 연결 중…");
  }
}

const grid = {
  on: false, cells: new Map(),
  clearDet() {   // 상태를 못 읽음: 칸의 감지 배지를 숨긴다
    for (const c of this.cells.values()) if (c.cam.motion || c.cam.sound || c.cam.battery != null) { c.cam = { ...c.cam, motion: false, sound: false, battery: null, plugged: null }; c.paint(); }
  },
  want() { try { return localStorage.getItem("homecam.grid") === "1"; } catch (_) { return false; } },
  remember(on) { try { localStorage.setItem("homecam.grid", on ? "1" : "0"); } catch (_) { /* 기억 못 해도 동작 */ } },
  // 상태를 읽을 때마다: 버튼 보이기, 기억한 격자 보기로 들어가기, 칸 이름·회전 맞추기
  sync(cams) {
    const many = cams.length > 1;
    $("grid-btn").hidden = !many;
    if (!many) { if (this.on) this.exit(); }
    else {
      if (!this.on && !this.asked && this.want() && !call.pc) this.enter();
      this.asked = true;
    }
    // 격자를 기억해 첫 실시간을 미뤘는데 격자로 들어가지 않았으면(공기계 1대 등) 이제 한 대 실시간을 붙인다
    if (this.pending) { this.pending = false; if (!this.on && !call.pc) player.live(); }
    if (this.on) this.layout(cams);
  },
  layout(cams) {
    const show = cams.slice(0, GRID_MAX);
    const box = $("grid");
    for (const [id, c] of this.cells) if (!show.some((x) => x.id === id)) { c.stop(); c.el.remove(); this.cells.delete(id); }
    for (const cam of show) {
      let c = this.cells.get(cam.id);
      if (!c) { c = new LiveCell(cam); this.cells.set(cam.id, c); box.append(c.el); c.fit(); c.start(); }
      else c.update(cam);
    }
    box.dataset.n = String(show.length);
    $("grid-more").hidden = cams.length <= GRID_MAX;
  },
  enter() {
    if (call.pc) return;
    this.on = true; this.remember(true);
    player.stopLive(); video.pause();
    player.mode = "grid";
    document.body.classList.add("grid-on");
    $("grid").hidden = false;
    $("grid-btn").textContent = "한 대 보기"; $("grid-btn").setAttribute("aria-pressed", "true");
    this.layout(camSel.list);
    livePause.render();
  },
  exit(keep) {
    this.on = false;
    if (!keep) this.remember(false);
    for (const c of this.cells.values()) { c.stop(); c.el.remove(); }
    this.cells.clear();
    document.body.classList.remove("grid-on");
    $("grid").hidden = true;
    $("grid-btn").textContent = "모두 보기"; $("grid-btn").setAttribute("aria-pressed", "false");
    livePause.render();
  },
  pick(id) {   // 칸을 누르면 그 공기계 한 대 보기
    this.exit();
    if (id === (camSel.id || camSel.list[0]?.id)) player.live(); else camSel.choose(id);
  },
  pause(hidden) {   // 화면을 숨기면 칸 영상을 끊고, 돌아오면 다시 붙는다(RPi 부하)
    for (const c of this.cells.values()) if (hidden) c.stop(); else c.start();
  },
};
$("grid-btn").addEventListener("click", () => { if (grid.on) { grid.exit(); player.live(); } else grid.enter(); });
window.addEventListener("resize", () => { for (const c of grid.cells.values()) c.fit(); fitAll(); });
liveBeat.init();
// 틀 크기가 바뀌거나(전체 보기, 시네마, 기기 회전, 화면 덮기) 프레임 크기가 바뀌면(화질 바꾸기, 재연결) 상자를 다시 맞춘다
if (window.ResizeObserver) {
  const ro = new ResizeObserver(fitAll);
  ro.observe(playerEl); ro.observe($("call"));
}
for (const v of [video, $("call-remote")]) {
  v.addEventListener("loadedmetadata", fitAll); v.addEventListener("resize", fitAll);
}
for (const ev of ["fullscreenchange", "webkitfullscreenchange", "orientationchange"]) window.addEventListener(ev, () => requestAnimationFrame(fitAll));

// 진짜 전체 화면(설정 탭, 손님은 보기 탭)·팝업 화면(PiP)
for (const id of ["real-full", "real-full-guest"]) {
  $(id).checked = nat.on;
  $(id).addEventListener("change", (e) => nat.setOn(e.target.checked));
}
video.addEventListener("loadedmetadata", () => nat.verify()); video.addEventListener("resize", () => nat.verify());
$("btn-pip").addEventListener("click", (e) => { e.stopPropagation(); pipCtl.toggle(); });
$("btn-pip").addEventListener("dblclick", (e) => e.stopPropagation());
video.addEventListener("enterpictureinpicture", () => {
  diag.add("pip-enter", { realfull: nat.cur() ? "matrix" : "css", rot: viewRot.rot, full: bigView.via || "none" });
  pipCtl.render();
});
video.addEventListener("leavepictureinpicture", () => {
  diag.add("pip-leave", { hidden: document.hidden });
  pipCtl.render();
  if (document.hidden && player.mode === "live" && !grid.on && !call.pc) player.stopLive();   // 가려진 채 PiP 를 닫으면 끊는다(돌아오면 다시 붙음)
});
// PiP 창·알림의 재생/일시 정지 버튼: 실시간이면 정지/재개(영상 받기를 실제로 끊고 다시 붙임), 녹화 재생이면 그대로
if (navigator.mediaSession && navigator.mediaSession.setActionHandler) {
  try {
    navigator.mediaSession.setActionHandler("pause", () => { if (player.mode === "live" && !grid.on) livePause.set(true); else video.pause(); });
    navigator.mediaSession.setActionHandler("play", () => {
      if (player.mode === "live" && !grid.on) livePause.set(false); else video.play().catch(() => {});
    });
  } catch (_) { /* 지원하지 않는 동작 */ }
}
nat.note();
// ---------------- 시작 ----------------
// 첫 화면이 가장 급하다. 타임라인·상태 요청보다 먼저 보낸다.
// 격자를 기억하고 있으면 한 대 실시간을 붙이지 않고, 상태를 읽은 뒤 grid.sync 가 격자나 한 대 실시간을 연다
// 진짜 전체 화면이면 회전이 연결에 들어가므로 보기 설정(회전)을 먼저 읽고 붙인다. 읽기 전에 붙이면 돌린 영상은 곧 다시 연결해야 한다.
// 0.8초 넘게 걸리면 기다리지 않는다(첫 화면이 가장 급함. 늦게 오면 nat.check 가 다시 붙인다)
async function liveWithView() {
  if (nat.want()) {
    const want = camSel.id;
    const j = await Promise.race([apiJson("/api/view").catch(() => null), new Promise((r) => setTimeout(() => r(null), 800))]);
    if (camSel.id !== want) return;   // 그사이 다른 공기계를 고름(그쪽 호출이 붙인다)
    if (call.pc || grid.on) return;   // 그사이 통화나 격자를 시작함
    if (j) viewRot.apply(j);
  }
  player.live();
}
if (grid.want()) grid.pending = true; else liveWithView();
timeline.ensure();
timeline.draw();
pollState();
const HIDE_WAIT_MS = 1500;
document.addEventListener("visibilitychange", () => {
  if (call.pc) return;   // 통화 중에는 실시간 영상을 다시 붙이지 않는다
  if (grid.on) return grid.pause(document.hidden);
  if (grid.pending) return;
  // 팝업 화면(PiP) 중에는 가려져도 끊지 않는다(그대로 보는 중). 돌아왔을 때 연결이 살아 있으면 다시 붙이지 않는다
  // 진짜 전체 화면에서 홈으로 나가면 브라우저가 가려짐을 먼저 알리고 PiP 를 뒤에 열 수 있어, 잠깐 기다렸다가 PiP 가 아니면 끊는다
  if (document.hidden && player.mode === "live") {
    const cut = () => { if (document.hidden && player.mode === "live" && !pipCtl.inPip()) player.stopLive(); };
    if (bigView.isReal()) setTimeout(cut, HIDE_WAIT_MS); else cut();
  }
  else if (!document.hidden && player.mode === "live") { if (!(pipCtl.inPip() && player.abort)) player.live(); }
});
call.refreshButton();
