"""
health_report.py — human-readable system health for 'welkin health'.

Reads the same sources as the BLE health reader but formats them with
full units and precision rather than the 20-byte packet encoding.
Invoked by the welkin CLI — not run directly.
"""

from __future__ import annotations

import datetime
import logging
import os
import sys
from pathlib import Path

_RUNTIME_DIR = Path(__file__).resolve().parents[2]
_INSTALL_DIR = _RUNTIME_DIR.parent
if str(_RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(_RUNTIME_DIR))
if str(_INSTALL_DIR) not in sys.path:
    sys.path.insert(0, str(_INSTALL_DIR))

logging.disable(logging.CRITICAL)

from app.readers.config import Config           # noqa: E402
from app.readers import health as _health       # noqa: E402
from app.os import sensors                      # noqa: E402
from app import constants                       # noqa: E402
from common.locale.locale_en import (           # noqa: E402
    HEALTH_CPU_LABELS,
    HEALTH_BATTERY_UNKNOWN,
    HEALTH_BATTERY_FULL,
    LBL_HEALTH_ALERT,
    LBL_HEALTH_RADIO,
    LBL_HEALTH_SOFTWARE,
    LBL_HEALTH_SOFTWARE_NAME,
    LBL_HEALTH_GPS,
    LBL_HEALTH_BATTERY,
    LBL_HEALTH_UPTIME,
    LBL_CPU_TEMPERATURE,
    LBL_CPU_FREQUENCY,
    LBL_CPU_LOAD,
    LBL_CPU_UNDERVOLTAGE_NOW,
    LBL_CPU_UNDERVOLTAGE_BOOT,
    VAL_FAULT,
    VAL_OK,
    VAL_UP,
    VAL_DOWN,
    VAL_LOCKED,
    VAL_NO_FIX,
    VAL_YES,
    VAL_NO,
)

# Widest label is LBL_CPU_UNDERVOLTAGE_BOOT (30 chars); +2 for a readable gap.
_LABEL_WIDTH      = 32
_MILLIDEG_PER_DEG = 1000


def _cpu_label(code: str) -> str:
    return HEALTH_CPU_LABELS.get(code, code)


def _battery_label(code: str) -> str:
    if code == constants.BATTERY_UNKNOWN:
        return HEALTH_BATTERY_UNKNOWN
    if code == constants.BATTERY_FULL:
        return HEALTH_BATTERY_FULL
    try:
        low = int(code) * 10
        return f"{low}–{low + 9}%"
    except ValueError:
        return code


def _format_uptime(seconds: float) -> str:
    s = int(seconds)
    days,  s = divmod(s, 86400)
    hours, s = divmod(s, 3600)
    mins,  s = divmod(s, 60)
    parts: list[str] = []
    if days:  parts.append(f"{days}d")
    if hours: parts.append(f"{hours}h")
    if mins:  parts.append(f"{mins}m")
    parts.append(f"{s}s")
    return " ".join(parts)


def _row(label: str, value: str) -> str:
    return f"  {label:{_LABEL_WIDTH}}{value}"


def main() -> None:
    cfg  = Config.load()
    snap = _health.snapshot(cfg)

    millideg   = sensors.read_cpu_millidegrees()
    temp_str   = f"{millideg / _MILLIDEG_PER_DEG:.1f}°C" if millideg is not None else "unreadable"
    uptime_s   = sensors.read_uptime_seconds()
    uptime_str = _format_uptime(uptime_s) if uptime_s is not None else "unknown"

    freq_mhz  = sensors.read_cpu_freq_mhz()
    load_1min = sensors.read_cpu_load_1min()
    throttle  = sensors.read_cpu_throttle()
    cpu_count = os.cpu_count()

    alert_str = VAL_FAULT if snap.alert == constants.ALERT_FAULT else VAL_OK
    radio_str = VAL_UP    if snap.radio    == constants.RADIO_UP    else VAL_DOWN
    sw_str    = VAL_UP    if snap.software == constants.SOFTWARE_UP else VAL_DOWN
    _gps_base = VAL_LOCKED if snap.gps == constants.GPS_LOCKED else VAL_NO_FIX
    gps_str   = f"{_gps_base}({snap.gps_satellites})" if snap.gps_satellites is not None else _gps_base

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n{cfg.app_name} Health  —  {now}\n")
    print(_row(LBL_HEALTH_ALERT,   alert_str))
    print(_row(LBL_HEALTH_RADIO,   radio_str))
    print(_row(LBL_HEALTH_SOFTWARE, sw_str))
    if snap.decoder_name:
        print(_row(LBL_HEALTH_SOFTWARE_NAME, snap.decoder_name))
    print(_row(LBL_HEALTH_GPS,     gps_str))
    print(_row(LBL_HEALTH_BATTERY, _battery_label(snap.battery)))
    print()
    print(_row(LBL_CPU_TEMPERATURE, f"{temp_str}  ({_cpu_label(snap.cpu)})"))
    if freq_mhz is not None:
        print(_row(LBL_CPU_FREQUENCY, f"{freq_mhz} MHz"))
    if load_1min is not None:
        cores_str = f"  (of {cpu_count} cores)" if cpu_count else ""
        print(_row(LBL_CPU_LOAD, f"{load_1min:.2f}{cores_str}"))
    if throttle is not None:
        print(_row(LBL_CPU_UNDERVOLTAGE_NOW,  VAL_YES if throttle.undervoltage_now       else VAL_NO))
        print(_row(LBL_CPU_UNDERVOLTAGE_BOOT, VAL_YES if throttle.undervoltage_this_boot else VAL_NO))
    print()
    print(_row(LBL_HEALTH_UPTIME, uptime_str))
    print()


if __name__ == "__main__":
    main()
