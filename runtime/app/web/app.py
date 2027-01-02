"""
app.py — Welkin web portal.

View-only web interface for the active decoder. Authenticated via PAM
(Linux accounts). Sessions stored in signed cookies; cleared on service
restart. No commands can be issued from this interface — that requires SSH.

Entry point for gunicorn:
    gunicorn --bind 127.0.0.1:5000 --workers 1 --threads 4 app.web.app:app

Must run as welkin-websvc (shadow group member for PAM unix_chkpwd access).
"""

from __future__ import annotations

import grp
import hashlib
import json
import logging
import os
import pwd
import secrets
import subprocess
import time
from pathlib import Path
from typing import NamedTuple

# Allow `from app.*` and `from common.*` when invoked by gunicorn.
import sys as _sys
_runtime_root = Path(__file__).resolve().parent.parent.parent
_sys.path.insert(0, str(_runtime_root))
_sys.path.insert(0, str(_runtime_root.parent))

import pam                                              # noqa: E402
from flask import (Flask, redirect, render_template,    # noqa: E402
                   request, session, url_for)
from flask_login import (LoginManager, UserMixin,       # noqa: E402
                         current_user, login_required,
                         login_user, logout_user)
from flask_wtf.csrf import CSRFProtect                  # noqa: E402

from app.readers.config import load as _load_config     # noqa: E402
from app.constants import (                             # noqa: E402
    TEXT_ENCODING,
    WEB_PAM_SERVICE,
    WEB_SESSION_KEY_TAG, WEB_SESSION_KEY_ROLE, WEB_SESSION_KEY_LAST_ACTIVE,
    WEB_AUTH_SUCCESS, WEB_AUTH_FAILURE, WEB_AUTH_LOGOUT, WEB_AUTH_DENIED,
    _SECONDS_PER_MINUTE,
)
from common.constants import (                          # noqa: E402
    AUTH_MODE_WEB,
    GROUP_SUDO, GROUP_WELKIN_SSH,
    LOG_TIMESTAMP_FMT,
)

# ---------------------------------------------------------------------------
# Config and paths
# ---------------------------------------------------------------------------

_cfg = _load_config()

_ACCESS_CFG_PATH = Path(_runtime_root.parent / "common" / "web" / "access.json")

_DECODER_CFG_PATH = Path(_runtime_root.parent / "common" / "decoders" / "decoder-config.json")

# ---------------------------------------------------------------------------
# Security logging — writes to runtime-security.log alongside BLE events.
# ---------------------------------------------------------------------------

_security_log = logging.getLogger("welkin.web.security")


def _setup_security_log() -> None:
    _cfg.security_log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(_cfg.security_log, encoding=TEXT_ENCODING)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt=_cfg.log_timestamp_fmt,
    )
    fmt.converter = time.gmtime  # type: ignore[assignment]
    handler.setFormatter(fmt)
    _security_log.addHandler(handler)
    _security_log.setLevel(logging.DEBUG)
    _security_log.propagate = False


_setup_security_log()

# ---------------------------------------------------------------------------
# Flask application
# ---------------------------------------------------------------------------

app = Flask(__name__)

# Secret key regenerated at every startup: existing session cookies become
# invalid on restart, which is the intended force-logout-everyone behaviour.
app.secret_key = os.urandom(32)

app.config.update(
    SESSION_COOKIE_HTTPONLY  = True,
    SESSION_COOKIE_SAMESITE  = "Strict",
    SESSION_COOKIE_SECURE    = False,  # HTTP only (WPA2 encrypts the WiFi layer)
    WTF_CSRF_TIME_LIMIT      = None,   # CSRF token valid for the session lifetime
)

csrf = CSRFProtect(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# User model
# ---------------------------------------------------------------------------

class WebUser(UserMixin):
    def __init__(self, username: str, role: str) -> None:
        self.id   = username
        self.role = role


@login_manager.user_loader
def _load_user(username: str) -> WebUser | None:
    last_active = session.get(WEB_SESSION_KEY_LAST_ACTIVE)
    if last_active is None:
        return None
    elapsed = time.time() - float(last_active)
    if elapsed > (_cfg.web_inactivity_timeout_min * _SECONDS_PER_MINUTE):
        session.clear()
        return None
    session[WEB_SESSION_KEY_LAST_ACTIVE] = time.time()
    role = session.get(WEB_SESSION_KEY_ROLE, "viewer")
    return WebUser(username, role)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _client_ip() -> str:
    return request.headers.get("X-Real-IP", request.remote_addr or "—")


def _session_tag() -> str:
    return session.get(WEB_SESSION_KEY_TAG, "—")


def _user_groups(username: str) -> set[str]:
    try:
        gid     = pwd.getpwnam(username).pw_gid
        primary = grp.getgrgid(gid).gr_name
        supp    = {g.gr_name for g in grp.getgrall() if username in g.gr_mem}
        return supp | {primary}
    except KeyError:
        return set()


def _user_role(username: str) -> str | None:
    """Return "admin" or "viewer" for welkin-ssh members; None if not authorised."""
    groups = _user_groups(username)
    if GROUP_WELKIN_SSH not in groups:
        return None
    return "admin" if GROUP_SUDO in groups else "viewer"


def _load_access_cfg() -> dict:
    try:
        return json.loads(_ACCESS_CFG_PATH.read_text(encoding=TEXT_ENCODING))
    except (OSError, json.JSONDecodeError):
        return {"roles": {}, "users": {}}


def _allowed_decoders(username: str, role: str) -> set[str]:
    cfg = _load_access_cfg()
    user_override = cfg.get("users", {}).get(username)
    if user_override is not None:
        return set(user_override)
    return set(cfg.get("roles", {}).get(role, []))


class _DecoderInfo(NamedTuple):
    name:    str
    running: bool
    url:     str


def _active_decoder() -> str | None:
    try:
        data = json.loads(_DECODER_CFG_PATH.read_text(encoding=TEXT_ENCODING))
        return data.get("active_decoder_type")
    except (OSError, json.JSONDecodeError):
        return None


def _decoder_running(decoder_type: str) -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-f", decoder_type],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except Exception:
        return False


def _decoder_url() -> str:
    return f"http://welkin.local:{_cfg.decoder_web_port}"


def _get_decoder_for_user(username: str, role: str) -> _DecoderInfo | None:
    active = _active_decoder()
    if active is None:
        return None
    allowed = _allowed_decoders(username, role)
    if active not in allowed:
        return None
    return _DecoderInfo(
        name    = active,
        running = _decoder_running(active),
        url     = _decoder_url(),
    )


def _is_safe_redirect(url: str) -> bool:
    """Accept only same-origin relative redirects (no scheme, no netloc)."""
    from urllib.parse import urlparse
    parsed = urlparse(url)
    return not parsed.scheme and not parsed.netloc and url.startswith("/")

# ---------------------------------------------------------------------------
# Security headers — applied to every response.
# ---------------------------------------------------------------------------

@app.after_request
def _add_security_headers(response):
    response.headers["X-Frame-Options"]           = "DENY"
    response.headers["X-Content-Type-Options"]    = "nosniff"
    response.headers["Content-Security-Policy"]   = "default-src 'self'"
    response.headers["Referrer-Policy"]           = "no-referrer"
    response.headers["Cache-Control"]             = "no-store"
    response.headers["Server"]                    = ""
    return response

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/", methods=["GET"])
@login_required
def index():
    decoder = _get_decoder_for_user(current_user.id, current_user.role)
    return render_template(
        "index.html",
        username = current_user.id,
        role     = current_user.role,
        decoder  = decoder,
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        ip       = _client_ip()

        if not username or not password:
            return render_template("login.html", error="Username and password are required.")

        p  = pam.pam()
        ok = p.authenticate(username, password, service=WEB_PAM_SERVICE)

        if not ok:
            _security_log.warning(
                "auth: user=%s mode=%s result=%s ip=%s",
                username, AUTH_MODE_WEB, WEB_AUTH_FAILURE, ip,
            )
            return render_template("login.html", error="Invalid credentials.")

        role = _user_role(username)
        if role is None:
            _security_log.warning(
                "auth: user=%s mode=%s result=%s ip=%s reason=not-in-%s",
                username, AUTH_MODE_WEB, WEB_AUTH_DENIED, ip, GROUP_WELKIN_SSH,
            )
            return render_template("login.html", error="Invalid credentials.")

        tag = secrets.token_hex(4)
        session[WEB_SESSION_KEY_TAG]         = tag
        session[WEB_SESSION_KEY_ROLE]        = role
        session[WEB_SESSION_KEY_LAST_ACTIVE] = time.time()

        login_user(WebUser(username, role))

        _security_log.info(
            "auth: user=%s mode=%s result=%s ip=%s role=%s session=%s",
            username, AUTH_MODE_WEB, WEB_AUTH_SUCCESS, ip, role, tag,
        )

        next_url = request.args.get("next", "")
        if next_url and _is_safe_redirect(next_url):
            return redirect(next_url)
        return redirect(url_for("index"))

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    username = current_user.id
    ip       = _client_ip()
    tag      = _session_tag()
    logout_user()
    session.clear()
    _security_log.info(
        "auth: user=%s mode=%s result=%s ip=%s session=%s",
        username, AUTH_MODE_WEB, WEB_AUTH_LOGOUT, ip, tag,
    )
    return redirect(url_for("login"))


@app.route("/decoder/<decoder_name>", methods=["GET"])
@login_required
def decoder_redirect(decoder_name: str):
    allowed = _allowed_decoders(current_user.id, current_user.role)
    active  = _active_decoder()
    if decoder_name not in allowed or decoder_name != active:
        _security_log.warning(
            "web: user=%s attempted unauthorised decoder access decoder=%s ip=%s",
            current_user.id, decoder_name, _client_ip(),
        )
        return render_template("index.html",
                               username=current_user.id,
                               role=current_user.role,
                               decoder=_get_decoder_for_user(current_user.id, current_user.role),
                               error="Access denied."), 403
    if not _decoder_running(decoder_name):
        return redirect(url_for("index"))
    return redirect(_decoder_url())
