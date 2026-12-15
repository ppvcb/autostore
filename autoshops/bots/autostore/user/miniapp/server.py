# -*- coding: utf-8 -*-
"""store_web/server.py — Store blueprint."""
import os, sys
# The project modules live in bots/autostore/<role>/ — importing
# `core` puts them all on sys.path (core/__init__.py does it).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "core"))
import core  # noqa: E402,F401

from flask import Blueprint, render_template, make_response

store_bp = Blueprint(
    "store", __name__,
    template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates"),
    static_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), "static"),
    static_url_path="/store/static",
)

@store_bp.route("/store/")
@store_bp.route("/store")
def store_index():
    shop_name = "Auto Store"
    try:
        from storage import db
        db.reload()
        shop_name = str(db.setting("shop_name") or "").strip() or shop_name
    except Exception:
        pass
    resp = make_response(render_template("store/index.html", shop_name=shop_name))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp
