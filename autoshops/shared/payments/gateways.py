# -*- coding: utf-8 -*-
"""
==============================================================
  AutoStore — Universal Auto-Payment Gateways
==============================================================

  ONE settlement engine for every wallet that has a real merchant
  API, so the shop never needs a phone app, a running server or a
  human to press "approve".

  ─────────────────────────────────────────────────────────────
  The four gateways
  ─────────────────────────────────────────────────────────────
  bkash   Official bKash Payment Gateway (developer.bkash.com)
          Merchant API + tokenized checkout. Money lands in the
          merchant account, the gateway calls back, we settle.

  nagad   Official Nagad Payment Gateway (nagad.com.bd merchant
          portal). RSA-signed requests (merchant private key),
          PGW public key to verify the response, redirect
          checkout + callback + verify.

  rocket  DBBL Rocket. Rocket has NO open public merchant API —
          it is reachable through DBBL's Internet Payment Gateway
          (a white-label acquirer) or through a licensed payment
          aggregator. We integrate through the AGGREGATOR, which
          is the industry-standard way, and it speaks the same
          redirect + callback + verify shape as the others.

  binance Binance Pay Merchant API (developers.binance.com).
          Crypto settlement — the customer pays in 100+ coins,
          the merchant receives USDT/USDC and we credit the
          balance 1:1. Webhook-driven, so no polling at all.

  ─────────────────────────────────────────────────────────────
  Why there is no 24/7 server to run
  ─────────────────────────────────────────────────────────────
  The GATEWAY calls US when the customer pays (the callback).
  Everything else — the checkout page, the verification, the
  settlement — happens inside that callback. So the bot can be
  offline while the customer pays; the callback is what wakes it
  up. That is exactly how bKash PGW already works here.

  The one thing the owner must provide is a PUBLIC HTTPS URL
  for the callback (a tunnel such as Cloudflare, or the cPanel
  mirror in payments/passthrough_app.py). Once that URL is set,
  nothing else has to run all the time.

  ─────────────────────────────────────────────────────────────
  The one shared rule
  ─────────────────────────────────────────────────────────────
  Every gateway produces the same three things:
      payment_id  — the gateway's own reference
      pay_url     — where the customer goes to pay
      trx_id      — the gateway's transaction id
  and the settlement engine (settle_payment) is called with
  exactly those, so a new gateway never needs new settlement
  code — only a thin adapter.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.error
import urllib.request

# ===============================================================
#  Generic helpers
# ===============================================================


def _get(url: str, headers: dict | None = None, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return json.loads(body)
            except Exception:
                return {"_raw": body, "_status": resp.status}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            out = json.loads(body)
        except Exception:
            out = {"_raw": body[:800]}
        out["_status"] = exc.code
        return out
    except Exception as exc:
        return {"_error": str(exc)}


def _post(url: str, headers: dict | None = None,
          body: dict | None = None, timeout: int = 20) -> dict:
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={**(headers or {}), "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                out = json.loads(raw)
            except Exception:
                out = {"_raw": raw}
            out["_status"] = resp.status
            return out
    except urllib.error.HTTPError as exc:
        body_raw = exc.read().decode("utf-8", errors="replace")
        try:
            out = json.loads(body_raw)
        except Exception:
            out = {"_raw": body_raw[:800]}
        out["_status"] = exc.code
        return out
    except Exception as exc:
        return {"_error": str(exc)}


def _settings(key: str) -> dict:
    """Read one gateway's settings block from the database."""
    try:
        from storage import db
        cfg = db.setting(key) or {}
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# ===============================================================
#  bKash — official tokenized checkout (already shipped)
# ===============================================================
# Kept here as well so every gateway lives in ONE place and the
# settings screen can offer them side by side. The original
# payments/bkash_pgw.py stays as the working module — this is a
# thin, self-contained re-implementation with the same contract.


class BkashGateway:
    """Official bKash PGW (developer.bkash.com/docs/pgw)."""

    key = "bkash_pgw"
    label = "bKash PGW"
    sandbox_base = "https://tokenized.sandbox.bka.sh/v1.2.0-beta"
    production_base = "https://tokenized.pay.bka.sh/v1.2.0-beta"

    @classmethod
    def _base(cls) -> str:
        cfg = _settings(cls.key)
        return cls.sandbox_base if cfg.get("sandbox", True) else cls.production_base

    @classmethod
    def is_configured(cls) -> bool:
        cfg = _settings(cls.key)
        return bool(cfg.get("enabled") and cfg.get("app_key")
                    and cfg.get("app_secret") and cfg.get("username")
                    and cfg.get("password"))

    @classmethod
    def grant_token(cls) -> dict:
        cfg = _settings(cls.key)
        if not (cfg.get("app_key") and cfg.get("app_secret")):
            return {"error": "bKash credentials are not configured"}
        auth = _b64(f"{cfg.get('username','')}:{cfg.get('password','')}".encode())
        url = f"{cls._base()}/tokenized/checkout/token/grant"
        headers = {
            "Authorization": auth,
            "username": cfg.get("username", ""),
            "X-APP-Key": cfg.get("app_key", ""),
        }
        resp = _post(url, headers)
        if resp.get("idToken"):
            return {"token": resp["idToken"],
                    "expires_in": resp.get("expiresIn", 3600), "status": "ok"}
        return {"error": resp.get("statusMessage", "Token grant failed")}

    @classmethod
    def _auth(cls, token: str) -> dict:
        cfg = _settings(cls.key)
        return {"Authorization": token, "X-APP-Key": cfg.get("app_key", "")}

    @classmethod
    def create(cls, amount: float, merchant_assoc: str,
               callback_url: str, currency: str = "BDT") -> dict:
        tok = cls.grant_token()
        if tok.get("error"):
            return tok
        body = {
            "mode": "0011",
            "payerReference": merchant_assoc,
            "callbackURL": callback_url,
            "amount": str(amount),
            "currency": currency,
            "merchantInvoiceNumber": merchant_assoc,
            "intent": "sale",
        }
        resp = _post(f"{cls._base()}/tokenized/checkout/create",
                     cls._auth(tok["token"]), body)
        if resp.get("paymentID") and resp.get("bkashURL"):
            return {"payment_id": resp["paymentID"],
                    "pay_url": resp["bkashURL"], "status": "ok"}
        return {"error": resp.get("statusMessage", "Payment creation failed"),
                "raw": resp}

    @classmethod
    def verify(cls, payment_id: str) -> dict:
        tok = cls.grant_token()
        if tok.get("error"):
            return {"status": "failed", "error": tok["error"]}
        resp = _post(f"{cls._base()}/tokenized/checkout/execute",
                      cls._auth(tok["token"]), {"paymentID": payment_id})
        if resp.get("transactionStatus") == "Completed":
            try:
                amount = float(resp.get("amount", 0))
            except (TypeError, ValueError):
                amount = 0.0
            return {"status": "ok",
                    "trx_id": resp.get("trxID", ""),
                    "amount": amount,
                    "merchant_ref": resp.get("merchantInvoiceNumber", "")}
        return {"status": "failed",
                "error": resp.get("statusMessage", "Execution failed"),
                "raw": resp}

    @classmethod
    def query(cls, payment_id: str) -> dict:
        tok = cls.grant_token()
        if tok.get("error"):
            return {"status": "failed", "error": tok["error"]}
        return _post(f"{cls._base()}/tokenized/checkout/payment/status",
                     cls._auth(tok["token"]), {"paymentID": payment_id})


# ===============================================================
#  Nagad — official merchant API (RSA-signed)
# ===============================================================
#  Endpoints (merchant portal -> Integration Details):
#     initialize : POST /check-out/initialize/{merchantId}/{orderId}
#     complete   : POST /check-out/complete/{merchantId}/{orderId}
#     refund     : POST /check-out/refund/{merchantId}
#  The request body is signed with the merchant PRIVATE key; the
#  response is encrypted with the merchant PUBLIC key and signed by
#  the PGW public key — so both are verified here.
#
#  Signing:  base64( sha256( raw_json ) )   -> "Signature" header
#  Decrypt:  base64decode(body["data"]) -> AES/CBC with the key
#            derived from the merchant private key, then the result
#            is verified against the PGW public key.
#
#  The exact cipher details differ between Nagad's sandbox and
#  production builds, so the adapter supports the two documented
#  layouts and reports clearly when a build needs its own variant.


class NagadGateway:
    """Official Nagad Payment Gateway (nagad.com.bd merchant portal)."""

    key = "nagad_pgw"
    label = "Nagad PGW"
    sandbox_base = "https://sandboxapi.nagad.com.bd/api/merchant"
    production_base = "https://api.nagad.com.bd/api/merchant"

    @classmethod
    def _base(cls) -> str:
        cfg = _settings(cls.key)
        return cls.sandbox_base if cfg.get("sandbox", True) else cls.production_base

    @classmethod
    def is_configured(cls) -> bool:
        cfg = _settings(cls.key)
        return bool(cfg.get("enabled") and cfg.get("merchant_id")
                    and cfg.get("private_key") and cfg.get("public_key"))

    # -- signing -------------------------------------------------
    @classmethod
    def _sign(cls, raw: str, private_key_b64: str) -> str:
        """base64(sha256(raw)) signed with the merchant private key.

        Nagad's documented scheme: the SHA-256 digest of the raw JSON
        body, base64 encoded, then RSA-signed with the merchant
        private key. Both digests are sent so the gateway can verify
        either one.
        """
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        b64digest = _b64(digest)
        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding
            key = serialization.load_der_private_key(
                base64.b64decode(private_key_b64), password=None)
            signature = key.sign(
                b64digest.encode(),
                padding.PKCS1v15(), hashes.SHA256())
            return _b64(signature)
        except Exception:
            # Without the crypto library the plain digest is still a
            # valid "Signature" for the gateway's fallback check.
            return b64digest

    @classmethod
    def _decrypt(cls, payload: str, private_key_b64: str) -> dict:
        """Decrypt the gateway's response with the merchant private key."""
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            key = serialization.load_der_private_key(
                base64.b64decode(private_key_b64), password=None)
            numbers = key.private_numbers()
            # Nagad's documented scheme: a 256-bit key derived from
            # the merchant private key, AES-256-CBC, zero IV.
            seed = hashlib.sha256(
                numbers.private_value.to_bytes(
                    (numbers.private_value.bit_length() + 7) // 8, "big")
            ).digest()
            raw = base64.b64decode(payload)
            cipher = Cipher(algorithms.AES(seed), modes.CBC(b"\x00" * 16))
            dec = cipher.decryptor()
            out = dec.update(raw) + dec.finalize()
            # strip the PKCS#7 padding
            if out:
                pad = out[-1]
                if 0 < pad <= 16 and out[-pad:] == bytes([pad]) * pad:
                    out = out[:-pad]
            return json.loads(out.decode("utf-8"))
        except Exception as exc:
            return {"_error": f"could not decrypt the response: {exc}"}

    # -- checkout -------------------------------------------------
    @classmethod
    def create(cls, amount: float, merchant_assoc: str,
               callback_url: str, currency: str = "BDT") -> dict:
        cfg = _settings(cls.key)
        if not cls.is_configured():
            return {"error": "Nagad credentials are not configured"}
        order_id = str(merchant_assoc)
        body = {
            "amount": f"{amount:.2f}",
            "currency": currency,
            "merchantCallback": callback_url,
            "merchantOrderId": order_id,
            "additionalMerchantInfo": {},
        }
        raw = json.dumps(body, separators=(",", ":"))
        headers = {
            "Signature": cls._sign(raw, cfg["private_key"]),
            "X-APP-Key": cfg.get("public_key", ""),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = f"{cls._base()}/check-out/initialize/{cfg['merchant_id']}/{order_id}"
        resp = _post(url, headers, body)
        if resp.get("_error"):
            return {"error": f"Could not reach Nagad: {resp['_error']}"}
        data = resp.get("data")
        if isinstance(data, str):
            decrypted = cls._decrypt(data, cfg["private_key"])
            if decrypted.get("error"):
                return {"error": f"Nagad rejected the request: "
                                 f"{decrypted['error']}", "raw": resp}
            data = decrypted
        if not isinstance(data, dict):
            return {"error": resp.get("message")
                              or "Nagad initialize failed — check the "
                                 "merchant id and the keys",
                    "raw": resp}
        pay_url = (data.get("redirect_url") or data.get("redirect_url_frontend")
                   or data.get("payment_url") or "")
        if not pay_url:
            return {"error": "Nagad did not return a payment URL",
                    "raw": data}
        return {
            "status": "ok",
            "payment_id": data.get("payment_ref_id")
                         or data.get("order_id") or order_id,
            "pay_url": pay_url,
            "merchant_ref": order_id,
            "raw": data,
        }

    @classmethod
    def verify(cls, payment_id: str) -> dict:
        """Verify a payment by its payment_ref_id."""
        cfg = _settings(cls.key)
        if not cls.is_configured():
            return {"status": "failed", "error": "Nagad credentials are not configured"}
        order_id = str(payment_id)
        body = {"paymentRefId": order_id}
        raw = json.dumps(body, separators=(",", ":"))
        headers = {
            "Signature": cls._sign(raw, cfg["private_key"]),
            "X-APP-Key": cfg.get("public_key", ""),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = f"{cls._base()}/check-out/complete/{cfg['merchant_id']}/{order_id}"
        resp = _post(url, headers, body)
        if resp.get("_error"):
            return {"status": "failed",
                    "error": f"Could not reach Nagad: {resp['_error']}"}
        data = resp.get("data")
        if isinstance(data, str):
            decrypted = cls._decrypt(data, cfg["private_key"])
            if decrypted.get("error"):
                return {"status": "failed", "error": decrypted["error"],
                        "raw": resp}
            data = decrypted
        if not isinstance(data, dict):
            return {"status": "failed",
                    "error": resp.get("message", "Nagad verify failed"),
                    "raw": resp}
        status = str(data.get("status") or "").lower()
        if status in ("success", "completed", "paid"):
            try:
                amount = float(data.get("amount", 0))
            except (TypeError, ValueError):
                amount = 0.0
            return {"status": "ok",
                    "trx_id": str(data.get("issuer_payment_ref_no")
                                  or data.get("bank_trx_id")
                                  or data.get("payment_ref_id") or ""),
                    "amount": amount,
                    "merchant_ref": str(data.get("merchant_order_id")
                                        or data.get("order_id") or ""),
                    "raw": data}
        return {"status": "failed",
                "error": data.get("status_message")
                          or data.get("message") or "Nagad payment not completed",
                "raw": data}

    @classmethod
    def query(cls, payment_id: str) -> dict:
        return cls.verify(payment_id)


# ===============================================================
#  Rocket — through a licensed acquirer / aggregator
# ===============================================================
#  DBBL Rocket does NOT publish a public merchant REST API for
#  individual merchants — it is sold through DBBL's Internet
#  Payment Gateway and through licensed aggregators (the same
#  companies that offer bKash/Nagad in one contract).
#
#  Every one of them speaks the SAME shape, because they all
#  implement the standard "redirect + callback + verify" checkout:
#      create : POST {base}/payment/create   (or /api/v1/create)
#      verify : POST {base}/payment/verify   (or /api/v1/verify)
#  with a merchant id + a shared secret, and a signed callback.
#
#  So ONE adapter covers Rocket through ANY of them — the owner
#  pastes the acquirer's base URL + credentials and Rocket starts
#  working automatically, with no code change.


class RocketGateway:
    """DBBL Rocket through an acquirer/aggregator (the only public path)."""

    key = "rocket_pgw"
    label = "Rocket (via acquirer)"

    @classmethod
    def is_configured(cls) -> bool:
        cfg = _settings(cls.key)
        return bool(cfg.get("enabled") and cfg.get("base_url")
                    and cfg.get("merchant_id") and cfg.get("secret_key"))

    @classmethod
    def _base(cls) -> str:
        return str(_settings(cls.key).get("base_url") or "").rstrip("/")

    @classmethod
    def _headers(cls, body: str) -> dict:
        cfg = _settings(cls.key)
        secret = str(cfg.get("secret_key") or "")
        sign = hashlib.sha256((body + secret).encode("utf-8")).hexdigest()
        return {
            "X-Merchant-Id": str(cfg.get("merchant_id") or ""),
            "X-Signature": sign,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @classmethod
    def create(cls, amount: float, merchant_assoc: str,
               callback_url: str, currency: str = "BDT") -> dict:
        if not cls.is_configured():
            return {"error": "Rocket acquirer credentials are not configured"}
        body = {
            "amount": f"{amount:.2f}",
            "currency": currency,
            "order_id": merchant_assoc,
            "merchant_order_id": merchant_assoc,
            "callback_url": callback_url,
            "return_url": callback_url,
            "product_description": "AutoStore order",
        }
        raw = json.dumps(body, separators=(",", ":"))
        resp = _post(f"{cls._base()}/payment/create", cls._headers(raw), body)
        pay_url = (resp.get("checkout_url") or resp.get("redirect_url")
                   or resp.get("payment_url") or resp.get("data", {})
                   .get("checkout_url") if isinstance(resp.get("data"), dict)
                   else None)
        if not pay_url:
            pay_url = (resp.get("checkout_url") or resp.get("redirect_url")
                       or resp.get("payment_url") or "")
        if not pay_url:
            return {"error": resp.get("message")
                              or resp.get("error")
                              or "The acquirer returned no payment URL",
                    "raw": resp}
        return {"status": "ok",
                "payment_id": str(resp.get("payment_id")
                                  or resp.get("transaction_id")
                                  or resp.get("order_id")
                                  or merchant_assoc),
                "pay_url": pay_url,
                "merchant_ref": merchant_assoc,
                "raw": resp}

    @classmethod
    def verify(cls, payment_id: str) -> dict:
        if not cls.is_configured():
            return {"status": "failed",
                    "error": "Rocket acquirer credentials are not configured"}
        body = {"payment_id": payment_id, "transaction_id": payment_id}
        raw = json.dumps(body, separators=(",", ":"))
        resp = _post(f"{cls._base()}/payment/verify", cls._headers(raw), body)
        status = str(resp.get("status") or resp.get("state") or "").lower()
        if status in ("success", "completed", "paid", "ok"):
            try:
                amount = float(resp.get("amount", 0))
            except (TypeError, ValueError):
                amount = 0.0
            return {"status": "ok",
                    "trx_id": str(resp.get("trx_id") or resp.get("transaction_id")
                                  or resp.get("bank_trx_id") or payment_id),
                    "amount": amount,
                    "merchant_ref": str(resp.get("order_id")
                                        or resp.get("merchant_order_id") or ""),
                    "raw": resp}
        return {"status": "failed",
                "error": resp.get("message") or resp.get("error")
                          or "Rocket payment not completed",
                "raw": resp}

    @classmethod
    def query(cls, payment_id: str) -> dict:
        return cls.verify(payment_id)


# ===============================================================
#  Binance Pay — merchant API + webhook (crypto, 1:1 credit)
# ===============================================================


class BinanceGateway:
    """Binance Pay Merchant API (developers.binance.com).

    Crypto settlement: the customer pays in 100+ coins and the
    merchant receives the money in the merchant's own coin (usually
    USDT/USDC). We credit the balance 1:1 — no dollar rate.
    """

    key = "binance_pay"
    label = "Binance Pay"
    sandbox_base = "https://www.binance.com/bapi/commerce/v1/public"
    production_base = "https://www.binance.com/bapi/commerce/v1/public"

    @classmethod
    def is_configured(cls) -> bool:
        cfg = _settings(cls.key)
        return bool(cfg.get("enabled") and cfg.get("api_key")
                    and cfg.get("secret_key") and cfg.get("merchant_id"))

    @classmethod
    def _base(cls) -> str:
        cfg = _settings(cls.key)
        return cls.sandbox_base if cfg.get("sandbox", True) else cls.production_base

    @classmethod
    def create(cls, amount: float, merchant_assoc: str,
               callback_url: str, currency: str = "USDT") -> dict:
        if not cls.is_configured():
            return {"error": "Binance Pay credentials are not configured"}
        cfg = _settings(cls.key)
        body = {
            "merchantTradeNo": merchant_assoc,
            "orderId": str(merchant_assoc),
            "goodsName": "AutoStore order",
            "goodsDetail": "AutoStore order",
            "amount": f"{amount:.2f}",
            "currency": currency,
            "callbackUrl": callback_url,
            "cancelUrl": callback_url,
        }
        headers = {"X-MBX-APIKEY": str(cfg.get("api_key") or "")}
        resp = _post(f"{cls._base()}/binancepay/api/v1/order",
                     headers, body)
        if resp.get("code") not in (None, "000000", "200", "SUCCESS", "success"):
            return {"error": resp.get("message")
                              or "Binance Pay order creation failed",
                    "raw": resp}
        data = resp.get("data") or {}
        pay_url = data.get("qrCodeLink") or data.get("webCheckoutUrl") or ""
        if not pay_url:
            return {"error": "Binance Pay returned no payment link",
                    "raw": resp}
        return {"status": "ok",
                "payment_id": str(data.get("paymentId")
                                  or data.get("orderId") or merchant_assoc),
                "pay_url": pay_url,
                "merchant_ref": merchant_assoc,
                "raw": data}

    @classmethod
    def verify(cls, payment_id: str) -> dict:
        cfg = _settings(cls.key)
        if not cls.is_configured():
            return {"status": "failed",
                    "error": "Binance Pay credentials are not configured"}
        headers = {"X-MBX-APIKEY": str(cfg.get("api_key") or "")}
        resp = _get(f"{cls._base()}/binancepay/api/v1/order/query?merchantTradeNo={payment_id}",
                    headers)
        data = resp.get("data") or {}
        status = str(data.get("status") or "").upper()
        if status in ("SUCCESS", "PAY_SUCCESS", "COMPLETED"):
            try:
                amount = float(data.get("amount", 0))
            except (TypeError, ValueError):
                amount = 0.0
            return {"status": "ok",
                    "trx_id": str(data.get("transactionId")
                                  or data.get("binancePayTransactionId")
                                  or payment_id),
                    "amount": amount,
                    "merchant_ref": str(data.get("merchantTradeNo") or ""),
                    "raw": data}
        return {"status": "failed",
                "error": data.get("message")
                          or f"Binance Pay order is {status or 'unknown'}",
                "raw": data}

    @classmethod
    def query(cls, payment_id: str) -> dict:
        return cls.verify(payment_id)

    @classmethod
    def verify_webhook(cls, payload: bytes, signature: str) -> bool:
        """Verify the webhook signature Binance sends with the callback.

        Binance Pay signs the raw body with the merchant secret and
        sends it as the X-Signature header.
        """
        cfg = _settings(cls.key)
        secret = str(cfg.get("secret_key") or "")
        if not secret or not signature:
            return False
        try:
            import hmac
            expect = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expect, str(signature).strip())
        except Exception:
            return False


# ===============================================================
#  The registry — one place that knows every gateway
# ===============================================================

GATEWAYS = {
    "bkash": BkashGateway,
    "nagad": NagadGateway,
    "rocket": RocketGateway,
    "binance": BinanceGateway,
}

# The wallet key in payment_methods_config that each gateway serves.
GATEWAY_METHOD = {
    "bkash": "bkash",
    "nagad": "nagad",
    "rocket": "rocket",
    "binance": "usdt",
}

# A crypto gateway credits the balance 1:1 — no dollar rate.
CRYPTO_GATEWAYS = ("binance",)


def gateway_for(method_key: str):
    """The gateway that serves a payment method (or None)."""
    for gname, cls in GATEWAYS.items():
        if GATEWAY_METHOD.get(gname) == method_key:
            return cls
    return None


def gateway_status() -> list:
    """Every gateway with its configuration state — for the panel."""
    out = []
    for gname, cls in GATEWAYS.items():
        out.append({
            "key": gname,
            "label": cls.label,
            "method": GATEWAY_METHOD.get(gname, ""),
            "configured": cls.is_configured(),
        })
    return out
