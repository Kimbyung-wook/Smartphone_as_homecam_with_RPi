"""호흡 시계열(관리자 그래프, 사용자 요청 2027-01-02). 관리자에게만(routes.ROUTES).

- 값은 BreathStore(오늘 RAM, 지난 6일 SD 날짜별 파일)에 있다. 이 경로는 읽어 넘길 뿐, 로그·감사·허브에 넣지 않는다
- 응답은 Cache-Control no-store(send_json). 같은 출처·로그인·관리자 확인은 Handler.api 가 먼저 한다
- 지우기(POST)는 감사에 한 일만 남긴다(값·개수 없음)
"""

from __future__ import annotations

from ..breathstore import SPANS


class BreathSeriesMixin:
    def breath_series_get(self):
        """GET /api/breath/series?span=600|7200|43200|86400|604800: 그 기간의 점과 경계(2시간까지 1초 그대로, 긴 기간은 묶음). 다른 값은 400"""
        raw = self.query.get("span", ["7200"])[0]
        span = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 7 else None
        if span not in SPANS:
            return self.send_json(400, {"ok": False, "error": "기간은 10분·2시간·12시간·24시간·7일 중 하나입니다"})
        raw = self.query.get("since", [""])[0]   # 선택: 그 시각(ms)부터만. 1초 기간에만 쓴다
        if raw and not (raw.isascii() and raw.isdigit() and len(raw) <= 13):
            return self.send_json(400, {"ok": False, "error": "since 가 틀렸습니다"})
        since = int(raw) if raw else None
        self.send_json(200, {"ok": True, **self.unit.state.camera.breath.series.view(span, since)})

    def breath_series_clear(self):
        """POST /api/breath/series/clear: 본문 없음(받아도 버림). 이 공기계의 그래프 값을 RAM·파일 모두 지운다"""
        self.read_body(1024)
        if self.unit.state.camera.breath.series.clear():
            self.send_json(200, {"ok": True})
            code = 200
        else:
            self.send_json(500, {"ok": False, "error": "SD 카드의 파일 일부를 지우지 못했습니다"})
            code = 500
        self.audit_op("breath_series_clear", code, sid=self.sid, **self.op_tag)   # 한 일만
