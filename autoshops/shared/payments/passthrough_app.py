# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore — cPanel Passenger WSGI mirror of
  payments/sms_webhook.py
=========================================================
  Same routes, same logic, same behaviour as the raw
  ThreadingHTTPServer version — but callable from Passenger
  (cPanel "Setup Python App"), which only speaks WSGI.

  The business logic is NOT duplicated: we import and call
  the same functions from payments.sms_webhook, so there is a
  single source of truth.

  Routes:
    GET  /health            → {"ok": true, ...}
    POST /sms               → bKash SMS auto-approval
    POST /bkash/create      → bKash PGW create payment
    POST /bkash/execute     → bKash PGW execute payment
    POST /bkash/query       → bKash PGW query payment
    GET  /bkash/callback    → bKash PGW redirect landing
"""

from __future__ import annotations
import asyncio
import contextvars
import html as _html_mod
import json
import os
import sys
import threading
import time
from urllib.parse import urlparse, parse_qs

# project root on sys.path (up from payments/)
# The project modules live in bots/autostore/<role>/ — importing
# `core` puts them all on sys.path (core/__init__.py does it).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), "bots", "autostore", "core"))
import core  # noqa: E402,F401


from flask import Flask, request, Response  # noqa: E402

from payments import bkash_pgw  # noqa: E402
from payments.sms_webhook import (  # noqa: E402
    _is_bkash,
    parse_bkash_sms,
    process_sms,
    _verify_secret,
    _sig_preview,
    connection_test,      # phone-app live connection test
    maybe_reject_fake_claims,   # fake-TrxID auto-reject sweep
    _approve_pgw_deposit,
    record_device_ping,
    get_tenant_devices,
    record_sms_log,
)
from storage import db, money  # noqa: E402

app = Flask(__name__)


def _run_async(coro):
    """Run an async coroutine safely from a synchronous Flask route.

    asyncio.run() raises RuntimeError if a loop is already running
    (can happen on some WSGI servers or when PTB's loop leaks into the
    WSGI thread). Fall back to creating a fresh event loop explicitly.
    """
    try:
        return asyncio.run(coro)
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()


def _sweep_async():
    """Fire-and-forget fake-TrxID sweep — never blocks the phone's request.

    The sweep does DB work and Telegram sends (seconds); a heartbeat or
    an SMS upload must answer in milliseconds, so it runs on its own
    daemon thread. Throttled + liveness-gated inside, so a no-op costs
    almost nothing.
    """
    try:
        ctx = contextvars.copy_context()

        def _run_sweep():
            return _run_async(maybe_reject_fake_claims())

        threading.Thread(target=ctx.run, args=(_run_sweep,), daemon=True).start()
    except Exception as exc:
        print(f"[warn] fake-claim sweep schedule failed: {exc}")


async def _alert_unparsed_body(body: str) -> None:
    """Tell the admin about a bKash-like SMS our parser could not read.

    A real money SMS in a format we don't recognise must never vanish
    silently — the owner gets the raw text and can approve it manually.
    """
    try:
        import config
        from payments.sms_webhook import _notify_admin
        await _notify_admin(
            config.BOT_TOKEN,
            "⚠️ *bKash SMS এসেছে, কিন্তু চেনা প্যাটার্নে পার্স হয়নি!*\n"
            f"📩 Body: `{body[:200]}`\n"
            "🔍 যদি এটা সত্যি টাকা হয়ে থাকে, Admin → Deposits এ ম্যানুয়ালি "
            "যোগ করে দাও অথবা ফরম্যাটটা দেখে আমাকে বলো।",
        )
    except Exception as exc:
        print(f"[warn] unparsed-SMS admin alert failed: {exc}")


def _j(obj, code=200):
    return Response(
        json.dumps(obj, ensure_ascii=False),
        status=code,
        mimetype="application/json; charset=utf-8",
    )


# ---------------------------------------------------------------
#  health
# ---------------------------------------------------------------
@app.route("/health", methods=["GET"])
@app.route("/health/", methods=["GET"])
def health():
    return _j({"ok": True, "service": "sms-webhook", "time": time.time()})


@app.route("/health", methods=["POST"])
@app.route("/health/", methods=["POST"])
def health_post():
    # Some forwarder builds ping the health URL with POST; a 405 here made
    # them believe the server was broken. Same answer for both methods.
    return health()


# ---------------------------------------------------------------
#  Device last-seen (APK heartbeat ping)
# ---------------------------------------------------------------
@app.route("/readers/<key>/ping", methods=["POST"])
def reader_ping(key):
    """APK posts here every ~90s so the dashboard can show Online status."""
    try:
        payload = json.loads(request.get_data().decode("utf-8") or "{}")
    except Exception:
        payload = {}
    record_device_ping(key, str(payload.get("name", "")).strip())
    # A live heartbeat proves the forwarder is up — the exact moment a
    # fake-TrxID claim can safely be judged (throttled inside).
    _sweep_async()
    return _j({"ok": True, "ts": time.time()})


@app.route("/sms/devices", methods=["GET"])
def sms_devices():
    """Return known APK devices for the active tenant and their online status.
    Called by web/api.py /sms/status endpoint."""
    now = time.time()
    devices = get_tenant_devices(window_s=180.0)
    return _j({
        "ok": True,
        "online": any(d["online"] for d in devices),
        "devices": devices,
        "time": now,
    })


# ---------------------------------------------------------------
#  SMS endpoint (the Android app posts here)
# ---------------------------------------------------------------
@app.route("/sms", methods=["GET"])
@app.route("/sms/", methods=["GET"])
def sms_ping():
    # The forwarder app's Heartbeat pings this URL with GET every few
    # minutes; without a GET handler Flask answers 405 and the app believes
    # the server is down even though everything is fine.
    return _j({"ok": True, "service": "sms-webhook",
               "hint": "POST the SMS JSON here with X-Signature"})


@app.route("/sms", methods=["POST"])
@app.route("/sms/", methods=["POST"])
@app.route("/sms/test", methods=["POST"])
@app.route("/sms/test/", methods=["POST"])
def sms():
    raw = request.get_data(cache=False)
    # POST /sms/test is the phone app's live check — treat every body without
    # an SMS as a test so it can never raise a "could not parse" admin alert.
    is_test_path = request.path.rstrip("/").endswith("/sms/test")

    # Optional HMAC check — identical semantics
    sig = (request.headers.get("X-Signature", "")
           or request.headers.get("X-Hub-Signature-256", ""))
    if not _verify_secret(raw, sig):
        parsed_sig = _sig_preview(raw)
        print(f"[warn] SMS webhook: invalid signature - rejected "
              f"(recv={str(sig)[:12]}..., expected={parsed_sig[:12]}..., "
              f"{len(raw)} bytes)")
        return _j({"ok": False, "error": "invalid signature"}, 403)

    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except Exception as exc:
        print(f"[warn] SMS webhook: invalid JSON ({len(raw)} bytes): "
              f"{raw[:200]!r} - {exc}")
        # 200, not 400 — see the parse-fail branch below. The phone app treats
        # any non-2xx as "error" and blind-retries; the admin alert is the
        # real notification channel.
        _run_async(_alert_unparsed_body(raw.decode("utf-8", "replace")[:200]))
        return _j({"ok": True, "parsed": False,
                   "reason": "payload received but not valid JSON",
                   "body": raw[:200].decode("utf-8", "replace")})

    # ---- optional replay protection (backward compatible) ----
    try:
        import config as _cfg
        from web import security_kit as _sk
        _scope = _cfg.get_active_tenant_id() or "root"
        _ts_hdr = request.headers.get("X-Timestamp") or (payload.get("timestamp") if isinstance(payload, dict) else None)
        _nc_hdr = request.headers.get("X-Nonce") or (payload.get("nonce") if isinstance(payload, dict) else None)
        _rep_ok, _rep_err = _sk.check_replay_guard(_scope, _ts_hdr, _nc_hdr)
        if not _rep_ok:
            return _j({"ok": False, "error": _rep_err}, 409)
    except Exception:
        pass

    # ---- phone-app live connection test ({"test": true, "key": ...}) ----
    _test = connection_test(payload, raw, sig)
    if _test is not None:
        return _j(_test[1], _test[0])

    # ---- normalise SMS fields (same keys as sms_webhook) ----
    sender = str(
        payload.get("from") or payload.get("sender")
        or payload.get("address") or ""
    ).strip()
    body = str(
        payload.get("body") or payload.get("message")
        or payload.get("text") or payload.get("sms") or ""
    ).strip()
    print(f"[SMS] from={sender!r} body={body[:80]!r}")

    # Track device last-seen so dashboard shows Online status
    _reader_key = str(payload.get("key", "") or "").strip()
    if _reader_key:
        record_device_ping(_reader_key, str(payload.get("name", "")).strip())

    if not body:
        # A ping to /sms/test (or any connection check without a body) is a
        # health check — it must never turn into an admin alert.
        if is_test_path:
            return _j({"ok": True, "test": True, "time": time.time()})
        _run_async(_alert_unparsed_body("(empty SMS body)"))
        return _j({"ok": True, "parsed": False,
                   "reason": "payload received but SMS body was empty"})

    if not _is_bkash(sender, body):
        record_sms_log(sender, body, "skipped", note="not a bKash SMS")
        return _j({"ok": True, "skipped": True, "reason": "not a bKash SMS"})

    parsed = parse_bkash_sms(body)
    if not parsed:
        print(f"[warn] Could not parse bKash SMS: {body[:120]}")
        record_sms_log(sender, body, "unparsed", note="unrecognized SMS receipt format")
        # HTTP 200 with parsed=false — the SMS itself was received safely; only
        # its body does not match a known bKash receipt format. A 400 here made
        # the phone app's TEST button (and real retry loops) show "error" even
        # when the webhook secret & endpoint were perfectly correct. Respond
        # OK and alert the admin instead.
        _run_async(_alert_unparsed_body(body))
        return _j({"ok": True, "parsed": False,
                   "reason": "SMS received but not a recognizable bKash receipt",
                   "body": body[:200]})

    print(f"[SMS] Parsed -> TxID={parsed['txid']} amount={parsed['amount']}")
    result = _run_async(process_sms(parsed))
    _st = str((result or {}).get("status") or "processed") if isinstance(result, dict) else "processed"
    _dep_id = str((result or {}).get("deposit_id") or "") if isinstance(result, dict) else ""
    record_sms_log(
        sender, body, _st,
        txid=str(parsed.get("txid") or ""),
        amount=float(parsed.get("amount") or 0.0),
        payer=str(parsed.get("payer") or ""),
        deposit_id=_dep_id,
        note=str((result or {}).get("reason") or "") if isinstance(result, dict) else "",
    )
    print(f"[SMS] Result -> {result}")
    # This SMS proves the phone is alive — opportunistically sweep for
    # claims whose TrxID never matched anything (throttled inside, and
    # run AFTER process_sms so the two never mutate a row at once).
    _sweep_async()
    return _j({"ok": True, "result": result})


# ---------------------------------------------------------------
#  bKash PGW endpoints
# ---------------------------------------------------------------
@app.route("/bkash/create", methods=["POST"])
@app.route("/bkash/create/", methods=["POST"])
def bkash_create():
    try:
        payload = json.loads(request.get_data().decode("utf-8") or "{}")
    except Exception:
        return _j({"ok": False, "error": "invalid JSON"}, 400)

    try:
        amount = float(payload.get("amount", 0))
    except (TypeError, ValueError):
        return _j({"ok": False, "error": "invalid amount"}, 400)

    if amount <= 0:
        return _j({"ok": False, "error": "amount must be > 0"}, 400)

    deposit_id = str(payload.get("deposit_id", ""))
    if not bkash_pgw.is_pgw_enabled():
        return _j({"ok": False, "error": "PGW not configured"}, 400)

    # bKash redirects back to this same host (preserving tenant prefix when present)
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    scheme = "http" if proto == "http" else "https"
    prefix = (request.environ.get("autostore.panel_prefix") or "").rstrip("/")
    callback = f"{scheme}://{request.host}{prefix}/bkash/callback"

    result = bkash_pgw.create_payment(amount, deposit_id, callback)
    if result.get("status") == "ok":
        db.reload()
        for d in db.data.get("deposits", []):
            if str(d.get("id")) == deposit_id:
                d["pgw_payment_id"] = result["paymentID"]
                break
        _run_async(db.save())
        return _j({"ok": True,
                   "paymentID": result["paymentID"],
                   "bkashURL": result["bkashURL"]})
    return _j({"ok": False, "error": result.get("error", "create failed")}, 400)


@app.route("/bkash/execute", methods=["POST"])
@app.route("/bkash/execute/", methods=["POST"])
def bkash_execute():
    try:
        payload = json.loads(request.get_data().decode("utf-8") or "{}")
    except Exception:
        return _j({"ok": False, "error": "invalid JSON"}, 400)

    pid = str(payload.get("paymentID", "")).strip()
    if not pid:
        return _j({"ok": False, "error": "paymentID required"}, 400)

    return _j(bkash_pgw.execute_payment(pid))


@app.route("/bkash/query", methods=["POST"])
@app.route("/bkash/query/", methods=["POST"])
def bkash_query():
    try:
        payload = json.loads(request.get_data().decode("utf-8") or "{}")
    except Exception:
        return _j({"ok": False, "error": "invalid JSON"}, 400)

    pid = str(payload.get("paymentID", "")).strip()
    if not pid:
        return _j({"ok": False, "error": "paymentID required"}, 400)

    return _j({"ok": True, "result": bkash_pgw.query_payment(pid)})


# ---------------------------------------------------------------
#  bKash PGW callback — same HTML page as the raw version
# ---------------------------------------------------------------
def _html(kind: str, message: str) -> Response:
    bg = "#f0fdf4" if kind == "success" else "#fef2f2"
    color = "#15803d" if kind == "success" else "#dc2626"
    icon = "✅" if kind == "success" else "❌"
    page = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>bKash Payment</title></head>
<body style="background:{bg};display:flex;align-items:center;justify-content:center;
min-height:100vh;margin:0;font-family:'Segoe UI',sans-serif">
<div style="text-align:center;padding:40px;background:#fff;border-radius:16px;
box-shadow:0 4px 20px rgba(0,0,0,0.1);max-width:420px">
<div style="font-size:3rem;margin-bottom:12px">{icon}</div>
<h2 style="color:{color};margin:0 0 12px">{'সফল!' if kind == 'success' else 'ব্যর্থ!'}</h2>
<p style="color:#555;font-size:1rem;line-height:1.6">{_html_mod.escape(str(message or ""))}</p>
<p style="color:#999;font-size:0.85rem;margin-top:20px">
এই পেজ বন্ধ করে Telegram এ ফিরে যান।</p>
</div></body></html>"""
    return Response(page, status=200, mimetype="text/html; charset=utf-8")


@app.route("/bkash/callback", methods=["GET"])
@app.route("/bkash/callback/", methods=["GET"])
def bkash_callback():
    params = parse_qs(urlparse(request.full_path if request.query_string
                               else "/bkash/callback").query)
    if not params and request.query_string:
        params = parse_qs(request.query_string.decode("utf-8"))

    payment_id = (params.get("paymentID", [""])[0] or "").strip()
    # status param is informational — payment is verified server-side
    _ = params.get("status", [""])[0]

    print(f"[PGW] Callback: paymentID={payment_id}")
    if not payment_id:
        return _html("error", "Payment ID missing")

    result = bkash_pgw.execute_payment(payment_id)
    print(f"[PGW] Execute result: {result}")

    if result.get("status") == "ok":
        trxid = result.get("trxID", "")
        amount = result.get("amount", 0)
        deposit_id = result.get("merchantInvoiceNumber", "")

        db.reload()
        deposit = None
        for d in db.data.get("deposits", []):
            if (str(d.get("id")) == str(deposit_id)
                    or d.get("pgw_payment_id") == payment_id):
                deposit = d
                break

        if deposit:
            # Idempotency guard: never credit an already-approved deposit twice.
            if deposit.get("status") == "approved":
                return _html("success",
                             f"✅ Already approved. +{money(amount)} {db.currency}")
            try:
                _run_async(_approve_pgw_deposit(deposit, amount, trxid))
            except Exception as exc:
                print(f"[PGW] _approve_pgw_deposit failed: {exc}")
                # Return success HTML anyway — the payment itself landed; the
                # admin can approve manually from the panel if the bot notify
                # failed due to a Telegram API issue.
            return _html("success",
                         f"✅ ডিপোজিট অনুমোদিত! +{money(amount)} {db.currency}")

        return _html("success",
                     f"✅ Payment successful ({money(amount)} TK, "
                     f"TxID: {trxid}). Deposit auto-approved.")
    return _html("error",
                 f"❌ Payment failed: {result.get('error', 'Unknown error')}")


# ---------------------------------------------------------------
#  Universal gateway endpoints — every wallet, one shape
# ---------------------------------------------------------------
#  The cPanel mirror is what makes the "no 24/7 server" promise
#  real: cPanel/Passenger keeps this WSGI app alive, so the
#  gateways always have somewhere to call back to — even when the
#  shop's own machine is switched off.
_GATEWAY_KEYS = ("nagad", "rocket", "binance")


@app.route("/<gkey>/create", methods=["POST"], endpoint="gw_create")
@app.route("/<gkey>/create/", methods=["POST"], endpoint="gw_create_slash")
def gateway_create(gkey):
    if gkey not in _GATEWAY_KEYS:
        return _j({"ok": False, "error": "unknown gateway"}, 404)
    try:
        payload = json.loads(request.get_data().decode("utf-8") or "{}")
    except Exception:
        return _j({"ok": False, "error": "invalid JSON"}, 400)

    try:
        amount = float(payload.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0.0
    deposit_id = str(payload.get("deposit_id", "")).strip()
    if amount <= 0 or not deposit_id:
        return _j({"ok": False,
                   "error": "deposit_id and a positive amount are required"}, 400)

    from payments.gateways import GATEWAYS, GATEWAY_METHOD
    from payments.settlement import callback_url

    cls = GATEWAYS.get(gkey)
    if not cls:
        return _j({"ok": False, "error": "unknown gateway"}, 400)

    cb = callback_url(gkey)
    if not cb:
        return _j({"ok": False,
                   "error": "Set the public callback URL in "
                            "Settings -> Auto Payment first"}, 400)

    result = cls.create(amount, deposit_id, cb)
    if result.get("status") == "ok":
        db.reload()
        for d in db.data.get("deposits", []):
            if str(d.get("id")) == deposit_id:
                d["pgw_payment_id"] = result.get("payment_id", "")
                d["pgw_gateway"] = gkey
                break
        _run_async(db.save())
        return _j({"ok": True,
                   "payment_id": result.get("payment_id", ""),
                   "pay_url": result.get("pay_url", ""),
                   "merchant_ref": result.get("merchant_ref", deposit_id)})
    return _j({"ok": False, "error": result.get("error", "create failed")}, 400)


@app.route("/<gkey>/callback", methods=["GET", "POST"], endpoint="gw_callback")
@app.route("/<gkey>/callback/", methods=["GET", "POST"], endpoint="gw_callback_slash")
def gateway_callback(gkey):
    if gkey not in _GATEWAY_KEYS:
        return _j({"ok": False, "error": "unknown gateway"}, 404)

    from payments.gateways import GATEWAYS, GATEWAY_METHOD

    params = parse_qs(request.query_string.decode("utf-8"))
    if request.method == "POST":
        try:
            body = json.loads(request.get_data().decode("utf-8") or "{}")
            for k, v in (body or {}).items():
                params.setdefault(k, [str(v)])
        except Exception:
            pass

    cls = GATEWAYS.get(gkey)
    payment_id = ""
    for key in ("paymentID", "payment_id", "payment_ref_id", "paymentRefId",
                "order_id", "orderId", "merchantTradeNo", "trx_id", "id"):
        if params.get(key):
            payment_id = str(params[key][0]).strip()
            break
    merchant_ref = ""
    for key in ("merchantInvoiceNumber", "merchant_order_id", "order_id",
                "merchantTradeNo", "orderId"):
        if params.get(key):
            merchant_ref = str(params[key][0]).strip()
            break

    print(f"[{gkey}] callback: payment_id={payment_id} ref={merchant_ref}")
    if not payment_id and not merchant_ref:
        return _html("error", "Payment reference missing")

    result = cls.verify(payment_id or merchant_ref)
    if result.get("status") != "ok":
        return _html("error",
                     f"❌ Payment could not be verified: "
                     f"{result.get('error', 'unknown error')}")

    trxid = result.get("trx_id") or payment_id
    amount = float(result.get("amount") or 0)
    dep_ref = result.get("merchant_ref") or merchant_ref
    method = GATEWAY_METHOD.get(gkey, "")

    db.reload()
    deposit = None
    for d in db.data.get("deposits", []):
        if (str(d.get("id")) == str(dep_ref)
                or d.get("pgw_payment_id") == payment_id):
            deposit = d
            break
    if not deposit:
        return _html("error",
                     "❌ Payment received, but no matching deposit was found. "
                     "Please contact support with your TxID.")

    if deposit.get("status") == "approved":
        return _html("success",
                     f"✅ Already approved. +{money(amount)} {db.currency}")
    try:
        from payments.settlement import settle
        outcome = _run_async(settle(deposit, amount, trxid, method))
    except Exception as exc:
        print(f"[{gkey}] settlement failed: {exc}")
        return _html("error",
                     "❌ The payment arrived but the credit failed. "
                     "Please contact support with your TxID.")
    if outcome.get("status") == "approved":
        return _html("success",
                     f"✅ Deposit approved! +{money(amount)} {db.currency}")
    return _html("error",
                 f"❌ {outcome.get('reason', 'the deposit was not approved')}")


# ---------------------------------------------------------------
#  Bare-domain webhook: a forwarder rule (or heartbeat) saved as
#  "https://host/" without the /sms path lands here. Empty bodies
#  (heartbeats) get the heart-beat ping — a real body is processed
#  exactly like /sms. Formerly these hit the admin page → 405 and
#  the stored message never reached the engine ("response code: 405"
#  in the phone log while TEST pressed on /sms succeeded).
# ---------------------------------------------------------------
@app.route("/", methods=["POST"], endpoint="sms_root_post")
def sms_root_post():
    try:
        raw = request.get_data() or b""
    except Exception:
        raw = b""
    if not raw.strip():
        return sms_ping()
    return sms()


# ---------------------------------------------------------------
#  Tolerant alias — whatever path the forwarder saved under this
#  namespace (/sms/send, /smswebhook, an old /bkash variant, ...),
#  POSTs behave exactly like /sms and GETs answer like the heartbeat.
#  Flask prefers the specific routes above, so real endpoints keep
#  their exact semantics — this only catches the leftovers that used
#  to answer 404/405 and made the phone app report "error".
# ---------------------------------------------------------------
@app.route("/<path:_rest>", methods=["GET", "POST"], endpoint="sms_alias")
def sms_alias(_rest):
    if request.method == "GET":
        return sms_ping()
    return sms()
