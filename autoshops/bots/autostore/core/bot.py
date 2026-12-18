#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot  —  MAIN ENTRY POINT
  Premium digital shop bot with a powerful admin panel.
  Run:  python bot.py
=========================================================
"""

from __future__ import annotations
import asyncio
import os
import re
import sys

# Put core/, admin/ and user/ on sys.path BEFORE the first project import
# (config, storage, admin_panel …). See shared/paths.py.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
sys.path.insert(0, os.path.join(_ROOT, "shared"))
import paths  # noqa: E402,F401  (importing it is what sets the paths up)


from telegram import Update
from telegram.error import InvalidToken, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
try:
    from telegram.request import HTTPXRequest
except ImportError:
    HTTPXRequest = None

try:
    # BaseMiddleware (app.add_middleware) needs PTB >= 21.6. cPanel
    # venvs often ship an older version — so instead of crashing the
    # whole bot at import time we degrade gracefully to group -1
    # handlers (see _register_activity_tracking below).
    from telegram.ext import BaseMiddleware
except ImportError:
    BaseMiddleware = None

import admin_panel
import user_panel
from config import ADMIN_ID, BOT_TOKEN, DATA_DIR
from keyboards import menu_action
from storage import db, is_admin_full
from utils import (
    bot_username,
    clear_state,
    log,
    safe_send,
    set_bot_username,
)

import time

# Admin prefixes — used for force-join gate bypass check.
# Sourced from admin_panel so the two can never drift apart again
# (a drifted copy is what previously made the Approve button dead).
ADMIN_PREFIXES_BOT = admin_panel.ADMIN_CALLBACK_PREFIXES

# Per-user processing lock: prevents concurrent updates from sending
# double messages or running duplicate flows. Entries expire after 30 s
# so a crashed/update-stuck user is never blocked forever.
_USER_LOCKS: dict[int, float] = {}


def _clean_expired_user_locks() -> None:
    now_t = time.time()
    expired = [uid for uid, ts in _USER_LOCKS.items() if now_t - ts > 30]
    for uid in expired:
        _USER_LOCKS.pop(uid, None)


async def check_force_join(user_id: int, bot) -> list:
    """Returns FORCE channels the user has NOT joined. Empty = all joined."""
    channels = db.settings.get("force_join_channels", [])
    not_joined = []
    for ch in channels:
        username = str(ch.get("username") or "").strip().lstrip("@")
        # An unresolvable username made get_chat_member() throw, and the
        # old code treated every exception as "not joined" — so one typo
        # locked every single user out of the bot permanently.
        if not username or not re.fullmatch(r"[A-Za-z0-9_]{5,}", username):
            log.error("force-join entry %r is not a valid @username - skipped", ch)
            continue
        try:
            member = await bot.get_chat_member(f"@{username}", user_id)
            if member.status in ("left", "kicked", "banned", "restricted"):
                not_joined.append(ch)
        except TelegramError as exc:
            log.warning("force-join check failed for @%s: %s", username, exc)
            continue  # unverifiable -> do NOT block the user
    return not_joined


def _fj_join_row(ch: dict):
    """The join button of one force-join entry.

    It wears the entry's OWN name and opens the entry's OWN link, and a
    group gets the people icon while a channel gets the megaphone.
    """
    from keyboards import ib, ICON, B
    username = str((ch or {}).get("username") or "").strip().lstrip("@")
    label = str((ch or {}).get("label") or f"Join @{username}" or "Join Channel")
    url = str((ch or {}).get("url") or (f"https://t.me/{username}" if username else ""))
    if not url:
        return None
    kind = str((ch or {}).get("kind") or "channel").lower()
    face = "👥" if kind == "group" else "📢"
    icon = ICON["people"] if kind == "group" else ICON["mega"]
    return [ib(f"{face} {label}", B, icon, url=url)]


def force_join_message(not_joined: list):
    from telegram import InlineKeyboardMarkup
    from keyboards import ib, ICON, G
    text = (
        "⚠️ *You must join our channels to use the bot!*\n\n"
        "Join the channels below then press ✅ Verify:"
    )
    buttons = []
    for ch in not_joined:
        row = _fj_join_row(ch)
        if row:
            buttons.append(row)
    # A private invite link (mode="promo") can never be verified by
    # get_chat_member, so it never blocks — but the join button is
    # still shown alongside the mandatory channels so the customer
    # sees all the places they should join at once.
    promo_channels = [
        c for c in db.settings.get("force_join_channels", [])
        if isinstance(c, dict) and str(c.get("mode", "")).lower() == "promo"
    ]
    for ch in promo_channels:
        # skip if already in the not_joined list (avoid duplicate buttons)
        if any(str((n or {}).get("username") or "").strip().lstrip("@").lower()
               == str((ch or {}).get("username") or "").strip().lstrip("@").lower()
               for n in (not_joined or [])):
            continue
        row = _fj_join_row(ch)
        if row:
            buttons.append(row)
    buttons.append([ib("✅ Verify", G, ICON["ok"], callback_data="fj:verify")])
    return text, InlineKeyboardMarkup(buttons)



# ===============================================================
#  APP LIFECYCLE
# ===============================================================
async def post_init(application: Application) -> None:
    commands = [
        ("start", "🏬 Open Shop"),
        ("balance", "💰 Check Balance"),
        ("history", "🧾 History"),
        ("help", "ℹ️ Help"),
        ("cancel", "🚫 Cancel unfinished"),
    ]
    # Resolve the REAL @username once at startup. Referral links are
    # built from it, so a wrong/hardcoded name breaks every invite link.
    username = await bot_username(application)
    set_bot_username(username)
    # Ensure safe_send always uses the live, authenticated Application bot
    import utils
    utils._bot_instance = application.bot
    try:
        await db.set_setting("bot_username", username)
    except Exception:  # pragma: no cover
        pass

    try:
        await application.bot.set_my_commands(commands)
    except Exception as exc:  # pragma: no cover
        log.warning("could not set commands: %s", exc)

    await _sync_menu_button(application.bot, force=True)

    stats = db.stats()
    log.info("=" * 52)
    log.info("  @%s  -  started [OK]", username)
    log.info("  admin      : %s", ADMIN_ID)
    log.info("  users      : %s", stats["users"])
    log.info("  products   : %s  (stock %s)", stats["products"], stats["stock"])
    log.info("  history    : %s", db.setting("history_channel"))
    log.info("=" * 52)
    await safe_send(
        application.bot, ADMIN_ID,
        "🚀 *বট চালু হয়েছে!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 ইউজারনেম: @{username}\n"
        "🛠️ প্যানেল খুলতে `/admin` লিখুন।",
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Global error handler — log the exception and notify the user once.

    The handler fires for EVERY unhandled exception across ALL handlers.
    To prevent multiple "Something went wrong" messages we track a
    per-update flag: the first handler that crashes sets it, later ones
    see the flag and stay silent.
    """
    err = context.error
    # Log the full traceback with the update_id for easy grepping.
    upd_id = getattr(update, "update_id", "?") if update else "?"
    log.exception("unhandled error (update_id=%s)", upd_id, exc_info=err)

    # Only send ONE error message per Telegram update — without this,
    # three handlers crashing on the same update sent three separate
    # "Something went wrong" messages to the user.
    if update and isinstance(update, Update):
        chat = getattr(update, "effective_chat", None)
        if chat is None:
            return
        # Use application.chat_data to mark which update already got
        # the error notice.  Falls back to always-send if unavailable.
        already_notified = False
        try:
            cd = context.application.chat_data.get(chat.id) or {}
            already_notified = cd.get("_last_err_upd") == upd_id
            if not already_notified and upd_id != "?":
                context.application.chat_data.setdefault(chat.id, {})
                context.application.chat_data[chat.id]["_last_err_upd"] = upd_id
        except Exception:
            pass

        if already_notified:
            return

        try:
            await safe_send(
                chat.id,
                "⚠️ Something went wrong. Please try again in a little while.",
            )
        except Exception:
            pass


# ===============================================================
#  CANCEL (typed as a safety net)
# ===============================================================
# The cancel button is INLINE, on the screens where the bot is waiting for
# input — the reply keyboard stays a pure navigation bar. Typing "cancel"
# also works, but ONLY while something is actually half-finished: otherwise
# it would eat a legit answer (a TrxID, a new category name, ...) and print
# a pointless "nothing was pending" message.
CANCEL_TEXTS = {
    "🚫 cancel", "❌ cancel", "✖️ cancel", "cancel",
    "🚫 বাতিল", "❌ বাতিল", "cancel করুন", "/cancel",
}

# Every state key either panel may leave behind while waiting for text.
ALL_STATES = (
    "adm", "await_qty", "await_bqty", "await_trx", "await_otp",
    "await_promo_code", "await_proxy_check", "await_country_proxy",
    "await_country_code",
)


def has_pending_state(context: ContextTypes.DEFAULT_TYPE) -> bool:
    return any(context.user_data.get(key) for key in ALL_STATES)


async def handle_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Drop every pending state and return the user to a sane screen."""
    # Blocked accounts only ever get the block notice — even /cancel.
    if await user_panel.block_gate(update, context):
        return
    chat = update.effective_chat.id
    was_admin = context.user_data.pop("adm", None) is not None
    was_flow = [k for k in ALL_STATES[1:] if context.user_data.pop(k, None) is not None]
    clear_state(context, *ALL_STATES)

    if was_admin:
        from admin_panel import open_admin_panel
        await safe_send(
            chat,
            "🚫 *Cancelled*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "The unfinished admin task was cancelled. Nothing was saved.",
        )
        return await open_admin_panel(update, context)

    if was_flow:
        await safe_send(
            chat,
            "🚫 *Cancelled*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "The unfinished task was cancelled — nothing was saved.\n"
            "👇 Use the menu below to start again:",
        )
    else:
        await safe_send(chat, "ℹ️ There was no unfinished task. Pick an option from the menu below 👇")

    return await user_panel.render_main(update, context)


# ===============================================================
#  TEXT ROUTER  (admin wizard first, then user menu)
# ===============================================================
async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route every private text message: admin wizard first, then user menu."""
    user = update.effective_user
    uid = user.id
    _clean_expired_user_locks()
    if uid in _USER_LOCKS:
        return  # already processing — prevents double messages
    _USER_LOCKS[uid] = time.time()
    try:
        text = (update.message.text or "").strip()

        # BLOCKED-USER GATE (owner's rule): every message from a blocked
        # account answers "you are blocked — talk to Support", and ONLY
        # the Support route is let through. Checked FIRST so a blocked
        # user can never reach the menu, a wizard or force-join.
        if await user_panel.block_gate(update, context,
                                       menu_action(text) or ""):
            return

        # Typed cancel: honoured ONLY while a wizard / flow is actually open,
        # so a TrxID or a category name that happens to read "cancel" is never
        # swallowed, and a stray word never triggers a pointless message.
        if text.lower() in CANCEL_TEXTS and has_pending_state(context):
            if db.setting("maintenance") and not is_admin_full(user.id):
                await safe_send(update.effective_chat.id, db.setting("maintenance_text"))
                return
            return await handle_cancel(update, context)

        if db.setting("maintenance") and not is_admin_full(user.id):
            await safe_send(update.effective_chat.id, db.setting("maintenance_text"))
            return

        # Force-join gate (not for admins) — BEFORE the menu shortcut. It used
        # to sit below it, so a customer who had not joined could simply tap
        # "Deposit" and walk straight past the join screen.
        if not is_admin_full(user.id):
            not_joined = await check_force_join(user.id, context.bot)
            if not_joined:
                text, markup = force_join_message(not_joined)
                await safe_send(update.effective_chat.id, text, reply_markup=markup)
                return

        # Fresh navigation wins over any stuck wizard: tapping a persistent
        # menu button means "abandon what I was doing and go here". Without
        # this, one open wizard (e.g. DB Import waiting for a file) swallows
        # every later button — Buy / Business / Deposit / Profile all look dead.
        # The menu face AND name are owner-editable, so the label (emoji
        # stripped) decides — a changed face must never leave a dead button.
        if menu_action(text):
            for _key in ALL_STATES:
                context.user_data.pop(_key, None)
            # Skip the admin wizard entirely and go straight to the menu.
            return await user_panel.on_text(update, context)

        if await admin_panel.handle_admin_text(update, context):
            return
        await user_panel.on_text(update, context)
    finally:
        _USER_LOCKS.pop(uid, None)


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Maintenance gate and force-join gate for user-side buttons."""
    user = update.effective_user
    uid = user.id
    _clean_expired_user_locks()
    if uid in _USER_LOCKS:
        try:
            await update.callback_query.answer()
        except Exception:
            pass
        return
    _USER_LOCKS[uid] = time.time()
    try:
        data = update.callback_query.data or ""

        # BLOCKED-USER GATE (owner's rule): every button a blocked account
        # presses answers "you are blocked — talk to Support"; ONLY the
        # Support screen (menu:support / sup:*) still opens. First gate of
        # all — before maintenance and force-join — so the blocked user
        # always learns WHY nothing else reacts.
        if await user_panel.block_gate(update, context, data):
            return

        # Maintenance mode used to `return` without answering, so the button
        # spun for ~60s and then showed "query is too old" — reading as a
        # broken button instead of a busy shop.
        if db.setting("maintenance") and not is_admin_full(user.id):
            if not data.startswith("menu:"):
                try:
                    await update.callback_query.answer(
                        "🛠️ Maintenance — please try again in a little while.", show_alert=True
                    )
                except Exception:
                    pass
                return

        # Force-join gate — fj:verify itself and real admin callbacks bypass.
        # "ref:copy" shares the admin "ref:" prefix but is a USER action, so it
        # must stay GATED (a non-joined user must not copy/share referral links).
        if data == "fj:verify":
            pass  # never gate the verify button itself
        elif data in admin_panel.USER_PANEL_CALLBACKS:
            # Known user callbacks that collide with an admin prefix -> gate them.
            if not is_admin_full(user.id):
                not_joined = await check_force_join(user.id, context.bot)
                if not_joined:
                    text, markup = force_join_message(not_joined)
                    try:
                        await update.callback_query.answer()
                    except Exception:
                        pass
                    await safe_send(update.effective_chat.id, text, reply_markup=markup)
                    return
        elif (not is_admin_full(user.id)
                and not data.startswith(ADMIN_PREFIXES_BOT)):
            not_joined = await check_force_join(user.id, context.bot)
            if not_joined:
                text, markup = force_join_message(not_joined)
                try:
                    await update.callback_query.answer()
                except Exception:
                    pass
                await safe_send(update.effective_chat.id, text, reply_markup=markup)
                return

        # Tapping a main-menu inline button abandons any half-open wizard
        # (admin import waiting for a file, deposit waiting for TrxID, …).
        if data.startswith("menu:"):
            for _key in ALL_STATES:
                context.user_data.pop(_key, None)

        await user_panel.on_callback(update, context)
    finally:
        _USER_LOCKS.pop(uid, None)


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await user_panel.block_gate(update, context):
        return
    record = db.user(update.effective_user.id)
    await safe_send(
        update.effective_chat.id,
        f"💰 Your balance: *{record['balance']:.2f} {db.currency}*",
    )


async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import texts as T
    from keyboards import home_kb, order_history_kb

    if await user_panel.block_gate(update, context):
        return
    rows = db.user_orders(update.effective_user.id, limit=20)
    await safe_send(
        update.effective_chat.id,
        T.order_history(rows, db.currency),
        # no orders yet -> still offer a way back instead of a dead screen
        reply_markup=order_history_kb(rows) if rows else home_kb(),
        parse_mode="HTML",
    )


async def cmd_server(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """`/server` — machine size, live usage and the package (admins only).

    The same numbers the web panel shows on its Bot Server page, so an
    admin can check the box from Telegram. Ordinary users get a short
    polite answer instead of the host's internals.
    """
    uid = update.effective_user.id
    if not is_admin_full(uid):
        await safe_send(update.effective_chat.id,
                        "⛔️ Admins only.")
        return
    try:
        import server_stats
        text = server_stats.report_text()
    except Exception as exc:
        text = (f"⚠️ Could not read the server status right now.\n"
                f"<code>{exc}</code>")
    await safe_send(update.effective_chat.id, text, parse_mode="HTML")


# ===============================================================
#  BUILD + RUN
# ===============================================================
# ===============================================================
#  ACTIVITY TRACKING
# ===============================================================
async def _track_any_update(update, context) -> None:
    """Stamp ``last_active`` on every private message and button tap.

    Feeds the admin dashboard's Active / Inactive split and the daily-active
    chart. Two details matter:

    * Only private chats count — a user in a public group is not a shopper.
    * ``touch_user`` writes at most once an hour per user, so a chatter
      cannot turn every message into a full database rewrite (which would
      fight the admin panel for the same file).

    It must never break message handling, so every failure is swallowed and
    the update always continues down the chain.
    """
    try:
        chat = getattr(update, "effective_chat", None)
        user = getattr(update, "effective_user", None)
        if chat is None or user is None:
            return
        if getattr(chat, "type", "") != "private":
            return
        if getattr(user, "is_bot", False):
            return
        db.reload()
        await db.touch_user(user.id)
    except Exception as exc:                      # never block the bot
        log.warning("activity tracking failed: %s", exc)


if BaseMiddleware is not None:

    class TrackActivity(BaseMiddleware):
        """Thin middleware wrapper around _track_any_update (PTB >= 21.6)."""

        async def __call__(self, update, context):
            await _track_any_update(update, context)


def _register_activity_tracking(app: Application) -> None:
    if BaseMiddleware is not None:
        app.add_middleware(TrackActivity())
        return

    # PTB < 21.6 fallback: group -1 handlers run BEFORE everything else
    # and — unless they raise ApplicationHandlerStop — never block the
    # real handlers in the default handler groups.
    app.add_handler(MessageHandler(filters.ALL, _track_any_update), group=-1)
    app.add_handler(CallbackQueryHandler(_track_any_update), group=-1)


def build_app() -> Application:
    builder = Application.builder().token(BOT_TOKEN).post_init(post_init)
    if HTTPXRequest is not None:
        req = HTTPXRequest(
            connection_pool_size=32,
            connect_timeout=20.0,
            read_timeout=35.0,
            write_timeout=35.0,
            pool_timeout=15.0,
        )
        poll_req = HTTPXRequest(
            connection_pool_size=8,
            connect_timeout=20.0,
            read_timeout=45.0,
            write_timeout=35.0,
            pool_timeout=15.0,
        )
        builder = builder.request(req).get_updates_request(poll_req)
    app = builder.build()
    _register_activity_tracking(app)

    # ---- commands ----
    app.add_handler(CommandHandler("start", user_panel.cmd_start))
    app.add_handler(CommandHandler("admin", admin_panel.cmd_admin))
    app.add_handler(CommandHandler("cancel", handle_cancel))
    # These two handlers existed but were never registered, so /balance and
    # /orders simply did not exist for anyone.
    app.add_handler(CommandHandler("store", user_panel.cmd_store))
    app.add_handler(CommandHandler("app", user_panel.cmd_store))
    app.add_handler(CommandHandler("miniapp", user_panel.cmd_store))
    app.add_handler(CommandHandler("balance", cmd_balance))
    # /orders kept as alias — the single History screen lives at /history.
    app.add_handler(CommandHandler("history", cmd_orders))
    app.add_handler(CommandHandler("orders", cmd_orders))
    app.add_handler(CommandHandler("help", user_panel.cmd_help))
    # /server — admins check the machine (CPU/RAM/storage) and their
    # package straight from Telegram. Ordinary users get a polite reply.
    app.add_handler(CommandHandler("server", cmd_server))

    # ---- inline buttons ----
    # Admin callbacks (group=0) only fire for admin-prefixed data.
    # User callbacks (group=1) receive everything else.
    admin_panel.register(app)    # group 0 : admin callbacks (filtered by prefix)
    app.add_handler(CallbackQueryHandler(callback_router), group=1)  # user callbacks

    # ---- free text ----
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, text_router),
        group=2,
    )

    # ---- photos & image documents ----
    app.add_handler(
        MessageHandler(
            (filters.PHOTO | filters.Document.IMAGE) & filters.ChatType.PRIVATE,
            user_panel.on_media,
        ),
        group=2,
    )
    # ---- text documents (.txt/.csv/.json) — the admin DB import sends a
    # .json outside the wizard, and on_media is the only handler that
    # routes documents (photos use the handler above).
    app.add_handler(
        MessageHandler(
            filters.Document.TEXT & filters.ChatType.PRIVATE,
            user_panel.on_media,
        ),
        group=2,
    )
    # Anything else non-text (sticker / video / voice) still gets a reply
    # instead of vanishing.
    app.add_handler(
        MessageHandler(
            ~filters.TEXT & ~filters.COMMAND & ~filters.PHOTO
            & ~filters.Document.IMAGE & ~filters.Document.TEXT
            & filters.ChatType.PRIVATE,
            user_panel.on_other_media,
        ),
        group=2,
    )

    # ---- 2-minute approval reminder ----
    schedule_reminder(app)

    # ---- periodic web-panel sync (two-way live connection) ----
    schedule_db_sync(app)

    # ---- auto backup of the database into the owner's channel ----
    schedule_backup(app)

    app.add_error_handler(on_error)
    return app


def schedule_reminder(app: Application) -> None:
    """Run the 'still pending' reminder every minute.

    Uses PTB's JobQueue when available, otherwise falls back to a plain
    asyncio task so the bot works even without the [job-queue] extra.
    """
    if app.job_queue is not None:
        app.job_queue.run_repeating(
            admin_panel.reminder_loop, interval=60, first=45, name="approval-reminder"
        )
        log.info("reminder job scheduled (JobQueue)")
        return

    async def _runner() -> None:

        while True:
            # Reduced from 60s → 10s so a web-queued broadcast is picked
            # up almost immediately by the bot as well (belt-and-suspenders
            # alongside the web's own immediate sender).
            await asyncio.sleep(10)
            try:
                await admin_panel.reminder_loop(app)
            except Exception as exc:  # pragma: no cover
                log.error("reminder loop error: %s", exc)

    # CHAIN onto the existing post_init — assigning over it used to drop
    # the real post_init (set_my_commands + bot_username resolution), so on
    # an install without APScheduler the command menu never appeared and
    # utils._bot_username_cache stayed "", breaking every referral link.
    previous = getattr(app, "post_init", None)

    async def _start(application: Application) -> None:
        if previous is not None:
            await previous(application)
        application.create_task(_runner())

    app.post_init = _start
    log.info("reminder job scheduled (asyncio fallback)")


# Owner's 1-week retention: last time _db_sync_tick purged old rows.
_last_retention = 0.0
_last_menu_btn_url = ""


async def _sync_menu_button(bot, force: bool = False) -> None:
    """Keep Telegram's persistent MenuButtonWebApp aligned with resolve_store_url()."""
    global _last_menu_btn_url
    if bot is None:
        return
    try:
        from telegram import MenuButtonWebApp, WebAppInfo
        from keyboards import resolve_store_url

        s_url = resolve_store_url()
        if not s_url or not s_url.startswith("https://"):
            return
        if not force and s_url == _last_menu_btn_url:
            return
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="🛒 Open Store", web_app=WebAppInfo(url=s_url)
            )
        )
        _last_menu_btn_url = s_url
        log.info("  menu_btn   : %s", s_url)
    except Exception as exc:  # pragma: no cover
        log.warning("could not set chat menu button: %s", exc)


async def _db_sync_tick(context) -> None:
    """Pull the web panel's writes into this process (one-way sync, bot-side).

    The bot and the web admin panel each run as their own process over ONE
    database.json. Without this loop a web-saved top-up, a new product, an
    edited setting — or a deposit the owner approved in the browser — would
    stay invisible to the bot until it restarted.

    Must be ``async``: PTB v21's JobQueue awaits every callback, so a sync
    function here crashed every minute with "object NoneType can't be used
    in 'await' expression".

    Skipped while the auto-delivery lock is busy so a purchase can never be
    disturbed mid-reservation.
    """
    from storage import auto_delivery_lock, db
    import utils as _utils
    bot_obj = getattr(context, "bot", None) or getattr(_utils, "_bot_instance", None)
    if auto_delivery_lock().locked():
        return   # a buyer is mid-reservation — try again next cycle
    try:
        db.reload()
    except Exception as exc:
        log.error("db sync reload failed: %s", exc)

    await _sync_menu_button(bot_obj)

    # Owner's 1-week retention: order/deposit rows past 7 days go.
    # Checked hourly (one list scan otherwise nothing) — and the web
    # pages purge on view too, so either side alone keeps lists clean.
    global _last_retention
    import time as _time
    if _time.time() - _last_retention >= 3600:
        _last_retention = _time.time()
        try:
            purged = await db.retention_purge()
            if purged.get("orders") or purged.get("deposits"):
                log.info("retention: removed %s order(s), %s deposit(s) older than 7 days",
                         purged["orders"], purged["deposits"])
        except Exception as exc:
            log.error("retention purge failed: %s", exc)


def schedule_db_sync(app: Application) -> None:
    """Reload the shared database every 10 seconds (was 60s).

    The web panel polls the API every 8–15s for live updates, so the bot
    must write its changes to disk fast enough that the web sees them
    without a long delay. 10s is a good balance: frequent enough to feel
    instant, infrequent enough not to hammer the disk.
    """
    interval = 10
    if app.job_queue is not None:
        app.job_queue.run_repeating(
            _db_sync_tick, interval=interval, first=interval, name="db-sync"
        )
        log.info("db sync scheduled (JobQueue, every %ss)", interval)
        return

    async def _runner() -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await _db_sync_tick(app)
            except Exception as exc:  # pragma: no cover
                log.error("db sync error: %s", exc)

    # CHAIN onto the existing post_init, same convention as
    # schedule_reminder — reassigning would drop the previous hook.
    previous = getattr(app, "post_init", None)

    async def _start(application: Application) -> None:
        if previous is not None:
            await previous(application)
        application.create_task(_runner())

    app.post_init = _start
    log.info("db sync scheduled (asyncio fallback, every %ss)", interval)


# ---------------------------------------------------------------
#  Auto backup → owner's Telegram channel/group (backups.py)
# ---------------------------------------------------------------
async def _backup_run(bot) -> None:
    """Ship database.json to the configured chat if one is due.

    Hourly tick; the actual interval comes from settings
    (backup_interval_hours). Everything is wrapped — a Telegram hiccup
    must never take the poller down — and the local zip is deleted by
    backups.run_backup itself, so nothing piles up on the disk.
    """
    import time as _time

    import backups as _bk
    from storage import db

    # Sweep any stray zip first (a crash during an old run) — cheap.
    try:
        _bk.prune_local_leftovers()
    except Exception:
        pass
    try:
        db.reload()
        cfg = _bk.backup_settings(db)
        if not cfg["enabled"] or not cfg["chat"]:
            return
        if _time.time() - cfg["last"] < cfg["interval_hours"] * 3600:
            return   # not due yet
        res = await _bk.run_backup(bot, db, cfg["chat"], cfg["keep"])
        if res.get("ok"):
            db.settings["backup_last"] = int(_time.time())
            await db.save()
            log.info("auto backup shipped (%.0f KB, pruned %s)",
                     (res.get("size") or 0) / 1024.0, res.get("pruned"))
        else:
            log.error("auto backup failed: %s", res.get("error"))
    except Exception as exc:
        log.error("backup tick error: %s", exc)


async def _backup_tick(context) -> None:
    await _backup_run(context.bot)


def schedule_backup(app: Application) -> None:
    """Check every hour whether a database backup is due (JobQueue, else asyncio)."""
    if app.job_queue is not None:
        app.job_queue.run_repeating(
            _backup_tick, interval=3600, first=300, name="auto-backup"
        )
        log.info("auto backup scheduled (JobQueue, hourly)")
        return

    async def _runner() -> None:
        while True:
            await asyncio.sleep(3600)
            try:
                await _backup_run(app.bot)
            except Exception as exc:  # pragma: no cover
                log.error("backup tick error: %s", exc)

    # CHAIN onto the existing post_init — same convention as
    # schedule_reminder / schedule_db_sync.
    previous = getattr(app, "post_init", None)

    async def _start(application: Application) -> None:
        if previous is not None:
            await previous(application)
        application.create_task(_runner())

    app.post_init = _start
    log.info("auto backup scheduled (asyncio fallback, hourly)")


def _single_instance() -> None:
    """Exit immediately if another bot process already holds the lock.

    Two instances polling the same token steal each other's updates
    (Telegram answers 409 Conflict and neither bot works properly).
    """
    import atexit
    import os
    import subprocess

    lock = os.path.join(DATA_DIR, "bot.lock")
    os.makedirs(DATA_DIR, exist_ok=True)

    def _read(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return int((fh.read() or "0").strip() or 0)
        except (OSError, ValueError):
            return 0

    # BOTH files: bot.lock is written by bot.py, bot.pid by the web
    # panel's start().  Trusting only the lock let a second instance in
    # whenever the panel had cleared it (Telegram 409 Conflict).
    pids = []
    for path in (lock, os.path.join(DATA_DIR, "bot.pid")):
        p = _read(path)
        if p and p not in pids:
            pids.append(p)

    def _alive(p: int) -> bool:
        """Is a process with this pid running?

        os.kill(pid, 0) is POSIX-only; on Windows it raises
        AttributeError, so run.bat always died here with a stack trace.
        """
        if p <= 0:
            return False
        if os.name == "nt":
            # tasklist prints a header line; compare BYTES so a console
            # codepage that Python cannot decode can never make a LIVE
            # process look dead (that let a second bot instance in).
            try:
                out = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {p}", "/NH"],
                    capture_output=True, timeout=10,
                ).stdout or b""
            except Exception:
                return False
            return str(p).encode("ascii", "ignore") in out
        try:
            os.kill(p, 0)  # raises ProcessLookupError when the pid is gone
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # exists, owned by someone else
        except OSError:
            return False

    for pid in pids:
        # The panel writes the NEW pid into bot.pid BEFORE the child
        # boots. Reading that file therefore finds OUR OWN pid, and
        # treating it as "another instance" made the bot quit the moment
        # it was started from the Bot Server page ("Bot is already
        # running (PID <my own pid>)"). Our own pid is never a conflict.
        if pid == os.getpid():
            continue
        if _alive(pid):
            sys.exit(
                f"⛔ Bot is already running (PID {pid}). "
                f"Stop the running instance first."
            )
    try:
        with open(lock, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass
    atexit.register(lambda: os.path.exists(lock) and os.remove(lock))


def main() -> None:
    # Auto-ensure runtime packages (requests, PySocks) are present
    try:
        import requests  # noqa: F401
    except ImportError:
        import subprocess
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "requests", "PySocks",
                 "--quiet", "--no-warn-script-location"],
                timeout=90
            )
        except Exception:
            pass

    if (not BOT_TOKEN or ":" not in BOT_TOKEN
            or "PUT_YOUR" in BOT_TOKEN.upper()):
        sys.exit(
            "\n"
            "==================================================\n"
            "  BOT_TOKEN is not configured!\n"
            "\n"
            "  1. Go to @BotFather and create/get your bot token\n"
            "  2. Copy the token\n"
            "  3. Set BOT_TOKEN in environment variable or in data/.secrets\n"
            "==================================================\n"
        )

    _single_instance()

    print("\n  +======================================+")
    print("  |        AutoStore Bot  v1.0           |")
    print("  |   Premium Telegram Digital Shop      |")
    print("  +======================================+\n")

    backoff = 3
    first_boot = True
    while True:
        started_at = time.time()
        try:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_closed():
                    raise RuntimeError("closed loop")
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)

            app = build_app()
            app.run_polling(
                allowed_updates=["message", "callback_query", "chat_member"],
                drop_pending_updates=first_boot,
                bootstrap_retries=-1,
                timeout=30,
                read_timeout=40.0,
                connect_timeout=20.0,
                pool_timeout=15.0,
                close_loop=False,
            )
            # Clean return (e.g. SIGTERM stop signal handled by PTB)
            break
        except (KeyboardInterrupt, SystemExit):
            raise
        except InvalidToken as exc:
            log.error("Invalid BOT_TOKEN — stopping bot cleanly: %s", exc)
            sys.exit(1)
        except (RetryAfter, TimedOut, NetworkError, TelegramError, OSError, Exception) as exc:
            uptime = time.time() - started_at
            if uptime > 120:
                backoff = 3
            delay = float(getattr(exc, "retry_after", 0) or backoff)
            delay = max(3.0, min(60.0, delay))
            log.warning(
                "Polling interrupted after %.0fs (%s: %s) — reconnecting in %.0fs...",
                uptime, type(exc).__name__, exc, delay,
            )
            first_boot = False
            time.sleep(delay)
            backoff = min(30, backoff * 2)


if __name__ == "__main__":
    main()
