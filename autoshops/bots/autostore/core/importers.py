# -*- coding: utf-8 -*-
"""
importers.py — Proxy parser & checker (shared helper).

Telegram অ্যাডমিন প্যানেলের 🧿 Proxy Manager এটাই ব্যবহার করে।

Google Sheet / CSV import এই ফাইল থেকে সরিয়ে ফেলা হয়েছে — প্রোডাক্ট
প্যানেলেই যোগ/আপলোড হয়, কোনো বাইরের শিট লিংকের প্রয়োজন নেই।

Proxy ফরম্যাট (এক লাইনে একটি):
  http://host:port | http://user:pass@host:port
  socks5://host:port | socks5://user:pass@host:port
  host:port | host:port:user:pass | user:pass@host:port
  (# দিয়ে শুরু হলে সেই লাইন বাদ যায়)
"""

from __future__ import annotations

import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


# ---------------------------------------------------------------
#  Proxy parsing
# ---------------------------------------------------------------

_PROXY_SCHEMES = ("http", "https", "socks4", "socks5", "socks5h")


def _valid_port(text) -> bool:
    try:
        n = int(str(text).strip())
    except (TypeError, ValueError):
        return False
    return 1 <= n <= 65535


def normalize_proxy(line: str) -> str | None:
    """এক লাইন → স্ট্যান্ডার্ড প্রক্সি URL (নাহলে None)।"""
    s = (line or "").strip().strip('"').strip("'")
    if not s or s.startswith("#"):
        return None
    if s.lower().startswith(("socks", "http")) and "://" in s:
        try:
            p = urllib.parse.urlsplit(s)
        except ValueError:
            return None
        scheme = (p.scheme or "").lower()
        if scheme not in _PROXY_SCHEMES or not p.hostname:
            return None
        try:
            port = p.port or (443 if scheme == "https" else 1080)
        except ValueError:
            return None
        user = urllib.parse.unquote(p.username or "")
        pw = urllib.parse.unquote(p.password or "")
        auth = ""
        if user:
            auth = (urllib.parse.quote(user, safe="") + ":"
                    + urllib.parse.quote(pw, safe="") + "@")
        return "%s://%s%s:%d" % (scheme, auth, p.hostname, port)
    if "@" in s:
        cred, _, hostpart = s.rpartition("@")
        parts = cred.split(":", 1)
        user = parts[0]
        pw = parts[1] if len(parts) > 1 else ""
        hp = hostpart.split(":")
        if len(hp) != 2 or not _valid_port(hp[1]):
            return None
        return "http://%s:%s@%s:%s" % (
            urllib.parse.quote(user, safe=""),
            urllib.parse.quote(pw, safe=""), hp[0], hp[1])
    if "://" not in s:
        parts = s.replace(";", ":").split(":")
        if len(parts) == 2 and _valid_port(parts[1]):
            return "http://%s:%s" % (parts[0].strip(), parts[1])
        if len(parts) == 4 and _valid_port(parts[1]):
            return "http://%s:%s@%s:%s" % (
                urllib.parse.quote(parts[2].strip(), safe=""),
                urllib.parse.quote(parts[3].strip(), safe=""),
                parts[0].strip(), parts[1])
    return None


def parse_proxy_lines(raw: str) -> list:
    """মাল্টি-লাইন টেক্সট → নরমালাইজড প্রক্সি URL লিস্ট (ডুপ্লিকেট বাদ)।"""
    out, seen = [], set()
    for line in (raw or "").splitlines():
        url = normalize_proxy(line)
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


# ---------------------------------------------------------------
#  Single-proxy parser (product delivery)
# ---------------------------------------------------------------
# এটা আগে proxy_checker.py-তে ছিল; ইউজার-সাইডের চেকার মুছে ফেলার পর
# অ্যাডমিন প্যানেলের প্রক্সি প্রোডাক্ট ডেলিভারি এখান থেকেই পড়ে।

_PARSE_SCHEMES = ("http", "https", "socks5", "socks5h", "socks4")
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9\-\._]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\]")


def _is_host(s: str) -> bool:
    """True when s looks like a hostname or IP (not a credential)."""
    s = s.strip()
    if not s:
        return False
    # IPv4
    parts = s.split(".")
    if len(parts) == 4:
        try:
            return all(0 <= int(p) <= 255 for p in parts)
        except ValueError:
            pass
    # Hostname: contains a dot or is pure alphanumeric
    return _HOST_RE.fullmatch(s) is not None


def _is_port(s: str) -> bool:
    try:
        return 1 <= int(s.strip()) <= 65535
    except (ValueError, TypeError):
        return False


def parse_proxy(proxy_str: str):
    """Parse ANY proxy format into a normalised dict.

    Returns ``{"scheme", "host", "port", "user", "pass", "raw"}``
    or ``None`` when the line cannot be understood.

    Supported formats
    -----------------
    host:port
    host:port:user:pass            ← Host:Port:User:Pass
    user:pass:host:port            ← User:Pass:Host:Port  (IPFoxy default)
    user:pass@host:port
    host:port@user:pass
    http://host:port
    http://user:pass@host:port
    socks5://user:pass@host:port
    socks4://host:port
    socks5:host:port               (shorthand)
    """
    raw = str(proxy_str or "").strip()
    if not raw:
        return None

    # Strip any leading/trailing non-ASCII characters (flag emojis, BOM, etc.)
    # e.g. "🇧🇩gate.ipfoxy.io:58688:user:pass" → "gate.ipfoxy.io:58688:user:pass"
    # Keep the raw original for display but parse the cleaned version.
    cleaned = re.sub(r'^[^\x00-\x7F\[]+', '', raw).strip()
    if not cleaned:
        return None
    # Also strip trailing non-ASCII (rare but possible)
    cleaned = re.sub(r'[^\x00-\x7F\]]+$', '', cleaned).strip()
    if not cleaned:
        return None

    scheme = "http"
    body = cleaned  # parse the cleaned string, not the raw one

    # ── 1. Strip explicit scheme prefix ──────────────────────────────
    if "://" in body:
        head, body = body.split("://", 1)
        head_l = head.lower()
        if head_l in _PARSE_SCHEMES:
            scheme = head_l
    elif re.match(r"^(socks5h?|socks4|https?):", body, re.I):
        # shorthand  socks5:host:port  or  socks5:user:pass@host:port
        head, body = body.split(":", 1)
        scheme = head.lower()
        if scheme not in _PARSE_SCHEMES:
            scheme = "http"

    body = body.strip().strip("/").strip()
    user = pwd = ""

    # ── 2. @-separated credentials ───────────────────────────────────
    if "@" in body:
        left, right = body.rsplit("@", 1)
        # Decide which side is host:port
        # right side must be  host:port  (exactly one colon for IPv4/hostname)
        right_parts = right.split(":")
        left_parts = left.split(":")

        if len(right_parts) == 2 and _is_host(right_parts[0]) and _is_port(right_parts[1]):
            # user:pass@host:port
            body = right
            if ":" in left:
                user, pwd = left.split(":", 1)
            else:
                user = left
        elif len(left_parts) == 2 and _is_host(left_parts[0]) and _is_port(left_parts[1]):
            # host:port@user:pass
            body = left
            if ":" in right:
                user, pwd = right.split(":", 1)
            else:
                user = right
        else:
            # Fall back: treat as user:pass@host:port
            body = right
            if ":" in left:
                user, pwd = left.split(":", 1)
            else:
                user = left

    # ── 3. No @-separator — detect format from colon count ───────────
    elif ":" in body:
        parts = body.split(":")

        if len(parts) == 2:
            # host:port  (plain, no auth)
            pass  # host & port parsed below

        elif len(parts) == 3:
            # Ambiguous — could be  host:port:something  or  user:pass:???
            # If parts[0] is a hostname/IP and parts[1] is a port → host:port:user
            if _is_host(parts[0]) and _is_port(parts[1]):
                user = parts[2]
                body = ":".join(parts[:2])
            else:
                # user:pass:host  — unlikely but handle gracefully
                user, pwd = parts[0], parts[1]
                body = parts[2]  # just a bare host — no port, will fail below

        elif len(parts) == 4:
            # Two main variants:
            #   host:port:user:pass   →  parts[0]=host, parts[1]=port(int)
            #   user:pass:host:port   →  parts[3]=port(int), parts[2]=host
            p0_host = _is_host(parts[0])
            p1_port = _is_port(parts[1])
            p2_host = _is_host(parts[2])
            p3_port = _is_port(parts[3])

            if p0_host and p1_port and not p3_port:
                # host:port:user:pass
                user, pwd = parts[2], parts[3]
                body = ":".join(parts[:2])
            elif p2_host and p3_port and not p1_port:
                # user:pass:host:port
                user, pwd = parts[0], parts[1]
                body = ":".join(parts[2:4])
            elif p0_host and p1_port:
                # host:port:user:pass  (both p1 and p3 look like ports — pick by host check)
                user, pwd = parts[2], parts[3]
                body = ":".join(parts[:2])
            elif p2_host and p3_port:
                # user:pass:host:port
                user, pwd = parts[0], parts[1]
                body = ":".join(parts[2:4])
            else:
                # Last resort: treat first two as host:port
                body = ":".join(parts[:2])
                user, pwd = parts[2], parts[3]

        elif len(parts) >= 5:
            # user might contain colons (rare but happens with some providers)
            # Strategy: last two segments = host:port if last is port
            if _is_port(parts[-1]) and _is_host(parts[-2]):
                host_part = ":".join(parts[-2:])
                cred_part = ":".join(parts[:-2])
                cred_parts = cred_part.split(":", 1)
                user = cred_parts[0]
                pwd = cred_parts[1] if len(cred_parts) > 1 else ""
                body = host_part
            elif _is_host(parts[0]) and _is_port(parts[1]):
                # host:port:user:pass:extra
                user = parts[2]
                pwd = ":".join(parts[3:])
                body = ":".join(parts[:2])
            else:
                return None

    # ── 4. Extract host & port from body ─────────────────────────────
    if ":" not in body:
        return None

    host, port_s = body.rsplit(":", 1)
    host = host.strip().strip("[]")
    try:
        port = int(port_s.strip())
    except (TypeError, ValueError):
        return None
    if not host or not (0 < port < 65536):
        return None
    if not _HOST_RE.fullmatch(host):
        return None

    return {
        "scheme": scheme,
        "host":   host,
        "port":   port,
        "user":   user.strip(),
        "pass":   pwd.strip(),
        "raw":    raw,
    }


# ---------------------------------------------------------------
#  Proxy checker
# ---------------------------------------------------------------

TEST_URL = "https://api.telegram.org/"


def _check_http_proxy(url: str, timeout: float) -> None:
    handler = urllib.request.ProxyHandler({"http": url, "https": url})
    opener = urllib.request.build_opener(handler)
    opener.open(TEST_URL, timeout=timeout).read(64)


def _check_socks_proxy(url: str, timeout: float) -> None:
    try:
        import socks      # PySocks
    except ImportError as exc:
        raise RuntimeError(
            "PySocks ইনস্টল নেই — terminal-এ চালান: "
            "pip install PySocks") from exc
    p = urllib.parse.urlsplit(url)
    scheme = (p.scheme or "socks5").lower()
    ptype = socks.SOCKS4 if scheme == "socks4" else socks.SOCKS5
    user = urllib.parse.unquote(p.username or "") or None
    pw = urllib.parse.unquote(p.password or "") or None
    sock = socks.socksocket()
    sock.set_proxy(ptype, p.hostname, p.port or 1080,
                   rdns=True, username=user, password=pw)
    sock.settimeout(timeout)
    try:
        sock.connect((p.hostname, p.port or 1080))
        if scheme == "socks4":
            return          # SOCKS4-এ HTTPS টানেল নিয়ে বিতর্ক আছে — TCP চললেই OK
        ctx = ssl.create_default_context()
        tls = ctx.wrap_socket(sock, server_hostname=p.hostname)
        try:
            tls.sendall(("GET / HTTP/1.1\r\nHost: api.telegram.org\r\n"
                         "Connection: close\r\n\r\n").encode())
            data = tls.recv(128)
            if not data:
                raise RuntimeError("empty response")
        finally:
            tls.close()
    finally:
        try:
            sock.close()
        except OSError:
            pass


def check_proxy(url: str, timeout: float = 8.0) -> dict:
    """একটি প্রক্সি চেক করো → {ok, latency_ms, error}।"""
    t0 = time.time()
    try:
        scheme = (url.split("://", 1)[0] or "http").lower()
        if scheme.startswith("socks"):
            _check_socks_proxy(url, timeout)
        else:
            _check_http_proxy(url, timeout)
        return {"ok": True,
                "latency_ms": int((time.time() - t0) * 1000),
                "error": ""}
    except urllib.error.HTTPError:
        # প্রক্সি টানেল কাজ করেছে — শুধু টেস্ট URL 404 দিয়েছে
        return {"ok": True,
                "latency_ms": int((time.time() - t0) * 1000),
                "error": ""}
    except Exception as exc:
        return {"ok": False, "latency_ms": None,
                "error": "%s: %s" % (type(exc).__name__, str(exc)[:110])}


def proxy_counts(rows: list) -> dict:
    total = len(rows or [])
    alive = sum(1 for r in (rows or []) if r.get("status") == "alive")
    dead = sum(1 for r in (rows or []) if r.get("status") == "dead")
    return {"total": total, "alive": alive, "dead": dead,
            "unchecked": max(total - alive - dead, 0)}
