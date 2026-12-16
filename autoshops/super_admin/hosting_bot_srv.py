# -*- coding: utf-8 -*-
"""
super_admin/hosting_bot_srv.py — Process manager for the Separate Hosting Sales Bot.

Launches and manages super_admin/hosting_bot.py using SAAS_BOT_TOKEN
without blocking the Flask web process.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

_LOCK = threading.RLock()

SUPER_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SUPER_DIR)
DATA_DIR = os.path.abspath(
    os.environ.get("AUTOSTORE_DATA_DIR", "").strip()
    or os.path.join(PROJECT_DIR, "data")
)
BOT_SCRIPT = os.path.join(SUPER_DIR, "hosting_bot.py")
PID_FILE = os.path.join(DATA_DIR, "saas_bot.pid")
LOCK_FILE = os.path.join(DATA_DIR, "saas_bot.lock")
LOG_FILE = os.path.join(DATA_DIR, "saas_bot.log")
STARTED_AT_FILE = os.path.join(DATA_DIR, "saas_bot.started_at")
WANTED_FILE = os.path.join(DATA_DIR, "saas_bot.wanted")


def _get_token() -> str:
    sys.path.insert(0, os.path.join(PROJECT_DIR, "bots", "autostore", "core"))
    try:
        import config
        return str(config.get_saas_bot_token() or "").strip()
    except Exception:
        return (os.environ.get("SAAS_BOT_TOKEN") or "").strip()


def is_wanted() -> bool:
    if os.environ.get("AUTOSTORE_AUTO_START_SAAS_BOT", "").strip() == "1":
        return True
    return os.path.exists(WANTED_FILE)


def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, timeout=8).stdout or b""
            return str(pid).encode("ascii", "ignore") in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OSError):
        return False
    except PermissionError:
        return True


def _read_int(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return int((fh.read() or "0").strip() or 0) or None
    except (OSError, ValueError):
        return None


def find_running() -> list[int]:
    pids: list[int] = []
    me = os.getpid()
    for p in (_read_int(PID_FILE), _read_int(LOCK_FILE)):
        if p and p != me and p not in pids and _alive(p):
            pids.append(p)
    if os.name != "nt":
        try:
            res = subprocess.run(["pgrep", "-f", "hosting_bot[.]py"], capture_output=True, text=True, timeout=5)
            for tok in (res.stdout or "").split():
                if tok.isdigit():
                    pid = int(tok)
                    if pid and pid != me and pid not in pids and _alive(pid):
                        pids.append(pid)
        except Exception:
            pass
    return pids


def current_pid():
    r = find_running()
    return r[0] if r else None


def _clear_stale():
    for path in (PID_FILE, LOCK_FILE, STARTED_AT_FILE):
        try:
            if not os.path.exists(path):
                continue
            if path in (PID_FILE, LOCK_FILE):
                pid = _read_int(path)
                if pid and _alive(pid):
                    continue
            os.remove(path)
        except OSError:
            pass


def start() -> dict:
    with _LOCK:
        running = find_running()
        if running:
            return {"ok": True, "already": True, "pid": running[0], "message": f"Hosting Bot already running (PID {running[0]})"}

        tok = _get_token()
        if not tok or ":" not in tok:
            return {"ok": False, "error": "Set SAAS_BOT_TOKEN (Hosting Bot Token) in Owner Settings first."}

        if not os.path.exists(BOT_SCRIPT):
            return {"ok": False, "error": "hosting_bot.py not found."}

        os.makedirs(DATA_DIR, exist_ok=True)
        _clear_stale()

        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["SAAS_BOT_TOKEN"] = tok

        try:
            logf = open(LOG_FILE, "ab")
        except OSError as exc:
            return {"ok": False, "error": f"Cannot open log file: {exc}"}

        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x00000008 | 0x00000200
        else:
            kwargs["start_new_session"] = True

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
            return {"ok": False, "error": f"Failed to launch Hosting Bot: {exc}"}
        finally:
            try:
                logf.close()
            except Exception:
                pass

        try:
            with open(PID_FILE, "w", encoding="utf-8") as fh:
                fh.write(str(proc.pid))
            with open(STARTED_AT_FILE, "w", encoding="utf-8") as fh:
                fh.write(str(time.time()))
        except OSError:
            pass

        time.sleep(1.5)
        if proc.poll() is not None and not _alive(proc.pid):
            return {"ok": False, "error": "Hosting Bot exited immediately — verify SAAS_BOT_TOKEN and check logs."}

        try:
            with open(WANTED_FILE, "w", encoding="utf-8") as fh:
                fh.write(str(time.time()))
        except OSError:
            pass
        return {"ok": True, "pid": proc.pid, "message": f"Hosting Bot started (PID {proc.pid})"}


def stop() -> dict:
    with _LOCK:
        try:
            if os.path.exists(WANTED_FILE):
                os.remove(WANTED_FILE)
        except OSError:
            pass
        pids = find_running()
        if not pids:
            _clear_stale()
            return {"ok": True, "already": True, "message": "Hosting Bot was not running."}
        for pid in pids:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15)
                else:
                    os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
        for _ in range(15):
            if not any(_alive(p) for p in pids):
                break
            time.sleep(0.25)
        for pid in pids:
            if _alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except Exception:
                    pass
        _clear_stale()
        return {"ok": True, "pids": pids, "message": f"Hosting Bot stopped (PID {', '.join(map(str, pids))})"}


def restart() -> dict:
    with _LOCK:
        stop()
        time.sleep(0.8)
        return start()


def status() -> dict:
    pid = current_pid()
    tok = _get_token()
    started = 0.0
    try:
        with open(STARTED_AT_FILE, "r", encoding="utf-8") as fh:
            started = float((fh.read() or "0").strip() or 0)
    except (OSError, ValueError):
        pass
    uptime = int(time.time() - started) if (pid and started) else None
    ss = {}
    try:
        from super_admin import store as sstore
        ss = sstore.settings() or {}
    except Exception:
        pass
    return {
        "ok": True,
        "configured": bool(tok and ":" in tok),
        "running": bool(pid),
        "pid": pid,
        "uptime": uptime,
        "bot_username": str(ss.get("saas_bot_username") or ""),
    }


def log_tail(lines: int = 80) -> list[str]:
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as fh:
            return [ln.rstrip("\n") for ln in fh.readlines()[-max(10, min(300, int(lines))):]]
    except OSError:
        return []
