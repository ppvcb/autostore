# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot — Storage Layer
  Lightweight JSON database (no SQL needed, fully async safe)
=========================================================
"""

from __future__ import annotations
import asyncio
import copy
import json
import os
import random
import secrets
import re
import string
import threading
import time

from config import (
    ADMIN_ID,
    ADMIN_USERNAME,
    CURRENCY,
    DB_FILE,
    HISTORY_CHANNEL,
    MIN_DEPOSIT,
    ORDER_CHANNEL,
    DEPOSIT_CHANNEL,
    WELCOME_TEXT,
    MYSQL_HOST,
    MYSQL_PORT,
    MYSQL_DB,
    MYSQL_USER,
    MYSQL_PASS,
    kind_belongs_to_category,
)

# ---------------------------------------------------------------
# MySQL fire-and-forget helpers
# ---------------------------------------------------------------
def _mysql_fire(fn, *args, **kwargs):
    """Fire-and-forget MySQL sync — runs in a background thread, never blocks the bot."""
    import threading
    def _run():
        try:
            fn(*args, **kwargs)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None


class _CrossProcessLock:
    def __init__(self, target_path: str):
        self.lockfile = f"{target_path}.flock"
        self.fd = None

    def __enter__(self):
        if _fcntl:
            try:
                self.fd = os.open(self.lockfile, os.O_CREAT | os.O_RDWR, 0o666)
                _fcntl.flock(self.fd, _fcntl.LOCK_EX)
            except Exception:
                pass
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.fd is not None and _fcntl:
            try:
                _fcntl.flock(self.fd, _fcntl.LOCK_UN)
                os.close(self.fd)
            except Exception:
                pass



def _mysql_cfg(settings: dict) -> dict:
    """Return the MySQL config for the bot-side real-time sync, else None.

    Credentials are resolved in this order (first non-empty wins):

      1. the values saved in the web panel (settings), if any;
      2. the cPanel environment variables (config.MYSQL_HOST / _PORT /
         _DB / _USER / _PASS).

    The manual host/port/db/user/pass form fields were removed from the
    panel — the credentials now come from cPanel env vars. Without the
    fallback in step 2 this function always returned None, so every
    bot-side sync hook (register, order, deposit, balance …) silently
    did nothing and MySQL never received the data.

    Enabled rule: an explicit ``mysql_enabled: False`` turns it off; any
    other state (True / unset) is ON as soon as real credentials exist,
    so a cPanel install with MYSQL_DB + MYSQL_USER set just works.
    """
    enabled = settings.get("mysql_enabled")
    if enabled is False:
        return None

    cfg = {
        "host": settings.get("mysql_host") or MYSQL_HOST or "localhost",
        "port": int(settings.get("mysql_port") or MYSQL_PORT or 3306),
        "db": settings.get("mysql_db") or MYSQL_DB or "",
        "user": settings.get("mysql_user") or MYSQL_USER or "",
        "pass": settings.get("mysql_pass") or MYSQL_PASS or "",
    }
    if not cfg["db"] or not cfg["user"]:
        return None
    return cfg


# ---------------------------------------------------------------
# Default seed data
# ---------------------------------------------------------------
DEFAULT_SETTINGS = {
    "welcome": WELCOME_TEXT,
    "min_deposit": MIN_DEPOSIT,
    # 💱 Dollar rate: TK per 1 USD. bKash / Nagad / Rocket payments are
    # taken in taka and must be converted before they reach the USDT
    # balance (Binance Pay is 1:1). Editable in BOTH admin panels.
    "dollar_rate": 127.0,
    # 📞 support_phone / 🔗 support_facebook removed (owner asked): the
    # Telegram admin username is the single support-contact channel now.
    # Old database.json files may still carry the keys — nothing reads them.
    "history_channel": HISTORY_CHANNEL,
    "order_channel": ORDER_CHANNEL,
    "deposit_channel": DEPOSIT_CHANNEL,
    "admin_username": ADMIN_USERNAME,
    "currency": CURRENCY,
    "maintenance": False,
    "maintenance_text": "🛠️ বটটি এখন মেইনটেন্যান্সে আছে। কিছুক্ষণ পর আবার চেষ্টা করুন।",
    # Referral system removed as per user request
    # ---- Auto backup → a Telegram chat the owner designates ----
    # backups.py ships database.json there on an interval, keeps only
    # the newest `backup_keep` copies (older ones auto-deleted) and
    # never leaves a zip on the server disk.
    "backup_enabled": True,
    "backup_chat": "",             # @channel / -100… id — bot must be able to post
    "backup_interval_hours": 24,
    "backup_keep": 7,              # newest N kept in the chat, older auto-deleted
    "backup_last": 0,              # unix time of the last successful auto backup
    # "Money first, request later" window: a bKash payment that arrived
    # before the user submitted the claim still auto-settles when the
    # claim lands within this many minutes. Generous on purpose — the
    # user may file the request an hour (or a day) later.
    "late_claim_minutes": 1440,   # = 24 hours
    "payment_methods_config": {},  # populated by migration on first load
    # Empty by default — the owner adds channels from
    # Admin Panel -> Settings -> Force Join
    "force_join_channels": [],
    "icons": {},  # admin icon overrides (write: button_icons)
    # ---- Fake Product ----
    "fake_mode": False,        # owner's switch: shows 1000 fake products to customer
    "fake_total": 1000,        # the number shown (real DB stays the same)    # ---- Business bulk (wholesale) ----
    "business_enabled": True,
    "business_min_qty": 1000,
    "business_discount": 10.0,  # % off retail price, auto-applied
    "business_packs": [1000, 2000, 3000, 10000],
    "business_packages": [
        {"id": "bronze", "name": "Bronze Reseller", "min_deposit": 500, "discount_pct": 5.0, "badge": "🥉", "desc": "Starter reseller wholesale tier"},
        {"id": "silver", "name": "Silver VIP", "min_deposit": 2000, "discount_pct": 10.0, "badge": "🥈", "desc": "Popular reseller wholesale tier"},
        {"id": "gold", "name": "Gold Wholesaler", "min_deposit": 5000, "discount_pct": 15.0, "badge": "🥇", "desc": "High volume wholesale orders"},
        {"id": "platinum", "name": "Platinum Enterprise", "min_deposit": 10000, "discount_pct": 25.0, "badge": "💎", "desc": "Maximum wholesale tier"},
    ],
    # ---- Crypto / Trust Wallet Auto Payment (no phone SMS app required) ----
    "crypto_auto_pay": {
        "enabled": False,
        "wallet_label": "Trust Wallet",
        "usdt_trc20": "",
        "usdt_bep20": "",
        "btc_address": "",
        "eth_address": "",
        "require_txid": True,
        "note": "",
    },
    # ---- Storefront Live Tools, Redeem & Referral ----
    "tools_2fa_enabled": True,
    "tools_proxy_enabled": True,
    "tools_number_enabled": True,
    "redeem_enabled": True,
    "referral_enabled": True,
    "referral_commission": 5.0,
    # ---- Trusted Mail (temp-mail delivery via admin's own mail site) ----
    "trusted_mail_api_url": "",     # e.g. https://earnfast.cyou/api
    "trusted_mail_api_key": "",     # the site's API key
    "trusted_mail_domain": "",      # domain the bot creates mailboxes on
    # ---- Web Store Mini App (opens on the "Web Store" menu button) ----
    # Public HTTPS URL of the Mini App (e.g. https://yoursite.com/store/)
    "web_store_url": "",
    # ---- AI Agent plugin ----
    "ai_agent": {
        "provider": "gemini",
        "api_key": "",
        "model": "gemini-2.0-flash",
        "system_prompt": "",
        "base_url": "",
        "enabled": False,
        "active_model": "",   # id of the model chosen in the model manager
    },
    # Own model library: the owner may register as many models as he
    # wants — Gemini, OpenAI, OpenRouter or ANY OpenAI-compatible third
    # party endpoint — each with its own key/base URL, then switch
    # between them from the AI Agent page.
    "ai_models": [],
}

DEFAULT_CATEGORIES = [
    {"id": "vpn", "name": "ALL VPN", "emoji": "🔑", "on": True},
    {"id": "mail", "name": "Trusted Mail", "emoji": "✉️", "on": True},
    {"id": "proxy", "name": "Proxy", "emoji": "🧿", "on": True},
]

SEED_BOTS = [
    # ---- VPN ----
    dict(cat="vpn", name="Nord VPN 7days", price=25.0, stock=5, emoji="🔵", kind="vpn",
         desc="NordVPN Premium • 7 Days • 10 Device"),
    dict(cat="vpn", name="SURFSHARK VPN 7 DAYS", price=25.0, stock=10, emoji="🟢", kind="vpn",
         desc="Surfshark Premium • 7 Days • Unlimited Device"),
    dict(cat="vpn", name="HMA VPN 7 DAYS", price=25.0, stock=10, emoji="🔴", kind="vpn",
         desc="HideMyAss Premium • 7 Days"),
    dict(cat="vpn", name="TURBO VPN 7 DAYS", price=25.0, stock=10, emoji="🟡", kind="vpn",
         desc="Turbo VPN Premium • 7 Days"),
    dict(cat="vpn", name="Express VPN 3 days", price=15.0, stock=10, emoji="⚫", kind="vpn",
         desc="ExpressVPN Premium • 3 Days"),
    dict(cat="vpn", name="Blitdefender 7Days", price=25.0, stock=10, emoji="🔴", kind="vpn",
         desc="Bitdefender Premium VPN • 7 Days"),
    dict(cat="vpn", name="PIA VPN 7 days", price=25.0, stock=10, emoji="🟢", kind="vpn",
         desc="Private Internet Access • 7 Days"),
    # ---- MAIL (Trusted Mail) ----
    dict(cat="mail", name="Meta AI OTP access", price=0.50, stock=0, emoji="🔐", kind="mail_otp",
         desc="Meta AI OTP access • 30 days"),
    dict(cat="mail", name="Meta Horizon", price=0.60, stock=0, emoji="🌌", kind="mail_horizon",
         desc="Meta Horizon account • 30 days"),
    # ---- PROXY ----
    dict(cat="proxy", name="9 proxy 100MB", price=15.0, stock=20, emoji="🧿",
         desc="9 Proxy • 100MB • Residential"),
    dict(cat="proxy", name="9 Proxy 1GB CD key", price=117.0, stock=20, emoji="💿",
         desc="9 Proxy • 1GB • CD Key"),
    dict(cat="proxy", name="Rapid proxy 1GB CD key", price=145.0, stock=20, emoji="⚡",
         desc="Rapid Proxy • 1GB • CD Key"),
]

EMPTY_DB = {
    "settings": DEFAULT_SETTINGS,
    "categories": DEFAULT_CATEGORIES,
    "users": {},
    "products": [],
    "deposits": [],
    "jobs": [],
    "broadcasts": [],
    "dead_users": [],
    # Shipped backups tracked by backups.py (oldest first):
    # {"time", "chat", "message_id", "file_id", "size"}
    "backups": [],
    "orders": [],
    # ADMIN_ID may be 0 on a fresh install — an empty list means
    # "no owner yet" and the first /start claims it.
    "admins": [ADMIN_ID] if ADMIN_ID else [],
    # Helper admins: operational staff (orders/deposits/products) with NO
    # access to users, broadcast or settings, and NO direct clear/delete.
    "helpers": [],
    # Pending owner-approval requests (helper clear/delete asks).
    "approvals": [],
    # Proxy list (Proxy Manager — bot + web panel). One entry per line:
    # {"url", "status": none|alive|dead, "latency_ms", "checked", "error"}
    "proxies": [],
    "counters": {"product": 0, "user": 0},
    # Promo codes: [{"code","amount","max_uses","uses":[uid1,uid2,...],"created","note"}]
    "promo_codes": [],
    # Anonymized live storefront tool checks (2FA, Proxy): [{"user_id","label","text","time"}]
    "live_activity": [],
    # NOTE: the Super Admin business layer (packages, subscriptions,
    # support chats, VPS nodes) is NOT here. It lives in its own file —
    # data/superadmin.json — because this file is rewritten wholesale by
    # whichever process saves last, and that would erase it.
    # See web/superstore.py.
}


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------
def new_id(prefix: str = "", length: int = 10) -> str:
    alphabet = string.ascii_lowercase + string.digits
    body = "".join(random.choice(alphabet) for _ in range(length))
    return f"{prefix}{body}" if prefix else body


def now() -> float:
    return time.time()


def fmt_ts(ts: float = None) -> str:
    ts = ts or now()
    return time.strftime("%Y-%m-%d %I:%M %p", time.localtime(ts))


def money(value: float) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "0.00"


def money_with_currency(value: float, currency: str = "USDT") -> str:
    """Format money with currency and space for better readability."""
    try:
        return f"{float(value):.2f} {currency}"
    except (TypeError, ValueError):
        return f"0.00 {currency}"


# Import money_with_currency into storage namespace for easy access
money_fmt = money_with_currency


# ---------------------------------------------------------------
#  Input guards
# ---------------------------------------------------------------
# A user can type "inf" / "nan", or the Mini App can post 1e309.
# float() accepts both, `inf < 100` is False (so the minimum check
# passes) and json.dump then writes the non-standard `Infinity`
# token into database.json — which JSON.parse refuses to read.
# Every number that reaches the database goes through safe_float().
_MAX_MONEY = 1e12


def safe_float(value, default: float = 0.0) -> float:
    """Coerce to a finite float. NaN/inf/garbage -> ``default``."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out or out in (float("inf"), float("-inf")):
        return default
    if abs(out) > _MAX_MONEY:
        return default
    return out


def is_valid_money(value) -> bool:
    """True only for a real, finite, in-range amount."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return False
    if out != out or out in (float("inf"), float("-inf")):
        return False
    return 0 <= out <= _MAX_MONEY


def safe_str(value, limit: int = 200) -> str:
    """Coerce to text and cap the length so nothing huge is stored."""
    text = "" if value is None else str(value)
    return text.strip()[:limit]


# ---------------------------------------------------------------
#  Deposit maths — shared by the bot, the SMS webhook and the
#  web admin so all three agree on what a deposit is worth.
# ---------------------------------------------------------------
# A deposit can be paid in parts ("divider"):
#   claimed 1000  →  SMS says 500  →  status stays PENDING,
#   paid 500, remaining 500         →  user sends the rest
#   SMS says 500  →  paid 1000      →  APPROVED, 1000 credited
# Every part keeps its own TxID so the admin can still audit what
# actually arrived on the wallet.

# A deposit that is waiting for money (manual or auto).
DEPOSIT_OPEN_STATUSES = ("pending", "partial", "flagged", "blocked")
# Terminal states — no more money can arrive.
DEPOSIT_CLOSED_STATUSES = ("approved", "rejected", "expired")
# Tolerance: bKash fees and rounding must not look like a short payment.
DEPOSIT_EPS = 0.01


def dollar_rate() -> float:
    """Bangladeshi TK that equal 1 USD — the owner-set exchange rate.

    bKash / Nagad / Rocket take TK, the shop balances in USDT, so every
    TK payment has to be divided by this rate before it can be credited.
    Editable in BOTH admin panels (Payment Management). A broken value
    falls back to 127 so the maths never divides by zero — and the same
    guard also rejects the number typed the WRONG WAY ROUND: a rate of
    0.008 (the USD-per-TK value instead of TK-per-USD) *divides* the
    money by a fraction, so a 3,000 TK claim became 375,000 "USDT" and
    the dashboard showed millions. Nothing between 1 and 1000 TK is a
    real taka rate, so anything outside that window uses the default.
    """
    try:
        rate = safe_float(db.setting("dollar_rate", 127.0))
    except Exception:
        rate = 127.0
    return rate if 1.0 <= rate <= 1000.0 else 127.0


def bdt_to_usd(amount) -> float:
    """TK a payment arrived in → USDT credited to the balance."""
    return round(safe_float(amount) / dollar_rate(), 2)


def usd_to_bdt(amount) -> float:
    """USDT the shop thinks in → TK the customer actually sends."""
    return round(safe_float(amount) * dollar_rate(), 2)


def deposit_currency(dep) -> str:
    """The currency a deposit's money lives in: "BDT" or "USD".

    The row itself carries ``currency`` from creation. Older rows
    (written before this field existed) fall back to the currency of the
    payment method they name — so the live server's open rows upgrade
    without any manual step.

    A taka wallet is taka WHATEVER a stale row says: bKash / Nagad /
    Rocket take TK, so if either the row or the method it names knows
    "BDT" the money is TK. Guessing "USD" here would show a 100,000 TK
    claim as 100,000 USDT — the exact millions the dashboard used to
    print.
    """
    cur = str((dep or {}).get("currency", "")).strip().upper()
    name = str((dep or {}).get("method", "")).strip().lower()
    method_cur = method_currency(name) if name else ""
    if cur == "BDT" or method_cur == "BDT":
        return "BDT"
    if cur:
        return cur
    if method_cur:
        return method_cur
    return "USD"


def deposit_is_bdt(dep) -> bool:
    """True when this deposit's money is Bangladeshi TK, not USDT."""
    return deposit_currency(dep) == "BDT"


def method_currency(method: str) -> str:
    """The currency a payment METHOD takes money in: "BDT" or "USD".

    The shop's own settings know it (the owner's Payment Management tab
    stores it per method); the shipped defaults are the fallback. This is
    what a NEW deposit row must default to when the caller did not say —
    a bKash claim is TK, always, and getting it wrong would credit
    1000 TK as 1000 USDT.
    """
    name = str(method or "").strip()
    if not name:
        return ""
    low = name.lower()
    rows = (db.data.get("settings", {}).get("payment_methods_config") or {})
    for key, row in rows.items():
        if not isinstance(row, dict):
            continue
        if low in (str(key).strip().lower(),
                   str(row.get("name", "")).strip().lower()):
            cur = str(row.get("currency") or "").strip().upper()
            if cur:
                return cur
    try:
        from config import DEPOSIT_METHODS as _DM

        row = _DM.get(low) or {}
        cur = str(row.get("currency") or "").strip().upper()
        if cur:
            return cur
        for _k, _r in _DM.items():
            if str(_r.get("name", "")).strip().lower() == low:
                return str(_r.get("currency") or "").strip().upper()
    except Exception:
        pass
    return ""


def deposit_unit(dep) -> str:
    """The money LABEL a deposit's numbers are shown with.

    "TK" for the local wallets (bKash / Nagad / Rocket take taka) and
    the shop currency ("USDT") for everything that already thinks in
    dollars. Every screen that prints the row's amounts uses this — so
    a 500 TK payment can never again be worded "500 USDT".
    """
    return "TK" if deposit_is_bdt(dep) else db.currency


def deposit_claimed(dep: dict) -> float:
    """Total the user said they would deposit."""
    return safe_float(dep.get("claimed_amount") or dep.get("amount", 0))


def deposit_paid(dep: dict) -> float:
    """Money actually verified so far (SMS parts + manual approval)."""
    paid = safe_float(dep.get("paid_amount"))
    if paid:
        return paid
    # Legacy / auto-approved rows: the credited amount IS the paid amount.
    if dep.get("status") == "approved":
        return safe_float(dep.get("credited") or dep.get("amount", 0))
    return 0.0


def deposit_remaining(dep: dict) -> float:
    """How much is still owed before the deposit can be approved."""
    left = deposit_claimed(dep) - deposit_paid(dep)
    return round(left, 2) if left > DEPOSIT_EPS else 0.0


def pop_deposit_waiting(dep: dict):
    """Detach the 'waiting for approval' message refs from a deposit row.

    The deposit wizard stores the id of the "screenshot was sent — 2-5
    minutes" message on the row so that every approve/reject path can
    remove it exactly once. Popping is what releases those refs — the
    same decision can never delete a different (or twice the) message.

    Returns (chat_id, message_id); either may be None when not set.
    """
    try:
        mid = int(dep.pop("waiting_msg_id", 0) or 0)
        chat = int(dep.pop("waiting_chat_id", 0) or dep.get("user_id") or 0)
    except Exception:
        return None, None
    return (chat or None), (mid or None)


def deposit_is_partial(dep: dict) -> bool:
    """True while part of the money has arrived but the rest is missing."""
    return (dep.get("status") in ("pending", "partial")
            and deposit_paid(dep) > 0
            and deposit_remaining(dep) > 0)


def deposit_is_open(dep: dict) -> bool:
    return dep.get("status") in DEPOSIT_OPEN_STATUSES


def deposit_progress(dep: dict) -> float:
    """0.0 – 1.0, how much of the claim has been paid."""
    claimed = deposit_claimed(dep)
    if claimed <= 0:
        return 0.0
    return max(0.0, min(1.0, round(deposit_paid(dep) / claimed, 4)))


def deposit_credit_amount(dep: dict) -> float:
    """What approving this deposit credits to the balance, in USDT.

    A part-paid deposit is only ever worth what really arrived —
    the missing part is credited when (and only when) it arrives.
    An overpaid deposit: any extra the fraud guard held (``extra_held``)
    is NOT part of the credit — support resolves it with a screenshot.

    The row keeps its money in the currency it was PAID in (bKash /
    Nagad / Rocket take TK), so a BDT row is divided by the owner's
    dollar rate here — the single conversion point both admin panels
    ride on. A USD row (Binance Pay) credits 1:1, exactly as before.
    """
    paid = deposit_paid(dep)
    out  = paid if paid > 0 else safe_float(dep.get("amount", 0))
    held = safe_float(dep.get("extra_held"))
    if held > 0:
        out -= held
    out = round(max(out, 0.0), 2)
    if deposit_is_bdt(dep):
        return bdt_to_usd(out)
    return out


def deposit_still_owed_after(dep: dict, credited: float) -> float:
    """How much of the claim is still missing AFTER ``credited`` was paid.

    ``deposit_remaining`` is a snapshot taken before the money lands, so
    comparing it after an approval made fully covered deposits look
    part-paid ("still owed 20" right after crediting 20 of 20). This is
    the value the messages must use.

    ``credited`` arrives in the SHOP currency (USDT). A taka claim is
    compared in its own money — $3.94 credited against a 500 TK claim is
    "500 TK credited", never 3.94.
    """
    if deposit_is_bdt(dep):
        credited = usd_to_bdt(credited)
    return round(max(deposit_remaining(dep) - safe_float(credited), 0.0), 2)


# ===============================================================
#  TRXID BURN-ONCE REGISTRY
# ===============================================================
# One transaction = one payment = one payout, forever. The FIRST deposit
# a TrxID lands on burns it: a later request with the SAME TrxID is
# refused at submission, the SMS engine refuses to bank it, and — even
# if a duplicate still slips through — an admin's approve turns into an
# automatic reject. There is no manual reset for a burned TxID.
_PGW_PLACEHOLDER_TXIDS = ("pgw_pending",)

# ===============================================================
#  DUPLICATE-TxID ABUSE LIMITS  (anti-fraud, owner's rules)
# ===============================================================
#  1st reuse → rejected silently
#  2nd reuse → rejected + WARNING   (TXID_DUP_WARN_AT)
#  3rd reuse → rejected + ACCOUNT BLOCKED   (TXID_DUP_BLOCK_AT)
#  same TxID attempted 4 times by anyone → dead rows deleted + block
TXID_DUP_WARN_AT = 2
TXID_DUP_BLOCK_AT = 3
TXID_SAME_BLOCK_AT = 4


def txid_key(raw) -> str:
    """A TxID always compares in normalized form: uppercase alphanumerics."""
    return "".join(c for c in safe_str(raw, 64).upper() if c.isalnum())


def deposit_txids(dep: dict) -> list:
    """Every real TxID one deposit carries — its own plus each part, unique.

    The ``PGW_PENDING`` placeholder is skipped: it is not a real
    transaction, only a marker until the bKash callback writes the one
    true ``trxID``.
    """
    out, seen = [], set()
    def _add(raw):
        text = safe_str(raw, 64)
        if not text or text.lower() in _PGW_PLACEHOLDER_TXIDS:
            return
        key = txid_key(text)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    _add(dep.get("txid"))
    for part in dep.get("parts") or []:
        if isinstance(part, dict):
            _add(part.get("txid"))
    return out


def deposit_txid_dupes(dep: dict) -> list:
    """Every OTHER deposit that already carries one of this row's TxIDs.

    Empty list = this deposit's TrxIDs are honest and exclusive. Used by
    the stuck screens so an admin sees the clash BEFORE touching money,
    and never as a plan-b: the submission, SMS engine and both approval
    paths each enforce the burn-once rule on their own.
    """
    out = []
    try:
        for key in deposit_txids(dep):
            for other in db.deposits_using_txid(key, exclude_id=dep.get("id")):
                oid = str(other.get("id") or "?")
                if oid not in [o for o, _ in out]:
                    out.append((oid, other.get("status", "")))
    except Exception:
        pass
    return out


def deposit_stuck_reasons(dep: dict, partial_ttl_hours: float = 72.0) -> list:
    """Why an admin has to look at this deposit.

    Empty list = nothing wrong. Used by the "Fix stuck" screens in
    both the Telegram panel and the web admin.
    """
    reasons = []
    status = dep.get("status", "pending")
    ts = safe_float(dep.get("time"))
    age_h = (now() - ts) / 3600.0 if ts else 0.0

    # Balance credited but the status never flipped (crash between the
    # two writes) — re-approving it would pay the user twice.
    if status != "approved" and dep.get("credited"):
        reasons.append("credited_but_not_approved")

    if status in ("flagged", "blocked"):
        reasons.append(f"{status}")

    # A claim the fake-TrxID sweeper auto-rejected: it needs an admin eye
    # either way — accept it (the money never came) or rescue a real
    # payment the phone never forwarded. It stays on the Fix screens
    # until reviewed or settled by a late SMS.
    if (status == "rejected" and dep.get("flag_reason") == "fake_txid"
            and not dep.get("credited")):
        reasons.append("auto_rejected_no_sms")

    if deposit_is_partial(dep):
        reasons.append("partial")
        if age_h >= partial_ttl_hours:
            reasons.append("partial_expired")

    # Waiting on money that never turned up.
    if status == "pending" and deposit_paid(dep) <= 0 and age_h >= partial_ttl_hours:
        reasons.append("no_payment_for_72h")

    # bKash PGW created the row but the callback never landed.
    if status == "pending" and str(dep.get("txid", "")).upper() == "PGW_PENDING" \
            and age_h >= 1:
        reasons.append("pgw_callback_missing")

    # A stuck part: the user gave a TxID for the remainder but the SMS
    # never confirmed it. ONLY while the deposit is still open — an
    # already approved/rejected row keeps its parts as history, and an
    # admin who approved a manual payment over an unverified part must
    # not see that finished deposit cry "stuck" forever.
    if deposit_is_open(dep):
        for part in dep.get("parts") or []:
            if isinstance(part, dict) and safe_float(part.get("amount")) <= 0:
                reasons.append("part_awaiting_sms")
                break

    # This TxID already ran through ANOTHER deposit — one payment can
    # only ever pay out once, so this row must not be approved.
    #
    # ONLY while the row is still open. An already approved/rejected
    # deposit is history: its money already moved (or never did) and no
    # approve click can reach it, so flagging it would cry wolf on the
    # "Stuck" screen forever over money that is already settled.
    if deposit_is_open(dep):
        try:
            if deposit_txid_dupes(dep):
                reasons.append("txid_already_used")
        except Exception:
            pass

    return reasons


def owner_id() -> int:
    """The one account that should receive admin notifications."""
    import config as _cfg
    active_admin = _cfg.get_active_admin_id()
    if active_admin:
        return int(active_admin)
    for uid in (db.data.get("admins") or []):
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        if uid > 0:
            return uid
    return 0


def admin_id_list() -> list:
    """Every id that can be an admin, active config value first."""
    import config as _cfg
    out = []
    active_admin = _cfg.get_active_admin_id()
    if active_admin:
        out.append(int(active_admin))
    for uid in db.data.get("admins") or []:
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        if uid > 0 and uid not in out:
            out.append(uid)
    for uid in db.data.get("helpers") or []:
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        if uid > 0 and uid not in out:
            out.append(uid)
    return out


def _default_payment_methods() -> dict:
    """Build payment_methods_config from the config.py definitions."""
    from config import DEPOSIT_METHODS

    return {k: dict(v) for k, v in DEPOSIT_METHODS.items()}


# ---------------------------------------------------------------
#  FORCE JOIN CHANNELS
# ---------------------------------------------------------------
# One row shape for every screen that adds a channel (the web panel
# and the Telegram panel), so the two can never drift apart.
_FJ_USERNAME_RE = re.compile(r"[A-Za-z0-9_]{5,32}")


def force_join_entry(raw: str, mode: str = "force", label: str = "",
                      url: str = "", kind: str = "channel"):
    """Turn what the owner typed into a force-join row.

    Accepts a channel OR group, with or without @, or a t.me link:
        MyShopChannel   @MyShopChannel   https://t.me/MyShopChannel
        https://t.me/+InviteHash  (private group — the bot cannot check
                                   membership, so it never blocks a customer)

    The owner may also give the BUTTON NAME the customer sees and the
    LINK that button points to, and say whether it is a channel or a
    group (the group gets its own people icon).

    Returns ``(row, error_message)`` — exactly one of the two is None.
    """
    text = str(raw or "").strip()
    if not text:
        return None, "চ্যানেল/গ্রুপের ইউজারনেম বা লিংক দিন"
    kind = ("group" if str(kind or "").strip().lower()
            in ("group", "গ্রুপ", "grp", "গ্রুপে") else "channel")
    # "Optional Join" is gone (the owner) — every entry is a hard Force.
    # Only a private invite link stays soft, and that is decided below.
    mode = "force"
    if text.lower().startswith(("http://", "https://", "t.me/")):
        link = text.split("?")[0].rstrip("/")
        tail = link.rsplit("/", 1)[-1]
        if tail.startswith("+"):
            # Invite link: get_chat_member() can never verify it, so it
            # must not gate anybody - it only shows the join button.
            return ({"username": tail, "url": link,
                     "label": str(label or "").strip()[:60] or "Join our group",
                     "kind": kind, "mode": "promo"}, None)
        text = tail.lstrip("@")
    else:
        text = text.lstrip("@")
    if not _FJ_USERNAME_RE.fullmatch(text):
        return None, ("সঠিক চ্যানেল/গ্রুপ ইউজারনেম দিন "
                      "(A-Z, 0-9, _ — কমপক্ষে ৫ অক্ষর) অথবা t.me লিংক")
    # The owner's own button name + the link it opens.
    name = str(label or "").strip()[:60] or f"Join @{text}"
    target = str(url or "").strip()
    if target and not target.lower().startswith(("http://", "https://", "tg://")):
        target = "https://" + target.lstrip("/")
    if not target:
        target = f"https://t.me/{text}"
    return ({"username": text, "url": target,
             "label": name, "kind": kind, "mode": mode}, None)


# ---------------------------------------------------------------
#  AUTO-DELIVERY LOCK
# ---------------------------------------------------------------
# Every purchase of an auto-delivery product runs its
# "is it still in stock? -> take the money -> pop the items" sequence
# inside this lock. Without it, several buyers tapping Confirm at the
# same instant would all pass the stock check and all be charged while
# only the first ones actually received an account.
#
# The lock is created LAZILY on first use. On Python 3.10 an
# asyncio.Lock() built at import time binds itself to whatever loop
# get_event_loop() returns, and run_polling() then starts a *different*
# loop - which raises "attached to a different loop" on the first
# purchase. Building it on first use binds it to the running loop.
_auto_lock = None


def auto_delivery_lock() -> asyncio.Lock:
    """Asyncio lock for the purchase critical section.

    Created lazily on first use (when the event loop is running).
    Thread-safe via Python's GIL for the None check.
    Safe: runs inside the bot's single event loop thread.
    Two coroutines cannot both see _auto_lock is None simultaneously
    because asyncio is single-threaded.
    """
    global _auto_lock
    if _auto_lock is None:
        _auto_lock = asyncio.Lock()
    return _auto_lock


def _derive_kind(cat_id) -> str:
    """Product kind from its category — the web form no longer asks.

    The bot's Bulk-Add button only appears for kinds it can append to,
    so a product in the Proxy category MUST end up ``kind="proxy"``
    even when nobody typed it. Category ids are slugs of their names
    ("Proxy" → "proxy", "Trusted Mail" → "trusted_mail"), hence the
    substring match.

    We also check the stored category NAME (not just the id) so that a
    category created as "My Proxy Pack" (id "my_proxy_pack") also maps
    to kind "proxy" instead of falling through to "generic".
    """
    slug = str(cat_id or "").lower()
    if "proxy" in slug:
        return "proxy"
    if "vpn" in slug:
        return "vpn"
    if "mail" in slug:
        return "mail"
    # Secondary check: look up the category NAME in the live DB so a
    # category whose id is "cat3" but whose name is "Proxy Pack" still
    # maps to "proxy".  The module-level `db` singleton is defined at the
    # bottom of this file; we access it late via globals() to avoid a
    # forward-reference error.
    try:
        _db = globals().get("db")
        if _db is not None and isinstance(getattr(_db, "data", None), dict):
            _cats = _db.data.get("categories") or []
            if isinstance(_cats, list):
                cat_obj = next(
                    (c for c in _cats
                     if isinstance(c, dict) and c.get("id") == str(cat_id or "")),
                    None,
                )
                if cat_obj:
                    name_slug = str(cat_obj.get("name", "")).lower()
                    if "proxy" in name_slug:
                        return "proxy"
                    if "vpn" in name_slug:
                        return "vpn"
                    if "mail" in name_slug:
                        return "mail"
    except Exception:
        pass
    return "generic"


# Types that were removed from config.CATEGORY_KINDS but must keep
# working on products that already carry them (owner's rule: an OLD
# product never breaks, only NEW ones cannot be created).
_LEGACY_MAIL_KINDS = {"mail", "mail_ai"}


def kind_ok(kind, cat_id) -> bool:
    """True when this product type may live under this category.

    ``config.kind_belongs_to_category`` is the strict wizard rule; this
    is the storage rule — it also accepts the neutral ``generic`` type
    and the legacy mail types, so those are never "repaired" away.
    Only a real mismatch (``vpn`` under a ``proxy`` category) is False.
    """
    kind = str(kind or "").strip()
    if not kind or kind == "generic":
        return True
    cat = str(cat_id or "").strip().lower()
    if kind in _LEGACY_MAIL_KINDS and cat == "mail":
        return True
    return kind_belongs_to_category(kind, cat)


def _norm_size(raw):
    """data_amount → positive float, or ``""`` (the clear value)."""
    if raw is None or str(raw).strip() == "":
        return ""
    try:
        amount = float(raw)
    except (TypeError, ValueError):
        return ""
    return amount if amount > 0 else ""


def _norm_unit(raw) -> str:
    """data_unit → "MB" / "GB", or ``""`` when absent/unrecognised."""
    unit = str(raw or "").strip().upper()
    return unit if unit in ("MB", "GB") else ""


# ---------------------------------------------------------------
# Database
# ---------------------------------------------------------------

# Top-level collections reconciled row-by-row across processes (the
# bot on :8090, the admin web on :8091 and the SMS webhook on :8092 all
# share ONE database.json and _dump() serialises self.data wholesale).
# A writer that adds a NEW collection MUST register it here, or the
# next save from a process that never loaded that key erases it.
#   MERGE_DICT_KEYS — keyed by user id / uid string
#   MERGE_LIST_KEYS — lists of rows that carry a stable "id"
MERGE_DICT_KEYS = ("users", "otps")
MERGE_LIST_KEYS = ("products", "categories", "orders", "deposits", "transfers")
MERGE_KEYS = MERGE_LIST_KEYS + MERGE_DICT_KEYS


class Database:
    def __init__(self, path: str = DB_FILE):
        self.path = path
        # A plain THREAD lock — not an asyncio.Lock.
        # save() used to take an asyncio.Lock here, but the web panel
        # runs db.save() inside asyncio.run() (a NEW event loop every
        # request). Once that lock had bound itself to the first loop,
        # every later request raised "bound to a different event loop"
        # and the panel answered 500 on its second action. The work
        # inside the lock is purely synchronous (merge + json dump), so
        # a threading.Lock is correct AND safe from the bot, the Flask
        # threads and the proxy checker alike.
        # (auto_delivery_lock() stays asyncio — it is held ACROSS awaits
        # inside the bot's single loop; see its own comment.)
        self.lock = threading.Lock()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # stamp of database.json as of our last load/save — reload()
        # compares against it to skip re-reading an unchanged file.
        # _mtime alone is NOT enough (see _file_stamp): Windows only
        # advances the system clock every ~15.6 ms, so a write landing in
        # the same tick as our last look carries an identical mtime.
        self._mtime = None
        self._stamp = None
        self.data = self._load()

    @staticmethod
    def _file_stamp(path):
        """(mtime_ns, size, file-id) of the database file, or None.

        os.replace() is used for EVERY write, so it swaps in a brand-new
        file whose id differs from the previous one — which makes an
        out-of-band write (a backup restore, another process's save) get
        noticed even when the coarse Windows timestamp lands in the same
        15.6 ms tick. size is the fallback for volumes without file ids.
        """
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    # ---- disk I/O -------------------------------------------------
    def _try_mysql_restore(self) -> dict | None:
        """Try to restore data from MySQL into a db_data dict.

        Called when database.json is missing or corrupt. Merges the
        restored user/order/deposit/product data into a fresh EMPTY_DB
        so settings and all other keys get their defaults.
        Returns the merged dict, or None when MySQL is not configured
        or the restore fails.
        """
        try:
            # Settings file may have MySQL credentials even if DB is gone —
            # read a minimal config from a separate tiny JSON if it exists,
            # or try a .secrets file.
            cfg = self._read_mysql_cfg_from_secrets()
            if not cfg:
                return None
            import mysql_sync as _ms
            restored = _ms.restore_from_mysql(cfg)
            if not restored:
                return None
            # Merge into a fresh empty DB so all keys exist
            base = copy.deepcopy(EMPTY_DB)
            if restored.get("users"):
                base["users"] = restored["users"]
            if restored.get("orders"):
                base["orders"] = restored["orders"]
            if restored.get("deposits"):
                base["deposits"] = restored["deposits"]
            if restored.get("products"):
                base["products"] = restored["products"]
            print("[storage] ✅ Restored from MySQL: "
                  f"users={len(base['users'])}, "
                  f"orders={len(base['orders'])}, "
                  f"deposits={len(base['deposits'])}, "
                  f"products={len(base['products'])}")
            return base
        except Exception as exc:
            print(f"[storage] MySQL restore failed: {exc}")
            return None

    def _read_mysql_cfg_from_secrets(self) -> dict | None:
        """Read MySQL credentials — from cache file, config, or env vars."""
        # 1. Try the cached config file first
        try:
            cfg_path = os.path.join(os.path.dirname(self.path), ".mysql_cfg")
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as fh:
                    cfg = json.load(fh)
                if cfg.get("mysql_db") and cfg.get("mysql_user") and cfg.get("mysql_enabled"):
                    return cfg
        except Exception:
            pass
        # 2. Fall back to environment variables / config.py
        try:
            # Read directly from os.environ to avoid any import issues
            db_name = os.environ.get("MYSQL_DB", "")
            db_user = os.environ.get("MYSQL_USER", "")
            db_pass = os.environ.get("MYSQL_PASS", "")
            db_host = os.environ.get("MYSQL_HOST", "localhost")
            db_port = int(os.environ.get("MYSQL_PORT", "3306") or "3306")
            if db_name and db_user:
                return {
                    "mysql_host": db_host or "localhost",
                    "mysql_port": db_port,
                    "mysql_db": db_name,
                    "mysql_user": db_user,
                    "mysql_pass": db_pass,
                    "mysql_enabled": True,
                }
        except Exception:
            pass
        return None

    def _save_mysql_cfg(self) -> None:
        """Cache MySQL credentials to data/.mysql_cfg for restore-on-restart."""
        try:
            s = self.data.get("settings") or {}
            if not s.get("mysql_enabled") or not s.get("mysql_db"):
                return
            cfg = {
                "mysql_host": s.get("mysql_host", "localhost"),
                "mysql_port": int(s.get("mysql_port", 3306) or 3306),
                "mysql_db": s.get("mysql_db", ""),
                "mysql_user": s.get("mysql_user", ""),
                "mysql_pass": s.get("mysql_pass", ""),
                "mysql_enabled": True,
            }
            cfg_path = os.path.join(os.path.dirname(self.path), ".mysql_cfg")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
        except Exception:
            pass

    def _load(self) -> dict:
        data = None
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                backup = f"{self.path}.broken-{int(now())}"
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
                data = None

        if not data:
            data = copy.deepcopy(EMPTY_DB)

        for key, value in EMPTY_DB.items():          # forward-compatible defaults
            data.setdefault(key, copy.deepcopy(value))

        # Pull the live shop data from MySQL (the source of truth) so the
        # in-memory dict mirrors the database on every load.
        # MySQL is the SOURCE OF TRUTH for shop data — the TempEmail frame,
        # where the live store is the database, not a JSON file. When MySQL is
        # configured and holds data, its users / products / orders / deposits /
        # categories win on every load; the JSON file stays only as a local
        # cache and as the home of the settings block (which is not mirrored).
        # When MySQL is empty (a brand-new database before the wizard seeded
        # it), the JSON / EMPTY_DB defaults stand and are pushed to MySQL so
        # the database and the cache never drift apart.
        cfg = _mysql_cfg(data.get("settings") or {})
        if cfg:
            try:
                import mysql_sync as _ms
                restored = _ms.restore_from_mysql(cfg)
                if restored:
                    # MySQL wins — overwrite the business data with the
                    # database's authoritative copy.
                    if restored.get("users") is not None:
                        data["users"] = restored["users"]
                    if restored.get("products") is not None:
                        data["products"] = restored["products"]
                    if restored.get("orders") is not None:
                        data["orders"] = restored["orders"]
                    if restored.get("deposits") is not None:
                        data["deposits"] = restored["deposits"]
                    if restored.get("categories") is not None:
                        data["categories"] = restored["categories"]
                    # Settings: MySQL wins for keys it has, JSON fills the rest.
                    restored_settings = restored.get("settings") or {}
                    if restored_settings:
                        for k, v in restored_settings.items():
                            if not str(k).startswith("mysql_"):
                                data["settings"][k] = v
                    # Promo codes
                    if restored.get("promo_codes") is not None:
                        data["promo_codes"] = restored["promo_codes"]
                    print(f"[storage] ✅ Loaded from MySQL: "
                          f"users={len(data['users'])}, "
                          f"products={len(data['products'])}, "
                          f"orders={len(data['orders'])}, "
                          f"deposits={len(data['deposits'])}, "
                          f"settings={len(restored_settings)}")
                else:
                    # MySQL is empty but connected — push ALL current data
                    # including the default categories so they survive a wipe.
                    _ms.full_sync(cfg, data)
                    print("[storage] ✅ Seed data pushed to MySQL (categories + settings + defaults)")
            except Exception as exc:
                print(f"[storage] MySQL load notice: {exc}")
        # A placeholder 0 in "admins" would block the first-run owner claim.
        if isinstance(data.get("admins"), list):
            data["admins"] = [a for a in data["admins"] if a]
        if not isinstance(data.get("helpers"), list):
            data["helpers"] = []
        else:
            data["helpers"] = [a for a in data["helpers"] if a]
        if not isinstance(data.get("approvals"), list):
            data["approvals"] = []
        if not isinstance(data.get("proxies"), list):
            data["proxies"] = []
        for key, value in DEFAULT_SETTINGS.items():
            data["settings"].setdefault(key, value)

        _migrated = False

        # --- Migration: build payment_methods_config from old payment_methods ---
        pmc = data.get("settings", {}).get("payment_methods_config")
        if not pmc:  # missing or empty dict — seed from DEPOSIT_METHODS
            from config import DEPOSIT_METHODS as _DM
            old_pm = data.get("settings", {}).get("payment_methods", {})
            pmc = {}
            for k, v in _DM.items():
                pmc[k] = dict(v)  # copy all fields (label, name, emoji, kind, account_type, account)
                pmc[k]["on"] = old_pm.get(k, True)
            data.setdefault("settings", {})["payment_methods_config"] = pmc
            data["settings"].pop("payment_methods", None)
            _migrated = True

        # --- Migration: backfill per-method fields on EXISTING installs ---
        # The note (customer-facing instruction line) and the brand-matched
        # emoji are new. Add the note everywhere it is missing, and upgrade
        # the emoji/label ONLY where the owner never touched it (it still
        # equals a value this shop once shipped), so a customised face is
        # never overwritten.
        try:
            _OLD_EMOJI = {"bkash": "🟣", "nagad": "🔴", "rocket": "🔵",
                          "usdt": "🟢"}
            # Also upgrade the square-block emoji used in earlier versions
            _OLD_EMOJI_ALSO = {"bkash": "🟥", "nagad": "🟧", "rocket": "🟪",
                               "usdt": "🟡"}
            # The brand pictures we shipped earlier (pink wallet, generic
            # card, plain rocket, BNB diamond). The owner then pointed at
            # his own emoji set and asked for the REAL logos, so a row that
            # still carries one of these old ids is upgraded. A picture the
            # owner chose himself is never overwritten.
            _OLD_ICON = {"bkash": "5429587463922272406",
                         "nagad": "5206505943445034137",
                         "rocket": "5352597830089347330",
                         "usdt": "5445288283808494785"}
            # Names this shop once shipped for the usdt row. If the owner
            # never retyped the name it is safe to move to "Binance Pay".
            _OLD_USDT_NAMES = {"USDT (Binance Pay)", "USDT",
                               "USDT (TRC20 / BEP20)", "Binance Pay (USDT)"}
            from config import DEPOSIT_METHODS as _DM2
            _pmc = (data.get("settings") or {}).get("payment_methods_config")
            if isinstance(_pmc, dict):
                for _k, _row in _pmc.items():
                    if not isinstance(_row, dict):
                        continue
                    _def = _DM2.get(_k) or {}
                    if not str(_row.get("note", "")).strip():
                        if _def.get("note"):
                            _row["note"] = _def["note"]
                    # 💱 Per-method payment currency — brand-new field.
                    # bKash / Nagad / Rocket take taka, Binance Pay takes
                    # dollars. Anything the owner added himself defaults
                    # to the shop currency (no surprise conversion).
                    if not str(_row.get("currency", "")).strip():
                        _row["currency"] = str(_def.get("currency") or "USD")
                    # Premium button logo (custom-emoji id) — brand-new
                    # field: fill it wherever missing so existing installs
                    # show each brand's own picture, not one generic card.
                    if "icon" not in _row and _def.get("icon"):
                        _row["icon"] = _def["icon"]
                    # Per-method transaction wording/shape (Binance asks the
                    # customer for an 18–20 digit Order ID).
                    if _def.get("trx_label") and not str(_row.get("trx_label", "")).strip():
                        _row["trx_label"] = _def["trx_label"]
                    if _def.get("trx_digits") and not _row.get("trx_digits"):
                        _row["trx_digits"] = _def["trx_digits"]
                    _touched = False
                    # Upgrade the brand picture to the owner's real logos
                    # (bKash / Nagad / Rocket / Binance) wherever the row
                    # still holds one of the pictures we shipped before.
                    _old_icon = _OLD_ICON.get(_k, "")
                    if (_old_icon and _row.get("icon") == _old_icon
                            and _def.get("icon") and _def["icon"] != _old_icon):
                        _row["icon"] = _def["icon"]
                        _touched = True
                    # Upgrade the face ONLY where it still equals a shipped
                    # old default (original OR the square-block variant);
                    # a customised value is never lost.
                    _cur_emo = _row.get("emoji", "")
                    _old1 = _OLD_EMOJI.get(_k, "")
                    _old2 = _OLD_EMOJI_ALSO.get(_k, "")
                    if _def.get("emoji") and _cur_emo in (_old1, _old2):
                        _row["emoji"] = _def["emoji"]
                        _touched = True
                    if _k == "usdt" and _row.get("name") in _OLD_USDT_NAMES:
                        _row["name"] = _def.get("name") or "Binance Pay"
                        _touched = True
                    if _touched:
                        # keep the button label in step with the face + name
                        _name = _row.get("name") or _def.get("name") or _k
                        _emo = _row.get("emoji") or _def.get("emoji") or ""
                        _row["label"] = f"{_emo} {_name}".strip()
        except Exception:
            pass

        # --- 💱 Deposit rows learn their currency ---------------------
        # Rows opened BEFORE this field existed keep every number in the
        # money they were paid in; without the field they would silently
        # credit 1:1 at approval — the exact bug this update fixes.
        # Open rows (and only open rows — settled money is never touched)
        # pick up the currency of the payment method they name.
        try:
            _cur_map = {}
            _pmc_cur = (data.get("settings") or {}).get(
                "payment_methods_config") or {}
            for _row in _pmc_cur.values():
                if isinstance(_row, dict):
                    _cur_map[str(_row.get("name", "")).strip().lower()] = \
                        str(_row.get("currency", "USD")).strip().upper() or "USD"
            for _dep in data.get("deposits") or []:
                if not isinstance(_dep, dict):
                    continue
                if _dep.get("status") not in DEPOSIT_OPEN_STATUSES:
                    continue
                if str(_dep.get("currency", "")).strip():
                    continue
                _dep["currency"] = (
                    _cur_map.get(str(_dep.get("method", "")).strip().lower())
                    or "USD")
        except Exception:
            pass

        # --- Migration: the Optional Join mode is gone (the owner) -----
        # Everything is a hard Force now — an "Optional" channel gave the
        # customer no reason to join, so they just walked past it. Only a
        # private invite link (+hash) stays soft: the bot can never verify
        # it, so it must not block anybody.
        try:
            for _row in (data.get("settings") or {}).get("force_join_channels") or []:
                if not isinstance(_row, dict):
                    continue
                _row.setdefault("kind", "channel")
                if not str(_row.get("label") or "").strip():
                    _row["label"] = f"Join @{_row.get('username', '')}"
                if not str(_row.get("url") or "").strip():
                    _row["url"] = f"https://t.me/{_row.get('username', '')}"
                if str(_row.get("mode") or "force").lower() in ("promo", "optional", "just") \
                        and not str(_row.get("username") or "").startswith("+"):
                    _row["mode"] = "force"
        except Exception:
            pass

        # --- Migration: the external bot/channel Refer & Earn option is gone ---
        # The owner kept only the real Refer & Earn screen. Drop the retired
        # keys (and the "none"/"proxy" mode switch, which only existed to
        # point that button at the now-deleted Proxy Checker), so an old
        # install can never leave the menu button pointing nowhere.
        try:
            _st = data.get("settings") or {}
            for _dead in ("proxy_tracker_username", "proxy_tracker_label",
                          "extra_btn_channel", "extra_btn_channel_label",
                          "extra_btn_mode",
                          # The Proxy Checker service is gone — its keys
                          # only piled up in the database.
                          "proxy_checker_api_key", "proxy_checker_base_url"):
                if _st.pop(_dead, None) is not None:
                    # The key WAS there — so the file must be rewritten,
                    # or it would come back on every restart.
                    _migrated = True
        except Exception:
            pass

        # --- Migration: normalize channel ids once (bare "Name" -> "@Name",
        # t.me links -> "@Name"). A bare name saved from the panel used to
        # look configured while Telegram kept answering "chat not found".
        # (Inline here — importing utils would be circular: utils needs db.)
        try:
            for _ck in ("history_channel", "order_channel", "deposit_channel"):
                _raw = (data.get("settings") or {}).get(_ck)
                if not isinstance(_raw, str) or not _raw.strip():
                    continue
                _t = _raw.strip()
                if "t.me/" in _t.lower():
                    _tail = _t.split("t.me/", 1)[1].strip().lstrip("@").strip("/").split("/")[0].split("?")[0].strip()
                    if _tail and not _tail.startswith("+"):
                        _t = "@" + _tail.lstrip("@")
                if _t.lstrip("@").lstrip("-").replace(" ", "").isdigit():
                    try:
                        data["settings"][_ck] = int(_t.lstrip("@"))
                        continue
                    except ValueError:
                        pass
                elif _t.startswith("@"):
                    data["settings"][_ck] = _t
                    continue
                elif _t and all(c.isalnum() or c == "_" for c in _t) and len(_t) >= 3:
                    data["settings"][_ck] = "@" + _t
                    continue
        except Exception:
            pass

        if not data.get("categories"):
            data["categories"] = copy.deepcopy(DEFAULT_CATEGORIES)
        # Migration: set kind on existing products that have no kind set
        _kind_map = {
            "meta ai id": "mail_ai",
            "meta ai otp": "mail_otp",
            "meta horizon": "mail_horizon",
        }
        for p in data.get("products", []):
            # A missing type is filled in from the category; a type that
            # does not belong to the category (the "vpn" left behind on a
            # Proxy product after the admin moved it) is REPAIRED, not
            # kept — the delivery card is chosen from `kind`
            # (admin_panel._format_item), so a mismatched row shows the
            # buyer a VPN card for a proxy order.
            if (not p.get("kind") or p["kind"] == "generic"
                    or not kind_ok(p.get("kind"), p.get("cat", ""))):
                cat = p.get("cat", "")
                name_lower = p.get("name", "").lower()
                if cat == "vpn":
                    new_kind = "vpn"
                elif cat == "mail":
                    # Match by name keywords
                    new_kind = next(
                        (v for k, v in _kind_map.items() if k in name_lower),
                        "mail"
                    )
                elif cat == "proxy":
                    new_kind = "proxy"
                else:
                    # Custom category — same rule as a fresh product.
                    new_kind = _derive_kind(cat)
                if p.get("kind") != new_kind:
                    p["kind"] = new_kind
                    _migrated = True
            # Migration: default delivery_mode + items/content fields
            p.setdefault("delivery_mode", "auto")
            p.setdefault("items", [])
            p.setdefault("content", "")
            p.setdefault("sold", 0)
            p.setdefault("on", True)

        # Migration: deposits/orders written by an older build have no
        # "photo" (and possibly no "note"/"handled_by"). Without this the
        # admin list screens raise KeyError on a perfectly valid old row.
        if not isinstance(data.get("deposits"), list):
            data["deposits"] = []
        if not isinstance(data.get("orders"), list):
            data["orders"] = []
        for d in data["deposits"]:
            if not isinstance(d, dict):
                continue
            d.setdefault("photo", "")
            d.setdefault("note", "")
            d.setdefault("handled_by", None)
            d.setdefault("status", "pending")
            d.setdefault("method", "")
            d.setdefault("txid", "")
            d.setdefault("time", now())
            d["amount"] = safe_float(d.get("amount", 0.0))
            # Divider / part-payment fields. ``claimed_amount`` is what
            # the user promised, ``paid_amount`` what really arrived.
            # Old rows predate both, so they are back-filled from amount.
            d.setdefault("claimed_amount", d["amount"])
            d["claimed_amount"] = safe_float(d.get("claimed_amount", d["amount"]))
            if not isinstance(d.get("parts"), list):
                d["parts"] = []
            d["credited"] = bool(d.get("credited", False))
            if d.get("status") == "approved":
                # An approved row has, by definition, paid its claim.
                d["paid_amount"] = safe_float(
                    d.get("paid_amount") or d.get("credited_amount") or d["amount"]
                )
                d["credited"] = True
            else:
                d["paid_amount"] = safe_float(d.get("paid_amount", 0.0))
        for o in data["orders"]:
            if not isinstance(o, dict):
                continue
            o.setdefault("invoice", Database._invoice())
            o.setdefault("status", "pending")
            o.setdefault("qty", 1)
            o.setdefault("time", now())
            o.setdefault("cat", "")
            o.setdefault("cat_name", "")
            o.setdefault("name", "")
            o.setdefault("kind", "")
            if not isinstance(o.get("delivered"), list):
                o["delivered"] = []
            o["total"] = safe_float(o.get("total", 0.0))
            o["unit"] = safe_float(o.get("unit", o["total"]))
        # An order remembers the type it was shown with. When that value
        # is empty, impossible for the product's category, or simply the
        # old wrong one, every later re-view of the order keeps drawing
        # the wrong delivery card. The PRODUCT row is the source of
        # truth, so align the stored type with it.
        _prods_by_id = {
            p.get("id"): p for p in data.get("products", [])
            if isinstance(p, dict)
        }
        for o in data["orders"]:
            if not isinstance(o, dict):
                continue
            prod = _prods_by_id.get(o.get("product_id"))
            if not prod:
                continue                      # product gone — keep history
            if o.get("kind") and kind_ok(o["kind"], prod.get("cat", "")):
                continue                      # still valid — leave it alone
            new_kind = str(prod.get("kind") or "")
            if new_kind and o.get("kind") != new_kind:
                o["kind"] = new_kind
                _migrated = True
        # A hand-edited or old import can leave "users" as a list, which
        # makes db.user() raise TypeError and bricks the whole bot.
        if not isinstance(data.get("users"), dict):
            data["users"] = {}
        for rec in data["users"].values():
            if isinstance(rec, dict):
                rec["balance"] = safe_float(rec.get("balance", 0.0))
                rec["ref_earnings"] = safe_float(rec.get("ref_earnings", 0.0))
                # Backfill `id` — restored/imported records may lack it,
                # and T.profile() and other screens access it directly.
                # Derive it from the dict key (always the str(user_id)).
        # Second pass: backfill id from key (can't do it inside the above
        # loop cleanly — do a keyed iteration instead).
        for uid_key, rec in data["users"].items():
            if isinstance(rec, dict) and not rec.get("id"):
                try:
                    rec["id"] = int(uid_key)
                except (ValueError, TypeError):
                    rec["id"] = uid_key
        # Backup tracker may be missing (pre-backup installs) or mangled
        # by a hand-edited file — backups.py relies on it being a list.
        if not isinstance(data.get("backups"), list):
            data["backups"] = []
        if _migrated:
            self._dump(data)
        # Multi-writer merge baseline (see _merge_all_from_disk):
        # snapshot every collection so save() knows what THIS process has
        # changed vs what came from disk, preventing cross-process overwrites.
        self._settings_at_load = copy.deepcopy(data.get("settings") or {})
        for _key in MERGE_KEYS:
            # ``users``/``otps`` are dicts; the rest are lists. An EMPTY
            # collection is falsy, so the old `data.get(_key) or []`
            # turned an empty users dict into a LIST baseline — the very
            # first registration then looked "unchanged vs baseline"
            # and the merge dropped it.
            _val = data.get(_key)
            if _key in MERGE_DICT_KEYS:
                _val = _val if isinstance(_val, dict) else {}
            else:
                _val = _val if isinstance(_val, list) else []
            setattr(self, f"_{_key}_at_load", copy.deepcopy(_val))
        return data

    def _dump(self, data: dict = None) -> None:
        data = data if data is not None else self.data
        pid = os.getpid()
        tid = threading.get_ident()
        rnd = secrets.token_hex(4)
        tmp = f"{self.path}.{pid}_{tid}_{rnd}.tmp"
        # Serialise FIRST. The old code opened database.json for writing in
        # its fallback path; if json.dump then raised (a set/datetime in the
        # data), it left a ZERO-BYTE database — every user/product lost.
        # Building the payload up front makes a bad write impossible.
        try:
            payload = json.dumps(data, ensure_ascii=False, indent=2)
        except Exception as exc:
            print(f"[storage] refusing to save non-serialisable data: {exc}")
            return
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)
        except OSError:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            try:
                with open(self.path, "w", encoding="utf-8") as fh:
                    fh.write(payload)
            except Exception:
                pass
        # Remember the stamp we just wrote: reload() uses it to know that
        # this process's memory already matches the file it produced.
        try:
            self._mtime = os.path.getmtime(self.path)
        except OSError:
            self._mtime = None
        self._stamp = self._file_stamp(self.path)

    @staticmethod
    def _seed(data: dict) -> None:
        counter = 0
        for item in SEED_BOTS:
            counter += 1
            data["products"].append(
                {
                    "id": counter,
                    "cat": item["cat"],
                    "name": item["name"],
                    "desc": item.get("desc", ""),
                    "price": float(item["price"]),
                    "stock": int(item["stock"]),
                    "sold": 0,
                    "emoji": item.get("emoji", "📦"),
                    "kind": item.get("kind", "vpn" if item["cat"] == "vpn" else "mail" if item["cat"] == "mail" else "generic"),
                    "items": [],            # auto-delivery pool (one item per sale)
                    "content": "",          # fallback delivered text
                    "on": True,
                    "created": now(),
                }
            )
        data["counters"]["product"] = max(counter, 0)

    # ---- generic --------------------------------------------------
    async def save(self) -> None:
        """Persist the database to disk."""
        self._sync_save()

    def _sync_save(self) -> None:
        """Synchronous save called via asyncio.to_thread — never blocks event loop."""
        with self.lock:
            with _CrossProcessLock(self.path):
                self._merge_all_from_disk()
                self._dump()
                self._save_mysql_cfg()
            # MySQL is the source of truth — mirror every save there so the
            # database never lags behind the in-memory state. Fire-and-forget
            # so the bot / web panel never wait on the network.
            cfg = _mysql_cfg(self.data.get("settings") or {})
            if cfg:
                try:
                    import mysql_sync as _ms
                    _cfg_copy = dict(cfg)
                    _data_copy = copy.deepcopy(self.data)
                    _mysql_fire(lambda: _ms.full_sync(_cfg_copy, _data_copy))
                except Exception:
                    pass

    def _merge_all_from_disk(self) -> None:
        """Prevent any cross-process save from overwriting another's changes.

        The bot (port 8090) and admin web (port 8091) share ONE database.json.
        A blind full-dump by one process wipes changes made by the other since
        it last loaded — products added via the web panel disappeared when the
        bot saved, categories vanished the same way.

        Strategy: read the live disk file before every dump. For every top-level
        key (products, categories, orders, users, deposits, settings, …) prefer
        the DISK value unless THIS process actually changed it since its last
        load. "Changed" = object-level diff against our own _*_at_load snapshot.
        """
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                disk = json.load(fh)
        except Exception:
            return   # file missing or unreadable mid-replace — keep what we have

        # --- settings (fine-grained key merge, unchanged from before) ---
        disk_settings = disk.get("settings")
        if isinstance(disk_settings, dict):
            baseline_s = getattr(self, "_settings_at_load", None)
            if not isinstance(baseline_s, dict):
                baseline_s = {}
            current_s = self.data.get("settings") or {}
            merged_s = copy.deepcopy(disk_settings)
            for key, value in current_s.items():
                if (key not in baseline_s
                        or copy.deepcopy(baseline_s.get(key)) != copy.deepcopy(value)):
                    merged_s[key] = copy.deepcopy(value)
            for key in list(baseline_s):
                if key not in current_s:
                    merged_s.pop(key, None)
            # Keep the same dict object — endpoints cache db.settings across
            # a save, and replacing it made later writes go to a dead dict.
            current_s.clear()
            current_s.update(merged_s)
            self.data["settings"] = current_s
            self._settings_at_load = copy.deepcopy(current_s)

        # --- list/dict keys: merge row by row ---
        # For each collection, take the DISK version as the base and then
        # overlay any rows whose baseline snapshot has CHANGED in our process.
        # This is conservative: if our process only read a key (no writes), the
        # disk version (possibly newer from the other process) wins.
        #
        # ``users``/``otps`` are dicts keyed by id while the others are
        # lists. All of them MUST be merged: skipping a collection lets
        # one process's dump wipe what another wrote (the old code
        # skipped `users`, so a web-panel save dumped its stale user
        # map and wiped a user the bot had just registered).
        for key in MERGE_KEYS:
            disk_val   = disk.get(key)
            mem_val    = self.data.get(key)
            baseline   = getattr(self, f"_{key}_at_load", None)

            # A collection this process never loaded (the bot does not
            # know the store's `transfers` until it reloads): adopt the
            # disk copy so the dump below cannot write a world without it.
            if disk_val is not None and mem_val is None:
                self.data[key] = copy.deepcopy(disk_val)
                setattr(self, f"_{key}_at_load", copy.deepcopy(disk_val))
                continue

            # ---- dict collection (users, otps) -------------------
            if isinstance(disk_val, dict) and isinstance(mem_val, dict):
                # ALWAYS start from the disk copy — even when this
                # process's own collection is empty.  Seeding from an
                # empty mem instead ("if not mem_val: merged = {}")
                # dropped every row the OTHER process had written and
                # the following dump erased them from disk.
                merged = {k: copy.deepcopy(v) for k, v in disk_val.items()}
                if isinstance(baseline, dict):
                    for k, row in mem_val.items():
                        base_row = baseline.get(k)
                        if base_row is None or copy.deepcopy(base_row) != copy.deepcopy(row):
                            merged[k] = copy.deepcopy(row)
                    for k in list(baseline):
                        if k not in mem_val:
                            merged.pop(k, None)
                # else: no baseline in this process — disk is authoritative,
                # exactly like the list branch below.
                # Keep the existing ROW objects: callers hold references to
                # them (approve mutates a deposit/user and saves in the
                # middle of the request). Replacing the dict entries made
                # those later mutations vanish into an orphaned object.
                for k in list(mem_val):
                    if k not in merged:
                        del mem_val[k]
                for k, row in merged.items():
                    old = mem_val.get(k)
                    if isinstance(old, dict) and isinstance(row, dict):
                        old.clear()
                        old.update(row)
                        mem_val[k] = old
                    else:
                        mem_val[k] = row
                self.data[key] = mem_val
                setattr(self, f"_{key}_at_load", copy.deepcopy(mem_val))
                continue

            if not isinstance(disk_val, list) or not isinstance(mem_val, list):
                continue   # unexpected shape — leave as-is

            if baseline is None:
                # This process never recorded a baseline for this key — treat
                # disk as authoritative (we haven't modified this collection).
                self.data[key] = copy.deepcopy(disk_val)
                continue

            # Build a fast lookup by id for our in-memory list and snapshot.
            def _by_id(lst):
                out = {}
                for item in (lst or []):
                    if isinstance(item, dict) and item.get("id") is not None:
                        out[item["id"]] = item
                return out

            mem_idx      = _by_id(mem_val)
            baseline_idx = _by_id(baseline)
            disk_idx     = _by_id(disk_val)

            # Start with every row the disk knows about — even when this
            # process holds none of them.  An empty mem + empty baseline
            # is the normal state of a collection this process never
            # touched; seeding ``merged`` from that emptiness wiped the
            # other process's rows on the next dump (products/orders
            # added through the web panel vanished on every bot save).
            merged = {iid: copy.deepcopy(row) for iid, row in disk_idx.items()}

            # Overlay rows that our process actually changed or added.
            for iid, mem_row in mem_idx.items():
                base_row = baseline_idx.get(iid)
                if base_row is None:
                    # Row is NEW in our process — add it.
                    merged[iid] = copy.deepcopy(mem_row)
                elif copy.deepcopy(base_row) != copy.deepcopy(mem_row):
                    # Row was MODIFIED by our process — our version wins.
                    merged[iid] = copy.deepcopy(mem_row)
                # else: row unchanged in our process — keep disk version (already in merged).

            # Remove rows our process explicitly deleted (in snapshot but not in mem).
            for iid in list(baseline_idx):
                if iid not in mem_idx:
                    merged.pop(iid, None)

            # Preserve original list order: disk order first, then new rows appended.
            seen = set()
            result = []
            for row in disk_val:
                iid = row.get("id") if isinstance(row, dict) else None
                if iid is not None and iid in merged:
                    result.append(merged[iid])
                    seen.add(iid)
            for iid, row in merged.items():
                if iid not in seen:
                    result.append(row)

            # Keep the SAME row objects this process already holds. A caller
            # may still hold a deposit/order reference after a mid-request
            # save; replacing the object silently dropped every later field
            # change (this is what made a deposit stay "pending" after its
            # balance had already been credited).
            final = []
            for row in result:
                iid = row.get("id") if isinstance(row, dict) else None
                old = mem_idx.get(iid) if iid is not None else None
                if isinstance(old, dict) and isinstance(row, dict):
                    old.clear()
                    old.update(row)
                    final.append(old)
                else:
                    final.append(row)
            mem_val[:] = final
            self.data[key] = mem_val
            setattr(self, f"_{key}_at_load", copy.deepcopy(mem_val))

        # --- counters: take the max of disk and memory ---
        disk_counters = disk.get("counters")
        if isinstance(disk_counters, dict):
            mem_counters = self.data.setdefault("counters", {})
            for k, v in disk_counters.items():
                try:
                    mem_counters[k] = max(int(mem_counters.get(k, 0)), int(v))
                except (TypeError, ValueError):
                    pass

    def reload(self) -> None:
        """Refresh in-memory data from disk — but ONLY when it changed.

        Every web API request calls reload(); the database is one JSON
        file that _load() parses, migrates AND rewrites, so each page
        view used to cost a full read + full write of the whole
        database before a single row could be shown — the panel felt
        sluggish for no reason. The file's stamp is the cheap contract
        between the bot process and the web process: any save anywhere
        bumps it (new file id, new size, new mtime), and our own _dump()
        records the new stamp, so an unchanged stamp means "memory
        already holds the newest copy" and the whole load is skipped in
        microseconds.

        The stamp is deliberately more than the mtime: Windows only
        updates the system clock every ~15.6 ms, so a save — or a backup
        restore's os.replace — landing in the SAME tick as our last look
        used to look "unchanged", and the panel kept serving the old
        database indefinitely. The file id changes on every swap, which
        closes that hole.
        """
        stamp = self._file_stamp(self.path)
        if stamp is None:
            return   # file momentarily missing (mid-replace) — keep data
        if self.data is not None and stamp == getattr(self, "_stamp", None):
            return   # nothing changed on disk since we last looked
        self.data = self._load()
        self._stamp = stamp   # remember what we just loaded, so the next
                              # reload() can skip the read
        
        # Update all baselines immediately after reload so subsequent saves
        # know THIS version is our starting point — prevents cross-process
        # overwrite where admin adds a product, bot saves something else,
        # and admin's next save wipes the product because the baseline was stale.
        for key in MERGE_KEYS:
            val = self.data.get(key)
            if isinstance(val, (list, dict)):
                setattr(self, f"_{key}_at_load", copy.deepcopy(val))
        settings = self.data.get("settings")
        if isinstance(settings, dict):
            self._settings_at_load = copy.deepcopy(settings)

    # ---- settings -------------------------------------------------
    @property
    def settings(self) -> dict:
        self.reload()
        return self.data["settings"]

    @property
    def currency(self) -> str:
        self.reload()
        return self.data["settings"].get("currency", CURRENCY)

    def setting(self, key: str, default=None):
        self.reload()
        return self.data["settings"].get(key, default)

    async def set_setting(self, key: str, value) -> None:
        self.data["settings"][key] = value
        await self.save()

    # ---- payment methods config ----------------------------------
    def payment_methods_active(self) -> list:
        """Returns list of dicts with key included, for methods where on=True."""
        self.reload()
        config = self.data["settings"].get("payment_methods_config", {})
        result = []
        for k, v in config.items():
            if v.get("on", True):
                result.append({"key": k, **v})
        return result

    @property
    def db(self) -> dict:
        return self.data

    async def toggle_payment_method(self, key: str) -> bool:
        pmc = self.data["settings"].setdefault("payment_methods_config", {})
        if key in pmc:
            pmc[key]["on"] = not pmc[key].get("on", True)
        await self.save()
        return pmc.get(key, {}).get("on", True)

    async def add_payment_method(self, key: str, name: str, emoji: str, account: str,
                                  kind: str = "number",
                                  account_type: str = "Personal (Send Money)") -> dict:
        pmc = self.data["settings"].setdefault("payment_methods_config", {})
        entry = {"label": name, "name": name, "emoji": emoji, "kind": kind,
                 "account_type": account_type, "account": account, "on": True}
        pmc[key] = entry
        await self.save()
        return {"key": key, **entry}

    async def delete_payment_method(self, key: str) -> None:
        pmc = self.data["settings"].get("payment_methods_config", {})
        pmc.pop(key, None)
        await self.save()

    # ---- users ----------------------------------------------------
    def user(self, user_id: int) -> dict:
        users = self.data["users"]
        key = str(user_id)
        if key not in users:
            users[key] = {
                "id": user_id,
                "name": "",
                "username": "",
                "balance": 0.0,
                "tokens": 0,
                "gems": 0,
                "total_orders": 0,
                "total_spent": 0.0,
                "joined": now(),
                "blocked": False,
                "ref_by": None,
                "ref_code": self._gen_ref_code(user_id),
                "ref_earnings": 0.0,
                "ref_count": 0,
                "api_key": "",
                "totp_keys": [],
                "read_notifications": [],
                "tier": "Basic Tier",
                "is_premium": False,
                "source": "",
            }
        # Backfill ref_code, id, tokens, gems, and storefront fields for existing users
        record = users[key]
        if not record.get("ref_code"):
            record["ref_code"] = self._gen_ref_code(user_id)
        if not record.get("id"):
            record["id"] = user_id
        if "tokens" not in record:
            record["tokens"] = 0
        if "gems" not in record:
            record["gems"] = 0
        if "api_key" not in record:
            record["api_key"] = ""
        if not isinstance(record.get("totp_keys"), list):
            record["totp_keys"] = []
        if not isinstance(record.get("read_notifications"), list):
            record["read_notifications"] = []
        if not record.get("tier"):
            record["tier"] = "Basic Tier"
        if "is_premium" not in record:
            record["is_premium"] = "premium" in str(record.get("tier") or "").lower()
        return record

    async def touch_user(self, user_id: int, min_gap: float = 3600.0) -> bool:
        """Record that the user was seen.

        Two things are stored:

        * ``last_active`` — a plain timestamp, throttled to at most one write
          per ``min_gap`` seconds. Rewriting the whole database on every
          keystroke would be wasteful and could collide with a concurrent
          admin save.
        * ``active_days`` — the last 31 local ``YYYY-MM-DD`` days they were
          seen on. A timestamp alone cannot answer "how many were active on
          Tuesday", because a daily-active user only carries their *last*
          stamp. The list is appended at most once a day, so the extra write
          cost is negligible while the daily chart becomes exact.

        Returns True when it actually wrote.
        """
        try:
            # get_user (not user) — a user who has not registered yet must
            # NOT be conjured into the database by an activity ping. They get
            # a record on /start and are stamped normally from then on.
            record = self.get_user(user_id)
        except Exception:
            return False
        if not record:
            return False
        try:
            last = float(record.get("last_active") or 0)
        except (TypeError, ValueError):
            last = 0.0

        today = time.strftime("%Y-%m-%d", time.localtime())
        days = record.get("active_days")
        if not isinstance(days, list):
            days = []
        days = [str(d) for d in days][-30:]
        already = bool(days) and days[-1] == today

        if already and last and now() - last < min_gap:
            return False          # already counted today, stamp still fresh

        if not already:
            days.append(today)
            record["active_days"] = days[-31:]
        record["last_active"] = now()
        # Save handled by scheduled sync — no per-ping disk write
        return True

    @staticmethod
    def _gen_ref_code(user_id: int) -> str:
        """Short referral code from user_id.

        Only A-Z and 2-9 are used: an underscore would break the
        `?start=ref_<code>` deep-link parsing.
        """
        import hashlib
        h = hashlib.md5(str(user_id).encode()).hexdigest().upper()
        # 0/1 -> 2/3 so a hand-typed code is never ambiguous
        h = h.translate(str.maketrans("01", "23"))
        return h[:8]  # e.g. "A3F2C1B9"

    def user_by_ref_code(self, code: str):
        """Find a user dict by their referral code (case-insensitive)."""
        code = (code or "").strip().upper()
        if not code:
            return None
        for record in self.data["users"].values():
            if (record.get("ref_code") or "").strip().upper() == code:
                return record
        return None

    def get_user(self, user_id: int):
        return self.data["users"].get(str(user_id))

    @staticmethod
    def is_premium_record(record: dict | None) -> bool:
        if not isinstance(record, dict):
            return False
        return bool(record.get("is_premium")) or ("premium" in str(record.get("tier") or "").lower())

    def set_user_tier_sync(self, user_id: int, premium: bool = True, save: bool = True) -> dict | None:
        record = self.get_user(int(user_id)) if user_id else None
        if not record:
            return None
        record["is_premium"] = bool(premium)
        record["tier"] = "Premium Tier" if premium else "Basic Tier"
        if save:
            try:
                self._sync_save()
            except Exception:
                pass
        return record

    REFERRAL_WINDOW_SECONDS = 30 * 86400  # 1 month (30 days)

    @classmethod
    def referral_commission_eligible(cls, payer: dict | None, at_time: float | None = None) -> bool:
        """Return True only if referred user joined within the last 30 days (1 month)."""
        if not isinstance(payer, dict):
            return False
        if not payer.get("ref_by"):
            return False
        joined_ts = safe_float(payer.get("joined") or 0)
        if joined_ts <= 0:
            return False
        check_ts = safe_float(at_time) if at_time is not None else now()
        elapsed = check_ts - joined_ts
        return 0 <= elapsed <= cls.REFERRAL_WINDOW_SECONDS

    @classmethod
    def referral_days_left(cls, payer: dict | None, at_time: float | None = None) -> int:
        if not isinstance(payer, dict) or not payer.get("ref_by"):
            return 0
        joined_ts = safe_float(payer.get("joined") or 0)
        if joined_ts <= 0:
            return 0
        check_ts = safe_float(at_time) if at_time is not None else now()
        rem = (joined_ts + cls.REFERRAL_WINDOW_SECONDS) - check_ts
        if rem <= 0:
            return 0
        return max(1, int((rem + 86399) // 86400))

    def upgrade_user_on_deposit(self, user_id: int, save: bool = False) -> bool:
        """Auto-upgrade user to Premium Tier upon approved/credited deposit."""
        if not user_id:
            return False
        if self.setting("auto_premium_on_deposit") is False:
            return False
        record = self.get_user(int(user_id))
        if not record:
            return False
        changed = (not self.is_premium_record(record)) or (record.get("tier") != "Premium Tier")
        record["is_premium"] = True
        record["tier"] = "Premium Tier"
        if changed and save:
            try:
                self._sync_save()
            except Exception:
                pass
        return changed

    async def register(self, user, ref_by: int = None, source: str = "telegram_bot") -> dict:
        """Register / refresh a user.

        A referral is ONLY recorded for a genuinely new account. An
        existing user who presses somebody else's referral link is
        ignored — otherwise old members could be "sold" over and over.
        The same rule also blocks self-referral.
        """
        uid = getattr(user, "id", None) or (user.get("id") if isinstance(user, dict) else None)
        if not uid:
            return {}
        is_new = str(uid) not in self.data.get("users", {})
        record = self.user(uid)
        changed = is_new
        src = str(source or "telegram_bot").strip() or "telegram_bot"
        if not record.get("source"):
            record["source"] = src
            changed = True
        name = getattr(user, "full_name", None) or getattr(user, "name", "")
        if isinstance(user, dict):
            name = user.get("full_name") or user.get("name") or name
        name = (name or "").strip()
        username = getattr(user, "username", "") or (user.get("username", "") if isinstance(user, dict) else "")
        username = (username or "").strip()
        if name and record["name"] != name:
            record["name"] = name
            changed = True
        if username and record["username"] != username:
            record["username"] = username
            changed = True

        if is_new and ref_by and ref_by != uid:
            referrer = self.data.get("users", {}).get(str(ref_by))
            if referrer is not None:
                record["ref_by"] = int(ref_by)
                referrer["ref_count"] = referrer.get("ref_count", 0) + 1
                changed = True
        if changed:
            await self.save()
            cfg = _mysql_cfg(self.settings)
            if cfg:
                try:
                    import mysql_sync as _ms
                    _cfg_copy = dict(cfg)
                    _obj_copy = dict(record)
                    _mysql_fire(lambda: _ms.sync_user(_ms.get_connection(_cfg_copy), _obj_copy))
                except Exception:
                    pass
        return record

    async def add_balance(self, user_id: int, amount: float) -> float:
        record = self.user(user_id)
        # Guard: a negative amount would silently subtract — treat it as a
        # programming error and refuse rather than mint or destroy money.
        amount = safe_float(amount)
        if amount < 0:
            raise ValueError(f"add_balance called with negative amount {amount!r} — use subtract_balance instead")
        record["balance"] = round(record["balance"] + amount, 2)
        await self.save()
        
        # Update baseline immediately after successful save
        self._users_at_load = copy.deepcopy(self.data.get("users", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(record)
                _mysql_fire(lambda: _ms.sync_user(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return record["balance"]

    async def subtract_balance(self, user_id: int, amount: float) -> bool:
        record = self.user(user_id)
        # A negative "charge" would ADD money (balance - (-5) = +5). Prices
        # and quantities are validated at the source, but a bad import or a
        # hand-edited row must never be able to mint balance here.
        amount = safe_float(amount)
        if amount < 0:
            return False
        if record["balance"] + 1e-9 < amount:
            return False
        record["balance"] = round(record["balance"] - amount, 2)
        await self.save()
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(record)
                _mysql_fire(lambda: _ms.sync_user(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return True

    def user_count(self) -> int:
        return len(self.data["users"])

    def top_users(self, limit: int = 10) -> list:
        return sorted(
            self.data["users"].values(),
            key=lambda u: u.get("total_spent", 0),
            reverse=True,
        )[:limit]

    async def delete_user(self, user_id: int) -> dict:
        """Permanent delete: remove the user AND every trace of their data.

        Cascades over: the users dict, all orders, all deposits (pending,
        partial, blocked — everything), any list-of-transactions collection
        that carries a per-user ``user_id``, and the referrer's ``ref_count``
        (a deleted referee no longer counts on anyone's balance sheet).
        """
        uid = int(user_id)
        users = self.data["users"]
        rec = users.pop(str(uid), None)
        if rec is None:
            return {"deleted": False}

        # মুছে-যাওয়া রেফারির হিসাব: referrer-এর ref_count ঠিক রাখি
        ref_by = rec.get("ref_by")
        if ref_by:
            try:
                referrer = users.get(str(int(ref_by)))
                if referrer and referrer.get("ref_count", 0) > 0:
                    referrer["ref_count"] = referrer["ref_count"] - 1
            except (TypeError, ValueError):
                pass

        orders = self.data.get("orders", [])
        self.data["orders"] = [o for o in orders if o.get("user_id") != uid]
        n_orders = len(orders) - len(self.data["orders"])

        deps = self.data.get("deposits", [])
        self.data["deposits"] = [d for d in deps if d.get("user_id") != uid]
        n_deps = len(deps) - len(self.data["deposits"])

        # any other per-user log kept as a list of dicts
        for coll in ("transactions", "txns", "history"):
            rows = self.data.get(coll)
            if isinstance(rows, list):
                self.data[coll] = [r for r in rows
                                   if not (isinstance(r, dict)
                                           and r.get("user_id") == uid)]

        await self.save()
        # Mirror delete to MySQL so the user never reappears on reload
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _mysql_fire(lambda: _ms.sync_delete_user(
                    _ms.get_connection(_cfg_copy), uid))
            except Exception:
                pass
        return {"deleted": True,
                "orders_deleted": n_orders,
                "deposits_deleted": n_deps,
                "balance_removed": rec.get("balance", 0.0)}

    # ---- categories ----------------------------------------------
    @property
    def categories(self) -> list:
        self.reload()
        return self.data["categories"]

    def category(self, cat_id: str):
        self.reload()
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    async def add_category(self, cat_id: str, name: str, emoji: str = "📦") -> dict:
        cat = self.category(cat_id)
        if cat:
            cat.update(name=name, emoji=emoji, on=True)
        else:
            cat = {"id": cat_id, "name": name, "emoji": emoji, "on": True,
                   "sub_categories": []}
            self.categories.append(cat)
        await self.save()
        
        # Update baseline immediately after successful save
        self._categories_at_load = copy.deepcopy(self.data.get("categories", []))
        
        return cat

    async def remove_category(self, cat_id: str) -> None:
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        for product in self.data["products"]:
            if product["cat"] == cat_id:
                product["on"] = False
        await self.save()
        
        # Update baselines immediately after successful save
        self._categories_at_load = copy.deepcopy(self.data.get("categories", []))
        self._products_at_load = copy.deepcopy(self.data.get("products", []))

    # ---- sub-categories -------------------------------------------
    def sub_categories(self, cat_id: str) -> list:
        """Return the sub-category list for a parent category."""
        cat = self.category(cat_id)
        if not cat:
            return []
        subs = cat.get("sub_categories")
        if not isinstance(subs, list):
            cat["sub_categories"] = []
        return cat.get("sub_categories", [])

    def sub_category(self, cat_id: str, sub_id: str) -> dict | None:
        for s in self.sub_categories(cat_id):
            if s.get("id") == sub_id:
                return s
        return None

    async def add_sub_category(self, cat_id: str, sub_id: str,
                               name: str, emoji: str = "📁") -> dict:
        cat = self.category(cat_id)
        if not cat:
            raise ValueError("Parent category not found")
        if not isinstance(cat.get("sub_categories"), list):
            cat["sub_categories"] = []
        existing = self.sub_category(cat_id, sub_id)
        if existing:
            existing.update(name=name, emoji=emoji, on=True)
            await self.save()
            return existing
        sub = {"id": sub_id, "name": name, "emoji": emoji, "on": True}
        cat["sub_categories"].append(sub)
        await self.save()
        return sub

    async def update_sub_category(self, cat_id: str, sub_id: str, **fields) -> dict | None:
        sub = self.sub_category(cat_id, sub_id)
        if not sub:
            return None
        for k, v in fields.items():
            if k in ("name", "emoji", "on"):
                sub[k] = v
        await self.save()
        return sub

    async def remove_sub_category(self, cat_id: str, sub_id: str) -> None:
        cat = self.category(cat_id)
        if not cat or not isinstance(cat.get("sub_categories"), list):
            return
        cat["sub_categories"] = [s for s in cat["sub_categories"]
                                  if s.get("id") != sub_id]
        # Products referencing this sub-cat get sub_cat cleared
        for product in self.data.get("products", []):
            if product.get("cat") == cat_id and product.get("sub_cat") == sub_id:
                product["sub_cat"] = ""
        await self.save()

    # ---- products -------------------------------------------------
    @property
    def products(self) -> list:
        self.reload()
        return self.data["products"]

    def product(self, product_id):
        self.reload()
        try:
            pid = int(product_id)
        except (ValueError, TypeError):
            return None
        for item in self.products:
            if item["id"] == pid:
                return item
        return None

    def products_by_cat(self, cat_id: str, only_on: bool = True,
                        sub_cat: str = None) -> list:
        if only_on:
            cat = self.category(cat_id)
            if cat and not cat.get("on", True):
                return []
        result = [
            p for p in self.products
            if p["cat"] == cat_id and (p.get("on", True) or not only_on)
        ]
        if sub_cat is not None:
            # Filter by sub-category; empty string means "no sub-cat"
            result = [p for p in result if (p.get("sub_cat") or "") == sub_cat]
        return result

    async def add_product(self, **fields) -> dict:
        # Assign the smallest available integer ID so deleted slots
        # are reused — list stays gap-free and counters never drift.
        existing_ids = {p.get("id") for p in self.data.get("products", [])}
        counter = self.data["counters"].get("product", 0)
        # Find the next unused ID starting from 1
        new_id_val = 1
        while new_id_val in existing_ids:
            new_id_val += 1
        # Also advance counter so it is always >= max existing id
        max_id = max(existing_ids, default=0)
        self.data["counters"]["product"] = max(counter, max_id, new_id_val)
        product = {
            "id": new_id_val,
            "cat": fields["cat"],
            "sub_cat": str(fields.get("sub_cat") or ""),
            "name": fields["name"],
            "desc": fields.get("desc", ""),
            "price": float(fields["price"]),
            "cost_price": float(fields.get("cost_price") or 0),
            "item_format": str(fields.get("item_format") or "email_pass"),
            "stock": int(fields.get("stock", 0)),
            "sold": 0,
            "emoji": fields.get("emoji", "📦"),
            "items": fields.get("items", []),
            "content": fields.get("content", ""),
            # kind: the web form has no Kind control any more (owner
            # found the duplicate confusing) — derive it from the
            # category unless the caller states one (the bot wizard
            # and sheet import still do).
            "kind": fields.get("kind") or _derive_kind(fields["cat"]),
            # Proxy pack size — renders as "1GB" in the catalogue line.
            # "" = no size; the web form only offers these for Proxy
            # categories (owner's rule: proxy-only feature).
            "data_amount": _norm_size(fields.get("data_amount")),
            "data_unit": _norm_unit(fields.get("data_unit")),
            "delivery_mode": fields.get("delivery_mode", "auto"),  # auto | manual
            "on": True,
            "image": fields.get("image", ""),
            # Per-product fake stock — shown to users when fake_on is True.
            "fake_on": bool(fields.get("fake_on", False)),
            "fake_stock": int(fields.get("fake_stock", 0)),
            "created": now(),
        }
        self.products.append(product)
        await self.save()
        
        # Update baseline immediately after successful save to prevent
        # cross-process overwrite on next save
        self._products_at_load = copy.deepcopy(self.data.get("products", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(product)
                _mysql_fire(lambda: _ms.sync_product(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return product

    async def update_product(self, product_id: int, **fields) -> dict:
        product = self.product(product_id)
        if not product:
            return None

        # Validate an explicit product type BEFORE anything is written:
        # the row must not be left half-changed when the edit is refused.
        # The category it will end up in decides whether the type fits.
        if "kind" in fields and fields["kind"] is not None:
            final_cat = fields.get("cat")
            if final_cat is None:
                final_cat = product.get("cat", "")
            if not kind_ok(fields["kind"], final_cat):
                raise ValueError("That type does not belong to this category.")

        for key, value in fields.items():
            if value is None:
                continue
            if key == "price":
                value = float(value)
                if value < 0:
                    raise ValueError("Price cannot be negative.")
            elif key == "cost_price":
                value = float(value or 0)
                if value < 0:
                    raise ValueError("Cost price cannot be negative.")
            elif key == "item_format":
                value = str(value or "email_pass")
            elif key == "stock":
                value = max(0, int(value))
            elif key == "data_amount":
                # "" clears the size (web sends it on every save).
                value = _norm_size(value)
            elif key == "data_unit":
                value = _norm_unit(value)
            elif key == "items" and isinstance(value, str):
                value = [v.strip() for v in value.split("\n") if v.strip()]
            elif key == "cat":
                # When category is updated, also update cat_name
                cat_obj = self.category(value)
                if cat_obj:
                    product["cat_name"] = cat_obj.get("name", value)
            product[key] = value

        # --- keep category and product type in step -------------------
        # The delivery card is chosen from `kind`
        # (admin_panel._format_item), NOT from the category. A product
        # whose category moved to Proxy while kind stayed "vpn" rendered
        # the VPN card for a proxy order — the buyer saw "VPN / Account"
        # instead of the proxy line.
        #
        # Re-derive ONLY when the stored type is missing or no longer
        # fits the category.  Blindly re-deriving on every edit destroyed
        # the fine-grained types a category can hold: "mail_otp" and
        # "tmail" both live under the "mail" category but drive very
        # different delivery, and _derive_kind can only ever answer the
        # coarse category type ("mail"). The explicit-type rejection
        # (vpn under proxy etc.) already happened above, so everything
        # that reaches here with a fitting type keeps it.
        if not product.get("kind") or not kind_ok(product.get("kind"),
                                                  product.get("cat", "")):
            product["kind"] = _derive_kind(product.get("cat", ""))

        await self.save()
        
        # Update baseline immediately after successful save
        self._products_at_load = copy.deepcopy(self.data.get("products", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(product)
                _mysql_fire(lambda: _ms.sync_product(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return product

    async def reserve_auto_items(self, product_id: int, qty: int) -> list[str]:
        """Atomically take ``qty`` items out of an auto product's pool.

        Returns the items the buyer should receive, or an EMPTY list
        when the pool ran dry. The caller MUST NOT charge the buyer
        when an empty list comes back. Runs under ``auto_delivery_lock``
        so two buyers can never take the same item.
        """
        async with auto_delivery_lock():
            product = self.product(product_id)
            if not product:
                return []

            pool = list(product.get("items") or [])
            fallback = product.get("content")

            # Enough to go around? Decide before anything is taken.
            available = len(pool) if pool else (qty if fallback else 0)
            if available < qty:
                return []

            picked: list[str] = []
            for _ in range(qty):
                if pool:
                    picked.append(pool.pop(0))
                elif fallback:
                    picked.append(fallback)

            product["items"] = pool
            product["stock"] = max(product.get("stock", 0) - qty, 0)
            product["sold"] = product.get("sold", 0) + qty
            await self.save()
            return picked

    async def release_auto_items(self, product_id: int, items: list) -> None:
        """Return reserved items to an auto product's pool.

        ``reserve_auto_items`` writes the shortened pool to disk before
        delivery is attempted. If delivery then throws, the buyer is
        refunded but the accounts are gone forever — stock drains with no
        trace. This puts them back under the same lock.
        """
        if not items:
            return
        async with auto_delivery_lock():
            product = self.product(product_id)
            if not product:
                return
            pool = list(product.get("items") or [])
            pool[:0] = list(items)
            product["items"] = pool
            product["stock"] = safe_float(
                product.get("stock", 0) + len(items)
            )
            product["stock"] = int(product["stock"])
            product["sold"] = max(product.get("sold", 0) - len(items), 0)
            await self.save()

    async def delete_product(self, product_id: int) -> None:
        self.data["products"] = [p for p in self.products if p["id"] != int(product_id)]
        await self.save()
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _mysql_fire(lambda: _ms.sync_delete_product(_ms.get_connection(_cfg_copy), product_id))
            except Exception:
                pass

    def total_stock(self) -> int:
        return sum(p.get("stock", 0) for p in self.products if p.get("on", True))

    # ---- broadcasts ----------------------------------------------
    # A mass-send used to run inline inside the product-add handler. PTB
    # processes updates with max_concurrent_updates=1, so while it awaited
    # one `send_message` per user, the ENTIRE bot was frozen — measured at
    # ~36s for 200 users and several minutes past 1000. Progress lives
    # here so it survives a restart and can be retried.
    @property
    def broadcasts(self) -> list:
        return self.data.setdefault("broadcasts", [])

    def broadcast(self, bc_id: str):
        for row in self.broadcasts:
            if row.get("id") == bc_id:
                return row
        return None

    async def start_broadcast(self, text: str, kind: str = "product",
                              ref=None, admin_id: int = None,
                              photo: str = "", buttons=None,
                              queued: bool = False,
                              send_to: str = "users") -> dict:
        """Record a broadcast to send.

        ``photo``   — Telegram file_id (or an http URL) for an image post.
        ``buttons`` — list of ``{"label": ..., "url": ...}`` URL buttons.
        ``queued``  — True when the request came from the WEB panel. The
                      web process cannot talk to Telegram (the bot does),
                      so it only writes the row; the bot's reminder loop
                      picks queued rows up and runs the real worker.
        """
        row = {
            "id": new_id("bc_", 8),
            "text": text,
            "kind": kind,
            "ref": ref,
            "admin_id": admin_id,
            "photo": photo or "",
            "buttons": [b for b in (buttons or []) if isinstance(b, dict)],
            "targets": [int(u) for u in (self.data.get("users") or {})],
            "done": 0,           # delivered (count)
            "failed": 0,         # transient failure (count)
            "dead": 0,           # blocked / deleted (count)
            "failed_ids": [],    # retryable user ids
            "dead_ids": [],      # unreachable user ids
            "status": "queued" if queued else "running",
            "source": "web" if queued else "bot",
            "send_to": send_to or "users",   # "users" | "channel" | "both"
            "time": now(),
            "finished": None,
        }
        self.broadcasts.append(row)
        if len(self.broadcasts) > 20:
            self.broadcasts[:] = self.broadcasts[-20:]
        await self.save()
        return row

    def pending_broadcasts(self) -> list:
        """Rows the WEB wrote but the BOT has not delivered yet."""
        return [r for r in self.broadcasts if r.get("status") == "queued"]

    async def save_broadcast(self, row: dict) -> None:
        await self.save()

    async def finish_broadcast(self, bc_id: str, status: str = "done") -> dict:
        row = self.broadcast(bc_id)
        if row:
            row["status"] = status
            row["finished"] = now()
            await self.save()
        return row

    def prune_unreachable(self, user_ids: list) -> None:
        """Forget users who blocked / deleted the bot.

        They can never be reached again, so keeping them meant every
        future broadcast re-attempted — and re-failed on — each one.
        """
        users = self.data.get("users") or {}
        removed = 0
        for uid in user_ids:
            if str(uid) in users:
                users.pop(str(uid), None)
                removed += 1
        if removed:
            self.data.setdefault("dead_users", [])
            dead = self.data["dead_users"]
            for uid in user_ids:
                if str(uid) not in dead:
                    dead.append(str(uid))
            if len(dead) > 5000:
                self.data["dead_users"] = dead[-5000:]

    # ---- cross-process job queue ----------------------------------
    # A separate server process (formerly webapp_server.py; the Mini App
    # was removed by request) has no Telegram bot context, so it cannot
    # notify the admin or deliver an account itself. It drops a row here
    # and the bot's reminder loop drains it within a minute.
    @property
    def jobs(self) -> list:
        return self.data.setdefault("jobs", [])

    def pending_jobs(self) -> list:
        return [j for j in self.jobs if not j.get("done")]

    async def add_job(self, kind: str, ref, payload: dict = None) -> dict:
        job = {
            "id": new_id("job_", 10),
            "kind": kind,
            "ref": ref,
            "payload": payload or {},
            "created": now(),
            "done": False,
        }
        self.jobs.append(job)
        # Keep the queue from growing forever if the bot is down.
        if len(self.jobs) > 500:
            self.jobs[:] = self.jobs[-500:]
        await self.save()
        return job

    async def finish_job(self, job_id: str) -> None:
        self.data["jobs"] = [j for j in self.jobs if j.get("id") != job_id]
        await self.save()

    # ---- helper approval queue ------------------------------------
    # A Helper Admin cannot clear items or delete a product directly.
    # The request waits here until the Owner approves/rejects it.
    @property
    def approvals(self) -> list:
        return self.data.setdefault("approvals", [])

    def approval(self, aid: str):
        for row in self.approvals:
            if row.get("id") == aid:
                return row
        return None

    def pending_approval_for(self, kind: str, pid: int):
        for row in self.approvals:
            if (row.get("status") == "pending" and row.get("kind") == kind
                    and int(row.get("pid", 0)) == int(pid)):
                return row
        return None

    async def add_approval(self, kind: str, pid: int, helper_id: int) -> dict:
        row = {
            "id": new_id("ap_", 10),
            "kind": kind,          # "clear_items" | "delete_product"
            "pid": int(pid),
            "helper_id": int(helper_id),
            "status": "pending",
            "time": now(),
            "handled_by": None,
        }
        self.approvals.append(row)
        if len(self.approvals) > 50:
            self.approvals[:] = self.approvals[-50:]
        await self.save()
        return row

    async def set_approval_status(self, aid: str, status: str,
                                  admin_id: int = None) -> dict:
        row = self.approval(aid)
        if not row:
            return None
        row["status"] = status
        row["handled_by"] = admin_id
        row["handled_at"] = now()
        await self.save()
        return row

    # ---- deposits ------------------------------------------------
    @property
    def deposits(self) -> list:
        return self.data["deposits"]

    def deposit(self, deposit_id: str):
        for row in self.deposits:
            if row["id"] == deposit_id:
                return row
        return None

    def deposits_by_status(self, status: str) -> list:
        return [d for d in self.deposits if d.get("status") == status]

    def deposits_using_txid(self, txid: str, exclude_id=None) -> list:
        """Every OTHER deposit that already carries this TxID (any status).

        This is the burn-once lookup — called by the user submission
        wizard (block re-use on the spot), the SMS engine (never bank a
        TrxID twice), and both admin approval paths (an approve of a
        duplicate turns into an automatic reject).
        """
        key = txid_key(txid)
        if not key:
            return []
        hits = []
        for d in self.deposits:
            if exclude_id is not None and str(d.get("id")) == str(exclude_id):
                continue
            if key in deposit_txids(d):
                hits.append(d)
        return hits

    async def txid_fraud_attempt(self, user_id, txid, exclude_id=None) -> dict:
        """Async wrapper — see :meth:`_txid_fraud_core` for the rules."""
        verdict = self._txid_fraud_core(user_id, txid, exclude_id=exclude_id)
        if verdict.get("_changed"):
            await self.save()
        verdict.pop("_changed", None)
        return verdict

    def txid_fraud_attempt_sync(self, user_id, txid, exclude_id=None) -> dict:
        """Same rules for the SYNC callers (Flask / Mini App routes)."""
        verdict = self._txid_fraud_core(user_id, txid, exclude_id=exclude_id)
        if verdict.get("_changed"):
            try:
                self._sync_save()
            except Exception:
                pass
        verdict.pop("_changed", None)
        return verdict

    def _txid_fraud_core(self, user_id, txid, exclude_id=None) -> dict:
        """Record a REJECTED duplicate-TrxID attempt and decide the punishment.

        The owner's rules ("একই TrxID বারবার ব্যবহার করা যাবে না"):

        * 1st reuse  → plain reject (the TxID is burned, nothing else).
        * 2nd reuse  → reject + WARNING (one warning left before a block).
        * 3rd reuse  → reject + the ACCOUNT IS BLOCKED automatically.
        * the SAME TxID attempted 4 times (by anyone) → the dead duplicate
          rows are deleted AND the account is blocked.

        Counting happens exactly once per user submission: the bot wizard
        calls this from ``_txid_burned()``, the Mini App from its inline
        burn-once check, and every remaining path through
        ``create_deposit()``'s duplicate sentinel.

        Sync core — persistence is the caller's job (``await save()`` for
        the bot, ``_sync_save()`` for Flask).
        """
        key = txid_key(txid)
        rec = self.get_user(user_id) or self.user(user_id)
        if not rec:
            return {"action": "reject", "attempts": 0, "limit": TXID_DUP_BLOCK_AT,
                    "blocked": False, "deleted": 0, "txid": safe_str(txid)}

        if rec.get("blocked"):
            # Already blocked — keep the message consistent, do not
            # inflate the counter any further.
            return {"action": "block",
                    "attempts": int(rec.get("txid_dup_attempts") or 0),
                    "limit": TXID_DUP_BLOCK_AT, "blocked": True,
                    "deleted": 0, "txid": safe_str(txid)}

        attempts = int(rec.get("txid_dup_attempts") or 0) + 1
        rec["txid_dup_attempts"] = attempts
        rec["txid_dup_last_at"] = now()
        if attempts == 1:
            rec["txid_dup_first_at"] = now()

        # ── global per-TxID attempt log ─────────────────────────────
        # "একই TrxID চারবার চেষ্টা করলে" — the count lives on the TxID,
        # not on a single user, so a ring sharing one TrxID is caught too.
        _settings = self.data.setdefault("settings", {})
        log = _settings.get("txid_attempt_log")
        if not isinstance(log, dict):
            log = {}
            _settings["txid_attempt_log"] = log
        entry = log.get(key) if isinstance(log.get(key), dict) else {}
        # Per-account split of the hits: an admin "reset" has to be able
        # to forgive exactly what THIS customer did to this TrxID,
        # otherwise the global 4-hit ring counter keeps their old tries
        # and the next honest attempt is blocked all over again.
        by = entry.get("by") if isinstance(entry.get("by"), dict) else {}
        by[str(user_id)] = int(by.get(str(user_id)) or 0) + 1
        txid_hits = int(entry.get("count") or 0) + 1
        users = [u for u in (entry.get("users") or []) if u != user_id]
        users.append(user_id)
        log[key] = {"count": txid_hits, "users": users[-10:], "at": now(),
                    "by": by}
        if len(log) > 5000:                     # keep the log bounded
            for old in sorted(log, key=lambda k: (log[k] or {}).get("at") or 0)[:1000]:
                log.pop(old, None)

        action = "reject"
        blocked = False
        deleted = 0

        if attempts >= TXID_DUP_BLOCK_AT or txid_hits >= TXID_SAME_BLOCK_AT:
            action, blocked = "block", True
        elif attempts >= TXID_DUP_WARN_AT:
            action = "warn"

        # "সাথে সাথে ডিলিট করে দিবে অটোমেটিক" — once the same TxID has
        # been attempted 4 times, every UNPAID duplicate row built on it is
        # purged. The first (real) claim and anything already credited are
        # kept: deleting credited money would corrupt the balance ledger.
        if txid_hits >= TXID_SAME_BLOCK_AT:
            deleted = self._purge_txid_clones(key, keep_first=True)

        if blocked:
            rec["blocked"] = True
            rec["blocked_reason"] = "duplicate_txid"
            rec["blocked_at"] = now()

        return {"action": action, "attempts": attempts,
                "limit": TXID_DUP_BLOCK_AT, "warn_at": TXID_DUP_WARN_AT,
                "txid_hits": txid_hits, "blocked": blocked,
                "deleted": deleted, "txid": safe_str(txid),
                "_changed": True}

    def _purge_txid_clones(self, key: str, keep_first: bool = True) -> int:
        """Delete unpaid duplicate rows carrying this TxID. Credited rows
        and (optionally) the very first claim are never touched."""
        if not key:
            return 0
        hits = [d for d in self.deposits if key in deposit_txids(d)]
        hits.sort(key=lambda d: d.get("time") or 0)
        doomed = []
        for i, d in enumerate(hits):
            if d.get("credited"):
                continue
            if keep_first and i == 0:
                continue
            if str(d.get("status")) in ("approved", "credited"):
                continue
            doomed.append(d)
        for d in doomed:
            try:
                self.deposits.remove(d)
            except ValueError:
                pass
        return len(doomed)

    def txid_fraud_state(self, user_id) -> dict:
        """Read-only view of a user's duplicate-TxID counters (admin UI)."""
        rec = self.get_user(user_id) or {}
        return {"attempts": int(rec.get("txid_dup_attempts") or 0),
                "warn_at": TXID_DUP_WARN_AT, "limit": TXID_DUP_BLOCK_AT,
                "last_at": rec.get("txid_dup_last_at"),
                "blocked": bool(rec.get("blocked"))}

    async def create_deposit(self, user_id: int, method: str, amount: float,
                             txid: str, photo: str = "",
                             currency: str = "") -> dict:
        row = {
            "id": new_id("dep_", 12),
            "user_id": user_id,
            "method": method,
            "amount": safe_float(amount),
            # Divider: ``amount`` is the claim, ``paid_amount`` the
            # verified money. They are equal until an SMS shows a
            # short payment.
            "claimed_amount": safe_float(amount),
            "paid_amount": 0.0,
            # The currency the money is paid in: bKash / Nagad / Rocket
            # take TK (converted at credit time by the dollar rate),
            # Binance Pay and everything else thinks in the shop currency
            # and credits 1:1. When the caller does not say, the PAYMENT
            # METHOD decides — a bKash claim is TK, and a wrong guess here
            # would credit 1000 TK as 1000 USDT.
            "currency": (str(currency or "").strip().upper()
                         or method_currency(method) or "USD"),
            "parts": [],
            "credited": False,
            "txid": safe_str(txid),
            # Telegram ``file_id`` of the payment screenshot. Storing the
            # id (not the bytes) means the picture can be re-sent to the
            # admin at ANY time, forever, without touching this disk.
            "photo": photo or "",
            "status": "pending",
            "note": "",
            "time": now(),
            "handled_by": None,
        }

        # ── Burn-once guard at the CREATE gate ──────────────────
        # Even though the bot wizard calls _txid_burned() before reaching
        # here, we enforce it again inside create_deposit so no code path
        # (API, race condition, direct call) can ever slip a duplicate through.
        _key = txid_key(txid)
        if _key:
            for _existing in self.deposits:
                if _key in deposit_txids(_existing):
                    # Count this as a duplicate-TxID ATTEMPT (warning on
                    # the 2nd, automatic account block on the 3rd) and
                    # return a sentinel dict so the caller knows why —
                    # same shape as a real deposit but with status=duplicate.
                    try:
                        _fraud = await self.txid_fraud_attempt(user_id, txid)
                    except Exception:
                        _fraud = {"action": "reject"}
                    return {
                        "id": None,
                        "status": "duplicate_txid",
                        "duplicate_of": str(_existing.get("id") or ""),
                        "fraud": _fraud,
                        "error": (f"TrxID {txid!r} was already used in "
                                  f"deposit {_existing.get('id')}"),
                    }

        self.deposits.append(row)
        await self.save()
        
        # Update baseline immediately after successful save
        self._deposits_at_load = copy.deepcopy(self.data.get("deposits", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(row)
                _mysql_fire(lambda: _ms.sync_deposit(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return row

    # ---- deposit parts (divider) -------------------------------
    def user_open_deposits(self, user_id: int) -> list:
        """Every deposit of this user that can still receive money."""
        return [d for d in self.deposits
                if d.get("user_id") == user_id and deposit_is_open(d)]

    def user_partial_deposits(self, user_id: int) -> list:
        """Every unfinished part-payment of a user, oldest first.

        A user can hold more than one claim at a time (they started a
        second one before finishing the first). Ordered oldest-first so
        callers settle the oldest debt before a newer one.
        """
        rows = [d for d in self.user_open_deposits(user_id)
                if deposit_remaining(d) > 0]
        rows.sort(key=lambda d: d.get("time", 0))
        return rows

    def user_partial_deposit(self, user_id: int):
        """The user's NEXT unfinished part-payment, oldest first.

        This is what the "pay the rest" button continues.
        """
        rows = self.user_partial_deposits(user_id)
        return rows[0] if rows else None

    async def add_deposit_part(self, deposit_id: str, txid: str,
                               amount: float, photo: str = "") -> dict:
        """Record money that actually arrived for a deposit.

        Adds (or fills) the part entry for ``txid``, bumps ``paid_amount``
        and flips the row to ``status="partial"`` while money is still
        owed. Returns the updated row — the caller approves it when
        ``deposit_remaining(row) == 0``.
        """
        row = self.deposit(deposit_id)
        if not row:
            return None
        amount = safe_float(amount)
        txid = safe_str(txid, 64)

        parts = row.get("parts")
        if not isinstance(parts, list):
            parts = row["parts"] = []

        entry = None
        for part in parts:
            if not isinstance(part, dict):
                continue
            if txid and safe_str(part.get("txid", ""), 64).upper() == txid.upper():
                entry = part
                break
        if entry is None:
            entry = {"txid": txid, "amount": 0.0, "at": now(), "photo": ""}
            parts.append(entry)

        # Re-running the same SMS must never count twice.
        already = safe_float(entry.get("amount"))
        entry["amount"] = round(already + amount, 2)
        entry["at"] = now()
        if photo and not entry.get("photo"):
            entry["photo"] = photo
        if photo and not row.get("part_photo_last"):
            row["part_photo_last"] = photo

        row["paid_amount"] = round(sum(safe_float(p.get("amount"))
                                       for p in parts if isinstance(p, dict)), 2)
        # ``parts`` is the source of truth, but a row may already carry a
        # paid_amount from an older build that has no parts list.
        if row["paid_amount"] <= 0:
            row["paid_amount"] = safe_float(row.get("paid_amount"))
        # Money started coming in but the claim is not covered yet → this
        # is a part-payment, not an untouched request.
        if (row.get("status") == "pending"
                and deposit_paid(row) > 0 and deposit_remaining(row) > 0):
            row["status"] = "partial"
        row["updated_at"] = now()
        await self.save()
        return row

    async def remember_payment(self, parsed: dict) -> None:
        """Remember a real bKash payment whose deposit isn't submitted yet.

        Users often send the money first and submit the claim a minute or
        two later ("পেমেন্ট আগে, রিকোয়েস্ট পরে"). Without this memory the
        SMS would bounce off ("No open deposit found") and the claim would
        hang pending forever. Entries live only minutes and are hard-capped.
        """
        pool = self.data.get("unmatched_payments")
        if not isinstance(pool, list):
            pool = self.data["unmatched_payments"] = []
        # Normalize: uppercase + strip non-alphanumerics so that a TxID
        # stored as "AB-CD1234" and looked up as "ABCD1234" always match.
        txid = "".join(c for c in safe_str(parsed.get("txid", ""), 64).upper()
                       if c.isalnum())
        if not txid:
            return
        horizon = time.time() - 259200        # hard cap: remember 3 days
        pool[:] = [p for p in pool if safe_float(p.get("at", 0)) >= horizon]
        pool[:] = [p for p in pool
                   if "".join(c for c in safe_str(p.get("txid", ""), 64).upper()
                              if c.isalnum()) != txid]
        # Store the normalized txid so take_recent_payment lookups always match
        norm_parsed = dict(parsed)
        norm_parsed["txid"] = txid
        pool.append({"txid": txid, "at": time.time(), "parsed": norm_parsed})
        pool[:] = pool[-100:]                 # bounded size
        await self.save()

    async def take_recent_payment(self, txid: str, grace_minutes: float = 1440.0):
        """Pop a remembered payment for ``txid`` if it arrived within the
        grace window. Returns the stored parsed SMS dict, or None.

        Async + saved: the pop must reach disk, otherwise the next
        ``reload()`` (process_sms does one at startup) would resurrect the
        entry and the pool would never drain.
        """
        pool = self.data.get("unmatched_payments") or []
        want = "".join(c for c in safe_str(txid, 64).upper() if c.isalnum())
        cutoff = time.time() - max(float(grace_minutes or 0), 0.0) * 60.0
        for p in pool:
            if (safe_str(p.get("txid", ""), 64).upper() == want
                    and safe_float(p.get("at", 0)) >= cutoff):
                pool.remove(p)
                await self.save()
                return dict(p.get("parsed") or {})
        return None

    async def add_deposit_part_photo(self, deposit_id: str, photo: str) -> dict:
        """Attach a screenshot to the part that is still unverified."""
        row = self.deposit(deposit_id)
        if not row:
            return None
        for part in row.get("parts") or []:
            if isinstance(part, dict) and safe_float(part.get("amount")) <= 0:
                part["photo"] = photo or ""
                row["photo"] = photo or row.get("photo", "")
                await self.save()
                return row
        row["photo"] = photo or row.get("photo", "")
        await self.save()
        return row

    async def reopen_deposit(self, deposit_id: str, admin_id: int = None) -> dict:
        """Unblock / un-stuck a deposit.

        Handles every stuck shape: ``flagged`` and ``blocked`` go back to
        the state the money actually warrants (pending, or partial when
        part of the claim already arrived), and a row whose balance was
        already credited but whose status never flipped is simply marked
        approved — that is the double-credit trap.

        ``rejected`` is deliberately NOT reopened. An admin rejection is a
        decision, not a glitch: putting the row back to ``pending`` would
        re-arm the SMS auto-approve path, so a stale confirmation SMS still
        sitting in the phone's retry queue could match it and credit money
        the owner had already refused. Clearing a rejection therefore has to
        be an explicit ``approve`` — the same click that actually credits.

        The ONE exception is a claim the sweeper auto-rejected for
        ``flag_reason == "fake_txid"``: nobody decided anything there, the
        system merely saw no SMS for the grace window. Unblock returns it
        to the open queue and stamps ``no_auto_reject`` so the sweeper
        never flips it back (no reject/unblock loop).
        """
        row = self.deposit(deposit_id)
        if not row:
            return None
        status = row.get("status", "pending")
        if status == "approved":
            # Money already in the wallet — never credit it twice.
            row["credited"] = True
        elif status == "rejected":
            if row.get("flag_reason") == "fake_txid" and not row.get("credited"):
                # Auto-rejected for "no SMS ever matched" — a bet on
                # silence, not an admin's money decision. Unblock puts the
                # claim back in the open queue (a late SMS can still settle
                # it) and stamps it so the sweeper never rejects it again.
                row["status"] = ("partial" if deposit_is_partial(row)
                                 else "pending")
                row["no_auto_reject"] = True
            else:
                row["needs_explicit_approve"] = True
                row.pop("flagged_at", None)
                row["unblock_count"] = int(row.get("unblock_count", 0)) + 1
                await self.save()
                return row
        else:
            row["status"] = "partial" if deposit_is_partial(row) else "pending"
        row["handled_by"] = admin_id
        row["handled_at"] = now()
        row["unblocked_at"] = now()
        row["unblock_count"] = int(row.get("unblock_count", 0)) + 1
        # Clear the fraud marks but keep the note as an audit trail.
        row["note"] = (row.get("note") or "")
        row.pop("flagged_at", None)
        await self.save()
        return row

    def stuck_deposits(self, partial_ttl_hours: float = 72.0) -> list:
        """Deposits an admin should look at, worst first."""
        rows = []
        for d in self.deposits:
            reasons = deposit_stuck_reasons(d, partial_ttl_hours)
            if reasons:
                rows.append((d, reasons))
        rows.sort(key=lambda pair: (
            "credited_but_not_approved" not in pair[1],
            pair[0].get("time", 0),
        ))
        return [d for d, _ in rows]

    def deposit_issue_counts(self, partial_ttl_hours: float = 72.0) -> dict:
        """Counts for the admin dashboard — how bad is it right now."""
        out = {
            "pending": 0, "partial": 0, "flagged": 0, "blocked": 0,
            "credited_but_not_approved": 0, "expired": 0, "stuck": 0,
            "auto_rejected_no_sms": 0,
        }
        seen_stuck = set()
        for d in self.deposits:
            status = d.get("status", "pending")
            if status in out:
                out[status] += 1
            elif deposit_is_partial(d):
                out["partial"] += 1
            for reason in deposit_stuck_reasons(d, partial_ttl_hours):
                if reason in out:
                    out[reason] += 1
                seen_stuck.add(d.get("id"))
        out["stuck"] = len(seen_stuck)
        return out

    async def reset_user_fraud(self, user_id: int, unblock_deposits: bool = True,
                              deposit_status: str = "rejected") -> dict:
        """Clear fraud counters and free the user's frozen deposits."""
        record = self.get_user(user_id)
        if not record:
            return None
        record["fraud_count"] = 0
        record.pop("last_fraud_at", None)
        # Duplicate-TxID counters live beside them — an admin "fix" must
        # also clear the abuse counter, otherwise the very next attempt
        # (already at 2) would block the customer again instantly.
        record["txid_dup_attempts"] = 0
        record.pop("txid_dup_last_at", None)
        record.pop("txid_dup_first_at", None)
        if record.get("blocked_reason") == "duplicate_txid":
            record.pop("blocked_reason", None)
            record.pop("blocked_at", None)
            # THE block being undone here was set by the duplicate-TrxID
            # rule itself — lift it in the same breath, or the customer
            # stays locked out with a perfectly clean counter.
            record["blocked"] = False
        record["deposit_unblocked_at"] = now()
        # ── forgive the TrxIDs this customer already burned ────────
        # The 4-attempt ring counter is GLOBAL: it holds every old try,
        # so without giving this account's hits back the very next
        # submission would hit 4/4 and block them again instantly.
        try:
            _settings = self.data.setdefault("settings", {})
            _log = _settings.get("txid_attempt_log")
            if isinstance(_log, dict):
                _who = str(user_id)
                for _key in list(_log):
                    _entry = _log.get(_key)
                    if not isinstance(_entry, dict):
                        continue
                    _by = _entry.get("by") if isinstance(_entry.get("by"), dict) else {}
                    _mine = int(_by.pop(_who, 0) or 0)
                    if not _mine:
                        if user_id not in (_entry.get("users") or []):
                            continue
                        _mine = 1          # older entry: one attributed hit
                    _entry["count"] = max(0, int(_entry.get("count") or 0) - _mine)
                    _entry["users"] = [u for u in (_entry.get("users") or [])
                                       if u != user_id]
                    if _entry["count"] <= 0 and not _entry["users"]:
                        _log.pop(_key, None)
                    else:
                        _entry["by"] = _by
        except Exception:
            pass
        touched = 0
        if unblock_deposits:
            for d in self.deposits:
                if d.get("user_id") == user_id and d.get("status") == "blocked":
                    d["status"] = deposit_status
                    d["unblocked_at"] = now()
                    d["note"] = ((d.get("note") or "") + " — Admin unblock করেছেন।").strip()
                    touched += 1
        await self.save()
        return {"user_id": user_id, "unblocked_deposits": touched}

    async def attach_deposit_photo(self, deposit_id: str, photo: str) -> dict:
        """Store the payment screenshot on an existing deposit."""
        row = self.deposit(deposit_id)
        if not row:
            return None
        row["photo"] = photo or ""
        await self.save()
        return row

    async def set_deposit_status(self, deposit_id: str, status: str, note: str = "",
                                 admin_id: int = None) -> dict:
        row = self.deposit(deposit_id)
        if not row:
            return None
        row["status"] = status
        row["note"] = note
        row["handled_by"] = admin_id
        row["handled_at"] = now()
        await self.save()
        
        # Update baselines immediately after successful save
        self._deposits_at_load = copy.deepcopy(self.data.get("deposits", []))
        self._users_at_load = copy.deepcopy(self.data.get("users", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(row)
                _mysql_fire(lambda: _ms.sync_deposit(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return row

    # ---- retention (owner's 1-week rule) ---------------------------
    async def retention_purge(self, order_days: int = 30,
                              deposit_days: int = 7) -> dict:
        """Drop stale rows — owner's rule:
          * orders   → 30 days  (admin history keeps 1 month)
          * deposits → 7 days   (user-facing history keeps 1 week)

        Pending rows past the age limit are treated as abandoned.
        Rows with no ``time`` field are never touched.
        """
        self.reload()
        now_ts = now()

        def _too_old(row, days) -> bool:
            try:
                ts = float(row.get("time") or 0)
            except (TypeError, ValueError):
                return False
            return bool(ts) and ts <= now_ts - days * 86400

        removed = {"orders": 0, "deposits": 0}

        rows = self.data.get("orders") or []
        keep = [r for r in rows if not _too_old(r, order_days)]
        if len(keep) != len(rows):
            removed["orders"] = len(rows) - len(keep)
            self.data["orders"] = keep

        rows = self.data.get("deposits") or []
        keep = [r for r in rows if not _too_old(r, deposit_days)]
        if len(keep) != len(rows):
            removed["deposits"] = len(rows) - len(keep)
            self.data["deposits"] = keep

        if removed["orders"] or removed["deposits"]:
            await self.save()
        return removed

    # ---- orders --------------------------------------------------
    @property
    def orders(self) -> list:
        # MUST hand back the LIST OBJECT that lives in self.data — never a
        # fresh `or []` copy. While the shop has no orders yet
        # ``self.data.get("orders")`` is falsy, so ``... or []`` returned a
        # brand-new throwaway list: ``create_order()`` did
        # ``self.orders.append(row)`` into that temp list, the row never
        # reached data, and the FIRST order of a shop vanished — the user's
        # ``total_orders`` counter went up but the Orders page stayed empty.
        rows = self.data.get("orders")
        if not isinstance(rows, list):
            rows = []
            self.data["orders"] = rows
        return rows

    def order(self, order_id: str):
        for row in self.orders:
            if row.get("id") == order_id:
                return row
        return None

    def orders_by_status(self, status: str) -> list:
        return [o for o in self.orders if o.get("status") == status]

    def user_orders(self, user_id: int, status: str = None, limit: int = 20) -> list:
        # Use .get() defensively — restored DB rows may be missing keys.
        try:
            rows = [o for o in self.orders if o.get("user_id") == user_id]
            if status:
                rows = [o for o in rows if o.get("status") == status]
            rows.sort(key=lambda o: o.get("time", 0), reverse=True)
            return rows[:limit]
        except Exception:
            return []

    async def create_order(self, user_id: int, product_id: int, qty: int) -> dict:
        product = self.product(product_id)
        if product is None:
            raise ValueError(f"Product {product_id} not found — cannot create order")
        unit = float(product["price"])
        row = {
            "id": new_id("ord_", 12),
            "invoice": self._invoice(),
            "user_id": user_id,
            "product_id": int(product_id),
            "cat": product["cat"],
            "cat_name": (self.category(product["cat"]) or {}).get("name", product["cat"]),
            "name": product["name"],
            "emoji": product.get("emoji", "📦"),
            "kind": product.get("kind", "generic"),
            "qty": int(qty),
            "unit": unit,
            "total": round(unit * int(qty), 2),
            "status": "pending",
            "time": now(),
            "handled_by": None,
            "delivered": [],
        }
        self.orders.append(row)
        await self.save()
        
        # Update baseline immediately after successful save
        self._orders_at_load = copy.deepcopy(self.data.get("orders", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(row)
                _mysql_fire(lambda: _ms.sync_order(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return row

    async def set_order_status(self, order_id: str, status: str, admin_id: int = None) -> dict:
        row = self.order(order_id)
        if not row:
            return None
        row["status"] = status
        row["handled_by"] = admin_id
        row["handled_at"] = now()
        await self.save()
        
        # Update baselines immediately after successful save
        self._orders_at_load = copy.deepcopy(self.data.get("orders", []))
        self._products_at_load = copy.deepcopy(self.data.get("products", []))
        
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(row)
                _mysql_fire(lambda: _ms.sync_order(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return row

    @staticmethod
    def _invoice() -> str:
        return "INV" + "".join(str(random.randint(0, 9)) for _ in range(14))

    # ---- misc ----------------------------------------------------
    def stats(self) -> dict:
        users = list(self.data["users"].values())
        delivered = self.orders_by_status("delivered")
        return {
            "users": len(users),
            "new_users_24h": sum(1 for u in users if now() - u.get("joined", 0) < 86400),
            "blocked": sum(1 for u in users if u.get("blocked")),
            "balance": round(sum(u.get("balance", 0) for u in users), 2),
            "products": len(self.products),
            "stock": self.total_stock(),
            "orders": len(self.orders),
            "pending_orders": len(self.orders_by_status("pending")),
            "delivered": len(delivered),
            "revenue": round(sum(o.get("total", 0) for o in delivered), 2),
            "deposits": len(self.deposits),
            "pending_deposits": len([
                d for d in self.deposits
                if d.get("status") == "pending" and not deposit_is_partial(d)
            ]),
            "partial_deposits": len([
                d for d in self.deposits if deposit_is_partial(d)
            ]),
            "flagged_deposits": len(self.deposits_by_status("flagged")),
            "blocked_deposits": len(self.deposits_by_status("blocked")),
            "stuck_deposits": len(self.stuck_deposits()),
            "deposited": round(
                sum(deposit_credit_amount(d)
                    for d in self.deposits_by_status("approved")), 2
            ),
        }

    # ---- dashboard activity report ---------------------------------
    @staticmethod
    def _day_key(ts) -> str:
        """Local YYYY-MM-DD for a stored timestamp ("" when unusable)."""
        try:
            return time.strftime("%Y-%m-%d", time.localtime(float(ts)))
        except (TypeError, ValueError, OSError):
            return ""

    def activity_report(self, days: int = 30, active_days: int = 7,
                        low_stock: int = 10) -> dict:
        """Everything the admin dashboard shows, in one payload.

        ``active`` vs ``inactive`` splits the non-blocked users by whether
        they were seen within ``active_days``. Users recorded before the
        ``active_days`` list existed fall back to their newest order /
        deposit / signup date, so the split is sensible on day one instead of
        reporting the whole shop as inactive.

        Every counter is derived from the live rows — add a product and the
        counts follow on the next load, with nothing to migrate.
        """
        days = max(1, min(int(days or 30), 90))
        users = list(self.data.get("users", {}).values())
        orders = self.data.get("orders", [])
        deps = self.data.get("deposits", [])
        products = self.data.get("products", [])

        # ---- day labels, oldest first --------------------------------
        today = time.localtime()
        labels = []
        for back in range(days - 1, -1, -1):
            labels.append(time.strftime("%Y-%m-%d",
                                       time.localtime(time.mktime(
                                           (today.tm_year, today.tm_mon,
                                            today.tm_mday, 12, 0, 0,
                                            0, 0, -1)) - back * 86400)))
        window = set(labels)

        # ---- per-day buckets ----------------------------------------
        series = {k: {d: 0 for d in labels} for k in
                  ("new_users", "active_users", "orders", "delivered_orders",
                   "rejected_orders", "deposits", "approved_deposits",
                   "rejected_deposits")}
        revenue = {d: 0.0 for d in labels}

        def bump(bucket, ts):
            key = self._day_key(ts)
            if key in window:
                bucket[key] += 1

        for u in users:
            bump(series["new_users"], u.get("joined", 0))

        # Orders / deposits by day.
        last_order_day: dict = {}
        last_dep_day: dict = {}
        for o in orders:
            uid = str(o.get("user_id", ""))
            bump(series["orders"], o.get("time", 0))
            st = o.get("status")
            if st == "delivered":
                bump(series["delivered_orders"], o.get("time", 0))
                key = self._day_key(o.get("time", 0))
                if key in revenue:
                    revenue[key] = round(
                        revenue[key] + safe_float(o.get("total"), 0.0), 2)
            elif st in ("rejected", "cancelled"):
                bump(series["rejected_orders"], o.get("time", 0))
            dk = self._day_key(o.get("time", 0))
            if dk and (uid not in last_order_day or dk > last_order_day[uid]):
                last_order_day[uid] = dk

        for d in deps:
            uid = str(d.get("user_id", ""))
            bump(series["deposits"], d.get("time", 0))
            st = d.get("status")
            if st == "approved":
                bump(series["approved_deposits"], d.get("time", 0))
            elif st == "rejected":
                bump(series["rejected_deposits"], d.get("time", 0))
            dk = self._day_key(d.get("time", 0))
            if dk and (uid not in last_dep_day or dk > last_dep_day[uid]):
                last_dep_day[uid] = dk

        # ---- users: active / inactive / blocked ---------------------
        blocked = active = inactive = new_24h = 0
        cutoff = (time.mktime((today.tm_year, today.tm_mon, today.tm_mday,
                               12, 0, 0, 0, 0, -1))
                  - (active_days - 1) * 86400)
        seen_days: set = set()
        for u in users:
            uid = str(u.get("id", ""))
            days_list = u.get("active_days")
            if isinstance(days_list, list) and days_list:
                seen = {str(x) for x in days_list}
                seen &= window
            else:
                # No tracking yet — infer the newest thing we know about them.
                cand = [self._day_key(u.get("joined", 0)),
                        last_order_day.get(uid, ""),
                        last_dep_day.get(uid, "")]
                seen = {c for c in cand if c in window}
            seen_days |= seen
            if safe_float(u.get("joined"), 0.0) >= now() - 86400:
                new_24h += 1
            if u.get("blocked"):
                blocked += 1
                continue
            newest = 0.0
            for d in seen:
                try:
                    newest = max(newest,
                                 time.mktime(time.strptime(d, "%Y-%m-%d")))
                except (TypeError, ValueError):
                    continue
            if newest >= cutoff:
                active += 1
            else:
                inactive += 1

        # daily active = distinct users seen that day, plus inferred ones
        # that only have an order/deposit stamp.
        for u in users:
            uid = str(u.get("id", ""))
            days_list = u.get("active_days")
            seen = ({str(x) for x in days_list} & window
                    if isinstance(days_list, list) and days_list
                    else set())
            if not seen:
                for cand in (last_order_day.get(uid, ""),
                             last_dep_day.get(uid, ""),
                             self._day_key(u.get("joined", 0))):
                    if cand in window:
                        seen.add(cand)
                        break
            for d in seen:
                series["active_users"][d] += 1

        # ---- products / stock ---------------------------------------
        low_items = []
        total_stock = 0
        for p in products:
            try:
                stock = int(p.get("stock", 0) or 0)
            except (TypeError, ValueError):
                stock = 0
            total_stock += stock
            if stock < low_stock:
                low_items.append({
                    "id": p.get("id"),
                    "name": p.get("name", ""),
                    "stock": stock,
                })
        low_items.sort(key=lambda x: x["stock"])

        # ---- orders + deposits by status ----------------------------
        def count(rows, *statuses):
            return sum(1 for r in rows if r.get("status") in statuses)

        # ---- profit calculation: revenue - total cost of sold items ----
        total_cost = 0.0
        daily_cost = {d: 0.0 for d in labels}
        for o in orders:
            if o.get("status") == "delivered":
                pid_o = o.get("product_id") or o.get("pid")
                qty_o = int(o.get("qty") or 1)
                # find cost_price from product
                cost_unit = 0.0
                for p in products:
                    if p.get("id") == pid_o:
                        cost_unit = safe_float(p.get("cost_price"), 0.0)
                        break
                cost_o = cost_unit * qty_o
                total_cost = round(total_cost + cost_o, 4)
                key_o = self._day_key(o.get("time", 0))
                if key_o in daily_cost:
                    daily_cost[key_o] = round(daily_cost[key_o] + cost_o, 4)

        total_revenue_val = round(sum(revenue.values()), 2)
        total_profit_val  = round(total_revenue_val - total_cost, 2)

        # per-category breakdown
        cat_map: dict = {}
        for c in (self.data.get("categories") or []):
            cid = c.get("id", "")
            if cid:
                cat_map[cid] = {
                    "id": cid,
                    "name": c.get("name", cid),
                    "emoji": c.get("emoji", "📦"),
                    "products": 0,
                    "stock": 0,
                    "sold": 0,
                    "revenue": 0.0,
                }
        for p in products:
            cid = p.get("cat", "")
            if cid not in cat_map:
                cat_map[cid] = {"id": cid, "name": cid, "emoji": "📦",
                                "products": 0, "stock": 0, "sold": 0, "revenue": 0.0}
            cat_map[cid]["products"] += 1
            cat_map[cid]["stock"] += int(p.get("stock") or 0)
            cat_map[cid]["sold"] += int(p.get("sold") or 0)
        for o in orders:
            if o.get("status") == "delivered":
                pid_o = o.get("product_id") or o.get("pid")
                for p in products:
                    if p.get("id") == pid_o:
                        cid = p.get("cat", "")
                        if cid in cat_map:
                            cat_map[cid]["revenue"] = round(
                                cat_map[cid]["revenue"] + safe_float(o.get("total"), 0.0), 2)
                        break

        return {
            "days": labels,
            "wallet": round(sum(
                safe_float(u.get("balance"), 0.0) for u in users), 2),
            "users": {
                "total": len(users),
                "active": active,
                "inactive": inactive,
                "blocked": blocked,
                "new_24h": new_24h,
            },
            "products": {
                "total": len(products),
                "stock": total_stock,
                "low_stock": len(low_items),
                "low_items": low_items[:20],
                "threshold": low_stock,
            },
            "orders": {
                "total": len(orders),
                "pending": count(orders, "pending"),
                "delivered": count(orders, "delivered"),
                "rejected": count(orders, "rejected", "cancelled"),
            },
            "deposits": {
                "total": len(deps),
                "pending": len([
                    d for d in deps
                    if d.get("status") == "pending" and not deposit_is_partial(d)
                ]),
                "partial": len([d for d in deps if deposit_is_partial(d)]),
                "approved": count(deps, "approved"),
                "rejected": count(deps, "rejected"),
                "flagged": count(deps, "flagged"),
                "blocked": count(deps, "blocked"),
                "credited": round(
                    sum(deposit_credit_amount(d)
                        for d in deps if d.get("status") == "approved"), 2),
            },
            "revenue": total_revenue_val,
            "profit":  total_profit_val,
            "investment": round(total_cost, 2),
            "daily_profit": [round(revenue[d] - daily_cost[d], 2) for d in labels],
            "categories": list(cat_map.values()),
            "series": {k: [v[d] for d in labels] for k, v in series.items()},
            "revenue_series": [revenue[d] for d in labels],
            "profit_series":  [round(revenue[d] - daily_cost[d], 2) for d in labels],
        }

    def export_backup(self, path: str) -> str:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, ensure_ascii=False, indent=2)
        return path

    async def import_backup(self, payload: dict) -> dict:
        """MERGE a backup file into the live database.

        Import = backup data + live data একসাথে — replace নয়, merge।

        Rules:
        ─────────────────────────────────────────────────────────────
        USERS      : backup user জিতবে যদি তার balance বেশি হয়।
                     Live user যদি backup এ না থাকে → live টাই থাকবে।
                     Backup user যদি live এ না থাকে → যোগ হবে।
        PRODUCTS   : backup এর product জিতবে (নতুন content/stock নিয়ে)।
                     Live এ যা আছে কিন্তু backup এ নেই → থাকবে।
        CATEGORIES : একইভাবে — উভয় দিক থেকে merge।
        ORDERS     : উভয় দিক থেকে — duplicate id বাদ দিয়ে।
        DEPOSITS   : উভয় দিক থেকে — duplicate id বাদ দিয়ে।
        SETTINGS   : backup এর settings জিতবে (live channel/payment
                     এর জন্য live fallback আছে নিচে)।
        ADMINS     : live admins সবসময় জিতবে (security)।
        ─────────────────────────────────────────────────────────────
        Guards:
        * non-dict root → refused
        * products ও users দুটোই absent → refused
        * users not a dict → refused
        * products/orders/deposits/categories not a list → refused
        """
        if not isinstance(payload, dict):
            raise ValueError("রুট একটি JSON অবজেক্ট হতে হবে।")
        if "products" not in payload and "users" not in payload:
            raise ValueError("ফাইলে 'products' বা 'users' পাওয়া যায়নি।")

        # ── validate structure before touching anything ────────────
        if "users" in payload and not isinstance(payload["users"], dict):
            raise ValueError("'users' একটি অবজেক্ট হতে হবে।")
        for key in ("products", "deposits", "orders", "categories"):
            if key in payload and not isinstance(payload[key], list):
                raise ValueError(f"'{key}' একটি তালিকা হতে হবে।")

        live = self.data          # current in-memory state
        merged: dict = {}

        # ── 1. SETTINGS ────────────────────────────────────────────
        # Start from live settings (has real channel ids, payment numbers,
        # force-join list etc.), then overlay whatever backup brings.
        settings = copy.deepcopy(live.get("settings") or {})
        for key, value in (payload.get("settings") or {}).items():
            settings[key] = value
        merged["settings"] = settings

        # ── 2. ADMINS / HELPERS (live always wins — security) ──────
        live_admins = [a for a in (live.get("admins") or []) if a]
        if not live_admins:
            live_admins = [ADMIN_ID] if ADMIN_ID else []
        merged["admins"] = list(live_admins)
        merged["helpers"] = list(
            [a for a in (live.get("helpers") or []) if a])

        # ── 3. USERS (merge both sides, higher balance wins) ───────
        live_users: dict = copy.deepcopy(live.get("users") or {})
        bk_users: dict = payload.get("users") or {}
        for uid, bk_rec in bk_users.items():
            if not isinstance(bk_rec, dict):
                continue
            if uid not in live_users:
                # New user from backup → add
                live_users[uid] = copy.deepcopy(bk_rec)
            else:
                lv = live_users[uid]
                # Balance: take the higher value (protects against
                # restoring an old balance that is smaller than what the
                # user earned after the backup was taken).
                bk_bal = safe_float(bk_rec.get("balance", 0))
                lv_bal = safe_float(lv.get("balance", 0))
                if bk_bal > lv_bal:
                    lv["balance"] = bk_bal
                # Other fields the backup may have that live lacks
                for fld in ("name", "username", "ref_code", "ref_by",
                            "ref_earnings", "ref_count", "total_orders",
                            "total_spent", "joined"):
                    if fld in bk_rec and fld not in lv:
                        lv[fld] = bk_rec[fld]
        merged["users"] = live_users
        # Ensure every user record has a safe balance
        for rec in merged["users"].values():
            if isinstance(rec, dict):
                rec["balance"] = safe_float(rec.get("balance", 0))

        # ── 4. CATEGORIES (union — backup wins on conflict) ────────
        live_cats: dict = {
            c["id"]: copy.deepcopy(c)
            for c in (live.get("categories") or [])
            if isinstance(c, dict) and c.get("id")
        }
        for c in (payload.get("categories") or []):
            if isinstance(c, dict) and c.get("id"):
                live_cats[c["id"]] = copy.deepcopy(c)
        merged["categories"] = list(live_cats.values())

        # ── 5. PRODUCTS (union — backup wins on conflict) ──────────
        live_prods: dict = {
            p["id"]: copy.deepcopy(p)
            for p in (live.get("products") or [])
            if isinstance(p, dict) and p.get("id") is not None
        }
        for p in (payload.get("products") or []):
            if isinstance(p, dict) and p.get("id") is not None:
                pid = p["id"]
                if pid in live_prods:
                    # Merge: backup wins on most fields, but keep live
                    # items pool if backup pool is empty (live stock is
                    # more current than a backup taken days ago).
                    existing = live_prods[pid]
                    updated = copy.deepcopy(p)
                    if not updated.get("items") and existing.get("items"):
                        updated["items"] = existing["items"]
                        updated["stock"] = max(
                            int(p.get("stock") or 0),
                            len(existing["items"]),
                        )
                    live_prods[pid] = updated
                else:
                    live_prods[pid] = copy.deepcopy(p)
        # Sort by id so the product list stays in insertion order
        merged["products"] = sorted(
            live_prods.values(), key=lambda p: p.get("id", 0))

        # ── 6. ORDERS (union — no duplicate ids) ───────────────────
        live_ords: dict = {
            o["id"]: copy.deepcopy(o)
            for o in (live.get("orders") or [])
            if isinstance(o, dict) and o.get("id")
        }
        for o in (payload.get("orders") or []):
            if isinstance(o, dict) and o.get("id"):
                # Backup wins (may have newer status like "delivered")
                live_ords[o["id"]] = copy.deepcopy(o)
        merged["orders"] = list(live_ords.values())

        # ── 7. DEPOSITS (union — no duplicate ids) ─────────────────
        live_deps: dict = {
            d["id"]: copy.deepcopy(d)
            for d in (live.get("deposits") or [])
            if isinstance(d, dict) and d.get("id")
        }
        for d in (payload.get("deposits") or []):
            if isinstance(d, dict) and d.get("id"):
                live_deps[d["id"]] = copy.deepcopy(d)
        merged["deposits"] = list(live_deps.values())

        # ── 8. Everything else from EMPTY_DB as fallback ───────────
        for key, value in EMPTY_DB.items():
            if key not in merged:
                # Prefer live value, then backup, then default
                merged[key] = copy.deepcopy(
                    live.get(key) or payload.get(key) or value)

        # ── 9. Carry over remaining live-only keys ─────────────────
        for key in live:
            if key not in merged:
                merged[key] = copy.deepcopy(live[key])

        # ── 10. Write atomically ───────────────────────────────────
        with self.lock:
            self.data = merged
            self._dump()
            # Reset baseline so subsequent save() calls don't
            # merge-overwrite the just-imported data with the old
            # in-memory baseline.
            self._settings_at_load = copy.deepcopy(
                self.data.get("settings") or {})
            for _key in ("products", "categories", "orders", "users", "deposits"):
                _val = self.data.get(_key)
                if _key == "users":
                    _val = _val if isinstance(_val, dict) else {}
                else:
                    _val = _val if isinstance(_val, list) else []
                setattr(self, f"_{_key}_at_load", copy.deepcopy(_val))
            # Update stamp so the bot process reload() detects the change
            # immediately and serves the merged data without a restart.
            self._stamp = self._file_stamp(self.path)
        # ── 11. Mirror to MySQL (fire-and-forget) ──────────────────
        cfg = _mysql_cfg(self.data.get("settings") or {})
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _data_copy = copy.deepcopy(self.data)
                _mysql_fire(lambda: _ms.full_sync(_cfg_copy, _data_copy))
            except Exception as exc:
                print(f"[storage] import_backup MySQL sync notice: {exc}")

        return {
            "products": len(merged.get("products", [])),
            "categories": len(merged.get("categories", [])),
            "users": len(merged.get("users", {})),
            "orders": len(merged.get("orders", [])),
            "deposits": len(merged.get("deposits", [])),
        }

    # ---- promo codes -------------------------------------------
    @property
    def promo_codes(self) -> list:
        return self.data.setdefault("promo_codes", [])

    def promo_code(self, code: str):
        """Find a promo code by its code string (case-insensitive)."""
        code_up = str(code or "").strip().upper()
        for pc in self.promo_codes:
            if str(pc.get("code") or "").upper() == code_up:
                return pc
        return None

    # -----------------------------------------------------------
    # Super Admin business layer: plans / subscriptions / support
    # -----------------------------------------------------------
    # These live in web/superstore.py (data/superadmin.json),
    # NOT in this database — see the note in EMPTY_DB. Keeping them
    # out of here means the bot's wholesale rewrite of database.json
    # can never erase a package or a support message.
    # -----------------------------------------------------------

    async def create_promo_code(self, code: str, amount: float,
                                max_uses: int, note: str = "") -> dict:
        """Create a new promo code. Raises ValueError if code already exists."""
        code = str(code or "").strip().upper()
        if not code:
            raise ValueError("Code cannot be empty.")
        if self.promo_code(code):
            raise ValueError(f"Code '{code}' already exists.")
        if amount <= 0:
            raise ValueError("Amount must be greater than 0.")
        if max_uses < 1:
            raise ValueError("Max uses must be at least 1.")
        row = {
            "code": code,
            "amount": round(float(amount), 2),
            "max_uses": int(max_uses),
            "uses": [],          # list of user IDs who already used it
            "created": now(),
            "note": str(note or "")[:100],
        }
        self.promo_codes.append(row)
        await self.save()
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _obj_copy = dict(row)
                _mysql_fire(lambda: _ms.sync_save_promo_code(_ms.get_connection(_cfg_copy), _obj_copy))
            except Exception:
                pass
        return row

    async def use_promo_code(self, code: str, user_id: int) -> dict:
        """Apply a promo code for a user. Returns the row or raises ValueError."""
        pc = self.promo_code(code)
        if not pc:
            raise ValueError("❌ Promo code not found.")
        uid = int(user_id)
        if uid in [int(u) for u in pc.get("uses") or []]:
            raise ValueError("❌ You have already used this promo code.")
        if len(pc.get("uses") or []) >= pc.get("max_uses", 1):
            raise ValueError("❌ This promo code has reached its usage limit.")
        # Credit the user
        record = self.user(uid)
        record["balance"] = round(safe_float(record.get("balance", 0)) + pc["amount"], 2)
        pc.setdefault("uses", []).append(uid)
        # Auto-delete when all uses exhausted
        exhausted = len(pc["uses"]) >= pc["max_uses"]
        if exhausted:
            self.data["promo_codes"] = [
                x for x in self.promo_codes if x["code"] != pc["code"]]
        await self.save()
        cfg = _mysql_cfg(self.settings)
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                _u_copy = dict(record)
                _pc_copy = dict(pc)
                def _do_sync():
                    try:
                        conn = _ms.get_connection(_cfg_copy)
                        _ms.sync_user(conn, _u_copy)
                        if exhausted:
                            _ms.sync_delete_promo_code(conn, _pc_copy.get("code", ""))
                        else:
                            _ms.sync_save_promo_code(conn, _pc_copy)
                        conn.close()
                    except Exception:
                        pass
                _mysql_fire(_do_sync)
            except Exception:
                pass
        return pc

    async def delete_promo_code(self, code: str) -> bool:
        before = len(self.promo_codes)
        code_up = str(code or "").strip().upper()
        self.data["promo_codes"] = [
            pc for pc in self.promo_codes
            if str(pc.get("code") or "").upper() != code_up]
        if len(self.promo_codes) < before:
            await self.save()
            cfg = _mysql_cfg(self.settings)
            if cfg:
                try:
                    import mysql_sync as _ms
                    _cfg_copy = dict(cfg)
                    _mysql_fire(lambda: _ms.sync_delete_promo_code(_ms.get_connection(_cfg_copy), code_up))
                except Exception:
                    pass
            return True
        return False

    # ---- factory reset -------------------------------------------
    async def factory_reset(self) -> dict:
        """Wipe the shop data, keep the bot working.

        Cleared : products, users, deposits, orders, broadcasts,
                  dead_users, backups, approvals, counters.
                  Custom categories (admin-added) are also cleared;
                  the 3 permanent defaults (vpn/mail/proxy) always stay.

        Kept    : the `admins` list, helpers, and every setting —
                  bot token + ADMIN_ID live in config.py and are never
                  in this file; channel ids, force-join list, payment
                  method numbers, welcome text, currency and support
                  details are all carried over so the bot still runs
                  right after the wipe.
        """
        old = self.data
        old_settings = old.get("settings", {})

        summary = {
            "products":   len(old.get("products", [])),
            "users":      len(old.get("users", {})),
            "orders":     len(old.get("orders", [])),
            "deposits":   len(old.get("deposits", [])),
            "broadcasts": len(old.get("broadcasts", [])),
            "admins":     list(old.get("admins", [])),
        }

        # Keep the whole settings block (payment methods, channels,
        # MySQL, icons...) and only force the two flags to a safe state.
        new_settings = copy.deepcopy(old_settings)
        new_settings["maintenance"] = False
        if not new_settings.get("payment_methods_config"):
            new_settings["payment_methods_config"] = _default_payment_methods()
        new_settings.setdefault("currency", CURRENCY)

        with self.lock:
            self.data = {
                "settings": new_settings,
                # Keep ONLY the 3 permanent default categories.
                # Custom categories the admin added are wiped with the reset.
                "categories": copy.deepcopy(DEFAULT_CATEGORIES),
                "users": {},
                "products": [],
                "deposits": [],
                "orders": [],
                "broadcasts": [],
                "dead_users": [],
                "backups": [],
                "jobs": [],
                "approvals": [],
                "proxies": list(old.get("proxies") or []),  # proxies are config, keep
                "admins": [a for a in (old.get("admins") or []) if a],
                "helpers": [a for a in (old.get("helpers") or []) if a],
                "counters": {"product": 0, "user": 0},
            }
            # Drop a placeholder 0 and never lock the owner out.
            if not self.data["admins"] and ADMIN_ID:
                self.data["admins"] = [ADMIN_ID]
            self._dump()
            # Reset rewrites everything — the merge baseline must follow.
            self._settings_at_load = copy.deepcopy(
                self.data.get("settings") or {})
            for _key in ("products", "categories", "orders", "users", "deposits"):
                _val = self.data.get(_key)
                if _key == "users":
                    _val = _val if isinstance(_val, dict) else {}
                else:
                    _val = _val if isinstance(_val, list) else []
                setattr(self, f"_{_key}_at_load", copy.deepcopy(_val))
        cfg = _mysql_cfg(self.data.get("settings") or {})
        if cfg:
            try:
                import mysql_sync as _ms
                _cfg_copy = dict(cfg)
                # Clear the shop data from MySQL
                _mysql_fire(lambda: _ms.clear_all(_cfg_copy,
                    ['users', 'orders', 'deposits', 'products', 'categories']))
                # Re-seed the default categories + settings immediately after
                _data_copy = copy.deepcopy(self.data)
                _mysql_fire(lambda: _ms.full_sync(_cfg_copy, _data_copy))
            except Exception:
                pass
        return summary


_default_db = Database()
_TENANT_DBS: dict[str, Database] = {}
_TENANT_DB_LOCK = threading.Lock()


def get_db(tenant_id: str | None = None) -> Database:
    """Return the active Database instance (root or tenant-scoped)."""
    import config as _cfg
    tid = tenant_id or _cfg.get_active_tenant_id()
    if not tid:
        return _default_db
    with _TENANT_DB_LOCK:
        inst = _TENANT_DBS.get(tid)
        if inst is None:
            import tenant_ctx
            tdir = tenant_ctx.tenant_data_dir(tid)
            os.makedirs(tdir, exist_ok=True)
            inst = Database(os.path.join(tdir, "database.json"))
            _TENANT_DBS[tid] = inst
        return inst


class _TenantDBProxy:
    """Transparent proxy forwarding all attribute access to get_db()."""

    def __getattr__(self, name):
        return getattr(get_db(), name)

    def __setattr__(self, name, value):
        return setattr(get_db(), name, value)

    def __delattr__(self, name):
        return delattr(get_db(), name)

    def __repr__(self):
        return repr(get_db())


db = _TenantDBProxy()


async def save_db() -> bool:
    """Persist the database to disk."""
    await db.save()
    return True


async def resolve_user_profile(bot, user_id: int) -> dict:
    """Return the user record with their CURRENT Telegram name + username.

    The delivery card in the history channel must never print
    "Name: —" or "Username: —". Telegram is asked for the live profile
    at delivery time, so a buyer who renamed themselves — or whose
    record was created before the profile was captured — still shows up
    correctly. A blocked user, a deleted account or any API error falls
    back to whatever the database already holds.
    """
    record = db.user(user_id)
    try:
        chat = await bot.get_chat(user_id)
    except Exception:
        # User blocked the bot, account gone, or the network hiccupped —
        # the stored record is still better than showing "—".
        return record

    name = ((getattr(chat, "full_name", None) or getattr(chat, "title", None)
             or "") or "").strip()
    username = (getattr(chat, "username", None) or "").strip()

    changed = False
    if name and record.get("name") != name:
        record["name"] = name
        changed = True
    if username and record.get("username") != username:
        record["username"] = username
        changed = True
    if changed:
        await db.save()
    return record


def is_admin_full(user_id: int) -> bool:
    """Full admin access: owner + sub-admins (config and database) + helpers."""
    import config as _cfg
    active_admin = _cfg.get_active_admin_id()
    extra = _cfg.get_active_extra_admins()
    if active_admin and user_id == active_admin:
        return True
    if user_id in extra:
        return True
    if user_id in (db.data.get("admins") or []):
        return True
    return user_id in (db.data.get("helpers") or [])


def is_helper(user_id: int) -> bool:
    """True only for the restricted Helper Admin role."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    return uid in (db.data.get("helpers") or [])


def admin_role(user_id: int) -> str | None:
    """'owner' | 'sub' | 'helper' | None — drives panel visibility."""
    if is_owner(user_id):
        return "owner"
    import config as _cfg
    active_admin = _cfg.get_active_admin_id()
    extra = _cfg.get_active_extra_admins()
    if (active_admin and user_id == active_admin) or user_id in extra:
        return "owner"
    if user_id in (db.data.get("admins") or []):
        return "sub"
    if user_id in (db.data.get("helpers") or []):
        return "helper"
    return None


def is_owner(user_id: int) -> bool:
    """Owner = the single account allowed destructive actions."""
    import config as _cfg
    active_admin = _cfg.get_active_admin_id()
    if not active_admin:
        admins = db.data.get("admins") or []
        return bool(admins) and user_id == admins[0]
    if user_id == active_admin:
        return True
    admins = db.data.get("admins") or []
    return bool(admins) and user_id == admins[0]


async def claim_owner_if_unset(user_id: int) -> bool:
    """First user to start an unconfigured bot becomes the owner."""
    import config as _cfg
    if _cfg.get_active_admin_id():
        return False
    admins = db.data.setdefault("admins", [])
    # Strip placeholders (0) left by a previous unconfigured run.
    admins[:] = [a for a in admins if a]
    if admins:
        return False
    admins.append(user_id)
    await save_db()
    return True


STORE_SESSION_TTL = 7 * 86400


def _store_session_secret() -> bytes:
    import hashlib
    import hmac
    import config as _cfg

    tok = (_cfg.get_bot_token() or "store-session").strip() or "store-session"
    return hmac.new(b"store-session-v1", tok.encode("utf-8"), hashlib.sha256).digest()


def issue_store_session(uid: int, ttl: int = STORE_SESSION_TTL) -> str:
    import hashlib
    import hmac

    try:
        uid_i = int(uid or 0)
    except (TypeError, ValueError):
        return ""
    if uid_i <= 0:
        return ""
    try:
        ttl_i = max(60, int(ttl or STORE_SESSION_TTL))
    except (TypeError, ValueError):
        ttl_i = STORE_SESSION_TTL
    exp = int(time.time()) + ttl_i
    payload = f"{uid_i}:{exp}"
    sig = hmac.new(
        _store_session_secret(), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:40]
    return f"{uid_i}:{exp}:{sig}"


def check_store_session(token: str) -> int | None:
    import hashlib
    import hmac

    try:
        uid_s, exp_s, sig = str(token or "").strip().split(":", 2)
        uid = int(uid_s)
        exp = int(exp_s)
        payload = f"{uid}:{exp}"
        want = hmac.new(
            _store_session_secret(), payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:40]
        if uid > 0 and exp >= time.time() and hmac.compare_digest(want, sig):
            return uid
    except Exception:
        pass
    return None


def append_store_auth(url: str, uid: int, ttl: int = 30 * 86400) -> str:
    """Attach a signed short-lived tg_auth token to a Mini App URL.

    Telegram Reply Keyboard `web_app` buttons launch Simple Web Apps where
    `Telegram.WebApp.initData` is always empty by Telegram design. Attaching a
    BOT_TOKEN-signed `tg_auth` token lets the Mini App securely authenticate
    and show the user's real Telegram profile & stats automatically.
    """
    import urllib.parse as _up
    import config as _cfg

    raw = str(url or "").strip()
    if not raw:
        return raw
    try:
        uid_i = int(uid or 0)
    except (TypeError, ValueError):
        return raw
    if uid_i <= 0 or not (_cfg.get_bot_token() or "").strip():
        return raw
    tok = issue_store_session(uid_i, ttl=ttl)
    if not tok:
        return raw
    try:
        parts = _up.urlsplit(raw)
        q = [
            (k, v)
            for k, v in _up.parse_qsl(parts.query, keep_blank_values=True)
            if k not in ("tg_auth", "session")
        ]
        q.append(("tg_auth", tok))
        return _up.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, _up.urlencode(q), parts.fragment)
        )
    except Exception:
        return raw

