"""
health.py — hardware and software health checks.

Single responsibility: interpret raw OS values into health status characters.
Calls os/sensors.py for raw data — does not touch the OS directly.
Returns a typed HealthSnapshot. No BLE, no formatting, no file assembly.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.readers.config import Config
from app.os import sensors
from app import codes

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
    return codes.RADIO_UP if sensors.usb_device_present(usb_id) else codes.RADIO_DOWN


def _check_software(process: str, status_file: Path, max_age: int) -> str:
    process_ok = sensors.process_running(process)
    age = sensors.file_age_seconds(status_file)
    file_ok = age is not None and age < max_age
    return codes.SOFTWARE_UP if process_ok and file_ok else codes.SOFTWARE_DOWN


def _check_gps(device: Path) -> str:
    return codes.GPS_LOCKED if sensors.read_gps_fix(device) else codes.GPS_NO_FIX


def _read_cpu_temp() -> str:
    millideg = sensors.read_cpu_millidegrees()
    if millideg is None:
        return codes.CPU_NORMAL
    temp = millideg // 1000
    if temp < _CPU_TEMP_LOW:
        return codes.CPU_LOW
    if temp >= _CPU_TEMP_CRITICAL:
        return codes.CPU_CRITICAL
    if temp >= _CPU_TEMP_HEATING:
        return codes.CPU_HEATING
    return codes.CPU_NORMAL


def _read_uptime() -> str:
    seconds_f = sensors.read_uptime_seconds()
    if seconds_f is None:
        return "00s"
    seconds = int(seconds_f)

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
        radio    == codes.RADIO_DOWN,
        software == codes.SOFTWARE_DOWN,
        gps      == codes.GPS_NO_FIX,
        battery  in codes.ALERT_TRIGGER_BATTERY,
        cpu      in codes.ALERT_TRIGGER_CPU,
    ]):
        return codes.ALERT_FAULT
    return codes.ALERT_OK


def snapshot(cfg: Config) -> HealthSnapshot:
    radio    = _check_radio(cfg.sdr_usb_id)
    software = _check_software(cfg.decoder_process, cfg.decoder_status_file, cfg.decoder_status_max_age)
    gps      = _check_gps(cfg.gps_device)
    battery  = codes.BATTERY_UNKNOWN
    cpu      = _read_cpu_temp()
    uptime   = _read_uptime()
    alert    = _compute_alert(radio, software, gps, battery, cpu)

    return HealthSnapshot(
        radio=radio, software=software, gps=gps,
        battery=battery, cpu=cpu, uptime=uptime, alert=alert,
    )
