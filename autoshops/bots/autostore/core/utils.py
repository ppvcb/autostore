# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot — Shared Utilities
=========================================================
"""

from __future__ import annotations
import logging
import os
import re
import time

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from storage import db


def esc(text) -> str:
    """Escape dynamic values for legacy Markdown parse mode.

    Only these can be backslash-escaped in legacy Markdown:
    backslash itself, asterisk, underscore, backtick, square bracket.
    (telegram.helpers.escape_markdown targets MarkdownV2 and would
    spray literal backslashes everywhere in legacy mode.)
    """
    return (
        str(text if text is not None else "")
        .replace("\\", "\\\\")
        .replace("*", "\\*")
        .replace("_", "\\_")
        .replace("`", "\\`")
        .replace("[", "\\[")
    )


def esc_bold(text) -> str:
    """esc() variant for values placed INSIDE a *bold* span.

    Legacy Markdown does not honor backslash-escapes when scanning
    for the closing "*" of a span, so "\\*" and "\\`" inside *...*
    break parsing. They are swapped for lookalike plain characters.
    """
    return esc(text).replace("\\*", "∗").replace("\\`", "'")


def esc_html(text) -> str:
    """Escape a dynamic value for the HTML parse mode.

    The HTML parse mode is the only one that can draw a Premium
    custom-emoji (the `<tg-emoji>` tag), so a few screens use it. There
    every `<`, `>` and `&` that is not part of a tag must become an
    entity — otherwise the API rejects the whole message.
    """
    return (
        str(text if text is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def face_text(value, fallback: str = "") -> str:
    """Return an emoji that is safe to print inside Markdown text.

    A Premium custom-emoji id (15–25 digits) can ONLY be drawn as a
    button icon — a plain Markdown message has no syntax for it, so the
    raw id would appear as a string of digits. The button itself already
    carries that icon; here we simply drop the value (or return the
    fallback).
    """
    v = str(value if value is not None else "").strip()
    if v.isdigit() and 15 <= len(v) <= 25:
        return fallback
    return v if v else fallback


# ── Premium emoji helper ─────────────────────────────────────────────────────
# Maps plain emoji → Telegram premium custom-emoji ID.
# Used by pe() to render animated premium emoji in messages.
# IDs sourced from keyboards.ICON and official Telegram emoji catalog.
_PE_MAP: dict[str, str] = {
    # status / actions
    "✅": "5215492745900077682",
    "❌": "6237621200579730083",
    "⚠️": "5336944168944047463",
    "⛔️": "5260293700088511294",
    "⛔":  "5260293700088511294",
    "🔄": "5373054098586233158",
    "⏳": "5325590580098770048",
    "🔔": "5370869956874073910",
    "🔕": "5373058977545043308",
    "📌": "5352922460897452503",
    "📍": "5352922460897452503",
    "🔍": "5463352748751753567",
    "🔎": "5463352748751753567",
    # money / finance
    "💰": "6235670349124477994",
    "💵": "6235670349124477994",
    "💸": "5373174941095050893",
    "💳": "6237797199749584348",
    "🏦": "5332455502917949981",
    "🪙": "5357303929929470982",
    "💎": "5433225396607199186",
    # user / profile
    "👤": "5352861489541714456",
    "👥": "5352861489541714456",
    "🆔": "5300846699692984966",
    "👋": "5353027129250453493",
    "🙋": "5353027129250453493",
    # shopping / products
    "🛒": "5352530614125265139",
    "📦": "5924720918826848520",
    "🛍️": "5352530614125265139",
    "🛍":  "5352530614125265139",
    "📬": "5967280668885913944",
    "🔑": "6005570495603282482",
    "🧿": "5467655876416001139",
    # orders / delivery
    "🧾": "5444856076954520455",
    "📋": "5204024191082318452",
    "📂": "5235968465612848639",
    "📁": "5352721946054268944",
    "🚚": "5352597830089347330",
    "🚀": "5352597830089347330",
    "⚡": "5352597830089347330",
    # communication
    "💬": "5443038326535759644",
    "📢": "6240298064716765079",
    "🔗": "6239758165852821213",
    "📸": "5348125953090403204",
    "📷": "5348125953090403204",
    # time / dates
    "🕐": "5420155432272438703",
    "⏰": "5420155432272438703",
    "📅": "5352862640592949843",
    # admin / settings
    "⚙️": "5420155432272438703",
    "⚙":  "5420155432272438703",
    "🔐": "5353022963132174959",
    "🔒": "5296369303661067030",
    "🔓": "5465443379917629504",
    "🛠️": "5336944168944047463",
    "🛠":  "5336944168944047463",
    "🎁": "5470942698267622410",
    "🎉": "5470942698267622410",
    "🏆": "5471952986970267163",
    "🌟": "6240272024330048999",
    "✨": "6240272024330048999",
    "⭐": "6240272024330048999",
    # misc
    "🆘": "5336944168944047463",
    "📊": "5352877703043258544",
    "📈": "5352877703043258544",
    "🌐": "5879585266426973039",
    "🔢": "5352862640592949843",
    "🗑️": "5422557736330106570",
    "🗑":  "5422557736330106570",
    "↩️": "5300846699692984966",
    "↩":  "5300846699692984966",
    "1️⃣": "5352862640592949843",
    "2️⃣": "5352862640592949843",
    "3️⃣": "5352862640592949843",
    "4️⃣": "5352862640592949843",
}


def pe(emoji: str, fallback: str = "") -> str:
    """Return a premium <tg-emoji> HTML tag for messages sent in HTML parse mode.

    Looks up the emoji in PREMIUM_FACE (keyboards.py) to get its custom
    emoji ID, then wraps it in a Telegram <tg-emoji> tag. This produces
    the animated/premium emoji look in any message that uses HTML parse mode.

    Falls back to the plain emoji if no ID is found (always visible).
    """
    try:
        from keyboards import PREMIUM_FACE, _norm_face
        eid = PREMIUM_FACE.get(_norm_face(emoji)) or PREMIUM_FACE.get(_norm_face(fallback or emoji))
        if eid:
            plain = fallback or emoji
            return f'<tg-emoji emoji-id="{eid}">{plain}</tg-emoji>'
    except Exception:
        pass
    return fallback or emoji


def code(text) -> str:
    """Make a value safe inside a `code span`: code spans are literal,
    so escaping would show stray backslashes — just strip backticks."""
    return str(text if text is not None else "").replace("`", "")


# ---------------------------------------------------------------
# Proxy data size — how much MB/GB one unit of a product carries
# ---------------------------------------------------------------
def data_size_label(product) -> str:
    """One product's data allowance → ``"1GB"`` / ``"100MB"`` / ``""``.

    Proxy sellers price by bandwidth, and buyers pick by size — the
    catalogue line reads "9Proxy | 1GB - $0.90" only when the product
    actually carries one. Amount and unit are stored separately (the
    form has a number box plus an MB/GB dropdown), and ``:g`` keeps
    1.0 from ever rendering as "1.0GB".
    """
    try:
        amount = float((product or {}).get("data_amount") or 0)
    except (TypeError, ValueError):
        return ""
    if amount <= 0:
        return ""
    unit = str((product or {}).get("data_unit") or "MB").strip().upper()
    if unit not in ("MB", "GB"):
        unit = "MB"
    return f"{amount:g}{unit}"


# =========================================================
#  Premium emoji auto-tagger
#
#  Converts every emoji that has a Telegram Premium counterpart
#  (premium_faces.json, built from emoji-catalog.md) into a
#  <tg-emoji emoji-id="..."> tag, so messages render the animated
#  Premium faces for everyone.
#
#  Message format rule (see _wrap_catalog_emojis / _md_to_html):
#    • messages that contain at least ONE catalog emoji are rewritten
#    • HTML-format messages: each face is wrapped in <tg-emoji>, the
#      markup is untouched
#    • Markdown / unformatted messages: the legacy-Markdown subset
#      (*bold*, _italic_, `code`, [label](url)) is first converted to
#      HTML (unknown faces left visible), then the emojis are tagged and
#      the parse mode switches to HTML
#    • nothing else in the message changes; messages with no catalog
#      emoji pass through byte-identical
# =========================================================

_CATALOG = None          # {normalized_face: emoji_id}
_CAT_TOKENS = None       # sorted longest-first face list for scanning
_CAT_RETRY_AT = 0.0      # next allowed re-read after a FAILED catalog load


# ---------------------------------------------------------------
# Premium emoji DATA — where the JSON files live
# ---------------------------------------------------------------
# The two catalogs used to sit loose in the project root, which made the
# folder look like a dump and mixed 1 MB of data in with the code. They
# now live in data/premium/, and every reader asks for them HERE instead
# of building a path of its own.
#
# The old root location is still accepted as a fallback, so an older
# deployment that has not moved its files yet keeps working.
_PREMIUM_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
PREMIUM_DIR = os.path.join(_PREMIUM_ROOT, "data", "premium")


def premium_path(name: str) -> str:
    """Absolute path of a premium data file (new folder first, legacy after)."""
    new = os.path.join(PREMIUM_DIR, name)
    if os.path.exists(new):
        return new
    legacy = os.path.join(_PREMIUM_ROOT, name)
    if os.path.exists(legacy):
        return legacy
    return new          # caller reports the error — the path is the new one


def _premium_catalog() -> dict:
    global _CATALOG, _CAT_TOKENS, _CAT_RETRY_AT
    # A FAILED load must not be cached forever: on a fresh install the
    # file can show up a few seconds after the bot already started (or a
    # deploy copies data/premium/ later). An empty catalog silently
    # downgrades EVERY message to flat emoji, so retry once a minute.
    if _CATALOG is None or (not _CATALOG and time.time() >= _CAT_RETRY_AT):
        import json, os
        _CAT_RETRY_AT = time.time() + 60
        _CATALOG = {}
        try:
            path = premium_path("premium_faces.json")
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            _CATALOG = {str(k).replace("\ufe0f", ""): str(v["id"])
                        for k, v in data.items() if isinstance(v, dict) and v.get("id")}
            if _CATALOG:
                _CAT_TOKENS = None      # rebuild the scan list too
        except Exception as exc:  # never let a data file break the bot
            log.warning("premium_faces.json not loaded: %s", exc)
            _CATALOG = {}
    return _CATALOG


def reload_premium_catalog() -> dict:
    """Re-read premium_faces.json from disk and rebuild both caches.

    The owner can press "Update Premium Emojis" in the Button Editor at any
    time: the file is the source of truth, this throws away the cached
    copies and parses it fresh. Returns {faces, tokens} counts for the
    confirmation message.
    """
    global _CATALOG, _CAT_TOKENS
    _CATALOG = None
    _CAT_TOKENS = None
    cat = _premium_catalog()
    return {"faces": len(cat), "tokens": len(cat)}


def _cat_tokens() -> list:
    global _CAT_TOKENS
    if _CAT_TOKENS is None:
        _CAT_TOKENS = sorted(_premium_catalog().keys(), key=len, reverse=True)
    return _CAT_TOKENS


def _owner_face_map() -> dict:
    """The owner's OWN face -> picture mapping for the message texts.

    "Next Emoji" can re-roll every emoji in the shop's messages; the
    result is written to the `message_faces` setting and is consulted
    HERE, before the curated table. An empty mapping means the shop
    behaves exactly as before.
    """
    try:
        from storage import db
        row = db.setting("message_faces") or {}
        if isinstance(row, dict) and row:
            return {str(k).replace("\ufe0f", ""): str(v)
                    for k, v in row.items() if v}
    except Exception:
        pass
    return {}


def _tag_replacement(match_text: str) -> str:
    face = str(match_text or "").replace("\ufe0f", "")
    owner = _owner_face_map()
    eid = owner.get(face) or _premium_catalog().get(face)
    if not eid:
        return match_text
    return f'<tg-emoji emoji-id="{eid}">{match_text}</tg-emoji>'


def _wrap_catalog_emojis(text: str) -> str:
    """Wrap every catalog face in <tg-emoji>…</tg-emoji>.

    Faces that live inside an HTML tag (e.g. inside the href attribute
    of an <a> that was authored by hand) are left alone.

    Faces that are ALREADY inside a <tg-emoji>…</tg-emoji> pair (every
    customer screen is built with pe()) are copied verbatim too: wrapping
    them a second time produced nested custom-emoji entities, Telegram
    refused the whole message with "can't parse entities", and safe_send
    fell back to plain text — which is exactly how the Premium faces
    turned into flat emoji again.
    """
    cat = _premium_catalog()
    if not cat or not text:
        return text
    tokens = [t for t in _cat_tokens() if not all(ord(c) < 128 for c in t)]
    out, i, n = [], 0, len(text)
    lower = text.lower()
    while i < n:
        if text[i] == "<":
            j = text.find(">", i)
            if j != -1:
                tag = text[i:j + 1]
                out.append(tag)
                i = j + 1
                if tag.lower().startswith("<tg-emoji"):
                    end = lower.find("</tg-emoji>", i)
                    if end != -1:          # copy the emoji inside it as-is
                        stop = end + len("</tg-emoji>")
                        out.append(text[i:stop])
                        i = stop
                continue
        matched = None
        for u in tokens:
            if text.startswith(u, i):
                matched = u
                # Swallow a trailing variation selector so it lives
                # INSIDE the tag instead of straying between tags.
                if i + len(u) < n and text[i + len(u)] == "\ufe0f":
                    matched += "\ufe0f"
                break
        if matched:
            out.append(_tag_replacement(matched))
            i += len(matched)
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


import re as _re
_CODE_SPAN = _re.compile(r"`([^`\n]+)`")
_MD_LINK = _re.compile(r"\[([^\]\n]{1,120})\]\((https?://[^)\s]{1,400})\)")
_MD_BOLD = _re.compile(r"\*([^*\n]{1,400})\*")
_MD_BOLD2 = _re.compile(r"\*\*([^*\n]{1,400})\*\*")
_MD_ITALIC = _re.compile(r"_([^_\n]{1,200})_")


def _md_to_html(text) -> str:
    """Minimal legacy-Markdown → HTML (this bot's messages only).

    Escapes &, <, > then rewrites the four constructs the bot uses
    (`code`, [label](url), *bold*, _italic_) to HTML tags. Anything
    unmatched is left as plain visible text.
    """
    s = str(text or "")
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    codes = []
    def _park(m):
        codes.append("<code>" + m.group(1) + "</code>")
        return "\x00" + str(len(codes) - 1) + "\x00"
    s = _CODE_SPAN.sub(_park, s)
    s = _MD_LINK.sub(r'<a href="\2">\1</a>', s)
    s = _MD_BOLD2.sub(r"<b>\1</b>", s)
    s = _MD_BOLD.sub(r"<b>\1</b>", s)
    s = _MD_ITALIC.sub(r"<i>\1</i>", s)
    for n, c in enumerate(codes):
        s = s.replace("\x00" + str(n) + "\x00", c)
    return s


def premiumize(text, parse_mode=None):
    """(text, parse_mode) → Telegram-premium-emoji-ready pair.

    No catalog emoji present → returned byte-identical.
    Markdown / unset → converted to HTML first (see _md_to_html).
    HTML → faces wrapped in-place; tags untouched.
    """
    cat = _premium_catalog()
    if not cat or text is None:
        return text, parse_mode
    if not isinstance(text, str):
        text = str(text)
    # Fast path: does this message contain at least one catalog face?
    probe = text.replace("\ufe0f", "")
    owner = _owner_face_map()
    if owner:
        if not any(u in probe for u in owner if not all(ord(c) < 128 for c in u)):
            return text, parse_mode
    elif not any(u in probe for u in _cat_tokens() if not all(ord(c) < 128 for c in u)):
        return text, parse_mode
    fmt = str(parse_mode or "").upper()
    if "HTML" in fmt:
        return _wrap_catalog_emojis(text), parse_mode
    # Legacy Markdown (or no parse mode): convert, then wrap, then HTML.
    return _wrap_catalog_emojis(_md_to_html(text)), HTML



def parse_data_size(text):
    """Admin's "100MB" / "1gb" → ``(amount, unit)``; clear → ``("", "")``.

    Returns ``None`` when the text cannot be read at all, so the caller
    can re-ask instead of writing junk into the product. A bare number
    is MB (the prompt always shows units), and "-" / "—" / "0" wipe
    the size off the product.
    """
    s = str(text or "").strip().lower().replace(" ", "")
    if s in ("", "-", "—", "–", "0", "clear", "none", "মুছুন"):
        return "", ""
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)(mb|gb)?$", s)
    if not m:
        return None
    try:
        amount = float(m.group(1))
    except ValueError:
        return None
    if amount <= 0:
        return "", ""
    return amount, (m.group(2) or "mb").upper()


logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("autostore")

MD = ParseMode.MARKDOWN
HTML = ParseMode.HTML


# ---------------------------------------------------------------
# Sending helpers (never crash the bot because of one bad chat)
# ---------------------------------------------------------------
# ---------------------------------------------------------------
# Keyboard self-healing
# ---------------------------------------------------------------
# Telegram validates the WHOLE message: one button with a bad field
# ("invalid button style specified", "CUSTOM_EMOJI_INVALID", ...) kills
# the entire screen and the customer sees NOTHING — a button that looks
# dead. The cure is not to guess the API: strip the decoration (the
# colour + the Premium icon) and send the very same screen again, plain.
# The screen then always appears.
_MARKUP_ERRORS = (
    "invalid button style",
    "button_style_invalid",
    "can't parse inlinekeyboardbutton",
    "can't parse keyboardbutton",
    "custom_emoji_invalid",
    "custom emoji",
    "invalid button type",
    "button_type_invalid",
    "wrong type of the web app",
)


def markup_rejected(exc) -> bool:
    """True when Telegram refused a message because of its BUTTONS."""
    msg = str(exc).lower()
    return any(marker in msg for marker in _MARKUP_ERRORS)


# ---------------------------------------------------------------
#  The Premium-icon reality check
# ---------------------------------------------------------------
# Telegram only lets a button carry an animated Premium icon when the
# account that OWNS the bot has a Telegram Premium subscription. When it
# does not, the API refuses the message, the shop is sent plain, and the
# whole shop silently looks "simple" however the switch is set. The
# owner has to be told — otherwise he keeps wondering why the icons he
# picked never show up.
_premium_warned_at = 0.0


async def warn_premium_once(bot, exc) -> None:
    """Tell the owners (at most once an hour) why the icons vanished."""
    global _premium_warned_at
    low = str(exc).lower()
    if not ("premium" in low or "custom_emoji" in low
            or "custom emoji" in low):
        return
    now = time.time()
    if now - _premium_warned_at < 3600:
        return
    _premium_warned_at = now
    try:
        from storage import admin_id_list
        ids = list(admin_id_list() or [])
    except Exception:
        ids = []
    if not ids:
        return
    note = (
        "⚠️ *Telegram refused the Premium button icons.*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "একটা বাটনে অ্যানিমেটেড Premium ছবি আঁকতে হলে যে অ্যাকাউন্টটা "
        "এই বটটার মালিক, তার *Telegram Premium* লাগবে। না থাকলে টেলিগ্রাম "
        "ছবিগুলো ফেলে দেয়, আর পুরো শপ সিম্পল দেখায়।\n\n"
        "Premium নিয়ে আবার চেষ্টা করুন ✨"
    )
    for uid in ids:
        try:
            await bot.send_message(uid, note, parse_mode=MD)
        except Exception:
            pass
    # Remember it, so the WEB panel can show the owner WHY the icons are
    # missing (the bot's Telegram would otherwise stay silent about it).
    try:
        from storage import db as _db
        _db.reload()
        _db.settings["premium_icon_error"] = {
            "at": int(now), "error": str(exc)[:200]}
        await _db.save()
    except Exception:
        pass


def strip_html(text) -> str:
    """The message without its HTML tags.

    The emergency fallback for the HTML screens: if Telegram ever refuses
    the markup, the customer must read a clean message — never raw
    "<b>Deposit Request</b>" in the chat.
    """
    import re as _re
    return _re.sub(r"<[^>]+>", "", str(text or ""))


def plain_markup(markup):
    """A copy of the markup without the colour and the Premium icon.

    Returns None when there is nothing to strip (so the caller can tell
    "no decoration" apart from "no keyboard at all").

    The buttons are rebuilt from their constructor arguments: the
    `api_kwargs` slot of a PTB object is read-only, so the only way to
    drop `style` / `icon_custom_emoji_id` is to build a new button.
    """
    if markup is None:
        return None
    rows = getattr(markup, "inline_keyboard", None)
    is_inline = rows is not None
    if rows is None:
        rows = getattr(markup, "keyboard", None)
    if rows is None:
        return None

    plain_rows = [[_strip_button(b) for b in row] for row in rows]

    try:
        if is_inline:
            return markup.__class__(plain_rows)
        extra = {}
        for field in ("resize_keyboard", "one_time_keyboard",
                      "input_field_placeholder", "selective", "is_persistent"):
            value = getattr(markup, field, None)
            if value is not None:
                extra[field] = value
        return markup.__class__(plain_rows, **extra)
    except Exception:
        return None


# The constructor arguments of the two button types (everything except
# the decoration that may be rejected by the API).
_INLINE_BUTTON_FIELDS = (
    "text", "url", "callback_data", "switch_inline_query",
    "switch_inline_query_current_chat", "callback_game", "pay",
    "login_url", "web_app", "switch_inline_query_chosen_chat", "copy_text",
)
_KEYBOARD_BUTTON_FIELDS = (
    "text", "request_contact", "request_location", "request_poll",
    "request_chat", "request_users", "web_app",
)


def _strip_button(button):
    """The same button without the Premium icon and the copy box.

    `copy_text` is a one-tap copy button — a decoration, not the button's
    job — so it is dropped too, for clients/API versions that do not know
    the field. A button must carry exactly one type, so when the dropped
    decoration was the only field it had, a harmless no-op callback is
    given instead: Telegram then accepts the keyboard rather than
    rejecting the whole message.

    The COLOUR is kept on purpose: only the Premium icon is the
    decoration the API may refuse, and a button with neither a style nor
    an icon is a plain TEXT button — Telegram refuses those inside an
    inline keyboard, so dropping the colour would take the whole screen
    down instead of just the picture.
    """
    from telegram import InlineKeyboardButton, KeyboardButton

    if isinstance(button, InlineKeyboardButton):
        fields = _INLINE_BUTTON_FIELDS
    elif isinstance(button, KeyboardButton):
        fields = _KEYBOARD_BUTTON_FIELDS
    else:
        return button

    kwargs = {}
    for field in fields:
        if field == "copy_text":
            continue
        value = getattr(button, field, None)
        if value is not None:
            kwargs[field] = value

    # the style lives in the api_kwargs slot (PTB) — carry it over
    try:
        style = (getattr(button, "api_kwargs", None) or {}).get("style")
    except Exception:
        style = None
    if style:
        kwargs["api_kwargs"] = {"style": style}

    types = ("url", "callback_data", "web_app", "login_url",
             "switch_inline_query", "switch_inline_query_current_chat",
             "copy_text", "pay", "callback_game", "switch_inline_query_chosen_chat")
    if not any(field in kwargs for field in types):
        kwargs["callback_data"] = "noop"

    try:
        return button.__class__(**kwargs)
    except Exception:
        return button


async def safe_send(first, second=None, text=None, reply_markup=None, **kwargs):
    """Send a message without ever crashing the caller.

    Two calling conventions are both accepted:
      safe_send(bot, chat_id, text, ...)      — explicit Bot object
      safe_send(chat_id, text, ...)            — shared Bot is used

    On Markdown parse errors the message is retried as plain text so a
    single "_" or "*" in dynamic data can never make a button look dead.
    On a rejected KEYBOARD the same screen is retried without colours
    and Premium icons, so a style/icon the API dislikes can never take a
    whole screen down.
    """
    if hasattr(first, "send_message"):
        bot, chat_id, msg = first, second, text
    else:
        bot, chat_id, msg = _shared_bot(), first, second
    # Premium-emoji-upgrade: tags every catalog face in the text
    # (see premiumize in this module). Untouched when no face exists.
    _pm = kwargs.pop("parse_mode", None)
    msg, _pm = premiumize(msg, _pm if _pm is not None else MD)
    kwargs["parse_mode"] = _pm
    try:
        return await bot.send_message(chat_id, msg, reply_markup=reply_markup, **kwargs)
    except Forbidden:
        log.warning("Blocked/deactivated chat: %s", chat_id)
    except TelegramError as exc:
        low = str(exc).lower()
        if ("can't parse entities" in low or "can't find end of the entity" in low
                or "entity_text_invalid" in low or "entity_bounds_invalid" in low):
            log.error("send parse failed (%s): %s - retrying as plain text", chat_id, exc)
            try:
                plain = dict(kwargs)
                was_html = str(plain.get("parse_mode") or "").upper() == "HTML"
                plain.pop("parse_mode", None)
                body = strip_html(msg) if was_html else msg
                return await bot.send_message(chat_id, body, reply_markup=reply_markup, **plain)
            except TelegramError as exc2:
                log.error("plain retry failed (%s): %s", chat_id, exc2)
        elif markup_rejected(exc) and reply_markup is not None:
            log.error("keyboard rejected (%s): %s - retrying without styles/icons",
                      chat_id, exc)
            await warn_premium_once(bot, exc)
            plain_kb = plain_markup(reply_markup)
            if plain_kb is not None:
                try:
                    return await bot.send_message(chat_id, msg,
                                                  reply_markup=plain_kb, **kwargs)
                except TelegramError as exc2:
                    log.error("plain keyboard retry failed (%s): %s", chat_id, exc2)
        else:
            log.error("send_message failed (%s): %s", chat_id, exc)

    # Last resort: the customer MUST see something. Drop the keyboard and
    # the formatting and send the bare text.
    try:
        bare = dict(kwargs)
        was_html = str(bare.get("parse_mode") or "").upper() == "HTML"
        bare.pop("parse_mode", None)
        body = strip_html(msg) if was_html else msg
        return await bot.send_message(chat_id, body, **bare)
    except Exception:
        pass
    return None


_bot_instance = None


def _shared_bot():
    """Lazily-created Bot used when callers only pass a chat id."""
    global _bot_instance
    if _bot_instance is None:
        from telegram import Bot

        from config import BOT_TOKEN

        _bot_instance = Bot(token=BOT_TOKEN)
    return _bot_instance


async def safe_edit(update: Update, text: str, reply_markup=None, **kwargs):
    """Edit the tapped message; fall back to a fresh message when there is none.

    Never leaves the button looking "dead": on edit failure (bad Markdown,
    deleted message, invalid markup, ...) it logs the real error, answers
    the callback so the loading spinner stops, and sends the content as a
    new message so the admin still sees the product panel.

    ``parse_mode`` may be overridden (e.g. HTML for messages whose URLs
    contain "_" — legacy Markdown would eat those as italic markers).
    """
    parse_mode = kwargs.pop("parse_mode", None)
    text, parse_mode = premiumize(text, parse_mode if parse_mode is not None else MD)
    query = getattr(update, "callback_query", None)
    if query is None:
        return await safe_send(update.effective_chat.id, text,
                               reply_markup=reply_markup,
                               parse_mode=parse_mode, **kwargs)
    try:
        await query.edit_message_text(
            text, parse_mode=parse_mode, reply_markup=reply_markup, **kwargs
        )
    except TelegramError as exc:
        msg = str(exc).lower()
        if "not modified" in msg:
            # Text identical — still need to update the buttons. Retry with
            # a zero-width tweak so Telegram accepts the edit.
            try:
                await query.edit_message_text(
                    text + "\u200b", parse_mode=parse_mode,
                    reply_markup=reply_markup, **kwargs
                )
                return None
            except TelegramError:
                pass
            try:
                await query.answer()
            except TelegramError:
                pass
            return None
        if ("can't parse entities" in msg or "can't find end of the entity" in msg
                or "entity_text_invalid" in msg or "entity_bounds_invalid" in msg):
            # Markdown broke (e.g. unescaped "_" in dynamic data) — retry
            # the edit as plain text before falling back to a new message.
            log.error("edit parse failed: %s - retrying as plain text", exc)
            try:
                plain = dict(kwargs)
                was_html = str(parse_mode or "").upper() == "HTML"
                plain.pop("parse_mode", None)
                body = strip_html(text) if was_html else text
                await query.edit_message_text(
                    body, reply_markup=reply_markup, **plain
                )
                return None
            except TelegramError as exc2:
                log.error("plain edit retry failed: %s", exc2)
        if markup_rejected(exc) and reply_markup is not None:
            # Telegram refused the BUTTONS (bad style / premium icon) — the
            # screen itself is fine. Send it again without the decoration.
            log.error("edit keyboard rejected: %s - retrying plain", exc)
            await warn_premium_once(query.get_bot(), exc)
            plain_kb = plain_markup(reply_markup)
            if plain_kb is not None:
                try:
                    await query.edit_message_text(
                        text, parse_mode=parse_mode,
                        reply_markup=plain_kb, **kwargs
                    )
                    return None
                except TelegramError as exc2:
                    log.error("plain keyboard edit retry failed: %s", exc2)
        log.error("edit failed (%s): %s | text preview: %r",
                  getattr(update.effective_user, "id", "?"), exc, text[:200])
        try:
            await query.answer(f"⚠️ Could not show this: {exc}", show_alert=True)
        except TelegramError:
            pass
        # Fallback: deliver as a fresh message so nothing looks dead.
        await safe_send(update.effective_chat.id, text,
                        reply_markup=reply_markup,
                        parse_mode=parse_mode, **kwargs)
    return None


async def safe_answer(update: Update, text: str = "", alert: bool = False):
    query = getattr(update, "callback_query", None)
    if query is None:
        return None
    try:
        await query.answer(text, show_alert=alert)
    except TelegramError:
        pass


async def safe_delete(bot, chat_id, message_id) -> bool:
    """Delete one Telegram message; never raises.

    Used to auto-clean a wizard's earlier steps (the deposit flow, before
    the customer reaches the next step). A message that was already deleted
    or is unreachable is fine — history still stays tidy.
    """
    try:
        if bot is None or not message_id:
            return False
        await bot.delete_message(chat_id=int(chat_id), message_id=int(message_id))
        return True
    except Exception:
        return False


def target_int(value, fallback: int) -> int:
    """Accept '@channel', '-100123', 123 or '@123' and return a usable chat id."""
    if value is None:
        return fallback
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return fallback
    if text.lstrip("@").lstrip("-").isdigit():
        return int(text)
    return normalize_channel(text, fallback=fallback)


def normalize_channel(value, fallback=0):
    """Normalize a channel setting to something Telegram accepts.

    Admins often type a bare ``AutoStoreHistory`` (no @), a full
    ``https://t.me/AutoStoreHistory`` link, or a ``-100...`` id. A bare
    name looks saved-but-never-delivered (Telegram answers "chat not
    found"), so fix it here instead of failing silently:

    * ``-100123...`` / digits  -> int id
    * ``t.me/name`` / full URL -> ``@name``
    * ``@name``                -> ``@name``
    * ``name``                 -> ``@name``
    * invite links (``t.me/+...``) cannot become a chat id -> returned
      as-is; the caller logs the failure instead of crashing.
    """
    if value is None:
        return fallback
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return fallback
    # Full invite / message link: https://t.me/AutoStoreHistory[/123]
    low = text.lower()
    if "t.me/" in low:
        try:
            tail = text.split("t.me/", 1)[1].strip().lstrip("@").strip("/").split("/")[0].split("?")[0].strip()
        except Exception:
            tail = ""
        if tail and not tail.startswith("+"):
            text = "@" + tail.lstrip("@")
        else:
            return text  # invite hash — not usable as chat_id, caller handles
    if text.lstrip("@").lstrip("-").replace(" ", "").isdigit():
        try:
            return int(text.lstrip("@"))
        except ValueError:
            return fallback
    if text.startswith("@"):
        return text if len(text) > 1 else fallback
    # Bare username like "AutoStoreHistory" -> "@AutoStoreHistory".
    if all(ch.isalnum() or ch == "_" for ch in text) and len(text) >= 3:
        return "@" + text
    return text


# Remember processed callback ids so a double-tap can never charge twice.
# (Module-level dict — WITHOUT this definition every button press raised
# NameError: _DONE_IDS and the user saw "Something went wrong".)
_DONE_IDS: dict = {}
_DONE_TTL = 5.0


def mark_handled(update, ttl: float = _DONE_TTL) -> bool:
    """Return True the first time this callback_query id is seen.

    Any later call for the same id within `ttl` seconds returns False
    (the caller must not process it again).  Old entries are pruned so
    the dict cannot grow without bound.
    """
    import time as _time

    query = getattr(update, "callback_query", None)
    cid = getattr(query, "id", None)
    if not cid:
        return True  # no id -> cannot dedup, allow
    now = _time.time()
    # prune expired
    if len(_DONE_IDS) > 512:
        for k, t in list(_DONE_IDS.items()):
            if now - t > _DONE_TTL:
                _DONE_IDS.pop(k, None)
    if cid in _DONE_IDS and now - _DONE_IDS[cid] <= ttl:
        return False
    _DONE_IDS[cid] = now
    return True


async def safe_send_photo(first, second=None, photo=None, caption=None,
                          reply_markup=None, **kwargs):
    """Send a photo message without crashing the caller.

    Two calling conventions:
      safe_send_photo(bot, chat_id, photo, ...)   — explicit Bot object
      safe_send_photo(chat_id, photo, ...)         — shared Bot is used
    """
    if hasattr(first, "send_photo"):
        bot, chat_id, file_id = first, second, photo
    else:
        bot, chat_id, file_id = _shared_bot(), first, second
    _pm = kwargs.pop("parse_mode", None)
    caption, _pm = premiumize(caption, _pm if _pm is not None else MD)
    kwargs["parse_mode"] = _pm
    try:
        return await bot.send_photo(
            chat_id, file_id, caption=caption, reply_markup=reply_markup, **kwargs
        )
    except Forbidden:
        log.warning("Blocked/deactivated chat: %s", chat_id)
    except TelegramError as exc:
        if markup_rejected(exc) and reply_markup is not None:
            log.error("photo keyboard rejected (%s): %s - retrying plain", chat_id, exc)
            plain_kb = plain_markup(reply_markup)
            if plain_kb is not None:
                try:
                    return await bot.send_photo(
                        chat_id, file_id, caption=caption,
                        reply_markup=plain_kb, **kwargs
                    )
                except TelegramError as exc2:
                    log.error("plain photo retry failed (%s): %s", chat_id, exc2)
        else:
            log.error("send_photo failed (%s): %s", chat_id, exc)
    return None


async def push(target: str, text: str, reply_markup=None):
    """Send a message to a configured chat/channel, ignoring all failures."""
    chat = target_int(target, 0)
    if not chat:
        return None
    return await safe_send(target_int(target, chat), text, reply_markup=reply_markup)


# ---------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------
def mask(number, keep: int = 4) -> str:
    text = str(number)
    if len(text) <= keep:
        return text
    return f"{text[:keep]}****{text[-2:]}"


def username_of(user_id: int) -> str:
    """@username, pre-escaped for Markdown (usernames may contain _)."""
    record = db.get_user(user_id)
    if record and record.get("username"):
        return "@" + esc(record["username"])
    return "—"


def clear_state(context: ContextTypes.DEFAULT_TYPE, *keys) -> None:
    for key in keys:
        context.user_data.pop(key, None)


# ---------------------------------------------------------------
# Bot identity — always read the REAL @username from Telegram
# ---------------------------------------------------------------
_bot_username_cache: str = ""


async def bot_username(context_or_app) -> str:
    """Return the bot's real @username.

    Accepts an Application, a Context or a Bot. The username comes from
    Telegram (the token the bot actually runs with) and is cached.
    Hardcoding a name breaks the moment the token/username changes,
    which silently kills every referral link.
    """
    global _bot_username_cache
    if _bot_username_cache:
        return _bot_username_cache

    bot = getattr(context_or_app, "bot", None) or context_or_app

    # PTB caches the username from getMe() during initialize()
    try:
        name = getattr(bot, "username", None)
        if name:
            _bot_username_cache = str(name).lstrip("@")
            return _bot_username_cache
    except Exception:
        pass

    # Last resort: ask the API directly.
    try:
        from telegram import Bot
        from config import BOT_TOKEN

        async with Bot(token=BOT_TOKEN) as b:
            me = await b.get_me()
        if me and getattr(me, "username", None):
            _bot_username_cache = str(me.username).lstrip("@")
            return _bot_username_cache
    except Exception as exc:  # pragma: no cover - network/offline
        log.warning("could not resolve bot username: %s", exc)

    from config import BOT_NAME
    return BOT_NAME.lstrip("@")


def set_bot_username(name: str) -> None:
    """Store the resolved username (called once at startup)."""
    global _bot_username_cache
    if name:
        _bot_username_cache = str(name).lstrip("@")


def _resolve_bot_username(context=None) -> str:
    """The bot's real @username from every available source.

    startup cache → live context.bot → saved setting → config fallback.
    A cached/wrong name used to produce links like
    https://t.me/AutosStorebot?... while the real bot was
    @AutosStore_bot — every such invite silently missed its referral.
    """
    username = (_bot_username_cache or "").strip().lstrip("@")
    if not username:
        bot = getattr(context, "bot", None) if context is not None else None
        username = (getattr(bot, "username", "") or "").strip().lstrip("@")
    if not username:
        try:
            username = str(db.setting("bot_username") or "").strip().lstrip("@")
        except Exception:
            username = ""
    if not username:
        from config import BOT_NAME
        username = BOT_NAME.strip().lstrip("@")
    if username:
        set_bot_username(username)
    return username


def shop_deep_link(context, payload: str = "") -> str:
    """Build https://t.me/<bot>?start=<payload>.

    Used by CHANNEL posts: an inline callback button in a channel is dead
    for every member (only the posting admin's tap ever reaches the bot),
    so channel copies carry these URL buttons instead — tapping one opens
    the bot directly, optionally landing on a specific screen.

    ``payload`` examples: ``prod_12`` (open product 12), ``ref_AB12CD34``.
    Empty payload just opens the bot. Returns "" when the username cannot
    be resolved, so the caller can drop the buttons rather than ship dead
    links.
    """
    username = _resolve_bot_username(context)
    if not username:
        return ""
    link = f"https://t.me/{username}"
    if payload:
        link += f"?start={payload}"
    return link


