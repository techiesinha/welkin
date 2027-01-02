# Welkin

Welkin is a **BLE-switched access layer** for a headless Raspberry Pi.

Once provisioned, the device has no WiFi client or Ethernet. The only way to reach it is:

```
BLE write "connect"  ->  WiFi AP  ->  http://welkin.local  (portal)
                                   ->  ssh user@welkin.local  (admin/viewer)
```

Nothing reaches the network without first triggering the WiFi AP. If the AP is already up, additional users connect to WiFi directly — no BLE step needed.

---

## What Welkin does

- Cuts WiFi client and Ethernet permanently at provisioning time (WiFi radio stays on for the AP)
- Runs a BLE GATT server that acts as a simple switch
- Writing `connect` to the WiFi characteristic brings up a WPA2 WiFi access point
- Serves a web portal at `http://welkin.local` — login with your Linux account, then click through to the active decoder's web interface
- Tears down the WiFi AP on SSH logout (BLE disconnect does **not** tear it down — walk away and keep your session)
- Auto-tears down the WiFi AP after a configurable idle period (default 24 hours, counted from first DHCP lease)
- Returns a 20-byte health status string over BLE on demand (`data-pull`)
- Manages accounts via `welkin <command>` — one super admin, any number of read-only viewer accounts

## What Welkin does not do

Welkin has no knowledge of the application hardware running alongside it. It checks peripheral health for the status packet but does not control or configure any of it.

The 20-byte `data-pull` characteristic is a health snapshot only. Full data access happens over SSH once the WiFi AP is up. nRF Connect is the reference BLE client. No custom app.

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

The SSH account is auto-detected from the account you used to run `sudo` -- no prompt needed.

It configures the system and pauses for BLE and WiFi AP verification.

**Do not type `yes` at the verification prompt until you have confirmed BLE and WiFi AP access from your phone (see below). After `yes`, WiFi client and Ethernet are permanently disabled.**

---

### BLE and WiFi AP verification (before the final `yes`)

In nRF Connect, each characteristic shows its label when you expand it -- look for the text under **Descriptors** (the 0x2901 User Description). Use these labels to identify which characteristic is which:

| Label | What to do |
|---|---|
| `Station Status: read [!]RSG bat cpu uptime aircraft max_km` | Tap Read -- you should see a 20-character health string |
| `WiFi AP: write connect to enable` | Write `connect` to bring up the WiFi AP |

While `welkin setup` is waiting at the verification prompt:

1. Open **nRF Connect** > Scanner tab > start scanning > look for **WELKIN_XXXXX**
2. Tap **Connect**
3. Expand the custom GATT service > find the characteristic labelled **`Station Status: read [!]RSG bat cpu uptime aircraft max_km`**
4. Tap Read (down arrow) -- you should see a 20-character string, e.g. `!RSg F N 03s 000 000`
5. Find the characteristic labelled **`WiFi AP: write connect to enable`**
6. Tap Write (up arrow) > set the value type to **UTF-8** > enter `connect` > send
7. Open phone Settings > WiFi > join **WELKIN_XXXXX** using the initial password `12345678`
8. Browser: `http://welkin.local` — log in with your Linux account
9. Or SSH: `ssh <your-username>@welkin.local`

Once confirmed, return to the SSH session and type `yes`.

---

### Recovery

There is no software recovery path after the network cutover. To restore ordinary networking, mount the SD card on a laptop and restore NetworkManager state under `/var/lib/NetworkManager/`, or re-flash the SD card entirely.

---

## Upgrading

Upgrades download a release from GitHub. The Pi must have internet access -- connect over BLE, trigger the WiFi AP, join the AP on your phone, enable phone hotspot/tethering so the Pi gets internet, then SSH in.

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

After a clean install, check your runtime configuration (`/opt/welkin/runtime/runtime-config.json`) -- values like `hardware.sdr_usb_id`, `hardware.gps_device`, and `wifi.access_point.psk` are reset to defaults and may need to be updated for your hardware.

---

## Uninstalling

Use this to completely remove Welkin and every system change provisioning made -- PAM policy, SSH config, systemd units, sudoers rules, auditd rules, log files, and the service user.

> **This is destructive and irreversible.** WiFi client profiles deleted at provisioning time cannot be restored. After uninstalling, the only way to reach the Pi is via a physical keyboard/monitor or by mounting the SD card on another machine -- plan accordingly before running this.

```bash
sudo welkin uninstall
```

The command requires you to type `CONFIRM UNINSTALL` at the prompt and counts down 5 seconds before proceeding. At the end it offers to optionally reset iptables policies back to ACCEPT and re-manage Ethernet interfaces via NetworkManager, which is useful if you want to re-provision from scratch over a wired connection.

What is **not** removed: the admin SSH account, any viewer accounts, `/etc/shadow` entries, and `getty` masking. Re-flash the SD card if you want a completely clean slate.

---

## Health and diagnostics

### Full health report

```bash
welkin health
```

Shows a human-readable snapshot of every monitored system component: alert status, radio, software decoder (with actual process name), GPS fix and satellite count, battery, CPU temperature band, CPU frequency, load average, under-voltage flags, RAM, storage, connected BLE devices, WiFi AP state, IP addresses, mDNS name, service restart counts, and uptime.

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

### Bringing up the WiFi AP (first user only)

If the AP is already up, skip straight to step 2.

1. Open **nRF Connect** on your phone, connect to **WELKIN_XXXXX**, find the characteristic labelled **`WiFi AP: write connect to enable`**, and write `connect` (UTF-8). The Pi brings up its WiFi access point.

### Connecting to the AP

2. Open phone **Settings → WiFi** and join **WELKIN_XXXXX**. The default password is `12345678` (change it after first login with `sudo welkin-wifi change password`).

### Decoder portal (all users)

3. Open a browser and go to **`http://welkin.local`**. Log in with your Linux username and password (not the WiFi password). You will see the active decoder — click it to open its web interface. Log out via the **Logout** button when done.

> The portal is **view-only**. No commands can be issued from it. Commands require SSH.

### SSH access (admin and viewers)

4. From any SSH client:
   ```bash
   ssh <your-username>@welkin.local
   ```
   - **Admin** (`sudo` group): full shell and system commands.
   - **Viewers** (`welkin-ssh` group, no `sudo`): shell access for reading logs, running status commands. No system changes.

5. Session ends when you type `logout`. The WiFi AP is torn down automatically after the last SSH session closes. BLE disconnect does **not** tear it down — you can walk away from BLE range and keep your session open.

> **Auto-timeout**: the WiFi AP also comes down automatically after `wifi.access_point.auto_down_sec` seconds (default 86400 = 24 h), counted from the moment the first device receives a DHCP lease. The timer resets if that device disconnects and reconnects.

---

## Managing WiFi AP

```bash
sudo welkin-wifi change password   # change the WiFi AP password (WPA2 PSK, min 8 chars)
sudo welkin-wifi change ssid <name> # change the WiFi AP SSID (max 32 bytes)
sudo welkin-wifi up                 # bring up the WiFi AP manually
sudo welkin-wifi down               # tear down the WiFi AP manually
     welkin-wifi status             # show current state and IP
```

Password and SSID changes take effect on the next `welkin-wifi up` or immediately if the AP is already active (the AP restarts automatically).

---

## Managing accounts

### Account model

There is exactly **one super admin** -- the account you created in Raspberry Pi Imager when flashing the SD card. Only the super admin has `sudo` and can make system changes. There is no mechanism to create a second super admin.

**Viewer accounts** can SSH in and read decoder data (the web interface on port 8080 and the `data-pull` BLE characteristic) but have no `sudo` and cannot install packages, modify config, or manage users. Any number of viewer accounts can exist.

Both account types can access the decoder portal at `http://welkin.local` and SSH in. Viewers land in a normal shell but have no `sudo` and cannot escalate. **No commands can be issued from the web portal — that path is SSH only.**

### Commands

```bash
sudo welkin add-viewer     <account>   # add a viewer (SSH, read-only — no system changes)
sudo welkin remove         <account>   # permanent removal
sudo welkin disable        <account>   # temporary lock (account kept, password locked)
sudo welkin enable         <account>   # unlock a disabled account
sudo welkin reset-password <account>   # reset password interactively
```

Account names: lowercase letters, digits, `_` or `-`, start with a letter, up to 32 characters.

The super admin account cannot be removed or disabled via `welkin` — it was created outside this script and is protected by sudo group membership. To permanently remove it you must re-flash the SD card.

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

## Welkin portal

`http://welkin.local` — login-gated decoder portal, accessible to all accounts on the WiFi AP.

### What it shows

After login, you see the active decoder. If it is running, clicking it opens its web interface. If it is not running, it appears as a greyed label. What you can see is controlled by your account's role — the super admin configures access via SSH.

### Authentication

Login with your **Linux username and password** (same credentials as SSH — not the WiFi password). Authentication is handled by PAM via the same mechanism as SSH. After 3 failed login attempts, the account is locked for 30 seconds (`pam_faillock`). Brute-force attempts are also rate-limited at the network layer before they reach PAM.

### Sessions

Sessions are stored in server memory only. Consequences:
- **Logout button**: clears your session.
- **Inactivity timeout**: sessions expire automatically after a configurable idle period.
- **Force-logout everyone**: `sudo systemctl restart welkin-portal` — wipes all sessions instantly. WiFi AP is unaffected; users must log in again.
- **Device reboot / power loss**: all sessions are lost.

### Security

The portal is **view-only by design** — there are no input fields, no command endpoints, and no file-serving from disk. It enforces OWASP Top 10 protections: output escaping (XSS), CSRF token on the login form, `X-Frame-Options: DENY` (clickjacking), `Content-Security-Policy: default-src 'self'`, generic error messages (no credential leak), same-origin CORS policy, and session fixation prevention.

Traffic is plain HTTP. The WiFi AP uses WPA2, which encrypts all wireless traffic — outside the network, the session is not visible. Within the AP, other connected clients could theoretically sniff unencrypted traffic; for a private AP with a known PSK and limited users, this is an accepted trade-off. Add HTTPS with a self-signed cert if your deployment requires stronger in-transit protection.

### Configuring decoder access

The super admin edits `/opt/welkin/common/portal/access.json` over SSH to control who can see what. The portal reloads this file on every request — no restart needed.

```json
{
  "roles": {
    "admin":  ["adsb"],
    "viewer": ["adsb"]
  },
  "users": {
    "john": ["adsb"]
  }
}
```

Per-user entries override the role default for that user.

---

## Access control

- **WiFi AP**: WPA2 PSK — who gets on the network.
- **Portal** (`http://welkin.local`): Linux account login via PAM — who can see decoder data in the browser.
- **SSH** (`welkin.local` port 22): `welkin-ssh` group controls who can log in. Only the super admin (`sudo` group) can make system changes.
- **No commands from the portal**: the portal is structurally read-only. System changes require SSH.
- **Service accounts**: the BLE service and bridge run as dedicated unprivileged system users with no shell and no sudo access beyond the specific commands they need.

---

## Developer setup

Run these once after cloning, before making any commits.

### Secret scanning hook

A `pre-push` git hook blocks any push that contains passwords, private keys, API keys, or other credentials. It uses [gitleaks](https://github.com/gitleaks/gitleaks).

**1. Install gitleaks** on your development machine:

```bash
# macOS / Linux
brew install gitleaks

# Windows (pick one)
winget install gitleaks
choco install gitleaks

# Manual — download the binary for your platform:
# https://github.com/gitleaks/gitleaks/releases
```

**2. Activate the hook** (one command, once per clone):

```bash
git config core.hooksPath hooks
```

That's it. Every subsequent `git push` automatically scans the commits being pushed. If a secret is found, the push is blocked with a clear message. Secrets are **redacted** in the output so they are not echoed to the terminal.

**If a detection is a false positive** — verify it is not a real secret, then add an allowlist entry to `.gitleaks.toml` with a comment explaining why, and commit that change first.

**If gitleaks is not installed**, the push is also blocked — the hook cannot confirm the commits are clean without the scanner.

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
| Runtime config | `/opt/welkin/runtime/runtime-config.json` |
| Common config | `/opt/welkin/common/common-config.json` |
| ADS-B bridge config | `/opt/welkin/bridge/adsb/adsb-config.json` |
| Active decoder config | `/opt/welkin/common/decoders/decoder-config.json` |
| Security log | `/var/log/welkin/runtime-security.log` |
| Crash log | `/var/log/welkin/runtime-crash.log` |
| Account audit log | `/var/log/welkin/setup-audit.log` |

```bash
welkin logs            # security log: auth outcomes, PAN events (follow mode)
welkin logs service    # BLE service journal (follow mode)
welkin logs bridge     # bridge service journal (follow mode)
```
