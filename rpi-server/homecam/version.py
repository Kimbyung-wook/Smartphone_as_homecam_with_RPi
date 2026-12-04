"""버전과 빌드 일자.

- 버전: 저장소 루트 `VERSION`(단일 기준). 설치본은 install.sh 가 `/opt/homecam/VERSION`으로 복사한다
- 빌드 일자: install.sh 가 설치할 때 `/opt/homecam/BUILD_DATE`에 YYYY-MM-DD 로 적는다.
  저장소에서 바로 실행하면 파일이 없어 "dev"
"""

from __future__ import annotations

import re
from pathlib import Path

# 설치본: /opt/homecam(= homecam 패키지의 부모). 저장소: rpi-server(부모) → 저장소 루트(그 부모)
BASE = Path(__file__).resolve().parent.parent

VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]{1,20})?")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _first_line(path: Path) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline(64).strip()
    except OSError:
        return None


def read(base: Path = BASE) -> dict:
    version = "unknown"
    for p in (base / "VERSION", base.parent / "VERSION"):
        v = _first_line(p)
        if v is not None:
            if VERSION_RE.fullmatch(v):
                version = v
            break
    d = _first_line(base / "BUILD_DATE")
    build_date = d if d and DATE_RE.fullmatch(d) else "dev"
    return {"version": version, "build_date": build_date}


def label(info: dict) -> str:
    return f"{info['version']} (빌드 {info['build_date']})"
