# Welkin

Welkin is a security-hardened access layer for a Raspberry Pi running an
ADS-B aircraft tracker (RTL-SDR). Once provisioned, the Pi has **no ordinary
WiFi/Ethernet networking** — the only way to reach it at all is:

```
BLE authentication  --->  enable-bt-network  --->  Bluetooth PAN (SSH)
```

Nothing — not a phone, not a laptop, not any device — can reach SSH without
first authenticating over BLE. BLE and classic-Bluetooth-SSH are mutually
exclusive at the systemd service level, not just by convention, so there is
no window where both are simultaneously reachable.

## Why

A portable, battery-operated tracker has no business exposing a normal
network stack. Every design choice here optimizes for two things that are
sometimes in tension: a small, well-defined attack surface, and not
needlessly draining the battery with anything that runs forever.

## Architecture

- **`custom/script/ble-gatt-service.py`** — the BLE GATT service. Handles
  PAM authentication over a `username:password` BLE write, enforces a cap
  of 5 concurrent BLE connections, and hands off to `enable-bt-network.sh`
  once a device authenticates.
- **`custom/script/enable-bt-network.sh`** — brings up (or tears down) the
  classic-Bluetooth PAN connection for one already-authenticated device.
  Enforces a hard cap of **1** concurrent classic-BT connection, opens an
  interface-scoped firewall hole for SSH (nothing else gets one), rejects
  any device that pairs during the pairing window other than the expected
  one, and stops the whole BLE service for the duration (and restarts it
  on teardown) — so BLE and classic-BT access are never both live at once.
- **`custom/script/check-idle-network.sh`** — polls every 60 seconds,
  *only while classic BT is active* (the timer is started/stopped by
  `enable-bt-network.sh`, never left running continuously). Tears down an
  idle classic-BT session after 5 minutes of no network traffic, deferring
  that teardown if `apt`/`dpkg` is actively installing something. A hard
  60-minute session cap (`MAX_SESSION_SECONDS`) overrides even a busy
  install — on battery-operated hardware, "busy" isn't a license to run
  forever.
- **`custom/script/manage-users.sh`** — creates/disables/enables/resets the
  paired `<name>_ble` / `<name>_ssh` admin accounts. Every password is
  typed and confirmed interactively; none are ever generated, logged, or
  stored.
- **`custom/script/generate-ble-suffix.sh`** — derives the device's BLE
  advertising name suffix.
- **`custom/provisioning/site.yml`** — the Ansible playbook that installs
  everything above, plus the supporting OS configuration: a default-deny
  `iptables` baseline (SSH dropped on every interface except loopback,
  with only a narrow per-session hole opened by `enable-bt-network.sh`),
  `pam_faillock` lockout, password complexity/history policy, and a
  NetworkManager dispatcher hook that reacts within ~1 second to the
  classic-BT connection going down for *any* reason (idle teardown or a
  genuine physical disconnect), rather than waiting on the 60-second poll.
- **`custom/provisioning/setup.sh`** — the single entry point for
  first-time provisioning: installs Ansible, runs `site.yml`, and walks
  you through confirming BLE access actually works from a real phone
  *before* the point of no return.
- **`custom/provisioning/disable-temporary-network.sh`** — the deliberate,
  one-way step that disables ordinary WiFi/Ethernet. Run by hand, never as
  part of an unattended playbook, because undoing it needs physical access
  to the Pi.

## Design principles this project holds to

- No task, timer, or process runs continuously unless something is
  actively using it right now.
- BLE and classic-BT-SSH access are exclusive at the service level, not
  just gated by a role check.
- Every irreversible step is a deliberate, manual, confirmed action — never
  folded into an unattended script.
- Magic numbers are named, `readonly` constants, not bare literals.
- Logging is explicit UTF-8, with a fixed locale (`C.UTF-8`) regardless of
  what the invoking context (sudo/systemd/cron) happens to provide.

## First-time setup

On the Pi, over its temporary/Imager-provisioned network:

```bash
sudo ./custom/provisioning/setup.sh <admin-name>
```

This installs Ansible if needed, runs the playbook (which will pause to
ask you to set a password for `<admin-name>_ble`), then stops and asks you
to confirm — from a real phone — that BLE access works before disabling
ordinary networking for good.

## Status

Actively developed; not yet a tagged release. See the script headers for
the specific rules/requirements each file is implementing against.
