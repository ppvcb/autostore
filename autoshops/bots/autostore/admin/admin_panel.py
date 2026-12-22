# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot — ADMIN PANEL (powerful control room)
=========================================================
  • approve / reject deposits
  • approve & auto-deliver orders
  • add & edit products, categories, stock, content pools
  • users, balance tools, broadcast, settings, statistics
=========================================================
"""

import asyncio
import os
import time

from telegram import InlineKeyboardMarkup, Update
# PTB v21 renamed FloodWait -> RetryAfter; it carries the API's
# retry_after value telling us exactly how long to back off.
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import ContextTypes

import importers
import texts as T
from config import ADMIN_ID, kind_belongs_to_category
from keyboards import (
    main_menu_markup,
    CANCEL_TEXT,
    B,
    G,
    ICON,
    R,
    BUTTON_EDIT_ITEMS,
    BUTTON_EDIT_PAGE,
    admin_categories,
    admin_category_pick,
    admin_cancel_kb,
    admin_deposits,
    admin_fix_kb,
    admin_kind_pick,
    admin_orders,
    admin_panel,
    admin_product_menu,
    admin_products,
    admin_user_kb,
    admin_users_kb,
    back_home,
    button_editor_view,
    button_emoji,
    _deposit_pmc_key,
    is_locked_logo,
    premium_categories_view,
    premium_grid_view,
    premium_assigned_view,
    reload_premium,
    ib,
    proxy_menu_kb,
    order_verify_kb,
    settings_sections_kb,
    sections_mgmt_kb,
    bot_control_kb,
    business_mgmt_kb,
    payment_mgmt_kb,
    db_mgmt_kb,
    backup_mgmt_kb,
    premium_mgmt_kb,
    maint_kb,
    admin_mgmt_kb,
    approval_kb,
    wizard_kind_pick,
    force_join_kind_kb,
    force_join_list_kb,
)
from storage import (
    admin_id_list,
    admin_role,
    db,
    deposit_claimed,
    deposit_credit_amount,
    deposit_is_bdt,
    deposit_is_partial,
    deposit_paid,
    deposit_progress,
    deposit_remaining,
    deposit_still_owed_after,
    deposit_stuck_reasons,
    deposit_txids,
    deposit_unit,
    fmt_ts,
    pop_deposit_waiting,
    force_join_entry,
    money,
    is_admin_full,
    is_helper,
    is_owner,
    is_valid_money,
    now,
    owner_id,
    resolve_user_profile,
    safe_float,
)
from utils import (
    code,
    data_size_label,
    esc,
    esc_bold,
    face_text,
    HTML,
    log,
    mark_handled,
    normalize_channel,
    parse_data_size,
    pe,
    safe_answer,
    safe_delete,
    safe_edit,
    safe_send,
    safe_send_photo,
    shop_deep_link,
    username_of,
)

# Reminder window: ping admin if an order is still un-approved
REMINDER_AFTER = 120  # seconds (2 minutes)

# Navigation destinations. Tapping one of these is the admin saying
# "I'm done with whatever I was typing" — so an in-progress wizard is
# dropped, and the admin's next chat message can never be swallowed as
# the input of an abandoned step.
#
# The list is deliberately SMALL and made of top-level navigation only.
# An earlier version cleared the wizard on EVERY admin callback, which
# also killed the buttons a wizard renders for itself (ad:addprod ->
# cacat: -> wk:) and made Add Product impossible. Failing "closed" here
# is the wrong trade: a stale wizard is cleared by ⛔️ Cancel or /cancel,
# whereas a dead wizard has no way forward at all.
WIZARD_CLEARING_CALLBACKS = frozenset({
    "ad:home", "ad:close", "ad:stats", "ad:users", "ad:products",
    "ad:orders", "ad:deposits", "ad:cats", "ad:settings",
    "ad:top", "ad:broadcast", "ad:reload", "ad:fix",
    "ad:set:db", "ad:set:pay", "ad:set:bot", "ad:set:maint",
    "ad:set:premium", "ad:set:admins", "ad:set:business",
    "ad:sections", "ad:clr", "ad:clr:yes",
    "px:menu",
    # 🔘 Button Editor — picking a button to retitle abandons any wizard.
    "be", "bereset", "bereset:yes",
    "noop",
    "emoji2code",
})


def _clears_wizard(data: str) -> bool:
    """True when this callback means 'I navigated away from the wizard'."""
    if data in WIZARD_CLEARING_CALLBACKS:
        return True
    # Paginated users list ("ad:users:2:buyers") and the search prompt.
    if data.startswith("ad:users") or data == "ad:usearch":
        return True
    # 🔘 Button Editor — "be" (list), "be:1" (page), "be:orders" (one button).
    return data.startswith("be:")

# Settings that CANNOT be changed from the panel. Both are read from
# config.py at import time, so writing them to database.json did nothing
# at all — the admin typed a new token, got "✅ Updated", and the
# bot kept running on the old one. The button now tells the truth.
ENV_ONLY_SETTINGS = {
    "bot_token": (
        "🤖 *Bot Token*\n━━━━━━━━━━━━━━━━━\n"
        "The token cannot be changed from the panel — it is read from the "
        "`BOT_TOKEN` environment variable, from `data/.secrets`, or from the "
        "value written into `config.py` by the deploy builder.\n\n"
        "📌 On cPanel set it as an *Environment Variable* (`BOT_TOKEN=…`), "
        "or edit `data/.secrets`, then restart the bot.\n"
        "⚠️ A wrong token means the bot will not start at all."
    ),
    "bot_name": (
        "📛 *Bot Name*\n━━━━━━━━━━━━━━━━━\n"
        "The bot name comes from `BOT_NAME` in `config.py`.\n\n"
        "📌 Open `config.py`, change `BOT_NAME = \"...\"`, then restart the "
        "bot."
    ),
}


# ===============================================================
#  CANCEL — one escape hatch for every wizard / text prompt
# ===============================================================
# Admin prompts used to have three different escape styles (a plain Back to
# ad:home, a Back to pm:<id>, or NOTHING at all). All of them left
# context.user_data["adm"] populated, so the admin stayed trapped in the
# step and the next message they typed was consumed as its input.
#
# Now every prompt renders admin_cancel_kb("<dest>") and the whole wizard
# state is dropped in ONE place before the destination is rendered.
CANCEL_ROUTES = {
    "home":     "ad:home",
    "products": "ad:products",
    "pay":      "ad:set:pay",
    "db":       "ad:set:db",
    "premium":  "ad:set:premium",
    "admins":   "ad:set:admins",
    "bot":      "ad:set:bot",
    "maint":    "ad:set:maint",
    "business": "ad:set:business",
    "users":    "ad:users",
    "cats":     "ad:cats",
    "settings": "ad:settings",
    "sections": "ad:sections",
    "addprod":  "ad:addprod",
    "px":       "px:menu",
    # 📢 Force Join — the channel manager (Telegram panel)
    "fjm":      "fjm:list",
    # ☁️ Auto Backup centre — every text prompt there returns to "bk"
    "bk":       "bk",
    "bkchat":   "bk",
    "bkint":    "bk",
    "bkkeep":   "bk",
}

# Where a "st:<key>:<origin>" prompt came from. Keyboards tag the origin
# (":bot", ":maint") so Cancel returns to the same menu, not to home.
SETTING_CANCEL = {
    "bot":   "bot",
    "maint": "maint",
    "pay":   "pay",
    "home":  "home",
}


class _ReQuery:
    """CallbackQuery proxy that reports a different ``.data``."""

    def __init__(self, query, data: str):
        self._q = query
        self.data = data

    def __getattr__(self, item):
        return getattr(self._q, item)


class _ReCallback:
    """Update proxy that reports a different ``callback_query.data``.

    Lets a Cancel button reuse the real router instead of duplicating the
    screen-rendering code of every destination.
    """

    def __init__(self, update, data: str):
        self._u = update
        self.callback_query = _ReQuery(update.callback_query, data)

    def __getattr__(self, item):
        return getattr(self._u, item)


async def do_admin_cancel(update, context, dest: str = "home") -> None:
    """Drop every pending wizard state and re-render the requested screen."""
    context.user_data.pop("adm", None)

    if dest.startswith("pm:"):
        try:
            return await show_product(update, context, int(dest.split(":", 1)[1]))
        except ValueError:
            pass
    if dest.startswith("au:"):
        try:
            return await view_user_again(update, context, int(dest.split(":", 1)[1]))
        except ValueError:
            pass

    # 🔘 Button Editor screens are valid destinations in their own right —
    # "be" is the list, "be:<page>" is the page the prompt was opened from.
    if dest == "be" or dest.startswith("be:"):
        await safe_answer(update, "⛔️ Cancelled.")
        return await on_admin_callback(_ReCallback(update, dest), context)

    target = CANCEL_ROUTES.get(dest, "ad:home")
    await safe_answer(update, "⛔️ Cancelled.")
    return await on_admin_callback(_ReCallback(update, target), context)


# ===============================================================
#  PANEL
# ===============================================================
async def open_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not is_admin_full(user.id):
        return await safe_send(update.effective_chat.id, "⛔️ Admins only.")

    # Always clear any lingering wizard state when returning to the panel
    context.user_data.pop("adm", None)

    stats = db.stats()
    cur = db.currency
    role = admin_role(user.id) or "sub"
    role_label = "👑 Owner" if role == "owner" else ("🤝 Helper" if role == "helper" else "🛠️ Admin")
    # Config health warnings — placeholders that look "set" but break the
    # shop in production (fake payment numbers, empty support contact,
    # no history channel, empty catalogue). Shown only to full admins.
    warn_lines = []
    try:
        pmc = (db.settings.get("payment_methods_config") or {})
        for _k, _m in pmc.items():
            if _m.get("on") and str(_m.get("account", "")).strip() in (
                    "", "01XXXXXXXXX", "123456789"):
                warn_lines.append(f"⚠️ `{_k}` is still a demo number (`{str(_m.get('account','')).strip()}`) — put the real one in Payment Management.")
                break
        if not str(db.setting("admin_username") or "").strip().lstrip("@"):
            warn_lines.append("⚠️ Admin Username is empty — the Support button will not work.")
        if not str(db.setting("history_channel") or "").strip():
            warn_lines.append("⚠️ History Channel is empty — no sale-proof posts will be sent.")
        if not stats["products"]:
            warn_lines.append("⚠️ There are no products — add stock with Add Product → Bulk Add.")
    except Exception:
        pass
    text = (
        "🛠️ *ADMIN CONTROL PANEL*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{role_label} • "
        f"🆔 Your ID: `{user.id}`\n"
        f"👥 Users: *{stats['users']}* (+{stats['new_users_24h']} today)\n"
        f"💰 Floating balance: *{money(stats['balance'])} {cur}*\n"
        f"📦 Products: *{stats['products']}* • stock: *{stats['stock']}*\n"
        f"🧾 Pending orders: *{stats['pending_orders']}*\n"
        f"✅ Total delivered: *{stats['delivered']}* • revenue: "
        f"*{money(stats['revenue'])} {cur}*\n"
        f"💳 Pending deposits: *{stats['pending_deposits']}* • total: "
        f"*{money(stats['deposited'])} {cur}*\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    if warn_lines:
        text += "\n" + "\n".join(warn_lines)
    markup = admin_panel(stats, cur, role if role == "helper" else "owner")
    if update.callback_query:
        await safe_edit(update, text, reply_markup=markup)
    else:
        await safe_send(update.effective_chat.id, text, reply_markup=markup)


async def _button_editor(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         page: int = 0) -> None:
    """🔘 Button Editor — one screen for every home-panel button emoji.

    ``safe_edit`` already falls back to a fresh message when the call came
    from a chat message instead of a tapped button, so the SAME function
    serves both the entry tap and the "saved" follow-up after typing.
    """
    context.user_data.pop("adm", None)
    text, markup = button_editor_view(page)
    await safe_edit(update, text, reply_markup=markup)


async def _premium_icon_test(update: Update,
                             context: ContextTypes.DEFAULT_TYPE) -> None:
    """🧪 Send a REAL message with Premium button icons and report the answer.

    Telegram draws an animated Premium icon on a button only when the
    bot's OWNER has a Telegram Premium subscription (or the bot owns a
    Fragment username). No read-only Bot API method can tell whether that
    is true — and when it is false the API rejects the message, the bot
    strips the icons and retries, so the whole shop silently looks
    \"simple\" again however the switch is set. That is impossible to read
    off a screenshot, so the editor tests it with one real message and
    shows Telegram's own answer, verbatim.
    """
    from telegram import InlineKeyboardMarkup

    from keyboards import G, B, ICON, ib

    chat = update.effective_chat.id
    rows = [
        [ib("✅ Premium icon", G, ICON["ok"], callback_data="noop")],
        [ib("💰 Money", B, ICON["cash"], callback_data="noop"),
         ib("⚙️ Settings", B, ICON["gear"], callback_data="noop")],
    ]
    try:
        from utils import premiumize as _premiumize
        _txt, _pm = _premiumize(
            "🧪 *Premium icon test*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "If the three buttons below carry an ANIMATED picture, Premium "
            "icons work for this bot.\n"
            "If the words appear with nothing beside them, Telegram refused "
            "the icons — the reason follows.",
            "Markdown")
        await context.bot.send_message(
            chat, _txt,
            parse_mode=_pm or "Markdown",
            reply_markup=InlineKeyboardMarkup(rows))
        ok, err = True, ""
    except TelegramError as exc:
        ok, err = False, str(exc)

    if ok:
        # the icons work — clear the old alarm in the shared database
        try:
            db.reload()
            db.settings.pop("premium_icon_error", None)
            await db.save()
        except Exception:
            pass
        return await safe_send(
            chat,
            "✅ *Premium icons work.*\n\n"
            "Telegram accepted the animated icons, so every button in the "
            "bot can carry them.",
            reply_markup=button_editor_view(0)[1])

    low = err.lower()
    if "premium" in low or "fragment" in low:
        why = ("Telegram needs the bot's *OWNER* to have a *Telegram "
               "Premium* subscription before a button may carry a Premium "
               "icon.\nSubscribe the account that owns this bot, then run "
               "the test again.")
    elif "custom_emoji" in low or "custom emoji" in low:
        why = ("Telegram did not accept the custom emoji id — that picture "
               "cannot be used on a button.")
    else:
        why = "Telegram refused the message."
    return await safe_send(
        chat,
        "❌ *Premium icons are being refused*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{why}\n\n"
        "Telegram's raw answer:\n"
        f"`{code(err[:200])}`",
        reply_markup=button_editor_view(0)[1])


# ===============================================================
#  NOTIFICATIONS TO ADMIN / CHANNELS
# ===============================================================
def _remember_card(row: dict, uid: int, message) -> None:
    """Remember where a card was delivered, so the web panel can edit it.

    The browser and the bot are two views of the SAME deposit. Without
    the chat + message id, a decision taken in the web panel could only be
    announced with a NEW message — the old card would keep its live
    Approve/Reject buttons and the admin would look at two screens that
    disagree. With it, the web panel edits that exact message in place.
    """
    mid = getattr(message, "message_id", None)
    if not mid:
        return
    cards = row.get("adm_cards")
    if not isinstance(cards, list):
        cards = row["adm_cards"] = []
    entry = {"chat": int(uid), "id": int(mid)}
    if not any(isinstance(c, dict) and c.get("id") == entry["id"]
               and c.get("chat") == entry["chat"] for c in cards):
        cards.append(entry)


async def _sync_admin_cards(bot, row: dict, text: str,
                            reply_markup=None,
                            parse_mode: str = "Markdown") -> list:
    """Edit EVERY admin card this row
 was delivered to — not just one.

    A deposit alert is sent to every admin in a separate DM, and each of
    those messages carries the same live Approve/Reject buttons. Editing
    only the card the acting admin happened to tap (the old behaviour)
    left every OTHER admin's card looking unchanged, with buttons that
    still "worked" — the exact "two screens, two truths" bug.

    ``parse_mode`` must match the markup in ``text``: the newer decision
    messages are HTML (``<b>``/``<code>``), so they are passed
    parse_mode="HTML" — under the Markdown default Telegram would print
    the literal tags to the admin.

    Returns the chat ids that were successfully updated, so the caller can
    skip sending a duplicate message to the admin who acted.
    """
    from utils import premiumize
    text, parse_mode = premiumize(text, parse_mode)
    edited = []
    for card in row.get("adm_cards") or []:
        if not isinstance(card, dict):
            continue
        try:
            chat = int(card.get("chat"))
            mid = int(card.get("id"))
        except (TypeError, ValueError):
            continue
        if not chat or not mid:
            continue
        try:
            await bot.edit_message_text(
                text=text, chat_id=chat, message_id=mid,
                parse_mode=parse_mode, reply_markup=reply_markup)
            edited.append(chat)
            continue
        except TelegramError as exc:
            low = str(exc).lower()
            if "not modified" in low:
                edited.append(chat)
                continue
            # A deposit card with a screenshot is a PHOTO message: its text
            # lives in the caption, and editMessageText always refuses it.
            if ("no text" in low or "there is no text" in low
                    or "caption" in low or "can't be edited" in low):
                try:
                    await bot.edit_message_caption(
                        caption=text, chat_id=chat, message_id=mid,
                        parse_mode=parse_mode, reply_markup=reply_markup)
                    edited.append(chat)
                    continue
                except TelegramError as exc2:
                    low = str(exc2).lower()
                    if "not modified" in low:
                        edited.append(chat)
                        continue
                    exc = exc2
            # Dynamic data (an unescaped "_") can break Markdown — retry the
            # same update as plain text rather than leaving stale buttons.
            if "parse" in low or "entity" in low:
                try:
                    if "caption" in low:
                        await bot.edit_message_caption(
                            caption=text, chat_id=chat, message_id=mid,
                            reply_markup=reply_markup)
                    else:
                        await bot.edit_message_text(
                            text=text, chat_id=chat, message_id=mid,
                            reply_markup=reply_markup)
                    edited.append(chat)
                    continue
                except TelegramError:
                    pass
        except Exception:
            continue
        log.warning("admin card sync failed (chat=%s msg=%s)", chat, mid)
    return edited


async def _drop_waiting(dep, bot) -> None:
    """Delete the "waiting for approval" screen from the user's chat.

    The id is stored on the deposit row (waiting_msg_id / waiting_chat_id)
    by the wizard so that EVERY decision path can remove the screen — the
    web panel, this bot panel and the SMS auto-settle all end up calling
    pop_deposit_waiting() and deleting the same single message.
    """
    _wait_chat, _wait_msg = pop_deposit_waiting(dep)
    if _wait_msg:
        await safe_delete(bot, _wait_chat or dep.get("user_id"), _wait_msg)
    try:
        await db.save()
    except Exception:
        pass


async def send_new_deposit(context: ContextTypes.DEFAULT_TYPE, deposit: dict,
                           requester_id: int) -> None:
    """Alert every admin IN THE BOT (DM) about a new deposit request.

    The alert no longer goes to any channel. Order/deposit alerts are a
    MANAGEMENT thing — Approve/Reject buttons are dead in a channel, and
    the group gets the public History card instead.
    """
    bot = context.bot
    admins = admin_id_list()
    if not admins:
        log.error("no admin configured — deposit notification dropped (%s)",
                  deposit.get("id"))
        return
    # An existing claim that just received ANOTHER instalment is not a
    # brand-new request — say so with the progress instead of making the
    # admin re-read the whole claim from scratch.
    if deposit_paid(deposit) > 0 and deposit_remaining(deposit) > 0.01:
        return await send_rest_deposit(context, deposit)
    user = db.user(requester_id)
    # 💱 A taka claim is shown in taka, never as USDT — the exact wording
    # mistake this update removes.
    cur = deposit_unit(deposit)
    has_shot = bool(deposit.get("photo"))

    text = (
        "🆕 *New deposit request!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Deposit ID: `{code(deposit['id'])}`\n"
        f"🧾 TxID: `{code(deposit['txid'])}`\n"
        f"💵 Amount: *{money(deposit['amount'])} {cur}*\n"
        f"💳 Method: {esc(deposit['method'])}\n"
        f"👤 User: {esc(user.get('name') or '—')} {username_of(requester_id)}\n"
        f"🆔 User ID: `{requester_id}`\n"
        f"🕐 Time: {fmt_ts(deposit.get('time'))}\n"
        f"📸 Screenshot: {'✅ sent along' if has_shot else '❌ not sent'}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ Approving credits the user's balance."
    )
    markup = admin_deposits([deposit])

    # The screenshot is the whole point — send the picture itself, not a
    # link the admin would have to open. Falls back to a plain text ping
    # if Telegram refuses the photo for any reason.
    for uid in admins:
        try:
            if has_shot:
                sent = await safe_send_photo(bot, uid, deposit["photo"],
                                             caption=text, reply_markup=markup)
                if sent is None:
                    sent = await safe_send(bot, uid, text, reply_markup=markup)
            else:
                sent = await safe_send(bot, uid, text, reply_markup=markup)
            # Remember the card so a web-panel decision can edit THIS message
            # instead of leaving a live "Approve" button lying around.
            _remember_card(deposit, uid, sent)
        except Exception as _admin_err:
            log.warning("send_new_deposit: failed to notify admin %s: %s", uid, _admin_err)
    try:
        await db.save()
    except Exception as _save_err:
        log.warning("send_new_deposit: db.save failed: %s", _save_err)


def deposit_amount(dep: dict) -> str:
    """1000.00, or 500.00/1000.00 when part of it arrived."""
    claimed = deposit_claimed(dep)
    paid = deposit_paid(dep)
    if paid > 0 and deposit_remaining(dep) > 0.01:
        return f"{money(paid)}/{money(claimed)}"
    return money(deposit_credit_amount(dep) or claimed)


def deposit_progress_bar(dep: dict) -> str:
    pct = int(round(deposit_progress(dep) * 100))
    filled = max(0, min(5, pct // 20))
    return "🟩" * filled + "⬜" * (5 - filled) + f" {pct}%"


def _deposit_queue_flag(d: dict) -> str:
    """The extra line under a queue row: WHY it is frozen, in money.

    A bare "flagged" word made the admin open every row to find out
    which ones were short-paid and which ones were fake claims.
    """
    if d.get("flag_reason") == "underpay" and d.get("status") == "flagged":
        return (f"\n   🧊 *ফ্রিজ:* দাবি {money(deposit_claimed(d))} — "
                f"এসেছে {money(deposit_paid(d))} {db.currency} "
                f"(কম {money(deposit_remaining(d))})")
    if d.get("flag_reason") == "fake_txid" and d.get("status") == "rejected":
        return ("\n   🚫 *অটো-রিজেক্ট:* TrxID-তে কোনো SMS এসেনি "
                "(ফোন অনলাইন ছিল) — টাকা জমা হয়নি")
    return ""


async def show_deposit_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                  deposit_id: str) -> None:
    """Re-send a deposit's screenshot to the admin on demand."""
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    dep = db.deposit(deposit_id)
    if not dep:
        return await safe_answer(update, "⚠️ Deposit not found.", alert=True)
    photo = dep.get("photo")
    await safe_answer(update)

    claimed = deposit_claimed(dep)
    paid = deposit_paid(dep)
    remaining = deposit_remaining(dep)
    progress = ""
    if paid > 0:
        progress = (
            f"🧩 Received: *{money(paid)} {db.currency}* / "
            f"claimed: *{money(claimed)} {db.currency}*\n"
            f"⏳ left: *{money(remaining)} {db.currency}* • "
            f"{deposit_progress_bar(dep)}\n"
        )
    reasons = deposit_stuck_reasons(dep)
    warn = ""
    if reasons:
        warn = f"⚠️ state: `{', '.join(reasons)}`\n"
    # Why this row is frozen, spelled out in money — an admin decides
    # with the numbers in front of them, never with a bare status word.
    flag = ""
    if dep.get("flag_reason") == "underpay":
        flag = (
            f"🧊 *UNDERPAY HOLD (ফ্রিজ): claimed {money(claimed)} {db.currency} "
            f"but only {money(paid)} arrived — short "
            f"{money(remaining)} {db.currency}.*\n"
            f"   ↳ No balance was credited. Approve credits what arrived; "
            f"Reject cancels.\n"
        )
    elif dep.get("flag_reason") == "fake_txid" and dep.get("status") == "rejected":
        flag = (
            "🚫 *AUTO-REJECTED — TrxID matched no SMS while the phone was "
            "online.*\n"
            "   ↳ Unblock reopens it (SMS can still settle it), or verify "
            "the real payment and Approve.\n"
        )

    body = (
        f"📸 *Deposit screenshot*\n"
        f"🆔 `{code(dep['id'])}`\n"
        f"💵 {deposit_amount(dep)} {db.currency}\n"
        f"{progress}"
        f"🧾 TxID: `{code(dep.get('txid', ''))}`\n"
        f"💳 {esc(dep.get('method', ''))}\n"
        f"👤 User ID: `{dep['user_id']}`\n"
        f"📌 Status: `{dep.get('status', 'pending')}`\n"
        f"{flag}"
        f"{warn}"
        f"🕒 {fmt_ts(dep.get('time'))}"
    )
    if not photo:
        body += "\n\nℹ️ No screenshot was sent."
        return await safe_send(update.effective_chat.id, body,
                               reply_markup=admin_deposits([dep]))
    sent = await safe_send_photo(
        context.bot, update.effective_chat.id, photo, caption=body,
        reply_markup=admin_deposits([dep]),
    )
    if sent is None:
        await safe_send(update.effective_chat.id, body,
                        reply_markup=admin_deposits([dep]))


def order_auto_kb(order_id: str) -> InlineKeyboardMarkup:
    """Order record for an AUTO product — already delivered, so there is
    nothing to approve. Only "view" and "back" are offered."""
    return InlineKeyboardMarkup([
        [ib("✅ Delivered Automatically", G, ICON["ok"], callback_data="noop")],
        [ib("↩ Back", B, ICON["back"], callback_data="ad:orders")],
    ])


async def send_rest_deposit(context: ContextTypes.DEFAULT_TYPE,
                            dep: dict, photo: str = "") -> None:
    """Tell admins about an instalment of an unfinished deposit.

    A part-payment is not an error — the user simply paid less than they
    claimed so far. Admins get the progress so nobody has to guess why a
    deposit is still pending.
    """
    bot = context.bot
    admins = admin_id_list()
    if not admins:
        return
    claimed = deposit_claimed(dep)
    paid = deposit_paid(dep)
    remaining = deposit_remaining(dep)
    cur = deposit_unit(dep)
    text = (
        f"🧩 *The rest of the payment arrived*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 `{code(dep['id'])}`\n"
        f"👤 User: `{dep['user_id']}`\n"
        f"💰 Total claimed: *{money(claimed)} {cur}*\n"
        f"✅ So far: *{money(paid)} {cur}*\n"
        f"⏳ left: *{money(remaining)} {cur}*\n"
        f"🧾 TxID: `{code(dep.get('txid', ''))}`\n"
        f"📸 Screenshot: {'✅ attached' if (photo or dep.get('photo')) else '❌ none'}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"The status is still *PENDING* — it approves itself as soon as the user sends the rest."
    )
    markup = admin_deposits([dep])
    shot = photo or dep.get("photo") or ""
    for uid in admins:
        try:
            if shot:
                sent = await safe_send_photo(bot, uid, shot, caption=text,
                                             reply_markup=markup)
                if sent is None:
                    sent = await safe_send(bot, uid, text, reply_markup=markup)
            else:
                sent = await safe_send(bot, uid, text, reply_markup=markup)
            _remember_card(dep, uid, sent)
        except Exception as _e:
            log.warning("send_rest_deposit: failed to notify admin %s: %s", uid, _e)
    try:
        await db.save()
    except Exception as _e:
        log.warning("send_rest_deposit: db.save failed: %s", _e)


async def send_new_order(context: ContextTypes.DEFAULT_TYPE, order: dict,
                         auto: bool = False) -> None:
    """Alert every admin IN THE BOT (DM) about a new order.

    ``auto=True`` means the product is auto-delivery: the account has
    already gone to the user, so NO approve/reject buttons are shown.

    No channel post: Approve/Reject buttons are dead in a channel, and
    the public History card already covers the group side.
    """
    bot = context.bot
    admins = admin_id_list()
    if not admins:
        log.error("no admin configured — order notification dropped (%s)",
                  order.get("id"))
        return
    user = await resolve_user_profile(bot, order["user_id"])
    cur = db.currency

    text = (
        "⚡ *Auto-delivery order!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n" if auto else
        "🧾 *New order!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
    ) + (
        f"🆔 Order ID: `{order['id']}`\n"
        f"🧾 Invoice: {order['invoice']}\n"
        f"👤 User: {esc(user.get('name') or '—')} {username_of(order['user_id'])}\n"
        f"🆔 User ID: `{order['user_id']}`\n"
        f"📂 Category: {esc(order.get('cat_name') or order.get('cat') or '—')}\n"
        f"📦 Package: {esc(order['name'])}\n"
        f"🔢 Quantity: {order['qty']} × {money(order['unit'])}\n"
        f"💵 Total: *{money(order['total'])} {cur}*\n"
        f"🕐 Time: {fmt_ts(order['time'])}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    markup = order_auto_kb(order["id"]) if auto else order_verify_kb(order["id"])
    for uid in admins:
        try:
            sent = await safe_send(bot, uid, text, reply_markup=markup)
            _remember_card(order, uid, sent)
        except Exception as _e:
            log.warning("send_new_order: failed to notify admin %s: %s", uid, _e)
    try:
        await db.save()
    except Exception as _e:
        log.warning("send_new_order: db.save failed: %s", _e)


async def post_history(context: ContextTypes.DEFAULT_TYPE, order: dict) -> None:
    """Push the AUTO DELIVERY SUCCESS card to the history channel."""
    # Fall back to the environment-variable value when the web panel has not
    # yet saved a channel to the database (common on fresh installs).
    from config import HISTORY_CHANNEL as _HISTORY_CHANNEL
    target = db.setting("history_channel") or _HISTORY_CHANNEL or ""
    if not target:
        return
    # Ask Telegram for the buyer's live profile so the card can never
    # print "Name: —" or "Username: —".
    user = await resolve_user_profile(context.bot, order["user_id"])
    # HTML is mandatory: the card is built with <b>/<code>/<tg-emoji>.
    # Under the Markdown default Telegram would print the tags as text.
    await safe_send(
        context.bot, normalize_channel(target, fallback=0),
        T.history_delivery(order, user, db.currency),
        parse_mode=HTML,
    )


# ===============================================================
#  DEPOSIT APPROVAL
# ===============================================================
async def approve_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE,
                          deposit_id: str) -> None:
    # Defence in depth: the routers already check this, but this function
    # moves real money and must never be reachable without a check.
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    # The bot and the web panel are two processes over ONE database.json.
    # Reloading here (cheap: the file stamp skips unchanged reads) means a
    # deposit the owner just approved in the BROWSER is seen as approved
    # instantly — the old 60-second lag offered a second Approve button
    # that could credit the same money twice.
    db.reload()
    dep = db.deposit(deposit_id)
    if not dep:
        return await safe_answer(update, "⚠️ Deposit not found.", alert=True)
    # flagged / blocked are deliberately NOT refused here: unblocking and
    # approving are two separate buttons, so an admin can force-approve
    # a frozen deposit from the same screen.
    if dep["status"] == "approved":
        return await safe_answer(update, "⚠️ Already approved (bot or web panel). No balance was added again.", alert=True)
    if dep["status"] == "rejected":
        return await safe_answer(update, "⚠️ Already rejected (bot or web panel).", alert=True)
    # Balance moved in an older build but the status never stuck — repair it
    # instead of paying the same money a second time.
    if dep.get("credited"):
        dep["status"] = "approved"
        dep["handled_at"] = now()
        await db.save()
        return await safe_answer(
            update,
            "⚠️ This deposit was already credited. Status repaired — no balance was added again.",
            alert=True)

    # ── TrxID burn-once guard ──────────────────────────────────────
    # A TrxID that already ran through another deposit can never pay
    # out a second time. If a duplicate still reaches an admin and the
    # admin approves it — by mistake or on pressure — the approval does
    # NOT happen: the row auto-rejects, the admin is told exactly why,
    # and no balance moves unless the guard finds nothing.
    for key in deposit_txids(dep):
        hits = db.deposits_using_txid(key, exclude_id=deposit_id)
        if hits:
            other = str(hits[0].get("id") or "?")
            note = f"auto-reject: TxID {key} already used in deposit {other}"
            dep["status"] = "rejected"
            dep["note"] = ((dep.get("note") or "") + f" — {note}").strip()
            dep["handled_at"] = now()
            await db.save()
            decision = T.deposit_dup_auto_rejected(dep, other, db.currency)
            await safe_answer(update, "🛑 Duplicate TxID — auto-rejected!", alert=True)
            # decision is HTML (<b>/<code>) — the card sync and the
            # fallback send must parse it as HTML, not Markdown, or the
            # admin reads literal <b> tags around the warning.
            edited = await _sync_admin_cards(context.bot, dep, decision,
                                             back_home(), parse_mode="HTML")
            if getattr(update.effective_chat, "id", 0) not in edited:
                await safe_send(update.effective_chat.id, decision,
                                reply_markup=back_home(), parse_mode=HTML)
            await _drop_waiting(dep, context.bot)
            await safe_send(
                dep["user_id"],
                T.deposit_rejected(
                    dep, "This TrxID was already used in another request.",
                    db.currency, unit=deposit_unit(dep)),
                parse_mode=HTML,
            )
            return

    # A part-paid deposit is only worth what actually arrived. The user is
    # told exactly what they got and what is still outstanding, so an
    # admin can never over-credit by accident.
    amount = deposit_credit_amount(dep)
    if amount <= 0:
        if dep.get("flag_reason") == "fake_txid":
            # Auto-rejected for silence, not for a decision — and after an
            # Unblock the row sits open with still nothing verified, so
            # there is literally no money here to credit either way.
            if dep.get("no_auto_reject"):
                return await safe_answer(
                    update,
                    "⚠️ No money has been verified on this deposit yet (no "
                    "SMS matched the TrxID). It settles by itself the moment "
                    "the SMS arrives — or press ❌ Reject to cancel it.",
                    alert=True)
            return await safe_answer(
                update,
                "🚫 No SMS ever matched this TrxID — it was auto-rejected. "
                "Press 🔓 Unblock to reopen it, or verify the real payment "
                "first.",
                alert=True)
        return await safe_answer(update, "⚠️ No money was received. Unblock it first.",
                                 alert=True)
    claimed = deposit_claimed(dep)

    # 💱 Write the decision BEFORE the balance. add_balance() saves, and
    # that save must carry status=approved as well — otherwise the money
    # moves while the row stays Pending (and the next click pays again).
    # `amount` (the credit) is the SHOP currency; a taka row keeps its
    # money fields in TK: full approval = the whole claim, a part
    # approval = exactly the taka that was verified.
    if deposit_is_bdt(dep):
        dep["paid_amount"] = deposit_paid(dep) or claimed
    else:
        dep["paid_amount"] = amount
    dep["status"] = "approved"
    dep["credited"] = True
    dep["credited_at"] = now()
    dep["handled_by"] = update.effective_user.id
    dep["handled_at"] = now()

    balance = await db.add_balance(dep["user_id"], amount)
    if db.upgrade_user_on_deposit(dep["user_id"]):
        await db.save()

    # A part-paid deposit must not silently look complete. `remaining`
    # already reflects the money just written above — never subtract the
    # credit a second time.
    still_owed = deposit_remaining(dep)
    row_unit = deposit_unit(dep)
    rest_note = ""
    # An underpay-flagged row that was approved short is CLOSED — the
    # SMS matcher never touches an approved row again, so "send the rest
    # here" would point the user at a hole. deposit_approved() already
    # tells them to open a new deposit instead.
    if still_owed > 0 and dep.get("flag_reason") != "underpay":
        rest_note = (
            f"\n\n🧩 This was a part payment.\n"
            f"✅ Credited now: <b>{money(amount)} {db.currency}</b>\n"
            f"⏳ Still left: <b>{money(still_owed)} {row_unit}</b>\n"
            "Send the rest and it is credited too."
        )

    # Referral commission: the Refer & Earn screen promises the referrer a
    # cut when their friend deposits. Nothing ever paid it, so the
    # advertised number stayed 0 forever.
    reward = ""
    payer = db.get_user(dep["user_id"]) or {}
    ref_by = payer.get("ref_by")
    if (ref_by and int(ref_by) != int(dep["user_id"])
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
                    await db.save()
                    await safe_send(
                        context.bot, int(ref_by),
                        "🎁 *Referral commission!*\n━━━━━━━━━━━━━━━━━\n"
                        f"Your referral user made a deposit.\n"
                        f"💰 Commission: *+{money(commission)} {db.currency}*\n"
                        f"🏦 Balance: *{money(referrer['balance'])} {db.currency}*",
                    )
                    reward = f"\n🎁 Referral commission: +{money(commission)} {db.currency}"

    await _drop_waiting(dep, context.bot)
    await safe_send(
        context.bot, dep["user_id"],
        T.deposit_approved(dep, balance, db.currency,
                           unit=deposit_unit(dep)) + rest_note,
        reply_markup=InlineKeyboardMarkup([
            [ib("🛒 Buy Now", G, ICON["rocket"], callback_data="menu:buy")]
        ]),
        parse_mode=HTML,
    )
    admin_line = "✅ **Deposit approved!**\n\n"
    if still_owed > 0:
        admin_line += (
            f"🧩 part: *{money(claimed - still_owed)}/{money(claimed)} "
            f"{row_unit}*\n"
            f"⏳ left: *{money(still_owed)} {row_unit}*\n"
        )
    else:
        admin_line += f"💵 +{money(amount)} {db.currency}\n"
    admin_text = (
        admin_line +
        f"🆔 `{deposit_id}`\n"
        f"👤 User: `{dep['user_id']}`\n"
        f"💰 New balance: {money(balance)} {db.currency}"
        f"{reward}"
    )
    await safe_answer(update, "✅ Approved!")
    # Sync EVERY admin's card (not just the tapped one) so no screen keeps
    # live Approve/Reject buttons for money that is already paid out.
    edited = await _sync_admin_cards(context.bot, dep, admin_text,
                                     back_home())
    if getattr(update.effective_chat, "id", 0) not in edited:
        await safe_edit(update, admin_text, reply_markup=back_home())


async def unblock_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE,
                          deposit_id: str) -> None:
    """Free a frozen deposit (flagged / blocked / half-stuck).

    The admin's universal rescue button: whatever state the deposit is
    in, it comes back to a state the money actually warrants, and the
    user's fraud counter is reset so they can deposit again.
    """
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    # Fresh state from disk: unblocking a row the web panel just approved
    # would reopen it and hand the same money out twice.
    db.reload()
    dep = db.deposit(deposit_id)
    if not dep:
        return await safe_answer(update, "⚠️ Deposit not found.", alert=True)
    was = dep.get("status", "pending")
    if was in ("approved", "rejected"):
        # The ONE rejection Unblock may open: a claim the sweeper
        # auto-rejected for "no SMS ever matched" — a bet on silence, not
        # an admin's money decision. reopen_deposit() puts it back in the
        # queue and stamps no_auto_reject so it never loops.
        if not (was == "rejected" and dep.get("flag_reason") == "fake_txid"
                and not dep.get("credited")):
            return await safe_answer(update, "ℹ️ This deposit was already processed.",
                                     alert=True)

    user_id = int(dep.get("user_id", 0))
    # The blocked rows go back to PENDING, never to "rejected": an unblock
    # means "let this customer pay", and a rejection is a decision the
    # owner has to make on purpose (it says the money is not coming).
    # This is the same rule the web panel follows.
    info = await db.reset_user_fraud(user_id, deposit_status="pending")
    dep = await db.reopen_deposit(deposit_id, admin_id=update.effective_user.id)

    remaining = deposit_remaining(dep)
    paid = deposit_paid(dep)
    if dep.get("flag_reason") == "fake_txid" and dep.get("no_auto_reject"):
        # A reopened auto-reject has NOTHING received — "pay the rest"
        # would send the user looking for a button that cannot help them.
        await safe_send(
            context.bot, user_id,
            f"🔓 *আপনার ডিপোজিট আবার চালু হয়েছে*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 `{code(dep['id'])}`\n"
            f"💰 দাবি: *{money(deposit_claimed(dep))} {deposit_unit(dep)}*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            "✅ অ্যাডমিন ডিপোজিটটি আবার খুলে দিয়েছেন।\n"
            "📲 SMS পৌঁছালে এটা নিজে থেকেই সেটেল হবে।\n"
            "📞 সত্যিই টাকা পাঠিয়েছেন? স্ক্রিনশটসহ 🆘 Support-এ জানান।",
        )
    else:
        await safe_send(
            context.bot, user_id,
            f"🔓 *Your deposit was unblocked!*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 `{code(dep['id'])}`\n"
            f"💰 Total claimed: *{money(deposit_claimed(dep))} {db.currency}*\n"
            f"✅ Received: *{money(paid)} {db.currency}*\n"
            f"⏳ left: *{money(remaining)} {db.currency}*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            "You can deposit normally now. If something is left, "
            "press the Deposit → 💰 *Pay the rest* button.",
        )
    await safe_answer(update, "🔓 Unblocked!")
    await safe_edit(
        update,
        f"🔓 **Deposit unblocked!**\n\n"
        f"🆔 `{deposit_id}`\n"
        f"👤 User: `{user_id}`\n"
        f"🔄 Previous status: `{was}` → `{dep.get('status')}`\n"
        f"✅ received: {money(paid)} • ⏳ left: {money(remaining)} {db.currency}\n"
        f"🧹 fraud counter reset • "
        f"deposits unblocked: {info['unblocked_deposits'] if info else 0}",
        reply_markup=InlineKeyboardMarkup([
            [ib("🚨 Fix problems", B, ICON["warn"], callback_data="ad:fix")],
            [ib("↩ Back", B, ICON["back"], callback_data="ad:deposits")],
        ]),
    )


async def open_fix_screen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The admin's rescue screen: everything that needs a human."""
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    rows = db.stuck_deposits()
    counts = db.deposit_issue_counts()

    body = (
        "🚨 *Stuck deposits*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"⛔️ blocked: *{counts.get('blocked', 0)}* • "
        f"⚠️ flagged: *{counts.get('flagged', 0)}*\n"
        f"🧩 partial: *{counts.get('partial', 0)}* • "
        f"💸 credited but the status is stuck: "
        f"*{counts.get('credited_but_not_approved', 0)}*\n"
        f"🚫 auto-rejected (no SMS): "
        f"*{counts.get('auto_rejected_no_sms', 0)}*\n"
        f"📋 Total problems: *{counts.get('stuck', 0)}*\n"
    )
    if rows:
        body += "\n" + "\n".join(
            f"{'⛔️' if d.get('status') == 'blocked' else '⚠️' if d.get('status') == 'flagged' else '🚫' if d.get('flag_reason') == 'fake_txid' else '🧩'} "
            f"`{code(d['id'])}` • {money(deposit_paid(d))}/{money(deposit_claimed(d))} "
            f"{db.currency} • 👤 `{d.get('user_id')}`\n"
            f"   ↳ {', '.join(deposit_stuck_reasons(d))}"
            for d in rows[:12]
        )
        body += "\n\n👇 Press 🔓 **Unblock** on any of them to release it."
    else:
        body += "\n\n✅ All good — no stuck deposits."
    return await safe_edit(update, body, reply_markup=admin_fix_kb(rows))


async def unblock_all_deposits(update: Update,
                               context: ContextTypes.DEFAULT_TYPE) -> None:
    """One-tap rescue: unblock every flagged/blocked deposit."""
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    rows = [d for d in db.stuck_deposits()
            if d.get("status") in ("flagged", "blocked")]
    if not rows:
        return await safe_answer(update, "✅ Nothing is stuck.", alert=True)
    users = set()
    for d in rows:
        await db.reopen_deposit(d["id"], admin_id=update.effective_user.id)
        uid = int(d.get("user_id", 0))
        if uid:
            users.add(uid)
            # pending, not rejected — the same rule as the single unblock
            await db.reset_user_fraud(uid, deposit_status="pending")
    await safe_answer(update, f"🔓 {len(rows)} unblocked!")
    await open_fix_screen(update, context)


async def reject_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         deposit_id: str) -> None:
    """Reject a deposit.

    Two steps on purpose: the first press asks for a reason and stores the
    pending id, the admin types the reason (consumed by the admin text
    wizard), and only then is the deposit actually rejected. Previously
    ``reject_note`` was only ever POPPED and never SET, so every rejected
    # deposit told the user "cancelled for no reason" no matter what
    the admin wanted to say.
    """
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    # Fresh state from disk: a web-panel decision must be honoured here
    # too, not re-processed from a minute-old in-memory copy.
    db.reload()
    dep = db.deposit(deposit_id)
    if not dep:
        return await safe_answer(update, "⚠️ Deposit not found.", alert=True)
    if dep["status"] in ("approved", "rejected"):
        return await safe_answer(update, "⚠️ This deposit was already processed.", alert=True)

    context.user_data["adm"] = {
        "step": "deposit_reject_note",
        "deposit_id": deposit_id,
    }
    await safe_answer(update, "📝 Send the reason for the rejection.", alert=True)
    await safe_send(
        update.effective_chat.id,
        f"📝 *Write the rejection reason*\n━━━━━━━━━━━━━━━━━\n"
        f"🆔 Deposit: `{code(dep['id'])}`\n"
        f"💵 {money(dep.get('amount', 0))} {db.currency}\n\n"
        "The user will see this reason. Write /cancel to abort.",
        reply_markup=admin_cancel_kb("home"),
    )


async def _finish_reject_deposit(update, context, deposit_id: str,
                                note: str) -> bool:
    """Apply the rejection. Returns True — the message WAS consumed.

    Returning a falsy value here would make bot.text_router fall through
    to the user panel and treat the admin's reason as a customer message.
    """
    dep = db.deposit(deposit_id)
    context.user_data.pop("adm", None)
    context.user_data.pop("reject_note", None)
    if not dep:
        await safe_send(update.effective_chat.id, "⚠️ Deposit not found.")
        return True
    # The reason arrives seconds after the first tap — re-read the row so
    # an approval that landed in the browser meanwhile is never rejected.
    db.reload()
    dep = db.deposit(deposit_id) or dep
    # Only a DECISION already made stops this: the web panel can reject
    # pending, flagged, partial and blocked rows (no money moves either
    # way), and the bot must behave identically — the old
    # `!= "pending"` guard made every ❌ Reject on a flagged/blocked row
    # die with "already processed" AFTER asking for the reason.
    if dep["status"] in ("approved", "rejected"):
        await safe_send(update.effective_chat.id,
                        "⚠️ This deposit was already processed.")
        return True
    # An explicit reject is the ADMIN's decision from here on — drop the
    # sweeper's fake-TrxID flag so the late-SMS matcher, the Fix screens
    # and Unblock can never treat this deliberate rejection as an
    # auto-reject again (no reject/unblock loop, no surprise credit).
    if dep.get("flag_reason") == "fake_txid":
        dep.pop("flag_reason", None)
    await db.set_deposit_status(deposit_id, "rejected", note=note,
                                admin_id=update.effective_user.id)
    dep = db.deposit(deposit_id) or dep
    await _drop_waiting(dep, context.bot)
    await safe_send(context.bot, dep["user_id"],
                    T.deposit_rejected(dep, note, db.currency,
                                       unit=deposit_unit(dep)),
                    parse_mode=HTML)
    decision = (
        f"❌ **Deposit rejected!**\n\n🆔 `{deposit_id}`\n"
        f"👤 User: `{dep['user_id']}`\n"
        f"💵 {money(dep.get('amount', 0))} {db.currency}\n"
        f"💬 Reason: {esc(note)}"
    )
    # Every admin's card loses its buttons, not just the acting admin's.
    edited = await _sync_admin_cards(context.bot, dep, decision, back_home())
    if getattr(update.effective_chat, "id", 0) not in edited:
        await safe_send(update.effective_chat.id, decision,
                        reply_markup=back_home())
    return True


# ===============================================================
#  ORDER APPROVAL + AUTO DELIVERY
# ===============================================================
async def approve_order(update: Update, context: ContextTypes.DEFAULT_TYPE,
                        order_id: str) -> None:
    # Fresh state from disk — the web panel may have delivered/rejected
    # this order a second ago.
    db.reload()
    order = db.order(order_id)
    if not order:
        return await safe_answer(update, "⚠️ Order not found.", alert=True)
    if order["status"] not in ("pending", "approved"):
        return await safe_answer(update, "⚠️ This order was already processed.", alert=True)

    product = db.product(order["product_id"])
    if not product:
        return await safe_answer(update, "⚠️ The product was deleted.", alert=True)

    mode = product.get("delivery_mode", "auto")

    # ---- MANUAL MODE: admin confirms, then manually types content ----
    if mode == "manual":
        await db.set_order_status(order_id, "approved", admin_id=update.effective_user.id)
        context.user_data["adm"] = {"step": "manual_deliver", "order_id": order_id}
        return await safe_edit(
            update,
            f"📋 *Manual Delivery*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🧾 Invoice: `{order['invoice']}`\n"
            f"👤 User: `{order['user_id']}`\n"
            f"📦 {esc(order['name'])} x{order['qty']}\n\n"
            "Now send the delivery content.\n"
            "_(one account per line, or any text)_",
            reply_markup=InlineKeyboardMarkup([
                [ib("❌ Cancel & Refund", R, ICON["no"], callback_data=f"or:{order_id}")]
            ]),
        )

    # ---- AUTO MODE ----
    # The real constraint is the ITEM POOL, not the stock counter —
    # except Trusted Mail (kind tmail): its delivery is generated through
    # the mail API, so no item pool applies.
    if product.get("kind") != "tmail":
        pool_n = len(product.get("items") or [])
        if pool_n < order["qty"] and not product.get("content"):
            await safe_answer(update, "⚠️ The item pool is empty. Add accounts first.", alert=True)
            return await safe_edit(
                update,
                "⚠️ *The item pool is empty!*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"📦 Product: {esc_bold(product.get('name', '—'))}\n"
                f"🔢 Order needs: *{order['qty']}* items\n"
                f"🧬 In the pool: *{pool_n}*\n"
                f"📦 Stock counter: *{product.get('stock', 0)}*\n\n"
                "👉 Go to the product and add more accounts with **Bulk Add**.",
                reply_markup=InlineKeyboardMarkup([
                    [ib("📦 Go to Product", G, ICON["file"],
                        callback_data=f"pm:{product['id']}")],
                    [ib("🏠 Admin Home", B, ICON["back"], callback_data="ad:home")],
                ]),
            )

    await _do_auto_deliver(update, context, order, product)


# ---------------------------------------------------------------
#  AUTO DELIVERY CORE
# ---------------------------------------------------------------
# The pool reservation itself lives in storage.reserve_auto_items()
# under storage.auto_delivery_lock, so "check stock -> take the money ->
# pop the items" is one indivisible step.


def _format_item(item, kind: str, product: dict = None) -> str:
    """Render one delivered line according to the product kind / item_format.

    An item is normally a plain STRING ("email:password"), but it can
    also arrive as a dict ({"content": "..."}) — the web panel and the
    Telegram wizard have both written it that way over the years. A
    dict used to crash the whole delivery ("'dict' object has no
    attribute 'split'"), so the buyer paid and got NOTHING. Normalise
    it here, once, before any formatting.
    """
    if isinstance(item, dict):
        item = (item.get("content") or item.get("text") or
                item.get("value") or "")
    item = str(item or "")
    if kind == "tmail":
        email = item.split("|", 1)[0].strip() if "|" in item else item.strip()
        return (
            "📬 *Trusted Mail*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"✉️ Email: `{email}`\n"
            "♻️ This email can be used again.\n"
            "📬 Press the button below to check the inbox.\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
    # The product TYPE decides the card. item_format only fills in for
    # types that say nothing about the shape of the line (generic /
    # custom category) — it must never OUTRANK the type: every product
    # saved from the web form carries the default item_format
    # "email_pass", so letting it win turned a Proxy delivery into the
    # "Account" card (and, with kind left as vpn, into "VPN / Account").
    if kind in ("vpn", "mail", "mail_ai", "mail_otp", "mail_horizon") or (
            kind != "proxy"
            and product and product.get("item_format") in ("email_pass", "email_pass_2fa")):
        # Detect the format: email:password or email:password:2fa_token
        fmt = (product or {}).get("item_format", "email_pass")
        parts = item.split(":", 2)   # at most 3 segments
        kind_label = {"vpn": "VPN", "mail_ai": "Meta AI",
                      "mail_otp": "Meta AI OTP",
                      "mail_horizon": "Meta Horizon"}.get(kind, "Account")
        if len(parts) >= 2:
            email  = parts[0].strip()
            passwd = parts[1].strip()
            tfa    = parts[2].strip() if len(parts) >= 3 else ""
            block = (
                f"📧 *{kind_label}*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"✉️ Email: `{email}`\n"
                f"🔑 Password: `{passwd}`\n"
            )
            if tfa and fmt == "email_pass_2fa":
                block += f"🔐 2FA Code: `{tfa}`\n"
            elif tfa:
                # stored as third segment but format not declared — still show it
                block += f"🔐 2FA: `{tfa}`\n"
            block += "━━━━━━━━━━━━━━━━━━━━"
            return block
        # Fallback: single-field item (plain email or CD key)
        return (
            f"📧 *{kind_label}*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🔑 Account: `{item.strip()}`\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
    if kind == "proxy":
        # Parse proxy item: common formats are:
        # host:port:user:pass  OR  user:pass@host:port  OR  host:port (no auth)
        #
        # FIX: backtick spans in legacy Markdown are LITERAL — escape chars
        # like \_ show verbatim instead of hiding the underscore.
        # Use code() (strips backticks only) instead of esc() here so
        # usernames like "tgXYZ_uc48-country-US" render clean, not "tgXYZ\_uc48".
        from importers import parse_proxy as _pp
        parsed = _pp(item)
        if parsed and parsed.get("host"):
            host = parsed["host"]
            port = str(parsed["port"])
            user = parsed.get("user", "")
            pwd  = parsed.get("pass", "")
            auth_lines = ""
            if user:
                auth_lines = (
                    f"👤 *Username:*\n`{code(user)}`\n\n"
                    f"🔑 *Password:*\n`{code(pwd)}`\n\n"
                )
            full = f"{host}:{port}"
            if user:
                full += f":{user}:{pwd}"
            data_amount = ""
            if product:
                amt = product.get("data_amount", "")
                unit = product.get("data_unit", "MB")
                if amt and str(amt).strip():
                    data_amount = f"💾 *Data:* {amt}{unit}\n"
            return (
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🌐 *Host:*\n`{code(host)}`\n\n"
                f"🔌 *Port:*\n`{code(port)}`\n\n"
                + auth_lines +
                "━━━━━━━━━━━━━━━━━━━━\n"
                "📋 *FULL DETAILS*\n"
                + data_amount +
                "🟢 Status: LIVE\n"
                f"🔗 *Proxy Full Details:*\n`{code(full)}`\n\n"
                "💛 Thank You for Staying With Us!"
            )
        # fallback for unparseable proxy — also use code() inside backtick
        return T.DELIVERY_PANEL.format(content=code(item))
    return T.DELIVERY_PANEL.format(content=esc(item))


async def fulfil_auto_order(context, order: dict, product: dict,
                            picked: list | None = None,
                            admin_id: int = 0) -> dict:
    """Send the bought accounts to the buyer and close the order.

    Called the instant a paid AUTO order is placed, so the admin never
    has to approve anything — no tapping, no queue.

    ``picked`` are the items already reserved by
    ``storage.reserve_auto_items()`` during checkout. When it is None
    (the admin's "Approve & Deliver" safety net for an order that
    somehow stayed pending) the pool is reserved here instead.
    """
    kind = product.get("kind", "generic")

    # ---- Trusted Mail (temp-mail API): generate instead of popping -----
    if kind == "tmail":
        return await _fulfil_tmail(context, order, product, admin_id=admin_id)

    if picked is None:
        picked = await db.reserve_auto_items(product["id"], order["qty"])
        if not picked:
            return {"delivered": 0, "stock": product.get("stock", 0), "body": ""}

    # Prevent duplicate delivery - check if already delivered
    if order.get("status") == "delivered":
        return {"delivered": len(picked), "stock": product.get("stock", 0), "body": "Already delivered"}

    # Persist what the buyer received so Order History can re-show the
    # credentials later (Back pressed by mistake -> tap invoice -> recover).
    # The items are stored as plain strings so the history view (and any
    # JSON consumer) always sees the same shape.
    order["delivered"] = [
        (it.get("content") or it.get("text") or it.get("value") or "")
        if isinstance(it, dict) else str(it or "")
        for it in picked
    ]
    order["kind"] = kind
    await db.set_order_status(order["id"], "delivered", admin_id=admin_id)

    record = db.user(order["user_id"])
    record["total_orders"] = record.get("total_orders", 0) + 1
    record["total_spent"] = round(
        record.get("total_spent", 0) + order["total"], 2)
    await db.save()

    body = "\n\n".join(_format_item(p, kind, product=product) for p in picked) or \
        "⚠️ The delivery content could not be found — talk to the admin."

    # Build ONE combined message: order summary + delivery items.
    from storage import money as _money
    order_summary = (
        f"⚡ *Your order has been delivered!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 *Order ID:* `{order['id']}`\n"
        f"🧾 *Invoice:* `{order['invoice']}`\n"
        f"📂 *Category:* {esc(order.get('cat_name') or order.get('cat') or '—')}\n"
        f"📦 *Package:* {esc(order['name'])}\n"
        f"🔢 *Quantity:* {order['qty']}\n"
        f"💵 *Total:* {_money(order['total'])} {db.currency}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔐 Keep the items below safe."
    )

    await safe_send(
        context.bot, order["user_id"],
        order_summary + "\n\n" + body,
        reply_markup=InlineKeyboardMarkup([
            [ib("🛒 Buy More", G, ICON["rocket"], callback_data="menu:buy")],
            [ib("🧾 History", B, ICON["note"], callback_data="menu:orders")],
        ]),
    )

    if kind == "mail_otp":
        await safe_send(
            context.bot, order["user_id"],
            "📧 This account supports OTP. Press the button below to collect the OTP:",
            reply_markup=InlineKeyboardMarkup([
                [ib("🔑 Get OTP", B, ICON["key"],
                    callback_data=f"otp:{order['id']}")]
            ]),
        )

    # 2FA: if the product item_format is email_pass_2fa, send a "Get 2FA Code"
    # button even when kind is not mail_otp (e.g. custom category with 2FA).
    # Proxy lines have no 2FA code, so a proxy product that still carries
    # the account format must not tell the buyer about one.
    fmt = product.get("item_format", "")
    if fmt == "email_pass_2fa" and kind not in ("mail_otp", "proxy"):
        await safe_send(
            context.bot, order["user_id"],
            "🔐 This account has a 2FA code. The code is shown in the delivery above.\n"
            "📋 Copy the 2FA code and enter it when prompted by the app.",
        )

    # FIX: post_history is fire-and-forget — a channel API failure must NEVER
    # cause the caller (user_panel) to see an exception and refund an order
    # that was already successfully delivered and marked "delivered" in the DB.
    try:
        await post_history(context, order)
    except Exception:
        log.exception("post_history failed for order %s — delivery was OK, not refunding",
                      order.get("id"))

    return {"delivered": len(picked), "stock": product.get("stock", 0),
            "body": body}


def tmail_button_rows(order: dict) -> list:
    """📬 Full Message / 🔎 Recent Code per mailbox + 🔄 Generate New Mail.

    Shared by the live delivery message and Order History recovery.
    """
    boxes = order.get("tmail_list") or []
    rows = []
    for idx in range(len(boxes)):
        label = "" if len(boxes) == 1 else f" #{idx + 1}"
        rows.append([
            ib(f"📬 Mail{label} — Full Message", B, ICON["note"],
               callback_data=f"tmail:{order['id']}:full:{idx}"),
            ib(f"🔎 Recent Code{label}", G, ICON["search"],
               callback_data=f"tmail:{order['id']}:code:{idx}"),
        ])
    rows.append([
        ib("🔄 Generate New Mail", G, ICON["upload"],
           callback_data=f"tmail:{order['id']}:new:{max(len(boxes) - 1, 0)}"),
    ])
    return rows


def _tmail_markup(order: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(tmail_button_rows(order))


async def _fulfil_tmail(context, order: dict, product: dict,
                        admin_id: int = 0) -> dict:
    """Trusted Mail delivery — create mailboxes through the mail API.

    All-or-nothing: if any mailbox cannot be created the whole delivery
    fails (the checkout path refunds; the admin path shows the error),
    and whatever was already created is deleted so nothing is wasted.
    """
    import asyncio

    import trusted_mail

    if not trusted_mail.configured():
        raise trusted_mail.TrustedMailError(
            "give the Trusted Mail Base URL / API Key in Settings")

    qty = max(1, int(order.get("qty", 1) or 1))
    boxes: list = []
    error = ""
    for _ in range(qty):
        made = await trusted_mail.a_create_email()
        if not made.get("ok"):
            error = str(made.get("error") or "mailbox create failed")
            break
        boxes.append({
            "email": made.get("email", ""),
            "domain": made.get("domain", ""),
            "token": made.get("token", ""),
            "at": trusted_mail.time.time(),
        })
        if len(boxes) < qty:
            await asyncio.sleep(0.4)   # go easy on the mail site

    if len(boxes) < qty:
        for box in boxes:
            try:
                await trusted_mail.a_delete_email(box["email"])
            except Exception:
                pass
        raise trusted_mail.TrustedMailError(error or "mailbox create failed")

    order["tmail_list"] = (order.get("tmail_list") or []) + boxes
    order["delivered"] = [f"{b['email']}|{b.get('token', '')}" for b in boxes]
    order["kind"] = "tmail"
    await db.set_order_status(order["id"], "delivered", admin_id=admin_id)

    record = db.user(order["user_id"])
    record["total_orders"] = record.get("total_orders", 0) + 1
    record["total_spent"] = round(
        record.get("total_spent", 0) + order["total"], 2)
    await db.save()

    body = "\n\n".join(
        _format_item(f"{b['email']}|{b.get('token', '')}", "tmail")
        for b in boxes)

    await safe_send(
        context.bot, order["user_id"],
        T.delivered_note(order["invoice"]) + "\n\n" + body
        + "\n\n📩 When a code or message arrives, press the *Full Message* "
        "and *Recent Code* buttons below.",
        reply_markup=_tmail_markup(order),
    )

    # FIX: same guard as fulfil_auto_order — post_history must not cause refund
    try:
        await post_history(context, order)
    except Exception:
        log.exception("post_history failed for tmail order %s — delivery was OK",
                      order.get("id"))
    return {"delivered": len(boxes), "stock": product.get("stock", 0),
            "body": body}


async def _do_auto_deliver(update, context, order: dict, product: dict) -> None:
    """Admin pressed "Approve & Deliver" on an auto product."""
    # fulfil_auto_order() already pushes the history-channel card itself,
    # so nothing more to post here (a second call duplicated every card).
    await fulfil_auto_order(
        context, order, product,
        admin_id=getattr(update.effective_user, "id", 0),
    )
    await safe_answer(update, "✅ Delivered!")
    await safe_edit(
        update,
        "✅ *AUTO DELIVERY SUCCESS!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🧾 Invoice: {order['invoice']}\n"
        f"👤 User: `{order['user_id']}`\n"
        f"📦 {esc(order['name'])} x{order['qty']}\n"
        f"💵 {money(order['total'])} {db.currency}\n"
        f"📦 Stock left: {product['stock']}",
        reply_markup=back_home(),
    )


async def reject_order(update: Update, context: ContextTypes.DEFAULT_TYPE,
                       order_id: str) -> None:
    db.reload()
    order = db.order(order_id)
    if not order:
        return await safe_answer(update, "⚠️ Order not found.", alert=True)
    if order["status"] != "pending":
        return await safe_answer(update, "⚠️ This order was already processed.", alert=True)

    await safe_answer(update)
    return await safe_edit(
        update,
        f"❌ *Reject Order — Select Reason*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🧾 Invoice: `{order.get('invoice', '')}`\n"
        f"👤 User: `{order.get('user_id', '')}`\n"
        f"📦 Package: {esc(order.get('name', ''))}\n"
        f"💰 Refund: *{money(order.get('total', 0))} {db.currency}*\n\n"
        "Pick a reason to send to the customer:",
        reply_markup=InlineKeyboardMarkup([
            [ib("📦 Out of Stock", R, ICON["no"], callback_data=f"orx:{order_id}:stock")],
            [ib("🛑 Invalid Details / Error", R, ICON["warn"], callback_data=f"orx:{order_id}:invalid")],
            [ib("❌ Cancelled by Admin", R, ICON["no"], callback_data=f"orx:{order_id}:cancelled")],
            [ib("✍️ Type Custom Reason", B, ICON["note"], callback_data=f"orx:{order_id}:custom")],
            [ib("↩ Go Back", G, ICON["back"], callback_data="ad:orders")],
        ]),
    )


async def finish_reject_order(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             order_id: str, reason: str = "") -> None:
    db.reload()
    order = db.order(order_id)
    if not order:
        return await safe_answer(update, "⚠️ Order not found.", alert=True)
    if order["status"] != "pending":
        return await safe_answer(update, "⚠️ This order was already processed.", alert=True)

    await db.set_order_status(order_id, "rejected", admin_id=update.effective_user.id)
    balance = await db.add_balance(order["user_id"], order["total"])
    note = reason or "The order was cancelled by the store administrator."
    # Kept on the row so the web panel's order-detail view can show WHY
    # this order was rejected (the customer message alone is not stored).
    order["reject_reason"] = note
    await db.save()

    await safe_send(
        context.bot, order["user_id"],
        "❌ *Your order was cancelled!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🧾 Invoice: {order['invoice']}\n"
        f"📦 Package: {esc(order['name'])}\n"
        f"💰 Refunded: *{money(order['total'])} {db.currency}*\n"
        f"🏦 Balance: *{money(balance)} {db.currency}*\n"
        f"💬 Reason: {note}",
        reply_markup=InlineKeyboardMarkup([
            [ib("🛒 Buy Again", G, ICON["rocket"], callback_data="menu:buy")]
        ]),
    )
    if update.callback_query:
        await safe_answer(update, "❌ Rejected and refunded.")
        await safe_edit(update, f"❌ **Order rejected & refunded!**\n\n🧾 `{order['invoice']}`\n"
                                f"👤 `{order['user_id']}`\n"
                                f"💰 Refunded: {money(order['total'])} {db.currency}\n"
                                f"💬 Reason: {note}",
                        reply_markup=back_home())
    else:
        await safe_send(update.effective_chat.id,
                        f"❌ **Order rejected & refunded!**\n\n🧾 `{order['invoice']}`\n"
                        f"👤 `{order['user_id']}`\n"
                        f"💰 Refunded: {money(order['total'])} {db.currency}\n"
                        f"💬 Reason: {note}",
                        reply_markup=back_home())


# ===============================================================
#  REMINDER LOOP  (admin ping after 2 minutes)
# ===============================================================
async def drain_jobs(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Execute jobs queued by external server processes.

    (The Telegram Mini App server was removed by request — this loop
    stays ready for any future process that writes ``db.jobs`` rows: a
    separate server has no bot context, so it queues notify/deliver
    jobs here and this loop picks them up within a minute.)
    """
    import asyncio

    for job in list(db.pending_jobs()):
        kind = job.get("kind")
        try:
            if kind == "notify_deposit":
                dep = db.deposit(job.get("ref"))
                # "partial" counts as still open — a part-paid deposit
                # still needs an admin eye.
                if dep and dep.get("status") in ("pending", "partial"):
                    await send_new_deposit(context, dep, dep["user_id"])
            elif kind == "notify_order":
                order = db.order(job.get("ref"))
                if order:
                    # Mini App queues notify AFTER deliver, so an AUTO order
                    # is already "delivered" when this job runs. The old
                    # `== "pending"` check silently dropped every one of
                    # those admin alerts. Delivered = auto-style card,
                    # pending = manual card with approve buttons.
                    if order.get("status") == "pending":
                        await send_new_order(context, order)
                    elif order.get("status") == "delivered":
                        await send_new_order(context, order, auto=True)
            elif kind == "deliver_order":
                order = db.order(job.get("ref"))
                if not order or order.get("status") != "pending":
                    pass
                else:
                    product = db.product(order.get("product_id"))
                    picked = job.get("payload", {}).get("items") or []
                    if product and picked:
                        await fulfil_auto_order(context, order, product,
                                                picked=picked, admin_id=0)
                    else:
                        # Nothing to deliver — refund instead of silently
                        # taking the buyer's money for nothing.
                        order["reject_reason"] = (
                            "Nothing to deliver — automatic refund.")
                        await db.add_balance(order["user_id"], order.get("total", 0))
                        await db.set_order_status(order["id"], "rejected")
                        await safe_send(
                            context.bot, order["user_id"],
                            "⚠️ The order could not be completed — the money was "
                            "refunded. Please talk to the admin.",
                        )
            else:
                log.error("unknown job kind %r (%s)", kind, job.get("id"))
        except Exception as exc:  # never let one bad job stall the loop
            log.exception("job %s (%s) failed: %s", job.get("id"), kind, exc)
        try:
            await db.finish_job(job["id"])
        except Exception:
            pass
        await asyncio.sleep(0)


# Broadcast rows the WEB panel queued (status == "queued"). The web
# process cannot call Telegram — only the bot holds the token's live
# connection — so the web just writes the row and this picks it up.
_BROADCAST_RUNNING = set()


async def _drain_broadcast_queue(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Deliver every broadcast the WEB panel has queued up.

    One row at a time, and never the same row twice (the running set
    guards against a slow run overlapping the next 60s tick). A row that
    blows up is marked failed instead of being retried forever.
    """
    for row in db.pending_broadcasts():
        bc_id = row.get("id")
        if not bc_id or bc_id in _BROADCAST_RUNNING:
            continue
        _BROADCAST_RUNNING.add(bc_id)
        try:
            log.info("broadcast queue: starting %s", bc_id)
            await _broadcast_worker(context.bot, row, broadcast_kb(row))
        except Exception as exc:
            log.exception("queued broadcast %s failed: %s", bc_id, exc)
            row["status"] = "failed"
            row["finished"] = time.time()
            try:
                await db.save_broadcast(row)
            except Exception:
                pass
        finally:
            _BROADCAST_RUNNING.discard(bc_id)


async def reminder_loop(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ping the owner about anything still sitting in a pending queue.

    Also covers deposits. Before, only ORDERS were reminded, so a deposit
    could sit invisible for hours; and the ping was addressed to
    ``config.ADMIN_ID`` which is 0 on most installs and got dropped.
    """
    await drain_jobs(context)
    await _drain_broadcast_queue(context)

    stamp = time.time()
    admins = admin_id_list()
    if not admins:
        return
    touched = False

    for order in db.orders_by_status("pending"):
        if order.get("reminded"):
            continue
        if stamp - order.get("time", stamp) < REMINDER_AFTER:
            continue
        order["reminded"] = True
        touched = True
        for uid in admins:
            await safe_send(
                context.bot, uid,
                f"⏰ *Reminder:* `{esc(order.get('name', ''))}` has been pending since "
                f"{time.strftime('%H:%M:%S')} "
                f"({money(order.get('total', 0))} {db.currency}) — "
                f"user `{order.get('user_id')}`",
                reply_markup=order_verify_kb(order["id"]),
            )

    # [Removed] Deposit reminder loop — per user request, automated deposit
    # reminders (pending/partial/flagged/blocked Telegram pings to admins)
    # have been disabled. The web admin panel shows all deposit statuses
    # in real time; automated polling pings are no longer needed.
    #
    # Original deposit reminder loop (commented out):
    # for dep in db.deposits:
    #     if dep.get("status") not in ("pending", "partial", "flagged", "blocked"):
    #         continue
    #     ... (removed)

    if touched:
        await db.save()


# ---------------------------------------------------------------
#  ☁️ Auto Backup centre (owner only)
# ---------------------------------------------------------------
async def _backup_center(update: Update,
                         context: ContextTypes.DEFAULT_TYPE) -> None:
    """The one screen that answers every backup question at a glance."""
    import backups

    db.reload()
    cfg = backups.backup_settings(db)
    rows = db.data.get("backups") or []
    last = cfg["last"]
    last_txt = ("🕐 Last backup: " + time.strftime(
        "%Y-%m-%d %I:%M %p", time.localtime(last))) if last else "⚠️ No backup yet"
    head = (
        "☁️ *Auto Backup*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📤 Destination: `{cfg['chat'] or '❌ not set'}`\n"
        f"⏱ every {cfg['interval_hours']} hours • ♻️ keep the last {cfg['keep']} copies\n"
        f"{last_txt}\n"
        f"📦 Tracked backups: {len(rows)}\n\n"
        "How it works: the bot zips the database on schedule and sends it to the "
        "destination, deletes the old copies by itself and keeps no file on the server."
    )
    await safe_edit(update, head, reply_markup=backup_mgmt_kb(db))


async def _backup_now(update: Update,
                      context: ContextTypes.DEFAULT_TYPE) -> None:
    """Run one backup right now and report the result inline."""
    import backups

    db.reload()
    cfg = backups.backup_settings(db)
    if not cfg["chat"]:
        return await safe_answer(
            update, "⚠️ Set the destination first.", alert=True)
    await safe_answer(update, "📤 Sending the backup…")
    res = await backups.run_backup(context.bot, db, cfg["chat"], cfg["keep"])
    if res.get("ok"):
        db.settings["backup_last"] = int(time.time())
        await db.save()
        await safe_send(
            update.effective_chat.id,
            f"✅ Backup sent ({res['size'] / 1024.0:.1f} KB)"
            + (f"\n♻️ {res['pruned']} old copies were deleted." if res.get("pruned") else ""),
        )
    else:
        await safe_send(
            update.effective_chat.id,
            "❌ Backup failed: " + esc(str(res.get("error", "unknown"))[:300]),
        )
    return await _backup_center(update, context)


async def _backup_restore(update: Update,
                          context: ContextTypes.DEFAULT_TYPE,
                          index: int = -1) -> None:
    """Ask for confirmation before a tracked backup overwrites the DB."""
    db.reload()
    rows = db.data.get("backups") or []
    if not rows:
        return await safe_answer(
            update, "ℹ️ There are no tracked backups.", alert=True)
    try:
        entry = rows[index]
    except IndexError:
        return await safe_answer(update, "⚠️ The backup could not be found.", alert=True)

    # Confirmation screen — restoring replaces the whole live database.
    when = time.strftime("%Y-%m-%d %I:%M %p", time.localtime(entry.get("time", 0)))
    return await safe_edit(
        update,
        "⚠️ *Are you sure you want to restore?*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 {when} • {entry.get('size', 0) / 1024.0:.1f} KB\n\n"
        "The current database will be replaced by this backup.\n"
        "(a snapshot is kept as `.pre-restore`)",
        reply_markup=InlineKeyboardMarkup([
            [ib("✅ Yes, Restore", R, ICON["warn"],
                callback_data=f"bk:restore:{index}")],
            [ib("❌ No", B, ICON["back"], callback_data="bk")],
        ]))


async def _fj_store(update: Update, context: ContextTypes.DEFAULT_TYPE,
                    entry: dict) -> None:
    """Store one force-join row and show the list again.

    Every entry is a hard Force now (the owner dropped "Optional Join").
    A private invite link (+hash) can never be verified with
    get_chat_member(), so it stays soft and never blocks a customer.
    """
    username = str(entry.get("username") or "").strip()
    if not username:
        context.user_data.pop("adm", None)
        return await safe_answer(update, "⚠️ Which channel?", alert=True)
    if str(username).startswith("+"):
        entry["mode"] = "promo"
    else:
        entry["mode"] = "force"
    entry.setdefault("kind", "channel")
    entry.setdefault("url", f"https://t.me/{username}")
    entry.setdefault("label", f"Join @{username}")
    channels = db.settings.setdefault("force_join_channels", [])
    if any(str((c or {}).get("username", "")).lower() == username.lower()
           for c in channels):
        context.user_data.pop("adm", None)
        return await safe_answer(update, f"{username} already added.", alert=True)
    # The same channel can be EITHER a Force Join gate or the public
    # Product History channel — never both (the two settings fight).
    hist = str(db.setting("history_channel") or "").strip().lstrip("@").lower()
    if hist and hist == username.lower():
        context.user_data.pop("adm", None)
        return await safe_answer(
            update,
            f"⚠️ @{username} is the History channel — remove it from "
            "History first.",
            alert=True)
    channels.append(entry)
    await db.save()
    context.user_data.pop("adm", None)
    await safe_answer(update, f"📢 {username} added as Force Join!")
    return await safe_edit(
        update,
        f"📢 *Channel Management ({len(channels)})*\n"
        "━━━━━━━━━━━━━━━━━\n"
        "🔒 Every entry is a FORCE Join — the customer must join "
        "before the bot works.\n"
        "👥 A group entry gets the people icon.",
        reply_markup=force_join_list_kb(channels),
    )


# ===============================================================
#  ADMIN CALLBACK ROUTER
# ===============================================================
async def on_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Every admin button lands here.

    The work is done by _on_admin_callback_impl(); this wrapper catches a
    malformed callback ("dp" instead of "dp:12"), which used to raise an
    IndexError inside the handler: the button spun until Telegram timed it
    out and the admin saw NOTHING at all.
    """
    # Always reload DB so settings/products changed via web admin are
    # immediately visible in the Telegram admin panel too.
    db.reload()
    try:
        return await _on_admin_callback_impl(update, context)
    except (IndexError, ValueError):
        raw = (update.callback_query.data or "")[:60] if update.callback_query else ""
        log.warning("malformed admin callback: %r", raw)
        return await safe_answer(update, "⚠️ Unknown button.", alert=True)


async def _on_admin_callback_impl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)

    data = update.callback_query.data or ""
    parts = data.split(":")
    head = parts[0]

    if data == "noop":
        return await safe_answer(update)

    # ---------- universal cancel ----------
    # MUST stay above every other admin branch: it is the only handler that
    # clears context.user_data["adm"], so it has to run before anything
    # else can act on the stale state.
    if data == "ad:cancel" or data.startswith("ad:cancel:"):
        dest = data[len("ad:cancel:"):] if ":" in data else "home"
        return await do_admin_cancel(update, context, dest)

    if _helper_denied(update.effective_user.id, data):
        return await safe_answer(
            update, "🔒 This Helper Admin has no permission for that.", alert=True)

    if data == "ad:home":
        return await open_admin_panel(update, context)

    if data == "ad:close":
        await safe_answer(update, "👋 Closed.")
        return await safe_send(update.effective_chat.id, "✅ Panel closed.",
                               reply_markup=main_menu_markup(True, user_id=update.effective_user.id))

    # ---------- stale wizard guard ----------
    # context.user_data["adm"] used to survive every navigation: tapping
    # "Statistics" half-way through "Add Product" left the wizard armed,
    # so the admin's next chat message was silently consumed as the
    # product name. Top-level navigation now drops the wizard; every
    # button a wizard renders for itself keeps it alive.
    if context.user_data.get("adm") and _clears_wizard(data):
        context.user_data.pop("adm", None)

    # ---------- deposits ----------
    if data == "ad:deposits":
        # Every deposit that can still move: pending, part-paid, the
        # frozen ones — and the auto-rejected fake-TrxID claims, which
        # are still an admin's decision (rescue a real payment the phone
        # never forwarded, or let the cancellation stand). Hidden
        # blocked/flagged rows used to make the admin believe the queue
        # was empty.
        def _q_key(d):
            if d.get("status") in ("blocked", "flagged"):
                rank = 0
            elif d.get("status") == "rejected" and d.get("flag_reason") == "fake_txid":
                rank = 1
            else:
                rank = 2
            return (rank, d.get("time", 0))

        rows = [d for d in db.deposits
                if d.get("status") in ("pending", "partial", "flagged", "blocked")
                or (d.get("status") == "rejected"
                    and d.get("flag_reason") == "fake_txid")]
        rows.sort(key=_q_key)
        body = "💳 *Deposit request*\n━━━━━━━━━━━━━━━━━━"
        if rows:
            body += "\n" + "\n".join(
                f"{'⛔️' if d.get('status') == 'blocked' else '⚠️' if d.get('status') == 'flagged' else '🚫' if d.get('flag_reason') == 'fake_txid' else '🧩' if deposit_is_partial(d) else '🆔'} "
                f"`{d['id']}`\n"
                f"💵 {deposit_amount(d)} {db.currency} • "
                f"{esc(d.get('method', ''))} • TxID `{code(d.get('txid', ''))}` • "
                f"👤 `{d.get('user_id')}` • 📸 "
                f"{'✅' if d.get('photo') else '❌'}"
                f"{_deposit_queue_flag(d)}"
                for d in rows[:20]
            )
            body += "\n\n👇 Press the button below to see the screenshot, then ✅ Approve."
            body += "\n⛔️/⚠️ if it stays marked, press 🔓 **Unblock**."
        else:
            body += "\n\n✅ No pending deposits."
        return await safe_edit(update, body, reply_markup=admin_deposits(rows))

    if data == "ad:fix":
        return await open_fix_screen(update, context)

    if head == "dfa":
        return await unblock_all_deposits(update, context)

    if head == "dp":
        return await approve_deposit(update, context, parts[1])

    if head == "dn":
        return await reject_deposit(update, context, parts[1])

    if head == "ds":
        return await show_deposit_screenshot(update, context, parts[1])

    if head == "du":
        return await unblock_deposit(update, context, parts[1])

    # ---------- orders ----------
    if data == "ad:orders":
        rows = db.orders_by_status("pending")
        rows.sort(key=lambda o: o.get("time", 0))
        body = "🧾 *Pending Orders*\n━━━━━━━━━━━━━━━━━━━━"
        if rows:
            body += "\n" + "\n".join(
                f"🧾 {o['invoice']} • {esc(o['name'])} x{o['qty']} • "
                f"{money(o['total'])} {db.currency} • 👤 `{o['user_id']}`"
                for o in rows[:20]
            )
        else:
            body += "\n\n✅ No pending orders."
            body += ("\n\n⚡ *Auto Delivery* orders do not show up here — "
                     "they reach the customer instantly.")
        return await safe_edit(update, body, reply_markup=admin_orders(rows))

    # Auto-delivered orders never enter the pending queue, so they get
    # their own list — otherwise the owner could not track sales.
    # This IS the History: same data the history channel broadcasts.
    if data == "ad:orders:done":
        rows = db.orders_by_status("delivered")
        rows.sort(key=lambda o: o.get("time", 0), reverse=True)
        total = sum(o.get("total", 0) for o in rows)
        body = (
            "📜 *History (Delivered)*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ Total delivered: *{len(rows)}*\n"
            f"💵 Total sales: *{money(total)} {db.currency}*\n"
        )
        if rows:
            body += "\n" + "\n".join(
                f"🧾 {o['invoice']} • {esc(o['name'])} x{o['qty']} • "
                f"{money(o['total'])} {db.currency} • 👤 `{o['user_id']}`"
                for o in rows[:20]
            )
        else:
            body += "\n\nNo order has been delivered yet."
        return await safe_edit(
            update, body,
            reply_markup=admin_orders(rows, switch_to="ad:orders",
                                      empty_text="✅ No delivered orders yet",
                                      title="🧾 Pending Orders"),
        )

    if head == "ov":
        return await view_order(update, context, parts[1])

    if head == "oa":
        return await approve_order(update, context, parts[1])

    if head == "or":
        return await reject_order(update, context, parts[1])

    if head == "orx":
        order_id = parts[1]
        reason_code = parts[2] if len(parts) > 2 else "cancelled"
        if reason_code == "custom":
            context.user_data["adm"] = {"step": "order_reject_note", "order_id": order_id}
            return await safe_edit(
                update,
                f"✍️ *Write the rejection reason:*\n\n"
                "This will be sent to the customer along with a full balance refund.",
                reply_markup=admin_cancel_kb("orders"),
            )
        reasons_map = {
            "stock": "The order was cancelled because the product is out of stock.",
            "invalid": "The order was cancelled due to invalid details.",
            "cancelled": "The order was cancelled by the store administrator.",
        }
        reason_text = reasons_map.get(reason_code, "The order was cancelled.")
        return await finish_reject_order(update, context, order_id, reason_text)

    # ---------- products ----------
    if data == "ad:products":
        await safe_answer(update)
        return await safe_edit(
            update, "📦 *All products*\nClick a product to change it.",
            reply_markup=admin_products(db.products, db.currency,
                                        owner=is_owner(update.effective_user.id)),
        )

    if data == "ad:addprod":
        return await start_add_product(update, context)

    # ---------- clear all products ----------
    # One confirmed tap wipes every product cleanly without restriction.
    if data in ("ad:clr", "ad:clr:yes"):
        total = len(db.products)
        if not total:
            return await safe_answer(update, "ℹ️ There are no products.",
                                     alert=True)
        if data == "ad:clr":
            await safe_answer(update)
            stock = sum(int(p.get("stock", 0) or 0) for p in db.products)
            return await safe_edit(
                update,
                f"⚠️ *Delete every product?*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"📦 Products: *{total}* • total stock: *{stock}*\n\n"
                "🗂 Categories, 👥 users and the 🧾 order history "
                "stay untouched.",
                reply_markup=InlineKeyboardMarkup([
                    [ib("✅ Yes, delete them", R, ICON["trash"],
                        callback_data="ad:clr:yes")],
                    [ib("❌ No", B, ICON["no"], callback_data="ad:home")],
                ]),
            )
        db.data["products"] = []
        await db.save()
        await safe_answer(update, f"🗑 {total} product(s) deleted.")
        return await safe_edit(
            update, "🗑 *Every product was deleted.*",
            reply_markup=back_home())

    if head == "pm":
        try:
            pid = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        return await show_product(update, context, pid)

    if head == "ps":
        try:
            pid, delta = int(parts[1]), int(parts[2])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        current = db.product(pid)
        if not current:
            return await safe_answer(update, "⚠️ Product not found.", alert=True)
        product = await db.update_product(pid, stock=max(current.get("stock", 0) + delta, 0))
        await safe_answer(update, f"📦 Stock: {product['stock']}")
        return await show_product(update, context, pid)

    if head == "pr":
        try:
            pid, field = int(parts[1]), parts[2]
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        return await start_field_edit(update, context, pid, field)

    if head == "sc":
        try:
            pid, cat_id = int(parts[1]), parts[2]
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        if not db.category(cat_id):
            return await safe_answer(update, "⚠️ Category not found.", alert=True)
        await db.update_product(pid, cat=cat_id)
        await safe_answer(update, "📂 Category changed!")
        return await show_product(update, context, pid)

    if head == "k":
        try:
            pid, kind = int(parts[1]), parts[2]
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        from config import PRODUCT_KINDS

        # "generic" is the kind a product gets when its category is one
        # the shop invented (see storage._derive_kind) — it stays
        # assignable so such a product is never stuck.
        if kind not in PRODUCT_KINDS and kind != "generic":
            return await safe_answer(update, "⚠️ Unknown type.", alert=True)
        # The type must belong to the product's category — a crafted
        # callback could otherwise turn a Proxy product into a VPN.
        product = db.product(pid) or {}
        if product and not kind_belongs_to_category(kind, product.get("cat", "")):
            return await safe_answer(
                update, "⚠️ That type does not belong to this category.", alert=True)
        await db.update_product(pid, kind=kind)
        await safe_answer(update, f"✅ Type: {kind}")
        return await show_product(update, context, pid)

    # ---------- 🧿 proxy manager ----------
    if head == "px":
        sub = parts[1] if len(parts) > 1 else ""
        if sub == "menu":
            await safe_answer(update)
            return await _send_proxy_screen(update, context)
        if sub == "add":
            context.user_data["adm"] = {"step": "proxy_add"}
            return await safe_edit(
                update,
                "➕ *Add proxies*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Send them one per line (many at once is fine too):\n\n"
                "`1.2.3.4:8080`\n"
                "`user:pass@1.2.3.4:3128`\n"
                "`socks5://user:pass@1.2.3.4:1080`\n\n"
                "For a big list press 📄 *Add from file*.",
                reply_markup=admin_cancel_kb("home"))
        if sub == "file":
            context.user_data["adm"] = {"step": "proxy_file"}
            return await safe_edit(
                update,
                "📄 *Add proxies from a file*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "` .txt` / `.csv` file *as a document* —\n"
                "one proxy per line (`host:port` or a full URL).",
                reply_markup=admin_cancel_kb("home"))
        if sub in ("check", "checknew"):
            await safe_answer(update)
            return await _run_proxy_check(update, context,
                                          only_new=(sub == "checknew"))
        if sub == "clr":
            if len(parts) > 2 and parts[2] == "yes":
                if not is_owner(update.effective_user.id):
                    return await safe_answer(
                        update, "🔒 Owner only.", alert=True)
                db.data["proxies"] = []
                await db.save()
                await safe_answer(update, "🗑 The list is cleared.")
                return await _send_proxy_screen(update, context)
            return await safe_edit(
                update,
                "⚠️ *Delete every proxy?*\n\n"
                "This cannot be undone!",
                reply_markup=InlineKeyboardMarkup([
                    [ib("✅ Yes, Clear", R, ICON["trash"],
                        callback_data="px:clr:yes")],
                    [ib("❌ No", G, ICON["no"], callback_data="px:menu")],
                ]))
        return await safe_answer(update, "⚠️ Unknown button.", alert=True)

    # wk: = wizard kind selection (add product flow)
    if head == "wk":
        kind = parts[1] if len(parts) > 1 else ""
        flow = context.user_data.get("adm")
        if not flow or flow.get("step") != "addprod":
            return await safe_answer(update, "⚠️ No wizard is open.", alert=True)
        # The type must belong to the category that was picked in step 1 —
        # otherwise a crafted callback could put a VPN into the Proxy
        # category (and the customer would get the wrong delivery).
        cat_id = (flow.get("data") or {}).get("cat", "")
        if not kind_belongs_to_category(kind, cat_id):
            return await safe_answer(
                update, "⚠️ That type does not belong to this category.", alert=True)
        # The name and the emoji of a type come from ONE table
        # (config.PRODUCT_KINDS) — the same one the buttons are built
        # from, so a type can never be offered under a different name.
        from config import PRODUCT_KINDS

        info = PRODUCT_KINDS.get(kind) or {}
        kind_name = str(info.get("name") or kind)
        flow.setdefault("data", {})["kind"]  = kind
        flow["data"]["name"]  = kind_name
        flow["data"]["emoji"] = str(info.get("emoji") or "📦")
        flow["field"] = "price"
        context.user_data["adm"] = flow
        return await safe_edit(
            update,
            f"💵 *{esc(kind_name)} — price*\n\nSend the price (a number only, e.g. 25):",
            reply_markup=admin_cancel_kb("home"),
        )

    if head == "ba":
        try:
            pid, kind = int(parts[1]), parts[2]
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        product = db.product(pid)
        if not product:
            return await safe_answer(update, "⚠️ Product not found.", alert=True)
        prompt = (
            "📧 *Bulk Add Accounts*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "*Two ways* to add them —\n\n"
            "1️⃣ Send one account per line:\n"
            "`a@gmail.com:pass123`\n"
            "`b@gmail.com|pass456`\n\n"
            "2️⃣ For a big list send a .txt/.csv *as a document*.\n\n"
            "🔁 Duplicates are skipped automatically."
        )
        context.user_data["adm"] = {"step": "bulkadd", "pid": pid, "kind": kind}
        await safe_edit(update, prompt,
                        reply_markup=admin_cancel_kb(f"pm:{pid}"))
        return

    # wskip = skip description in add-product wizard
    if data == "wskip":
        flow = context.user_data.get("adm")
        if not flow or flow.get("step") != "addprod":
            return await safe_answer(update, "⚠️ No wizard is open.", alert=True)
        flow["data"].setdefault("desc", "")
        flow["field"] = "desc"
        # Trigger product creation directly (same as typing "skip")
        product = await db.add_product(
            cat=flow["data"]["cat"],
            name=flow["data"]["name"],
            price=flow["data"]["price"],
            stock=0,
            desc="",
            kind=flow["data"].get("kind", "generic"),
            emoji=flow["data"].get("emoji", "📦"),
        )
        context.user_data.pop("adm", None)
        cat = db.category(product["cat"]) or {}
        await safe_edit(
            update,
            f"✅ *Product added!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📂 {face_text(cat.get('emoji'))} {cat.get('name', product['cat'])}\n"
            f"📦 {esc(product['name'])}\n"
            f"💵 Price: {money(product['price'])} {db.currency}\n"
            f"📦 Stock: *0*\n\n"
            "📢 *কি ইউজারদের ব্রডকাস্ট করবেন?*",
            reply_markup=InlineKeyboardMarkup([
                [ib("📢 ব্রডকাস্ট করুন", G, ICON["mega"],
                    callback_data=f"ad:bc_new_prod:{product['id']}")],
                [ib("⏩ Skip", R, ICON["skip"],
                    callback_data=f"ad:bc_skip:{product['id']}")],
            ]),
        )
        await safe_answer(update, "✅ Product created!")
        return

    # clr: = confirm clear all items in a product
    if head == "clr":
        action = parts[1] if len(parts) > 1 else ""
        pid_str = parts[2] if len(parts) > 2 else "0"
        try:
            pid = int(pid_str)
        except ValueError:
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        if action == "ask":
            product = db.product(pid)
            if not product:
                return await safe_answer(update, "⚠️ Product not found.", alert=True)
            return await safe_edit(
                update,
                f"⚠️ *Clear every item?*\n\n"
                f"📦 All {len(product.get('items',[]))} accounts of {esc(product['name'])} will be deleted.\n"
                "This cannot be undone!",
                reply_markup=InlineKeyboardMarkup([
                    [ib("✅ Yes, Clear", R, ICON["trash"], callback_data=f"clr:yes:{pid}")],
                    [ib("❌ No, Go Back", G, ICON["back"], callback_data=f"pm:{pid}")],
                ]),
            )
        if action == "yes":
            if is_helper(update.effective_user.id):
                return await _request_clear_approval(
                    update, context, pid, "clear_items")
            product = db.product(pid)
            if not product:
                return await safe_answer(update, "⚠️ Product not found.", alert=True)
            await db.update_product(pid, items=[], stock=0)
            await safe_answer(update, "✅ Every item is cleared.")
            return await show_product(update, context, pid)
        return await safe_answer(update, "⚠️ Unknown button.", alert=True)

    if head == "pd":
        try:
            pid = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        if is_helper(update.effective_user.id):
            return await _request_clear_approval(
                update, context, pid, "delete_product")
        await db.delete_product(pid)
        await safe_answer(update, "🗑 Product deleted.")
        return await safe_edit(
            update, "🗑 Product deleted.",
            reply_markup=admin_products(db.products, db.currency,
                                        owner=is_owner(update.effective_user.id)),
        )

    # ---------- helper clear/delete approvals (owner only) ----------
    if head == "ap":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can approve that.", alert=True)
        action = parts[1] if len(parts) > 2 else ""
        aid = parts[2] if len(parts) > 2 else ""
        ap = db.approval(aid)
        if not ap:
            return await safe_answer(update, "⚠️ The request could not be found.", alert=True)
        if ap.get("status") != "pending":
            return await safe_answer(update, "⚠️ This request was already processed.", alert=True)
        if action == "no":
            await db.set_approval_status(aid, "rejected",
                                         admin_id=update.effective_user.id)
            await safe_send(
                context.bot, ap["helper_id"],
                "❌ *Request rejected*\n━━━━━━━━━━━━\n"
                "The Owner rejected your clear/delete request.",
            )
            await safe_answer(update, "❌ Rejected.")
            return await safe_edit(
                update, "❌ *The request was rejected.*",
                reply_markup=back_home(),
            )
        if action != "yes":
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        if ap["kind"] == "clear_items":
            product = db.product(ap["pid"])
            if product:
                await db.update_product(ap["pid"], items=[], stock=0)
                done = ("✅ *Clear finished*\n━━━━━━━━━━━━\n"
                        f"📦 {esc(product['name'])} — every item is cleared.")
            else:
                done = "⚠️ The product is gone."
        else:
            product = db.product(ap["pid"])
            name = product["name"] if product else f"ID {ap['pid']}"
            await db.delete_product(ap["pid"])
            done = ("🗑 *Delete finished*\n━━━━━━━━━━━━\n"
                    f"📦 {esc(name)} was deleted.")
        await db.set_approval_status(aid, "approved",
                                     admin_id=update.effective_user.id)
        await safe_send(
            context.bot, ap["helper_id"],
            done + "\n\n👆 The Owner *approved* your request.",
        )
        await safe_answer(update, "✅ Approved!")
        return await safe_edit(update, done, reply_markup=back_home())

    # ---------- delivery mode toggle ----------
    if head == "dtm":
        try:
            pid = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        product = db.product(pid)
        if not product:
            return await safe_answer(update, "⚠️ Product not found.", alert=True)
        new_mode = "manual" if product.get("delivery_mode", "auto") == "auto" else "auto"
        await db.update_product(pid, delivery_mode=new_mode)
        await safe_answer(update, f"✅ {'⚡ Auto' if new_mode == 'auto' else '📋 Manual'} Delivery")
        return await show_product(update, context, pid)

    # ---------- payment method management ----------
    if head == "ptm":
        key = parts[1]
        new_state = await db.toggle_payment_method(key)
        await safe_answer(update, f"✅ {key} {'ON' if new_state else 'OFF'}")
        # Stay inside Payment Management — the old flat settings screen
        # used to pop up here, which felt like the button went "elsewhere".
        return await safe_edit(
            update,
            "💳 *Payment Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            "Change the payment method:",
            reply_markup=payment_mgmt_kb(db.settings),
        )

    if head == "pmd":
        key = parts[1]
        await db.delete_payment_method(key)
        await safe_answer(update, f"🗑 {key} was deleted.")
        return await safe_edit(
            update,
            "💳 *Payment Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            "Change the payment method:",
            reply_markup=payment_mgmt_kb(db.settings),
        )

    if data == "pmn":
        context.user_data["adm"] = {"step": "new_pm_key"}
        return await safe_edit(
            update,
            "🆕 *New payment method — step 1/4*\n\n"
            "Write the method key (lowercase letters / underscore only, "
            "e.g. `bkash2`):",
            reply_markup=admin_cancel_kb("pay"),
        )

    if head == "pen":
        key = parts[1]
        context.user_data["adm"] = {"step": "edit_pay_account", "key": key}
        return await safe_edit(
            update,
            f"✏️ *{esc(key)}* — write the new account number:",
            reply_markup=admin_cancel_kb("pay"),
        )

    # ---------- 💱 per-method currency toggle (BDT ↔ USD) ----------
    # The web panel picks it from a dropdown; here it is a ONE TAP flip on
    # the same row — both panels write the very same "currency" field, so
    # they never drift apart.
    if head == "pcrc":
        key = parts[1]
        pmc = db.settings.get("payment_methods_config", {})
        row = pmc.get(key)
        if not isinstance(row, dict):
            return await safe_answer(update, "⚠️ Unknown method.", alert=True)
        was_bdt = str(row.get("currency") or "USD").upper() == "BDT"
        row["currency"] = "USD" if was_bdt else "BDT"
        await db.save()
        await safe_answer(
            update,
            ("💱 Converted — this method now takes TK."
             if not was_bdt else
             "💱 This method now takes USD (1:1, no conversion)."),
            alert=True)
        return await safe_edit(update, "💳 *Payment Management*",
                               reply_markup=payment_mgmt_kb(db.settings))

    if head == "pnt":
        key = parts[1]
        pmc = db.settings.get("payment_methods_config", {})
        cur = (pmc.get(key) or {}).get("note", "")
        context.user_data["adm"] = {"step": "edit_pay_note", "key": key}
        return await safe_edit(
            update,
            f"📝 *{esc(key)}* — write the note shown to the customer "
            f"(instruction under the account number).\n\n"
            f"Current:\n_{esc(cur) or '(empty)'}_\n\n"
            "Send the new note (or /cancel):",
            reply_markup=admin_cancel_kb("pay"),
        )

    # ---------- admin management ----------
    if data == "addadm":
        context.user_data["adm"] = {"step": "addadm"}
        return await safe_edit(
            update,
            "➕ *Add a sub-admin*\n\nWrite the Telegram User ID of the new sub-admin:",
            reply_markup=admin_cancel_kb("admins"),
        )

    if head == "rmadm":
        try:
            uid_to_remove = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        # Removing the last admin (usually yourself, on a fresh install
        # where config.ADMIN_ID is still 0) left NOBODY able to open
        # /admin — and the next stranger to press /start was auto-claimed
        # as owner. Owner-only actions already refuse this; do the same.
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can do this.", alert=True)
        admins = db.data.get("admins", [])
        if len(admins) <= 1 and uid_to_remove in admins:
            return await safe_answer(
                update,
                "⚠️ This is the last admin — removing it leaves nobody able to open the panel.",
                alert=True,
            )
        if uid_to_remove in admins:
            admins.remove(uid_to_remove)
            await db.save()
        await safe_answer(update, "🗑 The sub-admin was removed.")
        sub_admins = [uid for uid in db.data.get("admins", [])
                      if uid != owner_id()]
        return await safe_edit(
            update,
            "👥 *Admin Management*\n━━━━━━━━━━━━━━━━━━━━",
            reply_markup=admin_mgmt_kb(sub_admins, list(db.data.get("helpers", []))),
        )

    if head == "admu":
        try:
            uid_view = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        return await safe_edit(
            update,
            f"👤 Sub-Admin ID: `{uid_view}`",
            reply_markup=InlineKeyboardMarkup([
                [ib("🗑 Remove", R, ICON["trash"], callback_data=f"rmadm:{uid_view}")],
                [ib("↩ Back", B, ICON["back"], callback_data="ad:set:admins")],
            ]),
        )

    # ---------- helper admin management (owner only) ----------
    if data == "addhlp":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can add a helper.", alert=True)
        context.user_data["adm"] = {"step": "addhlp"}
        return await safe_edit(
            update,
            "➕ *Add a Helper Admin*\n\n"
            "Write the Telegram User ID of the new helper:\n"
            "_(A helper can run orders/deposits/products; "
            "it cannot see users, broadcast or settings; clear/delete needs the "
            "Owner's approval)_",
            reply_markup=admin_cancel_kb("admins"),
        )

    if head == "rmhlp":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can remove a helper.", alert=True)
        try:
            uid_to_remove = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        helpers = db.data.get("helpers", [])
        if uid_to_remove in helpers:
            helpers.remove(uid_to_remove)
            await db.save()
        await safe_answer(update, "🗑 The helper was removed.")
        sub_admins = [uid for uid in db.data.get("admins", [])
                      if uid != owner_id()]
        return await safe_edit(
            update,
            "👥 *Admin Management*\n━━━━━━━━━━━━━━━━━━━━",
            reply_markup=admin_mgmt_kb(
                sub_admins, list(db.data.get("helpers", []))),
        )

    # ---------- database management ----------
    if data == "db:stats":
        s = db.stats()
        body = (
            "📊 *Database Stats*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 Total users: {s['users']}\n"
            f"📦 Products: {s['products']} (stock {s['stock']})\n"
            f"🧾 Total orders: {s['orders']}\n"
            f"✅ delivered: {s['delivered']}\n"
            f"💳 Total deposits: {s['deposits']}\n"
            f"💰 revenue: {money(s['revenue'])} {db.currency}"
        )
        return await safe_edit(update, body, reply_markup=db_mgmt_kb(is_owner(update.effective_user.id)))

    if data == "db:clrusers":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can do this.", alert=True)

    if data == "db:export":
        # NOTE: this used to crash with NameError (`os` was never
        # imported), so tapping Export only showed an error and no file
        # ever arrived. Fixed by importing os at the top.
        from config import DATA_DIR

        await safe_answer(update, "📤 Exporting…")
        path = os.path.join(DATA_DIR, "database_export.json")
        try:
            db.export_backup(path)
        except OSError as exc:
            await safe_answer(update, "❌ Export failed.", alert=True)
            return await safe_send(update.effective_chat.id,
                                   f"❌ Export failed: {esc(str(exc))}")
        sent = False
        try:
            from utils import premiumize as _premiumize
            _doc_cap, _doc_pm = _premiumize(
                ("📤 *Database Export*\n"
                 "━━━━━━━━━━━━━━━━━━━━\n"
                 "A backup of the whole shop. After a fresh install or an update, "
                 "send this file to Database → Import DB and "
                 "all the data comes back."),
                "Markdown")
            _doc_pm = _doc_pm or "Markdown"
            with open(path, "rb") as f:
                await context.bot.send_document(
                    chat_id=update.effective_chat.id,
                    document=f,
                    filename="database_export.json",
                    caption=_doc_cap,
                    parse_mode=_doc_pm,
                )
            sent = True
        except Exception as exc:
            log.warning("db export send failed: %s", exc)
            await safe_send(update.effective_chat.id,
                            f"❌ Export failed: {esc(str(exc))}")
        finally:
            # The backup now lives in the admin chat — no reason to keep
            # a second copy on the server disk.
            try:
                os.remove(path)
            except OSError:
                pass
        return await safe_answer(
            update, "✅ Export finished." if sent else "❌ Export failed.",
            alert=not sent,
        )

    if data == "db:import":
        context.user_data["adm"] = {"step": "import_db"}
        return await safe_edit(
            update,
            "📥 *DB Import — step 2/2*\n\n"
            "Send the JSON backup file **as a document** (a `.json` file):",
            reply_markup=admin_cancel_kb("db"),
        )

    if data == "db:clrorders":
        # Delete all orders when confirmed by Owner
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can do this.", alert=True)
        count = len(db.data.get("orders", []))
        return await safe_edit(
            update,
            f"⚠️ *Delete all {count} order(s)?*\n\nThis clears all order history and cannot be undone!",
            reply_markup=InlineKeyboardMarkup([
                [ib("✅ Yes, Delete All", R, ICON["trash"], callback_data="db:clrorders:yes")],
                [ib("❌ No", G, ICON["no"], callback_data="ad:set:db")],
            ]),
        )

    if data == "db:clrorders:yes":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can do this.", alert=True)
        count = len(db.data.get("orders", []))
        db.data["orders"] = []
        await db.save()
        await safe_answer(update, f"✅ All {count} order(s) deleted.")
        return await safe_edit(update, "✅ *All orders have been deleted.*",
                               reply_markup=db_mgmt_kb(is_owner(update.effective_user.id)))

    if data == "db:clrusers":
        return await safe_edit(
            update,
            "⚠️ *Delete all user data?*\n\nThis cannot be undone!",
            reply_markup=InlineKeyboardMarkup([
                [ib("✅ Yes, Delete", R, ICON["trash"], callback_data="db:clrusers:yes")],
                [ib("❌ No", G, ICON["no"], callback_data="ad:set:db")],
            ]),
        )

    if data == "db:clrusers:yes":
        db.data["users"] = {}
        await db.save()
        await safe_answer(update, "✅ All user data is gone.")
        return await safe_edit(update, "✅ All user data is gone.",
                               reply_markup=db_mgmt_kb(is_owner(update.effective_user.id)))

    # ---------- FULL FACTORY RESET (owner only) ----------
    if data == "db:factory":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update,
                "🔒 Only the Owner can do this.\n\n"
                f"Your ID: {update.effective_user.id}\n"
                f"Owner ID: {ADMIN_ID}",
                alert=True,
            )
        s = db.stats()
        await safe_answer(update)
        return await safe_edit(
            update,
            "🧨 *FULL DATABASE CLEAR*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "This **cannot be undone**. It deletes:\n\n"
            f"👥 users: *{s.get('users', 0)}*\n"
            f"🧾 orders: *{s.get('orders', 0)}*\n"
            f"📦 products: *{s.get('products', 0)}*\n"
            # stats() has no "categories"/"broadcasts" keys, so these two
            # always printed 0 next to the real numbers beside them.
            f"🗂 categories: *{len(db.categories)}*\n"
            f"💳 deposits: *{s.get('deposits', 0)}*\n\n"
            "✅ **These stay:**\n"
            "🤖 Bot token • 👑 Owner/Admin ID\n"
            "📢 channel settings • 🗄 MySQL details\n"
            "\U0001F4B3 payment methods • ⚙️ all settings",
            reply_markup=InlineKeyboardMarkup([
                [ib("🧨 Yes, Clear All", R, ICON["trash"],
                    callback_data="db:factory:go")],
                [ib("❌ No, Go Back", G, ICON["back"], callback_data="ad:set:db")],
            ]),
        )

    if data == "db:factory:go":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update,
                "⛔️ Only the Owner can do this.\n\n"
                f"Your ID: {update.effective_user.id}\n"
                f"Owner ID: {ADMIN_ID}",
                alert=True,
            )
        result = await db.factory_reset()
        await safe_answer(update, "💨 The full database clear is done.")
        return await safe_edit(
            update,
            "✅ *The full database clear is done!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 users deleted: {result.get('users', 0)}\n"
            f"🧾 orders deleted: {result.get('orders', 0)}\n"
            f"📦 products deleted: {result.get('products', 0)}\n"
            f"🗂 categories deleted: {result.get('categories', 0)}\n\n"
            "✅ The bot token, Owner ID, channels and payment methods are untouched.",
            reply_markup=InlineKeyboardMarkup([
                [ib("🏠 Admin Home", B, ICON["back"], callback_data="ad:home")],
            ]),
        )

    # ---------- ☁️ AUTO BACKUP (owner only) ----------
    if data == "bk" or data.startswith("bk:"):
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update, "🔒 Only the Owner can manage these settings.",
                alert=True)

        if data == "bk":
            return await _backup_center(update, context)

        if data == "bk:tgl":
            db.settings["backup_enabled"] = not db.settings.get("backup_enabled", True)
            await db.save()
            await safe_answer(update, "🔄 Toggled.")
            return await _backup_center(update, context)

        if data == "bk:chat":
            context.user_data["adm"] = {"step": "bkchat"}
            return await safe_edit(
                update,
                "📤 *Backup Destination*\n\n"
                "Send the channel @username or the -100 id.\n"
                "(the bot must be an admin in that channel)\n\n"
                "For several channels separate them with a comma: `@one, @two`",
                reply_markup=admin_cancel_kb("bk"))

        if data == "bk:int":
            context.user_data["adm"] = {"step": "bkint"}
            return await safe_edit(
                update,
                "⏰ *Backup Interval*\n\n"
                "How many hours between backups? (1–168)\n"
                "Example: `24` = once a day",
                reply_markup=admin_cancel_kb("bk"))

        if data == "bk:keep":
            context.user_data["adm"] = {"step": "bkkeep"}
            return await safe_edit(
                update,
                "♻️ *Keep Backups*\n\n"
                "How many copies to keep? (1–30)\n"
                "Older backups are deleted automatically.",
                reply_markup=admin_cancel_kb("bk"))

        if data == "bk:now":
            return await _backup_now(update, context)

        if data == "bk:hist":
            rows = (db.data.get("backups") or [])[-8:]
            if not rows:
                return await safe_answer(
                    update, "ℹ️ No backup has been sent yet.", alert=True)
            text = "📋 *Backup History* (last 8)\n━━━━━━━━━━━━━━━━━━\n"
            kb = []
            for i in range(len(rows) - 1, -1, -1):
                e = rows[i]
                when = time.strftime("%m-%d %I:%M %p", time.localtime(e.get("time", 0)))
                text += f"• {when} — {e.get('size', 0) / 1024.0:.1f} KB\n"
                # index is relative to the END of the full list so the
                # entry picked stays the same even if newer arrive.
                real_index = i - len(rows)
                kb.append([ib(f"📥 {when}", B, ICON["file"],
                              callback_data=f"bk:res:{real_index}")])
            kb.append([ib("↩ Backup", B, ICON["back"], callback_data="bk")])
            return await safe_edit(update, text,
                                   reply_markup=InlineKeyboardMarkup(kb))

        if data.startswith("bk:res:"):
            raw = data.split(":")[2] if len(data.split(":")) > 2 else ""
            # The "📥 Restore latest" button sends the WORD "latest", not a
            # number — it used to be parsed as an index and always failed
            # with "⚠️ Wrong index.".
            if raw == "latest":
                return await _backup_restore(update, context, -1)
            try:
                idx = int(raw)
            except (IndexError, ValueError):
                return await safe_answer(update, "⚠️ Wrong index.", alert=True)
            return await _backup_restore(update, context, idx)

        if data.startswith("bk:restore:"):
            # Confirmation tap — do it for real now.
            import backups
            try:
                idx = int(data.split(":")[2])
            except (IndexError, ValueError):
                return await safe_answer(update, "⚠️ Wrong index.", alert=True)
            rows = db.data.get("backups") or []
            if not rows or not (-len(rows) <= idx < 0):
                return await safe_answer(update, "⚠️ The backup could not be found.", alert=True)
            entry = rows[idx]
            await safe_answer(update, "📥 Restoring…")
            res = await backups.restore_backup(context.bot, db, entry)
            if res.get("ok"):
                await safe_edit(
                    update,
                    f"✅ *Restore finished!*\n\n"
                    f"👥 users: {res.get('users', 0)} • 🧾 orders: {res.get('orders', 0)}\n\n"
                    "The previous database is kept as a `.pre-restore` file.",
                    reply_markup=InlineKeyboardMarkup([
                        [ib("🏠 Admin Home", B, ICON["back"], callback_data="ad:home")],
                    ]))
            else:
                await safe_edit(
                    update,
                    "❌ Restore failed: " + esc(str(res.get("error", "unknown"))[:300]),
                    reply_markup=InlineKeyboardMarkup([
                        [ib("↩ Backup", B, ICON["back"], callback_data="bk")],
                    ]))
            return None

    # ---------- icon management ----------
    if head == "icn":
        key = parts[1] if len(parts) > 1 else ""
        if key not in ICON:
            return await safe_answer(update, "⚠️ The icon could not be found.", alert=True)
        context.user_data["adm"] = {"step": "edit_icon", "key": key}
        return await safe_edit(
            update,
            f"🌟 *Icon: {esc(key)}*\n\nSend the new custom emoji ID or an emoji:",
            reply_markup=admin_cancel_kb("premium"),
        )

    # ---------- force join admin ----------
    # ---------- force join channels (Telegram panel) ----------
    if data == "fjm:list":
        channels = db.settings.get("force_join_channels", [])
        return await safe_edit(
            update,
            f"📢 *Channel Management ({len(channels)})*\n"
            "━━━━━━━━━━━━━━━━━\n"
            "🔒 Every entry is a FORCE Join — the customer must join "
            "before the bot works.\n"
            "👥 A group entry gets the people icon.",
            reply_markup=force_join_list_kb(channels),
        )

    if data == "fjm:add":
        context.user_data["adm"] = {"step": "fj_add"}
        return await safe_edit(
            update,
            "➕ *Add Channel*\n\n"
            "Send the channel / group username (without @, e.g. MyShopChannel) "
            "or a t.me link:",
            reply_markup=admin_cancel_kb("fjm"),
        )

    if head == "fjm" and len(parts) >= 3 and parts[1] == "kind":
        kind = (parts[2] or "").lower().strip()
        if kind not in ("channel", "group"):
            return await safe_answer(update, "Unknown type.", alert=True)
        flow = context.user_data.get("adm") or {}
        entry = dict(flow.get("entry") or {})
        if flow.get("step") != "fj_kind" or not entry.get("username"):
            return await safe_answer(update, "Session expired. Add again.", alert=True)
        entry["kind"] = kind
        context.user_data["adm"] = {"step": "fj_name", "entry": entry}
        return await safe_send(
            update.effective_chat.id,
            "✏️ *Button name*\n"
            "━━━━━━━━━━━━━━━━━\n"
            "কাস্টমার যে নামে জয়ান বাটনটা দেখবে সেটা লিখুন "
            f"(খালি রাখলে: Join @{entry.get('username', '')})",
            reply_markup=admin_cancel_kb("fjm"),
        )

    if head == "fjm" and len(parts) >= 3 and parts[1] == "link":
        # "skip" — no custom link, the plain t.me one is used
        flow = context.user_data.get("adm") or {}
        entry = dict(flow.get("entry") or {})
        if flow.get("step") != "fj_link" or not entry.get("username"):
            return await safe_answer(update, "Session expired. Add again.", alert=True)
        return await _fj_store(update, context, entry)

    if head == "fjm" and len(parts) >= 3 and parts[1] == "toggle":
        # "Optional Join" is gone (the owner): a customer had no reason to
        # join an optional channel, so they just walked past it. Every
        # entry is a hard Force now.
        return await safe_answer(
            update, "ℹ️ Optional Join is gone — every channel is a Force Join now.",
            alert=True)

    if data == "fjm:clear":
        channels = db.settings.get("force_join_channels", [])
        if not channels:
            return await safe_answer(update, "Already empty.", alert=True)
        # Destructive + irreversible: never wipe on the first tap - the
        # admin must confirm on a second screen (same pattern as ad:clr).
        n_group = sum(1 for c in channels
                       if str((c or {}).get("kind") or "channel").lower() == "group")
        return await safe_edit(
            update,
            "⚠️ *Delete every channel?*\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"📢 {len(channels)} channel(s) will be deleted\n"
            f"👥 Groups: {n_group}\n\n"
            "⛔ This cannot be undone!",
            reply_markup=InlineKeyboardMarkup([
                [ib("✅ Yes, delete them all", R, ICON["trash"],
                    callback_data="fjm:clear:yes")],
                [ib("❌ No, go back", B, ICON["back"],
                    callback_data="fjm:list")],
            ]),
        )

    if data == "fjm:clear:yes":
        channels = db.settings.get("force_join_channels", [])
        if not channels:
            return await safe_answer(update, "Already empty.", alert=True)
        count = len(channels)
        channels.clear()
        await db.save()
        await safe_answer(update, f"🗑 {count} channels removed!")
        return await safe_edit(
            update,
            "📢 *Channel Management (0)*\n━━━━━━━━━━━━━━━━━\nNo channels added.",
            reply_markup=force_join_list_kb([]),
        )

    if head == "fjm" and len(parts) >= 3 and parts[1] == "rm":
        try:
            idx = int(parts[2])
        except ValueError:
            return await safe_answer(update, "Unknown button.", alert=True)
        channels = db.settings.get("force_join_channels", [])
        if not (0 <= idx < len(channels)):
            # Stale button (list changed) - just refresh to the live list
            # instead of leaving the admin stuck on a dead screen.
            await safe_answer(update, "Already removed. List refreshed.")
            live = db.settings.get("force_join_channels", [])
            return await safe_edit(
                update,
                f"📢 *Channel Management ({len(live)})*",
                reply_markup=force_join_list_kb(live),
            )
        removed = channels.pop(idx)
        await db.save()
        await safe_answer(update, f"🗑 @{removed.get('username', '?')} deleted!")
        live = db.settings.get("force_join_channels", [])
        n_force = sum(1 for c in live if str((c or {}).get("mode", "force")).lower() not in ("promo", "optional", "just"))
        n_promo = len(live) - n_force
        return await safe_edit(
            update,
            f"📢 *Channel Management ({len(live)})*\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"🔒 Force: *{n_force}*\n"
            f"📣 Optional: *{n_promo}*",
            reply_markup=force_join_list_kb(live),
        )

    if head == "fjm" and len(parts) >= 3 and parts[1] == "info":
        try:
            idx = int(parts[2])
        except ValueError:
            return await safe_answer(update, "Unknown button.", alert=True)
        channels = db.settings.get("force_join_channels", [])
        if not (0 <= idx < len(channels)):
            return await safe_answer(update, "Channel no longer exists.", alert=True)
        ch = channels[idx]
        mode = str(ch.get("mode", "force")).lower()
        is_force = mode not in ("promo", "optional", "just")
        badge = "🔒 Force (must join)" if is_force else "📣 Optional (join or skip)"
        return await safe_edit(
            update,
            f"📢 @{esc(ch['username'])}\n🔗 {esc(ch['url'])}\n"
            f"📝 {esc(ch['label'])}\n⚙️ Mode: {badge}",
            reply_markup=InlineKeyboardMarkup([
                # The old "Make Optional / Make Force" toggle is gone: every
                # channel is a Force Join now, so the button only answered
                # "Optional Join is gone" — a dead control on a live screen.
                [ib("🗑 Delete Channel", R, ICON["trash"], callback_data=f"fjm:rm:{idx}")],
                [ib("↰ Back", B, ICON["back"], callback_data="fjm:list")],
            ]),
        )

    # ---------- categories ----------
    if data == "ad:cats":
        return await safe_edit(update, "🗂 *Category manager*\n"
                                       "Tap a button to toggle it.",
                               reply_markup=admin_categories(db.categories))

    if head == "ct":
        cat = db.category(parts[1])
        if cat:
            cat["on"] = not cat.get("on", True)
            await db.save()
        await safe_answer(update, "🔄 Toggled.")
        return await safe_edit(update, "🗂 *Category manager*",
                               reply_markup=admin_categories(db.categories))

    if head == "cd":
        if len(parts) > 1 and parts[1] == "all":
            action = parts[2] if len(parts) > 2 else "ask"
            if action == "ask":
                return await safe_edit(
                    update,
                    f"⚠️ *Delete all {len(db.categories)} categories?*\n\n"
                    "This will delete all categories and cannot be undone!",
                    reply_markup=InlineKeyboardMarkup([
                        [ib("✅ Yes, Delete All", R, ICON["trash"], callback_data="cd:all:yes")],
                        [ib("❌ No, Go Back", G, ICON["back"], callback_data="ad:cats")],
                    ]),
                )
            if action == "yes":
                db.data["categories"] = []
                await db.save()
                await safe_answer(update, "🗑 All categories deleted.")
                return await safe_edit(
                    update, "🗑 *All categories have been deleted.*",
                    reply_markup=admin_categories(db.categories)
                )
        cat = db.category(parts[1])
        if not cat:
            return await safe_answer(update, "⚠️ Category not found.", alert=True)
        await db.remove_category(parts[1])
        await safe_answer(update, "🗑 Deleted.")
        return await safe_edit(update, "🗑 The category was deleted.",
                               reply_markup=admin_categories(db.categories))

    if data == "cadd":
        context.user_data["adm"] = {"step": "newcat"}
        return await safe_edit(
            update,
            "🆕 *New Category*\n\n"
            "Write the category name:\n"
            "`vpn` — `Trusted Mail` — `Proxy`",
            reply_markup=admin_cancel_kb("cats"),
        )

    if head == "cacat":
        # parts[1] = selected category id (e.g. "vpn", "mail", "proxy")
        cat_id = parts[1] if len(parts) > 1 else ""
        flow = context.user_data.get("adm") or {"step": "addprod", "data": {}}
        flow.setdefault("data", {})["cat"] = cat_id
        flow["step"] = "addprod"
        flow["field"] = "kind"
        context.user_data["adm"] = flow
        cat = db.category(cat_id) or {}
        return await safe_edit(
            update,
            f"📦 *Step 2/5 — the product type*\n\n"
            f"Pick the type of item for *{esc(cat.get('name', cat_id))}*:",
            reply_markup=wizard_kind_pick(cat_id),
        )

    if data == "cacatnew":
        # "➕ Create a new category" inside the Add Product wizard:
        # collect the name, create it, then resume the wizard at step 2
        # with the fresh category already selected.
        flow = context.user_data.get("adm") or {}
        if flow.get("step") != "addprod":
            flow = {"step": "addprod", "data": {}}
        flow.setdefault("data", {})
        flow["step"] = "newcat"
        flow["ret"] = "addprod"
        context.user_data["adm"] = flow
        return await safe_edit(
            update,
            "🆕 *New Category*\n\n"
            "Write the category name:\n"
            "`vpn` — `Trusted Mail` — `Proxy`",
            reply_markup=admin_cancel_kb("addprod"),
        )

    # ---------- users ----------
    # Paginated: with a few hundred users the old flat list showed only
    # the newest 10 and had no way to reach anybody else.
    if data == "ad:users" or data.startswith("ad:users:"):
        parts2 = data.split(":")
        try:
            page = int(parts2[2]) if len(parts2) > 2 else 1
        except ValueError:
            page = 1
        flt = parts2[3] if len(parts2) > 3 else "all"
        return await show_users(update, context, page=page, flt=flt)

    if data == "ad:usearch":
        context.user_data["adm"] = {"step": "user_search"}
        return await safe_edit(
            update,
            "🔍 *Find a user*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "🔍 Write a Telegram User ID, an @username or part of a name.\n\n"
            "_(e.g. `12345678`, `@john` or `jahid`)_",
            reply_markup=admin_cancel_kb("users"),
        )

    if head == "au":
        try:
            uid = int(parts[1])
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        record = db.user(uid)
        body = (
            "👤 *User details*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 ID: `{record['id']}`\n"
            f"👤 Name: {esc(record.get('name') or '—')}\n"
            f"🔗 Username: @{esc(record.get('username')) or '—'}\n"
            f"💰 Balance: *{money(record.get('balance', 0))} {db.currency}*\n"
            f"🧾 Total orders: {record.get('total_orders', 0)}\n"
            f"💵 Total spent: {money(record.get('total_spent', 0))}\n"
            f"⛔️ blocked: {'yes' if record.get('blocked') else 'no'}\n"
            f"📅 joined: {fmt_ts(record.get('joined'))}"
        )
        rows = db.user_orders(uid, limit=5)
        if rows:
            body += "\n\n🧾 Recent orders:\n" + "\n".join(
                f"• {esc(r['name'])} x{r['qty']} • {r['status']}" for r in rows
            )
        return await safe_edit(update, body, reply_markup=admin_user_kb(uid))

    if head == "ub":
        try:
            uid, action = int(parts[1]), parts[2]
        except (ValueError, IndexError):
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        return await user_balance_tool(update, context, uid, action)

    if data == "ad:top":
        # Exactly the TOP 10, numbered 1..10 (was 15, unnumbered).
        rows = [u for u in db.top_users(10)
                if u.get("total_spent", 0) or u.get("total_orders", 0)]
        medals = ("🥇", "🥈", "🥉")
        body = "🏆 *Top 10 buyers*\n━━━━━━━━━━━━━━━━━━\n" + (
            "\n".join(
                f"{i}. {medals[i - 1] if i <= 3 else '🔹'} "
                f"{esc(u.get('name') or '—')} • 💵 {money(u.get('total_spent', 0))} "
                f"{db.currency} • 🧾 {u.get('total_orders', 0)} orders"
                for i, u in enumerate(rows, 1)
            ) or "The list is empty — nobody has bought yet."
        )
        return await safe_edit(update, body, reply_markup=back_home())

    # ---------- broadcast ----------
    if data == "ad:broadcast":
        context.user_data["adm"] = {"step": "broadcast"}
        return await safe_edit(
            update,
            "📢 *Broadcast*\n\n"
            "Write the message you want to send to every user.\n"
            "_(Markdown is supported)_",
            reply_markup=admin_cancel_kb("home"),
        )

    # ---------- settings ----------
    # ---------- section manager ----------
    # Owner picks which home-screen sections stay visible. Settings and
    # Close are not toggleable (they are the way back in).
    _SEC_LABEL = "🧩 *Section Manager*\n━━━━━━━━━━━━━━━━━━\nTurn the home-panel sections on or off."
    if data == "ad:sections" or data.startswith("ad:sec:"):
        if data == "ad:sections":
            await safe_answer(update)
        else:
            key = data.split(":", 2)[2] if data.count(":") >= 2 else ""
            if key not in ("categories", "products", "business",
                           "tools", "users", "stats"):
                return await safe_answer(update, "⚠️ Unknown section.", alert=True)
            sec = db.settings.get("panel_sections")
            if not isinstance(sec, dict):
                sec = db.settings["panel_sections"] = {}
            sec[key] = not bool(sec.get(key, True))
            await db.save()
            await safe_answer(
                update, f"{'✅ now visible' if sec[key] else '❌ now hidden'}")
        return await safe_edit(
            update, _SEC_LABEL,
            reply_markup=sections_mgmt_kb(db.settings))

    # ---------- 🔘 Button Editor ----------
    # The owner retitles any home-panel button: tap it, type a new emoji,
    # and the panel re-renders with it. Only the leading icon changes —
    # the label text and the callback behind it stay programmatic.
    if head == "be":
        if data == "be":
            return await _button_editor(update, context, 0)

        key = parts[1] if len(parts) > 1 else ""
        if key.isdigit():          # page navigation: be:1, be:2, ...
            return await _button_editor(update, context, int(key))

        if key == "test":           # be:test — the Premium icon reality check
            return await _premium_icon_test(update, context)

        item = BUTTON_EDIT_ITEMS.get(key)
        if not item:
            return await safe_answer(update, "⚠️ That button could not be found.",
                                     alert=True)
        page = list(BUTTON_EDIT_ITEMS).index(key) // BUTTON_EDIT_PAGE
        context.user_data["adm"] = {"step": "btnemoji", "key": key,
                                    "page": page}
        return await safe_send(
            update.effective_chat.id,
            f"✏️ *{esc_bold(item['title'])} — new emoji*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"current: `{code(button_emoji(key))}`\n"
            f"default: `{code(item['emoji'])}`\n\n"
            "Send one or more emojis — max 16 characters, one line.\n"
            "Send the default emoji again and the button goes back to the default.\n"
            + ("\n\n💳 *Deposit button* — this emoji is saved to "
               "*Payment Methods*, so the customer's deposit button "
               "draws exactly this emoji.\n" if _deposit_pmc_key(key) else "")
            + "\nOr skip typing entirely:",
            reply_markup=InlineKeyboardMarkup([
                [ib("✨ Pick Premium Emoji", B, ICON["crown"],
                    callback_data=f"bel:{key}:0")],
                [ib("↩ Back", B, ICON["back"], callback_data=f"be:{page}")],
            ]),
        )

    if head == "bel":             # bel:{key}:{page} — Premium emoji categories
        key = parts[1] if len(parts) > 1 else ""
        page = parts[2] if len(parts) > 2 else 0
        item = BUTTON_EDIT_ITEMS.get(key)
        if not item:
            return await safe_answer(update, "⚠️ That button could not be found.",
                                     alert=True)
        text, markup = premium_categories_view(key, page)
        return await safe_edit(update, text, reply_markup=markup)

    if head == "bec":             # bec:{key}:{cat_num}:{page} — one category
        key = parts[1] if len(parts) > 1 else ""
        cat_num = parts[2] if len(parts) > 2 else 1
        page = parts[3] if len(parts) > 3 else 0
        item = BUTTON_EDIT_ITEMS.get(key)
        if not item:
            return await safe_answer(update, "⚠️ That button could not be found.",
                                     alert=True)
        text, markup = premium_grid_view(key, cat_num, page)
        return await safe_edit(update, text, reply_markup=markup)

    if head == "beset":           # beset:{key}:{emoji_id} — apply the pick
        key = parts[1] if len(parts) > 1 else ""
        eid = parts[2] if len(parts) > 2 else ""
        item = BUTTON_EDIT_ITEMS.get(key)
        if not item:
            return await safe_answer(update, "⚠️ That button could not be found.",
                                     alert=True)
        if not eid.isdigit():
            return await safe_answer(update, "⚠️ That emoji id is not valid.",
                                     alert=True)
        if is_locked_logo(key):
            # A brand logo never changes.
            return await safe_answer(
                update,
                "🔒 This is a brand logo — it stays as it is.",
                alert=True)
        # BOTH halves of the pick: the face the customer reads and the
        # exact Premium picture the button draws. They must always be the
        # same emoji, so the face is looked up in the catalog.
        face = ""
        try:
            from keyboards import premium_face_for_id
            face = premium_face_for_id(eid)
        except Exception:
            face = ""
        overrides = db.settings.get("button_icons")
        overrides = dict(overrides) if isinstance(overrides, dict) else {}
        overrides[key] = eid
        db.settings["button_icons"] = overrides
        if face:
            emojis = db.settings.get("button_emojis")
            emojis = dict(emojis) if isinstance(emojis, dict) else {}
            default_e = item.get("emoji", "")
            if face != default_e:
                emojis[key] = face
            else:
                emojis.pop(key, None)
            db.settings["button_emojis"] = emojis
            # A deposit button reads its face from Payment Methods — the
            # pick has to land there too, or the customer would still see
            # the old face (WYSIWYG).
            pmc_key = _deposit_pmc_key(key)
            if pmc_key:
                pmc = db.settings.get("payment_methods_config")
                pmc = dict(pmc) if isinstance(pmc, dict) else {}
                row = pmc.get(pmc_key)
                if isinstance(row, dict):
                    row = dict(row)
                    row["emoji"] = face
                    pmc[pmc_key] = row
                    db.settings["payment_methods_config"] = pmc
        await db.save()
        await safe_answer(update, "✅ Premium emoji applied.")
        text, markup = premium_assigned_view(key)
        return await safe_edit(update, text, reply_markup=markup)

    if data == "berefresh":       # reload the Premium emoji catalog from disk
        stats = reload_premium()
        await safe_answer(update, "✅ Premium emojis updated.")
        return await safe_send(
            update.effective_chat.id,
            "🔄 *Premium emojis updated*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"• Premium faces loaded: *{stats.get('faces', 0)}*\n"
            f"• Emoji catalog reloaded: *{stats.get('items', 0)}* emojis "
            f"in *{stats.get('sections', 0)}* categories\n\n"
            "Every Premium icon in the bot is now drawn from this exact "
            "catalog — whatever you picked survives; only the face table "
            "came back fresh from the file.",
            reply_markup=button_editor_view(0)[1])

    if data == "benext":          # 🔄 Next Emoji — fresh faces, category-wise
        db.reload()
        try:
            from keyboards import next_button_emojis
            result = next_button_emojis()
        except Exception as exc:
            log.warning("benext failed: %s", exc)
            return await safe_answer(update, "⚠️ Could not read the catalog.",
                                     alert=True)
        await db.save()
        await safe_answer(update, "✨ Fresh Premium emojis applied.")
        return await safe_send(
            update.effective_chat.id,
            "✨ *Next Emoji*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"• {result.get('changed', 0)} buttons now carry a fresh "
            "Premium emoji (category-wise).\n"
            f"• {result.get('skipped', 0)} could not be set.\n\n"
            "Every button was changed — the deposit buttons too.\n"
            "♻️ Reset all emojis takes everything back to the shipped "
            "default.",
            reply_markup=button_editor_view(0)[1])

    if data == "bereset":
        return await safe_edit(
            update,
            "♻️ *Reset every button emoji?*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "All your custom emojis AND every ✨ Premium emoji you picked "
            "from the browser are deleted; every button goes back to its "
            "original emoji.",
            reply_markup=InlineKeyboardMarkup([
                [ib("♻️ Yes, Reset", R, ICON["trash"],
                    callback_data="bereset:yes")],
                [ib("↩ Back", B, ICON["back"], callback_data="be")],
            ]))

    if data == "bereset:yes":
        dirty = False
        if db.settings.get("button_emojis"):
            db.settings["button_emojis"] = {}
            dirty = True
        if db.settings.get("button_icons"):
            db.settings["button_icons"] = {}
            dirty = True
        if db.settings.get("button_labels"):
            db.settings["button_labels"] = {}
            dirty = True
        # The message emoji are rolled by the same button — so the reset
        # takes them back to the shipped pictures too.
        if db.settings.get("message_faces"):
            db.settings["message_faces"] = {}
            dirty = True
        # The deposit buttons keep their face in Payment Methods — a reset
        # that left pmc alone would keep the custom money faces, so
        # "Reset All" has to mean ALL.
        pmc = db.settings.get("payment_methods_config")
        if isinstance(pmc, dict):
            from config import DEPOSIT_METHODS as _DM
            changed = False
            for pkey, row in pmc.items():
                if not isinstance(row, dict):
                    continue
                def_row = _DM.get(pkey)
                if not isinstance(def_row, dict):
                    continue        # an unknown row keeps whatever it has
                want_face = str(def_row.get("emoji") or "").strip()
                want_name = str(def_row.get("name") or "").strip()
                if want_face and row.get("emoji") != want_face:
                    row["emoji"] = want_face
                    changed = True
                if want_name and row.get("name") != want_name:
                    row["name"] = want_name
                    changed = True
            if changed:
                db.settings["payment_methods_config"] = pmc
                dirty = True
        if dirty:
            await db.save()
        await safe_answer(update, "♻️ Every emoji is back to the default.")
        return await _button_editor(update, context, 0)

    if data == "ad:settings":
        is_own = is_owner(update.effective_user.id)
        # Edit in place — deleting would throw away the button grid.
        return await safe_edit(
            update,
            "⚙️ *Settings menu*\n━━━━━━━━━━━━━━━━━━\nPick a section:",
            reply_markup=settings_sections_kb(is_owner=is_own),
        )

    # ---------- settings sections ----------
    if data == "ad:set:bot":
        return await safe_edit(
            update,
            "🤖 *Bot Control*\n━━━━━━━━━━━━━━━━━━\nChange the main bot settings:",
            reply_markup=bot_control_kb(db.settings),
        )

    if data == "ad:set:admins":
        if not is_owner(update.effective_user.id):
            return await safe_answer(
                update,
                "⛔️ Only the Owner can do this.\n\n"
                f"Your ID: {update.effective_user.id}\n"
                f"Owner ID: {ADMIN_ID}",
                alert=True,
            )
        sub_admins = [uid for uid in db.data.get("admins", []) if uid != ADMIN_ID]
        return await safe_edit(
            update,
            "👥 *Admin Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            "Use the buttons below to add or remove a sub-admin / helper:",
            reply_markup=admin_mgmt_kb(sub_admins, list(db.data.get("helpers", []))),
        )

    if data == "ad:set:pay":
        return await safe_edit(
            update,
            "💳 *Payment Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            "Change the payment methods:",
            reply_markup=payment_mgmt_kb(db.settings),
        )

    # 🔔 Auto Payment gateways — which wallets confirm a payment by
    # themselves. The credentials are typed in the web panel (there are
    # many fields); this screen shows the state and points there.
    if data == "gwl:list" or head == "gwl":
        try:
            from payments.gateways import gateway_status
            gws = gateway_status()
        except Exception:
            gws = []
        try:
            from payments.settlement import callback_base
            base = callback_base()
        except Exception:
            base = ""
        lines = []
        for g in gws:
            mark = "✅ ready" if g.get("configured") else "⚪️ not set up"
            lines.append(f"{mark} — {g.get('label','')}")
        body = (
            "🔔 *Auto Payment Gateways*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "A wallet with a gateway confirms its own payments — the money "
            "is credited the moment it lands, with no phone app and no "
            "manual approve.\n\n"
            + ("\n".join(lines) if lines else "No gateways available.")
            + "\n\n"
            + (f"🔗 Callback: `{base}`" if base
               else "⚠️ *No public callback URL yet* — the gateways have "
                    "nowhere to call back. Set it in the web panel: "
                    "Settings → Auto Payment.")
            + "\n\nThe credentials are entered in the web panel "
              "(Settings → Auto Payment) — there are many fields, and a "
              "phone screen is not the place for them."
        )
        rows = [[ib("↩ Payment Management", B, ICON["back"],
                    callback_data="ad:set:pay")]]
        return await safe_edit(update, body,
                               reply_markup=InlineKeyboardMarkup(rows))

    if data == "ad:set:db":
        return await safe_edit(
            update,
            "🗄️ *Database Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            "Manage the database:",
            reply_markup=db_mgmt_kb(is_owner(update.effective_user.id)),
        )

    if data == "ad:set:premium":
        return await safe_edit(
            update,
            "🌟 *Premium Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            "Customise the icons:",
            reply_markup=premium_mgmt_kb(),
        )

    if data == "ad:set:maint":
        return await safe_edit(
            update,
            "🛠️ *Maintenance Control*\n━━━━━━━━━━━━━━━━━━━━",
            reply_markup=maint_kb(db.settings),
        )

    if data == "ad:set:business":
        s = db.settings
        try:
            min_q = int(float(s.get("business_min_qty", 1000)))
        except (TypeError, ValueError):
            min_q = 1000
        try:
            disc = float(s.get("business_discount", 10))
        except (TypeError, ValueError):
            disc = 10.0
        packs = s.get("business_packs", [1000, 2000, 3000, 10000])
        return await safe_edit(
            update,
            "💼 *Business Management*\n━━━━━━━━━━━━━━━━━━━━\n"
            f"{'🟢 ON' if s.get('business_enabled', True) else '🔴 OFF'}\n"
            f"📦 Min Qty: *{min_q}*\n"
            f"🎉 Discount: *{disc:.0f}%* OFF retail (auto)\n"
            f"📋 Packs: *{packs}*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Retail 50 → Business 45 means 10% OFF.",
            reply_markup=business_mgmt_kb(s),
        )

    if data == "biz:toggle":
        s = db.settings
        s["business_enabled"] = not s.get("business_enabled", True)
        await db.save()
        await safe_answer(update, f"Business {'ON' if s['business_enabled'] else 'OFF'}")
        return await safe_edit(
            update,
            "💼 *Business Management*",
            reply_markup=business_mgmt_kb(s),
        )

    if data == "biz:min":
        context.user_data["adm"] = {"step": "biz_min"}
        return await safe_edit(
            update,
            "📦 *Business Min Qty*\n\nSend minimum pcs (e.g. 1000):",
            reply_markup=admin_cancel_kb("business"),
        )

    if data == "biz:disc":
        context.user_data["adm"] = {"step": "biz_disc"}
        return await safe_edit(
            update,
            "🎉 *Business Discount %*\n\nSend discount 0-90 (e.g. 10 for 10% OFF):",
            reply_markup=admin_cancel_kb("business"),
        )

    if data == "biz:packs":
        context.user_data["adm"] = {"step": "biz_packs"}
        return await safe_edit(
            update,
            "📋 *Business Packs*\n\nSend comma list (e.g. 1000,2000,3000,10000):",
            reply_markup=admin_cancel_kb("business"),
        )

    # bot_token / bot_name cannot be changed here - see ENV_ONLY_SETTINGS.
    # The check is on the SETTING NAME, not on the whole callback string:
    # the button sends "st:bot_token:bot", so the old check never fired
    # and the owner got "⚠️ Unknown setting: bot_token" instead of the
    # explanation.
    if data in ENV_ONLY_SETTINGS:
        await safe_answer(update)
        return await safe_edit(update, ENV_ONLY_SETTINGS[data],
                               reply_markup=back_home())

    if data == "ad:set:db:mysql":
        await safe_answer(update)
        return await safe_edit(
            update,
            "🗄️ *MySQL*\n━━━━━━━━━━━━━━━━━━━━\n"
            "This bot uses a JSON file database — no MySQL needed. ✅\n\n"
            "📌 Use **Export** to take a backup — the file is saved right here. "
            "The bot keeps working.",
            reply_markup=back_home(),
        )

    if head == "st":
        if len(parts) < 2:
            return await safe_answer(update, "⚠️ Unknown button.", alert=True)
        key = parts[1]
        # ":bot" / ":maint" / ":pay" records the menu the prompt was opened
        # from, so Cancel AND the save-confirmation land back there
        # instead of dumping the admin on an unrelated screen.
        origin = parts[2] if len(parts) > 2 else "home"
        # The token and the bot name live in config.py, not in the settings
        # table — so they are answered with the explanation instead of the
        # "unknown setting" dead end.
        if key in ENV_ONLY_SETTINGS:
            await safe_answer(update)
            return await safe_edit(update, ENV_ONLY_SETTINGS[key],
                                   reply_markup=back_home())
        if key not in db.settings:
            context.user_data.pop("adm", None)
            return await safe_answer(update, f"⚠️ Unknown setting: {key}", alert=True)
        context.user_data["adm"] = {"step": "setting", "key": key, "origin": origin}
        current = db.settings.get(key)
        current_line = ""
        if current not in (None, ""):
            current_line = f"📌 Current value: `{code(current)}`\n\n"
        if key == "min_deposit":
            hint = f"_(a number only, e.g. 50 — {db.currency})_"
        elif key == "dollar_rate":
            hint = (
                "_TK per **1 USD** — bKash / Nagad / Rocket deposits are "
                "converted by it (127 TK paid at rate 127 → $1 credited). "
                "Binance Pay is always 1:1._")
        elif key == "currency":
            hint = "_(e.g. `USDT`, `TK`, `BDT` — shown after every amount)_"
        elif key in ("history_channel", "order_channel", "deposit_channel"):
            hint = "_(write `@channelusername` or `-100…`)_"
        else:
            hint = "_send the new value_"
        return await safe_edit(
            update,
            f"✏️ Send the new value for *`{key}`*.\n\n"
            f"{current_line}{hint}",
            reply_markup=admin_cancel_kb(SETTING_CANCEL.get(origin, "home")),
        )

    if head == "stm":
        s = db.settings
        s["maintenance"] = not s.get("maintenance")
        await db.save()
        await safe_answer(update, "🔄 Maintenance toggled.")
        return await open_admin_panel(update, context)
    # ---------- stats / reload ----------
    if data == "ad:stats":
        s = db.stats()
        body = (
            "📊 *Full statistics*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 Total users: {s['users']}\n"
            f"🆕 Last 24 hours: {s['new_users_24h']}\n"
            f"⛔️ blocked: {s['blocked']}\n"
            f"💰 Floating balance: {money(s['balance'])} {db.currency}\n"
            f"📦 Products: {s['products']} (stock {s['stock']})\n"
            f"🧾 Total orders: {s['orders']}\n"
            f"⏳ pending: {s['pending_orders']}\n"
            f"✅ delivered: {s['delivered']}\n"
            f"💵 revenue: {money(s['revenue'])} {db.currency}\n"
            f"💳 Total deposits: {s['deposits']} ({money(s['deposited'])} {db.currency})"
        )
        return await safe_edit(update, body, reply_markup=back_home())

    if data == "ad:reload":
        db.reload()
        await safe_answer(update, "♻️ Reloaded.")
        return await open_admin_panel(update, context)

    if data == "emoji2code":
        await safe_answer(update)
        context.user_data["adm"] = {"step": "emoji2code"}
        await safe_edit(
            update,
            "🎯 *Emoji → Code Finder*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "যেকোনো Premium/animated emoji পাঠাও।\n"
            "সেই emoji এর Telegram Custom Emoji ID বের করে দেব।\n\n"
            "📌 ওই ID টা Products/Categories এর 🏷 কোড বক্সে ব্যবহার করো।\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "একটা emoji পাঠাও...",
            reply_markup=admin_cancel_kb("home"),
        )
        return

    await safe_answer(update, "⚠️ Invalid button.", alert=True)


# ===============================================================
#  SUB-SCREENS
# ===============================================================
async def view_order(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str) -> None:
    order = db.order(order_id)
    if not order:
        return await safe_answer(update, "⚠️ Order not found.", alert=True)
    user = db.user(order["user_id"])
    body = (
        "🧾 *Order details*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Order ID: `{order['id']}`\n"
        f"🧾 Invoice: {order['invoice']}\n"
        f"👤 {esc(user.get('name') or '—')} {username_of(order['user_id'])}\n"
        f"🆔 User ID: `{order['user_id']}`\n"
        f"💰 User balance: {money(user.get('balance', 0))} {db.currency}\n"
        f"📂 Category: {esc(order.get('cat_name') or order.get('cat') or '—')}\n"
        f"📦 Package: {esc(order['name'])}\n"
        f"🔢 Quantity: {order['qty']} × {money(order['unit'])}\n"
        f"💵 Total: *{money(order['total'])} {db.currency}*\n"
        f"🕐 Time: {fmt_ts(order['time'])}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    await safe_edit(update, body, reply_markup=order_verify_kb(order_id))


async def show_product(update: Update, context: ContextTypes.DEFAULT_TYPE, pid: int) -> None:
    try:
        p = db.product(pid)
        if not p:
            return await safe_answer(update, "⚠️ Product not found.", alert=True)
        cat = db.category(p["cat"]) or {}
        mode = p.get("delivery_mode", "auto")
        pool_n = len(p.get("items") or [])
        stock_n = p.get("stock", 0)
        warn = ""
        if mode == "auto" and stock_n != pool_n:
            warn = (
                f"\n⚠️ *Mismatch:* stock {stock_n} but pool has {pool_n} — "
                "fix it with Bulk Add."
            )
        size = data_size_label(p)
        size_line = f"📊 Data amount: *{size}*\n" if size else ""
        body = (
            f"{face_text(p.get('emoji'), '📦')} *{esc_bold(p['name'])}*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 ID: `{p['id']}`\n"
            f"📂 Category: {face_text(cat.get('emoji'))} {esc(cat.get('name', p['cat']))}\n"
            f"💵 Price: *{money(p['price'])} {db.currency}*\n"
            f"{size_line}"
            f"📦 Stock: *{stock_n}* • sold: {p.get('sold', 0)}\n"
            f"🚚 Delivery: {'⚡ Auto' if mode == 'auto' else '📋 Manual'}\n"
            f"📝 Description: {esc(p.get('desc') or '—')}\n"
            f"🧬 Item pool: {pool_n} items\n"
            f"📦 Content: {'yes' if p.get('content') else 'none'}\n"
            f"🏷 Type: {esc(p.get('kind', 'generic'))}\n"
            f"🔄 Status: {'🟢 ON' if p.get('on', True) else '🔴 OFF'}"
            f"{warn}"
        )
        await safe_answer(update)
        await safe_edit(update, body, reply_markup=admin_product_menu(pid))
    except Exception as exc:  # never leave the button dead
        log.exception("show_product(%s) failed", pid)
        await safe_answer(update, f"⚠️ Could not show the product: {exc}", alert=True)


async def start_field_edit(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           pid: int, field: str) -> None:
    product = db.product(pid)
    if not product:
        return await safe_answer(update, "⚠️ Product not found.", alert=True)
    if field == "cat":
        # pick the new category with buttons instead of typing an id
        return await safe_edit(
            update,
            f"📂 *Change category — {esc_bold(product['name'])}*\n\n"
            "Pick the new category:",
            reply_markup=admin_category_pick(db.categories, f"sc:{pid}"),
        )
    if field == "kind":
        return await safe_edit(
            update,
            f"📦 *Change type — {esc_bold(product['name'])}*\n\n"
            "Pick the new type:",
            reply_markup=admin_kind_pick(pid),
        )
    context.user_data["adm"] = {"step": "field", "pid": pid, "field": field}
    prompts = {
        "name": "✏️ Send the new name:",
        "price": "💵 Send the new price:",
        "stock": "📦 Send the new stock number:",
        "desc": "📝 Send the new description (send — to clear it):",
        "content": "📦 Send the delivery content:",
        "items": "🧬 Send the item pool (one per line):",
        "additems": "🧬 Send the new items (one per line, they are added to the old ones):",
        "size": ("📦 *Data amount*\n\n"
                 "Write how much data one unit gives — e.g. `100MB` or `1GB`\n"
                 "_(send just `—` to clear it)_"),
    }
    await safe_edit(
        update,
        prompts.get(field, "send the new value:"),
        reply_markup=admin_cancel_kb(f"pm:{pid}"),
    )


async def start_add_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["adm"] = {"step": "addprod", "field": "cat", "data": {}}
    # Entry point of a 5-step wizard (category → kind → name → price →
    # desc). "Back" alone is not an abort, so an explicit Cancel row is
    # added to leave without creating anything half-way. The picker also
    # offers "create new category" so a shop with no categories yet never
    # dead-ends here.
    rows = [list(r) for r in admin_category_pick(
        db.categories, "cacat", new_cb="cacatnew").inline_keyboard]
    rows.append([ib(CANCEL_TEXT, R, ICON["no"], callback_data="ad:cancel:home")])
    await safe_edit(update, "📂 *New product — step 1/5*\n\n"
                           "Which category should it go in? Pick one:",
                     reply_markup=InlineKeyboardMarkup(rows))


async def user_balance_tool(update: Update, context: ContextTypes.DEFAULT_TYPE,
                            uid: int, action: str) -> None:
    record = db.user(uid)
    if action in ("block", "unblock"):
        record["blocked"] = action == "block"
        if action == "unblock":
            # Fresh start — otherwise the next duplicate attempt lands on
            # an already-full 3/3 counter and blocks them again at once.
            record["txid_dup_attempts"] = 0
            record.pop("txid_dup_last_at", None)
            record.pop("txid_dup_first_at", None)
            if record.get("blocked_reason") == "duplicate_txid":
                record.pop("blocked_reason", None)
                record.pop("blocked_at", None)
        await db.save()
        await safe_answer(update, "🔄 Updated.")
        return await view_user_again(update, context, uid)

    context.user_data["adm"] = {"step": "balance", "uid": uid, "action": action}
    action_label = {
        "give": "➕ Add",
        "take": "➖ Subtract",
        "gift": "🎁 Gift",
    }.get(action, action)
    await safe_edit(
        update,
        f"Send the amount ({action_label})\n\n"
        f"Current balance: {money(record.get('balance', 0))} {db.currency}\n"
        "_(a number only — e.g. 50)_",
        reply_markup=admin_cancel_kb(f"au:{uid}"),
    )


async def view_user_again(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int) -> None:
    record = await resolve_user_profile(context.bot, uid)
    body = (
        "👤 *User details*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ID: `{record['id']}`\n"
        f"👤 Name: {esc(record.get('name') or '—')}\n"
        f"🔗 Username: {('@' + esc(record['username'])) if record.get('username') else '—'}\n"
        f"💰 Balance: *{money(record.get('balance', 0))} {db.currency}*\n"
        f"🧾 Total orders: {record.get('total_orders', 0)}\n"
        f"⛔️ blocked: {'yes' if record.get('blocked') else 'no'}"
    )
    await safe_edit(update, body, reply_markup=admin_user_kb(uid))


# ===============================================================
#  USERS — paginated list + search
# ===============================================================
USERS_PER_PAGE = 10

# filter key -> (label, predicate)
USER_FILTERS = {
    "all":     ("All Users", lambda u: True),
    "buyers":  ("Buyer Users", lambda u: u.get("total_orders", 0) > 0),
    "blocked": ("Blocked Users", lambda u: bool(u.get("blocked"))),
}


def _users_matching(flt: str) -> list:
    _, pred = USER_FILTERS.get(flt, USER_FILTERS["all"])
    users = [u for u in db.data["users"].values() if isinstance(u, dict) and pred(u)]
    # Newest first — the same order the admin used to see.
    users.sort(key=lambda u: u.get("joined", 0), reverse=True)
    return users


def _user_line(u: dict, index: int) -> str:
    name = esc(u.get("name") or "—")
    uname = f"@{esc(u['username'])}" if u.get("username") else "—"
    blocked = " • ⛔️ *Blocked*" if u.get("blocked") else ""
    return (
        f"{index}. {name} • `{u['id']}`\n"
        f"   🔗 {uname} • 💰 {money(u.get('balance', 0))} {db.currency} • "
        f"🧾 {u.get('total_orders', 0)}{blocked}"
    )


async def show_users(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     page: int = 1, flt: str = "all") -> None:
    """One page of the users list, with filters and search.

    Replaces the old "newest 20 in a wall of text, 10 buttons" screen,
    which could not manage more than a handful of accounts.
    """
    label = USER_FILTERS.get(flt, USER_FILTERS["all"])[0]
    users = _users_matching(flt)
    total = len(users)
    pages = max(1, (total + USERS_PER_PAGE - 1) // USERS_PER_PAGE)
    page = max(1, min(page, pages))
    chunk = users[(page - 1) * USERS_PER_PAGE:page * USERS_PER_PAGE]

    body = (
        f"👥 *User Management*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Total Users: *{len(db.data['users'])}*\n"
        f"🔎 Filter: {label} — *{total}*\n"
        f"📄 Page: *{page}/{pages}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
    )
    if chunk:
        start = (page - 1) * USERS_PER_PAGE + 1
        body += "\n".join(
            _user_line(u, start + i) for i, u in enumerate(chunk)
        )
    else:
        body += "ℹ️ No users in this filter."
    body += "\n\n👇 Tap a user to manage balance/block."
    return await safe_edit(
        update, body,
        reply_markup=admin_users_kb(chunk, page, pages, flt),
    )


async def search_users_reply(update: Update, context: ContextTypes.DEFAULT_TYPE,
                             text: str) -> None:
    """Handle the ID / @username / name the admin typed on the search screen."""
    context.user_data.pop("adm", None)
    query = (text or "").strip().lstrip("@").lower()

    results: list = []
    if query.lstrip("-").isdigit():
        rec = db.get_user(int(query))
        if rec:
            results = [rec]
    if not results:
        for u in db.data["users"].values():
            if not isinstance(u, dict):
                continue
            if (query in (u.get("username") or "").lower()
                    or query in (u.get("name") or "").lower()):
                results.append(u)
            if len(results) >= 10:
                break

    if not results:
        return await safe_send(
            update.effective_chat.id,
            f"🔍 No one found for `{code(text)}`.\n"
            "Try again, or use the buttons 👇",
            reply_markup=admin_users_kb([], 1, 1, "all"),
        )

    body = (
        f"🔍 *Search Results: {len(results)}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        + "\n".join(_user_line(u, i) for i, u in enumerate(results, 1))
        + "\n\n👇 Tap a user to manage."
    )
    grid = [
        [ib(f"👤 {(u.get('name') or str(u['id']))[:18]} • {money(u.get('balance', 0))}",
            R if u.get("blocked") else B, ICON["user"], callback_data=f"au:{u['id']}")]
        for u in results
    ]
    grid.append([ib("↩ All Users", B, ICON["back"], callback_data="ad:users")])
    await safe_send(update.effective_chat.id, body,
                    reply_markup=InlineKeyboardMarkup(grid))


# ===============================================================
#  ADD-PRODUCT WIZARD (5 short steps)
# ===============================================================
def _buy_now_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [ib("🛒 Buy Now", G, ICON["rocket"], callback_data="menu:buy")],
    ])


def _product_card(product: dict) -> str:
    """Shared product lines: name, category, price, stock."""
    cat = db.category(product.get("cat", "")) or {}
    stock = product.get("stock", 0)
    pool_n = len(product.get("items") or [])
    cur = db.currency
    return (
        f"{face_text(product.get('emoji'), '📦')} *{esc_bold(product['name'])}*\n"
        f"📂 Category: {esc(cat.get('name') or product.get('cat', ''))}\n"
        f"💵 Price: *{money(product['price'])} {cur}*\n"
        f"📦 Stock: *{pool_n if pool_n else stock}*"
    )


async def announce_new_product(context: ContextTypes.DEFAULT_TYPE,
                               product: dict, added: int = 0) -> dict:
    """Queue a "new product / restocked" notification to every user.

    Called ONLY when accounts actually land in the pool (Bulk Add) —
    never at product creation, when the stock is still 0 and there is
    nothing to buy. ``added`` is how many accounts this batch added, so
    the message can say it.
    """
    text = (
        "🆕 *NEW PRODUCT AVAILABLE!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        + _product_card(product) + "\n"
    )
    if added > 0:
        text += f"✨ *{added} new account(s) added!*\n"
    text += "\n🛒 Order now — press the button below!"

    kb = _buy_now_kb()
    row = await db.start_broadcast(text, kind="product",
                                  ref=product.get("id"),
                                  admin_id=getattr(
                                      context, "_bc_admin", None))
    start_broadcast(context, row, kb)
    return {"users_sent": 0, "users_failed": 0, "channels": 0,
            "queued": row["id"], "targets": len(row["targets"])}


async def announce_product_update(context: ContextTypes.DEFAULT_TYPE,
                                  product: dict, old_price) -> dict:
    """Queue a "product updated" notification (price change).

    Only called when the product actually has stock — announcing a new
    price for something nobody can buy recreates the exact bug this
    replaced (broadcasting a stock-0 product).
    """
    text = (
        "🔄 *PRODUCT UPDATED!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        + _product_card(product) + "\n"
        f"💵 Old price: {money(old_price)} {db.currency}\n"
        f"💵 New price: *{money(product['price'])} {db.currency}*\n\n"
        "\U0001F6D2 Order now — press the button below!"
    )
    kb = _buy_now_kb()
    row = await db.start_broadcast(text, kind="price_update",
                                  ref=product.get("id"),
                                  admin_id=getattr(
                                      context, "_bc_admin", None))
    start_broadcast(context, row, kb)
    return {"users_sent": 0, "users_failed": 0, "channels": 0,
            "queued": row["id"], "targets": len(row["targets"])}


# ---------------------------------------------------------------
#  BACKGROUND BROADCASTER
# ---------------------------------------------------------------
# Telegram allows ~30 messages/second. Above that it answers FloodWait,
# and the old code counted that as "failed" and moved on, so everyone
# past the limit was silently skipped. This paces itself below the
# ceiling, sleeps out any FloodWait the API still hands back, and drops
# genuinely-dead accounts (blocked the bot / deleted their account) so
# later broadcasts do not keep retrying them.

BROADCAST_RATE = 25          # messages per second, safely under the cap


def _bc_count(value) -> int:
    """Broadcast progress fields are lists while running and ints once
    finished. Read both so a card can never crash on its own state."""
    if isinstance(value, (list, tuple, set)):
        return len(value)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def broadcast_progress_kb(row: dict) -> InlineKeyboardMarkup:
    """Live progress card for a running/finished broadcast."""
    total = _bc_count(row.get("targets"))
    done = _bc_count(row.get("done"))
    failed = _bc_count(row.get("failed"))
    dead = _bc_count(row.get("dead"))
    pct = int(done * 100 / total) if total else 100
    bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
    running = row.get("status") == "running"

    lines = [
        "📢 *Broadcast report*\n" "━━━━━━━━━━━━━━━━━━",
        f"📊 Progress: `{bar}` *{pct}%*",
        f"👥 Total: *{total}*",
        f"✅ sent: *{done}*",
    ]
    if failed:
        lines.append(f"⚠️ failed: *{failed}*")
    if dead:
        lines.append(f"⛔️ blocked/deleted: *{dead}*")

    if running:
        lines.append("\n\u23F3 running… the bot keeps working normally.")
        keys = [ib("📊 Progress", B, ICON["graph"], callback_data="bc:prog")]
    else:
        if failed:
            lines.append("\n🔁 Some recipients did not get it. You can try again.")
            keys = [ib("🔁 Retry Failed", G, ICON["ok"],
                       callback_data="bc:retry")]
        else:
            keys = []
    keys.append(ib("↩ Back", B, ICON["back"], callback_data="ad:home"))
    return InlineKeyboardMarkup([keys])


def channel_broadcast_kb(row: dict):
    """URL-button keyboard for the CHANNEL copy of a broadcast.

    A callback button is DEAD inside a channel: only the posting admin's
    tap ever reaches the bot — for everyone else it spins and does
    nothing (the bot never even opens). So the channel copy gets t.me
    deep links instead: tapping "🛒 Buy Now" opens the bot, and for a
    product / price-update post it lands straight on THAT product
    (``?start=prod_<id>``). Returns None when the bot's @username cannot
    be resolved — a plain text post beats shipping dead buttons.
    """
    kind = row.get("kind")
    ref = row.get("ref")
    if kind in ("product", "price_update") and ref:
        payload, label = f"prod_{ref}", "🛒 Buy Now"
    else:
        payload, label = "", "🛖 Go to the shop"
    link = shop_deep_link(None, payload)
    if not link:
        return None
    return InlineKeyboardMarkup([[ib(label, G, ICON["rocket"], url=link)]])


def broadcast_kb(row: dict):
    """Build the inline keyboard a broadcast ships with.

    The admin's own custom URL buttons always win — a broadcast with a
    "Join Telegram" / "Visit Website" button is the whole point. When the
    admin gave no button we fall back to a shop deep link so a bare text
    post is never button-less. Returns None when nothing can be built.
    """
    rows = []
    for btn in (row.get("buttons") or []):
        if not isinstance(btn, dict):
            continue
        label = (btn.get("label") or "🔗 Link").strip()[:40] or "🔗 Link"
        url = (btn.get("url") or "").strip()
        if url.startswith(("http://", "https://", "t.me/")):
            rows.append([ib(label, G, ICON["rocket"], url=url)])
    if rows:
        return InlineKeyboardMarkup(rows)

    # No custom button — keep the old behaviour: a shop deep link, but
    # only when the bot's @username is known. A dead button is worse
    # than no button at all.
    kind = row.get("kind")
    ref = row.get("ref")
    if kind in ("product", "price_update") and ref:
        payload, label = f"prod_{ref}", "🛒 Buy Now"
    else:
        payload, label = "", "🛖 Go to the shop"
    link = shop_deep_link(None, payload)
    if not link:
        return None
    return InlineKeyboardMarkup([[ib(label, G, ICON["rocket"], url=link)]])


async def _send_broadcast_one(bot, uid, row, text, kb):
    """Deliver to ONE user, honouring photo + Markdown.

    A photo caption is capped at 1024 chars by Telegram (vs 4096 for a
    plain message), so an over-long caption would make the API reject the
    send for EVERY user. Trimming here keeps the post alive.

    A Markdown syntax error in one post must not kill the whole run — on
    a parse failure we retry once as plain text.
    """
    from utils import premiumize
    _pm = None
    text, _pm = premiumize(text, "Markdown")
    _pm = _pm or "Markdown"
    photo = (row.get("photo") or "").strip()
    if photo:
        caption = text[:1024]
        try:
            return await bot.send_photo(
                uid, photo, caption=caption,
                parse_mode=_pm, reply_markup=kb)
        except TelegramError as exc:
            low = str(exc).lower()
            if (isinstance(exc, RetryAfter) or "blocked" in low
                    or "chat not found" in low or "deactivated" in low
                    or "flood" in low or "too many requests" in low):
                raise
            if "parse" in low or "caption" in low:
                from utils import strip_html
                return await bot.send_photo(
                    uid, photo, caption=strip_html(caption), reply_markup=kb)
            # The image itself was rejected (bad file_id, dead URL…).
            # Fall through and send the text — one broken picture must not
            # silently deliver nothing to every user.
            log.warning("broadcast photo rejected (%s) — sending text only",
                        exc)
    try:
        return await bot.send_message(
            uid, text, parse_mode=_pm, reply_markup=kb)
    except TelegramError as exc:
        if "parse" not in str(exc).lower():
            raise
        from utils import strip_html
        return await bot.send_message(uid, strip_html(text), reply_markup=kb)


async def _broadcast_worker(bot, row: dict, kb, retry_only: bool = False) -> None:
    """Send one broadcast. Runs as a background task, never inline."""
    import asyncio

    # The WEB panel can send broadcasts itself now (it owns the same bot
    # token). If it already claimed this row, the bot must not send it a
    # second time — check the live row, not the possibly-stale object the
    # queue loop handed us.
    try:
        db.reload()
        fresh = db.broadcast(row.get("id")) or row
        if (fresh.get("claimed_by") == "web"
                and fresh.get("status") == "running"):
            log.info("broadcast %s is owned by the web sender — skipping",
                     row.get("id"))
            return
    except Exception:
        pass

    text = row["text"]
    # Prefer the row's own keyboard (built from the admin's custom URL
    # buttons) over whatever the caller passed in.
    kb = broadcast_kb(row) or kb
    # send_to: "users" | "channel" | "both". The channel copy used to be
    # sent ALWAYS, and a "channel only" post still spammed every user.
    send_to = str(row.get("send_to") or "users").strip().lower()
    if send_to not in ("users", "channel", "both"):
        send_to = "users"
    to_users = send_to in ("users", "both")
    to_channel = send_to in ("channel", "both")
    # "failed_ids"/"dead_ids" are the retryable / unreachable id lists;
    # "done"/"failed"/"dead" are plain counts. Keeping ids and counts
    # apart is what lets the retry button work after the run has
    # collapsed the id lists into integers.
    if retry_only:
        targets = list(row.get("failed_ids") or []) if to_users else []
        row["failed_ids"] = []
    else:
        targets = list(row.get("targets") or []) if to_users else []
        row["failed_ids"] = []
        row["dead_ids"] = []

    done = 0
    failed_ids = []
    dead_ids = list(row.get("dead_ids") or [])
    row["status"] = "running"
    row["done"] = 0
    row["failed"] = 0
    row["dead"] = len(dead_ids)
    await db.save_broadcast(row)

    admin_id = row.get("admin_id")
    total = len(targets)

    # ── Concurrent asyncio sending ────────────────────────────
    # Send up to BROADCAST_RATE messages per second using asyncio
    # semaphore to cap concurrency, plus a token-bucket for the
    # Telegram rate limit.  Result: 1000 users in ~36s, not 3 min.
    #
    # BROADCAST_RATE = 25 msg/s (admin_panel constant, stays same)
    # We launch batches of BROADCAST_RATE coroutines, let them run
    # concurrently, then await them all before the next batch so the
    # progress counter stays accurate.
    BATCH = BROADCAST_RATE   # coroutines per batch (= max/s)
    last_save = 0.0
    last_report = 0.0

    async def deliver_one(uid) -> str:
        """Send to one user. Returns 'ok', 'dead', or 'fail'."""
        try:
            await _send_broadcast_one(bot, uid, row, text, kb)
            return "ok"
        except RetryAfter as exc:
            wait = min(float(getattr(exc, "retry_after", 5) or 5), 300)
            log.warning("broadcast %s: rate-limited %.0fs at user %s",
                        row["id"], wait, uid)
            await asyncio.sleep(wait + 0.5)
            try:
                await _send_broadcast_one(bot, uid, row, text, kb)
                return "ok"
            except Forbidden:
                return "dead"
            except Exception as exc2:
                log.warning("broadcast %s to %s retry failed: %s",
                            row["id"], uid, exc2)
                return "fail"
        except Forbidden:
            return "dead"
        except Exception as exc:
            log.warning("broadcast %s to %s failed: %s", row["id"], uid, exc)
            return "fail"

    for batch_start in range(0, len(targets), BATCH):
        batch_uids = targets[batch_start: batch_start + BATCH]
        batch_start_t = time.monotonic()

        results = await asyncio.gather(
            *[deliver_one(uid) for uid in batch_uids],
            return_exceptions=False,
        )

        for uid, result in zip(batch_uids, results):
            if result == "ok":
                done += 1
            elif result == "dead":
                dead_ids.append(uid)
            else:
                failed_ids.append(uid)

        row["done"]   = done
        row["failed"] = len(failed_ids)
        row["dead"]   = len(dead_ids)

        # Throttle: if this batch finished faster than 1s, sleep the
        # remainder so we stay at BROADCAST_RATE msg/s.
        elapsed = time.monotonic() - batch_start_t
        if elapsed < 1.0 and batch_start + BATCH < len(targets):
            await asyncio.sleep(1.0 - elapsed)

        now_t = time.time()
        # Save progress every 3s for live UI updates.
        if now_t - last_save >= 3.0:
            last_save = now_t
            try:
                await db.save_broadcast(row)
            except Exception:
                pass
        # Report to admin every 5s during long broadcasts.
        if admin_id and now_t - last_report >= 5 and done < total:
            last_report = now_t
            try:
                await safe_send(bot, admin_id,
                                f"📢 Broadcast running… *{done}/{total}*",
                                reply_markup=broadcast_progress_kb(row))
            except Exception:
                pass

    # ---- channel copy ----
    # Only the PUBLIC history channel gets the post, and only when the
    # broadcast asked for channel/both. The order/deposit channels were
    # admin-alert targets and are no longer used — those alerts live in
    # the admin's bot now.
    chan_sent = 0
    target = db.setting("history_channel")
    if to_channel and target:
        norm = normalize_channel(target, fallback=0)
        if norm:
            from utils import premiumize as _premiumize
            _chan_text, _chan_pm = _premiumize(text, "Markdown")
            _chan_pm = _chan_pm or "Markdown"
            chan_kb = channel_broadcast_kb(row)
            chan_photo = (row.get("photo") or "").strip()
            try:
                if chan_photo:
                    try:
                        await bot.send_photo(norm, chan_photo, caption=_chan_text[:1024],
                                             parse_mode=_chan_pm,
                                             reply_markup=chan_kb)
                    except TelegramError as exc:
                        # A Markdown/caption error must not lose the channel
                        # copy while every user still got their message. A
                        # rejected IMAGE falls back to plain text too.
                        low = str(exc).lower()
                        if "parse" in low or "caption" in low:
                            from utils import strip_html
                            cap = str(_chan_text)[:1024]
                            if _chan_pm and "html" in str(_chan_pm).lower():
                                cap = strip_html(cap)
                            await bot.send_photo(norm, chan_photo,
                                                 caption=cap,
                                                 reply_markup=chan_kb)
                        else:
                            await bot.send_message(norm, _chan_text,
                                                   parse_mode=_chan_pm,
                                                   reply_markup=chan_kb)
                else:
                    try:
                        await bot.send_message(norm, _chan_text, parse_mode=_chan_pm,
                                               reply_markup=chan_kb)
                    except TelegramError as exc:
                        if "parse" not in str(exc).lower():
                            raise
                        from utils import strip_html
                        body = strip_html(_chan_text) if (_chan_pm and "html" in str(_chan_pm).lower()) else _chan_text
                        await bot.send_message(norm, body, reply_markup=chan_kb)
                chan_sent += 1
            except Exception as exc:
                log.warning("announce: history_channel failed: %s", exc)

    if dead_ids:
        db.prune_unreachable(dead_ids)

    row["status"] = "done"
    row["finished"] = time.time()
    row["done"] = done
    row["failed"] = len(failed_ids)
    row["dead"] = len(dead_ids)
    row["channels"] = chan_sent
    row["failed_ids"] = failed_ids
    await db.save_broadcast(row)

    if admin_id:
        await safe_send(
            bot, admin_id,
            "📢 *Broadcast finished!*\n" "━━━━━━━━━━━━━━━━━━\n"
            f"✅ sent: *{done}*\n"
            + (f"⚠️ failed: *{len(failed_ids)}*\n" if failed_ids else "")
            + (f"⛔️ blocked/deleted: *{len(dead_ids)}*\n" if dead_ids else "")
            + f"📡 Channel: *{chan_sent}*",
            reply_markup=broadcast_progress_kb(row),
        )


def start_broadcast(context, row: dict, kb, retry_only: bool = False) -> bool:
    """Fire the worker as a background task so the bot never blocks.

    PTB does not expose ``context.application``; the Context holds the
    Application privately. Going through ``get_running_loop().create_task``
    is the supported way and needs no private attribute at all.
    """
    import asyncio

    coro = _broadcast_worker(context.bot, row, kb, retry_only=retry_only)
    app = getattr(context, "_application", None)
    if app is not None and hasattr(app, "create_task"):
        app.create_task(coro)
        return True
    try:
        asyncio.get_running_loop().create_task(coro)
        return True
    except RuntimeError:
        # No loop running (shouldn't happen inside a handler).
        coro.close()
        log.error("could not start broadcast worker: no running loop")
        return False


async def broadcast_progress(update, context, bc_id: str = "") -> None:
    """Show / refresh the progress card."""
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    rows = db.broadcasts
    row = db.broadcast(bc_id) if bc_id else (rows[-1] if rows else None)
    await safe_answer(update)
    if not row:
        return await safe_edit(update, "ℹ️ There is no broadcast to show.",
                               reply_markup=back_home())
    return await safe_edit(
        update,
        "📢 *Broadcast report*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 `{row['id']}`\n"
        f"👥 sent: *{_bc_count(row.get('done'))}*"
        f" / *{_bc_count(row.get('targets'))}*\n"
        f"⚠️ failed: *{_bc_count(row.get('failed'))}*",
        reply_markup=broadcast_progress_kb(row),
    )


async def broadcast_retry_failed(update, context, bc_id: str = "") -> None:
    """Re-send only the users a previous broadcast could not reach."""
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)
    rows = db.broadcasts
    row = db.broadcast(bc_id) if bc_id else (rows[-1] if rows else None)
    await safe_answer(update)
    if not row or not _bc_count(row.get("failed")):
        return await safe_edit(update, "ℹ️ There is nothing to resend.",
                               reply_markup=back_home())
    kb = InlineKeyboardMarkup([
        [ib("🛒 Buy Now", G, ICON["rocket"], callback_data="menu:buy")],
    ])
    started = start_broadcast(context, row, kb, retry_only=True)
    if not started:
        return await safe_edit(update, "⚠️ The broadcast could not be started.",
                               reply_markup=back_home())
    return await safe_edit(update, "🔁 Resending the failed ones…",
                           reply_markup=broadcast_progress_kb(row))


async def _add_product_step(update: Update, context: ContextTypes.DEFAULT_TYPE,
                            flow: dict, text: str) -> bool:
    data = flow.setdefault("data", {})
    field = flow.get("field")
    chat = update.effective_chat.id
    cur = db.currency

    # field == "cat" and field == "kind" and field == "name" are handled via
    # callbacks (cacat: → wk:) — only price/desc remain as text steps.
    if field == "price":
        try:
            data["price"] = float(text.replace(",", ""))
        except ValueError:
            await safe_send(chat, "⚠️ Write a number only (e.g. 25)")
            return True
        flow["field"] = "desc"
        await safe_send(chat, "📝 *Description (optional)*\n\n"
                              "Write a short description, or press Skip below:",
                        reply_markup=InlineKeyboardMarkup([
                            [ib("⏩ Skip", G, ICON["skip"], callback_data="wskip")],
                            [ib(CANCEL_TEXT, R, ICON["no"],
                                callback_data="ad:cancel:home")],
                        ]))
        return True

    if field == "desc":
        if text.lower() not in ("skip", "-"):
            data["desc"] = text
        product = await db.add_product(
            cat=data["cat"],
            name=data["name"],
            price=data["price"],
            stock=0,          # stock starts at 0; admin adds items via Bulk Add
            desc=data.get("desc", ""),
            kind=data.get("kind", "generic"),
            emoji=data.get("emoji", "📦"),
        )
        context.user_data.pop("adm", None)
        cat = db.category(product["cat"]) or {}
        await safe_send(
            chat,
            f"✅ *Product added!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📂 Category: {face_text(cat.get('emoji'))} {esc(cat.get('name', product['cat']))}\n"
            f"📦 Name: {esc(product['name'])}\n"
            f"💵 Price: {money(product['price'])} {cur}\n"
            f"📦 Stock: *0*\n\n"
            "📢 *কি ইউজারদের ব্রডকাস্ট করবেন?*",
            reply_markup=InlineKeyboardMarkup([
                [ib("📢 ব্রডকাস্ট করুন", G, ICON["mega"],
                    callback_data=f"ad:bc_new_prod:{product['id']}")],
                [ib("⏩ Skip", R, ICON["skip"],
                    callback_data=f"ad:bc_skip:{product['id']}")],
                # ➕ A shop sells more than one product: the wizard used to
                # END here, so adding a second product meant starting the
                # whole thing over from the menu.
                [ib("➕ আরেকটা প্রোডাক্ট যোগ করুন", G, ICON["plus"],
                    callback_data="ad:addprod")],
            ]),
        )
        return True

    context.user_data.pop("adm", None)
    return True


# ===============================================================
#  ADMIN TEXT-STATE MACHINE
# ===============================================================
class _NoCb:
    """Callback-shaped wrapper so show_product()/view_user_again() can be reused."""

    def __init__(self, update: Update):
        self._u = update

    @property
    def callback_query(self):
        return None

    @property
    def effective_chat(self):
        return self._u.effective_chat

    @property
    def effective_user(self):
        return self._u.effective_user


# ===============================================================
#  PROXY MANAGER — shared helpers
# ===============================================================

# One proxy check at a time — a second tap queues nothing and changes
# nothing, so the pool is never checked twice in parallel.
_PX_CHECKING = False


async def _bulkadd_apply(update, context, pid: int, raw_lines) -> bool:
    """Merge lines into the product pool, show the result, announce it.

    Used by BOTH stock inputs — pasted text and an uploaded document —
    so dedupe/sync/broadcast behaviour is identical.
    """
    product = db.product(pid)
    if not product:
        await safe_send(update.effective_chat.id, "⚠️ Product not found.")
        return True
    pool = list(product.get("items") or [])
    existing = set(pool)
    added = skipped = 0
    for ln in raw_lines:
        ln = str(ln).strip()
        if not ln or ln.startswith("#"):
            continue
        # Accept ANY non-empty line. Normalize "|" to ":" so
        # email|password, email:password, plain emails, proxy
        # keys and CD-keys all work.
        if "|" in ln and ":" not in ln:
            entry = ln.replace("|", ":", 1).strip()
        else:
            entry = ln
        if not entry:
            continue
        if entry in existing:
            skipped += 1
        else:
            pool.append(entry)
            existing.add(entry)
            added += 1
    await db.update_product(pid, items=pool, stock=len(pool))
    context.user_data.pop("adm", None)
    summary = f"✅ *{added} account(s) added!*\n📦 Total stock: *{len(pool)}*"
    if skipped:
        summary += f"\n⚠️ duplicates skipped: {skipped}"
    await safe_send(update.effective_chat.id, summary)
    await show_product(_NoCb(update), context, pid)

    # Stock is real now — ask the admin whether to broadcast before sending.
    # Bulk Add with pure duplicates (added=0) adds nothing new → stay quiet.
    if added > 0:
        fresh = db.product(pid)
        if fresh:
            await safe_send(
                update.effective_chat.id,
                f"✅ *{added} account(s) added!*\n"
                f"📦 Total stock: *{len(fresh.get('items', []))}*\n\n"
                f"📢 *{esc(fresh.get('name',''))}* — কি ইউজারদের ব্রডকাস্ট করবেন?",
                reply_markup=InlineKeyboardMarkup([
                    [ib("📢 ব্রডকাস্ট করুন", G, ICON["mega"],
                        callback_data=f"ad:bc_new_prod:{pid}")],
                    [ib("⏩ Skip", R, ICON["skip"],
                        callback_data=f"ad:bc_skip:{pid}")],
                ]),
            )
    return True


def _proxy_counts_text() -> str:
    rows = db.data.get("proxies") or []
    c = importers.proxy_counts(rows)
    return (
        "🧿 *Proxy Manager*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 total: *{c['total']}* • ✅ alive: *{c['alive']}* • "
        f"❌ Dead: *{c['dead']}* • ⏳ Unchecked: *{c['unchecked']}*\n\n"
        "Add them one by one, or with a file. 🔍 Check tells you "
        "which ones work."
    )


async def _send_proxy_screen(update, context) -> None:
    rows = db.data.get("proxies") or []
    await safe_edit(update, _proxy_counts_text(),
                    reply_markup=proxy_menu_kb(rows))


async def _run_proxy_check(update, context, only_new: bool) -> None:
    """Check proxies 8-at-a-time (threads, never blocking the loop)."""
    global _PX_CHECKING
    rows = db.data.get("proxies") or []
    if only_new:
        targets = [r.get("url", "") for r in rows
                   if r.get("url") and r.get("status") not in ("alive", "dead")]
    else:
        targets = [r.get("url", "") for r in rows if r.get("url")]
    if not targets:
        return await safe_answer(update, "ℹ️ There is nothing to check.", alert=True)
    if _PX_CHECKING:
        return await safe_answer(update, "🔍 The previous check is still running!", alert=True)
    _PX_CHECKING = True
    msg = None
    try:
        msg = await safe_send(
            update.effective_chat.id,
            f"🔍 *Checking proxies…*\n`0 / {len(targets)}`")
        done = alive = dead = 0
        for i in range(0, len(targets), 8):
            chunk = targets[i:i + 8]
            results = await asyncio.gather(
                *[asyncio.to_thread(importers.check_proxy, u) for u in chunk],
                return_exceptions=True,
            )
            for url, res in zip(chunk, results):
                if isinstance(res, Exception):
                    res = {"ok": False, "latency_ms": None,
                           "error": str(res)[:110]}
                # Re-locate in the LIVE list (db.reload may have swapped
                # the list object since we snapshotted it above).
                for r in (db.data.get("proxies") or []):
                    if r.get("url") == url:
                        r["status"] = "alive" if res.get("ok") else "dead"
                        r["latency_ms"] = res.get("latency_ms")
                        r["checked"] = now()
                        r["error"] = res.get("error", "")
                        break
                done += 1
                alive += 1 if res.get("ok") else 0
                dead += 0 if res.get("ok") else 1
            if msg is not None:
                try:
                    await msg.edit_text(
                        f"🔍 *Checking proxies…*\n"
                        f"`{done} / {len(targets)}` • ✅ {alive} • ❌ {dead}")
                except (TelegramError, RetryAfter):
                    pass     # progress line is cosmetic; never fail the check
        await db.save()
        c = importers.proxy_counts(db.data.get("proxies") or [])
        final = (
            "✅ *Check finished!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🔍 tested: {done} • ✅ alive: {alive} • ❌ dead: {dead}\n"
            f"📦 in the library: {c['total']} total • {c['alive']} alive "
            f"• {c['dead']} dead")
        edited = False
        if msg is not None:
            try:
                await msg.edit_text(final)
                edited = True
            except (TelegramError, RetryAfter):
                pass
        if not edited:
            await safe_send(update.effective_chat.id, final)
        await _send_proxy_screen_msg(update, context)
    except Exception:
        log.exception("proxy check failed")
        await safe_send(update.effective_chat.id, "❌ The check failed — look at the log.")
    finally:
        _PX_CHECKING = False


async def _send_proxy_screen_msg(update, context) -> None:
    """Proxy screen as a NEW message (used after async check finishes,
    when the original callback message may be stale)."""
    rows = db.data.get("proxies") or []
    await safe_send(update.effective_chat.id, _proxy_counts_text(),
                    reply_markup=proxy_menu_kb(rows))


async def on_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Returns True when the message was consumed by an admin wizard."""
    flow = context.user_data.get("adm")
    if not flow:
        return False

    text = (update.message.text or "").strip()
    step = flow.get("step")

    # ---- user search (admin panel) ----
    if step == "user_search":
        await search_users_reply(update, context, text)
        return True

    # ---- ☁️ auto backup: destination chat ----
    if step == "bkchat":
        import backups

        chat_raw = text.strip()
        if chat_raw.startswith("https://t.me/") or chat_raw.startswith("t.me/+"):
            await safe_send(update.effective_chat.id,
                            "⚠️ An invite link will not work — give the channel @username or the -100 id.")
            return True
        targets = [backups.normalize_chat(x)
                   for x in chat_raw.split(",") if x.strip()]
        ok = []
        for t in targets:
            try:
                await context.bot.get_chat(t)
                ok.append(t)
            except Exception:
                pass
        if not ok:
            await safe_send(update.effective_chat.id,
                            "⚠️ The bot cannot reach this channel.\n"
                            "• Make the bot an admin in the channel (give it post rights)\n"
                            "• Use the @username or the -100 id")
            return True
        db.settings["backup_chat"] = ",".join(ok)
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id,
                        "✅ Destination set: " + ", ".join("`%s`" % o for o in ok)
                        + "\n\n📤 Want to send a test backup right now, "
                        "press \"📤 Backup now\".")
        return True

    # ---- ☁️ auto backup: interval (hours) ----
    if step == "bkint":
        try:
            hours = int(text.strip().split()[0])
        except (ValueError, IndexError):
            hours = 0
        if not (1 <= hours <= 168):
            await safe_send(update.effective_chat.id,
                            "⚠️ Give a number between 1 and 168 hours.")
            return True
        db.settings["backup_interval_hours"] = hours
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, f"✅ Interval set to {hours} hours.")
        return True

    # ---- ☁️ auto backup: keep N copies ----
    if step == "bkkeep":
        try:
            keep = int(text.strip().split()[0])
        except (ValueError, IndexError):
            keep = 0
        if not (1 <= keep <= 30):
            await safe_send(update.effective_chat.id,
                            "⚠️ Give a number between 1 and 30 copies.")
            return True
        db.settings["backup_keep"] = keep
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id,
                        f"✅ The last {keep} copies are kept, the old ones are deleted automatically.")
        return True

    # ---- 🔘 Button Editor: a new emoji for one home-panel button ----
    if step == "btnemoji":
        key = flow.get("key") or ""
        item = BUTTON_EDIT_ITEMS.get(key)
        if not item:
            context.user_data.pop("adm", None)
            await safe_send(update.effective_chat.id,
                            "⚠️ This button is not on the panel any more.")
            return True
        if is_locked_logo(key):
            # A brand logo never changes.
            context.user_data.pop("adm", None)
            await safe_send(
                update.effective_chat.id,
                "🔒 *This is a brand logo* — it always stays as it is, "
                "so it cannot be changed.")
            return True
        # One line, short: this string is pasted into a 20-char-wide
        # button, so a pasted paragraph would only make the panel ugly.
        value = " ".join(text.split())
        # A Premium custom-emoji id (15-25 digits) is a PICTURE, never
        # label text — it belongs in button_icons.
        if value.isdigit() and 15 <= len(value) <= 25:
            await safe_send(
                update.effective_chat.id,
                "⚠️ That is a Premium id, not an emoji.\n\n"
                "Use the ✨ button on this button's row to pick the "
                "Premium picture — it is applied for you.",
            )
            return True
        if not value or len(value) > 16:
            await safe_send(
                update.effective_chat.id,
                "⚠️ Send an emoji / short text on one line, 1 to 16 characters.")
            return True
        page = int(flow.get("page") or 0)
        # ---- deposit buttons: Payment Methods is their ONE source ----
        # The face the owner types here IS the face the Payment Methods
        # page holds, and therefore the face the customer's button draws
        # (WYSIWYG) — one record, never two that can drift apart.
        pmc_key = _deposit_pmc_key(key)
        if pmc_key:
            pmc = db.settings.get("payment_methods_config")
            pmc = dict(pmc) if isinstance(pmc, dict) else {}
            row = pmc.get(pmc_key)
            if isinstance(row, dict):
                row = dict(row)
                if value == item["emoji"]:
                    row.pop("emoji", None)      # back to the shipped face
                    row["emoji"] = item["emoji"]
                else:
                    row["emoji"] = value
                pmc[pmc_key] = row
                db.settings["payment_methods_config"] = pmc
                # An old exact id from the ✨ picker would keep drawing
                # the previous picture — the typed face wins now.
                icons = db.settings.get("button_icons")
                if isinstance(icons, dict) and key in icons:
                    icons = dict(icons)
                    icons.pop(key, None)
                    db.settings["button_icons"] = icons
                await db.save()
                context.user_data.pop("adm", None)
                await safe_send(
                    update.effective_chat.id,
                    f"✅ `{code(item['title'])}` — `{code(item['emoji'])}` → "
                    f"`{code(value)}`\n\n"
                    "Saved to *Payment Methods* — the customer's deposit "
                    "button now draws this exact emoji."
                )
                await _button_editor(update, context, page)
                return True
        overrides = db.settings.get("button_emojis")
        overrides = dict(overrides) if isinstance(overrides, dict) else {}
        if value == item["emoji"]:
            overrides.pop(key, None)   # same as default → nothing to store
        else:
            overrides[key] = value
        db.settings["button_emojis"] = overrides
        # An OLD exact id (from the ✨ picker or a previous Next Emoji)
        # would keep drawing the PREVIOUS picture, so the face the owner
        # just typed would look like it did nothing. The typed face wins
        # (WYSIWYG) — the stale picture goes with it.
        icons = db.settings.get("button_icons")
        if isinstance(icons, dict) and key in icons:
            icons = dict(icons)
            icons.pop(key, None)
            db.settings["button_icons"] = icons
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(
            update.effective_chat.id,
            f"✅ `{code(item['title'])}` — `{code(item['emoji'])}` → "
            f"`{code(value)}`"
        )
        await _button_editor(update, context, page)
        return True

    # ---- deposit rejection reason ----
    if step == "deposit_reject_note":
        return await _finish_reject_deposit(
            update, context, flow.get("deposit_id"), text[:200]
        )

    # ---- order rejection reason ----
    if step == "order_reject_note":
        order_id = flow.get("order_id")
        context.user_data.pop("adm", None)
        return await finish_reject_order(
            update, context, order_id, text[:250]
        )

    # ---- manual delivery content ----
    if step == "manual_deliver":
        order_id = flow.get("order_id")
        order = db.order(order_id)
        if not order:
            context.user_data.pop("adm", None)
            await safe_send(update.effective_chat.id, "⚠️ Order not found.")
            return True
        context.user_data.pop("adm", None)
        # Remember the content for later recovery from Order History.
        order["delivered"] = [text]
        if not order.get("kind"):
            _prod = db.product(order.get("product_id") or 0) or {}
            order["kind"] = _prod.get("kind", "generic")
        # Deliver to user
        await safe_send(
            context.bot, order["user_id"],
            T.delivered_note(order["invoice"]) + "\n\n" + text,
            reply_markup=InlineKeyboardMarkup([
                [ib("🛒 Buy More", G, ICON["rocket"], callback_data="menu:buy")],
                [ib("🧾 History", B, ICON["note"], callback_data="menu:orders")],
            ]),
        )
        # Update order status and user stats
        await db.set_order_status(order_id, "delivered",
                                  admin_id=update.effective_user.id)
        record = db.user(order["user_id"])
        record["total_orders"] = record.get("total_orders", 0) + 1
        record["total_spent"]  = round(record.get("total_spent", 0) + order["total"], 2)
        await db.save()
        await safe_send(
            update.effective_chat.id,
            f"✅ *Manual Delivery finished!*\n"
            f"🧾 Invoice: `{order['invoice']}`\n"
            f"👤 User: `{order['user_id']}`",
            reply_markup=back_home(),
        )
        await post_history(context, order)
        return True

    # ---- new category ----
    if step == "newcat":
        import hashlib, re, unicodedata
        raw_name = text.strip()
        name = raw_name.title() if (raw_name.isascii() and raw_name.islower() and len(raw_name) > 2) else raw_name
        if len(name) > 120:
            await safe_send(update.effective_chat.id,
                            "⚠️ The category name must be under 120 characters. Write it again:")
            return True
        norm = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
        ascii_part = re.sub(r"[^a-z0-9]+", "_", norm.lower()).strip("_")
        existing_ids = {str(c.get("id") or "") for c in (db.categories or []) if isinstance(c, dict)}
        digest = hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:8]
        if ascii_part and len(ascii_part) >= 2 and ascii_part.isascii():
            cat_id = ascii_part[:40].strip("_")
            if cat_id in existing_ids:
                if not any(isinstance(c, dict) and c.get("id") == cat_id and str(c.get("name") or "").strip().lower() == name.lower() for c in (db.categories or [])):
                    cat_id = f"{ascii_part[:28].strip('_')}_{digest}"
        else:
            cat_id = f"cat_{digest}"
        cat = await db.add_category(cat_id, name, "📦")
        ret = flow.get("ret") if isinstance(flow, dict) else None
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, f"✅ The category was added: "
                                                  f"{esc(cat['emoji'])} {esc(cat['name'])} (`{cat['id']}`)")
        if ret == "addprod":
            # Created from inside the Add Product wizard — resume it with
            # this fresh category already selected (no second trip through
            # the picker).
            context.user_data["adm"] = {"step": "addprod", "field": "kind",
                                        "data": {"cat": cat_id}}
            await safe_send(
                update.effective_chat.id,
                f"📦 *Step 2/5 — the product type*\n\n"
                f"Pick the type of item for *{esc(name)}*:",
                reply_markup=wizard_kind_pick(cat_id),
            )
            return True
        await safe_send(update.effective_chat.id, "📂 Category manager:",
                        reply_markup=admin_categories(db.categories))
        return True

    # ---- new product wizard ----
    if step == "addprod":
        return await _add_product_step(update, context, flow, text)

    # ---- settings value ----
    if step == "setting":
        key = flow["key"]
        origin = flow.get("origin", "home")
        value = text
        if key == "min_deposit":
            try:
                value = float(text.replace(",", ""))
            except ValueError:
                value = 0.0
            # "inf"/"nan" parse as floats and would corrupt the stored
            # value; and a 0/negative minimum would accept every spam
            # deposit request. Keep it a real, positive amount.
            if not is_valid_money(value) or value <= 0:
                await safe_send(
                    update.effective_chat.id,
                    "⚠️ Write a valid number, more than zero (e.g. 50).",
                )
                return True
        if key == "dollar_rate":
            try:
                value = float(text.replace(",", ""))
            except ValueError:
                value = 0.0
            # Same corruption guard as the minimum: the rate divides every
            # taka deposit, so 0 / blank / "inf" can never be stored.
            if not is_valid_money(value) or value <= 0:
                await safe_send(
                    update.effective_chat.id,
                    "⚠️ Write TK per 1 USD — a number more than zero "
                    "(e.g. 127).",
                )
                return True
            value = round(value, 4)
        if key == "currency":
            # A blank submit must never wipe the currency off every screen.
            cleaned = str(text).strip()[:12]
            if not cleaned:
                await safe_send(
                    update.effective_chat.id,
                    "⚠️ Write a currency code (e.g. USDT, TK, BDT).",
                )
                return True
            value = cleaned
        if key in ("history_channel", "order_channel", "deposit_channel"):
            # Accept bare names / t.me links / -100 ids; store the normalized
            # form so a missing "@" can never silently break delivery.
            cleaned = str(text or "").strip()
            if cleaned and cleaned != "-":
                norm = normalize_channel(cleaned, fallback=None)
                value = "" if norm is None else (norm if isinstance(norm, int) else str(norm))
            else:
                value = ""
            if key == "history_channel" and isinstance(value, str) and value:
                # The same channel can be EITHER the Force Join gate or
                # the Product History channel — never both.
                want = value.lstrip("@").lower()
                for c in (db.settings.get("force_join_channels") or []):
                    if str((c or {}).get("username", "")).lower() == want:
                        await safe_send(
                            update.effective_chat.id,
                            f"⚠️ @{want} is already in Force Join — remove "
                            "it there first, or pick another History channel.",
                        )
                        return True
        await db.set_setting(key, value)
        context.user_data.pop("adm", None)
        shown = money(value) if key in ("min_deposit", "dollar_rate") else value
        await safe_send(update.effective_chat.id,
                        f"✅ `{key}` updated: `{shown}`")
        # Land back on the menu the change was made FROM — dumping the
        # admin on the old flat settings screen made the whole flow
        # feel broken.
        if origin == "pay":
            await safe_send(update.effective_chat.id, "💳 *Payment Management*",
                            reply_markup=payment_mgmt_kb(db.settings))
        elif origin == "bot":
            await safe_send(update.effective_chat.id, "🤖 *Bot Control*",
                            reply_markup=bot_control_kb(db.settings))
        elif origin == "maint":
            await safe_send(update.effective_chat.id, "🛠️ *Maintenance Control*",
                            reply_markup=maint_kb(db.settings))
        else:
            await safe_send(
                update.effective_chat.id, "⚙️ *Settings*",
                reply_markup=settings_sections_kb(
                    is_owner=is_owner(update.effective_user.id)),
            )
        return True

    # ---- bulk add items (| or : separator both accepted) ----
    if step == "bulkadd":
        pid = flow["pid"]
        if not db.product(pid):
            context.user_data.pop("adm", None)
            await safe_send(update.effective_chat.id, "⚠️ Product not found.")
            return True
        lines = text
        raw = [ln.strip() for ln in str(lines).splitlines() if ln.strip()]
        return await _bulkadd_apply(update, context, pid, raw)

    # ---- product field edit ----
    if step == "field":
        pid, field = flow["pid"], flow["field"]
        old_price = None
        if field == "price":
            old = db.product(pid) or {}
            try:
                old_price = float(old.get("price", 0))
            except (TypeError, ValueError):
                old_price = 0
        try:
            if field in ("price", "stock") and not text.replace(".", "").replace("-", "").isdigit():
                await safe_send(update.effective_chat.id, "⚠️ Write a number only.")
                return True
            if field == "additems":
                product = db.product(pid)
                if not product:
                    await safe_send(update.effective_chat.id, "⚠️ Product not found.")
                    return True
                extra = [v.strip() for v in text.split("\n") if v.strip()]
                # The old code appended the items but never synced the
                # stock counter, so the panel kept showing the old stock
                # (and any broadcast would print the wrong number). It
                # also happily appended duplicates on a re-paste.
                new_pool = list(product.get("items") or [])
                known = set(new_pool)
                for v in extra:
                    if v not in known:
                        new_pool.append(v)
                        known.add(v)
                await db.update_product(pid, items=new_pool, stock=len(new_pool))
            elif field == "size":
                # "100MB" / "1GB" (or — to clear) → two normalised keys.
                # None means the text was unreadable: re-ask, don't save.
                parsed = parse_data_size(text)
                if parsed is None:
                    await safe_send(
                        update.effective_chat.id,
                        "⚠️ For example: `100MB` or `1GB`\n"
                        "Send just `—` to clear it.")
                    return True
                amount, unit = parsed
                await db.update_product(pid, data_amount=amount,
                                        data_unit=unit)
            else:
                await db.update_product(
                    pid, **{field: text if field != "desc" else ("" if text == "—" else text)})
        except Exception as exc:
            await safe_send(update.effective_chat.id, f"❌ Update failed: {exc}")
            return True
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, "✅ Update done!")
        await show_product(_NoCb(update), context, pid)

        # A price change on a live product is announced with old → new.
        # A price change on a stock-0 product stays quiet — broadcasting
        # it would send buyers to something they cannot buy, which is the
        # exact bug this whole change removes.
        if field == "price":
            fresh = db.product(pid) or {}
            if (fresh.get("stock", 0) or 0) > 0:
                try:
                    context._bc_admin = update.effective_user.id
                    res = await announce_product_update(context, fresh,
                                                        old_price or 0)
                    await safe_send(
                        update.effective_chat.id,
                        "📢 *Price-update broadcast started!*\n"
                        f"👥 Users will get it: *{res['targets']}*",
                    )
                except Exception as exc:
                    log.exception("announce_product_update failed")
                    await safe_send(update.effective_chat.id,
                                    f"⚠️ Notification failed: {exc}")
            else:
                await safe_send(
                    update.effective_chat.id,
                    "ℹ️ The stock is 0, so there was no broadcast. "
                    "Add accounts with Bulk Add and it will go out.",
                )
        return True

    # ---- balance adjust ----
    if step == "balance":
        try:
            amount = float(text.replace(",", ""))
        except ValueError:
            await safe_send(update.effective_chat.id, "⚠️ Write a valid number.")
            return True
        uid, action = flow["uid"], flow["action"]
        # Pull the LIVE record from the shared database first. The bot and
        # the web panel are two processes over one database.json; without a
        # reload here the bot added the amount to a STALE in-memory balance
        # and its save silently reverted whatever the web admin had just
        # done ("web has → TG has" broke, and amounts "did not stick").
        db.reload()
        record = db.user(uid)
        before = safe_float(record.get("balance"))
        if action in ("give", "gift"):
            # BUG-BA1 FIX: use add_balance() so MySQL sync fires correctly.
            # "gift" and "give" both add balance; the notification differs.
            new_bal = await db.add_balance(uid, amount)
        else:
            # BUG-BA2 FIX: use subtract_balance() — it rejects when the
            # user's balance is too low (consistent with the web panel)
            # instead of silently clamping to 0.
            ok = await db.subtract_balance(uid, amount)
            if not ok:
                await safe_send(
                    update.effective_chat.id,
                    f"⚠️ Insufficient balance.\n"
                    f"Current balance: *{money(before)} {db.currency}*\n"
                    f"Tried to deduct: *{money(amount)} {db.currency}*",
                )
                return True
            new_bal = db.user(uid).get("balance", 0)
        context.user_data.pop("adm", None)
        verb = "added to" if action == "give" else "deducted from"
        # BUG-G2 FIX: "gift" action sends the same celebratory message
        # the web panel's "🎁 Gift" button sends — consistent UX.
        if action == "gift":
            user_msg = (
                f"🎁 *Congratulations! You received a gift!*\n\n"
                f"💝 The admin has sent you a gift balance!\n"
                f"💰 *Gift amount: {money(abs(amount))} {db.currency}*\n"
                f"🏦 New balance: *{money(new_bal)} {db.currency}*\n\n"
                f"🎉 Enjoy your gift and happy shopping!"
            )
        else:
            user_msg = (
                f"🔔 *The admin updated your balance!*\n\n"
                f"💰 Amount {verb} your balance: *{money(abs(amount))} {db.currency}*\n"
                f"🏦 New balance: *{money(new_bal)} {db.currency}*"
            )
        await safe_send(context.bot, uid, user_msg)
        await view_user_again(_NoCb(update), context, uid)
        return True

    # ---- broadcast: capture the message, then offer photo / button ----
    if step == "broadcast":
        flow["text"] = text
        flow.setdefault("photo", "")
        flow.setdefault("buttons", [])
        flow["step"] = "broadcast_confirm"
        context.user_data["adm"] = flow
        body, kb = _broadcast_confirm_card(flow)
        await safe_send(update.effective_chat.id, body, reply_markup=kb)
        return True

    # ---- broadcast: paste a link button as "Label | https://url" ----
    if step == "broadcast_btn":
        if "|" in text:
            label, _, url = text.partition("|")
        else:
            parts = text.split(None, 1)
            label, url = (parts + [""])[:2]
        label = label.strip()
        url = url.strip()
        if not url.startswith(("http://", "https://", "t.me/")):
            await safe_send(
                update.effective_chat.id,
                "⚠️ The link must start with `http://` or `https://`.\n"
                "Format: `Button name | https://example.com`")
            return True
        flow.setdefault("buttons", []).append(
            {"label": label[:40] or "🔗 Link", "url": url})
        flow["step"] = "broadcast_confirm"
        context.user_data["adm"] = flow
        body, kb = _broadcast_confirm_card(flow)
        await safe_send(update.effective_chat.id, f"✅ The button was added.\n\n{body}",
                        reply_markup=kb)
        return True

    # ---- broadcast: waiting for the photo ----
    if step == "broadcast_photo":
        await safe_send(update.effective_chat.id,
                        "⚠️ Send a picture (not text), or cancel.",
                        reply_markup=admin_cancel_kb("home"))
        return True

    # ---- new payment method wizard ----
    if step == "new_pm_key":
        key = text.strip().lower().replace(" ", "_")
        if not key or not all(ch.isalnum() or ch == "_" for ch in key):
            await safe_send(update.effective_chat.id,
                            "⚠️ The key may only use letters, numbers or underscore. Write it again:")
            return True
        # Telegram caps callback_data at 64 bytes. "ptm:"/"pen:"/"pmd:" +
        # this key end up in a keyboard, and an over-long value makes
        # Telegram reject the WHOLE markup — which broke the Buy screen
        # for every customer with no way to delete the bad entry.
        if len(key.encode()) > 40:
            await safe_send(update.effective_chat.id,
                            "⚠️ The key must be under 40 characters (Telegram limit). Write it again:")
            return True
        flow["key"] = key
        flow["step"] = "new_pm_name"
        context.user_data["adm"] = flow
        await safe_send(
            update.effective_chat.id,
            "📝 *New payment method — step 2/4*\n\n"
            "Write the method name (e.g. bKash):",
            reply_markup=admin_cancel_kb("pay"),
        )
        return True

    if step == "new_pm_name":
        flow["name"] = text.strip()
        flow["step"] = "new_pm_emoji"
        context.user_data["adm"] = flow
        await safe_send(
            update.effective_chat.id,
            "🔣 *New payment method — step 3/4*\n\n"
            "Give it an emoji (e.g. 💳):",
            reply_markup=admin_cancel_kb("pay"),
        )
        return True

    if step == "new_pm_emoji":
        flow["emoji"] = text.strip()
        flow["step"] = "new_pm_account"
        context.user_data["adm"] = flow
        await safe_send(
            update.effective_chat.id,
            "📲 *New payment method — step 4/4*\n\n"
            "Write the account number or wallet address:",
            reply_markup=admin_cancel_kb("pay"),
        )
        return True

    if step == "new_pm_account":
        await db.add_payment_method(flow["key"], flow["name"], flow["emoji"], text.strip())
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, f"✅ The payment method was added: {esc(flow['name'])}")
        await safe_send(update.effective_chat.id, "💳 Payment Management:",
                        reply_markup=payment_mgmt_kb(db.settings))
        return True

    # ---- edit payment account number ----
    if step == "edit_pay_account":
        key = flow["key"]
        pmc = db.settings.get("payment_methods_config", {})
        if key in pmc:
            pmc[key]["account"] = text.strip()
            await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, "✅ The account number was updated.")
        await safe_send(update.effective_chat.id, "💳 Payment Management:",
                        reply_markup=payment_mgmt_kb(db.settings))
        return True

    # ---- edit payment note (customer-facing instruction) ----
    if step == "edit_pay_note":
        key = flow["key"]
        pmc = db.settings.get("payment_methods_config", {})
        if key in pmc:
            pmc[key]["note"] = text.strip()
            await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, "✅ The customer note was updated.")
        await safe_send(update.effective_chat.id, "💳 Payment Management:",
                        reply_markup=payment_mgmt_kb(db.settings))
        return True

    # ---- add sub-admin ----
    if step == "addadm":
        if not text.strip().lstrip("-").isdigit():
            await safe_send(update.effective_chat.id,
                            "⚠️ Give a valid Telegram User ID (numbers only).")
            return True
        new_uid = int(text.strip())
        admins = db.data.setdefault("admins", [])
        if new_uid not in admins:
            admins.append(new_uid)
            await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id,
                        f"✅ The sub-admin was added: `{new_uid}`")
        sub_admins = [uid for uid in db.data.get("admins", []) if uid != ADMIN_ID]
        await safe_send(update.effective_chat.id, "👥 Admin Management:",
                        reply_markup=admin_mgmt_kb(sub_admins, list(db.data.get("helpers", []))))
        return True

    # ---- add helper admin (owner only) ----
    if step == "addhlp":
        if not is_owner(update.effective_user.id):
            context.user_data.pop("adm", None)
            await safe_send(update.effective_chat.id,
                            "🔒 Only the Owner can add a helper.")
            return True
        if not text.strip().lstrip("-").isdigit():
            await safe_send(update.effective_chat.id,
                            "⚠️ Give a valid Telegram User ID (numbers only).")
            return True
        new_uid = int(text.strip())
        if new_uid in (db.data.get("admins") or []):
            await safe_send(update.effective_chat.id,
                            "⚠️ This ID is already a sub-admin — it cannot be a helper.")
            return True
        helpers = db.data.setdefault("helpers", [])
        if new_uid in helpers:
            await safe_send(update.effective_chat.id,
                            "⚠️ This ID is already a helper.")
            return True
        helpers.append(new_uid)
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id,
                        f"✅ The Helper Admin was added: `{new_uid}`")
        sub_admins = [uid for uid in db.data.get("admins", []) if uid != ADMIN_ID]
        await safe_send(update.effective_chat.id, "👥 Admin Management:",
                        reply_markup=admin_mgmt_kb(
                            sub_admins, list(db.data.get("helpers", []))))
        return True

    # ---- edit icon ----
    if step == "edit_icon":
        key = flow.get("key", "")
        value = text.strip()
        # A custom emoji id is a numeric string. Anything else (an emoji,
        # a word, a short number) is refused by the Bot API with
        # "custom_emoji_invalid" — and that takes the WHOLE keyboard down,
        # so the screen would silently lose every colour and every icon.
        if not (value.isdigit() and 15 <= len(value) <= 25):
            await safe_send(
                update.effective_chat.id,
                "⚠️ Send the custom emoji ID only — the long number, e.g. "
                "5215492745900077682.\n"
                "(To use a normal emoji, change the button FACE instead.)",
            )
            return True
        # The keyboard builder reads "button_icons" — the old "icons" key
        # was written here and nothing ever read it, so every change was
        # lost on the next restart.
        icons_overrides = db.settings.setdefault("button_icons", {})
        icons_overrides[key] = value
        ICON[key] = value
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id,
                        f"✅ The icon '{key}' was updated: {value}")
        await safe_send(update.effective_chat.id, "🌟 Premium Management:",
                        reply_markup=premium_mgmt_kb())
        return True

    # ---- force join add (Telegram panel) ----
    if step == "fj_add":
        # The SAME builder the web panel uses - a channel, a group, a
        # t.me link or an invite link all land in one row shape.
        entry, error = force_join_entry(text, "force")
        if error:
            await safe_send(update.effective_chat.id,
                            "\u26A0\uFE0F " + error + "\n\n"
                            "e.g. MyShopChannel  •  @MyShopChannel  •  "
                            "https://t.me/MyShopChannel")
            return True
        channels = db.settings.setdefault("force_join_channels", [])
        if any(str((c or {}).get("username", "")).lower()
               == entry["username"].lower() for c in channels):
            await safe_send(update.effective_chat.id,
                            f"\u26A0\uFE0F {entry['username']} already added.")
            return True
        # Step 1: channel or group?  Step 2: the button NAME the customer
        # sees.  Step 3: the LINK that button opens.  Everything is a
        # Force Join - the owner dropped the Optional mode.
        context.user_data["adm"] = {"step": "fj_kind", "entry": entry}
        await safe_send(update.effective_chat.id,
                        f"\U0001F4E2 {entry['username']}\n\n\u098f\u099f\u09be\u0020\u0995\u09bf\u0020\u099a\u09cd\u09af\u09be\u09a8\u09c7\u09b2\u0020\u09a8\u09be\u0995\u09bf\u0020\u0997\u09cd\u09b0\u09c1\u09aa\u003f",
                        reply_markup=force_join_kind_kb())
        return True

    # ---- force join: the BUTTON NAME the customer sees ----
    if step == "fj_name":
        flow = context.user_data.get("adm") or {}
        entry = dict(flow.get("entry") or {})
        name = str(text or "").strip()[:60]
        if name:
            entry["label"] = name
        context.user_data["adm"] = {"step": "fj_link", "entry": entry}
        await safe_send(
            update.effective_chat.id,
            "\U0001F517 *Link address*\n"
            "━━━━━━━━━━━━━━━━━\n"
            "বাটনে কোন লিংকে যাবে সেটা দিন (খালি রাখলে: "
            f"https://t.me/{entry.get('username', '')})",
            reply_markup=InlineKeyboardMarkup([
                [ib("⏭ Skip", G, ICON["skip"], callback_data="fjm:link:skip")],
                [ib("🛑 Cancel", R, ICON["no"], callback_data="ad:cancel:fjm")],
            ]),
        )
        return True

    # ---- force join: the LINK, then the row is stored ----
    if step == "fj_link":
        flow = context.user_data.get("adm") or {}
        entry = dict(flow.get("entry") or {})
        link = str(text or "").strip()
        if link:
            entry["url"] = link
        await _fj_store(update, context, entry)
        return True

    # ---- business settings ----
    if step == "biz_min":
        try:
            val = int(float(text.strip().replace(",", "")))
        except (TypeError, ValueError):
            val = 0
        if val < 10:
            await safe_send(update.effective_chat.id,
                            "⚠️ Minimum must be at least 10 (e.g. 1000).")
            return True
        db.settings["business_min_qty"] = val
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, f"✅ Business min qty → {val}")
        await safe_send(update.effective_chat.id, "💼 Business Management:",
                        reply_markup=business_mgmt_kb(db.settings))
        return True

    if step == "biz_disc":
        try:
            val = float(text.strip().replace("%", ""))
        except (TypeError, ValueError):
            val = -1
        if val < 0 or val > 90:
            await safe_send(update.effective_chat.id,
                            "⚠️ Discount must be 0-90 (e.g. 10).")
            return True
        db.settings["business_discount"] = val
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, f"✅ Business discount → {val:.0f}% OFF")
        await safe_send(update.effective_chat.id, "💼 Business Management:",
                        reply_markup=business_mgmt_kb(db.settings))
        return True

    if step == "biz_packs":
        parts = [p.strip().replace("k", "000").replace("K", "000")
                 for p in text.replace(",", " ").split()]
        packs = []
        for p in parts:
            try:
                v = int(float(p))
                if v >= 10:
                    packs.append(v)
            except (TypeError, ValueError):
                continue
        if not packs:
            await safe_send(update.effective_chat.id,
                            "⚠️ Send like: 1000, 2000, 3000, 10000")
            return True
        packs = sorted(set(packs))[:6]
        db.settings["business_packs"] = packs
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, f"✅ Business packs → {packs}")
        await safe_send(update.effective_chat.id, "💼 Business Management:",
                        reply_markup=business_mgmt_kb(db.settings))
        return True

    # ---- proxy add (one or many, as pasted text) ----
    if step == "proxy_add":
        new = importers.parse_proxy_lines(text)
        if not new:
            await safe_send(
                update.effective_chat.id,
                "⚠️ No valid proxy was found. Format:\n"
                "`host:port`\n`user:pass@host:port`\n"
                "`socks5://user:pass@host:port`\n\nWrite it again or press ⛔️ Cancel.")
            return True
        rows = db.data.get("proxies") or []
        existing = {r.get("url") for r in rows}
        added = 0
        for url in new:
            if url not in existing:
                rows.append({"url": url, "status": "none",
                             "latency_ms": None, "checked": None, "error": ""})
                existing.add(url)
                added += 1
        db.data["proxies"] = rows
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(
            update.effective_chat.id,
            f"✅ *Added:* {added}"
            + (f" • ⏭ duplicates: {len(new) - added}"
               if len(new) > added else ""))
        await _send_proxy_screen_msg(update, context)
        return True

    # ---- proxy file: must arrive as a document, not text ----
    if step == "proxy_file":
        await safe_send(
            update.effective_chat.id,
            "⚠️ Send the file *as a document* (`.txt` / `.csv`).\n"
            "One proxy per line, e.g.:\n`host:port`\n"
            "or paste all the proxies on one line and press ➕ *Add proxy*.")
        return True

    # ---- import db from document (handled separately in register) ----
    if step == "import_db":
        await safe_send(update.effective_chat.id,
                        "⚠️ Send a JSON file (as a document, not as text).")
        return True

    if step == "emoji2code":
        from keyboards import FACE_ICON, _norm_face, ANIMATED_EMOJI
        msg_text = (update.message.text or "").strip()
        entities = list(update.message.entities or [])

        custom_ids = [e.custom_emoji_id for e in entities if e.type == "custom_emoji"]

        if custom_ids:
            lines = [f"🆔 `{eid}`" for eid in custom_ids[:5]]
            result = (
                "✅ *Custom Emoji ID:*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(lines) +
                "\n━━━━━━━━━━━━━━━━━━━━\n"
                "এই ID টা 🏷 বক্সে paste করো।"
            )
        else:
            found = []
            for char in msg_text:
                key = _norm_face(char)
                eid = FACE_ICON.get(key) or ANIMATED_EMOJI.get(key)
                if eid:
                    found.append((char, eid))
            if found:
                lines = [f"{em} → `{eid}`" for em, eid in found[:5]]
                result = (
                    "✅ *Emoji ID পাওয়া গেছে:*\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    + "\n".join(lines) +
                    "\n━━━━━━━━━━━━━━━━━━━━\n"
                    "এই ID টা 🏷 বক্সে paste করো।"
                )
            else:
                result = (
                    "ℹ️ *Premium ID পাওয়া যায়নি।*\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    "💡 একটা animated/premium sticker emoji পাঠাও।\n"
                    f"তুমি পাঠিয়েছ: `{msg_text[:50]}`"
                )

        markup = InlineKeyboardMarkup([
            [ib("🔄 আরেকটা try", B, ICON["search"], callback_data="emoji2code")],
            [ib("↩ Admin Panel", G, ICON["home"], callback_data="ad:home")],
        ])
        await safe_send(update.effective_chat.id, result, reply_markup=markup)
        context.user_data.pop("adm", None)
        return True

    return False


# ===============================================================
#  DB IMPORT — consumes the uploaded .json backup
# ===============================================================
async def on_db_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Consume an uploaded file for whatever admin step is waiting for one.

    step == "import_db"   → JSON backup restore (full DB)
    step == "bulkadd"     → items file — .txt/.csv, one item per line
    step == "proxy_file"  → proxy file — one proxy per line

    Consuming raises ApplicationHandlerStop so no other handler touches
    the file; steps that are NOT waiting fall straight through.
    """
    import json

    from telegram.ext import ApplicationHandlerStop

    flow = context.user_data.get("adm")
    step = (flow or {}).get("step")
    if step not in ("import_db", "bulkadd", "proxy_file"):
        return                      # not waiting for a file — stay out of the way
    if not is_admin_full(update.effective_user.id):
        context.user_data.pop("adm", None)
        await safe_send(update.effective_chat.id, "⛔️ Admins only.")
        raise ApplicationHandlerStop
    message = getattr(update, "message", None)
    doc = getattr(message, "document", None) if message else None
    if doc is None:
        # Photo / text / anything that is not a document — keep the
        # wizard armed and tell the admin exactly what to send.
        if step == "bulkadd":
            hint = ("⚠️ Send the items as a file (a document, not a picture or text) — "
                    "one item per line.\n"
                    "or send the items directly as text.")
            dest = f"pm:{flow.get('pid')}"
        elif step == "proxy_file":
            hint = ("⚠️ Send the proxies as a file (as a document) — "
                    "one proxy per line.")
            dest = "px"
        else:
            hint = "⚠️ Send a JSON file (as a document, not a picture or text)."
            dest = "db"
        await safe_send(update.effective_chat.id, hint,
                        reply_markup=admin_cancel_kb(dest))
        raise ApplicationHandlerStop

    # PTB v21: File.download_as_bytearray() is the async call that
    # returns the bytes (there is no *_async variant — calling it
    # raised AttributeError and broke every DB import).
    MAX_IMPORT_BYTES = 20 * 1024 * 1024
    try:
        if getattr(doc, "file_size", 0) and doc.file_size > MAX_IMPORT_BYTES:
            raise ValueError("The file is over 20 MB — send a smaller one.")
        tg_file = await context.bot.get_file(doc.file_id)
        raw = await tg_file.download_as_bytearray()
        if len(raw) > MAX_IMPORT_BYTES:
            raise ValueError("The file is over 20 MB — send a smaller one.")
        # A file saved by Windows carries a UTF-8 BOM at the start — it
        # would break the JSON parse below, so it is stripped. ("\ufeff"
        # is the BOM character itself, written out so it is visible.)
        payload_text = bytes(raw).decode("utf-8", "replace").lstrip("﻿")
    except Exception as exc:
        log.warning("document download failed: %s", exc)
        await safe_send(
            update.effective_chat.id,
            f"❌ *Could not read the file*\n`{esc(str(exc))}`",
            reply_markup=admin_cancel_kb(
                "db" if step == "import_db"
                else "px" if step == "proxy_file"
                else f"pm:{flow.get('pid')}"),
        )
        raise ApplicationHandlerStop

    # ---------- items file (Bulk Add) ----------
    if step == "bulkadd":
        pid = flow.get("pid")
        lines = [ln.strip() for ln in payload_text.splitlines() if ln.strip()]
        # Excel "save as csv" of a single column appends a comma to every
        # line — drop ONE trailing empty column so items stay clean.
        lines = [ln[:-1].strip() if ln.endswith(",") and not ln[:-1].endswith(",")
                 else ln for ln in lines]
        if not lines:
            await safe_send(
                update.effective_chat.id,
                "⚠️ No lines were found in the file.",
                reply_markup=admin_cancel_kb(f"pm:{pid}"))
            raise ApplicationHandlerStop
        await safe_send(update.effective_chat.id,
                        f"📄 The file was read: {len(lines)} lines.")
        await _bulkadd_apply(update, context, pid, lines)
        raise ApplicationHandlerStop

    # ---------- proxy file ----------
    if step == "proxy_file":
        new = importers.parse_proxy_lines(payload_text)
        if not new:
            await safe_send(
                update.effective_chat.id,
                "❌ No valid proxy was found in the file.\n"
                "Format: `host:port` / `user:pass@host:port` / "
                "`socks5://host:port`",
                reply_markup=admin_cancel_kb("px"))
            raise ApplicationHandlerStop
        rows = db.data.get("proxies") or []
        existing = {r.get("url") for r in rows}
        added = 0
        for url in new:
            if url not in existing:
                rows.append({"url": url, "status": "none",
                             "latency_ms": None, "checked": None, "error": ""})
                existing.add(url)
                added += 1
        db.data["proxies"] = rows
        await db.save()
        context.user_data.pop("adm", None)
        await safe_send(
            update.effective_chat.id,
            f"✅ *Added from the file:* {added}"
            + (f" • ⏭ duplicates: {len(new) - added}"
               if len(new) > added else ""))
        await _send_proxy_screen_msg(update, context)
        raise ApplicationHandlerStop

    # ---------- JSON backup restore ----------
    try:
        payload = json.loads(payload_text)
        removed = await db.import_backup(payload)
    except Exception as exc:
        log.warning("db import failed: %s", exc)
        await safe_send(
            update.effective_chat.id,
            "❌ *Import failed*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"reason: `{esc(str(exc))}`\n\n"
            "Check that the file is valid JSON and "
            "try again, or press Cancel.",
            reply_markup=admin_cancel_kb("db"),
        )
        raise ApplicationHandlerStop

    context.user_data.pop("adm", None)
    await safe_send(
        update.effective_chat.id,
        "✅ *DB Merge সফল হয়েছে!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 Products: *{removed['products']}*\n"
        f"🗂 Categories: *{removed['categories']}*\n"
        f"👥 Users: *{removed['users']}*\n"
        f"🧾 Orders: *{removed['orders']}*\n"
        f"💰 Deposits: *{removed['deposits']}*\n\n"
        "✅ নতুন ও পুরনো ডাটা একসাথে merge হয়েছে।\n"
        "🔄 Bot এখন merged data দিয়ে কাজ করছে।",
        reply_markup=back_home(),
    )
    raise ApplicationHandlerStop


# ===============================================================
#  HELPER CLEAR/DELETE REQUESTS
# ===============================================================
async def _request_clear_approval(update, context, pid: int, kind: str):
    """A helper wants to clear/delete — ask the Owner instead of doing it."""
    product = db.product(pid)
    if not product:
        return await safe_answer(update, "⚠️ Product not found.", alert=True)
    dup = db.pending_approval_for(kind, pid)
    if dup:
        return await safe_answer(
            update, "📩 A request for this product was already sent. "
                    "Wait for the Owner's answer.", alert=True)
    helper_id = update.effective_user.id
    row = await db.add_approval(kind, pid, helper_id)
    owner = owner_id()
    if not owner:
        return await safe_answer(
            update, "⚠️ No Owner is set — the request was not sent.", alert=True)
    helper = db.get_user(helper_id) or {}
    work = ("🧬 clear all items" if kind == "clear_items"
            else "🗑 delete the product")
    await safe_send(
        context.bot, owner,
        "📩 *Helper Clear Request*\n"
        "━━━━━━━━━━━━\n"
        f"🤝 Helper: {esc(helper.get('name') or '—')} (`{helper_id}`)\n"
        f"📦 Product: {esc(product.get('name', ''))}\n"
        f"🧬 Items: *{len(product.get('items') or [])}*\n"
        f"🔧 Action: {work}\n"
        f"🕒 {fmt_ts(row.get('time'))}",
        reply_markup=approval_kb(row["id"]),
    )
    await safe_answer(update, "📩 The Owner's approval was requested.")
    return await safe_send(
        update.effective_chat.id,
        "📩 *Request sent*\n"
        "━━━━━━━━━━━━\n"
        f"📦 {esc(product.get('name', ''))}\n"
        f"🔧 {work}\n\n"
        "The work runs as soon as the Owner approves.",
    )


# ===============================================================
#  COMMAND ENTRY
# ===============================================================
async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin_full(update.effective_user.id):
        return await safe_send(update.effective_chat.id, "⛔️ Admins only.")
    await open_admin_panel(update, context)


# What a Helper Admin may NEVER touch (they do not even SEE these
# buttons — this is the server-side enforcement behind that).
HELPER_FORBIDDEN_EXACT = frozenset({
    "ad:users", "ad:usearch", "ad:top", "ad:broadcast", "ad:settings",
    "stm", "bc:yes", "bc:no", "bc:prog", "bc:retry",
    "addadm", "addhlp",
    "px:clr", "px:clr:yes",   # wiping the whole proxy pool is Owner's call
    "ad:sections",            # panel layout is Owner's call too
})
HELPER_FORBIDDEN_PREFIXES = (
    "au:", "ub:", "st:", "db:", "ad:set:",
    "ptm:", "pmd:", "pmn", "pmtype:", "pen:", "fjm:", "icn:", "biz:",
    "pcrc:",   # 💱 per-method currency flip — a settings call
    "rmadm:", "rmhlp:", "admu:", "bc:", "ap:",
    "ad:users",   # paginated list: ad:users, ad:users:2:buyers, ...
    "ad:sec",     # section toggles: ad:sec:products, ...
    "ad:clr",     # clear-all-products is Owner's call
    "ad:bc_new_prod:", "ad:bc_skip:",   # 📢 mass DM to every customer
    "bk",         # ☁️ auto backup — Owner's call (destination + restore)
    "be",         # 🔘 Button Editor — panel layout is the Owner's call
)


# What a Helper Admin may be allowed to do. The owner picks these per
# helper in the WEB panel (Settings -> Admin Support); a helper with no
# grant keeps the shipped default (operational rows only).
HELPER_CAPABILITIES = {
    # "oview:" is NOT here: it is a USER-panel callback (the customer
    # opening an order), it never reaches the admin router.
    "orders":     {"label": "\U0001F9FE Orders", "prefixes": ("ad:orders",)},
    "deposits":   {"label": "\U0001F4B3 Deposits", "prefixes": ("ad:deposits", "ad:fix")},
    "products":   {"label": "\U0001F4E6 Products", "prefixes": ("ad:products", "pr:", "ad:addprod")},
    "categories": {"label": "\U0001F5C2 Categories", "prefixes": ("ad:cats", "ct:", "cd:", "cacat", "cadd")},
    "users":      {"label": "\U0001F465 Users", "prefixes": ("ad:users", "au:", "ad:top")},
    "broadcast":  {"label": "\U0001F4E2 Broadcast", "prefixes": ("ad:broadcast", "bc:")},
    "business":   {"label": "\U0001F4BC Business", "prefixes": ("ad:set:business", "biz:")},
    "settings":   {"label": "\u2699\uFE0F Settings", "prefixes": ("ad:settings", "st:")},
    # The Premium buttons really send "icn:<key>" — the grant is checked
    # BEFORE the forbidden list, so a helper WITH this capability may
    # use them, and one without it is still refused.
    "premium":    {"label": "\U0001F31F Premium", "prefixes": ("ad:set:premium", "icn:")},
}

# The owner's own tools — a helper can NEVER be granted them, whatever
# the web panel says: the database (factory reset!), the backup
# destination, the panel layout and the button editor.
HELPER_NEVER_GRANTABLE = {"database", "backup", "sections", "buttons"}


def _helper_capability(data: str) -> str:
    """Which capability a callback belongs to ("" = none)."""
    for key, cap in HELPER_CAPABILITIES.items():
        for prefix in cap["prefixes"]:
            if data.startswith(prefix):
                return key
    return ""


def _helper_allowed(user_id: int) -> set:
    """The capabilities the owner granted this helper."""
    perms = db.data.get("helper_perms")
    if not isinstance(perms, dict):
        return set()
    granted = perms.get(str(user_id))
    if not isinstance(granted, list):
        return set()
    return {str(p) for p in granted
            if str(p) in HELPER_CAPABILITIES
            and str(p) not in HELPER_NEVER_GRANTABLE}


def _helper_denied(user_id: int, data: str) -> bool:
    """True when a Helper Admin must be refused this callback.

    The owner's per-helper grant wins: if the web panel says this helper
    may handle "deposits", the callback is allowed even when the shipped
    default forbids it.
    """
    if not is_helper(user_id):
        return False
    cap = _helper_capability(data)
    if cap and cap in _helper_allowed(user_id):
        return False
    if data in HELPER_FORBIDDEN_EXACT:
        return True
    return data.startswith(HELPER_FORBIDDEN_PREFIXES)


# Callbacks this panel owns — everything else belongs to the user panel
ADMIN_CALLBACK_PREFIXES = (
    "ad:", "dp:", "dn:", "ds:", "du:", "dfa:", "ov:", "oa:", "or:", "orx:", "pm:", "ps:", "pr:", "pd:",
    "ct:", "cd:", "cacat:", "cacatnew", "cadd", "sc:", "k:", "au:", "ub:", "st:", "stm",
    "bc:", "noop", "ptm:", "pmd:", "pmn", "pmtype:", "ba:", "wk:", "wskip", "clr:",
    "dtm:", "pen:", "addadm", "rmadm:", "db:", "icn:", "fjm:", "biz:",
    "admu:", "ref:", "oa:", "or:",
    "pcrc:",   # 💱 per-method currency flip (BDT ↔ USD)
    "ap:", "addhlp", "rmhlp:",
    # 🧿 Proxy Manager + ☁️ Auto Backup
    "px:", "bk",
    # 🔘 Button Editor — "be", "be:<key>", "be:<page>", "bereset[:yes]"
    "be",
    # 📢 New-product broadcast confirmation
    "ad:bc_new_prod:", "ad:bc_skip:",
    # 🎯 Emoji to Code finder
    "emoji2code",
)

# Exact callback names that live in the USER panel even though their
# prefix is admin-owned. Used to keep them out of the admin router.
USER_PANEL_CALLBACKS = ("ref:copy",)


def _admin_cb_btn_key(data: str) -> str:
    """Map an admin callback string to its Visual Keyboard Layout Builder key."""
    d = str(data or "")
    if d.startswith("ad:orders"):
        return "orders"
    if d.startswith("ad:deposits"):
        return "deposits"
    if d.startswith("ad:cats"):
        return "cats_head"
    if d.startswith("ad:products"):
        return "prod_head"
    if d.startswith("ad:users"):
        return "users"
    if d == "ad:top":
        return "top"
    if d.startswith("ad:broadcast"):
        return "broadcast"
    if d == "ad:settings":
        return "settings"
    if d == "be" or d.startswith(("be:", "bel:", "bec:", "beset:")):
        return "btnedit"
    if d == "emoji2code":
        return "emoji2code"
    if d == "ad:stats":
        return "stats"
    if d == "ad:reload":
        return "reload"
    if d == "ad:set:bot":
        return "a_bot"
    if d == "ad:set:admins":
        return "a_admins"
    if d == "ad:sections" or d.startswith("ad:sec:"):
        return "a_sections"
    if d == "ad:set:pay":
        return "a_pay"
    if d == "ad:set:business" or d.startswith("biz:"):
        return "biz_head"
    if d == "ad:set:db":
        return "a_db"
    if d == "ad:set:premium" or d.startswith("icn:"):
        return "a_premium"
    if d == "ad:set:maint" or d == "stm":
        return "a_maint"
    if d == "st:bot_token:bot":
        return "bc_token"
    if d == "st:bot_name:bot":
        return "bc_name"
    if d == "st:welcome:bot":
        return "bc_welcome"
    if d == "st:history_channel:bot":
        return "a_history"
    if d == "st:admin_username:bot":
        return "bc_admin_username"
    if d.startswith("fjm:"):
        return "a_forcejoin"
    if d == "db:stats":
        return "db_stats"
    if d == "db:export":
        return "db_export"
    if d == "db:import":
        return "db_import"
    if d == "bk" or d.startswith("bk:"):
        return "db_backup"
    if d == "ad:set:db:mysql":
        return "db_mysql"
    if d == "db:clrorders":
        return "db_clrorders"
    if d == "db:clrusers":
        return "db_clrusers"
    if d == "db:factory":
        return "db_factory"
    return ""


async def handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Single entry point for every admin inline button."""
    db.reload()
    data = update.callback_query.data or ""

    # "ref:copy" shares the "ref:" prefix but belongs to the USER panel.
    if data in USER_PANEL_CALLBACKS:
        return  # user-panel territory

    if not data.startswith(ADMIN_CALLBACK_PREFIXES):
        # Not an admin callback — acknowledge it silently and let group=2 handle it.
        # Do NOT answer here as the user panel will answer it properly.
        return  # user-panel territory

    if data == "noop":
        return await safe_answer(update)

    # ---------------------------------------------------------------
    # Authorization FIRST. The broadcast confirm/cancel used to run above
    # this check, so the single most destructive action in the bot (mass
    # DM to every user) could fire without the tapper ever being checked.
    if not is_admin_full(update.effective_user.id):
        return await safe_answer(update, "⛔️ Admins only.", alert=True)

    if _helper_denied(update.effective_user.id, update.callback_query.data or ""):
        return await safe_answer(
            update, "🔒 This Helper Admin has no permission for that.", alert=True)

    if not mark_handled(update):
        return await safe_answer(update, "↩️ Already processed.")

    # Block services whose button was deleted/hidden in the Visual Layout Builder.
    # ad:home, ad:close, and ad:cancel:* always remain open so admins can never get stuck.
    if data not in ("ad:home", "ad:close") and not data.startswith("ad:cancel:"):
        try:
            from keyboards import is_button_disabled as _kb_disabled
            _adm_key = _admin_cb_btn_key(data)
            if _adm_key and _kb_disabled(_adm_key):
                return await safe_answer(
                    update,
                    "⛔️ This admin button/service is disabled in Button Layout Builder.",
                    alert=True,
                )
        except Exception:
            pass

    # ---------------------------------------------------------------
    # 📢 New-product broadcast confirmation (TG Admin)
    # ---------------------------------------------------------------
    # It sits BELOW the authorization block on purpose: this is a mass DM
    # to every customer, so a Helper Admin must never reach it.
    if data.startswith("ad:bc_new_prod:") or data.startswith("ad:bc_skip:"):
        prod_id_str = data.split(":")[-1]
        try:
            prod_id = int(prod_id_str)
        except ValueError:
            return await safe_answer(update, "⚠️ Invalid product.", alert=True)

        if data.startswith("ad:bc_skip:"):
            await safe_edit(
                update,
                "⏭ *ব্রডকাস্ট স্কিপ করা হয়েছে।*\n"
                "প্রোডাক্টটি সেভ হয়েছে — ব্রডকাস্ট হয়নি।",
                reply_markup=InlineKeyboardMarkup([
                    [ib("➕ আরেকটা প্রোডাক্ট যোগ করুন", G, ICON["plus"],
                        callback_data="ad:addprod")],
                    [ib("🏠 অ্যাডমিন হোম", B, ICON["back"],
                        callback_data="ad:home")],
                ]),
            )
            await safe_answer(update, "⏭ Skipped.")
            return

        product = db.product(prod_id)
        if not product:
            return await safe_answer(update, "⚠️ Product not found.", alert=True)
        try:
            context._bc_admin = update.effective_user.id
            await announce_new_product(context, product, added=0)
        except Exception as exc:
            log.error("new-product broadcast failed: %s", exc)
            await safe_answer(update, "⚠️ Broadcast failed — check logs.", alert=True)
            return
        await safe_edit(
            update,
            "📢 *ব্রডকাস্ট কিউ হয়েছে!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📦 {esc(product.get('name', ''))}\n"
            "⏳ বট ১ মিনিটের মধ্যে সব ইউজারকে মেসেজ পাঠাবে।",
            reply_markup=InlineKeyboardMarkup([
                [ib("➕ আরেকটা প্রোডাক্ট যোগ করুন", G, ICON["plus"],
                    callback_data="ad:addprod")],
                [ib("🏠 অ্যাডমিন হোম", B, ICON["back"],
                    callback_data="ad:home")],
            ]),
        )
        await safe_answer(update, "✅ Broadcast queued!")
        return

    if data == "bc:no":
        context.user_data.pop("adm", None)
        return await safe_edit(update, "⛔️ The broadcast was cancelled.", reply_markup=back_home())

    if data == "bc:photo":
        flow = context.user_data.get("adm") or {}
        flow["step"] = "broadcast_photo"
        context.user_data["adm"] = flow
        return await safe_send(
            update.effective_chat.id,
            "🖼 Send one *picture* for the broadcast.\n"
            "(not text — send the picture directly)",
            reply_markup=admin_cancel_kb("home"))

    if data == "bc:btn":
        flow = context.user_data.get("adm") or {}
        flow["step"] = "broadcast_btn"
        context.user_data["adm"] = flow
        return await safe_send(
            update.effective_chat.id,
            "🔘 *Add a link button*\n\n"
            "Format: `Button name | https://example.com`\n"
            "Example: `🛒 Buy now | https://t.me/yourshop`\n\n"
            "Add one button after the other if you need several.",
            reply_markup=admin_cancel_kb("home"))

    if data == "bc:send" or data == "bc:yes":
        return await _do_broadcast(update, context)

    if data == "bc:prog":
        return await broadcast_progress(update, context)

    if data == "bc:retry":
        return await broadcast_retry_failed(update, context)

    if data == "stm":
        s = db.settings
        s["maintenance"] = not s.get("maintenance")
        await db.save()
        await safe_answer(update, "🔄 Maintenance toggled.")
        return await open_admin_panel(update, context)

    return await on_admin_callback(update, context)


def _broadcast_confirm_card(flow: dict):
    """Build the confirm screen + keyboard for a broadcast in progress."""
    text = flow.get("text", "")
    photo = flow.get("photo", "")
    buttons = flow.get("buttons") or []

    lines = ["📢 *Broadcast preview*\n━━━━━━━━━━━━━━━━━━", text or "_(empty)_"]
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"🖼 Photo: {'✅ attached' if photo else '❌ none'}")
    if buttons:
        for b in buttons:
            lines.append(f"🔘 {b.get('label')} → `{b.get('url')}`")
    else:
        lines.append("🔘 Button: ❌ none (the default shop button will be sent)")
    lines.append("\nSend it to every user?")

    keys = [
        [ib("✅ Send Now", G, ICON["ok"], callback_data="bc:send")],
        [ib("🖼 Add a photo", B, ICON["note"], callback_data="bc:photo")],
        [ib("🔘 Add a link button", B, ICON["rocket"], callback_data="bc:btn")],
        [ib("❌ Cancel", R, ICON["no"], callback_data="bc:no")],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(keys)


async def on_admin_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Capture the broadcast's photo when the admin sends one."""
    if not is_admin_full(update.effective_user.id):
        return
    flow = context.user_data.get("adm") or {}
    if flow.get("step") == "manual_deliver":
        order_id = flow.get("order_id")
        order = db.order(order_id)
        if not order:
            context.user_data.pop("adm", None)
            await safe_send(update.effective_chat.id, "⚠️ Order not found.")
            return
        context.user_data.pop("adm", None)
        photos = getattr(update.message, "photo", None) or []
        doc = getattr(update.message, "document", None)
        caption = (update.message.caption or "").strip()
        delivered_desc = caption or "Delivered via attached media/file"
        order["delivered"] = [delivered_desc]
        order["delivery_content"] = delivered_desc
        if not order.get("kind"):
            _prod = db.product(order.get("product_id") or 0) or {}
            order["kind"] = _prod.get("kind", "generic")

        reply_kb = InlineKeyboardMarkup([
            [ib("🛒 Buy More", G, ICON["rocket"], callback_data="menu:buy")],
            [ib("🧾 History", B, ICON["note"], callback_data="menu:orders")],
        ])
        note = T.delivered_note(order["invoice"])
        full_cap = (f"{note}\n\n{caption}") if caption else note

        if photos:
            file_id = photos[-1].file_id
            order["photo_file_id"] = file_id
            await safe_send_photo(context.bot, order["user_id"], file_id, caption=full_cap, reply_markup=reply_kb)
        elif doc:
            file_id = doc.file_id
            order["doc_file_id"] = file_id
            try:
                from utils import premiumize as _prem
                _cap, _pm2 = _prem(full_cap, "Markdown")
                await context.bot.send_document(
                    order["user_id"], file_id, caption=_cap,
                    parse_mode=_pm2 or "Markdown", reply_markup=reply_kb)
            except Exception:
                await safe_send(context.bot, order["user_id"], full_cap, reply_markup=reply_kb)

        await db.set_order_status(order_id, "delivered", admin_id=update.effective_user.id)
        record = db.user(order["user_id"])
        if record:
            record["total_orders"] = record.get("total_orders", 0) + 1
            record["total_spent"] = round(record.get("total_spent", 0) + order.get("total", 0), 2)
        await db.save()
        await safe_send(
            update.effective_chat.id,
            f"✅ *Manual Delivery finished!*\n"
            f"🧾 Invoice: `{order['invoice']}`\n"
            f"👤 User: `{order['user_id']}`",
            reply_markup=back_home(),
        )
        await post_history(context, order)
        return

    if flow.get("step") != "broadcast_photo":
        return
    photos = getattr(update.message, "photo", None) or []
    file_id = photos[-1].file_id if photos else ""
    if not file_id:
        doc = getattr(update.message, "document", None)
        if doc is not None and str(getattr(doc, "mime_type", "")).startswith("image/"):
            file_id = doc.file_id
    if not file_id:
        flow["step"] = "broadcast_confirm"
        context.user_data["adm"] = flow
        body, kb = _broadcast_confirm_card(flow)
        return await safe_send(update.effective_chat.id,
                               "⚠️ That is not a picture. Send a *picture*:", reply_markup=kb)

    flow["photo"] = file_id
    flow["step"] = "broadcast_confirm"
    context.user_data["adm"] = flow
    body, kb = _broadcast_confirm_card(flow)
    await safe_send(update.effective_chat.id, f"✅ The picture was added.\n\n{body}",
                    reply_markup=kb)


async def _do_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Queue the admin's own broadcast text to every user.

    Also runs in the background now — the old inline loop froze the whole
    bot for the entire duration and dropped everyone past Telegram's
    rate limit with no retry.
    """
    flow = context.user_data.pop("adm", {}) or {}
    message = flow.get("text", "")
    if not message:
        return await safe_edit(update, "⚠️ No message was found.",
                               reply_markup=back_home())

    kb = InlineKeyboardMarkup([
        [ib("🛒 Buy Now", G, ICON["rocket"], callback_data="menu:buy")],
    ])
    kb = broadcast_kb({"buttons": flow.get("buttons") or [],
                       "kind": "manual"}) or kb
    row = await db.start_broadcast(message, kind="manual",
                                  admin_id=update.effective_user.id,
                                  photo=flow.get("photo", ""),
                                  buttons=flow.get("buttons") or [])
    start_broadcast(context, row, kb)
    return await safe_edit(
        update,
        f"📢 *Broadcast started!*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Total users: *{len(row['targets'])}*\n\n"
        "⏳ The bot keeps working normally. Press the button to see the progress.",
        reply_markup=broadcast_progress_kb(row),
    )


async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume the message if an admin wizard is waiting."""
    if not is_admin_full(update.effective_user.id):
        return False
    return await on_admin_text(update, context)


def register(app) -> None:
    import re
    from telegram.ext import CallbackQueryHandler, MessageHandler
    from telegram.ext import filters

    # Generated from ADMIN_CALLBACK_PREFIXES so the two can never drift apart.
    # "ref:copy" shares the "ref:" prefix but belongs to the USER panel,
    # so it is excluded with a negative lookahead.
    _alt = "|".join(re.escape(p) for p in sorted(ADMIN_CALLBACK_PREFIXES,
                                                 key=len, reverse=True))
    _neg = "".join(re.escape(c) for c in USER_PANEL_CALLBACKS)
    _ADMIN_PATTERN = re.compile(rf"^(?!(?:{_neg})$)(?:{_alt})")

    app.add_handler(CallbackQueryHandler(handle_admin_callback, pattern=_ADMIN_PATTERN), group=0)

    # DB Import used to be a dead end: the button set adm.step="import_db"
    # but NOTHING ever read the uploaded file, so the admin stayed stuck in
    # that step forever. This handler closes the loop.
    app.add_handler(
        MessageHandler(filters.Document.ALL & filters.ChatType.PRIVATE,
                       on_db_document),
        group=1,
    )
    log.info("Admin panel loaded (%d prefixes)", len(ADMIN_CALLBACK_PREFIXES))
