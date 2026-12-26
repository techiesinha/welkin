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
- **`custom/initial-first-run/firstrun.sh`** — non-interactive phase: installs
  packages, configures PAM/SSH/firewall, creates the BLE service account, deploys
  scripts to `/opt/welkin/`, starts the BLE GATT unit. Needs no account names.
  Can run unattended on first boot via Pi Imager's custom first-run mechanism.
  Called automatically by `setup.sh` if not already done.
- **`custom/initial-first-run/setup.sh`** — interactive phase and single entry
  point for first-time provisioning. Calls `firstrun.sh` if needed, then handles
  admin account creation (interactive password entry), BLE verification, network
  cutover, and cleanup. Deletes the entire `initial-first-run/` directory when
  done — provisioning scripts have no further purpose on the device.
- **`custom/initial-first-run/provision.yml`** — the Ansible playbook. Tasks
  tagged `account-setup` require account names and are run only by `setup.sh`.
  All other tasks run via `firstrun.sh` with no account names needed.
- **`custom/initial-first-run/disable-wifi-ethernet.sh`** — disables ordinary
  WiFi/Ethernet. Called by `setup.sh` after BLE verification. Irreversible
  without physical access to the device.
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
sudo ./custom/initial-first-run/setup.sh
```

The script prompts you for both account names. `<ble-account>` is the BLE auth
account (nologin shell, in the admin group). `<ssh-account>` is the SSH account
(real shell, sudo) — use the same account the imager created (e.g. `pi`), or any
existing account with sudo. Account names are yours to choose.

What happens, in order:

1. `firstrun.sh` runs (Phase 1 — non-interactive): installs Ansible and all
   packages, configures PAM/SSH/firewall, creates the service account, deploys
   scripts to `/opt/welkin/`, starts the BLE GATT service. No prompts.
2. The provisioning playbook runs the account-setup tasks. It pauses and asks
   you to type and confirm a password for `<ble-account>`. Input is hidden.
   This is the credential used for PAM authentication over BLE.
3. `setup.sh` stops and asks you to confirm BLE access from your phone. Open
   nRF Connect (or any GATT browser), find the device by its advertised name
   (`WELKIN_XXXXX`), and verify the auth characteristic accepts your BLE account
   credentials. **Do not continue until this works.**
4. Once you type `yes`, `disable-wifi-ethernet.sh` runs and permanently disables
   WiFi and Ethernet. After this point the only way to reach the device is BLE → BT → SSH.
5. `setup.sh` deletes the `initial-first-run/` directory. Provisioning scripts
   are gone from the device; everything needed is at `/opt/welkin/`.

### Alternative: Pi Imager first-run (automated Phase 1)

If you want Phase 1 to run unattended on first boot (before you SSH in):

1. In Raspberry Pi Imager, set `custom/initial-first-run/firstrun.sh` as the
   custom first-run script.
2. Write the SD card. On first boot, `firstrun.sh` runs automatically — packages,
   PAM, firewall, BLE service, all configured before you log in.
3. SSH in. Run `setup.sh` for the interactive tail (accounts, BLE verify, cutover):

   ```bash
   sudo ~/welkin/custom/initial-first-run/setup.sh
   ```

   It will prompt for account names. `setup.sh` detects that `firstrun.sh`
   already ran and skips Phase 1.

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
