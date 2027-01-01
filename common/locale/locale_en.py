"""
locale_en.py — all user-visible strings for Welkin (English).

Single source of truth for every string an operator or user reads:
characteristic labels shown in BLE scanner apps, auth response text, and
CLI usage messages printed by bt_pan.py. No protocol constants, no UUIDs,
no byte values — only display strings.

Imported by:
  runtime/app/constants.py          — GATT characteristic labels
  runtime/app/service/ble-gatt-service.py   — auth responses
  runtime/app/os/bt_pan.py             — CLI usage messages
"""

from __future__ import annotations

from typing import Final

# ---------------------------------------------------------------------------
# GATT characteristic User Description labels
# Displayed by nRF Connect and any standards-compliant BLE scanner app via
# the standard 0x2901 User Description descriptor on each characteristic.
# ---------------------------------------------------------------------------

CHAR_AUTHENTICATE:   Final[str] = "Authenticate: write user:pass, read OK/FAIL"
CHAR_STATION_STATUS: Final[str] = "Station Status: read [!]RSG bat cpu uptime aircraft max_km"
CHAR_ADMIN_SSH:      Final[str] = "Enable SSH: write 'connect' (admin only)"

# ---------------------------------------------------------------------------
# Auth characteristic read responses
# Returned as plain ASCII when the Login characteristic is read after a write.
# AUTH_OK_ADMIN is a format string; call .format(ip=...) at the call site.
# ---------------------------------------------------------------------------

AUTH_OK:       Final[str] = "OK>2"          # viewer: hint to read characteristic 2 (Station Status)
AUTH_OK_ADMIN: Final[str] = "OK {ip}>3"   # admin: hint to write 'connect' to characteristic 3 (Enable SSH); .format(ip=...) at call site
AUTH_FAIL:     Final[str] = "FAIL"
AUTH_HINT:     Final[str] = "1=Auth 2=Data 3=SSH"  # read before auth

# ---------------------------------------------------------------------------
# bt_pan.py CLI usage messages
# Shown to the operator when the script is called with wrong arguments.
# BT_PAN_USAGE is the top-level summary; the per-command strings are shown
# when a specific command is given without the required argument.
# ---------------------------------------------------------------------------

BT_PAN_USAGE:        Final[str] = "usage: {up <addr>|down <addr>|logout}"
BT_PAN_USAGE_UP:     Final[str] = "usage: up <phone-bt-address>"
BT_PAN_USAGE_DOWN:   Final[str] = "usage: down <phone-bt-address>"
BT_PAN_USAGE_LOGOUT: Final[str] = "usage: logout"

# ---------------------------------------------------------------------------
# Error messages
# Shown to the operator when a command fails a precondition check.
# Shell scripts carry equivalent strings inline (they cannot import Python).
# Format strings use .format(**kwargs) at the call site.
# ---------------------------------------------------------------------------

ERR_ROOT_REQUIRED:       Final[str] = "must be run as root"
ERR_SUDO_REQUIRED:       Final[str] = "requires sudo"
ERR_INVALID_ADDRESS:     Final[str] = "invalid address '{addr}' (expected AA:BB:CC:DD:EE:FF)"
ERR_INVALID_ACCOUNT_NAME: Final[str] = "invalid account name '{name}' — a-z/0-9/_/- only, starts with a letter, max {max} chars"
