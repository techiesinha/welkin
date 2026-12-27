"""
codes.py — single source of truth for all BLE status packet codes.

Every status character used anywhere in the runtime is defined here.
No other file hardcodes these strings — all reference this module.
"""

# Alert (byte 1)
ALERT_FAULT  = "!"
ALERT_OK     = " "

# Radio — SDR hardware (byte 2)
RADIO_UP     = "R"
RADIO_DOWN   = "r"

# Software — ADS-B decoder (byte 3)
SOFTWARE_UP   = "S"
SOFTWARE_DOWN = "s"

# GPS lock (byte 4)
GPS_LOCKED   = "G"
GPS_NO_FIX   = "g"

# Battery level (byte 6)
BATTERY_FULL    = "F"
BATTERY_UNKNOWN = "?"
BATTERY_LEVELS  = "0123456789F"   # valid single-char battery values

# CPU temperature (byte 8)
CPU_LOW      = "L"   # below 0°C
CPU_NORMAL   = "N"   # 0–74°C
CPU_HEATING  = "H"   # 75–79°C
CPU_CRITICAL = "C"   # 80°C+

# Alert triggers — any of these values in their field fires ALERT_FAULT
ALERT_TRIGGER_BATTERY = {"0", "1"}
ALERT_TRIGGER_CPU     = {CPU_HEATING, CPU_CRITICAL}

# Text encoding used throughout the runtime — BLE packet, log files, subprocess output.
TEXT_ENCODING = "utf-8"
