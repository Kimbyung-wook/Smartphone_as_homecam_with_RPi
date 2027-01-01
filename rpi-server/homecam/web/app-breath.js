"use strict";
// 홈캠 웹 화면 9/13: 호흡수 추정.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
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
// 호흡수 글자: 서버가 준 자릿수(1·2)까지. 없거나 다른 값(옛 앱)은 첫째 자리(없는 정밀도를 지어내지 않게)
const bpmDp = (dp) => (dp === 2 ? 2 : 1);
const bpmText = (bpm, dp) => bpm.toFixed(bpmDp(dp));
function breathLast(l, extraMs) {
  if (!l || typeof l.bpm !== "number" || !isFinite(l.bpm) || typeof l.ago_ms !== "number" || !(l.ago_ms >= 0)) return null;
  return { text: `호흡 추정 ${bpmText(l.bpm, l.dp)}회/분 (${agoText(l.ago_ms + Math.max(0, extraMs || 0))} 전)`, tuned: l.tuned === true };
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
    const rate = num ? `호흡 추정 ${bpmText(c.bpm, c.bpm_dp)}회/분` : old ? old.text : "호흡 추정 — 회/분";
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

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("breath");   // 읽힘 표시(app-start.js 가 본다)
