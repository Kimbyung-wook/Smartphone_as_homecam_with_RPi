"use strict";
// 홈캠 웹 화면 8/13: 크게 보기·화면 회전, canvas 전체 보기, 전체 보기 진단, 초점 고르기.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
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
// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("view");   // 읽힘 표시(app-start.js 가 본다)
