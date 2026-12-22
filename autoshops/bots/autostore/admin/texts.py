# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot — Message Templates (ENGLISH)
  EVERY dynamic value goes through esc() so a "_" or "*"
  in a name/username can never break Markdown parsing.

  The customer-facing screens are English. Only the welcome
  message and the menu button names stay in Bengali.
=========================================================
"""

from __future__ import annotations
from storage import fmt_ts, money
from utils import code, data_size_label, esc, esc_bold, esc_html, pe


# ---------------------------------------------------------------
# USER PANEL
# ---------------------------------------------------------------
def welcome(name: str, template: str) -> str:
    """The welcome line stays in Bengali (owner asked).

    A missing (None) or EMPTY template must never reach .format(): if the
    panel ever stored null/blank, /start used to crash with AttributeError
    (caught only as a raw "Something went wrong" for every user) or send a
    completely empty message the customer never sees. Both now fall back to
    the shipped Bengali welcome.
    """
    safe_name = esc(name) or "ব্যবহারকারী"
    if isinstance(template, str) and template.strip():
        try:
            rendered = template.format(name=safe_name)
            if rendered and rendered.strip():
                return rendered
        except Exception:
            pass   # broken placeholder -> fall through to default
    return (
        f"আসসালামু আলাইকুম {safe_name} ! 👋\n\n"
        "আমাদের শপে আপনাকে স্বাগতম! নিচ থেকে যে কোনো অপশন সিলেক্ট করুন:"
    )


def profile(record: dict, currency: str, orders_live: int,
            show_referral: bool = True) -> str:
    username = f"@{esc_html(record['username'])}" if record.get("username") else "—"
    name = esc_html(record.get("name") or "") or "—"
    ref_line = f"{pe('🎁')} Referral Code: <code>{esc_html(record.get('ref_code', '—'))}</code>\n" if show_referral else ""
    return (
        f"{pe('👤')} <b>Your Profile</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🆔')} User ID: <code>{esc_html(record.get('id', '—'))}</code>\n"
        f"{pe('👤')} Name: {name}\n"
        f"{pe('🔗')} Username: {username}\n"
        f"{pe('💰')} Balance: <b>{money(record.get('balance', 0))} {esc_html(currency)}</b>\n"
        + ref_line
        + f"{pe('📅')} Joined: {fmt_ts(record.get('joined'))}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )


def referral_panel(record: dict, ref_link: str, comm_pct: float,
                   currency: str, invited_count: int = 0) -> str:
    code_val = esc_html(record.get("ref_code") or "—")
    link_val = esc_html(ref_link or "—")
    earnings = money(record.get("ref_earnings", 0) or 0)
    try:
        comm_txt = f"{float(comm_pct):g}%"
    except Exception:
        comm_txt = "5%"
    return (
        f"{pe('🎁')} <b>Refer &amp; Earn</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🤝')} Invite friends using your link below and earn <b>{comm_txt}</b> "
        "commission on every deposit they make for <b>30 days</b> after joining!\n\n"
        f"{pe('👥')} Total Invited: <b>{int(invited_count or 0)}</b>\n"
        f"{pe('💰')} Referral Earnings: <b>{earnings} {esc_html(currency)}</b>\n"
        f"{pe('🏷')} Your Code: <code>{code_val}</code>\n\n"
        f"{pe('🔗')} <b>Your Referral Link:</b>\n<code>{link_val}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "👇 Tap Copy or Share below to invite friends."
    )


def order_history_empty() -> str:
    return f"{pe('❌')} <b>You have no orders yet!</b>"


def order_history(rows: list, currency: str, heading: str = "🧾 Order History") -> str:
    if not rows:
        return order_history_empty()

    status_map = {
        "pending":   f"{pe('⏳')} Pending",
        "approved":  f"{pe('🔄')} Processing",
        "delivered": f"{pe('✅')} Delivered",
        "rejected":  f"{pe('❌')} Rejected",
        "cancelled": f"{pe('⛔️')} Cancelled",
    }
    lines = [f"{pe('🧾')} <b>Order History</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for row in rows:
        lines += [
            f"{pe('🧾')} Invoice: <code>{esc_html(row.get('invoice',''))}</code>",
            f"{pe('📂')} Category: {esc_html(row.get('cat_name') or row.get('cat') or '—')}",
            f"{pe('📦')} Package: {esc_html(str(row.get('name','')))}" ,
            f"{pe('🔢')} Quantity: {row.get('qty',1)}",
            f"{pe('💵')} Paid: {money(row.get('total', 0))} {esc_html(currency)}",
            f"{pe('⏰')} Time: {fmt_ts(row.get('time'))}",
            f"{pe('📌')} Status: {status_map.get(row.get('status'), esc_html(str(row.get('status','—'))))}",
            "➖➖➖➖➖➖➖➖➖",
        ]
    return "\n".join(lines)


def support_panel(settings: dict, user_id: int = 0) -> str:
    my_id = f"{pe('🆔')} Your User ID: <code>{user_id}</code>\n" if user_id else ""
    return (
        f"{pe('🆘')} <b>Support &amp; Help</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{my_id}"
        "<b>How to talk to the admin:</b>\n\n"
        f"1️⃣ Write the <b>problem in one line</b> first\n"
        f"2️⃣ Send the <b>Deposit ID</b> and the <b>TrxID</b>\n"
        f"3️⃣ Send the payment <b>screenshot</b> {pe('📸')} in the same message\n"
        f"4️⃣ One message = faster answer\n\n"
        f"{pe('⏰')} <b>Waiting too long?</b> Contact support right away.\n\n"
        "👇 Tap the button below to talk to the admin directly."
    )


DEPOSIT_HEADER = (
    "💳 *How to deposit:*\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "💡 bKash, Nagad and Rocket: daily 12:00 AM – 11:00 PM. "
    "Binance Pay works 24/7.\n"
)


def deposit_methods(currency: str, minimum: float) -> str:
    return DEPOSIT_HEADER + f"🔸 Minimum deposit: *{money(minimum)} {currency}*\n"


def _account_box(account: str) -> str:
    """The payment address as a SMALL, one-line shadow box.

    A drawn frame (`┌──┐` / `│…│` / `└──┘`) needs a fixed-width block,
    and Telegram hangs its OWN "Copy code" bar on every `<pre>` code
    block — the client UI, not something a bot can switch off (owner
    asked twice for that button to be gone). So no code block is used:
    a `<blockquote>` is a box too, and one carries no copy button.

    One shaded line, nothing above it, nothing below it, no wide side
    padding — the gaps that made the old box look oversized are gone
    (owner asked for a smaller box).

    The value itself is NEVER touched: the customer reads exactly the
    string the owner configured, and the Copy button under the message
    sends that very same string to the clipboard.
    """
    number = str(account or "").strip()
    if not number:
        return ""
    return f"<blockquote><b>{esc_html(number)}</b></blockquote>"


def _brand_face(method: dict, fallback: str = "💳") -> str:
    """The brand logo of a payment method, ready for an HTML message.

    A Premium custom-emoji id (the logo the owner pasted into the
    Emoji/Logo box) can ONLY be drawn as a `<tg-emoji>` entity — the
    legacy Markdown parse mode has no custom-emoji syntax at all, so a
    plain id would either be dropped or shown as raw digits. A plain
    emoji is used exactly as it is.
    """
    face = str(method.get("emoji") or "").strip()
    if face.isdigit() and 15 <= len(face) <= 25:
        return '<tg-emoji emoji-id="%s">%s</tg-emoji>' % (face, fallback)
    if not face:
        # The owner uploaded a logo picture — Telegram cannot draw an
        # uploaded PNG inside a message, so the brand's own emoji is used
        # instead of an empty line.
        return fallback
    # The owner's own value lands in an HTML message, so "<" or "&" in it
    # would break the whole screen ("can't parse entities").
    return esc_html(face)


def deposit_ask_amount(method: dict, currency: str, minimum: float,
                       extra: str = "") -> str:
    """Step 1 — just ask how much. Clean single-purpose screen.

    HTML parse mode: this is the only way a Premium logo (a custom
    emoji id) can be drawn as text next to the method name.

    ``currency``/``minimum`` are already in the money this method takes
    (bKash / Nagad / Rocket pass "TK" and the taka minimum), and
    ``extra`` — when set — carries the conversion line the customer must
    understand ("you send TK, you are credited USDT by the rate").
    """
    face = _brand_face(method, method.get("emoji_plain") or "💳")
    face_str = f"{face} " if face else ""
    name = esc_html(method.get("name", ""))
    cur = esc_html(currency)
    # `extra` carries the conversion line. It is already HTML-safe: the
    # builder (user_panel._pm_credit_note) escapes the owner's currency
    # before it gets here, so it is NOT escaped twice.
    extra_line = f"\n{extra}" if extra else ""
    return (
        f"{face_str}<b>{name}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💵 How much <b>{cur}</b> do you want to deposit?\n"
        f"<i>Minimum: {money(minimum)} {cur}</i>"
        f"{extra_line}"
    )


def deposit_instruction(method: dict, currency: str, minimum: float,
                        amount: float = 0.0, extra: str = "") -> str:
    """Step 2 — the amount is known: show WHERE to send the money.

    The account number / Pay ID is THE thing the customer has to copy,
    so it is the centrepiece: a small one-line shadow box sitting right
    under the amount, with nothing above or below it inside the box —
    no empty rows, no wide padding (owner asked for a smaller box) and
    no copy bar glued to it (that one belongs to Telegram's code blocks
    and cannot be switched off). The number is printed exactly as the
    owner configured it — no grouping gaps (owner asked). The amount
    sits right above it, so nobody sends the wrong sum. The account type
    and the network lines were removed (owner asked) — they only added
    noise in front of the number. The payment reference is asked for in
    the NEXT step, after the customer taps "Payment Done".

    ``amount``/``currency`` are in the money this method takes (a bKash
    row says 500 TK), and ``extra`` carries the conversion result for the
    local wallets ("→ credited as X USDT by the rate").
    """
    face = _brand_face(method, method.get("emoji_plain") or "💳")
    face_str = f"{face} " if face else ""
    name = esc_html(method.get("name", ""))
    cur = esc_html(currency)

    # Exactly what the owner typed — printed with NO grouping gaps
    # (owner asked): "812368747" stays "812368747", never "8123 6874 7",
    # so the number on screen is the number the payment app expects.
    account = str(method.get("account", "")).strip()

    # The payment reference (TrxID / Order ID) is NOT asked for here: it
    # has its own step after the customer taps "Payment Done", so this
    # screen stays short (owner asked for a small screen).

    # The payment address — a one-line shadow box, no copy bar on it.
    acc_section = _account_box(account)

    # Owner's note — the 💡 is added only when the note does not already
    # carry its own icon, so the line never shows a double emoji.
    note = str(method.get("note", "")).strip()
    note_line = ""
    if note:
        icon = "" if not note[0].isalnum() else "💡 "
        note_line = f"{icon}{esc_html(note)}"

    # The box and the note are packed one under the other with NO empty
    # row in between: with a one-line box, a blank row made the whole
    # block read as a much bigger box than it is (owner asked smaller).
    middle = [part for part in (acc_section, note_line) if part]
    middle_block = ("\n".join(middle) + "\n") if middle else ""

    amount_line = (f"💵 <b>Amount:</b> {money(amount)} {cur}\n"
                   if amount else "")
    extra_line = (f"➡️ <i>{extra}</i>\n" if extra and amount else "")

    return (
        f"🏦 <b>Deposit Request</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💳 <b>Method:</b> {face_str}{name}\n"
        f"{amount_line}"
        f"{extra_line}"
        f"{middle_block}"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚡ <b>Tap the button below when the payment is done</b>"
    )


def deposit_ask_trxid(method: dict) -> str:
    """Step 3 — the money is on its way: ask for the payment reference.

    Each method names its own reference (bKash / Nagad / Rocket: TrxID,
    Binance Pay: the 18–20 digit Order ID) and, when the method declares a
    shape, the digits are spelled out so nobody sends the wrong thing.
    """
    trx = str(method.get("trx_label") or "").strip() or "TrxID"
    digits = method.get("trx_digits")
    if isinstance(digits, (list, tuple)) and len(digits) == 2:
        ask = f"⚙️ Send your *{esc(trx)}* ({digits[0]}–{digits[1]} digits)"
    else:
        ask = f"⚙️ Send your *{esc(trx)}*"
    return (
        "✅ *Payment marked as done!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{ask}\n"
        "_It is written on your payment success screen._"
    )


def deposit_ask_screenshot() -> str:
    """Step 4 — the reference is in, now the screenshot."""
    return (
        "📸 *One last thing — the screenshot*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ The admin will verify your payment and credit your balance.\n\n"
        "📎 Please send a *screenshot* of your payment:"
    )


def deposit_received(dep: dict, currency: str, extra: str = "") -> str:
    shot = (f"{pe('📸')} <b>Screenshot:</b> received {pe('✅')}" if dep.get("photo")
            else f"{pe('📸')} <b>Screenshot:</b> not sent {pe('⚠️')}")
    extra_line = (f"➡️ <i>{esc_html(extra)}</i>\n" if extra else "")
    return (
        f"{pe('✅')} <b>Your screenshot was sent to the admin.</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🆔')} <b>Deposit ID:</b> <code>{code(dep['id'])}</code>\n"
        f"{pe('🧾')} <b>TxID:</b> <code>{code(dep['txid'])}</code>\n"
        f"{pe('💵')} <b>Amount:</b> {money(dep['amount'])} {esc_html(currency)}\n"
        f"{extra_line}"
        f"{pe('💳')} <b>Method:</b> {esc_html(dep['method'])}\n"
        f"{shot}\n\n"
        f"{pe('⚡')} <b>Your balance will be credited as soon as the admin verifies it.</b>\n"
        f"{pe('⏰')} Usually it takes only 2-5 minutes.\n"
        f"{pe('🆘')} If it takes longer, tap the <b>Support</b> button."
    )


def _dep_numbers(dep: dict) -> tuple:
    """(credited, claimed) as floats — what landed vs what was promised.

    A part-approval credits only what actually arrived (claimed 50 TK,
    SMS said 5 → 5 credited). ``paid_amount`` is written by both approve
    paths right before this message is built; fall back to the claim for
    rows that never carried one.
    """
    def _f(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0
    credited = _f(dep.get("paid_amount")) or _f(dep.get("amount"))
    claimed = _f(dep.get("claimed_amount")) or _f(dep.get("amount")) or credited
    return credited, claimed


def deposit_approved(dep: dict, new_balance: float, currency: str,
                     unit: str = "") -> str:
    amount_cur = esc_html(unit) if unit else esc_html(currency)
    credited, claimed = _dep_numbers(dep)
    # A short payment must never read as a full one: say what landed and
    # what is still owed, in the same breath as the approval.
    under_line = ""
    if claimed - credited > 0.009:
        guide = ""
        if dep.get("flag_reason") == "underpay":
            # An approved row is CLOSED — the SMS matcher never touches it
            # again, so "send the rest here" would send money into a hole.
            guide = (
                f"{pe('💡')} This deposit is now closed. Send the remaining "
                f"money as a <b>new deposit</b> — or tap Support and we will "
                f"help.\n"
            )
        under_line = (
            f"{pe('⚠️')} Claimed: {money(claimed)} {amount_cur} • "
            f"actually received: <b>{money(credited)} {amount_cur}</b>\n"
            f"{pe('⏳')} Still owed: <b>{money(claimed - credited)} "
            f"{amount_cur}</b>\n"
            f"{guide}"
        )
    return (
        f"{pe('✅')} <b>Your deposit has been approved!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('💵')} Amount credited: <b>{money(credited)} {amount_cur}</b>\n"
        f"{under_line}"
        f"{pe('💳')} Method: {esc_html(dep['method'])}\n"
        f"{pe('🧾')} TxID: <code>{code(dep['txid'])}</code>\n"
        f"{pe('💰')} New Balance: <b>{money(new_balance)} {esc_html(currency)}</b>\n\n"
        f"Now you can buy products very easily! {pe('🛒')}"
    )


def deposit_rejected(dep: dict, note: str, currency: str,
                     unit: str = "") -> str:
    amount_cur = esc_html(unit) if unit else esc_html(currency)
    reason = esc_html(note) or "It was cancelled without any reason given."
    return (
        f"{pe('❌')} <b>Your deposit request was cancelled.</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('💵')} Amount: {money(dep['amount'])} {amount_cur}\n"
        f"{pe('🧾')} TxID: <code>{code(dep['txid'])}</code>\n"
        f"{pe('💬')} Reason: {reason}\n\n"
        "If it was a mistake, please try again — or tap <b>Support</b> and tell us."
    )


def deposit_txid_used(txid: str, other_id: str) -> str:
    # esc_html(): a TrxID comes from the customer — "<b>x" must print as
    # text in an HTML message, never as markup.
    return (
        f"{pe('⛔️')} <b>This TrxID has already been used!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🧾')} TrxID: <code>{esc_html(code(txid))}</code>\n"
        f"{pe('📌')} Used earlier in deposit: <code>{esc_html(code(other_id))}</code>\n\n"
        "A TrxID can be used <b>only once</b> — make a <b>new payment</b> "
        "and send a <b>new TrxID</b>."
    )


def deposit_txid_warn(txid: str, attempts: int, limit: int = 3) -> str:
    """2nd duplicate-TxID attempt — the customer is warned once."""
    left = max(0, limit - attempts)
    return (
        f"{pe('⚠️')} <b>WARNING — this TrxID was already used!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🧾')} TrxID: <code>{esc_html(code(txid))}</code>\n"
        f"{pe('🔢')} Your duplicate attempts: <b>{attempts}/{limit}</b>\n"
        f"{pe('❗')} One more duplicate attempt and your account will be "
        "<b>automatically blocked</b> ({left} warning left).\n\n"
        "A TrxID can be used <b>only once</b>. Please make a "
        "<b>new payment</b> and send its <b>new TrxID</b>."
    )


def deposit_txid_blocked(txid: str, attempts: int, limit: int = 3,
                         deleted: int = 0) -> str:
    """3rd (or 4th) duplicate-TxID attempt — account auto-blocked."""
    note = (f"{pe('🗑')} {deleted} duplicate deposit(s) were deleted.\n"
            if deleted else "")
    return (
        f"{pe('🚫')} <b>YOUR ACCOUNT HAS BEEN BLOCKED!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🧾')} TrxID: <code>{esc_html(code(txid))}</code>\n"
        f"{pe('🔢')} Duplicate attempts: <b>{attempts}/{limit}</b>\n"
        f"{note}\n"
        "You tried to reuse a Transaction ID that was already used. "
        "This is not allowed.\n\n"
        f"{pe('💬')} Still a problem? Contact <b>Custom Support</b> and "
        "explain your case — an admin can review and restore your account."
    )


def deposit_dup_auto_rejected(dep: dict, other_id: str, currency: str) -> str:
    return (
        f"{pe('🔔')} <b>Duplicate TrxID — approval blocked!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🆔')} Deposit: <code>{code(dep.get('id', ''))}</code>\n"
        f"{pe('🧾')} TxID: <code>{code(dep.get('txid', ''))}</code>\n"
        f"{pe('👤')} User: <code>{dep.get('user_id')}</code>\n"
        f"{pe('📌')} Other deposit: <code>{code(other_id)}</code>\n\n"
        "This TxID was <b>already used</b> — auto-rejected, no balance was added."
    )


def deposit_partial_banner(dep: dict, currency: str) -> str:
    """Shown at the top of the deposit screen when the user owes the rest."""
    claimed = dep.get("claimed_amount") or dep.get("amount", 0)
    paid = dep.get("paid_amount", 0)
    remaining = max(0.0, round(float(claimed) - float(paid), 2))
    pct = int(round(float(paid) * 100 / float(claimed))) if claimed else 0
    bar = "🟩" * (pct // 20) + "⬜" * (5 - pct // 20)
    return (
        "🧩 *You have one unfinished deposit*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 `{code(dep['id'])}`\n"
        f"💰 Total: *{money(claimed)} {currency}* • Received: *{money(paid)} {currency}*\n"
        f"⏳ Remaining: *{money(remaining)} {currency}*\n"
        f"{bar} *{pct}%*\n\n"
        "Send the remaining money with your *TrxID* and the full amount is "
        "credited to this deposit at once — no need to start a new deposit. 👇"
    )


def _held_amounts(dep: dict) -> tuple:
    """(claimed, paid, remaining) as floats for the hold banners."""
    def _f(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0
    claimed = _f(dep.get("claimed_amount")) or _f(dep.get("amount"))
    paid = _f(dep.get("paid_amount"))
    remaining = max(0.0, round(claimed - paid, 2))
    return claimed, paid, remaining


def deposit_hold_banner(dep: dict, currency: str) -> str:
    """Amount-mismatch hold (ফ্রিজ) — shown on the user's deposit screen.

    Claimed 50 TK but the SMS said 5: the row is NOT rejected, the money
    sits held for an admin, and the user must SEE that in full — which
    side is short, how much is safe, and what happens next.
    """
    claimed, paid, remaining = _held_amounts(dep)
    return (
        "🧊 *ডিপোজিট ফ্রিজে আছে — অ্যাডমিন যাচাই করছেন*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 `{code(dep['id'])}`\n"
        f"💰 দাবি: *{money(claimed)} {currency}* • "
        f"SMS এসেছে: *{money(paid)} {currency}*\n"
        f"⏳ কম পড়েছে: *{money(remaining)} {currency}*\n"
        f"🧾 TrxID: `{code(dep.get('txid', ''))}`\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ পাঠানো *{money(paid)} {currency}* নিরাপদে ফ্রিজে আছে — "
        "কোনো টাকা বাতিল হয়নি, ব্যালেন্সেও যোগ হয়নি।\n"
        "• অ্যাডমিন যাচাই করে যতটুকু এসেছে ততটুকু Approve করবেন।\n"
        "• বাকি টাকা পাঠাতে চাইলে এই ডিপোজিটেই পাঠান — নতুন ডিপোজিট "
        "খোলার দরকার নেই।\n"
        "📞 কোনো সমস্যা হলে স্ক্রিনশটসহ 🆘 *Support-এ* জানান।"
    )


def deposit_autoreject_banner(dep: dict, currency: str) -> str:
    """Fake / never-seen TrxID auto-reject — shown on the deposit screen.

    The user is told plainly: no SMS ever matched this TrxID, no money
    was credited, and BOTH recovery paths (late SMS self-heal, or
    Support with the real screenshot).
    """
    claimed, _, _ = _held_amounts(dep)
    return (
        "❌ *ডিপোজিট অটো-রিজেক্ট হয়েছে*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 `{code(dep['id'])}`\n"
        f"🧾 TrxID: `{code(dep.get('txid', ''))}`\n"
        f"💰 দাবি: *{money(claimed)} {currency}*\n"
        f"💳 Method: `{esc(dep.get('method', ''))}`\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⏱ অনেকক্ষণ ধরে এই TrxID-তে কোনো bKash SMS এসেনি — তাই ডিপোজিটটি "
        "অটো-রিজেক্ট করা হয়েছে। *ব্যালেন্সে কোনো টাকা যোগ হয়নি।*\n\n"
        "• সত্যিই টাকা পাঠিয়েছেন? 📸 স্ক্রিনশটসহ 🆘 *Support-এ* জানান — "
        "অ্যাডমিন যাচাই করে সমাধান করবেন।\n"
        "• ফোন বন্ধ থাকায় SMS দেরিতে পৌঁছালে — SMS এলে এটা নিজে থেকেই "
        "সেটেল হয়ে যাবে।"
    )


def deposit_history(rows: list, currency: str) -> str:
    """The user's own deposit list (newest first) — 📋 আমার ডিপোজিট."""
    from storage import deposit_unit
    face = {
        "approved": ("✅", "অনুমোদিত"),
        "rejected": ("❌", "বাতিল"),
        "flagged":  ("⚠️", "ফ্রিজে — যাচাই চলছে"),
        "blocked":  ("⛔️", "ব্লকড"),
        "partial":  ("🧩", "আংশিক জমা"),
        "pending":  ("⏳", "অপেক্ষমাণ"),
    }
    if not rows:
        return (
            "📋 *আমার ডিপোজিট*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "এখনও কোনো ডিপোজিট নেই। 💸\n\n"
            "নিচের *Deposit* বাটন দিয়ে প্রথম ডিপোজিট করুন।"
        )
    out = ["📋 *আমার ডিপোজিট*", "━━━━━━━━━━━━━━━━━━━━"]
    for i, d in enumerate(rows, 1):
        emoji, label = face.get(str(d.get("status", "")), ("❔", "অজানা"))
        unit = deposit_unit(d) or currency
        claimed, paid, _ = _held_amounts(d)
        shown = paid if paid > 0 else claimed
        txid = str(d.get("txid") or "")
        out.append(
            f"{i}. {emoji} *{money(shown)} {unit}* • "
            f"{esc(str(d.get('method') or ''))}\n"
            f"   {label} • 🕒 {fmt_ts(d.get('time'))}\n"
            f"   🆔 `{code(d.get('id', ''))}`"
            + (f" • 🧾 `{code(txid)}`" if txid and txid.upper() != "PGW_PENDING" else "")
        )
    out.append(
        "\n⏳ *অপেক্ষমাণ/ফ্রিজে* থাকা ডিপোজিটে টাকা পাঠালে এখানেই দেখা যাবে।"
    )
    return "\n".join(out)


def deposit_rest_ask(dep: dict, currency: str) -> str:
    """Ask for the TrxID of the next instalment."""
    claimed = dep.get("claimed_amount") or dep.get("amount", 0)
    paid = dep.get("paid_amount", 0)
    remaining = max(0.0, round(float(claimed) - float(paid), 2))
    return (
        f"💰 *Send the remaining {money(remaining)} {currency}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Deposit ID: `{code(dep['id'])}`\n"
        f"✅ Received so far: *{money(paid)} {currency}*\n"
        f"📨 Send the *TrxID* of this payment:\n\n"
        "Once you send the TrxID the whole "
        f"*{money(claimed)} {currency}* is credited to this deposit at once.\n"
        "Write `/cancel` to stop."
    )


def deposit_rest_txid_ok(dep: dict, txid: str, currency: str) -> str:
    claimed = dep.get("claimed_amount") or dep.get("amount", 0)
    paid = dep.get("paid_amount", 0)
    remaining = max(0.0, round(float(claimed) - float(paid), 2))
    return (
        f"✅ TrxID received: `{code(txid)}`\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🧾 Remaining payment: *{money(remaining)} {currency}*\n\n"
        "📸 Now send the *screenshot* of this payment (the SMS auto-approves "
        "it anyway, so the screenshot is optional)."
    )


def deposit_rest_done(dep: dict, currency: str) -> str:
    claimed = dep.get("claimed_amount") or dep.get("amount", 0)
    paid = dep.get("paid_amount", 0)
    return (
        "📦 *Remaining payment recorded!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Deposit ID: `{code(dep['id'])}`\n"
        f"💰 Total claimed: *{money(claimed)} {currency}*\n"
        f"✅ Received: *{money(paid)} {currency}*\n\n"
        f"As soon as the SMS arrives, the money is credited. ⏳"
    )


BUY_HEADER = "💰 What do you want to buy? Pick a category below:"


def category_list(categories: list) -> str:
    return BUY_HEADER


def _text_face(value: str, fallback: str = "") -> str:
    """Return an emoji that is safe to print inside Markdown text.

    A Premium custom-emoji id (15–25 digits) can ONLY be drawn as a
    button icon — a plain Markdown message has no syntax for it, so the
    raw id would appear as a string of digits. Unless the button already
    carries that icon, we simply drop the value here (or use the
    fallback).
    """
    face = str(value or "").strip()
    if face.isdigit() and 15 <= len(face) <= 25:
        return fallback
    return esc(face) if face else fallback


def category_header(cat: dict, currency: str) -> str:
    return f"{_text_face(cat.get('emoji'))} Pick a product from *{esc_bold(cat['name'])}*:"


def sub_category_header(cat: dict, sub: dict, currency: str) -> str:
    sub_emoji = _text_face(sub.get("emoji"))
    cat_emoji = _text_face(cat.get("emoji"))
    return (
        f"{cat_emoji} *{esc_bold(cat['name'])}*\n"
        f"{sub_emoji} {esc_bold(sub['name'])}\n\n"
        "Select a product:"
    )


def qty_panel(product: dict, qty: int, unit: float, currency: str, balance: float) -> str:
    total = unit * qty
    enough = "✅" if balance >= total else "⚠️"
    size = data_size_label(product)
    size_line = f"📦 Data size: *{size}*\n" if size else ""
    return (
        f"{_text_face(product.get('emoji'), '📦')} *{esc_bold(product['name'])}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{size_line}"
        f"💵 Price each: {money(unit)} {currency}\n"
        "➖➖➖➖➖➖➖➖➖\n"
        f"🔢 Quantity: *{qty}*\n"
        f"💰 Total cost: *{money(total)} {currency}*\n"
        f"🏦 Balance: {money(balance)} {currency} {enough}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )


ORDER_PLACED = (
    "⏳ *Your order is being processed...*\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "📦 Order ID: `{order_id}`\n"
    "🧾 Invoice: `{invoice}`\n"
    "📂 Category: {cat}\n"
    "📦 Package: {name}\n"
    "🔢 Quantity: {qty}\n"
    "💵 Total cost: {total} {currency}\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "✅ Your order was sent to the admin!\n"
    "You will get the delivery as soon as the admin verifies it. 🎁"
)


def insufficient_balance(need: float, balance: float, currency: str) -> str:
    return (
        "💸 *Your balance is not enough!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Needed: *{money(need)} {currency}*\n"
        f"🏦 Current balance: *{money(balance)} {currency}*\n"
        "💳 Deposit a little more and try again!"
    )


CANCELLED = "⛔️ The order was cancelled."


def delivered_note(invoice: str) -> str:
    return (
        f"🎁 *Your order has been delivered!*\n"
        f"🧾 Invoice: `{code(invoice)}`\n"
        "📦 Keep the items below safe."
    )


DELIVERY_PANEL = (
    "📦 *Delivery: copy the content below and use it*\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "{content}\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "⚠️ Use it only once."
)


NO_INPUT = (
    "🤖 I only work from the buttons.\n"
    "Pick one of the options in the menu below 👇"
)


# ---------------------------------------------------------------
# HISTORY CHANNEL
# ---------------------------------------------------------------
def history_delivery(order: dict, user: dict, currency: str) -> str:
    """The public AUTO DELIVERY card posted to the history channel.

    HTML + pe() like every other screen in the bot. This card used to be
    Markdown with raw emoji, so it was the one post in the channel that
    never got the Premium faces — now each line carries a <tg-emoji>
    built from PREMIUM_FACE (always in code, no data file needed).
    """
    # Mask username: @name → @na•••e
    raw_uname = str(user.get("username") or "")
    if raw_uname:
        if len(raw_uname) > 3:
            masked_uname = "@" + raw_uname[:2] + "•••" + raw_uname[-1:]
        else:
            masked_uname = "@" + "•" * len(raw_uname)
    else:
        masked_uname = "—"

    # Mask user ID: 1234567890 → 123•••890 (keep first 3 + last 3)
    uid_str = str(user.get("id", ""))
    masked_uid = (uid_str[:3] + "•••" + uid_str[-3:]) if len(uid_str) > 6 else uid_str

    return (
        f"{pe('✅')} <b>AUTO DELIVERY SUCCESS!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{pe('🧾')} Invoice: <code>{esc_html(str(order.get('invoice') or '—'))}</code>\n"
        f"{pe('👤')} Name: {esc_html(str(user.get('name') or '—'))}\n"
        f"{pe('🔗')} Username: {esc_html(masked_uname)}\n"
        f"{pe('🆔')} User ID: <code>{esc_html(masked_uid)}</code>\n\n"
        f"{pe('📂')} Category: {esc_html(str(order.get('cat_name') or order.get('cat') or '—'))}\n"
        f"{pe('📦')} Product: {esc_html(str(order.get('name') or '—'))}\n"
        f"{pe('🔢')} Quantity: {esc_html(str(order.get('qty', 1)))}\n"
        f"{pe('💰')} Amount: {esc_html(money(order.get('total', 0)))} {esc_html(str(currency or ''))}\n"
        f"{pe('🕒')} Time: {esc_html(fmt_ts(order.get('time')))}"
    )
