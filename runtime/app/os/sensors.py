"""
sensors.py — raw OS-level reads.

Single responsibility: read directly from sysfs, procfs, and system
commands. Returns raw values only — no interpretation, no formatting.
Nothing above this layer touches the OS directly.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from app.constants import TEXT_ENCODING

_CPU_TEMP_PATH = Path("/sys/class/thermal/thermal_zone0/temp")
_UPTIME_PATH   = Path("/proc/uptime")

_OS_CMD_TIMEOUT_S      = 5  # ceiling on quick OS query commands (lsusb, pgrep)
_GPS_SENTENCE_TIMEOUT_S = 5  # max wait for a valid GPGGA sentence


def read_cpu_millidegrees() -> int | None:
    try:
        return int(_CPU_TEMP_PATH.read_text().strip())
    except Exception:
        return None


def read_uptime_seconds() -> float | None:
    try:
        return float(_UPTIME_PATH.read_text().split()[0])
    except Exception:
        return None


def usb_device_present(usb_id: str) -> bool:
    try:
        result = subprocess.run(
            ["lsusb"], capture_output=True, text=True,
            encoding=TEXT_ENCODING, timeout=_OS_CMD_TIMEOUT_S,
        )
        return usb_id.lower() in result.stdout.lower()
    except Exception:
        return False


def process_running(name: str) -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-x", name], capture_output=True, timeout=_OS_CMD_TIMEOUT_S,
        )
        return result.returncode == 0
    except Exception:
        return False


def file_age_seconds(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def read_gps_fix(device: Path) -> bool:
    try:
        with open(device, "rb") as f:
            deadline = time.monotonic() + _GPS_SENTENCE_TIMEOUT_S
            while time.monotonic() < deadline:
                line = f.readline().decode("ascii", errors="ignore").strip()
                if line.startswith("$GPGGA"):
                    parts = line.split(",")
                    return len(parts) > 6 and parts[6] not in ("", "0")
        return False
    except Exception:
        return False
