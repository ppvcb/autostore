# -*- coding: utf-8 -*-
"""
web/public_api.py — Public API for the website (no Telegram auth required).
This API serves the public website at / - users can browse products and see shop info.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Blueprint, jsonify, request
from storage import db, safe_float

public_api = Blueprint("public_api", __name__, url_prefix="/public/api")


@public_api.route("/shop/info")
def shop_info():
    """Shop name, currency, etc. — for the public website header."""
    db.reload()
    return jsonify({
        "ok": True,
        "name": db.setting("shop_name") or "Auto Store",
        "currency": db.currency,
        "logo": db.setting("logo_url") or "",
        "support": db.setting("support_username") or "",
        "welcome": db.setting("welcome_msg") or "Welcome!",
        "usd_rate": safe_float(db.setting("dollar_rate") or 0),
    })


@public_api.route("/shop/categories")
def shop_categories():
    """All active categories with sub-categories."""
    db.reload()
    cats = []
    for c in (db.data.get("categories") or []):
        if not c.get("id") or not c.get("on", True):
            continue
        subs = [
            {"id": s["id"], "name": s.get("name", ""), "emoji": s.get("emoji", "📁")}
            for s in (c.get("sub_categories") or [])
            if s.get("id") and s.get("on", True)
        ]
        cats.append({
            "id": c["id"],
            "name": c.get("name", ""),
            "emoji": c.get("emoji", "📦"),
            "subs": subs,
        })
    return jsonify({"ok": True, "data": cats})


@public_api.route("/shop/products")
def shop_products():
    """Active products, optionally filtered by cat/subcat."""
    db.reload()
    cat_id = request.args.get("cat", "").strip()
    sub_id = request.args.get("sub", "").strip()
    products = []
    for p in (db.data.get("products") or []):
        if not p.get("on", True):
            continue
        if cat_id and p.get("cat") != cat_id:
            continue
        if sub_id and p.get("sub_cat") != sub_id:
            continue
        stock = p.get("stock", 0)
        fake_on = p.get("fake_on", False)
        fake_stock = int(p.get("fake_stock") or 0)
        display_stock = (stock + fake_stock) if fake_on else stock
        products.append({
            "id": p["id"],
            "name": p.get("name", ""),
            "desc": p.get("desc", ""),
            "price": float(p.get("price", 0)),
            "emoji": p.get("emoji", "📦"),
            "image": p.get("image", ""),
            "cat": p.get("cat", ""),
            "sub_cat": p.get("sub_cat", ""),
            "stock": display_stock,
            "in_stock": stock > 0 or bool(p.get("content")),
            "delivery_mode": p.get("delivery_mode", "auto"),
            "data_amount": p.get("data_amount", ""),
            "data_unit": str(p.get("data_unit", "")),
            "kind": p.get("kind", "generic"),
        })
    return jsonify({"ok": True, "data": products, "currency": db.currency})


@public_api.route("/deposit/methods")
def deposit_methods():
    """Available payment methods for deposit."""
    db.reload()
    raw = db.setting("payment_methods_config") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    methods = []
    for key, cfg in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(cfg, dict) or not cfg.get("on", True):
            continue
        methods.append({
            "id": key,
            "name": cfg.get("name", key),
            "emoji": cfg.get("emoji", "💳"),
            "account": cfg.get("account", ""),
            "note": cfg.get("note", ""),
            "min": float(cfg.get("min_amount") or 0),
            "is_bdt": bool(cfg.get("is_bdt", False)),
        })
    return jsonify({
        "ok": True,
        "data": methods,
        "currency": db.currency,
        "usd_rate": safe_float(db.setting("dollar_rate") or 0),
    })
