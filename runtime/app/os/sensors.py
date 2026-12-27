"""
sensors.py — raw OS-level reads.

Single responsibility: read directly from sysfs, procfs, and system
commands. Returns raw values only — no interpretation, no formatting.
Nothing above this layer touches the OS directly.
"""

from __future__ import annotations

import logging
import select
import subprocess
import time
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_CPU_TEMP_PATH = Path("/sys/class/thermal/thermal_zone0/temp")
_UPTIME_PATH   = Path("/proc/uptime")

_OS_CMD_TIMEOUT_S      = 5  # ceiling on quick OS query commands (lsusb, pgrep)
_GPS_SENTENCE_TIMEOUT_S = 5  # max wait for a valid GPGGA sentence


def read_cpu_millidegrees() -> int | None:
    try:
        return int(_CPU_TEMP_PATH.read_text().strip())
    except Exception:
        logger.warning("read_cpu_millidegrees: failed to read %s", _CPU_TEMP_PATH, exc_info=True)
        return None


def read_uptime_seconds() -> float | None:
    try:
        return float(_UPTIME_PATH.read_text().split()[0])
    except Exception:
        logger.warning("read_uptime_seconds: failed to read %s", _UPTIME_PATH, exc_info=True)
        return None


def usb_device_present(usb_id: str) -> bool:
    try:
        result = subprocess.run(
            ["lsusb"], capture_output=True, text=True,
            encoding=TEXT_ENCODING, timeout=_OS_CMD_TIMEOUT_S,
        )
        return usb_id.lower() in result.stdout.lower()
    except Exception:
        logger.warning("usb_device_present: lsusb failed for id=%s", usb_id, exc_info=True)
        return False


def process_running(name: str) -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-x", name], capture_output=True, timeout=_OS_CMD_TIMEOUT_S,
        )
        return result.returncode == 0
    except FileNotFoundError:
        logger.error("process_running: pgrep not found — install the procps package")
        return False
    except Exception:
        logger.warning("process_running: pgrep failed for process=%s", name, exc_info=True)
        return False


def file_age_seconds(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def read_gps_fix(device: Path) -> bool:
    # UNVERIFIED: readline() on a raw serial fd blocks until a '\n' arrives.
    # select.select() enforces a per-call timeout so a slow/stuck GPS device
    # cannot hold up the entire BLE data-pull response path indefinitely.
    try:
        with open(device, "rb") as f:
            deadline = time.monotonic() + _GPS_SENTENCE_TIMEOUT_S
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                ready, _, _ = select.select([f], [], [], remaining)
                if not ready:
                    break
                line = f.readline().decode("ascii", errors="ignore").strip()
                if line.startswith("$GPGGA"):
                    parts = line.split(",")
                    return len(parts) > 6 and parts[6] not in ("", "0")
        return False
    except Exception:
        logger.warning("read_gps_fix: failed to read GPS device %s", device, exc_info=True)
        return False
