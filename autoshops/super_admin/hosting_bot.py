# -*- coding: utf-8 -*-
"""
super_admin/hosting_bot.py — Dedicated Super Admin Bot Hosting Telegram Bot.

Separate from shop bots: runs on SAAS_BOT_TOKEN so the platform owner can
sell monthly/multi-month bot hosting, accept bKash / Nagad / Rocket / Binance Pay
deposits, approve pending orders with 1 tap, and auto-launch client bots with
full A-to-Z Admin access & renewals directly inside Telegram.
"""
from __future__ import annotations

import asyncio
import html
import os
import sys
import time

_SUPER_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_SUPER_DIR)
_CORE_DIR = os.path.join(_PROJECT_DIR, "bots", "autostore", "core")
for _p in (_PROJECT_DIR, _CORE_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
from super_admin import store as sstore  # noqa: E402
from super_admin import tenants as _tn  # noqa: E402
from super_admin import saas_engine as se  # noqa: E402

from telegram import (  # noqa: E402
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (  # noqa: E402
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

LOCK_FILE = os.path.join(config.DATA_DIR, "saas_bot.lock")

BTN_PLANS = "🚀 Hosting Plans"
BTN_DEPOSIT = "💳 Deposit Balance"
BTN_MY_BOTS = "🤖 My Hosted Bots"
BTN_PROFILE = "👤 Profile & Wallet"
BTN_SUPPORT = "🆘 Support"
BTN_OWNER = "🛡️ Owner Queue"


def _h(val) -> str:
    return html.escape(str(val or ""))


def _owner_ids() -> set[int]:
    ids = set(config.admin_ids())
    aid = int(getattr(config, "ADMIN_ID", 0) or 0)
    if aid:
        ids.add(aid)
    return ids


def _is_owner(uid: int) -> bool:
    return int(uid) in _owner_ids()


def _main_kb(uid: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(BTN_PLANS), KeyboardButton(BTN_MY_BOTS)],
        [KeyboardButton(BTN_DEPOSIT), KeyboardButton(BTN_PROFILE)],
        [KeyboardButton(BTN_SUPPORT)],
    ]
    if _is_owner(uid):
        rows[-1].append(KeyboardButton(BTN_OWNER))
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def _clear_flow(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("flow", None)


def _register_tg_user(user) -> dict:
    name = " ".join(filter(None, [getattr(user, "first_name", ""), getattr(user, "last_name", "")])).strip() or getattr(user, "username", "") or "User"
    return se.link_telegram_user(user.id, name=name, username=getattr(user, "username", "") or "")


# ---------------------------------------------------------------
#  Commands & Top-Level Menus
# ---------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _clear_flow(context)
    tg_user = update.effective_user
    profile = _register_tg_user(tg_user)
    ss = sstore.settings() or {}
    brand = str(ss.get("platform_name") or config.BOT_NAME or "AutoStore Cloud")
    base = se._share_base_url()
    portal_line = f"\n🌐 Web Portal: { _h(base + '/hosting') }" if base else ""

    text = (
        f"👋 Welcome to <b>{_h(brand)}</b> Bot Hosting!\n\n"
        f"Launch your own automated Telegram Shop Bot + Web Storefront in seconds.\n\n"
        f"💰 Wallet Balance: <b>${profile['balance']:.2f} USD</b>\n"
        f"🤖 Active Hosted Bots: <b>{profile['bots_count']}</b>"
        f"{portal_line}\n\n"
        f"Select an option below to get started:"
    )
    await update.effective_message.reply_html(text, reply_markup=_main_kb(tg_user.id))


async def show_plans(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False):
    _clear_flow(context)
    plans = se.public_plans()
    b = se.get_hosting_billing()
    if not plans:
        msg = "⚠️ No hosting plans are currently published. Please contact the platform owner."
        if edit and update.callback_query:
            await update.callback_query.edit_message_text(msg)
        else:
            await update.effective_message.reply_text(msg)
        return

    lines = [
        "🚀 <b>Choose Your Bot Hosting Plan</b>\n",
        f"Multi-month discounts available: 3m (-{b['m3_disc']:g}%), 6m (-{b['m6_disc']:g}%), 12m (-{b['m12_disc']:g}%)\n",
    ]
    kb = []
    for p in plans:
        pid = str(p.get("id") or "")
        name = str(p.get("name") or "Plan")
        price = float(p.get("price") or 0)
        bdt = int(round(price * b["bdt_rate"]))
        kind_lbl = "Web + Bot" if str(p.get("kind") or "web").lower() in ("web", "both") else "Bot Only"
        lines.append(
            f"• <b>{_h(name)}</b> — <b>${price:.2f}/mo</b> ({bdt} BDT) [{kind_lbl}]\n"
            f"  CPU {p.get('cpu_pct', 0)}% · RAM {p.get('ram_mb', 0)} MB · Disk {p.get('storage_mb', 0)} MB"
        )
        kb.append([InlineKeyboardButton(f"🚀 Select {name} (${price:.2f}/mo)", callback_data=f"hb_plan:{pid}")])

    text = "\n".join(lines)
    markup = InlineKeyboardMarkup(kb)
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, parse_mode="HTML", reply_markup=markup)
    else:
        await update.effective_message.reply_html(text, reply_markup=markup)


async def show_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _clear_flow(context)
    tg_user = update.effective_user
    p = _register_tg_user(tg_user)
    b = se.get_hosting_billing()
    bdt_bal = int(round(p["balance"] * b["bdt_rate"]))
    text = (
        f"👤 <b>Your Hosting Profile</b>\n\n"
        f"🆔 Account ID: <code>{_h(p['id'])}</code>\n"
        f"📛 Name: <b>{_h(p['name'])}</b>\n"
        f"📱 Telegram ID: <code>{tg_user.id}</code>\n"
        f"💰 Wallet Balance: <b>${p['balance']:.2f} USD</b> (~{bdt_bal} BDT)\n"
        f"💸 Total Spent: <b>${p['total_spent']:.2f} USD</b>\n"
        f"🤖 Hosted Bots: <b>{p['bots_count']}</b>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 Deposit Funds", callback_data="hb_dep_menu"),
         InlineKeyboardButton("🚀 Order Bot", callback_data="hb_plans")],
        [InlineKeyboardButton("🤖 My Hosted Bots", callback_data="hb_my_bots")],
    ])
    await update.effective_message.reply_html(text, reply_markup=kb)


async def show_my_bots(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False):
    _clear_flow(context)
    tg_user = update.effective_user
    p = _register_tg_user(tg_user)
    bots = se.user_tenants(p["id"])
    base = se._share_base_url()
    if not bots:
        text = (
            "🤖 <b>My Hosted Bots</b>\n\n"
            "You haven't deployed any bots yet.\n"
            "Tap 🚀 <b>Hosting Plans</b> to launch your automated shop bot!"
        )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Browse Hosting Plans", callback_data="hb_plans")]])
        if edit and update.callback_query:
            await update.callback_query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
        else:
            await update.effective_message.reply_html(text, reply_markup=kb)
        return

    lines = ["🤖 <b>Your Hosted Bots</b>\nTap any bot to Start/Stop, view A-to-Z Admin Access, or Renew:"]
    kb = []
    for t in bots:
        acc = se.format_tenant_access(t, base_url=base)
        dot = "🟢" if acc["running"] else "🔴"
        dl = f"{acc['days_left']}d left" if acc["days_left"] is not None else "Active"
        kb.append([InlineKeyboardButton(f"{dot} {acc['name']} ({acc['plan_name']} · {dl})", callback_data=f"hb_bot:{acc['id']}")])
    markup = InlineKeyboardMarkup(kb)
    if edit and update.callback_query:
        await update.callback_query.edit_message_text("\n".join(lines), parse_mode="HTML", reply_markup=markup)
    else:
        await update.effective_message.reply_html("\n".join(lines), reply_markup=markup)


async def show_bot_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: str):
    q = update.callback_query
    p = _register_tg_user(update.effective_user)
    t = se.user_owns_tenant(p["id"], tid)
    if not t:
        await q.answer("Workspace not found.", show_alert=True)
        return
    acc = se.format_tenant_access(t, base_url=se._share_base_url())
    bot_at = f"@{_h(acc['bot_username'])}" if acc.get("bot_username") else "(Token configured)"
    exp_str = time.strftime("%Y-%m-%d", time.localtime(acc["expires_at"])) if acc["expires_at"] else "Unlimited"
    dl = f"{acc['days_left']} days left" if acc["days_left"] is not None else "Active"
    status_str = "🟢 Running" if acc["running"] else "🔴 Stopped"

    lines = [
        f"🤖 <b>{_h(acc['name'])}</b>  [{status_str}]\n",
        f"• Plan: <b>{_h(acc['plan_name'])}</b> ({_h(acc['kind'].upper())})",
        f"• Bot: {bot_at}",
        f"• Expires: <b>{exp_str}</b> ({dl})",
        f"• Resources: CPU {acc['cpu_limit_pct']}% · RAM {acc['ram_mb'] or 0}/{acc['ram_limit_mb']} MB · Disk {acc['storage_mb']}/{acc['storage_limit_mb']} MB\n",
        f"🔑 <b>A-to-Z Admin Access:</b>",
        f"• Telegram Admin: Send <code>/admin</code> inside {bot_at} (ID: <code>{_h(acc['admin_telegram_id'])}</code>)",
    ]
    if acc["kind"] == "web":
        lines.extend([
            f"• Web Admin URL: <code>{_h(acc['admin_url'])}</code>",
            f"• Admin Token: <code>{_h(acc['admin_token'])}</code>",
            f"• Storefront URL: <code>{_h(acc['store_url'])}</code>",
        ])

    kb = [
        [
            InlineKeyboardButton("▶️ Start" if not acc["running"] else "⏹ Stop", callback_data=f"hb_act:{'start' if not acc['running'] else 'stop'}:{tid}"),
            InlineKeyboardButton("🔄 Restart", callback_data=f"hb_act:restart:{tid}"),
        ],
        [InlineKeyboardButton("♻️ Renew Subscription (+Months)", callback_data=f"hb_renew_pick:{tid}")],
        [InlineKeyboardButton("⬅️ Back to My Bots", callback_data="hb_my_bots")],
    ]
    await q.edit_message_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def show_deposit_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False):
    _clear_flow(context)
    methods = se.get_saas_payment_methods()
    if not methods:
        msg = "⚠️ Deposit payment methods are not configured yet. Please contact support."
        if edit and update.callback_query:
            await update.callback_query.edit_message_text(msg)
        else:
            await update.effective_message.reply_text(msg)
        return
    kb = []
    for m in methods:
        kb.append([InlineKeyboardButton(f"💳 {m['name']} ({m['currency']})", callback_data=f"hb_dep_m:{m['key']}")])
    text = (
        "💳 <b>Deposit to Hosting Wallet</b>\n\n"
        "Top up your balance once and launch or renew hosted bots instantly.\n"
        "Choose a payment method:"
    )
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.effective_message.reply_html(text, reply_markup=InlineKeyboardMarkup(kb))


async def show_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _clear_flow(context)
    ss = sstore.settings() or {}
    sup = str(ss.get("support_tg") or getattr(config, "ADMIN_USERNAME", "") or "").strip().lstrip("@")
    email = str(ss.get("support_email") or "").strip()
    lines = ["🆘 <b>Hosting Support</b>\n"]
    if sup:
        lines.append(f"💬 Telegram Admin: @{_h(sup)}")
    if email:
        lines.append(f"📧 Email: <code>{_h(email)}</code>")
    if not sup and not email:
        lines.append("Contact the platform administrator for billing or technical help.")
    await update.effective_message.reply_html("\n".join(lines))


async def show_owner_queue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_owner(update.effective_user.id):
        return
    ov = se.saas_overview_for_admin()
    pend_deps = [d for d in ov["deposits"] if d.get("status") == "pending"][:5]
    pend_ords = [o for o in ov["orders"] if o.get("status") == "pending"][:5]
    if not pend_deps and not pend_ords:
        await update.effective_message.reply_html(
            "🛡️ <b>Owner Approval Queue</b>\n\n✅ All caught up — no pending deposits or hosting orders!"
        )
        return
    for d in pend_deps:
        amt = f"{d['amount_raw']:g} BDT (~${d['amount_usd']:.2f})" if d.get("currency") == "BDT" else f"${d['amount_usd']:.2f} USD"
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve & Credit", callback_data=f"saas_app_dep:{d['id']}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"saas_rej_dep:{d['id']}"),
        ]])
        await update.effective_message.reply_html(
            f"💳 <b>Pending Deposit</b> <code>{d['id']}</code>\n"
            f"👤 {_h(d['user_name'])} ({_h(d['source'])})\n"
            f"💰 {_h(d['method_name'])}: <b>{amt}</b>\n"
            f"🧾 TrxID: <code>{_h(d['txid'])}</code>",
            reply_markup=kb,
        )
    for o in pend_ords:
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve & Deploy", callback_data=f"saas_app_ord:{o['id']}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"saas_rej_ord:{o['id']}"),
        ]])
        await update.effective_message.reply_html(
            f"🛒 <b>Pending Hosting Order</b> <code>{o['id']}</code>\n"
            f"🏷 <b>{_h(o['shop_name'])}</b> (@{_h(o.get('bot_username'))})\n"
            f"📦 {_h(o['plan_name'])} · {o['months']}m · <b>${o['amount_usd']:.2f}</b> ({_h(o['method_name'])})\n"
            f"🧾 TrxID: <code>{_h(o['txid'])}</code>",
            reply_markup=kb,
        )


# ---------------------------------------------------------------
#  Callback Query Handlers (Plans, Cycles, Deploy, Deposit, Owner)
# ---------------------------------------------------------------

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    tg_user = update.effective_user
    profile = _register_tg_user(tg_user)

    if data == "hb_plans":
        await show_plans(update, context, edit=True)
        return
    if data == "hb_my_bots":
        await show_my_bots(update, context, edit=True)
        return
    if data == "hb_dep_menu":
        await show_deposit_menu(update, context, edit=True)
        return

    if data.startswith("hb_plan:"):
        pid = data.split(":", 1)[1]
        plan = sstore.plan(pid)
        if not plan:
            await q.edit_message_text("⚠️ Plan not found.")
            return
        b = se.get_hosting_billing()
        kb = []
        for m in se.VALID_MONTHS:
            pr = se.calc_plan_price(plan, m, b)
            disc_tag = f" (-{pr['discount_pct']:g}%)" if pr["discount_pct"] > 0 else ""
            kb.append([InlineKeyboardButton(
                f"🗓 {m} Month{'s' if m > 1 else ''}{disc_tag} — ${pr['total_usd']:.2f} ({pr['total_bdt']} BDT)",
                callback_data=f"hb_cycle:{pid}:{m}",
            )])
        kb.append([InlineKeyboardButton("⬅️ Back to Plans", callback_data="hb_plans")])
        await q.edit_message_text(
            f"📦 <b>{_h(plan.get('name'))}</b>\n"
            f"CPU {plan.get('cpu_pct', 0)}% · RAM {plan.get('ram_mb', 0)} MB · Disk {plan.get('storage_mb', 0)} MB\n\n"
            f"Choose your subscription duration:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if data.startswith("hb_cycle:"):
        _, pid, m_str = data.split(":", 2)
        m = int(m_str)
        plan = sstore.plan(pid)
        if not plan:
            await q.edit_message_text("⚠️ Plan not found.")
            return
        pr = se.calc_plan_price(plan, m)
        kb = []
        bal = profile["balance"]
        if bal >= pr["total_usd"]:
            kb.append([InlineKeyboardButton(
                f"⚡ Pay with Wallet (${bal:.2f} available — Instant Deploy!)",
                callback_data=f"hb_pay:{pid}:{m}:wallet",
            )])
        else:
            kb.append([InlineKeyboardButton(
                f"💳 Top Up Wallet first (${bal:.2f} / ${pr['total_usd']:.2f})",
                callback_data="hb_dep_menu",
            )])
        for meth in se.get_saas_payment_methods():
            amt_txt = f"{pr['total_bdt']} BDT" if meth["currency"] == "BDT" else f"${pr['total_usd']:.2f} USD"
            kb.append([InlineKeyboardButton(
                f"💵 Direct Pay via {meth['name']} ({amt_txt})",
                callback_data=f"hb_pay:{pid}:{m}:{meth['key']}",
            )])
        kb.append([InlineKeyboardButton("⬅️ Change Duration", callback_data=f"hb_plan:{pid}")])
        await q.edit_message_text(
            f"💳 <b>Checkout Summary</b>\n\n"
            f"• Plan: <b>{_h(plan.get('name'))}</b>\n"
            f"• Duration: <b>{m} Month{'s' if m > 1 else ''}</b>\n"
            f"• Price: <b>${pr['total_usd']:.2f} USD</b> (~{pr['total_bdt']} BDT)\n"
            f"• Your Wallet: <b>${bal:.2f} USD</b>\n\n"
            f"Select payment method:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if data.startswith("hb_pay:"):
        _, pid, m_str, pkey = data.split(":", 3)
        m = int(m_str)
        plan = sstore.plan(pid)
        if not plan:
            await q.edit_message_text("⚠️ Plan not found.")
            return
        pr = se.calc_plan_price(plan, m)
        context.user_data["flow"] = {
            "kind": "order",
            "step": "shop_name",
            "plan_id": pid,
            "months": m,
            "pay_mode": "wallet" if pkey == "wallet" else "direct",
            "method_key": "" if pkey == "wallet" else pkey,
            "amount_usd": pr["total_usd"],
            "amount_bdt": pr["total_bdt"],
        }
        await q.edit_message_text(
            f"🏷 <b>Step 1/3: Enter Your Shop / Bot Name</b>\n\n"
            f"Type the name for your new bot shop (for example: <code>Nova Digital Store</code>):\n\n"
            f"Send /cancel anytime to abort.",
            parse_mode="HTML",
        )
        return

    if data == "hb_use_my_tgid":
        flow = context.user_data.get("flow")
        if not flow or flow.get("kind") != "order":
            return
        flow["admin_tg_id"] = str(tg_user.id)
        if flow["pay_mode"] == "wallet":
            _clear_flow(context)
            await q.edit_message_text("⏳ Provisioning & launching your bot workspace...")
            ok, msg, res = se.create_hosting_order(
                user_id=profile["id"],
                plan_id=flow["plan_id"],
                months=flow["months"],
                shop_name=flow["shop_name"],
                bot_token=flow["bot_token"],
                admin_tg_id=flow["admin_tg_id"],
                pay_mode="wallet",
                source="telegram_bot",
            )
            if ok and res and res.get("tenant"):
                await q.edit_message_text(se._build_credentials_message(res["tenant"]), parse_mode="HTML")
            else:
                await q.edit_message_text(f"❌ {html.escape(msg)}")
            return
        # Direct payment -> ask TrxID
        meth = se.find_payment_method(flow["method_key"])
        if not meth:
            _clear_flow(context)
            await q.edit_message_text("⚠️ Payment method unavailable.")
            return
        flow["step"] = "order_txid"
        amt_txt = f"{flow['amount_bdt']} BDT" if meth["currency"] == "BDT" else f"${flow['amount_usd']:.2f} USD"
        await q.edit_message_text(
            f"💳 <b>Step 4/4: Complete {_h(meth['name'])} Payment</b>\n\n"
            f"• Account ({_h(meth['account_type'])}): <code>{_h(meth['account'])}</code>\n"
            f"• Send Exact Amount: <b>{amt_txt}</b>\n\n"
            f"After sending, reply with your <b>Transaction / Order ID</b>:",
            parse_mode="HTML",
        )
        return

    if data.startswith("hb_dep_m:"):
        mkey = data.split(":", 1)[1]
        meth = se.find_payment_method(mkey)
        if not meth:
            await q.edit_message_text("⚠️ Method unavailable.")
            return
        context.user_data["flow"] = {
            "kind": "deposit",
            "step": "amount",
            "method_key": mkey,
        }
        await q.edit_message_text(
            f"💳 <b>Deposit via {_h(meth['name'])}</b>\n\n"
            f"• {_h(meth['account_type'])}: <code>{_h(meth['account'])}</code>\n"
            f"• Rate: <b>{meth['rate']:g} {meth['currency']} = $1 USD</b>\n\n"
            f"Enter the amount you sent in <b>{meth['currency']}</b> (e.g. <code>{'1220' if meth['currency']=='BDT' else '10'}</code>):",
            parse_mode="HTML",
        )
        return

    if data == "hb_dep_skip_photo":
        flow = context.user_data.get("flow")
        if not flow or flow.get("kind") != "deposit":
            return
        _clear_flow(context)
        ok, msg, dep = se.create_saas_deposit(
            user_id=profile["id"],
            method_key=flow["method_key"],
            amount_raw=flow["amount_raw"],
            txid=flow["txid"],
            source="telegram_bot",
        )
        if ok:
            await q.edit_message_text(
                f"✅ <b>Deposit Request Submitted!</b>\n\n"
                f"🆔 ID: <code>{dep['id']}</code>\n"
                f"💵 Credit upon approval: <b>${dep['amount_usd']:.2f} USD</b>\n"
                f"You will receive an instant notification here once approved.",
                parse_mode="HTML",
            )
        else:
            await q.edit_message_text(f"❌ {_h(msg)}")
        return

    if data.startswith("hb_bot:"):
        tid = data.split(":", 1)[1]
        await show_bot_detail(update, context, tid)
        return

    if data.startswith("hb_act:"):
        _, act, tid = data.split(":", 2)
        if not se.user_owns_tenant(profile["id"], tid):
            await q.answer("Unauthorized.", show_alert=True)
            return
        if act == "start":
            res = _tn.start(tid)
        elif act == "stop":
            res = _tn.stop(tid)
        else:
            res = _tn.restart(tid)
        await q.answer(res.get("message") or res.get("error") or "Done")
        await show_bot_detail(update, context, tid)
        return

    if data.startswith("hb_renew_pick:"):
        tid = data.split(":", 1)[1]
        t = se.user_owns_tenant(profile["id"], tid)
        if not t:
            return
        plan = sstore.plan(t.get("package_id")) or {"price": 0}
        b = se.get_hosting_billing()
        kb = []
        for m in se.VALID_MONTHS:
            pr = se.calc_plan_price(plan, m, b)
            kb.append([InlineKeyboardButton(
                f"➕ Renew +{m} Month{'s' if m > 1 else ''} — ${pr['total_usd']:.2f}",
                callback_data=f"hb_renew_go:{tid}:{m}",
            )])
        kb.append([InlineKeyboardButton("⬅️ Back", callback_data=f"hb_bot:{tid}")])
        await q.edit_message_text(
            f"♻️ <b>Renew {_h(t.get('name'))}</b>\n"
            f"Wallet Balance: <b>${profile['balance']:.2f} USD</b>\n\nChoose renewal duration:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if data.startswith("hb_renew_go:"):
        _, tid, m_str = data.split(":", 2)
        ok, msg, _ = se.renew_client_bot(tid, int(m_str), user_id=profile["id"])
        await q.answer(msg, show_alert=not ok)
        await show_bot_detail(update, context, tid)
        return

    # Owner Approval Callbacks
    if data.startswith(("saas_app_dep:", "saas_rej_dep:", "saas_app_ord:", "saas_rej_ord:")):
        if not _is_owner(tg_user.id):
            await q.answer("Owner only.", show_alert=True)
            return
        action, item_id = data.split(":", 1)
        actor = f"owner_tg_{tg_user.id}"
        if action == "saas_app_dep":
            ok, msg, _ = se.approve_saas_deposit(item_id, actor=actor)
        elif action == "saas_rej_dep":
            ok, msg, _ = se.reject_saas_deposit(item_id, "Rejected via Hosting Bot", actor=actor)
        elif action == "saas_app_ord":
            await q.edit_message_text("⏳ Provisioning & booting client bot...")
            ok, msg, _ = se.approve_saas_order(item_id, actor=actor)
        else:
            ok, msg, _ = se.reject_saas_order(item_id, "Rejected via Hosting Bot", actor=actor)
        await q.edit_message_text(f"{'✅' if ok else '⚠️'} {_h(msg)}")


# ---------------------------------------------------------------
#  Text / Photo Flow Handler
# ---------------------------------------------------------------

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    tg_user = update.effective_user
    profile = _register_tg_user(tg_user)
    text = (msg.text or "").strip()

    if text == "/cancel":
        _clear_flow(context)
        await msg.reply_text("Cancelled.", reply_markup=_main_kb(tg_user.id))
        return

    # Main ReplyKeyboard Navigation
    if text == BTN_PLANS:
        await show_plans(update, context)
        return
    if text == BTN_DEPOSIT:
        await show_deposit_menu(update, context)
        return
    if text == BTN_MY_BOTS:
        await show_my_bots(update, context)
        return
    if text == BTN_PROFILE:
        await show_profile(update, context)
        return
    if text == BTN_SUPPORT:
        await show_support(update, context)
        return
    if text == BTN_OWNER and _is_owner(tg_user.id):
        await show_owner_queue(update, context)
        return

    flow = context.user_data.get("flow")
    if not isinstance(flow, dict):
        return

    # --- Deposit Flow ---
    if flow.get("kind") == "deposit":
        if flow["step"] == "amount":
            try:
                amt = float(text.replace(",", ""))
                if amt <= 0:
                    raise ValueError
            except ValueError:
                await msg.reply_text("❌ Enter a valid positive number (e.g. 1220 or 10).")
                return
            flow["amount_raw"] = amt
            flow["step"] = "txid"
            await msg.reply_html("🧾 Now enter your <b>Transaction ID / Order ID</b>:")
            return
        if flow["step"] == "txid":
            if len(text) < 4:
                await msg.reply_text("❌ Enter a valid Transaction ID.")
                return
            flow["txid"] = text
            flow["step"] = "photo"
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("Skip Screenshot ➡️ Submit", callback_data="hb_dep_skip_photo")]])
            await msg.reply_html(
                "📸 Send a payment screenshot photo (optional), or tap <b>Skip Screenshot</b> to submit now.",
                reply_markup=kb,
            )
            return
        if flow["step"] == "photo":
            photo_b64 = ""
            if msg.photo:
                try:
                    import base64
                    fobj = await context.bot.get_file(msg.photo[-1].file_id)
                    raw_bytes = bytes(await fobj.download_as_bytearray())
                    if len(raw_bytes) <= 1_400_000:
                        photo_b64 = "data:image/jpeg;base64," + base64.b64encode(raw_bytes).decode("ascii")
                except Exception:
                    photo_b64 = ""
            _clear_flow(context)
            ok, res_msg, dep = se.create_saas_deposit(
                user_id=profile["id"],
                method_key=flow["method_key"],
                amount_raw=flow["amount_raw"],
                txid=flow["txid"],
                photo_b64=photo_b64,
                source="telegram_bot",
            )
            if ok:
                await msg.reply_html(
                    f"✅ <b>Deposit Request Submitted!</b>\n🆔 ID: <code>{dep['id']}</code> · <b>${dep['amount_usd']:.2f} USD</b>",
                    reply_markup=_main_kb(tg_user.id),
                )
            else:
                await msg.reply_text(f"❌ {res_msg}", reply_markup=_main_kb(tg_user.id))
            return

    # --- Order Flow ---
    if flow.get("kind") == "order":
        if flow["step"] == "shop_name":
            if len(text) < 2:
                await msg.reply_text("❌ Shop name must be at least 2 characters.")
                return
            flow["shop_name"] = text[:60]
            flow["step"] = "bot_token"
            await msg.reply_html(
                "🤖 <b>Step 2/3: Paste Your Telegram Bot Token</b>\n\n"
                "Create a new bot using @BotFather and paste its token here (e.g. <code>123456789:AA...</code>):"
            )
            return

        if flow["step"] == "bot_token":
            await msg.reply_text("⏳ Verifying bot token with Telegram...")
            chk = se.verify_bot_token(text)
            if not chk.get("ok"):
                await msg.reply_text(f"❌ {chk.get('error')}\n\nPlease paste a valid unused Bot Token:")
                return
            flow["bot_token"] = text
            flow["bot_username"] = chk.get("username") or ""
            flow["step"] = "admin_tg_id"
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Use My ID ({tg_user.id})", callback_data="hb_use_my_tgid")]])
            await msg.reply_html(
                f"✅ Verified <b>@{_h(chk.get('username'))}</b>!\n\n"
                f"👤 <b>Step 3/3: Owner Telegram Numeric ID</b>\n"
                f"Tap the button below to use your Telegram ID (so you get <code>/admin</code> inside your new bot), or type another numeric ID:",
                reply_markup=kb,
            )
            return

        if flow["step"] == "admin_tg_id":
            if not text.lstrip("-").isdigit():
                await msg.reply_text("❌ Enter a numeric Telegram ID (or tap the button above).")
                return
            flow["admin_tg_id"] = text
            if flow["pay_mode"] == "wallet":
                _clear_flow(context)
                await msg.reply_text("⏳ Provisioning & launching your bot workspace...")
                ok, res_msg, res = se.create_hosting_order(
                    user_id=profile["id"],
                    plan_id=flow["plan_id"],
                    months=flow["months"],
                    shop_name=flow["shop_name"],
                    bot_token=flow["bot_token"],
                    admin_tg_id=flow["admin_tg_id"],
                    pay_mode="wallet",
                    source="telegram_bot",
                )
                if ok and res and res.get("tenant"):
                    await msg.reply_html(se._build_credentials_message(res["tenant"]), reply_markup=_main_kb(tg_user.id))
                else:
                    await msg.reply_text(f"❌ {res_msg}", reply_markup=_main_kb(tg_user.id))
                return
            meth = se.find_payment_method(flow["method_key"])
            flow["step"] = "order_txid"
            amt_txt = f"{flow['amount_bdt']} BDT" if meth["currency"] == "BDT" else f"${flow['amount_usd']:.2f} USD"
            await msg.reply_html(
                f"💳 <b>Complete {_h(meth['name'])} Payment</b>\n\n"
                f"• {_h(meth['account_type'])}: <code>{_h(meth['account'])}</code>\n"
                f"• Send Exact Amount: <b>{amt_txt}</b>\n\n"
                f"Reply with your <b>Transaction / Order ID</b>:"
            )
            return

        if flow["step"] == "order_txid":
            if len(text) < 4:
                await msg.reply_text("❌ Enter a valid Transaction / Order ID.")
                return
            _clear_flow(context)
            ok, res_msg, _ = se.create_hosting_order(
                user_id=profile["id"],
                plan_id=flow["plan_id"],
                months=flow["months"],
                shop_name=flow["shop_name"],
                bot_token=flow["bot_token"],
                admin_tg_id=flow["admin_tg_id"],
                pay_mode="direct",
                method_key=flow["method_key"],
                txid=text,
                source="telegram_bot",
            )
            await msg.reply_html(
                f"{'✅' if ok else '❌'} {_h(res_msg)}",
                reply_markup=_main_kb(tg_user.id),
            )
            return


def main() -> None:
    tok = config.get_saas_bot_token()
    if not tok or ":" not in tok:
        print("[hosting_bot] SAAS_BOT_TOKEN not configured. Exiting.")
        return

    os.makedirs(config.DATA_DIR, exist_ok=True)
    with open(LOCK_FILE, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))

    app = Application.builder().token(tok).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("plans", show_plans))
    app.add_handler(CommandHandler("mybots", show_my_bots))
    app.add_handler(CommandHandler("deposit", show_deposit_menu))
    app.add_handler(CommandHandler("profile", show_profile))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT | filters.PHOTO, on_message))

    print(f"[hosting_bot] Starting Super Admin Hosting Bot (PID {os.getpid()})...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
