"""RPi 자체 상태(상태 화면용). Linux 가 아니면 값은 null."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time

_lock = threading.Lock()
_throttled: tuple[float, str | None] = (0.0, None)


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return None


def _mem() -> dict:
    raw = _read("/proc/meminfo")
    if not raw:
        return {}
    vals = {}
    for line in raw.splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable"):
            vals[k] = int(v.split()[0]) * 1024
    return {"mem_total_bytes": vals.get("MemTotal"), "mem_available_bytes": vals.get("MemAvailable")}


def _rss() -> int | None:
    raw = _read("/proc/self/status")
    if not raw:
        return None
    for line in raw.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return None


def throttled() -> str | None:
    """`vcgencmd get_throttled` 결과(HW-05). 60초 동안 캐시한다."""
    global _throttled
    with _lock:
        at, val = _throttled
        if time.monotonic() - at < 60 and at:
            return val
        val = None
        exe = shutil.which("vcgencmd")
        if exe:
            try:
                out = subprocess.run([exe, "get_throttled"], capture_output=True, text=True, timeout=3).stdout
                val = out.strip().partition("=")[2] or None
            except (OSError, subprocess.SubprocessError):
                val = None
        _throttled = (time.monotonic(), val)
        return val


def snapshot() -> dict:
    temp = _read("/sys/class/thermal/thermal_zone0/temp")
    up = _read("/proc/uptime")
    try:
        load = os.getloadavg()[0]
    except (OSError, AttributeError):
        load = None
    return {
        "cpu_temp_c": round(int(temp) / 1000, 1) if temp and temp.isdigit() else None,
        "uptime_s": int(float(up.split()[0])) if up else None,
        "load1": round(load, 2) if load is not None else None,
        "server_rss_bytes": _rss(),
        "throttled": throttled(),
        **_mem(),
    }
