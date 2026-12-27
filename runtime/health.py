"""
health.py — live hardware and software health checks.

Single responsibility: read live sensor state at the moment of the call.
Returns one typed HealthSnapshot. No BLE, no formatting, no file assembly.

All checks are non-blocking — each has a hard timeout so a hung sensor
never stalls the BLE poll.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from config import Config

# CPU temperature thresholds in degrees Celsius (Pi 3B+ hardware-defined).
_CPU_TEMP_LOW      =  0
_CPU_TEMP_HEATING  = 75
_CPU_TEMP_CRITICAL = 80

# Uptime unit transitions in seconds.
_MINUTE =  60
_HOUR   =  3600
_DAY    =  86400
_WEEK   =  604800
_MONTH  =  2592000   # 30 days
_YEAR   =  31536000  # 365 days
_MAX_YEARS = 99


@dataclass(frozen=True)
class HealthSnapshot:
    radio:    str   # 'R' up / 'r' down
    software: str   # 'S' up / 's' down
    gps:      str   # 'G' locked / 'g' no fix
    battery:  str   # '?' placeholder until voltage hardware added
    cpu:      str   # 'L' low / 'N' normal / 'H' heating / 'C' critical
    uptime:   str   # 3-char string e.g. '36h'
    alert:    str   # '!' fault / ' ' normal


def _check_radio(usb_id: str) -> str:
    try:
        result = subprocess.run(
            ["lsusb"], capture_output=True, text=True,
            encoding="utf-8", timeout=5,
        )
        return "R" if usb_id.lower() in result.stdout.lower() else "r"
    except Exception:
        return "r"


def _check_software(process: str, status_file: Path, max_age: int) -> str:
    try:
        proc = subprocess.run(
            ["pgrep", "-x", process], capture_output=True, timeout=5,
        )
        process_ok = proc.returncode == 0
    except Exception:
        process_ok = False

    try:
        age = time.time() - status_file.stat().st_mtime
        file_ok = age < max_age
    except OSError:
        file_ok = False

    return "S" if process_ok and file_ok else "s"


def _check_gps(device: Path) -> str:
    # Read one NMEA sentence from the GPS serial device.
    # $GPGGA fix quality field: 0 = no fix, 1+ = fix.
    try:
        with open(device, "rb") as f:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                line = f.readline().decode("ascii", errors="ignore").strip()
                if line.startswith("$GPGGA"):
                    parts = line.split(",")
                    if len(parts) > 6 and parts[6] not in ("", "0"):
                        return "G"
                    return "g"
        return "g"
    except Exception:
        return "g"


def _read_cpu_temp() -> str:
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip()
        temp = int(raw) // 1000
    except Exception:
        return "N"

    if temp < _CPU_TEMP_LOW:
        return "L"
    if temp >= _CPU_TEMP_CRITICAL:
        return "C"
    if temp >= _CPU_TEMP_HEATING:
        return "H"
    return "N"


def _read_uptime() -> str:
    try:
        raw = float(Path("/proc/uptime").read_text().split()[0])
    except Exception:
        return "00s"

    seconds = int(raw)

    if seconds < _MINUTE:
        return f"{min(seconds, 99):02d}s"
    if seconds < _HOUR:
        return f"{min(seconds // _MINUTE, 99):02d}m"
    if seconds < _DAY:
        return f"{min(seconds // _HOUR, 99):02d}h"
    if seconds < _WEEK:
        return f"{min(seconds // _DAY, 99):02d}d"
    if seconds < _MONTH:
        return f"{min(seconds // _WEEK, 99):02d}W"
    if seconds < _YEAR:
        return f"{min(seconds // _MONTH, 99):02d}M"
    return f"{min(seconds // _YEAR, _MAX_YEARS):02d}Y"


def _compute_alert(radio: str, software: str, gps: str, battery: str, cpu: str) -> str:
    if any([
        radio    == "r",
        software == "s",
        gps      == "g",
        battery  == "0" or battery == "1",
        cpu      in ("H", "C"),
    ]):
        return "!"
    return " "


def snapshot(cfg: Config) -> HealthSnapshot:
    radio    = _check_radio(cfg.sdr_usb_id)
    software = _check_software(cfg.decoder_process, cfg.decoder_status_file, cfg.decoder_status_max_age)
    gps      = _check_gps(cfg.gps_device)
    battery  = "?"
    cpu      = _read_cpu_temp()
    uptime   = _read_uptime()
    alert    = _compute_alert(radio, software, gps, battery, cpu)

    return HealthSnapshot(
        radio=radio, software=software, gps=gps,
        battery=battery, cpu=cpu, uptime=uptime, alert=alert,
    )
