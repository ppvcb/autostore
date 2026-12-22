# -*- coding: utf-8 -*-
"""store_web/api.py — REST API for the Telegram Mini App."""
from __future__ import annotations
import asyncio, base64, hashlib, hmac as _hmac, ipaddress, json, os, re, socket, struct, sys, time, urllib.parse, urllib.request, secrets, threading
# The project modules live in bots/autostore/<role>/ — importing
# `core` puts them all on sys.path (core/__init__.py does it).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "core"))
import core  # noqa: E402,F401

import config
from flask import Blueprint, jsonify, request, Response
from storage import (
    check_store_session,
    db, deposit_claimed, deposit_paid, deposit_remaining, deposit_unit,
    deposit_is_partial, issue_store_session, money, safe_float, fmt_ts,
    method_currency, owner_id, admin_id_list, dollar_rate,
    STORE_SESSION_TTL,
)

store_api = Blueprint("store_api", __name__, url_prefix="/store/api")

# ── Helpers ───────────────────────────────────────────────────────────────────

def _fmt_ts(ts):
    try:
        import time as _t
        return _t.strftime("%Y-%m-%d %H:%M", _t.localtime(float(ts or 0)))
    except Exception:
        return ""


def _fmt_hist_ts(ts):
    try:
        import time as _t
        t = _t.localtime(float(ts or 0))
        mon = _t.strftime("%b", t).upper()
        day = _t.strftime("%d", t).lstrip("0") or "1"
        hm = _t.strftime("%I:%M %p", t).lstrip("0")
        return f"{mon} {day} • {hm}"
    except Exception:
        return _fmt_ts(ts)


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
SESSION_TTL = STORE_SESSION_TTL


def _issue_session(uid: int, ttl: int = SESSION_TTL) -> str:
    return issue_store_session(uid, ttl=ttl)


def _check_session(token: str) -> int | None:
    return check_store_session(token)


def _extract_x_tg_user() -> dict:
    raw = request.headers.get("X-Telegram-User", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_session_token(body: dict | None = None) -> str:
    b = body if isinstance(body, dict) else {}
    return (
        request.headers.get("X-Store-Session", "").strip()
        or str(b.get("session", "") or "").strip()
        or str(b.get("tg_auth", "") or "").strip()
        or str(request.args.get("session", "") or "").strip()
        or str(request.args.get("tg_auth", "") or "").strip()
    )


def _get_tg_user(require_verified: bool = False) -> dict | None:
    """Resolve the caller's Telegram identity.

    Accepted proofs, strongest first:
      1. cryptographically-verified Telegram initData (and safe enrichment
         of photo_url from X-Telegram-User when ids match);
      2. a signed session / tg_auth token matched against BOT_TOKEN.
    """
    body = request.get_json(force=True, silent=True) or {}
    x_tg = _extract_x_tg_user()

    auth = request.headers.get("X-Telegram-Init-Data", "").strip()
    if not auth:
        auth = str(body.get("initData", "") or request.args.get("initData", "")).strip()
    if auth:
        verified = _verify_telegram_init(auth)
        if verified and verified.get("id"):
            vid = int(verified["id"])
            if x_tg and int(x_tg.get("id") or 0) == vid:
                xp = str(x_tg.get("photo_url") or "").strip()
                if xp.startswith(("https://", "http://")) and not verified.get("photo_url"):
                    verified["photo_url"] = xp
                for k in ("first_name", "last_name", "username"):
                    if not verified.get(k) and x_tg.get(k):
                        verified[k] = x_tg.get(k)
            return verified

    sess = _extract_session_token(body)
    if sess:
        uid = _check_session(sess)
        if uid:
            out = {"id": uid, "first_name": "", "last_name": "", "username": "", "_session": True}
            if x_tg and int(x_tg.get("id") or 0) == uid:
                xp = str(x_tg.get("photo_url") or "").strip()
                if xp.startswith(("https://", "http://")):
                    out["photo_url"] = xp
                for k in ("first_name", "last_name", "username"):
                    if x_tg.get(k):
                        out[k] = x_tg.get(k)
            return out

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
    is_new = str(uid) not in (db.data.get("users") or {})
    rec = db.user(uid)
    changed = is_new
    inferred_src = str(tg.get("source") or ("website" if tg.get("_session") else "mini_app")).strip() or "mini_app"
    if not rec.get("source"):
        rec["source"] = inferred_src
        changed = True
    name = (tg.get("first_name", "") + " " + tg.get("last_name", "")).strip()
    if name and rec.get("name") != name:
        rec["name"] = name
        changed = True
    uname = tg.get("username", "")
    if uname and rec.get("username") != uname:
        rec["username"] = uname
        changed = True
    photo = str(tg.get("photo_url") or "").strip()[:500]
    if photo and (photo.startswith("https://") or photo.startswith("http://")) and rec.get("photo_url") != photo:
        rec["photo_url"] = photo
        changed = True
    # Capture referral attribution on first registration from Mini App deep link (?ref=)
    if is_new and not rec.get("ref_by"):
        ref_code = (
            request.headers.get("X-Store-Ref", "").strip()
            or str(request.args.get("ref", "") or "").strip()
        )
        if ref_code.startswith("ref_"):
            ref_code = ref_code[4:]
        if ref_code:
            referrer = db.user_by_ref_code(ref_code)
            if referrer and int(referrer.get("id") or 0) != uid:
                rec["ref_by"] = int(referrer["id"])
                referrer["ref_count"] = int(referrer.get("ref_count") or 0) + 1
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


def _notify_document(uid: int, filename: str, content_text: str, caption: str = ""):
    try:
        tok = (config.get_bot_token() or "").strip()
        if not tok or not uid:
            return
        boundary = "----AutoStoreBoundary" + secrets.token_hex(8)
        parts = []
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{uid}\r\n'.encode("utf-8")
        )
        if caption:
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption[:1024]}\r\n'.encode("utf-8")
            )
        safe_fn = re.sub(r"[^a-zA-Z0-9._-]", "_", filename or "order_items.txt")
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{safe_fn}"\r\n'
            f"Content-Type: text/plain; charset=utf-8\r\n\r\n".encode("utf-8")
            + content_text.encode("utf-8", errors="replace")
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        body_bytes = b"".join(parts)
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{tok}/sendDocument",
            data=body_bytes,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass


def _deliver_to_bot_chat(uid: int, order: dict, product: dict, qty: int, total: float, delivered: list, wholesale: bool = False):
    if not delivered or not uid:
        return
    cat_name = product.get("cat_name") or ""
    if not cat_name:
        pcat = product.get("cat") or ""
        for _c in (db.data.get("categories") or []):
            if str(_c.get("id")) == str(pcat):
                cat_name = _c.get("name", "") or ""
                break
    creds_text = "\n".join(str(p) for p in delivered)
    header_lbl = "💼 *Wholesale order delivered!*" if wholesale else "⚡ *Your order has been delivered!*"
    order_summary = (
        f"{header_lbl}\n"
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
    if len(creds_text) <= 2800:
        _notify_user(uid, order_summary + "\n\n" + creds_text)
    else:
        _notify_user(uid, order_summary + "\n\n📄 Credentials attached as file below.")
        inv = str(order.get("invoice") or order.get("id") or "items").strip()
        _notify_document(uid, f"order_{inv}.txt", creds_text, f"📦 {product.get('name','')} × {qty}")


def _normalize_support_handle(raw) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "t.me/" in s.lower():
        s = s.split("t.me/", 1)[1]
    s = s.split("?", 1)[0].split("#", 1)[0].strip().strip("/").lstrip("@")
    return s


# ── Endpoints ─────────────────────────────────────────────────────────────────

def _store_features() -> dict:
    raw_packs = db.setting("business_packs") or [5, 10, 25, 50, 100]
    packs = []
    for x in raw_packs:
        try:
            xi = int(x)
            if xi > 0:
                packs.append(xi)
        except Exception:
            pass
    return {
        "business_enabled": True,
        "business_min_qty": max(1, int(db.setting("business_min_qty") or 5)),
        "business_discount": max(0.0, min(100.0, safe_float(db.setting("business_discount") or 10.0))),
        "business_packs": packs or [5, 10, 25, 50, 100],
        "business_packages": db.setting("business_packages") or [],
        "tools_2fa_enabled": db.setting("tools_2fa_enabled") is not False,
        "tools_proxy_enabled": db.setting("tools_proxy_enabled") is not False,
        "tools_number_enabled": db.setting("tools_number_enabled") is not False,
        "redeem_enabled": db.setting("redeem_enabled") is not False,
        "referral_enabled": db.setting("referral_enabled") is not False,
        "telegram_only": db.setting("telegram_only") is True,
        "auto_premium_on_deposit": db.setting("auto_premium_on_deposit") is not False,
        "referral_commission": max(0.0, safe_float(db.setting("referral_commission") or 5.0)),
    }


_avatar_cache: dict = {}  # uid -> (ts, bytes | None, ctype)


@store_api.route("/avatar/<int:uid>")
def user_avatar(uid):
    if uid <= 0:
        return jsonify({"ok": False}), 404
    now_ts = time.time()
    cached = _avatar_cache.get(uid)
    if cached and (now_ts - cached[0]) < 3600:
        if cached[1] is None:
            return jsonify({"ok": False}), 404
        return Response(cached[1], mimetype=cached[2], headers={"Cache-Control": "public, max-age=3600"})
    token = (config.get_bot_token() or "").strip()
    if not token:
        return jsonify({"ok": False}), 404
    try:
        db.reload()
        if str(uid) not in (db.data.get("users") or {}):
            return jsonify({"ok": False}), 404
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getUserProfilePhotos?user_id={uid}&limit=1",
            timeout=5,
        ) as r:
            res = json.loads(r.read().decode("utf-8"))
        photos = (res.get("result") or {}).get("photos") or []
        if not photos or not photos[0]:
            _avatar_cache[uid] = (now_ts, None, "")
            return jsonify({"ok": False}), 404
        sizes = photos[0]
        file_id = (sizes[-1] if len(sizes) <= 2 else sizes[1]).get("file_id") or sizes[0].get("file_id") or ""
        if not file_id:
            _avatar_cache[uid] = (now_ts, None, "")
            return jsonify({"ok": False}), 404
        encoded = urllib.parse.quote(file_id, safe="")
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getFile?file_id={encoded}",
            timeout=5,
        ) as r:
            gf = json.loads(r.read().decode("utf-8"))
        fpath = (gf.get("result") or {}).get("file_path") or ""
        if not gf.get("ok") or not re.fullmatch(r"[-A-Za-z0-9_/.]+", fpath):
            _avatar_cache[uid] = (now_ts, None, "")
            return jsonify({"ok": False}), 404
        with urllib.request.urlopen(
            f"https://api.telegram.org/file/bot{token}/{fpath}",
            timeout=8,
        ) as r:
            data = r.read()
        ext = fpath.rsplit(".", 1)[-1].lower() if "." in fpath else "jpg"
        ctype = {"png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")
        _avatar_cache[uid] = (now_ts, data, ctype)
        if len(_avatar_cache) > 128:
            _avatar_cache.pop(next(iter(_avatar_cache)))
        return Response(data, mimetype=ctype, headers={"Cache-Control": "public, max-age=3600"})
    except Exception:
        _avatar_cache[uid] = (now_ts, None, "")
        return jsonify({"ok": False}), 404


def _build_notifications(uid: int = 0, read_ids: set | None = None) -> list:
    read_set = read_ids or set()
    items = []
    # Admin broadcasts addressed to users
    for bc in (db.data.get("broadcasts") or []):
        if not isinstance(bc, dict):
            continue
        send_to = str(bc.get("send_to") or "users")
        if send_to not in ("users", "both"):
            continue
        txt = str(bc.get("text") or "").strip()
        if not txt:
            continue
        ts = safe_float(bc.get("time") or 0)
        nid = f"bc_{bc.get('id') or int(ts)}"
        items.append({
            "id": nid,
            "type": "broadcast",
            "title": "Announcement",
            "text": txt,
            "time": _fmt_ts(ts),
            "ts": ts,
            "read": nid in read_set,
        })
    if uid > 0:
        for o in sorted([x for x in (db.data.get("orders") or []) if isinstance(x, dict) and x.get("user_id") == uid],
                        key=lambda x: safe_float(x.get("time", 0)), reverse=True)[:10]:
            ts = safe_float(o.get("time") or 0)
            nid = f"ord_{o.get('id')}"
            st = str(o.get("status") or "pending")
            items.append({
                "id": nid,
                "type": "order",
                "title": f"Order {st.title()}: {o.get('name') or 'Item'}",
                "text": f"Invoice {o.get('invoice') or '—'} · {round(safe_float(o.get('total')), 2)} {db.currency}",
                "time": _fmt_ts(ts),
                "ts": ts,
                "read": nid in read_set,
                "order_id": o.get("id"),
            })
        for d in sorted([x for x in (db.data.get("deposits") or []) if isinstance(x, dict) and x.get("user_id") == uid],
                        key=lambda x: safe_float(x.get("time", 0)), reverse=True)[:10]:
            ts = safe_float(d.get("time") or 0)
            nid = f"dep_{d.get('id')}"
            st = str(d.get("status") or "pending")
            items.append({
                "id": nid,
                "type": "deposit",
                "title": f"Deposit {st.title()} ({d.get('method') or ''})",
                "text": f"{deposit_claimed(d)} {deposit_unit(d)} · TxID {d.get('txid') or ''}",
                "time": _fmt_ts(ts),
                "ts": ts,
                "read": nid in read_set,
            })
        for r in sorted([x for x in (db.data.get("redeems") or []) if isinstance(x, dict) and x.get("user_id") == uid],
                        key=lambda x: safe_float(x.get("time", 0)), reverse=True)[:8]:
            ts = safe_float(r.get("time") or 0)
            nid = f"rdm_{r.get('id')}"
            amt = round(safe_float(r.get("amount")), 2)
            items.append({
                "id": nid,
                "type": "redeem",
                "title": f"Code Redeemed: {r.get('code') or ''}",
                "text": f"+{amt} {db.currency} credited to balance",
                "time": _fmt_ts(ts),
                "ts": ts,
                "read": nid in read_set,
            })
    items.sort(key=lambda x: safe_float(x.get("ts", 0)), reverse=True)
    return items[:40]


@store_api.route("/shop/info")
def shop_info():
    db.reload()
    sup = _normalize_support_handle(db.setting("admin_username"))
    return jsonify({
        "ok": True,
        "name": db.setting("shop_name") or "Auto Store",
        "currency": db.currency,
        "support": sup,
        "support_url": f"https://t.me/{sup}" if sup else "",
        "bot_username": str(db.setting("bot_username") or "").lstrip("@"),
        "usd_rate": safe_float(db.setting("dollar_rate") or 0),
        "features": _store_features(),
    })


_tg_chat_probe_ts: dict[int, float] = {}


def _hydrate_tg_profile_if_missing(uid: int, rec: dict) -> dict:
    """Fill missing name/username for session-authenticated users via Bot API getChat."""
    if not rec or uid <= 0:
        return rec
    cur_name = str(rec.get("name") or "").strip()
    cur_uname = str(rec.get("username") or "").strip()
    if cur_name and cur_uname:
        return rec
    now_ts = time.time()
    last_probe = _tg_chat_probe_ts.get(uid, 0.0)
    if now_ts - last_probe < 600:
        return rec
    token = (config.get_bot_token() or "").strip()
    if not token:
        return rec
    _tg_chat_probe_ts[uid] = now_ts
    if len(_tg_chat_probe_ts) > 512:
        _tg_chat_probe_ts.pop(next(iter(_tg_chat_probe_ts)))
    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getChat?chat_id={uid}",
            timeout=2.5,
        ) as r:
            res = json.loads(r.read().decode("utf-8"))
        chat = res.get("result") or {}
        if not res.get("ok") or not isinstance(chat, dict):
            return rec
        fn = str(chat.get("first_name") or "").strip()
        ln = str(chat.get("last_name") or "").strip()
        full = (f"{fn} {ln}".strip() or str(chat.get("title") or "").strip())
        uname = str(chat.get("username") or "").strip()
        changed = False
        if full and not cur_name:
            rec["name"] = full
            changed = True
        if uname and not cur_uname:
            rec["username"] = uname
            changed = True
        if changed:
            try:
                db._sync_save()
            except Exception:
                pass
    except Exception:
        pass
    return rec


def _guest_reason() -> str:
    """WHY this caller is a Guest — so the Mini App can say something
    useful instead of silently showing an empty account.

    The old answer was always "guest", which hid the real fault: a stale
    bot token in the web process made every initData hash fail, so real
    Telegram users were treated like strangers.
    """
    body = request.get_json(force=True, silent=True) or {}
    sess = _extract_session_token(body)
    auth = (request.headers.get("X-Telegram-Init-Data", "").strip()
            or str(body.get("initData", "") or request.args.get("initData", "") or "").strip())
    if not (config.get_bot_token() or "").strip():
        return "no_bot_token"
    if auth:
        return "initdata_rejected"     # sent, but the hash did not verify
    if sess:
        return "session_expired"       # session / tg_auth token expired or invalid
    return "not_in_telegram"           # opened in a plain browser


@store_api.route("/me")
def me():
    db.reload()
    tg = _get_tg_user()
    usd_rate = safe_float(db.setting("dollar_rate") or 0)
    features = _store_features()
    bot_uname = str(db.setting("bot_username") or "").lstrip("@")
    if not tg:
        notifs = _build_notifications(0)
        return jsonify({"ok": True, "guest": True,
                        "reason": _guest_reason(), "data": {
            "id": 0, "name": "Guest", "username": "", "photo_url": "",
            "balance": 0.0, "tokens": 0, "gems": 0, "tier": "Basic Tier",
            "currency": db.currency, "total_orders": 0, "total_spent": 0.0,
            "ref_code": "", "ref_count": 0, "ref_earnings": 0.0,
            "usd_rate": usd_rate, "bot_username": bot_uname,
            "unread_notifications": len(notifs),
            "features": features,
        }})
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "Could not create user"}), 500
    uid = int(tg.get("id", 0))
    rec = _hydrate_tg_profile_if_missing(uid, rec)
    user_orders_list = [
        o for o in (db.data.get("orders") or [])
        if isinstance(o, dict) and o.get("user_id") == uid and str(o.get("status") or "").lower() != "rejected"
    ]
    calc_orders = len(user_orders_list)
    calc_spent = round(sum(safe_float(o.get("total")) for o in user_orders_list), 2)
    total_orders = max(int(rec.get("total_orders") or 0), calc_orders)
    total_spent = max(round(safe_float(rec.get("total_spent")), 2), calc_spent)
    read_ids = set(rec.get("read_notifications") or [])
    notifs = _build_notifications(uid, read_ids)
    unread_count = sum(1 for n in notifs if not n.get("read"))
    disp_name = str(rec.get("name") or rec.get("username") or f"User #{uid}").strip()
    photo_url = str(tg.get("photo_url") or rec.get("photo_url") or "").strip()
    if not photo_url and uid > 0:
        photo_url = f"/store/api/avatar/{uid}"
    is_prem = db.is_premium_record(rec)
    tier_lbl = "Premium Tier" if is_prem else str(rec.get("tier") or "Basic Tier")
    minted_sess = _issue_session(uid) if uid > 0 else ""
    return jsonify({"ok": True, "guest": False, "session": minted_sess, "data": {
        "id": uid,
        "name": disp_name,
        "username": rec.get("username", ""),
        "photo_url": photo_url,
        "balance": round(safe_float(rec.get("balance")), 2),
        "tokens": int(rec.get("tokens") or 0),
        "gems": int(rec.get("gems") or 0),
        "tier": tier_lbl,
        "is_premium": is_prem,
        "currency": db.currency,
        "total_orders": total_orders,
        "total_spent": total_spent,
        "ref_code": rec.get("ref_code", ""),
        "ref_count": int(rec.get("ref_count") or 0),
        "ref_earnings": round(safe_float(rec.get("ref_earnings")), 2),
        "usd_rate": usd_rate,
        "bot_username": bot_uname,
        "unread_notifications": unread_count,
        "blocked": bool(rec.get("blocked")),
        "features": features,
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
            "cat": p.get("cat", ""), "sub_cat": str(p.get("sub_cat") or ""),
            "data_amount": p.get("data_amount") or "",
            "data_unit": p.get("data_unit") or "",
            "image": str(p.get("image") or ""),
            "stock": display_stock,
            "in_stock": stock > 0 or bool(p.get("content")),
            "delivery_mode": p.get("delivery_mode", "auto"),
            "currency": db.currency,
        })
    # Build category list
    cats = []
    for c in (db.data.get("categories") or []):
        if c.get("id") and c.get("on", True):
            cats.append({
                "id": c["id"],
                "name": c.get("name", ""),
                "emoji": c.get("emoji", "📦"),
                "sub_categories": list(c.get("sub_categories") or []),
            })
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
    """The owner's payment-method rows. Never re-injects deleted methods."""
    raw = db.setting("payment_methods_config")
    if raw is None:
        try:
            defaults = config.DEPOSIT_METHODS or {}
        except Exception:
            defaults = {}
        return {k: dict(v, on=True) for k, v in defaults.items() if isinstance(v, dict)}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    return dict(raw) if isinstance(raw, dict) else {}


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
    try:
        defaults = config.DEPOSIT_METHODS or {}
    except Exception:
        defaults = {}
    methods = []
    rate = safe_float(db.setting("dollar_rate") or 0)
    if rate <= 0:
        rate = dollar_rate()
    global_min_usd = max(0.0, safe_float(db.setting("min_deposit") or 0))
    for key, cfg in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(cfg, dict) or not cfg.get("on", True):
            continue
        dflt = defaults.get(key) or {}
        cur = str(cfg.get("currency") or "").strip().upper()
        if not cur:
            cur = "BDT" if cfg.get("is_bdt") else str(method_currency(key) or dflt.get("currency") or "").strip().upper()
        is_bdt = cur == "BDT"
        cat = str(cfg.get("category") or dflt.get("category") or "").strip().lower()
        if cat not in ("local", "crypto"):
            cat = "local" if (is_bdt or key in ("bkash", "nagad", "rocket")) else "crypto"
        min_amt = safe_float(cfg.get("min_amount") or 0)
        if min_amt <= 0 and global_min_usd > 0:
            min_amt = round(global_min_usd * rate, 2) if is_bdt else round(global_min_usd, 2)
        logo = str(cfg.get("logo") or "").strip()
        if not logo.startswith("data:image/"):
            logo = ""
        methods.append({
            "key": key,
            "name": str(cfg.get("name") or dflt.get("name") or key),
            "emoji": str(cfg.get("emoji") or dflt.get("emoji") or "💳"),
            "icon": str(cfg.get("icon") or dflt.get("icon") or "").strip(),
            "logo": logo,
            "category": cat,
            "account_type": str(cfg.get("account_type") or dflt.get("account_type") or ("Personal (Send Money)" if is_bdt else "Wallet / Pay ID")),
            "account": str(cfg.get("account") or "").strip(),
            "email": str(cfg.get("email") or dflt.get("email") or "").strip(),
            "network": str(cfg.get("network") or dflt.get("network") or "").strip(),
            "trx_label": str(cfg.get("trx_label") or dflt.get("trx_label") or "").strip(),
            "note": str(cfg.get("note") or dflt.get("note") or "").strip(),
            "min": round(min_amt, 2) if min_amt > 0 else 0,
            "currency": "BDT" if is_bdt else db.currency,
            "unit": "TK" if is_bdt else db.currency,
            "dollar_rate": rate if is_bdt else 0,
        })
    return jsonify({"ok": True, "data": methods, "currency": db.currency, "dollar_rate": rate, "min_deposit": global_min_usd})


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
    cur = (str(method_cfg.get("currency") or "").strip().upper()
           or ("BDT" if method_cfg.get("is_bdt") else "")
           or method_currency(method_key) or "USD")
    is_bdt = cur == "BDT"
    rate = safe_float(db.setting("dollar_rate") or 0)
    if rate <= 0:
        rate = dollar_rate()
    global_min_usd = max(0.0, safe_float(db.setting("min_deposit") or 0))
    min_amt = safe_float(method_cfg.get("min_amount", 0) or 0)
    if min_amt <= 0 and global_min_usd > 0:
        min_amt = round(global_min_usd * rate, 2) if is_bdt else round(global_min_usd, 2)
    if min_amt > 0 and amount < min_amt:
        unit_lbl = "TK" if is_bdt else db.currency
        return jsonify({"ok": False,
                        "error": f"Minimum deposit for {method_name} is {min_amt:g} {unit_lbl}"}), 400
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
    # disk, only the filename rides in the DB.
    photo_b64 = str(body.get("photo") or "").strip()
    photo_file = None
    if photo_b64 and photo_b64.startswith("data:image/") and "," in photo_b64:
        try:
            import base64 as _b64, os as _os
            photos_dir = _os.path.join(config.get_active_data_dir(), "photos")
            _os.makedirs(photos_dir, exist_ok=True)
            _header, _data = photo_b64.split(",", 1)
            _header_low = _header.lower()
            _ext = "jpg" if ("jpeg" in _header_low or "jpg" in _header_low) else ("webp" if "webp" in _header_low else "png")
            _clean = re.sub(r"\s+", "", _data)
            _pad = len(_clean) % 4
            if _pad:
                _clean += "=" * (4 - _pad)
            raw_bytes = _b64.b64decode(_clean)
            if 0 < len(raw_bytes) <= 6 * 1024 * 1024:
                photo_file = f"dep_{dep_id}.{_ext}"
                with open(_os.path.join(photos_dir, photo_file), "wb") as _fh:
                    _fh.write(raw_bytes)
        except Exception:
            photo_file = None
    dep = {
        "id": dep_id, "user_id": uid, "method": method_name,
        "method_key": method_key, "amount": round(amount, 2),
        "claimed_amount": round(amount, 2), "paid_amount": 0.0,
        "currency": cur,
        "parts": [], "credited": False, "txid": txid,
        "status": "pending", "source": "web_store", "note": "",
        "time": time.time(), "handled_by": None,
        "photo": photo_file,
    }
    db.data.setdefault("deposits", []).append(dep)
    try: db._sync_save()
    except Exception: pass
    _record_live_activity(uid, f"deposited via {method_name}")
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
    return jsonify({
        "ok": True,
        "id": dep_id,
        "amount": round(amount, 2),
        "method": method_name,
        "currency": cur,
        "unit": unit,
        "auto_settle": bool(pre_paid),
    })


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
        "paid_amount": deposit_paid(d),
        "credited": bool(d.get("credited")),
        "has_photo": bool(d.get("photo")),
        "method": d.get("method", ""), "method_key": d.get("method_key", ""),
        "txid": d.get("txid", ""),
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
    rec["gems"] = int(rec.get("gems") or 0) + max(1, int(round(total)))
    try:
        db._sync_save()
    except Exception:
        pass

    if mode == "auto":
        if delivered:
            _deliver_to_bot_chat(uid, order, product, qty, total, delivered, wholesale=False)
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
    # Ensure the user record exists and bind referral code if supplied and not yet bound
    user_rec = _ensure_user({"id": uid, "_session": True, "source": "website"})
    ref_param = str(body.get("ref") or "").strip()
    if user_rec and ref_param and not user_rec.get("ref_by"):
        for other in (db.data.get("users") or {}).values():
            if not isinstance(other, dict):
                continue
            oid = int(other.get("id") or 0)
            if oid and oid != uid and (str(other.get("ref_code") or "").lower() == ref_param.lower() or str(oid) == ref_param):
                user_rec["ref_by"] = oid
                other["ref_count"] = int(other.get("ref_count") or 0) + 1
                try:
                    db._sync_save()
                except Exception:
                    pass
                break
    # The proof of ownership, carried by the client for the next 7 days.
    return jsonify({"ok": True, "uid": uid,
                    "session": _issue_session(uid),
                    "message": "Account verified successfully!"})


def _mask_handle(uid: int = 0, rec: dict | None = None, default_tag: str = "User") -> str:
    r = rec if isinstance(rec, dict) else (db.get_user(uid) if uid else None) or {}
    raw_u = str(r.get("username") or r.get("name") or (f"{default_tag}{uid}" if uid else default_tag)).lstrip("@").strip()
    if not raw_u:
        raw_u = default_tag
    pfx = raw_u[:5] if len(raw_u) >= 5 else raw_u
    return f"@{pfx}****"


def _record_live_activity(uid: int, action_text: str) -> None:
    try:
        items = db.data.setdefault("live_activity", [])
        if not isinstance(items, list):
            items = []
            db.data["live_activity"] = items
        items.append({
            "uid": int(uid or 0),
            "username": _mask_handle(uid, default_tag="Live"),
            "text": str(action_text or "")[:120],
            "time": time.time(),
        })
        if len(items) > 30:
            db.data["live_activity"] = items[-30:]
        db._sync_save()
    except Exception:
        pass


@store_api.route("/recent-activity")
def recent_activity():
    db.reload()
    feed = []
    # Include latest admin broadcasts addressed to users first (up to 3)
    bc_rows = sorted(
        [b for b in (db.data.get("broadcasts") or []) if isinstance(b, dict) and str(b.get("send_to") or "users") in ("users", "both")],
        key=lambda x: safe_float(x.get("time") or 0),
        reverse=True,
    )
    for bc in bc_rows[:3]:
        txt = " ".join(str(bc.get("text") or "").split())
        if txt:
            feed.append({"username": "Notice", "product": txt[:90], "_ts": safe_float(bc.get("time") or 0) + 1e9})

    events = []
    for o in (db.data.get("orders") or []):
        if isinstance(o, dict) and o.get("status") == "delivered" and o.get("user_id"):
            uid = int(o.get("user_id") or 0)
            events.append((safe_float(o.get("time") or 0), _mask_handle(uid), f"bought {o.get('qty', 1)}x {o.get('name', 'product')}"))
    for d in (db.data.get("deposits") or []):
        if isinstance(d, dict) and d.get("status") == "approved" and d.get("user_id"):
            uid = int(d.get("user_id") or 0)
            amt = round(safe_float(d.get("credited_amount") or d.get("amount") or 0), 2)
            events.append((safe_float(d.get("approved_at") or d.get("time") or 0), _mask_handle(uid), f"deposited {amt} {db.currency} via {d.get('method', 'Wallet')}"))
    for t in (db.data.get("transfers") or []):
        if isinstance(t, dict) and t.get("from_id"):
            uid = int(t.get("from_id") or 0)
            amt = round(safe_float(t.get("amount") or 0), 2)
            events.append((safe_float(t.get("time") or 0), _mask_handle(uid), f"transferred {amt} {t.get('currency') or db.currency}"))
    for la in (db.data.get("live_activity") or []):
        if isinstance(la, dict) and la.get("text"):
            events.append((safe_float(la.get("time") or 0), str(la.get("username") or _mask_handle(int(la.get("uid") or 0), default_tag="Live")), str(la.get("text"))))

    events.sort(key=lambda e: e[0], reverse=True)
    for _ts, uname, act in events[:14]:
        feed.append({"username": uname, "product": act})

    if len(feed) < 6:
        presets = [
            ("@Secur****", "generated 2FA live OTP"),
            ("@Alex9****", "deposited $25.00 via bKash"),
            ("@DevRo****", "bought 5x VPN Accounts"),
            ("@Proxy****", "checked 50 live residential proxies"),
            ("@Crypt****", "deposited $50.00 via Binance Pay"),
            ("@TechB****", "bought 10x USA Proxies"),
            ("@VipBu****", "transferred $15.00 balance"),
        ]
        for u, act in presets:
            if len(feed) >= 8:
                break
            feed.append({"username": u, "product": act})
    return jsonify({"ok": True, "data": [{"username": x["username"], "product": x["product"]} for x in feed[:16]]})


# ── Notifications (Admin Broadcasts + User Alerts) ───────────────────────────

@store_api.route("/notifications")
def user_notifications():
    db.reload()
    tg = _get_tg_user()
    uid = int(tg.get("id", 0)) if tg else 0
    rec = db.get_user(uid) if uid else None
    read_ids = set((rec or {}).get("read_notifications") or [])
    items = _build_notifications(uid, read_ids)
    unread = sum(1 for i in items if not i.get("read"))
    return jsonify({"ok": True, "data": items, "unread": unread})


@store_api.route("/notifications/read", methods=["POST"])
def mark_notifications_read():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    cur = list(rec.get("read_notifications") or [])
    if body.get("all"):
        for item in _build_notifications(uid, set()):
            if item["id"] not in cur:
                cur.append(item["id"])
    else:
        for nid in (body.get("ids") or []):
            ns = str(nid).strip()
            if ns and ns not in cur:
                cur.append(ns)
    rec["read_notifications"] = cur[-120:]
    try:
        db._sync_save()
    except Exception:
        pass
    rem_items = _build_notifications(uid, set(rec["read_notifications"]))
    unread_left = sum(1 for i in rem_items if not i.get("read"))
    return jsonify({"ok": True, "unread": unread_left})


# ── Unified History (Orders, Deposits, Transfers, Redeems) ───────────────────

@store_api.route("/history")
def user_history():
    tg = _get_tg_user()
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    rows = []
    for o in (db.data.get("orders") or []):
        if o.get("user_id") != uid:
            continue
        ts = safe_float(o.get("time") or 0)
        tot = round(safe_float(o.get("total")), 2)
        rows.append({
            "kind": "order",
            "id": o.get("id"),
            "title": o.get("name") or "Order",
            "subtitle": f"Invoice {o.get('invoice', '')} · Qty {o.get('qty', 1)}",
            "amount": f"-${tot:.2f}" if db.currency in ("USD", "USDT") else f"-{tot:.2f} {db.currency}",
            "positive": False,
            "status": str(o.get("status") or "pending").lower(),
            "time": _fmt_hist_ts(ts),
            "ts": ts,
            "order_id": o.get("id"),
        })
    for d in (db.data.get("deposits") or []):
        if d.get("user_id") != uid:
            continue
        ts = safe_float(d.get("time") or 0)
        unit = deposit_unit(d)
        claimed = deposit_claimed(d)
        amt_str = f"+${claimed:.2f}" if unit in ("USD", "USDT") else f"+{claimed:g} {unit}"
        rows.append({
            "kind": "deposit",
            "id": d.get("id"),
            "title": f"Deposit · {d.get('method', '')}",
            "subtitle": f"TrxID {d.get('txid') or '—'}",
            "amount": amt_str,
            "positive": True,
            "status": str(d.get("status") or "pending").lower(),
            "time": _fmt_hist_ts(ts),
            "ts": ts,
        })
    for t in (db.data.get("transfers") or []):
        if t.get("from_id") != uid and t.get("to_id") != uid:
            continue
        ts = safe_float(t.get("time") or 0)
        is_out = t.get("from_id") == uid
        amt = round(safe_float(t.get("amount")), 2)
        cur = t.get("currency", db.currency)
        rows.append({
            "kind": "transfer",
            "id": t.get("id"),
            "title": f"Transfer {'to #' + str(t.get('to_id')) if is_out else 'from #' + str(t.get('from_id'))}",
            "subtitle": str(t.get("note") or "Balance transfer"),
            "amount": f"{'-' if is_out else '+'}{amt:.2f} {cur}",
            "positive": not is_out,
            "status": "completed",
            "time": _fmt_hist_ts(ts),
            "ts": ts,
        })
    for r in (db.data.get("redeems") or []):
        if r.get("user_id") != uid:
            continue
        ts = safe_float(r.get("time") or 0)
        amt = round(safe_float(r.get("amount")), 2)
        rows.append({
            "kind": "redeem",
            "id": r.get("id"),
            "title": f"Redeemed {r.get('code', '')}",
            "subtitle": "Promo code reward",
            "amount": f"+${amt:.2f}" if db.currency in ("USD", "USDT") else f"+{amt:.2f} {db.currency}",
            "positive": True,
            "status": "credited",
            "time": _fmt_hist_ts(ts),
            "ts": ts,
        })
    rows.sort(key=lambda x: x.get("ts", 0), reverse=True)
    return jsonify({"ok": True, "data": rows[:60]})


# ── Redeem Promo Code / Tokens ───────────────────────────────────────────────

@store_api.route("/redeem", methods=["POST"])
def redeem_code():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    blk = _blocked_api_error(uid)
    if blk:
        return blk
    db.reload()
    if not _store_features()["redeem_enabled"]:
        return jsonify({"ok": False, "error": "Redeem is currently disabled by store admin."}), 403
    body = request.get_json(force=True, silent=True) or {}
    code = str(body.get("code") or "").strip().upper()
    if not code or len(code) > 40:
        return jsonify({"ok": False, "error": "Enter a valid promo code"}), 400
    _ensure_user(tg)

    async def _do_redeem():
        return await db.use_promo_code(code, uid)

    try:
        loop = asyncio.new_event_loop()
        pc = loop.run_until_complete(_do_redeem())
        loop.close()
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    rec = db.user(uid)
    rdm_row = {
        "id": "rdm_" + secrets.token_hex(6),
        "user_id": uid,
        "code": pc.get("code", code),
        "amount": round(safe_float(pc.get("amount", 0)), 2),
        "currency": db.currency,
        "time": time.time(),
    }
    db.data.setdefault("redeems", []).append(rdm_row)
    try:
        db._sync_save()
    except Exception:
        pass
    _notify_user(
        uid,
        f"🎟️ *Code Redeemed:* `{rdm_row['code']}`\n"
        f"💵 *Credited:* +{money(rdm_row['amount'])} {db.currency}",
    )
    return jsonify({
        "ok": True,
        "code": rdm_row["code"],
        "amount": rdm_row["amount"],
        "new_balance": round(safe_float(rec.get("balance")), 2),
        "currency": db.currency,
    })


# ── Live Tools: 2FA TOTP Authenticator & Advanced Proxy Checker ─────────────

def _parse_totp_input(secret_raw: str) -> dict:
    """Parse raw Base32 secret OR otpauth://totp/... URI cleanly before casing."""
    raw_s = str(secret_raw or "").strip()
    extracted_label = ""
    digits = 6
    period = 30
    algo = "SHA1"
    if raw_s.lower().startswith("otpauth://"):
        parsed_uri = urllib.parse.urlparse(raw_s)
        qs = urllib.parse.parse_qs(parsed_uri.query)
        raw_s = (qs.get("secret") or [""])[0]
        issuer = (qs.get("issuer") or [""])[0].strip()
        acct = urllib.parse.unquote((parsed_uri.path or "").lstrip("/")).strip()
        if ":" in acct and not issuer:
            issuer, acct = [x.strip() for x in acct.split(":", 1)]
        elif ":" in acct and issuer:
            acct = acct.split(":", 1)[-1].strip()
        if issuer and acct and issuer.lower() != acct.lower():
            extracted_label = f"{issuer} ({acct})"
        else:
            extracted_label = issuer or acct
        try:
            d = int((qs.get("digits") or [6])[0])
            if d in (6, 7, 8):
                digits = d
        except Exception:
            pass
        try:
            p = int((qs.get("period") or [30])[0])
            if 10 <= p <= 120:
                period = p
        except Exception:
            pass
        alg = str((qs.get("algorithm") or ["SHA1"])[0] or "SHA1").upper()
        if alg in ("SHA1", "SHA256", "SHA512"):
            algo = alg
    cleaned = re.sub(r"[\s\-]+", "", raw_s).upper()
    if not re.fullmatch(r"[A-Z2-7]+=*", cleaned):
        # Look for Base32 candidate if user passed formatted combo e.g. user:pass:SECRET or key|label
        parts = re.split(r"[:|;, \t\r\n]+", str(secret_raw or "").strip())
        candidate = ""
        for p in reversed(parts):
            pc = re.sub(r"[\s\-]+", "", p).upper()
            if len(pc) >= 8 and re.fullmatch(r"[A-Z2-7]+=*", pc):
                candidate = pc
                break
        if candidate:
            cleaned = candidate
        else:
            raise ValueError("Invalid Base32 2FA secret key")
    return {
        "secret": cleaned,
        "label": extracted_label[:40],
        "digits": digits,
        "period": period,
        "algo": algo,
    }


def _compute_totp(secret_raw: str, at_time: float | None = None,
                  digits: int = 6, period: int = 30, algo: str = "SHA1") -> tuple[str, int]:
    info = _parse_totp_input(secret_raw)
    cleaned = info["secret"]
    digits = info["digits"] if str(secret_raw or "").strip().lower().startswith("otpauth://") else int(digits or 6)
    period = info["period"] if str(secret_raw or "").strip().lower().startswith("otpauth://") else int(period or 30)
    algo = info["algo"] if str(secret_raw or "").strip().lower().startswith("otpauth://") else str(algo or "SHA1").upper()
    pad_len = (-len(cleaned)) % 8
    padded = cleaned + ("=" * pad_len)
    key = base64.b32decode(padded, casefold=True)
    now_i = int(at_time if at_time is not None else time.time())
    period = max(10, int(period or 30))
    digits = int(digits or 6)
    counter = now_i // period
    msg = struct.pack(">Q", counter)
    hashmod = {"SHA256": hashlib.sha256, "SHA512": hashlib.sha512}.get(algo, hashlib.sha1)
    digest = _hmac.new(key, msg, hashmod).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    remaining = period - (now_i % period)
    return f"{code_int:0{digits}d}", remaining


def _is_public_host(host: str) -> tuple[bool, str]:
    host_clean = str(host or "").strip().strip("[]")
    if not host_clean:
        return False, "Empty host"
    if host_clean.lower() in ("localhost", "ip6-localhost", "ip6-loopback"):
        return False, "Localhost targets are not allowed"
    try:
        ip_obj = ipaddress.ip_address(host_clean)
        if (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
                or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified):
            return False, "Private or reserved IP targets are not allowed"
        return True, str(ip_obj)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host_clean, None, proto=socket.IPPROTO_TCP)
    except Exception:
        return False, "Could not resolve hostname"
    if not infos:
        return False, "Could not resolve hostname"
    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(addr)
            if (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
                    or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified):
                return False, "Hostname resolves to a private/reserved address"
        except ValueError:
            return False, "Invalid resolved address"
    return True, infos[0][4][0]


def _has_explicit_proxy_scheme(raw: str) -> bool:
    s = str(raw or "").strip()
    s = re.sub(r'^[^\x00-\x7F\[]+', '', s).strip().lower()
    if "://" in s and s.split("://", 1)[0] in ("http", "https", "socks4", "socks4a", "socks5", "socks5h"):
        return True
    if re.match(r"^(socks5h?|socks4a?|https?):", s, re.I):
        return True
    return False


def _parse_proxy_full(raw: str, requested_proto: str = "auto") -> dict:
    from importers import parse_proxy
    s = str(raw or "").strip()
    if not s:
        raise ValueError("Enter a proxy address (host:port or full credentials)")
    parsed = parse_proxy(s)
    if not parsed:
        raise ValueError("Unsupported proxy format. Try ip:port, user:pass@ip:port, or scheme://user:pass@ip:port")
    explicit = _has_explicit_proxy_scheme(s)
    req_p = str(requested_proto or "auto").strip().lower()
    if req_p == "all":
        req_p = "auto"
    allowed_protos = ("auto", "http", "https", "socks4", "socks4a", "socks5", "socks5h")
    if req_p not in allowed_protos:
        req_p = "auto"
    parsed["explicit_scheme"] = explicit
    if req_p != "auto":
        parsed["scheme"] = req_p
    elif not explicit:
        parsed["scheme"] = "auto"
    return parsed


def _unit_to_mb(amount_val, unit_str: str) -> float | None:
    try:
        val = float(amount_val)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    u = str(unit_str or "MB").strip().upper()
    if u in ("GB", "G"):
        return round(val * 1024.0, 2)
    if u in ("TB", "T"):
        return round(val * 1024.0 * 1024.0, 2)
    if u in ("KB", "K"):
        return round(val / 1024.0, 4)
    return round(val, 2)


def _lookup_store_proxy_quota(host: str, port: int, user: str = "", uid: int = 0) -> dict | None:
    """Match a checked proxy against delivered store orders/products for real package MB info."""
    try:
        needle_hp = f"{host}:{port}".lower()
        orders = db.data.get("orders") or []
        best_prod_id = None
        # Prefer the caller's own orders first, then any delivered store order matching this endpoint/user
        ordered_candidates = [
            o for o in sorted(orders, key=lambda x: safe_float(x.get("time", 0)), reverse=True)
            if isinstance(o, dict) and (uid == 0 or o.get("user_id") == uid)
        ] + [
            o for o in sorted(orders, key=lambda x: safe_float(x.get("time", 0)), reverse=True)
            if isinstance(o, dict) and uid > 0 and o.get("user_id") != uid
        ]
        for o in ordered_candidates:
            delivered = o.get("delivered") or []
            if not isinstance(delivered, list):
                continue
            for line in delivered:
                ls = str(line or "").lower()
                if needle_hp in ls and (not user or user.lower() in ls):
                    best_prod_id = o.get("product_id")
                    break
            if best_prod_id:
                break
        if best_prod_id:
            prod = db.product(int(best_prod_id))
            if prod and prod.get("data_amount"):
                pkg_mb = _unit_to_mb(prod.get("data_amount"), prod.get("data_unit") or "MB")
                if pkg_mb:
                    return {
                        "source": "store_package",
                        "package_mb": pkg_mb,
                        "label": f"{prod.get('data_amount')} {prod.get('data_unit') or 'MB'} ({prod.get('name', 'Package')})",
                    }
        # Fallback: scan unsold/in-stock proxy product lines if no order match
        for prod in (db.data.get("products") or []):
            if not isinstance(prod, dict) or not prod.get("data_amount"):
                continue
            for item in (prod.get("content") or []):
                ls = str(item or "").lower()
                if needle_hp in ls and (not user or user.lower() in ls):
                    pkg_mb = _unit_to_mb(prod.get("data_amount"), prod.get("data_unit") or "MB")
                    if pkg_mb:
                        return {
                            "source": "store_package",
                            "package_mb": pkg_mb,
                            "label": f"{prod.get('data_amount')} {prod.get('data_unit') or 'MB'} ({prod.get('name', 'Package')})",
                        }
    except Exception:
        pass
    return None


def _extract_quota_from_headers(headers: dict) -> dict | None:
    if not headers:
        return None
    lower = {str(k).lower(): str(v).strip() for k, v in headers.items()}
    cand_keys = (
        "x-remaining-mb", "proxy-remaining-mb", "x-bandwidth-remaining",
        "x-data-left", "x-traffic-remaining", "x-quota-remaining",
    )
    for k in cand_keys:
        if k in lower and lower[k]:
            m = re.search(r"([\d.]+)\s*(kb|mb|gb|tb)?", lower[k], re.I)
            if m:
                mb = _unit_to_mb(m.group(1), m.group(2) or "MB")
                if mb is not None:
                    return {"source": "proxy_headers", "remaining_mb": mb, "label": f"{mb} MB remaining (Proxy Header)"}
    return None


def _parse_mb_value(val, key_hint: str = "") -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        kh = key_hint.lower()
        if "gb" in kh:
            return round(v * 1024.0, 2)
        if "byte" in kh:
            return round(v / (1024.0 * 1024.0), 3)
        return round(v, 2)
    m = re.search(r"([\d.]+)\s*(bytes|kb|mb|gb|tb)?", str(val), re.I)
    if not m:
        return None
    unit = (m.group(2) or ("GB" if "gb" in key_hint.lower() else "MB")).upper()
    if unit == "BYTES":
        return round(float(m.group(1)) / (1024.0 * 1024.0), 3)
    return _unit_to_mb(m.group(1), unit)


def _fetch_provider_quota_api(quota_api_url: str, provider: str = "") -> dict | None:
    url = str(quota_api_url or "").strip()
    if not url:
        return None
    prov = str(provider or "").strip().lower()
    try:
        pu = urllib.parse.urlparse(url)
        if pu.scheme not in ("http", "https") or not pu.hostname:
            return {"source": "provider_api", "error": "Invalid Quota API URL"}
        ok_q, err_q = _is_public_host(pu.hostname)
        if not ok_q:
            return {"source": "provider_api", "error": err_q}
        import requests as _req
        resp = _req.get(url, timeout=5.0, headers={"Accept": "application/json", "User-Agent": "AutoStoreProxyCheck/1.0"}, allow_redirects=False)
        if resp.status_code >= 400:
            return {"source": "provider_api", "error": f"HTTP {resp.status_code}"}
        data = resp.json()
        flat = {}
        def _walk(obj):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, (dict, list)):
                        _walk(v)
                    else:
                        lk = str(k).lower()
                        if lk not in flat or flat[lk] in (None, ""):
                            flat[lk] = v
            elif isinstance(obj, list) and obj:
                _walk(obj[0])
        _walk(data)
        rem_mb = None
        used_mb = None
        tot_mb = None
        # Viral providers (IPFoxy, Cherry Proxy, IPRoyal, Smartproxy, PiaProxy, 9Proxy, Webshare, Oxylabs)
        rem_exact = (
            "remaining_mb", "remain_mb", "balance_mb", "left_mb", "bandwidth_left_mb",
            "remaining_flow", "left_traffic", "flow_left", "residue", "band_balance",
            "gb_left", "remaining_gb", "traffic_remaining", "bandwidth_left", "unused_traffic",
            "unused", "remain_flow", "flow", "balance", "remaining", "available",
        )
        used_exact = (
            "used_mb", "bandwidth_used_mb", "used_flow", "traffic_used", "bandwidth_used",
            "consumed", "used_gb", "used_traffic", "used",
        )
        tot_exact = (
            "total_mb", "total_flow", "total_traffic", "bandwidth_total", "package_mb",
            "quota_mb", "total_gb", "limit_mb", "traffic_limit", "quota", "total",
        )
        unit_tokens = ("mb", "gb", "tb", "kb", "data", "traffic", "bandwidth", "quota", "byte", "flow", "balance", "residue", "unused")
        for k, v in flat.items():
            if v is None or v == "":
                continue
            if rem_mb is None and (k in rem_exact or (any(w in k for w in ("remaining", "remain", "left", "available", "balance", "residue", "unused")) and any(u in k for u in unit_tokens))):
                rem_mb = _parse_mb_value(v, k)
            elif used_mb is None and (k in used_exact or (any(w in k for w in ("used", "consumed")) and any(u in k for u in unit_tokens))):
                used_mb = _parse_mb_value(v, k)
            elif tot_mb is None and (k in tot_exact or (any(w in k for w in ("total", "limit", "package", "quota")) and any(u in k for u in unit_tokens))):
                tot_mb = _parse_mb_value(v, k)
        if rem_mb is None and tot_mb is not None and used_mb is not None:
            rem_mb = round(max(0.0, tot_mb - used_mb), 2)
        if rem_mb is not None or tot_mb is not None or used_mb is not None:
            out = {"source": "provider_api", "provider": prov or "custom"}
            if rem_mb is not None:
                out["remaining_mb"] = rem_mb
            if used_mb is not None:
                out["used_mb"] = used_mb
            if tot_mb is not None:
                out["total_mb"] = tot_mb
            prov_lbl = (prov.upper() if prov and prov != "custom" else "Provider API")
            out["label"] = (f"{rem_mb} MB left" if rem_mb is not None else f"{tot_mb} MB total") + f" ({prov_lbl})"
            return out
        return {"source": "provider_api", "error": "No MB/GB fields found in JSON response"}
    except Exception as exc:
        return {"source": "provider_api", "error": type(exc).__name__}


def _country_flag(code: str) -> str:
    cc = str(code or "").strip().upper()
    if len(cc) != 2 or not cc.isalpha():
        return "🌐"
    return chr(0x1F1E6 + ord(cc[0]) - ord("A")) + chr(0x1F1E6 + ord(cc[1]) - ord("A"))


def _build_proxy_url(scheme: str, host: str, port: int, user: str = "", pwd: str = "") -> str:
    auth = ""
    if user:
        auth = f"{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(pwd or '', safe='')}@"
    # requests uses socks5h so DNS resolves cleanly through the proxy
    req_scheme = "socks5h" if scheme == "socks5" else scheme
    h_clean = str(host or "").strip().strip("[]")
    h_url = f"[{h_clean}]" if ":" in h_clean else h_clean
    return f"{req_scheme}://{auth}{h_url}:{port}"


def _lookup_geo_direct(exit_ip: str) -> dict:
    """Fast direct GeoIP enrichment when exit IP came from ipify/httpbin/amazonaws."""
    ip_s = str(exit_ip or "").strip()
    if not ip_s:
        return {}
    try:
        ipaddress.ip_address(ip_s)
    except ValueError:
        return {}
    try:
        import requests as _req
        r = _req.get(
            f"http://ip-api.com/json/{ip_s}?fields=status,country,countryCode,regionName,city,isp,org,as,proxy,hosting,query",
            timeout=2.0,
            headers={"User-Agent": "AutoStoreProxyCheck/1.0"},
        )
        if r.status_code == 200:
            j = r.json()
            if isinstance(j, dict) and j.get("status") != "fail" and j.get("query"):
                return {
                    "country": j.get("country") or "",
                    "country_code": j.get("countryCode") or "",
                    "flag": _country_flag(j.get("countryCode") or ""),
                    "city": j.get("city") or "",
                    "region": j.get("regionName") or "",
                    "isp": j.get("isp") or j.get("org") or "",
                    "asn": j.get("as") or "",
                    "proxy_type": "Datacenter / Hosting" if j.get("hosting") else ("Proxy / VPN" if j.get("proxy") else "Residential / Clean IP"),
                }
    except Exception:
        pass
    try:
        import requests as _req
        r = _req.get(
            f"https://ipwho.is/{ip_s}",
            timeout=2.0,
            headers={"User-Agent": "AutoStoreProxyCheck/1.0"},
        )
        if r.status_code == 200:
            j = r.json()
            if isinstance(j, dict) and j.get("success") is not False and j.get("ip"):
                cc = j.get("country_code") or ""
                conn = j.get("connection") or {}
                return {
                    "country": j.get("country") or "",
                    "country_code": cc,
                    "flag": _country_flag(cc),
                    "city": j.get("city") or "",
                    "region": j.get("region") or "",
                    "isp": conn.get("isp") or conn.get("org") or "",
                    "asn": f"AS{conn.get('asn')}" if conn.get("asn") else "",
                    "proxy_type": "Verified Tunnel",
                }
    except Exception:
        pass
    return {}


def _is_proxy_auth_error(exc: Exception) -> bool:
    low = str(exc or "").lower()
    return (
        "407" in low
        or "authentication" in low
        or "invalid username" in low
        or "auth method" in low
        or ("auth" in low and "fail" in low)
    )


def _humanize_proxy_error(exc: Exception) -> str:
    msg = str(exc or "")
    low = msg.lower()
    if _is_proxy_auth_error(exc):
        return "Authentication failed (wrong username/password)"
    if "timed out" in low or "timeout" in low:
        return "Connection timed out"
    if "connection refused" in low or "actively refused" in low:
        return "Connection refused"
    if "ssl" in low or "tls" in low or "certificate" in low:
        return "SSL/TLS handshake failed"
    if "remote end closed" in low or "connection aborted" in low or "connectionreseterror" in low:
        return "Proxy closed connection"
    if "proxyerror" in type(exc).__name__.lower() or "unable to connect to proxy" in low:
        return "Proxy handshake / tunnel failed"
    if "socks" in low:
        return "SOCKS handshake failed"
    return type(exc).__name__


def _probe_protocol(host: str, port: int, user: str, pwd: str, proto: str, speed_test: bool = False, timeout_s: float = 6.0) -> dict:
    import requests as _req
    req_to = max(2.0, min(15.0, float(timeout_s or 6.0)))
    conn_to = min(req_to, 4.5)
    timeout_tuple = (conn_to, req_to)
    proto_l = str(proto or "http").lower()

    # HTTPS proxies are almost always HTTP proxies supporting HTTPS CONNECT, though a minority use TLS-to-proxy.
    if proto_l == "https":
        scheme_variants = ["http", "https"]
        endpoints = [
            ("https://ipwho.is/", "ipwho"),
            ("https://api.ipify.org?format=json", "ipify"),
            ("https://checkip.amazonaws.com", "text"),
        ]
    elif proto_l in ("socks4", "socks4a"):
        scheme_variants = ["socks4a", "socks4"]
        endpoints = [
            ("http://ip-api.com/json/?fields=status,message,country,countryCode,regionName,city,isp,org,as,proxy,hosting,query", "ipapi"),
            ("https://ipwho.is/", "ipwho"),
            ("https://api.ipify.org?format=json", "ipify"),
            ("http://httpbin.org/ip", "httpbin"),
        ]
    else:
        scheme_variants = [proto_l]
        endpoints = [
            ("http://ip-api.com/json/?fields=status,message,country,countryCode,regionName,city,isp,org,as,proxy,hosting,query", "ipapi"),
            ("https://ipwho.is/", "ipwho"),
            ("https://api.ipify.org?format=json", "ipify"),
            ("http://httpbin.org/ip", "httpbin"),
            ("http://api.ipify.org?format=json", "ipify"),
            ("https://checkip.amazonaws.com", "text"),
        ]

    last_err = "Unreachable"
    for proxy_scheme in scheme_variants:
        purl = _build_proxy_url(proxy_scheme, host, port, user, pwd)
        proxies = {"http": purl, "https": purl}
        sess = _req.Session()
        sess.trust_env = False
        try:
            for ep_idx, (ep_url, ep_kind) in enumerate(endpoints):
                t0 = time.monotonic()
                try:
                    r = sess.get(
                        ep_url,
                        proxies=proxies,
                        timeout=timeout_tuple,
                        headers={"User-Agent": "curl/8.5.0"},
                    )
                except Exception as exc:
                    if _is_proxy_auth_error(exc):
                        return {
                            "alive": False,
                            "auth_failed": True,
                            "protocol": proto_l.upper(),
                            "latency_ms": 0,
                            "error": "Authentication failed (wrong username/password)",
                        }
                    last_err = _humanize_proxy_error(exc)
                    low_exc = str(exc or "").lower()
                    has_more = ep_idx < len(endpoints) - 1
                    is_http_ep = ep_url.startswith("http://")
                    is_proxy_err = isinstance(exc, _req.exceptions.ProxyError)
                    if is_http_ep and has_more and ("403" in low_exc or "405" in low_exc or "forbidden" in low_exc or "badstatusline" in low_exc):
                        continue
                    if "connection refused" in low_exc or "actively refused" in low_exc or "connect timeout" in low_exc:
                        break
                    if is_proxy_err:
                        if proxy_scheme == "http" and proto_l == "https":
                            break
                        if not is_http_ep:
                            break
                        if has_more:
                            continue
                        break
                    if has_more:
                        continue
                    break

                ms = max(1, int((time.monotonic() - t0) * 1000))
                if r.status_code == 407:
                    return {
                        "alive": False,
                        "auth_failed": True,
                        "protocol": proto_l.upper(),
                        "latency_ms": ms,
                        "error": "Proxy Authentication Required (HTTP 407)",
                    }
                if r.status_code >= 400:
                    last_err = f"HTTP {r.status_code}"
                    # Rate-limit / target block on one GeoIP API must fall through to the next check URL
                    continue

                hdr_quota = _extract_quota_from_headers(dict(r.headers))
                geo = {}
                exit_ip = ""
                if ep_kind == "text":
                    cand_ip = str(r.text or "").strip().splitlines()[0].strip() if r.text else ""
                    try:
                        ipaddress.ip_address(cand_ip)
                        exit_ip = cand_ip
                    except ValueError:
                        last_err = "Invalid check response"
                        continue
                else:
                    try:
                        j = r.json()
                    except Exception:
                        last_err = "Invalid JSON from target"
                        continue
                    if not isinstance(j, dict):
                        continue
                    if ep_kind == "ipapi":
                        if j.get("status") == "fail" or not j.get("query"):
                            last_err = str(j.get("message") or "GeoIP lookup blocked")
                            continue
                        exit_ip = str(j.get("query") or "").strip()
                        geo = {
                            "country": j.get("country") or "",
                            "country_code": j.get("countryCode") or "",
                            "flag": _country_flag(j.get("countryCode") or ""),
                            "city": j.get("city") or "",
                            "region": j.get("regionName") or "",
                            "isp": j.get("isp") or j.get("org") or "",
                            "asn": j.get("as") or "",
                            "proxy_type": "Datacenter / Hosting" if j.get("hosting") else ("Proxy / VPN" if j.get("proxy") else "Residential / Clean IP"),
                        }
                    elif ep_kind == "ipwho":
                        if j.get("success") is False or not j.get("ip"):
                            last_err = str(j.get("message") or "GeoIP lookup limited")
                            continue
                        cc = j.get("country_code") or ""
                        conn = j.get("connection") or {}
                        exit_ip = str(j.get("ip") or "").strip()
                        geo = {
                            "country": j.get("country") or "",
                            "country_code": cc,
                            "flag": _country_flag(cc),
                            "city": j.get("city") or "",
                            "region": j.get("region") or "",
                            "isp": conn.get("isp") or conn.get("org") or "",
                            "asn": f"AS{conn.get('asn')}" if conn.get("asn") else "",
                            "proxy_type": "Verified Tunnel",
                        }
                    elif ep_kind == "ipify":
                        exit_ip = str(j.get("ip") or "").strip()
                    elif ep_kind == "httpbin":
                        orig = str(j.get("origin") or "").strip()
                        exit_ip = orig.split(",")[0].strip() if orig else ""

                if not exit_ip:
                    last_err = "Empty exit IP"
                    continue

                if not geo:
                    geo = _lookup_geo_direct(exit_ip) or {"proxy_type": "Verified Tunnel"}

                tested_mb = None
                speed_mbps = None
                speed_kbps = None
                if speed_test:
                    cap_bytes = 262144  # 256 KB capped real measurement
                    speed_urls = [
                        f"https://speed.cloudflare.com/__down?bytes={cap_bytes}",
                        f"http://speed.cloudflare.com/__down?bytes={cap_bytes}",
                    ]
                    if proto_l == "https":
                        speed_urls = speed_urls[:1]
                    for s_url in speed_urls:
                        try:
                            dt0 = time.monotonic()
                            total_bytes = 0
                            with sess.get(s_url, proxies=proxies, stream=True, timeout=(conn_to, 5.0)) as sr:
                                if not hdr_quota:
                                    hdr_quota = _extract_quota_from_headers(dict(sr.headers))
                                if sr.status_code < 400:
                                    for chunk in sr.iter_content(chunk_size=16384):
                                        if chunk:
                                            total_bytes += len(chunk)
                                        if total_bytes >= cap_bytes or (time.monotonic() - dt0) > 4.5:
                                            break
                            elapsed = max(0.05, time.monotonic() - dt0)
                            if total_bytes > 0:
                                tested_mb = round(total_bytes / (1024.0 * 1024.0), 3)
                                speed_kbps = round((total_bytes / 1024.0) / elapsed, 1)
                                speed_mbps = round((total_bytes * 8.0) / (elapsed * 1_000_000.0), 2)
                                break
                        except Exception:
                            continue

                out_proto = "HTTPS" if (proto_l == "https" or ep_url.startswith("https://") and proto_l == "https") else (
                    "SOCKS5" if proto_l in ("socks5", "socks5h") else (
                        "SOCKS4" if proto_l in ("socks4", "socks4a") else "HTTP"
                    )
                )
                return {
                    "alive": True,
                    "auth_failed": False,
                    "protocol": out_proto,
                    "latency_ms": ms,
                    "exit_ip": exit_ip,
                    "geo": geo,
                    "tested_mb": tested_mb,
                    "speed_mbps": speed_mbps,
                    "speed_kbps": speed_kbps,
                    "header_quota": hdr_quota,
                }
        finally:
            try:
                sess.close()
            except Exception:
                pass

    return {
        "alive": False,
        "auth_failed": False,
        "protocol": proto_l.upper(),
        "latency_ms": 0,
        "error": last_err,
    }


def _check_single_proxy_real(raw_line: str, requested_proto: str = "auto",
                             speed_test: bool = True, uid: int = 0,
                             provider_quota: dict | None = None,
                             timeout_s: float = 6.0) -> dict:
    try:
        parsed = _parse_proxy_full(raw_line, requested_proto)
    except ValueError as ve:
        return {"ok": False, "raw": raw_line, "alive": False, "error": str(ve)}

    host = parsed["host"]
    port = int(parsed["port"])
    user = parsed.get("user") or ""
    pwd = parsed.get("pass") or ""
    scheme = parsed.get("scheme") or "auto"

    ok_host, info_or_err = _is_public_host(host)
    if not ok_host:
        return {"ok": False, "raw": raw_line, "host": host, "port": port, "alive": False, "error": info_or_err}

    req_to = max(2.0, min(15.0, float(timeout_s or 6.0)))
    tcp_target = info_or_err
    # Fast TCP port reachability pre-check so dead IPs/ports fail once instead of repeating across HTTP/SOCKS5/SOCKS4
    tcp_err = ""
    try:
        with socket.create_connection((tcp_target, port), timeout=min(req_to, 4.5)):
            pass
    except ConnectionRefusedError:
        tcp_err = "Connection refused (port closed)"
    except (socket.timeout, TimeoutError):
        tcp_err = "Connection timed out (host unreachable)"
    except OSError as exc:
        tcp_err = f"Unreachable ({exc.strerror or type(exc).__name__})"

    store_q = _lookup_store_proxy_quota(host, port, user, uid)

    if tcp_err:
        quota_info = dict(provider_quota) if (provider_quota and not provider_quota.get("error")) else (dict(store_q) if store_q else None)
        return {
            "ok": True,
            "raw": raw_line,
            "host": host,
            "port": port,
            "auth_used": bool(user),
            "alive": False,
            "auth_failed": False,
            "protocol": "AUTO" if scheme == "auto" else scheme.upper(),
            "latency_ms": 0,
            "exit_ip": "",
            "geo": {},
            "tested_mb": None,
            "speed_mbps": None,
            "speed_kbps": None,
            "quota": quota_info,
            "error": tcp_err,
        }

    if scheme == "auto":
        socks_ports = (1080, 1081, 1082, 1088, 9050, 9150, 10808, 10809)
        order = ["socks5", "socks4", "http"] if port in socks_ports else ["http", "socks5", "socks4"]
    else:
        order = [scheme]

    probe_host = info_or_err if re.fullmatch(r"[0-9a-fA-F:.]+", host) else host
    best_res = None
    for proto in order:
        res = _probe_protocol(probe_host, port, user, pwd, proto, speed_test=speed_test, timeout_s=req_to)
        best_res = res
        if res.get("alive") or res.get("auth_failed"):
            break

    quota_info = None
    if provider_quota and not provider_quota.get("error"):
        quota_info = dict(provider_quota)
    elif best_res and best_res.get("header_quota"):
        quota_info = dict(best_res["header_quota"])
    elif store_q:
        quota_info = dict(store_q)
    if quota_info and store_q and quota_info.get("source") != "store_package" and store_q.get("package_mb"):
        quota_info["package_mb"] = store_q["package_mb"]

    out = {
        "ok": True,
        "raw": raw_line,
        "host": host,
        "port": port,
        "auth_used": bool(user),
        "alive": bool(best_res and best_res.get("alive")),
        "auth_failed": bool(best_res and best_res.get("auth_failed")),
        "protocol": (best_res or {}).get("protocol", scheme.upper()),
        "latency_ms": int((best_res or {}).get("latency_ms") or 0),
        "exit_ip": (best_res or {}).get("exit_ip") or "",
        "geo": (best_res or {}).get("geo") or {},
        "tested_mb": (best_res or {}).get("tested_mb"),
        "speed_mbps": (best_res or {}).get("speed_mbps"),
        "speed_kbps": (best_res or {}).get("speed_kbps"),
        "quota": quota_info,
        "error": "" if (best_res and best_res.get("alive")) else ((best_res or {}).get("error") or "Unreachable"),
    }
    return out


@store_api.route("/tools/live")
def tools_live():
    db.reload()
    features = _store_features()
    prods = []
    for p in (db.data.get("products") or []):
        if not p.get("on", True):
            continue
        stock = int(p.get("stock") or 0)
        fake_on = bool(p.get("fake_on", False))
        fake_stock = int(p.get("fake_stock") or 0)
        prods.append({
            "id": p["id"],
            "name": p.get("name", ""),
            "desc": p.get("desc", ""),
            "price": float(p.get("price", 0)),
            "emoji": p.get("emoji", "📦"),
            "image": str(p.get("image") or ""),
            "data_amount": p.get("data_amount") or "",
            "data_unit": p.get("data_unit") or "",
            "cat": str(p.get("cat", "")).lower(),
            "kind": str(p.get("kind", "")).lower(),
            "stock": (stock + fake_stock) if fake_on else stock,
            "in_stock": stock > 0 or bool(p.get("content")) or p.get("kind") == "tmail",
            "delivery_mode": p.get("delivery_mode", "auto"),
            "currency": db.currency,
        })
    proxy_products = [p for p in prods if p["cat"] == "proxy" or "proxy" in p["name"].lower() or p["kind"] == "proxy"]
    return jsonify({
        "ok": True,
        "features": features,
        "proxy_products": proxy_products,
        "number_products": [],
        "trusted_mail_ready": bool(db.setting("trusted_mail_api_url") and db.setting("trusted_mail_api_key")),
    })


@store_api.route("/tools/2fa", methods=["POST"])
def tool_totp_generate():
    db.reload()
    if not _store_features()["tools_2fa_enabled"]:
        return jsonify({"ok": False, "error": "2FA tool is disabled by store admin."}), 403
    tg = _get_tg_user()
    uid = int(tg.get("id", 0)) if tg else 0
    body = request.get_json(force=True, silent=True) or {}
    secret = str(body.get("secret") or "").strip()
    try:
        parsed = _parse_totp_input(secret)
        code, remaining = _compute_totp(
            parsed["secret"],
            digits=parsed.get("digits", 6),
            period=parsed.get("period", 30),
            algo=parsed.get("algo", "SHA1")
        )
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    _record_live_activity(uid, "generated 2FA live OTP")
    return jsonify({
        "ok": True,
        "code": code,
        "remaining": remaining,
        "period": parsed["period"],
        "label": parsed["label"],
        "secret": parsed["secret"],
        "server_ts": int(time.time()),
    })


@store_api.route("/tools/2fa/keys", methods=["GET", "POST"])
def tool_totp_vault():
    db.reload()
    if not _store_features()["tools_2fa_enabled"]:
        return jsonify({"ok": False, "error": "2FA tool is disabled."}), 403
    tg = _get_tg_user(require_verified=(request.method == "POST"))
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    keys = list(rec.get("totp_keys") or [])
    if request.method == "GET":
        out = []
        for k in keys:
            try:
                from web import security_kit as _sk
                raw_sec = _sk.decrypt_secret(k.get("secret", ""))
                code, rem = _compute_totp(
                    raw_sec,
                    digits=int(k.get("digits") or 6),
                    period=int(k.get("period") or 30),
                    algo=str(k.get("algo") or "SHA1"),
                )
            except Exception:
                code, rem = "------", 0
            out.append({
                "id": k.get("id"),
                "label": k.get("label") or "Account",
                "code": code,
                "remaining": rem,
                "period": int(k.get("period") or 30),
            })
        return jsonify({"ok": True, "data": out, "server_ts": int(time.time())})

    blk = _blocked_api_error(uid)
    if blk:
        return blk
    body = request.get_json(force=True, silent=True) or {}
    raw_secret = str(body.get("secret") or "").strip()
    user_label = str(body.get("label") or "").strip()[:40]
    try:
        parsed = _parse_totp_input(raw_secret)
        code, rem = _compute_totp(
            parsed["secret"],
            digits=parsed["digits"],
            period=parsed["period"],
            algo=parsed["algo"],
        )
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    label = user_label if (user_label and user_label.lower() != "account") else (parsed["label"] or user_label or "Account")
    if len(keys) >= 25:
        return jsonify({"ok": False, "error": "Vault limit (25 accounts) reached"}), 400
    from web import security_kit as _sk
    item = {
        "id": "k_" + secrets.token_hex(5),
        "label": label,
        "secret": _sk.encrypt_secret(parsed["secret"]),
        "digits": parsed["digits"],
        "period": parsed["period"],
        "algo": parsed["algo"],
        "time": time.time(),
    }
    keys.append(item)
    rec["totp_keys"] = keys
    try:
        db._sync_save()
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "data": {
            "id": item["id"],
            "label": label,
            "code": code,
            "remaining": rem,
            "period": parsed["period"],
        },
        "server_ts": int(time.time()),
    })


@store_api.route("/tools/2fa/keys/<key_id>", methods=["DELETE"])
def tool_totp_vault_delete(key_id):
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    db.reload()
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    before = list(rec.get("totp_keys") or [])
    rec["totp_keys"] = [k for k in before if str(k.get("id")) != str(key_id)]
    try:
        db._sync_save()
    except Exception:
        pass
    return jsonify({"ok": True})


_PROXY_CHECK_LIMITS = {}

@store_api.route("/tools/proxy-check", methods=["POST"])
def tool_proxy_check():
    db.reload()
    _now = time.time()
    _ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "?")[:64]
    _recent = [t for t in _PROXY_CHECK_LIMITS.get(_ip, []) if _now - t < 60]
    if len(_recent) >= 12:
        return jsonify({"ok": False, "error": "Rate limit reached. Please wait a minute."}), 429
    _recent.append(_now)
    _PROXY_CHECK_LIMITS[_ip] = _recent
    if not _store_features()["tools_proxy_enabled"]:
        return jsonify({"ok": False, "error": "Proxy check tool is disabled by store admin."}), 403
    tg = _get_tg_user()
    uid = int(tg.get("id", 0)) if tg else 0
    body = request.get_json(force=True, silent=True) or {}
    requested_proto = str(body.get("protocol") or "auto").strip().lower()
    if requested_proto == "all":
        requested_proto = "auto"
    raw_input = str(body.get("proxy") or "").strip()
    raw_list = body.get("proxies")
    lines = []
    if isinstance(raw_list, list):
        lines = [str(x or "").strip() for x in raw_list if str(x or "").strip() and not str(x).strip().startswith("#")]
    elif raw_input:
        lines = [ln.strip() for ln in raw_input.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return jsonify({"ok": False, "error": "Enter one or more proxy strings"}), 400
    lines = lines[:50]

    try:
        timeout_s = max(2.0, min(15.0, float(body.get("timeout_s", 8) or 8)))
    except (TypeError, ValueError):
        timeout_s = 8.0
    try:
        workers = max(1, min(16, int(body.get("threads", 10) or 10)))
    except (TypeError, ValueError):
        workers = 10

    speed_test = bool(body.get("speed_test", len(lines) == 1))
    quota_api_url = str(body.get("quota_api_url") or "").strip()
    provider_hint = str(body.get("provider") or "").strip().lower()
    provider_quota = _fetch_provider_quota_api(quota_api_url, provider=provider_hint) if quota_api_url else None

    if len(lines) == 1:
        res = _check_single_proxy_real(
            lines[0],
            requested_proto=requested_proto,
            speed_test=speed_test,
            uid=uid,
            provider_quota=provider_quota,
            timeout_s=timeout_s,
        )
        if not res.get("ok") and not res.get("host"):
            return jsonify({"ok": False, "error": res.get("error") or "Invalid proxy"}), 400
        if not res.get("ok") and res.get("error"):
            return jsonify({"ok": False, "error": res["error"], "results": [res]}), 400
        alive_ms = int(res.get("latency_ms") or 0) if res.get("alive") else 0
        _record_live_activity(uid, f"checked 1 proxy ({'live' if res.get('alive') else 'dead'})")
        return jsonify({**res, "results": [res], "summary": {
            "total": 1,
            "alive": 1 if res.get("alive") else 0,
            "dead": 0 if res.get("alive") else 1,
            "auth_failed": 1 if res.get("auth_failed") else 0,
            "avg_ms": alive_ms if res.get("alive") else None,
        }})

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(workers, len(lines))) as pool:
        results = list(pool.map(
            lambda ln: _check_single_proxy_real(
                ln,
                requested_proto=requested_proto,
                speed_test=speed_test,
                uid=uid,
                provider_quota=provider_quota,
                timeout_s=timeout_s,
            ),
            lines,
        ))
    alive_lat = [int(r.get("latency_ms") or 0) for r in results if r.get("alive") and int(r.get("latency_ms") or 0) > 0]
    alive_cnt = sum(1 for r in results if r.get("alive"))
    auth_cnt = sum(1 for r in results if r.get("auth_failed"))
    avg_ms = int(round(sum(alive_lat) / len(alive_lat))) if alive_lat else None
    _record_live_activity(uid, f"checked {len(results)} proxy(s) ({alive_cnt} live)")
    return jsonify({
        "ok": True,
        "results": results,
        "summary": {
            "total": len(results),
            "alive": alive_cnt,
            "dead": len(results) - alive_cnt,
            "auth_failed": auth_cnt,
            "avg_ms": avg_ms,
        },
    })


# ── Business (Wholesale Reseller) ────────────────────────────────────────────

@store_api.route("/business")
def business_catalog():
    db.reload()
    features = _store_features()
    if not features["business_enabled"]:
        return jsonify({"ok": False, "enabled": False, "error": "Business section is disabled by admin."}), 403
    disc = features["business_discount"]
    min_qty = features["business_min_qty"]
    items = []
    for p in (db.data.get("products") or []):
        if not p.get("on", True):
            continue
        stock = int(p.get("stock") or 0)
        fake_on = bool(p.get("fake_on", False))
        fake_stock = int(p.get("fake_stock") or 0)
        display_stock = (stock + fake_stock) if fake_on else stock
        retail = round(safe_float(p.get("price", 0)), 4)
        wholesale_unit = round(retail * (1.0 - disc / 100.0), 4)
        items.append({
            "id": p["id"],
            "name": p.get("name", ""),
            "desc": p.get("desc", ""),
            "emoji": p.get("emoji", "📦"),
            "image": str(p.get("image") or ""),
            "data_amount": p.get("data_amount") or "",
            "data_unit": p.get("data_unit") or "",
            "cat": p.get("cat", ""),
            "sub_cat": str(p.get("sub_cat") or ""),
            "retail_price": retail,
            "wholesale_unit": wholesale_unit,
            "discount": disc,
            "stock": display_stock,
            "real_stock": stock,
            "in_stock": stock > 0 or bool(p.get("content")) or p.get("delivery_mode") == "manual",
            "delivery_mode": p.get("delivery_mode", "auto"),
            "currency": db.currency,
        })
    cats = []
    for c in (db.data.get("categories") or []):
        if c.get("id") and c.get("on", True):
            cats.append({
                "id": c["id"],
                "name": c.get("name", ""),
                "emoji": c.get("emoji", "📦"),
                "sub_categories": list(c.get("sub_categories") or []),
            })
    return jsonify({
        "ok": True,
        "enabled": True,
        "min_qty": min_qty,
        "discount": disc,
        "packs": features["business_packs"],
        "packages": features.get("business_packages") or [],
        "categories": cats,
        "currency": db.currency,
        "products": items,
    })


@store_api.route("/business/buy", methods=["POST"])
def business_buy():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    blk = _blocked_api_error(uid)
    if blk:
        return blk
    db.reload()
    features = _store_features()
    if not features["business_enabled"]:
        return jsonify({"ok": False, "error": "Business section is disabled by admin."}), 403
    body = request.get_json(force=True, silent=True) or {}
    pid = int(body.get("product_id", 0) or 0)
    qty = max(1, int(body.get("qty", 0) or 0))
    min_qty = features["business_min_qty"]
    if qty < min_qty:
        return jsonify({"ok": False, "error": f"Minimum wholesale quantity is {min_qty}"}), 400
    product = db.product(pid)
    if not product or not product.get("on", True):
        return jsonify({"ok": False, "error": "Product not found"}), 404
    disc = features["business_discount"]
    retail = safe_float(product.get("price", 0))
    total = round(retail * qty * (1.0 - disc / 100.0), 2)
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    if safe_float(rec.get("balance", 0)) < total:
        return jsonify({"ok": False, "error": "Insufficient balance", "required": total}), 400
    mode = product.get("delivery_mode", "auto")

    async def _do_biz_purchase():
        if mode == "auto":
            picked = await db.reserve_auto_items(pid, qty)
            if not picked:
                return None, None, "Insufficient stock for bulk quantity"
            if not await db.subtract_balance(uid, total):
                await db.release_auto_items(pid, picked)
                return None, None, "Insufficient balance"
            try:
                order = await db.create_order(uid, pid, qty)
            except Exception as exc:
                await db.add_balance(uid, total)
                await db.release_auto_items(pid, picked)
                return None, None, str(exc)
            order["unit"] = round(total / qty, 4)
            order["total"] = total
            order["wholesale"] = True
            order["discount_pct"] = disc
            order["delivered"] = list(picked)
            await db.set_order_status(order["id"], "delivered")
            return order, list(picked), None
        else:
            if not await db.subtract_balance(uid, total):
                return None, None, "Insufficient balance"
            try:
                order = await db.create_order(uid, pid, qty)
            except Exception as exc:
                await db.add_balance(uid, total)
                return None, None, str(exc)
            order["unit"] = round(total / qty, 4)
            order["total"] = total
            order["wholesale"] = True
            order["discount_pct"] = disc
            await db.save()
            return order, [], None

    try:
        loop = asyncio.new_event_loop()
        order, delivered, err = loop.run_until_complete(_do_biz_purchase())
        loop.close()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    if err:
        return jsonify({"ok": False, "error": err}), 400

    rec["total_orders"] = int(rec.get("total_orders", 0)) + 1
    rec["total_spent"] = round(safe_float(rec.get("total_spent")) + total, 2)
    rec["gems"] = int(rec.get("gems") or 0) + max(1, int(round(total)))
    try:
        db._sync_save()
    except Exception:
        pass
    if mode == "auto":
        if delivered:
            _deliver_to_bot_chat(uid, order, product, qty, total, delivered, wholesale=True)
    else:
        _notify_admin(f"💼 *Wholesale Order (Web Store)*\n👤 `{uid}`\n📦 {product.get('name','')} x{qty}\n💵 {money(total)} {db.currency} ({disc}% off)")
        _notify_user(uid, f"💼 *Wholesale Order Placed!*\n📦 {product.get('name','')} × {qty}\n💵 {money(total)} {db.currency}\n\nAdmin will deliver soon.")
    return jsonify({
        "ok": True,
        "status": "delivered" if mode == "auto" else "pending",
        "invoice": order.get("invoice", ""),
        "items": delivered,
        "total": total,
        "discount": disc,
        "currency": db.currency,
    })


# ── Invite & Earn (Referral) & Leaderboard ───────────────────────────────────

@store_api.route("/referral")
def referral_info():
    db.reload()
    features = _store_features()
    if not features["referral_enabled"]:
        return jsonify({"ok": False, "error": "Referral section is disabled by admin."}), 403
    bot_uname = str(db.setting("bot_username") or "").lstrip("@")
    comm_pct = features["referral_commission"]
    tg = _get_tg_user()
    if not tg:
        tg_link = f"https://t.me/{bot_uname}?start=ref_0" if bot_uname else ""
        return jsonify({
            "ok": True,
            "guest": True,
            "data": {
                "ref_code": "",
                "ref_count": 0,
                "ref_earnings": 0.0,
                "commission_pct": comm_pct,
                "expiry_days": 30,
                "currency": db.currency,
                "bot_username": bot_uname,
                "tg_link": tg_link,
                "invited": [],
            },
        })
    uid = int(tg.get("id", 0))
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404
    code = str(rec.get("ref_code") or uid)
    tg_link = f"https://t.me/{bot_uname}?start=ref_{code}" if bot_uname else ""
    invited = []
    for u in (db.data.get("users") or {}).values():
        if not isinstance(u, dict):
            continue
        if int(u.get("ref_by") or 0) == uid:
            raw_nm = u.get("username") or u.get("name") or f"User{u.get('id')}"
            days_left = db.referral_days_left(u)
            is_active = db.referral_commission_eligible(u)
            invited.append({
                "name": _mask_handle(raw_nm, u.get("id") or 0),
                "joined": _fmt_ts(u.get("joined") or 0),
                "orders": int(u.get("total_orders") or 0),
                "days_left": days_left,
                "active": is_active,
            })
    return jsonify({
        "ok": True,
        "data": {
            "ref_code": code,
            "ref_count": int(rec.get("ref_count") or len(invited)),
            "ref_earnings": round(safe_float(rec.get("ref_earnings")), 2),
            "commission_pct": comm_pct,
            "expiry_days": 30,
            "currency": db.currency,
            "bot_username": bot_uname,
            "tg_link": tg_link,
            "invited": invited[:20],
        },
    })


@store_api.route("/leaderboard")
def leaderboard():
    import datetime as _dt
    db.reload()
    tg = _get_tg_user()
    caller_uid = int(tg.get("id", 0)) if tg else 0
    period = str(request.args.get("period") or "weekly").strip().lower()
    if period not in ("weekly", "monthly", "all"):
        period = "weekly"

    now = _dt.datetime.now(_dt.timezone.utc)
    if period == "monthly":
        c_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if now.month == 12:
            c_end = c_start.replace(year=now.year + 1, month=1)
        else:
            c_end = c_start.replace(month=now.month + 1)
    else:
        # Weekly: Monday 00:00 UTC -> next Monday 00:00 UTC
        c_start = (now - _dt.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        c_end = c_start + _dt.timedelta(days=7)

    start_ts = c_start.timestamp()
    end_ts = c_end.timestamp()
    now_ts = now.timestamp()
    rem_sec = max(0, int(end_ts - now_ts))
    rem_days = rem_sec // 86400
    rem_hours = (rem_sec % 86400) // 3600
    time_left = f"{rem_days}d {rem_hours}h left"
    span = max(1.0, end_ts - start_ts)
    cycle_pct = max(1, min(100, int(round(((now_ts - start_ts) / span) * 100))))

    users_map = {str(k): u for k, u in (db.data.get("users") or {}).items() if isinstance(u, dict) and not u.get("blocked")}
    agg = {}
    for o in (db.data.get("orders") or []):
        if not isinstance(o, dict):
            continue
        if str(o.get("status") or "").lower() == "rejected":
            continue
        uid = int(o.get("user_id") or 0)
        if uid <= 0 or str(uid) not in users_map:
            continue
        ots = safe_float(o.get("time") or 0)
        if period != "all" and ots < start_ts:
            continue
        rec = agg.setdefault(uid, {"spent": 0.0, "orders": 0})
        rec["spent"] += safe_float(o.get("total"))
        rec["orders"] += 1

    ranked_rows = []
    for uid, st in agg.items():
        if st["orders"] <= 0 and st["spent"] <= 0:
            continue
        u = users_map[str(uid)]
        ranked_rows.append((uid, u, round(st["spent"], 2), int(st["orders"])))

    ranked_rows.sort(key=lambda r: (r[2], r[3]), reverse=True)
    board = []
    my_rank = None
    my_spent = round(agg.get(caller_uid, {}).get("spent", 0.0), 2) if caller_uid else 0.0
    my_orders = int(agg.get(caller_uid, {}).get("orders", 0)) if caller_uid else 0

    for idx, (uid, u, spent, orders_cnt) in enumerate(ranked_rows, 1):
        is_me = (uid == caller_uid and caller_uid > 0)
        if is_me:
            my_rank = idx
        if idx <= 15:
            raw_name = str(u.get("username") or u.get("name") or f"User{uid}").strip()
            clean_tag = raw_name.lstrip("@").strip()
            if not clean_tag:
                clean_tag = f"User{uid}"
            prefix = clean_tag[:5] if len(clean_tag) >= 5 else clean_tag
            disp_name = raw_name if is_me else f"@{prefix}****"
            photo = str(u.get("photo_url") or "").strip() or (f"/store/api/avatar/{uid}" if uid > 0 else "")
            board.append({
                "rank": idx,
                "uid": uid,
                "name": disp_name,
                "photo_url": photo,
                "is_premium": db.is_premium_record(u),
                "is_me": is_me,
                "total_spent": spent,
                "total_orders": orders_cnt,
                "gems": int(u.get("gems") or 0),
            })

    return jsonify({
        "ok": True,
        "period": period,
        "time_left": time_left,
        "cycle_pct": cycle_pct,
        "start_ts": start_ts,
        "end_ts": end_ts,
        "now_ts": now_ts,
        "data": board,
        "my_rank": my_rank,
        "my_spent": my_spent,
        "my_orders": my_orders,
        "currency": db.currency,
    })

# ── Storefront Enhancements: Reviews, Notify Me, Receipt & Cart Checkout ──

def _effective_unit_price(product: dict, qty: int) -> float:
    base = max(0.0, safe_float(product.get("price"), 0.0))
    sale = safe_float(product.get("sale_price"), 0.0)
    sale_until = safe_float(product.get("sale_until"), 0.0)
    now_ts = time.time()
    unit = sale if (0 < sale < base and (sale_until <= 0 or now_ts <= sale_until)) else base
    bulk_min = int(product.get("bulk_min_qty") or 0)
    bulk_pct = max(0.0, min(90.0, safe_float(product.get("bulk_discount_pct"), 0.0)))
    if bulk_min > 0 and qty >= bulk_min and bulk_pct > 0:
        unit = unit * (1.0 - bulk_pct / 100.0)
    return round(unit, 2)


@store_api.route("/products/<int:pid>/reviews", methods=["GET"])
def product_reviews_get(pid):
    db.reload()
    all_rev = db.data.get("product_reviews") or {}
    items = all_rev.get(str(pid)) if isinstance(all_rev, dict) else []
    if not isinstance(items, list):
        items = []
    ratings = [int(r.get("rating") or 0) for r in items if isinstance(r, dict) and 1 <= int(r.get("rating") or 0) <= 5]
    avg = round(sum(ratings) / len(ratings), 2) if ratings else 0.0
    return jsonify({
        "ok": True,
        "product_id": pid,
        "avg_rating": avg,
        "count": len(ratings),
        "data": list(reversed(items[-30:])),
    })


@store_api.route("/products/<int:pid>/reviews", methods=["POST"])
def product_reviews_post(pid):
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Please connect your account first"}), 401
    uid = int(tg.get("id", 0))
    body = request.get_json(force=True, silent=True) or {}
    try:
        rating = int(body.get("rating") or 0)
    except (TypeError, ValueError):
        rating = 0
    if rating < 1 or rating > 5:
        return jsonify({"ok": False, "error": "Rating must be 1 to 5"}), 400
    comment = str(body.get("comment") or "").strip()[:400]
    db.reload()
    # Verified buyer check: user must have a delivered order for this product
    bought = any(
        isinstance(o, dict)
        and int(o.get("user_id") or 0) == uid
        and int(o.get("product_id") or 0) == pid
        and str(o.get("status") or "").lower() == "delivered"
        for o in (db.data.get("orders") or [])
    )
    if not bought:
        return jsonify({"ok": False, "error": "Only verified buyers can review this product"}), 403
    all_rev = db.data.setdefault("product_reviews", {})
    if not isinstance(all_rev, dict):
        all_rev = {}
        db.data["product_reviews"] = all_rev
    items = all_rev.setdefault(str(pid), [])
    if not isinstance(items, list):
        items = []
        all_rev[str(pid)] = items
    # Update existing review from same buyer instead of duplicating
    items = [r for r in items if int(r.get("user_id") or 0) != uid]
    raw_name = str(tg.get("first_name") or tg.get("username") or f"Buyer{uid}").strip()
    masked = (raw_name[:2] + "***") if len(raw_name) > 2 else "Buyer"
    entry = {
        "user_id": uid,
        "author": masked,
        "rating": rating,
        "comment": comment,
        "verified": True,
        "ts": time.time(),
    }
    items.append(entry)
    all_rev[str(pid)] = items[-100:]
    try:
        db._sync_save()
    except Exception:
        pass
    return jsonify({"ok": True, "review": entry})


@store_api.route("/products/<int:pid>/notify", methods=["POST"])
def product_notify_me(pid):
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Please connect your account first"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    product = db.product(pid)
    if not product:
        return jsonify({"ok": False, "error": "Product not found"}), 404
    subs = db.data.setdefault("stock_notify", {})
    if not isinstance(subs, dict):
        subs = {}
        db.data["stock_notify"] = subs
    arr = subs.setdefault(str(pid), [])
    if not isinstance(arr, list):
        arr = []
        subs[str(pid)] = arr
    if uid not in arr:
        arr.append(uid)
        subs[str(pid)] = arr[-500:]
        try:
            db._sync_save()
        except Exception:
            pass
    return jsonify({"ok": True, "message": "We will notify you when this product is back in stock."})


@store_api.route("/orders/<order_id>/receipt", methods=["GET"])
def order_receipt(order_id):
    tg = _get_tg_user()
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    db.reload()
    order = next((o for o in (db.data.get("orders") or [])
                  if str(o.get("id")) == str(order_id) and int(o.get("user_id") or 0) == uid), None)
    if not order:
        return jsonify({"ok": False, "error": "Order not found"}), 404
    return jsonify({
        "ok": True,
        "receipt": {
            "shop": str(db.settings.get("shop_name") or "AutoStore"),
            "order_id": order.get("id"),
            "invoice": order.get("invoice", ""),
            "product": order.get("name", ""),
            "qty": int(order.get("qty") or 1),
            "total": round(safe_float(order.get("total")), 2),
            "currency": db.currency,
            "status": order.get("status", ""),
            "time": _fmt_ts(order.get("time", 0)),
            "items_count": len(order.get("delivered") or []),
            "items": list(order.get("delivered") or []),
        },
    })


@store_api.route("/cart/checkout", methods=["POST"])
def cart_checkout():
    tg = _get_tg_user(require_verified=True)
    if not tg:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    uid = int(tg.get("id", 0))
    blk = _blocked_api_error(uid)
    if blk:
        return blk
    body = request.get_json(force=True, silent=True) or {}
    raw_items = body.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify({"ok": False, "error": "Cart is empty"}), 400
    if len(raw_items) > 20:
        return jsonify({"ok": False, "error": "Max 20 products per checkout"}), 400

    # Aggregate quantities per product strictly server-side
    merged = {}
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("product_id") or 0)
            qty = max(1, min(100, int(row.get("qty") or 1)))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Invalid cart item"}), 400
        if pid <= 0:
            continue
        merged[pid] = merged.get(pid, 0) + qty
    if not merged:
        return jsonify({"ok": False, "error": "No valid items in cart"}), 400

    db.reload()
    rec = _ensure_user(tg)
    if not rec:
        return jsonify({"ok": False, "error": "User not found"}), 404

    plan = []
    grand_total = 0.0
    for pid, qty in merged.items():
        product = db.product(pid)
        if not product or not product.get("on", True):
            return jsonify({"ok": False, "error": f"Product #{pid} is unavailable"}), 404
        unit = _effective_unit_price(product, qty)
        line_total = round(unit * qty, 2)
        grand_total = round(grand_total + line_total, 2)
        plan.append((pid, product, qty, line_total, product.get("delivery_mode", "auto")))

    balance = safe_float(rec.get("balance", 0))
    if balance < grand_total:
        return jsonify({
            "ok": False,
            "error": "Insufficient balance",
            "balance": round(balance, 2),
            "required": grand_total,
        }), 400

    import asyncio

    async def _exec_cart():
        reserved = []
        try:
            for pid, product, qty, line_total, mode in plan:
                if mode == "auto":
                    picked = await db.reserve_auto_items(pid, qty)
                    if not picked and product.get("kind") != "tmail":
                        raise RuntimeError(f"{product.get('name', 'Product')} is out of stock")
                    reserved.append((pid, product, qty, line_total, mode, list(picked) if picked else []))
                else:
                    reserved.append((pid, product, qty, line_total, mode, []))
            if not await db.subtract_balance(uid, grand_total):
                raise RuntimeError("Insufficient balance")
        except Exception as exc:
            for pid, _, _, _, mode, picked in reserved:
                if mode == "auto" and picked:
                    await db.release_auto_items(pid, picked)
            return [], str(exc)

        created = []
        for pid, product, qty, line_total, mode, picked in reserved:
            order = await db.create_order(uid, pid, qty)
            if mode == "auto":
                order["delivered"] = picked
                await db.set_order_status(order["id"], "delivered")
            created.append((order, product, qty, line_total, mode, picked))
        return created, None

    try:
        loop = asyncio.new_event_loop()
        created, err = loop.run_until_complete(_exec_cart())
        loop.close()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    if err:
        return jsonify({"ok": False, "error": err}), 400

    rec["total_orders"] = int(rec.get("total_orders", 0)) + len(created)
    rec["total_spent"] = round(safe_float(rec.get("total_spent")) + grand_total, 2)
    rec["gems"] = int(rec.get("gems") or 0) + max(1, int(round(grand_total)))
    try:
        db._sync_save()
    except Exception:
        pass

    out_orders = []
    for order, product, qty, line_total, mode, picked in created:
        if mode == "auto" and picked:
            _deliver_to_bot_chat(uid, order, product, qty, line_total, picked, wholesale=False)
        elif mode != "auto":
            _notify_admin(f"🛒 *Manual Cart Order*\n👤 `{uid}`\n📦 {product.get('name','')} x{qty}\n💵 {money(line_total)} {db.currency}")
        out_orders.append({
            "id": order.get("id"),
            "invoice": order.get("invoice", ""),
            "product": product.get("name", ""),
            "qty": qty,
            "total": line_total,
            "status": "delivered" if mode == "auto" else "pending",
            "items": picked if mode == "auto" else [],
        })

    return jsonify({
        "ok": True,
        "total": grand_total,
        "currency": db.currency,
        "orders": out_orders,
    })

@store_api.route("/cart/coupon", methods=["POST"])
def cart_check_coupon():
    body = request.get_json(force=True, silent=True) or {}
    code = str(body.get("code") or "").strip().upper()
    if not code:
        return jsonify({"ok": False, "error": "Enter a coupon code"}), 400
    db.reload()
    promo = db.promo_code(code)
    if not promo:
        return jsonify({"ok": False, "error": "Invalid or expired coupon code"}), 404
    disc_pct = max(0.0, min(100.0, safe_float(promo.get("discount_pct") or promo.get("discount") or promo.get("percent") or 0.0)))
    return jsonify({
        "ok": True,
        "code": code,
        "discount_pct": disc_pct,
        "discount_percent": disc_pct,
        "message": f"Coupon applied: {disc_pct}% discount",
    })
