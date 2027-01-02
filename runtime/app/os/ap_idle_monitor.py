#!/usr/bin/python3
"""
ap_idle_monitor.py — WiFi AP no-clients idle shutdown monitor.

Runs as a transient systemd unit (welkin-ap-monitor) started by wifi_ap.py
when the AP comes up. Polls the number of associated stations every
_POLL_INTERVAL_S seconds. If no stations have been seen for the duration
configured in wifi.access_point.idle_down_sec (runtime-config.json), calls
wifi_ap.py logout to tear down the AP.

Handles SIGTERM cleanly so systemctl stop completes without leaving the
process orphaned.

Must run as root (started by wifi_ap.py which runs under sudo).
"""

from __future__ import annotations

import signal
import subprocess
import sys
import time
from pathlib import Path

_runtime_root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_runtime_root))
sys.path.insert(0, str(_runtime_root.parent))

from app.readers.config import load as load_config  # noqa: E402

_POLL_INTERVAL_S: int = 30
_WIFI_AP_PY: Path = Path(__file__).resolve().parent / "wifi_ap.py"
_IW_TIMEOUT_S: int = 5


def _station_count(interface: str) -> int:
    """Return the number of associated stations, or 1 on error (fail safe)."""
    try:
        result = subprocess.run(
            ["iw", "dev", interface, "station", "dump"],
            capture_output=True, text=True, timeout=_IW_TIMEOUT_S,
        )
        if result.returncode != 0:
            return 1
        return sum(1 for line in result.stdout.splitlines() if line.startswith("Station "))
    except Exception:
        return 1


def main() -> None:
    cfg = load_config()
    idle_polls_needed: int = max(1, cfg.wifi_ap_idle_down_sec // _POLL_INTERVAL_S)
    consecutive_empty: int = 0

    def _handle_sigterm(_sig, _frame) -> None:
        sys.exit(0)

    signal.signal(signal.SIGTERM, _handle_sigterm)

    while True:
        time.sleep(_POLL_INTERVAL_S)
        count = _station_count(cfg.wifi_ap_interface)
        if count > 0:
            consecutive_empty = 0
        else:
            consecutive_empty += 1
            if consecutive_empty >= idle_polls_needed:
                subprocess.run(
                    ["/usr/bin/python3", str(_WIFI_AP_PY), "logout"],
                    timeout=30,
                )
                sys.exit(0)


if __name__ == "__main__":
    main()
