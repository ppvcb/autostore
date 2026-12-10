#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AutoStore — cPanel Passenger WSGI entry point.

Routes:
  / , /admin/* , /static/*  -> Flask admin panel
  /health , /sms , /bkash/* -> payments webhook
  /diag                     -> diagnostics (auto-accessible, safe)
  anything else             -> diagnostics page
"""

import json
import os
import subprocess
import sys
import traceback

# ---- stdout encoding ---------------------------------------------
for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ---- project root ------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(BASE_DIR) == "scripts":
    BASE_DIR = os.path.dirname(BASE_DIR)
DATA_DIR = os.path.join(BASE_DIR, "data")

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# The project modules live in bots/autostore/<role>/ and shared/ now.
for _d in ("shared", "bots/autostore"):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), *_d.split("/"))
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

# ---- auto-create .htaccess (needed for LiteSpeed/Passenger routing) ----
def _ensure_htaccess():
    """Create the root .htaccess if it is missing.

    Some zip extractors drop dotfiles; without this file LiteSpeed
    serves its default 'It Works!' page instead of routing requests
    to the Flask app.  The content below mirrors the shipped
    .htaccess (security headers + static/vendor fast path).
    """
    ht = os.path.join(BASE_DIR, ".htaccess")
    if os.path.exists(ht):
        return
    content = """\
# ============================================================
#  AutoStore — Root .htaccess  (cPanel LiteSpeed / Passenger)
#  (auto-created by app_wsgi.py)
# ============================================================

# --- LiteSpeed Passenger handler ------------------------------
<IfModule Litespeed>
    RewriteEngine On
    RewriteRule .* - [E=noabort:1]
    RewriteRule .* - [E=noproxy:1]
</IfModule>

# --- Apache mod_rewrite (fallback) ----------------------------
<IfModule mod_rewrite.c>
    RewriteEngine On
    RewriteBase /

    # Static vendor files served directly (speed)
    RewriteRule ^static/vendor/ - [L]

    # Everything else → Passenger WSGI
    RewriteCond %{REQUEST_FILENAME} !-f
    RewriteRule ^ passenger_wsgi.py [QSA,L]
</IfModule>

# --- Security headers -----------------------------------------
<IfModule mod_headers.c>
    Header always set X-Content-Type-Options "nosniff"
    Header always set X-Frame-Options "SAMEORIGIN"
</IfModule>

# --- Block direct access to sensitive files -------------------
<FilesMatch "\\.(json|sh|log|pid|lock|secrets|cfg|env|pyc)$">
    <IfModule mod_authz_core.c>
        Require all denied
    </IfModule>
    <IfModule !mod_authz_core.c>
        Order deny,allow
        Deny from all
    </IfModule>
</FilesMatch>

# Allow passenger_wsgi.py to be executed by the server
<Files "passenger_wsgi.py">
    <IfModule mod_authz_core.c>
        Require all granted
    </IfModule>
</Files>

Options -Indexes
AddDefaultCharset UTF-8
"""
    try:
        with open(ht, "w", encoding="utf-8") as f:
            f.write(content)
        print("[setup] .htaccess created automatically")
    except Exception as exc:
        print(f"[setup] Could not create .htaccess: {exc}")


_ensure_htaccess()


# ---- find the virtualenv Python (the one with real PyPI access) ----
def _best_python():
    """Return the path of the best Python for installing packages.

    cPanel creates ~/virtualenv/<appname>/<version>/bin/python and
    that interpreter's pip points at the real PyPI CDN, unlike the
    system python3 which may use a stale mirror.  Prefers an
    interpreter that can already import flask (fastest path), then
    falls back to the current interpreter.
    """
    home = os.path.expanduser("~")
    venv_base = os.path.join(home, "virtualenv")
    candidates = []

    if os.path.isdir(venv_base):
        for app in sorted(os.listdir(venv_base)):
            app_dir = os.path.join(venv_base, app)
            if not os.path.isdir(app_dir):
                continue
            for ver in sorted(os.listdir(app_dir), reverse=True):
                for exe in ("python3", "python"):
                    py = os.path.join(app_dir, ver, "bin", exe)
                    if os.path.exists(py) and py not in candidates:
                        candidates.append(py)

    # Return the first one that can already import flask (fastest path)
    for py in candidates:
        try:
            r = subprocess.run([py, "-c", "import flask"],
                               capture_output=True, timeout=15)
            if r.returncode == 0:
                return py
        except Exception:
            continue
    if candidates:
        return candidates[0]
    return sys.executable

# ---- auto-install ------------------------------------------------
def _auto_install():
    req_file = os.path.join(BASE_DIR, "requirements.txt")
    if not os.path.exists(req_file):
        return "requirements.txt not found"

    flag_file = os.path.join(DATA_DIR, ".deps_installed")
    reset_file = os.path.join(DATA_DIR, ".deps_reset")

    deps_ok = True
    missing = []
    for mod in ["flask", "telegram", "requests"]:
        try:
            __import__(mod)
        except ImportError:
            deps_ok = False
            missing.append(mod)

    force_reset = os.path.exists(reset_file)
    if force_reset:
        deps_ok = False
        try:
            os.remove(reset_file)
        except OSError:
            pass

    try:
        req_mtime  = os.path.getmtime(req_file)
        flag_mtime = os.path.getmtime(flag_file) if os.path.exists(flag_file) else 0
        if deps_ok and req_mtime <= flag_mtime:
            return None   # all good, skip
    except OSError:
        pass

    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        py = _best_python()
        print(f"[auto-install] python: {py}")
        print("[auto-install] pip install -r requirements.txt ...")
        result = subprocess.run(
            [py, "-m", "pip", "install", "-r", req_file,
             "--quiet", "--no-warn-script-location",
             "--index-url", "https://pypi.org/simple/"],
            capture_output=True, text=True, timeout=300
        )
        if result.returncode == 0:
            try:
                open(flag_file, "w").write("ok\n")
            except Exception:
                pass
            print("[auto-install] ✅ Done.")
            return None
        else:
            err = (result.stderr or result.stdout or "")[:2000]
            print("[auto-install] ⚠️ pip errors:\n" + err)
            return err
    except Exception as exc:
        print("[auto-install] ⚠️ Failed:", repr(exc))
        return repr(exc)

_install_error = _auto_install()

# ---- diagnostics page (accessible at /diag or on 503) -----------
def _diag_page():
    """Build a plain-text diagnostic page showing every relevant detail."""
    lines = []
    lines.append("=" * 62)
    lines.append("  AutoStore — Diagnostics")
    lines.append("=" * 62)
    lines.append("")
    lines.append(f"Python   : {sys.version}")
    lines.append(f"Exec     : {sys.executable}")
    lines.append(f"BASE_DIR : {BASE_DIR}")
    lines.append(f"DATA_DIR : {DATA_DIR}")
    lines.append("")

    # --- pip install status ---
    lines.append("--- Auto-install ---")
    if _install_error:
        lines.append(f"  ERROR: {_install_error[:500]}")
    else:
        lines.append("  OK (or skipped — already installed)")
    lines.append("")

    # --- critical files ---
    lines.append("--- Critical files ---")
    need = [
        "passenger_wsgi.py", ".htaccess",
        "bots/autostore/web/__init__.py", "bots/autostore/web/server.py",
        "bots/autostore/web/api.py", "bots/autostore/web/auth.py",
        "shared/payments/__init__.py", "shared/payments/passthrough_app.py",
        "bots/autostore/core/config.py", "bots/autostore/core/storage.py",
        "bots/autostore/core/bot.py",
        "bots/autostore/admin/admin_panel.py",
        "bots/autostore/user/user_panel.py",
        "super_admin/api.py",
        "shared/paths.py",
        "requirements.txt",
    ]
    for f in need:
        p = os.path.join(BASE_DIR, f)
        if os.path.exists(p):
            lines.append(f"  ✅  {f}  ({os.path.getsize(p)} B)")
        else:
            lines.append(f"  ❌  MISSING: {f}")
    lines.append("")

    # --- imports ---
    lines.append("--- Package imports ---")
    for mod in ["flask", "flask_session", "telegram", "requests",
                "mysql.connector", "msgspec", "psutil"]:
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "?")
            lines.append(f"  ✅  {mod}  {ver}")
        except ImportError as exc:
            lines.append(f"  ❌  {mod}  NOT INSTALLED ({exc})")
    lines.append("")

    # --- web import attempt ---
    lines.append("--- web.server import ---")
    try:
        import importlib
        spec = importlib.util.find_spec("web.server")
        if spec:
            lines.append(f"  Found: {spec.origin}")
        else:
            lines.append("  NOT FOUND in sys.path")
        # try actual import
        from web.server import app as _app
        lines.append("  ✅  Import OK")
    except Exception:
        lines.append("  ❌  Import FAILED:")
        for ln in traceback.format_exc().splitlines():
            lines.append("      " + ln)
    lines.append("")

    # --- data dir ---
    lines.append("--- data/ directory ---")
    try:
        for name in sorted(os.listdir(DATA_DIR)):
            p = os.path.join(DATA_DIR, name)
            lines.append(f"  {name}  ({os.path.getsize(p)} B)")
    except Exception as exc:
        lines.append(f"  Cannot read data/: {exc}")
    lines.append("")

    # --- database.json summary ---
    lines.append("--- database.json ---")
    try:
        with open(os.path.join(DATA_DIR, "database.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        s = d.get("settings", {})
        lines.append(f"  products   : {len(d.get('products',[]))}")
        lines.append(f"  categories : {len(d.get('categories',[]))}")
        lines.append(f"  users      : {len(d.get('users', {}))}")
        lines.append(f"  orders     : {len(d.get('orders',[]))}")
        lines.append(f"  deposits   : {len(d.get('deposits',[]))}")
        lines.append(f"  currency   : {s.get('currency','?')}")
        lines.append(f"  token set  : {bool(s.get('bot_token'))}")
    except Exception as exc:
        lines.append(f"  {exc}")
    lines.append("")

    # --- cron / bot log tails ---
    for label, path in [("cron.log", os.path.join(DATA_DIR, "cron.log")),
                        ("bot.log",  os.path.join(DATA_DIR, "bot.log"))]:
        lines.append(f"--- {label} (last 15 lines) ---")
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                tail = fh.readlines()[-15:]
            lines += [("  " + ln.rstrip()) for ln in tail]
        except OSError:
            lines.append("  (not found yet)")
        lines.append("")

    lines.append("=" * 62)
    return "\n".join(lines) + "\n"


# ---- lazy Flask loader -------------------------------------------
_admin    = None
_payments = None
_loaded   = False
_admin_error = ""


def _lazy_load():
    global _admin, _payments, _loaded, _admin_error
    if _loaded:
        return
    _admin_error = ""

    try:
        from web.server import app as a
        _admin = a
        print("[passenger] ✅ admin panel loaded")
    except Exception as exc:
        _admin_error = traceback.format_exc()
        print("[passenger] ❌ ADMIN import FAILED:", repr(exc))
        print(_admin_error)

    try:
        from payments.passthrough_app import app as p
        _payments = p
        print("[passenger] ✅ payments app loaded")
    except Exception as exc:
        print("[passenger] ❌ PAYMENTS import FAILED:", repr(exc))

    _loaded = True


def _plain(start_response, code, text):
    body = text.encode("utf-8")
    start_response(code, [("Content-Type", "text/plain; charset=utf-8"),
                          ("Content-Length", str(len(body)))])
    return [body]


# ---- main WSGI application ---------------------------------------
def application(environ, start_response):
    path   = environ.get("PATH_INFO", "/")
    method = environ.get("REQUEST_METHOD", "GET")

    def logged_start(code, headers, exc_info=None):
        try:
            print(f"[req] {method} {path} -> {code}", flush=True)
        except Exception:
            pass
        return start_response(code, headers, exc_info) if exc_info else start_response(code, headers)

    # ---- /diag — always available, shows full diagnostics --------
    if path == "/diag":
        return _plain(logged_start, "200 OK", _diag_page())

    # ---- payment endpoints ---------------------------------------
    if (path == "/health" or path.startswith("/sms") or
            path.startswith("/bkash") or path.startswith("/readers/") or
            (path == "/" and method.upper() == "POST")):
        _lazy_load()
        if _payments is None:
            msg = '{"ok":false,"error":"payments app failed to load"}'
            return _plain(logged_start, "503 Service Unavailable", msg)
        return _payments(environ, logged_start)

    # ---- admin panel + installer (handles /store/* too via Blueprint) -----
    if (path == "/" or path.startswith("/admin") or
            path.startswith("/install") or path.startswith("/static") or
            path.startswith("/store")):
        _lazy_load()
        if _admin is None:
            # Show the FULL traceback + diagnostics so owner can
            # diagnose without SSH access.
            err = _admin_error or "unknown error — see /diag for details"
            body = (
                "admin panel failed to load\n\n"
                "=== TRACEBACK ===\n"
                + err
                + "\n\n=== FULL DIAGNOSTICS ===\n"
                + _diag_page()
            )
            start_response("503 Service Unavailable",
                           [("Content-Type", "text/plain; charset=utf-8"),
                            ("Content-Length", str(len(body.encode())))])
            return [body.encode("utf-8")]
        return _admin(environ, logged_start)

    # ---- everything else → diagnostics ---------------------------
    return _plain(logged_start, "404 Not Found", _diag_page())
