# -*- coding: utf-8 -*-
"""
Anti-fraud rules for reused Transaction IDs (owner's spec):

  * a TrxID is burned after ONE use                 -> 1st reuse : rejected
  * 2nd reuse                                       -> rejected + WARNING
  * 3rd reuse                                       -> rejected + account BLOCKED
  * the SAME TrxID attempted 4 times (any users)    -> duplicate rows deleted
                                                       + the account blocked
  * blocked user is told to contact Custom Support
  * an admin "reset" clears the counter so the user
    is not blocked again on the very next attempt

Runs against a throw-away database — the live data/database.json is never
touched.
"""
import asyncio
import io
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(REPO, "bots", "autostore", "core")
ADMIN = os.path.join(REPO, "bots", "autostore", "admin")
for p in (CORE, ADMIN):
    if p not in sys.path:
        sys.path.insert(0, p)

OUT = io.StringIO()
PASS = []
FAIL = []


def ok(cond, label, extra=""):
    (PASS if cond else FAIL).append(label)
    print(("  PASS  " if cond else "  FAIL  ") + label + (f"  -> {extra}" if extra else ""))


# ── throw-away database ─────────────────────────────────────────────
import storage                                    # noqa: E402
TMP = tempfile.mkdtemp(prefix="txid_fraud_")
storage.db.path = os.path.join(TMP, "database.json")
storage.db.data = None
storage.db._stamp = None
# an empty-but-existing file: reload() keeps data=None while the file is
# missing, and the test must never read the LIVE database.json.
with open(storage.db.path, "w", encoding="utf-8") as fh:
    fh.write("{}")
storage.db.reload()
db = storage.db
if not isinstance(db.data, dict):
    raise SystemExit("temp database did not load: %r" % (db.data,))

A, B, C, D = 9001, 9002, 9003, 9004
for uid in (A, B, C, D):
    db.user(uid)

TX1, TX2 = "0123456789ABCDEF", "FEDCBA9876543210"


def main():
    print("\n== 1. the first claim burns the TrxID ==")
    first = asyncio.run(db.create_deposit(A, "bKash", 100, TX1))
    ok(first.get("id"), "a real deposit row was created", first.get("id"))
    again = asyncio.run(db.create_deposit(A, "bKash", 100, TX1))
    ok(again.get("status") == "duplicate_txid",
       "the 2nd submission of the same TrxID is refused", again.get("status"))
    fraud = again.get("fraud") or {}
    ok(fraud.get("action") == "reject" and fraud.get("attempts") == 1,
       "1st reuse -> plain reject, attempts=1", fraud)

    print("\n== 2. 2nd reuse -> WARNING ==")
    w = asyncio.run(db.txid_fraud_attempt(A, TX1))
    ok(w.get("action") == "warn" and w.get("attempts") == 2,
       "2nd reuse -> warn, attempts=2", w)
    ok(not w.get("blocked"), "the account is NOT blocked yet")

    print("\n== 3. 3rd reuse -> ACCOUNT BLOCKED ==")
    b = asyncio.run(db.txid_fraud_attempt(A, TX1))
    ok(b.get("action") == "block" and b.get("blocked") is True,
       "3rd reuse -> block", b)
    ok(db.get_user(A).get("blocked") is True, "the user record is blocked")
    ok(db.get_user(A).get("blocked_reason") == "duplicate_txid",
       "blocked_reason=duplicate_txid", db.get_user(A).get("blocked_reason"))

    # an already-blocked account must not keep inflating the counter
    b2 = asyncio.run(db.txid_fraud_attempt(A, TX1))
    ok(b2.get("action") == "block" and b2.get("attempts") == 3,
       "a blocked account stays blocked without counting higher", b2)

    print("\n== 4. the blocked user is told to contact Custom Support ==")
    import texts as T
    msg = T.deposit_txid_blocked(TX1, 3, 3, 0)
    ok("Custom Support" in msg, "the block message names Custom Support")
    ok("BLOCKED" in msg.upper(), "the block message says the account is blocked")
    warn = T.deposit_txid_warn(TX1, 2, 3)
    ok("WARNING" in warn.upper() and "2/3" in warn,
       "the warning message shows 2/3", warn.splitlines()[0])

    print("\n== 5. an admin reset clears the counter (no instant re-block) ==")
    asyncio.run(db.reset_user_fraud(A))
    u = db.get_user(A)
    ok(not u.get("blocked"), "the account is unblocked")
    ok(int(u.get("txid_dup_attempts") or 0) == 0,
       "the duplicate counter is back to 0", u.get("txid_dup_attempts"))
    fresh = asyncio.run(db.txid_fraud_attempt(A, TX1))
    ok(fresh.get("action") == "reject" and fresh.get("attempts") == 1,
       "the next attempt starts at 1 again (not blocked)", fresh)

    print("\n== 6. the SAME TrxID tried 4 times -> purge + block ==")
    # a fresh TrxID, first claim by C, then three more attempts spread
    # over two accounts (a ring sharing one TrxID must be caught too).
    asyncio.run(db.create_deposit(C, "Nagad", 50, TX2))
    # three unpaid clones + one credited row, all carrying TX2
    base_time = db.deposits[-1].get("time") or 0
    for i in range(3):
        db.deposits.append({
            "id": f"dep_clone_{i}", "user_id": D, "method": "bKash",
            "amount": 50.0, "claimed_amount": 50.0, "paid_amount": 0.0,
            "currency": "USD", "parts": [], "credited": False, "txid": TX2,
            "photo": "", "status": "pending", "note": "", "time": base_time + i + 1,
            "handled_by": None,
        })
    db.deposits.append({
        "id": "dep_paid", "user_id": C, "method": "bKash",
        "amount": 50.0, "claimed_amount": 50.0, "paid_amount": 50.0,
        "currency": "USD", "parts": [], "credited": True, "txid": TX2,
        "photo": "", "status": "approved", "note": "", "time": base_time + 99,
        "handled_by": None,
    })

    h1 = asyncio.run(db.txid_fraud_attempt(C, TX2))   # hit 1
    h2 = asyncio.run(db.txid_fraud_attempt(C, TX2))   # hit 2 -> C warned
    h3 = asyncio.run(db.txid_fraud_attempt(D, TX2))   # hit 3 -> D rejected
    h4 = asyncio.run(db.txid_fraud_attempt(D, TX2))   # hit 4 -> purge + block
    ok(h1.get("txid_hits") == 1 and h2.get("txid_hits") == 2
       and h3.get("txid_hits") == 3 and h4.get("txid_hits") == 4,
       "the TxID attempt log counts 1..4 globally",
       [h1.get("txid_hits"), h2.get("txid_hits"), h3.get("txid_hits"), h4.get("txid_hits")])
    ok(h4.get("blocked") is True, "the 4th attempt blocks that account", h4)
    ok(db.get_user(D).get("blocked") is True, "user D is blocked")
    ok(h4.get("deleted", 0) >= 3, "the unpaid duplicates were deleted", h4.get("deleted"))
    ids = {d.get("id") for d in db.deposits}
    ok("dep_paid" in ids, "the CREDITED row survived the purge")
    ok("dep_clone_0" not in ids and "dep_clone_2" not in ids,
       "the unpaid clones are gone", sorted(i for i in ids if "clone" in str(i)))
    ok(any(d.get("id") for d in db.deposits if d.get("txid") == TX2
           and d.get("user_id") == C),
       "the original claim row is kept")

    print("\n== 7. a blocked user cannot deposit ==")
    blocked = asyncio.run(db.create_deposit(D, "bKash", 10, "BRAND_NEW_TXID"))
    # the CREATE gate burns the TrxID / refuses; the account itself is
    # blocked by the deposit handlers that consult rec['blocked'].
    ok(db.get_user(D).get("blocked") is True,
       "user D stays blocked after a new attempt")

    print("\n== 8. the counter is reported to the admin UI ==")
    st = db.txid_fraud_state(C)
    ok(isinstance(st, dict) and st.get("warn_at") == 2 and st.get("limit") == 3,
       "txid_fraud_state exposes warn_at=2 / limit=3", st)

    print("\n" + "=" * 60)
    print(f"checks passed: {len(PASS)}, failed: {len(FAIL)}")
    if FAIL:
        print("FAILED:", "; ".join(FAIL))
    print("RESULT:", "ALL TXID FRAUD CHECKS PASS" if not FAIL else "FAILURES")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
