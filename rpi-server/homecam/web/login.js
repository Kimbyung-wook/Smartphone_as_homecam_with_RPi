"use strict";
// 첫 화면 진단(app-core.js diag): 로그인 화면은 로그인 전이라 서버로 보낼 수 없으므로, 이 화면의 연결 시간을
// sessionStorage 에 두었다가 로그인 뒤 첫 진단에 같이 보낸다. 시각·상태만 담는다
window.addEventListener("load", () => setTimeout(() => {
  try {
    const n = performance.getEntriesByType("navigation")[0];
    if (!n) return;
    const s = (v) => (v ? +(v / 1000).toFixed(3) : 0);
    sessionStorage.setItem("homecam.loginNav", JSON.stringify({
      at: Date.now(), connect: s(n.connectEnd - n.connectStart),
      tls: n.secureConnectionStart > 0 ? s(n.connectEnd - n.secureConnectionStart) : 0,
      req: s(n.requestStart), ttfb: s(n.responseStart), end: s(n.responseEnd),
      load: s(n.loadEventEnd), p: n.nextHopProtocol,
    }));
  } catch (_) { /* 저장할 수 없으면 생략 */ }
}, 100));
const loginT0 = performance.now();
try {   // 관리자 암호가 틀려 로그아웃된 경우(app-core.js 가 남김). 한 번만 보인다
  if (sessionStorage.getItem("homecam.logoutWhy") === "admin_wrong") {
    document.getElementById("err").textContent = "관리자 암호가 틀려 로그아웃되었습니다";
  }
  sessionStorage.removeItem("homecam.logoutWhy");
} catch (_) { /* 생략 */ }
document.getElementById("f").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = document.getElementById("err");
  err.textContent = "";
  try {
    const r = await fetch("/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.getElementById("pw").value }),
    });
    if (r.ok) {
      try {
        const v = JSON.parse(sessionStorage.getItem("homecam.loginNav") || "{}");
        v.typed = +((performance.now() - loginT0) / 1000).toFixed(1);   // 화면을 연 뒤 로그인까지(사람이 입력한 시간)
        sessionStorage.setItem("homecam.loginNav", JSON.stringify(v));
      } catch (_) { /* 생략 */ }
      location.replace("/");
      return;
    }
    const j = await r.json().catch(() => ({}));
    err.textContent = j.error || "로그인하지 못했습니다";
  } catch (_) {
    err.textContent = "서버에 연결할 수 없습니다";
  }
});
