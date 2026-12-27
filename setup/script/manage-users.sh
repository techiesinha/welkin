#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# manage-users.sh
#
# Admin/viewer account management for the Welkin BLE/SSH access model.
# This script only orchestrates standard Linux account tools — it makes
# no authentication decision itself (Rule 2).
#
# Account model (Rule 7):
#   - Exactly one admin, permanent. Admin requires TWO accounts:
#       <ble-account>  — BLE auth only: nologin shell, no sudo
#       <ssh-account>  — SSH shell: real shell, sudo group
#     Account names are your choice.
#   - Any number of viewers. Viewer requires ONE account:
#       <account>      — BLE auth only: nologin shell, no sudo
#   - Role comes from Linux group membership (admin / viewer).
#     ble-gatt-service.py reads this after a successful PAM auth.
#
# Usage:
#   manage-users.sh add-admin <ble-account> <ssh-account>
#   manage-users.sh add-viewer    <account>
#   manage-users.sh remove        <account>
#
# Must be run as root.

set -euo pipefail
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# These values must match GROUP_ADMIN/GROUP_VIEWER in runtime/app/constants.py
# and the group names created by provision.yml. All three are the authoritative
# single source of truth for their own context (shell, Python, Ansible) — keep
# them in sync if either value ever changes.
GROUP_ADMIN="admin"
GROUP_VIEWER="viewer"
NAME_RE='^[a-z][a-z0-9_-]{0,31}$'
LOG_FILE="/var/log/welkin/setup-audit.log"
LOG_TIMESTAMP_FMT="%Y-%m-%dT%H:%M:%SZ"

log_action() {
    local level="$1" msg="$2"
    mkdir -p "$(dirname "$LOG_FILE")"
    printf '%s | %s | %s\n' "$(date -u +"$LOG_TIMESTAMP_FMT")" "$level" "$msg" >> "$LOG_FILE"
}

die() {
    echo "manage-users: $1" >&2
    exit 1
}

require_root() {
    [[ "$EUID" -eq 0 ]] || die "must be run as root"
}

# Validates a full Linux account name. Rejects empty names, names
# starting with '-' (parsed as flags by useradd/usermod/userdel), and
# names containing '/' (directory-traversal risk in home path construction).
validate_account() {
    local account="$1"
    if [[ -z "$account" ]]; then
        die "account name cannot be empty"
    fi
    # Full account name up to Linux's 32-char limit.
    # Variable unquoted on the right side of =~ deliberately: quoting
    # it makes bash treat it as a literal string, not a regex.
    if [[ ! "$account" =~ $NAME_RE ]]; then
        die "invalid account name '$account' — a-z/0-9/_/- only, starts with a letter, max 32 chars"
    fi
}

account_exists() {
    # '--' protects against an account literally named '--' being parsed
    # as getent's own end-of-options marker rather than a name to look up.
    getent passwd -- "$1" >/dev/null 2>&1
}

admin_exists() {
    local members
    members="$(getent group "$GROUP_ADMIN" | cut -d: -f4)"
    [[ -n "$members" ]]
}

# Hands off entirely to passwd — no credential handling in this script (Rule 2).
set_password_interactive() {
    local account="$1"
    echo "Setting password for $account:"
    if ! passwd -- "$account"; then
        die "password not set for '$account' — passwd rejected or interrupted"
    fi
}

try_remove_one() {
    local acct="$1" err=""
    if userdel -r -- "$acct" 2>/dev/null; then
        return 0
    fi
    if err="$(userdel -- "$acct" 2>&1)"; then
        return 0
    fi
    echo "manage-users: could not remove '$acct': $err" >&2
    echo "manage-users: '$acct' may have an active session — log out (or reboot) then retry" >&2
    return 1
}

cmd_add_admin() {
    local ble_acct="$1" ssh_acct="$2"
    validate_account "$ble_acct"
    validate_account "$ssh_acct"

    if admin_exists; then
        die "admin already exists — run 'remove' on the existing admin accounts first"
    fi

    # BLE auth account: nologin, no sudo, in admin group.
    if account_exists "$ble_acct"; then
        die "$ble_acct already exists"
    fi
    useradd --no-create-home --shell /usr/sbin/nologin -G "$GROUP_ADMIN" -- "$ble_acct"
    set_password_interactive "$ble_acct"
    log_action INFO "add-admin: created $ble_acct (ble auth, group $GROUP_ADMIN)"

    # SSH account: real shell, sudo.
    if account_exists "$ssh_acct"; then
        # Reuse a pre-existing account (e.g. the one created by the device
        # imaging tool during flashing). Verify sudo membership — the one structural
        # requirement — and add it if missing.
        if id -nG -- "$ssh_acct" | tr ' ' '\n' | grep -qx sudo; then
            log_action INFO "add-admin: $ssh_acct already existed (sudo already set) — reused"
            echo "Reused existing $ssh_acct (sudo already set)."
        else
            usermod -aG sudo -- "$ssh_acct"
            log_action INFO "add-admin: $ssh_acct already existed — added to sudo"
            echo "Reused existing $ssh_acct (added to sudo)."
        fi
    else
        useradd --create-home --shell /bin/bash -G sudo -- "$ssh_acct"
        set_password_interactive "$ssh_acct"
        log_action INFO "add-admin: created $ssh_acct (ssh, group sudo)"
    fi

    echo "Admin accounts ready: $ble_acct (BLE auth), $ssh_acct (SSH)"
    echo "Note: if this is a post-provisioning admin change, update AllowUsers in /etc/ssh/sshd_config to $ssh_acct and run: systemctl reload ssh"
}

cmd_add_viewer() {
    local account="$1"
    validate_account "$account"
    if account_exists "$account"; then
        die "$account already exists"
    fi
    useradd --no-create-home --shell /usr/sbin/nologin -G "$GROUP_VIEWER" -- "$account"
    set_password_interactive "$account"
    log_action INFO "add-viewer: created $account (group $GROUP_VIEWER)"
    echo "Viewer account created: $account"
}

cmd_remove() {
    local account="$1"
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    if try_remove_one "$account"; then
        log_action INFO "remove: deleted $account"
        echo "Removed '$account'"
    else
        die "'$account' could not be removed (see above) — re-run once resolved"
    fi
}

cmd_disable() {
    local account="$1"
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    usermod -L -- "$account"
    log_action INFO "disable: locked $account"
    echo "Account '$account' disabled (password locked)"
}

cmd_enable() {
    local account="$1"
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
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
    set_password_interactive "$account"
    log_action INFO "reset-password: password changed for $account"
}

require_root

case "${1:-}" in
    add-admin)      [[ $# -eq 3 ]] || die "usage: add-admin <ble-account> <ssh-account>"; cmd_add_admin "$2" "$3" ;;
    add-viewer)     [[ $# -eq 2 ]] || die "usage: add-viewer <account>"; cmd_add_viewer "$2" ;;
    remove)         [[ $# -eq 2 ]] || die "usage: remove <account>"; cmd_remove "$2" ;;
    disable)        [[ $# -eq 2 ]] || die "usage: disable <account>"; cmd_disable "$2" ;;
    enable)         [[ $# -eq 2 ]] || die "usage: enable <account>"; cmd_enable "$2" ;;
    reset-password) [[ $# -eq 2 ]] || die "usage: reset-password <account>"; cmd_reset_password "$2" ;;
    *)
        echo "Usage: $0 <command> [args]" >&2
        echo "  Commands: add-admin <ble-account> <ssh-account>" >&2
        echo "            add-viewer <account>" >&2
        echo "            remove <account>" >&2
        echo "            disable <account>" >&2
        echo "            enable <account>" >&2
        echo "            reset-password <account>" >&2
        exit 1
        ;;
esac
