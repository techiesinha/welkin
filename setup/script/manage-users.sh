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
#   manage-users.sh add-ble-admin     <ble-account> <ssh-account>
#   manage-users.sh add-viewer    <account>
#   manage-users.sh remove        <account>
#   manage-users.sh disable       <account>
#   manage-users.sh enable        <account>
#   manage-users.sh reset-password <account>
#
# Must be run as root.

set -euo pipefail
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

_COMMON_CONFIG="/opt/welkin/common/config.json"
if [[ ! -f "${_COMMON_CONFIG}" ]]; then
    _COMMON_CONFIG="${SCRIPT_DIR}/../../common/config.json"
fi

# Root check comes first so we fail before running any subprocess.
# (require_root() is defined below; called here as an inline check to
# avoid running even the common-config python3 subprocesses as non-root.)
[[ "$EUID" -eq 0 ]] || { echo "manage-users: must be run as root" >&2; exit 1; }

# GROUP_ADMIN and GROUP_VIEWER are the single source of truth in common/config.json,
# shared with runtime/app/constants.py and provision.yml — one definition, three consumers.
GROUP_ADMIN="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['group_admin'])" "${_COMMON_CONFIG}")" \
    || { echo "manage-users: failed to read group_admin from ${_COMMON_CONFIG}" >&2; exit 1; }
GROUP_VIEWER="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['group_viewer'])" "${_COMMON_CONFIG}")" \
    || { echo "manage-users: failed to read group_viewer from ${_COMMON_CONFIG}" >&2; exit 1; }

# IMPORTANT: NAME_RE is duplicated verbatim in setup/initial-first-run/setup.sh
# as _ACCOUNT_RE. Both must be updated together if the naming rules change.
NAME_RE='^[a-z][a-z0-9_-]{0,31}$'
LOG_FILE="/var/log/welkin/setup-audit.log"

# Read log_timestamp_fmt from common/config.json — the single source for all log
# consumers. Falls back to the default if python3 or the config is unavailable.
LOG_TIMESTAMP_FMT="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(c.get('log_timestamp_fmt','%Y-%m-%dT%H:%M:%S'))" "${_COMMON_CONFIG}")" \
    2>/dev/null || LOG_TIMESTAMP_FMT="%Y-%m-%dT%H:%M:%S"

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

require_groups() {
    # Validate that the role groups created by provision.yml actually exist on
    # this system. Catches the case where the script is run before provisioning,
    # and enforces that GROUP_ADMIN/GROUP_VIEWER match the groups on disk rather
    # than silently creating accounts in the wrong group.
    getent group -- "$GROUP_ADMIN"  >/dev/null 2>&1 \
        || die "group '$GROUP_ADMIN' does not exist — run provision.yml first"
    getent group -- "$GROUP_VIEWER" >/dev/null 2>&1 \
        || die "group '$GROUP_VIEWER' does not exist — run provision.yml first"
}

admin_exists() {
    # Returns true only if the admin group exists AND has at least one member.
    # getent group returns non-zero if the group is absent; in that case the
    # subshell exits non-zero and members is empty, which is the same result
    # as an empty group — both return false. require_groups() is called first
    # in any command that needs admin_exists() to be meaningful.
    local members
    members="$(getent group -- "$GROUP_ADMIN" 2>/dev/null | cut -d: -f4)"
    [[ -n "$members" ]]
}

is_admin_account() {
    # Returns true if account is part of the admin pair:
    # - BLE admin: member of GROUP_ADMIN
    # - SSH admin: matches AllowUsers in sshd_config (set once during provisioning)
    local account="$1" ssh_admin=""
    getent group -- "$GROUP_ADMIN" 2>/dev/null | cut -d: -f4 | tr ',' '\n' | grep -qx -- "$account" && return 0
    ssh_admin="$(grep '^AllowUsers ' /etc/ssh/sshd_config 2>/dev/null | awk '{print $2}')"
    [[ -n "$ssh_admin" && "$account" == "$ssh_admin" ]] && return 0
    return 1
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
    local acct="$1" err="" home_dir=""
    home_dir="$(getent passwd -- "$acct" 2>/dev/null | cut -d: -f6)"
    if [[ -z "$home_dir" ]]; then
        # Unexpected: every account should have a home dir field in /etc/passwd.
        # Accounts created with --no-create-home still have an entry — it just
        # may not exist on disk. Log it so it's visible if something is wrong.
        echo "manage-users: WARNING: could not determine home directory for '$acct' — none found in /etc/passwd" >&2
    fi
    if userdel -r -- "$acct" 2>/dev/null; then
        return 0
    fi
    # userdel -r failed. Two distinct cases:
    # (a) The account entry was removed but the home dir deletion failed (e.g. EBUSY).
    #     Plain userdel will now return "user does not exist" — that is not a real
    #     error; the account is gone. Emit the orphaned-home warning and succeed.
    # (b) The account still exists (e.g. active session). Plain userdel also fails.
    #     Report the error so the operator knows a manual retry is needed.
    if err="$(userdel -- "$acct" 2>&1)"; then
        # userdel -r left the account in place; plain userdel removed it.
        # Home dir was NOT removed — warn if it still exists on disk.
        if [[ -n "$home_dir" && -d "$home_dir" ]]; then
            echo "manage-users: WARNING: '$acct' removed but home directory '$home_dir' was not deleted (userdel -r failed). Remove it manually: rm -rf '$home_dir'" >&2
            log_action WARN "remove: deleted $acct but home directory $home_dir not removed — delete manually"
        fi
        return 0
    fi
    if echo "$err" | grep -qi "does not exist"; then
        # userdel -r removed the account entry but could not delete the home dir.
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

cmd_add_ble_admin() {
    local ble_acct="$1" ssh_acct="$2"
    require_groups
    validate_account "$ble_acct"
    validate_account "$ssh_acct"

    if [[ "$ble_acct" == "$ssh_acct" ]]; then
        die "BLE account and SSH account must be different names — '$ble_acct' was given for both"
    fi

    if admin_exists; then
        log_action ERROR "add-ble-admin: rejected — admin group already has a member (ble=$ble_acct ssh=$ssh_acct)"
        die "at least one account is already in the '$GROUP_ADMIN' group — run 'remove' on the existing admin accounts first (note: group may hold a partial pair if a previous add-ble-admin was interrupted)"
    fi

    # BLE auth account: nologin, no sudo, in admin group.
    if account_exists "$ble_acct"; then
        log_action ERROR "add-ble-admin: rejected — $ble_acct already exists"
        die "$ble_acct already exists"
    fi
    useradd --no-create-home --shell /usr/sbin/nologin -G "$GROUP_ADMIN" -- "$ble_acct"

    # Rollback trap: covers the entire rest of this function. Any interrupt
    # (Ctrl-C, SIGTERM, or unexpected exit) while _ble_acct_created=1 or
    # _ssh_acct_created=1 removes the partially-created accounts so that
    # admin_exists() doesn't return true with no usable credentials behind it.
    # _ssh_acct_created is only set to 1 for newly created SSH accounts —
    # a reused pre-existing account is never deleted by this trap.
    _ble_acct_created=1
    _ssh_acct_created=0
    trap '
        if [[ "${_ssh_acct_created:-0}" -eq 1 ]]; then
            echo "manage-users: rolling back — removing $ssh_acct" >&2
            # -rf: force-remove and delete the home directory, which was created
            # by useradd --create-home for the SSH account.
            if ! userdel -rf -- "$ssh_acct" 2>/dev/null; then
                echo "manage-users: WARNING: rollback failed — '$ssh_acct' may still exist. Remove it manually before retrying: welkin remove $ssh_acct" >&2
                log_action ERROR "add-ble-admin: rollback failed — $ssh_acct may still exist; remove manually"
            else
                log_action WARN "add-ble-admin: interrupted — rolled back $ssh_acct"
            fi
        fi
        if [[ "${_ble_acct_created:-0}" -eq 1 ]]; then
            echo "manage-users: rolling back — removing $ble_acct" >&2
            # -f only (no -r): the BLE account was created with --no-create-home,
            # so there is no home directory to remove; -r would error on a
            # non-existent directory and could leave the account in place.
            if ! userdel -f -- "$ble_acct" 2>/dev/null; then
                echo "manage-users: WARNING: rollback failed — '$ble_acct' may still be in the '$GROUP_ADMIN' group. Remove it manually before retrying: welkin remove $ble_acct" >&2
                log_action ERROR "add-ble-admin: rollback failed — $ble_acct still in $GROUP_ADMIN group; remove manually before retrying"
            else
                log_action WARN "add-ble-admin: interrupted — rolled back $ble_acct"
            fi
        fi
    ' INT TERM EXIT

    set_password_interactive "$ble_acct"
    log_action INFO "add-ble-admin: created $ble_acct (ble auth, group $GROUP_ADMIN)"

    # SSH account: real shell, sudo.
    if account_exists "$ssh_acct"; then
        # Reuse a pre-existing account (e.g. the one created by the device
        # imaging tool during flashing). Verify sudo membership — the one structural
        # requirement — and add it if missing.
        # _ssh_acct_created stays 0: this account existed before us, do not delete on rollback.
        if id -nG -- "$ssh_acct" | tr ' ' '\n' | grep -qx sudo; then
            log_action INFO "add-ble-admin: $ssh_acct already existed (sudo already set) — reused"
            echo "Reused existing $ssh_acct (sudo already set)."
        else
            usermod -aG sudo -- "$ssh_acct"
            log_action INFO "add-ble-admin: $ssh_acct already existed — added to sudo"
            echo "Reused existing $ssh_acct (added to sudo)."
        fi
        _ble_acct_created=0  # Both accounts committed — stop all rollback
    else
        useradd --create-home --shell /bin/bash -G sudo -- "$ssh_acct"
        _ssh_acct_created=1
        set_password_interactive "$ssh_acct"
        _ssh_acct_created=0   # SSH account fully created — stop rolling it back on interrupt
        _ble_acct_created=0   # Both accounts committed — stop all rollback
        log_action INFO "add-ble-admin: created $ssh_acct (ssh, group sudo)"
    fi

    trap - INT TERM EXIT

    echo "Admin accounts ready: $ble_acct (BLE auth), $ssh_acct (SSH)"
    echo "Note: if this is a post-provisioning admin change, update AllowUsers in /etc/ssh/sshd_config to $ssh_acct and run: systemctl reload ssh"
}

cmd_add_viewer() {
    local account="$1"
    require_groups
    validate_account "$account"
    if account_exists "$account"; then
        die "$account already exists"
    fi
    useradd --no-create-home --shell /usr/sbin/nologin -G "$GROUP_VIEWER" -- "$account"
    _viewer_acct_created=1
    trap '
        if [[ "${_viewer_acct_created:-0}" -eq 1 ]]; then
            echo "manage-users: rolling back — removing $account" >&2
            # -f only (no -r): viewer account created with --no-create-home;
            # no home directory exists to remove.
            userdel -f -- "$account" 2>/dev/null || true
        fi
    ' INT TERM EXIT
    set_password_interactive "$account"
    _viewer_acct_created=0
    trap - INT TERM EXIT
    log_action INFO "add-viewer: created $account (group $GROUP_VIEWER)"
    echo "Viewer account created: $account"
}

cmd_remove() {
    local account="$1"
    validate_account "$account"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    if is_admin_account "$account"; then
        log_action ERROR "remove: rejected — '$account' is an admin account; use reset-password to change credentials"
        die "'$account' is an admin account and cannot be removed — use 'reset-password $account' to change its password"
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
        log_action ERROR "disable: rejected — '$account' is an admin account; use reset-password to change credentials"
        die "'$account' is an admin account and cannot be disabled — use 'reset-password $account' to change its password"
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
    # Check the hash BEFORE unlocking so the operator sees any warning before
    # the action is taken. Strip one leading '!' (the lock prefix usermod -L
    # adds) to inspect the underlying hash type — a locked account with a real
    # hash behind the '!' will work normally after unlock; only accounts with
    # a '*' or empty underlying hash remain non-functional even after unlock.
    shadow_hash="$(getent shadow -- "$account" 2>/dev/null | cut -d: -f2)"
    underlying_hash="${shadow_hash#!}"   # strip at most one leading '!'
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
    # Warn if the account is currently locked — passwd replaces the hash entirely,
    # removing the leading '!' that usermod -L added, so reset-password silently
    # re-enables a disabled account as a side effect.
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
    add-ble-admin)      [[ $# -eq 3 ]] || die "usage: add-ble-admin <ble-account> <ssh-account>"; cmd_add_ble_admin "$2" "$3" ;;
    add-viewer)     [[ $# -eq 2 ]] || die "usage: add-viewer <account>"; cmd_add_viewer "$2" ;;
    remove)         [[ $# -eq 2 ]] || die "usage: remove <account>"; cmd_remove "$2" ;;
    disable)        [[ $# -eq 2 ]] || die "usage: disable <account>"; cmd_disable "$2" ;;
    enable)         [[ $# -eq 2 ]] || die "usage: enable <account>"; cmd_enable "$2" ;;
    reset-password) [[ $# -eq 2 ]] || die "usage: reset-password <account>"; cmd_reset_password "$2" ;;
    *)
        echo "Usage: $0 <command> [args]" >&2
        echo "  Commands: add-ble-admin <ble-account> <ssh-account>" >&2
        echo "            add-viewer <account>" >&2
        echo "            remove <account>" >&2
        echo "            disable <account>" >&2
        echo "            enable <account>" >&2
        echo "            reset-password <account>" >&2
        exit 1
        ;;
esac
