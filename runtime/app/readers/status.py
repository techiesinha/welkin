"""
status.py — reads the 7-byte application STATUS_FILE.

Single responsibility: read the file at the configured path and return
exactly 7 bytes. Knows nothing about BLE, health checks, or the format
of the data inside the file — that is entirely the application's concern.

If the file is missing, unreadable, or wrong length, returns a safe
7-byte fallback so the BLE packet is always exactly 20 bytes.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.constants import STATUS_LENGTH as _STATUS_LENGTH

logger = logging.getLogger(__name__)

_ASCII_PRINTABLE_MIN:    int   = ord(' ')   # 0x20 — first printable ASCII character
_ASCII_PRINTABLE_MAX:    int   = ord('~')   # 0x7E — last printable ASCII character

_FALLBACK_BYTES: bytes = b"000 000"
if len(_FALLBACK_BYTES) != _STATUS_LENGTH:
    raise ValueError(
        f"_FALLBACK_BYTES must be exactly {_STATUS_LENGTH} bytes to match STATUS_LENGTH"
    )

def read(status_file: Path) -> bytes:
    try:
        data = status_file.read_bytes()
    except OSError:
        logger.warning("status: cannot read %s — using fallback", status_file, exc_info=True)
        return _FALLBACK_BYTES

    data = data.rstrip(b"\r\n")

    if len(data) != _STATUS_LENGTH:
        logger.warning(
            "status: %s has wrong length (%d bytes, expected %d) — using fallback",
            status_file, len(data), _STATUS_LENGTH,
        )
        return _FALLBACK_BYTES

    if not all(_ASCII_PRINTABLE_MIN <= b <= _ASCII_PRINTABLE_MAX for b in data):
        logger.warning("status: %s contains non-printable bytes — using fallback", status_file)
        return _FALLBACK_BYTES

    return data
