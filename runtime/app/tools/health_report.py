"""
health_report.py — human-readable system health for 'welkin health'.

Reads the same sources as the BLE health reader but formats them with
full units and precision rather than the 20-byte packet encoding.
Invoked by the welkin CLI — not run directly.
"""

from __future__ import annotations

import datetime
import logging
import sys
from pathlib import Path

# Resolve install dir from this file's location:
#   runtime/app/tools/health_report.py -> runtime/ -> /opt/welkin/
_RUNTIME_DIR = Path(__file__).resolve().parents[2]   # /opt/welkin/runtime
_INSTALL_DIR = _RUNTIME_DIR.parent                   # /opt/welkin
if str(_RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(_RUNTIME_DIR))
if str(_INSTALL_DIR) not in sys.path:
    sys.path.insert(0, str(_INSTALL_DIR))

# Silence all logging — this is a CLI read tool, not a daemon.
logging.disable(logging.CRITICAL)

from app.readers.config import Config           # noqa: E402
from app.readers import health as _health       # noqa: E402
from app.os import sensors                      # noqa: E402
from app import constants                       # noqa: E402


_STATUS_SEP              = " "          # separator between aircraft and range in status file
_STATUS_AIRCRAFT_SLICE   = slice(0, 3)
_STATUS_RANGE_SLICE      = slice(4, 7)
_STATUS_SENTINEL         = "XXX"       # fallback written when no bridge has run yet
_LABEL_WIDTH             = 22          # column width for left-hand field labels
_MILLIDEG_PER_DEG        = 1000        # sysfs reports millidegrees C


def _cpu_label(code: str) -> str:
    return {
        constants.CPU_LOW:      "below 0°C  (SD card / RAM risk)",
        constants.CPU_NORMAL:   "0–74°C  (Normal)",
        constants.CPU_HEATING:  "75–79°C  (High — approaching throttle)",
        constants.CPU_CRITICAL: "≥80°C  (Critical — throttle active, shutdown risk)",
    }.get(code, code)


def _battery_label(code: str) -> str:
    if code == constants.BATTERY_UNKNOWN:
        return "Unknown  (no sensor fitted)"
    if code == constants.BATTERY_FULL:
        return "100%  (Full)"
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


def _read_aircraft_range(status_file: Path) -> tuple[str, str]:
    try:
        raw = status_file.read_text(encoding="utf-8").strip()
        if (len(raw) >= 7
                and raw[_STATUS_AIRCRAFT_SLICE] != _STATUS_SENTINEL
                and raw[3] == _STATUS_SEP):
            return str(int(raw[_STATUS_AIRCRAFT_SLICE])), str(int(raw[_STATUS_RANGE_SLICE]))
    except Exception:
        pass
    return "—", "—"


def _row(label: str, value: str) -> str:
    return f"  {label:{_LABEL_WIDTH}}{value}"


def main() -> None:
    cfg  = Config.load()
    snap = _health.snapshot(cfg)

    millideg   = sensors.read_cpu_millidegrees()
    temp_str   = f"{millideg / _MILLIDEG_PER_DEG:.1f}°C" if millideg is not None else "unreadable"
    uptime_s   = sensors.read_uptime_seconds()
    uptime_str = _format_uptime(uptime_s) if uptime_s is not None else "unknown"
    aircraft, max_range = _read_aircraft_range(cfg.status_file)

    alert_str = "FAULT" if snap.alert == constants.ALERT_FAULT else "OK"
    radio_str = "Up"     if snap.radio    == constants.RADIO_UP    else "Down"
    sw_str    = "Up"     if snap.software == constants.SOFTWARE_UP else "Down"
    gps_str   = "Locked" if snap.gps      == constants.GPS_LOCKED  else "No fix"

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n{cfg.app_name} Health  —  {now}\n")
    print(_row("Alert:",               alert_str))
    print(_row("Radio:",               radio_str))
    print(_row("Software:",            sw_str))
    print(_row("GPS:",                 gps_str))
    print(_row("Battery:",             _battery_label(snap.battery)))
    print(_row("CPU:",                 f"{temp_str}  ({_cpu_label(snap.cpu)})"))
    print(_row("Uptime:",              uptime_str))
    print()
    print(_row("Aircraft (last 1h):",  aircraft))
    print(_row("Max range (last 1h):", f"{max_range} km"))
    print()


if __name__ == "__main__":
    main()
