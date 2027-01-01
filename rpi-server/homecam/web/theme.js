"use strict";
// 웹 화면 테마(라이트·다크). <head>에서 스타일보다 먼저 읽어 첫 그리기 전에 적용한다(깜빡임 없음).
// - 자동(기본): 시각 기준. DAY_START~DAY_END 는 라이트, 그 밖은 다크. 시스템 설정(prefers-color-scheme)은 보지 않는다
// - 사용자가 라이트·다크를 고르면 이 기기에만 기억한다(localStorage). RPi에 저장하지 않는다(화면 회전과 다름)
// - 바뀌는 시각에 페이지가 열려 있으면 1분 안에 바꾼다(다시 불러오지 않음)
(function () {
  const KEY = "homecam.theme";
  const DAY_START_MIN = 7 * 60;    // 07:00 부터 라이트
  const DAY_END_MIN = 19 * 60;     // 19:00 부터 다크
  const CHECK_MS = 30 * 1000;
  const root = document.documentElement;

  function pref() {
    try {
      const v = localStorage.getItem(KEY);
      return v === "light" || v === "dark" ? v : "auto";
    } catch (_) {
      return "auto";
    }
  }
  function byClock(d) {
    const m = d.getHours() * 60 + d.getMinutes();
    return m >= DAY_START_MIN && m < DAY_END_MIN ? "light" : "dark";
  }
  function apply() {
    const p = pref();
    const t = p === "auto" ? byClock(new Date()) : p;
    if (root.dataset.theme === t) return;
    root.dataset.theme = t;
    // 캔버스(타임라인)처럼 CSS 변수를 직접 읽어 그리는 곳이 다시 그리게 알린다
    document.dispatchEvent(new CustomEvent("homecam-theme", { detail: t }));
  }
  function set(v) {
    try {
      if (v === "light" || v === "dark") localStorage.setItem(KEY, v);
      else localStorage.removeItem(KEY);
    } catch (_) { /* 저장할 수 없으면(사생활 보호 모드 등) 자동으로 남는다 */ }
    apply();
  }

  apply();
  setInterval(apply, CHECK_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) apply(); });
  window.addEventListener("storage", (e) => { if (e.key === KEY) apply(); });   // 같은 기기의 다른 탭
  window.homecamTheme = { get: pref, set, DAY_START_MIN, DAY_END_MIN };
})();

// 화면 코드(app-*.js)를 다 읽지 못했을 때의 안내. theme.js 는 <head>에서 가장 먼저 읽히므로 여기 둔다.
// - app-start.js 가 앞 파일의 읽힘 표시가 빠진 것을 보면 homecamBootFail(빠진 이름) 을 부르고 시작하지 않는다
// - 페이지를 다 읽었는데(load) 시작 표시가 없으면(파일 하나를 못 받음, 설치 중 옛 html 이 없는 /app.js 를 찾음 등) 여기서 부른다
// 판단은 시간이 아니라 순서·이벤트로 한다(느린 망에서 늦게 오는 것은 실패가 아님): app-start.js 는 앞 파일을 다 실행한 뒤에야
// 실행되고, load 는 모든 script 가 읽히거나(load) 실패한(error) 뒤에 온다.
// 스스로 새로 고침은 탭마다 한 번(sessionStorage 표시). 표시를 쓸 수 없으면 새로 고치지 않고 안내만 한다.
// 정상으로 시작하면 표시를 지운다(다음 설치 때 다시 한 번 새로 고칠 수 있게. 실패만 되풀이되면 한 번뿐).
// RPi 로그에 "웹 진단" 한 줄을 남긴다(로그인한 화면만 받아 줌). 로그인 화면(화면 코드 없음)은 보지 않는다
(function () {
  const RELOAD_KEY = "homecam.bootReload";
  let shown = false;
  function fail(miss) {
    if (shown) return;
    shown = true;
    const bar = document.createElement("div");
    bar.className = "boot-fail"; bar.setAttribute("role", "alert");
    const msg = document.createElement("span");
    msg.textContent = "화면 파일을 모두 읽지 못했습니다. 새로 고쳐 주세요(홈캠을 막 설치했다면 잠시 뒤 다시)";
    const btn = document.createElement("button");
    btn.type = "button"; btn.textContent = "새로 고침";
    btn.addEventListener("click", () => location.reload());
    bar.append(msg, btn);
    (document.body || document.documentElement).prepend(bar);
    try {
      fetch("/api/diag", { method: "POST", credentials: "same-origin", keepalive: true, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ stage: "boot_fail", missing: Array.isArray(miss) ? miss.slice(0, 20) : null, ua: navigator.userAgent.slice(0, 200) }) })
        .catch(() => {});
    } catch (_) { /* 보내지 못해도 안내는 남는다 */ }
    let done = true;   // 못 읽으면 이미 새로 고친 것으로 본다(안내만)
    try { done = sessionStorage.getItem(RELOAD_KEY) === "1"; } catch (_) { done = true; }
    if (done) return;
    try {
      sessionStorage.setItem(RELOAD_KEY, "1");
      if (sessionStorage.getItem(RELOAD_KEY) !== "1") return;   // 써지지 않음(저장 안 되는 모드): 안내만
    } catch (_) { return; }
    setTimeout(() => location.reload(), 1500);   // 안내를 잠깐 보인 뒤(판단용 시간이 아님)
  }
  window.homecamBootFail = fail;
  window.addEventListener("load", () => {
    // 로그인 화면(login.html)은 화면 코드가 없다. 메인 화면(새 app-core.js 또는 옛 app.js 를 찾는 html)만 본다
    if (!document.querySelector('script[src="/app-core.js"], script[src="/app.js"]')) return;
    if (!window.homecamStarted) return fail(window.homecamParts ? null : ["all"]);
    try { sessionStorage.removeItem(RELOAD_KEY); } catch (_) { /* 못 지워도 그대로 */ }
  });
})();
