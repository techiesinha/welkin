#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# session-teardown.sh
#
# Called by pam_exec.so on SSH session close (/etc/pam.d/sshd,
# configured by provision.yml). Tears down any active classic-BT PAN
# session on logout.
#
# Idempotent: exits cleanly if no BT session is active.
# The NM dispatcher hook remains as a fallback for cases where PAM
# close does not fire (killed session, power loss).

set -euo pipefail
export LC_ALL=C.UTF-8

# pam_exec.so fires on both open and close — only act on close.
[[ "${PAM_TYPE:-}" == "close_session" ]] || exit 0

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Derived from config.json defaults: bt_cmd_timeout(10) × 5 slots
#   + nmcli_down_timeout(10) × 2 slots + 20s margin = 90s.
# Matches _SUBPROCESS_BT_DOWN_TIMEOUT in ble-gatt-service.py and
# bt_logout_timeout in setup/config.yml (same formula, same value).
_BT_LOGOUT_TIMEOUT=90

[[ -f "${SCRIPT_DIR}/../os/bt_pan.py" ]] || {
    logger -t "welkin-teardown" -p user.err "bt_pan.py not found at expected path — PAN may still be active"
    exit 1
}

timeout "$_BT_LOGOUT_TIMEOUT" /usr/bin/python3 "${SCRIPT_DIR}/../os/bt_pan.py" logout \
    || logger -t "welkin-teardown" -p user.err "bt_pan.py logout failed — PAN may still be active"
