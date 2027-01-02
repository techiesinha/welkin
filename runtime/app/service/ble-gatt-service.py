#!/usr/bin/env python3
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
"""
ble-gatt-service.py — BLE GATT server for the Welkin station.

Exposes two characteristics under one custom service:
  data-pull    (read)  — latest station health/status data; any connected device.
  wifi-control (write) — write "connect" to bring up the WiFi AP; any connected
                         device. Read returns the current WiFi AP status (IP).

Security is provided at the WiFi AP layer (WPA2 PSK). BLE is an unauthenticated
proximity switch only — no role system, no PAM, no pairing requirement.

The WiFi AP runs independently once triggered. BLE disconnect does NOT tear down
the AP — the operator can walk away with BLE dropped and keep their SSH session.
Teardown happens automatically when no clients have been connected for
wifi.access_point.idle_down_sec (ap_idle_monitor.py), or explicitly via logout.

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
    TEXT_ENCODING,
    HASH_ROUNDS, SUFFIX_LENGTH,
    SERVICE_UUID, DATA_CHAR, WIFI_CHAR,
    USER_DESC_UUID, PACKET_ERROR, PACKET_LENGTH,
    WIFI_AP_CMD_UP,
    WIFI_ENABLE_VALUE, BLE_WRITE_MAX,
)
from common.locale.locale_en import (                         # noqa: E402
    CHAR_WIFI_HINT, CHAR_WIFI_STATUS_UP,
)
from app.readers.config import Config, load as load_config   # noqa: E402
from app.logic import reader                                  # noqa: E402
from app.os import sensors                                    # noqa: E402

# --version must be handled before config loads — runtime-config.json may be absent
# on a fresh system and --version should always work.
if len(sys.argv) == 2 and sys.argv[1] == "--version":
    print(f"Welkin-Runtime v{APP_VERSION}")
    sys.exit(0)

# --------------------------------------------------------------------
# Config and derived constants
# --------------------------------------------------------------------

_cfg = load_config()

APP_NAME    = _cfg.app_name.upper()   # BLE advertisement name is always upper-case
BLE_SERVICE = _cfg.ble_service

_SUDOERS_PATH  = Path(f"/etc/sudoers.d/{APP_NAME.lower()}-ble")
_LOCK_FILENAME = "ble-gatt-service.lock"
LOCK_FILE      = _cfg.run_dir / _LOCK_FILENAME

# Security logger: file only, never propagates to journal.
_security_logger = logging.getLogger(f"{APP_NAME.lower()}.security")
_security_logger.propagate = False
_security_logger.setLevel(logging.INFO)

MAX_BLE_CONNECTIONS = _cfg.max_ble_connections

# Validate that the WiFi characteristic read strings fit within PACKET_LENGTH.
_MAX_IPV4_LEN = 15  # maximum IPv4 address length in ASCII
for _s, _name in (
    (CHAR_WIFI_HINT,                                              "CHAR_WIFI_HINT"),
    (CHAR_WIFI_STATUS_UP.format(ip="x" * _MAX_IPV4_LEN),         "CHAR_WIFI_STATUS_UP (max IP)"),
):
    _l = len(_s.encode(TEXT_ENCODING))
    if _l > PACKET_LENGTH:
        raise ValueError(f"{_name} is {_l} bytes but PACKET_LENGTH is {PACKET_LENGTH} — shorten it in locale_en.py")
del _s, _name, _l

# Subprocess timeout covering wifi_ap.py up plus system overhead.
_WIFI_UP_OVERHEAD_S: int = 15
_SUBPROCESS_WIFI_UP_TIMEOUT = _cfg.wifi_ap_up_timeout + _WIFI_UP_OVERHEAD_S

# Extra margin added to _health_worker.join() timeout above REFRESH_INTERVAL_S.
_HEALTH_WORKER_JOIN_MARGIN_S: float = 1.0

WIFI_AP_SCRIPT = Path(__file__).resolve().parent.parent / "os" / "wifi_ap.py"
_SUDO          = "/usr/bin/sudo"

# Sentinel passed to os.ftruncate() to clear the lock file before writing the PID.
_LOCK_FILE_TRUNCATE_SIZE: int = 0

# bluezero internal IDs for service, characteristics, and descriptors.
_BLE_SVC_ID       = 1  # only one service
_CHR_DATA_PULL_ID = 1  # data-pull characteristic (read)
_CHR_WIFI_ID      = 2  # WiFi control characteristic (write + read)
_DSC_USER_DESC_ID = 1  # one User Description descriptor per characteristic

# MAC address regex — used locally for BLE device identifier validation.
# BlueZ may pass either a bare MAC or a D-Bus path; we normalise to MAC first.
_MAC_RE = re.compile(r'^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\Z')
_DBUS_DEVICE_PATH_RE = re.compile(r"dev_([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})$")

# Set in main() once hardware and D-Bus are available.
_dbus_bus:          Optional[Any] = None
_dbus_module:       Optional[Any] = None
_adapter_dbus_path: Optional[str] = None

# Set in main() after Peripheral is created.
_ble_peripheral: "Optional[Any]" = None

logger = logging.getLogger(f"{APP_NAME.lower()}.ble")


# --------------------------------------------------------------------
# Startup check
# --------------------------------------------------------------------

def acquire_single_instance_lock() -> None:
    """Prevent a second instance from racing the running one for the BlueZ adapter."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock_fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_RDWR)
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
    # fd intentionally leaked: closing releases the flock; the lock stays held
    # for the entire process lifetime via the open fd.


# --------------------------------------------------------------------
# Session model
# --------------------------------------------------------------------

@dataclass
class Session:
    connected_at: float = field(default_factory=time.monotonic)


class SessionStore:
    """Per-BLE-connection slot tracking; held in memory only, wiped on disconnect.

    Exists solely to enforce MAX_BLE_CONNECTIONS — prevents resource exhaustion
    from many simultaneous BLE scanners connecting at once.

    RLock so a callback that calls peek() then clear() on the same thread
    does not deadlock.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()

    def acquire(self, device_addr: str) -> Optional[Session]:
        """Atomically check capacity and return or create a session slot.

        Returns the existing or new Session, or None if at capacity.
        Combines the check and allocation in one lock acquisition to prevent
        the TOCTOU race where two devices both pass a separate capacity check.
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
        with self._lock:
            return self._sessions.get(device_addr)

    def all_addresses(self) -> list[str]:
        with self._lock:
            return list(self._sessions)


sessions = SessionStore()


# --------------------------------------------------------------------
# Background health worker
# --------------------------------------------------------------------

class _HealthWorker(threading.Thread):
    """Background thread that keeps a fresh health packet ready for BLE reads.

    Without this, every data-pull read would call reader.read() synchronously on
    the GLib event-loop thread, blocking it for up to several seconds while the
    GPS serial device is polled.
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
                self._ready.set()

    def stop(self) -> None:
        self._stop.set()


_health_worker: Optional["_HealthWorker"] = None


# --------------------------------------------------------------------
# Device identifier normalisation
# --------------------------------------------------------------------

def normalize_device_identifier(device: str) -> str:
    """BlueZ passes D-Bus object paths (/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF),
    not bare MACs. Session tracking expects AA:BB:CC:DD:EE:FF — extract it."""
    if _MAC_RE.match(device):
        return device
    m = _DBUS_DEVICE_PATH_RE.search(device)
    if m:
        return m.group(1).replace("_", ":")
    return device


# --------------------------------------------------------------------
# Core logic — no BlueZ dependency; unit-testable
# --------------------------------------------------------------------

def handle_data_pull_read(device_addr: str) -> bytes:
    """Return the cached health packet for any connected device."""
    if _health_worker is None:
        logger.warning("handle_data_pull_read: health worker not running — synchronous read")
        try:
            return reader.read(_cfg)
        except Exception:
            return PACKET_ERROR
    return _health_worker.latest()


def handle_wifi_write(device_addr: str) -> bool:
    """Bring up the WiFi AP in response to a BLE 'connect' write.

    Calls wifi_ap.py up via sudo — idempotent if the AP is already active.
    BLE disconnect does NOT tear down the AP; idle monitor handles teardown.
    """
    session = sessions.acquire(device_addr)
    if session is None:
        logger.warning(
            "wifi-up rejected: device=%s — at the %d-connection BLE capacity limit",
            device_addr, MAX_BLE_CONNECTIONS,
        )
        return False

    try:
        subprocess.run(
            [_SUDO, str(WIFI_AP_SCRIPT), WIFI_AP_CMD_UP],
            check=True, capture_output=True, text=True, encoding=TEXT_ENCODING,
            timeout=_SUBPROCESS_WIFI_UP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.error("wifi-up: subprocess timed out for device=%s", device_addr)
        return False
    except subprocess.CalledProcessError as exc:
        logger.error("wifi-up: subprocess failed for device=%s: %s", device_addr, exc.stderr)
        return False
    except FileNotFoundError as exc:
        logger.error("wifi-up: cannot exec sudo for device=%s: %s", device_addr, exc)
        return False

    _security_logger.info("wifi-up: AP enabled by device=%s", device_addr)
    return True


def handle_disconnect(device_addr: str) -> None:
    """On BLE disconnect, free the session slot. WiFi AP is not touched."""
    device_addr = normalize_device_identifier(device_addr)
    sessions.clear(device_addr)
    _security_logger.info("BLE disconnect: device=%s", device_addr)
    logger.info("BLE disconnect: device=%s — session slot freed", device_addr)


# --------------------------------------------------------------------
# GATT callback helpers
# --------------------------------------------------------------------

def _pad_to_packet(s: str) -> bytes:
    """Encode s as UTF-8 and pad with spaces (or truncate) to exactly PACKET_LENGTH bytes."""
    b = s.encode(TEXT_ENCODING)
    return b.ljust(PACKET_LENGTH)[:PACKET_LENGTH]


# --------------------------------------------------------------------
# BLUEZ / GATT SERVER WIRING
# Unverified without a real BlueZ daemon + BT hardware.
# --------------------------------------------------------------------

_DBUS_BLUEZ_DEVICE_IFACE    = "org.bluez.Device1"
_DBUS_PROPERTIES_IFACE      = "org.freedesktop.DBus.Properties"
_DBUS_PROPERTIES_CHANGED    = "PropertiesChanged"
_DBUS_DEVICE_CONNECTED_PROP = "Connected"

_DEVICE_SERIAL_PATH = Path("/sys/firmware/devicetree/base/serial-number")


def get_device_suffix() -> str:
    """Derive a 5-char advertisement suffix from the hardware serial number (Rule 11)."""
    try:
        digest_bytes = _DEVICE_SERIAL_PATH.read_bytes().rstrip(b"\x00").strip()
    except OSError as exc:
        logger.critical("cannot read device serial: %s", exc)
        sys.exit(1)
    if not digest_bytes:
        logger.critical("device serial number is empty")
        sys.exit(1)
    for _ in range(HASH_ROUNDS):
        digest_bytes = hashlib.sha256(digest_bytes).digest()
    return base64.b32encode(digest_bytes).decode().rstrip("=")[-SUFFIX_LENGTH:]


def get_local_name() -> str:
    return f"{APP_NAME}_{get_device_suffix()}"


def _setup_logging(cfg: Config) -> None:
    try:
        cfg.security_log.parent.mkdir(parents=True, exist_ok=True)
        cfg.crash_log.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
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

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(fmt)
    root.addHandler(stdout_handler)

    crash_handler = logging.FileHandler(cfg.crash_log, encoding=TEXT_ENCODING)
    crash_handler.setLevel(logging.ERROR)
    crash_handler.setFormatter(fmt)
    root.addHandler(crash_handler)

    sec_handler = logging.FileHandler(cfg.security_log, encoding=TEXT_ENCODING)
    sec_handler.setFormatter(fmt)
    _security_logger.addHandler(sec_handler)


# --------------------------------------------------------------------
# GATT callback wrappers
# Named functions instead of lambdas so uncaught exceptions never escape
# to the bluezero event loop.
# --------------------------------------------------------------------

def _gatt_data_pull_read(options: dict) -> list:
    """Read callback for the data-pull characteristic (char 1).

    Any connected BLE device can read station health/status data.
    """
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not _MAC_RE.match(device_addr):
        logger.warning("data-pull read: unidentifiable device (raw=%s)", options.get("device", ""))
        return list(PACKET_ERROR)
    sessions.acquire(device_addr)   # ensure a slot exists (idempotent if already tracked)
    try:
        return list(handle_data_pull_read(device_addr))
    except Exception:
        logger.error("data-pull read callback raised for device=%s", device_addr, exc_info=True)
        return list(PACKET_ERROR)


def _gatt_wifi_write(value: list, options: dict) -> None:
    """Write callback for the WiFi control characteristic (char 2).

    Recognises only WIFI_ENABLE_VALUE ("connect"). Any other value is silently ignored.
    """
    if len(value) > BLE_WRITE_MAX:
        logger.warning("wifi write: oversized payload (%d bytes, max %d) — ignoring", len(value), BLE_WRITE_MAX)
        return
    written = bytes(value).decode(TEXT_ENCODING, errors="replace").strip().lower()
    if written != WIFI_ENABLE_VALUE:
        logger.debug("wifi write: ignored (expected %r, got %r)", WIFI_ENABLE_VALUE, written)
        return
    device_addr = normalize_device_identifier(options.get("device", ""))
    if not _MAC_RE.match(device_addr):
        logger.warning("wifi write: unidentifiable device (raw=%s) — ignoring", options.get("device", ""))
        return
    try:
        handle_wifi_write(device_addr)
    except Exception:
        logger.error("wifi write callback raised for device=%s", device_addr, exc_info=True)


def _gatt_wifi_read(options: dict) -> list:
    """Read callback for the WiFi control characteristic (char 2).

    Returns the current WiFi AP status:
      AP not active → "write: connect"   (hint for the operator)
      AP active     → "WiFi: <ip>"       (IP address for SSH)
    """
    wifi_ip = sensors.read_wifi_ap_ip(_cfg.wifi_ap_interface)
    if wifi_ip:
        return list(_pad_to_packet(CHAR_WIFI_STATUS_UP.format(ip=wifi_ip)))
    return list(_pad_to_packet(CHAR_WIFI_HINT))


def _on_device_properties_changed(
    interface: str,
    changed: dict,
    invalidated: list,
    path: str = "",
) -> None:
    """D-Bus PropertiesChanged signal handler for org.bluez.Device1.

    Triggers session slot cleanup when Connected transitions to False.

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
    if not path:
        logger.warning("_on_device_properties_changed: disconnect event with empty device path — ignoring")
        return
    try:
        handle_disconnect(path)
    except Exception:
        logger.error("_on_device_properties_changed: handle_disconnect raised for path=%s", path, exc_info=True)


def _reset_adapter_state(bus: Any, dbus_module: Any, adapter_path: Optional[str]) -> None:
    """Set adapter pairable=off and discoverable=off via D-Bus at startup.

    After a bluetooth service restart the adapter reverts to whatever BlueZ's
    main.conf says. Setting it directly over D-Bus prevents nRF Connect from
    receiving an unwanted BLE pairing prompt.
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
    over BLE, BlueZ attempts CTKD from the cached classic BT keys — triggering
    a BLE pairing prompt in nRF Connect. Clearing on startup ensures a clean slate.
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
            "BLE disconnect watcher registration failed — session slots will not be freed on disconnect",
            exc_info=True,
        )


def main() -> None:  # pragma: no cover — requires real BlueZ/hardware
    _setup_logging(_cfg)
    acquire_single_instance_lock()

    # Sudoers rule is required for wifi-control. Its absence doesn't stop
    # data-pull reads, so warn rather than exit.
    if not _SUDOERS_PATH.exists():
        logger.warning(
            "%s: sudoers file %s not found — WiFi AP control will always fail; "
            "run provision.yml to create it",
            BLE_SERVICE, _SUDOERS_PATH,
        )

    if not WIFI_AP_SCRIPT.exists():
        logger.warning(
            "%s: wifi_ap.py not found at %s — WiFi AP control will always fail; "
            "check the package installation",
            BLE_SERVICE, WIFI_AP_SCRIPT,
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

    adapters[0].alias = local_name

    global _ble_peripheral, _health_worker, _adapter_dbus_path
    _ble_peripheral = peripheral.Peripheral(adapters[0].address, local_name=local_name)

    _adapter_dbus_path = (
        getattr(adapters[0], "adapter_path", None)
        or getattr(adapters[0], "path", None)
        or "/org/bluez/hci0"
    )

    _health_worker = _HealthWorker(_cfg)
    _health_worker.start()
    _health_worker.wait_initial(timeout=float(_health_worker.REFRESH_INTERVAL_S) * 2)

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
            "dbus module not available — BLE disconnect watcher disabled; "
            "session slots will not be freed until service restart"
        )
    except Exception:
        logger.error(
            "D-Bus system bus unavailable — BLE disconnect watcher disabled",
            exc_info=True,
        )

    _ble_peripheral.add_service(srv_id=_BLE_SVC_ID, uuid=SERVICE_UUID, primary=True)

    # Char 1 — data-pull (read-only).
    # Any connected BLE device can read the 20-byte station health/status packet.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_DATA_PULL_ID, uuid=DATA_CHAR.uuid,
        value=[], notifying=False,
        flags=["read"],
        read_callback=_gatt_data_pull_read,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_DATA_PULL_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(DATA_CHAR.label.encode(TEXT_ENCODING)),
        flags=["read"],
    )

    # Char 2 — WiFi control (write + read).
    # Write "connect" to bring up the WiFi AP.
    # Read returns "write: connect" (hint) or "WiFi: <ip>" when AP is active.
    _ble_peripheral.add_characteristic(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_WIFI_ID, uuid=WIFI_CHAR.uuid,
        value=[], notifying=False,
        flags=["write", "read"],
        write_callback=_gatt_wifi_write,
        read_callback=_gatt_wifi_read,
    )
    _ble_peripheral.add_descriptor(
        srv_id=_BLE_SVC_ID, chr_id=_CHR_WIFI_ID, dsc_id=_DSC_USER_DESC_ID,
        uuid=USER_DESC_UUID,
        value=list(WIFI_CHAR.label.encode(TEXT_ENCODING)),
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


if __name__ == "__main__":  # pragma: no cover
    main()
