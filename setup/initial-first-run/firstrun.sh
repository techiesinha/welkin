#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# firstrun.sh — non-interactive phase of Welkin provisioning.
#
# Runs everything that needs no human in the loop:
#   - Installs required packages (bluez, NetworkManager, auditd, etc.)
#   - Configures PAM (password policy, pam_faillock for BLE auth)
#   - Restricts SSH (idle timeout, no root login)
#   - Applies iptables default-deny baseline
#   - Creates the BLE service account (welkin-blesvc)
#   - Deploys scripts to /opt/welkin
#   - Installs and starts the BLE GATT systemd unit
#   - Installs the NetworkManager dispatcher hook
#
# Does NOT create admin accounts — that step requires a human to type
# and confirm a password interactively. setup.sh handles it.
#
# Two ways this gets called:
#
#   1. Via setup.sh (the normal path):
#      setup.sh calls this automatically if it has not already run.
#      You never need to call firstrun.sh directly — just run setup.sh.
#
#   2. Pi Imager first-run (automated first boot):
#      Copy the repo to the device before or after first boot (scp, USB,
#      or bundle it in a custom base image). Set this file as the custom
#      first-run script in Raspberry Pi Imager. It runs unattended on
#      first boot before any SSH login. Once it finishes, SSH in and
#      run setup.sh to create accounts, verify BLE, and cut the network.
#
#      Note: Pi Imager embeds the first-run script standalone in the boot
#      partition. If you use that path, this script must be able to reach
#      provision.yml at $SCRIPT_DIR/provision.yml — meaning the full repo
#      (or at least setup/initial-first-run/) must be on the device at the
#      path you chose when writing the SD card.
#
# Must be run as root.

set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
export LC_ALL=C.UTF-8

if [[ "$EUID" -ne 0 ]]; then
    echo "firstrun.sh: must be run as root" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FIRSTRUN_DONE_FLAG="/opt/welkin/.firstrun-done"

if [[ -f "$FIRSTRUN_DONE_FLAG" ]]; then
    echo "firstrun.sh: already completed (flag: $FIRSTRUN_DONE_FLAG) — nothing to do"
    exit 0
fi

# Ensure hostname resolves locally so sudo doesn't warn "unable to resolve host".
# Pi Imager writes /etc/hostname but not the matching /etc/hosts entry.
# The playbook also does this (idempotent lineinfile), but sudo runs before
# that task — adding it here silences the warning on every subsequent sudo call.
_HOSTNAME="$(hostname)"
if ! grep -qE "^127\.0\.1\.1\s+${_HOSTNAME}$" /etc/hosts 2>/dev/null; then
    echo "127.0.1.1 ${_HOSTNAME}" >> /etc/hosts
fi

echo "=== Welkin first-run: installing Ansible ==="
# Recover from any previous failed apt/dpkg run before attempting new installs.
# dpkg --configure -a finishes configuring packages unpacked but not yet configured.
# apt-get install -f resolves broken dependency gaps left by a partial install.
# Both are no-ops when nothing is broken.
dpkg --configure -a
apt-get install -f -y -qq
if ! command -v ansible-playbook >/dev/null 2>&1; then
    apt-get update -qq
    apt-get clean
    apt-get install -y -qq ansible
else
    echo "Ansible already present, skipping install."
fi

echo
echo "=== Welkin first-run: system provisioning (no account setup) ==="
# --skip-tags account-setup omits all tasks that require account names
# (admin_ble_name, admin_ssh_name) — those are set by setup.sh later.
ansible-playbook -i localhost, -c local "$SCRIPT_DIR/provision.yml" \
    --skip-tags account-setup

# Mark complete so setup.sh and re-runs of firstrun.sh skip this phase.
# /opt/welkin/ is created by the playbook above. If ansible-playbook failed,
# set -e already exited before this line — the done-flag is only written after
# a fully successful playbook run.
touch "$FIRSTRUN_DONE_FLAG"

echo
echo "=== Welkin first-run complete ==="
echo "System provisioning done."
echo "SSH in and run setup.sh to create accounts, verify BLE, and cut the network:"
echo
echo "  sudo $SCRIPT_DIR/setup.sh"
