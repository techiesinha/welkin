#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# disable-wifi-ethernet.sh
#
# Permanently disables the device's ordinary WiFi/Ethernet networking
# (Rule 9's "temporary network"), leaving Bluetooth — BLE plus the
# PAN connection NetworkManager brings up for bt_pan.py —
# as the only way to reach this device from here on.
#
# Deliberately NOT part of provision.yml's automated run — see that
# playbook's header comment. This command cuts the very network
# carrying whatever SSH session is used to run it, and reversing it
# needs physical access to the device (monitor+keyboard, or re-flashing).
# That makes it a deliberate, unhurried, manual step, not something
# to fold into an unattended playbook run. Run it by hand, AFTER —
# not before — confirming BLE auth and enable-bt-network actually
# work from a real phone.
#
# Registered in the Rule 13 custom script registry as entry 7.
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
It will permanently disable ordinary WiFi/Ethernet networking.
From then on, the ONLY way to reach this device is:
  BLE auth -> enable-bt-network -> Bluetooth PAN -> SSH.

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
  2. Expand a characteristic -> look under Descriptors for the label to identify it
  3. Find 'Authenticate: write user:pass, read OK/FAIL' -> write <ble-account>:<password> (UTF-8)
  4. Find 'Enable SSH: write connect (admin only)' -> write 'connect' (UTF-8)
  5. Close nRF Connect -> open phone Settings -> Bluetooth
  6. Find WELKIN_XXXXX -> tap it -> it pairs automatically (no PIN)
  7. SSH in: ssh <ssh-account>@welkin.local

EOF
sleep 2

# Disable WiFi/Ethernet WITHOUT touching NetworkManager itself —
# nmcli/NetworkManager must keep running, since bt_pan.py
# depends on it to manage the Bluetooth PAN connection afterward.

# WiFi: 'radio wifi off' persists in NM's state across reboots (stored
# in /var/lib/NetworkManager/) for as long as NM's state directory is intact.
nmcli radio wifi off

# Delete WiFi connection profiles so they cannot re-activate if NM's state
# directory is wiped or NM is reinstalled (radio-off alone would not survive that).
#
# NOTE: if this script is running over an active WiFi SSH session,
# `nmcli connection delete` on that profile will drop the session immediately.
# Commands after this point (Ethernet deletion, managed-no hardening) will NOT
# execute in that case — they are fire-and-forget best-effort cleanup.  The
# critical step (radio wifi off, above) already ran, so the WiFi radio is off
# and will not reconnect on reboot even if the profile deletion is incomplete.
nmcli -t -f TYPE,NAME connection show \
    | { grep '^802-11-wireless:' || true; } \
    | sed 's/^802-11-wireless://; s/\\:/:/g' \
    | while IFS= read -r name; do
        nmcli connection delete -- "$name" 2>/dev/null || true
    done

# Remove netplan WiFi configs — on newer Raspberry Pi OS, netplan regenerates
# NM connection profiles from its own YAML files on every boot, which would
# re-create the WiFi profile and re-enable the radio even after the steps above.
# Deleting the netplan YAMLs that define WiFi prevents this. NM keeps its own
# connection store (/etc/NetworkManager/system-connections/) and does not need
# netplan after initial setup is done.
find /etc/netplan/ \( -name "*.yaml" -o -name "*.yml" \) -print0 \
    | xargs -0 grep -l "wifis:" 2>/dev/null \
    | while IFS= read -r f; do
        rm -f "$f"
    done
netplan apply 2>/dev/null || true

# Ethernet: delete every connection profile (not just active ones — inactive
# profiles reconnect on the next reboot if only downed). TYPE is listed first
# so grep can anchor on it without being confused by colons that may appear in
# connection NAMEs. sed strips the TYPE prefix and unescapes any \: sequences
# nmcli emits for literal colons in the name.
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

# Apply and persist the iptables baseline now that the ordinary network is gone.
# This was deliberately deferred from provision.yml: applying DROP there would
# have blocked new SSH connections for the rest of setup. From this point the
# only inbound path is BT PAN, so DROP is both safe and correct.
#
# Rules opened permanently:
#   - Loopback: local inter-process communication
#   - ESTABLISHED/RELATED: return traffic for outbound connections (NTP, DNS, apt)
#   - DHCP client (UDP 68): DHCP offer/ack from the phone's BT hotspot
#
# SSH on the BT PAN interface is opened dynamically by bt_pan.py on each
# session and is never permanently allowed here.
iptables -A INPUT -i lo -j ACCEPT
iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT -p udp --dport 68 -j ACCEPT
iptables -P INPUT DROP
iptables -P FORWARD DROP
netfilter-persistent save

echo "Ordinary networking disabled. This device is reachable only via BLE from here on."
