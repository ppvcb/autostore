# -*- coding: utf-8 -*-
"""
web/installer.py — Modern SaaS & Storefront Web Installation Wizard.

7-step guided installation:
    welcome -> requirements -> file-permissions -> database-info
            -> database-import -> site-info -> complete

Supports:
  - Live MySQL test-connection & schema import (or built-in persistent storage)
  - Deployment Mode selection (SaaS Bot Hosting Platform vs Single Storefront)
  - Live Telegram Bot Token validation (getMe) for both Hosting Bot & Root Store Bot
  - Back navigation across steps before completion
  - Separate Hosting Bot (SAAS_BOT_TOKEN) + Super Admin Token + Admin Password setup
"""
from __future__ import annotations

import copy
import hmac
import json
import os
import secrets
import sys

from flask import (
    Blueprint, abort, jsonify, redirect, render_template, request, session, url_for,
)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import config  # noqa: E402

install_bp = Blueprint(
    "install",
    __name__,
    url_prefix="/install",
    template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "install"),
)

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
    """True when installation is complete or pre-configured via env."""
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


def _unmark_from(key: str) -> None:
    """Reset step `key` and subsequent steps when user clicks Back."""
    st = _read_state()
    idx = _step_index(key)
    for k, _, _ in STEPS[idx:]:
        st.pop(k, None)
    st.pop("installed", None)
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
    tok = session.get("ic")
    if not tok:
        tok = secrets.token_hex(12)
        session["ic"] = tok
    return tok


def _check_csrf() -> bool:
    expected = str(session.get("ic") or "")
    if not expected:
        return False
    supplied = ""
    if request.form and request.form.get("csrf_token"):
        supplied = str(request.form.get("csrf_token") or "")
    if not supplied:
        data = request.get_json(force=True, silent=True)
        if isinstance(data, dict):
            supplied = str(data.get("csrf_token") or "")
    if not supplied:
        supplied = str(request.headers.get("X-CSRF-Token") or "")
    return bool(supplied and hmac.compare_digest(supplied.strip(), expected))


# ---------------------------------------------------------------
#  Installer access gate
# ---------------------------------------------------------------
def _gate_check() -> bool:
    expected = str(getattr(config, "INSTALL_KEY", "") or "").strip()
    if not expected:
        return True
    if session.get("install_ok"):
        return True
    supplied = str(request.args.get("key") or request.form.get("key") or "").strip()
    if supplied and hmac.compare_digest(supplied, expected):
        session["install_ok"] = True
        return True
    return False


def _gate_deny():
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
    lines: list[str] = []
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
        os.makedirs(os.path.dirname(path), exist_ok=True)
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


def _verify_telegram_token_live(token: str) -> dict:
    tok = str(token or "").strip()
    if not tok or ":" not in tok or len(tok) < 20:
        return {"ok": False, "error": "Invalid bot token format (expected 123456789:ABC...)"}
    try:
        import requests as _req
        resp = _req.get(f"https://api.telegram.org/bot{tok}/getMe", timeout=7)
        j = resp.json() if resp.content else {}
        if resp.status_code == 200 and j.get("ok") and isinstance(j.get("result"), dict):
            res = j["result"]
            return {
                "ok": True,
                "id": res.get("id"),
                "username": str(res.get("username") or ""),
                "first_name": str(res.get("first_name") or ""),
            }
        return {"ok": False, "error": str(j.get("description") or f"Telegram HTTP {resp.status_code}")}
    except Exception as exc:
        return {"ok": False, "error": f"Could not reach Telegram API: {exc}"}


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
        ("flask", "Flask Web Framework"),
        ("flask_session", "Flask-Session"),
        ("telegram", "python-telegram-bot"),
        ("requests", "Requests HTTP Client"),
        ("mysql.connector", "MySQL Connector"),
        ("msgspec", "Msgspec Serializer"),
        ("socks", "PySocks Proxy Support"),
        ("psutil", "System Resource Monitor (psutil)"),
    ]
    for mod, label in mods:
        try:
            __import__(mod)
            ok = True
        except Exception:
            ok = False
        items.append({"label": label, "detail": "Package: " + mod, "ok": ok})
    all_ok = all(i["ok"] for i in items)
    return items, all_ok


def check_permissions():
    items = []
    tenants_dir = os.path.join(config.DATA_DIR, "tenants")
    for p, desc in [
        (config.DATA_DIR, "Core data, logs & configuration store"),
        (tenants_dir, "Isolated SaaS client bot workspaces"),
    ]:
        try:
            os.makedirs(p, exist_ok=True)
            ok = os.access(p, os.W_OK)
        except Exception:
            ok = False
        items.append({"path": p, "detail": desc, "ok": ok})
    all_ok = all(i["ok"] for i in items)
    return items, all_ok


# ---------------------------------------------------------------
#  render helpers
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


@install_bp.route("/back/<target>", methods=["GET"])
def go_back(target: str):
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return redirect(url_for("login"))
    target = str(target or "").strip()
    if target not in STEP_KEYS:
        return redirect(url_for("install.welcome"))
    _unmark_from(target)
    return redirect(url_for(STEPS[_step_index(target)][2]))


# ---------------------------------------------------------------
#  Inline Ajax checks during installation
# ---------------------------------------------------------------
@install_bp.route("/api/test-db", methods=["POST"])
def api_test_db():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return jsonify({"ok": False, "error": "Already installed"}), 403
    if not _check_csrf():
        return jsonify({"ok": False, "error": "Invalid CSRF token"}), 403
    body = request.get_json(force=True, silent=True) or request.form or {}
    db_host = str(body.get("db_host") or "localhost").strip()
    try:
        db_port = int(body.get("db_port") or 3306)
    except (TypeError, ValueError):
        db_port = 3306
    db_name = str(body.get("db_name") or "").strip()
    db_user = str(body.get("db_username") or "").strip()
    db_pass = str(body.get("db_password") or "")
    if not db_name or not db_user:
        return jsonify({"ok": False, "error": "Database name and username are required."}), 400
    cfg = {"host": db_host, "port": db_port, "db": db_name, "user": db_user, "pass": db_pass}
    try:
        import mysql_sync
        result = mysql_sync.test_connection(cfg)
        if not result.get("ok"):
            return jsonify({"ok": False, "error": result.get("error", "Connection failed")}), 400
        ver = ""
        try:
            conn = mysql_sync.get_connection(cfg)
            try:
                cur = conn.cursor()
                cur.execute("SELECT VERSION()")
                row = cur.fetchone()
                ver = str(row[0] if row else "")
                cur.close()
            finally:
                conn.close()
        except Exception:
            pass
        return jsonify({"ok": True, "version": ver or "Connected", "message": "MySQL connection successful!"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@install_bp.route("/api/test-bot", methods=["POST"])
def api_test_bot():
    if not _gate_check():
        return _gate_deny()
    if is_installed():
        return jsonify({"ok": False, "error": "Already installed"}), 403
    if not _check_csrf():
        return jsonify({"ok": False, "error": "Invalid CSRF token"}), 403
    body = request.get_json(force=True, silent=True) or request.form or {}
    token = str(body.get("token") or "").strip()
    res = _verify_telegram_token_live(token)
    return jsonify(res), (200 if res.get("ok") else 400)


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
        session["install_import_ok"] = "Built-in persistent storage enabled (MySQL skipped)."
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
        return _back("Database name and username are required (or click Use Built-in Storage).")

    cfg = {"host": db_host, "port": db_port, "db": db_name, "user": db_user, "pass": db_pass}
    try:
        import mysql_sync
        result = mysql_sync.test_connection(cfg)
    except Exception as exc:
        return _back("Connection test failed: %s" % exc)

    if not result.get("ok"):
        return _back("Unable to connect: %s" % result.get("error", "unknown error"))

    for k, v in (
        ("MYSQL_HOST", db_host),
        ("MYSQL_PORT", str(db_port)),
        ("MYSQL_DB", db_name),
        ("MYSQL_USER", db_user),
        ("MYSQL_PASS", db_pass),
    ):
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
    action = (request.form.get("action") or "import").strip().lower()

    if action == "skip":
        _mark_done("database_import")
        return redirect(url_for("install.site_info"))

    cfg = _mysql_cfg()
    if not cfg["db"] or not cfg["user"]:
        return _render(
            "database_import.html", 4,
            error="Connect MySQL in the previous step first (or click Skip).",
        )

    try:
        import mysql_sync
        conn = mysql_sync.get_connection(cfg)
        try:
            mysql_sync.ensure_tables(conn)
        finally:
            conn.close()
        seed = copy.deepcopy(__import__("storage").EMPTY_DB)
        res = mysql_sync.full_sync(cfg, seed)
    except Exception as exc:
        return _render("database_import.html", 4, error="Import failed: %s" % exc)

    if not res.get("ok"):
        return _render("database_import.html", 4, error="Import failed: %s" % res.get("error", "unknown"))

    _mark_done("database_import")
    session["install_import_ok"] = (
        "MySQL tables created — %d categories initialized." % (len(seed.get("categories", [])) or 0)
    )
    return redirect(url_for("install.site_info"))


# ===============================================================
#  STEP 6 — SITE & SAAS PLATFORM CONFIGURATION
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
        deploy_mode=getattr(config, "DEPLOYMENT_MODE", "saas_hosting") or "saas_hosting",
        bot_token=getattr(config, "BOT_TOKEN", ""),
        saas_bot_token=config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else "",
        bot_name=getattr(config, "BOT_NAME", "AutoStore Cloud"),
        admin_username=getattr(config, "ADMIN_USERNAME", ""),
        admin_id=getattr(config, "ADMIN_ID", 0),
        admin_password="",
        super_token="",
    )


@install_bp.route("/site-info", methods=["POST"])
def site_info_post():
    if not _gate_check():
        return _gate_deny()
    if not _check_csrf():
        abort(400)
    deploy_mode = (request.form.get("deploy_mode") or "saas_hosting").strip().lower()
    if deploy_mode not in ("saas_hosting", "single_shop"):
        deploy_mode = "saas_hosting"

    bot_token = (request.form.get("bot_token") or "").strip()
    saas_bot_token = (request.form.get("saas_bot_token") or "").strip()
    bot_name = (request.form.get("bot_name") or "AutoStore Cloud").strip() or "AutoStore Cloud"
    admin_username = (request.form.get("admin_username") or "").strip().lstrip("@")
    try:
        admin_id = int(request.form.get("admin_id") or 0)
    except (TypeError, ValueError):
        admin_id = 0
    admin_password = (request.form.get("admin_password") or "").strip()
    super_token = (request.form.get("super_token") or "").strip()

    def _back(error):
        return _render(
            "site_info.html", 5,
            error=error,
            deploy_mode=deploy_mode,
            bot_token=bot_token,
            saas_bot_token=saas_bot_token,
            bot_name=bot_name,
            admin_username=admin_username,
            admin_id=admin_id,
            admin_password=admin_password,
            super_token=super_token,
        )

    if deploy_mode == "saas_hosting":
        if saas_bot_token and ":" not in saas_bot_token:
            return _back("Hosting Bot Token format looks invalid (must look like 123456:ABC...).")
        if super_token and len(super_token) < 6:
            return _back("Super Admin Master Key must be at least 6 characters (or leave blank to keep current).")
        if not super_token and not (getattr(config, "SUPER_ADMIN_TOKEN", "") or "").strip():
            return _back("Please create a Super Admin Master Key (at least 6 characters).")
        if admin_password and len(admin_password) < 4:
            return _back("Password must be at least 4 characters.")

        _set_secret("DEPLOYMENT_MODE", "saas_hosting")
        _set_config("DEPLOYMENT_MODE", "saas_hosting")

        if saas_bot_token:
            _set_secret("SAAS_BOT_TOKEN", saas_bot_token)
            _set_config("SAAS_BOT_TOKEN", saas_bot_token)
        if super_token:
            _set_secret("SUPER_ADMIN_TOKEN", super_token)
            _set_config("SUPER_ADMIN_TOKEN", super_token)
            try:
                import storage
                storage.db.reload()
                storage.db.data.setdefault("settings", {})["super_admin_token"] = super_token
                storage.db._sync_save()
            except Exception:
                pass
    else:
        if not admin_password or len(admin_password) < 4:
            return _back("Store Admin Panel Password must be at least 4 characters.")
        if bot_token and ":" not in bot_token:
            return _back("Store Bot Token format looks invalid (must look like 123456:ABC...).")

        _set_secret("DEPLOYMENT_MODE", "single_shop")
        _set_config("DEPLOYMENT_MODE", "single_shop")

        if bot_token:
            _set_secret("BOT_TOKEN", bot_token)
            _set_config("BOT_TOKEN", bot_token)
        _set_secret("ADMIN_WEB_TOKEN", admin_password)
        _set_config("ADMIN_WEB_TOKEN", admin_password)

    _set_secret("BOT_NAME", bot_name)
    _set_secret("ADMIN_USERNAME", admin_username)
    _set_secret("ADMIN_ID", str(admin_id))
    _set_config("BOT_NAME", bot_name)
    _set_config("ADMIN_USERNAME", admin_username)
    _set_config("ADMIN_ID", admin_id)

    try:
        from super_admin import store as sstore
        ss = sstore.settings()
        ss["platform_name"] = bot_name
        ss["deploy_mode"] = deploy_mode
        if admin_username:
            ss["support_tg"] = admin_username
        if deploy_mode == "saas_hosting" and saas_bot_token:
            ss["saas_bot_token"] = saas_bot_token
        sstore.save()
    except Exception:
        pass

    session["install_summary"] = {
        "platform_name": bot_name,
        "deploy_mode": deploy_mode,
        "has_saas_bot": bool(deploy_mode == "saas_hosting" and (saas_bot_token or (hasattr(config, "get_saas_bot_token") and config.get_saas_bot_token()))),
        "has_shop_bot": bool(deploy_mode == "single_shop" and (bot_token or getattr(config, "BOT_TOKEN", ""))),
        "has_super_token": bool(deploy_mode == "saas_hosting" and (super_token or getattr(config, "SUPER_ADMIN_TOKEN", ""))),
        "admin_id": admin_id,
    }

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
        try:
            import storage
            storage.db.data = storage.db._load()
            storage.db._stamp = storage.db._file_stamp(storage.db.path)
            import copy as _c
            storage.db._settings_at_load = _c.deepcopy(storage.db.data.get("settings") or {})
        except Exception:
            pass
    summary = session.get("install_summary") or {
        "platform_name": getattr(config, "BOT_NAME", "AutoStore Cloud"),
        "deploy_mode": getattr(config, "DEPLOYMENT_MODE", "saas_hosting"),
        "has_saas_bot": bool(hasattr(config, "get_saas_bot_token") and config.get_saas_bot_token()),
        "has_shop_bot": bool(getattr(config, "BOT_TOKEN", "")),
        "has_super_token": bool(getattr(config, "SUPER_ADMIN_TOKEN", "")),
        "admin_id": getattr(config, "ADMIN_ID", 0),
    }
    return _render("complete.html", 6, summary=summary)
