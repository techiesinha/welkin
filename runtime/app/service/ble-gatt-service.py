#!/usr/bin/env python3
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
"""
ble-gatt-service.py — BLE GATT server for the Welkin station.

Exposes three characteristics under one custom service:
  auth                (write) — "username:password"; gates everything else.
  data-pull           (read)  — latest station data; any authenticated role.
  enable-bt-network   (write) — brings up classic BT PAN; admin only.

Auth decisions are fully delegated (Rule 2):
  credentials → PAM (/etc/pam.d/<BLE_SERVICE>)
  role        → Linux group membership (admin / viewer)
  BLE encryption/auth → BlueZ LE Secure Connections (GATT flags, not this code)

Session state is held only in memory per BLE connection and wiped on
disconnect — nothing persists between sessions (Rule 5/8).

BLUEZ/GATT WIRING SECTION below is unverified without real BlueZ hardware.
"""

from __future__ import annotations

import base64
import fcntl    # type: ignore[import]  # Unix-only stdlib
import hashlib
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

# Allow `from app.*` imports when invoked by systemd, where runtime/ may not
# be in sys.path (same pattern as bt_pan.py called via sudo).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.constants import (                                   # noqa: E402
    TEXT_ENCODING, MAC_RE,
    HASH_ROUNDS, SUFFIX_LENGTH,
    SERVICE_UUID, AUTH_CHAR, DATA_PULL_CHAR, BT_NETWORK_CHAR,
    USER_DESC_UUID, AUTH_OK, AUTH_OK_ADMIN, AUTH_FAIL,
)
from app.readers.config import Config, load as load_config  # noqa: E402
from app.logic import reader                                # noqa: E402
from app.security.auth import authenticate, get_role, GROUP_ADMIN  # noqa: E402

# --------------------------------------------------------------------
# Config and derived constants
# --------------------------------------------------------------------

_cfg = load_config()

APP_NAME    = _cfg.app_name
BLE_SERVICE = _cfg.ble_service
LOCK_FILE   = _cfg.run_dir / "ble-gatt-service.lock"

# Security logger: file only, never propagates to journal.
# Receives all auth outcomes, role decisions, and PAN lifecycle events.
_security_logger = logging.getLogger(f"{APP_NAME.lower()}.security")
_security_logger.propagate = False
_security_logger.setLevel(logging.INFO)

MAX_BLE_CONNECTIONS = _cfg.max_ble_connections

# Subprocess timeout that covers the full bt_pan.py up/down sequence.
# Counts reflect how many slots of each timeout appear on each code path.
_BT_UP_CMD_SLOTS     = 6   # bt_cmd_timeout calls on the cmd_up path: power on, discoverable-timeout, pairable on, discoverable on, discoverable off, pairable off
_BT_UP_MARGIN        = 30  # extra buffer for systemd-run and kernel overhead
_BT_DOWN_CMD_SLOTS   = 5   # bt_cmd_timeout calls on the cmd_down path
_BT_DOWN_NMCLI_SLOTS = 2   # nmcli_down_timeout calls on the cmd_down path
_BT_DOWN_MARGIN      = 20

_SUBPROCESS_BT_UP_TIMEOUT = (
    _cfg.bt_pair_timeout + _cfg.bt_trust_timeout + _cfg.bt_connect_timeout +
    _cfg.nmcli_up_timeout + _cfg.bt_cmd_timeout * _BT_UP_CMD_SLOTS + _BT_UP_MARGIN
)
_SUBPROCESS_BT_DOWN_TIMEOUT = (
    _cfg.bt_cmd_timeout * _BT_DOWN_CMD_SLOTS +
    _cfg.nmcli_down_timeout * _BT_DOWN_NMCLI_SLOTS +
    _BT_DOWN_MARGIN
)

ENABLE_BT_SCRIPT = Path(__file__).resolve().parent.parent / "os" / "bt_pan.py"

# bluezero internal service, characteristic, and descriptor IDs — bookkeeping
# values used by the library to track objects; not GATT protocol handle numbers.
_BLE_SVC_ID       = 1  # only one service
_CHR_AUTH_ID      = 1  # auth characteristic
_CHR_DATA_PULL_ID = 2  # data-pull characteristic
_CHR_BT_NET_ID    = 3  # enable-bt-network characteristic
_DSC_USER_DESC_ID = 1  # each characteristic has one User Description descriptor

# HASH_ROUNDS, SUFFIX_LENGTH, and all GATT constants are imported from constants.py.

# Set in main() after Peripheral is created; used by callbacks to push notifications.
# None until the BLE service has started.
_ble_peripheral: "Optional[Any]" = None

logger = logging.getLogger(f"{APP_NAME.lower()}.ble")


# --------------------------------------------------------------------
# Startup check
# --------------------------------------------------------------------

def acquire_single_instance_lock() -> None:
    """Prevent a second instance from racing the running one for the BlueZ adapter."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock_fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR)
    except OSError as exc:
        logger.critical("%s: cannot open lock file %s: %s", BLE_SERVICE, LOCK_FILE, exc)
        sys.exit(1)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        logger.critical(
            "%s: already running (lock: %s) — use 'systemctl restart %s', not this script",
            BLE_SERVICE, LOCK_FILE, BLE_SERVICE,
        )
        sys.exit(1)
    os.ftruncate(lock_fd, 0)
    os.write(lock_fd, str(os.getpid()).encode(TEXT_ENCODING))
    # fd intentionally leaked — closing it would release the flock.


# --------------------------------------------------------------------
# Core logic — no BlueZ dependency; unit-testable
# --------------------------------------------------------------------

@dataclass
class Session:
    role: Optional[str] = None
    username: Optional[str] = None
    bt_network_up: bool = False


class SessionStore:
    """Per-BLE-connection auth state; held in memory only, wiped on disconnect (Rule 5/8)."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def get(self, device_addr: str) -> Session:
        return self._sessions.setdefault(device_addr, Session())

    def clear(self, device_addr: str) -> None:
        self._sessions.pop(device_addr, None)

    def peek(self, device_addr: str) -> Optional[Session]:
        """Read-only — does not allocate a slot for unknown devices."""
        return self._sessions.get(device_addr)

    def at_capacity(self, device_addr: str) -> bool:
        return device_addr not in self._sessions and len(self._sessions) >= MAX_BLE_CONNECTIONS

    def active_role_elsewhere(self, device_addr: str, candidate_role: str) -> bool:
        """True if any other device already holds a *different* active role.

        Enforces Rule 7's hard constraint: admin and viewer sessions may never
        coexist across any devices. Same-role concurrency (viewer + viewer) is
        unaffected — only a different role blocks the new one.
        """
        for addr, session in self._sessions.items():
            if addr != device_addr and session.role is not None and session.role != candidate_role:
                return True
        return False


sessions = SessionStore()

_DBUS_DEVICE_PATH_RE = re.compile(r"dev_([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})$")


def normalize_device_identifier(device: str) -> str:
    """BlueZ passes D-Bus object paths (/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF),
    not bare MACs. bt_pan.py expects AA:BB:CC:DD:EE:FF — extract it."""
    if MAC_RE.match(device):
        return device
    m = _DBUS_DEVICE_PATH_RE.search(device)
    if m:
        return m.group(1).replace("_", ":")
    return device


def handle_auth_write(device_addr: str, raw_value: bytes) -> bool:
    if sessions.at_capacity(device_addr):
        _security_logger.warning(
            "auth rejected: device=%s — at the %d-connection BLE capacity limit",
            device_addr, MAX_BLE_CONNECTIONS,
        )
        return False

    try:
        text = raw_value.decode(TEXT_ENCODING)
        username, sep, password = text.partition(":")
    except UnicodeDecodeError:
        _security_logger.warning("auth write from %s: payload not valid UTF-8", device_addr)
        return False

    if not sep or not username or not password:
        _security_logger.warning("auth write from %s: malformed payload (expected username:password)", device_addr)
        return False

    session = sessions.get(device_addr)

    if not authenticate(username, password, BLE_SERVICE):
        _security_logger.warning("auth FAILED for user='%s' device=%s", username, device_addr)
        # Only revoke role/username — do NOT clear bt_network_up. A failed re-auth
        # on an already-up connection must still trigger teardown on disconnect.
        session.role = None
        session.username = None
        return False

    role = get_role(username)
    if role is None:
        _security_logger.error(
            "user='%s' passed PAM but has no role group membership — treating as denied",
            username,
        )
        session.role = None
        session.username = None
        return False

    # Rule 7: admin and viewer may never be authenticated at the same time on
    # any devices. Reject identically to a bad password — no distinction visible
    # to the blocked device.
    if sessions.active_role_elsewhere(device_addr, role):
        _security_logger.warning(
            "auth rejected: user='%s' role=%s device=%s — a different role is already active on another device",
            username, role, device_addr,
        )
        session.role = None
        session.username = None
        return False

    session.role = role
    session.username = username
    _security_logger.info("auth OK: user='%s' role=%s device=%s", username, role, device_addr)
    return True


def handle_data_pull_read(device_addr: str) -> Optional[bytes]:
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        _security_logger.warning("data-pull rejected: device=%s not authenticated", device_addr)
        return None
    logger.info("data-pull served: user='%s' role=%s device=%s", session.username, session.role, device_addr)
    return reader.read(_cfg)


def handle_enable_bt_network_write(device_addr: str) -> bool:
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        _security_logger.warning("enable-bt-network rejected: device=%s not authenticated", device_addr)
        return False
    if session.role != GROUP_ADMIN:
        _security_logger.warning(
            "enable-bt-network rejected: user='%s' role=%s is not admin",
            session.username, session.role,
        )
        return False
    if session.bt_network_up:
        logger.info("enable-bt-network: already up for device=%s — ignoring duplicate write", device_addr)
        return True

    try:
        subprocess.run(
            ["sudo", str(ENABLE_BT_SCRIPT), "up", device_addr],
            check=True, capture_output=True, text=True, encoding=TEXT_ENCODING,
            timeout=_SUBPROCESS_BT_UP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.error("enable-bt-network up timed out for device=%s", device_addr)
        return False
    except subprocess.CalledProcessError as exc:
        logger.error("enable-bt-network up failed for device=%s: %s", device_addr, exc.stderr)
        return False
    except FileNotFoundError as exc:
        logger.error("enable-bt-network up: cannot exec sudo for device=%s: %s", device_addr, exc)
        return False

    session.bt_network_up = True
    _security_logger.info("enable-bt-network UP: admin='%s' device=%s", session.username, device_addr)
    return True


def handle_disconnect(device_addr: str) -> None:
    """On BLE disconnect, tear down this device's BT session if one is active, then wipe in-memory state."""
    device_addr = normalize_device_identifier(device_addr)
    session = sessions.peek(device_addr)
    if session is not None and session.bt_network_up:
        try:
            subprocess.run(
                ["sudo", str(ENABLE_BT_SCRIPT), "logout"],
                check=True, capture_output=True, text=True, encoding=TEXT_ENCODING,
                timeout=_SUBPROCESS_BT_DOWN_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            logger.error("enable-bt-network logout timed out for device=%s — NM dispatcher will clean up", device_addr)
            _security_logger.error("BLE disconnect: device=%s (bt_network_up — teardown FAILED: timeout)", device_addr)
        except subprocess.CalledProcessError as exc:
            logger.error("enable-bt-network logout failed for device=%s: %s", device_addr, exc.stderr)
            _security_logger.error("BLE disconnect: device=%s (bt_network_up — teardown FAILED: subprocess error)", device_addr)
        except FileNotFoundError as exc:
            logger.error("enable-bt-network logout: cannot exec sudo for device=%s: %s", device_addr, exc)
            _security_logger.error("BLE disconnect: device=%s (bt_network_up — teardown FAILED: sudo not found)", device_addr)
        else:
            _security_logger.info("BLE disconnect: device=%s (bt_network_up — torn down)", device_addr)
    else:
        logger.info("BLE disconnect: device=%s (session cleared)", device_addr)
    sessions.clear(device_addr)


# --------------------------------------------------------------------
# BLUEZ / GATT SERVER WIRING
# Unverified without a real BlueZ daemon + BT hardware. Written against
# bluezero's documented API — test end-to-end on real hardware before relying on it.
# --------------------------------------------------------------------

def get_device_suffix() -> str:
    """Derive a 5-char BLE advertisement suffix from the hardware serial number.
    Deterministic: always recomputed from hardware, never stored."""
    serial_path = Path("/sys/firmware/devicetree/base/serial-number")
    try:
        digest_bytes = serial_path.read_bytes().rstrip(b'\x00')
    except OSError as exc:
        logger.critical("cannot read device serial: %s", exc)
        sys.exit(1)
    if not digest_bytes:
        logger.critical("device serial number is empty")
        sys.exit(1)

    for _ in range(HASH_ROUNDS):
        digest_bytes = hashlib.sha256(digest_bytes).digest()

    return base64.b32encode(digest_bytes).decode().rstrip('=')[-SUFFIX_LENGTH:]


def get_local_name() -> str:
    return f"{APP_NAME}_{get_device_suffix()}"


def _setup_logging(cfg: Config) -> None:
    """Wire up three log destinations:
      - stdout → systemd journal (all INFO+ from operational logger)
      - crash_log → file, ERROR/CRITICAL only (subprocess failures, unrecoverable startup errors)
      - security_log → file, INFO+, no propagation (all auth and session events)
    """
    cfg.security_log.parent.mkdir(parents=True, exist_ok=True)
    cfg.crash_log.parent.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt=cfg.log_timestamp_fmt,
    )
    fmt.converter = time.gmtime  # type: ignore[assignment]

    # Root logger: stdout (journal) + ERROR-only file (crash log).
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(fmt)
    root.addHandler(stdout_handler)

    crash_handler = logging.FileHandler(cfg.crash_log, encoding=TEXT_ENCODING)
    crash_handler.setLevel(logging.ERROR)
    crash_handler.setFormatter(fmt)
    root.addHandler(crash_handler)

    # Security logger: file only, never reaches journal.
    sec_handler = logging.FileHandler(cfg.security_log, encoding=TEXT_ENCODING)
    sec_handler.setFormatter(fmt)
    _security_logger.addHandler(sec_handler)


# --------------------------------------------------------------------
# GATT callback wrappers
# Named functions instead of lambdas so uncaught exceptions never escape
# to the bluezero event loop, and so "unknown" device identifiers are
# rejected before they reach session state.
# --------------------------------------------------------------------

def _gatt_auth_write(value: list, options: dict) -> None:
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not MAC_RE.match(device_addr):
        _security_logger.warning(
            "auth write: unidentifiable device (raw=%s) — ignoring", options.get("device", "")
        )
        return
    try:
        success = handle_auth_write(device_addr, bytes(value))
    except Exception:
        logger.error("auth write callback raised for device=%s", device_addr, exc_info=True)
        return

    # On success, immediately push the current status packet as a notification so
    # the client sees data without needing a separate read (requires the client to
    # have subscribed to notifications on the Status characteristic beforehand).
    if success and _ble_peripheral is not None:
        try:
            packet = reader.read(_cfg)
            _ble_peripheral.update_value(_BLE_SVC_ID, _CHR_DATA_PULL_ID, list(packet))
        except Exception:
            logger.warning(
                "auto-push after auth failed for device=%s — client can still read manually",
                device_addr, exc_info=True,
            )


def _gatt_auth_read(options: dict) -> list:
    """Return auth status as plain text: "OK <ip>" for admin, "OK" for viewer, "FAIL" otherwise.

    Admin gets the SSH IP appended so they know where to connect immediately,
    without looking it up. Viewer gets a plain OK — they have no SSH path.
    """
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not MAC_RE.match(device_addr):
        return list(AUTH_FAIL)
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        return list(AUTH_FAIL)
    if session.role == GROUP_ADMIN:
        ip = _cfg.pan_static_ip.split("/")[0]
        return list(AUTH_OK_ADMIN.format(ip=ip).encode(TEXT_ENCODING))
    return list(AUTH_OK)


def _gatt_data_pull_read(options: dict) -> list:
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not MAC_RE.match(device_addr):
        _security_logger.warning(
            "data-pull read: unidentifiable device (raw=%s) — returning empty", options.get("device", "")
        )
        return list(b"")
    try:
        return list(handle_data_pull_read(device_addr) or b"")
    except Exception:
        logger.error("data-pull read callback raised for device=%s", device_addr, exc_info=True)
        return list(b"")


def _gatt_enable_bt_network_write(value: list, options: dict) -> None:
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not MAC_RE.match(device_addr):
        _security_logger.warning(
            "enable-bt-network write: unidentifiable device (raw=%s) — ignoring", options.get("device", "")
        )
        return
    try:
        handle_enable_bt_network_write(device_addr)
    except Exception:
        logger.error("enable-bt-network write callback raised for device=%s", device_addr, exc_info=True)


def main() -> None:  # pragma: no cover — requires real BlueZ/hardware
    _setup_logging(_cfg)
    acquire_single_instance_lock()

    try:
        from bluezero import peripheral, adapter  # type: ignore
    except ImportError as exc:
        logger.critical("bluezero not installed — install it via Ansible (provision.yml): %s", exc)
        sys.exit(1)

    local_name = get_local_name()
    adapters = list(adapter.Adapter.available())
    if not adapters:
        logger.critical("%s: no Bluetooth adapter found (powered? BlueZ running?)", BLE_SERVICE)
        sys.exit(1)

    global _ble_peripheral
    _ble_peripheral = peripheral.Peripheral(adapters[0].address, local_name=local_name)
    _ble_peripheral.add_service(srv_id=_BLE_SVC_ID, uuid=SERVICE_UUID, primary=True)

    # Login: write username:password to authenticate; read back OK / OK <ip> / FAIL.
    # UNVERIFIED: add_descriptor API — verify against installed bluezero on real hardware.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_AUTH_ID, uuid=AUTH_CHAR.uuid,
        value=[], notifying=False,
        flags=["encrypt-authenticated-write", "encrypt-authenticated-read"],
        write_callback=_gatt_auth_write,
        read_callback=_gatt_auth_read,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_AUTH_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(AUTH_CHAR.label.encode(TEXT_ENCODING)),
        flags=["read"],
    )

    # Status: read on-demand or receive as a notification pushed after successful auth.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_DATA_PULL_ID, uuid=DATA_PULL_CHAR.uuid,
        value=[], notifying=False,
        flags=["encrypt-authenticated-read", "notify"],
        read_callback=_gatt_data_pull_read,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_DATA_PULL_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(DATA_PULL_CHAR.label.encode(TEXT_ENCODING)),
        flags=["read"],
    )

    # BT Network: write anything (admin only) to open SSH over classic BT PAN.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_BT_NET_ID, uuid=BT_NETWORK_CHAR.uuid,
        value=[], notifying=False,
        flags=["encrypt-authenticated-write"],
        write_callback=_gatt_enable_bt_network_write,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_BT_NET_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(BT_NETWORK_CHAR.label.encode(TEXT_ENCODING)),
        flags=["read"],
    )

    # TODO (verify on real hardware): wire handle_disconnect to BlueZ's
    # org.bluez.Device1 PropertiesChanged D-Bus signal for "Connected" → False.
    # bluezero does not expose a single built-in "on any device disconnect" hook
    # across all versions — test against the actual BlueZ version on the target system.

    try:
        _ble_peripheral.publish()
    finally:
        for addr in list(sessions._sessions):
            handle_disconnect(addr)


if __name__ == "__main__":  # pragma: no cover
    main()
