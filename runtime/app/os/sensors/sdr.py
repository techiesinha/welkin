"""
sdr.py — SDR dongle presence detection and hardware info.

Scans sysfs for the configured RTL-SDR USB dongle by exact VID:PID.
No udev, no lsusb subprocess. Returns raw values only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_USB_DEVICES_PATH = Path("/sys/bus/usb/devices")


@dataclass
class SdrInfo:
    """Hardware metadata for the SDR dongle read directly from sysfs."""
    connected:    bool
    usb_id:       str             # configured VID:PID (e.g. "0bda:2838")
    manufacturer: Optional[str]  = None  # sysfs manufacturer string
    product:      Optional[str]  = None  # sysfs product string
    serial:       Optional[str]  = None  # sysfs serial number (user-settable on RTL-SDR)
    speed_mbps:   Optional[str]  = None  # USB link speed e.g. "480"
    bus:          Optional[int]  = None  # USB bus number
    device:       Optional[int]  = None  # USB device number on bus
    max_power_ma: Optional[int]  = None  # max current draw in mA
    firmware_ver: Optional[str]  = None  # bcdDevice firmware version


def _read_sysfs(device_dir: Path, filename: str) -> Optional[str]:
    try:
        return (device_dir / filename).read_text(encoding=TEXT_ENCODING).strip() or None
    except OSError:
        return None


def _read_sysfs_int(device_dir: Path, filename: str) -> Optional[int]:
    raw = _read_sysfs(device_dir, filename)
    if raw is None:
        return None
    digits = "".join(c for c in raw if c.isdigit())
    try:
        return int(digits) if digits else None
    except ValueError:
        return None


def read_sdr_info(usb_id: str) -> SdrInfo:
    """Return full hardware info for the SDR dongle matching usb_id (VID:PID).

    Scans /sys/bus/usb/devices for the exact VID:PID and reads all available
    sysfs metadata. Returns SdrInfo(connected=False) if the device is absent.
    """
    vendor_id, _, product_id = usb_id.partition(":")
    if not vendor_id or not product_id:
        logger.warning("read_sdr_info: malformed usb_id=%s (expected VID:PID)", usb_id)
        return SdrInfo(connected=False, usb_id=usb_id)

    try:
        for device_dir in _USB_DEVICES_PATH.iterdir():
            try:
                vid = (device_dir / "idVendor").read_text(encoding=TEXT_ENCODING).strip()
                pid = (device_dir / "idProduct").read_text(encoding=TEXT_ENCODING).strip()
            except OSError:
                continue
            if vid.lower() != vendor_id.lower() or pid.lower() != product_id.lower():
                continue

            return SdrInfo(
                connected    = True,
                usb_id       = usb_id,
                manufacturer = _read_sysfs(device_dir,     "manufacturer"),
                product      = _read_sysfs(device_dir,     "product"),
                serial       = _read_sysfs(device_dir,     "serial"),
                speed_mbps   = _read_sysfs(device_dir,     "speed"),
                bus          = _read_sysfs_int(device_dir, "busnum"),
                device       = _read_sysfs_int(device_dir, "devnum"),
                max_power_ma = _read_sysfs_int(device_dir, "bMaxPower"),
                firmware_ver = _read_sysfs(device_dir,     "bcdDevice"),
            )
    except Exception:
        logger.warning("read_sdr_info: sysfs scan failed for id=%s", usb_id, exc_info=True)

    return SdrInfo(connected=False, usb_id=usb_id)


def sdr_connected(usb_id: str) -> bool:
    """Return True if the SDR dongle with the given VID:PID is present in sysfs."""
    return read_sdr_info(usb_id).connected
