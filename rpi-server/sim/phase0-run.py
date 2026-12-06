"""0단계 부하 실측(RT-31 변형) PC 쪽 실행: 시험 가~라를 차례로 돌리고 결과를 파일로 남긴다.

- 웹 비밀번호는 한 번만 묻는다(화면에 안 보임). 명령줄·파일에 남기지 않는다
- 가) 5분은 시청 없이 기다리기만 한다. 나)·다)·라)는 sim/loadview.py 를 10분씩 돌린다
- 시험 사이에 30초 쉰다(RPi 기록에서 구간을 나누기 쉽게). 시작·끝 시각을 찍는다
- 결과: --out 폴더에 phase0-<시험>.txt, 그리고 phase0-times.txt(시험별 시작·끝 시각)

사용(RPi 주소와 CA 는 인자로):
  python -X utf8 sim/phase0-run.py --url https://<RPi>:8443 --ca <RPi CA 인증서> --out <결과 폴더>
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent


def scenarios(u: str) -> list[tuple[str, int, list[str]]]:
    return [
        ("가", 300, []),
        ("나", 600, ["--live", f"{u},lq,1", "--live", f"{u},lq,2,b", "--live", f"{u},lq,2,c"]),
        ("다", 600, ["--live", f"{u},hq,1", "--live", f"{u},lq,2,b", "--live", f"{u},lq,2,c", "--media", f"{u},1"]),
        ("라", 600, ["--live", f"{u},hq,1", "--live", f"{u},hq,1,b", "--live", f"{u},hq,1,c"]),
    ]


def main():
    ap = argparse.ArgumentParser(description="0단계 부하 실측 PC 쪽 실행")
    ap.add_argument("--url", required=True, help="https://<RPi>:8443")
    ap.add_argument("--ca", required=True, help="RPi CA 인증서 파일")
    ap.add_argument("--out", required=True, help="결과 폴더")
    ap.add_argument("--only", help="이 시험만(예: 나,다)")
    ap.add_argument("--gap", type=int, default=30, help="시험 사이 쉬는 초")
    ap.add_argument("--secs", type=int, help="모든 시험 길이(초). PC 리허설용")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if not env.get("HOMECAM_PW"):
        env["HOMECAM_PW"] = getpass.getpass("웹 비밀번호: ")
    only = set(args.only.split(",")) if args.only else None
    times = open(out / "phase0-times.txt", "a", encoding="utf-8")
    todo = [(n, args.secs or t, e) for n, t, e in scenarios(args.url) if not only or n in only]
    total = sum(s[1] for s in todo) + args.gap * (len(todo) - 1)
    print(f"시험 {', '.join(s[0] for s in todo)}: 약 {total // 60}분 걸립니다. 중간에 끄려면 Ctrl+C", flush=True)
    for i, (name, secs, extra) in enumerate(todo):
        if i:
            time.sleep(args.gap)
        t0 = datetime.now()
        print(f"\n== {name}) 시작 {t0:%H:%M:%S} ({secs // 60}분)", flush=True)
        if not extra:
            time.sleep(secs)
            result = "시청 없음(기준선)\n"
        else:
            cmd = [sys.executable, "-X", "utf8", str(HERE / "loadview.py"), "--ca", args.ca,
                   "--seconds", str(secs), *extra]
            p = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8")
            result = p.stdout + (f"\n[오류 출력]\n{p.stderr}" if p.stderr.strip() else "")
            if p.returncode:
                print(f"loadview 가 끝 코드 {p.returncode} 로 끝남", flush=True)
        t1 = datetime.now()
        (out / f"phase0-{name}.txt").write_text(result, encoding="utf-8")
        times.write(f"{name}\t{t0:%H:%M:%S}\t{t1:%H:%M:%S}\n")
        times.flush()
        tail = result.strip().splitlines()[-1] if result.strip() else ""
        print(f"== {name}) 끝 {t1:%H:%M:%S}. {tail}", flush=True)
    print(f"\n모두 끝. 결과: {out}", flush=True)


if __name__ == "__main__":
    main()
