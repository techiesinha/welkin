"""
locale_en.py — all user-visible strings for Welkin (English).

Single source of truth for every string an operator or user reads:
characteristic labels shown in BLE scanner apps, auth response text, and
CLI display strings printed by the report tools and bt_pan.py. No protocol
constants, no UUIDs, no byte values — only display strings.

Imported by:
  runtime/app/constants.py                    — GATT characteristic labels
  runtime/app/service/ble-gatt-service.py     — auth responses
  runtime/app/os/bt_pan.py                    — CLI usage messages
  runtime/app/tools/health_report.py          — field labels and status values
  runtime/app/tools/gps_report.py             — field labels and lookup tables
  runtime/app/tools/radio_report.py           — field labels and lookup tables
"""

from __future__ import annotations

from typing import Dict, Final, List, Tuple

# ---------------------------------------------------------------------------
# GATT characteristic User Description labels
# Displayed by nRF Connect and any standards-compliant BLE scanner app via
# the standard 0x2901 User Description descriptor on each characteristic.
# ---------------------------------------------------------------------------

CHAR_AUTHENTICATE:   Final[str] = "Login+Status: write user:pass, read health"
CHAR_STATION_STATUS: Final[str] = "Station Status: read [!]RSG bat cpu uptime aircraft max_km"
CHAR_ADMIN_SSH:      Final[str] = "SSH: read status, write connect (admin)"

# ---------------------------------------------------------------------------
# Characteristic 1 (Login+Data) read responses
# Returned as plain ASCII; padded to PACKET_LENGTH at the call site.
# ---------------------------------------------------------------------------

CHAR1_NOT_AUTH: Final[str] = "Login required!"

# ---------------------------------------------------------------------------
# Characteristic 2 (SSH) read responses
# All fit within PACKET_LENGTH when padded; CHAR2_SSH_UP is a format string.
# Call .format(ip=...) at the call site; max IPv4 is 15 chars, total <= 20.
# ---------------------------------------------------------------------------

CHAR2_NOT_AUTH: Final[str] = "BLE Login needed!"   # not authenticated or not admin
CHAR2_HINT:     Final[str] = "write: connect"       # admin authenticated, BT not yet up
CHAR2_SSH_UP:   Final[str] = "SSH: {ip}"            # admin authenticated, BT network up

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

# ---------------------------------------------------------------------------
# Health report — field labels
# ---------------------------------------------------------------------------

LBL_HEALTH_ALERT:        Final[str] = "Alert:"
LBL_HEALTH_RADIO:        Final[str] = "Radio:"
LBL_HEALTH_SOFTWARE:     Final[str] = "Software:"
LBL_HEALTH_SOFTWARE_NAME: Final[str] = "Software name:"
LBL_HEALTH_GPS:          Final[str] = "GPS:"
LBL_HEALTH_BATTERY:      Final[str] = "Battery:"
LBL_HEALTH_UPTIME:       Final[str] = "Uptime:"

# CPU field labels (used in health report)
LBL_CPU_TEMPERATURE:       Final[str] = "CPU temperature:"
LBL_CPU_FREQUENCY:         Final[str] = "CPU frequency:"
LBL_CPU_LOAD:              Final[str] = "CPU load (1 min):"
LBL_CPU_UNDERVOLTAGE_NOW:  Final[str] = "CPU under-voltage (now):"
LBL_CPU_UNDERVOLTAGE_BOOT: Final[str] = "CPU under-voltage (this boot):"

# Health report — status values
VAL_FAULT:    Final[str] = "FAULT"
VAL_OK:       Final[str] = "OK"
VAL_UP:       Final[str] = "Up"
VAL_DOWN:     Final[str] = "Down"
VAL_LOCKED:   Final[str] = "Locked"
VAL_NO_FIX:   Final[str] = "No fix"
VAL_YES:      Final[str] = "Yes"
VAL_NO:       Final[str] = "No"
VAL_ACTIVE:   Final[str] = "Active"
VAL_INACTIVE: Final[str] = "Inactive"
VAL_NONE:     Final[str] = "None"

# Network / connectivity field labels
LBL_RAM:           Final[str] = "RAM:"
LBL_STORAGE:       Final[str] = "Storage:"
LBL_BLE_CONNECTED: Final[str] = "BLE connected:"
LBL_BT_NETWORK:    Final[str] = "BT network:"
LBL_INTERNET:      Final[str] = "Internet:"
LBL_IP_ADDRESS:    Final[str] = "IP address:"
LBL_MDNS:          Final[str] = "mDNS:"

# Health report — CPU temperature band labels (keyed by constants.CPU_*)
HEALTH_CPU_LABELS: Final[Dict[str, str]] = {
    "L": "Low  (SD card / RAM risk)",
    "N": "Normal",
    "H": "High  (approaching throttle)",
    "C": "Critical  (throttle active, shutdown risk)",
}

# Health report — battery status labels
HEALTH_BATTERY_UNKNOWN: Final[str] = "Unknown  (no sensor fitted)"
HEALTH_BATTERY_FULL:    Final[str] = "100%  (Full)"

# ---------------------------------------------------------------------------
# GPS report — field labels
# ---------------------------------------------------------------------------

LBL_GPS_FIX:        Final[str] = "Fix:"
LBL_GPS_SATELLITES: Final[str] = "Satellites in use:"
LBL_GPS_HDOP:       Final[str] = "HDOP:"
LBL_GPS_LATITUDE:   Final[str] = "Latitude:"
LBL_GPS_LONGITUDE:  Final[str] = "Longitude:"
LBL_GPS_ALTITUDE:   Final[str] = "Altitude (MSL):"
LBL_GPS_GEOID:      Final[str] = "Geoid separation:"
LBL_GPS_UTC_TIME:   Final[str] = "UTC time (GPS):"
LBL_GPS_DATE:       Final[str] = "Date (GPS):"
LBL_GPS_SPEED:      Final[str] = "Speed over ground:"
LBL_GPS_TRACK:      Final[str] = "True track:"
LBL_GPS_DGPS_AGE:   Final[str] = "DGPS correction age:"

# GPS fix quality labels (keyed by NMEA fix quality integer 0–8)
GPS_FIX_LABELS: Final[Dict[int, str]] = {
    0: "No fix",
    1: "GPS fix",
    2: "DGPS fix",
    3: "PPS fix",
    4: "RTK fixed",
    5: "RTK float",
    6: "Estimated (dead reckoning)",
    7: "Manual input",
    8: "Simulation",
}

# GPS HDOP quality thresholds — ascending (threshold, label); anything above the last is "Poor"
GPS_HDOP_THRESHOLDS: Final[List[Tuple[float, str]]] = [
    (1.0,  "Ideal"),
    (2.0,  "Excellent"),
    (5.0,  "Good"),
    (10.0, "Moderate"),
    (20.0, "Fair"),
]
GPS_HDOP_LABEL_POOR: Final[str] = "Poor"

# GPS missing-device message
MSG_GPS_NO_DEVICE: Final[str] = "GPS device not found — no module connected or wrong device path."

# ---------------------------------------------------------------------------
# Radio report — field labels
# ---------------------------------------------------------------------------

LBL_RADIO_STATUS:       Final[str] = "Status:"
LBL_RADIO_VID_PID:      Final[str] = "Configured VID:PID:"
LBL_RADIO_MANUFACTURER: Final[str] = "Manufacturer:"
LBL_RADIO_PRODUCT:      Final[str] = "Product:"
LBL_RADIO_SERIAL:       Final[str] = "Serial number:"
LBL_RADIO_FIRMWARE:     Final[str] = "Firmware version:"
LBL_RADIO_USB_SPEED:    Final[str] = "USB speed:"
LBL_RADIO_USB_BUS:      Final[str] = "USB bus:device:"
LBL_RADIO_MAX_POWER:    Final[str] = "Max power draw:"
LBL_RADIO_DECODER:      Final[str] = "Decoder:"
LBL_RADIO_STATS_AGE:    Final[str] = "Stats file age:"

# Radio status values
VAL_CONNECTED:            Final[str] = "Connected"
VAL_NOT_CONNECTED:        Final[str] = "Not connected"
VAL_DECODER_RUNNING:      Final[str] = "{name}  (running)"
VAL_DECODER_NO_STATS:     Final[str] = "{name}  (running, no stats file)"
VAL_DECODER_NOT_RUNNING:  Final[str] = "Not running"
VAL_STATS_AGE_SKEW:       Final[str] = "clock skew (indeterminate)"
VAL_STATS_AGE_UNREADABLE: Final[str] = "stats file unreadable"
VAL_STATS_AGE_SECONDS:    Final[str] = "{age} s ago"

# USB link speed labels (keyed by speed string in Mbps as reported by sysfs)
RADIO_USB_SPEED_LABELS: Final[Dict[str, str]] = {
    "1.5":   "Low-Speed USB 1.0  (1.5 Mbps)",
    "12":    "Full-Speed USB 1.1  (12 Mbps)",
    "480":   "Hi-Speed USB 2.0  (480 Mbps)",
    "5000":  "SuperSpeed USB 3.0  (5 Gbps)",
    "10000": "SuperSpeed+ USB 3.1  (10 Gbps)",
}
