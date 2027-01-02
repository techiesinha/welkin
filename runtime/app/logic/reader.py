"""
reader.py — assembles the 20-byte BLE status packet.

Single responsibility: combine health fields into exactly 20 bytes of
UTF-8 plain text. Delegates entirely to health.py; no direct OS or file access.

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
  10-12   uptime      e.g. '36h' (always 3 chars)
  13      space
  14-15   under-voltage  'NV' normal / 'LV' low (active or this-boot) / 'NA' unavailable
  16      space
  17-18   decoder restarts  '00'-'99' / '++' overflow / '??' unreadable
  19-20   reserved    spaces

The BLE beacon is readable by any device without authentication — no usage
or operational data (connection counts, storage, client lists) may appear here.
"""

from __future__ import annotations

import logging

from app.constants import (
    TEXT_ENCODING, PACKET_LENGTH, HEALTH_LENGTH, PACKET_FIELD_SEP,
    RADIO_DOWN, SOFTWARE_DOWN, GPS_NO_FIX,
    BATTERY_CRITICAL_CODES, BATTERY_LOW_CODES,
    CPU_CRITICAL, CPU_HEATING, CPU_LOW,
    UVOLT_FAULT, UVOLT_UNKNOWN,
    DECODER_RESTART_UNKNOWN,
)
from app.readers.config import Config
from app.readers import health

logger = logging.getLogger(__name__)

# Bytes 19-20: reserved space. The BLE data-pull characteristic is unauthenticated —
# any scanner can read it. Usage data (client counts, storage, device identities)
# must not appear here.
_HEALTH_BYTES: int   = 18   # bytes 1-18: health (uvolt 14-15, sep 16, restarts 17-18)
_RESERVED_BYTES: int = PACKET_LENGTH - _HEALTH_BYTES   # 2 bytes (positions 19-20)
_RESERVED_PAD: str   = PACKET_FIELD_SEP * _RESERVED_BYTES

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

    if prev is None or prev.uvolt != curr.uvolt:
        if curr.uvolt == UVOLT_FAULT:
            logger.warning("health fault: under-voltage detected (power supply marginal — check USB cable/adapter)")
        elif curr.uvolt == UVOLT_UNKNOWN:
            logger.info("health: under-voltage sensor unavailable (non-Pi hardware or old firmware)")
        elif prev is not None and prev.uvolt == UVOLT_FAULT:
            logger.info("health recovered: under-voltage cleared")

    if prev is None or prev.decoder_restarts != curr.decoder_restarts:
        if curr.decoder_restarts not in (DECODER_RESTART_UNKNOWN, "00"):
            logger.warning(
                "health: decoder restart count changed to %s (uptime: %s)",
                curr.decoder_restarts, curr.uptime,
            )


def read(cfg: Config) -> bytes:
    global _last_snapshot
    h = health.snapshot(cfg)
    _log_health_changes(_last_snapshot, h)
    _last_snapshot = h

    packet_str = (
        f"{h.alert}{h.radio}{h.software}{h.gps}{PACKET_FIELD_SEP}"   # bytes 1-5
        f"{h.battery}{PACKET_FIELD_SEP}"                               # bytes 6-7
        f"{h.cpu}{PACKET_FIELD_SEP}"                                   # bytes 8-9
        f"{h.uptime}{PACKET_FIELD_SEP}"                               # bytes 10-13
        f"{h.uvolt}"                                                   # bytes 14-15
        f"{PACKET_FIELD_SEP}"                                          # byte 16
        f"{h.decoder_restarts}"                                        # bytes 17-18
        f"{_RESERVED_PAD}"                                             # bytes 19-20
    )

    packet = packet_str.encode(TEXT_ENCODING)
    if len(packet) != PACKET_LENGTH:
        raise RuntimeError(f"packet length {len(packet)} != {PACKET_LENGTH}")

    return packet
