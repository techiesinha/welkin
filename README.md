# Welkin

Welkin is a security-hardened access layer for a Raspberry Pi running an
ADS-B aircraft tracker (RTL-SDR). Once provisioned, the Pi has **no ordinary
WiFi/Ethernet networking** — the only way to reach it is:

```
BLE authentication  →  enable-bt-network  →  Bluetooth PAN  →  SSH
```

Nothing can reach SSH without first authenticating over BLE. BLE and classic
Bluetooth are mutually exclusive at the radio level on the Pi's combo chip —
the BLE service stops while classic BT is active and restarts when it tears
down.

## Why

A portable, battery-operated tracker has no business exposing a persistent
network stack. Every design choice optimises for two things: a small,
well-defined attack surface, and not draining the battery with anything
that runs when it doesn't need to.

## How access works

1. Phone connects over BLE and writes `username:password` to the auth
   characteristic. The Pi hands this to PAM — no credential logic lives
   in the application code.
2. PAM authenticates and returns yes/no. Role (admin or viewer) is read
   from Linux group membership.
3. Admin only: a second BLE write triggers `enable-bt-network.sh`, which
   pairs and connects classic Bluetooth, opens a narrow SSH firewall rule
   on that interface only, and stops the BLE service for the duration.
4. SSH is now reachable over the Bluetooth PAN. The session hard cap
   (`max_session_seconds`, default 20 min) tears everything down
   automatically even if the connection is never closed.
5. On BLE disconnect, `ble-gatt-service.py` calls `enable-bt-network.sh down`
   as a dead-man's switch. The NetworkManager dispatcher hook fires within
   ~1 second of the BT link dropping for any reason (phone out of range,
   BT turned off, battery died).

## Files

- **`custom/script/ble-gatt-service.py`** — the BLE GATT server. Handles
  PAM authentication, role lookup, and the dead-man's switch teardown on
  BLE disconnect. Exposes three characteristics: `auth` (write),
  `data-pull` (read, any role), `enable-bt-network` (write, admin only).
- **`custom/script/enable-bt-network.sh`** — brings up or tears down the
  classic-BT PAN for one authenticated device. Hard cap of 1 concurrent
  classic-BT session. Opens a per-interface SSH firewall rule on `up`,
  removes it on `down`. Starts a session timer on `up`; cancels it on
  `down`.
- **`custom/script/manage-users.sh`** — creates and manages the two account
  types. Admin requires a BLE auth account (nologin, in the `admin` group)
  and an SSH account (real shell, sudo). Viewer requires only a BLE auth
  account (in the `viewer` group). Account names are your choice — the
  `_ble`/`_ssh` suffix convention used in provisioning is a suggestion,
  not enforced by this script.
- **`custom/script/generate-ble-suffix.sh`** — derives the device's BLE
  advertising name suffix from the Pi's hardware serial number. Deterministic
  and idempotent; produces a 5-character base32 string.
- **`custom/provisioning/site.yml`** — the Ansible playbook that installs
  everything: packages, PAM config, iptables default-deny baseline, sshd
  restrictions, systemd hardening, logrotate, auditd rules, and the
  NetworkManager dispatcher hook.
- **`custom/provisioning/setup.sh`** — the single entry point for first-time
  provisioning. Installs Ansible if needed, runs `site.yml`, then stops and
  asks you to confirm BLE access works from a real phone before the
  point-of-no-return step.
- **`custom/provisioning/disable-temporary-network.sh`** — disables ordinary
  WiFi/Ethernet. Run by hand after confirming BLE works. Irreversible without
  physical access to the Pi.
- **`custom/config.yml`** — the single source of truth for all configurable
  values (timeouts, limits, port numbers, PAM policy). Edit this and re-run
  `setup.sh` to apply any change.

## First-time setup

On the Pi, over its temporary network (WiFi or Ethernet from Raspberry Pi
Imager):

```bash
sudo ./custom/provisioning/setup.sh <admin-name>
```

`<admin-name>` becomes the stem for the initial admin account pair:
`<admin-name>_ble` (BLE auth) and `<admin-name>_ssh` (SSH). The playbook
pauses to ask you to set a password for `<admin-name>_ble`, then stops and
asks you to confirm BLE access from a real phone before disabling ordinary
networking.

## Managing accounts after provisioning

```bash
# Add a viewer (BLE auth only, no SSH)
sudo manage-users.sh add-viewer <account>

# Add an admin (requires a BLE auth account and an SSH account)
sudo manage-users.sh add-admin <ble-account> <ssh-account>

# Temporarily freeze an account (reversible)
sudo manage-users.sh disable <account>
sudo manage-users.sh enable  <account>

# Remove an account permanently
sudo manage-users.sh remove <account>

# Reset a password
sudo manage-users.sh reset-password <account>
```

Account names can be anything valid on Linux. The `_ble`/`_ssh` suffix
pattern is a convention — use it if it helps readability.

## Design notes

- No process runs continuously unless something is actively using it.
  The BLE service stops while classic BT is active. The session timer
  is a one-shot transient systemd unit, not a polling loop.
- Every irreversible step is a deliberate, manual, confirmed action —
  never folded into an unattended script.
- No credential logic lives in application code. PAM handles
  authentication; Linux groups handle roles.
- All configurable values are named constants in `config.yml`. No
  magic numbers in scripts.
- Logging uses explicit UTF-8 with a fixed locale (`C.UTF-8`) regardless
  of what the invoking context (sudo/systemd) provides.
