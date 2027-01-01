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
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_CPU_TEMP_PATH    = Path("/sys/class/thermal/thermal_zone0/temp")
_UPTIME_PATH      = Path("/proc/uptime")
_USB_DEVICES_PATH = Path("/sys/bus/usb/devices")
_PROC_PATH        = Path("/proc")  # process list; each numeric subdirectory is a PID
_PROC_COMM_FILE   = "comm"         # filename inside /proc/<pid>/ containing the process name

FILE_AGE_UNREADABLE: float = float("inf")  # returned when stat() fails; always >= any max_age threshold

_GPS_SENTENCE_TIMEOUT_S  = 5         # max wait for a valid GPGGA sentence
_GPS_SERIAL_ENCODING     = "ascii"   # NMEA sentences are 7-bit ASCII by spec
_GPGGA_SENTENCE_ID       = "$GPGGA"  # NMEA sentence type for GPS fix data
_GPGGA_FIX_QUALITY_FIELD = 6        # 0-indexed field position in a GPGGA sentence
_GPGGA_MIN_FIELD_COUNT   = 7        # need fields 0–6 (fix quality) to be present
_GPGGA_NO_FIX            = "0"      # fix quality value meaning "invalid / no fix"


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


def read_gps_fix(device: Path) -> bool:
    # Opens the serial device O_NONBLOCK so select() correctly bounds each
    # os.read() call to the remaining deadline. The previous open(device, "rb")
    # + readline() approach was unsafe: select() only guarantees ≥1 byte is
    # ready, so readline() could block past the deadline waiting for '\n' if
    # the GPS sent a partial NMEA sentence when select() fired.
    # O_NOCTTY: prevents the serial device from becoming this process's
    # controlling terminal if it has none — required when opening any TTY device.
    # UNVERIFIED: test on real hardware against the actual GPS serial device.
    try:
        fd = os.open(str(device), os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except FileNotFoundError:
        logger.warning("read_gps_fix: GPS device %s not found — no module connected", device)
        return False
    except OSError:
        logger.warning("read_gps_fix: cannot open GPS device %s", device, exc_info=True)
        return False
    try:
        deadline  = time.monotonic() + _GPS_SENTENCE_TIMEOUT_S
        line_buf  = bytearray()
        while True:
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
                    if line.startswith(_GPGGA_SENTENCE_ID):
                        if not _nmea_checksum_valid(line):
                            # Corrupt sentence — discard and keep reading.
                            continue
                        parts = line.split(",")
                        if (len(parts) >= _GPGGA_MIN_FIELD_COUNT
                                and parts[_GPGGA_FIX_QUALITY_FIELD] not in ("", _GPGGA_NO_FIX)):
                            return True
                        # No fix on this sentence — keep reading; a later GPGGA
                        # in the same buffer cycle may carry a valid fix.
                else:
                    line_buf.append(byte)
                    if len(line_buf) >= _NMEA_MAX_LINE_LEN:
                        line_buf = bytearray()   # oversized line — discard and resume from next LF
        return False
    except Exception:
        logger.warning("read_gps_fix: failed to read GPS device %s", device, exc_info=True)
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
