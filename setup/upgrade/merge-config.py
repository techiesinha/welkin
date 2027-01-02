#!/usr/bin/env python3
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# merge-config.py — JSON config merge for Welkin upgrades.
#
# Recursively adds keys from <new-defaults> that are absent in <installed-config>.
# Never modifies or removes existing keys — operator-set values are preserved.
# For nested objects, merges recursively so a new sub-key inside an existing
# top-level object is added without disturbing sibling keys the operator set.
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


def _deep_merge(defaults: dict, installed: dict, prefix: str = "") -> tuple[dict, list[str]]:
    """Recursively merge defaults into installed.

    Returns (merged_dict, list_of_added_dot_paths).
    Never overwrites existing values — operator-set values are preserved.
    """
    result = dict(installed)
    added: list[str] = []

    for key, default_val in defaults.items():
        full_key = f"{prefix}{key}" if prefix else key
        if key not in result:
            result[key] = default_val
            added.append(full_key)
        elif isinstance(default_val, dict) and isinstance(result[key], dict):
            result[key], sub_added = _deep_merge(default_val, result[key], prefix=f"{full_key}.")
            added.extend(sub_added)
        # key exists and is not a nested dict — preserve installed value

    return result, added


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

    merged, added = _deep_merge(defaults, installed)
    if not added:
        print(f"merge-config: {installed_path.name} — no new keys, nothing to do")
        return

    try:
        _atomic_write(installed_path, json.dumps(merged, indent=4) + "\n")
    except Exception as exc:
        print(f"merge-config: failed to write {installed_path}: {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"merge-config: {installed_path.name} — added {len(added)} key(s): {', '.join(added)}")


if __name__ == "__main__":
    main()
