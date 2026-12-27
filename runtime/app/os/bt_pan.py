#!/usr/bin/python3
"""
bt_pan.py — classic Bluetooth PAN management (up / down / logout).

Sudoers-restricted helper that brings classic BT PAN networking up or
down (RULES.md Rules 8 and 13).  Called by:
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

import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from subprocess import run, DEVNULL, CalledProcessError, TimeoutExpired

# Allow `from app.readers.config import ...` when invoked as root via sudo,
# where the calling context may not have runtime/ in sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.readers.config import Config, load as load_config  # noqa: E402
from app.constants import TEXT_ENCODING                           # noqa: E402

# ---- script identity ----
_SCRIPT_NAME = "bt-pan"

# ---- full path to systemctl (required by systemd-run; not PATH-resolved) ----
_SYSTEMCTL = "/bin/systemctl"

# ---- MAC address validation (classic Bluetooth and BLE) ----
_MAC_RE = re.compile(r'^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$')

# ---- session state file keys ----
_KEY_ADDR  = "addr"
_KEY_CONN  = "conn"
_KEY_IFACE = "iface"

# ---- terminal output messages ----
_MSG_UP   = "Bluetooth networking up"
_MSG_DOWN = "Bluetooth networking down"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _log(cfg: Config, msg: str) -> None:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime(cfg.log_timestamp_fmt)
    log_file = cfg.log_dir / "bt-pan.log"
    with log_file.open("a", encoding=TEXT_ENCODING) as f:
        f.write(f"{stamp} | {msg}\n")


def _die(msg: str) -> None:
    print(f"{_SCRIPT_NAME}: {msg}", file=sys.stderr)
    sys.exit(1)


def _require_root() -> None:
    if os.getuid() != 0:
        _die("must be run as root")


def _validate_mac(addr: str) -> None:
    if not _MAC_RE.match(addr):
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
            stdout=DEVNULL, stderr=DEVNULL, env={**os.environ, "LC_ALL": "C.UTF-8"})
        return True
    except (CalledProcessError, TimeoutExpired):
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
                     env={**os.environ, "LC_ALL": "C.UTF-8"})
        return result.stdout
    except (CalledProcessError, TimeoutExpired):
        if ignore_errors:
            return ""
        raise


def _lookup_iface(cfg: Config, conn: str) -> str:
    """Return the network interface bound to an nmcli connection, or ''."""
    output = _nmcli(cfg, "-g", "GENERAL.DEVICES", "connection", "show", conn,
                    timeout=cfg.nmcli_down_timeout, ignore_errors=True)
    return output.splitlines()[0].strip() if output.strip() else ""


def _state_file(cfg: Config) -> Path:
    return cfg.log_dir / "pan-state"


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
        os.close(fd)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _reject_unexpected_pairings(cfg: Config, expected: str) -> None:
    """Remove any device that paired during the pairing window except expected."""
    try:
        result = run(["bluetoothctl", "devices", "Paired"],
                     timeout=cfg.bt_cmd_timeout, capture_output=True,
                     text=True, encoding=TEXT_ENCODING,
                     env={**os.environ, "LC_ALL": "C.UTF-8"})
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                dev = parts[1]
                if dev and dev != expected:
                    _log(cfg,
                         f"SECURITY: unexpected device {dev} paired during "
                         f"pairing window (expected only {expected}) — removing it")
                    _bt(cfg, "untrust", dev, ignore_errors=True)
                    _bt(cfg, "remove",  dev, ignore_errors=True)
    except (CalledProcessError, TimeoutExpired):
        pass


def _iptables_open(iface: str, port: int) -> bool:
    result = run(["iptables", "-I", "INPUT", "1", "-i", iface,
                  "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"],
                 capture_output=True)
    return result.returncode == 0


def _iptables_close(iface: str, port: int) -> None:
    run(["iptables", "-D", "INPUT", "-i", iface,
         "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"],
        stdout=DEVNULL, stderr=DEVNULL)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_up(cfg: Config, addr: str) -> None:
    conn = _conn_name(cfg.pan_conn_prefix, addr)
    sf   = _state_file(cfg)

    active_addr = _read_state_value(_KEY_ADDR, sf)
    if active_addr and active_addr != addr:
        _log(cfg, f"up: rejected {addr} — a session is already active (max 1 connection)")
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
            _log(cfg, f"up: pair({addr}) returned non-zero or timed out "
                 "(may already be paired, or awaiting phone confirmation)")

        _bt(cfg, "trust", addr, timeout=cfg.bt_trust_timeout)
        _bt_trusted = True
        _bt(cfg, "connect", addr, timeout=cfg.bt_connect_timeout)

        _bt(cfg, "discoverable", "off")
        _bt(cfg, "pairable",     "off")

        _reject_unexpected_pairings(cfg, addr)

        _nmcli(cfg, "connection", "add", "type", "bluetooth", "ifname", "*",
               "bluetooth.type", "panu", "bluetooth.bdaddr", addr,
               "con-name", conn,
               timeout=cfg.nmcli_down_timeout, ignore_errors=True)
        _nmcli(cfg, "connection", "up", conn, timeout=cfg.nmcli_up_timeout)

        _iface = _lookup_iface(cfg, conn)
        if not _iface:
            _log(cfg,
                 f"up: FAILED to determine network interface for '{conn}' — "
                 "tearing back down (fail safe: never leave SSH reachable "
                 "without a known, lockable interface)")
            cmd_down(cfg, addr)
            _die(f"no PAN interface found for {addr} — torn back down")

        if not _iptables_open(_iface, cfg.ssh_port):
            _log(cfg,
                 f"up: FAILED to open SSH firewall rule for {_iface} — "
                 "tearing back down (fail safe)")
            cmd_down(cfg, addr)
            _die(f"SSH firewall rule failed for {addr} — torn back down")
        _iptables_rule_added = True

        _write_state_atomically(sf,
            f"{_KEY_ADDR}={addr}\n"
            f"{_KEY_CONN}={conn}\n"
            f"{_KEY_IFACE}={_iface}\n")

        # Decouple stop from this process's cgroup — see CLAUDE.md Rule 13.
        result = run(["systemd-run", "--no-block", "--quiet", "--collect",
                      _SYSTEMCTL, "stop", cfg.ble_service],
                     stdout=DEVNULL, stderr=DEVNULL)
        if result.returncode != 0:
            _log(cfg, f"up: WARNING — systemd-run stop {cfg.ble_service} returned exit {result.returncode}")

        _log(cfg,
             f"up: PAN connected to {addr} "
             f"(nmcli '{conn}', iface '{_iface}') — "
             f"SSH opened on {_iface}, BLE stopped")
        print(f"{_MSG_UP}: {addr}")

    except Exception:
        # ERR cleanup — mirror the bash ERR trap.
        _bt(cfg, "discoverable", "off", ignore_errors=True)
        _bt(cfg, "pairable",     "off", ignore_errors=True)
        if _bt_trusted:
            _bt(cfg, "untrust", addr, ignore_errors=True)
            _bt(cfg, "remove",  addr, ignore_errors=True)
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
        _log(cfg,
             f"down: could not determine interface for {addr} — "
             "check 'iptables -L INPUT -n -v' manually for a leftover SSH-allow rule")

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

    # Decouple start from this process's cgroup — see CLAUDE.md Rule 13.
    result = run(["systemd-run", "--no-block", "--quiet", "--collect",
                  _SYSTEMCTL, "start", cfg.ble_service],
                 stdout=DEVNULL, stderr=DEVNULL)
    if result.returncode != 0:
        _log(cfg, f"down: WARNING — systemd-run start {cfg.ble_service} returned exit {result.returncode}")

    _log(cfg,
         f"down: torn down {addr} "
         f"(nmcli '{conn}' removed, pairing forgotten, SSH rule removed, BLE restarted)")
    print(f"{_MSG_DOWN}: {addr}")


def cmd_logout(cfg: Config) -> None:
    sf   = _state_file(cfg)
    addr = _read_state_value(_KEY_ADDR, sf)
    if not addr:
        _log(cfg, "logout: no active session — nothing to do")
        return
    cmd_down(cfg, addr)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    _require_root()
    cfg = load_config()

    args = sys.argv[1:]
    if not args:
        print(f"Usage: {_SCRIPT_NAME} {{up <addr>|down <addr>|logout}}", file=sys.stderr)
        sys.exit(1)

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
        print(f"Usage: {_SCRIPT_NAME} {{up <addr>|down <addr>|logout}}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
