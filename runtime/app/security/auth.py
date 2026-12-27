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

from app.constants import GROUP_ADMIN, GROUP_VIEWER  # noqa: E402  # re-exported for callers

logger = logging.getLogger(__name__)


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
    except KeyError:
        admin_members = []
    try:
        viewer_members: list[str] = grp.getgrnam(GROUP_VIEWER).gr_mem
    except KeyError:
        viewer_members = []

    if username in admin_members:
        return GROUP_ADMIN
    if username in viewer_members:
        return GROUP_VIEWER
    return None
