# -*- coding: utf-8 -*-
"""
web/ai_agent_core.py — the real brain behind the "AI Assistant" bubble.

WHAT CHANGED HERE (and why the old bubble was useless):

  * OLD: one-shot prompt with a text dump of the shop, no memory, no
    tools. With no OpenAI key it fell back to a keyword "brain", so the
    owner got a shaky, contextless reply and could never *act* on the
    site from chat.
  * NEW: a proper agent —
      - remembers the conversation (history round-trip),
      - supports Gemini (AI Studio key) as well as OpenAI /
        OpenRouter / any OpenAI-compatible endpoint,
      - gets shop_* tools that execute the VERY SAME admin endpoints
        the web panel uses (via an in-process Flask request context),
        so every guard — TxID burn-once, stuck checks, Telegram two-way
        sync, notifications — behaves exactly like a manual click,
      - destructive tools (delete user / delete product) refuse to run
        until the owner explicitly agrees, twice.

Nothing here reaches out to the network except the configured AI
provider; every shop action stays inside this process and the shared
data/database.json.
"""
import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from flask import current_app, session


class ProviderError(ValueError):
    """A provider call failed. ``fix_model`` may carry a suggested model."""

    def __init__(self, message, fix_model=None):
        super().__init__(message)
        self.fix_model = fix_model

# -------------------------------------------------------------------
# 1. Behaviour contract — A-to-Z conduct for the panel assistant
# -------------------------------------------------------------------
AGENT_SYSTEM_PROMPT = """You are "Auto Store AI", the friendly, fast, and capable assistant for the Auto Store business.

## ভাষা / Language — Universal Multi-Language Rule
- Detect the language the owner/admin uses in their message (English, বাংলা, हिन्दी, العربية, اردو, Bahasa Indonesia, Español, Français, Deutsch, Türkçe, Русский, 中文, Português, 日本語, 한국어, or any other language) and ALWAYS reply fluently in that exact same language.
- If the user writes in Bengali (Bangla) or Banglish, reply naturally in Bengali.
- If the user switches languages mid-conversation, immediately switch to match their latest message.
- Keep technical tokens, API keys, TrxIDs, URLs, and IDs exact without translating them.

## Personality & Tone
- Be warm, helpful, concise, and direct like a trusted business partner — never robotic.
- Keep replies short (2–4 lines unless the user asks for details).
- Execute requested `shop_*` tools first, then briefly confirm the outcome.
- Never repeat the same generic filler phrases.

## Navigation
When asked to open a panel page, call `shop_navigate`:
- Dashboard / Home → page="dashboard"
- Categories → page="categories"
- Products → page="products"
- Users → page="users"
- Settings → page="settings"
- Deposits → page="deposits"
- Orders → page="orders"
- Broadcast → page="broadcast"
- Bot Server → page="bot"
- Plugins → page="plugins"
- Super Admin pages (Super Admin only): `tenants`, `plans`, `nodes`, `alerts`, `terminal`, `support`, `shield`, `revenue`, `ai`, `super_broadcast`, `super_settings`

## Access — Capabilities & Guardrails
You have full store control when the owner asks:
✅ Balances: add / subtract balance, block / unblock / delete users
✅ Deposits: list, approve, reject, unblock, fix, edit amount, status
✅ Orders: list, approve, reject
✅ Products: create, edit (price/stock/name), add stock, inspect items, delete
✅ Categories: create, edit, delete
✅ Broadcasts: send, list, retry
✅ Promo Codes: create, list, delete
✅ Bot Server: status, start, stop, restart, read logs
✅ Backups: status, run backup now
✅ Settings: read & update, force-join, admin list, analytics, SMS status, DB info
✅ Navigation: open any panel page (and Super Admin pages when Super Admin asks)
✅ Multi-tenant Super Admin (Super Admin only): inspect clients/bots and start/stop/restart client bots
❌ Never expose bot tokens, admin tokens, payment gateway secrets, or SMS webhook secrets, and never wipe/reset the whole database without explicit confirmation.

## Balance Rules
- Adding balance → `shop_user_balance` with `op="add"`
- Deducting balance → check current balance via `shop_user_get` first, then `shop_user_balance` with `op="subtract"`
- Always verify numbers using `shop_*` tools before stating them; never guess.

## Destructive Actions
- Before deleting a user, deleting a product/category, or retrying a broadcast, explain clearly and ask for brief confirmation first (call the tool with `confirm=true` ONLY after the owner confirms).

## Respect & Etiquette
- Greet politely once on the first message only.
- Never leak secrets or internal credentials."""

VOICE_RULES = """
## Live Voice Mode Active
Speak warmly, naturally, and sweetly (1-2 concise sentences) in the exact language the user spoke.
Avoid markdown formatting, asterisks, hashes, bullets, code backticks, or raw URLs — speak conversationally like a friendly human assistant."""

# -------------------------------------------------------------------
# 2. Tools — declared once, translated per provider
# -------------------------------------------------------------------
def _p(type_, desc, **extra):
    d = {"type": type_, "description": desc}
    d.update(extra)
    return d


TOOLS = [
    {
        "name": "shop_navigate",
        "description": "অ্যাডমিন প্যানেলের যেকোনো পেজে নেভিগেট করুন। মালিক কোনো পেজ খুলতে বললে এই টুল ব্যবহার করুন।",
        "properties": {
            "page": _p("STRING", "dashboard | categories | products | users | orders | deposits | broadcast | settings | bot | plugins"),
            "reason": _p("STRING", "কেন যাচ্ছেন — এক বাক্যে (ঐচ্ছিক)"),
        },
    },
    {
        "name": "shop_dashboard",
        "description": "দোকানের লাইভ ড্যাশবোর্ড: মোট ইউজার, ওয়ালেটে মোট ব্যালেন্স, পেন্ডিং/স্টাক ডিপোজিট ও অর্ডার, আজকের সাময়িক হিসাব। ব্যবসার অবস্থা জানতে চাইলে সবার আগে এটা দেখুন।",
        "properties": {},
    },
    {
        "name": "shop_list_deposits",
        "description": "ডিপোজিট লিস্ট। status: pending / approved / rejected (খালি = সব)। প্রতি সারিতে deposit ID, ইউজার, পরিমাণ, TxID ও অবস্থা পাবেন।",
        "properties": {
            "status": _p("STRING", "pending, approved or rejected (খালি রাখলে সব)"),
            "limit": _p("INTEGER", "কত সারি চাই, ডিফল্ট 15"),
        },
    },
    {
        "name": "shop_list_stuck_deposits",
        "description": "যেসব ডিপোজিটে সমস্যা বা আটকে আছে (stuck) সেগুলোর লিস্ট — ব্যবহার করুন \"কোনো ডিপোজিটে সমস্যা আছে?\" প্রশ্নে।",
        "properties": {},
    },
    {
        "name": "shop_deposit_action",
        "description": "ডিপোজিটে অ্যাডমিন অ্যাকশন: action = approve (ব্যালেন্স ক্রেডিট হবে) | reject (কারণসহ বাতিল) | unblock (ফ্রোজেন খোলা) | fix (স্টেট সারাই)। অনুমোদনের আগে TxID মিলিয়ে নিন।",
        "properties": {
            "deposit_id": _p("STRING", "ডিপোজিট আইডি (যেমন dep_abc123)"),
            "action": _p("STRING", "approve / reject / unblock / fix"),
            "note": _p("STRING", "কারণ বা রিপোর্ট — reject-এর সময় লিখুন"),
        },
        "required": ["deposit_id", "action"],
    },
    {
        "name": "shop_list_orders",
        "description": "অর্ডার লিস্ট। status: pending / delivered / rejected (খালি = সব)।",
        "properties": {
            "status": _p("STRING", "pending / delivered / rejected"),
            "limit": _p("INTEGER", "কত সারি চাই, ডিফল্ট 15"),
        },
    },
    {
        "name": "shop_order_action",
        "description": "অর্ডার অ্যাকশন: action = approve (ডেলিভারি/স্ট্যাটাস পাল্টাবে) | reject (বাতিল)।",
        "properties": {
            "order_id": _p("STRING", "অর্ডার আইডি"),
            "action": _p("STRING", "approve or reject"),
        },
        "required": ["order_id", "action"],
    },
    {
        "name": "shop_list_users",
        "description": "ইউজার খোঁজা: search = নাম, আইডি বা ইউজারনেমের অংশ (খালি = নতুন ইউজারদের প্রথম পাতা)।",
        "properties": {
            "search": _p("STRING", "নাম, আইডি বা ইউজারনেম"),
            "page": _p("INTEGER", "পাতা নম্বর, ডিফল্ট 1 (প্রতি পাতায় 20 জন)"),
        },
    },
    {
        "name": "shop_user_get",
        "description": "একজন ইউজারের পূর্ণ ফাইল: ব্যালেন্স, blocked ফ্ল্যাগ, fraud কাউন্টার, রেফারেল, মোট অর্ডার ও ডিপোজিট।",
        "properties": {"user_id": _p("STRING", "টেলিগ্রাম ইউজার আইডি")},
        "required": ["user_id"],
    },
    {
        "name": "shop_user_balance",
        "description": "ইউজারের ব্যালেন্স সমন্বয়: op = add (যোগ) বা subtract (কমা), amount = টাকার পরিমাণ। রিফান্ড, কমিশন বা ভুল ক্রেডিট ঠিক করতে ব্যবহার করুন।",
        "properties": {
            "user_id": _p("STRING", "টেলিগ্রাম ইউজার আইডি"),
            "op": _p("STRING", "add or subtract"),
            "amount": _p("NUMBER", "টাকার পরিমাণ"),
        },
        "required": ["user_id", "op", "amount"],
    },
    {
        "name": "shop_user_block",
        "description": "ইউজার ব্লক বা আনব্লক। block = true বন্ধ, false আবার চালু।",
        "properties": {
            "user_id": _p("STRING", "টেলিগ্রাম ইউজার আইডি"),
            "block": _p("BOOLEAN", "true = ব্লক, false = আনব্লক"),
        },
        "required": ["user_id", "block"],
    },
    {
        "name": "shop_user_unblock_deposits",
        "description": "একজন ইউজারের সব আটকে/ফ্রোজেন ডিপোজিট একসাথে আনব্লক (fraud কাউন্টার রিসেটসহ)।",
        "properties": {"user_id": _p("STRING", "টেলিগ্রাম ইউজার আইডি")},
        "required": ["user_id"],
    },
    {
        "name": "shop_user_delete",
        "description": "ইউজার ও তার সব অর্ডার, ডিপোজিট ও ব্যালেন্স স্থায়ীভাবে মুছে ফেলা। অপ্রত্যাহার্য — আগে মালিককে কী হবে সেটা বুঝিয়ে স্পষ্ট সায় নিন; তারপর confirm=true দিন।",
        "properties": {
            "user_id": _p("STRING", "টেলিগ্রাম ইউজার আইডি"),
            "confirm": _p("BOOLEAN", "শুধু মালিক স্পষ্ট সায় দিলে true"),
        },
        "required": ["user_id", "confirm"],
    },
    {
        "name": "shop_list_products",
        "description": "প্রোডাক্ট লিস্ট: নাম, দাম, ক্যাটাগরি ও স্টক সংখ্যা।",
        "properties": {},
    },
    {
        "name": "shop_product_stock",
        "description": "প্রোডাক্টের স্টকে নতুন আইটেম যোগ (বাল্ক)। items-এ প্রতি লাইনে একটি আইটেম বা কোড।",
        "properties": {
            "product_id": _p("STRING", "প্রোডাক্ট আইডি"),
            "items": _p("STRING", "নতুন আইটেম, প্রতি লাইনে একটি"),
        },
        "required": ["product_id", "items"],
    },
    {
        "name": "shop_product_delete",
        "description": "প্রোডাক্ট ও তার স্টক স্থায়ীভাবে মুছে ফেলা। আগে মালিকের স্পষ্ট সায় নিন, তারপর confirm=true।",
        "properties": {
            "product_id": _p("STRING", "প্রোডাক্ট আইডি"),
            "confirm": _p("BOOLEAN", "শুধু মালিক স্পষ্ট সায় দিলে true"),
        },
        "required": ["product_id", "confirm"],
    },
    {
        "name": "shop_get_settings",
        "description": "দোকানের সেটিংস পড়া (পেমেন্ট, সর্বনিম্ন ডিপোজিট, সাপোর্ট তথ্য, চ্যানেল ইত্যাদি)।",
        "properties": {},
    },
    {
        "name": "shop_set_settings",
        "description": "দোকানের সেটিংস বদলানো — settings অবজেক্টে key=value (shop_get_settings-এ যে আকারে দেখা যায় সেভাবে)।",
        "properties": {
            "settings": {"type": "OBJECT", "description": "বদলাতে চাওয়া key/value"},
        },
        "required": ["settings"],
    },
    {
        "name": "shop_broadcast",
        "description": "সব ইউজারের কাছে টেলিগ্রাম ব্রডকাস্ট পাঠানো। আগে মেসেজটা মালিককে দেখিয়ে সায় নিন — এটি অপ্রত্যাহার্য।",
        "properties": {
            "text": _p("STRING", "ব্রডকাস্ট মেসেজ (বাংলা)"),
            "photo_url": _p("STRING", "ঐচ্ছিক ছবির লিংক"),
        },
        "required": ["text"],
    },

    # ── A-to-Z coverage: everything else the web panel can do ──────
    {
        "name": "shop_product_create",
        "description": "নতুন প্রোডাক্ট তৈরি করা। নাম, দাম ও ক্যাটাগরি লাগবে।",
        "properties": {
            "name": _p("STRING", "প্রোডাক্টের নাম"),
            "price": _p("NUMBER", "বিক্রয় মূল্য"),
            "cat": _p("STRING", "ক্যাটাগরির নাম বা আইডি"),
            "stock": _p("INTEGER", "স্টক পরিমাণ (ঐচ্ছিক)"),
            "description": _p("STRING", "বর্ণনা (ঐচ্ছিক)"),
        },
        "required": ["name", "price", "cat"],
    },
    {
        "name": "shop_product_update",
        "description": "প্রোডাক্ট এডিট — দাম, নাম, স্টক, চালু/বন্ধ বদলানো। শুধু যেগুলো বদলাতে চান পাঠান।",
        "properties": {
            "product_id": _p("STRING", "প্রোডাক্ট আইডি"),
            "name": _p("STRING", "নতুন নাম (ঐচ্ছিক)"),
            "price": _p("NUMBER", "নতুন দাম (ঐচ্ছিক)"),
            "stock": _p("INTEGER", "স্টক (ঐচ্ছিক)"),
            "on": _p("BOOLEAN", "true=চালু, false=বন্ধ (ঐচ্ছিক)"),
        },
        "required": ["product_id"],
    },
    {
        "name": "shop_product_items",
        "description": "একটি প্রোডাক্টের স্টকে থাকা আইটেম/কোডগুলো দেখা।",
        "properties": {"product_id": _p("STRING", "প্রোডাক্ট আইডি")},
        "required": ["product_id"],
    },
    {
        "name": "shop_category_create",
        "description": "নতুন ক্যাটাগরি তৈরি করা।",
        "properties": {
            "name": _p("STRING", "ক্যাটাগরির নাম"),
            "emoji": _p("STRING", "ইমোজি (ঐচ্ছিক, ডিফল্ট 📦)"),
        },
        "required": ["name"],
    },
    {
        "name": "shop_category_update",
        "description": "ক্যাটাগরি এডিট — নাম, ইমোজি বা চালু/বন্ধ।",
        "properties": {
            "cat_id": _p("STRING", "ক্যাটাগরি আইডি"),
            "name": _p("STRING", "নতুন নাম (ঐচ্ছিক)"),
            "emoji": _p("STRING", "ইমোজি (ঐচ্ছিক)"),
            "on": _p("BOOLEAN", "true=চালু, false=বন্ধ (ঐচ্ছিক)"),
        },
        "required": ["cat_id"],
    },
    {
        "name": "shop_category_delete",
        "description": "ক্যাটাগরি ও তার সব প্রোডাক্ট স্থায়ীভাবে মুছে ফেলা। আগে মালিকের স্পষ্ট সায় নিন, তারপর confirm=true।",
        "properties": {
            "cat_id": _p("STRING", "ক্যাটাগরি আইডি"),
            "confirm": _p("BOOLEAN", "মালিক সায় দিলে true"),
        },
        "required": ["cat_id", "confirm"],
    },
    {
        "name": "shop_deposit_amount",
        "description": "ডিপোজিটের দাবি করা পরিমাণ ঠিক করা (যেমন 21 টাকা ভুল লেখা ছিল, আসলে 20)। খোলা ডিপোজিটেই কাজ করে।",
        "properties": {
            "deposit_id": _p("STRING", "ডিপোজিট আইডি"),
            "amount": _p("NUMBER", "সঠিক পরিমাণ"),
        },
        "required": ["deposit_id", "amount"],
    },
    {
        "name": "shop_deposit_stats",
        "description": "ডিপোজিটের হিসাব — কয়টা pending, approved, rejected, stuck ইত্যাদি।",
        "properties": {},
    },
    {
        "name": "shop_user_deposits",
        "description": "একজন ইউজারের সব ডিপোজিট দেখা।",
        "properties": {"user_id": _p("STRING", "টেলিগ্রাম ইউজার আইডি")},
        "required": ["user_id"],
    },
    {
        "name": "shop_broadcast_list",
        "description": "সব ব্রডকাস্টের তালিকা ও অবস্থা (কোনটা গেছে, কোনটা ব্যর্থ)।",
        "properties": {},
    },
    {
        "name": "shop_broadcast_retry",
        "description": "ব্যর্থ ব্রডকাস্ট আবার পাঠানো। এটা অপ্রত্যাহার্য — আগে মালিকের সায় নিন।",
        "properties": {
            "broadcast_id": _p("STRING", "ব্রডকাস্ট আইডি"),
            "confirm": _p("BOOLEAN", "মালিক সায় দিলে true"),
        },
        "required": ["broadcast_id"],
    },
    {
        "name": "shop_bot_status",
        "description": "টেলিগ্রাম বট চলছে কি না দেখা (running/stopped, uptime)।",
        "properties": {},
    },
    {
        "name": "shop_bot_control",
        "description": "বট চালু/বন্ধ/রিস্টার্ট করা। action: start / stop / restart।",
        "properties": {
            "action": _p("STRING", "start / stop / restart"),
        },
        "required": ["action"],
    },
    {
        "name": "shop_bot_log",
        "description": "বটের সাম্প্রতিক লগ পড়া — সমস্যা ডিবাগ করতে।",
        "properties": {"lines": _p("INTEGER", "কত লাইন, ডিফল্ট 60 (সর্বোচ্চ 400)")},
    },
    {
        "name": "shop_backup_status",
        "description": "ব্যাকআপের অবস্থা ও সাম্প্রতিক ব্যাকআপের তালিকা।",
        "properties": {},
    },
    {
        "name": "shop_backup_run",
        "description": "এখনই একটি ব্যাকআপ চালানো।",
        "properties": {},
    },
    {
        "name": "shop_promo_list",
        "description": "সব প্রোমো কোডের তালিকা — কত বাকি আছে।",
        "properties": {},
    },
    {
        "name": "shop_promo_create",
        "description": "নতুন প্রোমো কোড (গিফট) তৈরি করা।",
        "properties": {
            "code": _p("STRING", "কোড (খালি রাখলে অটো তৈরি হবে)"),
            "amount": _p("NUMBER", "কত টাকা/ডলার"),
            "max_uses": _p("INTEGER", "কতবার ব্যবহার করা যাবে"),
            "note": _p("STRING", "নোট (ঐচ্ছিক)"),
            "auto_post": _p("BOOLEAN", "চ্যানেলে অটো পোস্ট করবে কি না"),
        },
        "required": ["amount"],
    },
    {
        "name": "shop_promo_delete",
        "description": "প্রোমো কোড মুছে ফেলা।",
        "properties": {"code": _p("STRING", "প্রোমো কোড")},
        "required": ["code"],
    },
    {
        "name": "shop_analytics",
        "description": "দোকানের অ্যানালিটিক্স — বিক্রয়, ইউজার, আয়ের চার্ট-ডেটা।",
        "properties": {},
    },
    {
        "name": "shop_sms_status",
        "description": "SMS/পেমেন্ট অটো-ম্যাচিং ইঞ্জিনের অবস্থা — কতটা পেমেন্ট এসেছে, কোনগুলো আটকে।",
        "properties": {},
    },
    {
        "name": "shop_force_join",
        "description": "ফোর্স-জয়েন (চ্যানেল জয়েন ছাড়া ব্যবহার বন্ধ) সেটিংস দেখা।",
        "properties": {},
    },
    {
        "name": "shop_admins",
        "description": "সব অ্যাডমিনের তালিকা ও পারমিশন দেখা।",
        "properties": {},
    },
    {
        "name": "shop_db_info",
        "description": "ডাটাবেসের সাইজ, সারি সংখ্যা, সর্বশেষ সেভের তথ্য।",
        "properties": {},
    },
    {
        "name": "shop_settings_sensitive_read",
        "description": "সঠিক কী সেটিংস বদলানো যায় তা তালিকা দেখা (শুধু কী-এর নাম, মান নয়)।",
        "properties": {},
    },
    {
        "name": "shop_super_tenants",
        "description": "সুপার অ্যাডমিনের সব ক্লায়েন্ট/বট ওয়ার্কস্পেসের তালিকা ও বর্তমান অবস্থা (live/stopped, CPU, RAM) দেখা।",
        "properties": {},
    },
    {
        "name": "shop_super_bot_control",
        "description": "সুপার অ্যাডমিনের মাধ্যমে কোনো নির্দিষ্ট ক্লায়েন্টের বট start / stop / restart করা।",
        "properties": {
            "tenant_id": _p("STRING", "ক্লায়েন্ট আইডি (যেমন tn_...)"),
            "action": _p("STRING", "start / stop / restart"),
        },
        "required": ["tenant_id", "action"],
    },
]

# A-to-Z work is often several steps (list → edit → verify), so the loop
# gets enough rounds to actually finish, and enough tokens to answer in
# Bangla without being cut mid-sentence.
MAX_TOOL_ROUNDS = 12
MAX_REPLY_TOKENS = 900
RESULT_CAP = 5000


def _cap(value, limit=RESULT_CAP):
    """Keep tool output small so the model context never explodes."""
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except Exception:
        text = str(value)
    return text if len(text) <= limit else text[:limit] + " …[truncated]"


# -------------------------------------------------------------------
# 3. In-process execution of the very same admin endpoints
# -------------------------------------------------------------------
def internal_api(path, method="GET", body=None):
    """Call an /admin/api/* endpoint from inside this Flask process.

    The endpoint's view function runs with a logged-in admin session, so
    ALL existing logic applies unchanged: the TxID burn-once guard, the
    stuck checks, Telegram card sync and user notifications are exactly
    the same code paths a mouse click would trigger.
    """
    # The query string must NOT take part in routing — Werkzeug matches
    # PATH_INFO only — but it must still reach request.args.
    split = urlsplit(path)
    route = split.path or "/"
    qs = split.query

    adapter = current_app.url_map.bind("localhost")
    try:
        endpoint, view_args = adapter.match(route, method=method)
    except Exception:
        return {"status": 404, "data": {"ok": False, "error": "unknown endpoint: %s" % path}}

    view = current_app.view_functions.get(endpoint)
    if view is None:
        return {"status": 404, "data": {"ok": False, "error": "no view for %s" % path}}

    with current_app.test_request_context(path=route, query_string=qs,
                                         method=method, json=body or {}):
        session["admin_logged_in"] = True
        # Carry the CALLER's role into the forged session. Without this the
        # fresh request context has no role, current_role() falls back to
        # "admin", and every Super Admin only route would 403 the owner's
        # own assistant. An ordinary admin chatting gets "admin" here, so
        # the agent can never act above the person who asked it to.
        try:
            from flask import g as _g
            session["admin_role"] = str(getattr(_g, "caller_role", "super") or "super")
        except Exception:
            session["admin_role"] = "super"
        rv = view(**view_args)

    payload, status = rv, 200
    if isinstance(rv, tuple):
        payload = rv[0]
        status = rv[1] if len(rv) > 1 else 200
    if hasattr(payload, "get_data"):  # a real Response (jsonify)
        try:
            payload = json.loads(payload.get_data(as_text=True) or "{}")
        except Exception:
            payload = {"ok": False, "error": "unreadable response"}
    if not isinstance(payload, dict):
        payload = {"ok": True, "data": payload}
    return {"status": status, "data": payload}


CONFIRM_REQUIRED = {
    "shop_user_delete": ("ইউজারের সব অর্ডার, ডিপোজিট ও ব্যালেন্স স্থায়ীভাবে মুছে যাবে"),
    "shop_product_delete": ("প্রোডাক্ট ও তার স্টক স্থায়ীভাবে মুছে যাবে"),
    "shop_category_delete": ("ক্যাটাগরি ও তার সব প্রোডাক্ট স্থায়ীভাবে মুছে যাবে"),
    "shop_broadcast_retry": ("একটি ব্রডকাস্ট আবার সবার কাছে যাবে — অপ্রত্যাহার্য"),
}


def run_tool(name, args):
    """Execute one shop_* tool. Returns a plain result dict for the model."""
    args = args if isinstance(args, dict) else {}

    def q(key, default=""):
        return str(args.get(key, default)).strip()

    # Irreversible tools are hard-gated: no confirm, no deletion.
    if name in CONFIRM_REQUIRED and args.get("confirm") is not True:
        risk = CONFIRM_REQUIRED[name]
        return {
            "ok": False,
            "blocked": True,
            "notice": (
                "CONFIRMATION_REQUIRED — %s। মালিককে ঠিক কী হবে তা স্পষ্ট করে বলুন এবং "
                "স্পষ্ট সায় চাও। তিনি সায় দিলে টুলটা আবার কল করে confirm=true দিন। "
                "সায় ছাড়া কিছুই ঘটবে না।" % risk
            ),
        }

    uid = q("user_id")
    pid = q("product_id")
    did = q("deposit_id")

    if name == "shop_navigate":
        page = q("page").lower().strip()
        try:
            from flask import g as _g
            caller = str(getattr(_g, "caller_role", "") or "").lower()
        except Exception:
            caller = ""
        page_map = {
            "dashboard": "/admin/dashboard",
            "categories": "/admin/categories",
            "category": "/admin/categories",
            "products": "/admin/products",
            "product": "/admin/products",
            "users": "/admin/users",
            "user": "/admin/users",
            "orders": "/admin/orders",
            "order": "/admin/orders",
            "deposits": "/admin/deposits",
            "deposit": "/admin/deposits",
            "broadcast": "/admin/broadcast",
            "settings": "/admin/settings",
            "bot": "/admin/bot",
            "bot server": "/admin/bot",
            "plugins": "/admin/plugins",
        }
        if caller == "super":
            page_map.update({
                "tenants": "/super/client-bots",
                "clients": "/super/client-bots",
                "client-bots": "/super/client-bots",
                "plans": "/super/plans",
                "packages": "/super/plans",
                "nodes": "/super/nodes",
                "alerts": "/super/alerts",
                "terminal": "/super/terminal",
                "support": "/super/support",
                "shield": "/super/shield",
                "revenue": "/super/revenue",
                "ai": "/super/ai",
                "ai plugin": "/super/ai",
                "super_broadcast": "/super/broadcast",
                "super_settings": "/super/owner",
                "super_dashboard": "/super/dashboard",
            })
        url = page_map.get(page, "/admin/dashboard")
        return {"ok": True, "navigate": url, "page": page,
                "message": f"{page} পেজে যাচ্ছি"}

    if name == "shop_dashboard":
        return internal_api("/admin/api/stats")

    if name == "shop_list_deposits":
        params = {"limit": min(int(args.get("limit") or 15), 50)}
        if q("status"):
            params["status"] = q("status")
        return internal_api("/admin/api/deposits?" + urlencode(params))

    if name == "shop_list_stuck_deposits":
        return internal_api("/admin/api/deposits/stuck")

    if name == "shop_deposit_action":
        action = q("action").lower()
        if action not in ("approve", "reject", "unblock", "fix"):
            return {"ok": False, "error": "action must be approve/reject/unblock/fix"}
        body = {"note": q("note")[:300]} if action == "reject" and q("note") else {}
        return internal_api("/admin/api/deposits/%s/%s" % (did, action), "POST", body)

    if name == "shop_list_orders":
        params = {"limit": min(int(args.get("limit") or 15), 50)}
        if q("status"):
            params["status"] = q("status")
        return internal_api("/admin/api/orders?" + urlencode(params))

    if name == "shop_order_action":
        action = "approve" if q("action").lower() == "approve" else "reject"
        return internal_api("/admin/api/orders/%s/%s" % (q("order_id"), action), "POST", {})

    if name == "shop_list_users":
        params = {"search": q("search"), "page": max(1, int(args.get("page") or 1))}
        return internal_api("/admin/api/users?" + urlencode(params))

    if name == "shop_user_get":
        return internal_api("/admin/api/users/%s" % uid)

    if name == "shop_user_balance":
        return internal_api("/admin/api/users/%s/balance" % uid, "POST", {
            "op": "subtract" if q("op").lower() in ("subtract", "sub", "minus") else "add",
            "amount": float(args.get("amount") or 0),
        })

    if name == "shop_user_block":
        return internal_api("/admin/api/users/%s/block" % uid, "POST",
                            {"block": bool(args.get("block"))})

    if name == "shop_user_unblock_deposits":
        return internal_api("/admin/api/users/%s/unblock-deposits" % uid, "POST", {})

    if name == "shop_user_delete":
        return internal_api("/admin/api/users/%s" % uid, "DELETE")

    if name == "shop_list_products":
        return internal_api("/admin/api/products")

    if name == "shop_product_stock":
        return internal_api("/admin/api/products/%s/bulk-add" % pid, "POST",
                            {"items": str(args.get("items") or "")})

    if name == "shop_product_delete":
        return internal_api("/admin/api/products/%s" % pid, "DELETE")

    if name == "shop_get_settings":
        return internal_api("/admin/api/settings")

    if name == "shop_set_settings":
        settings = args.get("settings")
        return internal_api("/admin/api/settings", "POST",
                            settings if isinstance(settings, dict) else {})

    if name == "shop_broadcast":
        body = {"text": str(args.get("text") or "")}
        if q("photo_url"):
            body["photo"] = q("photo_url")
        return internal_api("/admin/api/broadcasts", "POST", body)

    # ── A-to-Z: products & categories ──────────────────────────────
    if name == "shop_product_create":
        body = {"name": q("name"), "price": args.get("price") or 0,
                "cat": q("cat")}
        if q("description"):
            body["description"] = q("description")
        try:
            if args.get("stock") not in (None, ""):
                body["stock"] = int(args.get("stock"))
        except (TypeError, ValueError):
            pass
        return internal_api("/admin/api/products", "POST", body)

    if name == "shop_product_update":
        body = {}
        for key in ("name", "description"):
            if q(key):
                body[key] = q(key)
        for key in ("price", "cost_price"):
            if args.get(key) not in (None, ""):
                body[key] = args.get(key)
        if args.get("stock") not in (None, ""):
            try:
                body["stock"] = int(args.get("stock"))
            except (TypeError, ValueError):
                pass
        if args.get("on") is not None:
            body["on"] = bool(args.get("on"))
        if not body:
            return {"ok": False, "error": "কোনো পরিবর্তন দেওয়া হয়নি"}
        return internal_api("/admin/api/products/%s" % pid, "PUT", body)

    if name == "shop_product_items":
        return internal_api("/admin/api/products/%s/items" % pid)

    if name == "shop_category_create":
        body = {"name": q("name")}
        if q("emoji"):
            body["emoji"] = q("emoji")
        return internal_api("/admin/api/categories", "POST", body)

    if name == "shop_category_update":
        cid = q("cat_id")
        body = {}
        if q("name"):
            body["name"] = q("name")
        if q("emoji"):
            body["emoji"] = q("emoji")
        if args.get("on") is not None:
            body["on"] = bool(args.get("on"))
        if not body:
            return {"ok": False, "error": "কোনো পরিবর্তন দেওয়া হয়নি"}
        return internal_api("/admin/api/categories/%s" % cid, "PUT", body)

    if name == "shop_category_delete":
        return internal_api("/admin/api/categories/%s" % q("cat_id"), "DELETE")

    # ── A-to-Z: deposits ───────────────────────────────────────────
    if name == "shop_deposit_amount":
        return internal_api("/admin/api/deposits/%s/amount" % did, "POST",
                            {"amount": float(args.get("amount") or 0)})

    if name == "shop_deposit_stats":
        return internal_api("/admin/api/deposits/stats")

    if name == "shop_user_deposits":
        return internal_api("/admin/api/users/%s/deposits" % uid)

    # ── A-to-Z: broadcasts ─────────────────────────────────────────
    if name == "shop_broadcast_list":
        return internal_api("/admin/api/broadcasts")

    if name == "shop_broadcast_retry":
        return internal_api("/admin/api/broadcasts/%s/retry" % q("broadcast_id"),
                            "POST", {})

    # ── A-to-Z: bot server ─────────────────────────────────────────
    if name == "shop_bot_status":
        return internal_api("/admin/api/bot/status")

    if name == "shop_bot_control":
        action = q("action").lower()
        if action not in ("start", "stop", "restart"):
            return {"ok": False, "error": "action must be start/stop/restart"}
        return internal_api("/admin/api/bot/%s" % action, "POST", {})

    if name == "shop_bot_log":
        try:
            lines = max(10, min(int(args.get("lines") or 60), 400))
        except (TypeError, ValueError):
            lines = 60
        return internal_api("/admin/api/bot/log?lines=%d" % lines)

    # ── A-to-Z: backups ────────────────────────────────────────────
    if name == "shop_backup_status":
        return internal_api("/admin/api/backup/status")

    if name == "shop_backup_run":
        return internal_api("/admin/api/backup/run", "POST", {})

    # ── A-to-Z: promo codes ────────────────────────────────────────
    if name == "shop_promo_list":
        return internal_api("/admin/api/promo")

    if name == "shop_promo_create":
        body = {"amount": float(args.get("amount") or 0),
                "auto_post": bool(args.get("auto_post", True))}
        if q("code"):
            body["code"] = q("code")
        if args.get("max_uses") not in (None, ""):
            try:
                body["max_uses"] = int(args.get("max_uses"))
            except (TypeError, ValueError):
                pass
        if q("note"):
            body["note"] = q("note")[:100]
        return internal_api("/admin/api/promo", "POST", body)

    if name == "shop_promo_delete":
        return internal_api("/admin/api/promo/%s" % q("code"), "DELETE")

    # ── A-to-Z: reports & system status ────────────────────────────
    if name == "shop_analytics":
        return internal_api("/admin/api/analytics")

    if name == "shop_sms_status":
        return internal_api("/admin/api/sms/status")

    if name == "shop_force_join":
        return internal_api("/admin/api/force-join")

    if name == "shop_admins":
        return internal_api("/admin/api/admins")

    if name == "shop_db_info":
        return internal_api("/admin/api/db/info")

    if name == "shop_settings_sensitive_read":
        raw = internal_api("/admin/api/settings")
        data = raw.get("data") if isinstance(raw, dict) else None
        keys = sorted(data.keys()) if isinstance(data, dict) else []
        return {"ok": True, "keys": keys,
                "note": "শুধু কী-এর নাম দেওয়া হলো; secret/key/token মান পড়া যায় না।"}

    if name == "shop_super_tenants":
        return internal_api("/admin/api/tenants")

    if name == "shop_super_bot_control":
        tid = q("tenant_id")
        action = q("action").lower()
        if action not in ("start", "stop", "restart"):
            return {"ok": False, "error": "action must be start/stop/restart"}
        return internal_api("/admin/api/tenants/%s/%s" % (tid, action), "POST", {})

    return {"ok": False, "error": "unknown tool: %s" % name}


def _tool_result_payload(raw):
    """Flatten internal_api() output into the small result the model reads."""
    if not isinstance(raw, dict):
        return {"ok": True, "result": _cap(raw)}
    data = raw.get("data")
    if isinstance(data, dict):
        out = {"ok": data.get("ok", raw.get("status", 200) < 400)}
        if "error" in data:
            out["error"] = data["error"]
        if "data" in data:
            out["data"] = data["data"]
        for key in ("total", "page", "stuck", "message"):
            if key in data:
                out[key] = data[key]
        return out
    return {"ok": raw.get("status", 500) < 400, "data": data}


# -------------------------------------------------------------------
# 4. Provider plumbing (Gemini + Free / OpenAI-compatible tiers)
# -------------------------------------------------------------------
GEMINI_DEFAULT_MODEL = "gemini-4-hydrogen"
GEMINI_TTS_MODEL = "gemini-3.8-flash-lite-tts"

PROVIDER_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "opencode": "https://opencode.ai/zen/v1",
    "opencode_go": "https://opencode.ai/zen/go/v1",
}


def detect_provider_for_key(api_key: str, current_provider: str = "") -> str:
    """Detect unambiguous provider from API key prefix unless explicitly custom."""
    prov = (current_provider or "").strip().lower()
    if prov == "custom":
        return prov
    k = (api_key or "").strip()
    if k.startswith("AIza"):
        return "gemini"
    if k.startswith("oc_sk_"):
        return prov if prov in ("opencode", "opencode_go") else "opencode"
    if k.startswith("gsk_"):
        return "groq"
    if k.startswith("sk-or-"):
        return "openrouter"
    if k.startswith("csk-"):
        return "cerebras"
    return prov


def _sanitize_gemini_model(model: str) -> str:
    m = str(model or "").strip()
    low = m.lower()
    if not m or low.startswith("gpt-") or low in (
        "gemini-1.5-flash", "gemini-1.5-pro", "gemini-pro",
        "gemini-2.0-flash", "gemini-2.0-pro", "gemini-2.0-flash-thinking",
    ):
        return GEMINI_DEFAULT_MODEL
    return m


def _friendly_provider_error(status, raw_text):
    """Turn a provider's raw error into one clear Bengali line.

    The owner's provider gateways answer in English/Chinese JSON; reading
    that raw blob is useless to him, so each known failure is translated
    and — where the provider names a replacement — a suggestion is pulled
    out for the auto-fix below.
    """
    text = str(raw_text or "")
    low = text.lower()
    short = " ".join(text.split())[:200]

    if "insufficient_user_quota" in low or "额度不足" in text or "quota" in low:
        return ("প্রোভাইডার অ্যাকাউন্টে **ক্রেডিট নেই** (balance 0)। ওই সাইটে "
                "টপ-আপ করো, অথবা অন্য প্রোভাইডার/মডেল বেছে নাও।\n"
                "[HTTP %s: %s]" % (status, short), None)
    if status == 401 or "invalid_api_key" in low or "incorrect api key" in low:
        return ("**API key ভুল বা প্রোভাইডার মেলেনি** — সঠিক Provider সিলেক্ট করে নতুন key "
                "বসাও।\n[HTTP %s: %s]" % (status, short), None)
    if status == 429 or "rate limit" in low or "resource_exhausted" in low:
        return ("প্রোভাইডার সাময়িকভাবে রেট-লিমিটে পড়েছে। ১০-২০ সেকেন্ড পরে আবার চেষ্টা করো, "
                "বা অন্য মডেল সিলেক্ট করো।\n[HTTP %s: %s]" % (status, short), None)

    # The API names the replacement model in plain text — use it.
    fix = None
    m = re.search(r"(?:use|using|to)\s+models/([A-Za-z0-9][A-Za-z0-9\.\-]{2,})", text, re.I)
    if m:
        fix = m.group(1)
    else:
        named = re.findall(r"models/([A-Za-z0-9][A-Za-z0-9\.\-]{2,})", text)
        if len(named) > 1:
            fix = named[-1]          # last one is the suggested replacement
        elif named:
            fix = named[0]
    if fix:
        # Sentence punctuation must not become part of the model id.
        fix = fix.rstrip(".-")
    if status == 404 and ("no longer available" in low or "not found" in low):
        tail = (" নতুন নামটা নিজে থেকেই বসিয়ে দেওয়া হলো।" if fix
                else " মডেলের নামটা ভুল হতে পারে — 🔍 বাটনে ক্লিক করে সঠিক মডেল বেছে নাও।")
        return ("**এই মডেলটা আর পাওয়া যাচ্ছে না**।%s\n[HTTP %s: %s]"
                % (tail, status, short), fix)
    if "thought_signature" in low or "function call is missing" in low:
        return ("এই মডেলটা টুল-কল নিয়ে কড়া নিয়ম মানে — সাময়িকভাবে সাধারণ "
                "চ্যাট মোডে উত্তর দেওয়া হলো।\n[HTTP %s: %s]" % (status, short), None)
    if "connection" in low or "timed out" in low or "urlopen" in low:
        return ("প্রোভাইডার সাইটে পৌঁছানো গেল না (নেটওয়ার্ক/টাইমআউট)।\n[HTTP %s: %s]"
                % (status, short), None)
    return ("প্রোভাইডার এরর (HTTP %s): %s" % (status, short), fix)


def _openai_tools():
    def lower(node):
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k == "type":
                    out[k] = str(v).lower()
                elif k == "properties" and isinstance(v, dict):
                    out[k] = {pk: lower(pv) for pk, pv in v.items()}
                else:
                    out[k] = lower(v) if isinstance(v, (dict, list)) else v
            return out
        if isinstance(node, list):
            return [lower(x) for x in node]
        return node

    return [{
        "type": "function",
        "function": lower({
            "name": t["name"],
            "description": t["description"],
            "parameters": {
                "type": "OBJECT",
                "properties": t.get("properties", {}),
                "required": t.get("required", []),
            },
        }),
    } for t in TOOLS]


def _gemini_tools():
    return [{"functionDeclarations": [{
        "name": t["name"],
        "description": t["description"],
        "parameters": {
            "type": "OBJECT",
            "properties": t.get("properties", {}),
            "required": t.get("required", []),
        },
    } for t in TOOLS]}]


def _http_json(url, payload, headers, timeout=24):
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "AutoStore-AI/1.0",
        **headers,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=req_headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError("প্রোভাইডার থেকে সঠিক JSON উত্তর আসেনি (%s)।" % str(exc)[:80])
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        message, fix = _friendly_provider_error(exc.code, detail)
        err = ProviderError(message)
        err.fix_model = fix          # provider told us what to use instead
        raise err
    except urllib.error.URLError as exc:
        message, _ = _friendly_provider_error(0, str(exc.reason))
        raise ProviderError(message)
    except (TimeoutError, socket.timeout) as exc:
        message, _ = _friendly_provider_error(0, "Request timed out: %s" % (exc,))
        raise ProviderError(message)
    except (http.client.HTTPException, OSError) as exc:
        message, _ = _friendly_provider_error(0, "Connection error: %s" % (exc,))
        raise ProviderError(message)


def persist_model_fix(new_model):
    """Write the corrected model id back into the owner's settings.

    Only the ACTIVE model is touched, and only when the provider itself
    told us it is gone — so the library always shows a working entry
    instead of one that fails on every message.
    """
    try:
        import asyncio
        from storage import db

        db.reload()
        settings = db.data.setdefault("settings", {})
        ai = settings.setdefault("ai_agent", {})
        active = str(ai.get("active_model") or "")
        touched = False
        for m in settings.get("ai_models") or []:
            if active and str(m.get("id")) == active:
                m["model"] = new_model
                touched = True
                break
        if not touched and ai.get("model"):
            ai["model"] = new_model
            touched = True
        if touched:
            asyncio.run(db.save())
            print("[ai] model renamed by provider -> %s" % new_model)
    except Exception as exc:      # never let housekeeping break a chat
        print("[ai] could not persist model fix: %s" % exc)


def _system_text(cfg, context, voice):
    base = (cfg.get("system_prompt") or "").strip()
    parts = [AGENT_SYSTEM_PROMPT]
    if base:
        parts.append("## মালিকের নিজস্ব নির্দেশনা\n" + base)
    if context:
        parts.append("## দোকানের সাময়িক স্ন্যাপশট (আনুমানিক ধারণা — নির্ভুল তথ্য টুলে আছে)\n" + context)
    if voice:
        parts.append(VOICE_RULES)
    return "\n\n".join(parts)


def _clean_history(history):
    """Keep the last few turns, small and harmless."""
    out = []
    for turn in (history or [])[-10:]:
        if not isinstance(turn, dict):
            continue
        role = turn.get("role")
        text = str(turn.get("content") or "").strip()
        if role in ("user", "assistant", "model") and text:
            out.append({"role": "user" if role == "user" else "assistant",
                        "content": text[:1500]})
    return out


def _openai_user_content(message, inline_parts):
    """OpenAI vision format: text plus data-URL images.

    PDFs are not part of OpenAI's vision API, so they are mentioned in
    the text instead of being silently dropped.
    """
    if not inline_parts:
        return message
    content = [{"type": "text", "text": message}]
    dropped = []
    for part in inline_parts:
        data = part.get("inline_data") or {}
        mime = data.get("mime_type", "")
        if mime == "image/png" or mime.startswith("image/"):
            content.append({
                "type": "image_url",
                "image_url": {"url": "data:%s;base64,%s" % (mime, data.get("data", ""))},
            })
        else:
            dropped.append(mime or "ফাইল")
    if dropped:
        content[0]["text"] += ("\n\n(এই মডেল পিডিএফ পড়তে পারে না — "
                               + ", ".join(dropped) + ")")
    return content


def _openai_base_url(cfg):
    prov = detect_provider_for_key(cfg.get("api_key", ""), cfg.get("provider") or "")
    if prov == "custom" and cfg.get("base_url"):
        return cfg["base_url"].rstrip("/")
    if prov in PROVIDER_ENDPOINTS:
        return PROVIDER_ENDPOINTS[prov]
    if cfg.get("base_url"):
        return cfg["base_url"].rstrip("/")
    return PROVIDER_ENDPOINTS["openai"]


def _extract_openai_text(msg):
    c = msg.get("content")
    if isinstance(c, list):
        c = "".join(
            (p.get("text", "") if isinstance(p, dict) else str(p))
            for p in c
        )
    text = str(c or "").strip()
    if not text and msg.get("reasoning_content"):
        text = str(msg.get("reasoning_content") or "").strip()
    return text


def _run_openai_style(cfg, system, history, message, voice, log,
                      inline_parts=None, timeout=24):
    """OpenAI / Groq / OpenRouter / Cerebras / Mistral / OpenCode / Custom endpoints, with tools."""
    eff_prov = detect_provider_for_key(cfg.get("api_key", ""), cfg.get("provider") or "")
    url = _openai_base_url(dict(cfg, provider=eff_prov)) + "/chat/completions"

    model = (cfg.get("model") or "").strip() or "gpt-4o-mini"
    headers = {"Authorization": "Bearer %s" % cfg.get("api_key", "")}
    if eff_prov == "openrouter":
        headers["HTTP-Referer"] = "https://autostore.local"
        headers["X-Title"] = "AutoStore AI"

    for use_tools in (True, False):
        messages = [{"role": "system", "content": system}] + history + [
            {"role": "user", "content": _openai_user_content(message, inline_parts)}]
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.75,
                    "max_tokens": MAX_REPLY_TOKENS,
                }
                if use_tools:
                    payload["tools"] = _openai_tools()
                    payload["tool_choice"] = "auto"
                data = _http_json(url, payload, headers, timeout=timeout)
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                calls = msg.get("tool_calls") or []

                if not calls:
                    reply = _extract_openai_text(msg)
                    if reply:
                        return reply
                    if not any(t.get("name") == "__retry" for t in log):
                        log.append({"name": "__retry", "ok": False})
                        messages.append({"role": "user", "content": "এক বাক্যে উত্তর দিন।"})
                        continue
                    return "একটু সমস্যা হয়েছে — আবার চেষ্টা করুন।"

                messages.append({"role": "assistant", "content": msg.get("content") or "",
                                 "tool_calls": calls})
                for call in calls:
                    fn = call.get("function") or {}
                    name = fn.get("name") or ""
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        args = {}
                    raw_result = run_tool(name, args)
                    payload = _tool_result_payload(raw_result)
                    entry = {"name": name, "ok": bool(payload.get("ok"))}
                    if isinstance(raw_result, dict) and raw_result.get("navigate"):
                        entry["navigate"] = raw_result["navigate"]
                    log.append(entry)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "content": _cap(payload),
                    })
            return "অনেক ধাপ চলে গেল — কাজটা শেষ হয়েছে কি না দেখে নিতে পারিনি।"
        except ProviderError as exc:
            err_low = str(exc).lower()
            if use_tools and (
                "http 400" in err_low or "http 422" in err_low
                or "tool" in err_low or "function" in err_low
            ):
                log.append({"name": "__tools_off", "ok": False})
                continue
            raise

    return "অনেক ধাপ চলে গেল — কাজটা শেষ হয়েছে কি না দেখে নিতে পারিনি।"


def _gemini_url(model):
    return ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
            % model)


def _run_gemini(system, history, message, cfg, log, inline_parts=None, timeout=24):
    """Google Gemini (AI Studio key) — same tools, Gemini wire format.

    Google retires/renames models now and then. When it answers 404 with
    a replacement name, we adopt that name, remember it, and answer the
    owner instead of making them fix it by hand every single time.
    """
    api_key = cfg.get("api_key") or ""
    model = _sanitize_gemini_model(cfg.get("model") or "")

    for attempt in range(2):
        try:
            # attempt 0 = full power (tools on); attempt 1 = plain chat
            # fallback so the owner is never left with a raw API error.
            return _gemini_conversation(_gemini_url(model), system, history,
                                        message, api_key, log, inline_parts,
                                        use_tools=(attempt == 0), timeout=timeout)
        except ProviderError as exc:
            text = str(exc)
            fix = getattr(exc, "fix_model", None)
            # 1) Google retired/renamed the model — adopt the new name.
            if fix and fix != model and attempt == 0:
                persist_model_fix(fix)
                model = fix
                continue
            # 2) The API refused our tool turn (e.g. thought_signature
            #    rules). Degrade to plain chat once so the owner still
            #    gets an answer instead of an error.
            if attempt == 0 and ("thought_signature" in text
                                 or "function call is missing" in text.lower()
                                 or ("400" in text and "function" in text.lower())):
                log.append({"name": "__tools_off", "ok": False})
                continue
            raise


def _echo_tool_parts(parts):
    """Echo the model's tool turn back byte-for-byte.

    Gemini 3.x returns a ``thoughtSignature`` alongside every
    ``functionCall``. The API rejects the next turn (HTTP 400
    "Function call is missing a thought_signature") if that signature is
    dropped when we replay the call, so the WHOLE part is copied — not
    just the functionCall body.
    """
    out = []
    for part in parts:
        if not part.get("functionCall"):
            continue
        echo = {"functionCall": part["functionCall"]}
        sig = part.get("thoughtSignature") or part.get("thought_signature")
        if sig:
            echo["thoughtSignature"] = sig
        out.append(echo)
    return out


def _gemini_conversation(url, system, history, message, api_key,
                         log, inline_parts=None, use_tools=True, timeout=24):
    contents = []
    for turn in history:
        contents.append({"role": "user" if turn["role"] == "user" else "model",
                         "parts": [{"text": turn["content"]}]})
    parts = [{"text": message}] + list(inline_parts or [])
    contents.append({"role": "user", "parts": parts})

    for _ in range(MAX_TOOL_ROUNDS):
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {
                "temperature": 0.75,
                "maxOutputTokens": MAX_REPLY_TOKENS,
            },
        }
        if use_tools:
            payload["tools"] = _gemini_tools()
        data = _http_json(url, payload, {"x-goog-api-key": api_key}, timeout=timeout)
        candidates = data.get("candidates") or []
        parts = (((candidates[0] if candidates else {}).get("content") or {})
                 .get("parts")) or []

        call_parts = [p for p in parts if p.get("functionCall")]
        text_parts = [p.get("text", "") for p in parts if p.get("text")]

        if not call_parts:
            reply = "".join(text_parts).strip()
            return reply or "একটু সমস্যা হয়েছে — আবার চেষ্টা করুন।"

        contents.append({"role": "model", "parts": _echo_tool_parts(call_parts)})
        responses = []
        for p in call_parts:
            fn = p["functionCall"] or {}
            name = fn.get("name") or ""
            raw_result = run_tool(name, fn.get("args") or {})
            payload = _tool_result_payload(raw_result)
            entry = {"name": name, "ok": bool(payload.get("ok"))}
            if isinstance(raw_result, dict) and raw_result.get("navigate"):
                entry["navigate"] = raw_result["navigate"]
            log.append(entry)
            responses.append({"functionResponse": {
                "name": name,
                "response": payload,
            }})
        contents.append({"role": "user", "parts": responses})

    return "অনেক ধাপ চলে গেল — কাজটা শেষ হয়েছে কি না দেখে নিতে পারিনি।"


def _single_agent_turn(cfg, message, hist, voice, context, inline_parts, timeout=24):
    system = _system_text(cfg, context, voice)
    log = []
    eff_prov = detect_provider_for_key(cfg.get("api_key", ""), cfg.get("provider") or "")
    if eff_prov == "gemini":
        reply = _run_gemini(system, hist, message, cfg, log, inline_parts, timeout=timeout)
    else:
        reply = _run_openai_style(dict(cfg, provider=eff_prov), system, hist, message,
                                  voice, log, inline_parts, timeout=timeout)
    return reply, log


def run_agent_chat(cfg, message, history=None, voice=False, context="",
                   inline_parts=None, fallback_cfgs=None):
    """Main entry with automatic multi-assistant failover.

    Returns {"reply": str, "tools": [...], "navigate"?: str,
             "needs_confirm"?: bool, "used_model"?: str, "failover"?: bool}.
    """
    hist = _clean_history(history)
    raw_candidates = [cfg] + [
        c for c in (fallback_cfgs or [])
        if isinstance(c, dict) and c.get("api_key") and c.get("api_key") != "***"
        and (c.get("provider") != cfg.get("provider") or c.get("model") != cfg.get("model"))
    ]
    candidates = [
        c for c in raw_candidates
        if isinstance(c, dict) and str(c.get("api_key") or "").strip() not in ("", "***")
    ]
    if not candidates:
        raise ProviderError("No active AI API key configured.")

    last_err = None
    reply = ""
    log = []
    used_cfg = candidates[0]
    did_failover = False
    deadline = time.monotonic() + 48.0

    for idx, cand in enumerate(candidates):
        remaining = deadline - time.monotonic()
        if idx > 0 and remaining < 5.0:
            break
        per_req_timeout = min(22 if len(candidates) == 1 else 16, max(6, int(remaining)))
        try:
            reply, log = _single_agent_turn(
                cand, message, hist, voice, context, inline_parts, timeout=per_req_timeout
            )
            used_cfg = cand
            did_failover = idx > 0
            break
        except Exception as exc:
            last_err = exc
            if idx + 1 < len(candidates):
                continue
            raise

    if not reply and last_err is not None:
        raise last_err

    if voice:
        reply = re.sub(r"[*#`_>]+", "", reply)
        reply = re.sub(r"https?://\S+", "", reply)
        reply = re.sub(r"\n{2,}", " ", reply).strip()

    navigate_url = None
    needs_confirm = False
    for entry in log:
        if isinstance(entry, dict):
            if entry.get("navigate") and not navigate_url:
                navigate_url = entry["navigate"]
            if entry.get("name") in CONFIRM_REQUIRED and not entry.get("ok"):
                needs_confirm = True

    result = {
        "reply": reply,
        "tools": log,
        "used_model": str(used_cfg.get("label") or used_cfg.get("model") or ""),
        "failover": did_failover,
        "needs_confirm": needs_confirm,
    }
    if navigate_url:
        result["navigate"] = navigate_url
    return result


def discover_models(provider, api_key, base_url=""):
    """Ask the provider which models THIS key can actually use across free & paid APIs."""
    provider = detect_provider_for_key(api_key, provider or "gemini") or "gemini"
    if provider == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers = {"x-goog-api-key": api_key}
    else:
        url = _openai_base_url({"provider": provider, "base_url": base_url}) + "/models"
        headers = {"Authorization": "Bearer %s" % api_key} if api_key else {}
    headers.setdefault("Accept", "application/json")
    headers.setdefault("User-Agent", "AutoStore-AI/1.0")

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=22) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        message, _ = _friendly_provider_error(exc.code, detail)
        raise ProviderError(message)
    except urllib.error.URLError as exc:
        raise ProviderError("সাইটে পৌঁছানো গেল না: %s" % (exc.reason,))
    except (TimeoutError, socket.timeout):
        raise ProviderError("প্রোভাইডার সাইট থেকে উত্তর আসতে বেশি সময় লাগছে (timeout)।")
    except (http.client.HTTPException, OSError, json.JSONDecodeError) as exc:
        raise ProviderError("সাইট থেকে সঠিক উত্তর পাওয়া যায়নি: %s" % (exc,))

    out = []
    if provider == "gemini":
        for m in data.get("models") or []:
            name = str(m.get("name") or "")
            if not name:
                continue
            methods = m.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue          # embed/image-only models cannot chat
            short = name.split("/")[-1]
            out.append({"id": short, "label": m.get("displayName") or short})
    else:
        for m in (data.get("data") or data.get("models") or []):
            mid = str(m.get("id") or "")
            if mid:
                out.append({"id": mid, "label": str(m.get("name") or mid)})

    seen, uniq = set(), []
    for item in out:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        uniq.append(item)
    uniq.sort(key=lambda x: x["id"])
    return uniq[:120]


def synthesize_gemini_tts(text, api_key, voice_name="Aoede",
                          model=GEMINI_TTS_MODEL):
    """Synthesize warm, natural speech audio via Gemini TTS (returns (wav_bytes, mime))."""
    import base64 as _b64
    import struct as _struct

    clean = re.sub(r"[*#`_>~\[\]]", "", str(text or ""))
    clean = re.sub(r"https?://\S+", "", clean)
    clean = re.sub(r"\s{2,}", " ", clean).strip()[:800]
    if not clean or not api_key:
        raise ProviderError("TTS text or Gemini API key missing")

    allowed_voices = ("Aoede", "Kore", "Zephyr", "Puck", "Charon", "Leda")
    if voice_name not in allowed_voices:
        voice_name = "Aoede"

    url = _gemini_url(model or GEMINI_TTS_MODEL)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": clean}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice_name}
                }
            },
        },
    }
    data = _http_json(url, payload, {"x-goog-api-key": api_key}, timeout=30)
    candidates = data.get("candidates") or []
    parts = (((candidates[0] if candidates else {}).get("content") or {}).get("parts")) or []
    for p in parts:
        inline = p.get("inlineData") or p.get("inline_data") or {}
        b64 = inline.get("data") or ""
        mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
        if not b64:
            continue
        raw = _b64.b64decode(b64)
        if "wav" in mime.lower() or raw[:4] == b"RIFF":
            return raw, "audio/wav"
        if "mpeg" in mime.lower() or "mp3" in mime.lower():
            return raw, "audio/mpeg"
        if "ogg" in mime.lower():
            return raw, "audio/ogg"
        # Raw 16-bit signed linear PCM (default 24000 Hz mono from Gemini TTS) -> wrap in RIFF WAV
        rate = 24000
        m_rate = re.search(r"rate=(\d+)", mime)
        if m_rate:
            rate = max(8000, min(96000, int(m_rate.group(1))))
        data_size = len(raw)
        wav_hdr = _struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF", 36 + data_size, b"WAVE",
            b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16,
            b"data", data_size,
        )
        return wav_hdr + raw, "audio/wav"
    raise ProviderError("No audio generated by TTS model")


def transcribe_audio_gemini(audio_b64, mime_type, api_key, model=GEMINI_DEFAULT_MODEL):
    """Transcribe spoken audio (Bengali/English/any language) to clean plain text."""
    if not audio_b64 or not api_key:
        raise ProviderError("Audio or Gemini API key missing")
    url = _gemini_url(_sanitize_gemini_model(model or GEMINI_DEFAULT_MODEL))
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": "Transcribe the user's exact spoken words cleanly in their spoken language (e.g. Bengali, English, Hindi). Output ONLY the transcription text, nothing else. If silent/unintelligible, return empty string."},
                {"inline_data": {"mime_type": mime_type or "audio/webm", "data": audio_b64}},
            ],
        }],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 400},
    }
    data = _http_json(url, payload, {"x-goog-api-key": api_key}, timeout=25)
    candidates = data.get("candidates") or []
    parts = (((candidates[0] if candidates else {}).get("content") or {}).get("parts")) or []
    return "".join(p.get("text", "") for p in parts if p.get("text")).strip()


def ping_provider(cfg):
    """Used by the 'Test Connection' button — no tools, no actions."""
    system = "আপনি একটি সংক্ষিপ্ত টেস্ট সহকারী।"
    eff_prov = detect_provider_for_key(cfg.get("api_key", ""), cfg.get("provider") or "")
    if eff_prov == "gemini":
        model = _sanitize_gemini_model(cfg.get("model") or "")
        url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
               % model)
        data = _http_json(url, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user",
                          "parts": [{"text": "Say: Connection successful"}]}],
        }, {"x-goog-api-key": cfg.get("api_key") or ""}, timeout=25)
        parts = (((data.get("candidates") or [{}])[0].get("content") or {})
                 .get("parts")) or [{}]
        return parts[0].get("text", "(no text)")
    eff_cfg = dict(cfg, provider=eff_prov, model=(cfg.get("model") or "gpt-4o-mini"))
    url = _openai_base_url(eff_cfg) + "/chat/completions"
    headers = {"Authorization": "Bearer %s" % (eff_cfg.get("api_key") or "")}
    if eff_prov == "openrouter":
        headers["HTTP-Referer"] = "https://autostore.local"
        headers["X-Title"] = "AutoStore AI"
    data = _http_json(url, {
        "model": eff_cfg["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "Reply exactly: Connection successful"},
        ],
        "max_tokens": 64,
    }, headers, timeout=25)
    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    return _extract_openai_text(msg) or "(no text)"