#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# bootstrap.sh — first-time Welkin installation on a fresh Raspberry Pi.
#
# Run this BEFORE setup.sh, while WiFi or Ethernet is still active
# (setup.sh disables ordinary networking as its final step).
#
# What it does:
#   1. Downloads the latest Welkin .deb from GitHub releases.
#   2. Installs it with apt (resolves all dependencies automatically).
#   3. Launches 'welkin setup' to complete interactive provisioning.
#
# Fetch and run:
#   wget -qO bootstrap.sh https://raw.githubusercontent.com/techiesinha/welkin/main/setup/bootstrap.sh
#   sudo bash bootstrap.sh
#
# If you already have the .deb (e.g. transferred via USB or SCP from your laptop):
#   sudo apt install ./welkin_1.0.0_all.deb
#   sudo welkin setup
#
# Must be run as root (sudo).

set -euo pipefail
export LC_ALL=C.UTF-8

_GITHUB_REPO="techiesinha/welkin"

# ---------------------------------------------------------------------------
# Privilege check
# ---------------------------------------------------------------------------

if [[ "$EUID" -ne 0 ]]; then
    echo "bootstrap.sh: requires sudo" >&2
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
    echo "bootstrap.sh: no internet access — ensure WiFi or Ethernet is enabled" >&2
    echo "  If you have the .deb file already:" >&2
    echo "    sudo apt install ./welkin_<version>_all.deb" >&2
    echo "    sudo welkin setup" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Fetch latest release info from GitHub API
# ---------------------------------------------------------------------------

echo "welkin: fetching latest release info..."

_ASSET_LINE=$(WELKIN_API_URL="https://api.github.com/repos/${_GITHUB_REPO}/releases/latest" \
python3 -c "
import json, os, sys, urllib.error, urllib.request

url = os.environ['WELKIN_API_URL']
req = urllib.request.Request(
    url,
    headers={
        'Accept':     'application/vnd.github+json',
        'User-Agent': 'welkin-bootstrap/1',
    },
)
try:
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)
except urllib.error.HTTPError as e:
    if e.code == 403:
        print('bootstrap.sh: GitHub API rate limit — wait a minute and retry', file=sys.stderr)
    else:
        print(f'bootstrap.sh: GitHub API returned HTTP {e.code}', file=sys.stderr)
    sys.exit(1)
except Exception as e:
    print(f'bootstrap.sh: failed to reach GitHub API: {e}', file=sys.stderr)
    sys.exit(1)

for asset in data.get('assets', []):
    if asset['name'].endswith('.deb'):
        print(asset['browser_download_url'], asset['name'])
        sys.exit(0)

print('bootstrap.sh: no .deb asset found — has a release been published?', file=sys.stderr)
sys.exit(1)
") || exit 1

_DEB_URL="${_ASSET_LINE%% *}"
_DEB_NAME="${_ASSET_LINE##* }"

_TARGET_VER=$(python3 -c "
import re, sys
m = re.search(r'(\d+\.\d+\.\d+)', sys.argv[1])
print(m.group(1) if m else 'unknown')
" "$_DEB_URL")

echo "welkin: latest release is v${_TARGET_VER}  (${_DEB_NAME})"

# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

_TMP_DIR=$(mktemp -d /tmp/welkin-bootstrap-XXXXXX)
trap 'rm -rf "$_TMP_DIR"' EXIT

_DEB_FILE="${_TMP_DIR}/welkin.deb"
echo "welkin: downloading..."

if command -v wget &>/dev/null; then
    wget -q --show-progress -O "$_DEB_FILE" "$_DEB_URL"
elif command -v curl &>/dev/null; then
    curl -fL --progress-bar -o "$_DEB_FILE" "$_DEB_URL"
else
    # Fallback: Python urllib (always available; no progress display)
    WELKIN_DEB_URL="$_DEB_URL" WELKIN_DEB_DEST="$_DEB_FILE" python3 -c "
import os, urllib.request
url  = os.environ['WELKIN_DEB_URL']
dest = os.environ['WELKIN_DEB_DEST']
req  = urllib.request.Request(url, headers={'User-Agent': 'welkin-bootstrap/1'})
with urllib.request.urlopen(req) as r, open(dest, 'wb') as f:
    while chunk := r.read(65536):
        f.write(chunk)
print('done')
"
fi

# ---------------------------------------------------------------------------
# Install (apt resolves and installs all declared dependencies)
# ---------------------------------------------------------------------------

echo "welkin: installing v${_TARGET_VER}..."
apt install -y "${_DEB_FILE}"

# ---------------------------------------------------------------------------
# Hand off to interactive setup
# The EXIT trap fires here (cleans up the temp dir), then exec replaces
# this process with 'welkin setup'.
# ---------------------------------------------------------------------------

echo ""
exec welkin setup
