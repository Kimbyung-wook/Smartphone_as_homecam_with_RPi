"use strict";
// 홈캠 웹 화면 4/13: 영상통화.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// ==== 여기부터 나누기 전 app.js 그대로 ====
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

// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("call");   // 읽힘 표시(app-start.js 가 본다)
