# -*- coding: utf-8 -*-
"""
==============================================================
  AutoStore — one settlement engine for every auto-payment gateway
==============================================================

  bKash PGW, Nagad PGW, Rocket (via acquirer) and Binance Pay all
  end the same way: the gateway tells us "this order was paid,
  this is the amount, this is the transaction id" — and we settle
  the deposit.

  That part lives HERE, once. The gateway adapters only speak to
  their own API; this module does the money, the duplicate check,
  the referral commission and the notifications. So adding a
  wallet never means writing settlement code again.

  ─────────────────────────────────────────────────────────────
  Why the shop needs no 24/7 server for this
  ─────────────────────────────────────────────────────────────
  The gateway calls US when the customer pays (the callback).
  The checkout page, the verification and the credit all happen
  inside that callback — so the bot may be asleep while the
  customer pays; the callback is what wakes it up.

  The owner only has to give the gateway a PUBLIC HTTPS address
  for the callback (a tunnel, or the cPanel mirror in
  payments/passthrough_app.py). Once that URL is set, the payment
  path needs nothing else running.
"""

from __future__ import annotations

import time

from payments.gateways import CRYPTO_GATEWAYS, gateway_for


def _settings_block() -> dict:
    try:
        from storage import db
        cfg = db.setting("payment_gateways") or {}
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def callback_base() -> str:
    """The public HTTPS base URL the gateways call back to.

    The owner sets it ONCE (Settings → Auto Payment). Everything —
    bKash, Nagad, Rocket, Binance — uses the same base, so there
    is one address to give to every provider.
    """
    cfg = _settings_block()
    base = str(cfg.get("callback_base") or "").strip().rstrip("/")
    if base:
        return base
    # Backward compatibility: a shop that already had the old
    # single-gateway "pgw_callback_url" (https://host/bkash/callback)
    # keeps working — the /bkash/callback suffix is stripped off.
    try:
        from storage import db
        old = str(db.setting("pgw_callback_url") or "").strip().rstrip("/")
    except Exception:
        old = ""
    if old:
        for suffix in ("/bkash/callback", "/callback"):
            if old.endswith(suffix):
                return old[: -len(suffix)].rstrip("/")
        return old
    return ""


def callback_url(gateway_key: str) -> str:
    """The exact callback URL for one gateway."""
    base = callback_base()
    if not base:
        return ""
    return f"{base}/{gateway_key}/callback"


def is_enabled(method_key: str) -> bool:
    """True when a method has a working auto-payment gateway."""
    cls = gateway_for(method_key)
    if not cls:
        return False
    try:
        return bool(cls.is_configured())
    except Exception:
        return False


async def settle(deposit: dict, amount: float, trxid: str,
                 method_key: str = "") -> dict:
    """Credit a deposit that a gateway confirmed as paid.

    Same rules as the bKash PGW path that already ships:
      • the TrxID is burn-once (one payment can never credit twice)
      • a TK payment is converted with the owner's dollar rate
      • a CRYPTO payment is credited 1:1 — no rate
      • the referral commission is paid out
      • the customer and the admin are both notified

    Returns a result dict.
    """
    from payments.sms_webhook import (
        _notify_admin, _notify_user, _row_unit, bdt_to_usd,
    )
    import config
    from storage import db

    user_id = int(deposit.get("user_id", 0))
    dep_id = deposit.get("id", "")
    cur = _row_unit(deposit)
    method_key = method_key or str(deposit.get("method") or "")

    # ---- 1. the TrxID is burn-once ------------------------------
    dupes = db.deposits_using_txid(trxid, exclude_id=dep_id)
    if dupes:
        deposit["status"] = "rejected"
        deposit["txid"] = trxid
        deposit["note"] = (
            (deposit.get("note") or "")
            + f" — auto-reject: TxID {trxid} already used in deposit "
            + str(dupes[0].get("id"))
        ).strip(" —")
        deposit["handled_at"] = time.time()
        await db.save()
        await _notify_user(
            config.BOT_TOKEN, user_id,
            "❌ *Deposit rejected!*\n"
            f"🎭 This TxID (`{trxid}`) was already used in another "
            "request.\n"
            "A TxID can only be used once."
        )
        await _notify_admin(
            config.BOT_TOKEN,
            f"🛑 *Auto-deposit rejected* — duplicate TxID\n"
            f"👤 `{user_id}` • TxID `{trxid}` • dep `{dep_id}`"
        )
        return {"status": "rejected", "reason": "duplicate TxID",
                "deposit_id": dep_id}

    # ---- 2. the amount in the customer's balance currency ---------
    if method_key in CRYPTO_GATEWAYS:
        # Crypto is credited 1:1 — there is no TK to convert.
        usd_amount = amount
    elif deposit_currency_is_bdt(deposit):
        usd_amount = bdt_to_usd(amount)
    else:
        usd_amount = amount

    # Write the decision BEFORE the balance: add_balance() itself
    # saves, and that save must already carry status=approved.
    deposit["status"] = "approved"
    deposit["amount"] = amount
    deposit["credited"] = True
    deposit["credited_amount"] = usd_amount
    deposit["paid_amount"] = amount
    deposit["txid"] = trxid
    deposit["auto"] = True
    deposit["gateway"] = method_key
    deposit["pgw"] = True
    deposit["approved_at"] = time.time()
    new_balance = await db.add_balance(user_id, usd_amount)
    await db.save()

    # ---- 3. the referral commission (5% for 30 days) ---------------
    payer_rec = db.get_user(user_id) or {}
    ref_by = payer_rec.get("ref_by")
    if (ref_by and int(ref_by) != user_id
            and db.setting("referral_enabled") is not False
            and db.referral_commission_eligible(payer_rec)):
        rate = float(db.setting("referral_commission") or 0)
        if rate > 0:
            referrer = db.get_user(int(ref_by))
            if referrer:
                commission = round(usd_amount * rate / 100.0, 2)
                if commission > 0:
                    referrer["ref_earnings"] = round(
                        float(referrer.get("ref_earnings", 0)) + commission, 2)
                    referrer["balance"] = round(
                        float(referrer.get("balance", 0)) + commission, 2)
                    await db.save()
                    await _notify_user(
                        config.BOT_TOKEN, int(ref_by),
                        f"🎁 *Referral commission!*\n💰 +{commission} {db.currency}")

    # ---- 4. tell everybody --------------------------------------
    gained = f"+{usd_amount} {cur}"
    if not payment_is_crypto(method_key) and usd_amount != amount:
        gained += f" (converted: *+{amount} {db.currency}*)"
    await _drop_waiting_safe(deposit)
    await _notify_user(
        config.BOT_TOKEN, user_id,
        f"✅ *Deposit approved!* ({method_label(method_key)})\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 {gained}\n"
        f"🏦 Balance: *{new_balance} {db.currency}*\n"
        f"🧾 TxID: `{trxid}`"
    )
    await _notify_admin(
        config.BOT_TOKEN,
        f"✅ *Auto-deposit*\n"
        f"👤 `{user_id}` • {gained} • TxID `{trxid}`"
    )
    return {"status": "approved", "deposit_id": dep_id,
            "credited": usd_amount, "txid": trxid}


# ---------------------------------------------------------------
#  Small helpers (kept local so this module has no import cycle)
# ---------------------------------------------------------------
def deposit_currency_is_bdt(deposit: dict) -> bool:
    try:
        from storage import deposit_currency
        return deposit_currency(deposit) == "BDT"
    except Exception:
        return False


def payment_is_crypto(method_key: str) -> bool:
    return method_key in CRYPTO_GATEWAYS


def method_label(method_key: str) -> str:
    return {
        "bkash": "bKash",
        "nagad": "Nagad",
        "rocket": "Rocket",
        "usdt": "Binance Pay",
    }.get(method_key, "Auto Payment")


async def _drop_waiting_safe(deposit: dict) -> None:
    try:
        from payments.sms_webhook import _drop_waiting
        await _drop_waiting(deposit)
    except Exception:
        pass
