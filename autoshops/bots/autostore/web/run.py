# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Web Admin Panel — Entry Point
  Starts the Flask admin panel on port 8091.

  Run:  python web/run.py
  Then open: http://localhost:8091/admin/login
  Login with your ADMIN_WEB_TOKEN (default: autostores)
=========================================================
"""
import os
import sys

# Go up one level from web/ to project root
# The product folder (so `web.server` resolves) and the repo
# root (so `super_admin.api` and `shared` resolve).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

def _resolve_port() -> int:
    for key in ("AUTOSTORE_WEB_PORT", "PORT"):
        raw = (os.environ.get(key) or "").strip()
        if raw.isdigit():
            return int(raw)
    return 8091


_PORT = _resolve_port()


def _port_already_serving(host="127.0.0.1", port=_PORT) -> bool:
    """True when something already answers on the panel's port.

    Two panels on one port fight: the second one dies with "Address
    already in use" and the owner sees a confusing stack trace. Saying
    "the panel is already running" is honest and useful.
    """
    import socket
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


if _port_already_serving():
    sys.exit(f"The web panel is ALREADY running on port {_PORT} "
             f"(open http://localhost:{_PORT}/admin).")

from web.server import app

if __name__ == "__main__":
    print(f"\n  AutoStore Web Admin  ->  http://0.0.0.0:{_PORT}/admin/login")
    print("  Login token: set ADMIN_WEB_TOKEN env var (default: autostores)\n")
    app.run(host="0.0.0.0", port=_PORT, debug=False, threaded=True)
