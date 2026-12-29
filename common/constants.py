"""
Shared code constants for both runtime/ and bridge/.

Group names and log_timestamp_fmt are loaded from common/config.json so all
consumers — Python, shell scripts, and Ansible — share one definition.

TEXT_ENCODING, STATUS_ENCODING, STATUS_LENGTH are fixed protocol constants;
they are not operator-configurable and live here rather than in config.json.
"""

from __future__ import annotations

import json
from pathlib import Path

_cfg = json.loads((Path(__file__).parent / "config.json").read_text(encoding="utf-8"))

GROUP_ADMIN:       str = _cfg["group_admin"]
GROUP_VIEWER:      str = _cfg["group_viewer"]
LOG_TIMESTAMP_FMT: str = _cfg["log_timestamp_fmt"]

# General text encoding: log files, config files, subprocess output, BLE packets.
TEXT_ENCODING   = "utf-8"

# Status file encoding: the 7-byte bridge payload is pure ASCII ("NNN NNN").
STATUS_ENCODING = "ascii"

# Bytes in the bridge status file — must equal STATUS_LENGTH in runtime/app/constants.py.
STATUS_LENGTH   = 7
