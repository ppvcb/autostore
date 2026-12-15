# -*- coding: utf-8 -*-
"""
web/quota_guard.py — background package-quota watcher.

Runs in the web panel process and checks the assigned package every
60 seconds. When a quota is exceeded it WARNS (the Bot Server page turns
red). Only when the Super Admin explicitly turns "auto-stop" on does it
also stop the bot — a shop must never be killed silently.

The thread is a daemon: it dies with the panel and never blocks exit.
Every step is wrapped so a failure here can never take the panel down.
"""
import threading
import time
import traceback

CHECK_INTERVAL = 10          # seconds between checks for tight quota enforcement
_log_lock = threading.Lock()
_last_event = {"at": 0.0, "text": ""}
_events = []
_cpu_strikes = {}            # tid -> consecutive CPU over-limit checks
_ram_strikes = {}            # tid -> consecutive RAM over-limit checks
_restart_cooldown = {}       # tid -> timestamp of last auto-restart
_restart_history = {}        # tid -> list[float] timestamps of auto-restarts in last 10m
_QG_CPU_PREV = {}            # (pid, ctime) -> (mono_ts, total_cpu_sec)
_RESTART_COOLDOWN_SEC = 25.0
_MAX_RESTARTS_10M = 3
_root_strikes = 0            # consecutive over-limit checks for root bot


def _qg_sample_cpu_ram(pid: int):
    """Independent CPU% & RAM MB measurement using cpu_times() delta so UI polling cannot reset measurements."""
    if not pid or pid <= 0:
        return None, None
    try:
        import psutil as _ps
    except Exception:
        return None, None
    key = None
    try:
        proc = _ps.Process(int(pid))
        ctime = proc.create_time()
        key = (int(pid), ctime)
        ct = proc.cpu_times()
        tot_cpu = float(getattr(ct, "user", 0.0) or 0.0) + float(getattr(ct, "system", 0.0) or 0.0)
        ram_mb = round(float(proc.memory_info().rss) / (1024.0 * 1024.0), 1)
        now_m = time.monotonic()
        prev = _QG_CPU_PREV.get(key)
        if len(_QG_CPU_PREV) > 128:
            _QG_CPU_PREV.clear()
        _QG_CPU_PREV[key] = (now_m, tot_cpu)
        if prev is None:
            return None, ram_mb
        dt = now_m - prev[0]
        if dt <= 0.2:
            return None, ram_mb
        ncpu = float(_ps.cpu_count(logical=True) or 1)
        cpu_pct = round(max(0.0, (tot_cpu - prev[1]) / dt / ncpu * 100.0), 1)
        return cpu_pct, ram_mb
    except Exception:
        if key is not None:
            _QG_CPU_PREV.pop(key, None)
        return None, None


def _log(text: str, tid: str = "") -> None:
    entry = {"at": time.time(), "text": text, "tenant_id": tid}
    with _log_lock:
        _last_event["at"] = entry["at"]
        _last_event["text"] = text
        _events.insert(0, entry)
        del _events[30:]
    try:
        print(f"[quota] {text}")
    except Exception:
        pass


def last_event():
    """The most recent enforcement event (for the panel / diagnostics)."""
    with _log_lock:
        return dict(_last_event)


def recent_events(limit: int = 15) -> list:
    with _log_lock:
        return [dict(e) for e in _events[:limit]]


def _policy() -> dict:
    """Merged quota policy from superadmin.json settings and database.json."""
    from super_admin import store as sstore
    out = {"auto_stop": False, "strict_tenants": True, "storage_lock": True}
    try:
        ss_q = (sstore.settings() or {}).get("quota") or {}
        if isinstance(ss_q, dict):
            if "auto_stop" in ss_q:
                out["auto_stop"] = bool(ss_q["auto_stop"])
            if "strict_tenants" in ss_q:
                out["strict_tenants"] = bool(ss_q["strict_tenants"])
            if "storage_lock" in ss_q:
                out["storage_lock"] = bool(ss_q["storage_lock"])
    except Exception:
        pass
    try:
        from storage import db
        db.reload()
        db_q = (db.data.get("settings") or {}).get("quota") or {}
        if isinstance(db_q, dict) and "auto_stop" in db_q:
            out["auto_stop"] = bool(db_q["auto_stop"])
    except Exception:
        pass
    return out


def _notify_tenant_admin(tid: str, message: str) -> None:
    """Drop an automatic alert note into the tenant's support thread so client admin sees why action happened."""
    try:
        from super_admin import store as sstore
        import secrets as _sec
        tkey = f"tenant_{tid}"
        tickets = sstore.support_tickets()
        tk = next((x for x in tickets if isinstance(x, dict) and x.get("key") == tkey), None)
        if not tk:
            t_row = sstore.tenant(tid) or {}
            tk = {
                "id": tkey,
                "key": tkey,
                "label": str(t_row.get("name") or tid)[:60],
                "status": "open",
                "created": time.time(),
                "updated": time.time(),
            }
            tickets.append(tk)
        msgs = sstore.support_messages()
        # Avoid spamming duplicate system notices within 10 minutes
        recent_same = any(
            isinstance(m, dict)
            and str(m.get("ticket")) == str(tk.get("id"))
            and m.get("role") == "super"
            and message[:40] in str(m.get("text") or "")
            and (time.time() - float(m.get("created") or 0)) < 600
            for m in msgs
        )
        if not recent_same:
            msgs.append({
                "id": "ms_" + _sec.token_hex(6),
                "ticket": str(tk.get("id")),
                "from": "super",
                "role": "super",
                "kind": "text",
                "text": message[:1500],
                "file": "",
                "created": time.time(),
                "read": False,
            })
            tk["updated"] = time.time()
            sstore.save()
    except Exception:
        pass


def enforce_all_tenants() -> dict:
    """Inspect every tenant for expiry, suspension, Storage stop, or CPU/RAM auto-restart."""
    from super_admin import store as sstore
    from super_admin import tenants as _tn
    from super_admin import alerts as _al

    pol = _policy()
    strict = bool(pol.get("strict_tenants", True))
    checked = 0
    stopped = []
    restarted = []
    breaches = []
    now_ts = time.time()

    for t in list(sstore.tenants()):
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "")
        if not tid:
            continue
        checked += 1
        tname = str(t.get("name") or tid)
        st = _tn.status(tid)
        q = _tn.quota(tid)
        running = bool(st.get("running"))
        pid = int(st.get("pid") or 0)
        if running and pid:
            qg_cpu, qg_ram = _qg_sample_cpu_ram(pid)
            lim = _tn.plan_limits(tid)
            if qg_cpu is not None and lim.get("cpu_pct"):
                q["used_cpu"] = qg_cpu
                q["cpu"] = round(qg_cpu / float(lim["cpu_pct"]) * 100.0, 1)
                q["over"] = bool(
                    (q.get("cpu") is not None and q["cpu"] > 100)
                    or (q.get("ram") is not None and q["ram"] > 100)
                    or (q.get("storage") is not None and q["storage"] > 100)
                )
            if qg_ram is not None and lim.get("ram_mb"):
                q["used_ram_mb"] = qg_ram
                q["ram"] = round(qg_ram / float(lim["ram_mb"]) * 100.0, 1)
                q["over"] = bool(
                    (q.get("cpu") is not None and q["cpu"] > 100)
                    or (q.get("ram") is not None and q["ram"] > 100)
                    or (q.get("storage") is not None and q["storage"] > 100)
                )

        sub_status = str(t.get("sub_status") or "active").lower()
        exp = float(t.get("expires_at") or 0)
        expired = bool(exp > 0 and now_ts > exp)

        stop_reason = ""
        restart_reason = ""
        if sub_status in ("suspended", "revoked"):
            if running:
                stop_reason = "Workspace suspended"
        elif expired:
            if running:
                stop_reason = "Subscription expired"
        elif q.get("over"):
            # Auto-trim oversized bot.log before blaming storage quota
            if q.get("storage") is not None and q["storage"] > 100:
                try:
                    import os as _os
                    freed = _tn.trim_log_if_large(
                        _os.path.join(_tn.tenant_dir(tid), "bot.log"),
                        max_bytes=1 * 1024 * 1024,
                        keep_bytes=256 * 1024,
                    )
                    if freed:
                        q = _tn.quota(tid)
                except Exception:
                    pass

            if q.get("storage") is not None and q["storage"] > 100:
                stop_reason = f"Storage {q.get('used_storage_mb')}MB > {q.get('storage_limit')}MB"

            dyn_reasons = []
            if q.get("ram") is not None and q["ram"] > 100:
                _ram_strikes[tid] = _ram_strikes.get(tid, 0) + 1
                if _ram_strikes[tid] >= 3:   # ~30s sustained RAM breach -> auto-restart
                    dyn_reasons.append(f"RAM {q.get('used_ram_mb')}MB > {q.get('ram_limit')}MB")
            else:
                _ram_strikes.pop(tid, None)

            if q.get("cpu") is not None and q["cpu"] > 100:
                _cpu_strikes[tid] = _cpu_strikes.get(tid, 0) + 1
                need = 2 if float(q["cpu"]) >= 200 else 3
                if _cpu_strikes[tid] >= need:
                    dyn_reasons.append(f"CPU {q.get('used_cpu')}% > {q.get('cpu_limit')}%")
            else:
                _cpu_strikes.pop(tid, None)

            if dyn_reasons and not stop_reason:
                hist = [ts for ts in _restart_history.get(tid, []) if (now_ts - ts) < 600]
                _restart_history[tid] = hist
                if len(hist) >= _MAX_RESTARTS_10M:
                    stop_reason = f"Repeated over-quota ({', '.join(dyn_reasons)})"
                else:
                    restart_reason = ", ".join(dyn_reasons)
        else:
            _cpu_strikes.pop(tid, None)
            _ram_strikes.pop(tid, None)
            _al.auto_resolve_code("tenant_over_quota", tid)
            _al.auto_resolve_code("tenant_bot_restarted_error", tid)
            if running and str(t.get("last_error") or "").startswith("Auto-restarted"):
                t["last_error"] = ""
                sstore.save()

        if stop_reason:
            breaches.append({"tenant_id": tid, "name": tname, "reason": stop_reason, "action": "stop"})
            _al.push_alert(
                code="tenant_over_quota",
                severity="critical",
                category="quota",
                title=f"Quota Limit Exceeded: {tname}",
                detail=f"{stop_reason}. Assigned package limits cannot be exceeded.",
                target_type="tenant",
                target_id=tid,
                target_name=tname,
                actions=["enforce_stop", "trim_logs", "open_tenant"],
            )
            if strict and running:
                try:
                    _tn.stop(tid)
                    t["last_error"] = f"Auto-stopped (Quota Exceeded): {stop_reason}"
                    sstore.save()
                    stopped.append({"tenant_id": tid, "name": tname, "reason": stop_reason})
                    _log(f"Tenant {tname} auto-stopped ({stop_reason})", tid=tid)
                    _al.push_alert(
                        code="tenant_bot_stopped_error",
                        severity="critical",
                        category="bot",
                        title=f"Bot Auto-Stopped (Limit Reached): {tname}",
                        detail=f"Bot process halted automatically: {stop_reason}.",
                        target_type="tenant",
                        target_id=tid,
                        target_name=tname,
                        actions=(["trim_logs", "restart_bot", "open_tenant"] if "Storage" in stop_reason else ["restart_bot", "open_tenant"]),
                    )
                    _notify_tenant_admin(
                        tid,
                        f"⚠️ System Notice: Your bot was automatically stopped because your workspace requires attention ({stop_reason}).",
                    )
                except Exception as exc:
                    _log(f"Tenant stop failed for {tid}: {exc}", tid=tid)

        elif restart_reason:
            breaches.append({"tenant_id": tid, "name": tname, "reason": restart_reason, "action": "restart"})
            _al.push_alert(
                code="tenant_over_quota",
                severity="warning",
                category="quota",
                title=f"Resource Limit Reached (Auto-Restarting): {tname}",
                detail=f"{restart_reason}. Bot will auto-restart to stay online within package quota.",
                target_type="tenant",
                target_id=tid,
                target_name=tname,
                actions=["restart_bot", "open_tenant"],
            )
            on_cooldown = (now_ts - float(_restart_cooldown.get(tid, 0.0))) < _RESTART_COOLDOWN_SEC
            if strict and running and not on_cooldown:
                try:
                    _restart_cooldown[tid] = now_ts
                    _restart_history.setdefault(tid, []).append(now_ts)
                    _cpu_strikes.pop(tid, None)
                    _ram_strikes.pop(tid, None)
                    res = _tn.restart(tid)
                    t["status"] = "live"
                    t["last_error"] = f"Auto-restarted (Limit Reached): {restart_reason}"
                    sstore.save()
                    restarted.append({
                        "tenant_id": tid,
                        "name": tname,
                        "reason": restart_reason,
                        "ok": bool((res or {}).get("ok")),
                    })
                    _log(f"Tenant {tname} auto-restarted ({restart_reason})", tid=tid)
                    _al.push_alert(
                        code="tenant_bot_restarted_error",
                        severity="warning",
                        category="bot",
                        title=f"Bot Auto-Restarted (Quota Guard): {tname}",
                        detail=f"Bot exceeded limit ({restart_reason}) and restarted automatically to remain online.",
                        target_type="tenant",
                        target_id=tid,
                        target_name=tname,
                        actions=["restart_bot", "open_tenant"],
                    )
                    _notify_tenant_admin(
                        tid,
                        f"♻️ System Notice: Your bot exceeded its allocated limit ({restart_reason}) and was automatically restarted to stay online without getting stuck.",
                    )
                except Exception as exc:
                    _log(f"Tenant auto-restart failed for {tid}: {exc}", tid=tid)

    return {
        "ok": True,
        "strict_tenants": strict,
        "checked": checked,
        "breaches": breaches,
        "stopped": stopped,
        "restarted": restarted,
    }


def check_once():
    """One enforcement pass across both client tenants, host health, and the root bot."""
    from web import botsrv
    from super_admin import resmon
    from super_admin import alerts as _al

    tenant_res = enforce_all_tenants()
    pol = _policy()

    try:
        st = botsrv.status()
    except Exception:
        st = {}

    try:
        rep = resmon.full_report(pid=(st or {}).get("pid"),
                                 cpu_percent=(st or {}).get("cpu_percent"))
    except Exception as exc:
        return {"ok": False, "error": str(exc), "tenants": tenant_res}

    # Check overall host pressure for Super Admin Server Alerts
    try:
        u = rep.get("usage") or {}
        if float(u.get("cpu_percent") or 0) >= 92 or float(u.get("ram_percent") or 0) >= 92 or float(u.get("disk_percent") or 0) >= 92:
            _al.push_alert(
                code="host_resource_high",
                severity="critical",
                category="host",
                title="High Host Resource Pressure",
                detail=f"Host CPU {u.get('cpu_percent', 0)}%, RAM {u.get('ram_percent', 0)}%, Disk {u.get('disk_percent', 0)}%.",
                target_type="host",
                target_id="local",
                target_name="Platform Server",
                actions=["enforce_all_quotas"],
            )
        else:
            _al.auto_resolve_code("host_resource_high", "local")
    except Exception:
        pass

    global _root_strikes
    over = (rep.get("quota_used") or {}).get("over")
    if not over:
        _root_strikes = 0
        return {"ok": True, "over": False, "tenants": tenant_res}

    used = rep.get("quota_used") or {}
    parts = []
    for key, label in (("cpu", "CPU"), ("ram", "RAM"), ("storage", "Storage")):
        v = used.get(key)
        if v is not None and v > 100:
            parts.append(f"{label} {v}%")
    detail = ", ".join(parts) or "quota"

    if not pol.get("auto_stop"):
        _root_strikes = 0
        if (st or {}).get("running") and time.time() - _last_event["at"] > 600:
            _log(f"Root server over package limit ({detail}) — warning only")
        return {"ok": True, "over": True, "stopped": False, "detail": detail, "tenants": tenant_res}

    if not (st or {}).get("running"):
        _root_strikes = 0
        return {"ok": True, "over": True, "stopped": False, "detail": detail, "tenants": tenant_res}

    # Even with auto_stop enabled, compare against the bot's own footprint so
    # host-level OS cache/container processes never falsely kill the root bot.
    plan = (rep.get("plan") or {})
    bot_reasons = []
    try:
        ram_lim = float(plan.get("ram_mb") or 0)
        bot_ram = float((st or {}).get("mem_mb") or 0)
        if ram_lim > 0 and bot_ram > ram_lim:
            bot_reasons.append(f"Bot RAM {bot_ram}MB > {ram_lim:g}MB")
        stor_lim = float(plan.get("storage_mb") or 0)
        if stor_lim > 0:
            if hasattr(botsrv, "trim_log_if_large"):
                botsrv.trim_log_if_large()
            data_mb = resmon.dir_size_bytes(botsrv.DATA_DIR) / (1024.0 * 1024.0)
            if data_mb > stor_lim:
                bot_reasons.append(f"Data {data_mb:.1f}MB > {stor_lim:g}MB")
        cpu_lim = float(plan.get("cpu_pct") or 0)
        if cpu_lim > 0 and (st or {}).get("cpu_percent") is not None:
            import os as _os
            ncpu = float(_os.cpu_count() or 1)
            bot_cpu = float((st or {}).get("cpu_percent") or 0.0) / ncpu
            if bot_cpu > cpu_lim:
                bot_reasons.append(f"Bot CPU {bot_cpu:.1f}% > {cpu_lim:g}%")
    except Exception:
        pass

    if not bot_reasons:
        _root_strikes = 0
        return {"ok": True, "over": True, "stopped": False, "detail": detail, "tenants": tenant_res}

    _root_strikes += 1
    if _root_strikes < 6:   # require ~60s sustained bot-level breach
        return {"ok": True, "over": True, "stopped": False, "detail": ", ".join(bot_reasons), "tenants": tenant_res}

    try:
        _root_strikes = 0
        botsrv.stop()
        resmon.invalidate()
        _log(f"Root bot over package limit ({', '.join(bot_reasons)}) — bot AUTO-STOPPED")
        return {"ok": True, "over": True, "stopped": True, "detail": ", ".join(bot_reasons), "tenants": tenant_res}
    except Exception as exc:
        _log(f"auto-stop failed: {exc}")
        return {"ok": False, "over": True, "stopped": False, "error": str(exc), "tenants": tenant_res}


def _loop() -> None:
    while True:
        try:
            check_once()
        except Exception:
            try:
                print("[quota] guard error:\n" + traceback.format_exc())
            except Exception:
                pass
        time.sleep(CHECK_INTERVAL)


def start() -> bool:
    """Start the watcher thread (idempotent). Returns True if started."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return False
    _thread = threading.Thread(target=_loop, name="quota-guard", daemon=True)
    _thread.start()
    return True


_thread = None
