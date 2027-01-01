#!/usr/bin/python3
"""
bt_pan.py — classic Bluetooth PAN management entry point (up / down / logout).

Sudoers-restricted entry point that validates arguments, acquires an exclusive
operation lock, and dispatches to the command implementations in
app.os.pan_commands.

Called by:
  up/down  — ble-gatt-service.py (after PAM auth and role check, Rule 7)
  logout   — session-teardown.sh (PAM close), NM dispatcher, BLE disconnect,
             BLE service ExecStartPre

Makes no authentication decision of its own (Rule 2).

Usage (must run as root):
  python3 bt_pan.py up     <phone-bt-address>
  python3 bt_pan.py down   <phone-bt-address>
  python3 bt_pan.py logout
"""

from __future__ import annotations

import errno
import fcntl
import logging
import os
import sys
import time
from pathlib import Path

# Allow `from app.*` and `from common.*` imports when invoked as root via sudo,
# where the calling context may not have runtime/ or /opt/welkin/ in sys.path.
_runtime_root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_runtime_root))
sys.path.insert(0, str(_runtime_root.parent))

from app.readers.config import Config, load as load_config  # noqa: E402
from app.constants import (                                  # noqa: E402
    TEXT_ENCODING, MAC_RE,
    BT_PAN_CMD_UP, BT_PAN_CMD_DOWN, BT_PAN_CMD_LOGOUT,
)
from common.locale.locale_en import (                       # noqa: E402
    BT_PAN_USAGE, BT_PAN_USAGE_UP, BT_PAN_USAGE_DOWN, BT_PAN_USAGE_LOGOUT,
    ERR_ROOT_REQUIRED, ERR_INVALID_ADDRESS,
)
from app.os.pan_commands import (                           # noqa: E402
    cmd_up, cmd_down, cmd_logout, _die, logger,
    LOCK_ACQUIRE_TIMEOUT_S,
)

# ---- operation lock ----
# Acquired at the start of main() before any state-modifying command.
# Serialises concurrent callers (BLE disconnect path, NM dispatcher, PAM
# session-teardown) so they never race on the state file or iptables rules.
_LOCK_FILENAME = "bt_pan.lock"
# How long to poll for the lock before giving up — imported from pan_commands so
# callers that set outer subprocess timeouts use the same value.
_LOCK_POLL_INTERVAL_S    = 0.1   # seconds between flock(LOCK_NB) retry attempts


def _setup_logging(cfg: Config) -> None:
    cfg.security_log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(cfg.security_log, encoding=TEXT_ENCODING)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt=cfg.log_timestamp_fmt,
    )
    fmt.converter = time.gmtime  # type: ignore[assignment]
    handler.setFormatter(fmt)
    logger.addHandler(handler)


def _require_root() -> None:
    if os.getuid() != 0:
        _die(ERR_ROOT_REQUIRED)


def _validate_mac(addr: str) -> None:
    if not MAC_RE.match(addr):
        _die(ERR_INVALID_ADDRESS.format(addr=addr))


def main() -> None:
    _require_root()
    cfg = load_config()
    _setup_logging(cfg)

    args = sys.argv[1:]
    if not args:
        _die(BT_PAN_USAGE)

    cmd = args[0]

    # Acquire an exclusive lock before dispatching any command so that concurrent
    # callers (BLE disconnect, NM dispatcher, PAM session-teardown) serialise on
    # the state file and iptables rules rather than racing.
    # All argument validation also runs inside the lock (after flock returns).
    # lock_fd is intentionally never closed: closing it would release the lock,
    # since the kernel releases flock locks when the last fd referencing the file
    # is closed.  The fd leaks at process exit — that is correct behaviour here,
    # as flock is automatically released when the process terminates.
    lock_path = cfg.run_dir / _LOCK_FILENAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    # Poll for the lock rather than blocking indefinitely: a previous process that
    # died while holding it (e.g. SIGKILL) would never release without LOCK_NB polling.
    _lock_deadline = time.monotonic() + LOCK_ACQUIRE_TIMEOUT_S
    while True:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError as _exc:
            if _exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EINTR):
                os.close(lock_fd)
                raise
            if time.monotonic() >= _lock_deadline:
                os.close(lock_fd)
                _die(f"cannot acquire operation lock within {LOCK_ACQUIRE_TIMEOUT_S}s — a previous bt_pan.py call may be stuck")
            time.sleep(_LOCK_POLL_INTERVAL_S)

    if cmd == BT_PAN_CMD_UP:
        if len(args) != 2:
            _die(BT_PAN_USAGE_UP)
        _validate_mac(args[1])
        try:
            cmd_up(cfg, args[1])
        except Exception as _exc:
            logger.error("up: failed — %s", _exc)
            sys.exit(1)

    elif cmd == BT_PAN_CMD_DOWN:
        if len(args) != 2:
            _die(BT_PAN_USAGE_DOWN)
        _validate_mac(args[1])
        cmd_down(cfg, args[1])

    elif cmd == BT_PAN_CMD_LOGOUT:
        if len(args) != 1:
            _die(BT_PAN_USAGE_LOGOUT)
        cmd_logout(cfg)

    else:
        _die(BT_PAN_USAGE)


if __name__ == "__main__":
    main()
