#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# session-teardown.sh
#
# Called by pam_exec.so on SSH session close (/etc/pam.d/sshd,
# configured by provision.yml). Tears down the WiFi AP on SSH logout so
# the access point does not remain active once the admin disconnects.
#
# Idempotent: exits cleanly if no WiFi AP session is active.

set -euo pipefail
export LC_ALL=C.UTF-8

# pam_exec.so fires on both open and close — only act on close.
[[ "${PAM_TYPE:-}" == "close_session" ]] || exit 0

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_WIFI_AP="${SCRIPT_DIR}/../os/wifi_ap.py"

# Derive total timeout from wifi.timeouts.down in runtime-config.json plus overhead.
# The overhead margin covers subprocess startup and system call latency on teardown.
_WIFI_DOWN_OVERHEAD=20
_WIFI_DOWN_TIMEOUT="$(python3 -c "
import json, sys
try:
    c = json.load(open(sys.argv[1]))
    print(c['wifi']['timeouts']['down'])
except Exception:
    print(10)
" "/opt/welkin/runtime/runtime-config.json" 2>/dev/null || echo 10)"
_LOGOUT_TIMEOUT=$(( _WIFI_DOWN_TIMEOUT + _WIFI_DOWN_OVERHEAD ))

[[ -f "${_WIFI_AP}" ]] || {
    logger -t "welkin-teardown" -p user.err "wifi_ap.py not found at expected path — WiFi AP may still be active"
    exit 0
}

timeout --kill-after=5 "$_LOGOUT_TIMEOUT" /usr/bin/python3 "${_WIFI_AP}" logout \
    || logger -t "welkin-teardown" -p user.err "wifi_ap.py logout failed or timed out — WiFi AP may still be active"
