"use strict";
// 홈캠 웹 화면 10/12: 점 움직임 기록, 얼굴 잡힘 세기(둘 다 시험용, 관리자만).
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// 나눈 뒤 새로 더한 파일이다(나누기 전 app.js 에서 옮겨 온 코드 없음)
// ---------------- 점 움직임 기록(BRP-05, 시험용, 관리자만) ----------------
// 공기계가 점의 움직임을 메모리에 모으고(BRR-05), PC 브라우저가 파일로 받는다. 받으면 RPi 가 공기계의 기록을 지운다.
// 1분 세기: 사람이 센 숨 횟수를 기록 안에 표시(mark)로 넣는다. 어두운 방에서 아이를 보며 세므로 화면은 어둡게, 단추는 크게, 소리는 없음
// 센 횟수는 공기계 기록 파일에만 들어간다(이 화면·RPi 응답·로그에 두지 않음). 숫자는 보낸 뒤 칸에서 지운다
const REC_LENGTHS = [[120, "2분"], [300, "5분"], [600, "10분"]];
const REC_COUNT_S = 60;
const REC_MIN_LEFT_S = 65;     // 기록이 멈출 때까지 이만큼 남아야 1분 세기를 시작한다(상태를 2초마다 읽으므로 여유 5초)
const REC_LATE_MS = 1500;      // 1분이 끝난 때보다 이만큼 늦게 알아채면(탭이 가려짐 등) 그 구간은 기록에서 뺀다(count_cancel)
const REC_POLL_MS = 2000;      // 패널이 펼쳐져 있을 때만
const REC_STATE = { idle: "기록 없음", recording: "기록 중", ready: "받을 기록 있음" };
// 공기계 stop_reason(IFC-13): stop 멈춤 요청, max 최대 시간, full 크기 상한, error 기록 쪽 오류
const REC_STOP = { max: "정한 시간이 되어 멈춤", full: "기록이 가득 차서 멈춤", stop: "멈춤", error: "기록 중 문제가 생겨 멈춤" };
const REC_ERR = {
  breath_off: "호흡수 추정이 꺼져 있습니다. 켜고 저장한 뒤 기록하세요",
  busy: "이미 기록 중입니다", not_recording: "기록 중이 아닙니다", recording: "기록 중에는 받을 수 없습니다. 먼저 멈추세요",
  none: "받을 기록이 없습니다", download_busy: "다른 내려받기가 진행 중입니다", other_id: "기록이 바뀌어 지우지 않았습니다",
  no_count: "맞는 세기 구간이 없습니다", bad_mark: "보낸 값이 맞지 않습니다", cross_site: "이 화면에서 연 내려받기만 받습니다",
  not_found: "점 움직임 기록은 공기계 앱을 업데이트해야 쓸 수 있습니다",
};
// 파일은 PC 로 받는다. 손가락으로 쓰는 기기(스마트폰)에는 받는 단추 대신 안내(스마트폰에 파일이 남지 않게)
const recTouchOnly = () => matchMedia("(pointer: coarse)").matches && !matchMedia("(pointer: fine)").matches;
const recMin = (s) => (s >= 60 ? `${Math.floor(s / 60)}분${s % 60 ? ` ${Math.round(s % 60)}초` : ""}` : `${Math.round(s)}초`);

// 기록하기 전에 보일 지금 조합: 렌즈·줌, 측정 영역, 시험 설정. 조합마다 따로 기록해야 하므로 한 줄로 보인다(저장된 공기계 설정 기준)
function recCombo() {
  const c = settingsData || {};
  const parts = [];
  const l = (lensList || []).find((x) => x.id === c.lens_id);
  parts.push(`${l ? lensName(l) : c.lens_id ? c.lens_id : "기본 렌즈"} · 줌 ${c.zoom != null ? c.zoom : 1}배`);
  const r = c.breath_roi;
  parts.push(Array.isArray(r) && r.length === 4
    ? `측정 영역 직접 그림(가로 ${Math.round(r[2] * 100)}% · 세로 ${Math.round(r[3] * 100)}%)` : "측정 영역 화면 전체");
  const t = c.breath_tune && typeof c.breath_tune === "object" && !Array.isArray(c.breath_tune) ? c.breath_tune : {};
  const changed = Object.entries(t).filter(([k, v]) => !(k in tuneForm.defs) || tuneForm.defs[k] !== v);
  if (!changed.length) parts.push("시험 설정 기본값");
  else {
    const name = (k) => (TUNE.find((x) => x.k === k) || { name: k }).name;
    const val = (v) => (typeof v === "boolean" ? (v ? "켬" : "끔") : typeof v === "number" ? tuneNum(v) : String(v));
    parts.push(`시험 설정 ${changed.length}개(${changed.map(([k, v]) => `${name(k)} ${val(v)}`).join(", ")})`);
  }
  return parts.join(" · ");
}

const recPanel = {
  el: null, st: null, timer: 0, combo: "", busy: false, cam: null, got: null,
  // 설정 탭의 호흡 묶음 아래(접힘). 펼쳤을 때만 상태를 읽는다
  build(fs) {
    this.stop();
    const box = document.createElement("details"); box.className = "tune rec"; box.id = "breath-rec";
    const sum = document.createElement("summary"); sum.className = "field";
    const title = document.createElement("span"); title.textContent = "점 움직임 기록(시험용)";
    const badge = document.createElement("span"); badge.className = "tune-count"; badge.id = "rec-badge";
    sum.append(title, badge);
    const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
    const note = mk("p", "note warn", "참고용, 의료기기 아님. 호흡 측정을 고치려고 점의 움직임을 모으는 시험 기능입니다");
    const what = mk("p", "note", "기록은 공기계 메모리에만 있고 30분 뒤 저절로 지워집니다. PC 브라우저로 받은 뒤, 파일이 저장됐는지 확인하고 지우세요");
    const status = mk("p", "rec-status"); status.id = "rec-status"; status.setAttribute("aria-live", "polite");
    const combo = mk("p", "rec-combo"); combo.id = "rec-combo";
    const unsaved = mk("p", "note warn", "저장하지 않은 바뀐 값은 기록에 들어가지 않습니다. 먼저 저장하세요"); unsaved.id = "rec-unsaved"; unsaved.hidden = true;
    const changed = mk("p", "note warn", "기록하는 동안 설정이 바뀌었습니다. 이 기록은 한 조합의 기록으로 쓰지 마세요"); changed.id = "rec-changed"; changed.hidden = true;
    const btn = (id, text, fn) => { const b = Object.assign(mk("button", "", text), { type: "button", id }); b.addEventListener("click", fn); return b; };
    const len = document.createElement("select"); len.id = "rec-len"; len.setAttribute("aria-label", "기록 길이");
    for (const [s, t] of REC_LENGTHS) len.append(new Option(t, String(s)));
    len.value = "600";   // 기본 10분(사용자 안내와 같게)
    const row1 = mk("div", "tune-btns"); row1.id = "rec-start-row";
    row1.append(len, btn("rec-start", "기록 시작", () => this.askStart()));
    // 시작 확인: 지금 조합을 다시 보이고 "이 조합으로 시작"을 한 번 더 누르게 한다
    const ask = mk("div", "rec-ask"); ask.id = "rec-ask"; ask.hidden = true;
    const askText = mk("p", "rec-combo"); askText.id = "rec-ask-text";
    const askBtns = mk("div", "tune-btns");
    askBtns.append(btn("rec-go", "이 조합으로 시작", () => this.start()), btn("rec-no", "취소", () => { ask.hidden = true; this.paint(); }));
    ask.append(askText, askBtns);
    const row2 = mk("div", "tune-btns"); row2.id = "rec-run-row";
    row2.append(btn("rec-count", "1분 세기", () => recCount.open(this.cam)), btn("rec-stop", "기록 멈춤", () => this.act("stop")));
    const row3 = mk("div", "tune-btns"); row3.id = "rec-ready-row";
    const dl = Object.assign(mk("a", "rec-dl", "PC로 받기"), { id: "rec-dl", download: "" });
    dl.setAttribute("role", "button");
    // 받은 기록의 id 를 기억해 두고, 지우기는 그 id 로만 한다(BRX-03: 받기는 지우지 않음)
    dl.addEventListener("click", () => { this.got = this.st && this.st.id; this.paint(); });
    const touch = mk("p", "note", "PC 브라우저에서 받으세요(스마트폰에 파일이 남습니다)"); touch.id = "rec-touch";
    row3.append(dl, btn("rec-del", "기록 지우기", () => this.del()));
    const keep = mk("p", "note"); keep.id = "rec-keep";
    const short = mk("p", "note", "기록이 곧 멈춰서(남은 시간 65초 미만) 1분 세기를 시작할 수 없습니다. 멈춘 뒤의 점 움직임은 없습니다");
    short.id = "rec-short"; short.hidden = true;
    const msg = mk("p", "note warn"); msg.id = "rec-msg"; msg.hidden = true; msg.setAttribute("role", "status");
    box.append(sum, note, what, status, combo, unsaved, changed, row1, ask, row2, short, row3, keep, touch, msg);
    box.addEventListener("toggle", () => (box.open ? this.poll() : this.stop()));
    fs.append(box);
    this.el = box; this.st = null; this.cam = camSel.id; this.got = null;
    this.paint();
  },
  // 문서에 붙기 전(build 안)에도 찾도록 패널 안에서 찾는다
  q(id) { return this.el ? this.el.querySelector(`#${id}`) : null; },
  stop() { clearTimeout(this.timer); this.timer = 0; },
  live() { return !!this.el && this.el.isConnected && this.el.open; },
  async poll() {
    this.stop();
    if (!this.live()) return;
    try {
      this.st = await apiJson("/api/breath/rec/status");
      this.stAt = performance.now();
      this.err("");
    } catch (e) {
      if (e.message === "login") return;
      this.st = null;
      this.err(REC_ERR[e.code] || e.message);
    }
    this.paint();
    if (this.live()) this.timer = setTimeout(() => this.poll(), REC_POLL_MS);
  },
  // 기록이 저절로 멈출 때까지 남은 초(기록 중이 아니면 null). 멈춘 뒤에는 자료가 없으므로 1분보다 짧으면 세기를 시작하지 않는다
  leftS() {
    const s = this.st;
    if (!s || s.state !== "recording" || typeof s.max_s !== "number") return null;
    return s.max_s - (s.elapsed_s || 0) - (performance.now() - (this.stAt || 0)) / 1000;
  },
  err(t) { const m = this.q("rec-msg"); if (!m) return; m.hidden = !t; m.textContent = t || ""; },
  paint() {
    if (!this.el) return;
    const s = this.st, state = s ? s.state : null;
    const on = settingsData && settingsData.breath_enabled === true;
    setText(this.q("rec-badge"), state === "recording" ? "기록 중" : state === "ready" ? "받을 기록 있음" : "");
    let line = state ? REC_STATE[state] || state : this.el.open ? "상태를 읽는 중" : "";
    if (s && state === "recording") line += ` · ${recMin(s.elapsed_s || 0)} / ${recMin(s.max_s || 0)}`;
    if (s && state === "ready") {
      line += ` · ${recMin(s.elapsed_s || 0)}${REC_STOP[s.stop_reason] ? ` · ${REC_STOP[s.stop_reason]}` : ""}`;
      line += ` · ${Math.max(1, Math.round((s.bytes || 0) / 1024))}KB`;
      if (typeof s.expires_in_s === "number") line += ` · ${recMin(s.expires_in_s)} 뒤 공기계에서 지워짐`;
    }
    if (s && state !== "idle") {
      const n = (s.marks || []).filter((m) => m.kind === "count").length;
      if (n) line += ` · 센 구간 ${n}개`;
    }
    setText(this.q("rec-status"), line);
    // 기록 중·받을 기록이 있으면 그때 본 조합(이 화면에서 시작한 경우), 아니면 지금 조합
    const cur = recCombo();
    setText(this.q("rec-combo"), state && state !== "idle" && this.combo ? `기록한 조합: ${this.combo}` : `지금 조합: ${cur}`);
    const save = $("settings-save"), dirty = !!save && !save.disabled;   // 저장 단추가 눌리면 저장하지 않은 바뀐 값이 있다
    this.q("rec-unsaved").hidden = !dirty || state === "ready";
    this.q("rec-changed").hidden = !(s && s.config_changed && state !== "idle");
    const asking = !this.q("rec-ask").hidden;
    this.q("rec-start-row").hidden = !!state && state === "recording" || asking;
    this.q("rec-start").disabled = !s || !on || dirty || this.busy;
    this.q("rec-start").title = !on ? "호흡수 추정을 켜야 기록할 수 있습니다" : dirty ? "바뀐 값을 먼저 저장하세요" : "";
    this.q("rec-start").textContent = state === "ready" ? "새로 기록(받지 않은 기록은 지워짐)" : "기록 시작";
    this.q("rec-run-row").hidden = state !== "recording";
    const left = this.leftS(), short = left !== null && left < REC_MIN_LEFT_S;
    this.q("rec-count").disabled = short;
    this.q("rec-short").hidden = !short;
    const touch = recTouchOnly();
    this.q("rec-ready-row").hidden = state !== "ready";
    this.q("rec-dl").hidden = touch;
    this.q("rec-touch").hidden = !(state === "ready" && touch);
    if (this.got && (!s || this.got !== s.id)) this.got = null;   // 받은 기록이 없어졌거나 바뀜
    const id = s && s.id;
    if (state === "ready" && id) this.q("rec-dl").href = camSel.url(`/api/breath/rec/file?id=${encodeURIComponent(id)}`);
    setText(this.q("rec-dl"), this.got ? "다시 받기" : "PC로 받기");
    setText(this.q("rec-del"), this.got ? "PC에 저장됐는지 확인한 뒤 지우기" : "기록 지우기");
    this.q("rec-del").disabled = !id;
    this.q("rec-keep").hidden = state !== "ready";
    setText(this.q("rec-keep"), `${this.got ? "받은 파일이 PC에 있는지 확인한 뒤 지우세요. 다시 받을 수도 있습니다. " : ""}`
      + "지우지 않아도 30분 뒤, 새로 기록할 때, 공기계 앱이 다시 시작될 때 없어집니다");
  },
  askStart() {
    setText(this.q("rec-ask-text"), `이 조합으로 ${this.q("rec-len").selectedOptions[0].textContent} 기록합니다: ${recCombo()}`);
    this.q("rec-ask").hidden = false; this.paint();
    this.q("rec-go").focus();
  },
  async start() {
    this.q("rec-ask").hidden = true;
    const combo = recCombo();
    await this.act("start", { max_s: Number(this.q("rec-len").value) });
    if (this.st && this.st.state === "recording") this.combo = combo;
  },
  async act(what, body) {
    if (this.busy) return;
    this.busy = true; this.paint();
    try {
      await apiJson(`/api/breath/rec/${what}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
      this.err("");
    } catch (e) {
      if (e.message !== "login") this.err(REC_ERR[e.code] || e.message);
    } finally {
      this.busy = false;
    }
    await this.poll();
  },
  // 지우기는 늘 id 를 붙인다(받은 기록이 있으면 그 id). 공기계가 지금 기록과 id 가 다르면 409 other_id 로 지우지 않는다
  async del() {
    const id = this.got || (this.st && this.st.id);
    if (!id) return;
    if (!window.confirm(this.got ? "PC에 파일이 저장된 것을 확인했나요? 지우면 공기계의 기록은 되살릴 수 없습니다"
      : "아직 받지 않은 기록입니다. 공기계의 기록을 지울까요? 지우면 되살릴 수 없습니다")) return;
    try {
      await apiJson(`/api/breath/rec?id=${encodeURIComponent(id)}`, { method: "DELETE" });
      this.combo = ""; this.got = null; this.err("");
    } catch (e) {
      if (e.message !== "login") this.err(REC_ERR[e.code] || e.message);
    }
    await this.poll();
  },
};

// 1분 세기 화면. 어두운 전체 화면, 큰 단추, 소리 없음(아이가 깰 수 있음). 끝나면 진동만(되는 기기만)
// 탭이 가려져 늦게 끝을 알았거나 도중에 그만두면 count_end 대신 count_cancel 을 보내 그 구간을 기록에서 뺀다(계약 3)
const recCount = {
  el: null, t0: 0, tick: 0, lock: null, hidden: false, cam: null, phase: "",
  async mark(kind, n, signal) {
    const body = { kind, ...(kind === "count" ? { n } : {}) };
    // 센 동안 다른 공기계를 골라도 시작한 공기계로 보낸다
    const path = `/api/breath/rec/mark${this.cam ? `?cam=${encodeURIComponent(this.cam)}` : ""}`;
    return apiJson(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
  },
  build() {
    if (this.el) return this.el;
    const d = document.createElement("div"); d.id = "rec-count-screen"; d.hidden = true;
    d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-label", "1분 세기");
    d.innerHTML = `<p class="rc-note">참고용, 의료기기 아님 · 소리 없이 진동만</p>
<p class="rc-big" id="rc-big" aria-live="off"></p>
<p class="rc-text" id="rc-text" aria-live="polite"></p>
<label class="rc-in" id="rc-in-row" hidden><span>센 숨 횟수</span>
<input id="rc-n" type="number" inputmode="numeric" min="0" max="300" step="1" autocomplete="off"></label>
<div class="rc-btns"><button type="button" id="rc-main"></button><button type="button" id="rc-cancel">그만두기</button></div>`;
    document.body.append(d);
    $("rc-main").addEventListener("click", () => this.main());
    $("rc-cancel").addEventListener("click", () => this.cancel(this.phase === "enter"
      ? "보내지 않았습니다. 이 구간은 횟수 없이 남습니다" : "그만두었습니다. 이 구간은 기록에서 뺍니다"));
    $("rc-n").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); this.main(); } });
    d.addEventListener("keydown", (e) => { if (e.key === "Escape" && this.phase !== "ending") this.cancel("그만두었습니다. 이 구간은 기록에서 뺍니다"); });
    document.addEventListener("visibilitychange", () => { if (document.hidden && this.phase === "count") this.hidden = true; });
    this.el = d;
    return d;
  },
  open(cam) {
    this.build(); this.cam = cam;
    this.show("ready");
    this.el.hidden = false;
    $("rc-main").focus();
  },
  show(phase, text) {
    this.phase = phase;
    const big = $("rc-big"), main = $("rc-main"), cancel = $("rc-cancel");
    $("rc-in-row").hidden = phase !== "enter";
    main.disabled = false;
    if (phase === "ready") {
      setText(big, String(REC_COUNT_S)); setText($("rc-text"), text || "누르는 순간부터 1분 동안 숨을 세세요");
      main.textContent = "세기 시작"; cancel.textContent = "닫기";
    } else if (phase === "count") {
      setText($("rc-text"), "세는 중 · 끝나면 진동합니다"); main.textContent = "그만두기"; cancel.hidden = true;
    } else if (phase === "enter") {
      setText(big, "끝"); setText($("rc-text"), "센 숨 횟수를 넣고 보내세요");
      main.textContent = "보내기"; cancel.textContent = "보내지 않기"; cancel.hidden = false;
      $("rc-n").value = ""; $("rc-n").focus();
    } else if (phase === "done") {
      setText(big, ""); setText($("rc-text"), text || "");
      main.textContent = "한 번 더 세기"; cancel.textContent = "닫기"; cancel.hidden = false;
    }
    if (phase !== "count") cancel.hidden = false;
  },
  async main() {
    if (this.phase === "ready" || this.phase === "done") return this.begin();
    if (this.phase === "count") return this.cancel("그만두었습니다. 이 구간은 기록에서 뺍니다");
    if (this.phase === "enter") return this.send();
    // ending(끝 표시를 보내는 중): 단추가 막혀 있다
  },
  async begin() {
    const left = recPanel.leftS();
    if (left === null || left < REC_MIN_LEFT_S) {
      this.show("done", left === null ? "기록 중이 아니라 세기를 시작할 수 없습니다"
        : "기록이 곧 멈춰서(남은 시간 65초 미만) 세기를 시작할 수 없습니다");
      return;
    }
    $("rc-main").disabled = true;
    try {
      await this.mark("count_start");
    } catch (e) {
      if (e.message !== "login") this.show("done", REC_ERR[e.code] || e.message);
      return;
    }
    this.t0 = Date.now(); this.hidden = false;
    this.show("count");
    try { this.lock = await navigator.wakeLock?.request("screen"); } catch (_) { this.lock = null; }   // 안 되는 기기는 그대로
    this.step();
  },
  step() {
    const left = REC_COUNT_S * 1000 - (Date.now() - this.t0);
    if (left > 0) {
      setText($("rc-big"), String(Math.ceil(left / 1000)));
      this.tick = setTimeout(() => this.step(), Math.min(250, left));
      return;
    }
    // 끝: 탭이 가려졌거나 타이머가 늦었으면 그 구간은 믿을 수 없다(끝 표시 시각이 어긋남)
    if (this.hidden || -left > REC_LATE_MS) return this.cancel("화면이 가려져 끝 시각이 어긋났습니다. 이 구간은 기록에서 뺍니다");
    try { navigator.vibrate?.([200, 120, 200]); } catch (_) { /* 진동 없는 기기 */ }
    this.release();
    this.finish();
  },
  // 끝 표시(count_end)가 들어간 때만 숫자를 묻는다. 실패하면 한 번 더 보내 보되, 1.5초를 넘기면(끝 시각이 어긋남) 취소로 닫는다
  async finish() {
    this.phase = "ending"; $("rc-main").disabled = true; $("rc-cancel").hidden = true;
    setText($("rc-big"), "끝"); setText($("rc-text"), "끝 표시를 보내는 중");
    const t = Date.now();
    let ok = false;
    for (let i = 0; i < 2 && !ok; i++) {
      const left = REC_LATE_MS - (Date.now() - t);
      if (left <= 0) break;
      const ac = new AbortController(), timer = setTimeout(() => ac.abort(), left);
      try {
        await this.mark("count_end", undefined, ac.signal);
        ok = true;
      } catch (e) {
        if (e.message === "login") return;
        if (e.status && e.status < 500) break;   // 공기계가 거절(no_count 등): 다시 보내도 같다
      } finally {
        clearTimeout(timer);
      }
    }
    if (ok) return this.show("enter");
    this.mark("count_cancel").catch(() => {});   // 이미 닫혔으면 공기계가 no_count 로 거절한다(횟수 없는 구간은 쓰이지 않음)
    this.show("done", "끝 표시를 보내지 못했습니다. 이 구간은 쓰지 않습니다");
    recPanel.poll();
  },
  async send() {
    const v = $("rc-n").value.trim(), n = Number(v);
    if (!/^\d{1,3}$/.test(v) || n > 300) { setText($("rc-text"), "0~300 사이 숫자를 넣으세요"); return; }
    $("rc-main").disabled = true;
    try {
      await this.mark("count", n);
      $("rc-n").value = "";   // 보낸 숫자는 화면에 남기지 않는다
      this.show("done", "보냈습니다");
    } catch (e) {
      if (e.message !== "login") { $("rc-main").disabled = false; setText($("rc-text"), REC_ERR[e.code] || e.message); }
    }
    recPanel.poll();
  },
  // 세는 중에 그만두면 count_cancel. 숫자를 넣기 전(count_end 를 보낸 뒤)에는 닫힌 구간이라 보내지 않는다(공기계 규칙: 열린 세기 없음 → no_count).
  // 기록이 그사이 저절로 멈췄어도 끝·취소·횟수는 공기계가 받는다. 준비·끝 화면에서는 닫기만
  async cancel(text) {
    const was = this.phase;
    clearTimeout(this.tick); this.release();
    $("rc-n").value = "";
    if (was === "count" || was === "enter") {
      if (was === "count") this.mark("count_cancel").catch(() => {});
      this.show("done", text);
      recPanel.poll();
      return;
    }
    this.el.hidden = true; this.phase = "";
  },
  release() { try { this.lock?.release(); } catch (_) {} this.lock = null; },
};
// ---------------- 얼굴 잡힘 세기(BRE-08 1단계, 시험용, 관리자만) ----------------
// 자는 아이의 얼굴이 카메라 내장 얼굴 찾기에 얼마나 자주 잡히는지 합계 숫자만 본다. 측정 영역은 바꾸지 않는다.
// 값은 RPi 가 공기계에서 그때그때 읽어 준다(GET /api/face-count). 패널을 펼쳤을 때만 읽는다.
// 켜기는 설정 저장 길(face_count_enabled). "정상"·"안전" 같은 말과 초록 표시는 쓰지 않는다
const FACE_POLL_MS = 5000;
const FACE_MIN_FRAMES = 300;   // 이보다 적게 센 구간은 비율 대신 "세는 중"(약 10초)
const FACE_NOTE = "영상, 사진, 얼굴 위치는 남기지 않고 숫자만 셉니다. 아이가 있는지나 괜찮은지를 알려 주는 기능이 아닙니다";
const FACE_OLD = "얼굴 잡힘 세기는 공기계 앱을 업데이트해야 쓸 수 있습니다";
const FACE_STATE = {
  off: "꺼짐(센 적 없음)", on: "세는 중", stopped: "꺼짐(마지막 합계)",
  unsupported: "지원 안 함(이 렌즈는 얼굴 찾기가 없음)", failed: "켜지 못함(카메라가 거절함)",
  not_applied: "켜지 못함(기기가 요청을 따르지 않음)",
};
const FACE_RESET = { start: "앱을 시작한 때부터", enable: "켠 때부터", user: "다시 세기부터", lens: "렌즈를 바꾼 뒤부터", zoom: "줌을 바꾼 뒤부터", roi: "측정 영역을 바꾼 뒤부터" };
const facePct = (a, b) => (b > 0 && typeof a === "number" ? `${Math.round((a / b) * 1000) / 10}%` : "-");
const faceTime = (ms) => (typeof ms === "number" ? recMin(Math.round(ms / 1000)) : "-");
function faceRatio(half) {
  if (!half || typeof half.frames !== "number" || half.frames === 0) return "센 프레임 없음";
  if (half.frames < FACE_MIN_FRAMES) return "세는 중";
  return `${facePct(half.face_frames, half.frames)} (${half.face_frames}/${half.frames} 프레임)`;
}
function faceSizes(f) {
  const e = f.size_edges || [], n = f.size_frames || [];
  if (!e.length || n.length !== e.length + 1 || !f.face_frames) return "-";
  const pc = (v) => `${Math.round(v * 100)}%`;
  const names = n.map((_, i) => (i === 0 ? `<${pc(e[0])}` : i === e.length ? `≥${pc(e[i - 1])}` : `${pc(e[i - 1])}~${pc(e[i])}`));
  return n.map((v, i) => `${names[i]} ${facePct(v, f.face_frames)}`).join(" · ");
}
function faceRoi(f) {
  const r = f.roi || {}, n = (r.in || 0) + (r.out || 0) + (r.none || 0);
  if (!n) return "-";
  if (!r.in && !r.out) return "측정 영역 없음(화면 전체)";
  return `안 ${facePct(r.in, n)} · 밖 ${facePct(r.out, n)}${r.none ? ` · 영역 없던 때 ${facePct(r.none, n)}` : ""}`;
}
// 표로 보일 줄. 센 프레임이 적으면 비율 대신 "세는 중"
function faceRows(f, caps) {
  const few = !f.frames || f.frames < FACE_MIN_FRAMES;
  const ratio = (a, b) => (few ? "세는 중" : facePct(a, b));
  const chk = f.check || {};
  return [
    ["얼굴 잡힘(밝을 때)", faceRatio(f.day)],
    ["얼굴 잡힘(야간)", faceRatio(f.night)],
    ["센 시간", faceTime(f.counted_ms)],
    ["가장 길게 이어진 시간", faceTime(f.longest_run_ms)],
    ["크기 구간(화면 짧은 변 대비)", few ? "세는 중" : faceSizes(f)],
    ["측정 영역 안/밖", few ? "세는 중" : faceRoi(f)],
    ["둘 이상 잡힘(잡힌 프레임 중)", ratio(f.multi_frames, f.face_frames)],
    ["점수 50 미만만 잡힘", ratio(f.weak_frames, f.frames)],
    ["점수 범위", f.score_min == null ? "-" : `${f.score_min}~${f.score_max}`],
    ["센 범위", FACE_RESET[f.reset_reason] || "-"],
    ["찾기 방식", f.mode || "-"],
    ["카메라 확인", chk.scene_mode || chk.control_mode ? `장면 ${chk.scene_mode || "-"} · 제어 ${chk.control_mode || "-"}` : "-"],
    ["지원 방식", Array.isArray(caps.face_modes) ? caps.face_modes.join(", ") : "-"],
  ];
}

const facePanel = {
  el: null, timer: 0, busy: false,
  q(id) { return this.el ? this.el.querySelector(`#${id}`) : null; },
  build(fs) {
    this.stop();
    const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
    const box = mk("details", "tune face"); box.id = "face-count";
    const sum = mk("summary", "field");
    const badge = mk("span", "tune-count"); badge.id = "fc-badge";
    sum.append(mk("span", "", "얼굴 잡힘 세기(시험용)"), badge);
    box.append(sum, mk("p", "note", FACE_NOTE));
    this.el = box;
    if (settingsData.face_count_enabled === undefined) {   // 옛 앱: 설정 칸이 없다
      const old = mk("p", "note", FACE_OLD); old.id = "fc-old"; box.append(old);
      fs.append(box);
      return;
    }
    // 켜기: 기존 설정 저장 길(저장을 눌러야 적용)
    const row = mk("label", "field");
    const span = mk("span", "", "켜기");
    span.append(mk("small", "", " · 저장을 눌러야 적용됩니다"));
    const input = Object.assign(document.createElement("input"), { type: "checkbox", id: "fc-on" });
    input.checked = settingsData.face_count_enabled === true;
    input.dataset.path = "face_count_enabled"; input.dataset.kind = "bool";
    row.append(span, input);
    const status = mk("p", "rec-status"); status.id = "fc-status"; status.setAttribute("aria-live", "polite");
    const table = mk("dl", "kv"); table.id = "fc-kv";
    const btns = mk("div", "tune-btns");
    const reset = Object.assign(mk("button", "", "다시 세기"), { type: "button", id: "fc-reset" });
    reset.addEventListener("click", () => this.reset());
    btns.append(reset);
    const msg = mk("p", "note warn"); msg.id = "fc-msg"; msg.hidden = true;
    box.append(row, status, table, btns, msg);
    box.addEventListener("toggle", () => (box.open ? this.poll() : this.stop()));
    fs.append(box);
  },
  stop() { clearTimeout(this.timer); this.timer = 0; },
  live() { return !!this.el && this.el.isConnected && this.el.open && !!this.q("fc-kv"); },
  err(t) { const m = this.q("fc-msg"); if (m) { m.hidden = !t; m.textContent = t || ""; } },
  async poll() {
    this.stop();
    if (!this.live()) return;
    try {
      this.paint(await apiJson("/api/face-count"));
      this.err("");
    } catch (e) {
      if (e.message === "login") return;
      this.err(e.message);
    }
    if (this.live()) this.timer = setTimeout(() => this.poll(), FACE_POLL_MS);
  },
  paint(j) {
    const f = j && j.face_count;
    const table = this.q("fc-kv");
    if (!f) {   // 옛 앱: 상태에 face_count 가 없다
      setText(this.q("fc-status"), FACE_OLD); setText(this.q("fc-badge"), "");
      table.replaceChildren(); this.q("fc-reset").disabled = true;
      return;
    }
    const st = FACE_STATE[f.state] || "알 수 없음";
    setText(this.q("fc-status"), `상태: ${st}`);
    setText(this.q("fc-badge"), f.state === "on" ? "세는 중" : "");
    this.q("fc-reset").disabled = this.busy;
    if (f.state === "off" || f.state === "unsupported") { table.replaceChildren(); return; }
    kv(table, faceRows(f, j));
  },
  async reset() {
    if (this.busy) return;
    this.busy = true; this.q("fc-reset").disabled = true;
    try {
      await apiJson("/api/face-count/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      this.err("");
    } catch (e) {
      if (e.message !== "login") this.err(e.code === "not_found" ? FACE_OLD : e.message);
    } finally {
      this.busy = false;
    }
    await this.poll();
  },
};
(window.homecamParts = window.homecamParts || []).push("breathrec");   // 읽힘 표시(app-start.js 가 본다)
