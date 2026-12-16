# -*- coding: utf-8 -*-
"""
super_admin/portal.py — Public SaaS Bot Hosting Website & Client Console (/hosting/*).

Provides a commercial web storefront and authenticated client workspace console
mirroring the Separate Hosting Bot:
  - Browse active plans with 1/3/6/12-month billing cycles & BDT conversion
  - Sign Up / Sign In (scrypt salted hashes, HttpOnly session cookie, source="website")
  - Top up Hosting Wallet via bKash, Nagad, Rocket, Binance Pay, or USDT TRC20 (with QR)
  - Verify Telegram Bot Token live & order/deploy automated shop bots
  - Instant auto-provision on Wallet purchase or auto-deploy upon Owner approval
  - Full A-to-Z Admin Access links/tokens, Start/Stop/Restart, Logs, and +Months Renewals
"""
from __future__ import annotations

import hmac
import os
import secrets as _secrets

from flask import Blueprint, jsonify, render_template, request, session

import config
from super_admin import store as sstore
from super_admin import tenants as _tn
from super_admin import saas_engine as se

saas_portal_bp = Blueprint("saas_portal", __name__)


def _portal_csrf() -> str:
    tok = session.get("hc")
    if not tok:
        tok = _secrets.token_hex(12)
        session["hc"] = tok
    return tok


def _check_portal_csrf() -> bool:
    expected = str(session.get("hc") or "")
    if not expected:
        return False
    body = request.get_json(force=True, silent=True)
    supplied = ""
    if isinstance(body, dict) and body.get("_csrf"):
        supplied = str(body.get("_csrf") or "")
    if not supplied:
        supplied = str(request.headers.get("X-CSRF-Token") or "")
    return bool(supplied and hmac.compare_digest(supplied.strip(), expected))


def _current_user() -> dict | None:
    uid = str(session.get("saas_user_id") or "").strip()
    if not uid:
        return None
    return se.get_saas_user(uid)


def _req_base_url() -> str:
    env_url = se._share_base_url()
    if env_url:
        return env_url
    try:
        u = request.host_url.rstrip("/")
        if "://ais-dev-" in u:
            return u.replace("://ais-dev-", "://ais-pre-", 1)
        return u
    except RuntimeError:
        return ""


@saas_portal_bp.route("/hosting", methods=["GET"])
@saas_portal_bp.route("/cloud", methods=["GET"])
@saas_portal_bp.route("/plans-store", methods=["GET"])
def hosting_home():
    return render_template("hosting_portal.html", portal_csrf=_portal_csrf())


@saas_portal_bp.route("/hosting/api/catalog", methods=["GET"])
def hosting_catalog():
    sstore.invalidate()
    ss = sstore.settings() or {}
    billing = se.get_hosting_billing()
    methods = se.get_saas_payment_methods()
    bot_info = se.hosting_bot_profile()
    return jsonify({
        "ok": True,
        "platform_name": str(ss.get("platform_name") or getattr(config, "BOT_NAME", "AutoStore Cloud") or "AutoStore Cloud"),
        "support_tg": str(ss.get("support_tg") or getattr(config, "ADMIN_USERNAME", "") or ""),
        "support_email": str(ss.get("support_email") or ""),
        "billing": {
            "currency": billing["currency"],
            "bdt_rate": billing["bdt_rate"],
            "m3_disc": billing["m3_disc"],
            "m6_disc": billing["m6_disc"],
            "m12_disc": billing["m12_disc"],
        },
        "methods": methods,
        "plans": se.public_plans(),
        "hosting_bot": bot_info,
        "csrf_token": _portal_csrf(),
    })


@saas_portal_bp.route("/hosting/api/verify-token", methods=["POST"])
def hosting_verify_token():
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    body = request.get_json(force=True, silent=True) or {}
    res = se.verify_bot_token(str(body.get("token") or ""))
    return jsonify(res), (200 if res.get("ok") else 400)


@saas_portal_bp.route("/hosting/api/auth/me", methods=["GET"])
def hosting_auth_me():
    return jsonify({"ok": True, "user": _current_user(), "csrf_token": _portal_csrf()})


@saas_portal_bp.route("/hosting/api/auth/register", methods=["POST"])
def hosting_auth_register():
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    body = request.get_json(force=True, silent=True) or {}
    ok, msg, user = se.register_web_user(
        name=body.get("name") or "",
        email=body.get("email") or "",
        password=body.get("password") or "",
        telegram_id=body.get("telegram_id") or 0,
    )
    if not ok or not user:
        return jsonify({"ok": False, "error": msg}), 400
    session["saas_user_id"] = user["id"]
    session.modified = True
    return jsonify({"ok": True, "message": msg, "user": user})


@saas_portal_bp.route("/hosting/api/auth/login", methods=["POST"])
def hosting_auth_login():
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    body = request.get_json(force=True, silent=True) or {}
    ok, msg, user = se.authenticate_web_user(
        email=body.get("email") or "",
        password=body.get("password") or "",
    )
    if not ok or not user:
        return jsonify({"ok": False, "error": msg}), 401
    session["saas_user_id"] = user["id"]
    session.modified = True
    return jsonify({"ok": True, "message": msg, "user": user})


@saas_portal_bp.route("/hosting/api/auth/logout", methods=["POST"])
def hosting_auth_logout():
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Invalid CSRF token"}), 403
    session.pop("saas_user_id", None)
    session.modified = True
    return jsonify({"ok": True})


@saas_portal_bp.route("/hosting/api/dashboard", methods=["GET"])
def hosting_dashboard():
    u = _current_user()
    if not u:
        return jsonify({"ok": False, "error": "Sign in required"}), 401
    uid = u["id"]
    base = _req_base_url()
    bots = [se.format_tenant_access(t, base_url=base) for t in se.user_tenants(uid)]
    tg = int(u.get("telegram_id") or 0)
    deposits = [
        {k: v for k, v in d.items() if k != "photo_b64"} | {"has_photo": bool(d.get("photo_b64"))}
        for d in sstore.saas_deposits()
        if isinstance(d, dict) and (d.get("user_id") == uid or (tg and int(d.get("telegram_id") or 0) == tg))
    ][:50]
    orders = [
        {k: v for k, v in o.items() if k not in ("photo_b64", "bot_token")} | {"has_photo": bool(o.get("photo_b64"))}
        for o in sstore.saas_orders()
        if isinstance(o, dict) and (o.get("user_id") == uid or (tg and int(o.get("telegram_id") or 0) == tg))
    ][:50]
    return jsonify({
        "ok": True,
        "user": u,
        "bots": bots,
        "deposits": deposits,
        "orders": orders,
    })


@saas_portal_bp.route("/hosting/api/deposit", methods=["POST"])
def hosting_deposit():
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    u = _current_user()
    if not u:
        return jsonify({"ok": False, "error": "Sign in required"}), 401
    body = request.get_json(force=True, silent=True) or {}
    ok, msg, dep = se.create_saas_deposit(
        user_id=u["id"],
        method_key=str(body.get("method") or ""),
        amount_raw=body.get("amount") or 0,
        txid=str(body.get("txid") or ""),
        photo_b64=str(body.get("photo_b64") or ""),
        source="website",
    )
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    safe_dep = {k: v for k, v in (dep or {}).items() if k != "photo_b64"}
    return jsonify({"ok": True, "message": msg, "deposit": safe_dep})


@saas_portal_bp.route("/hosting/api/order", methods=["POST"])
def hosting_order():
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    u = _current_user()
    if not u:
        return jsonify({"ok": False, "error": "Sign in required"}), 401
    body = request.get_json(force=True, silent=True) or {}
    ok, msg, res = se.create_hosting_order(
        user_id=u["id"],
        plan_id=str(body.get("plan_id") or ""),
        months=body.get("months") or 1,
        shop_name=str(body.get("shop_name") or ""),
        bot_token=str(body.get("bot_token") or ""),
        admin_tg_id=body.get("admin_telegram_id") or u.get("telegram_id") or "",
        pay_mode=str(body.get("pay_mode") or "wallet"),
        method_key=str(body.get("method") or ""),
        txid=str(body.get("txid") or ""),
        photo_b64=str(body.get("photo_b64") or ""),
        source="website",
        base_url=_req_base_url(),
    )
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({
        "ok": True,
        "message": msg,
        "deployed": bool((res or {}).get("deployed")),
        "tenant": (res or {}).get("tenant"),
        "user": se.get_saas_user(u["id"]),
    })


@saas_portal_bp.route("/hosting/api/bots/<tid>/<action>", methods=["POST"])
def hosting_bot_action(tid: str, action: str):
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    u = _current_user()
    if not u:
        return jsonify({"ok": False, "error": "Sign in required"}), 401
    if not se.user_owns_tenant(u["id"], tid):
        return jsonify({"ok": False, "error": "Bot workspace not found"}), 404
    act = str(action or "").strip().lower()
    if act == "start":
        res = _tn.start(tid)
    elif act == "stop":
        res = _tn.stop(tid)
    elif act == "restart":
        res = _tn.restart(tid)
    else:
        return jsonify({"ok": False, "error": "Unknown action"}), 400
    t = sstore.tenant(tid)
    return jsonify({
        **res,
        "tenant": se.format_tenant_access(t, base_url=_req_base_url()) if t else None,
    }), (200 if res.get("ok") else 400)


@saas_portal_bp.route("/hosting/api/bots/<tid>/renew", methods=["POST"])
def hosting_bot_renew(tid: str):
    if not _check_portal_csrf():
        return jsonify({"ok": False, "error": "Session expired — please reload the page."}), 403
    u = _current_user()
    if not u:
        return jsonify({"ok": False, "error": "Sign in required"}), 401
    body = request.get_json(force=True, silent=True) or {}
    ok, msg, tenant_acc = se.renew_client_bot(
        tid,
        months=body.get("months") or 1,
        user_id=u["id"],
        base_url=_req_base_url(),
    )
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({
        "ok": True,
        "message": msg,
        "tenant": tenant_acc,
        "user": se.get_saas_user(u["id"]),
    })


@saas_portal_bp.route("/hosting/api/bots/<tid>/logs", methods=["GET"])
def hosting_bot_logs(tid: str):
    u = _current_user()
    if not u:
        return jsonify({"ok": False, "error": "Sign in required"}), 401
    if not se.user_owns_tenant(u["id"], tid):
        return jsonify({"ok": False, "error": "Bot workspace not found"}), 404
    lines = _tn.log_tail(tid, 60)
    return jsonify({"ok": True, "lines": [ln.rstrip("\n") for ln in lines]})
