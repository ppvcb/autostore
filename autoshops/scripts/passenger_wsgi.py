#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AutoStore — cPanel Passenger WSGI entry point (SELF-CONTAINED).

একই কোড ৩ জায়গায় হুবহু এক হতে পারে:
  passenger_wsgi.py          <- cPanel "Application startup file" (root)
  wsgi_entry.py              <- স্পেয়ার কপি (রুট-ফাইল cPanel ডেমো-কোডে বদলে গেলে)
  scripts/passenger_wsgi.py  <- কপি (লোকাল ডেভ/ইমপোর্টের জন্য)

Routes:
  / , /admin/* , /static/*  -> web admin panel (Flask)
  /health , /sms , /bkash/* -> payments + bKash SMS webhook (Flask)
  anything else             -> diagnostics page (/diag)

বট Passenger দিয়ে চলে না — keepalive.sh (cron) চালায়:
  */5 * * * * /bin/bash <project>/scripts/keepalive.sh > /dev/null 2>&1
"""

import json
import os
import subprocess
import sys

# ---- stdout must never break a request ---------------------------
for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

# রুটে থাকলে নিজেই প্রজেক্ট-রুট; scripts/ এর ভেতরে থাকলে একটা উপরে
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(BASE_DIR) == "scripts":
    BASE_DIR = os.path.dirname(BASE_DIR)
DATA_DIR = os.path.join(BASE_DIR, "data")

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

for _d in ("shared", "bots/autostore"):
    _p = os.path.join(BASE_DIR, *_d.split("/"))
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

# ---------------------------------------------------------------
#  AUTO-INSTALL dependencies on first deploy
#  Requirements.txt এ যা আছে তা Passenger start হওয়ার সময় নিজেই
#  install হয়ে যাবে — terminal এ কিছু করতে হবে না।
# ---------------------------------------------------------------
def _auto_install():
    """Install missing packages from requirements.txt automatically."""
    req_file = os.path.join(BASE_DIR, "requirements.txt")
    if not os.path.exists(req_file):
        return
    flag_file = os.path.join(DATA_DIR, ".deps_installed")
    # Check if essential packages are already imported/available
    deps_ok = True
    try:
        import telegram  # noqa: F401
        import flask     # noqa: F401
        import requests  # noqa: F401
    except ImportError:
        deps_ok = False

    # Check if requirements changed since last install
    try:
        req_mtime = os.path.getmtime(req_file)
        flag_mtime = os.path.getmtime(flag_file) if os.path.exists(flag_file) else 0
        if deps_ok and req_mtime <= flag_mtime:
            return  # already installed and importable
    except OSError:
        pass
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        print("[auto-install] Installing dependencies from requirements.txt ...")
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", req_file,
             "--quiet", "--no-warn-script-location"],
            capture_output=True, text=True, timeout=120
        )
        if result.returncode == 0:
            # Touch the flag file so we skip install next time
            with open(flag_file, "w") as fh:
                fh.write("ok\n")
            print("[auto-install] ✅ Dependencies installed successfully.")
        else:
            print("[auto-install] ⚠️ pip had errors:\n" + (result.stderr or "")[:500])
    except Exception as exc:
        print("[auto-install] ⚠️ Auto-install failed:", repr(exc))

# Run auto-install before loading anything else
_auto_install()
LOG_FILE = os.path.join(DATA_DIR, "bot.log")
CRON_LOG = os.path.join(DATA_DIR, "cron.log")
PID_FILE = os.path.join(DATA_DIR, "bot.pid")
DB_FILE = os.path.join(DATA_DIR, "database.json")


def _bot_pid():
    """PID of a running bot.py, or None."""
    try:
        with open(PID_FILE, "r", encoding="utf-8") as fh:
            pid = int((fh.read() or "0").strip() or 0)
        if pid:
            os.kill(pid, 0)
            return pid
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(
            ["pgrep", "-f", "python.*" + os.path.join(BASE_DIR, "bots", "autostore", "core", "bot.py")],
            capture_output=True, text=True, timeout=5,
        )
        first = (out.stdout or "").split()
        if first and first[0].isdigit():
            return int(first[0])
    except Exception:
        pass
    return None


def _deps():
    """Is python-telegram-bot importable in this virtualenv?"""
    try:
        import telegram  # noqa: F401
        return True, getattr(telegram, "__version__", "?")
    except Exception:
        return False, "-"


def _venv_pythons():
    """Virtualenv pythons cPanel created for this account."""
    home = os.path.expanduser("~")
    base = os.path.join(home, "virtualenv")
    found = []
    if os.path.isdir(base):
        for app_ in sorted(os.listdir(base)):
            vdir = os.path.join(base, app_)
            if not os.path.isdir(vdir):
                continue
            for ver in sorted(os.listdir(vdir)):
                p = os.path.join(vdir, ver, "bin", "python")
                if os.path.exists(p):
                    found.append(p)
    return found


def _tail(path, n=18, empty="(file is empty)"):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        return "".join(lines[-n:]).rstrip() or empty
    except OSError:
        return empty


def _db_summary():
    try:
        with open(DB_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return (
            "products=%s  categories=%s  users=%s  orders=%s  deposits=%s"
            % (len(d.get("products", [])), len(d.get("categories", [])),
               len(d.get("users", {})), len(d.get("orders", [])),
               len(d.get("deposits", [])))
        )
    except Exception as exc:
        return "could not read: %s" % exc


def _missing_files():
    _prod = os.path.join(BASE_DIR, "bots", "autostore")
    need = [os.path.join(_prod, "core", "bot.py"),
            os.path.join(_prod, "admin", "admin_panel.py"),
            os.path.join(_prod, "user", "user_panel.py"),
            os.path.join(_prod, "admin", "keyboards.py"),
            os.path.join(_prod, "core", "storage.py"),
            os.path.join(_prod, "core", "utils.py"),
            os.path.join(_prod, "admin", "texts.py"),
            os.path.join(_prod, "core", "config.py"),
            "scripts/keepalive.sh", "scripts/start.sh", "scripts/stop.sh"]
    missing = [f for f in need if not os.path.exists(os.path.join(BASE_DIR, f))]
    return missing or ["(none — all files present)"]


# ---------------------------------------------------------------
#  diagnostics app — served at /diag (and any unknown path)
# ---------------------------------------------------------------
def diagnostic_app(environ, start_response):
    pid = _bot_pid()
    running = pid is not None
    ok_deps, dep_ver = _deps()

    cron = ("*/5 * * * * /bin/bash %s/scripts/keepalive.sh > /dev/null 2>&1"
            % BASE_DIR)

    if running:
        head = "Bot      : RUNNING (PID %d)" % pid
        state = "OK"
    else:
        head = "Bot      : STOPPED  <-- cron has not started it (yet)"
        state = "WARN"

    rows = [
        ("Python   : %s" % sys.version.split()[0]),
        ("Folder   : %s" % BASE_DIR),
        "",
        head,
        ("Deps     : %s" % ("python-telegram-bot %s installed"
                            % dep_ver if ok_deps
                            else "python-telegram-bot NOT installed")),
        ("Database : %s" % _db_summary()),
        "",
        "--- Cron job (cPanel -> Cron Jobs) -------------------------",
        cron,
        "",
        "--- Virtualenv pythons found -------------------------------",
    ]
    vp = _venv_pythons()
    rows += ["  " + p for p in vp] if vp else ["  (none - create the Python App first)"]

    rows += [
        "",
        "--- Missing files ------------------------------------------",
        "  " + ", ".join(_missing_files()),
        "",
        "=== 1. CRON LOG (data/cron.log) - why the bot did/didn't start",
        _tail(CRON_LOG, 22, "(no cron.log yet - cron has not run; "
                            "add the cron job and wait 5 minutes)"),
        "",
        "=== 2. BOT LOG (data/bot.log) - what the bot printed",
        _tail(LOG_FILE, 18, "(no bot.log yet - the bot has never started)"),
    ]
    body = ("\n".join(rows) + "\n").encode("utf-8")

    # 404 — NOT 200! A 200 here made the phone forwarder's TEST button report
    # "success" even for a mistyped webhook URL (e.g. /sr instead of /sms),
    # because the app treats any 2xx response as delivered. An honest 404
    # keeps this page viewable in a browser but fails webhook probes.
    start_response("404 Not Found",
                   [("Content-Type", "text/plain; charset=utf-8"),
                    ("Content-Length", str(len(body)))])
    return [body]


# ---------------------------------------------------------------
#  dispatcher — one Passenger app, many services by path
# ---------------------------------------------------------------
_admin = None          # web.server Flask app
_payments = None       # payments.passthrough_app Flask app
_loaded = False


def _lazy_load():
    """Import the two Flask sub-apps on first request (Passenger-safe)."""
    global _admin, _payments, _loaded
    if _loaded:
        return
    _loaded = True
    try:
        from web.server import app as a
        _admin = a
        print("[passenger] admin panel loaded")
    except Exception as exc:
        print("[passenger] ADMIN panel import FAILED:", repr(exc))
    try:
        from payments.passthrough_app import app as p
        _payments = p
        print("[passenger] payments app loaded")
    except Exception as exc:
        print("[passenger] PAYMENTS app import FAILED:", repr(exc))


def _plain(start_response, code, text):
    body = text.encode("utf-8")
    start_response(code, [("Content-Type", "text/plain; charset=utf-8"),
                          ("Content-Length", str(len(body)))])
    return [body]


def application(environ, start_response):
    path = environ.get("PATH_INFO", "/")
    method = environ.get("REQUEST_METHOD", "GET")

    def logged_start(code, headers, exc_info=None):
        # One line per request: method, path and the answer code. When the
        # phone forwarder logs "response code: 405" this line shows exactly
        # WHICH path produced it — no more guessing.
        try:
            print(f"[req] {method} {path} -> {code}", flush=True)
        except Exception:
            pass
        if exc_info:
            return start_response(code, headers, exc_info)
        return start_response(code, headers)

    # ---- payment server endpoints ----
    # A phone rule saved with the bare domain posts to "/" — route that
    # POST to the payments app too, so a misconfigured forwarder URL can
    # never dead-end against the admin page's 405 again.
    if (path == "/health" or path.startswith("/sms") or \
            path.startswith("/bkash") or
            (path == "/" and method.upper() == "POST")):
        _lazy_load()
        if _payments is None:
            return _plain(logged_start, "503 Service Unavailable",
                          "{ \"ok\": false, \"error\": "
                          "\"payments app failed to load — check app stderr log\" }")
        return _payments(environ, logged_start)

    # ---- web admin panel ----
    if ((path == "/" and method.upper() != "POST")
            or path.startswith("/admin") or path.startswith("/static")):
        _lazy_load()
        if _admin is None:
            return _plain(logged_start, "503 Service Unavailable",
                          "admin panel failed to load — check app stderr log")
        return _admin(environ, logged_start)

    # ---- diagnostics (everything else) ----
    return diagnostic_app(environ, logged_start)
