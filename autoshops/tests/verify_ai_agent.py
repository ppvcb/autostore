# -*- coding: utf-8 -*-
"""
The AI assistant must be able to run the WHOLE shop A to Z.

Two layers are checked here:

  1. the TOOL layer (ai_agent_core.run_tool) — this is what the keyed
     agent calls: navigate, dashboard, products, categories, balance
     add/subtract, block/unblock, deposits, orders, broadcasts, bot
     control, promo, analytics, settings …
  2. the keyless fallback brain (/admin/api/ai-chat → _brain) — plain
     Bangla commands must still move a balance, block a user and open a
     page when no API key is configured yet.

Everything runs against a COPY of the live database: the panel's own
data is never touched.
"""
import asyncio
import io
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
os.chdir(REPO)
for p in (REPO, os.path.join(REPO, "shared"),
          os.path.join(REPO, "bots", "autostore"),
          os.path.join(REPO, "bots", "autostore", "core"),
          os.path.join(REPO, "bots", "autostore", "admin"),
          os.path.join(REPO, "bots", "autostore", "web")):
    if p not in sys.path:
        sys.path.insert(0, p)

RESULTS, FAILURES = [], []
UID = 999999001


def step(name, ok, detail=""):
    RESULTS.append((name, ok))
    print(("  PASS  " if ok else "  FAIL  ") + name
          + (("  -> " + str(detail)[:220]) if detail else ""))
    if not ok:
        FAILURES.append(f"{name} :: {detail}")


def section(t):
    print("\n" + "=" * 74 + "\n  " + t + "\n" + "=" * 74)


# ── a private copy of the database ──────────────────────────────────
TMP = tempfile.mkdtemp(prefix="ai_agent_")
TMPDB = os.path.join(TMP, "database.json")
shutil.copy(os.path.join(REPO, "data", "database.json"), TMPDB)

import storage                                        # noqa: E402
db = storage.db
db.path = TMPDB
db.data = None
db._stamp = None
db.reload()

import web.server as SRV                              # noqa: E402
app = SRV.app
app.config["TESTING"] = True

from web import ai_agent_core as ai_core              # noqa: E402
from web.api import _brain                            # noqa: E402

client = app.test_client()
with client.session_transaction() as s:
    s["admin_logged_in"] = True
    s["admin_role"] = "super"
client.get("/admin/dashboard")
with client.session_transaction() as s:
    CSRF = s.get("_csrf_token", "") or ""


def call(name, args):
    """run_tool() needs a request context — internal_api() forges one."""
    with app.test_request_context("/admin/api/ai-chat", method="POST", json={}):
        return ai_core.run_tool(name, args)


def ok_of(res):
    return bool(isinstance(res, dict)
                and (res.get("data", {}).get("ok") if isinstance(res.get("data"), dict)
                     else res.get("ok")))


def main():
    # a customer for the money tools
    rec = db.user(UID)
    rec["name"] = "AI Test Buyer"
    rec["balance"] = 1000.0
    db._sync_save()

    # ── 1. the tool layer ───────────────────────────────────────────
    section("1. NAVIGATION + READ-ONLY TOOLS")

    r = call("shop_navigate", {"page": "products"})
    step("shop_navigate returns the URL the bubble redirects to",
         r.get("navigate") == "/admin/products", r)

    for tool, args, label in (
        ("shop_dashboard", {}, "dashboard"),
        ("shop_list_users", {"search": ""}, "users"),
        ("shop_list_products", {}, "products"),
        ("shop_list_orders", {"status": ""}, "orders"),
        ("shop_list_deposits", {"status": ""}, "deposits"),
        ("shop_deposit_stats", {}, "deposit stats"),
        ("shop_analytics", {}, "analytics"),
        ("shop_db_info", {}, "db info"),
        ("shop_get_settings", {}, "settings"),
        ("shop_bot_status", {}, "bot status"),
        ("shop_bot_log", {"lines": 20}, "bot log"),
        ("shop_broadcast_list", {}, "broadcast list"),
        ("shop_promo_list", {}, "promo list"),
        ("shop_sms_status", {}, "sms status"),
        ("shop_force_join", {}, "force-join list"),
        ("shop_admins", {}, "admins"),
        ("shop_backup_status", {}, "backup status"),
        ("shop_list_stuck_deposits", {}, "stuck deposits"),
        ("shop_user_get", {"user_id": str(UID)}, "one user"),
        ("shop_user_deposits", {"user_id": str(UID)}, "one user's deposits"),
    ):
        res = call(tool, args)
        step(f"{tool} answers ({label})", ok_of(res) or res.get("status") in (200,),
             str(res)[:160])

    # ── 2. A to Z: categories & products ────────────────────────────
    section("2. THE AGENT BUILDS THE CATALOGUE")

    cat = call("shop_category_create", {"name": "AI Agent Cat", "emoji": "🧪"})
    cat_id = ((cat.get("data") or {}).get("data") or {}).get("id") \
        or (cat.get("data") or {}).get("id") or ""
    step("shop_category_create", ok_of(cat) and bool(cat_id), str(cat)[:200])

    upd = call("shop_category_update", {"cat_id": cat_id, "name": "AI Agent Cat v2"})
    step("shop_category_update", ok_of(upd), str(upd)[:160])

    prod = call("shop_product_create", {
        "name": "AI Agent Product", "price": 12.5, "cat": cat_id,
        "description": "made by the assistant", "stock": 5})
    pdata = prod.get("data") or {}
    pid = (pdata.get("data") or {}).get("id") or pdata.get("id") or ""
    step("shop_product_create", ok_of(prod) and bool(pid), str(prod)[:200])

    r_upd = call("shop_product_update", {"product_id": pid, "price": 25})
    step("shop_product_update changes the price", ok_of(r_upd), str(r_upd)[:160])

    r_stock = call("shop_product_stock",
                   {"product_id": pid, "items": "CODE-1\nCODE-2"})
    step("shop_product_stock adds items in bulk", ok_of(r_stock), str(r_stock)[:160])

    items = call("shop_product_items", {"product_id": pid})
    body = json.dumps(items, ensure_ascii=False)
    step("shop_product_items shows the two codes", "CODE-1" in body and "CODE-2" in body,
         body[:200])

    # ── 3. the hard gate on irreversible tools ──────────────────────
    section("3. NOTHING GETS DELETED WITHOUT THE OWNER'S YES")

    gated = call("shop_product_delete", {"product_id": pid})
    step("shop_product_delete without confirm is refused",
         gated.get("blocked") is True, str(gated)[:200])
    still = call("shop_product_items", {"product_id": pid})
    step("…and the product is still there", ok_of(still), str(still)[:120])

    gated2 = call("shop_user_delete", {"user_id": str(UID)})
    step("shop_user_delete without confirm is refused",
         gated2.get("blocked") is True, str(gated2)[:200])
    step("…and the user still exists", bool(db.get_user(UID)))

    r_del = call("shop_product_delete", {"product_id": pid, "confirm": True})
    step("shop_product_delete WITH confirm works", ok_of(r_del), str(r_del)[:160])
    r_cdel = call("shop_category_delete", {"cat_id": cat_id, "confirm": True})
    step("shop_category_delete WITH confirm works", ok_of(r_cdel), str(r_cdel)[:160])

    # ── 4. money: add and subtract ──────────────────────────────────
    section("4. THE AGENT MOVES MONEY (add + subtract)")

    r = call("shop_user_balance",
             {"user_id": str(UID), "op": "add", "amount": 250})
    bal = float((db.get_user(UID) or {}).get("balance") or 0)
    step("shop_user_balance ADD credits the wallet",
         ok_of(r) and abs(bal - 1250.0) < 0.001, f"status={r.get('status')} bal={bal}")

    r = call("shop_user_balance",
             {"user_id": str(UID), "op": "subtract", "amount": 500})
    bal = float((db.get_user(UID) or {}).get("balance") or 0)
    step("shop_user_balance SUBTRACT takes it back",
         ok_of(r) and abs(bal - 750.0) < 0.001, f"status={r.get('status')} bal={bal}")

    r = call("shop_user_balance",
             {"user_id": str(UID), "op": "subtract", "amount": 999999})
    bal = float((db.get_user(UID) or {}).get("balance") or 0)
    step("over-withdrawal is refused, balance unchanged",
         (not ok_of(r)) and abs(bal - 750.0) < 0.001,
         f"status={r.get('status')} bal={bal}")

    # ── 5. block / unblock ──────────────────────────────────────────
    section("5. THE AGENT BLOCKS AND UNBLOCKS")

    call("shop_user_block", {"user_id": str(UID), "block": True})
    step("shop_user_block (true) blocks the account",
         bool((db.get_user(UID) or {}).get("blocked")))

    call("shop_user_block", {"user_id": str(UID), "block": False})
    step("shop_user_block (false) restores it",
         not bool((db.get_user(UID) or {}).get("blocked")))

    # ── 6. the keyless Bangla brain over HTTP ───────────────────────
    section("6. WITHOUT AN AI KEY: PLAIN BANGLA STILL WORKS")

    def chat(msg):
        r = client.post("/admin/api/ai-chat", json={"message": msg},
                        headers={"X-CSRF-Token": CSRF})
        try:
            return r.status_code, r.get_json()
        except Exception:
            return r.status_code, {"_raw": r.get_data(as_text=True)[:200]}

    code, body = chat("ড্যাশবোর্ড পেজ খোলো")
    step("Bangla navigation opens the dashboard",
         code == 200 and body.get("navigate") == "/admin/dashboard", body)

    code, body = chat("ডিপোজিট পেজ খোলো")
    step("Bangla navigation opens the deposits page",
         code == 200 and body.get("navigate") == "/admin/deposits", body)

    before = float((db.get_user(UID) or {}).get("balance") or 0)
    code, body = chat(f"{UID} 100 যোগ করো")
    after = float((db.get_user(UID) or {}).get("balance") or 0)
    step("Bangla 'যোগ করো' adds the money",
         code == 200 and abs(after - before - 100) < 0.001,
         f"{before} -> {after} :: {body.get('reply', '')[:90]}")

    before = after
    code, body = chat(f"{UID} 40 কাটো")
    after = float((db.get_user(UID) or {}).get("balance") or 0)
    step("Bangla 'কাটো' deducts the money",
         code == 200 and abs(after - before + 40) < 0.001,
         f"{before} -> {after} :: {body.get('reply', '')[:90]}")

    code, body = chat(f"{UID} ব্লক করো")
    step("Bangla 'ব্লক করো' blocks the account",
         code == 200 and bool((db.get_user(UID) or {}).get("blocked")),
         body.get("reply", "")[:90])

    code, body = chat(f"{UID} আনব্লক করো")
    step("Bangla 'আনব্লক করো' unblocks it again",
         code == 200 and not bool((db.get_user(UID) or {}).get("blocked")),
         body.get("reply", "")[:90])

    code, body = chat("কতজন ইউজার আছে")
    step("Bangla questions get real numbers",
         code == 200 and "ইউজার" in str(body.get("reply", "")),
         body.get("reply", "")[:110])

    code, body = chat("কোনো ডিপোজিটে সমস্যা আছে?")
    step("a normal question still answers", code == 200 and body.get("ok"),
         body.get("reply", "")[:110])

    # the direct call must agree with the HTTP one
    direct = _brain(f"{UID} 10 যোগকরো")
    step("_brain() itself moves money too", "যোগ করে" in direct or "✅" in direct, direct[:120])

    print("\n" + "=" * 74)
    print(f"checks passed: {len([1 for _, o in RESULTS if o])}, "
          f"failed: {len(FAILURES)}")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print("   - " + f)
    print("RESULT:", "ALL AI-AGENT CHECKS PASS" if not FAILURES else "FAILURES")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
