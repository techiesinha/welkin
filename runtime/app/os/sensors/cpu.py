"""
cpu.py — CPU sensor reads.

Reads temperature, clock frequency, load average, and throttle/under-voltage
flags from sysfs and /proc. Returns raw values only — no interpretation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_CPU_TEMP_PATH     = Path("/sys/class/thermal/thermal_zone0/temp")
_CPU_FREQ_PATH     = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
_CPU_LOADAVG_PATH  = Path("/proc/loadavg")
_CPU_THROTTLE_PATH = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")

_KHZ_PER_MHZ            = 1000
_LOADAVG_FIELD_1MIN      = 0     # first space-separated field in /proc/loadavg
_THROTTLE_BIT_UV_NOW     = 0     # bit 0: under-voltage detected right now
_THROTTLE_BIT_UV_BOOT    = 16    # bit 16: under-voltage has occurred since last boot


@dataclass(frozen=True)
class CpuThrottle:
    """Under-voltage state decoded from the Pi firmware throttle register."""
    undervoltage_now:       bool  # bit 0: active right now
    undervoltage_this_boot: bool  # bit 16: occurred at any point since last boot


def read_cpu_millidegrees() -> int | None:
    try:
        return int(_CPU_TEMP_PATH.read_text(encoding=TEXT_ENCODING).strip())
    except Exception:
        logger.warning("read_cpu_millidegrees: failed to read %s", _CPU_TEMP_PATH, exc_info=True)
        return None


def read_cpu_freq_mhz() -> int | None:
    """Return current ARM clock frequency in MHz, or None if unreadable."""
    try:
        khz = int(_CPU_FREQ_PATH.read_text(encoding=TEXT_ENCODING).strip())
        return khz // _KHZ_PER_MHZ
    except Exception:
        logger.warning("read_cpu_freq_mhz: failed to read %s", _CPU_FREQ_PATH, exc_info=True)
        return None


def read_cpu_load_1min() -> float | None:
    """Return the 1-minute load average from /proc/loadavg, or None if unreadable."""
    try:
        raw = _CPU_LOADAVG_PATH.read_text(encoding=TEXT_ENCODING)
        return float(raw.split()[_LOADAVG_FIELD_1MIN])
    except Exception:
        logger.warning("read_cpu_load_1min: failed to read %s", _CPU_LOADAVG_PATH, exc_info=True)
        return None


def read_cpu_throttle() -> CpuThrottle | None:
    """Return under-voltage state from the Pi firmware throttle register.

    Reads /sys/devices/platform/soc/soc:firmware/get_throttled (hex string).
    Returns None if the file is absent (non-Pi hardware or older firmware).
    Only bits 0 and 16 are examined — all other throttle bits are covered
    by the temperature band shown separately.
    """
    try:
        raw   = _CPU_THROTTLE_PATH.read_text(encoding=TEXT_ENCODING).strip()
        flags = int(raw, 16)
        return CpuThrottle(
            undervoltage_now       = bool(flags & (1 << _THROTTLE_BIT_UV_NOW)),
            undervoltage_this_boot = bool(flags & (1 << _THROTTLE_BIT_UV_BOOT)),
        )
    except FileNotFoundError:
        return None   # not a Pi, or firmware too old — not an error
    except Exception:
        logger.warning("read_cpu_throttle: failed to read %s", _CPU_THROTTLE_PATH, exc_info=True)
        return None
