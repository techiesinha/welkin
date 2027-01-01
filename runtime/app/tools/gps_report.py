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

from app.readers.config import Config           # noqa: E402
from app.os.sensors import read_gps_data        # noqa: E402

_LABEL_WIDTH = 26

_FIX_LABELS = {
    0: "No fix",
    1: "GPS fix",
    2: "DGPS fix",
    3: "PPS fix",
    4: "RTK fixed",
    5: "RTK float",
    6: "Estimated (dead reckoning)",
    7: "Manual input",
    8: "Simulation",
}

_HDOP_LABELS = [
    (1.0,  "Ideal"),
    (2.0,  "Excellent"),
    (5.0,  "Good"),
    (10.0, "Moderate"),
    (20.0, "Fair"),
]


def _hdop_label(hdop: float) -> str:
    for threshold, label in _HDOP_LABELS:
        if hdop <= threshold:
            return label
    return "Poor"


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
    cfg  = Config.load()
    data = read_gps_data(cfg.gps_device)

    print(f"\n{cfg.app_name} GPS  —  {cfg.gps_device}\n")

    if data.no_device:
        print("  GPS device not found — no module connected or wrong device path.")
        print(f"  Configured device: {cfg.gps_device}")
        print()
        return

    fix_label = _FIX_LABELS.get(data.fix_quality, f"Unknown (quality {data.fix_quality})")
    print(_row("Fix:", f"{fix_label}  (quality {data.fix_quality})"))

    sats = str(data.satellites) if data.satellites is not None else "—"
    print(_row("Satellites in use:", sats))

    if data.hdop is not None:
        print(_row("HDOP:", f"{data.hdop:.1f}  ({_hdop_label(data.hdop)})"))
    else:
        print(_row("HDOP:", "—"))

    print()

    if data.latitude is not None:
        print(_row("Latitude:", _fmt_latlon(data.latitude, is_lat=True)))
    else:
        print(_row("Latitude:", "—"))

    if data.longitude is not None:
        print(_row("Longitude:", _fmt_latlon(data.longitude, is_lat=False)))
    else:
        print(_row("Longitude:", "—"))

    if data.altitude_m is not None:
        print(_row("Altitude (MSL):", f"{data.altitude_m:.1f} m"))
    else:
        print(_row("Altitude (MSL):", "—"))

    if data.geoid_sep_m is not None:
        print(_row("Geoid separation:", f"{data.geoid_sep_m:.1f} m  (WGS84 ellipsoid above MSL)"))
    else:
        print(_row("Geoid separation:", "—"))

    print()

    if data.utc_time is not None:
        print(_row("UTC time (GPS):", _fmt_utc(data.utc_time)))
    else:
        print(_row("UTC time (GPS):", "—"))

    if data.date is not None:
        print(_row("Date (GPS):", _fmt_date(data.date)))
    else:
        print(_row("Date (GPS):", "—  (no GPRMC or void fix)"))

    if data.speed_kt is not None:
        print(_row("Speed over ground:", f"{data.speed_kt:.1f} kt  ({data.speed_kt * 1.852:.1f} km/h)"))
    else:
        print(_row("Speed over ground:", "—"))

    if data.track_deg is not None:
        print(_row("True track:", f"{data.track_deg:.1f}°"))
    else:
        print(_row("True track:", "—"))

    if data.dgps_age_s is not None:
        print(_row("DGPS correction age:", f"{data.dgps_age_s:.0f} s"))

    print()


if __name__ == "__main__":
    main()
