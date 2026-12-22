# -*- coding: utf-8 -*-
"""
web/security_kit.py — Pure-stdlib security utilities for Auto Store SaaS.

Covers:
  - RFC 6238 TOTP 2FA (secret generation, verification, otpauth URI)
  - Tenant-scoped active session registry + epoch revocation ("Logout All")
  - Backward-compatible webhook replay protection (optional timestamp + nonce)
  - Formula-safe CSV export builder
  - Safe custom-domain DNS verification (blocks private/loopback IPs)
  - Scoped security event logging
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import ipaddress
import re
import secrets
import socket
import struct
import threading
import time
from urllib.parse import quote

# ---------------------------------------------------------------
#  TOTP 2FA (RFC 6238, SHA-1, 6 digits, 30s step)
# ---------------------------------------------------------------
def generate_totp_secret() -> str:
    """Return a 160-bit Base32 TOTP secret (no padding)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _normalize_b32(secret: str) -> bytes:
    cleaned = re.sub(r"[^A-Z2-7]", "", str(secret or "").upper())
    if not cleaned:
        return b""
    pad = "=" * ((8 - len(cleaned) % 8) % 8)
    return base64.b32decode(cleaned + pad, casefold=True)


def totp_code(secret: str, for_time: float | None = None, step: int = 30, digits: int = 6) -> str:
    key = _normalize_b32(secret)
    if not key:
        return ""
    counter = int((time.time() if for_time is None else for_time) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def verify_totp(secret: str, submitted: str, window: int = 1, step: int = 30) -> bool:
    code = re.sub(r"\D", "", str(submitted or ""))
    if len(code) != 6 or not secret:
        return False
    now = time.time()
    for delta in range(-window, window + 1):
        expected = totp_code(secret, for_time=now + (delta * step), step=step)
        if expected and hmac.compare_digest(code, expected):
            return True
    return False


def otpauth_uri(secret: str, account: str, issuer: str = "AutoStore") -> str:
    label = f"{issuer}:{account}"
    return (
        f"otpauth://totp/{quote(label)}?secret={quote(secret)}"
        f"&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"
    )


def hash_backup_code(code: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", str(code or "").upper())
    return hashlib.sha256(f"autostore-2fa:{clean}".encode("utf-8")).hexdigest()


def generate_backup_codes(count: int = 6) -> list[str]:
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(4).upper()
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


# ---------------------------------------------------------------
#  Active Session Registry & Epoch Revocation
# ---------------------------------------------------------------
_SESS_LOCK = threading.Lock()
_ACTIVE_SESSIONS: dict[str, dict[str, dict]] = {}  # {scope: {sid: meta}}
_MAX_SESSIONS_PER_SCOPE = 50


def _scope_key(tid: str | None = None) -> str:
    return str(tid).strip() if tid else "root"


def get_session_epoch(tid: str | None = None) -> int:
    try:
        from storage import db
        db.reload()
        return int(db.settings.get("security_session_epoch") or 1)
    except Exception:
        return 1


def register_session(scope_tid: str | None, sid: str, role: str, ip: str, user_agent: str) -> int:
    scope = _scope_key(scope_tid)
    epoch = get_session_epoch(scope_tid)
    now = time.time()
    entry = {
        "sid": sid,
        "role": role,
        "ip": str(ip or "")[:64],
        "ua": str(user_agent or "")[:180],
        "epoch": epoch,
        "created_at": now,
        "last_seen": now,
    }
    with _SESS_LOCK:
        bucket = _ACTIVE_SESSIONS.setdefault(scope, {})
        bucket[sid] = entry
        if len(bucket) > _MAX_SESSIONS_PER_SCOPE:
            oldest = sorted(bucket.items(), key=lambda kv: kv[1].get("last_seen", 0))
            for k, _ in oldest[:-_MAX_SESSIONS_PER_SCOPE]:
                bucket.pop(k, None)
    return epoch


def touch_session(scope_tid: str | None, sid: str, ip: str = "", ua: str = "") -> None:
    if not sid:
        return
    scope = _scope_key(scope_tid)
    with _SESS_LOCK:
        bucket = _ACTIVE_SESSIONS.get(scope)
        if bucket and sid in bucket:
            bucket[sid]["last_seen"] = time.time()
            if ip:
                bucket[sid]["ip"] = str(ip)[:64]
            if ua:
                bucket[sid]["ua"] = str(ua)[:180]


def is_session_epoch_valid(scope_tid: str | None, sess_epoch: int | None) -> bool:
    if sess_epoch is None:
        # Backward compatibility for sessions issued before epoch tracking existed;
        # once an admin clicks "Logout All", epoch advances to >= 2 and invalidates them.
        return get_session_epoch(scope_tid) <= 1
    return int(sess_epoch) == get_session_epoch(scope_tid)


def list_sessions(scope_tid: str | None, current_sid: str = "") -> list[dict]:
    scope = _scope_key(scope_tid)
    epoch = get_session_epoch(scope_tid)
    now = time.time()
    out = []
    with _SESS_LOCK:
        bucket = _ACTIVE_SESSIONS.get(scope, {})
        for sid, info in list(bucket.items()):
            # Drop stale sessions (> 7 days) or invalidated epochs
            if info.get("epoch", 1) != epoch or (now - float(info.get("last_seen") or 0)) > 7 * 86400:
                bucket.pop(sid, None)
                continue
            out.append({
                "id": sid[:8],
                "role": info.get("role", ""),
                "ip": info.get("ip", ""),
                "ua": info.get("ua", ""),
                "created_at": info.get("created_at", 0),
                "last_seen": info.get("last_seen", 0),
                "current": bool(current_sid and sid == current_sid),
            })
    out.sort(key=lambda r: (not r["current"], -float(r["last_seen"] or 0)))
    return out


def revoke_all_sessions(scope_tid: str | None) -> int:
    """Bump epoch in active scope DB and clear active registry."""
    scope = _scope_key(scope_tid)
    new_epoch = 2
    try:
        from storage import db
        db.reload()
        cur = int(db.settings.get("security_session_epoch") or 1)
        new_epoch = cur + 1
        db.settings["security_session_epoch"] = new_epoch
        db._sync_save()
    except Exception:
        pass
    with _SESS_LOCK:
        _ACTIVE_SESSIONS.pop(scope, None)
    return new_epoch


# ---------------------------------------------------------------
#  Webhook Replay Protection (optional timestamp + nonce)
# ---------------------------------------------------------------
_REPLAY_LOCK = threading.Lock()
_SEEN_NONCES: dict[str, float] = {}
_REPLAY_WINDOW_S = 300.0


def check_replay_guard(scope: str, ts_raw: str | float | None, nonce_raw: str | None) -> tuple[bool, str]:
    """Validate optional X-Timestamp & X-Nonce headers to stop replay attacks.

    Backward compatible: if neither header/field is provided, returns (True, "").
    """
    ts_str = str(ts_raw or "").strip()
    nonce = str(nonce_raw or "").strip()
    if not ts_str and not nonce:
        return True, ""

    now = time.time()
    if ts_str:
        try:
            ts_val = float(ts_str)
            if ts_val > 1e12:  # milliseconds -> seconds
                ts_val /= 1000.0
        except (TypeError, ValueError):
            return False, "invalid timestamp"
        if abs(now - ts_val) > _REPLAY_WINDOW_S:
            return False, "stale timestamp (possible replay)"

    if nonce:
        if len(nonce) > 128:
            return False, "invalid nonce"
        key = f"{scope}:{nonce}"
        with _REPLAY_LOCK:
            # Prune expired nonces periodically
            if len(_SEEN_NONCES) > 1000:
                cutoff = now - (_REPLAY_WINDOW_S * 2)
                for k in [k for k, v in _SEEN_NONCES.items() if v < cutoff]:
                    _SEEN_NONCES.pop(k, None)
            if key in _SEEN_NONCES and (now - _SEEN_NONCES[key]) < _REPLAY_WINDOW_S:
                return False, "duplicate nonce (replay blocked)"
            _SEEN_NONCES[key] = now

    return True, ""


# ---------------------------------------------------------------
#  Scoped Security Event Log
# ---------------------------------------------------------------
def record_security_event(event: str, detail: str = "", ip: str = "", actor: str = "") -> None:
    try:
        from storage import db
        db.reload()
        logs = db.data.setdefault("security_log", [])
        if not isinstance(logs, list):
            logs = []
            db.data["security_log"] = logs
        logs.append({
            "ts": time.time(),
            "event": str(event or "")[:64],
            "detail": str(detail or "")[:240],
            "ip": str(ip or "")[:64],
            "actor": str(actor or "")[:64],
        })
        if len(logs) > 200:
            db.data["security_log"] = logs[-200:]
        db._sync_save()
    except Exception:
        pass


# ---------------------------------------------------------------
#  Formula-safe CSV Export Builder
# ---------------------------------------------------------------
def safe_csv_cell(val) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def build_csv(headers: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([safe_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([safe_csv_cell(c) for c in row])
    return buf.getvalue()


# ---------------------------------------------------------------
#  Safe Custom-Domain DNS Check
# ---------------------------------------------------------------
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def check_custom_domain_dns(raw_domain: str) -> dict:
    host = str(raw_domain or "").strip().lower()
    host = re.sub(r"^https?://", "", host).split("/", 1)[0].split(":", 1)[0]
    if not host:
        return {"ok": False, "domain": "", "resolved": False, "error": "No custom domain configured"}
    if not _DOMAIN_RE.match(host) or host in ("localhost",):
        return {"ok": False, "domain": host, "resolved": False, "error": "Invalid domain name format"}
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        ips = sorted({info[4][0] for info in infos if info and info[4]})
        public_ips = []
        blocked_local = False
        for ip_s in ips:
            try:
                ip_obj = ipaddress.ip_address(ip_s)
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                    blocked_local = True
                else:
                    public_ips.append(ip_s)
            except ValueError:
                pass
        if blocked_local and not public_ips:
            return {
                "ok": False,
                "domain": host,
                "resolved": True,
                "ips": [],
                "error": "Domain resolves to a private/local address",
            }
        return {
            "ok": bool(public_ips),
            "domain": host,
            "resolved": bool(public_ips),
            "ips": public_ips[:6],
            "note": "DNS active" if public_ips else "No public IP records found",
        }
    except socket.gaierror:
        return {"ok": False, "domain": host, "resolved": False, "ips": [], "error": "DNS lookup failed — check A/CNAME record"}
    except Exception as exc:
        return {"ok": False, "domain": host, "resolved": False, "ips": [], "error": str(exc)[:120]}


# ---------------------------------------------------------------
#  Authenticated Secret Encryption (Pure Stdlib)
# ---------------------------------------------------------------
def _derive_enc_key(salt: bytes) -> bytes:
    import os as _os
    master = _os.environ.get("FLASK_SECRET_KEY") or _os.environ.get("SUPER_ADMIN_TOKEN") or "autostore-secure-vault-key"
    return hashlib.pbkdf2_hmac("sha256", master.encode("utf-8"), salt, 10000, dklen=32)


def encrypt_secret(plain_text: str) -> str:
    if not plain_text:
        return ""
    if str(plain_text).startswith("enc:"):
        return plain_text
    salt = secrets.token_bytes(16)
    key = _derive_enc_key(salt)
    raw = str(plain_text).encode("utf-8")
    keystream = bytearray()
    counter = 0
    while len(keystream) < len(raw):
        block = hmac.new(key, salt + struct.pack(">I", counter), hashlib.sha256).digest()
        keystream.extend(block)
        counter += 1
    ciphertext = bytes(a ^ b for a, b in zip(raw, keystream[:len(raw)]))
    tag = hmac.new(key, salt + ciphertext, hashlib.sha256).digest()[:16]
    blob = salt + tag + ciphertext
    return "enc:" + base64.urlsafe_b64encode(blob).decode("ascii")


def decrypt_secret(cipher_text: str) -> str:
    if not cipher_text:
        return ""
    if not str(cipher_text).startswith("enc:"):
        return str(cipher_text)
    try:
        blob = base64.urlsafe_b64decode(str(cipher_text)[4:].encode("ascii"))
        if len(blob) < 32:
            return ""
        salt = blob[:16]
        tag = blob[16:32]
        ciphertext = blob[32:]
        key = _derive_enc_key(salt)
        expected_tag = hmac.new(key, salt + ciphertext, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expected_tag):
            return ""
        keystream = bytearray()
        counter = 0
        while len(keystream) < len(ciphertext):
            block = hmac.new(key, salt + struct.pack(">I", counter), hashlib.sha256).digest()
            keystream.extend(block)
            counter += 1
        raw = bytes(a ^ b for a, b in zip(ciphertext, keystream[:len(ciphertext)]))
        return raw.decode("utf-8")
    except Exception:
        return ""

