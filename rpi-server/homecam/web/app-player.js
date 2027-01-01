"use strict";
// 홈캠 웹 화면 2/13: 플레이어, 동작 중 표시, 진짜 전체 화면, 팝업 화면(PiP).
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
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

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("player");   // 읽힘 표시(app-start.js 가 본다)
