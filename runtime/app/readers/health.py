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
from common.decoders import detector as _detector

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HealthSnapshot:
    radio:            constants.RadioCode
    software:         constants.SoftwareCode
    decoder_name:     str | None          # process name from decoder config; None when software is down
    gps:              constants.GpsCode
    gps_satellites:   int | None          # satellite count from GPGGA; None if no data
    battery:          constants.BatteryCode
    cpu:              constants.CpuCode
    uptime:           str                 # 3-char string e.g. '36h'; no Literal (variable value)
    uvolt:            constants.UvoltCode
    decoder_restarts: constants.DecoderRestartCode  # 2-char: "00"-"99", "++", or "??"
    alert:            constants.AlertCode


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
_MIN_UPTIME_SECONDS      = 0     # /proc/uptime is non-negative; clamp any unexpected negative float
_UPTIME_FIELD_LEN        = 3     # uptime field is always exactly 3 characters (Rule 17)
_UPTIME_NUMBER_WIDTH     = 2     # numeric part of the uptime string (2 digits + 1 unit char = 3)
_UPTIME_UNIT_SECONDS     = "s"   # unit suffix — seconds band (must be 1 char per Rule 17 uptime field)
_UPTIME_UNIT_MINUTES     = "m"   # unit suffix — minutes band
_UPTIME_UNIT_HOURS       = "h"   # unit suffix — hours band
_UPTIME_UNIT_DAYS        = "d"   # unit suffix — days band
_UPTIME_UNIT_WEEKS       = "W"   # unit suffix — weeks band (uppercase to distinguish from minutes)
_UPTIME_UNIT_MONTHS      = "M"   # unit suffix — months band (uppercase to distinguish from minutes)
_UPTIME_UNIT_YEARS       = "Y"   # unit suffix — years band
_UPTIME_FALLBACK         = f"{'0' * _UPTIME_NUMBER_WIDTH}{_UPTIME_UNIT_SECONDS}"  # "00s"
if len(_UPTIME_FALLBACK) != _UPTIME_FIELD_LEN:
    raise ValueError(
        f"_UPTIME_FALLBACK must be exactly {_UPTIME_FIELD_LEN} chars to match the fixed uptime field"
    )


def _check_radio(usb_id: str) -> constants.RadioCode:
    return constants.RADIO_UP if sensors.sdr_connected(usb_id) else constants.RADIO_DOWN


def _check_software(active: dict | None, max_age: int) -> constants.SoftwareCode:
    if active is None:
        return constants.SOFTWARE_DOWN
    # detect_running() confirmed the process is alive; now check stats file freshness.
    stats_file_str = active.get("stats_file", "")
    if not stats_file_str:
        logger.warning("_check_software: active decoder '%s' has no stats_file configured", active.get("name", "?"))
        return constants.SOFTWARE_DOWN
    stats_file = Path(stats_file_str)
    age = sensors.file_age_seconds(stats_file)
    if age is None:
        # Clock is behind the file's mtime — genuinely indeterminate (Rule 15).
        # A running process continues writing stats.json; treat as UP rather than
        # incorrectly flagging a healthy decoder whose file mtime is in the future.
        logger.warning(
            "_check_software: decoder '%s' running but stats file mtime is in the future "
            "(clock may be behind per Rule 15) — reporting UP",
            active.get("name", "?"),
        )
        return constants.SOFTWARE_UP
    if age >= max_age:
        # file_age_seconds() returns float("inf") when the file cannot be stat'd
        # (missing or unreadable) — a definitive fault distinct from the Rule 15
        # indeterminate case. A finite age >= max_age means a hung decoder.
        age_display = "unreadable" if age == sensors.FILE_AGE_UNREADABLE else f"{int(age)}s"
        logger.warning(
            "_check_software: decoder '%s' running but stats file is %s (max %ds) — reporting DOWN",
            active.get("name", "?"), age_display, max_age,
        )
        return constants.SOFTWARE_DOWN
    return constants.SOFTWARE_UP


def _check_uvolt() -> constants.UvoltCode:
    throttle = sensors.read_cpu_throttle()
    if throttle is None:
        return constants.UVOLT_UNKNOWN
    if throttle.undervoltage_now or throttle.undervoltage_this_boot:
        return constants.UVOLT_FAULT
    return constants.UVOLT_OK


def _check_gps(device: Path) -> tuple[constants.GpsCode, int | None]:
    data = sensors.read_gps_data(device)
    code = constants.GPS_LOCKED if data.fix_quality > 0 and not data.no_device else constants.GPS_NO_FIX
    return code, data.satellites


def _read_cpu_temp() -> constants.CpuCode:
    millideg = sensors.read_cpu_millidegrees()
    if millideg is None:
        logger.warning("CPU temperature sensor unreadable — reporting %s (conservative failure direction triggers alert)", constants.CPU_CRITICAL)
        return constants.CPU_CRITICAL
    return constants.cpu_code_for_temp(int(millideg / _MILLIDEGREES_PER_DEGREE))


def _read_uptime() -> str:
    seconds_f = sensors.read_uptime_seconds()
    if seconds_f is None:
        return _UPTIME_FALLBACK
    seconds = max(_MIN_UPTIME_SECONDS, int(seconds_f))

    w = _UPTIME_NUMBER_WIDTH
    if seconds < _MINUTE:
        return f"{seconds:0{w}d}{_UPTIME_UNIT_SECONDS}"
    if seconds < _HOUR:
        return f"{seconds // _MINUTE:0{w}d}{_UPTIME_UNIT_MINUTES}"
    if seconds < _DAY:
        return f"{seconds // _HOUR:0{w}d}{_UPTIME_UNIT_HOURS}"
    if seconds < _WEEK:
        return f"{seconds // _DAY:0{w}d}{_UPTIME_UNIT_DAYS}"
    if seconds < _MONTH:
        return f"{seconds // _WEEK:0{w}d}{_UPTIME_UNIT_WEEKS}"
    if seconds < _YEAR:
        return f"{seconds // _MONTH:0{w}d}{_UPTIME_UNIT_MONTHS}"
    return f"{min(seconds // _YEAR, _MAX_DISPLAY_YEARS):0{w}d}{_UPTIME_UNIT_YEARS}"


_RESTART_FIELD_LEN: int = 2   # always exactly 2 chars in the beacon


def _check_decoder_restarts(bridge_service: str) -> constants.DecoderRestartCode:
    info = sensors.read_service_info(bridge_service)
    if info is None or info.restarts is None:
        return constants.DECODER_RESTART_UNKNOWN
    if info.restarts > constants.DECODER_RESTART_CAP:
        return constants.DECODER_RESTART_OVERFLOW
    return f"{info.restarts:0{_RESTART_FIELD_LEN}d}"


def _compute_alert(
    radio:    constants.RadioCode,
    software: constants.SoftwareCode,
    gps:      constants.GpsCode,
    battery:  constants.BatteryCode,
    cpu:      constants.CpuCode,
    uvolt:    constants.UvoltCode,
) -> constants.AlertCode:
    if any((
        radio    == constants.RADIO_DOWN,
        software == constants.SOFTWARE_DOWN,
        gps      == constants.GPS_NO_FIX,
        battery  in constants.ALERT_TRIGGER_BATTERY,
        cpu      in constants.ALERT_TRIGGER_CPU,
        uvolt    in constants.ALERT_TRIGGER_UVOLT,
    )):
        return constants.ALERT_FAULT
    return constants.ALERT_OK


def snapshot(cfg: Config) -> HealthSnapshot:
    active         = _detector.detect_running()
    radio          = _check_radio(cfg.sdr_usb_id)
    software       = _check_software(active, cfg.decoder_status_max_age)
    decoder_name   = active.get("running_name") if active else None
    gps, gps_sats     = _check_gps(cfg.gps_device)
    battery           = constants.BATTERY_UNKNOWN   # no sensor on current hardware; replace when added
    cpu               = _read_cpu_temp()
    uptime            = _read_uptime()
    uvolt             = _check_uvolt()
    decoder_restarts  = _check_decoder_restarts(cfg.bridge_service)
    alert             = _compute_alert(radio, software, gps, battery, cpu, uvolt)

    return HealthSnapshot(
        radio=radio, software=software, decoder_name=decoder_name,
        gps=gps, gps_satellites=gps_sats,
        battery=battery, cpu=cpu, uptime=uptime,
        uvolt=uvolt, decoder_restarts=decoder_restarts, alert=alert,
    )
