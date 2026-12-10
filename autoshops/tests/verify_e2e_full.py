"""
E2E — the whole system as three real people walk through it:

    USER        -> the shop's Telegram user + the Mini App (store)
    ADMIN       -> the shop's admin panel (/admin/*)
    SUPER ADMIN -> the business panel (/super/*)

Everything runs against the LIVE panel on 127.0.0.1:8091 over real HTTP,
so the session cookie, the CSRF flow, the template rendering and the JSON
API are all exercised the way a browser would — including reading the
CSRF token out of the page exactly like the panel's own JS does.

Safety rules baked in:
  * the live database is backed up FIRST and every write is undone at the end
  * nothing is ever sent to Telegram (no broadcast, no message endpoints)
  * a temporary Super Admin token is set for the role test and cleared after
"""
import io, json, os, re, shutil, sys, tempfile, time, urllib.error, urllib.parse
import http.cookiejar

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = (os.environ.get("AUTOSTORE_TEST_URL") or "http://127.0.0.1:3000").rstrip("/")
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "shared"))
import paths  # noqa: E402
import config  # noqa: E402

DB = os.path.join(config.DATA_DIR, "database.json")
BACKUP = os.path.join(tempfile.gettempdir(), "opencode", "e2e_db_backup.json")

RESULTS = []
FAILURES = []


def step(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(("  PASS  " if ok else "  FAIL  ") + name
          + (("  -> " + str(detail)[:200]) if detail else ""))
    if not ok:
        FAILURES.append(f"{name} :: {detail}")


def section(title):
    print("\n" + "=" * 74)
    print("  " + title)
    print("=" * 74)


def jd(b):
    try:
        return json.loads(b.decode("utf-8", "replace"))
    except Exception:
        return {"_raw": b[:300].decode("utf-8", "replace")}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    """A browser-like session: keeps cookies, reads the CSRF token."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), NoRedirect())
        self.csrf = ""

    def raw(self, method, path, data=None, headers=None, json_body=None,
            with_csrf=True):
        url = BASE + path
        body = None
        h = {"User-Agent": "Mozilla/5.0 (E2E)", "Accept": "*/*"}
        if headers:
            h.update(headers)
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            h["Content-Type"] = "application/json"
        elif data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
            h["Content-Type"] = "application/x-www-form-urlencoded"
        if with_csrf and self.csrf and method in ("POST", "PUT", "DELETE", "PATCH"):
            h.setdefault("X-CSRF-Token", self.csrf)
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        try:
            resp = self.opener.open(req, timeout=40)
            return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)
        except Exception as e:
            return 0, str(e).encode(), {}

    def get(self, path, **kw):
        return self.raw("GET", path, **kw)

    def post(self, path, **kw):
        return self.raw("POST", path, **kw)

    def body(self, path, **kw):
        st, b, _ = self.get(path, **kw)
        return st, b.decode("utf-8", "replace")

    def j(self, path, **kw):
        st, b, _ = self.get(path, **kw)
        return st, jd(b)

    def post_json(self, path, payload, **kw):
        st, b, _ = self.raw("POST", path, json_body=payload, **kw)
        return st, jd(b)

    def put_json(self, path, payload, **kw):
        st, b, _ = self.raw("PUT", path, json_body=payload, **kw)
        return st, jd(b)

    def delete(self, path, **kw):
        st, b, _ = self.raw("DELETE", path, **kw)
        return st, jd(b)

    def login(self, token):
        """Sign in and pick up the CSRF token like the browser does."""
        st, b, h = self.raw("POST", "/admin/login", data={"token": token},
                            with_csrf=False)
        if st in (302, 303):
            _st, raw, _ = self.get("/admin/dashboard")
            page = raw.decode("utf-8", "replace")
            m = re.search(r'const _CSRF_TOKEN = "([^"]*)"', page)
            self.csrf = m.group(1) if m else ""
        return st, h.get("Location", "")

    def is_ordinary_admin(self):
        """True when this session may NOT open the super panel."""
        st, data = self.j("/admin/api/plans")
        return st == 403


# ======================================================================
# 0. SETUP
# ======================================================================
section("0. SETUP")
os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
shutil.copy2(DB, BACKUP)
before = json.load(io.open(DB, encoding="utf-8"))
before_settings = dict(before.get("settings") or {})
print(f"  live database backed up ({os.path.getsize(DB)} bytes)")

ADMIN_TOKEN = (config.ADMIN_WEB_TOKEN or "").strip()
print(f"  admin token: {len(ADMIN_TOKEN)} chars")

# A TEMPORARY super token so the two roles can be told apart on the live
# panel. It is cleared again in the cleanup phase.
TEMP_SUPER = "E2E-TEMP-SUPER-TOKEN-9f3a"

# ======================================================================
# 1. SUPER ADMIN — the business panel
# ======================================================================
section("1. SUPER ADMIN  (/super/*)")

su = Client()
st, page = su.body("/admin/login")
step("super: the login page opens", st == 200 and "token" in page.lower(),
     f"HTTP {st}")

st, loc = su.login(ADMIN_TOKEN)
step("super: login with the owner token works", st in (302, 303),
     f"HTTP {st} -> {loc}")
step("super: the session carries a CSRF token", bool(su.csrf),
     (su.csrf or "(empty)")[:12])

PAGES_SUPER = ["/super/dashboard", "/super/plans", "/super/clients",
               "/super/client-bots", "/super/support", "/super/nodes",
               "/super/owner", "/super/ai"]
for p in PAGES_SUPER:
    st, page = su.body(p)
    step(f"super: page {p} renders", st == 200 and len(page) > 400,
         f"HTTP {st}, {len(page)} bytes")

# the super sidebar must NOT carry the shop's pages, and vice versa
st, page = su.body("/super/dashboard")
step("super: the super panel has its own sidebar (no shop pages)",
     "/super/plans" in page and "/admin/orders" not in page.split("<body")[-1][:4000],
     "")

# --- packages (plans) A to Z --------------------------------------------
st, data = su.j("/admin/api/plans")
step("super: the packages list loads", st == 200 and data.get("ok") is True,
     f"{st}")

st, data = su.post_json("/admin/api/plans", {
    "name": "E2E Starter", "kind": "admin", "tier": "starter",
    "cpu": 10, "ram": 512, "storage": 1024, "duration_days": 30})
plan_ok = st == 200 and data.get("ok") is True
step("super: a package can be created", plan_ok, f"{st} {data}")
plan_id = (data.get("data") or {}).get("id") if plan_ok else None

if plan_id:
    st, data = su.put_json(f"/admin/api/plans/{plan_id}", {"name": "E2E Starter v2"})
    step("super: the package can be edited",
         st == 200 and (data.get("data") or {}).get("name") == "E2E Starter v2",
         f"{st} {data}")

st, data = su.j("/admin/api/plans")
names = [p.get("name") for p in (data.get("data") or [])]
step("super: the new package shows in the list", "E2E Starter v2" in names, names)

# --- subscriptions ------------------------------------------------------
st, data = su.post_json("/admin/api/subscriptions",
                         {"plan_id": plan_id, "subject": "e2e_subject"})
step("super: a package can be assigned to a client",
     st == 200 and data.get("ok") is True, f"{st} {data}")

st, data = su.j("/admin/api/subscriptions")
subs = data.get("data") or []
step("super: the assignment is listed",
     any(s.get("subject") == "e2e_subject" for s in subs),
     [s.get("subject") for s in subs])

# --- client bots (tenants) ----------------------------------------------
st, data = su.post_json("/admin/api/tenants", {
    "name": "E2E Client", "package_id": plan_id,
    "admin_telegram_id": "8877845282", "admin_name": "E2E Tester"})
ten_ok = st == 200 and data.get("ok") is True
step("super: a client can be created", ten_ok, f"{st} {data}")
tid = (data.get("data") or {}).get("id") if ten_ok else None

if ten_ok:
    step("super: the client is forced to the ADMIN package",
         (data.get("data") or {}).get("kind") == "admin",
         (data.get("data") or {}).get("kind"))

st, data = su.post_json("/admin/api/tenants", {
    "name": "E2E Web Client", "package_id": plan_id, "kind": "web"})
step("super: a client can NEVER get the web package",
     st == 200 and (data.get("data") or {}).get("kind") == "admin",
     (data.get("data") or {}).get("kind"))

st, data = su.post_json("/admin/api/tenants", {
    "name": "E2E Bad Token", "package_id": plan_id, "telegram_token": "not-a-token"})
step("super: a broken bot token is refused", st == 400, f"{st} {data}")

st, data = su.j("/admin/api/tenants")
step("super: the client list loads", st == 200 and data.get("ok") is True, f"{st}")

# --- resources / quota --------------------------------------------------
st, data = su.j("/admin/api/resources")
step("super: server resources load", st == 200 and data.get("ok") is True, f"{st}")
d = data or {}
step("super: the payload carries capacity, usage, plan and quota",
     all(k in d for k in ("capacity", "usage", "plan", "quota_used")),
     list(d.keys()))
step("super: the capacity has CPU cores, RAM and disk",
     all(k in (d.get("capacity") or {}) for k in
         ("cpu_count", "ram_total", "disk_total")),
     list((d.get("capacity") or {}).keys())[:10])
step("super: the usage has CPU %, RAM % and disk %",
     all(k in (d.get("usage") or {}) for k in
         ("cpu_percent", "ram_percent", "disk_percent")),
     list((d.get("usage") or {}).keys())[:12])

st, data = su.j("/admin/api/quota/enforce")
step("super: the quota guard setting is readable", st == 200, f"{st}")

# --- nodes --------------------------------------------------------------
st, data = su.post_json("/admin/api/nodes", {"name": "E2E Node",
                                              "host": "127.0.0.1", "port": 22})
node_ok = st == 200 and data.get("ok") is True
step("super: a VPS node can be added", node_ok, f"{st} {data}")
node_id = (data.get("data") or {}).get("id") if node_ok else None

# --- the two panels must not leak into each other -----------------------
for old in ("/admin/plans", "/admin/clients", "/admin/nodes", "/admin/clients-bots"):
    st, b, h = su.raw("GET", old)
    step(f"super: the old {old} path redirects to the super panel",
         st in (302, 303) and "/super/" in h.get("Location", ""),
         f"HTTP {st} -> {h.get('Location','')}")

# ======================================================================
# 2. ORDINARY ADMIN — the shop panel (role separation)
# ======================================================================
section("2. ADMIN  (/admin/*)  +  ROLE SEPARATION")

# Split the roles: a super token now exists, so the ordinary admin token
# signs in as an ordinary admin.
st, data = su.post_json("/admin/api/super-token", {"token": TEMP_SUPER})
step("the super admin can set a separate super token",
     st == 200 and data.get("ok") is True, f"{st} {data}")

ad = Client()
st, loc = ad.login(ADMIN_TOKEN)
step("admin: login works", st in (302, 303), f"HTTP {st} -> {loc}")
step("admin: the session carries a CSRF token", bool(ad.csrf),
     (ad.csrf or "(empty)")[:12])

role = "admin" if ad.is_ordinary_admin() else "super"
step("admin: the ordinary token signs in as ADMIN, not SUPER",
     role == "admin", role)

PAGES_ADMIN = ["/admin/dashboard", "/admin/products", "/admin/categories",
                "/admin/users", "/admin/orders", "/admin/deposits",
                "/admin/broadcast", "/admin/bot", "/admin/settings",
                "/admin/promo", "/admin/support"]
for p in PAGES_ADMIN:
    st, page = ad.body(p)
    step(f"admin: page {p} renders", st == 200 and len(page) > 400,
         f"HTTP {st}, {len(page)} bytes")

st, page = ad.body("/admin/dashboard")
step("admin: the topbar page-search box is present",
     'id="pgSearch"' in page and "pgSearchResults" in page, "")
step("admin: the AI assistant bubble is on the admin panel",
     "ai-bubble" in page, "")
step("admin: the super-only pages are NOT in the admin sidebar",
     "/super/plans" not in page.split("<body")[-1][:6000], "")

st, page = su.body("/super/dashboard")
step("super: the topbar page-search box is present",
     'id="pgSearch"' in page and "pgSearchResults" in page, "")
step("super: the search list knows BOTH panels' pages",
     "/admin/users" in page and "/super/plans" in page, "")

# --- the super panel must be shut to an ordinary admin ------------------
st, b, h = ad.raw("GET", "/super/dashboard")
step("admin: the super dashboard is closed to an ordinary admin",
     st in (302, 303) and "/super/" not in h.get("Location", ""),
     f"HTTP {st} -> {h.get('Location','')}")

for p in ("/super/plans", "/super/clients", "/super/nodes", "/super/owner"):
    st, b, h = ad.raw("GET", p)
    step(f"admin: the page {p} is closed to an ordinary admin",
         st in (302, 303) and "/super/" not in h.get("Location", ""),
         f"HTTP {st} -> {h.get('Location','')}")

for p in ("/admin/api/plans", "/admin/api/tenants", "/admin/api/nodes",
          "/admin/api/subscriptions"):
    st, data = ad.j(p)
    step(f"admin: the API {p} is closed to an ordinary admin", st == 403,
         f"HTTP {st} {str(data)[:90]}")

st, data = ad.post_json("/admin/api/super-token", {"token": "hijackattempt"})
step("admin: nobody but the super admin can rotate the owner token",
     st == 403, f"HTTP {st} {data}")

st, data = ad.post_json("/admin/api/tenants", {"name": "hijack"})
step("admin: nobody but the super admin can create a client", st == 403,
     f"HTTP {st} {data}")

# the admin CAN still use the assistant and the shared resources
st, data = ad.j("/admin/api/resources")
step("admin: the server resources are visible to every admin",
     st == 200 and data.get("ok") is True, f"HTTP {st}")

st, data = ad.j("/admin/api/support")
step("admin: the support chat works for an ordinary admin",
     st == 200 and data.get("ok") is True, f"HTTP {st}")

# --- support chat: the ADMIN opens the thread, the SUPER replies -------
st, data = ad.post_json("/admin/api/support",
                        {"kind": "text", "text": "E2E: the admin asks for help"})
step("admin: the admin can open a support thread",
     st == 200 and data.get("ok") is True, f"{st} {data}")
ticket = (data.get("data") or {}).get("ticket")

st, data = su.j("/admin/api/support")
threads = data.get("threads") or []
step("super: the new conversation appears in the super inbox",
     any(t.get("id") == ticket for t in threads),
     [t.get("id") for t in threads])

st, data = su.post_json("/admin/api/support",
                         {"kind": "text", "ticket": ticket,
                          "text": "E2E: the super answers"})
step("super: the super can answer inside the conversation",
     st == 200 and data.get("ok") is True, f"{st} {data}")

st, data = ad.j("/admin/api/support")
msgs = data.get("messages") or []
step("admin: the admin sees the super's answer",
     any(m.get("text") == "E2E: the super answers" for m in msgs),
     [m.get("text") for m in msgs])

st, data = su.post_json("/admin/api/support", {"kind": "text"})
step("super: a message without a conversation is refused", st == 400, f"{st}")

# ======================================================================
# 3. THE SHOP — products A to Z (as the admin)
# ======================================================================
section("3. THE SHOP  (categories + products, A to Z)")

st, data = ad.post_json("/admin/api/categories", {"name": "E2E Card", "emoji": "🧪"})
cat_ok = st == 200 and data.get("ok") is True
step("admin: a category can be created", cat_ok, f"{st} {data}")
cat_id = (data.get("data") or {}).get("id") if cat_ok else None

st, data = ad.post_json("/admin/api/products", {
    "name": "E2E Product", "cat": cat_id, "price": 12.5, "cost_price": 5,
    "desc": "created by the E2E suite", "stock": 3,
    "items": [{"content": "E2E-CREDENTIAL-1"},
              {"content": "E2E-CREDENTIAL-2"}]})
prod_ok = st == 200 and data.get("ok") is True
step("admin: a product can be created", prod_ok, f"{st} {data}")
pid = (data.get("data") or {}).get("id") if prod_ok else None

if prod_ok:
    p = data.get("data") or {}
    step("admin: the product keeps its items", len(p.get("items") or []) == 2,
         p.get("items"))
    step("admin: the product price is right", float(p.get("price") or 0) == 12.5,
         p.get("price"))

st, data = ad.put_json(f"/admin/api/products/{pid}", {"price": 15})
step("admin: a product can be edited", st == 200 and data.get("ok") is True,
     f"{st} {data}")

st, data = ad.j("/admin/api/products")
prods = data.get("data") or data.get("products") or []
found = [p for p in prods if str(p.get("id")) == str(pid)]
step("admin: the product is in the list", len(found) == 1, len(prods))

st, data = ad.post_json("/admin/api/products", {"name": "Bad", "cat": cat_id,
                                                 "price": -5})
step("admin: a negative price is refused (400, not a 500)", st == 400, f"{st}")

st, data = ad.post_json("/admin/api/products", {"name": "", "cat": cat_id,
                                                 "price": 1})
step("admin: a product without a name is refused", st == 400, f"{st}")

st, data = ad.post_json("/admin/api/products", {"name": "X", "cat": cat_id,
                                                 "price": "not-a-number"})
step("admin: a bad price is refused, not a 500", st == 400, f"{st}")

st, data = ad.j(f"/admin/api/products/{pid}/items")
step("admin: the product items are readable", st == 200, f"{st}")

# --- what the BUYER sees (public API) -----------------------------------
st, data = ad.j("/public/api/shop/products")
pub = data.get("data") or data.get("products") or []
step("the public shop API answers", st == 200 and isinstance(pub, list),
     f"HTTP {st}")
if isinstance(pub, list):
    hit = [p for p in pub if str(p.get("id")) == str(pid)]
    step("the new product appears in the public shop", len(hit) == 1, len(pub))

for p in ("/public/api/shop/categories", "/public/api/shop/info",
          "/public/api/deposit/methods"):
    st, data = ad.j(p)
    step(f"the public API {p} answers", st == 200, f"HTTP {st}")

# ======================================================================
# 4. THE USER — the Mini App (store) as a real buyer
# ======================================================================
section("4. THE USER  (Mini App / store)")

usr = Client()
st, body = usr.body("/store/")
step("user: the Mini App opens", st == 200 and len(body) > 500,
     f"HTTP {st}, {len(body)} bytes")

for p in ("/store/api/shop/info", "/store/api/products",
          "/store/api/deposit/methods"):
    st, data = usr.j(p)
    step(f"user: {p} answers", st == 200, f"HTTP {st}")

# a guest must see NOTHING of a real account
st, data = usr.j("/store/api/me")
guest = (data.get("data") or {}) if data.get("guest") else {}
step("user: a guest gets an empty stub, never a real balance",
     data.get("guest") is True and float(guest.get("balance") or 0) == 0.0
     and int(guest.get("id") or 0) == 0,
     f"HTTP {st} guest={data.get('guest')} {str(data)[:120]}")

from miniapp.api import _issue_session
uid = 7672601379
sess = _issue_session(uid)
hdr = {"X-Store-Session": sess}

st, data = usr.j("/store/api/me", headers=hdr)
step("user: a signed-in buyer gets their OWN account",
     st == 200 and data.get("guest") is False
     and int((data.get("data") or {}).get("id") or 0) == uid,
     f"HTTP {st} {str(data)[:140]}")

for p in ("/store/api/orders", "/store/api/deposit/history",
          "/store/api/recent-activity"):
    st, data = usr.j(p, headers=hdr)
    step(f"user: {p} answers for the signed-in buyer", st == 200, f"HTTP {st}")

st, data = usr.post_json("/store/api/buy", {"product_id": pid, "qty": 1})
step("user: a guest cannot buy (401/403)", st in (401, 403),
     f"HTTP {st} {str(data)[:120]}")

st, data = usr.j("/store/api/me",
                  headers={"X-Store-Session": "12345:9999999999:deadbeef"})
step("user: a forged session token is refused",
     data.get("guest") is True
     and int((data.get("data") or {}).get("id") or 0) == 0,
     f"HTTP {st} guest={data.get('guest')}")

# A REAL purchase, end to end: the buy must work, deliver the
# credential and take the money. The balance is put back afterwards.
_DEPS_BEFORE = None
try:
    from storage import db as _db0
    _db0.reload()
    _DEPS_BEFORE = [d.get("id") for d in (_db0.data.get("deposits") or [])]
except Exception:
    _DEPS_BEFORE = None
bal_before = float(((usr.j("/store/api/me", headers=hdr)[1].get("data") or {})
                    .get("balance") or 0))
st, data = usr.post_json("/store/api/buy", {"product_id": pid, "qty": 1},
                          headers=hdr)
buy_ok = st == 200 and data.get("ok") is True
step("user: a real purchase goes through", buy_ok, f"HTTP {st} {str(data)[:140]}")
if buy_ok:
    step("user: the purchase delivers the credential",
         bool((data.get("items") or [])), str(data.get("items"))[:120])
    bal_after = float(((usr.j("/store/api/me", headers=hdr)[1].get("data") or {})
                        .get("balance") or 0))
    step("user: the purchase takes the money",
         bal_after < bal_before, f"{bal_before} -> {bal_after}")
    # give the money back so the shop is exactly as it was
    back = round(bal_before - bal_after, 2)
    st, data = ad.post_json("/admin/api/users/7672601379/balance",
                            {"op": "add", "amount": back})
    step("cleanup: the test purchase is paid back",
         st == 200 and data.get("ok") is True, f"HTTP {st} {str(data)[:90]}")
    # the counters (total_spent / total_orders) moved too — put them back
    try:
        from storage import db as _db
        _db.reload()
        rec = (_db.data.get("users") or {}).get("7672601379") or {}
        rec["total_spent"] = round(float(rec.get("total_spent") or 0) - 15.0, 2)
        rec["total_orders"] = max(0, int(rec.get("total_orders") or 0) - 1)
        # the buy also created an auto deposit (the payment side) — the
        # ones that were NOT there before the purchase belong to the test
        import asyncio
        deps = _db.data.get("deposits") or []
        keep = _DEPS_BEFORE if _DEPS_BEFORE is not None else [d.get("id") for d in deps]
        _db.data["deposits"] = [d for d in deps if d.get("id") in keep]
        asyncio.run(_db.save())
        step("cleanup: the buyer's counters are back to normal", True,
             f"spent={rec.get('total_spent')} orders={rec.get('total_orders')} "
             f"deposits {len(deps)}->{len(_db.data.get('deposits') or [])}")
    except Exception as exc:
        step("cleanup: the buyer's counters are back to normal", False,
             str(exc)[:120])
    # and the test order goes away again — only THAT one, never the
    # shop's real orders, so we edit the one row out of the file
    st, data = ad.j("/admin/api/orders")
    rows = data.get("data") or []
    test_orders = [r for r in rows if str(r.get("cat")) == "e2e_card"]
    if test_orders:
        try:
            from storage import db as _db
            _db.reload()
            _db.data["orders"] = [o for o in (_db.data.get("orders") or [])
                                   if str(o.get("cat")) != "e2e_card"]
            _db.data.setdefault("products", [])
            for p in _db.data["products"]:
                if str(p.get("name")) == "E2E Product":
                    p["items"] = ["E2E-CREDENTIAL-1", "E2E-CREDENTIAL-2"]
                    p["stock"] = 3
                    p["sold"] = 0
            import asyncio
            asyncio.run(_db.save())
            step("cleanup: the test order is removed",
                 True, f"{len(test_orders)} order(s)")
        except Exception as exc:
            step("cleanup: the test order is removed", False, str(exc)[:120])

# ======================================================================
# 5. THE ADMIN PANEL — the rest of the screens
# ======================================================================
section("5. THE ADMIN PANEL — the rest of the screens")

for path, label in [("/admin/api/stats", "stats"),
                     ("/admin/api/analytics", "analytics"),
                     ("/admin/api/users", "users"),
                     ("/admin/api/orders", "orders"),
                     ("/admin/api/deposits", "deposits"),
                     ("/admin/api/deposits/stats", "deposit stats"),
                     ("/admin/api/broadcasts", "broadcasts"),
                     ("/admin/api/categories", "categories"),
                     ("/admin/api/settings", "settings"),
                     ("/admin/api/buttons", "buttons"),
                     ("/admin/api/emoji-catalog", "emoji catalog"),
                     ("/admin/api/gateways", "payment gateways"),
                     ("/admin/api/promo", "promo codes"),
                     ("/admin/api/backup/status", "backup status"),
                     ("/admin/api/db/info", "db info"),
                     ("/admin/api/bot/status", "bot status"),
                     ("/admin/api/bot/log", "bot log"),
                     ("/admin/api/support", "support thread"),
                     ("/admin/api/force-join", "force join"),
                     ("/admin/api/sms/status", "sms status"),
                     ("/admin/api/mysql/status", "mysql status"),
                     ("/admin/api/resources", "resources")]:
    st, data = ad.j(path)
    step(f"admin: {label} answers",
         st == 200 and (data.get("ok") is not False),
         f"HTTP {st} {str(data)[:80]}")

st, data = ad.j("/admin/api/gateways")
gw = json.dumps(data).lower()
step("the four payment gateways are all there",
     all(g in gw for g in ("bkash", "nagad", "rocket", "binance")),
     [k for k in ("bkash", "nagad", "rocket", "binance") if k not in gw])

# the bot server page must show the eight cards in the agreed order
st, page = ad.body("/admin/bot")
labels = ["Total CPU", "Total RAM", "Total Storage", "Expiry Date", "Plan",
          "Used CPU", "Used RAM", "Used Storage"]
pos = [page.find(x) for x in labels]
step("the bot server page shows all eight cards",
     all(x >= 0 for x in pos), pos)
if all(x >= 0 for x in pos):
    # "Expiry Date" and "Plan" also appear in the page's own JS, so
    # compare the CARDS only: the first card block that holds each label.
    def card_pos(label):
        # the label sits inside a card: <div class="text-muted">LABEL</div>
        m = re.search(r'<div class="text-muted"[^>]*>' + re.escape(label)
                      + r'</div>', page)
        return m.start() if m else -1
    cpos = [card_pos(x) for x in labels]
    step("the bot server cards are in the agreed order",
         all(x >= 0 for x in cpos) and cpos == sorted(cpos), cpos)

st, data = ad.j("/admin/api/ai-active-model")
step("admin: the assistant's live model is visible to every admin",
     st == 200 and data.get("ok") is True
     and "api_key" not in json.dumps(data),
     f"HTTP {st} {str(data)[:120]}")

# the AI plugin CONFIGURATION is the owner's business only
for p in ("/admin/api/plugins", "/admin/api/plugins/ai-agent",
          "/admin/api/plugins/ai-agent/models"):
    st, data = ad.j(p)
    step(f"admin: the AI configuration {p} is closed to an ordinary admin",
         st == 403, f"HTTP {st} {str(data)[:80]}")

st, data = ad.post_json("/admin/api/plugins/ai-agent/models/abc/activate", {})
step("admin: an ordinary admin cannot switch the AI model", st == 403,
     f"HTTP {st}")

st, data = su.j("/admin/api/plugins/ai-agent")
step("super: the AI configuration is open to the super admin",
     st == 200 and data.get("ok") is True, f"HTTP {st}")

st, data = su.j("/admin/api/plugins/ai-agent/models")
step("super: the model library is open to the super admin",
     st == 200 and data.get("ok") is True, f"HTTP {st}")

st, data = ad.j("/admin/api/users/8877845282")
step("admin: a single user opens", st == 200, f"HTTP {st}")

# ======================================================================
# 6. THE BOT SERVER — the panel must see the bot
# ======================================================================
section("6. THE BOT SERVER  (the panel must see it)")

st, data = ad.j("/admin/api/bot/status")
flat = json.dumps(data)
step("the panel sees the running bot", st == 200 and '"running": true' in flat,
     flat[:150])
step("the bot status carries a PID", '"pid"' in flat, flat[:150])
step("the bot status carries the live CPU load", '"cpu_percent"' in flat, "")

st, data = ad.j("/admin/api/bot/log")
step("the bot log is readable", st == 200, f"{st}")

# ======================================================================
# 7. SECURITY — the door must stay shut
# ======================================================================
section("7. SECURITY")

anon = Client()
for path in ("/admin/dashboard", "/admin/users", "/admin/api/stats",
             "/admin/api/products", "/super/dashboard", "/super/plans"):
    st, b, h = anon.raw("GET", path)
    loc = h.get("Location", "")
    ok = (st in (302, 303) and "/admin/login" in loc) or st == 401
    step(f"security: {path} needs a login", ok, f"HTTP {st} -> {loc}")

st, data = anon.post_json("/admin/api/products", {"name": "hack"})
step("security: an outsider cannot create a product", st == 401, f"HTTP {st}")

st, data = anon.post_json("/admin/api/plans", {"name": "hack"})
step("security: an outsider cannot create a package", st == 401, f"HTTP {st}")

st, b, h = anon.raw("POST", "/admin/login", data={"token": "wrong-token-xyz"})
step("security: a wrong token does not sign in",
     st == 200 and "invalid" in b.decode("utf-8", "replace").lower(),
     f"HTTP {st}")

st, _raw, _h = anon.raw("GET", "/admin/api/stats",
                       headers={"X-Agent-Key": "wrong-key"})
step("security: a wrong agent key is refused", st == 401, f"HTTP {st}")

st, _raw, _h = anon.raw("GET", "/admin/api/products")
step("security: an outsider cannot list the products", st == 401, f"HTTP {st}")

# ======================================================================
# 8. CLEANUP — put the shop back exactly as it was
# ======================================================================
section("8. CLEANUP")

if pid:
    st, data = ad.delete(f"/admin/api/products/{pid}")
    step("cleanup: the test product is deleted", st == 200, f"HTTP {st}")
if cat_id:
    st, data = ad.delete(f"/admin/api/categories/{cat_id}")
    step("cleanup: the test category is deleted", st == 200, f"HTTP {st}")
if node_id:
    st, data = su.delete(f"/admin/api/nodes/{node_id}")
    step("cleanup: the test node is deleted", st == 200, f"HTTP {st}")

st, data = su.j("/admin/api/tenants")
for row in (data.get("data") or []):
    if str(row.get("name", "")).startswith("E2E"):
        st, _ = su.delete(f"/admin/api/tenants/{row['id']}")
        step(f"cleanup: the client {row.get('name')} is deleted", st == 200,
             f"HTTP {st}")

st, data = su.j("/admin/api/plans")
for row in (data.get("data") or []):
    if str(row.get("name", "")).startswith("E2E"):
        st, _ = su.delete(f"/admin/api/plans/{row['id']}")
        step(f"cleanup: the package {row.get('name')} is deleted", st == 200,
             f"HTTP {st}")

st, data = su.j("/admin/api/subscriptions")
for row in (data.get("data") or []):
    if str(row.get("subject", "")) == "e2e_subject":
        st, _ = su.delete(f"/admin/api/subscriptions/{row['subject']}")
        step("cleanup: the test assignment is deleted", st == 200, f"HTTP {st}")

# the support thread the test opened goes away too
try:
    from super_admin import store as _sstore
    _sstore.support_messages()[:] = [
        m for m in _sstore.support_messages()
        if not str(m.get("text", "")).startswith("E2E")]
    # the thread itself, and every thread that carries no message at all
    # (a ghost created by simply opening the page)
    live = {str(m.get("ticket")) for m in _sstore.support_messages()}
    _sstore.support_tickets()[:] = [
        t for t in _sstore.support_tickets()
        if str(t.get("id")) in live
        and not str(t.get("label", "")).startswith("E2E")]
    _sstore.save()
    step("cleanup: the test support conversation is deleted", True, "")
except Exception as exc:
    step("cleanup: the test support conversation is deleted", False, str(exc)[:120])

# the temporary super token goes away again
st, data = su.post_json("/admin/api/super-token", {"token": ""})
step("cleanup: the temporary super token is removed", st == 200 and data.get("ok"),
     f"{st} {data}")

time.sleep(1.5)
after = json.load(io.open(DB, encoding="utf-8"))
for key in ("products", "categories", "users", "orders", "deposits"):
    same = after.get(key) == before.get(key)
    step(f"the live database's {key} are exactly as they were", same,
         "changed" if not same else "")

now_settings = after.get("settings") or {}
old_tok = str(before_settings.get("super_admin_token") or "").strip()
new_tok = str(now_settings.get("super_admin_token") or "").strip()
step("the live database's super token is back to its original value",
     new_tok == old_tok, f"'{old_tok}' -> '{new_tok}'")

# ======================================================================
# REPORT
# ======================================================================
print("\n" + "=" * 74)
ok = sum(1 for _, o, _ in RESULTS if o)
print(f"  RESULT: {ok}/{len(RESULTS)} checks passed")
if FAILURES:
    print("\n  FAILURES:")
    for f in FAILURES:
        print("   -", f)
print("=" * 74)
sys.exit(0 if not FAILURES else 1)
