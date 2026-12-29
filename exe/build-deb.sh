#!/usr/bin/env bash
# Builds welkin_<version>_all.deb and places it in exe/.
# Requires: dpkg-deb, fakeroot
# Run from anywhere — paths are resolved relative to this script.
#
# Usage:
#   exe/build-deb.sh

set -euo pipefail
export LC_ALL=C.UTF-8

_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_REPO_ROOT="${_SCRIPT_DIR}/.."
_VERSION="$(grep '^Version:' "${_SCRIPT_DIR}/debian/control" | awk '{print $2}')"
_OUTPUT="${_SCRIPT_DIR}/welkin_${_VERSION}_all.deb"
_BUILD_DIR="$(mktemp -d)"

cleanup() { rm -rf "${_BUILD_DIR}"; }
trap cleanup EXIT

echo "Building welkin_${_VERSION}_all.deb ..."

# ----- directory structure -----
mkdir -p "${_BUILD_DIR}/DEBIAN"
mkdir -p "${_BUILD_DIR}/usr/bin"
mkdir -p "${_BUILD_DIR}/opt/welkin"

# ----- entry point -----
cp "${_SCRIPT_DIR}/welkin"              "${_BUILD_DIR}/usr/bin/welkin"

# ----- application trees -----
cp -r "${_REPO_ROOT}/runtime"           "${_BUILD_DIR}/opt/welkin/runtime"
cp -r "${_REPO_ROOT}/setup"             "${_BUILD_DIR}/opt/welkin/setup"

# ----- DEBIAN control files -----
cp "${_SCRIPT_DIR}/debian/control"      "${_BUILD_DIR}/DEBIAN/control"
cp "${_SCRIPT_DIR}/debian/postinst"     "${_BUILD_DIR}/DEBIAN/postinst"
cp "${_SCRIPT_DIR}/debian/prerm"        "${_BUILD_DIR}/DEBIAN/prerm"
cp "${_SCRIPT_DIR}/debian/conffiles"    "${_BUILD_DIR}/DEBIAN/conffiles"

# ----- build -----
# fakeroot: records root ownership in the archive without requiring root on
# the build machine. Files are presented to dpkg-deb as if owned by root.
fakeroot bash -c "
    chown -R root:root '${_BUILD_DIR}'
    chmod 755 '${_BUILD_DIR}/usr/bin/welkin'
    chmod 755 '${_BUILD_DIR}/DEBIAN/postinst'
    chmod 755 '${_BUILD_DIR}/DEBIAN/prerm'
    dpkg-deb --build '${_BUILD_DIR}' '${_OUTPUT}'
"

echo "Done: ${_OUTPUT}"
