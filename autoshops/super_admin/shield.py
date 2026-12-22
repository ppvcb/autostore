# -*- coding: utf-8 -*-
"""
super_admin/shield.py — Multi-layer Anti-Clone, Anti-Reverse-Engineering,
Source-Probe Trap, Rate Guard, and Server Fingerprint Protection.
"""
import ipaddress
import json
import re
import time
from collections import defaultdict

from super_admin import store as sstore

_DEFAULT_POLICY = {
    "block_scrapers": True,
    "block_source_probes": True,
    "hide_server_banner": True,
    "anti_inspect": True,
    "anti_copy_select": True,
    "strip_html_comments": True,
    "domain_lock": False,
    "allowed_domains": [],
    "blocked_ips": [],
    "auto_ban_threshold": 6,
    "api_rate_limit_rpm": 180,
}

# Automated site cloners, offline website copiers & vulnerability scanners
_CLONER_UA_SIGS = (
    "httrack",
    "winhttrack",
    "webcopier",
    "sitesucker",
    "offline explorer",
    "teleport pro",
    "teleport ultra",
    "webzip",
    "pageripper",
    "grabweb",
    "blackwidow",
    "emailcollector",
    "webstripper",
    "websucker",
    "scrapy",
    "wget/",
    "libwww-perl",
    "nikto",
    "sqlmap",
    "dirbuster",
    "gobuster",
    "nuclei",
    "acunetix",
    "masscan",
    "zgrab",
)

# Sensitive source, secret, config, backup & repo probe signatures
_SENSITIVE_PATH_PARTS = (
    "/.git",
    "/.svn",
    "/.hg",
    "/.env",
    "/.secrets",
    "/.web_secret",
    "/superadmin.json",
    "/database.json",
    "/package.json",
    "/package-lock.json",
    "/requirements.txt",
    "/server.ts",
    "/web_panel.py",
    "/autoshops/",
    "/wp-login.php",
    "/wp-admin",
    "/xmlrpc.php",
    "/phpinfo",
    "/.ds_store",
    "/config.py",
    "/dockerfile",
    "/railway.toml",
    "/nixpacks.toml",
    "/render.yaml",
    "/procfile",
)

_SENSITIVE_EXTS = (
    ".py",
    ".pyc",
    ".pyo",
    ".ts",
    ".tsx",
    ".map",
    ".bak",
    ".sql",
    ".sqlite",
    ".db",
    ".pem",
    ".key",
    ".log",
)

# In-memory sliding windows (per process)
_STRIKES: dict[str, list[float]] = defaultdict(list)
_RATE_HITS: dict[str, list[float]] = defaultdict(list)

_HTML_COMMENT_RE = re.compile(r"<!--(?!\[if).*?-->", re.DOTALL)


def get_policy() -> dict:
    """Return merged active Anti-Clone Shield configuration."""
    ss = sstore.settings() or {}
    raw = ss.get("shield") if isinstance(ss.get("shield"), dict) else {}
    pol = dict(_DEFAULT_POLICY)
    for k, dv in _DEFAULT_POLICY.items():
        if k in raw:
            if isinstance(dv, bool):
                pol[k] = bool(raw[k])
            elif isinstance(dv, int):
                try:
                    pol[k] = int(raw[k])
                except (TypeError, ValueError):
                    pol[k] = dv
            elif isinstance(dv, list):
                pol[k] = [str(x).strip() for x in (raw[k] or []) if str(x).strip()]
            else:
                pol[k] = raw[k]
    pol["auto_ban_threshold"] = max(2, min(50, int(pol["auto_ban_threshold"])))
    pol["api_rate_limit_rpm"] = max(30, min(2000, int(pol["api_rate_limit_rpm"])))
    return pol


def update_policy(patch: dict) -> dict:
    """Validate and save Anti-Clone Shield policy."""
    ss = sstore.settings()
    cur = get_policy()
    for bkey in (
        "block_scrapers",
        "block_source_probes",
        "hide_server_banner",
        "anti_inspect",
        "anti_copy_select",
        "strip_html_comments",
        "domain_lock",
    ):
        if bkey in patch:
            cur[bkey] = bool(patch[bkey])

    if "allowed_domains" in patch:
        doms = patch["allowed_domains"]
        if isinstance(doms, str):
            doms = [d.strip() for d in re.split(r"[\s,;]+", doms) if d.strip()]
        cleaned = []
        for d in (doms or [])[:30]:
            h = str(d).strip().lower()
            h = re.sub(r"^https?://", "", h).split("/")[0].split(":")[0]
            if h and len(h) <= 120 and h not in cleaned:
                cleaned.append(h)
        cur["allowed_domains"] = cleaned

    if "blocked_ips" in patch:
        ips = patch["blocked_ips"]
        if isinstance(ips, str):
            ips = [x.strip() for x in re.split(r"[\s,;]+", ips) if x.strip()]
        cleaned_ips = []
        for raw_ip in (ips or [])[:200]:
            s = str(raw_ip).strip()
            if s and len(s) <= 64 and s not in cleaned_ips:
                cleaned_ips.append(s)
        cur["blocked_ips"] = cleaned_ips

    if "auto_ban_threshold" in patch:
        try:
            cur["auto_ban_threshold"] = max(2, min(50, int(patch["auto_ban_threshold"])))
        except (TypeError, ValueError):
            pass

    if "api_rate_limit_rpm" in patch:
        try:
            cur["api_rate_limit_rpm"] = max(30, min(2000, int(patch["api_rate_limit_rpm"])))
        except (TypeError, ValueError):
            pass

    ss["shield"] = cur
    sstore.save()
    return cur


def client_ip(req) -> str:
    cf_ip = (req.headers.get("CF-Connecting-IP") or "").strip()
    fwd = (req.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    real_ip = (req.headers.get("X-Real-IP") or "").strip()
    return (cf_ip or fwd or real_ip or req.remote_addr or "127.0.0.1")[:64]


def _is_loopback(ip_str: str) -> bool:
    if ip_str in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        return ipaddress.ip_address(ip_str).is_loopback
    except ValueError:
        return False


def is_ip_blocked(ip_str: str, policy: dict = None) -> bool:
    pol = policy or get_policy()
    return ip_str in (pol.get("blocked_ips") or [])


def ban_ip(ip_str: str, reason: str = "Manual security ban") -> tuple[bool, str]:
    s = str(ip_str or "").strip()[:64]
    if not s:
        return False, "IP address is required"
    if _is_loopback(s):
        return False, "Loopback addresses cannot be banned"
    pol = get_policy()
    blocked = list(pol.get("blocked_ips") or [])
    if s not in blocked:
        blocked.insert(0, s)
        update_policy({"blocked_ips": blocked[:200]})
    sstore.append_threat(s, "ip_banned", "/", reason, action="banned")
    sstore.append_audit("shield.ban_ip", f"Banned IP {s}: {reason}", target=s)
    return True, "IP banned"


def unban_ip(ip_str: str) -> bool:
    s = str(ip_str or "").strip()
    pol = get_policy()
    blocked = [x for x in (pol.get("blocked_ips") or []) if x != s]
    update_policy({"blocked_ips": blocked})
    sstore.append_audit("shield.unban_ip", f"Unbanned IP {s}", target=s)
    return True


def record_strike(ip_str: str, kind: str, path: str, ua: str, policy: dict = None) -> bool:
    """Log threat event and auto-ban repeat offenders (never auto-bans loopback)."""
    pol = policy or get_policy()
    now = time.time()
    sstore.append_threat(ip_str, kind, path, ua, action="blocked")
    if _is_loopback(ip_str):
        return False
    hits = [ts for ts in _STRIKES.get(ip_str, []) if now - ts < 300]
    hits.append(now)
    _STRIKES[ip_str] = hits[-60:]
    if len(hits) >= int(pol.get("auto_ban_threshold") or 6):
        ban_ip(ip_str, f"Auto-banned after {len(hits)} {kind} attempts")
        return True
    return False


def match_cloner_ua(ua: str) -> str:
    low = str(ua or "").lower()
    if not low:
        return ""
    for sig in _CLONER_UA_SIGS:
        if sig in low:
            return sig
    return ""


def match_sensitive_path(path: str) -> str:
    low = str(path or "").lower().split("?", 1)[0]
    if not low:
        return ""
    for part in _SENSITIVE_PATH_PARTS:
        if part in low:
            return part
    # Allow public vendor static JS/CSS/fonts/images cleanly; catch source file probes
    if not low.startswith("/static/") and not low.startswith("/store/static/"):
        for ext in _SENSITIVE_EXTS:
            if low.endswith(ext):
                return ext
    return ""


def check_rate_limit(ip_str: str, policy: dict = None) -> bool:
    """Return True if IP exceeded burst threshold on public/unauthenticated endpoints."""
    pol = policy or get_policy()
    limit = int(pol.get("api_rate_limit_rpm") or 180)
    now = time.time()
    hits = [ts for ts in _RATE_HITS.get(ip_str, []) if now - ts < 60]
    hits.append(now)
    _RATE_HITS[ip_str] = hits
    return len(hits) > limit


def _effective_allowed_domains(policy: dict = None) -> list[str]:
    pol = policy or get_policy()
    out = [str(d).lower().strip() for d in (pol.get("allowed_domains") or []) if str(d).strip()]
    try:
        from super_admin import tenants as _tn
        pub = _tn.normalize_custom_domain((sstore.settings() or {}).get("public_base_url") or "")
        if pub and pub not in out:
            out.append(pub)
        for t in sstore.tenants():
            if not isinstance(t, dict):
                continue
            cd = _tn.normalize_custom_domain(t.get("custom_domain") or "")
            if cd and cd not in out:
                out.append(cd)
    except Exception:
        pass
    return out


def is_host_allowed(raw_host: str, policy: dict = None) -> bool:
    pol = policy or get_policy()
    if not pol.get("domain_lock"):
        return True
    allowed = [d.lower() for d in (pol.get("allowed_domains") or []) if d]
    if not allowed:
        return True
    eff = _effective_allowed_domains(pol)
    host = str(raw_host or "").split(":")[0].strip().lower()
    if not host or host in ("127.0.0.1", "localhost", "::1"):
        return True
    return any(host == d or host.endswith("." + d) for d in eff)


_PRESERVED_HTML_COMMENTS = (
    "<!-- PJAX_CSS_START -->",
    "<!-- PJAX_CSS_END -->",
    "<!-- PJAX_JS_START -->",
    "<!-- PJAX_JS_END -->",
)


def scrub_html_comments(html_text: str) -> str:
    """Strip HTML dev comments outside <script>/<style> blocks while keeping PJAX markers."""
    if not html_text or "<!--" not in html_text:
        return html_text
    # Temporarily shield internal soft-nav boundary markers so client routing stays intact
    placeholders = {}
    out = html_text
    for idx, marker in enumerate(_PRESERVED_HTML_COMMENTS):
        if marker in out:
            token = f"__PJAX_MARK_{idx}__"
            placeholders[token] = marker
            out = out.replace(marker, token)
    # Split cleanly around <script>...</script> so JS strings are untouched
    parts = re.split(r"(<script\b[^>]*>[\s\S]*?</script>)", out, flags=re.IGNORECASE)
    for i in range(0, len(parts), 2):
        parts[i] = _HTML_COMMENT_RE.sub("", parts[i])
    out = "".join(parts)
    for token, marker in placeholders.items():
        out = out.replace(token, marker)
    return out


def build_client_guard_html(policy: dict = None, is_super_session: bool = False) -> str:
    """Return lightweight Anti-Clone / Anti-Inspect DOM shield snippet injected before </body>."""
    pol = policy or get_policy()
    anti_inspect = bool(pol.get("anti_inspect", True)) and not is_super_session
    anti_copy = bool(pol.get("anti_copy_select", True)) and not is_super_session
    domain_lock = bool(pol.get("domain_lock"))
    base_doms = [d for d in (pol.get("allowed_domains") or []) if d]
    allowed_doms = _effective_allowed_domains(pol) if (domain_lock and base_doms) else []

    if not anti_inspect and not anti_copy and not allowed_doms:
        return ""

    cfg_json = json.dumps({
        "inspect": anti_inspect,
        "copy": anti_copy,
        "domains": allowed_doms,
    }, separators=(",", ":"))

    css = ""
    if anti_copy:
        css = (
            "<style data-shield=\"1\">"
            "body{-webkit-touch-callout:none;-webkit-user-select:none;user-select:none;}"
            "input,textarea,select,option,[contenteditable],pre,code,.wt-screen,.ct-screen,.mono-code,.tn-url{"
            "-webkit-user-select:text;user-select:text;-webkit-touch-callout:default;}"
            "img{pointer-events:none;-webkit-user-drag:none;user-drag:none;}"
            "</style>"
        )

    js = (
        "<script data-shield=\"1\">(function(){"
        "var cfg=" + cfg_json + ";"
        "if(cfg.domains&&cfg.domains.length){"
        "var h=(location.hostname||'').toLowerCase();"
        "if(h&&h!=='localhost'&&h!=='127.0.0.1'){"
        "var ok=cfg.domains.some(function(d){return h===d||h.endsWith('.'+d);});"
        "if(!ok){document.documentElement.innerHTML='<body style=\"background:#090604;color:#f87171;font-family:system-ui;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;\"><div><h2>Unauthorized Domain</h2><p>This deployment is protected by Domain Integrity Lock.</p></div></body>';return;}"
        "}}"
        "if(cfg.inspect){"
        "document.addEventListener('contextmenu',function(e){"
        "var t=e.target&&e.target.tagName?e.target.tagName.toUpperCase():'';"
        "if(t==='INPUT'||t==='TEXTAREA')return;"
        "e.preventDefault();},true);"
        "document.addEventListener('dragstart',function(e){e.preventDefault();},true);"
        "document.addEventListener('keydown',function(e){"
        "var k=(e.key||'').toUpperCase();"
        "var ctrl=e.ctrlKey||e.metaKey;"
        "if(k==='F12'){e.preventDefault();return false;}"
        "if(ctrl&&e.shiftKey&&(k==='I'||k==='J'||k==='C'||k==='K')){e.preventDefault();return false;}"
        "if(ctrl&&(k==='U'||k==='S')){e.preventDefault();return false;}"
        "if(e.metaKey&&e.altKey&&(k==='I'||k==='J'||k==='C')){e.preventDefault();return false;}"
        "},true);"
        "}"
        "})();</script>"
    )
    return css + js


def shield_status_summary() -> dict:
    pol = get_policy()
    threats = sstore.threat_log()
    cloner_hits = sum(1 for t in threats if t.get("kind") == "cloner_blocked")
    probe_hits = sum(1 for t in threats if t.get("kind") == "source_probe")
    rate_hits = sum(1 for t in threats if t.get("kind") == "rate_limit")

    guards = [
        bool(pol.get("block_scrapers")),
        bool(pol.get("block_source_probes")),
        bool(pol.get("hide_server_banner")),
        bool(pol.get("anti_inspect")),
        bool(pol.get("anti_copy_select")),
        bool(pol.get("strip_html_comments")),
        bool(pol.get("domain_lock") and pol.get("allowed_domains")),
    ]
    score = int(round((sum(1 for g in guards if g) / len(guards)) * 100))

    return {
        "policy": pol,
        "threats": threats[:80],
        "stats": {
            "score": score,
            "cloner_hits": cloner_hits,
            "probe_hits": probe_hits,
            "rate_hits": rate_hits,
            "banned_ips": len(pol.get("blocked_ips") or []),
            "total_threats": len(threats),
        },
    }
