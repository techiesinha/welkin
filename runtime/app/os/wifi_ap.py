#!/usr/bin/python3
"""
wifi_ap.py — WiFi access point lifecycle manager (up / logout).

Sudoers-restricted entry point that brings up and tears down the device's
WiFi AP using nmcli. The SSID is derived from the hardware serial number
(same derivation as the BLE advertisement name — Rule 11) so the operator
sees the same name in both the BLE scan list and the WiFi network list.

After the AP is brought up, TX power is set via iw to the value in
wifi.access_point.tx_power_dbm (runtime/runtime-config.json). If the regulatory
domain caps the value lower, iw applies the cap silently — the AP stays up.

Called by:
  up     — ble-gatt-service.py (on BLE "connect" write)
           welkin-wifi up
  logout — session-teardown.sh (PAM close on SSH logout)
           welkin-wifi down

Makes no authentication decision of its own (Rule 2).

Usage (must run as root):
  python3 wifi_ap.py up
  python3 wifi_ap.py logout
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

# Allow `from app.*` and `from common.*` imports when invoked as root via sudo.
_runtime_root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_runtime_root))
sys.path.insert(0, str(_runtime_root.parent))

from app.readers.config import Config, load as load_config   # noqa: E402
from app.constants import (                                    # noqa: E402
    TEXT_ENCODING,
    WIFI_AP_CMD_UP, WIFI_AP_CMD_LOGOUT,
    HASH_ROUNDS, SUFFIX_LENGTH,
)
from common.locale.locale_en import (                          # noqa: E402
    WIFI_AP_USAGE, WIFI_AP_USAGE_LOGOUT,
    ERR_ROOT_REQUIRED,
)

_SERIAL_PATH = Path("/sys/firmware/devicetree/base/serial-number")

# Well-known ports needed for WiFi AP operation (DHCP server + DNS resolver used
# by dnsmasq, which NetworkManager starts automatically with nmcli hotspot mode).
_DHCP_SERVER_PORT: int = 67   # UDP — devices request an IP address from the Pi
_DNS_PORT:         int = 53   # UDP/TCP — devices resolve hostnames via dnsmasq

# Conversion factor: iw uses milli-dBm (mBm); config stores dBm.
_DBM_TO_MBM: int = 100

logger = logging.getLogger("welkin.wifi_ap")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _die(msg: str) -> None:
    print(msg, file=sys.stderr)
    sys.exit(1)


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
    logger.setLevel(logging.DEBUG)


def _require_root() -> None:
    if os.getuid() != 0:
        _die(ERR_ROOT_REQUIRED)


def _derive_ssid(app_name: str) -> str:
    """Derive the WiFi SSID from the Pi hardware serial number (Rule 11)."""
    try:
        serial = _SERIAL_PATH.read_bytes().rstrip(b"\x00").strip()
    except OSError:
        serial = b"unknown"
    digest = serial
    for _ in range(HASH_ROUNDS):
        digest = hashlib.sha256(digest).digest()
    suffix = base64.b32encode(digest).decode("ascii")[-SUFFIX_LENGTH:]
    return f"{app_name.upper()}_{suffix}"


def _nmcli(args: list[str], *, timeout: int, ignore_errors: bool = False, sensitive: bool = False) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["nmcli"] + args,
        capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode != 0 and not ignore_errors:
        display = "<args redacted>" if sensitive else " ".join(args)
        logger.error("nmcli %s failed (rc=%d): %s", display, result.returncode, result.stderr.strip())
    return result


_IPTABLES_TIMEOUT_S: int = 5

def _iptables(args: list[str], *, ignore_errors: bool = False) -> None:
    result = subprocess.run(["iptables"] + args, capture_output=True, text=True, timeout=_IPTABLES_TIMEOUT_S)
    if result.returncode != 0 and not ignore_errors:
        logger.warning("iptables %s failed: %s", " ".join(args), result.stderr.strip())


def _iptables_open(cfg: Config) -> None:
    """Open the ports required while the WiFi AP is active.

    DHCP (UDP 67) and DNS (UDP/TCP 53) are needed so that devices connecting to
    the hotspot can obtain an IP address and resolve names via dnsmasq.
    SSH and decoder web port are the operator-facing services.
    All other traffic is blocked by the iptables INPUT DROP policy set at
    provisioning time — no explicit per-interface DROP rule needed here.
    """
    iface = cfg.wifi_ap_interface
    _iptables(["-I", "INPUT", "-i", iface, "-p", "udp", "--dport", str(_DHCP_SERVER_PORT),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-I", "INPUT", "-i", iface, "-p", "udp", "--dport", str(_DNS_PORT),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-I", "INPUT", "-i", iface, "-p", "tcp", "--dport", str(_DNS_PORT),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-I", "INPUT", "-i", iface, "-p", "tcp", "--dport", str(cfg.ssh_port),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-I", "INPUT", "-i", iface, "-p", "tcp", "--dport", str(cfg.decoder_web_port),
               "-j", "ACCEPT"], ignore_errors=True)


def _iptables_close(cfg: Config) -> None:
    iface = cfg.wifi_ap_interface
    _iptables(["-D", "INPUT", "-i", iface, "-p", "tcp", "--dport", str(cfg.decoder_web_port),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-D", "INPUT", "-i", iface, "-p", "tcp", "--dport", str(cfg.ssh_port),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-D", "INPUT", "-i", iface, "-p", "tcp", "--dport", str(_DNS_PORT),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-D", "INPUT", "-i", iface, "-p", "udp", "--dport", str(_DNS_PORT),
               "-j", "ACCEPT"], ignore_errors=True)
    _iptables(["-D", "INPUT", "-i", iface, "-p", "udp", "--dport", str(_DHCP_SERVER_PORT),
               "-j", "ACCEPT"], ignore_errors=True)


_IW_TIMEOUT_S: int = 5


def _set_tx_power(cfg: Config) -> None:
    """Set WiFi TX power via iw after the AP is up.

    Uses mBm (milli-dBm): tx_power_dbm * 100.
    If the regulatory domain caps the value lower, iw applies the cap silently.
    A failure here is logged as a warning — the AP is still up and usable.
    """
    mbm = cfg.wifi_ap_tx_power_dbm * _DBM_TO_MBM
    try:
        result = subprocess.run(
            ["iw", "dev", cfg.wifi_ap_interface, "set", "txpower", "fixed", str(mbm)],
            capture_output=True, text=True, timeout=_IW_TIMEOUT_S,
        )
    except FileNotFoundError:
        logger.warning(
            "tx_power: iw not found — cannot set TX power to %d dBm; "
            "install iw or ignore if regulatory default is acceptable",
            cfg.wifi_ap_tx_power_dbm,
        )
        return
    if result.returncode != 0:
        logger.warning(
            "tx_power: iw set txpower fixed %d mBm failed (rc=%d): %s — "
            "AP is still up; regulatory limit may be lower than configured %d dBm",
            mbm, result.returncode, result.stderr.strip(), cfg.wifi_ap_tx_power_dbm,
        )
    else:
        logger.info("tx_power: set to %d dBm (%d mBm) on %s", cfg.wifi_ap_tx_power_dbm, mbm, cfg.wifi_ap_interface)


def _connection_exists(conn_name: str) -> bool:
    result = subprocess.run(
        ["nmcli", "-t", "-f", "NAME", "connection", "show", conn_name],
        capture_output=True, text=True, timeout=5,
    )
    return result.returncode == 0


def _connection_active(conn_name: str) -> bool:
    result = subprocess.run(
        ["nmcli", "-t", "-f", "NAME,STATE", "connection", "show", "--active"],
        capture_output=True, text=True, timeout=5,
    )
    return any(
        line.split(":")[0] == conn_name and "activated" in line
        for line in result.stdout.splitlines()
    )


# ---------------------------------------------------------------------------
# Subcommand implementations
# ---------------------------------------------------------------------------

def cmd_up(cfg: Config) -> None:
    """Bring up the WiFi AP. Idempotent: activates existing profile if present."""
    ssid = _derive_ssid(cfg.app_name)

    if _connection_active(cfg.wifi_ap_conn_name):
        logger.info("wifi-ap up: already active (ssid=%s) — no-op", ssid)
        return

    if _connection_exists(cfg.wifi_ap_conn_name):
        result = _nmcli(
            ["connection", "up", cfg.wifi_ap_conn_name],
            timeout=cfg.wifi_ap_up_timeout,
        )
        if result.returncode == 0:
            logger.info("wifi-ap up: activated existing profile '%s' (ssid=%s)", cfg.wifi_ap_conn_name, ssid)
            _iptables_open(cfg)
            _set_tx_power(cfg)
            return
        logger.warning("wifi-ap up: existing profile failed to activate, recreating")

    result = _nmcli(
        ["device", "wifi", "hotspot",
         "ifname", cfg.wifi_ap_interface,
         "ssid", ssid,
         "password", cfg.wifi_ap_psk,
         "con-name", cfg.wifi_ap_conn_name],
        timeout=cfg.wifi_ap_up_timeout,
        sensitive=True,
    )
    if result.returncode != 0:
        logger.error("wifi-ap up: nmcli hotspot failed: %s", result.stderr.strip())
        sys.exit(1)

    logger.info("wifi-ap up: hotspot created (ssid=%s)", ssid)
    _iptables_open(cfg)
    _set_tx_power(cfg)


def cmd_logout(cfg: Config) -> None:
    """Tear down the WiFi AP. Idempotent: succeeds even if already down."""
    _iptables_close(cfg)
    result = _nmcli(
        ["connection", "down", cfg.wifi_ap_conn_name],
        timeout=cfg.wifi_ap_down_timeout,
        ignore_errors=True,
    )
    if result.returncode == 0:
        logger.info("wifi-ap logout: hotspot down")
    else:
        logger.debug("wifi-ap logout: connection already inactive or not found")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    _require_root()
    cfg = load_config()
    _setup_logging(cfg)

    args = sys.argv[1:]
    if not args:
        _die(WIFI_AP_USAGE)

    cmd = args[0]

    if cmd == WIFI_AP_CMD_UP:
        if len(args) != 1:
            _die(WIFI_AP_USAGE)
        try:
            cmd_up(cfg)
        except Exception as exc:
            logger.error("up: failed — %s", exc)
            sys.exit(1)

    elif cmd == WIFI_AP_CMD_LOGOUT:
        if len(args) != 1:
            _die(WIFI_AP_USAGE_LOGOUT)
        cmd_logout(cfg)

    else:
        _die(WIFI_AP_USAGE)


if __name__ == "__main__":
    main()
