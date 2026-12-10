# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore — Trusted Mail (temp-mail API client)
=========================================================
Admin-এর নিজের mail site-এর API-র সাথে যুক্ত হয় (টেম্প মেইল সার্ভিস)।

Admin Panel → Settings → Trusted Mail ট্যাবে শুধু:
    • Base URL   (যেমন: http://earnfast.cyou/api)
    • API Key
    • Domain     (site থেকে auto-load হয়, admin select করে)

Endpoints (API doc অনুযায়ী):
    GET  {base}/domains/{apiKey}/{type}            → available domains
    POST {base}/emails/{apiKey}                    → create random mailbox
    POST {base}/emails/{apiKey}/{email}/{user}/{domain} → rebind domain
    POST {base}/emails/{apiKey}/{email}            → delete mailbox
    GET  {base}/messages/{apiKey}/{email}          → inbox list  (site-এ
                                                      enable করতে হবে)
    GET  {base}/messages/{apiKey}/message/{msgId}  → single message

এই মডিউল সব response-কে normalize করে:
    {"ok": True, ...data}  বা  {"ok": False, "error": "…"}
মেইল সাইটের Messages endpoint বন্ধ থাকলে বট ব্যবহারকারীকে
পরিষ্কার বার্তা দেখায় — crash করে না।
=========================================================
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import string
import urllib.error
import urllib.request
from urllib.parse import quote

import storage

DEFAULT_TIMEOUT = 15
MAX_MAILBOX_PER_ORDER = 20          # এক অর্ডারে সর্বোচ্চ কয়টি mailbox হবে

_CODE_PATTERNS = [
    # "Your code is 123456" / "OTP: 4821" / "verification code: 903482"
    re.compile(r"(?:code|otp|pin|password|verification)\D{0,20}([0-9]{4,8})",
               re.IGNORECASE),
    re.compile(r"(?:code|otp|pin|password|verification)\D{0,20}([A-Za-z0-9]{4,10})",
               re.IGNORECASE),
    # standalone numeric code — পরে fallback
    re.compile(r"\b([0-9]{6})\b"),
    re.compile(r"\b([0-9]{4,5})\b"),
]


class TrustedMailError(Exception):
    """Hard failure — the caller should refund / inform the user."""


# ---------------------------------------------------------------
#  Config
# ---------------------------------------------------------------
def _cfg() -> dict:
    """Read the admin's Trusted Mail settings. Base URL always clean."""
    base = str(storage.db.setting("trusted_mail_api_url") or "").strip().rstrip("/")
    key  = str(storage.db.setting("trusted_mail_api_key") or "").strip()
    domain = str(storage.db.setting("trusted_mail_domain") or "").strip()
    return {"base": base, "key": key, "domain": domain}


def configured() -> bool:
    cfg = _cfg()
    return bool(cfg["base"] and cfg["key"])


def _error(message: str, *, status: int = 0) -> dict:
    out = {"ok": False, "error": message}
    if status:
        out["status"] = status
    return out


# ---------------------------------------------------------------
#  HTTP layer
# ---------------------------------------------------------------
def _http(method: str, url: str, payload: dict | None = None,
          timeout: int = DEFAULT_TIMEOUT) -> dict:
    """One API call. Returns the normalised envelope or ok=False."""
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            http_status = int(resp.status or 0)
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        if exc.code == 404:
            return _error("mail-site API: endpoint পাওয়া যায়নি (404) — "
                          "Messages API site-এ enable আছে কি না দেখুন", status=404)
        return _error(f"mail-site API HTTP {exc.code}", status=exc.code)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return _error(f"mail-site API-তে পৌঁছানো যাচ্ছে না: {exc}")

    try:
        body = json.loads(raw)
    except ValueError:
        return _error("mail-site API থেকে JSON আসেনি", status=http_status or 200)

    if isinstance(body, dict):
        ok = bool(body.get("status", body.get("ok", True)))
        data = body.get("data", body.get("result", body))
        if not ok:
            return _error(str(body.get("message") or body.get("error")
                              or "mail-site API refused"),
                          status=http_status or 200)
        return {"ok": True, "data": data, "status": http_status or 200}
    if isinstance(body, list):
        return {"ok": True, "data": body, "status": http_status or 200}
    return {"ok": True, "data": body, "status": http_status or 200}


# ---------------------------------------------------------------
#  Endpoint helpers (sync — call from async via *_a wrappers)
# ---------------------------------------------------------------
def domains(domain_type: str = "all", base: str = "", key: str = "") -> dict:
    """List every domain the mail site can hand out.

    ``base``/``key`` may be passed explicitly (web admin probes values
    that were not saved yet); otherwise the saved settings are used.
    """
    cfg = _cfg()
    base = str(base or cfg["base"] or "").strip().rstrip("/")
    key = str(key or cfg["key"] or "").strip()
    if not base or not key:
        return _error("Settings-এ Base URL এবং API Key দাও")
    out = _http("GET", f"{base}/domains/{quote(key)}/{quote(domain_type)}")
    if not out.get("ok"):
        return out
    data = out.get("data") or {}
    rows = data.get("domains") if isinstance(data, dict) else data
    clean = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("domain"):
            clean.append({"domain": str(row["domain"]),
                          "type": str(row.get("type", "Free"))})
        elif isinstance(row, str):
            clean.append({"domain": row, "type": "Free"})
    return {"ok": True, "domains": clean}


def _random_username(length: int = 10) -> str:
    return "".join(random.choice(string.ascii_lowercase + string.digits)
                   for _ in range(length))


def create_email(username: str = "", domain: str = "") -> dict:
    """Create a fresh temp mailbox (and rebind to the chosen domain).

    API-এ domain সরাসরি create করা যায় না — তাই create → update করে
    admin-নির্বাচিত domain-এ বসে যায়।
    """
    cfg = _cfg()
    if not cfg["base"] or not cfg["key"]:
        return _error("Settings-এ Base URL এবং API Key দাও")
    domain = domain or cfg["domain"]

    out = _http("POST", f"{cfg['base']}/emails/{quote(cfg['key'])}")
    if not out.get("ok"):
        return out
    data = out.get("data") or {}
    email = str(data.get("email") or "").strip()
    if not email:
        return _error("mail-site API email পাঠায়নি")
    token = str(data.get("email_token") or "")

    if domain:
        username = username or _random_username()
        cfg_domain = str(data.get("domain") or "").strip()
        if cfg_domain.lower() != domain.lower():
            upd = _http(
                "POST",
                f"{cfg['base']}/emails/{quote(cfg['key'])}/{quote(email)}"
                f"/{quote(username)}/{quote(domain)}",
            )
            if upd.get("ok"):
                new_email = str((upd.get("data") or {}).get("email") or "").strip()
                if new_email:
                    email = new_email
            # update ব্যর্থ হলেদেও original address কাজ করে — চুপচাপ এগোও

    return {"ok": True, "email": email, "domain":
            (email.rsplit("@", 1)[-1] if "@" in email else domain), "token": token}


def delete_email(email: str) -> dict:
    cfg = _cfg()
    if not cfg["base"] or not cfg["key"]:
        return _error("Settings-এ Base URL এবং API Key দাও")
    return _http("POST",
                 f"{cfg['base']}/emails/{quote(cfg['key'])}/{quote(email)}")


def _first(texts: list) -> str:
    for value in texts:
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(int(value)) if isinstance(value, float) \
                and value.is_integer() else str(value)
    return ""


def _normalize_message(row: dict) -> dict:
    """Forwarder/HTML/API-ভেদে ফিল্ড নাম ভিন্ন হতে পারে — সব সামলায়।"""
    if not isinstance(row, dict):
        return {"id": "", "from": "", "subject": "", "body": str(row),
                "date": ""}
    body = _first([row.get(k) for k in
                   ("body", "text", "content", "message", "html", "snippet")])
    # বেশিরভাগ message list-এ id থাকে; message detail fetch-এর জন্য দরকার
    mid = _first([row.get(k) for k in ("id", "messageId", "message_id", "uid")])
    return {
        "id": mid,
        "from": _first([row.get(k) for k in
                        ("from", "sender", "address", "from_name")]),
        "subject": _first([row.get(k) for k in
                           ("subject", "title", "overview")]),
        "body": body,
        "date": _first([row.get(k) for k in
                        ("date", "time", "received", "received_at")]),
    }


def messages(email: str, limit: int = 10) -> dict:
    """Inbox list — latest first."""
    cfg = _cfg()
    if not cfg["base"] or not cfg["key"]:
        return _error("Settings-এ Base URL এবং API Key দাও")
    out = _http("GET", f"{cfg['base']}/messages/{quote(cfg['key'])}/{quote(email)}")
    if not out.get("ok"):
        return out
    data = out.get("data")
    rows = data.get("messages") if isinstance(data, dict) else data
    if rows is None:
        rows = []
    items = [_normalize_message(r) for r in rows
             if isinstance(r, (dict, str))][:limit]
    return {"ok": True, "messages": items}


def extract_code(text: str) -> str:
    """Best-effort OTP / verification code from an email body."""
    body = str(text or "")
    if not body:
        return ""
    body = body.replace(",", " ").strip()
    # html strips — tag-এর ভেতরে কোড থাকলেও ধরা যায়
    body = re.sub(r"<[^>]+>", " ", body)
    for pattern in _CODE_PATTERNS:
        match = pattern.search(body)
        if match:
            return match.group(1)
    return ""


# ---------------------------------------------------------------
#  Async wrappers (bot runs on asyncio — never block the event loop)
# ---------------------------------------------------------------
async def a_create_email(username: str = "", domain: str = "") -> dict:
    return await asyncio.to_thread(create_email, username, domain)


async def a_delete_email(email: str) -> dict:
    return await asyncio.to_thread(delete_email, email)


async def a_messages(email: str, limit: int = 10) -> dict:
    return await asyncio.to_thread(messages, email, limit)


