"""
radio_report.py — full SDR radio detail for 'welkin radio'.

Reads SDR hardware info from sysfs and decoder status from /proc and the
stats file. Invoked by the welkin CLI — not run directly.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

_RUNTIME_DIR = Path(__file__).resolve().parents[2]
_INSTALL_DIR = _RUNTIME_DIR.parent
if str(_RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(_RUNTIME_DIR))
if str(_INSTALL_DIR) not in sys.path:
    sys.path.insert(0, str(_INSTALL_DIR))

logging.disable(logging.CRITICAL)

from app.readers.config import Config               # noqa: E402
from app.os.sensors.sdr import read_sdr_info        # noqa: E402
from app.os.sensors.system import file_age_seconds, FILE_AGE_UNREADABLE  # noqa: E402
from common.decoders import detector as _detector   # noqa: E402

_LABEL_WIDTH = 22

_USB_SPEED_LABELS = {
    "1.5":   "Low-Speed USB 1.0  (1.5 Mbps)",
    "12":    "Full-Speed USB 1.1  (12 Mbps)",
    "480":   "Hi-Speed USB 2.0  (480 Mbps)",
    "5000":  "SuperSpeed USB 3.0  (5 Gbps)",
    "10000": "SuperSpeed+ USB 3.1  (10 Gbps)",
}


def _row(label: str, value: str) -> str:
    return f"  {label:{_LABEL_WIDTH}}{value}"


def _fmt_firmware(raw: str) -> str:
    if len(raw) == 4:
        return f"{raw[0:2]}.{raw[2:4]}"
    return raw


def main() -> None:
    cfg  = Config.load()
    info = read_sdr_info(cfg.sdr_usb_id)

    print(f"\n{cfg.app_name} Radio  —  SDR Dongle\n")

    print(_row("Status:", "Connected" if info.connected else "Not connected"))
    print(_row("Configured VID:PID:", info.usb_id))

    if not info.connected:
        print()
        return

    if info.manufacturer:
        print(_row("Manufacturer:", info.manufacturer))
    if info.product:
        print(_row("Product:", info.product))
    if info.serial:
        print(_row("Serial number:", info.serial))
    if info.firmware_ver:
        print(_row("Firmware version:", _fmt_firmware(info.firmware_ver)))

    print()

    if info.speed_mbps:
        label = _USB_SPEED_LABELS.get(info.speed_mbps, f"{info.speed_mbps} Mbps")
        print(_row("USB speed:", label))
    if info.bus is not None and info.device is not None:
        print(_row("USB bus:device:", f"{info.bus}:{info.device}"))
    if info.max_power_ma is not None:
        print(_row("Max power draw:", f"{info.max_power_ma} mA"))

    print()

    active = _detector.detect_running()
    if active is None:
        print(_row("Decoder:", "Not running"))
    else:
        name = active.get("name", "unknown")
        stats_file_str = active.get("stats_file", "")
        if stats_file_str:
            age = file_age_seconds(Path(stats_file_str))
            if age is None:
                age_str = "clock skew (indeterminate)"
            elif age == FILE_AGE_UNREADABLE:
                age_str = "stats file unreadable"
            else:
                age_str = f"{int(age)} s ago"
            print(_row("Decoder:", f"{name}  (running)"))
            print(_row("Stats file age:", age_str))
        else:
            print(_row("Decoder:", f"{name}  (running, no stats file)"))

    print()


if __name__ == "__main__":
    main()
