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
import grp      # type: ignore[import]  # Unix-only stdlib
import hashlib
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pam  # type: ignore[import]  # python-pam: installed on-device via Ansible

# Allow `from app.*` imports when invoked by systemd, where runtime/ may not
# be in sys.path (same pattern as bt_pan.py called via sudo).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.readers.config import load as load_config  # noqa: E402
from app.logic import reader                         # noqa: E402

# --------------------------------------------------------------------
# Config and derived constants
# --------------------------------------------------------------------

_cfg = load_config()

APP_NAME          = _cfg.app_name
BLE_SERVICE       = _cfg.ble_service
LOG_DIR           = _cfg.log_dir
LOG_TIMESTAMP_FMT = _cfg.log_timestamp_fmt
LOCK_FILE         = LOG_DIR / "ble-gatt-service.lock"

# Role group names are fixed project identifiers, not operator-configurable.
GROUP_ADMIN  = "admin"
GROUP_VIEWER = "viewer"

# BCM43438 (Pi 3B+) comfortably handles 3 simultaneous BLE connections.
MAX_BLE_CONNECTIONS = 3

# Subprocess timeout that covers the full bt_pan.py up/down sequence.
_SUBPROCESS_BT_UP_TIMEOUT = (
    _cfg.bt_pair_timeout + _cfg.bt_trust_timeout + _cfg.bt_connect_timeout +
    _cfg.nmcli_up_timeout + _cfg.bt_cmd_timeout * 4 + 30
)
_SUBPROCESS_BT_DOWN_TIMEOUT = _cfg.bt_cmd_timeout * 5 + _cfg.nmcli_down_timeout * 2 + 20

ENABLE_BT_SCRIPT = Path(__file__).resolve().parent.parent / "os" / "bt_pan.py"

# Suffix generation constants (see get_device_suffix below).
HASH_ROUNDS   = 10
SUFFIX_LENGTH = 5

# Private UUIDs generated once via uuid.uuid4() — fixed protocol identifiers,
# not operator-configurable. Changing them breaks any client app built against them.
SERVICE_UUID                = "e5ce1355-94da-4738-8117-cdfb110a7814"
AUTH_CHAR_UUID              = "e70ac142-2c7d-425b-9620-09860829faa7"
DATA_PULL_CHAR_UUID         = "452788f7-ab8d-42a1-a4be-1a6260f75e4d"
ENABLE_BT_NETWORK_CHAR_UUID = "5635520c-690d-4d88-b787-190567ea9ead"

# PAM service name must match /etc/pam.d/<BLE_SERVICE> (written by provision.yml).
# If they drift, PAM silently falls back to /etc/pam.d/other and pam_faillock
# is bypassed. The systemd unit's ExecStartPre catches this at startup.
PAM_SERVICE = BLE_SERVICE

logger = logging.getLogger(f"{APP_NAME.lower()}.ble")


# --------------------------------------------------------------------
# Startup check
# --------------------------------------------------------------------

def acquire_single_instance_lock() -> None:
    """Prevent a second instance from racing the running one for the BlueZ adapter."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(
            f"{BLE_SERVICE}: already running (lock: {LOCK_FILE}).\n"
            f"Use 'systemctl restart {BLE_SERVICE}', not this script.",
            file=sys.stderr,
        )
        sys.exit(1)
    os.ftruncate(lock_fd, 0)
    os.write(lock_fd, str(os.getpid()).encode())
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

_MAC_RE              = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_DBUS_DEVICE_PATH_RE = re.compile(r"dev_([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})$")


def authenticate(username: str, password: str) -> bool:
    """Delegates entirely to PAM — makes no auth decision itself (Rule 2)."""
    try:
        return bool(pam.pam().authenticate(username, password, service=PAM_SERVICE))
    except Exception:
        # Broad catch is intentional: python-pam wraps libpam (a C API) and can
        # raise for inputs we don't control (e.g. NUL bytes in username/password).
        # Any unexpected failure must be treated as auth failure, never as a grant.
        logger.warning("authenticate(): PAM raised for user='%s' — treating as auth failure", username)
        return False


def get_role(username: str) -> Optional[str]:
    """Role from Linux group membership only — never decided by this code (Rule 7)."""
    try:
        admin_members = grp.getgrnam(GROUP_ADMIN).gr_mem
    except KeyError:
        admin_members = []
    try:
        viewer_members = grp.getgrnam(GROUP_VIEWER).gr_mem
    except KeyError:
        viewer_members = []

    if username in admin_members:
        return GROUP_ADMIN
    if username in viewer_members:
        return GROUP_VIEWER
    return None


def normalize_device_identifier(device: str) -> str:
    """BlueZ passes D-Bus object paths (/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF),
    not bare MACs. bt_pan.py expects AA:BB:CC:DD:EE:FF — extract it."""
    if _MAC_RE.match(device):
        return device
    m = _DBUS_DEVICE_PATH_RE.search(device)
    if m:
        return m.group(1).replace("_", ":")
    return device


def handle_auth_write(device_addr: str, raw_value: bytes) -> bool:
    if sessions.at_capacity(device_addr):
        logger.warning(
            "auth rejected: device=%s — at the %d-connection BLE capacity limit",
            device_addr, MAX_BLE_CONNECTIONS,
        )
        return False

    try:
        text = raw_value.decode("utf-8")
        username, sep, password = text.partition(":")
    except UnicodeDecodeError:
        logger.warning("auth write from %s: payload not valid UTF-8", device_addr)
        return False

    if not sep or not username or not password:
        logger.warning("auth write from %s: malformed payload (expected username:password)", device_addr)
        return False

    session = sessions.get(device_addr)

    if not authenticate(username, password):
        logger.warning("auth FAILED for user='%s' device=%s", username, device_addr)
        # Only revoke role/username — do NOT clear bt_network_up. A failed re-auth
        # on an already-up connection must still trigger teardown on disconnect.
        session.role = None
        session.username = None
        return False

    role = get_role(username)
    if role is None:
        logger.error(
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
        logger.warning(
            "auth rejected: user='%s' role=%s device=%s — a different role is already active on another device",
            username, role, device_addr,
        )
        session.role = None
        session.username = None
        return False

    session.role = role
    session.username = username
    logger.info("auth OK: user='%s' role=%s device=%s", username, role, device_addr)
    return True


def handle_data_pull_read(device_addr: str) -> Optional[bytes]:
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        logger.warning("data-pull rejected: device=%s not authenticated", device_addr)
        return None
    logger.info("data-pull served: user='%s' role=%s device=%s", session.username, session.role, device_addr)
    return reader.read(_cfg)


def handle_enable_bt_network_write(device_addr: str) -> bool:
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        logger.warning("enable-bt-network rejected: device=%s not authenticated", device_addr)
        return False
    if session.role != GROUP_ADMIN:
        logger.warning(
            "enable-bt-network rejected: user='%s' role=%s is not admin",
            session.username, session.role,
        )
        return False
    if session.bt_network_up:
        logger.info("enable-bt-network: already up for device=%s — ignoring duplicate write", device_addr)
        return True

    try:
        subprocess.run(
            [sys.executable, str(ENABLE_BT_SCRIPT), "up", device_addr],
            check=True, capture_output=True, text=True, encoding='utf-8',
            timeout=_SUBPROCESS_BT_UP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.error("enable-bt-network up timed out for device=%s", device_addr)
        return False
    except subprocess.CalledProcessError as exc:
        logger.error("enable-bt-network up failed for device=%s: %s", device_addr, exc.stderr)
        return False

    session.bt_network_up = True
    logger.info("enable-bt-network UP: admin='%s' device=%s", session.username, device_addr)
    return True


def handle_disconnect(device_addr: str) -> None:
    """On BLE disconnect, tear down this device's BT session if one is active, then wipe in-memory state."""
    device_addr = normalize_device_identifier(device_addr)
    session = sessions.peek(device_addr)
    if session is not None and session.bt_network_up:
        try:
            subprocess.run(
                [sys.executable, str(ENABLE_BT_SCRIPT), "logout"],
                check=True, capture_output=True, text=True, encoding='utf-8',
                timeout=_SUBPROCESS_BT_DOWN_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            logger.error("enable-bt-network logout timed out for device=%s — NM dispatcher will clean up", device_addr)
        except subprocess.CalledProcessError as exc:
            logger.error("enable-bt-network logout failed for device=%s: %s", device_addr, exc.stderr)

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
        serial = serial_path.read_bytes().rstrip(b'\x00').decode('ascii', errors='replace')
    except OSError as exc:
        logger.error("cannot read device serial: %s", exc)
        sys.exit(1)
    if not serial:
        logger.error("device serial number is empty")
        sys.exit(1)

    digest = serial
    for _ in range(HASH_ROUNDS):
        digest = hashlib.sha256(digest.encode()).hexdigest()

    return base64.b32encode(digest.encode()).decode().rstrip('=')[-SUFFIX_LENGTH:]


def get_local_name() -> str:
    return f"{APP_NAME.upper()}_{get_device_suffix()}"


def main() -> None:  # pragma: no cover — requires real BlueZ/hardware
    acquire_single_instance_lock()

    # Log to stdout — systemd journal captures it via journalctl -u <BLE_SERVICE>.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", LOG_TIMESTAMP_FMT))
    handler.formatter.converter = time.gmtime
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    from bluezero import peripheral, adapter  # type: ignore

    local_name = get_local_name()
    adapters = list(adapter.Adapter.available())
    if not adapters:
        print(f"{BLE_SERVICE}: no Bluetooth adapter found (powered? BlueZ running?)", file=sys.stderr)
        sys.exit(1)

    ble_peripheral = peripheral.Peripheral(adapters[0].address, local_name=local_name)
    ble_peripheral.add_service(srv_id=1, uuid=SERVICE_UUID, primary=True)

    ble_peripheral.add_characteristic(
        srv_id=1, chr_id=1, uuid=AUTH_CHAR_UUID,
        value=[], notifying=False,
        flags=["encrypt-authenticated-write"],
        write_callback=lambda value, options: handle_auth_write(
            normalize_device_identifier(options.get("device", "unknown")), bytes(value)
        ),
    )

    ble_peripheral.add_characteristic(
        srv_id=1, chr_id=2, uuid=DATA_PULL_CHAR_UUID,
        value=[], notifying=False,
        flags=["encrypt-authenticated-read"],
        read_callback=lambda options: list(
            handle_data_pull_read(normalize_device_identifier(options.get("device", "unknown"))) or b""
        ),
    )

    ble_peripheral.add_characteristic(
        srv_id=1, chr_id=3, uuid=ENABLE_BT_NETWORK_CHAR_UUID,
        value=[], notifying=False,
        flags=["encrypt-authenticated-write"],
        write_callback=lambda value, options: handle_enable_bt_network_write(
            normalize_device_identifier(options.get("device", "unknown"))
        ),
    )

    # TODO (verify on real hardware): wire handle_disconnect to BlueZ's
    # org.bluez.Device1 PropertiesChanged D-Bus signal for "Connected" → False.
    # bluezero does not expose a single built-in "on any device disconnect" hook
    # across all versions — test against the actual BlueZ version on the target system.

    ble_peripheral.publish()


if __name__ == "__main__":  # pragma: no cover
    main()
