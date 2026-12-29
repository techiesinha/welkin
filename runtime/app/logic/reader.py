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
  8       cpu         'L' low   / 'N' normal / 'H' heating / 'C' critical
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

from app.constants import TEXT_ENCODING, PACKET_LENGTH, HEALTH_LENGTH, STATUS_LENGTH, PACKET_FIELD_SEP
from app.readers.config import Config
from app.readers import health, status


def read(cfg: Config) -> bytes:
    h = health.snapshot(cfg)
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
