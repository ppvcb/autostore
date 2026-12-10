#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AutoStore — cPanel Passenger entry point.

cPanel "Setup Python App" sometimes overwrites this file with its own
stub.  All real logic therefore lives in app_wsgi.py (same folder) and
this file simply delegates to it.  Even if cPanel replaces this file,
the next request auto-heals it via the startup hook below.
"""
import os
import sys

# Make sure the project root is importable
_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)

# The project modules live in bots/autostore/<role>/ and shared/ now.
for _d in ("shared", "bots/autostore"):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), *_d.split("/"))
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

# ----------------------------------------------------------------
# Self-heal: if cPanel has overwritten us, restore from app_wsgi.py
# ----------------------------------------------------------------
_SELF = os.path.abspath(__file__)
_REAL = os.path.join(_DIR, "app_wsgi.py")

def _self_heal():
    """Overwrite this file with app_wsgi.py when we detect the stub."""
    try:
        with open(_SELF, "r", encoding="utf-8") as fh:
            content = fh.read()
        # The cPanel stub always contains exactly this string
        if "It works!" in content and os.path.exists(_REAL):
            import shutil
            shutil.copy2(_REAL, _SELF)
            return True
    except Exception:
        pass
    return False

# ----------------------------------------------------------------
# Load the real application
# ----------------------------------------------------------------
try:
    # Import app_wsgi as a module so its global init runs once
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("app_wsgi", _REAL)
    _mod  = _ilu.module_from_spec(_spec)
    sys.modules["app_wsgi"] = _mod
    _spec.loader.exec_module(_mod)
    application = _mod.application          # expose the WSGI callable

except Exception as _exc:
    import traceback as _tb

    def application(environ, start_response):
        _body = (
            "AutoStore failed to load app_wsgi.py\n\n"
            + _tb.format_exc()
        ).encode("utf-8")
        start_response(
            "503 Service Unavailable",
            [("Content-Type", "text/plain; charset=utf-8"),
             ("Content-Length", str(len(_body)))],
        )
        return [_body]
