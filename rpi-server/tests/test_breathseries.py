"""호흡 그래프 경로(관리자) 시험. 관리자에게만, no-store, 손님·허브·상태·감사·로그에 값이 없음.
디스크에는 <state_dir>/breath 안에만(종료 저장·날짜 바뀜), 측정을 꺼도 남고 지우기로 지움."""

import json
import os
import stat
import time
import unittest

from tests.test_facecount import FaceCountTest
from tests.test_server import HUB_TOKEN, wait_for

MARK = 47.31   # 시험 값. 그래프 응답 밖 어디에도 나오면 안 된다


def ev(bpm, **kw):
    return {"ts_ms": 1_700_000_000_000, "state": "MEASURING", "bpm": bpm, "bpm_dp": 2, "confidence": 0.8,
            "points": [[0.45, 0.35]], "vectors": [[0.0, -1.0]], **kw}


class BreathSeriesTest(FaceCountTest):
    """FaceCountTest 의 서버·camsim·로그인 준비를 그대로 쓴다(얼굴 세기 시험은 여기서 다시 돌리지 않음)"""

    def setUp(self):
        self.link = self.app.primary.state.camera.breath
        self.link.series.clear()

    def put(self, *vals):
        for v in vals:
            self.assertTrue(self.link.update(ev(v)))

    def test_admin_get_and_headers(self):
        self.put(MARK, MARK)
        r, raw = self.raw("GET", "/api/breath/series?span=600", cookie=self.admin)
        j = json.loads(raw)
        self.assertEqual((r.status, r.getheader("Cache-Control")), (200, "no-store"))
        self.assertEqual(set(j), {"ok", "now_ms", "step_s", "span_s", "keep_s", "since_ms", "points", "marks"})
        self.assertEqual([p[1:] for p in j["points"]], [[MARK, MARK, MARK, 1, 2, 0]])   # 1초 값, 같은 초는 하나
        for span in ("7200", "43200", "86400", "604800"):
            self.assertEqual(self.call("GET", f"/api/breath/series?span={span}")[0], 200)
        for bad in ("60", "1800", "abc", "600.0", "-1", "9" * 20):   # 빈 값은 기본(2시간)
            self.assertEqual(self.call("GET", f"/api/breath/series?span={bad}")[0], 400, bad)
        self.assertEqual(self.call("GET", "/api/breath/series?span=%C2%B2")[0], 400)   # BGS-05: '²' 등 ASCII 가 아닌 숫자
        self.assertEqual(self.call("GET", "/api/breath/series?span=600&since=1%C2%B2")[0], 400)
        for bad in ("x", "-5", "1" * 14):
            self.assertEqual(self.call("GET", f"/api/breath/series?span=600&since={bad}")[0], 400, bad)
        self.assertEqual(self.call("GET", "/api/breath/series?span=600&since=0")[1]["since_ms"], 0)

    def test_guest_and_no_login_denied(self):
        self.put(MARK)
        for method, path, body in (("GET", "/api/breath/series", None), ("POST", "/api/breath/series/clear", {})):
            s, j = self.call(method, path, body, cookie=self.guest)
            self.assertEqual(s, 403, path)
            self.assertNotIn(str(MARK), json.dumps(j))
            r, _ = self.raw(method, path, body)   # 로그인 안 함
            self.assertIn(r.status, (401, 403), path)
        self.assertEqual(len(self.link.series.view(600)["points"]), 1)   # 손님은 지우지 못함

    def test_clear_audited_without_values(self):
        self.put(MARK)
        self.app.save_breath()
        folder = self.state_dir / "breath" / "cam1"
        self.assertTrue(list(folder.glob("*.bin")))
        s, j = self.call("POST", "/api/breath/series/clear", {})
        self.assertEqual((s, j), (200, {"ok": True}))
        self.assertEqual(self.call("GET", "/api/breath/series")[1]["points"], [])
        self.assertEqual(list(folder.glob("*.bin")), [])   # RAM 과 파일 모두
        self.assertTrue(wait_for(lambda: any(x["ev"] == "breath_series_clear" for x in self.app.audit.recent(50))))
        a = next(x for x in self.app.audit.recent(50) if x["ev"] == "breath_series_clear")
        self.assertEqual(set(a) - {"t", "ms", "ev", "seq", "ip", "port", "role", "sid", "cam", "cam_name", "ua", "result"}, set())

    def test_not_leaked(self):
        self.logs.clear()
        self.put(MARK, MARK)
        self.call("GET", "/api/breath/series?span=43200")
        self.call("POST", "/api/breath/series/clear", {})
        self.put(MARK)
        guest = self.call("GET", "/api/state", cookie=self.guest)[1]
        admin = self.call("GET", "/api/state")[1]
        hub = self.raw("GET", "/hub/status", headers={"X-Hub-Token": HUB_TOKEN})[1].decode()
        for name, text in (("guest", json.dumps(guest)), ("admin", json.dumps(admin)), ("hub", hub)):
            self.assertNotIn("points", text.replace('"points": [[0.45, 0.35]]', ""), name)   # 시계열 칸 없음(영상 위 점 좌표는 따로)
            self.assertNotIn("marks", text, name)
        self.assertNotIn(str(MARK), hub)
        self.app.save_breath()   # 종료 저장(값은 breath 폴더에만)
        text = "\n".join(self.logs) + json.dumps(self.app.audit.recent(500))
        self.assertNotIn(str(MARK), text)
        bdir = self.state_dir / "breath"
        for p in self.state_dir.rglob("*"):
            if p.is_file():
                self.assertNotIn(str(MARK).encode(), p.read_bytes(), p)
                if bdir not in p.parents:
                    self.assertNotIn((4731).to_bytes(2, "little"), p.read_bytes(), p)   # 파일 속 값(×100)도 다른 곳에는 없음
                else:
                    self.assertRegex(p.name, r"^\d{4}-\d{2}-\d{2}\.bin$")
                    if os.name == "posix":
                        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        if os.name == "posix":
            for d in (bdir, bdir / "cam1"):
                self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)

    def test_config_change_marks_and_off_keeps(self):
        """측정 영역·줌·시험 설정을 바꾸면 경계, 호흡 측정을 꺼도 값은 남음(사용자 결정 2027-01-02)"""
        self.put(MARK)
        cfg = self.call("GET", "/api/config")[1]
        z = 1.5 if cfg.get("zoom") != 1.5 else 2.0
        self.assertEqual(self.call("PUT", "/api/config", {"version": cfg["version"], "zoom": z})[0], 200)
        v = self.link.series.view(600)
        self.assertEqual((len(v["points"]), len(v["marks"])), (1, 1))
        cfg = self.call("GET", "/api/config")[1]
        if cfg.get("breath_enabled") is not True:
            self.assertEqual(self.call("PUT", "/api/config", {"version": cfg["version"], "breath_enabled": True})[0], 200)
            cfg = self.call("GET", "/api/config")[1]
        self.put(MARK)
        self.assertEqual(self.call("PUT", "/api/config", {"version": cfg["version"], "breath_enabled": False})[0], 200)
        self.assertTrue(self.link.update({"ts_ms": 1, "state": "OFF"}))
        self.assertEqual(len(self.link.series.view(600)["points"]), 1)

    def test_change_flow_keeps_last(self):
        """camsim 전체 흐름: 측정 → 영역·줌 저장 → 준비 중(WARMUP) → 다시 측정. 그동안 지난 호흡수는 회색(last)으로 남고
        OFF 가 오거나 상태가 비어 지워지지 않으며, MEASURING 으로 보이지 않는다. 그래프는 비우지 않는다. 측정을 끄면 지운다"""
        from sim import camsim
        old = camsim.BREATH_WARMUP_S
        camsim.BREATH_WARMUP_S = 2.0
        self.addCleanup(setattr, camsim, "BREATH_WARMUP_S", old)

        def put(**kw):
            cfg = self.call("GET", "/api/config")[1]
            self.assertEqual(self.call("PUT", "/api/config", {"version": cfg["version"], **kw})[0], 200, kw)

        def br():
            return self.call("GET", "/api/state")[1].get("breath") or {}
        put(breath_enabled=True, breath_roi=None)
        self.assertTrue(wait_for(lambda: br().get("state") == "MEASURING" and "bpm" in br(), timeout=15))
        n0 = len(self.link.series.view(600)["points"])
        seen, phases = [], []
        for change in ({"breath_roi": [0.1, 0.1, 0.3, 0.3]}, {"zoom": 1.5}):
            put(**change)
            end = time.monotonic() + 15
            warm, agos = False, []
            while time.monotonic() < end:
                b = br()
                seen.append(b.get("state"))
                self.assertNotIn(b.get("state"), ("OFF", "OFFLINE", None), change)
                if b.get("state") != "MEASURING":
                    warm = True
                    self.assertNotIn("bpm", b)                       # 지금 값처럼 보이지 않음
                    self.assertIn("last", b, change)                 # 지난 값은 남음
                    self.assertEqual(b["last"]["tuned"], False)
                    agos.append(b["last"]["ago_ms"])
                elif warm:
                    break                                           # 다시 측정
                time.sleep(0.2)
            self.assertTrue(warm and seen[-1] == "MEASURING", (change, seen[-5:]))
            phases.append(agos)
        self.assertGreaterEqual(len(self.link.series.view(600)["points"]), n0)   # 그래프는 이어 감
        self.assertGreaterEqual(len(self.link.series.view(600)["marks"]), 1)     # 바꾼 때 경계
        for agos in phases:   # 준비 중에는 잰 뒤 시간이 늘기만 함(늦게 온 값 등으로 새것처럼 줄어들지 않음)
            self.assertEqual(agos, sorted(agos), agos)
            self.assertLess(agos[-1], 10000, agos)
        put(breath_enabled=False)
        self.assertTrue(wait_for(lambda: br().get("state") == "OFF", timeout=10))
        self.assertNotIn("last", br())                                      # 측정을 끄면 지움
        put(zoom=1.0, breath_roi=None)


# 얼굴 세기 시험을 이 파일에서 다시 돌리지 않는다
for _n in [n for n in dir(FaceCountTest) if n.startswith("test_")]:
    if _n not in BreathSeriesTest.__dict__:
        setattr(BreathSeriesTest, _n, None)
del FaceCountTest

if __name__ == "__main__":
    unittest.main()
