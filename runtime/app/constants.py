"""
constants.py — single source of truth for all BLE status packet and WiFi AP constants.

Every status character, threshold, and behavioural constant used anywhere in
the runtime is defined here. No other file hardcodes these values — all
reference this module.

Changing any value here affects every place that uses it. Comments on each
section state the accepted values, the hardware context, and what will break
if changed incorrectly.

Requires Python 3.11+ (Raspberry Pi OS Bookworm).
"""

from __future__ import annotations

import json as _json
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, TypeAlias

from common.constants import TEXT_ENCODING, STATUS_LENGTH as _STATUS_LENGTH_CHECK  # noqa: E402
from common.locale.locale_en import CHAR_STATION_STATUS, CHAR_WIFI_CONTROL  # noqa: E402


# ---------------------------------------------------------------------------
# Application identity
# ---------------------------------------------------------------------------
def _read_app_version() -> str:
    p = Path(__file__).resolve().parents[2] / "common" / "common-config.json"
    try:
        return _json.loads(p.read_text(encoding=TEXT_ENCODING))["app"]["version"]
    except Exception:
        return "unknown"

APP_VERSION: Final[str] = _read_app_version()

# ---------------------------------------------------------------------------
# BLE packet code types — strict Literal aliases, one per byte position.
#
# Using Literal means mypy/pyright rejects any attempt to pass the wrong
# field's code into the wrong function: a RadioCode ("R"/"r") cannot be
# accepted where a GpsCode ("G"/"g") is expected, even though both are str.
#
# DO NOT widen these to plain str — the whole point is field-level type safety.
# ---------------------------------------------------------------------------

#: Byte 1 — alert flag. "!" = any fault present; " " = all normal.
AlertCode: TypeAlias = Literal["!", " "]

#: Byte 2 — SDR radio hardware. Uppercase = good, lowercase = problem.
RadioCode: TypeAlias = Literal["R", "r"]

#: Byte 3 — ADS-B decoder software. Uppercase = good, lowercase = problem.
SoftwareCode: TypeAlias = Literal["S", "s"]

#: Byte 4 — GPS fix quality. Uppercase = good, lowercase = problem.
GpsCode: TypeAlias = Literal["G", "g"]

#: Byte 6 — battery level.
#: "0"–"9" = percentage decile (0 = 0–9%, 9 = 90–99%), "F" = 100%, "?" = no sensor.
BatteryCode: TypeAlias = Literal["F", "?", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"]

#: Byte 8 — CPU temp. "L" below 0°C | "N" 0–74°C normal | "H" 75–79°C high | "C" ≥80°C critical.
CpuCode: TypeAlias = Literal["L", "N", "H", "C"]

#: Bytes 14-15 — under-voltage. "NV" = normal, "LV" = low/fault, "NA" = sysfs unavailable.
UvoltCode: TypeAlias = Literal["NV", "LV", "NA"]


# ---------------------------------------------------------------------------
# Alert (byte 1)
# Clients render these characters literally — do not change.
# Accepted values: "!" for fault, " " (space) for normal.
# ---------------------------------------------------------------------------

ALERT_FAULT: Final[AlertCode] = "!"   # any peripheral fault present
ALERT_OK:    Final[AlertCode] = " "   # all fields in normal range


# ---------------------------------------------------------------------------
# Radio — SDR USB hardware (byte 2)
# Uppercase = detected, lowercase = missing. Triggers ALERT_FAULT when "r".
# Clients render literally — do not change.
# ---------------------------------------------------------------------------

RADIO_UP:   Final[RadioCode] = "R"   # SDR USB device detected by lsusb
RADIO_DOWN: Final[RadioCode] = "r"   # SDR hardware not detected


# ---------------------------------------------------------------------------
# Software — ADS-B decoder process (byte 3)
# Uppercase = running and fresh, lowercase = crashed or stale stats.json.
# Triggers ALERT_FAULT when "s". Clients render literally — do not change.
# ---------------------------------------------------------------------------

SOFTWARE_UP:   Final[SoftwareCode] = "S"   # decoder alive; stats.json age < decoder_status_max_age
SOFTWARE_DOWN: Final[SoftwareCode] = "s"   # decoder crashed or stats.json stale


# ---------------------------------------------------------------------------
# GPS lock (byte 4)
# Uppercase = fix acquired, lowercase = no fix.
# Triggers ALERT_FAULT when "g". Clients render literally — do not change.
# ---------------------------------------------------------------------------

GPS_LOCKED: Final[GpsCode] = "G"   # valid GPGGA fix quality ≥ 1
GPS_NO_FIX: Final[GpsCode] = "g"   # no fix (starting up, obstructed sky, or module fault)


# ---------------------------------------------------------------------------
# Battery (byte 6)
# "0"–"9" = percentage decile, "F" = 100%, "?" = voltage sensor not fitted.
# Clients render literally — do not change the characters.
# To adjust which levels trigger ALERT_FAULT, edit ALERT_TRIGGER_BATTERY below.
# ---------------------------------------------------------------------------

BATTERY_FULL:    Final[BatteryCode] = "F"   # 100 %
BATTERY_UNKNOWN: Final[BatteryCode] = "?"   # voltage sensor not present (current hardware)


# ---------------------------------------------------------------------------
# CPU temperature (byte 8) — Pi 3B+ BCM2837 hardware-defined bands.
#
# Each _CpuBand pairs ONE threshold with ONE code as a single, inseparable
# object. The threshold is the INCLUSIVE lower bound: the band applies while
# temp >= threshold_celsius and temp < the next hotter band's threshold.
#
# CPU_BANDS is ordered hottest-first. cpu_code_for_temp() walks these in
# order and returns the code of the first entry whose threshold is met.
# The last entry (_CPU_BAND_LOW) uses _ABSOLUTE_ZERO_C as a physical floor
# so the loop always terminates — no Pi will ever be colder than −273 °C.
#
# ── HOW TO ADJUST THRESHOLDS ──────────────────────────────────────────────
# Change `threshold_celsius` on the relevant band object below. The code
# travels with its band — you cannot accidentally apply the wrong code to
# the wrong threshold because they are always one frozen object. After
# changing a threshold, verify that the band order stays strictly decreasing
# (each threshold must be less than the previous band's threshold).
#
# ── ACCEPTED VALUES ───────────────────────────────────────────────────────
# threshold_celsius : any int, subject to the ordering constraint above.
# code              : exactly one of "L" "N" "H" "C" (CpuCode).
#                     Do not reuse a code across bands.
#
# ── PI 3B+ HARDWARE REFERENCE ─────────────────────────────────────────────
# 75 °C — ARM approaches throttle point; check airflow / enclosure temperature
# 80 °C — ARM throttle active; risk of thermal shutdown under sustained load
# ~85 °C — firmware-triggered emergency shutdown (stock Raspberry Pi OS)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _CpuBand:
    """CPU temperature band: threshold and BLE code kept as one inseparable unit.

    Frozen so neither field can be mutated after construction. Instantiate
    only via the named constants below — never inline.
    """
    threshold_celsius: int     # inclusive lower bound in degrees Celsius
    code:              CpuCode


# Physical floor: no Pi will ever be colder than absolute zero (−273 °C).
# Used as the threshold for _CPU_BAND_LOW so the cpu_code_for_temp() loop
# always finds a match without needing a separate fallback branch.
_ABSOLUTE_ZERO_C: Final[int] = -273

# Hardware-specific temperature thresholds (Pi 3B+ BCM2837).
# Named here so the values are not bare literals inside the _CpuBand constructors.
# See the HOW TO ADJUST THRESHOLDS section above before changing any of these.
_CPU_TEMP_CRITICAL_C:   Final[int] = 80   # ARM throttle active; thermal shutdown risk
_CPU_TEMP_HEATING_C:    Final[int] = 75   # ARM approaching throttle; check airflow
_CPU_TEMP_NORMAL_MIN_C: Final[int] = 0    # below 0 °C: SD card and RAM at risk

# Named band objects — always reference these, never use the characters directly.
# Changing a code or threshold here propagates automatically to CPU_BANDS,
# the convenience aliases (CPU_NORMAL etc.), and ALERT_TRIGGER_CPU below.
_CPU_BAND_CRITICAL = _CpuBand(threshold_celsius=_CPU_TEMP_CRITICAL_C,   code="C")
_CPU_BAND_HEATING  = _CpuBand(threshold_celsius=_CPU_TEMP_HEATING_C,    code="H")
_CPU_BAND_NORMAL   = _CpuBand(threshold_celsius=_CPU_TEMP_NORMAL_MIN_C, code="N")
_CPU_BAND_LOW      = _CpuBand(threshold_celsius=_ABSOLUTE_ZERO_C,       code="L")

#: All CPU bands, hottest-first. Pass to cpu_code_for_temp(); do not iterate directly.
CPU_BANDS: Final[tuple[_CpuBand, ...]] = (
    _CPU_BAND_CRITICAL,   # ≥ 80 °C — critical; throttling active, shutdown risk
    _CPU_BAND_HEATING,    # ≥ 75 °C — high; approaching throttle
    _CPU_BAND_NORMAL,     # ≥  0 °C — normal
    _CPU_BAND_LOW,        # < 0 °C  — SD card and RAM at risk
)


# Verify CPU_BANDS are strictly decreasing at import time so a future reorder
# is caught immediately rather than silently producing wrong temperature codes.
_prev_threshold = CPU_BANDS[0].threshold_celsius
for _band in CPU_BANDS[1:]:
    if _band.threshold_celsius >= _prev_threshold:
        raise ValueError(
            f"CPU_BANDS out of order: {_band} must be strictly below {_prev_threshold}°C"
        )
    _prev_threshold = _band.threshold_celsius
del _prev_threshold, _band


def cpu_code_for_temp(temp_celsius: int) -> CpuCode:
    """Return the BLE CpuCode for `temp_celsius`, consulting CPU_BANDS hottest-first.

    This is the only correct way to map a temperature to a code — it keeps
    the threshold-to-code mapping in one place and prevents callers from
    duplicating the boundary logic with potentially inconsistent literals.
    """
    for band in CPU_BANDS:
        if temp_celsius >= band.threshold_celsius:
            return band.code
    # Fallback for temp_celsius < _ABSOLUTE_ZERO_C (physically impossible on
    # any Pi, but Python int is unbounded so the loop can theoretically exhaust).
    return _CPU_BAND_LOW.code


# Convenience aliases so callers can write `constants.CPU_NORMAL` without
# reaching into a private band object. Always in sync with CPU_BANDS because
# they are derived directly from the same named band objects.
CPU_CRITICAL: Final[CpuCode] = _CPU_BAND_CRITICAL.code   # "C"
CPU_HEATING:  Final[CpuCode] = _CPU_BAND_HEATING.code    # "H"
CPU_NORMAL:   Final[CpuCode] = _CPU_BAND_NORMAL.code     # "N"
CPU_LOW:      Final[CpuCode] = _CPU_BAND_LOW.code        # "L"


# ---------------------------------------------------------------------------
# Alert trigger sets — which field values fire ALERT_FAULT (byte 1).
#
# ALERT_TRIGGER_BATTERY
#   Battery codes considered critically low. Currently "0" (0–9%) and
#   "1" (10–19%). To extend the alert range to 20–29%, add "2".
#   Accepted values: any subset of BatteryCode (the Literal alias above).
#
# ALERT_TRIGGER_CPU
#   Derived from the named band objects — always in sync with CPU_BANDS.
#   Currently contains the codes for _CPU_BAND_HEATING and _CPU_BAND_CRITICAL.
#   To add or remove an alert band, change which band objects appear here,
#   not the raw characters — that way a code change in the band propagates
#   automatically to this set.
# ---------------------------------------------------------------------------

# Battery codes by severity, used for change-based health logging in reader.py.
# "0" (0–9%) is definitively below the 15% critical threshold.
# "1" (10–19%) is below the 30% low threshold and straddles the 15% critical boundary —
# the decile resolution cannot distinguish 10–14% (critical) from 15–19% (low),
# so it is logged as LOW (conservative: avoids a false CRITICAL alarm).
# "2" (20–29%) is below the 30% low threshold.
BATTERY_CRITICAL_CODES: Final[frozenset[BatteryCode]] = frozenset({"0"})
BATTERY_LOW_CODES:      Final[frozenset[BatteryCode]] = frozenset({"1", "2"})

# Alert trigger: any battery code in this set fires ALERT_FAULT (byte 1 = "!").
# Covers all codes below the 30% low threshold.
ALERT_TRIGGER_BATTERY: Final[frozenset[BatteryCode]] = BATTERY_CRITICAL_CODES | BATTERY_LOW_CODES

ALERT_TRIGGER_CPU: Final[frozenset[CpuCode]] = frozenset({
    _CPU_BAND_CRITICAL.code,
    _CPU_BAND_HEATING.code,
})


# ---------------------------------------------------------------------------
# Under-voltage (bytes 14-15) — Pi firmware throttle register bit 0 + bit 16.
# "NV" = normal. "LV" = low/fault (active or occurred this boot).
# "NA" = firmware sysfs unavailable — not a fault; do not alert.
# Triggers ALERT_FAULT when "LV" — under-voltage throttles the CPU silently
# and risks SD card corruption on an unclean shutdown.
# ---------------------------------------------------------------------------

UVOLT_OK:      Final[UvoltCode] = "NV"   # no under-voltage detected
UVOLT_FAULT:   Final[UvoltCode] = "LV"  # active or occurred this boot
UVOLT_UNKNOWN: Final[UvoltCode] = "NA"  # firmware sysfs unavailable (non-Pi or old firmware)

ALERT_TRIGGER_UVOLT: Final[frozenset[UvoltCode]] = frozenset({UVOLT_FAULT})


# ---------------------------------------------------------------------------
# Decoder restart count (bytes 17-18) — bridge service restart count since boot.
# Read from systemd NRestarts via sensors.read_service_info().
# "00"–"99" = exact count (0–99 restarts), "++" = 100+ (overflow), "??" = unreadable.
# Not an alert trigger — interpret alongside uptime (bytes 10-12).
# ---------------------------------------------------------------------------

#: A restart count is always 2 characters: "00"–"99", "++", or "??".
DecoderRestartCode: TypeAlias = str

DECODER_RESTART_CAP:      Final[int] = 99   # highest count shown as digits; above this shows "++"
DECODER_RESTART_OVERFLOW: Final[str] = "++" # displayed when restarts > DECODER_RESTART_CAP (2 chars)
DECODER_RESTART_UNKNOWN:  Final[str] = "??" # displayed when systemctl read fails (2 chars)


# ---------------------------------------------------------------------------
# BLE packet layout — fixed byte counts.
# STATUS_LENGTH is the bridge file size; imported from common.constants (single
# source shared with bridge/app/bridge.py). PACKET_LENGTH and HEALTH_LENGTH are
# runtime-only and defined here.
# ---------------------------------------------------------------------------

# Pi 3B+ BCM43438: BLE 4.1, no Data Length Extension.
# ATT MTU = 23 bytes → 20 bytes net after L2CAP (4) + ATT (3) headers.
# This is the hard ceiling for both write requests and read responses.
BLE_WRITE_MAX: Final[int] = 20   # max bytes in any single ATT Write Request

PACKET_LENGTH: Final[int] = 20   # total bytes in every data-pull response
HEALTH_LENGTH: Final[int] = 20   # all 20 bytes are Welkin health data (bytes 14-20 redesigned)
if HEALTH_LENGTH != PACKET_LENGTH:
    raise ValueError(
        f"HEALTH_LENGTH ({HEALTH_LENGTH}) must equal PACKET_LENGTH ({PACKET_LENGTH})"
    )

# STATUS_LENGTH is kept for the bridge (common.constants is its source of truth).
# reader.py no longer reads STATUS_FILE — bytes 14-20 are assembled from health data.
STATUS_LENGTH: Final[int] = _STATUS_LENGTH_CHECK

# Fixed-position separator byte used between all health fields in the BLE packet
# (bytes 5, 7, 9, 13 per Rule 17).  Named to prevent bare " " literals in reader.py.
PACKET_FIELD_SEP: Final[str] = " "


# ---------------------------------------------------------------------------
# Device identity — BLE advertisement suffix derivation.
# Rule 11: 10-round SHA-256 → base32 → last 5 chars.
# Never operator-configurable — changing these changes the device name.
# ---------------------------------------------------------------------------

HASH_ROUNDS:   Final[int] = 10
SUFFIX_LENGTH: Final[int] =  5


# ---------------------------------------------------------------------------
# GATT service UUID — protocol-level identifier.
# Generated once via uuid.uuid4(); changing it breaks existing clients.
# ---------------------------------------------------------------------------

SERVICE_UUID: Final[str] = "e5ce1355-94da-4738-8117-cdfb110a7814"


# ---------------------------------------------------------------------------
# GATT characteristic definitions — UUID and human-readable label kept as one
# inseparable object (same pattern as _CpuBand).
#
# UUID: generated once via uuid.uuid4(); changing any UUID breaks existing
#   clients. Never reuse a UUID across characteristics.
# label: shown by nRF Connect and any standards-compliant BLE scanner app via
#   the User Description descriptor (0x2901). Changing it is safe — it carries
#   no protocol meaning, only display meaning.
#
# Always reference a characteristic as AUTH_CHAR.uuid / AUTH_CHAR.label —
# never use a bare UUID string or a bare label string in GATT wiring code.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _GattChar:
    """GATT characteristic: UUID and display label kept as one inseparable unit."""
    uuid:  str
    label: str


DATA_CHAR: Final[_GattChar] = _GattChar(
    uuid  = "e70ac142-2c7d-425b-9620-09860829faa7",
    label = CHAR_STATION_STATUS,
)
WIFI_CHAR: Final[_GattChar] = _GattChar(
    uuid  = "5635520c-690d-4d88-b787-190567ea9ead",
    label = CHAR_WIFI_CONTROL,
)

# Value the client must write to the WiFi control characteristic to bring up
# the WiFi AP. Any other value is silently ignored.
WIFI_ENABLE_VALUE: Final[str] = "connect"


# ---------------------------------------------------------------------------
# GATT User Description descriptor — standard Bluetooth descriptor 0x2901.
# Read-only; attached to every characteristic. Scanner apps display its value
# as the characteristic label (AUTH_CHAR.label etc.) instead of the raw UUID.
# ---------------------------------------------------------------------------

USER_DESC_UUID: Final[str] = "00002901-0000-1000-8000-00805f9b34fb"


# WiFi characteristic read responses live in common.locale.locale_en —
# import from there, not here. Protocol-level GATT wiring (UUIDs, packet bytes)
# lives here; user-visible display strings live in locale_en.


# ---------------------------------------------------------------------------
# Error packet — returned by the data-pull characteristic when the reader
# fails (RuntimeError from reader.py or unauthenticated read path).
#
# Byte 1 is ALERT_FAULT ("!") — signals a fault is present even when no
# field data is available. Bytes 2-20 are "X" × 19: X is not a valid value
# in any field's Literal type, so any client can instantly distinguish this
# from a live status packet.
#
# Never return 0 bytes — the BLE protocol contract is exactly 20 bytes always.
# ---------------------------------------------------------------------------

# STATUS_FILE fallback — returned by status.py when the file is missing,
# unreadable, or malformed. Same X sentinel as PACKET_ERROR: not a valid
# protocol value, unambiguously meaning "no writer has run yet".
STATUS_FALLBACK: Final[bytes] = b"X" * STATUS_LENGTH
if len(STATUS_FALLBACK) != STATUS_LENGTH:
    raise ValueError(
        f"STATUS_FALLBACK must be exactly {STATUS_LENGTH} bytes to match STATUS_LENGTH"
    )

PACKET_ERROR: Final[bytes] = (
    ALERT_FAULT.encode(TEXT_ENCODING) + b"X" * (PACKET_LENGTH - len(ALERT_FAULT))
)
if len(PACKET_ERROR) != PACKET_LENGTH:
    raise ValueError(
        f"PACKET_ERROR must be exactly {PACKET_LENGTH} bytes to match PACKET_LENGTH"
    )
# IMPORTANT: The 'X' bytes in PACKET_ERROR must NOT appear in any field's Literal
# type (RadioCode, SoftwareCode, etc.).  If 'X' were a valid field value it would
# be impossible to distinguish a real packet from an error packet.  Keep all Literal
# types free of 'X'.


# ---------------------------------------------------------------------------
# wifi_ap.py CLI subcommand names — shared between wifi_ap.py (dispatch) and
# ble-gatt-service.py (subprocess invocation). Defining them once here makes
# the interface contract explicit: a rename on one side fails loudly at import
# rather than silently mismatch at runtime.
# ---------------------------------------------------------------------------

WIFI_AP_CMD_UP:        Final[str] = "up"
WIFI_AP_CMD_LOGOUT:    Final[str] = "logout"
WIFI_AP_CMD_SET_POWER: Final[str] = "set-power"

# TX power range in dBm. Values outside this range are clamped by wifi_ap.py.
# Defined here (not in config.py) so wifi_ap.py and config.py share one source.
#   1 dBm (  1 mW) — minimum; reaches a few metres
#  10 dBm ( 10 mW) — low; typical indoor room ~15 m
#  15 dBm ( 32 mW) — medium; comfortable indoor coverage ~25 m
#  20 dBm (100 mW) — standard; full room or short outdoor ~50 m
#  30 dBm (  1 W)  — maximum allowed; hardware and regulatory cap applies
WIFI_TX_POWER_MIN_DBM: Final[int] =  1
WIFI_TX_POWER_MAX_DBM: Final[int] = 30


# ---------------------------------------------------------------------------
# PAM service names — must match /etc/pam.d/<name> deployed by provision.yml.
# Derived from app_name so a product rename propagates automatically.
# ---------------------------------------------------------------------------

def _read_app_name() -> str:
    p = Path(__file__).resolve().parents[2] / "common" / "common-config.json"
    try:
        return _json.loads(p.read_text(encoding=TEXT_ENCODING))["app"]["name"].lower()
    except Exception:
        return "welkin"

_APP_NAME_LOWER: Final[str] = _read_app_name()

BLE_PAM_SERVICE: Final[str] = f"{_APP_NAME_LOWER}-ble"
WEB_PAM_SERVICE: Final[str] = f"{_APP_NAME_LOWER}-web"


# ---------------------------------------------------------------------------
# Web portal — session and auth constants.
# ---------------------------------------------------------------------------

# Session cookie keys — short names reduce signed cookie size.
WEB_SESSION_KEY_TAG:         Final[str] = "t"   # short correlation tag (8 hex chars)
WEB_SESSION_KEY_ROLE:        Final[str] = "r"   # "admin" or "viewer"
WEB_SESSION_KEY_LAST_ACTIVE: Final[str] = "la"  # Unix timestamp of last request

# Auth result values used in security log entries.
WEB_AUTH_SUCCESS: Final[str] = "success"
WEB_AUTH_FAILURE: Final[str] = "failure"
WEB_AUTH_LOGOUT:  Final[str] = "logout"
WEB_AUTH_DENIED:  Final[str] = "denied"

_SECONDS_PER_MINUTE: Final[int] = 60
