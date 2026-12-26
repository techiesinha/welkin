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

import fcntl  # type: ignore[import]  # Unix-only stdlib
import grp    # type: ignore[import]  # Unix-only stdlib
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

import pam  # type: ignore[import]  # python-pam: installed on-device via Ansible

# --------------------------------------------------------------------
# Paths and config
# --------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).resolve().parent
LOG_DIR    = SCRIPT_DIR.parent / "log"
LOG_FILE   = LOG_DIR / "ble-gatt-service.log"
LOCK_FILE  = LOG_DIR / "ble-gatt-service.lock"

ENABLE_BT_SCRIPT       = SCRIPT_DIR / "enable-bt-network.sh"
GENERATE_SUFFIX_SCRIPT = SCRIPT_DIR / "generate-ble-suffix.sh"

_CONF_FILE = SCRIPT_DIR.parent.parent / "app.conf"
_PROG      = Path(__file__).stem  # used in bootstrap error messages before config loads


def _load_conf(path: Path) -> dict[str, str]:
    conf: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                key, sep, val = line.partition('=')
                if sep:
                    conf[key.strip()] = val.strip()
    except OSError as exc:
        print(f"{_PROG}: cannot read {path}: {exc}", file=sys.stderr)
        sys.exit(1)
    return conf


def _str(conf: dict[str, str], key: str) -> str:
    if key not in conf:
        print(f"{_PROG}: {_CONF_FILE}: missing key '{key}'", file=sys.stderr)
        sys.exit(1)
    return conf[key]


def _int(conf: dict[str, str], key: str) -> int:
    val = _str(conf, key)
    try:
        return int(val)
    except ValueError:
        print(f"{_PROG}: {_CONF_FILE}: '{key}' = '{val}' is not an integer", file=sys.stderr)
        sys.exit(1)


_conf = _load_conf(_CONF_FILE)
APP_NAME                   = _str(_conf, "APP_NAME")
BLE_SERVICE                = _str(_conf, "BLE_SERVICE")
GROUP_ADMIN                = _str(_conf, "GROUP_ADMIN")
GROUP_VIEWER               = _str(_conf, "GROUP_VIEWER")
MAX_BLE_CONNECTIONS        = _int(_conf, "MAX_BLE_CONNECTIONS")
SUBPROCESS_BT_UP_TIMEOUT   = _int(_conf, "SUBPROCESS_BT_UP_TIMEOUT")
SUBPROCESS_BT_DOWN_TIMEOUT = _int(_conf, "SUBPROCESS_BT_DOWN_TIMEOUT")
SUBPROCESS_SUFFIX_TIMEOUT  = _int(_conf, "SUBPROCESS_SUFFIX_TIMEOUT")

# Private UUIDs generated once via uuid.uuid4() — fixed protocol identifiers,
# not operator-configurable. Changing them breaks any phone app built against them.
SERVICE_UUID                = "e5ce1355-94da-4738-8117-cdfb110a7814"
AUTH_CHAR_UUID              = "e70ac142-2c7d-425b-9620-09860829faa7"
DATA_PULL_CHAR_UUID         = "452788f7-ab8d-42a1-a4be-1a6260f75e4d"
ENABLE_BT_NETWORK_CHAR_UUID = "5635520c-690d-4d88-b787-190567ea9ead"

# PAM service name must match /etc/pam.d/<BLE_SERVICE> (written by site.yml).
# If they drift, PAM silently falls back to /etc/pam.d/other and pam_faillock
# is bypassed — verify_pam_service_configured() below turns that into a hard
# startup failure rather than a silent security regression.
PAM_SERVICE = BLE_SERVICE

logger = logging.getLogger(f"{APP_NAME.lower()}.ble")


# --------------------------------------------------------------------
# Startup checks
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


def verify_pam_service_configured() -> None:
    """Refuse to start if /etc/pam.d/<BLE_SERVICE> is missing (see PAM_SERVICE note above)."""
    pam_d_file = Path("/etc/pam.d") / PAM_SERVICE
    if not pam_d_file.is_file():
        print(
            f"{BLE_SERVICE}: {pam_d_file} missing — refusing to start.\n"
            "Run site.yml first; without it PAM falls back to /etc/pam.d/other\n"
            "and pam_faillock is silently skipped.",
            file=sys.stderr,
        )
        sys.exit(1)


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


# --------------------------------------------------------------------
# Core logic — no BlueZ dependency; unit-testable
# --------------------------------------------------------------------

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


@dataclass
class Session:
    role: Optional[str] = None
    username: Optional[str] = None
    bt_network_up: bool = False


class SessionStore:
    """Per-BLE-connection auth state; held in memory only, wiped on disconnect (Rule 5/8)."""

    def __init__(self) -> None:
        self._sessions: Dict[str, Session] = {}

    def get(self, device_addr: str) -> Session:
        return self._sessions.setdefault(device_addr, Session())

    def clear(self, device_addr: str) -> None:
        self._sessions.pop(device_addr, None)

    def peek(self, device_addr: str) -> Optional[Session]:
        """Read-only — does not allocate a slot for unknown devices."""
        return self._sessions.get(device_addr)

    def at_capacity(self, device_addr: str) -> bool:
        # A device already tracked (re-authing on its own open connection) never
        # counts against its own slot — only genuinely new devices are rejected.
        return device_addr not in self._sessions and len(self._sessions) >= MAX_BLE_CONNECTIONS


sessions = SessionStore()

_MAC_RE              = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_DBUS_DEVICE_PATH_RE = re.compile(r"dev_([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})$")


def normalize_device_identifier(device: str) -> str:
    """BlueZ passes D-Bus object paths (/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF),
    not bare MACs. enable-bt-network.sh expects AA:BB:CC:DD:EE:FF — extract it."""
    if _MAC_RE.match(device):
        return device
    m = _DBUS_DEVICE_PATH_RE.search(device)
    if m:
        return m.group(1).replace("_", ":")
    return device


def read_latest_data() -> bytes:
    """Placeholder — wire to the real ADS-B data source separately."""
    return b"(data source not yet wired up)"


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
    return read_latest_data()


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
            ["sudo", str(ENABLE_BT_SCRIPT), "up", device_addr],
            check=True, capture_output=True, text=True,
            timeout=SUBPROCESS_BT_UP_TIMEOUT,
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
    """Dead-man's switch (Rule 8): tear down BT PAN on BLE disconnect, then wipe session."""
    device_addr = normalize_device_identifier(device_addr)
    session = sessions.get(device_addr)
    if session.bt_network_up:
        try:
            subprocess.run(
                ["sudo", str(ENABLE_BT_SCRIPT), "down", device_addr],
                check=True, capture_output=True, text=True,
                timeout=SUBPROCESS_BT_DOWN_TIMEOUT,
            )
            logger.info("enable-bt-network torn down on disconnect: device=%s", device_addr)
        except subprocess.TimeoutExpired:
            logger.error(
                "enable-bt-network down timed out for device=%s — NM dispatcher will clean up",
                device_addr,
            )
        except subprocess.CalledProcessError as exc:
            logger.error("enable-bt-network down failed for device=%s: %s", device_addr, exc.stderr)

    logger.info("BLE disconnect: device=%s (session cleared)", device_addr)
    sessions.clear(device_addr)


# --------------------------------------------------------------------
# BLUEZ / GATT SERVER WIRING
# Unverified without a real BlueZ daemon + BT hardware. Written against
# bluezero's documented API — test end-to-end on the real Pi before relying on it.
# --------------------------------------------------------------------

def get_local_name() -> str:
    result = subprocess.run(
        [str(GENERATE_SUFFIX_SCRIPT)],
        capture_output=True, text=True, check=True,
        timeout=SUBPROCESS_SUFFIX_TIMEOUT,
    )
    return f"{APP_NAME.upper()}_{result.stdout.strip()}"


def main() -> None:  # pragma: no cover — requires real BlueZ/hardware
    acquire_single_instance_lock()
    verify_pam_service_configured()
    setup_logging()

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
    # across all versions — this needs to be tested against the actual BlueZ
    # version on Raspberry Pi OS.

    ble_peripheral.publish()


if __name__ == "__main__":  # pragma: no cover
    main()
