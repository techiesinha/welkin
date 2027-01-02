#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# disable-wifi-ethernet.sh
#
# Permanently disables WiFi client connections and Ethernet on this device,
# leaving the WiFi radio available only for the device's own WiFi access point
# (brought up by wifi_ap.py when the operator writes "connect" over BLE).
#
# The WiFi radio itself is NOT turned off — it is needed for the WiFi AP.
# Only client connection profiles and Ethernet are disabled here.
#
# Deliberately NOT part of provision.yml's automated run — see that
# playbook's header comment. This command cuts the very network
# carrying whatever SSH session is used to run it, and reversing it
# needs physical access to the device (monitor+keyboard, or re-flashing).
# That makes it a deliberate, unhurried, manual step, not something
# to fold into an unattended playbook run. Run it by hand, AFTER —
# not before — confirming BLE and WiFi AP access actually work.
#
# Registered in the Rule 13 custom script registry as entry 11.
# Unlike the runtime and setup/script entries, this never gets copied to the
# permanent on-device install path (/opt/welkin/setup/script) — it runs once,
# from the repo checkout, during provisioning, and has no further purpose afterward.
#
# Must be run as root.

set -euo pipefail
export LC_ALL=C.UTF-8

if [[ "$EUID" -ne 0 ]]; then
    echo "disable-wifi-ethernet: must be run as root" >&2
    exit 1
fi

cat <<'EOF'
WARNING: this step is irreversible without physical access to the device.
It will permanently disable ordinary WiFi client and Ethernet networking.
From then on, the ONLY way to reach this device is:
  Connect over BLE -> write 'connect' to the WiFi AP characteristic
  -> join the device's WiFi AP -> SSH in.

The WiFi radio itself stays on (it is used for the device's own WiFi AP).

Reverse it only by plugging in a monitor and keyboard, or re-flashing the SD card.
EOF
read -r -p "Cut ordinary networking now? Type 'yes' to proceed, anything else to abort: " confirm
if [[ "$confirm" != "yes" ]]; then
    echo "Aborted. Nothing changed."
    exit 0
fi

cat <<'EOF'

Cutting ordinary networking now. Your SSH session will disconnect — that is normal.

To reconnect after this:
  1. Open nRF Connect -> connect to WELKIN_XXXXX
  2. Find the 'WiFi AP: write connect to enable' characteristic
  3. Write 'connect' (UTF-8) to it
  4. Open phone Settings -> WiFi -> join WELKIN_XXXXX network
  5. SSH in: ssh <admin-account>@<ip-shown-in-ble-read>

EOF
sleep 2

# Disable WiFi/Ethernet WITHOUT touching NetworkManager itself —
# nmcli/NetworkManager must keep running, since wifi_ap.py depends on it
# to manage the WiFi hotspot connection.

# Delete WiFi client connection profiles. The hotspot profile (created later
# by wifi_ap.py) is separate and is not affected by this cleanup.
# 'radio wifi off' is deliberately NOT run here — we keep the radio on for
# the hotspot. Only the client profiles are removed.
#
# NOTE: if this script is running over an active WiFi SSH session,
# `nmcli connection delete` on that profile will drop the session immediately.
# Commands after this point (Ethernet deletion, managed-no hardening) will NOT
# execute in that case — they are fire-and-forget best-effort cleanup.
nmcli -t -f TYPE,NAME connection show \
    | { grep '^802-11-wireless:' || true; } \
    | sed 's/^802-11-wireless://; s/\\:/:/g' \
    | while IFS= read -r name; do
        nmcli connection delete -- "$name" 2>/dev/null || true
    done

# Remove netplan WiFi configs — on newer Raspberry Pi OS, netplan regenerates
# NM connection profiles from its own YAML files on every boot, which would
# re-create WiFi client profiles. Deleting the netplan YAMLs prevents this.
# NM keeps its own connection store (/etc/NetworkManager/system-connections/)
# and does not need netplan after initial setup is done.
find /etc/netplan/ \( -name "*.yaml" -o -name "*.yml" \) -print0 \
    | xargs -0 grep -l "wifis:" 2>/dev/null \
    | while IFS= read -r f; do
        rm -f "$f"
    done
netplan apply 2>/dev/null || true

# Ethernet: delete every connection profile (not just active ones — inactive
# profiles reconnect on the next reboot if only downed).
nmcli -t -f TYPE,NAME connection show \
    | { grep '^802-3-ethernet:' || true; } \
    | sed 's/^802-3-ethernet://; s/\\:/:/g' \
    | while IFS= read -r name; do
        err=$(nmcli connection delete -- "$name" 2>&1) \
            || echo "disable-wifi-ethernet: warning: could not delete Ethernet profile '$name': ${err:-unknown error} — it may reconnect on reboot if not marked unmanaged below" >&2
    done
# { grep ... || true; } prevents set -e from exiting when grep finds no ethernet
# profiles (exit 1 from grep = no matches, not an error in this context).

# Mark every wired device as NM-unmanaged so NetworkManager does not
# auto-generate a new Ethernet profile if a cable is plugged in later.
nmcli -t -f TYPE,DEVICE device status \
    | { grep '^ethernet:' || true; } \
    | sed 's/^ethernet://' \
    | while IFS= read -r dev; do
        nmcli device set -- "$dev" managed no 2>/dev/null || true
    done

# Apply and persist the iptables baseline now that ordinary client networking is gone.
# This was deliberately deferred from provision.yml: applying DROP there would
# have blocked new SSH connections for the rest of setup.
#
# Rules opened permanently:
#   - Loopback: local inter-process communication
#   - ESTABLISHED/RELATED: return traffic for outbound connections
#
# WiFi AP access (DHCP, DNS, SSH, decoder web port) is opened dynamically by
# wifi_ap.py on each session and is never permanently allowed here.
iptables -A INPUT -i lo -j ACCEPT
iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -P INPUT DROP
iptables -P FORWARD DROP
netfilter-persistent save

echo "Ordinary networking disabled. This device is reachable only via WiFi AP from here on."
