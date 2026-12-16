# -*- coding: utf-8 -*-
"""
super_admin/saas_engine.py — Shared SaaS Bot Hosting business logic.

Powering BOTH:
  - Website Hosting Portal (/hosting/*)
  - Separate Super Admin Hosting Telegram Bot (super_admin/hosting_bot.py)
  - Super Admin Management Panel (/super/*)

Features:
  - Client registration/auth (scrypt salted hashes for Web, seamless TG ID linking for Bot)
  - Multi-month subscription billing (1, 3, 6, 12 Months with discounts + BDT conversion)
  - Payment methods (Wallet, bKash, Nagad, Rocket, Binance Pay, USDT TRC20) with TrxID + screenshot
  - Live Telegram Bot Token verification & duplicate check
  - Instant auto-provisioning + bot auto-start on Wallet purchase OR Owner approval
  - Client A-to-Z credentials + start/stop/restart + +1/+3/+6/+12 Month renewals
  - Origin / source attribution: "telegram_bot" vs "website" vs "admin_manual"
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets as _secrets
import threading
import time

import config
from super_admin import store as sstore
from super_admin import tenants as _tn

_LOCK = threading.RLock()

VALID_MONTHS = (1, 3, 6, 12)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _now() -> float:
    return round(time.time(), 2)


def _share_base_url() -> str:
    custom = str((sstore.settings() or {}).get("public_base_url") or "").strip().rstrip("/")
    if custom:
        return custom
    env_url = (os.environ.get("APP_URL") or "").strip().rstrip("/")
    if "://ais-dev-" in env_url:
        return env_url.replace("://ais-dev-", "://ais-pre-", 1)
    return env_url


# ---------------------------------------------------------------
#  Password Hashing (scrypt + random salt)
# ---------------------------------------------------------------

def hash_password(raw: str) -> str:
    pw = str(raw or "")
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(raw: str, stored: str) -> bool:
    try:
        parts = str(stored or "").split("$")
        if len(parts) != 3 or parts[0] != "scrypt":
            return False
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
        dk = hashlib.scrypt(str(raw or "").encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


# ---------------------------------------------------------------
#  Billing Configuration & Multi-Month Pricing
# ---------------------------------------------------------------

def get_hosting_billing() -> dict:
    ss = sstore.settings() or {}
    b = ss.get("billing") or {}
    try:
        bdt_rate = max(1.0, float(b.get("bdt_rate") or 122.0))
    except (TypeError, ValueError):
        bdt_rate = 122.0
    def _disc(k: str, default: int) -> float:
        try:
            v = float(b.get(k) if b.get(k) not in (None, "") else default)
            return max(0.0, min(80.0, v))
        except (TypeError, ValueError):
            return float(default)
    return {
        "currency": str(b.get("currency") or "USD").upper(),
        "bdt_rate": bdt_rate,
        "bkash": str(b.get("bkash") or "").strip(),
        "nagad": str(b.get("nagad") or "").strip(),
        "rocket": str(b.get("rocket") or "").strip(),
        "binance_id": str(b.get("binance_id") or "").strip(),
        "usdt_trc20": str(b.get("usdt_trc20") or "").strip(),
        "grace_days": int(b.get("grace_days") or 3),
        "m3_disc": _disc("m3_disc", 10),
        "m6_disc": _disc("m6_disc", 15),
        "m12_disc": _disc("m12_disc", 25),
        "invoice_footer": str(b.get("invoice_footer") or "").strip(),
    }


def get_saas_payment_methods() -> list[dict]:
    """Return configured SaaS payment methods with BDT/USD conversion & QR payloads."""
    b = get_hosting_billing()
    methods = []
    if b["bkash"]:
        methods.append({
            "key": "bkash",
            "name": "bKash",
            "account_type": "Personal (Send Money)",
            "account": b["bkash"],
            "currency": "BDT",
            "rate": b["bdt_rate"],
            "qr_value": b["bkash"],
            "note": "Send Money to this bKash number, then enter your TrxID and optional screenshot.",
        })
    if b["nagad"]:
        methods.append({
            "key": "nagad",
            "name": "Nagad",
            "account_type": "Personal (Send Money)",
            "account": b["nagad"],
            "currency": "BDT",
            "rate": b["bdt_rate"],
            "qr_value": b["nagad"],
            "note": "Send Money to this Nagad number, then enter your TrxID and optional screenshot.",
        })
    if b["rocket"]:
        methods.append({
            "key": "rocket",
            "name": "Rocket",
            "account_type": "Personal (Send Money)",
            "account": b["rocket"],
            "currency": "BDT",
            "rate": b["bdt_rate"],
            "qr_value": b["rocket"],
            "note": "Send Money to this Rocket number, then enter your TrxID and optional screenshot.",
        })
    if b["binance_id"]:
        methods.append({
            "key": "binance_id",
            "name": "Binance Pay",
            "account_type": "Binance Pay ID",
            "account": b["binance_id"],
            "currency": "USD",
            "rate": 1.0,
            "qr_value": b["binance_id"],
            "note": "Transfer USDT to this Binance Pay ID, then submit your Order ID.",
        })
    if b["usdt_trc20"]:
        methods.append({
            "key": "usdt_trc20",
            "name": "USDT TRC20",
            "account_type": "TRON (TRC20) Address",
            "account": b["usdt_trc20"],
            "currency": "USD",
            "rate": 1.0,
            "qr_value": b["usdt_trc20"],
            "note": "Send USDT on TRON (TRC20) network only, then submit the TxID hash.",
        })
    return methods


def find_payment_method(key: str) -> dict | None:
    k = str(key or "").strip().lower()
    for m in get_saas_payment_methods():
        if m["key"] == k:
            return m
    return None


def calc_plan_price(plan: dict, months: int = 1, billing: dict | None = None) -> dict:
    try:
        m = int(months or 1)
    except (TypeError, ValueError):
        m = 1
    if m not in VALID_MONTHS:
        m = 1
    b = billing or get_hosting_billing()
    monthly_usd = max(0.0, float((plan or {}).get("price") or 0.0))
    disc = 0.0
    if m == 3:
        disc = float(b.get("m3_disc") or 0.0)
    elif m == 6:
        disc = float(b.get("m6_disc") or 0.0)
    elif m == 12:
        disc = float(b.get("m12_disc") or 0.0)
    base_usd = round(monthly_usd * m, 2)
    total_usd = round(base_usd * (1.0 - disc / 100.0), 2)
    total_bdt = int(round(total_usd * float(b.get("bdt_rate") or 122.0)))
    return {
        "months": m,
        "monthly_usd": round(monthly_usd, 2),
        "base_usd": base_usd,
        "discount_pct": round(disc, 1),
        "total_usd": total_usd,
        "total_bdt": total_bdt,
        "duration_days": m * 30,
    }


def public_plans() -> list[dict]:
    """Return active & public hosting plans sorted by price."""
    b = get_hosting_billing()
    out = []
    for p in sstore.plans():
        if not isinstance(p, dict):
            continue
        if not p.get("active", True):
            continue
        if p.get("public") is False:
            continue
        row = dict(p)
        row["pricing"] = {str(m): calc_plan_price(p, m, b) for m in VALID_MONTHS}
        out.append(row)
    out.sort(key=lambda x: float(x.get("price") or 0))
    return out


# ---------------------------------------------------------------
#  Telegram Bot Token Verification & Info
# ---------------------------------------------------------------

def verify_bot_token(token: str, exclude_tid: str = "", for_hosting_bot: bool = False) -> dict:
    """Validate Telegram Bot Token via live getMe and ensure it is unique."""
    tok = str(token or "").strip()
    if not tok or ":" not in tok or len(tok) < 20:
        return {"ok": False, "error": "Invalid bot token format. Get a token from @BotFather."}

    if not for_hosting_bot:
        # Ensure it is not the Hosting Bot token itself
        try:
            saas_tok = config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else ""
            if saas_tok and tok == saas_tok:
                return {"ok": False, "error": "That token belongs to the platform Hosting Bot itself."}
        except Exception:
            pass

        # Duplicate tenant token check
        for t in sstore.tenants():
            if not isinstance(t, dict):
                continue
            if exclude_tid and str(t.get("id") or "") == str(exclude_tid):
                continue
            if str(t.get("telegram_token") or "").strip() == tok:
                return {"ok": False, "error": "This bot token is already active on another hosted workspace."}

    try:
        import requests as _req
        resp = _req.get(f"https://api.telegram.org/bot{tok}/getMe", timeout=8)
        j = resp.json() if resp.content else {}
        if resp.status_code == 200 and j.get("ok") and isinstance(j.get("result"), dict):
            r = j["result"]
            return {
                "ok": True,
                "bot_id": r.get("id"),
                "username": str(r.get("username") or ""),
                "first_name": str(r.get("first_name") or ""),
            }
        return {"ok": False, "error": str(j.get("description") or f"Telegram error ({resp.status_code})")}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to verify token with Telegram: {exc}"}


def hosting_bot_profile() -> dict:
    """Best-effort cached/live metadata for the separate Hosting Telegram Bot."""
    tok = config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else ""
    ss = sstore.settings() or {}
    cached_user = str(ss.get("saas_bot_username") or "").strip()
    if not tok or ":" not in tok:
        return {"configured": False, "username": ""}
    if cached_user:
        return {"configured": True, "username": cached_user}
    try:
        import requests as _req
        r = _req.get(f"https://api.telegram.org/bot{tok}/getMe", timeout=5).json()
        if r.get("ok") and isinstance(r.get("result"), dict):
            uname = str(r["result"].get("username") or "").strip()
            if uname:
                ss["saas_bot_username"] = uname
                sstore.save()
            return {"configured": True, "username": uname}
    except Exception:
        pass
    return {"configured": True, "username": ""}


# ---------------------------------------------------------------
#  SaaS Users & Origin / Source Identification
# ---------------------------------------------------------------

def _safe_user_view(u: dict | None) -> dict | None:
    if not isinstance(u, dict):
        return None
    uid = str(u.get("id") or "")
    bots = user_tenants(uid)
    return {
        "id": uid,
        "name": str(u.get("name") or "Client"),
        "email": str(u.get("email") or ""),
        "username": str(u.get("username") or ""),
        "telegram_id": int(u.get("telegram_id") or 0),
        "source": str(u.get("source") or "website"),
        "balance": round(float(u.get("balance") or 0.0), 2),
        "total_spent": round(float(u.get("total_spent") or 0.0), 2),
        "bots_count": len(bots),
        "created_at": float(u.get("created_at") or 0),
        "last_seen": float(u.get("last_seen") or 0),
    }


def get_saas_user(uid: str) -> dict | None:
    with _LOCK:
        sstore.invalidate()
        u = sstore.saas_user(str(uid or ""))
        return _safe_user_view(u)


def link_telegram_user(tg_id: int, name: str = "", username: str = "") -> dict:
    """Create or update a Hosting Bot user, preserving origin source='telegram_bot'."""
    tid_str = str(int(tg_id))
    with _LOCK:
        sstore.invalidate()
        users = sstore.saas_users()
        # Check if an existing web user already linked this telegram_id
        existing = None
        for u in users.values():
            if isinstance(u, dict) and str(u.get("telegram_id") or "") == tid_str:
                existing = u
                break
        if existing is None:
            uid = f"tg_{tid_str}"
            existing = users.get(uid)
            if not isinstance(existing, dict):
                existing = {
                    "id": uid,
                    "name": (name or username or f"User {tid_str}")[:80],
                    "email": "",
                    "password_hash": "",
                    "username": str(username or "").lstrip("@")[:60],
                    "telegram_id": int(tg_id),
                    "source": "telegram_bot",
                    "balance": 0.0,
                    "total_spent": 0.0,
                    "created_at": _now(),
                    "last_seen": _now(),
                }
                users[uid] = existing
        if name:
            existing["name"] = str(name)[:80]
        if username:
            existing["username"] = str(username).lstrip("@")[:60]
        existing["telegram_id"] = int(tg_id)
        if not existing.get("source"):
            existing["source"] = "telegram_bot"
        existing["last_seen"] = _now()
        sstore.save()
        return _safe_user_view(existing)


def register_web_user(name: str, email: str, password: str, telegram_id: int = 0) -> tuple[bool, str, dict | None]:
    name = str(name or "").strip()[:80]
    email = str(email or "").strip().lower()[:120]
    pw = str(password or "")
    try:
        tg_num = int(telegram_id or 0)
    except (TypeError, ValueError):
        tg_num = 0
    if not name or len(name) < 2:
        return False, "Please enter your full name or shop name.", None
    if not email or not _EMAIL_RE.match(email):
        return False, "Please enter a valid email address.", None
    if len(pw) < 6:
        return False, "Password must be at least 6 characters.", None

    with _LOCK:
        sstore.invalidate()
        users = sstore.saas_users()
        for u in users.values():
            if isinstance(u, dict) and str(u.get("email") or "").lower() == email:
                return False, "An account with this email already exists.", None

        # If they entered a Telegram ID that already used the Hosting Bot, upgrade/merge cleanly
        target = None
        if tg_num > 0:
            for u in users.values():
                if isinstance(u, dict) and int(u.get("telegram_id") or 0) == tg_num:
                    if u.get("password_hash"):
                        return False, "This Telegram ID is already linked to another web account.", None
                    target = u
                    break

        if target is not None:
            target["name"] = name
            target["email"] = email
            target["password_hash"] = hash_password(pw)
            target["last_seen"] = _now()
            sstore.save()
            return True, "Account linked with your Telegram profile!", _safe_user_view(target)

        uid = "web_" + _secrets.token_hex(6)
        row = {
            "id": uid,
            "name": name,
            "email": email,
            "password_hash": hash_password(pw),
            "username": "",
            "telegram_id": tg_num,
            "source": "website",
            "balance": 0.0,
            "total_spent": 0.0,
            "created_at": _now(),
            "last_seen": _now(),
        }
        users[uid] = row
        sstore.save()
        return True, "Account created!", _safe_user_view(row)


def authenticate_web_user(email: str, password: str) -> tuple[bool, str, dict | None]:
    em = str(email or "").strip().lower()
    pw = str(password or "")
    if not em or not pw:
        return False, "Email and password are required.", None
    with _LOCK:
        sstore.invalidate()
        users = sstore.saas_users()
        for u in users.values():
            if not isinstance(u, dict):
                continue
            if str(u.get("email") or "").lower() == em:
                if verify_password(pw, str(u.get("password_hash") or "")):
                    u["last_seen"] = _now()
                    sstore.save()
                    return True, "Signed in", _safe_user_view(u)
                return False, "Invalid email or password.", None
    return False, "Invalid email or password.", None


# ---------------------------------------------------------------
#  Telegram Notifications via Separate Hosting Bot
# ---------------------------------------------------------------

def _send_tg(token: str, chat_id: int | str, text: str, reply_markup: dict | None = None, parse_mode: str = "HTML") -> bool:
    tok = str(token or "").strip()
    if not tok or ":" not in tok or not chat_id:
        return False
    try:
        import requests as _req
        payload = {"chat_id": int(chat_id), "text": text, "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        r = _req.post(f"https://api.telegram.org/bot{tok}/sendMessage", json=payload, timeout=8)
        return r.status_code == 200
    except Exception:
        return False


def _esc_html(s) -> str:
    return (str(s or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;"))


def notify_hosting_owner(text: str, reply_markup: dict | None = None) -> None:
    tok = config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else ""
    owner_id = int(getattr(config, "ADMIN_ID", 0) or 0)
    if tok and owner_id:
        threading.Thread(
            target=_send_tg,
            args=(tok, owner_id, text, reply_markup),
            daemon=True,
        ).start()


def notify_hosting_client(tg_id: int | str | None, text: str) -> None:
    tok = config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else ""
    if tok and tg_id and str(tg_id).lstrip("-").isdigit() and int(tg_id) != 0:
        threading.Thread(
            target=_send_tg,
            args=(tok, int(tg_id), text, None),
            daemon=True,
        ).start()


# ---------------------------------------------------------------
#  SaaS Wallet Deposits (bKash / Nagad / Rocket / Binance Pay / TRC20)
# ---------------------------------------------------------------

def _is_txid_duplicate(txid: str) -> bool:
    tx = str(txid or "").strip().lower()
    if not tx:
        return False
    for d in sstore.saas_deposits():
        if isinstance(d, dict) and str(d.get("txid") or "").strip().lower() == tx and d.get("status") in ("pending", "approved"):
            return True
    for o in sstore.saas_orders():
        if isinstance(o, dict) and str(o.get("txid") or "").strip().lower() == tx and o.get("status") in ("pending", "approved"):
            return True
    return False


def create_saas_deposit(user_id: str, method_key: str, amount_raw: float, txid: str,
                        photo_b64: str = "", source: str = "website") -> tuple[bool, str, dict | None]:
    m = find_payment_method(method_key)
    if not m:
        return False, "Selected payment method is not enabled.", None
    try:
        amt_in = float(amount_raw or 0)
    except (TypeError, ValueError):
        return False, "Please enter a valid payment amount.", None
    if amt_in <= 0:
        return False, "Amount must be greater than zero.", None
    tx = str(txid or "").strip()[:120]
    if not tx or len(tx) < 4:
        return False, "Please enter a valid Transaction / Order ID.", None

    if m["currency"] == "BDT":
        amount_usd = round(amt_in / float(m["rate"] or 122.0), 2)
    else:
        amount_usd = round(amt_in, 2)
    if amount_usd < 0.5:
        return False, "Minimum deposit equivalent is $0.50 USD.", None

    photo = str(photo_b64 or "").strip()
    if len(photo) > 2_000_000:
        return False, "Screenshot file is too large (max ~1.5 MB).", None

    with _LOCK:
        sstore.invalidate()
        user = sstore.saas_user(user_id)
        if not user:
            return False, "Account not found.", None
        if _is_txid_duplicate(tx):
            return False, "This Transaction ID has already been submitted.", None

        dep_id = "sdep_" + _secrets.token_hex(5)
        row = {
            "id": dep_id,
            "user_id": str(user_id),
            "user_name": str(user.get("name") or "Client"),
            "user_email": str(user.get("email") or ""),
            "telegram_id": int(user.get("telegram_id") or 0),
            "method": m["key"],
            "method_name": m["name"],
            "currency": m["currency"],
            "amount_raw": round(amt_in, 2),
            "amount_usd": amount_usd,
            "txid": tx,
            "photo_b64": photo,
            "source": "telegram_bot" if source == "telegram_bot" else "website",
            "status": "pending",
            "created_at": _now(),
            "resolved_at": 0,
            "resolved_by": "",
            "note": "",
        }
        sstore.saas_deposits().insert(0, row)
        del sstore.saas_deposits()[500:]
        sstore.save()

    origin_lbl = "Telegram Bot" if row["source"] == "telegram_bot" else "Website"
    amt_str = f"{row['amount_raw']:g} BDT (~${amount_usd:.2f})" if m["currency"] == "BDT" else f"${amount_usd:.2f} USD"
    msg = (
        f"💳 <b>New Hosting Wallet Deposit</b>\n\n"
        f"🆔 ID: <code>{dep_id}</code>\n"
        f"👤 Client: <b>{_esc_html(row['user_name'])}</b>\n"
        f"🌐 Origin: <b>{origin_lbl}</b>\n"
        f"💰 Method: <b>{_esc_html(m['name'])}</b>\n"
        f"💵 Amount: <b>{amt_str}</b>\n"
        f"🧾 TrxID: <code>{_esc_html(tx)}</code>"
    )
    kb = {"inline_keyboard": [[
        {"text": "✅ Approve & Credit", "callback_data": f"saas_app_dep:{dep_id}"},
        {"text": "❌ Reject", "callback_data": f"saas_rej_dep:{dep_id}"},
    ]]}
    notify_hosting_owner(msg, kb)
    return True, "Deposit submitted for approval!", row


def approve_saas_deposit(dep_id: str, actor: str = "superadmin") -> tuple[bool, str, dict | None]:
    with _LOCK:
        sstore.invalidate()
        dep = next((d for d in sstore.saas_deposits() if isinstance(d, dict) and d.get("id") == dep_id), None)
        if not dep:
            return False, "Deposit request not found.", None
        if dep.get("status") != "pending":
            return False, f"Deposit already marked {dep.get('status')}.", dep

        user = sstore.saas_user(dep.get("user_id"))
        if not user:
            return False, "Customer account no longer exists.", dep

        amt = round(float(dep.get("amount_usd") or 0.0), 2)
        user["balance"] = round(float(user.get("balance") or 0.0) + amt, 2)
        dep["status"] = "approved"
        dep["resolved_at"] = _now()
        dep["resolved_by"] = str(actor or "superadmin")
        sstore.append_audit("saas.deposit.approve", f"Approved ${amt:.2f} ({dep.get('method_name')}) for {dep.get('user_name')}", actor=actor, target=dep_id)
        sstore.save()

    notify_hosting_client(
        user.get("telegram_id"),
        f"✅ <b>Deposit Approved!</b>\n\n"
        f"💵 Credited: <b>${amt:.2f} USD</b>\n"
        f"💰 New Wallet Balance: <b>${user['balance']:.2f} USD</b>\n"
        f"🧾 TrxID: <code>{_esc_html(dep.get('txid'))}</code>\n\n"
        f"You can now deploy any hosting plan directly from 🚀 <b>Hosting Plans</b>!"
    )
    return True, f"Approved ${amt:.2f} USD.", dep


def reject_saas_deposit(dep_id: str, reason: str = "", actor: str = "superadmin") -> tuple[bool, str, dict | None]:
    with _LOCK:
        sstore.invalidate()
        dep = next((d for d in sstore.saas_deposits() if isinstance(d, dict) and d.get("id") == dep_id), None)
        if not dep:
            return False, "Deposit request not found.", None
        if dep.get("status") != "pending":
            return False, f"Deposit already marked {dep.get('status')}.", dep
        dep["status"] = "rejected"
        dep["note"] = str(reason or "Rejected by owner")[:200]
        dep["resolved_at"] = _now()
        dep["resolved_by"] = str(actor or "superadmin")
        user = sstore.saas_user(dep.get("user_id"))
        sstore.append_audit("saas.deposit.reject", f"Rejected deposit {dep_id} ({dep.get('user_name')})", actor=actor, target=dep_id)
        sstore.save()

    if user and user.get("telegram_id"):
        notify_hosting_client(
            user.get("telegram_id"),
            f"❌ <b>Deposit Rejected</b>\n\n"
            f"🧾 ID: <code>{dep_id}</code>\n"
            f"📝 Note: {_esc_html(dep['note'])}"
        )
    return True, "Deposit rejected.", dep


# ---------------------------------------------------------------
#  Provisioning, Hosting Orders & Client Access Formatting
# ---------------------------------------------------------------

def format_tenant_access(t: dict, base_url: str = "") -> dict:
    tid = str(t.get("id") or "")
    share_base = (base_url or _share_base_url()).rstrip("/")
    _tn.ensure_credentials(tid, base_url=share_base)
    st = _tn.status(tid)
    lim = _tn.plan_limits(tid)
    exp = float(t.get("expires_at") or 0)
    now_ts = _now()
    expired = bool(exp > 0 and now_ts > exp)
    days_left = max(0, int((exp - now_ts) // 86400)) if exp > 0 and not expired else (0 if expired else None)
    sc = str(t.get("short_code") or tid).strip()
    cd = _tn.normalize_custom_domain(t.get("custom_domain") or "")
    kind = _tn.effective_kind(t)
    short_admin_path = f"/c/{sc}"
    short_store_path = f"/s/{sc}"
    if cd:
        full_admin_url = f"https://{cd}/admin"
        full_store_url = f"https://{cd}/"
    elif share_base:
        full_admin_url = share_base + short_admin_path
        full_store_url = share_base + short_store_path
    else:
        full_admin_url = short_admin_path
        full_store_url = short_store_path

    return {
        "id": tid,
        "name": str(t.get("name") or tid),
        "short_code": sc,
        "package_id": str(t.get("package_id") or ""),
        "plan_name": str(t.get("plan_name") or "Custom"),
        "kind": kind,
        "bot_username": str(t.get("bot_username") or ""),
        "admin_token": str(t.get("admin_token") or ""),
        "admin_telegram_id": str(t.get("admin_telegram_id") or ""),
        "short_admin_url": short_admin_path,
        "short_store_url": short_store_path,
        "admin_url": full_admin_url,
        "store_url": full_store_url,
        "running": bool(st.get("running")),
        "pid": st.get("pid") or 0,
        "status": st.get("status") or str(t.get("status") or "stopped"),
        "uptime": st.get("uptime") or 0,
        "sub_status": str(t.get("sub_status") or "active"),
        "expires_at": exp,
        "days_left": days_left,
        "expired": expired,
        "months": int(t.get("months") or 1),
        "source": str(t.get("source") or "admin_manual"),
        "owner_saas_id": str(t.get("owner_saas_id") or ""),
        "cpu_limit_pct": lim.get("cpu_pct") or 0,
        "ram_mb": st.get("ram_mb"),
        "ram_limit_mb": lim.get("ram_mb") or 0,
        "storage_mb": st.get("storage_mb") or 0.0,
        "storage_limit_mb": lim.get("storage_mb") or 0,
        "last_error": str(t.get("last_error") or ""),
        "created": float(t.get("created") or 0),
    }


def user_tenants(user_id: str) -> list[dict]:
    """Return all hosted client bots owned by SaaS user_id."""
    uid = str(user_id or "")
    u = sstore.saas_user(uid) or {}
    tg = str(u.get("telegram_id") or "")
    rows = []
    for t in sstore.tenants():
        if not isinstance(t, dict):
            continue
        owner_id = str(t.get("owner_saas_id") or "")
        if owner_id == uid or (tg and tg != "0" and str(t.get("admin_telegram_id") or "") == tg and owner_id.startswith("tg_")):
            rows.append(t)
    rows.sort(key=lambda r: float(r.get("created") or 0), reverse=True)
    return rows


def user_owns_tenant(user_id: str, tid: str) -> dict | None:
    for t in user_tenants(user_id):
        if str(t.get("id") or "") == str(tid or ""):
            return t
    return None


def _provision_and_boot_tenant(
    *,
    user: dict,
    plan: dict,
    months: int,
    shop_name: str,
    bot_token: str,
    bot_username: str,
    admin_tg_id: str,
    source: str,
    order_id: str,
    base_url: str = "",
) -> dict:
    raw_kind = str(plan.get("kind") or "web").strip().lower()
    kind = "admin" if raw_kind in ("bot", "admin") else "web"
    short_code = _tn.generate_short_code(shop_name)
    admin_token = _tn.generate_admin_token()
    expires = _now() + (months * 30 * 86400)
    tid = "tn_" + _secrets.token_hex(6)

    row = {
        "id": tid,
        "name": shop_name[:60],
        "short_code": short_code,
        "custom_domain": "",
        "kind": kind,
        "category": "hosted",
        "note": f"Provisioned via Hosting Order {order_id} ({months}m, {source})",
        "allow_terminal": False,
        "node_id": "",
        "package_id": str(plan.get("id") or ""),
        "plan_name": str(plan.get("name") or "Hosted Plan"),
        "telegram_token": bot_token,
        "bot_username": bot_username,
        "admin_token": admin_token,
        "admin_telegram_id": str(admin_tg_id or ""),
        "admin_name": str(user.get("name") or ""),
        "owner_saas_id": str(user.get("id") or ""),
        "source": "telegram_bot" if source == "telegram_bot" else "website",
        "months": int(months),
        "expires_at": expires,
        "sub_status": "active",
        "status": "stopped",
        "created": _now(),
        "last_error": "",
    }
    sstore.tenants().append(row)
    sstore.subscriptions()[tid] = {
        "plan_id": row["package_id"],
        "plan_name": row["plan_name"],
        "starts_at": _now(),
        "expires_at": expires,
        "status": "active",
        "months": int(months),
        "by": source,
    }
    sstore.save()

    eff_base = (base_url or _share_base_url()).rstrip("/")
    _tn.provision(tid, base_url=eff_base)
    boot_res = _tn.start(tid)
    row["start_result"] = boot_res
    return row


def _build_credentials_message(access: dict) -> str:
    bot_at = f"@{_esc_html(access['bot_username'])}" if access.get("bot_username") else "Your Bot"
    lines = [
        f"🎉 <b>Your Hosted Bot is Live!</b>\n",
        f"🏷 Shop: <b>{_esc_html(access['name'])}</b>",
        f"🤖 Telegram Bot: {bot_at}",
        f"📦 Plan: <b>{_esc_html(access['plan_name'])}</b> ({access['months']} Month{'s' if access['months'] != 1 else ''})",
        f"🟢 Status: <b>{'Running' if access['running'] else 'Provisioned'}</b>\n",
        f"🔑 <b>A-to-Z Admin Access:</b>",
        f"• Telegram Admin: Send <code>/admin</code> inside {bot_at}",
    ]
    if access.get("kind") == "web":
        lines.extend([
            f"• Web Admin Panel: <code>{_esc_html(access['admin_url'])}</code>",
            f"• Admin Login Token: <code>{_esc_html(access['admin_token'])}</code>",
            f"• Web Storefront: <code>{_esc_html(access['store_url'])}</code>",
        ])
    else:
        lines.append("• Access Mode: Telegram Bot Admin Only (/admin)")
    lines.append("\nManage, restart, or renew anytime from 🤖 <b>My Hosted Bots</b> or the Hosting Website!")
    return "\n".join(lines)


def create_hosting_order(
    *,
    user_id: str,
    plan_id: str,
    months: int,
    shop_name: str,
    bot_token: str,
    admin_tg_id: str | int,
    pay_mode: str = "wallet",
    method_key: str = "",
    txid: str = "",
    photo_b64: str = "",
    source: str = "website",
    base_url: str = "",
) -> tuple[bool, str, dict | None]:
    try:
        m = int(months or 1)
    except (TypeError, ValueError):
        m = 1
    if m not in VALID_MONTHS:
        return False, "Select 1, 3, 6, or 12 months.", None

    sname = str(shop_name or "").strip()[:60]
    if not sname or len(sname) < 2:
        return False, "Shop / Bot name is required (at least 2 characters).", None

    admin_id_str = str(admin_tg_id or "").strip()
    if not admin_id_str or not admin_id_str.lstrip("-").isdigit():
        return False, "A valid numeric Admin Telegram ID is required so you can manage your bot.", None

    plan = sstore.plan(plan_id)
    if not plan or not plan.get("active", True):
        return False, "Selected hosting plan is unavailable.", None

    # Live Telegram verification
    tok = str(bot_token or "").strip()
    tok_check = verify_bot_token(tok)
    if not tok_check.get("ok"):
        return False, tok_check.get("error") or "Invalid Telegram bot token.", None
    bot_username = str(tok_check.get("username") or "")

    price_info = calc_plan_price(plan, m)
    amount_usd = price_info["total_usd"]
    amount_bdt = price_info["total_bdt"]

    pay_mode = str(pay_mode or "wallet").strip().lower()
    if pay_mode not in ("wallet", "direct"):
        pay_mode = "wallet"

    method = None
    tx = str(txid or "").strip()[:120]
    photo = str(photo_b64 or "").strip()
    if len(photo) > 2_000_000:
        return False, "Screenshot file is too large (max ~1.5 MB).", None

    if pay_mode == "direct":
        method = find_payment_method(method_key)
        if not method:
            return False, "Choose a valid direct payment method.", None
        if not tx or len(tx) < 4:
            return False, "Please enter a valid Transaction / Order ID.", None
        if _is_txid_duplicate(tx):
            return False, "This Transaction ID has already been used.", None

    with _LOCK:
        sstore.invalidate()
        user = sstore.saas_user(user_id)
        if not user:
            return False, "User account not found.", None

        # Prevent same token duplicate in pending orders too
        for po in sstore.saas_orders():
            if isinstance(po, dict) and po.get("status") == "pending" and str(po.get("bot_token") or "") == tok:
                return False, "There is already a pending hosting order using this bot token.", None

        order_id = "ord_" + _secrets.token_hex(5)

        if pay_mode == "wallet":
            bal = float(user.get("balance") or 0.0)
            if bal < amount_usd:
                return False, f"Insufficient wallet balance (${bal:.2f} available, ${amount_usd:.2f} needed). Please deposit first.", None

            user["balance"] = round(bal - amount_usd, 2)
            user["total_spent"] = round(float(user.get("total_spent") or 0.0) + amount_usd, 2)
            sstore.save()

            tenant_row = _provision_and_boot_tenant(
                user=user,
                plan=plan,
                months=m,
                shop_name=sname,
                bot_token=tok,
                bot_username=bot_username,
                admin_tg_id=admin_id_str,
                source=source,
                order_id=order_id,
                base_url=base_url,
            )

            order_row = {
                "id": order_id,
                "user_id": str(user_id),
                "user_name": str(user.get("name") or "Client"),
                "telegram_id": int(user.get("telegram_id") or 0),
                "plan_id": str(plan.get("id") or ""),
                "plan_name": str(plan.get("name") or ""),
                "months": m,
                "amount_usd": amount_usd,
                "amount_bdt": amount_bdt,
                "pay_mode": "wallet",
                "method": "wallet",
                "method_name": "Wallet Balance",
                "txid": f"WALLET-{order_id}",
                "photo_b64": "",
                "shop_name": sname,
                "bot_token": tok,
                "bot_username": bot_username,
                "admin_telegram_id": admin_id_str,
                "source": "telegram_bot" if source == "telegram_bot" else "website",
                "status": "approved",
                "tenant_id": tenant_row["id"],
                "created_at": _now(),
                "resolved_at": _now(),
                "resolved_by": "auto_wallet",
                "base_url": (base_url or _share_base_url()).rstrip("/"),
            }
            sstore.saas_orders().insert(0, order_row)
            del sstore.saas_orders()[500:]
            sstore.append_audit(
                "saas.order.deploy",
                f"Auto-deployed {sname} ({plan.get('name')}, {m}m, ${amount_usd:.2f}, {order_row['source']})",
                actor=str(user_id),
                target=tenant_row["id"],
            )
            sstore.save()

            access = format_tenant_access(tenant_row, base_url=base_url)
            notify_hosting_client(user.get("telegram_id") or admin_id_str, _build_credentials_message(access))
            origin_lbl = "Telegram Bot" if order_row["source"] == "telegram_bot" else "Website"
            notify_hosting_owner(
                f"🚀 <b>New Bot Auto-Deployed (Wallet)</b>\n\n"
                f"🏷 Shop: <b>{_esc_html(sname)}</b> (@{_esc_html(bot_username)})\n"
                f"📦 Plan: <b>{_esc_html(plan.get('name'))}</b> · {m}m · <b>${amount_usd:.2f}</b>\n"
                f"👤 Client: <b>{_esc_html(user.get('name'))}</b>\n"
                f"🌐 Origin: <b>{origin_lbl}</b>"
            )
            return True, "Bot deployed & started!", {"deployed": True, "order": order_row, "tenant": access}

        # Direct Payment -> Pending Super Admin Approval
        order_row = {
            "id": order_id,
            "user_id": str(user_id),
            "user_name": str(user.get("name") or "Client"),
            "telegram_id": int(user.get("telegram_id") or 0),
            "plan_id": str(plan.get("id") or ""),
            "plan_name": str(plan.get("name") or ""),
            "months": m,
            "amount_usd": amount_usd,
            "amount_bdt": amount_bdt,
            "pay_mode": "direct",
            "method": method["key"],
            "method_name": method["name"],
            "txid": tx,
            "photo_b64": photo,
            "shop_name": sname,
            "bot_token": tok,
            "bot_username": bot_username,
            "admin_telegram_id": admin_id_str,
            "source": "telegram_bot" if source == "telegram_bot" else "website",
            "status": "pending",
            "tenant_id": "",
            "created_at": _now(),
            "resolved_at": 0,
            "resolved_by": "",
            "base_url": (base_url or _share_base_url()).rstrip("/"),
        }
        sstore.saas_orders().insert(0, order_row)
        del sstore.saas_orders()[500:]
        sstore.save()

    origin_lbl = "Telegram Bot" if order_row["source"] == "telegram_bot" else "Website"
    amt_str = f"{amount_bdt} BDT (~${amount_usd:.2f})" if method["currency"] == "BDT" else f"${amount_usd:.2f} USD"
    kb = {"inline_keyboard": [[
        {"text": "✅ Approve & Deploy Bot", "callback_data": f"saas_app_ord:{order_id}"},
        {"text": "❌ Reject", "callback_data": f"saas_rej_ord:{order_id}"},
    ]]}
    notify_hosting_owner(
        f"🛒 <b>New Bot Hosting Order</b>\n\n"
        f"🆔 Order: <code>{order_id}</code>\n"
        f"🏷 Shop: <b>{_esc_html(sname)}</b> (@{_esc_html(bot_username)})\n"
        f"📦 Plan: <b>{_esc_html(plan.get('name'))}</b> · {m} Month(s)\n"
        f"💰 Payment: <b>{_esc_html(method['name'])}</b> — <b>{amt_str}</b>\n"
        f"🧾 TrxID: <code>{_esc_html(tx)}</code>\n"
        f"🌐 Origin: <b>{origin_lbl}</b>",
        kb,
    )
    return True, "Order submitted! Your bot will auto-launch as soon as payment is approved.", {
        "deployed": False,
        "order": order_row,
        "tenant": None,
    }


def approve_saas_order(order_id: str, actor: str = "superadmin", base_url: str = "") -> tuple[bool, str, dict | None]:
    with _LOCK:
        sstore.invalidate()
        ord_row = next((o for o in sstore.saas_orders() if isinstance(o, dict) and o.get("id") == order_id), None)
        if not ord_row:
            return False, "Order not found.", None
        if ord_row.get("status") != "pending":
            return False, f"Order already marked {ord_row.get('status')}.", ord_row

        user = sstore.saas_user(ord_row.get("user_id")) or {
            "id": str(ord_row.get("user_id") or ""),
            "name": str(ord_row.get("user_name") or "Client"),
            "telegram_id": int(ord_row.get("telegram_id") or 0),
        }
        plan = sstore.plan(ord_row.get("plan_id"))
        if not plan:
            return False, "Original hosting plan no longer exists.", ord_row

        eff_base = (base_url or ord_row.get("base_url") or _share_base_url()).rstrip("/")
        tenant_row = _provision_and_boot_tenant(
            user=user,
            plan=plan,
            months=int(ord_row.get("months") or 1),
            shop_name=str(ord_row.get("shop_name") or "Client Shop"),
            bot_token=str(ord_row.get("bot_token") or ""),
            bot_username=str(ord_row.get("bot_username") or ""),
            admin_tg_id=str(ord_row.get("admin_telegram_id") or ""),
            source=str(ord_row.get("source") or "website"),
            order_id=order_id,
            base_url=eff_base,
        )

        ord_row["status"] = "approved"
        ord_row["tenant_id"] = tenant_row["id"]
        ord_row["resolved_at"] = _now()
        ord_row["resolved_by"] = str(actor or "superadmin")
        if ord_row.get("user_id") and sstore.saas_user(ord_row["user_id"]):
            su = sstore.saas_user(ord_row["user_id"])
            su["total_spent"] = round(float(su.get("total_spent") or 0.0) + float(ord_row.get("amount_usd") or 0.0), 2)
        sstore.append_audit("saas.order.approve", f"Approved & launched {ord_row.get('shop_name')} ({order_id})", actor=actor, target=tenant_row["id"])
        sstore.save()

    access = format_tenant_access(tenant_row, base_url=eff_base)
    notify_hosting_client(ord_row.get("telegram_id") or ord_row.get("admin_telegram_id"), _build_credentials_message(access))
    return True, "Order approved & client bot launched!", {"order": ord_row, "tenant": access}


def reject_saas_order(order_id: str, reason: str = "", actor: str = "superadmin") -> tuple[bool, str, dict | None]:
    with _LOCK:
        sstore.invalidate()
        ord_row = next((o for o in sstore.saas_orders() if isinstance(o, dict) and o.get("id") == order_id), None)
        if not ord_row:
            return False, "Order not found.", None
        if ord_row.get("status") != "pending":
            return False, f"Order already marked {ord_row.get('status')}.", ord_row
        ord_row["status"] = "rejected"
        ord_row["note"] = str(reason or "Rejected by owner")[:200]
        ord_row["resolved_at"] = _now()
        ord_row["resolved_by"] = str(actor or "superadmin")
        sstore.append_audit("saas.order.reject", f"Rejected order {order_id}", actor=actor, target=order_id)
        sstore.save()

    notify_hosting_client(
        ord_row.get("telegram_id") or ord_row.get("admin_telegram_id"),
        f"❌ <b>Hosting Order Rejected</b>\n\n"
        f"🆔 Order: <code>{order_id}</code>\n"
        f"🏷 Shop: <b>{_esc_html(ord_row.get('shop_name'))}</b>\n"
        f"📝 Note: {_esc_html(ord_row.get('note'))}"
    )
    return True, "Order rejected.", ord_row


def renew_client_bot(tid: str, months: int, user_id: str | None = None, base_url: str = "") -> tuple[bool, str, dict | None]:
    try:
        m = int(months or 1)
    except (TypeError, ValueError):
        m = 1
    if m not in VALID_MONTHS:
        return False, "Renewal must be 1, 3, 6, or 12 months.", None

    with _LOCK:
        sstore.invalidate()
        t = sstore.tenant(tid)
        if not t:
            return False, "Hosted bot not found.", None
        if user_id and not user_owns_tenant(user_id, tid):
            return False, "You do not own this hosted bot.", None

        plan = sstore.plan(t.get("package_id")) or {"id": t.get("package_id") or "", "name": t.get("plan_name") or "Plan", "price": 0}
        price_info = calc_plan_price(plan, m)
        cost_usd = price_info["total_usd"]

        if user_id:
            user = sstore.saas_user(user_id)
            if not user:
                return False, "Account not found.", None
            bal = float(user.get("balance") or 0.0)
            if bal < cost_usd:
                return False, f"Insufficient wallet balance (${bal:.2f} available, ${cost_usd:.2f} required to renew {m}m).", None
            user["balance"] = round(bal - cost_usd, 2)
            user["total_spent"] = round(float(user.get("total_spent") or 0.0) + cost_usd, 2)

        now_ts = _now()
        old_exp = float(t.get("expires_at") or 0)
        base_ts = max(now_ts, old_exp) if old_exp > 0 else now_ts
        new_exp = base_ts + (m * 30 * 86400)

        t["expires_at"] = new_exp
        t["sub_status"] = "active"
        t["months"] = int(t.get("months") or 1) + m

        sub = sstore.subscriptions().setdefault(str(tid), {})
        sub["plan_id"] = str(t.get("package_id") or "")
        sub["plan_name"] = str(t.get("plan_name") or plan.get("name") or "")
        sub["expires_at"] = new_exp
        sub["status"] = "active"
        sstore.append_audit("saas.tenant.renew", f"Renewed {t.get('name')} +{m}m (${cost_usd:.2f})", actor=str(user_id or "superadmin"), target=tid)
        sstore.save()

    st = _tn.status(tid)
    if not st.get("running") and str(t.get("telegram_token") or "").strip():
        _tn.start(tid)

    return True, f"Renewed for +{m} month(s)!", format_tenant_access(t, base_url=base_url)


def saas_overview_for_admin() -> dict:
    """Summary metrics, queues, and client origin breakdown for Super Admin."""
    sstore.invalidate()
    users = [_safe_user_view(u) for u in sstore.saas_users().values() if isinstance(u, dict)]
    users.sort(key=lambda x: x["created_at"], reverse=True)
    deposits = []
    for d in sstore.saas_deposits():
        if not isinstance(d, dict):
            continue
        row = dict(d)
        has_img = bool(row.pop("photo_b64", ""))
        row["has_photo"] = has_img
        deposits.append(row)
    orders = []
    for o in sstore.saas_orders():
        if not isinstance(o, dict):
            continue
        row = dict(o)
        tok = str(row.get("bot_token") or "")
        row["bot_token"] = (tok.split(":", 1)[0] + ":••••" + tok[-4:]) if ":" in tok and len(tok) > 8 else ("••••" if tok else "")
        orders.append(row)
    return {
        "users": users,
        "deposits": deposits,
        "orders": orders,
        "pending_deposits": sum(1 for d in deposits if d.get("status") == "pending"),
        "pending_orders": sum(1 for o in orders if o.get("status") == "pending"),
        "users_telegram": sum(1 for u in users if u.get("source") == "telegram_bot"),
        "users_website": sum(1 for u in users if u.get("source") == "website"),
    }
