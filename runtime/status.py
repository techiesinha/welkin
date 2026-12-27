"""
status.py — reads the 11-byte application STATUS_FILE.

Single responsibility: read the file at the configured path and return
exactly 11 bytes. Knows nothing about BLE, health checks, or the format
of the data inside the file — that is entirely the application's concern.

If the file is missing, unreadable, or wrong length, returns a safe
11-byte fallback so the BLE packet is always exactly 20 bytes.
"""

from __future__ import annotations

from pathlib import Path

_STATUS_LENGTH  = 7
_FALLBACK_BYTES = b"000 000"

assert len(_FALLBACK_BYTES) == _STATUS_LENGTH


def read(status_file: Path) -> bytes:
    try:
        data = status_file.read_bytes()
    except OSError:
        return _FALLBACK_BYTES

    if len(data) != _STATUS_LENGTH:
        return _FALLBACK_BYTES

    return data
