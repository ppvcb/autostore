# -*- coding: utf-8 -*-
"""
super_admin/vps_ssh.py — Pure-Python SSH Keypair Generator, Real SSH Connector,
Multi-Runtime Detector, and 1-Click Agent Deployer for External VPS Hosting.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import shlex
import socket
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

    if serialization is None:
        return {"ok": False, "error": "Cryptography library not installed on server."}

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
    if not raw or serialization is None:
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
    if paramiko is None:
        raise RuntimeError("SSH client library (paramiko) is not installed on this server.")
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


_PROBE_SCRIPT = r"""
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
for bin in python3 pip3 node npm pm2 php go ruby java rustc docker nginx git; do
  if command -v "$bin" >/dev/null 2>&1; then
    v="$("$bin" --version 2>&1 | head -n1)"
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


def run_ssh_command(node: dict, cmd: str, cwd: str = "", timeout: int = 90) -> dict:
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
        "export DEBIAN_FRONTEND=noninteractive TERM=xterm-256color; "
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
    finally:
        try:
            client.close()
        except Exception:
            pass


def build_agent_script(agent_key: str, port: int = 9105) -> str:
    """Return a ready-to-run VPS Hosting Agent installer script (metrics + 90s shell + runtime detection)."""
    return f"""cat <<'EOF' > /tmp/autostore_agent.py
import json, os, platform, shlex, shutil, subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
KEY = {agent_key!r}
RUNTIMES = ('python3', 'pip3', 'node', 'npm', 'pm2', 'php', 'go', 'ruby', 'java', 'rustc', 'docker', 'nginx', 'git')

def _detect_runtimes():
    out = {{}}
    for b in RUNTIMES:
        if shutil.which(b):
            try:
                r = subprocess.run([b, '--version'], capture_output=True, text=True, timeout=2)
                out[b] = (r.stdout or r.stderr or 'installed').strip().splitlines()[0][:64]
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
        env = dict(os.environ); env['DEBIAN_FRONTEND'] = 'noninteractive'; env['TERM'] = 'xterm-256color'
        r = subprocess.run(cmd, shell=True, cwd=cwd, env=env, capture_output=True, text=True, timeout=90)
        self._json(200, {{'ok': True, 'output': (r.stdout + r.stderr)[:24000], 'cwd': cwd, 'exit_code': r.returncode}})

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
