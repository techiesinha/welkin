# Welkin

Welkin is a **BLE-gated access layer** for a headless Raspberry Pi.

Once provisioned, the device has no WiFi or Ethernet. The only way to reach it is:

```
BLE authentication  ->  enable-bt-network  ->  Bluetooth PAN  ->  SSH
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

A headless field device has no business exposing a persistent network stack. The attack surface is narrow by design. WiFi draws 150-300 mA continuously; BLE draws 5-10 mA at idle, with the radio fully off between sessions.

---

## First-time setup

> **Third-party tools:** Raspberry Pi Imager, nRF Connect, Termius, JuiceSSH,
> and Prompt are independent products not affiliated with or endorsed by this
> project. They are referenced here only because they are widely available and
> convenient for setup and testing. Welkin uses standard protocols -- any SD card
> flashing tool, any BLE scanner app that supports GATT characteristic writes,
> and any standard SSH client will work.

### What you need

- Raspberry Pi 3, 4, 5, or Zero 2 W (any model with onboard Bluetooth)
- Micro-SD card (8 GB or larger) and a card reader
- **Raspberry Pi Imager** from `raspberrypi.com/software`
- **nRF Connect** (iOS or Android) to verify BLE before cutting the network

---

### Step 1: Flash the SD card

> Official guide: [Raspberry Pi Getting Started](https://www.raspberrypi.com/documentation/computers/getting-started.html#imager-install)

Open Raspberry Pi Imager (v2.x has a sidebar with separate sections):

1. **Choose Device**: select your Pi model
2. **Choose OS**: Raspberry Pi OS (other) > **Raspberry Pi OS Lite (64-bit)**
3. **Choose Storage**: select your SD card (this erases it)
4. Click **Next** > then work through the Customisation sections in the sidebar:
   - **Hostname**: e.g. `welkin`. Write this down -- you need it to SSH in.
   - **User**: set a username and password. Write both down. This becomes the SSH admin account.
   - **Wi-Fi**: enter the SSID and password of the WiFi network you want the Pi to join after boot. Some Pi models do not support 5 GHz -- check your model's specs and use the 2.4 GHz SSID if in doubt. The password field may show "Saved (hidden)" -- do not leave it on a saved value you cannot verify. Type the password explicitly so you know it is correct. If either field is wrong the Pi will not appear on the network and you will need to re-flash to fix it.
   - **Remote access**: enable SSH, password authentication
5. Save, confirm, write, and verify. Insert the SD card and power on the Pi.

---

### Step 2: SSH in

**Username and hostname** come from what you typed in Imager's "Edit Settings" screen:
- **Username**: the username you set (e.g. `pi`)
- **Hostname**: the hostname you set (e.g. `welkin`) -- connect as `welkin.local`

The Pi connects to WiFi automatically on first boot using the SSID and password you entered in Imager's "Edit Settings" screen (Step 1). Make sure your laptop is on the same WiFi network.

> **Pi not appearing on the network?** The most likely cause is a typo in the WiFi credentials. Re-flash the SD card in Imager with the correct SSID and password -- it takes 2-3 minutes and nothing is lost at this stage.

**SSH from** any terminal on your laptop:
- **Windows**: open PowerShell or Command Prompt (OpenSSH is built into Windows 10/11)
- **Mac / Linux**: open Terminal

After boot (allow 1-2 minutes):

```bash
ssh <username>@<hostname>.local
```

A successful SSH connection is your confirmation that the Pi has joined the network -- there is no screen or indicator on a headless Pi. If the connection times out or the host is not found, the WiFi credentials are likely wrong and you need to re-flash.

**If `<hostname>.local` does not resolve** -- this is a Windows-only issue; Mac and Linux resolve `.local` reliably. The two common causes:

1. **Security software (Norton, McAfee, Kaspersky, etc.) classifying the network as Restricted or Public.** mDNS is blocked on restricted networks. Fix: open your security software's firewall or network settings and change the trust level for your current WiFi/Ethernet network to **Trusted** or **Private**.

2. **Windows network profile set to Public.** Go to **Settings -> Network & Internet -> WiFi (or Ethernet) -> Properties** and set the network profile to **Private**.

If neither fix works or you want to skip troubleshooting, find the Pi's IP directly:

```powershell
# In PowerShell -- run after the Pi has booted
1..254 | ForEach-Object { ping -n 1 -w 200 "192.168.1.$_" | Out-Null }; arp -a
```

Look for the new entry in the `192.168.1.x` range that wasn't there before. Then connect using the IP:

```bash
ssh <username>@<device-ip>
```

The Pi has WiFi at this point. That stays up until `welkin setup` finishes in Step 3.

---

### Step 3: Install and provision

Run this single command on the Pi. It downloads the latest release from GitHub, installs it, and takes you straight into the interactive setup:

```bash
wget -qO bootstrap.sh https://raw.githubusercontent.com/techiesinha/welkin/main/setup/bootstrap.sh
sudo bash bootstrap.sh
```

**If the Pi has no internet access** (for example, you are on an isolated network or prefer to transfer the file yourself), download the `.deb` from the [GitHub Releases page](https://github.com/techiesinha/welkin/releases) on your laptop, copy it to the Pi, then install and run setup manually:

```bash
# From your laptop
scp welkin_<version>_all.deb <username>@<hostname>.local:~/

# On the Pi
sudo apt install ./welkin_<version>_all.deb
sudo welkin setup
```

`apt install` resolves and installs all dependencies automatically.

The setup script prompts for:

1. **BLE account name**: a new nologin account used only for BLE authentication (e.g. `admin_ble`). Names must start with a lowercase letter, use only `a-z`, `0-9`, `_`, `-`, and be at most 7 characters (to fit inside the 20-byte BLE packet).

The SSH account is auto-detected from the account you used to run `sudo` -- no prompt needed.

It then configures the system and prompts you to type and confirm a password for the BLE account. After that it pauses for BLE verification.

**Do not type `yes` at the BLE verification prompt until you have confirmed BLE access from your phone (see below). After `yes`, WiFi and Ethernet are permanently disabled.**

---

### BLE verification (before the final `yes`)

In nRF Connect, each characteristic shows its label when you expand it -- look for the text under **Descriptors** (the 0x2901 User Description). Use these labels to identify which characteristic is which:

| Label | What to do |
|---|---|
| `Login+Status: write user:pass, read health` | Write credentials; read health data once authenticated |
| `SSH: read status, write connect (admin)` | Write `connect` to open BT PAN (admin only) |

While `welkin setup` is waiting at the verification prompt:

1. Open **nRF Connect** > Scanner tab > start scanning > look for **WELKIN_XXXXX**
2. Tap **Connect**
3. Expand the custom GATT service > find the characteristic labelled **`Login+Status: write user:pass, read health`**
4. Tap the write (upload arrow) icon > set the value type to **UTF-8** > enter `<ble-account>:<password>` (the account name and password you just set)
5. Send the write. If authentication succeeds, it completes without error.

Once confirmed, return to the SSH session and type `yes`.

---

### Optional: hardware-level WiFi disable

For a guarantee independent of OS state, add to `/boot/firmware/config.txt`:

```
dtoverlay=disable-wifi
```

This prevents the WiFi chipset from initialising at firmware level and survives NetworkManager reinstalls. Revert by mounting the SD card on another machine and removing the line.

---

### Recovery

There is no software recovery path after the network cutover. To restore ordinary networking, mount the SD card on a laptop, restore NetworkManager state under `/var/lib/NetworkManager/` (and remove `dtoverlay=disable-wifi` from `/boot/firmware/config.txt` if added), or re-flash the SD card entirely.

---

## Upgrading

Upgrades download a release from GitHub. The Pi must have internet access -- enable Bluetooth tethering on your phone first, then SSH in.

```bash
sudo welkin upgrade                    # install the latest release
sudo welkin install 1.2.0             # install a specific version
```

Installing a version lower than what is currently installed is allowed. The command will warn you that it is a downgrade and then proceed.

**Clean install** -- use this if you want to start completely fresh. It wipes all operator-set configuration under `/opt/welkin/` and rebuilds it from package defaults. System-level settings (SSH config, PAM, iptables, user accounts, WiFi disabled state) are not touched.

```bash
sudo welkin clean upgrade             # wipe configs, then install latest
sudo welkin clean install 1.2.0       # wipe configs, then install a specific version
```

You will be asked to type `YES` to confirm before anything is deleted.

After a clean install, check your runtime configuration (`/opt/welkin/runtime/config.json`) -- values like `sdr_usb_id`, `gps_device`, and `pan_static_ip` are reset to defaults and may need to be updated for your hardware.

---

## Health and diagnostics

### Full health report

```bash
welkin health
```

Shows a human-readable snapshot of every monitored system component: alert status, radio, software decoder (with actual process name), GPS fix and satellite count, battery, CPU temperature band, CPU frequency, load average, under-voltage flags, RAM, storage, connected BLE devices, Bluetooth network state, internet reachability, IP addresses, mDNS name, service restart counts, and uptime.

The alert line at the top is `OK` when all fields are in normal range and `FAULT` when any field needs attention. The GPS line shows `Locked(6)` (satellite count in brackets) or `No fix`.

### GPS detail

```bash
welkin gps
```

Shows full NMEA data from the GPS module: fix quality, satellites in use, HDOP with quality label, latitude, longitude, altitude, geoid separation, UTC time, date, speed over ground, true track, and DGPS correction age. If the GPS device is not connected, it reports which device path is configured so you can verify the hardware connection.

### SDR radio detail

```bash
welkin radio
```

Shows the SDR dongle's USB hardware info (manufacturer, product name, serial number, firmware version, USB speed, bus and device numbers, max power draw) and the running decoder process name with its stats file age. Useful for confirming the correct dongle is detected and the decoder is writing fresh stats.

---

## How access works

1. Open **nRF Connect** on your phone, connect to **WELKIN_XXXXX**, find the characteristic labelled **`Login+Status: write user:pass, read health`**, and write `username:password` (UTF-8). PAM authenticates; role (admin or viewer) is read from Linux group membership.

2. Admin only: find the characteristic labelled **`SSH: read status, write connect (admin)`** and write `connect` to it. The Pi makes itself discoverable over classic Bluetooth and waits for your phone to pair.

3. Enable **Bluetooth tethering** on your phone before pairing. Do this now if you haven't already:
   - **Android**: Settings → Connections → Mobile Hotspot and Tethering → Bluetooth tethering → on
   - **iPhone**: Settings → Personal Hotspot → Allow Others to Join → on

4. On your phone, open **Settings → Bluetooth**. After a few seconds **WELKIN_XXXXX** appears in the list of available devices. Tap it.

   A **pairing request** appears with a 6-digit passkey. Tap **Pair** to confirm. The Pi auto-accepts -- no action needed there.

   After the passkey is confirmed, the Pi connects to your Bluetooth tethering automatically. You do not need to tap anything else in Bluetooth settings -- the connection completes on its own within a few seconds.

   > **Paired but no internet?** This is an Android timing issue where the tethering service isn't ready when the connection attempt arrives. Toggle Bluetooth tethering **off then on** in Android settings, then return to nRF Connect, write `connect` again, and re-pair. The second attempt succeeds reliably.

5. SSH into the Pi using any standard SSH client. The default BT PAN IP is `192.168.44.44`.
   - **Phone**: use any SSH client app (e.g. Termius or JuiceSSH on Android, Prompt on iOS). Connect to `192.168.44.44`, port 22.
   - **Laptop / desktop**: connect your laptop to your phone's hotspot, then:
     ```bash
     ssh <ssh-username>@192.168.44.44
     ```

6. Session ends on BLE disconnect, `logout`, or BT link drop (phone out of range, BT off, battery dead). All paths run the same teardown: disconnect BT, forget pairing, remove firewall rule, restart BLE.

---

## Managing accounts

### Account model

Welkin has two roles: **admin** and **viewer**.

**Admin** requires two separate Linux accounts:
- A **BLE account** (`<ble>`) -- used only for BLE authentication. No shell, no sudo. You choose the name (e.g. `admin_ble`). Max 7 characters.
- An **SSH account** -- the account you created in Raspberry Pi Imager when flashing the SD card (e.g. `pi`). This already exists; it is not touched by `add-ble-admin`. Has a shell and sudo.

The two accounts are independent credentials with no technical connection between them. The BLE account authenticates you over Bluetooth; once BT PAN is up you SSH in using the SSH account. A compromised BLE password never grants SSH access, and vice versa.

**Viewer** requires one account -- BLE auth only, no SSH counterpart.

There is exactly one admin at a time. If you need to hand it to a different person: remove the existing admin first, then add the new one.

### Commands

```bash
sudo welkin add-ble-admin <ble>        # add the admin BLE account (one admin at a time)
sudo welkin add-viewer <account>       # add a viewer BLE account
sudo welkin remove     <account>       # permanent removal
sudo welkin disable    <account>       # temporary lock (account kept, password locked)
sudo welkin enable     <account>       # unlock a disabled account
sudo welkin reset-password <account>   # reset password interactively
```

Account names: lowercase letters, digits, `_` or `-`, start with a letter. BLE accounts are limited to 7 characters. SSH and viewer accounts can be up to 32 characters.

If the SSH admin account changes after provisioning:

```bash
sudo welkin set-ssh-admin <new-ssh-account>
```

---

## Bridge

The bridge reads stats from an external data source and writes a 7-byte payload into the last bytes of the `data-pull` characteristic every 60 seconds. It runs as a background service, enabled by default. Only one bridge can be active at a time.

```bash
welkin-bridge list                     # list known decoder types; active one is marked
welkin-bridge status                   # show active bridge and current payload
sudo welkin-bridge select <name>       # switch active bridge and restart the service
sudo welkin-bridge disable             # stop and disable the bridge service
sudo welkin-bridge enable              # enable and start the bridge service
welkin status                          # overall view: BLE service, bridge, payload
```

`welkin-bridge list` reads `common/decoders/` as the source of available decoder types. If a decoder type has no matching implementation under `bridge/`, it is shown as `(unsupported)`. The active bridge is marked with `*`.

---

## data-pull status string

Every read returns 20 bytes. Examples:

```
 RSG F N 14h 142 287   all good
!rsg 1 C 03s 000 000   radio down, software down, no GPS, battery critical, CPU critical
```

A `!` in the first position means a fault. Read `RSG` to find which peripheral: uppercase = ok, lowercase = fault.

| Field | What it shows |
|---|---|
| `R` / `r` | **Radio** -- SDR USB dongle detected by the OS. `r` = hardware missing or not recognised. |
| `S` / `s` | **Software** -- decoder process running AND stats file written within the last 90 s. `s` = process dead or stats stale (decoder hung). |
| `G` / `g` | **GPS** -- GPS module has a valid fix. `g` = no fix (just started, obstructed sky, or module fault). |
| Battery | `0`-`9` (% decile), `F` full, `?` no sensor |
| CPU temp | `L` below 0 C / `N` 0-74 C normal / `H` 75-79 C high / `C` 80 C or above critical |
| Uptime | 3 chars: `36h`, `04d`, `02W`, etc. |
| Last 7 bytes | Bridge payload -- format depends on the active bridge |

**ADS-B bridge payload** (`NNN NNN`): two numbers, refreshed every 60 seconds.
- Left `NNN` -- aircraft count, zero-padded to 3 digits. `142` = 142 aircraft tracked.
- Right `NNN` -- max detection range in **km**, zero-padded to 3 digits. `287` = 287 km.
- `000 000` -- no ADS-B decoder running, or no data yet.

Both numbers reflect the past 60 minutes by default (configured by `aircraft_field` and `distance_field` in `common/decoders/adsb/*.json`).

---

## Access control

SSH is restricted to the admin SSH account only. The BLE service and bridge each run as dedicated unprivileged system users with no shell and no sudo access beyond the specific commands they need.

---

## Releasing a new version

Go to **GitHub -> Actions -> Release -> Run workflow**, select the version bump type, enter release notes, and click **Run workflow**. GitHub builds the `.deb` and publishes the release automatically.

| Bump | Example |
|---|---|
| `patch` | 1.0.0 -> 1.0.1 -- bug fixes |
| `minor` | 1.0.0 -> 1.1.0 -- new features |
| `major` | 1.0.0 -> 2.0.0 -- breaking changes |
| `none`  | first release -- publishes the current version as-is |

---

## Files and logs

| What | Path |
|---|---|
| Runtime config | `/opt/welkin/runtime/config.json` |
| Common config | `/opt/welkin/common/config.json` |
| Bridge config | `/opt/welkin/bridge/adsb/config.json` |
| Decoder config | `/opt/welkin/common/decoders/config.json` |
| Security log | `/var/log/welkin/runtime-security.log` |
| Crash log | `/var/log/welkin/runtime-crash.log` |
| Account audit log | `/var/log/welkin/setup-audit.log` |

```bash
welkin logs            # security log: auth outcomes, PAN events (follow mode)
welkin logs service    # BLE service journal (follow mode)
welkin logs bridge     # bridge service journal (follow mode)
```
