# Welkin

Welkin is a **BLE-gated secure access layer** for a headless Raspberry Pi.
It is the lock on the door — nothing more.

Once provisioned, the device has **no ordinary WiFi or Ethernet networking**.
The only way to reach it is:

```
BLE authentication  →  enable-bt-network  →  Bluetooth PAN  →  SSH
```

Nothing can reach SSH without first authenticating over BLE. BLE and classic
Bluetooth are mutually exclusive at the radio level on the device's combo chip —
the BLE service stops while classic BT is active and restarts when it tears down.

---

## What Welkin does

- Cuts WiFi and Ethernet permanently at provisioning time
- Runs a BLE GATT server that authenticates credentials via PAM
- On successful admin auth, brings up a classic Bluetooth PAN and opens SSH
- Tears down the BT session immediately on BLE disconnect, logout, or link drop
- Returns a 20-byte health status string over BLE on demand (see `data-pull` below)
- Manages admin and viewer accounts via `manage-users.sh`

## What Welkin does not do

- **Not an ADS-B receiver or decoder** — Welkin has no knowledge of SDR
  hardware, aircraft data, or radio signals. An ADS-B decoder (readsb,
  dump1090, or any compatible tool) runs independently alongside Welkin.
- **Not a data storage or analysis tool** — Welkin does not record, process,
  or display flight data. All data access happens over SSH once BT PAN is up.
- **Not a monitoring dashboard** — the 20-byte `data-pull` characteristic is
  a go/no-go health check only. Full data is accessed via SSH tunnel to
  whatever the ADS-B decoder exposes locally (web map, files, live stream).
- **Not a mobile app** — Welkin is designed for use with generic, off-the-shelf
  BLE tools. No custom app will ever be built or required. nRF Connect (iOS/
  Android) is the reference client for BLE auth and status reads.
- **Not a WiFi or Ethernet solution** — once provisioned, those radios are
  gone. The only network path is Bluetooth PAN over an active BLE admin session.
- **Not a GPS or location service** — GPS hardware is optional and separate.
  Welkin reads GPS lock state for the status byte only; it does not use,
  store, or expose position data.

## What you need alongside Welkin

| Component | Role | Welkin's involvement |
|---|---|---|
| RTL-SDR dongle | Receives 1090 MHz ADS-B signals | Checks USB presence for `R` byte only |
| ADS-B decoder | Decodes signals, writes stats.json | Checks process liveness for `S` byte only |
| GPS module | Accurate position for range calculation | Checks fix state for `G` byte only |
| Battery + UPS | Powers the Pi in the field | Reads level for battery byte only |
| nRF Connect | BLE client on your phone | Required for auth and status reads |
| SSH client | Full access over BT PAN | Used after BLE auth succeeds |

Welkin checks the health of these components but does not control, configure,
or depend on any of them beyond what is listed above.

---

## Why

A headless field device has no business exposing a persistent network stack.
Every design choice optimises for two things: a small, well-defined attack
surface, and not running anything that does not need to run.

The battery constraint makes this more than a security choice — WiFi draws
150–300 mA continuously. Cutting it and replacing it with BLE (5–10 mA at
idle, radio fully off between sessions) meaningfully extends field runtime
without changing any other part of the system.

## How access works

1. Phone connects over BLE and writes `username:password` to the auth
   characteristic. Credentials are handed to PAM — no credential logic lives
   in the application code.
2. PAM authenticates and returns yes/no. Role (admin or viewer) is read
   from Linux group membership.
3. Admin only: a second BLE write triggers `bt_pan.py up`, which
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

- **`exe/welkin`** — the single entry point for all operator interactions.
  `welkin setup` provisions the device (one-time). `welkin add-viewer`,
  `welkin add-admin`, `welkin remove`, `welkin disable`, `welkin enable`,
  and `welkin reset-password` manage accounts after provisioning. Run
  `welkin` with no arguments for the full usage list. `welkin --version`
  prints the version. When installed as a package, available system-wide
  as `welkin`. When running from the repo, invoke as `exe/welkin`.

- **`runtime/app/service/ble-gatt-service.py`** — the BLE GATT server. Handles
  PAM authentication, role lookup, and the dead-man's switch teardown on
  BLE disconnect. Exposes three characteristics: `auth` (write),
  `data-pull` (read, any role), `enable-bt-network` (write, admin only).
  The `data-pull` characteristic returns exactly 20 bytes of UTF-8 plain
  text — a fixed-position status string readable directly in nRF Connect:
  ```
   RSG F N 36h 142 287
  ```
  Bytes: `!`/` ` alert, `R`/`r` radio (SDR hardware), `S`/`s` software
  (ADS-B decoder), `G`/`g` GPS lock, battery level (`0`–`9`/`F`), CPU
  temp (`L`/`N`/`H`/`C`), uptime (e.g. `36h`), aircraft seen last hour,
  max range in km. Uppercase = good, lowercase = problem. Full byte map
  and field definitions are in the project design rules (internal).
- **`runtime/app/os/bt_pan.py`** — brings up or tears down the
  classic-BT PAN for one authenticated device. Hard cap of 1 concurrent
  classic-BT session. Opens a per-interface SSH firewall rule on `up`,
  removes it on `down`.
- **`setup/script/manage-users.sh`** — creates and manages the two account
  types. Admin requires a BLE auth account (nologin, in the `admin` group)
  and an SSH account (real shell, sudo). Viewer requires only a BLE auth
  account (in the `viewer` group). Account names are your choice.
- **`setup/initial-first-run/firstrun.sh`** — non-interactive phase: installs
  packages, configures PAM/SSH/firewall, creates the BLE service account, deploys
  scripts to `/opt/welkin/`, starts the BLE GATT unit. Needs no account names.
  Can run unattended on first boot via Pi Imager's custom first-run mechanism.
  Called automatically by `setup.sh` if not already done.
- **`setup/initial-first-run/setup.sh`** — interactive phase and single entry
  point for first-time provisioning. Calls `firstrun.sh` if needed, then handles
  admin account creation (interactive password entry), BLE verification, network
  cutover, and cleanup. Deletes the entire `initial-first-run/` directory when
  done — provisioning scripts have no further purpose on the device.
- **`setup/initial-first-run/provision.yml`** — the Ansible playbook. Tasks
  tagged `account-setup` require account names and are run only by `setup.sh`.
  All other tasks run via `firstrun.sh` with no account names needed.
- **`setup/initial-first-run/disable-wifi-ethernet.sh`** — disables ordinary
  WiFi/Ethernet. Called by `setup.sh` after BLE verification. Irreversible
  without physical access to the device.
- **`setup/config.yml`** — the single source of truth for setup-time
  configurable values (PAM policy, SSH idle timeout, log rotation, service
  account names). Runtime behaviour (BT timeouts, BLE settings, port numbers,
  log paths) lives in `runtime/config.json`.

## First-time setup

### Prerequisites

- Raspberry Pi 3, 4, 5, or Zero 2 W — any model with an onboard Bluetooth
  combo chip. Earlier models without onboard Bluetooth are not supported.
- A micro-SD card (8 GB or larger) and a card reader for your laptop.
- **Raspberry Pi Imager** — download the installer for your OS from
  `raspberrypi.com/software` (available for Windows, macOS, and Linux).
  Install and open it before continuing.
- A laptop to SSH in during provisioning.
- **nRF Connect for Mobile** (iOS or Android) installed on your phone, to
  verify BLE access before cutting the network. Any GATT browser works;
  nRF Connect is the reference tool used here.
- This repo cloned to your laptop.

---

### Step 1 — flash the SD card

1. Open Raspberry Pi Imager.
2. Click **Choose Device** → select your Raspberry Pi model from the list.
3. Click **Choose OS** → scroll to **Raspberry Pi OS (other)** → select
   **Raspberry Pi OS Lite (64-bit)**. The Lite image has no desktop — it
   is the correct choice for a headless device.
4. Click **Choose Storage** → select your SD card. Double-check the size —
   this step erases the card.
5. Click **Next**. When prompted "Would you like to apply OS customisation
   settings?", click **Edit Settings**.

   In the **General** tab:
   - **Hostname** — set a name for the device on your network, e.g. `welkin`.
     You will use this to SSH in after boot.
   - **Username** and **Password** — Raspberry Pi OS no longer ships a default
     `pi` account. You must set a username here. Write it down: this account
     is your SSH admin — it already has sudo and becomes the `<ssh-account>`
     you enter in Step 4.
   - **Configure wireless LAN** — enter your WiFi SSID and password. This is
     the temporary network used only during provisioning; it is permanently
     disabled when setup finishes.
   - Set your **locale** (timezone, keyboard layout) if desired.

   In the **Services** tab:
   - Enable **SSH**.
   - Select **Use password authentication**.

   Click **Save**, then **Yes** to apply, then confirm to write. Wait for the
   write and verification to complete before removing the card.

6. Insert the SD card into the Raspberry Pi and power it on. Allow 1–2 minutes
   for first boot to complete before trying to connect.

---

### Step 2 — find the device and SSH in

After boot, find the device's IP address using one of:

- **mDNS (easiest):** `ssh <username>@<hostname>.local` — replace `<username>`
  and `<hostname>` with the values you set in Imager. This works on most LANs
  without needing the IP address at all.
- **Router:** check your router's admin page for the DHCP client list and look
  for the hostname you set.
- **Network scan:** `nmap -sn 192.168.1.0/24` — replace with your actual subnet.
  The Pi will appear with the hostname you set.

Once you have the address:

```bash
ssh <username>@<hostname>.local
# or: ssh <username>@<device-ip>
```

---

### Step 3 — get the repo onto the device

From your laptop, copy the repo to the Pi:

```bash
scp -r welkin <username>@<hostname>.local:~/
```

This creates `~/welkin/` on the Pi. Alternatively, clone it directly on the Pi
after SSH-ing in:

```bash
git clone https://github.com/techiesinha/welkin.git
```

Then change into the repo directory:

```bash
cd ~/welkin
```

---

### Step 4 — run setup

```bash
sudo exe/welkin setup
```

The script prompts for two account names and then runs everything. Here is the
exact sequence of prompts and what to enter at each one:

**Prompt 1 — BLE auth account name:**
```
BLE auth account name:
```
Enter a name for the BLE authentication account. This is a new account with no
login shell — its only purpose is BLE authentication. Example: `bleadmin`. The
name must be lowercase letters, digits, underscores or hyphens, start with a
letter, and be at most 32 characters.

**Prompt 2 — SSH account name:**
```
SSH account name:
```
Enter the username you created in Imager (Step 1). This account already exists
and already has sudo — `setup.sh` reuses it rather than creating a new one.

**Phase 1 (non-interactive, no prompts):**
`firstrun.sh` runs automatically. It installs Ansible, then uses Ansible to
install all packages (bluez, NetworkManager, auditd, etc.), configure PAM,
SSH, and the firewall, create the BLE service account, deploy scripts to
`/opt/welkin/`, and start the BLE GATT service. This takes several minutes
and produces no prompts. Do not interrupt it.

**Prompt 3 — BLE account password (input hidden):**
```
New password for <ble-account> (input hidden):
```
Type a password for the BLE auth account. This is the credential you will use
to authenticate over BLE. Input is hidden — nothing is displayed as you type.

**Prompt 4 — confirm password:**
```
Retype password for <ble-account> to confirm:
```
Type the same password again. If the two entries do not match, the playbook
aborts without creating the account — re-run `setup.sh` to try again.

**BLE verification pause:**
```
Have you confirmed BLE access works from your phone? Type 'yes' to continue:
```
**Do not type `yes` yet.** First verify BLE access from your phone (see the
BLE verification section below), then come back and type `yes`.

**Prompt 5 — final network cutover confirmation:**
```
Cut ordinary networking now? Type 'yes' to proceed, anything else to abort:
```
This is the point of no return. Type `yes` only after BLE has been verified.
After this, WiFi and Ethernet are permanently disabled — the device is
reachable only over Bluetooth from here on. The provisioning scripts are then
deleted from the device; everything needed is at `/opt/welkin/`.

---

### BLE verification (between prompts 4 and 5)

While `setup.sh` is waiting at the "Have you confirmed BLE access" prompt:

1. Open **nRF Connect** on your phone.
2. Go to the **Scanner** tab and start scanning. The device will appear as
   **WELKIN_XXXXX** (five uppercase characters unique to this device's hardware).
3. Tap **Connect** on the WELKIN_XXXXX entry.
4. Once connected, tap on the custom GATT service to expand it. You will see
   three characteristics. Two of them have a Write flag — tap the **first**
   writable one, the `auth` characteristic. Do not use the second writable
   one (`enable-bt-network`) — that is used after a successful auth to bring
   up classic Bluetooth and must not be written to during this verification step.
5. Tap the write (upload arrow) icon on the `auth` characteristic.
6. Set the value type to **UTF-8** and enter `<ble-account>:<password>` — the
   exact BLE account name and password you set at prompts 1, 3, and 4.
7. Send the write. nRF Connect may prompt for pairing/bonding — accept it.
8. If authentication succeeds, the write completes without an error. If it
   fails, check that the account name and password are correct, then retry.

Once you have confirmed the write succeeds, go back to the SSH session and
type `yes` at the waiting prompt.

---

### Alternative: Pi Imager first-run (automated Phase 1 on first boot)

This path runs `firstrun.sh` unattended before you SSH in. It is optional and
more involved than the standard path above.

**Requirements:**
- The full repo (at minimum `setup/initial-first-run/`) must be present on
  the SD card's root filesystem before first boot. Pi Imager embeds only the
  first-run script itself — it does not include the rest of the repo. Without
  `provision.yml` on the device, `firstrun.sh` fails immediately.
- You need to write both partitions: the boot partition (`bootfs`, FAT32,
  readable on any OS) for the script, and the root filesystem (`rootfs`, ext4)
  for the repo. The root filesystem is ext4 and not natively readable on
  Windows. On macOS, tools such as `ext4fuse` are required.

**Steps (Linux or macOS):**

1. Write the SD card with Raspberry Pi Imager using OS Customisation (hostname,
   username, SSH, WiFi) as described in Step 1 above. Do not eject the card yet.

2. Mount the root filesystem partition (`rootfs`). On Linux it may appear
   automatically; on macOS use `ext4fuse` or similar. Copy the repo into the
   home directory you configured in Imager:

   ```bash
   sudo cp -r welkin /media/<user>/rootfs/home/<username>/
   ```

3. Insert welkin's `firstrun.sh` into the Imager-generated boot script.
   **Do not simply append** — Imager's script ends with `exit 0`, so anything
   appended after it never runs. Instead, remove that final `exit` line, insert
   welkin's content, then put the `exit 0` back at the end:

   ```bash
   BOOTFS=/media/<user>/bootfs   # on macOS: /Volumes/bootfs

   # Strip the trailing exit line, append welkin's script, re-add exit.
   grep -v '^exit' "$BOOTFS/firstrun.sh" > /tmp/firstrun-combined.sh
   cat welkin/setup/initial-first-run/firstrun.sh >> /tmp/firstrun-combined.sh
   echo 'exit 0' >> /tmp/firstrun-combined.sh
   cp /tmp/firstrun-combined.sh "$BOOTFS/firstrun.sh"
   ```

   Verify the result looks correct before continuing:
   ```bash
   tail -30 "$BOOTFS/firstrun.sh"
   ```

4. Unmount both partitions safely, then insert the card and boot the Pi.
   `firstrun.sh` will run on first boot — packages, PAM, firewall, and the
   BLE service are all configured before you log in.

5. SSH in once the device is reachable (allow 5–10 minutes for first boot with
   package installation). Run `setup.sh` for the interactive tail:

   ```bash
   ssh <username>@<hostname>.local
   cd ~/welkin
   sudo exe/welkin setup
   ```

   It will prompt for account names and skip Phase 1 (already done).

---

### Step 5 — optional: hardware-level WiFi disable (Raspberry Pi)

The network cutover above disables WiFi through NetworkManager (persists across
reboots as long as NM's state directory is intact). For a stronger guarantee —
independent of OS state — also add to `/boot/firmware/config.txt`:

```
dtoverlay=disable-wifi
```

This prevents the WiFi chipset from initialising at the firmware level. It
survives NM reinstalls and survives losing NM's state directory. Revert it only
by mounting the SD card on another machine and removing the line.

---

### Recovery

There is no software recovery path after the network cutover. To restore
ordinary networking, mount the SD card on a laptop and either:
- Remove `dtoverlay=disable-wifi` from `/boot/firmware/config.txt` (if added),
  and restore NM state under `/var/lib/NetworkManager/`.
- Or re-flash the SD card entirely.

---

## Managing accounts after provisioning

```bash
# Add a viewer (BLE auth only, no SSH)
sudo welkin add-viewer <account>

# Add an admin (requires a BLE auth account and an SSH account)
sudo welkin add-admin <ble-account> <ssh-account>

# Remove an account permanently (run twice for an admin pair)
sudo welkin remove <account>

# Temporarily lock / unlock an account
sudo welkin disable <account>
sudo welkin enable <account>

# Reset a password
sudo welkin reset-password <account>
```

Account names can be anything valid on Linux (`[a-z][a-z0-9_-]{0,31}`).

If the SSH admin account changes after initial provisioning, update `AllowUsers`
in `/etc/ssh/sshd_config` and restart sshd:

```bash
sudo sed -i 's/^AllowUsers .*/AllowUsers <new-ssh-account>/' /etc/ssh/sshd_config
sudo systemctl reload ssh
```

## Access control

Everything under `/opt/welkin/runtime/` is owned by `root`, group `welkin-blesvc`,
with no permissions for anyone else (`0750` for directories, `0640` for files,
`0750` for `session-teardown.sh` which PAM calls directly). Log and run
directories are `0770 root:welkin-blesvc`. In practice this means:

| Account | Can see scripts? | Can run scripts? |
|---|---|---|
| `welkin-blesvc` (BLE service) | Yes — member of its own group | Yes — but only via its sudoers rule (exactly `bt_pan.py up/down/logout`) |
| SSH admin | Only via `sudo` | Only via `sudo` |
| Viewer BLE account | No — nologin shell, not in group | No |
| Admin BLE account | No — nologin shell, not in group | No |
| Any other system user | No | No |

The SSH admin is the system administrator and `sudo` is their intended access path.
Without `sudo` they cannot list `/opt/welkin/` or read any file inside it.

Log files (`/var/log/welkin/`) follow the same pattern — `0660 root:welkin-blesvc`.
To read logs as the SSH admin:

```bash
sudo tail -f /var/log/welkin/runtime-security.log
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
- Repeated failed BLE auth attempts are rate-limited at the application
  layer before they reach PAM, and PAM's own lockout policy is a second,
  independent backstop. An attacker within BLE range cannot lock out the
  admin account by simply sending wrong passwords.
- All configurable values are named constants in `config.yml`. No
  magic numbers in scripts.
- Logging uses explicit UTF-8 with a fixed locale (`C.UTF-8`) regardless
  of what the invoking context (sudo/systemd) provides.
