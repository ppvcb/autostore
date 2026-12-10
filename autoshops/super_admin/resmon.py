# -*- coding: utf-8 -*-
"""
web/resmon.py — server resource monitor + plan/quota reporting.

Answers the questions the Bot Server page asks:

    TOTAL CPU  / USED CPU (%)     how big the machine is, how busy it is
    TOTAL RAM  / USED RAM         same for memory
    TOTAL DISK / USED DISK        same for storage
    PLAN       / EXPIRES         which Super Admin package this panel holds

Everything is sampled through psutil with a short memo cache — the page
polls every few seconds and a fresh sysfs/NTAPI walk on each poll would be
pure waste. Total capacity never changes, so it is cached far longer than
the live "used" figures.
"""
import glob
import os
import shutil
import subprocess
import threading
import time

try:
    import psutil
except Exception:  # pragma: no cover - psutil is a hard dep, but never crash the panel
    psutil = None

from storage import fmt_ts

# Sampling cache. `_lock` guards the two dicts because the Flask app serves
# requests on several threads at once.
_lock = threading.Lock()
_total_cache = {"at": 0.0, "data": None}   # capacity — changes only on reboot
_live_cache = {"at": 0.0, "data": None}    # usage — changes constantly
_gpu_cache = {"at": 0.0, "data": None}
_TOTAL_TTL = 60.0
_LIVE_TTL = 2.0
_GPU_TTL = 5.0

# The panel's own subscription lives under this key in `subscriptions`.
SERVER_SUBJECT = "__server__"


def dir_size_bytes(path: str) -> int:
    """Fast recursive disk usage for a tenant directory (bytes)."""
    if not path or not os.path.exists(path):
        return 0
    total = 0
    stack = [path]
    seen_inodes = set()
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            key = (st.st_dev, st.st_ino)
                            if key not in seen_inodes:
                                seen_inodes.add(key)
                                total += int(st.st_size or 0)
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def gpu_info() -> dict:
    """Detect real GPU hardware & utilization honestly (NVIDIA / Linux DRM / none)."""
    with _lock:
        cached = _gpu_cache["data"]
        if cached is not None and time.time() - _gpu_cache["at"] < _GPU_TTL:
            return cached

    devices = []
    # 1) NVIDIA SMI
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            res = subprocess.run(
                [nvidia_smi, "--query-gpu=index,name,memory.total,memory.used,utilization.gpu,temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3,
            )
            if res.returncode == 0:
                for raw in (res.stdout or "").splitlines():
                    parts = [p.strip() for p in raw.split(",")]
                    if len(parts) >= 5:
                        def _flt(v):
                            try:
                                return float(v)
                            except Exception:
                                return None
                        devices.append({
                            "index": parts[0],
                            "name": parts[1] or "NVIDIA GPU",
                            "vendor": "NVIDIA",
                            "vram_total_mb": _flt(parts[2]),
                            "vram_used_mb": _flt(parts[3]),
                            "util_pct": _flt(parts[4]),
                            "temp_c": _flt(parts[5]) if len(parts) > 5 else None,
                            "source": "nvidia-smi",
                        })
        except Exception:
            pass

    # 2) Linux DRM sysfs fallback (Intel / AMD / virtualized DRM)
    if not devices and os.name != "nt":
        vendor_map = {
            "0x10de": "NVIDIA",
            "0x1002": "AMD",
            "0x8086": "Intel",
            "0x1af4": "VirtIO",
            "0x1234": "QEMU",
        }
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]*/device/vendor")):
            try:
                with open(card, encoding="utf-8") as fh:
                    v_hex = fh.read().strip().lower()
                dev_dir = os.path.dirname(card)
                dev_id = ""
                try:
                    with open(os.path.join(dev_dir, "device"), encoding="utf-8") as fh:
                        dev_id = fh.read().strip()
                except OSError:
                    pass
                vendor = vendor_map.get(v_hex, v_hex)
                devices.append({
                    "index": str(len(devices)),
                    "name": f"{vendor} Graphics ({dev_id})" if dev_id else f"{vendor} Graphics",
                    "vendor": vendor,
                    "vram_total_mb": None,
                    "vram_used_mb": None,
                    "util_pct": None,
                    "temp_c": None,
                    "source": "sysfs-drm",
                })
            except OSError:
                continue

    # 3) lspci VGA fallback if available
    if not devices:
        lspci_bin = shutil.which("lspci")
        if lspci_bin:
            try:
                res = subprocess.run([lspci_bin], capture_output=True, text=True, timeout=2)
                if res.returncode == 0:
                    for line in (res.stdout or "").splitlines():
                        low = line.lower()
                        if any(k in low for k in ("vga compatible controller", "3d controller", "display controller")):
                            name = line.split(":", 2)[-1].strip()
                            devices.append({
                                "index": str(len(devices)),
                                "name": name,
                                "vendor": "PCIe",
                                "vram_total_mb": None,
                                "vram_used_mb": None,
                                "util_pct": None,
                                "temp_c": None,
                                "source": "lspci",
                            })
            except Exception:
                pass

    primary = devices[0] if devices else None
    out = {
        "available": bool(devices),
        "count": len(devices),
        "devices": devices,
        "primary": primary,
        "label": (primary.get("name") if primary else "No discrete GPU attached (CPU host)"),
        "util_pct": (primary.get("util_pct") if primary else None),
        "vram_used_mb": (primary.get("vram_used_mb") if primary else None),
        "vram_total_mb": (primary.get("vram_total_mb") if primary else None),
    }
    with _lock:
        _gpu_cache["at"] = time.time()
        _gpu_cache["data"] = out
    return out


def _disk_paths():
    """Paths whose free space represents 'the storage this panel uses'.

    The project directory is the primary answer (that is where the bot,
    its database and its logs live). ``/`` is added on POSIX because a
    project tree can sit on a small separate mount while the real volume
    is the root filesystem. On Windows the project drive IS the system
    drive, so adding it twice would double-count.
    """
    paths = []
    try:
        paths.append(os.path.abspath(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))))   # repo root (web/..)
    except Exception:
        pass
    if os.name != "nt":
        paths.append("/")
    return paths


def _capacity() -> dict:
    """Static machine size: CPU cores, RAM bytes, disk bytes."""
    with _lock:
        cached = _total_cache["data"]
        if cached is not None and time.time() - _total_cache["at"] < _TOTAL_TTL:
            return cached

    out = {
        "cpu_count": 0,
        "cpu_count_physical": 0,
        "cpu_model": "",
        "cpu_max_mhz": 0.0,
        "ram_total": 0,
        "disk_total": 0,
        "disk_used": 0,
        "disk_free": 0,
    }

    if psutil is not None:
        try:
            out["cpu_count"] = int(psutil.cpu_count(logical=True) or 0)
            out["cpu_count_physical"] = int(psutil.cpu_count(logical=False) or 0)
        except Exception:
            pass
        try:
            out["ram_total"] = int(psutil.virtual_memory().total)
        except Exception:
            pass
        try:
            freq = psutil.cpu_freq()
            if freq is not None:
                out["cpu_max_mhz"] = float(getattr(freq, "max", 0) or 0)
        except Exception:
            pass
        try:
            # Brand string — cheap enough to read once per minute.
            brand = ""
            if os.name == "nt":
                import winreg
                k = winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
                brand = str(winreg.QueryValueEx(k, "ProcessorNameString")[0] or "")
                winreg.CloseKey(k)
            else:
                with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.lower().startswith("model name"):
                            brand = line.split(":", 1)[-1].strip()
                            break
            out["cpu_model"] = brand
        except Exception:
            out["cpu_model"] = out.get("cpu_model") or ""

    # Disk: sum across the paths, but never double-count one filesystem.
    seen = set()
    total = used = free = 0
    for p in _disk_paths():
        try:
            st = shutil.disk_usage(p)
        except Exception:
            continue
        key = (st.total, st.free)
        if key in seen:
            continue
        seen.add(key)
        total += st.total
        used += st.used
        free += st.free
    out["disk_total"] = int(total)
    out["disk_used"] = int(used)
    out["disk_free"] = int(free)

    with _lock:
        _total_cache["at"] = time.time()
        _total_cache["data"] = out
    return out


def _usage(cpu_percent: float, pid: int = None) -> dict:
    """Live figures: whole-machine CPU/RAM, disk, GPU, load avg, network, and bot process."""
    out = {
        "cpu_percent": float(cpu_percent or 0.0),
        "cpu_per_core": [],
        "load_avg": [],
        "uptime_sec": 0,
        "ram_used": 0,
        "ram_available": 0,
        "ram_percent": 0.0,
        "swap_percent": 0.0,
        "disk_used": 0,
        "disk_percent": 0.0,
        "net_sent": 0,
        "net_recv": 0,
        "gpu": gpu_info(),
        "bot_cpu_percent": None,
        "bot_ram_mb": None,
        "bot_ram_percent": None,
    }
    try:
        if hasattr(os, "getloadavg"):
            out["load_avg"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    if psutil is None:
        return out
    try:
        out["uptime_sec"] = max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        pass
    try:
        out["cpu_per_core"] = [round(float(x), 1) for x in
                               psutil.cpu_percent(interval=None, percpu=True)]
    except Exception:
        pass
    try:
        vm = psutil.virtual_memory()
        out["ram_used"] = int(vm.used)
        out["ram_available"] = int(vm.available)
        out["ram_percent"] = float(vm.percent)
    except Exception:
        pass
    try:
        out["swap_percent"] = float(psutil.swap_memory().percent)
    except Exception:
        pass
    try:
        nio = psutil.net_io_counters()
        if nio:
            out["net_sent"] = int(nio.bytes_sent)
            out["net_recv"] = int(nio.bytes_recv)
    except Exception:
        pass
    try:
        st = shutil.disk_usage(_disk_paths()[0])
        out["disk_used"] = int(st.used)
        out["disk_percent"] = round(100.0 * st.used / st.total, 1) if st.total else 0.0
    except Exception:
        pass
    # The bot process only — that is the workload we actually meter against
    # a package's CPU/RAM quota.
    if pid:
        try:
            p = psutil.Process(int(pid))
            out["bot_cpu_percent"] = float(p.cpu_percent(interval=None))
            rss = int(p.memory_info().rss)
            out["bot_ram_mb"] = round(rss / (1024 * 1024), 1)
            out["bot_ram_percent"] = round(100.0 * rss / max(1, _capacity()["ram_total"]), 2)
        except Exception:
            pass
    return out


def sample(cpu_percent: float = None, pid: int = None) -> dict:
    """Capacity + usage in one payload (memoised, thread-safe).

    ``cpu_percent`` may be supplied by the caller (botsrv already spends a
    200 ms interval sampling the bot) — otherwise psutil's non-blocking
    call is used, which needs TWO samples to produce a number. We prime it
    on first use so the very first poll is not 0.0 for no reason.
    """
    cap = _capacity()

    with _lock:
        cached = _live_cache["data"]
        if cached is not None and time.time() - _live_cache["at"] < _LIVE_TTL:
            live = dict(cached)
        else:
            live = None

    if live is None:
        if cpu_percent is None and psutil is not None:
            try:
                # interval=None returns the usage since the previous call;
                # the first call in a process therefore reports 0.0. Prime
                # it once with a tiny blocking sample so page one is real.
                if getattr(sample, "_primed", False) is False:
                    cpu_percent = psutil.cpu_percent(interval=0.15)
                    sample._primed = True
                else:
                    cpu_percent = psutil.cpu_percent(interval=None)
            except Exception:
                cpu_percent = 0.0
        live = _usage(cpu_percent or 0.0, pid=pid)
        with _lock:
            _live_cache["at"] = time.time()
            _live_cache["data"] = dict(live)
    else:
        # A caller-supplied reading is fresher than our 2 s memo — fold it in.
        if cpu_percent is not None:
            live["cpu_percent"] = float(cpu_percent)
        if pid and live.get("bot_cpu_percent") is None:
            live.update(_usage(live.get("cpu_percent") or 0.0, pid=pid))

    return {"capacity": cap, "usage": live}


def invalidate() -> None:
    """Drop the memo (called after start/stop so a new PID is sampled)."""
    with _lock:
        _live_cache["at"] = 0.0
        _live_cache["data"] = None
        _total_cache["at"] = 0.0
        _total_cache["data"] = None


def plan_report(at: float = None) -> dict:
    """This panel's package: name, tier, kind, quota and expiry.

    Reads the Super Admin store (its own file), NOT database.json — the
    bot rewrites database.json wholesale and would erase a package.

    Returns a dict with ``plan`` (None when the panel holds no live
    package) plus a flat ``expires_at``/``expires_label`` so the Bot
    Server page can render the Expiry card without touching storage.
    """
    from storage import now
    at = now() if at is None else float(at)

    out = {
        "plan": None,
        "subscription": None,
        "expires_at": 0.0,
        "expires_label": "—",
        "days_left": None,
        "expired": False,
        # quota in the units the page shows
        "cpu_pct": None,
        "ram_mb": None,
        "storage_mb": None,
        "kind": "",
        "price": None,
        "tier": "",
        "name": "",
    }
    try:
        from super_admin import store as sstore
        sub, plan = sstore.active_subscription(SERVER_SUBJECT, at=at)
        raw = sstore.subscription(SERVER_SUBJECT)
    except Exception:
        return out

    if raw:
        out["subscription"] = dict(raw)
        exp = float(raw.get("expires_at") or 0)
        out["expires_at"] = exp
        if exp:
            out["expires_label"] = fmt_ts(exp)
            left = exp - at
            out["days_left"] = int(left // 86400)
            out["expired"] = left <= 0

    if plan:
        out["plan"] = dict(plan)
        out["name"] = str(plan.get("name") or "")
        out["tier"] = str(plan.get("tier") or "")
        out["kind"] = str(plan.get("kind") or "")
        out["cpu_pct"] = plan.get("cpu_pct")
        out["ram_mb"] = plan.get("ram_mb")
        out["storage_mb"] = plan.get("storage_mb")
        out["price"] = plan.get("price")
    return out


def quota_usage(plan: dict, cap: dict, use: dict) -> dict:
    """How much of each package limit is consumed, in percent (0-100+).

    CPU is metered against the WHOLE machine (a 10 % package means 10 % of
    every core), RAM against total memory, storage against the disk the
    panel writes to. Over-quota values are allowed to exceed 100 so the UI
    can turn the bar red instead of clamping a violation to look healthy.
    """
    if not plan:
        return {"cpu": None, "ram": None, "storage": None, "over": False}

    def _pct(used, total):
        try:
            used = float(used or 0)
            total = float(total or 0)
            if total <= 0:
                return None
            return round(100.0 * used / total, 1)
        except Exception:
            return None

    cpu_limit = plan.get("cpu_pct")
    ram_limit = plan.get("ram_mb")
    stor_limit = plan.get("storage_mb")

    # CPU quota is a PERCENT of the machine, so "used" is already a percent.
    cpu = None
    if cpu_limit:
        try:
            cpu = round(float(use.get("cpu_percent") or 0) / float(cpu_limit) * 100.0, 1)
        except Exception:
            cpu = None

    ram = None
    if ram_limit:
        ram = _pct((use.get("ram_used") or 0) / (1024 * 1024), ram_limit)

    storage = None
    if stor_limit:
        storage = _pct((use.get("disk_used") or 0) / (1024 * 1024), stor_limit)

    over = any(v is not None and v > 100 for v in (cpu, ram, storage))
    return {"cpu": cpu, "ram": ram, "storage": storage, "over": over}


def full_report(pid: int = None, cpu_percent: float = None) -> dict:
    """Everything the Bot Server page needs, in one call."""
    s = sample(cpu_percent=cpu_percent, pid=pid)
    plan = plan_report()
    used = quota_usage(plan.get("plan"), s["capacity"], s["usage"])
    return {
        "capacity": s["capacity"],
        "usage": s["usage"],
        "plan": plan,
        "quota_used": used,
    }
