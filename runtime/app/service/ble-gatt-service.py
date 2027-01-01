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
import ipaddress
import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


# Allow `from app.*` and `from common.*` imports when invoked by systemd,
# where runtime/ and /opt/welkin/ may not be in sys.path.
_runtime_root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_runtime_root))
sys.path.insert(0, str(_runtime_root.parent))

from app.constants import (                                   # noqa: E402
    APP_VERSION,
    TEXT_ENCODING, MAC_RE,
    HASH_ROUNDS, SUFFIX_LENGTH,
    SERVICE_UUID, AUTH_CHAR, BT_NETWORK_CHAR,
    USER_DESC_UUID, PACKET_ERROR, PACKET_LENGTH,
    BT_PAN_CMD_UP, BT_PAN_CMD_LOGOUT,
    BT_NETWORK_ENABLE_VALUE, BLE_WRITE_MAX,
    GROUP_ADMIN,
)
from common.locale.locale_en import (                         # noqa: E402
    CHAR1_NOT_AUTH, CHAR2_NOT_AUTH, CHAR2_HINT, CHAR2_SSH_UP,
)
from app.readers.config import Config, load as load_config  # noqa: E402
from app.logic import reader                                # noqa: E402
from app.security.auth import authenticate, get_role, check_role_groups_exist  # noqa: E402
from app.os.pan_commands import REJECT_PAIRINGS_MAX_ROGUE, LOCK_ACQUIRE_TIMEOUT_S  # noqa: E402

# --version must be handled before config loads — config.json may be absent
# on a fresh system and --version should always work.
if len(sys.argv) == 2 and sys.argv[1] == "--version":
    print(f"Welkin-Runtime v{APP_VERSION}")
    sys.exit(0)

# --------------------------------------------------------------------
# Config and derived constants
# --------------------------------------------------------------------

_cfg = load_config()

APP_NAME       = _cfg.app_name.upper()  # BLE advertisement name is always upper-case
BLE_SERVICE    = _cfg.ble_service

# Fail loudly at startup if the PAM service file is missing.
# The ExecStartPre= in the systemd unit already blocks the service from starting
# without it; this Python-level check produces a clear log message in addition.
_PAM_SERVICE_PATH = Path(f"/etc/pam.d/{BLE_SERVICE}")
if not _PAM_SERVICE_PATH.exists():
    # Use print+sys.exit so the message lands in the journal even before
    # logging handlers are configured.
    print(
        f"FATAL: PAM service file {_PAM_SERVICE_PATH} not found — "
        "run provision.yml before starting this service",
        file=sys.stderr,
    )
    sys.exit(1)
_SUDOERS_PATH  = Path(f"/etc/sudoers.d/{APP_NAME.lower()}-ble")
_LOCK_FILENAME = "ble-gatt-service.lock"
LOCK_FILE      = _cfg.run_dir / _LOCK_FILENAME

# Security logger: file only, never propagates to journal.
# Receives all auth outcomes, role decisions, and PAN lifecycle events.
_security_logger = logging.getLogger(f"{APP_NAME.lower()}.security")
_security_logger.propagate = False
_security_logger.setLevel(logging.INFO)

MAX_BLE_CONNECTIONS = _cfg.max_ble_connections

# Char read response size guards: all characteristic read strings must fit within
# PACKET_LENGTH (ATT payload ceiling for Pi 3B+ BCM43438 hardware). Checked at
# startup so a locale change that breaks the constraint is caught immediately.
_AUTH_READ_MAX_IP_LEN = 15   # maximum IPv4 address length in ASCII
for _s, _name in (
    (CHAR1_NOT_AUTH,                                              "CHAR1_NOT_AUTH"),
    (CHAR2_NOT_AUTH,                                              "CHAR2_NOT_AUTH"),
    (CHAR2_HINT,                                                  "CHAR2_HINT"),
    (CHAR2_SSH_UP.format(ip="x" * _AUTH_READ_MAX_IP_LEN),        "CHAR2_SSH_UP (max IP)"),
):
    _l = len(_s.encode(TEXT_ENCODING))
    if _l > PACKET_LENGTH:
        raise ValueError(f"{_name} is {_l} bytes but PACKET_LENGTH is {PACKET_LENGTH} — shorten it in locale_en.py")
del _s, _name, _l

# Unauthenticated idle timeout — a phone that connects but never authenticates
# holds a session slot indefinitely. Disconnect it after this many seconds so
# capacity is not silently consumed by idle or mis-targeted scanners.
_UNAUTHENTICATED_TIMEOUT_S: float = 300.0   # 5 minutes (user requirement)
_UNAUTHENTICATED_SWEEP_S:   int   = 30      # how often the sweep runs

# Set in main() once hardware and D-Bus are available.
# None until those imports succeed — all callers guard against None before use.
_dbus_bus:           Optional[Any]      = None   # dbus.SystemBus()
_dbus_module:        Optional[Any]      = None   # dbus module (for dbus.Interface)
_adapter_dbus_path:  Optional[str]      = None   # e.g. "/org/bluez/hci0"

# Subprocess timeout that covers the full bt_pan.py up/down sequence.
# Counts reflect how many slots of each timeout appear on each code path.
_BT_SLOTS_PER_ROGUE_DEVICE  = 2  # untrust + remove, each costs one bt_cmd_timeout slot
_BT_UP_ROGUE_CLEANUP_SLOTS  = REJECT_PAIRINGS_MAX_ROGUE * _BT_SLOTS_PER_ROGUE_DEVICE
_BT_UP_CMD_SLOTS        = 7 + _BT_UP_ROGUE_CLEANUP_SLOTS   # power on, discoverable-timeout, pairable on, discoverable on, discoverable off, pairable off, devices Paired + rogue cleanup
_BT_UP_NMCLI_UP_SLOTS   = 2   # nmcli_up_timeout calls on the cmd_up path: connection add + connection up
_BT_UP_NMCLI_DOWN_SLOTS = 2   # nmcli_down_timeout calls on the cmd_up path: connection delete (stale profile) + _lookup_iface
_BT_UP_MARGIN           = 30  # extra buffer for systemd-run and kernel overhead
_BT_DOWN_CMD_SLOTS      = 5   # bt_cmd_timeout calls on the cmd_down path
_BT_DOWN_NMCLI_SLOTS    = 3   # nmcli_down_timeout calls on the cmd_down path: _lookup_iface (conditional, worst case) + connection down + connection delete
_BT_DOWN_MARGIN         = 20
# Extra margin added to _health_worker.join() timeout above REFRESH_INTERVAL_S.
_HEALTH_WORKER_JOIN_MARGIN_S: float = 1.0

_SUBPROCESS_BT_UP_TIMEOUT = (
    _cfg.bt_pair_timeout + _cfg.bt_trust_timeout + _cfg.bt_connect_timeout +
    _cfg.nmcli_up_timeout * _BT_UP_NMCLI_UP_SLOTS +
    # nmcli_down_timeout: covers both the up-path slots AND the full cmd_down
    # teardown that runs on the two explicit-failure paths inside cmd_up
    # (iface not found, iptables failed).  Without this, the outer timeout
    # fires while bt_pan.py is mid-teardown, leaving rules dangling.
    _cfg.nmcli_down_timeout * (_BT_UP_NMCLI_DOWN_SLOTS + _BT_DOWN_NMCLI_SLOTS) +
    _cfg.bt_cmd_timeout * (_BT_UP_CMD_SLOTS + _BT_DOWN_CMD_SLOTS) + _BT_UP_MARGIN
)
_SUBPROCESS_BT_DOWN_TIMEOUT = (
    LOCK_ACQUIRE_TIMEOUT_S +
    _cfg.bt_cmd_timeout * _BT_DOWN_CMD_SLOTS +
    _cfg.nmcli_down_timeout * _BT_DOWN_NMCLI_SLOTS +
    _BT_DOWN_MARGIN
)

ENABLE_BT_SCRIPT = Path(__file__).resolve().parent.parent / "os" / "bt_pan.py"

# Sentinel passed to os.ftruncate() to clear the lock file before writing the PID.
_LOCK_FILE_TRUNCATE_SIZE: int = 0

# Status codes returned by SessionStore.check_admin_for_bt_up() and consumed by
# handle_enable_bt_network_write(). Defined once here to prevent silent typo mismatches
# between the producer and consumer — a misspelled literal would silently fall through
# to the subprocess call with a device that should have been rejected.
_BT_UP_STATUS_OK               = "ok"
_BT_UP_STATUS_NOT_AUTHENTICATED = "not_authenticated"
_BT_UP_STATUS_NOT_ADMIN         = "not_admin"
_BT_UP_STATUS_ALREADY_UP        = "already_up"

# Per-address auth rate-limiting — DoS mitigation against repeated failed
# auth attempts that would accumulate pam_faillock failures and lock out admin_ble.
_AUTH_FAIL_BLOCK_THRESHOLD  = 3     # PAM failures within window before PAM is bypassed for that address
_AUTH_FAIL_WINDOW_S: float  = 60.0  # seconds over which _AUTH_FAIL_BLOCK_THRESHOLD is measured
_AUTH_FAIL_MIN_INTERVAL_S: float = 3.0  # minimum seconds between consecutive PAM calls from one address


# Full path to sudo — the same pattern as _SYSTEMCTL in pan_commands.py.
_SUDO = "/usr/bin/sudo"

# bluezero internal service, characteristic, and descriptor IDs — bookkeeping
# values used by the library to track objects; not GATT protocol handle numbers.
_BLE_SVC_ID        = 1  # only one service
_CHR_LOGIN_DATA_ID = 1  # Login+Data: write credentials, read health (or "Login required!")
_CHR_SSH_ID        = 2  # SSH: write connect, read status ("BLE Login needed!" / "SSH: ip")
_DSC_USER_DESC_ID  = 1  # each characteristic has one User Description descriptor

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
    os.ftruncate(lock_fd, _LOCK_FILE_TRUNCATE_SIZE)
    os.write(lock_fd, str(os.getpid()).encode(TEXT_ENCODING))
    # fd intentionally leaked: closing it would release the flock. File
    # descriptors are OS-level resources; Python's GC of the local variable
    # never calls os.close(), so the fd remains open — and the lock held —
    # for the entire process lifetime. Would need revisiting under PyPy.


# --------------------------------------------------------------------
# Core logic — no BlueZ dependency; unit-testable
# --------------------------------------------------------------------

@dataclass
class Session:
    role: Optional[str] = None
    username: Optional[str] = None
    bt_network_up: bool = False
    connected_at: float = field(default_factory=time.monotonic)


class SessionStore:
    """Per-BLE-connection auth state; held in memory only, wiped on disconnect (Rule 5/8).

    All public methods acquire _lock before touching _sessions. RLock (not Lock)
    so that a callback which calls both peek() and get() on the same thread does
    not deadlock. BlueZ's threading model is unverified without real hardware —
    if callbacks are dispatched on a single GLib main-loop thread this lock is
    a no-op overhead, but it is correct either way.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()

    def acquire(self, device_addr: str) -> Optional[Session]:
        """Atomically check capacity and return or create a session slot.

        Returns the existing or newly created Session, or None if the store is
        at capacity and device_addr is not already tracked. Combining the
        capacity check and allocation in one lock acquisition prevents the TOCTOU
        race where two concurrent devices both pass a separate at_capacity() check
        and both call get(), briefly exceeding MAX_BLE_CONNECTIONS.
        """
        with self._lock:
            if device_addr in self._sessions:
                return self._sessions[device_addr]
            if len(self._sessions) >= MAX_BLE_CONNECTIONS:
                return None
            session = Session()
            self._sessions[device_addr] = session
            return session

    def clear(self, device_addr: str) -> None:
        with self._lock:
            self._sessions.pop(device_addr, None)

    def peek(self, device_addr: str) -> Optional[Session]:
        """Read-only — does not allocate a slot for unknown devices."""
        with self._lock:
            return self._sessions.get(device_addr)

    def all_addresses(self) -> list[str]:
        """Return a snapshot of all currently tracked device addresses (lock-safe)."""
        with self._lock:
            return list(self._sessions)

    def take_bt_network_up(self, device_addr: str) -> bool:
        """Atomically read and clear bt_network_up for device_addr.

        Returns True (and clears the flag) if the session existed and had
        bt_network_up=True; False otherwise.  Combining read + clear in one lock
        prevents the race in handle_disconnect() where two concurrent callers
        (the BLE PropertiesChanged signal handler and the main() finally block)
        could both see bt_network_up=True before either calls the subprocess,
        causing bt_pan.py logout to be invoked twice simultaneously.
        """
        with self._lock:
            session = self._sessions.get(device_addr)
            if session is None or not session.bt_network_up:
                return False
            session.bt_network_up = False
            return True

    def set_bt_network_up(self, device_addr: str) -> Optional[str]:
        """Atomically set bt_network_up=True only if the session still exists.

        Returns the authenticated username if the flag was set; None if the
        session was already cleared (device disconnected during the PAN
        bring-up subprocess). When None is returned the caller must tear down
        the PAN immediately since no subsequent handle_disconnect() will do it —
        the session is gone. Username is re-read from the live session under lock
        to avoid stale references from before the 30+ second subprocess.
        """
        with self._lock:
            session = self._sessions.get(device_addr)
            if session is None:
                return None
            session.bt_network_up = True
            return session.username

    def revoke_role(self, device_addr: str) -> None:
        """Atomically clear role and username, leaving bt_network_up intact.

        Called on failed or denied authentication attempts so that a session
        which already had BT network up still triggers teardown on disconnect.
        """
        with self._lock:
            session = self._sessions.get(device_addr)
            if session is not None:
                session.role = None
                session.username = None

    def get_role_info(self, device_addr: str) -> Optional[tuple[str, str]]:
        """Atomically return (role, username) if the session is authenticated, else None."""
        with self._lock:
            session = self._sessions.get(device_addr)
            if session is None or session.role is None:
                return None
            return (session.role, session.username or "")

    def get_ssh_status(self, device_addr: str) -> tuple[Optional[str], bool]:
        """Atomically return (role, bt_network_up) for device_addr.

        Returns (None, False) when the session does not exist or has no role.
        Used by the SSH characteristic read to determine which status string to return.
        """
        with self._lock:
            session = self._sessions.get(device_addr)
            if session is None or session.role is None:
                return (None, False)
            return (session.role, session.bt_network_up)

    def get_unauthenticated_overdue(self, timeout_s: float) -> list[str]:
        """Return MACs of sessions that have no role and connected longer than timeout_s ago.

        Used by the idle sweep to disconnect phones that connected but never authenticated,
        freeing the session slot they are holding.
        """
        now = time.monotonic()
        with self._lock:
            return [
                addr for addr, s in self._sessions.items()
                if s.role is None and (now - s.connected_at) > timeout_s
            ]

    def check_admin_for_bt_up(self, device_addr: str) -> tuple[str, str]:
        """Atomically verify device_addr is an authenticated admin with BT not yet up.

        Returns (status, detail) where status is one of:
          "ok"               — authenticated as admin, BT network not yet up; detail is username
          "not_authenticated" — no session or no role; detail is ""
          "not_admin"        — authenticated but role != admin; detail is "username:role"
          "already_up"       — bt_network_up already True; detail is ""
        All fields read under lock — no race with concurrent auth or disconnect.
        """
        with self._lock:
            session = self._sessions.get(device_addr)
            if session is None or session.role is None:
                return (_BT_UP_STATUS_NOT_AUTHENTICATED, "")
            if session.role != GROUP_ADMIN:
                return (_BT_UP_STATUS_NOT_ADMIN, f"{session.username or ''}:{session.role}")
            if session.bt_network_up:
                return (_BT_UP_STATUS_ALREADY_UP, "")
            return (_BT_UP_STATUS_OK, session.username or "")

    def active_role_elsewhere(self, device_addr: str, candidate_role: str) -> bool:
        """True if any other device already holds a *different* active role.

        Enforces Rule 7's hard constraint: admin and viewer sessions may never
        coexist across any devices. Same-role concurrency (viewer + viewer) is
        unaffected — only a different role blocks the new one.
        """
        with self._lock:
            for addr, session in self._sessions.items():
                if addr != device_addr and session.role is not None and session.role != candidate_role:
                    return True
        return False

    def acquire_role(self, device_addr: str, candidate_role: str, username: str) -> bool:
        """Atomically check for a cross-role conflict and commit the role if clear.

        Combines the Rule 7 conflict check and the role commit in one lock
        acquisition, eliminating the TOCTOU window between the separate
        active_role_elsewhere() check and the subsequent session.role assignment:
        two devices with different roles could both pass the check before either
        commits, violating the mutual-exclusion guarantee.

        Returns True and commits role+username if no conflict; returns False
        (without modifying the session) if another device holds a different role.
        """
        with self._lock:
            for addr, session in self._sessions.items():
                if addr != device_addr and session.role is not None and session.role != candidate_role:
                    return False
            session = self._sessions.get(device_addr)
            if session is None:
                return False  # session was cleared by a concurrent disconnect during the auth handshake
            session.role = candidate_role
            session.username = username
            return True


sessions = SessionStore()



@dataclass
class _AddrFailState:
    count:        int   = 0
    window_start: float = 0.0  # time.monotonic() when the current failure window began
    last_fail:    float = 0.0  # time.monotonic() of the most recent PAM failure


class _AuthRateLimit:
    """Per-BLE-address rate limiter protecting pam_faillock from wireless DoS.

    Two non-sleeping layers (no GLib event loop blocking):

    1. Minimum interval — at most one PAM call per _AUTH_FAIL_MIN_INTERVAL_S
       seconds per address.  Rapid-fire retries are rejected immediately without
       touching pam_faillock's counter.

    2. Count cap — after _AUTH_FAIL_BLOCK_THRESHOLD PAM failures within
       _AUTH_FAIL_WINDOW_S seconds, all further PAM calls from that address are
       bypassed until the window expires.  pam_faillock never sees more than
       _AUTH_FAIL_BLOCK_THRESHOLD failures from a single address per window.

    State is intentionally not cleared on BLE disconnect: a reconnecting attacker
    reusing the same MAC is still subject to the same window.  A legitimate admin
    who hits the cap waits at most _AUTH_FAIL_WINDOW_S seconds for the window to
    expire; pam_faillock's own fail_interval (30 s, set in provision.yml) will
    also have aged out those failures by then, so no double-penalty applies.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, _AddrFailState] = {}

    def check_and_allow(self, address: str) -> bool:
        """Return True if a PAM auth attempt from this address should proceed."""
        now = time.monotonic()
        with self._lock:
            st = self._state.get(address)
            if st is None:
                return True
            # Layer 1: minimum interval between attempts
            if now - st.last_fail < _AUTH_FAIL_MIN_INTERVAL_S:
                return False
            # Layer 2: count cap within window
            if now - st.window_start >= _AUTH_FAIL_WINDOW_S:
                # Window expired; record_failure will start a fresh one.
                # Layer 1's min-interval check above already enforces the per-attempt
                # delay at the window boundary — no second check needed here.
                return True
            return st.count < _AUTH_FAIL_BLOCK_THRESHOLD

    def record_failure(self, address: str) -> None:
        """Record a PAM failure for this address. Call after PAM returns failure."""
        now = time.monotonic()
        with self._lock:
            st = self._state.get(address)
            if st is None or now - st.window_start >= _AUTH_FAIL_WINDOW_S:
                self._state[address] = _AddrFailState(count=1, window_start=now, last_fail=now)
            else:
                st.count    += 1
                st.last_fail = now

    def record_success(self, address: str) -> None:
        """Clear rate-limit state on successful PAM authentication."""
        with self._lock:
            self._state.pop(address, None)


_auth_rate_limit = _AuthRateLimit()


class _HealthWorker(threading.Thread):
    """Background thread that keeps a fresh health packet ready for BLE reads.

    Without this, every data-pull read would call reader.read() synchronously on
    the GLib event-loop thread, blocking it for up to _GPS_SENTENCE_TIMEOUT_S (5s)
    while the GPS serial device is polled.  That blocks all BLE keepalives and
    other GATT operations for the duration of each read.

    The worker refreshes the cached packet every REFRESH_INTERVAL_S seconds.
    Reads return the last successful packet (PACKET_ERROR on first access before
    the initial read completes, which typically resolves within a few seconds).
    """
    REFRESH_INTERVAL_S: float = 10.0

    def __init__(self, cfg: Config) -> None:
        super().__init__(daemon=True, name="health-worker")
        self._cfg = cfg
        self._lock = threading.Lock()
        self._packet: bytes = PACKET_ERROR
        self._stop = threading.Event()
        self._ready = threading.Event()

    def latest(self) -> bytes:
        with self._lock:
            return self._packet

    def wait_initial(self, timeout: float) -> None:
        """Block until the first successful (or failed) read completes."""
        self._ready.wait(timeout)

    def run(self) -> None:
        _signalled = False
        try:
            while not self._stop.is_set():
                try:
                    packet = reader.read(self._cfg)
                    with self._lock:
                        self._packet = packet
                except Exception:
                    logger.warning("health worker: read failed", exc_info=True)
                finally:
                    if not _signalled:
                        self._ready.set()
                        _signalled = True
                self._stop.wait(self.REFRESH_INTERVAL_S)
        finally:
            if not _signalled:
                # stop() was called before the first loop iteration ever ran.
                # Unblock wait_initial() so main() does not hang for the full timeout.
                self._ready.set()

    def stop(self) -> None:
        self._stop.set()


_health_worker: Optional["_HealthWorker"] = None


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
    session = sessions.acquire(device_addr)
    if session is None:
        _security_logger.warning(
            "auth rejected: device=%s — at the %d-connection BLE capacity limit",
            device_addr, MAX_BLE_CONNECTIONS,
        )
        return False

    try:
        text = raw_value.decode(TEXT_ENCODING)
        username, sep, password = text.partition(":")
        password = password.rstrip("\r\n")
    except UnicodeDecodeError:
        _security_logger.warning("auth write from %s: payload not valid UTF-8", device_addr)
        return False

    if not sep or not username or not password:
        _security_logger.warning("auth write from %s: malformed payload (expected username:password)", device_addr)
        return False

    # Rate-limit check: block this address if it is retrying too quickly or has
    # already accumulated _AUTH_FAIL_BLOCK_THRESHOLD PAM failures this window.
    # This guard runs before PAM so that blocked attempts never reach pam_faillock's
    # failure counter — preventing an attacker from accumulating enough failures
    # to trigger account lockout without actually knowing the password.
    if not _auth_rate_limit.check_and_allow(device_addr):
        _security_logger.warning(
            "auth rate-limited: device=%s user='%s' — too many failures or retrying too fast",
            device_addr, username,
        )
        return False

    # authenticate() is a blocking PAM call. python-pam drives the full PAM
    # conversation synchronously, which may touch /etc/shadow, pam_faillock, and
    # pam_pwquality. This call is on the GLib event-loop thread — it blocks all
    # BLE keepalives and GATT operations for its duration (typically <100ms on
    # a Pi, but can reach several seconds if pam_faillock is contending).
    # Mitigated by _AuthRateLimit above, which prevents rapid-fire attempts from
    # stacking multiple PAM calls in flight.  Moving PAM off the event-loop thread
    # would require a worker pool and a callback-chain rewrite; deferred to a
    # future revision if real-hardware testing shows this causes BLE instability.
    if not authenticate(username, password, BLE_SERVICE):
        _security_logger.warning("auth FAILED for user='%s' device=%s", username, device_addr)
        _auth_rate_limit.record_failure(device_addr)
        # Only revoke role/username — do NOT clear bt_network_up. A failed re-auth
        # on an already-up connection must still trigger teardown on disconnect.
        sessions.revoke_role(device_addr)
        return False

    # PAM passed — do NOT clear the rate-limit state yet. record_success() is
    # called only after the entire auth chain commits (role resolved, no
    # cross-role conflict). Calling it here would let any caller who knows the
    # correct password but is denied by a later check (no role group, conflicting
    # session) reset their failure counter for free on every attempt.

    role = get_role(username)
    if role is None:
        _security_logger.error(
            "user='%s' passed PAM but has no role group membership — treating as denied",
            username,
        )
        sessions.revoke_role(device_addr)
        return False

    # Rule 7: admin and viewer may never be authenticated at the same time on
    # any devices. Reject identically to a bad password — no distinction visible
    # to the blocked device. acquire_role() atomically checks for a cross-role
    # conflict AND commits the role in a single lock, preventing the TOCTOU race
    # where two devices with different roles could both pass a separate check
    # before either commits.
    if not sessions.acquire_role(device_addr, role, username):
        _security_logger.warning(
            "auth rejected: user='%s' role=%s device=%s — either a different role is already active on another device, or this device disconnected during the auth handshake",
            username, role, device_addr,
        )
        return False

    # role and username are now committed atomically by acquire_role().
    # Clear the per-address failure count only here — the full auth chain
    # succeeded, so there is no longer a failure history to enforce.
    _auth_rate_limit.record_success(device_addr)
    _security_logger.info("auth OK: user='%s' role=%s device=%s", username, role, device_addr)
    return True


def handle_data_pull_read(device_addr: str) -> Optional[bytes]:
    role_info = sessions.get_role_info(device_addr)
    if role_info is None:
        _security_logger.warning("data-pull rejected: device=%s not authenticated", device_addr)
        return None
    role, username = role_info
    logger.info("data-pull served: user='%s' role=%s device=%s", username, role, device_addr)
    # Return cached packet from the background health worker so that the GPS serial
    # read (up to 5s) does not block the GLib event loop on every BLE read.
    if _health_worker is None:
        logger.warning("handle_data_pull_read: health worker not running — synchronous read will block GLib event loop")
        return reader.read(_cfg)
    return _health_worker.latest()


def handle_enable_bt_network_write(device_addr: str) -> bool:
    # All session field reads under lock — no race with concurrent auth/disconnect.
    status, detail = sessions.check_admin_for_bt_up(device_addr)
    if status == _BT_UP_STATUS_NOT_AUTHENTICATED:
        _security_logger.warning("enable-bt-network rejected: device=%s not authenticated", device_addr)
        return False
    if status == _BT_UP_STATUS_NOT_ADMIN:
        username, _, role = detail.partition(":")
        _security_logger.warning(
            "enable-bt-network rejected: user='%s' role=%s is not admin",
            username, role,
        )
        return False
    if status == _BT_UP_STATUS_ALREADY_UP:
        logger.info("enable-bt-network: already up for device=%s — ignoring duplicate write", device_addr)
        return True
    if status != _BT_UP_STATUS_OK:
        logger.error("enable-bt-network: unexpected status %r from check_admin_for_bt_up — rejecting", status)
        return False
    # status == _BT_UP_STATUS_OK; detail is username confirmed atomically under lock

    try:
        subprocess.run(
            [_SUDO, str(ENABLE_BT_SCRIPT), BT_PAN_CMD_UP, device_addr],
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

    # Atomically set bt_network_up only if the session is still in the store.
    # The subprocess above takes 30+ seconds (pairing+connect).  If BLE
    # disconnected during that call, handle_disconnect() ran, found
    # bt_network_up=False (not yet set), and cleared the session — the PAN is
    # now up with nobody to tear it down.  set_bt_network_up() detects this and
    # returns None; we immediately issue the logout ourselves.
    # Username is re-read from the live session under lock to avoid a stale
    # reference from before the subprocess if the device reconnected mid-bring-up.
    committed_username = sessions.set_bt_network_up(device_addr)
    if committed_username is None:
        _security_logger.error(
            "enable-bt-network UP: BLE disconnected during bring-up for device=%s — tearing down immediately",
            device_addr,
        )
        try:
            subprocess.run(
                [_SUDO, str(ENABLE_BT_SCRIPT), BT_PAN_CMD_LOGOUT],
                check=True, capture_output=True, text=True, encoding=TEXT_ENCODING,
                timeout=_SUBPROCESS_BT_DOWN_TIMEOUT,
            )
        except Exception as exc:
            logger.error(
                "enable-bt-network: post-disconnect teardown failed for device=%s: %s — NM dispatcher will handle",
                device_addr, exc,
            )
        return False
    _security_logger.info("enable-bt-network UP: admin='%s' device=%s", committed_username, device_addr)
    return True


def handle_disconnect(device_addr: str) -> None:
    """On BLE disconnect, tear down this device's BT session if one is active, then wipe in-memory state."""
    device_addr = normalize_device_identifier(device_addr)
    _had_bt_network = sessions.take_bt_network_up(device_addr)
    try:
        if _had_bt_network:
            try:
                subprocess.run(
                    [_SUDO, str(ENABLE_BT_SCRIPT), BT_PAN_CMD_LOGOUT],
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
            # Either the session had no BT network up, or the session was already
            # cleared by a concurrent handle_disconnect call (double-call is safe —
            # sessions.clear() below is a no-op when the slot is already gone).
            logger.info("BLE disconnect: device=%s (no active BT network — session cleared)", device_addr)
    finally:
        # Always clear the session slot, even if the subprocess raised an unexpected
        # OSError (e.g. PermissionError from a sudoers misconfiguration). Without the
        # finally, a leaked slot would permanently reduce MAX_BLE_CONNECTIONS capacity.
        sessions.clear(device_addr)


# --------------------------------------------------------------------
# Helpers — cross-thread notify push and unauthenticated idle sweep
# --------------------------------------------------------------------

def _pad_to_packet(s: str) -> bytes:
    """Encode s as UTF-8 and pad with spaces (or truncate) to exactly PACKET_LENGTH bytes."""
    b = s.encode(TEXT_ENCODING)
    return b.ljust(PACKET_LENGTH)[:PACKET_LENGTH]


def _force_disconnect_device(mac: str) -> None:
    """Disconnect a BLE device by MAC via BlueZ D-Bus Device1.Disconnect()."""
    if _dbus_bus is None or _dbus_module is None or _adapter_dbus_path is None:
        logger.warning("idle timeout: cannot disconnect device=%s — D-Bus not available", mac)
        return
    dbus_path = f"{_adapter_dbus_path}/dev_{mac.upper().replace(':', '_')}"
    try:
        device_obj   = _dbus_bus.get_object("org.bluez", dbus_path)
        device_iface = _dbus_module.Interface(device_obj, _DBUS_BLUEZ_DEVICE_IFACE)
        device_iface.Disconnect()
        logger.info("idle timeout: disconnected unauthenticated device=%s", mac)
        _security_logger.info(
            "idle timeout: unauthenticated device=%s disconnected after %.0fs",
            mac, _UNAUTHENTICATED_TIMEOUT_S,
        )
    except Exception:
        logger.warning("idle timeout: failed to disconnect device=%s", mac, exc_info=True)


def _sweep_unauthenticated() -> bool:
    """GLib timeout callback — disconnect connections that never authenticated.

    Runs every _UNAUTHENTICATED_SWEEP_S seconds on the GLib main loop.
    Returns True (GLib.SOURCE_CONTINUE) to keep the timeout repeating.
    """
    for mac in sessions.get_unauthenticated_overdue(_UNAUTHENTICATED_TIMEOUT_S):
        _force_disconnect_device(mac)
    return True  # GLib.SOURCE_CONTINUE


# --------------------------------------------------------------------
# BLUEZ / GATT SERVER WIRING
# Unverified without a real BlueZ daemon + BT hardware. Written against
# bluezero's documented API — test end-to-end on real hardware before relying on it.
# --------------------------------------------------------------------

# D-Bus protocol constants used by the BLE disconnect watcher.
# These are BlueZ/D-Bus interface and property names — not operator-configurable.
_DBUS_BLUEZ_DEVICE_IFACE    = "org.bluez.Device1"
_DBUS_PROPERTIES_IFACE      = "org.freedesktop.DBus.Properties"
_DBUS_PROPERTIES_CHANGED    = "PropertiesChanged"
_DBUS_DEVICE_CONNECTED_PROP = "Connected"

_DEVICE_SERIAL_PATH = Path("/sys/firmware/devicetree/base/serial-number")


def get_device_suffix() -> str:
    """Derive a 5-char BLE advertisement suffix from the hardware serial number.
    Deterministic: always recomputed from hardware, never stored."""
    serial_path = _DEVICE_SERIAL_PATH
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
    try:
        cfg.security_log.parent.mkdir(parents=True, exist_ok=True)
        cfg.crash_log.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # Logging is not yet configured — print so the message lands in the
        # journal via systemd's stderr capture before we exit.
        print(
            f"FATAL: cannot create log directory {cfg.security_log.parent}: {exc} — "
            "run provision.yml before starting this service",
            file=sys.stderr,
        )
        sys.exit(1)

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
    if len(value) > BLE_WRITE_MAX:
        logger.warning("auth write: oversized payload (%d bytes, max %d) — ignoring", len(value), BLE_WRITE_MAX)
        return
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



def _gatt_login_data_read(options: dict) -> list:
    """Read callback for the combined Login+Data characteristic (char 1).

    Returns the 20-byte health packet if authenticated, or a padded
    'Login required!' string if not — so nRF Connect shows something
    meaningful in both states rather than a raw error packet.
    """
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not MAC_RE.match(device_addr):
        _security_logger.warning(
            "login-data read: unidentifiable device (raw=%s) — returning error packet",
            options.get("device", ""),
        )
        return list(PACKET_ERROR)
    role_info = sessions.get_role_info(device_addr)
    if role_info is None:
        return list(_pad_to_packet(CHAR1_NOT_AUTH))
    role, username = role_info
    logger.info("login-data read: user='%s' role=%s device=%s", username, role, device_addr)
    try:
        return list(handle_data_pull_read(device_addr) or PACKET_ERROR)
    except Exception:
        logger.error("login-data read callback raised for device=%s", device_addr, exc_info=True)
        return list(PACKET_ERROR)


def _gatt_ssh_read(options: dict) -> list:
    """Read callback for the SSH characteristic (char 2).

    Returns a 20-byte status string so the operator knows what state the
    SSH session is in — and gets the IP address without a separate lookup:
      Not authenticated or not admin  -> 'BLE Login needed!'
      Admin auth'd, BT not up         -> 'write: connect'   (pre-fill hint)
      Admin auth'd, BT network up     -> 'SSH: <ip>'
    """
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not MAC_RE.match(device_addr):
        return list(_pad_to_packet(CHAR2_NOT_AUTH))
    role, bt_up = sessions.get_ssh_status(device_addr)
    if role != GROUP_ADMIN:
        return list(_pad_to_packet(CHAR2_NOT_AUTH))
    if bt_up:
        ip = str(ipaddress.IPv4Interface(_cfg.pan_static_ip).ip)
        return list(_pad_to_packet(CHAR2_SSH_UP.format(ip=ip)))
    return list(_pad_to_packet(CHAR2_HINT))


def _on_device_properties_changed(
    interface: str,
    changed: dict,
    invalidated: list,
    path: str = "",
) -> None:
    """D-Bus PropertiesChanged signal handler for org.bluez.Device1.

    Called by the GLib event loop whenever a BlueZ device property changes.
    Triggers session teardown when Connected transitions to False.

    UNVERIFIED: wired against bluezero 0.9.x + dbus-python on Raspberry Pi OS
    Bookworm. Test on real hardware — confirm the signal fires on phone-side
    BLE disconnect, not only on explicit bluetoothctl disconnect.
    """
    if interface != _DBUS_BLUEZ_DEVICE_IFACE:
        return
    if _DBUS_DEVICE_CONNECTED_PROP not in changed:
        return
    if changed[_DBUS_DEVICE_CONNECTED_PROP]:
        return   # connect event — ignore
    # path is e.g. /org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF
    if not path:
        logger.warning("_on_device_properties_changed: disconnect event with empty device path — ignoring")
        return
    try:
        handle_disconnect(path)
    except Exception:
        logger.error("_on_device_properties_changed: handle_disconnect raised for path=%s", path, exc_info=True)


def _reset_adapter_state(bus: Any, dbus_module: Any, adapter_path: Optional[str]) -> None:
    """Set adapter pairable=off and discoverable=off via D-Bus.

    Classic BT pairing must never be accepted outside of bt_pan.py's explicit
    pairing window. After a bluetooth service restart the adapter reverts to
    whatever BlueZ's main.conf says (often pairable=true), which causes nRF
    Connect to receive a BLE pairing prompt. Set it directly over D-Bus so
    this code path is not dependent on bluezero's adapter wrapper behaviour.
    """
    if adapter_path is None:
        return
    try:
        props = dbus_module.Interface(
            bus.get_object("org.bluez", adapter_path),
            "org.freedesktop.DBus.Properties",
        )
        props.Set("org.bluez.Adapter1", "Pairable",     dbus_module.Boolean(False))
        props.Set("org.bluez.Adapter1", "Discoverable", dbus_module.Boolean(False))
        logger.info("startup: adapter pairable=off discoverable=off (D-Bus direct)")
    except Exception:
        logger.warning("startup: could not reset adapter pairable/discoverable state", exc_info=True)


def _clear_cached_devices(bus: Any, dbus_module: Any, adapter_path: Optional[str]) -> None:
    """Remove all devices BlueZ has cached under our adapter at startup.

    Classic BT pairings stored in /var/lib/bluetooth/ survive a bluetooth
    service restart. When a phone that has cleared its own pairing reconnects
    over BLE, BlueZ attempts CTKD (Cross-Transport Key Derivation) from the
    cached classic BT keys — triggering a BLE pairing prompt in nRF Connect.
    Welkin never bonds; PAM handles auth at the app layer. Clearing on startup
    ensures a clean slate regardless of what previous sessions left behind.
    """
    if adapter_path is None:
        return
    try:
        obj_mgr = dbus_module.Interface(
            bus.get_object("org.bluez", "/"),
            "org.freedesktop.DBus.ObjectManager",
        )
        objects = obj_mgr.GetManagedObjects()
        adapter_iface = dbus_module.Interface(
            bus.get_object("org.bluez", adapter_path),
            "org.bluez.Adapter1",
        )
        removed = 0
        for path in list(objects.keys()):
            if "org.bluez.Device1" not in objects[path]:
                continue
            if not str(path).startswith(adapter_path + "/"):
                continue
            try:
                adapter_iface.RemoveDevice(path)
                removed += 1
                logger.info("startup: removed cached BlueZ device %s", path)
            except Exception as exc:
                logger.debug("startup: could not remove cached device %s: %s", path, exc)
        if removed:
            logger.info("startup: cleared %d cached BlueZ device(s) — clean pairing state", removed)
    except Exception:
        logger.warning("startup: failed to clear cached devices", exc_info=True)


def _setup_disconnect_watcher(bus: Any) -> None:
    """Register _on_device_properties_changed on the D-Bus system bus.

    Must be called after the Peripheral is created but before publish() starts
    the GLib main loop, so the signal receiver is in place before any device
    can connect. Failure is non-fatal — session teardown falls back to the PAM
    session-close hook and the NM dispatcher.

    UNVERIFIED: requires dbus-python (python3-dbus on Raspberry Pi OS).
    """
    try:
        bus.add_signal_receiver(
            _on_device_properties_changed,
            dbus_interface=_DBUS_PROPERTIES_IFACE,
            signal_name=_DBUS_PROPERTIES_CHANGED,
            path_keyword="path",
        )
        logger.info("BLE disconnect watcher registered on D-Bus")
    except Exception:
        logger.error(
            "BLE disconnect watcher registration failed — session teardown relies on "
            "PAM session-close hook and NM dispatcher fallbacks only",
            exc_info=True,
        )


def _gatt_enable_bt_network_write(value: list, options: dict) -> None:
    if len(value) > BLE_WRITE_MAX:
        logger.warning("enable-bt-network write: oversized payload (%d bytes, max %d) — ignoring", len(value), BLE_WRITE_MAX)
        return
    written = bytes(value).decode(TEXT_ENCODING, errors="replace").strip().lower()
    if written != BT_NETWORK_ENABLE_VALUE:
        logger.debug(
            "enable-bt-network write: ignored (expected %r, got %r)",
            BT_NETWORK_ENABLE_VALUE, written,
        )
        return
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

    # Verify role groups exist before advertising over BLE. Without them the
    # service starts and looks healthy but silently rejects every login.
    check_role_groups_exist()

    # Sudoers rule is required for enable-bt-network. Its absence doesn't stop
    # auth or data-pull, so warn rather than exit — the operator may be doing
    # a partial bring-up and can still read station status.
    if not _SUDOERS_PATH.exists():
        logger.warning(
            "%s: sudoers file %s not found — enable-bt-network will always fail; "
            "run provision.yml to create it",
            BLE_SERVICE, _SUDOERS_PATH,
        )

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

    # Set the Classic BR/EDR adapter alias to match the BLE advertisement name
    # so both BLE scanners and Bluetooth Settings show the same WELKIN_XXXXX name.
    adapters[0].alias = local_name

    global _ble_peripheral, _health_worker, _adapter_dbus_path
    _ble_peripheral = peripheral.Peripheral(adapters[0].address, local_name=local_name)

    # Derive the adapter's D-Bus object path for idle disconnect support.
    # bluezero does not expose this in its public API; try two common internal
    # attribute names, fall back to the canonical single-adapter path on Pi.
    _adapter_dbus_path = (
        getattr(adapters[0], "adapter_path", None)
        or getattr(adapters[0], "path", None)
        or "/org/bluez/hci0"
    )

    _health_worker = _HealthWorker(_cfg)
    _health_worker.start()
    _health_worker.wait_initial(timeout=float(_health_worker.REFRESH_INTERVAL_S) * 2)

    # Wire D-Bus (disconnect watcher + idle disconnect support) and GLib (periodic
    # notify push + unauthenticated sweep timer). Both must be registered before
    # publish() starts the GLib main loop — timeouts queued before the loop starts
    # fire once it is running. dbus-python shares the same GLib event loop as
    # bluezero, so signal delivery is single-threaded and consistent with GATT callbacks.
    global _dbus_bus, _dbus_module
    try:
        import dbus as _dbus_import  # type: ignore
        _dbus_module = _dbus_import
        _dbus_bus = _dbus_module.SystemBus()
        _setup_disconnect_watcher(_dbus_bus)
        _reset_adapter_state(_dbus_bus, _dbus_module, _adapter_dbus_path)
        _clear_cached_devices(_dbus_bus, _dbus_module, _adapter_dbus_path)
    except ImportError:
        logger.error(
            "dbus module not available — BLE disconnect watcher and idle disconnect disabled; "
            "teardown relies on PAM session-close hook and NM dispatcher fallbacks only"
        )
    except Exception:
        logger.error(
            "D-Bus system bus unavailable — BLE disconnect watcher and idle disconnect disabled; "
            "teardown relies on PAM session-close hook and NM dispatcher fallbacks only",
            exc_info=True,
        )

    try:
        from gi.repository import GLib  # type: ignore
        GLib.timeout_add_seconds(_UNAUTHENTICATED_SWEEP_S, _sweep_unauthenticated)
        logger.info("GLib: unauthenticated sweep (%ds interval) registered", _UNAUTHENTICATED_SWEEP_S)
    except ImportError:
        logger.warning(
            "gi.repository.GLib not available — unauthenticated idle timeout disabled"
        )

    _ble_peripheral.add_service(srv_id=_BLE_SVC_ID, uuid=SERVICE_UUID, primary=True)

    # Char 1 — Login+Data.
    # Write: username:password credentials (same as the old auth characteristic).
    # Read:  health packet if authenticated; padded "Login required!" if not.
    # Notify: health packet pushed after successful auth, then every 10 s via
    #         the health worker → GLib.idle_add → update_value() chain.
    # UNVERIFIED: add_descriptor API — verify against installed bluezero on real hardware.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_LOGIN_DATA_ID, uuid=AUTH_CHAR.uuid,
        value=[], notifying=False,
        flags=["write", "read"],
        write_callback=_gatt_auth_write,
        read_callback=_gatt_login_data_read,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_LOGIN_DATA_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(AUTH_CHAR.label.encode(TEXT_ENCODING)),
        flags=["read"],
    )

    # Char 2 — SSH.
    # Write: "connect" (admin only) to open SSH over classic BT PAN.
    # Read:  "BLE Login needed!" | "write: connect" (hint) | "SSH: <ip>" (when BT is up).
    #        Reading before writing "connect" shows the hint value so nRF Connect
    #        pre-populates the write dialog with the exact string to send.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_SSH_ID, uuid=BT_NETWORK_CHAR.uuid,
        value=[], notifying=False,
        flags=["write", "read"],
        write_callback=_gatt_enable_bt_network_write,
        read_callback=_gatt_ssh_read,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_SSH_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(BT_NETWORK_CHAR.label.encode(TEXT_ENCODING)),
        flags=["read"],
    )

    try:
        _ble_peripheral.publish()
    finally:
        if _health_worker is not None:
            _health_worker.stop()
            _health_worker.join(timeout=_health_worker.REFRESH_INTERVAL_S + _HEALTH_WORKER_JOIN_MARGIN_S)
            if _health_worker.is_alive():
                logger.error("health worker did not stop within join timeout — proceeding with teardown anyway")
        # Tear down all active sessions on shutdown.
        # Rule 7's mutual exclusion means at most ONE session can have bt_network_up=True
        # at any time, so only one handle_disconnect() call does real subprocess work
        # (≤ _SUBPROCESS_BT_DOWN_TIMEOUT). The remaining sessions clear immediately.
        # The budget guard below is correct for the theoretical N-session case but
        # is structurally irrelevant in practice: each call uses the full timeout, so
        # N sessions cost N × _SUBPROCESS_BT_DOWN_TIMEOUT, which would exceed
        # TimeoutStopSec — this is tolerated because the N>1-active-BT case cannot
        # arise under Rule 7.
        _teardown_start = time.monotonic()
        for addr in sessions.all_addresses():
            elapsed = time.monotonic() - _teardown_start
            if elapsed >= _SUBPROCESS_BT_DOWN_TIMEOUT:
                logger.error(
                    "teardown: shutdown budget of %ds exhausted after %.0fs — "
                    "remaining sessions may not have been torn down cleanly",
                    _SUBPROCESS_BT_DOWN_TIMEOUT, elapsed,
                )
                break
            try:
                handle_disconnect(addr)
            except Exception:
                logger.error(
                    "teardown: handle_disconnect failed for device=%s — continuing with remaining sessions",
                    addr, exc_info=True,
                )


if __name__ == "__main__":  # pragma: no cover
    main()
