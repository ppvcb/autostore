# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore — bKash PGW (Payment Gateway) API Wrapper
=========================================================
  Official bKash merchant API for auto payment.
  Docs: https://developer.bkash.com/docs/pgw

  Flow:
    1. grant_token()      → access token
    2. create_payment()   → paymentID + bkashURL
    3. User opens bkashURL → pays with bKash PIN
    4. bKash redirects to callback URL with paymentID + status
    5. execute_payment()  → verify + get trxID + amount
    6. Auto-approve deposit in bot

  Credentials (from developer.bkash.com):
    - app_key
    - app_secret
    - username
    - password

  Sandbox:  https://tokenized.sandbox.bka.sh/v1.2.0-beta
  Production: https://tokenized.pay.bka.sh/v1.2.0-beta
=========================================================
"""

from __future__ import annotations
import base64
import json
import urllib.request
import urllib.error

# ---------------------------------------------------------------
#  Endpoints
# ---------------------------------------------------------------
SANDBOX_BASE   = "https://tokenized.sandbox.bka.sh/v1.2.0-beta"
PRODUCTION_BASE = "https://tokenized.pay.bka.sh/v1.2.0-beta"


def _base_url() -> str:
    """Pick sandbox or production from settings."""
    try:
        from storage import db
        cfg = (db.setting("bkash_pgw") or {})
        return SANDBOX_BASE if cfg.get("sandbox", True) else PRODUCTION_BASE
    except Exception:
        return SANDBOX_BASE


def _credentials() -> dict:
    """Read PGW credentials from database settings."""
    from storage import db
    cfg = db.setting("bkash_pgw") or {}
    return {
        "app_key":    cfg.get("app_key", ""),
        "app_secret": cfg.get("app_secret", ""),
        "username":   cfg.get("username", ""),
        "password":   cfg.get("password", ""),
    }


def is_pgw_enabled() -> bool:
    """True if PGW credentials are configured and enabled."""
    try:
        from storage import db
        cfg = db.setting("bkash_pgw") or {}
        return bool(cfg.get("enabled") and cfg.get("app_key")
                    and cfg.get("app_secret") and cfg.get("username"))
    except Exception:
        return False


# ---------------------------------------------------------------
#  HTTP helper
# ---------------------------------------------------------------
def _post(url: str, headers: dict, body: dict | None = None, timeout: int = 15) -> dict:
    data = json.dumps(body).encode("utf-8") if body else b"{}"
    req = urllib.request.Request(
        url, data=data,
        headers={**headers, "Content-Type": "application/json",
                 "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            return json.loads(err_body)
        except Exception:
            return {"statusCode": str(exc.code), "statusMessage": err_body[:500]}
    except Exception as exc:
        return {"statusCode": "error", "statusMessage": str(exc)}


# ---------------------------------------------------------------
#  Token
# ---------------------------------------------------------------
def grant_token() -> dict:
    """Get an access token from bKash.

    Returns {"token": "...", "expires_in": 3600, ...} or {"error": "..."}.
    """
    cred = _credentials()
    if not cred["app_key"] or not cred["app_secret"]:
        return {"error": "PGW credentials not configured"}

    base = _base_url()
    auth = base64.b64encode(
        f"{cred['username']}:{cred['password']}".encode()
    ).decode()

    url = f"{base}/tokenized/checkout/token/grant"
    headers = {
        "Authorization": auth,
        "username": cred["username"],
        "X-APP-Key": cred["app_key"],
    }
    resp = _post(url, headers)

    if resp.get("idToken"):
        return {
            "token": resp["idToken"],
            "expires_in": resp.get("expiresIn", 3600),
            "status": "ok",
        }
    return {"error": resp.get("statusMessage", "Token grant failed")}


def _auth_headers(token: str) -> dict:
    cred = _credentials()
    return {
        "Authorization": token,
        "X-APP-Key": cred["app_key"],
    }


# ---------------------------------------------------------------
#  Create Payment
# ---------------------------------------------------------------
def create_payment(amount: float, merchant_assoc: str,
                   callback_url: str, currency: str = "BDT") -> dict:
    """Create a bKash payment session.

    Args:
        amount:          Payment amount (e.g. 500.00)
        merchant_assoc:  Internal reference (deposit ID or user_id:amount)
        callback_url:    Your HTTPS URL bKash will redirect to after payment
        currency:        "BDT"

    Returns {"paymentID": "...", "bkashURL": "...", "status": "ok"}
         or {"error": "..."}
    """
    tok = grant_token()
    if tok.get("error"):
        return tok

    base = _base_url()
    url = f"{base}/tokenized/checkout/create"

    body = {
        "mode": "0011",                # checkout mode
        "payerReference": merchant_assoc,
        "callbackURL": callback_url,
        "amount": str(amount),
        "currency": currency,
        "merchantInvoiceNumber": merchant_assoc,
        "intent": "sale",
    }

    resp = _post(url, _auth_headers(tok["token"]), body)

    if resp.get("paymentID") and resp.get("bkashURL"):
        return {
            "paymentID":  resp["paymentID"],
            "bkashURL":   resp["bkashURL"],
            "status":     "ok",
        }
    return {"error": resp.get("statusMessage", "Payment creation failed"),
            "raw": resp}


# ---------------------------------------------------------------
#  Execute Payment  (after user pays, bKash redirects back)
# ---------------------------------------------------------------
def execute_payment(payment_id: str) -> dict:
    """Verify and capture a completed payment.

    Returns:
        {"status": "ok", "trxID": "...", "amount": 500.0,
         "merchantInvoiceNumber": "..."}
        or {"status": "failed", "error": "..."}
    """
    tok = grant_token()
    if tok.get("error"):
        return {"status": "failed", "error": tok["error"]}

    base = _base_url()
    url = f"{base}/tokenized/checkout/execute"
    body = {"paymentID": payment_id}

    resp = _post(url, _auth_headers(tok["token"]), body)

    if resp.get("transactionStatus") == "Completed":
        try:
            amount = float(resp.get("amount", 0))
        except (TypeError, ValueError):
            amount = 0
        return {
            "status": "ok",
            "trxID": resp.get("trxID", ""),
            "amount": amount,
            "merchantInvoiceNumber": resp.get("merchantInvoiceNumber", ""),
            "payerReference": resp.get("payerReference", ""),
        }
    return {
        "status": "failed",
        "error": resp.get("statusMessage", "Execution failed"),
        "transactionStatus": resp.get("transactionStatus", "Unknown"),
        "raw": resp,
    }


# ---------------------------------------------------------------
#  Query Payment Status
# ---------------------------------------------------------------
def query_payment(payment_id: str) -> dict:
    """Check the status of a payment (for polling or reconciliation)."""
    tok = grant_token()
    if tok.get("error"):
        return {"status": "failed", "error": tok["error"]}

    base = _base_url()
    url = f"{base}/tokenized/checkout/payment/status"
    body = {"paymentID": payment_id}

    resp = _post(url, _auth_headers(tok["token"]), body)
    return resp
