# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot — USER PANEL
=========================================================
"""


from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.error import TelegramError
from telegram.ext import ContextTypes

import texts as T
from config import ADMIN_ID, ADMIN_USERNAME
from keyboards import (
    main_menu_markup,
    resolve_store_url,
    B,
    G,
    ICON,
    R,
    business_categories,
    business_products,
    business_qty_keyboard,
    cancel_and_back,
    categories,
    sub_categories,
    deposit_methods,
    home_kb,
    profile_kb,
    referral_kb,
    proxy_tools_kb,
    is_button_disabled,
    ib,
    menu_action,
    order_history_kb,
    product_list,
    qty_keyboard,
    support_kb,
    user_cancel_kb,
)
from storage import (
    append_store_auth,
    claim_owner_if_unset,
    db,
    deposit_currency,
    deposit_paid,
    deposit_remaining,
    deposit_unit,
    fmt_ts,
    kind_ok,
    money,
    is_admin_full,
    is_valid_money,
    owner_id,
    resolve_user_profile,
)
from utils import (
    HTML,
    clear_state,
    data_size_label,
    esc,
    face_text,
    log,
    mark_handled,
    pe,
    safe_answer,
    safe_edit,
    safe_send,
)

# Callback prefixes this panel owns (everything else is admin or dead).
USER_CALLBACK_PREFIXES = (
    "menu:", "dep:", "dpaid:", "drest:", "dhist", "cat:", "nostock:", "prod:", "qm:",
    "qp:", "qc:", "qok:", "qcancel", "qnoop", "oview:", "otp:", "fj:",
    "sup:", "tmail:", "proxy:", "country:",
    "xcancel", "bcat:", "bprod:", "bq:", "bok:", "bcustom:", "bcancel",
)

# Every key this panel puts into context.user_data while waiting for text.
# "⛔️ Cancel" (and xcancel:*) must clear ALL of them, otherwise a later
# message is silently swallowed as input for an abandoned step.
USER_STATES = (
    "await_qty", "await_bqty", "await_trx", "await_otp",
    "await_promo_code", "await_proxy_check", "await_country_proxy",
    "await_country_code", "temp_proxies",
)

# Where "xcancel:<where>" lands. Unknown values fall back to the main menu.
USER_CANCEL_ROUTES = {
    "home": "menu:main",
    "buy": "menu:buy",
    "business": "menu:business",
    "deposit": "menu:deposit",
    "profile": "menu:profile",
    "orders": "menu:orders",
    "proxy": "proxy:open",
    "country": "country:change",
}

# ── Deposit wizard message tracking ─────────────────────────────
# The deposit screen must look like a clean conversation, not a pile of
# stale prompts. Every message sent during the wizard is tracked here so
# that each new step can delete the ones before it. The FINAL message
# (the admin's approve/reject decision) is never tracked — it stays.
# The "waiting for approval" screen is NOT deleted at the next step
# either; its id is stored on the deposit row and removed by the
# approve/reject decisions instead (user_panel / admin views).
def _dtrack(context, chat_id, msg_id) -> None:
    """Remember a deposit-flow message so the next step can delete it."""
    try:
        if msg_id and int(msg_id) > 0:
            hist = context.user_data.setdefault("deposit_hist", [])
            hist.append((int(chat_id), int(msg_id)))
            del hist[:-30]  # bound memory: keep only recent ids
    except Exception:
        pass


def _dtrack_delivery(context, update, msg) -> None:
    """Track whichever message a wizard step was delivered on.

    Works for both delivery modes: a fresh send (``msg`` is the Message)
    and an in-place edit (``msg`` is None — the edited message is the one
    the callback query came from).
    """
    mid = getattr(msg, "message_id", None) if msg is not None else None
    if not mid:
        cb_msg = getattr(getattr(update, "callback_query", None), "message", None)
        mid = getattr(cb_msg, "message_id", None)
    if mid:
        _dtrack(context, update.effective_chat.id, mid)


async def _dclear(context, bot=None) -> None:
    """Delete every tracked deposit-flow message and clear the list."""
    bot = bot or getattr(context, "bot", None)
    hist = context.user_data.pop("deposit_hist", []) or []
    if bot is None:
        return
    for chat_id, msg_id in hist:
        try:
            await bot.delete_message(chat_id=int(chat_id),
                                     message_id=int(msg_id))
        except Exception:
            # Already deleted / lost permissions — history stays readable,
            # never block the wizard on a stale reference.
            pass

# Callback prefixes owned by the admin panel — never handled here.
# Imported from admin_panel so this safety net can never drift.
# NOTE: "ref:" is excluded there for "ref:copy", which is a USER action.
from admin_panel import (  # noqa: E402
    ADMIN_CALLBACK_PREFIXES as ADMIN_PREFIXES,
    USER_PANEL_CALLBACKS,
)

# The menu label → action table lives in keyboards.py now (MENU_ROUTES):
# the menu faces are owner-editable, so the routing is built on the LABEL
# and the helper that strips the face lives next to it.

# Menu taps that deliberately do nothing (referral is now fully enabled).
NOOP_MENU_ACTIONS = frozenset()

DISABLED_SERVICE_NOTICE = "⛔️ This feature is currently disabled by the admin."

_USER_ACTION_BTN_KEY = {
    "menu:store": "m_store",
    "menu:buy": "m_buy",
    "menu:business": "m_business",
    "menu:profile": "m_profile",
    "menu:deposit": "m_deposit",
    "menu:orders": "m_history",
    "menu:refer": "m_refer",
    "proxy:open": "m_proxy",
    "country:change": "m_country",
    "menu:support": "m_support",
    "menu:promo": "u_promo",
}


def _user_cb_btn_key(data: str) -> str:
    d = str(data or "")
    if d in _USER_ACTION_BTN_KEY:
        return _USER_ACTION_BTN_KEY[d]
    if d == "dhist":
        return "dep_hist"
    if d.startswith(("cat:", "subcat:", "prod:", "qm:", "qp:", "qc:", "qok:")):
        return "m_buy"
    if d.startswith(("bcat:", "bprod:", "bq:", "bcustom:", "bok:")):
        return "m_business"
    if d.startswith(("dep:", "dpaid:", "drest:")):
        return "m_deposit"
    if d.startswith("oview:"):
        return "m_history"
    if d.startswith("proxy:"):
        return "m_proxy"
    if d.startswith("country:"):
        return "m_country"
    return ""


def _user_key_is_disabled(key: str) -> bool:
    if not key:
        return False
    if key == "m_business" and db.setting("business_enabled") is False:
        return True
    if key == "m_refer" and db.setting("referral_enabled") is False:
        return True
    if key == "m_proxy" and db.setting("tools_proxy_enabled") is False:
        return True
    if key == "u_promo" and db.setting("redeem_enabled") is False:
        return True
    return is_button_disabled(key)


# =========================================================
#  BLOCKED-USER GUARD  (owner's rule)
# =========================================================
# The lock BUTTONS are gone from the admin web panel (owner's call), but
# a user the owner already blocked must still FEEL the block: every
# button and every message answers with this notice, and ONLY the
# Support screen keeps working for them.
BLOCKED_NOTICE = (
    "⛔️ *Your account is blocked.*\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "You can't use the store right now.\n"
    "Please talk to *Support* — they will review your account.\n\n"
    "👇 Tap the *Support* button below; it is the only one still open."
)


def block_notice_kb() -> InlineKeyboardMarkup:
    """The ONE door a blocked user still has: Support."""
    return InlineKeyboardMarkup([[
        ib("🆘 Support", R, ICON["sos"], callback_data="menu:support"),
    ]])


def is_blocked_user(update: Update) -> bool:
    """True when this sender is flagged blocked. Admins never are.

    Reads the users dict DIRECTLY (no db.user()) so the check can never
    create a phantom record for someone who never pressed /start.
    """
    user = update.effective_user
    if not user or is_admin_full(user.id):
        return False
    try:
        db.reload()   # cheap file-stamp check — web/bot share database.json
        rec = (db.data.get("users") or {}).get(str(user.id)) or {}
    except Exception:
        return False   # unreadable db must never lock the whole bot up
    return bool(rec.get("blocked"))


def is_support_action(action) -> bool:
    """Support panel + its callbacks — the only routes left open."""
    a = str(action or "")
    return a == "menu:support" or a.startswith("sup:")


async def block_gate(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     action: str = "") -> bool:
    """Owner's rule: a blocked account gets ONE answer everywhere.

    Returns True when the update was consumed here (user is blocked and
    the action is NOT Support) — the caller must simply return.
    Returns False for everyone else (admins, normal users) and for the
    Support route, which has to keep working for blocked users.
    """
    if not is_blocked_user(update):
        return False
    if is_support_action(action):
        return False   # ✅ the single screen that still opens
    # Any half-open wizard dies with the notice — a blocked user must not
    # keep a deposit/quantity prompt waiting behind this message.
    if context is not None:
        clear_state(context, *USER_STATES)
    if update.callback_query:
        # Stop the tap spinner BEFORE the screen swaps to the notice.
        await safe_answer(update)
    # Edits the tapped button's own message when there is one (so the
    # menu they pressed becomes the notice), else sends a fresh message.
    await _deliver(update, BLOCKED_NOTICE, block_notice_kb(),
                   context=context)
    return True


def business_unit_price(product: dict) -> float:
    """Retail price with business discount auto-applied."""
    try:
        retail = float(product.get("price", 0))
    except (TypeError, ValueError):
        retail = 0.0
    try:
        disc = float(db.setting("business_discount") or 0)
    except (TypeError, ValueError):
        disc = 0.0
    disc = max(0.0, min(float(disc), 90.0))
    return round(retail * (1 - disc / 100.0), 2)


def business_min_qty() -> int:
    try:
        return max(1, int(float(db.setting("business_min_qty") or 1000)))
    except (TypeError, ValueError):
        return 1000


def business_packs() -> list:
    packs = db.setting("business_packs") or [1000, 2000, 3000, 10000]
    out = []
    for p in packs:
        try:
            out.append(int(p))
        except (TypeError, ValueError):
            continue
    return out or [1000, 2000, 3000, 10000]


# ===============================================================
#  PROXY TOOLS & COUNTRY CHANGER (from Proxy_Store)
# ===============================================================
COUNTRY_NAMES = {
    'US': '🇺🇸 United States', 'CA': '🇨🇦 Canada', 'MX': '🇲🇽 Mexico',
    'GB': '🇬🇧 United Kingdom', 'DE': '🇩🇪 Germany', 'FR': '🇫🇷 France', 'NL': '🇳🇱 Netherlands',
    'BE': '🇧🇪 Belgium', 'CH': '🇨🇭 Switzerland', 'AT': '🇦🇹 Austria', 'IE': '🇮🇪 Ireland',
    'SE': '🇸🇪 Sweden', 'NO': '🇳🇴 Norway', 'FI': '🇫🇮 Finland', 'DK': '🇩🇰 Denmark',
    'IT': '🇮🇹 Italy', 'ES': '🇪🇸 Spain', 'PT': '🇵🇹 Portugal', 'GR': '🇬🇷 Greece',
    'PL': '🇵🇱 Poland', 'CZ': '🇨🇿 Czech Republic', 'RO': '🇷🇴 Romania', 'HU': '🇭🇺 Hungary',
    'UA': '🇺🇦 Ukraine', 'RU': '🇷🇺 Russia', 'BG': '🇧🇬 Bulgaria', 'SK': '🇸lovakia',
    'IN': '🇮🇳 India', 'BD': '🇧🇩 Bangladesh', 'PK': '🇵🇰 Pakistan', 'SG': '🇸🇬 Singapore',
    'JP': '🇯🇵 Japan', 'KR': '🇰🇷 South Korea', 'CN': '🇨🇳 China', 'HK': '🇭🇰 Hong Kong',
    'TW': '🇹🇼 Taiwan', 'TH': '🇹🇭 Thailand', 'VN': '🇻🇳 Vietnam', 'ID': '🇮🇩 Indonesia',
    'MY': '🇲🇾 Malaysia', 'PH': '🇵🇭 Philippines', 'AE': '🇦🇪 United Arab Emirates',
    'SA': '🇸🇦 Saudi Arabia', 'TR': '🇹🇷 Turkey', 'AU': '🇦🇺 Australia', 'NZ': '🇳🇿 New Zealand',
    'BR': '🇧🇷 Brazil', 'AR': '🇦🇷 Argentina', 'ZA': '🇿🇦 South Africa', 'EG': '🇪🇬 Egypt'
}


def test_proxy_connection(proxy_str: str = ""):
    if not proxy_str:
        return False, "ভুল ফরম্যাট! (IP:PORT অথবা IP:PORT:USER:PASS দিন)"
    import time
    import requests
    parts = str(proxy_str).strip().split(':')
    if len(parts) == 2:
        ip, port = parts
        proxy_url = f"http://{ip}:{port}"
    elif len(parts) == 4:
        ip, port, user, pwd = parts
        proxy_url = f"http://{user}:{pwd}@{ip}:{port}"
    else:
        return False, "ভুল ফরম্যাট! (IP:PORT অথবা IP:PORT:USER:PASS দিন)"

    proxies = {"http": proxy_url, "https": proxy_url}
    start_time = time.time()
    try:
        resp = requests.get("http://ip-api.com/json", proxies=proxies, timeout=6)
        latency = round((time.time() - start_time) * 1000, 2)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("status") == "success":
                return True, {
                    "ip": data.get("query"),
                    "country": data.get("country", "Unknown"),
                    "city": data.get("city", "Unknown"),
                    "isp": data.get("isp", "Unknown"),
                    "ping": latency
                }
            return True, {"ip": ip, "country": "Unknown", "city": "Unknown", "isp": "Unknown", "ping": latency}
        return False, "প্রক্সি রেসপন্স করছে না।"
    except Exception:
        return False, "কানেকশন টাইমআউট / ডেড প্রক্সি!"


def modify_proxy_country(proxy_str: str = "", target_country_code: str = "") -> str:
    if not proxy_str:
        return ""
    import re
    target_code = str(target_country_code or "").strip().upper()
    parts = str(proxy_str).strip().split(':')
    if len(parts) < 4:
        return str(proxy_str)
    ip, port, user, pwd = parts[0], parts[1], parts[2], parts[3]
    if re.search(r'[-_][a-zA-Z]{2}$', user):
        new_user = re.sub(r'[-_][a-zA-Z]{2}$', f'-{target_code}', user)
    elif '-zone-' in user or '-country-' in user:
        if '-country-' in user:
            new_user = re.sub(r'-country-[a-zA-Z]{2}', f'-country-{target_code.lower()}', user)
        else:
            new_user = f"{user}-country-{target_code.lower()}"
    else:
        new_user = f"{user}-{target_code}"
    return f"{ip}:{port}:{new_user}:{pwd}"


def country_pick_keyboard() -> InlineKeyboardMarkup:
    from keyboards import ib, B, R, ICON
    return InlineKeyboardMarkup([
        [
            ib("🇺🇸 US", B, ICON["world"], callback_data="country:set:US"),
            ib("🇬🇧 GB", B, ICON["world"], callback_data="country:set:GB"),
            ib("🇨🇦 CA", B, ICON["world"], callback_data="country:set:CA"),
            ib("🇩🇪 DE", B, ICON["world"], callback_data="country:set:DE"),
        ],
        [
            ib("🇫🇷 FR", B, ICON["world"], callback_data="country:set:FR"),
            ib("🇯🇵 JP", B, ICON["world"], callback_data="country:set:JP"),
            ib("🇦🇺 AU", B, ICON["world"], callback_data="country:set:AU"),
            ib("🇳🇱 NL", B, ICON["world"], callback_data="country:set:NL"),
        ],
        [
            ib("⛔️ Cancel", R, ICON["no"], callback_data="xcancel:home"),
        ]
    ])


async def process_proxy_check(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    clear_state(context, "await_proxy_check")
    chat_id = update.effective_chat.id
    lines = [l.strip() for l in (raw_text or "").splitlines() if l.strip()]
    if not lines:
        await safe_send(chat_id, "❌ কোনো প্রক্সি পাওয়া যায়নি! সঠিক ফরম্যাটে (IP:PORT বা IP:PORT:USER:PASS) প্রক্সি পাঠান।")
        return

    if len(lines) == 1:
        proxy_str = lines[0]
        status_msg = await safe_send(chat_id, "⏳ চেকিং...")
        is_live, data = test_proxy_connection(proxy_str)
        if status_msg:
            try:
                await status_msg.delete()
            except Exception:
                pass
        if is_live:
            res = (
                f"✅ <b>PROXY ALIVE!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📡 <b>IP:</b> <code>{esc(data.get('ip', ''))}</code>\n"
                f"🌍 <b>Country:</b> {esc(data.get('country', 'Unknown'))}\n"
                f"🏙️ <b>City:</b> {esc(data.get('city', 'Unknown'))}\n"
                f"🏢 <b>ISP:</b> {esc(data.get('isp', 'Unknown'))}\n"
                f"⚡ <b>Ping:</b> {data.get('ping', 0)} ms\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🔑 <code>{esc(proxy_str)}</code>"
            )
        else:
            res = (
                f"❌ <b>DEAD PROXY!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ {data}\n"
                f"🔑 <code>{esc(proxy_str)}</code>"
            )
        from keyboards import ib, G, B, ICON
        kb = InlineKeyboardMarkup([
            [ib("🔍 Check Another", G, ICON["search"], callback_data="proxy:check_bot"),
             ib("🔄 Change Country", B, ICON["world"], callback_data="country:change")],
            [ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")],
        ])
        await safe_send(chat_id, res, reply_markup=kb, parse_mode=HTML)
        return

    status_msg = await safe_send(chat_id, f"⏳ {len(lines)} টি প্রক্সি চেক করা হচ্ছে... অনুগ্রহ করে একটু অপেক্ষা করুন।")
    live_results = []
    dead_results = []
    for p in lines:
        is_live, data = test_proxy_connection(p)
        if is_live:
            live_results.append((p, data))
        else:
            dead_results.append((p, data))

    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    res_text = (
        f"🔍 <b>Bulk Proxy Check Report</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>Total:</b> {len(lines)} | ✅ <b>Live:</b> {len(live_results)} | ❌ <b>Dead:</b> {len(dead_results)}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
    )
    if live_results:
        res_text += "🟢 <b>Live Proxies:</b>\n"
        for idx, (lp, info) in enumerate(live_results[:20], 1):
            res_text += f"#{idx} | <code>{esc(lp)}</code> ({info.get('country','?')}, {info.get('ping',0)}ms)\n"
        if len(live_results) > 20:
            res_text += f"\n<i>...and {len(live_results) - 20} more live proxies (file attached below)</i>\n"

    from keyboards import ib, G, B, ICON
    kb = InlineKeyboardMarkup([
        [ib("🔍 Check Another", G, ICON["search"], callback_data="proxy:check_bot"),
         ib("🔄 Change Country", B, ICON["world"], callback_data="country:change")],
        [ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")],
    ])

    if len(live_results) > 20 or len(res_text) > 3500:
        import io
        file_data = "\n".join([lp[0] for lp in live_results])
        bio = io.BytesIO(file_data.encode("utf-8"))
        bio.name = "Live_Proxies.txt"
        await safe_send(chat_id, res_text, reply_markup=kb, parse_mode=HTML)
        if live_results:
            try:
                await context.bot.send_document(
                    chat_id=chat_id,
                    document=bio,
                    caption=f"✅ {len(live_results)} Live Proxies Export",
                )
            except Exception as doc_exc:
                log.warning("failed to send live proxies doc: %s", doc_exc)
    else:
        await safe_send(chat_id, res_text, reply_markup=kb, parse_mode=HTML)


async def process_country_change(update: Update, context: ContextTypes.DEFAULT_TYPE, target_country_code: str) -> None:
    clear_state(context, "await_country_code", "await_country_proxy")
    chat_id = update.effective_chat.id
    target_code = (target_country_code or "").strip().upper()
    proxies = context.user_data.pop("temp_proxies", []) or []
    if not proxies:
        await safe_send(chat_id, "❌ সেশন শেষ হয়ে গেছে! আবার '🔄 Change Country' বাটনে চাপ দিয়ে প্রক্সি পাঠান।")
        return

    country_display = COUNTRY_NAMES.get(target_code, f"🌐 {target_code}")
    status_msg = await safe_send(
        chat_id,
        f"⏳ <b>Target: {esc(country_display)}</b>\n"
        f"মোট {len(proxies)} টি প্রক্সির কান্ট্রি পরিবর্তন ও কানেকশন লাইভ চেক করা হচ্ছে...\n"
        "অনুগ্রহ করে কয়েক সেকেন্ড অপেক্ষা করুন।",
        parse_mode=HTML,
    )

    live_results = []
    dead_results = []
    for p in proxies:
        mod_p = modify_proxy_country(p, target_code)
        is_live, data = test_proxy_connection(mod_p)
        if is_live:
            live_results.append((mod_p, data))
        else:
            dead_results.append((mod_p, data))

    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    res_text = (
        f"🌐 <b>Country Change Report</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 <b>Target:</b> {country_display} (<code>{target_code}</code>)\n"
        f"📊 <b>Total:</b> {len(proxies)} | ✅ <b>Live:</b> {len(live_results)} | ❌ <b>Dead:</b> {len(dead_results)}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
    )

    if live_results:
        res_text += "🟢 <b>Converted Live Proxies:</b>\n"
        for idx, (lp, info) in enumerate(live_results[:20], 1):
            ping = info.get('ping', 0) if isinstance(info, dict) else 0
            res_text += f"#{idx} | <code>{esc(lp)}</code> ({ping}ms)\n"
        if len(live_results) > 20:
            res_text += f"\n<i>...and {len(live_results) - 20} more live proxies (file attached below)</i>\n"
    else:
        res_text += "⚠️ কোনো প্রক্সি লাইভ রেসপন্স করেনি অথবা কান্ট্রি পরিবর্তন সাপোর্ট করেনি।\n"

    from keyboards import ib, G, B, ICON
    kb = InlineKeyboardMarkup([
        [ib("🔄 Change Another Country", B, ICON["world"], callback_data="country:change"),
         ib("🔍 Proxy Checker", G, ICON["search"], callback_data="proxy:open")],
        [ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")],
    ])

    if len(live_results) > 20 or len(res_text) > 3500:
        import io
        file_data = "\n".join([lp[0] for lp in live_results])
        bio = io.BytesIO(file_data.encode("utf-8"))
        bio.name = f"Live_Proxies_{target_code}.txt"
        await safe_send(chat_id, res_text, reply_markup=kb, parse_mode=HTML)
        if live_results:
            try:
                await context.bot.send_document(
                    chat_id=chat_id,
                    document=bio,
                    caption=f"✅ {len(live_results)} Live Proxies ({target_code})",
                )
            except Exception as doc_exc:
                log.warning("failed to send country proxies doc: %s", doc_exc)
    else:
        await safe_send(chat_id, res_text, reply_markup=kb, parse_mode=HTML)


# ===============================================================
#  ENTRY POINTS
# ===============================================================
def _deep_product_id(args) -> int | None:
    """Parse a product deep link (?start=prod_12) from channel buttons.

    The channel copy of a broadcast carries t.me deep links — a callback
    button there is dead for every member. Tapping one opens the bot with
    this payload, so the buyer lands straight on the product instead of
    the generic welcome screen.
    """
    if not args:
        return None
    arg = str(args[0]).strip()
    low = arg.lower()
    if low.startswith("prod_"):
        arg = arg[5:]
    elif low.startswith("prod"):
        arg = arg[4:]
    else:
        return None
    arg = arg.strip().lstrip("_-: ")
    return int(arg) if arg.isdigit() else None


def _deep_promo_code(args) -> str | None:
    """Parse a promo deep link (?start=promo_CODE or ?start=gift_CODE) from channel buttons."""
    if not args:
        return None
    arg = str(args[0]).strip()
    low = arg.lower()
    if low.startswith("promo_"):
        arg = arg[6:]
    elif low.startswith("promo"):
        arg = arg[5:]
    elif low.startswith("gift_"):
        arg = arg[5:]
    elif low.startswith("gift"):
        arg = arg[4:]
    else:
        return None
    code = arg.strip().lstrip("_-: ").upper()
    return code if code else None


async def _open_deep_promo(update: Update, context: ContextTypes.DEFAULT_TYPE, args) -> bool:
    """Auto-redeem promo code from ?start=promo_CODE link without user having to type."""
    code = _deep_promo_code(args)
    if not code:
        return False
    user = update.effective_user
    if not user:
        return False
    try:
        pc = await db.use_promo_code(code, user.id)
        bal = db.user(user.id).get("balance", 0)
        from keyboards import ib, G, B, ICON
        kb = InlineKeyboardMarkup([
            [ib("🛒 Browse Products", G, ICON["buy"], callback_data="menu:buy")],
            [ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")],
        ])
        note_text = f"\n📝 Note: _{pc['note']}_" if pc.get("note") else ""
        await safe_send(
            update.effective_chat.id,
            f"🎉 *Promo Code Activated!*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎟️ Code: `{pc['code']}`\n"
            f"💰 Added to Balance: *+{pc['amount']} {db.currency}*\n"
            f"💳 Current Balance: *{bal} {db.currency}*{note_text}\n\n"
            f"✅ Gift balance has been credited to your account! You can now use it to buy products.",
            reply_markup=kb,
        )
        return True
    except ValueError as exc:
        from keyboards import ib, B, ICON
        kb = InlineKeyboardMarkup([
            [ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")],
        ])
        await safe_send(
            update.effective_chat.id,
            f"⚠️ *Promo Code Notification*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{str(exc)}\n\n"
            f"You can explore our shop or check other offers from the menu below.",
            reply_markup=kb,
        )
        return True
    except Exception as exc:
        log.exception("_open_deep_promo failed: %s", exc)
        return False


async def _open_deep_product(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             args) -> bool:
    """Show the product a channel button pointed at. True = it was shown."""
    pid = _deep_product_id(args)
    if pid is None:
        return False
    try:
        product = db.product(pid)
    except (ValueError, TypeError):
        return False
    if not product or product.get("on", True) is False:
        return False
    await open_product(update, context, pid)
    return True


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    args = context.args
    is_new_user = False
    ref_by = None
    record = {}

    # --- FULL DEFENSIVE WRAPPER -----------------------------------
    # EVERY step of /start — including db.reload() and db.register()
    # which used to sit OUTSIDE the try — is now guarded. Anything that
    # throws (corrupt JSON, disk error, MySQL hiccup) is caught here,
    # logged, and answered politely with the menu so the customer is
    # never left on a raw "Something went wrong".
    try:
        db.reload()

        # Clean chat: delete the user's /start command
        if update.message:
            try:
                await update.message.delete()
            except Exception:
                pass
        # Note: do NOT delete _last_menu_msg_id on /start — that holds
        # the Reply Keyboard message which must stay visible.

        # /start is a hard reset: whatever wizard / flow was half-open
        # (DB import waiting for a file, deposit waiting for TrxID, …) is
        # dropped so the user always lands on a fresh menu.
        for _key in ("adm", "await_qty", "await_bqty", "await_trx", "await_otp"):
            context.user_data.pop(_key, None)

        # Referral tracking for genuinely new users via /start ref_<code> or /start <user_id>
        is_new_user = str(user.id) not in (db.data.get("users") or {})
        if is_new_user and args and not _user_key_is_disabled("m_refer"):
            raw_arg = str(args[0] or "").strip()
            ref_code = ""
            if raw_arg.lower().startswith("ref_"):
                ref_code = raw_arg[4:].strip()
            elif raw_arg.lower().startswith("r_"):
                ref_code = raw_arg[2:].strip()
            if ref_code:
                referrer = db.user_by_ref_code(ref_code)
                if not referrer and ref_code.isdigit():
                    candidate_id = int(ref_code)
                    if str(candidate_id) in (db.data.get("users") or {}):
                        referrer = db.data["users"][str(candidate_id)]
                if referrer:
                    cand = int(referrer.get("id") or 0)
                    if cand and cand != int(user.id):
                        ref_by = cand
        record = await db.register(user, ref_by=ref_by, source="telegram_bot")
        await _run_start_logic(update, context, user, args, is_new_user, ref_by, record)
    except Exception as exc:
        log.exception("cmd_start crashed", exc_info=exc)
        # If the user has already been registered, at least show the menu
        try:
            await safe_send(
                update.effective_chat.id,
                "⚠️ Something went wrong. Please try again in a little while.\n"
                "👇 You can also open the menu below to continue:",
                reply_markup=main_menu_markup(is_admin_full(user.id), user_id=user.id),
            )
        except Exception:
            pass


async def _run_start_logic(update, context, user, args, is_new_user, ref_by, record) -> None:
    """The real /start logic — separated so any crash is isolated."""
    if record.get("blocked"):
        # Same notice every other tap gives, WITH the one button that
        # still works: Support (owner's rule).
        await safe_send(update.effective_chat.id, BLOCKED_NOTICE,
                        reply_markup=block_notice_kb())
        return

    # --- FORCE JOIN GATE -------------------------------------------
    # The FIRST thing a customer sees must be the join screen. Without
    # this they got the full menu, tapped a button and only THEN met
    # the gate as a surprise message — the "you must join" moment
    # belongs at /start, and "✅ Verify" unlocks the bot.
    #
    # The owner is never gated, and a bot with no owner yet is never
    # gated either — otherwise the very first /start could not claim it.
    if owner_id() and not is_admin_full(user.id):
        try:
            from bot import check_force_join, force_join_message
            not_joined = await check_force_join(user.id, context.bot)
        except Exception:
            not_joined = []
        if not_joined:
            # Remember a product deep link (?start=prod_12) so the
            # customer still lands on it after they press Verify.
            context.user_data["fj_deep"] = list(args or [])
            text, markup = force_join_message(not_joined)
            await safe_send(update.effective_chat.id, text, reply_markup=markup)
            return

    # --- FIRST RUN: no owner configured yet ------------------------
    # The very first person to press /start becomes the owner, so a
    # new buyer does not have to edit any file.
    if not ADMIN_ID:
        claimed = await claim_owner_if_unset(user.id)
        if claimed:
            await safe_send(
                update.effective_chat.id,
                "🎉 *Admin Panel activated!*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"👑 Your Telegram ID: `{user.id}`\n"
                f"🔗 Your username: @{user.username or 'none'}\n"
                f"📛 Your name: {user.full_name or '—'}\n"
                "✅ You are now the **Owner** of this bot.\n\n"
                "👇 Open **⚙️ Admin Panel** from the menu below —\n"
                "   payment methods, channels and every setting can\n"
                "   be changed from there.",
            )
        await safe_send(
            update.effective_chat.id,
            T.welcome(user.first_name or record.get("name"), db.setting("welcome")),
            reply_markup=main_menu_markup(is_admin_full(user.id), user_id=user.id),
        )
        # Channel button pointed at a promo code or product
        opened_promo = await _open_deep_promo(update, context, args)
        if not opened_promo:
            await _open_deep_product(update, context, args)
        return

    # --- NORMAL CASE: registered user, admin exists -------------------
    await safe_send(
        update.effective_chat.id,
        T.welcome(user.first_name or record.get("name"), db.setting("welcome")),
        reply_markup=main_menu_markup(is_admin_full(user.id), user_id=user.id),
    )
    opened_promo = await _open_deep_promo(update, context, args)
    if not opened_promo:
        await _open_deep_product(update, context, args)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await block_gate(update, context):
        return
    await safe_send(
        update.effective_chat.id,
        "ℹ️ *Help*\n"
        "━━━━━━━━━━━━━━\n"
        "🛍️ */store* — open the Telegram Mini App store\n"
        "🛒 *Buy Product* — to buy an item\n"
        "👤 *Profile* — your details and balance\n"
        "🏦 *Deposit* — add money to your balance\n"
        "🧾 *History* — see your past orders\n"
        "✅ *Support* — contact the admin when you need help",
    )


async def cmd_store(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Launch the Telegram Mini App / Web Store."""
    user = update.effective_user
    if not user:
        return
    if await block_gate(update, context):
        return
    if _user_key_is_disabled("m_store"):
        await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
        return
    store_url = resolve_store_url()

    chat_id = update.effective_chat.id
    rows = []
    if store_url and store_url.startswith("https://"):
        launch_url = append_store_auth(store_url, user.id, ttl=30 * 86400)
        rows.append([
            InlineKeyboardButton(
                "🛒 Open Store (Mini App)",
                web_app=WebAppInfo(url=launch_url)
            )
        ])
        text = (
            "🛒 *Auto Store — Mini App*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "👇 Tap below to open the store. It launches instantly."
        )
    elif store_url and store_url.startswith("http"):
        rows.append([
            InlineKeyboardButton(
                "🌐 Open Web Store",
                url=store_url
            )
        ])
        text = (
            "🛒 *Web Store*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ The store URL is not HTTPS, so Telegram cannot open it as a "
            "Mini App.\n\n"
            "👇 Use the button below to open it in your browser:"
        )
    else:
        # No usable URL at all (nothing saved, and the SMS webhook does
        # not expose a /store prefix). `text` used to stay unbound here
        # and /store crashed with UnboundLocalError — plus an EMPTY
        # InlineKeyboardMarkup is rejected outright by the Bot API.
        rows = [[ib("🏠 Back to Menu", B, ICON["back"],
                    callback_data="menu:main")]]
        text = (
            "🛒 *Auto Store*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ The store link is not configured yet.\n\n"
            "The owner can set it in *Settings → Store URL*."
        )

    if _editable(update):
        await safe_edit(update, text, reply_markup=InlineKeyboardMarkup(rows))
    else:
        await safe_send(chat_id, text, reply_markup=InlineKeyboardMarkup(rows))


# ===============================================================
#  MAIN MENU RENDERERS
# ===============================================================
async def render_main(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    record = db.user(user.id)
    # Send fresh welcome with Reply Keyboard — never delete the old one
    # (deleting the welcome message removes the Reply Keyboard from the screen)
    msg = await safe_send(
        update.effective_chat.id,
        T.welcome(user.first_name or record.get("name"), db.setting("welcome")),
        reply_markup=main_menu_markup(is_admin_full(user.id), user_id=user.id),
    )
    if msg:
        context.user_data["_last_menu_msg_id"] = msg.message_id


def _editable(update: Update) -> bool:
    return update.callback_query is not None


async def show(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    """Route a main-menu action to its panel (works for text + callbacks)."""
    _uid = update.effective_user.id if update.effective_user else None
    if update.callback_query:
        await safe_answer(update)

    btn_key = _USER_ACTION_BTN_KEY.get(action, "")
    if btn_key and _user_key_is_disabled(btn_key):
        if update.callback_query:
            await safe_answer(update, DISABLED_SERVICE_NOTICE, alert=True)
        else:
            await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
        return

    if action == "menu:main":
        clear_state(context, *USER_STATES)
        if _editable(update):
            try:
                await update.callback_query.delete_message()
            except TelegramError:
                pass
        await render_main(update, context)
        return

    if action == "menu:refer":
        record = db.user(update.effective_user.id) or {}
        if not record.get("ref_code"):
            record = await db.register(update.effective_user, ref_by=None, source="telegram_bot")
        ref_code = str(record.get("ref_code") or "").strip()
        try:
            from utils import bot_username as _bot_username
            uname = await _bot_username(context)
        except Exception:
            uname = ""
        ref_link = f"https://t.me/{uname}?start=ref_{ref_code}" if (uname and ref_code) else ""
        try:
            comm_pct = float(db.setting("referral_commission", 5.0) or 0)
        except Exception:
            comm_pct = 5.0
        invited_count = int(record.get("ref_count") or 0)
        if not invited_count:
            uid_i = int(update.effective_user.id)
            invited_count = sum(
                1 for u in (db.data.get("users") or {}).values()
                if isinstance(u, dict) and int(u.get("ref_by") or 0) == uid_i
            )
        await _deliver(
            update,
            T.referral_panel(record, ref_link, comm_pct, db.currency, invited_count=invited_count),
            referral_kb(ref_link),
            parse_mode=HTML,
        )
        return

    if action == "menu:profile":
        show_ref = not _user_key_is_disabled("m_refer")
        try:
            record = await resolve_user_profile(context.bot, update.effective_user.id)
            live = len(db.user_orders(update.effective_user.id, "pending")) + \
                len(db.user_orders(update.effective_user.id, "approved"))
            await _deliver(update, T.profile(record, db.currency, live,
                                             show_referral=show_ref), profile_kb(),
                           parse_mode=HTML)
        except Exception as exc:
            log.exception("menu:profile error: %s", exc)
            try:
                # Fallback: try with raw db record without Telegram API call
                record = db.user(update.effective_user.id) or {}
                live = 0
                try:
                    live = len(db.user_orders(update.effective_user.id, "pending")) + \
                        len(db.user_orders(update.effective_user.id, "approved"))
                except Exception:
                    pass
                await _deliver(update, T.profile(record, db.currency, live,
                                                 show_referral=show_ref), profile_kb(),
                               parse_mode=HTML)
            except Exception as exc2:
                log.exception("menu:profile fallback also failed: %s", exc2)
                await _deliver(update,
                               "⚠️ <b>Profile</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                               "Could not load profile right now. Please try again.",
                               profile_kb(), parse_mode=HTML)
        return

    if action == "menu:orders":
        rows = db.user_orders(update.effective_user.id, limit=20)
        await _deliver(
            update,
            T.order_history(rows, db.currency),
            # empty state still needs a way back to the menu
            order_history_kb(rows) if rows else home_kb(),
            parse_mode=HTML,
        )
        return

    if action in NOOP_MENU_ACTIONS:
        # Proxy Checker screen removed — the button itself stays, but it
        # must not open anything (and must not swallow a text message).
        await safe_answer(update)
        return

    if action == "menu:support":
        settings = db.settings
        await _deliver(
            update,
            # The screen carries the user's own ID: support always asks
            # for it, and hunting it down in the profile was the single
            # most common reason a ticket took three messages to start.
            T.support_panel(settings, update.effective_user.id),
            support_kb(
                settings.get("admin_username") or ADMIN_USERNAME,
            ),
            parse_mode=HTML,
        )
        return

    if action == "menu:promo":
        clear_state(context, "await_promo_code")
        context.user_data["await_promo_code"] = True
        await _deliver(
            update,
            "🎟️ *Promo Code*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Enter your promo code below to redeem your gift balance.\n\n"
            "📌 Each code can only be used once per user.",
            InlineKeyboardMarkup([[
                ib("❌ Cancel", B, ICON["cancel"], callback_data="xcancel:home")
            ]]),
        )
        return

    if action == "menu:deposit":
        # Opening the deposit screen by any route (menu button, back
        # button, force-join gate) means any half-typed deposit is abandoned.
        db.reload()
        clear_state(context, "await_trx")
        methods = db.payment_methods_active()
        if not methods:
            await _deliver(
                update,
                "😔 No payment method is active right now. Please try again once the "
                "admin adds a new method.",
                home_kb(),
            )
            return
        # An unfinished part-payment is surfaced first: the user must be
        # able to finish it instead of starting a brand new deposit.
        partial = db.user_partial_deposit(update.effective_user.id)
        # A claim that has not received a single cent yet is NOT an
        # unfinished part-payment — it is a request the admin has not
        # answered yet. Showing it as 0% (and offering "Pay the remaining")
        # invites a SECOND payment of the same money.
        if partial and not deposit_paid(partial):
            partial = None
        body = T.deposit_methods(db.currency, float(db.setting("min_deposit") or 0))
        # ⚠️ Banner priority — the loudest problem wins the top of the
        # screen: a held amount-mismatch (money is frozen, the user must
        # see why), then an auto-rejected fake TrxID, then the ordinary
        # "finish your part-payment" nudge.
        _uid = update.effective_user.id
        hold = next((d for d in db.deposits
                     if d.get("user_id") == _uid
                     and d.get("status") == "flagged"
                     and d.get("flag_reason") == "underpay"), None)
        fake = next((d for d in db.deposits
                     if d.get("user_id") == _uid
                     and d.get("status") == "rejected"
                     and d.get("flag_reason") == "fake_txid"
                     and not d.get("credited")), None)
        if hold:
            body = T.deposit_hold_banner(hold, deposit_unit(hold)) + "\n\n" + body
        elif fake:
            body = T.deposit_autoreject_banner(fake, deposit_unit(fake)) + "\n\n" + body
        elif partial:
            body = T.deposit_partial_banner(
                partial, deposit_unit(partial)) + "\n\n" + body
        msg = await _deliver(update, body, deposit_methods(methods, partial=partial),
                             context=context)
        _dtrack_delivery(context, update, msg)
        return

    if action == "proxy:open":
        clear_state(context, *USER_STATES)
        context.user_data["await_proxy_check"] = True
        store_url = resolve_store_url()
        _use_webapp = store_url.startswith("https://")
        proxy_url = store_url
        if _use_webapp and _uid:
            try:
                from storage import append_store_auth
                proxy_url = append_store_auth(store_url, _uid, ttl=30 * 86400)
            except Exception:
                proxy_url = store_url
        if "?" in proxy_url:
            proxy_url += "&page=toolsproxy"
        else:
            proxy_url += "?page=toolsproxy"

        markup = proxy_tools_kb(proxy_url=proxy_url, use_webapp=_use_webapp)
        text = (
            "🔍 <b>Proxy Checker &amp; Tools</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "<b>প্রক্সি চেক করার জন্য:</b>\n"
            "• সরাসরি প্রক্সি সেন্ড করুন (<code>IP:PORT</code> বা <code>IP:PORT:USER:PASS</code>)\n"
            "• একাধিক প্রক্সি প্রতি লাইনে ১টি করে দিন অথবা সরাসরি <code>.txt</code> ফাইল সেন্ড করুন\n\n"
            "⚡ <b>Mini App Proxy Checker:</b> ওয়েব মিনি অ্যাপে ফুল স্পিড ও পিং টেস্ট দেখতে নিচের বাটনে চাপুন।\n\n"
            "👇 এখনই প্রক্সি সেন্ড করুন অথবা নিচের অপশন বেছে নিন:"
        )
        await _deliver(update, text, markup, parse_mode=HTML, context=context)
        return

    if action == "country:change":
        clear_state(context, *USER_STATES)
        context.user_data["await_country_proxy"] = True
        text = (
            "🌐 <b>Proxy Country Change (কান্ট্রি পরিবর্তন)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "কাঙ্ক্ষিত কান্ট্রি পরিবর্তন করতে আপনার প্রক্সি পাঠান:\n\n"
            "📌 <b>ফরম্যাট:</b> <code>IP:PORT:USER:PASS</code>\n"
            "• প্রতি লাইনে একটি করে প্রক্সি পেস্ট করুন\n"
            "• অথবা সরাসরি প্রক্সি লিস্টের <code>.txt</code> ফাইল আপলোড করুন\n\n"
            "👇 এখন প্রক্সি পেস্ট করুন অথবা .txt ফাইল সেন্ড করুন:"
        )
        kb = InlineKeyboardMarkup([
            [ib("⛔️ Cancel", R, ICON["no"], callback_data="xcancel:home")]
        ])
        await _deliver(update, text, kb, parse_mode=HTML, context=context)
        return

    if action == "menu:store":
        return await cmd_store(update, context)

    if action == "menu:buy":
        db.reload()
        clear_state(context, "await_qty", "await_bqty")
        cats = [c for c in db.categories if c.get("on", True)]
        if not cats:
            await _deliver(update, "😔 No categories right now. Try again later.",
                            home_kb())
            return
        await _deliver(update, T.category_list(cats), categories(cats))
        return

    if action == "menu:business":
        db.reload()
        clear_state(context, "await_qty", "await_bqty")
        if not db.setting("business_enabled", True):
            await _deliver(update, "💼 Business is currently disabled. Contact support.",
                            home_kb())
            return
        cats = [c for c in db.categories if c.get("on", True)]
        if not cats:
            await _deliver(update, "😔 No categories right now. Try again later.",
                            home_kb())
            return
        try:
            disc = float(db.setting("business_discount") or 0)
        except (TypeError, ValueError):
            disc = 0.0
        await _deliver(
            update,
            f"💼 *Business Bulk*\n━━━━━━━━━━━━━━━━━━━━\n"
            f"🎉 {disc:.0f}% OFF retail price!\n"
            f"📦 Minimum: *{business_min_qty()}* accounts per order\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Select a category for wholesale:",
            business_categories(cats),
        )
        return


async def _deliver(update: Update, text: str, markup=None, context=None, **kwargs):
    """Show a panel — editing the current screen if it came from a button.

    Returns the delivered Message (or None for an in-place edit, where it
    overwrites the screen the callback came from). Callers that track the
    step (the deposit wizard) can capture the id for later deletion.
    """
    if _editable(update):
        await safe_edit(update, text, reply_markup=markup, **kwargs)
        return None
    msg = await safe_send(update.effective_chat.id, text, reply_markup=markup, **kwargs)
    if msg and context is not None:
        context.user_data["_last_menu_msg_id"] = msg.message_id
    return msg


async def _deliver_with_logo(update: Update, text: str, markup=None,
                             logo: str = "", bot=None, **kwargs) -> None:
    """Show a panel WITH the owner's uploaded picture above it.

    Telegram draws a BUTTON's own picture from a premium emoji only — a
    picture can never sit inside the button. It can sit above it: the
    customer then sees the real brand logo (the bKash / Nagad picture the
    owner uploaded) together with the instructions, and knows at once what
    they are paying to.
    """
    data = str(logo or "")
    if data.startswith("data:") and bot is not None:
        try:
            import base64
            from io import BytesIO
            raw = base64.b64decode(data.split(",", 1)[1])
            from utils import premiumize as _premiumize
            _cap, _pm = _premiumize(text, kwargs.get("parse_mode", "Markdown"))
            _kwargs = dict(kwargs)
            _kwargs.pop("parse_mode", None)
            sent = await bot.send_photo(
                update.effective_chat.id, photo=BytesIO(raw),
                caption=_cap, parse_mode=_pm or "Markdown",
                reply_markup=markup, **_kwargs)
            return sent
        except Exception as exc:
            log.warning("logo picture failed (%s) — sending the text", exc)
    return await _deliver(update, text, markup, **kwargs)


# ===============================================================
#  SHOP FLOW
# ===============================================================
async def open_category(update: Update, context: ContextTypes.DEFAULT_TYPE, cat_id: str) -> None:
    cat = db.category(cat_id)
    if not cat:
        await safe_answer(update, "⚠️ The category no longer exists.", alert=True)
        return
    db.reload()
    # If this category has active sub-categories, show them first
    subs = [s for s in db.sub_categories(cat_id) if s.get("on", True)]
    if subs:
        await safe_edit(
            update,
            T.category_header(cat, db.currency),
            reply_markup=sub_categories(cat_id, subs),
        )
        return
    # No sub-categories — show products directly
    items = db.products_by_cat(cat_id, only_on=True)
    await safe_edit(
        update,
        T.category_header(cat, db.currency),
        reply_markup=product_list(cat_id, items, db.currency),
    )


async def open_sub_category(update: Update, context: ContextTypes.DEFAULT_TYPE,
                            cat_id: str, sub_id: str) -> None:
    """Show products filtered by sub-category."""
    cat = db.category(cat_id)
    if not cat:
        await safe_answer(update, "⚠️ The category no longer exists.", alert=True)
        return
    sub = db.sub_category(cat_id, sub_id)
    if not sub:
        await safe_answer(update, "⚠️ Sub-category no longer exists.", alert=True)
        return
    db.reload()
    items = db.products_by_cat(cat_id, only_on=True, sub_cat=sub_id)
    # Header uses the sub-cat face + name
    header_text = T.sub_category_header(cat, sub, db.currency)
    back_cb = f"cat:{cat_id}"
    await safe_edit(
        update,
        header_text,
        reply_markup=product_list(cat_id, items, db.currency, back_cb=back_cb),
    )


async def open_product(update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int) -> None:
    db.reload()
    product = db.product(product_id)
    if not product:
        await safe_answer(update, "⚠️ The product no longer exists.", alert=True)
        return
    mode  = product.get("delivery_mode", "auto")
    stock = product.get("stock", 0)
    # Manual mode — always purchasable regardless of items pool
    if mode == "manual":
        await render_qty(update, context, product, 1)
        return
    # Auto mode — buyable only when there is something to deliver.
    pool_n = len(product.get("items") or [])
    if stock <= 0 or (pool_n <= 0 and not product.get("content")):
        size = data_size_label(product)
        size_line = f"📦 Data size: *{size}*\n" if size else ""
        # When fake stock is enabled and real stock is 0 → show a friendly
        # "restocking soon" message instead of "out of stock" so users don't
        # suspect the fake count.
        if product.get("fake_on") and int(product.get("fake_stock", 0) or 0) > 0:
            await safe_answer(update, "⏳ স্টক রিফিল হচ্ছে, একটু অপেক্ষা করুন!", alert=True)
            cat_id = product.get('cat', '')
            sub_id = product.get('sub_cat', '')
            back_cb = (f"subcat:{cat_id}:{sub_id}" if sub_id else f"cat:{cat_id}")
            await safe_edit(
                update,
                f"{face_text(product.get('emoji'), '📦')} *{esc(product['name'])}*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"{size_line}"
                f"💵 Price: {money(product['price'])} {db.currency}\n"
                f"📝 {esc(product.get('desc') or '—')}\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "⏳ *স্টক রিফিল চলছে...*\n"
                "আমরা দ্রুত স্টক রিফিল করছি। অনুগ্রহ করে কিছুক্ষণ পর আবার চেষ্টা করুন।\n\n"
                "_We are restocking — please try again in a few minutes._",
                reply_markup=InlineKeyboardMarkup([
                    [ib("↩ Back", B, ICON["back"], callback_data=back_cb)]
                ]),
            )
        else:
            await safe_answer(update, "😔 Out of stock!", alert=True)
            cat_id = product.get('cat', '')
            sub_id = product.get('sub_cat', '')
            back_cb = (f"subcat:{cat_id}:{sub_id}" if sub_id else f"cat:{cat_id}")
            await safe_edit(
                update,
                f"{face_text(product.get('emoji'), '📦')} *{esc(product['name'])}*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"{size_line}"
                f"💵 Price: {money(product['price'])} {db.currency}\n"
                f"📝 {esc(product.get('desc') or '—')}\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "😔 *Out of stock!*\n"
                "You can buy it once it is back in stock. Please try again later.",
                reply_markup=InlineKeyboardMarkup([
                    [ib("↩ Back", B, ICON["back"], callback_data=back_cb)]
                ]),
            )
        return
    await render_qty(update, context, product, 1)


async def render_qty(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     product: dict, qty: int) -> None:
    mode  = product.get("delivery_mode", "auto")
    # Auto mode can never promise more than the pool actually holds.
    stock = (len(product.get("items") or []) if mode == "auto"
             else product.get("stock", 0))
    if mode == "manual":
        qty = max(1, qty)  # no upper cap for manual
    else:
        qty = max(1, min(qty, max(stock, 1)))
    balance = db.user(update.effective_user.id).get("balance", 0.0)
    cat_id = product.get("cat", "")
    sub_id = product.get("sub_cat", "")
    back_cb = (f"subcat:{cat_id}:{sub_id}" if sub_id else f"cat:{cat_id}")
    await safe_edit(
        update,
        T.qty_panel(product, qty, product["price"], db.currency, balance),
        reply_markup=qty_keyboard(product["id"], qty, stock, mode=mode, back_cb=back_cb),
    )


# ===============================================================
#  BUSINESS BULK FLOW (same catalogue, wholesale pricing)
# ===============================================================
async def open_bcategory(update: Update, context: ContextTypes.DEFAULT_TYPE, cat_id: str) -> None:
    cat = db.category(cat_id)
    if not cat:
        await safe_answer(update, "Category no longer exists.", alert=True)
        return
    if not db.setting("business_enabled", True):
        await safe_answer(update, "Business is disabled.", alert=True)
        return
    db.reload()
    items = db.products_by_cat(cat_id, only_on=True)
    try:
        disc = float(db.setting("business_discount") or 0)
    except (TypeError, ValueError):
        disc = 0.0
    await safe_edit(
        update,
        f"💼 *Business — {esc(cat.get('name', ''))}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🎉 {disc:.0f}% OFF retail • Min *{business_min_qty()}* pcs\n"
        "Select a product for bulk:",
        reply_markup=business_products(cat_id, items, db.currency, disc),
    )


async def open_bproduct(update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int) -> None:
    product = db.product(product_id)
    if not product:
        await safe_answer(update, "Product no longer exists.", alert=True)
        return
    await render_bqty(update, context, product, business_min_qty())


async def render_bqty(update: Update, context: ContextTypes.DEFAULT_TYPE,
                      product: dict, qty: int) -> None:
    min_q = business_min_qty()
    qty = max(min_q, int(qty or min_q))
    unit_b = business_unit_price(product)
    try:
        retail = float(product.get("price", 0))
    except (TypeError, ValueError):
        retail = 0.0
    total = round(unit_b * qty, 2)
    save = round((retail - unit_b) * qty, 2)
    balance = (db.user(update.effective_user.id) or {}).get("balance", 0.0)
    mode = product.get("delivery_mode", "auto")
    pool_n = len(product.get("items") or []) if mode == "auto" else product.get("stock", 0)
    await safe_edit(
        update,
        f"💼 *Business Bulk*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{face_text(product.get('emoji'), '📦')} *{esc(product['name'])}*\n"
        f"💵 Retail: {money(retail)} {db.currency} → Business: *{money(unit_b)} {db.currency}*\n"
        "➖➖➖➖➖➖➖➖➖\n"
        f"🔢 Quantity: *{qty}* (Min {min_q})\n"
        f"💰 Total: *{money(total)} {db.currency}*\n"
        f"🎉 You save: *{money(save)} {db.currency}*\n"
        f"🏦 Balance: {money(balance)} {db.currency}\n"
        f"📦 Stock: *{pool_n}*\n"
        "━━━━━━━━━━━━━━━━━━━━",
        reply_markup=business_qty_keyboard(product["id"], qty, business_packs(), min_q),
    )


async def place_business_order(update: Update, context: ContextTypes.DEFAULT_TYPE,
                               product_id: int, qty: int) -> None:
    from admin_panel import fulfil_auto_order, send_new_order

    product = db.product(product_id)
    user = update.effective_user
    record = db.user(user.id)
    if not product or product.get("on", True) is False:
        await safe_answer(update, "Product no longer exists.", alert=True)
        return
    if not db.setting("business_enabled", True):
        await safe_answer(update, "Business is disabled.", alert=True)
        return
    min_q = business_min_qty()
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        qty = 0
    if qty < min_q:
        await safe_answer(update, f"Minimum {min_q} pcs for Business!", alert=True)
        await render_bqty(update, context, product, min_q)
        return
    mode = product.get("delivery_mode", "auto")
    tmail_kind = product.get("kind") == "tmail"
    pool_n = len(product.get("items") or [])
    if (mode == "auto" and not tmail_kind
            and pool_n < qty and not product.get("content")):
        await safe_answer(update, f"Only {pool_n} in stock!", alert=True)
        await render_bqty(update, context, product, qty)
        return

    unit_b = business_unit_price(product)
    total = round(unit_b * qty, 2)
    if (record or {}).get("balance", 0) + 1e-9 < total:
        await _deliver(
            update,
            T.insufficient_balance(total, (record or {}).get("balance", 0), db.currency),
            InlineKeyboardMarkup([
                [ib("🏦 Deposit", G, ICON["bank"], callback_data="menu:deposit")],
                [ib("↩ Back", B, ICON["back"], callback_data="menu:business")],
            ]),
        )
        return

    if mode == "auto":
        picked = None if tmail_kind else await db.reserve_auto_items(product_id, qty)
        if not picked and not tmail_kind:
            await safe_answer(update, "Out of stock!", alert=True)
            return
        if not await db.subtract_balance(user.id, total):
            if picked:
                await db.release_auto_items(product_id, picked)
            await safe_answer(update, "Low balance!", alert=True)
            return
        try:
            order = await db.create_order(user.id, product_id, qty)
        except Exception:
            log.exception("business order creation failed for user %s", user.id)
            await db.add_balance(user.id, total)
            if picked:
                await db.release_auto_items(product_id, picked)
            await safe_answer(update, "⚠️ Could not place the order — your balance was refunded.",
                              alert=True)
            return
        # Patch retail pricing with business pricing.
        order["unit"] = unit_b
        order["total"] = total
        order["is_business"] = True
        await db.save()
        clear_state(context, "await_bqty", "await_qty", "await_trx")
        await safe_answer(update, "Business order placed!")
        await _deliver(
            update,
            T.ORDER_PLACED.format(
                order_id=order["id"], invoice=order["invoice"],
                cat=esc(order.get("cat_name") or order.get("cat") or "—"), name=esc(order["name"]) + " (Business)",
                qty=order["qty"], total=money(order["total"]), currency=db.currency,
            ) + "\n\n⚡ *Business Bulk* — delivering now…",
            InlineKeyboardMarkup([
                [ib("🧾 History", B, ICON["note"], callback_data="menu:orders")],
                [ib("💼 More Business", G, ICON["rocket"], callback_data="menu:business")],
            ]),
        )
        try:
            await fulfil_auto_order(context, order, product, picked=picked, admin_id=0)
        except Exception:
            log.exception("business auto delivery failed %s", order["id"])
            # FIX: Only refund if order was NOT already marked delivered.
            db.reload()
            _fresh = db.order(order["id"])
            if _fresh and _fresh.get("status") == "delivered":
                log.warning("business order %s already delivered — skipping refund", order["id"])
            else:
                await db.add_balance(order["user_id"], order["total"])
                await db.set_order_status(order["id"], "rejected")
                if picked:
                    await db.release_auto_items(product_id, picked)
        try:
            await send_new_order(context, order, auto=True)
        except Exception:
            log.exception("send_new_order (business) failed for order %s — delivery OK",
                          order.get("id"))
        return

    # Manual business: admin approves.
    if not await db.subtract_balance(user.id, total):
        await safe_answer(update, "Low balance!", alert=True)
        return
    try:
        order = await db.create_order(user.id, product_id, qty)
    except Exception:
        log.exception("business (manual) order creation failed for user %s", user.id)
        await db.add_balance(user.id, total)
        await safe_answer(update, "⚠️ Could not place the order — your balance was refunded.",
                          alert=True)
        return
    order["unit"] = unit_b
    order["total"] = total
    order["is_business"] = True
    await db.save()
    clear_state(context, "await_bqty", "await_qty", "await_trx")
    await _deliver(
        update,
        f"✅ *Business order placed!*\n━━━━━━━━━━━━━━━━━━━━\n"
        f"🧾 Invoice: `{order['invoice']}`\n📦 {esc(order['name'])} x{order['qty']}\n"
        f"💵 {money(order['total'])} {db.currency}\n\n"
        "📋 *Manual Delivery* — admin will deliver soon.",
        InlineKeyboardMarkup([
            [ib("🧾 History", B, ICON["note"], callback_data="menu:orders")],
            [ib("💼 More Business", G, ICON["rocket"], callback_data="menu:business")],
        ]),
    )
    try:
        await send_new_order(context, order)
    except Exception:
        log.exception("send_new_order (business manual) failed for order %s",
                      order.get("id"))


async def place_order(update: Update, context: ContextTypes.DEFAULT_TYPE,
                      product_id: int, qty: int) -> None:
    from admin_panel import fulfil_auto_order, send_new_order

    product = db.product(product_id)
    user = update.effective_user
    record = db.user(user.id)

    if not product or product.get("on", True) is False:
        await safe_answer(update, "⚠️ The product no longer exists.", alert=True)
        return

    mode  = product.get("delivery_mode", "auto")

    # ---------------------------------------------------------------
    #  TRUSTED MAIL (kind=tmail) — no stock pool. A fresh mailbox is
    #  generated through the admin's mail API the moment they pay.
    # ---------------------------------------------------------------
    if product.get("kind") == "tmail":
        import trusted_mail

        qty = max(1, min(int(qty), trusted_mail.MAX_MAILBOX_PER_ORDER))
        total = round(product["price"] * qty, 2)

        if record["balance"] + 1e-9 < total:
            await _deliver(
                update,
                T.insufficient_balance(total, record["balance"], db.currency),
                InlineKeyboardMarkup([
                    [ib("🏦 Deposit", G, ICON["bank"],
                        callback_data="menu:deposit")],
                    [ib("↩ Back", B, ICON["back"],
                        callback_data="menu:buy")],
                ]),
            )
            return

        if not await db.subtract_balance(user.id, total):
            await safe_answer(update, "💸 Not enough balance!", alert=True)
            return
        try:
            order = await db.create_order(user.id, product_id, qty)
        except Exception:
            # Charged but no order to deliver: give the money straight back.
            log.exception("trusted-mail order creation failed for user %s", user.id)
            await db.add_balance(user.id, total)
            await safe_answer(update, "⚠️ Could not create the order — your balance was refunded.",
                              alert=True)
            return
        clear_state(context, "await_qty", "await_trx")

        await safe_answer(update)
        await _deliver(
            update,
            T.ORDER_PLACED.format(
                order_id=order["id"],
                invoice=order["invoice"],
                cat=esc(order.get("cat_name") or order.get("cat") or "—"),
                name=esc(order["name"]),
                qty=order["qty"],
                total=money(order["total"]),
                currency=db.currency,
            )
            + "\n\n📬 *Trusted Mail* — your email is being created right now…",
            InlineKeyboardMarkup([
                [ib("🧾 History", B, ICON["note"],
                    callback_data="menu:orders")],
                [ib("🛒 Buy More", G, ICON["rocket"],
                    callback_data="menu:buy")],
            ]),
        )
        try:
            await fulfil_auto_order(context, order, product,
                                    picked=None, admin_id=0)
        except Exception:
            log.exception("trusted-mail delivery failed for order %s",
                          order["id"])
            await db.add_balance(order["user_id"], order["total"])
            await db.set_order_status(order["id"], "rejected")
            await safe_send(
                context.bot, order["user_id"],
                "⚠️ *Could not create the email*\n━━━━━━━━━━━━━━\n"
                f"🧾 Invoice: `{order['invoice']}`\n\n"
                "Your money has been refunded. Please try again in a little while.",
                reply_markup=InlineKeyboardMarkup([
                    [ib("✅ Support", R, ICON["ok"],
                        callback_data="menu:support")],
                ]),
            )
            return
        try:
            await send_new_order(context, order, auto=True)
        except Exception:
            log.exception("send_new_order (tmail) failed for order %s — delivery OK",
                          order.get("id"))
        return

    # For manual mode, qty is unbounded; for auto cap at the pool size
    if mode == "auto":
        qty = max(1, min(int(qty), max(len(product.get("items") or []), 1)))
    else:
        qty = max(1, int(qty))

    total = round(product["price"] * qty, 2)

    if record["balance"] + 1e-9 < total:
        await _deliver(
            update,
            T.insufficient_balance(total, record["balance"], db.currency),
            InlineKeyboardMarkup([
                [ib("🏦 Deposit", G, ICON["bank"],
                    callback_data="menu:deposit")],
                [ib("↩ Back", B, ICON["back"], callback_data="menu:buy")],
            ]),
        )
        return

    # ---------------------------------------------------------------
    #  AUTO DELIVERY — reserve the items BEFORE taking any money.
    #
    #  reserve_auto_items() runs under a lock, so when several buyers
    #  tap Confirm on the last item at the same instant only the ones
    #  that actually got an item are charged. Everyone else is told
    #  "out of stock" and keeps their balance.
    # ---------------------------------------------------------------
    if mode == "auto":
        picked = await db.reserve_auto_items(product_id, qty)
        if not picked:
            await safe_answer(update, "😔 Out of stock!", alert=True)
            await _deliver(
                update,
                "😔 *Out of stock!*\n━━━━━━━━━━━━━━\n"
                "Sorry, there is no stock left right now.\n"
                "Your balance is completely untouched — no money was deducted.\n\n"
                "🛒 Please try again once the stock is back.",
                InlineKeyboardMarkup([
                    [ib("↩ Back", B, ICON["back"],
                        callback_data=f"cat:{product.get('cat', '')}")]
                ]),
            )
            return

        if not await db.subtract_balance(user.id, total):
            # refund the reserved items and stop — the buyer is not charged
            await db.release_auto_items(product_id, picked)
            await safe_answer(update, "💸 Not enough balance!", alert=True)
            return
        order = await db.create_order(user.id, product_id, qty)
        clear_state(context, "await_qty", "await_trx")

        # AUTO delivery: don't send a separate "order placed" message —
        # fulfil_auto_order() will send ONE combined message with order
        # details + the delivered items. Sending two messages here caused
        # the double-message bug the user reported.
        await safe_answer(update)
        # Dismiss the quantity screen silently so the chat is clean.
        try:
            if update.callback_query:
                await update.callback_query.delete_message()
        except Exception:
            pass
        try:
            await fulfil_auto_order(context, order, product,
                                    picked=picked, admin_id=0)
        except Exception:  # never leave a paying buyer hanging
            log.exception("auto delivery failed for order %s", order["id"])
            # FIX: Only refund if the order was NOT already marked delivered.
            # post_history() or a late Telegram error can raise AFTER the item
            # was already sent and the DB already says "delivered" — refunding
            # in that case gives away both the item AND the money.
            db.reload()
            fresh_order = db.order(order["id"])
            if fresh_order and fresh_order.get("status") == "delivered":
                log.warning(
                    "order %s already delivered — skipping refund (late exception)",
                    order["id"])
            else:
                await db.add_balance(order["user_id"], order["total"])
                await db.set_order_status(order["id"], "rejected")
                # Put the accounts back: they were popped out of the pool
                # before delivery was attempted, so without this the stock
                # silently vanished while the buyer was refunded.
                await db.release_auto_items(product_id, picked)
                await safe_send(
                    context.bot, order["user_id"],
                    "⚠️ *Delivery failed*\n━━━━━━━━━━━━━━\n"
                    f"🧾 Invoice: `{order['invoice']}`\n\n"
                    "Your money has been refunded. Please contact the admin.",
                    reply_markup=InlineKeyboardMarkup([
                        [ib("✅ Support", R, ICON["ok"],
                            callback_data="menu:support")],
                    ]),
                )
        # FIX: send_new_order (admin notification) must NEVER cause a refund.
        # resolve_user_profile() or db.save() inside it can throw — that must
        # not be treated as a delivery failure when the item is already sent.
        try:
            await send_new_order(context, order, auto=True)
        except Exception:
            log.exception("send_new_order failed for order %s — delivery was OK",
                          order.get("id"))
        return

    # ---------------------------------------------------------------
    #  MANUAL DELIVERY — the admin approves and types the content.
    # ---------------------------------------------------------------
    if not await db.subtract_balance(user.id, total):
        await safe_answer(update, "💸 Not enough balance!", alert=True)
        return
    try:
        order = await db.create_order(user.id, product_id, qty)
    except Exception:
        log.exception("manual order creation failed for user %s", user.id)
        await db.add_balance(user.id, total)
        await safe_answer(update, "⚠️ Could not create the order — your balance was refunded.",
                          alert=True)
        return

    clear_state(context, "await_qty", "await_trx")

    if mode == "manual":
        await _deliver(
            update,
            f"✅ *Order completed!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🧾 Invoice: `{order['invoice']}`\n"
            f"📦 {esc(order['name'])} x{order['qty']}\n"
            f"💵 {money(order['total'])} {db.currency}\n\n"
            "📋 This is a *Manual Delivery* product.\n"
            "The admin will deliver it to you shortly.",
            InlineKeyboardMarkup([
                [ib("🧾 History", B, ICON["note"], callback_data="menu:orders")],
                [ib("🛒 Buy More", G, ICON["rocket"], callback_data="menu:buy")],
            ]),
        )

    try:
        await send_new_order(context, order)
    except Exception:
        log.exception("send_new_order (manual) failed for order %s — order placed OK",
                      order.get("id"))


# ===============================================================
#  DEPOSIT FLOW
# ===============================================================
async def open_pay_rest(update: Update, context: ContextTypes.DEFAULT_TYPE,
                       deposit_id: str) -> None:
    """Continue an unfinished part-payment ("divider").

    The user already sent part of the money; this asks for the TrxID of
    the NEXT instalment and registers it on the SAME deposit row, so the
    full claim is credited in one go when that SMS confirms it.
    """
    user_id = update.effective_user.id
    dep = db.deposit(deposit_id)
    if not dep or dep.get("user_id") != user_id:
        return await safe_answer(update, "⚠️ The deposit could not be found.", alert=True)
    remaining = deposit_remaining(dep)
    if remaining <= 0:
        return await safe_answer(update, "✅ This deposit is already complete.", alert=True)
    clear_state(context, "await_trx")
    context.user_data["await_trx"] = {
        "stage": "rest_txid",
        "deposit_id": dep["id"],
    }
    await safe_edit(
        update,
        T.deposit_rest_ask(dep, deposit_unit(dep)),
        reply_markup=user_cancel_kb("menu:deposit"),
    )


async def submit_rest_txid(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           deposit_id: str, txid: str, photo: str = "") -> None:
    """Register the TrxID of an instalment on an open deposit."""
    user_id = update.effective_user.id
    dep = db.deposit(deposit_id)
    if not dep or dep.get("user_id") != user_id:
        return await safe_send(update.effective_chat.id,
                               "⚠️ The deposit could not be found.")
    remaining = deposit_remaining(dep)
    if remaining <= 0:
        return await safe_send(
            update.effective_chat.id,
            "✅ All the money of this deposit has arrived. Check your balance!",
        )
    # amount=0 → an "unverified" part: the SMS fills in the real number.
    dep = await db.add_deposit_part(dep["id"], txid, 0.0)
    if photo:
        dep = await db.add_deposit_part_photo(dep["id"], photo)
    # The instalment's money may already have arrived — settle it now.
    if await _try_instant_settle(txid):
        return
    clear_state(context, "await_trx", "await_qty")
    await safe_send(update.effective_chat.id,
                    T.deposit_rest_done(dep, deposit_unit(dep)))
    if photo:
        await admin_panel_send_rest(context, dep, photo)


async def admin_panel_send_rest(context: ContextTypes.DEFAULT_TYPE,
                                dep: dict, photo: str) -> None:
    """Tell the admins an instalment screenshot arrived."""
    from admin_panel import send_rest_deposit

    await send_rest_deposit(context, dep, photo)


async def open_deposit_method(update: Update, context: ContextTypes.DEFAULT_TYPE,
                              key: str) -> None:
    method = db.settings.get("payment_methods_config", {}).get(key)
    if not method:
        await safe_answer(update, "⚠️ This payment method is not active.", alert=True)
        return
    clear_state(context, "await_trx")
    context.user_data["await_trx"] = {"method": key, "stage": "amount", "amount": 0.0}
    # 💱 A local wallet (bKash / Nagad / Rocket) asks the amount in TK and
    # checks a taka minimum (the shop's USDT minimum × the dollar rate);
    # the conversion line tells the customer exactly what their balance
    # will gain. Binance Pay keeps the plain USDT phrasing.
    row = _pm_row(key)
    minimum = float(db.setting("min_deposit") or 0)
    if _pm_unit(key) == "TK":
        from storage import usd_to_bdt
        await safe_edit(
            update,
            T.deposit_ask_amount(row, "TK", usd_to_bdt(minimum),
                                 extra=_pm_credit_note(key, usd_to_bdt(minimum))),
            reply_markup=cancel_and_back("xcancel:deposit", "menu:main"),
            parse_mode=HTML,
        )
        return
    await safe_edit(
        update,
        T.deposit_ask_amount(row, db.currency, minimum),
        reply_markup=cancel_and_back("xcancel:deposit", "menu:main"),
        parse_mode=HTML,
    )


def _fitting_partial(user_id: int, amount: float, currency: str = ""):
    """Oldest unfinished claim this amount can continue or finish.

    A user may hold several open claims at once. Money is only absorbed
    when it FITS the remaining claim — an amount bigger than every open
    claim is a genuinely new deposit, and forcing it into an old one
    would silently change what the user asked for.

    💱 The money must also be in the SAME currency: $5 is not the rest
    of a 500 TK claim, so TY (typed for bKash) never lands on a Binance
    row and the other way round. ``currency`` comes from the method the
    customer is paying through ("BDT"/"USD"); empty = no check, which
    keeps the old behaviour for legacy callers.
    """
    if not is_valid_money(amount):
        return None
    for row in db.user_partial_deposits(user_id):
        if currency and deposit_currency(row) != currency:
            continue
        if amount <= deposit_remaining(row) + 1.0:
            return row
    return None


async def _txid_burned(update: Update, txid: str,
                       exclude_id: str = None,
                       context: ContextTypes.DEFAULT_TYPE = None) -> bool:
    """Burn-once guard at the submission gate.

    The first deposit a TrxID lands on burns it for good. A later
    attempt to reuse it is refused HERE, before any request is created —
    the user is told which deposit used it. If this user is simply
    continuing their own open partial claim that already carries the
    TrxID, that row is passed in as ``exclude_id`` and allowed.

    Every refusal is also counted as fraud: the 2nd duplicate attempt
    warns, the 3rd blocks the account automatically (and a TxID that is
    attempted 4 times has its dead rows deleted).
    """
    hits = db.deposits_using_txid(txid, exclude_id=exclude_id)
    if not hits:
        return False
    other = str(hits[0].get("id") or "?")

    # Count the attempt → warn on #2, auto-block on #3.
    verdict = {"action": "reject", "attempts": 0, "blocked": False, "deleted": 0}
    try:
        verdict = await db.txid_fraud_attempt(update.effective_user.id, txid)
    except Exception as exc:
        log.warning("_txid_burned: fraud counter failed: %s", exc)

    text = T.deposit_txid_used(txid, other)
    action = str(verdict.get("action") or "reject")
    if action == "warn":
        text += "\n\n" + T.deposit_txid_warn(
            txid, int(verdict.get("attempts") or 0),
            int(verdict.get("limit") or 3))
    elif action == "block":
        text += "\n\n" + T.deposit_txid_blocked(
            txid, int(verdict.get("attempts") or 0),
            int(verdict.get("limit") or 3),
            int(verdict.get("deleted") or 0))

    await safe_send(update.effective_chat.id, text, parse_mode=HTML)

    # Blocked → send the standing block notice right away (Support is the
    # only screen that stays open for them).
    if verdict.get("blocked"):
        if context is not None:
            try:
                clear_state(context, *USER_STATES)
            except Exception:
                pass
        try:
            await safe_send(update.effective_chat.id, BLOCKED_NOTICE,
                            reply_markup=block_notice_kb())
        except Exception as exc:
            log.warning("_txid_burned: block notice failed: %s", exc)
    return True


async def _try_instant_settle(txid: str):
    """Settle a deposit the moment its money is already known to exist.

    Covers "payment first, request later": the SMS hit the webhook before
    the user finished submitting the claim, so the payment is remembered
    in the recent-payments pool. If it is still inside the grace window,
    running it through the engine right now credits the balance instantly
    (the engine also sends the user/admin messages itself).
    """
    grace = float(db.setting("late_claim_minutes", 1440) or 1440)
    parsed = await db.take_recent_payment(txid, grace_minutes=grace)
    if not parsed:
        return None
    try:
        from payments.sms_webhook import process_sms
        return await process_sms(parsed)
    except Exception as exc:
        print(f"[warn] instant settle failed for TxID={txid}: {exc}")
        return None


async def submit_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         method_key: str, amount: float, txid: str,
                         photo: str = "") -> None:
    from admin_panel import send_new_deposit

    record = db.user(update.effective_user.id)
    method_info = db.settings.get("payment_methods_config", {}).get(method_key, {})
    method_name = method_info.get("name", method_key)

    # A claim of 0.00 is a request no admin can approve, and it tells the
    # customer they paid nothing — so it is refused at the door, whatever
    # path led here.
    if not is_valid_money(amount) or amount <= 0:
        clear_state(context, "await_trx", "await_qty")
        await safe_send(
            update.effective_chat.id,
            "⚠️ Please type the AMOUNT first, then send the "
            f"{_trx_word(method_key)} and the screenshot.",
        )
        return

    # Safety net for the divider: the user has an unfinished deposit and
    # sent money for the rest of it. Attaching this TrxID to that
    # deposit instead of opening a second row is the difference between
    # "the claim completes on one SMS" and "two deposits, one stuck
    # forever". Only amounts that FIT a remaining claim are absorbed —
    # anything bigger is a genuinely new deposit.
    partial = _fitting_partial(record["id"], amount,
                               currency=_pm_currency(method_key))
    if partial:
        dep = await db.add_deposit_part(partial["id"], txid, 0.0)
        if photo:
            dep = await db.add_deposit_part_photo(dep["id"], photo)
        # The instalment's money may have arrived before the user typed the
        # TrxID — settle it on the spot instead of leaving it unverified.
        if await _try_instant_settle(txid):
            return
        clear_state(context, "await_trx", "await_qty")
        await safe_send(update.effective_chat.id, T.deposit_rest_done(dep, deposit_unit(dep)))
        await send_new_deposit(context, dep, record["id"])
        return

    deposit = await db.create_deposit(
        record["id"], method_name, amount, txid, photo,
        currency=str(_pm_row(method_key).get("currency") or "USD").upper())

    # Hard duplicate guard — create_deposit returns a sentinel when the
    # TrxID is already burned. Reject immediately, never open the claim.
    if not deposit.get("id"):
        clear_state(context, "await_trx", "await_qty")
        dup_of = deposit.get("duplicate_of", "")
        fraud = deposit.get("fraud") or {}
        text = (
            f"❌ *এই TrxID আগেই ব্যবহার হয়ে গেছে!*\n\n"
            f"🚫 `{txid}` এই Transaction ID দিয়ে আগে একটি deposit করা হয়েছে।\n"
            f"একই TrxID দিয়ে দ্বিতীয়বার deposit করা যাবে না।\n\n"
            f"অন্য একটি valid TrxID দিয়ে আবার চেষ্টা করুন।"
        )
        action = str(fraud.get("action") or "")
        if action == "warn":
            text += "\n\n" + T.deposit_txid_warn(
                txid, int(fraud.get("attempts") or 0),
                int(fraud.get("limit") or 3))
        elif action == "block":
            text += "\n\n" + T.deposit_txid_blocked(
                txid, int(fraud.get("attempts") or 0),
                int(fraud.get("limit") or 3),
                int(fraud.get("deleted") or 0))
        await safe_send(update.effective_chat.id, text)
        if fraud.get("blocked"):
            try:
                await safe_send(update.effective_chat.id, BLOCKED_NOTICE,
                                reply_markup=block_notice_kb())
            except Exception:
                pass
        return
    # "Payment first, request later": if this exact payment already arrived
    # (within the grace window) the engine settles it now — balance lands
    # instantly and the approval message follows from the engine itself.
    if await _try_instant_settle(txid):
        try:
            await send_new_deposit(context, deposit, update.effective_user.id)
        except Exception as _e:
            log.warning("submit_deposit: send_new_deposit failed: %s", _e)
        return
    clear_state(context, "await_trx", "await_qty")
    msg = await safe_send(
        update.effective_chat.id,
        T.deposit_received(
            deposit,
            "TK" if deposit_currency(deposit) == "BDT" else db.currency,
            extra=_pm_credit_note(method_key, deposit["amount"])),
        parse_mode=HTML,
    )
    # Remember where the "waiting for approval" screen lives so the
    # approve/reject decision (bot admin, web admin or the SMS
    # auto-settle) can remove it once the verdict is out.
    if msg:
        deposit["waiting_msg_id"] = int(getattr(msg, "message_id", 0) or 0)
        deposit["waiting_chat_id"] = int(update.effective_chat.id)
        try:
            await db.save()
        except Exception:
            pass
    try:
        await send_new_deposit(context, deposit, update.effective_user.id)
    except Exception as _e:
        log.warning("submit_deposit: send_new_deposit failed after clear: %s", _e)


def _largest_photo_file_id(message) -> str:
    """Telegram keeps a picture at several sizes; the LAST entry is the
    original full-resolution file. Storing only that id means the admin
    always sees a readable screenshot, not a 90px thumbnail."""
    photos = getattr(message, "photo", None) or []
    if photos:
        return photos[-1].file_id
    doc = getattr(message, "document", None)
    mime = (getattr(doc, "mime_type", "") or "").lower()
    if doc is not None and mime.startswith("image/"):
        return doc.file_id
    return ""


async def on_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Photo / image-document handler.

    The bot registered NO media handler at all, so a user who sent the
    payment screenshot got complete silence: Telegram delivered the
    update, nothing matched the filter, and the deposit flow stalled with
    no way forward. This is the step that was missing.
    """
    message = update.message

    # An ADMIN attaching a photo to a broadcast must never be mistaken
    # for a customer payment screenshot — the wizard is waiting for it.
    if (is_admin_full(update.effective_user.id)
            and (context.user_data.get("adm") or {}).get("step") == "broadcast_photo"):
        from admin_panel import on_admin_media
        return await on_admin_media(update, context)

    # Blocked users: the notice and nothing else. The gate also drops any
    # half-open deposit wizard left behind.
    if await block_gate(update, context):
        return

    # Check if a text document (.txt) was uploaded for proxy checking or country change
    doc = getattr(message, "document", None)
    if doc:
        file_name = (getattr(doc, "file_name", "") or "").lower()
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if file_name.endswith(".txt") or mime.startswith("text/"):
            try:
                tg_file = await doc.get_file()
                file_bytes = await tg_file.download_as_bytearray()
                content = file_bytes.decode("utf-8", errors="ignore")
                lines = [l.strip() for l in content.splitlines() if l.strip()]
                if context.user_data.get("await_country_proxy"):
                    if _user_key_is_disabled("m_country"):
                        clear_state(context, "await_country_proxy", "await_country_code")
                        return await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
                    if not lines:
                        return await safe_send(update.effective_chat.id, "❌ ফাইলটি খালি! প্রক্সি থাকা .txt ফাইল দিন।")
                    context.user_data["temp_proxies"] = lines
                    clear_state(context, "await_country_proxy")
                    context.user_data["await_country_code"] = True
                    sample_part = f"\nপ্রথম প্রক্সি: <code>{esc(lines[0])}</code>\n" if lines else ""
                    text_resp = (
                        f"✅ <b>{len(lines)} টি প্রক্সি ফাইল থেকে রিসিভ হয়েছে!</b>{sample_part}\n"
                        f"🌍 <b>কাঙ্ক্ষিত কান্ট্রি কোড লিখুন</b> (যেমন: <code>US</code>, <code>GB</code>, <code>CA</code>, <code>DE</code>, <code>FR</code>, <code>JP</code>):\n"
                        f"অথবা নিচের বাটনগুলো থেকে সরাসরি সিলেক্ট করুন 👇"
                    )
                    return await safe_send(update.effective_chat.id, text_resp, reply_markup=country_pick_keyboard(), parse_mode=HTML)
                elif context.user_data.get("await_proxy_check"):
                    if _user_key_is_disabled("m_proxy"):
                        clear_state(context, "await_proxy_check")
                        return await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
                    return await process_proxy_check(update, context, content)
            except Exception as f_exc:
                log.warning("failed to download txt proxy doc: %s", f_exc)

    state = context.user_data.get("await_trx") or {}
    file_id = _largest_photo_file_id(message)

    if not file_id:
        # A sticker / video / audio arrived while a deposit was open.
        if state:
            await safe_send(
                update.effective_chat.id,
                "📸 This is not a picture. Send the *payment screenshot*, "
                "or write `/cancel`.",
            )
        return

    # The instalment screenshot arrived before its TrxID — keep the picture
    # so the user never has to send it twice.
    if state.get("stage") == "rest_txid" and state.get("deposit_id"):
        dep = db.deposit(state["deposit_id"])
        if not dep:
            clear_state(context, "await_trx")
            return await safe_send(update.effective_chat.id,
                                   "⚠️ The deposit could not be found.")
        context.user_data["await_trx"] = {
            "stage": "rest_txid",
            "deposit_id": dep["id"],
            "photo": file_id,
        }
        return await safe_send(
            update.effective_chat.id,
            f"✅ Screenshot received!\n"
            f"💰 Remaining payment: *{money(deposit_remaining(dep))} "
            f"{deposit_unit(dep)}*\n\n"
            "📨 Now just send the **TrxID** — no screenshot needed.",
            reply_markup=user_cancel_kb("menu:deposit"),
        )

    # ---- divider: screenshot for the instalment ----
    if state.get("stage") == "rest_shot":
        return await submit_rest_txid(update, context,
                                      state.get("deposit_id"),
                                      state.get("txid", ""), file_id)

    # ---- deposit flow ----
    if state.get("method"):
        method_key = state["method"]
        amount = state.get("amount") or 0.0
        txid = state.get("txid") or ""

        if not txid:
            if state.get("stage") == "amount" and amount <= 0:
                # The picture arrived BEFORE the amount was typed. A claim
                # of 0.00 is a request the admin can never approve, and the
                # customer would be told they paid nothing — so the amount
                # is asked for first and the picture is kept.
                context.user_data["await_trx"] = {
                    "method": method_key,
                    "stage": "amount",
                    "amount": 0.0,
                    "photo": file_id,
                }
                await safe_send(
                    update.effective_chat.id,
                    "📸 Screenshot received — but I still need the AMOUNT.\n"
                    f"💵 How much do you want to deposit? (minimum "
                    f"{money(float(db.setting('min_deposit') or 0))} "
                    f"{_pm_unit(method_key)})",
                    reply_markup=user_cancel_kb("xcancel:deposit"),
                )
                return
            # Screenshot arrived before the TrxID — ask for the missing
            # part but KEEP the picture so nothing has to be re-sent.
            context.user_data["await_trx"] = {
                "method": method_key,
                "stage": "txid",
                "amount": amount,
                "photo": file_id,
            }
            await safe_send(
                update.effective_chat.id,
                f"✅ Screenshot received!\n"
                f"💰 Amount: *{money(amount)} {_pm_unit(method_key)}*\n\n"
                f"📨 Now just send the **{_trx_word(method_key)}** — no screenshot needed.",
                reply_markup=user_cancel_kb("xcancel:deposit"),
            )
            return

        # The screenshot landed — the screenshot prompt and the user's
        # own picture both leave the conversation now.
        await _dclear(context)
        try:
            if update.message:
                await update.message.delete()
        except Exception:
            pass
        return await submit_deposit(update, context, method_key, amount, txid, file_id)

    # ---- admin DB import (a .json sent outside the wizard) ----
    if (context.user_data.get("adm") or {}).get("step") == "import_db":
        from admin_panel import on_db_document

        return await on_db_document(update, context)

    # ---- No active deposit flow — silently ignore the picture. ----
    # A user who randomly sends a photo outside deposit flow should NOT get
    # a "Picture received" message — that is confusing and out of context.
    # Just drop it quietly. The correct flow is Deposit → pay → send screenshot.
    return


async def on_other_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Sticker / video / voice / anything else non-text.

    Without this the bot stayed completely silent, which reads as broken.
    """
    # Blocked users: only Support passes.
    if await block_gate(update, context):
        return

    if (context.user_data.get("adm") or {}).get("step") == "import_db":
        from admin_panel import on_db_document

        return await on_db_document(update, context)

    state = context.user_data.get("await_trx") or {}
    if state.get("method"):
        hint = ("📸 This is not a picture. Send the *payment screenshot*."
                if state.get("stage") == "shot"
                else "📎 I did not understand. Send a text or a picture.")
        await safe_send(update.effective_chat.id, hint + "\n/cancel")
        return

    await safe_send(
        update.effective_chat.id,
        "ℹ️ This kind of file cannot be used here. Pick an option from the menu 👇",
    )


# ===============================================================
#  TEXT ROUTER
# ===============================================================
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    if not text:
        return

    # BLOCKED-USER GATE: notice + support button only.
    if await block_gate(update, context, menu_action(text) or ""):
        return

    # 0) OTP forwarding flow
    if context.user_data.get("await_otp"):
        order_id = context.user_data.pop("await_otp")
        from storage import admin_id_list

        admins = admin_id_list()
        # The old code always sent to config.ADMIN_ID, which is 0 on most
        # installs — the send threw, the exception was swallowed with
        # `pass`, and the user was still told the request had been sent.
        if not admins:
            await safe_send(
                update.effective_chat.id,
                "⚠️ The OTP request could not be sent — no admin is set. "
                "Please contact support.",
            )
            return
        body = (
            f"🔑 OTP Request\n"
            f"Order: {order_id}\n"
            f"User: {update.effective_user.id}\n"
            f"OTP: {text}"
        )
        sent = False
        from utils import premiumize as _premiumize
        _body, _pm = _premiumize(body, "Markdown")
        for admin in admins:
            try:
                await context.bot.send_message(
                    chat_id=admin, text=_body, parse_mode=_pm or "Markdown")
                sent = True
            except Exception:
                continue
        # TODO: Replace admin-forward with IMAP backend to auto-fetch OTP from email inbox.
        await safe_send(
            update.effective_chat.id,
            ("✅ Your OTP request was sent to the admin." if sent
             else "⚠️ The OTP request could not be sent. Please contact support."),
        )
        return

    # 1) Business custom quantity flow (minimum enforced)
    if context.user_data.get("await_bqty"):
        pid = context.user_data.get("await_bqty")
        product = db.product(pid) if isinstance(pid, int) else None
        if not product:
            clear_state(context, "await_bqty")
            await safe_send(update.effective_chat.id, "Product no longer exists.")
            return
        if not text.replace(",", "").strip().isdigit() or int(float(text.replace(",", "").strip())) <= 0:
            await safe_send(update.effective_chat.id,
                            f"Enter a valid number (minimum {business_min_qty()}).")
            return
        qty = int(float(text.replace(",", "").strip()))
        min_q = business_min_qty()
        if qty < min_q:
            await safe_send(update.effective_chat.id,
                            f"⚠️ Minimum {min_q} pcs for Business! You sent {qty}.")
            return
        clear_state(context, "await_bqty")
        fake = _FakeCallback(update, f"bok:{product['id']}:{qty}")
        await place_business_order(fake, context, product["id"], qty)
        return

    # 1b) Custom quantity flow (retail)
    if context.user_data.get("await_qty"):
        return await _handle_quantity(update, context, text)

    # 2) Deposit flow (TrxID)
    if context.user_data.get("await_trx"):
        return await _handle_trxid(update, context, text)

    # 2c) Promo code input
    if context.user_data.get("await_promo_code"):
        clear_state(context, "await_promo_code")
        if _user_key_is_disabled("u_promo"):
            return await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
        code = text.strip().upper()
        try:
            pc = await db.use_promo_code(code, update.effective_user.id)
            await _deliver(
                update,
                f"✅ *Promo code applied!*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🎟️ Code: `{pc['code']}`\n"
                f"💰 Added: *{pc['amount']} {db.currency}*\n\n"
                "Your balance has been updated.",
                home_kb(),
            )
        except ValueError as exc:
            await _deliver(
                update,
                str(exc),
                InlineKeyboardMarkup([[
                    ib("↩ Back", B, ICON["back"], callback_data="menu:main")
                ]]),
            )
        return

    # 2d) Proxy Checker input
    if context.user_data.get("await_proxy_check"):
        if _user_key_is_disabled("m_proxy"):
            clear_state(context, "await_proxy_check")
            return await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
        return await process_proxy_check(update, context, text)

    # 2e) Country change: proxy input
    if context.user_data.get("await_country_proxy"):
        if _user_key_is_disabled("m_country"):
            clear_state(context, "await_country_proxy", "await_country_code")
            return await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        if not lines:
            await safe_send(update.effective_chat.id, "❌ কোনো প্রক্সি পাওয়া যায়নি! সঠিক ফরম্যাটে (IP:PORT:USER:PASS) প্রক্সি দিন।")
            return
        context.user_data["temp_proxies"] = lines
        clear_state(context, "await_country_proxy")
        context.user_data["await_country_code"] = True
        sample_part = f"\nপ্রথম প্রক্সি: <code>{esc(lines[0])}</code>\n" if lines else ""
        text_resp = (
            f"✅ <b>{len(lines)} টি প্রক্সি রিসিভ হয়েছে!</b>{sample_part}\n"
            f"🌍 <b>কাঙ্ক্ষিত কান্ট্রি কোড বা নাম লিখুন</b> (যেমন: <code>US</code>, <code>GB</code>, <code>CA</code>, <code>DE</code>, <code>FR</code>, <code>JP</code>):\n"
            f"অথবা নিচের বাটনগুলো থেকে সরাসরি সিলেক্ট করুন 👇"
        )
        return await safe_send(update.effective_chat.id, text_resp, reply_markup=country_pick_keyboard(), parse_mode=HTML)

    # 2f) Country change: target country code input
    if context.user_data.get("await_country_code"):
        if _user_key_is_disabled("m_country"):
            clear_state(context, "await_country_proxy", "await_country_code")
            return await safe_send(update.effective_chat.id, DISABLED_SERVICE_NOTICE)
        target_code = text.strip().upper()
        return await process_country_change(update, context, target_code)

    # 3) Persistent menu buttons
    # The face is owner-editable, so the label (emoji stripped) decides
    # which route a tap opens — a changed emoji can never dead-end a button.
    action = menu_action(text)
    if action in NOOP_MENU_ACTIONS:
        # Deliberately silent: no screen, no message, no menu churn.
        return
    if action:
        if update.message:
            try:
                await update.message.delete()
            except Exception:
                pass
        old_menu = context.user_data.pop("_last_menu_msg_id", None)
        if old_menu and update.effective_chat:
            try:
                await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=old_menu)
            except Exception:
                pass
        if action == "menu:admin":
            from admin_panel import open_admin_panel
            return await open_admin_panel(update, context)
        fake = _FakeCallback(update, action)
        return await show(fake, context, action)

    # 4) Custom buttons added via the Visual Bot Keyboard Layout Builder
    try:
        from keyboards import match_custom_button
        db.reload()
        cust = match_custom_button(text)
    except Exception:
        cust = None
    if cust:
        c_kind = str(cust.get("kind") or "reply")
        c_lbl = str(cust.get("label") or "Button").strip()
        c_em = str(cust.get("emoji") or "").strip()
        c_val = str(cust.get("value") or "").strip()
        head = f"{c_em} {c_lbl}".strip() if c_em else c_lbl
        if c_kind == "url" and c_val:
            markup = InlineKeyboardMarkup([
                [InlineKeyboardButton(text=f"Open {c_lbl}", url=c_val)],
                [ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")],
            ])
            return await safe_send(update.effective_chat.id, f"*{head}*\nTap below to open:", reply_markup=markup)
        msg_body = c_val or f"*{head}*"
        return await safe_send(update.effective_chat.id, msg_body, reply_markup=home_kb())

    await safe_send(update.effective_chat.id, T.NO_INPUT)


async def _handle_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           text: str) -> None:
    product = db.product(context.user_data["await_qty"])
    if not product:
        clear_state(context, "await_qty")
        await safe_send(update.effective_chat.id, "⚠️ The product no longer exists.")
        return
    if not text.isdigit() or int(text) <= 0:
        await safe_send(update.effective_chat.id, "⚠️ Please type a valid number (like: 2)")
        return
    mode  = product.get("delivery_mode", "auto")
    # Auto mode is capped by the real pool, not the stock counter.
    stock = (len(product.get("items") or []) if mode == "auto"
             else product.get("stock", 0))
    if mode == "manual":
        qty = max(1, int(text))  # no stock cap for manual mode
    else:
        qty = min(int(text), max(stock, 1))
        if int(text) > stock:
            await safe_send(
                update.effective_chat.id,
                f"⚠️ Only {stock} in stock. It has been set to that.",
            )
    clear_state(context, "await_qty")
    fake = _FakeCallback(update, f"qok:{product['id']}:{qty}")
    await place_order(fake, context, product["id"], qty)


def _pm_row(key: str) -> dict:
    """The payment-method row the customer picked, with the transaction
    reference wording/shape filled from config when the row predates it."""
    row = dict((db.settings.get("payment_methods_config") or {}).get(key) or {})
    from config import DEPOSIT_METHODS as _DM
    dflt = _DM.get(key) or {}
    if not str(row.get("trx_label") or "").strip():
        row["trx_label"] = dflt.get("trx_label")
    if not row.get("trx_digits"):
        row["trx_digits"] = dflt.get("trx_digits")
    # 💱 bKash / Nagad / Rocket take taka; Binance Pay takes the shop
    # currency. The stored row predating the field picks up the default.
    if not str(row.get("currency") or "").strip():
        row["currency"] = str(dflt.get("currency") or "USD").upper()
    # The plain brand emoji of the config: it is the fallback character of
    # a Premium logo id (the logo the owner pasted) and the face used when
    # the owner set no emoji at all.
    row.setdefault("emoji_plain", dflt.get("emoji") or "💳")
    return row


def _pm_credit_note(key: str, amount: float) -> str:
    """The conversion line shown to the customer of a local wallet.

    "You send 500 TK → you are credited $3.94 USDT (rate: $1 = 127 TK)".
    Empty for methods that already take the shop currency (1:1, nothing
    to explain).

    The currency is the owner's setting and the line lands inside an HTML
    message, so it is escaped here — a "&" in the currency would break
    the whole screen ("can't parse entities").
    """
    if _pm_currency(key) != "BDT":
        return ""
    from storage import bdt_to_usd, dollar_rate
    from utils import esc_html
    rate_str = f"{dollar_rate():g}"
    return (f"⇄ {money(amount)} TK → credited as "
            f"{esc_html(bdt_to_usd(amount))} {esc_html(db.currency)} "
            f"(rate: $1 = {rate_str} TK)")


def _pm_unit(key: str) -> str:
    """The money label the CUSTOMER reads for this method: "TK" for the
    local wallets, the shop currency for everything else."""
    return "TK" if _pm_currency(key) == "BDT" else db.currency


def _pm_currency(key: str) -> str:
    """The currency a method's money is paid in: "BDT" or "USD"."""
    return str(_pm_row(key).get("currency") or "USD").strip().upper()


def _trx_word(key: str) -> str:
    """What this method calls its reference: "TrxID", or Binance Pay's
    "Binance Pay Order ID"."""
    return str(_pm_row(key).get("trx_label") or "").strip() or "TrxID"


def _trx_shape_ok(key: str, txid: str) -> bool:
    """Does the pasted reference fit this method's expected shape?

    Only a method that declares a digit range is checked (Binance Pay's
    18–20 digit Order ID). A long alphanumeric hash is accepted as an
    honest fallback so a legitimate payment is never refused on format.
    """
    d = _pm_row(key).get("trx_digits")
    if not (isinstance(d, (list, tuple)) and len(d) == 2):
        return True
    lo, hi = int(d[0]), int(d[1])
    core = "".join(txid.split())
    if core.isdigit() and lo <= len(core) <= hi:
        return True
    return bool(core) and len(core) >= 16 and core.isalnum()


async def _handle_trxid(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Deposit flow: amount -> TrxID -> screenshot -> admin approval.

    The screenshot step did not exist before, so the bot asked for a
    TrxID, took it, and told the user it was "sent to the admin" while the
    admin had nothing at all to verify the payment against.
    """
    state = context.user_data["await_trx"]

    # ---- divider: TrxID of the next instalment ----
    if state.get("stage") == "rest_txid":
        txid = text.strip()
        if len(txid) < 4:
            await safe_send(
                update.effective_chat.id,
                "⚠️ That TrxID does not look right. Send it again (at least 4 characters).",
            )
            return
        dep = db.deposit(state.get("deposit_id"))
        if not dep:
            clear_state(context, "await_trx")
            return await safe_send(update.effective_chat.id,
                                   "⚠️ The deposit could not be found.")
        if deposit_remaining(dep) <= 0:
            clear_state(context, "await_trx")
            return await safe_send(
                update.effective_chat.id,
                "✅ All the money of this deposit has arrived. Check your balance!",
            )
        # Instalments are new money too — the burn-once rule applies
        # with this very claim as the only permitted home for its TrxID.
        if await _txid_burned(update, txid, exclude_id=dep["id"],
                               context=context):
            return
        # A screenshot sent before the TrxID is already in hand.
        photo = state.get("photo") or ""
        if photo:
            return await submit_rest_txid(update, context, dep["id"],
                                          txid, photo)
        await db.add_deposit_part(dep["id"], txid, 0.0)
        context.user_data["await_trx"] = {
            "stage": "rest_shot",
            "deposit_id": dep["id"],
            "txid": txid,
        }
        return await safe_send(
            update.effective_chat.id,
            T.deposit_rest_txid_ok(dep, txid, deposit_unit(dep)),
            reply_markup=user_cancel_kb("menu:deposit"),
        )

    minimum = float(db.setting("min_deposit") or 0)
    method_key = state.get("method")
    amount_in = state.get("amount") or 0.0

    # ---- divider: waiting for the instalment screenshot ----
    # The user typed something instead of sending the picture. Do not
    # crash on the missing "method" key — just point them back.
    if state.get("stage") == "rest_shot":
        await safe_send(
            update.effective_chat.id,
            "📸 At this step send the *payment screenshot*, "
            "or write `/cancel` to skip.",
            reply_markup=user_cancel_kb("menu:deposit"),
        )
        return

    if not method_key:
        clear_state(context, "await_trx")
        await safe_send(update.effective_chat.id, "⚠️ Please start the request again.")
        return

    # ---- stage 2: TrxID ----
    # ("paid" = the customer skipped the Payment Done button and typed the
    # reference straight away — we take it, nobody is ever stuck.)
    if state.get("stage") in ("paid", "txid"):
        txid = text.strip()
        if len(txid) < 4:
            await safe_send(
                update.effective_chat.id,
                "⚠️ That TrxID does not look right. Send it again (at least 4 characters).",
            )
            return
        # A method that declares a reference shape (Binance Pay's 18–20
        # digit Order ID) must be given one — asked for again BEFORE any
        # record is created, so a malformed reference never builds a claim.
        if not _trx_shape_ok(method_key, txid):
            _lbl = _trx_word(method_key)
            _d = _pm_row(method_key).get("trx_digits")
            _rng = (f"{_d[0]}–{_d[1]} digits"
                    if isinstance(_d, (list, tuple)) and len(_d) == 2
                    else "correct")
            await safe_send(
                update.effective_chat.id,
                f"⚠️ **{_lbl}** does not look right.\n"
                f"Send the **{_lbl}** shown on the payment success screen ({_rng}).\n"
                "Please send it again.",
                reply_markup=user_cancel_kb("xcancel:deposit"),
            )
            return
        # Burn-once: a TrxID the system has already seen cannot build a
        # new claim. If this one amount can continue the user's own open
        # partial claim, that row is the one allowed home for it.
        exclude = None
        partial = _fitting_partial(update.effective_user.id, amount_in,
                                   currency=_pm_currency(method_key))
        if partial:
            exclude = partial.get("id")
        if await _txid_burned(update, txid, exclude_id=exclude,
                               context=context):
            return
        # A screenshot sent BEFORE the TrxID is already in hand.
        pending_photo = state.get("photo") or ""
        if pending_photo:
            await _dclear(context)
            try:
                if update.message:
                    await update.message.delete()
            except Exception:
                pass
            return await submit_deposit(update, context, method_key,
                                        amount_in, txid, pending_photo)

        # TrxID accepted — the "Payment marked as done!" prompt and the
        # user's own TrxID message both leave the conversation.
        await _dclear(context)
        try:
            if update.message:
                await update.message.delete()
        except Exception:
            pass
        context.user_data["await_trx"] = {
            "method": method_key,
            "stage": "shot",
            "amount": amount_in,
            "txid": txid,
        }
        msg = await safe_send(
            update.effective_chat.id,
            T.deposit_ask_screenshot(),
            reply_markup=user_cancel_kb("xcancel:deposit"),
        )
        _dtrack(context, update.effective_chat.id, getattr(msg, "message_id", None))
        return

    # ---- the customer was asked for the SCREENSHOT ----
    # Any TEXT typed here must NOT be read as an amount: that would throw
    # away the TrxID they already sent and ask them to pay a second time.
    if state.get("stage") == "shot":
        await safe_send(
            update.effective_chat.id,
            "📸 Please send the *payment screenshot* (a picture), "
            "or type /cancel.",
            reply_markup=user_cancel_kb("xcancel:deposit"),
        )
        return

    # ---- stage 1: amount ----
    cleaned = text.replace(",", "")
    try:
        amount = float(cleaned)
    except ValueError:
        amount = 0.0
    # float("inf") and float("nan") both parse fine, and `inf < minimum` is
    # False — so they slip past the check and json.dump then writes the
    # non-standard `Infinity` token into database.json.
    #
    # The minimum does NOT apply to the rest of a part-payment: a claim of
    # 1000 whose remaining 500 is below min_deposit would otherwise be
    # impossible to finish.
    #
    # 💱 A local wallet measures the money in TK — the customer types the
    # taka he will send, so the minimum is the shop's USDT minimum × the
    # dollar rate (e.g. $1 minimum at 127 TK/$ = 127 TK).
    method_key = state.get("method")
    is_bdt = bool(method_key) and _pm_unit(method_key) == "TK"
    minimum = float(db.setting("min_deposit") or 0)
    if is_bdt:
        from storage import usd_to_bdt
        minimum = usd_to_bdt(minimum)
    settling_rest = _fitting_partial(update.effective_user.id, amount,
                                     currency=_pm_currency(method_key)) is not None
    if not is_valid_money(amount) or (amount < minimum and not settling_rest):
        await safe_send(
            update.effective_chat.id,
            f"⚠️ Please type a valid amount. "
            f"Minimum: {money(minimum)} {_pm_unit(method_key)}",
        )
        return

    # The amount itself is gone from the chat the moment it is accepted:
    # the customers' typed number is as private as their TrxID, and the
    # wizard removes every message that led into the payment screen.
    try:
        if update.message:
            await update.message.delete()
    except Exception:
        pass

    # ── Auto-payment gateway: a payment session instead of the manual flow ──
    # Never for a part-payment: the money has to land on the SAME deposit
    # row, and a gateway session opens its own row (auto-approved separately).
    #
    # EVERY wallet with a real merchant API works the same way here:
    # bKash PGW, Nagad PGW, Rocket (through an acquirer) and Binance Pay.
    # ONE code path, so a new wallet never needs new deposit logic.
    gateway_key = ""
    if not settling_rest:
        try:
            from payments.gateways import GATEWAY_METHOD, gateway_for
            from payments.settlement import callback_url, is_enabled
            cls = gateway_for(method_key)
            if cls and is_enabled(method_key):
                gkey = next((k for k, v in GATEWAY_METHOD.items()
                             if v == method_key), "")
                # Without a public callback address the gateway has nowhere
                # to send the confirmation — the manual flow is used then.
                if gkey and callback_url(gkey):
                    gateway_key = gkey
        except Exception:
            gateway_key = ""

    pgw_on = bool(gateway_key)

    if pgw_on:
        # Create a pending deposit record first
        record = db.user(update.effective_user.id)
        method_info = db.settings.get("payment_methods_config", {}).get(method_key, {})
        method_name = method_info.get("name", method_key)
        # Use a placeholder txid for now — the gateway callback will update it
        deposit = await db.create_deposit(
            record["id"], method_name, amount, "PGW_PENDING",
            currency=str(method_info.get("currency") or "USD").upper())
        deposit_id = deposit["id"]

        # Create the payment session with this wallet's own gateway
        try:
            from payments.gateways import GATEWAYS
            from payments.settlement import callback_url
            result = GATEWAYS[gateway_key].create(
                amount, deposit_id, callback_url(gateway_key))
        except Exception as exc:
            result = {"status": "error", "error": str(exc)[:120]}
        if result.get("status") == "ok":
            # Store the payment id on the deposit
            deposit["pgw_payment_id"] = result.get("payment_id", "")
            deposit["pgw_gateway"] = gateway_key
            await db.save()
            clear_state(context, "await_trx", "await_qty")

            from keyboards import ib, G, ICON
            # 🟣 The PGW pay button is a Button-Editor button too (dep_pgw):
            # its face, name and Premium picture all come from the editor.
            from keyboards import (button_emoji as _bem,
                                   button_label as _blb,
                                   _face_icon_for as _bif)
            _pf = _bem("dep_pgw")
            _pn = _blb("dep_pgw", f"Pay with {method_name}")
            _pt = (f"{_pf} {_pn}".strip() if not _pf.isdigit() else _pn)
            _gname = {"bkash": "bKash", "nagad": "Nagad", "rocket": "Rocket",
                      "binance": "Binance Pay"}.get(gateway_key, method_name)
            msg = await safe_send(
                update.effective_chat.id,
                f"🟣 *{_gname} Payment*\n"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
                f"💰 Amount: *{money(amount)} {_pm_unit(method_key)}*\n\n"
                f"👇 Tap the button below to pay with {_gname}.\n"
                f"Your balance is credited automatically once the payment is done.",
                reply_markup=InlineKeyboardMarkup([
                    [ib(_pt, G, _bif("dep_pgw", _pf, ICON["card"]),
                        url=result.get("pay_url", ""))],
                ]),
            )
            _dtrack_delivery(context, update, msg)
            return
        else:
            # PGW failed — the row created above is an ORPHAN: the admin
            # would see a pending claim with "PGW_PENDING" and no way to
            # act on it. It is removed before the manual flow opens its own
            # row, so the admin never gets a phantom request.
            try:
                db.data["deposits"] = [
                    d for d in (db.data.get("deposits") or [])
                    if str(d.get("id")) != str(deposit_id)
                ]
                await db.save()
            except Exception as exc:
                log.warning("could not remove the orphan PGW row: %s", exc)
            clear_state(context, "await_trx")
            _gname2 = {"bkash": "bKash", "nagad": "Nagad", "rocket": "Rocket",
                       "binance": "Binance Pay"}.get(gateway_key, method_name)
            await safe_send(
                update.effective_chat.id,
                f"⚠️ {_gname2} gateway error: {result.get('error','?')}\n"
                f"Follow the instructions below to pay manually.",
            )
            # Fall through to manual flow below

    context.user_data["await_trx"] = {
        "method": method_key,
        "stage": "paid",
        "amount": amount,
    }
    method_cfg = _pm_row(method_key)
    from keyboards import copy_payment_kb
    msg = await _deliver_with_logo(
        update,
        T.deposit_instruction(method_cfg, _pm_unit(method_key),
                              minimum, amount,
                              extra=_pm_credit_note(method_key, amount)),
        copy_payment_kb(
            method_cfg.get("account", ""),
            paid_cb=f"dpaid:{method_key}",
        ),
        logo=str(method_cfg.get("logo") or ""),
        bot=getattr(context, "bot", None),
        parse_mode=HTML,
    )
    _dtrack_delivery(context, update, msg)


async def deposit_payment_done(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                method_key: str) -> None:
    """The customer tapped "Payment Done" — now ask for the reference.

    The tap is the hand-off between "the money is sent" and "prove it":
    the TrxID (or Binance's Order ID) is asked for in its own step, so
    the customer always knows exactly what to send next.
    """
    state = context.user_data.get("await_trx") or {}
    if state.get("method") != method_key or \
            state.get("stage") not in ("paid", "txid"):
        await safe_answer(update, "⚠️ Please start the deposit request again.",
                          alert=True)
        return
    # The pay screen, the amount question and the methods menu are gone
    # from view the moment the user confirms the money is on its way.
    await _dclear(context)
    context.user_data["await_trx"] = {
        "method": method_key,
        "stage": "txid",
        "amount": state.get("amount") or 0.0,
        "photo": state.get("photo") or "",
    }
    msg = await safe_send(
        update.effective_chat.id,
        T.deposit_ask_trxid(_pm_row(method_key)),
        reply_markup=user_cancel_kb("xcancel:deposit"),
    )
    _dtrack(context, update.effective_chat.id, getattr(msg, "message_id", None))


async def show_deposit_history(update: Update,
                               context: ContextTypes.DEFAULT_TYPE) -> None:
    """📋 আমার ডিপোজিট — the user's own claims, newest first.

    The deposit screen only ever shows ONE live problem (the banner
    above); this list is where a user checks everything: what is
    pending, what got held (ফ্রিজ), what was credited and what was
    auto-rejected — with the TxID of each, so a Support chat starts
    with the facts already on the table.
    """
    uid = update.effective_user.id
    rows = [d for d in db.deposits if d.get("user_id") == uid]
    rows.sort(key=lambda d: float(d.get("time") or 0), reverse=True)
    rows = rows[:10]
    kb = InlineKeyboardMarkup([[
        ib("↩ Back", B, ICON["back"], callback_data="menu:deposit"),
    ]])
    await _deliver(update, T.deposit_history(rows, db.currency), kb)


# ===============================================================
#  ORDER DETAIL + DELIVERY RECOVERY
# ===============================================================
# The buyer gets email/password once at delivery time. If they press Back
# by mistake the credentials scroll away — tapping the invoice button in
# Order History re-opens them here from the stored order record.
_STATUS_BN = {
    "pending": "⏳ Pending",
    "approved": "🔄 Processing",
    "delivered": "✅ Delivered",
    "rejected": "❌ Rejected",
    "cancelled": "⛔️ Cancelled",
}


async def show_order_detail(update, context, order: dict) -> None:
    from admin_panel import _format_item  # same renderer as live delivery

    kind = order.get("kind") or ""
    prod = db.product(order.get("product_id") or 0) or {}
    # The product row decides how an item renders. An order written
    # before the category/type repair would otherwise keep drawing the
    # old wrong card ("VPN / Account" for a proxy) on every re-view.
    if prod and not kind_ok(kind, prod.get("cat", "")):
        kind = ""
    if not kind:
        kind = prod.get("kind", "generic")
    status = order.get("status", "pending")
    items = order.get("delivered") or []

    text = (
        "🧾 *Order details*\n"
        "━━━━━━━━━━━━\n"
        f"🧾 Invoice: `{order.get('invoice', '—')}`\n"
        f"📂 Category: {esc(order.get('cat_name') or order.get('cat') or '—')}\n"
        f"📦 Package: {esc(order.get('name', ''))} x{order.get('qty', 1)}\n"
        f"💵 Paid: {money(order.get('total', 0))} {db.currency}\n"
        f"🕒 Time: {fmt_ts(order.get('time'))}\n"
        f"📌 Status: {_STATUS_BN.get(status, status)}\n"
    )

    rows = []
    parts: list = []
    if status == "delivered" and items:
        # One Telegram message holds 4096 chars — a 54-item delivery does
        # not fit. Split by item boundary so the user gets EVERYTHING.
        parts = _split_recovery([_format_item(p, kind, product=prod) for p in items])
        text += (
            "\n🔑 *Your delivery — see it again:*\n"
            "━━━━━━━━━━━━\n"
            + parts[0]
        )
        if len(parts) > 1:
            text += f"\n\n⏳ *{len(parts) - 1} more part(s) are being sent below…"
        if kind == "mail_otp":
            rows.append([ib("🔑 Get OTP", B, ICON["key"],
                            callback_data=f"otp:{order['id']}")])
        if kind == "tmail":
            from admin_panel import tmail_button_rows
            rows.extend(tmail_button_rows(order))
    elif status == "delivered":
        text += (
            "\n⚠️ *Old order:* the delivery data of this order is not stored "
            "(bought before the update). Message support if you need it — "
            "give them the invoice number."
        )
        rows.append([ib("✅ Support", R, ICON["ok"],
                        callback_data="menu:support")])
    elif status in ("pending", "approved"):
        text += "\n⏳ *Please wait* — the admin will deliver it shortly."
    else:
        text += "\n💰 The money of this order has been refunded to your balance."

    rows.append([ib("🧾 History", B, ICON["note"],
                    callback_data="menu:orders")])
    rows.append([ib("🛒 Buy More", G, ICON["rocket"],
                    callback_data="menu:buy")])
    await safe_edit(update, text, reply_markup=InlineKeyboardMarkup(rows))
    if status == "delivered" and items and len(parts) > 1:
        for extra in parts[1:]:
            await safe_send(update.effective_chat.id, extra)
    return


def _split_recovery(formatted: list, limit: int = 3500) -> list:
    """Split rendered items into message-sized chunks (item boundaries kept)."""
    chunks, current = [], ""
    for piece in formatted:
        add = piece if not current else "\n\n" + piece
        if len(current) + len(add) > limit and current:
            chunks.append(current)
            current = piece
        else:
            current += add
    if current:
        chunks.append(current)
    return chunks or ["—"]


# ===============================================================
#  TRUSTED MAIL — Full Message / Recent Code / Generate New Mail
# ===============================================================
def _tmail_boxes(order: dict) -> list:
    """Mailbox rows for an order (tmail_list, with a legacy fallback)."""
    boxes = order.get("tmail_list")
    if isinstance(boxes, list) and boxes:
        return boxes
    out = []
    for item in order.get("delivered") or []:
        if isinstance(item, str) and item:
            out.append({"email": item.split("|", 1)[0],
                        "domain": "", "token": ""})
    return out


def _tmail_back_rows(update, order: dict) -> list:
    from admin_panel import tmail_button_rows
    rows = [[ib("🧾 Back to Order", B, ICON["back"],
                callback_data=f"oview:{order['id']}")]]
    rows.extend(tmail_button_rows(order))
    return rows


async def tmail_check_inbox(update, context, order: dict, idx: int,
                            want_code: bool) -> None:
    """Fetch the mailbox inbox through the mail site API and show it."""
    import trusted_mail

    boxes = _tmail_boxes(order)
    if idx < 0 or idx >= len(boxes):
        return await safe_answer(update, "⚠️ This mail no longer exists.", alert=True)
    box = boxes[idx]
    email = str(box.get("email") or "")

    await safe_answer(update)
    inbox = await trusted_mail.a_messages(email, limit=5)

    title = (f"📬 *Inbox — `{esc(email)}`*\n"
             "━━━━━━━━━━━━━━━━━━━━\n")
    markup = InlineKeyboardMarkup(_tmail_back_rows(update, order))

    if not inbox.get("ok"):
        return await safe_edit(
            update,
            title + f"⚠️ {esc(str(inbox.get('error') or 'The message could not be fetched'))}"
            "\n\n📩 Check whether the Messages API is enabled on the mail site and try again later.",
            reply_markup=markup,
        )

    msgs = inbox.get("messages", [])
    if not msgs:
        extra = ("After you sign up on the site, the verification code will arrive in this inbox."
                 if want_code else "Please tap the button again in a few seconds.")
        return await safe_edit(
            update,
            title + "📭 No messages read yet.\n\n⏳ " + extra,
            reply_markup=markup,
        )

    latest = msgs[0]
    raw = (str(latest.get("body") or "") + " "
           + str(latest.get("subject") or ""))
    if want_code:
        code = trusted_mail.extract_code(raw)
        if code:
            text = (title + f"🔎 *Recent Code: `{code}`*\n"
                    f"✉️ From: {esc(latest.get('from') or '?')}\n"
                    f"🧾 Subject: {esc(latest.get('subject') or '—')}\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    "📌 Copy the code and paste it on the site.")
        else:
            text = (title + "❓ The code could not be read — see the *Full Message*.\n"
                    f"✉️ From: {esc(latest.get('from') or '?')}\n"
                    f"🧾 Subject: {esc(latest.get('subject') or '—')}")
        return await safe_edit(update, text, reply_markup=markup)

    body = esc(str(latest.get("body") or ""))[:900]
    more = ""
    if len(msgs) > 1:
        extra_lines = []
        for row in msgs[1:4]:
            extra_lines.append("• " + (str(row.get("subject") or
                                        row.get("from") or "—"))[:60])
        more = ("\n\n📋 *Older messages:*\n" + esc("\n".join(extra_lines)))
    text = (title
            + f"✉️ From: {esc(latest.get('from') or '?')}\n"
            + f"🧾 Subject: {esc(latest.get('subject') or '—')}\n"
            + f"🕒 Time: {esc(str(latest.get('date') or '—'))}\n"
            + "━━━━━━━━━━━━━━━━━━━━\n"
            + body
            + ("\n\n✂️ …press and hold to copy" if len(str(latest.get("body") or "")) > 900 else "")
            + more)
    return await safe_edit(update, text, reply_markup=markup)


async def tmail_generate_new(update, context, order: dict) -> None:
    """Generate a fresh mailbox for an already-purchased order."""
    import trusted_mail
    from admin_panel import _format_item

    if len(_tmail_boxes(order)) >= trusted_mail.MAX_MAILBOX_PER_ORDER:
        return await safe_answer(
            update,
            f"⚠️ You can keep at most {trusted_mail.MAX_MAILBOX_PER_ORDER} mails.",
            alert=True)

    await safe_answer(update, "🔄 Creating a new email…")
    made = await trusted_mail.a_create_email()
    if not made.get("ok"):
        return await safe_edit(
            update,
            f"⚠️ *Could not create a new mail*\n{esc(str(made.get('error') or ''))}",
            reply_markup=InlineKeyboardMarkup([[
                ib("🧾 Back to Order", B, ICON["back"],
                   callback_data=f"oview:{order['id']}")
            ]]),
        )

    box = {"email": made.get("email", ""),
           "domain": made.get("domain", ""),
           "token": made.get("token", ""),
           "at": trusted_mail.time.time()}
    order.setdefault("tmail_list", []).append(box)
    order["delivered"] = (order.get("delivered") or []) + [
        f"{box['email']}|{box.get('token', '')}"]
    await db.save()

    text = ("📬 *Your mails*\n━━━━━━━━━━━━━━━━━━━━\n"
            + "\n\n".join(
                _format_item(f"{b['email']}|{b.get('token', '')}", "tmail")
                for b in _tmail_boxes(order)))
    rows = _tmail_back_rows(update, order)
    await safe_edit(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ===============================================================
#  CALLBACK ROUTER
# ===============================================================
async def cancel_user_flow(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           data: str = "xcancel") -> None:
    """Abort whatever the user had half-finished and go back to a menu.

    Clears every pending input state so the very next message is treated as
    a fresh action instead of being eaten by an abandoned step (e.g. typing
    "5" minutes later landing in a dead deposit prompt).
    """
    dest = data.split(":", 1)[1] if ":" in data else "home"
    action = USER_CANCEL_ROUTES.get(dest, "menu:main")

    was_waiting = [key for key in USER_STATES if context.user_data.pop(key, None)]
    clear_state(context, *USER_STATES)

    await safe_answer(update, "⛔️ It was cancelled.")

    note = (
        "⛔️ *Cancelled*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "The unfinished work was cancelled — nothing was saved.\n\n"
        "👇 Use the menu below to start again:"
        if was_waiting else
        "ℹ️ There was no unfinished work. Pick an option from the menu below 👇"
    )

    # Reuse the normal router so the landing screen is identical to a tap
    # on the reply keyboard, but write the note as a separate message so the
    # destination screen is never overwritten by an edit.
    await safe_send(update.effective_chat.id, note)
    return await show(update, context, action)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Blocked-user gate: notices everywhere; only Support panel remains open.
    if await block_gate(update, context, update.callback_query.data or ""):
        return
    query = update.callback_query
    data = query.data or ""

    if data in USER_PANEL_CALLBACKS:
        pass  # e.g. ref:copy — ours even though the prefix is admin
    elif data.startswith(ADMIN_PREFIXES):
        return  # handled by the admin router (group 0)

    # Ignore the SAME button press arriving twice. Without this a
    # double-tap on "Confirm Order" charged the buyer twice and created
    # two orders / two delivery prompts.
    if not mark_handled(update):
        return await safe_answer(update, "↩️ Already processed.")

    if data == "qnoop" or data.startswith("qnoop:"):
        return await safe_answer(update)

    if data == "menu:main":
        return await show(update, context, "menu:main")

    _cb_btn_key = _user_cb_btn_key(data)
    if _cb_btn_key and _user_key_is_disabled(_cb_btn_key):
        return await safe_answer(update, DISABLED_SERVICE_NOTICE, alert=True)

    if data.startswith("menu:"):
        try:
            return await show(update, context, data)
        except Exception as _show_exc:
            log.exception("show(%s) crashed: %s", data, _show_exc)
            try:
                await safe_send(
                    update.effective_chat.id,
                    "⚠️ *Something went wrong.*\nPlease press /start and try again.",
                )
            except Exception:
                pass
            return

    if data == "sup:copyid":
        # One tap instead of "go to Profile, find your ID, copy it".
        await safe_answer(update, "✅ Your User ID was sent below.", alert=True)
        try:
            from utils import premiumize as _premiumize
            _msg, _pm = _premiumize(
                f"🆔 My User ID: `{update.effective_user.id}`\n\n"
                "Start with this ID when you message support.",
                "Markdown")
            await update.effective_chat.send_message(
                _msg, parse_mode=_pm or "Markdown",
            )
        except Exception as exc:  # pragma: no cover - network
            log.warning("sup:copyid failed: %s", exc)
        return

    if data == "proxy:check_bot":
        clear_state(context, *USER_STATES)
        context.user_data["await_proxy_check"] = True
        await safe_answer(update)
        text = (
            "🔍 <b>Proxy Checker (Bot)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "চেক করার জন্য প্রক্সি পাঠান:\n"
            "• ফরম্যাট: <code>IP:PORT</code> অথবা <code>IP:PORT:USER:PASS</code>\n"
            "• প্রতি লাইনে ১টি করে একাধিক প্রক্সি পাঠাতে পারেন\n"
            "• অথবা সরাসরি <code>.txt</code> ফাইল আপলোড করুন!\n\n"
            "👇 প্রক্সি পাঠান:"
        )
        return await safe_edit(update, text, reply_markup=user_cancel_kb("xcancel:proxy"), parse_mode=HTML)

    if data == "country:change":
        await safe_answer(update)
        return await show(update, context, "country:change")

    if data.startswith("country:set:"):
        await safe_answer(update)
        target_code = data.split(":", 2)[2].upper()
        return await process_country_change(update, context, target_code)

    # Referral callback removed

    if data.startswith("dep:"):
        return await open_deposit_method(update, context, data.split(":", 1)[1])

    if data == "dhist":
        return await show_deposit_history(update, context)

    if data.startswith("dpaid:"):
        return await deposit_payment_done(update, context, data.split(":", 1)[1])

    if data.startswith("drest:"):
        return await open_pay_rest(update, context, data.split(":", 1)[1])

    if data.startswith("cat:"):
        await safe_answer(update)
        return await open_category(update, context, data.split(":", 1)[1])

    if data.startswith("subcat:"):
        await safe_answer(update)
        # subcat:cat_id:sub_id
        parts = data.split(":", 2)
        if len(parts) == 3:
            return await open_sub_category(update, context, parts[1], parts[2])
        return

    if data.startswith("nostock:"):
        return await safe_answer(update, "😔 Out of stock!", alert=True)

    if data.startswith("prod:"):
        try:
            pid = int(data.split(":")[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        return await open_product(update, context, pid)

    if data.startswith("qm:"):
        try:
            _, pid, qty = data.split(":")
            pid, qty = int(pid), int(qty)
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        product = db.product(pid)
        if product:
            await render_qty(update, context, product, qty)
        return await safe_answer(update)

    if data.startswith("qp:"):
        try:
            _, pid, qty = data.split(":")
            pid, qty = int(pid), int(qty)
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        product = db.product(pid)
        if product:
            await render_qty(update, context, product, qty)
        return await safe_answer(update)

    if data.startswith("qc:"):
        try:
            pid = int(data.split(":")[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        context.user_data["await_qty"] = pid
        await safe_answer(update, "✏️ Write how many you want…")
        return await safe_edit(
            update,
            "✏️ *Custom Quantity*\n"
            "━━━━━━━━━━━━\n"
            "How many are you looking for? Please write the number.",
            reply_markup=cancel_and_back("xcancel:buy", "menu:buy"),
        )

    if data.startswith("qok:"):
        try:
            _, pid, qty = data.split(":")
            pid, qty = int(pid), int(qty)
        except (ValueError, IndexError):
            return await safe_answer(update, "Unknown button.", alert=True)
        return await place_order(update, context, pid, qty)

    if data == "qcancel":
        clear_state(context, "await_qty", "await_bqty")
        await safe_answer(update, "Cancelled")
        return await show(update, context, "menu:buy")

    # ---- Business bulk ----
    if data.startswith("bcat:"):
        await safe_answer(update)
        return await open_bcategory(update, context, data.split(":", 1)[1])

    if data.startswith("bprod:"):
        try:
            pid = int(data.split(":")[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "Unknown button.", alert=True)
        return await open_bproduct(update, context, pid)

    if data.startswith("bq:"):
        try:
            _, pid, qty = data.split(":")
            pid, qty = int(pid), int(qty)
        except (ValueError, IndexError):
            return await safe_answer(update, "Unknown button.", alert=True)
        product = db.product(pid)
        if product:
            await render_bqty(update, context, product, qty)
        return await safe_answer(update)

    if data.startswith("bcustom:"):
        try:
            pid = int(data.split(":")[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "Unknown button.", alert=True)
        context.user_data["await_bqty"] = pid
        await safe_answer(update, "Enter custom quantity…")
        return await safe_edit(
            update,
            f"✏️ *Customize Quantity*\n"
            "━━━━━━━━━━━━\n"
            f"Minimum: *{business_min_qty()}* pcs.\n"
            "Type the quantity (e.g. 5000). Below minimum cannot buy.",
            reply_markup=cancel_and_back("xcancel:business", "menu:business"),
        )

    if data.startswith("bok:"):
        try:
            _, pid, qty = data.split(":")
            pid, qty = int(pid), int(qty)
        except (ValueError, IndexError):
            return await safe_answer(update, "Unknown button.", alert=True)
        return await place_business_order(update, context, pid, qty)

    if data == "bcancel":
        clear_state(context, "await_bqty")
        await safe_answer(update, "Cancelled")
        return await show(update, context, "menu:business")

    if data.startswith("oview:"):
        order = db.order(data.split(":")[1])
        if not order:
            return await safe_answer(update, "⚠️ The order could not be found.", alert=True)
        if (order.get("user_id") != update.effective_user.id
                and not is_admin_full(update.effective_user.id)):
            return await safe_answer(update, "⛔️ This is not your order.", alert=True)
        await safe_answer(update)
        return await show_order_detail(update, context, order)

    if data.startswith("otp:"):
        order_id = data.split(":", 1)[1]
        context.user_data["await_otp"] = order_id
        await safe_answer(update)
        return await safe_edit(
            update,
            "📧 An OTP has arrived in your email inbox. Write the code:",
            reply_markup=user_cancel_kb("xcancel:home"),
        )

    if data.startswith("tmail:"):
        try:
            _, oid, action, idx_raw = data.split(":")
        except ValueError:
            return await safe_answer(update, "Unknown button.", alert=True)
        order = db.order(oid)
        if not order:
            return await safe_answer(update, "⚠️ The order could not be found.", alert=True)
        if order.get("user_id") != update.effective_user.id:
            return await safe_answer(update, "⛔️ This is not your order.", alert=True)
        if action == "new":
            return await tmail_generate_new(update, context, order)
        if action in ("full", "code"):
            try:
                idx = int(idx_raw or 0)
            except ValueError:
                idx = 0
            return await tmail_check_inbox(update, context, order, idx,
                                           want_code=(action == "code"))
        return await safe_answer(update, "Unknown button.", alert=True)

    # ---- universal escape hatch ----------------------------------
    if data == "xcancel" or data.startswith("xcancel:"):
        return await cancel_user_flow(update, context, data)

    if data == "fj:verify":
        from bot import check_force_join, force_join_message
        await safe_answer(update)
        not_joined = await check_force_join(update.effective_user.id, context.bot)
        if not_joined:
            text, markup = force_join_message(not_joined)
            await safe_edit(update, text, reply_markup=markup)
        else:
            await safe_edit(update, "✅ Verification done! You can now use the bot.")
            await render_main(update, context)
            # A product deep link the customer came with (/start?prod_12)
            # was parked while the join screen was up — open it now.
            deep = context.user_data.pop("fj_deep", None)
            if deep:
                opened_promo = await _open_deep_promo(update, context, deep)
                if not opened_promo:
                    await _open_deep_product(update, context, deep)
        return

    await safe_answer(update, "⚠️ Invalid button.", alert=True)


# ===============================================================
#  tiny helper so the text-menu can reuse the callback renderers
# ===============================================================
class _FakeCallback:
    def __init__(self, update: Update, data: str):
        self._update = update
        self.data = data

    def __getattr__(self, item):
        return getattr(self._update, item)


# ===============================================================
#  REGISTRATION
# ===============================================================
def register(app) -> None:
    from telegram.ext import CallbackQueryHandler

    app.add_handler(CallbackQueryHandler(on_callback), group=1)
    log.info("User panel loaded")
