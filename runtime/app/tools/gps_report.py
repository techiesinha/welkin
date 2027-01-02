"""
gps_report.py — full GPS detail for 'welkin gps'.

Reads all available NMEA data from the GPS serial device and formats it
with full units and precision. Invoked by the welkin CLI — not run directly.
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
from app.os.sensors import read_gps_data        # noqa: E402
from common.locale.locale_en import (           # noqa: E402
    GPS_FIX_LABELS,
    GPS_HDOP_THRESHOLDS,
    GPS_HDOP_LABEL_POOR,
    LBL_GPS_FIX,
    LBL_GPS_SATELLITES,
    LBL_GPS_HDOP,
    LBL_GPS_LATITUDE,
    LBL_GPS_LONGITUDE,
    LBL_GPS_ALTITUDE,
    LBL_GPS_GEOID,
    LBL_GPS_UTC_TIME,
    LBL_GPS_DATE,
    LBL_GPS_SPEED,
    LBL_GPS_TRACK,
    LBL_GPS_DGPS_AGE,
    MSG_GPS_NO_DEVICE,
)

_LABEL_WIDTH = 26


def _hdop_label(hdop: float) -> str:
    for threshold, label in GPS_HDOP_THRESHOLDS:
        if hdop <= threshold:
            return label
    return GPS_HDOP_LABEL_POOR


def _fmt_latlon(deg: float, is_lat: bool) -> str:
    hemi = ("N" if deg >= 0 else "S") if is_lat else ("E" if deg >= 0 else "W")
    abs_deg = abs(deg)
    d = int(abs_deg)
    m = (abs_deg - d) * 60.0
    return f"{d:03d}°{m:07.4f}' {hemi}  ({deg:+.6f}°)"


def _fmt_utc(raw: str) -> str:
    if len(raw) >= 6:
        return f"{raw[0:2]}:{raw[2:4]}:{raw[4:6]} UTC"
    return raw


def _fmt_date(raw: str) -> str:
    if len(raw) == 6:
        return f"20{raw[4:6]}-{raw[2:4]}-{raw[0:2]}"
    return raw


def _row(label: str, value: str) -> str:
    return f"  {label:{_LABEL_WIDTH}}{value}"


def main() -> None:
    cfg  = load_config()
    data = read_gps_data(cfg.gps_device)

    print(f"\n{cfg.app_name} GPS  —  {cfg.gps_device}\n")

    if data.no_device:
        print(f"  {MSG_GPS_NO_DEVICE}")
        print(f"  Configured device: {cfg.gps_device}")
        print()
        return

    fix_label = GPS_FIX_LABELS.get(data.fix_quality, f"Unknown (quality {data.fix_quality})")
    print(_row(LBL_GPS_FIX, f"{fix_label}  (quality {data.fix_quality})"))

    sats = str(data.satellites) if data.satellites is not None else "—"
    print(_row(LBL_GPS_SATELLITES, sats))

    if data.hdop is not None:
        print(_row(LBL_GPS_HDOP, f"{data.hdop:.1f}  ({_hdop_label(data.hdop)})"))
    else:
        print(_row(LBL_GPS_HDOP, "—"))

    print()

    if data.latitude is not None:
        print(_row(LBL_GPS_LATITUDE, _fmt_latlon(data.latitude, is_lat=True)))
    else:
        print(_row(LBL_GPS_LATITUDE, "—"))

    if data.longitude is not None:
        print(_row(LBL_GPS_LONGITUDE, _fmt_latlon(data.longitude, is_lat=False)))
    else:
        print(_row(LBL_GPS_LONGITUDE, "—"))

    if data.altitude_m is not None:
        print(_row(LBL_GPS_ALTITUDE, f"{data.altitude_m:.1f} m"))
    else:
        print(_row(LBL_GPS_ALTITUDE, "—"))

    if data.geoid_sep_m is not None:
        print(_row(LBL_GPS_GEOID, f"{data.geoid_sep_m:.1f} m  (WGS84 ellipsoid above MSL)"))
    else:
        print(_row(LBL_GPS_GEOID, "—"))

    print()

    if data.utc_time is not None:
        print(_row(LBL_GPS_UTC_TIME, _fmt_utc(data.utc_time)))
    else:
        print(_row(LBL_GPS_UTC_TIME, "—"))

    if data.date is not None:
        print(_row(LBL_GPS_DATE, _fmt_date(data.date)))
    else:
        print(_row(LBL_GPS_DATE, "—  (no GPRMC or void fix)"))

    if data.speed_kt is not None:
        print(_row(LBL_GPS_SPEED, f"{data.speed_kt:.1f} kt  ({data.speed_kt * 1.852:.1f} km/h)"))
    else:
        print(_row(LBL_GPS_SPEED, "—"))

    if data.track_deg is not None:
        print(_row(LBL_GPS_TRACK, f"{data.track_deg:.1f}°"))
    else:
        print(_row(LBL_GPS_TRACK, "—"))

    if data.dgps_age_s is not None:
        print(_row(LBL_GPS_DGPS_AGE, f"{data.dgps_age_s:.0f} s"))

    print()


if __name__ == "__main__":
    main()
