#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# uninstall.sh — remove Welkin and every system change provisioning made.
#
# Usage (via the CLI — do not run directly):
#   sudo welkin uninstall
#
# What it removes:
#   - Welkin .deb package (and its files under /usr/bin/, /opt/welkin/)
#   - CLI binaries provisioning installed to /usr/local/bin/
#   - systemd unit files for welkin-ble and welkin-bridge
#   - sudoers rule granting welkin-blesvc sudo rights to wifi_ap.py
#   - PAM sshd session-close hook (session-teardown.sh line)
#   - PAM common-password policy additions (pwquality, pwhistory lines)
#   - sshd_config entries added at provisioning time (AllowUsers, idle
#     timeout, PermitRootLogin, PasswordAuthentication, PermitEmptyPasswords)
#   - logrotate configs for runtime and setup logs
#   - auditd rules file
#   - welkin-blesvc system user
#   - welkin-bridge system group
#   - MOTD written by provisioning
#   - Log directory /var/log/welkin/
#
# Optionally (asks interactively at the end):
#   - Reset iptables policies to ACCEPT and clear rules
#   - Re-manage Ethernet devices via NetworkManager
#   (WiFi client profiles were permanently deleted — they cannot be
#    restored. Ethernet is the only option for re-provisioning.)
#
# Does NOT touch:
#   - The admin SSH account or its password
#   - System packages (bluez, network-manager, etc.)
#   - Python pip packages installed system-wide
#   - iptables unless you confirm the networking restore step
#   - BlueZ main.conf (AutoEnable=true is a harmless system preference)
#   - journald.conf Storage/SystemMaxUse (harmless, system-level tweaks)
#   - netplan WiFi YAML files (already deleted by disable-wifi-ethernet.sh)

set -euo pipefail
export LC_ALL=C.UTF-8

# ============================================================
# Privilege check — before self-copy so a non-root user fails
# immediately without touching /tmp.
# ============================================================
[[ "$EUID" -eq 0 ]] || { echo "welkin uninstall: requires sudo" >&2; exit 1; }

# ============================================================
# Self-copy to /tmp so deletion of /opt/welkin/ during cleanup
# does not interrupt execution. bash reads scripts line-by-line;
# without this, any line after the rm -rf would never be reached.
# ============================================================
if [[ "${_WELKIN_UNINSTALL_TMPEXEC:-0}" != "1" ]]; then
    _tmp=$(mktemp /tmp/welkin-uninstall-XXXXXX.sh)
    chmod 700 "$_tmp"
    cp "${BASH_SOURCE[0]}" "$_tmp"
    exec env _WELKIN_UNINSTALL_TMPEXEC=1 \
             _WELKIN_UNINSTALL_TMPFILE="$_tmp" \
             bash "$_tmp" "$@"
fi
trap '[[ -n "${_WELKIN_UNINSTALL_TMPFILE:-}" ]] && rm -f "${_WELKIN_UNINSTALL_TMPFILE}"' EXIT

# ============================================================
# INSTALLED PATHS — single source of truth for every file,
# directory, and configuration entry provisioning places on the
# system. Every value below matches what provision.yml writes.
#
# MAINTENANCE: if a path changes in provision.yml / config.yml /
# constants.yml, update the matching entry here too. The comment
# beside each entry names the tool that created it.
# ============================================================

# --- Debian package ---
readonly _PKG="welkin"

# --- CLI binaries installed by provision.yml to /usr/local/bin/ ---
# (not in the .deb — dpkg --purge does not remove these)
readonly _BIN_MAIN="/usr/local/bin/welkin"          # provision.yml: Install cmd_main CLI
readonly _BIN_BLE="/usr/local/bin/welkin-ble"        # provision.yml: Install cmd_ble management command
readonly _BIN_WIFI="/usr/local/bin/welkin-wifi"      # provision.yml: Install welkin-wifi CLI

# --- Application directory (owned by .deb + provision.yml) ---
readonly _INSTALL_DIR="/opt/welkin"

# --- Log directory (provision.yml: Ensure log directory exists) ---
readonly _LOG_DIR="/var/log/welkin"

# --- systemd unit files written inline by provision.yml ---
readonly _UNIT_BLE="/etc/systemd/system/welkin-ble.service"
readonly _UNIT_BRIDGE="/etc/systemd/system/welkin-bridge.service"

# --- sudoers: welkin-blesvc → wifi_ap.py up/logout ONLY ---
# provision.yml: Grant the BLE service account sudo rights to wifi_ap.py ONLY
readonly _SUDOERS_BLE="/etc/sudoers.d/welkin-ble"

# --- PAM sshd: session-close hook for WiFi AP teardown ---
# provision.yml: Wire session-teardown.sh into PAM sshd session close
readonly _PAM_SSHD="/etc/pam.d/sshd"
readonly _PAM_TEARDOWN_RE="pam_exec.*session-teardown"

# --- PAM common-password: complexity and history policy ---
# provision.yml: Ensure pam_pwquality / pam_pwhistory wired into common-password
readonly _PAM_COMMON_PASSWORD="/etc/pam.d/common-password"
readonly _PAM_PWQUALITY_RE="^password[[:space:]].*pam_pwquality\.so"
readonly _PAM_PWHISTORY_RE="^password[[:space:]].*pam_pwhistory\.so"

# --- sshd_config entries added at provisioning time ---
# provision.yml: Restrict SSH, set idle timeout, disable root login
readonly _SSHD_CONFIG="/etc/ssh/sshd_config"

# --- logrotate configs (provision.yml: Configure log rotation) ---
readonly _LOGROTATE_RUNTIME="/etc/logrotate.d/welkin-runtime"
readonly _LOGROTATE_SETUP="/etc/logrotate.d/welkin-setup"

# --- auditd rules (provision.yml: Write auditd watch rules) ---
readonly _AUDIT_RULES="/etc/audit/rules.d/welkin.rules"

# --- MOTD written by provision.yml ---
readonly _MOTD="/etc/motd"

# --- BLE GATT service system user ---
# provision.yml: Create the BLE GATT service's own unprivileged account
readonly _BLE_SVC_USER="welkin-blesvc"

# --- Bridge service group ---
# provision.yml: Ensure the bridge service group exists
readonly _BRIDGE_SVC_GROUP="welkin-bridge"

# --- iptables persistence files (disable-wifi-ethernet.sh: netfilter-persistent save) ---
readonly _IPTABLES_RULES_V4="/etc/iptables/rules.v4"
readonly _IPTABLES_RULES_V6="/etc/iptables/rules.v6"

# ============================================================
# Warning banner and countdown
# ============================================================

echo ""
echo "  ╔══════════════════════════════════════════════════════════════╗"
echo "  ║               WELKIN UNINSTALL — READ CAREFULLY              ║"
echo "  ╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "  This removes Welkin and all system-level changes provisioning"
echo "  made to this device:"
echo ""
echo "    • BLE service (welkin-ble) stopped, disabled, unit file deleted"
echo "    • Bridge service (welkin-bridge) stopped, disabled, unit deleted"
echo "    • WiFi AP torn down (if active)"
echo "    • All application files under ${_INSTALL_DIR}/ deleted"
echo "    • CLI binaries in /usr/local/bin/ deleted"
echo "    • sudoers, PAM sshd hook, PAM password policy removed"
echo "    • sshd_config AllowUsers and idle-timeout entries removed"
echo "    • logrotate configs and auditd rules removed"
echo "    • welkin-blesvc user and welkin-bridge group deleted"
echo "    • Log directory ${_LOG_DIR}/ deleted"
echo ""
echo "  AFTER THIS:"
echo "    • SSH will accept logins from ALL accounts (AllowUsers removed)"
echo "    • The console (keyboard/monitor) remains masked (provisioning"
echo "      masked getty — re-provision to restore it, or unmask manually)"
echo "    • iptables INPUT DROP policy stays in effect UNLESS you confirm"
echo "      the networking restore step at the end"
echo ""
echo "  The admin SSH account, system packages, and pip packages are NOT"
echo "  touched — only Welkin-specific changes are undone."
echo ""

echo -n "  Proceeding in:"; for i in 5 4 3 2 1; do echo -n " $i"; sleep 1; done; echo ""
echo ""
read -r -p "  Type  CONFIRM UNINSTALL  to continue (anything else aborts): " _CONFIRM
if [[ "$_CONFIRM" != "CONFIRM UNINSTALL" ]]; then
    echo ""
    echo "  Aborted. Nothing changed."
    exit 0
fi
echo ""

# ============================================================
# Cleanup helpers
# ============================================================

_step() { echo "  --> $*"; }
_done() { echo "      done"; }
_skip() { echo "      (not found — skipping)"; }

_remove_file() {
    if [[ -f "$1" ]]; then rm -f "$1"; _done; else _skip; fi
}

_remove_dir() {
    if [[ -d "$1" ]]; then rm -rf "$1"; _done; else _skip; fi
}

_sed_delete_line() {
    # _sed_delete_line <file> <extended-regex>
    local file="$1" pattern="$2"
    if [[ -f "$file" ]] && grep -qE "$pattern" "$file" 2>/dev/null; then
        sed -i -E "/${pattern}/d" "$file"
        _done
    else
        _skip
    fi
}

# ============================================================
# Step 1: Stop and tear down the WiFi AP before anything else
# ============================================================
_step "Tearing down WiFi AP (if active)"
if [[ -f "${_INSTALL_DIR}/runtime/app/os/wifi_ap.py" ]]; then
    python3 "${_INSTALL_DIR}/runtime/app/os/wifi_ap.py" logout 2>/dev/null || true
    _done
else
    _skip
fi

# ============================================================
# Step 2: Stop and disable services
# ============================================================
for _svc in welkin-ble welkin-bridge; do
    _step "Stopping and disabling ${_svc}"
    if systemctl is-active --quiet "$_svc" 2>/dev/null; then
        systemctl stop "$_svc" 2>/dev/null || true
    fi
    if systemctl is-enabled --quiet "$_svc" 2>/dev/null; then
        systemctl disable "$_svc" 2>/dev/null || true
    fi
    _done
done

# ============================================================
# Step 3: Remove systemd unit files
# ============================================================
_step "Removing systemd unit: ${_UNIT_BLE}"
_remove_file "${_UNIT_BLE}"

_step "Removing systemd unit: ${_UNIT_BRIDGE}"
_remove_file "${_UNIT_BRIDGE}"

systemctl daemon-reload 2>/dev/null || true

# ============================================================
# Step 4: Remove sudoers rule
# ============================================================
_step "Removing sudoers rule: ${_SUDOERS_BLE}"
_remove_file "${_SUDOERS_BLE}"

# ============================================================
# Step 5: Remove PAM sshd session-close hook
# ============================================================
_step "Removing PAM sshd session-teardown line: ${_PAM_SSHD}"
_sed_delete_line "${_PAM_SSHD}" "${_PAM_TEARDOWN_RE}"

# ============================================================
# Step 6: Remove PAM common-password policy additions
# ============================================================
_step "Removing pam_pwquality line from: ${_PAM_COMMON_PASSWORD}"
_sed_delete_line "${_PAM_COMMON_PASSWORD}" "${_PAM_PWQUALITY_RE}"

_step "Removing pam_pwhistory line from: ${_PAM_COMMON_PASSWORD}"
_sed_delete_line "${_PAM_COMMON_PASSWORD}" "${_PAM_PWHISTORY_RE}"

# ============================================================
# Step 7: Revert sshd_config entries
# Removes lines provisioning added; sshd falls back to its own
# compiled-in defaults for any removed directive.
# ============================================================
_step "Removing AllowUsers from: ${_SSHD_CONFIG}"
_sed_delete_line "${_SSHD_CONFIG}" "^AllowUsers[[:space:]]"

_step "Removing ClientAliveInterval from: ${_SSHD_CONFIG}"
_sed_delete_line "${_SSHD_CONFIG}" "^ClientAliveInterval[[:space:]]"

_step "Removing ClientAliveCountMax from: ${_SSHD_CONFIG}"
_sed_delete_line "${_SSHD_CONFIG}" "^ClientAliveCountMax[[:space:]]"

_step "Removing PermitRootLogin from: ${_SSHD_CONFIG}"
_sed_delete_line "${_SSHD_CONFIG}" "^PermitRootLogin[[:space:]]"

_step "Removing PasswordAuthentication from: ${_SSHD_CONFIG}"
_sed_delete_line "${_SSHD_CONFIG}" "^PasswordAuthentication[[:space:]]"

_step "Removing PermitEmptyPasswords from: ${_SSHD_CONFIG}"
_sed_delete_line "${_SSHD_CONFIG}" "^PermitEmptyPasswords[[:space:]]"

if [[ -f "${_SSHD_CONFIG}" ]]; then
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
fi

# ============================================================
# Step 8: Remove logrotate configs
# ============================================================
_step "Removing logrotate config: ${_LOGROTATE_RUNTIME}"
_remove_file "${_LOGROTATE_RUNTIME}"

_step "Removing logrotate config: ${_LOGROTATE_SETUP}"
_remove_file "${_LOGROTATE_SETUP}"

# ============================================================
# Step 9: Remove auditd rules and reload
# ============================================================
_step "Removing auditd rules: ${_AUDIT_RULES}"
_remove_file "${_AUDIT_RULES}"

if command -v augenrules &>/dev/null; then
    augenrules --load 2>/dev/null || true
elif command -v auditctl &>/dev/null; then
    auditctl -R /etc/audit/audit.rules 2>/dev/null || true
fi
_done

# ============================================================
# Step 10: Clear MOTD
# ============================================================
_step "Clearing MOTD: ${_MOTD}"
if [[ -f "${_MOTD}" ]]; then
    : > "${_MOTD}"
    _done
else
    _skip
fi

# ============================================================
# Step 11: Purge .deb package
# This removes /usr/bin/welkin, /usr/bin/welkin-bridge,
# /usr/bin/welkin-wifi, and the bulk of /opt/welkin/.
# ============================================================
_step "Purging .deb package: ${_PKG}"
if dpkg -s "${_PKG}" &>/dev/null; then
    dpkg --purge "${_PKG}" 2>/dev/null || true
    _done
else
    _skip
fi

# ============================================================
# Step 12: Remove remaining application files
# dpkg --purge covers files it owns; this catches anything
# written at runtime (lock files, state files, run dir).
# ============================================================
_step "Removing application directory: ${_INSTALL_DIR}"
_remove_dir "${_INSTALL_DIR}"

# ============================================================
# Step 13: Remove CLI binaries installed by provision.yml
# (not owned by the .deb — dpkg --purge does not remove these)
# ============================================================
for _bin in "${_BIN_MAIN}" "${_BIN_BLE}" "${_BIN_WIFI}"; do
    _step "Removing CLI binary: ${_bin}"
    _remove_file "${_bin}"
done

# ============================================================
# Step 14: Remove log directory
# ============================================================
_step "Removing log directory: ${_LOG_DIR}"
_remove_dir "${_LOG_DIR}"

# ============================================================
# Step 15: Remove system user and group
# ============================================================
_step "Removing system user: ${_BLE_SVC_USER}"
if id "${_BLE_SVC_USER}" &>/dev/null; then
    userdel "${_BLE_SVC_USER}" 2>/dev/null || true
    _done
else
    _skip
fi

_step "Removing system group: ${_BRIDGE_SVC_GROUP}"
if getent group "${_BRIDGE_SVC_GROUP}" &>/dev/null; then
    groupdel "${_BRIDGE_SVC_GROUP}" 2>/dev/null || true
    _done
else
    _skip
fi

# ============================================================
# Step 16: Optional — restore networking
# ============================================================
echo ""
echo "  ╔══════════════════════════════════════════════════════════════╗"
echo "  ║              OPTIONAL: RESTORE NETWORKING                    ║"
echo "  ╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "  The current iptables INPUT/FORWARD policy is DROP — applied by"
echo "  disable-wifi-ethernet.sh at provisioning time. Without resetting"
echo "  it, this device is unreachable once the current SSH session ends."
echo ""
echo "  This step will:"
echo "    • Reset iptables INPUT and FORWARD policies to ACCEPT"
echo "    • Flush all INPUT/FORWARD rules"
echo "    • Persist the reset via netfilter-persistent"
echo "    • Re-manage all Ethernet devices in NetworkManager"
echo ""
echo "  WiFi client profiles were permanently deleted at provisioning"
echo "  time. Ethernet is the only path back in without re-flashing."
echo ""
read -r -p "  Restore networking now? [y/N]: " _NET_RESTORE
if [[ "${_NET_RESTORE,,}" == "y" || "${_NET_RESTORE,,}" == "yes" ]]; then
    echo ""
    _step "Resetting iptables INPUT/FORWARD policies to ACCEPT"
    iptables -P INPUT   ACCEPT 2>/dev/null || true
    iptables -P FORWARD ACCEPT 2>/dev/null || true
    iptables -F INPUT   2>/dev/null || true
    iptables -F FORWARD 2>/dev/null || true
    if command -v netfilter-persistent &>/dev/null; then
        netfilter-persistent save 2>/dev/null || true
    elif [[ -f "${_IPTABLES_RULES_V4}" ]]; then
        : > "${_IPTABLES_RULES_V4}"
    fi
    _done

    _step "Re-managing Ethernet devices"
    _found_eth=0
    while IFS= read -r _dev; do
        nmcli device set -- "$_dev" managed yes 2>/dev/null || true
        echo "      managed: ${_dev}"
        _found_eth=1
    done < <(nmcli -t -f TYPE,DEVICE device status 2>/dev/null \
        | { grep '^ethernet:' || true; } \
        | sed 's/^ethernet://')
    if [[ "$_found_eth" -eq 0 ]]; then
        echo "      (no Ethernet devices found)"
    fi

    echo ""
    echo "  Networking restored. Plug in an Ethernet cable and the device"
    echo "  should appear on the network within a few seconds."
    echo "  To re-provision: sudo welkin setup"
    echo "  To reinstall the package: sudo apt install ./welkin_<ver>_all.deb"
else
    echo ""
    echo "  Networking NOT restored. iptables INPUT DROP policy is still in"
    echo "  effect — this device is unreachable once this session ends."
    echo "  To restore manually:"
    echo "    sudo iptables -P INPUT ACCEPT && sudo iptables -F"
    echo "    sudo netfilter-persistent save"
fi

# ============================================================
# Done
# ============================================================
echo ""
echo "  ╔══════════════════════════════════════════════════════════════╗"
echo "  ║                    UNINSTALL COMPLETE                        ║"
echo "  ╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "  Welkin has been removed. The current SSH session is still open."
echo "  This session will close when you type 'exit' or 'logout'."
echo ""
echo "  Things that were NOT changed (may require manual cleanup):"
echo "    • getty@.service and serial-getty@.service remain masked"
echo "      (to unmask: sudo systemctl unmask getty@.service"
echo "                              serial-getty@.service)"
echo "    • journald Storage=persistent and SystemMaxUse remain set"
echo "    • BlueZ AutoEnable=true remains in /etc/bluetooth/main.conf"
echo "    • System packages (bluez, network-manager, etc.) remain installed"
echo "    • The admin SSH account and its password are unchanged"
echo ""
