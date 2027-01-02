#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# welkin-ble — BLE service management command.
# Installed to /usr/local/bin/welkin-ble by provision.yml.
#
# Usage:
#   welkin-ble start|stop|restart   — control the BLE service, then print state
#   welkin-ble status               — print current state
#   welkin-ble logs                 — follow the live service log (Ctrl-C to exit)

set -euo pipefail
export LC_ALL=C.UTF-8

_RUNTIME_CFG="/opt/welkin/runtime/runtime-config.json"
_UNIT="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(c['services']['ble'])" \
    "${_RUNTIME_CFG}" 2>/dev/null || echo "welkin-ble")"
_STATUS_LINES=20

if [[ -d "/opt/welkin/common" ]]; then
    _COMMON_BASE="/opt/welkin/common"
else
    _SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    _COMMON_BASE="${_SCRIPT_DIR}/../../common"
fi

_print_state() {
    systemctl status "$_UNIT" --no-pager -l | head -"$_STATUS_LINES" || true
}

case "${1:-}" in
    start|stop|restart)
        sudo systemctl "$1" "$_UNIT"
        _print_state
        ;;
    status)
        _print_state
        ;;
    logs)
        journalctl -u "$_UNIT" -f
        ;;
    "")
        python3 "${_COMMON_BASE}/commands/show_usage.py" "${_COMMON_BASE}/commands/welkin-ble.json"
        exit 0
        ;;
    *)
        echo "welkin-ble: unknown command '${1}'" >&2
        echo "Run 'welkin-ble' for usage." >&2
        exit 1
        ;;
esac
