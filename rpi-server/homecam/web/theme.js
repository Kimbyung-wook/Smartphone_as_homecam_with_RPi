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
