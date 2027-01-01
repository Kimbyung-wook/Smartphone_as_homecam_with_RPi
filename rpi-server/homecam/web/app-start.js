"use strict";
// 홈캠 웹 화면 13/13: 시작.
// index.html 이 app-core.js 부터 app-start.js 까지 차례로 일반 script 로 읽는다(빌드 도구 없음).
// 위쪽 const·let·class·function 은 모든 파일이 같이 쓴다. 읽자마자 실행되는 코드는 앞 파일의 것만 쓴다
// 시작 전에 앞 파일이 모두 읽혔는지 본다. 하나라도 못 읽었거나 읽다가 오류가 났으면 시작하지 않고 안내한다(theme.js homecamBootFail)
{
  const want = ["core", "player", "timeline", "call", "status", "audit", "settings", "view", "breath", "breathrec", "breathgraph", "grid"];
  const got = window.homecamParts || [];
  const miss = want.filter((p) => !got.includes(p));
  if (miss.length) {
    if (window.homecamBootFail) window.homecamBootFail(miss);
    throw new Error(`홈캠 화면 파일을 다 읽지 못함: ${miss.join(", ")}`);
  }
}
// ==== 여기부터 나누기 전 app.js 그대로 ====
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
// ==== 여기까지 나누기 전 app.js 그대로 ====
(window.homecamParts = window.homecamParts || []).push("start");   // 읽힘 표시(app-start.js 가 본다)
window.homecamStarted = true;   // 시작함(theme.js 가 페이지를 다 읽은 뒤 본다)
