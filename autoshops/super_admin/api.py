# -*- coding: utf-8 -*-
"""
web/super_api.py — the SUPER ADMIN business layer.

Everything the shop owner needs to run the business, kept apart from the
ordinary admin API (web/api.py) so the two never tangle:

  * /resources      — Total/Used CPU, RAM, storage + the active package
  * /plans          — resource packages (CPU %, RAM, storage, duration)
  * /subscriptions  — who holds which package, and until when
  * /support        — admin <-> Super Admin chat (text/photo/video/file)
  * /nodes          — VPS hosts for running bots when the server grows
  * /quota/enforce  — warn (and optionally auto-stop) on a quota breach
  * /super-token    — set or rotate the owner login token

Every route keeps the SAME URL as before, so nothing in the templates
had to change. Super Admin only routes are locked with
``superadmin_required``; the ones an ordinary admin needs (resources,
support) stay open to every signed-in admin.
"""
import os
import secrets as _secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Blueprint, jsonify, request, session

import config
from web.auth import current_role, login_required, superadmin_required
from web import botsrv
from super_admin import resmon
from super_admin import store as sstore
from storage import db, now as _now

super_bp = Blueprint("super_api", __name__, url_prefix="/admin/api")


def _fast_save():
    """Persist the Super Admin data to its OWN file (data/superadmin.json).

    NOT database.json on purpose: that file is rewritten wholesale by
    whichever process saves last, so a package or a support message
    would be erased by the bot's next save. Keeping this layer in its
    own file means the two never fight.
    """
    try:
        sstore.save()
    except Exception:
        pass


def _save_db():
    """Write the LIVE database (data/database.json).

    Needed for the few values that genuinely belong to the ordinary
    database — the Super Admin login token is one of them, because
    auth.super_admin_token() reads it from the settings. Saving it
    only in superadmin.json would leave the owner unable to sign in.
    """
    try:
        db._sync_save()
    except Exception:
        try:
            db._dump(db.data)
        except Exception:
            pass


# ===============================================================
# SERVER RESOURCES — Total/Used CPU, RAM, storage + active package
# ===============================================================

@super_bp.route("/resources", methods=["GET"])
@login_required
def server_resources():
    """One payload for the Overview & Bot Server telemetry cards (isolated per tenant)."""
    tid = config.get_active_tenant_id()
    if tid:
        from super_admin import tenants as _tn
        import time as _time
        t = _tn.tenant(tid) or {}
        st = _tn.status(tid)
        q = _tn.quota(tid)
        plan = sstore.plan(t.get("package_id")) or {}
        exp = float(t.get("expires_at") or 0)
        now_ts = _time.time()
        expired = bool(exp > 0 and now_ts > exp)
        days_left = max(0, int((exp - now_ts) // 86400)) if exp > 0 and not expired else (0 if expired else None)

        cpu_lim = float(q.get("cpu_limit") or plan.get("cpu_pct") or 0)
        ram_lim_mb = float(q.get("ram_limit") or plan.get("ram_mb") or 0)
        stor_lim_mb = float(q.get("storage_limit") or plan.get("storage_mb") or 0)
        used_ram_bytes = int(round(float(q.get("used_ram_mb") or 0) * 1024 * 1024))
        ram_tot_bytes = int(round(ram_lim_mb * 1024 * 1024))
        stor_used_bytes = int(_tn.storage_bytes(tid))
        stor_tot_bytes = int(round(stor_lim_mb * 1024 * 1024))
        stor_free_bytes = max(0, stor_tot_bytes - stor_used_bytes) if stor_tot_bytes > 0 else 0

        kind = _tn.effective_kind(t)
        plan_info = {
            "plan": bool(plan or t.get("plan_name")),
            "name": str(t.get("plan_name") or plan.get("name") or "Assigned Plan"),
            "tier": str(plan.get("tier") or "standard"),
            "kind": "bot" if kind == "admin" else "web",
            "price": plan.get("price"),
            "currency": plan.get("currency") or "USDT",
            "expires_at": exp or None,
            "expired": expired,
            "days_left": days_left,
            "cpu_pct": cpu_lim,
            "ram_mb": ram_lim_mb,
            "storage_mb": stor_lim_mb,
        }
        return jsonify({
            "ok": True,
            "is_tenant": True,
            "capacity": {
                "cpu_count": cpu_lim,
                "cpu_count_physical": 0,
                "cpu_model": "Isolated Container",
                "cpu_max_mhz": 0,
                "ram_total": ram_tot_bytes,
                "disk_total": stor_tot_bytes,
                "disk_used": stor_used_bytes,
                "disk_free": stor_free_bytes,
            },
            "usage": {
                "cpu_percent": float(q.get("used_cpu") or 0.0),
                "ram_used": used_ram_bytes,
                "ram_percent": float(q.get("ram") or 0.0),
                "disk_used": stor_used_bytes,
                "disk_percent": float(q.get("storage") or 0.0),
            },
            "plan": plan_info,
            "quota_used": q,
            "bot": {
                "running": bool(st.get("running")),
                "pid": st.get("pid") or 0,
                "uptime": st.get("uptime") or 0,
                "mem_mb": st.get("ram_mb"),
                "cpu_percent": st.get("cpu_percent"),
                "last_error": str(t.get("last_error") or ""),
            },
        })

    try:
        st = botsrv.status()
    except Exception:
        st = {}
    pid = st.get("pid") if isinstance(st, dict) else None
    try:
        report = resmon.full_report(pid=pid,
                                    cpu_percent=(st or {}).get("cpu_percent"))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    report["ok"] = True
    report["is_tenant"] = False
    report["bot"] = {
        "running": bool((st or {}).get("running")),
        "pid": pid,
        "uptime": (st or {}).get("uptime"),
        "mem_mb": (st or {}).get("mem_mb"),
        "cpu_percent": (st or {}).get("cpu_percent"),
        "daily_calls": (st or {}).get("daily_calls"),
    }
    try:
        from super_admin import quota_guard as _qg
        pol = _qg._policy()
        report["quota_guard"] = {
            "last_event": _qg.last_event(),
            "events": _qg.recent_events(10),
            "auto_stop": bool(pol.get("auto_stop")),
            "strict_tenants": bool(pol.get("strict_tenants", True)),
            "storage_lock": bool(pol.get("storage_lock", True)),
        }
    except Exception:
        report["quota_guard"] = {}
    if current_role() == "super" and not config.get_active_tenant_id():
        nodes_list = [_safe_node_payload(n) for n in sstore.nodes() if isinstance(n, dict)]
        report["nodes"] = {
            "total": len(nodes_list),
            "online": sum(1 for n in nodes_list if n.get("status") == "online"),
            "offline": sum(1 for n in nodes_list if n.get("status") == "offline"),
            "items": nodes_list,
        }
    return jsonify(report)


@super_bp.route("/server/restart-panel", methods=["POST"])
@superadmin_required
def server_restart_panel():
    """Reload caches, restart root bot, or recycle the web panel process."""
    import threading
    body = request.get_json(force=True, silent=True) or {}
    mode = str(body.get("mode") or "cache").strip().lower()

    resmon.invalidate()
    sstore.invalidate()
    try:
        db.reload()
    except Exception:
        pass

    if mode == "bot":
        res = botsrv.restart()
        return jsonify({"ok": bool(res.get("ok")), "mode": "bot",
                        "message": res.get("message") or res.get("error") or "Root bot restarted"})

    if mode == "panel":
        def _delayed_exit():
            import time as _t
            _t.sleep(0.45)
            os._exit(0)
        threading.Thread(target=_delayed_exit, daemon=True).start()
        return jsonify({"ok": True, "mode": "panel",
                        "message": "Panel process restarting — reconnecting in ~2 seconds."})

    return jsonify({"ok": True, "mode": "cache",
                    "message": "Telemetry, store & database caches reloaded."})


# ===============================================================
# PLANS — the Super Admin's resource packages
# ===============================================================

# The two packages the Super Admin sells:
#   admin -> the ADMIN package: Telegram admin panel only, NO web panel
#   web   -> the WEB + BOT package: web admin panel + mini app + bot
# "bot" is accepted as an alias for "admin" so older rows keep working.
_PLAN_KINDS = ("admin", "web")
_PLAN_KIND_ALIAS = {"bot": "admin", "both": "web"}


def _plan_row(body: dict, existing: dict = None) -> dict:
    """Build/validate a plan row from a request body. Raises ValueError."""
    row = dict(existing or {})
    name = str(body.get("name") or row.get("name") or "").strip()[:60]
    if not name:
        raise ValueError("Plan name is required.")
    kind = str(body.get("kind") or row.get("kind") or "admin").strip().lower()
    kind = _PLAN_KIND_ALIAS.get(kind, kind)
    if kind not in _PLAN_KINDS:
        raise ValueError("Package type must be 'admin' or 'web'.")

    def _num(key, default=0, lo=0, hi=10 ** 9):
        raw = body.get(key, row.get(key, default))
        try:
            val = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number.")
        if val < lo or val > hi:
            raise ValueError(f"{key} must be between {lo} and {hi}.")
        return val

    cpu_pct = _num("cpu_pct", 0, 0, 1000)      # % of the whole machine
    ram_mb = _num("ram_mb", 0, 0, 10 ** 7)
    storage_mb = _num("storage_mb", 0, 0, 10 ** 7)
    duration = int(_num("duration_days", 30, 1, 3650))
    price = round(_num("price", 0, 0, 10 ** 7), 2)

    row.update({
        "id": str(row.get("id") or ("pl_" + _secrets.token_hex(6))),
        "name": name,
        "tier": str(body["tier"] if "tier" in body else row.get("tier", "standard")).strip()[:30],
        "kind": kind,
        "cpu_pct": cpu_pct,
        "ram_mb": ram_mb,
        "storage_mb": storage_mb,
        "duration_days": duration,
        "price": price,
        "currency": str(body.get("currency") or row.get("currency") or "USDT")[:12],
        "note": str(body["note"] if "note" in body else row.get("note", ""))[:300],
        "active": bool(body.get("active", row.get("active", True))),
        "created": float(row.get("created") or _now()),
    })
    return row


@super_bp.route("/plans", methods=["GET"])
@superadmin_required
def list_plans():
    db.reload()
    return jsonify({"ok": True, "data": list(sstore.plans())})


@super_bp.route("/plans", methods=["POST"])
@superadmin_required
def create_plan():
    body = request.get_json(force=True, silent=True) or {}
    try:
        row = _plan_row(body)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    db.reload()
    sstore.plans().append(row)
    _fast_save()
    return jsonify({"ok": True, "data": row})


@super_bp.route("/plans/<plan_id>", methods=["PUT"])
@superadmin_required
def update_plan(plan_id):
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    row = sstore.plan(plan_id)
    if not row:
        return jsonify({"ok": False, "error": "Plan not found"}), 404
    try:
        new_row = _plan_row(body, existing=row)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    row.clear()
    row.update(new_row)
    _fast_save()
    return jsonify({"ok": True, "data": row})


@super_bp.route("/plans/<plan_id>", methods=["DELETE"])
@superadmin_required
def delete_plan(plan_id):
    db.reload()
    before = len(sstore.plans())
    sstore.plans()[:] = [p for p in sstore.plans() if str(p.get("id")) != str(plan_id)]
    if len(sstore.plans()) == before:
        return jsonify({"ok": False, "error": "Plan not found"}), 404
    # Subscriptions pointing at a deleted plan become inactive by
    # definition (active_subscription() looks the plan up), but clear
    # the pointer so the UI does not show a ghost package name.
    for sub in sstore.subscriptions().values():
        if str(sub.get("plan_id")) == str(plan_id):
            sub["status"] = "revoked"
            sub["plan_name"] = ""
    _fast_save()
    return jsonify({"ok": True})


# ===============================================================
# SUBSCRIPTIONS — who holds which package, and until when
# ===============================================================

def _sub_payload(key: str, sub: dict) -> dict:
    plan = sstore.plan(sub.get("plan_id")) if sub else None
    return {
        "subject": key,
        "plan_id": str(sub.get("plan_id") or ""),
        "plan_name": str(sub.get("plan_name") or (plan or {}).get("name") or ""),
        "kind": str((plan or {}).get("kind") or ""),
        "tier": str((plan or {}).get("tier") or ""),
        "status": str(sub.get("status") or "active"),
        "starts_at": float(sub.get("starts_at") or 0),
        "expires_at": float(sub.get("expires_at") or 0),
        "by": str(sub.get("by") or ""),
        "active": bool(sub and sub.get("status") == "active"
                       and (not sub.get("expires_at")
                            or _now() <= float(sub["expires_at"]))
                       and plan and plan.get("active", True)),
        "user_id": key if key != resmon.SERVER_SUBJECT else "",
    }


@super_bp.route("/subscriptions", methods=["GET"])
@superadmin_required
def list_subscriptions():
    db.reload()
    data = [_sub_payload(k, v) for k, v in sstore.subscriptions().items()
            if isinstance(v, dict)]
    # Attach the live quota usage for the panel's own subscription.
    try:
        st = botsrv.status()
        rep = resmon.full_report(pid=(st or {}).get("pid"),
                                 cpu_percent=(st or {}).get("cpu_percent"))
    except Exception:
        rep = {}
    return jsonify({"ok": True, "data": data,
                    "resources": rep,
                    "server_subject": resmon.SERVER_SUBJECT})


@super_bp.route("/subscriptions", methods=["POST"])
@superadmin_required
def assign_subscription():
    """Create or renew a plan assignment (server panel or a client)."""
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    plan_id = str(body.get("plan_id") or "").strip()
    plan = sstore.plan(plan_id)
    if not plan:
        return jsonify({"ok": False, "error": "Plan not found"}), 404

    subject = str(body.get("subject") or resmon.SERVER_SUBJECT).strip()[:64]
    if not subject:
        subject = resmon.SERVER_SUBJECT

    now_ts = _now()
    existing = sstore.subscriptions().get(subject)
    # Renewing extends from the CURRENT expiry when it is still live,
    # so a client never loses days they already paid for.
    base = now_ts
    if existing and existing.get("status") == "active":
        exp = float(existing.get("expires_at") or 0)
        if exp > now_ts:
            base = exp
    days = int(plan.get("duration_days") or 30)
    expires = base + days * 86400

    sub = {
        "plan_id": plan["id"],
        "plan_name": plan.get("name", ""),
        "starts_at": float(existing.get("starts_at") or now_ts) if existing else now_ts,
        "expires_at": expires,
        "status": "active",
        "by": str(body.get("by") or "superadmin"),
    }
    sstore.subscriptions()[subject] = sub
    t_row = sstore.tenant(subject)
    if t_row is not None:
        t_row["package_id"] = plan["id"]
        t_row["plan_name"] = plan.get("name", "")
        t_row["kind"] = _PLAN_KIND_ALIAS.get(str(plan.get("kind") or "admin"), str(plan.get("kind") or "admin"))
        t_row["expires_at"] = expires
        t_row["sub_status"] = "active"
    _fast_save()
    resmon.invalidate()
    return jsonify({"ok": True, "data": _sub_payload(subject, sub)})


@super_bp.route("/subscriptions/<subject>", methods=["DELETE"])
@superadmin_required
def revoke_subscription(subject):
    db.reload()
    sub = sstore.subscriptions().get(str(subject))
    t_row = sstore.tenant(subject)
    if not sub and not t_row:
        return jsonify({"ok": False, "error": "No such subscription"}), 404
    if sub:
        sub["status"] = "revoked"
    if t_row is not None:
        t_row["sub_status"] = "suspended"
    _fast_save()
    resmon.invalidate()
    return jsonify({"ok": True, "data": _sub_payload(str(subject), sub or {})})


# ===============================================================
# SUPPORT — admin ↔ Super Admin chat (text, photo, video, document)
# ===============================================================

_SUPPORT_KINDS = ("text", "photo", "video", "document")
_SUPPORT_DIR = os.path.join(config.DATA_DIR, "support")


def _support_thread_for_session():
    """The thread key for the current admin caller.

    If scoped to a client tenant (/t/<tid>/admin/*), every admin operator
    for that client shares the deterministic ticket key ``tenant_<tid>``.
    """
    tid = config.get_active_tenant_id()
    if tid:
        return f"tenant_{tid}"
    key = session.get("support_thread")
    if not key:
        key = "web_" + _secrets.token_hex(6)
        session["support_thread"] = key
        session.modified = True
    return key


def _tenant_support_label(tid: str) -> str:
    t_obj = sstore.tenant(tid)
    if not t_obj:
        return f"Client {tid}"
    shop = str(t_obj.get("name") or tid).strip()
    aname = str(t_obj.get("admin_name") or "").strip()
    return f"{shop} ({aname})" if aname else shop


def _find_ticket(key: str):
    for t in sstore.support_tickets():
        if str(t.get("key")) == str(key) or str(t.get("id")) == str(key):
            return t
    return None


def _ensure_ticket(key: str, label: str = "") -> dict:
    t = _find_ticket(key)
    if t:
        if label and (not t.get("label") or str(t.get("key")).startswith("tenant_")):
            t["label"] = str(label)[:60]
        return t
    if not label and str(key).startswith("tenant_"):
        label = _tenant_support_label(str(key)[len("tenant_"):])
    t = {
        "id": "tk_" + _secrets.token_hex(6),
        "key": str(key),
        "label": str(label or key)[:60],
        "status": "open",
        "created": _now(),
        "updated": _now(),
    }
    sstore.support_tickets().append(t)
    return t


def _msg_payload(m: dict) -> dict:
    return {
        "id": str(m.get("id") or ""),
        "ticket": str(m.get("ticket") or ""),
        "from": str(m.get("from") or ""),
        "role": str(m.get("role") or "admin"),
        "kind": str(m.get("kind") or "text"),
        "text": str(m.get("text") or ""),
        "file": str(m.get("file") or ""),
        "url": (f"/admin/api/support/file/{m.get('file')}"
                if m.get("file") else ""),
        "created": float(m.get("created") or 0),
        "read": bool(m.get("read")),
    }


@super_bp.route("/support", methods=["GET"])
@login_required
def support_inbox():
    """Messages. Client/Shop admins get THEIR thread; Super Admin gets all."""
    db.reload()
    active_tid = config.get_active_tenant_id()
    is_super = (active_tid is None and current_role() == "super")
    want = request.args.get("ticket", "").strip()

    if is_super:
        # ── Super Admin ──
        if want:
            # Match either ticket id (tk_...) or ticket key (tenant_<tid> / web_...)
            t = _find_ticket(want)
            if not t and want.startswith("tenant_"):
                tid_part = want[len("tenant_"):]
                if sstore.tenant(tid_part):
                    t = _ensure_ticket(want, _tenant_support_label(tid_part))
                    _fast_save()
            if not t:
                return jsonify({"ok": False, "error": "Conversation not found"}), 404
            msgs = [m for m in sstore.support_messages()
                    if str(m.get("ticket")) == str(t.get("id"))]
            msgs.sort(key=lambda m: float(m.get("created") or 0))
            return jsonify({"ok": True, "ticket": str(t.get("id")),
                            "key": str(t.get("key")),
                            "label": str(t.get("label") or t.get("key") or ""),
                            "messages": [_msg_payload(m) for m in msgs],
                            "role": "super"})
        out = []
        for t in sstore.support_tickets():
            msgs = [m for m in sstore.support_messages()
                    if str(m.get("ticket")) == str(t.get("id"))]
            if not msgs:
                continue
            last = max(msgs, key=lambda m: float(m.get("created") or 0),
                       default=None)
            label = str(t.get("label") or "")
            tkey = str(t.get("key") or "")
            if tkey.startswith("tenant_"):
                label = _tenant_support_label(tkey[len("tenant_"):]) or label
            out.append({
                "id": str(t.get("id")),
                "key": tkey,
                "label": label,
                "status": str(t.get("status") or "open"),
                "created": float(t.get("created") or 0),
                "updated": float(t.get("updated") or 0),
                "unread": sum(1 for m in msgs
                              if not m.get("read") and m.get("role") != "super"),
                "last": _msg_payload(last) if last else None,
            })
        out.sort(key=lambda x: x["updated"], reverse=True)
        return jsonify({"ok": True, "threads": out, "role": "super"})

    # ── Client / Shop admin: their own thread ──
    key = _support_thread_for_session()
    t = _find_ticket(key)
    if not t:
        return jsonify({"ok": True, "ticket": "", "key": key,
                        "messages": [], "role": "admin", "empty": True})
    msgs = [m for m in sstore.support_messages()
            if str(m.get("ticket")) == str(t.get("id"))]
    msgs.sort(key=lambda m: float(m.get("created") or 0))
    changed = False
    for m in msgs:
        if m.get("role") == "super" and not m.get("read"):
            m["read"] = True
            changed = True
    if changed:
        _fast_save()
    return jsonify({"ok": True, "ticket": str(t.get("id")),
                    "key": key, "label": str(t.get("label") or ""),
                    "messages": [_msg_payload(m) for m in msgs],
                    "role": "admin"})


@super_bp.route("/support", methods=["POST"])
@login_required
def support_send():
    """Send a text message, or attach an already-uploaded file."""
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    active_tid = config.get_active_tenant_id()
    is_super = (active_tid is None and current_role() == "super")
    kind = str(body.get("kind") or "text").strip().lower()
    if kind not in _SUPPORT_KINDS:
        return jsonify({"ok": False, "error": "Unsupported message kind"}), 400

    text = str(body.get("text") or "")[:4000]
    fname = str(body.get("file") or "").strip()
    if kind == "text" and not text:
        return jsonify({"ok": False, "error": "Empty message"}), 400
    if kind != "text" and not fname:
        return jsonify({"ok": False, "error": "Missing file"}), 400
    if fname and (os.path.sep in fname or "/" in fname or ".." in fname):
        return jsonify({"ok": False, "error": "Bad file name"}), 400
    if fname and not os.path.isfile(os.path.join(_SUPPORT_DIR, fname)):
        return jsonify({"ok": False, "error": "File not found"}), 404

    if is_super:
        ticket_id = str(body.get("ticket") or "").strip()
        if not ticket_id:
            return jsonify({"ok": False, "error": "Pick a conversation"}), 400
        t = _find_ticket(ticket_id)
        if not t and ticket_id.startswith("tenant_"):
            tid_part = ticket_id[len("tenant_"):]
            if sstore.tenant(tid_part):
                t = _ensure_ticket(ticket_id, _tenant_support_label(tid_part))
        if not t:
            return jsonify({"ok": False, "error": "Conversation not found"}), 404
        sender, role = "super", "super"
    else:
        key = _support_thread_for_session()
        default_lbl = _tenant_support_label(active_tid) if active_tid else ""
        lbl = str(body.get("label") or default_lbl or "")[:60]
        t = _ensure_ticket(key, lbl)
        sender, role = key, "admin"

    msg = {
        "id": "ms_" + _secrets.token_hex(6),
        "ticket": str(t.get("id")),
        "from": sender,
        "role": role,
        "kind": kind,
        "text": text,
        "file": fname,
        "created": _now(),
        "read": False,
    }
    sstore.support_messages().append(msg)
    t["updated"] = msg["created"]
    if role == "admin":
        t["status"] = "open"
    _fast_save()
    return jsonify({"ok": True, "data": _msg_payload(msg)})


@super_bp.route("/support/upload", methods=["POST"])
@login_required
def support_upload():
    """Store a photo/video/document for the support chat.

    Saved under data/support/ with a generated name (never the client's
    filename), capped at 20 MB, extension allow-listed. Served back only
    to logged-in admins by /support/file/<name>.
    """
    if "file" not in request.files:
        return jsonify({"ok": False, "error": "No file"}), 400
    up = request.files["file"]
    if not up or not up.filename:
        return jsonify({"ok": False, "error": "Empty file"}), 400
    ext = os.path.splitext(up.filename)[1].lower().lstrip(".")
    allowed = {
        "jpg": "photo", "jpeg": "photo", "png": "photo", "webp": "photo",
        "gif": "photo", "mp4": "video", "mov": "video", "mkv": "video",
        "webm": "video", "3gp": "video",
        "pdf": "document", "txt": "document", "zip": "document",
        "doc": "document", "docx": "document", "csv": "document",
        "json": "document", "apk": "document",
    }
    if ext not in allowed:
        return jsonify({"ok": False,
                        "error": f".{ext} not allowed"}), 400

    # Guard file size before writing full payload to disk
    if request.content_length and request.content_length > 20 * 1024 * 1024:
        return jsonify({"ok": False, "error": "File too large (20 MB max)"}), 413

    os.makedirs(_SUPPORT_DIR, exist_ok=True)
    name = f"{allowed[ext]}_{_secrets.token_hex(10)}.{ext}"
    path = os.path.join(_SUPPORT_DIR, name)
    up.save(path)
    size = os.path.getsize(path)
    if size > 20 * 1024 * 1024:
        try:
            os.remove(path)
        except OSError:
            pass
        return jsonify({"ok": False, "error": "File too large (20 MB max)"}), 413
    return jsonify({"ok": True, "file": name, "kind": allowed[ext],
                    "url": f"/admin/api/support/file/{name}", "size": size})


@super_bp.route("/support/file/<name>", methods=["GET"])
@login_required
def support_file(name):
    """Serve a support attachment to super admin or the owning tenant admin only."""
    clean_name = os.path.basename(str(name or "")).strip()
    if not clean_name or clean_name != name or ".." in name or "/" in name or "\\" in name:
        return jsonify({"ok": False, "error": "Bad file name"}), 400
    path = os.path.join(_SUPPORT_DIR, clean_name)
    if not os.path.isfile(path):
        return jsonify({"ok": False, "error": "Not found"}), 404

    # Tenant isolation: non-super admins can only view attachments from their own thread
    from web.auth import is_super as _is_super
    if not _is_super():
        tid = config.get_active_tenant_id()
        if not tid:
            return jsonify({"ok": False, "error": "Access denied"}), 403
        sstore.invalidate()
        msgs = sstore.support_messages()
        owns_file = any(
            isinstance(m, dict)
            and (str(m.get("file") or "") == clean_name or clean_name in str(m.get("url") or ""))
            and str(m.get("ticket") or "") in (tid, f"t_{tid}")
            for m in msgs
        )
        if not owns_file:
            return jsonify({"ok": False, "error": "Access denied"}), 403

    from flask import send_file
    return send_file(path, as_attachment=False, download_name=clean_name)


@super_bp.route("/support/read", methods=["POST"])
@login_required
def support_mark_read():
    """Super Admin marks a conversation's admin messages as read."""
    body = request.get_json(force=True, silent=True) or {}
    ticket_id = str(body.get("ticket") or "").strip()
    if not ticket_id:
        return jsonify({"ok": False, "error": "Missing ticket"}), 400
    db.reload()
    changed = False
    for m in sstore.support_messages():
        if str(m.get("ticket")) == ticket_id and m.get("role") != "super":
            if not m.get("read"):
                m["read"] = True
                changed = True
    if changed:
        _fast_save()
    return jsonify({"ok": True})


# ===============================================================
# SSH KEY VAULT & VPS HOSTING — generate public keys, connect via Key/Password/Agent
# ===============================================================

def _safe_ssh_key_payload(k: dict) -> dict:
    """Return SSH key metadata + public key ONLY (never expose private_key)."""
    return {
        "id": str(k.get("id") or ""),
        "name": str(k.get("name") or ""),
        "key_type": str(k.get("key_type") or "ed25519"),
        "public_key": str(k.get("public_key") or ""),
        "fingerprint": str(k.get("fingerprint") or ""),
        "created": float(k.get("created") or 0),
    }


@super_bp.route("/ssh-keys", methods=["GET"])
@superadmin_required
def list_ssh_keys():
    db.reload()
    keys = [_safe_ssh_key_payload(k) for k in sstore.ssh_keys() if isinstance(k, dict)]
    keys.sort(key=lambda r: r.get("created") or 0, reverse=True)
    return jsonify({"ok": True, "data": keys})


@super_bp.route("/ssh-keys/generate", methods=["POST"])
@superadmin_required
def generate_ssh_key():
    """Generate a new SSH keypair so the owner can copy its Public Key into Hostinger/Unbox."""
    from super_admin import vps_ssh
    body = request.get_json(force=True, silent=True) or {}
    name = str(body.get("name") or "").strip()[:60]
    key_type = str(body.get("key_type") or "ed25519").strip().lower()
    comment = str(body.get("comment") or name or "autostore-vps").strip()[:48]
    res = vps_ssh.generate_ssh_keypair(key_type=key_type, comment=comment)
    if not res.get("ok"):
        return jsonify({"ok": False, "error": res.get("error") or "SSH key generation failed"}), 500
    if not name:
        name = f"VPS Key ({res['key_type'].upper()})"
    rec = {
        "id": "sshk_" + _secrets.token_hex(6),
        "name": name,
        "key_type": res["key_type"],
        "public_key": res["public_key"],
        "private_key": res["private_key"],
        "fingerprint": res["fingerprint"],
        "created": _now(),
    }
    sstore.ssh_keys().append(rec)
    _fast_save()
    sstore.append_audit("ssh_key.create", f"Generated {rec['key_type']} SSH key '{name}'", target=rec["id"])
    return jsonify({"ok": True, "data": _safe_ssh_key_payload(rec)})


@super_bp.route("/ssh-keys/<key_id>", methods=["DELETE"])
@superadmin_required
def delete_ssh_key(key_id):
    db.reload()
    before = len(sstore.ssh_keys())
    sstore.ssh_keys()[:] = [k for k in sstore.ssh_keys() if str(k.get("id")) != str(key_id)]
    if len(sstore.ssh_keys()) == before:
        return jsonify({"ok": False, "error": "SSH key not found"}), 404
    for n in sstore.nodes():
        if isinstance(n, dict) and str(n.get("ssh_key_id") or "") == str(key_id):
            n["ssh_key_id"] = ""
    _fast_save()
    sstore.append_audit("ssh_key.delete", f"Deleted SSH key {key_id}", target=str(key_id))
    return jsonify({"ok": True})


def _is_safe_agent_url(url: str) -> tuple[bool, str]:
    """Validate optional VPS Agent URL (http/https only, block loopback & metadata endpoints)."""
    if not url:
        return True, ""
    import ipaddress
    from urllib.parse import urlparse
    try:
        p = urlparse(url)
    except Exception:
        return False, "Invalid agent URL"
    if p.scheme not in ("http", "https") or not p.hostname:
        return False, "Agent URL must start with http:// or https://"
    host = p.hostname.lower().strip("[]")
    if host in ("localhost", "169.254.169.254", "metadata.google.internal", "metadata"):
        return False, "Blocked local/metadata endpoint"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            return False, "Blocked loopback/link-local endpoint"
    except ValueError:
        pass
    return True, ""


def _safe_node_payload(n: dict) -> dict:
    """Return VPS Hosting dictionary with secrets masked (never expose ssh/agent secrets)."""
    metrics = dict(n.get("metrics") or {})
    key_id = str(n.get("ssh_key_id") or "")
    pub_key = str(n.get("ssh_public_key") or "")
    fp = str(n.get("ssh_key_fingerprint") or "")
    if not pub_key and key_id:
        match_k = next((k for k in sstore.ssh_keys() if isinstance(k, dict) and str(k.get("id") or "") == key_id), None)
        if match_k:
            pub_key = str(match_k.get("public_key") or "")
            fp = str(match_k.get("fingerprint") or "")
    return {
        "id": str(n.get("id") or ""),
        "name": str(n.get("name") or ""),
        "host": str(n.get("host") or ""),
        "port": int(n.get("port") or 22),
        "user": str(n.get("user") or "root"),
        "os": str(n.get("os") or ""),
        "note": str(n.get("note") or ""),
        "auth_type": str(n.get("auth_type") or "both"),
        "agent_url": str(n.get("agent_url") or ""),
        "has_agent_key": bool(str(n.get("agent_key") or "").strip()),
        "has_ssh_password": bool(str(n.get("ssh_password") or "").strip()),
        "has_ssh_key": bool(str(n.get("ssh_key") or "").strip() or key_id),
        "ssh_key_id": key_id,
        "ssh_public_key": pub_key,
        "ssh_key_fingerprint": fp,
        "status": str(n.get("status") or "pending"),
        "last_seen": float(n.get("last_seen") or 0),
        "last_error": str(n.get("last_error") or ""),
        "metrics": metrics,
        "runtimes": dict(metrics.get("runtimes") or {}),
        "created": float(n.get("created") or 0),
    }


@super_bp.route("/nodes", methods=["GET"])
@superadmin_required
def list_nodes():
    db.reload()
    return jsonify({"ok": True,
                    "data": [_safe_node_payload(n) for n in sstore.nodes() if isinstance(n, dict)]})


@super_bp.route("/nodes", methods=["POST"])
@superadmin_required
def add_node():
    from super_admin import vps_ssh
    body = request.get_json(force=True, silent=True) or {}
    name = str(body.get("name") or "").strip()[:60]
    host = str(body.get("host") or "").strip().lstrip("@")[:255]
    if not name or not host:
        return jsonify({"ok": False,
                        "error": "Name and host are required"}), 400
    agent_url = str(body.get("agent_url") or "").strip()[:300]
    ok_url, url_err = _is_safe_agent_url(agent_url)
    if not ok_url:
        return jsonify({"ok": False, "error": url_err}), 400
    try:
        port = int(body.get("port") or 22)
        if not (1 <= port <= 65535):
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Port must be between 1 and 65535"}), 400

    auth_type = str(body.get("auth_type") or ("agent" if agent_url else "ssh")).strip().lower()
    if auth_type not in ("agent", "ssh", "ssh_key", "ssh_password", "both"):
        auth_type = "both"

    agent_key = str(body.get("agent_key") or "").strip()[:200]
    if not agent_key:
        agent_key = "ndkey_" + _secrets.token_hex(12)

    ssh_key_raw = str(body.get("ssh_key") or "").strip()[:8000]
    ssh_key_id = str(body.get("ssh_key_id") or "").strip()[:64]
    ssh_public_key = ""
    ssh_fp = ""
    if ssh_key_raw:
        kinfo = vps_ssh.derive_public_key_info(ssh_key_raw, comment=f"{name[:20]}-vps")
        if kinfo.get("ok"):
            ssh_public_key = kinfo.get("public_key") or ""
            ssh_fp = kinfo.get("fingerprint") or ""

    node = {
        "id": "nd_" + _secrets.token_hex(6),
        "name": name,
        "host": host,
        "port": port,
        "user": str(body.get("user") or "root")[:60],
        "os": str(body.get("os") or "")[:60],
        "note": str(body.get("note") or "")[:300],
        "auth_type": auth_type,
        "agent_url": agent_url,
        "agent_key": agent_key,
        "ssh_password": str(body.get("ssh_password") or "")[:200],
        "ssh_key": ssh_key_raw,
        "ssh_key_id": ssh_key_id,
        "ssh_public_key": ssh_public_key,
        "ssh_key_fingerprint": ssh_fp,
        "status": "pending",       # pending | online | offline
        "last_seen": 0.0,
        "last_error": "",
        "metrics": {},
        "created": _now(),
    }
    sstore.nodes().append(node)
    _fast_save()
    sstore.append_audit("node.create", f"Added VPS hosting {name} ({host}:{port})", target=node["id"])
    return jsonify({"ok": True, "data": _safe_node_payload(node)})


@super_bp.route("/nodes/<node_id>", methods=["PUT"])
@superadmin_required
def update_node(node_id):
    from super_admin import vps_ssh
    body = request.get_json(force=True, silent=True) or {}
    db.reload()
    node = next((n for n in sstore.nodes() if str(n.get("id")) == str(node_id)), None)
    if not node:
        return jsonify({"ok": False, "error": "VPS host not found"}), 404
    for field in ("name", "host", "user", "os", "note"):
        if field in body:
            node[field] = str(body.get(field) or "")[:255]
    if "agent_url" in body:
        au = str(body.get("agent_url") or "").strip()[:300]
        ok_url, url_err = _is_safe_agent_url(au)
        if not ok_url:
            return jsonify({"ok": False, "error": url_err}), 400
        node["agent_url"] = au
    if "auth_type" in body and body.get("auth_type") in ("agent", "ssh", "ssh_key", "ssh_password", "both"):
        node["auth_type"] = body["auth_type"]
    if "agent_key" in body and str(body.get("agent_key") or "").strip():
        node["agent_key"] = str(body.get("agent_key")).strip()[:200]
    if "ssh_password" in body and str(body.get("ssh_password") or "") != "":
        node["ssh_password"] = str(body.get("ssh_password"))[:200]
    if "ssh_key_id" in body:
        node["ssh_key_id"] = str(body.get("ssh_key_id") or "").strip()[:64]
    if "ssh_key" in body and str(body.get("ssh_key") or "").strip() != "":
        sk = str(body.get("ssh_key")).strip()[:8000]
        node["ssh_key"] = sk
        kinfo = vps_ssh.derive_public_key_info(sk, comment=f"{str(node.get('name') or 'vps')[:20]}-vps")
        if kinfo.get("ok"):
            node["ssh_public_key"] = kinfo.get("public_key") or ""
            node["ssh_key_fingerprint"] = kinfo.get("fingerprint") or ""
    if "port" in body:
        try:
            p = int(body.get("port") or 22)
            if not (1 <= p <= 65535):
                raise ValueError
            node["port"] = p
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Bad port"}), 400
    if "status" in body and body.get("status") in ("pending", "online", "offline"):
        node["status"] = body["status"]
    _fast_save()
    return jsonify({"ok": True, "data": _safe_node_payload(node)})


@super_bp.route("/nodes/<node_id>", methods=["DELETE"])
@superadmin_required
def delete_node(node_id):
    db.reload()
    before = len(sstore.nodes())
    sstore.nodes()[:] = [n for n in sstore.nodes() if str(n.get("id")) != str(node_id)]
    if len(sstore.nodes()) == before:
        return jsonify({"ok": False, "error": "VPS host not found"}), 404
    _fast_save()
    sstore.append_audit("node.delete", f"Removed VPS hosting {node_id}", target=str(node_id))
    return jsonify({"ok": True})


@super_bp.route("/nodes/<node_id>/test", methods=["POST"])
@superadmin_required
def test_node(node_id):
    """Probe a VPS Hosting server (TCP + HTTP Agent telemetry + real Python SSH Key/Password probe)."""
    import socket
    import time as _t
    from super_admin import vps_ssh

    node = next((n for n in sstore.nodes() if str(n.get("id")) == str(node_id)), None)
    if not node:
        return jsonify({"ok": False, "error": "VPS host not found"}), 404

    host = str(node.get("host") or "").strip()
    port = int(node.get("port") or 22)
    agent_url = str(node.get("agent_url") or "").strip().rstrip("/")
    agent_key = str(node.get("agent_key") or "").strip()

    metrics = dict(node.get("metrics") or {})
    tcp_ok = False
    latency_ms = None
    err_msgs = []

    # 1. TCP socket check
    t0 = _t.monotonic()
    try:
        with socket.create_connection((host, port), timeout=3.5):
            tcp_ok = True
            latency_ms = round((_t.monotonic() - t0) * 1000.0, 1)
    except Exception as exc:
        err_msgs.append(f"TCP {host}:{port}: {exc}")

    # 2. HTTP Hosting Agent telemetry (if configured)
    agent_ok = False
    if agent_url:
        ok_u, u_err = _is_safe_agent_url(agent_url)
        if not ok_u:
            err_msgs.append(u_err)
        else:
            try:
                import requests as _req
                a0 = _t.monotonic()
                resp = _req.get(
                    agent_url + "/stats",
                    headers={"X-Agent-Key": agent_key} if agent_key else {},
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    payload = resp.json()
                    agent_ok = True
                    latency_ms = latency_ms or round((_t.monotonic() - a0) * 1000.0, 1)
                    for k in ("cpu_pct", "cpu_cores", "ram_used_mb", "ram_total_mb",
                              "disk_used_gb", "disk_total_gb", "gpu_name", "gpu_util_pct",
                              "load_avg", "os_detected", "uptime_sec", "runtimes"):
                        if k in payload and payload[k] is not None:
                            metrics[k] = payload[k]
                    if payload.get("os_detected") and not node.get("os"):
                        node["os"] = str(payload["os_detected"])[:60]
                else:
                    err_msgs.append(f"Agent HTTP {resp.status_code}")
            except Exception as exc:
                err_msgs.append(f"Agent: {exc}")

    # 3. Pure-Python Paramiko SSH telemetry + language runtime scan (Key or Password)
    ssh_ok = False
    ssh_auth_used = ""
    creds = vps_ssh.resolve_node_ssh_creds(node)
    has_ssh_creds = bool(creds.get("private_key") or creds.get("password"))
    if not agent_ok and tcp_ok and has_ssh_creds:
        try:
            res = vps_ssh.probe_ssh_node(node, timeout=8.0)
            if res.get("ok"):
                ssh_ok = True
                ssh_auth_used = str(res.get("auth_used") or "ssh")
                for k, v in (res.get("metrics") or {}).items():
                    if v is not None:
                        metrics[k] = v
                if metrics.get("os_detected") and not node.get("os"):
                    node["os"] = str(metrics["os_detected"])[:60]
                if not latency_ms and metrics.get("latency_ms"):
                    latency_ms = metrics["latency_ms"]
        except Exception as exc:
            err_msgs.append(f"SSH: {exc}")

    if latency_ms is not None:
        metrics["latency_ms"] = latency_ms
    metrics["tcp_ok"] = tcp_ok
    metrics["agent_ok"] = agent_ok
    metrics["ssh_ok"] = ssh_ok
    if ssh_auth_used:
        metrics["ssh_auth_used"] = ssh_auth_used

    online = bool(agent_ok or ssh_ok or tcp_ok)
    node["status"] = "online" if online else "offline"
    if online:
        node["last_seen"] = _now()
        node["last_error"] = "" if (agent_ok or ssh_ok or not has_ssh_creds) else "; ".join(err_msgs)[:240]
    else:
        node["last_error"] = "; ".join(err_msgs)[:240] or "Host unreachable"
    node["metrics"] = metrics
    _fast_save()

    if online:
        via_txt = (
            "Agent connected" if agent_ok
            else (f"SSH connected ({ssh_auth_used})" if ssh_ok else "TCP port open")
        )
        msg = f"Online ({latency_ms} ms, {via_txt})"
    else:
        msg = node["last_error"]

    return jsonify({
        "ok": True,
        "online": online,
        "node": _safe_node_payload(node),
        "message": msg,
    })


@super_bp.route("/nodes/<node_id>/deploy-agent", methods=["POST"])
@superadmin_required
def deploy_node_agent(node_id):
    """Install & launch the background Hosting Agent on the VPS over SSH (Key or Password)."""
    from super_admin import vps_ssh
    node = next((n for n in sstore.nodes() if str(n.get("id")) == str(node_id)), None)
    if not node:
        return jsonify({"ok": False, "error": "VPS host not found"}), 404
    key = str(node.get("agent_key") or "").strip()
    if not key:
        key = "ndkey_" + _secrets.token_hex(12)
        node["agent_key"] = key
    body = request.get_json(force=True, silent=True) or {}
    port = int(body.get("port") or 9105)
    try:
        res = vps_ssh.deploy_agent_via_ssh(node, key, port=port)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"SSH deploy failed: {exc}"}), 502
    if not res.get("ok"):
        return jsonify({"ok": False, "error": res.get("error") or "Deploy failed"}), 502
    node["agent_url"] = res["agent_url"]
    if node.get("auth_type") == "ssh":
        node["auth_type"] = "both"
    _fast_save()
    sstore.append_audit("node.deploy_agent", f"Auto-installed Hosting Agent on {node.get('name')}", target=node_id)
    # Probe right away so runtime & telemetry populate
    return test_node(node_id)


@super_bp.route("/nodes/<node_id>/agent-script", methods=["GET"])
@superadmin_required
def node_agent_script(node_id):
    """Return a ready-to-run lightweight VPS Hosting Agent installer script."""
    from super_admin import vps_ssh
    node = next((n for n in sstore.nodes() if str(n.get("id")) == str(node_id)), None)
    if not node:
        return jsonify({"ok": False, "error": "VPS host not found"}), 404
    key = str(node.get("agent_key") or "").strip()
    if not key:
        key = "ndkey_" + _secrets.token_hex(12)
        node["agent_key"] = key
        _fast_save()
    script = vps_ssh.build_agent_script(key, port=9105)
    return jsonify({"ok": True, "agent_key": key, "port": 9105, "command": script})


@super_bp.route("/runtimes/catalog", methods=["GET"])
@superadmin_required
def runtimes_catalog():
    """Return installable programming language runtimes & stacks for VPS Hosting."""
    from super_admin import vps_ssh
    return jsonify({"ok": True, "data": vps_ssh.get_runtime_catalog()})


@super_bp.route("/nodes/<node_id>/install-runtime", methods=["POST"])
@superadmin_required
def install_node_runtime(node_id):
    """Install Node.js, Python, Java, PHP, Go, Rust, C/C++, Bun/Deno, Docker, or All Viral Stack on a VPS."""
    from super_admin import vps_ssh
    node = next((n for n in sstore.nodes() if str(n.get("id")) == str(node_id)), None)
    if not node:
        return jsonify({"ok": False, "error": "VPS host not found"}), 404
    body = request.get_json(force=True, silent=True) or {}
    runtime_id = str(body.get("runtime") or "").strip()
    if not runtime_id:
        return jsonify({"ok": False, "error": "Runtime ID is required"}), 400

    res = vps_ssh.install_runtime_on_node(node, runtime_id, timeout=240)
    if not res.get("ok"):
        return jsonify({
            "ok": False,
            "error": res.get("error") or "Runtime installation failed",
            "output": res.get("output") or "",
        }), 502

    # Re-probe node immediately so detected language badges update right away
    try:
        test_node(node_id)
        db.reload()
        node = next((n for n in sstore.nodes() if str(n.get("id")) == str(node_id)), node)
    except Exception:
        pass

    sstore.append_audit("node.install_runtime", f"Installed {res.get('label') or runtime_id} on {node.get('name')}", target=node_id)
    return jsonify({
        "ok": True,
        "message": f"{res.get('label') or runtime_id} installed successfully.",
        "output": res.get("output") or "",
        "node": _safe_node_payload(node),
        "runtimes": dict((node.get("metrics") or {}).get("runtimes") or {}),
    })


# ===============================================================
# QUOTA ENFORCEMENT — warn, strict per-tenant limits, & auto-stop
# ===============================================================

def _quota_settings() -> dict:
    db.reload()
    return db.data.setdefault("settings", {}).setdefault("quota", {})


@super_bp.route("/quota/enforce", methods=["GET"])
@login_required
def quota_enforce_get():
    """Current enforcement policy."""
    q = _quota_settings()
    ss_q = (sstore.settings() or {}).get("quota") or {}
    return jsonify({
        "ok": True,
        "auto_stop": bool(q.get("auto_stop")),
        "strict_tenants": bool(ss_q.get("strict_tenants", True)),
        "storage_lock": bool(ss_q.get("storage_lock", True)),
        "warn_only": not bool(q.get("auto_stop")),
    })


@super_bp.route("/quota/enforce", methods=["POST"])
@superadmin_required
def quota_enforce_set():
    """Configure over-quota auto-stop & strict per-tenant limits (Super Admin only)."""
    body = request.get_json(force=True, silent=True) or {}
    q = _quota_settings()
    if "auto_stop" in body:
        q["auto_stop"] = bool(body.get("auto_stop"))
    q["updated"] = _now()
    ss = sstore.settings()
    ss_q = ss.setdefault("quota", {})
    if "auto_stop" in body:
        ss_q["auto_stop"] = bool(body.get("auto_stop"))
    if "strict_tenants" in body:
        ss_q["strict_tenants"] = bool(body.get("strict_tenants"))
    else:
        ss_q.setdefault("strict_tenants", True)
    if "storage_lock" in body:
        ss_q["storage_lock"] = bool(body.get("storage_lock"))
    else:
        ss_q.setdefault("storage_lock", True)
    _save_db()
    _fast_save()
    sstore.append_audit("quota.policy", f"strict={ss_q.get('strict_tenants')} storage_lock={ss_q.get('storage_lock')} auto_stop={q.get('auto_stop')}")
    return jsonify({
        "ok": True,
        "auto_stop": bool(q.get("auto_stop")),
        "strict_tenants": bool(ss_q.get("strict_tenants", True)),
        "storage_lock": bool(ss_q.get("storage_lock", True)),
    })


@super_bp.route("/quota/enforce-now", methods=["POST"])
@superadmin_required
def quota_enforce_now():
    """Run strict tenant + server quota check immediately."""
    from super_admin import quota_guard as _qg
    res = _qg.enforce_all_tenants()
    res["root"] = check_quota_and_enforce()
    resmon.invalidate()
    return jsonify(res)


def check_quota_and_enforce():
    """Over quota? Report it, and stop the bot only if opted in."""
    try:
        st = botsrv.status()
        rep = resmon.full_report(pid=(st or {}).get("pid"),
                                 cpu_percent=(st or {}).get("cpu_percent"))
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    over = (rep.get("quota_used") or {}).get("over")
    if not over:
        return {"ok": True, "over": False}

    q = _quota_settings()
    stopped = False
    if q.get("auto_stop") and (st or {}).get("running"):
        try:
            botsrv.stop()
            resmon.invalidate()
            stopped = True
        except Exception:
            pass
    return {"ok": True, "over": True, "auto_stop": bool(q.get("auto_stop")),
            "stopped": stopped, "quota_used": rep.get("quota_used")}


# ===============================================================
# SUPER ADMIN TOKEN — set/rotate the owner key from Settings
# ===============================================================

@super_bp.route("/super-token", methods=["POST"])
@superadmin_required
def set_super_token():
    """Set or clear the Super Admin login token.

    Clearing it falls back to the ordinary admin token acting as Super
    Admin (see auth.login_role) — never leaves the panel with NO owner.
    """
    body = request.get_json(force=True, silent=True) or {}
    tok = str(body.get("token") or "").strip()
    if len(tok) < 8 and tok:
        return jsonify({"ok": False,
                        "error": "Token must be at least 8 characters"}), 400
    db.reload()
    db.data.setdefault("settings", {})["super_admin_token"] = tok
    _save_db()
    try:
        from web.installer import _set_secret, _set_config
        import config
        _set_secret("SUPER_ADMIN_TOKEN", tok)
        _set_config("SUPER_ADMIN_TOKEN", tok)
    except Exception:
        pass
    return jsonify({"ok": True, "set": bool(tok),
                    "note": ("Super Admin now requires its own token."
                             if tok else
                             "Admin token now signs in as Super Admin.")})


# ===============================================================
# CLIENT BOTS ("tenants") — the customers whose bots the Super
# Admin runs. Each one has its own Telegram token, its own data
# folder and its own package quota.
# ===============================================================

def _public_base_url() -> str:
    custom = str((sstore.settings() or {}).get("public_base_url") or "").strip().rstrip("/")
    if custom:
        return custom
    env_url = (os.environ.get("APP_URL") or "").strip().rstrip("/")
    if env_url:
        return env_url
    try:
        return request.host_url.rstrip("/")
    except RuntimeError:
        return ""


def _share_base_url() -> str:
    """Best shareable external base URL for client links.

    If owner saved a custom public domain/URL in Settings, use it.
    Otherwise, when running inside an AI Studio dev URL (`https://ais-dev-...`),
    convert to the public preview host (`https://ais-pre-...`) so external
    browsers do not hit Google's profile-restricted auth-bridge 403.
    """
    custom = str((sstore.settings() or {}).get("public_base_url") or "").strip().rstrip("/")
    if custom:
        return custom
    base = _public_base_url()
    if "://ais-dev-" in base:
        return base.replace("://ais-dev-", "://ais-pre-", 1)
    return base


def _tenant_payload(t: dict) -> dict:
    """One client row for the UI, with live status, quota, credentials, short links & custom domain."""
    from super_admin import tenants as _tn
    tid = str(t.get("id") or "")
    share_base = _share_base_url()
    _tn.ensure_credentials(tid, base_url=share_base or _public_base_url())
    st = _tn.status(tid)
    q = _tn.quota(tid)
    lim = _tn.plan_limits(tid)
    plan = sstore.plan(t.get("package_id")) or {}
    sub = sstore.subscriptions().get(tid) or {}
    kind = _tn.effective_kind(t)
    exp = float(t.get("expires_at") or sub.get("expires_at") or 0)
    sub_status = str(t.get("sub_status") or sub.get("status") or "active").lower()
    expired = bool(exp > 0 and _now() > exp)
    stats = {}
    try:
        stats = _tn.db_stats(tid)
    except Exception:
        pass
    sc = str(t.get("short_code") or tid).strip()
    cd = _tn.normalize_custom_domain(t.get("custom_domain") or "")
    short_admin_path = f"/c/{sc}"
    short_store_path = f"/s/{sc}"
    admin_path = f"/t/{tid}/admin/login"
    store_path = f"/t/{tid}/store/"
    if cd:
        share_admin_url = f"https://{cd}/admin"
        share_store_url = f"https://{cd}/"
    elif share_base:
        share_admin_url = share_base + short_admin_path
        share_store_url = share_base + short_store_path
    else:
        share_admin_url = short_admin_path
        share_store_url = short_store_path
    return {
        "id": tid,
        "name": str(t.get("name") or ""),
        "short_code": sc,
        "custom_domain": cd,
        "category": str(t.get("category") or ""),
        "note": str(t.get("note") or ""),
        "allow_terminal": bool(t.get("allow_terminal")),
        "node_id": str(t.get("node_id") or ""),
        "kind": kind,
        "package_id": str(t.get("package_id") or ""),
        "plan_name": str(t.get("plan_name") or (plan or {}).get("name") or ""),
        "plan_price": float((plan or {}).get("price") or 0),
        "telegram_token": str(t.get("telegram_token") or ""),
        "admin_token": str(t.get("admin_token") or ""),
        "admin_url": admin_path,
        "short_admin_url": short_admin_path,
        "admin_sso_url": f"/t/{tid}/admin/dashboard?sso=1",
        "store_url": store_path,
        "short_store_url": short_store_path,
        "share_base_url": share_base,
        "share_admin_url": share_admin_url,
        "share_store_url": share_store_url,
        "support_key": f"tenant_{tid}",
        "admin_telegram_id": str(t.get("admin_telegram_id") or ""),
        "admin_name": str(t.get("admin_name") or ""),
        "source": str(t.get("source") or "admin_manual"),
        "owner_saas_id": str(t.get("owner_saas_id") or ""),
        "months": int(t.get("months") or 1),
        "bot_username": str(t.get("bot_username") or ""),
        "expires_at": exp,
        "expired": expired,
        "sub_status": sub_status,
        "status": st.get("status") or str(t.get("status") or "stopped"),
        "running": bool(st.get("running")),
        "pid": st.get("pid") or 0,
        "uptime": st.get("uptime") or 0,
        "cpu_percent": st.get("cpu_percent"),
        "ram_mb": st.get("ram_mb"),
        "storage_mb": st.get("storage_mb") or 0.0,
        "cpu_limit_pct": lim.get("cpu_pct") or 0,
        "ram_limit_mb": lim.get("ram_mb") or 0,
        "storage_limit_mb": lim.get("storage_mb") or 0,
        "db_size_kb": _tn.db_size_kb(tid),
        "quota": q,
        "created": float(t.get("created") or 0),
        "last_error": str(t.get("last_error") or ""),
        "stats": stats,
    }


@super_bp.route("/tenants", methods=["GET"])
@superadmin_required
def list_tenants():
    """Every client bot with its live state and credentials."""
    from super_admin import tenants as _tn
    try:
        _tn._clear_dead_state_all()
    except Exception:
        pass
    rows = [_tenant_payload(t) for t in sstore.tenants()
            if isinstance(t, dict)]
    rows.sort(key=lambda r: r.get("created") or 0, reverse=True)
    return jsonify({"ok": True, "data": rows,
                    "plans": list(sstore.plans())})


@super_bp.route("/tenants", methods=["POST"])
@superadmin_required
def create_tenant():
    """Provision a client workspace: package, credentials, short links, custom domain, and bot workspace."""
    from super_admin import tenants as _tn
    body = request.get_json(force=True, silent=True) or {}
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        return jsonify({"ok": False, "error": "Client name is required"}), 400

    plan_id = str(body.get("package_id") or "").strip()
    plan = sstore.plan(plan_id) if plan_id else None
    raw_kind = str(body.get("kind") or (plan or {}).get("kind") or "web").strip().lower()
    kind = _PLAN_KIND_ALIAS.get(raw_kind, raw_kind)
    if kind not in _PLAN_KINDS:
        kind = "web"

    token = str(body.get("telegram_token") or "").strip()
    if token and ":" not in token:
        return jsonify({"ok": False,
                        "error": "That does not look like a bot token"}), 400

    admin_id = str(body.get("admin_telegram_id") or "").strip()
    if admin_id:
        try:
            admin_id = str(int(admin_id))
        except ValueError:
            return jsonify({"ok": False,
                            "error": "Admin id must be a number"}), 400

    raw_sc = _tn.normalize_short_code(body.get("short_code") or "")
    if raw_sc:
        ok_sc, err_sc = _tn.is_valid_short_code(raw_sc)
        if not ok_sc:
            return jsonify({"ok": False, "error": err_sc}), 400
        if _tn.is_short_code_taken(raw_sc):
            return jsonify({"ok": False, "error": f"Short code '{raw_sc}' is already used by another client"}), 409
        short_code = raw_sc
    else:
        short_code = _tn.generate_short_code(name)

    custom_domain = _tn.normalize_custom_domain(body.get("custom_domain") or "")
    if custom_domain:
        ok_dm, err_dm = _tn.is_valid_custom_domain(custom_domain)
        if not ok_dm:
            return jsonify({"ok": False, "error": err_dm}), 400
        if _tn.is_domain_taken(custom_domain):
            return jsonify({"ok": False, "error": f"Domain '{custom_domain}' is already assigned to another client"}), 409

    admin_token = str(body.get("admin_token") or "").strip()[:80]
    if not admin_token:
        admin_token = _tn.generate_admin_token()

    expires = 0.0
    if body.get("expires_at") not in (None, "", 0, "0"):
        try:
            exp_val = float(body.get("expires_at"))
            if exp_val > 0:
                expires = exp_val
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "expires_at must be a timestamp"}), 400
    if not expires and plan:
        duration = int(plan.get("duration_days") or 30)
        expires = _now() + duration * 86400

    row = {
        "id": "tn_" + _secrets.token_hex(6),
        "name": name,
        "short_code": short_code,
        "custom_domain": custom_domain,
        "kind": kind,
        "category": str(body.get("category") or "")[:60],
        "note": str(body.get("note") or "")[:500],
        "allow_terminal": bool(body.get("allow_terminal")),
        "node_id": str(body.get("node_id") or "")[:64],
        "package_id": plan_id,
        "plan_name": str((plan or {}).get("name") or ""),
        "telegram_token": token,
        "admin_token": admin_token,
        "admin_telegram_id": admin_id,
        "admin_name": str(body.get("admin_name") or "")[:60],
        "expires_at": expires,
        "sub_status": "active",
        "status": "stopped",
        "created": _now(),
        "last_error": "",
    }
    sstore.tenants().append(row)
    sstore.save()

    if plan_id:
        sstore.subscriptions()[row["id"]] = {
            "plan_id": plan_id,
            "plan_name": row["plan_name"],
            "starts_at": _now(),
            "expires_at": expires,
            "status": "active",
            "by": "superadmin",
        }
        sstore.save()

    _tn.provision(row["id"], base_url=_share_base_url())
    sstore.append_audit("tenant.create", f"Provisioned client {name} ({kind}, /c/{short_code})", target=row["id"])
    return jsonify({"ok": True, "data": _tenant_payload(row)})


@super_bp.route("/tenants/<tid>", methods=["PUT"])
@superadmin_required
def update_tenant(tid):
    """Edit a client (token, admin_token, admin id, name, package, kind, status)."""
    import threading
    from super_admin import tenants as _tn
    body = request.get_json(force=True, silent=True) or {}
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404

    prev_pkg = str(t.get("package_id") or "").strip()
    prev_tok = str(t.get("telegram_token") or "").strip()
    prev_admin_id = str(t.get("admin_telegram_id") or "").strip()
    prev_sub = str(t.get("sub_status") or "active").strip().lower()
    was_running = bool(_tn._read_pid(tid))

    if "name" in body:
        nm = str(body.get("name") or "").strip()[:60]
        if nm:
            t["name"] = nm
    if "short_code" in body:
        raw_sc = _tn.normalize_short_code(body.get("short_code") or "")
        if raw_sc:
            ok_sc, err_sc = _tn.is_valid_short_code(raw_sc)
            if not ok_sc:
                return jsonify({"ok": False, "error": err_sc}), 400
            if _tn.is_short_code_taken(raw_sc, exclude_tid=tid):
                return jsonify({"ok": False, "error": f"Short code '{raw_sc}' is already used by another client"}), 409
            t["short_code"] = raw_sc
    if "custom_domain" in body:
        cd = _tn.normalize_custom_domain(body.get("custom_domain") or "")
        if cd:
            ok_dm, err_dm = _tn.is_valid_custom_domain(cd)
            if not ok_dm:
                return jsonify({"ok": False, "error": err_dm}), 400
            if _tn.is_domain_taken(cd, exclude_tid=tid):
                return jsonify({"ok": False, "error": f"Domain '{cd}' is already assigned to another client"}), 409
        t["custom_domain"] = cd
    if "telegram_token" in body:
        tok = str(body.get("telegram_token") or "").strip()
        if tok and ":" not in tok:
            return jsonify({"ok": False,
                            "error": "That does not look like a bot token"}), 400
        t["telegram_token"] = tok
    if "admin_telegram_id" in body:
        val = str(body.get("admin_telegram_id") or "").strip()
        if val:
            try:
                val = str(int(val))
            except ValueError:
                return jsonify({"ok": False,
                                "error": "Admin id must be a number"}), 400
        t["admin_telegram_id"] = val
    if "admin_name" in body:
        t["admin_name"] = str(body.get("admin_name") or "").strip()[:60]
    if body.get("regenerate_token"):
        t["admin_token"] = _tn.generate_admin_token()
    elif "admin_token" in body:
        atok = str(body.get("admin_token") or "").strip()[:80]
        if atok:
            t["admin_token"] = atok
    if "allow_terminal" in body:
        t["allow_terminal"] = bool(body.get("allow_terminal"))
    if "node_id" in body:
        t["node_id"] = str(body.get("node_id") or "")[:64]
    if "category" in body:
        t["category"] = str(body.get("category") or "")[:60]
    if "note" in body:
        t["note"] = str(body.get("note") or "")[:500]

    has_sub_status = "sub_status" in body
    has_expires_at = "expires_at" in body
    has_kind = "kind" in body and bool(str(body.get("kind") or "").strip())

    if "package_id" in body:
        new_pkg = str(body.get("package_id") or "").strip()
        if not new_pkg:
            t["package_id"] = ""
            t["plan_name"] = ""
        else:
            plan = sstore.plan(new_pkg)
            if not plan:
                return jsonify({"ok": False, "error": "Plan not found"}), 404
            t["package_id"] = plan["id"]
            t["plan_name"] = plan.get("name", "")
            sub = sstore.subscriptions().get(tid)
            if sub is None:
                sub = {"starts_at": _now(), "by": "superadmin"}
                sstore.subscriptions()[tid] = sub
            sub["plan_id"] = plan["id"]
            sub["plan_name"] = plan.get("name", "")
            if new_pkg != prev_pkg:
                if not has_kind:
                    pk = str(plan.get("kind") or "web").strip().lower()
                    t["kind"] = _PLAN_KIND_ALIAS.get(pk, pk)
                if not has_expires_at:
                    new_exp = _now() + int(plan.get("duration_days") or 30) * 86400
                    t["expires_at"] = new_exp
                    sub["expires_at"] = new_exp
                if not has_sub_status:
                    t["sub_status"] = "active"
                    sub["status"] = "active"

    if has_sub_status:
        st_val = str(body.get("sub_status") or "").strip().lower()
        if st_val in ("active", "suspended", "revoked"):
            t["sub_status"] = st_val
            sub = sstore.subscriptions().get(tid)
            if isinstance(sub, dict):
                sub["status"] = "active" if st_val == "active" else st_val

    if has_expires_at:
        try:
            exp_val = float(body.get("expires_at") or 0)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "expires_at must be a timestamp"}), 400
        t["expires_at"] = exp_val
        sub = sstore.subscriptions().get(tid)
        if isinstance(sub, dict):
            sub["expires_at"] = exp_val

    if has_kind:
        rk = str(body.get("kind") or "").strip().lower()
        nk = _PLAN_KIND_ALIAS.get(rk, rk)
        if nk in _PLAN_KINDS:
            t["kind"] = nk

    # Clear stale "no bot token" notice once a valid token is saved
    cur_tok = str(t.get("telegram_token") or "").strip()
    if ":" in cur_tok and "no Telegram bot token" in str(t.get("last_error") or ""):
        t["last_error"] = ""

    sstore.save()
    _tn.ensure_credentials(tid, base_url=_share_base_url())
    sstore.append_audit("tenant.update", f"Updated client {t.get('name') or tid}", target=str(tid))

    new_sub = str(t.get("sub_status") or "active").strip().lower()
    new_admin_id = str(t.get("admin_telegram_id") or "").strip()
    new_pkg_id = str(t.get("package_id") or "").strip()
    restarting = False

    if was_running:
        if new_sub in ("suspended", "revoked") or not cur_tok or ":" not in cur_tok:
            try:
                _tn.stop(tid)
            except Exception:
                pass
        elif (
            cur_tok != prev_tok
            or new_admin_id != prev_admin_id
            or new_pkg_id != prev_pkg
            or (prev_sub != new_sub and new_sub == "active")
        ):
            restarting = True
            def _bg_restart(_tid=tid):
                try:
                    _tn.restart(_tid)
                except Exception:
                    pass
            threading.Thread(target=_bg_restart, daemon=True).start()

    return jsonify({"ok": True, "restarting": restarting, "data": _tenant_payload(t)})


@super_bp.route("/tenants/<tid>/renew", methods=["POST"])
@superadmin_required
def renew_tenant(tid):
    """Extend a client's active hosting period by N days (or package duration)."""
    body = request.get_json(force=True, silent=True) or {}
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    plan = sstore.plan(t.get("package_id")) if t.get("package_id") else None
    try:
        days = int(body.get("days") or (plan or {}).get("duration_days") or 30)
    except (TypeError, ValueError):
        days = 30
    days = max(1, min(3650, days))
    now_ts = _now()
    cur_exp = float(t.get("expires_at") or 0)
    base = cur_exp if cur_exp > now_ts else now_ts
    new_exp = base + days * 86400
    t["expires_at"] = new_exp
    t["sub_status"] = "active"
    sub = sstore.subscriptions().setdefault(tid, {
        "plan_id": t.get("package_id") or "",
        "plan_name": t.get("plan_name") or "",
        "starts_at": now_ts,
        "by": "superadmin",
    })
    sub["expires_at"] = new_exp
    sub["status"] = "active"
    sstore.save()
    sstore.append_audit("tenant.renew", f"Renewed {t.get('name') or tid} (+{days}d)", target=str(tid))
    return jsonify({"ok": True, "data": _tenant_payload(t)})


@super_bp.route("/tenants/<tid>/regenerate-token", methods=["POST"])
@superadmin_required
def regenerate_tenant_token(tid):
    """Rotate a client's web admin login token immediately."""
    from super_admin import tenants as _tn
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    t["admin_token"] = _tn.generate_admin_token()
    sstore.save()
    _tn.ensure_credentials(tid, base_url=_share_base_url())
    sstore.append_audit("tenant.rotate_token", f"Rotated admin token for {t.get('name') or tid}", target=str(tid))
    return jsonify({"ok": True, "data": _tenant_payload(t)})


@super_bp.route("/tenants/<tid>", methods=["DELETE"])
@superadmin_required
def delete_tenant(tid):
    """Remove a client (its bot is stopped first)."""
    from super_admin import tenants as _tn
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    try:
        _tn.stop(tid)
    except Exception:
        pass
    sstore.tenants()[:] = [x for x in sstore.tenants()
                           if str(x.get("id")) != str(tid)]
    sstore.subscriptions().pop(str(tid), None)
    tkey = f"tenant_{tid}"
    tickets = sstore.support_tickets()
    removed_ids = {str(tk.get("id") or "") for tk in tickets
                   if isinstance(tk, dict) and tk.get("key") == tkey}
    tickets[:] = [tk for tk in tickets
                  if not (isinstance(tk, dict) and tk.get("key") == tkey)]
    if removed_ids:
        msgs = sstore.support_messages()
        msgs[:] = [m for m in msgs
                   if not (isinstance(m, dict) and str(m.get("ticket") or "") in removed_ids)]
    alerts = sstore.server_alerts()
    alerts[:] = [a for a in alerts
                 if not (isinstance(a, dict) and str(a.get("target_type") or "") == "tenant" and str(a.get("target_id") or "") == str(tid))]
    sstore.save()
    # The client's own data folder (its database, logs, bot token) must
    # go too — otherwise every deleted client leaves a dead folder
    # behind forever, and the owner's disk fills up with ghosts.
    folder = ""
    try:
        folder = _tn.tenant_dir(str(tid))
    except Exception:
        folder = ""
    if folder and os.path.isdir(folder):
        import shutil
        try:
            shutil.rmtree(folder, ignore_errors=True)
        except Exception:
            pass
    sstore.append_audit("tenant.delete", f"Deleted client {t.get('name') or tid}", target=str(tid))
    return jsonify({"ok": True, "folder_removed": bool(folder)})


@super_bp.route("/tenants/<tid>/start", methods=["POST"])
@superadmin_required
def start_tenant(tid):
    """Go live: start this client's bot."""
    from super_admin import tenants as _tn
    res = _tn.start(tid)
    t = sstore.tenant(tid)
    if t and not res.get("ok"):
        t["last_error"] = str(res.get("error") or "")[:300]
        sstore.save()
    return jsonify(res)


@super_bp.route("/tenants/<tid>/stop", methods=["POST"])
@superadmin_required
def stop_tenant(tid):
    from super_admin import tenants as _tn
    return jsonify(_tn.stop(tid))


@super_bp.route("/tenants/<tid>/restart", methods=["POST"])
@superadmin_required
def restart_tenant(tid):
    from super_admin import tenants as _tn
    return jsonify(_tn.restart(tid))


@super_bp.route("/tenants/<tid>/log", methods=["GET"])
@superadmin_required
def tenant_log(tid):
    """Tail of the client's own bot.log."""
    from super_admin import tenants as _tn
    try:
        n = int(request.args.get("lines") or 80)
    except (TypeError, ValueError):
        n = 80
    return jsonify({"ok": True, "data": _tn.log_tail(tid, n)})


# ===============================================================
# INSTALL WIZARD APIs — requirements check + db import
# (accessible from /super/install in the Admin panel)
# ===============================================================

@super_bp.route("/install/requirements", methods=["GET"])
@superadmin_required
def install_requirements():
    """Check Python version and required packages."""
    import sys as _sys
    items = []
    py_ok = _sys.version_info >= (3, 10)
    items.append({
        "label": "Python 3.10 or higher",
        "detail": "Running " + ".".join(map(str, _sys.version_info[:3])),
        "ok": py_ok,
    })
    mods = [
        ("flask",             "Flask"),
        ("flask_session",     "Flask-Session"),
        ("telegram",          "python-telegram-bot"),
        ("requests",          "requests"),
        ("mysql.connector",   "mysql-connector-python"),
        ("msgspec",           "msgspec"),
        ("socks",             "PySocks"),
        ("psutil",            "psutil"),
        ("cryptography",      "cryptography"),
        ("paramiko",          "paramiko"),
    ]
    for mod, label in mods:
        try:
            __import__(mod)
            ok = True
        except Exception:
            ok = False
        items.append({"label": label, "detail": "pip package: " + mod, "ok": ok})

    # Data folder write check
    import os as _os
    data_ok = False
    try:
        _os.makedirs(config.DATA_DIR, exist_ok=True)
        data_ok = _os.access(config.DATA_DIR, _os.W_OK)
    except Exception:
        pass
    items.append({
        "label": "Data folder writable",
        "detail": config.DATA_DIR,
        "ok": data_ok,
    })

    all_ok = all(i["ok"] for i in items)
    return jsonify({"ok": True, "items": items, "all_ok": all_ok})


@super_bp.route("/install/db-import", methods=["POST"])
@superadmin_required
def install_db_import():
    """Create MySQL tables and seed default shop data."""
    cfg = {
        "host": getattr(config, "MYSQL_HOST", "localhost") or "localhost",
        "port": int(getattr(config, "MYSQL_PORT", 3306) or 3306),
        "db":   getattr(config, "MYSQL_DB", "") or "",
        "user": getattr(config, "MYSQL_USER", "") or "",
        "pass": getattr(config, "MYSQL_PASS", "") or "",
    }
    if not cfg["db"] or not cfg["user"]:
        return jsonify({"ok": False,
                        "error": "Database not configured. Go to Settings → Database and save first."}), 400
    try:
        import mysql_sync
        conn = mysql_sync.get_connection(cfg)
        try:
            mysql_sync.ensure_tables(conn)
        finally:
            conn.close()
        import copy as _copy
        from storage import EMPTY_DB
        seed = _copy.deepcopy(EMPTY_DB)
        res  = mysql_sync.full_sync(cfg, seed)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    if not res.get("ok"):
        return jsonify({"ok": False, "error": res.get("error", "Import failed")}), 500

    return jsonify({"ok": True,
                    "message": "Database tables created and default data written successfully."})


# ===============================================================
# BROADCAST — send message to all users / admins inside a bot
# ===============================================================

@super_bp.route("/tenants/<tid>/broadcast", methods=["POST"])
@superadmin_required
def tenant_broadcast(tid):
    """Broadcast a message to all users of a client bot via its bot token."""
    from super_admin import tenants as _tn
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    token = str(t.get("telegram_token") or "").strip()
    if not token or ":" not in token:
        return jsonify({"ok": False, "error": "No bot token configured for this client"}), 400

    body = request.get_json(force=True, silent=True) or {}
    text = str(body.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "Empty message"}), 400
    parse_mode = str(body.get("parse_mode") or "Markdown")
    pin = bool(body.get("pin"))
    notify = body.get("notify_recipients", True)

    # Read the client's user list from their database.json
    import json as _json
    db_path = _tn.tenant_dir(tid)
    users_path = os.path.join(db_path, "database.json")
    try:
        with open(users_path, encoding="utf-8") as fh:
            db_data = _json.load(fh)
        users = db_data.get("users", {})
        if isinstance(users, dict):
            user_ids = [int(k) for k in users.keys() if str(k).lstrip("-").isdigit()]
        else:
            user_ids = []
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Could not read client database: {exc}"}), 500

    if not user_ids:
        return jsonify({"ok": True, "sent": 0, "note": "No users found in this bot's database"})

    # Send via requests (avoid importing the full PTB stack)
    try:
        import requests as _req
    except ImportError:
        return jsonify({"ok": False, "error": "requests package not available"}), 500

    sent = 0
    errors = []
    api_base = f"https://api.telegram.org/bot{token}"

    for uid in user_ids[:5000]:  # cap at 5000 per call
        try:
            payload = {"chat_id": uid, "text": text}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if not notify:
                payload["disable_notification"] = True
            resp = _req.post(f"{api_base}/sendMessage", json=payload, timeout=8)
            if resp.status_code == 200:
                sent += 1
                if pin and resp.json().get("ok"):
                    msg_id = resp.json()["result"]["message_id"]
                    _req.post(f"{api_base}/pinChatMessage",
                              json={"chat_id": uid, "message_id": msg_id,
                                    "disable_notification": not notify}, timeout=5)
            else:
                errors.append(str(uid))
        except Exception:
            errors.append(str(uid))

    return jsonify({
        "ok": True,
        "sent": sent,
        "failed": len(errors),
        "total": len(user_ids),
    })


@super_bp.route("/tenants/<tid>/broadcast-admin", methods=["POST"])
@superadmin_required
def tenant_broadcast_admin(tid):
    """Send a message directly to this client's admin Telegram account."""
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    token = str(t.get("telegram_token") or "").strip()
    admin_id = str(t.get("admin_telegram_id") or "").strip()
    if not token or ":" not in token:
        return jsonify({"ok": False, "error": "No bot token"}), 400
    if not admin_id or not admin_id.lstrip("-").isdigit():
        return jsonify({"ok": False, "error": "No admin Telegram ID"}), 400

    body = request.get_json(force=True, silent=True) or {}
    text = str(body.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "Empty message"}), 400
    parse_mode = str(body.get("parse_mode") or "Markdown")

    try:
        import requests as _req
        payload = {"chat_id": int(admin_id), "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        resp = _req.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json=payload, timeout=10)
        if resp.status_code == 200:
            return jsonify({"ok": True, "sent": 1})
        return jsonify({"ok": False, "error": resp.json().get("description", "Telegram error")})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


# ===============================================================
# DB DOWNLOAD — download a client's database.json
# ===============================================================

@super_bp.route("/tenants/<tid>/db-download", methods=["GET"])
@superadmin_required
def tenant_db_download(tid):
    """Download a client's database.json as a file attachment."""
    from super_admin import tenants as _tn
    from flask import send_file
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    db_path = os.path.join(_tn.tenant_dir(tid), "database.json")
    if not os.path.isfile(db_path):
        return jsonify({"ok": False, "error": "No database found for this client"}), 404
    return send_file(
        db_path,
        as_attachment=True,
        download_name=f"database_{tid}.json",
        mimetype="application/json",
    )


# ===============================================================
# PLATFORM SAAS SETTINGS, DB TEST & SAFE BACKUP EXPORT
# ===============================================================

@super_bp.route("/super/platform-settings", methods=["GET"])
@superadmin_required
def platform_settings_get():
    """Return SaaS platform domain, branding, billing & quota configuration."""
    ss = sstore.settings() or {}
    billing = ss.get("billing") or {}
    quota = ss.get("quota") or {}
    agent_key = str(getattr(config, "AGENT_API_KEY", "") or "").strip()
    saas_tok = str(config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else "").strip()
    return jsonify({
        "ok": True,
        "public_base_url": str(ss.get("public_base_url") or ""),
        "effective_base_url": _share_base_url(),
        "platform_name": str(ss.get("platform_name") or getattr(config, "BOT_NAME", "AutoStore SaaS") or "AutoStore SaaS"),
        "support_tg": str(ss.get("support_tg") or getattr(config, "ADMIN_USERNAME", "") or ""),
        "support_email": str(ss.get("support_email") or ""),
        "maintenance_mode": bool(ss.get("maintenance_mode", False)),
        "maintenance_msg": str(ss.get("maintenance_msg") or ""),
        "has_agent_key": bool(agent_key),
        "has_saas_bot_token": bool(saas_tok),
        "saas_bot_username": str(ss.get("saas_bot_username") or ""),
        "deploy_mode": str(ss.get("deploy_mode") or getattr(config, "DEPLOYMENT_MODE", "saas_hosting") or "saas_hosting"),
        "billing": {
            "currency": str(billing.get("currency") or "USD"),
            "bdt_rate": float(billing.get("bdt_rate") or 122),
            "bkash": str(billing.get("bkash") or ""),
            "nagad": str(billing.get("nagad") or ""),
            "rocket": str(billing.get("rocket") or ""),
            "binance_id": str(billing.get("binance_id") or ""),
            "usdt_trc20": str(billing.get("usdt_trc20") or ""),
            "grace_days": int(billing.get("grace_days") or 3),
            "m3_disc": float(billing.get("m3_disc") or 0),
            "m6_disc": float(billing.get("m6_disc") or 0),
            "m12_disc": float(billing.get("m12_disc") or 0),
            "invoice_footer": str(billing.get("invoice_footer") or ""),
        },
        "quota": {
            "strict_tenants": bool(quota.get("strict_tenants", True)),
            "storage_lock": bool(quota.get("storage_lock", True)),
            "auto_stop": bool(_quota_settings().get("auto_stop", False)),
        },
    })


@super_bp.route("/super/platform-settings", methods=["POST"])
@superadmin_required
def platform_settings_save():
    """Save SaaS domain, branding, billing, maintenance & agent key settings."""
    body = request.get_json(force=True, silent=True) or {}
    ss = sstore.settings()

    if "public_base_url" in body:
        raw_url = str(body.get("public_base_url") or "").strip().rstrip("/")
        if raw_url:
            if not raw_url.startswith(("http://", "https://")):
                return jsonify({"ok": False, "error": "Public Base URL must start with http:// or https://"}), 400
            if len(raw_url) > 250:
                return jsonify({"ok": False, "error": "Public Base URL is too long"}), 400
        ss["public_base_url"] = raw_url

    if "platform_name" in body:
        ss["platform_name"] = str(body.get("platform_name") or "")[:80].strip()
    if "support_tg" in body:
        ss["support_tg"] = str(body.get("support_tg") or "").strip().lstrip("@")[:64]
    if "support_email" in body:
        ss["support_email"] = str(body.get("support_email") or "").strip()[:120]
    if "maintenance_mode" in body:
        ss["maintenance_mode"] = bool(body.get("maintenance_mode"))
    if "maintenance_msg" in body:
        ss["maintenance_msg"] = str(body.get("maintenance_msg") or "")[:300].strip()
    if "deploy_mode" in body:
        dm = str(body.get("deploy_mode") or "saas_hosting").strip()
        if dm in ("saas_hosting", "single_shop"):
            ss["deploy_mode"] = dm
            try:
                from web.installer import _set_config
                _set_config("DEPLOYMENT_MODE", dm)
            except Exception:
                pass

    if "saas_bot_token" in body:
        sbt = str(body.get("saas_bot_token") or "").strip()
        if sbt:
            from super_admin import saas_engine as _se
            chk = _se.verify_bot_token(sbt, for_hosting_bot=True)
            if not chk.get("ok"):
                return jsonify({"ok": False, "error": chk.get("error") or "Invalid Hosting Bot token"}), 400
            try:
                from web.installer import _set_secret
                _set_secret("SAAS_BOT_TOKEN", sbt)
            except Exception:
                pass
            ss["saas_bot_token"] = sbt
            ss["saas_bot_username"] = str(chk.get("username") or "").strip()
            try:
                config.invalidate_token_cache()
            except Exception:
                pass

    if isinstance(body.get("billing"), dict):
        b_in = body["billing"]
        b = ss.setdefault("billing", {})
        if "currency" in b_in:
            b["currency"] = str(b_in.get("currency") or "USD")[:12].upper()
        if "bdt_rate" in b_in:
            try:
                b["bdt_rate"] = max(1.0, float(b_in.get("bdt_rate") or 122))
            except (TypeError, ValueError):
                pass
        for k in ("bkash", "nagad", "rocket", "binance_id", "usdt_trc20", "invoice_footer"):
            if k in b_in:
                b[k] = str(b_in.get(k) or "")[:200].strip()
        for dk in ("m3_disc", "m6_disc", "m12_disc"):
            if dk in b_in:
                try:
                    b[dk] = max(0.0, min(80.0, float(b_in.get(dk) or 0.0)))
                except (TypeError, ValueError):
                    pass
        if "grace_days" in b_in:
            try:
                b["grace_days"] = max(0, min(60, int(b_in.get("grace_days") or 3)))
            except (TypeError, ValueError):
                pass

    if "agent_api_key" in body:
        ak = str(body.get("agent_api_key") or "").strip()
        if ak and len(ak) < 12:
            return jsonify({"ok": False, "error": "Agent API Key must be at least 12 characters"}), 400
        if ak:
            try:
                from web.installer import _set_secret, _set_config
                _set_secret("AGENT_API_KEY", ak)
                _set_config("AGENT_API_KEY", ak)
            except Exception:
                pass

    sstore.save()
    return jsonify({"ok": True, "effective_base_url": _share_base_url()})


@super_bp.route("/super/db-test", methods=["POST"])
@superadmin_required
def super_db_test():
    """Verify live MySQL connection using posted or configured credentials."""
    body = request.get_json(force=True, silent=True) or {}
    cfg = {
        "host": str(body.get("mysql_host") or getattr(config, "MYSQL_HOST", "localhost") or "localhost").strip(),
        "port": int(body.get("mysql_port") or getattr(config, "MYSQL_PORT", 3306) or 3306),
        "db":   str(body.get("mysql_db") or getattr(config, "MYSQL_DB", "") or "").strip(),
        "user": str(body.get("mysql_user") or getattr(config, "MYSQL_USER", "") or "").strip(),
        "pass": str(body.get("mysql_pass") if body.get("mysql_pass") else (getattr(config, "MYSQL_PASS", "") or "")),
    }
    if not cfg["db"] or not cfg["user"]:
        return jsonify({"ok": False, "error": "Database name and username are required"}), 400
    try:
        import mysql_sync
        conn = mysql_sync.get_connection(cfg)
        try:
            cur = conn.cursor()
            cur.execute("SELECT VERSION()")
            ver = cur.fetchone()
            cur.close()
        finally:
            conn.close()
        return jsonify({"ok": True, "version": str(ver[0] if ver else "connected")})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@super_bp.route("/super/backup", methods=["GET"])
@superadmin_required
def super_backup_download():
    """Download clean SaaS platform state JSON (VPS & admin secrets scrubbed)."""
    import copy as _copy
    import io as _io
    import json as _json
    from flask import send_file
    data = _copy.deepcopy(sstore.load())
    for nd in (data.get("nodes") or []):
        if isinstance(nd, dict):
            nd.pop("ssh_password", None)
            nd.pop("ssh_key", None)
            nd.pop("agent_key", None)
    for sk in (data.get("ssh_keys") or []):
        if isinstance(sk, dict):
            sk.pop("private_key", None)
    payload = _json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    buf = _io.BytesIO(payload)
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name="autostore_platform_backup.json",
        mimetype="application/json",
    )


@super_bp.route("/super/audit", methods=["GET"])
@superadmin_required
def super_audit_log():
    """Return recent platform security & SaaS administrative audit events."""
    return jsonify({"ok": True, "data": list(sstore.audit_log()[:60])})


# ===============================================================
# ANTI-CLONE SECURITY SHIELD & THREAT DEFENSE APIs
# ===============================================================

@super_bp.route("/super/shield", methods=["GET"])
@superadmin_required
def super_shield_get():
    from super_admin import shield
    return jsonify({"ok": True, **shield.shield_status_summary()})


@super_bp.route("/super/shield", methods=["POST"])
@superadmin_required
def super_shield_save():
    from super_admin import shield
    body = request.get_json(force=True, silent=True) or {}
    pol = shield.update_policy(body)
    sstore.append_audit(
        "shield.update",
        f"scrapers={pol['block_scrapers']} probes={pol['block_source_probes']} inspect={pol['anti_inspect']} domain_lock={pol['domain_lock']}",
    )
    return jsonify({"ok": True, **shield.shield_status_summary()})


@super_bp.route("/super/shield/ban", methods=["POST"])
@superadmin_required
def super_shield_ban():
    from super_admin import shield
    body = request.get_json(force=True, silent=True) or {}
    ok, msg = shield.ban_ip(str(body.get("ip") or ""), str(body.get("reason") or "Banned by Super Admin"))
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, **shield.shield_status_summary()})


@super_bp.route("/super/shield/unban", methods=["POST"])
@superadmin_required
def super_shield_unban():
    from super_admin import shield
    body = request.get_json(force=True, silent=True) or {}
    shield.unban_ip(str(body.get("ip") or ""))
    return jsonify({"ok": True, **shield.shield_status_summary()})


@super_bp.route("/super/shield/clear-threats", methods=["POST"])
@superadmin_required
def super_shield_clear():
    sstore.threat_log().clear()
    sstore.save()
    sstore.append_audit("shield.clear_threats", "Cleared threat defense feed")
    return jsonify({"ok": True})


@super_bp.route("/super/revenue", methods=["GET"])
@superadmin_required
def super_revenue_summary():
    """Return SaaS subscription MRR, plan breakdown, and client billing ledger."""
    from super_admin import tenants as _tn
    plans_by_id = {str(p.get("id") or ""): p for p in sstore.plans() if isinstance(p, dict)}
    now_ts = _now()
    mrr = 0.0
    expiring_value = 0.0
    total_store_sales = 0.0
    active_count = 0
    expiring_count = 0
    suspended_count = 0
    expired_count = 0
    by_plan = {}
    ledger = []

    for t in sstore.tenants():
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "")
        pid = str(t.get("package_id") or "")
        plan = plans_by_id.get(pid) or {}
        price = float(plan.get("price") or 0)
        plan_name = str(t.get("plan_name") or plan.get("name") or "Custom")
        sub_status = str(t.get("sub_status") or "active").lower()
        exp = float(t.get("expires_at") or 0)
        is_expired = bool(exp > 0 and now_ts > exp)
        days_rem = int((exp - now_ts) // 86400) if exp > 0 else None
        st = {}
        try:
            st = _tn.db_stats(tid)
        except Exception:
            pass
        sales = float(st.get("revenue") or 0)
        total_store_sales += sales

        if sub_status == "suspended":
            suspended_count += 1
        elif is_expired:
            expired_count += 1
        else:
            active_count += 1
            mrr += price
            if days_rem is not None and 0 <= days_rem <= 7:
                expiring_count += 1
                expiring_value += price

        pb = by_plan.setdefault(plan_name, {"plan": plan_name, "clients": 0, "mrr": 0.0, "price": price})
        pb["clients"] += 1
        if sub_status != "suspended" and not is_expired:
            pb["mrr"] = round(pb["mrr"] + price, 2)

        ledger.append({
            "id": tid,
            "name": str(t.get("name") or tid),
            "admin_name": str(t.get("admin_name") or ""),
            "plan_name": plan_name,
            "kind": _tn.effective_kind(t),
            "source": str(t.get("source") or "admin_manual"),
            "price": round(price, 2),
            "sub_status": sub_status,
            "expired": is_expired,
            "expires_at": exp,
            "days_left": days_rem,
            "store_sales": round(sales, 2),
            "orders": int(st.get("orders") or 0),
            "users": int(st.get("users") or 0),
        })

    ledger.sort(key=lambda r: (r["expires_at"] or 9e12))
    return jsonify({
        "ok": True,
        "summary": {
            "mrr": round(mrr, 2),
            "expiring_value": round(expiring_value, 2),
            "total_store_sales": round(total_store_sales, 2),
            "active_count": active_count,
            "expiring_count": expiring_count,
            "suspended_count": suspended_count,
            "expired_count": expired_count,
            "total_clients": len(ledger),
        },
        "by_plan": list(by_plan.values()),
        "ledger": ledger,
    })


# ===============================================================
# SERVER ALERTS — live issue detection + 1-click fixes
# ===============================================================

@super_bp.route("/super/alerts", methods=["GET"])
@superadmin_required
def super_alerts_list():
    from super_admin import alerts as _al
    if request.args.get("scan") == "1":
        return jsonify({"ok": True, **_al.scan_platform_health()})
    return jsonify({"ok": True, **_al.alerts_summary()})


@super_bp.route("/super/alerts/scan", methods=["POST"])
@superadmin_required
def super_alerts_scan():
    from super_admin import alerts as _al
    from super_admin import quota_guard as _qg
    _qg.enforce_all_tenants()
    res = _al.scan_platform_health()
    return jsonify({"ok": True, **res})


@super_bp.route("/super/alerts/<alert_id>/fix", methods=["POST"])
@superadmin_required
def super_alerts_fix(alert_id):
    from super_admin import alerts as _al
    body = request.get_json(force=True, silent=True) or {}
    action = str(body.get("action") or "resolve").strip().lower()
    if action == "test_node":
        row = next((a for a in sstore.server_alerts() if isinstance(a, dict) and a.get("id") == alert_id), None)
        if not row:
            return jsonify({"ok": False, "error": "Alert not found"}), 404
        nid = str(row.get("target_id") or "")
        resp = test_node(nid)
        data = resp.get_json(silent=True) if hasattr(resp, "get_json") else {}
        if data and data.get("online"):
            _al.auto_resolve_code("node_offline", nid)
            return jsonify({"ok": True, "message": data.get("message") or "Node is back online!", **_al.alerts_summary()})
        return jsonify({"ok": False, "error": (data or {}).get("message") or "Node still offline"})
    ok, msg = _al.apply_fix(alert_id, action)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg, **_al.alerts_summary()})


@super_bp.route("/super/alerts/clear-resolved", methods=["POST"])
@superadmin_required
def super_alerts_clear():
    from super_admin import alerts as _al
    removed = _al.clear_resolved()
    return jsonify({"ok": True, "removed": removed, **_al.alerts_summary()})



# ===============================================================
# TERMINAL — run a safe command in a client's bot directory
# ===============================================================

_TERMINAL_BLOCKED = (
    "pip", "pip3", "pip2",
    "npm", "npx", "yarn", "pnpm",
    "apt-get", "yum", "dnf", "apk", "brew", "conda",
    "wget", "curl",
    "chmod", "chown", "chgrp",
    "rm", "rmdir", "shred", "mv", "cp", "touch", "mkdir", "ln", "tee", "truncate",
    "dd", "mkfs", "fdisk", "parted",
    "shutdown", "reboot", "halt", "poweroff", "init",
    "useradd", "userdel", "usermod", "passwd", "sudo", "su",
    "crontab", "systemctl", "service", "kill", "pkill", "killall",
)


def is_terminal_cmd_blocked(cmd: str) -> bool:
    """Validate every chained command segment against unsafe/write operations."""
    import re as _re
    s = str(cmd or "").strip()
    if not s:
        return True
    low = s.lower()
    if any(tok in low for tok in ("$(", "`", ">", "<")):
        return True
    if _re.search(r'\b(install|uninstall|upgrade|remove|purge|autoremove|dist-upgrade|update)\b', low):
        return True
    if _re.search(r'\b(rm\s+-|rm\b|shred\b|mkfs\b|fdisk\b|dd\s+if=|sudo\b|su\b)\b', low):
        return True
    segments = [seg.strip() for seg in _re.split(r'\s*(?:&&|\|\||;|\|)\s*', s) if seg.strip()]
    for seg in segments:
        parts = seg.split()
        if not parts:
            continue
        prog = os.path.basename(parts[0]).lower()
        if prog in _TERMINAL_BLOCKED:
            return True
        if prog in ("apt", "apt-cache"):
            sub = parts[1].lower() if len(parts) > 1 else ""
            allowed_apt = (
                {"list", "search", "show", "policy"}
                if prog == "apt"
                else {"policy", "show", "search", "pkgnames", "stats"}
            )
            if sub not in allowed_apt:
                return True
        if prog in ("python", "python3"):
            if "-c" in parts:
                return True
    return False


@super_bp.route("/tenants/<tid>/terminal", methods=["POST"])
@superadmin_required
def tenant_terminal(tid):
    """Execute a sandboxed, pure-Python inspection command inside a client's data directory."""
    t = sstore.tenant(tid)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404

    if not t.get("allow_terminal"):
        return jsonify({"ok": False,
                        "error": "Terminal access is not enabled for this client."}), 403

    body = request.get_json(force=True, silent=True) or {}
    cmd = str(body.get("cmd") or "").strip()
    req_cwd = str(body.get("cwd") or "~").strip()

    from super_admin import workspace_sandbox as _ws
    res = _ws.exec_sandbox(tid, cmd, req_cwd)
    status_code = int(res.pop("status", 200 if res.get("ok") else 400))
    return jsonify(res), status_code


# ===============================================================
# SEPARATE HOSTING SALES BOT & SAAS QUEUE MANAGEMENT
# ===============================================================

@super_bp.route("/super/hosting-bot/status", methods=["GET"])
@superadmin_required
def super_hosting_bot_status():
    from super_admin import hosting_bot_srv, saas_engine
    st = hosting_bot_srv.status()
    prof = saas_engine.hosting_bot_profile()
    return jsonify({"ok": True, **st, **prof})


@super_bp.route("/super/hosting-bot/<action>", methods=["POST"])
@superadmin_required
def super_hosting_bot_action(action):
    from super_admin import hosting_bot_srv
    act = str(action or "").strip().lower()
    if act == "start":
        res = hosting_bot_srv.start()
    elif act == "stop":
        res = hosting_bot_srv.stop()
    elif act == "restart":
        res = hosting_bot_srv.restart()
    else:
        return jsonify({"ok": False, "error": "Invalid action"}), 400
    ok = bool(res.get("ok")) if isinstance(res, dict) else False
    msg = str((res or {}).get("message") or (res or {}).get("error") or ("Done" if ok else "Action failed"))
    status_code = 200 if ok else 400
    return jsonify({
        **hosting_bot_srv.status(),
        "ok": ok,
        "message": msg if ok else "",
        "error": "" if ok else msg,
    }), status_code


@super_bp.route("/super/hosting-bot/log", methods=["GET"])
@superadmin_required
def super_hosting_bot_log():
    from super_admin import hosting_bot_srv
    try:
        n = max(10, min(400, int(request.args.get("lines") or 120)))
    except (TypeError, ValueError):
        n = 120
    return jsonify({"ok": True, "lines": hosting_bot_srv.log_tail(n)})


@super_bp.route("/super/hosting-bot/test-token", methods=["POST"])
@superadmin_required
def super_hosting_bot_test_token():
    from super_admin import saas_engine
    body = request.get_json(force=True, silent=True) or {}
    tok = str(body.get("token") or "").strip()
    if not tok:
        return jsonify({"ok": False, "error": "Please enter a bot token to verify."}), 400
    res = saas_engine.verify_bot_token(tok, for_hosting_bot=True)
    return jsonify(res), (200 if res.get("ok") else 400)


@super_bp.route("/super/saas/overview", methods=["GET"])
@superadmin_required
def super_saas_overview():
    from super_admin import saas_engine
    return jsonify({"ok": True, **saas_engine.saas_overview_for_admin()})


@super_bp.route("/super/saas/deposits/<dep_id>/proof", methods=["GET"])
@superadmin_required
def super_saas_deposit_proof(dep_id):
    sstore.invalidate()
    row = next((d for d in sstore.saas_deposits() if isinstance(d, dict) and d.get("id") == dep_id), None)
    if not row:
        return jsonify({"ok": False, "error": "Deposit not found"}), 404
    return jsonify({"ok": True, "photo_b64": str(row.get("photo_b64") or ""), "trx_id": str(row.get("txid") or row.get("trx_id") or "")})


@super_bp.route("/super/saas/deposits/<dep_id>/<action>", methods=["POST"])
@superadmin_required
def super_saas_deposit_action(dep_id, action):
    from super_admin import saas_engine
    body = request.get_json(force=True, silent=True) or {}
    act = str(action or "").strip().lower()
    if act == "approve":
        ok, msg, row = saas_engine.approve_saas_deposit(dep_id, actor="superadmin_web")
    elif act == "reject":
        ok, msg, row = saas_engine.reject_saas_deposit(dep_id, reason=str(body.get("reason") or ""), actor="superadmin_web")
    else:
        return jsonify({"ok": False, "error": "Unknown action"}), 400
    return jsonify({"ok": ok, "message": msg, "error": "" if ok else msg, "deposit": row}), (200 if ok else 400)


@super_bp.route("/super/saas/orders/<order_id>/<action>", methods=["POST"])
@superadmin_required
def super_saas_order_action(order_id, action):
    from super_admin import saas_engine
    body = request.get_json(force=True, silent=True) or {}
    act = str(action or "").strip().lower()
    if act == "approve":
        ok, msg, payload = saas_engine.approve_saas_order(order_id, actor="superadmin_web", base_url=_share_base_url())
        return jsonify({"ok": ok, "message": msg, "error": "" if ok else msg, **(payload or {})}), (200 if ok else 400)
    elif act == "reject":
        ok, msg, row = saas_engine.reject_saas_order(order_id, reason=str(body.get("reason") or ""), actor="superadmin_web")
        return jsonify({"ok": ok, "message": msg, "error": "" if ok else msg, "order": row}), (200 if ok else 400)
    return jsonify({"ok": False, "error": "Unknown action"}), 400


# ===============================================================
# Tenant Domain Check, Invoice Preview, Renewal Reminder & Audit CSV
# ===============================================================

@super_bp.route("/super/tenants/<tid>/domain-check", methods=["GET"])
@superadmin_required
def super_tenant_domain_check(tid):
    from web import security_kit as sk
    sstore.invalidate()
    t = next((x for x in sstore.tenants() if isinstance(x, dict) and str(x.get("id") or "") == str(tid)), None)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    raw = str(request.args.get("domain") or t.get("custom_domain") or "").strip()
    res = sk.check_custom_domain_dns(raw)
    res["tenant_id"] = tid
    return jsonify(res), 200


@super_bp.route("/super/tenants/<tid>/invoice", methods=["GET"])
@superadmin_required
def super_tenant_invoice(tid):
    import html as _html
    import time as _time
    from flask import Response
    sstore.invalidate()
    t = next((x for x in sstore.tenants() if isinstance(x, dict) and str(x.get("id") or "") == str(tid)), None)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    plan = sstore.plan(t.get("package_id")) or {}
    sub = sstore.subscriptions().get(tid) or {}
    name = _html.escape(str(t.get("name") or tid))
    plan_name = _html.escape(str(t.get("plan_name") or plan.get("name") or "Standard"))
    price = float(plan.get("price") or 0.0)
    dur_days = int(plan.get("duration_days") or 30)
    exp = float(t.get("expires_at") or sub.get("expires_at") or 0)
    exp_str = _html.escape(_time.strftime("%Y-%m-%d", _time.gmtime(exp)) if exp else "—")
    issued = _html.escape(_time.strftime("%Y-%m-%d %H:%M UTC", _time.gmtime()))
    inv_no = _html.escape(f"INV-{str(tid)[-6:].upper()}-{_time.strftime('%Y%m')}")
    status = _html.escape(str(t.get("sub_status") or sub.get("status") or "active").upper())
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Invoice {inv_no}</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;margin:0;padding:32px;}}
.box{{max-width:680px;margin:0 auto;background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:32px;}}
.row{{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap;}}
table{{width:100%;border-collapse:collapse;margin-top:24px;}}
th,td{{padding:12px;border-bottom:1px solid #e2e8f0;text-align:left;font-size:14px;}}
th{{background:#f1f5f9;font-weight:600;}}
.badge{{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;background:#ede9fe;color:#5b21b6;font-weight:600;}}
.btn{{margin-top:20px;background:#673de6;color:#fff;border:0;padding:10px 18px;border-radius:8px;cursor:pointer;font-weight:600;}}
@media print{{.btn{{display:none;}}body{{background:#fff;padding:0;}}.box{{border:0;}}}}
</style></head><body><div class="box">
<div class="row"><div><h2 style="margin:0;">Subscription Invoice</h2><div style="color:#64748b;font-size:13px;">{inv_no} · Issued {issued}</div></div>
<span class="badge">{status}</span></div>
<hr style="border:0;border-top:1px solid #e2e8f0;margin:20px 0;">
<div class="row"><div><strong>Billed To:</strong><br>{name}<br><span style="color:#64748b;font-size:13px;">Workspace ID: {_html.escape(str(tid))}</span></div>
<div style="text-align:right;"><strong>Valid Until:</strong><br>{exp_str}</div></div>
<table><thead><tr><th>Description</th><th>Duration</th><th style="text-align:right;">Amount</th></tr></thead>
<tbody><tr><td>{plan_name} SaaS Plan</td><td>{dur_days} days</td><td style="text-align:right;">${price:,.2f}</td></tr>
<tr><td colspan="2" style="text-align:right;font-weight:700;">Total</td><td style="text-align:right;font-weight:700;">${price:,.2f}</td></tr></tbody></table>
<button class="btn" onclick="window.print()">Print / Save PDF</button>
</div></body></html>"""
    return Response(doc, mimetype="text/html; charset=utf-8")


@super_bp.route("/super/tenants/<tid>/send-reminder", methods=["POST"])
@superadmin_required
def super_tenant_send_reminder(tid):
    import json as _json
    import time as _time
    import urllib.request as _ureq
    sstore.invalidate()
    t = next((x for x in sstore.tenants() if isinstance(x, dict) and str(x.get("id") or "") == str(tid)), None)
    if not t:
        return jsonify({"ok": False, "error": "Client not found"}), 404
    exp = float(t.get("expires_at") or 0)
    exp_str = _time.strftime("%Y-%m-%d", _time.gmtime(exp)) if exp else "soon"
    msg = (
        f"Renewal Reminder: Your workspace '{t.get('name') or tid}' "
        f"subscription expires on {exp_str}. Please renew to avoid interruption."
    )
    delivered = False
    bot_tok = str(t.get("telegram_token") or "").strip()
    owner_chat = str(t.get("owner_tg_id") or "").strip()
    if bot_tok and owner_chat and owner_chat.isdigit():
        try:
            url = f"https://api.telegram.org/bot{bot_tok}/sendMessage"
            data = _json.dumps({"chat_id": int(owner_chat), "text": msg}).encode("utf-8")
            req = _ureq.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
            with _ureq.urlopen(req, timeout=8) as resp:
                delivered = resp.status == 200
        except Exception:
            delivered = False
    sstore.append_audit(
        "tenant.renewal_reminder",
        f"Sent renewal reminder to {t.get('name') or tid} (tg_delivered={delivered})",
        actor="superadmin_web",
        target=str(tid),
    )
    return jsonify({
        "ok": True,
        "delivered_telegram": delivered,
        "message": ("Reminder sent via Telegram and logged." if delivered else "Reminder logged (no Telegram owner ID configured for direct ping)."),
    })


@super_bp.route("/super/audit/export.csv", methods=["GET"])
@superadmin_required
def super_audit_export_csv():
    import time as _time
    from flask import Response
    from web import security_kit as sk
    sstore.invalidate()
    rows = []
    for ev in sstore.audit_log():
        if not isinstance(ev, dict):
            continue
        ts = ev.get("at") or ev.get("ts") or ev.get("time") or 0
        tstr = _time.strftime("%Y-%m-%d %H:%M:%S", _time.gmtime(float(ts))) if ts else ""
        rows.append([
            tstr,
            ev.get("action") or ev.get("event") or "",
            ev.get("actor") or "",
            ev.get("target") or "",
            ev.get("detail") or ev.get("message") or "",
        ])
    csv_text = sk.build_csv(["Time (UTC)", "Action", "Actor", "Target", "Detail"], rows)
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="super_audit.csv"'},
    )


