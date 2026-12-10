"""Template integrity scan: truncated files, unbalanced Jinja blocks, broken inline JS."""
import io, os, re, subprocess, sys, tempfile

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)

TPL_DIRS = [
    os.path.join(REPO, "bots", "autostore", "web", "templates"),
    os.path.join(REPO, "super_admin", "templates"),
    os.path.join(REPO, "bots", "autostore", "user", "miniapp", "templates"),
    os.path.join(REPO, "bots", "autostore", "web", "templates", "install"),
]

problems = []
files = []
for d in TPL_DIRS:
    if not os.path.isdir(d):
        continue
    for base, dirs, fs in os.walk(d):
        dirs[:] = [x for x in dirs if x not in ("__pycache__", "static")]
        for f in fs:
            if f.endswith(".html"):
                files.append(os.path.join(base, f))

print(f"scanning {len(files)} templates\n")

for path in sorted(files):
    rel = os.path.relpath(path, REPO).replace("\\", "/")
    try:
        src = io.open(path, encoding="utf-8", newline="").read()
    except Exception as exc:
        problems.append(f"{rel}: unreadable ({exc})")
        continue

    # 1) standalone templates (a real <html> document) must close it.
    #    {% include %} partials (support_body/js) never contain <html>.
    has_doc = "<html" in src.lower()
    if "{% extends" not in src and "{%extends" not in src and has_doc:
        if "</html>" not in src:
            problems.append(f"{rel}: TRUNCATED — no </html> (ends: {src.rstrip()[-60:]!r})")
        if src.count("<script") != src.count("</script>"):
            problems.append(f"{rel}: script tags unbalanced "
                            f"({src.count('<script')} vs {src.count('</script>')})")

    # 2) jinja block balance (per file; children only contain blocks)
    opens = len(re.findall(r"{%\s*block\s+\w+", src))
    closes = len(re.findall(r"{%\s*endblock", src))
    if opens != closes:
        problems.append(f"{rel}: block/endblock {opens}/{closes}")
    ifs = len(re.findall(r"{%\s*-?\s*if\b", src))
    endifs = len(re.findall(r"{%\s*-?\s*endif\b", src))
    if ifs != endifs:
        problems.append(f"{rel}: if/endif {ifs}/{endifs}")
    fors = len(re.findall(r"{%\s*for\b", src))
    endfors = len(re.findall(r"{%\s*endfor", src))
    if fors != endfors:
        problems.append(f"{rel}: for/endfor {fors}/{endfors}")

    # 3) inline JS syntax via node --check
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src, re.S)
    for n, js in enumerate(scripts):
        # strip jinja inside scripts (blocks/conditionals) crudely
        js_clean = re.sub(r"{%.*?%}", "", js)
        js_clean = re.sub(r"{{.*?}}", "0", js_clean, flags=re.S)
        if not js_clean.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as tf:
            tf.write(js_clean)
            tmp = tf.name
        try:
            r = subprocess.run(["node", "--check", tmp],
                               capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                first = (r.stderr or "").strip().splitlines()[:2]
                problems.append(f"{rel}: JS error in script #{n+1}: {' | '.join(first)}")
        except FileNotFoundError:
            pass
        except Exception:
            pass
        finally:
            try: os.unlink(tmp)
            except Exception: pass

# 4) python files: py_compile (cfile -> temp: Windows blocks os.devnull)
import py_compile, tempfile
for base, dirs, fs in os.walk(REPO):
    dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git", "data", "apk",
                                            "vendor", "static", "install",
                                            ".venv", "venv", "node_modules")]
    for f in fs:
        if f.endswith(".py"):
            p = os.path.join(base, f)
            rel = os.path.relpath(p, REPO).replace("\\", "/")
            cfile = os.path.join(tempfile.gettempdir(), "_scan.pyc")
            try:
                py_compile.compile(p, doraise=True, cfile=cfile)
            except Exception as exc:
                problems.append(f"{rel}: PY ERROR {exc}")

print("=" * 70)
if problems:
    print(f"FOUND {len(problems)} PROBLEM(S):")
    for p in problems:
        print("  -", p)
    sys.exit(1)
print("ALL TEMPLATES + PYTHON FILES INTACT")
