# -*- coding: utf-8 -*-
"""
core/tenant_ctx.py — Request-scoped multi-tenant execution context.

When a web request arrives under /t/<tid>/... (or a background worker runs
within a copied context), this ContextVar holds the active tenant id. All
config and storage lookups transparently route to data/tenants/<tid>/ instead
of the root shop data directory.
"""
from __future__ import annotations

import json
import os
import re
import threading
from contextvars import ContextVar

_BASE_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
_ROOT_DATA_DIR = os.path.abspath(
    os.environ.get("AUTOSTORE_DATA_DIR", "").strip()
    or os.path.join(_BASE_DIR, "data")
)

_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,48}$")
_current_tenant: ContextVar[str | None] = ContextVar("autostore_tenant_id", default=None)

_CACHE_LOCK = threading.Lock()
_SECRETS_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def sanitize_tenant_id(tid: str | None) -> str | None:
    val = str(tid or "").strip()
    if val and _TENANT_ID_RE.fullmatch(val):
        return val
    return None


def get_tenant_id() -> str | None:
    return _current_tenant.get()


def set_tenant_id(tid: str | None):
    return _current_tenant.set(sanitize_tenant_id(tid))


def reset_tenant_id(token) -> None:
    try:
        _current_tenant.reset(token)
    except Exception:
        pass


def tenant_data_dir(tid: str) -> str:
    safe = sanitize_tenant_id(tid)
    if not safe:
        return _ROOT_DATA_DIR
    return os.path.abspath(os.path.join(_ROOT_DATA_DIR, "tenants", safe))


def tenant_secrets_file(tid: str) -> str:
    return os.path.join(tenant_data_dir(tid), ".secrets")


def invalidate_tenant_secrets(tid: str | None = None) -> None:
    with _CACHE_LOCK:
        if tid:
            _SECRETS_CACHE.pop(str(tid), None)
        else:
            _SECRETS_CACHE.clear()


def _load_secrets_dict(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                v = v.strip().strip('"').strip("'")
                if k.strip():
                    out[k.strip()] = v
    except OSError:
        pass
    return out


def _read_superadmin_tenant_row(tid: str) -> dict | None:
    sa_path = os.path.join(_ROOT_DATA_DIR, "superadmin.json")
    try:
        with open(sa_path, encoding="utf-8") as fh:
            data = json.load(fh)
        for row in data.get("tenants") or []:
            if isinstance(row, dict) and str(row.get("id") or "") == str(tid):
                return row
    except Exception:
        pass
    return None


def read_tenant_secrets(tid: str) -> dict[str, str]:
    safe = sanitize_tenant_id(tid)
    if not safe:
        return {}
    sec_path = tenant_secrets_file(safe)
    sa_path = os.path.join(_ROOT_DATA_DIR, "superadmin.json")
    try:
        m1 = os.path.getmtime(sec_path)
    except OSError:
        m1 = 0.0
    try:
        m2 = os.path.getmtime(sa_path)
    except OSError:
        m2 = 0.0
    stamp = m1 + m2

    with _CACHE_LOCK:
        cached = _SECRETS_CACHE.get(safe)
        if cached and cached[0] == stamp:
            return dict(cached[1])

    parsed = _load_secrets_dict(sec_path)
    row = _read_superadmin_tenant_row(safe)
    if row:
        if not parsed.get("BOT_TOKEN") and row.get("telegram_token"):
            parsed["BOT_TOKEN"] = str(row.get("telegram_token") or "").strip()
        if not parsed.get("ADMIN_ID") and row.get("admin_telegram_id"):
            parsed["ADMIN_ID"] = str(row.get("admin_telegram_id") or "").strip()
        if not parsed.get("ADMIN_WEB_TOKEN") and row.get("admin_token"):
            parsed["ADMIN_WEB_TOKEN"] = str(row.get("admin_token") or "").strip()
        if not parsed.get("BOT_NAME") and row.get("name"):
            parsed["BOT_NAME"] = str(row.get("name") or "").strip()

    with _CACHE_LOCK:
        _SECRETS_CACHE[safe] = (stamp, dict(parsed))
    return parsed


def get_tenant_secret(tid: str, key: str, default: str = "") -> str:
    data = read_tenant_secrets(tid)
    val = (data.get(key) or "").strip()
    return val if val else default
