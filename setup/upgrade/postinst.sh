#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# postinst.sh — called by dpkg after installing a Welkin .deb package.
#
# dpkg calls this as:
#   postinst configure <old-version>   — upgrade from <old-version>
#   postinst configure                 — first install ($2 is empty)
#
# What this script does:
#
#   Step 1 — Config files (both first install and upgrade):
#     The .deb installs new defaults alongside the live files with a .dist
#     suffix (e.g. common/common-config.json.dist). This script then:
#       JSON configs — first install: copy .dist → live.
#                      upgrade: merge new keys from .dist into live,
#                               preserving all existing operator-set values.
#       YAML configs — always replaced entirely (config.yml contains
#                      package-defined Ansible vars, not operator values;
#                      re-dumping YAML would strip all inline comments).
#     Decoder definition JSONs (common/decoders/adsb/*.json) are NOT listed
#     here — the .deb overwrites them directly (package-provided, not
#     operator-configurable).
#
#   Step 2 — System provisioning (upgrade only):
#     Runs the Ansible playbook with --skip-tags account-setup so any new
#     system-level tasks (new packages, new PAM rules, new service config)
#     are applied idempotently. New apt and Python dependencies added in a
#     future version are picked up here — the Install packages and pip tasks
#     run on every playbook execution and are not tagged account-setup.
#     Skipped on first install because setup.sh handles that path.
#
#   Step 3 — Service restart (upgrade only):
#     Restarts welkin-ble and welkin-bridge if they were active before the
#     upgrade so the new code takes effect immediately.

set -euo pipefail
export LC_ALL=C.UTF-8

INSTALL_DIR="/opt/welkin"
PLAYBOOK="${INSTALL_DIR}/setup/initial-first-run/provision.yml"
MERGE_SCRIPT="${INSTALL_DIR}/setup/upgrade/merge-config.py"

# JSON configs: merged on upgrade (new keys added, existing values preserved).
# Format: "live-path:dist-path"
JSON_CONFIG_PAIRS=(
    "${INSTALL_DIR}/common/common-config.json:${INSTALL_DIR}/common/common-config.json.dist"
    "${INSTALL_DIR}/runtime/runtime-config.json:${INSTALL_DIR}/runtime/runtime-config.json.dist"
    "${INSTALL_DIR}/bridge/adsb/adsb-config.json:${INSTALL_DIR}/bridge/adsb/adsb-config.json.dist"
    "${INSTALL_DIR}/common/decoders/decoder-config.json:${INSTALL_DIR}/common/decoders/decoder-config.json.dist"
)

# YAML configs: replaced entirely on upgrade.
# config.yml holds Ansible vars (PAM policy, SSH settings, paths) — these are
# package-defined values, not operator customizations. Loading and re-dumping
# YAML would silently strip all inline documentation comments, so a text
# replacement is used instead.
YAML_REPLACE_PAIRS=(
    "${INSTALL_DIR}/setup/config.yml:${INSTALL_DIR}/setup/config.yml.dist"
)

# --- Step 1: Config files ---------------------------------------------------

for pair in "${JSON_CONFIG_PAIRS[@]}"; do
    live="${pair%%:*}"
    dist="${pair##*:}"
    [[ -f "$dist" ]] || continue
    if [[ ! -f "$live" ]]; then
        cp "$dist" "$live"
        echo "postinst: installed ${live}"
    else
        python3 "$MERGE_SCRIPT" "$dist" "$live"
    fi
    rm -f "$dist"
done

for pair in "${YAML_REPLACE_PAIRS[@]}"; do
    live="${pair%%:*}"
    dist="${pair##*:}"
    [[ -f "$dist" ]] || continue
    cp "$dist" "$live"
    rm -f "$dist"
    echo "postinst: replaced ${live}"
done

# --- Step 2 & 3: Upgrade-only tasks -----------------------------------------

OLD_VERSION="${2:-}"
if [[ -z "$OLD_VERSION" ]]; then
    exit 0
fi

echo "postinst: upgrading from ${OLD_VERSION}"

# Step 2 — Apply new system-level tasks idempotently; skip account creation.
# New apt/Python dependencies added in the new version are installed here.
if [[ -f "$PLAYBOOK" ]]; then
    echo "postinst: running playbook (--skip-tags account-setup)"
    ansible-playbook -i localhost, -c local "$PLAYBOOK" --skip-tags account-setup
else
    echo "postinst: WARNING: playbook not found at ${PLAYBOOK} — skipping system provisioning" >&2
fi

# Step 3 — Restart services that were running so new code takes effect.
for svc in welkin-ble welkin-bridge; do
    if systemctl is-active --quiet "$svc" 2>/dev/null; then
        echo "postinst: restarting ${svc}"
        systemctl restart "$svc"
    fi
done
