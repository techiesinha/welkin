"""
config.py — loads and validates runtime/config.json.

Single responsibility: parse config.json, validate types and presence,
expose a typed Config object. Nothing else in the runtime reads config.json
directly — everything goes through this module.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

from app.constants import TEXT_ENCODING

_CONFIG_FILE  = Path(__file__).resolve().parents[2] / "config.json"
_COMMON_FILE  = Path(__file__).resolve().parents[3] / "common" / "config.json"


class Config(NamedTuple):
    app_name:               str
    ble_service:            str
    sdr_usb_id:             str
    decoder_process:        str
    decoder_status_file:    Path
    decoder_status_max_age: int
    gps_device:             Path
    status_file:            Path  # from common/config.json
    security_log:           Path
    crash_log:              Path
    run_dir:                Path
    max_ble_connections:    int
    ssh_port:               int
    decoder_web_port:       int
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


_PROC_COMM_MAX_LEN = 15  # Linux truncates /proc/<pid>/comm at 15 characters
_USB_ID_RE = re.compile(r'^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$')  # VID:PID — 4 hex digits each


def _require_str(data: dict, key: str) -> str:
    val = data.get(key)
    if not isinstance(val, str) or not val.strip():
        print(f"config.json: missing or empty string key '{key}'", file=sys.stderr)
        sys.exit(1)
    return val.strip()


def _require_usb_id(data: dict, key: str) -> str:
    val = _require_str(data, key)
    if not _USB_ID_RE.match(val):
        print(
            f"config.json: '{key}' must be in VID:PID format (4 hex digits each, e.g. 0bda:2838), got '{val}'",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def _require_process_name(data: dict, key: str) -> str:
    val = _require_str(data, key)
    if len(val) > _PROC_COMM_MAX_LEN:
        print(
            f"config.json: '{key}' is {len(val)} chars but Linux truncates /proc/<pid>/comm "
            f"at {_PROC_COMM_MAX_LEN} — process detection will never match; shorten the name",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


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


_PORT_MIN = 1
_PORT_MAX = 65535
_CIDR_MIN_PREFIX = 8  # prefix shorter than /8 would claim a default route on the PAN interface


def _require_port(data: dict, key: str) -> int:
    val = _require_int(data, key)
    if not (_PORT_MIN <= val <= _PORT_MAX):
        print(f"config.json: '{key}' must be in [{_PORT_MIN}, {_PORT_MAX}], got {val}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_abspath(data: dict, key: str) -> Path:
    val = _require_str(data, key)
    path = Path(val)
    if not path.is_absolute():
        print(f"config.json: '{key}' must be an absolute path, got '{val}'", file=sys.stderr)
        sys.exit(1)
    return path


def _require_strftime_fmt(data: dict, key: str) -> str:
    val = _require_str(data, key)
    try:
        datetime.datetime(2000, 1, 1, 0, 0, 0).strftime(val)
    except ValueError as exc:
        print(f"config.json: '{key}' is not a valid strftime format: {exc}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_cidr(data: dict, key: str) -> str:
    val = _require_str(data, key)
    try:
        iface = ipaddress.IPv4Interface(val)
    except ValueError:
        print(
            f"config.json: '{key}' must be a valid IPv4 CIDR address (e.g. 192.168.44.44/24), got '{val}'",
            file=sys.stderr,
        )
        sys.exit(1)
    if iface.ip == iface.network.network_address:
        print(
            f"config.json: '{key}' must be a host address, not a network address (got '{val}')",
            file=sys.stderr,
        )
        sys.exit(1)
    if iface.ip == iface.network.broadcast_address:
        print(
            f"config.json: '{key}' must be a host address, not the broadcast address (got '{val}')",
            file=sys.stderr,
        )
        sys.exit(1)
    if iface.network.prefixlen < _CIDR_MIN_PREFIX:
        print(
            f"config.json: '{key}' prefix /{iface.network.prefixlen} is too broad for a PAN assignment"
            f" (minimum /{_CIDR_MIN_PREFIX}); a /0 prefix would claim a default route on the PAN interface",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def load() -> Config:
    try:
        common = json.loads(_COMMON_FILE.read_text(encoding=TEXT_ENCODING))
    except FileNotFoundError:
        print(f"common/config.json not found at {_COMMON_FILE}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        print(f"common/config.json is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        data = json.loads(_CONFIG_FILE.read_text(encoding=TEXT_ENCODING))
    except FileNotFoundError:
        print(f"config.json not found at {_CONFIG_FILE}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        print(f"config.json is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)

    return Config(
        app_name                = _require_str(common, "app_name"),
        ble_service             = _require_str(data, "ble_service"),
        sdr_usb_id              = _require_usb_id(data, "sdr_usb_id"),
        decoder_process         = _require_process_name(data, "decoder_process"),
        decoder_status_file     = _require_abspath(data, "decoder_status_file"),
        decoder_status_max_age  = _require_positive_int(data, "decoder_status_max_age"),
        gps_device              = _require_abspath(data, "gps_device"),
        status_file             = _require_abspath(common, "status_file"),
        security_log            = _require_abspath(data, "security_log"),
        crash_log               = _require_abspath(data, "crash_log"),
        run_dir                 = _require_abspath(data, "run_dir"),
        max_ble_connections     = _require_positive_int(data, "max_ble_connections"),
        ssh_port                = _require_port(data, "ssh_port"),
        decoder_web_port        = _require_port(data, "decoder_web_port"),
        pan_conn_prefix         = _require_str(data, "pan_conn_prefix"),
        pan_static_ip           = _require_cidr(data, "pan_static_ip"),
        bt_cmd_timeout          = _require_positive_int(data, "bt_cmd_timeout"),
        bt_discoverable_timeout = _require_positive_int(data, "bt_discoverable_timeout"),
        bt_pair_timeout         = _require_positive_int(data, "bt_pair_timeout"),
        bt_trust_timeout        = _require_positive_int(data, "bt_trust_timeout"),
        bt_connect_timeout      = _require_positive_int(data, "bt_connect_timeout"),
        nmcli_up_timeout        = _require_positive_int(data, "nmcli_up_timeout"),
        nmcli_down_timeout      = _require_positive_int(data, "nmcli_down_timeout"),
        log_timestamp_fmt       = _require_strftime_fmt(common, "log_timestamp_fmt"),
    )
