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
4. SSH is now reachable over the Bluetooth PAN. BLE is stopped for the
   duration — the combo chip cannot run both at once.
5. Session ends on `logout` (PAM fires) or on BT link drop for any reason —
   phone out of range, BT turned off, battery died (NetworkManager dispatcher,
   fires within ~1 second). Both paths go through the same single teardown
   function: disconnect BT, forget pairing, remove SSH firewall rule, restart BLE.
6. For BLE-only sessions (viewer, or admin who never triggered classic BT),
   `ble-gatt-service.py` calls teardown on BLE disconnect and clears the
   in-memory session.

## Files

- **`custom/script/ble-gatt-service.py`** — the BLE GATT server. Handles
  PAM authentication, role lookup, and the dead-man's switch teardown on
  BLE disconnect. Exposes three characteristics: `auth` (write),
  `data-pull` (read, any role), `enable-bt-network` (write, admin only).
- **`custom/script/enable-bt-network.sh`** — brings up or tears down the
  classic-BT PAN for one authenticated device. Hard cap of 1 concurrent
  classic-BT session. Opens a per-interface SSH firewall rule on `up`,
  removes it on `down`.
- **`custom/script/manage-users.sh`** — creates and manages the two account
  types. Admin requires a BLE auth account (nologin, in the `admin` group)
  and an SSH account (real shell, sudo). Viewer requires only a BLE auth
  account (in the `viewer` group). Account names are your choice.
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

### Prerequisites

- Raspberry Pi (or any Linux device with a Bluetooth combo chip)
- SD card flashed with Raspberry Pi OS Lite (or equivalent headless Debian-based image)
  — use Raspberry Pi Imager with SSH enabled and a temporary WiFi/Ethernet configured
- A laptop to SSH in during provisioning
- A phone with a generic BLE tool (e.g. nRF Connect) to verify BLE access before
  cutting the network — no custom app is ever built or needed
- The repo cloned or copied to the device (see step 2 below)

### Step 1 — flash and boot

Flash the OS image, enable SSH in Imager settings, and boot the device. It will be
reachable over the temporary WiFi or Ethernet network you configured in Imager. SSH
in as the account the imager created (e.g. `pi` or whatever you named it at flash
time). That account becomes the SSH admin — it already has sudo.

### Step 2 — get the repo onto the device

```bash
# From your laptop, copy the repo over (or clone it directly on the device):
scp -r welkin/ pi@<device-ip>:~/welkin

# Then SSH in:
ssh pi@<device-ip>
cd ~/welkin
```

### Step 3 — run setup

```bash
sudo ./custom/provisioning/setup.sh <ble-account> <ssh-account>
```

`<ble-account>` is the BLE auth account (nologin shell, in the admin group).
`<ssh-account>` is the SSH account (real shell, sudo) — use the same account the
imager created (e.g. `pi`), or any existing account with sudo. Account names are
yours to choose.

What happens, in order:

1. Ansible is installed if not already present.
2. The provisioning playbook runs. Partway through, it pauses and asks you to type
   and confirm a password for `<ble-account>`. Type it at the terminal — input is
   hidden. This is the credential the BLE GATT service uses for PAM authentication.
3. The playbook finishes. The BLE GATT service is running.
4. `setup.sh` stops and asks you to confirm BLE access from your phone before going
   further. Open nRF Connect (or any GATT browser), find the device by its advertised
   name (`WELKIN_XXXXX`), and verify the auth characteristic accepts your BLE account
   credentials. **Do not continue until this works.**
5. Once you type `yes`, `disable-wifi-ethernet.sh` runs. It asks for a final
   confirmation, then permanently disables ordinary WiFi and Ethernet. After this
   point the only way to reach the device is BLE → classic BT → SSH.

### Step 4 — optional: hardware-level WiFi disable (Raspberry Pi)

The step above disables WiFi through NetworkManager (persists across reboots as long
as NM's state is intact). For a stronger guarantee — independent of OS state — also
add to `/boot/firmware/config.txt` (or `/boot/config.txt` on older Pi OS):

```
dtoverlay=disable-wifi
```

This prevents the WiFi chipset from initialising at boot at the firmware level. It
survives NM reinstalls and survives losing NM's state directory. Revert it only by
editing that file from another machine or mounting the SD card on a laptop.

### Reverting (recovery)

There is no software recovery path after step 5. To restore ordinary networking:
plug in a monitor and keyboard, or mount the SD card on a laptop and edit
`/boot/firmware/config.txt` or the NM state in `/var/lib/NetworkManager/`.

## Managing accounts after provisioning

```bash
# Add a viewer (BLE auth only, no SSH)
sudo /opt/welkin/custom/script/manage-users.sh add-viewer <account>

# Add an admin (requires a BLE auth account and an SSH account)
sudo /opt/welkin/custom/script/manage-users.sh add-admin <ble-account> <ssh-account>

# Remove an account permanently (run twice for an admin pair)
sudo /opt/welkin/custom/script/manage-users.sh remove <account>
```

Account names can be anything valid on Linux.

## Access control

Everything under `/opt/welkin/` is owned by `root`, group `welkin-blesvc`, with no
permissions for anyone else (`0750` for directories and scripts, `0640` for
`app.conf`, `0770` for the log directory). In practice this means:

| Account | Can see scripts? | Can run scripts? |
|---|---|---|
| `welkin-blesvc` (BLE service) | Yes — member of its own group | Yes — but only via its sudoers rule (exactly `enable-bt-network.sh up/down/logout`) |
| SSH admin | Only via `sudo` | Only via `sudo` |
| Viewer BLE account | No — nologin shell, not in group | No |
| Admin BLE account | No — nologin shell, not in group | No |
| Any other system user | No | No |

The SSH admin is the system administrator and `sudo` is their intended access path.
Without `sudo` they cannot list `/opt/welkin/` or read any file inside it.

Log files (`/opt/welkin/custom/log/`) follow the same pattern — `0660 root:welkin-blesvc`.
To read logs as the SSH admin:

```bash
sudo tail -f /opt/welkin/custom/log/enable-bt-network.log
sudo journalctl -u welkin-ble
```

SSH is restricted to the admin SSH account only (`AllowUsers` in `sshd_config`). No
other account — including the BLE auth accounts, which have nologin shells — can
reach SSH at all.

## Design notes

- No process runs continuously unless something is actively using it.
  The BLE service stops while classic BT is active and restarts when it
  tears down.
- Every irreversible step is a deliberate, manual, confirmed action —
  never folded into an unattended script.
- No credential logic lives in application code. PAM handles
  authentication; Linux groups handle roles.
- All configurable values are named constants in `config.yml`. No
  magic numbers in scripts.
- Logging uses explicit UTF-8 with a fixed locale (`C.UTF-8`) regardless
  of what the invoking context (sudo/systemd) provides.
