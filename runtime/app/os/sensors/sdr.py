"""
sdr.py — SDR dongle presence detection.

Checks whether the configured RTL-SDR USB dongle is physically connected
by scanning sysfs for the exact VID:PID. No udev, no lsusb subprocess.
Returns raw boolean — no interpretation or formatting.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_USB_DEVICES_PATH = Path("/sys/bus/usb/devices")


def sdr_connected(usb_id: str) -> bool:
    """Return True if the SDR dongle with the given VID:PID is present in sysfs."""
    vendor_id, _, product_id = usb_id.partition(":")
    if not vendor_id or not product_id:
        logger.warning("sdr_connected: malformed usb_id=%s (expected VID:PID)", usb_id)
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
        logger.warning("sdr_connected: sysfs scan failed for id=%s", usb_id, exc_info=True)
        return False
