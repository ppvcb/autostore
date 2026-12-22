# -*- coding: utf-8 -*-
"""
web/auth.py — Session-based login helpers for the Flask web admin.

Besides the browser session there is ONE programmatic doorway: the
personal AI agent ("Novis") holds an agent key and may operate every
/admin/api/* route exactly like a logged-in admin can — that is what
makes the assistant able to approve deposits, manage the users, restock
products, edit settings A-to-Z from a plain chat message.
"""
import hmac
import os
import secrets as _secrets
import sys
from functools import wraps

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from flask import jsonify, redirect, request, session, url_for

# Session key carrying the signed-in role: "super" | "admin".
# `admin_logged_in` stays the bare "is anyone signed in" flag so every
# existing check keeps working while the role is layered on top.
SESSION_ROLE = "admin_role"


def super_admin_token() -> str:
    """The Super Admin bearer secret, or "" when none is configured.

    Looked up in the SAME order as every other secret (config._secret):
    environment → ``data/.secrets`` → panel setting. The panel setting is
    checked last so a key typed into Settings takes effect immediately,
    without restarting either process.
    """
    tok = (config.SUPER_ADMIN_TOKEN or "").strip()
    if tok:
        return tok
    try:
        from storage import db
        db.reload()
        return str(db.data.get("settings", {}).get("super_admin_token") or "").strip()
    except Exception:
        return ""


def check_login(token: str) -> bool:
    """Return True if the provided token matches ADMIN_WEB_TOKEN.

    An EMPTY configured token must never grant access — otherwise anyone
    who submits a blank token walks straight into the admin panel. If no
    token is configured, login is simply closed until one is set.
    """
    expected = (config.ADMIN_WEB_TOKEN or "").strip()
    if not expected:
        return False
    # Constant-time comparison, like the agent key below: the login token
    # is a bearer secret and a plain == leaks its length through timing.
    return bool(token) and hmac.compare_digest(str(token), str(expected))


def login_role(token: str):
    """Resolve a submitted token to a role: "super", "admin" or None.

    Priority order:
    1. If a SEPARATE super_admin_token is configured AND the token matches
       it → role = "super".  The super panel is ONLY reachable with this
       dedicated token; the ordinary admin token never gives super access
       once a super token has been set.
    2. If no super token is configured (fresh install / owner hasn't set
       one yet) AND the ordinary ADMIN_WEB_TOKEN matches → role = "super".
       This keeps a brand-new install fully usable: the owner sets one
       token and gets full access immediately.
    3. If a super token IS set and the ordinary admin token matches →
       role = "admin". Clients who know the shop admin token can use the
       shop panel but can NEVER see the Super Admin panel.
    4. Anything else → None (login refused).
    """
    if not token:
        return None
    token = str(token)
    super_tok = super_admin_token()
    admin_tok = (config.ADMIN_WEB_TOKEN or "").strip()

    # Case 1 & 2: super token check
    if super_tok:
        if hmac.compare_digest(token, super_tok):
            return "super"
        # A super token is configured — the admin token is now "admin" only
        if admin_tok and hmac.compare_digest(token, admin_tok):
            return "admin"
        return None

    # Case 2: no super token set yet — admin token grants super access
    if admin_tok and hmac.compare_digest(token, admin_tok):
        return "super"

    return None


def panel_prefix() -> str:
    """Return active client path prefix ('/t/<tid>', '/c/<code>', '/s/<code>', or '' on custom domain)."""
    try:
        from flask import has_request_context
        if has_request_context():
            pref = request.environ.get("autostore.panel_prefix")
            if pref is not None:
                return str(pref)
    except Exception:
        pass
    tid = config.get_active_tenant_id()
    return f"/t/{tid}" if tid else ""


def is_authenticated() -> bool:
    """True when the caller holds a valid, non-revoked session for the active scope."""
    tid = config.get_active_tenant_id()
    if tid:
        t_auth = session.get("tenant_auth")
        if not (isinstance(t_auth, dict) and bool(t_auth.get(tid))):
            return False
        try:
            from web import security_kit as sk
            epochs = session.get("tenant_epochs")
            ep = epochs.get(tid) if isinstance(epochs, dict) else None
            return sk.is_session_epoch_valid(tid, ep)
        except Exception:
            return True
    if not bool(session.get("admin_logged_in")):
        return False
    try:
        from web import security_kit as sk
        return sk.is_session_epoch_valid(None, session.get("root_epoch"))
    except Exception:
        return True


def verify_tenant_login(tid: str, token: str) -> bool:
    """Verify a client workspace's admin web token in constant time."""
    if not tid or not token:
        return False
    expected = (config.get_active_admin_web_token() or "").strip()
    if not expected:
        try:
            from super_admin import store as sstore
            t = sstore.tenant(tid)
            expected = str((t or {}).get("admin_token") or "").strip()
        except Exception:
            expected = ""
    if not expected:
        return False
    return hmac.compare_digest(str(token), str(expected))


def current_role() -> str:
    """Role of the signed-in session in the current scope: 'super', 'admin' or ''."""
    if config.get_active_tenant_id():
        return "admin" if is_authenticated() else ""
    if not session.get("admin_logged_in"):
        return ""
    role = session.get(SESSION_ROLE)
    return role if role in ("super", "admin") else "admin"


def is_super() -> bool:
    """True when the signed-in session may use Super Admin only pages."""
    if config.get_active_tenant_id():
        return False
    return current_role() == "super"


def agent_key_expected() -> str:
    """The agent key currently in force: env var first, then the panel."""
    env_key = (config.AGENT_API_KEY or "").strip()
    if env_key:
        return env_key
    try:
        from storage import db
        db.reload()
        return str(db.data.get("settings", {}).get("agent_api_key") or "").strip()
    except Exception:
        return ""


def agent_key_ok() -> bool:
    """Return True when the request carries the valid Novis agent key."""
    expected = agent_key_expected()
    if not expected:
        return False
    supplied = (request.headers.get("X-Agent-Key") or "").strip()
    if not supplied:
        auth_header = (request.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            supplied = auth_header[7:].strip()
    if not supplied:
        return False
    return hmac.compare_digest(str(supplied), str(expected))


def login_required(f):
    """Decorator: redirect to login page (or 401 for API calls) when not authenticated."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_authenticated():
            tid = config.get_active_tenant_id()
            if (tid and request.args.get("sso") == "1"
                    and session.get("admin_logged_in")
                    and session.get(SESSION_ROLE) == "super"):
                t_auth = session.get("tenant_auth")
                if not isinstance(t_auth, dict):
                    t_auth = {}
                t_auth[tid] = True
                session["tenant_auth"] = t_auth
                try:
                    from web import security_kit as _sk
                    sid = _secrets.token_hex(16)
                    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "")[:64]
                    ua = request.headers.get("User-Agent", "")[:180]
                    ep = _sk.register_session(tid, sid, "super-preview", ip, ua)
                    t_ep = session.get("tenant_epochs")
                    if not isinstance(t_ep, dict): t_ep = {}
                    t_ep[tid] = ep
                    session["tenant_epochs"] = t_ep
                    t_sid = session.get("tenant_sids")
                    if not isinstance(t_sid, dict): t_sid = {}
                    t_sid[tid] = sid
                    session["tenant_sids"] = t_sid
                except Exception:
                    pass
                if "_csrf_token" not in session:
                    session["_csrf_token"] = _secrets.token_hex(16)
                session.modified = True
                return f(*args, **kwargs)
            if request.path.startswith("/admin/api/"):
                if not tid and agent_key_ok():
                    return f(*args, **kwargs)
                return jsonify({"ok": False, "error": "Unauthorized"}), 401
            return redirect(panel_prefix() + "/admin/login")
        return f(*args, **kwargs)
    return decorated


def superadmin_required(f):
    """Decorator: Super Admin pages/APIs only (blocked on tenant workspaces)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if config.get_active_tenant_id():
            if request.path.startswith("/admin/api/"):
                return jsonify({"ok": False, "error": "Super Admin only"}), 403
            return redirect(panel_prefix() + "/admin/dashboard")
        if not session.get("admin_logged_in"):
            if request.path.startswith("/admin/api/"):
                if agent_key_ok():
                    return f(*args, **kwargs)
                return jsonify({"ok": False, "error": "Unauthorized"}), 401
            return redirect(url_for("login"))
        if current_role() != "super":
            if request.path.startswith("/admin/api/"):
                if agent_key_ok():
                    return f(*args, **kwargs)
                return jsonify({"ok": False, "error": "Super Admin only"}), 403
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)
    return decorated


def clear_session():
    """Remove session keys for the active scope (tenant-only or root)."""
    tid = config.get_active_tenant_id()
    if tid:
        t_auth = session.get("tenant_auth")
        if isinstance(t_auth, dict):
            t_auth.pop(tid, None)
            session["tenant_auth"] = t_auth
            session.modified = True
        return
    session.pop("admin_logged_in", None)
    session.pop(SESSION_ROLE, None)
