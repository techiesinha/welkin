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
_BT_PAN="${SCRIPT_DIR}/../os/bt_pan.py"
_CONFIG="${SCRIPT_DIR}/../../config.json"

# Slot counts and margin must match the named constants in ble-gatt-service.py
# (_BT_DOWN_CMD_SLOTS, _BT_DOWN_NMCLI_SLOTS, _BT_DOWN_MARGIN) — same code path.
_BT_DOWN_CMD_SLOTS=5
_BT_DOWN_NMCLI_SLOTS=3
_BT_DOWN_MARGIN=20
# How long bt_pan.py will poll for the flock before giving up.
# Must match _LOCK_ACQUIRE_TIMEOUT_S in bt_pan.py — the outer timeout passed to
# the `timeout` command must cover both the lock-wait and the actual logout so
# that if another bt_pan.py operation is running we still wait it out.
_LOCK_WAIT_BUDGET_S=180
# Default config values used only in the fallback when config.json is unreadable.
_DEFAULT_BT_CMD_TIMEOUT=10      # must match bt_cmd_timeout in config.json
_DEFAULT_NMCLI_DOWN_TIMEOUT=10  # must match nmcli_down_timeout in config.json

# Derive the logout timeout from config.json at runtime so it stays in sync
# with bt_cmd_timeout and nmcli_down_timeout if those values ever change.
# Total = lock-wait budget + cmd_logout time (bt_cmd_timeout slots + nmcli_down_timeout slots + margin).
_BT_LOGOUT_TIMEOUT=$(python3 - "${_CONFIG}" "${_BT_DOWN_CMD_SLOTS}" "${_BT_DOWN_NMCLI_SLOTS}" "${_BT_DOWN_MARGIN}" "${_LOCK_WAIT_BUDGET_S}" << 'PYEOF'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        c = json.load(f)
    print(int(sys.argv[5]) + c['bt_cmd_timeout'] * int(sys.argv[2]) + c['nmcli_down_timeout'] * int(sys.argv[3]) + int(sys.argv[4]))
except Exception:
    sys.exit(1)
PYEOF
) 2>/dev/null || _BT_LOGOUT_TIMEOUT=$(( _LOCK_WAIT_BUDGET_S + _DEFAULT_BT_CMD_TIMEOUT * _BT_DOWN_CMD_SLOTS + _DEFAULT_NMCLI_DOWN_TIMEOUT * _BT_DOWN_NMCLI_SLOTS + _BT_DOWN_MARGIN ))

[[ -x "${_BT_PAN}" ]] || {
    logger -t "welkin-teardown" -p user.err "bt_pan.py not found or not executable at expected path — PAN may still be active; NM dispatcher will handle teardown"
    exit 0
}

timeout "$_BT_LOGOUT_TIMEOUT" /usr/bin/python3 "${_BT_PAN}" logout \
    || logger -t "welkin-teardown" -p user.err "bt_pan.py logout failed or timed out — PAN may still be active; NM dispatcher will handle teardown"
