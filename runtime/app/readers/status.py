"""
status.py — reads the 7-byte application STATUS_FILE.

Single responsibility: read the file at the configured path and return
exactly 7 bytes. Knows nothing about BLE, health checks, or the format
of the data inside the file — that is entirely the application's concern.

If the file is missing, unreadable, or wrong length, returns a safe
7-byte fallback so the BLE packet is always exactly 20 bytes.
"""

from __future__ import annotations

from pathlib import Path

from app.constants import STATUS_LENGTH as _STATUS_LENGTH

_FALLBACK_BYTES = b"000 000"

def read(status_file: Path) -> bytes:
    try:
        data = status_file.read_bytes()
    except OSError:
        return _FALLBACK_BYTES

    data = data.rstrip(b"\r\n")

    if len(data) != _STATUS_LENGTH:
        return _FALLBACK_BYTES

    if not all(0x20 <= b <= 0x7E for b in data):
        return _FALLBACK_BYTES

    return data
