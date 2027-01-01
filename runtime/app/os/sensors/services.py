"""
services.py — systemd service state reads.

Uses systemctl non-interactively to read service active state and restart
count. Returns raw values only.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_SYSTEMCTL_TIMEOUT_S = 5


@dataclass(frozen=True)
class ServiceInfo:
    name:     str
    active:   str        # systemctl is-active output: active / inactive / failed / ...
    restarts: int | None # NRestarts from systemctl show; None if unreadable


def read_service_info(name: str) -> ServiceInfo | None:
    """Return active state and restart count for a systemd service, or None if unreadable."""
    try:
        active = subprocess.run(
            ["systemctl", "is-active", name],
            capture_output=True, text=True, timeout=_SYSTEMCTL_TIMEOUT_S,
        ).stdout.strip()

        restarts_raw = subprocess.run(
            ["systemctl", "show", name, "--property=NRestarts", "--value"],
            capture_output=True, text=True, timeout=_SYSTEMCTL_TIMEOUT_S,
        ).stdout.strip()
        restarts = int(restarts_raw) if restarts_raw.isdigit() else None

        return ServiceInfo(name=name, active=active, restarts=restarts)
    except FileNotFoundError:
        return None   # systemctl not available (non-systemd or dev machine)
    except Exception:
        logger.warning("read_service_info: failed for %s", name, exc_info=True)
        return None
