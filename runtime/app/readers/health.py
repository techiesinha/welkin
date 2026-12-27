"""
health.py — hardware and software health checks.

Single responsibility: interpret raw OS values into health status characters.
Calls os/sensors.py for raw data — does not touch the OS directly.
Returns a typed HealthSnapshot. No BLE, no formatting, no file assembly.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app import constants
from app.readers.config import Config
from app.os import sensors

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HealthSnapshot:
    radio:    constants.RadioCode
    software: constants.SoftwareCode
    gps:      constants.GpsCode
    battery:  constants.BatteryCode
    cpu:      constants.CpuCode
    uptime:   str   # 3-char string e.g. '36h'; no Literal (variable value)
    alert:    constants.AlertCode


# Uptime unit transitions in seconds.
_MINUTE =  60
_HOUR   =  3_600
_DAY    =  86_400
_WEEK   =  604_800
_MONTH  =  2_592_000   # 30 days
_YEAR   =  31_536_000  # 365 days
_MAX_TWO_DIGIT_CAP  = 99   # maximum value displayable in a 2-char field
_MAX_DISPLAY_YEARS  = _MAX_TWO_DIGIT_CAP  # alias used in the Y branch

_MILLIDEGREES_PER_DEGREE = 1000  # sysfs reports temperature in millidegrees C


def _check_radio(usb_id: str) -> constants.RadioCode:
    return constants.RADIO_UP if sensors.usb_device_present(usb_id) else constants.RADIO_DOWN


def _check_software(process: str, status_file: Path, max_age: int) -> constants.SoftwareCode:
    process_ok = sensors.process_running(process)
    age = sensors.file_age_seconds(status_file)
    file_ok = age is not None and age < max_age
    return constants.SOFTWARE_UP if process_ok and file_ok else constants.SOFTWARE_DOWN


def _check_gps(device: Path) -> constants.GpsCode:
    return constants.GPS_LOCKED if sensors.read_gps_fix(device) else constants.GPS_NO_FIX


def _read_cpu_temp() -> constants.CpuCode:
    millideg = sensors.read_cpu_millidegrees()
    if millideg is None:
        logger.warning("CPU temperature sensor unreadable — reporting %s (safe failure direction triggers alert)", constants.CPU_HEATING)
        return constants.CPU_HEATING
    return constants.cpu_code_for_temp(millideg // _MILLIDEGREES_PER_DEGREE)


def _read_uptime() -> str:
    seconds_f = sensors.read_uptime_seconds()
    if seconds_f is None:
        return "00s"
    seconds = int(seconds_f)

    if seconds < _MINUTE:
        return f"{min(seconds, _MAX_TWO_DIGIT_CAP):02d}s"
    if seconds < _HOUR:
        return f"{min(seconds // _MINUTE, _MAX_TWO_DIGIT_CAP):02d}m"
    if seconds < _DAY:
        return f"{min(seconds // _HOUR, _MAX_TWO_DIGIT_CAP):02d}h"
    if seconds < _WEEK:
        return f"{min(seconds // _DAY, _MAX_TWO_DIGIT_CAP):02d}d"
    if seconds < _MONTH:
        return f"{min(seconds // _WEEK, _MAX_TWO_DIGIT_CAP):02d}W"
    if seconds < _YEAR:
        return f"{min(seconds // _MONTH, _MAX_TWO_DIGIT_CAP):02d}M"
    return f"{min(seconds // _YEAR, _MAX_DISPLAY_YEARS):02d}Y"


def _compute_alert(
    radio:    constants.RadioCode,
    software: constants.SoftwareCode,
    gps:      constants.GpsCode,
    battery:  constants.BatteryCode,
    cpu:      constants.CpuCode,
) -> constants.AlertCode:
    if any((
        radio    == constants.RADIO_DOWN,
        software == constants.SOFTWARE_DOWN,
        gps      == constants.GPS_NO_FIX,
        battery  in constants.ALERT_TRIGGER_BATTERY,
        cpu      in constants.ALERT_TRIGGER_CPU,
    )):
        return constants.ALERT_FAULT
    return constants.ALERT_OK


def snapshot(cfg: Config) -> HealthSnapshot:
    radio    = _check_radio(cfg.sdr_usb_id)
    software = _check_software(cfg.decoder_process, cfg.decoder_status_file, cfg.decoder_status_max_age)
    gps      = _check_gps(cfg.gps_device)
    battery  = constants.BATTERY_UNKNOWN
    cpu      = _read_cpu_temp()
    uptime   = _read_uptime()
    alert    = _compute_alert(radio, software, gps, battery, cpu)

    return HealthSnapshot(
        radio=radio, software=software, gps=gps,
        battery=battery, cpu=cpu, uptime=uptime, alert=alert,
    )
