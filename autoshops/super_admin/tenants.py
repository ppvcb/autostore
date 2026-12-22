# -*- coding: utf-8 -*-
"""
web/tenants.py — CUSTOMER bot instances ("live my users' bots").

The business model the Super Admin panel runs on:

    super admin  ->  creates a PACKAGE  ->  creates a CLIENT
                 ->  gives the client their OWN Telegram bot
                 ->  presses "Go live"  ->  the client's bot runs

Every client runs the SAME code (bot.py) but with:

    * their OWN Telegram bot token      (from @BotFather)
    * their OWN data folder             (data/tenants/<id>/) — so their
      users, products, orders and money are completely separate
    * their OWN package quota           (CPU %, RAM, storage, expiry)

A "Bot only" package simply leaves the web panel out of the picture:
their shop is run entirely from their Telegram bot (the admin panel
inside it and their users' mini-app button). A "Web + Bot" package
additionally gets a web admin panel of their own.

Process control mirrors web/botsrv.py, but per tenant and with
the token/data folder injected through the environment.
"""
import os
import re
import secrets as _secrets
import subprocess
import sys
import threading
import time

try:
    import psutil
except Exception:
    psutil = None

from super_admin import store as sstore

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRODUCT_DIR = os.path.join(PROJECT_DIR, "bots", "autostore")
DATA_ROOT = os.path.join(sstore.DATA_DIR, "tenants")
BOT_SCRIPT = os.path.join(PRODUCT_DIR, "core", "bot.py")

_RESERVED_SHORT_CODES = frozenset({
    "admin", "super", "store", "static", "public", "install", "health", "healthz",
    "ping", "api", "login", "logout", "t", "c", "s", "hub", "sms", "bkash", "readers",
})
_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


# ---------------------------------------------------------------
# Registry
# ---------------------------------------------------------------

def tenants() -> list:
    """Every client bot the Super Admin runs."""
    return sstore.load().setdefault("tenants", [])


def tenant(tenant_id):
    tid = str(tenant_id or "")
    for t in tenants():
        if str(t.get("id") or "") == tid:
            return t
    return None


def normalize_short_code(raw: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", str(raw or "").strip().lower()).strip("-")
    return s[:32]


def is_valid_short_code(code: str) -> tuple[bool, str]:
    if not code or len(code) < 2:
        return False, "Short code must be at least 2 characters (letters, numbers, hyphens)."
    if code in _RESERVED_SHORT_CODES:
        return False, f"Short code '{code}' is reserved."
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$", code):
        return False, "Short code must use lowercase letters, numbers, and hyphens only."
    return True, ""


def is_short_code_taken(code: str, exclude_tid: str = "") -> bool:
    c = str(code or "").strip().lower()
    if not c:
        return False
    for t in tenants():
        if not isinstance(t, dict):
            continue
        if exclude_tid and str(t.get("id") or "") == str(exclude_tid):
            continue
        if str(t.get("short_code") or "").strip().lower() == c or str(t.get("id") or "").strip().lower() == c:
            return True
    return False


def generate_short_code(name: str = "") -> str:
    """Generate a clean, unique, short URL slug for a client workspace."""
    base = normalize_short_code(re.sub(r"[^a-zA-Z0-9]+", "", str(name or ""))[:4])
    if len(base) < 2 or base in _RESERVED_SHORT_CODES:
        base = ""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    for _ in range(40):
        suffix = "".join(_secrets.choice(alphabet) for _ in range(4 if base else 6))
        cand = f"{base}{suffix}" if base else suffix
        if cand not in _RESERVED_SHORT_CODES and not is_short_code_taken(cand):
            return cand
    return "c" + _secrets.token_hex(3)


def normalize_custom_domain(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"^https?://", "", s)
    s = s.split("/")[0].split("?")[0].split("#")[0].split(":")[0].strip(".")
    return s[:120]


def is_valid_custom_domain(domain: str) -> tuple[bool, str]:
    if not domain:
        return True, ""
    if not _DOMAIN_RE.match(domain):
        return False, "Custom domain must be a valid hostname like shop.example.com"
    if domain in ("localhost", "127.0.0.1"):
        return False, "Localhost cannot be assigned as a client custom domain."
    return True, ""


def is_domain_taken(domain: str, exclude_tid: str = "") -> bool:
    d = normalize_custom_domain(domain)
    if not d:
        return False
    for t in tenants():
        if not isinstance(t, dict):
            continue
        if exclude_tid and str(t.get("id") or "") == str(exclude_tid):
            continue
        if normalize_custom_domain(t.get("custom_domain") or "") == d:
            return True
    return False


def tenant_by_short_code(code: str):
    c = str(code or "").strip().lower()
    if not c:
        return None
    for t in tenants():
        if not isinstance(t, dict):
            continue
        if str(t.get("short_code") or "").strip().lower() == c or str(t.get("id") or "").strip().lower() == c:
            return t
    return None


def tenant_by_domain(host: str):
    h = normalize_custom_domain(host)
    if not h:
        return None
    for t in tenants():
        if not isinstance(t, dict):
            continue
        cd = normalize_custom_domain(t.get("custom_domain") or "")
        if cd and (h == cd or h == ("www." + cd) or cd == ("www." + h)):
            return t
    return None


def tenant_dir(tenant_id: str) -> str:
    """The tenant's private data folder."""
    return os.path.join(DATA_ROOT, str(tenant_id))


def _ensure_tenant_dir(tenant_id: str) -> str:
    path = tenant_dir(tenant_id)
    os.makedirs(path, exist_ok=True)
    return path


def _secrets_path(tenant_id: str) -> str:
    return os.path.join(tenant_dir(tenant_id), ".secrets")


def generate_admin_token() -> str:
    """Generate a unique login token for a client's web admin panel."""
    import secrets
    return "cs_" + secrets.token_hex(8)


def _write_secrets(tenant_id: str, token: str, admin_id,
                   admin_token: str = "", bot_name: str = "") -> None:
    """Write the tenant's own .secrets so restarts and web panels stay in sync."""
    _ensure_tenant_dir(tenant_id)
    path = _secrets_path(tenant_id)
    existing: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                ln = raw.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                k, _, v = ln.partition("=")
                existing[k.strip()] = v.strip()
    except OSError:
        pass
    if token:
        existing["BOT_TOKEN"] = str(token).strip()
    if admin_id:
        try:
            existing["ADMIN_ID"] = str(int(admin_id))
        except (TypeError, ValueError):
            pass
    if admin_token:
        existing["ADMIN_WEB_TOKEN"] = str(admin_token).strip()
    if bot_name:
        existing["BOT_NAME"] = str(bot_name).strip()
    lines = [f"{k}={v}" for k, v in existing.items() if v]
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        print(f"[tenants] could not write secrets: {exc}")
    try:
        import tenant_ctx
        tenant_ctx.invalidate_tenant_secrets(tenant_id)
    except Exception:
        pass


_GLOBAL_LOCK = threading.Lock()
_TENANT_LOCKS: dict[str, threading.RLock] = {}


def _tenant_lock(tenant_id: str) -> threading.RLock:
    key = str(tenant_id or "")
    with _GLOBAL_LOCK:
        lk = _TENANT_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _TENANT_LOCKS[key] = lk
        return lk


def _proc_matches_tenant(pid: int, tenant_id: str) -> bool:
    """Verify via /proc/<pid>/environ that a POSIX PID belongs to this tenant's bot.py."""
    if os.name == "nt" or not pid or pid <= 0:
        return False
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            raw = fh.read()
        target = b"AUTOSTORE_TENANT=" + str(tenant_id).encode("utf-8", "ignore")
        if target not in raw.split(b"\x00"):
            return False
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmd = fh.read().replace(b"\x00", b" ").decode("utf-8", "ignore").lower()
        return "bot.py" in cmd
    except OSError:
        return False


def _tenant_pids(tenant_id: str) -> list[int]:
    """Return all live PIDs belonging to this tenant bot."""
    found: list[int] = []
    tid = str(tenant_id or "")
    me = os.getpid()
    for name in ("bot.pid", "bot.lock"):
        path = os.path.join(tenant_dir(tid), name)
        try:
            with open(path, encoding="utf-8") as fh:
                pid = int((fh.read() or "0").strip() or 0)
            if not pid or pid == me or pid in found or not _alive(pid):
                continue
            if os.name != "nt" and tid and os.path.isdir(f"/proc/{pid}"):
                if not _proc_matches_tenant(pid, tid):
                    continue
            found.append(pid)
        except (OSError, ValueError):
            continue
    if os.name != "nt" and tid:
        try:
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                pid = int(entry)
                if pid != me and pid not in found and _proc_matches_tenant(pid, tid) and _alive(pid):
                    found.append(pid)
        except OSError:
            pass
    return found


def _read_pid(tenant_id: str):
    """The PID of the client's bot — 0 when there is no LIVE one.

    A pid file left behind by a bot that already died must NOT be
    reported as a running process: start() would then refuse with
    "Already running" for a bot that is long gone.
    """
    pids = _tenant_pids(tenant_id)
    return pids[0] if pids else 0


def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if psutil is not None:
        try:
            return psutil.pid_exists(int(pid))
        except Exception:
            pass
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                 capture_output=True, timeout=10).stdout or b""
            return str(pid).encode("ascii", "ignore") in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _clear_dead_state(tenant_id: str) -> None:
    """Remove the pid/lock files of a process that is no longer there."""
    folder = tenant_dir(tenant_id)
    for name in ("bot.pid", "bot.lock"):
        path = os.path.join(folder, name)
        pid = 0
        try:
            with open(path, encoding="utf-8") as fh:
                pid = int((fh.read() or "0").strip() or 0)
        except (OSError, ValueError):
            pass
        if pid and _alive(pid):
            continue          # a LIVE bot owns it — never touch it
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def _clear_dead_state_all() -> None:
    for t in tenants():
        try:
            _clear_dead_state(str(t.get("id")))
        except Exception:
            continue


# ---------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------

def storage_bytes(tenant_id: str) -> int:
    """Exact disk bytes used by a client's isolated tenant directory."""
    try:
        from super_admin import resmon
        return int(resmon.dir_size_bytes(tenant_dir(tenant_id)))
    except Exception:
        total = 0
        folder = tenant_dir(tenant_id)
        for root, _, files in os.walk(folder):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                except OSError:
                    continue
        return total


def storage_mb(tenant_id: str) -> float:
    val = storage_bytes(tenant_id) / (1024.0 * 1024.0)
    return round(val, 4 if 0 < val < 1.0 else 2)


def plan_limits(tenant_id: str) -> dict:
    """Normalized resource limits for a tenant from its assigned package."""
    t = tenant(tenant_id)
    if not t:
        return {"cpu_pct": 0.0, "ram_mb": 0.0, "storage_mb": 0.0}
    p = sstore.plan(t.get("package_id")) or {}
    return {
        "cpu_pct": float(t.get("cpu_pct") or p.get("cpu_pct") or 0.0),
        "ram_mb": float(t.get("ram_mb") or p.get("ram_mb") or 0.0),
        "storage_mb": float(t.get("storage_mb") or p.get("storage_mb") or 0.0),
    }


def check_write_quota(tenant_id: str, extra_bytes: int = 0) -> tuple[bool, str]:
    """Ensure tenant has not exceeded its allocated disk storage quota."""
    ok, _reason, _title, detail, _code = check_access(tenant_id, require_web=False)
    if not ok:
        return (False, detail)
    lim = plan_limits(tenant_id)
    stor_limit_mb = float(lim.get("storage_mb") or 0)
    if stor_limit_mb <= 0:
        return (True, "")
    settings = sstore.settings() or {}
    q_cfg = settings.get("quota") if isinstance(settings.get("quota"), dict) else {}
    if q_cfg.get("storage_lock", True) is False:
        return (True, "")
    used_bytes = storage_bytes(tenant_id)
    limit_bytes = int(stor_limit_mb * 1024 * 1024)
    if used_bytes + max(0, int(extra_bytes or 0)) > limit_bytes:
        val_mb = used_bytes / (1024.0 * 1024.0)
        used_mb = round(val_mb, 4 if 0 < val_mb < 1.0 else 2)
        msg = f"Storage quota exceeded ({used_mb} MB / {stor_limit_mb:g} MB limit). Delete unused items or upgrade package."
        try:
            from super_admin import alerts as _al
            t_row = tenant(tenant_id) or {}
            _al.push_alert(
                code="tenant_over_quota",
                severity="critical",
                category="quota",
                title=f"Storage Limit Blocked Write: {t_row.get('name') or tenant_id}",
                detail=msg,
                target_type="tenant",
                target_id=str(tenant_id),
                target_name=str(t_row.get("name") or tenant_id),
                actions=["enforce_stop", "trim_logs", "open_tenant"],
            )
        except Exception:
            pass
        return (False, msg)
    return (True, "")


def trim_log_if_large(log_path: str, max_bytes: int = 4 * 1024 * 1024, keep_bytes: int = 1024 * 1024) -> int:
    """Truncate older lines of bot.log if it grows beyond max_bytes."""
    try:
        if not os.path.isfile(log_path):
            return 0
        sz = os.path.getsize(log_path)
        if sz <= max_bytes:
            return 0
        with open(log_path, "rb") as fh:
            fh.seek(max(0, sz - keep_bytes))
            tail = fh.read()
        nl = tail.find(b"\n")
        if nl != -1 and nl + 1 < len(tail):
            tail = tail[nl + 1:]
        tmp = f"{log_path}.{os.getpid()}.trim"
        with open(tmp, "wb") as fh:
            fh.write(tail)
        os.replace(tmp, log_path)
        return max(0, sz - len(tail))
    except OSError:
        return 0


def _make_preexec_limits(cpu_pct: float, ram_mb: float):
    """Build POSIX process scheduling limiter for tenant bots.

    NOTE: RLIMIT_AS is intentionally NOT set because Python/glibc/httpx virtual
    address space (thread stacks + mmap arenas) grows far above physical RSS over
    1-2 hours and falsely triggers MemoryError/pthread failures even at <60MB RSS.
    Physical RSS limits are enforced smoothly by quota_guard.
    """
    del ram_mb
    def _apply():
        try:
            if cpu_pct and cpu_pct < 100:
                nice_val = min(10, max(1, int(round((100.0 - cpu_pct) / 10.0))))
                os.nice(nice_val)
        except Exception:
            pass
    return _apply


def start(tenant_id: str):
    """Start a client's bot. Returns {ok, pid?, error?}."""
    t = tenant(tenant_id)
    if not t:
        return {"ok": False, "error": "Client not found"}
    tid = str(t.get("id"))

    with _tenant_lock(tid):
        ok_acc, _reason, _title, detail, _code = check_access(tid, require_web=False)
        if not ok_acc:
            return {"ok": False, "error": detail}

        lim = plan_limits(tid)
        stor_lim = float(lim.get("storage_mb") or 0)
        used_bytes = storage_bytes(tid)
        used_stor = round(used_bytes / (1024.0 * 1024.0), 4 if 0 < used_bytes < 1048576 else 2)
        if stor_lim > 0 and used_bytes > int(stor_lim * 1024 * 1024):
            msg = f"Storage limit exceeded ({used_stor} MB / {stor_lim:g} MB). Free space or upgrade plan."
            t["last_error"] = msg
            sstore.save()
            try:
                from super_admin import alerts as _al
                _al.push_alert(
                    code="tenant_over_quota",
                    severity="critical",
                    category="quota",
                    title=f"Bot Start Blocked (Over Storage): {t.get('name') or tid}",
                    detail=msg,
                    target_type="tenant",
                    target_id=tid,
                    target_name=str(t.get("name") or tid),
                    actions=["trim_logs", "open_tenant"],
                )
            except Exception:
                pass
            return {"ok": False, "error": msg}

        token = str(t.get("telegram_token") or "").strip()
        if not token or ":" not in token:
            return {"ok": False, "error": "This client has no Telegram bot token yet"}

        _ensure_tenant_dir(tid)
        _clear_dead_state(tid)

        pids = _tenant_pids(tid)
        if pids:
            return {
                "ok": False,
                "already": True,
                "running": True,
                "pid": pids[0],
                "error": f"Already running (PID {pids[0]})",
            }

        _write_secrets(
            tid,
            token,
            t.get("admin_telegram_id"),
            admin_token=str(t.get("admin_token") or ""),
            bot_name=str(t.get("name") or ""),
        )

        env = os.environ.copy()
        env["AUTOSTORE_DATA_DIR"] = tenant_dir(tid)
        env["BOT_TOKEN"] = token
        if t.get("admin_telegram_id"):
            env["ADMIN_ID"] = str(t.get("admin_telegram_id"))
        if t.get("admin_token"):
            env["ADMIN_WEB_TOKEN"] = str(t.get("admin_token"))
        env["AUTOSTORE_TENANT"] = tid
        env["AUTOSTORE_CPU_LIMIT"] = str(lim.get("cpu_pct") or 0)
        env["AUTOSTORE_RAM_LIMIT_MB"] = str(lim.get("ram_mb") or 0)
        env["AUTOSTORE_STORAGE_LIMIT_MB"] = str(lim.get("storage_mb") or 0)
        env["PYTHONUNBUFFERED"] = "1"

        log_path = os.path.join(tenant_dir(tid), "bot.log")
        trim_log_if_large(log_path)
        logf = None
        try:
            logf = open(log_path, "ab")
        except OSError:
            logf = None

        kwargs = {
            "cwd": PROJECT_DIR,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": logf if logf is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                       | getattr(subprocess, "DETACH_PROCESS", 0)
                                       | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            kwargs["start_new_session"] = True
            if lim.get("cpu_pct") or lim.get("ram_mb"):
                kwargs["preexec_fn"] = _make_preexec_limits(lim["cpu_pct"], lim["ram_mb"])

        try:
            proc = subprocess.Popen(
                [sys.executable, "-u", os.path.join("bots", "autostore", "core", "bot.py")],
                **kwargs,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if logf is not None:
                try:
                    logf.close()
                except Exception:
                    pass

        try:
            with open(os.path.join(tenant_dir(tid), "bot.pid"), "w",
                      encoding="utf-8") as fh:
                fh.write(str(proc.pid))
            with open(os.path.join(tenant_dir(tid), "bot.started_at"), "w",
                      encoding="utf-8") as fh:
                fh.write(str(time.time()))
        except OSError:
            pass

        # Give it a short window to verify it did not exit immediately on boot errors.
        for _ in range(10):
            if proc.poll() is not None:
                break
            time.sleep(0.25)
        if proc.poll() is not None:
            _clear_dead_state(tid)
            tail = ""
            try:
                with open(log_path, encoding="utf-8", errors="replace") as fh:
                    tail = "".join(fh.readlines()[-6:])
            except OSError:
                pass
            t["status"] = "stopped"
            t["last_error"] = (tail.strip().splitlines()[-1] if tail.strip() else "Bot exited on boot")[:220]
            sstore.save()
            return {
                "ok": False,
                "running": False,
                "pid": 0,
                "error": "The bot stopped right away.",
                "log": tail[-800:],
            }

        t["status"] = "live"
        t["started_at"] = time.time()
        t["last_error"] = ""
        sstore.save()
        return {
            "ok": True,
            "running": True,
            "pid": proc.pid,
            "message": f"Client bot started (PID {proc.pid})",
        }


def stop(tenant_id: str):
    """Stop every running process for a client's bot."""
    t = tenant(tenant_id)
    if not t:
        return {"ok": False, "error": "Client not found"}
    tid = str(t.get("id"))
    with _tenant_lock(tid):
        pids = _tenant_pids(tid)
        if not pids:
            _clear_dead_state(tid)
            t["status"] = "stopped"
            sstore.save()
            return {"ok": True, "running": False, "pid": 0, "pids": [], "message": "The bot was not running."}

        for pid in pids:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                   capture_output=True, timeout=30)
                else:
                    os.kill(pid, 15)
            except Exception:
                pass

        for _ in range(20):
            if not any(_alive(p) for p in pids):
                break
            time.sleep(0.25)

        for pid in pids:
            if _alive(pid):
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                       capture_output=True, timeout=30)
                    else:
                        os.kill(pid, 9)
                except Exception:
                    pass
                time.sleep(0.2)

        _clear_dead_state(tid)
        for name in ("bot.pid", "bot.lock", "bot.started_at"):
            try:
                p = os.path.join(tenant_dir(tid), name)
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        t["status"] = "stopped"
        sstore.save()
        return {
            "ok": True,
            "running": False,
            "pid": 0,
            "pids": pids,
            "message": f"Client bot stopped (PID {', '.join(str(p) for p in pids)}).",
        }


def restart(tenant_id: str):
    t = tenant(tenant_id)
    if not t:
        return {"ok": False, "error": "Client not found"}
    tid = str(t.get("id"))
    with _tenant_lock(tid):
        stop(tid)
        time.sleep(1.0)
        return start(tid)


# ---------------------------------------------------------------
# Status + quota
# ---------------------------------------------------------------

_PROC_CACHE = {}  # (pid, create_time) -> psutil.Process


def _sample_proc(pid: int):
    """Return normalized (cpu_percent_of_host, ram_mb) without blocking."""
    if not pid or psutil is None:
        return None, None
    key = None
    try:
        cand = psutil.Process(int(pid))
        ctime = cand.create_time()
        key = (int(pid), ctime)
        p = _PROC_CACHE.get(key)
        if p is None:
            if len(_PROC_CACHE) > 64:
                _PROC_CACHE.clear()
            cand.cpu_percent(interval=None)
            _PROC_CACHE[key] = cand
            p = cand
        ncpu = float(psutil.cpu_count(logical=True) or 1)
        cpu_pct = round(float(p.cpu_percent(interval=None)) / ncpu, 1)
        ram_mb = round(p.memory_info().rss / (1024 * 1024), 1)
        return cpu_pct, ram_mb
    except Exception:
        if key is not None:
            _PROC_CACHE.pop(key, None)
        return None, None


def status(tenant_id: str) -> dict:
    """Running state, uptime and the client's own CPU/RAM/Storage usage."""
    t = tenant(tenant_id)
    if not t:
        return {"running": False, "pid": 0, "storage_mb": 0.0}
    tid = str(t.get("id"))
    pid = _read_pid(tid)
    running = bool(pid and _alive(pid))
    used_stor = storage_mb(tid)
    desired = str(t.get("status") or "stopped")
    out = {
        "running": running,
        "pid": pid or 0,
        "uptime": 0,
        "cpu_percent": None,
        "ram_mb": None,
        "storage_mb": used_stor,
        "status": ("live" if running else "stopped"),
        "desired_status": desired,
        "last_error": str(t.get("last_error") or ""),
    }
    started_path = os.path.join(tenant_dir(tid), "bot.started_at")
    try:
        with open(started_path, encoding="utf-8") as fh:
            started = float((fh.read() or "0").strip() or 0)
        if running and started:
            out["uptime"] = max(0, int(time.time() - started))
    except (OSError, ValueError):
        pass

    if running and psutil is not None:
        cpu_pct, ram_mb = _sample_proc(int(pid))
        out["cpu_percent"] = cpu_pct
        out["ram_mb"] = ram_mb

    # IMPORTANT: Do NOT overwrite t["status"] = "stopped" in memory here!
    # Preserving t["status"] == "live" allows the 24/7 watchdog to revive a
    # crashed client bot automatically on the next cycle.
    return out


def quota(tenant_id: str) -> dict:
    """How much of the client's package the bot is using (CPU, RAM, Storage %)."""
    t = tenant(tenant_id)
    if not t:
        return {"cpu": None, "ram": None, "storage": None, "over": False, "reasons": []}
    lim = plan_limits(tenant_id)
    st = status(tenant_id)
    out = {
        "cpu": None,
        "ram": None,
        "storage": None,
        "cpu_limit": lim.get("cpu_pct") or 0,
        "ram_limit": lim.get("ram_mb") or 0,
        "storage_limit": lim.get("storage_mb") or 0,
        "used_cpu": st.get("cpu_percent") or 0.0,
        "used_ram_mb": st.get("ram_mb") or 0.0,
        "used_storage_mb": st.get("storage_mb") or 0.0,
        "over": False,
        "reasons": [],
    }

    cpu_limit = lim.get("cpu_pct")
    if cpu_limit and st.get("cpu_percent") is not None:
        try:
            out["cpu"] = round(float(st["cpu_percent"]) / float(cpu_limit) * 100.0, 1)
        except Exception:
            out["cpu"] = None

    ram_limit = lim.get("ram_mb")
    if ram_limit and st.get("ram_mb") is not None:
        try:
            out["ram"] = round(float(st["ram_mb"]) / float(ram_limit) * 100.0, 1)
        except Exception:
            out["ram"] = None

    stor_limit = lim.get("storage_mb")
    used_stor_bytes = storage_bytes(tenant_id)
    if stor_limit:
        try:
            out["storage"] = round(float(used_stor_bytes) / (float(stor_limit) * 1024.0 * 1024.0) * 100.0, 1)
        except Exception:
            out["storage"] = None

    reasons = []
    if out["cpu"] is not None and out["cpu"] > 100:
        reasons.append(f"CPU {out['used_cpu']}% > {cpu_limit}%")
    if out["ram"] is not None and out["ram"] > 100:
        reasons.append(f"RAM {out['used_ram_mb']}MB > {ram_limit}MB")
    if out["storage"] is not None and out["storage"] > 100:
        reasons.append(f"Storage {out['used_storage_mb']}MB > {stor_limit}MB")
    out["reasons"] = reasons
    out["over"] = bool(reasons)
    return out


def log_tail(tenant_id: str, lines: int = 80) -> list:
    path = os.path.join(tenant_dir(tenant_id), "bot.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.readlines()[-max(10, min(400, int(lines))):]
    except OSError:
        return []


def db_size_kb(tenant_id: str) -> float:
    path = os.path.join(tenant_dir(tenant_id), "database.json")
    try:
        return round(os.path.getsize(path) / 1024.0, 1)
    except OSError:
        return 0.0


def db_stats(tenant_id: str) -> dict:
    """Read live stats from the tenant's own database.json.

    Returns user count, active/blocked/inactive breakdown, total orders,
    pending orders, delivered orders, total deposits, approved deposits,
    pending deposits, total revenue, and wallet balances — without
    importing the full storage module so it stays process-safe.
    """
    path = os.path.join(tenant_dir(tenant_id), "database.json")
    try:
        import json as _json
        with open(path, encoding="utf-8") as fh:
            data = _json.load(fh)
    except Exception:
        return {
            "users": 0, "active_users": 0, "blocked_users": 0,
            "orders": 0, "pending_orders": 0, "delivered_orders": 0,
            "deposits": 0, "pending_deposits": 0, "approved_deposits": 0,
            "revenue": 0.0, "wallet_total": 0.0, "products": 0, "stock": 0,
        }

    users = data.get("users", {})
    total_users = len(users)
    active_users = sum(1 for u in users.values()
                       if isinstance(u, dict) and not u.get("blocked"))
    blocked_users = total_users - active_users

    orders = data.get("orders", [])
    if isinstance(orders, dict):
        orders = list(orders.values())
    total_orders = len(orders)
    pending_orders = sum(1 for o in orders
                         if isinstance(o, dict) and o.get("status") == "pending")
    delivered_orders = sum(1 for o in orders
                           if isinstance(o, dict) and o.get("status") == "delivered")

    deposits = data.get("deposits", [])
    if isinstance(deposits, dict):
        deposits = list(deposits.values())
    total_deps = len(deposits)
    pending_deps = sum(1 for d in deposits
                       if isinstance(d, dict) and d.get("status") == "pending")
    approved_deps = sum(1 for d in deposits
                        if isinstance(d, dict) and d.get("status") == "approved")

    revenue = sum(
        float(o.get("price", 0) or 0) * int(o.get("qty", 1) or 1)
        for o in orders
        if isinstance(o, dict) and o.get("status") == "delivered"
    )
    wallet_total = sum(
        float(u.get("balance", 0) or 0)
        for u in users.values()
        if isinstance(u, dict)
    )

    products = data.get("products", [])
    if isinstance(products, dict):
        products = list(products.values())
    total_products = len(products)
    total_stock = sum(
        int(p.get("stock", 0) or 0)
        for p in products if isinstance(p, dict)
    )

    return {
        "users": total_users,
        "active_users": active_users,
        "blocked_users": blocked_users,
        "orders": total_orders,
        "pending_orders": pending_orders,
        "delivered_orders": delivered_orders,
        "deposits": total_deps,
        "pending_deposits": pending_deps,
        "approved_deposits": approved_deps,
        "revenue": round(revenue, 2),
        "wallet_total": round(wallet_total, 2),
        "products": total_products,
        "stock": total_stock,
    }


def effective_kind(t: dict | None) -> str:
    """Normalized tenant package kind: 'web' or 'admin'."""
    if not t:
        return "admin"
    plan = sstore.plan(t.get("package_id")) if t.get("package_id") else None
    raw = str(t.get("kind") or (plan or {}).get("kind") or "admin").strip().lower()
    if raw == "bot":
        return "admin"
    if raw == "both":
        return "web"
    return raw if raw in ("web", "admin") else "admin"


def check_access(tenant_id: str, require_web: bool = True) -> tuple[bool, str, str, str, int]:
    """Verify whether a client workspace's web panel/storefront may be served."""
    t = tenant(tenant_id)
    if not t:
        return (False, "not_found", "Client Not Found",
                "This workspace does not exist or has been removed.", 404)

    sub = sstore.subscriptions().get(str(tenant_id))
    sub_status = str(t.get("sub_status") or (sub or {}).get("status") or "active").strip().lower()
    if sub_status in ("revoked", "suspended"):
        return (False, "suspended", "Workspace Suspended",
                "Your subscription is currently suspended. Please contact the platform administrator.", 403)

    exp = float(t.get("expires_at") or (sub or {}).get("expires_at") or 0)
    if exp > 0 and time.time() > exp:
        return (False, "expired", "Subscription Expired",
                "Your hosting package has expired. Please renew your subscription to restore access.", 403)

    kind = effective_kind(t)
    if require_web and kind != "web":
        return (False, "bot_only", "Telegram Bot Only Plan",
                "This workspace is on a Telegram Bot Only package. Upgrade to a Web + Bot plan to unlock the Web Admin Panel and Storefront.", 403)

    return (True, "ok", "", "", 200)


def ensure_credentials(tenant_id: str, base_url: str = "") -> dict | None:
    """Backfill short_code, admin_token, .secrets, and default shop settings for a client."""
    t = tenant(tenant_id)
    if not t:
        return None
    tid = str(t.get("id"))
    dirty = False
    if not str(t.get("short_code") or "").strip():
        t["short_code"] = generate_short_code(t.get("name") or tid)
        dirty = True
    if not str(t.get("admin_token") or "").strip():
        t["admin_token"] = generate_admin_token()
        dirty = True
    if not str(t.get("sub_status") or "").strip():
        sub = sstore.subscriptions().get(tid)
        t["sub_status"] = str((sub or {}).get("status") or "active")
        dirty = True
    if dirty:
        sstore.save()

    _write_secrets(
        tid,
        str(t.get("telegram_token") or "").strip(),
        t.get("admin_telegram_id"),
        admin_token=str(t.get("admin_token") or "").strip(),
        bot_name=str(t.get("name") or "").strip(),
    )

    sc = str(t.get("short_code") or "").strip()
    cd = normalize_custom_domain(t.get("custom_domain") or "")
    desired_store = ""
    if effective_kind(t) == "web":
        if cd:
            desired_store = f"https://{cd}/"
        elif base_url:
            desired_store = base_url.rstrip("/") + f"/s/{sc}"

    folder = _ensure_tenant_dir(tid)
    db_path = os.path.join(folder, "database.json")
    if os.path.isfile(db_path):
        try:
            import json
            with open(db_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                settings = data.setdefault("settings", {})
                changed_db = False
                if t.get("name") and (not settings.get("shop_name") or settings.get("shop_name") == "Auto Store"):
                    settings["shop_name"] = str(t.get("name"))[:60]
                    changed_db = True
                if desired_store:
                    cur_ws = str(settings.get("web_store_url") or "")
                    if not cur_ws or f"/t/{tid}/store" in cur_ws or f"/s/" in cur_ws:
                        if cur_ws != desired_store:
                            settings["web_store_url"] = desired_store
                            changed_db = True
                if t.get("admin_telegram_id"):
                    try:
                        aid = int(t["admin_telegram_id"])
                        admins = data.setdefault("admins", [])
                        if aid and aid not in admins:
                            admins.insert(0, aid)
                            changed_db = True
                    except (TypeError, ValueError):
                        pass
                if changed_db:
                    tmp = f"{db_path}.{os.getpid()}.tmp"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        json.dump(data, fh, ensure_ascii=False, indent=2)
                    os.replace(tmp, db_path)
        except Exception:
            pass
    return t


def provision(tenant_id: str, base_url: str = "") -> dict:
    """Create the tenant's data folder and an empty shop database."""
    t = tenant(tenant_id)
    if not t:
        return {"ok": False, "error": "Client not found"}
    tid = str(t.get("id"))
    if not str(t.get("short_code") or "").strip():
        t["short_code"] = generate_short_code(t.get("name") or tid)
        sstore.save()
    sc = str(t.get("short_code") or "").strip()
    cd = normalize_custom_domain(t.get("custom_domain") or "")
    folder = _ensure_tenant_dir(tid)
    db_path = os.path.join(folder, "database.json")
    if not os.path.exists(db_path):
        import copy
        import json
        import secrets as _secrets
        from storage import EMPTY_DB
        seed = copy.deepcopy(EMPTY_DB)
        if t.get("name"):
            seed.setdefault("settings", {})["shop_name"] = str(t.get("name"))[:60]
        # Always mint a unique per-tenant HMAC webhook secret on provision
        seed.setdefault("settings", {})["sms_webhook_secret"] = _secrets.token_hex(24)
        if effective_kind(t) == "web":
            if cd:
                seed.setdefault("settings", {})["web_store_url"] = f"https://{cd}/"
            elif base_url:
                seed.setdefault("settings", {})["web_store_url"] = base_url.rstrip("/") + f"/s/{sc}"
        try:
            with open(db_path, "w", encoding="utf-8") as fh:
                json.dump(seed, fh, ensure_ascii=False, indent=2)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
    ensure_credentials(tid, base_url=base_url)
    return {"ok": True, "dir": folder}
