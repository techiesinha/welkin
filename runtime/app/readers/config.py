"""
config.py — loads and validates runtime/runtime-config.json.

Single responsibility: parse the config file, validate types and presence,
expose a typed Config object. Nothing else in the runtime reads config files
directly — everything goes through this module.
"""

from __future__ import annotations

import datetime
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

from app.constants import TEXT_ENCODING, WIFI_TX_POWER_MIN_DBM, WIFI_TX_POWER_MAX_DBM
from common.constants import LOG_TIMESTAMP_FMT

_CONFIG_FILE = Path(__file__).resolve().parents[2] / "runtime-config.json"


class Config(NamedTuple):
    app_name:                   str
    ble_service:                str
    web_service:                str
    bridge_service:             str
    sdr_usb_id:                 str
    decoder_status_max_age:     int
    gps_device:                 Path
    status_file:                Path
    security_log:               Path
    crash_log:                  Path
    run_dir:                    Path
    max_ble_connections:        int
    ssh_port:                   int
    decoder_web_port:           int
    wifi_ap_interface:          str
    wifi_ap_conn_name:          str
    wifi_ap_psk:                str
    wifi_ap_tx_power_dbm:       int
    wifi_ap_up_timeout:         int
    wifi_ap_down_timeout:       int
    wifi_ap_max_clients:        int
    wifi_ap_auto_down_sec:      int
    wifi_ap_idle_down_sec:      int
    web_inactivity_timeout_min: int
    log_timestamp_fmt:          str


_USB_ID_RE = re.compile(r'^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$')  # VID:PID — 4 hex digits each

_TX_POWER_MIN: int = WIFI_TX_POWER_MIN_DBM
_TX_POWER_MAX: int = WIFI_TX_POWER_MAX_DBM

_BLE_CONNECTIONS_MAX:        int =    5   # operator policy maximum for simultaneous BLE connections
_WIFI_CLIENTS_MAX:           int =    5   # operator policy maximum for simultaneous WiFi AP clients
_WEB_INACTIVITY_TIMEOUT_MAX: int =  480   # minutes — 8 hours; beyond this is a misconfiguration
_WIFI_AP_IDLE_DOWN_MIN:      int =   30   # seconds — less than this is impractically noisy
_WIFI_AP_IDLE_DOWN_MAX:      int = 3600   # seconds — 1 hour; beyond this defeats the purpose

_PSK_MIN_LEN: int =  8  # WPA2 minimum
_PSK_MAX_LEN: int = 24  # operator policy maximum (WPA2 allows up to 63; we cap shorter)


def _require_str(data: dict, key: str, display_key: str = "") -> str:
    val = data.get(key)
    name = display_key or key
    if not isinstance(val, str) or not val.strip():
        print(f"runtime-config.json: missing or empty string key '{name}'", file=sys.stderr)
        sys.exit(1)
    return val.strip()


def _require_usb_id(data: dict, key: str, display_key: str = "") -> str:
    val = _require_str(data, key, display_key)
    name = display_key or key
    if not _USB_ID_RE.match(val):
        print(
            f"runtime-config.json: '{name}' must be in VID:PID format (4 hex digits each, e.g. 0bda:2838), got '{val}'",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def _require_int(data: dict, key: str, display_key: str = "") -> int:
    val = data.get(key)
    name = display_key or key
    if not isinstance(val, int) or isinstance(val, bool):
        print(f"runtime-config.json: missing or non-integer key '{name}'", file=sys.stderr)
        sys.exit(1)
    return val


def _require_positive_int(data: dict, key: str, display_key: str = "") -> int:
    val = _require_int(data, key, display_key)
    name = display_key or key
    if val <= 0:
        print(f"runtime-config.json: '{name}' must be a positive integer, got {val}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_int_range(data: dict, key: str, min_val: int, max_val: int, display_key: str = "") -> int:
    val = _require_int(data, key, display_key)
    name = display_key or key
    if not (min_val <= val <= max_val):
        print(f"runtime-config.json: '{name}' must be in [{min_val}, {max_val}], got {val}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_psk(data: dict, key: str, display_key: str = "") -> str:
    val = _require_str(data, key, display_key)
    name = display_key or key
    if not (_PSK_MIN_LEN <= len(val) <= _PSK_MAX_LEN):
        print(
            f"runtime-config.json: '{name}' must be {_PSK_MIN_LEN}–{_PSK_MAX_LEN} characters (WPA2 PSK requirement), got {len(val)}",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


_PORT_MIN = 1
_PORT_MAX = 65535


def _require_port(data: dict, key: str, display_key: str = "") -> int:
    val = _require_int(data, key, display_key)
    name = display_key or key
    if not (_PORT_MIN <= val <= _PORT_MAX):
        print(f"runtime-config.json: '{name}' must be in [{_PORT_MIN}, {_PORT_MAX}], got {val}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_abspath(data: dict, key: str, display_key: str = "") -> Path:
    val = _require_str(data, key, display_key)
    name = display_key or key
    path = Path(val)
    if not path.is_absolute():
        print(f"runtime-config.json: '{name}' must be an absolute path, got '{val}'", file=sys.stderr)
        sys.exit(1)
    return path


def _require_strftime_fmt(data: dict, key: str, display_key: str = "") -> str:
    val = _require_str(data, key, display_key)
    name = display_key or key
    try:
        datetime.datetime(2000, 1, 1, 0, 0, 0).strftime(val)
    except ValueError as exc:
        print(f"runtime-config.json: '{name}' is not a valid strftime format: {exc}", file=sys.stderr)
        sys.exit(1)
    return val


def _require_tx_power(data: dict, key: str, display_key: str = "") -> int:
    val = _require_int(data, key, display_key)
    name = display_key or key
    if not (_TX_POWER_MIN <= val <= _TX_POWER_MAX):
        print(
            f"runtime-config.json: '{name}' must be in [{_TX_POWER_MIN}, {_TX_POWER_MAX}] dBm, got {val}",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def load() -> Config:
    try:
        data = json.loads(_CONFIG_FILE.read_text(encoding=TEXT_ENCODING))
    except FileNotFoundError:
        print(f"runtime-config.json not found at {_CONFIG_FILE}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        print(f"runtime-config.json is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)

    # Extract nested sections; default to empty dict so missing sections
    # produce a clear missing-key error below rather than a KeyError here.
    app     = data.get("app", {})
    svc     = data.get("services", {})
    hw      = data.get("hardware", {})
    ble     = data.get("ble", {})
    wifi    = data.get("wifi", {})
    wifi_ap = wifi.get("access_point", {})
    wifi_to = wifi.get("timeouts", {})
    ssh     = data.get("ssh", {})
    net     = data.get("network", {})
    log     = data.get("logging", {})
    paths   = data.get("paths", {})
    dec     = data.get("decoder", {})
    web     = data.get("web", {})

    return Config(
        app_name                   = _require_str(app,            "name",               "app.name"),
        ble_service                = _require_str(svc,            "ble",                "services.ble"),
        web_service                = _require_str(svc,            "web",                "services.web"),
        bridge_service             = _require_str(svc,            "bridge",             "services.bridge"),
        sdr_usb_id                 = _require_usb_id(hw,          "sdr_usb_id",         "hardware.sdr_usb_id"),
        decoder_status_max_age     = _require_positive_int(dec,   "status_max_age",     "decoder.status_max_age"),
        gps_device                 = _require_abspath(hw,         "gps_device",         "hardware.gps_device"),
        status_file                = _require_abspath(paths,      "status_file",        "paths.status_file"),
        security_log               = _require_abspath(log,        "security_log",       "logging.security_log"),
        crash_log                  = _require_abspath(log,        "crash_log",          "logging.crash_log"),
        run_dir                    = _require_abspath(paths,      "run_dir",            "paths.run_dir"),
        max_ble_connections        = _require_int_range(ble, "max_connections", 1, _BLE_CONNECTIONS_MAX, "ble.max_connections"),
        ssh_port                   = _require_port(ssh,           "port",               "ssh.port"),
        decoder_web_port           = _require_port(net,           "decoder_web_port",   "network.decoder_web_port"),
        wifi_ap_interface          = _require_str(wifi_ap,        "interface",          "wifi.access_point.interface"),
        wifi_ap_conn_name          = _require_str(wifi_ap,        "conn_name",          "wifi.access_point.conn_name"),
        wifi_ap_psk                = _require_psk(wifi_ap,        "psk",                "wifi.access_point.psk"),
        wifi_ap_tx_power_dbm       = _require_tx_power(wifi_ap,   "tx_power_dbm",       "wifi.access_point.tx_power_dbm"),
        wifi_ap_up_timeout         = _require_positive_int(wifi_to,"up",                "wifi.timeouts.up"),
        wifi_ap_down_timeout       = _require_positive_int(wifi_to,"down",              "wifi.timeouts.down"),
        wifi_ap_max_clients        = _require_int_range(wifi_ap,  "max_clients", 1, _WIFI_CLIENTS_MAX, "wifi.access_point.max_clients"),
        wifi_ap_auto_down_sec      = _require_positive_int(wifi_ap,"auto_down_sec",     "wifi.access_point.auto_down_sec"),
        wifi_ap_idle_down_sec      = _require_int_range(wifi_ap, "idle_down_sec", _WIFI_AP_IDLE_DOWN_MIN, _WIFI_AP_IDLE_DOWN_MAX, "wifi.access_point.idle_down_sec"),
        web_inactivity_timeout_min = _require_int_range(web, "inactivity_timeout_min", 1, _WEB_INACTIVITY_TIMEOUT_MAX, "web.inactivity_timeout_min"),
        log_timestamp_fmt          = LOG_TIMESTAMP_FMT,
    )
