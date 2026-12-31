"""
reader.py — assembles the 20-byte BLE status packet.

Single responsibility: combine health snapshot (bytes 1-13) and application
status (bytes 14-20) into exactly 20 bytes of UTF-8 plain text.

Knows the packet format. Knows nothing about BLE, sensors, or files directly
— delegates entirely to health.py and status.py.

Packet layout (all positions fixed, 1-indexed):
  1       alert       '!' fault / ' ' normal
  2       radio       'R' up    / 'r' down
  3       software    'S' up    / 's' down
  4       gps         'G' lock  / 'g' no fix
  5       space
  6       battery     '0'-'9'   / 'F' full / '?' unknown
  7       space
  8       cpu         'L' low   / 'N' normal / 'H' high / 'C' critical
  9       space
  10-12   uptime      e.g. '36h' (always 3 chars) — Welkin reads /proc/uptime
  13      space
  14-16   aircraft    3 digits from STATUS_FILE
  17      space
  18-20   range km    3 digits from STATUS_FILE

Welkin owns bytes 1-13. STATUS_FILE owns bytes 14-20 (7 bytes, e.g. '142 287').
If STATUS_FILE is missing or malformed, bytes 14-20 show 'XXXXXXX' — a clear
sentinel meaning no writer has run yet, distinct from valid data that is zero.
"""

from __future__ import annotations

import logging

from app.constants import (
    TEXT_ENCODING, PACKET_LENGTH, HEALTH_LENGTH, STATUS_LENGTH, PACKET_FIELD_SEP,
    RADIO_DOWN, SOFTWARE_DOWN, GPS_NO_FIX,
    BATTERY_CRITICAL_CODES, BATTERY_LOW_CODES,
    CPU_CRITICAL, CPU_HEATING, CPU_LOW,
)
from app.readers.config import Config
from app.readers import health, status

logger = logging.getLogger(__name__)

_last_snapshot: health.HealthSnapshot | None = None


def _log_health_changes(prev: health.HealthSnapshot | None, curr: health.HealthSnapshot) -> None:
    if prev is None or prev.radio != curr.radio:
        if curr.radio == RADIO_DOWN:
            logger.warning("health fault: radio DOWN (SDR USB device not detected)")
        elif prev is not None:
            logger.info("health recovered: radio UP")

    if prev is None or prev.software != curr.software:
        if curr.software == SOFTWARE_DOWN:
            logger.warning("health fault: software DOWN (decoder not running or stats stale)")
        elif prev is not None:
            logger.info("health recovered: software UP")

    if prev is None or prev.gps != curr.gps:
        if curr.gps == GPS_NO_FIX:
            logger.warning("health fault: GPS no fix (starting up, obstructed sky, or module fault)")
        elif prev is not None:
            logger.info("health recovered: GPS locked")

    if prev is None or prev.battery != curr.battery:
        if curr.battery in BATTERY_CRITICAL_CODES:
            logger.error("health fault: battery CRITICAL (%s, 0-9%% — below 15%% threshold)", curr.battery)
        elif curr.battery in BATTERY_LOW_CODES:
            logger.warning("health fault: battery LOW (%s, 10-29%% — below 30%% threshold)", curr.battery)
        elif prev is not None and prev.battery in (BATTERY_CRITICAL_CODES | BATTERY_LOW_CODES):
            logger.info("health recovered: battery above 30%% (%s)", curr.battery)

    if prev is None or prev.cpu != curr.cpu:
        if curr.cpu == CPU_CRITICAL:
            logger.error("health fault: CPU CRITICAL (%s, >=80 C — throttling active, shutdown risk)", curr.cpu)
        elif curr.cpu == CPU_HEATING:
            logger.warning("health fault: CPU HIGH (%s, 75-79 C — approaching throttle)", curr.cpu)
        elif curr.cpu == CPU_LOW:
            logger.warning("health fault: CPU LOW (%s, below 0 C — SD card and RAM at risk)", curr.cpu)
        elif prev is not None and prev.cpu in {CPU_CRITICAL, CPU_HEATING, CPU_LOW}:
            logger.info("health recovered: CPU temperature normal (%s)", curr.cpu)


def read(cfg: Config) -> bytes:
    global _last_snapshot
    h = health.snapshot(cfg)
    _log_health_changes(_last_snapshot, h)
    _last_snapshot = h
    s = status.read(cfg.status_file)

    # Bytes 1-13: Welkin owns entirely
    health_str = (
        f"{h.alert}{h.radio}{h.software}{h.gps}{PACKET_FIELD_SEP}"
        f"{h.battery}{PACKET_FIELD_SEP}"
        f"{h.cpu}{PACKET_FIELD_SEP}"
        f"{h.uptime}{PACKET_FIELD_SEP}"
    )

    # Encode before checking length: len() on a str counts Unicode code points,
    # not bytes. All current health chars are ASCII so the values are equal, but
    # measuring bytes is the correct contract (BLE packet is bytes, not chars).
    health_bytes = health_str.encode(TEXT_ENCODING)
    if len(health_bytes) != HEALTH_LENGTH:
        raise RuntimeError(f"health_str byte length {len(health_bytes)} != {HEALTH_LENGTH}")
    if len(s) != STATUS_LENGTH:
        raise RuntimeError(f"status length {len(s)} != {STATUS_LENGTH}")

    packet = health_bytes + s

    if len(packet) != PACKET_LENGTH:
        raise RuntimeError(f"packet length {len(packet)} != {PACKET_LENGTH}")

    return packet
