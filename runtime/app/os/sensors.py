"""
sensors.py — raw OS-level reads.

Single responsibility: read directly from sysfs and procfs.
Returns raw values only — no interpretation, no formatting.
Nothing above this layer touches the OS directly.
"""

from __future__ import annotations

import logging
import select
import time
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_CPU_TEMP_PATH    = Path("/sys/class/thermal/thermal_zone0/temp")
_UPTIME_PATH      = Path("/proc/uptime")
_USB_DEVICES_PATH = Path("/sys/bus/usb/devices")

_GPS_SENTENCE_TIMEOUT_S  = 5         # max wait for a valid GPGGA sentence
_GPS_SERIAL_ENCODING     = "ascii"   # NMEA sentences are 7-bit ASCII by spec
_GPGGA_SENTENCE_ID       = "$GPGGA"  # NMEA sentence type for GPS fix data
_GPGGA_FIX_QUALITY_FIELD = 6        # 0-indexed field position in a GPGGA sentence
_GPGGA_MIN_FIELD_COUNT   = 7        # need fields 0–6 (fix quality) to be present
_GPGGA_NO_FIX            = "0"      # fix quality value meaning "invalid / no fix"


def read_cpu_millidegrees() -> int | None:
    try:
        return int(_CPU_TEMP_PATH.read_text().strip())
    except Exception:
        logger.warning("read_cpu_millidegrees: failed to read %s", _CPU_TEMP_PATH, exc_info=True)
        return None


def read_uptime_seconds() -> float | None:
    try:
        return float(_UPTIME_PATH.read_text().split()[0])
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
                vid = (device_dir / "idVendor").read_text().strip()
                pid = (device_dir / "idProduct").read_text().strip()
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
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if (entry / "comm").read_text().strip() == name:
                    return True
            except OSError:
                pass
        return False
    except Exception:
        logger.warning("process_running: failed to scan /proc for process=%s", name, exc_info=True)
        return False


def file_age_seconds(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def read_gps_fix(device: Path) -> bool:
    # readline() on a raw serial fd blocks until a '\n' arrives.
    # select.select() enforces a per-call timeout so a slow/stuck GPS device
    # cannot hold up the entire BLE data-pull response path indefinitely.
    # UNVERIFIED: test on real hardware against the actual GPS serial device.
    try:
        with open(device, "rb") as f:
            deadline = time.monotonic() + _GPS_SENTENCE_TIMEOUT_S
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                ready, _, _ = select.select([f], [], [], remaining)
                if not ready:
                    break
                line = f.readline().decode(_GPS_SERIAL_ENCODING, errors="ignore").strip()
                if line.startswith(_GPGGA_SENTENCE_ID):
                    parts = line.split(",")
                    return (len(parts) >= _GPGGA_MIN_FIELD_COUNT
                            and parts[_GPGGA_FIX_QUALITY_FIELD] not in ("", _GPGGA_NO_FIX))
        return False
    except Exception:
        logger.warning("read_gps_fix: failed to read GPS device %s", device, exc_info=True)
        return False
