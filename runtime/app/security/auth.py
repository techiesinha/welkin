"""
auth.py — authentication and role resolution.

Single responsibility: verify credentials via PAM, resolve the authenticated
username to a role via Linux group membership.  Makes no auth decision of its
own — PAM decides yes/no, group membership decides role (Rules 2 and 7).

Nothing BLE-specific lives here.  Callers supply the PAM service name so this
module stays decoupled from config loading.
"""

from __future__ import annotations

import grp     # type: ignore[import]  # Unix-only stdlib
import logging
import sys
from typing import Optional

try:
    import pam  # type: ignore[import]  # python-pam: installed on-device via Ansible
except ImportError:
    logging.getLogger(__name__).critical(
        "python-pam not installed — install it via Ansible (provision.yml) before running"
    )
    sys.exit(1)

from app.constants import GROUP_ADMIN, GROUP_VIEWER, TEXT_ENCODING  # noqa: E402

logger = logging.getLogger(__name__)


def check_role_groups_exist() -> None:
    """Verify both role groups exist in /etc/group. Call at service startup.

    sys.exit(1) if either group is absent — the entire auth model depends on
    group membership, so starting without the groups produces a service that
    advertises over BLE but silently rejects every login attempt.
    """
    missing: list[str] = []
    for group_name in (GROUP_ADMIN, GROUP_VIEWER):
        try:
            grp.getgrnam(group_name)
        except KeyError:
            missing.append(group_name)
        except (PermissionError, OSError, UnicodeDecodeError) as exc:
            logger.critical(
                "check_role_groups_exist: cannot query group '%s': %s — "
                "run provision.yml before starting this service",
                group_name, exc,
            )
            sys.exit(1)
    if missing:
        logger.critical(
            "required role groups not found: %s — "
            "run provision.yml before starting this service",
            ", ".join(repr(g) for g in missing),
        )
        sys.exit(1)

_CREDENTIAL_MAX_BYTES = 256  # hard cap before passing to PAM to prevent DoS via huge input


def authenticate(username: str, password: str, pam_service: str) -> bool:
    """Delegate credential verification entirely to PAM (Rule 2).

    Returns True only if PAM accepts the username/password on the given
    service.  Any PAM exception is caught and treated as a failure — a
    C-level exception from libpam must never be misread as a grant.
    """
    if "\x00" in username or "\x00" in password:
        logger.warning("authenticate(): null byte in credentials for user='%s' — rejecting", username)
        return False
    try:
        username_bytes = username.encode(TEXT_ENCODING, errors="strict")
    except UnicodeEncodeError:
        logger.warning("authenticate(): username contains unencodable characters — rejecting")
        return False
    if len(username_bytes) > _CREDENTIAL_MAX_BYTES:
        logger.warning(
            "authenticate(): username='%s' exceeds %d bytes — rejecting",
            username, _CREDENTIAL_MAX_BYTES,
        )
        return False
    try:
        password_bytes = password.encode(TEXT_ENCODING, errors="strict")
    except UnicodeEncodeError:
        logger.warning(
            "authenticate(): password for user='%s' contains unencodable characters — rejecting",
            username,
        )
        return False
    if len(password_bytes) > _CREDENTIAL_MAX_BYTES:
        logger.warning(
            "authenticate(): password exceeds %d bytes for user='%s' — rejecting",
            _CREDENTIAL_MAX_BYTES, username,
        )
        return False
    try:
        return bool(pam.pam().authenticate(username, password, service=pam_service))
    except Exception:
        logger.warning(
            "authenticate(): PAM raised for user='%s' — treating as auth failure",
            username,
            exc_info=True,
        )
        return False


def get_role(username: str) -> Optional[str]:
    """Return the user's role from Linux group membership only (Rule 7).

    Returns GROUP_ADMIN, GROUP_VIEWER, or None if the user belongs to
    neither group.  Group existence errors are treated as empty membership
    rather than a crash — a missing group is a misconfiguration, not a
    reason to grant access.
    """
    # gr_mem only contains supplementary-group members. manage-users.sh uses
    # useradd -G (supplementary), so this is correct. Do not use useradd -g
    # (primary group) for admin/viewer accounts — primary group never appears here.
    try:
        admin_members: list[str] = grp.getgrnam(GROUP_ADMIN).gr_mem
    except (KeyError, PermissionError, OSError, UnicodeDecodeError):
        admin_members = []
    try:
        viewer_members: list[str] = grp.getgrnam(GROUP_VIEWER).gr_mem
    except (KeyError, PermissionError, OSError, UnicodeDecodeError):
        viewer_members = []

    if username in admin_members:
        if username in viewer_members:
            # Misconfiguration: account in both groups. Admin takes precedence
            # (escalation over silent downgrade). This should never happen via
            # manage-users.sh — log it so the operator can correct it.
            logger.warning(
                "get_role: user='%s' is in both %s and %s groups — granting %s",
                username, GROUP_ADMIN, GROUP_VIEWER, GROUP_ADMIN,
            )
        return GROUP_ADMIN
    if username in viewer_members:
        return GROUP_VIEWER
    return None
