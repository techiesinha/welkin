# Welkin

Welkin is a security-hardened BLE/SSH access layer for headless devices.
Once provisioned, the device has **no ordinary WiFi/Ethernet networking** —
the only way to reach it is:

```
BLE authentication  →  enable-bt-network  →  Bluetooth PAN  →  SSH
```

Nothing can reach SSH without first authenticating over BLE. BLE and classic
Bluetooth are mutually exclusive at the radio level on the device's combo chip —
the BLE service stops while classic BT is active and restarts when it tears
down.

## Why

A headless device has no business exposing a persistent network stack.
Every design choice optimises for two things: a small, well-defined attack
surface, and not running anything that doesn't need to run.

## How access works

1. Phone connects over BLE and writes `username:password` to the auth
   characteristic. Credentials are handed to PAM — no credential logic lives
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
- **`custom/provisioning/provision.yml`** — the Ansible playbook that provisions
  the full system in one run: installs packages (bluez, NetworkManager,
  auditd, iptables-persistent, python-pam, bluezero); removes avahi-daemon;
  creates the BLE service's unprivileged system account and the admin/viewer
  role groups; deploys scripts to `/opt/welkin/` and generates `app.conf`
  from `config.yml`; configures PAM (pam_pwquality, pam_pwhistory,
  pam_faillock via a dedicated BLE PAM service); restricts SSH (AllowUsers,
  idle timeout, no root login); sets KillUserProcesses and masks getty/serial
  console logins; applies an iptables default-deny baseline; writes MOTD,
  journald cap, logrotate config, and auditd rules for tamper-sensitive files;
  creates the admin account pair interactively; writes the sudoers rule
  scoping the service account to `enable-bt-network.sh` only; installs and
  starts the BLE GATT systemd unit; and installs the NetworkManager dispatcher
  hook for automatic session teardown on BT link drop.
- **`custom/provisioning/setup.sh`** — the single entry point for first-time
  provisioning. Installs Ansible if needed, runs `provision.yml`, then stops and
  asks you to confirm BLE access works from a real phone before the
  point-of-no-return step.
- **`custom/provisioning/disable-wifi-ethernet.sh`** — disables ordinary
  WiFi/Ethernet. Run by hand after confirming BLE works. Irreversible without
  physical access to the device.
- **`custom/config.yml`** — the single source of truth for all configurable
  values (timeouts, limits, port numbers, PAM policy). Edit this and re-run
  `setup.sh` to apply any change.

## First-time setup

On the device, over its temporary network (WiFi or Ethernet from your device imaging tool):

```bash
sudo ./custom/provisioning/setup.sh <admin-name>
```

`<admin-name>` is used as the stem for the initial admin account pair:
`<admin-name>_ble` (BLE auth) and `<admin-name>_ssh` (SSH) — these suffixes
are a suggestion, not enforced. The playbook pauses to ask you to set a
password for the BLE auth account, then stops and asks you to confirm BLE
access from a real phone before disabling ordinary networking.

## Managing accounts after provisioning

```bash
# Add a viewer (BLE auth only, no SSH)
sudo manage-users.sh add-viewer <account>

# Add an admin (requires a BLE auth account and an SSH account)
sudo manage-users.sh add-admin <ble-account> <ssh-account>

# Remove an account permanently (run twice for an admin pair)
sudo manage-users.sh remove <account>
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
