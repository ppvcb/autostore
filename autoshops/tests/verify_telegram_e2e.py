"""E2E for the TELEGRAM side: the user panel and the admin panel.

No message ever reaches a real chat here (that would reach the shop's
users), so the handlers are driven with STUBBED Telegram objects and a
TEMP copy of the database — but the walk is real, end to end:

    /start -> menu -> catalogue -> product -> buy -> the order lands in
    the database -> the credential is delivered -> the balance drops

Every exported handler is then called once with dummy arguments, so a
handler that would raise on a normal user action cannot hide.
"""
import io, json, os, shutil, sys, tempfile, time, asyncio, inspect, traceback

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE_DB = os.path.join(REPO, "data", "database.json")
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "shared"))
import paths  # noqa

TMP = tempfile.mkdtemp(prefix="tg_e2e_")
DATA = os.path.join(TMP, "database.json")
shutil.copy(LIVE_DB, DATA)

import storage
storage.db.path = DATA
storage.db.data = None
storage.db.reload()

FAILS = []
PASSES = 0
UID = 555000111
AID = 777000222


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


class Outbox:
    def __init__(self):
        self.sent = []

    def texts(self):
        return [m.get("text", "") for m in self.sent]

    def has(self, needle):
        return any(needle.lower() in t.lower() for t in self.texts())

    def clear(self):
        self.sent.clear()


OUT = Outbox()


class FakeUser:
    def __init__(self, uid, name="Tester", username="tester"):
        self.id = uid
        self.first_name = name
        self.last_name = ""
        self.username = username
        self.language_code = "en"


class FakeChat:
    def __init__(self, uid):
        self.id = uid
        self.type = "private"


class FakeMessage:
    def __init__(self, uid, text="", msg_id=1):
        self.message_id = msg_id
        self.from_user = FakeUser(uid)
        self.chat = FakeChat(uid)
        self.text = text
        self.date = time.time()
        self.reply_to_message = None
        self.photo = None
        self.document = None
        self.video = None

    async def reply_text(self, text, **kw):
        OUT.sent.append({"text": str(text), "chat": self.chat.id})
        return FakeMessage(self.chat.id, text, self.message_id + 1)

    async def reply_photo(self, photo=None, caption="", **kw):
        OUT.sent.append({"text": str(caption), "chat": self.chat.id, "photo": True})
        return FakeMessage(self.chat.id, caption, self.message_id + 1)

    async def reply_document(self, document=None, caption="", **kw):
        OUT.sent.append({"text": str(caption), "chat": self.chat.id, "doc": True})
        return FakeMessage(self.chat.id, caption, self.message_id + 1)

    async def reply_video(self, video=None, caption="", **kw):
        OUT.sent.append({"text": str(caption), "chat": self.chat.id, "video": True})
        return FakeMessage(self.chat.id, caption, self.message_id + 1)

    async def delete(self):
        return True

    async def edit_text(self, text, **kw):
        OUT.sent.append({"text": str(text), "chat": self.chat.id, "edited": True})
        return self

    async def edit_reply_markup(self, **kw):
        return self


class FakeCallback:
    def __init__(self, uid, data=""):
        self.id = "cb1"
        self.from_user = FakeUser(uid)
        self.chat_instance = FakeChat(uid)
        self.data = data
        self.message = FakeMessage(uid)
        self.answered = None

    async def answer(self, text="", **kw):
        self.answered = text

    async def edit_message_text(self, text="", **kw):
        OUT.sent.append({"text": str(text), "chat": self.chat_instance.id,
                         "edited": True})
        return self.message

    async def edit_message_reply_markup(self, **kw):
        return self.message

    async def delete_message(self, **kw):
        return True


class FakeBot:
    """The bits of ExtBot the panels actually touch."""

    def __init__(self, uid):
        self.uid = uid

    async def send_message(self, chat_id=None, text="", **kw):
        OUT.sent.append({"text": str(text), "chat": chat_id or self.uid})
        return FakeMessage(chat_id or self.uid, text)

    async def send_photo(self, chat_id=None, photo=None, caption="", **kw):
        OUT.sent.append({"text": str(caption), "chat": chat_id or self.uid,
                         "photo": True})
        return FakeMessage(chat_id or self.uid, caption)

    async def send_document(self, chat_id=None, document=None, caption="", **kw):
        OUT.sent.append({"text": str(caption), "chat": chat_id or self.uid,
                         "doc": True})
        return FakeMessage(chat_id or self.uid, caption)

    async def edit_message_text(self, chat_id=None, message_id=None, text="", **kw):
        OUT.sent.append({"text": str(text), "chat": chat_id or self.uid,
                         "edited": True})
        return FakeMessage(chat_id or self.uid, text)

    async def delete_message(self, chat_id=None, message_id=None, **kw):
        return True

    async def get_me(self):
        return FakeUser(self.uid, "AutoStoreBot", "autostore_bot")


class FakeContext:
    """CallbackContext stand-in: user_data, chat_id, bot, args."""

    def __init__(self, uid, data=None):
        self.bot = FakeBot(uid)
        self.user_data = {}
        self.chat_data = {}
        self.args = []
        self.error = None
        self.matches = []
        self._data = data or {}

    @property
    def chat_id(self):
        return self._data.get("chat_id", UID)

    @property
    def user_id(self):
        return self._data.get("user_id", UID)

    @property
    def data(self):
        return self._data

    async def send_message(self, text="", **kw):
        OUT.sent.append({"text": str(text), "chat": self.chat_id})
        return FakeMessage(self.chat_id, text)


class FakeUpdate:
    """Mimics aiogram's Update closely enough for the panels."""

    def __init__(self, uid, text=None, data=None):
        self.update_id = 1
        self.message = FakeMessage(uid, text or "") if text is not None else None
        self.callback_query = FakeCallback(uid, data or "") if data is not None else None
        self.effective_user = FakeUser(uid)
        self.effective_chat = FakeChat(uid)

    async def effective_message(self):
        return self.message


def ctx(uid=UID, data=None):
    return FakeContext(uid, data)


# ---------------------------------------------------------------
# a test user, category and product in the TEMP database
# ---------------------------------------------------------------
from storage import db

db.reload()
db.data.setdefault("users", {})[str(UID)] = {
    "id": UID, "name": "TG Tester", "username": "tester",
    "balance": 50.0, "total_spent": 0.0, "total_orders": 0,
    "ref_code": "TGTEST", "ref_earnings": 0.0, "blocked": False,
}
db.data.setdefault("categories", []).append(
    {"id": "tg_cat", "name": "TG Cards", "emoji": "💳", "on": True,
     "sub_categories": []})
db.data.setdefault("products", []).append({
    "id": 900, "cat": "tg_cat", "sub_cat": "", "name": "TG Test Card",
    "desc": "for the E2E suite", "price": 5.0, "cost_price": 1.0,
    "item_format": "email_pass", "stock": 2, "sold": 0, "emoji": "💳",
    "items": ["tguser1@mail.com:pass1", "tguser2@mail.com:pass2"],
    "content": "", "kind": "vpn", "data_amount": "", "data_unit": "",
    "delivery_mode": "auto", "on": True, "image": "", "fake_on": False,
    "fake_stock": 0, "created": time.time(),
})
# a second product whose pool holds DICTS — the shape the web wizard
# used to write. The delivery must survive that too.
db.data.setdefault("products", []).append({
    "id": 901, "cat": "tg_cat", "sub_cat": "", "name": "TG Dict Card",
    "desc": "dict-shaped items", "price": 3.0, "cost_price": 1.0,
    "item_format": "email_pass", "stock": 1, "sold": 0, "emoji": "💳",
    "items": [{"content": "dictuser@mail.com:dictpass"}],
    "content": "", "kind": "vpn", "data_amount": "", "data_unit": "",
    "delivery_mode": "auto", "on": True, "image": "", "fake_on": False,
    "fake_stock": 0, "created": time.time(),
})
asyncio.run(db.save())

import user_panel
import admin_panel
import utils

# ---- NO REAL TELEGRAM CALLS -------------------------------------------
# The panels talk to Telegram through utils._shared_bot(). Replace it
# with the stub so the suite can never reach a real chat (or a real
# customer) — the whole point of this suite is to exercise OUR code,
# not Telegram's servers.
_real_bot = utils._shared_bot


def _stub_bot():
    b = FakeBot(UID)
    b.get_me = lambda: _StubMe()
    return b


class _StubMe:
    id = 999
    username = "autostore_stub_bot"
    first_name = "Stub"


utils._shared_bot = _stub_bot
utils._bot_instance = None
for _mod in (user_panel, admin_panel):
    if hasattr(_mod, "utils"):
        _mod.utils._shared_bot = _stub_bot
    for _attr in ("safe_send", "safe_send_photo", "safe_delete", "safe_edit"):
        _fn = getattr(_mod, _attr, None)
        if _fn is not None and hasattr(_fn, "__globals__"):
            _fn.__globals__["_shared_bot"] = _stub_bot

# ---------------------------------------------------------------
head("1. THE TELEGRAM USER PANEL  (start -> menu -> catalogue -> buy)")

OUT.clear()
try:
    asyncio.run(user_panel.cmd_start(FakeUpdate(UID, text="/start"), ctx()))
    ok(len(OUT.sent) > 0, "the /start command answers", str(OUT.texts())[:110])
except Exception as exc:
    ok(False, "the /start command answers",
       f"{exc}\n{traceback.format_exc()[-300:]}")

db.reload()
ok(str(UID) in (db.data.get("users") or {}),
   "the user is registered in the database")

OUT.clear()
try:
    asyncio.run(user_panel.render_main(FakeUpdate(UID, text="menu"), ctx()))
    ok(len(OUT.sent) > 0, "the main menu renders", str(OUT.texts())[:110])
except Exception as exc:
    ok(False, "the main menu renders", f"{exc}\n{traceback.format_exc()[-300:]}")

OUT.clear()
try:
    kb = user_panel.product_list("tg_cat", db.data.get("products") or [], "USDT")
    labels = " ".join(str(b.text) for row in kb.inline_keyboard for b in row)
    ok("TG Test Card" in labels, "the catalogue lists the product", labels[:110])
except Exception as exc:
    ok(False, "the catalogue lists the product",
       f"{exc}\n{traceback.format_exc()[-300:]}")

OUT.clear()
try:
    asyncio.run(user_panel.open_product(FakeUpdate(UID, text="p"), ctx(), 900))
    ok(len(OUT.sent) > 0, "the product page opens", str(OUT.texts())[:110])
except Exception as exc:
    ok(False, "the product page opens", f"{exc}\n{traceback.format_exc()[-300:]}")

# --- the real purchase ---------------------------------------------------
db.reload()
bal_before = float((db.data.get("users") or {}).get(str(UID), {}).get("balance") or 0)
OUT.clear()
try:
    asyncio.run(user_panel.place_order(FakeUpdate(UID, text="buy"), ctx(), 900, 1))
    ok(True, "the buy runs")
except Exception as exc:
    ok(False, "the buy runs", f"{exc}\n{traceback.format_exc()[-300:]}")

db.reload()
orders = db.data.get("orders") or []
made = [o for o in orders if str(o.get("user_id")) == str(UID)]
ok(len(made) == 1, "the order reaches the database", f"{len(made)} order(s)")
if made:
    o = made[0]
    ok(bool(o.get("delivered")), "the credential is in the order",
       str(o.get("delivered"))[:100])
    ok(str(o.get("status")) in ("delivered", "paid", "new"),
       "the order has a status", str(o.get("status")))
bal_after = float((db.data.get("users") or {}).get(str(UID), {}).get("balance") or 0)
ok(bal_after == bal_before - 5.0, "the buyer paid 5 USDT",
   f"{bal_before} -> {bal_after}")

# --- the same purchase with a DICT-shaped pool -------------------------
OUT.clear()
bal2_before = float((db.data.get("users") or {}).get(str(UID), {}).get("balance") or 0)
try:
    asyncio.run(user_panel.place_order(FakeUpdate(UID, text="buy"), ctx(), 901, 1))
    ok(True, "a product whose pool holds DICTS is bought")
except Exception as exc:
    ok(False, "a product whose pool holds DICTS is bought",
       f"{exc}\n{traceback.format_exc()[-300:]}")

db.reload()
dict_order = [o for o in (db.data.get("orders") or [])
              if str(o.get("user_id")) == str(UID)
              and str(o.get("product_id")) == "901"]
ok(len(dict_order) == 1, "the dict-shaped order reaches the database",
   f"{len(dict_order)} order(s)")
if dict_order:
    o = dict_order[0]
    ok(bool(o.get("delivered")), "the dict-shaped credential is delivered",
       str(o.get("delivered"))[:90])
    ok(all(isinstance(x, str) for x in (o.get("delivered") or [])),
       "the delivered items are stored as plain strings",
       str(o.get("delivered"))[:90])

OUT.clear()
try:
    asyncio.run(admin_panel.cmd_admin(FakeUpdate(AID, text="/admin"), ctx(AID)))
    ok(True, "the admin panel opens")
except Exception as exc:
    ok(False, "the admin panel opens", f"{exc}\n{traceback.format_exc()[-300:]}")

# ---------------------------------------------------------------
head("2. EVERY TELEGRAM HANDLER (one call each, dummy arguments)")
# ---------------------------------------------------------------

VALUES = {
    "update": FakeUpdate(UID, text="hello"),
    "context": ctx(),
    "cat_id": "tg_cat",
    "category_id": "tg_cat",
    "cats": db.data.get("categories") or [],
    "subs": [],
    "sub_categories": [],
    "products": db.data.get("products") or [],
    "currency": "USDT",
    "back_cb": "menu:buy",
    "product_id": 900,
    "product": (db.data.get("products") or [{}])[0],
    "qty": 1,
    "label": "E2E",
    "text": "hello",
    "data": {},
    "dep": {"id": "dep_e2e", "amount": 10.0, "uid": UID, "user_id": UID,
            "status": "pending", "method": "bkash", "txid": "E2E-TX-1",
            "created": time.time()},
    "deposit": {"id": "dep_e2e", "amount": 10.0, "uid": UID,
                "user_id": UID, "status": "pending", "method": "bkash",
                "txid": "E2E-TX-1", "created": time.time()},
    "order": {"id": "ord_e2e", "invoice": "INV-E2E", "user_id": UID,
              "product_id": 900, "cat": "tg_cat", "cat_name": "TG Cards",
              "name": "TG Test Card", "qty": 1, "total": 5.0, "unit": "USDT",
              "status": "delivered", "kind": "vpn", "time": time.time(),
              "delivered": ["tguser1@mail.com:pass1"], "emoji": "💳"},
    "order_id": "ord_e2e",
    "user_id": UID,
    "uid": UID,
    "mode": "auto",
    "is_admin": False,
    "stock": 2,
    "kind": "vpn",
    "method": "bkash",
    "amount": 10.0,
    "code": "TGTEST",
    "name": "E2E",
    "value": "1",
    "message": FakeMessage(UID, "hello"),
    "msg": FakeMessage(UID, "hello"),
    "state": {},
    "payload": {},
    "rows": [],
    "row": {},
    "items": [],
    "item": {},
    "keys": [],
    "fields": {},
    "title": "E2E",
    "note": "",
    "reason": "",
    "dep_id": "dep_e2e",
    "txid": "E2E-TX-1",
    "txid_s": "E2E-TX-1",
    "screenshot": None,
    "photo": "",
    "index": 0,
    "idx": 0,
    "page": 1,
    "limit": 10,
    "offset": 0,
    "query": "",
    "f": "",
    "t": "",
    "methods": [{"key": "bkash", "label": "bKash", "icon": "💸"}],
    "partial": {},
    "settings": {},
    "requester_id": UID,
    "want_code": False,
    "admins": [],
    "helpers": [],
    "users": [],
    "pages": 1,
    "flt": "all",
    "stats": {"pending_orders": 0, "pending_deposits": 0, "users": 0,
              "products": 0, "revenue": 0.0, "today": 0},
    "role": "owner",
    "db": db,
    "channels": [],
    "dest": "home",
    "unit": "USDT",
    "paid": 0.0,
    "claimed": 0.0,
    "credit": 0.0,
}


def build_args(fn):
    sig = inspect.signature(fn)
    args = []
    for p in sig.parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if p.default is not inspect.Parameter.empty:
            continue
        if p.name in VALUES:
            args.append(VALUES[p.name])
        else:
            args.append(None)
    return args


SKIP = {"register", "claim_owner_if_unset", "clear_state", "mark_handled",
        "safe_answer", "esc", "money", "pe", "ib", "fmt_ts", "face_text",
        "is_valid_money", "kind_ok", "is_support_action", "is_admin_full",
        "is_blocked_user", "owner_id", "resolve_user_profile"}

for mod, label in ((user_panel, "user"), (admin_panel, "admin")):
    for name in sorted(dir(mod)):
        if name.startswith("_") or name in SKIP:
            continue
        fn = getattr(mod, name)
        if not callable(fn) or inspect.isclass(fn):
            continue
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            continue
        if any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values()):
            continue
        required = [p for p in sig.parameters.values()
                    if p.default is inspect.Parameter.empty
                    and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        if not required:
            continue
        # a callback handler needs an update that CARRIES a callback query
        args = build_args(fn)
        if "update" in VALUES and args:
            first = list(sig.parameters.values())[0]
            if first.name == "update":
                wants_callback = ("callback" in name or "cb" in name)
                args[0] = FakeUpdate(UID, text=None if wants_callback else "hello",
                                     data="menu")
        try:
            result = fn(*args)
            if inspect.iscoroutine(result):
                asyncio.run(result)
            ok(True, f"{label}.{name} runs")
        except Exception as exc:
            ok(False, f"{label}.{name} runs",
               f"{type(exc).__name__}: {exc}"[:140])

shutil.rmtree(TMP, ignore_errors=True)
utils._shared_bot = _real_bot
utils._bot_instance = None

print()
print(f"RESULT: {'ALL TELEGRAM CHECKS PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS[:10])}")
print(f"checks passed: {PASSES}, failed: {len(FAILS)}")
sys.exit(0 if not FAILS else 1)
