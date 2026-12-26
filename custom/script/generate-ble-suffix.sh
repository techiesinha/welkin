#!/usr/bin/env bash
# Copyright (c) 2026 Abhishek Sinha. All rights reserved.
#
# generate-ble-suffix.sh
#
# Derives the 5-character BLE advertisement suffix used in the
# broadcast name WELKIN_<suffix> (see RULES.md Rule 11).
#
# Deterministic and idempotent: always recomputed fresh from the
# Pi's real hardware serial number, never read from a stored or
# editable value, so it cannot be changed without changing the
# underlying hardware. Safe to call on every boot / BLE service
# start — there is no "first run" state to track.
#
# No authentication, no secrets, no privileged action — this script
# does not fall under Rule 2's custom-auth restriction.
#
# Usage:
#   ./generate-ble-suffix.sh
# Output:
#   A single line: the 5-character suffix (e.g. K7QXM)

set -euo pipefail

HASH_ROUNDS=10    # SHA-256 iterations applied to the serial number (Rule 11)
SUFFIX_LENGTH=5   # characters taken from the final base32 digest

SERIAL_FILE="/sys/firmware/devicetree/base/serial-number"

if [[ ! -r "$SERIAL_FILE" ]]; then
    echo "generate-ble-suffix: cannot read $SERIAL_FILE" >&2
    exit 1
fi

# The serial file is null-terminated; strip that before hashing.
serial="$(tr -d '\0' < "$SERIAL_FILE")"

if [[ -z "$serial" ]]; then
    echo "generate-ble-suffix: hardware serial number is empty" >&2
    exit 1
fi

# 10 rounds of SHA-256, each round's output fed back in as the next
# round's input (per Rule 11 — explicit, user-approved iteration
# count; not a brute-force-resistance measure, just redundancy).
digest="$serial"
for _ in $(seq 1 "$HASH_ROUNDS"); do
    digest="$(printf '%s' "$digest" | sha256sum | awk '{print $1}')"
done

# Base32-encode the final digest. Base32's alphabet is A-Z and 2-7
# only — naturally all-uppercase, no symbols like base64's +/ would
# introduce (Rule 11).
#
# Note: `tr -d '=\n'` must strip BOTH the base32 padding (=) and the
# trailing newline base32 emits — if the newline is left in, `tail -c 5`
# counts it as one of the 5 bytes, silently yielding only 4 real
# characters once command substitution trims the trailing newline.
# Using base32 (coreutils 6+) rather than basenc --base32 (coreutils
# 8.31+) for compatibility with Raspberry Pi OS Buster (coreutils 8.30).
suffix="$(printf '%s' "$digest" | base32 | tr -d '=\n' | tail -c "$SUFFIX_LENGTH")"

echo "$suffix"
