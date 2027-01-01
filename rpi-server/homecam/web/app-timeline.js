"use strict";
// 홈캠 웹 화면 3/12: 타임라인, 상단 상태, 감지 배지, 배터리, 상태 읽기(pollState).
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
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

// "이 구간의 이벤트"는 접어 둔다(기본 접힘). 펼침은 이 기기 브라우저에 기억한다(저장이 안 되면 접힘으로 시작).
// 접고 펴는 것은 details 한 곳이라 목록을 다시 그려도(시간대·공기계 바꿈) 그대로다. 시간줄·배지·재생은 목록과 따로 돈다
const EVENTS_OPEN_KEY = "homecam.eventsOpen";
(() => {
  const box = $("events-box");
  try { box.open = localStorage.getItem(EVENTS_OPEN_KEY) === "1"; } catch (_) { box.open = false; }
  box.addEventListener("toggle", () => {
    try { localStorage.setItem(EVENTS_OPEN_KEY, box.open ? "1" : "0"); } catch (_) { /* 기억 못 해도 동작 */ }
  });
})();
const EVENT_LIST_MAX = 30;
let lastListKey = "";
function renderEventList() {
  const all = timeline.visibleEvents(), evs = all.slice(0, EVENT_LIST_MAX);
  // 접혀 있어도 개수는 보인다. 목록은 최근 30건까지라 넘으면 그렇게 적는다
  setText($("event-count"), all.length > EVENT_LIST_MAX ? `${all.length}건(최근 ${EVENT_LIST_MAX}건만 보임)` : `${all.length}건`);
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

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("timeline");   // 읽힘 표시(app-start.js 가 본다)
