#!/usr/bin/env bash
#
# check-idle-network.sh
#
# Run periodically (every 60s, via welkin-idle-check.timer — Rule 13)
# as root. Detects when the classic-BT PAN connection enable-bt-network.sh
# brought up has carried no traffic for 5 minutes and, if so, tears it
# down — which also restarts BLE (enable-bt-network.sh's cmd_down does
# both, so this script's only job is deciding WHEN, never HOW).
#
# "Idle" is measured by interface byte counters, not BLE/GATT activity
# or SSH-session liveness — deliberately: once a package download
# finishes, dpkg's own unpack/configure work needs no network at all,
# so a byte-counter check correctly does NOT treat a package install
# as idle during its download phase, and naturally goes quiet once the
# download is done — at which point tearing down is correctly judged
# safe for the NETWORK's purposes.
#
# On top of the 5-minute idle rule there is also a hard ceiling
# (MAX_SESSION_SECONDS, default 60 min) on how long a session may stay
# up AT ALL, which overrides even an active apt/dpkg install. This
# device is battery-powered (portable use), so "busy" isn't a license
# to run forever — deliberately NOT mitigated with a persistent
# detached session (tmux/screen) either: on this hardware, a session
# surviving a dropped connection also means a forgotten/runaway
# command keeps drawing power with nothing left to ever stop it. A
# dropped connection killing whatever was running is treated as a
# feature here, not a gap to paper over.
#
# No action is taken (and nothing is logged as an error) when classic
# BT isn't active at all right now — that's the overwhelmingly common
# case every time this timer fires, not a failure.
#
# Deliberately NOT part of the Rule 13 BLE-service-account privilege
# model: this takes no attacker-reachable input at all (no BLE, no
# network payloads — only local interface byte counters and a state
# file this project's own enable-bt-network.sh wrote), so it runs as
# root directly via its own systemd timer+service, rather than adding
# new sudo/privilege surface to welkin-blesvc for something unrelated
# to BLE input handling.
#
# UNVERIFIED IN THIS SANDBOX: no real network-manager-managed
# Bluetooth PAN interface exists here to test the interface-vanished
# path against. The byte-counter idle-detection logic itself IS tested
# (see its own test harness) against fake stats files standing in for
# /sys/class/net/<iface>/statistics/.

set -euo pipefail

# Pin to UTF-8 explicitly -- this runs from a systemd timer (its own
# minimal environment), not an interactive shell with a locale set.
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$SCRIPT_DIR/../log"
LOG_FILE="$LOG_DIR/check-idle-network.log"
ENABLE_BT_SCRIPT="$SCRIPT_DIR/enable-bt-network.sh"

# Overridable only for testing — production always uses the real
# paths. Never set these in the real deployment.
IDLE_STATE_FILE="${WELKIN_IDLE_STATE_FILE:-$LOG_DIR/idle-state}"
NET_STATS_DIR="${WELKIN_NET_STATS_DIR:-/sys/class/net}"

readonly IDLE_THRESHOLD_SECONDS=300   # 5 minutes

# Hard ceiling on how long classic BT may stay up AT ALL, regardless
# of traffic or an active apt/dpkg install -- this device is battery-
# operated (portable use), so "busy" isn't a license to run forever.
# Overridable only for testing (never set in production).
readonly MAX_SESSION_SECONDS="${WELKIN_MAX_SESSION_SECONDS:-3600}"   # 60 minutes

log_action() {
    mkdir -p "$LOG_DIR"
    printf '%s | %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$1" >> "$LOG_FILE"
}

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        echo "check-idle-network: must be run as root" >&2
        exit 1
    fi
}

# Reads a simple "key=value" state file into the shell's own
# variables via the variable names given as args, e.g.
# read_state_var addr ADDR reads the "addr=" line into $ADDR.
read_state_value() {
    local key="$1" file="$2"
    awk -F'=' -v k="$key" '$1 == k { print substr($0, length(k) + 2) }' "$file"
}

# True if apt/dpkg is actually doing something right now -- the one
# legitimate reason the network can be quiet well past 5 minutes while
# the device is still genuinely busy (download finished; the
# unpack/configure phase needs no network at all). Checked only at
# the moment we'd otherwise conclude "idle", so a long install is
# never torn down out from under -- overridable for testing via
# WELKIN_PKGMGMT_PGREP_BIN (never set in production).
PGREP_BIN="${WELKIN_PKGMGMT_PGREP_BIN:-pgrep}"
package_management_busy() {
    # 1. One of the well-known process names (apt truncates
    #    "unattended-upgrade" to 15 chars in /proc/<pid>/comm, which
    #    is what pgrep matches against here).
    if "$PGREP_BIN" -x 'apt|apt-get|dpkg|unattended-upgr' >/dev/null 2>&1; then
        return 0
    fi
    # 2. Backstop: dpkg's own frontend lock is held, in case something
    #    wraps apt/dpkg under a different process name this list
    #    doesn't know about.
    if command -v fuser >/dev/null 2>&1 && fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; then
        return 0
    fi
    return 1
}

main() {
    require_root

    if [[ ! -f "$IDLE_STATE_FILE" ]]; then
        # Classic BT isn't active right now (or idle-tracking was
        # never started for this session) — nothing to do. The
        # normal, common case on most invocations.
        exit 0
    fi

    local addr iface stored_rx stored_tx last_active started_at
    addr="$(read_state_value addr "$IDLE_STATE_FILE")"
    iface="$(read_state_value iface "$IDLE_STATE_FILE")"
    stored_rx="$(read_state_value rx_bytes "$IDLE_STATE_FILE")"
    stored_tx="$(read_state_value tx_bytes "$IDLE_STATE_FILE")"
    last_active="$(read_state_value last_active "$IDLE_STATE_FILE")"
    started_at="$(read_state_value started_at "$IDLE_STATE_FILE")"

    if [[ -z "$addr" || -z "$iface" || -z "$stored_rx" || -z "$stored_tx" || -z "$last_active" || -z "$started_at" ]]; then
        log_action "state file '$IDLE_STATE_FILE' is malformed/incomplete — removing it and restarting BLE defensively (Rule 16: fail safe, not silently wrong)"
        rm -f "$IDLE_STATE_FILE"
        systemd-run --no-block --quiet --collect /bin/systemctl start welkin-ble \
            || log_action "WARNING: could not schedule 'systemctl start welkin-ble' after a malformed state file"
        exit 0
    fi

    # Hard cap: takes priority over everything else below, including
    # an active apt/dpkg install -- on battery-powered hardware, a
    # genuinely long task still has to yield eventually rather than
    # hold the radio (and whatever's driving it) open indefinitely.
    local session_age=$(( $(date +%s) - started_at ))
    if (( session_age >= MAX_SESSION_SECONDS )); then
        log_action "session for $addr has been open ${session_age}s (hard cap ${MAX_SESSION_SECONDS}s) — tearing down regardless of activity (battery-conservation ceiling)"
        "$ENABLE_BT_SCRIPT" down "$addr" || log_action "WARNING: enable-bt-network.sh down failed during hard-cap teardown for $addr"
        exit 0
    fi

    local rx_file="$NET_STATS_DIR/$iface/statistics/rx_bytes"
    local tx_file="$NET_STATS_DIR/$iface/statistics/tx_bytes"

    if [[ ! -r "$rx_file" || ! -r "$tx_file" ]]; then
        # The interface is gone — the PAN connection already died on
        # its own (phone walked away, radio off, etc.), outside of
        # this timer's own idle decision. Tear down through the one
        # authoritative path (enable-bt-network.sh down) so state
        # cleanup and the BLE restart happen exactly the same way as
        # a normal idle-triggered teardown — never duplicated here.
        log_action "interface '$iface' no longer exists for $addr — PAN connection already gone; tearing down/restarting BLE"
        "$ENABLE_BT_SCRIPT" down "$addr" || log_action "WARNING: enable-bt-network.sh down failed during vanished-interface cleanup for $addr"
        exit 0
    fi

    local current_rx current_tx now
    current_rx="$(cat "$rx_file")"
    current_tx="$(cat "$tx_file")"
    now="$(date +%s)"

    if [[ "$current_rx" != "$stored_rx" || "$current_tx" != "$stored_tx" ]]; then
        # Traffic moved since the last check — still active. Update
        # the stored counters and reset the idle clock.
        {
            echo "addr=$addr"
            echo "conn=$(read_state_value conn "$IDLE_STATE_FILE")"
            echo "iface=$iface"
            echo "rx_bytes=$current_rx"
            echo "tx_bytes=$current_tx"
            echo "last_active=$now"
            echo "started_at=$started_at"
        } > "$IDLE_STATE_FILE"
        exit 0
    fi

    local idle_for=$(( now - last_active ))
    if (( idle_for >= IDLE_THRESHOLD_SECONDS )); then
        if package_management_busy; then
            # Network is quiet, but apt/dpkg is actually working (e.g.
            # a package's unpack/configure phase, which needs no
            # network) -- defer the teardown and reset the clock, as
            # if this tick were traffic. Checked again every 60s, so
            # this keeps deferring for as long as the install runs.
            log_action "idle for ${idle_for}s but apt/dpkg is active — deferring teardown for $addr"
            {
                echo "addr=$addr"
                echo "conn=$(read_state_value conn "$IDLE_STATE_FILE")"
                echo "iface=$iface"
                echo "rx_bytes=$current_rx"
                echo "tx_bytes=$current_tx"
                echo "last_active=$now"
                echo "started_at=$started_at"
            } > "$IDLE_STATE_FILE"
            exit 0
        fi
        log_action "idle for ${idle_for}s (threshold ${IDLE_THRESHOLD_SECONDS}s) — tearing down $addr and restarting BLE"
        "$ENABLE_BT_SCRIPT" down "$addr" || log_action "WARNING: enable-bt-network.sh down failed during idle-triggered teardown for $addr"
    fi
    # Else: quiet, but not past the threshold yet — no action, and
    # deliberately no log line either (this runs every 60s; logging
    # every ordinary "not idle yet" tick would make the log file
    # noise, not signal).
}

main
