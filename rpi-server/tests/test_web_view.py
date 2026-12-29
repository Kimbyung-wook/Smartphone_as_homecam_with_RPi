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
        self.assertIn("`${flip === \"1,1\" ? \"\" : `scale(${flip}) `}${r ? `rotate(${r}deg)` : \"\"}`", js)   # 격자 칸: scale 이 rotate 앞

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
            # 새 앱(0.3.26~): 카메라가 잰 밝기(추정) + 조도 센서 참고값(화면이 켜져 있을 때만)
            {"night_active": True, "night_reason": "auto", "night_lux": 1.24, "night_fps_range": [10, 30],
             "night_source": "camera", "night_sensor_lux": 0.7},
            {"night_active": False, "night_reason": "auto", "night_lux": 80, "night_source": "camera", "night_sensor_lux": None},
            {"night_active": False, "night_reason": "auto", "night_lux": None, "night_source": "camera", "night_sensor_lux": "3"},
            # 조도 소스 설정(0.3.27~): 고른 소스가 앞, 다른 쪽은 참고로 뒤
            {"night_active": False, "night_reason": "auto", "night_lux": 3.4, "night_source": "camera",
             "night_camera_lux": 3.4, "night_sensor_lux": 5},
            {"night_active": True, "night_reason": "auto", "night_lux": 5, "night_source": "sensor",
             "night_camera_lux": 3.4, "night_sensor_lux": 5, "night_fps_range": [10, 30]},
            {"night_active": True, "night_reason": "auto", "night_lux": None, "night_source": "sensor",
             "night_camera_lux": 3.42, "night_sensor_lux": None},
            {"night_active": False, "night_reason": "auto", "night_lux": None, "night_source": "sensor"},
        ]
        out = self.run_js(m1.group(0) + m2.group(0) + "const run = (c) => [nightText(c), nightLuxText(c)];", cases)
        old = " (공기계 화면이 꺼져 있으면 바뀌지 않을 수 있음)"   # 옛 앱: 조도 센서 값이 멈출 수 있음
        self.assertEqual(out, [
            [None, "지금 이 공기계가 잰 밝기: 모름" + old],
            ["꺼짐 · 120 lux", "지금 이 공기계가 잰 밝기: 120 lux" + old],
            ["켜짐(자동) · 1.2 lux · 프레임 10~30", "지금 이 공기계가 잰 밝기: 1.2 lux" + old],
            ["켜짐(항상) · 프레임 10~30", "지금 이 공기계가 잰 밝기: 모름" + old],
            ["꺼짐(조도 센서 없음)", "이 공기계에서는 조도 센서를 쓸 수 없습니다"],
            [None, "지금 이 공기계가 잰 밝기: 3 lux" + old],
            ["켜짐", "지금 이 공기계가 잰 밝기: 모름" + old],
            ["켜짐(자동) · 카메라 약 1.2 lux · 프레임 10~30", "지금 카메라로 잰 밝기: 약 1.2 lux · 조도 센서 0.7 lux"],
            ["꺼짐(자동) · 카메라 약 80 lux", "지금 카메라로 잰 밝기: 약 80 lux"],
            ["꺼짐(자동) · 카메라 모름", "지금 카메라로 잰 밝기: 모름"],
            ["꺼짐(자동) · 카메라 약 3.4 lux", "지금 카메라로 잰 밝기: 약 3.4 lux · 조도 센서 5 lux"],
            ["켜짐(자동) · 조도 센서 5 lux · 프레임 10~30", "지금 조도 센서로 잰 밝기: 5 lux · 카메라 약 3.4 lux"],
            ["켜짐(자동) · 조도 센서 모름", "지금 조도 센서로 잰 밝기: 모름(공기계 화면이 꺼져 있을 수 있음) · 카메라 약 3.4 lux"],
            ["꺼짐(자동) · 조도 센서 모름", "지금 조도 센서로 잰 밝기: 모름(공기계 화면이 꺼져 있을 수 있음)"],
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



def run_node(script, cases):
    r = subprocess.run([NODE, "-e", script + """
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(run(cases)));
"""], input=json.dumps(cases), capture_output=True, text=True, encoding="utf-8", timeout=30)
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


def app_src():
    return (WEB / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")


@unittest.skipUnless(NODE, "node 가 없음")
class FitSizeTest(unittest.TestCase):
    """전체 화면 늘어남(VIEW-09·10): 영상 상자는 늘 프레임 비율 그대로, 틀 안에 가장 크게.
    object-fit 을 무시하고 상자에 맞춰 그리는 경로가 있어도 비율이 바뀌지 않게 한다."""

    def test_all_combinations(self):
        m = re.search(r"^function fitSize\(pw, ph, vw, vh, rot\) \{.*?^\}\n", app_src(), re.S | re.M)
        self.assertIsNotNone(m)
        # 틀: 세로 스마트폰(보통·시네마·전체), 가로 스마트폰(보통·시네마·전체), PC. 프레임: 저화질 720x480, 고화질 1920x1080, 세로 프레임
        frames = ((720, 480), (1920, 1080), (480, 640))
        boxes = ((412, 232), (412, 781), (412, 915), (174, 309), (915, 306), (915, 412), (1280, 720))
        cases = [[pw, ph, vw, vh, rot] for pw, ph in boxes for vw, vh in frames for rot in ROTS]
        out = run_node(m.group(0) + "const run = (cs) => cs.map((c) => fitSize(...c));", cases)
        for (pw, ph, vw, vh, rot), f in zip(cases, out):
            with self.subTest(box=(pw, ph), frame=(vw, vh), rot=rot):
                self.assertAlmostEqual(f["w"] / f["h"], vw / vh, places=6)            # 상자 = 프레임 비율
                dw, dh = (f["h"], f["w"]) if rot % 180 else (f["w"], f["h"])          # 돌린 뒤 보이는 크기
                self.assertLessEqual(dw, pw + 1e-6)                                    # 잘리지 않음
                self.assertLessEqual(dh, ph + 1e-6)
                self.assertTrue(abs(dw - pw) < 1e-6 or abs(dh - ph) < 1e-6)            # 가장 크게(한쪽이 꽉 참)
        bad = run_node(m.group(0) + "const run = (cs) => cs.map((c) => fitSize(...c));",
                       [[0, 100, 720, 480, 0], [100, 100, 0, 0, 90]])
        self.assertEqual(bad, [None, None])                                            # 모르면 CSS 기본값


@unittest.skipUnless(NODE, "node 가 없음")
class FrameWatchTest(unittest.TestCase):
    """동작 중 표시: 새 프레임이 실제로 그려졌는지로 실시간·영상 멈춤을 가른다(야간 10fps 도 멈춤 아님)."""

    def test_states(self):
        m = re.search(r"^const STALL_MS = .*?^class FrameWatch \{.*?^\}\n", app_src(), re.S | re.M)
        self.assertIsNotNone(m)
        script = """
let now = 0; globalThis.performance = { now: () => now }; Date.now = () => 1767000000000 + now;
const window = {};
""" + m.group(0) + """
function run() {
  const v = { currentTime: 0, paused: false, addEventListener() {} };   // requestVideoFrameCallback 없는 브라우저
  let beats = 0;
  const w = new FrameWatch(v, () => beats++);
  const out = [w.state()];                                              // 첫 프레임 전
  for (let i = 0; i < 100; i++) { now += 100; v.currentTime += 0.1; w.poll(); }   // 10fps 로 10초
  out.push(w.state(), beats);
  now += 2900; w.poll(); out.push(w.state());                           // 2.9초 프레임 없음
  now += 200; w.poll(); out.push(w.state());                            // 3.1초 → 멈춤
  const wall = w.lastWall;
  now += 5000; w.poll(); out.push(w.lastWall === wall);                 // 시각도 멈춤
  v.currentTime += 0.1; w.poll(); out.push(w.state());                  // 다시 나옴
  v.paused = true; now += 4000; v.currentTime += 0.1; w.poll(); out.push(w.state());   // 멈춘 재생은 프레임이 아님
  w.reset(); out.push(w.state());                                       // 다시 연결
  let called = 0;                                                        // requestVideoFrameCallback 이 있으면 그것만 본다
  const rv = { currentTime: 0, paused: false, addEventListener() {}, requestVideoFrameCallback(cb) { called++; this.cb = cb; } };
  const w2 = new FrameWatch(rv, () => {});
  w2.poll(); w2.poll(); rv.currentTime += 1; w2.poll();
  out.push(called, w2.state());                                         // 콜백 하나만, 재생 위치만 움직여서는 프레임 아님
  rv.cb(); out.push(w2.state());
  return out;
}
"""
        self.assertEqual(run_node(script, []), ["wait", "ok", 11, "ok", "stall", True, "ok", "stall", "wait", 1, "wait", "ok"])

    def test_text_and_motion_rules(self):
        s = app_src()
        self.assertIn('base.replace(/^실시간/, "녹화 중")', s)                      # 녹화 중 글자
        self.assertIn('"영상 멈춤"', s)
        self.assertIn("lastState?.camera?.hq_recording === true", s)               # 저화질 녹화는 기준이 아님
        self.assertIn("if (reduceMotion.matches || !dot || !dot.animate) return;", s)   # 움직임 줄이기면 깜빡이지 않음
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="label-text"', html)
        self.assertIn('id="label-clock"', html)


@unittest.skipUnless(NODE, "node 가 없음")
class LockTargetTest(unittest.TestCase):
    """눕힌 스마트폰 + 세로 영상 + 전체 보기: 세로로 억지로 고정하지 않는다(가로 화면에 비율대로, 양옆 검은 띠)."""

    def test_targets(self):
        m = re.search(r"^function lockTarget\(side, landscapeNow\) \{.*?^\}\n", app_src(), re.S | re.M)
        self.assertIsNotNone(m)
        cases = [[True, True], [True, False], [False, True], [False, False]]
        out = run_node(m.group(0) + "const run = (cs) => cs.map((c) => lockTarget(...c));", cases)
        self.assertEqual(out, [None, "portrait", "landscape", "landscape"])
        self.assertIn("const t = lockTarget(viewRot.side, isLandscapeNow());", app_src())
        self.assertIn("if (t === null) { try { o.unlock && o.unlock(); }", app_src())


class IndicatorStyleTest(unittest.TestCase):
    """동작 중 표시는 .beat 를 쓰고, 머리줄 알약의 .dot(공기계·움직임·소리)은 숨기지 않는다. 화면 읽기는 글자만."""

    def test_header_dot_not_hidden(self):
        css = re.sub(r"/\*.*?\*/", "", (WEB / "style.css").read_text(encoding="utf-8"), flags=re.S)   # 주석 빼고
        for m in re.finditer(r"([^{}]+)\{([^}]*)\}", css):
            sels = [x.strip() for x in m.group(1).split(",")]
            if any(re.search(r"(^|[\s>+~])\.dot(?![\w-])", x) for x in sels):
                self.assertNotIn("display: none", m.group(2), m.group(1))   # 머리줄 점을 숨기는 규칙 없음
        self.assertIn(".beat { display: none;", css)

    def test_screen_reader(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertIn('<span id="label-clock" aria-hidden="true"></span>', html)   # 매초 바뀌는 시각은 읽지 않음
        for i in ("dot-cam", "dot-motion", "dot-sound"):
            self.assertIn(f'<span class="dot" id="{i}"></span>', html)
        s = app_src()
        self.assertIn("function setText(el, t) { if (el.textContent !== t) el.textContent = t; }", s)
        self.assertNotIn('$("label-text").textContent =', s)


@unittest.skipUnless(NODE, "node 가 없음")
class CanvasViewTest(unittest.TestCase):
    """90°·270° 전체 보기는 canvas 에 돌려 그린다(브라우저 영상 전용 경로가 회전·크기를 어기는 것 막기).
    canvas 는 돌린 프레임 비율 그대로, video 상자를 돌린 크기와 같게, 프레임보다 크게 만들지 않는다."""

    def test_canvas_size(self):
        m = re.search(r"^function canvasSize\(W, H, vw, vh, dpr\) \{.*?^\}\n", app_src(), re.S | re.M)
        self.assertIsNotNone(m)
        frames = ((720, 480), (1920, 1080), (1280, 720))
        boxes = ((412, 232), (732, 412), (256, 144))   # fitSize 가 정한 video 상자(돌리기 전)
        cases = [[w, h, vw, vh, d] for vw, vh in frames for w, h in boxes for d in (1, 1.5, 2.625, 3)
                 if abs(w / h - vw / vh) < 0.02]
        out = run_node(m.group(0) + "const run = (cs) => cs.map((c) => canvasSize(...c));", cases)
        for (w, h, vw, vh, d), z in zip(cases, out):
            with self.subTest(box=(w, h), frame=(vw, vh), dpr=d):
                self.assertEqual((z["dw"], z["dh"]), (h, w))                                  # 돌린 뒤 보이는 크기
                self.assertAlmostEqual(z["cw"] / z["ch"], vh / vw, delta=0.01)                # 돌린 프레임 비율
                self.assertLessEqual(z["cw"], vh)                                              # 프레임보다 크지 않음
                self.assertGreaterEqual(z["cw"], min(vh, round(h * d)) - 1)                    # 화면 배율만큼은 선명
        self.assertEqual(run_node(m.group(0) + "const run = (cs) => cs.map((c) => canvasSize(...c));",
                                  [[0, 232, 720, 480, 1]]), [None])

    def test_rules(self):
        s = app_src()
        self.assertIn('typeof video.requestVideoFrameCallback === "function"\n      && bigView.isFull() && viewRot.side', s)   # rvfc 있고 전체 보기·세로 영상일 때만
        self.assertIn("x.scale(viewRot.fx, viewRot.fy);\n      x.rotate((viewRot.rot * Math.PI) / 180);", s)   # CSS 와 같은 순서
        self.assertIn('if (++this.draws === 1) c.classList.add("on");', s)                                     # 첫 프레임 뒤에만 덮음
        self.assertIn('video.addEventListener("emptied", () => canvasView.hide());', s)
        self.assertIn("canvasView.update(); };", s)                                                            # fitAll 마다 맞춤
        css = (WEB / "style.css").read_text(encoding="utf-8")
        self.assertIn("pointer-events: none; background: #000; }", css)                                       # 누르기는 video·틀로
        self.assertIn(".player canvas.rot-canvas.on { display: block; box-shadow: 0 0 0 200vmax #000; }", css)   # 양옆 띠까지 덮음

    def test_full_diag(self):
        s = app_src()
        self.assertIn("const FULL_DIAG_S = 15, FULL_DIAG_MAX = 3, FULL_DIAG_EVENTS = 24;", s)
        self.assertIn("if (key === last || ev.length >= FULL_DIAG_EVENTS) return;", s)                      # 바뀐 것만
        self.assertIn("if (full && !this.wasFull) fullDiag.start();", s)
        m = re.search(r"const fullDiag = \{.*?^\};", s, re.S | re.M)
        self.assertNotIn("location", m.group(0))                                                              # 주소 안 담음
        self.assertNotIn("camSel", m.group(0))                                                                # 기기 이름 안 담음


@unittest.skipUnless(NODE, "node 가 없음")
class SettingsOptionTextTest(unittest.TestCase):
    """설정 폼의 모든 목록 칸: 실제로 칸을 만드는 함수(strSelect, choiceSelect)를 불러 모든 항목 글자가 비지 않았는지 본다.
    0.3.25 에서 야간 모드 칸이 항목 3개 모두 빈 글자였다(글자를 렌즈 지원 표시(fillStr)에만 맡김)."""

    def test_every_option_has_text(self):
        src = app_src()
        noise = re.search(r"^const NOISE_MODE = .*?;\n", src, re.M)
        body = re.search(r"^const GB = 1e9;\n.*?^function fpsFor\(ctx, hq, lq\) \{.*?^\}\n", src, re.S | re.M)
        self.assertIsNotNone(noise)
        self.assertIsNotNone(body)
        script = """
class El {
  constructor(t) { this.tagName = t; this.children = []; this.dataset = {}; this.textContent = ""; this._v = ""; }
  append(...c) { this.children.push(...c); } prepend(c) { this.children.unshift(c); }
  get options() { return this.children; } set value(v) { this._v = v; } get value() { return this._v; }
}
globalThis.document = { createElement: (t) => new El(t) };
let settingsData = {};
""" + noise.group(0) + body.group(0) + """
function run() {
  const bad = [], seen = { str: 0, multi: 0 };
  const ctxs = [{}, { hqSizes: [{ w: 1280, h: 720, fps: [30] }], lqSizes: [{ w: 640, h: 360, fps: [15, 30] }], fps: [30],
                      space: 20e9, nightOn: 5 }];
  for (const [title, fields] of SETTINGS) for (const [a, b] of fields) {
    if (typeof b === "string") continue;   // 켜고 끄기(목록 아님)
    const check = (sel, why) => {
      if (!sel.options.length) bad.push(`${title}/${a} ${why}: 항목 없음`);
      for (const o of sel.options) if (!String(o.textContent).trim()) bad.push(`${title}/${a} ${why}: ${o.value} 글자 없음`);
    };
    if (b.str) {
      seen.str++;
      for (const v of [...Object.keys(b.options), "새값"]) check(strSelect(b, v), `저장 ${v}`);
      continue;
    }
    seen.multi++;
    for (const ctx of ctxs) {
      settingsData = {}; b.paths.forEach((p, i) => { settingsData[p] = b.def[i]; });
      check(choiceSelect(b, ctx), "기본값");
      b.paths.forEach((p) => { settingsData[p] = 7; });   // 목록에 없는 저장 값
      check(choiceSelect(b, ctx), "목록 밖 값");
    }
  }
  const night = SETTINGS.find(([t]) => t === "야간 모드")[1][0][1];
  const s = strSelect(night, "auto");
  const src = SETTINGS.find(([t]) => t === "야간 모드")[1].find(([n]) => n === "조도 소스")[1];
  return { bad, seen, night: s.options.map((o) => [o.value, o.textContent]), value: s.value,
           source: strSelect(src, "camera").options.map((o) => [o.value, o.textContent]),
           unknown: strSelect(night, "새값").options.map((o) => o.textContent).pop() };
}
"""
        out = run_node(script, [])
        self.assertEqual(out["bad"], [])
        self.assertEqual(out["seen"]["str"], 3)                     # 노이즈 제거, 야간 모드, 조도 소스
        self.assertGreaterEqual(out["seen"]["multi"], 15)
        self.assertEqual(out["night"], [["off", "끄기 (기본)"], ["on", "항상 켜기"], ["auto", "자동 (밝기에 따라)"]])
        self.assertEqual(out["value"], "auto")
        self.assertEqual(out["source"], [["camera", "카메라로 잰 밝기 (기본)"], ["sensor", "내장 조도 센서"]])
        self.assertEqual(out["unknown"], "새값 (지금)")
        self.assertIn("input = strSelect(b, settingsData[b.str]);", src)   # 설정 폼이 이 함수를 쓴다


if __name__ == "__main__":
    unittest.main()
