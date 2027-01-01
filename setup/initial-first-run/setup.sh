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
# The script prompts for the BLE account name interactively. The SSH account
# is auto-detected from $SUDO_USER (the account that invoked sudo). You can
# also pass both on the command line if you prefer:
#   sudo ./setup/initial-first-run/setup.sh <ble-account> <ssh-account>
#
# <ble-account>: new BLE-only auth account created here (nologin shell, admin group).
# <ssh-account>: auto-detected from $SUDO_USER; can be overridden via command-line arg.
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
#     Creates the admin account pair. You type and confirm the BLE auth
#     account's password yourself — nothing generates or guesses it.
#     Stops to let you verify BLE access from a real phone.
#     Cuts ordinary WiFi/Ethernet (irreversible).
#     The setup directory is kept on the device — the playbook is reused
#     by future package upgrades to apply new system-level changes.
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

_BLE_ACCOUNT_MAX_LEN=7
_BLE_ACCOUNT_RE="^[a-z][a-z0-9_-]{0,$(( _BLE_ACCOUNT_MAX_LEN - 1 ))}$"
_SSH_ACCOUNT_RE='^[a-z][a-z0-9_-]{0,31}$'

_GROUP_ADMIN="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['group_admin'])" "${_COMMON_CFG}")"
_existing_admin="$(getent group "$_GROUP_ADMIN" 2>/dev/null | cut -d: -f4 | tr ',' '\n' | { grep -v '^$' || true; } | head -1)" || true

BLE_ACCOUNT="${1:-}"
SSH_ACCOUNT="${2:-}"
if [[ -z "$BLE_ACCOUNT" ]]; then
    if [[ -n "$_existing_admin" ]]; then
        BLE_ACCOUNT="$_existing_admin"
        echo "Admin BLE account already exists: ${BLE_ACCOUNT}"
    else
        read -r -p "Create admin BLE account name (a-z/0-9/_/-, starts with a letter, max ${_BLE_ACCOUNT_MAX_LEN} chars): " BLE_ACCOUNT
    fi
elif [[ -n "$_existing_admin" && "$BLE_ACCOUNT" != "$_existing_admin" ]]; then
    echo "setup.sh: admin account '${_existing_admin}' already exists — cannot create a second admin '${BLE_ACCOUNT}'. To replace: run 'sudo welkin remove ${_existing_admin}' first." >&2
    exit 1
fi
if [[ -z "$SSH_ACCOUNT" ]]; then
    # Auto-detect from $SUDO_USER — set by sudo to whoever invoked it; always correct.
    # Falls back to manual entry only if run directly as root (SUDO_USER is empty).
    _detected_ssh="${SUDO_USER:-}"
    if [[ -n "$_detected_ssh" ]]; then
        SSH_ACCOUNT="$_detected_ssh"
        echo "SSH admin account auto-detected: ${SSH_ACCOUNT}"
    else
        read -r -p "Admin SSH account name (existing account from Raspberry Pi Imager; used to restrict SSH access to this account only): " SSH_ACCOUNT
    fi
fi
if [[ -z "$BLE_ACCOUNT" || -z "$SSH_ACCOUNT" ]]; then
    echo "setup.sh: both a BLE auth account name and an SSH account name are required" >&2
    exit 1
fi

# Validate format before passing to ansible. Without this, a name containing
# a space would write 'AllowUsers word1 word2' into sshd_config — two wrong
# AllowUsers entries — and lock the real admin out of SSH entirely.
# IMPORTANT: _BLE_ACCOUNT_RE / _BLE_ACCOUNT_MAX_LEN are duplicated in setup/script/manage-users.sh
# as NAME_RE / NAME_MAX_LEN. Both must be updated together if the BLE naming rules change.
if [[ ! "$BLE_ACCOUNT" =~ $_BLE_ACCOUNT_RE ]]; then
    echo "setup.sh: invalid BLE account name '$BLE_ACCOUNT' — must start with a lowercase letter, a-z/0-9/_/- only, max ${_BLE_ACCOUNT_MAX_LEN} chars" >&2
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

# Phase 2 — account creation, BLE verification, network cutover.
echo
echo "=== Phase 2: account setup ==="
echo
ansible-playbook -i localhost, -c local "$SCRIPT_DIR/provision.yml" \
    --tags account-setup \
    -e "admin_ble_name=${BLE_ACCOUNT}" \
    -e "admin_ssh_name=${SSH_ACCOUNT}"

# Account creation runs here, not inside Ansible — passwd on Debian reads
# from /dev/tty and needs a real terminal, which setup.sh has but Ansible's
# command module does not provide.
if id -nG "$BLE_ACCOUNT" 2>/dev/null | tr ' ' '\n' | grep -qx "$_GROUP_ADMIN"; then
    echo "BLE admin account ${BLE_ACCOUNT} already exists — skipping."
else
    echo "Creating BLE admin account ${BLE_ACCOUNT}."
    echo "You will be asked to type and confirm a password."
    "$SCRIPT_DIR/../script/manage-users.sh" add-ble-admin "${BLE_ACCOUNT}"
fi

echo
echo "=== Verify BLE, then cut the network ==="
echo "Do NOT continue until BLE is verified — once the ordinary network"
echo "is disabled next, undoing it requires physical access to this device."
echo
echo "Steps:"
echo "  1. Install 'nRF Connect for Mobile' (Nordic Semiconductor) on your phone"
echo "  2. Open it -> Scanner tab -> Scan"
echo "  3. Find the device named WELKIN_XXXXX in the list -> tap Connect"
echo "  4. Expand the service -> expand a characteristic -> look under Descriptors"
echo "     for the label. Each characteristic is identified by its label:"
echo "       'Authenticate: write user:pass, read OK/FAIL'"
echo "       'Station Status: read [!]RSG bat cpu uptime aircraft max_km'"
echo "       'Enable SSH: write connect (admin only)'"
echo "  5. Tap the characteristic labelled 'Station Status...' -> tap Read (down arrow)"
echo "  6. You should see a 20-character string e.g. '!RSg F N 03s 000 000'"
echo
echo "If WELKIN_XXXXX does not appear: run 'systemctl status welkin-ble' in another"
echo "terminal to check the BLE service."
echo
stty echo 2>/dev/null || true
read -r -p "Have you confirmed BLE access works from your phone? Type 'yes' to continue: " confirm
if [[ "$confirm" != "yes" ]]; then
    echo "Stopping here. Nothing further has been changed."
    echo "Re-run once BLE is verified, or run disable-wifi-ethernet.sh directly."
    exit 0
fi

touch /opt/welkin/.setup-done

"$SCRIPT_DIR/disable-wifi-ethernet.sh"

echo
echo "=== Done ==="
echo "BLE account ${BLE_ACCOUNT} is set up. SSH access is configured for ${SSH_ACCOUNT}. The ordinary network is now disabled."
echo "From here on, this device is reachable only over Bluetooth."
_repo_dir="${HOME}/welkin"
if [[ -n "${SUDO_USER:-}" ]]; then
    _repo_dir="$(getent passwd "$SUDO_USER" | cut -d: -f6)/welkin"
fi
if [[ -d "$_repo_dir" ]]; then
    echo "The repo checkout is no longer needed: rm -rf ${_repo_dir}"
fi
