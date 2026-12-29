#!/usr/bin/env bash
# Builds welkin_<version>_all.deb and places it in build-deb-package/.
# Requires: dpkg-deb, fakeroot
# Run from anywhere — paths are resolved relative to this script.
#
# Usage:
#   build-deb-package/build-deb.sh

set -euo pipefail
export LC_ALL=C.UTF-8

_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_REPO_ROOT="${_SCRIPT_DIR}/.."
_VERSION="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['app_version'])" "${_REPO_ROOT}/common/config.json")"
_CTRL_VERSION="$(grep '^Version:' "${_SCRIPT_DIR}/debian/control" | awk '{print $2}')"
if [[ "${_VERSION}" != "${_CTRL_VERSION}" ]]; then
    echo "build-deb.sh: version mismatch — common/config.json says ${_VERSION} but build-deb-package/debian/control says ${_CTRL_VERSION}" >&2
    echo "Update build-deb-package/debian/control to match common/config.json before building." >&2
    exit 1
fi
_OUTPUT="${_SCRIPT_DIR}/welkin_${_VERSION}_all.deb"
_BUILD_DIR="$(mktemp -d)"

cleanup() { rm -rf "${_BUILD_DIR}"; }
trap cleanup EXIT

echo "Building welkin_${_VERSION}_all.deb ..."

# ----- directory structure -----
mkdir -p "${_BUILD_DIR}/DEBIAN"
mkdir -p "${_BUILD_DIR}/usr/bin"
mkdir -p "${_BUILD_DIR}/opt/welkin"
mkdir -p "${_BUILD_DIR}/lib/systemd/system"

# ----- entry points -----
cp "${_REPO_ROOT}/welkin"               "${_BUILD_DIR}/usr/bin/welkin"
cp "${_REPO_ROOT}/welkin-bridge"        "${_BUILD_DIR}/usr/bin/welkin-bridge"

# ----- application trees -----
cp -r "${_REPO_ROOT}/runtime"           "${_BUILD_DIR}/opt/welkin/runtime"
cp -r "${_REPO_ROOT}/setup"             "${_BUILD_DIR}/opt/welkin/setup"
cp -r "${_REPO_ROOT}/common"            "${_BUILD_DIR}/opt/welkin/common"
cp -r "${_REPO_ROOT}/bridge"            "${_BUILD_DIR}/opt/welkin/bridge"

# ----- bridge systemd service -----
cp "${_REPO_ROOT}/bridge/adsb/service/welkin-bridge.service" \
   "${_BUILD_DIR}/lib/systemd/system/welkin-bridge.service"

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
    chmod 755 '${_BUILD_DIR}/usr/bin/welkin-bridge'
    chmod 755 '${_BUILD_DIR}/DEBIAN/postinst'
    chmod 755 '${_BUILD_DIR}/DEBIAN/prerm'
    dpkg-deb --build '${_BUILD_DIR}' '${_OUTPUT}'
"

echo "Done: ${_OUTPUT}"
