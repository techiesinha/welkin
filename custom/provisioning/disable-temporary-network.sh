#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# disable-temporary-network.sh
#
# Permanently disables the device's ordinary WiFi/Ethernet networking
# (Rule 9's "temporary network"), leaving Bluetooth — BLE plus the
# PAN connection NetworkManager brings up for enable-bt-network.sh —
# as the only way to reach this device from here on.
#
# Deliberately NOT part of site.yml's automated run — see that
# playbook's header comment. This command cuts the very network
# carrying whatever SSH session is used to run it, and reversing it
# needs physical access to the device (monitor+keyboard, or re-flashing).
# That makes it a deliberate, unhurried, manual step, not something
# to fold into an unattended playbook run. Run it by hand, AFTER —
# not before — confirming BLE auth and enable-bt-network actually
# work from a real phone.
#
# Not part of the Rule 13 custom script registry: unlike those four,
# this never gets copied to the permanent on-device install path
# (/opt/welkin/custom/script) — it runs once, from the repo checkout,
# during provisioning, and has no further purpose afterward.
#
# Must be run as root.

set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "disable-temporary-network: must be run as root" >&2
    exit 1
fi

cat <<'EOF'
This will permanently disable ordinary WiFi/Ethernet networking.
From then on, the ONLY way to reach this device is:
  BLE auth -> enable-bt-network -> Bluetooth PAN (Rule 8).

Have you already confirmed, from a real phone, that BLE auth and
enable-bt-network both actually work?
EOF
read -r -p "Type 'yes' to proceed, anything else to abort: " confirm
if [[ "$confirm" != "yes" ]]; then
    echo "Aborted. Nothing changed."
    exit 1
fi

# Disable WiFi/Ethernet radios WITHOUT touching NetworkManager itself
# — nmcli/NetworkManager must keep running, since enable-bt-network.sh
# depends on it to manage the Bluetooth PAN connection afterward.
nmcli radio wifi off

# Bring down any active wired profiles too (disconnects the
# NetworkManager-managed connection; leaves the physical interface
# itself untouched).
# TYPE is listed first so grep can anchor on it without being confused
# by colons that may appear in connection NAMEs. sed then strips the
# TYPE prefix and unescapes any \: sequences nmcli emits for literal
# colons in the name.
nmcli -t -f TYPE,NAME connection show --active \
    | grep '^802-3-ethernet:' \
    | sed 's/^802-3-ethernet://; s/\\:/:/g' \
    | while IFS= read -r name; do
        nmcli connection down "$name"
    done

echo "Ordinary networking disabled. This device is reachable only via BLE from here on."
