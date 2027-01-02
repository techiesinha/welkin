#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# setup.sh — interactive phase of Welkin provisioning.
#
# This is the ONE command to run for first-time provisioning.
# It handles everything — either end-to-end if firstrun.sh has not run,
# or just the interactive tail if Pi Imager already ran firstrun.sh on first boot.
#
# Usage (as root, over your temporary/Imager-provisioned network):
#   sudo ./setup/initial-first-run/setup.sh
#
# The SSH account is auto-detected from $SUDO_USER (the account that invoked sudo).
# You can also pass it on the command line:
#   sudo ./setup/initial-first-run/setup.sh <ssh-account>
#
# <ssh-account>: auto-detected from $SUDO_USER; can be overridden.
#   Pre-existing SSH account from the device imaging tool — NOT created by this script.
#
# Two-phase design:
#
#   Phase 1 (firstrun.sh, non-interactive):
#     Installs packages, configures PAM/SSH/firewall, creates the BLE service
#     account, deploys scripts to /opt/welkin, starts the BLE GATT unit.
#     No account names needed. Can run unattended on first boot (Pi Imager).
#     This script runs it automatically if Pi Imager has not already done so.
#
#   Phase 2 (this script, interactive):
#     Configures SSH access for the admin account via Ansible.
#     Stops to let you verify BLE and WiFi AP access from a real phone.
#     Cuts ordinary WiFi client/Ethernet connections (irreversible).
#     The setup directory is kept on the device — the playbook is reused
#     by future package upgrades to apply new system-level changes.
#
# Must be run as root.

set -euo pipefail
export LC_ALL=C.UTF-8

_COMMON_CFG="/opt/welkin/common/common-config.json"
if [[ ! -f "${_COMMON_CFG}" ]]; then
    _COMMON_CFG="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../common/common-config.json"
fi
_VERSION="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(c['app']['version'])" "${_COMMON_CFG}")"
_APP_NAME="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(c['app']['name'])" "${_COMMON_CFG}")"
if [[ "${1:-}" == "--version" ]]; then
    echo "${_APP_NAME}-Setup v${_VERSION}"
    exit 0
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FIRSTRUN_DONE_FLAG="/opt/welkin/.firstrun-done"

if [[ "$EUID" -ne 0 ]]; then
    echo "setup.sh: must be run as root (sudo ./setup/initial-first-run/setup.sh)" >&2
    exit 1
fi

_SSH_ACCOUNT_RE='^[a-z][a-z0-9_-]{0,31}$'

SSH_ACCOUNT="${1:-}"
if [[ -z "$SSH_ACCOUNT" ]]; then
    _detected_ssh="${SUDO_USER:-}"
    if [[ -n "$_detected_ssh" ]]; then
        SSH_ACCOUNT="$_detected_ssh"
        echo "SSH admin account auto-detected: ${SSH_ACCOUNT}"
    else
        read -r -p "Admin SSH account name (existing account from Raspberry Pi Imager): " SSH_ACCOUNT
    fi
fi
if [[ -z "$SSH_ACCOUNT" ]]; then
    echo "setup.sh: an SSH account name is required" >&2
    exit 1
fi

if [[ ! "$SSH_ACCOUNT" =~ $_SSH_ACCOUNT_RE ]]; then
    echo "setup.sh: invalid SSH account name '$SSH_ACCOUNT' — must start with a lowercase letter, a-z/0-9/_/- only, max 32 chars" >&2
    exit 1
fi

# Phase 1 — non-interactive system provisioning.
# Skip if firstrun.sh already ran on first boot (Pi Imager path).
if [[ ! -f "$FIRSTRUN_DONE_FLAG" ]]; then
    echo
    echo "=== Phase 1: system provisioning (non-interactive) ==="
    "$SCRIPT_DIR/firstrun.sh"
else
    echo
    echo "=== Phase 1: system provisioning already done (firstrun.sh ran on boot) — skipping ==="
fi

# Phase 2 — SSH account configuration and network cutover.
echo
echo "=== Phase 2: account setup ==="
echo
ansible-playbook -i localhost, -c local "$SCRIPT_DIR/provision.yml" \
    --tags account-setup \
    -e "admin_ssh_name=${SSH_ACCOUNT}"

echo
echo "=== Verify BLE and WiFi AP, then cut the network ==="
echo "Do NOT continue until BLE and WiFi AP access are verified — once the ordinary"
echo "network is disabled next, undoing it requires physical access to this device."
echo
echo "Steps:"
echo "  1. Install 'nRF Connect for Mobile' (Nordic Semiconductor) on your phone"
echo "  2. Open it -> Scanner tab -> Scan"
echo "  3. Find the device named WELKIN_XXXXX in the list -> tap Connect"
echo "  4. Expand the service -> find the characteristic labelled:"
echo "       'Station Status: read [!]RSG bat cpu uptime aircraft max_km'"
echo "     Tap it -> tap Read (down arrow) — you should see a 20-char string"
echo "     e.g. '!RSg F N 03s 000 000'"
echo "  5. Find the characteristic labelled 'WiFi AP: write connect to enable'"
echo "     Tap it -> tap Write (up arrow) -> type 'connect' -> send"
echo "  6. Open phone Settings -> WiFi -> join WELKIN_XXXXX network"
echo "     The WiFi password is the initial PSK in runtime/runtime-config.json (wifi.access_point.psk)"
echo "  7. Read the WiFi AP characteristic again — it should show 'WiFi: <ip>'"
echo "  8. SSH in: ssh ${SSH_ACCOUNT}@<ip>"
echo
echo "If WELKIN_XXXXX does not appear in BLE: run 'systemctl status welkin-ble' in another"
echo "terminal to check the BLE service."
echo
stty echo 2>/dev/null || true
read -r -p "Have you confirmed BLE and WiFi AP access works from your phone? Type 'yes' to continue: " confirm
if [[ "$confirm" != "yes" ]]; then
    echo "Stopping here. Nothing further has been changed."
    echo "Re-run once BLE and WiFi AP are verified, or run disable-wifi-ethernet.sh directly."
    exit 0
fi

touch /opt/welkin/.setup-done

"$SCRIPT_DIR/disable-wifi-ethernet.sh"

echo
echo "=== Done ==="
echo "SSH access is configured for ${SSH_ACCOUNT}. Ordinary client networking is now disabled."
echo "From here on, this device is reachable only over WiFi AP (triggered via BLE)."
_repo_dir="${HOME}/welkin"
if [[ -n "${SUDO_USER:-}" ]]; then
    _repo_dir="$(getent passwd "$SUDO_USER" | cut -d: -f6)/welkin"
fi
if [[ -d "$_repo_dir" ]]; then
    echo "The repo checkout is no longer needed: rm -rf ${_repo_dir}"
fi
