# -*- coding: utf-8 -*-
"""
web/installer.py — TempEmail-style web installation wizard.

A 7-step wizard that mirrors the Trashmails/TempEmail installer frame:
    welcome -> requirements -> file-permissions -> database-info
            -> database-import -> site-info -> complete

State lives in data/.install_state.json (one bool per step, plus
``installed``). While the wizard is NOT finished the panel is locked out
(see server.py before_request) and ``/`` sends the owner here; once
``installed`` is set the wizard is locked and the admin panel opens.

The database-info step is the "one-click database connection": the owner
types host/port/db/user/pass once, the connection is tested instantly and
the credentials are written to data/.secrets (read by config._secret), so
the MySQL database becomes the live store for the bot.
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import sys

from flask import (
    Blueprint, abort, redirect, render_template, request, session, url_for,
)

# Ensure the project root is importable (web is one level below it).
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import config  # noqa: E402

install_bp = Blueprint("install", __name__, url_prefix="/install",
                       template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "templates", "install"))

# Ordered steps -> (state key, sidebar current_step index, url_for endpoint)
STEPS = [
    ("welcome",          0, "install.welcome"),
    ("requirements",     1, "install.requirements"),
    ("file_permissions", 2, "install.file_permissions"),
    ("database_info",    3, "install.database_info"),
    ("database_import",  4, "install.database_import"),
    ("site_info",        5, "install.site_info"),
]
STEP_KEYS = [s[0] for s in STEPS]


# ---------------------------------------------------------------
#  install state
# ---------------------------------------------------------------
def _state_path() -> str:
    return os.path.join(config.DATA_DIR, ".install_state.json")


def _read_state() -> dict:
    try:
        with open(_state_path(), "r", encoding="utf-8") as fh:
            st = json.load(fh)
        if isinstance(st, dict):
            return st
    except Exception:
        pass
    return {}


def _write_state(st: dict) -> None:
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(_state_path(), "w", encoding="utf-8") as fh:
            json.dump(st, fh, indent=2)
    except Exception:
        pass


def _is_done(key: str) -> bool:
    return bool(_read_state().get(key))


def is_installed() -> bool:
    """True when the installer wizard has been completed (.install_state.json
    carries installed=true) OR when cloud environment variables explicitly
    mark the deployment as pre-configured for zero-touch Railway/Render boots.
    """
    if _is_done("installed"):
        return True
    if (os.environ.get("AUTOSTORE_AUTO_INSTALL") or "").strip().lower() in ("1", "true", "yes"):
        return True
    if (os.environ.get("ADMIN_WEB_TOKEN") or "").strip() and (os.environ.get("SUPER_ADMIN_TOKEN") or "").strip():
        return True
    return False


def _mark_done(key: str) -> None:
    st = _read_state()
    st[key] = True
    _write_state(st)


def _first_incomplete() -> str | None:
    st = _read_state()
    for key in STEP_KEYS:
        if not st.get(key):
            return key
    return None


def _step_index(key: str) -> int:
    for i, (k, _, _) in enumerate(STEPS):
        if k == key:
            return i
    return 0


# ---------------------------------------------------------------
#  CSRF (lightweight, session-based)
# ---------------------------------------------------------------
def _csrf_token() -> str:
    """Short CSRF token stored in session (8 hex chars = enough entropy for a wizard)."""
    tok = session.get("ic")   # 'ic' = install csrf — short key
    if not tok:
        tok = secrets.token_hex(8)   # 16 chars total, half the old size
        session["ic"] = tok
    return tok


def _check_csrf() -> bool:
    return request.form.get("csrf_token") == session.get("ic")


# ---------------------------------------------------------------
#  Installer access gate  (protects the whole /install/ wizard)
# ---------------------------------------------------------------
def _gate_check() -> bool:
    """Require ?key=<INSTALL_KEY> once, then remember it in the session.

    The deploy zip bakes a fresh INSTALL_KEY into config.py and prints the
    full installer URL, so only the owner can open the wizard on a fresh
    server. Without this, the first stranger to hit /install/ could set
    their own bot token and admin password.

    An EMPTY key (local dev / older builds) keeps the wizard open, exactly
    as before — nothing to match against.
    """
    import hmac

    expected = str(getattr(config, "INSTALL_KEY", "") or "").strip()
    if not expected:
        return True
    if session.get("install_ok"):
        return True
    supplied = str(request.args.get("key")
                   or request.form.get("key") or "").strip()
    if supplied and hmac.compare_digest(supplied, expected):
        session["install_ok"] = True
        return True
    return False


def _gate_deny():
    """404 for a missing/wrong key — no hint that a wizard lives here."""
    from flask import make_response
    resp = make_response(
        "<!doctype html><html><head><title>404</title></head>"
        "<body><h1>404 Not Found</h1></body></html>",
        404,
    )
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    return resp


# ---------------------------------------------------------------
#  secrets + config writers
# ---------------------------------------------------------------
def _set_secret(key: str, value: str) -> None:
    """Upsert one KEY=VALUE line into data/.secrets (preserves the rest)."""
    path = config.SECRETS_FILE
    lines: list = []
    found = False
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                line = raw.rstrip("\n")
                if "=" in line and line.split("=", 1)[0].strip() == key:
                    lines.append(f"{key}={value}")
                    found = True
                else:
                    lines.append(line)
    except OSError:
        pass
    if not found:
        lines.append(f"{key}={value}")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass


def _set_config(key: str, value) -> None:
    """Update the live config module so this process uses the new value."""
    try:
        setattr(config, key, value)
    except Exception:
        pass


def _mysql_cfg() -> dict:
    return {
        "host": getattr(config, "MYSQL_HOST", "localhost") or "localhost",
        "port": int(getattr(config, "MYSQL_PORT", 3306) or 3306),
        "db": getattr(config, "MYSQL_DB", "") or "",
        "user": getattr(config, "MYSQL_USER", "") or "",
        "pass": getattr(config, "MYSQL_PASS", "") or "",
    }


# ---------------------------------------------------------------
#  requirement + permission checks
# ---------------------------------------------------------------
def check_requirements():
    items = []
    py_ok = sys.version_info >= (3, 10)
    items.append({
        "label": "Python 3.10 or higher",
        "detail": "Running " + ".".join(map(str, sys.version_info[:3])),
        "ok": py_ok,
    })
    mods = [
        ("flask", "Flask"),
        ("flask_session", "Flask-Session"),
        ("telegram", "python-telegram-bot"),
        ("requests", "requests"),
        ("mysql.connector", "mysql-connector-python"),
        ("msgspec", "msgspec"),
        ("socks", "PySocks"),
    ]
    for mod, label in mods:
        try:
            __import__(mod)
            ok = True
        except Exception:
            ok = False
        items.append({"label": label, "detail": "Python package: " + mod, "ok": ok})
    all_ok = all(i["ok"] for i in items)
    return items, all_ok


def check_permissions():
    items = []
    for p in [config.DATA_DIR]:
        try:
            os.makedirs(p, exist_ok=True)
            ok = os.access(p, os.W_OK)
        except Exception:
            ok = False
        items.append({"path": p, "ok": ok})
    all_ok = all(i["ok"] for i in items)
    return items, all_ok


# ---------------------------------------------------------------
#  small render helper
# ---------------------------------------------------------------
def _render(template: str, current_step: int, **ctx):
    ctx.setdefault("csrf_token", _csrf_token())
    ctx["current_step"] = current_step
    return render_template(template, **ctx)


def _redirect_to_first_incomplete():
    key = _first_incomplete()
    if key is None:
        return redirect(url_for("install.complete"))
    return redirect(url_for(STEPS[_step_index(key)][2]))


# ===============================================================
#  STEP 1 — WELCOME
# ===============================================================
@install_bp.route("/", methods=["GET"])
def welcome():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    if _is_done("welcome"):
        return _redirect_to_first_incomplete()
    return _render("welcome.html", 0)


@install_bp.route("/", methods=["POST"])
def welcome_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    _mark_done("welcome")
    return redirect(url_for("install.requirements"))


# ===============================================================
#  STEP 2 — REQUIREMENTS
# ===============================================================
@install_bp.route("/requirements", methods=["GET"])
def requirements():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    if not _is_done("welcome"):
        return redirect(url_for("install.welcome"))
    if _is_done("requirements"):
        return _redirect_to_first_incomplete()
    items, all_ok = check_requirements()
    return _render("requirements.html", 1, requirements=items, all_ok=all_ok)


@install_bp.route("/requirements", methods=["POST"])
def requirements_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    items, all_ok = check_requirements()
    if all_ok:
        _mark_done("requirements")
        return redirect(url_for("install.file_permissions"))
    return redirect(url_for("install.requirements"))


# ===============================================================
#  STEP 3 — FILE PERMISSIONS
# ===============================================================
@install_bp.route("/file-permissions", methods=["GET"])
def file_permissions():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    if not _is_done("requirements"):
        return redirect(url_for("install.requirements"))
    if _is_done("file_permissions"):
        return _redirect_to_first_incomplete()
    items, all_ok = check_permissions()
    return _render("file_permissions.html", 2, permissions=items, all_ok=all_ok)


@install_bp.route("/file-permissions", methods=["POST"])
def file_permissions_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    items, all_ok = check_permissions()
    if all_ok:
        _mark_done("file_permissions")
        return redirect(url_for("install.database_info"))
    return redirect(url_for("install.file_permissions"))


# ===============================================================
#  STEP 4 — DATABASE INFORMATION  (one-click connect)
# ===============================================================
@install_bp.route("/database-info", methods=["GET"])
def database_info():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    if not _is_done("file_permissions"):
        return redirect(url_for("install.file_permissions"))
    return _render(
        "database_info.html", 3,
        db_host=getattr(config, "MYSQL_HOST", "localhost"),
        db_port=getattr(config, "MYSQL_PORT", 3306),
        db_name=getattr(config, "MYSQL_DB", ""),
        db_username=getattr(config, "MYSQL_USER", ""),
        db_password=getattr(config, "MYSQL_PASS", ""),
    )


@install_bp.route("/database-info", methods=["POST"])
def database_info_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    action = (request.form.get("action") or "connect").strip().lower()
    if action == "skip":
        _mark_done("database_info")
        _mark_done("database_import")
        return redirect(url_for("install.site_info"))

    db_host = (request.form.get("db_host") or "localhost").strip()
    try:
        db_port = int(request.form.get("db_port") or 3306)
    except (TypeError, ValueError):
        db_port = 3306
    db_name = (request.form.get("db_name") or "").strip()
    db_user = (request.form.get("db_username") or "").strip()
    db_pass = request.form.get("db_password") or ""

    def _back(error):
        return _render(
            "database_info.html", 3, error=error,
            db_host=db_host, db_port=db_port, db_name=db_name,
            db_username=db_user, db_password=db_pass,
        )

    if not db_name or not db_user:
        return _back("Database name and username are required (or click Skip to use built-in storage).")

    cfg = {"host": db_host, "port": db_port, "db": db_name,
           "user": db_user, "pass": db_pass}
    try:
        import mysql_sync
        result = mysql_sync.test_connection(cfg)
    except Exception as exc:
        return _back("Connection test failed: %s" % exc)

    if not result.get("ok"):
        return _back("Unable to connect: %s" % result.get("error", "unknown error"))

    # Persist to data/.secrets (config._secret reads these) and to the
    # live config module so this process can import the database next.
    for k, v in (("MYSQL_HOST", db_host), ("MYSQL_PORT", str(db_port)),
                 ("MYSQL_DB", db_name), ("MYSQL_USER", db_user),
                 ("MYSQL_PASS", db_pass)):
        _set_secret(k, v)
    _set_config("MYSQL_HOST", db_host)
    _set_config("MYSQL_PORT", db_port)
    _set_config("MYSQL_DB", db_name)
    _set_config("MYSQL_USER", db_user)
    _set_config("MYSQL_PASS", db_pass)

    _mark_done("database_info")
    return redirect(url_for("install.database_import"))


# ===============================================================
#  STEP 5 — DATABASE IMPORT  (create tables + seed)
# ===============================================================
@install_bp.route("/database-import", methods=["GET"])
def database_import():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    if not _is_done("database_info"):
        return redirect(url_for("install.database_info"))
    return _render("database_import.html", 4)


@install_bp.route("/database-import", methods=["POST"])
def database_import_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    action = request.form.get("action") or "import"

    if action == "skip":
        _mark_done("database_import")
        return redirect(url_for("install.site_info"))

    cfg = _mysql_cfg()
    if not cfg["db"] or not cfg["user"]:
        return _render("database_import.html", 4,
                       error="Connect the database in the previous step first.")

    try:
        import mysql_sync
        conn = mysql_sync.get_connection(cfg)
        try:
            mysql_sync.ensure_tables(conn)
        finally:
            conn.close()
        # Seed default shop data (categories + settings) into MySQL.
        seed = copy.deepcopy(__import__("storage").EMPTY_DB)
        res = mysql_sync.full_sync(cfg, seed)
    except Exception as exc:
        return _render("database_import.html", 4,
                       error="Import failed: %s" % exc)

    synced = res.get("synced", {}) if res.get("ok") else {}
    if not res.get("ok"):
        return _render("database_import.html", 4,
                       error="Import failed: %s" % res.get("error", "unknown"))

    _mark_done("database_import")
    # Show a one-line confirmation on the next page via the session flash.
    session["install_import_ok"] = (
        "Database imported — %d categories written." %
        (len(seed.get("categories", [])) or 0)
    )
    return redirect(url_for("install.site_info"))


# ===============================================================
#  STEP 6 — SITE INFORMATION  (bot + owner)
# ===============================================================
@install_bp.route("/site-info", methods=["GET"])
def site_info():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    if not _is_done("database_import"):
        return redirect(url_for("install.database_import"))
    msg = session.pop("install_import_ok", "")
    return _render(
        "site_info.html", 5,
        result=msg or None,
        bot_token=getattr(config, "BOT_TOKEN", ""),
        bot_name=getattr(config, "BOT_NAME", "Auto Store"),
        admin_username=getattr(config, "ADMIN_USERNAME", ""),
        admin_id=getattr(config, "ADMIN_ID", 0),
        admin_password="",
    )


@install_bp.route("/site-info", methods=["POST"])
def site_info_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    bot_token = (request.form.get("bot_token") or "").strip()
    bot_name = (request.form.get("bot_name") or "Auto Store").strip() or "Auto Store"
    admin_username = (request.form.get("admin_username") or "").strip()
    try:
        admin_id = int(request.form.get("admin_id") or 0)
    except (TypeError, ValueError):
        admin_id = 0
    admin_password = (request.form.get("admin_password") or "").strip()

    def _back(error):
        return _render("site_info.html", 5, error=error,
                       bot_token=bot_token, bot_name=bot_name,
                       admin_username=admin_username, admin_id=admin_id,
                       admin_password=admin_password)

    if not admin_password:
        return _back("Admin panel password is required.")

    # Persist credentials to data/.secrets (config._secret reads these).
    if bot_token:
        _set_secret("BOT_TOKEN", bot_token)
        _set_config("BOT_TOKEN", bot_token)
    _set_secret("BOT_NAME", bot_name)
    _set_secret("ADMIN_USERNAME", admin_username)
    _set_secret("ADMIN_ID", str(admin_id))
    _set_secret("ADMIN_WEB_TOKEN", admin_password)

    # Update the live config module so this web process is consistent.
    _set_config("BOT_NAME", bot_name)
    _set_config("ADMIN_USERNAME", admin_username)
    _set_config("ADMIN_ID", admin_id)
    _set_config("ADMIN_WEB_TOKEN", admin_password)

    _mark_done("site_info")
    return redirect(url_for("install.complete"))


# ===============================================================
#  STEP 7 — COMPLETE
# ===============================================================
@install_bp.route("/complete", methods=["GET"])
def complete():
    if not _gate_check():
        return _gate_deny()
    if not _is_done("site_info"):
        return redirect(url_for("install.site_info"))
    if not is_installed():
        _mark_done("installed")
        # Force a fresh load from MySQL (now seeded) so the admin panel
        # shows the right data at once. reload() would skip when
        # database.json does not exist yet (stamp is None), so we load
        # directly and reset the stamp baseline.
        try:
            import storage
            storage.db.data = storage.db._load()
            storage.db._stamp = storage.db._file_stamp(storage.db.path)
            import copy as _c
            storage.db._settings_at_load = _c.deepcopy(
                storage.db.data.get("settings") or {})
        except Exception:
            pass
    return _render("complete.html", 6)
