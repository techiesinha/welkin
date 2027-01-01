"""
sensors.py — raw OS-level reads.

Single responsibility: read directly from sysfs and procfs.
Returns raw values only — no interpretation, no formatting.
Nothing above this layer touches the OS directly.
"""

from __future__ import annotations

import logging
import os
import select
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_CPU_TEMP_PATH    = Path("/sys/class/thermal/thermal_zone0/temp")
_UPTIME_PATH      = Path("/proc/uptime")
_USB_DEVICES_PATH = Path("/sys/bus/usb/devices")
_PROC_PATH        = Path("/proc")  # process list; each numeric subdirectory is a PID
_PROC_COMM_FILE   = "comm"         # filename inside /proc/<pid>/ containing the process name

FILE_AGE_UNREADABLE: float = float("inf")  # returned when stat() fails; always >= any max_age threshold

_GPS_SENTENCE_TIMEOUT_S  = 5         # max wait for NMEA sentences
_GPS_SERIAL_ENCODING     = "ascii"   # NMEA sentences are 7-bit ASCII by spec

# GPGGA — fix data (position, altitude, fix quality, satellites, HDOP)
_GPGGA_SENTENCE_ID   = "$GPGGA"
_GPGGA_F_TIME        = 1   # HHMMSS.ss
_GPGGA_F_LAT         = 2   # DDMM.MMMM
_GPGGA_F_LAT_NS      = 3   # N or S
_GPGGA_F_LON         = 4   # DDDMM.MMMM
_GPGGA_F_LON_EW      = 5   # E or W
_GPGGA_F_FIX         = 6   # 0=no fix,1=GPS,2=DGPS,3=PPS,4=RTK,5=Float RTK,6=estimated
_GPGGA_F_SATS        = 7   # satellites in use
_GPGGA_F_HDOP        = 8   # horizontal dilution of precision
_GPGGA_F_ALT         = 9   # altitude above mean sea level
_GPGGA_F_GEOID       = 11  # geoid separation (WGS84 ellipsoid height above MSL)
_GPGGA_F_DGPS_AGE    = 13  # seconds since last DGPS correction (may be empty)
_GPGGA_MIN_FIELDS    = 14  # minimum field count for full parse
_GPGGA_FIX_QUALITY_FIELD = _GPGGA_F_FIX   # alias kept for read_gps_fix() compat
_GPGGA_MIN_FIELD_COUNT   = 7               # alias kept for read_gps_fix() compat
_GPGGA_NO_FIX            = "0"

# GPRMC — recommended minimum (date, speed over ground, true track)
_GPRMC_SENTENCE_ID   = "$GPRMC"
_GPRMC_F_TIME        = 1   # HHMMSS.ss
_GPRMC_F_STATUS      = 2   # A=active/valid, V=void/invalid
_GPRMC_F_SPEED       = 7   # speed over ground in knots
_GPRMC_F_TRACK       = 8   # true track angle in degrees
_GPRMC_F_DATE        = 9   # DDMMYY
_GPRMC_MIN_FIELDS    = 10
_GPRMC_STATUS_ACTIVE = "A"


@dataclass
class GpsData:
    """All fields parsed from GPGGA and GPRMC sentences in one read pass."""
    no_device:   bool          = False  # True when GPS serial device is absent
    fix_quality: int           = 0      # 0 = no fix; >0 = fix type (see _GPGGA_F_FIX)
    satellites:  Optional[int]   = None
    hdop:        Optional[float] = None
    latitude:    Optional[float] = None  # decimal degrees; negative = South
    longitude:   Optional[float] = None  # decimal degrees; negative = West
    altitude_m:  Optional[float] = None  # metres above mean sea level
    geoid_sep_m: Optional[float] = None  # WGS84 ellipsoid height above MSL
    utc_time:    Optional[str]   = None  # HHMMSS.ss raw string from GPS
    date:        Optional[str]   = None  # DDMMYY raw string from GPRMC
    speed_kt:    Optional[float] = None  # speed over ground in knots
    track_deg:   Optional[float] = None  # true track angle in degrees
    dgps_age_s:  Optional[float] = None  # seconds since last DGPS correction


def _ddmm_to_decimal(raw: str, hemi: str) -> Optional[float]:
    """Convert NMEA DDMM.MMMM + hemisphere to decimal degrees."""
    if not raw:
        return None
    try:
        dot = raw.index(".")
        deg = float(raw[:dot - 2])
        mins = float(raw[dot - 2:])
        dec = deg + mins / 60.0
        if hemi in ("S", "W"):
            dec = -dec
        return dec
    except (ValueError, IndexError):
        return None


def _opt_float(s: str) -> Optional[float]:
    try:
        return float(s) if s else None
    except ValueError:
        return None


def _opt_int(s: str) -> Optional[int]:
    try:
        return int(s) if s else None
    except ValueError:
        return None


def read_cpu_millidegrees() -> int | None:
    try:
        return int(_CPU_TEMP_PATH.read_text(encoding=TEXT_ENCODING).strip())
    except Exception:
        logger.warning("read_cpu_millidegrees: failed to read %s", _CPU_TEMP_PATH, exc_info=True)
        return None


def read_uptime_seconds() -> float | None:
    try:
        return float(_UPTIME_PATH.read_text(encoding=TEXT_ENCODING).split()[0])
    except Exception:
        logger.warning("read_uptime_seconds: failed to read %s", _UPTIME_PATH, exc_info=True)
        return None


def usb_device_present(usb_id: str) -> bool:
    """Check for a USB device by VID:PID by scanning sysfs directly."""
    vendor_id, _, product_id = usb_id.partition(":")
    if not vendor_id or not product_id:
        logger.warning("usb_device_present: malformed usb_id=%s (expected VID:PID)", usb_id)
        return False
    try:
        for device_dir in _USB_DEVICES_PATH.iterdir():
            try:
                vid = (device_dir / "idVendor").read_text(encoding=TEXT_ENCODING).strip()
                pid = (device_dir / "idProduct").read_text(encoding=TEXT_ENCODING).strip()
                if vid.lower() == vendor_id.lower() and pid.lower() == product_id.lower():
                    return True
            except OSError:
                pass
        return False
    except Exception:
        logger.warning("usb_device_present: sysfs scan failed for id=%s", usb_id, exc_info=True)
        return False


def process_running(name: str) -> bool:
    """Check if a process with the given name is running by scanning /proc directly.

    Linux truncates /proc/<pid>/comm at 15 chars; all process names used here
    are well under that limit.
    """
    try:
        for entry in _PROC_PATH.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if (entry / _PROC_COMM_FILE).read_text(encoding=TEXT_ENCODING).strip() == name:
                    return True
            except OSError:
                pass
        return False
    except Exception:
        logger.warning("process_running: failed to scan /proc for process=%s", name, exc_info=True)
        return False


def file_age_seconds(path: Path) -> float | None:
    """Return the age of path in seconds, or a sentinel on error.

    Returns:
        float >= 0  — normal age
        None        — clock is behind the file's mtime (Rule 15 indeterminate case; treat conservatively as UP)
        FILE_AGE_UNREADABLE (float("inf")) — file cannot be stat'd (missing / permission error);
                      always >= any max_age threshold, so callers that compare age >= max_age
                      will treat this as DOWN without a special case.
    """
    try:
        age = time.time() - path.stat().st_mtime
        if age < 0:
            # Wall clock is behind the file's mtime (Rule 15: Pi has no RTC; clock
            # may be stale after power-off).  Return None so callers treat the
            # staleness check as inconclusive rather than incorrectly reporting 0s age.
            return None
        return age
    except FileNotFoundError:
        logger.debug("file_age_seconds: %s not found", path)
        return FILE_AGE_UNREADABLE
    except OSError:
        logger.warning("file_age_seconds: cannot stat %s", path, exc_info=True)
        return FILE_AGE_UNREADABLE


_GPS_READ_CHUNK             = 64      # bytes per os.read() call; balances latency vs syscall overhead
_BLOCKING_IO_RETRY_SLEEP_S  = 0.001   # yield CPU between BlockingIOError retries on O_NONBLOCK fd
_NMEA_LINE_TERMINATOR  = ord('\n')  # NMEA sentences end with CR+LF; LF is the split trigger
_NMEA_CHECKSUM_SEP     = "*"        # separates sentence payload from the trailing XOR checksum
_NMEA_CHECKSUM_HEX_LEN = 2          # checksum is always exactly 2 hex digits
_NMEA_START_CHAR       = "$"        # first char of every NMEA sentence (excluded from checksum XOR)
_NMEA_MAX_LINE_LEN     = 82         # NMEA spec max sentence length (including leading '$' and trailing CR+LF)


def _nmea_checksum_valid(sentence: str) -> bool:
    """Return True if the NMEA sentence carries a valid *HH XOR checksum.

    XOR is computed over all characters between '$' and '*' (both exclusive).
    Sentences without a checksum field are rejected — the GPS_LOCKED path must
    not accept unvalidated data, as a corrupt fix quality field would suppress
    the GPS alert incorrectly.
    """
    if not sentence.startswith(_NMEA_START_CHAR):
        return False
    star = sentence.find(_NMEA_CHECKSUM_SEP)
    if star == -1:
        return False
    checksum_field = sentence[star + 1 : star + 1 + _NMEA_CHECKSUM_HEX_LEN]
    if len(checksum_field) < _NMEA_CHECKSUM_HEX_LEN:
        return False
    try:
        expected = int(checksum_field, 16)
    except ValueError:
        return False
    actual = 0
    for ch in sentence[1:star]:   # skip leading '$', stop before '*'
        actual ^= ord(ch)
    return actual == expected


def read_gps_data(device: Path) -> GpsData:
    """Read all available GPS data from the serial device in one pass.

    Opens the device O_NONBLOCK, collects GPGGA and GPRMC sentences within
    _GPS_SENTENCE_TIMEOUT_S, and returns a fully populated GpsData.
    Stops as soon as both sentence types have been received (or timeout).
    UNVERIFIED: test on real hardware against the actual GPS serial device.
    """
    try:
        fd = os.open(str(device), os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except FileNotFoundError:
        logger.warning("read_gps_data: GPS device %s not found — no module connected", device)
        return GpsData(no_device=True)
    except OSError:
        logger.warning("read_gps_data: cannot open GPS device %s", device, exc_info=True)
        return GpsData(no_device=True)

    data = GpsData()
    got_gpgga = False
    got_gprmc = False

    try:
        deadline = time.monotonic() + _GPS_SENTENCE_TIMEOUT_S
        line_buf = bytearray()
        while not (got_gpgga and got_gprmc):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                break
            try:
                chunk = os.read(fd, _GPS_READ_CHUNK)
            except BlockingIOError:
                time.sleep(_BLOCKING_IO_RETRY_SLEEP_S)
                continue
            if not chunk:
                break
            for byte in chunk:
                if byte == _NMEA_LINE_TERMINATOR:
                    try:
                        line = line_buf.decode(_GPS_SERIAL_ENCODING, errors="strict").rstrip()
                    except UnicodeDecodeError:
                        line_buf = bytearray()
                        continue
                    line_buf = bytearray()
                    if not _nmea_checksum_valid(line):
                        continue
                    parts = line.split(",")

                    if not got_gpgga and line.startswith(_GPGGA_SENTENCE_ID):
                        if len(parts) >= _GPGGA_MIN_FIELD_COUNT:
                            fix = _opt_int(parts[_GPGGA_F_FIX]) or 0
                            data.fix_quality = fix
                            data.utc_time    = parts[_GPGGA_F_TIME] or None
                            data.satellites  = _opt_int(parts[_GPGGA_F_SATS])
                            data.hdop        = _opt_float(parts[_GPGGA_F_HDOP])
                            data.latitude    = _ddmm_to_decimal(parts[_GPGGA_F_LAT],  parts[_GPGGA_F_LAT_NS])
                            data.longitude   = _ddmm_to_decimal(parts[_GPGGA_F_LON],  parts[_GPGGA_F_LON_EW])
                            data.altitude_m  = _opt_float(parts[_GPGGA_F_ALT])
                            data.geoid_sep_m = _opt_float(parts[_GPGGA_F_GEOID]) if len(parts) > _GPGGA_F_GEOID else None
                            raw_dgps = parts[_GPGGA_F_DGPS_AGE] if len(parts) > _GPGGA_F_DGPS_AGE else ""
                            data.dgps_age_s  = _opt_float(raw_dgps)
                            got_gpgga = True

                    elif not got_gprmc and line.startswith(_GPRMC_SENTENCE_ID):
                        if (len(parts) >= _GPRMC_MIN_FIELDS
                                and parts[_GPRMC_F_STATUS] == _GPRMC_STATUS_ACTIVE):
                            data.date      = parts[_GPRMC_F_DATE] or None
                            data.speed_kt  = _opt_float(parts[_GPRMC_F_SPEED])
                            data.track_deg = _opt_float(parts[_GPRMC_F_TRACK])
                            got_gprmc = True
                else:
                    line_buf.append(byte)
                    if len(line_buf) >= _NMEA_MAX_LINE_LEN:
                        line_buf = bytearray()
    except Exception:
        logger.warning("read_gps_data: failed to read GPS device %s", device, exc_info=True)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    return data


def read_gps_fix(device: Path) -> bool:
    """Return True if the GPS has a valid fix. Thin wrapper over read_gps_data()."""
    return read_gps_data(device).fix_quality > 0
