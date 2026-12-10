# -*- coding: utf-8 -*-
"""
web/broadcast_sender.py — deliver web broadcasts WITHOUT the bot.

Why this exists
---------------
The web panel used to only WRITE a ``queued`` row and wait for the bot's
60-second reminder loop to send it. That made every web broadcast depend
on a second process being alive and running the newer build.

The web process owns the same ``BOT_TOKEN``, so it can call the Bot API
over HTTPS itself. This module does exactly that, in a background
thread, and keeps the same row shape/counters the bot worker uses so the
Broadcast page (progress bar, retry, history) behaves identically.

Speed
-----
Telegram allows ~30 messages/second per bot. This module sends with a
ThreadPoolExecutor (up to CONCURRENT_SENDS workers) so multiple users
get their message in parallel. A token-bucket rate limiter caps actual
throughput at BROADCAST_RATE msg/s to stay safely under the Telegram
ceiling. Result: 1000 users finish in ~35s instead of 3+ minutes.

Safety
------
Two processes must never send the same row twice. Before sending, the
row is claimed with ``claimed_by = "web"`` and saved; the bot's worker
checks that field and backs off. An O_EXCL claim file prevents two web
workers sending the same row concurrently.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

import config
from storage import db
from utils import normalize_channel

API_ROOT = "https://api.telegram.org/bot%s/%s"

# ── Speed constants ───────────────────────────────────────────
# Telegram hard cap: 30 msg/s globally. We use 28 to stay safely under.
BROADCAST_RATE   = 28          # max messages per second
CONCURRENT_SENDS = 20          # parallel threads per broadcast
# Token bucket: refill this many tokens every second.
# Each send consumes one token; if the bucket is empty we pause briefly.
_BUCKET_REFILL   = BROADCAST_RATE
_BUCKET_MAX      = BROADCAST_RATE * 2   # allow a small burst

# One sender thread per broadcast id inside this web process.
_active: set = set()
_active_lock = threading.Lock()

# A web-claimed row that has not saved progress for this long is
# considered dead (Passenger recycled the worker). It is marked failed
# so the owner can press Retry instead of staring at "running".
STALE_AFTER = 15 * 60


# ── Token bucket rate limiter ─────────────────────────────────
class _RateLimiter:
    """Thread-safe token bucket for rate-limiting concurrent sends."""
    def __init__(self, rate: float, capacity: float):
        self._rate     = rate
        self._capacity = capacity
        self._tokens   = capacity
        self._last     = time.monotonic()
        self._lock     = threading.Lock()

    def acquire(self) -> None:
        """Block until one token is available."""
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self._last
                self._last = now
                self._tokens = min(
                    self._capacity,
                    self._tokens + elapsed * self._rate,
                )
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
            # Not enough tokens — sleep a tiny bit and retry
            time.sleep(0.01)


class _SendError(Exception):
    def __init__(self, message: str, *, dead: bool = False,
                 retry_after: float = 0.0):
        super().__init__(message)
        self.dead = dead
        self.retry_after = retry_after


def _token() -> str:
    return (config.get_bot_token() or "").strip()


def _claim_file(bc_id: str) -> str:
    """Atomically claim a broadcast across Passenger worker processes."""
    safe = "".join(ch for ch in str(bc_id) if ch.isalnum() or ch in "_-")[:40]
    if not safe:
        return ""
    path = os.path.join(config.get_active_data_dir(),
                        ".bc_%s.claim" % safe)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, str(time.time()).encode("ascii"))
        finally:
            os.close(fd)
        return path
    except FileExistsError:
        # A crashed worker leaves the file behind. Treat an old claim as
        # dead, exactly like a stale heartbeat.
        try:
            if time.time() - os.path.getmtime(path) > STALE_AFTER:
                os.remove(path)
                return _claim_file(bc_id)
        except OSError:
            pass
        return ""
    except OSError:
        # Read-only FS or strange permissions — fall back to in-process
        # guarding rather than blocking every broadcast.
        return path


def _release_file(path: str) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass


def _call(method: str, payload: dict) -> dict:
    """One Bot API call. Raises _SendError with a classified reason."""
    token = _token()
    if not token:
        raise _SendError("BOT_TOKEN is not configured")

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_ROOT % (token, method),
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            body = {}
        err = str(body.get("description") or exc.reason or "HTTP %s" % exc.code)
        low = err.lower()
        if exc.code == 429:
            after = 0.0
            try:
                after = float((body.get("parameters") or {}).get("retry_after") or 0)
            except (TypeError, ValueError):
                pass
            raise _SendError(err, retry_after=after or 5.0)
        dead = (
            exc.code == 403
            or "chat not found" in low
            or "bot was blocked" in low
            or "user is deactivated" in low
            or "peer_id_invalid" in low
        )
        raise _SendError(err, dead=dead)
    except Exception as exc:
        raise _SendError(str(exc))

    if not body.get("ok"):
        raise _SendError(str(body.get("description") or "unknown Telegram error"))
    return body


def _keyboard(row: dict):
    """URL buttons → inline_keyboard dict (Telegram wants full URLs)."""
    rows = []
    for btn in (row.get("buttons") or []):
        if not isinstance(btn, dict):
            continue
        label = str(btn.get("label") or "🔗 Link").strip()[:40] or "🔗 Link"
        url = str(btn.get("url") or "").strip()
        if url.startswith("t.me/"):
            url = "https://" + url
        if not url.startswith(("http://", "https://")):
            continue
        rows.append([{"text": label, "url": url}])
    return {"inline_keyboard": rows} if rows else None


def _send_one(chat_id, row: dict) -> None:
    """Send the post to one chat, with a plain-text fallback on Markdown."""
    text = str(row.get("text") or "")
    try:
        from utils import premiumize as _premiumize, strip_html as _fail_plain
        _txt, _pm = _premiumize(text, "Markdown")
        if _pm and "html" in _pm.lower():
            text, plain_body = _txt, _fail_plain(_txt)
        else:
            plain_body = _txt
        _pm_used = _pm or "Markdown"
    except Exception:
        _pm_used = "Markdown"
        plain_body = text
    photo = str(row.get("photo") or "").strip()
    kb = _keyboard(row)
    base = {"chat_id": chat_id}
    if kb:
        base["reply_markup"] = kb

    if photo:
        payload = dict(base, photo=photo, caption=text[:1024],
                       parse_mode=_pm_used)
        try:
            _call("sendPhoto", payload)
            return
        except _SendError as exc:
            low = str(exc).lower()
            if exc.dead or exc.retry_after:
                raise
            if "parse" in low or "caption" in low:
                payload["caption"] = plain_body[:1024]
                payload.pop("parse_mode", None)
                _call("sendPhoto", payload)
                return
            # The image itself was rejected (expired file_id, unreachable
            # URL, wrong type). A text-only post is far better than sending
            # NOTHING to every single user — fall through to sendMessage.

    payload = dict(base, text=text, parse_mode=_pm_used)
    try:
        _call("sendMessage", payload)
    except _SendError as exc:
        if exc.dead or "parse" not in str(exc).lower():
            raise
        payload["text"] = plain_body
        payload.pop("parse_mode", None)
        _call("sendMessage", payload)


def _save_progress(row: dict, done: int, failed_ids: list,
                   dead_ids: list) -> None:
    row["done"] = done
    row["failed"] = len(failed_ids)
    row["dead"] = len(dead_ids)
    row["failed_ids"] = list(failed_ids)
    row["dead_ids"] = list(dead_ids)
    row["heartbeat"] = time.time()
    try:
        db._sync_save()
    except Exception:
        pass


def _run_one(bc_id: str, retry_only: bool = False) -> None:
    claim_path = ""
    try:
        db.reload()
        row = db.broadcast(bc_id)
        if not row:
            return

        status = row.get("status")
        if status == "running" and row.get("claimed_by") != "web":
            # The bot (or another web thread) already owns this row.
            return
        if not retry_only and status not in ("queued", "failed", "running"):
            return

        claim_path = _claim_file(bc_id)
        if not claim_path:
            return   # another web worker is already sending this row

        send_to = str(row.get("send_to") or "users").strip().lower()
        if send_to not in ("users", "channel", "both"):
            send_to = "users"
        to_users = send_to in ("users", "both")
        to_channel = send_to in ("channel", "both")

        if retry_only:
            targets = [int(u) for u in (row.get("failed_ids") or [])] if to_users else []
        else:
            targets = [int(u) for u in (row.get("targets") or [])] if to_users else []

        dead_ids: list = list(row.get("dead_ids") or []) if not retry_only else []
        failed_ids: list = []

        # Claim the row so the bot's queue loop leaves it alone.
        row["status"] = "running"
        row["claimed_by"] = "web"
        row["claimed_at"] = time.time()
        row["heartbeat"] = time.time()
        row["started"] = time.time()
        row["done"] = 0
        row["failed"] = 0
        row["dead"] = len(dead_ids)
        row["failed_ids"] = []
        row["dead_ids"] = dead_ids
        db._sync_save()

        # ── Concurrent sending with token-bucket rate limiter ──────
        # Each user is submitted to a thread pool. The rate limiter
        # ensures we never exceed BROADCAST_RATE msg/s regardless of
        # how many threads are running.
        done = 0
        last_save = time.time()
        limiter = _RateLimiter(rate=_BUCKET_REFILL, capacity=_BUCKET_MAX)
        done_lock = threading.Lock()
        results: dict = {}   # uid -> "ok" | "dead" | "fail"

        def _send_with_rate(uid: int) -> tuple[int, str]:
            """Acquire a rate-limit token, then send. Returns (uid, result)."""
            limiter.acquire()
            try:
                _send_one(uid, row)
                return (uid, "ok")
            except _SendError as exc:
                if exc.retry_after:
                    # FloodWait — sleep exactly as long as Telegram asks,
                    # then try once more.
                    time.sleep(min(exc.retry_after, 60.0) + 0.5)
                    try:
                        limiter.acquire()
                        _send_one(uid, row)
                        return (uid, "ok")
                    except _SendError as exc2:
                        return (uid, "dead" if exc2.dead else "fail")
                return (uid, "dead" if exc.dead else "fail")
            except Exception:
                return (uid, "fail")

        with ThreadPoolExecutor(max_workers=CONCURRENT_SENDS) as pool:
            futures = {pool.submit(_send_with_rate, uid): uid
                       for uid in targets}
            for fut in as_completed(futures):
                uid, result = fut.result()
                with done_lock:
                    if result == "ok":
                        done += 1
                    elif result == "dead":
                        dead_ids.append(uid)
                    else:
                        failed_ids.append(uid)
                    row["done"]   = done
                    row["failed"] = len(failed_ids)
                    row["dead"]   = len(dead_ids)
                    row["heartbeat"] = time.time()
                    # Save progress every 2 s so the UI refreshes live.
                    now_t = time.time()
                    if now_t - last_save >= 2.0:
                        last_save = now_t
                        _save_progress(row, done, failed_ids, dead_ids)

        # ---- optional channel copy ----------------------------------
        chan_sent = 0
        if to_channel:
            target = db.setting("history_channel")
            chat = normalize_channel(target, fallback=0) if target else 0
            if chat:
                try:
                    _send_one(chat, row)
                    chan_sent = 1
                except Exception:
                    pass

        if dead_ids:
            try:
                db.prune_unreachable(dead_ids)
            except Exception:
                pass

        row["status"] = "done"
        row["finished"] = time.time()
        row["done"] = done
        row["failed"] = len(failed_ids)
        row["dead"] = len(dead_ids)
        row["channels"] = chan_sent
        row["failed_ids"] = failed_ids
        row["dead_ids"] = dead_ids
        row["claimed_by"] = ""
        db._sync_save()

        # Tell the owner it finished (the bot used to do this).
        admin_id = row.get("admin_id")
        if admin_id:
            lines = ["📢 *Broadcast finished!*", "━━━━━━━━━━━━━━━━━━"]
            lines.append(f"✅ sent: *{done}*")
            if failed_ids:
                lines.append(f"⚠️ failed: *{len(failed_ids)}*")
            if dead_ids:
                lines.append(f"⛔️ blocked/deleted: *{len(dead_ids)}*")
            lines.append(f"📡 Channel: *{chan_sent}*")
            try:
                _call("sendMessage", {
                    "chat_id": int(admin_id),
                    "text": "\n".join(lines),
                    "parse_mode": "Markdown",
                })
            except Exception:
                pass

    except Exception:
        # A crash must never leave a row stuck on "running" forever.
        try:
            db.reload()
            row = db.broadcast(bc_id)
            if row and row.get("claimed_by") == "web":
                row["status"] = "failed"
                row["finished"] = time.time()
                row["claimed_by"] = ""
                db._sync_save()
        except Exception:
            pass
    finally:
        _release_file(claim_path)
        with _active_lock:
            _active.discard(bc_id)


def start(bc_id: str = "", retry_only: bool = False) -> bool:
    """Kick a background sender for one row (or every queued row)."""
    if not _token():
        return False

    if bc_id:
        ids = [bc_id]
    else:
        try:
            db.reload()
        except Exception:
            pass
        ids = [r.get("id") for r in db.pending_broadcasts() if r.get("id")]

    started = False
    for i in ids:
        with _active_lock:
            if i in _active:
                continue
            _active.add(i)
        import contextvars as _cv
        ctx = _cv.copy_context()
        threading.Thread(
            target=lambda _i=i, _r=retry_only, _c=ctx: _c.run(_run_one, _i, _r),
            daemon=True,
        ).start()
        started = True
    return started


def resume_stale() -> None:
    """Recover rows a dead web worker left on ``running``.

    Called from the Broadcast page GET. A row claimed by the web whose
    heartbeat is older than STALE_AFTER is marked failed (never re-sent
    blindly — that would duplicate messages). The owner can then press
    Retry, which only targets the recorded failures.
    """
    try:
        db.reload()
    except Exception:
        return
    now_t = time.time()
    changed = False
    for row in db.broadcasts:
        if (row.get("status") == "running"
                and row.get("claimed_by") == "web"):
            beat = float(row.get("heartbeat") or row.get("claimed_at") or 0)
            if beat and now_t - beat > STALE_AFTER:
                row["status"] = "failed"
                row["finished"] = now_t
                row["claimed_by"] = ""
                changed = True
    if changed:
        try:
            db._sync_save()
        except Exception:
            pass
