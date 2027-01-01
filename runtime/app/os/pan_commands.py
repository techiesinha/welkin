"""
pan_commands.py — bt_pan subcommand implementations (up / down / logout).

Contains the three invented CLI subcommands and all their helpers.
Dispatched exclusively via bt_pan.py, which is the sudoers-restricted entry
point that handles argument validation and locking.
Not intended to be run directly.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from subprocess import run, DEVNULL, CalledProcessError, TimeoutExpired

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib

from app.readers.config import Config
from app.constants import TEXT_ENCODING, MAC_RE, BT_PAN_AGENT_PATH

# ---- script identity ----
_SCRIPT_NAME = "bt-pan"

# ---- full path to systemctl (required by systemd-run; not PATH-resolved) ----
_SYSTEMCTL = "/bin/systemctl"

# ---- timeouts ----
# _SYSTEMD_RUN_TIMEOUT: systemd-run --no-block returns as soon as the transient
# unit is dispatched (D-Bus round-trip), not when the enclosed command finishes.
# 10s covers D-Bus latency under load; the enclosed command itself runs asynchronously.
_SYSTEMD_RUN_TIMEOUT = 10

# ---- minimal subprocess environment ----
# Minimal env for bluetoothctl/nmcli: forces deterministic output (LC_ALL)
# and provides only the PATH needed to locate system binaries. Deliberately
# does NOT inherit the calling process's environment — bt_pan.py runs as root
# via sudo, so inheriting could expose session variables to subprocesses.
_LC_ENV: dict[str, str] = {
    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    "LC_ALL": "C.UTF-8",
}

# ---- session state file keys and format ----
_STATE_FILENAME = "pan-state"
_KEY_ADDR       = "addr"
_KEY_IFACE      = "iface"
_STATE_KV_SEP   = "="   # key=value separator in the pan-state file

# ---- MAC address formatting ----
_MAC_SEP = ":"   # standard MAC octet separator

# ---- ip command timeout ----
# ip addr/link operate on the kernel's network stack — no network round-trip.
_IP_CMD_TIMEOUT = 5

# ---- DHCP ----
# dhcpcd -1: one-shot mode — configure interface and exit (no daemon).
# Default dhcpcd lease-wait is 30s; pad subprocess timeout to cover that plus overhead.
_DHCPCD_CMD_TIMEOUT = 40

# ---- bluetoothctl 'devices Paired' output format ----
# Expected: "Device AA:BB:CC:DD:EE:FF Name" per line (BlueZ 5.x).
# Field 0 = "Device", field 1 = MAC address, fields 2+ = device name.
_BLUETOOTHCTL_DEVICES_MAC_FIELD  = 1   # zero-indexed position of the MAC in each output line
_BLUETOOTHCTL_DEVICES_MIN_FIELDS = 2   # minimum field count needed to safely access the MAC field
# Maximum rogue devices cleaned up per pairing window. Each device costs 2 bt_cmd_timeout
# slots (untrust + remove). Exported so ble-gatt-service.py can derive its
# _BT_UP_ROGUE_CLEANUP_SLOTS without duplicating the literal.
REJECT_PAIRINGS_MAX_ROGUE = 2
# How long bt_pan.py polls for the operation lock before giving up. Exported so callers
# (ble-gatt-service.py, session-teardown.sh) can include this in their outer subprocess
# timeout budgets — the lock-wait period must be covered or the caller kills bt_pan.py
# mid-wait and leaves PAN state inconsistent.
LOCK_ACQUIRE_TIMEOUT_S = 180

# _IPTABLES_TIMEOUT: iptables operates on in-kernel tables — no network round-trip.
# 5s is generous for a local kernel call; it allows for a briefly loaded system.
_IPTABLES_TIMEOUT = 5
# INSERT position "1" places the allow rule at the top of the INPUT chain, before any DROP.
_IPTABLES_INSERT_POS = "1"
# POSIX convention: -1 as a sentinel meaning "fd has been closed; skip double-close in finally."
_FD_CLOSED: int = -1

# Module-level logger; _setup_logging() in bt_pan.py adds the FileHandler after cfg is loaded.
logger = logging.getLogger("welkin.bt-pan")
logger.propagate = False
logger.setLevel(logging.INFO)


def _die(msg: str) -> None:
    logger.error("%s: %s", _SCRIPT_NAME, msg)
    sys.exit(1)




def _bt(cfg: Config, *args: str, timeout: int | None = None,
        check: bool = True, ignore_errors: bool = False) -> bool:
    """Run a bluetoothctl command.  Returns True on success, False on failure
    when ignore_errors=True; raises if check=True and the command fails."""
    t = timeout if timeout is not None else cfg.bt_cmd_timeout
    try:
        run(["bluetoothctl", *args], timeout=t, check=check,
            stdout=DEVNULL, stderr=DEVNULL, env=_LC_ENV)
        return True
    except (CalledProcessError, TimeoutExpired, FileNotFoundError):
        if ignore_errors:
            return False
        raise



def _get_paired_devices(cfg: Config) -> set[str]:
    """Return the set of BR/EDR-paired device MAC addresses known to BlueZ."""
    try:
        result = run(
            ["bluetoothctl", "devices", "Paired"],
            timeout=cfg.bt_cmd_timeout, capture_output=True,
            text=True, encoding=TEXT_ENCODING, env=_LC_ENV,
        )
        devices: set[str] = set()
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= _BLUETOOTHCTL_DEVICES_MIN_FIELDS:
                mac = parts[_BLUETOOTHCTL_DEVICES_MAC_FIELD].upper()
                if MAC_RE.match(mac):
                    devices.add(mac)
        return devices
    except Exception:
        logger.warning("_get_paired_devices: failed to query paired devices — assuming none")
        return set()


# Polling interval while waiting for the phone to pair from Bluetooth Settings.
_BT_PAIR_POLL_S = 1
# After passkey confirmation, pairing takes a few more seconds to complete (key exchange,
# SDP update, BlueZ device-object update). Extend the deadline by this much after the
# first confirmed passkey so the detection loop doesn't expire mid-handshake.
_PAIRING_CONFIRM_GRACE_S = 15

# How long to wait for BlueZ to register org.bluez.Network1 on the device object
# after pairing. BlueZ processes SDP records asynchronously; Network1 (provided
# by the network plugin via network_probe()) appears only after that completes.
_NETWORK1_PROBE_TIMEOUT_S  = 20
_NETWORK1_PROBE_INTERVAL_S = 0.5
# How long to wait after pairing completes before the first bluetoothctl connect.
# Android's BR/EDR stack needs a few seconds after the SSP handshake to fully
# register the NAP service in its SDP records. Connecting immediately after
# pairing reads stale SDP records that don't include NAP yet.
_POST_PAIR_SETTLE_S = 5
# Retries for the full SDP-discovery + Network1-probe sequence. Android's NAP
# SDP record may not be visible on the first bluetoothctl connect if the phone's
# PAN stack is still initialising — a second connect re-runs SDP discovery.
_SDP_CONNECT_ATTEMPTS = 2
# Delay between SDP retry attempts. Android's BR/EDR link may drop immediately
# after SDP; a short pause lets the phone's BT stack stabilise before reconnecting.
_SDP_RETRY_DELAY_S = 4
# Retries for Network1.Connect("nap"). Android registers NAP in SDP before its
# NAP service is ready to accept connections, causing "Input/output error" on the
# first Connect call; a short delay and retry clears this reliably.
_NETWORK1_CONNECT_RETRIES = 3
_NETWORK1_CONNECT_RETRY_DELAY_S = 2       # after fast failure (I/O error)
# D-Bus call timeout for Network1.Connect. Default D-Bus timeout is ~30s, which
# causes the whole retry budget to be consumed by one hung call. Shorter timeout
# lets us detect a stuck operation early and reset BlueZ state before retrying.
_NETWORK1_CONNECT_CALL_TIMEOUT_S = 12.0
# After NoReply or InProgress, BlueZ has an internal operation still running.
# Call Disconnect() to cancel it, then wait this long before retrying.
_NETWORK1_CONNECT_INPROGRESS_DELAY_S = 15

# D-Bus agent paths and capability for BR/EDR SSP pairing.
# _AGENT_PATH (PAN agent): registered only during the cmd_up pairing window.
#   DisplayYesNo: Pi has a display and can confirm passkeys — BlueZ calls
#   RequestConfirmation(), which our agent auto-accepts without any user action.
#   After the window closes, the CTKD agent (BT_CTKD_AGENT_PATH) is restored
#   as the default so nRF Connect reconnects silently.
_AGENT_PATH       = BT_PAN_AGENT_PATH
_AGENT_CAPABILITY = "DisplayYesNo"


class _PairingAgent(dbus.service.Object):
    """BlueZ Agent1 implementation that auto-accepts passkey confirmations.

    Registered via D-Bus for the duration of _bt_session so that BR/EDR SSP
    Numeric Comparison pairings succeed without manual intervention.
    RequestConfirmation auto-accepts and signals confirmed; all other methods
    are no-ops or stubs.
    """

    def __init__(self, bus: dbus.Bus, path: str, confirmed: threading.Event) -> None:
        super().__init__(bus, path)
        self._confirmed = confirmed
        self.confirmed_device: str = ""  # D-Bus path set by RequestConfirmation

    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device: str, passkey: int) -> None:
        logger.info(
            "_bt_session: passkey confirmation for %s passkey=%06d — auto-accepting",
            device, int(passkey),
        )
        self.confirmed_device = str(device)
        self._confirmed.set()

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device: str) -> str:
        return "0000"

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device: str) -> dbus.UInt32:
        return dbus.UInt32(0)

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device: str) -> None:
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device: str, uuid: str) -> None:
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self) -> None:
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self) -> None:
        pass


def _bt_session(cfg: Config) -> str:
    """Register a D-Bus pairing agent, wait for phone to pair, return BR/EDR MAC.

    Why the phone must initiate pairing (not the Pi):
      The BLE MAC passed to cmd_up is a Resolvable Private Address (RPA) on
      iOS and most modern Android phones — it rotates every ~15 minutes and
      is completely unrelated to the phone's Classic BT MAC. Calling Pair()
      or 'bluetoothctl pair' on the RPA either times out (no BR/EDR device
      at that address) or pairs the wrong transport.

    Fix: Pi registers a _PairingAgent on D-Bus (DisplayYesNo capability) so
    BlueZ calls RequestConfirmation() on us — we auto-accept. The user opens
    their phone's Bluetooth Settings, taps WELKIN_XXXXX, and the phone
    initiates BR/EDR SSP Numeric Comparison pairing. Our agent confirms it
    automatically. We poll bluetoothctl for the new pairing and return the
    real BR/EDR MAC for all subsequent operations.
    """
    existing = _get_paired_devices(cfg)

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    mainloop = GLib.MainLoop()

    _pairing_confirmed: threading.Event = threading.Event()
    agent = _PairingAgent(bus, _AGENT_PATH, _pairing_confirmed)
    mgr = dbus.Interface(
        bus.get_object("org.bluez", "/org/bluez"),
        "org.bluez.AgentManager1",
    )
    mgr.RegisterAgent(_AGENT_PATH, _AGENT_CAPABILITY)
    mgr.RequestDefaultAgent(_AGENT_PATH)

    agent_thread = threading.Thread(target=mainloop.run, daemon=True)
    agent_thread.start()

    try:
        logger.info(
            "_bt_session: Pi is discoverable — open phone Bluetooth Settings "
            "and tap WELKIN_XXXXX to pair (waiting up to %ds)",
            cfg.bt_pair_timeout,
        )

        deadline = time.monotonic() + cfg.bt_pair_timeout
        _deadline_extended = False
        new_mac = ""
        while time.monotonic() < deadline:
            current = _get_paired_devices(cfg)
            new_devices = current - existing
            if new_devices:
                new_mac = next(iter(new_devices))
                logger.info("_bt_session: BR/EDR pairing from %s — continuing", new_mac)
                break
            # Passkey confirmed means SSP handshake is in progress — BlueZ still
            # needs a few seconds to finalise pairing and add the device to the
            # paired list. Extend the deadline once so we don't expire mid-handshake.
            if _pairing_confirmed.is_set():
                # Check confirmed device directly via D-Bus — it may be Connected
                # without being in the bluetoothctl Paired list yet.
                confirmed_mac = _mac_from_device_path(agent.confirmed_device)
                if confirmed_mac and confirmed_mac not in existing:
                    if _is_device_ready(confirmed_mac):
                        new_mac = confirmed_mac
                        logger.info(
                            "_bt_session: device %s ready (connected/paired via D-Bus) — continuing",
                            confirmed_mac,
                        )
                        break
                if not _deadline_extended:
                    extended = time.monotonic() + _PAIRING_CONFIRM_GRACE_S
                    if extended > deadline:
                        logger.info(
                            "_bt_session: passkey confirmed — extending wait by %ds for pairing to complete",
                            _PAIRING_CONFIRM_GRACE_S,
                        )
                        deadline = extended
                        _deadline_extended = True
            time.sleep(_BT_PAIR_POLL_S)

        if not new_mac:
            logger.error(
                "_bt_session: no device paired within %ds — "
                "open phone Bluetooth Settings and tap WELKIN_XXXXX to pair",
                cfg.bt_pair_timeout,
            )
            raise RuntimeError(
                f"no device paired within {cfg.bt_pair_timeout}s — "
                "open phone Bluetooth Settings and tap WELKIN_XXXXX to pair"
            )

        _bt(cfg, "trust", new_mac, timeout=cfg.bt_trust_timeout)
        return new_mac

    finally:
        try:
            mgr.UnregisterAgent(_AGENT_PATH)
        except Exception:
            pass
        mainloop.quit()




def _state_file(cfg: Config) -> Path:
    return cfg.run_dir / _STATE_FILENAME


def _read_state_value(key: str, path: Path) -> str:
    """Read one key=value line from the state file. Returns '' if missing."""
    if not path.is_file():
        return ""
    for line in path.read_text(encoding=TEXT_ENCODING).splitlines():
        k, _, v = line.partition(_STATE_KV_SEP)
        if k == key:
            return v
    return ""


def _write_state_atomically(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    _replaced = False  # True once os.replace succeeds; tmp no longer exists after that point
    try:
        os.write(fd, content.encode(TEXT_ENCODING))
        os.fdatasync(fd)   # flush to storage before rename; prevents stale state on power loss
        os.close(fd)
        fd = _FD_CLOSED  # prevent double-close in finally
        os.replace(tmp, path)
        _replaced = True  # tmp is gone; path is now the committed state file
        # fsync the directory entry so the rename itself survives a power loss
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        logger.error("_write_state_atomically: failed to write state file %s", path, exc_info=True)
        if not _replaced:
            # tmp still exists under its temp name — remove it.
            # If _replaced is True, os.replace already renamed tmp → path, so there
            # is nothing to unlink; attempting os.unlink(tmp) would raise FileNotFoundError.
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise
    finally:
        if fd != _FD_CLOSED:
            try:
                os.close(fd)
            except OSError:
                pass


def _reject_unexpected_pairings(cfg: Config, expected: str) -> None:
    """Remove any device that paired during the pairing window except expected."""
    expected_upper = expected.upper()
    try:
        result = run(["bluetoothctl", "devices", "Paired"],
                     timeout=cfg.bt_cmd_timeout, capture_output=True,
                     text=True, encoding=TEXT_ENCODING,
                     env=_LC_ENV)
        # UNVERIFIED: bluetoothctl output format varies by BlueZ version.
        # Expected: "Device AA:BB:CC:DD:EE:FF Name" per line.
        if result.returncode != 0:
            logger.warning("_reject_unexpected_pairings: bluetoothctl devices Paired returned %d — cannot audit pairings", result.returncode)
            return
        _rogue_cleaned = 0
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= _BLUETOOTHCTL_DEVICES_MIN_FIELDS:
                dev = parts[_BLUETOOTHCTL_DEVICES_MAC_FIELD].upper()
                if not MAC_RE.match(dev):
                    # bluetoothctl output format may have changed — log so we
                    # know the security audit is not running rather than silently
                    # skipping every line and completing with no action taken.
                    logger.warning(
                        "_reject_unexpected_pairings: unexpected bluetoothctl output format "
                        "(field[%d]=%r is not a MAC) — verify 'bluetoothctl devices Paired' "
                        "output on this BlueZ version",
                        _BLUETOOTHCTL_DEVICES_MAC_FIELD, parts[_BLUETOOTHCTL_DEVICES_MAC_FIELD],
                    )
                    continue
                if dev != expected_upper:
                    logger.warning(
                        "SECURITY: unexpected device %s paired during pairing window "
                        "(expected only %s) — removing it", dev, expected_upper,
                    )
                    _bt(cfg, "untrust", dev, ignore_errors=True)
                    _bt(cfg, "remove",  dev, ignore_errors=True)
                    _rogue_cleaned += 1
                    if _rogue_cleaned >= REJECT_PAIRINGS_MAX_ROGUE:
                        logger.warning(
                            "_reject_unexpected_pairings: capped at %d rogue device(s) cleaned up — further unexpected devices not removed",
                            REJECT_PAIRINGS_MAX_ROGUE,
                        )
                        break
    except Exception:
        # Log but do not abort cmd_up — a failed audit means we cannot confirm
        # no rogue pairings occurred, which is worth flagging clearly.
        logger.error(
            "_reject_unexpected_pairings: failed to query paired devices — "
            "rogue pairings cannot be confirmed absent; check 'bluetoothctl devices Paired' manually",
            exc_info=True,
        )


_IPTABLES = "/usr/sbin/iptables"


def _iptables_open(iface: str, port: int) -> bool:
    try:
        result = run([_IPTABLES, "-I", "INPUT", _IPTABLES_INSERT_POS, "-i", iface,
                      "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"],
                     capture_output=True, timeout=_IPTABLES_TIMEOUT, env=_LC_ENV)
        if result.returncode != 0:
            logger.warning(
                "_iptables_open: iptables returned exit %d for iface=%s port=%d",
                result.returncode, iface, port,
            )
            return False
        return True
    except Exception:
        logger.warning(
            "_iptables_open: failed to open SSH firewall rule for iface=%s port=%d",
            iface, port, exc_info=True,
        )
        return False


def _iptables_close(iface: str, port: int) -> None:
    try:
        result = run([_IPTABLES, "-D", "INPUT", "-i", iface,
                     "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"],
                    capture_output=True, timeout=_IPTABLES_TIMEOUT, env=_LC_ENV)
        if result.returncode != 0:
            logger.warning(
                "_iptables_close: iptables -D returned exit %d for iface=%s port=%d "
                "(rule may already be absent — harmless if already removed)",
                result.returncode, iface, port,
            )
    except Exception:
        logger.warning(
            "_iptables_close: exception while closing firewall rule for iface=%s port=%d",
            iface, port, exc_info=True,
        )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def _mac_from_device_path(device_path: str) -> str:
    """Extract MAC from BlueZ device path /org/bluez/hciN/dev_AA_BB_CC_DD_EE_FF."""
    if "/dev_" not in device_path:
        return ""
    return device_path.split("/dev_")[1].replace("_", ":").upper()


def _is_device_ready(mac: str) -> bool:
    """Return True if the device is Paired or Connected in BlueZ (D-Bus direct check).

    bluetoothctl devices Paired only lists persistently-paired devices.
    A device that completed SSP but hasn't yet stored its link key still
    has Connected=True on its Device1 D-Bus object — check that too.
    """
    device_path = "/org/bluez/hci0/dev_" + mac.replace(_MAC_SEP, "_")
    try:
        bus = dbus.SystemBus()
        props = dbus.Interface(
            bus.get_object("org.bluez", device_path),
            "org.freedesktop.DBus.Properties",
        )
        paired    = bool(props.Get("org.bluez.Device1", "Paired"))
        connected = bool(props.Get("org.bluez.Device1", "Connected"))
        return paired or connected
    except dbus.DBusException:
        return False


def _bluez_network(bt_mac: str) -> dbus.Interface:
    """Return the org.bluez.Network1 interface for the paired phone device."""
    device_path = "/org/bluez/hci0/dev_" + bt_mac.replace(_MAC_SEP, "_")
    return dbus.Interface(
        dbus.SystemBus().get_object("org.bluez", device_path),
        "org.bluez.Network1",
    )


def _network1_connect(bt_mac: str) -> str:
    """Call Network1.Connect("nap") with a bounded timeout, return bnep interface name.

    Uses call_blocking directly so we can cap the D-Bus call at
    _NETWORK1_CONNECT_CALL_TIMEOUT_S instead of the default ~30s.
    A 30s hung call exhausts the entire retry budget in one attempt.
    """
    device_path = "/org/bluez/hci0/dev_" + bt_mac.replace(_MAC_SEP, "_")
    bus = dbus.SystemBus()
    result = bus.call_blocking(
        "org.bluez", device_path,
        "org.bluez.Network1", "Connect",
        "s", ("nap",),
        timeout=_NETWORK1_CONNECT_CALL_TIMEOUT_S,
    )
    return str(result)


def _wait_for_network1(bt_mac: str) -> bool:
    """Poll until org.bluez.Network1 appears on the device object, or timeout.

    BlueZ registers Network1 (via network_probe()) asynchronously after pairing,
    once it finishes reading the device's SDP records. Calling Network1.Connect
    before this completes gets UnknownObject/UnknownMethod. Poll until it appears.

    Two false-positive cases that must keep polling rather than returning True:
    - GetAll returns {} (empty dict): BlueZ accepted the interface name but
      network_probe() hasn't run yet — not ready.
    - GetAll throws InvalidArgs: interface unknown to Properties at this moment —
      same state as UnknownInterface, must retry.
    """
    device_path = "/org/bluez/hci0/dev_" + bt_mac.replace(_MAC_SEP, "_")
    deadline = time.monotonic() + _NETWORK1_PROBE_TIMEOUT_S
    while time.monotonic() < deadline:
        try:
            bus = dbus.SystemBus()
            props = dbus.Interface(
                bus.get_object("org.bluez", device_path),
                "org.freedesktop.DBus.Properties",
            )
            result = props.GetAll("org.bluez.Network1")
            if result:
                logger.debug("_wait_for_network1: Network1 ready on %s — %s", bt_mac, dict(result))
                return True
            # Empty dict: interface name accepted but Network1 not yet probed.
            logger.debug("_wait_for_network1: %s — GetAll returned empty, retrying", bt_mac)
        except dbus.DBusException as exc:
            dbus_name = exc.get_dbus_name() if hasattr(exc, "get_dbus_name") else ""
            if any(x in str(exc) for x in ("UnknownObject", "UnknownInterface", "UnknownMethod",
                                            "DoesNotExist", "InvalidArgs")):
                logger.debug("_wait_for_network1: %s — %s, retrying", bt_mac, dbus_name or exc)
                time.sleep(_NETWORK1_PROBE_INTERVAL_S)
                continue
            logger.warning(
                "_wait_for_network1: unexpected D-Bus error for %s (%s) — proceeding anyway",
                bt_mac, exc,
            )
            return True
        except Exception:
            break
        time.sleep(_NETWORK1_PROBE_INTERVAL_S)
    logger.warning(
        "_wait_for_network1: timed out after %ds waiting for Network1 on %s — "
        "ensure BT tethering is active on phone before pairing",
        _NETWORK1_PROBE_TIMEOUT_S, bt_mac,
    )
    return False


def cmd_up(cfg: Config, addr: str) -> None:
    # addr: BLE MAC for audit logging only — it is a Resolvable Private Address
    # (RPA) on iOS/Android and unrelated to the phone's Classic BT MAC.
    # bt_mac: the real BR/EDR MAC, obtained after the phone pairs from its
    # Bluetooth Settings. Used for all BT operations.
    sf   = _state_file(cfg)

    active_addr = _read_state_value(_KEY_ADDR, sf)
    if active_addr:
        # Stale state from a prior session that did not clean up (e.g. power loss).
        logger.warning(
            "up: stale pan-state for %s found — attempting cleanup before accepting BLE addr=%s",
            active_addr, addr,
        )
        cmd_logout(cfg)
        if _read_state_value(_KEY_ADDR, sf):
            logger.error("up: stale session cleanup failed — refusing BLE addr=%s", addr)
            _die("BT already active and cleanup failed — only 1 connection at a time")

    bt_mac: str                  = ""
    _bt_paired                   = False
    _bt_trusted                  = False
    _pan_connected               = False
    _iptables_ssh_rule_added     = False
    _iptables_decoder_rule_added = False
    _iface: str                  = ""
    _assigned_ip: str            = ""
    _explicit_teardown           = False
    _ble_stopped                 = False

    try:
        _bt(cfg, "power", "on")
        if not _bt(cfg, "discoverable-timeout", str(cfg.bt_discoverable_timeout),
                   ignore_errors=True):
            logger.warning(
                "up: discoverable-timeout command failed — pairing window may use BlueZ default (usually 180s) instead of %ds",
                cfg.bt_discoverable_timeout,
            )
        _bt(cfg, "pairable",    "on")
        _bt(cfg, "discoverable", "on")

        bt_mac = _bt_session(cfg)
        _bt_paired = True
        _bt_trusted = True

        _bt(cfg, "discoverable", "off")
        _bt(cfg, "pairable",     "off")

        _reject_unexpected_pairings(cfg, bt_mac)

        # Give Android's BR/EDR stack time to register the NAP service in its
        # SDP records after completing the pairing handshake. Connecting
        # immediately reads stale records that don't include NAP yet.
        logger.info("up: waiting %ds for phone's NAP service to register in SDP", _POST_PAIR_SETTLE_S)
        time.sleep(_POST_PAIR_SETTLE_S)

        # Explicitly connect the BR/EDR link so BlueZ runs SDP discovery.
        # Pairing alone (SSP handshake) does not leave an active ACL connection —
        # the phone may drop the link immediately after key exchange. Without an
        # active connection, network_probe() cannot read SDP records and
        # org.bluez.Network1 never gets registered on the device object.
        # Retry up to _SDP_CONNECT_ATTEMPTS times: Android's NAP SDP record may
        # not be visible on the first connect if the phone's PAN stack is still
        # initialising after re-enabling tethering.
        _network1_ready = False
        for _sdp_attempt in range(1, _SDP_CONNECT_ATTEMPTS + 1):
            logger.info(
                "up: connecting BR/EDR link to %s to trigger SDP discovery (attempt %d/%d)",
                bt_mac, _sdp_attempt, _SDP_CONNECT_ATTEMPTS,
            )
            if not _bt(cfg, "connect", bt_mac, ignore_errors=True):
                logger.warning(
                    "up: bluetoothctl connect %s failed (attempt %d) — Network1 registration may take longer",
                    bt_mac, _sdp_attempt,
                )
            logger.info(
                "up: waiting for Network1 on %s (up to %ds, attempt %d/%d)",
                bt_mac, _NETWORK1_PROBE_TIMEOUT_S, _sdp_attempt, _SDP_CONNECT_ATTEMPTS,
            )
            if _wait_for_network1(bt_mac):
                _network1_ready = True
                break
            if _sdp_attempt < _SDP_CONNECT_ATTEMPTS:
                logger.warning(
                    "up: Network1 did not appear on attempt %d — waiting %ds then re-connecting to retrigger SDP",
                    _sdp_attempt, _SDP_RETRY_DELAY_S,
                )
                time.sleep(_SDP_RETRY_DELAY_S)
        if not _network1_ready:
            raise RuntimeError(
                f"up: org.bluez.Network1 never appeared for {bt_mac} after "
                f"{_SDP_CONNECT_ATTEMPTS} attempt(s) — "
                f"ensure BT tethering is active on the phone before pairing, then try again"
            )

        # Connect to phone's BT tethering NAP using the BlueZ Network1 D-Bus API.
        # Network1.Connect("nap") initiates a PANU session to the phone's NAP and
        # returns the bnep interface name BlueZ created (e.g. "bnep0").
        # Retry up to _NETWORK1_CONNECT_RETRIES times. Two distinct failure modes:
        #   - Fast failure (I/O error): NAP ready in SDP but not accepting yet → 2s delay
        #   - Stuck call (NoReply/InProgress): BlueZ internal op still running from a
        #     previous hung attempt → Disconnect() to cancel it, then 15s delay to settle
        _last_connect_exc: Exception | None = None
        for _connect_attempt in range(1, _NETWORK1_CONNECT_RETRIES + 1):
            try:
                _iface = _network1_connect(bt_mac)
                _last_connect_exc = None
                break
            except dbus.DBusException as exc:
                _last_connect_exc = exc
                _exc_name = exc.get_dbus_name() if hasattr(exc, "get_dbus_name") else ""
                logger.warning(
                    "up: Network1.Connect(nap) failed for %s (attempt %d/%d): %s",
                    bt_mac, _connect_attempt, _NETWORK1_CONNECT_RETRIES, exc,
                )
                if _connect_attempt < _NETWORK1_CONNECT_RETRIES:
                    _stuck = "InProgress" in _exc_name or "NoReply" in _exc_name
                    if _stuck:
                        try:
                            _bluez_network(bt_mac).Disconnect()
                        except Exception:
                            pass
                        time.sleep(_NETWORK1_CONNECT_INPROGRESS_DELAY_S)
                    else:
                        time.sleep(_NETWORK1_CONNECT_RETRY_DELAY_S)
        if _last_connect_exc is not None:
            raise RuntimeError(
                f"up: BlueZ Network1.Connect(nap) failed for {bt_mac} "
                f"after {_NETWORK1_CONNECT_RETRIES} attempt(s): {_last_connect_exc}"
            ) from _last_connect_exc
        _pan_connected = True
        logger.info("up: BT PAN connected on %s — requesting DHCP lease from phone", _iface)

        run(["ip", "link", "set", _iface, "up"],
            check=True, timeout=_IP_CMD_TIMEOUT, stdout=DEVNULL, stderr=DEVNULL, env=_LC_ENV)
        # dhcpcd -1: one-shot DHCP — triggers Android to initialise its own BT-PAN
        # IP (192.168.44.1) and assigns the Pi an address in the same subnet.
        # Without this exchange the phone never sets up its side and ARP fails.
        run(["dhcpcd", "-1", _iface],
            check=True, timeout=_DHCPCD_CMD_TIMEOUT, stdout=DEVNULL, stderr=DEVNULL, env=_LC_ENV)
        _ip_result = run(["ip", "-4", "addr", "show", _iface],
                         capture_output=True, text=True, encoding=TEXT_ENCODING,
                         timeout=_IP_CMD_TIMEOUT, env=_LC_ENV)
        _assigned_ip = ""
        for _line in _ip_result.stdout.splitlines():
            if _line.strip().startswith("inet "):
                _assigned_ip = _line.strip().split()[1]
                break

        if not _iptables_open(_iface, cfg.ssh_port):
            logger.error(
                "up: FAILED to open SSH firewall rule for %s — tearing back down (fail safe)",
                _iface,
            )
            _explicit_teardown = True
            cmd_down(cfg, bt_mac, restart_ble=False)
            _die(f"SSH firewall rule failed for {bt_mac} — torn back down")
        _iptables_ssh_rule_added = True
        if _iptables_open(_iface, cfg.decoder_web_port):
            _iptables_decoder_rule_added = True
        else:
            logger.warning(
                "up: failed to open decoder web UI port %d on %s — SSH still up",
                cfg.decoder_web_port, _iface,
            )

        # Stop BLE service BEFORE writing the state file.
        # Decouple stop from this process's cgroup — systemd-run --no-block avoids cgroup deadlock.
        # UNVERIFIED: cgroup isolation behavior must be tested on the real Pi.
        try:
            result = run(["systemd-run", "--no-block", "--quiet", "--collect",
                          _SYSTEMCTL, "stop", cfg.ble_service],
                         stdout=DEVNULL, stderr=DEVNULL, timeout=_SYSTEMD_RUN_TIMEOUT)
            if result.returncode == 0:
                _ble_stopped = True
            else:
                logger.error(
                    "up: systemd-run stop %s returned exit %d", cfg.ble_service, result.returncode,
                )
        except TimeoutExpired:
            logger.error("up: systemd-run stop %s timed out — stop dispatch may have failed", cfg.ble_service)
        except OSError:
            logger.error("up: could not launch systemd-run to stop %s — BLE service still running", cfg.ble_service)

        _write_state_atomically(sf,
            f"{_KEY_ADDR}{_STATE_KV_SEP}{bt_mac}\n"
            f"{_KEY_IFACE}{_STATE_KV_SEP}{_iface}\n")

        logger.info(
            "up: PAN connected to %s (ble_addr=%s, iface '%s', ip %s) — SSH opened on %s, BLE stopped",
            bt_mac, addr, _iface, _assigned_ip or "(dhcp-unknown)", _iface,
        )

    except BaseException:
        if not _explicit_teardown:
            _bt(cfg, "discoverable", "off", ignore_errors=True)
            _bt(cfg, "pairable",     "off", ignore_errors=True)
            if _pan_connected and _iface:
                try:
                    _bluez_network(bt_mac).Disconnect()
                except Exception:
                    pass
                try:
                    run(["ip", "link", "delete", _iface], check=False,
                        timeout=_IP_CMD_TIMEOUT, stdout=DEVNULL, stderr=DEVNULL, env=_LC_ENV)
                except Exception:
                    pass
            if _bt_trusted and bt_mac:
                _bt(cfg, "untrust", bt_mac, ignore_errors=True)
            if _bt_paired and bt_mac:
                _bt(cfg, "remove", bt_mac, ignore_errors=True)
            if _iface:
                if _iptables_ssh_rule_added:
                    _iptables_close(_iface, cfg.ssh_port)
                if _iptables_decoder_rule_added:
                    _iptables_close(_iface, cfg.decoder_web_port)
            if _ble_stopped:
                try:
                    run(["systemd-run", "--no-block", "--quiet", "--collect",
                         _SYSTEMCTL, "start", cfg.ble_service],
                        stdout=DEVNULL, stderr=DEVNULL, timeout=_SYSTEMD_RUN_TIMEOUT)
                except Exception:
                    logger.error(
                        "up: cleanup: failed to restart %s after cmd_up failure — "
                        "device may be unreachable until manually restarted", cfg.ble_service,
                    )
        raise


def cmd_down(cfg: Config, addr: str, *, restart_ble: bool = True) -> None:
    logger.info("down: tearing down PAN for %s", addr)
    sf = _state_file(cfg)

    iface = ""
    if _read_state_value(_KEY_ADDR, sf) == addr:
        iface = _read_state_value(_KEY_IFACE, sf)
    if not iface:
        # Fallback: scan for any bnep interface
        try:
            for entry in sorted(Path("/sys/class/net").iterdir()):
                if entry.name.startswith("bnep"):
                    iface = entry.name
                    break
        except Exception:
            pass

    if iface:
        _iptables_close(iface, cfg.ssh_port)
        _iptables_close(iface, cfg.decoder_web_port)
    else:
        logger.warning(
            "down: could not determine interface for %s — "
            "check 'iptables -L INPUT -n -v' manually for a leftover SSH-allow rule", addr,
        )

    # Disconnect PANU via BlueZ Network1 and remove the bnep interface.
    try:
        _bluez_network(addr).Disconnect()
    except Exception:
        pass
    if iface:
        try:
            run(["ip", "link", "delete", iface], check=False,
                timeout=_IP_CMD_TIMEOUT, stdout=DEVNULL, stderr=DEVNULL, env=_LC_ENV)
        except Exception:
            pass

    _bt(cfg, "disconnect", addr, ignore_errors=True)
    _bt(cfg, "untrust",    addr, ignore_errors=True)
    _bt(cfg, "remove",     addr, ignore_errors=True)
    _bt(cfg, "discoverable", "off", ignore_errors=True)
    _bt(cfg, "pairable",     "off", ignore_errors=True)

    if _read_state_value(_KEY_ADDR, sf) == addr:
        try:
            sf.unlink()
        except OSError:
            pass

    # Decouple start from this process's cgroup — systemd-run --no-block avoids cgroup deadlock.
    # UNVERIFIED: cgroup isolation behavior must be tested on the real Pi.
    if restart_ble:
        try:
            result = run(["systemd-run", "--no-block", "--quiet", "--collect",
                          _SYSTEMCTL, "start", cfg.ble_service],
                         stdout=DEVNULL, stderr=DEVNULL, timeout=_SYSTEMD_RUN_TIMEOUT)
            if result.returncode != 0:
                logger.error(
                    "down: systemd-run start %s returned exit %d", cfg.ble_service, result.returncode,
                )
        except TimeoutExpired:
            logger.error("down: systemd-run start %s timed out — BLE service may not have restarted", cfg.ble_service)
        except Exception:
            logger.error("down: failed to restart BLE service — it may need manual restart", exc_info=True)

    _firewall_status = f"SSH rule removed on {iface}" if iface else "SSH rule status unknown — check iptables"
    logger.info(
        "down: torn down %s (pairing forgotten, %s%s)",
        addr, _firewall_status, ", BLE restarted" if restart_ble else "",
    )


def cmd_logout(cfg: Config) -> None:
    sf   = _state_file(cfg)
    addr = _read_state_value(_KEY_ADDR, sf)
    if not addr:
        logger.info("logout: no active session — nothing to do")
        return
    cmd_down(cfg, addr)
