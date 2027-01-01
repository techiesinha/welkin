"""
gps.py — GPS serial device reader.

Reads NMEA sentences directly from the GPS serial device (O_NONBLOCK).
Returns raw parsed values — no interpretation or formatting.
UNVERIFIED: test on real hardware against the actual GPS serial device.
"""

from __future__ import annotations

import logging
import os
import select
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_GPS_SENTENCE_TIMEOUT_S    = 5       # max wait for NMEA sentences
_GPS_SERIAL_ENCODING       = "ascii" # NMEA sentences are 7-bit ASCII by spec
_GPS_READ_CHUNK            = 64      # bytes per os.read() call
_BLOCKING_IO_RETRY_SLEEP_S = 0.001   # yield CPU between BlockingIOError retries on O_NONBLOCK fd

# NMEA framing
_NMEA_LINE_TERMINATOR = ord('\n')
_NMEA_CHECKSUM_SEP    = "*"
_NMEA_CHECKSUM_HEX_LEN = 2
_NMEA_START_CHAR      = "$"
_NMEA_MAX_LINE_LEN    = 82   # NMEA spec max including '$' and CR+LF

# GPGGA — fix data (position, altitude, fix quality, satellites, HDOP)
_GPGGA_SENTENCE_ID = "$GPGGA"
_GPGGA_F_TIME      = 1    # HHMMSS.ss
_GPGGA_F_LAT       = 2    # DDMM.MMMM
_GPGGA_F_LAT_NS    = 3    # N or S
_GPGGA_F_LON       = 4    # DDDMM.MMMM
_GPGGA_F_LON_EW    = 5    # E or W
_GPGGA_F_FIX       = 6    # 0=no fix,1=GPS,2=DGPS,3=PPS,4=RTK,5=Float RTK,6=estimated
_GPGGA_F_SATS      = 7    # satellites in use
_GPGGA_F_HDOP      = 8    # horizontal dilution of precision
_GPGGA_F_ALT       = 9    # altitude above mean sea level (metres)
_GPGGA_F_GEOID     = 11   # geoid separation — WGS84 ellipsoid height above MSL
_GPGGA_F_DGPS_AGE  = 13   # seconds since last DGPS correction (may be empty)
_GPGGA_MIN_FIELDS  = 14   # minimum field count for a full parse
_GPGGA_NO_FIX      = "0"

# GPRMC — recommended minimum (date, speed over ground, true track)
_GPRMC_SENTENCE_ID   = "$GPRMC"
_GPRMC_F_STATUS      = 2   # A=active/valid, V=void/invalid
_GPRMC_F_SPEED       = 7   # speed over ground in knots
_GPRMC_F_TRACK       = 8   # true track angle in degrees
_GPRMC_F_DATE        = 9   # DDMMYY
_GPRMC_MIN_FIELDS    = 10
_GPRMC_STATUS_ACTIVE = "A"


@dataclass
class GpsData:
    """All fields parsed from GPGGA and GPRMC sentences in one read pass."""
    no_device:   bool           = False  # True when GPS serial device is absent
    fix_quality: int            = 0      # 0=no fix; 1=GPS; 2=DGPS; 3=PPS; 4=RTK; 5=Float RTK; 6=estimated
    satellites:  Optional[int]  = None   # satellites in use
    hdop:        Optional[float] = None  # horizontal dilution of precision
    latitude:    Optional[float] = None  # decimal degrees; negative = South
    longitude:   Optional[float] = None  # decimal degrees; negative = West
    altitude_m:  Optional[float] = None  # metres above mean sea level
    geoid_sep_m: Optional[float] = None  # WGS84 ellipsoid height above MSL
    utc_time:    Optional[str]  = None   # HHMMSS.ss raw from GPS (use as clock, Rule 15)
    date:        Optional[str]  = None   # DDMMYY raw from GPRMC
    speed_kt:    Optional[float] = None  # speed over ground in knots
    track_deg:   Optional[float] = None  # true track angle in degrees
    dgps_age_s:  Optional[float] = None  # seconds since last DGPS correction


def _nmea_checksum_valid(sentence: str) -> bool:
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
    for ch in sentence[1:star]:
        actual ^= ord(ch)
    return actual == expected


def _ddmm_to_decimal(raw: str, hemi: str) -> Optional[float]:
    """Convert NMEA DDMM.MMMM + hemisphere to decimal degrees."""
    if not raw:
        return None
    try:
        dot = raw.index(".")
        deg  = float(raw[:dot - 2])
        mins = float(raw[dot - 2:])
        dec  = deg + mins / 60.0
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


def read_gps_data(device: Path) -> GpsData:
    """Read all available GPS data from the serial device in one pass.

    Opens the device O_NONBLOCK, collects GPGGA and GPRMC sentences within
    _GPS_SENTENCE_TIMEOUT_S, stops as soon as both are received (or timeout).
    """
    try:
        fd = os.open(str(device), os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except FileNotFoundError:
        logger.warning("read_gps_data: GPS device %s not found — no module connected", device)
        return GpsData(no_device=True)
    except OSError:
        logger.warning("read_gps_data: cannot open GPS device %s", device, exc_info=True)
        return GpsData(no_device=True)

    data      = GpsData()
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
                        if len(parts) >= _GPGGA_MIN_FIELDS:
                            data.fix_quality = _opt_int(parts[_GPGGA_F_FIX]) or 0
                            data.utc_time    = parts[_GPGGA_F_TIME] or None
                            data.satellites  = _opt_int(parts[_GPGGA_F_SATS])
                            data.hdop        = _opt_float(parts[_GPGGA_F_HDOP])
                            data.latitude    = _ddmm_to_decimal(parts[_GPGGA_F_LAT], parts[_GPGGA_F_LAT_NS])
                            data.longitude   = _ddmm_to_decimal(parts[_GPGGA_F_LON], parts[_GPGGA_F_LON_EW])
                            data.altitude_m  = _opt_float(parts[_GPGGA_F_ALT])
                            data.geoid_sep_m = _opt_float(parts[_GPGGA_F_GEOID]) if len(parts) > _GPGGA_F_GEOID else None
                            raw_dgps         = parts[_GPGGA_F_DGPS_AGE] if len(parts) > _GPGGA_F_DGPS_AGE else ""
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
