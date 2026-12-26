#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# setup.sh — the ONE command to run for first-time provisioning.
#
# This replaces the earlier "install ansible, then run provision.yml with
# the right flags, then separately remember to run
# disable-wifi-ethernet.sh" sequence with a single entry point.
# It does not remove any of the human checkpoints that exist on
# purpose (Rule 2/4/9) — it just means you only have to run ONE
# file and answer its prompts, instead of hunting for the next
# command to type.
#
# Usage (as root, over your temporary/Imager-provisioned network):
#   sudo ./setup.sh <admin-name>
#
# <admin-name> is the stem for your admin account pair (becomes
# <admin-name>_ble and <admin-name>_ssh). If you don't pass it, the
# script asks for it.
#
# What this script does, in order, and why each step can't just be
# silently skipped or merged into the one before it:
#
#   1. Installs Ansible itself, if it isn't already present. This
#      has to happen OUTSIDE Ansible, obviously — the playbook can't
#      install the tool that runs the playbook.
#   2. Runs the provisioning playbook (provision.yml). Partway through,
#      IT will stop and ask you to type and confirm a password for
#      admin_ble. That's not this script asking — it's the
#      playbook's own ansible.builtin.pause tasks (see provision.yml's
#      header comment for why that step is genuinely interactive and
#      not something a script can fill in for you).
#   3. Stops and asks you, in plain words, to go test BLE access
#      from a real phone before continuing. No script can perform
#      this check for you — it needs a human and a phone.
#   4. Only once you've typed "yes" to that, runs
#      disable-wifi-ethernet.sh — the one genuinely irreversible
#      step (cutting ordinary WiFi/Ethernet). It asks its own "type
#      yes" confirmation too; that's deliberate double-asking for a
#      step you can't undo without physical access to the device.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$EUID" -ne 0 ]]; then
    echo "setup.sh: must be run as root (sudo ./setup.sh <admin-name>)" >&2
    exit 1
fi

ADMIN_NAME="${1:-}"
if [[ -z "$ADMIN_NAME" ]]; then
    read -r -p "Choose a name for the admin account pair (e.g. 'alice'): " ADMIN_NAME
fi
if [[ -z "$ADMIN_NAME" ]]; then
    echo "setup.sh: an admin name is required" >&2
    exit 1
fi
# Same check manage-users.sh itself enforces (its validate_name) —
# duplicated here only as a fast-fail UX guard, not as the real
# enforcement, so a bad name is rejected before a full apt-get
# install/PAM/sshd/auditd config run, rather than at the very last
# step of it.
if [[ ! "$ADMIN_NAME" =~ ^[a-z][a-z0-9_-]{0,26}$ ]]; then
    echo "setup.sh: invalid name '$ADMIN_NAME'" >&2
    echo "  a-z/0-9/_/- only, starts with a letter, max 27 chars" >&2
    exit 1
fi

echo
echo "=== Step 1/3: checking for Ansible ==="
if ! command -v ansible-playbook >/dev/null 2>&1; then
    echo "Ansible not found — installing it now."
    apt-get update -qq
    apt-get install -y -qq ansible
else
    echo "Ansible already present, skipping install."
fi

echo
echo "=== Step 2/3: running the provisioning playbook ==="
echo "You will be asked, mid-run, to type and confirm a password"
echo "for ${ADMIN_NAME}_ble. That prompt is real and hides your input."
echo
ansible-playbook -i localhost, -c local "$SCRIPT_DIR/provision.yml" -e "welkin_admin_name=${ADMIN_NAME}"

echo
echo "=== Step 3/3: final network cutover ==="
echo "Before going further: take out your phone, pair/connect over"
echo "Bluetooth, and confirm BLE access actually works end to end."
echo "Do NOT continue until you've verified this — once the ordinary"
echo "network is disabled next, undoing it needs physical access to"
echo "this device (monitor+keyboard, or re-flashing the SD card)."
echo
read -r -p "Have you confirmed BLE access works from your phone? Type 'yes' to continue: " confirm
if [[ "$confirm" != "yes" ]]; then
    echo "Stopping here. Nothing further has been changed."
    echo "Re-run once BLE is verified, or run disable-wifi-ethernet.sh alone."
    exit 0
fi

"$SCRIPT_DIR/disable-wifi-ethernet.sh"

echo
echo "=== Done ==="
echo "admin_ble and admin_ssh are set up, and the ordinary network is now disabled."
echo "From here on, this device is reachable only over Bluetooth."
