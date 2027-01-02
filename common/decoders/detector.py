"""
detector.py — shared decoder detection for bridge and runtime.

Single responsibility: load decoder configs for the active decoder type from
common/decoders/<active_decoder_type>/ and detect which decoder process is running.

Used by both bridge/ and runtime/ — neither package imports from the other.
Active decoder type is stored in common/decoders/decoder-config.json so both
trees share one source of truth. All decoder-related files live in this one folder.

Usage:
    from common.decoders import detector as _detector
    cfg = _detector.detect_running()   # dict or None
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final

from common.constants import TEXT_ENCODING

logger = logging.getLogger(__name__)

_DECODERS_DIR: Final[Path] = Path(__file__).resolve().parent
_CFG:          Final[Path] = _DECODERS_DIR / "decoder-config.json"

_PROC_PATH:         Final[Path] = Path("/proc")
_PROC_COMM_MAX_LEN: Final[int]  = 15   # Linux truncates /proc/<pid>/comm at 15 chars


def active_decoder_type() -> str:
    """Return the active decoder type from common/decoders/decoder-config.json, or '' on error."""
    try:
        return json.loads(_CFG.read_text(encoding=TEXT_ENCODING)).get("active_decoder_type", "")
    except Exception as exc:
        logger.error("decoders: failed to read %s: %s", _CFG, exc)
        return ""


def load_configs(decoder_type: str | None = None) -> list[dict]:
    """Return all decoder configs for the given type (default: active decoder type).

    Each config dict is the parsed JSON from common/decoders/<decoder_type>/*.json.
    Returns [] if no type is active, the directory is missing, or no configs found.
    """
    if decoder_type is None:
        decoder_type = active_decoder_type()
    if not decoder_type:
        return []
    decoders_dir = _DECODERS_DIR / decoder_type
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
    The returned dict is a shallow copy of the config with one extra key:
      'running_name' — the actual process name found in /proc (may differ from
      'name' when a config lists multiple process_names variants).
    If configs is None, loads configs for the active decoder type automatically.
    """
    if configs is None:
        configs = load_configs()
    for cfg in configs:
        running = _find_running(cfg.get("process_names", []))
        if running is not None:
            return {**cfg, "running_name": running}
    return None


def _find_running(process_names: list[str]) -> str | None:
    """Return the first process name from process_names found in /proc/<pid>/comm, or None.

    Truncates each name to _PROC_COMM_MAX_LEN before comparing — Linux writes
    only the first 15 characters into /proc/<pid>/comm. Returns the original
    (untruncated) name so callers see the full configured name.
    """
    if not process_names:
        return None
    truncated = {n[:_PROC_COMM_MAX_LEN]: n for n in process_names}
    try:
        for entry in _PROC_PATH.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text(encoding=TEXT_ENCODING).strip()
                if comm in truncated:
                    return truncated[comm]
            except OSError:
                continue
    except OSError as exc:
        logger.warning("decoders: failed to scan /proc: %s", exc)
    return None
