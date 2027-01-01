#!/usr/bin/env python3
"""
show_usage.py — formatted usage printer for Welkin CLI commands.

Usage: python3 show_usage.py <commands-json-path>

Reads the commands JSON file and prints a formatted usage block.
Invoked by welkin, welkin-ble, and welkin-bridge for their usage display.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_MIN_COL_WIDTH = 16
_COL_GAP       = 2


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: show_usage.py <commands-json>", file=sys.stderr)
        sys.exit(1)

    path   = Path(sys.argv[1])
    spec   = json.loads(path.read_text(encoding="utf-8"))
    name   = spec.get("name", path.stem)
    groups = spec.get("commands", [])

    all_items = [item for g in groups for item in g.get("items", [])]
    col_w = max(
        _MIN_COL_WIDTH,
        *(len(item.get("name", "")) for item in all_items),
    ) + _COL_GAP

    print(f"Usage: {name} <command> [args]")

    for group in groups:
        title = group.get("group")
        print(f"\n{title}:" if title else "")
        for item in group.get("items", []):
            cmd  = item.get("name", "")
            desc = item.get("description", "")
            print(f"  {cmd:<{col_w}}{desc}")

    print()


if __name__ == "__main__":
    main()
