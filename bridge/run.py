#!/usr/bin/env python3
"""
run.py — bridge launcher for Welkin.

Reads bridge/config.json to find the active bridge, then exec()s into
that bridge's app/bridge.py, forwarding all arguments unchanged.
Called by welkin-bridge.service and by the welkin CLI.
"""
import json
import os
import sys
from pathlib import Path

_BRIDGE_DIR = Path(__file__).resolve().parent
_CFG        = _BRIDGE_DIR / "config.json"

try:
    active = json.loads(_CFG.read_text())["active_bridge"]
except Exception as exc:
    sys.exit(f"welkin-bridge: cannot read active bridge from {_CFG}: {exc}")

script = _BRIDGE_DIR / active / "app" / "bridge.py"
if not script.exists():
    sys.exit(f"welkin-bridge: active bridge '{active}' not found ({script})")

os.execv(sys.executable, [sys.executable, str(script)] + sys.argv[1:])
