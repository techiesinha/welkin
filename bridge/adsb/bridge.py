#!/usr/bin/env python3
"""
bridge.py — default ADS-B decoder bridge for Welkin.

Reads aircraft stats from a supported ADS-B decoder and writes the 7-byte
status payload to the common status file, which the Welkin runtime reads
for the data-pull BLE characteristic.

Status payload format (exactly 7 bytes, ASCII):
  NNN NNN   aircraft-count(3 digits) SPACE max-range-km(3 digits)

Usage:
  python3 bridge.py          Run the bridge loop (service mode)
  python3 bridge.py --list   List supported decoders and exit
  python3 bridge.py --status Show active decoder and current payload
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths — derived from this file's location (/opt/welkin/bridge/adsb/bridge.py)
# ---------------------------------------------------------------------------
_ADSB_DIR     = Path(__file__).resolve().parent          # /opt/welkin/bridge/adsb
_BRIDGE_DIR   = _ADSB_DIR.parent                         # /opt/welkin/bridge
_WELKIN_DIR   = _BRIDGE_DIR.parent                       # /opt/welkin
_COMMON_CFG   = _WELKIN_DIR / "common" / "config.json"
_BRIDGE_CFG   = _ADSB_DIR / "config.json"
_DECODERS_DIR = _ADSB_DIR / "decoder-configs"

sys.path.insert(0, str(_WELKIN_DIR))
from common.constants import (  # noqa: E402
    LOG_TIMESTAMP_FMT,
    STATUS_ENCODING,
    STATUS_LENGTH,
    TEXT_ENCODING,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt=LOG_TIMESTAMP_FMT,
    stream=sys.stdout,
)
logger = logging.getLogger("welkin.bridge")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_MAX_FIELD_VAL        = 999
_METRES_PER_KM        = 1000
_CFG_KEY_STATUS_FILE  = "status_file"
_CFG_KEY_RUN_INTERVAL = "run_interval_sec"
_DEFAULT_RUN_INTERVAL = 60
_FD_CLOSED: int       = -1   # sentinel: fd has been closed; skip double-close in finally


def _format_payload(aircraft: int, range_km: int) -> bytes:
    """Encode aircraft count and range into the fixed 7-byte ASCII payload."""
    return f"{aircraft:03d} {range_km:03d}".encode(STATUS_ENCODING)


_STATUS_FALLBACK = _format_payload(0, 0)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def _load_json(path: Path, label: str) -> dict:
    try:
        return json.loads(path.read_text(encoding=TEXT_ENCODING))
    except FileNotFoundError:
        logger.error("%s not found at %s", label, path)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        logger.error("%s is not valid JSON: %s", label, exc)
        sys.exit(1)


def _load_decoders() -> list[dict]:
    decoders = []
    for path in sorted(_DECODERS_DIR.glob("*.json")):
        try:
            d = json.loads(path.read_text(encoding=TEXT_ENCODING))
            decoders.append(d)
        except Exception as exc:
            logger.warning("Failed to load decoder definition %s: %s", path.name, exc)
    return decoders


# ---------------------------------------------------------------------------
# Decoder detection
# ---------------------------------------------------------------------------

def _is_running(process_names: list[str]) -> bool:
    try:
        for pid_dir in Path("/proc").iterdir():
            if not pid_dir.name.isdigit():
                continue
            comm = pid_dir / "comm"
            try:
                if comm.read_text(encoding=TEXT_ENCODING).strip() in process_names:
                    return True
            except (PermissionError, FileNotFoundError, UnicodeDecodeError):
                continue
    except OSError as exc:
        logger.warning("_is_running: failed to scan /proc: %s", exc)
    return False


def _detect_decoder(decoders: list[dict]) -> dict | None:
    for decoder in decoders:
        if _is_running(decoder.get("process_names", [])):
            return decoder
    return None


# ---------------------------------------------------------------------------
# Stats reading
# ---------------------------------------------------------------------------

def _get_nested(data: object, path: list[str]) -> object:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)  # type: ignore[union-attr]
        if data is None:
            return None
    return data


def _read_stats(decoder: dict) -> tuple[int, int]:
    try:
        stats_file    = Path(decoder["stats_file"])
        aircraft_path = decoder["aircraft_field"]
        distance_path = decoder["distance_field"]
    except KeyError as exc:
        logger.warning("Decoder definition missing required key %s — skipping", exc)
        return 0, 0

    try:
        data = json.loads(stats_file.read_text(encoding=TEXT_ENCODING))
    except Exception as exc:
        logger.warning("Failed to read stats file %s: %s", stats_file, exc)
        return 0, 0

    try:
        aircraft_raw = _get_nested(data, aircraft_path)
        distance_raw = _get_nested(data, distance_path)
        aircraft = min(_MAX_FIELD_VAL, int(aircraft_raw or 0))
        range_km = min(_MAX_FIELD_VAL, round((float(distance_raw or 0)) / _METRES_PER_KM))
        return aircraft, range_km
    except Exception as exc:
        logger.warning("Failed to parse stats: %s", exc)
        return 0, 0


# ---------------------------------------------------------------------------
# Status file writing
# ---------------------------------------------------------------------------

def _atomic_write(status_file: Path, payload: bytes) -> None:
    """Write payload atomically via a temp file + os.replace().

    fdatasync() flushes the file data before the rename so a crash between
    write and replace cannot leave a zero-length file visible to readers.
    The directory fsync() makes the rename itself durable — without it the
    new directory entry can be lost on power failure even though the data was
    flushed.
    """
    status_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=status_file.parent, prefix=".status-")
    _replaced = False  # True once os.replace succeeds; tmp no longer exists after that
    try:
        os.write(fd, payload)
        os.fdatasync(fd)
        os.close(fd)
        fd = _FD_CLOSED  # prevent double-close in finally
        os.replace(tmp, status_file)
        _replaced = True  # tmp is gone; status_file is now the committed payload
        dir_fd = os.open(str(status_file.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        if not _replaced:
            # tmp still exists under its temp name — remove it.
            # If _replaced is True, os.replace already renamed tmp → status_file;
            # calling os.unlink(tmp) would raise FileNotFoundError and silently
            # discard the exception, but would not delete status_file. Guard
            # explicitly anyway so the intent is unambiguous.
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise
    finally:
        if fd != _FD_CLOSED:
            try:
                os.close(fd)
            except OSError:
                pass


def _write_status(status_file: Path, aircraft: int, range_km: int) -> None:
    payload = _format_payload(aircraft, range_km)
    if len(payload) != STATUS_LENGTH:
        raise RuntimeError(f"payload length {len(payload)} != {STATUS_LENGTH}")
    try:
        _atomic_write(status_file, payload)
    except Exception as exc:
        logger.error("Failed to write status file %s: %s", status_file, exc)


def _write_fallback(status_file: Path) -> None:
    try:
        _atomic_write(status_file, _STATUS_FALLBACK)
    except Exception as exc:
        logger.error("Failed to write fallback status: %s", status_file, exc)


# ---------------------------------------------------------------------------
# --list / --status commands
# ---------------------------------------------------------------------------

def _cmd_list(decoders: list[dict]) -> None:
    print("Supported decoders:")
    for d in decoders:
        processes = ", ".join(d.get("process_names", []))
        running   = "RUNNING" if _is_running(d.get("process_names", [])) else "not running"
        print(f"  {d.get('name', '<unnamed>'):<20} processes: {processes:<30} [{running}]")
    if not decoders:
        print(f"  (none — check {_DECODERS_DIR}/)")


def _cmd_status(decoders: list[dict], status_file: Path) -> None:
    decoder = _detect_decoder(decoders)
    print(f"  Active decoder:  {decoder.get('name', '<unnamed>') if decoder else 'none detected'}")
    if decoder:
        aircraft_path = decoder.get("aircraft_field", [])
        distance_path = decoder.get("distance_field", [])
        if aircraft_path:
            print(f"  Aircraft field:  {' > '.join(str(k) for k in aircraft_path)}")
        if distance_path:
            print(f"  Distance field:  {' > '.join(str(k) for k in distance_path)}")
    if status_file.exists():
        try:
            raw   = status_file.read_bytes().decode(STATUS_ENCODING, errors="replace").strip()
            parts = raw.split()
            if len(parts) == 2:
                aircraft_str, range_str = parts
                print(f"  BLE payload:     {raw}")
                print(f"    bytes 14-16:   {aircraft_str}  (aircraft count)")
                print(f"    bytes 18-20:   {range_str}  (max range, km)")
            else:
                print(f"  BLE payload:     {raw}  (unexpected format)")
        except Exception:
            print("  BLE payload:     (unreadable)")
    else:
        print("  BLE payload:     000 000  (bridge not running or no data yet)")


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main() -> None:
    if "--list" in sys.argv:
        _cmd_list(_load_decoders())
        return

    if "--status" in sys.argv:
        common = _load_json(_COMMON_CFG, "common/config.json")
        if _CFG_KEY_STATUS_FILE not in common:
            logger.error("common/config.json is missing required key '%s'", _CFG_KEY_STATUS_FILE)
            sys.exit(1)
        _cmd_status(_load_decoders(), Path(common[_CFG_KEY_STATUS_FILE]))
        return

    common   = _load_json(_COMMON_CFG, "common/config.json")
    bridge   = _load_json(_BRIDGE_CFG, "bridge/adsb/config.json")
    decoders = _load_decoders()

    if _CFG_KEY_STATUS_FILE not in common:
        logger.error("common/config.json is missing required key '%s'", _CFG_KEY_STATUS_FILE)
        sys.exit(1)
    status_file = Path(common[_CFG_KEY_STATUS_FILE])

    try:
        interval_sec = int(bridge.get(_CFG_KEY_RUN_INTERVAL, _DEFAULT_RUN_INTERVAL))
    except (ValueError, TypeError) as exc:
        logger.error("bridge/config.json: invalid value for '%s': %s", _CFG_KEY_RUN_INTERVAL, exc)
        sys.exit(1)

    logger.info(
        "bridge started — status_file: %s, interval: %ds, decoders loaded: %d",
        status_file, interval_sec, len(decoders),
    )

    while True:
        decoder = _detect_decoder(decoders)
        if decoder is None:
            logger.debug("No supported decoder running — writing fallback")
            _write_fallback(status_file)
        else:
            aircraft, range_km = _read_stats(decoder)
            _write_status(status_file, aircraft, range_km)
            logger.debug(
                "Wrote %03d %03d (decoder: %s)", aircraft, range_km, decoder["name"],
            )
        time.sleep(interval_sec)


if __name__ == "__main__":
    main()
