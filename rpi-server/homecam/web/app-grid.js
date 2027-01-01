"use strict";
// 홈캠 웹 화면 12/13: 테마 연결, 격자 보기.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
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
// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("grid");   // 읽힘 표시(app-start.js 가 본다)
