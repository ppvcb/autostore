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

import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


# ---------------------------------------------------------------
#  Proxy parsing
# ---------------------------------------------------------------

_PROXY_SCHEMES = ("http", "https", "socks4", "socks4a", "socks5", "socks5h")


def _valid_port(text) -> bool:
    try:
        n = int(str(text).strip())
    except (TypeError, ValueError):
        return False
    return 1 <= n <= 65535


def _strip_host_port(host_part: str, port_part: str) -> tuple[str, str] | None:
    h = str(host_part or "").strip().strip("[]")
    p = str(port_part or "").strip()
    if _is_host(h) and _is_port(p):
        return h, p
    return None


def _split_hostport_str(text: str) -> tuple[str, str] | None:
    s = str(text or "").strip()
    if not s:
        return None
    if s.startswith("["):
        m = re.fullmatch(r"\[([0-9A-Fa-f:]+)\]:(\d{1,5})", s)
        if m and _is_host(m.group(1)) and _is_port(m.group(2)):
            return m.group(1), m.group(2)
        return None
    if s.count(":") == 1:
        h, p = s.split(":", 1)
        return _strip_host_port(h, p)
    return None


def _fmt_host_for_url(host: str) -> str:
    h = str(host or "").strip().strip("[]")
    return f"[{h}]" if ":" in h else h


def normalize_proxy(line: str) -> str | None:
    """এক লাইন → স্ট্যান্ডার্ড প্রক্সি URL (নাহলে None)।"""
    s = (line or "").strip().strip('"').strip("'").rstrip(",").strip()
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
            port = p.port or (443 if scheme == "https" else (80 if scheme == "http" else 1080))
        except ValueError:
            return None
        user = urllib.parse.unquote(p.username or "")
        pw = urllib.parse.unquote(p.password or "")
        auth = ""
        if user:
            auth = (urllib.parse.quote(user, safe="") + ":"
                    + urllib.parse.quote(pw, safe="") + "@")
        return "%s://%s%s:%d" % (scheme, auth, _fmt_host_for_url(p.hostname), port)
    parsed = parse_proxy(s)
    if not parsed:
        return None
    auth = ""
    if parsed.get("user"):
        auth = (urllib.parse.quote(parsed["user"], safe="") + ":"
                + urllib.parse.quote(parsed.get("pass") or "", safe="") + "@")
    return "%s://%s%s:%d" % (
        parsed["scheme"],
        auth,
        _fmt_host_for_url(parsed["host"]),
        int(parsed["port"]),
    )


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

_PARSE_SCHEMES = ("http", "https", "socks5", "socks5h", "socks4", "socks4a")
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9\-\._]*[A-Za-z0-9])?")


def _is_ip_literal(s: str) -> bool:
    s_clean = str(s or "").strip().strip("[]")
    if not s_clean:
        return False
    try:
        ipaddress.ip_address(s_clean)
        return True
    except ValueError:
        return False


def _is_real_ip_or_domain(s: str) -> bool:
    s_clean = str(s or "").strip().strip("[]")
    if _is_ip_literal(s_clean):
        return True
    return "." in s_clean and _HOST_RE.fullmatch(s_clean) is not None


def _is_host(s: str) -> bool:
    """True when s looks like a hostname or IP (IPv4, IPv6, or domain)."""
    s_clean = str(s or "").strip().strip("[]")
    if not s_clean:
        return False
    if _is_ip_literal(s_clean):
        return True
    return _HOST_RE.fullmatch(s_clean) is not None


def _is_port(s: str) -> bool:
    try:
        return 1 <= int(str(s).strip()) <= 65535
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

    # Strip any leading/trailing non-ASCII characters (flag emojis, BOM, quotes, commas)
    cleaned = re.sub(r'^[^\x00-\x7F\[]+', '', raw).strip()
    cleaned = re.sub(r'[^\x00-\x7F\]]+$', '', cleaned).strip()
    cleaned = cleaned.strip('"').strip("'").rstrip(",").strip()
    if not cleaned:
        return None

    scheme = "http"
    body = cleaned

    # ── 1. Strip explicit scheme prefix ──────────────────────────────
    if "://" in body:
        head, body = body.split("://", 1)
        head_l = head.lower().strip()
        if head_l in _PARSE_SCHEMES:
            scheme = head_l
    elif re.match(r"^(socks5h?|socks4a?|https?):", body, re.I):
        head, body = body.split(":", 1)
        scheme = head.lower().strip()
        if scheme not in _PARSE_SCHEMES:
            scheme = "http"

    body = body.strip().strip("/").strip()
    user = pwd = ""

    # Handle bracketed IPv6 prefix before general splitting if no '@'
    # e.g. [2001:4860:4860::8888]:8080 or [2001:...]:8080:user:pass
    if "@" not in body and body.startswith("["):
        m_v6 = re.fullmatch(r"(\[[0-9A-Fa-f:]+\]:\d{1,5})(?:[:;](.+))?", body)
        if m_v6:
            body = m_v6.group(1)
            extra = m_v6.group(2)
            if extra:
                if ":" in extra:
                    user, pwd = extra.split(":", 1)
                elif ";" in extra:
                    user, pwd = extra.split(";", 1)
                else:
                    user = extra

    # Support whitespace-delimited formats when no ':' exists (e.g. "1.2.3.4 8080 [user pass]")
    if "@" not in body and ":" not in body:
        if ";" in body:
            body = body.replace(";", ":")
        else:
            ws_parts = body.split()
            if len(ws_parts) == 2 and _is_host(ws_parts[0]) and _is_port(ws_parts[1]):
                body = f"{ws_parts[0]}:{ws_parts[1]}"
            elif len(ws_parts) == 4 and _is_host(ws_parts[0]) and _is_port(ws_parts[1]):
                body = f"{ws_parts[0]}:{ws_parts[1]}"
                user, pwd = ws_parts[2], ws_parts[3]

    # Normalize semicolon-delimited proxy lines without '@' (e.g. host:port;user;pass)
    if "@" not in body and ";" in body:
        body = body.replace(";", ":")

    # ── 2. @-separated credentials ───────────────────────────────────
    if "@" in body:
        left, right = body.rsplit("@", 1)
        hp_right = _split_hostport_str(right)
        hp_left = _split_hostport_str(left)

        if hp_right is not None:
            # user:pass@host:port (including [ipv6]:port)
            body = right.strip()
            if ":" in left:
                user, pwd = left.split(":", 1)
            else:
                user = left
        elif hp_left is not None:
            # host:port@user:pass (including [ipv6]:port)
            body = left.strip()
            if ":" in right:
                user, pwd = right.split(":", 1)
            else:
                user = right
        else:
            # Fall back: treat right as host:port
            body = right.strip()
            if ":" in left:
                user, pwd = left.split(":", 1)
            else:
                user = left

    # ── 3. No @-separator — detect format from colon count ───────────
    elif ":" in body and not body.startswith("["):
        parts = body.split(":")

        if len(parts) == 2:
            pass  # host:port parsed below

        elif len(parts) == 3:
            if _is_host(parts[0]) and _is_port(parts[1]):
                user = parts[2]
                body = ":".join(parts[:2])
            else:
                user, pwd = parts[0], parts[1]
                body = parts[2]

        elif len(parts) == 4:
            p0_host = _is_host(parts[0])
            p1_port = _is_port(parts[1])
            p2_host = _is_host(parts[2])
            p3_port = _is_port(parts[3])
            p0_real = _is_real_ip_or_domain(parts[0])
            p2_real = _is_real_ip_or_domain(parts[2])

            if p0_host and p1_port and not (p2_host and p3_port):
                user, pwd = parts[2], parts[3]
                body = ":".join(parts[:2])
            elif p2_host and p3_port and not (p0_host and p1_port):
                user, pwd = parts[0], parts[1]
                body = ":".join(parts[2:4])
            elif p0_real and p1_port and not p2_real:
                user, pwd = parts[2], parts[3]
                body = ":".join(parts[:2])
            elif p2_real and p3_port and not p0_real:
                user, pwd = parts[0], parts[1]
                body = ":".join(parts[2:4])
            elif p0_host and p1_port:
                user, pwd = parts[2], parts[3]
                body = ":".join(parts[:2])
            elif p2_host and p3_port:
                user, pwd = parts[0], parts[1]
                body = ":".join(parts[2:4])
            else:
                body = ":".join(parts[:2])
                user, pwd = parts[2], parts[3]

        elif len(parts) >= 5:
            # Check for unbracketed IPv6? Only when not user:pass:host:port
            if _is_port(parts[-1]) and _is_real_ip_or_domain(parts[-2]):
                host_part = ":".join(parts[-2:])
                cred_part = ":".join(parts[:-2])
                cred_parts = cred_part.split(":", 1)
                user = cred_parts[0]
                pwd = cred_parts[1] if len(cred_parts) > 1 else ""
                body = host_part
            elif _is_real_ip_or_domain(parts[0]) and _is_port(parts[1]):
                user = parts[2]
                pwd = ":".join(parts[3:])
                body = ":".join(parts[:2])
            elif _is_port(parts[-1]) and _is_host(parts[-2]):
                host_part = ":".join(parts[-2:])
                cred_part = ":".join(parts[:-2])
                cred_parts = cred_part.split(":", 1)
                user = cred_parts[0]
                pwd = cred_parts[1] if len(cred_parts) > 1 else ""
                body = host_part
            elif _is_host(parts[0]) and _is_port(parts[1]):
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
    if not _is_host(host):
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
    def _try_once(proxy_url: str, to: float) -> None:
        try:
            import requests as _req
            r = _req.get(
                TEST_URL,
                proxies={"http": proxy_url, "https": proxy_url},
                timeout=(min(to, 4.5), to),
                headers={"User-Agent": "AutoStoreProxyCheck/1.0"},
            )
            if r.status_code == 407:
                raise RuntimeError("HTTP 407 Proxy Authentication Required")
            if r.status_code >= 500:
                raise RuntimeError(f"HTTP {r.status_code}")
            return
        except ImportError:
            pass
        handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        opener = urllib.request.build_opener(handler)
        req = urllib.request.Request(TEST_URL, headers={"User-Agent": "AutoStoreProxyCheck/1.0"})
        opener.open(req, timeout=to).read(64)

    if url.lower().startswith("https://"):
        connect_url = "http://" + url.split("://", 1)[1]
        try:
            _try_once(connect_url, timeout)
            return
        except Exception as exc:
            if "407" in str(exc):
                raise
            _try_once(url, min(timeout, 5.0))
            return
    _try_once(url, timeout)


def _check_socks_proxy(url: str, timeout: float) -> None:
    try:
        import socks      # PySocks
    except ImportError as exc:
        raise RuntimeError(
            "PySocks ইনস্টল নেই — terminal-এ চালান: "
            "pip install PySocks") from exc
    p = urllib.parse.urlsplit(url)
    scheme = (p.scheme or "socks5").lower()
    is_socks4 = scheme in ("socks4", "socks4a")
    ptype = socks.SOCKS4 if is_socks4 else socks.SOCKS5
    user = urllib.parse.unquote(p.username or "") or None
    pw = urllib.parse.unquote(p.password or "") or None
    target_host = "api.telegram.org"
    target_port = 443
    connect_target = target_host
    rdns = True
    if scheme == "socks4":
        try:
            connect_target = socket.gethostbyname(target_host)
            rdns = False
        except OSError:
            rdns = True
    sock = socks.socksocket()
    sock.set_proxy(ptype, p.hostname, p.port or 1080,
                   rdns=rdns, username=user, password=pw)
    sock.settimeout(timeout)
    try:
        sock.connect((connect_target, target_port))
        ctx = ssl.create_default_context()
        tls = ctx.wrap_socket(sock, server_hostname=target_host)
        try:
            tls.sendall((f"GET / HTTP/1.1\r\nHost: {target_host}\r\n"
                         "User-Agent: AutoStoreProxyCheck/1.0\r\n"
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
