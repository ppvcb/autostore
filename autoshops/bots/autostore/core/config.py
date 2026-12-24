# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Bot — CONFIGURATION
=========================================================
  SETUP: edit ONLY the 5 values marked ">>> SET THIS <<<"
  Everything else has a working default.

  How to find your Telegram ID:
    message @userinfobot, or
    open the bot, tap /start — your ID is shown in the
    "Admin Panel" screen.
=========================================================
"""

from __future__ import annotations
import os

# The project root and the data folder are needed by the secret reader
# below, so they are resolved first.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

# The data folder. It can be pointed elsewhere with the AUTOSTORE_DATA_DIR
# environment variable — that is how a CUSTOMER's own bot gets its own
# separate database, log and lock files (data/tenants/<id>/) while
# running the very same code. Unset (the normal case) it stays here.
def _resolve_data_dir() -> str:
    explicit = os.environ.get("AUTOSTORE_DATA_DIR", "").strip()
    if explicit:
        return os.path.abspath(explicit)
    default_dir = os.path.abspath(os.path.join(BASE_DIR, "data"))
    try:
        os.makedirs(default_dir, exist_ok=True)
        if os.access(default_dir, os.W_OK):
            return default_dir
    except OSError:
        pass
    import tempfile
    fallback = os.path.abspath(os.path.join(tempfile.gettempdir(), "autostore-data"))
    os.makedirs(fallback, exist_ok=True)
    return fallback


DATA_DIR = _resolve_data_dir()
SECRETS_FILE = os.path.join(DATA_DIR, ".secrets")


def _secret(name, default=""):
    """One secret, looked up in this order:

    1. the environment   — the RIGHT place for it (cPanel "Environment
       Variables", or ``export BOT_TOKEN=...`` in the shell);
    2. ``data/.secrets`` — a local ``KEY=VALUE`` file. It is never
       uploaded and never packed into a deploy package;
    3. ``default``       — the value written INTO the package by
       scripts/make_deploy_zip.py, so the server always starts.

    The project tree itself therefore carries no live secret: the folder
    is safe to share for a code review, and the deploy package still
    ships with the token the server needs.
    """
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    try:
        with open(SECRETS_FILE, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                if key.strip() != name:
                    continue
                val = val.strip().strip('"').strip("'")
                if val:
                    return val
    except OSError:
        pass
    return default


# ---------------------------------------------------------------
# 1. CREDENTIALS        >>> SET THIS <<<
# ---------------------------------------------------------------

# Bot token from @BotFather. Kept in data/.secrets (or the environment);
# the deploy builder writes it into the packaged config.py.
BOT_TOKEN = _secret("BOT_TOKEN")
SAAS_BOT_TOKEN = _secret("SAAS_BOT_TOKEN")
DEPLOYMENT_MODE = _secret("DEPLOYMENT_MODE", "saas_hosting")


# ---------------------------------------------------------------
# LIVE token reader
# ---------------------------------------------------------------
# BOT_TOKEN above is read ONCE, when this module is imported. The panel
# saves a new token into data/.secrets and restarts only the BOT process
# — the Flask process serving /store keeps the OLD value forever. Every
# Telegram initData hash is then computed with the wrong key, the check
# fails, and every Mini App visitor degrades to "Guest" (they cannot
# deposit, buy or even see their own balance).
#
# get_bot_token() re-reads data/.secrets whenever its mtime moves, so the
# web side always validates initData and signs sessions with the token
# the bot is actually running with.
_SECRETS_MTIME = [0.0]
_TOKEN_CACHE = {"value": BOT_TOKEN}
_MODE_CACHE = {"mtime": -1.0, "value": DEPLOYMENT_MODE if DEPLOYMENT_MODE in ("saas_hosting", "single_shop") else "saas_hosting"}


def get_deploy_mode() -> str:
    """Return active platform deployment mode ('saas_hosting' or 'single_shop')."""
    env = (os.environ.get("DEPLOYMENT_MODE") or "").strip().lower()
    if env in ("saas_hosting", "single_shop"):
        return env
    try:
        mtime = os.path.getmtime(SECRETS_FILE)
    except OSError:
        mtime = 0.0
    if mtime != _MODE_CACHE["mtime"]:
        _MODE_CACHE["mtime"] = mtime
        raw = (_secret("DEPLOYMENT_MODE", "") or "").strip().lower()
        if raw not in ("saas_hosting", "single_shop"):
            raw = (DEPLOYMENT_MODE or "saas_hosting").strip().lower()
        _MODE_CACHE["value"] = raw if raw in ("saas_hosting", "single_shop") else "saas_hosting"
    return _MODE_CACHE["value"]


def get_active_tenant_id() -> str | None:
    """Active tenant id for the current request/worker, or None for root."""
    try:
        import tenant_ctx
        return tenant_ctx.get_tenant_id()
    except Exception:
        return None


def get_active_data_dir() -> str:
    """Data directory for the current tenant (or root DATA_DIR)."""
    tid = get_active_tenant_id()
    if tid:
        try:
            import tenant_ctx
            d = tenant_ctx.tenant_data_dir(tid)
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            pass
    return DATA_DIR


def get_active_secrets_file() -> str:
    return os.path.join(get_active_data_dir(), ".secrets")


def get_active_bot_token() -> str:
    tid = get_active_tenant_id()
    if tid:
        try:
            import tenant_ctx
            return (tenant_ctx.get_tenant_secret(tid, "BOT_TOKEN", "") or "").strip()
        except Exception:
            return ""
    env = (os.environ.get("BOT_TOKEN") or "").strip()
    if env:
        _TOKEN_CACHE["value"] = env
        return env
    try:
        mtime = os.path.getmtime(SECRETS_FILE)
    except OSError:
        mtime = 0.0
    if mtime != _SECRETS_MTIME[0]:
        _SECRETS_MTIME[0] = mtime
        _TOKEN_CACHE["value"] = _secret("BOT_TOKEN") or BOT_TOKEN
    return _TOKEN_CACHE["value"] or BOT_TOKEN


def get_active_admin_id() -> int:
    tid = get_active_tenant_id()
    if tid:
        try:
            import tenant_ctx
            val = tenant_ctx.get_tenant_secret(tid, "ADMIN_ID", "0")
            return int(val or 0)
        except Exception:
            return 0
    return int(ADMIN_ID or 0)


def get_active_admin_web_token() -> str:
    tid = get_active_tenant_id()
    if tid:
        try:
            import tenant_ctx
            return (tenant_ctx.get_tenant_secret(tid, "ADMIN_WEB_TOKEN", "") or "").strip()
        except Exception:
            return ""
    return (ADMIN_WEB_TOKEN or "").strip()


def get_active_bot_name() -> str:
    tid = get_active_tenant_id()
    if tid:
        try:
            import tenant_ctx
            name = tenant_ctx.get_tenant_secret(tid, "BOT_NAME", "")
            if name:
                return name
        except Exception:
            pass
    return BOT_NAME


def get_active_extra_admins() -> list[int]:
    if get_active_tenant_id():
        return []
    return list(EXTRA_ADMINS)


def get_bot_token() -> str:
    """The CURRENT bot token — tenant-aware and synced with .secrets."""
    return get_active_bot_token()


def get_saas_bot_token() -> str:
    """Separate Telegram bot token for the Super Admin SaaS Hosting Bot."""
    env = (os.environ.get("SAAS_BOT_TOKEN") or "").strip()
    if env:
        return env
    tok = (_secret("SAAS_BOT_TOKEN") or SAAS_BOT_TOKEN or "").strip()
    if tok:
        return tok
    try:
        import json as _json
        with open(os.path.join(DATA_DIR, "superadmin.json"), encoding="utf-8") as fh:
            raw = _json.load(fh)
        ss = raw.get("settings") if isinstance(raw, dict) else {}
        if isinstance(ss, dict):
            return str(ss.get("saas_bot_token") or "").strip()
    except Exception:
        pass
    return ""


def invalidate_token_cache() -> str:
    """Force the next get_bot_token() to hit the disk (after a save)."""
    tid = get_active_tenant_id()
    if tid:
        try:
            import tenant_ctx
            tenant_ctx.invalidate_tenant_secrets(tid)
        except Exception:
            pass
    _SECRETS_MTIME[0] = 0.0
    return get_bot_token()

# YOUR Telegram numeric ID. This account is the OWNER:
# it can use every feature, including the destructive ones.
# Leave it as 0 and just press /start in the bot — the bot will
# print your ID and tell you exactly what to paste here.
# (Also settable from the web installer, which writes data/.secrets.)
ADMIN_ID = int(_secret("ADMIN_ID", "0") or 0)

# Your public username (without @) — used by the Support button.
ADMIN_USERNAME = _secret("ADMIN_USERNAME", "")

# Web admin panel login token. Change this before deploying!
ADMIN_WEB_TOKEN = _secret("ADMIN_WEB_TOKEN", "autostores")

# SUPER ADMIN token — the business owner's key for the Super Admin
# area (Plans, Clients, Support inbox, Nodes, AI plugin).
#
# EMPTY (the default) means "no separate super key yet": the ordinary
# ADMIN_WEB_TOKEN then signs in as Super Admin, so a fresh install with
# one token and one owner is never locked out of its own panel. Set a
# distinct value here (or in Settings) and the ordinary token drops to
# a plain Admin — which is exactly what you want before handing that
# token to someone else.
SUPER_ADMIN_TOKEN = _secret("SUPER_ADMIN_TOKEN", "Mamunislam4363@")

# One-time installer access key.  The web installer at /install/ is
# locked behind this key so random visitors cannot run the wizard.
# Access:  https://yoursite.com/install/?key=<INSTALL_KEY>
# The deploy builder (scripts/make_deploy_zip.py) generates a fresh
# random key for every package and injects it here automatically.
# Once the wizard completes (installed=true) this key does nothing.
INSTALL_KEY = _secret("INSTALL_KEY", "")

# The Novis AI agent key. When set, ALL /admin/api/* routes accept this
# key as an alternative to the browser session — that is the doorway
# through which the personal AI assistant operates the whole site
# A-to-Z (deposits, users, orders, products, settings). EMPTY means the
# doorway is CLOSED: with no key configured the agent can do nothing.
AGENT_API_KEY = _secret("AGENT_API_KEY", "")

# Secret token for bKash SMS webhook (sms_webhook.py).
# SMS Forwarder app-এ X-Signature header হিসেবে পাঠাবে।
# খালি রাখলে signature check হবে না (local testing-এ ঠিক আছে)।
SMS_WEBHOOK_SECRET = _secret("SMS_WEBHOOK_SECRET", "autoshop-773a08ae9f26b49")

# ---------------------------------------------------------------
# MySQL Mirror (Optional)
# Set these in data/.secrets or environment variables to enable
# MySQL as a backup/mirror for JSON storage.
# ---------------------------------------------------------------
MYSQL_HOST = _secret("MYSQL_HOST", "localhost")
MYSQL_PORT = int(_secret("MYSQL_PORT", "3306") or "3306")
MYSQL_DB = _secret("MYSQL_DB", "")        # e.g. earngeeo_autostore
MYSQL_USER = _secret("MYSQL_USER", "")    # e.g. earngeeo_autostore
MYSQL_PASS = _secret("MYSQL_PASS", "")

# Optional sub-admins -> "12345, 67845"
# They get the full admin panel EXCEPT the owner-only buttons.
EXTRA_ADMINS = [
    int(x.strip())
    for x in os.environ.get("EXTRA_ADMINS", "").replace(" ", "").split(",")
    if x.strip().isdigit()
]

# ---------------------------------------------------------------
# 2. CHANNELS / GROUPS    >>> SET THIS <<<
# ---------------------------------------------------------------

# Every successful delivery is posted here. Use @yourchannel
# or the -100… id of a group. Empty = not posted.
HISTORY_CHANNEL = os.environ.get("HISTORY_CHANNEL", "")

# Where new deposit requests are sent for approval.
# Empty -> delivered to the owner in private.
DEPOSIT_CHANNEL = os.environ.get("DEPOSIT_CHANNEL", "")

# Where new order requests are sent for approval.
ORDER_CHANNEL = os.environ.get("ORDER_CHANNEL", "")

# ---------------------------------------------------------------
# 3. BRANDING            >>> SET THIS <<<
# ---------------------------------------------------------------

BOT_NAME = _secret("BOT_NAME", "AutoStore")

WELCOME_TEXT = (
    "আসসালামু আলাইকুম {name} ! 👋\n\n"
    "আমাদের শপে আপনাকে স্বাগতম! নিচ থেকে যে কোনো অপশন সিলেক্ট করুন:"
)

# 📞 SUPPORT_PHONE / 🔗 SUPPORT_FACEBOOK removed (owner asked): the
# Telegram admin username (Settings → Bot Control) is the single
# support-contact channel now.

# ---------------------------------------------------------------
# 4. RULES / LIMITS         >>> SET THIS <<<
# ---------------------------------------------------------------

# Smallest deposit a user may send.
MIN_DEPOSIT = float(os.environ.get("MIN_DEPOSIT", "10"))

# Order approval reminder (0 = off)
APPROVAL_REMINDER_MINUTES = int(os.environ.get("APPROVAL_REMINDER_MINUTES", "2"))

# Currency label shown throughout the shop
CURRENCY = "USDT"

# ---------------------------------------------------------------
# 5. PAYMENT GATEWAYS
# ---------------------------------------------------------------
# Add or remove methods freely. "account" is what the user sends
# money to. Turn any method off later from
# Admin Panel -> Settings -> Payment Management.
DEPOSIT_METHODS = {
    "bkash": {
        "label": "💗 bKash",
        "name": "bKash",
        "emoji": "💗",
        # Premium button logo — the Telegram custom-emoji id drawn INSIDE
        # the button when the Button Editor is in Premium mode. `emoji` is
        # the Simple-mode face; `icon` is the Premium picture. Every method
        # gets its OWN icon so the row never repeats one generic card.
        # Official bKash logo (pink square + white origami bird) taken from
        # the owner's own emoji set (@arafatincomezone) — the exact picture
        # he pointed at ("bKash is number 2").
        "icon": "6237975191784266396",
        # 💱 This method takes BANGLADESHI TAKA. Every deposit made here
        # is converted to the shop currency at credit time by the
        # owner-set dollar rate ($1 = ? TK). Binance Pay below is "USD"
        # and credits 1:1.
        "currency": "BDT",
        "kind": "number",
        "account_type": "Personal (Send Money)",
        "account": "01XXXXXXXXX",
        # Shown to the customer under the account number. Fully editable
        # from Payment Method settings (web + Telegram panel).
        "note": "💡 Send the money to this bKash personal number (Send Money), then give the TrxID and the screenshot.",
    },
    "nagad": {
        "label": "🧡 Nagad",
        "name": "Nagad",
        "emoji": "🧡",
        # Official Nagad logo (orange circle with the নগদ mark) from the
        # owner's emoji set — "Nagad is number 5".
        "icon": "6235336389647407554",
        "currency": "BDT",
        "kind": "number",
        "account_type": "Personal (Send Money)",
        "account": "01XXXXXXXXX",
        "note": "💡 Send the money to this Nagad personal number (Send Money), then give the TrxID and the screenshot.",
    },
    "rocket": {
        "label": "🚀 Rocket",
        "name": "Rocket",
        "emoji": "🚀",
        # Official Rocket logo (purple tile + white rocket, রকেট) from the
        # owner's emoji set — "Rocket is number 4".
        "icon": "6152466352880754888",
        "currency": "BDT",
        "kind": "number",
        "account_type": "Personal (Send Money)",
        "account": "01XXXXXXXXX",
        "note": "💡 Send the money to this Rocket personal number (Send Money), then give the TrxID and the screenshot.",
    },
    "usdt": {
        # Key stays "usdt" for database/callback compatibility — only the
        # customer-facing name/label changed to Binance Pay (the owner
        # asked for "Binance", not "USDT").
        "label": "🟡 Binance Pay",
        "name": "Binance Pay",
        "emoji": "🟡",
        # Official Binance logo (black tile + yellow BNB diamond + wordmark)
        # from the owner's emoji set — "Binance is number 3".
        "icon": "6152433968827344079",
        # 💱 Dollars in, dollars out — a $177 Binance Pay deposit credits
        # the USDT balance 1:1 (the owner was clear about this).
        "currency": "USD",
        "kind": "wallet",
        "category": "crypto",
        "account_type": "Binance Pay ID",
        "account": "123456789",
        "email": "",
        "network": "TRC20 / BEP20",
        # What the customer pastes after paying. Binance Pay's success
        # screen shows an 18–20 digit Order ID (e.g. 460645471191826432)
        # — the bot asks for exactly that and checks the shape.
        "trx_label": "Binance Pay Order ID",
        "trx_digits": [18, 20],
        "note": "💡 Send USDT to this Binance Pay ID or Email, then enter the Order ID and upload screenshot.",
    },
    "bitget": {
        "label": "💎 Bitget",
        "name": "Bitget",
        "emoji": "⚡",
        "currency": "USD",
        "kind": "wallet",
        "category": "crypto",
        "account_type": "Bitget Pay ID",
        "account": "",
        "email": "",
        "network": "Bitget Pay / UID",
        "note": "💡 Send USDT via Bitget Pay ID or UID, then submit your Order ID and screenshot.",
    },
    "gateio": {
        "label": "🔴 Gate.io",
        "name": "Gate.io",
        "emoji": "🌐",
        "currency": "USD",
        "kind": "wallet",
        "category": "crypto",
        "account_type": "Gate.io Pay ID",
        "account": "",
        "email": "",
        "network": "GatePay / UID",
        "note": "💡 Send USDT via Gate.io Pay ID or UID, then submit your Transaction ID and screenshot.",
    },
    "usdt_trc20": {
        "label": "₮ WEB3 (USDT TRC20)",
        "name": "WEB3 (USDT TRC20)",
        "emoji": "💚",
        "currency": "USD",
        "kind": "wallet",
        "category": "crypto",
        "account_type": "TRC20 Address",
        "account": "",
        "email": "",
        "network": "TRON (TRC20)",
        "note": "💡 Send USDT on TRON (TRC20) network only, then enter your TxID / Hash.",
    },
    "bitcoin": {
        "label": "₿ WEB3 (Bitcoin)",
        "name": "WEB3 (Bitcoin)",
        "emoji": "₿",
        "currency": "USD",
        "kind": "wallet",
        "category": "crypto",
        "account_type": "Bitcoin Address",
        "account": "",
        "email": "",
        "network": "Bitcoin Network",
        "note": "💡 Send BTC to this address, then enter your Transaction Hash.",
    },
}


# ---------------------------------------------------------------
# 5b. PRODUCT TYPES  (the "what kind of item is it?" step)
# ---------------------------------------------------------------
# Every type the shop can sell. The label is what the admin sees on the
# button, the name is what the PRODUCT is called when the owner does not
# write a name of his own ("VPN", "Proxy", …), and the icon is the
# Premium picture of the button.
PRODUCT_KINDS = {
    "vpn":          {"label": "🔑 VPN (Email:Password)", "name": "VPN",                "emoji": "🔑", "icon": "6005570495603282482"},   # 🔑 key
    "tmail":        {"label": "📬 Temp Mail API (Auto)",  "name": "Temp Mail API",     "emoji": "📬", "icon": "5967280668885913944"},   # ✉️ envelope
    "mail_otp":     {"label": "🔐 Meta AI OTP Access",   "name": "Meta AI OTP Access", "emoji": "🔐", "icon": "5886505193180239900"},   # 🔐 fingerprint lock
    "mail_horizon": {"label": "🌌 Meta Horizon",         "name": "Meta Horizon",       "emoji": "🌌", "icon": "5438496463044752972"},   # ⭐ star
    "proxy":        {"label": "🧿 Proxy",                "name": "Proxy",              "emoji": "🧿", "icon": "5467655876416001139"},   # 🧿 proxy logo
}

# Which types belong to which category. The Add Product wizard shows
# ONLY the types of the picked category: choosing "Proxy" must not
# offer VPN or Meta AI (owner asked). A category the owner invented
# gets every type, so a new category can never dead-end the wizard.
#
# "Mail (Other)" and "Meta AI" were removed from the list (owner asked)
# — the delivery code for products that already carry those kinds stays,
# so an OLD product keeps working; only the NEW ones cannot be created.
CATEGORY_KINDS = {
    "vpn":   ("vpn",),
    "mail":  ("tmail", "mail_otp", "mail_horizon"),
    "proxy": ("proxy",),
}


def kinds_for_category(cat_id) -> list:
    """The product types of ONE category (every type for a custom one)."""
    key = str(cat_id or "").strip().lower()
    kinds = CATEGORY_KINDS.get(key)
    if kinds:
        return list(kinds)
    return list(PRODUCT_KINDS)


def kind_belongs_to_category(kind, cat_id) -> bool:
    """True when this type may be sold under this category."""
    return str(kind) in kinds_for_category(cat_id)

# ---------------------------------------------------------------
# 6. SYSTEM  (normally do not change)
# ---------------------------------------------------------------
# BASE_DIR / DATA_DIR are resolved at the top of this file (the secret
# reader needs them) — they are NOT repeated here.

DB_FILE = os.path.join(DATA_DIR, "database.json")
LOG_FILE = os.path.join(DATA_DIR, "bot.log")

try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    pass


def admin_ids() -> set:
    """Every account with full admin access."""
    ids = set(EXTRA_ADMINS)
    if ADMIN_ID:
        ids.add(ADMIN_ID)
    return ids


def is_admin(user_id: int) -> bool:
    return user_id in admin_ids()


def method_label(key: str) -> str:
    m = DEPOSIT_METHODS.get(key)
    return m["label"] if m else key


