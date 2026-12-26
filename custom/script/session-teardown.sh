#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# session-teardown.sh
#
# Called by pam_exec.so on SSH session close (/etc/pam.d/sshd,
# configured by provision.yml). Tears down any active classic-BT PAN
# session on logout so the user does not need to wait for the
# session hard-cap timer or manually turn off BT on their phone.
#
# Idempotent: exits cleanly if no BT session is active.
# The NM dispatcher hook and session timer remain as fallbacks for
# cases where PAM close does not fire (killed session, power loss).

set -euo pipefail
export LC_ALL=C.UTF-8

# pam_exec.so fires on both open and close — only act on close.
[[ "${PAM_TYPE:-}" == "close_session" ]] || exit 0

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_FILE="$SCRIPT_DIR/../log/pan-state"

[[ -f "$STATE_FILE" ]] || exit 0

addr="$(awk -F'=' '$1=="addr"{print substr($0,length("addr")+2)}' "$STATE_FILE")"
[[ -n "$addr" ]] || exit 0

"$SCRIPT_DIR/enable-bt-network.sh" down "$addr"
