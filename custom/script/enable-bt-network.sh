#!/usr/bin/env bash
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
# convention: "up" stops the whole welkin-ble systemd service (nobody
# can reach the BLE auth gate at all while classic BT is active), and
# "down" restarts it. "up" also starts a periodic idle-checker timer
# (welkin-idle-check.timer, every 60s) that watches this connection's
# traffic and calls this script's own "down" once it's been quiet for
# 5 minutes — "down" stops that timer again, so it's never polling
# when there's nothing to watch.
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

# Single state file, shared with check-idle-network.sh (same path,
# same key=value format) — found while wiring the two together that
# writing two separate "is classic BT up" files here would just be
# the same single-source-of-truth problem this project already fixed
# once before (RULES.md / the PAM-service-name finding). One file:
# addr, conn, iface, rx_bytes, tx_bytes, last_active.
STATE_FILE="$LOG_DIR/idle-state"

CONN_PREFIX="welkin-pan"
MAC_RE='^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$'

# Port SSH is restricted to (site.yml's firewall baseline drops this
# on every interface except loopback by default — see below).
SSH_PORT=22

log_action() {
    mkdir -p "$LOG_DIR"
    printf '%s | %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$1" >> "$LOG_FILE"
}

die() {
    echo "enable-bt-network: $1" >&2
    exit 1
}

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        die "must be run as root"
    fi
}

validate_mac() {
    if [[ ! "$1" =~ $MAC_RE ]]; then
        die "'$1' is not a valid Bluetooth address (expected AA:BB:CC:DD:EE:FF)"
    fi
}

conn_name() {
    # nmcli connection names can't contain colons; sanitize the MAC.
    echo "${CONN_PREFIX}-${1//:/}"
}

lookup_iface() {
    # Which network interface a given nmcli connection is bound to.
    # Empty if the connection isn't up or doesn't exist.
    nmcli -g GENERAL.DEVICES connection show "$1" 2>/dev/null | head -1
}

# Reads one "key=value" line out of the state file. Same format and
# same parsing approach as check-idle-network.sh's read_state_value —
# kept identical on purpose so the one file format has one reader
# pattern, not two that could silently drift apart.
read_state_value() {
    local key="$1" file="$2"
    [[ -f "$file" ]] || return 0
    awk -F'=' -v k="$key" '$1 == k { print substr($0, length(k) + 2) }' "$file"
}

reject_unexpected_pairings() {
    # bluetoothctl's "pairable"/"discoverable" states are controller-
    # wide, not scoped to one MAC address -- so during the window
    # they're on, ANY nearby device (phone, laptop, anything) could
    # pair with the Pi, not just the one we're trying to pair with.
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

    # Hard cap: only 1 classic-BT connection at a time. If one is
    # already up for a DIFFERENT device, refuse this one outright
    # rather than letting nmcli bring up a second parallel PAN link.
    # Same device calling "up" again (already active) is harmless and
    # falls through below.
    local active_addr
    active_addr="$(read_state_value addr "$STATE_FILE")"
    if [[ -n "$active_addr" && "$active_addr" != "$addr" ]]; then
        log_action "up: rejected $addr — classic BT already active for $active_addr (max 1 connection)"
        die "classic Bluetooth already active for another device ($active_addr) — only 1 connection allowed at a time"
    fi

    bluetoothctl power on
    # Best-effort backstop: auto-close discoverability even if the
    # explicit "off" call below never runs (e.g. script killed
    # mid-way) — not fatal if unsupported.
    bluetoothctl discoverable-timeout 10 2>/dev/null || true
    bluetoothctl pairable on
    bluetoothctl discoverable on

    # Pairing may require a confirmation on the phone itself — best
    # effort here; failure is logged, not fatal, since the actual
    # accept/reject happens asynchronously on the phone side.
    bluetoothctl pair "$addr" || log_action "up: pair($addr) returned non-zero (may already be paired, or awaiting phone confirmation)"
    bluetoothctl trust "$addr"
    bluetoothctl connect "$addr"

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
    nmcli connection up "$conn"

    local iface
    iface="$(lookup_iface "$conn")"
    if [[ -z "$iface" ]]; then
        log_action "up: FAILED to determine network interface for '$conn' — tearing back down (fail safe: never leave SSH reachable without a known, lockable interface)"
        cmd_down "$addr"
        die "could not determine the PAN interface for $addr — connection torn back down"
    fi

    # Hard stop: SSH is dropped everywhere by default (site.yml). This
    # is the ONE place that opens it — narrowly, only on this exact
    # interface, only for as long as this exact session is up. Nobody
    # who hasn't gone through BLE auth + this script can ever reach
    # sshd at all.
    if ! iptables -I INPUT 1 -i "$iface" -p tcp --dport "$SSH_PORT" -j ACCEPT; then
        log_action "up: FAILED to open SSH firewall rule for $iface — tearing back down (fail safe)"
        cmd_down "$addr"
        die "could not open SSH access for $addr (firewall rule insert failed) — connection torn back down"
    fi

    # Idle-tracking state for check-idle-network.sh. Best-effort: if
    # the byte counters can't be read, idle-tracking just won't work
    # for this session (logged) — never block a successful "up" on it,
    # the network itself is already correctly up at this point.
    local rx="" tx="" session_start
    session_start="$(date +%s)"
    if [[ -r "/sys/class/net/$iface/statistics/rx_bytes" ]]; then
        rx="$(cat "/sys/class/net/$iface/statistics/rx_bytes")"
        tx="$(cat "/sys/class/net/$iface/statistics/tx_bytes")"
    fi
    if [[ -n "$rx" ]]; then
        {
            echo "addr=$addr"
            echo "conn=$conn"
            echo "iface=$iface"
            echo "rx_bytes=$rx"
            echo "tx_bytes=$tx"
            echo "last_active=$session_start"
            echo "started_at=$session_start"
        } > "$STATE_FILE"
    else
        log_action "up: could not read byte counters for '$iface' — idle-tracking NOT active this session (auto-restart of BLE on idle won't happen; manual 'down' still works)"
        printf 'addr=%s\nconn=%s\niface=%s\nstarted_at=%s\n' "$addr" "$conn" "$iface" "$session_start" > "$STATE_FILE"
    fi

    # BLE and classic BT never run at the same time (stated platform
    # constraint — avoids radio contention on the shared combo chip).
    # Dispatched via systemd-run rather than a direct `systemctl stop`:
    # this script runs as a descendant of welkin-ble.service's own
    # process tree (invoked via sudo from ble-gatt-service.py, which
    # IS that service) — a direct `systemctl stop welkin-ble` from
    # inside that same cgroup risks this very script being SIGTERM'd
    # by its own stop request before it finishes exiting, which would
    # make Python's subprocess.run see a killed/non-zero exit and
    # wrongly treat an otherwise-successful "up" as a failure.
    # systemd-run launches the stop as its own independent transient
    # unit, outside this process's cgroup, avoiding that race.
    # UNVERIFIED IN THIS SANDBOX: no real systemd/BlueZ instance here
    # to confirm against; written against systemd-run's documented
    # decoupling behavior. Confirm on real hardware before trusting it
    # unattended.
    systemd-run --no-block --quiet --collect /bin/systemctl stop welkin-ble \
        || log_action "up: WARNING - could not schedule 'systemctl stop welkin-ble' (BLE may remain running alongside classic BT)"

    # Start the idle-checker timer only now that there's something for
    # it to watch — not a continuously-running background poll. No
    # self-stop race here: this script is not part of
    # welkin-idle-check.timer's own cgroup, so a direct call is safe.
    systemctl start welkin-idle-check.timer \
        || log_action "up: WARNING - could not start welkin-idle-check.timer (classic BT won't auto-restart BLE on idle; manual 'down' still works)"

    log_action "up: PAN connected to $addr (nmcli connection '$conn', iface '$iface') — SSH opened on $iface only, BLE stopped, idle-checker started"
    echo "Bluetooth networking up: $addr"
}

cmd_down() {
    local addr="$1"
    local conn
    conn="$(conn_name "$addr")"

    # Remove the SSH-allow rule before the connection (and its
    # interface) disappears. Prefer the recorded interface (exact);
    # fall back to a live lookup if the state file is missing/stale.
    local iface=""
    if [[ "$(read_state_value addr "$STATE_FILE")" == "$addr" ]]; then
        iface="$(read_state_value iface "$STATE_FILE")"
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
    if [[ "$(read_state_value addr "$STATE_FILE")" == "$addr" ]]; then
        rm -f "$STATE_FILE"
    fi

    # Stop the idle-checker (nothing left to watch) before restarting
    # BLE — no self-stop race, this script isn't part of the timer's
    # own cgroup either way.
    systemctl stop welkin-idle-check.timer \
        || log_action "down: WARNING - could not stop welkin-idle-check.timer (it will just no-op on its next tick with no state file present)"

    # Restart BLE now that classic BT is down. See the matching note
    # in cmd_up for why this goes through systemd-run: not always
    # self-referential (check-idle-network.sh calling this is an
    # independent unit), but ble-gatt-service.py's own disconnect
    # fallback path IS a descendant of welkin-ble.service, so the same
    # precaution applies uniformly here rather than only where it's
    # strictly required.
    systemd-run --no-block --quiet --collect /bin/systemctl start welkin-ble \
        || log_action "down: WARNING - could not schedule 'systemctl start welkin-ble' (BLE may stay stopped until the next manual 'systemctl start welkin-ble')"

    log_action "down: torn down $addr (nmcli connection '$conn' removed, pairing forgotten, SSH rule removed, idle-checker stopped, BLE restarted)"
    echo "Bluetooth networking down: $addr"
}

require_root

case "${1:-}" in
    up)   [[ $# -eq 2 ]] || die "usage: up <phone-bt-address>"; validate_mac "$2"; cmd_up "$2" ;;
    down) [[ $# -eq 2 ]] || die "usage: down <phone-bt-address>"; validate_mac "$2"; cmd_down "$2" ;;
    *)
        echo "Usage: $0 {up|down} <phone-bt-address>" >&2
        exit 1
        ;;
esac
