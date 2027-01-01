"""
cpu.py — CPU temperature sensor.

Reads from sysfs thermal zone. Returns raw millidegrees C — no
interpretation or formatting.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_CPU_TEMP_PATH = Path("/sys/class/thermal/thermal_zone0/temp")


def read_cpu_millidegrees() -> int | None:
    try:
        return int(_CPU_TEMP_PATH.read_text(encoding=TEXT_ENCODING).strip())
    except Exception:
        logger.warning("read_cpu_millidegrees: failed to read %s", _CPU_TEMP_PATH, exc_info=True)
        return None
