# -*- coding: utf-8 -*-
"""
server_stats.py — the server resource report the ADMIN sees in Telegram.

The web panel shows the same numbers on its Bot Server page; this module
renders them for the bot so an admin can check the machine and their
package from their phone without opening the panel.

Read-only and dependency-free apart from the shared storage module, so it
is safe to import from the bot process.
"""
import os
import shutil
import time

try:
    import psutil
except Exception:
    psutil = None

from storage import fmt_ts


def _fmt_bytes(b):
    """Bytes → a short human string ('1.4 GB')."""
    try:
        b = float(b or 0)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024 or unit == "TB":
            return f"{b:.0f} {unit}" if unit == "B" else f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"


def _fmt_duration(seconds):
    try:
        s = int(seconds or 0)
    except (TypeError, ValueError):
        return "—"
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def collect():
    """Raw numbers for the report: capacity, usage and the package."""
    cpu_pct = 0.0
    cores = 0
    ram_total = ram_used = 0
    disk_total = disk_used = 0

    if psutil is not None:
        try:
            cores = int(psutil.cpu_count(logical=True) or 0)
        except Exception:
            cores = 0
        try:
            cpu_pct = float(psutil.cpu_percent(interval=0.2))
        except Exception:
            cpu_pct = 0.0
        try:
            vm = psutil.virtual_memory()
            ram_total = int(vm.total)
            ram_used = int(vm.used)
        except Exception:
            pass

    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))))
        st = shutil.disk_usage(root)
        disk_total, disk_used = int(st.total), int(st.used)
    except Exception:
        pass

    # --- the package this panel holds ---
    plan_name = ""
    plan_kind = ""
    expires_at = 0.0
    cpu_limit = ram_limit = storage_limit = None
    try:
        # The Super Admin layer keeps its own file (data/superadmin.json),
        # so the bot can read the package without touching database.json.
        from web import superstore as sstore
        sub, plan = sstore.active_subscription("__server__")
        raw = sstore.subscription("__server__") or {}
        expires_at = float(raw.get("expires_at") or 0)
        if plan:
            plan_name = str(plan.get("name") or "")
            plan_kind = str(plan.get("kind") or "")
            cpu_limit = plan.get("cpu_pct")
            ram_limit = plan.get("ram_mb")
            storage_limit = plan.get("storage_mb")
    except Exception:
        pass

    return {
        "cores": cores,
        "cpu_pct": cpu_pct,
        "ram_total": ram_total,
        "ram_used": ram_used,
        "disk_total": disk_total,
        "disk_used": disk_used,
        "plan_name": plan_name,
        "plan_kind": plan_kind,
        "expires_at": expires_at,
        "cpu_limit": cpu_limit,
        "ram_limit": ram_limit,
        "storage_limit": storage_limit,
    }


def report_text() -> str:
    """The message an admin sees: totals, usage, package and expiry."""
    d = collect()

    lines = ["🖥 <b>Server Status</b>", ""]

    # ---- totals ----
    lines.append(f"<b>Total CPU:</b> {d['cores'] or '—'} cores")
    lines.append(f"<b>Total RAM:</b> {_fmt_bytes(d['ram_total'])}")
    lines.append(f"<b>Total Storage:</b> {_fmt_bytes(d['disk_total'])}")
    lines.append("")

    # ---- usage ----
    lines.append(f"<b>Used CPU:</b> {d['cpu_pct']:.1f}%")
    lines.append(f"<b>Used RAM:</b> {_fmt_bytes(d['ram_used'])}")
    lines.append(f"<b>Used Storage:</b> {_fmt_bytes(d['disk_used'])}")
    lines.append("")

    # ---- package ----
    if d["plan_name"]:
        kind = " (Admin · Telegram only)" if d["plan_kind"] in ("admin", "bot") else (
            " (Web + Bot)" if d["plan_kind"] == "web" else "")
        lines.append(f"<b>Plan:</b> {d['plan_name']}{kind}")
        quota = []
        if d["cpu_limit"]:
            quota.append(f"CPU {d['cpu_limit']}%")
        if d["ram_limit"]:
            quota.append(f"RAM {_fmt_bytes(float(d['ram_limit']) * 1024 * 1024)}")
        if d["storage_limit"]:
            quota.append(f"Storage {_fmt_bytes(float(d['storage_limit']) * 1024 * 1024)}")
        if quota:
            lines.append(f"<b>Package limits:</b> {' · '.join(quota)}")
        if d["expires_at"]:
            left = int((d["expires_at"] - time.time()) // 86400)
            mark = "⚠️ EXPIRED" if left < 0 else f"{max(left, 0)} day(s) left"
            lines.append(f"<b>Expiry Date:</b> {fmt_ts(d['expires_at'])}  ({mark})")
    else:
        lines.append("<b>Plan:</b> none assigned yet")

    return "\n".join(lines)
