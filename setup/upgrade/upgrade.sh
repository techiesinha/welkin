#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# upgrade.sh — fetch a Welkin release from GitHub and install it.
#
# Called by the 'welkin' CLI — not run directly.
#
# Usage:
#   upgrade.sh [--clean] upgrade
#   upgrade.sh [--clean] install <version>
#
# --clean
#   Stops services, purges the old package, and removes all files under
#   /opt/welkin (including operator-set configs) before installing. The
#   new package installs fresh defaults. /opt/welkin/.firstrun-done is
#   preserved so setup.sh does not re-run Phase 1 (package install,
#   PAM/sshd config, etc.).
#
#   System-level settings are NOT touched by --clean because they live
#   outside /opt/welkin:
#     - WiFi/Ethernet disabled state  (/etc/NetworkManager/)
#     - Console getty masked          (/etc/systemd/system/)
#     - sshd_config                   (/etc/ssh/)
#     - PAM config                    (/etc/pam.d/)
#     - iptables rules                (/etc/iptables/)
#     - User accounts / passwords     (/etc/passwd, /etc/shadow)
#     - auditd rules                  (/etc/audit/)
#   All of these are preserved exactly as the operator left them.
#
#   postinst.sh skips the Ansible playbook on a fresh install (no old
#   version present). After --clean, this script runs the playbook
#   explicitly so any new system-level changes in the new version are
#   applied. Account-setup tasks are skipped (--skip-tags account-setup).

set -euo pipefail
export LC_ALL=C.UTF-8

_GITHUB_REPO="techiesinha/welkin"
_INSTALL_DIR="/opt/welkin"
_FIRSTRUN_FLAG="${_INSTALL_DIR}/.firstrun-done"
_PLAYBOOK="${_INSTALL_DIR}/setup/initial-first-run/provision.yml"

# ---------------------------------------------------------------------------
# Parse arguments: [--clean] <upgrade|install> [version]
# ---------------------------------------------------------------------------

_CLEAN=0
_MODE=""
_VERSION=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --clean)
            _CLEAN=1
            shift
            ;;
        upgrade)
            _MODE="upgrade"
            shift
            ;;
        install)
            _MODE="install"
            shift
            _VERSION="${1:-}"
            if [[ -z "$_VERSION" ]]; then
                echo "welkin install: version required (e.g. welkin install 1.2.0)" >&2
                exit 1
            fi
            _VERSION="${_VERSION#v}"   # accept both "1.2.0" and "v1.2.0"
            shift
            ;;
        *)
            echo "welkin upgrade: unexpected argument '$1'" >&2
            exit 1
            ;;
    esac
done

if [[ -z "$_MODE" ]]; then
    echo "welkin upgrade: internal error — mode not set" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Privilege check
# ---------------------------------------------------------------------------

if [[ "$EUID" -ne 0 ]]; then
    echo "welkin upgrade: requires sudo" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Internet reachability check
# ---------------------------------------------------------------------------

if ! python3 -c "
import socket
s = socket.socket()
s.settimeout(3)
try:
    s.connect(('8.8.8.8', 53))
finally:
    s.close()
" 2>/dev/null; then
    echo "welkin upgrade: no internet access — enable Bluetooth tethering on your phone first" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Fetch release metadata from GitHub API
# ---------------------------------------------------------------------------

if [[ "$_MODE" == "upgrade" ]]; then
    _API_URL="https://api.github.com/repos/${_GITHUB_REPO}/releases/latest"
    echo "welkin: querying latest release..."
else
    _API_URL="https://api.github.com/repos/${_GITHUB_REPO}/releases/tags/v${_VERSION}"
    echo "welkin: querying release v${_VERSION}..."
fi

# Returns "URL FILENAME" on one line, or exits non-zero with a message.
_ASSET_LINE=$(WELKIN_API_URL="$_API_URL" python3 -c "
import json, os, sys, urllib.error, urllib.request

url = os.environ['WELKIN_API_URL']
req = urllib.request.Request(
    url,
    headers={
        'Accept':     'application/vnd.github+json',
        'User-Agent': 'welkin-upgrade/1',
    },
)
try:
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)
except urllib.error.HTTPError as e:
    if e.code == 404:
        print('welkin upgrade: release not found — check the version number', file=sys.stderr)
    elif e.code == 403:
        print('welkin upgrade: GitHub API rate limit hit — try again in a minute', file=sys.stderr)
    else:
        print(f'welkin upgrade: GitHub API returned HTTP {e.code}', file=sys.stderr)
    sys.exit(1)

for asset in data.get('assets', []):
    if asset['name'].endswith('.deb'):
        print(asset['browser_download_url'], asset['name'])
        sys.exit(0)

print('welkin upgrade: no .deb asset found in this release', file=sys.stderr)
sys.exit(1)
" 2>&1) || exit 1

_DEB_URL="${_ASSET_LINE%% *}"
_DEB_NAME="${_ASSET_LINE##* }"

# Extract the version embedded in the asset URL (e.g. v1.2.0)
_TARGET_VER=$(python3 -c "
import re, sys
m = re.search(r'(\d+\.\d+\.\d+)', sys.argv[1])
print(m.group(1) if m else 'unknown')
" "$_DEB_URL")

echo "welkin: release v${_TARGET_VER}  (${_DEB_NAME})"

# ---------------------------------------------------------------------------
# Version comparison — warn on downgrade, proceed with --force-downgrade
# ---------------------------------------------------------------------------

_CURRENT_VER=$(python3 -c "
import json, sys
try:
    c = json.load(open(sys.argv[1])); print(c['app']['version'])
except Exception:
    print('0.0.0')
" "${_INSTALL_DIR}/common/common-config.json" 2>/dev/null || echo "0.0.0")

_IS_DOWNGRADE=0
if dpkg --compare-versions "$_TARGET_VER" lt "$_CURRENT_VER" 2>/dev/null; then
    _IS_DOWNGRADE=1
    echo ""
    echo "  WARNING: this is a downgrade  (installed: ${_CURRENT_VER}  →  target: ${_TARGET_VER})"
    echo ""
fi

# ---------------------------------------------------------------------------
# Clean mode: confirm (destructive — configs are wiped)
# ---------------------------------------------------------------------------

if [[ "$_CLEAN" -eq 1 ]]; then
    echo ""
    echo "  WARNING: --clean will delete all operator-set configuration under"
    echo "  ${_INSTALL_DIR}/ and rebuild it from package defaults."
    echo "  System settings (SSH, PAM, networking, user accounts) are NOT affected."
    echo ""
    read -r -p "  Type YES to confirm: " _CONFIRM
    if [[ "$_CONFIRM" != "YES" ]]; then
        echo "welkin upgrade: cancelled"
        exit 0
    fi
    echo ""
fi

# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

_TMP_DIR=$(mktemp -d /tmp/welkin-upgrade-XXXXXX)
trap 'rm -rf "$_TMP_DIR"' EXIT

_DEB_FILE="${_TMP_DIR}/welkin.deb"
echo "welkin: downloading..."

if command -v wget &>/dev/null; then
    wget -q --show-progress --timeout=60 -O "$_DEB_FILE" "$_DEB_URL"
elif command -v curl &>/dev/null; then
    curl -fL --progress-bar --max-time 60 -o "$_DEB_FILE" "$_DEB_URL"
else
    # Fallback: Python urllib (always available; no progress display)
    WELKIN_DEB_URL="$_DEB_URL" WELKIN_DEB_DEST="$_DEB_FILE" python3 -c "
import os, urllib.request
url  = os.environ['WELKIN_DEB_URL']
dest = os.environ['WELKIN_DEB_DEST']
req  = urllib.request.Request(url, headers={'User-Agent': 'welkin-upgrade/1'})
with urllib.request.urlopen(req, timeout=60) as r, open(dest, 'wb') as f:
    while chunk := r.read(65536):
        f.write(chunk)
"
fi

# ---------------------------------------------------------------------------
# Clean mode: stop services, purge package, wipe /opt/welkin
# ---------------------------------------------------------------------------

if [[ "$_CLEAN" -eq 1 ]]; then
    echo "welkin: stopping services..."
    systemctl stop welkin-ble welkin-bridge 2>/dev/null || true

    echo "welkin: purging installed package..."
    dpkg --purge welkin 2>/dev/null || true

    echo "welkin: removing application files..."
    # Preserve the firstrun done-flag; losing it would make setup.sh re-run
    # Phase 1 (re-running package installs, PAM config, etc.) on the next
    # 'welkin setup' call — those are already in place and don't need to repeat.
    _saved_flag=$(mktemp)
    _has_flag=0
    if [[ -f "$_FIRSTRUN_FLAG" ]]; then
        cp "$_FIRSTRUN_FLAG" "$_saved_flag"
        _has_flag=1
    fi

    rm -rf "${_INSTALL_DIR}"
    mkdir -p "${_INSTALL_DIR}"

    if [[ "$_has_flag" -eq 1 ]]; then
        cp "$_saved_flag" "$_FIRSTRUN_FLAG"
    fi
    rm -f "$_saved_flag"
fi

# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

echo "welkin: installing v${_TARGET_VER}..."

if [[ "$_IS_DOWNGRADE" -eq 1 ]]; then
    dpkg -i --force-downgrade "$_DEB_FILE"
else
    dpkg -i "$_DEB_FILE"
fi

# ---------------------------------------------------------------------------
# Clean mode: run playbook explicitly
#
# postinst.sh only runs the Ansible playbook when OLD_VERSION is non-empty
# (upgrade path). After a --clean, dpkg sees it as a fresh install and
# passes an empty OLD_VERSION, so postinst.sh exits after Step 1. Run the
# playbook here so new system-level tasks in this version are applied.
# ---------------------------------------------------------------------------

if [[ "$_CLEAN" -eq 1 ]]; then
    if [[ -f "$_PLAYBOOK" ]]; then
        echo "welkin: applying system configuration..."
        ansible-playbook -i localhost, -c local "$_PLAYBOOK" --skip-tags account-setup
    else
        echo "welkin: WARNING: playbook not found at ${_PLAYBOOK} — skipping system configuration" >&2
    fi

    for svc in welkin-ble welkin-bridge; do
        if systemctl is-enabled --quiet "$svc" 2>/dev/null; then
            echo "welkin: starting ${svc}..."
            systemctl start "$svc"
        fi
    done
fi

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------

echo ""
echo "welkin: upgrade complete  ${_CURRENT_VER} → ${_TARGET_VER}"
