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
# The script prompts for both account names interactively. You can also
# pass them on the command line if you prefer:
#   sudo ./setup/initial-first-run/setup.sh <ble-account> <ssh-account>
#
# <ble-account>: BLE auth account (nologin shell, in the admin group).
# <ssh-account>: SSH account (real shell, sudo) — normally the account
#   created by the device imaging tool at flash time.
# Account names are yours to choose.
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
#     Creates the admin account pair. You type and confirm the BLE auth
#     account's password yourself — nothing generates or guesses it.
#     Stops to let you verify BLE access from a real phone.
#     Cuts ordinary WiFi/Ethernet (irreversible).
#     Cleans up this directory — provisioning scripts have no further purpose
#     once everything is deployed to /opt/welkin.
#
# Must be run as root.

set -euo pipefail
export LC_ALL=C.UTF-8

_COMMON_CFG="/opt/welkin/common/config.json"
if [[ ! -f "${_COMMON_CFG}" ]]; then
    _COMMON_CFG="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../common/config.json"
fi
_VERSION="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['app_version'])" "${_COMMON_CFG}")"
_APP_NAME="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['app_name'])" "${_COMMON_CFG}")"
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

BLE_ACCOUNT="${1:-}"
SSH_ACCOUNT="${2:-}"
if [[ -z "$BLE_ACCOUNT" ]]; then
    read -r -p "BLE auth account name: " BLE_ACCOUNT
fi
if [[ -z "$SSH_ACCOUNT" ]]; then
    read -r -p "SSH account name: " SSH_ACCOUNT
fi
if [[ -z "$BLE_ACCOUNT" || -z "$SSH_ACCOUNT" ]]; then
    echo "setup.sh: both a BLE auth account name and an SSH account name are required" >&2
    exit 1
fi

# Validate format before passing to ansible. Without this, a name containing
# a space would write 'AllowUsers word1 word2' into sshd_config — two wrong
# AllowUsers entries — and lock the real admin out of SSH entirely.
# IMPORTANT: _ACCOUNT_RE is duplicated verbatim in setup/script/manage-users.sh
# as NAME_RE. Both must be updated together if the naming rules change.
_ACCOUNT_RE='^[a-z][a-z0-9_-]{0,31}$'
if [[ ! "$BLE_ACCOUNT" =~ $_ACCOUNT_RE ]]; then
    echo "setup.sh: invalid BLE account name '$BLE_ACCOUNT' — must start with a lowercase letter, a-z/0-9/_/- only, max 32 chars" >&2
    exit 1
fi
if [[ ! "$SSH_ACCOUNT" =~ $_ACCOUNT_RE ]]; then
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

# Phase 2 — account creation, BLE verification, network cutover.
echo
echo "=== Phase 2: account setup ==="
echo "You will be asked to type and confirm a password for ${BLE_ACCOUNT}."
echo
ansible-playbook -i localhost, -c local "$SCRIPT_DIR/provision.yml" \
    --tags account-setup \
    -e "admin_ble_name=${BLE_ACCOUNT}" \
    -e "admin_ssh_name=${SSH_ACCOUNT}"

echo
echo "=== Verify BLE, then cut the network ==="
echo "Before going further: take out your phone, pair/connect over"
echo "Bluetooth, and confirm BLE access actually works end to end."
echo "Do NOT continue until you've verified this — once the ordinary"
echo "network is disabled next, undoing it needs physical access to"
echo "this device (monitor+keyboard, or re-flashing the SD card)."
echo
read -r -p "Have you confirmed BLE access works from your phone? Type 'yes' to continue: " confirm
if [[ "$confirm" != "yes" ]]; then
    echo "Stopping here. Nothing further has been changed."
    echo "Re-run once BLE is verified, or run disable-wifi-ethernet.sh directly."
    exit 0
fi

"$SCRIPT_DIR/disable-wifi-ethernet.sh"

echo
echo "=== Cleanup: removing provisioning scripts ==="
# Every script that matters is now deployed to /opt/welkin/. These
# initial-first-run scripts have no further purpose on the device.
rm -rf "$SCRIPT_DIR" \
    || echo "setup.sh: WARNING: could not fully remove $SCRIPT_DIR — remove it manually once done" >&2
# The repo checkout in your home directory is also no longer needed.
# Remove it manually once you are done: rm -rf ~/welkin

echo
echo "=== Done ==="
echo "${BLE_ACCOUNT} and ${SSH_ACCOUNT} are set up, and the ordinary network is now disabled."
echo "From here on, this device is reachable only over Bluetooth."
