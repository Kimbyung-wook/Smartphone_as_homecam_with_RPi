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
# 나눈 화면 코드(app-*.js)에서 나누기 전 app.js 부분을 감싼 표지 줄
APP_BEGIN = "// ==== 여기부터 나누기 전 app.js 그대로 ===="
APP_END = "// ==== 여기까지 나누기 전 app.js 그대로 ===="
# 나눈 뒤 새로 더한 화면 파일. 나누기 전 app.js 에서 옮긴 코드가 없으므로 위 표시를 두지 않는다
NEW_APP_FILES = {"app-breathrec.js", "app-breathgraph.js"}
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
    src = app_src()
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
        js = app_src()
        self.assertIn("`${flip === \"1,1\" ? \"\" : `scale(${flip}) `}${r ? `rotate(${r}deg)` : \"\"}`", js)   # 격자 칸: scale 이 rotate 앞

    def test_notes(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        for id_ in ("flip-h", "flip-v"):
            self.assertIn(f'id="{id_}"', html)
        self.assertIn("녹화 파일과 SmartThings(RTSP) 영상은 그대로", html)
        js = app_src()
        self.assertIn("강하게는 어두운 곳의 색 노이즈를 줄이지만 세부가 뭉개지거나 프레임이 떨어질 수 있음", js)


@unittest.skipUnless(NODE, "node 가 없음")
class CaptureDiagTextTest(unittest.TestCase):
    """상태 탭 촬영 진단 줄: 형이 맞는 값만 쓰고, 값이 없으면 줄을 감춘다(null)."""

    def test_texts(self):
        src = app_src().replace("\r\n", "\n")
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
        return app_src().replace("\r\n", "\n")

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
    """화면 코드 전체: index.html 이 읽는 app-*.js 를 그 순서대로, 각 파일의 머리말·끝줄(나누며 더한 줄)을 빼고 이은 것.
    옮겨 온 파일 부분은 나누기 전 app.js(첫 두 줄 머리말 제외)와 같다. 새로 더한 파일(NEW_APP_FILES)은 첫 줄("use strict")만 빼고 통째로.
    시험은 이 글을 정규식으로 읽는다"""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    names = re.findall(r'<script src="/(app-[a-z]+\.js)"></script>', html)
    if not names:
        raise AssertionError("index.html 에서 화면 코드(app-*.js)를 찾지 못함")
    out = []
    for name in names:
        t = (WEB / name).read_text(encoding="utf-8").replace("\r\n", "\n")
        if name in NEW_APP_FILES:
            out.append(t.split("\n", 1)[1])
            continue
        a, b = t.index(APP_BEGIN + "\n") + len(APP_BEGIN) + 1, t.index(APP_END + "\n")
        out.append(t[a:b])
    return "".join(out)


class SplitFilesTest(unittest.TestCase):
    """나눈 화면 코드(app-*.js): 웹 폴더의 모든 app-*.js 를 index.html 이 읽고, 나누기 전 app.js 는 없다.
    파일마다 "use strict"·표지 줄이 있다"""

    def test_structure(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        names = re.findall(r'<script src="/(app-[a-z]+\.js)"></script>', html)
        self.assertEqual(sorted(names), sorted(p.name for p in WEB.glob("app-*.js")))
        self.assertFalse((WEB / "app.js").exists())
        self.assertEqual((names[0], names[-1]), ("app-core.js", "app-start.js"))
        for name in names:
            t = (WEB / name).read_text(encoding="utf-8")
            self.assertTrue(t.startswith('"use strict";\n'), name)
            # 옮겨 온 파일은 표시 한 쌍, 새 파일은 표시 없음
            self.assertEqual((t.count(APP_BEGIN), t.count(APP_END)), (0, 0) if name in NEW_APP_FILES else (1, 1), name)
        self.assertLess(html.index('src="/theme.js"'), html.index('src="/app-core.js"'))


class BootGuardTest(unittest.TestCase):
    """못 읽음 안내: 파일마다 읽힘 표시를 남기고, app-start.js 는 앞 파일이 모두 읽혔는지 보고 시작한다(theme.js 가 안내)"""

    def test_guard(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        names = re.findall(r'<script src="/(app-[a-z]+\.js)"></script>', html)
        for name in names:
            t = (WEB / name).read_text(encoding="utf-8")
            tail = t if name in NEW_APP_FILES else t.split(APP_END)[1]
            self.assertIn(f'(window.homecamParts = window.homecamParts || []).push("{name[4:-3]}");', tail, name)
        start = (WEB / "app-start.js").read_text(encoding="utf-8").split(APP_BEGIN)[0]
        want = re.search(r"const want = \[(.*?)\];", start).group(1)
        self.assertEqual(re.findall(r'"([a-z]+)"', want), [n[4:-3] for n in names[:-1]])   # index.html 순서와 같음
        self.assertIn("window.homecamBootFail(miss)", start)
        self.assertIn("window.homecamStarted = true;", (WEB / "app-start.js").read_text(encoding="utf-8").split(APP_END)[1])
        theme = (WEB / "theme.js").read_text(encoding="utf-8")
        self.assertIn("window.homecamBootFail = fail;", theme)
        self.assertIn('script[src="/app-core.js"], script[src="/app.js"]', theme)   # 옛 html 이 없는 /app.js 를 찾을 때도
        self.assertNotIn("setTimeout(fail", theme)   # 시간이 아니라 load 이벤트로 판단(느린 망은 실패가 아님)
        self.assertIn('window.addEventListener("load"', theme)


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
        self.assertIn("const FULL_DIAG_S = 15, FULL_DIAG_MAX = 3, FULL_DIAG_EVENTS = 12, FULL_DIAG_MARKS = 16, FULL_DIAG_CHARS = 5500;", s)
        self.assertIn("if (key === last || ev.length >= FULL_DIAG_EVENTS) return;", s)                      # 바뀐 것만
        self.assertIn("if (full && !this.wasFull) fullDiag.start();", s)
        m = re.search(r"const fullDiag = \{.*?^\};", s, re.S | re.M)
        self.assertNotIn("location", m.group(0))                                                              # 주소 안 담음
        self.assertNotIn("camSel", m.group(0))                                                                # 기기 이름 안 담음
        # 1초 표본: 누적 그리기·rVFC(hide 로 안 지움), 밝기는 8×8 숫자만(그림·dataURL 을 보내지 않음), 로그 한도 안
        self.assertIn("if (++n % 4 === 0) smp.push(this.sample());", m.group(0))
        self.assertIn("while (data.length > FULL_DIAG_CHARS && ev.length) { ev.pop();", m.group(0))
        self.assertNotIn("toDataURL", s)
        self.assertNotIn("toBlob", s)
        luma = re.search(r"^function luma8\(src\) \{.*?^\}\n", s, re.S | re.M).group(0)
        self.assertIn("x.drawImage(src, 0, 0, 8, 8);", luma)
        cv = re.search(r"^const canvasView = \{.*?^\};", s, re.S | re.M).group(0)
        hide = re.search(r"  hide\(\) \{.*?\n  \},", cv, re.S).group(0)
        self.assertNotIn("total", hide)                                                                       # 누적 값은 그대로
        self.assertIn("this.total++;", cv)
        self.assertIn("this.pending = false; this.rv++;", cv)
        # 서버 로그 한 줄 한도보다 작게 자른다
        srv = (WEB.parent / "handlers" / "status.py").read_text(encoding="utf-8")   # 웹 진단 한도(2단계에서 server.py 에서 옮김)
        lim = int(re.search(r"^DIAG_LOG_CHARS = (\d+)", srv, re.M).group(1))
        self.assertLess(5500, lim)

    def test_full_mode_trial(self):
        """돌린 영상(90°·270°) 전체 보기는 화면 덮기 + canvas 없음(0.3.32 탭 까만 화면). 가로 영상은 진짜 전체 화면.
        옛 방식은 시험 값 ?fullmode=real·real-nocanvas 로만"""
        s = app_src()
        # 진짜 전체 화면(시험용, 행렬 회전)을 켜지 않으면(기본) 0.3.33 그대로 화면 덮기
        self.assertIn('if (viewRot.side && fullMode.side === "pseudo" && !nat.cur()) return this.enterPseudo();', s)
        self.assertIn('return { side: "pseudo", canvas: false, name: null };', s)
        self.assertIn('if (v === "real") return { side: "real", canvas: true, name: v };', s)
        self.assertIn("&& bigView.isReal() && fullMode.canvas && !nat.cur();", s)         # 화면 덮기에서는 canvas 를 안 씀
        self.assertIn("if (bigView.isFull()) { bigView.reconcile(); bigView.lockOrientation(); }", s)   # 전체 보기 중 회전
        self.assertNotIn("docFull", s)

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


@unittest.skipUnless(NODE, "node 가 없음")
class BreathEvalTextTest(unittest.TestCase):
    """상태 탭 "호흡 판정 진단"(IFC-05 breath_diag 판정 단계): 0·숫자 아님·이상한 키는 빼고, 옛 앱이면 줄을 숨기고, 호흡수·주파수는 없다"""

    def run_cases(self, cases):
        s = app_src()
        parts = [re.search(p, s, re.S | re.M).group(0) for p in (
            r"^const BREATH_EVAL_NAME = \{.*?^\};\n", r"^const BREATH_JOIN_NAME = \{.*?^\};\n", r"^const BREATH_SETTLE_NAME = .*?;\n", r"^const BREATH_RESTART_NAME = .*?;\n",
            r"^function breathEvalText\(c\) \{.*?^\}\n")]
        return run_node("".join(parts) + "const run = (cs) => cs.map((c) => breathEvalText(c));", cases)

    def test_texts(self):
        full = {"breath_enabled": True, "breath_diag": {
            "steps": 100, "step_by": {"collecting": 0, "moving": 40, "too_dark": "x", "새키": 3, "<b>": 2},
            "evals": 10, "eval_by": {"irregular": 7, "no_periodic_motion": 3, "measuring": 0, "future_reason": 1},
            "restart_by": {"motion": 2, "stale": 0},
            "last_eval": {"reason": "irregular", "group": 18, "group_amp_px": 0.123, "peak_ratio": 0.48, "autocorr": None,
                          "explained": "0.7", "excluded": 0, "amp_points": 120, "ratio_points": 30, "ref_avg": 0.93, "still_amp_px": 0.041,
                          "bpm": 30, "freq_hz": 0.5}}}
        old = {"breath_enabled": True, "breath_diag": {"steps": 100, "moving_by": {"moved": 1}}}
        out = self.run_cases([full, old, {"breath_enabled": False, "breath_diag": full["breath_diag"]},
                              {"breath_enabled": True, "breath_diag": {"evals": 0, "last_eval": None}},
                              {"breath_enabled": True, "breath_diag": {"evals": 3, "eval_by": [1, 2], "last_eval": {"reason": "<x>"}}},
                              {"breath_enabled": True, "breath_diag": {"evals": 1, "last_eval": {"reason": "irregular", "group": 5,
                                                                                                  "group_amp_px": 0.2, "still_amp_px": None}}},
                              {"breath_enabled": True, "breath_diag": {"evals": 1, "last_eval": {"reason": "irregular", "group": 5,
                                                                                                  "group_amp_px": 0.2, "still_amp_px": "0.1"}}}])
        t = out[0]
        self.assertTrue(t.startswith("판정 10회 · 결과: 불규칙 7 · 주기 없음 3 · future_reason 1 · 판정 전 멈춤: 움직임 40 · 다시 고름: 뒤척임·흔들림 2"), t)
        self.assertIn("마지막 판정: 불규칙 · 무리 18점 진폭 0.12px · 주변 0.04px · 봉우리 비율 0.48 · 자기상관 - · 주성분 몫 - · 뺀 무리 0 · "
                      "진폭 점 120 · 비율 점 30 · 기준 맞음 0.93", t)
        for bad in ("측정 0", "모으는 중", "너무 어두움", "새키", "<b>", "기준 영상", "30회/분", "0.5", "bpm", "freq"):
            self.assertNotIn(bad, t)
        self.assertEqual(out[1:3], [None, None])                                 # 옛 앱, 꺼짐
        self.assertEqual(out[3], "판정 0회 · 마지막 판정 없음")
        self.assertIn("무리 5점 진폭 0.2px · 주변 -px · 봉우리", out[5])                  # null
        self.assertIn("무리 5점 진폭 0.2px · 주변 -px · 봉우리", out[6])                  # 숫자 아님
        self.assertEqual(out[4], "판정 3회 · 마지막 판정: - · 무리 -점 진폭 -px · 봉우리 비율 - · 자기상관 - · 주성분 몫 - · 뺀 무리 - · "
                                 "진폭 점 - · 비율 점 - · 기준 맞음 -")

    def test_join_settle(self):
        """이어 재기(join_by)·자리 잡힘 보기(settle_by, 이름표 따로)·버린 길이 최대(trimmed_s_max): 쉬운 이름으로.
        0·숫자 아님·이상한 키는 빼고 모르는 키는 영문 그대로. 키는 앱 BreathReport JOINS·SETTLES(ecbf75c)"""
        d = {"evals": 2, "join_by": {"joined": 2, "short_pre": 1, "repeat": 3, "long": 4, "common": 5, "few_points": 6,
                                     "tracked": 7, "reference": 8, "offset": 9, "not_measuring": 0, "new_kind": 1, "<b>": 3},
             "settle_by": {"joined_late": 1, "trimmed": 2, "none": 3, "joined": 4}, "trimmed_s_max": 3.4}
        out = self.run_cases([{"breath_enabled": True, "breath_diag": d},
                              {"breath_enabled": True, "breath_diag": {"join_by": {}, "settle_by": None, "trimmed_s_max": 0}},
                              {"breath_enabled": True, "breath_diag": {"trimmed_s_max": "3"}}])
        self.assertIn("이어 재기: 이음 2 · 앞부분이 짧음 1 · 되풀이 3 · 오래 움직임 4 · 통째 흔들림 5 · 점이 적음 6 · 점을 잃음 7 · "
                      "기준 어긋남 8 · 자리가 달라짐 9 · new_kind 1", out[0])
        self.assertIn("자리 잡기: 늦게 이음 1 · 앞부분 버림 2 · 버릴 것 없음 3 · joined 4", out[0])   # join_by 이름표를 쓰지 않음
        self.assertIn("버린 길이 최대 3.4초", out[0])
        for bad in ("not_measuring", "<b>"):
            self.assertNotIn(bad, out[0])
        self.assertEqual(out[1:], ["판정 -회", "판정 -회"])                                   # 빈 묶음·0·숫자 아님은 뺌


class LivePauseTest(unittest.TestCase):
    """실시간 정지/재개: 받기를 실제로 끊고(붙지 않음), 다시 붙이는 모든 길(가렸다 돌아오기·화질·공기계·격자)이 정지를 따른다.
    기억하지 않는다(새로 고침하면 재생). 정지 중에는 호흡 숫자·점과 초점 고르기를 숨긴다"""

    def test_rules(self):
        s = app_src()
        lp = re.search(r"^const livePause = \{.*?^\};", s, re.S | re.M).group(0)
        self.assertNotIn("localStorage", lp)                                             # 기억하지 않음
        live = re.search(r"  async live\(\) \{.*?\n  \},", s, re.S).group(0)
        self.assertIn("this.stopLive();", live.split("if (livePause.on)")[0])            # 끊은 뒤에 정지 확인
        self.assertIn("return;\n    }\n    livePause.render();\n    this.setLabel(", live)  # 정지 중이면 붙지 않음
        cell = re.search(r"  async start\(\) \{\n    this.stop\(\);\n    if \(livePause.on\).*?\n", s, re.S)
        self.assertIsNotNone(cell)                                                       # 격자 칸도
        self.assertIn('player.mode !== "live" || livePause.on) return null;', s)        # 호흡 숫자·점
        self.assertIn("&& !call.pc && !livePause.on;", s)                                # 초점 고르기
        self.assertIn('this.setLabel("영상 정지됨", false);', s)                          # "실시간"·"영상 멈춤"과 다른 글자
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertLess(html.index('id="video"'), html.index('id="paused"'))
        self.assertLess(html.index('id="paused"'), html.index('id="label"'))             # 표시·배지·버튼은 안내 위에


@unittest.skipUnless(NODE, "node 가 없음")
class CameraCapsTextTest(unittest.TestCase):
    """상태 탭 "카메라 능력": 옛 앱이면 숨김, null 은 모름, 숫자·참거짓·아는 이름만, 4:3 크기는 10개까지"""

    def test_texts(self):
        s = app_src()
        src = re.search(r"^const CAPS_SHOW_MAX = .*?;\n", s, re.M).group(0) + \
            re.search(r"^function cameraCapsText\(c\) \{.*?^\}\n", s, re.S | re.M).group(0)
        caps = {"hardware_level": "level_3", "max_proc_streams": 3, "analysis_size": [640, 480], "three_streams": True,
                "yuv_4_3": [{"size": [1280, 960], "min_frame_ms": 33.3, "fps30": True, "four_streams": True},
                            {"size": [1920, 1440], "min_frame_ms": 33.3, "fps30": True, "four_streams": False}],
                "query_ms": 777, "error": None}
        cases = [{"camera_caps": caps}, {}, {"camera_caps": None}, {"camera_caps": [1]},
                 {"camera_caps": {"hardware_level": "<b>x</b>", "max_proc_streams": "3", "analysis_size": [640],
                                  "three_streams": False, "yuv_4_3": [{"size": [1, 2.5]}, None], "error": "a b<"}},
                 {"camera_caps": {**caps, "yuv_4_3": [{"size": [960, 720], "fps30": None, "four_streams": None}] * 50}},
                 {"camera_caps": {**caps, "error": "CameraAccessException", "yuv_4_3": None}}]
        out = run_node(src + "const run = (cs) => cs.map((c) => cameraCapsText(c));", cases)
        self.assertEqual(out[0], "level_3 · 동시 처리 3개 · 지금 분석 640x480 · 1280x960(30fps, 넷째 가능) · 1920x1440(30fps, 넷째 불가)")
        self.assertEqual(out[1:4], [None, "모름", "모름"])
        self.assertEqual(out[4], "? · 동시 처리 모름 · 지금 분석 모름 · 지금 구성 지원 안 함으로 답함 · ? · ? · 조회 실패(?)")
        self.assertEqual(out[5].count("960x720(30fps 모름, 넷째 모름)"), 10)
        self.assertTrue(out[5].endswith("외 40개"))
        self.assertTrue(out[6].endswith("4:3 크기 모름 · 조회 실패(CameraAccessException)"))
        self.assertNotIn("777", out[0])                                                   # query_ms 는 보이지 않음


@unittest.skipUnless(NODE, "node 가 없음")
class BreathHiresTextTest(unittest.TestCase):
    """상태 탭 "호흡 분석 크게"·"움직임 감지 평상시": 옛 앱이면 숨김, null 은 모름, 까닭은 한국어(모르는 것은 그대로),
    어느 칸에 글자·목록·dict·아주 큰 수가 와도 예외 없이 "?" """
    HIRES = {"state": "active", "reason": None, "size": [1440, 1080], "scale": 2.25, "crop": [200, 96, 1040, 888],
             "remembered": [], "analysis_fps": 30.0, "lq_fps": 30.0, "scaled_frames": 103, "scale_ms_avg": 2.1,
             "scale_ms_max": 4.0, "breath_copy_kb": 902.0}
    NOISE = {"source": "scaled", "frames": 100, "cell_diff_avg": 0.62, "cell_diff_p95": 1.9, "level_avg": 0.0}
    BAD = ["level_3", "<b>x</b>", [1, 2], [[1]], {"a": 1}, {"toString": 1}, 10**30, -1, True, 1e308, ""]

    def run_cases(self, cases):
        s = app_src()
        src = "".join(re.search(p, s, re.S | re.M).group(0) for p in (
            r"^const HIRES_STATE_NAME = .*?;\n", r"^const HIRES_REASON_NAME = \{.*?^\};\n", r"^const HIRES_SHOW_MAX = .*?;\n",
            r"^const safeName = .*?;\n", r"^const numIn = .*?;\n", r"^const sizeIn = .*?;\n",
            r"^function breathHiresText\(c\) \{.*?^\}\n", r"^function motionNoiseText\(c\) \{.*?^\}\n"))
        return run_node(src + "const run = (cs) => cs.map((c) => [breathHiresText(c), motionNoiseText(c)]);", cases)

    def test_texts(self):
        H = self.HIRES
        out = self.run_cases([
            {"breath_hires": H, "analysis_size": [1440, 1080], "motion_noise": self.NOISE},
            {},
            {"breath_hires": None, "analysis_size": None, "motion_noise": None},
            {"breath_hires": {**H, "state": "fallback", "reason": "too_slow", "size": None, "scale": None, "scaled_frames": 0,
                              "remembered": ["1440x1080:config_failed", "960x720:new_reason", "<x>", 5] + ["640x480:low_fps"] * 20},
             "analysis_size": [640, 480]},
            {"breath_hires": {"state": "standby", "reason": "brand_new"}},
            {"breath_hires": {"state": "off", "reason": None, "size": None, "analysis_fps": 30.0, "lq_fps": 30.0,
                              "scaled_frames": 0, "scale_ms_avg": None}, "analysis_size": [640, 480],
             "motion_noise": {**self.NOISE, "source": "camera"}},
            {"breath_hires": {"state": "fallback", "reason": "thermal"}},
        ])
        self.assertEqual(out[0][0], "동작 중 · 큰 화면 1440x1080(2.25배) · 지금 분석 1440x1080 · 분석 30fps / 저화질 30fps"
                                    " · 줄이기 103장 · 평균 2.1ms · 최대 4ms · 호흡 복사 902kB")
        self.assertEqual(out[0][1], "줄인 640x480 · 100장 · 칸 차이 평균 0.62 · 95% 1.9 · 바뀐 칸 0%")
        self.assertEqual(out[1], [None, None])
        self.assertEqual(out[2], ["모름", "모름"])
        self.assertTrue(out[3][0].startswith("되돌아감 · 까닭: 분석이 버거워 한 단계 작게 · 지금 분석 640x480 · "), out[3][0])
        self.assertIn("기억한 실패: 1440x1080 세션 구성 실패, 960x720 new_reason, ?, ?, 640x480 분석 프레임 부족", out[3][0])
        self.assertTrue(out[3][0].endswith("외 14개"))
        self.assertEqual(out[4][0], "기다림 · 까닭: brand_new")
        self.assertEqual(out[6][0], "되돌아감 · 까닭: 과열로 내려옴(앱을 다시 켜거나 설정을 껐다 켜야 다시 시도)")
        self.assertEqual(out[5][0], "꺼짐 · 지금 분석 640x480 · 분석 30fps / 저화질 30fps")
        self.assertTrue(out[5][1].startswith("카메라 640x480 · "))

    def test_bad_every_field(self):
        cases = []
        for k in self.HIRES:
            cases += [{"breath_hires": {**self.HIRES, k: b}, "analysis_size": [1440, 1080], "motion_noise": self.NOISE} for b in self.BAD]
        for k in self.NOISE:
            cases += [{"breath_hires": self.HIRES, "analysis_size": [1440, 1080], "motion_noise": {**self.NOISE, k: b}} for b in self.BAD]
        cases += [{"breath_hires": b, "analysis_size": b, "motion_noise": b} for b in self.BAD]
        out = self.run_cases(cases)
        self.assertEqual(len(out), len(cases))
        for (h, m), c in zip(out, cases):
            for t in (h, m):
                self.assertIsInstance(t, str, c)
                for bad in ("<", "[object", "undefined", "NaN", "Infinity", "e+"):
                    self.assertNotIn(bad, t, (t, c))
                self.assertLess(len(t), 400)


class BreathHiresSettingTest(unittest.TestCase):
    """설정 "호흡 분석 화면 크게(시험용)": 호흡 묶음에 있고, 상태에 키가 없는 옛 앱이면 숨기며, 설명 문구가 있다"""

    def test_static(self):
        s = app_src()
        self.assertIn('["breath_hires", "호흡 분석 화면 크게(시험용)"]', s)
        self.assertIn('ctx.hiresKnown = "breath_hires" in c;', s)
        self.assertIn('if (a === "breath_hires" && !ctx.hiresKnown) continue;', s)
        note = re.search(r'^const BREATH_HIRES_NOTE = (.*?);\n', s, re.S | re.M).group(1)
        text = "".join(re.findall(r'"([^"]*)"', note))
        self.assertEqual(text, "작은 숨을 더 세밀하게 봅니다. 켜거나 끌 때, 켠 채로 호흡 측정을 켜거나 끌 때 실시간과 녹화가 잠깐 끊깁니다. "
                               "측정 영역을 그려야 동작합니다.")



@unittest.skipUnless(NODE, "node 가 없음")
class RealFullGeomTest(unittest.TestCase):
    """진짜 전체 화면: 행렬 회전이면 video 상자·videoWidth/Height 가 이미 돌린 값이다. viewGeom 이 그것을 CSS 회전 모형으로
    바꿔 초점·측정 영역·호흡 점이 CSS 회전 때와 같은 화면 점에 오는지(회전 4 × 반전 4 × 점)"""

    def test_same_points_as_css(self):
        s = app_src()
        src = (re.search(r"^function viewGeom\(.*?^\}\n", s, re.S | re.M).group(0)
               + re.search(r"^function viewToFrame\(v\) \{.*?^\}\n", s, re.S | re.M).group(0)
               + re.search(r"^function frameToView\(x, y, v\) \{.*?^\}\n", s, re.S | re.M).group(0))
        script = "const viewRot = { rot: 999, fx: 9, fy: 9 }; const nat = { cur: () => null };\n" + src + """
const run = (cases) => cases.map(({ rot, fx, fy, W, H, vw, vh, x, y }) => {
  const css = frameToView(x, y, { W, H, vw, vh, rot, fx, fy });
  const side = rot % 180 !== 0;
  // 행렬 회전: 보이는 상자 = 돌린 상자, videoWidth/Height = 돌린 프레임
  const g = viewGeom(side ? H : W, side ? W : H, side ? vh : vw, side ? vw : vh, { rot, fx, fy });
  const n = frameToView(x, y, g);
  const back = viewToFrame({ dx: n.dx, dy: n.dy, ...g });
  return [css.dx, css.dy, n.dx, n.dy, back && back.x, back && back.y];
});"""
        cases = [dict(rot=r, fx=-1 if h else 1, fy=-1 if v else 1, W=W, H=H, vw=vw, vh=vh, x=x, y=y)
                 for r in ROTS for h, v in FLIPS for (W, H, vw, vh) in ((1600, 1000, 1280, 720), (363, 545, 720, 480))
                 for x, y in POINTS]
        for c, (cx, cy, nx, ny, bx, by) in zip(cases, run_node(script, cases)):
            with self.subTest(**{k: c[k] for k in ("rot", "fx", "fy", "W", "x", "y")}):
                self.assertAlmostEqual(cx, nx, places=6); self.assertAlmostEqual(cy, ny, places=6)
                self.assertAlmostEqual(bx, c["x"], places=6); self.assertAlmostEqual(by, c["y"], places=6)
        # 행렬 회전이 아니면 지금 값(viewRot) 그대로
        out = run_node(script.split("const run")[0] + "const run = () => viewGeom(10, 20, 30, 40);", [])
        self.assertEqual(out, {"W": 10, "H": 20, "vw": 30, "vh": 40, "rot": 999, "fx": 9, "fy": 9})


@unittest.skipUnless(NODE, "node 가 없음")
class NatWatchTest(unittest.TestCase):
    """진짜 전체 화면에서 데이터는 오는데 프레임이 4초 멈추면 지금 방식으로 돌아온다. 데이터가 안 오거나(네트워크) 정지·가림이면 아니다"""

    def test_tick(self):
        s = app_src()
        src = re.search(r"^const NAT_STALL_S = .*?;\n", s, re.M).group(0) + re.search(r"^const natWatch = \{.*?^\};\n", s, re.S | re.M).group(0)
        script = """
let frames = 0, end = 0, fell = 0;
const video = { paused: false, getVideoPlaybackQuality: () => ({ totalVideoFrames: frames }),
  get buffered() { return { length: 1, end: () => end }; } };
const bigView = { isReal: () => true }; const nat = { cur: () => ({ rot: 90 }) }; const livePause = { on: false };
const document = { hidden: false };
""" + src + """
natWatch.fallback = () => { fell++; };
const run = (cases) => cases.map((steps) => {
  frames = 0; end = 0; fell = 0; natWatch.frames = 0; natWatch.end = 0; natWatch.stuck = 0;
  for (const [df, de, paused] of steps) { frames += df; end += de; video.paused = !!paused; natWatch.tick(); }
  return fell;
});"""
        stuck = [(0, 1, 0)] * 4
        out = run_node(script, [stuck, [(0, 1, 0)] * 3 + [(1, 1, 0)] + [(0, 1, 0)] * 3, [(0, 0, 0)] * 6,
                                [(0, 1, 1)] * 6, [(30, 1, 0)] * 6])
        self.assertEqual(out, [1, 0, 0, 0, 0])


class RealFullRulesTest(unittest.TestCase):
    """진짜 전체 화면·PiP 규칙: 기본 켬(확인한 환경, 이 기기만), 켰을 때만 행렬 회전을 요청, 그 연결에만 적용.
    PiP 는 똑바로 나올 때만, PiP 중에는 가려져도 끊지 않는다"""

    def test_rules(self):
        s = app_src()
        css = (WEB / "style.css").read_text(encoding="utf-8")
        html = (WEB / "index.html").read_text(encoding="utf-8")
        nat = re.search(r"^const nat = \{.*?^\};", s, re.S | re.M).group(0)
        self.assertIn('return v === "1" || (v !== "0" && NAT_SURE);', nat)              # 기본 켬(확인한 환경), 이 기기만
        self.assertIn("want() { return this.on && !this.broken; }", nat)
        self.assertIn('return this.asked ? `&rot=', nat)                                 # 켰을 때만 요청
        self.assertIn('a.gen === player.gen', nat)                                       # 그 연결에만
        self.assertIn("/api/live?q=${this.liveQ}${nat.query()}", s)
        self.assertIn('nat.set(r.headers.get("X-Homecam-Rot"), gen, r.headers.get("X-Homecam-Size"));', s)
        self.assertNotIn("nat.query()", re.search(r"^class LiveCell|^const grid = \{.*?^\};", s, re.S | re.M).group(0))
        self.assertIn("fitVideo(playerEl, video, nat.cur() ? 0 : viewRot.rot)", s)       # CSS 회전 없이 상자 맞춤
        self.assertIn("fullMode.canvas && !nat.cur();", s)                               # canvas 를 쓰지 않음
        self.assertIn('fullMode.side === "pseudo" && !nat.cur()) return this.enterPseudo();', s)   # 진짜 전체 화면
        self.assertIn(".rotatable.nat-rot > video.rot-target { transform: translate(-50%, -50%);", css)
        self.assertIn('queueMicrotask(() => nat.check());', s)                           # 회전이 바뀌면 다시 연결
        pip = re.search(r"^const pipCtl = \{.*?^\};", s, re.S | re.M).group(0)
        self.assertIn("upright() { return !!nat.cur() || (viewRot.rot === 0 && viewRot.fx === 1 && viewRot.fy === 1); }", pip)
        self.assertIn("!livePause.on && !grid.on && !call.pc && this.upright()", pip)
        # 가려지면 끊되 PiP 중이면 끊지 않는다. 진짜 전체 화면에서는 PiP 가 늦게 열릴 수 있어 기다렸다가 다시 본다(그 밖에는 바로)
        self.assertIn('if (document.hidden && player.mode === "live" && !pipCtl.inPip()) player.stopLive();', s)
        self.assertIn("if (bigView.isReal()) setTimeout(cut, HIDE_WAIT_MS); else cut();", s)
        self.assertIn("if (!(pipCtl.inPip() && player.abort)) player.live();", s)
        self.assertIn('diag.add("pip-enter"', s); self.assertIn('diag.add("pip-leave"', s)
        self.assertIn('realfull: nat.on ? (nat.broken ? `fallback-${nat.broken}` : nat.cur() ? "matrix" : "css") : "off"', s)
        self.assertIn('id="real-full"', html); self.assertIn('id="btn-pip"', html)
        # 이름에 "시험용"이 없고, 손님도 보기 탭에서 끈다(이 기기만). 관리자 칸과 같은 값
        self.assertIn('<label for="real-full">진짜 전체 화면</label>', html)
        self.assertNotIn("진짜 전체 화면(시험용)", html + s + css)
        self.assertIn('id="real-full-guest"', html)
        self.assertIn("body.guest .guest-opt { display: flex; }", css)
        self.assertIn('for (const id of ["real-full", "real-full-guest"])', s)
        self.assertIn('localStorage.setItem(NAT_KEY, on ? "1" : "0")', nat)              # 끄면 "0"(다음에도 끔)
        # 격자 보기에는 rot 요청이 없다(LiveCell). 통화 중에는 다시 연결하지 않는다
        self.assertIn("call.pc", re.search(r"^  check\(now\) \{.*?^  \},", nat, re.S | re.M).group(0))
        self.assertRegex(html, r'id="btn-pip"[^>]*hidden')



def nat_factory():
    """app.js 의 NAT_KEY ~ nat 를 그대로 꺼내, 기기(UA·저장값)와 화면 상태를 바꿔 가며 만드는 node 함수."""
    s = app_src()
    src = re.search(r"^const NAT_KEY = .*?^const nat = \{.*?^\};\n", s, re.S | re.M).group(0)
    return """
function make(env) {
  const navigator = env.nav, window = { MediaSource: env.mse ? function () {} : undefined };
  const store = {}; if (env.saved != null) store["homecam.realfull"] = env.saved;
  const localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
  const timers = []; let now = 0;
  const setTimeout = (f, ms) => { timers.push({ f, at: now + ms, id: timers.length + 1 }); return timers.length; };
  const clearTimeout = (id) => { const t = timers.find((x) => x.id === id); if (t) t.f = null; };
  const advance = (ms) => { const end = now + ms; for (;;) { const t = timers.filter((x) => x.f && x.at <= end).sort((a, b) => a.at - b.at)[0];
    if (!t) break; now = t.at; const f = t.f; t.f = null; f(); } now = end; };
  const viewRot = { rot: 0, fx: 1, fy: 1, choice: "auto" };
  const player = { mode: "live", gen: 1, abort: {}, lives: 0, live() { this.lives++; nat.query(); } };
  const livePause = { on: false }, call = { pc: null }, pipCtl = { render() {} }, diag = { add() {} }, fullDiag = { mark() {} };
  const playerEl = { classList: { toggle() {} } }, fitAll = () => {}, video = { videoWidth: 0, videoHeight: 0 };
  const document = { querySelectorAll: () => [], getElementById: () => null };
""" + src + """
  return { nat, viewRot, player, livePause, video, store, advance, NAT_SURE };
}
"""


UA = {
    "android_chrome": {"userAgent": "Mozilla/5.0 (Linux; Android 14; SM-S908N) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36",
                       "userAgentData": {"brands": [{"brand": "Chromium"}, {"brand": "Google Chrome"}]}, "maxTouchPoints": 5},
    "samsung": {"userAgent": "Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/27.0 Chrome/125.0 Safari/537.36",
                "maxTouchPoints": 5},
    "pc_chrome": {"userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                  "userAgentData": {"brands": [{"brand": "Chromium"}]}, "maxTouchPoints": 0},
    "iphone_safari": {"userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1", "maxTouchPoints": 5},
    "iphone_chrome": {"userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0 Mobile/15E148 Safari/604.1", "maxTouchPoints": 5},
    "ipad_desktop": {"userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15", "maxTouchPoints": 5},
    "mac_safari": {"userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15", "maxTouchPoints": 0},
    "chrome_empty_brands": {"userAgent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0 Mobile Safari/537.36",
                            "userAgentData": {"brands": []}, "maxTouchPoints": 5},
    "firefox": {"userAgent": "Mozilla/5.0 (Android 14; Mobile; rv:133.0) Gecko/133.0 Firefox/133.0", "maxTouchPoints": 5},
}


@unittest.skipUnless(NODE, "node 가 없음")
class RealFullDefaultTest(unittest.TestCase):
    """기본 켬(확인한 Chromium 계열만), 저장한 값이 우선(끄면 "0"), 0°·반전 없음은 rot 를 붙이지 않음(전과 같은 연결)."""

    def test_default_and_saved(self):
        script = nat_factory() + """
const run = (cases) => cases.map(([nav, saved, mse]) => { const e = make({ nav, saved, mse }); return [e.NAT_SURE, e.nat.on]; });"""
        names = list(UA)
        cases = [[UA[n], None, True] for n in names] + [[UA["android_chrome"], "0", True], [UA["android_chrome"], "1", True],
                                                         [UA["iphone_safari"], "1", False], [UA["android_chrome"], None, False]]
        out = run_node(script, cases)
        sure = dict(zip(names, out))
        for n in ("android_chrome", "samsung", "pc_chrome", "chrome_empty_brands"):
            self.assertEqual(sure[n], [True, True], n)        # 확인한 환경: 저장한 값이 없으면 켬
        for n in ("iphone_safari", "iphone_chrome", "ipad_desktop", "mac_safari", "firefox"):
            self.assertEqual(sure[n], [False, False], n)      # 확인하지 못한 환경: 기본 끔
        self.assertEqual(out[len(names):], [[True, False], [True, True], [False, True], [False, False]])   # 저장값 우선, MSE 없음은 끔

    def test_query_and_store(self):
        script = nat_factory() + """
const run = () => { const e = make({ nav: %s, saved: null, mse: true }), out = [];
  for (const [rot, fx, fy] of [[0, 1, 1], [90, 1, 1], [0, -1, 1], [180, 1, -1]]) { Object.assign(e.viewRot, { rot, fx, fy }); out.push(e.nat.query()); }
  Object.assign(e.viewRot, { rot: 0, fx: 1, fy: 1 }); e.nat.setOn(false); out.push(e.store["homecam.realfull"]);
  Object.assign(e.viewRot, { rot: 90 }); out.push(e.nat.query());
  e.nat.setOn(true); out.push(e.store["homecam.realfull"], e.nat.query());
  return out; };""" % json.dumps(UA["android_chrome"])
        self.assertEqual(run_node(script, []), ["", "&rot=90&fh=0&fv=0", "&rot=0&fh=1&fv=0", "&rot=180&fh=0&fv=1",
                                                "0", "", "1", "&rot=90&fh=0&fv=0"])


@unittest.skipUnless(NODE, "node 가 없음")
class RealFullReconnectTest(unittest.TestCase):
    """회전 "자동"으로 자세가 바뀌면 2초 동안 그대로일 때만 다시 연결한다(흔들려도 자주 끊지 않음). 직접 바꾸면 바로.
    정지·통화 중에는 다시 연결하지 않는다. 90°·270°에서 브라우저가 행렬을 따르지 않으면 이번 페이지는 지금 방식으로."""

    def run_steps(self, steps, choice="auto", paused=False, pc=False):
        script = nat_factory() + """
const run = (c) => { const e = make({ nav: %s, saved: null, mse: true });
  Object.assign(e.viewRot, { rot: 90, choice: c.choice }); e.player.live(); e.player.lives = 0;
  e.livePause.on = c.paused;
  for (const [rot, ms, now] of c.steps) { e.viewRot.rot = rot; e.nat.check(now); e.advance(ms); }
  return [e.player.lives, e.nat.asked]; };""" % json.dumps(UA["android_chrome"])
        if pc:
            assert "call = { pc: null }" in script
            script = script.replace("call = { pc: null }", "call = { pc: {} }")
        return run_node(script, {"steps": steps, "choice": choice, "paused": paused})

    def test_settle(self):
        # 상태는 1초마다 온다(그때마다 check). 90 → 270 → 90 으로 흔들리면 다시 연결하지 않는다
        self.assertEqual(self.run_steps([[270, 1000, None], [90, 1000, None], [270, 1000, None], [90, 3000, None]]), [0, "90,1,1"])
        # 270 이 그대로면 2초 뒤 한 번만
        self.assertEqual(self.run_steps([[270, 1000, None]] * 6), [1, "270,1,1"])
        # 0° 로 바뀌면(rot 없이) 한 번
        self.assertEqual(self.run_steps([[0, 1000, None]] * 4), [1, None])
        # 직접 고른 각도·직접 바꿈(now)은 바로
        self.assertEqual(self.run_steps([[270, 0, None]], choice=180), [1, "270,1,1"])
        self.assertEqual(self.run_steps([[270, 0, True]]), [1, "270,1,1"])
        # 정지·통화 중에는 다시 연결하지 않는다
        self.assertEqual(self.run_steps([[270, 1000, None]] * 4, paused=True)[0], 0)
        self.assertEqual(self.run_steps([[270, 1000, None]] * 4, pc=True)[0], 0)

    def test_verify(self):
        script = nat_factory() + """
const run = (cases) => cases.map(([rot, size, vw, vh]) => { const e = make({ nav: %s, saved: null, mse: true });
  e.viewRot.rot = rot; e.player.live(); e.nat.set(`${rot},0,0`, 1, size); e.player.lives = 0;
  e.video.videoWidth = vw; e.video.videoHeight = vh; e.nat.verify();
  return [e.nat.broken, e.player.lives, e.nat.asked, !!e.nat.cur()]; });""" % json.dumps(UA["android_chrome"])
        out = run_node(script, [[90, "720,480", 480, 720], [90, "720,480", 720, 480], [270, "720,480", 720, 480],
                                [180, "720,480", 720, 480], [90, None, 720, 480], [90, "720,480", 0, 0]])
        self.assertEqual(out[0], [None, 0, "90,1,1", True])          # 따름: 가로·세로가 바뀜
        self.assertEqual(out[1], ["ignored", 1, None, False])        # 따르지 않음: 지금 방식으로 다시 연결
        self.assertEqual(out[2], ["ignored", 1, None, False])
        self.assertEqual(out[3], [None, 0, "180,1,1", True])         # 180° 는 크기로 알 수 없음(확인한 환경만 기본 켬)
        self.assertEqual(out[4], [None, 0, "90,1,1", True])          # 크기를 모르면 그대로(옛 RPi)
        self.assertEqual(out[5], [None, 0, "90,1,1", True])          # 아직 크기를 모름


@unittest.skipUnless(NODE, "node 가 없음")
class BreathTwoLineTest(unittest.TestCase):
    """영상 위 호흡 배지 두 줄. 첫 줄: 측정 중이면 "호흡 추정 32.4회/분", 아니면 지난 값을 회색·작게 "(40초 전)"과 함께
    (사용자 결정 2027-01-01. 예전의 "MEASURING 이 아니면 숫자를 지운다"를 바꿈. 시점 없이 숫자만 보이는 때는 없음), 잰 값이 없으면 "— 회/분".
    둘째 줄: 상태·지난 시간("마지막 측정"은 첫 줄에 지난 값이 있으면 뺌)·"참고용"(·"시험 설정")"""

    def fns(self):
        s = app_src()
        return (re.search(r"^const bpmDp = .*?\n^const bpmText = .*?\n", s, re.S | re.M).group(0)
                + "".join(re.search(rf"^function {n}\(.*?^\}}\n", s, re.S | re.M).group(0) for n in ("breathAgo", "agoText", "breathLast")))

    def test_ago(self):
        out = run_node(self.fns() + "\nconst run = (cases) => cases.map(([s, x]) => breathAgo(s, x));",
                       [[{"kind": "measured", "ago_ms": 40000}, 0], [{"kind": "moved", "ago_ms": 9500}, 600],
                        [{"kind": "measured", "ago_ms": 0}, 0], [{"kind": "moved", "ago_ms": 125000}, 0],
                        [{"kind": "measured", "ago_ms": 3900000}, 0], [{"kind": "measured", "ago_ms": 7200000}, 0], [None, 0],
                        [{"kind": "x", "ago_ms": 1}, 0], [{"kind": "moved", "ago_ms": -5}, 0], [{"kind": "moved"}, 0],
                        [{"kind": "moved", "ago_ms": 1000}, -5000]])
        self.assertEqual(out, ["마지막 측정 40초 전", "마지막 움직임 10초 전", "마지막 측정 0초 전", "마지막 움직임 2분 전",
                               "마지막 측정 1시간 5분 전", "마지막 측정 2시간 전", "", "", "", "", "마지막 움직임 1초 전"])

    def test_last(self):
        out = run_node(self.fns() + "\nconst run = (cases) => cases.map(([l, x]) => breathLast(l, x));",
                       [[{"bpm": 31.6, "tuned": False, "ago_ms": 40000}, 0], [{"bpm": 32, "tuned": True, "ago_ms": 59000}, 2500],
                        [{"bpm": 32, "ago_ms": 3900000}, 0], [None, 0], [{"bpm": "32", "ago_ms": 1}, 0], [{"bpm": 32}, 0],
                        [{"bpm": 34.75, "dp": 2, "ago_ms": 10000}, 0], [{"bpm": 34.7, "dp": 1, "ago_ms": 10000}, 0],
                        [{"bpm": 34.7, "dp": 3, "ago_ms": 10000}, 0], [{"bpm": 34.7, "dp": "2", "ago_ms": 10000}, 0]])
        self.assertEqual(out, [{"text": "호흡 추정 31.6회/분 (40초 전)", "tuned": False},
                               {"text": "호흡 추정 32.0회/분 (1분 전)", "tuned": True},     # 60초가 지나도 남고 화면에서 늘어남
                               {"text": "호흡 추정 32.0회/분 (1시간 5분 전)", "tuned": False}, None, None, None,
                               {"text": "호흡 추정 34.75회/분 (10초 전)", "tuned": False},   # 새 앱: 둘째 자리
                               {"text": "호흡 추정 34.7회/분 (10초 전)", "tuned": False},    # 옛 앱: 34.70 으로 지어내지 않음
                               {"text": "호흡 추정 34.7회/분 (10초 전)", "tuned": False},
                               {"text": "호흡 추정 34.7회/분 (10초 전)", "tuned": False}])

    def test_now_text(self):
        """측정 중 숫자도 서버의 자릿수(bpm_dp)대로. 옛 앱(bpm_dp 없음)은 첫째 자리"""
        out = run_node(self.fns() + "\nconst run = (cases) => cases.map(([b, d]) => bpmText(b, d));",
                       [[34.75, 2], [34.7, 1], [34.7, None], [35, 2], [199.99, 2]])
        self.assertEqual(out, ["34.75", "34.7", "34.7", "35.00", "199.99"])

    def test_badge(self):
        s = app_src()
        html = (WEB / "index.html").read_text(encoding="utf-8")
        css = (WEB / "style.css").read_text(encoding="utf-8")
        self.assertIn('<span class="breath-rate" id="breath-rate"><span class="sr-only" id="breath-rate-sr"></span><span id="breath-rate-text"></span></span>'
                      '<span class="breath-line"><span id="breath-text" role="status" aria-live="polite"></span>'
                      '<span id="breath-left" aria-hidden="true"></span><span id="breath-ago" aria-hidden="true"></span><span id="breath-note"></span></span>', html)
        for line in ('const old = c && !num ? breathLast(c.last, extra) : null;',
                     'const rate = num ? `호흡 추정 ${bpmText(c.bpm, c.bpm_dp)}회/분` : old ? old.text : "호흡 추정 — 회/분";',
                     'const tuned = num ? c.tuned === true : !!old && old.tuned;',
                     'let main = num ? BREATH_TEXT.MEASURING : why || (c && BREATH_TEXT[c.state]) || "", left = "";',
                     'const ago = c && !num && !(old && c.since?.kind === "measured") ? breathAgo(c.since, extra) : "";',
                     'setText($("breath-rate-text"), rate); setText($("breath-rate-sr"), old ? "지난 값: " : "");',   # 화면 읽기: 지난 값
                     '$("breath-rate").classList.toggle("old", !!old);',
                     'setText($("breath-note"), ` · 참고용${tuned ? " · 시험 설정" : ""}`);',                          # 참고용은 늘
                     '$("breath-ref").hidden = !c;',
                     'return { state: "OFFLINE", since: b.since };',                                                    # 끊기면 지난 값 없음
                     'OFFLINE: "호흡 연결 끊김, 직접 확인"'):
            self.assertIn(line, s)
        self.assertIn(".breath-rate.old { font-weight: 400; font-size: .86em; color: #b9b9b9; }", css)   # 색만이 아니라 크기·굵기도
        # MOVING·settling: 멈춤 문구 대신 자리 잡기 문구(손님도 같은 tick 을 씀). 다른 MOVING 까닭은 그대로
        self.assertIn('const BREATH_SETTLING = "이불이 자리 잡기를 기다리는 중";', s)
        self.assertIn(': c && c.state === "MOVING" && c.reason === "settling" ? BREATH_SETTLING : null;', s)
        for bad in ("확인됨", "정상", "안전"):
            self.assertNotIn(bad, re.search(r"^function breathAgo.*?^const BREATH_NO_SIGNAL = .*?;\n", s, re.S | re.M).group(0))


@unittest.skipUnless(NODE, "node 가 없음")
class BreathGraphTest(unittest.TestCase):
    """호흡 추정 그래프(관리자만): 30초 넘게 빈 곳·경계·시험 설정에서 선을 끊는다. 점 글자는 자릿수대로.
    참고용·빈 곳 안내·다시 켜면 사라짐을 늘 적고, 정상 범위·경고·초록은 없다"""

    def src(self):
        s = (WEB / "app-breathgraph.js").read_text(encoding="utf-8")
        cut = s.index("const breathGraph = {")
        return ("const pad = (n) => String(n).padStart(2, '0');"
                "function fmtTime(ms, withSec = true) { const d = new Date(ms); return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}${withSec ? ':' + pad(d.getUTCSeconds()) : ''}`; }"
                "function fmtDay() { return '오늘'; }\n" + s[s.index("const BS_SPANS"):cut])

    def test_segments(self):
        P = lambda t, v=30, tu=0, dp=1: [t * 1000, v, v - 1, v + 1, 10, dp, tu]
        pts = [P(0), P(10), P(20), P(60), P(70), P(110), P(120, tu=1), P(130, tu=1), P(140), "x", [1, 2]]
        out = run_node(self.src() + "\nconst run = ([p, m]) => bsSegments(p, m, 10).map((s) => s.map((q) => q[0] / 1000));",
                       [pts, [65000]])
        # 빈 묶음 3개(30초) 이상이면 끊음(20→60, 70→110). 경계(65초)가 묶음 60 안에 있어 그 앞에서 끊음. 시험 설정 바뀜에서 끊음
        self.assertEqual(out, [[0, 10, 20], [60], [70], [110], [120, 130], [140]])
        same = run_node(self.src() + "\nconst run = ([p, m]) => bsSegments(p, m, 10).map((s) => s.length);",
                        [[P(50), P(60), P(60)], [65000]])
        self.assertEqual(same, [1, 1, 1])                                        # 경계로 닫힌 같은 시작 시각 묶음은 잇지 않음
        out = run_node(self.src() + "\nconst run = ([p, m]) => bsSegments(p, m, 10).map((s) => s.length);",
                       [[P(0), P(40), P(70)], []])
        self.assertEqual(out, [1, 2])                                            # 빈 30초(묶음 3개)는 끊고, 빈 20초는 잇는다
        one = run_node(self.src() + "\nconst run = ([p, s]) => bsSegments(p, [], s).map((x) => x.length);",
                       [[P(0), P(1), P(2), P(31), P(63)], 1])
        self.assertEqual(one, [4, 1])                                             # 1초 값: 28초 빈 것(2→31)은 잇고 31초(31→63)는 끊음
        agg = run_node(self.src() + "\nconst run = ([p, s]) => bsSegments(p, [], s).map((x) => x.length);",
                       [[P(0), P(900), P(2700)], 900])
        self.assertEqual(agg, [2, 1])                                            # 묶은 기간: 빈 묶음 하나라도 있으면 끊음

    def test_text_and_range(self):
        out = run_node(self.src() + "\nconst run = (cs) => [bsPointText(cs[0]), bsPointText(cs[1]), bsYRange(cs.slice(0, 2)), bsYRange([]), bsPointText(cs[2])];",
                       [[0, 34.75, 34.5, 35.02, 9, 2, 0], [10000, 34.7, 34.1, 35.3, 10, 1, 1], [11000, 34.5, 34.5, 34.5, 1, 2, 0]])
        self.assertEqual(out[4], "오늘 00:00:11 · 호흡 추정 34.50회/분")               # 1초 값: 범위 없이
        self.assertEqual(out[0], "오늘 00:00:00 · 호흡 추정 34.75회/분 (34.50~35.02, 9번 잼)")
        self.assertEqual(out[1], "오늘 00:00:10 · 호흡 추정 34.7회/분 (34.1~35.3, 10번 잼) · 시험 설정")   # 옛 앱: 첫째 자리
        self.assertEqual((out[2], out[3]), ([30, 40], [20, 40]))

    def test_page(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        css = (WEB / "style.css").read_text(encoding="utf-8")
        js = (WEB / "app-breathgraph.js").read_text(encoding="utf-8")
        box = html[html.index('<details class="bs" id="bs-box">'):html.index("</details>", html.index('id="bs-box"'))]
        for t in ("참고용, 의료기기 아님", "빈 곳은 재지 못한 시간(숨이 멈춘 것이 아님)", "최근 7일. 전원이 갑자기 끊기면 오늘 것은 사라질 수 있음"):
            self.assertIn(t, box)
        self.assertIn("body.guest .bs,", css)                                    # 손님에게 숨김(경로도 403)
        self.assertNotIn("innerHTML", js)
        for bad in ("정상", "안전", "확인됨", "경고", "green", "#0f0", "--accent)", "Notification", "Audio", "vibrate"):
            self.assertNotIn(bad, js + box, bad)
        self.assertIn("const BS_POLL_MS = 10000;", js)
        self.assertIn('"breathgraph"', (WEB / "app-start.js").read_text(encoding="utf-8"))


@unittest.skipUnless(NODE, "node 가 없음")
class BreathTuneTest(unittest.TestCase):
    """호흡 측정 시험 설정(breath_tune): 기본값·범위·빠른 선택은 공기계의 breath_tune_spec 에서 읽는다(계약 2027-01-01).
    웹에는 이름·설명·증가 단위만. 웹이 모르는 키·spec 에 없는(틀린) 키의 칸은 숨기고, 그 저장 값은 그대로 둔다.
    칸 → 보낼 값(바꾼 값만, 없으면 null), 범위·순서·주기 수(cycles) 검사. "시험 설정"은 둘째 줄, "참고용, 의료기기 아님"은 그대로"""

    @staticmethod
    def spec():
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sim"))
        import camsim
        return camsim

    def src(self):
        s = app_src()
        return (re.search(r"^const TUNE = \[.*?^const tuneForm = \{.*?^\};\n", s, re.S | re.M).group(0)
                + re.search(r"^function canonJson\(v\) \{.*?^\}\n", s, re.S | re.M).group(0))

    def test_same_keys_as_sim(self):
        camsim = self.spec()
        out = run_node(self.src() + "\nconst run = () => TUNE.map((t) => t.k);", [])
        self.assertEqual(set(out), set(camsim.BREATH_TUNE))                     # 웹이 이름을 가진 키 = 계약 키
        self.assertIn('{ k: "settle", name: "이불이 가라앉을 때까지 살피기", desc: "움직인 뒤 이불이 천천히 움직인 부분을 빼고 잼", step: null },', app_src())

    def test_rows_from_spec(self):
        camsim = self.spec()
        spec = camsim.tune_spec()
        script = self.src() + "\nconst run = (specs) => specs.map((sp) => { const r = tuneRows(sp); return r && r.map((t) => [t.k, t.def, t.min ?? null, t.max ?? null, !!t.int, !!t.bool]); });"
        broken = json.loads(json.dumps(spec))
        broken["keys"]["confirm"] = {"type": "int", "default": 3, "min": 5, "max": 1}     # 틀린 키: 숨김
        broken["keys"]["future_key"] = {"type": "int", "default": 1, "min": 0, "max": 2}  # 웹이 모름: 숨김
        del broken["keys"]["calm_s"]                                                       # spec 에 없음: 숨김
        out = run_node(script, [spec, broken, None, {"keys": []}, {}])
        self.assertEqual(out[0][0], ["points", 300, 100, 600, True, False])
        self.assertEqual(out[0][-2:], [["join", False, None, None, False, True], ["settle", False, None, None, False, True]])
        self.assertEqual(len(out[0]), len(camsim.BREATH_TUNE))
        keys = [r[0] for r in out[1]]
        self.assertFalse({"confirm", "future_key", "calm_s"} & set(keys))
        self.assertEqual(out[2:], [None, None, None])                             # spec 없음·틀림: 앱 업데이트 안내

    def test_value(self):
        camsim = self.spec()
        spec = camsim.tune_spec()
        script = self.src() + """
const run = ([spec, cases]) => { const list = tuneRows(spec); return cases.map(([vals, keep]) => {
  tuneForm.rows = list.map((t) => ({ t, input: { value: vals[t.k] === undefined ? "" : String(vals[t.k]) } }));
  tuneForm.keep = keep || {}; tuneForm.defs = Object.fromEntries(list.map((t) => [t.k, t.def]));
  return tuneForm.value();
}); };
"""
        out = run_node(script, [spec, [[{}], [{"confirm": 2, "min_amp_px": "0.02", "join": "true"}], [{"join": "false"}],
                                       [{"confirm": 0}], [{"confirm": 2.5}], [{"points": 601}], [{"move_px": 0.5}],
                                       [{"window_min_s": 20, "window_max_s": 12}], [{"window_min_s": 18, "window_max_s": 30}],
                                       [{"bpm_min": 30, "bpm_max": 40}], [{"bpm_min": 40, "bpm_max": 40}],
                                       [{"window_min_s": 10, "bpm_min": 11}], [{"window_min_s": 10, "bpm_min": 12}],
                                       [{"bpm_min": "abc"}], [{}, {"future_key": 1}], [{"confirm": 2}, {"future_key": 1}]]])
        self.assertEqual(out[0], {"obj": None, "msg": ""})                                      # 모두 기본 = null
        self.assertEqual(out[1], {"obj": {"min_amp_px": 0.02, "confirm": 2, "join": True}, "msg": ""})
        self.assertEqual(out[2]["obj"], {"join": False})
        for i in (3, 4, 5, 6, 13):
            self.assertIn("범위를 벗어난 값", out[i]["msg"], i)
        self.assertIn("모으는 시간은", out[7]["msg"])
        self.assertEqual(out[8]["msg"], "")
        self.assertEqual(out[9]["msg"], "")
        self.assertEqual(out[10]["msg"], "범위를 벗어난 값: 호흡수 범위(최소)")   # 지금 범위로는 순서 오류보다 범위 오류가 먼저
        self.assertEqual(out[11]["msg"], "모으는 시간이 짧아 숨이 두 번도 들어가지 않습니다. 모으는 시간이나 최소 호흡수를 올려 주세요")
        self.assertEqual(out[12]["msg"], "")                                                    # 10초 × 12회/분 / 60 = 2
        self.assertEqual(out[14]["obj"], {"future_key": 1})                                     # 칸 없는 저장 값은 그대로 보냄
        self.assertEqual(out[15]["obj"], {"future_key": 1, "confirm": 2})
        # 웹의 검사가 camsim(앱 흉내)의 오류와 같은지: 웹이 통과시키면 camsim 도 통과, 웹이 막으면 camsim 도 막음
        cases = [{"confirm": 2}, {"window_min_s": 20, "window_max_s": 12}, {"bpm_min": 40, "bpm_max": 40},
                 {"window_min_s": 10, "bpm_min": 11}, {"window_min_s": 10, "bpm_min": 12}, {"points": 601}]
        web = run_node(script, [spec, [[c] for c in cases]])
        for c, w in zip(cases, web):
            self.assertEqual(w["msg"] == "", camsim.tune_error(c) is None, c)
        same = run_node(self.src() + "\nconst run = () => [canonJson({ b: 1, a: 2 }) === canonJson({ a: 2, b: 1 }), canonJson(null), canonJson({})];", [])
        self.assertEqual(same, [True, "null", "{}"])

    def test_text_and_rules(self):
        s = app_src()
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertIn('setText($("breath-note"), ` · 참고용${tuned ? " · 시험 설정" : ""}`);', s)   # 시험 설정은 둘째 줄
        self.assertIn("참고용, 의료기기 아님", html)                                            # 그대로
        self.assertIn('const TUNE_WARN = "기준을 느슨하게 하면 빈 침대에서도 숫자가 나올 수 있습니다";', s)
        self.assertIn('const TUNE_SLOW_WARN = "12보다 낮추면 숨이 아닌 느린 흔들림도 숫자가 될 수 있습니다";', s)
        self.assertIn("if (hint) hint.hidden = !(on && Number(input.value) < TUNE_SLOW_BPM);", s)
        self.assertIn("const tuneList = settingsData.breath_tune !== undefined ? tuneRows(settingsData.breath_tune_spec) : null;", s)
        self.assertIn("호흡 측정 시험 설정은 공기계 앱을 업데이트해야 쓸 수 있습니다", s)
        self.assertIn('if ("breath_tune" in out && tuneForm.bad) return updateSaveBar(', s)
        self.assertIn('const TUNE_PRESETS = [["큰 숨", "big_breath"], ["작은 숨", "small_breath"]];', s)
        self.assertIn('if (vals === null) b.title = "값 준비 중";', s)
        self.assertNotIn('"breath_tune_spec"', s.replace('settingsData.breath_tune_spec', ''))  # spec 은 저장할 때 보내지 않음(data-path 없음)
        self.assertNotIn("breath_tune", html)                                                   # 설정 탭(관리자)에서만 만든다


@unittest.skipUnless(NODE, "node 가 없음")
class CinemaFullOneTest(unittest.TestCase):
    """시네마 뷰와 전체 보기는 하나만(사용자 요청). bigView 를 그대로 불러 가짜 DOM 에서 누르는 길마다 본다.
    결과: [시네마, 전체 보기, 시네마 aria-pressed, 전체 aria-pressed, 기억 값]"""

    def test_paths(self):
        s = app_src()
        bv = re.search(r"^const bigView = \{.*?^\};\n", s, re.S | re.M).group(0)
        script = """
const sets = () => { const x = new Set(); return { contains: (k) => x.has(k), add: (k) => x.add(k), remove: (k) => x.delete(k),
  toggle: (k, on) => (on ? x.add(k) : x.delete(k)) }; };
const els = {}; const $ = (id) => els[id] || (els[id] = { attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, classList: sets() });
let fsEl = null, mode = "ok", pendingRes = null;
const document = { body: { classList: sets() }, get fullscreenElement() { return fsEl; },
  exitFullscreen: async () => { fsEl = null; bigView.sync(); } };
const playerEl = { classList: sets(), requestFullscreen() {
  if (mode === "ok") { fsEl = playerEl; bigView.sync(); return Promise.resolve(); }
  if (mode === "fail") return Promise.reject(new Error("no"));
  return new Promise(() => {});   // late: 답하지 않음(뒤에 손으로 전체 화면이 됨)
} };
const history = { state: null, pushState(st) { this.state = st; }, back() { this.state = null; bigView.exitPseudo(true); } };
const localStorage = { v: {}, setItem(k, v) { this.v[k] = v; }, getItem(k) { return this.v[k] ?? null; } };
const screen = {}; const viewRot = { side: false }; const fullMode = { side: "pseudo" };
const fitAll = () => {}; const fullDiag = { start() {} }; const natWatch = { sync() {} }; const nat = { cur: () => null };
const lockTarget = () => null;
const setTimeout = (f) => globalThis.setTimeout(f, 1);
const tick = () => new Promise((r) => globalThis.setTimeout(r, 20));
""" + bv + """
const st = () => [bigView.isCinema(), bigView.isFull(), $("btn-cinema").attrs["aria-pressed"] ?? "false",
  $("btn-full").attrs["aria-pressed"] ?? "false", localStorage.v["homecam.cinema"] ?? null];
const reset = (m) => { mode = m; fsEl = null; bigView.pseudo = false; bigView.want = null; bigView.wasFull = false;
  document.body.classList.remove("cinema"); localStorage.v = {}; for (const k in els) els[k].attrs = {}; };
async function scenario(name) {
  const out = [];
  if (name === "cinema->full->exit") {
    reset("ok"); await bigView.toggleCinema(); out.push(st());
    await bigView.toggleFull(); out.push(st());
    await bigView.toggleFull(); out.push(st());
  } else if (name === "full->cinema->cinema") {
    reset("ok"); await bigView.toggleFull(); out.push(st());
    await bigView.toggleCinema(); out.push(st());
    await bigView.toggleCinema(); out.push(st());
  } else if (name === "pseudo: cinema->full->back") {
    reset("fail"); await bigView.toggleCinema(); await bigView.toggleFull(); await tick(); out.push(st(), [bigView.pseudo]);
    history.back(); out.push(st());
    await bigView.toggleFull(); await tick(); await bigView.toggleCinema(); out.push(st(), [bigView.pseudo]);
  } else if (name === "late: cinema while waiting, then fullscreen arrives") {
    reset("late"); bigView.toggleFull(); await bigView.toggleCinema(); await tick(); out.push(st(), [bigView.pseudo]);
    fsEl = playerEl; bigView.sync(); await tick(); out.push(st());
  } else if (name === "late: no change, pseudo then real") {
    reset("late"); await bigView.toggleCinema(); bigView.toggleFull(); await tick(); out.push(st(), [bigView.pseudo]);
    fsEl = playerEl; bigView.sync(); out.push(st(), [bigView.pseudo]);
    fsEl = null; bigView.sync(); out.push(st());          // Esc·시스템 버튼으로 나옴: 보통 화면
  }
  return out;
}
const run = async (names) => { const r = []; for (const n of names) r.push(await scenario(n)); return r; };
"""
        names = ["cinema->full->exit", "full->cinema->cinema", "pseudo: cinema->full->back",
                 "late: cinema while waiting, then fullscreen arrives", "late: no change, pseudo then real"]
        out = self.run_async(script, names)
        C, F, N = [True, False, "true", "false", "1"], [False, True, "false", "true", "0"], [False, False, "false", "false", "0"]
        self.assertEqual(out[0], [C, F, N])                                  # 전체 보기에서 나오면 시네마로 되돌리지 않음
        self.assertEqual(out[1], [[False, True, "false", "true", None], C, N])
        self.assertEqual(out[2], [F, [True], N, C, [False]])                 # 화면 덮기도 같은 규칙, 뒤로 가기
        self.assertEqual(out[3], [C, [False], C])                           # 늦게 된 전체 화면보다 나중에 고른 시네마
        self.assertEqual(out[4], [F, [True], F, [False], N])

    def run_async(self, script, cases):
        r = subprocess.run([NODE, "-e", script + """
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
run(cases).then((x) => process.stdout.write(JSON.stringify(x)));
"""], input=json.dumps(cases), capture_output=True, text=True, encoding="utf-8", timeout=30)
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        return json.loads(r.stdout)

    def test_handlers(self):
        s = app_src()
        self.assertIn('$("btn-cinema").addEventListener("click", () => bigView.toggleCinema());', s)
        self.assertIn('if (k === "t") { e.preventDefault(); bigView.toggleCinema(); }', s)
        self.assertIn('$("btn-full").addEventListener("click", () => bigView.toggleFull());', s)
        self.assertIn("bigView.toggleFull(); }\n  else lastTap", s)               # 두 번 누르기도 같은 길


if __name__ == "__main__":
    unittest.main()
