"""
network.py — network state reads.

Covers IPv4 addresses (sysfs + ioctl), WiFi AP interface detection, internet
reachability, mDNS hostname, and BLE connected devices (bluetoothctl).
Returns raw values only — no formatting, no interpretation.
"""

from __future__ import annotations

import fcntl
import logging
import socket
import struct
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

_NET_IFACES_PATH        = Path("/sys/class/net")
_SIOCGIFADDR            = 0x8915          # ioctl request code: get IPv4 address
_IFACE_NAME_MAX_LEN     = 15              # kernel truncates ifreq.ifr_name at 15 chars
_IFACE_PACK_SIZE        = 256             # ifreq struct buffer size
_IFACE_IP_OFFSET        = 20             # byte offset of sin_addr in sockaddr_in within ifreq
_IFACE_IP_LEN           = 4              # IPv4 address is 4 bytes
_WIFI_AP_IFACE_PREFIX   = "wlan"         # WiFi AP interface (wlan0)
_LOOPBACK_IFACE         = "lo"

_INTERNET_CHECK_HOST    = "8.8.8.8"
_INTERNET_CHECK_PORT    = 53
_INTERNET_CHECK_TIMEOUT_S = 1            # short timeout — device is normally offline

_BLUETOOTHCTL_TIMEOUT_S = 5
_IW_TIMEOUT_S           = 5


def read_network_interfaces() -> list[tuple[str, str]]:
    """Return [(interface_name, ipv4_address)] for all non-loopback interfaces with an IP."""
    results: list[tuple[str, str]] = []
    try:
        ifaces = sorted(p.name for p in _NET_IFACES_PATH.iterdir() if p.is_dir())
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for iface in ifaces:
                if iface == _LOOPBACK_IFACE:
                    continue
                try:
                    ip_bytes = fcntl.ioctl(
                        sock.fileno(),
                        _SIOCGIFADDR,
                        struct.pack(f"{_IFACE_PACK_SIZE}s", iface.encode()[:_IFACE_NAME_MAX_LEN]),
                    )[_IFACE_IP_OFFSET : _IFACE_IP_OFFSET + _IFACE_IP_LEN]
                    results.append((iface, socket.inet_ntoa(ip_bytes)))
                except OSError:
                    pass
        finally:
            sock.close()
    except Exception:
        logger.warning("read_network_interfaces: failed", exc_info=True)
    return results


def read_wifi_ap_ip() -> str | None:
    """Return the IPv4 address of the active WiFi AP (wlan*) interface, or None."""
    for iface, ip in read_network_interfaces():
        if iface.startswith(_WIFI_AP_IFACE_PREFIX):
            return ip
    return None


def check_internet_reachable() -> bool:
    """Return True if a TCP connection to the internet check host succeeds."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(_INTERNET_CHECK_TIMEOUT_S)
        try:
            sock.connect((_INTERNET_CHECK_HOST, _INTERNET_CHECK_PORT))
            return True
        finally:
            sock.close()
    except Exception:
        return False


def read_mdns_name() -> str:
    """Return this device's mDNS hostname (hostname.local)."""
    try:
        return socket.gethostname() + ".local"
    except Exception:
        logger.warning("read_mdns_name: failed", exc_info=True)
        return "unknown.local"


def read_wifi_client_count(interface: str) -> int:
    """Return the number of stations currently associated with the WiFi AP.

    Uses `iw dev <interface> station dump`. Returns 0 if the AP is down
    or iw is unavailable — a down AP has zero clients, so this is correct.
    """
    try:
        result = subprocess.run(
            ["iw", "dev", interface, "station", "dump"],
            capture_output=True, text=True, timeout=_IW_TIMEOUT_S,
        )
        if result.returncode != 0:
            return 0
        return sum(1 for line in result.stdout.splitlines() if line.startswith("Station "))
    except FileNotFoundError:
        return 0
    except Exception:
        logger.warning("read_wifi_client_count: failed for interface=%s", interface, exc_info=True)
        return 0


def read_ble_connected_devices() -> list[str]:
    """Return MAC addresses of all currently connected BLE devices.

    Uses bluetoothctl non-interactively. Returns [] if bluetoothctl is
    unavailable or fails.
    """
    try:
        result = subprocess.run(
            ["bluetoothctl", "--", "devices", "Connected"],
            capture_output=True, text=True, timeout=_BLUETOOTHCTL_TIMEOUT_S,
        )
        devices: list[str] = []
        for line in result.stdout.splitlines():
            # Output format: "Device AA:BB:CC:DD:EE:FF Name"
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "Device":
                devices.append(parts[1])
        return devices
    except FileNotFoundError:
        return []   # bluetoothctl not installed
    except Exception:
        logger.warning("read_ble_connected_devices: failed", exc_info=True)
        return []
