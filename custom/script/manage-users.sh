#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# manage-users.sh
#
# Admin/viewer account management for the Welkin BLE/SSH access model
# (RULES.md Rule 7). This script only ever *orchestrates* standard
# Linux account tools (useradd/usermod/userdel/passwd/chage/groupadd)
# per Rule 2 — it never makes an authentication decision itself and
# never stores or compares a credential on its own.
#
# Account model (Rule 7):
#   - Exactly one admin, permanent — created once, never swapped to a
#     different person through this script. The only supported
#     changes to the admin account afterward are a password reset
#     (reset-password) and, if truly needed, a manual username
#     rename via `usermod -l` (not a dedicated subcommand here).
#     There is deliberately no promote/demote mechanism — admin
#     identity doesn't move between accounts.
#   - Admin  = two accounts: <name>_ble (BLE auth only, nologin, no
#              sudo) + <name>_ssh (real shell, sudo group, the only
#              account sshd's AllowUsers permits).
#   - Any number of viewers, each one account only: <name>_ble (BLE
#              auth only, nologin, no sudo). No SSH counterpart.
#   - Role is read from Linux group membership: admin / viewer.
#     ble-gatt-service.py checks this after a successful PAM
#     authentication.
#   - The _ble/_ssh naming is a convention only — this script does
#     NOT validate or auto-derive it (Rule 7: deliberately not
#     enforced, to keep this script simple).
#
#   - Any account can be temporarily disabled without deleting it:
#     `disable`/`enable` lock/unlock the password hash (`usermod
#     -L`/`-U`, a plain '!' prefix in /etc/shadow). Deliberately NOT
#     a date-based mechanism (e.g. chage -E account expiration) —
#     this device has no reliable clock (no RTC, no routine network
#     time source), so any control that works by comparing against
#     "today's date" is fragile here. A password-lock prefix is a
#     static string check pam_unix performs unconditionally, with no
#     notion of current time at all. Fully reversible — unlike
#     `remove`, which deletes the account outright.
#   - Every password this script sets (account creation or
#     reset-password) is typed and confirmed interactively, right
#     here at this terminal, by handing off to the standard `passwd`
#     command — never auto-generated or displayed. See
#     set_password_interactive() for why.
#
# Usage:
#   manage-users.sh add-ble-admin <name>     # only once per deployment
#   manage-users.sh add-viewer    <name>
#   manage-users.sh remove         <name>    # permanent — deletes the account
#   manage-users.sh disable        <account> # e.g. viewer_ble — reversible freeze
#   manage-users.sh enable         <account> # reverses disable
#   manage-users.sh reset-password <account> # e.g. admin_ble, admin_ssh
#
# Must be run as root (it calls useradd/usermod/userdel/passwd/chage
# directly — no sudo wrapping inside the script itself).

set -euo pipefail

# Pin to UTF-8 explicitly rather than inheriting whatever locale the
# calling context (sudo, systemd, a bare cron-like timer) happens to
# have -- log lines here (usernames especially) shouldn't depend on
# an ambient environment variable to come out as UTF-8.
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$SCRIPT_DIR/../log"
LOG_FILE="$LOG_DIR/manage-users.log"

CONFIG_FILE="$SCRIPT_DIR/../../welkin.conf"
if [[ ! -r "$CONFIG_FILE" ]]; then
    echo "manage-users: config not found: $CONFIG_FILE — run setup.sh first" >&2
    exit 1
fi
# shellcheck source=/dev/null
source "$CONFIG_FILE"

# --- logging (Rule 14: custom scripts log their own actions to
# custom/log/<name>; never log secrets/passwords, only metadata) ---
log_action() {
    mkdir -p "$LOG_DIR"
    printf '%s | %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$1" >> "$LOG_FILE"
}

die() {
    echo "manage-users: $1" >&2
    exit 1
}

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        die "must be run as root"
    fi
}

# Validates a proposed account-name STEM (before the _ble/_ssh suffix
# is appended) before it's ever used to build a real username. Found
# by testing, not assumed: without this, useradd on this system
# happily accepted a name containing '/' as a literal username
# component (constructing a home directory path like
# /home/a/b_ssh — a real directory-traversal-shaped risk for a
# crafted name like '../../etc/foo'), and a name starting with '-'
# got parsed by useradd as its OWN flags instead of a username,
# since none of the useradd/usermod/passwd/userdel calls below put
# `--` before the account name. This closes both: a restrictive
# allow-list charset rules out '/', leading '-', spaces, and empty
# names; `--` is also added at every call site as defense in depth.
# This is formatting validation, not an authentication decision, so
# it doesn't fall under Rule 2's custom-auth restriction.
validate_name() {
    local name="$1"
    if [[ -z "$name" ]]; then
        die "account name stem cannot be empty"
    fi
    # Regex from welkin.conf (NAME_RE): lowercase letters/digits/
    # underscore/hyphen, starts with a letter, max 27 chars — leaves
    # room for the _ble/_ssh suffix within Linux's 32-char username
    # limit. Variable unquoted on the right side of =~ deliberately:
    # quoting it would make bash treat it as a literal string, not regex.
    if [[ ! "$name" =~ $NAME_RE ]]; then
        die "invalid name '$name' — a-z/0-9/_/- only, starts with a letter, max 27 chars"
    fi
}

# GROUP_ADMIN/GROUP_VIEWER are created by site.yml (ansible.builtin.group,
# idempotent), not by this script — this used to have an ensure_groups()
# function that lazily created them here on every add-ble-admin/add-viewer
# call; moved to provisioning time instead, since it's the same
# idempotent operation either way and this removes a bit of custom
# logic in favor of declarative Ansible config (Rule 2/4). If these
# groups somehow don't exist yet (e.g. this script run standalone,
# before site.yml), useradd's own native error is clear and fails
# safe: "useradd: group 'admin' does not exist", exit 6 — not a
# silent wrong assignment.

# Prints the current admin's base name (without _ble/_ssh), or
# nothing if there is no admin yet.
current_admin() {
    local member
    for member in $(getent group "$GROUP_ADMIN" | cut -d: -f4 | tr ',' ' '); do
        if [[ "$member" == *_ble ]]; then
            echo "${member%_ble}"
            return 0
        fi
    done
    return 0
}

account_exists() {
    # `--` protects against the literal input "--": without it,
    # `getent passwd --` treats the string as getent's own
    # end-of-options marker rather than a name to look up, dumps the
    # ENTIRE passwd database, and exits 0 — making account_exists
    # wrongly report that an account literally named "--" exists.
    # Found by testing exactly that input against disable/enable/
    # reset-password; harmless in practice (the later usermod/passwd
    # call still correctly fails, since no such account is ever
    # really found), but it bypassed this script's own clean error
    # message in favor of a raw, differently-formatted one from
    # whichever command ran next.
    getent passwd -- "$1" >/dev/null 2>&1
}

# Sets an account's password by handing off entirely to the standard
# `passwd` command (Rule 2/4: never our own credential logic) — the
# operator sitting at this terminal is prompted to type the new
# password and retype it to confirm, exactly like running `passwd`
# directly ever would. Nothing is generated, displayed, or guessed by
# this script.
#
# This deliberately replaces an earlier design that auto-generated a
# random password and printed it once: if that terminal was closed
# before the value was copied down, it was gone for good, with no
# way to recover it short of physical access to the device (Rule 7's
# recovery-path note). Having the operator choose and confirm the
# password themselves removes that failure mode entirely — there is
# nothing to fail to copy, because they already know it.
#
# Using `passwd` instead of `chpasswd` also means this now goes
# through PAM's real conversation — pam_pwquality/pam_pwhistory
# (Rule 12) actually get a chance to enforce policy, which `chpasswd`
# was found (during earlier testing) to bypass entirely. NOTE: by
# default, PAM's pwquality check is commonly skipped for a password
# root sets on someone else's behalf; the Ansible playbook sets
# `enforce_for_root` in pwquality.conf specifically so that doesn't
# apply here — this has not been re-verified in this sandbox, whose
# minimal container PAM stack has no pwquality module wired in at
# all, so confirm it on real hardware.
#
# No forced-expiry-at-next-login step exists anymore, for any account
# type: that only ever existed to handle a temporary, auto-generated
# placeholder password, which no longer exists — the operator sets
# the real password right here, on account creation, same as on
# reset. (An earlier version of this script forced expiry for
# interactive-shell accounts only, since forcing it on a nologin BLE
# account caused an unrecoverable lockout in testing — that whole
# distinction is now moot, for the same reason.)
set_password_interactive() {
    local account="$1"
    echo "Setting password for $account:"
    if ! passwd -- "$account"; then
        die "password not set for '$account' — passwd rejected or interrupted"
    fi
}

create_ble_account() {
    local name="$1" group="$2"
    local acct="${name}_ble"
    if account_exists "$acct"; then
        die "$acct already exists"
    fi
    useradd --no-create-home --shell /usr/sbin/nologin -G "$group" -- "$acct"
    set_password_interactive "$acct"
}

create_ssh_account() {
    local name="$1"
    local acct="${name}_ssh"
    if account_exists "$acct"; then
        die "$acct already exists"
    fi
    useradd --create-home --shell /bin/bash -G sudo -- "$acct"
    set_password_interactive "$acct"
}

cmd_add_ble_admin() {
    local name="$1"
    validate_name "$name"
    local existing
    existing="$(current_admin)"
    if [[ -n "$existing" && "$existing" != "$name" ]]; then
        die "admin already exists (${existing}) — run 'remove ${existing}' first"
    fi
    create_ble_account "$name" "$GROUP_ADMIN"

    local ssh_acct="${name}_ssh"
    if account_exists "$ssh_acct"; then
        # Pre-existing account — e.g. created directly via Raspberry
        # Pi Imager's custom-user step during flashing, which is now
        # meant to serve permanently as this admin's _ssh account
        # (Rule 9). Reuse it as-is rather than erroring out; just
        # verify sudo membership, the one structural requirement
        # Rule 7 actually depends on, adding it if somehow missing.
        if id -nG -- "$ssh_acct" | tr ' ' '\n' | grep -qx sudo; then
            log_action "add-ble-admin: ${ssh_acct} already existed (sudo already set) — reused as-is"
            echo "Reused existing ${ssh_acct} account (sudo already set)."
        else
            usermod -aG sudo -- "$ssh_acct"
            log_action "add-ble-admin: ${ssh_acct} already existed — added to sudo group"
            echo "Reused existing ${ssh_acct} account (added to sudo group)."
        fi
    else
        create_ssh_account "$name"
        log_action "add-ble-admin: created ${ssh_acct} (group sudo)"
    fi

    log_action "add-ble-admin: ${name}_ble ready (group $GROUP_ADMIN)"
    echo "Admin accounts ready: ${name}_ble, ${ssh_acct}"
}

cmd_add_viewer() {
    local name="$1"
    validate_name "$name"
    create_ble_account "$name" "$GROUP_VIEWER"
    log_action "add-viewer: created ${name}_ble (group $GROUP_VIEWER)"
    echo "Viewer account created: ${name}_ble"
}

#   Deletes one account, home directory included where possible.
#   Tries `userdel -r` first, falls back to plain `userdel` (e.g. if
#   the home directory can't be removed for some reason). Returns 0
#   if removed, 1 if removal failed (account still exists) — never
#   aborts the caller via `set -e`, since this always runs inside an
#   explicit if/else, never a bare `cmd1 || cmd2` statement (that
#   form, tried earlier, let a busy-account failure from the *first*
#   account silently skip ever attempting the second — found by
#   testing removal of an account with an active login session).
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

cmd_remove() {
    local name="$1"
    local found_any=0
    local failed_any=0

    if account_exists "${name}_ssh"; then
        found_any=1
        if try_remove_one "${name}_ssh"; then
            log_action "remove: deleted ${name}_ssh"
        else
            failed_any=1
        fi
    fi
    if account_exists "${name}_ble"; then
        found_any=1
        if try_remove_one "${name}_ble"; then
            log_action "remove: deleted ${name}_ble"
        else
            failed_any=1
        fi
    fi

    if [[ "$found_any" -eq 0 ]]; then
        die "no account found for '$name' (${name}_ble / ${name}_ssh)"
    fi
    if [[ "$failed_any" -ne 0 ]]; then
        die "'$name': removal incomplete (see above) — re-run 'remove $name' once resolved"
    fi
    echo "Removed account(s) for '$name'"
}

cmd_disable() {
    local account="$1"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    # Password-lock only (prepends '!' to the hash in /etc/shadow).
    # Deliberately NOT chage -E (account expiration): that is a DATE
    # comparison, and this device has no reliable clock (no RTC, no
    # network time source — see the clock-sync discussion). A '!'
    # prefix is a plain string check pam_unix performs unconditionally
    # — no notion of "today" involved, so it can't be undermined by a
    # wrong or reset system clock.
    usermod -L -- "$account"
    log_action "disable: '$account'"
    echo "Disabled '$account' (reversible — run 'enable $account' to restore)"
}

cmd_enable() {
    local account="$1"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    usermod -U -- "$account"   # removes the '!' lock prefix from the password hash
    log_action "enable: '$account'"
    echo "Enabled '$account'"
}

cmd_reset_password() {
    local account="$1"
    if ! account_exists "$account"; then
        die "account '$account' does not exist"
    fi
    set_password_interactive "$account"
    log_action "reset-password: '$account'"
}

require_root

case "${1:-}" in
    add-ble-admin)   [[ $# -eq 2 ]] || die "usage: add-ble-admin <name>"; cmd_add_ble_admin "$2" ;;
    add-viewer)      [[ $# -eq 2 ]] || die "usage: add-viewer <name>"; cmd_add_viewer "$2" ;;
    remove)          [[ $# -eq 2 ]] || die "usage: remove <name>"; cmd_remove "$2" ;;
    disable)         [[ $# -eq 2 ]] || die "usage: disable <account>"; cmd_disable "$2" ;;
    enable)          [[ $# -eq 2 ]] || die "usage: enable <account>"; cmd_enable "$2" ;;
    reset-password)  [[ $# -eq 2 ]] || die "usage: reset-password <account>"; cmd_reset_password "$2" ;;
    *)
        echo "Usage: $0 <command> <name>" >&2
        echo "  Commands: add-ble-admin | add-viewer | remove" >&2
        echo "            disable | enable | reset-password" >&2
        exit 1
        ;;
esac
