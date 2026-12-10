# -*- coding: utf-8 -*-
"""
shared/paths.py — put every product's modules on sys.path.

The project holds one or more PRODUCTS. Each product lives in its own
folder and has the same shape:

    bots/<name>/core/       the engine (config, storage, utils, bot)
    bots/<name>/admin/      the Telegram admin panel
    bots/<name>/user/       the Telegram user panel + mini-app web
    bots/<name>/web/        the Flask web panel

Everything is still imported by its plain name (``import config``,
``import admin_panel``, ``import web.server`` …), so these folders
are added to sys.path here — once, for every product. That is why moving
a file into a folder never breaks an import.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOTS_DIR = os.path.join(ROOT, "bots")
SHARED_DIR = os.path.join(ROOT, "shared")

ROLE_DIRS = ("core", "admin", "user")


def bot_dirs():
    """[(name, folder), ...] for every product."""
    out = []
    try:
        for name in sorted(os.listdir(BOTS_DIR)):
            path = os.path.join(BOTS_DIR, name)
            if os.path.isdir(path) and not name.startswith((".", "_")):
                out.append((name, path))
    except OSError:
        pass
    return out


def setup():
    """Put the shared + every product's folders on sys.path."""
    paths = [SHARED_DIR]
    for _name, folder in bot_dirs():
        paths.append(folder)                       # so `web.server` works
        for role in ROLE_DIRS:                     # so `config` works
            paths.append(os.path.join(folder, role))
    for path in paths:
        if os.path.isdir(path) and path not in sys.path:
            sys.path.insert(0, path)
    return ROOT


setup()
