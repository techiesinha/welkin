#!/usr/bin/env python3
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# merge-config.py — JSON config merge for Welkin upgrades.
#
# Adds keys from <new-defaults> that are absent in <installed-config>.
# Never modifies or removes existing keys — operator-set values are preserved.
# Writes the result back to <installed-config> atomically.
#
# Usage:
#   merge-config.py <new-defaults.json> <installed-config.json>
#
# Exit codes:
#   0 — success (even if nothing was added)
#   1 — error (bad args, unreadable file, invalid JSON, write failure)

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_FD_CLOSED = -1


def _atomic_write(path: Path, content: str) -> None:
    dir_ = path.parent
    fd, tmp = tempfile.mkstemp(dir=dir_, prefix=".merge-config-")
    replaced = False
    try:
        os.write(fd, content.encode("utf-8"))
        os.fdatasync(fd)
        os.close(fd)
        fd = _FD_CLOSED
        os.replace(tmp, path)
        replaced = True
        dir_fd = os.open(str(dir_), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        if not replaced:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise
    finally:
        if fd != _FD_CLOSED:
            try:
                os.close(fd)
            except OSError:
                pass


def main() -> None:
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} <new-defaults.json> <installed-config.json>",
              file=sys.stderr)
        sys.exit(1)

    defaults_path  = Path(sys.argv[1])
    installed_path = Path(sys.argv[2])

    try:
        defaults = json.loads(defaults_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"merge-config: defaults file not found: {defaults_path}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        print(f"merge-config: invalid JSON in {defaults_path}: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        installed = json.loads(installed_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"merge-config: installed config not found: {installed_path}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        print(f"merge-config: invalid JSON in {installed_path}: {exc}", file=sys.stderr)
        sys.exit(1)

    added = [key for key in defaults if key not in installed]
    if not added:
        print(f"merge-config: {installed_path.name} — no new keys, nothing to do")
        return

    for key in added:
        installed[key] = defaults[key]

    try:
        _atomic_write(installed_path, json.dumps(installed, indent=4) + "\n")
    except Exception as exc:
        print(f"merge-config: failed to write {installed_path}: {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"merge-config: {installed_path.name} — added {len(added)} key(s): {', '.join(added)}")


if __name__ == "__main__":
    main()
