"use strict";
// 홈캠 웹 화면 11/13: 호흡 추정 그래프(관리자만, 사용자 요청 2027-01-02).
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// 나눈 뒤 새로 더한 파일이다(나누기 전 app.js 에서 옮겨 온 코드 없음)
// ---------------- 호흡 추정 그래프 ----------------
// 공기계가 1초마다 보낸 호흡수를 시간 그래프로. 2시간까지는 1초 값 그대로, 긴 기간은 RPi 가 묶어서(가운데값·최소·최대·개수) 보낸다.
// RPi 가 최근 7일을 둔다(오늘은 RAM, 지난 6일은 SD). 전원이 갑자기 끊기면 오늘 것은 사라질 수 있다
// 참고용이다: 기준 범위 띠·기준선·초록색·소리·알림을 넣지 않는다. 빈 곳은 재지 못한 시간(숨이 멈춘 것이 아님)이라 선을 잇지 않는다
// 펼쳐 두고 보기 탭이 보일 때만 10초마다 읽는다. 글자는 모두 textContent
const BS_SPANS = [[600, "10분"], [7200, "2시간"], [43200, "12시간"], [86400, "24시간"], [604800, "7일"]];
const BS_POLL_MS = 10000;
const BS_GAP_MS = 30000;          // 점 사이가 이만큼 이상 비면 선을 끊는다. 묶은 기간은 빈 묶음이 하나라도 있으면 끊는다
const BS_SPAN_KEY = "homecam.breathSpan";
const BS_OPEN_KEY = "homecam.breathGraphOpen";
const BS_EMPTY = "이 기간에 잰 값이 없습니다. 호흡 측정 중일 때만 쌓입니다";
const BS_TICKS = { 600: 2 * 60000, 7200: 30 * 60000, 43200: 2 * 3600000, 86400: 4 * 3600000, 604800: 86400000 };

// 점 [시작 ms, 가운데값, 최소, 최대, 개수, 자릿수, 시험 설정 0·1] → 이어 그릴 조각들. 30초 이상(묶은 기간은 빈 묶음 하나 이상) 비거나,
// 사이에 경계(조건 바꿈)가 있거나, 시험 설정이 바뀌면 끊는다. 경계가 묶음 안에 있으면 그 묶음 앞에서 끊는다
// (경계 때 RPi 가 묶음을 닫아 같은 시작 시각의 묶음이 둘일 수 있음). 형식이 틀린 점은 뺀다
function bsSegments(points, marks, stepS) {
  const step = (stepS || 1) * 1000, gap = Math.max(BS_GAP_MS, step);
  const ok = (p) => Array.isArray(p) && p.length >= 7 && p.slice(0, 5).every((x) => typeof x === "number" && isFinite(x));
  const ps = (Array.isArray(points) ? points : []).filter(ok).sort((a, b) => a[0] - b[0]);
  const ms = (Array.isArray(marks) ? marks : []).filter((m) => typeof m === "number" && isFinite(m));
  const segs = [];
  let cur = null;
  for (const p of ps) {
    const prev = cur && cur[cur.length - 1];
    const cut = !prev || p[0] - (prev[0] + step) >= gap || prev[6] !== p[6]
      || ms.some((m) => m > prev[0] && m <= p[0] + step / 2);
    if (cut) { cur = []; segs.push(cur); }
    cur.push(p);
  }
  return segs;
}
// 세로 눈금: 값 범위를 5회/분 단위로 넓힌다(범위가 좁아도 최소 10회/분 폭)
function bsYRange(points) {
  const v = [];
  for (const p of points || []) if (Array.isArray(p) && typeof p[2] === "number" && typeof p[3] === "number") v.push(p[2], p[3]);
  if (!v.length) return [20, 40];
  let lo = Math.floor(Math.min(...v) / 5) * 5, hi = Math.ceil(Math.max(...v) / 5) * 5;
  if (hi - lo < 10) { const m = (lo + hi) / 2; lo = Math.floor((m - 5) / 5) * 5; hi = lo + 10; }
  return [Math.max(0, lo), hi];
}
function bsPointText(p) {
  const dp = p[5] === 2 ? 2 : 1, f = (x) => x.toFixed(dp);
  const range = p[4] > 1 ? ` (${f(p[2])}~${f(p[3])}, ${p[4]}번 잼)` : "";
  return `${fmtDay(p[0])} ${fmtTime(p[0])} · 호흡 추정 ${f(p[1])}회/분${range}${p[6] ? " · 시험 설정" : ""}`;
}

const breathGraph = {
  box: null, data: null, timer: 0, busy: false, sel: -1, camId: undefined, fullAt: 0,
  span: 7200,
  init() {
    this.box = $("bs-box");
    try {
      const s = Number(localStorage.getItem(BS_SPAN_KEY));
      if (BS_SPANS.some(([v]) => v === s)) this.span = s;
      this.box.open = localStorage.getItem(BS_OPEN_KEY) === "1";
    } catch (_) { /* 기본: 30분, 접힘 */ }
    const row = $("bs-spans");
    for (const [v, t] of BS_SPANS) {
      const b = Object.assign(document.createElement("button"), { type: "button", textContent: t });
      b.dataset.span = String(v);
      b.addEventListener("click", () => this.pick(v));
      row.append(b);
    }
    this.paintSpans();
    this.box.addEventListener("toggle", () => {
      try { localStorage.setItem(BS_OPEN_KEY, this.box.open ? "1" : "0"); } catch (_) { /* 기억 못 해도 동작 */ }
      this.kick();
    });
    $("bs-clear").addEventListener("click", () => this.clear());
    const cv = $("bs-canvas");
    const at = (e) => { const r = cv.getBoundingClientRect(); this.pickAt(e.clientX - r.left, r.width); };
    cv.addEventListener("pointerdown", at);
    cv.addEventListener("pointermove", (e) => { if (e.pointerType === "mouse" || e.buttons) at(e); });
    cv.addEventListener("keydown", (e) => {
      const n = this.pts().length;
      if (!n || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
      e.preventDefault();
      this.sel = this.sel < 0 ? n - 1 : Math.max(0, Math.min(n - 1, this.sel + (e.key === "ArrowLeft" ? -1 : 1)));
      this.draw();
    });
    addEventListener("resize", () => { if (this.live()) this.draw(); });
    document.addEventListener("visibilitychange", () => this.kick());
    document.querySelectorAll("nav.tabs button").forEach((b) => b.addEventListener("click", () => this.kick()));
    setInterval(() => { if (this.live() && camSel.id !== this.camId) this.kick(); }, 1000);   // 공기계를 바꾸면 바로 다시 읽음
  },
  live() {
    return !!this.box && this.box.open && role.admin && $("tab-view").classList.contains("on")
      && document.visibilityState === "visible";
  },
  kick() { clearTimeout(this.timer); this.timer = 0; if (this.live()) this.poll(); },
  pick(v) {
    this.span = v; this.sel = -1; this.data = null;
    try { localStorage.setItem(BS_SPAN_KEY, String(v)); } catch (_) { /* 기억 못 해도 동작 */ }
    this.paintSpans(); this.kick();
  },
  paintSpans() {
    $("bs-spans").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.span) === this.span)));
  },
  msg(t) { const m = $("bs-msg"); m.hidden = !t; m.textContent = t || ""; },
  pts() { return (this.data && Array.isArray(this.data.points)) ? this.data.points : []; },
  async poll() {
    clearTimeout(this.timer); this.timer = 0;
    if (!this.live()) return;
    const cam = camSel.id, span = this.span, old = this.data;
    // 1초 기간은 10초마다 새로 온 것만 받아 붙인다(2시간이면 통째로 약 0.3MB). 5분마다, 공기계·기간이 바뀌면 통째로
    const inc = old && old.step_s === 1 && old.span_s === span && cam === this.camId && Date.now() - this.fullAt < 300000;
    const since = inc ? Math.max(0, Math.floor((old.now_ms - 60000) / 1000) * 1000) : 0;   // 1분 겹쳐 받음(늦게 온 같은 초·경계). 서버는 초 단위로 자름
    try {
      const j = await apiJson(`/api/breath/series?span=${span}` + (inc ? `&since=${since}` : ""));
      if (span !== this.span) return;   // 기다리는 사이 기간을 바꿈(그쪽이 다시 읽음)
      if (cam !== this.camId) this.sel = -1;
      this.camId = cam;
      if (inc && j.since_ms === since && j.now_ms >= old.now_ms) {
        const lo = j.now_ms - span * 1000, keep = (t) => t >= lo && t < since;
        j.points = old.points.filter((p) => keep(p[0])).concat(j.points);
        j.marks = old.marks.filter(keep).concat(j.marks);
      } else {
        this.fullAt = Date.now();
        if (inc) { this.data = null; this.timer = setTimeout(() => this.poll(), 0); return; }   // 시계가 뒤로 감 등: 통째로 다시
      }
      this.data = j; this.msg("");
      this.draw();
    } catch (e) {
      if (e.message === "login") return;
      this.msg(e.status === 404 ? "이 RPi는 호흡 그래프를 아직 지원하지 않습니다" : e.message);
    }
    if (this.live()) this.timer = setTimeout(() => this.poll(), BS_POLL_MS);
  },
  async clear() {
    if (this.busy || !window.confirm("이 공기계의 호흡 그래프 기록을 지울까요? 되살릴 수 없습니다")) return;
    this.busy = true; $("bs-clear").disabled = true;
    try {
      await apiJson("/api/breath/series/clear", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      this.sel = -1; this.data = null; this.msg("");
    } catch (e) {
      if (e.message !== "login") this.msg(e.message);
    } finally {
      this.busy = false; $("bs-clear").disabled = false;
    }
    this.kick();
  },
  geom(w, h) {
    const d = this.data || {}, now = d.now_ms || Date.now(), span = (d.span_s || this.span) * 1000;
    const [ylo, yhi] = bsYRange(this.pts());
    const L = 34, R = 8, T = 12, B = 22;
    return { now, span, ylo, yhi, L, R, T, B,
      x: (t) => L + ((t - (now - span)) / span) * (w - L - R),
      y: (v) => T + (1 - (v - ylo) / (yhi - ylo)) * (h - T - B) };
  },
  pickAt(px, w) {
    const ps = this.pts();
    if (!ps.length) return;
    const g = this.geom(w, 1), step = ((this.data && this.data.step_s) || 1) * 1000;
    let best = -1, bd = Infinity;
    ps.forEach((p, i) => { const d = Math.abs(g.x(p[0] + step / 2) - px); if (d < bd) { bd = d; best = i; } });
    this.sel = bd <= Math.max(12, w * 0.03) ? best : -1;   // 1초 값이 빽빽하면 가장 가까운 점
    this.draw();
  },
  draw() {
    const cv = $("bs-canvas"), wrap = cv.parentElement;
    const w = Math.max(200, wrap.clientWidth), h = 180, dpr = Math.min(3, window.devicePixelRatio || 1);
    if (cv.width !== Math.round(w * dpr) || cv.height !== h * dpr) { cv.width = Math.round(w * dpr); cv.height = h * dpr; }
    cv.style.width = `${w}px`; cv.style.height = `${h}px`;
    const x = cv.getContext("2d");
    x.setTransform(dpr, 0, 0, dpr, 0, 0);
    x.clearRect(0, 0, w, h);
    const d = this.data || {}, ps = this.pts(), step = (d.step_s || 1) * 1000;
    const g = this.geom(w, h), ink = cssVar("--ink") || "#222", muted = cssVar("--muted") || "#888", line = cssVar("--line") || "#ccc";
    const tuned = cssVar("--sound") || "#7a5bb5";
    x.font = "11px system-ui, sans-serif"; x.lineWidth = 1;
    // 눈금: 세로(5회/분), 가로(기간별)
    x.fillStyle = muted; x.strokeStyle = line; x.textBaseline = "middle"; x.textAlign = "right";
    const ystep = g.yhi - g.ylo > 30 ? 10 : 5;
    for (let v = g.ylo; v <= g.yhi; v += ystep) {
      const yy = Math.round(g.y(v)) + 0.5;
      x.beginPath(); x.moveTo(g.L, yy); x.lineTo(w - g.R, yy); x.stroke();
      x.fillText(String(v), g.L - 4, yy);
    }
    x.textAlign = "center"; x.textBaseline = "alphabetic";
    const tk = BS_TICKS[g.span / 1000] || 5 * 60000;
    const off = new Date().getTimezoneOffset() * 60000;
    for (let t = Math.ceil((g.now - g.span - off) / tk) * tk + off; t <= g.now; t += tk) {
      const xx = g.x(t);
      if (xx < g.L + 14 || xx > w - g.R - 14) continue;
      x.fillText(tk >= 86400000 ? `${new Date(t).getMonth() + 1}/${new Date(t).getDate()}` : fmtTime(t, false), xx, h - 6);
    }
    // 경계(측정 조건을 바꾼 때): 회색 점선
    x.save(); x.setLineDash([3, 3]); x.strokeStyle = muted;
    for (const m of Array.isArray(d.marks) ? d.marks : []) {
      if (typeof m !== "number" || m < g.now - g.span) continue;
      const xx = Math.round(g.x(m)) + 0.5;
      x.beginPath(); x.moveTo(xx, g.T); x.lineTo(xx, h - g.B); x.stroke();
    }
    x.restore();
    // 묶음: 최소~최대는 옅은 세로선, 가운데값은 선(끊긴 곳은 잇지 않음). 시험 설정은 다른 색 점선
    for (const seg of bsSegments(ps, d.marks, d.step_s)) {
      const col = seg[0][6] ? tuned : ink;
      x.save(); x.globalAlpha = 0.28; x.strokeStyle = col;
      for (const p of seg) { const xx = g.x(p[0] + step / 2); x.beginPath(); x.moveTo(xx, g.y(p[2])); x.lineTo(xx, g.y(p[3])); x.stroke(); }
      x.restore();
      x.save(); x.strokeStyle = col; x.fillStyle = col; x.lineWidth = 1.6;
      if (seg[0][6]) x.setLineDash([5, 3]);
      if (seg.length === 1) {
        x.beginPath(); x.arc(g.x(seg[0][0] + step / 2), g.y(seg[0][1]), 2, 0, Math.PI * 2); x.fill();
      } else {
        x.beginPath();
        seg.forEach((p, i) => { const xx = g.x(p[0] + step / 2), yy = g.y(p[1]); if (i) x.lineTo(xx, yy); else x.moveTo(xx, yy); });
        x.stroke();
      }
      x.restore();
    }
    // 고른 점
    const p = ps[this.sel];
    if (p) {
      const xx = g.x(p[0] + step / 2);
      x.save(); x.strokeStyle = muted; x.beginPath(); x.moveTo(xx, g.T); x.lineTo(xx, h - g.B); x.stroke();
      x.fillStyle = p[6] ? tuned : ink; x.beginPath(); x.arc(xx, g.y(p[1]), 3.5, 0, Math.PI * 2); x.fill(); x.restore();
    }
    setText($("bs-tip"), p ? bsPointText(p) : ps.length ? "그래프를 누르면 그 때의 값이 보입니다" : "");
    $("bs-empty").hidden = ps.length > 0;
    setText($("bs-empty"), ps.length ? "" : BS_EMPTY);
    $("bs-legend-tuned").hidden = !ps.some((q) => q[6]);
    const last = ps[ps.length - 1];
    cv.setAttribute("aria-label", ps.length
      ? `호흡 추정 그래프, 최근 ${BS_SPANS.find(([v]) => v === this.span)[1]}. 마지막 ${bsPointText(last)}. 좌우 화살표로 점을 고릅니다`
      : `호흡 추정 그래프. ${BS_EMPTY}`);
  },
};
breathGraph.init();
(window.homecamParts = window.homecamParts || []).push("breathgraph");   // 읽힘 표시(app-start.js 가 본다)
