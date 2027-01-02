#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# manage-users.sh
#
# Account management for Welkin. There is exactly one super admin — the SSH
# account created via Raspberry Pi Imager at initial setup. Only the super
# admin (sudo group member) can run this script. Viewer accounts can SSH in
# and read decoder data but have no sudo and cannot make system changes.
# This script makes no authentication decision itself (Rule 2).
#
# Usage:
#   manage-users.sh add-viewer     <account>
#   manage-users.sh remove         <account>
#   manage-users.sh disable        <account>
#   manage-users.sh enable         <account>
#   manage-users.sh reset-password <account>
#
# Must be run as root.

set -euo pipefail
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

_COMMON_CONFIG="/opt/welkin/common/common-config.json"
if [[ ! -f "${_COMMON_CONFIG}" ]]; then
    _COMMON_CONFIG="${SCRIPT_DIR}/../../common/common-config.json"
fi

# Root check first so we fail before running any subprocess.
[[ "$EUID" -eq 0 ]] || { echo "manage-users: must be run as root" >&2; exit 1; }

_WELKIN_SSH_GROUP="welkin-ssh"

NAME_MAX_LEN=32
NAME_RE="^[a-z][a-z0-9_-]{0,$(( NAME_MAX_LEN - 1 ))}$"
LOG_FILE="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(c['logging']['setup_audit_log'])" "${_COMMON_CONFIG}" 2>/dev/null || echo '/var/log/welkin/setup-audit.log')"

LOG_TIMESTAMP_FMT="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(c.get('logging',{}).get('timestamp_fmt','%Y-%m-%dT%H:%M:%S'))" "${_COMMON_CONFIG}" 2>/dev/null || echo '%Y-%m-%dT%H:%M:%S')"

log_action() {
    local level="$1" msg="$2"
    mkdir -p "$(dirname "$LOG_FILE")"
    printf '%s | %s | %s\n' "$(date -u +"$LOG_TIMESTAMP_FMT")" "$level" "$msg" >> "$LOG_FILE"
}

die() {
    echo "manage-users: $1" >&2
    exit 1
}

validate_account() {
    local account="$1"
    if [[ -z "$account" ]]; then
        die "account name cannot be empty"
    fi
    if [[ ! "$account" =~ $NAME_RE ]]; then
        die "invalid account name '$account' — a-z/0-9/_/- only, starts with a letter, max ${NAME_MAX_LEN} chars"
    fi
}

account_exists() {
    getent passwd -- "$1" >/dev/null 2>&1
}

is_admin_account() {
    # The super admin is identified by sudo group membership — set once at
    # provisioning (Pi Imager) and never changed by this script. Viewers have
    # welkin-ssh only, no sudo.
    id -nG -- "$1" 2>/dev/null | tr ' ' '\n' | grep -qx "sudo"
}

set_password_interactive() {
    local account="$1"
    echo "Setting password for $account:"
    if ! passwd -- "$account"; then
        die "password not set for '$account' — passwd rejected or interrupted"
    fi
}

cmd_add_viewer() {
    local account="$1"
    validate_account "$account"
    if account_exists "$account"; then
        die "account '$account' already exists"
    fi
    useradd -m -s /bin/bash -G "${_WELKIN_SSH_GROUP}" -- "$account"
    set_password_interactive "$account"
    log_action INFO "add-viewer: created viewer account $account (SSH/read-only, no sudo)"
    echo "Viewer account '$account' created."
    echo "They can SSH in and view decoder data but cannot make system changes."
}

try_remove_one() {
    local acct="$1" err="" home_dir=""
    home_dir="$(getent passwd -- "$acct" 2>/dev/null | cut -d: -f6)"
    if [[ -z "$home_dir" ]]; then
        echo "manage-users: WARNING: could not determine home directory for '$acct' — none found in /etc/passwd" >&2
    fi
    if userdel -r -- "$acct" 2>/dev/null; then
        return 0
    fi
    if err="$(userdel -- "$acct" 2>&1)"; then
        if [[ -n "$home_dir" && -d "$home_dir" ]]; then
            echo "manage-users: WARNING: '$acct' removed but home directory '$home_dir' was not deleted (userdel -r failed). Remove it manually: rm -rf '$home_dir'" >&2
            log_action WARN "remove: deleted $acct but home directory $home_dir not removed — delete manually"
        fi
        return 0
    fi
    if echo "$err" | grep -qi "does not exist"; then
        if [[ -n "$home_dir" && -d "$home_dir" ]]; then
            echo "manage-users: WARNING: '$acct' removed but home directory '$home_dir' was not deleted (userdel -r partial failure). Remove it manually: rm -rf '$home_dir'" >&2
            log_action WARN "remove: deleted $acct but home directory $home_dir not removed — delete manually"
        fi
        return 0
    fi
    echo "manage-users: could not remove '$acct': $err" >&2
    echo "manage-users: '$acct' may have an active session — log out (or reboot) then retry" >&2
    return 1
}

cmd_remove() {
    local account="$1"
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    if is_admin_account "$account"; then
        log_action ERROR "remove: rejected — '$account' is the admin SSH account; use reset-password to change credentials"
        die "'$account' is the admin SSH account and cannot be removed — use 'reset-password $account' to change its password"
    fi
    if try_remove_one "$account"; then
        log_action INFO "remove: deleted $account"
        echo "Removed '$account'"
    else
        die "'$account' could not be removed (see above) — re-run once resolved"
    fi
}

cmd_disable() {
    local account="$1" current_hash=""
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    if is_admin_account "$account"; then
        log_action ERROR "disable: rejected — '$account' is the admin SSH account; use reset-password to change credentials"
        die "'$account' is the admin SSH account and cannot be disabled — use 'reset-password $account' to change its password"
    fi
    current_hash="$(getent shadow -- "$account" 2>/dev/null | cut -d: -f2)"
    if [[ "${current_hash:0:1}" == "!" ]]; then
        echo "Account '$account' is already disabled — no change made."
        return 0
    fi
    usermod -L -- "$account"
    log_action INFO "disable: locked $account"
    echo "Account '$account' disabled (password locked)"
}

cmd_enable() {
    local account="$1" shadow_hash="" underlying_hash=""
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    shadow_hash="$(getent shadow -- "$account" 2>/dev/null | cut -d: -f2)"
    underlying_hash="${shadow_hash#!}"
    if [[ -z "$underlying_hash" || "$underlying_hash" == "*" || "$underlying_hash" == "!" ]]; then
        echo "manage-users: WARNING: '$account' has no usable password hash (shadow field: '${shadow_hash:-empty}'). Unlocking will succeed but PAM will still reject any login. Run 'reset-password $account' first." >&2
        log_action WARN "enable: $account has unusable underlying hash (shadow: '${shadow_hash:-empty}') — unlock will proceed but logins will still fail; run reset-password"
    fi
    usermod -U -- "$account"
    log_action INFO "enable: unlocked $account"
    echo "Account '$account' enabled (password unlocked)"
}

cmd_reset_password() {
    local account="$1"
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    local _shadow_hash
    _shadow_hash="$(getent shadow -- "$account" 2>/dev/null | cut -d: -f2)"
    if [[ "${_shadow_hash:0:1}" == "!" ]]; then
        echo "manage-users: WARNING: '$account' is currently disabled. Resetting the password will re-enable it. Run 'disable $account' again afterward if you want to keep it locked." >&2
        log_action WARN "reset-password: $account is currently locked — password reset will unlock it"
    fi
    set_password_interactive "$account"
    log_action INFO "reset-password: password changed for $account"
}

case "${1:-}" in
    add-viewer)     [[ $# -eq 2 ]] || die "usage: add-viewer <account>"; cmd_add_viewer "$2" ;;
    remove)         [[ $# -eq 2 ]] || die "usage: remove <account>"; cmd_remove "$2" ;;
    disable)        [[ $# -eq 2 ]] || die "usage: disable <account>"; cmd_disable "$2" ;;
    enable)         [[ $# -eq 2 ]] || die "usage: enable <account>"; cmd_enable "$2" ;;
    reset-password) [[ $# -eq 2 ]] || die "usage: reset-password <account>"; cmd_reset_password "$2" ;;
    *)
        echo "Usage: $0 <command> [args]" >&2
        echo "  Commands: add-viewer <account>" >&2
        echo "            remove <account>" >&2
        echo "            disable <account>" >&2
        echo "            enable <account>" >&2
        echo "            reset-password <account>" >&2
        exit 1
        ;;
esac
