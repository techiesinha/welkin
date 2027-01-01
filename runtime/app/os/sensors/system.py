"""
system.py — system-level reads from /proc and the filesystem.

Covers uptime, file age, and process presence — all sourced from
/proc or standard stat(). Returns raw values only.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_UPTIME_PATH    = Path("/proc/uptime")
_PROC_PATH      = Path("/proc")
_PROC_COMM_FILE = "comm"   # /proc/<pid>/comm — truncated to 15 chars by Linux

FILE_AGE_UNREADABLE: float = float("inf")  # stat() failed; always >= any max_age threshold


def read_uptime_seconds() -> float | None:
    try:
        return float(_UPTIME_PATH.read_text(encoding=TEXT_ENCODING).split()[0])
    except Exception:
        logger.warning("read_uptime_seconds: failed to read %s", _UPTIME_PATH, exc_info=True)
        return None


def process_running(name: str) -> bool:
    """Return True if a process with the given name is currently running.

    Scans /proc directly. Linux truncates /proc/<pid>/comm at 15 chars;
    all process names used here are well under that limit.
    """
    try:
        for entry in _PROC_PATH.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if (entry / _PROC_COMM_FILE).read_text(encoding=TEXT_ENCODING).strip() == name:
                    return True
            except OSError:
                pass
        return False
    except Exception:
        logger.warning("process_running: failed to scan /proc for process=%s", name, exc_info=True)
        return False


def file_age_seconds(path: Path) -> float | None:
    """Return the age of path in seconds, or a sentinel on error.

    Returns:
        float >= 0              — normal age
        None                    — clock is behind the file's mtime (Rule 15: no RTC;
                                  treat conservatively as UP rather than incorrectly stale)
        FILE_AGE_UNREADABLE     — file cannot be stat'd; always >= any max_age threshold
    """
    try:
        age = time.time() - path.stat().st_mtime
        if age < 0:
            return None
        return age
    except FileNotFoundError:
        logger.debug("file_age_seconds: %s not found", path)
        return FILE_AGE_UNREADABLE
    except OSError:
        logger.warning("file_age_seconds: cannot stat %s", path, exc_info=True)
        return FILE_AGE_UNREADABLE
