# -*- coding: utf-8 -*-
"""
backups.py — full A-to-Z backup engine shared by the bot and the web panel.

What is backed up (everything needed to fully restore the shop):
  * data/database.json          — the main database (users, orders, products…)
  * data/.secrets               — bot token, admin web token, SMS secret
  * data/.web_secret            — Flask session secret
  * data/.install_state.json    — installer completion flag
  * config.py                   — all static configuration / category definitions

What is NOT backed up (safe to omit):
  * bot.log            — runtime log, not needed for recovery
  * Python source files — the code itself lives in your repo/deployment
  * APK builds         — reproducible from source

Recovery is one tap: every shipped backup is tracked (file_id +
message_id) and restore downloads it back, extracts all files to their
original paths, and re-seeds the live database instance.

Both processes talk to Telegram the same way: whatever `bot` object is
handed in (the live PTB bot inside the bot process, a short-lived
telegram.Bot in the Flask process) must expose the awaited methods
send_document / delete_message / get_file.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import zipfile

from telegram.error import TelegramError

# Local temp zip prefix — prune_local_leftovers() sweeps anything left.
TMP_PREFIX = "autoshop-backup-"

# Files included in every backup, relative to BASE_DIR.
# Entries are (archive_name, real_path).  Missing files are skipped
# silently so a first-run backup (before install) still works.
def _backup_manifest() -> list[tuple[str, str]]:
    """Return [(archive_name, absolute_path), ...] for every file to back up."""
    from config import BASE_DIR, DATA_DIR
    return [
        ("database.json",         os.path.join(DATA_DIR, "database.json")),
        ("data/.secrets",         os.path.join(DATA_DIR, ".secrets")),
        ("data/.web_secret",      os.path.join(DATA_DIR, ".web_secret")),
        ("data/.install_state.json", os.path.join(DATA_DIR, ".install_state.json")),
        ("config.py",             os.path.join(BASE_DIR, "config.py")),
    ]


# ---------------------------------------------------------------
# local zip handling — never leave files behind
# ---------------------------------------------------------------
def make_backup_zip() -> str:
    """Bundle all critical files into a compressed temp zip.

    The archive always contains database.json at the root plus
    everything else in _backup_manifest().  Caller must delete the zip.
    """
    fd, path = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".zip")
    os.close(fd)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arc_name, real_path in _backup_manifest():
            if os.path.isfile(real_path):
                zf.write(real_path, arc_name)
    return path


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def prune_local_leftovers() -> int:
    """Delete stray backup zips from crashed runs (temp + data dirs).

    A crash between make_backup_zip() and the finally-block used to
    leave the zip on the server forever. This sweep makes that
    impossible to accumulate — called after every backup and on the
    hourly tick.
    """
    from config import DATA_DIR

    removed = 0
    cutoff = time.time() - 3600   # only files old enough to be abandoned
    for folder in (tempfile.gettempdir(), DATA_DIR):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not (name.startswith(TMP_PREFIX) and name.endswith(".zip")):
                continue
            path = os.path.join(folder, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    removed += 1
            except OSError:
                pass
    return removed


# ---------------------------------------------------------------
# settings helpers
# ---------------------------------------------------------------
def backup_settings(db) -> dict:
    s = db.settings
    try:
        interval = max(1, min(int(s.get("backup_interval_hours", 24) or 24), 168))
    except (TypeError, ValueError):
        interval = 24
    try:
        keep = max(1, min(30, int(s.get("backup_keep", 7) or 7)))
    except (TypeError, ValueError):
        keep = 7
    try:
        last = int(s.get("backup_last", 0) or 0)
    except (TypeError, ValueError):
        last = 0
    return {
        "enabled": bool(s.get("backup_enabled", True)),
        "chat": str(s.get("backup_chat", "") or ""),
        "interval_hours": interval,
        "keep": keep,
        "last": last,
    }


def normalize_chat(text: str) -> str:
    """Accept @name / t.me/name / bare name / numeric id and normalise.

    Invite-links (t.me/+hash) are refused by returning them unchanged —
    a bot can only POST into a chat it knows by @username or numeric id.
    """
    t = (text or "").strip()
    if not t:
        return ""
    low = t.lower()
    if "t.me/" in low:
        t = t[low.index("t.me/") + 5:].strip().strip("/")
        if t.startswith("+"):
            return t          # invite hash — let the caller refuse it
    if t.lstrip("-").isdigit():
        return t
    if not t.startswith("@"):
        t = "@" + t.lstrip("@")
    return t


# ---------------------------------------------------------------
# the two operations
# ---------------------------------------------------------------
async def run_backup(bot, db, chat: str, keep: int = 7,
                     note: str = "") -> dict:
    """Zip ALL critical files, post to `chat`, prune old copies, clean up.

    The backup zip contains:
      • database.json       (users, products, orders, settings, …)
      • data/.secrets       (bot token, admin token, SMS secret)
      • data/.web_secret    (Flask session key)
      • data/.install_state.json
      • config.py           (category definitions, static config)

    Returns {"ok": True, "size": bytes, "pruned": n} or
    {"ok": False, "error": reason}. The local zip is ALWAYS deleted.
    """
    path = None
    try:
        path = make_backup_zip()
        size = os.path.getsize(path)
        users   = len(db.data.get("users") or {})
        orders  = len(db.data.get("orders") or [])
        products = len(db.data.get("products") or [])
        cats    = len(db.data.get("categories") or [])
        caption = (
            "☁️ *AutoStore Full Backup* (A→Z)\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "📦 সাইজ: *%.1f KB*\n"
            "👥 ইউজার: %d  •  🧾 অর্ডার: %d\n"
            "🛒 প্রোডাক্ট: %d  •  📂 ক্যাটাগরি: %d\n"
            "🕒 %s\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "✅ database • secrets • config সব backup হয়েছে%s"
            % (size / 1024.0, users, orders, products, cats,
               time.strftime("%Y-%m-%d %H:%M:%S"),
               ("\n📝 " + note) if note else "")
        )
        from utils import premiumize as _premiumize
        _cap, _pm = _premiumize(caption, "Markdown")
        with open(path, "rb") as fh:
            msg = await bot.send_document(
                chat_id=chat,
                document=fh,
                filename="autostore-fullbackup-%s.zip"
                         % time.strftime("%Y%m%d-%H%M%S"),
                caption=_cap,
                parse_mode=_pm or "Markdown",
            )
        entry = {
            "time": int(time.time()),
            "chat": str(chat),
            "message_id": getattr(msg, "message_id", 0),
            "file_id": msg.document.file_id if getattr(msg, "document", None) else "",
            "size": int(size),
            "full": True,   # marks this as a full A-to-Z backup
        }
        rows = db.data.setdefault("backups", [])
        rows.append(entry)
        pruned = await prune_old(bot, db, keep)
        db.data["settings"]["backup_last"] = int(time.time())
        await db.save()
        return {"ok": True, "size": int(size), "pruned": pruned,
                "entry": entry}
    except TelegramError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:   # disk full, unreadable db, ...
        return {"ok": False, "error": str(exc)}
    finally:
        if path:
            _remove(path)      # hosting disk never keeps a backup file


async def prune_old(bot, db, keep: int) -> int:
    """Keep only the NEWEST `keep` backups in the chat; delete the rest.

    The tracked list is oldest-first, so the head holds the messages to
    remove. A failed delete (already gone, rights revoked) still frees
    the local tracking slot — the channel copy just lingers there.
    """
    rows = db.data.get("backups")
    if not isinstance(rows, list):
        db.data["backups"] = rows = []
    keep = max(1, int(keep or 7))
    removed = 0
    while len(rows) > keep:
        old = rows.pop(0)
        try:
            await bot.delete_message(chat_id=old.get("chat"),
                                     message_id=old.get("message_id"))
        except Exception:
            pass
        removed += 1
    return removed


async def restore_backup(bot, db, entry: dict) -> dict:
    """Download a tracked backup and restore ALL files from it.

    Recovery steps:
      1. Download the zip from Telegram.
      2. Validate it contains a parseable database.json.
      3. Keep a single pre-restore snapshot (database.json.pre-restore)
         for instant undo.
      4. Extract ALL known files (database.json, .secrets, config.py,
         etc.) back to their original paths.
      5. Reload the live database instance so the bot sees the new data
         immediately without a restart.

    Returns {"ok": True, ...} or {"ok": False, "error": reason}.
    """
    from config import BASE_DIR, DATA_DIR

    target_db  = os.path.join(DATA_DIR, "database.json")
    tmp_zip    = target_db + ".restore.zip"
    try:
        tg_file = await bot.get_file(entry["file_id"])
        await tg_file.download_to_drive(custom_path=tmp_zip)

        with zipfile.ZipFile(tmp_zip) as zf:
            names_in_zip = zf.namelist()

            # ---- validate the database before touching any file ----
            if "database.json" not in names_in_zip:
                raise ValueError("Backup zip does not contain database.json")
            raw_db = zf.read("database.json")
            parsed = json.loads(raw_db.decode("utf-8"))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("users"), dict):
                raise ValueError("ফাইলটি বৈধ AutoStore ডাটাবেজ নয়")

            # ---- keep a pre-restore snapshot for undo ----
            try:
                import shutil
                shutil.copy2(target_db, target_db + ".pre-restore")
            except OSError:
                pass

            # ---- restore every known file from the archive ----
            _arc_to_real = {
                "database.json":         target_db,
                "data/.secrets":         os.path.join(DATA_DIR, ".secrets"),
                "data/.web_secret":      os.path.join(DATA_DIR, ".web_secret"),
                "data/.install_state.json": os.path.join(DATA_DIR, ".install_state.json"),
                "config.py":             os.path.join(BASE_DIR, "config.py"),
            }
            restored_files = []
            for arc_name, real_path in _arc_to_real.items():
                if arc_name not in names_in_zip:
                    continue
                os.makedirs(os.path.dirname(real_path), exist_ok=True)
                data_bytes = zf.read(arc_name)
                # Write atomically using a temp file + os.replace
                tmp_out = real_path + ".restoring"
                with open(tmp_out, "wb") as fh:
                    fh.write(data_bytes)
                os.replace(tmp_out, real_path)
                restored_files.append(arc_name)

        # ---- reload the live database instance ----
        db.reload()
        # Reset _settings_at_load so the first save after restore does
        # NOT merge-overwrite the restored settings with stale old ones.
        try:
            import copy as _copy
            db._settings_at_load = _copy.deepcopy(db.data.get("settings") or {})
        except Exception:
            pass

        return {
            "ok": True,
            "users":    len(parsed.get("users") or {}),
            "orders":   len(parsed.get("orders") or []),
            "products": len(parsed.get("products") or []),
            "restored_files": restored_files,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        _remove(tmp_zip)


