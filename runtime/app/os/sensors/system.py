"""
system.py — system-level reads from /proc and the filesystem.

Covers uptime, RAM, storage, file age, and process presence.
Returns raw values only.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from app.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_UPTIME_PATH    = Path("/proc/uptime")
_MEMINFO_PATH   = Path("/proc/meminfo")
_PROC_PATH      = Path("/proc")
_PROC_COMM_FILE = "comm"   # /proc/<pid>/comm — truncated to 15 chars by Linux

_MEMINFO_KEY_TOTAL     = "MemTotal"
_MEMINFO_KEY_AVAILABLE = "MemAvailable"
_BYTES_PER_KB          = 1024

FILE_AGE_UNREADABLE: float = float("inf")  # stat() failed; always >= any max_age threshold


@dataclass(frozen=True)
class RamInfo:
    total_kb:     int
    available_kb: int

    @property
    def used_kb(self) -> int:
        return self.total_kb - self.available_kb

    @property
    def used_pct(self) -> int:
        return int(self.used_kb * 100 / self.total_kb) if self.total_kb else 0


@dataclass(frozen=True)
class StorageInfo:
    total_bytes: int
    used_bytes:  int

    @property
    def used_pct(self) -> int:
        return int(self.used_bytes * 100 / self.total_bytes) if self.total_bytes else 0


def read_uptime_seconds() -> float | None:
    try:
        return float(_UPTIME_PATH.read_text(encoding=TEXT_ENCODING).split()[0])
    except Exception:
        logger.warning("read_uptime_seconds: failed to read %s", _UPTIME_PATH, exc_info=True)
        return None


def read_ram_info() -> RamInfo | None:
    """Return RAM totals from /proc/meminfo, or None if unreadable."""
    try:
        fields: dict[str, int] = {}
        for line in _MEMINFO_PATH.read_text(encoding=TEXT_ENCODING).splitlines():
            parts = line.split()
            if len(parts) >= 2:
                fields[parts[0].rstrip(":")] = int(parts[1])
        total     = fields.get(_MEMINFO_KEY_TOTAL)
        available = fields.get(_MEMINFO_KEY_AVAILABLE)
        if total is None or available is None:
            return None
        return RamInfo(total_kb=total, available_kb=available)
    except Exception:
        logger.warning("read_ram_info: failed to read %s", _MEMINFO_PATH, exc_info=True)
        return None


def read_storage_info(mount_point: str = "/") -> StorageInfo | None:
    """Return filesystem usage for mount_point via statvfs, or None if unreadable."""
    try:
        st    = os.statvfs(mount_point)
        total = st.f_blocks * st.f_frsize
        free  = st.f_bavail * st.f_frsize
        return StorageInfo(total_bytes=total, used_bytes=total - free)
    except Exception:
        logger.warning("read_storage_info: failed for %s", mount_point, exc_info=True)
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
