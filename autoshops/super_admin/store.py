# -*- coding: utf-8 -*-
"""
web/superstore.py — the Super Admin business data, in its OWN file.

Why not data/database.json?
---------------------------
database.json is shared by the bot (port 8090), the web panel (8091) and
the SMS webhook (8092), and EVERY save rewrites the whole file. A
package, a subscription or a support message written by the panel would
therefore be erased by the bot's next save — and the bot may still be
running the OLD code, which does not even know these keys exist.

So the Super Admin layer keeps its own small file, data/superadmin.json:

    {"plans": [], "subscriptions": {}, "support_tickets": [],
     "support_messages": [], "nodes": []}

Only the web panel writes it, so there is nothing to merge and nothing
to lose. The bot READS it (to show the package in /server) and never
writes it.

The write is atomic (temp file + os.replace) so a crash mid-write can
never leave a half-written file behind.
"""
import json
import os
import threading
import time

from config import DATA_DIR

SUPER_FILE = os.path.join(DATA_DIR, "superadmin.json")

_lock = threading.Lock()
_cache = {"stamp": None, "data": None}

_EMPTY = {
    "plans": [],
    "subscriptions": {},
    "support_tickets": [],
    "support_messages": [],
    "nodes": [],
    "ssh_keys": [],
    "tenants": [],
    "settings": {},
    "saas_users": {},
    "saas_deposits": [],
    "saas_orders": [],
    "audit_log": [],
    "threat_log": [],
    "server_alerts": [],
    "ai_activity": [],
}


def _file_stamp(path):
    """(mtime_ns, size) of the file, or None when it does not exist."""
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load() -> dict:
    """Read the file (cached on its stamp — cheap to call often)."""
    with _lock:
        stamp = _file_stamp(SUPER_FILE)
        if _cache["data"] is not None and _cache["stamp"] == stamp:
            return _cache["data"]
        data = dict(_EMPTY)
        data["plans"] = []
        data["subscriptions"] = {}
        data["support_tickets"] = []
        data["support_messages"] = []
        data["nodes"] = []
        data["ssh_keys"] = []
        data["tenants"] = []
        data["settings"] = {}
        data["saas_users"] = {}
        data["saas_deposits"] = []
        data["saas_orders"] = []
        data["audit_log"] = []
        data["threat_log"] = []
        data["server_alerts"] = []
        data["ai_activity"] = []
        try:
            with open(SUPER_FILE, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                if isinstance(raw.get("plans"), list):
                    data["plans"] = raw["plans"]
                if isinstance(raw.get("subscriptions"), dict):
                    data["subscriptions"] = raw["subscriptions"]
                if isinstance(raw.get("support_tickets"), list):
                    data["support_tickets"] = raw["support_tickets"]
                if isinstance(raw.get("support_messages"), list):
                    data["support_messages"] = raw["support_messages"]
                if isinstance(raw.get("nodes"), list):
                    data["nodes"] = raw["nodes"]
                if isinstance(raw.get("ssh_keys"), list):
                    data["ssh_keys"] = raw["ssh_keys"]
                if isinstance(raw.get("tenants"), list):
                    data["tenants"] = raw["tenants"]
                if isinstance(raw.get("settings"), dict):
                    data["settings"] = raw["settings"]
                if isinstance(raw.get("saas_users"), dict):
                    data["saas_users"] = raw["saas_users"]
                if isinstance(raw.get("saas_deposits"), list):
                    data["saas_deposits"] = raw["saas_deposits"][:500]
                if isinstance(raw.get("saas_orders"), list):
                    data["saas_orders"] = raw["saas_orders"][:500]
                if isinstance(raw.get("audit_log"), list):
                    data["audit_log"] = raw["audit_log"][:120]
                if isinstance(raw.get("threat_log"), list):
                    data["threat_log"] = raw["threat_log"][:150]
                if isinstance(raw.get("server_alerts"), list):
                    data["server_alerts"] = raw["server_alerts"][:150]
                if isinstance(raw.get("ai_activity"), list):
                    data["ai_activity"] = raw["ai_activity"][:150]
        except FileNotFoundError:
            pass
        except Exception as exc:
            print(f"[superstore] read failed, using defaults: {exc}")
        _cache["data"] = data
        _cache["stamp"] = stamp
        return data


def save(data: dict = None) -> None:
    """Write the file atomically."""
    with _lock:
        data = data if data is not None else _cache["data"] or load()
        payload = {k: data.get(k, _EMPTY[k]) for k in _EMPTY}
        try:
            os.makedirs(os.path.dirname(SUPER_FILE), exist_ok=True)
        except OSError:
            pass
        tmp = f"{SUPER_FILE}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, SUPER_FILE)
        except Exception as exc:
            print(f"[superstore] save failed: {exc}")
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return
        _cache["data"] = payload
        _cache["stamp"] = _file_stamp(SUPER_FILE)


def invalidate() -> None:
    """Drop the cache so the next load() re-reads the file."""
    with _lock:
        _cache["stamp"] = None
        _cache["data"] = None


# ---------------------------------------------------------------
# Convenience readers
# ---------------------------------------------------------------

def plans() -> list:
    return load()["plans"]


def plan(plan_id):
    pid = str(plan_id or "")
    for p in plans():
        if str(p.get("id") or "") == pid:
            return p
    return None


def subscriptions() -> dict:
    return load()["subscriptions"]


def subscription(subject):
    return subscriptions().get(str(subject or ""))


def active_subscription(subject, at=None):
    """(subscription, plan) while the package is live — else (None, None)."""
    at = time.time() if at is None else float(at)
    sub = subscription(subject)
    if not sub or sub.get("status") != "active":
        return None, None
    expires = float(sub.get("expires_at") or 0)
    if expires and at > expires:
        return None, None
    p = plan(sub.get("plan_id"))
    if not p or not p.get("active", True):
        return None, None
    return sub, p


def support_tickets() -> list:
    return load()["support_tickets"]


def support_messages() -> list:
    return load()["support_messages"]


def nodes() -> list:
    return load()["nodes"]


def ssh_keys() -> list:
    return load().setdefault("ssh_keys", [])


def tenants() -> list:
    """Client bot instances the Super Admin runs."""
    return load().setdefault("tenants", [])


def settings() -> dict:
    """Platform-wide Super Admin SaaS/domain/billing/quota settings."""
    return load().setdefault("settings", {})


def saas_users() -> dict:
    """Registered SaaS Hosting customers (from Website or Hosting Bot)."""
    return load().setdefault("saas_users", {})


def saas_user(uid):
    return saas_users().get(str(uid or ""))


def saas_deposits() -> list:
    """SaaS wallet top-up requests from Website & Hosting Bot."""
    return load().setdefault("saas_deposits", [])


def saas_orders() -> list:
    """SaaS bot hosting orders & auto-provision records."""
    return load().setdefault("saas_orders", [])


def tenant(tenant_id):
    """One client by its id, or None.

    Mirrors plan() / subscription(): the API layer asks for a single
    row by id and gets None when it is gone.
    """
    for t in tenants():
        if str(t.get("id")) == str(tenant_id):
            return t
    return None


def audit_log() -> list:
    return load().setdefault("audit_log", [])


def append_audit(action: str, detail: str = "", actor: str = "super", target: str = "") -> None:
    """Record a security or SaaS administrative event (capped at 120 entries)."""
    try:
        entries = audit_log()
        entries.insert(0, {
            "at": round(time.time(), 2),
            "action": str(action or "")[:64],
            "detail": str(detail or "")[:240],
            "actor": str(actor or "super")[:40],
            "target": str(target or "")[:64],
        })
        del entries[120:]
        save()
    except Exception:
        pass


def threat_log() -> list:
    return load().setdefault("threat_log", [])


def append_threat(ip: str, kind: str, path: str = "", ua: str = "", action: str = "blocked") -> None:
    """Record an anti-clone / scraper / source-probe security event (capped at 150 entries)."""
    try:
        entries = threat_log()
        entries.insert(0, {
            "at": round(time.time(), 2),
            "ip": str(ip or "unknown")[:64],
            "kind": str(kind or "probe")[:48],
            "path": str(path or "/")[:180],
            "ua": str(ua or "")[:160],
            "action": str(action or "blocked")[:32],
        })
        del entries[150:]
        save()
    except Exception:
        pass


def server_alerts() -> list:
    return load().setdefault("server_alerts", [])


def ai_activity() -> list:
    return load().setdefault("ai_activity", [])


def append_ai_activity(entry: dict) -> None:
    """Record an AI Assistant action/navigation/reply event (capped at 150 entries)."""
    try:
        entries = ai_activity()
        row = {
            "at": round(time.time(), 2),
            "actor": str(entry.get("actor") or "admin")[:40],
            "tenant_id": str(entry.get("tenant_id") or "")[:40],
            "tenant_name": str(entry.get("tenant_name") or "")[:60],
            "model": str(entry.get("model") or "Built-in AI")[:80],
            "message": str(entry.get("message") or "")[:240],
            "reply": str(entry.get("reply") or "")[:300],
            "navigate": str(entry.get("navigate") or "")[:120],
            "tools": [
                {"name": str(t.get("name") or "")[:48], "ok": bool(t.get("ok", True))}
                for t in (entry.get("tools") or [])[:12]
                if isinstance(t, dict)
            ],
            "voice": bool(entry.get("voice")),
            "offline": bool(entry.get("offline")),
        }
        entries.insert(0, row)
        del entries[150:]
        save()
    except Exception:
        pass


def clear_ai_activity(tenant_id: str = None, admin_only: bool = False) -> None:
    try:
        d = load()
        if tenant_id:
            tid_s = str(tenant_id)
            d["ai_activity"] = [
                e for e in (d.get("ai_activity") or [])
                if str(e.get("tenant_id") or "") != tid_s
            ]
        elif admin_only:
            d["ai_activity"] = [
                e for e in (d.get("ai_activity") or [])
                if bool(e.get("tenant_id")) or e.get("actor") == "super"
            ]
        else:
            d["ai_activity"] = []
        save(d)
    except Exception:
        pass


