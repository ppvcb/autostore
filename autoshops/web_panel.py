#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
web_panel.py — launcher for the web panel (Flask, port 8091).

The real entry point lives in bots/autostore/web/run.py. This launcher
keeps the familiar one-line command working from the project root:

    python web_panel.py

(The old `python admin_web/run.py` path is gone — the panel moved into
the product folder when the project was split by role.)
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REAL = os.path.join(HERE, "bots", "autostore", "web", "run.py")

if not os.path.exists(REAL):
    sys.exit("web panel not found: " + REAL)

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

sys.path.insert(0, os.path.join(HERE, "shared"))
import paths  # noqa: F401,E402

sys.argv[0] = REAL
runpy.run_path(REAL, run_name="__main__")
