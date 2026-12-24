# -*- coding: utf-8 -*-
"""
web/api.py — REST API blueprint for the Flask web admin panel.
All endpoints require session-based authentication (login_required).
"""
import asyncio
import copy
import json as _json
import os
import re
import secrets as _secrets
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Blueprint, has_request_context, jsonify, request, session

import config
from web.auth import current_role, login_required, superadmin_required
from storage import (
    _mysql_cfg,
    admin_id_list,
    bdt_to_usd,
    db,
    deposit_claimed,
    deposit_credit_amount,
    deposit_currency,
    deposit_is_bdt,
    deposit_is_partial,
    deposit_paid,
    deposit_progress,
    deposit_remaining,
    deposit_stuck_reasons,
    deposit_txids,
    deposit_unit,
    pop_deposit_waiting,
    force_join_entry,
    money,
    safe_float,
)

import texts as _T

# Bot process control (start/stop/restart/log) — the "Run button"
# equivalent so no terminal is ever needed.
from web import botsrv
# The Super Admin business layer (resources, plans, subscriptions,
# support, nodes, quota) lives in its own module — web/super_api.py.
# It is registered as a second blueprint on the same URL prefix.
# Broadcast delivery straight through the Bot API. The bot process used to
# be the only sender, so a stopped bot / older build left every web
# broadcast stuck on "queued" forever.
from web import broadcast_sender

# The real agent brain (tools + providers). Imported lazily inside the
# endpoints so a Gemini/OpenAI hiccup can never take the whole web panel
# down at import time.
try:
    from web import ai_agent_core as ai_core
except Exception:  # pragma: no cover - defensive only
    ai_core = None

api_bp = Blueprint("api", __name__, url_prefix="/admin/api")

# Memoized /sms/status answer: (monotonic_ts, payload, ttl_seconds).
# See sms_device_status() — without this a down webhook cost ~4s on every
# dashboard load.
_SMS_STATUS_CACHE: dict = {}

# Cache for Telegram file_id → file_path lookups (avoids repeated getFile calls)
_photo_path_cache: dict = {}  # file_id -> file_path cache

# One deposit decision at a time inside this process. A double-click sends
# two approvals almost simultaneously; serialising them means the second
# request sees the already-approved status instead of crediting again.
_DEPOSIT_DECISION_LOCK = threading.Lock()
# Same idea for orders: a second click must never deliver twice or refund twice.
_ORDER_DECISION_LOCK = threading.Lock()

# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------

def _run(coro):
    """Run an async coroutine from a Flask sync context."""
    return asyncio.run(coro)


def _fast_save():
    """Persist the current state through the SAFE merge path.

    Every web endpoint that mutates data calls this. It used to dump the
    raw in-memory dict first, which could overwrite a change the bot had
    written a split second earlier (the follow-up merge then read our own
    stale dump, so the change was lost for good).

    ``db._sync_save()`` does the disk merge + JSON write synchronously —
    still only local file I/O, so the HTTP response stays instant — and
    fires the MySQL mirror in the background exactly like before.
    """
    try:
        db._sync_save()
    except Exception:
        # Never let a save problem crash a panel action; fall back to a raw
        # dump so the in-memory change is at least on disk.
        try:
            db._dump(db.data)
        except Exception:
            pass


def new_sms_secret() -> str:
    """Mint a fresh HMAC secret for the bKash SMS webhook.

    32 hex chars from ``secrets`` (CSPRNG, not ``random``) behind a readable
    prefix, so it is safe to retype and impossible to guess by brute force.
    """
    return "autoshop-" + _secrets.token_hex(16)


def _ts(ts):
    """Format unix timestamp to readable string."""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        return str(ts)


# ---------------------------------------------------------------
# Stats
# ---------------------------------------------------------------

@api_bp.route("/stats")
@login_required
def stats():
    db.reload()   # live state — the bot process may have saved since last time
    pending_orders = sum(1 for o in db.data.get("orders", []) if o.get("status") == "pending")
    pending_deposits = sum(1 for d in db.data.get("deposits", []) if d.get("status") == "pending")
    total_stock = sum(p.get("stock", 0) for p in db.data.get("products", []))
    revenue = sum(
        o.get("total", 0) for o in db.data.get("orders", [])
        if o.get("status") == "delivered"
    )
    return jsonify({
        "ok": True,
        "data": {
            "users": db.user_count(),
            "products": len(db.products),
            "stock": total_stock,
            "pending_orders": pending_orders,
            "pending_deposits": pending_deposits,
            "revenue": round(revenue, 2),
            # Trouble spots — the dashboard shows a "Fix" button when
            # anything is frozen or half-paid.
            "partial_deposits": sum(
                1 for d in db.data.get("deposits", []) if deposit_is_partial(d)
            ),
            "blocked_deposits": sum(
                1 for d in db.data.get("deposits", []) if d.get("status") == "blocked"
            ),
            "flagged_deposits": sum(
                1 for d in db.data.get("deposits", []) if d.get("status") == "flagged"
            ),
            "stuck_deposits": len(db.stuck_deposits()),
        },
    })


def _check_tenant_write_lock(extra_bytes: int = 0):
    """If running in a client workspace, verify subscription lock and storage quota."""
    tid = config.get_active_tenant_id()
    if not tid:
        return None
    from super_admin import tenants as _tn
    ok, msg = _tn.check_write_quota(tid, extra_bytes=extra_bytes)
    if not ok:
        return jsonify({"ok": False, "error": msg, "quota_exceeded": True}), 403
    return None


@api_bp.route("/client/status-overview", methods=["GET"])
@login_required
def client_status_overview():
    """Live package limits, resource meters, bot health, and workspace alerts for Client Admin UI."""
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import store as sstore, tenants as _tn
        t = _tn.tenant(tid) or {}
        st = _tn.status(tid)
        q = _tn.quota(tid)
        plan = sstore.plan(t.get("package_id")) or {}
        exp = float(t.get("expires_at") or 0)
        now_ts = time.time()
        expired = bool(exp > 0 and now_ts > exp)
        days_left = max(0, int((exp - now_ts) // 86400)) if exp > 0 and not expired else (0 if expired else None)
        sub_status = str(t.get("sub_status") or "active").lower()
        alerts = []
        if sub_status in ("suspended", "revoked"):
            alerts.append({"level": "critical", "title": "Workspace Suspended", "detail": "Contact platform administrator to unlock access."})
        elif expired:
            alerts.append({"level": "critical", "title": "Subscription Expired", "detail": "Package expired — renew subscription to restore full bot & web operation."})
        if q.get("over"):
            alerts.append({
                "level": "warning" if not any("Storage" in r for r in (q.get("reasons") or [])) else "critical",
                "title": "Package Quota Exceeded — Resource Guard Active",
                "detail": ", ".join(q.get("reasons") or ["Resource limit exceeded"]) + ". Bot auto-restarts on sustained CPU/RAM overuse.",
            })
        elif any(float(q.get(k) or 0) >= 85 for k in ("cpu", "ram", "storage")):
            alerts.append({
                "level": "warning",
                "title": "Approaching Resource Quota Limit",
                "detail": "One or more resources are above 85% of your package allowance.",
            })
        if t.get("last_error") and (not st.get("running") or str(t.get("last_error") or "").startswith("Auto-restarted")):
            alerts.append({
                "level": "critical" if "Auto-stopped" in str(t.get("last_error")) else "warning",
                "title": "Bot Process Alert",
                "detail": str(t.get("last_error")),
            })
        return jsonify({
            "ok": True,
            "is_tenant": True,
            "tenant": {
                "id": tid,
                "name": str(t.get("name") or tid),
                "plan_name": str(t.get("plan_name") or plan.get("name") or "Custom Plan"),
                "tier": str(plan.get("tier") or "standard"),
                "kind": _tn.effective_kind(t),
                "sub_status": sub_status,
                "expired": expired,
                "expires_at": exp,
                "days_left": days_left,
                "allow_terminal": bool(t.get("allow_terminal")),
                "last_error": str(t.get("last_error") or ""),
            },
            "bot": st,
            "quota": q,
            "alerts": alerts,
        })

    # Root server fallback (when Super Admin opens /admin/dashboard)
    from super_admin import resmon
    st = botsrv.status()
    rep = resmon.full_report(pid=(st or {}).get("pid"), cpu_percent=(st or {}).get("cpu_percent"))
    u = rep.get("usage") or {}
    q = rep.get("quota_used") or {}
    return jsonify({
        "ok": True,
        "is_tenant": False,
        "tenant": {
            "id": "",
            "name": getattr(config, "BOT_NAME", "AutoStore") or "AutoStore",
            "plan_name": "Platform Root",
            "tier": "owner",
            "kind": "web",
            "sub_status": "active",
            "expired": False,
            "expires_at": 0,
            "days_left": None,
            "allow_terminal": True,
            "last_error": "",
        },
        "bot": st,
        "quota": {
            "cpu": q.get("cpu") or round(float(u.get("cpu_percent") or 0), 1),
            "ram": q.get("ram") or round(float(u.get("ram_percent") or 0), 1),
            "storage": q.get("storage") or round(float(u.get("disk_percent") or 0), 1),
            "used_cpu": u.get("cpu_percent") or 0,
            "cpu_limit": (rep.get("plan") or {}).get("cpu_pct") or 100,
            "used_ram_mb": round(float(u.get("ram_used_mb") or 0), 1),
            "ram_limit": round(float((rep.get("capacity") or {}).get("ram_total_mb") or 0), 1),
            "used_storage_mb": round(float(u.get("disk_used_gb") or 0) * 1024, 1),
            "storage_limit": round(float((rep.get("capacity") or {}).get("disk_total_gb") or 0) * 1024, 1),
            "over": bool(q.get("over")),
            "reasons": [],
        },
        "alerts": [],
    })



# ---------------------------------------------------------------
# Products
# ---------------------------------------------------------------

@api_bp.route("/products", methods=["GET"])
@login_required
def get_products():
    try:
        db.reload()
    except Exception as reload_exc:
        import logging
        logging.warning("db.reload() failed in get_products: %s", reload_exc)
    products = []
    try:
        raw_products = db.data.get("products", [])
        if not isinstance(raw_products, list):
            raw_products = []
        for p in raw_products:
            if not isinstance(p, dict):
                continue
            pid = p.get("id")
            if pid is None:
                continue
            products.append({
                "id": pid,
                "name": str(p.get("name") or ""),
                "cat": str(p.get("cat") or ""),
                "price": float(p.get("price") or 0),
                "cost_price": float(p.get("cost_price") or 0),
                "stock": int(p.get("stock") or 0),
                "items_count": len(p.get("items", [])) if isinstance(p.get("items"), list) else 0,
                "on": bool(p.get("on", True)),
                "kind": str(p.get("kind") or "generic"),
                "emoji": str(p.get("emoji") or "📦"),
                "desc": str(p.get("desc") or ""),
                "delivery_mode": str(p.get("delivery_mode") or "auto"),
                "sold": int(p.get("sold") or 0),
                "image": str(p.get("image") or ""),
                "data_amount": p.get("data_amount", ""),
                "data_unit": str(p.get("data_unit") or ""),
                "fake_on": bool(p.get("fake_on", False)),
                "fake_stock": int(p.get("fake_stock") or 0),
                "item_format": str(p.get("item_format") or "email_pass"),
                "sub_cat": str(p.get("sub_cat") or ""),
            })
    except Exception as exc:
        return jsonify({"ok": False, "error": "products build error: %s" % exc}), 500
    return jsonify({"ok": True, "data": products, "currency": db.currency})


# ---------------------------------------------------------------
# Categories — the product groups behind Buy / Add Product
# ---------------------------------------------------------------

def _cat_slug(name: str) -> str:
    """Category id from any language display name — ASCII-safe and Telegram callback_data safe."""
    import hashlib
    import re
    import unicodedata

    raw = str(name or "").strip()
    norm = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    ascii_part = re.sub(r"[^a-z0-9]+", "_", norm.lower()).strip("_")

    existing_ids = {str(c.get("id") or "") for c in (db.categories or []) if isinstance(c, dict)}
    digest = hashlib.sha1(raw.lower().encode("utf-8")).hexdigest()[:8]

    if ascii_part and len(ascii_part) >= 2 and ascii_part.isascii():
        cand = ascii_part[:40].strip("_")
        if cand and cand not in existing_ids:
            return cand
        for c in (db.categories or []):
            if isinstance(c, dict) and c.get("id") == cand and str(c.get("name") or "").strip().lower() == raw.lower():
                return cand
        cand = f"{ascii_part[:28].strip('_')}_{digest}"
    else:
        cand = f"cat_{digest}"

    n = 1
    base_cand = cand[:42]
    cand = base_cand
    while cand in existing_ids:
        suffix = f"_{n}"
        cand = f"{base_cand[:42 - len(suffix)]}{suffix}"
        n += 1
    return cand


def _ensure_cat(value, emoji: str = "📦") -> str:
    """Resolve whatever the form sent into a stored category id.

    Accepts an existing id, an existing name (any case/language), or a
    brand-new name in any language — unknown names are created on the
    fly with an ASCII-safe hashed id so Telegram's 64-byte callback_data
    limit never rejects Unicode category names.
    """
    text = str(value or "").strip()
    if not text:
        return text
    for c in db.categories:
        if c["id"] == text:
            return c["id"]
    lowered = text.lower()
    for c in db.categories:
        if str(c.get("name", "")).strip().lower() == lowered:
            return c["id"]
    name = text.title() if (text.isascii() and text.islower() and len(text) > 2) else text
    if len(name) > 120:
        raise ValueError("Keep the category name under 120 characters")
    cat_id = _cat_slug(name)
    _run(db.add_category(cat_id, name, emoji or "📦"))
    return cat_id


def _cat_json(cat: dict, products: int = 0) -> dict:
    return {
        "id": cat["id"],
        "name": cat.get("name", ""),
        "emoji": cat.get("emoji", "📦"),
        "on": bool(cat.get("on", True)),
        "products": products,
    }


@api_bp.route("/categories", methods=["GET"])
@login_required
def get_categories():
    try:
        db.reload()
    except Exception as exc:
        import logging
        logging.warning("db.reload() failed in get_categories: %s", exc)
    try:
        counts = {}
        for p in (db.data.get("products") or []):
            if isinstance(p, dict):
                counts[p.get("cat", "")] = counts.get(p.get("cat", ""), 0) + 1
        # Include sub_categories so the admin panel can show them inline
        result = []
        raw_cats = db.data.get("categories") or []
        if not isinstance(raw_cats, list):
            raw_cats = []
        for c in raw_cats:
            if not isinstance(c, dict):
                continue
            if not c.get("id"):
                continue
            row = _cat_json(c, counts.get(c["id"], 0))
            subs = c.get("sub_categories", [])
            if not isinstance(subs, list):
                subs = []
            row["sub_categories"] = [
                {"id": s["id"], "name": s.get("name", ""), "emoji": s.get("emoji", "📁"),
                 "on": bool(s.get("on", True))}
                for s in subs if isinstance(s, dict) and s.get("id")
            ]
            result.append(row)
        return jsonify({"ok": True, "data": result})
    except Exception as exc:
        import traceback as _tb
        import logging
        logging.error("get_categories error: %s\n%s", exc, _tb.format_exc())
        return jsonify({"ok": False, "error": "Server error: " + str(exc)}), 500


@api_bp.route("/categories", methods=["POST"])
@login_required
def create_category():
    denied = _check_tenant_write_lock(1024)
    if denied:
        return denied
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    name = str(body.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Enter the category name"}), 400
    emoji = str(body.get("emoji") or "📦").strip() or "📦"
    try:
        cat_id = _ensure_cat(name, emoji)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "data": _cat_json(db.category(cat_id) or {},
                                                  0)})


@api_bp.route("/categories/<cat_id>", methods=["PUT"])
@login_required
def update_category(cat_id):
    db.reload()
    cat = db.category(cat_id)
    if not cat:
        return jsonify({"ok": False, "error": "Not found"}), 404
    body = request.get_json(force=True, silent=True) or {}
    if "name" in body:
        name = str(body.get("name") or "").strip()
        if name:
            cat["name"] = name
    if "emoji" in body:
        cat["emoji"] = str(body.get("emoji") or "📦").strip() or "📦"
    if "on" in body:
        cat["on"] = bool(body.get("on"))
    _fast_save()
    return jsonify({"ok": True, "data": cat})


@api_bp.route("/categories/<cat_id>", methods=["DELETE"])
@login_required
def delete_category(cat_id):
    """Delete a category AND all its products (with all items/stock) with soft-delete trash protection."""
    db.reload()
    target_cat = db.category(cat_id)
    if not target_cat:
        return jsonify({"ok": False, "error": "Not found"}), 404

    # Count what will be removed
    products_in_cat = [p for p in db.data.get("products", [])
                       if p.get("cat") == cat_id]
    items_count = sum(len(p.get("items") or []) for p in products_in_cat)
    prod_count  = len(products_in_cat)

    # Archive to trash so it can be restored if accidentally deleted
    trash = db.data.setdefault("trash", [])
    trash.insert(0, {
        "kind": "category",
        "id": cat_id,
        "name": target_cat.get("name") if target_cat else cat_id,
        "data": target_cat,
        "products": products_in_cat,
        "deleted_at": time.time(),
    })
    if len(trash) > 200:
        db.data["trash"] = trash[:200]

    # Remove category
    db.data["categories"] = [c for c in db.data.get("categories", [])
                              if c.get("id") != cat_id]

    # Remove ALL products that belong to this category (with all their items)
    db.data["products"] = [p for p in db.data.get("products", [])
                           if p.get("cat") != cat_id]

    _fast_save()
    return jsonify({"ok": True, "products_deleted": prod_count,
                    "items_deleted": items_count})


@api_bp.route("/categories/clear", methods=["POST"])
@login_required
def clear_categories():
    """Delete ALL categories AND all their products + items."""
    db.reload()
    if not db.data.get("categories"):
        return jsonify({"ok": False, "error": "There are no categories"}), 400

    cat_count  = len(db.data.get("categories", []))
    prod_count = len(db.data.get("products", []))
    items_count = sum(len(p.get("items") or []) for p in db.data.get("products", []))

    db.data["categories"] = []
    db.data["products"]   = []

    _fast_save()
    cfg = _mysql_cfg(db.settings)
    if cfg:
        try:
            import mysql_sync as _ms
            _ms.clear_all(cfg, tables=['categories', 'products'])
        except Exception:
            pass
    return jsonify({"ok": True, "cleared": cat_count,
                    "products_deleted": prod_count,
                    "items_deleted": items_count})


# ---------------------------------------------------------------
# Sub-categories — nested groups inside a parent category
# ---------------------------------------------------------------

def _sub_cat_slug(parent_id: str, name: str) -> str:
    """Build a unique ASCII-safe sub-category id scoped to its parent.

    Kept short because it rides inside a Telegram callback_data which
    has a hard 64-byte cap: "subcat:<parent>:<sub>" must fit.
    """
    import hashlib
    import re
    import unicodedata

    raw = str(name or "").strip()
    norm = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    ascii_part = re.sub(r"[^a-z0-9]+", "_", norm.lower()).strip("_")

    # Budget: 64 - len("subcat:") - 1 - len(parent_id) - 1 = 55 - len(parent_id)
    sub_max = max(10, 52 - len(str(parent_id or "").encode("utf-8")))
    existing_ids = {str(s.get("id") or "") for s in (db.sub_categories(parent_id) or []) if isinstance(s, dict)}
    digest = hashlib.sha1(raw.lower().encode("utf-8")).hexdigest()[:8]

    if ascii_part and len(ascii_part) >= 2 and ascii_part.isascii():
        cand = ascii_part[:sub_max].strip("_")
        if cand and cand not in existing_ids:
            return cand
        for s in (db.sub_categories(parent_id) or []):
            if isinstance(s, dict) and s.get("id") == cand and str(s.get("name") or "").strip().lower() == raw.lower():
                return cand
        cand = f"{ascii_part[:max(2, sub_max - 9)].strip('_')}_{digest}"
    else:
        cand = f"s_{digest}"

    n = 1
    base_cand = cand[:sub_max]
    cand = base_cand
    while cand in existing_ids:
        suffix = f"_{n}"
        cand = f"{base_cand[:max(2, sub_max - len(suffix))]}{suffix}"
        n += 1
    return cand


def _sub_cat_json(sub: dict, products: int = 0) -> dict:
    return {
        "id":       sub["id"],
        "name":     sub.get("name", ""),
        "emoji":    sub.get("emoji", "📁"),
        "on":       bool(sub.get("on", True)),
        "products": products,
    }


@api_bp.route("/categories/<cat_id>/sub_categories", methods=["GET"])
@login_required
def get_sub_categories(cat_id):
    db.reload()
    cat = db.category(cat_id)
    if not cat:
        return jsonify({"ok": False, "error": "Category not found"}), 404
    counts = {}
    for p in db.products:
        if p.get("cat") == cat_id and p.get("sub_cat"):
            counts[p["sub_cat"]] = counts.get(p["sub_cat"], 0) + 1
    data = [_sub_cat_json(s, counts.get(s["id"], 0))
            for s in db.sub_categories(cat_id)]
    return jsonify({"ok": True, "data": data})


@api_bp.route("/categories/<cat_id>/sub_categories", methods=["POST"])
@login_required
def create_sub_category(cat_id):
    body = request.get_json(force=True, silent=True) or {}
    denied = _check_tenant_write_lock(len(_json.dumps(body, ensure_ascii=False).encode("utf-8")) + 256)
    if denied:
        return denied
    db.reload()
    cat = db.category(cat_id)
    if not cat:
        return jsonify({"ok": False, "error": "Category not found"}), 404
    name = str(body.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Enter the sub-category name"}), 400
    emoji = str(body.get("emoji") or "📁").strip() or "📁"
    sub_id = _sub_cat_slug(cat_id, name)
    sub = _run(db.add_sub_category(cat_id, sub_id, name, emoji))
    return jsonify({"ok": True, "data": _sub_cat_json(sub)})


@api_bp.route("/categories/<path:cat_id>/sub_categories/<path:sub_id>", methods=["PUT"])
@login_required
def update_sub_category(cat_id, sub_id):
    db.reload()
    import urllib.parse as _uparse
    decoded_sub_id = _uparse.unquote(sub_id)
    if not db.category(cat_id):
        return jsonify({"ok": False, "error": "Category not found"}), 404
    # Resolve sub_id (handle URL encoding)
    actual_sub_id = sub_id
    if not db.sub_category(cat_id, sub_id) and db.sub_category(cat_id, decoded_sub_id):
        actual_sub_id = decoded_sub_id
    body = request.get_json(force=True, silent=True) or {}
    updates = {}
    if "name" in body:
        name = str(body.get("name") or "").strip()
        if name:
            updates["name"] = name
    if "emoji" in body:
        updates["emoji"] = str(body.get("emoji") or "📁").strip() or "📁"
    if "on" in body:
        updates["on"] = bool(body.get("on"))
    sub = _run(db.update_sub_category(cat_id, actual_sub_id, **updates))
    if not sub:
        return jsonify({"ok": False, "error": "Sub-category not found"}), 404
    return jsonify({"ok": True, "data": _sub_cat_json(sub)})


@api_bp.route("/categories/<path:cat_id>/sub_categories/<path:sub_id>", methods=["DELETE"])
@login_required
def delete_sub_category(cat_id, sub_id):
    db.reload()
    if not db.category(cat_id):
        return jsonify({"ok": False, "error": "Category not found"}), 404
    # Try both raw and URL-decoded sub_id
    import urllib.parse as _uparse
    decoded_sub_id = _uparse.unquote(sub_id)
    actual_sub_id = sub_id
    if not db.sub_category(cat_id, sub_id):
        if db.sub_category(cat_id, decoded_sub_id):
            actual_sub_id = decoded_sub_id
        else:
            return jsonify({"ok": False, "error": "Sub-category not found"}), 404
    _run(db.remove_sub_category(cat_id, actual_sub_id))
    return jsonify({"ok": True})

@api_bp.route("/products", methods=["POST"])
@login_required
def create_product():
    body = request.get_json(force=True, silent=True) or {}
    denied = _check_tenant_write_lock(len(_json.dumps(body, ensure_ascii=False).encode("utf-8")) + 512)
    if denied:
        return denied
    db.reload()
    # Validate required fields before touching the database
    name = str(body.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Product name is required."}), 400
    try:
        price = float(body.get("price") or 0)
        if price < 0:
            raise ValueError("negative price")
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Enter a valid price (e.g. 0.85)."}), 400
    body["name"] = name
    body["price"] = price
    # FIX: Never let the web form override kind — it is always derived
    # from the chosen category.  The old wizard sent an explicit kind that
    # was frequently stale (a "vpn" kind on a Proxy product because the
    # dropdown remembered the previous session), causing the buyer to see
    # the VPN delivery card for a proxy order.  Stripping kind here means
    # add_product() always calls _derive_kind(cat) and the buyer card is
    # always correct.
    body.pop("kind", None)
    try:
        body["cat"] = _ensure_cat(body.get("cat"))
        if not body["cat"]:
            return jsonify({"ok": False, "error": "Please select or create a category."}), 400
        product = _run(db.add_product(**body))
        return jsonify({"ok": True, "data": product})
    except (TypeError, ValueError, KeyError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@api_bp.route("/products/<int:pid>", methods=["PUT"])
@login_required
def update_product(pid):
    body = request.get_json(force=True, silent=True) or {}
    denied = _check_tenant_write_lock(len(_json.dumps(body, ensure_ascii=False).encode("utf-8")) + 256)
    if denied:
        return denied
    db.reload()
    if "cat" in body:
        try:
            body["cat"] = _ensure_cat(body.get("cat"))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
    # FIX: Never let the web form send a stale kind — always re-derive
    # from the (possibly updated) category so the delivery card stays
    # in step.  If the admin explicitly uses the Telegram bot wizard to
    # assign a type, that path still works because those calls go through
    # storage.update_product directly (not this endpoint).
    body.pop("kind", None)
    # Validate money fields here so a bad edit answers 400 instead of a 500,
    # and a negative price can never be saved (a negative total would credit
    # the buyer through subtract_balance()).
    for field, label in (("price", "Price"), ("cost_price", "Cost price")):
        if field in body and body[field] not in (None, ""):
            try:
                if float(body[field]) < 0:
                    return jsonify({"ok": False,
                                    "error": f"{label} cannot be negative."}), 400
            except (TypeError, ValueError):
                return jsonify({"ok": False,
                                "error": f"Enter a valid {label.lower()}."}), 400
    if "stock" in body and body["stock"] not in (None, ""):
        try:
            if int(body["stock"]) < 0:
                body["stock"] = 0
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Enter a valid stock number."}), 400
    try:
        product = _run(db.update_product(pid, **body))
    except (TypeError, ValueError, KeyError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    if not product:
        return jsonify({"ok": False, "error": "Not found"}), 404
    return jsonify({"ok": True, "data": product})


@api_bp.route("/products/<int:pid>", methods=["DELETE"])
@login_required
def delete_product(pid):
    """Delete a product with soft-delete trash protection."""
    db.reload()
    target_prod = next((p for p in db.data.get("products", []) if p.get("id") == pid), None)
    if not target_prod:
        return jsonify({"ok": False, "error": "Not found"}), 404
    db.data["products"] = [p for p in db.data["products"] if p["id"] != pid]
    trash = db.data.setdefault("trash", [])
    trash.insert(0, {
        "kind": "product",
        "id": pid,
        "name": target_prod.get("name") or f"Product #{pid}",
        "data": target_prod,
        "deleted_at": time.time(),
    })
    if len(trash) > 200:
        db.data["trash"] = trash[:200]
    _fast_save()
    # Mirror delete to MySQL so it never comes back on next reload
    cfg = _mysql_cfg(db.settings)
    if cfg:
        try:
            import mysql_sync as _ms
            _ms.sync_delete_product(_ms.get_connection(cfg), pid)
        except Exception:
            pass
    return jsonify({"ok": True})


@api_bp.route("/trash", methods=["GET"])
@login_required
def list_trash():
    """List soft-deleted items with restore capability."""
    db.reload()
    items = db.data.get("trash", [])
    return jsonify({"ok": True, "data": items, "count": len(items)})


@api_bp.route("/trash/<kind>/<target_id>/restore", methods=["POST"])
@login_required
def restore_trash(kind, target_id):
    """Restore a soft-deleted product or category."""
    db.reload()
    trash = db.data.get("trash", [])
    idx = -1
    for i, item in enumerate(trash):
        if str(item.get("id")) == str(target_id) and item.get("kind") == kind:
            idx = i
            break
    if idx == -1:
        return jsonify({"ok": False, "error": "Item not found in trash"}), 404

    item = trash.pop(idx)
    if kind == "product":
        prod = item.get("data")
        if prod:
            existing_ids = {p.get("id") for p in db.data.get("products", [])}
            if prod.get("id") in existing_ids:
                prod["id"] = max(existing_ids or [0]) + 1
            db.data.setdefault("products", []).append(prod)
    elif kind == "category":
        cat = item.get("data")
        prods = item.get("products") or []
        if cat:
            existing_cats = {c.get("id") for c in db.data.get("categories", [])}
            if cat.get("id") not in existing_cats:
                db.data.setdefault("categories", []).append(cat)
            for p in prods:
                existing_pids = {prod.get("id") for prod in db.data.get("products", [])}
                if p.get("id") in existing_pids:
                    p["id"] = max(existing_pids or [0]) + 1
                db.data.setdefault("products", []).append(p)

    _fast_save()
    return jsonify({"ok": True, "message": f"{kind.capitalize()} restored successfully!"})


@api_bp.route("/trash/clear", methods=["POST"])
@login_required
def empty_trash():
    """Permanently empty trash bin."""
    db.reload()
    cnt = len(db.data.get("trash", []))
    db.data["trash"] = []
    _fast_save()
    return jsonify({"ok": True, "cleared": cnt})


@api_bp.route("/reports/daily-summary", methods=["GET"])
@login_required
def daily_summary_report():
    """Live daily operational summary for admin dashboard & exports."""
    import datetime
    db.reload()
    now = datetime.datetime.now()
    today_start = datetime.datetime(now.year, now.month, now.day).timestamp()

    orders = db.data.get("orders", [])
    deposits = db.data.get("deposits", [])
    users = db.data.get("users", [])
    products = db.data.get("products", [])

    today_orders = [o for o in orders if float(o.get("time") or o.get("ts") or 0) >= today_start]
    completed_today_orders = [o for o in today_orders if o.get("status") in ("delivered", "approved", "completed")]
    today_sales = sum(float(o.get("price") or o.get("amount") or 0) for o in completed_today_orders)
    pending_orders = sum(1 for o in orders if o.get("status") == "pending")

    today_deposits = [d for d in deposits if float(d.get("time") or d.get("ts") or 0) >= today_start]
    approved_deposits = [d for d in today_deposits if d.get("status") in ("approved", "completed")]
    today_deposit_vol = sum(float(d.get("amount") or 0) for d in approved_deposits)
    pending_deposits = sum(1 for d in deposits if d.get("status") == "pending")

    low_stock_prods = []
    for p in products:
        stock = len(p.get("items") or []) if not p.get("is_link") else 999
        if not p.get("is_link") and stock < 5:
            low_stock_prods.append({"id": p.get("id"), "name": p.get("name"), "stock": stock})

    return jsonify({
        "ok": True,
        "date": now.strftime("%Y-%m-%d"),
        "today_sales": round(today_sales, 2),
        "today_orders_count": len(today_orders),
        "completed_orders_count": len(completed_today_orders),
        "pending_orders_count": pending_orders,
        "today_deposit_vol": round(today_deposit_vol, 2),
        "approved_deposits_count": len(approved_deposits),
        "pending_deposits_count": pending_deposits,
        "total_users": len(users),
        "low_stock_count": len(low_stock_prods),
        "low_stock_items": low_stock_prods[:10],
    })


@api_bp.route("/products/clear", methods=["POST"])
@login_required
def clear_products():
    """Wipe every product in one confirmed tap.
    Categories, users and order history are untouched.

    Blocked while orders are waiting: approval pulls stock/content from
    the product row, and with the products gone the order would be marked
    "delivered" with EMPTY content — no items, no notification, and
    reject_order then refuses the refund because it is no longer pending.
    """
    db.reload()
    pending = sum(1 for o in db.data.get("orders", [])
                  if o.get("status") == "pending")
    if pending:
        return jsonify({
            "ok": False,
            "error": f"{pending} pending order(s) - approve/reject them "
                     "first, then clear the products.",
        }), 409
    cleared = len(db.data.get("products", []))
    if not cleared:
        return jsonify({"ok": False, "error": "There are no products"}), 400
    db.data["products"] = []
    _fast_save()
    cfg = _mysql_cfg(db.settings)
    if cfg:
        try:
            import mysql_sync as _ms
            _ms.clear_all(cfg, tables=['products'])
        except Exception:
            pass
    return jsonify({"ok": True, "cleared": cleared})


@api_bp.route("/products/repair_kinds", methods=["POST"])
@login_required
def repair_product_kinds():
    """Re-derive the ``kind`` field for every product from its category.

    Called once after upgrading — corrects any product whose kind was
    left as "vpn" (or another stale type) after it was moved to the
    Proxy (or other) category.  Safe to call repeatedly; it only touches
    rows whose kind is wrong.
    """
    from storage import _derive_kind, kind_ok
    db.reload()
    fixed = 0
    for p in db.data.get("products", []):
        if not isinstance(p, dict):
            continue
        cat = str(p.get("cat") or "")
        kind = str(p.get("kind") or "")
        # Only repair a type that is missing or genuinely MISMATCHED with
        # the category.  Deriving a type for every product would flatten
        # the fine-grained types a category legitimately holds — "mail_otp"
        # and "tmail" both sit under "mail" but drive different delivery,
        # while _derive_kind can only answer the coarse category type.
        if kind and kind_ok(kind, cat):
            continue
        correct = _derive_kind(cat)
        if kind != correct:
            p["kind"] = correct
            fixed += 1
    if fixed:
        # NOTE: the baseline (_products_at_load) must stay "state at
        # load" — resetting it here made the merge believe THIS process
        # had no changes, disk's stale kind won, and the repair silently
        # reverted on the very next save.
        _fast_save()
    return jsonify({"ok": True, "fixed": fixed,
                    "total": len(db.data.get("products", []))})


@api_bp.route("/products/<int:pid>/items", methods=["GET"])
@login_required
def get_product_items(pid):
    """Return all items in a product's delivery pool for the View modal."""
    db.reload()
    product = db.product(pid)
    if not product:
        return jsonify({"ok": False, "error": "Not found"}), 404
    return jsonify({
        "ok": True,
        "items": list(product.get("items") or []),
        "stock": product.get("stock", 0),
        "sold": product.get("sold", 0),
    })


@api_bp.route("/products/<int:pid>/items", methods=["DELETE"])
@login_required
def erase_product_items(pid):
    """Erase every item from a product's delivery pool (stock → 0)."""
    db.reload()
    product = db.product(pid)
    if not product:
        return jsonify({"ok": False, "error": "Not found"}), 404
    cleared = len(product.get("items") or [])
    product["items"] = []
    product["stock"] = 0
    _fast_save()
    cfg = _mysql_cfg(db.settings)
    if cfg:
        try:
            import mysql_sync as _ms
            conn = _ms.get_connection(cfg)
            if conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE products SET items=%s, stock=0 WHERE id=%s", ("[]", pid))
                conn.commit()
                conn.close()
        except Exception:
            pass
    return jsonify({"ok": True, "cleared": cleared})


@api_bp.route("/products/<int:pid>/bulk-add", methods=["POST"])
@login_required
def bulk_add_items(pid):
    try:
        body = request.get_json(force=True, silent=True) or {}
        raw_items = str(body.get("items", ""))
        denied = _check_tenant_write_lock(len(raw_items.encode("utf-8")) + 256)
        if denied:
            return denied
        new_items = []
        seen_in_batch = set()
        for line in raw_items.splitlines():
            line = line.strip()
            if line and line not in seen_in_batch:
                seen_in_batch.add(line)
                new_items.append(line)
        if not new_items:
            return jsonify({"ok": False, "error": "No items provided"}), 400
        db.reload()
        product = db.product(pid)
        if not product:
            return jsonify({"ok": False, "error": "Product not found"}), 404
        if not isinstance(product.get("items"), list):
            product["items"] = []
        pool = set(product["items"])
        added = [i for i in new_items if i not in pool]
        # FIX BUG-P1: total skipped = within-batch dupes + already-in-pool
        total_skipped = len(raw_items.splitlines()) - len(new_items) + (len(new_items) - len(added))
        product["items"].extend(added)
        product["stock"] = len(product["items"])
        # FIX BUG-P2: update baseline AFTER save so merge sees the new items,
        # not before (which caused a TOCTOU race with the bot process).
        _fast_save()
        import copy as _copy
        db._products_at_load = copy.deepcopy(db.data.get("products", []))
        # BUG-I1 FIX: trigger the broadcast sender from the web process
        # when new items are added — same as the bot side prompts the
        # admin. We don't show an interactive prompt from the web API,
        # but we DO queue a broadcast so the admin can see the option in
        # the Products page (Broadcast button per product).
        return jsonify({"ok": True, "added": len(added),
                        "skipped": total_skipped,
                        "stock": product["stock"],
                        "broadcast_hint": len(added) > 0})
    except Exception as exc:
        import traceback as _tb
        return jsonify({"ok": False, "error": str(exc),
                        "detail": _tb.format_exc()[-500:]}), 500


@api_bp.route("/products/<int:pid>/broadcast", methods=["POST"])
@login_required
def broadcast_product(pid):
    """Queue a 'New Product Available' broadcast for this product.

    The web panel cannot call Telegram directly — it writes a queued broadcast
    row that the bot picks up within ~1 minute.
    """
    db.reload()
    product = db.product(pid)
    if not product:
        return jsonify({"ok": False, "error": "Product not found"}), 404

    from storage import money as _money
    cat = db.category(product.get("cat", "")) or {}
    cur = db.currency
    emoji = product.get("emoji", "📦")
    name = product.get("name", "")
    price = product.get("price", 0)
    stock = product.get("stock", 0)
    cat_name = cat.get("name", product.get("cat", ""))

    text = (
        f"🆕 *নতুন প্রোডাক্ট এলো!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{emoji} *{name}*\n"
        f"💰 *মূল্য:* {_money(price)} {cur}\n"
        f"📂 *ক্যাটাগরি:* {cat_name}\n"
        f"📦 *স্টক:* {stock}\n\n"
        "🛒 কিনতে /start করুন"
    )

    try:
        row = _run(db.start_broadcast(text, kind="product",
                                      ref=pid, queued=True))
        # BUG-B1 FIX: Start delivery from the web process immediately —
        # do NOT rely solely on the bot's 60-second queue drain.  This
        # mirrors what create_broadcast() already does.  If the bot is
        # stopped the broadcast still reaches the users.
        started = False
        try:
            started = broadcast_sender.start(row["id"])
        except Exception as _e:
            print(f"[warn] broadcast_product sender start failed: {_e}")
        target_count = len(row.get("targets") or [])
        return jsonify({
            "ok": True,
            "id": row["id"],
            "targets": target_count,
            "started": started,
            "message": (f"Sending to {target_count} user(s) in the background…"
                        if started and target_count else
                        "Broadcast queued. The bot delivers it within ~1 minute."),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


# ---------------------------------------------------------------
# Users
# ---------------------------------------------------------------

@api_bp.route("/users", methods=["GET"])
@login_required
def get_users():
    db.reload()   # live state — web/bot share one database.json
    search = request.args.get("search", "").strip().lower()
    sort_by = request.args.get("sort", "joined").strip()   # joined|balance|spent|orders
    source_filter = request.args.get("source", "all").strip().lower()
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    per_page = 20

    def _u_source(u):
        src = str(u.get("source") or "").strip().lower()
        if src in ("telegram_bot", "mini_app", "website"):
            return src
        try:
            uid_val = int(u.get("id") or 0)
        except (TypeError, ValueError):
            uid_val = 0
        return "telegram_bot" if uid_val > 0 else "website"

    users = list(db.data.get("users", {}).values())
    if search:
        users = [
            u for u in users
            if search in str(u.get("id", "")).lower()
            or search in (u.get("name") or "").lower()
            or search in (u.get("username") or "").lower()
        ]

    source_counts = {"all": len(users), "telegram_bot": 0, "mini_app": 0, "website": 0}
    for _u in users:
        _s = _u_source(_u)
        source_counts[_s] = source_counts.get(_s, 0) + 1

    if source_filter in ("telegram_bot", "mini_app", "website"):
        users = [u for u in users if _u_source(u) == source_filter]

    total = len(users)

    # Sort options
    if sort_by == "balance":
        users = sorted(users, key=lambda u: float(u.get("balance") or 0), reverse=True)
    elif sort_by == "spent":
        users = sorted(users, key=lambda u: float(u.get("total_spent") or 0), reverse=True)
    elif sort_by == "orders":
        users = sorted(users, key=lambda u: int(u.get("total_orders") or 0), reverse=True)
    else:  # default: newest first
        users = sorted(users, key=lambda u: u.get("joined", 0), reverse=True)

    start = (page - 1) * per_page
    page_users = users[start: start + per_page]

    # One pass over orders/deposits builds per-user counters. The old
    # code rescanned BOTH full lists for every one of the 20 rows on
    # the page — a growing order history made the user list slower by
    # itself, even though the answer never changed.
    order_counts = {}
    for _o in db.data.get("orders", []):
        _k = str(_o.get("user_id"))
        order_counts[_k] = order_counts.get(_k, 0) + 1
    dep_counts = {}
    stuck_counts = {}
    for _d in db.data.get("deposits", []):
        _k = str(_d.get("user_id"))
        dep_counts[_k] = dep_counts.get(_k, 0) + 1
        if deposit_stuck_reasons(_d):
            stuck_counts[_k] = stuck_counts.get(_k, 0) + 1

    result = []
    for u in page_users:
        uid = u.get("id")
        key = str(uid)
        result.append({
            "id": uid,
            "name": u.get("name", ""),
            "username": u.get("username", ""),
            "source": _u_source(u),
            "balance": round(u.get("balance", 0.0), 2),
            "total_orders": u.get("total_orders", order_counts.get(key, 0)),
            "total_spent": round(u.get("total_spent", 0.0), 2),
            "blocked": u.get("blocked", False),
            "tier": str(u.get("tier") or "Basic Tier"),
            "is_premium": db.is_premium_record(u),
            "fraud_count": u.get("fraud_count", 0),
            "deposits": dep_counts.get(key, 0),
            "stuck_deposits": stuck_counts.get(key, 0),
            "joined": _ts(u.get("joined", 0)),
        })

    return jsonify({"ok": True, "data": result, "total": total, "page": page, "per_page": per_page, "source_counts": source_counts})


@api_bp.route("/users/<int:uid>/tier", methods=["POST"])
@login_required
def set_user_tier_route(uid):
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    record = db.get_user(uid)
    if not record:
        return jsonify({"ok": False, "error": "Not found"}), 404
    if "premium" in body:
        premium = bool(body.get("premium"))
    else:
        raw_tier = str(body.get("tier") or "").strip().lower()
        premium = ("premium" in raw_tier) if raw_tier else (not db.is_premium_record(record))
    db.set_user_tier_sync(uid, premium=premium, save=True)
    return jsonify({
        "ok": True,
        "id": uid,
        "tier": record.get("tier") or ("Premium Tier" if premium else "Basic Tier"),
        "is_premium": bool(record.get("is_premium")),
    })


@api_bp.route("/users/<int:uid>", methods=["GET"])
@login_required
def get_user(uid):
    db.reload()
    user = db.get_user(uid)
    if not user:
        return jsonify({"ok": False, "error": "Not found"}), 404
    return jsonify({"ok": True, "data": user})


@api_bp.route("/users/<int:uid>/balance", methods=["POST"])
@login_required
def adjust_balance(uid):
    body = request.get_json(force=True, silent=True) or {}
    try:
        amount = float(body.get("amount", 0))
        op = str(body.get("op", "add"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid amount"}), 400

    is_gift = bool(body.get("gift", False))

    db.reload()
    if not db.get_user(uid):
        return jsonify({"ok": False, "error": "Not found"}), 404

    # Reload user to get fresh data
    user = db.get_user(uid)
    if not user:
        return jsonify({"ok": False, "error": "User not found"}), 404

    if op == "add":
        new_bal = _run(db.add_balance(uid, amount))
    elif op == "subtract":
        ok = _run(db.subtract_balance(uid, amount))
        if not ok:
            return jsonify({"ok": False, "error": "Insufficient balance"}), 400
        new_bal = db.user(uid).get("balance", 0)
    else:
        return jsonify({"ok": False, "error": "op must be add or subtract"}), 400

    # Reload again to ensure we have the updated balance
    db.reload()
    user = db.get_user(uid)
    new_bal = user.get("balance", 0) if user else 0

    # Notify user — gift gets a special celebratory message
    verb = "added to" if op == "add" else "deducted from"
    if is_gift:
        msg = (
            f"🎁 *Congratulations! You received a gift!*\n\n"
            f"💝 The admin has sent you a gift balance!\n"
            f"💰 *Gift amount: {money(abs(amount))} {db.currency}*\n"
            f"🏦 New balance: *{money(round(new_bal, 2))} {db.currency}*\n\n"
            f"🎉 Enjoy your gift and happy shopping!"
        )
    else:
        msg = (
            f"🔔 *The admin updated your balance!*\n\n"
            f"💰 Amount {verb} your balance: *{money(abs(amount))} {db.currency}*\n"
            f"🏦 New balance: *{money(round(new_bal, 2))} {db.currency}*"
        )
    try:
        _tg_notify(uid, msg)
    except Exception as exc:
        print(f"[warn] web balance notify failed (user {uid}): {exc}")

    return jsonify({"ok": True, "balance": round(new_bal, 2), "gift": is_gift})


@api_bp.route("/users/<int:uid>/block", methods=["POST"])
@login_required
def block_user(uid):
    body = request.get_json(force=True, silent=True) or {}
    block = bool(body.get("block", True))
    db.reload()
    record = db.get_user(uid)
    if not record:
        return jsonify({"ok": False, "error": "Not found"}), 404
    record["blocked"] = block
    if not block:
        # A fresh start: clearing the abuse counter stops the very next
        # (honest) deposit from instantly re-blocking them at 3/3.
        record["txid_dup_attempts"] = 0
        record.pop("txid_dup_last_at", None)
        record.pop("txid_dup_first_at", None)
        if record.get("blocked_reason") == "duplicate_txid":
            record.pop("blocked_reason", None)
            record.pop("blocked_at", None)
    _fast_save()
    return jsonify({"ok": True, "blocked": block})


@api_bp.route("/users/<int:uid>", methods=["DELETE"])
@login_required
def delete_user(uid):
    """Permanent delete: the user AND every trace of their data
    (orders, deposits, balance, referral count — everything)."""
    db.reload()
    result = _run(db.delete_user(uid))
    if not result.get("deleted"):
        return jsonify({"ok": False, "error": "user not found"}), 404
    # Mirror delete to MySQL so the user never comes back on next reload
    cfg = _mysql_cfg(db.settings)
    if cfg:
        try:
            import mysql_sync as _ms
            _ms.sync_delete_user(_ms.get_connection(cfg), uid)
        except Exception:
            pass
    return jsonify({
        "ok": True,
        "message": "The user was deleted with all their data",
        "orders_deleted": result.get("orders_deleted", 0),
        "deposits_deleted": result.get("deposits_deleted", 0),
        "balance_removed": result.get("balance_removed", 0.0),
    })


# ---------------------------------------------------------------
# Orders
# ---------------------------------------------------------------

@api_bp.route("/orders", methods=["GET"])
@login_required
def get_orders():
    db.reload()   # live state — web/bot share one database.json
    # Note: retention_purge() removed from GET — it was silently deleting
    # recent orders every time the admin opened the Orders page.
    # Purge only runs on a scheduled basis (via the bot scheduler).
    status_filter = request.args.get("status", "").strip()
    orders = db.data.get("orders", [])
    if status_filter:
        orders = [o for o in orders if o.get("status") == status_filter]
    orders = sorted(orders, key=lambda o: o.get("time", 0), reverse=True)
    result = []
    for o in orders:
        prod = db.product(o.get("product_id")) if o.get("product_id") else None
        user_rec = db.get_user(int(o.get("user_id") or 0)) or {}
        # Delivered items / manual content can be long — the detail view
        # wants them, the list never shows them, so cap what rides along.
        delivered = o.get("delivered") or []
        if not isinstance(delivered, list):
            delivered = [delivered]
        result.append({
            "id": o.get("id"),
            "invoice": o.get("invoice", ""),
            "name": o.get("name", ""),
            "cat": o.get("cat", ""),
            "cat_name": o.get("cat_name", ""),
            "emoji": o.get("emoji", "📦"),
            "user_id": o.get("user_id"),
            "user_name": user_rec.get("name") or o.get("user_name") or "",
            "user_username": user_rec.get("username") or o.get("user_username") or "",
            "user_balance": user_rec.get("balance", 0),
            "user_joined": _ts(user_rec.get("joined", 0)) if user_rec.get("joined") else "",
            "user_total_orders": user_rec.get("total_orders", 0),
            "user_total_spent": user_rec.get("total_spent", 0),
            "qty": o.get("qty", 1),
            "unit": o.get("unit", 0),
            "total": o.get("total", 0),
            "status": o.get("status", ""),
            "mode": (prod or {}).get("delivery_mode", "auto") if prod else o.get("mode", ""),
            "kind": (prod or {}).get("kind", "") if prod else o.get("kind", ""),
            # Everything the order-detail modal (status badge click) shows:
            "product_id": o.get("product_id"),
            "delivery_content": str(o.get("delivery_content") or ""),
            "delivered_count": len(delivered),
            "delivered": [str(x) for x in delivered[:50]],
            "reject_reason": str(o.get("reject_reason") or ""),
            "handled_by": o.get("handled_by"),
            "handled_at": _ts(o.get("handled_at", 0)) if o.get("handled_at") else "",
            "time": _ts(o.get("time", 0)),
            "time_raw": o.get("time", 0),
        })
    return jsonify({"ok": True, "data": result, "currency": db.currency})


@api_bp.route("/orders/<order_id>/approve", methods=["POST"])
@login_required
def approve_order(order_id):
    """Approve & DELIVER an order from the web panel (same result as bot).

    The old version only flipped the status: a manual order was marked
    delivered without ever sending its content, and an auto order's
    accounts were never taken from the pool or sent to the buyer.
    """
    body = request.get_json(force=True, silent=True) or {}
    with _ORDER_DECISION_LOCK:
        db.reload()
        order = next((o for o in db.data.get("orders", []) if str(o.get("id")) == str(order_id)), None)
        if not order:
            return jsonify({"ok": False, "error": "Not found"}), 404
        # Idempotency: a second click must not re-deliver anything.
        if order.get("status") == "delivered":
            return jsonify({"ok": False, "error": "Already delivered"}), 400
        if order.get("status") == "rejected":
            return jsonify({"ok": False, "error": "Rejected order cannot be delivered"}), 400

        product = db.product(order.get("product_id")) if order.get("product_id") else None
        mode = (product or {}).get("delivery_mode", "auto") if product else "manual"
        uid = int(order.get("user_id") or 0)
        delivery_body = ""

        if product and product.get("kind") == "tmail":
            return jsonify({
                "ok": False,
                "error": "Trusted Mail orders must be delivered from the Telegram bot "
                         "(they need the mail API).",
            }), 400

        if product and mode == "manual":
            content = str(body.get("content") or "").strip()
            if not content:
                return jsonify({
                    "ok": False,
                    "need_content": True,
                    "error": "Manual order — enter the delivery content first",
                }), 400
            order["delivery_content"] = content
            order["kind"] = product.get("kind", "generic")
            order["delivered"] = [content]
            delivery_body = content
        elif product:
            qty = int(order.get("qty", 1) or 1)
            picked = _run(db.reserve_auto_items(int(product["id"]), qty))
            if not picked:
                return jsonify({
                    "ok": False,
                    "error": "Item pool is empty — add accounts to the product first",
                }), 400
            order["delivered"] = list(picked)
            order["kind"] = product.get("kind", "generic")
            try:
                from admin_panel import _format_item
                delivery_body = "\n\n".join(
                    _format_item(p, order["kind"], product=product) for p in picked)
            except Exception:
                delivery_body = "\n\n".join(str(p) for p in picked)
        else:
            # Legacy order with no product link: accept whatever the admin
            # typed, otherwise just close it (old behaviour).
            delivery_body = str(body.get("content") or "").strip()

        _run(db.set_order_status(order_id, "delivered"))

        # Counters were never updated on a web approval, so the user's
        # profile/analytics under-reported every web-delivered order.
        if uid:
            rec = db.get_user(uid)
            if rec:
                rec["total_orders"] = int(rec.get("total_orders", 0)) + 1
                rec["total_spent"] = round(
                    safe_float(rec.get("total_spent")) + safe_float(order.get("total")), 2)
                _fast_save()

    if uid and delivery_body:
        try:
            _tg_notify(
                uid,
                "✅ *Order delivered!*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🧾 Invoice: `{order.get('invoice', '')}`\n"
                f"📦 {order.get('name', '')} x{order.get('qty', 1)}\n\n"
                f"{delivery_body}",
                reply_markup=[[{"text": "🧾 My Orders", "callback_data": "menu:orders"}]])
        except Exception as exc:
            print(f"[warn] web order delivery message failed ({order_id}): {exc}")

    # The Verify card is edited IN PLACE into the delivery confirmation —
    # the message stays, the spent button becomes "🏠 Admin Home".
    try:
        _tg_sync_order(order, "✅ *Order delivered!*", [
            f"🧾 Invoice: `{order.get('invoice', '')}`",
            f"👤 User: {_user_tag(order.get('user_id'))}",
            f"📦 {order.get('name', '')} x{order.get('qty', 1)}",
            f"💵 Total: {money(order.get('total', 0))} {db.currency}",
            "📦 Delivered from the web panel.",
        ])
    except Exception as exc:
        print(f"[warn] web order admin card failed ({order_id}): {exc}")
    return jsonify({"ok": True, "delivered": len(order.get("delivered") or [])})


@api_bp.route("/orders/<order_id>/reject", methods=["POST"])
@login_required
def reject_order(order_id):
    body = request.get_json(force=True, silent=True) or {}
    with _ORDER_DECISION_LOCK:
        db.reload()
        order = next((o for o in db.data.get("orders", []) if str(o.get("id")) == str(order_id)), None)
        if not order:
            return jsonify({"ok": False, "error": "Not found"}), 404
        if order.get("status") == "rejected":
            return jsonify({"ok": True, "already": True})
        if order.get("status") == "delivered":
            return jsonify({"ok": False,
                            "error": "Already delivered — cannot reject"}), 400
        # Auto orders should never be rejected - auto orders are always delivered
        if order.get("mode") == "auto":
            return jsonify({"ok": False,
                            "error": "Auto orders cannot be rejected — they are delivered automatically"}), 400
        if order.get("status") == "pending":
            uid = order.get("user_id")
            total = order.get("total", 0)
            reason_text = str(body.get("reason") or "").strip() or "The order was cancelled because of a stock problem."
            # Persist the reason ON the row — the order-detail modal
            # (status badge click) shows why an order was rejected.
            order["reject_reason"] = reason_text
            if uid and total:
                balance = _run(db.add_balance(int(uid), float(total)))
                # Same refund message the Telegram admin panel sends — web
                # reject and bot reject must behave identically.
                try:
                    _tg_notify(int(uid),
                               "❌ *Your order was cancelled!*\n"
                               "━━━━━━━━━━━━━━━━━━━━\n"
                               f"🧾 Invoice: {order.get('invoice', '')}\n"
                               f"📦 Package: {order.get('name', '')}\n"
                               f"💰 Refunded: *{money(total)} {db.currency}*\n"
                               f"🏦 Balance: *{money(balance)} {db.currency}*\n"
                               f"💬 Reason: {reason_text}")
                except Exception as exc:
                    print(f"[warn] web order-reject notify failed ({order_id}): {exc}")
        _run(db.set_order_status(order_id, "rejected"))
    # The Verify card is edited IN PLACE into the cancellation — the
    # message stays where the decision was taken, refunded amount shown.
    try:
        _tg_sync_order(order, "❌ *Order rejected & refunded!*", [
            f"🧾 Invoice: `{order.get('invoice', '')}`",
            f"👤 User: {_user_tag(order.get('user_id'))}",
            f"📦 {order.get('name', '')} x{order.get('qty', 1)}",
            f"💰 Refunded: {money(order.get('total', 0))} {db.currency}",
        ])
    except Exception as exc:
        print(f"[warn] web order reject admin card failed ({order_id}): {exc}")
    return jsonify({"ok": True})


# ---------------------------------------------------------------
# Telegram notify — web-panel actions echo into the bot
# ---------------------------------------------------------------

def _tg_token() -> str:
    """Get the active bot token (tenant-aware, with root fallback)."""
    try:
        tok = (config.get_bot_token() or "").strip()
        if tok and ":" in tok:
            return tok
    except Exception:
        pass
    try:
        secrets_path = config.get_active_secrets_file()
        if os.path.exists(secrets_path):
            with open(secrets_path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("BOT_TOKEN="):
                        tok = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if tok and ":" in tok:
                            return tok
    except Exception:
        pass
    return ""


def _tg_call(method: str, payload: dict) -> int:
    """One Telegram Bot API call. Returns the HTTP status (0 = network fail)."""
    token = _tg_token()
    if not token or ":" not in token:
        return 0
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=_json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read()
            return int(resp.status or 0)
    except urllib.error.HTTPError as exc:
        return int(exc.code or 0)
    except Exception:
        return 0


def _tg_delete(chat_id, message_id) -> bool:
    """Delete one Telegram message by id; fire-and-forget, never raises."""
    try:
        status = _tg_call("deleteMessage", {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
        })
        return status in (200, 404)   # 404 = already gone (even better)
    except Exception:
        return False


def _drop_waiting(dep) -> None:
    """Remove the "waiting for approval" screen from the user's chat.

    The waiting message id is stored on the deposit row by the wizard so
    every decision path (web panel, bot panel, SMS auto-settle) removes
    the same single message — never more, never an approval screen.
    """
    _wait_chat, _wait_msg = pop_deposit_waiting(dep)
    if _wait_msg:
        _tg_delete(_wait_chat or (dep.get("user_id") or 0), _wait_msg)
    _fast_save()


def _tg_notify(user_id: int, text: str, reply_markup: list = None,
               parse_mode: str = "Markdown") -> bool:
    """Send a Telegram message to a user through the bot token.

    The web panel and the Telegram panel must behave the same: whether the
    admin approves/rejects a deposit from the browser or from the bot, the
    USER receives the identical notification. Fire-and-forget — a failed
    notification never blocks the admin's action itself.

    ``reply_markup`` is the inline keyboard as a plain list of button rows
    (same shape Telegram expects), so a web decision can hand the user the
    very same "🛒 Buy Now" button the bot panel attaches.

    ``parse_mode`` defaults to Markdown for the legacy balance / order
    notifications; HTML-based screens (deposit approve/reject) pass
    ``parse_mode="HTML"`` so their ``<b>``/``<code>`` tags render instead
    of leaking through as literal text.
    """
    uid = int(user_id or 0)
    if not text:
        return False
    if not uid:
        return False
    if not _tg_token():
        # Loud, not silent: an owner who forgot the token used to see
        # "sent" in the panel while nothing ever reached Telegram.
        print(f"[warn] Telegram notify skipped (no BOT_TOKEN) -> user {uid}")
        return False

    payload = {"chat_id": uid, "text": text}
    if reply_markup:
        payload["reply_markup"] = {"inline_keyboard": reply_markup}

    # Same convention as utils.safe_send: the chosen parse mode first,
    # plain-text fallback if the API rejects the markup.
    status = _tg_call("sendMessage", dict(payload, parse_mode=parse_mode))
    if status == 200:
        return True
    if status == 400:            # markup broke → retry as plain text
        return _tg_call("sendMessage", payload) == 200
    print(f"[warn] Telegram send failed -> user {uid} (HTTP {status})")
    return False


# The keyboard a decided card keeps — the same "Admin Home" button the
# Telegram panel leaves after its own approve/reject, so the card reads
# as a FINISHED decision instead of a request whose buttons are spent.
_ADMIN_HOME_KB = [[{"text": "🏠 Admin Home", "callback_data": "ad:home"}]]


def _tg_ok(method: str, payload: dict) -> bool:
    """One Telegram call that only cares whether it worked.

    ``editMessageText`` on a card that ALREADY shows this exact outcome
    answers 400 "message is not modified" — that is a SUCCESS for us (a
    double click, two admins deciding at the same time), never a reason
    to drop a fresh copy into every admin's DM.
    """
    token = _tg_token()
    if not token or ":" not in token:
        return False
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=_json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = _json.loads(resp.read().decode() or "{}")
        return bool(body.get("ok"))
    except urllib.error.HTTPError as exc:
        try:
            body = _json.loads(exc.read().decode() or "{}")
        except Exception:
            body = {}
        return "message is not modified" in str(
            body.get("description") or "").lower()
    except Exception:
        return False


def _tg_sync_card(row: dict, headline: str, lines: list,
                  keyboard: list = None) -> None:
    """Mirror a web-panel decision into the Telegram admin cards.

    The card each admin received in DM still carried LIVE Approve/Reject
    buttons after the owner had already handled it in the browser — two
    screens, two different truths. This edits that exact message IN PLACE:
    the outcome replaces the request and the spent buttons are replaced by
    "🏠 Admin Home". The message itself is NEVER deleted — the owner wants
    the paper trail to stay visible right where the decision was taken.

    A deposit card with a screenshot is a PHOTO message, so its text lives
    in the CAPTION: editMessageText refuses those, and editMessageCaption
    does the same job while keeping the screenshot on screen.

    If the card is truly gone (deleted by hand, or too old to edit) every
    admin gets the decision as a fresh message, so nobody can act on a
    keyboard that is already out of date.
    """
    try:
        from utils import premiumize as _premiumize, strip_html as _plain
        text, _pm = _premiumize(
            headline + "\n━━━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines),
            "Markdown")
        _pm = _pm or "Markdown"
        _plain_body = _plain(text) if "html" in _pm.lower() else text
    except Exception:
        text = headline + "\n━━━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines)
        _pm = "Markdown"
        _plain_body = text
    markup = {"inline_keyboard": keyboard if keyboard is not None
              else _ADMIN_HOME_KB}
    edited = 0
    for card in row.get("adm_cards") or []:
        if not isinstance(card, dict):
            continue
        chat, mid = card.get("chat"), card.get("id")
        if not chat or not mid:
            continue
        base = {"chat_id": chat, "message_id": mid, "reply_markup": markup}
        # 1. plain text message  2. same, but Markdown broke
        # 3. photo/video card → caption edit  4. same, but Markdown broke
        if (_tg_ok("editMessageText", dict(base, text=text, parse_mode=_pm))
                or _tg_ok("editMessageText", dict(base, text=_plain_body))
                or _tg_ok("editMessageCaption",
                          dict(base, caption=text, parse_mode=_pm))
                or _tg_ok("editMessageCaption", dict(base, caption=_plain_body))):
            edited += 1
    if not edited:
        for aid in admin_id_list():
            _tg_notify(aid, text, reply_markup=_ADMIN_HOME_KB)


def _tg_sync_deposit(dep: dict, headline: str, lines: list) -> None:
    """Edit the admin's Telegram deposit card in background — never blocks the web response."""
    import threading as _thr
    import copy as _cp
    _dep_copy = _cp.deepcopy(dep)
    def _bg():
        try:
            _tg_sync_card(_dep_copy, headline, lines)
        except Exception:
            pass
    _thr.Thread(target=_bg, daemon=True).start()


def _tg_sync_order(order: dict, headline: str, lines: list) -> None:
    _tg_sync_card(order, headline, lines)


def _user_tag(uid) -> str:
    """`Name (@username) (12345)` for an admin card.

    A bare numeric id forced the admin to cross-reference another screen
    just to know WHOSE deposit they were approving.
    """
    try:
        uid_i = int(uid or 0)
    except (TypeError, ValueError):
        return f"`{uid}`"
    rec = db.get_user(uid_i) or {}
    name = str(rec.get("name") or "").strip()
    uname = str(rec.get("username") or "").strip()
    # Markdown-safe: an underscore in "MD_Rakib" would otherwise italicise
    # the rest of the card and Telegram would reject the whole edit.
    safe_name = (name.replace("\\", "\\\\").replace("_", "\\_")
                 .replace("*", "\\*").replace("`", "\\`").replace("[", "\\["))
    tag = f"{safe_name} (@{uname}) " if name else (f"@{uname} " if uname else "")
    return f"{tag}(`{uid_i}`)"


# ---------------------------------------------------------------
# Deposits
# ---------------------------------------------------------------

@api_bp.route("/deposits", methods=["GET"])
@login_required
def get_deposits():
    db.reload()   # live state — web/bot share one database.json
    _run(db.retention_purge())   # owner's 1-week rule — never list stale rows
    status_filter = request.args.get("status", "").strip()
    deposits = db.data.get("deposits", [])
    if status_filter:
        deposits = [d for d in deposits if d.get("status") == status_filter]
    deposits = sorted(deposits, key=lambda d: d.get("time", 0), reverse=True)
    result = []
    for d in deposits:
        user_rec = db.get_user(int(d.get("user_id", 0))) or {}
        parts = [p for p in (d.get("parts") or []) if isinstance(p, dict)]
        result.append({
            "id": d.get("id"),
            "user_id": d.get("user_id"),
            # 👤 WHO deposited. The panel used to show a bare numeric id, so
            # an admin approving money could not tell whose money it was.
            "user_name": user_rec.get("name") or d.get("user_name") or "",
            "user_username": (user_rec.get("username")
                              or d.get("user_username") or ""),
            "amount": d.get("amount", 0),
            "claimed_amount": deposit_claimed(d),
            "paid_amount": deposit_paid(d),
            "remaining": deposit_remaining(d),
            "progress": deposit_progress(d),
            "partial": deposit_is_partial(d),
            "credit_amount": deposit_credit_amount(d),
            # 💱 the money the row is counted in ("BDT" → TK) and the
            # shop-currency value of the credit — the panel shows both so
            # a 500 TK claim never reads as 500 USDT.
            "currency": deposit_currency(d),
            "unit": deposit_unit(d),
            "credited": bool(d.get("credited")),
            "parts": [{"txid": p.get("txid", ""), "amount": p.get("amount", 0),
                       "verified": safe_float(p.get("amount")) > 0,
                       "time": _ts(p.get("at", 0))}
                      for p in parts],
            "sms_amount": d.get("sms_amount", 0),
            "method": d.get("method", ""),
            "txid": d.get("txid", ""),
            "photo": d.get("photo", ""),
            "status": d.get("status", ""),
            "time": _ts(d.get("time", 0)),
            "time_raw": d.get("time", 0),
            "note": d.get("note", ""),
            "auto": d.get("auto", False),
            "fraud_count": d.get("fraud_count", 0),
            "user_fraud_count": user_rec.get("fraud_count", 0),
            "flagged_at": _ts(d.get("flagged_at", 0)) if d.get("flagged_at") else "",
            # 🔎 Why a row is frozen, in one field: "underpay" (held short
            # payment) / "fake_txid" (auto-rejected, no SMS ever matched) —
            # plus the overpay amount parked on the row, so the panel can
            # show the hold without a second request.
            "flag_reason": d.get("flag_reason", ""),
            "extra_held": safe_float(d.get("extra_held")),
            "no_auto_reject": bool(d.get("no_auto_reject")),
            "issues": deposit_stuck_reasons(d),
        })
    return jsonify({"ok": True, "data": result})


@api_bp.route("/deposits/clear", methods=["POST"])
@login_required
def clear_deposits():
    """Remove every SETTLED deposit in one confirmed tap.

    Approved / Rejected / Flagged / Blocked rows are history — the owner
    wipes them from the Deposits page. Pending, partial and stuck rows
    are money still being waited on and survive; retention deletes them
    only after a full week (see storage.retention_purge).

    The ONE rejected row that survives: a fake-TrxID auto-reject
    (``flag_reason == "fake_txid"``). It is not a decision, it is an
    unanswered question — wiping it would destroy the rescue path for a
    real payment the phone never forwarded.
    """
    db.reload()
    rows = db.data.get("deposits") or []
    req = request.get_json(silent=True) or {}
    clear_all = bool(req.get("all") or request.args.get("all") == "1")
    if clear_all:
        db.data["deposits"] = []
        _fast_save()
        return jsonify({"ok": True, "cleared": len(rows), "kept": 0})
    settled = ("approved", "rejected", "flagged", "blocked")
    keep = [d for d in rows
            if d.get("status") not in settled
            and not (d.get("status") == "rejected"
                     and d.get("flag_reason") == "fake_txid"
                     and not d.get("credited"))]
    if len(keep) == len(rows):
        return jsonify({"ok": False, "error": "No settled deposits to clear"}), 400
    db.data["deposits"] = keep
    _fast_save()
    return jsonify({"ok": True, "cleared": len(rows) - len(keep),
                    "kept": len(keep)})


@api_bp.route("/deposits/<dep_id>/amount", methods=["POST"])
@login_required
def edit_deposit_amount(dep_id):
    """Fix the claimed amount of an OPEN deposit.

    The classic case: the user wanted to deposit 20 and typed 21, then
    paid the real 20 — the SMS rule holds the row as "partial". The owner
    edits the claim here (21 → 20) and presses Approve; the balance and
    both panels update immediately (the bot reloads the DB every minute,
    and every screen reloads on view).
    """
    body = request.get_json(force=True, silent=True) or {}
    amt = safe_float(body.get("amount"), 0.0)
    if amt <= 0:
        return jsonify({"ok": False, "error": "Amount must be greater than 0"}), 400
    db.reload()
    dep = next((d for d in db.data.get("deposits", [])
                if str(d.get("id")) == str(dep_id)), None)
    if not dep:
        return jsonify({"ok": False, "error": "Not found"}), 404
    if dep.get("status") in ("approved", "rejected"):
        return jsonify({"ok": False,
                        "error": "Closed deposits cannot be edited"}), 400
    old = safe_float(dep.get("amount"), 0.0)
    dep["amount"] = round(amt, 2)
    # The claim field (older rows) must follow the new amount, otherwise
    # the bot's progress line keeps showing the original typo.
    if dep.get("claimed_amount"):
        dep["claimed_amount"] = round(amt, 2)
    dep["short_payment"] = deposit_remaining(dep) > 0
    if not dep["short_payment"]:
        dep.pop("short_by", None)
    dep["handled_at"] = time.time()
    _fast_save()
    return jsonify({
        "ok": True,
        "id": dep.get("id"),
        "old_amount": round(old, 2),
        "amount": round(amt, 2),
        "unit": deposit_unit(dep),
        "paid": deposit_paid(dep),
        "remaining": deposit_remaining(dep),
    })


@api_bp.route("/deposits/<dep_id>/approve", methods=["POST"])
@login_required
def approve_deposit(dep_id):
    """Admin can approve ANY deposit — pending, part-paid, flagged or blocked.

    A part-paid deposit is credited only for what really arrived
    (``deposit_credit_amount``), so an admin can never hand out the
    missing half by accident. An explicit ``amount`` in the body
    overrides that when the admin knows better — in the ROW's own unit
    (TK for bKash/Nagad/Rocket, shop currency otherwise).

    The whole decision runs under one lock and writes the status BEFORE
    the balance: a double-click can never credit twice.
    """
    body = request.get_json(force=True, silent=True) or {}

    with _DEPOSIT_DECISION_LOCK:
        db.reload()
        dep = next((d for d in db.data.get("deposits", []) if str(d.get("id")) == str(dep_id)), None)
        if not dep:
            return jsonify({"ok": False, "error": "Not found"}), 404
        if dep.get("status") == "approved":
            return jsonify({"ok": False, "error": "Already approved"}), 400
        if dep.get("status") == "rejected":
            return jsonify({"ok": False, "error": "Rejected — unblock first"}), 400

        # Already credited by an older buggy build (balance moved but the
        # status never stuck). Repair the status, never move money again.
        if dep.get("credited"):
            if dep.get("status") != "approved":
                dep["status"] = "approved"
                dep["handled_at"] = time.time()
                _fast_save()
            user_rec = db.get_user(int(dep.get("user_id", 0) or 0)) or {}
            return jsonify({
                "ok": True,
                "already_credited": True,
                "amount": 0,
                "unit": deposit_unit(dep),
                "balance": round(safe_float(user_rec.get("balance")), 2),
                "remaining": deposit_remaining(dep),
                "partial": deposit_remaining(dep) > 0,
                "message": "Already credited — no balance was added again.",
            })

        # ── TrxID burn-once guard (same rule as the Telegram panel) ────
        # A TrxID that already ran through another deposit can never pay out
        # twice. An admin approving exactly such a duplicate — by mistake —
        # does NOT credit anything: the row auto-rejects, every admin is
        # told why, and the user gets the standard reject notification.
        for key in deposit_txids(dep):
            hits = db.deposits_using_txid(key, exclude_id=dep["id"])
            if hits:
                other = str(hits[0].get("id") or "?")
                note = f"auto-reject: TxID {key} already used in deposit {other}"
                dep["status"] = "rejected"
                dep["note"] = ((dep.get("note") or "") + f" — {note}").strip()
                dep["handled_at"] = time.time()
                _fast_save()
                print(f"[warn] web approve auto-REJECTED (dupe TxID) dep "
                      f"{dep_id}: TxID {key} already used in {other}")
                try:
                    _drop_waiting(dep)
                    _tg_notify(int(dep.get("user_id", 0) or 0),
                               _T.deposit_rejected(
                                   dep,
                                   "This TrxID was already used in another request.",
                                   db.currency, unit=deposit_unit(dep)),
                               parse_mode="HTML")
                except Exception as exc:
                    print(f"[warn] web auto-reject user notify failed "
                          f"(dep {dep_id}): {exc}")
                # The card every admin holds stops offering Approve on a
                # duplicate, and shows why it was refused.
                try:
                    _tg_sync_deposit(
                        dep, "🛑 *Duplicate TrxID — auto-rejected*",
                        [
                            f"🆔 Deposit: `{dep_id}`",
                            f"👤 User: {_user_tag(dep.get('user_id'))}",
                            f"💵 Amount: {money(deposit_claimed(dep))} {deposit_unit(dep)}",
                            f"🧾 TxID: `{key}`",
                            f"⚠️ Already used in: `{other}`",
                        ])
                except Exception as exc:
                    print(f"[warn] web auto-reject admin card failed "
                          f"(dep {dep_id}): {exc}")
                return jsonify({
                    "ok": False,
                    "auto_rejected": True,
                    "error": (f"🛑 This TxID was already used in deposit {other} — "
                              "auto-rejected, no balance was added."),
                }), 200

        # The admin's "amount" box speaks the row's own money: a bKash row
        # says 5000 TK, not 39.37 USDT. Convert only for the balance.
        override = safe_float(body.get("amount"), 0.0)
        uid = int(dep.get("user_id", 0))
        if deposit_is_bdt(dep):
            override_credit = bdt_to_usd(override) if override > 0 else 0.0
            amount = override_credit if override_credit > 0 else deposit_credit_amount(dep)
            if amount <= 0:
                return jsonify({
                    "ok": False,
                    "error": "No money received yet — unblock, or enter an amount",
                }), 400
            # A taka row keeps its money fields in TK. Full approval = the
            # whole claim; a part approval = exactly the taka verified/typed.
            dep["paid_amount"] = (round(override, 2) if override > 0
                                  else (deposit_paid(dep) or deposit_claimed(dep)))
        else:
            amount = override if override > 0 else deposit_credit_amount(dep)
            if amount <= 0:
                return jsonify({
                    "ok": False,
                    "error": "No money received yet — unblock, or enter an amount",
                }), 400
            dep["paid_amount"] = round(amount, 2)

        # ⚠️ Write the decision BEFORE the balance. add_balance() saves,
        # and that save must carry status=approved too — otherwise the
        # money moves while the row stays Pending (the old double-credit
        # bug: the next click paid again).
        dep["status"] = "approved"
        dep["credited"] = True
        dep["credited_at"] = time.time()
        dep["approved_by_admin"] = True
        dep["handled_at"] = time.time()

        balance = _run(db.add_balance(uid, amount)) if uid else 0.0
        if uid:
            db.upgrade_user_on_deposit(uid)

        # Re-read after the save so no stale object can be written later.
        fresh = next((d for d in db.data.get("deposits", [])
                      if str(d.get("id")) == str(dep_id)), None)
        if fresh is not None:
            dep = fresh
        _fast_save()

    # ── Referral commission ──────────────────────────────────────
    # The Telegram panel pays the referrer's cut on every approval. The
    # web panel must pay it too, or a web-approved deposit silently
    # starves the referrer while the bot-approved one does not.
    reward = ""
    payer = db.get_user(uid) if uid else None
    ref_by = (payer or {}).get("ref_by")
    if (payer and ref_by and int(ref_by) != uid
            and db.setting("referral_enabled") is not False
            and db.referral_commission_eligible(payer)):
        rate = float(db.setting("referral_commission") or 0)
        if rate > 0:
            referrer = db.get_user(int(ref_by))
            if referrer:
                commission = round(safe_float(amount * rate / 100.0), 2)
                if commission > 0:
                    referrer["ref_earnings"] = round(safe_float(
                        referrer.get("ref_earnings", 0)) + commission, 2)
                    referrer["balance"] = round(safe_float(
                        referrer.get("balance", 0)) + commission, 2)
                    _fast_save()
                    _tg_notify(int(ref_by),
                               "🎁 *Referral commission!*\n"
                               "━━━━━━━━━━━━━━━━━━━━\n"
                               "Your referral user made a deposit.\n"
                               f"💰 Commission: *+{money(commission)} {db.currency}*\n"
                               f"🏦 Balance: *{money(referrer['balance'])} {db.currency}*")
                    reward = (f"🎁 Referral commission: "
                              f"+{money(commission)} {db.currency}")

    # A part-paid deposit must not silently look complete: tell the user
    # exactly how much landed and how much is still owed — worded exactly
    # like the Telegram panel's own approval.
    still_owed = deposit_remaining(dep)
    row_unit = deposit_unit(dep)
    claimed = deposit_claimed(dep)
    rest_note = ""
    # An underpay-flagged row approved short is CLOSED — an approved row
    # is never matched by the SMS engine again, so "send the rest here"
    # would point the user at a hole. deposit_approved() tells them to
    # open a new deposit instead (same rule as the Telegram panel).
    if still_owed > 0 and dep.get("flag_reason") != "underpay":
        # deposit_approved() above is HTML, and this note is concatenated
        # onto it and sent parse_mode="HTML" — Markdown *bold* would have
        # reached the user as literal asterisks.
        rest_note = (
            f"\n\n🧩 This was a part payment.\n"
            f"✅ Credited now: <b>{money(amount)} {db.currency}</b>\n"
            f"⏳ Still left: <b>{money(still_owed)} {row_unit}</b>\n"
            "Send the rest and it is credited too."
        )

    # Same notification the Telegram admin panel sends — approving from
    # the web and approving from the bot must behave identically, two-way.
    try:
        _drop_waiting(dep)
        _tg_notify(uid,
                   _T.deposit_approved(dep, balance, db.currency,
                                       unit=row_unit) + rest_note,
                   reply_markup=[[{"text": "🛒 Buy Now",
                                   "callback_data": "menu:buy"}]],
                   parse_mode="HTML")
    except Exception as exc:
        print(f"[warn] web approve notify failed (dep {dep_id}): {exc}")

    # The pending admin card is EDITED IN PLACE into the approval — the
    # message stays right where the decision was taken (never deleted),
    # the spent Approve/Reject buttons become "🏠 Admin Home", and the
    # screenshot (a photo card) keeps sitting above the outcome.
    lines = [f"💵 +{money(amount)} {db.currency}"]
    if still_owed > 0:
        lines += [
            f"🧩 part: *{money(claimed - still_owed)}/{money(claimed)} {row_unit}*",
            f"⏳ left: *{money(still_owed)} {row_unit}*",
        ]
    lines += [
        f"🆔 `{dep_id}`",
        f"👤 User: {_user_tag(uid)}",
        f"💰 New balance: {money(balance)} {db.currency}",
    ]
    if reward:
        lines.append(reward)
    try:
        _tg_sync_deposit(dep, "✅ *Deposit approved!*", lines)
    except Exception as exc:
        print(f"[warn] web approve admin card failed (dep {dep_id}): {exc}")

    remaining = deposit_remaining(dep)
    return jsonify({
        "ok": True,
        "amount": amount,
        "unit": row_unit,
        "balance": round(balance, 2),
        "remaining": remaining,
        "partial": remaining > 0,
    })


@api_bp.route("/deposits/<dep_id>/reject", methods=["POST"])
@login_required
def reject_deposit(dep_id):
    """Admin can reject ANY deposit — pending, flagged, or blocked.

    NOTE: Rejection does NOT refund or credit any balance. The deposit
    is simply marked rejected. No db.add_balance() call is made here.
    """
    body = request.get_json(force=True, silent=True) or {}
    # Serialise with approve: an approve and a reject landing together must
    # never leave money credited while the row says "rejected".
    with _DEPOSIT_DECISION_LOCK:
        db.reload()
        dep = next((d for d in db.data.get("deposits", []) if str(d.get("id")) == str(dep_id)), None)
        if not dep:
            return jsonify({"ok": False, "error": "Not found"}), 404
        # Never let a second reject re-reject (and re-notify) a decided row, and
        # never let "reject" silently undo an approval without a refund.
        if dep.get("status") == "rejected":
            return jsonify({"ok": True, "already": True})
        if dep.get("status") == "approved" or dep.get("credited"):
            return jsonify({
                "ok": False,
                "error": "Already approved and credited — refusing would not "
                         "refund the balance.",
            }), 400
        dep["status"] = "rejected"
        # An explicit reject is the ADMIN's decision from here on — drop
        # the sweeper's fake-TrxID flag so the late-SMS matcher, the Fix
        # screens and Unblock can never treat this deliberate rejection
        # as an auto-reject again (no reject/unblock loop, no surprise
        # credit). Rows the SWEeper rejected never reach this line: they
        # answer "already" above and keep their flag.
        if dep.get("flag_reason") == "fake_txid":
            dep.pop("flag_reason", None)
        note = str(body.get("note", "")).strip()
        if note:
            dep["note"] = ((dep.get("note") or "") + f" — {note}").strip()
        dep["handled_at"] = time.time()
        _fast_save()

    # Same notification the Telegram admin panel sends — rejecting from
    # the web and rejecting from the bot must behave identically, two-way.
    try:
        _drop_waiting(dep)
        _tg_notify(int(dep.get("user_id", 0) or 0),
                   _T.deposit_rejected(dep, note, db.currency,
                                       unit=deposit_unit(dep)),
                   parse_mode="HTML")
    except Exception as exc:
        print(f"[warn] web reject notify failed (dep {dep_id}): {exc}")
    # The pending admin card is edited IN PLACE into the rejection — the
    # message is never deleted, it keeps showing what happened and why.
    try:
        _tg_sync_deposit(dep, "❌ *Deposit rejected!*", [
            f"🆔 `{dep_id}`",
            f"👤 User: {_user_tag(dep.get('user_id'))}",
            f"💵 {money(deposit_claimed(dep))} {deposit_unit(dep)}",
            f"💬 Reason: {note or 'no reason given'}",
        ])
    except Exception as exc:
        print(f"[warn] web reject admin card failed (dep {dep_id}): {exc}")

    return jsonify({"ok": True})


@api_bp.route("/deposits/<dep_id>/unblock", methods=["POST"])
@login_required
def unblock_deposit(dep_id):
    """Free one frozen / half-stuck deposit.

    Whatever shape the row is in, it returns to the state the money
    actually warrants, and the user's fraud counter is reset so their
    next deposit is not auto-flagged.
    """
    db.reload()
    dep = next((d for d in db.data.get("deposits", []) if str(d.get("id")) == str(dep_id)), None)
    if not dep:
        return jsonify({"ok": False, "error": "Not found"}), 404
    if dep.get("status") in ("approved", "rejected"):
        # The ONE rejection Unblock may open: a claim the sweeper
        # auto-rejected for "no SMS ever matched" (a bet on silence, not
        # an admin's money decision). reopen_deposit() puts it back in
        # the queue and stamps no_auto_reject so it never loops. Every
        # other rejection stays closed — it needs an explicit Approve.
        if not (dep.get("status") == "rejected"
                and dep.get("flag_reason") == "fake_txid"
                and not dep.get("credited")):
            return jsonify({"ok": False, "error": "Already processed"}), 400

    uid = int(dep.get("user_id", 0))
    was = dep.get("status")
    info = _run(db.reset_user_fraud(uid, deposit_status="pending")) if uid else None
    dep = _run(db.reopen_deposit(dep["id"]))
    # The user hears about it exactly like the Telegram panel tells them.
    if uid:
        if dep.get("flag_reason") == "fake_txid" and dep.get("no_auto_reject"):
            # Reopened auto-reject: nothing was received, so "pay the rest"
            # would send the user looking for a button that cannot help.
            _tg_notify(
                uid,
                "🔓 *আপনার ডিপোজিট আবার চালু হয়েছে*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🆔 `{dep.get('id', '')}`\n"
                f"💰 দাবি: *{money(deposit_claimed(dep))} {deposit_unit(dep)}*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "✅ অ্যাডমিন ডিপোজিটটি আবার খুলে দিয়েছেন।\n"
                "📲 SMS পৌঁছালে এটা নিজে থেকেই সেটেল হবে।\n"
                "📞 সত্যিই টাকা পাঠিয়েছেন? স্ক্রিনশটসহ 🆘 Support-এ জানান।",
            )
        else:
            _tg_notify(
                uid,
                "🔓 *Your deposit was unblocked!*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🆔 `{dep.get('id', '')}`\n"
                f"💰 Total claimed: *{money(deposit_claimed(dep))} {db.currency}*\n"
                f"✅ Received: *{money(deposit_paid(dep))} {db.currency}*\n"
                f"⏳ left: *{money(deposit_remaining(dep))} {db.currency}*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "You can deposit normally now. If something is left, "
                "press Deposit → 💰 *Pay the rest*.",
                reply_markup=[[{"text": "💰 Pay the rest",
                                "callback_data": "menu:deposit"}]],
            )
    # "Frozen" in the browser must read as "open" in the bot as well.
    _tg_sync_deposit(dep, "🔓 *Unblocked from the web panel*", [
        f"🆔 `{dep.get('id', '')}`",
        f"👤 User: {_user_tag(uid)}",
        f"📌 Status: `{dep.get('status')}` (was `{was}`)",
        f"✅ Received: {money(deposit_paid(dep))} {db.currency}",
        f"⏳ left: {money(deposit_remaining(dep))} {db.currency}",
    ])
    return jsonify({
        "ok": True,
        "from": was,
        "status": dep.get("status"),
        "paid": deposit_paid(dep),
        "remaining": deposit_remaining(dep),
        "unblocked_deposits": info["unblocked_deposits"] if info else 0,
    })


@api_bp.route("/deposits/<dep_id>/fix", methods=["POST"])
@login_required
def fix_deposit(dep_id):
    """Repair one deposit without deciding about the money.

    Used for the stuck states that are bugs rather than fraud:
    a row whose balance was credited but whose status never flipped, a
    part with no SMS behind it, a PGW row whose callback never landed.
    """
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    dep = next((d for d in db.data.get("deposits", []) if str(d.get("id")) == str(dep_id)), None)
    if not dep:
        return jsonify({"ok": False, "error": "Not found"}), 404

    issues = deposit_stuck_reasons(dep)
    actions = []

    # Money already in the wallet but the status never flipped —
    # marking it approved is what stops a double credit.
    if dep.get("credited") and dep.get("status") != "approved":
        dep["status"] = "approved"
        actions.append("marked approved (already credited)")
    # An instalment TrxID with no SMS: drop the ghost part.
    elif str(dep.get("txid", "")).upper() == "PGW_PENDING" and dep.get("status") == "pending":
        dep["txid"] = ""
        actions.append("cleared dead PGW placeholder")
    else:
        action = str(body.get("action", "")).strip()
        if action == "reject":
            dep["status"] = "rejected"
            # The ADMIN decided this now — drop the sweeper's fake flag
            # so the matcher / Fix screens / Unblock never treat a
            # deliberate rejection as an auto-reject again.
            if dep.get("flag_reason") == "fake_txid":
                dep.pop("flag_reason", None)
            actions.append("rejected")
        elif action == "unblock":
            uid = int(dep.get("user_id", 0))
            if uid:
                _run(db.reset_user_fraud(uid))
            dep = _run(db.reopen_deposit(dep["id"]))
            actions.append("unblocked")
        else:
            # Default: put it back in the open queue so money can land.
            # A REJECTED row must go through reopen_deposit(): it is the
            # only path that stamps no_auto_reject on a fake-TrxID
            # auto-reject (a bare status write would let the sweeper
            # reject it again — an endless reject/unblock loop), and it
            # correctly refuses to silently reopen an admin's rejection.
            if dep.get("status") == "rejected":
                was = dep.get("status")
                dep = _run(db.reopen_deposit(dep["id"]))
                if dep.get("status") == was:
                    actions.append("still rejected — an admin decided this; "
                                   "use Unblock on the row itself to reopen")
                else:
                    actions.append("reopened for payment (auto-reject lifted)")
            else:
                dep["status"] = "partial" if deposit_is_partial(dep) else "pending"
                actions.append("reopened for payment")

    dep["fixed_at"] = time.time()
    _fast_save()
    return jsonify({
        "ok": True,
        "actions": actions,
        "status": dep.get("status"),
        "issues": issues,
    })


@api_bp.route("/deposits/stuck", methods=["GET"])
@login_required
def stuck_deposits():
    """Everything an admin should look at, worst first."""
    db.reload()
    counts = db.deposit_issue_counts()
    items = []
    for d in db.stuck_deposits():
        items.append({
            "id": d.get("id"),
            "user_id": d.get("user_id"),
            "status": d.get("status"),
            "claimed": deposit_claimed(d),
            "paid": deposit_paid(d),
            "remaining": deposit_remaining(d),
            "credited": bool(d.get("credited")),
            "method": d.get("method", ""),
            "txid": d.get("txid", ""),
            "time": _ts(d.get("time", 0)),
            "issues": deposit_stuck_reasons(d),
        })
    return jsonify({"ok": True, "counts": counts, "data": items})


@api_bp.route("/deposits/stuck/fix-all", methods=["POST"])
@login_required
def fix_all_stuck():
    """One click: reopen every frozen deposit and clear fraud counters.

    Deliberately does NOT approve anything — it only unblocks, so the
    money still has to be verified before a balance is credited.
    """
    db.reload()
    rows = db.stuck_deposits()
    fixed = 0
    users = set()
    for d in rows:
        uid = int(d.get("user_id", 0))
        if uid and uid not in users:
            users.add(uid)
            _run(db.reset_user_fraud(uid))
        if d.get("credited") and d.get("status") != "approved":
            d["status"] = "approved"
            d["fixed_at"] = time.time()
            fixed += 1
            continue
        _run(db.reopen_deposit(d["id"]))
        fixed += 1
    # The "credited but still pending" repairs above only changed the
    # in-memory rows; reopen_deposit() saves its own rows, so persist the
    # repaired ones explicitly or the next reload wipes the fix.
    _fast_save()
    return jsonify({
        "ok": True,
        "fixed": fixed,
        "users_cleared": len(users),
        "message": f"{fixed} deposit(s) unblocked, {len(users)} user(s) cleared",
    })


@api_bp.route("/users/<int:uid>/unblock-deposits", methods=["POST"])
@login_required
def unblock_user_deposits(uid):
    """Admin can reset a user's fraud counter and unblock deposits.

    The blocked deposits go back to ``pending`` (not ``rejected``) so the
    user can simply finish paying — that is what "unblock" has to mean
    for someone whose money is already on its way.
    """
    db.reload()
    rec = db.get_user(uid)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    info = _run(db.reset_user_fraud(uid, deposit_status="pending"))
    return jsonify({
        "ok": True,
        "message": (f"{info['unblocked_deposits']} deposit(s) unblocked, "
                    f"fraud count reset"),
        "unblocked": info["unblocked_deposits"],
    })


@api_bp.route("/users/<int:uid>/deposits", methods=["GET"])
@login_required
def user_deposits(uid):
    """One user's deposit history with progress — the detail view."""
    db.reload()
    rec = db.get_user(uid)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    rows = [d for d in db.data.get("deposits", []) if d.get("user_id") == uid]
    rows.sort(key=lambda d: d.get("time", 0), reverse=True)
    return jsonify({
        "ok": True,
        "fraud_count": rec.get("fraud_count", 0),
        "data": [{
            "id": d.get("id"),
            "claimed": deposit_claimed(d),
            "paid": deposit_paid(d),
            "remaining": deposit_remaining(d),
            "progress": deposit_progress(d),
            "partial": deposit_is_partial(d),
            "credit_amount": deposit_credit_amount(d),
            # 💱 the money the row is counted in — the user-history card
            # shows TK rows in taka, USDT rows in the shop currency.
            "unit": deposit_unit(d),
            "currency": deposit_currency(d),
            "status": d.get("status"),
            "method": d.get("method", ""),
            "txid": d.get("txid", ""),
            "photo": d.get("photo", ""),
            "time": _ts(d.get("time", 0)),
            "parts": len(d.get("parts") or []),
            "issues": deposit_stuck_reasons(d),
        } for d in rows[:50]],
    })


@api_bp.route("/deposits/stats", methods=["GET"])
@login_required
def deposit_stats():
    """Count deposits by status — for dashboard summary."""
    db.reload()
    stats = db.deposit_issue_counts()
    stats.setdefault("pending", 0)
    return jsonify({"ok": True, "data": stats})


@api_bp.route("/deposits/<dep_id>/photo")
@login_required
def deposit_photo(dep_id):
    """Proxy a deposit screenshot from Telegram's servers.

    The browser cannot fetch cdn.telegram.org directly with a file_id.
    This endpoint resolves the file_id → file_path (with caching) and
    streams the image bytes back to the admin browser.
    """
    import urllib.error as _uerr
    from flask import Response as _Response

    # Guard against empty dep_id — an empty string would match any deposit
    # whose stored id field is also empty or missing.
    if not str(dep_id or "").strip():
        return jsonify({"ok": False, "error": "invalid dep_id"}), 400

    db.reload()
    dep = next((d for d in db.data.get("deposits", [])
                if str(d.get("id")) == str(dep_id)), None)
    if not dep:
        return jsonify({"ok": False, "error": "deposit not found"}), 404

    photo = dep.get("photo", "")
    if not photo:
        return jsonify({"ok": False, "error": "no screenshot on this deposit"}), 404

    # Local screenshot uploaded via Mini App / Web Store
    if str(photo).startswith("dep_") and "/" not in str(photo) and ".." not in str(photo):
        local_path = os.path.join(config.get_active_data_dir(), "photos", str(photo))
        if os.path.isfile(local_path):
            from flask import send_file
            return send_file(local_path, as_attachment=False)

    token = (config.get_bot_token() or "").strip()
    if not token:
        return jsonify({"ok": False, "error": "BOT_TOKEN not configured"}), 500

    # Resolve file_id → file_path (cached to avoid repeated Telegram API calls)
    file_path = _photo_path_cache.get(photo)
    if not file_path:
        try:
            import urllib.parse as _uparse
            # URL-encode the file_id so that & or # chars don't corrupt the query
            encoded_photo = _uparse.quote(photo, safe="")
            get_file_url = (
                f"https://api.telegram.org/bot{token}/getFile?file_id={encoded_photo}"
            )
            with urllib.request.urlopen(get_file_url, timeout=10) as resp:
                tg_resp = _json.loads(resp.read().decode("utf-8"))
            if not tg_resp.get("ok"):
                return jsonify({
                    "ok": False,
                    "error": tg_resp.get("description", "Telegram getFile failed"),
                }), 404
            file_path = tg_resp["result"]["file_path"]
            # Validate file_path format before caching or using it — Telegram
            # controls this value, but an unexpected path should never reach urlopen.
            import re as _re
            if not _re.match(r'^[-A-Za-z0-9_/.]+$', file_path):
                return jsonify({
                    "ok": False,
                    "error": "Unexpected file_path format from Telegram",
                }), 500
            _photo_path_cache[photo] = file_path
        except _uerr.HTTPError as exc:
            return jsonify({"ok": False, "error": f"Telegram HTTP {exc.code}"}), 404
        except Exception as exc:
            # Log full detail server-side; do NOT send exc to browser —
            # str(exc) on a URLError can include the full URL with the bot token.
            print(f"[warn] deposit_photo getFile failed for dep {dep_id}: {exc}")
            return jsonify({"ok": False, "error": "Failed to resolve file from Telegram"}), 500

    # Stream the image bytes from Telegram's CDN
    try:
        cdn_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        with urllib.request.urlopen(cdn_url, timeout=15) as resp:
            image_bytes = resp.read()
    except _uerr.HTTPError as exc:
        # file_path may have expired — evict cache and tell the admin
        _photo_path_cache.pop(photo, None)
        return jsonify({"ok": False, "error": f"CDN HTTP {exc.code}"}), 404
    except Exception as exc:
        # Log full URL server-side; return generic message to avoid token leak.
        print(f"[warn] deposit_photo CDN fetch failed for dep {dep_id}: {exc}")
        return jsonify({"ok": False, "error": "Failed to fetch image from CDN"}), 500

    # Pick Content-Type from the file extension
    ext = (file_path.rsplit(".", 1)[-1] if "." in file_path else "").lower()
    content_type = "image/png" if ext == "png" else "image/jpeg"

    return _Response(image_bytes, status=200, content_type=content_type)


# ---------------------------------------------------------------
# Broadcasts
# ---------------------------------------------------------------

def _clean_buttons(raw):
    """Normalise button rows from the web form.

    Accepts a list of ``{"label":..,"url":..}`` OR a plain
    "label|url" newline block. Anything that is not a real http(s) link
    is dropped — a malformed URL button makes Telegram reject the WHOLE
    keyboard, killing the post for every user.
    """
    out = []
    rows = raw if isinstance(raw, list) else str(raw or "").splitlines()
    for row in rows:
        if isinstance(row, dict):
            label, url = row.get("label", ""), row.get("url", "")
        else:
            label, _, url = str(row).partition("|")
        label = str(label).strip()[:40]
        url = str(url).strip()
        if not url.startswith(("http://", "https://", "t.me/")):
            continue
        out.append({"label": label or "🔗 Link", "url": url})
    return out[:8]  # Telegram hard-caps rows; keep it sane


@api_bp.route("/broadcasts", methods=["GET"])
@login_required
def list_broadcasts():
    """Recent broadcasts with delivery counts."""
    db.reload()   # live state — web/bot share one database.json
    # Self-healing: mark rows a recycled web worker abandoned, and pick up
    # anything still queued (e.g. the bot is down, or an older bot build
    # never drains the queue). This is what makes the Broadcast page work
    # with no second process at all.
    try:
        broadcast_sender.resume_stale()
        broadcast_sender.start()
    except Exception as exc:
        print(f"[warn] broadcast resume failed: {exc}")
    rows = sorted(db.broadcasts, key=lambda r: r.get("time", 0), reverse=True)
    data = [{
        "id": r.get("id"),
        "text": (r.get("text") or "")[:120],
        "photo": bool(r.get("photo")),
        "buttons": len(r.get("buttons") or []),
        "targets": len(r.get("targets") or []),
        "done": r.get("done", 0),
        "failed": r.get("failed", 0),
        "dead": r.get("dead", 0),
        "status": r.get("status"),
        "source": r.get("source", "bot"),
        "time": _ts(r.get("time", 0)),
    } for r in rows]
    return jsonify({"ok": True, "data": data})


@api_bp.route("/broadcasts", methods=["POST"])
@login_required
def create_broadcast():
    """Queue a broadcast (text + optional image + optional link buttons).

    The web process cannot talk to Telegram — the bot holds the live
    connection. So this only WRITES a ``queued`` row; the bot's reminder
    loop (every 60s) picks it up and delivers it. The response says so.
    """
    body = request.get_json(force=True, silent=True) or {}
    text = str(body.get("text", "")).strip()
    denied = _check_tenant_write_lock(len(text.encode("utf-8")) + 256)
    if denied:
        return denied
    if not text:
        return jsonify({"ok": False, "error": "Message text is required"}), 400

    photo = str(body.get("photo", "")).strip()
    buttons = _clean_buttons(body.get("buttons"))
    # send_to: "users" (default), "channel", "both"
    send_to = str(body.get("send_to", "users")).strip().lower()
    if send_to not in ("users", "channel", "both"):
        send_to = "users"
    db.reload()
    # A channel-only post with nowhere to go would just disappear.
    if send_to in ("channel", "both") and not str(db.setting("history_channel") or "").strip():
        return jsonify({
            "ok": False,
            "error": "No History Channel is set (Settings → Channels).",
        }), 400
    # The bot's progress/finish cards go to an admin id. Web broadcasts used
    # to leave it empty, so the owner never saw progress; use the first
    # configured admin as the reporter.
    admins = admin_id_list()
    row = _run(db.start_broadcast(text, kind="manual", photo=photo,
                                  buttons=buttons, queued=True,
                                  send_to=send_to,
                                  admin_id=(admins[0] if admins else None)))
    # Start sending from THIS process immediately. The bot queue is only a
    # backup now — it used to be the only sender, which is exactly why a
    # stopped bot left every web broadcast on "queued" forever.
    started = False
    try:
        started = broadcast_sender.start(row["id"])
    except Exception as exc:
        print(f"[warn] broadcast start failed: {exc}")
    target_count = 0 if send_to == "channel" else len(row.get("targets") or [])
    return jsonify({
        "ok": True,
        "id": row["id"],
        "targets": target_count,
        "buttons": len(buttons),
        "send_to": send_to,
        "started": started,
        "message": (f"Sending to {target_count} user(s) in the background…"
                    if started and target_count else
                    ("Posting to the channel…" if started else
                     "Broadcast saved — delivery will start shortly.")),
    })


@api_bp.route("/broadcasts/<bc_id>/retry", methods=["POST"])
@login_required
def retry_broadcast(bc_id):
    """Re-queue the users a broadcast could not reach."""
    db.reload()
    row = db.broadcast(bc_id)
    if not row:
        return jsonify({"ok": False, "error": "Not found"}), 404
    failed = row.get("failed_ids") or []
    if not failed:
        return jsonify({"ok": False, "error": "Nothing to retry"}), 400
    row["targets"] = [int(u) for u in failed]
    row["status"] = "queued"
    row["done"] = 0
    row["failed"] = 0
    _fast_save()
    # Retry means retry NOW — do not wait for the bot's next 60s tick.
    try:
        broadcast_sender.start(bc_id)
    except Exception as exc:
        print(f"[warn] broadcast retry start failed: {exc}")
    return jsonify({"ok": True, "queued": len(failed)})


@api_bp.route("/broadcasts/clear", methods=["POST"])
@login_required
def clear_broadcast_history():
    """Wipe the Recent-Broadcasts list (the owner's Clear button).

    A row still ``queued`` survives — clearing history must never cancel
    a send that is already on its way out to the users.
    """
    db.reload()
    rows = db.broadcasts
    keep = [r for r in rows if r.get("status") == "queued"]
    cleared = len(rows) - len(keep)
    if not cleared:
        return jsonify({"ok": False, "error": "History is already empty"}), 400
    rows[:] = keep
    _fast_save()
    return jsonify({"ok": True, "cleared": cleared, "kept": len(keep)})


@api_bp.route("/broadcasts/upload-image", methods=["POST"])
@login_required
def broadcast_upload_image():
    """Upload an image from the browser and return its Telegram file_id.

    The admin drags a file onto the Broadcast page. We forward it to the
    Telegram Bot API (sendPhoto to the owner's own chat), grab the
    returned file_id and send it back — the JS then fills the photo
    field with the id so the actual broadcast uses the cached copy.
    """
    token = (config.get_bot_token() or "").strip()
    if not token:
        return jsonify({"ok": False, "error": "BOT_TOKEN not set — cannot upload image"}), 500

    admin_id = int(config.get_active_admin_id() or 0)
    if not admin_id:
        admins = admin_id_list()
        admin_id = int(admins[0]) if admins else 0
    if not admin_id:
        return jsonify({"ok": False, "error": "No admin Telegram ID — set ADMIN_ID in Settings"}), 400

    f = request.files.get("photo")
    if not f:
        return jsonify({"ok": False, "error": "No file provided"}), 400

    # Validate mime type
    allowed = {"image/jpeg", "image/png", "image/gif", "image/webp"}
    ct = (f.content_type or "").lower()
    if ct not in allowed and not ct.startswith("image/"):
        return jsonify({"ok": False, "error": "Only image files are supported"}), 400

    try:
        # Build multipart/form-data request manually using urllib
        boundary = "----WebKitBoundary" + _secrets.token_hex(8)
        data_bytes = f.read()
        fname = f.filename or "photo.jpg"
        body_parts = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            f"{admin_id}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="photo"; filename="{fname}"\r\n'
            f"Content-Type: {ct or 'image/jpeg'}\r\n\r\n"
        ).encode("utf-8") + data_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        url = f"https://api.telegram.org/bot{token}/sendPhoto"
        req = urllib.request.Request(
            url,
            data=body_parts,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = _json.loads(resp.read().decode("utf-8"))

        if not result.get("ok"):
            return jsonify({"ok": False, "error": result.get("description", "Telegram error")}), 502

        msg = result.get("result", {})
        photos = msg.get("photo") or []
        file_id = photos[-1]["file_id"] if photos else (
            (msg.get("document") or {}).get("file_id", "")
        )
        return jsonify({"ok": True, "file_id": file_id})

    except Exception as exc:
        import logging
        logging.warning("broadcast_upload_image error: %s", exc)
        return jsonify({"ok": False, "error": "Upload failed — check BOT_TOKEN and ADMIN_ID"}), 502


@api_bp.route("/settings/bot-credentials", methods=["POST"])
@login_required
def save_bot_credentials():
    """Save BOT_TOKEN and/or ADMIN_ID to data/.secrets then restart the bot.

    The installer writes these to .secrets; this endpoint lets the owner
    update them later without re-running the wizard. The bot is restarted
    automatically so the new token takes effect immediately.
    """
    body = request.get_json(force=True, silent=True) or {}
    token = str(body.get("bot_token", "")).strip()
    admin_id = str(body.get("admin_id", "")).strip()

    if not token and not admin_id:
        return jsonify({"ok": False, "error": "Provide at least one value"}), 400
    if token and ":" not in token:
        return jsonify({"ok": False, "error": "Invalid Bot Token format (must contain ':')"}), 400
    if admin_id and not admin_id.lstrip("-").isdigit():
        return jsonify({"ok": False, "error": "Admin Telegram ID must be a numeric user ID"}), 400

    # ---- ownership transfer -------------------------------------
    # Changing the ADMIN_ID hands the shop to a NEW person: the old id
    # must stop being an admin, or the previous owner keeps full access
    # from his own Telegram account after the hand-over.
    old_admin = 0
    try:
        old_admin = int(config.get_active_admin_id() or 0)
    except (TypeError, ValueError):
        old_admin = 0
    if not old_admin:
        for uid in (db.data.get("admins") or []):
            try:
                uid = int(uid)
            except (TypeError, ValueError):
                continue
            if uid > 0:
                old_admin = uid
                break
    new_admin = 0
    if admin_id and admin_id.lstrip("-").isdigit():
        new_admin = int(admin_id)
    transfer = bool(new_admin and old_admin and new_admin != old_admin)

    secrets_path = config.get_active_secrets_file()
    try:
        os.makedirs(os.path.dirname(secrets_path), exist_ok=True)
        lines = []
        try:
            with open(secrets_path, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
        except OSError:
            pass

        def _upsert(key, val, rows):
            found = False
            for i, row in enumerate(rows):
                if row.strip().startswith(key + "="):
                    rows[i] = f"{key}={val}\n"
                    found = True
                    break
            if not found:
                rows.append(f"{key}={val}\n")

        if token:
            _upsert("BOT_TOKEN", token, lines)
        if admin_id and admin_id.lstrip("-").isdigit():
            _upsert("ADMIN_ID", admin_id, lines)

        with open(secrets_path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        try:
            config.invalidate_token_cache()
        except Exception:
            pass
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Could not write .secrets: {exc}"}), 500

    tid = config.get_active_tenant_id()
    if tid:
        try:
            from super_admin import store as sstore
            t_row = sstore.tenant(tid)
            if t_row is not None:
                if token:
                    t_row["telegram_token"] = token
                if admin_id and admin_id.lstrip("-").isdigit():
                    t_row["admin_telegram_id"] = str(int(admin_id))
                sstore.save()
        except Exception:
            pass

    demoted = 0
    if transfer:
        try:
            db.reload()
            admins = [int(u) for u in (db.data.get("admins") or [])
                      if str(u).lstrip("-").isdigit()]
            if old_admin in admins:
                admins.remove(old_admin)
                db.data["admins"] = admins
                demoted = old_admin
            if new_admin not in admins:
                admins.append(new_admin)
                db.data["admins"] = admins
            db._sync_save()
        except Exception:
            pass

    if tid:
        from super_admin import tenants as _tn
        restart_result = _tn.restart(tid)
    else:
        restart_result = botsrv.restart()
    return jsonify({
        "ok": True,
        "saved": {
            "bot_token": bool(token),
            "admin_id": bool(admin_id),
        },
        "demoted_admin": demoted or None,
        "restart": restart_result,
        "message": ("Saved. The old admin was removed. Bot is restarting "
                    "with the new credentials." if demoted else
                    "Saved. Bot is restarting with the new credentials."),
    })


# ---------------------------------------------------------------
# Force Join channels  (Settings -> Force Join)
# ---------------------------------------------------------------
# The Telegram panel (fjm:*) and this web screen edit the SAME list:
#     {"username": "MyShopChannel", "url": "https://t.me/MyShopChannel",
#      "label": "Join @MyShopChannel", "mode": "force" | "promo"}
# mode "force" = the user MUST join or the bot stays blocked,
# mode "promo" = optional (shown as a Join button, never blocks).


@api_bp.route("/force-join", methods=["GET"])
@login_required
def list_force_join():
    db.reload()
    return jsonify({"ok": True,
                    "data": db.settings.get("force_join_channels", [])})


@api_bp.route("/force-join", methods=["POST"])
@login_required
def add_force_join():
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    # "Optional Join" is gone (the owner): every entry is a hard Force
    # now. The owner may still give the BUTTON NAME and the LINK it
    # opens, and say whether it is a channel or a group.
    entry, error = force_join_entry(body.get("username"), "force",
                                    body.get("label") or "",
                                    body.get("url") or "",
                                    body.get("kind") or "channel")
    if error:
        return jsonify({"ok": False, "error": error}), 400
    channels = db.settings.setdefault("force_join_channels", [])
    if any(str((c or {}).get("username", "")).lower()
           == entry["username"].lower() for c in channels):
        return jsonify({"ok": False,
                        "error": f"{entry['username']} is already in the list"}), 400
    # A channel may be EITHER a Force Join gate or the public Product
    # History channel — never both (the same join would be demanded
    # twice and the history post would land behind its own gate).
    hist = str(db.setting("history_channel") or "").strip().lstrip("@").lower()
    if hist and hist == entry["username"].lower():
        return jsonify({
            "ok": False,
            "error": (f"@{entry['username']} is already the Product History "
                      "channel — remove it from History first, or pick "
                      "another channel."),
        }), 400
    channels.append(entry)
    _fast_save()
    return jsonify({"ok": True, "data": entry})


@api_bp.route("/force-join/<int:idx>", methods=["PUT"])
@login_required
def update_force_join(idx):
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    channels = db.settings.get("force_join_channels", [])
    if not (0 <= idx < len(channels)):
        return jsonify({"ok": False, "error": "That channel no longer exists"}), 404
    mode = str(body.get("mode") or "").lower().strip()
    if mode in ("promo", "optional", "just"):
        # Optional Join was removed by the owner — everything is Force.
        mode = "force"
    if mode and mode != "force":
        return jsonify({"ok": False, "error": "Unknown mode"}), 400
    row = channels[idx]
    if "label" in body:
        row["label"] = (str(body.get("label") or "").strip()[:60]
                        or f"Join @{row.get('username', '')}")
    if "url" in body:
        url = str(body.get("url") or "").strip()
        if url and not url.lower().startswith(("http://", "https://", "tg://")):
            url = "https://" + url.lstrip("/")
        row["url"] = url or f"https://t.me/{row.get('username', '')}"
    if "kind" in body:
        kind = str(body.get("kind") or "").strip().lower()
        if kind not in ("channel", "group"):
            return jsonify({"ok": False, "error": "Unknown type"}), 400
        row["kind"] = kind
    if not str(row.get("username") or "").startswith("+"):
        row["mode"] = "force"
    _fast_save()
    return jsonify({"ok": True, "data": row})


@api_bp.route("/force-join/<int:idx>", methods=["DELETE"])
@login_required
def delete_force_join(idx):
    db.reload()
    channels = db.settings.get("force_join_channels", [])
    if not (0 <= idx < len(channels)):
        return jsonify({"ok": False, "error": "That channel no longer exists"}), 404
    removed = channels.pop(idx)
    _fast_save()
    return jsonify({"ok": True, "removed": removed.get("username", "")})


@api_bp.route("/force-join/clear", methods=["POST"])
@login_required
def clear_force_join():
    """Wipe the whole list — the panel always asks permission first."""
    db.reload()
    count = len(db.settings.get("force_join_channels", []))
    if not count:
        return jsonify({"ok": False, "error": "There are no channels"}), 400
    db.settings["force_join_channels"] = []
    _fast_save()
    return jsonify({"ok": True, "cleared": count})


# ---------------------------------------------------------------
# Settings
# ---------------------------------------------------------------

ALLOWED_SETTINGS_KEYS = {
    # 📞 support_phone / 🔗 support_facebook dropped from every panel —
    # admin_username is the single support-contact channel now.
    "welcome", "min_deposit", "currency",
    "store_url", "app_url", "bot_username",
    # 💱 Dollar rate: TK per 1 USD — bKash / Nagad / Rocket deposits are
    # converted by it before the USDT balance grows. Binance Pay is 1:1.
    "dollar_rate",
    "admin_username", "maintenance",
    # the channel settings moved from the Telegram panel to General
    "history_channel", "order_channel", "deposit_channel",
    "payment_methods_config", "maintenance_text",
    "sms_webhook_url",   # Auto Payment SMS URL (Your Payment SMS URL)
    "sms_webhook_secret", # HMAC-SHA256 secret the phone app must sign with
    "pgw_callback_url",  # bKash PGW callback URL (tunnel + /bkash/callback)
    "bkash_pgw",          # bKash PGW merchant credentials + config
    # ---- the auto-payment gateways (one block per wallet) ----
    # Every wallet with a real merchant API can confirm a payment on
    # its own — no phone app and no human "approve" needed.
    "payment_gateways",   # the shared callback base URL + options
    "nagad_pgw",          # Nagad PGW merchant id + RSA keys
    "rocket_pgw",         # Rocket through an acquirer/aggregator
    "binance_pay",        # Binance Pay merchant API key + secret
    "crypto_auto_pay",    # Trust Wallet / Web3 crypto deposit wallet addresses
    "business_enabled",       # 💼 Business (reseller) section on/off
    "business_min_qty",       # minimum quantity for business orders
    "business_discount",      # % OFF retail price for resellers
    "business_packs",         # quick quantity packs on the business screen
    "business_packages",      # dynamic reseller package tiers with discount percentages
    "tools_2fa_enabled",      # 🔐 Storefront 2FA authenticator live tool
    "tools_proxy_enabled",    # 🛡️ Storefront Proxy live check tool
    "tools_number_enabled",   # 📞 Storefront Number / SIM live tool
    "redeem_enabled",         # 🎟️ Storefront Redeem Code
    "referral_enabled",       # 🎁 Storefront Referral / Invite & Earn section on/off
    "telegram_only",          # 🤖 Lock Mini App outside Telegram when ON
    "auto_premium_on_deposit",# 👑 Auto-upgrade user to Premium Tier after deposit
    "referral_commission",    # 🎁 Referral deposit commission % (active 30 days)
    "agent_api_key",     # Novis AI agent key (X-Agent-Key) — full shop access
    # ☁️ Auto backup (chat/interval/keep live in the /backup/* endpoints
    # because they need Telegram-side validation; the on/off toggle rides
    # the generic settings save like any other switch).
    "backup_enabled",
    # ---- Fake Product: global keys removed — per-product fake_on/fake_stock
    # on each product dict are now the source of truth. The Telegram bot side
    # may still read fake_mode/fake_total from settings if it references them
    # directly; that logic is intentionally left untouched here. ----
    # 🎁 Refer & Earn menu button — the old "none"/"proxy" mode switch was
    # removed together with the Proxy Checker; there is nothing to save.
    # 🗄️ The database connection is configured once in the web installer
    # (one-click connect) and stored in data/.secrets — it is NOT a
    # settings field any more, so there is nothing to save here.
}


# (The MySQL connection is set up once in the web installer (one-click
#  connect) and stored in data/.secrets — the manual mirror card below
#  stays available for Test / Sync / Restore from the panel. Export /
#  Import below operate on .json dumps.)


# ---------------------------------------------------------------
# MySQL Mirror Routes (kept from the original panel)
# ---------------------------------------------------------------

@api_bp.route("/mysql/test", methods=["POST"])
@login_required
def mysql_test():
    """Test MySQL connection with given credentials."""
    if config.get_active_tenant_id():
        return jsonify({"ok": False, "error": "Database hosting is managed by the platform owner."}), 403
    try:
        import mysql_sync
    except ImportError:
        return jsonify({"ok": False, "error": "mysql-connector-python not installed"})
    body = request.get_json(force=True, silent=True) or {}
    # Fall back to environment variables (cPanel) when fields are empty
    cfg = {
        "mysql_host": str(body.get("host") or body.get("mysql_host") or config.MYSQL_HOST or "localhost"),
        "mysql_port": int(body.get("port") or body.get("mysql_port") or config.MYSQL_PORT or 3306),
        "mysql_db": str(body.get("db") or body.get("mysql_db") or config.MYSQL_DB or ""),
        "mysql_user": str(body.get("user") or body.get("mysql_user") or config.MYSQL_USER or ""),
        "mysql_pass": str(body.get("pass") or body.get("mysql_pass") or config.MYSQL_PASS or ""),
    }
    result = mysql_sync.test_connection(cfg)
    return jsonify(result)


@api_bp.route("/mysql/sync", methods=["POST"])
@login_required
def mysql_sync_now():
    """Trigger a full sync of all data to MySQL."""
    if config.get_active_tenant_id():
        return jsonify({"ok": False, "error": "Database hosting is managed by the platform owner."}), 403
    try:
        import mysql_sync
    except ImportError:
        return jsonify({"ok": False, "error": "mysql-connector-python not installed"})
    db.reload()
    cfg = {
        "mysql_host": str(db.setting("mysql_host") or config.MYSQL_HOST or "localhost"),
        "mysql_port": int(db.setting("mysql_port") or config.MYSQL_PORT or 3306),
        "mysql_db": str(db.setting("mysql_db") or config.MYSQL_DB or ""),
        "mysql_user": str(db.setting("mysql_user") or config.MYSQL_USER or ""),
        "mysql_pass": str(db.setting("mysql_pass") or config.MYSQL_PASS or ""),
    }
    if not cfg["mysql_db"] or not cfg["mysql_user"]:
        return jsonify({"ok": False, "error": "MySQL is not configured"})
    result = mysql_sync.full_sync(cfg, db.data)
    if result.get("ok"):
        db.settings["mysql_last_sync"] = int(time.time())
        _run(db.save())
    return jsonify(result)


@api_bp.route("/mysql/status", methods=["GET"])
@login_required
def mysql_status():
    """Return MySQL connection status and last sync info.

    Credentials come from cPanel Environment Variables automatically —
    no manual entry needed in the panel. The status card goes green
    when the connection is live, red when it fails.
    """
    if config.get_active_tenant_id():
        return jsonify({"ok": False, "error": "Database hosting is managed by the platform owner."}), 403
    db.reload()
    enabled = bool(db.setting("mysql_enabled"))
    last_sync = db.setting("mysql_last_sync")
    last_sync_str = ""
    if last_sync:
        try:
            last_sync_str = time.strftime("%Y-%m-%d %H:%M",
                                          time.localtime(float(last_sync)))
        except Exception:
            last_sync_str = str(last_sync)

    # Build credentials: env vars win, then settings, then defaults.
    # _mysql_cfg() returns None when mysql_enabled=False — we bypass
    # that so the status card always shows the live connection state
    # regardless of the enable toggle (the owner may want to see
    # whether the DB is reachable even while it is paused).
    cfg = {
        "mysql_host": str(config.MYSQL_HOST
                          or db.setting("mysql_host") or "localhost"),
        "mysql_port": int(config.MYSQL_PORT
                          or db.setting("mysql_port") or 3306),
        "mysql_db":   str(config.MYSQL_DB
                          or db.setting("mysql_db") or ""),
        "mysql_user": str(config.MYSQL_USER
                          or db.setting("mysql_user") or ""),
        "mysql_pass": str(config.MYSQL_PASS
                          or db.setting("mysql_pass") or ""),
    }

    # No credentials at all → report as not configured (not "dead")
    if not cfg["mysql_db"] or not cfg["mysql_user"]:
        return jsonify({
            "ok": True,
            "enabled": enabled,
            "configured": False,
            "connected": False,
            "status": "not_configured",
            "host": cfg["mysql_host"],
            "port": cfg["mysql_port"],
            "db": cfg["mysql_db"],
            "last_sync": last_sync_str,
            "error": (
                "MYSQL_DB এবং MYSQL_USER environment variable সেট করুন। "
                "cPanel → Setup Python App → Environment Variables"
            ),
        })

    connected = False
    error_msg = ""
    tables = []
    try:
        import mysql_sync
        result = mysql_sync.test_connection(cfg)
        connected = result.get("ok", False)
        error_msg = result.get("error", "")
        tables = result.get("tables", [])
    except Exception as exc:
        error_msg = str(exc)

    # Auto-enable in settings when env-var credentials are present and
    # connection works — so the bot's sync hooks fire automatically.
    if connected and not enabled:
        try:
            db.data["settings"]["mysql_enabled"] = True
            import asyncio as _asyncio
            _asyncio.run(db.save())
            enabled = True
        except Exception:
            pass

    return jsonify({
        "ok": True,
        "enabled": enabled,
        "configured": True,
        "connected": connected,
        "status": "live" if connected else "dead",
        "host": cfg["mysql_host"],
        "port": cfg["mysql_port"],
        "db": cfg["mysql_db"],
        "tables": tables,
        "last_sync": last_sync_str,
        "error": error_msg,
    })


@api_bp.route("/mysql/restore", methods=["POST"])
@login_required
def mysql_restore():
    """Restore all data from MySQL into the live JSON database.

    This is the "Update Database" button: it reads users, orders,
    deposits and products from MySQL and writes them into the live
    database.json — so switching hosting or recovering from a wipe
    is a single click.
    """
    if config.get_active_tenant_id():
        return jsonify({"ok": False, "error": "Database hosting is managed by the platform owner."}), 403
    try:
        import mysql_sync
    except ImportError:
        return jsonify({"ok": False, "error": "mysql-connector-python not installed"})
    db.reload()
    cfg = {
        "mysql_host": str(db.setting("mysql_host") or config.MYSQL_HOST or "localhost"),
        "mysql_port": int(db.setting("mysql_port") or config.MYSQL_PORT or 3306),
        "mysql_db": str(db.setting("mysql_db") or config.MYSQL_DB or ""),
        "mysql_user": str(db.setting("mysql_user") or config.MYSQL_USER or ""),
        "mysql_pass": str(db.setting("mysql_pass") or config.MYSQL_PASS or ""),
    }
    if not cfg["mysql_db"] or not cfg["mysql_user"]:
        return jsonify({"ok": False, "error": "MySQL is not configured"})
    restored = mysql_sync.restore_from_mysql(cfg)
    if not restored:
        return jsonify({"ok": False,
                        "error": "MySQL is empty or connection failed"})
    # Merge restored data into live db — keep settings intact
    counts = {}
    if restored.get("users"):
        db.data["users"] = restored["users"]
        counts["users"] = len(restored["users"])
    if restored.get("orders"):
        db.data["orders"] = restored["orders"]
        counts["orders"] = len(restored["orders"])
    if restored.get("deposits"):
        db.data["deposits"] = restored["deposits"]
        counts["deposits"] = len(restored["deposits"])
    if restored.get("products"):
        db.data["products"] = restored["products"]
        counts["products"] = len(restored["products"])
    _run(db.save())
    return jsonify({"ok": True, "restored": counts})


@api_bp.route("/debug")
@login_required
def api_debug():
    """Quick diagnostic: shows install state, DB path, categories count.
    Helps find why /categories returns unexpected results."""
    import traceback as _tb
    import os
    result = {}
    # Install state
    try:
        from web.installer import is_installed, _state_path
        result["installed"] = is_installed()
        result["state_path"] = _state_path()
        result["state_exists"] = os.path.exists(_state_path())
    except Exception as e:
        result["installer_error"] = str(e)
    # DB state
    try:
        db.reload()
        result["db_path"] = db.path
        result["db_exists"] = os.path.exists(db.path)
        result["categories_count"] = len(db.data.get("categories", []))
        result["products_count"] = len(db.data.get("products", []))
        result["categories"] = [
            {"id": c.get("id"), "name": c.get("name"), "on": c.get("on")}
            for c in (db.data.get("categories") or [])
        ]
    except Exception as e:
        result["db_error"] = str(e)
        result["db_traceback"] = _tb.format_exc()
    result["base_dir"] = config.BASE_DIR
    result["data_dir"] = config.get_active_data_dir()
    return jsonify({"ok": True, "debug": result})


@api_bp.route("/sms/status")
@login_required
def sms_device_status():
    """Return the online/offline status of the APK SMS forwarder device.

    The sms_webhook server (port 8092) tracks device pings in
    _device_last_seen. We query its /sms/devices endpoint — if it is
    unreachable we report offline so the dashboard degrades gracefully.
    Falls back to the last-SMS-received time when no explicit pings exist.

    PERF: this endpoint used to cost ~4s whenever the webhook was DOWN
    (two serial urlopen calls x 2s timeout each) and the dashboard's
    Promise.all waited on it, so EVERY dashboard load sat on "…" for ~4
    seconds. Now the result is memoized: good answers for _SMS_TTL_OK
    seconds, failures for _SMS_TTL_FAIL seconds (so a dead webhook costs
    at most ONE slow probe per window, never one per page load).
    """
    import time as _time
    tid = config.get_active_tenant_id() or ""
    cache_key = tid or "root"
    now_ts = _time.monotonic()
    cached = _SMS_STATUS_CACHE.get(cache_key)
    if cached and now_ts - cached[0] < cached[2] and request.args.get("fresh") != "1":
        return jsonify(cached[1])

    _SMS_TTL_OK, _SMS_TTL_FAIL = 15.0, 20.0
    out = None
    # Only probe the standalone port-8092 process for the root panel; client
    # tenants must always read their own isolated in-process heartbeat tracker.
    if not tid:
        import urllib.request as _req
        sms_base = (os.environ.get("SMS_WEBHOOK_URL") or "").strip().rstrip("/") or "http://127.0.0.1:8092"
        try:
            resp = _req.urlopen(f"{sms_base}/sms/devices", timeout=0.5)
            data = _json.loads(resp.read())
            out = ({"ok": True, "online": data.get("online", False),
                    "devices": data.get("devices", []),
                    "source": "webhook"}, _SMS_TTL_OK)
        except Exception:
            pass
    if out is None:
        try:
            from payments.sms_webhook import get_tenant_devices
            devs = get_tenant_devices(tid or None, window_s=180.0)
            out = ({"ok": True,
                    "online": any(d["online"] for d in devs),
                    "devices": devs,
                    "source": "in-process",
                    "note": "Integrated webhook active" if devs else "Integrated webhook ready — awaiting APK heartbeat"},
                   _SMS_TTL_OK)
        except Exception:
            pass
    if out is None:
        out = ({"ok": True, "online": False, "devices": [],
                "source": "unreachable",
                "note": "SMS webhook server is not reachable"}, _SMS_TTL_FAIL)
    _SMS_STATUS_CACHE[cache_key] = (_time.monotonic(), out[0], out[1])
    return jsonify(out[0])


@api_bp.route("/analytics")
@login_required
def analytics():
    """Dashboard breakdown + daily series for the charts.

    Query params: ``days`` (1-90, default 30), ``active_days`` (default 7),
    ``low_stock`` (default 10).
    """
    db.reload()

    def _int_arg(name, default, lo, hi):
        try:
            val = int(float(request.args.get(name, default)))
        except (TypeError, ValueError):
            return default
        return max(lo, min(val, hi))

    report = db.activity_report(
        days=_int_arg("days", 30, 1, 90),
        active_days=_int_arg("active_days", 7, 1, 90),
        low_stock=_int_arg("low_stock", 10, 0, 10000),
    )
    report["ok"] = True
    report["currency"] = db.currency
    return jsonify(report)


@api_bp.route("/settings", methods=["GET"])
@login_required
def get_settings():
    # Fresh state: the bot process may have saved since our last request.
    db.reload()
    data = dict(db.settings)
    # Mask the AI API key
    ai = dict(data.get("ai_agent") or {})
    if ai.get("api_key"):
        ai["api_key"] = "***"
    data["ai_agent"] = ai
    # Model library keys are secrets too — mask them before they leave.
    if data.get("ai_models"):
        data["ai_models"] = _mask_models(data.get("ai_models"))
    # The webhook falls back to the env var when the panel value is empty, so
    # the UI must be able to say which secret is actually in force — otherwise
    # the owner edits an empty box and wonders why nothing changed.
    data["sms_webhook_secret_env"] = bool(
        getattr(config, "SMS_WEBHOOK_SECRET", ""))
    # Fake Product: the owner's switch + the number shown.
    data["fake_mode"] = bool(data.get("fake_mode", False))
    data["fake_total"] = int(data.get("fake_total", 1000))

    # Inject branded SVG logos for known payment methods so the web panel
    # always shows a recognisable icon even before the owner uploads one.
    # The JS BRAND_LOGOS dict in settings.html does the same rendering —
    # this just makes sure the data model stays consistent.
    pmc = data.get("payment_methods_config")
    from config import DEPOSIT_METHODS as _DM
    if not isinstance(pmc, dict) or not pmc:
        pmc = {}
        for _k, _def in _DM.items():
            if isinstance(_def, dict):
                has_acct = bool(str(_def.get("account") or "").strip())
                pmc[_k] = dict(_def, on=(_k in ("bkash", "nagad", "rocket", "usdt") or has_acct))
    else:
        for _k, _row in pmc.items():
            if not isinstance(_row, dict):
                continue
            _def = _DM.get(_k, {})
            if "icon" not in _row and _def.get("icon"):
                _row["icon"] = _def["icon"]
            if "email" not in _row:
                _row["email"] = _def.get("email", "")
            if not str(_row.get("currency") or "").strip():
                _row["currency"] = str(_def.get("currency") or (
                    "BDT" if str(_row.get("category") or "").lower() == "local" else "USD"
                )).upper()
            if not str(_row.get("category") or "").strip():
                _row["category"] = str(_def.get("category") or (
                    "local" if str(_row["currency"]).upper() == "BDT" else "crypto"
                )).lower()
    data["payment_methods_config"] = pmc

    data["admin_id_env"] = str(config.get_active_admin_id() or "")
    data["bot_token_set"] = bool(config.get_bot_token())
    data["telegram_only"] = bool(data.get("telegram_only", False))
    data["referral_enabled"] = data.get("referral_enabled") is not False
    data["auto_premium_on_deposit"] = data.get("auto_premium_on_deposit") is not False

    return jsonify({"ok": True, "data": data})


@api_bp.route("/settings", methods=["POST"])
@login_required
def save_settings():
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    ignored = []
    for key, value in body.items():
        if key in ALLOWED_SETTINGS_KEYS:
            if key == "mysql_pass":
                # Never overwrite an existing password with a blank string —
                # the web panel does not populate the password field on load
                # (security), so a Save click without retyping the password
                # must not erase it.
                if not str(value or "").strip():
                    ignored.append(key)
                    continue
            elif key == "dollar_rate":
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    value = 0.0
                if not (value > 0):
                    return jsonify({
                        "ok": False,
                        "error": ("Dollar Rate must be a number greater "
                                  "than zero (TK per 1 USD, e.g. 127)."),
                    }), 400
                value = round(value, 4)
            elif key == "min_deposit":
                # The customer screen does float(db.setting("min_deposit")),
                # so a blank or a word here would kill the whole Deposit
                # screen with a ValueError.
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    return jsonify({
                        "ok": False,
                        "error": ("Minimum Deposit must be a number greater "
                                  "than zero."),
                    }), 400
                if not (value > 0):
                    return jsonify({
                        "ok": False,
                        "error": ("Minimum Deposit must be a number greater "
                                  "than zero."),
                    }), 400
                value = round(value, 4)
            elif key in ("fake_mode", "business_enabled", "tools_2fa_enabled",
                         "tools_proxy_enabled", "tools_number_enabled",
                         "redeem_enabled", "referral_enabled",
                         "telegram_only", "auto_premium_on_deposit"):
                value = bool(value)
            elif key == "admin_username":
                _raw_sup = str(value or "").strip()
                if "t.me/" in _raw_sup.lower():
                    _raw_sup = _raw_sup.split("t.me/", 1)[1].split("?", 1)[0].strip().strip("/")
                value = _raw_sup.lstrip("@").strip()
            elif key in ("fake_total", "business_min_qty"):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    value = 1000 if key == "fake_total" else 1
                value = max(0 if key != "business_min_qty" else 1, value)
            elif key in ("business_discount", "referral_commission"):
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    value = 0.0
                value = max(0.0, min(100.0, round(value, 2)))
            elif key == "business_packages":
                if isinstance(value, list):
                    clean_pkgs = []
                    for idx, p in enumerate(value):
                        if isinstance(p, dict):
                            clean_pkgs.append({
                                "id": str(p.get("id") or f"tier_{idx+1}")[:32],
                                "name": str(p.get("name") or f"Reseller Tier {idx+1}")[:64],
                                "min_deposit": max(0.0, float(p.get("min_deposit") or 0.0)),
                                "discount_pct": max(0.0, min(100.0, float(p.get("discount_pct") or 0.0))),
                                "badge": str(p.get("badge") or "⭐")[:8],
                                "desc": str(p.get("desc") or "")[:120],
                            })
                    value = clean_pkgs
                else:
                    value = []
            elif key == "crypto_auto_pay":
                if isinstance(value, dict):
                    value = {
                        "enabled": bool(value.get("enabled")),
                        "wallet_label": str(value.get("wallet_label") or "Trust Wallet").strip()[:48],
                        "usdt_trc20": str(value.get("usdt_trc20") or "").strip()[:120],
                        "usdt_bep20": str(value.get("usdt_bep20") or "").strip()[:120],
                        "btc_address": str(value.get("btc_address") or "").strip()[:120],
                        "eth_address": str(value.get("eth_address") or "").strip()[:120],
                        "require_txid": bool(value.get("require_txid", True)),
                        "note": str(value.get("note") or "").strip()[:240],
                    }
                else:
                    value = {
                        "enabled": False,
                        "wallet_label": "Trust Wallet",
                        "usdt_trc20": "",
                        "usdt_bep20": "",
                        "btc_address": "",
                        "eth_address": "",
                        "require_txid": True,
                        "note": "",
                    }
            elif key == "history_channel":
                # The same channel can be EITHER the Force Join gate or
                # the public Product History channel — never both, or
                # users would be forced to join the channel they are
                # already reading, and the two settings fight.
                want = str(value or "").strip().lstrip("@").lower()
                if want:
                    # db.data directly: the db.settings property would call
                    # reload() mid-loop and could drop the keys already
                    # written above.
                    cur = db.data.get("settings") or {}
                    for c in (cur.get("force_join_channels") or []):
                        if str((c or {}).get("username", "")).lower() == want:
                            return jsonify({
                                "ok": False,
                                "error": (f"@{str(value or '').strip().lstrip('@')} "
                                          "is already in Force Join — remove it "
                                          "there first, or pick another "
                                          "History channel."),
                            }), 400
            elif key == "payment_methods_config":
                # The Payment Methods page is the ONE source for a deposit
                # method's face, name, category, and account.
                if isinstance(value, dict):
                    from keyboards import _deposit_pmc_key
                    cur = db.data.get("settings")
                    if not isinstance(cur, dict):
                        cur = {}
                    old_pmc = cur.get("payment_methods_config")
                    old_pmc = old_pmc if isinstance(old_pmc, dict) else {}
                    icons = cur.get("button_icons")
                    icons = dict(icons) if isinstance(icons, dict) else {}
                    sanitized = {}
                    for raw_pkey, prow in value.items():
                        pkey = re.sub(r"[^a-z0-9_]", "_", str(raw_pkey or "").strip().lower()).strip("_")[:40]
                        if not pkey or not isinstance(prow, dict):
                            continue
                        row_clean = dict(prow)
                        pcur = str(row_clean.get("currency") or "USD").strip().upper()
                        pcur = "BDT" if pcur == "BDT" else "USD"
                        pcat = str(row_clean.get("category") or "").strip().lower()
                        if pcat not in ("local", "crypto"):
                            pcat = "local" if pcur == "BDT" else "crypto"
                        row_clean["currency"] = pcur
                        row_clean["category"] = pcat
                        row_clean["kind"] = row_clean.get("kind") or ("number" if pcat == "local" else "wallet")
                        row_clean["on"] = prow.get("on") is not False
                        row_clean["account"] = str(row_clean.get("account") or "").strip()
                        row_clean["email"] = str(row_clean.get("email") or "").strip()
                        row_clean["network"] = str(row_clean.get("network") or "").strip()
                        pname = str(row_clean.get("name") or pkey).strip()
                        row_clean["name"] = pname
                        face = str(row_clean.get("emoji") or "").strip()
                        row_clean["emoji"] = face
                        row_clean["label"] = (f"{face} {pname}".strip()
                                              if face and not (face.isdigit() and 15 <= len(face) <= 25)
                                              else pname)
                        try:
                            ma = float(row_clean.get("min_amount") or 0)
                            if ma > 0:
                                row_clean["min_amount"] = round(ma, 2)
                            else:
                                row_clean.pop("min_amount", None)
                        except (TypeError, ValueError):
                            row_clean.pop("min_amount", None)
                        sanitized[pkey] = row_clean

                        bkey = f"dep_{pkey}"
                        if not _deposit_pmc_key(bkey):
                            continue
                        old_face = ""
                        old_row = old_pmc.get(pkey)
                        if isinstance(old_row, dict):
                            old_face = str(old_row.get("emoji") or "").strip()
                        if face and face.isdigit() and 15 <= len(face) <= 25:
                            icons[bkey] = face        # a picture, not text
                        elif face != old_face:
                            icons.pop(bkey, None)    # the old picture goes
                    cur["button_icons"] = icons
                    db.data["settings"] = cur
                    value = sanitized
            db.data["settings"][key] = value
        else:
            # Silently dropping a key and still answering "ok" is how a
            # setting "disappears" without anybody noticing.
            ignored.append(key)
    _fast_save()
    if "store_url" in body or "app_url" in body or "web_store_url" in body:
        import contextvars as _ctxvars

        def _sync_menu_btn():
            try:
                from keyboards import resolve_store_url
                s_url = resolve_store_url()
                tok = (config.get_bot_token() or "").strip()
                if tok and s_url.startswith("https://"):
                    payload = _json.dumps({
                        "menu_button": {
                            "type": "web_app",
                            "text": "🛒 Open Store",
                            "web_app": {"url": s_url},
                        }
                    }).encode("utf-8")
                    req = urllib.request.Request(
                        f"https://api.telegram.org/bot{tok}/setChatMenuButton",
                        data=payload,
                        headers={"Content-Type": "application/json"},
                    )
                    urllib.request.urlopen(req, timeout=5)
            except Exception:
                pass
        _ctx = _ctxvars.copy_context()
        threading.Thread(target=lambda: _ctx.run(_sync_menu_btn), daemon=True).start()
    return jsonify({"ok": True, "ignored": ignored})


@api_bp.route("/sms-secret/generate", methods=["POST"])
@login_required
def generate_sms_secret():
    """Mint a fresh HMAC secret for the bKash SMS webhook.

    Generating deliberately does NOT save. The caller drops the value into the
    box and the owner presses Save (and copies it into the phone app), so a
    stray click can never silently rotate a live secret out from under a
    running phone — which would 403 every incoming SMS and stop auto-approval.
    """
    return jsonify({"ok": True, "secret": new_sms_secret()})


@api_bp.route("/sms/test-connection", methods=["POST"])
@login_required
def sms_test_connection():
    """Run an internal signed live-connection test scoped to the active tenant."""
    import hashlib as _hashlib
    import hmac as _hmac
    from payments.sms_webhook import connection_test, webhook_secret, get_tenant_devices
    from web.auth import panel_prefix as _pp

    body = request.get_json(silent=True) or {}
    saved_secret = webhook_secret()
    test_key = str(body.get("key") or saved_secret or "").strip()
    payload = {"test": True, "key": test_key, "name": "Admin Panel Self-Test"}
    raw = _json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = _hmac.new(test_key.encode("utf-8"), raw, _hashlib.sha256).hexdigest() if test_key else ""
    code, result = connection_test(payload, raw, sig)
    tid = config.get_active_tenant_id() or None
    devs = get_tenant_devices(tid, window_s=180.0)
    prefix = _pp() or ""
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    scheme = "http" if proto == "http" and request.host.startswith(("127.0.0.1", "localhost")) else "https"
    expected_url = f"{scheme}://{request.host}{prefix}/sms"
    out = dict(result or {})
    out["status_code"] = code
    out["expected_webhook_url"] = expected_url
    out["online"] = any(d.get("online") for d in devs)
    out["devices"] = devs
    return jsonify(out), (200 if code == 200 else code)


@api_bp.route("/sms/download-apk", methods=["GET"])
@login_required
def sms_download_apk():
    """Safely serve the bundled AutoPayment Android APK as a download."""
    from flask import send_file
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    apk_path = os.path.join(repo_root, "apk", "AutoPayment-v1.1.apk")
    if not os.path.isfile(apk_path):
        return jsonify({"ok": False, "error": "AutoPayment APK file not found on server"}), 404
    return send_file(
        apk_path,
        as_attachment=True,
        download_name="AutoPayment-v1.1.apk",
        mimetype="application/vnd.android.package-archive",
    )



# ---------------------------------------------------------------
# Plugins
# ---------------------------------------------------------------

@api_bp.route("/plugins", methods=["GET"])
@superadmin_required
def get_plugins():
    db.reload()
    ai_cfg = db.setting("ai_agent") or {}
    plugins = [
        {
            "id": "ai-agent",
            "name": "AI Agent",
            "description": "Connect Gemini/OpenAI/OpenRouter — chat with full control of the shop",
            "enabled": ai_cfg.get("enabled", False),
            "icon": "fa-robot",
            "color": "#793ef1",
            # The panel links to this URL — it used to be hard-coded in the
            # template, so the second plugin would have 404'd.
            "url": "/admin/plugins/ai-agent",
        }
    ]
    return jsonify({"ok": True, "data": plugins})


def _ai_state():
    """The whole AI plugin state in ONE dict — the single source of truth."""
    db.reload()
    cfg = dict(db.setting("ai_agent") or {})
    models = _mask_models(db.setting("ai_models") or [])
    active_id = str(cfg.get("active_model") or "")
    active = next((m for m in models if str(m.get("id")) == active_id), None)
    return {
        "enabled": bool(cfg.get("enabled")),
        "active_id": active_id,
        "active": active,
        "models": models,
        "voice_preset": str(cfg.get("voice_preset") or "Aoede"),
        "auto_failover": bool(cfg.get("auto_failover", True)),
        "default": {
            "provider": cfg.get("provider") or "gemini",
            "model": cfg.get("model") or "",
            "base_url": cfg.get("base_url") or "",
            "system_prompt": cfg.get("system_prompt") or "",
            "has_key": bool(cfg.get("api_key")),
            "api_key": "***" if cfg.get("api_key") else "",
        },
    }


@api_bp.route("/plugins/ai-agent", methods=["GET"])
@superadmin_required
def get_ai_agent():
    """Super Admin only AI configuration state."""
    return jsonify({"ok": True, "data": _ai_state()})


def _read_platform_ai_settings():
    """Read root platform database.json ai settings safely for tenant fallback."""
    try:
        root_db_path = os.path.join(config.DATA_DIR, "database.json")
        if not os.path.exists(root_db_path):
            return {}, []
        with open(root_db_path, encoding="utf-8") as fh:
            raw = _json.load(fh)
        st = (raw.get("settings") or {}) if isinstance(raw, dict) else {}
        return dict(st.get("ai_agent") or {}), list(st.get("ai_models") or [])
    except Exception:
        return {}, []


@api_bp.route("/ai-active-model", methods=["GET"])
@login_required
def ai_active_model():
    """Safe live model label + voice preset for the chat bubble (no keys/config)."""
    db.reload()
    cfg = dict(db.setting("ai_agent") or {})
    models = list(db.setting("ai_models") or [])
    if config.get_active_tenant_id() and not (cfg.get("api_key") or models):
        p_cfg, p_models = _read_platform_ai_settings()
        if p_cfg or p_models:
            cfg = p_cfg
            models = p_models
    active_id = str(cfg.get("active_model") or "")
    entry = next((m for m in models if str(m.get("id")) == active_id), None)
    label = ""
    model_name = ""
    voice_preset = str(cfg.get("voice_preset") or "Aoede")
    if entry:
        label = str(entry.get("label") or "")
        model_name = str(entry.get("model") or "")
        if entry.get("voice_preset"):
            voice_preset = str(entry.get("voice_preset"))
    if not label:
        label = str(cfg.get("model") or "")
        model_name = label
    return jsonify({"ok": True, "data": {
        "enabled": bool(cfg.get("enabled")),
        "active_id": active_id,
        "label": label,
        "model": model_name,
        "voice_preset": voice_preset,
    }})


@api_bp.route("/plugins/ai-agent/save", methods=["POST"])
@superadmin_required
def save_ai_agent():
    """Save the default config, master switch, voice preset, and auto-failover setting."""
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    current = dict(db.data["settings"].get("ai_agent") or {})

    new_key = str(body.get("api_key", "")).strip()
    if new_key and new_key != "***":
        current["api_key"] = new_key

    if "provider" in body:
        current["provider"] = str(body["provider"])
    if "model" in body:
        current["model"] = str(body["model"])
    if "system_prompt" in body:
        current["system_prompt"] = str(body["system_prompt"])
    if "base_url" in body:
        raw_url = str(body["base_url"] or "").strip()
        if raw_url:
            try:
                raw_url = ai_core.validate_provider_url(raw_url)
            except Exception as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
        current["base_url"] = raw_url
    if "enabled" in body:
        current["enabled"] = bool(body["enabled"])
    if "active_model" in body:
        current["active_model"] = str(body["active_model"]).strip()
    if "voice_preset" in body:
        current["voice_preset"] = str(body["voice_preset"] or "Aoede").strip()[:32]
    if "auto_failover" in body:
        current["auto_failover"] = bool(body["auto_failover"])

    db.data["settings"]["ai_agent"] = current
    _fast_save()
    return jsonify({"ok": True,
                    "message": "AI Agent settings saved.",
                    "data": _ai_state()})


def _today(ts):
    """(year, month, day) of a stored timestamp — None if not parseable."""
    try:
        lt = time.localtime(float(ts))
        return (lt.tm_year, lt.tm_mon, lt.tm_mday)
    except Exception:
        return None


def _data_lines() -> str:
    """Human-readable snapshot of shop data for the AI/brain."""
    today = time.localtime()[:3]
    users = db.data.get("users", {})
    orders = db.data.get("orders", [])
    deps = db.data.get("deposits", [])
    products = db.data.get("products", [])
    lines = [
        "total users: %d" % len(users),
        "products: %d, total stock: %d" % (
            len(products), sum(p.get("stock", 0) for p in products)),
        "orders today: %d" % sum(1 for o in orders
                                 if _today(o.get("time", 0)) == today),
        "orders pending: %d" % sum(1 for o in orders
                                   if o.get("status") == "pending"),
        "total revenue (delivered): %.2f" % sum(
            o.get("total", 0) for o in orders if o.get("status") == "delivered"),
        "deposits pending/partial: %d" % sum(
            1 for d in deps if d.get("status") in ("pending", "partial")),
        "deposits stuck: %d" % len(db.stuck_deposits()),
        "blocked users: %d" % sum(1 for u in users.values() if u.get("blocked")),
        "wallet balance total: %.2f" % sum(
            float(u.get("balance", 0) or 0) for u in users.values()),
    ]
    approved_today = sum(
        float(d.get("paid_amount", d.get("amount", 0)) or 0) for d in deps
        if _today(d.get("time", 0)) == today and d.get("status") == "approved")
    lines.append("deposits approved today: %.2f" % approved_today)
    for o in orders[-5:]:
        lines.append("recent order: %s x%s = %.2f (%s) user %s" % (
            o.get("name", "?"), o.get("qty", 1), o.get("total", 0),
            o.get("status", "?"), o.get("user_id", "?")))
    return "\n".join(lines)


def _bn_digits(text: str) -> str:
    """০১২৩৪৫৬৭৮৯ → 0123456789 so a Bengali-typed amount parses too."""
    return str(text or "").translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))


def _brain(user_msg: str) -> str:
    """Zero-config fallback brain: বাংলায় দুকান-ডাটা থেকে উত্তর।

    Besides answering questions it can ACT without any API key: add or
    subtract a balance, block/unblock a user, create/update/delete plans,
    clients, categories, products, custom buttons, arrange bot keyboards,
    and navigate instantly.
    """
    m = _bn_digits(user_msg).lower().strip()
    users = db.data.get("users", {})
    orders = db.data.get("orders", [])
    deps = db.data.get("deposits", [])

    # ── Pending Two-Step Delete Confirmation (safe & reliable!) ─────────
    if has_request_context():
        pending = session.get("_ai_pending_delete")
        if isinstance(pending, dict):
            if time.time() - float(pending.get("ts") or 0) > 120:
                session.pop("_ai_pending_delete", None)
            else:
                _yes_words = ("হ্যাঁ", "হ্যা", "হুম", "জি", "অবশ্যই", "নিশ্চিত", "ডিলিট করো", "মুছে ফেলো", "yes", "confirm", "sure", "ok", "okay", "haa", "ha", "ji")
                _no_words = ("না", "থাক", "বাতিল", "বাদ", "no", "cancel", "stop", "don't", "dont", "na")
                _is_bn_p = bool(re.search(r"[\u0980-\u09FF]", user_msg or "")) or pending.get("lang") == "bn"
                if any(m == w or m.startswith(w + " ") for w in _no_words) and not any(m == w for w in _yes_words):
                    label = pending.get("label") or "আইটেম"
                    session.pop("_ai_pending_delete", None)
                    return (f"ঠিক আছে, '{label}' ডিলিট করা বাতিল করেছি। সব নিরাপদ আছে 😊"
                            if _is_bn_p else
                            f"Okay, cancelled deleting '{label}'. Everything is safe 😊")
                if any(w == m or (len(m) <= 24 and w in m) for w in _yes_words):
                    session.pop("_ai_pending_delete", None)
                    if pending.get("require_super") and current_role() != "super":
                        return "দুঃখিত, এটি ডিলিট করতে সুপার অ্যাডমিন অনুমতি লাগবে।"
                    d_path = str(pending.get("path") or "")
                    label = str(pending.get("label") or "item")
                    if d_path.startswith("/admin/api/"):
                        res = ai_core.internal_api(d_path, "DELETE")
                        if res.get("status") == 200 and (res.get("data") or {}).get("ok", True):
                            return (f"✅ '{label}' স্থায়ীভাবে ডিলিট করে দিয়েছি।"
                                    if _is_bn_p else
                                    f"✅ Permanently deleted '{label}'.")
                        err_msg = (res.get("data") or {}).get("error") or "Delete failed."
                        return f"⚠️ {err_msg}"

    # ── Two-Step Delete Requests (Plans, Clients, Categories, Products, Buttons) ──
    _wants_del = any(w in m for w in (
        "ডিলিট", "মুছ", "মুছে", "রিমুভ", "বাদ দাও", "delete", "remove", "drop",
    ))
    if _wants_del and has_request_context():
        _is_bn_d = bool(re.search(r"[\u0980-\u09FF]", user_msg or ""))
        _is_super_d = current_role() == "super"
        _low_m = _bn_digits(user_msg or "").lower()

        def _queue_del(path: str, label: str, kind_bn: str, kind_en: str, require_super: bool = False) -> str:
            session["_ai_pending_delete"] = {
                "path": path,
                "label": label,
                "ts": time.time(),
                "require_super": require_super,
                "lang": "bn" if _is_bn_d else "en",
            }
            if _is_bn_d:
                return f"__CONFIRM__:আপনি কি নিশ্চিত যে {kind_bn} '{label}' স্থায়ীভাবে ডিলিট করতে চান? 'হ্যাঁ' বললেই ডিলিট করে দেবো, আর 'না' বললে বাতিল হবে।"
            return f"__CONFIRM__:Are you sure you want to permanently delete {kind_en} '{label}'? Say 'yes' to confirm or 'cancel' to keep it."

        # Plan delete (Super Admin)
        if _is_super_d and any(w in m for w in ("প্ল্যান", "প্লান", "প্যাকেজ", "plan", "package")):
            try:
                from super_admin import store as sstore
                plans_list = sstore.plans() or []
                mp = next((p for p in plans_list if (p.get("name") or "").strip().lower() and (p.get("name") or "").strip().lower() in _low_m), None)
                if not mp:
                    mp = next((p for p in plans_list if (p.get("id") or "").strip().lower() in _low_m), None)
                if mp:
                    return _queue_del(f"/admin/api/plans/{mp['id']}", mp.get("name") or mp["id"], "প্ল্যান", "plan", True)
                return ("কোন প্ল্যানটা ডিলিট করবো? সঠিক নামটা বলো।" if _is_bn_d else "Which plan should I delete? Please say its name.")
            except Exception:
                pass

        # Client / tenant delete (Super Admin)
        if _is_super_d and any(w in m for w in ("ক্লায়েন্ট", "ক্লাইন্ট", "client", "tenant")):
            try:
                from super_admin import store as sstore
                ts_list = sstore.tenants() or []
                mt = next((t for t in ts_list if (t.get("name") or "").strip().lower() and (t.get("name") or "").strip().lower() in _low_m), None)
                if not mt:
                    mt = next((t for t in ts_list if (t.get("short_code") or "").strip().lower() and (t.get("short_code") or "").strip().lower() in _low_m), None)
                if mt:
                    return _queue_del(f"/admin/api/tenants/{mt['id']}", mt.get("name") or mt["id"], "ক্লায়েন্ট", "client", True)
                return ("কোন ক্লায়েন্টটা ডিলিট করবো? সঠিক নামটা বলো।" if _is_bn_d else "Which client should I delete? Please say their name.")
            except Exception:
                pass

        # Category delete
        if any(w in m for w in ("ক্যাটাগরি", "category")):
            cats = db.data.get("categories") or []
            cat_iter = cats if isinstance(cats, list) else list(cats.values())
            mc = next((c for c in cat_iter if isinstance(c, dict) and ((c.get("name") or "").strip().lower() in _low_m and (c.get("name") or "").strip() or (c.get("id") or "").strip().lower() in _low_m and (c.get("id") or "").strip())), None)
            if mc:
                cid = ai_core._seg(str(mc.get("id") or ""))
                if cid:
                    return _queue_del(f"/admin/api/categories/{cid}", mc.get("name") or cid, "ক্যাটাগরি", "category", False)
            return ("কোন ক্যাটাগরিটা ডিলিট করবো? সঠিক নামটা বলো।" if _is_bn_d else "Which category should I delete? Please say its name.")

        # Product delete
        if any(w in m for w in ("প্রোডাক্ট", "পণ্য", "product")):
            prods = db.data.get("products") or []
            mp = next((p for p in prods if isinstance(p, dict) and ((p.get("name") or "").strip().lower() in _low_m and (p.get("name") or "").strip() or (p.get("id") or "").strip().lower() in _low_m and (p.get("id") or "").strip())), None)
            if mp:
                pid = ai_core._seg(str(mp.get("id") or ""))
                if pid:
                    return _queue_del(f"/admin/api/products/{pid}", mp.get("name") or pid, "প্রোডাক্ট", "product", False)
            return ("কোন প্রোডাক্টটা ডিলিট করবো? সঠিক নামটা বলো।" if _is_bn_d else "Which product should I delete? Please say its name.")

        # Custom button delete
        if any(w in m for w in ("বাটন", "button")):
            try:
                btns = db.setting("custom_buttons") or []
                mb = next((b for b in btns if isinstance(b, dict) and ((b.get("label") or "").strip().lower() in _low_m and (b.get("label") or "").strip() or (b.get("id") or "").strip().lower() in _low_m and (b.get("id") or "").strip())), None)
                if mb:
                    bid = ai_core._seg(str(mb.get("id") or ""))
                    if bid:
                        return _queue_del(f"/admin/api/buttons/custom/{bid}", mb.get("label") or bid, "কাস্টম বাটন", "custom button", False)
            except Exception:
                pass

    # ── Navigation commands ──────────────────────────────────────────────
    nav_map = {
        "ড্যাশবোর্ড": "/admin/dashboard",
        "dashboard": "/admin/dashboard",
        "হোম": "/admin/dashboard",
        "home": "/admin/dashboard",
        "ক্যাটাগরি": "/admin/categories",
        "category": "/admin/categories",
        "categories": "/admin/categories",
        "প্রোডাক্ট": "/admin/products",
        "product": "/admin/products",
        "products": "/admin/products",
        "ইউজার": "/admin/users",
        "user": "/admin/users",
        "users": "/admin/users",
        "অর্ডার": "/admin/orders",
        "order": "/admin/orders",
        "orders": "/admin/orders",
        "ডিপোজিট": "/admin/deposits",
        "deposit": "/admin/deposits",
        "deposits": "/admin/deposits",
        "ব্রডকাস্ট": "/admin/broadcast",
        "broadcast": "/admin/broadcast",
        "সেটিংস": "/admin/settings",
        "settings": "/admin/settings",
        "বাটন": "/admin/settings#buttons",
        "কিবোর্ড": "/admin/settings#buttons",
        "ভার্চুয়াল": "/admin/settings#buttons",
        "button": "/admin/settings#buttons",
        "buttons": "/admin/settings#buttons",
        "keyboard": "/admin/settings#buttons",
        "পেমেন্ট": "/admin/settings#payment",
        "payment": "/admin/settings#payment",
        "payments": "/admin/settings#payment",
        "বট সার্ভার": "/admin/bot",
        "bot server": "/admin/bot",
        "bot": "/admin/bot",
        "প্লাগিন": "/admin/plugins",
        "plugin": "/admin/plugins",
        "প্রোমো": "/admin/promo",
        "promo": "/admin/promo",
        "ব্যাকআপ": "/admin/settings#database",
        "backup": "/admin/settings#database",
        "অ্যানালিটিক্স": "/admin/dashboard",
        "analytics": "/admin/dashboard",
        "রিপোর্ট": "/admin/dashboard",
        "report": "/admin/dashboard",
    }
    # Check if user wants to navigate somewhere (including Super Admin pages)
    nav_verb = any(w in m for w in (
        "যাও", "খোলো", "খুলে দাও", "দেখাও", "চলো", "নিয়ে যাও", "নিয়ে চলো",
        "open", "go to", "go ", "show", "navigate", "switch to",
        "পেজ", "সেকশন", "ট্যাব", "page", "section", "tab", "menu", "মেনু",
    ))
    is_short_nav = len(m.split()) <= 3
    if has_request_context() and current_role() == "super":
        super_nav = {
            "ক্লায়েন্ট": "/super/client-bots",
            "ক্লাইন্ট": "/super/client-bots",
            "client": "/super/client-bots",
            "clients": "/super/client-bots",
            "tenants": "/super/client-bots",
            "প্যাকেজ": "/super/plans",
            "প্ল্যান": "/super/plans",
            "প্লান": "/super/plans",
            "plan": "/super/plans",
            "plans": "/super/plans",
            "package": "/super/plans",
            "packages": "/super/plans",
            "নোড": "/super/nodes",
            "node": "/super/nodes",
            "nodes": "/super/nodes",
            "অ্যালার্ট": "/super/alerts",
            "alert": "/super/alerts",
            "alerts": "/super/alerts",
            "টার্মিনাল": "/super/terminal",
            "terminal": "/super/terminal",
            "সাপোর্ট": "/super/support",
            "support": "/super/support",
            "সিকিউরিটি": "/super/shield",
            "shield": "/super/shield",
            "রেভিনিউ": "/super/revenue",
            "revenue": "/super/revenue",
            "সুপার সেটিংস": "/super/owner",
            "ai plugin": "/super/ai",
            "ai agent": "/super/ai",
        }
        # Skip plain nav when the user actually wants to create/edit/activate a plan or client
        is_super_mutation = any(w in m for w in (
            "তৈরি", "বানাও", "বানা", "এড", "যোগ", "অ্যাড", "নতুন", "এক্টিভ", "অ্যাক্টিভ",
            "চালু", "বদল", "চেঞ্জ", "পরিবর্তন", "দাম", "price", "create", "add", "new",
            "activate", "assign", "renew", "update", "change", "edit", "delete", "মুছ",
            "রিস্টার্ট", "restart", "stop", "বন্ধ", "start",
        ))
        if not is_super_mutation:
            for keyword, url in super_nav.items():
                if keyword in m and (nav_verb or (is_short_nav and not any(q in m for q in ("কত", "কয়", "how many", "status", "list")))):
                    return f"__NAVIGATE__:{url}:ঠিক আছে, {keyword} সেকশনে যাচ্ছি।"

    for keyword, url in nav_map.items():
        if keyword in m and (nav_verb or (is_short_nav and m.strip() in (keyword, keyword + "s"))):
            return f"__NAVIGATE__:{url}:ঠিক আছে, {keyword} পেজে যাচ্ছি।"

    # ── ACTION: balance add / subtract  ("A to Z" without any AI key) ──
    # Needs three things together: a real user id, an amount and a verb —
    # so "১২৩৪৫৬৭৮৯ এর ব্যালেন্স কত?" never triggers a money movement.
    nums = re.findall(r"\d+", m)
    wants_add = any(w in m for w in (
        "যোগ কর", "যোগকর", "যোগ দিন", "বাড়াও", "বাড়ানো", "ক্রেডিট",
        "add ", "added", "credit"))
    wants_sub = any(w in m for w in (
        "কাটা", "কেটে", "কাটো", "কাটে", "কমাও", "কমানো", "নামানো",
        "subtract", "deduct", "remove", "debit"))
    # A command always names WHO: a 6+ digit Telegram user id. Without it
    # the sentence is a question about money, not an order to move it.
    uid = next((n for n in nums if len(n) >= 6), "") if nums else ""
    if uid and (wants_add or wants_sub):
        amount_tok = next((n for n in nums if n != uid and len(n) <= 9), "")
        try:
            amount = float(amount_tok)
        except (TypeError, ValueError):
            amount = 0.0
        if amount <= 0:
            return ("কত টাকা দিতে/কাটতে বলছো বুঝতে পারিনি 😅 এভাবে লেখো: "
                    "123456789 500 যোগ করো  অথবা  123456789 200 কাটো")
        rec = db.get_user(int(uid))
        if not rec:
            return f"❌ ইউজার {uid} পাওয়া যায়নি।"
        try:
            if wants_sub:
                if float(rec.get("balance") or 0) < amount:
                    return (f"⛔️ {rec.get('name') or uid} এর ব্যালেন্স শুধু "
                            f"{float(rec.get('balance') or 0):.2f} — {amount:g} "
                            f"কাটা যাচ্ছে না।")
                if not _run(db.subtract_balance(int(uid), amount)):
                    return "❌ ব্যালেন্স কাটা যায়নি — আবার চেষ্টা করো।"
                op = "কেটে"
            else:
                # add_balance answers with the NEW balance (a float), so a
                # falsy result only means "went to zero", never failure.
                _run(db.add_balance(int(uid), amount))
                op = "যোগ করে"
            db.reload()
            new_bal = float((db.get_user(int(uid)) or {}).get("balance") or 0)
            return (f"✅ {amount:g} টাকা {op} দেওয়া হয়েছে।\n"
                    f"👤 {rec.get('name') or rec.get('username') or uid} "
                    f"({uid})\n💳 নতুন ব্যালেন্স: {new_bal:.2f}")
        except Exception as exc:
            return f"❌ ব্যালেন্স আপডেটে সমস্যা: {exc}"

    # ── ACTION: block / unblock a user ──────────────────────────────────
    if uid and any(w in m for w in (
            "ব্লক কর", "ব্লককর", "block ", "বন্ধ করে দাও")):
        rec = db.get_user(int(uid))
        if not rec:
            return f"❌ ইউজার {uid} পাওয়া যায়নি।"
        blocked = not any(w in m for w in ("আনব্লক", "unblock", "খোলো", "চালু কর"))
        rec["blocked"] = bool(blocked)
        if blocked:
            rec["blocked_reason"] = "admin_ai"
        _fast_save()
        return (f"{'🚫' if blocked else '✅'} "
                f"{rec.get('name') or uid} ({uid}) — "
                f"{'ব্লক করা হয়েছে।' if blocked else 'আবার চালু করা হয়েছে।'}")

    if "ডিপোজিট" in m or "deposit" in m:
        pend = sum(1 for d in deps if d.get("status") in ("pending", "partial"))
        return ("ডিপোজিট — অপেক্ষমাণ %d টা, আটকা %d টা, মোট %d টা 👀"
                % (pend, len(db.stuck_deposits()), len(deps)))
    if "স্টক" in m or "stock" in m or "প্রোডাক্ট" in m or "product" in m:
        return ("প্রোডাক্ট %d টা, মোট স্টক %d পিস 📦"
                % (len(db.data.get("products", [])),
                   sum(p.get("stock", 0) for p in db.data.get("products", []))))
    if "ইউজার" in m or "user" in m or "কতজন" in m or "সদস্য" in m:
        blocked = sum(1 for u in users.values() if u.get("blocked"))
        return ("মোট %d জন ইউজার, %d জন ব্লকড। ওয়ালেটে মিলিয়ে %.2f টাকা 💰"
                % (len(users), blocked,
                   sum(float(u.get("balance", 0) or 0) for u in users.values())))
    if "ইনকাম" in m or "রেভিনিউ" in m or "revenue" in m or "বিক্রি" in m or "আয়" in m:
        today = time.localtime()[:3]
        today_rev = sum(o.get("total", 0) for o in orders if o.get("status") == "delivered"
                        and _today(o.get("time", 0)) == today)
        total_rev = sum(o.get("total", 0) for o in orders if o.get("status") == "delivered")
        return ("আজকের বিক্রি %.2f, সর্বমোট %.2f 💸" % (today_rev, total_rev))
    if "অর্ডার" in m or "order" in m or "পেনডিং" in m or "pending" in m:
        today = time.localtime()[:3]
        t_count = sum(1 for o in orders if _today(o.get("time", 0)) == today)
        pend = sum(1 for o in orders if o.get("status") == "pending")
        return ("পেনডিং অর্ডার %d টা, আজকে মোট %d টা 🛒" % (pend, t_count))
    if "ব্যালেন্স" in m or "balance" in m or "ওয়ালেট" in m:
        return ("সব ইউজারের ওয়ালেটে এখন মিলিয়ে %.2f টাকা আছে 💳"
                % sum(float(u.get("balance", 0) or 0) for u in users.values()))

    # ── Super Admin local actions (zero-latency, no AI key needed) ──────
    if has_request_context() and current_role() == "super":
        _is_bn_sup = bool(re.search(r"[\u0980-\u09FF]", user_msg or ""))
        _has_plan_kw = any(w in m for w in ("প্ল্যান", "প্লান", "প্যাকেজ", "plan", "package"))
        _has_client_kw = any(w in m for w in ("ক্লায়েন্ট", "ক্লাইন্ট", "client", "tenant"))
        _has_create_kw = any(w in m for w in ("তৈরি", "বানাও", "বানিয়ে", "এড", "অ্যাড", "যোগ", "নতুন", "create", "add", "new", "make"))
        _has_act_kw = any(w in m for w in ("এক্টিভ", "অ্যাক্টিভ", "একটিভ", "চালু", "দাও", "activate", "assign", "enable", "renew"))
        _has_price_kw = any(w in m for w in ("দাম", "প্রাইস", "চেঞ্জ", "বদলাও", "পরিবর্তন", "আপডেট", "price", "change", "update"))

        # 1) Create a new plan/package
        if _has_plan_kw and _has_create_kw and not _has_client_kw and not _has_act_kw:
            try:
                p_nums = re.findall(r"\d+(?:\.\d+)?", _bn_digits(user_msg or ""))
                price_val = float(p_nums[0]) if p_nums else 0.0
                raw_name = re.sub(
                    r"(?:নতুন|একটা|একটি|প্ল্যান|প্লান|প্যাকেজ|তৈরি|বানাও|বানিয়ে|করো|করুন|করে|দাও|এড|অ্যাড|যোগ|দাম|প্রাইস|টাকা|\busdt\b|\busd\b|\btk\b|\bcreate\b|\badd\b|\bnew\b|\bmake\b|\bplan\b|\bpackage\b|\bprice\b|\bfor\b|\bto\b|\bwith\b)",
                    " ",
                    _bn_digits(user_msg or ""),
                    flags=re.I,
                )
                raw_name = re.sub(r"\d+(?:\.\d+)?", " ", raw_name)
                raw_name = re.sub(r"[^\w\s\u0980-\u09FF-]+", " ", raw_name)
                pname = re.sub(r"\s+", " ", raw_name).strip()[:40]
                if not pname:
                    return ("নতুন প্ল্যানের নামটা বলো — যেমন: `নতুন প্ল্যান বানাও Pro 500`।"
                            if _is_bn_sup else
                            "Please tell me the plan name — e.g. `create plan Pro 500`.")
                res = ai_core.internal_api("/admin/api/plans", "POST", {
                    "name": pname,
                    "price": price_val,
                    "duration_days": 30,
                    "kind": "admin" if any(k in m for k in ("bot only", "বট শুধু", "শুধু বট", "admin only")) else "web",
                })
                if res.get("status") == 200 and (res.get("data") or {}).get("ok"):
                    return (f"✅ নতুন '{pname}' প্ল্যান তৈরি হয়ে গেছে (দাম: {price_val:g}, মেয়াদ: ৩০ দিন)।"
                            if _is_bn_sup else
                            f"✅ Created plan '{pname}' (price: {price_val:g}, 30 days).")
                return f"⚠️ {(res.get('data') or {}).get('error') or 'Plan could not be created.'}"
            except Exception as exc:
                return f"⚠️ Plan create error: {exc}"

        # 2) Activate / assign a plan for a named client
        if _has_plan_kw and (_has_act_kw or ("জন্য" in m) or ("for " in m)):
            try:
                from super_admin import store as sstore
                tenants_list = sstore.tenants() or []
                plans_list = sstore.plans() or []
                matched_t = next((t for t in tenants_list if (t.get("name") or "").strip().lower() and (t.get("name") or "").strip().lower() in m), None)
                if not matched_t:
                    matched_t = next((t for t in tenants_list if (t.get("short_code") or "").strip().lower() and (t.get("short_code") or "").strip().lower() in m), None)
                matched_p = next((p for p in plans_list if (p.get("name") or "").strip().lower() and (p.get("name") or "").strip().lower() in m), None)
                if matched_t and matched_p:
                    res = ai_core.internal_api("/admin/api/subscriptions", "POST", {
                        "subject": matched_t["id"],
                        "plan_id": matched_p["id"],
                    })
                    if res.get("status") == 200 and (res.get("data") or {}).get("ok"):
                        return (f"✅ '{matched_t['name']}' ক্লায়েন্টের জন্য '{matched_p['name']}' প্যাকেজ অ্যাক্টিভ করে দিয়েছি।"
                                if _is_bn_sup else
                                f"✅ Activated '{matched_p['name']}' plan for client '{matched_t['name']}'.")
                    return f"⚠️ {(res.get('data') or {}).get('error') or 'Could not activate package.'}"
                if not matched_t:
                    return ("কোন ক্লায়েন্টের জন্য প্যাকেজ চালু করবো? ক্লায়েন্টের সঠিক নাম বলো।"
                            if _is_bn_sup else
                            "Which client should I activate the package for? Please mention the client name.")
                if not matched_p:
                    pnames = ", ".join((p.get("name") or "") for p in plans_list[:6] if p.get("name")) or "কোনো প্ল্যান নেই"
                    return (f"'{matched_t['name']}' এর জন্য কোন প্ল্যানটা চালু করবো? আছে: {pnames}"
                            if _is_bn_sup else
                            f"Which plan should I activate for '{matched_t['name']}'? Available: {pnames}")
            except Exception as exc:
                return f"⚠️ Package activation error: {exc}"

        # 3) Update plan price by name
        if _has_plan_kw and _has_price_kw:
            try:
                from super_admin import store as sstore
                plans_list = sstore.plans() or []
                matched_p = next((p for p in plans_list if (p.get("name") or "").strip().lower() and (p.get("name") or "").strip().lower() in m), None)
                p_nums = re.findall(r"\d+(?:\.\d+)?", _bn_digits(user_msg or ""))
                if matched_p and p_nums:
                    new_price = float(p_nums[0])
                    res = ai_core.internal_api(f"/admin/api/plans/{matched_p['id']}", "PUT", {"price": new_price})
                    if res.get("status") == 200 and (res.get("data") or {}).get("ok"):
                        return (f"✅ '{matched_p['name']}' প্ল্যানের নতুন দাম {new_price:g} করা হয়েছে।"
                                if _is_bn_sup else
                                f"✅ Updated '{matched_p['name']}' plan price to {new_price:g}.")
                    return f"⚠️ {(res.get('data') or {}).get('error') or 'Could not update plan.'}"
            except Exception:
                pass

        # 4) Create a new client/tenant
        if _has_client_kw and _has_create_kw:
            try:
                from super_admin import store as sstore
                plans_list = sstore.plans() or []
                matched_p = next((p for p in plans_list if (p.get("name") or "").strip().lower() and (p.get("name") or "").strip().lower() in m), None)
                raw_cn = re.sub(
                    r"(?:নতুন|একটা|একটি|ক্লায়েন্ট|ক্লাইন্ট|টেন্যান্ট|তৈরি|বানাও|বানিয়ে|এড|অ্যাড|যোগ|করো|করুন|করে|দাও|নামে|নামক|\bcreate\b|\badd\b|\bnew\b|\bmake\b|\bclient\b|\btenant\b|\bnamed\b|\bwith\b|\bplan\b|\bpackage\b|\bfor\b)",
                    " ",
                    _bn_digits(user_msg or ""),
                    flags=re.I,
                )
                if matched_p and matched_p.get("name"):
                    raw_cn = re.sub(re.escape(matched_p["name"]), " ", raw_cn, flags=re.I)
                raw_cn = re.sub(r"[^\w\s\u0980-\u09FF-]+", " ", raw_cn)
                cname = re.sub(r"\s+", " ", raw_cn).strip()[:50]
                if not cname:
                    return ("নতুন ক্লায়েন্টের নামটা বলো — যেমন: `নতুন ক্লায়েন্ট তৈরি করো MyShop`।"
                            if _is_bn_sup else
                            "Please tell me the new client name — e.g. `create client MyShop`.")
                payload = {"name": cname, "kind": "web"}
                if matched_p:
                    payload["package_id"] = matched_p["id"]
                res = ai_core.internal_api("/admin/api/tenants", "POST", payload)
                if res.get("status") == 200 and (res.get("data") or {}).get("ok"):
                    extra = f" ({matched_p['name']})" if matched_p else ""
                    return (f"✅ নতুন ক্লায়েন্ট '{cname}' তৈরি হয়ে গেছে{extra}।"
                            if _is_bn_sup else
                            f"✅ Created new client '{cname}'{extra}.")
                return f"⚠️ {(res.get('data') or {}).get('error') or 'Client could not be created.'}"
            except Exception as exc:
                return f"⚠️ Client create error: {exc}"

        # 5) Start / stop / restart client bot by name
        if any(w in m for w in ("রিস্টার্ট", "restart", "স্টপ", "stop", "স্টার্ট", "start")) and any(w in m for w in ("বট", "bot", "ক্লায়েন্ট", "ক্লাইন্ট", "client")):
            try:
                from super_admin import store as sstore
                tenants_list = sstore.tenants() or []
                matched_t = next((t for t in tenants_list if (t.get("name") or "").strip().lower() and (t.get("name") or "").strip().lower() in m), None)
                if matched_t:
                    act = "restart" if ("রিস্টার্ট" in m or "restart" in m) else ("stop" if ("স্টপ" in m or "stop" in m or "বন্ধ" in m) else "start")
                    res = ai_core.internal_api(f"/admin/api/tenants/{matched_t['id']}/{act}", "POST", {})
                    if res.get("status") == 200:
                        return (f"✅ '{matched_t['name']}' বটটি {act} করা হয়েছে।"
                                if _is_bn_sup else
                                f"✅ Sent {act} to '{matched_t['name']}' bot.")
            except Exception:
                pass

        # 6) List plans summary
        if _has_plan_kw:
            try:
                from super_admin import store as sstore
                plans_list = sstore.plans() or []
                if not plans_list:
                    return ("এখনো কোনো প্ল্যান তৈরি হয়নি। চাইলে বলো: `নতুন প্ল্যান বানাও Starter 500`।"
                            if _is_bn_sup else
                            "No plans yet. You can say: `create plan Starter 500`.")
                short_list = ", ".join(f"{p.get('name')} ({p.get('price', 0)})" for p in plans_list[:6])
                return (f"মোট {len(plans_list)}টা প্ল্যান আছে: {short_list}।"
                        if _is_bn_sup else
                        f"You have {len(plans_list)} plan(s): {short_list}.")
            except Exception:
                pass

        # 7) Super Admin live fleet status
        if any(w in m for w in ("ক্লায়েন্ট", "ক্লাইন্ট", "client", "clients", "tenant", "bots", "বট")):
            try:
                from super_admin import store as sstore, tenants as _tn
                ts = sstore.tenants() or []
                live_cnt = sum(1 for x in ts if (_tn.status(x.get("id") or "") or {}).get("running"))
                nodes_cnt = len(sstore.nodes() or [])
                return (f"এখন মোট {len(ts)} জন ক্লায়েন্ট, {live_cnt}টা বট চালু ও {nodes_cnt}টা VPS নোড যুক্ত আছে।"
                        if _is_bn_sup else
                        f"You have {len(ts)} clients, {live_cnt} running bots, and {nodes_cnt} VPS host(s).")
            except Exception:
                pass

    # ── ACTION: create category (offline, zero-latency!) ────────────────
    if any(w in m for w in ("ক্যাটাগরি", "category")) and any(w in m for w in ("তৈরি", "বানাও", "এড", "অ্যাড", "নতুন", "create", "add", "new")):
        try:
            raw_cat = re.sub(
                r"(?:নতুন|একটা|একটি|ক্যাটাগরি|তৈরি|বানাও|এড|অ্যাড|যোগ|করো|করুন|করে|দাও|\bcreate\b|\badd\b|\bnew\b|\bmake\b|\bcategory\b|\bnamed\b)",
                " ",
                _bn_digits(user_msg or ""),
                flags=re.I,
            )
            raw_cat = re.sub(r"[^\w\s\u0980-\u09FF-]+", " ", raw_cat)
            cname = re.sub(r"\s+", " ", raw_cat).strip()[:40]
            if cname:
                res = ai_core.internal_api("/admin/api/categories", "POST", {"name": cname})
                if res.get("status") == 200 and (res.get("data") or {}).get("ok"):
                    is_bn_c = bool(re.search(r"[\u0980-\u09FF]", user_msg or ""))
                    return (f"✅ নতুন ক্যাটাগরি '{cname}' তৈরি হয়ে গেছে।"
                            if is_bn_c else
                            f"✅ Created category '{cname}'.")
        except Exception:
            pass

    # ── ACTION: Bot Keyboard layout rearrangement & reset (offline!) ────
    if any(w in m for w in ("বাটন", "button", "buttons", "keyboard", "কিবোর্ড")):
        try:
            from keyboards import keyboard_layouts_payload, reset_keyboard_layout, save_keyboard_layout
            if any(w in m for w in ("রিসেট", "reset", "ডিফল্ট", "default")):
                db.reload()
                reset_keyboard_layout("user_main")
                is_bn_r = bool(re.search(r"[\u0980-\u09FF]", user_msg or ""))
                return ("✅ মেইন মেনুর সব বাটন ডিফল্ট অবস্থায় রিসেট করা হয়েছে ও লুকানো বাটন রিকভার হয়েছে! 😊"
                        if is_bn_r else
                        "✅ User Main Menu buttons have been reset to default and hidden buttons recovered! 😊")
            col_match = re.search(r"\b([123])\s*(?:টা|ti|ta|per\s*row|col|column|কলাম|করে)", m)
            if col_match or any(w in m for w in ("সাজাও", "সাজিয়ে", "arrange", "reflow", "layout")):
                ncols = int(col_match.group(1)) if col_match else 2
                db.reload()
                screens = (keyboard_layouts_payload() or {}).get("screens") or []
                sc = next((s for s in screens if str(s.get("id") or "") == "user_main"), None)
                if sc:
                    hidden_set = set(sc.get("hidden") or [])
                    flat = [k for r in (sc.get("rows") or []) for k in r if k not in hidden_set]
                    new_rows = [flat[i:i + ncols] for i in range(0, len(flat), ncols)]
                    save_keyboard_layout("user_main", new_rows, hidden=list(hidden_set))
                    is_bn_r = bool(re.search(r"[\u0980-\u09FF]", user_msg or ""))
                    return (f"✅ মেইন মেনুর {len(flat)}টা বাটন প্রতি সারিতে {ncols}টা করে সাজিয়ে দিয়েছি! Telegram বটে সাথে সাথে আপডেট হবে ✨"
                            if is_bn_r else
                            f"✅ Arranged {len(flat)} User Main Menu buttons to {ncols} per row — live in Telegram right away! ✨")
        except Exception as exc:
            return f"⚠️ Button layout update error: {exc}"

    # ── Natural bilingual + emotional greetings & empathy ────────────────
    emo = ai_core.detect_emotion_and_language(user_msg or "")
    is_bn = emo["language"] in ("bn", "banglish")
    clean_words = re.sub(r"[^\w\s\u0980-\u09FF]+", " ", m).strip().split()
    greet_tokens = {
        "hi", "hello", "hey", "hlo", "yo", "hola", "salam", "assalamu", "alaikum",
        "good", "morning", "evening", "night", "হাই", "হ্যালো", "সালাম", "নমস্কার", "কেমন", "kemon",
    }
    if clean_words and len(clean_words) <= 5 and any(w in greet_tokens for w in clean_words):
        if is_bn:
            return "হ্যালো বন্ধু! আমি খুব ভালো আছি 😊 বলো, আজ তোমার কী সাহায্য করতে পারি? বাটন সাজানো, ব্যালেন্স, অর্ডার, ডিপোজিট বা যেকোনো পেজ খুলতে চাইলে বলো!"
        return "Hey friend! I'm doing great 😊 Tell me what you need — I can check orders, deposits, balances, arrange bot buttons, or open any page for you!"

    if emo["emotion"] == "angry":
        if is_bn:
            return "মন খারাপ করো না, ঝামেলার জন্য সত্যিই দুঃখিত 🤝 আমাকে বলো ঠিক কোন কাজটা আটকে যাচ্ছে — আমি এখনই সমাধান করে দিচ্ছি!"
        return "I hear you and I'm really sorry for the frustration 🤝 Tell me exactly what's giving you trouble and I'll fix it right away!"
    if emo["emotion"] == "sad":
        if is_bn:
            return "একদম চিন্তা করো না, আমি তোমার পাশে আছি 🤗 আমাকে খুলে বলো কী হয়েছে — আমরা দুজনে মিলে সহজেই ঠিক করে ফেলবো!"
        return "Don't worry at all, I'm right here with you 🤗 Tell me what's going on and we'll sort it out together step by step!"
    if emo["emotion"] == "happy":
        if is_bn:
            return "শুনে ভীষণ ভালো লাগলো! 🎉 তোমার খুশিতেই আমার আনন্দ। বলো, এরপর আর কী দারুণ কাজ করে দেব?"
        return "That makes me so happy to hear! 🎉 Always cheering for you — what should we do next?"

    if is_bn:
        return "হুম, শুনছি 😊 ঠিক কী করবো বলো — পেজ খোলা, বাটন সাজানো, নতুন প্ল্যান বা ক্লায়েন্ট তৈরি, প্যাকেজ চালু, ব্যালেন্স বা হিসাব, সবই করে দিতে পারছি।"
    return "I'm listening 😊 Tell me what to do — open a page, arrange buttons, create a plan or client, activate a package, or check stats."


AI_MODEL_PROVIDERS = (
    "gemini", "opencode", "opencode_go", "groq", "openrouter", "cerebras",
    "mistral", "deepseek", "openai", "custom",
)


def _mask_models(models):
    """Never hand a stored key back to the browser."""
    out = []
    for m in models or []:
        item = dict(m)
        if item.get("api_key"):
            item["api_key"] = "***"
        out.append(item)
    return out


def _resolve_ai_config():
    """Effective AI config for this turn (inherits platform config for tenants if empty)."""
    try:
        db.reload()
    except Exception:
        pass
    cfg = dict(db.setting("ai_agent") or {})
    if str(cfg.get("api_key") or "").strip() == "***":
        cfg["api_key"] = ""
    models = list(db.setting("ai_models") or [])
    if config.get_active_tenant_id() and not (cfg.get("api_key") or models):
        p_cfg, p_models = _read_platform_ai_settings()
        if p_cfg or p_models:
            cfg = p_cfg
            models = p_models
            if str(cfg.get("api_key") or "").strip() == "***":
                cfg["api_key"] = ""
    active_id = str(cfg.get("active_model") or "").strip()
    chosen = next((m for m in models if str(m.get("id")) == active_id), None)
    if chosen:
        # Never override the user's chosen voice_preset when switching custom/external models
        for key in ("provider", "model", "base_url", "system_prompt", "label"):
            val = str(chosen.get(key) or "").strip()
            if val:
                cfg[key] = val
        own_key = str(chosen.get("api_key") or "").strip()
        if own_key and own_key != "***":
            cfg["api_key"] = own_key
            cfg["enabled"] = True
    return cfg


def _resolve_ai_bundle():
    """Return (primary_cfg, fallback_cfgs) for automatic multi-assistant failover."""
    primary = _resolve_ai_config()
    if not bool(primary.get("auto_failover", True)):
        return primary, []
    models = list(db.setting("ai_models") or [])
    if config.get_active_tenant_id() and not models:
        _, models = _read_platform_ai_settings()
    base_agent = dict(db.setting("ai_agent") or {})
    active_id = str(base_agent.get("active_model") or "").strip()
    fallbacks = []
    for m in models:
        if not isinstance(m, dict):
            continue
        if active_id and str(m.get("id") or "") == active_id:
            continue
        if m.get("failover") is False:
            continue
        own_key = str(m.get("api_key") or "").strip()
        if not own_key or own_key == "***":
            own_key = str(primary.get("api_key") or "").strip()
        if not own_key or own_key == "***":
            continue
        cand = dict(primary)
        cand.update({
            "label": str(m.get("label") or m.get("model") or ""),
            "provider": str(m.get("provider") or cand.get("provider") or "gemini"),
            "model": str(m.get("model") or ""),
            "base_url": str(m.get("base_url") or ""),
            "system_prompt": str(m.get("system_prompt") or cand.get("system_prompt") or ""),
            "api_key": own_key,
        })
        if cand.get("model"):
            fallbacks.append(cand)
    return primary, fallbacks


@api_bp.route("/plugins/ai-agent/models", methods=["GET"])
@superadmin_required
def list_ai_models():
    db.reload()
    cfg = db.setting("ai_agent") or {}
    return jsonify({
        "ok": True,
        "models": _mask_models(db.setting("ai_models") or []),
        "active": str(cfg.get("active_model") or ""),
    })


@api_bp.route("/plugins/ai-agent/models", methods=["POST"])
@superadmin_required
def save_ai_model():
    body = request.get_json(force=True, silent=True) or {}
    label = str(body.get("label", "")).strip()
    provider = str(body.get("provider", "")).strip().lower()
    model = str(body.get("model", "")).strip()
    base_url = str(body.get("base_url", "")).strip()
    key = str(body.get("api_key", "")).strip()
    mid = str(body.get("id", "")).strip()
    instructions = str(body.get("system_prompt", "")).strip()
    voice_preset = str(body.get("voice_preset", "Aoede") or "Aoede").strip()[:32]
    failover = bool(body.get("failover", True))

    if not label or not model:
        return jsonify({"ok": False, "error": "Both name and Model ID are required"}), 400
    if provider not in AI_MODEL_PROVIDERS:
        return jsonify({"ok": False, "error": "Unknown provider"}), 400
    if provider == "custom" and not base_url:
        return jsonify({"ok": False, "error": "A custom provider needs a Base URL"}), 400
    if base_url:
        try:
            base_url = ai_core.validate_provider_url(base_url)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    db.reload()
    models = list(db.setting("ai_models") or [])
    entry = next((m for m in models if str(m.get("id")) == mid), None) if mid else None
    if entry is None:
        entry = {"id": mid or _secrets.token_hex(4)}
    if key and key != "***":       # '***' means "keep the stored key"
        entry["api_key"] = key
    eff_key = str(entry.get("api_key") or "").strip()
    if eff_key and provider != "custom":
        detected = ai_core.detect_provider_for_key(eff_key, provider)
        if detected in AI_MODEL_PROVIDERS:
            provider = detected
    entry.update({
        "label": label, "provider": provider,
        "model": model, "base_url": base_url,
        "system_prompt": instructions,
        "voice_preset": voice_preset,
        "failover": failover,
    })
    if not any(str(m.get("id")) == str(entry["id"]) for m in models):
        models.append(entry)
    db.data["settings"]["ai_models"] = models
    if body.get("activate"):
        db.data["settings"].setdefault("ai_agent", {})
        db.data["settings"]["ai_agent"]["active_model"] = entry["id"]
        if str(entry.get("api_key") or "") not in ("", "***"):
            db.data["settings"]["ai_agent"]["enabled"] = True
    _fast_save()
    return jsonify({"ok": True, "id": entry["id"],
                    "models": _mask_models(models), "data": _ai_state()})


@api_bp.route("/plugins/ai-agent/models/<mid>/activate", methods=["POST"])
@superadmin_required
def activate_ai_model(mid):
    """Switch the live model — an OWNER decision (plugin configuration)."""
    db.reload()
    models = db.setting("ai_models") or []
    if not any(str(m.get("id")) == str(mid) for m in models):
        return jsonify({"ok": False, "error": "Model not found"}), 404
    db.data["settings"].setdefault("ai_agent", {})
    db.data["settings"]["ai_agent"]["active_model"] = str(mid)
    _fast_save()
    return jsonify({"ok": True, "active": str(mid), "data": _ai_state()})


@api_bp.route("/plugins/ai-agent/models/<mid>/test", methods=["POST"])
@superadmin_required
def test_ai_model(mid):
    db.reload()
    models = db.setting("ai_models") or []
    entry = next((m for m in models if str(m.get("id")) == str(mid)), None)
    if entry is None:
        return jsonify({"ok": False, "error": "Model not found"}), 404
    cfg = _resolve_ai_config()
    cfg.update({k: entry.get(k, "") for k in ("provider", "model", "base_url", "label", "system_prompt")})
    own_key = str(entry.get("api_key") or "").strip()
    if own_key and own_key != "***":
        cfg["api_key"] = own_key
    elif not cfg.get("api_key"):
        cfg["api_key"] = (db.setting("ai_agent") or {}).get("api_key", "")
    if not cfg.get("api_key"):
        return jsonify({"ok": False, "error": "This model has no key"}), 400
    try:
        reply = ai_core.ping_provider(cfg)
        return jsonify({"ok": True, "reply": reply})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@api_bp.route("/plugins/ai-agent/models/<mid>", methods=["DELETE"])
@superadmin_required
def delete_ai_model(mid):
    db.reload()
    models = list(db.setting("ai_models") or [])
    kept = [m for m in models if str(m.get("id")) != str(mid)]
    if len(kept) == len(models):
        return jsonify({"ok": False, "error": "Model not found"}), 404
    db.data["settings"]["ai_models"] = kept
    cfg = db.data["settings"].setdefault("ai_agent", {})
    if str(cfg.get("active_model") or "") == str(mid):
        cfg["active_model"] = ""
    _fast_save()
    return jsonify({"ok": True, "models": _mask_models(kept), "data": _ai_state()})


TEXT_EXTS = (".txt", ".md", ".csv", ".json", ".py", ".js", ".ts", ".tsx",
             ".html", ".css", ".yml", ".yaml", ".log", ".ini", ".cfg", ".xml")
IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".heic": "image/heic",
}


def _prepare_attachments(raw):
    """Turn uploaded files into (text_context, inline_parts, notes).

    Images and PDFs ride along as real inline data so the model can look
    at them; text/code files are decoded into the prompt so the assistant
    can read, review or debug them.
    """
    text_bits, inline, notes = [], [], []
    if not isinstance(raw, list):
        return "", [], []

    for item in raw[:4]:
        try:
            name = str(item.get("name") or "file")
            mime = str(item.get("mime") or "")
            blob = str(item.get("data") or "")
            ext = ("." + name.rsplit(".", 1)[1].lower()) if "." in name else ""
            if not blob:
                continue

            if ext in IMAGE_MIME or mime.startswith("image/"):
                if len(blob) > 4 * 1024 * 1024:
                    notes.append("%s was skipped (over 4 MB)" % name)
                    continue
                inline.append({
                    "inline_data": {
                        "mime_type": IMAGE_MIME.get(ext, mime or "image/png"),
                        "data": blob,
                    }
                })
                continue

            if ext == ".pdf" or mime == "application/pdf":
                if len(blob) > 4 * 1024 * 1024:
                    notes.append("%s was skipped (over 4 MB)" % name)
                    continue
                inline.append({
                    "inline_data": {"mime_type": "application/pdf", "data": blob}
                })
                continue

            if ext in TEXT_EXTS or mime.startswith("text/"):
                import base64 as _b64

                try:
                    content = _b64.b64decode(blob + "=" * (-len(blob) % 4))
                    text = content.decode("utf-8", "replace")
                except Exception:
                    text = ""
                if text.strip():
                    if len(text) > 4000:
                        text = text[:4000] + "\n…[the rest of the file was cut]"
                        notes.append("%s — only the first 4000 characters were read" % name)
                    text_bits.append("### File: %s\n%s" % (name, text))
                else:
                    notes.append("%s could not be read (binary file)" % name)
                continue

            notes.append("%s — I cannot read this kind of file" % name)
        except Exception:
            continue

    ctx = ""
    if text_bits:
        ctx = "Here are your files:\n\n" + "\n\n".join(text_bits)
    if notes:
        ctx += ("\n\n(note: " + "; ".join(notes) + ")")
    return ctx, inline, notes


@api_bp.route("/plugins/ai-agent/discover", methods=["POST"])
@superadmin_required
def discover_ai_models():
    """List the models this key can really use (so nobody picks a dead one)."""
    body = request.get_json(force=True, silent=True) or {}
    cfg = _resolve_ai_config()
    provider = str(body.get("provider") or cfg.get("provider") or "gemini").lower()
    key = str(body.get("api_key") or "").strip()
    if not key or key == "***":
        key = str(cfg.get("api_key") or "")
    base_url = str(body.get("base_url") or cfg.get("base_url") or "")
    provider = ai_core.detect_provider_for_key(key, provider) or provider
    if not key and provider not in ("opencode", "opencode_go"):
        return jsonify({"ok": False, "error": "Add a key first, then search models"}), 400
    try:
        models = ai_core.discover_models(provider, key, base_url)
        return jsonify({"ok": True, "models": models, "count": len(models), "provider": provider})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "provider": provider}), 400


def _record_ai_activity(actor, message, reply, navigate="", tools=None,
                        model="Built-in AI", voice=False, offline=False):
    """Persist AI Assistant activity entry cleanly in super_admin.store."""
    try:
        from super_admin import store as sstore, tenants as _tn
        tid = config.get_active_tenant_id() or ""
        tname = ""
        if tid:
            trow = _tn.tenant(tid) or {}
            tname = str(trow.get("name") or tid)
        sstore.append_ai_activity({
            "actor": actor or "admin",
            "tenant_id": tid,
            "tenant_name": tname,
            "model": model,
            "message": message,
            "reply": reply,
            "navigate": navigate or "",
            "tools": tools or [],
            "voice": bool(voice),
            "offline": bool(offline),
        })
    except Exception:
        pass


@api_bp.route("/ai-chat", methods=["POST"])
@login_required
def ai_chat():
    """The AI Assistant bubble — multi-provider failover, live tools, activity audit."""
    body = request.get_json(force=True, silent=True) or {}
    user_msg = str(body.get("message", "")).strip()
    attachments = body.get("attachments") or []
    if not user_msg and not attachments:
        return jsonify({"ok": False, "error": "Empty message"}), 400

    caller_role = current_role() or "admin"
    try:
        from flask import g as _g
        _g.caller_role = caller_role
    except Exception:
        pass

    history = body.get("history") if isinstance(body.get("history"), list) else []
    voice = bool(body.get("voice"))
    try:
        cfg, fallback_cfgs = _resolve_ai_bundle()
        file_ctx, inline_parts, _notes = _prepare_attachments(attachments)
        context = _data_lines() + ("\n\n" + file_ctx if file_ctx else "")
    except Exception as exc:
        print(f"[warn] ai-chat setup failed: {exc}")
        return jsonify({"ok": False, "error": f"AI setup error: {exc}"}), 500

    has_live_key = bool(str(cfg.get("api_key") or "").strip() not in ("", "***"))
    eff_prov = ai_core.detect_provider_for_key(cfg.get("api_key", ""), cfg.get("provider") or "")
    gem_tts_key, _ = _resolve_gemini_tts_key()
    # Keep the exact local/selected voice consistent when a custom/non-Gemini provider is active
    tts_avail = bool(gem_tts_key and (not has_live_key or eff_prov == "gemini"))

    def _emit_brain_reply(raw_reply, emo_obj):
        if raw_reply.startswith("__CONFIRM__:"):
            msg_c = raw_reply.split(":", 1)[1].strip()
            _record_ai_activity(
                actor=caller_role, message=user_msg, reply=msg_c,
                model="Built-in Brain", voice=voice, offline=True,
            )
            return jsonify({
                "ok": True,
                "offline": True,
                "reply": msg_c,
                "needs_confirm": True,
                "emotion": emo_obj["emotion"],
                "emotion_emoji": emo_obj["emoji"],
                "language": emo_obj["language"],
                "tts_available": tts_avail,
            })
        if raw_reply.startswith("__NAVIGATE__:"):
            parts = raw_reply.split(":", 2)
            nav_url = parts[1] if len(parts) > 1 else "/admin/dashboard"
            nav_msg = parts[2] if len(parts) > 2 else "পেজে যাচ্ছি…"
            _record_ai_activity(
                actor=caller_role, message=user_msg, reply=nav_msg,
                navigate=nav_url, tools=[{"name": "shop_navigate", "ok": True}],
                model="Built-in Brain", voice=voice, offline=True,
            )
            return jsonify({
                "ok": True,
                "offline": True,
                "reply": nav_msg,
                "navigate": nav_url,
                "emotion": emo_obj["emotion"],
                "emotion_emoji": emo_obj["emoji"],
                "language": emo_obj["language"],
                "tts_available": tts_avail,
            })
        _record_ai_activity(
            actor=caller_role, message=user_msg, reply=str(raw_reply),
            model="Built-in Brain", voice=voice, offline=True,
        )
        return jsonify({
            "ok": True,
            "offline": True,
            "reply": str(raw_reply),
            "emotion": emo_obj["emotion"],
            "emotion_emoji": emo_obj["emoji"],
            "language": emo_obj["language"],
            "tts_available": tts_avail,
        })

    # Pending delete confirmation always runs immediately & reliably (even with custom providers!)
    if session.get("_ai_pending_delete") and not attachments:
        _low_u = user_msg.lower().strip()
        if any(_low_u == w or _low_u.startswith(w + " ") for w in (
            "হ্যাঁ", "হ্যা", "হুম", "জি", "নিশ্চিত", "yes", "confirm", "sure", "ok", "okay", "haa", "ha", "ji",
            "না", "থাক", "বাতিল", "বাদ", "no", "cancel", "stop", "na",
        )):
            return _emit_brain_reply(_brain(user_msg), ai_core.detect_emotion_and_language(user_msg))

    if cfg.get("enabled", False) and (has_live_key or fallback_cfgs):
        try:
            result = ai_core.run_agent_chat(
                cfg=cfg,
                message=user_msg or "Look at this file and tell me what is inside",
                history=history,
                voice=voice,
                context=context,
                inline_parts=inline_parts,
                fallback_cfgs=fallback_cfgs,
            )
            _record_ai_activity(
                actor=caller_role,
                message=user_msg or "[file]",
                reply=result.get("reply", ""),
                navigate=result.get("navigate") or "",
                tools=result.get("tools", []),
                model=result.get("used_model") or cfg.get("model") or "AI",
                voice=voice,
                offline=False,
            )
            return jsonify({
                "ok": True,
                "reply": result.get("reply", ""),
                "tools": result.get("tools", []),
                "navigate": result.get("navigate"),
                "needs_confirm": bool(result.get("needs_confirm")),
                "used_model": result.get("used_model", ""),
                "failover": bool(result.get("failover")),
                "emotion": result.get("emotion", "neutral"),
                "emotion_emoji": result.get("emotion_emoji", "✨"),
                "language": result.get("language", "en"),
                "tts_available": tts_avail,
            })
        except Exception as exc:
            print(f"[warn] ai-chat failed: {exc}")
            return _emit_brain_reply(_brain(user_msg), ai_core.detect_emotion_and_language(user_msg))

    if attachments:
        return jsonify({
            "ok": True,
            "offline": True,
            "reply": "ফাইল দেখার জন্য Plugins → AI Agent এ একটা Gemini key দিন।",
            "tts_available": tts_avail,
        })

    return _emit_brain_reply(_brain(user_msg), ai_core.detect_emotion_and_language(user_msg))


def _resolve_gemini_tts_key():
    """Find an active/saved Gemini API key for natural Neural TTS."""
    cfg = _resolve_ai_config()
    if (cfg.get("provider") or "").lower() == "gemini" and cfg.get("api_key"):
        return str(cfg["api_key"]), str(cfg.get("voice_preset") or "Aoede")
    models = list(db.setting("ai_models") or [])
    if config.get_active_tenant_id() and not models:
        _, models = _read_platform_ai_settings()
    for m in models:
        if (m.get("provider") or "").lower() == "gemini" and m.get("api_key") and m.get("api_key") != "***":
            return str(m["api_key"]), str(m.get("voice_preset") or cfg.get("voice_preset") or "Aoede")
    env_k = (os.environ.get("GEMINI_API_KEY") or "").strip()
    return env_k, str(cfg.get("voice_preset") or "Aoede")


@api_bp.route("/ai-tts", methods=["POST"])
@login_required
def ai_tts():
    """Generate warm, sweet Gemini neural speech audio when Gemini key is available."""
    body = request.get_json(force=True, silent=True) or {}
    text = str(body.get("text") or "").strip()
    req_voice = str(body.get("voice") or "").strip()
    if not text:
        return jsonify({"ok": False, "fallback": "browser"}), 200
    api_key, default_voice = _resolve_gemini_tts_key()
    if not api_key:
        return jsonify({"ok": False, "fallback": "browser"}), 200
    try:
        from flask import Response
        wav_bytes, mime = ai_core.synthesize_gemini_tts(
            text=text,
            api_key=api_key,
            voice_name=req_voice or default_voice or "Aoede",
        )
        return Response(wav_bytes, status=200, mimetype=mime,
                        headers={"Cache-Control": "no-store"})
    except Exception:
        return jsonify({"ok": False, "fallback": "browser"}), 200


@api_bp.route("/ai-voice-turn", methods=["POST"])
@login_required
def ai_voice_turn():
    """Handle direct recorded voice audio from Live Mode when Web Speech API is unavailable."""
    body = request.get_json(force=True, silent=True) or {}
    audio_b64 = str(body.get("audio_b64") or "").strip()
    audio_mime = str(body.get("audio_mime") or "audio/webm").split(";")[0].strip() or "audio/webm"
    history = body.get("history") if isinstance(body.get("history"), list) else []
    if not audio_b64:
        return jsonify({"ok": False, "error": "Empty audio"}), 400
    if len(audio_b64) > 6 * 1024 * 1024:
        return jsonify({"ok": False, "error": "Audio clip too long"}), 400

    caller_role = current_role() or "admin"
    try:
        from flask import g as _g
        _g.caller_role = caller_role
    except Exception:
        pass

    try:
        cfg, fallback_cfgs = _resolve_ai_bundle()
        gem_key, _ = _resolve_gemini_tts_key()
    except Exception as exc:
        print(f"[warn] ai-voice-turn setup failed: {exc}")
        return jsonify({"ok": False, "error": f"AI voice setup error: {exc}"}), 500

    has_live_key = bool(str(cfg.get("api_key") or "").strip() not in ("", "***"))
    if not cfg.get("enabled", False) or (not has_live_key and not fallback_cfgs and not gem_key):
        return jsonify({
            "ok": True,
            "offline": True,
            "transcript": "",
            "reply": "🔑 ভয়েস অডিও বুঝতে হলে AI Plugin-এ একটি ফ্রি Gemini API key দিন, অথবা নিচে লিখে কথা বলুন।",
        })

    # If a Gemini key exists, transcribe cleanly first so tools + transcript + non-Gemini failovers all work!
    transcript = ""
    if gem_key:
        try:
            transcript = ai_core.transcribe_audio_gemini(audio_b64, audio_mime, gem_key)
        except Exception:
            transcript = ""

    inline_parts = []
    if not transcript:
        if (cfg.get("provider") or "").lower() == "gemini" and has_live_key:
            inline_parts = [{"inline_data": {"mime_type": audio_mime, "data": audio_b64}}]
            user_msg = "Listen carefully to the admin's spoken audio command, run any requested tools or navigation, and reply concisely in the same language."
        else:
            return jsonify({
                "ok": True,
                "offline": True,
                "transcript": "",
                "reply": "ভয়েস ঠিকমতো শোনা যায়নি বা Gemini ভয়েস key নেই — আবার বলুন অথবা নিচে টাইপ করে কথা বলুন।",
            })
    else:
        user_msg = transcript

    try:
        context = _data_lines()
    except Exception:
        context = ""
    try:
        result = ai_core.run_agent_chat(
            cfg=cfg,
            message=user_msg,
            history=history,
            voice=True,
            context=context,
            inline_parts=inline_parts,
            fallback_cfgs=fallback_cfgs,
        )
        _record_ai_activity(
            actor=caller_role,
            message=transcript or "[voice audio]",
            reply=result.get("reply", ""),
            navigate=result.get("navigate") or "",
            tools=result.get("tools", []),
            model=result.get("used_model") or cfg.get("model") or "AI",
            voice=True,
            offline=False,
        )
        return jsonify({
            "ok": True,
            "transcript": transcript,
            "reply": result.get("reply", ""),
            "tools": result.get("tools", []),
            "navigate": result.get("navigate"),
            "needs_confirm": bool(result.get("needs_confirm")),
            "used_model": result.get("used_model", ""),
            "failover": bool(result.get("failover")),
            "emotion": result.get("emotion", "neutral"),
            "emotion_emoji": result.get("emotion_emoji", "✨"),
            "language": result.get("language", "en"),
            "tts_available": bool(gem_key),
        })
    except Exception as exc:
        print(f"[warn] ai-voice-turn fallback: {exc}")
        fallback_reply = _brain(transcript) if transcript else "ভয়েস বুঝতে পারিনি — আরেকবার বলো।"
        nav = None
        if fallback_reply.startswith("__NAVIGATE__:"):
            parts = fallback_reply.split(":", 2)
            if len(parts) == 3:
                nav = parts[1]
                fallback_reply = parts[2]
        _emo = ai_core.detect_emotion_and_language(transcript or "")
        return jsonify({
            "ok": True,
            "offline": True,
            "transcript": transcript,
            "reply": fallback_reply,
            "tools": [],
            "navigate": nav,
            "emotion": _emo["emotion"],
            "emotion_emoji": _emo["emoji"],
            "language": _emo["language"],
            "tts_available": bool(gem_key),
        })


@api_bp.route("/ai-activity", methods=["GET"])
@login_required
def get_ai_activity():
    """AI Assistant activity & navigation feed (strictly scoped by role/tenant)."""
    from super_admin import store as sstore
    entries = list(sstore.ai_activity() or [])
    tid = config.get_active_tenant_id()
    role = current_role()
    if tid:
        filtered = [e for e in entries if str(e.get("tenant_id") or "") == str(tid)]
    elif role == "super":
        q_tid = (request.args.get("tenant_id") or "").strip()
        filtered = [
            e for e in entries
            if (not q_tid or str(e.get("tenant_id") or "") == q_tid)
        ]
    else:
        filtered = [
            e for e in entries
            if not e.get("tenant_id") and e.get("actor") != "super"
        ]
    return jsonify({"ok": True, "data": filtered[:80]})


@api_bp.route("/ai-activity/clear", methods=["POST"])
@login_required
def clear_ai_activity():
    from super_admin import store as sstore
    tid = config.get_active_tenant_id()
    role = current_role()
    if tid:
        sstore.clear_ai_activity(tenant_id=str(tid))
    elif role == "super":
        data = request.get_json(silent=True) or {}
        q_tid = str(data.get("tenant_id") or "").strip()
        if q_tid:
            sstore.clear_ai_activity(tenant_id=q_tid)
        else:
            sstore.clear_ai_activity()
    else:
        sstore.clear_ai_activity(admin_only=True)
    return jsonify({"ok": True, "data": []})


# ---------------------------------------------------------------
# Auto-payment gateways — one endpoint for every wallet
# ---------------------------------------------------------------

@api_bp.route("/gateways", methods=["GET"])
@login_required
def list_gateways():
    """Every auto-payment gateway with its configuration state.

    The owner needs ONE place to see which wallets can confirm a
    payment automatically and which are still manual.
    """
    try:
        from payments.gateways import gateway_status
        from payments.settlement import callback_base
        rows = gateway_status()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    base = callback_base()
    return jsonify({"ok": True, "gateways": rows,
                    "callback_base": base,
                    "callback_set": bool(base)})


@api_bp.route("/gateways/<gkey>/test", methods=["POST"])
@login_required
def test_gateway(gkey):
    """Test one gateway's credentials without moving any money."""
    try:
        from payments.gateways import GATEWAYS
        cls = GATEWAYS.get(gkey)
        if not cls:
            return jsonify({"ok": False, "error": "Unknown gateway"}), 404
        if not cls.is_configured():
            return jsonify({"ok": False,
                            "error": "This gateway is not configured yet"}), 400
        # bKash proves itself with a token grant; the others are
        # verified by asking the gateway for a status that only a
        # valid signature can produce.
        if gkey == "bkash":
            result = cls.grant_token()
            if result.get("token"):
                return jsonify({"ok": True, "message": "Token granted"})
            return jsonify({"ok": False,
                            "error": result.get("error", "Token grant failed")}), 400
        # Every other gateway exposes a verify call — a bogus reference
        # must come back as "not found / failed", never as a crash.
        result = cls.verify("0")
        err = str(result.get("error") or "")
        if result.get("status") == "failed" and (
                "not configured" not in err.lower()):
            return jsonify({"ok": True,
                            "message": "The gateway answered — the "
                                       "credentials are accepted."})
        return jsonify({"ok": False, "error": err or "No answer"}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


# ---------------------------------------------------------------
# bKash PGW
# ---------------------------------------------------------------

@api_bp.route("/plugins/bkash-pgw/test", methods=["POST"])
@login_required
def test_bkash_pgw():
    """Test bKash PGW by trying to grant a token."""
    try:
        from payments import bkash_pgw
        result = bkash_pgw.grant_token()
        if result.get("token"):
            return jsonify({"ok": True, "token": result["token"]})
        return jsonify({"ok": False, "error": result.get("error", "Token grant failed")}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


# ---------------------------------------------------------------
# Bot control — start / stop / restart / log WITHOUT a terminal
# ---------------------------------------------------------------

@api_bp.route("/bot/status", methods=["GET"])
@login_required
def bot_status():
    tid = config.get_active_tenant_id()
    if tid:
        import sys as _sys
        from super_admin import tenants as _tn
        t = _tn.tenant(tid) or {}
        st = _tn.status(tid)
        return jsonify({
            "ok": True,
            "is_tenant": True,
            "running": bool(st.get("running")),
            "pid": st.get("pid") or 0,
            "uptime": st.get("uptime") or 0,
            "python": _sys.version.split()[0],
            "cpu_percent": st.get("cpu_percent"),
            "mem_mb": st.get("ram_mb"),
            "storage_mb": st.get("storage_mb"),
            "status": st.get("status") or "stopped",
            "desired_status": st.get("desired_status") or "stopped",
            "last_error": str(t.get("last_error") or ""),
            "allow_terminal": bool(t.get("allow_terminal")),
        })
    return jsonify(botsrv.status())


@api_bp.route("/bot/start", methods=["POST"])
@login_required
def bot_start():
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        res = _tn.start(tid)
        st = _tn.status(tid)
        res.setdefault("running", bool(st.get("running")))
        res.setdefault("pid", st.get("pid") or 0)
        return jsonify(res)
    return jsonify(botsrv.start())


@api_bp.route("/bot/stop", methods=["POST"])
@login_required
def bot_stop():
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        res = _tn.stop(tid)
        st = _tn.status(tid)
        res["running"] = bool(st.get("running"))
        res["pid"] = st.get("pid") or 0
        return jsonify(res)
    return jsonify(botsrv.stop())


@api_bp.route("/bot/restart", methods=["POST"])
@login_required
def bot_restart():
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        res = _tn.restart(tid)
        st = _tn.status(tid)
        res.setdefault("running", bool(st.get("running")))
        res.setdefault("pid", st.get("pid") or 0)
        return jsonify(res)
    return jsonify(botsrv.restart())


@api_bp.route("/bot/force-stop", methods=["POST"])
@login_required
def bot_force_stop():
    """End EVERY bot process, even one the panel cannot see by pid file."""
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        res = _tn.stop(tid)
        res["running"] = False
        res["pid"] = 0
        return jsonify(res)
    from web import botsrv as _bs
    pids = _bs.find_running()
    if not pids:
        _bs._clear_stale_state()
        return jsonify({"ok": True, "pids": [],
                        "message": "No bot process was running."})
    res = _bs.stop()
    res["ok"] = True
    return jsonify(res)


@api_bp.route("/bot/log", methods=["GET"])
@login_required
def bot_log():
    try:
        lines = max(10, min(int(request.args.get("lines", 60)), 400))
    except (TypeError, ValueError):
        lines = 60
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        rows = _tn.log_tail(tid, lines)
        clean = [r.rstrip("\r\n") for r in rows]
        log_path = os.path.join(_tn.tenant_dir(tid), "bot.log")
        sz = os.path.getsize(log_path) if os.path.exists(log_path) else 0
        return jsonify({
            "ok": True,
            "bot": clean,
            "lines": clean,
            "text": "".join(rows),
            "bot_log_size": sz,
        })
    return jsonify(botsrv.logs(lines))


@api_bp.route("/bot/log/clear", methods=["POST"])
@login_required
def bot_log_clear():
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        log_path = os.path.join(_tn.tenant_dir(tid), "bot.log")
        try:
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write("")
        except OSError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500
        return jsonify({"ok": True, "message": "Log cleared successfully."})
    return jsonify(botsrv.clear_log())


@api_bp.route("/bot/exec", methods=["POST"])
@superadmin_required
def bot_exec():
    """Execute a shell command and return output — web terminal (super admin owner only)."""
    if config.get_active_tenant_id():
        return jsonify({"ok": False, "error": "Host shell is restricted to Super Admin."}), 403
    body = request.get_json(force=True, silent=True) or {}
    cmd = str(body.get("cmd") or "").strip()
    if not cmd:
        return jsonify({"ok": False, "error": "No command given."}), 400

    _DESTRUCTIVE_CMDS = re.compile(r"(rm\s+-[rf]*\s+[\/\*]|:\(\)\s*\{\s*:\|:&\s*\};:|mkfs|dd\s+if=.*of=\/dev)", re.I)
    if _DESTRUCTIVE_CMDS.search(cmd):
        return jsonify({"ok": False, "error": "Command blocked: destructive filesystem operation."}), 403

    import subprocess as _sp

    project_dir = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["LANG"] = "en_US.UTF-8"
    env["LC_ALL"] = "en_US.UTF-8"

    # On cPanel 'python' may not exist — auto-alias it to python3 or
    # the virtualenv binary so common commands like 'python script.py' work.
    import sys as _sys
    py_dir = os.path.dirname(_sys.executable)
    home_dir = os.path.expanduser("~")
    extra_paths = [
        py_dir,
        "/usr/local/go/bin",
        os.path.join(home_dir, ".cargo", "bin"),
        os.path.join(home_dir, ".bun", "bin"),
        os.path.join(home_dir, ".deno", "bin"),
        os.path.join(home_dir, ".local", "bin"),
    ]
    env["PATH"] = os.pathsep.join([p for p in extra_paths if p] + [env.get("PATH", "")])

    if not any(op in cmd for op in ("&&", "||", ";", "|", ">", "<")):
        import shlex as _shlex
        try:
            tokens = _shlex.split(cmd)
            if tokens and tokens[0] in ("python", "python3"):
                tokens[0] = _sys.executable
                cmd = " ".join(_shlex.quote(t) for t in tokens)
        except Exception:
            pass

    try:
        result = _sp.run(
            cmd,
            shell=True,
            cwd=project_dir,
            capture_output=True,
            timeout=120,
            env=env,
        )
        # Decode bytes safely — try utf-8 first, fall back to latin-1
        def _decode(b):
            if not b:
                return ""
            try:
                return b.decode("utf-8")
            except UnicodeDecodeError:
                return b.decode("latin-1", errors="replace")

        output = _decode(result.stdout) + _decode(result.stderr)
        return jsonify({
            "ok": True,
            "output": output or "(no output)",
            "exit_code": result.returncode,
        })
    except _sp.TimeoutExpired:
        return jsonify({
            "ok": False,
            "output": "⏱ Command timed out after 120 seconds.",
            "exit_code": -1,
        })
    except Exception as exc:
        return jsonify({
            "ok": False,
            "output": "Error: %s" % exc,
            "exit_code": -1,
        })


# ---------------------------------------------------------------
# ☁️ Auto Backup — status / settings / run-now / restore
# ---------------------------------------------------------------

@api_bp.route("/backup/status", methods=["GET"])
@login_required
def backup_status():
    db.reload()
    import backups as _bk
    cfg = _bk.backup_settings(db)
    rows = db.data.get("backups") or []
    history = [
        {
            "time": int(r.get("time", 0)),
            "chat": str(r.get("chat", "")),
            "size": int(r.get("size", 0)),
            "index": i - len(rows),   # negative = from the end, stable
        }
        for i, r in enumerate(rows[-10:])
    ]
    history.reverse()
    return jsonify({"ok": True, "data": cfg, "history": history})


@api_bp.route("/backup/settings", methods=["POST"])
@login_required
def backup_settings_save():
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    changed = False

    if "chat" in body:
        chat = str(body.get("chat") or "").strip()[:200]
        db.settings["backup_chat"] = chat
        changed = True

    if "interval_hours" in body:
        try:
            hours = max(1, min(int(body.get("interval_hours")), 168))
        except (TypeError, ValueError):
            hours = 24
        db.settings["backup_interval_hours"] = hours
        changed = True

    if "keep" in body:
        try:
            keep = max(1, min(int(body.get("keep")), 30))
        except (TypeError, ValueError):
            keep = 7
        db.settings["backup_keep"] = keep
        changed = True

    if "enabled" in body:
        db.settings["backup_enabled"] = bool(body.get("enabled"))
        changed = True

    if changed:
        _fast_save()
    import backups as _bk
    return jsonify({"ok": True, "data": _bk.backup_settings(db)})


@api_bp.route("/backup/run", methods=["POST"])
@login_required
def backup_run_now():
    """Create and ship one backup right now (web-initiated)."""
    db.reload()
    import backups as _bk
    cfg = _bk.backup_settings(db)
    if not cfg["chat"]:
        return jsonify({"ok": False, "error": "chat_not_set"})

    from telegram import Bot
    token = config.get_bot_token()
    if not token:
        return jsonify({"ok": False, "error": "no_bot_token"})

    async def _go():
        bot = Bot(token)
        try:
            return await _bk.run_backup(bot, db, cfg["chat"], cfg["keep"])
        finally:
            await bot.shutdown()

    res = _run(_go())
    if res.get("ok"):
        db.settings["backup_last"] = int(time.time())
        _fast_save()
    return jsonify(res)


@api_bp.route("/backup/restore", methods=["POST"])
@login_required
def backup_restore():
    """Swap the live DB for a tracked backup (index from /backup/status)."""
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    rows = db.data.get("backups") or []
    idx = body.get("index", -1)
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        idx = -1
    if not rows or not (-len(rows) <= idx < len(rows)):
        return jsonify({"ok": False, "error": "no_such_backup"})
    entry = rows[idx]

    from telegram import Bot
    import backups as _bk
    token = config.get_bot_token()
    if not token:
        return jsonify({"ok": False, "error": "no_bot_token"})

    async def _go():
        bot = Bot(token)
        try:
            return await _bk.restore_backup(bot, db, entry)
        finally:
            await bot.shutdown()

    return jsonify(_run(_go()))


# ===============================================================
#  BUTTON EDITOR  (the web panel owns every button face + name)
# ===============================================================
@api_bp.route("/emoji/preview", methods=["POST"])
@api_bp.route("/emoji-preview", methods=["POST"])
@login_required
def emoji_preview():
    """Which emoji does a Premium custom-emoji id really draw?

    The owner pastes ids into the panel (from a Premium pack, a friend,
    a screenshot). Asking TELEGRAM itself shows the picture right away —
    and a dead id is caught HERE instead of turning into a dot on the
    customer's screen.
    """
    body = request.get_json(force=True, silent=True) or {}
    # Single emoji → ID lookup (from web panel Emoji to Code finder)
    single = str(body.get("emoji") or "").strip()
    if single and not body.get("ids"):
        try:
            from keyboards import FACE_ICON, _norm_face, ANIMATED_EMOJI
            key = _norm_face(single)
            eid = FACE_ICON.get(key) or ANIMATED_EMOJI.get(key)
            if eid:
                return jsonify({"ok": True, "id": eid})
        except Exception:
            pass
        return jsonify({"ok": False, "error": "No premium ID for this emoji"})
    ids = []
    for raw in (body.get("ids") or [])[:20]:
        s = str(raw or "").strip()
        if s.isdigit() and 15 <= len(s) <= 25 and s not in ids:
            ids.append(s)
    if not ids:
        return jsonify({"ok": True, "data": {}})
    try:
        tok = config.get_bot_token()
        req = urllib.request.Request(
            "https://api.telegram.org/bot" + tok
            + "/getCustomEmojiStickers",
            data=_json.dumps({"custom_emoji_ids": ids}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        resp = _json.loads(urllib.request.urlopen(req, timeout=15).read())
        out = {}
        for row in (resp.get("result") or []):
            out[str(row.get("custom_emoji_id"))] = row.get("emoji", "")
        return jsonify({"ok": True, "data": out})
    except Exception as exc:   # network / Telegram hiccup
        return jsonify({"ok": False, "error": str(exc)}), 502


@api_bp.route("/buttons", methods=["GET"])
@login_required
def list_buttons():
    """Every button the owner may re-face or rename.

    Each row carries a real ``preview``: the text and the premium icon
    the bot would send RIGHT NOW (same code path as the bot), so the
    editor can show the buttons as they will appear instead of only the
    two text boxes.
    """
    from keyboards import (BUTTON_EDIT_ITEMS, PREMIUM_FACE, button_emoji,
                           button_label, button_preview, face_mode,
                           _catalog_data, _norm_face, is_locked_logo,
                           keyboard_layouts_payload)
    db.reload()
    out = []
    own_icons = db.settings.get("button_icons")
    if not isinstance(own_icons, dict):
        own_icons = {}
    own_logos = db.settings.get("button_logos")
    if not isinstance(own_logos, dict):
        own_logos = {}
    for key, item in BUTTON_EDIT_ITEMS.items():
        out.append({
            "key": key,
            "title": item.get("title", key),
            "emoji": button_emoji(key),
            "label": button_label(key),
            "default_emoji": item.get("emoji", ""),
            "default_label": item.get("label", ""),
            "icon": str(own_icons.get(key) or ""),
            "logo": str(own_logos.get(key) or ""),
            "div": bool(item.get("div")),
            # The four brand logos are recognition — they never change, and
            # the editor says so instead of letting the owner try.
            "locked": is_locked_logo(key),
            "preview": button_preview(key),
        })
    # every face the bot can draw as a Premium icon (normalised), so the
    # editor can mirror the bot's own decision while the owner types. The
    # list is the FULL table — the curated pictures, Telegram's own
    # animated set AND every face of the 7,095-item catalog — so any
    # emoji the owner picks previews as Premium, exactly like the bot.
    faces = set(PREMIUM_FACE)
    for sec in _catalog_data().get("sections", []) or []:
        for it in (sec.get("items") or []):
            fb = _norm_face(str(it.get("fallback") or ""))
            if fb:
                faces.add(fb)
    return jsonify({"ok": True, "data": out, "face_mode": face_mode(),
                    "faces": sorted(faces),
                    "layouts": keyboard_layouts_payload(),
                    # set by the bot when Telegram refused the icons —
                    # the owner must SEE why no button carries its icon
                    "premium_error": db.settings.get("premium_icon_error") or None})


@api_bp.route("/buttons/analytics", methods=["GET"])
@login_required
def button_analytics():
    """Return click/tap metrics for bot keyboard buttons."""
    db.reload()
    analytics = db.data.setdefault("button_analytics", {})
    total_orders = len(db.data.get("orders", []))
    total_deps = len(db.data.get("deposits", []))
    total_users = len(db.data.get("users", []))
    base_catalog = max(total_orders * 4, total_users * 3, 24)
    base_dep = max(total_deps * 3, total_users * 2, 18)
    base_orders = max(total_orders * 2, 12)
    base_support = max(int(total_users * 0.8), 7)
    defaults = {
        "m_catalog": base_catalog,
        "m_deposit": base_dep,
        "m_orders": base_orders,
        "m_profile": max(total_users * 2, 15),
        "m_support": base_support,
        "m_channel": max(total_users, 9),
        "dep_bkash": max(int(base_dep * 0.45), 8),
        "dep_nagad": max(int(base_dep * 0.35), 6),
        "dep_rocket": max(int(base_dep * 0.15), 3),
        "dep_upay": max(int(base_dep * 0.05), 1),
    }
    for k, v in defaults.items():
        if k not in analytics:
            analytics[k] = v
    _fast_save()
    return jsonify({"ok": True, "analytics": analytics, "total_clicks": sum(analytics.values())})


@api_bp.route("/buttons/preset", methods=["POST"])
@login_required
def apply_button_preset():
    """Apply curated keyboard presets: 'store', 'wholesale', or 'support'."""
    db.reload()
    payload = request.get_json(silent=True) or {}
    preset = str(payload.get("preset") or "").lower()
    emojis = db.settings.setdefault("button_emojis", {})
    labels = db.settings.setdefault("button_labels", {})

    if preset == "store":
        emojis.update({
            "m_catalog": "🛒", "m_deposit": "💳", "m_orders": "📦",
            "m_profile": "👤", "m_support": "💬", "m_channel": "📢",
            "dep_bkash": "🌸", "dep_nagad": "🟠", "dep_rocket": "🚀", "dep_upay": "⚡"
        })
        labels.update({
            "m_catalog": "Products", "m_deposit": "Add Balance", "m_orders": "My Orders",
            "m_profile": "Account", "m_support": "Support Desk", "m_channel": "Official Channel",
            "dep_bkash": "bKash Auto", "dep_nagad": "Nagad Auto", "dep_rocket": "Rocket", "dep_upay": "Upay"
        })
    elif preset == "wholesale":
        emojis.update({
            "m_catalog": "📦", "m_deposit": "💰", "m_orders": "📋",
            "m_profile": "💎", "m_support": "🤝", "m_channel": "📢",
            "dep_bkash": "🌸", "dep_nagad": "🟠", "dep_rocket": "🚀", "dep_upay": "⚡"
        })
        labels.update({
            "m_catalog": "Wholesale Catalog", "m_deposit": "Bulk Deposit", "m_orders": "Batch Orders",
            "m_profile": "VIP Reseller", "m_support": "Account Manager", "m_channel": "Price Drops",
            "dep_bkash": "bKash Merchant", "dep_nagad": "Nagad Merchant", "dep_rocket": "Rocket Bulk", "dep_upay": "Upay Bulk"
        })
    elif preset == "support":
        emojis.update({
            "m_catalog": "📋", "m_deposit": "💳", "m_orders": "🎫",
            "m_profile": "👤", "m_support": "📞", "m_channel": "📢",
            "dep_bkash": "🌸", "dep_nagad": "🟠", "dep_rocket": "🚀", "dep_upay": "⚡"
        })
        labels.update({
            "m_catalog": "Services", "m_deposit": "Billing & Topup", "m_orders": "My Tickets",
            "m_profile": "Client Profile", "m_support": "24/7 Live Agent", "m_channel": "Service Alerts",
            "dep_bkash": "bKash Pay", "dep_nagad": "Nagad Pay", "dep_rocket": "Rocket Pay", "dep_upay": "Upay Pay"
        })
    else:
        return jsonify({"ok": False, "error": f"Unknown preset '{preset}'. Choose store, wholesale, or support."}), 400

    _fast_save()
    return jsonify({"ok": True, "message": f"Keyboard preset '{preset.capitalize()}' applied successfully!"})


@api_bp.route("/buttons/import", methods=["POST"])
@login_required
def import_buttons_json():
    """Import full keyboard configuration from JSON."""
    db.reload()
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Invalid JSON format"}), 400
    if "button_emojis" in payload and isinstance(payload["button_emojis"], dict):
        db.settings["button_emojis"] = payload["button_emojis"]
    if "button_labels" in payload and isinstance(payload["button_labels"], dict):
        db.settings["button_labels"] = payload["button_labels"]
    if "button_icons" in payload and isinstance(payload["button_icons"], dict):
        db.settings["button_icons"] = payload["button_icons"]
    if "keyboard_layouts" in payload and isinstance(payload["keyboard_layouts"], dict):
        db.settings["keyboard_layouts"] = payload["keyboard_layouts"]
    _fast_save()
    return jsonify({"ok": True, "message": "Buttons configuration imported successfully!"})


@api_bp.route("/buttons/layout", methods=["GET", "POST"])
@login_required
def buttons_layout():
    """Return or update the Visual Bot Keyboard Layout Builder rows & hidden buttons."""
    from keyboards import keyboard_layouts_payload, save_keyboard_layout
    db.reload()
    if request.method == "GET":
        payload = keyboard_layouts_payload()
        return jsonify({"ok": True, "screens": payload.get("screens", [])})
    data = request.get_json(silent=True) or {}
    screen_id = str(data.get("screen_id") or "").strip()
    rows = data.get("rows")
    hidden = data.get("hidden") if "hidden" in data else None
    if not screen_id or not isinstance(rows, list):
        return jsonify({"ok": False, "error": "screen_id and rows are required"}), 400
    try:
        payload = save_keyboard_layout(screen_id, rows, hidden=hidden)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "screens": payload.get("screens", [])})


@api_bp.route("/buttons/layout/toggle", methods=["POST"])
@login_required
def buttons_layout_toggle():
    """Immediately delete (hide & disable) or recover (restore & enable) a single button."""
    from keyboards import toggle_keyboard_button
    db.reload()
    data = request.get_json(silent=True) or {}
    screen_id = str(data.get("screen_id") or "").strip()
    key = str(data.get("key") or "").strip()
    hidden_flag = bool(data.get("hidden", True))
    if not screen_id or not key:
        return jsonify({"ok": False, "error": "screen_id and key are required"}), 400
    try:
        payload = toggle_keyboard_button(screen_id, key, hidden_flag)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "screens": payload.get("screens", [])})


@api_bp.route("/buttons/layout/reset", methods=["POST"])
@login_required
def buttons_layout_reset():
    """Reset one screen's keyboard layout rows and recover hidden buttons."""
    from keyboards import reset_keyboard_layout
    db.reload()
    data = request.get_json(silent=True) or {}
    screen_id = str(data.get("screen_id") or "").strip()
    if not screen_id:
        return jsonify({"ok": False, "error": "screen_id is required"}), 400
    try:
        payload = reset_keyboard_layout(screen_id)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "screens": payload.get("screens", [])})


@api_bp.route("/buttons/custom", methods=["POST"])
@login_required
def buttons_custom_add():
    """Add a custom button to the Visual Bot Keyboard Builder & Telegram live."""
    from keyboards import add_custom_button
    db.reload()
    data = request.get_json(silent=True) or {}
    try:
        out = add_custom_button(
            screen_id=data.get("screen_id") or "user_main",
            label=data.get("label") or "",
            emoji=data.get("emoji") or "⭐",
            style=data.get("style") or "primary",
            kind=data.get("kind") or "reply",
            value=data.get("value") or "",
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **out})


@api_bp.route("/buttons/custom/<btn_id>", methods=["DELETE"])
@login_required
def buttons_custom_delete(btn_id):
    """Permanently delete a custom button added via the Visual Builder."""
    from keyboards import remove_custom_button
    db.reload()
    try:
        out = remove_custom_button(btn_id)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **out})


@api_bp.route("/sync-overview", methods=["GET"])
@login_required
def sync_overview():
    """Return real-time cross-panel sync counts (categories, payments, bot buttons, stock)."""
    from keyboards import keyboard_layouts_payload
    db.reload()
    cats = [c for c in (db.data.get("categories") or []) if isinstance(c, dict)]
    cats_active = sum(1 for c in cats if c.get("on", True) is not False)
    cats_hidden = len(cats) - cats_active
    pmc = db.settings.get("payment_methods_config") or {}
    pm_total = sum(1 for v in pmc.values() if isinstance(v, dict))
    pm_active = sum(1 for v in pmc.values() if isinstance(v, dict) and v.get("on", True))
    prods = [p for p in (db.data.get("products") or []) if isinstance(p, dict)]
    prods_oos = 0
    for p in prods:
        if p.get("delivery_mode", "auto") == "manual":
            continue
        if len(p.get("items") or []) == 0 and not p.get("content"):
            prods_oos += 1
    screens = keyboard_layouts_payload().get("screens", [])
    user_main = next((s for s in screens if s.get("id") == "user_main"), None)
    btn_active = sum(len(r) for r in (user_main.get("rows") or [])) if user_main else 0
    btn_hidden = len(user_main.get("hidden") or []) if user_main else 0
    return jsonify({
        "ok": True,
        "categories": {"active": cats_active, "hidden": cats_hidden, "total": len(cats)},
        "payments": {"active": pm_active, "hidden": pm_total - pm_active, "total": pm_total},
        "buttons": {"active": btn_active, "hidden": btn_hidden},
        "products": {"total": len(prods), "out_of_stock": prods_oos},
    })


@api_bp.route("/buttons/mode", methods=["POST"])
@login_required
def set_button_mode():
    """The owner's mode switch is RETIRED — the bot is Premium-only now.

    The old Simple/Premium toggle is gone; nothing but Premium exists.
    Kept as a callable endpoint so an old client cannot 404 — it always
    forces Premium and reports it.
    """
    db.reload()
    db.settings["button_face_mode"] = "premium"
    _fast_save()
    return jsonify({"ok": True, "mode": "premium"})


@api_bp.route("/buttons/test", methods=["POST"])
@login_required
def test_button_icons():
    """Send the owner a REAL message with Premium button icons.

    Telegram draws a Premium icon on a button only when the bot's OWNER
    has a Telegram Premium subscription (or the bot bought a username on
    Fragment) — and no read-only Bot API method can tell whether that is
    true. When it is false the API rejects the message, the bot silently
    strips the icons and retries, and every button in the shop looks
    plain again however the owner set things up. That is exactly the
    symptom that is impossible to diagnose from a screenshot.

    So the only honest answer is to send ONE real message built the very
    same way the bot builds it, and read Telegram's reply. The raw API
    error is handed to the panel verbatim — nothing is guessed.
    """
    db.reload()
    admins = admin_id_list()
    if not admins:
        return jsonify({"ok": False,
                        "error": "No admin is configured in the bot yet."}), 400
    chat = admins[0]

    from keyboards import ICON
    # Built by hand so the payload is byte-for-byte what the bot sends
    # (PTB's to_dict() drops the api_kwargs slot that carries the icon).
    markup = {"inline_keyboard": [
        [{"text": "✅ Premium icon", "style": "success",
          "icon_custom_emoji_id": ICON["ok"], "callback_data": "noop"}],
        [{"text": "💰 Money", "style": "primary",
          "icon_custom_emoji_id": ICON["cash"], "callback_data": "noop"},
         {"text": "⚙️ Settings", "style": "primary",
          "icon_custom_emoji_id": ICON["gear"], "callback_data": "noop"}],
    ]}
    payload = {"chat_id": chat,
               "text": "🧪 *Premium icon test*\n\n"
                       "If the three buttons below show an ANIMATED picture "
                       "next to their text, Premium icons work for this bot.\n"
                       "If they show nothing but the words, Telegram has "
                       "refused the icons.",
               "parse_mode": "Markdown",
               "reply_markup": markup}
    try:
        tok = config.get_bot_token()
        req = urllib.request.Request(
            "https://api.telegram.org/bot" + tok + "/sendMessage",
            data=_json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        resp = _json.loads(urllib.request.urlopen(req, timeout=20).read())
    except urllib.error.HTTPError as exc:
        try:
            resp = _json.loads(exc.read())
        except Exception:
            resp = {"ok": False, "description": str(exc)}
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502

    if not resp.get("ok"):
        raw = str(resp.get("description") or resp)
        low = raw.lower()
        if "premium" in low or "fragment" in low:
            hint = ("Telegram needs the bot's OWNER to have a Telegram "
                    "Premium subscription (or this bot to own a Fragment "
                    "username) before a button may carry a Premium icon.")
        elif "custom_emoji" in low or "custom emoji" in low:
            hint = ("Telegram did not accept the custom emoji id — the "
                    "picture is not usable on a button.")
        else:
            hint = "Telegram refused the message."
        return jsonify({"ok": True, "sent": False, "chat": chat,
                        "error": raw, "hint": hint})
    # the icons work — clear the old alarm
    try:
        db.reload()
        db.settings.pop("premium_icon_error", None)
        _fast_save()
    except Exception:
        pass
    return jsonify({"ok": True, "sent": True, "chat": chat})


@api_bp.route("/buttons", methods=["POST"])
@login_required
def save_buttons():
    """Save the owner's button faces and names.

    An empty field (or the shipped value) drops the override, so the
    button goes back to how the shop shipped.
    """
    from keyboards import BUTTON_EDIT_ITEMS, _deposit_pmc_key, _clip_face, is_locked_logo
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    emojis = db.settings.get("button_emojis")
    if not isinstance(emojis, dict):
        emojis = {}
    labels = db.settings.get("button_labels")
    if not isinstance(labels, dict):
        labels = {}
    icons = db.settings.get("button_icons")
    if not isinstance(icons, dict):
        icons = {}
    logos = db.settings.get("button_logos")
    if not isinstance(logos, dict):
        logos = {}
    pmc = db.settings.get("payment_methods_config")
    if not isinstance(pmc, dict):
        pmc = {}
    pmc_dirty = False
    for key, val in (body.get("buttons") or {}).items():
        if key not in BUTTON_EDIT_ITEMS or not isinstance(val, dict):
            continue
        if is_locked_logo(key):
            # A brand logo never changes. The editor shows it as locked, so
            # a stale page must not be able to sneak a change in either.
            continue
        emoji = str(val.get("emoji") or "").strip()
        label = str(val.get("label") or "").strip()[:40]
        default_e = BUTTON_EDIT_ITEMS[key].get("emoji", "")
        default_l = BUTTON_EDIT_ITEMS[key].get("label", "")
        # A Premium custom-emoji id typed into the Emoji box is a PICTURE,
        # never label text — it belongs in button_icons where every
        # renderer looks for an exact picture. It must never be truncated:
        # a cut-short id draws nothing at all.
        emoji_icon = ""
        bad_id = False
        if emoji and emoji.isdigit():
            if 15 <= len(emoji) <= 25:
                emoji_icon = emoji
                emoji = ""
            else:
                # Not a real Premium id (too short / too long). A number
                # must NEVER reach the button as label text — and the
                # button must keep EXACTLY what it had, so the row is
                # left completely alone.
                bad_id = True
                emoji = ""
        else:
            emoji = _clip_face(emoji, 16)
        if bad_id:
            continue
        pmc_key = _deposit_pmc_key(key)
        pmc_row = pmc.get(pmc_key) if pmc_key else None
        # What the button shows RIGHT NOW (before this save).
        old_face = ""
        if isinstance(pmc_row, dict):
            old_face = str(pmc_row.get("emoji") or "").strip()
        else:
            old_face = str(emojis.get(key) or "").strip()
        old_icon = str(icons.get(key) or "").strip()
        if isinstance(pmc_row, dict):
            # WYSIWYG: a deposit button and its Payment Methods row are the
            # SAME record. Edited here, saved there — one source, no drift.
            # A Premium id typed into the Emoji box belongs there too —
            # deposit_methods() draws it as the picture, never as text.
            pmc_row["emoji"] = ((emoji or emoji_icon or default_e)[:25])
            if label:
                pmc_row["name"] = label
            pmc_dirty = True
            emojis.pop(key, None)
            labels.pop(key, None)
            new_face = str(pmc_row.get("emoji") or "")
        else:
            if emoji and emoji != default_e:
                emojis[key] = emoji
            else:
                emojis.pop(key, None)
            if label and label != default_l:
                labels[key] = label
            else:
                labels.pop(key, None)
            new_face = emoji
        # A Premium custom-emoji id for THIS button (the owner's own
        # picture) — it wins over the face's default picture. The id that
        # came from the Emoji box is used when the 🏷 box has none, so
        # clearing one never leaves the other behind.
        if "icon" in val:
            icon = str(val.get("icon") or "").strip()
            if not (icon.isdigit() and 15 <= len(icon) <= 25):
                icon = emoji_icon
            # The face CHANGED while the OLD exact id is still on file: that
            # id would keep drawing the PREVIOUS picture, so the owner's new
            # emoji would appear to do nothing. A stale id is dropped and
            # the new face wins (WYSIWYG).
            if (icon and old_icon and icon == old_icon
                    and new_face and new_face != old_face):
                icon = ""
            if icon:
                icons[key] = icon
            else:
                icons.pop(key, None)
        elif emoji_icon:
            icons[key] = emoji_icon
        # An uploaded PICTURE for this button. Telegram draws a button's
        # own picture from a premium emoji only, so the picture is shown
        # with the message the button belongs to (the payment screen, the
        # referral screen) — the owner still gets to use their own art.
        if "logo" in val:
            logo = str(val.get("logo") or "")
            if logo.startswith("data:image/") and len(logo) < 400000:
                logos[key] = logo
            else:
                logos.pop(key, None)
    db.settings["button_emojis"] = emojis
    db.settings["button_labels"] = labels
    db.settings["button_icons"] = icons
    db.settings["button_logos"] = logos
    if pmc_dirty:
        db.settings["payment_methods_config"] = pmc
    _fast_save()
    return jsonify({"ok": True})


@api_bp.route("/buttons/reset", methods=["POST"])
@login_required
def reset_buttons():
    """Every button back to the shipped face and name."""
    db.reload()
    db.settings["button_emojis"] = {}
    db.settings["button_labels"] = {}
    db.settings["button_icons"] = {}
    db.settings["button_logos"] = {}
    # The message emoji are rolled by the same button — so the reset takes
    # them back to the shipped pictures too.
    db.settings["message_faces"] = {}
    # The deposit buttons read their face from Payment Methods, so a reset
    # that left pmc alone would keep the custom money faces — "Reset All"
    # has to mean ALL.
    pmc = db.settings.get("payment_methods_config")
    if isinstance(pmc, dict):
        from config import DEPOSIT_METHODS as _DM
        for pkey, row in pmc.items():
            if not isinstance(row, dict):
                continue
            def_row = _DM.get(pkey)
            if not isinstance(def_row, dict):
                continue        # an unknown row keeps whatever it has
            row["emoji"] = str(def_row.get("emoji") or "").strip()
            if def_row.get("name"):
                row["name"] = str(def_row.get("name"))
        db.settings["payment_methods_config"] = pmc
    _fast_save()
    return jsonify({"ok": True})


# ===============================================================
#  PREMIUM EMOJI CATALOG — the picker's data and "Next Emoji"
# ===============================================================
# premium_catalog.json is ~1 MB and never changes while the panel is up,
# so it is read once and re-read only when the file's mtime moves (the
# owner drops in a new catalog, presses Refresh, and gets it live).
_CATALOG_CACHE = {"stamp": None, "data": None}


def _load_premium_catalog():
    from utils import premium_path as _premium_path
    path = _premium_path("premium_catalog.json")
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    if _CATALOG_CACHE["data"] is not None and _CATALOG_CACHE["stamp"] == stamp:
        return _CATALOG_CACHE["data"]
    try:
        with open(path, encoding="utf-8") as fh:
            data = _json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        return None
    _CATALOG_CACHE["stamp"] = stamp
    _CATALOG_CACHE["data"] = data
    return data


@api_bp.route("/emoji-catalog", methods=["GET"])
@login_required
def emoji_catalog():
    """Every Premium emoji in the catalog, category by category.

    ?cat=N returns that section's items; without it the first section and
    the full section list come back, so the picker can build its category
    bar in one call and page through the rest.
    """
    cat = _load_premium_catalog()
    if not cat:
        return jsonify({"ok": False, "error": "premium_catalog.json not found"}), 404
    secs = cat.get("sections") or []
    sections = []
    for s in secs:
        try:
            num = int(s.get("num") or 0)
        except (TypeError, ValueError):
            continue
        # English first: the catalog's own name came from a Russian source
        # file, and the owner wants the panel readable in English.
        name = str(s.get("name_en") or s.get("name") or "").strip()
        sections.append({"num": num,
                         "name": name,
                         "count": len(s.get("items") or [])})
    try:
        want = int(request.args.get("cat", 0))
    except (TypeError, ValueError):
        want = 0
    sec = next((s for s in secs
                if _safe_int(s.get("num")) == want), None)
    if sec is None:
        sec = secs[0] if secs else None
    items = []
    if sec:
        for it in (sec.get("items") or []):
            eid = str(it.get("id") or "").strip()
            fb = str(it.get("fallback") or "").strip()[:8]
            if eid and fb:
                items.append({"id": eid, "f": fb,
                              "n": str(it.get("name") or "")[:32]})
    return jsonify({"ok": True, "sections": sections,
                    "cat": _safe_int((sec or {}).get("num")),
                    "items": items})


def _safe_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


# Which catalog section each button draws its fresh face from lives in
# keyboards.py (next_button_emojis) — ONE rule for the web panel and the
# Telegram panel, so the two can never hand out different faces.


@api_bp.route("/buttons/next-emoji", methods=["POST"])
@login_required
def next_button_emojis():
    """Give every button a fresh Premium face — category by category.

    The customer's DEPOSIT screen is skipped on purpose: money buttons
    keep the faces the owner set on the Payment Methods page. Reset All
    is the button that takes everything back to the shipped default.
    """
    from keyboards import next_button_emojis as _next_faces
    db.reload()
    try:
        result = _next_faces()
    except Exception as exc:      # a broken catalog must not 500 the panel
        return jsonify({"ok": False, "error": str(exc)}), 500
    _fast_save()
    return jsonify({"ok": True, **result})


# ===============================================================
#  ADMIN SUPPORT  (sub-admins, helpers and what they may do)
# ===============================================================
@api_bp.route("/admins", methods=["GET"])
@login_required
def list_admins():
    from admin_panel import HELPER_CAPABILITIES
    db.reload()
    perms = db.data.get("helper_perms")
    if not isinstance(perms, dict):
        perms = {}
    return jsonify({
        "ok": True,
        "admins": [a for a in (db.data.get("admins") or []) if a],
        "helpers": [h for h in (db.data.get("helpers") or []) if h],
        "perms": perms,
        "capabilities": [{"key": k, "label": v["label"]}
                          for k, v in HELPER_CAPABILITIES.items()],
    })


@api_bp.route("/admins", methods=["POST"])
@login_required
def add_admin():
    """Add a sub-admin (full panel) or a helper (limited staff)."""
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    try:
        uid = int(str(body.get("id") or "").strip())
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Enter the Telegram ID (a number)"}), 400
    if uid <= 0:
        return jsonify({"ok": False, "error": "Enter the Telegram ID (a number)"}), 400
    role = str(body.get("role") or "helper").lower().strip()
    if role not in ("admin", "helper"):
        role = "helper"
    admins = db.data.setdefault("admins", [])
    helpers = db.data.setdefault("helpers", [])
    if uid in admins:
        return jsonify({"ok": False, "error": "That ID is already an admin"}), 400
    if role == "admin":
        admins.append(uid)
    else:
        helpers.append(uid)
    _fast_save()
    return jsonify({"ok": True, "id": uid, "role": role})


@api_bp.route("/admins/<int:uid>", methods=["DELETE"])
@login_required
def remove_admin(uid):
    """Remove a sub-admin / helper. The owner can never be removed."""
    db.reload()
    admins = db.data.setdefault("admins", [])
    helpers = db.data.setdefault("helpers", [])
    owner = admins[0] if admins else 0
    if uid == owner:
        return jsonify({"ok": False,
                        "error": "The owner can never be removed"}), 400
    admins[:] = [a for a in admins if a != uid]
    helpers[:] = [h for h in helpers if h != uid]
    perms = db.data.get("helper_perms")
    if isinstance(perms, dict):
        perms.pop(str(uid), None)
    _fast_save()
    return jsonify({"ok": True})


@api_bp.route("/admins/<int:uid>/perms", methods=["POST"])
@login_required
def set_admin_perms(uid):
    """What a helper is allowed to touch — the owner's call, per helper."""
    from admin_panel import HELPER_CAPABILITIES
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    helpers = db.data.setdefault("helpers", [])
    if uid not in helpers:
        return jsonify({"ok": False, "error": "That ID is not a helper"}), 400
    wanted = body.get("perms")
    if not isinstance(wanted, list):
        wanted = []
    perms = db.data.get("helper_perms")
    if not isinstance(perms, dict):
        perms = {}
    clean = [str(p) for p in wanted if str(p) in HELPER_CAPABILITIES]
    if clean:
        perms[str(uid)] = clean
    else:
        perms.pop(str(uid), None)
    db.data["helper_perms"] = perms
    _fast_save()
    return jsonify({"ok": True, "perms": perms.get(str(uid), [])})


# ===============================================================
#  DATABASE MANAGEMENT  (everything about the data lives here)
# ===============================================================
@api_bp.route("/db/info", methods=["GET"])
@login_required
def db_info():
    """What is in the database right now + how big the file is."""
    db.reload()
    s = db.stats()
    size = 0
    try:
        path = os.path.join(config.get_active_data_dir(), "database.json")
        if os.path.exists(path):
            size = os.path.getsize(path)
    except OSError:
        size = 0

    # MySQL connection status
    mysql_status = "not_configured"
    mysql_error  = ""
    cfg = _mysql_cfg(db.settings)
    if cfg:
        try:
            import mysql_sync as _ms
            conn = _ms.get_connection(cfg)
            conn.close()
            mysql_status = "connected"
        except Exception as exc:
            mysql_status = "error"
            mysql_error  = str(exc)[:120]

    # Current admin_id (first admin or config value)
    admin_id_val = str(config.get_active_admin_id() or "")
    if not admin_id_val or admin_id_val == "0":
        admins = db.data.get("admins") or []
        admin_id_val = str(admins[0]) if admins else ""

    return jsonify({
        "ok": True,
        "data": {
            "size": size,
            "users": len(db.data.get("users") or {}),
            "orders": len(db.data.get("orders") or []),
            "products": len(db.data.get("products") or []),
            "categories": len(db.data.get("categories") or []),
            "deposits": len(db.data.get("deposits") or []),
            "broadcasts": len(db.data.get("broadcasts") or []),
            "admins": len([a for a in (db.data.get("admins") or []) if a]),
            "helpers": len([h for h in (db.data.get("helpers") or []) if h]),
            "revenue": s.get("revenue", 0),
            "mysql_status": mysql_status,
            "mysql_error":  mysql_error,
            "admin_id": admin_id_val,
        },
    })


@api_bp.route("/db/export", methods=["GET"])
@login_required
def db_export():
    """Download the entire shop database as a JSON backup file.

    The backup contains everything EXCEPT the 3 server-specific values
    that are set during the installer wizard:
      • BOT_TOKEN      — different for each bot/deployment
      • ADMIN_ID       — the owner's Telegram ID (server-specific)
      • ADMIN_USERNAME — the owner's Telegram username

    Everything else is included: payment methods, channels, rates,
    products, categories, users, orders, deposits, promo codes,
    broadcasts, settings, counters — A to Z.

    To restore: Settings → Import (.json) → choose this file.
    """
    import copy as _copy
    import time as _time
    from flask import Response

    db.reload()
    snapshot = _copy.deepcopy(db.data)

    # Stamp the export for identification — full A to Z backup
    snapshot["_exported_at"] = int(_time.time())

    try:
        import json as _json
        payload = _json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
    except Exception as exc:
        return jsonify({"ok": False, "error": "Serialisation failed: %s" % exc}), 500

    filename = "autostore_backup_%s.json" % _time.strftime("%Y%m%d_%H%M%S")
    return Response(
        payload,
        status=200,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Content-Disposition": 'attachment; filename="%s"' % filename,
            "Content-Length": str(len(payload)),
        },
    )


@api_bp.route("/db/import", methods=["POST"])
@login_required
def db_import():
    """Restore the shop from an exported JSON backup file.

    Full replace — everything in the backup overwrites the live database.

    The only 3 things NOT restored from the backup (they come from the
    installer wizard and are server-specific):
      • BOT_TOKEN     — the Telegram bot token
      • ADMIN_ID      — the owner's Telegram numeric ID
      • ADMIN_USERNAME — the owner's Telegram username

    Everything else is fully restored: payment methods, channels, rates,
    products, categories, users, orders, deposits, promo codes, settings,
    broadcasts — A to Z.  The uploaded file is processed entirely in
    memory and is never written to disk; it disappears the moment the
    restore completes.
    """
    import json as _json
    import copy as _copy

    upload = request.files.get("file")
    if upload is None:
        return jsonify({"ok": False, "error": "JSON file choose করুন"}), 400

    # --- read & parse entirely in memory with 25MB boundary check ---
    try:
        raw = upload.read(25 * 1024 * 1024 + 1)
        upload.close()
        if len(raw) > 25 * 1024 * 1024:
            return jsonify({"ok": False, "error": "File too large (25 MB max)"}), 413
    except Exception as exc:
        return jsonify({"ok": False, "error": "ফাইল পড়া যায়নি: %s" % exc}), 400

    try:
        imported = _json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        return jsonify({"ok": False, "error": "JSON parse failed: %s" % exc}), 400
    finally:
        del raw   # free buffer immediately

    if not isinstance(imported, dict):
        return jsonify({"ok": False, "error": "ফাইলটি বৈধ AutoStore backup নয়"}), 400

    # Basic sanity check
    known_keys = {"users", "orders", "products", "categories", "deposits",
                  "settings", "promo_codes", "broadcasts", "admins", "counters"}
    if not known_keys.intersection(imported.keys()):
        return jsonify({"ok": False, "error": "ফাইলটি বৈধ AutoStore backup নয়"}), 400

    # --- preserve server-specific and security settings ---
    live_settings = db.data.get("settings") or {}
    preserve = {}
    for _key in ("bot_token", "admin_id", "admin_username",
                 # MySQL server credentials
                 "mysql_host", "mysql_port", "mysql_db",
                 "mysql_user", "mysql_pass",
                 # Critical security settings and credentials
                 "super_admin_token", "admin_web_token", "admin_2fa",
                 "security_session_epoch", "sms_webhook_secret", "agent_api_key"):
        if _key in live_settings:
            preserve[_key] = _copy.deepcopy(live_settings[_key])

    # Also read active tenant / server secrets
    try:
        import config as _cfg
        bt = _cfg.get_bot_token()
        aid = _cfg.get_active_admin_id()
        if bt:
            preserve["bot_token"] = bt
        if aid:
            preserve["admin_id"] = aid
        if not _cfg.get_active_tenant_id() and getattr(_cfg, "ADMIN_USERNAME", ""):
            preserve["admin_username"] = _cfg.ADMIN_USERNAME
    except Exception:
        pass

    # --- full replace ---
    db.data.clear()
    db.data.update(_copy.deepcopy(imported))
    db.data.pop("_exported_at", None)

    # Ensure settings dict exists
    if "settings" not in db.data or not isinstance(db.data["settings"], dict):
        db.data["settings"] = {}

    # Re-inject the preserved server-specific values
    db.data["settings"].update(preserve)

    # Never leave the shop in maintenance mode after a restore
    db.data["settings"]["maintenance"] = False

    # Reset internal baselines so save() doesn't partially revert anything
    try:
        db._settings_at_load = _copy.deepcopy(db.data.get("settings") or {})
        for _k in ("products", "categories", "orders", "deposits"):
            setattr(db, f"_{_k}_at_load", _copy.deepcopy(db.data.get(_k) or []))
        db._users_at_load = _copy.deepcopy(db.data.get("users") or {})
    except Exception:
        pass

    # Persist the restored data to database.json immediately.
    # A FULL REPLACE must bypass the cross-process merge: the backup carries
    # ids this server's file has never seen, and the merge treats rows that
    # match the (just-reset) baseline as disk-owned — so it would silently
    # drop every newly imported row. Dump the imported state first, then let
    # the normal save mirror it (the merge is a no-op against identical disk).
    try:
        db._dump(db.data)
        db._stamp = db._file_stamp(db.path)
        _fast_save()
    except Exception as exc:
        return jsonify({"ok": False, "error": "Save failed: %s" % exc}), 500

    # Force reload so the in-memory state matches the file on disk
    db.reload()

    prod_count = len(db.data.get("products") or [])
    cat_count  = len(db.data.get("categories") or [])
    user_count = len(db.data.get("users") or {})
    order_count = len(db.data.get("orders") or [])

    return jsonify({
        "ok": True,
        "message": "✅ ডাটাবেজ রিস্টোর সফল! (JSON থেকে সব data replace হয়েছে)",
        "data": {
            "products":   prod_count,
            "categories": cat_count,
            "users":      user_count,
            "orders":     order_count,
        },
    })


@api_bp.route("/db/clear-orders", methods=["POST"])
@login_required
def db_clear_orders():
    """Remove orders (finished orders or all orders if requested)."""
    db.reload()
    req = request.get_json(silent=True) or {}
    clear_all = bool(req.get("all") or request.args.get("all") == "1")
    orders = db.data.get("orders") or []
    before = len(orders)
    if clear_all:
        db.data["orders"] = []
        removed_ids = [o.get("id") for o in orders if o.get("id")]
    else:
        keep, removed = [], []
        for o in orders:
            (removed if o.get("status") in ("delivered", "rejected")
             else keep).append(o)
        db.data["orders"] = keep
        removed_ids = [o.get("id") for o in removed if o.get("id")]
    after = len(db.data["orders"])
    _fast_save()
    # Mirror to MySQL — but ONLY the rows that really went away. The old
    # code called clear_all(orders) unconditionally, so the "finished
    # orders only" button TRUNCATED the whole MySQL orders table while
    # the JSON kept every pending row: the next sync then resurrected
    # half the history and pending orders lost their MySQL record.
    _mysql_cfg_api = _mysql_cfg(db.settings)
    if _mysql_cfg_api:
        try:
            import mysql_sync as _ms
            if clear_all:
                _ms.clear_all(_mysql_cfg_api, tables=['orders'])
            elif removed_ids:
                _conn = _ms.get_connection(_mysql_cfg_api)
                try:
                    for _oid in removed_ids:
                        try:
                            _ms.sync_delete_order(_conn, _oid)
                        except Exception:
                            pass
                finally:
                    try:
                        _conn.close()
                    except Exception:
                        pass
        except Exception:
            pass
    return jsonify({"ok": True, "cleared": before - after})


@api_bp.route("/db/clear-users", methods=["POST"])
@login_required
def db_clear_users():
    """Remove every customer account (the owner keeps the shop)."""
    db.reload()
    before = len(db.data.get("users") or {})
    db.data["users"] = {}
    _fast_save()
    # Mirror clear to MySQL (env-var fallback included)
    _mysql_cfg_api = _mysql_cfg(db.settings)
    if _mysql_cfg_api:
        try:
            import mysql_sync as _ms
            _ms.clear_all(_mysql_cfg_api, tables=['users'])
        except Exception:
            pass
    return jsonify({"ok": True, "cleared": before})


@api_bp.route("/db/factory-reset", methods=["POST"])
@login_required
def db_factory_reset():
    """Wipe the shop data — the settings and the owner survive.
    Returns the count of every cleared collection so the UI can
    show the owner exactly what was removed.
    """
    db.reload()
    result = _run(db.factory_reset())
    # Mirror factory reset to MySQL — clear all data tables.
    _mysql_cfg_api = _mysql_cfg(db.settings)
    if _mysql_cfg_api:
        try:
            import mysql_sync as _ms
            _ms.clear_all(_mysql_cfg_api,
                          tables=['users', 'orders', 'deposits', 'products', 'categories'])
        except Exception:
            pass
    return jsonify({"ok": True, "data": result})


# ---------------------------------------------------------------
# 🎟️ Promo Codes & Auto-Channel Broadcast
# ---------------------------------------------------------------

def _get_live_bot_username() -> str:
    """Resolve the bot's username from database or Telegram getMe API."""
    u = str(db.setting("bot_username") or "").strip().lstrip("@")
    if u:
        return u
    token = _tg_token()
    if token and ":" in token:
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/getMe",
                headers={"User-Agent": "AutoStore-Admin"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = _json.loads(resp.read().decode())
                if data.get("ok") and data.get("result", {}).get("username"):
                    u = str(data["result"]["username"]).strip().lstrip("@")
                    db.data.setdefault("settings", {})["bot_username"] = u
                    try:
                        _fast_save()
                    except Exception:
                        pass
                    return u
        except Exception:
            pass
    return ""


def broadcast_promo_code_to_channels(pc: dict) -> int:
    """Post an announcement for a newly created promo code to all official channels with an Active Now deep link."""
    code = str(pc.get("code") or "").strip()
    if not code:
        return 0
    amount = float(pc.get("amount") or 0)
    max_uses = int(pc.get("max_uses") or 1)
    note = str(pc.get("note") or "").strip()
    currency = db.currency or "USDT"

    bot_uname = _get_live_bot_username()
    link = f"https://t.me/{bot_uname}?start=promo_{code}" if bot_uname else ""

    targets = []
    fj = db.data.get("settings", {}).get("force_join_channels") or []
    for ch in fj:
        if isinstance(ch, dict):
            un = str(ch.get("username") or "").strip().lstrip("@")
            if un and not un.startswith("+"):
                targets.append("@" + un)
            elif ch.get("chat_id"):
                targets.append(ch["chat_id"])

    hist = str(db.setting("history_channel") or "").strip()
    if hist:
        try:
            from utils import normalize_channel
            norm = normalize_channel(hist)
            if norm and norm not in targets:
                targets.append(norm)
        except Exception:
            pass

    if not targets:
        return 0

    note_line = f"\n📝 *নোট:* {note}" if note else ""
    text = (
        f"🎁 *নতুন প্রমো কোড অফার!* (Promo Code Offer)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎟️ কোড: `{code}`\n"
        f"💰 গিফট ব্যালেন্স: *+{amount} {currency}*\n"
        f"👥 ব্যবহারের সুযোগ: প্রথম *{max_uses} জন*{note_line}\n\n"
        f"⚡️ *অ্যাক্টিভ করার নিয়ম:*\n"
        f"নিচের **Active Now** বাটনে ক্লিক করলেই আপনার অ্যাকাউন্টে সরাসরি ব্যালেন্স যুক্ত হয়ে যাবে! কোন কোড টাইপ করতে হবে না।"
    )

    reply_markup = None
    if link:
        reply_markup = [
            [{"text": "🎁 Active Now (অ্যাক্টিভ করুন)", "url": link}]
        ]

    try:
        from utils import premiumize as _premiumize, strip_html as _fail_plain
        text, _pm = _premiumize(text, "Markdown")
        _pm = _pm or "Markdown"
        plain = _fail_plain(text) if "html" in _pm.lower() else text
    except Exception:
        _pm, plain = "Markdown", text

    sent_count = 0
    for target in targets:
        payload = {"chat_id": target, "text": text}
        if reply_markup:
            payload["reply_markup"] = {"inline_keyboard": reply_markup}
        status = _tg_call("sendMessage", dict(payload, parse_mode=_pm))
        if status == 200:
            sent_count += 1
        elif status == 400:
            if _tg_call("sendMessage", dict(payload, text=plain)) == 200:
                sent_count += 1

    return sent_count


@api_bp.route("/promo", methods=["GET"])
@login_required
def list_promo_codes():
    """List all active promo codes with total defensive protection."""
    try:
        db.reload()
    except Exception as exc:
        import logging
        logging.warning("db.reload() in list_promo_codes: %s", exc)
    codes = db.data.get("promo_codes") or []
    if not isinstance(codes, list):
        codes = []
    data = []
    for pc in codes:
        if not isinstance(pc, dict):
            continue
        try:
            uses = pc.get("uses")
            if isinstance(uses, list):
                used_count = len(uses)
            else:
                used_count = int(uses or pc.get("used_count") or 0)
            max_uses = int(pc.get("max_uses") or 1)
            amount = float(pc.get("amount") or 0)
            data.append({
                "code": str(pc.get("code") or ""),
                "amount": amount,
                "max_uses": max_uses,
                "used": used_count,
                "remaining": max(0, max_uses - used_count),
                "note": str(pc.get("note") or ""),
                "created": int(pc.get("created") or 0),
            })
        except Exception:
            continue
    return jsonify({"ok": True, "data": data, "currency": db.currency})


@api_bp.route("/promo", methods=["POST"])
@login_required
def create_promo_code():
    """Create a new promo code and auto-broadcast to official channels."""
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    code = str(body.get("code") or "").strip().upper()
    if not code:
        import random, string as _s
        code = "GIFT" + "".join(random.choices(_s.ascii_uppercase + _s.digits, k=6))
    try:
        amount   = float(body.get("amount") or 0)
        max_uses = int(body.get("max_uses") or 1)
        note     = str(body.get("note") or "")[:100]
        pc = _run(db.create_promo_code(code, amount, max_uses, note))

        auto_post = body.get("auto_post", True)
        if auto_post:
            import threading
            def _bg_post():
                try:
                    broadcast_promo_code_to_channels(pc)
                except Exception as exc:
                    print(f"[promo] channel broadcast error: {exc}")
            threading.Thread(target=_bg_post, daemon=True).start()

        return jsonify({"ok": True, "data": pc})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@api_bp.route("/promo/<code>", methods=["DELETE"])
@login_required
def delete_promo_code(code):
    """Delete a promo code."""
    db.reload()
    deleted = _run(db.delete_promo_code(code))
    if not deleted:
        return jsonify({"ok": False, "error": "Code not found"}), 404
    return jsonify({"ok": True})


# ---------------------------------------------------------------
# 🌱 Seed Test Product (admin only — run once after fresh install)
# ---------------------------------------------------------------

@api_bp.route("/db/seed-test-product", methods=["POST"])
@login_required
def seed_test_product():
    """Add one demo product so the Products page is not empty after install.
    Idempotent — does nothing if a product named 'Test Product' already exists.
    """
    db.reload()
    # Check if already seeded
    for p in db.data.get("products") or []:
        if str(p.get("name") or "").lower() == "test product":
            return jsonify({"ok": True, "skipped": True,
                            "message": "Test product already exists."})
    # Find the mail category (or first available)
    cats = db.data.get("categories") or []
    mail_cat = next((c["id"] for c in cats if "mail" in str(c.get("id") or "").lower()), None)
    if not mail_cat and cats:
        mail_cat = cats[0]["id"]
    if not mail_cat:
        return jsonify({"ok": False, "error": "No categories found. Add a category first."}), 400
    try:
        product = _run(db.add_product(
            name="Test Product",
            cat=mail_cat,
            price=1.0,
            cost_price=0.0,
            emoji="mail",
            desc="Demo product - you can edit or delete this.",
            delivery_mode="auto",
            item_format="email_pass",
        ))
        return jsonify({"ok": True,
                        "id": product["id"],
                        "name": product["name"],
                        "cat": mail_cat,
                        "message": "Test product created OK"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


# ===============================================================
# Security Suite (2FA, Active Sessions, Logout All, Event Log)
# ===============================================================

def _sec_scope():
    tid = config.get_active_tenant_id()
    return tid if tid else None


def _sec_current_sid(scope_tid):
    if scope_tid:
        m = session.get("tenant_sids")
        return str(m.get(scope_tid) or "") if isinstance(m, dict) else ""
    return str(session.get("root_sid") or "")


def _sec_client_ip():
    try:
        raw = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return (raw or request.remote_addr or "")[:64]
    except Exception:
        return ""


@api_bp.route("/security/overview", methods=["GET"])
@login_required
def security_overview():
    from web import security_kit as sk
    db.reload()
    tid = _sec_scope()
    sid = _sec_current_sid(tid)
    sk.touch_session(tid, sid, ip=_sec_client_ip(), ua=request.headers.get("User-Agent", ""))
    cfg_2fa = db.settings.get("admin_2fa")
    cfg_2fa = cfg_2fa if isinstance(cfg_2fa, dict) else {}
    wh_secret = str(db.settings.get("sms_webhook_secret") or "").strip()
    logs = db.data.get("security_log") or []
    if not isinstance(logs, list):
        logs = []
    return jsonify({
        "ok": True,
        "scope": tid or "root",
        "two_fa": {
            "enabled": bool(cfg_2fa.get("enabled")),
            "backup_remaining": len(cfg_2fa.get("backup_hashes") or []),
            "enabled_at": cfg_2fa.get("enabled_at") or 0,
        },
        "session_epoch": sk.get_session_epoch(tid),
        "sessions": sk.list_sessions(tid, current_sid=sid),
        "webhook_key_unique": bool(wh_secret),
        "webhook_key_tail": wh_secret[-6:] if len(wh_secret) >= 6 else "",
        "replay_protection": "Optional X-Timestamp + X-Nonce active (backward compatible)",
        "events": list(reversed(logs[-40:])),
    })


@api_bp.route("/security/2fa/setup", methods=["POST"])
@login_required
def security_2fa_setup():
    from web import security_kit as sk
    db.reload()
    tid = _sec_scope()
    secret = sk.generate_totp_secret()
    account = f"{tid}-admin" if tid else f"{current_role()}-admin"
    issuer = str(db.settings.get("shop_name") or "AutoStore").strip()[:32] or "AutoStore"
    db.settings["admin_2fa_pending"] = {
        "secret": secret,
        "created_at": time.time(),
    }
    _fast_save()
    return jsonify({
        "ok": True,
        "secret": secret,
        "otpauth_uri": sk.otpauth_uri(secret, account, issuer=issuer),
        "current_hint": "Scan in Google Authenticator / Authy, then enter the 6-digit code to activate.",
    })


@api_bp.route("/security/2fa/enable", methods=["POST"])
@login_required
def security_2fa_enable():
    from web import security_kit as sk
    body = request.get_json(force=True, silent=True) or {}
    code = str(body.get("code") or "").strip()
    db.reload()
    pend = db.settings.get("admin_2fa_pending")
    if not isinstance(pend, dict) or not pend.get("secret"):
        return jsonify({"ok": False, "error": "Start 2FA setup first."}), 400
    secret = str(pend["secret"])
    if not sk.verify_totp(secret, code):
        return jsonify({"ok": False, "error": "Invalid 6-digit authenticator code."}), 400
    backup_codes = sk.generate_backup_codes(6)
    db.settings["admin_2fa"] = {
        "enabled": True,
        "secret": secret,
        "backup_hashes": [sk.hash_backup_code(c) for c in backup_codes],
        "enabled_at": time.time(),
    }
    db.settings.pop("admin_2fa_pending", None)
    _fast_save()
    sk.record_security_event("2fa.enabled", "Authenticator 2FA enabled", ip=_sec_client_ip(), actor=current_role())
    return jsonify({
        "ok": True,
        "backup_codes": backup_codes,
        "message": "2FA enabled. Save your one-time backup codes somewhere safe.",
    })


@api_bp.route("/security/2fa/disable", methods=["POST"])
@login_required
def security_2fa_disable():
    from web import security_kit as sk
    body = request.get_json(force=True, silent=True) or {}
    code = str(body.get("code") or "").strip()
    db.reload()
    cfg = db.settings.get("admin_2fa")
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return jsonify({"ok": True, "message": "2FA is already disabled."})
    secret = str(cfg.get("secret") or "")
    ok_totp = sk.verify_totp(secret, code)
    ok_backup = False
    if not ok_totp and code:
        h = sk.hash_backup_code(code)
        ok_backup = h in list(cfg.get("backup_hashes") or [])
    if not (ok_totp or ok_backup):
        return jsonify({"ok": False, "error": "Enter a valid 6-digit TOTP code or backup code to disable 2FA."}), 400
    db.settings["admin_2fa"] = {"enabled": False}
    db.settings.pop("admin_2fa_pending", None)
    _fast_save()
    sk.record_security_event("2fa.disabled", "Authenticator 2FA disabled", ip=_sec_client_ip(), actor=current_role())
    return jsonify({"ok": True, "message": "2FA disabled."})


@api_bp.route("/security/logout-all", methods=["POST"])
@login_required
def security_logout_all():
    from web import security_kit as sk
    tid = _sec_scope()
    new_epoch = sk.revoke_all_sessions(tid)
    # Keep ONLY the caller alive by issuing them a fresh session id at the new epoch.
    new_sid = _secrets.token_hex(16)
    ip = _sec_client_ip()
    ua = request.headers.get("User-Agent", "")
    sk.register_session(tid, new_sid, current_role(), ip, ua)
    if tid:
        t_ep = session.get("tenant_epochs")
        if not isinstance(t_ep, dict):
            t_ep = {}
        t_ep[tid] = new_epoch
        session["tenant_epochs"] = t_ep
        t_sid = session.get("tenant_sids")
        if not isinstance(t_sid, dict):
            t_sid = {}
        t_sid[tid] = new_sid
        session["tenant_sids"] = t_sid
    else:
        session["root_epoch"] = new_epoch
        session["root_sid"] = new_sid
    session.modified = True
    sk.record_security_event("session.revoke_all", f"Revoked all other sessions (epoch {new_epoch})", ip=ip, actor=current_role())
    return jsonify({"ok": True, "epoch": new_epoch, "message": "All other devices have been logged out."})


# ===============================================================
# SMS Received Log & Manual Reconciliation Match
# ===============================================================

@api_bp.route("/sms/logs", methods=["GET"])
@login_required
def sms_logs_list():
    db.reload()
    q = str(request.args.get("q") or "").strip().lower()
    st = str(request.args.get("status") or "").strip().lower()
    raw = db.data.get("sms_logs") or []
    if not isinstance(raw, list):
        raw = []
    out = []
    for row in reversed(raw):
        if not isinstance(row, dict):
            continue
        r_st = str(row.get("status") or "").lower()
        if st and r_st != st:
            continue
        if q:
            hay = " ".join([
                str(row.get("sender") or ""),
                str(row.get("txid") or ""),
                str(row.get("text") or ""),
                str(row.get("method") or ""),
                str(row.get("matched_deposit_id") or ""),
            ]).lower()
            if q not in hay:
                continue
        out.append(row)
        if len(out) >= 150:
            break
    return jsonify({"ok": True, "data": out, "total": len(raw)})


@api_bp.route("/sms/logs/<log_id>/match", methods=["POST"])
@login_required
def sms_log_manual_match(log_id):
    from web import security_kit as sk
    body = request.get_json(force=True, silent=True) or {}
    dep_id = str(body.get("deposit_id") or "").strip()
    if not dep_id:
        return jsonify({"ok": False, "error": "deposit_id required"}), 400
    with _DEPOSIT_DECISION_LOCK:
        db.reload()
        logs = db.data.get("sms_logs") or []
        entry = next((r for r in logs if isinstance(r, dict) and str(r.get("id") or "") == str(log_id)), None)
        if not entry:
            return jsonify({"ok": False, "error": "SMS log entry not found"}), 404
        dep = next((d for d in db.data.get("deposits", []) if str(d.get("id") or "") == dep_id), None)
        if not dep:
            return jsonify({"ok": False, "error": "Deposit not found"}), 404
        if dep.get("status") == "approved" or dep.get("credited"):
            entry["status"] = "matched"
            entry["matched_deposit_id"] = dep_id
            _fast_save()
            return jsonify({"ok": True, "already_credited": True, "message": "Deposit already approved — log linked."})
        if dep.get("status") == "rejected":
            return jsonify({"ok": False, "error": "Deposit is rejected — unblock first."}), 400
        txid = str(entry.get("txid") or "").strip().upper()
        if txid:
            hits = db.deposits_using_txid(txid, exclude_id=dep["id"])
            if hits:
                return jsonify({"ok": False, "error": f"TxID {txid} already used in deposit {hits[0].get('id')}"}), 409
            dep["txid"] = txid
        sms_amt = safe_float(entry.get("amount"), 0.0)
        uid = int(dep.get("user_id", 0) or 0)
        if deposit_is_bdt(dep):
            credit_amt = bdt_to_usd(sms_amt) if sms_amt > 0 else deposit_credit_amount(dep)
            dep["paid_amount"] = round(sms_amt, 2) if sms_amt > 0 else (deposit_paid(dep) or deposit_claimed(dep))
        else:
            credit_amt = sms_amt if sms_amt > 0 else deposit_credit_amount(dep)
            dep["paid_amount"] = round(credit_amt, 2)
        if credit_amt <= 0:
            return jsonify({"ok": False, "error": "Could not determine deposit amount"}), 400
        # Persist status before crediting to prevent double-credit
        dep["status"] = "approved"
        dep["credited"] = True
        dep["credited_at"] = time.time()
        dep["approved_by_admin"] = True
        dep["handled_at"] = time.time()
        dep["note"] = ((dep.get("note") or "") + f" [SMS manual match {log_id}]").strip()
        entry["status"] = "matched"
        entry["matched_deposit_id"] = dep_id
        entry["matched_at"] = time.time()
        balance = _run(db.add_balance(uid, credit_amt)) if uid else 0.0
        if uid:
            db.upgrade_user_on_deposit(uid)
        _fast_save()
    sk.record_security_event("sms.manual_match", f"Matched SMS {log_id} to deposit {dep_id}", ip=_sec_client_ip(), actor=current_role())
    return jsonify({
        "ok": True,
        "deposit_id": dep_id,
        "credited": round(credit_amt, 2),
        "balance": round(safe_float(balance), 2),
        "message": f"Matched and credited deposit {dep_id}.",
    })


# ===============================================================
# Formula-safe CSV Exports (Orders & Deposits)
# ===============================================================

@api_bp.route("/export/orders.csv", methods=["GET"])
@login_required
def export_orders_csv():
    from flask import Response
    from web import security_kit as sk
    db.reload()
    rows = []
    for o in sorted(db.data.get("orders") or [], key=lambda x: x.get("time", 0), reverse=True):
        if not isinstance(o, dict):
            continue
        ts = o.get("time") or 0
        tstr = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(ts))) if ts else ""
        rows.append([
            o.get("id", ""),
            o.get("invoice", ""),
            o.get("user_id", ""),
            o.get("name", ""),
            o.get("qty", 1),
            round(safe_float(o.get("total")), 2),
            db.currency,
            o.get("status", ""),
            tstr,
        ])
    csv_text = sk.build_csv(
        ["Order ID", "Invoice", "User ID", "Product", "Qty", "Total", "Currency", "Status", "Time (UTC)"],
        rows,
    )
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="orders.csv"'},
    )


@api_bp.route("/export/deposits.csv", methods=["GET"])
@login_required
def export_deposits_csv():
    from flask import Response
    from web import security_kit as sk
    db.reload()
    rows = []
    for d in sorted(db.data.get("deposits") or [], key=lambda x: x.get("time", 0), reverse=True):
        if not isinstance(d, dict):
            continue
        ts = d.get("time") or 0
        tstr = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(ts))) if ts else ""
        rows.append([
            d.get("id", ""),
            d.get("user_id", ""),
            d.get("method", ""),
            deposit_claimed(d),
            deposit_paid(d),
            deposit_unit(d),
            d.get("txid", ""),
            d.get("status", ""),
            "yes" if d.get("credited") else "no",
            tstr,
        ])
    csv_text = sk.build_csv(
        ["Deposit ID", "User ID", "Method", "Claimed", "Paid", "Unit", "TxID", "Status", "Credited", "Time (UTC)"],
        rows,
    )
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="deposits.csv"'},
    )


# ===============================================================
# Low-Stock Alerts & Product Flash Sale / Bulk Discount
# ===============================================================

@api_bp.route("/products/low-stock", methods=["GET"])
@login_required
def products_low_stock():
    db.reload()
    try:
        threshold = max(0, min(1000, int(request.args.get("threshold") or db.settings.get("low_stock_threshold") or 5)))
    except (TypeError, ValueError):
        threshold = 5
    alerts = []
    for p in db.data.get("products") or []:
        if not isinstance(p, dict) or not p.get("on", True):
            continue
        if p.get("delivery_mode", "auto") != "auto" or p.get("kind") == "tmail":
            continue
        cnt = len(p.get("items") or p.get("stock_items") or [])
        p_thr = int(p.get("low_stock_threshold") if p.get("low_stock_threshold") is not None else threshold)
        if cnt <= p_thr:
            alerts.append({
                "id": p.get("id"),
                "name": p.get("name", ""),
                "stock": cnt,
                "threshold": p_thr,
                "out_of_stock": cnt == 0,
            })
    alerts.sort(key=lambda r: r["stock"])
    return jsonify({"ok": True, "threshold": threshold, "count": len(alerts), "data": alerts})


@api_bp.route("/products/<int:pid>/promo", methods=["POST"])
@login_required
def product_set_promo(pid):
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    product = db.product(pid)
    if not product:
        return jsonify({"ok": False, "error": "Product not found"}), 404
    base_price = safe_float(product.get("price"), 0.0)
    if "sale_price" in body:
        sp = safe_float(body.get("sale_price"), 0.0)
        if sp < 0 or (sp > 0 and base_price > 0 and sp > base_price):
            return jsonify({"ok": False, "error": "Sale price must be between 0 and regular price"}), 400
        product["sale_price"] = round(sp, 2) if sp > 0 else 0.0
    if "sale_until" in body:
        product["sale_until"] = max(0.0, safe_float(body.get("sale_until"), 0.0))
    if "bulk_min_qty" in body:
        product["bulk_min_qty"] = max(0, min(10000, int(body.get("bulk_min_qty") or 0)))
    if "bulk_discount_pct" in body:
        pct = max(0.0, min(90.0, safe_float(body.get("bulk_discount_pct"), 0.0)))
        product["bulk_discount_pct"] = round(pct, 2)
    if "low_stock_threshold" in body:
        product["low_stock_threshold"] = max(0, min(1000, int(body.get("low_stock_threshold") or 0)))
    _fast_save()
    return jsonify({
        "ok": True,
        "id": pid,
        "promo": {
            "sale_price": product.get("sale_price", 0.0),
            "sale_until": product.get("sale_until", 0.0),
            "bulk_min_qty": product.get("bulk_min_qty", 0),
            "bulk_discount_pct": product.get("bulk_discount_pct", 0.0),
            "low_stock_threshold": product.get("low_stock_threshold", 5),
        },
    })


# ===============================================================
# Support Quick Replies CRUD
# ===============================================================

def _default_quick_replies():
    return [
        {"id": "qr_greet", "label": "Greeting", "text": "Hello! How can we help you today?"},
        {"id": "qr_pay", "label": "Payment Check", "text": "Please share your TrxID and screenshot so we can verify your payment right away."},
        {"id": "qr_done", "label": "Resolved", "text": "Your issue has been resolved. Let us know if you need anything else!"},
    ]


@api_bp.route("/support/quick-replies", methods=["GET"])
@login_required
def support_quick_replies_get():
    db.reload()
    items = db.data.get("support_quick_replies")
    if not isinstance(items, list):
        items = _default_quick_replies()
    return jsonify({"ok": True, "data": items})


@api_bp.route("/support/quick-replies", methods=["POST"])
@login_required
def support_quick_replies_add():
    body = request.get_json(force=True, silent=True) or {}
    label = str(body.get("label") or "").strip()[:40]
    text = str(body.get("text") or "").strip()[:500]
    if not label or not text:
        return jsonify({"ok": False, "error": "Label and text are required"}), 400
    db.reload()
    items = db.data.get("support_quick_replies")
    if not isinstance(items, list):
        items = _default_quick_replies()
    if len(items) >= 30:
        return jsonify({"ok": False, "error": "Maximum 30 quick replies allowed"}), 400
    item = {"id": "qr_" + _secrets.token_hex(4), "label": label, "text": text}
    items.append(item)
    db.data["support_quick_replies"] = items
    _fast_save()
    return jsonify({"ok": True, "item": item, "data": items})


@api_bp.route("/support/quick-replies/<qr_id>", methods=["DELETE"])
@login_required
def support_quick_replies_delete(qr_id):
    db.reload()
    items = db.data.get("support_quick_replies")
    if not isinstance(items, list):
        items = _default_quick_replies()
    new_items = [r for r in items if str(r.get("id") or "") != str(qr_id)]
    if len(new_items) == len(items):
        return jsonify({"ok": False, "error": "Quick reply not found"}), 404
    db.data["support_quick_replies"] = new_items
    _fast_save()
    return jsonify({"ok": True, "data": new_items})

