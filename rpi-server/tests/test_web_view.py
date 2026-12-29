"""웹 화면 회전·반전(VIEW-10)과 초점 지점 좌표 변환(WEB-11).

- app.js 의 viewToFrame·frameToView(DOM 을 쓰지 않는 함수)를 node 로 돌려 시험한다. node 가 없으면 건너뛴다
- 기대값은 CSS 와 같은 방식으로 따로 계산한다: transform: scale(fx, fy) rotate(rot) 는 영상 점 p 를
  화면에 S·R·p 로 보인다(화면 y 는 아래쪽, rotate 는 시계 방향)
- 회전 4가지 × 반전 4가지(없음, 좌우, 상하, 둘 다)를 모두 본다
"""

import json
import math
import re
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "homecam" / "web"
NODE = shutil.which("node")
ROTS = (0, 90, 180, 270)
FLIPS = ((False, False), (True, False), (False, True), (True, True))
# 영상 상자(돌리기 전) 1600×1000, 프레임 1280×720: 위아래에 검은 띠가 생긴다
BOX = {"W": 1600, "H": 1000, "vw": 1280, "vh": 720}
POINTS = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0), (0.2, 0.3), (0.75, 0.6), (0.5, 0.5))


def css_view(x, y, rot, fh, fv):
    """프레임 점(0~1) → 화면에 보이는 점(영상 상자 가운데 기준 px). CSS 와 같은 방식."""
    s = min(BOX["W"] / BOX["vw"], BOX["H"] / BOX["vh"])
    lx, ly = (x - 0.5) * BOX["vw"] * s, (y - 0.5) * BOX["vh"] * s
    a = math.radians(rot)
    rx, ry = lx * math.cos(a) - ly * math.sin(a), lx * math.sin(a) + ly * math.cos(a)
    return rx * (-1 if fh else 1), ry * (-1 if fv else 1)


def js_functions() -> str:
    src = (WEB / "app.js").read_text(encoding="utf-8")
    m = re.search(r"^function viewToFrame\(v\) \{.*?^\}\n.*?^function frameToView\(x, y, v\) \{.*?^\}\n",
                  src.replace("\r\n", "\n"), re.S | re.M)
    if not m:
        raise AssertionError("app.js 에서 viewToFrame·frameToView 를 찾지 못함")
    return m.group(0)


@unittest.skipUnless(NODE, "node 가 없음")
class FocusCoordTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = []
        for rot in ROTS:
            for fh, fv in FLIPS:
                for x, y in POINTS:
                    dx, dy = css_view(x, y, rot, fh, fv)
                    cases.append({"rot": rot, "fh": fh, "fv": fv, "x": x, "y": y, "dx": dx, "dy": dy})
        script = js_functions() + """
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
const box = %s;
const out = cases.map((c) => {
  const v = { ...box, rot: c.rot, fx: c.fh ? -1 : 1, fy: c.fv ? -1 : 1 };
  return { frame: viewToFrame({ ...v, dx: c.dx, dy: c.dy }), view: frameToView(c.x, c.y, v),
           band: viewToFrame({ ...v, ...(c.rot %% 180 ? { dx: 0.49 * box.H, dy: 0 } : { dx: 0, dy: 0.49 * box.H }) }) };
});
process.stdout.write(JSON.stringify(out));
""" % json.dumps(BOX)
        r = subprocess.run([NODE, "-e", script], input=json.dumps(cases), capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        cls.cases, cls.out = cases, json.loads(r.stdout)

    def test_all_16_combinations(self):
        seen = set()
        for c, o in zip(self.cases, self.out):
            seen.add((c["rot"], c["fh"], c["fv"]))
            with self.subTest(rot=c["rot"], flip_h=c["fh"], flip_v=c["fv"], x=c["x"], y=c["y"]):
                self.assertIsNotNone(o["frame"])
                self.assertAlmostEqual(o["frame"]["x"], c["x"], places=6)      # 누른 곳 → 그 곳의 프레임 좌표
                self.assertAlmostEqual(o["frame"]["y"], c["y"], places=6)
                self.assertAlmostEqual(o["view"]["dx"], c["dx"], places=6)    # 프레임 좌표 → 표시할 곳
                self.assertAlmostEqual(o["view"]["dy"], c["dy"], places=6)
                self.assertIsNone(o["band"])                                   # 검은 띠를 누르면 고르지 않음
        self.assertEqual(len(seen), 16)

    def test_known_corners(self):
        """뜻으로 확인: 프레임 왼쪽 위(0,0)가 화면 어느 구석에 보이는지."""
        corner = {(0, False, False): "좌상", (0, True, False): "우상", (0, False, True): "좌하", (0, True, True): "우하",
                  (90, False, False): "우상", (90, True, False): "좌상", (90, False, True): "우하",
                  (180, False, False): "우하", (180, True, True): "좌상", (270, False, False): "좌하",
                  (270, True, False): "우하", (270, False, True): "좌상"}
        for c, o in zip(self.cases, self.out):
            k = (c["rot"], c["fh"], c["fv"])
            if (c["x"], c["y"]) != (0.0, 0.0) or k not in corner:
                continue
            got = ("좌" if o["view"]["dx"] < 0 else "우") + ("상" if o["view"]["dy"] < 0 else "하")
            self.assertEqual(got, corner[k], k)


class CssOrderTest(unittest.TestCase):
    """반전은 돌린 뒤 보이는 화면 기준: transform 에서 scale 이 rotate 보다 앞(오른쪽부터 적용)."""

    def test_css_and_grid(self):
        css = (WEB / "style.css").read_text(encoding="utf-8")
        rules = re.findall(r"transform: translate\(-50%, -50%\)([^;]*);", css)
        flipped = [r for r in rules if "rotate(var(--rot" in r]
        self.assertEqual(len(flipped), 2)                                       # 실시간·녹화 재생, 통화
        for r in flipped:
            self.assertRegex(r, r"scale\(var\(--fx, 1\), var\(--fy, 1\)\) rotate\(var\(--rot, 0deg\)\)")
        js = (WEB / "app.js").read_text(encoding="utf-8")
        self.assertIn("`scale(${flip})${tf}`", js)                              # 격자 칸

    def test_notes(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        for id_ in ("flip-h", "flip-v"):
            self.assertIn(f'id="{id_}"', html)
        self.assertIn("녹화 파일과 SmartThings(RTSP) 영상은 그대로", html)
        js = (WEB / "app.js").read_text(encoding="utf-8")
        self.assertIn("강하게는 어두운 곳의 색 노이즈를 줄이지만 세부가 뭉개지거나 프레임이 떨어질 수 있음", js)


@unittest.skipUnless(NODE, "node 가 없음")
class CaptureDiagTextTest(unittest.TestCase):
    """상태 탭 촬영 진단 줄: 형이 맞는 값만 쓰고, 값이 없으면 줄을 감춘다(null)."""

    def test_texts(self):
        src = (WEB / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
        m = re.search(r"^const NOISE_MODE = .*?^function noiseText\(c\) \{.*?^\}\n", src, re.S | re.M)
        self.assertIsNotNone(m)
        cases = [
            {},                                                                   # 옛 앱
            {"capture_diag": None, "noise_mode": "auto"},                          # 카메라 꺼짐
            {"capture_diag": {"noise_reduction": "high_quality", "exposure_ms": 33.33, "iso": 1600}, "noise_mode": "high"},
            {"capture_diag": {"noise_reduction": None, "exposure_ms": None, "iso": 800}},
            {"capture_diag": {"noise_reduction": "<b>x</b>", "exposure_ms": "33", "iso": 1.5}},   # 형이 틀림
            {"capture_diag": [1, 2], "noise_mode": 3},
            {"capture_diag": {"noise_reduction": "7", "exposure_ms": 0, "iso": None}, "noise_mode": "off"},
        ]
        script = m.group(0) + """
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map((c) => [exposureText(c), noiseText(c)])));
"""
        r = subprocess.run([NODE, "-e", script], input=json.dumps(cases), capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [
            [None, None],
            [None, "자동"],
            ["33.3ms · ISO 1600", "강하게(카메라 실제: high_quality)"],
            ["ISO 800", None],
            [None, None],
            [None, None],
            ["0ms", "끄기(카메라 실제: 7)"],
        ])


@unittest.skipUnless(NODE, "node 가 없음")
class NightTextTest(unittest.TestCase):
    """야간 모드: 상태 탭 줄, 설정 탭의 지금 밝기, 야간(가변 프레임)에서 설정·실제 차이 알림이 뜨지 않는지."""

    def run_js(self, script, cases):
        r = subprocess.run([NODE, "-e", script + """
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map(run)));
"""], input=json.dumps(cases), capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def src(self):
        return (WEB / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_status_and_lux_text(self):
        s = self.src()
        m1 = re.search(r"^const NIGHT_REASON = .*?^function nightText\(c\) \{.*?^\}\n", s, re.S | re.M)
        m2 = re.search(r"^function nightLuxText\(c\) \{.*?^\}\n", s, re.S | re.M)
        self.assertTrue(m1 and m2)
        cases = [
            {},
            {"night_active": False, "night_reason": "off", "night_lux": 120.04, "night_fps_range": [30, 30]},
            {"night_active": True, "night_reason": "auto", "night_lux": 1.2, "night_fps_range": [10, 30]},
            {"night_active": True, "night_reason": "manual", "night_lux": None, "night_fps_range": [10, 30]},
            {"night_active": False, "night_reason": "no_sensor", "night_lux": None, "night_fps_range": [30, 30]},
            {"night_active": "yes", "night_lux": 3},
            {"night_active": True, "night_reason": "<x>", "night_lux": "9", "night_fps_range": [10, "30"]},
        ]
        out = self.run_js(m1.group(0) + m2.group(0) + "const run = (c) => [nightText(c), nightLuxText(c)];", cases)
        self.assertEqual(out, [
            [None, "지금 이 공기계가 잰 밝기: 모름"],
            ["꺼짐 · 120 lux", "지금 이 공기계가 잰 밝기: 120 lux"],
            ["켜짐(자동) · 1.2 lux · 프레임 10~30", "지금 이 공기계가 잰 밝기: 1.2 lux"],
            ["켜짐(항상) · 프레임 10~30", "지금 이 공기계가 잰 밝기: 모름"],
            ["꺼짐(조도 센서 없음)", "이 공기계에서는 조도 센서를 쓸 수 없습니다"],
            [None, "지금 이 공기계가 잰 밝기: 3 lux"],
            ["켜짐", "지금 이 공기계가 잰 밝기: 모름"],
        ])

    def test_enc_text(self):
        m = re.search(r"^function encText\(c\) \{.*?^\}\n", self.src(), re.S | re.M)
        self.assertIsNotNone(m)
        full = {"kbps": 480.4, "kbit_per_frame": 16.04, "key_max_ms": 1000}
        cases = [
            {}, {"enc_diag": None}, {"enc_diag": {"lq": None, "hq": None}}, {"enc_diag": [1]},
            {"enc_diag": {"lq": full, "hq": {"kbps": 3900, "kbit_per_frame": 130, "key_max_ms": 1050}}},
            {"enc_diag": {"lq": full, "hq": None}},                               # 고화질 꺼짐
            {"enc_diag": {"lq": {"kbps": "480", "kbit_per_frame": -1, "key_max_ms": None}, "hq": None}},
        ]
        out = self.run_js(m.group(0) + "const run = (c) => encText(c);", cases)
        self.assertEqual(out, [
            None, None, None, None,
            "480 / 3900 kbps · 프레임당 16 / 130 kbit · 키프레임 최대 1.0 / 1.1초",
            "480 / - kbps · 프레임당 16 / - kbit · 키프레임 최대 1.0 / -초",
            "- / - kbps · 프레임당 - / - kbit · 키프레임 최대 - / -초",
        ])

    def test_no_mismatch_at_night(self):
        m = re.search(r"^function camMismatch\(cam, cfg\) \{.*?^\}\n", self.src(), re.S | re.M)
        self.assertIsNotNone(m)
        cfg = {"fps": 30, "lq_width": 720, "lq_height": 480, "hq_width": 1920, "hq_height": 1080}
        night = {**cfg, "night_active": True, "night_fps_range": [10, 30], "lq_fps": 11.8, "hq_fps": 11.8}
        out = self.run_js("let lensList = null; const lensName = (l) => l.id;\n" + m.group(0)
                          + "const run = ([cam, cfg]) => camMismatch(cam, cfg);",
                          [[night, cfg], [{**night, "fps": 24}, cfg]])
        self.assertEqual(out[0], [])                                          # 야간(실제 11.8fps)이어도 알림 없음
        self.assertEqual(len(out[1]), 1)                                      # 설정과 다른 fps 는 그대로 알림


if __name__ == "__main__":
    unittest.main()
