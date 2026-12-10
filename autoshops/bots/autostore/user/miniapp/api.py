# -*- coding: utf-8 -*-
"""store_web/api.py — REST API for the Telegram Mini App."""
from __future__ import annotations
import hashlib, hmac as _hmac, json, os, re, sys, time, urllib.parse, urllib.request, secrets, threading
# The project modules live in bots/autostore/<role>/ — importing
# `core` puts them all on sys.path (core/__init__.py does it).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "core"))
import core  # noqa: E402,F401

import config
from flask import Blueprint, jsonify, request, Response
from storage import (
    db, deposit_claimed, deposit_paid, deposit_remaining, deposit_unit,
    deposit_is_partial, money, safe_float, fmt_ts,
    method_currency, owner_id, admin_id_list,
)

store_api = Blueprint("store_api", __name__, url_prefix="/store/api")

# ── Helpers ───────────────────────────────────────────────────────────────────

def _fmt_ts(ts):
    try:
        import time as _t
        return _t.strftime("%Y-%m-%d %H:%M", _t.localtime(float(ts or 0)))
    except Exception:
        return ""


def _verify_telegram_init(init_data: str) -> dict | None:
    # LIVE token: the panel can change data/.secrets at any moment, and a
    # stale token makes every initData hash fail → the visitor silently
    # becomes "Guest" with no balance, no orders, no deposits.
    token = (config.get_bot_token() or "").strip()
    if not token or not init_data:
        return None
    try:
        parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        check_hash = parsed.pop("hash", "")
        if not check_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = _hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = _hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not _hmac.compare_digest(expected, check_hash):
            return None
        auth_date = int(parsed.get("auth_date", 0))
        # Reduce TTL to 24 hours (Telegram recommends ≤24h; 7 days is too long)
        if auth_date and time.time() - auth_date > 86400:
            return None
        return json.loads(parsed.get("user", "{}"))
    except Exception:
        return None


# ── OTP-verified session (plain-browser "Connect account") ─────────────
# The Mini App carries Telegram's signed initData; a visitor in a normal
# browser has none, so the OTP flow (enter Telegram ID → bot sends a
# 6-digit code) proves ownership and this token carries that proof for
# the next 7 days.  HMAC-SHA256 keyed off the BOT_TOKEN — possession of
# the token is exactly as strong as possession of valid initData, and
# nothing can be minted without the token secret.
SESSION_TTL = 7 * 86400


def _session_secret() -> bytes:
    return _hmac.new(b"store-session-v1",
                     (config.get_bot_token() or "store-session").encode(),
                     hashlib.sha256).digest()


def _issue_session(uid: int) -> str:
    exp = int(time.time()) + SESSION_TTL
    payload = f"{uid}:{exp}"
    sig = _hmac.new(_session_secret(), payload.encode(),
                    hashlib.sha256).hexdigest()[:40]
    return f"{uid}:{exp}:{sig}"


def _check_session(token: str) -> int | None:
    try:
        uid_s, exp_s, sig = str(token).split(":", 2)
        uid, exp = int(uid_s), int(exp_s)
        payload = f"{uid}:{exp}"
        want = _hmac.new(_session_secret(), payload.encode(),
                         hashlib.sha256).hexdigest()[:40]
        if uid > 0 and exp >= time.time() and _hmac.compare_digest(want, sig):
            return uid
    except Exception:
        pass
    return None


def _get_tg_user(require_verified: bool = False) -> dict | None:
    """Resolve the caller's Telegram identity.

    Accepted proofs, strongest first:
      1. an OTP session (issued only after the bot mailed the owner a
         6-digit code and it matched) — the plain-browser connect;
      2. cryptographically-verified Telegram initData.

    With NO proof the caller is a guest — write endpoints
    (require_verified=True) refuse, and read endpoints no longer accept
    a bare ``?uid=``: that fallback let anyone read any account's
    balance, delivered credentials and deposit history just by changing
    the query parameter.
    """
    body = request.get_json(force=True, silent=True) or {}

    sess = (request.headers.get("X-Store-Session", "").strip()
            or str(body.get("session", "") or "").strip()
            or str(request.args.get("session", "") or "").strip())
    if sess:
        uid = _check_session(sess)
        if uid:
            return {"id": uid, "first_name": "", "username": "",
                    "_session": True}

    auth = request.headers.get("X-Telegram-Init-Data", "").strip()
    if not auth:
        auth = str(body.get("initData", "") or request.args.get("initData", "")).strip()
    if auth:
        verified = _verify_telegram_init(auth)
        if verified and verified.get("id"):
            return verified

    return None


def _blocked_api_error(uid) -> object | None:
    """Blocked users can't use the Mini App either.

    Bot-side buttons already refuse them (utils.block_gate); the Mini App
    is a second front door, so every MUTATING store route checks this and
    fails with the same owner-approved notice. Read-only catalogue stays
    visible — Support always reachable via the bot.
    """
    try:
        db.reload()
        rec = (db.data.get("users") or {}).get(str(int(uid or 0))) or {}
    except Exception:
        return None   # unreadable db never locks everyone out
    if rec.get("blocked"):
        return jsonify({
            "ok": False,
            "blocked": True,
            "error": "⛔️ Your account is blocked. Please talk to Support — they are the only ones who can help.",
        }), 403
    return None


def _ensure_user(tg: dict) -> dict | None:
    if not tg:
        return None
    uid = int(tg.get("id", 0))
    if not uid:
        return None
    db.reload()
    rec = db.user(uid)
    changed = False
    name = (tg.get("first_name", "") + " " + tg.get("last_name", "")).strip()
    if name and rec.get("name") != name:
        rec["name"] = name
        changed = True
    uname = tg.get("username", "")
    if uname and rec.get("username") != uname:
        rec["username"] = uname
        changed = True
    if changed:
        try:
            db._sync_save()
        except Exception:
            pass
    return rec


def _notify_user(uid: int, text: str, reply_markup=None, parse_mode="Markdown"):
    try:
        import urllib.request as _ur
        # Premium-emoji upgrade: faces → <tg-emoji> and the parse mode is
        # switched to HTML when anything was upgraded (see utils.premiumize).
        try:
            from utils import premiumize
            text, parse_mode = premiumize(str(text or ""), parse_mode)
        except Exception:
            pass
        payload = {"chat_id": uid, "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = {"inline_keyboard": reply_markup}
        tok = (config.get_bot_token() or "").strip()
        if not tok:
            return
        req = _ur.Request(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        _ur.urlopen(req, timeout=5)
    except Exception:
        pass


def _notify_admin(text: str, parse_mode: str = "HTML"):
    """Ping the owner (and every sub-admin) about a web-store event.

    Uses storage.owner_id()/admin_id_list() — the settings block stores
    ``admin_id``/``admins``, never ``owner_id``, so the old
    ``settings.get("owner_id")`` lookup was always None and, whenever
    config.ADMIN_ID was unset in the environment, every alert was sent
    to chat_id 0 and silently dropped.
    """
    try:
        targets = []
        try:
            targets.append(int(owner_id() or 0))
        except Exception:
            pass
        try:
            targets.extend(int(a) for a in (admin_id_list() or []) if a)
        except Exception:
            pass
        if not targets:
            aid = int(config.get_active_admin_id() or 0)
            if aid:
                targets = [aid]
        seen = set()
        for chat_id in targets:
            if chat_id and chat_id not in seen:
                seen.add(chat_id)
                _notify_user(chat_id, text, parse_mode=parse_mode)
    except Exception:
        pass


# ── Endpoints ─────────────────────────────────────────────────────────────────

@store_api.route("/shop/info")
def shop_info():
    db.reload()
    return jsonify({
        "ok": True,
        "name": db.setting("shop_name") or "Auto Store",
        "currency": db.currency,
        "support": db.setting("admin_username") or "",
        "usd_rate": safe_float(db.setting("dollar_rate") or 0),
    })


def _guest_reason() -> str:
    """WHY this caller is a Guest — so the Mini App can say something
    useful instead of silently showing an empty account.

    The old answer was always "guest", which hid the real fault: a stale
    bot token in the web process made every initData hash fail, so real
    Telegram users were treated like strangers.
    """
    body = request.get_json(force=True, silent=True) or {}
    sess = (request.headers.get("X-Store-Session", "").strip()
            or str(body.get("session", "") or "").strip())
    auth = (request.headers.get("X-Telegram-Init-Data", "").strip()
            or str(body.get("initData", "") or "").strip())
    if not (config.get_bot_token() or "").strip():
        return "no_bot_token"
    if auth:
        return "initdata_rejected"     # sent, but the hash did not verify
    if sess:
        return "session_expired"       # OTP session older than 7 days
    return "not_in_telegram"           # opened in a plain browser


@store_api.route("/me")
def me():
    tg = _get_tg_user()
    usd_rate = safe_float(db.setting("dollar_rate") or 0)
    if not tg:
        return jsonify({"ok": True, "guest": True,
                        "reason": _guest_reason(), "data": {
            "id": 0, "name": "Guest", "username": "", "balance": 0.0,
            "currency": db.currency, "total_orders": 0, "total_spent": 0.0,
            "ref_code": "", "ref_earnings": 0.0, "usd_rate": usd_rate,
        }})
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "Could not create user"}), 500
    uid = int(tg.get("id", 0))
    total_orders = len([o for o in (db.data.get("orders") or []) if o.get("user_id") == uid])
    return jsonify({"ok": True, "guest": False, "data": {
        "id": uid,
        "name": rec.get("name", ""),
        "username": rec.get("username", ""),
        "balance": round(safe_float(rec.get("balance")), 2),
        "currency": db.currency,
        "total_orders": rec.get("total_orders") or total_orders,
        "total_spent": round(safe_float(rec.get("total_spent")), 2),
        "ref_code": rec.get("ref_code", ""),
        "ref_earnings": round(safe_float(rec.get("ref_earnings")), 2),
        "usd_rate": usd_rate,
        "blocked": bool(rec.get("blocked")),
    }})


@store_api.route("/products")
def products():
    db.reload()
    cat_id = request.args.get("cat", "").strip()
    result = []
    for p in (db.data.get("products") or []):
        if not p.get("on", True):
            continue
        if cat_id and p.get("cat") != cat_id:
            continue
        stock = p.get("stock", 0)
        fake_on = p.get("fake_on", False)
        fake_stock = int(p.get("fake_stock") or 0)
        display_stock = (stock + fake_stock) if fake_on else stock
        result.append({
            "id": p["id"], "name": p.get("name", ""), "desc": p.get("desc", ""),
            "price": float(p.get("price", 0)), "emoji": p.get("emoji", "📦"),
            "cat": p.get("cat", ""), "stock": display_stock,
            "in_stock": stock > 0 or bool(p.get("content")),
            "delivery_mode": p.get("delivery_mode", "auto"),
            "currency": db.currency,
        })
    # Build category list
    cats = []
    for c in (db.data.get("categories") or []):
        if c.get("id") and c.get("on", True):
            cats.append({"id": c["id"], "name": c.get("name", ""), "emoji": c.get("emoji", "📦")})
    return jsonify({"ok": True, "data": result, "categories": cats, "currency": db.currency})


@store_api.route("/orders")
def user_orders():
    tg = _get_tg_user()
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    orders = sorted(
        [o for o in (db.data.get("orders") or []) if o.get("user_id") == uid],
        key=lambda o: o.get("time", 0), reverse=True
    )[:50]
    result = [{
        "id": o.get("id"), "invoice": o.get("invoice", ""),
        "name": o.get("name", ""), "emoji": o.get("emoji", "📦"),
        "qty": o.get("qty", 1), "total": round(safe_float(o.get("total")), 2),
        "status": o.get("status", ""), "time": _fmt_ts(o.get("time", 0)),
        "delivered": bool(o.get("delivered")),
        "items_count": len(o.get("delivered") or []),
        "currency": db.currency,
    } for o in orders]
    return jsonify({"ok": True, "data": result, "currency": db.currency})


@store_api.route("/orders/<order_id>/items")
def order_items(order_id):
    tg = _get_tg_user()
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    order = next((o for o in (db.data.get("orders") or [])
                  if str(o.get("id")) == str(order_id) and o.get("user_id") == uid), None)
    if not order:
        return jsonify({"ok": False, "error": "Not found"}), 404
    return jsonify({
        "ok": True, "data": {
            "name": order.get("name", ""), "invoice": order.get("invoice", ""),
            "delivered": list(order.get("delivered") or []),
            "status": order.get("status", ""),
        }
    })


def _methods_config() -> dict:
    """The owner's payment-method rows, with the shipped defaults as fallback."""
    raw = db.setting("payment_methods_config") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    if not isinstance(raw, dict) or not raw:
        try:
            raw = {k: dict(v, on=True) for k, v in (config.DEPOSIT_METHODS or {}).items()}
        except Exception:
            raw = {}
    return raw


def _instant_settle_in_background(txid: str) -> None:
    """Consume the "payment arrived before the claim" pool for this TxID.

    The bot path calls _try_instant_settle() right after creating the
    deposit; without the same call here a store claim whose SMS had
    already landed stayed pending forever, and the fake-TrxID sweeper
    then auto-rejected the REAL customer ("flag_reason=fake_txid") while
    their money sat in unmatched_payments, ignored.
    """
    def _worker():
        try:
            import asyncio as _aio

            async def _run():
                grace = float(db.setting("late_claim_minutes", 1440) or 1440)
                parsed = await db.take_recent_payment(txid, grace_minutes=grace)
                if not parsed:
                    return False
                from payments.sms_webhook import process_sms
                await process_sms(parsed)
                return True
            if _aio.run(_run()):
                print(f"[store] instant settle: TxID {txid} processed")
        except Exception as exc:
            print(f"[warn] store instant settle failed for TxID={txid}: {exc}")
    threading.Thread(target=_worker, daemon=True).start()


def _pool_has_payment(txid: str) -> bool:
    """Is a verified SMS payment for this TxID already in the pool?"""
    try:
        want = "".join(c for c in str(txid).upper() if c.isalnum())
        grace = float(db.setting("late_claim_minutes", 1440) or 1440) * 60.0
        for p in (db.data.get("unmatched_payments") or []):
            if (str(p.get("txid", "")).upper() == want
                    and safe_float(p.get("at", 0)) >= time.time() - grace):
                return True
    except Exception:
        pass
    return False


@store_api.route("/deposit/methods")
def deposit_methods():
    db.reload()
    raw = _methods_config()
    methods = []
    for key, cfg in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(cfg, dict) or not cfg.get("on", True):
            continue
        # The canonical per-method currency is ``currency`` ("BDT"/"USD")
        # — that is what both admin panels write (admin_panel.py
        # `row["currency"] = ...`) and what data/database.json holds.
        # The old ``is_bdt`` read was always None here, so bKash/Nagad/
        # Rocket were advertised as USDT with no exchange rate and the
        # user typed the wrong number on every local deposit.
        cur = str(cfg.get("currency") or "").strip().upper()
        if not cur:
            cur = "BDT" if cfg.get("is_bdt") else str(method_currency(key) or "").strip().upper()
        is_bdt = cur == "BDT"
        methods.append({
            "key": key, "name": cfg.get("name", key), "emoji": cfg.get("emoji", "💳"),
            # Premium custom-emoji id of the real brand logo (bKash/Nagad/
            # Rocket/Binance Pay). The Mini App cannot render <tg-emoji>,
            # so it fetches the picture through /deposit/emoji-picture.
            "icon": str(cfg.get("icon") or "").strip(),
            "account": cfg.get("account", ""), "note": cfg.get("note", ""),
            "min": float(cfg.get("min_amount") or 0),
            "currency": "BDT" if is_bdt else db.currency,
            "dollar_rate": safe_float(db.setting("dollar_rate") or 0) if is_bdt else 0,
        })
    return jsonify({"ok": True, "data": methods, "currency": db.currency})


# ── Brand-logo pictures for the Mini App ─────────────────────────────────────
# A web page cannot render Telegram's <tg-emoji>, so the deposit cards need
# the picture as a plain <img>. This resolves the custom-emoji id through
# Telegram (getCustomEmojiStickers → thumbnail file_id → getFile) and streams
# the webp back. Both the file_path and the image bytes are cached: the four
# brand logos never change, so Telegram is asked once per id per boot.
_emoji_pic_path: dict = {}    # custom-emoji id -> Telegram file_path
_emoji_pic_bytes: dict = {}   # custom-emoji id -> (image bytes, content_type)


@store_api.route("/deposit/emoji-picture")
def deposit_emoji_picture():
    """Serve a payment-method logo (Premium custom-emoji) as an image.

    Only 15–25 digit ids are accepted; the id is resolved through
    Telegram's own API and the bytes are streamed back with a long
    cache header. The BOT token never appears in any response, and a
    dead id just falls back to the text emoji in the page.
    """
    eid = str(request.args.get("id") or "").strip()
    if not re.fullmatch(r"\d{15,25}", eid):
        return jsonify({"ok": False, "error": "invalid emoji id"}), 400
    # Only the owner's configured method logos are served: this endpoint is
    # public, and an open id proxy would let anyone burn the bot's daily
    # getFile quota on random ids.
    allowed = set()
    for src in (_methods_config(), config.DEPOSIT_METHODS or {}):
        if isinstance(src, dict):
            for row in src.values():
                if isinstance(row, dict):
                    ico = str(row.get("icon") or "").strip()
                    if re.fullmatch(r"\d{15,25}", ico):
                        allowed.add(ico)
    if eid not in allowed:
        return jsonify({"ok": False, "error": "unknown emoji"}), 404
    token = (config.get_bot_token() or "").strip()
    if not token:
        return jsonify({"ok": False, "error": "BOT_TOKEN not configured"}), 500

    cached = _emoji_pic_bytes.get(eid)
    if cached:
        return Response(cached[0], mimetype=cached[1],
                        headers={"Cache-Control": "public, max-age=86400"})

    import urllib.error as _uerr
    # 1) id → the sticker's static thumbnail file_id → file_path
    if eid not in _emoji_pic_path:
        try:
            req = urllib.request.Request(
                "https://api.telegram.org/bot" + token + "/getCustomEmojiStickers",
                data=json.dumps({"custom_emoji_ids": [eid]}).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            resp = json.loads(urllib.request.urlopen(req, timeout=10).read())
            rows = resp.get("result") or []
            if not rows:
                return jsonify({"ok": False, "error": "unknown emoji"}), 404
            row = rows[0]
            # thumbnail = small static webp (works for animated packs too)
            thumb = (row.get("thumbnail") or {}).get("file_id") or row.get("file_id") or ""
            if not thumb:
                return jsonify({"ok": False, "error": "no image for this emoji"}), 404
        except _uerr.HTTPError as exc:
            print(f"[warn] emoji-picture stickers HTTP {exc.code} for {eid}")
            return jsonify({"ok": False, "error": "Telegram lookup failed"}), 502
        except Exception as exc:
            # str(exc) can embed the bot token — log server-side only.
            print(f"[warn] emoji-picture stickers failed for {eid}: {type(exc).__name__}")
            return jsonify({"ok": False, "error": "Telegram lookup failed"}), 502

        # file_id → file_path (validated before it ever reaches urlopen)
        try:
            encoded = urllib.parse.quote(thumb, safe="")
            with urllib.request.urlopen(
                    f"https://api.telegram.org/bot{token}/getFile?file_id={encoded}",
                    timeout=10) as r:
                tg = json.loads(r.read().decode("utf-8"))
            path = (tg.get("result") or {}).get("file_path") or ""
            if not tg.get("ok") or not re.fullmatch(r"[-A-Za-z0-9_/.]+", path or ""):
                return jsonify({"ok": False, "error": "bad file path"}), 502
            _emoji_pic_path[eid] = path
        except Exception as exc:
            print(f"[warn] emoji-picture getFile failed for {eid}: {type(exc).__name__}")
            return jsonify({"ok": False, "error": "Telegram lookup failed"}), 502

    # 3) file_path → bytes
    try:
        with urllib.request.urlopen(
                f"https://api.telegram.org/file/bot{token}/{_emoji_pic_path[eid]}",
                timeout=15) as r:
            data = r.read()
    except _uerr.HTTPError as exc:
        _emoji_pic_path.pop(eid, None)  # expired — resolve again next time
        print(f"[warn] emoji-picture CDN HTTP {exc.code} for {eid}")
        return jsonify({"ok": False, "error": "image fetch failed"}), 502
    except Exception as exc:
        print(f"[warn] emoji-picture CDN failed for {eid}: {type(exc).__name__}")
        return jsonify({"ok": False, "error": "image fetch failed"}), 502

    ext = (_emoji_pic_path[eid].rsplit(".", 1)[-1].lower()
           if "." in _emoji_pic_path[eid] else "")
    ctype = {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg",
             "jpeg": "image/jpeg", "gif": "image/gif"}.get(ext, "image/webp")
    _emoji_pic_bytes[eid] = (data, ctype)
    if len(_emoji_pic_bytes) > 128:  # tiny LRU-ish bound
        _emoji_pic_bytes.pop(next(iter(_emoji_pic_bytes)))
    return Response(data, mimetype=ctype,
                    headers={"Cache-Control": "public, max-age=86400"})


@store_api.route("/deposit", methods=["POST"])
@store_api.route("/deposit/submit", methods=["POST"])
def submit_deposit():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    blk = _blocked_api_error(uid)
    if blk: return blk
    body = request.get_json(force=True, silent=True) or {}
    method_key = str(body.get("method", "")).strip()
    amount = safe_float(body.get("amount", 0))
    txid = str(body.get("txid", "")).strip()
    if not method_key: return jsonify({"ok": False, "error": "method required"}), 400
    if amount <= 0: return jsonify({"ok": False, "error": "amount must be > 0"}), 400
    if not txid: return jsonify({"ok": False, "error": "txid required"}), 400
    # Bounded, injection-free shape (also keeps backticks/`<` out of the
    # Telegram cards built from it). Real TrxIDs are alphanumeric with
    # dashes/slashes; 4..64 chars.
    if not re.fullmatch(r"[\w\-:/. +#@]{4,64}", txid):
        return jsonify({"ok": False, "error": "Invalid TxID format"}), 400
    db.reload()
    # The method must EXIST and be switched ON. An arbitrary string used
    # to pass the old non-empty check, name itself into the row, and —
    # with no currency on the row — resolve to USD, so a 500 TK bKash
    # payment credited 500 USDT (~4 USD) at the SMS auto-approve.
    raw = _methods_config()
    method_cfg = raw.get(method_key)
    if not isinstance(method_cfg, dict) or not method_cfg.get("on", True):
        return jsonify({"ok": False,
                        "error": "Unknown or disabled payment method"}), 400
    method_name = str(method_cfg.get("name", method_key))
    min_amt = safe_float(method_cfg.get("min_amount", 0) or 0)
    if min_amt and amount < min_amt:
        return jsonify({"ok": False,
                        "error": f"Minimum deposit for this method is {min_amt:g}"}), 400
    _ensure_user(tg)
    # Same burn-once key as storage.create_deposit and the SMS engine, so
    # "9XK7-P2" and "9xkp2" can never both open a claim (the old compare
    # was a raw lowercase string match on this one path only).
    from storage import txid_key, deposit_txids
    want_key = txid_key(txid)
    if want_key:
        for d in (db.data.get("deposits") or []):
            if want_key in deposit_txids(d):
                # Count the duplicate attempt: 2nd = warning, 3rd = the
                # account is blocked automatically (same rules as the bot).
                verdict = {"action": "reject", "attempts": 0, "blocked": False}
                try:
                    verdict = db.txid_fraud_attempt_sync(uid, txid)
                except Exception:
                    pass
                action = str(verdict.get("action") or "reject")
                attempts = int(verdict.get("attempts") or 0)
                limit = int(verdict.get("limit") or 3)
                if action == "block":
                    return jsonify({
                        "ok": False, "error": "account_blocked",
                        "message": (
                            "🚫 Your account has been blocked — you tried "
                            "to reuse a Transaction ID. Contact Custom "
                            "Support for help."
                        ), "attempts": attempts, "limit": limit,
                    }), 403
                if action == "warn":
                    return jsonify({
                        "ok": False, "error": "duplicate_txid",
                        "message": (
                            "⚠️ WARNING: this TxID was already used! "
                            f"Duplicate attempts {attempts}/{limit} — one "
                            "more and your account will be blocked. Send "
                            "a NEW TrxID from a new payment."
                        ), "attempts": attempts, "limit": limit,
                    }), 400
                return jsonify({
                    "ok": False, "error": "duplicate_txid",
                    "message": "This TxID was already used — send a new one.",
                    "attempts": attempts, "limit": limit,
                }), 400
    import html as _html
    esc = _html.escape
    dep_id = "dep_" + secrets.token_hex(8)
    # Optional screenshot (base64 data URL) from the Mini App — saved to
    # disk, only the filename rides in the DB. dep_id is created FIRST:
    # the old order used it above its assignment, the UnboundLocalError
    # was swallowed by the bare `except`, and NO screenshot ever saved
    # (the user was still told it had been sent).
    photo_b64 = str(body.get("photo") or "").strip()
    photo_file = None
    if photo_b64 and photo_b64.startswith("data:image"):
        try:
            import base64 as _b64, os as _os
            photos_dir = _os.path.join(config.get_active_data_dir(), "photos")
            _os.makedirs(photos_dir, exist_ok=True)
            _header, _data = photo_b64.split(",", 1)
            _ext = "jpg" if "jpeg" in _header else "png"
            photo_file = f"dep_{dep_id}.{_ext}"
            with open(_os.path.join(photos_dir, photo_file), "wb") as _fh:
                _fh.write(_b64.b64decode(_data))
        except Exception:
            photo_file = None
    # Row shaped exactly like storage.create_deposit(): without
    # currency / paid_amount / parts / credited the SMS engine and the
    # approval screens had to GUESS the money's currency — and a wrong
    # guess credits 1000 TK as 1000 USDT.
    dep = {
        "id": dep_id, "user_id": uid, "method": method_name,
        "method_key": method_key, "amount": round(amount, 2),
        "claimed_amount": round(amount, 2), "paid_amount": 0.0,
        "currency": (str(method_cfg.get("currency") or "").strip().upper()
                     or method_currency(method_key) or "USD"),
        "parts": [], "credited": False, "txid": txid,
        "status": "pending", "source": "web_store", "note": "",
        "time": time.time(), "handled_by": None,
        "photo": photo_file,   # filename only (saved to data/photos/)
    }
    db.data.setdefault("deposits", []).append(dep)
    try: db._sync_save()
    except Exception: pass
    # "Payment first, request later": when the SMS already landed, run it
    # through the engine right now. Without this the row sat pending and
    # the fake-TrxID sweeper later auto-rejected a REAL customer
    # ("flag_reason=fake_txid") while their money waited in
    # unmatched_payments, unclaimed.
    pre_paid = _pool_has_payment(txid)
    if pre_paid:
        _instant_settle_in_background(txid)
    rec = db.get_user(uid) or {}
    uname = rec.get("username", "") or rec.get("name", "") or str(uid)
    unit = deposit_unit(dep)
    shot_line = (f"📸 <b>Screenshot:</b> received ✅" if photo_file
                 else f"📸 <b>Screenshot:</b> not sent ⚠️")
    _notify_admin(
        f"💰 <b>New Deposit (Web Store)</b>\n"
        f"👤 {esc(uname)} (<code>{uid}</code>)\n"
        f"💵 {amount} {esc(unit)}\n"
        f"🏦 {esc(method_name)} · TxID: <code>{esc(txid)}</code>\n"
        f"📸 Screenshot: {'received ✅' if photo_file else 'not sent ⚠️'}",
        parse_mode="HTML",
    )
    if pre_paid:
        lead = "⚡ <b>Payment already received — your balance is being credited right now.</b>"
        timing = "✅ Usually within a few seconds."
    else:
        lead = "⚡ <b>Your balance will be credited as soon as the admin verifies it.</b>"
        timing = "⏰ Usually it takes only 2-5 minutes."
    user_msg = (
        f"✅ <b>Deposit request submitted.</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>Deposit ID:</b> <code>{esc(dep_id)}</code>\n"
        f"🧾 <b>TxID:</b> <code>{esc(txid)}</code>\n"
        f"💵 <b>Amount:</b> {amount} {esc(unit)}\n"
        f"💳 <b>Method:</b> {esc(method_name)}\n"
        f"{shot_line}\n\n"
        f"{lead}\n{timing}\n"
        f"🆘 If it takes longer, tap the <b>Support</b> button."
    )
    _notify_user(uid, user_msg, parse_mode="HTML")
    return jsonify({"ok": True, "id": dep_id, "auto_settle": bool(pre_paid)})


@store_api.route("/deposits")
@store_api.route("/deposit/history")
def deposit_history():
    tg = _get_tg_user()
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    deps = sorted(
        [d for d in (db.data.get("deposits") or []) if d.get("user_id") == uid],
        key=lambda d: d.get("time", 0), reverse=True
    )[:20]
    result = [{
        "id": d.get("id"), "amount": deposit_claimed(d),
        "method": d.get("method", ""), "txid": d.get("txid", ""),
        "status": d.get("status", ""), "time": _fmt_ts(d.get("time", 0)),
        "currency": deposit_unit(d),
    } for d in deps]
    return jsonify({"ok": True, "data": result})


@store_api.route("/transfer", methods=["POST"])
def transfer_balance():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    blk = _blocked_api_error(uid)
    if blk: return blk
    body = request.get_json(force=True, silent=True) or {}
    to_uid = int(body.get("to_uid", 0) or 0)
    amount = safe_float(body.get("amount", 0))
    note = str(body.get("note", "") or "").strip()[:100]
    if not to_uid or to_uid <= 0: return jsonify({"ok": False, "error": "Invalid recipient"}), 400
    if to_uid == uid: return jsonify({"ok": False, "error": "Cannot transfer to yourself"}), 400
    if amount <= 0: return jsonify({"ok": False, "error": "Amount must be > 0"}), 400
    db.reload()
    sender = db.get_user(uid)
    if not sender: return jsonify({"ok": False, "error": "Sender not found"}), 404
    recipient = db.get_user(to_uid)
    if not recipient: return jsonify({"ok": False, "error": f"User #{to_uid} not found"}), 404
    if safe_float(sender.get("balance", 0)) < amount:
        return jsonify({"ok": False, "error": "Insufficient balance"}), 400
    sender["balance"] = round(safe_float(sender.get("balance", 0)) - amount, 2)
    recipient["balance"] = round(safe_float(recipient.get("balance", 0)) + amount, 2)
    tx_row = {
        "id": "txf_" + secrets.token_hex(6), "from_id": uid, "to_id": to_uid,
        "amount": round(amount, 2), "currency": db.currency,
        "note": note, "time": time.time(),
    }
    db.data.setdefault("transfers", []).append(tx_row)
    try: db._sync_save()
    except Exception: pass
    _notify_user(uid, f"📤 *Sent* {money(amount)} {db.currency} → User `{to_uid}`")
    _notify_user(to_uid, f"📥 *Received* {money(amount)} {db.currency} from User `{uid}`")
    return jsonify({"ok": True, "new_balance": round(sender["balance"], 2), "currency": db.currency})


@store_api.route("/transfers")
@store_api.route("/transfer/history")
def transfer_history():
    tg = _get_tg_user()
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    all_tx = db.data.get("transfers") or []
    result = []
    # Filter THIS user's rows FIRST, then take the newest 20. The old
    # order (global newest-20, then filter) showed an empty history to
    # anyone whose transfers were older than other people's traffic.
    mine = [t for t in all_tx
            if t.get("from_id") == uid or t.get("to_id") == uid]
    for t in sorted(mine, key=lambda x: x.get("time", 0), reverse=True)[:20]:
        if t.get("from_id") == uid:
            result.append({"to": t.get("to_id"), "amount": t.get("amount"), "direction": "out",
                           "currency": t.get("currency", db.currency), "time": _fmt_ts(t.get("time", 0))})
        elif t.get("to_id") == uid:
            result.append({"from": t.get("from_id"), "amount": t.get("amount"), "direction": "in",
                           "currency": t.get("currency", db.currency), "time": _fmt_ts(t.get("time", 0))})
    return jsonify({"ok": True, "data": result})


@store_api.route("/buy", methods=["POST"])
def buy_product():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    blk = _blocked_api_error(uid)
    if blk: return blk
    body = request.get_json(force=True, silent=True) or {}
    pid = int(body.get("product_id", 0) or 0)
    qty = max(1, int(body.get("qty", 1) or 1))
    if not pid: return jsonify({"ok": False, "error": "product_id required"}), 400
    db.reload()
    rec = _ensure_user(tg)
    if not rec: return jsonify({"ok": False, "error": "User not found"}), 404
    product = db.product(pid)
    if not product or not product.get("on", True):
        return jsonify({"ok": False, "error": "Product not found"}), 404
    total = round(float(product.get("price", 0)) * qty, 2)
    balance = safe_float(rec.get("balance", 0))
    if balance < total:
        return jsonify({"ok": False, "error": "Insufficient balance", "balance": round(balance, 2), "required": total}), 400
    mode = product.get("delivery_mode", "auto")

    # Run the full purchase inside a single asyncio event-loop call so that
    # multiple asyncio.run() calls never stack (fixes RuntimeError on Python
    # 3.10+ when a loop is already running in the thread).
    import asyncio

    async def _do_purchase():
        if mode == "auto":
            picked = await db.reserve_auto_items(pid, qty)
            if not picked and product.get("kind") != "tmail":
                return None, None, "Out of stock!"
            if not await db.subtract_balance(uid, total):
                if picked:
                    await db.release_auto_items(pid, picked)
                return None, None, "Insufficient balance"
            try:
                order = await db.create_order(uid, pid, qty)
            except Exception as exc:
                await db.add_balance(uid, total)
                if picked:
                    await db.release_auto_items(pid, picked)
                return None, None, str(exc)
            order["delivered"] = list(picked) if picked else []
            await db.set_order_status(order["id"], "delivered")
            return order, list(picked) if picked else [], None
        else:
            if not await db.subtract_balance(uid, total):
                return None, None, "Insufficient balance"
            try:
                order = await db.create_order(uid, pid, qty)
            except Exception as exc:
                await db.add_balance(uid, total)
                return None, None, str(exc)
            return order, [], None

    try:
        loop = asyncio.new_event_loop()
        order, delivered, err = loop.run_until_complete(_do_purchase())
        loop.close()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    if err:
        return jsonify({"ok": False, "error": err}), 400

    rec["total_orders"] = int(rec.get("total_orders", 0)) + 1
    rec["total_spent"] = round(safe_float(rec.get("total_spent")) + total, 2)
    try:
        db._sync_save()
    except Exception:
        pass

    if mode == "auto":
        if delivered:
            cat_name = product.get("cat_name") or ""
            if not cat_name:
                pcat = product.get("cat") or ""
                for _c in (db.data.get("categories") or []):
                    if str(_c.get("id")) == str(pcat):
                        cat_name = _c.get("name", "") or ""
                        break
            import html as _html
            creds_text = "\n".join(str(p) for p in delivered)
            order_summary = (
                f"⚡ *Your order has been delivered!*\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"📦 *Order ID:* `{order.get('id','')}`\n"
                f"🧾 *Invoice:* `{order.get('invoice','')}`\n"
                f"📂 *Category:* {cat_name or '—'}\n"
                f"📦 *Package:* {product.get('name','')}\n"
                f"🔢 *Quantity:* {qty}\n"
                f"💵 *Total:* {money(total)} {db.currency}\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "🔐 Keep the items below safe."
            )
            _notify_user(uid, order_summary + "\n\n" + creds_text)
        return jsonify({"ok": True, "status": "delivered", "invoice": order.get("invoice", ""),
                        "items": delivered, "total": total, "currency": db.currency})
    else:
        _notify_admin(f"🛒 *Manual Order (Web Store)*\n👤 `{uid}`\n📦 {product.get('name','')} x{qty}\n💵 {money(total)} {db.currency}")
        _notify_user(uid, f"🛒 *Order Placed!*\n📦 {product.get('name','')} x{qty}\n💵 {money(total)} {db.currency}\n\nAdmin will deliver soon.")
        return jsonify({"ok": True, "status": "pending", "invoice": order.get("invoice", ""),
                        "items": [], "total": total, "currency": db.currency})


# ── OTP Secure Account Connect ────────────────────────────────
# The app asks for a Telegram User ID, then the bot sends a 6-digit
# OTP to that account's Telegram chat. The OTP is valid for 1 hour
# and can be used only once (5 wrong tries burn it). On success the
# server mints an HMAC session token — that token is what actually
# authorises /buy, /deposit and /transfer in a plain browser, where
# no Telegram initData exists. Without it the whole connect flow
# could never pass require_verified=True and every write stayed 401.

OTP_LIFETIME = 3600   # 1 hour
OTP_MAX_TRIES = 5     # wrong codes before the OTP burns itself
OTP_COOLDOWN = 60     # seconds between two OTP requests for one uid

# In-memory request limiter (per client IP). Process-local on purpose:
# a restart clearing it is harmless, a file-based one would be another
# cross-process write for a pure abuse brake.
_OTP_REQ_BY_IP = {}


def _otp_rate_limited(ip: str, uid: int) -> bool:
    now_ts = time.time()
    # prune
    for k in list(_OTP_REQ_BY_IP):
        if now_ts - _OTP_REQ_BY_IP[k] > OTP_COOLDOWN:
            _OTP_REQ_BY_IP.pop(k, None)
    if _OTP_REQ_BY_IP.get(ip, 0) > now_ts - OTP_COOLDOWN:
        return True
    prev = db.data.get("otps", {}).get(str(uid)) or {}
    if now_ts - safe_float(prev.get("time", 0)) < OTP_COOLDOWN:
        return True
    _OTP_REQ_BY_IP[ip] = now_ts
    return False


@store_api.route("/auth/request-otp", methods=["POST"])
def request_otp():
    body = request.get_json(force=True, silent=True) or {}
    uid = int(body.get("uid") or 0)
    if uid <= 0:
        return jsonify({"ok": False, "error": "Enter a valid Telegram User ID"}), 400
    db.reload()
    blk = _blocked_api_error(uid)
    if blk: return blk
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
          or request.remote_addr or "?")
    if _otp_rate_limited(ip, uid):
        return jsonify({"ok": False,
                        "error": "Please wait a minute before requesting again."}), 429
    # Generate 6-digit OTP
    code = f"{secrets.randbelow(1_000_000):06d}"
    otps = db.data.setdefault("otps", {})
    otps[str(uid)] = {
        "code": code,
        "expires": time.time() + OTP_LIFETIME,
        "used": False,
        "tries": 0,
        "time": time.time(),
    }
    try:
        db._sync_save()
    except Exception:
        pass
    # Send OTP to the user's Telegram
    _notify_user(
        uid,
        f"🔐 *Auto Store Verification OTP*\n\n"
        f"Your one-time code is: `{code}`\n\n"
        f"⏱ Expires in *1 hour*\n"
        f"♻️ Valid for a single use only.\n\n"
        f"If you didn't request this, ignore this message.",
    )
    return jsonify({"ok": True, "sent": True, "expires_in": OTP_LIFETIME})


@store_api.route("/auth/verify-otp", methods=["POST"])
def verify_otp():
    body = request.get_json(force=True, silent=True) or {}
    uid = int(body.get("uid") or 0)
    code = str(body.get("code") or "").strip()
    if uid <= 0:
        return jsonify({"ok": False, "error": "Enter a valid Telegram User ID"}), 400
    if not code or len(code) != 6:
        return jsonify({"ok": False, "error": "Enter the 6-digit OTP code"}), 400
    db.reload()
    blk = _blocked_api_error(uid)
    if blk: return blk
    rec = (db.data.get("otps") or {}).get(str(uid))
    if not rec:
        return jsonify({"ok": False, "error": "No OTP requested. Request an OTP first."}), 400
    if rec.get("used"):
        return jsonify({"ok": False, "error": "This OTP was already used."}), 400
    if time.time() > rec.get("expires", 0):
        return jsonify({"ok": False, "error": "OTP expired. Please request a new one."}), 400
    if str(rec.get("code")) != code:
        # Brute-force brake: a bare 6-digit code with no attempt counter
        # allowed a million guesses against an hour-long window. Five
        # misses burn the code — the owner just requests a new one.
        tries = int(rec.get("tries", 0) or 0) + 1
        rec["tries"] = tries
        if tries >= OTP_MAX_TRIES:
            rec["used"] = True
            try:
                db._sync_save()
            except Exception:
                pass
            return jsonify({"ok": False,
                            "error": "Too many wrong attempts — this OTP was "
                                     "cancelled. Request a new one."}), 400
        try:
            db._sync_save()
        except Exception:
            pass
        left = OTP_MAX_TRIES - tries
        return jsonify({"ok": False,
                        "error": f"Incorrect OTP code. {left} attempt(s) left."}), 400
    # Mark used - one time only
    rec["used"] = True
    try:
        db._sync_save()
    except Exception:
        pass
    # Ensure the user record exists
    _ensure_user({"id": uid})
    # The proof of ownership, carried by the client for the next 7 days.
    return jsonify({"ok": True, "uid": uid,
                    "session": _issue_session(uid),
                    "message": "Account verified successfully!"})


@store_api.route("/recent-activity")
def recent_activity():
    db.reload()
    orders = sorted(
        [o for o in (db.data.get("orders") or []) if o.get("status") == "delivered" and o.get("user_id")],
        key=lambda o: o.get("time", 0), reverse=True
    )[:12]
    data = []
    for o in orders:
        uid = int(o.get("user_id") or 0)
        rec = db.get_user(uid) or {}
        uname = (rec.get("username") or rec.get("name") or "User")
        if len(uname) > 2: uname = uname[:2] + "•••"
        data.append({"username": uname, "product": o.get("name", "product")})
    return jsonify({"ok": True, "data": data})
