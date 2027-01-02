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

from app.readers.config import Config, load as load_config  # noqa: E402
from app.os.sensors.sdr import read_sdr_info        # noqa: E402
from app.os.sensors.system import file_age_seconds, FILE_AGE_UNREADABLE  # noqa: E402
from common.decoders import detector as _detector   # noqa: E402
from common.locale.locale_en import (               # noqa: E402
    RADIO_USB_SPEED_LABELS,
    LBL_RADIO_STATUS,
    LBL_RADIO_VID_PID,
    LBL_RADIO_MANUFACTURER,
    LBL_RADIO_PRODUCT,
    LBL_RADIO_SERIAL,
    LBL_RADIO_FIRMWARE,
    LBL_RADIO_USB_SPEED,
    LBL_RADIO_USB_BUS,
    LBL_RADIO_MAX_POWER,
    LBL_RADIO_DECODER,
    LBL_RADIO_STATS_AGE,
    VAL_CONNECTED,
    VAL_NOT_CONNECTED,
    VAL_DECODER_RUNNING,
    VAL_DECODER_NO_STATS,
    VAL_DECODER_NOT_RUNNING,
    VAL_STATS_AGE_SKEW,
    VAL_STATS_AGE_UNREADABLE,
    VAL_STATS_AGE_SECONDS,
)

_LABEL_WIDTH = 22


def _row(label: str, value: str) -> str:
    return f"  {label:{_LABEL_WIDTH}}{value}"


def _fmt_firmware(raw: str) -> str:
    if len(raw) == 4:
        return f"{raw[0:2]}.{raw[2:4]}"
    return raw


def main() -> None:
    cfg  = load_config()
    info = read_sdr_info(cfg.sdr_usb_id)

    print(f"\n{cfg.app_name} Radio  —  SDR Dongle\n")

    print(_row(LBL_RADIO_STATUS, VAL_CONNECTED if info.connected else VAL_NOT_CONNECTED))
    print(_row(LBL_RADIO_VID_PID, info.usb_id))

    if not info.connected:
        print()
        return

    if info.manufacturer:
        print(_row(LBL_RADIO_MANUFACTURER, info.manufacturer))
    if info.product:
        print(_row(LBL_RADIO_PRODUCT, info.product))
    if info.serial:
        print(_row(LBL_RADIO_SERIAL, info.serial))
    if info.firmware_ver:
        print(_row(LBL_RADIO_FIRMWARE, _fmt_firmware(info.firmware_ver)))

    print()

    if info.speed_mbps:
        label = RADIO_USB_SPEED_LABELS.get(info.speed_mbps, f"{info.speed_mbps} Mbps")
        print(_row(LBL_RADIO_USB_SPEED, label))
    if info.bus is not None and info.device is not None:
        print(_row(LBL_RADIO_USB_BUS, f"{info.bus}:{info.device}"))
    if info.max_power_ma is not None:
        print(_row(LBL_RADIO_MAX_POWER, f"{info.max_power_ma} mA"))

    print()

    active = _detector.detect_running()
    if active is None:
        print(_row(LBL_RADIO_DECODER, VAL_DECODER_NOT_RUNNING))
    else:
        name           = active.get("running_name", "unknown")
        stats_file_str = active.get("stats_file", "")
        if stats_file_str:
            age = file_age_seconds(Path(stats_file_str))
            if age is None:
                age_str = VAL_STATS_AGE_SKEW
            elif age == FILE_AGE_UNREADABLE:
                age_str = VAL_STATS_AGE_UNREADABLE
            else:
                age_str = VAL_STATS_AGE_SECONDS.format(age=int(age))
            print(_row(LBL_RADIO_DECODER, VAL_DECODER_RUNNING.format(name=name)))
            print(_row(LBL_RADIO_STATS_AGE, age_str))
        else:
            print(_row(LBL_RADIO_DECODER, VAL_DECODER_NO_STATS.format(name=name)))

    print()


if __name__ == "__main__":
    main()
