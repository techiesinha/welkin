#!/usr/bin/env python3
"""
run.py — bridge launcher for Welkin.

Reads common/decoders/decoder-config.json for active_decoder_type, then exec()s
into that bridge's bridge.py, forwarding all arguments unchanged.
Called by welkin-bridge.service and by the welkin CLI.
"""
import json
import os
import sys
from pathlib import Path

_BRIDGE_DIR = Path(__file__).resolve().parent
_WELKIN_DIR = _BRIDGE_DIR.parent
_CFG        = _WELKIN_DIR / "common" / "decoders" / "decoder-config.json"

try:
    active = json.loads(_CFG.read_text(encoding="utf-8"))["active_decoder_type"]
except Exception as exc:
    sys.exit(f"welkin-bridge: cannot read active bridge from {_CFG}: {exc}")

script = None
for _d in _BRIDGE_DIR.iterdir():
    if not _d.is_dir():
        continue
    _bcfg = _d / f"{_d.name}-config.json"
    if not _bcfg.exists():
        continue
    try:
        if json.loads(_bcfg.read_text(encoding="utf-8")).get("name") == active:
            script = _d / "bridge.py"
            break
    except Exception:
        continue

if script is None or not script.exists():
    sys.exit(f"welkin-bridge: active bridge '{active}' not found in {_BRIDGE_DIR}")

os.execv(sys.executable, [sys.executable, str(script)] + sys.argv[1:])
