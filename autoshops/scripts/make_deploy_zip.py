# -*- coding: utf-8 -*-
"""Build the cPanel upload zip from the current working tree.

Usage:  python scripts/make_deploy_zip.py

Output: autoshop.zip  (one file, ready for cPanel File Manager)

What it does:
  - Collects every file the server actually needs.
  - Injects the BOT_TOKEN into the packaged config.py (as a _secret()
    fallback) so the server starts immediately after extract — no
    manual editing required.
  - NEVER includes data/database.json — the database is created
    automatically by the web installer (Step 5 runs ensure_tables +
    seeds default data). No manual DB upload needed.
  - NEVER includes data/.secrets — credentials are set through the
    installer wizard and written to data/.secrets on the server.

Layout is FLAT (no wrapper folder) so extracting into
/home/<user>/autoshop/ puts every file directly in the application
root, which is what cPanel "Setup Python App" expects.
"""
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_ZIP = os.path.join(ROOT, "autoshop.zip")

# ---------------------------------------------------------------
# Directories that NEVER reach the server.
# ---------------------------------------------------------------
SKIP_DIRS = {
    "__pycache__", ".git", "tmp", "apk", "java_signer",
    ".idea", ".vscode", "node_modules", ".pytest_cache", "docs",
    "scripts",  # dev/build tools — not needed on the server
    "support",  # data/support — runtime chat attachments, never shipped
    "tests",    # the local test suites — they never run on the server
}

# ---------------------------------------------------------------
# Individual filenames that NEVER reach the server.
# ---------------------------------------------------------------
SKIP_FILES = {
    # secrets / runtime state
    ".web_secret", ".secrets", ".install_state.json",
    "bot.pid", "bot.lock", "database_export.json",
    # system noise
    ".DS_Store", "Thumbs.db", "cookies.txt",
    # the zip itself (prevents zip-in-zip self-feeding loop)
    "autoshop.zip",
}

# ---------------------------------------------------------------
# data/ folder: only these extensions are considered runtime artefacts
# and are skipped.  database.json is also excluded because the
# database is created automatically by the installer.
# ---------------------------------------------------------------
SKIP_DATA_NAMES = {"database.json", "storage.json", "daily_calls.json",
                   ".deps_reset", ".deps_installed"}
SKIP_DATA_SUFFIX = (".log", ".tmp", ".pid", ".lock", ".claim", ".pre-restore",
                    ".restore", ".restore.json")


def _is_skipped(rel: str) -> bool:
    """True when a project-relative path must NOT be packed."""
    parts = rel.replace("\\", "/").split("/")

    # Skip any path whose parent is a blacklisted directory.
    for part in parts[:-1]:
        if part in SKIP_DIRS:
            return True

    name = parts[-1]

    # Never pack a zip/archive into a zip.
    if name.endswith((".zip", ".zip.new", ".new", ".tmp", ".part")):
        return True
    if name.endswith((".pyc", ".pyo", ".bak")):
        return True
    if name in SKIP_FILES:
        return True

    # data/ specific rules
    if parts[0] == "data":
        if name in SKIP_DATA_NAMES:
            return True
        if name.endswith(SKIP_DATA_SUFFIX):
            return True

    return False


def collect():
    """All files that belong on the server, as (rel_path, full_path)."""
    out = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, ROOT).replace("\\", "/")
            if _is_skipped(rel):
                continue
            out.append((rel, full))
    out.sort()
    return out


# ---------------------------------------------------------------
# Token injection: the source tree carries NO live secret.
# The builder writes the token into the packaged config.py as the
# _secret() fallback so the server starts right after extraction.
# ---------------------------------------------------------------
SECRETS_FILE = os.path.join(ROOT, "data", ".secrets")
TOKEN_LINE = 'BOT_TOKEN = _secret("BOT_TOKEN")'
INSTALL_KEY_LINE = 'INSTALL_KEY = _secret("INSTALL_KEY", "")'


def _local_secret(name: str) -> str:
    """Read one value from data/.secrets (returns "" when absent)."""
    try:
        with open(SECRETS_FILE, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                if key.strip() == name:
                    return val.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _config_with_injected_secrets() -> str | None:
    """Return config.py with BOT_TOKEN AND a fresh INSTALL_KEY baked in.

    A new random INSTALL_KEY is generated for every build so each ZIP
    has a unique installer URL. The key is printed at the end of the
    build so the owner knows where to point their browser.
    """
    import secrets as _secrets

    token = _local_secret("BOT_TOKEN")
    if not token:
        print(
            "  !! WARNING: no BOT_TOKEN found in data/.secrets.\n"
            "     The packaged bot will NOT start automatically.\n"
            "     Add  BOT_TOKEN=<your-token>  to data/.secrets and rebuild."
        )

    with open(os.path.join(ROOT, "bots", "autostore", "core", "config.py"),
              encoding="utf-8") as fh:
        text = fh.read()

    # Inject BOT_TOKEN
    if token and TOKEN_LINE in text:
        text = text.replace(
            TOKEN_LINE,
            'BOT_TOKEN = _secret("BOT_TOKEN", "%s")' % token,
            1,
        )

    # Inject a fresh random INSTALL_KEY
    install_key = _secrets.token_urlsafe(16)   # ~22 chars, URL-safe
    if INSTALL_KEY_LINE in text:
        text = text.replace(
            INSTALL_KEY_LINE,
            'INSTALL_KEY = _secret("INSTALL_KEY", "%s")' % install_key,
            1,
        )
    else:
        print("  !! WARNING: INSTALL_KEY line not found in config.py — "
              "installer will be unprotected.")
        install_key = ""

    return text, install_key


def build() -> None:
    """Build autoshop.zip — the one-and-only cPanel upload package."""
    items = collect()
    config_text, install_key = _config_with_injected_secrets()

    tmp = OUTPUT_ZIP + ".new"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, full in items:
            if rel.replace("\\", "/") == "bots/autostore/core/config.py" and config_text:
                z.writestr(rel, config_text.encode("utf-8"))
            else:
                z.write(full, rel)

    os.replace(tmp, OUTPUT_ZIP)
    size = os.path.getsize(OUTPUT_ZIP)
    print(f"\n✅  autoshop.zip  ({len(items)} files, {size / 1024:.1f} KB)")
    print(f"   Path: {OUTPUT_ZIP}\n")

    print("Packed files:")
    for rel, _ in items:
        try:
            print(f"    {rel}")
        except UnicodeEncodeError:
            print("    <non-ascii filename>")

    print()
    print("📌 Notes:")
    print("   • database.json NOT included — DB is auto-created by installer.")
    print("   • .secrets NOT included — credentials set in installer wizard.")
    has_token = bool(_local_secret("BOT_TOKEN"))
    print("   • BOT_TOKEN injected into config.py:", "YES" if has_token else "NO (warning above)")
    print()

    if install_key:
        print("🔑 INSTALLER ACCESS KEY (keep this safe!):")
        print(f"   Key : {install_key}")
        print(f"   URL : https://YOURSITE.com/install/?key={install_key}")
        print("   The installer is LOCKED — only this URL opens it.")
        print("   Once installation is complete the key does nothing.")
    else:
        print("⚠️  INSTALL_KEY not injected — installer is UNPROTECTED.")

    print()
    print("🚀 Upload autoshop.zip to cPanel File Manager, extract into")
    print("   your application root, then open the installer URL above.")


if __name__ == "__main__":
    print("Building AutoStore cPanel deploy package ...")
    build()
