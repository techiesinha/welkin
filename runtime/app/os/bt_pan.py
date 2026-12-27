#!/usr/bin/python3
"""
bt_pan.py — classic Bluetooth PAN management (up / down / logout).

Sudoers-restricted helper that brings classic BT PAN networking up or
down.  Called by:
  up/down  — ble-gatt-service.py (after PAM auth and role check, Rule 7)
  logout   — session-teardown.sh (PAM close), NM dispatcher, BLE disconnect,
             BLE service ExecStartPre

Makes no authentication decision of its own (Rule 2).
Session state (addr/conn/iface) is written to pan-state on 'up' and
deleted on 'down' — shared with the NM dispatcher hook.

BLE/classic-BT are mutually exclusive: 'up' stops the BLE service so
nobody reaches the BLE auth gate while classic BT is active; 'down'
restarts it.

Usage (must run as root):
  python3 bt_pan.py up     <phone-bt-address>
  python3 bt_pan.py down   <phone-bt-address>
  python3 bt_pan.py logout
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from subprocess import run, DEVNULL, CalledProcessError, TimeoutExpired

# Allow `from app.readers.config import ...` when invoked as root via sudo,
# where the calling context may not have runtime/ in sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.readers.config import Config, load as load_config  # noqa: E402
from app.constants import TEXT_ENCODING, MAC_RE                   # noqa: E402

# ---- script identity ----
_SCRIPT_NAME = "bt-pan"

# ---- full path to systemctl (required by systemd-run; not PATH-resolved) ----
_SYSTEMCTL = "/bin/systemctl"

# ---- timeouts ----
_SYSTEMD_RUN_TIMEOUT = 10  # seconds; systemd-run itself returns quickly (--no-block), but D-Bus can hang

# ---- locale env override ----
# Forces deterministic CLI output from bluetoothctl and nmcli regardless of
# the calling process's locale — required for predictable stdout parsing.
_LC_ENV: dict[str, str] = {**os.environ, "LC_ALL": "C.UTF-8"}

# ---- session state file keys ----
_KEY_ADDR  = "addr"
_KEY_CONN  = "conn"
_KEY_IFACE = "iface"

# Module-level logger; _setup_logging() adds the FileHandler after cfg is loaded.
logger = logging.getLogger("welkin.bt-pan")
logger.propagate = False
logger.setLevel(logging.INFO)


def _setup_logging(cfg: Config) -> None:
    cfg.security_log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(cfg.security_log, encoding=TEXT_ENCODING)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt=cfg.log_timestamp_fmt,
    )
    fmt.converter = time.gmtime  # type: ignore[assignment]
    handler.setFormatter(fmt)
    logger.addHandler(handler)


def _die(msg: str) -> None:
    logger.error("%s: %s", _SCRIPT_NAME, msg)
    sys.exit(1)


def _require_root() -> None:
    if os.getuid() != 0:
        _die("must be run as root")


def _validate_mac(addr: str) -> None:
    if not MAC_RE.match(addr):
        _die(f"invalid address '{addr}' (expected AA:BB:CC:DD:EE:FF)")


def _conn_name(prefix: str, addr: str) -> str:
    return f"{prefix}-{addr.replace(':', '')}"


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


def _nmcli(cfg: Config, *args: str, timeout: int | None = None,
           check: bool = True, ignore_errors: bool = False) -> str:
    """Run an nmcli command. Returns stdout text. ignore_errors suppresses
    exceptions and returns empty string on failure."""
    t = timeout if timeout is not None else cfg.nmcli_down_timeout
    try:
        result = run(["nmcli", *args], timeout=t, check=check,
                     capture_output=True, text=True, encoding=TEXT_ENCODING,
                     env=_LC_ENV)
        return result.stdout
    except (CalledProcessError, TimeoutExpired, FileNotFoundError):
        if ignore_errors:
            return ""
        raise


def _lookup_iface(cfg: Config, conn: str) -> str:
    """Return the network interface bound to an nmcli connection, or ''."""
    output = _nmcli(cfg, "-g", "GENERAL.DEVICES", "connection", "show", conn,
                    timeout=cfg.nmcli_down_timeout, ignore_errors=True)
    return output.splitlines()[0].strip() if output.strip() else ""


def _state_file(cfg: Config) -> Path:
    return cfg.run_dir / "pan-state"


def _read_state_value(key: str, path: Path) -> str:
    """Read one key=value line from the state file. Returns '' if missing."""
    if not path.is_file():
        return ""
    for line in path.read_text(encoding=TEXT_ENCODING).splitlines():
        k, _, v = line.partition("=")
        if k == key:
            return v
    return ""


def _write_state_atomically(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    try:
        os.write(fd, content.encode(TEXT_ENCODING))
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    finally:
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
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                dev = parts[1].upper()
                if not MAC_RE.match(dev):
                    continue
                if dev != expected_upper:
                    logger.warning(
                        "SECURITY: unexpected device %s paired during pairing window "
                        "(expected only %s) — removing it", dev, expected_upper,
                    )
                    _bt(cfg, "untrust", dev, ignore_errors=True)
                    _bt(cfg, "remove",  dev, ignore_errors=True)
    except Exception:
        logger.warning("_reject_unexpected_pairings: failed to query paired devices", exc_info=True)
        pass


_IPTABLES_TIMEOUT = 5  # seconds; quick OS command, no network involved


def _iptables_open(iface: str, port: int) -> bool:
    try:
        result = run(["iptables", "-I", "INPUT", "1", "-i", iface,
                      "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"],
                     capture_output=True, timeout=_IPTABLES_TIMEOUT)
        return result.returncode == 0
    except Exception:
        return False


def _iptables_close(iface: str, port: int) -> None:
    try:
        run(["iptables", "-D", "INPUT", "-i", iface,
             "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"],
            stdout=DEVNULL, stderr=DEVNULL, timeout=_IPTABLES_TIMEOUT)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_up(cfg: Config, addr: str) -> None:
    conn = _conn_name(cfg.pan_conn_prefix, addr)
    sf   = _state_file(cfg)

    active_addr = _read_state_value(_KEY_ADDR, sf)
    if active_addr and active_addr != addr:
        logger.warning("up: rejected %s — a session is already active (max 1 connection)", addr)
        _die("BT already active for another device — only 1 connection at a time")

    _bt_trusted        = False
    _iptables_rule_added = False
    _iface: str        = ""

    try:
        _bt(cfg, "power", "on")
        _bt(cfg, "discoverable-timeout", str(cfg.bt_discoverable_timeout),
            ignore_errors=True)
        _bt(cfg, "pairable",    "on")
        _bt(cfg, "discoverable", "on")

        try:
            _bt(cfg, "pair", addr, timeout=cfg.bt_pair_timeout)
        except (CalledProcessError, TimeoutExpired):
            logger.warning(
                "up: pair(%s) returned non-zero or timed out "
                "(may already be paired, or awaiting phone confirmation)", addr,
            )

        _bt(cfg, "trust", addr, timeout=cfg.bt_trust_timeout)
        _bt_trusted = True
        _bt(cfg, "connect", addr, timeout=cfg.bt_connect_timeout)

        _bt(cfg, "discoverable", "off")
        _bt(cfg, "pairable",     "off")

        _reject_unexpected_pairings(cfg, addr)

        # ipv4.method manual + a fixed address means the Pi always has the same
        # IP on the BT PAN regardless of the phone's DHCP pool — the admin can
        # SSH to a known address without looking anything up.
        # pan_static_ip must be in the phone's BT PAN subnet:
        #   Android tethering: 192.168.44.0/24  → e.g. 192.168.44.100/24
        #   iOS Personal Hotspot: 172.20.10.0/28 → e.g. 172.20.10.2/28 (only .1-.14 usable)
        # nmcli validates the CIDR notation and rejects invalid values.
        add_out = _nmcli(cfg, "connection", "add", "type", "bluetooth", "ifname", "*",
               "bluetooth.type", "panu", "bluetooth.bdaddr", addr,
               "con-name", conn,
               "ipv4.method", "manual",
               "ipv4.addresses", cfg.pan_static_ip,
               timeout=cfg.nmcli_up_timeout, ignore_errors=True)
        if not add_out.strip():
            logger.warning("up: nmcli connection add returned empty output for %s — connection may already exist, continuing", addr)
        _nmcli(cfg, "connection", "up", conn, timeout=cfg.nmcli_up_timeout)

        _iface = _lookup_iface(cfg, conn)
        if not _iface:
            logger.error(
                "up: FAILED to determine network interface for '%s' — "
                "tearing back down (fail safe: never leave SSH reachable "
                "without a known, lockable interface)", conn,
            )
            cmd_down(cfg, addr)
            _die(f"no PAN interface found for {addr} — torn back down")

        if not _iptables_open(_iface, cfg.ssh_port):
            logger.error(
                "up: FAILED to open SSH firewall rule for %s — tearing back down (fail safe)",
                _iface,
            )
            cmd_down(cfg, addr)
            _die(f"SSH firewall rule failed for {addr} — torn back down")
        _iptables_rule_added = True

        _write_state_atomically(sf,
            f"{_KEY_ADDR}={addr}\n"
            f"{_KEY_CONN}={conn}\n"
            f"{_KEY_IFACE}={_iface}\n")

        # Decouple stop from this process's cgroup — systemd-run --no-block avoids cgroup deadlock.
        # UNVERIFIED: cgroup isolation behavior must be tested on the real Pi.
        try:
            result = run(["systemd-run", "--no-block", "--quiet", "--collect",
                          _SYSTEMCTL, "stop", cfg.ble_service],
                         stdout=DEVNULL, stderr=DEVNULL, timeout=_SYSTEMD_RUN_TIMEOUT)
            if result.returncode != 0:
                logger.error(
                    "up: systemd-run stop %s returned exit %d", cfg.ble_service, result.returncode,
                )
        except TimeoutExpired:
            logger.error("up: systemd-run stop %s timed out — BLE service may still be running", cfg.ble_service)

        logger.info(
            "up: PAN connected to %s (nmcli '%s', iface '%s') — SSH opened on %s, BLE stopped",
            addr, conn, _iface, _iface,
        )

    except BaseException:
        # ERR cleanup — mirror the bash ERR trap.
        _bt(cfg, "discoverable", "off", ignore_errors=True)
        _bt(cfg, "pairable",     "off", ignore_errors=True)
        if _bt_trusted:
            _bt(cfg, "untrust", addr, ignore_errors=True)
            _bt(cfg, "remove",  addr, ignore_errors=True)
        _nmcli(cfg, "connection", "delete", conn, ignore_errors=True)
        if _iptables_rule_added and _iface:
            _iptables_close(_iface, cfg.ssh_port)
        raise


def cmd_down(cfg: Config, addr: str) -> None:
    conn = _conn_name(cfg.pan_conn_prefix, addr)
    sf   = _state_file(cfg)

    iface = ""
    if _read_state_value(_KEY_ADDR, sf) == addr:
        iface = _read_state_value(_KEY_IFACE, sf)
    if not iface:
        iface = _lookup_iface(cfg, conn)

    if iface:
        _iptables_close(iface, cfg.ssh_port)
    else:
        logger.warning(
            "down: could not determine interface for %s — "
            "check 'iptables -L INPUT -n -v' manually for a leftover SSH-allow rule", addr,
        )

    _nmcli(cfg, "connection", "down",   conn,
           timeout=cfg.nmcli_down_timeout, ignore_errors=True)
    _nmcli(cfg, "connection", "delete", conn,
           timeout=cfg.nmcli_down_timeout, ignore_errors=True)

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

    logger.info(
        "down: torn down %s (nmcli '%s' removed, pairing forgotten, SSH rule removed, BLE restarted)",
        addr, conn,
    )


def cmd_logout(cfg: Config) -> None:
    sf   = _state_file(cfg)
    addr = _read_state_value(_KEY_ADDR, sf)
    if not addr:
        logger.info("logout: no active session — nothing to do")
        return
    cmd_down(cfg, addr)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    _require_root()
    cfg = load_config()
    _setup_logging(cfg)

    args = sys.argv[1:]
    if not args:
        _die("usage: {up <addr>|down <addr>|logout}")

    cmd = args[0]

    if cmd == "up":
        if len(args) != 2:
            _die("usage: up <phone-bt-address>")
        _validate_mac(args[1])
        cmd_up(cfg, args[1])

    elif cmd == "down":
        if len(args) != 2:
            _die("usage: down <phone-bt-address>")
        _validate_mac(args[1])
        cmd_down(cfg, args[1])

    elif cmd == "logout":
        if len(args) != 1:
            _die("usage: logout")
        cmd_logout(cfg)

    else:
        _die("usage: {up <addr>|down <addr>|logout}")


if __name__ == "__main__":
    main()
