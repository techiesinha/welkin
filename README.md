# Welkin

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

> **Third-party tools:** Raspberry Pi Imager, nRF Connect, Termius, JuiceSSH,
> and Prompt are independent products not affiliated with or endorsed by this
> project. They are referenced here only because they are widely available and
> convenient for setup and testing. Welkin uses standard protocols — any SD card
> flashing tool, any BLE scanner app that supports GATT characteristic writes,
> and any standard SSH client will work.

### What you need

- Raspberry Pi 3, 4, 5, or Zero 2 W (any model with onboard Bluetooth)
- Micro-SD card (8 GB or larger) and a card reader
- **Raspberry Pi Imager** from `raspberrypi.com/software`
- **nRF Connect** (iOS or Android) to verify BLE before cutting the network
- The Welkin `.deb` from [GitHub Releases](https://github.com/techiesinha/welkin/releases)

---

### Step 1: Flash the SD card

> Official guide: [Raspberry Pi Getting Started](https://www.raspberrypi.com/documentation/computers/getting-started.html#imager-install)

Open Raspberry Pi Imager (v2.x has a sidebar with separate sections):

1. **Choose Device**: select your Pi model
2. **Choose OS**: Raspberry Pi OS (other) > **Raspberry Pi OS Lite (64-bit)**
3. **Choose Storage**: select your SD card (this erases it)
4. Click **Next** > then work through the Customisation sections in the sidebar:
   - **Hostname**: e.g. `welkin`. Write this down — you need it to SSH in.
   - **User**: set a username and password. Write both down. This becomes the SSH admin account.
   - **Wi-Fi**: enter the SSID and password of the WiFi network you want the Pi to join after boot. Some Pi models do not support 5 GHz — check your model's specs and use the 2.4 GHz SSID if in doubt. The password field may show "Saved (hidden)" — do not leave it on a saved value you cannot verify. Type the password explicitly so you know it is correct. If either field is wrong the Pi will not appear on the network and you will need to re-flash to fix it.
   - **Remote access**: enable SSH, password authentication
5. Save, confirm, write, and verify. Insert the SD card and power on the Pi.

---

### Step 2: SSH in

**Username and hostname** come from what you typed in Imager's "Edit Settings" screen:
- **Username**: the username you set (e.g. `pi`)
- **Hostname**: the hostname you set (e.g. `welkin`) — connect as `welkin.local`

The Pi connects to WiFi automatically on first boot using the SSID and password you entered in Imager's "Edit Settings" screen (Step 1). Make sure your laptop is on the same WiFi network.

> **Pi not appearing on the network?** The most likely cause is a typo in the WiFi credentials. Re-flash the SD card in Imager with the correct SSID and password — it takes 2–3 minutes and nothing is lost at this stage.

**SSH from** any terminal on your laptop:
- **Windows**: open PowerShell or Command Prompt (OpenSSH is built into Windows 10/11)
- **Mac / Linux**: open Terminal

After boot (allow 1–2 minutes):

```bash
ssh <username>@<hostname>.local
```

A successful SSH connection is your confirmation that the Pi has joined the network — there is no screen or indicator on a headless Pi. If the connection times out or the host is not found, the WiFi credentials are likely wrong and you need to re-flash.

**If `<hostname>.local` does not resolve** — this is a Windows-only issue; Mac and Linux resolve `.local` reliably. The two common causes:

1. **Security software (Norton, McAfee, Kaspersky, etc.) classifying the network as Restricted or Public.** mDNS is blocked on restricted networks. Fix: open your security software's firewall or network settings and change the trust level for your current WiFi/Ethernet network to **Trusted** or **Private**.

2. **Windows network profile set to Public.** Go to **Settings → Network & Internet → WiFi (or Ethernet) → Properties** and set the network profile to **Private**.

If neither fix works or you want to skip troubleshooting, find the Pi's IP directly:

```powershell
# In PowerShell — run after the Pi has booted
1..254 | ForEach-Object { ping -n 1 -w 200 "192.168.1.$_" | Out-Null }; arp -a
```

Look for the new entry in the `192.168.1.x` range that wasn't there before. Then connect using the IP:

```bash
ssh <username>@<device-ip>
```

The Pi has WiFi at this point. That stays up until `welkin setup` finishes in Step 4.

---

### Step 3: Install Welkin

Download and install in one step directly on the Pi:

```bash
wget https://github.com/techiesinha/welkin/releases/download/v<version>/welkin_<version>_all.deb && sudo apt install -y ./welkin_<version>_all.deb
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
   (e.g. `admin_ble`). Names must start with a lowercase letter, use only `a-z`,
   `0-9`, `_`, `-`, and be at most 32 characters.

The SSH account is auto-detected from the account you used to run `sudo` — no prompt needed.

It then installs packages, configures the system, and prompts you to type and
confirm a password for the BLE account. After that it pauses for BLE verification.

**Do not type `yes` at the BLE verification prompt until you have confirmed BLE
access from your phone (see below). After `yes`, WiFi and Ethernet are permanently
disabled.**

---

### BLE verification (before the final `yes`)

In nRF Connect, each characteristic shows its label when you expand it — look for the
text under **Descriptors** (the 0x2901 User Description). Use these labels to identify
which characteristic is which:

| Label | What to do |
|---|---|
| `Authenticate: write user:pass, read OK/FAIL` | Write credentials, read result |
| `Station Status: read [!]RSG bat cpu uptime aircraft max_km` | Read the 20-byte health packet |
| `Enable SSH: write 'connect' (admin only)` | Write `connect` to open BT PAN |

While `welkin setup` is waiting at the verification prompt:

1. Open **nRF Connect** > Scanner tab > start scanning > look for **WELKIN_XXXXX**
2. Tap **Connect**
3. Expand the custom GATT service > find the characteristic labelled **`Authenticate: write user:pass, read OK/FAIL`**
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

### Account model

Welkin has two roles: **admin** and **viewer**.

**Admin** requires two separate Linux accounts:
- A **BLE account** (`<ble>`) — used only for BLE authentication. No shell, no sudo. You choose the name (e.g. `bleadmin`).
- An **SSH account** — the account you created in Raspberry Pi Imager when flashing the SD card (e.g. `pi` or `abhishek`). This already exists; it is not touched by `add-ble-admin`. Has a shell and sudo.

The two accounts are independent credentials with no technical connection between them. The BLE account authenticates you over Bluetooth; once BT PAN is up you SSH in using the SSH account. A compromised BLE password never grants SSH access, and vice versa.

**Viewer** requires one account — BLE auth only, no SSH counterpart.

There is exactly one admin. Admin accounts cannot be removed or disabled — use `reset-password` to change credentials.

### Commands

```bash
sudo welkin add-ble-admin <ble>            # e.g: sudo welkin add-ble-admin bleadmin
sudo welkin add-viewer <account>           # e.g: sudo welkin add-viewer alice
sudo welkin remove     <account>           # permanent removal (viewers only)
sudo welkin disable    <account>           # temporary lock (viewers only)
sudo welkin enable     <account>           # unlock
sudo welkin reset-password <account>       # reset password (any account)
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

The active bridge is set in `common/decoders/config.json` (`active_decoder_type` key). Each bridge
lives in its own subdirectory under `bridge/` with a `label` in its own `config.json`.
`welkin-bridge list` reads that directory structure directly as the single source of
truth for available bridges. If the bridge is not running, the payload bytes show
`000 000`.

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
| `R` / `r` | **Radio** — SDR USB dongle detected by the OS (`lsusb`). `r` = hardware missing or not recognised. |
| `S` / `s` | **Software** — configured decoder process running AND its stats file written within the last 90 s. `s` = process dead or stats stale (decoder hung). Process name and stats file are set in `runtime/config.json` (`decoder_process`, `decoder_status_file`). |
| `G` / `g` | **GPS** — GPS module has a valid fix. `g` = no fix (just started, obstructed sky, or module fault). |
| Battery | `0`–`9` (% decile), `F` full, `?` no sensor |
| CPU temp | `L` below 0°C / `N` 0–74°C normal / `H` 75–79°C high / `C` ≥80°C critical |
| Uptime | 3 chars: `36h`, `04d`, `02W`, etc. |
| Last 7 bytes | Bridge payload — format depends on the active bridge (see below) |

**ADS-B bridge payload** (`NNN NNN`): two numbers, refreshed every 60 seconds (not a live feed).
- Left `NNN` — aircraft count, zero-padded to 3 digits. `142` = 142 aircraft tracked.
- Right `NNN` — max detection range in **km**, zero-padded to 3 digits. `287` = 287 km.
- `000 000` — no ADS-B decoder running, or no data yet.

The time window these numbers cover (e.g. past hour, running total) depends on which stats fields the active decoder config reads — set by `aircraft_field` and `distance_field` in `common/decoders/adsb/*.json`. The shipped configs use `last1h`, so by default both numbers reflect the past 60 minutes.

---

## How access works

1. Open **nRF Connect** on your phone, connect to **WELKIN_XXXXX**, find the
   characteristic labelled **`Authenticate: write user:pass, read OK/FAIL`**, and
   write `username:password` (UTF-8). PAM authenticates; role (admin or viewer) is
   read from Linux group membership.
2. Admin only: find the characteristic labelled **`Enable SSH: write 'connect' (admin only)`**
   and write `connect` to it. The Pi makes itself discoverable and waits.
3. Close nRF Connect and open your phone's **Settings → Bluetooth**. Find
   **WELKIN_XXXXX** in the available devices list and tap it. It pairs
   automatically — no PIN needed. The Pi then opens an SSH firewall rule on
   the BT interface and stops the BLE service.
4. Before pairing, enable **Bluetooth tethering** on your Android phone
   (Settings → Connections → Mobile Hotspot and Tethering → Bluetooth
   tethering). The Pi connects to your phone's tethering as the network
   link — the phone is the router, the Pi gets a static IP on that network.
   iPhone users: enable Personal Hotspot instead and set `pan_static_ip`
   to `172.20.10.2/28` in `runtime/config.json`.
5. Open your phone's **Settings → Bluetooth**, find **WELKIN_XXXXX**, and
   tap it to pair. The Pi connects to your Bluetooth tethering automatically.
6. SSH into the Pi using any standard SSH client. The Pi's BT PAN IP is
   fixed at `192.168.44.44` (set in `runtime/config.json` as `pan_static_ip`).
   - **Phone**: use any SSH client app (e.g. Termius, JuiceSSH on Android,
     Prompt on iOS). Connect to `192.168.44.44`, port 22.
   - **Laptop / desktop**: connect to your phone's hotspot, then:
     ```bash
     ssh <ssh-username>@192.168.44.44
     ```
5. Session ends on `logout` or BT link drop (phone out of range, BT off, battery
   dead). Both paths run the same teardown: disconnect BT, forget pairing, remove
   firewall rule, restart BLE.

---

## Access control

SSH is restricted to the admin account only. The BLE service and bridge each run
as dedicated unprivileged system users with no shell and no sudo access beyond
the specific commands they need.

---

## Releasing a new version

Go to **GitHub → Actions → Release → Run workflow**, select the version bump type, enter release notes, and click **Run workflow**. GitHub builds the `.deb` and publishes the release automatically.

| Bump | Example |
|---|---|
| `patch` | 1.0.0 → 1.0.1 — bug fixes |
| `minor` | 1.0.0 → 1.1.0 — new features |
| `major` | 1.0.0 → 2.0.0 — breaking changes |
| `none`  | first release — publishes the current version as-is |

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
sudo welkin logs            # security log: auth outcomes, PAN events
sudo welkin logs service    # BLE service journal
sudo welkin logs bridge     # bridge service journal
```
