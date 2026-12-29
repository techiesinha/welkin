"""
common/decoders — shared decoder detection for bridge and runtime.

Single responsibility: load decoder configs for the active bridge from
common/decoders/<active_bridge>/ and detect which decoder process is running.

Used by both bridge/ and runtime/ — neither package imports from the other.
Active bridge selection lives in common/bridge.json so both trees share one
source of truth.

Usage:
    from common import decoders as _decoders
    cfg = _decoders.detect_running()   # dict or None
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final

from common.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_DECODERS_DIR: Final[Path] = Path(__file__).resolve().parent
_BRIDGE_CFG:   Final[Path] = _DECODERS_DIR.parent / "bridge.json"

_PROC_PATH:         Final[Path] = Path("/proc")
_PROC_COMM_MAX_LEN: Final[int]  = 15   # Linux truncates /proc/<pid>/comm at 15 chars


def active_bridge() -> str:
    """Return the active bridge name from common/bridge.json, or '' on error."""
    try:
        return json.loads(_BRIDGE_CFG.read_text(encoding=TEXT_ENCODING)).get("active_bridge", "")
    except Exception as exc:
        logger.error("decoders: failed to read %s: %s", _BRIDGE_CFG, exc)
        return ""


def load_configs(bridge: str | None = None) -> list[dict]:
    """Return all decoder configs for the given bridge (default: active bridge).

    Each config dict is the parsed JSON from common/decoders/<bridge>/*.json.
    Returns [] if no bridge is active, the directory is missing, or no configs found.
    """
    if bridge is None:
        bridge = active_bridge()
    if not bridge:
        return []
    decoders_dir = _DECODERS_DIR / bridge
    configs: list[dict] = []
    try:
        for path in sorted(decoders_dir.glob("*.json")):
            try:
                configs.append(json.loads(path.read_text(encoding=TEXT_ENCODING)))
            except Exception as exc:
                logger.warning("decoders: failed to load %s: %s", path.name, exc)
    except OSError as exc:
        logger.warning("decoders: failed to scan %s: %s", decoders_dir, exc)
    return configs


def detect_running(configs: list[dict] | None = None) -> dict | None:
    """Return the config of the first running decoder, or None.

    Scans /proc for any process name listed in each config's 'process_names'.
    If configs is None, loads configs for the active bridge automatically.
    """
    if configs is None:
        configs = load_configs()
    for cfg in configs:
        if _any_running(cfg.get("process_names", [])):
            return cfg
    return None


def _any_running(process_names: list[str]) -> bool:
    """Return True if any name in process_names appears in /proc/<pid>/comm.

    Truncates each name to _PROC_COMM_MAX_LEN before comparing — Linux writes
    only the first 15 characters into /proc/<pid>/comm.
    """
    if not process_names:
        return False
    truncated = {n[:_PROC_COMM_MAX_LEN] for n in process_names}
    try:
        for entry in _PROC_PATH.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text(encoding=TEXT_ENCODING).strip()
                if comm in truncated:
                    return True
            except OSError:
                continue
    except OSError as exc:
        logger.warning("decoders: failed to scan /proc: %s", exc)
    return False
