# -*- coding: utf-8 -*-
"""
super_admin/workspace_sandbox.py — 100% isolated pure-Python workspace shell.

Replaces OS subprocess shells for client workspaces so clients can NEVER:
  * run OS shell commands (shell=True) or spawn binaries
  * view host machine paths, environment variables, OS user, CPU model, or /proc
  * traverse outside their own data folder (`~`) via `..` or symlinks
  * read `.secrets` or internal credential files

All quick commands on the Client Workspace Shell UI and Super Admin
tenant inspector (`pwd`, `ls`, `dir`, `cd`, `find`, `stat`, `cat`, `head`,
`tail`, `wc`, `du`, `date`, `status`, `quota`, `help`, plus `| grep [-i] ...`)
run strictly inside Python over the client's virtual `~` workspace directory.
"""
from __future__ import annotations

import os
import re
import shlex
import time
from datetime import datetime, timezone

_HIDDEN_FILES = frozenset({".secrets"})
_BLOCKED_NAMES = frozenset({".secrets", ".env", "superadmin.json", "secrets.py", "config.py"})
_BLOCKED_SUBSTRINGS = (
    ".secrets",
    "/proc",
    "/etc",
    "/root",
    "/var",
    "/usr",
    "/bin",
    "/sbin",
    "/app",
    "superadmin.json",
    "printenv",
    "..",
    "$(",
    "`",
    ">",
    "<",
)
_BLOCKED_CMDS = frozenset({
    "sh", "bash", "zsh", "dash", "fish", "cmd", "powershell", "pwsh",
    "python", "python3", "pip", "pip3", "node", "npm", "npx", "perl", "ruby", "php",
    "env", "printenv", "export", "set", "uname", "whoami", "id", "hostname",
    "ps", "top", "htop", "kill", "pkill", "killall",
    "curl", "wget", "nc", "ssh", "scp", "rsync",
    "rm", "rmdir", "mv", "cp", "touch", "mkdir", "ln", "chmod", "chown", "dd",
    "sudo", "su", "crontab", "systemctl", "service",
})


def _fmt_size(n: int) -> str:
    val = float(max(0, int(n)))
    for unit in ("B", "K", "M", "G"):
        if val < 1024.0 or unit == "G":
            if unit == "B":
                return f"{int(val)}B"
            return f"{val:.1f}{unit}".replace(".0" + unit, unit)
        val /= 1024.0
    return f"{n}B"


def _fmt_mtime(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "—"


def _virtual_cwd(base_dir: str, cur_dir: str) -> str:
    rel = os.path.relpath(cur_dir, base_dir)
    if rel in (".", ""):
        return "~"
    return "~/" + rel.replace("\\", "/")


def _resolve_cwd(base_dir: str, req_cwd: str) -> str:
    raw = str(req_cwd or "").strip()
    if not raw or raw == "~":
        return base_dir
    if raw.startswith("~/"):
        raw = raw[2:]
    elif os.path.isabs(raw):
        cand_abs = os.path.realpath(raw)
        if (cand_abs == base_dir or cand_abs.startswith(base_dir + os.sep)) and os.path.isdir(cand_abs):
            return cand_abs
        return base_dir
    cand = os.path.realpath(os.path.join(base_dir, raw))
    if (cand == base_dir or cand.startswith(base_dir + os.sep)) and os.path.isdir(cand):
        return cand
    return base_dir


def _resolve_target(base_dir: str, cur_dir: str, token: str) -> tuple[bool, str, str]:
    """Resolve a user path strictly within base_dir, rejecting symlinks & hidden secrets."""
    tok = str(token or ".").strip()
    if not tok:
        return (True, cur_dir, _virtual_cwd(base_dir, cur_dir))
    if ".." in tok.replace("\\", "/").split("/"):
        return (False, "", "Path traversal outside your workspace is blocked.")
    if tok == "~":
        cand_raw = base_dir
    elif tok.startswith("~/"):
        cand_raw = os.path.join(base_dir, tok[2:])
    elif os.path.isabs(tok):
        return (False, "", "Host filesystem paths outside workspace (~) are blocked.")
    else:
        cand_raw = os.path.join(cur_dir, tok)

    # Check symlink safety along target path
    if os.path.islink(cand_raw):
        return (False, "", "Symlink inspection is disabled inside workspace sandbox.")

    cand = os.path.realpath(cand_raw)
    if not (cand == base_dir or cand.startswith(base_dir + os.sep)):
        return (False, "", "Access outside your isolated workspace (~) is blocked.")

    bname = os.path.basename(cand).lower()
    if bname in _BLOCKED_NAMES:
        return (False, "", f"Protected system file '{os.path.basename(cand)}' cannot be inspected.")
    return (True, cand, _virtual_cwd(base_dir, cand))


def _dir_size(path: str) -> int:
    if os.path.islink(path):
        return 0
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if d not in _HIDDEN_FILES and not os.path.islink(os.path.join(root, d))]
        for fn in files:
            if fn in _HIDDEN_FILES:
                continue
            fp = os.path.join(root, fn)
            if os.path.islink(fp):
                continue
            try:
                total += os.path.getsize(fp)
            except OSError:
                continue
    return total


def _apply_grep(lines: list[str], grep_args: list[str]) -> tuple[bool, list[str], str]:
    if not grep_args:
        return (False, [], "Missing grep pattern.")
    ignore_case = False
    pattern = ""
    for a in grep_args:
        if a.startswith("-"):
            if "i" in a:
                ignore_case = True
        elif not pattern:
            pattern = a
    if not pattern:
        return (False, [], "Missing grep pattern.")
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(re.escape(pattern), flags)
    except Exception:
        return (False, [], "Invalid filter pattern.")
    return (True, [ln for ln in lines if rx.search(ln)], "")


def exec_sandbox(tid: str, cmd: str, req_cwd: str = "~") -> dict:
    """Execute one virtual workspace command safely in pure Python."""
    from super_admin import tenants as _tn

    raw_cmd = str(cmd or "").strip()
    if not raw_cmd:
        return {"ok": False, "status": 400, "error": "Empty command"}
    if len(raw_cmd) > 300:
        return {"ok": False, "status": 400, "error": "Command too long"}

    base_dir = os.path.realpath(_tn.tenant_dir(tid))
    os.makedirs(base_dir, exist_ok=True)
    cur_dir = _resolve_cwd(base_dir, req_cwd)
    rel_cwd = _virtual_cwd(base_dir, cur_dir)

    low = raw_cmd.lower()
    if any(bad in low for bad in _BLOCKED_SUBSTRINGS):
        return {
            "ok": False,
            "status": 403,
            "error": "Access outside your workspace or to restricted paths/operators is blocked.",
            "cwd": rel_cwd,
            "display_cwd": rel_cwd,
        }
    if any(sep in raw_cmd for sep in ("&&", "||", ";")):
        return {
            "ok": False,
            "status": 403,
            "error": "Chained shell operators are disabled in the isolated workspace sandbox.",
            "cwd": rel_cwd,
            "display_cwd": rel_cwd,
        }

    # Optional single safe pipe: `<cmd> | grep [-i] <pattern>`
    pipe_parts = [p.strip() for p in raw_cmd.split("|")]
    if len(pipe_parts) > 2:
        return {
            "ok": False,
            "status": 403,
            "error": "Multiple pipes are disabled; only `| grep [-i] <pattern>` is supported.",
            "cwd": rel_cwd,
            "display_cwd": rel_cwd,
        }

    try:
        main_tokens = shlex.split(pipe_parts[0])
    except ValueError as exc:
        return {"ok": False, "status": 400, "error": f"Syntax error: {exc}", "cwd": rel_cwd, "display_cwd": rel_cwd}

    if not main_tokens:
        return {"ok": False, "status": 400, "error": "Empty command", "cwd": rel_cwd, "display_cwd": rel_cwd}

    prog = os.path.basename(main_tokens[0]).lower()
    args = main_tokens[1:]

    if prog in _BLOCKED_CMDS:
        return {
            "ok": False,
            "status": 403,
            "error": f"Command '{prog}' is disabled in the isolated workspace sandbox.",
            "cwd": rel_cwd,
            "display_cwd": rel_cwd,
        }

    grep_tokens: list[str] | None = None
    if len(pipe_parts) == 2:
        try:
            gtoks = shlex.split(pipe_parts[1])
        except ValueError as exc:
            return {"ok": False, "status": 400, "error": f"Pipe syntax error: {exc}", "cwd": rel_cwd, "display_cwd": rel_cwd}
        if not gtoks or os.path.basename(gtoks[0]).lower() != "grep":
            return {
                "ok": False,
                "status": 403,
                "error": "Only `| grep [-i] <pattern>` is allowed in pipes.",
                "cwd": rel_cwd,
                "display_cwd": rel_cwd,
            }
        grep_tokens = gtoks[1:]

    output = ""
    next_cwd = rel_cwd

    if prog in ("clear", "cls"):
        return {"ok": True, "status": 200, "output": "", "cwd": rel_cwd, "display_cwd": rel_cwd}

    elif prog in ("help", "?"):
        output = (
            "Isolated Client Workspace Sandbox (Read-Only)\n"
            "Available commands:\n"
            "  pwd                        Show virtual workspace path (~)\n"
            "  ls [-la|-lh] [path...]     List workspace files\n"
            "  cd [dir]                   Change workspace directory\n"
            "  find [.|-maxdepth N]       List files tree\n"
            "  stat <file>                Show file metadata\n"
            "  cat <file>                 View file contents\n"
            "  head [-n N] <file>         View first N lines\n"
            "  tail [-n N] <file>         View last N lines\n"
            "  wc [-l] <file>             Count lines/words/bytes\n"
            "  du [-sh|-ah|--max-depth=1] Measure workspace size\n"
            "  status | quota             View bot state & package limits\n"
            "  date [-u]                  Show server UTC time\n"
            "Filter support: <command> | grep [-i] <text>"
        )

    elif prog == "pwd":
        output = rel_cwd

    elif prog == "date":
        utc_flag = any(a in ("-u", "--utc") for a in args)
        dt = datetime.now(timezone.utc) if utc_flag else datetime.now(timezone.utc)
        output = dt.strftime("%Y-%m-%d %H:%M:%S UTC")

    elif prog == "cd":
        target = args[0] if args else "~"
        ok, cand, vpath = _resolve_target(base_dir, cur_dir, target)
        if not ok:
            return {"ok": False, "status": 403, "error": vpath, "cwd": rel_cwd, "display_cwd": rel_cwd}
        if not os.path.isdir(cand):
            return {"ok": False, "status": 404, "error": f"Directory not found: {target}", "cwd": rel_cwd, "display_cwd": rel_cwd}
        return {"ok": True, "status": 200, "output": "", "cwd": vpath, "display_cwd": vpath}

    elif prog in ("ls", "dir"):
        flags = "".join(a.lstrip("-") for a in args if a.startswith("-"))
        show_all = "a" in flags
        long_fmt = ("l" in flags) or (prog == "dir")
        human = "h" in flags
        targets = [a for a in args if not a.startswith("-")] or ["."]
        lines: list[str] = []
        for tgt in targets:
            ok, cand, _vp = _resolve_target(base_dir, cur_dir, tgt)
            if not ok:
                return {"ok": False, "status": 403, "error": _vp, "cwd": rel_cwd, "display_cwd": rel_cwd}
            if not os.path.exists(cand):
                lines.append(f"ls: cannot access '{tgt}': No such file or directory")
                continue
            if os.path.isfile(cand):
                st = os.stat(cand)
                sz = _fmt_size(st.st_size) if human else str(st.st_size)
                lines.append(f"-rw-------  1 shop  shop  {sz:>7}  {_fmt_mtime(st.st_mtime)}  {tgt}" if long_fmt else tgt)
                continue
            entries = sorted(os.listdir(cand))
            visible = []
            for name in entries:
                if name in _HIDDEN_FILES or name.endswith(".trim"):
                    continue
                if not show_all and name.startswith("."):
                    continue
                visible.append(name)
            if len(targets) > 1:
                lines.append(f"{tgt}:")
            for name in visible:
                fp = os.path.join(cand, name)
                if os.path.islink(fp):
                    continue
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                is_dir = os.path.isdir(fp)
                disp = name + ("/" if is_dir else "")
                if long_fmt:
                    mode = "drwx------" if is_dir else "-rw-------"
                    sz = _fmt_size(st.st_size) if human else str(st.st_size)
                    lines.append(f"{mode}  1 shop  shop  {sz:>7}  {_fmt_mtime(st.st_mtime)}  {disp}")
                else:
                    lines.append(disp)
        output = "\n".join(lines) if lines else "(empty workspace)"

    elif prog == "find":
        max_depth = 3
        root_arg = "."
        i = 0
        while i < len(args):
            a = args[i]
            if a == "-maxdepth" and i + 1 < len(args):
                try:
                    max_depth = max(1, min(5, int(args[i + 1])))
                except ValueError:
                    pass
                i += 2
                continue
            if not a.startswith("-"):
                root_arg = a
            i += 1
        ok, cand, _vp = _resolve_target(base_dir, cur_dir, root_arg)
        if not ok:
            return {"ok": False, "status": 403, "error": _vp, "cwd": rel_cwd, "display_cwd": rel_cwd}
        if not os.path.exists(cand):
            return {"ok": False, "status": 404, "error": f"Path not found: {root_arg}", "cwd": rel_cwd, "display_cwd": rel_cwd}
        out_lines = ["."]
        for r, dirs, files in os.walk(cand, followlinks=False):
            rel = os.path.relpath(r, cand)
            depth = 0 if rel == "." else len(rel.split(os.sep))
            dirs[:] = sorted(d for d in dirs if d not in _HIDDEN_FILES and not os.path.islink(os.path.join(r, d)))
            if depth >= max_depth:
                dirs[:] = []
                continue
            prefix = "." if rel == "." else ("./" + rel.replace("\\", "/"))
            for d in dirs:
                out_lines.append(f"{prefix}/{d}/")
            for fn in sorted(files):
                if fn in _HIDDEN_FILES:
                    continue
                if os.path.islink(os.path.join(r, fn)):
                    continue
                out_lines.append(f"{prefix}/{fn}")
        output = "\n".join(out_lines[:300])

    elif prog == "stat":
        if not args:
            return {"ok": False, "status": 400, "error": "Usage: stat <file>", "cwd": rel_cwd, "display_cwd": rel_cwd}
        lines = []
        for tgt in args:
            if tgt.startswith("-"):
                continue
            ok, cand, vpath = _resolve_target(base_dir, cur_dir, tgt)
            if not ok:
                return {"ok": False, "status": 403, "error": vpath, "cwd": rel_cwd, "display_cwd": rel_cwd}
            if not os.path.exists(cand):
                lines.append(f"stat: '{tgt}': No such file or directory")
                continue
            st = os.stat(cand)
            kind = "directory" if os.path.isdir(cand) else "regular file"
            lines.append(f"  File: {vpath}")
            lines.append(f"  Type: {kind}")
            lines.append(f"  Size: {st.st_size} bytes ({_fmt_size(st.st_size)})")
            lines.append(f"Modify: {_fmt_mtime(st.st_mtime)}")
        output = "\n".join(lines)

    elif prog in ("cat", "head", "tail", "wc"):
        line_count = 35 if prog == "tail" else (10 if prog == "head" else 0)
        wc_lines_only = False
        targets = []
        i = 0
        while i < len(args):
            a = args[i]
            if prog in ("head", "tail") and a == "-n" and i + 1 < len(args):
                try:
                    line_count = max(1, min(300, int(args[i + 1])))
                except ValueError:
                    return {"ok": False, "status": 400, "error": "Invalid line count", "cwd": rel_cwd, "display_cwd": rel_cwd}
                i += 2
                continue
            if prog in ("head", "tail") and a.startswith("-") and a[1:].isdigit():
                line_count = max(1, min(300, int(a[1:])))
                i += 1
                continue
            if prog == "wc" and a == "-l":
                wc_lines_only = True
                i += 1
                continue
            if not a.startswith("-"):
                targets.append(a)
            i += 1

        if not targets:
            return {"ok": False, "status": 400, "error": f"Usage: {prog} <file>", "cwd": rel_cwd, "display_cwd": rel_cwd}

        chunks: list[str] = []
        for tgt in targets:
            # Friendly virtual support for `cat bot.pid` quick-button without leaking OS paths
            if os.path.basename(tgt) == "bot.pid":
                st_info = _tn.status(tid)
                pid_val = st_info.get("pid") or 0
                txt_lines = [str(pid_val) if st_info.get("running") and pid_val else "0 (stopped)"]
            else:
                ok, cand, vpath = _resolve_target(base_dir, cur_dir, tgt)
                if not ok:
                    return {"ok": False, "status": 403, "error": vpath, "cwd": rel_cwd, "display_cwd": rel_cwd}
                if not os.path.exists(cand):
                    chunks.append(f"{prog}: {tgt}: No such file")
                    continue
                if os.path.isdir(cand):
                    chunks.append(f"{prog}: {tgt}: Is a directory")
                    continue
                try:
                    with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                        txt_lines = fh.readlines()
                except OSError as exc:
                    chunks.append(f"{prog}: {tgt}: {exc}")
                    continue

            if prog == "wc":
                n_lines = len(txt_lines)
                if wc_lines_only:
                    chunks.append(f"{n_lines} {tgt}")
                else:
                    joined = "".join(txt_lines)
                    chunks.append(f"{n_lines} {len(joined.split())} {len(joined.encode('utf-8'))} {tgt}")
                continue
            if prog == "head":
                selected = txt_lines[:line_count]
            elif prog == "tail":
                selected = txt_lines[-line_count:]
            else:
                selected = txt_lines[-200:]
            if len(targets) > 1:
                chunks.append(f"==> {tgt} <==")
            chunks.append("".join(selected).rstrip("\n"))
        output = "\n".join(chunks)

    elif prog == "du":
        summary_only = any(a in ("-s", "-sh", "-hs") for a in args)
        targets = [a for a in args if not a.startswith("-")] or ["."]
        lines = []
        for tgt in targets:
            ok, cand, vpath = _resolve_target(base_dir, cur_dir, tgt)
            if not ok:
                return {"ok": False, "status": 403, "error": vpath, "cwd": rel_cwd, "display_cwd": rel_cwd}
            if not os.path.exists(cand):
                lines.append(f"du: cannot access '{tgt}': No such file or directory")
                continue
            if summary_only or os.path.isfile(cand):
                lines.append(f"{_fmt_size(_dir_size(cand)):>7}\t{tgt}")
            else:
                for entry in sorted(os.listdir(cand)):
                    if entry in _HIDDEN_FILES:
                        continue
                    fp = os.path.join(cand, entry)
                    if os.path.islink(fp):
                        continue
                    lines.append(f"{_fmt_size(_dir_size(fp)):>7}\t./{entry}")
                lines.append(f"{_fmt_size(_dir_size(cand)):>7}\t.")
        output = "\n".join(lines)

    elif prog in ("status", "quota"):
        st = _tn.status(tid)
        q = _tn.quota(tid)
        output = "\n".join([
            f"Workspace : ~ (Isolated Container)",
            f"Bot State : {'RUNNING (PID ' + str(st.get('pid')) + ')' if st.get('running') else 'STOPPED'}",
            f"CPU Usage : {q.get('used_cpu') or 0}% / {q.get('cpu_limit') or '∞'}% ({q.get('cpu') or 0}% of quota)",
            f"RAM Usage : {q.get('used_ram_mb') or 0} MB / {q.get('ram_limit') or '∞'} MB ({q.get('ram') or 0}% of quota)",
            f"Storage   : {q.get('used_storage_mb') or 0} MB / {q.get('storage_limit') or '∞'} MB ({q.get('storage') or 0}% of quota)",
        ])

    else:
        return {
            "ok": False,
            "status": 403,
            "error": f"Unknown or unsupported sandbox command '{prog}'. Type 'help' to see allowed workspace commands.",
            "cwd": rel_cwd,
            "display_cwd": rel_cwd,
        }

    if grep_tokens is not None:
        ok_g, filtered, err_g = _apply_grep(output.splitlines(), grep_tokens)
        if not ok_g:
            return {"ok": False, "status": 400, "error": err_g, "cwd": rel_cwd, "display_cwd": rel_cwd}
        output = "\n".join(filtered) if filtered else "(no matching lines)"

    if len(output) > 7500:
        output = output[:7500] + "\n... [output truncated]"

    return {
        "ok": True,
        "status": 200,
        "output": output,
        "cwd": next_cwd,
        "display_cwd": next_cwd,
        "cmd": raw_cmd,
    }
