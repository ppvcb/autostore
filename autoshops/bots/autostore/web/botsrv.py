# -*- coding: utf-8 -*-
"""
web/botsrv.py — Start / Stop / Restart the Telegram bot from the
WEB admin panel, so the terminal is never required.

The web app (Passenger) runs as the same account that owns the project
folder, so it can spawn bot.py detached exactly like scripts/start.sh
and scripts/keepalive.sh do. The web panel process never polls Telegram
itself — it only launches/kills the separate bot.py process.

Start   : detached (start_new_session / CREATE_NEW_PROCESS_GROUP) so
          Passenger recycles never take the bot down with them.
Stop    : SIGTERM (taskkill on Windows), then SIGKILL after a grace
          period; stale bot.pid / bot.lock files are cleared so the next
          start (or cron keepalive) cannot believe a ghost is running.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import json as _json
import threading
import time

_BOT_LOCK = threading.RLock()

PRODUCT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_DIR = os.path.dirname(os.path.dirname(PRODUCT_DIR))
DATA_DIR = os.path.abspath(
    os.environ.get("AUTOSTORE_DATA_DIR", "").strip()
    or os.path.join(PROJECT_DIR, "data")
)
BOT_SCRIPT = os.path.join(PRODUCT_DIR, "core", "bot.py")
PID_FILE = os.path.join(DATA_DIR, "bot.pid")
LOCK_FILE = os.path.join(DATA_DIR, "bot.lock")
LOG_FILE = os.path.join(DATA_DIR, "bot.log")
STARTED_AT_FILE = os.path.join(DATA_DIR, "bot.started_at")
WANTED_FILE = os.path.join(DATA_DIR, "bot.wanted")
STOPPED_FILE = os.path.join(DATA_DIR, "bot.stopped")


def is_wanted() -> bool:
    """True if the root bot should stay alive 24/7 (configured & not stopped, or wanted)."""
    if os.environ.get("AUTOSTORE_AUTO_START_BOT", "").strip() == "1":
        return True
    if os.path.exists(WANTED_FILE):
        return True
    if os.path.exists(STOPPED_FILE):
        return False
    try:
        sys.path.insert(0, os.path.join(PRODUCT_DIR, "core"))
        import config as _cfg
        tok = str(_cfg.get_active_bot_token() or "").strip()
        if tok and ":" in tok and "PUT_YOUR" not in tok.upper():
            return True
    except Exception:
        pass
    return False


def trim_log_if_large(max_bytes: int = 4 * 1024 * 1024, keep_bytes: int = 1024 * 1024) -> int:
    """Truncate older lines of bot.log if it grows past max_bytes."""
    try:
        if not os.path.isfile(LOG_FILE):
            return 0
        sz = os.path.getsize(LOG_FILE)
        if sz <= max_bytes:
            return 0
        with open(LOG_FILE, "rb") as fh:
            fh.seek(max(0, sz - keep_bytes))
            tail = fh.read()
        nl = tail.find(b"\n")
        if nl != -1 and nl + 1 < len(tail):
            tail = tail[nl + 1:]
        tmp = f"{LOG_FILE}.{os.getpid()}.trim"
        with open(tmp, "wb") as fh:
            fh.write(tail)
        os.replace(tmp, LOG_FILE)
        return max(0, sz - len(tail))
    except OSError:
        return 0


# ---------------------------------------------------------------
#  process helpers
# ---------------------------------------------------------------
def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            # BYTES on purpose: a console codepage Python cannot decode
            # must not make a LIVE bot look dead (duplicate instance).
            out = subprocess.run(
                ["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                capture_output=True, timeout=10,
            ).stdout or b""
        except Exception:
            return False
        return str(pid).encode("ascii", "ignore") in out
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_pid_file():
    try:
        with open(PID_FILE, "r", encoding="utf-8") as fh:
            pid = int((fh.read() or "0").strip() or 0)
        return pid or None
    except (OSError, ValueError):
        return None


def _lock_pid():
    """PID recorded in bot.lock (written by bot.py itself)."""
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as fh:
            pid = int((fh.read() or "0").strip() or 0)
        return pid or None
    except (OSError, ValueError):
        return None


def _same_tenant_env(pid: int) -> bool:
    """Ensure pgrep only matches the root bot (or matching tenant), never unrelated client bots."""
    want_tenant = os.environ.get("AUTOSTORE_TENANT", "").strip()
    if os.name != "nt":
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                raw = fh.read()
            pid_tenant = ""
            for chunk in raw.split(b"\x00"):
                if chunk.startswith(b"AUTOSTORE_TENANT="):
                    pid_tenant = chunk.split(b"=", 1)[1].decode("utf-8", "ignore").strip()
                    break
            return pid_tenant == want_tenant
        except OSError:
            pass
    return True


def _pgrep_pids():
    """Every running bot.py process matching this workspace (POSIX only)."""
    if os.name == "nt":
        return []
    found = []
    me = os.getpid()
    for pattern in ("python.*" + BOT_SCRIPT, "python.*bot[.]py"):
        try:
            res = subprocess.run(["pgrep", "-f", pattern],
                                 capture_output=True, text=True, timeout=6)
        except Exception:
            continue
        for tok in (res.stdout or "").split():
            if tok.strip().isdigit():
                pid = int(tok.strip())
                if pid and pid != me and pid not in found and _same_tenant_env(pid):
                    found.append(pid)
    return found


def _candidate_pids():
    """Every pid that might be the bot: the two files first, then the OS."""
    pids = []
    for pid in (_read_pid_file(), _lock_pid()):
        if pid and pid not in pids:
            pids.append(pid)
    for pid in _pgrep_pids():
        if pid not in pids:
            pids.append(pid)
    return pids


def find_running():
    """Every LIVE bot process (there should be exactly one).

    This is what lets the panel find a bot that was started by the
    keep-alive cron or in a terminal -- and therefore stop it.
    """
    return [pid for pid in _candidate_pids() if _alive(pid)]


def current_pid():
    """PID of the live bot.py process, or None.

    Checks bot.pid FIRST, then bot.lock, then asks the OS: a bot started
    outside the panel only leaves the lock, and the cron may leave a
    stale pid file behind.
    """
    running = find_running()
    return running[0] if running else None


def started_outside_panel() -> bool:
    """True when the live bot was NOT started by this panel.

    The panel writes the child pid into bot.pid AND stamps
    bot.started_at when IT starts a bot. A bot the keep-alive cron (or a
    terminal) started leaves no such stamp, so the owner is told where
    the running bot came from -- and that Stop can still end it.
    """
    running = find_running()
    if not running:
        return False
    panel_pid = _read_pid_file()
    stamped = os.path.exists(STARTED_AT_FILE)
    if panel_pid and panel_pid in running and stamped:
        return False          # the panel started this one
    return True
def _clear_stale_state():
    """Remove pid/lock files whose process is gone (both may be stale).

    A file whose PID is still ALIVE is never deleted — that is the live
    single-instance lock, not garbage.
    """
    for path in (PID_FILE, LOCK_FILE, STARTED_AT_FILE):
        try:
            if not os.path.exists(path):
                continue
            if path in (PID_FILE, LOCK_FILE):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        pid = int((fh.read() or "0").strip() or 0)
                except (OSError, ValueError):
                    pid = 0
                if pid and _alive(pid):
                    continue        # holder is alive — keep the file
            os.remove(path)
        except OSError:
            pass


def _clear_dead_lock():
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as fh:
            lock_pid = int((fh.read() or "0").strip() or 0)
        if lock_pid and not _alive(lock_pid):
            os.remove(LOCK_FILE)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------
#  actions
# ---------------------------------------------------------------
def start() -> dict:
    with _BOT_LOCK:
        return _start_locked()


def _start_locked() -> dict:
    _invalidate_status()
    running = find_running()
    if running:
        # A bot is already up -- most likely the keep-alive cron started
        # it. Starting a second one would make Telegram answer 409 and
        # break every update, so say what is running instead.
        return {"ok": True, "already": True, "pid": running[0],
                "pids": running,
                "outside": started_outside_panel(),
                "message": ("Bot is ALREADY running (PID %d)%s"
                            % (running[0],
                               " -- started outside this panel; use Stop "
                               "to end it." if started_outside_panel() else ""))}
    if not os.path.exists(BOT_SCRIPT):
        return {"ok": False, "error": "bot.py পাওয়া যায়নি: " + BOT_SCRIPT}

    os.makedirs(DATA_DIR, exist_ok=True)
    _clear_dead_lock()          # a dead ghost lock would block bot.py itself
    trim_log_if_large()

    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    try:
        logf = open(LOG_FILE, "ab")
    except OSError as exc:
        return {"ok": False, "error": "bot.log খোলা যায়নি: %s" % exc}

    kwargs = {}
    if os.name == "nt":
        # NEW_PROCESS_GROUP + DETACH_PROCESS — survives console close
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True    # setsid, like keepalive.sh

    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", BOT_SCRIPT],
            cwd=PROJECT_DIR,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
            env=env,
            **kwargs,
        )
    except Exception as exc:
        return {"ok": False, "error": "চালু করা যায়নি: %s" % exc}
    finally:
        try:
            logf.close()      # child keeps its own dup of the handle
        except Exception:
            pass

    try:
        with open(PID_FILE, "w", encoding="utf-8") as fh:
            fh.write(str(proc.pid))
        with open(STARTED_AT_FILE, "w", encoding="utf-8") as fh:
            fh.write(str(time.time()))
    except OSError:
        pass

    # Give bot.py a moment to crash on import errors and report it
    time.sleep(2.0)
    if proc.poll() is not None and not _alive(proc.pid):
        return {"ok": False,
                "error": "Bot exited immediately after start — "
                         "check logs below (probable cause: missing requirements "
                         "or invalid BOT_TOKEN)"}
    try:
        if os.path.exists(STOPPED_FILE):
            os.remove(STOPPED_FILE)
        with open(WANTED_FILE, "w", encoding="utf-8") as fh:
            fh.write(str(time.time()))
    except OSError:
        pass
    return {"ok": True, "pid": proc.pid,
            "message": "Bot started (PID %d)" % proc.pid}


def stop() -> dict:
    """Stop the bot -- whichever bot that is."""
    with _BOT_LOCK:
        return _stop_locked()


def _stop_locked() -> dict:
    """Stop the bot -- whichever bot that is.

    Every live bot process is ended, not just the one in a pid file: a
    bot started by the keep-alive cron leaves the panel unable to see it
    by file, and the owner still has to be able to stop it.
    """
    _invalidate_status()
    try:
        if os.path.exists(WANTED_FILE):
            os.remove(WANTED_FILE)
        with open(STOPPED_FILE, "w", encoding="utf-8") as fh:
            fh.write(str(time.time()))
    except OSError:
        pass
    pids = find_running()
    if not pids:
        _clear_stale_state()
        return {"ok": True, "already": True, "pids": [],
                "message": "The bot was not running -- stale state cleared."}

    stopped = []
    for pid in pids:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=15)
            else:
                os.kill(pid, signal.SIGTERM)
            stopped.append(pid)
        except Exception as exc:
            return {"ok": False, "error": "Could not stop bot (PID %d): %s"
                                          % (pid, exc)}

    for _ in range(20):                     # <= 6s grace period
        if not any(_alive(p) for p in stopped):
            break
        time.sleep(0.3)

    for pid in stopped:
        if _alive(pid):
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                   capture_output=True, timeout=10)
                else:
                    os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
            time.sleep(0.5)

    _clear_stale_state()
    _invalidate_status()
    return {"ok": True, "pids": stopped,
            "message": "Bot stopped (PID %s)"
                       % ", ".join(str(p) for p in stopped)}
def restart() -> dict:
    with _BOT_LOCK:
        res = stop()
        if not res.get("ok"):
            return res
        time.sleep(1.0)
        return start()


# ---------------------------------------------------------------
#  status + logs
# ---------------------------------------------------------------
# The Bot Control page polls status() every few seconds; when the bot
# is DOWN, current_pid() falls back to spawning `pgrep` each time —
# which is real process churn for a page that is usually just being
# glanced at. Two seconds of memoised status is invisible to a 6s
# poll; start/stop/restart invalidate it so an action is never
# answered with a stale "running".
_STATUS_CACHE = {"t": 0.0, "data": None}


def _invalidate_status() -> None:
    _STATUS_CACHE["data"] = None


def status() -> dict:
    if (_STATUS_CACHE["data"] is not None
            and time.time() - _STATUS_CACHE["t"] < 2.0):
        return _STATUS_CACHE["data"]
    pid = current_pid()
    started = 0.0
    try:
        with open(STARTED_AT_FILE, "r", encoding="utf-8") as fh:
            started = float((fh.read() or "0").strip() or 0)
    except (OSError, ValueError):
        pass
    uptime = int(time.time() - started) if (pid and started and started > 0) else None

    # ---- CPU / RAM ----
    cpu_percent = None
    mem_mb = None
    try:
        import psutil
        proc_obj = psutil.Process(pid) if pid else None
        if proc_obj and proc_obj.is_running():
            cpu_percent = round(proc_obj.cpu_percent(interval=0.2), 1)
            mem_mb = round(proc_obj.memory_info().rss / 1024 / 1024, 1)
    except Exception:
        pass

    # Fallback: /proc/<pid>/stat on Linux (no psutil needed)
    if pid and mem_mb is None and os.name != "nt":
        try:
            with open("/proc/%d/status" % pid, "r") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        mem_mb = round(kb / 1024, 1)
                        break
        except Exception:
            pass

    # ---- database.json size ----
    db_size_kb = None
    try:
        db_path = os.path.join(DATA_DIR, "database.json")
        if os.path.exists(db_path):
            db_size_kb = round(os.path.getsize(db_path) / 1024, 1)
    except Exception:
        pass

    # ---- daily calls counter (resets every 24h) ----
    daily_calls = _get_daily_calls()

    # ---- keepalive.sh path ----
    keepalive_sh = os.path.join(PROJECT_DIR, "scripts", "keepalive.sh")

    result = {
        "ok": True,
        "running": bool(pid),
        "pid": pid,
        "python": sys.version.split()[0],
        "python_bin": sys.executable,
        "project_dir": PROJECT_DIR,
        "keepalive_sh": keepalive_sh,
        "started_at": int(started) if started else None,
        "uptime": uptime,
        # System stats
        "cpu_percent": cpu_percent,
        "mem_mb": mem_mb,
        "db_size_kb": db_size_kb,
        "daily_calls": daily_calls,
        # a bot the panel did not start (the keep-alive cron or
        # a terminal) — the panel can still stop it, but the owner
        # should know why it is already up
        "started_outside": started_outside_panel(),
        "pids": find_running(),
    }
    _STATUS_CACHE["t"] = time.time()
    _STATUS_CACHE["data"] = result
    return result


# ---------------------------------------------------------------
#  Daily calls counter — counts bot API requests per 24h window
# ---------------------------------------------------------------
_CALLS_FILE = os.path.join(DATA_DIR, "daily_calls.json")


def _get_daily_calls() -> dict:
    """Read or initialise the daily calls counter.
    Resets automatically when a new 24-hour window starts.
    """
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        now_ts = int(time.time())
        try:
            with open(_CALLS_FILE, "r", encoding="utf-8") as fh:
                data = _json.load(fh)
        except Exception:
            data = {}
        # Reset if the window (day) has changed
        window_start = data.get("window_start", 0)
        if now_ts - window_start >= 86400:
            data = {"window_start": now_ts, "count": 0}
            with open(_CALLS_FILE, "w", encoding="utf-8") as fh:
                _json.dump(data, fh)
        return {
            "count": int(data.get("count", 0)),
            "window_start": int(data.get("window_start", now_ts)),
            "resets_in": max(0, 86400 - (now_ts - int(data.get("window_start", now_ts)))),
        }
    except Exception:
        return {"count": 0, "window_start": 0, "resets_in": 86400}


def tail(path: str, lines: int = 60) -> list:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            out = fh.readlines()[-int(lines):]
        return [ln.rstrip("\n") for ln in out]
    except OSError:
        return []


def logs(lines: int = 60) -> dict:
    return {
        "ok": True,
        "bot": tail(LOG_FILE, lines),
        "bot_log_size": os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0,
    }


def clear_log() -> dict:
    """Truncate bot.log — a runaway loop can grow it to hundreds of MB."""
    try:
        with open(LOG_FILE, "w", encoding="utf-8"):
            pass
        return {"ok": True, "message": "Log cleared successfully."}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
