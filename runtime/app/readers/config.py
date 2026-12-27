"""
config.py — loads and validates runtime/config.json.

Single responsibility: parse config.json, validate types and presence,
expose a typed Config object. Nothing else in the runtime reads config.json
directly — everything goes through this module.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import NamedTuple

from app.constants import TEXT_ENCODING

_CONFIG_FILE = Path(__file__).resolve().parent.parent.parent / "config.json"


class Config(NamedTuple):
    app_name:               str
    ble_service:            str
    sdr_usb_id:             str
    decoder_process:        str
    decoder_status_file:    Path
    decoder_status_max_age: int
    gps_device:             Path
    status_file:            Path
    security_log:           Path
    crash_log:              Path
    run_dir:                Path
    max_ble_connections:    int
    ssh_port:               int
    pan_conn_prefix:        str
    pan_static_ip:          str
    bt_cmd_timeout:         int
    bt_discoverable_timeout:int
    bt_pair_timeout:        int
    bt_trust_timeout:       int
    bt_connect_timeout:     int
    nmcli_up_timeout:       int
    nmcli_down_timeout:     int
    log_timestamp_fmt:      str


def _require_str(data: dict, key: str) -> str:
    val = data.get(key)
    if not isinstance(val, str) or not val.strip():
        print(f"config.json: missing or empty string key '{key}'", file=sys.stderr)
        sys.exit(1)
    return val.strip()


def _require_int(data: dict, key: str) -> int:
    val = data.get(key)
    if not isinstance(val, int) or isinstance(val, bool):
        print(f"config.json: missing or non-integer key '{key}'", file=sys.stderr)
        sys.exit(1)
    return val


def _require_positive_int(data: dict, key: str) -> int:
    val = _require_int(data, key)
    if val <= 0:
        print(f"config.json: '{key}' must be a positive integer, got {val}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_nonneg_int(data: dict, key: str) -> int:
    val = _require_int(data, key)
    if val < 0:
        print(f"config.json: '{key}' must be a non-negative integer, got {val}", file=sys.stderr)
        sys.exit(1)
    return val


_SSH_PORT_MIN = 1
_SSH_PORT_MAX = 65535


def _require_ssh_port(data: dict) -> int:
    val = _require_int(data, "ssh_port")
    if not (_SSH_PORT_MIN <= val <= _SSH_PORT_MAX):
        print(f"config.json: 'ssh_port' must be in [{_SSH_PORT_MIN}, {_SSH_PORT_MAX}], got {val}", file=sys.stderr)
        sys.exit(1)
    return val


def load() -> Config:
    try:
        data = json.loads(_CONFIG_FILE.read_text(encoding=TEXT_ENCODING))
    except FileNotFoundError:
        print(f"config.json not found at {_CONFIG_FILE}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        print(f"config.json is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)

    return Config(
        app_name                = _require_str(data, "app_name"),
        ble_service             = _require_str(data, "ble_service"),
        sdr_usb_id              = _require_str(data, "sdr_usb_id"),
        decoder_process         = _require_str(data, "decoder_process"),
        decoder_status_file     = Path(_require_str(data, "decoder_status_file")),
        decoder_status_max_age  = _require_positive_int(data, "decoder_status_max_age"),
        gps_device              = Path(_require_str(data, "gps_device")),
        status_file             = Path(_require_str(data, "status_file")),
        security_log            = Path(_require_str(data, "security_log")),
        crash_log               = Path(_require_str(data, "crash_log")),
        run_dir                 = Path(_require_str(data, "run_dir")),
        max_ble_connections     = _require_positive_int(data, "max_ble_connections"),
        ssh_port                = _require_ssh_port(data),
        pan_conn_prefix         = _require_str(data, "pan_conn_prefix"),
        pan_static_ip           = _require_str(data, "pan_static_ip"),
        bt_cmd_timeout          = _require_positive_int(data, "bt_cmd_timeout"),
        bt_discoverable_timeout = _require_nonneg_int(data, "bt_discoverable_timeout"),
        bt_pair_timeout         = _require_positive_int(data, "bt_pair_timeout"),
        bt_trust_timeout        = _require_positive_int(data, "bt_trust_timeout"),
        bt_connect_timeout      = _require_positive_int(data, "bt_connect_timeout"),
        nmcli_up_timeout        = _require_positive_int(data, "nmcli_up_timeout"),
        nmcli_down_timeout      = _require_positive_int(data, "nmcli_down_timeout"),
        log_timestamp_fmt       = _require_str(data, "log_timestamp_fmt"),
    )
