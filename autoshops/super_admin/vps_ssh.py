# -*- coding: utf-8 -*-
"""
super_admin/vps_ssh.py — Pure-Python SSH Keypair Generator, Real SSH Connector,
Multi-Runtime Detector, and 1-Click Agent Deployer for External VPS Hosting.
"""
from __future__ import annotations

import base64
import hashlib
import importlib
import io
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time

try:
    import paramiko
except Exception:
    paramiko = None

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
except Exception:
    serialization = None
    ed25519 = None
    rsa = None

_SSH_DEPS_LOCK = threading.Lock()


def ensure_ssh_deps() -> tuple[bool, str]:
    """Ensure paramiko and cryptography are installed & loaded into globals."""
    global paramiko, serialization, ed25519, rsa
    if paramiko is not None and serialization is not None:
        return True, ""
    with _SSH_DEPS_LOCK:
        # Try direct re-import first (e.g., if background setup just finished)
        importlib.invalidate_caches()
        if paramiko is None:
            try:
                paramiko = importlib.import_module("paramiko")
            except Exception:
                paramiko = None
        if serialization is None:
            try:
                _ser = importlib.import_module("cryptography.hazmat.primitives.serialization")
                _ed = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
                _rsa = importlib.import_module("cryptography.hazmat.primitives.asymmetric.rsa")
                serialization, ed25519, rsa = _ser, _ed, _rsa
            except Exception:
                pass
        if paramiko is not None and serialization is not None:
            return True, ""

        missing = []
        if serialization is None:
            missing.append("cryptography==44.0.0")
        if paramiko is None:
            missing.append("paramiko==3.5.1")
        if not missing:
            return True, ""

        # Install missing packages automatically using active interpreter pip
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--prefer-binary", *missing],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if proc.returncode != 0:
                err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
                return False, "Auto-install failed: " + (" ".join(err_tail) or f"pip exit {proc.returncode}")
        except Exception as exc:
            return False, f"Auto-install failed: {exc}"

        importlib.invalidate_caches()
        try:
            if paramiko is None:
                paramiko = importlib.import_module("paramiko")
            if serialization is None:
                serialization = importlib.import_module("cryptography.hazmat.primitives.serialization")
                ed25519 = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
                rsa = importlib.import_module("cryptography.hazmat.primitives.asymmetric.rsa")
        except Exception as exc:
            return False, f"SSH library import failed after install: {exc}"
        return (paramiko is not None and serialization is not None), ""


_CATASTROPHIC_RE = re.compile(
    r"(?::\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:|\brm\s+-[^\s]*r[^\s]*\s+/(?:\s*$|\s+\*|--no-preserve-root))",
    re.IGNORECASE,
)


def is_catastrophic_vps_cmd(cmd: str) -> str:
    """Return reason string only for catastrophic typos like fork-bombs or `rm -rf /`."""
    s = str(cmd or "").strip()
    if not s:
        return "Empty command"
    if _CATASTROPHIC_RE.search(s):
        return "Blocked catastrophic command (fork bomb or root filesystem wipe)"
    return ""


def openssh_fingerprint(public_key: str) -> str:
    """Compute OpenSSH-style SHA256:... fingerprint from an OpenSSH public key line."""
    parts = str(public_key or "").strip().split()
    if len(parts) < 2:
        return ""
    try:
        blob = base64.b64decode(parts[1].encode("ascii"))
        digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
        return f"SHA256:{digest}"
    except Exception:
        return ""


def generate_ssh_keypair(key_type: str = "ed25519", comment: str = "autostore-vps") -> dict:
    """Generate a real Ed25519 or RSA-3072 OpenSSH keypair in pure Python."""
    kt = str(key_type or "ed25519").strip().lower()
    if kt not in ("ed25519", "rsa"):
        kt = "ed25519"
    clean_comment = re.sub(r"[^A-Za-z0-9_.@-]+", "-", str(comment or "autostore-vps")).strip("-") or "autostore-vps"

    ok_deps, dep_err = ensure_ssh_deps()
    if not ok_deps or serialization is None:
        return {"ok": False, "error": dep_err or "Cryptography library not installed on server."}

    try:
        if kt == "ed25519" and ed25519 is not None:
            priv_obj = ed25519.Ed25519PrivateKey.generate()
        elif rsa is not None:
            kt = "rsa"
            priv_obj = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        else:
            return {"ok": False, "error": "Asymmetric key generator unavailable."}

        priv_bytes = priv_obj.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.OpenSSH,
            encryption_algorithm=serialization.NoEncryption(),
        )
        pub_bytes = priv_obj.public_key().public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        )
        public_key = f"{pub_bytes.decode('ascii')} {clean_comment}"
        private_key = priv_bytes.decode("utf-8")
        return {
            "ok": True,
            "key_type": kt,
            "public_key": public_key,
            "private_key": private_key,
            "fingerprint": openssh_fingerprint(public_key),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def derive_public_key_info(private_key_pem: str, comment: str = "autostore-vps") -> dict:
    """Derive public key & fingerprint from a pasted private key without exposing the secret."""
    raw = str(private_key_pem or "").strip()
    if not raw:
        return {"ok": False, "public_key": "", "fingerprint": "", "key_type": ""}
    ensure_ssh_deps()
    if serialization is None:
        return {"ok": False, "public_key": "", "fingerprint": "", "key_type": ""}
    data = raw.encode("utf-8")
    priv_obj = None
    try:
        priv_obj = serialization.load_ssh_private_key(data, password=None)
    except Exception:
        try:
            priv_obj = serialization.load_pem_private_key(data, password=None)
        except Exception:
            priv_obj = None
    if priv_obj is None:
        return {"ok": False, "public_key": "", "fingerprint": "", "key_type": ""}
    try:
        pub_str = priv_obj.public_key().public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        ).decode("ascii")
        kt = "ed25519" if pub_str.startswith("ssh-ed25519") else ("rsa" if pub_str.startswith("ssh-rsa") else "ssh")
        full_pub = f"{pub_str} {comment}".strip()
        return {
            "ok": True,
            "key_type": kt,
            "public_key": full_pub,
            "fingerprint": openssh_fingerprint(full_pub),
        }
    except Exception:
        return {"ok": False, "public_key": "", "fingerprint": "", "key_type": ""}


def _load_paramiko_pkey(pem_text: str):
    if paramiko is None or not pem_text:
        return None
    clean = str(pem_text).replace("\r\n", "\n").strip() + "\n"
    loaders = []
    for attr in ("Ed25519Key", "RSAKey", "ECDSAKey"):
        cls = getattr(paramiko, attr, None)
        if cls is not None:
            loaders.append(cls)
    last_err = None
    for cls in loaders:
        try:
            return cls.from_private_key(io.StringIO(clean))
        except Exception as exc:
            last_err = exc
            continue
    if last_err:
        raise ValueError(f"Invalid SSH private key: {last_err}")
    return None


def resolve_node_ssh_creds(node: dict) -> dict:
    """Resolve effective host, port, user, password, and private key for a VPS Hosting node."""
    priv_key = str(node.get("ssh_key") or "").strip()
    key_id = str(node.get("ssh_key_id") or "").strip()
    if not priv_key and key_id:
        try:
            from super_admin import store as sstore
            for k in sstore.ssh_keys():
                if isinstance(k, dict) and str(k.get("id") or "") == key_id:
                    priv_key = str(k.get("private_key") or "").strip()
                    break
        except Exception:
            pass
    return {
        "host": str(node.get("host") or "").strip(),
        "port": int(node.get("port") or 22),
        "user": str(node.get("user") or "root").strip() or "root",
        "password": str(node.get("ssh_password") or ""),
        "private_key": priv_key,
    }


def connect_ssh(node: dict, timeout: float = 8.0):
    """Open an authenticated Paramiko SSHClient to the remote VPS Hosting server."""
    ok_deps, dep_err = ensure_ssh_deps()
    if not ok_deps or paramiko is None:
        raise RuntimeError(dep_err or "SSH client library (paramiko) is not installed on this server.")
    creds = resolve_node_ssh_creds(node)
    host = creds["host"]
    port = creds["port"]
    user = creds["user"]
    password = creds["password"]
    priv_pem = creds["private_key"]

    if not host:
        raise ValueError("VPS host/IP is missing.")
    if not priv_pem and not password:
        raise ValueError("No SSH private key or SSH password configured for this VPS.")

    pkey = _load_paramiko_pkey(priv_pem) if priv_pem else None
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        connect_kw = {
            "hostname": host,
            "port": port,
            "username": user,
            "timeout": timeout,
            "banner_timeout": timeout,
            "auth_timeout": timeout,
            "look_for_keys": False,
            "allow_agent": False,
        }
        if pkey is not None and password:
            try:
                client.connect(**connect_kw, pkey=pkey)
                return client, "ssh_key"
            except Exception:
                client.connect(**connect_kw, password=password)
                return client, "ssh_password"
        if pkey is not None:
            client.connect(**connect_kw, pkey=pkey)
            return client, "ssh_key"
        client.connect(**connect_kw, password=password)
        return client, "ssh_password"
    except Exception:
        try:
            client.close()
        except Exception:
            pass
        raise


_RUNTIME_PATH_SETUP = (
    'export DEBIAN_FRONTEND=noninteractive TERM=xterm-256color; '
    'for _nvm_d in "$HOME"/.nvm/versions/node/*/bin; do [ -d "$_nvm_d" ] && PATH="$_nvm_d:$PATH"; done; '
    'export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/go/bin:$HOME/.cargo/bin:$HOME/.deno/bin:$HOME/.bun/bin:$HOME/.local/bin:$PATH"; '
)

_PROBE_SCRIPT = _RUNTIME_PATH_SETUP + r"""
OS_NAME="$(grep -m1 '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '"' || uname -sr)"
CORES="$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1)"
read RAM_T RAM_U <<< "$(free -m 2>/dev/null | awk 'NR==2{print $2, $3}' || echo '0 0')"
read D_TOT D_USED <<< "$(df -BG / 2>/dev/null | awk 'NR==2{gsub(/G/,"",$2); gsub(/G/,"",$3); print $2, $3}' || echo '0 0')"
UPTIME="$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 0)"
LOAD="$(awk '{print $1" "$2" "$3}' /proc/loadavg 2>/dev/null || echo '')"
CPU_P="$(top -bn1 2>/dev/null | awk '/Cpu\(s\)/{for(i=1;i<=NF;i++) if($i~/id,/) {gsub(/,/,"",$(i-1)); printf "%.1f", 100-$(i-1); exit}}' || echo 0)"
GPU="$(command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n1 || echo '')"
echo "OS=$OS_NAME"
echo "CORES=$CORES"
echo "RAM_TOTAL=$RAM_T"
echo "RAM_USED=$RAM_U"
echo "DISK_TOTAL=$D_TOT"
echo "DISK_USED=$D_USED"
echo "UPTIME=$UPTIME"
echo "LOAD=$LOAD"
echo "CPU_PCT=${CPU_P:-0}"
echo "GPU=$GPU"
for bin in python3 pip3 node npm npx pm2 yarn pnpm bun deno java javac mvn gradle php composer go rustc cargo ruby gcc g++ dotnet docker nginx git; do
  if command -v "$bin" >/dev/null 2>&1; then
    if [ "$bin" = "java" ] || [ "$bin" = "javac" ]; then
      v="$("$bin" -version 2>&1 | head -n1)"
    elif [ "$bin" = "go" ]; then
      v="$("$bin" version 2>&1 | head -n1)"
    else
      v="$("$bin" --version 2>&1 | head -n1)"
    fi
    echo "RT:$bin=$v"
  fi
done
"""


def _parse_probe_output(stdout: str) -> tuple[dict, dict]:
    metrics = {}
    runtimes = {}
    for line in str(stdout or "").splitlines():
        if line.startswith("RT:") and "=" in line:
            k, v = line[3:].split("=", 1)
            runtimes[k.strip()] = v.strip()[:64]
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if k == "OS" and v:
            metrics["os_detected"] = v[:80]
        elif k == "CORES" and v.isdigit():
            metrics["cpu_cores"] = int(v)
        elif k == "RAM_TOTAL" and v.isdigit():
            metrics["ram_total_mb"] = int(v)
        elif k == "RAM_USED" and v.isdigit():
            metrics["ram_used_mb"] = int(v)
        elif k == "DISK_TOTAL":
            try:
                metrics["disk_total_gb"] = round(float(v), 1)
            except ValueError:
                pass
        elif k == "DISK_USED":
            try:
                metrics["disk_used_gb"] = round(float(v), 1)
            except ValueError:
                pass
        elif k == "UPTIME" and v.isdigit():
            metrics["uptime_sec"] = int(v)
        elif k == "LOAD" and v:
            metrics["load_avg"] = v
        elif k == "CPU_PCT":
            try:
                metrics["cpu_pct"] = round(float(v), 1)
            except ValueError:
                pass
        elif k == "GPU" and v:
            metrics["gpu_name"] = v[:80]
    if runtimes:
        metrics["runtimes"] = runtimes
    return metrics, runtimes


def probe_ssh_node(node: dict, timeout: float = 8.0) -> dict:
    """Connect over SSH and gather live OS, hardware, and installed language runtimes."""
    t0 = time.monotonic()
    client, auth_used = connect_ssh(node, timeout=timeout)
    try:
        _stdin, stdout, stderr = client.exec_command("bash -s", timeout=timeout)
        _stdin.write(_PROBE_SCRIPT)
        _stdin.channel.shutdown_write()
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        metrics, runtimes = _parse_probe_output(out)
        if not metrics and err.strip():
            raise RuntimeError(err.strip()[:220])
        metrics["latency_ms"] = latency_ms
        return {"ok": True, "auth_used": auth_used, "metrics": metrics, "runtimes": runtimes}
    finally:
        try:
            client.close()
        except Exception:
            pass


def run_ssh_command(node: dict, cmd: str, cwd: str = "", timeout: int = 240) -> dict:
    """Execute a full management / install / diagnostic command on the VPS over SSH."""
    clean_cmd = str(cmd or "").strip()
    bad = is_catastrophic_vps_cmd(clean_cmd)
    if bad:
        return {"ok": False, "error": bad, "cwd": cwd or "~"}

    cur_cwd = str(cwd or "").strip()
    if cur_cwd in ("", "~", "/"):
        cur_cwd_expr = ""
    else:
        cur_cwd_expr = f"cd {shlex.quote(cur_cwd)} && "

    # Handle bare `cd <path>` so working directory stays sticky across prompts
    if clean_cmd == "cd" or clean_cmd.startswith("cd "):
        target = clean_cmd[2:].strip()
        if (target.startswith('"') and target.endswith('"')) or (target.startswith("'") and target.endswith("'")):
            target = target[1:-1]
        if not target or target == "~":
            resolved = ""
            shell_cmd = 'printf "%s" "$HOME"'
        else:
            shell_cmd = f"{cur_cwd_expr}cd {shlex.quote(target)} && pwd"
            resolved = None
        client, _ = connect_ssh(node, timeout=10)
        try:
            _si, so, se = client.exec_command(shell_cmd, timeout=20)
            out = so.read().decode("utf-8", "replace").strip()
            err = se.read().decode("utf-8", "replace").strip()
            rc = so.channel.recv_exit_status()
            if rc != 0:
                return {"ok": False, "error": err or f"Directory not found: {target}", "cwd": cur_cwd or "~"}
            new_cwd = resolved if resolved is not None else (out.splitlines()[-1].strip() if out else "~")
            return {"ok": True, "output": "", "cwd": new_cwd or "~", "exit_code": 0}
        finally:
            client.close()

    wrapped = (
        _RUNTIME_PATH_SETUP
        + cur_cwd_expr
        + clean_cmd
    )
    client, auth_used = connect_ssh(node, timeout=12)
    try:
        _si, so, se = client.exec_command(wrapped, timeout=timeout, get_pty=False)
        out = so.read().decode("utf-8", "replace")
        err = se.read().decode("utf-8", "replace")
        rc = so.channel.recv_exit_status()
        combined = (out + (("\n" + err) if err and out else err))[:24000]
        return {
            "ok": rc == 0 or bool(out),
            "output": combined,
            "error": "" if (rc == 0 or bool(out)) else (combined or f"Command exited with code {rc}"),
            "cwd": cur_cwd or "~",
            "exit_code": rc,
            "auth_used": auth_used,
        }
    except (socket.timeout, TimeoutError):
        return {
            "ok": False,
            "error": f"Remote VPS command timed out after {int(timeout)}s (heavy install may still be finishing).",
            "cwd": cur_cwd or "~",
            "exit_code": -1,
        }
    finally:
        try:
            client.close()
        except Exception:
            pass


_SUDO_HELP = r"""
SUDO=""; [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1 && SUDO="sudo -n"
"""

RUNTIME_CATALOG = [
    {
        "id": "all_viral",
        "label": "All Viral Stack",
        "desc": "Node.js 20 + PM2, Python 3 + pip, Java JDK, PHP + Composer, Go, C/C++ (GCC/G++), Git",
        "icon": "fa-layer-group",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
set +e
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y
  $SUDO apt-get install -y curl wget git unzip build-essential gcc g++ make python3 python3-pip python3-venv default-jdk php-cli php-curl php-mbstring golang-go
  if ! command -v node >/dev/null 2>&1; then
    curl -fsSL https://deb.nodesource.com/setup_20.x | $SUDO bash -
    $SUDO apt-get install -y nodejs
  fi
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y curl wget git unzip gcc gcc-c++ make python3 python3-pip java-17-openjdk-devel php-cli php-json golang
  if ! command -v node >/dev/null 2>&1; then
    curl -fsSL https://rpm.nodesource.com/setup_20.x | $SUDO bash -
    $SUDO $PKG install -y nodejs
  fi
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache curl wget git bash build-base python3 py3-pip openjdk17 nodejs npm php php-cli go
fi
command -v npm >/dev/null 2>&1 && $SUDO npm install -g pm2 tsx 2>/dev/null || true
echo "=== INSTALLED RUNTIMES SUMMARY ==="
for b in python3 pip3 node npm pm2 java javac php go gcc g++ git; do
  command -v "$b" >/dev/null 2>&1 && echo "$b: $("$b" --version 2>&1 | head -n1)"
done
""",
    },
    {
        "id": "nodejs",
        "label": "Node.js 20 + PM2 + TSX",
        "desc": "Node.js 20 LTS, npm, npx, TypeScript runner (tsx), yarn & PM2 process manager",
        "icon": "fa-brands fa-node-js",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y curl ca-certificates gnupg
  curl -fsSL https://deb.nodesource.com/setup_20.x | $SUDO bash -
  $SUDO apt-get install -y nodejs
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y curl && curl -fsSL https://rpm.nodesource.com/setup_20.x | $SUDO bash -
  $SUDO $PKG install -y nodejs
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache nodejs npm
fi
$SUDO npm install -g pm2 tsx yarn
node -v && npm -v && pm2 -v
""",
    },
    {
        "id": "python",
        "label": "Python 3 + pip + venv",
        "desc": "Python 3, pip3, virtualenv, gcc & python3-dev for bots & AI scripts",
        "icon": "fa-brands fa-python",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y python3 python3-pip python3-venv python3-dev gcc build-essential
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y python3 python3-pip python3-devel gcc make
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache python3 py3-pip python3-dev gcc musl-dev
fi
python3 --version && pip3 --version
""",
    },
    {
        "id": "java",
        "label": "Java (JDK + javac + Maven)",
        "desc": "OpenJDK runtime & compiler (java, javac) + Apache Maven",
        "icon": "fa-brands fa-java",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y default-jdk maven
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y java-17-openjdk-devel maven
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache openjdk17 maven
fi
java -version && javac -version
""",
    },
    {
        "id": "php",
        "label": "PHP + Composer",
        "desc": "PHP CLI + cURL/MBString/XML/Zip extensions + Composer",
        "icon": "fa-brands fa-php",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y php php-cli php-curl php-mbstring php-xml php-zip unzip curl
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y php-cli php-json php-mbstring php-xml unzip curl
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache php php-cli php-curl php-mbstring php-openssl curl
fi
if ! command -v composer >/dev/null 2>&1; then
  curl -sS https://getcomposer.org/installer | php && $SUDO mv composer.phar /usr/local/bin/composer 2>/dev/null || true
fi
php -v
""",
    },
    {
        "id": "go",
        "label": "Go (Golang)",
        "desc": "Official Go toolchain for high-performance APIs & bots",
        "icon": "fa-brands fa-golang",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y golang-go
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y golang
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache go
fi
go version
""",
    },
    {
        "id": "rust",
        "label": "Rust (rustc + cargo)",
        "desc": "Rust compiler & Cargo package manager via rustup",
        "icon": "fa-brands fa-rust",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if ! command -v rustc >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    $SUDO apt-get update -y && $SUDO apt-get install -y curl build-essential
  fi
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
fi
export PATH="$HOME/.cargo/bin:$PATH"
rustc --version && cargo --version
""",
    },
    {
        "id": "cpp",
        "label": "C / C++ (GCC + G++ + CMake)",
        "desc": "GNU GCC, G++, Make & CMake C/C++ build suite",
        "icon": "fa-solid fa-microchip",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y build-essential gcc g++ make cmake
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y gcc gcc-c++ make cmake
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache build-base gcc g++ make cmake
fi
gcc --version | head -n1 && g++ --version | head -n1
""",
    },
    {
        "id": "bun_deno",
        "label": "Bun + Deno",
        "desc": "Ultra-fast modern JavaScript / TypeScript runtimes",
        "icon": "fa-solid fa-bolt",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y curl unzip
fi
curl -fsSL https://bun.sh/install | bash || true
curl -fsSL https://deno.land/install.sh | sh -s -- -y || true
export PATH="$HOME/.bun/bin:$HOME/.deno/bin:$PATH"
(command -v bun >/dev/null 2>&1 && bun --version) || true
(command -v deno >/dev/null 2>&1 && deno --version | head -n1) || true
""",
    },
    {
        "id": "ruby",
        "label": "Ruby + Bundler",
        "desc": "Ruby interpreter & Gem/Bundler package manager",
        "icon": "fa-solid fa-gem",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y ruby-full
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y ruby ruby-devel
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache ruby ruby-dev
fi
$SUDO gem install bundler 2>/dev/null || gem install bundler || true
ruby -v
""",
    },
    {
        "id": "docker",
        "label": "Docker + Compose",
        "desc": "Docker Engine & Compose plugin for containerized apps",
        "icon": "fa-brands fa-docker",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | $SUDO sh
fi
$SUDO systemctl enable --now docker 2>/dev/null || true
docker --version
""",
    },
    {
        "id": "nginx",
        "label": "Nginx + Certbot + Git",
        "desc": "Nginx reverse proxy, SSL Certbot & Git",
        "icon": "fa-solid fa-globe",
        "script": _RUNTIME_PATH_SETUP + _SUDO_HELP + r"""
if command -v apt-get >/dev/null 2>&1; then
  $SUDO apt-get update -y && $SUDO apt-get install -y nginx certbot python3-certbot-nginx git ufw
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  PKG=$(command -v dnf || command -v yum)
  $SUDO $PKG install -y nginx certbot git
elif command -v apk >/dev/null 2>&1; then
  $SUDO apk add --no-cache nginx certbot git
fi
nginx -v 2>&1 && git --version
""",
    },
]


def get_runtime_catalog() -> list[dict]:
    return [
        {"id": r["id"], "label": r["label"], "desc": r["desc"], "icon": r["icon"]}
        for r in RUNTIME_CATALOG
    ]


def install_runtime_on_node(node: dict, runtime_id: str, timeout: int = 240) -> dict:
    """Install a language runtime / stack on a remote VPS over Agent HTTP or SSH."""
    spec = next((r for r in RUNTIME_CATALOG if r["id"] == str(runtime_id or "").strip()), None)
    if not spec:
        return {"ok": False, "error": f"Unknown language/stack '{runtime_id}'."}

    agent_url = str(node.get("agent_url") or "").strip().rstrip("/")
    creds = resolve_node_ssh_creds(node)
    has_ssh = bool(creds.get("private_key") or creds.get("password"))

    if agent_url:
        try:
            import requests as _req
            resp = _req.post(
                agent_url + "/",
                headers={"X-Agent-Key": str(node.get("agent_key") or "")},
                json={"cmd": spec["script"], "cwd": "/"},
                timeout=timeout + 5,
            )
            j = resp.json()
            if j.get("ok") or not has_ssh:
                return {
                    "ok": bool(j.get("ok")),
                    "output": str(j.get("output") or ""),
                    "error": "" if j.get("ok") else str(j.get("error") or "Agent install failed"),
                    "label": spec["label"],
                }
        except Exception as exc:
            if not has_ssh:
                return {"ok": False, "error": f"VPS Agent error: {exc}"}

    if has_ssh:
        res = run_ssh_command(node, spec["script"], cwd="/", timeout=timeout)
        res["label"] = spec["label"]
        return res

    return {"ok": False, "error": "VPS needs SSH Key, SSH Password, or Hosting Agent configured."}


def build_agent_script(agent_key: str, port: int = 9105) -> str:
    """Return a ready-to-run VPS Hosting Agent installer script (metrics + 240s shell + multi-language detection)."""
    return f"""cat <<'EOF' > /tmp/autostore_agent.py
import glob, json, os, platform, shutil, subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
KEY = {agent_key!r}
RUNTIMES = (
    'python3', 'pip3', 'node', 'npm', 'npx', 'pm2', 'yarn', 'pnpm',
    'bun', 'deno', 'java', 'javac', 'mvn', 'gradle', 'php', 'composer',
    'go', 'rustc', 'cargo', 'ruby', 'gcc', 'g++', 'dotnet', 'docker', 'nginx', 'git'
)

def _full_env():
    env = dict(os.environ)
    env['DEBIAN_FRONTEND'] = 'noninteractive'
    env['TERM'] = 'xterm-256color'
    home = os.path.expanduser('~')
    extra = [
        '/usr/local/sbin', '/usr/local/bin', '/usr/sbin', '/usr/bin', '/sbin', '/bin',
        '/usr/local/go/bin',
        os.path.join(home, '.cargo', 'bin'),
        os.path.join(home, '.deno', 'bin'),
        os.path.join(home, '.bun', 'bin'),
        os.path.join(home, '.local', 'bin'),
    ] + sorted(glob.glob(os.path.join(home, '.nvm', 'versions', 'node', '*', 'bin')))
    cur = env.get('PATH', '')
    env['PATH'] = ':'.join(p for p in extra if os.path.isdir(p)) + (':' + cur if cur else '')
    return env

def _detect_runtimes():
    out = {{}}
    env = _full_env()
    for b in RUNTIMES:
        if shutil.which(b, path=env.get('PATH')):
            try:
                args = [b, '-version'] if b in ('java', 'javac') else ([b, 'version'] if b == 'go' else [b, '--version'])
                r = subprocess.run(args, env=env, capture_output=True, text=True, timeout=3)
                txt = (r.stdout or r.stderr or 'installed').strip().splitlines()
                out[b] = (txt[0][:64] if txt else 'installed')
            except Exception:
                out[b] = 'installed'
    return out

class H(BaseHTTPRequestHandler):
    def _auth(self): return self.headers.get('X-Agent-Key', '') == KEY
    def log_message(self, *args): pass
    def _json(self, code, data):
        b = json.dumps(data).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        if not self._auth(): return self._json(401, {{'ok': False}})
        st = shutil.disk_usage('/')
        mem_t = mem_u = 0; cpu_p = 0.0; up = 0
        try:
            import psutil
            cpu_p = psutil.cpu_percent(interval=0.2)
            vm = psutil.virtual_memory()
            mem_t = round(vm.total / 1048576, 1)
            mem_u = round(vm.used / 1048576, 1)
        except Exception:
            try:
                out = subprocess.check_output(['free', '-m'], text=True, timeout=2).splitlines()[1].split()
                mem_t, mem_u = int(out[1]), int(out[2])
            except Exception: pass
        try:
            up = int(float(open('/proc/uptime').read().split()[0]))
        except Exception: pass
        gpu = ''
        try:
            r = subprocess.run(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'], capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip(): gpu = r.stdout.strip().splitlines()[0]
        except Exception: pass
        self._json(200, {{
            'ok': True,
            'os_detected': platform.platform(),
            'cpu_cores': os.cpu_count() or 1,
            'cpu_pct': cpu_p,
            'ram_used_mb': mem_u,
            'ram_total_mb': mem_t,
            'disk_used_gb': round(st.used / 1073741824, 1),
            'disk_total_gb': round(st.total / 1073741824, 1),
            'uptime_sec': up,
            'gpu_name': gpu,
            'runtimes': _detect_runtimes(),
        }})
    def do_POST(self):
        if not self._auth(): return self._json(401, {{'ok': False}})
        ln = int(self.headers.get('Content-Length', 0))
        body = json.loads(self.rfile.read(ln) or b'{{}}')
        cmd = str(body.get('cmd') or 'pwd').strip()
        cwd = str(body.get('cwd') or '').strip()
        if not cwd or cwd == '~' or not os.path.isdir(cwd):
            cwd = os.path.expanduser('~')
        if cmd == 'cd' or cmd.startswith('cd '):
            target = cmd[2:].strip().strip('"').strip("'")
            if not target or target == '~':
                return self._json(200, {{'ok': True, 'output': '', 'cwd': os.path.expanduser('~')}})
            cand = os.path.realpath(os.path.join(cwd, target))
            if not os.path.isdir(cand):
                return self._json(200, {{'ok': False, 'error': 'Directory not found: ' + target, 'cwd': cwd}})
            return self._json(200, {{'ok': True, 'output': '', 'cwd': cand}})
        env = _full_env()
        try:
            r = subprocess.run(cmd, shell=True, executable='/bin/bash' if os.path.exists('/bin/bash') else None, cwd=cwd, env=env, capture_output=True, text=True, timeout=240)
            self._json(200, {{'ok': True, 'output': (r.stdout + r.stderr)[:24000], 'cwd': cwd, 'exit_code': r.returncode}})
        except subprocess.TimeoutExpired:
            self._json(200, {{'ok': False, 'error': 'Command timed out after 240s', 'cwd': cwd, 'exit_code': -1}})

HTTPServer(('0.0.0.0', {int(port)}), H).serve_forever()
EOF
pkill -f /tmp/autostore_agent.py 2>/dev/null || true
nohup python3 /tmp/autostore_agent.py >/tmp/autostore_agent.log 2>&1 &
sleep 1 && echo "AutoStore Hosting Agent started on port {int(port)}"
"""


def deploy_agent_via_ssh(node: dict, agent_key: str, port: int = 9105) -> dict:
    """Install and start the background Hosting Agent on the VPS over SSH."""
    script = build_agent_script(agent_key, port=port)
    res = run_ssh_command(node, script, timeout=45)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "Agent deployment over SSH failed"}
    return {
        "ok": True,
        "output": res.get("output") or "",
        "agent_url": f"http://{str(node.get('host') or '').strip()}:{int(port)}",
    }
