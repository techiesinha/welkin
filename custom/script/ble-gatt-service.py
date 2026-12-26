#!/usr/bin/env python3
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
"""
ble-gatt-service.py

The BLE GATT server for the Welkin station (RULES.md Rules 2, 5, 6,
7, 8, 13, 14).

Exposes exactly three characteristics under one custom service:

  1. auth                (write)  — "<username>:<password>" payload.
                                     Gates everything else.
  2. data-pull            (read)   — latest station data. Any
                                     authenticated role (admin or
                                     viewer).
  3. enable-bt-network    (write)  — brings up classic Bluetooth
                                     networking. Admin only.

Per Rule 8, "auth" is the prerequisite gate, not one of the "two BLE
commands" — data-pull and enable-bt-network are the two commands;
auth is what unlocks them.

Security delegation (Rule 2 — this script makes NO authentication
decision of its own):
  - Credential verification        -> PAM (via the `pam` module),
                                       against a dedicated service
                                       name "welkin-ble" configured
                                       in /etc/pam.d (set up by the
                                       Ansible playbook, not here).
  - Role lookup                    -> Linux group membership
                                       (admin / viewer), read via the
                                       stdlib `grp` module.
  - BLE link encryption/auth       -> BlueZ's own LE Secure
                                       Connections, enforced by the
                                       'encrypt-authenticated-*' GATT
                                       characteristic flags set when
                                       each characteristic is
                                       registered (see main() below)
                                       — not implemented by this
                                       script.

Session state (which device is authenticated, as what role) is held
only in memory, per BLE connection, and is wiped entirely on
disconnect — nothing persists between sessions (Rule 5/8: "auth
invalidates on disconnect").

-------------------------------------------------------------------
IMPORTANT — what has and hasn't been tested
-------------------------------------------------------------------
Everything above the "BLUEZ / GATT SERVER WIRING" section below
(authenticate(), get_role(), SessionStore, and all handle_*()
functions) is plain Python with no BlueZ/D-Bus dependency, and HAS
been exercised against real PAM and real Linux accounts in a test
harness during development.

Everything in the "BLUEZ / GATT SERVER WIRING" section depends on a
running BlueZ daemon, a working D-Bus system bus, and real Bluetooth
hardware — none of which exist in the sandbox this was written in.
That section is written carefully against bluezero's documented API,
but is UNVERIFIED and must be tested end-to-end on the real
Raspberry Pi before relying on it. In particular, the exact
mechanism for detecting a BLE disconnect (subscribing to BlueZ's
org.bluez.Device1 "Connected" property via D-Bus PropertiesChanged)
is noted inline where it is most likely to need adjustment.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

import fcntl  # type: ignore[import]  # Unix-only stdlib; not available on Windows
import os
import re
import sys

import grp  # type: ignore[import]  # Unix-only stdlib; not available on Windows
import pam  # type: ignore[import]  # python-pam: installed on-device via Ansible; not available in dev env

# --------------------------------------------------------------------
# Paths and constants
# --------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).resolve().parent
LOG_DIR = SCRIPT_DIR.parent / "log"
LOG_FILE = LOG_DIR / "ble-gatt-service.log"
ENABLE_BT_SCRIPT = SCRIPT_DIR / "enable-bt-network.sh"
GENERATE_SUFFIX_SCRIPT = SCRIPT_DIR / "generate-ble-suffix.sh"
LOCK_FILE = LOG_DIR / "ble-gatt-service.lock"

_CONF_FILE = SCRIPT_DIR.parent.parent / "welkin.conf"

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
        print(f"welkin-ble: cannot read {path}: {exc}", file=sys.stderr)
        sys.exit(1)
    return conf

def _str(conf: dict[str, str], key: str) -> str:
    if key not in conf:
        print(f"welkin-ble: {_CONF_FILE}: missing key '{key}'", file=sys.stderr)
        sys.exit(1)
    return conf[key]

def _int(conf: dict[str, str], key: str) -> int:
    val = _str(conf, key)
    try:
        return int(val)
    except ValueError:
        print(f"welkin-ble: {_CONF_FILE}: '{key}' = '{val}' is not an integer", file=sys.stderr)
        sys.exit(1)

_conf = _load_conf(_CONF_FILE)
APP_NAME                   = _str(_conf, "APP_NAME")
GROUP_ADMIN                = _str(_conf, "GROUP_ADMIN")
GROUP_VIEWER               = _str(_conf, "GROUP_VIEWER")
MAX_BLE_CONNECTIONS        = _int(_conf, "MAX_BLE_CONNECTIONS")
SUBPROCESS_BT_UP_TIMEOUT   = _int(_conf, "SUBPROCESS_BT_UP_TIMEOUT")
SUBPROCESS_BT_DOWN_TIMEOUT = _int(_conf, "SUBPROCESS_BT_DOWN_TIMEOUT")
SUBPROCESS_SUFFIX_TIMEOUT  = _int(_conf, "SUBPROCESS_SUFFIX_TIMEOUT")

# Dedicated PAM service name (not "login" or "sshd") so BLE auth
# attempts are distinguishable in system logs (Rule 14) and so its
# PAM stack can be tuned independently (e.g. pam_faillock lockout
# thresholds) without touching console/SSH login behavior. Configured
# in /etc/pam.d/welkin-ble by the Ansible playbook — not here.
#
# This string and that file's name are two independent literals with
# no shared source of truth — found while auditing the project for
# exactly that. Confirmed empirically (real python-pam call, real
# account, in this sandbox) that the failure mode if they ever drift
# is NOT a denial: Linux-PAM silently falls back to /etc/pam.d/other
# for any service name with no matching file, and Debian's stock
# /etc/pam.d/other @includes common-auth — i.e. authentication still
# SUCCEEDS, just via the ordinary system login stack instead of the
# dedicated one, silently dropping the pam_faillock lockout tuning
# Rule 12 configured specifically for BLE (deny=5, unlock_time=900).
# No error, no log line pointing at the mismatch — it looks identical
# to normal operation. verify_pam_service_configured() below exists
# solely to turn that silent fail-open into a loud refusal to start.
PAM_SERVICE = "welkin-ble"


def verify_pam_service_configured() -> None:
    """Refuses to start if /etc/pam.d/{PAM_SERVICE} is missing, rather
    than silently authenticating through PAM's own fallback-to-"other"
    behavior (see the note above PAM_SERVICE). A plain file-existence
    check — no PAM call, no BlueZ/D-Bus dependency — so it's testable
    without real hardware, unlike most of this file's PAM-adjacent
    behavior."""
    pam_d_file = Path("/etc/pam.d") / PAM_SERVICE
    if not pam_d_file.is_file():
        print(
            f"welkin-ble: {pam_d_file} missing — refusing to start.\n"
            f"PAM_SERVICE='{PAM_SERVICE}' has no /etc/pam.d file.\n"
            "Run site.yml first; without it PAM falls back to\n"
            "/etc/pam.d/other and pam_faillock is silently skipped.",
            file=sys.stderr,
        )
        sys.exit(1)

# Generated once via Python's uuid.uuid4() (Rule 11's documented
# alternative to uuidgen) and hardcoded here — never advertised in
# the BLE advertisement payload itself (Rule 5: discovery is by a
# human reading the broadcast name only).
SERVICE_UUID = "e5ce1355-94da-4738-8117-cdfb110a7814"
AUTH_CHAR_UUID = "e70ac142-2c7d-425b-9620-09860829faa7"
DATA_PULL_CHAR_UUID = "452788f7-ab8d-42a1-a4be-1a6260f75e4d"
ENABLE_BT_NETWORK_CHAR_UUID = "5635520c-690d-4d88-b787-190567ea9ead"

logger = logging.getLogger(f"{APP_NAME.lower()}.ble")


def acquire_single_instance_lock() -> None:
    """Refuse to start a second instance (systemd already runs one
    permanently). With no guard, a manual re-run would race the
    running instance for the same BlueZ adapter/D-Bus names and die
    with a raw, confusing exception instead of a clear message —
    this is plain process bookkeeping (a standard flock), not
    hardware-dependent GATT logic, so it's fully testable without a
    real Pi. The fd is deliberately leaked for the life of the
    process: closing it would release the lock."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(
            f"welkin-ble: already running (lock: {LOCK_FILE}).\n"
            "Use 'systemctl restart welkin-ble', not this script.",
            file=sys.stderr,
        )
        sys.exit(1)
    os.ftruncate(lock_fd, 0)
    os.write(lock_fd, str(os.getpid()).encode())


def setup_logging() -> None:
    """Rule 14: this script's own log output goes to custom/log/,
    using Python's standard logging module — not a custom logging
    mechanism, just a normal FileHandler."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # encoding pinned explicitly -- without it, FileHandler falls back
    # to the system locale's default, which isn't guaranteed to be
    # UTF-8 (e.g. a "C" locale). Usernames/messages logged here should
    # never be silently mangled or crash the handler over an encoding
    # mismatch.
    handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


# --------------------------------------------------------------------
# Core logic — framework-independent, unit-testable without BlueZ
# --------------------------------------------------------------------


def authenticate(username: str, password: str) -> bool:
    """Delegates the credential check entirely to PAM. This function
    makes no authentication decision itself — it only relays PAM's
    yes/no answer (Rule 2).

    Confirmed empirically (real python-pam, real account, this
    sandbox): a NUL byte (\\x00) anywhere in username or password
    makes python-pam raise ValueError("none of username, password, or
    service may contain NUL") instead of returning False — and \\x00
    is valid UTF-8 (it's just U+0000), so it reaches here unmodified
    from a raw BLE write; nothing upstream filters it. Every other
    malformed input tested (wrong password, unknown user, empty
    strings, 1MB-long username/password) returns a clean False — this
    is the one input class that raises instead. Caught broadly here,
    not narrowed to ValueError alone, since this wraps a third-party
    library's call into an external C API (libpam) whose full set of
    exceptional inputs isn't something to enumerate and trust is
    complete — Rule 16's fail-safe principle applied to a dependency,
    not just our own code: ANY unexpected failure here must read as
    "not authenticated", never let an exception escape uncaught into
    the BLE write callback (which previously only handled this NUL
    case being silently unauthenticated at the python-pam layer — an
    uncaught exception there doesn't grant access, but it does crash
    the write handler, which crashes the whole GATT service process,
    which orphans any already-up classic-BT PAN connection: the
    dead-man's-switch teardown never runs because the process died,
    not because the BLE link cleanly disconnected, and the restarted
    process has no memory of a session to tear down)."""
    try:
        authenticator = pam.pam()
        return bool(authenticator.authenticate(username, password, service=PAM_SERVICE))
    except Exception:
        logger.warning("authenticate(): PAM call raised unexpectedly for user='%s' — treating as auth failure", username)
        return False


def get_role(username: str) -> Optional[str]:
    """Role comes from Linux group membership only (Rule 7) — never
    decided or stored by this script itself."""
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
    """Per-BLE-connection auth state, held only in memory. Wiped on
    disconnect (Rule 5/8) — nothing about a session survives past the
    connection it belongs to."""

    def __init__(self) -> None:
        self._sessions: Dict[str, Session] = {}

    def get(self, device_addr: str) -> Session:
        return self._sessions.setdefault(device_addr, Session())

    def clear(self, device_addr: str) -> None:
        self._sessions.pop(device_addr, None)

    def peek(self, device_addr: str) -> Optional[Session]:
        """Read-only lookup — does not create a slot if the device is unknown.
        Use for characteristic reads/writes where unauthenticated access
        must not consume a session slot."""
        return self._sessions.get(device_addr)

    def at_capacity(self, device_addr: str) -> bool:
        """Hard cap on concurrent BLE connections (platform limit —
        stated as 5). Only rejects a genuinely NEW device: a device
        already being tracked (re-authenticating on its own still-open
        connection) never counts against its own slot. Checked before
        anything else in handle_auth_write, including before the PAM
        call, so a connection past capacity is rejected without doing
        any authentication work for it at all."""
        return device_addr not in self._sessions and len(self._sessions) >= MAX_BLE_CONNECTIONS


sessions = SessionStore()

_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_DBUS_DEVICE_PATH_RE = re.compile(r"dev_([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})$")


def normalize_device_identifier(device: str) -> str:
    """BlueZ's real GATT API hands write/read callbacks the `device`
    option as a D-BUS OBJECT PATH (e.g.
    '/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF'), not a bare MAC address
    string — confirmed against BlueZ's own GATT D-Bus API docs, which
    describe it as "Object Device (Server only)"/"Device path", not a
    string. enable-bt-network.sh validates and uses its address
    argument as a real 'AA:BB:CC:DD:EE:FF' MAC (needed for
    bluetoothctl pair/trust/connect) — passing it a raw object path
    would fail that validation on every single call, on real
    hardware, breaking enable-bt-network entirely. This extracts the
    MAC from the tail of a dbus object path when present; a value
    that's already a bare MAC (or anything else) passes through
    unchanged — enable-bt-network.sh's own validation is still the
    final word on whether it's usable, this just stops a path/MAC
    format mismatch from silently breaking things first."""
    if _MAC_RE.match(device):
        return device
    m = _DBUS_DEVICE_PATH_RE.search(device)
    if m:
        return m.group(1).replace("_", ":")
    return device


def read_latest_data() -> bytes:
    """Placeholder for the real ADS-B data source, which is out of
    scope for this security design pass — wire this to the actual
    log/data store separately."""
    return b"(data source not yet wired up)"


def handle_auth_write(device_addr: str, raw_value: bytes) -> bool:
    """
    Handles a write to the `auth` characteristic.
    Payload: UTF-8 "<username>:<password>".
    Never logs the password, under any outcome.
    """
    if sessions.at_capacity(device_addr):
        logger.warning(
            "auth rejected: device=%s denied — already at the %d-connection BLE capacity limit",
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

    # De-authorize (role/username only) rather than sessions.clear()
    # on a failed re-auth below — found by testing an already-admin,
    # already-bt_network_up connection that then sends one failed
    # re-auth attempt (a plausible typo/retry on the same still-open
    # BLE link, not a reconnect): sessions.clear() wipes the whole
    # Session object, including bt_network_up, which later makes
    # handle_disconnect's teardown check start from a fresh
    # bt_network_up=False and skip tearing down a BT PAN connection
    # that is actually still up — the one guarantee Rule 8's
    # dead-man's-switch depends on. Only an actual disconnect should
    # ever fully clear a session (matching the docstring at the top
    # of this file); a failed auth mid-connection should only revoke
    # the role, keeping any already-live side effect tracked so a
    # later disconnect still tears it down correctly.
    session = sessions.get(device_addr)

    if not authenticate(username, password):
        logger.warning("auth FAILED for user='%s' device=%s", username, device_addr)
        session.role = None
        session.username = None
        return False

    role = get_role(username)
    if role is None:
        # PAM accepted the credentials, but the account isn't in
        # either role group — a configuration gap, not a grant.
        logger.error(
            "user='%s' passed PAM auth but has no role group membership — treating as denied",
            username,
        )
        session.role = None
        session.username = None
        return False

    # No separate admin/viewer role gate here anymore: it's superseded
    # by the BLE/classic-BT exclusivity at the service level — the
    # whole welkin-ble systemd service stops while classic BT is
    # active (enable-bt-network.sh), so nobody, admin or viewer, can
    # reach this auth gate at all during that window. That one
    # mechanism now does what the old per-session role check did.

    session.role = role
    session.username = username
    logger.info("auth OK: user='%s' role=%s device=%s", username, role, device_addr)
    return True


def handle_data_pull_read(device_addr: str) -> Optional[bytes]:
    """data-pull read — any authenticated role, admin or viewer
    (Rule 7/8). Returns None if the connection hasn't authenticated."""
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        logger.warning("data-pull rejected: device=%s not authenticated", device_addr)
        return None

    logger.info("data-pull served: user='%s' role=%s device=%s", session.username, session.role, device_addr)
    return read_latest_data()


def handle_enable_bt_network_write(device_addr: str) -> bool:
    """
    enable-bt-network write — admin only (Rule 7). Verifies, in
    order: (1) this connection already passed BLE authentication,
    (2) its role is admin. Either check failing rejects the write
    outright — matching Rule 7's write-handler requirement exactly.
    """
    session = sessions.peek(device_addr)
    if session is None or session.role is None:
        logger.warning("enable-bt-network rejected: device=%s not authenticated", device_addr)
        return False
    if session.role != GROUP_ADMIN:
        logger.warning(
            "enable-bt-network rejected: user='%s' role=%s is not admin", session.username, session.role
        )
        return False
    if session.bt_network_up:
        logger.info("enable-bt-network: already up for device=%s — ignoring duplicate write", device_addr)
        return True

    try:
        subprocess.run(
            ["sudo", str(ENABLE_BT_SCRIPT), "up", device_addr],
            check=True,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_BT_UP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.error("enable-bt-network up timed out for device=%s", device_addr)
        return False
    except subprocess.CalledProcessError as exc:
        logger.error("enable-bt-network up failed for device=%s: %s", device_addr, exc.stderr)
        return False

    session.bt_network_up = True
    logger.info("enable-bt-network UP triggered by admin='%s' device=%s", session.username, device_addr)
    return True


def handle_disconnect(device_addr: str) -> None:
    """
    Dead-man's switch (Rule 8): on BLE disconnect, tear down any
    Bluetooth networking this session brought up, then wipe the
    session entirely regardless — auth invalidates on disconnect
    (Rule 5), not on a timer.
    """
    device_addr = normalize_device_identifier(device_addr)
    session = sessions.get(device_addr)
    if session.bt_network_up:
        try:
            subprocess.run(
                ["sudo", str(ENABLE_BT_SCRIPT), "down", device_addr],
                check=True,
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_BT_DOWN_TIMEOUT,
            )
            logger.info("enable-bt-network torn down on disconnect: device=%s", device_addr)
        except subprocess.TimeoutExpired:
            logger.error(
                "enable-bt-network down timed out for device=%s — BT PAN may still be up; "
                "idle-checker or NM dispatcher will clean up",
                device_addr,
            )
        except subprocess.CalledProcessError as exc:
            logger.error("enable-bt-network down failed for device=%s: %s", device_addr, exc.stderr)

    logger.info("BLE disconnect: device=%s (session cleared)", device_addr)
    sessions.clear(device_addr)


# --------------------------------------------------------------------
# BLUEZ / GATT SERVER WIRING — UNVERIFIED IN THIS SANDBOX.
# Written against bluezero's documented API. Requires a real BlueZ
# daemon, D-Bus system bus, and Bluetooth hardware to test — none of
# which exist in the environment this was developed in. Review and
# test this section end-to-end on the real Pi before relying on it.
# --------------------------------------------------------------------


def get_local_name() -> str:
    """Broadcast name WELKIN_<suffix> (Rule 11), suffix derived fresh
    every start via generate-ble-suffix.sh — never stored."""
    result = subprocess.run(
        [str(GENERATE_SUFFIX_SCRIPT)], capture_output=True, text=True, check=True, timeout=SUBPROCESS_SUFFIX_TIMEOUT
    )
    suffix = result.stdout.strip()
    return f"{APP_NAME.upper()}_{suffix}"


def main() -> None:  # pragma: no cover — requires real BlueZ/hardware
    acquire_single_instance_lock()
    verify_pam_service_configured()
    setup_logging()

    # Deferred import: bluezero (and the D-Bus stack it needs) is not
    # installed/functional outside a real BlueZ environment, and the
    # core logic above must stay importable/testable without it.
    from bluezero import peripheral, adapter  # type: ignore

    local_name = get_local_name()
    adapters = list(adapter.Adapter.available())
    if not adapters:
        print(
            "welkin-ble: no Bluetooth adapter found (powered? BlueZ running?)",
            file=sys.stderr,
        )
        sys.exit(1)
    adapter_address = adapters[0].address

    ble_peripheral = peripheral.Peripheral(adapter_address, local_name=local_name)

    ble_peripheral.add_service(srv_id=1, uuid=SERVICE_UUID, primary=True)

    ble_peripheral.add_characteristic(
        srv_id=1,
        chr_id=1,
        uuid=AUTH_CHAR_UUID,
        value=[],
        notifying=False,
        flags=["encrypt-authenticated-write"],
        write_callback=lambda value, options: handle_auth_write(
            normalize_device_identifier(options.get("device", "unknown")), bytes(value)
        ),
    )

    ble_peripheral.add_characteristic(
        srv_id=1,
        chr_id=2,
        uuid=DATA_PULL_CHAR_UUID,
        value=[],
        notifying=False,
        flags=["encrypt-authenticated-read"],
        read_callback=lambda options: list(
            handle_data_pull_read(normalize_device_identifier(options.get("device", "unknown"))) or b""
        ),
    )

    ble_peripheral.add_characteristic(
        srv_id=1,
        chr_id=3,
        uuid=ENABLE_BT_NETWORK_CHAR_UUID,
        value=[],
        notifying=False,
        flags=["encrypt-authenticated-write"],
        write_callback=lambda value, options: handle_enable_bt_network_write(
            normalize_device_identifier(options.get("device", "unknown"))
        ),
    )

    # TODO (verify on real hardware): bluezero does not expose a
    # single built-in "on disconnect for any device" hook in all
    # versions. The reliable way to catch a disconnect is to
    # subscribe directly to org.bluez.Device1's PropertiesChanged
    # D-Bus signal and call handle_disconnect(device_addr) when
    # "Connected" changes to False. This needs to be wired up and
    # tested against the actual BlueZ version shipped on Raspberry Pi
    # OS before this service is considered complete.

    ble_peripheral.publish()


if __name__ == "__main__":  # pragma: no cover
    main()
