# -*- coding: utf-8 -*-
"""
super_admin/alerts.py — Centralized Platform Server Alerts & Auto-Remediation.

Tracks quota breaches, auto-stopped client bots, crash/error states,
offline VPS nodes, host resource pressure, and expiring subscriptions,
and executes 1-click fixes directly from the Server Alerts command center.
"""
import os
import secrets as _secrets
import time

from super_admin import store as sstore


def _alerts_list() -> list:
    return sstore.server_alerts()


def push_alert(
    code: str,
    severity: str,
    category: str,
    title: str,
    detail: str,
    target_type: str = "",
    target_id: str = "",
    target_name: str = "",
    actions: list = None,
) -> dict:
    """Create or refresh an active alert (deduplicated by code + target_id)."""
    alerts = _alerts_list()
    now_ts = round(time.time(), 2)
    sev = severity if severity in ("critical", "warning", "info") else "warning"
    for a in alerts:
        if (
            isinstance(a, dict)
            and a.get("status") == "active"
            and a.get("code") == code
            and str(a.get("target_id") or "") == str(target_id or "")
        ):
            a["severity"] = sev
            a["title"] = str(title)[:140]
            a["detail"] = str(detail)[:400]
            a["target_name"] = str(target_name or a.get("target_name") or "")[:80]
            a["actions"] = list(actions or a.get("actions") or [])
            a["updated_at"] = now_ts
            a["count"] = int(a.get("count") or 1) + 1
            sstore.save()
            return a

    row = {
        "id": "al_" + _secrets.token_hex(6),
        "code": str(code)[:48],
        "severity": sev,
        "category": str(category)[:32],
        "title": str(title)[:140],
        "detail": str(detail)[:400],
        "target_type": str(target_type)[:32],
        "target_id": str(target_id)[:64],
        "target_name": str(target_name)[:80],
        "actions": list(actions or []),
        "status": "active",
        "count": 1,
        "created_at": now_ts,
        "updated_at": now_ts,
        "resolved_at": 0.0,
    }
    alerts.insert(0, row)
    del alerts[150:]
    sstore.save()
    return row


def auto_resolve_code(code: str, target_id: str = "") -> int:
    """Mark matching active alerts as resolved when condition clears."""
    alerts = _alerts_list()
    changed = 0
    now_ts = round(time.time(), 2)
    for a in alerts:
        if (
            isinstance(a, dict)
            and a.get("status") == "active"
            and a.get("code") == code
            and str(a.get("target_id") or "") == str(target_id or "")
        ):
            a["status"] = "resolved"
            a["resolved_at"] = now_ts
            changed += 1
    if changed:
        sstore.save()
    return changed


def scan_platform_health() -> dict:
    """Audit all client tenants, quotas, bots, host load, and VPS nodes right now."""
    from super_admin import resmon
    from super_admin import tenants as _tn

    now_ts = time.time()
    detected = 0

    # 1. Inspect every client tenant
    for t in list(sstore.tenants()):
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "")
        if not tid:
            continue
        name = str(t.get("name") or tid)
        st = _tn.status(tid)
        q = _tn.quota(tid)
        sub_status = str(t.get("sub_status") or "active").lower()
        exp = float(t.get("expires_at") or 0)
        expired = bool(exp > 0 and now_ts > exp)
        days_left = int((exp - now_ts) // 86400) if exp > 0 else None

        # Quota breach check
        if q.get("over"):
            reasons = ", ".join(q.get("reasons") or ["Package limit exceeded"])
            push_alert(
                code="tenant_over_quota",
                severity="critical",
                category="quota",
                title=f"Quota Limit Exceeded: {name}",
                detail=f"{reasons}. Client operations above package limits are restricted and bots are auto-stopped.",
                target_type="tenant",
                target_id=tid,
                target_name=name,
                actions=["enforce_stop", "trim_logs", "open_tenant"],
            )
            detected += 1
        else:
            auto_resolve_code("tenant_over_quota", tid)

        # Last error / unexpected stop check
        last_err = str(t.get("last_error") or "").strip()
        if last_err and not st.get("running"):
            push_alert(
                code="tenant_bot_stopped_error",
                severity="critical" if "Auto-stopped" in last_err else "warning",
                category="bot",
                title=f"Client Bot Halted: {name}",
                detail=last_err,
                target_type="tenant",
                target_id=tid,
                target_name=name,
                actions=(["trim_logs", "restart_bot", "open_tenant"] if "Storage" in last_err else ["restart_bot", "open_tenant"]),
            )
            detected += 1
        elif st.get("running"):
            auto_resolve_code("tenant_bot_stopped_error", tid)

        # Subscription expired or suspended
        if sub_status in ("suspended", "revoked"):
            push_alert(
                code="tenant_suspended",
                severity="warning",
                category="subscription",
                title=f"Workspace Suspended: {name}",
                detail="Client workspace is locked/suspended. Renew or reactivate to restore access.",
                target_type="tenant",
                target_id=tid,
                target_name=name,
                actions=["renew_30d", "open_tenant"],
            )
        elif expired:
            push_alert(
                code="tenant_expired",
                severity="warning",
                category="subscription",
                title=f"Subscription Expired: {name}",
                detail="Package duration ended; web storefront/panel & bot are locked until renewed.",
                target_type="tenant",
                target_id=tid,
                target_name=name,
                actions=["renew_30d", "open_tenant"],
            )
            detected += 1
        elif days_left is not None and 0 <= days_left <= 3:
            push_alert(
                code="tenant_expiring",
                severity="warning",
                category="subscription",
                title=f"Expiring Soon ({days_left}d): {name}",
                detail=f"Client package expires in {days_left} day(s).",
                target_type="tenant",
                target_id=tid,
                target_name=name,
                actions=["renew_30d", "open_tenant"],
            )
            auto_resolve_code("tenant_expired", tid)
        else:
            auto_resolve_code("tenant_expired", tid)
            auto_resolve_code("tenant_suspended", tid)
            auto_resolve_code("tenant_expiring", tid)

    # 2. Host server load check
    try:
        rep = resmon.full_report()
        u = rep.get("usage") or {}
        cpu_p = float(u.get("cpu_percent") or 0)
        ram_p = float(u.get("ram_percent") or 0)
        disk_p = float(u.get("disk_percent") or 0)
        if cpu_p >= 92 or ram_p >= 92 or disk_p >= 92:
            push_alert(
                code="host_resource_high",
                severity="critical",
                category="host",
                title="High Host Server Resource Pressure",
                detail=f"Host usage at CPU {cpu_p:.1f}%, RAM {ram_p:.1f}%, Disk {disk_p:.1f}%.",
                target_type="host",
                target_id="local",
                target_name="Platform Server",
                actions=["enforce_all_quotas"],
            )
            detected += 1
        else:
            auto_resolve_code("host_resource_high", "local")
    except Exception:
        pass

    # 3. Offline VPS Nodes check
    for nd in list(sstore.nodes()):
        if not isinstance(nd, dict):
            continue
        nid = str(nd.get("id") or "")
        nname = str(nd.get("name") or nd.get("host") or nid)
        if str(nd.get("status") or "").lower() == "offline":
            push_alert(
                code="node_offline",
                severity="warning",
                category="node",
                title=f"VPS Node Offline: {nname}",
                detail=str(nd.get("last_error") or f"Host {nd.get('host')} did not respond to health probe."),
                target_type="node",
                target_id=nid,
                target_name=nname,
                actions=["test_node"],
            )
            detected += 1
        elif str(nd.get("status") or "").lower() == "online":
            auto_resolve_code("node_offline", nid)

    return alerts_summary()


def alerts_summary() -> dict:
    alerts = list(_alerts_list())
    active = [a for a in alerts if isinstance(a, dict) and a.get("status") == "active"]
    resolved = [a for a in alerts if isinstance(a, dict) and a.get("status") == "resolved"]
    critical = sum(1 for a in active if a.get("severity") == "critical")
    warning = sum(1 for a in active if a.get("severity") == "warning")
    quota_count = sum(1 for a in active if a.get("category") in ("quota", "bot"))
    return {
        "alerts": alerts[:100],
        "stats": {
            "active_total": len(active),
            "critical": critical,
            "warning": warning,
            "quota_bot": quota_count,
            "resolved": len(resolved),
        },
    }


def apply_fix(alert_id: str, action: str) -> tuple[bool, str]:
    """Execute a 1-click remediation action on a server alert."""
    from super_admin import tenants as _tn
    from super_admin import quota_guard as _qg

    alerts = _alerts_list()
    al = next((a for a in alerts if isinstance(a, dict) and a.get("id") == alert_id), None)
    if not al:
        return False, "Alert not found"

    act = str(action or "resolve").strip().lower()
    ttype = str(al.get("target_type") or "")
    tid = str(al.get("target_id") or "")
    now_ts = round(time.time(), 2)

    if act == "resolve":
        al["status"] = "resolved"
        al["resolved_at"] = now_ts
        sstore.save()
        sstore.append_audit("alert.resolve", f"Resolved alert: {al.get('title')}", target=tid)
        return True, "Alert marked as resolved."

    if act == "enforce_stop" and ttype == "tenant" and tid:
        res = _tn.stop(tid)
        al["status"] = "resolved"
        al["resolved_at"] = now_ts
        sstore.save()
        sstore.append_audit("alert.stop_bot", f"Stopped over-quota bot for {tid}", target=tid)
        return True, res.get("message") or "Client bot stopped cleanly."

    if act == "restart_bot" and ttype == "tenant" and tid:
        res = _tn.restart(tid)
        if not res.get("ok"):
            return False, res.get("error") or "Restart failed"
        al["status"] = "resolved"
        al["resolved_at"] = now_ts
        sstore.save()
        sstore.append_audit("alert.restart_bot", f"Restarted bot for {tid}", target=tid)
        return True, res.get("message") or "Client bot restarted."

    if act == "trim_logs" and ttype == "tenant" and tid:
        # Clear bloated bot.log to recover tenant storage space
        log_path = os.path.join(_tn.tenant_dir(tid), "bot.log")
        try:
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write("")
        except OSError:
            pass
        q = _tn.quota(tid)
        t_row = _tn.tenant(tid)
        if t_row and not q.get("over"):
            t_row["last_error"] = ""
            al["status"] = "resolved"
            al["resolved_at"] = now_ts
            sstore.save()
            return True, f"Workspace logs cleared. Storage now {q.get('used_storage_mb')} MB / {q.get('storage_limit')} MB."
        sstore.save()
        return True, f"Logs trimmed, current storage is {q.get('used_storage_mb')} MB / {q.get('storage_limit')} MB."

    if act == "renew_30d" and ttype == "tenant" and tid:
        t_row = _tn.tenant(tid)
        if not t_row:
            return False, "Client not found"
        base = max(now_ts, float(t_row.get("expires_at") or 0))
        new_exp = base + 30 * 86400
        t_row["expires_at"] = new_exp
        t_row["sub_status"] = "active"
        t_row["last_error"] = ""
        sub = sstore.subscriptions().setdefault(tid, {"starts_at": now_ts, "by": "superadmin"})
        sub["expires_at"] = new_exp
        sub["status"] = "active"
        al["status"] = "resolved"
        al["resolved_at"] = now_ts
        sstore.save()
        sstore.append_audit("alert.renew_30d", f"Renewed subscription +30d from alert for {tid}", target=tid)
        return True, "Subscription renewed (+30 days) and workspace unlocked."

    if act == "enforce_all_quotas":
        res = _qg.enforce_all_tenants()
        al["status"] = "resolved"
        al["resolved_at"] = now_ts
        sstore.save()
        return True, f"Enforced quotas across {res.get('checked', 0)} client(s); stopped {len(res.get('stopped', []))}."

    return False, f"Unsupported action '{act}'"


def clear_resolved() -> int:
    alerts = _alerts_list()
    before = len(alerts)
    alerts[:] = [a for a in alerts if isinstance(a, dict) and a.get("status") != "resolved"]
    removed = before - len(alerts)
    if removed:
        sstore.save()
    return removed
