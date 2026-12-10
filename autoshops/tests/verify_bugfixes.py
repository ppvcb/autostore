"""
verify_bugfixes.py — a regression suite for every bug this audit found.

Each check names the bug it guards, so a future change that re-opens one
of them fails here instead of in production.
"""
import io, json, os, shutil, subprocess, sys, tempfile, time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "shared"))
import paths  # noqa

FAILS = []
PASSES = 0


def ok(cond, label, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {label}" + (f"  -> {detail}" if detail else ""))
    else:
        FAILS.append(label)
        print(f"  FAIL  {label}" + (f"  -> {detail}" if detail else ""))
    return bool(cond)


def head(t):
    print(f"\n== {t} ==")


# ------------------------------------------------------------------
# BUG 1: base.html was cut off mid-script — the page search was dead
# ------------------------------------------------------------------
head("BUG 1  the page-search script was truncated")
base = io.open(os.path.join(REPO, "bots", "autostore", "web", "templates",
                            "base.html"), encoding="utf-8").read()
ok("var PAGES = [" in base, "the PAGES list is there")
ok(base.count("<script") == base.count("</script>"),
   "every <script> is closed", f"{base.count('<script')}/{base.count('</script>')}")
ok(base.rstrip().endswith("</html>"), "the document ends with </html>",
   base.rstrip()[-30:])
for needed in ("pgSearchResults", "toggleAiModelMenu", "render(input.value)",
               "ArrowDown", "Escape"):
    ok(needed in base, f"the search script has '{needed}'")
ok("function render(q)" in base and "function go(i)" in base,
   "the search renders the results and jumps on click")

# the super panel adds its own pages to the same list
super_base = io.open(os.path.join(REPO, "bots", "autostore", "web",
                                  "templates", "super_base.html"),
                      encoding="utf-8").read()
ok("{% block search_pages %}" in super_base,
   "the super panel has its own page list")
ok("/super/plans" in super_base and "/super/client-bots" in super_base,
   "the super pages are in the list")

# ------------------------------------------------------------------
# BUG 2: deleting a client left its data folder behind
# ------------------------------------------------------------------
head("BUG 2  deleting a client left its folder on disk")
from super_admin import store as sstore
from super_admin import tenants as tn

TMP = tempfile.mkdtemp(prefix="bugfix_")
sstore.SUPER_FILE = os.path.join(TMP, "superadmin.json")
sstore.invalidate()
old_root = tn.DATA_ROOT
tn.DATA_ROOT = os.path.join(TMP, "tenants")

sstore.tenants().append({"id": "tn_bugfix", "name": "Bugfix client",
                          "telegram_token": "123:ABC", "kind": "admin"})
sstore.save()
folder = tn.tenant_dir("tn_bugfix")
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, "database.json"), "w", encoding="utf-8") as fh:
    fh.write("{}")
ok(os.path.isdir(folder), "the client's folder exists")

import web.server as SRV
from web.auth import superadmin_required
app = SRV.app
app.config["TESTING"] = True
c = app.test_client()
with c.session_transaction() as s:
    s["admin_logged_in"] = True
    s["admin_role"] = "super"
with c.session_transaction() as s:
    csrf = s.get("_csrf_token", "")
if not csrf:
    c.get("/admin/dashboard")
    with c.session_transaction() as s:
        csrf = s.get("_csrf_token", "")

r = c.delete("/admin/api/tenants/tn_bugfix", headers={"X-CSRF-Token": csrf})
ok(r.status_code == 200, "deleting a client answers 200", str(r.status_code))
ok(not os.path.isdir(folder), "the client's folder is GONE with it",
   folder)

# ------------------------------------------------------------------
# BUG 3: the AI configuration was readable (and changeable) by every
#        ordinary admin
# ------------------------------------------------------------------
head("BUG 3  the AI configuration leaked to ordinary admins")
c2 = app.test_client()
with c2.session_transaction() as s:
    s["admin_logged_in"] = True
    s["admin_role"] = "admin"
c2.get("/admin/dashboard")
with c2.session_transaction() as s:
    csrf2 = s.get("_csrf_token", "")

for path in ("/admin/api/plugins/ai-agent",
             "/admin/api/plugins/ai-agent/models",
             "/admin/api/plugins"):
    r = c2.get(path)
    ok(r.status_code == 403, f"{path} is closed to an ordinary admin",
       str(r.status_code))
r = c2.post("/admin/api/plugins/ai-agent/models/x/activate",
            headers={"X-CSRF-Token": csrf2}, json={})
ok(r.status_code == 403, "an ordinary admin cannot switch the AI model",
   str(r.status_code))
r = c2.get("/admin/api/ai-active-model")
ok(r.status_code == 200, "the live model is still readable by every admin",
   str(r.status_code))
body = r.get_data(as_text=True)
ok("api_key" not in body and "system_prompt" not in body,
   "the live-model payload carries no configuration",
   body[:120])

c3 = app.test_client()
with c3.session_transaction() as s:
    s["admin_logged_in"] = True
    s["admin_role"] = "super"
r = c3.get("/admin/api/plugins/ai-agent")
ok(r.status_code == 200, "the super admin still reads the configuration",
   str(r.status_code))

# ------------------------------------------------------------------
# BUG 4: the Super Admin token was written to the WRONG file, so it
#        never took effect (and the quota toggle was lost too)
# ------------------------------------------------------------------
head("BUG 4  the super token and the quota policy were never saved")
from storage import db as _db

_dbrel = getattr(_db, "path", None)
TMPDB = os.path.join(TMP, "database.json")
shutil.copy(os.path.join(REPO, "data", "database.json"), TMPDB)
_db.path = TMPDB
_db.data = None
_db.reload()

from super_admin import api as sapi
import config as _cfg
_old_secrets = _cfg.SECRETS_FILE
_old_super_tok = _cfg.SUPER_ADMIN_TOKEN
_cfg.SECRETS_FILE = os.path.join(TMP, ".secrets")
with app.test_request_context():
    body_before = json.loads(io.open(TMPDB, encoding="utf-8").read())
    body_before.get("settings", {})["super_admin_token"] = "BUGFIX-TOKEN-1"
    io.open(TMPDB, "w", encoding="utf-8").write(json.dumps(body_before))
    _db.reload()
    # call the endpoint the way the panel does
    c4 = app.test_client()
    with c4.session_transaction() as s:
        s["admin_logged_in"] = True
        s["admin_role"] = "super"
    c4.get("/admin/dashboard")
    with c4.session_transaction() as s:
        csrf4 = s.get("_csrf_token", "")
    r = c4.post("/admin/api/super-token",
                headers={"X-CSRF-Token": csrf4},
                json={"token": "BUGFIX-TOKEN-2"})
    ok(r.status_code == 200, "the super token can be set", str(r.status_code))
    after = json.loads(io.open(TMPDB, encoding="utf-8").read())
    ok(after.get("settings", {}).get("super_admin_token") == "BUGFIX-TOKEN-2",
       "the token IS in database.json now",
       repr(after.get("settings", {}).get("super_admin_token")))

    r = c4.post("/admin/api/quota/enforce",
                headers={"X-CSRF-Token": csrf4},
                json={"auto_stop": True})
    ok(r.status_code == 200, "the quota policy can be set", str(r.status_code))
    after = json.loads(io.open(TMPDB, encoding="utf-8").read())
    q = (after.get("settings", {}) or {}).get("quota") or {}
    ok(q.get("auto_stop") is True, "the quota policy IS in database.json now",
       str(q))

if _dbrel:
    _db.path = _dbrel
    _db.data = None
    _db.reload()
_cfg.SECRETS_FILE = _old_secrets
_cfg.SUPER_ADMIN_TOKEN = _old_super_tok
tn.DATA_ROOT = old_root

# ------------------------------------------------------------------
# BUG 5: store.tenant() did not exist — every tenant edit/delete 500'd
# ------------------------------------------------------------------
head("BUG 5  store.tenant() was missing (500 on edit/delete/restart)")
ok(hasattr(sstore, "tenant"), "store.tenant() exists")
row = {"id": "tn_x", "name": "x"}
sstore.tenants().append(row)
found = sstore.tenant("tn_x")
ok(found is not None, "store.tenant() finds the client")
ok(sstore.tenant("nope") is None, "store.tenant() returns None when gone")
sstore.tenants().remove(row)

# ------------------------------------------------------------------
# BUG 6: a delivery pool that holds DICTS crashed the whole delivery
# ------------------------------------------------------------------
head("BUG 6  a dict-shaped item broke the delivery")
import admin_panel
for item, label in (("mail:pw", "a plain string"),
                    ({"content": "mail:pw"}, "a dict with 'content'"),
                    ({"text": "mail:pw"}, "a dict with 'text'")):
    try:
        out = admin_panel._format_item(item, "vpn",
                                       product={"item_format": "email_pass"})
        ok(bool(out) and "mail" in out, f"_format_item handles {label}",
           out.replace("\n", " ")[:70])
    except Exception as exc:
        ok(False, f"_format_item handles {label}", f"{type(exc).__name__}: {exc}")

# ------------------------------------------------------------------
# BUG 7: a dead bot's pid file made the panel say "already running"
# ------------------------------------------------------------------
head("BUG 7  a dead pid file said the client bot was running")
tn.DATA_ROOT = os.path.join(TMP, "tenants")
folder = tn.tenant_dir("tn_dead")
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, "bot.pid"), "w", encoding="utf-8") as fh:
    fh.write("999999")          # a PID that cannot exist
ok(tn._read_pid("tn_dead") == 0,
   "a dead pid is NOT reported as a running bot",
   str(tn._read_pid("tn_dead")))
tn._clear_dead_state("tn_dead")
ok(not os.path.exists(os.path.join(folder, "bot.pid")),
   "the dead pid file is cleaned up")
tn.DATA_ROOT = old_root

# ------------------------------------------------------------------
# BUG 8: opening the support page created an empty conversation
# ------------------------------------------------------------------
head("BUG 8  opening the support page created a ghost conversation")
sstore.tenants()[:] = []
sstore.support_tickets()[:] = []
sstore.support_messages()[:] = []
sstore.save()
c5 = app.test_client()
with c5.session_transaction() as s:
    s["admin_logged_in"] = True
    s["admin_role"] = "admin"
for _ in range(3):
    c5.get("/admin/api/support")
ok(len(sstore.support_tickets()) == 0,
   "opening the page three times created NO thread",
   f"{len(sstore.support_tickets())} thread(s)")

with c5.session_transaction() as s:
    csrf5 = s.get("_csrf_token", "")
r = c5.post("/admin/api/support",
            headers={"X-CSRF-Token": csrf5},
            json={"kind": "text", "text": "hello the super"})
ok(r.status_code == 200, "the admin can still start a conversation",
   str(r.status_code))
ok(len(sstore.support_tickets()) == 1,
   "writing a message creates exactly one thread",
   f"{len(sstore.support_tickets())} thread(s)")

c6 = app.test_client()
with c6.session_transaction() as s:
    s["admin_logged_in"] = True
    s["admin_role"] = "super"
r = c6.get("/admin/api/support")
ok(len(r.get_json().get("threads") or []) == 1,
   "the super inbox shows the one real conversation",
   str(len(r.get_json().get("threads") or [])))

shutil.rmtree(TMP, ignore_errors=True)

print()
print(f"RESULT: {'ALL BUG-FIX CHECKS PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS[:8])}")
print(f"checks passed: {PASSES}, failed: {len(FAILS)}")
sys.exit(0 if not FAILS else 1)
