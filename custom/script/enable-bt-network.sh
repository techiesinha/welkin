#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# enable-bt-network.sh
#
# Sudoers-restricted helper that brings classic Bluetooth PAN
# networking up or down (RULES.md Rules 8 and 13). Called only by
# ble-gatt-service.py, after it has already verified (1) the calling
# BLE connection passed PAM authentication and (2) its role is admin
# (Rule 7) — this script itself performs no authentication decision
# of its own, per Rule 2.
#
# Stateless and device-unbound (Rule 5): the phone's Bluetooth
# address is passed in fresh on every call by the caller (which
# already knows it from the live BLE connection) — this script never
# stores or recalls a device identity of its own.
#
# "down" doesn't just disconnect — it also untrusts and removes the
# pairing entirely, so nothing is left pre-trusted for next time
# (Rule 8's "nothing pre-trusted" principle, matching how the BLE
# side already works per Rule 5).
#
# BLE/classic-BT are mutually exclusive by construction, not just by
# convention: "up" stops the BLE service ($BLE_SERVICE, from app.conf) so
# nobody can reach the BLE auth gate while classic BT is active, and
# "down" restarts it. "up" also starts a hard-cap transient systemd
# timer (${SESSION_UNIT_PREFIX}*.timer) that calls "down" after MAX_SESSION_SECONDS
# regardless of activity — "down" cancels it if it hasn't fired yet.
#
# Usage:
#   enable-bt-network.sh up   <phone-bt-address>
#   enable-bt-network.sh down <phone-bt-address>
#
# Must be run as root (normally invoked via a narrowly-scoped sudoers
# rule restricting the BLE service account to exactly this script —
# that restriction is configured in the Ansible playbook, not here).

set -euo pipefail

# Pin to UTF-8 explicitly rather than inheriting whatever locale the
# calling context (sudo from the BLE service account) happens to have.
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$SCRIPT_DIR/../log"
LOG_FILE="$LOG_DIR/enable-bt-network.log"

LOCALE_FILE="$SCRIPT_DIR/locale.conf"
if [[ ! -r "$LOCALE_FILE" ]]; then
    echo "enable-bt-network: locale not found: $LOCALE_FILE" >&2
    exit 1
fi
# shellcheck source=/dev/null
source "$LOCALE_FILE"

CONFIG_FILE="$SCRIPT_DIR/../../app.conf"
if [[ ! -r "$CONFIG_FILE" ]]; then
    echo "$SCRIPT_NAME: config not found: $CONFIG_FILE — run setup.sh first" >&2
    exit 1
fi
# shellcheck source=/dev/null
source "$CONFIG_FILE"

# Session state file — shared with the NM dispatcher hook (90-{app_name}-pan-down).
# Written on 'up', read by 'down' and the dispatcher, deleted by 'down'.
# Keys: addr, conn, iface.
STATE_FILE="$LOG_DIR/pan-state"


log_action() {
    mkdir -p "$LOG_DIR"
    printf '%s | %s\n' "$(date -u +"$LOG_TIMESTAMP_FMT")" "$1" >> "$LOG_FILE"
}

die() {
    echo "$SCRIPT_NAME: $1" >&2
    exit 1
}

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        die "$ERR_NOT_ROOT"
    fi
}

validate_mac() {
    if [[ ! "$1" =~ $MAC_RE ]]; then
        die "invalid address '$1' (expected AA:BB:CC:DD:EE:FF)"
    fi
}

conn_name() {
    # nmcli connection names can't contain colons; sanitize the MAC.
    echo "${PAN_CONN_PREFIX}-${1//:/}"
}

lookup_iface() {
    # Which network interface a given nmcli connection is bound to.
    # Empty if the connection isn't up or doesn't exist.
    nmcli -g GENERAL.DEVICES connection show "$1" 2>/dev/null | head -1
}

# Reads one "key=value" line out of the state file.
read_state_value() {
    local key="$1" file="$2"
    [[ -f "$file" ]] || return 0
    awk -F'=' -v k="$key" '$1 == k { print substr($0, length(k) + 2) }' "$file"
}

write_state_atomically() {
    local tmpfile
    tmpfile="$(mktemp "${STATE_FILE}.XXXXXX")"
    cat > "$tmpfile"
    mv "$tmpfile" "$STATE_FILE"
}

reject_unexpected_pairings() {
    # bluetoothctl's "pairable"/"discoverable" states are controller-
    # wide, not scoped to one MAC address -- so during the window
    # they're on, ANY nearby device (phone, laptop, anything) could
    # pair with the device, not just the one we're trying to pair with.
    # This is the hard stop for that: once pairing is done, remove
    # anything that paired that ISN'T the one address we expected, so
    # no other device is left trusted.
    local expected="$1"
    local line dev
    while IFS= read -r line; do
        dev="$(awk '{print $2}' <<< "$line")"
        if [[ -n "$dev" && "$dev" != "$expected" ]]; then
            log_action "SECURITY: unexpected device $dev paired during the pairing window (expected only $expected) — removing it"
            bluetoothctl untrust "$dev" 2>/dev/null || true
            bluetoothctl remove "$dev" 2>/dev/null || true
        fi
    done < <(bluetoothctl devices Paired 2>/dev/null)
}

cmd_up() {
    local addr="$1"
    local conn
    conn="$(conn_name "$addr")"

    # Hard cap: only 1 classic-BT connection at a time. A DIFFERENT
    # device is rejected outright. The same device (already active)
    # should never reach here — handle_enable_bt_network_write's own
    # bt_network_up guard prevents duplicate writes — but if it somehow
    # does, the iptables -I call below would add a duplicate ACCEPT rule
    # that cmd_down only partially removes, so the Python-side guard is
    # load-bearing.
    local active_addr
    active_addr="$(read_state_value "$STATE_KEY_ADDR" "$STATE_FILE")"
    if [[ -n "$active_addr" && "$active_addr" != "$addr" ]]; then
        log_action "up: rejected $addr — a session is already active (max 1 connection)"
        die "BT already active for another device — only 1 connection at a time"
    fi

    # ERR trap: fires if any command below exits non-zero while set -e
    # is active. Undoes BT state (untrust/remove the device, turn off
    # discoverability) so no pre-trusted device is left dangling after
    # a failed 'up'. Cleared explicitly before any deliberate cmd_down
    # call (which is comprehensive) and at the end of the success path.
    local _bt_trusted=false
    _cmd_up_err_cleanup() {
        bluetoothctl discoverable off 2>/dev/null || true
        bluetoothctl pairable off 2>/dev/null || true
        if [[ "$_bt_trusted" == "true" ]]; then
            bluetoothctl untrust "$addr" 2>/dev/null || true
            bluetoothctl remove "$addr" 2>/dev/null || true
        fi
    }
    trap '_cmd_up_err_cleanup' ERR

    bluetoothctl power on
    # Best-effort backstop: auto-close discoverability even if the
    # explicit "off" call below never runs (e.g. script killed
    # mid-way) — not fatal if unsupported.
    bluetoothctl discoverable-timeout "$BT_DISCOVERABLE_TIMEOUT" 2>/dev/null || true
    bluetoothctl pairable on
    bluetoothctl discoverable on

    # Pairing may require a confirmation on the phone itself — best
    # effort here; failure is logged, not fatal, since the actual
    # accept/reject happens asynchronously on the phone side.
    timeout "$BT_PAIR_TIMEOUT" bluetoothctl pair "$addr" || log_action "up: pair($addr) returned non-zero or timed out (may already be paired, or awaiting phone confirmation)"
    timeout "$BT_TRUST_TIMEOUT" bluetoothctl trust "$addr"
    _bt_trusted=true
    timeout "$BT_CONNECT_TIMEOUT" bluetoothctl connect "$addr"

    # Radio should not stay visible/open longer than needed to
    # establish the link (Rule 8 — minimal standing exposure).
    bluetoothctl discoverable off
    bluetoothctl pairable off

    # Hard stop: remove any OTHER device that managed to pair during
    # the window above — only the expected address may end up trusted.
    reject_unexpected_pairings "$addr"

    # Idempotent: ignore "already exists" if a prior session left a
    # stale profile of the same name.
    nmcli connection add type bluetooth ifname '*' \
        bluetooth.type panu bluetooth.bdaddr "$addr" \
        con-name "$conn" 2>/dev/null || true
    timeout "$NMCLI_UP_TIMEOUT" nmcli connection up "$conn"

    local iface
    iface="$(lookup_iface "$conn")"
    if [[ -z "$iface" ]]; then
        trap - ERR
        log_action "up: FAILED to determine network interface for '$conn' — tearing back down (fail safe: never leave SSH reachable without a known, lockable interface)"
        cmd_down "$addr"
        die "no PAN interface found for $addr — torn back down"
    fi

    # Hard stop: SSH is dropped everywhere by default (provision.yml). This
    # is the ONE place that opens it — narrowly, only on this exact
    # interface, only for as long as this exact session is up. Nobody
    # who hasn't gone through BLE auth + this script can ever reach
    # sshd at all.
    if ! iptables -I INPUT 1 -i "$iface" -p tcp --dport "$SSH_PORT" -j ACCEPT; then
        trap - ERR
        log_action "up: FAILED to open SSH firewall rule for $iface — tearing back down (fail safe)"
        cmd_down "$addr"
        die "SSH firewall rule failed for $addr — torn back down"
    fi

    # Record addr/conn/iface for cmd_down and the NM dispatcher.
    {
        echo "${STATE_KEY_ADDR}=$addr"
        echo "${STATE_KEY_CONN}=$conn"
        echo "${STATE_KEY_IFACE}=$iface"
    } | write_state_atomically

    trap - ERR

    # BLE and classic BT never run at the same time (stated platform
    # constraint — avoids radio contention on the shared combo chip).
    # Dispatched via systemd-run rather than a direct `systemctl stop`:
    # this script runs as a descendant of $BLE_SERVICE's own process
    # tree (invoked via sudo from ble-gatt-service.py, which IS that
    # service) — a direct `systemctl stop $BLE_SERVICE` from inside
    # that same cgroup risks this very script being SIGTERM'd
    # by its own stop request before it finishes exiting, which would
    # make Python's subprocess.run see a killed/non-zero exit and
    # wrongly treat an otherwise-successful "up" as a failure.
    # systemd-run launches the stop as its own independent transient
    # unit, outside this process's cgroup, avoiding that race.
    # UNVERIFIED IN THIS SANDBOX: no real systemd/BlueZ instance here
    # to confirm against; written against systemd-run's documented
    # decoupling behavior. Confirm on real hardware before trusting it
    # unattended.
    systemd-run --no-block --quiet --collect "$SYSTEMCTL" stop "$BLE_SERVICE" \
        || log_action "up: WARNING - could not schedule 'systemctl stop $BLE_SERVICE' (BLE may remain running alongside classic BT)"

    # Hard session cap: tear down automatically after MAX_SESSION_SECONDS
    # regardless of activity.
    # UNVERIFIED IN THIS SANDBOX: same systemd-run caveat as above.
    systemd-run --no-block --collect \
        --on-active="${MAX_SESSION_SECONDS}s" \
        --unit="${SESSION_UNIT_PREFIX}${addr//:/}" \
        --description="$APP_NAME session hard cap for $addr" \
        "$SCRIPT_DIR/enable-bt-network.sh" down "$addr" \
        || log_action "up: WARNING - could not start session timeout timer (session may stay up past the ${MAX_SESSION_SECONDS}s hard cap)"

    log_action "up: PAN connected to $addr (nmcli '$conn', iface '$iface') — SSH opened on $iface, BLE stopped, session timer ${MAX_SESSION_SECONDS}s started"
    echo "$MSG_BT_UP: $addr"
}

cmd_down() {
    local addr="$1"
    local conn
    conn="$(conn_name "$addr")"

    # Remove the SSH-allow rule before the connection (and its
    # interface) disappears. Prefer the recorded interface (exact);
    # fall back to a live lookup if the state file is missing/stale.
    local iface=""
    if [[ "$(read_state_value "$STATE_KEY_ADDR" "$STATE_FILE")" == "$addr" ]]; then
        iface="$(read_state_value "$STATE_KEY_IFACE" "$STATE_FILE")"
    fi
    if [[ -z "$iface" ]]; then
        iface="$(lookup_iface "$conn")"
    fi
    if [[ -n "$iface" ]]; then
        iptables -D INPUT -i "$iface" -p tcp --dport "$SSH_PORT" -j ACCEPT 2>/dev/null || true
    else
        log_action "down: could not determine interface for $addr — check 'iptables -L INPUT -n -v' manually for a leftover SSH-allow rule"
    fi

    nmcli connection down "$conn" 2>/dev/null || true
    nmcli connection delete "$conn" 2>/dev/null || true

    bluetoothctl disconnect "$addr" 2>/dev/null || true
    # Fully forget the device — no persistent trust survives a
    # session, matching the decoupled BLE model (Rule 5/8).
    bluetoothctl untrust "$addr" 2>/dev/null || true
    bluetoothctl remove "$addr" 2>/dev/null || true

    bluetoothctl discoverable off 2>/dev/null || true
    bluetoothctl pairable off 2>/dev/null || true

    # Only clear the marker if it's still this device's — never wipe
    # another device's active marker due to a stale/mistaken "down".
    if [[ "$(read_state_value "$STATE_KEY_ADDR" "$STATE_FILE")" == "$addr" ]]; then
        rm -f "$STATE_FILE"
    fi

    # Cancel the session hard-cap timer if it hasn't fired yet.
    # No-op and silent if it already fired (which is fine — idempotent).
    systemctl stop "${SESSION_UNIT_PREFIX}${addr//:/}.timer" 2>/dev/null || true

    # Restart BLE now that classic BT is down. Goes through systemd-run
    # for the same cgroup-decoupling reason explained in cmd_up: callers
    # may be descendants of $BLE_SERVICE itself (ble-gatt-service.py
    # disconnect path), and a direct systemctl start from inside that
    # cgroup would race with the service's own lifecycle.
    systemd-run --no-block --quiet --collect "$SYSTEMCTL" start "$BLE_SERVICE" \
        || log_action "down: WARNING - could not schedule 'systemctl start $BLE_SERVICE' (BLE may stay stopped until the next manual 'systemctl start $BLE_SERVICE')"

    log_action "down: torn down $addr (nmcli '$conn' removed, pairing forgotten, SSH rule removed, session timer cancelled, BLE restarted)"
    echo "$MSG_BT_DOWN: $addr"
}

cmd_teardown() {
    [[ -f "$STATE_FILE" ]] || { log_action "teardown: no active session — nothing to do"; return 0; }

    local addr conn iface
    addr="$(read_state_value "$STATE_KEY_ADDR"  "$STATE_FILE")"
    conn="$(read_state_value "$STATE_KEY_CONN"  "$STATE_FILE")"
    iface="$(read_state_value "$STATE_KEY_IFACE" "$STATE_FILE")"

    # Remove the SSH-allow rule using the recorded interface.
    if [[ -n "$iface" ]]; then
        iptables -D INPUT -i "$iface" -p tcp --dport "$SSH_PORT" -j ACCEPT 2>/dev/null || true
    else
        log_action "teardown: iface not in state file — check 'iptables -L INPUT -n -v' for a leftover SSH-allow rule"
    fi

    nmcli connection down   "$conn" 2>/dev/null || true
    nmcli connection delete "$conn" 2>/dev/null || true

    # bluetoothctl requires a specific address — unavoidable here.
    if [[ -n "$addr" ]]; then
        bluetoothctl disconnect  "$addr" 2>/dev/null || true
        bluetoothctl untrust     "$addr" 2>/dev/null || true
        bluetoothctl remove      "$addr" 2>/dev/null || true
    fi
    bluetoothctl discoverable off 2>/dev/null || true
    bluetoothctl pairable     off 2>/dev/null || true

    rm -f "$STATE_FILE"

    # Glob match — no address needed to find or cancel the timer.
    systemctl stop "${SESSION_UNIT_PREFIX}*.timer" 2>/dev/null || true

    systemd-run --no-block --quiet --collect "$SYSTEMCTL" start "$BLE_SERVICE" \
        || log_action "teardown: WARNING - could not start BLE service"

    log_action "teardown: session ended (conn='$conn', iface='$iface') — BLE restarted"
    echo "$MSG_BT_DOWN"
}

require_root

case "${1:-}" in
    up)       [[ $# -eq 2 ]] || die "$USAGE_UP"; validate_mac "$2"; cmd_up "$2" ;;
    down)     [[ $# -eq 2 ]] || die "$USAGE_DOWN"; validate_mac "$2"; cmd_down "$2" ;;
    teardown) [[ $# -eq 1 ]] || die "usage: teardown"; cmd_teardown ;;
    *)
        echo "Usage: $0 $USAGE_GENERAL" >&2
        exit 1
        ;;
esac
