#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bot.py — launcher for the Telegram bot.

The real bot lives in bots/autostore/core/bot.py, because this project is
split by role:

    bots/autostore/core/    the engine (bot, config, storage, utils)
    bots/autostore/admin/   the Telegram admin panel
    bots/autostore/user/    the Telegram user panel + the mini app
    bots/autostore/web/     the web panel

This tiny launcher keeps the familiar `python bot.py` working from the
project root — on your machine and on cPanel — so nothing has to change
wherever the bot is started from.

    python bot.py
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REAL = os.path.join(HERE, "bots", "autostore", "core", "bot.py")

if not os.path.exists(REAL):
    sys.exit("bot.py not found: " + REAL)

# shared/paths.py puts every product's modules on sys.path.
sys.path.insert(0, os.path.join(HERE, "shared"))
import paths  # noqa: F401,E402

sys.argv[0] = REAL
runpy.run_path(REAL, run_name="__main__")
