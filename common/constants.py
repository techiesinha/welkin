"""
Shared code constants for both runtime/ and bridge/.

LOG_TIMESTAMP_FMT is loaded from common/common-config.json so all consumers —
Python, shell scripts, and Ansible — share one definition.

TEXT_ENCODING, STATUS_ENCODING, STATUS_LENGTH are fixed protocol constants;
they are not operator-configurable and live here rather than in common-config.json.
"""

from __future__ import annotations

import json
from pathlib import Path

_cfg = json.loads((Path(__file__).parent / "common-config.json").read_text(encoding="utf-8"))

LOG_TIMESTAMP_FMT: str = _cfg["logging"]["timestamp_fmt"]

# Authentication mode names — SSOT for all log entries and session markers.
# Used by: runtime/app/web/app.py, runtime/app/service/ble-gatt-service.py
AUTH_MODE_BLE: str = "ble"
AUTH_MODE_SSH: str = "ssh"
AUTH_MODE_WEB: str = "web"

# Linux group names — SSOT for group-based access checks across all trees.
# admin/viewer: BLE auth roles mapped to Linux groups.
# sudo: identifies the super admin (created by Pi Imager, never changed by scripts).
# welkin-ssh: all accounts permitted to reach SSH and the web portal.
GROUP_ADMIN:      str = "admin"
GROUP_VIEWER:     str = "viewer"
GROUP_SUDO:       str = "sudo"
GROUP_WELKIN_SSH: str = "welkin-ssh"

# General text encoding: log files, config files, subprocess output, BLE packets.
TEXT_ENCODING   = "utf-8"

# Status file encoding: the 7-byte bridge payload is pure ASCII ("NNN NNN").
STATUS_ENCODING = "ascii"

# Bytes in the bridge status file — must equal STATUS_LENGTH in runtime/app/constants.py.
STATUS_LENGTH   = 7
