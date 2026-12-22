# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore — Auto Payment (SMS Auto-Approval) Webhook
=========================================================
  Android SMS Forwarder app (যেমন SMS Forwarder – Auto Forward SMS)
  তোমার ফোনে bKash SMS পেলে এই endpoint-এ POST করে।
  এই server:
    1. SMS parse করে real TxID + real amount বের করে
    2. Open deposits-এ TxID match করে
    3. Amount rule (STRICT — instalment/divider আর চলবে না):
       • real <  claimed (এক টাকাও কম) → REJECT + admin alert;
         user স্ক্রিনশট দিয়ে Support-এ টাকা রিটার্ন চাইতে পারে
       • real == claimed              → APPROVE, পুরো amount credit
       • real >  claimed (≤ ৫ TK)     → APPROVE, যত এসেছে তত credit
                                        (দাবি ৫০০, পাঠিয়েছে ৫০১ → +৫০১)
       • real >  claimed (> ৫ TK)     → APPROVE, দাবির টুকু credit;
                                        বাড়তি অংশ HOLD হয় — user স্ক্রিনশট
                                        দিয়ে Support-এ রিফান্ড চাইতে পারে
    4. Auto-approve করে + user-কে Telegram-এ notify করে

  PORT: 8092 (bot 8090, admin web 8091, this 8092)
=========================================================
  SETUP:
    1. এই server চালাও:  python sms_webhook.py
    2. tunnel দাও:        cloudflared tunnel --url http://localhost:8092
    3. Admin Panel → Settings → Your Payment SMS URL তে HTTPS URL দাও
    4. Android-এ "SMS Forwarder" app ইনস্টল করো
       • Forward to: <tunnel_url>/sms
       • Filter: bKash (or leave blank for all)
       • Method: POST, format: JSON
       • Fields: from, body, date
    5. Auto Payment API Key: Admin Panel → Settings → Auto Payment → Auto Payment API Key এ দাও
=========================================================
"""

from __future__ import annotations
import asyncio
import collections
import hashlib
import hmac
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---- project root on path (go up from payments/ to project root) ----
# The project modules live in bots/autostore/<role>/ — importing
# `core` puts them all on sys.path (core/__init__.py does it).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), "bots", "autostore", "core"))
import core  # noqa: E402,F401


import config
from storage import (
    db,
    bdt_to_usd,
    deposit_claimed,
    deposit_currency,
    deposit_is_bdt,
    deposit_paid,
    deposit_remaining,
    deposit_stuck_reasons,
    money,
    admin_id_list,
    pop_deposit_waiting,
    safe_float,
    safe_str,
    txid_key,
)
from payments import bkash_pgw

PORT = int(os.environ.get("SMS_WEBHOOK_PORT", "8092"))

# ---------------------------------------------------------------
#  Debug ring-buffers — kept at module level so the /sms/debug
#  endpoint can read them from any request handler instance.
# ---------------------------------------------------------------
_recent_sms:     collections.deque = collections.deque(maxlen=5)
_recent_results: collections.deque = collections.deque(maxlen=5)

# ---------------------------------------------------------------
# Device / APK last-seen tracker
# Keyed by readerKey; value = {"last_seen": unix_ts, "name": str}
# Used by /readers/<key>/ping (POST) and /admin/api/sms/status (GET).
# ---------------------------------------------------------------
_device_last_seen: dict = {}   # {"<tid>::<reader_key>": {"last_seen": float, "name": str, "tenant": str}}


def _active_tenant_scope(tid: str | None = None) -> str:
    if tid is not None:
        return str(tid).strip() or "root"
    try:
        cur = config.get_active_tenant_id()
        return str(cur).strip() if cur else "root"
    except Exception:
        return "root"


def record_device_ping(key: str, name: str = "", tid: str | None = None) -> None:
    """Record an APK heartbeat or SMS push scoped strictly to the active tenant."""
    k = str(key or "").strip()
    if not k:
        return
    scope = _active_tenant_scope(tid)
    _device_last_seen[f"{scope}::{k}"] = {
        "last_seen": time.time(),
        "name": str(name or "").strip() or k[:12],
        "key": k,
        "tenant": scope,
    }


def record_sms_log(sender: str, body: str, status: str, txid: str = "", amount: float = 0.0,
                   payer: str = "", deposit_id: str = "", note: str = "") -> str:
    """Persist an incoming SMS entry inside the active tenant's database for reconciliation."""
    import secrets as _secrets
    log_id = "sms_" + _secrets.token_hex(6)
    try:
        db.reload()
        logs = db.data.setdefault("sms_logs", [])
        if not isinstance(logs, list):
            logs = []
            db.data["sms_logs"] = logs
        logs.append({
            "id": log_id,
            "ts": time.time(),
            "sender": str(sender or "")[:64],
            "body": str(body or "")[:240],
            "status": str(status or "received")[:32],
            "txid": str(txid or "")[:32],
            "amount": float(amount or 0.0),
            "payer": str(payer or "")[:32],
            "deposit_id": str(deposit_id or "")[:40],
            "note": str(note or "")[:160],
        })
        if len(logs) > 200:
            db.data["sms_logs"] = logs[-200:]
        db._sync_save()
    except Exception as exc:
        print(f"[warn] record_sms_log failed: {exc}")
    return log_id


def get_tenant_devices(tid: str | None = None, window_s: float = 180.0) -> list[dict]:
    """List devices belonging ONLY to the requested (or active) tenant scope."""
    scope = _active_tenant_scope(tid)
    prefix = f"{scope}::"
    now = time.time()
    out: list[dict] = []
    for full_key, info in list(_device_last_seen.items()):
        if not isinstance(info, dict):
            continue
        if info.get("tenant"):
            if info.get("tenant") != scope:
                continue
        elif not full_key.startswith(prefix):
            if scope != "root" or "::" in full_key:
                continue
        raw_k = str(info.get("key") or full_key.split("::", 1)[-1])
        last = safe_float(info.get("last_seen"))
        out.append({
            "key": raw_k[:8] + "…" if len(raw_k) > 8 else raw_k,
            "name": str(info.get("name") or raw_k[:12]),
            "last_seen": last,
            "online": (now - last) < window_s,
        })
    return out


def _norm_txid(raw: str) -> str:
    """Normalize a TxID: strip whitespace, uppercase, remove non-alphanumeric."""
    return re.sub(r'[^A-Z0-9]', '', str(raw or '').upper())


def _row_unit(deposit: dict) -> str:
    """The money label the deposit's numbers are shown with.

    A bKash SMS talks in TK, a Binance deposit in the shop currency —
    printing "দাবি ছিল 500 USDT" for a 500 TK payment was the bug this
    update removes, so every message takes the row's own unit.
    """
    if deposit_currency(deposit) == "BDT":
        return "TK"
    return db.currency

# How many instalments ("divider" parts) one deposit may have before the
# bot stops auto-trusting it and hands the row to an admin as "flagged".
# (Short payments are now rejected outright, so a real SMS path never
# accumulates this many parts — kept for admin-created rows.)
MAX_DEPOSIT_PARTS = int(os.environ.get("MAX_DEPOSIT_PARTS", "5"))

# Overpay tolerance: the received amount may exceed the claim by this
# many TK and the user still gets EVERY TK credited (claim 500, pays
# 501 → balance +501). Anything above it credits only the claimed
# amount and holds the extra — support + screenshot resolves it.
# Admin override: Settings → overpay_auto_limit
OVERPAY_AUTO_LIMIT = float(os.environ.get("OVERPAY_AUTO_LIMIT", "5"))


def _overpay_limit() -> float:
    """Admin-set overpay tolerance (falls back to OVERPAY_AUTO_LIMIT)."""
    try:
        limit = safe_float(db.setting("overpay_auto_limit", OVERPAY_AUTO_LIMIT))
    except Exception:
        limit = 0.0
    return limit if limit > 0 else OVERPAY_AUTO_LIMIT

# ---------------------------------------------------------------
#  bKash SMS Patterns
#  Examples of real bKash SMS formats:
#    "TK 500.00 received from 01712345678. Your bKash Acc 01987654321.
#     Ref 8HJ45TXK12. Fee TK 0.00. Balance TK 1,234.56 19/01/25 14:32"
#
#    "You have received Tk 200.00 from 01712XXXXXX. TrxID AB3CDE1234.
#     Date 20/01/2025 10:05 AM"
# ---------------------------------------------------------------

# Matches: "TK 500.00" / "Tk 200" / "tk 1,500.50"
_AMOUNT_RE  = re.compile(r'[Tt][Kk]\.?\s*([\d,]+(?:\.\d{1,2})?)', re.IGNORECASE)

# Matches TrxID labels used by bKash
_TXID_RE    = re.compile(
    r'(?:TrxID|Ref|Reference|Transaction\s*ID)[:\s.]*([A-Z0-9]{6,20})',
    re.IGNORECASE,
)

# Sender number (from-number is usually bKash short-code, but body has payer)
_PAYER_RE   = re.compile(r'(?:from|received from)\s*(01\d{9})', re.IGNORECASE)

# bKash sender numbers (short-codes and long numbers)
BKASH_SENDERS = {
    "16247", "01678016247", "bKash", "bkash",
    "+8801678016247", "8801678016247",
}


def _is_bkash(sender: str, body: str) -> bool:
    """Heuristic: is this a bKash payment confirmation SMS?"""
    sender = str(sender or "").strip()
    body   = str(body or "")

    # Case-insensitive "bkash" anywhere in the sender field
    if "bkash" in sender.lower():
        return True

    # Match any sender whose numeric suffix ends in "16247"
    # (strip +88 / 88 country-code prefix before checking)
    s_norm = sender
    for prefix in ("+88", "88"):
        if s_norm.startswith(prefix):
            s_norm = s_norm[len(prefix):]
            break
    if s_norm.endswith("16247"):
        return True

    # Known literal sender values
    if any(s.lower() == sender.lower() for s in BKASH_SENDERS):
        return True

    # Body heuristic: "bkash" keyword + a LABELED TrxID/Ref pattern.
    # We gate on _TXID_RE (the labeled pattern) rather than the full
    # parse_bkash_sms() so that promotional messages containing "bkash"
    # and "Tk 50" but no labeled TrxID/Ref token cannot enter the
    # deposit-matching pipeline via this path.
    body_l = body.lower()
    if "bkash" in body_l and "received" in body_l:
        return _TXID_RE.search(body) is not None
    return False


def parse_bkash_sms(body: str) -> dict | None:
    """Extract TxID and Amount from a bKash incoming SMS body.

    Returns {"txid": str, "amount": float, "payer": str} or None.
    We always pull the FIRST amount mentioned — that is the received amount
    in every known bKash format (fee and balance come later in the string).
    """
    body = str(body or "")

    txid_m   = _TXID_RE.search(body)
    amount_m = _AMOUNT_RE.search(body)
    payer_m  = _PAYER_RE.search(body)

    if not amount_m:
        return None

    # TxID must come from a labeled pattern (TrxID/Ref/Reference/Transaction ID).
    # Falling back to an unlabeled alphanumeric scan is intentionally removed:
    # guessing a wrong TxID causes a permanent match failure — the real payment
    # SMS lands, the lookup misses, and the user's deposit is never auto-credited.
    # It is safer to return None (unmatched) so the SMS is re-examined manually.
    if not txid_m:
        return None

    txid = txid_m.group(1).strip().upper()

    raw    = amount_m.group(1).replace(",", "")
    try:
        amount = round(float(raw), 2)
    except ValueError:
        return None

    return {
        "txid":   txid,
        "amount": amount,
        "payer":  payer_m.group(1) if payer_m else "",
    }


# ---------------------------------------------------------------
#  Deposit Matching + Auto-Approval
# ---------------------------------------------------------------

async def _notify_admin(bot_token: str, msg: str) -> None:
    """Send a plain Telegram message to every admin — no PTB needed."""
    import urllib.request, urllib.parse
    admins = admin_id_list()
    for uid in admins:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            data = json.dumps({
                "chat_id": uid,
                "text": msg,
                "parse_mode": "Markdown",
            }).encode()
            req = urllib.request.Request(url, data=data,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=8)
        except Exception as exc:
            print(f"[warn] admin notify failed for {uid}: {exc}")


async def _notify_user(bot_token: str, user_id: int, msg: str) -> None:
    import urllib.request
    try:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        data = json.dumps({
            "chat_id": user_id,
            "text": msg,
            "parse_mode": "Markdown",
        }).encode()
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=8)
    except Exception as exc:
        print(f"[warn] user notify failed for {user_id}: {exc}")


async def _delete_msg_raw(bot_token: str, chat_id, message_id) -> None:
    """Delete one Telegram message by id; fire-and-forget, never raises."""
    import urllib.request
    try:
        url = f"https://api.telegram.org/bot{bot_token}/deleteMessage"
        data = json.dumps({
            "chat_id": int(chat_id),
            "message_id": int(message_id),
        }).encode()
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=8)
    except Exception as exc:
        print(f"[warn] deleteMessage failed (chat={chat_id} msg={message_id}): {exc}")


async def _drop_waiting(dep) -> None:
    """Remove the "waiting for approval" screen from the user's chat.

    The id sits on the deposit row (waiting_msg_id / waiting_chat_id) —
    popping it here guarantees the message can only ever be removed once,
    on the very first final decision (approval / rejection / settle).
    """
    _wait_chat, _wait_msg = pop_deposit_waiting(dep)
    if _wait_msg:
        await _delete_msg_raw(config.BOT_TOKEN,
                              _wait_chat or dep.get("user_id") or 0,
                              _wait_msg)
    try:
        await db.save()
    except Exception:
        pass


async def _approve_pgw_deposit(deposit: dict, amount: float, trxid: str) -> None:
    """Approve a deposit that was paid via bKash PGW (auto, no admin needed).

    💱 The gateway charges in TK, the balance is USDT — the arrived
    amount is divided by the owner-set dollar rate here before the
    balance is credited ($127 ⇒ 1, never $127).
    """
    user_id = int(deposit.get("user_id", 0))
    dep_id  = deposit.get("id", "")
    cur     = _row_unit(deposit)

    # TrxID burn-once: if this trxID already paid out through another
    # deposit, the PGW payment cannot open a second balance credit.
    dupes = db.deposits_using_txid(trxid, exclude_id=dep_id)
    if dupes:
        deposit["status"] = "rejected"
        deposit["txid"] = trxid
        deposit["note"] = (
            (deposit.get("note") or "")
            + f" — auto-reject: PGW TxID {trxid} already used in deposit "
            + str(dupes[0].get("id"))
        ).strip(" —")
        deposit["handled_at"] = time.time()
        await db.save()
        await _drop_waiting(deposit)
        await _notify_user(
            config.BOT_TOKEN, user_id,
            "❌ *ডিপোজিট রিজেক্ট!*\n"
            f"🎭 এই TxID (`{trxid}`) এর অন্য একটি রিকোয়েস্টে ব্যবহার হয়েছে।\n"
            "একটি TrxID একবারই ব্যবহার করা যায়।"
        )
        await _notify_admin(
            config.BOT_TOKEN,
            f"🛑 *PGW ডিপোজিট অটো-রিজেক্ট* — ডুপ্লিকেট TxID\n"
            f"👤 `{user_id}` • TxID `{trxid}` • dep `{dep_id}`"
        )
        return

    if deposit_currency(deposit) == "BDT":
        usd_amount = bdt_to_usd(amount)
    else:
        usd_amount = amount
    # Write the decision BEFORE the balance: add_balance() itself saves, and
    # that save must already carry status=approved / credited. Writing them
    # afterwards would let an interrupted request leave the money in the
    # wallet while the row still looked unpaid (the double-credit bug).
    deposit["status"]      = "approved"
    deposit["amount"]      = amount    # the money that landed, row unit
    # `credited` is a FLAG everywhere else in the product (the panels read
    # it as a boolean), so it stays a boolean here; the exact amount the
    # balance gained lives in `credited_amount` (the field the migration
    # already knows).
    deposit["credited"]      = True
    deposit["credited_amount"] = usd_amount
    deposit["paid_amount"] = amount
    deposit["txid"]        = trxid
    deposit["auto"]        = True
    deposit["pgw"]         = True
    deposit["approved_at"] = time.time()
    new_balance = await db.add_balance(user_id, usd_amount)
    db.upgrade_user_on_deposit(user_id)
    await db.save()

    # Referral commission
    payer_rec = db.get_user(user_id) or {}
    ref_by = payer_rec.get("ref_by")
    if ref_by and int(ref_by) != user_id and db.setting("referral_enabled") is not False and db.referral_commission_eligible(payer_rec):
        rate = float(db.setting("referral_commission") or 0)
        if rate > 0:
            referrer = db.get_user(int(ref_by))
            if referrer:
                commission = round(usd_amount * rate / 100.0, 2)
                referrer["ref_earnings"] = round(
                    float(referrer.get("ref_earnings", 0)) + commission, 2)
                referrer["balance"] = round(
                    float(referrer.get("balance", 0)) + commission, 2)
                await db.save()
                await _notify_user(
                    config.BOT_TOKEN, int(ref_by),
                    f"🎁 *রেফারাল কমিশন!*\n💰 +{money(commission)} {db.currency}"
                )

    # Notify user
    gained = f"+{money(amount)} {cur}"
    if usd_amount != amount:
        gained += f" (কনভার্ট: *+{money(usd_amount)} {db.currency}*)"
    await _drop_waiting(deposit)
    await _notify_user(
        config.BOT_TOKEN, user_id,
        f"✅ *ডিপোজিট অনুমোদিত! (bKash PGW)*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 {gained}\n"
        f"🏦 ব্যালেন্স: *{money(new_balance)} {db.currency}*\n"
        f"🧾 TxID: `{trxid}`"
    )
    # Brief admin notice
    await _notify_admin(
        config.BOT_TOKEN,
        f"✅ *PGW অটো-ডিপোজিট*\n"
        f"👤 `{user_id}` • {gained} • TxID `{trxid}`"
    )


async def process_sms(parsed: dict) -> dict:
    """Match an incoming bKash SMS to an open deposit and settle it.

    Amount rules
    --------------------------------------
        claimed 500, SMS 499  → FLAGGED for admin review (NEVER auto-rejected,
                                NO balance credited) + admin alert + user told
                                to contact support. The admin approves — what
                                actually arrived is credited — or rejects.
        claimed 500, SMS 500  → APPROVED  +500
        claimed 500, SMS 501  → APPROVED  +501 (extra ≤ overpay limit)
        claimed 500, SMS 506  → APPROVED  +500, 6 TK HELD
                                → user told: refund via support + screenshot

    Deposits statuses
        pending   — waiting for money (nothing paid yet)
        partial   — part of the claim arrived (instalments), still open
        approved  — settled, balance credited
        rejected  — admin rejected it
        flagged   — needs an admin eye (underpayment, too many instalments, …)
        blocked   — frozen by the fraud guard / admin

    Returns a result dict describing what happened.
    """
    txid       = _norm_txid(parsed.get("txid", ""))
    sms_amount = safe_float(parsed.get("amount"))
    payer      = safe_str(parsed.get("payer", ""), 20)

    if not txid:
        return {"matched": False, "reason": "SMS has no TxID"}
    if sms_amount <= 0:
        return {"matched": False, "reason": "SMS has no usable amount"}

    db.reload()

    # ---- 0. A deposit frozen by the fraud guard stays frozen --------
    frozen = [d for d in db.data.get("deposits", [])
              if d.get("status") == "blocked"
              and _norm_txid(d.get("txid", "")) == txid]
    if frozen:
        return {
            "matched": True,
            "blocked": True,
            "deposit_id": frozen[0].get("id"),
            "reason": "Deposit is blocked — an admin must unblock it first",
        }

    # ---- 1. Find the deposit this payment belongs to -----------------
    #  a) the deposit's own TxID          → the first instalment
    #  b) an unverified part TxID         → a "pay the rest" instalment
    deposit = None
    unverified_part = False
    for d in db.data.get("deposits", []):
        status = d.get("status")
        if status in ("pending", "partial"):
            pass
        elif status == "flagged" and d.get("flag_reason") == "underpay":
            # A SHORT payment is flagged for an admin eye — but the customer
            # may still send the rest of the money, and that money MUST land
            # on this row. Without this the second instalment was silently
            # dropped: the shop received the taka and never saw it, and the
            # claim sat flagged forever. (A blocked/rejected row is still
            # never matched — that money needs an admin, not an SMS.)
            pass
        elif (status == "rejected" and d.get("flag_reason") == "fake_txid"
              and not d.get("credited")):
            # A claim auto-rejected for "no SMS ever matched" is NOT an
            # admin's money decision — it is a bet on silence. If the SMS
            # turns up late (the phone was off, the server was down) the
            # payment behind a HMAC-verified SMS is REAL: settle it and
            # tell everyone the auto-rejection was lifted. Admin-made
            # rejections (no flag_reason) still never match.
            pass
        else:
            continue
        if _norm_txid(d.get("txid", "")) == txid:
            deposit = d
            break
        for part in d.get("parts") or []:
            if not isinstance(part, dict):
                continue
            if (_norm_txid(part.get("txid", "")) == txid
                    and safe_float(part.get("amount")) <= 0):
                deposit = d
                unverified_part = True
                break
        if deposit:
            break

    if not deposit:
        # "Payment first, request later": the money is real and verified by
        # the HMAC, only the claim hasn't been submitted yet. Remember it so
        # the deposit the user is about to file can settle instantly (and
        # never hang pending forever waiting for an SMS that already came).
        try:
            await db.remember_payment(parsed)
            print(f"[SMS] remembered payment TxID={txid} amount={money(sms_amount)} "
                  f"— waiting for the user's claim")
        except Exception as exc:
            print(f"[warn] remember_payment failed: {exc}")
        return {
            "matched": False,
            "reason": f"No open deposit found with TxID={txid}",
            "hint": "The user must submit the TrxID in the bot first.",
            "remembered": True,
        }

    dep_id        = deposit["id"]
    user_id       = int(deposit.get("user_id", 0))
    claimed       = deposit_claimed(deposit)
    # 💱 The row's money lives in the currency it was paid in — a bKash
    # claim is TK, and every number in the messages below is that money,
    # never the shop currency.
    cur           = _row_unit(deposit)
    # Did this row come back through the fake-TrxID self-heal? Every
    # message below must say so — a user who was told "your deposit was
    # cancelled" can never be shown a silent approval afterwards.
    was_auto_rejected = (deposit.get("status") == "rejected"
                         and deposit.get("flag_reason") == "fake_txid")
    late_line = ("\nℹ️ এই ডিপোজিট আগে *অটো-রিজেক্ট* হয়েছিল — SMS দেরিতে "
                 "পৌঁছায়ায় এখন সেটেল হচ্ছে।") if was_auto_rejected else ""

    # ---- 2. Bank the money that actually arrived --------------------
    # The SAME SMS forwarded twice must never count twice.
    duplicate = False
    for part in deposit.get("parts") or []:
        if isinstance(part, dict) and _norm_txid(part.get("txid", "")) == txid \
                and safe_float(part.get("amount")) > 0:
            duplicate = True
            break
    if duplicate:
        return {
            "matched": True,
            "duplicate": True,
            "deposit_id": dep_id,
            "reason": "This TxID was already processed — ignoring duplicate SMS",
        }

    # ---- 2.5 One TrxID pays once ------------------------------------
    # A TrxID whose money was already credited through ANOTHER deposit
    # must never bank again. Matches the burn-once rule the bot panel,
    # the web panel and the submission wizard all enforce.
    paid_out = [d for d in db.deposits_using_txid(txid, exclude_id=dep_id)
                if d.get("credited") or d.get("status") == "approved"]
    if paid_out:
        return {
            "matched": True,
            "blocked": True,
            "deposit_id": dep_id,
            "burned": True,
            "reason": ("This TxID was already credited in deposit "
                       f"{paid_out[0].get('id')} — refusing to credit twice"),
        }

    deposit = await db.add_deposit_part(dep_id, txid, sms_amount)
    paid     = deposit_paid(deposit)
    remaining = deposit_remaining(deposit)

    # ---- 3. Amount rules --------------------------------------------
    #   short (even 1 TK)  → FLAG for admin review (never auto-credited)
    #   exact              → APPROVE, credit the claim in full
    #   over ≤ limit       → APPROVE, credit what actually arrived
    #   over > limit       → APPROVE, credit the claim, HOLD the extra
    over   = round(paid - claimed, 2)
    limit  = _overpay_limit()

    if remaining > 0:
        # UNDERPAYMENT — flag the deposit for admin review instead of
        # marking as partial. No balance is credited. Admin can approve
        # or reject after investigation.
        deposit["status"]      = "flagged"
        deposit["flagged_at"]  = time.time()
        deposit["flag_reason"] = "underpay"
        deposit["last_payer"]  = payer
        await db.save()

        await _notify_user(
            config.BOT_TOKEN, user_id,
            "⚠️ *ডিপোজিটের টাকা কম এসেছে*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 দাবি ছিল: *{money(claimed)} {cur}*\n"
            f"✅ পাঠিয়েছেন: *{money(paid)} {cur}*\n"
            f"❗ কম পড়েছে: *{money(remaining)} {cur}*\n"
            f"🧾 TxID: `{txid}`\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ ডিপোজিট *ফ্ল্যাগড* হয়েছে — অ্যাডমিন যাচাই করবেন।\n"
            "📞 পাঠানো টাকার স্ক্রিনশটসহ 🆘 *Support-এ কথা বলুন*।"
            f"{late_line}"
        )
        await _notify_admin(
            config.BOT_TOKEN,
            "⚠️ *আন্ডারপেমেন্ট — ফ্ল্যাগড*\n"
            f"👤 User `{user_id}` • দাবি *{money(claimed)} {cur}*, "
            f"আসল *{money(paid)} {cur}* (কম *{money(remaining)} {cur}*)\n"
            f"🆔 Deposit: `{dep_id}` • 🧾 TxID: `{txid}`\n"
            f"📲 Payer: `{payer or '?'}`\n"
            "🛠 ওয়েব প্যানেলে Approve অথবা Reject করুন।"
            f"{late_line}"
        )
        return {
            "matched":  True,
            "approved": False,
            "flagged":  True,
            "reason":   "underpay",
            "deposit_id": dep_id,
            "claimed":  claimed,
            "paid":     paid,
            "remaining": remaining,
            "txid":     txid,
        }

    if claimed > 0 and over > limit:
        # Big overpay: only the claim is credited now; the extra is
        # held on the row until support (with the screenshot) resolves it.
        deposit["extra_held"] = round(over, 2)
        overpay_notice = True
    else:
        overpay_notice = False

    # ---- 4. Enough money arrived → APPROVE ---------------------------
    # Hold-extra case: only the claim is credited. Otherwise the user
    # gets every TK that really arrived (claim 500, pays 501 → +501).
    #
    # 💱 The credit is the SHOP money: TK claim ÷ dollar rate — "127 TK"
    # becomes $1, never $127. Binance-style rows (USD) credit 1:1.
    credit = round(claimed if overpay_notice else paid, 2)
    if deposit_currency(deposit) == "BDT":
        usd_credit = bdt_to_usd(credit)
    else:
        usd_credit = credit
    # Decision before money — see the note in _approve_pgw_deposit().
    deposit["status"]      = "approved"
    deposit["amount"]      = credit      # the money that landed, row unit
    # `credited` is a flag everywhere else (the panels read it as a
    # boolean) — the exact amount the balance gained goes into
    # `credited_amount`, the field the migration already knows.
    deposit["credited"]        = True
    deposit["credited_amount"] = usd_credit
    deposit["paid_amount"]     = credit
    deposit["auto"]        = True
    deposit["approved_at"] = time.time()
    new_balance = await db.add_balance(user_id, usd_credit)
    db.upgrade_user_on_deposit(user_id)
    await db.save()

    # Referral commission
    payer_rec = db.get_user(user_id) or {}
    ref_by    = payer_rec.get("ref_by")
    reward_line = ""
    if ref_by and int(ref_by) != user_id and db.setting("referral_enabled") is not False and db.referral_commission_eligible(payer_rec):
        rate = float(db.setting("referral_commission") or 0)
        if rate > 0:
            referrer = db.get_user(int(ref_by))
            if referrer:
                commission = round(usd_credit * rate / 100.0, 2)
                referrer["ref_earnings"] = round(
                    float(referrer.get("ref_earnings", 0)) + commission, 2)
                referrer["balance"] = round(
                    float(referrer.get("balance", 0)) + commission, 2)
                await db.save()
                reward_line = (f"\n🎁 রেফারাল কমিশন: "
                               f"+{money(commission)} {db.currency}")
                await _notify_user(
                    config.BOT_TOKEN, int(ref_by),
                    f"🎁 *রেফারাল কমিশন!*\nআপনার রেফার করা ইউজার ডিপোজিট করেছেন।\n"
                    f"💰 কমিশন: +{money(commission)} {db.currency}"
                )

    parts = deposit.get("parts") or []
    parts_line = ""
    if len(parts) > 1:
        parts_line = "\n🧩 " + " + ".join(
            money(safe_float(p.get("amount"))) for p in parts if isinstance(p, dict)
        ) + f" = *{money(credit)} {cur}*"

    overpay_line  = ""
    admin_extra   = ""
    if overpay_notice:
        overpay_line = (
            f"\n⚠️ দাবির চেয়ে *{money(over)} {cur}* বেশি পাঠিয়েছেন।\n"
            "🧊 বাড়তি টাকা hold-এ আছে — refund পেতে 💳 পেমেন্টের "
            "স্ক্রিনশট দিয়ে 🆘 Support-এ যোগাযোগ করুন।"
        )
        admin_extra = (
            f"\n🧊 বাড়তি {money(over)} {cur} HOLD — refund করতে হলে "
            f"manually পাঠান (📲 payer `{payer or '?'}`, 🆔 `{dep_id}`)"
        )

    converted_line = ""
    if usd_credit != credit:
        converted_line = f" (কনভার্ট: *+{money(usd_credit)} {db.currency}*)"

    await _drop_waiting(deposit)
    await _notify_user(
        config.BOT_TOKEN, user_id,
        "✅ *ডিপোজিট অনুমোদিত হয়েছে!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 জমা: *{money(credit)} {cur}*{converted_line}\n"
        f"🏦 নতুন ব্যালেন্স: *{money(new_balance)} {db.currency}*\n"
        f"🧾 TxID: `{txid}`"
        f"{parts_line}"
        f"{late_line}"
        f"{overpay_line}"
        f"{reward_line}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🛒 এখন কেনাকাটা শুরু করুন!"
    )

    await _notify_admin(
        config.BOT_TOKEN,
        f"✅ *অটো ডিপোজিট অ্যাপ্রুভ*\n"
        f"👤 User `{user_id}` • +{money(usd_credit)} {db.currency} "
        f"({money(credit)} {cur}) • TxID `{txid}`"
        + (f"\n🧩 অংশে অংশে: {len(parts)} টি পেমেন্ট" if len(parts) > 1 else "")
        + admin_extra
        + late_line
    )

    return {
        "matched": True,
        "approved": True,
        "deposit_id": dep_id,
        "amount": credit,          # the money the SMS reported, row unit
        "credited": usd_credit,    # what the balance gained, shop currency
        "balance": new_balance,
        "parts": len(parts),
        "unverified_part": unverified_part,
        "over": over,
        "over_held": round(over, 2) if overpay_notice else 0,
    }


def webhook_secret() -> str:
    """The HMAC secret the phone app has to match, or "" when disabled.

    The admin panel (Settings → Auto Payment) owns this value so the owner can
    set or rotate it from the browser without editing config.py. ``config`` /
    the ``SMS_WEBHOOK_SECRET`` env var stays as a fallback for installs that
    prefer to keep the secret out of database.json.

    ``db.reload()`` first: the webhook normally runs as its own process on
    port 8092 (or behind Passenger on a different worker), so a value the owner
    just saved in the panel is on disk but not in this process's cached copy.
    Reloading here is what makes "save in the browser" take effect immediately.
    """
    try:
        db.reload()
        saved = safe_str(db.setting("sms_webhook_secret", ""), 200)
    except Exception:                       # DB unreadable → fall back to env
        saved = ""
    if saved:
        return saved
    from_cfg = safe_str(getattr(config, "SMS_WEBHOOK_SECRET", ""), 200)
    if from_cfg:
        return from_cfg
    try:
        import secrets as _sec
        new_key = _sec.token_hex(24)
        db.settings["sms_webhook_secret"] = new_key
        db._sync_save()
        return new_key
    except Exception:
        return ""


def _verify_secret(body: bytes, signature: str) -> bool:
    """HMAC-SHA256 signature check — enforce cryptographic verification."""
    secret = webhook_secret()
    if not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature or ""))


def _sig_preview(body: bytes) -> str:
    """First 12 hex chars of the expected HMAC — safe to log (a hash is
    logged, never the secret) so the admin can compare with the app's
    X-Signature on the next real request."""
    secret = webhook_secret()
    if not secret:
        return "(no-secret)"
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()[:12]


# ---------------------------------------------------------------
#  Phone-app live connection test
# ---------------------------------------------------------------
def connection_test(payload, raw: bytes, signature: str):
    """Answer the APK's live test: ``(status, body)`` for a test payload.

    The phone app posts::

        {"test": true, "key": "<Reader Key>", "name": "<device>"}

    with the very same ``X-Signature`` a real SMS carries, right before it
    saves a project (New Project → Add) and from the project's Test button.
    A ✅ therefore proves the whole path: DNS, TLS, endpoint and the website's
    HMAC key — exactly what an SMS upload needs.

    Returns ``None`` for an ordinary SMS request so the normal flow (parse,
    approve, alert the admin) is never touched.
    """
    flag = payload.get("test") if isinstance(payload, dict) else None
    if flag not in (True, 1, "1", "true", "yes"):
        return None

    secret = webhook_secret()
    if not secret:
        # Security is off — the endpoint accepts anything, so say so plainly
        # instead of pretending a key was checked.
        return 200, {"ok": True, "test": True, "secret_on": False, "verified": True,
                     "service": "sms-webhook", "time": time.time(),
                     "detail": "security is off — no key required"}

    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    sig_ok = hmac.compare_digest(expected, str(signature or ""))
    key_ok = hmac.compare_digest(secret, str(payload.get("key", "") or ""))
    if not (sig_ok or key_ok):
        return 403, {"ok": False, "test": True, "error": "bad_key",
                     "detail": "API key does not match the website key"}

    return 200, {"ok": True, "test": True, "secret_on": True, "verified": True,
                 "service": "sms-webhook", "time": time.time()}


# ---------------------------------------------------------------
#  Fake / never-seen TrxID → AUTO-REJECT (liveness-gated)
# ---------------------------------------------------------------
# The submission wizard can only check a TrxID's shape (length,
# duplicates) — the truth arrives later, as an SMS. When the phone app
# is demonstrably alive (its heartbeat pinged this process) and a claim
# sat untouched for the whole grace window without ONE matching SMS,
# there is no real payment behind it → the claim is auto-rejected and
# both the user and the admins are told exactly why.
#
# The liveness gate is what makes this safe: with the forwarder dead we
# cannot tell a fake TrxID from a real payment whose SMS never got
# forwarded — and wrongly rejecting a real customer costs real money.
# Such rows simply stay pending and fall into the existing 72-hour
# "no payment" stuck alert instead.
_sweep_last = 0.0
SWEEP_THROTTLE_S = 120.0        # run at most every 2 minutes
PHONE_ONLINE_WINDOW_S = 900.0   # heartbeat is every ~90s; 10 misses = offline
FAKE_TXID_GRACE_MIN = 30.0      # default; Settings → fake_txid_reject_minutes


def _phone_online() -> bool:
    """True when the APK heartbeat pinged THIS process recently for the active tenant."""
    return any(d.get("online") for d in get_tenant_devices(window_s=PHONE_ONLINE_WINDOW_S))


def _sweep_candidate(dep: dict, grace_s: float) -> bool:
    """True when this claim is old, completely unpaid and SMS-settleable."""
    if dep.get("status") != "pending":
        return False                    # money-known rows are partial/flagged
    if dep.get("no_auto_reject"):
        return False                    # an admin reopened it — never loop
    if safe_float(dep.get("paid_amount")) > 0 or dep.get("parts"):
        return False                    # at least some money is verified
    if dep.get("credited") or dep.get("pgw") or dep.get("pgw_payment_id"):
        return False                    # gateway / already-settled paths
    key = txid_key(dep.get("txid"))
    if not key or key == txid_key("PGW_PENDING"):
        return False                    # no real TrxID to ever match
    # Only a bKash TK claim is settled by this engine's SMS matching —
    # a Nagad / Rocket / Binance claim must never be judged by the
    # silence of a bKash SMS that was never supposed to exist.
    if not deposit_is_bdt(dep):
        return False
    if "bkash" not in str(dep.get("method", "")).lower():
        return False
    age = time.time() - safe_float(dep.get("time"))
    return age >= grace_s


async def maybe_reject_fake_claims() -> list:
    """Auto-reject claims whose TrxID never showed up in any SMS.

    Throttled + liveness-gated + grace-gated (see above). Returns the
    rows it rejected — every one of them already notified (user and
    admins), so the caller never has to. Safe to call from anywhere:
    any failure prints a warning and returns [] instead of breaking
    the request that triggered it.
    """
    global _sweep_last
    now = time.time()
    if now - _sweep_last < SWEEP_THROTTLE_S:
        return []
    _sweep_last = now
    if not _phone_online():
        return []
    try:
        db.reload()
        try:
            grace_min = float(db.setting("fake_txid_reject_minutes", 0) or 0) \
                or FAKE_TXID_GRACE_MIN
        except (TypeError, ValueError):
            grace_min = FAKE_TXID_GRACE_MIN
        grace_min = max(5.0, min(grace_min, 1440.0))

        rejected = [d for d in db.data.get("deposits", [])
                    if _sweep_candidate(d, grace_min * 60.0)]
        for d in rejected:
            d["status"]        = "rejected"
            d["flag_reason"]   = "fake_txid"
            d["auto_rejected"] = True
            d["handled_at"]    = now
            d["note"] = ((d.get("note") or "")
                         + f" — auto-reject: TrxID {d.get('txid')} matched no "
                           f"SMS within {int(grace_min)} min").strip(" —")
        if rejected:
            await db.save()
            print(f"[SMS] auto-rejected {len(rejected)} claim(s) whose TrxID "
                  f"matched no SMS: {[d.get('id') for d in rejected]}")
        for d in rejected:
            try:
                await _notify_fake_reject(d, grace_min)
            except Exception as exc:
                print(f"[warn] fake-reject notify failed for "
                      f"{d.get('id')}: {exc}")
        return rejected
    except Exception as exc:
        print(f"[warn] fake-claim sweep failed: {exc}")
        return []


async def _notify_fake_reject(dep: dict, grace_min: float) -> None:
    """Tell the user (Bengali, with the recovery path) and the admins."""
    uid = int(dep.get("user_id", 0) or 0)
    cur = _row_unit(dep)
    claimed = deposit_claimed(dep)
    txid = str(dep.get("txid", ""))
    dep_id = str(dep.get("id", ""))
    if uid:
        await _notify_user(
            config.BOT_TOKEN, uid,
            "❌ *ডিপোজিট অটো-রিজেক্ট হয়েছে*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 দাবি: *{money(claimed)} {cur}*\n"
            f"🧾 TrxID: `{txid}`\n"
            f"🆔 Deposit: `{dep_id}`\n"
            f"⏱ {int(grace_min)}+ মিনিট ধরে এই TrxID-তে কোনো bKash SMS এসেনি।\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "এই TrxID দিয়ে কোনো আসল পেমেন্ট সার্ভারে পৌঁছায়নি, তাই ডিপোজিটটি "
            "বাতিল হয়েছে — ব্যালেন্সে কোনো টাকা যোগ হয়নি।\n\n"
            "• সত্যিই টাকা পাঠিয়েছেন? 🆘 *Support-এ পাঠানো টাকার "
            "স্ক্রিনশটসহ* জানান — অ্যাডমিন যাচাই করে সমাধান করবেন।\n"
            "• ফোন বন্ধ থাকায় SMS দেরিতে পৌঁছালে — SMS এলে এটা নিজে থেকেই "
            "অনুমোদিত হবে।"
        )
    await _notify_admin(
        config.BOT_TOKEN,
        "🚫 *ফেক/মিথ্যা TrxID — অটো-রিজেক্ট*\n"
        f"👤 User `{uid}` • দাবি *{money(claimed)} {cur}* • "
        f"`{dep.get('method', '')}`\n"
        f"🆔 Deposit: `{dep_id}` • 🧾 TxID: `{txid}`\n"
        f"⏱ {int(grace_min)}+ মিনিট ধরে কোনো SMS মেলেনি (ফোন অনলাইন ছিল)।\n"
        "🛠 ভুল হলে (আসল টাকা পৌঁছেছে): ওয়েব প্যানেলে 🔓 Unblock করে "
        "টাকার পরিমাণ দিয়ে Approve করুন — অথবা SMS এলে নিজে থেকেই "
        "সেটেল হবে।"
    )


class SMSHandler(BaseHTTPRequestHandler):
    server_version = "AutoStore-SMS/1.0"

    def log_message(self, fmt, *args):
        print(f"[{time.strftime('%H:%M:%S')}] SMS-HOOK {self.command} {self.path} | {fmt % args}")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            return self._json({"ok": True, "service": "sms-webhook", "time": time.time()})
        # ---- [Problem 1.4] /sms/test?body=... ----
        if path == "/sms/test":
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            test_body = (qs.get("body", [""])[0] or "").strip()
            if not test_body:
                return self._json({"ok": False, "error": "missing ?body= param"}, 400)
            parsed = parse_bkash_sms(test_body)
            is_bkash_result = _is_bkash(test_body, test_body)
            return self._json({
                "ok": True,
                "parse_result": parsed,
                "is_bkash": is_bkash_result,
            })
        # ---- [Problem 1.5] /sms/debug ----
        if path == "/sms/debug":
            return self._json({
                "ok": True,
                "service": "sms-webhook",
                "time": time.time(),
                "recent_sms": list(_recent_sms),
                "recent_results": list(_recent_results),
            })
        # ---- device last-seen status (for dashboard online indicator) ----
        if path == "/sms/devices":
            now = time.time()
            devices = get_tenant_devices(window_s=180.0)
            any_online = any(d["online"] for d in devices)
            return self._json({
                "ok": True,
                "online": any_online,
                "devices": devices,
                "time": now,
            })
        # ---- bKash PGW callback (GET redirect after payment) ----
        if path in ("/bkash/callback", "/bkash/callback/"):
            return self._handle_bkash_callback()
        # ---- every other gateway's callback (GET redirect) ----
        # Nagad, Rocket (acquirer) and Binance Pay all redirect the
        # customer back here, so ONE handler covers them all.
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] in ("nagad", "rocket", "binance") \
                and parts[1] == "callback":
            return self._handle_gateway_callback(parts[0])
        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path in ("/sms", "/sms/"):
            return self._handle_sms()
        # ---- phone-app live connection test (POST {test:true, key:...}) ----
        if path in ("/sms/test", "/sms/test/"):
            return self._handle_sms()
        # ---- APK heartbeat / device ping ----
        # POST /readers/<key>/ping  {"name": "My Auto Shop"}
        # APK calls this every ~90s so the dashboard can show Online status.
        if path.startswith("/readers/") and path.endswith("/ping"):
            parts = path.split("/")
            if len(parts) == 4:
                key = parts[2]
                raw = self._read_body()
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    payload = {}
                record_device_ping(key, str(payload.get("name", "")).strip())
                # A live heartbeat proves the forwarder is up — the exact
                # moment a fake-TrxID claim can safely be judged.
                try:
                    asyncio.run(maybe_reject_fake_claims())
                except Exception as _e:
                    print(f"[warn] fake-claim sweep failed: {_e}")
                return self._json({"ok": True, "ts": time.time()})
        if path in ("/bkash/create", "/bkash/create/"):
            return self._handle_bkash_create()
        if path in ("/bkash/execute", "/bkash/execute/"):
            return self._handle_bkash_execute()
        if path in ("/bkash/query", "/bkash/query/"):
            return self._handle_bkash_query()
        # ---- every other gateway: /<gateway>/create --------------
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] in ("nagad", "rocket", "binance") \
                and parts[1] == "create":
            return self._handle_gateway_create(parts[0])
        return self._json({"ok": False, "error": "not found"}, 404)

    # =========================================================
    #  bKash PGW endpoints
    # =========================================================

    def _handle_bkash_create(self):
        """Create a bKash payment session.

        POST /bkash/create
        Body: {"amount": 500, "deposit_id": "dep_123", "user_id": 12345}
        Returns: {"ok": true, "bkashURL": "...", "paymentID": "..."}
        """
        raw = self._read_body()
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "invalid JSON"}, 400)

        try:
            amount = float(payload.get("amount", 0))
        except (TypeError, ValueError):
            return self._json({"ok": False, "error": "invalid amount"}, 400)

        if amount <= 0:
            return self._json({"ok": False, "error": "amount must be > 0"}, 400)

        deposit_id = str(payload.get("deposit_id", ""))

        if not bkash_pgw.is_pgw_enabled():
            return self._json({"ok": False, "error": "PGW not configured"}, 400)

        # Build callback URL — bKash will redirect here after payment
        # Use the Host header to get the tunnel URL
        host = self.headers.get("Host", f"localhost:{PORT}")
        callback = f"https://{host}/bkash/callback"

        # merchantInvoiceNumber = deposit_id (so we can find the deposit)
        result = bkash_pgw.create_payment(amount, deposit_id, callback)
        if result.get("status") == "ok":
            # Store paymentID on the deposit so callback can find it
            db.reload()
            for d in db.data.get("deposits", []):
                if str(d.get("id")) == deposit_id:
                    d["pgw_payment_id"] = result["paymentID"]
                    break
            asyncio.run(db.save())

            return self._json({
                "ok": True,
                "paymentID": result["paymentID"],
                "bkashURL": result["bkashURL"],
            })
        return self._json({"ok": False, "error": result.get("error", "create failed")}, 400)

    def _handle_bkash_callback(self):
        """bKash redirects here after user pays.

        GET /bkash/callback?paymentID=xxx&status=success
        We execute the payment and auto-approve the deposit.
        """
        from urllib.parse import urlparse, parse_qs
        parsed_url = urlparse(self.path)
        params = parse_qs(parsed_url.query)

        payment_id = (params.get("paymentID", [""])[0] or "").strip()
        status = (params.get("status", [""])[0] or "").strip()

        print(f"[PGW] Callback: paymentID={payment_id} status={status}")

        if not payment_id:
            return self._serve_html("error", "Payment ID missing")

        # Execute the payment to verify
        result = bkash_pgw.execute_payment(payment_id)
        print(f"[PGW] Execute result: {result}")

        if result.get("status") == "ok":
            # Find deposit by merchantInvoiceNumber (= deposit_id)
            trxid = result.get("trxID", "")
            amount = result.get("amount", 0)
            deposit_id = result.get("merchantInvoiceNumber", "")

            db.reload()
            deposit = None
            for d in db.data.get("deposits", []):
                if str(d.get("id")) == str(deposit_id) or d.get("pgw_payment_id") == payment_id:
                    deposit = d
                    break

            if deposit:
                asyncio.run(_approve_pgw_deposit(deposit, amount, trxid))
                return self._serve_html("success",
                    f"✅ ডিপোজিট অনুমোদিত! +{money(amount)} {db.currency}")

            return self._serve_html("success",
                f"✅ Payment successful ({money(amount)} TK, TxID: {trxid}). "
                f"Deposit auto-approved.")
        else:
            return self._serve_html("error",
                f"❌ Payment failed: {result.get('error', 'Unknown error')}")

    # ---------------------------------------------------------------
    #  Universal gateway endpoints — one for every wallet
    # ---------------------------------------------------------------
    def _handle_gateway_create(self, gateway_key: str):
        """Create a payment session with any gateway.

        POST /<gateway>/create
        Body: {"deposit_id": "...", "amount": 500, "method": "nagad"}
        """
        from payments.gateways import GATEWAYS, GATEWAY_METHOD

        raw = self._read_body()
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "invalid JSON"}, 400)

        cls = GATEWAYS.get(gateway_key)
        if not cls:
            return self._json({"ok": False, "error": "unknown gateway"}, 400)

        deposit_id = str(payload.get("deposit_id") or "").strip()
        amount = payload.get("amount")
        method = str(payload.get("method") or GATEWAY_METHOD.get(gateway_key, ""))
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            amount = 0.0
        if not deposit_id or amount <= 0:
            return self._json({"ok": False,
                               "error": "deposit_id and amount are required"}, 400)

        from payments.settlement import callback_url
        cb = callback_url(gateway_key)
        if not cb:
            # Without a public callback address the gateway has nowhere to
            # send the confirmation — say it plainly instead of failing
            # later with a confusing gateway error.
            return self._json({
                "ok": False,
                "error": "Set the public callback URL in Settings -> Auto Payment first",
            }, 400)

        result = cls.create(amount, deposit_id, cb)
        if result.get("status") == "ok":
            # Remember the payment id on the deposit so the callback can
            # find the row even when the gateway sends no reference.
            try:
                db.reload()
                for d in db.data.get("deposits", []):
                    if str(d.get("id")) == deposit_id:
                        d["pgw_payment_id"] = result.get("payment_id", "")
                        d["pgw_gateway"] = gateway_key
                        break
                asyncio.run(db.save())
            except Exception as exc:
                print(f"[{gateway_key}] could not store the payment id: {exc}")
            return self._json({
                "ok": True,
                "payment_id": result.get("payment_id", ""),
                "pay_url": result.get("pay_url", ""),
                "merchant_ref": result.get("merchant_ref", deposit_id),
            })
        return self._json({"ok": False,
                           "error": result.get("error", "create failed")}, 400)

    def _handle_gateway_callback(self, gateway_key: str):
        """The gateway redirects the customer back here after paying.

        GET /<gateway>/callback?...
        We verify with the gateway and settle the deposit.
        """
        from urllib.parse import urlparse, parse_qs
        from payments.gateways import GATEWAYS, GATEWAY_METHOD

        params = parse_qs(urlparse(self.path).query)
        cls = GATEWAYS.get(gateway_key)
        if not cls:
            return self._json({"ok": False, "error": "unknown gateway"}, 404)

        # Every gateway names its reference differently — take them all.
        payment_id = ""
        for key in ("paymentID", "payment_id", "payment_ref_id", "paymentRefId",
                    "order_id", "orderId", "merchantTradeNo", "trx_id", "id"):
            if params.get(key):
                payment_id = str(params[key][0]).strip()
                break
        status_param = ""
        for key in ("status", "Status", "statusCode", "result"):
            if params.get(key):
                status_param = str(params[key][0]).strip()
                break
        # Nagad sends the order id, Rocket sends the payment id — both
        # point at the deposit when the merchant reference is used.
        merchant_ref = ""
        for key in ("merchantInvoiceNumber", "merchant_order_id", "order_id",
                    "merchantTradeNo", "orderId"):
            if params.get(key):
                merchant_ref = str(params[key][0]).strip()
                break

        print(f"[{gateway_key}] callback: payment_id={payment_id} "
              f"status={status_param} ref={merchant_ref}")

        if not payment_id and not merchant_ref:
            return self._serve_html("error", "Payment reference missing")

        result = cls.verify(payment_id or merchant_ref)

        if result.get("status") != "ok":
            return self._serve_html("error",
                f"❌ Payment could not be verified: "
                f"{result.get('error', 'unknown error')}")

        trxid = result.get("trx_id") or payment_id
        amount = float(result.get("amount") or 0)
        dep_ref = result.get("merchant_ref") or merchant_ref
        method = GATEWAY_METHOD.get(gateway_key, "")

        db.reload()
        deposit = None
        for d in db.data.get("deposits", []):
            if (str(d.get("id")) == str(dep_ref)
                    or d.get("pgw_payment_id") == payment_id):
                deposit = d
                break
        if not deposit:
            # The gateway did not echo our reference — fall back to the
            # payment id we stored when the session was created.
            for d in db.data.get("deposits", []):
                if d.get("pgw_payment_id") == payment_id:
                    deposit = d
                    break
        if not deposit:
            return self._serve_html("error",
                "❌ Payment received, but no matching deposit was found. "
                "Please contact support with your TxID.")

        try:
            from payments.settlement import settle
            outcome = asyncio.run(settle(deposit, amount, trxid, method))
        except Exception as exc:
            print(f"[{gateway_key}] settlement failed: {exc}")
            return self._serve_html("error",
                "❌ The payment arrived but the credit failed. "
                "Please contact support with your TxID.")

        if outcome.get("status") == "approved":
            return self._serve_html("success",
                f"✅ Deposit approved! +{money(amount)} {db.currency}")
        return self._serve_html("error",
            f"❌ {outcome.get('reason', 'the deposit was not approved')}")

    def _handle_bkash_execute(self):
        """Manually execute a payment (for polling/testing).

        POST /bkash/execute
        Body: {"paymentID": "xxx"}
        """
        raw = self._read_body()
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "invalid JSON"}, 400)

        pid = str(payload.get("paymentID", "")).strip()
        if not pid:
            return self._json({"ok": False, "error": "paymentID required"}, 400)

        result = bkash_pgw.execute_payment(pid)
        return self._json(result)

    def _handle_bkash_query(self):
        """Query payment status.

        POST /bkash/query
        Body: {"paymentID": "xxx"}
        """
        raw = self._read_body()
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "invalid JSON"}, 400)

        pid = str(payload.get("paymentID", "")).strip()
        if not pid:
            return self._json({"ok": False, "error": "paymentID required"}, 400)

        result = bkash_pgw.query_payment(pid)
        return self._json({"ok": True, "result": result})

    def _serve_html(self, kind: str, message: str):
        """Serve a simple HTML page for the bKash callback redirect."""
        bg = "#f0fdf4" if kind == "success" else "#fef2f2"
        color = "#15803d" if kind == "success" else "#dc2626"
        icon = "✅" if kind == "success" else "❌"
        html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>bKash Payment</title></head>
<body style="background:{bg};display:flex;align-items:center;justify-content:center;
min-height:100vh;margin:0;font-family:'Segoe UI',sans-serif">
<div style="text-align:center;padding:40px;background:#fff;border-radius:16px;
box-shadow:0 4px 20px rgba(0,0,0,0.1);max-width:420px">
<div style="font-size:3rem;margin-bottom:12px">{icon}</div>
<h2 style="color:{color};margin:0 0 12px">{'সফল!' if kind=='success' else 'ব্যর্থ!'}</h2>
<p style="color:#555;font-size:1rem;line-height:1.6">{message}</p>
<p style="color:#999;font-size:0.85rem;margin-top:20px">
এই পেজ বন্ধ করে Telegram এ ফিরে যান।</p>
</div></body></html>"""
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # =========================================================
    #  SMS endpoint (unchanged)
    # =========================================================

    def _handle_sms(self):

        raw = self._read_body()

        # Optional HMAC check
        sig = self.headers.get("X-Signature", "") or self.headers.get("X-Hub-Signature-256", "")
        if not _verify_secret(raw, sig):
            print(f"[warn] SMS webhook: invalid signature - rejected "
                  f"(recv={str(sig)[:12]}..., expected={_sig_preview(raw)[:12]}..., "
                  f"{len(raw)} bytes)")
            return self._json({"ok": False, "error": "invalid signature"}, 403)

        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:
            print(f"[warn] SMS webhook: invalid JSON ({len(raw)} bytes): "
                  f"{raw[:200]!r} - {exc}")
            return self._json({"ok": False, "error": "invalid JSON"}, 400)

        # ---- phone-app live connection test — answered here, never as SMS ----
        _test = connection_test(payload, raw, sig)
        if _test is not None:
            return self._json(_test[1], _test[0])

        # ---- normalise SMS fields ----
        # Different forwarder apps use different field names
        sender = str(
            payload.get("from") or payload.get("sender") or
            payload.get("address") or ""
        ).strip()
        body = str(
            payload.get("body") or payload.get("message") or
            payload.get("text") or payload.get("sms") or ""
        ).strip()

        # Track device last-seen so dashboard can show online/offline.
        # The APK sends a "key" field with every SMS payload.
        _reader_key = str(payload.get("key", "") or "").strip()
        if _reader_key:
            record_device_ping(_reader_key, str(payload.get("name", "")).strip())

        # [Problem 1.3] Verbose debug logging BEFORE parse
        print(f"[SMS-IN] sender={sender!r} body_preview={body[:80]!r}")
        _recent_sms.append({"sender": sender, "body_preview": body[:80],
                             "time": time.time()})

        if not body:
            print(f"[warn] SMS webhook: empty body - payload keys were "
                  f"{list(payload or {})!r}")
            # A ping to /sms/test is a health check, not a broken SMS — never
            # fail (or log a warning) for it.
            if self.path.split("?", 1)[0].rstrip("/").endswith("/sms/test"):
                return self._json({"ok": True, "test": True, "time": time.time()})
            return self._json({"ok": False, "error": "empty SMS body"}, 400)

        # ---- bKash check ----
        if not _is_bkash(sender, body):
            return self._json({"ok": True, "skipped": True, "reason": "not a bKash SMS"})

        # ---- parse ----
        parsed = parse_bkash_sms(body)

        # [Problem 1.3] Verbose debug logging AFTER parse
        print(f"[SMS-PARSE] result={parsed!r}")

        if not parsed:
            print(f"[warn] Could not parse bKash SMS: {body[:120]}")
            return self._json({"ok": False, "error": "could not parse SMS", "body": body[:200]})

        # ---- process (async) ----
        result = asyncio.run(process_sms(parsed))

        # [Problem 1.3] Verbose debug logging AFTER process
        print(f"[SMS-RESULT] {result!r}")
        _recent_results.append(result)

        # This SMS proves the phone is alive — opportunistically sweep for
        # claims whose TrxID never matched anything (throttled inside).
        try:
            asyncio.run(maybe_reject_fake_claims())
        except Exception as _e:
            print(f"[warn] fake-claim sweep failed: {_e}")

        return self._json({"ok": True, "result": result})


# ---------------------------------------------------------------
#  Entry point
# ---------------------------------------------------------------

def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), SMSHandler)
    print(f"\n  +==============================================+")
    print("  |   AutoStore - Payment Server (SMS + PGW)     |")
    print(f"  |   Running on  http://localhost:{PORT}           |")
    print("  +==============================================+\n")
    print("  > Expose via tunnel:")
    print(f"      cloudflared tunnel --url http://localhost:{PORT}")
    print("  > SMS auto-approve: SMS Forwarder -> <tunnel>/sms")
    print("  > bKash PGW: callback -> <tunnel>/bkash/callback")
    print("  > Admin Panel -> Settings -> bKash PGW tab\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
