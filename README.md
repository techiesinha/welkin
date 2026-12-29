# Welkin — by Sixpack Lab

Welkin is a **BLE-gated access layer** for a headless Raspberry Pi.

Once provisioned, the device has no WiFi or Ethernet. The only way to reach it is:

```
BLE authentication  →  enable-bt-network  →  Bluetooth PAN  →  SSH
```

Nothing reaches SSH without first authenticating over BLE.

---

## What Welkin does

- Cuts WiFi and Ethernet permanently at provisioning time
- Runs a BLE GATT server that authenticates credentials via PAM
- On successful admin auth, brings up classic Bluetooth PAN and opens SSH
- Tears down the BT session immediately on BLE disconnect, logout, or link drop
- Returns a 20-byte health status string over BLE on demand (`data-pull`)
- Manages admin and viewer accounts via `welkin <command>`

## What Welkin does not do

Welkin has no knowledge of the application hardware running alongside it. It checks peripheral health for the status packet but does not control or configure any of it.

The 20-byte `data-pull` characteristic is a health snapshot only. Full data access happens over SSH once BT PAN is up. nRF Connect is the reference BLE client. No custom app.

---

## Why

A headless field device has no business exposing a persistent network stack. The attack surface is narrow by design. WiFi draws 150–300 mA continuously; BLE draws 5–10 mA at idle, with the radio fully off between sessions.

---

## First-time setup

### What you need

- Raspberry Pi 3, 4, 5, or Zero 2 W (any model with onboard Bluetooth)
- Micro-SD card (8 GB or larger) and a card reader
- **Raspberry Pi Imager** from `raspberrypi.com/software`
- **nRF Connect** (iOS or Android) to verify BLE before cutting the network
- The Welkin `.deb` from [GitHub Releases](https://github.com/techiesinha/welkin/releases)

---

### Step 1: Flash the SD card

Open Raspberry Pi Imager:

1. **Choose Device**: select your Pi model
2. **Choose OS**: Raspberry Pi OS (other) > **Raspberry Pi OS Lite (64-bit)**
3. **Choose Storage**: select your SD card (this erases it)
4. Click **Next** > **Edit Settings**:
   - **Hostname**: e.g. `welkin`
   - **Username / Password**: set these now. Write them down. This becomes the SSH admin account.
   - **Wireless LAN**: your WiFi credentials (temporary; disabled when setup finishes)
   - **Services** tab: enable SSH, password authentication
5. Save, confirm, write, and verify. Insert the SD card and power on the Pi.

---

### Step 2: SSH in

After boot (allow 1–2 minutes):

```bash
ssh <username>@<hostname>.local
# or: ssh <username>@<device-ip>
```

The Pi has WiFi at this point. That stays up until `welkin setup` finishes in Step 4.

---

### Step 3: Install Welkin

Download the package directly on the Pi:

```bash
wget https://github.com/techiesinha/welkin/releases/download/v<version>/welkin_<version>_all.deb
sudo apt install ./welkin_<version>_all.deb
```

Or, if you prefer to download to a laptop first, copy it over from a second terminal:

```bash
scp welkin_<version>_all.deb <username>@<hostname>.local:~/
```

Then back in the Pi SSH session:

```bash
sudo apt install ./welkin_<version>_all.deb
```

`apt install` resolves and installs any missing dependencies automatically.

---

### Step 4: Run setup

```bash
sudo welkin setup
```

The script prompts for:

1. **BLE account name**: a new nologin account used only for BLE authentication
   (e.g. `bleadmin`). Names must start with a lowercase letter, use only `a-z`,
   `0-9`, `_`, `-`, and be at most 32 characters.
2. **SSH account name**: the username you created in Imager (this account already
   exists; setup reuses it rather than creating a new one).

It then installs packages, configures the system, and prompts you to type and
confirm a password for the BLE account. After that it pauses for BLE verification.

**Do not type `yes` at the BLE verification prompt until you have confirmed BLE
access from your phone (see below). After `yes`, WiFi and Ethernet are permanently
disabled and the provisioning scripts are removed from the device.**

---

### BLE verification (before the final `yes`)

While `welkin setup` is waiting at the verification prompt:

1. Open **nRF Connect** > Scanner tab > start scanning > look for **WELKIN_XXXXX**
2. Tap **Connect**
3. Expand the custom GATT service > find the **`auth`** characteristic (Write flag;
   do not use the `enable-bt-network` characteristic)
4. Tap the write (upload arrow) icon > set the value type to **UTF-8** >
   enter `<ble-account>:<password>` (the account name and password you just set)
5. Send the write. If authentication succeeds, it completes without error.

Once confirmed, return to the SSH session and type `yes`.

---

### Optional: hardware-level WiFi disable

For a guarantee independent of OS state, add to `/boot/firmware/config.txt`:

```
dtoverlay=disable-wifi
```

This prevents the WiFi chipset from initialising at firmware level and survives
NetworkManager reinstalls. Revert by mounting the SD card on another machine and
removing the line.

---

### Recovery

There is no software recovery path after the network cutover. To restore ordinary
networking, mount the SD card on a laptop, restore NetworkManager state under
`/var/lib/NetworkManager/` (and remove `dtoverlay=disable-wifi` from
`/boot/firmware/config.txt` if added), or re-flash the SD card entirely.

---

## Managing accounts

```bash
sudo welkin add-viewer <account>           # BLE auth only, no SSH
sudo welkin add-admin  <ble> <ssh>         # BLE + SSH admin pair
sudo welkin remove     <account>           # permanent removal
sudo welkin disable    <account>           # temporary lock
sudo welkin enable     <account>           # unlock
sudo welkin reset-password <account>       # reset password
```

Account names: lowercase letters, digits, `_` or `-`, start with a letter, max 32 chars.

If the SSH admin account changes after provisioning:

```bash
sudo welkin set-ssh-admin <new-ssh-account>
```

---

## Bridge

The bridge reads stats from an external data source and writes a 7-byte payload into
the last bytes of the `data-pull` characteristic every 60 seconds. It runs as a
background service, enabled by default. Only one bridge can be active at a time.

```bash
welkin-bridge list                       # list available bridges and which is active
welkin-bridge status                     # show active bridge and current payload
sudo welkin-bridge select <name>         # switch active bridge
sudo welkin-bridge disable               # stop and disable the bridge service
sudo welkin-bridge enable                # enable and start the bridge service
welkin status                            # overall view: BLE service, bridge, payload
```

The active bridge is set in `bridge/config.json` (`active_bridge` key). Each bridge
lives in its own subdirectory under `bridge/` with a `label` in its own `config.json`.
`welkin-bridge list` reads that directory structure directly as the single source of
truth for available bridges. If the bridge is not running, the payload bytes show
`000 000`.

---

## data-pull packet format

Every read of the `data-pull` characteristic returns exactly 20 bytes of ASCII text.
All byte positions are fixed; no framing, no length prefix.

```
Byte:  1   2   3   4   5   6   7   8   9  10  11  12  13  14  15  16  17  18  19  20
       !   R   S   G       F       N       3   6   h       1   4   2       2   8   7
```

| Bytes | Field | Values |
|---|---|---|
| 1 | Alert | `!` any fault present / ` ` all normal |
| 2 | Radio | `R` hardware detected / `r` missing |
| 3 | Software | `S` process running and fresh / `s` crashed or stale |
| 4 | GPS | `G` fix acquired / `g` no fix |
| 5 | — | space |
| 6 | Battery | `0`–`9` percentage decile / `F` full / `?` no sensor |
| 7 | — | space |
| 8 | CPU temp | `L` below 0°C / `N` normal / `H` elevated / `C` throttling |
| 9 | — | space |
| 10–12 | Uptime | 3 chars, e.g. `36h`, `04d`, `02W` |
| 13 | — | space |
| 14–20 | Bridge payload | 7 bytes written by the active bridge |

Bytes 1–13 are owned by Welkin. Bytes 14–20 are written by the bridge service;
Welkin reads them blindly with no knowledge of their content.

The alert byte (byte 1) is `!` if any of bytes 2–4 are lowercase, battery is `0` or
`1`, or CPU is `H` or `C`. Read bytes 2–4 to identify which peripheral has faulted.

Uptime resets to `00s` on each reboot. Units switch automatically:
`s` seconds → `m` minutes → `h` hours → `d` days → `W` weeks → `M` months → `Y` years.

---

## How access works

1. Phone writes `username:password` to the BLE auth characteristic. PAM
   authenticates; role (admin or viewer) is read from Linux group membership.
2. Admin only: a second BLE write triggers classic Bluetooth PAN, pairs the phone,
   opens an SSH firewall rule on the BT interface, and stops the BLE service.
3. SSH is reachable over Bluetooth PAN. BLE and classic BT are mutually exclusive
   on the combo chip; the BLE service stops while classic BT is active.
4. Session ends on `logout` (PAM fires teardown) or BT link drop for any reason:
   phone out of range, BT off, battery dead. NetworkManager dispatcher fires within
   ~1 second. Both paths run the same teardown: disconnect BT, forget pairing,
   remove SSH firewall rule, restart BLE.

---

## Access control

Everything under `/opt/welkin/runtime/` is owned `root:welkin-blesvc`, mode `0640`
(files) / `0750` (directories). `session-teardown.sh` is `0750 root:root` (PAM
calls it as root). No other account can read or run anything there without `sudo`.

The bridge data directory `/opt/welkin/data/` is `0775 root:welkin-bridge`. The
bridge service runs as the dedicated `welkin-bridge` system user and group
(both created automatically at install time). Only `welkin-bridge` can write
there; the status file itself is `0644` so the runtime service can read it.

Log files at `/var/log/welkin/` are `0660 root:welkin-blesvc`. To read them:

```bash
sudo welkin logs            # security log — auth outcomes, PAN events
sudo welkin logs service    # BLE service journal
sudo welkin logs bridge     # bridge service journal
```

SSH is restricted to the admin SSH account only (`AllowUsers` in `sshd_config`).

---

## Design notes

- No credential logic lives in application code. PAM authenticates; Linux groups
  determine roles.
- Admin and viewer cannot be authenticated simultaneously; enforced at the auth
  gate, not by policy.
- Repeated failed BLE auth attempts are rate-limited at the application layer
  (minimum interval between attempts, plus a per-address failure cap) before
  reaching PAM. PAM's own lockout policy is a second, independent backstop.
  Both layers use the same threshold (3 failures) so both are always reachable.
- Status file writes are atomic (temp file + rename) with `fdatasync` and
  directory sync, so a crash between the write and rename never leaves a partial
  or zero-length payload visible to the runtime.
- No process runs continuously unless something is actively using it. The BLE
  service stops while classic BT is active and restarts when it tears down.
- Every irreversible step requires explicit confirmation. Nothing destructive runs unattended.
