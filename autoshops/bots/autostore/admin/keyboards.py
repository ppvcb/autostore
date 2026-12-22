# -*- coding: utf-8 -*-
"""
=========================================================
  AutoStore Telegram Bot — Keyboards (PREMIUM LOOK)
  Every button carries an official Bot API `style`
  (success=green / primary=blue / danger=red) plus an
  `icon_custom_emoji_id`, exactly like the reference shots.
=========================================================
"""

import os
import random
import re

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from storage import db, dollar_rate, money
from utils import data_size_label

# Set False if Telegram ever rejects the custom-emoji icons —
# the colors (style) keep working regardless.
USE_ICONS = True

# Premium custom-emoji IDs — রঙিন animated icons (emoji catalog থেকে নেওয়া)
ICON = {
    "ok":        "5215492745900077682",   # ✅  approve / success
    "no":        "6237621200579730083",   # ❌  reject / error
    "warn":      "5336944168944047463",   # ⚠️  warning
    "user":      "5352861489541714456",   # 👤  user / profile
    "file":      "5352721946054268944",   # 📁  folder / file
    "rocket":    "5352597830089347330",   # 🚀  boost / fast
    "graph":     "5352877703043258544",   # 📊  stats / chart
    "money":     "5373174941095050893",   # 💸  money flying
    "gear":      "5420155432272438703",   # ⚙️  settings
    "link":      "6239758165852821213",   # 🔗  link
    "trash":     "5422557736330106570",   # 🗑  delete / trash
    "upload":    "5353001161878182134",   # 📤  upload / send
    "world":     "5879585266426973039",   # 🌐  internet / globe (B&W pack)
    "lock":      "5353022963132174959",   # 🔐  locked / secure
    "support":   "5443038326535759644",   # 💬  chat / support
    "num":       "5352862640592949843",   # 🔢  numbers
    "pin":       "5352922460897452503",   # 📍  location / pin
    "star":      "6240272024330048999",   # ✨  sparkle / premium
    "hi":        "5353027129250453493",   # 👋  welcome / hello
    "card":      "6237797199749584348",   # 💳  payment card
    "note":      "5444856076954520455",   # 🧾  receipt / invoice
    "memo":      "5204024191082318452",   # 🗒  note / description
    "cash":      "6235670349124477994",   # 💰  money bag
    "bank":      "5332455502917949981",   # 🏦  bank
    "mega":      "6240298064716765079",   # 📢  broadcast / announce
    "search":    "5463352748751753567",   # 🔍  search
    "key":       "6005570495603282482",   # 🔑  key / VPN
    "back":      "5300846699692984966",   # ↩️  back
    "plus":      "5294403033273225795",   # ➕  add
    "minus":     "5807405618008433289",   # ➖  remove
    # ---- system controls ----
    "cancel":    "5260293700088511294",   # ⛔️  cancel / block
    "edit":      "5395444784611480792",   # ✏️  edit
    "next":      "5348125953090403204",   # ▶️  next page
    "prev":      "5255999157994297240",   # ◀️  prev page
    "home":      "5877506824378257176",   # 🏠  home
    "skip":      "5807527002374151568",   # ⏩  skip
    "unlock":    "5465443379917629504",   # 🔓  unblock
    "lock_closed": "5296369303661067030", # 🔒  lock
    "view":      "5372979683291835136",   # 👁  view
    "save":      "5224421355843239704",   # 💾  save
    # ---- panel section icons ----
    "siren":     "6237732616326354452",   # 🚨  fix problems / alert
    "foldertab": "5235968465612848639",   # 🗂  categories
    "box":       "5924720918826848520",   # 📦  products
    "nazar":     "5429159208438220860",   # 🧿  proxy manager
    # ---- product type icons ----
    "proxy_logo": "5467655876416001139",  # proxy logo
    "vpn_logo":   "5471952986970267163",  # VPN / shield
    "vip_logo":   "5445284980978621387",  # VIP badge
    "cdkey_logo": "5471920873491496910",  # CD Key / game
    # ---- panel action icons ----
    "case":      "5445221832074483553",   # 💼  business
    "people":    "5436368933814809963",   # 👥  users
    "trophy":    "5962891847964562880",   # 🏆  top buyers
    "radio":     "5807888922088311684",   # 🔘  button editor
    "recycle":   "6021772508108167860",   # ♻️  reload DB
    "cross":     "5453977659778302217",   # ✖️  close
    "dollar":    "5409048419211682843",   # 💵  dollar / revenue
    "wrench":    "5988023995125993550",   # 🛠  admin / tools
    # ---- user menu icons (animated, vivid) ----
    "cart":      "5312361253610475399",   # 🛒  buy product
    "clipboard": "6021405408663445899",   # 📋  copy / list
    "clock":     "5877458226823302157",   # 🕒  order history
    "sos":       "5429262837409138106",   # 🆘  support
    # ---- new engaging additions (emoji catalog Section 1, 4, 10) ----
    "fire":      "5424972470023104089",   # 🔥  hot / trending
    # ("crown" is defined once, further down — a second "crown" here was
    #  silently shadowed by it, so it never meant anything.)
    "diamond":   "5445284980978621387",   # 💎  VIP / diamond
    "shield":    "5471952986970267163",   # 🛡  security / protection
    "bell":      "5909201569898827582",   # 🔔  notification (B&W pack)
    "chart_up":  "5449683594425410231",   # 📈  rising / profit
    "chart_dn":  "5447183459602669338",   # 📉  falling / loss
    "wallet":    "5769403330761593044",   # 👛  wallet (B&W pack)
    "globe":     "5879585266426973039",   # 🌐  internet
    "check":     "5825794181183836432",   # ✅  verified (B&W pack)
    "eye":       "5960714428394507968",   # 👁  views / watch (B&W pack)
    "bot_ai":    "5931415565955503486",   # 🤖  AI / bot (B&W pack)
    "mail":      "5967280668885913944",   # ✉️  envelope (B&W pack)
    "target":    "5310278924616356636",   # 🎯  goal / target
    "idea":      "5422439311196834318",   # 💡  tip / idea
    "verified":  "5805532930662996322",   # ✅  verified badge (B&W pack)
    "percent":   "5884064642438795702",   # % percentage discount
    "gift":      "5357293174511800233",   # 🎁  gift / promo code
    "promo":     "5357293174511800233",   # 🎟  promo / voucher
    # ---- missing coverage — added for full premium mode ----
    "gear":      "5420155432272438703",   # ⚙️  settings/gear (already set, alias)
    "reload":    "6021772508108167860",   # ♻️  reload / refresh
    "close_x":   "5453977659778302217",   # ✖️  close / dismiss
    "world_2":   "5879585266426973039",   # 🌍  world / globe
    "crown":     "5388805773781491531",   # 👑  profile / premium
    "edit_pen":  "5395444784611480792",   # ✏️  edit / pencil
    "arrow_r":   "5348125953090403204",   # ▶️  next / forward
    "arrow_l":   "5255999157994297240",   # ◀️  prev / back
    "block_2":   "5260293700088511294",   # ⛔  block / cancel
}

# emoji -> premium id, and id -> emoji.
#
# The owner picks a face in the Button Editor. In Premium the bot must
# show THAT face as the icon, so the lookup runs from the emoji the owner
# chose — not from a fixed per-button id. Keys are normalised (variation
# selector dropped) because "⚙️" and "⚙" are the same picture.
def _norm_face(s: str) -> str:
    return str(s or "").replace("\ufe0f", "").strip()


def _clip_face(s: str, limit: int = 8) -> str:
    """Trim a face to ``limit`` characters WITHOUT breaking it.

    A family emoji is several code points joined by ZWJ; cut in the
    middle it turns into a broken box on the customer's screen. So
    the cut always lands on a whole emoji.
    """
    text = str(s or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # A trailing ZWJ or variation selector means the cut landed
    # inside a sequence - drop it and whatever came before it.
    while cut and cut[-1] in ("\u200d", "\ufe0f"):
        cut = cut[:-1]
    # A ZWJ right before the cut means the last piece was cut in half.
    if "\u200d" in cut:
        cut = cut[:cut.rfind("\u200d")]
    return cut.strip()


FACE_ICON = {
    _norm_face(f): i for i, f in [
        ("5215492745900077682", "\u2705"), ("6237621200579730083", "\u274c"),
        ("5807405618008433289", "\u2796"),
        ("5336944168944047463", "\u26a0\ufe0f"), ("5352861489541714456", "\U0001F464"),
        ("5352721946054268944", "\U0001F4C1"), ("5352597830089347330", "\U0001F680"),
        ("5352877703043258544", "\U0001F4CA"), ("5373174941095050893", "\U0001F4B8"),
        ("5420396762189831222", "\U0001F381"), ("5420155432272438703", "\u2699\ufe0f"),
        ("6239758165852821213", "\U0001F517"), ("5422557736330106570", "\U0001F5D1"),
        ("5353001161878182134", "\U0001F4E4"),
        ("5353022963132174959", "\U0001F510"), ("5443038326535759644", "\U0001F4AC"),
        ("5352862640592949843", "\U0001F522"), ("5352922460897452503", "\U0001F4CD"),
        ("6240272024330048999", "\u2728"), ("5353027129250453493", "\U0001F44B"),
        ("6237797199749584348", "\U0001F4B3"), ("5444856076954520455", "\U0001F9FE"),
        ("5204024191082318452", "\U0001F5D2"),
        ("6235670349124477994", "\U0001F4B0"), ("5332455502917949981", "\U0001F3E6"),
        ("6240298064716765079", "\U0001F4E2"), ("5463352748751753567", "\U0001F50D"),
        ("6005570495603282482", "\U0001F511"), ("5352638632278660622", "\U0001F539"),
        ("5300846699692984966", "\u21A9"),
        ("5294403033273225795", "\u2795"),
        ("6237732616326354452", "\U0001F6A8"), ("5235968465612848639", "\U0001F5C2"),
        ("5924720918826848520", "\U0001F4E6"), ("5429159208438220860", "\U0001F9FF"),
        ("5445221832074483553", "\U0001F4BC"), ("5436368933814809963", "\U0001F465"),
        ("5962891847964562880", "\U0001F3C6"), ("5807888922088311684", "\U0001F518"),
        ("6021772508108167860", "\u267b\ufe0f"), ("5453977659778302217", "\u2716\ufe0f"),
        ("5409048419211682843", "\U0001F4B5"), ("5988023995125993550", "\U0001F6E0"),
        # ---- the system controls (Back, Cancel, Approve, Next…) ------
        ("5260293700088511294", "\u26D4\ufe0f"), ("5395444784611480792", "\u270F\ufe0f"),
        ("5348125953090403204", "\u25B6\ufe0f"), ("5255999157994297240", "\u25C0\ufe0f"),
        ("5877506824378257176", "\U0001F3E0"), ("5807527002374151568", "\u23E9"),
        ("5465443379917629504", "\U0001F513"), ("5296369303661067030", "\U0001F512"),
        # ---- extra: message-body emoji that had no Premium id yet ----
        # 🆔  ID badge  → use 🔢 (number/id icon closest match)
        ("5352862640592949843", "\U0001F194"),
        # 📅  calendar  → use 📆 (calendar icon)
        ("6239902472459000262", "\U0001F4C5"),
        # ⏳  hourglass → use ⏰ (alarm clock)
        ("6239902472459000262", "\u23F3"),
        # 📂  open folder → use 🗂 (card index dividers)
        ("5235968465612848639", "\U0001F4C2"),
        # 🪪  ID card → same as 🆔
        ("5352862640592949843", "\U0001FAA6"),
        ("5372979683291835136", "\U0001F441"), ("5224421355843239704", "\U0001F4BE"),
        ("5312361253610475399", "\U0001F6D2"), ("5877458226823302157", "\U0001F552"),
        ("6021405408663445899", "\U0001F4CB"),
        ("5429262837409138106", "\U0001F198"),
        # ---- gap-fillers: faces Telegram's own animated set does not
        # carry. Every id below was resolved through
        # getCustomEmojiStickers and the picture confirmed by hand.
        ("5355208818017999139", "\U0001F4F1"),   # 📱  phone
        ("5846024087033353251", "\U0001F4F7"),   # 📷  camera
        ("5310278924616356636", "\U0001F3AF"),   # 🎯  target
        ("5422439311196834318", "\U0001F4A1"),   # 💡  idea
        ("5438496463044752972", "\u2b50"),       # ⭐  star
        ("6024065724291488135", "\U0001F9E9"),   # 🧩  puzzle
        # ---- remaining button-system faces (verified closest id) ----
        ("6240272024330048999", "\U0001F31F"),   # 🌟  star (Live status / brand)
        ("6240272024330048999", "\U0001F3AE"),   # 🎮  game controller (category pick)
        ("5444856076954520455", "\U0001F4CC"),   # 📌  pushpin (settings / pin)
        ("5352721946054268944", "\U0001F4DC"),   # 📜  scroll (history / docs)
        ("5355208818017999139", "\U0001F4DE"),   # 📞  telephone (contact / call)
        ("5846024087033353251", "\U0001F4F8"),   # 📸  camera flash (media / upload)
        ("6237846201031464382", "\U0001F534"),   # 🔴  red circle (dead / block)
        ("6237836838002759211", "\U0001F7E2"),   # 🟢  green circle (live / approve)
        # ---- premium-emoji coverage batch: the LAST faces that still had
        # no Premium id anywhere. Block 1 = the owner's OWN channel
        # (@arafatincomezone custom emoji - his brand). Block 2 = the few
        # the channel does not carry, mapped to the closest already-
        # verified id above so the button still draws a real, on-topic
        # picture instead of plain text. Every id resolved through
        # getCustomEmojiStickers.
        # -- owner's channel --
        ("6239902472459000262", "\u23f0"),   # ⏰  alarm (Interval)
        ("5253742260054409879", "\u2709\ufe0f"),   # ✉️  mail
        ("5377336227533969892", "\U0001F4B1"),   # 💱  currency exchange
        ("6239864745466271207", "\U0001F4E3"),   # 📣  megaphone (History)
        ("6152454790828794860", "\U0001F4E5"),   # 📥  inbox / import
        ("5456292668625687926", "\U0001F4E7"),   # 📧  e-mail
        ("5954097490109140119", "\U0001F4E8"),   # 📨  incoming mail (inbox)
        ("5954097490109140119", "\U0001F4EC"),   # 📬  mailbox (same inbox icon)
        ("6269269500323961452", "\U0001F504"),   # 🔄  refresh / generate
        ("6237836838002759211", "\U0001F524"),   # 🔤  input-latin (Simple)
        ("6237846201031464382", "\U0001F6D1"),   # 🛑  stop / cancel
        ("5366595205816398751", "\u26a1"),   # ⚡  high-voltage
        # -- closest verified id (channel lacks these faces) --
        ("5807527002374151568", "\u23ed"),   # ⏭  skip -> fast-forward
        ("6239758165852821213", "\u2601"),    # ☁  cloud -> link (Auto Backup)
        ("6240272024330048999", "\U0001F30C"),   # 🌌  galaxy -> star (Meta Horizon)
        ("5352721946054268944", "\U0001F39A"),   # 🎚  slider -> file (Change Category)
        ("5352721946054268944", "\U0001F4C4"),   # 📄  page -> file (page counter)
        ("5444856076954520455", "\U0001F4DB"),   # 📛  name badge -> note (Bot Name)
        ("6021772508108167860", "\U0001F501"),   # 🔁  loop -> recycle (Retry)
        ("5463352748751753567", "\U0001F50E"),   # 🔎  magnify -> search (Recent Code)
        ("5444856076954520455", "\U0001F5BC"),   # 🖼  frame -> note (Add photo)
        ("5352721946054268944", "\U0001F5C4"),   # 🗄  cabinet -> file (Database)
        ("6237797199749584348", "\U0001F7E3"),   # 🟣  purple dot -> card (Pay bKash)
        ("5336944168944047463", "\U0001F9E8"),   # 🧨  dynamite -> warn (Full DB Clear)
        ("6240272024330048999", "\U0001F9EA"),   # 🧪  test tube -> star (Test icons)
        ("5422557736330106570", "\U0001F9F9"),   # 🧹  broom -> trash (Clear All)
        ("5373174941095050893", "\U0001F497"),   # 💗  heart-money -> money
        # ---- new additions from emoji-catalog (Section 1, 4, 10) ----
        ("5424972470023104089", "\U0001F525"),   # 🔥  fire (hot / trending)
        ("5909201569898827582", "\U0001F514"),   # 🔔  bell (notification)
        ("5449683594425410231", "\U0001F4C8"),   # 📈  chart up
        ("5447183459602669338", "\U0001F4C9"),   # 📉  chart down
        ("5769403330761593044", "\U0001F45B"),   # 👛  wallet
        ("5879585266426973039", "\U0001F310"),   # 🌐  globe
        ("5825794181183836432", "\U00002705"),   # ✅  check mark (B&W)
        ("5960714428394507968", "\U0001F441"),   # 👁  eye (views)
        ("5931415565955503486", "\U0001F916"),   # 🤖  bot AI
        ("5967280668885913944", "\u2709\ufe0f"), # ✉️  envelope/mail
        ("5805532930662996322", "\u2705"),       # ✅  verified badge
        ("5884064642438795702", "\U0001F4B9"),   # 💹  rising chart (percent)
        ("5886505193180239900", "\U0001F510"),   # 🔐  fingerprint lock (OTP)
        ("5467655876416001139", "\U0001F9FF"),   # 🧿  proxy logo nazar
        ("5471952986970267163", "\U0001F6E1"),   # 🛡  shield (VPN)
        ("5445284980978621387", "\U0001F48E"),   # 💎  diamond (VIP)
        ("5471920873491496910", "\U0001F3AE"),   # 🎮  game (CD key)
    ]
}

# id -> face, so a button can tell whether its face is already on screen
# FIRST face wins: several button faces may share one verified id (📄,
# 🎚 and 🗄 all ride the file id) — the id still draws its own picture
# (📁), and that is the face the double-display check compares against.
FACE_BY_ID = {}
for _f, _i in FACE_ICON.items():
    FACE_BY_ID.setdefault(_i, _f)

# Telegram's OWN animated emoji set — read straight from Telegram with
# getStickerSet(name="AnimatedEmoji"): a complete emoji -> custom-emoji
# id table covering every standard emoji. The curated FACE_ICON above
# holds the pictures the bot ships with; this table is the net that
# catches EVERY other face — an owner can pick any emoji at all in the
# Button Editor and it still becomes a real Premium icon instead of
# silently falling back to plain text (which is how the whole bot used
# to look "simple" again after one unusual face was chosen).
ANIMATED_EMOJI = {
    _norm_face(f): i for f, i in [
        ("\u261d", "5172552925595042458"), ("\u2620", "5172557504030179798"), ("\u2639", "5172621846935241747"),
        ("\u263a", "5167923779778642446"), ("\u270a", "5172793521073029880"), ("\u270b", "5175022643459392300"),
        ("\u270c", "5172869919951290999"), ("\u270d", "5172506385329422865"), ("\u2764", "5177198396582139469"),
        ("\U0001f332", "5175171154838553415"), ("\U0001f333", "5175133526630072886"), ("\U0001f335", "5174699898141934879"),
        ("\U0001f346", "5170150664487043960"), ("\U0001f351", "5170656491375428374"), ("\U0001f383", "5170177946119307928"),
        ("\U0001f384", "5170591912247165485"), ("\U0001f385", "5174966456697225842"), ("\U0001f389", "5170162552956519052"),
        ("\U0001f423", "5175034257050960554"), ("\U0001f425", "5177287542923330412"), ("\U0001f433", "5174963905486652112"),
        ("\U0001f435", "5170420929599111674"), ("\U0001f442", "5172726794461119220"), ("\U0001f443", "5172463869448159835"),
        ("\U0001f446", "5172475985550902005"), ("\U0001f447", "5172653165836763657"), ("\U0001f448", "5172620824733024749"),
        ("\U0001f449", "5172769263097741912"), ("\U0001f44a", "5172915060057571924"), ("\U0001f44b", "5170203290721321766"),
        ("\U0001f44c", "5172415143044186737"), ("\U0001f44d", "5172639207193051720"), ("\U0001f44e", "5177012712261026458"),
        ("\U0001f44f", "5170666034792759926"), ("\U0001f450", "5175008856614372029"), ("\U0001f45b", "5170194808160912299"),
        ("\U0001f468\u200d\u2695", "5170461701723652672"), ("\U0001f468\u200d\U0001f3eb", "5150018726841549601"), ("\U0001f468\u200d\U0001f4bb", "5177240422837125906"),
        ("\U0001f469\u200d\u2695", "5170537172888977838"), ("\U0001f469\u200d\u2764\u200d\U0001f468", "5170560623410414124"), ("\U0001f469\u200d\U0001f4bb", "5174880943898362655"),
        ("\U0001f46e\u200d\u2640", "5177265655769989912"), ("\U0001f47b", "5174876047635644901"), ("\U0001f47f", "5170417085603382003"),
        ("\U0001f480", "5176951831099605893"), ("\U0001f483", "5174944578133820006"), ("\U0001f48b", "5168018286239024172"),
        ("\U0001f494", "5170614267551941287"), ("\U0001f499", "5170503985676681662"), ("\U0001f49a", "5170527174205112808"),
        ("\U0001f49b", "5167978862734213825"), ("\U0001f49c", "5170311012796072606"), ("\U0001f4a9", "5172492765988127557"),
        ("\U0001f4aa", "5170288395498291855"), ("\U0001f525", "5170202955713872686"), ("\U0001f54a", "5174659134607328175"),
        ("\U0001f577", "5170193060109223066"), ("\U0001f578", "5170258919137739341"), ("\U0001f57a", "5174739145553085360"),
        ("\U0001f590", "5175007078497911282"), ("\U0001f595", "5172920557615711016"), ("\U0001f596", "5172928232722268794"),
        ("\U0001f5a4", "5170263261349675778"), ("\U0001f600", "5170606072754340445"), ("\U0001f601", "5170458695246545762"),
        ("\U0001f602", "5170244028486124162"), ("\U0001f603", "5168146735825945373"), ("\U0001f604", "5168047964463039562"),
        ("\U0001f605", "5170207413889925833"), ("\U0001f606", "5170390413856473587"), ("\U0001f607", "5170209024502661712"),
        ("\U0001f608", "5170215917925171776"), ("\U0001f609", "5170500833170686755"), ("\U0001f60a", "5170541265992811339"),
        ("\U0001f60b", "5170668586003333746"), ("\U0001f60c", "5170654876467725100"), ("\U0001f60d", "5168036780368200452"),
        ("\U0001f60e", "5168326806624797307"), ("\U0001f60f", "5170408663172514566"), ("\U0001f610", "5170615079300760021"),
        ("\U0001f611", "5172729289837118256"), ("\U0001f612", "5170680852429931366"), ("\U0001f613", "5172778600356643464"),
        ("\U0001f614", "5168219024420504223"), ("\U0001f615", "5170462573602013949"), ("\U0001f616", "5172567167706595950"),
        ("\U0001f617", "5172618617119834956"), ("\U0001f618", "5170590271569658565"), ("\U0001f619", "5172893997537952393"),
        ("\U0001f61a", "5172920866853356174"), ("\U0001f61b", "5170235180853494616"), ("\U0001f61c", "5170210514856313473"),
        ("\U0001f61d", "5167978501956960876"), ("\U0001f61e", "5170608512295764608"), ("\U0001f61f", "5170454151171146257"),
        ("\U0001f621", "5172705478538429169"), ("\U0001f622", "5172884982401598073"), ("\U0001f626", "5170538560163414844"),
        ("\U0001f627", "5175034385899979339"), ("\U0001f628", "5170488425010168590"), ("\U0001f629", "5172632313770541759"),
        ("\U0001f62a", "5172418089391753722"), ("\U0001f62b", "5172652757814870677"), ("\U0001f62c", "5172803236289053353"),
        ("\U0001f62d", "5170310806637642499"), ("\U0001f62e", "5177191211101848268"), ("\U0001f62f", "5168149080878089014"),
        ("\U0001f630", "5172614249138094601"), ("\U0001f631", "5168125810745279194"), ("\U0001f632", "5170288889419530952"),
        ("\U0001f633", "5172623783965491708"), ("\U0001f634", "5176930085680185916"), ("\U0001f636", "5174715067966424124"),
        ("\U0001f637", "5170484267481826043"), ("\U0001f638", "5170636296439202753"), ("\U0001f639", "5170602177219002963"),
        ("\U0001f63a", "5170383705117557341"), ("\U0001f63b", "5170534054742721040"), ("\U0001f63c", "5170642700235440624"),
        ("\U0001f63d", "5170174965412004837"), ("\U0001f63e", "5167918797616579137"), ("\U0001f63f", "5172614884793254487"),
        ("\U0001f640", "5168095174743557002"), ("\U0001f641", "5172917297735533194"), ("\U0001f642", "5170423021248184934"),
        ("\U0001f643", "5168373913826099961"), ("\U0001f648", "5175154683638973050"), ("\U0001f64a", "5170197144623121048"),
        ("\U0001f64c", "5174768316970959482"), ("\U0001f64f", "5172467013364220537"), ("\U0001f90c", "5172416693527381084"),
        ("\U0001f90d", "5168255956844282419"), ("\U0001f90e", "5170529630926406359"), ("\U0001f90f", "5172832759894245911"),
        ("\U0001f910", "5174666238483235441"), ("\U0001f911", "5172639606625010326"), ("\U0001f912", "5170390830468301304"),
        ("\U0001f913", "5172558423153181183"), ("\U0001f914", "5170151231422726790"), ("\U0001f915", "5170363501591397042"),
        ("\U0001f916", "5172522439917175584"), ("\U0001f917", "5170261607787266695"), ("\U0001f918", "5172644490002825817"),
        ("\U0001f919", "5174778586237764093"), ("\U0001f91a", "5172462924555354764"), ("\U0001f91b", "5172434255648653892"),
        ("\U0001f91c", "5174961783772807765"), ("\U0001f91d", "5172412845236683692"), ("\U0001f91e", "5172540629103673776"),
        ("\U0001f91f", "5172617436003828372"), ("\U0001f920", "5172529414944063974"), ("\U0001f921", "5172434380202705890"),
        ("\U0001f922", "5170624584063386326"), ("\U0001f923", "5170541493626077825"), ("\U0001f924", "5172673068715213431"),
        ("\U0001f925", "5172648862279533203"), ("\U0001f927", "5168105113297879810"), ("\U0001f929", "5172506368149553836"),
        ("\U0001f92a", "5170298565980849723"), ("\U0001f92b", "5172659750021628555"), ("\U0001f92c", "5170607378424398392"),
        ("\U0001f92e", "5168097004399624844"), ("\U0001f92f", "5170462668091294286"), ("\U0001f932", "5172759358903157807"),
        ("\U0001f936", "5174662725199987187"), ("\U0001f937\u200d\u2640", "5170522234992722526"), ("\U0001f937\u200d\u2642", "5170222145627751076"),
        ("\U0001f970", "5170212941512837033"), ("\U0001f971", "5170583296542769888"), ("\U0001f972", "5167895639152919495"),
        ("\U0001f973", "5172632361015182081"), ("\U0001f974", "5170370433668613057"), ("\U0001f975", "5170473323905155805"),
        ("\U0001f976", "5170418472877818484"), ("\U0001f978", "5172451104805356106"), ("\U0001f97a", "5168422700359615159"),
        ("\U0001f987", "5170390804698497580"), ("\U0001f989", "5174906885500830371"), ("\U0001f9b5", "5172818006681584289"),
        ("\U0001f9b6", "5174879174371837069"), ("\U0001f9bb", "5174781597009838736"), ("\U0001f9be", "5172564242833867558"),
        ("\U0001f9bf", "5172909803017601507"), ("\U0001f9d0", "5170311133055156754"), ("\U0001f9d1\u200d\U0001f384", "5177398670907147019"),
        ("\U0001f9d1\u200d\U0001f4bb", "5177440211830833975"), ("\U0001f9db", "5170571476792771232"), ("\U0001f9db\u200d\u2640", "5170209565668540916"),
        ("\U0001f9db\u200d\u2642", "5170298432836862578"), ("\U0001f9df", "5170373753678332724"), ("\U0001f9df\u200d\u2640", "5170252592650912706"),
        ("\U0001f9df\u200d\u2642", "5170455989417148968"), ("\U0001f9e1", "5170174514440438333"), ("\U0001fae2", "5172621864115110443"),
    ]
}

# The full Premium face table: the curated picture wins for the faces
# the bot ships with, Telegram's animated set covers everything else.
PREMIUM_FACE = {**ANIMATED_EMOJI, **FACE_ICON}

# Premium faces from the owner-supplied catalog (premium_faces.json,
# built from 📥 emoji-catalog.md, 7095 curated Premium ids). The curated
# ids above win wherever the two agree; the catalog fills in every face
# the bot still uses. Wrapped in try/except — a missing/corrupt file
# must never stop the bot from booting.
try:
    import json as _json, os as _os
    from utils import premium_path as _premium_path
    _cat_path = _premium_path("premium_faces.json")
    with open(_cat_path, encoding="utf-8") as _fh:
        for _k, _v in _json.load(_fh).items():
            _face = str(_k).replace("\ufe0f", "").strip()
            _eid = str((_v or {}).get("id") or "").strip()
            if _face and _eid and _face not in PREMIUM_FACE:
                PREMIUM_FACE[_face] = _eid
except Exception:
    pass

# id -> face, covering EVERY Premium id the bot knows (curated + catalog).
# Used by the double-display check and by the web preview's icon_face label.
for _f, _i in PREMIUM_FACE.items():
    FACE_BY_ID.setdefault(_i, _f)

# Every id above was checked against Telegram itself (getCustomEmojiStickers):
# an id that does not resolve, or that resolves to a DIFFERENT face than the
# button needs, shows the wrong picture on a Premium client. The four ids
# that used to be wrong were:
#   bank   -> showed the flying-money face (the bKash one) instead of 🏦
#   note   -> showed a pencil instead of the 🧾 receipt
#   key    -> showed a shield instead of 🔑
#   phone  -> showed a green APPLE instead of a support bubble

# Shorthand: G=success(green) / B=primary(blue) / R=danger(red)
G, B, R = "success", "primary", "danger"

# The ONLY styles the Bot API accepts on a button.
# Anything else (a typo, an old colour name like "warning"/"orange") makes
# Telegram reject the ENTIRE message:
#   "Can't parse inlinekeyboardbutton: invalid button style specified"
# …and the customer gets silence instead of the screen. Every style is
# therefore validated here, at the one place a button is built.
VALID_STYLES = ("danger", "success", "primary")

# Old/foreign colour names -> the closest valid one.
STYLE_ALIASES = {
    "warning": "primary", "orange": "primary", "yellow": "success",
    "green": "success", "blue": "primary", "red": "danger",
    "pink": "danger", "purple": "primary",
}


def safe_style(style):
    """A style Telegram will accept, or None when there is none."""
    s = str(style or "").strip().lower()
    if not s:
        return None
    if s in VALID_STYLES:
        return s
    return STYLE_ALIASES.get(s)

# The one label used by every INLINE cancel button.
#
# It deliberately does NOT live on the persistent reply keyboard: that menu
# must stay exactly as it was, because it is the navigation bar, not an
# action bar. Cancel belongs on the screens where the bot is actually
# waiting for the user to type something.
CANCEL_TEXT = "⛔️ Cancel"


def cb(prefix: str, key) -> str:
    """Build a callback_data string that always fits Telegram's 64-byte cap.

    Category ids and payment-method keys are admin-supplied free text.
    If one of them ever exceeds the limit, Telegram rejects the ENTIRE
    InlineKeyboardMarkup (BUTTON_DATA_INVALID) — which used to take the
    customer-facing Buy screen down with no way to recover. Clipping here
    means a bad key can only lose its own button, never the whole screen.
    """
    raw = f"{prefix}{key}"
    encoded = raw.encode("utf-8")[:63]
    # never cut a multi-byte character in half
    while encoded:
        try:
            return encoded.decode("utf-8")
        except UnicodeDecodeError:
            encoded = encoded[:-1]
    return prefix


# A leading emoji in the button TEXT plus Telegram's premium custom-emoji
# icon makes the SAME face show twice (the icon sits next to the text).
# When the premium icon is used, the plain emoji is dropped from the text.
#
# The run repeats so a face made of SEVERAL pieces is removed completely:
#   "🟢 🎮 Game Topup"  ->  "Game Topup"   (status dot + category face)
#   "1️⃣ Product"        ->  "Product"      (digit keycaps)
# Digits only count as a face when they are a keycap — never the leading
# digit of a price or a quantity ("1000 followers" is left alone).
# U+2300-U+23FF is in because ⏰ ⌚ ⏳ live there.
_LEADING_FACE = re.compile(
    r"^(?:(?:[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF"
    r"\u2190-\u21FF\u25B6\u25C0\u25FB-\u25FE\uFE0F\u200D\u20E3\u00AE\u00A9]"
    r"|[\d*#]\uFE0F?\u20E3)+\s*)+"
)

# Every face the owner can pick comes from the Premium catalog (7,095
# emojis). Some of them are NOT in the Unicode blocks the regex above
# covers — "#", "%", "…", "‼", "Ⓜ", the flag tag sequences and a few
# more. When such a face stayed in the button text, TELEGRAM ignored the
# animated icon and drew the plain character instead: that button looked
# flat while every other one looked animated.
#
# So the strip is done by GRAPHEME against the catalog's own face table —
# the exact set the owner can choose from — with the Unicode regex as the
# fallback for anything else.
_FACE_TABLE = None


def _face_table() -> set:
    """Every face the owner can pick (the catalog's fallback column)."""
    global _FACE_TABLE
    if _FACE_TABLE is None:
        faces = set()
        try:
            import json as _json
            from utils import premium_path as _premium_path
            path = _premium_path("premium_catalog.json")
            with open(path, encoding="utf-8") as _fh:
                for _sec in _json.load(_fh).get("sections", []):
                    for _it in _sec.get("items", []):
                        _fb = str(_it.get("fallback") or "").strip()
                        if _fb:
                            faces.add(_fb)
                            faces.add(_fb.replace("\ufe0f", ""))
        except Exception:
            faces = set()
        _FACE_TABLE = faces
    return _FACE_TABLE


# A code point that can be part of an emoji: the pictographic blocks, the
# dingbats, the flags, the modifiers and the joiners.
_EMOJI_CHARS = (
    "\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF"   # pictographs, flags
    "\u2600-\u27BF\u2B00-\u2BFF"                     # dingbats, arrows
    "\u2190-\u21FF\u2300-\u23FF\u25A0-\u25FF"        # misc symbols
    "\uFE00-\uFE0F"                                     # variation selectors
    "\u200D"                                             # ZWJ
    "\u20E3"                                             # keycap
    "\uE0020-\uE007F"                                   # tag sequences (flags)
    "\u20E3\u00AE\u00A9"
)


def _strip_generic_face(text: str) -> str:
    """Remove ANY leading emoji grapheme — the fallback for a face the
    catalog never had (the owner typed it by hand).

    A whole grapheme is removed: base + variation selectors, a ZWJ
    sequence ("👨‍👩‍👧") or a tag sequence ("🏴󠁧󠁢󠁥󠁮󠁧󠁿").
    """
    s = str(text or "")
    if not s:
        return s
    n = 0
    while n < len(s) and s[n] in _EMOJI_CHARS:
        n += 1
        # a ZWJ joins the NEXT base into the same grapheme
        while (n < len(s) and s[n] == "\u200D"
               and n + 1 < len(s) and s[n + 1] in _EMOJI_CHARS):
            n += 1
            while n < len(s) and s[n] in _EMOJI_CHARS:
                n += 1
    if not n:
        return s
    return s[n:].lstrip()


def _strip_one_face(text: str) -> str:
    """Remove ONE leading emoji (a whole grapheme) and the space after."""
    s = str(text or "")
    if not s:
        return s
    faces = _face_table()
    # 1. the catalog's own faces, longest first (a ZWJ family emoji is
    #    several code points and must be removed as a whole)
    for face in sorted(faces, key=len, reverse=True):
        if s.startswith(face):
            return s[len(face):].lstrip()
        if s.startswith(face + "\ufe0f"):
            return s[len(face) + 1:].lstrip()
    # 2. any other emoji the owner typed by hand
    stripped = _strip_generic_face(s)
    if stripped != s:
        return stripped
    # 3. the Unicode fallback for the rest
    stripped = _LEADING_FACE.sub("", s)
    if stripped != s:
        return stripped.lstrip()
    return s


def _without_leading_face(text) -> str:
    """The button text without its leading emoji (the icon carries it).

    Telegram draws the PLAIN character when the text still starts with
    an emoji, and ignores the animated icon — so the face must go.
    """
    s = str(text or "")
    # A leading face run ("🔥🔥 Label") is removed entirely.
    while True:
        nxt = _strip_one_face(s)
        if nxt == s:
            break
        s = nxt
    return s


def _icon_if_face_is_hidden(icon: str, text) -> str:
    """``icon`` only when the text does NOT already show that same face.

    Two cases would otherwise put the picture on screen twice:
      * a symbol-only button ("▶️") — stripping would leave no label at
        all, so the emoji stays and the icon is dropped;
      * a decorative divider ("━━━ 🗂 Categories ━━━") — the face sits in
        the MIDDLE of the text, where no strip applies, and an icon of
        the same picture next to it would show it twice.

    Returns "" when the icon must be skipped, else the icon unchanged.
    """
    rest = _without_leading_face(text)
    if not str(rest).strip():
        return ""                                  # label would vanish
    face = FACE_BY_ID.get(icon)
    if face and _norm_face(face) in _norm_face(rest):
        return ""                                  # face already visible
    return icon


def face_mode() -> str:
    """The bot is Premium-only now — the Simple/Premium switch is gone.

    The owner asked for one look and one look only: Telegram's animated
    Premium icon on every button a Premium owner may carry one. Every
    caller that used to branch on this now always sees "premium"; the
    "simple" value of the old "button_face_mode" setting is ignored.
    """
    return "premium"


def _own_icon(key, fallback=""):
    """The owner's EXACT Premium id for this button, else ``fallback``.

    Set by the Button Editor's picker and by "Next Emoji". Only a real
    Telegram custom-emoji id (15–25 digits) is accepted — a hand-edited
    database.json must never push garbage onto a customer's screen.
    """
    if key:
        own = db.settings.get("button_icons")
        if isinstance(own, dict):
            value = str(own.get(key) or "").strip()
            if value.isdigit() and 15 <= len(value) <= 25:
                return value
    return fallback


_CATALOG_FACE_ID = None     # {face: id} of ALL catalog emojis, built lazily
_CATALOG_FACE_BY_ID = None  # {id: face} of ALL catalog emojis, built lazily


def premium_face_for_id(eid: str) -> str:
    """The face (emoji) a catalog id draws — "" when it is not in the
    catalog.

    The Button Editor writes BOTH halves of a pick: the face the
    customer reads and the exact Premium picture the button draws. They
    must always be the same emoji, so the id is looked up in the catalog
    instead of being remembered separately.
    """
    eid = str(eid or "").strip()
    if not eid.isdigit():
        return ""
    global _CATALOG_FACE_BY_ID
    if _CATALOG_FACE_BY_ID is None:
        table = {}
        for sec in _catalog_data().get("sections", []) or []:
            for it in (sec.get("items") or []):
                i = str(it.get("id") or "").strip()
                f = str(it.get("fallback") or "").strip()
                if i and f and i not in table:
                    table[i] = f
        _CATALOG_FACE_BY_ID = table
    return _CATALOG_FACE_BY_ID.get(eid, "")


def _catalog_face_id(face):
    """The Premium id of ANY of the 7,095 catalog faces ("" = none).

    PREMIUM_FACE only knows the ~1,152 curated faces; the picker offers
    the whole catalog, so a face picked from any of the 68 sections must
    still resolve to its animated picture. The table is built once, lazily
    from premium_catalog.json, and dropped by reload_premium() alongside
    the catalog itself.
    """
    global _CATALOG_FACE_ID
    face = _norm_face(str(face or ""))
    if not face:
        return ""
    if _CATALOG_FACE_ID is None:
        table = {}
        for sec in _catalog_data().get("sections", []) or []:
            for it in (sec.get("items") or []):
                fb = _norm_face(str(it.get("fallback") or ""))
                eid = str(it.get("id") or "").strip()
                if fb and eid.isdigit() and fb not in table:
                    table[fb] = eid
        _CATALOG_FACE_ID = table
    return _CATALOG_FACE_ID.get(face, "")


def _face_for(key, icon, force=False):
    """(icon id) the button should carry. Always Premium.

    ``force`` is used where the picture is the ONLY way to show the
    brand: a Premium logo id (what the owner pasted into the Emoji/Logo
    box) can never be printed as text, so the button MUST carry it.

    The bot is Premium-only: every button with a known face rides its
    animated Premium icon (the owner's own pick in ``button_icons``
    wins, else the shipped face id).
    """
    if not force and face_mode() != "premium":
        # Belt-and-braces: face_mode() always returns "premium" now,
        # so this path is unreachable; kept for clarity.
        return ""
    if key:
        own = db.settings.get("button_icons")
        if isinstance(own, dict):
            value = str(own.get(key) or "").strip()
            if value:
                return value
        # The face the owner picked in the Button Editor drives the icon:
        # change the emoji, the Premium picture changes with it. PREMIUM_FACE
        # holds EVERY emoji Telegram can draw as a Premium picture (the
        # curated table above + Telegram's own animated set), so a face the
        # owner typed can never lose its icon.
        hit = PREMIUM_FACE.get(_norm_face(button_emoji(key)))
        if not hit:
            # Not in the curated table — the full catalog (7,095 faces)
            # still knows it, so a face picked from ANY section keeps its
            # animated picture instead of falling back to the shipped one.
            hit = _catalog_face_id(button_emoji(key))
        if hit:
            return hit
        # No picture for this face? The button's own shipped icon is a
        # Premium icon too and always matches it. Dropping it here is what
        # used to turn an entire bot back into plain \"simple\" buttons the
        # moment an unusual emoji was chosen — that is never worth it.
        return icon or ""
    return icon


def _system_key(text: str):
    """Which registered system button is this text? (None = not one).

    The shipped face + name identify the control ("↩ Back", "✅ Approve
    100 USDT", "⛔️ Block"); a symbol-only button ("▶️") is recognised by
    its face alone. The owner's own face and name then replace both.
    """
    t = str(text or "").strip()
    if not t:
        return None
    for key, (face, name) in _SYS_ORIG.items():
        if not t.startswith(face):
            continue
        rest = t[len(face):].strip()
        if not name:
            if not rest:          # a symbol-only button (the page arrows)
                return key
            continue
        if rest.lower().startswith(name.lower()):
            return key
    return None


def _restyle_system(text: str, key: str) -> str:
    """The system button with the owner's face and name in it.

    When the owner has NOT touched the button, the code's own text stays
    exactly as it is — a force-join entry, for example, carries its own
    name and link and must not be rewritten by the shared control.
    """
    face0, name0 = _SYS_ORIG[key]
    new_face = button_emoji(key)
    new_name = button_label(key, name0)
    if new_face == face0 and new_name == name0:
        return text
    rest = text[len(face0):].strip()
    if name0 and rest.lower().startswith(name0.lower()):
        rest = rest[len(name0):].strip()
    parts = [new_face, new_name] + ([rest] if rest else [])
    return " ".join(p for p in parts if p).strip()


def _catalog_face_matches(text):
    """[(start, end, face)] — catalog faces found inside ``text``.

    Longest faces win; a match inside an existing HTML tag is never
    returned (matches are pure-face substrings of visible text).
    """
    text = str(text or "")
    try:
        from utils import _premium_catalog, _cat_tokens
    except Exception:
        return []
    cat = _premium_catalog()
    if not cat:
        return []
    tokens = sorted({t for t in _cat_tokens()}, key=len, reverse=True)
    matches = []
    i, n = 0, len(text)
    while i < n:
        for u in tokens:
            if text.startswith(u, i):
                matches.append((i, i + len(u), u))
                i += len(u)
                break
        else:
            i += 1
    return matches


def _promote_faces_to_button(text, icon):
    """One icon per button: strip catalog faces, keep one as the icon.

    Returns (new_text, icon). If stripping would empty the label, the
    faces stay in place (the button keeps its readable face).
    """
    text = str(text or "")
    m = _catalog_face_matches(text)
    if not m:
        return text, icon
    if not icon:
        try:
            from utils import _premium_catalog
            icon = _premium_catalog().get(m[0][2].replace("\ufe0f", "").strip())
        except Exception:
            pass
    pieces, last = [], 0
    for a, b, _face in m:
        pieces.append(text[last:a])
        last = b
    pieces.append(text[last:])
    new = "".join(pieces)
    import re as _re
    new = _re.sub(r"\s{2,}", " ", new).strip()
    if not new:
        # A face-only button keeps its face — an empty label is refused
        # by Telegram. The icon still goes on.
        return text, icon
    return new, icon


def _decorate(text, style, icon, key, premium=False):
    """(text, api_kwargs) — THE single place a button's face is decided.

    Shared by ib() (inline), kb() (reply keyboard) and button_preview()
    (the web editor), so the preview can never drift from what the bot
    actually sends.

    ``premium=True`` forces the picture onto the button even if the face
    is otherwise hidden — used where the picture is the only way to show
    the brand (a Premium logo id).
    """
    extra = {}
    style = safe_style(style)
    if style:
        extra["style"] = style
    if not key:
        # A system control (Back, Cancel, Approve…) wears the owner's own
        # face and name — the very same on every screen of the bot.
        sys_key = _system_key(text)
        if sys_key:
            key = sys_key
            text = _restyle_system(text, sys_key)
    icon = _face_for(key, icon, force=premium)
    if icon and USE_ICONS:
        icon = _icon_if_face_is_hidden(icon, text)
        if icon:
            text = _without_leading_face(text)
    # Every OTHER button (admin panel, system controls — anything not
    # on the user's persistent menu) gets its faces promoted to the
    # one icon slot Telegram allows, exactly like the menu does.
    if not (key and str(key).startswith("m_")):
        text, promoted = _promote_faces_to_button(text, icon)
        if promoted:
            icon = promoted
    if icon and USE_ICONS:
        extra["icon_custom_emoji_id"] = icon
    return text, extra


def ib(text, style=None, icon=None, key=None, premium=False, **kwargs):
    """Inline button with color + premium icon.

    ``key`` is the Button-Editor key of this button. Premium mode (the
    only mode left — the Simple/Premium switch is gone) means: the
    custom-emoji icon carries the face and the plain emoji is dropped
    from the text (Telegram would otherwise show the same emoji twice).

    ``premium=True`` forces the icon onto the button in any case — the
    payment buttons use it so the brand logo is never lost.

    A button whose text is nothing BUT the face (the ▶️ page arrow) is
    never stripped to an empty string: Telegram needs a label, so that
    one keeps its emoji and drops the icon instead.
    """
    text, extra = _decorate(text, style, icon, key, premium)
    if extra:
        kwargs["api_kwargs"] = extra
    return InlineKeyboardButton(text, **kwargs)


def kb(text, style=None, icon=None, key=None, premium=True, **kwargs):
    """Reply-keyboard button with color + Telegram Premium animated icon.

    When the bot owner has Telegram Premium, icon_custom_emoji_id produces
    the vibrant animated custom-emoji look inside the button.

    ``web_app`` kwarg is passed directly to KeyboardButton (not into
    api_kwargs) so the Web Store button opens the Mini App on tap.
    """
    text, extra = _decorate(text, style, icon, key, premium=premium)
    # web_app must go directly to KeyboardButton, not into api_kwargs.
    # Separating it out here is the only thing needed to make the Reply
    # Keyboard "Web Store" button a direct Mini-App launcher.
    web_app = kwargs.pop("web_app", None)
    if extra:
        kwargs["api_kwargs"] = extra
    if web_app is not None:
        return KeyboardButton(text, web_app=web_app, **kwargs)
    return KeyboardButton(text, **kwargs)


def menu_label(text: str) -> str:
    """A menu button's text WITHOUT its leading emoji.

    # Every menu face is owner-editable (Button Editor), so a tapped button
    can start with any emoji at all. Routing therefore matches on the
    LABEL — the word part — so changing the face can never break a
    button, and an old keyboard (with the shipped emoji) keeps working.

    Only LETTERS start the label, so a digit keycap (1️⃣) is treated as
    part of the face and stripped too.
    """
    s = str(text or "").strip()
    i = 0
    while i < len(s) and not s[i].isalpha():
        i += 1
    return s[i:].strip()


# Which screen each USER-menu button opens. The NAME is editable, so the
# routing follows the CURRENT name first and the shipped name second.
MENU_ACTIONS = {
    "m_store": "menu:store",
    "m_buy": "menu:buy",
    "m_business": "menu:business",
    "m_profile": "menu:profile",
    "m_deposit": "menu:deposit",
    "m_history": "menu:orders",
    "m_refer": "menu:refer",
    "m_proxy": "proxy:open",  # Proxy Checker menu / inline panel
    "m_country": "country:change",  # Proxy Country Change menu
    "m_support": "menu:support",
    "m_admin": "menu:admin",
}

# The shipped names + the aliases old keyboards still carry.
LEGACY_MENU_ROUTES = {
    "Web Store": "menu:store",
    "Mini App": "menu:store",
    "Web Store (Mini App)": "menu:store",
    "Store": "menu:store",
    "Buy Product": "menu:buy",
    "Business": "menu:business",
    "Profile": "menu:profile",
    "Deposit": "menu:deposit",
    "History": "menu:orders",
    "Order History": "menu:orders",
    "Refer & Earn": "menu:refer",
    "Referral": "menu:refer",
    "Invite": "menu:refer",
    "Invite & Earn": "menu:refer",
    "Proxy Checker": "proxy:open",   # Proxy Checker button
    "Change Country": "country:change",  # Change Country button
    "Proxy Country": "country:change",
    "Support": "menu:support",
    "Admin Panel": "menu:admin",
    "মেনু": "menu:main",       # Telegram's built-in keyboard label
}


def menu_action(text: str):
    """Which menu screen a tapped button opens (None = not a menu button).

    The face AND the name are owner-editable, so the tapped text can
    start with any emoji and carry any wording. The CURRENT name decides,
    with the shipped names and the old aliases as the safety net.
    """
    raw = str(text or "").strip()
    label = menu_label(raw)
    for key, action in MENU_ACTIONS.items():
        if label and label == button_label(key):
            return action
    if label in LEGACY_MENU_ROUTES:
        return LEGACY_MENU_ROUTES[label]
    for lbl, action in LEGACY_MENU_ROUTES.items():
        if raw.endswith(lbl):
            return action
    return None


# ---------------------------------------------------------------
#  PERSISTENT REPLY KEYBOARD (the customer menu)
# ---------------------------------------------------------------
# The USER menu is identical to the reference screenshots -
# only one extra button (Admin Panel) is added, and only for admins.
# Each entry is (emoji key, shipped name, colour, icon): the EMOJI and
# the NAME are owner-editable (🔘 বাটন এডিটিং), the routing follows both.
MAIN_MENU = [
    [("m_store", "Web Store", G, ICON["world"]),
     ("m_buy", "Buy Product", B, ICON["wallet"])],
    [("m_business", "Business", B, ICON["case"])],
    [("m_profile", "Profile", B, ICON["user"]),
     ("m_deposit", "Deposit", G, ICON["cash"])],
    [("m_history", "History", B, ICON["clock"]),
     ("m_refer", "Refer & Earn", G, ICON["gift"])],
    [("m_proxy", "Proxy Checker", G, ICON["key"]),
     ("m_country", "Change Country", B, ICON["world"])],
    [("m_support", "Support", R, ICON["sos"])],
]
ADMIN_MENU_BUTTON = ("m_admin", "Admin Panel", R, ICON["gear"])


def resolve_store_url() -> str:
    """The ONE place a store/Mini-App link is resolved.

    ``/store`` used to read ``store_url → app_url`` while the main menu
    read ``store_url → web_store_url → STORE_URL``. Two different chains
    meant the /store command and the "Web Store" button could point at
    different places — or one of them claimed "not configured" while the
    other opened fine. Everyone now asks this helper.
    """
    import os as _os
    for key in ("store_url", "web_store_url", "app_url"):
        url = (db.setting(key) or "").strip()
        if url.startswith("http"):
            return url
    env = (_os.environ.get("STORE_URL") or "").strip()
    if env.startswith("http"):
        return env
    # Last resort: derive it from the SMS webhook base (…/admin/api/… → …/store)
    sms_url = (db.setting("sms_webhook_url") or "").strip()
    if sms_url.startswith("http") and "/admin/api/" in sms_url:
        return sms_url.split("/admin/api/")[0] + "/store"
    return ""


def main_menu_markup(is_admin: bool = False, user_id: int = 0) -> ReplyKeyboardMarkup:
    """Build the persistent bottom menu for this moment.

    Built on every send (not frozen at import) so the 💼 Business row can
    disappear the second the owner switches Business off - an OFF button
    sitting on the menu only to answer "disabled" on tap is a dead control.
    The same is true for the faces and the names: the owner can change
    ANY of them in 🔘 বাটন এডিটিং and the very next message already
    carries the new ones - no bot restart, no stale keyboard.

    The Web Store button directly launches the Telegram Mini App via WebAppInfo
    when configured with an https URL, giving users instant 1-tap app launch!
    """
    # The "Web Store" menu button launches the Telegram Mini App directly via
    # WebAppInfo when an HTTPS store URL is configured — resolved by the
    # shared helper so /store and this button can never disagree.
    store_url = resolve_store_url()
    _use_webapp = store_url.startswith("https://")
    store_launch_url = store_url
    if _use_webapp and user_id:
        try:
            from storage import append_store_auth
            store_launch_url = append_store_auth(store_url, int(user_id), ttl=30 * 86400)
        except Exception:
            store_launch_url = store_url

    proxy_launch_url = store_launch_url
    if "?" in proxy_launch_url:
        proxy_launch_url += "&page=toolsproxy"
    else:
        proxy_launch_url += "?page=toolsproxy"

    menu_map = {
        key: (key, label, style, icon)
        for row in MAIN_MENU
        for key, label, style, icon in row
    }
    # Include custom buttons added via the Visual Bot Keyboard Builder
    custom_btns = _custom_buttons_for("user_main")
    custom_map = {f"cust:{cb_item['id']}": cb_item for cb_item in custom_btns}
    allowed_main = set(menu_map) | set(custom_map)
    default_rows = [[key for key, _l, _s, _i in row] for row in MAIN_MENU]
    for cb_item in custom_btns:
        default_rows.append([f"cust:{cb_item['id']}"])
    layout_rows = _layout_rows_for("user_main", default_rows, allowed_main)

    rows = []
    for key_row in layout_rows:
        row_btns = []
        for key in key_row:
            if key in custom_map:
                cb_item = custom_map[key]
                if not cb_item.get("on", True):
                    continue
                em = str(cb_item.get("emoji") or "").strip()
                lb = str(cb_item.get("label") or "Button").strip()
                st = cb_item.get("style") if cb_item.get("style") in (G, B, R) else B
                txt = f"{em} {lb}".strip() if em else lb
                row_btns.append(kb(txt, st, None, key=key))
                continue
            spec = menu_map.get(key)
            if not spec:
                continue
            _k, label, style, icon = spec
            if key == "m_business" and not db.setting("business_enabled", True):
                continue
            if key == "m_refer" and db.setting("referral_enabled") is False:
                continue
            if key == "m_proxy" and db.setting("tools_proxy_enabled") is False:
                continue
            web_app = None
            if _use_webapp and key == "m_store":
                web_app = WebAppInfo(url=store_launch_url)
            row_btns.append(
                kb(f"{button_emoji(key)} {button_label(key, label)}",
                   style, icon, key=key, web_app=web_app)
            )
        if row_btns:
            rows.append(row_btns)
    if is_admin:
        key, label, style, icon = ADMIN_MENU_BUTTON
        rows = rows + [[kb(f"{button_emoji(key)} {button_label(key, label)}",
                           style, icon, key=key)]]
    return ReplyKeyboardMarkup(
        rows, resize_keyboard=True,
        input_field_placeholder="Select an option from menu…",
    )


# ---------------------------------------------------------------
#  CANCEL BUTTONS
# ---------------------------------------------------------------
# Every screen that waits for the user/admin to TYPE something must offer a
# way out. Without one, a mis-click leaves the bot waiting forever and every
# later message is swallowed as input for that step.
#
#   user_cancel_kb(...)  -> "xcancel" / "xcancel:<where>"
#   admin_cancel_kb(...) -> "ad:cancel:<where>"  (drops the whole "adm" wizard)
#
# ``where`` is resolved by the panels; anything unknown falls back to the main
# screen, so a stale button can never dead-end.
def user_cancel_kb(back_to: str = "xcancel") -> InlineKeyboardMarkup:
    """Cancel button for user-side text prompts."""
    return InlineKeyboardMarkup([
        [ib(CANCEL_TEXT, R, ICON["no"], callback_data=back_to)],
    ])


def copy_payment_kb(account, paid_cb: str = "",
                    back_to: str = "xcancel:deposit") -> InlineKeyboardMarkup:
    """The payment screen: the account number with a ONE-TAP COPY button.

    Telegram's `copy_text` puts the value straight into the customer's
    clipboard on a single tap — no selecting the number from the message,
    no risk of copying the wrong digits. This is the reason the number is
    also drawn as a box above: the customer sees it, taps Copy, pastes it
    into the payment app.

    The RAW value from the settings is copied — and the box above now
    shows that very same string, so what the customer reads is what
    lands in the clipboard: one unbroken run of digits, NO grouping
    gaps (owner asked that the number carry no spaces at all).
    """
    from telegram import CopyTextButton

    raw = str(account or "").strip()
    rows = []
    if raw:
        # The 📋 emoji is enough here — a premium picture on top of it would
        # print the same "copy" idea twice.
        rows.append([ib("📋 Copy Number", B, None,
                       copy_text=CopyTextButton(text=raw))])
    if paid_cb:
        rows.append([ib("✅ Payment Done", G, ICON["ok"],
                        callback_data=paid_cb)])
    rows.append([ib(CANCEL_TEXT, R, ICON["no"], callback_data=back_to)])
    return InlineKeyboardMarkup(rows)


def admin_cancel_kb(dest: str = "home") -> InlineKeyboardMarkup:
    """Cancel button for admin-side text prompts.

    ``dest`` says where to land afterwards — see CANCEL_ROUTES in admin_panel.
    """
    return InlineKeyboardMarkup([
        [ib(CANCEL_TEXT, R, ICON["no"], callback_data=f"ad:cancel:{dest}")],
    ])


def cancel_and_back(back_to: str = "xcancel", back_cb: str = "menu:main") -> InlineKeyboardMarkup:
    """Cancel + Back, for prompts that have both an abort and a step-back."""
    return InlineKeyboardMarkup([
        [ib(CANCEL_TEXT, R, ICON["no"], callback_data=back_to)],
        [ib("↩ Back", B, ICON["back"], callback_data=back_cb)],
    ])


def home_kb(label: str = "🏠 Back to Menu") -> InlineKeyboardMarkup:
    """The single button a screen needs when it has nothing else to offer."""
    return InlineKeyboardMarkup([
        [ib(label, B, ICON["back"], callback_data="menu:main")],
    ])


def profile_kb() -> InlineKeyboardMarkup:
    """Keyboard shown under the Profile screen.
    Respects Visual Keyboard Layout Builder ordering & deleted/hidden buttons.
    """
    btn_map = {}
    if db.setting("redeem_enabled") is not False:
        btn_map["u_promo"] = ib("🎟️ Promo Code", G, ICON["gift"], callback_data="menu:promo")
    btn_map["u_home"] = ib("🏠 Back to Menu", B, ICON["back"], callback_data="menu:main")
    layout_rows = _layout_rows_for(
        "user_profile",
        _USER_PROFILE_DEFAULT_ROWS,
        {k for r in _USER_PROFILE_DEFAULT_ROWS for k in r},
    )
    rows = []
    for key_row in layout_rows:
        built = [btn_map[k] for k in key_row if k in btn_map]
        if built:
            rows.append(built)
    if not rows:
        rows = [[ib("🏠 Back to Menu", B, ICON["back"], callback_data="menu:main")]]
    return InlineKeyboardMarkup(rows)


def referral_kb(ref_link: str) -> InlineKeyboardMarkup:
    """Keyboard shown under the Refer & Earn screen."""
    from urllib.parse import quote
    from telegram import CopyTextButton

    raw = str(ref_link or "").strip()
    rows = []
    if raw:
        share_url = "https://t.me/share/url?url=" + quote(raw, safe="") + "&text=" + quote("Join this shop using my referral link!", safe="")
        rows.append([ib("📋 Copy Referral Link", G, None, copy_text=CopyTextButton(text=raw))])
        rows.append([ib("📤 Share Referral Link", B, ICON["mega"], url=share_url)])
    rows.append([ib("🏠 Back to Menu", B, ICON["back"], callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def proxy_tools_kb(proxy_url: str = "", use_webapp: bool = False) -> InlineKeyboardMarkup:
    """Keyboard shown under the Proxy Checker & Tools screen."""
    btn_map = {}
    if use_webapp and proxy_url:
        btn_map["px_open_app"] = InlineKeyboardButton(
            "⚡ Open Mini App Proxy Checker", web_app=WebAppInfo(url=proxy_url)
        )
    elif proxy_url:
        btn_map["px_open_app"] = InlineKeyboardButton(
            "🌐 Open Web Proxy Checker", url=proxy_url
        )
    if not is_button_disabled("m_country", "user_main"):
        btn_map["px_change_country"] = ib("🔄 Change Country", B, ICON["world"], callback_data="country:change")
    btn_map["u_back_main"] = ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")
    layout_rows = _layout_rows_for(
        "user_proxy",
        _USER_PROXY_DEFAULT_ROWS,
        {k for r in _USER_PROXY_DEFAULT_ROWS for k in r},
    )
    rows = []
    for key_row in layout_rows:
        built = [btn_map[k] for k in key_row if k in btn_map]
        if built:
            rows.append(built)
    if not rows:
        rows = [[ib("🏠 Main Menu", B, ICON["home"], callback_data="menu:main")]]
    return InlineKeyboardMarkup(rows)


# ===============================================================
#  USER — INLINE
# ===============================================================
# Deposit methods: branded colours.
#
# Telegram allows EXACTLY three styles: "danger"(red), "success"(green)
# and "primary"(blue). There is NO "warning"(orange) — the API rejects
# the WHOLE message with
#   "Can't parse inlinekeyboardbutton: invalid button style specified"
# and the customer sees NOTHING at all (a silently dead Deposit button).
# bKash=danger, Nagad=primary, Rocket=success, Binance=danger.
DEPOSIT_COLORS = ["danger", "primary", "success", "danger"]


def _is_emoji_id(value) -> bool:
    """True when the owner pasted a Premium custom-emoji id (a long run of
    digits) into the Emoji/Logo box instead of a plain emoji."""
    v = str(value or "").strip()
    return v.isdigit() and 15 <= len(v) <= 25


def _product_face(p: dict):
    """Return (text_emoji, icon_id) for a product button.

    When the product emoji is a 15-25 digit premium ID, the emoji text
    is dropped (it would show as a number) and the ID is used as the
    button icon instead.
    """
    emoji = str(p.get("emoji") or "📦").strip()
    if _is_emoji_id(emoji):
        # Premium custom emoji — use as icon, no text emoji
        return ("", emoji)
    return (emoji, None)


def _category_face(c: dict):
    """Return (text_emoji, icon_id) for a category button.

    When the category emoji is a 15-25 digit premium ID, use it as icon.
    Otherwise use smart defaults: proxy categories get a proxy icon,
    VPN categories get a shield icon, etc.
    """
    emoji = str(c.get("emoji") or "📂").strip()
    name  = str(c.get("name")  or "").lower()
    if _is_emoji_id(emoji):
        return ("", emoji)
    # Smart icon selection based on category name
    if "proxy" in name:
        return (emoji or "🌐", ICON.get("nazar", ""))
    if "vpn" in name:
        return (emoji or "🔐", ICON.get("lock", ""))
    if "mail" in name or "email" in name:
        return (emoji or "📧", ICON.get("memo", ""))
    return (emoji, None)


def deposit_methods(methods: list, partial: dict = None) -> InlineKeyboardMarkup:
    """Deposit method picker.

    ``partial`` is the user's unfinished part-payment, if any. The
    "pay the rest" button sits on top so a user who already sent half
    the money is never told to start over.
    """
    rows = []
    if partial:
        claimed = partial.get("claimed_amount") or partial.get("amount", 0)
        paid = float(partial.get("paid_amount", 0) or 0)
        remaining = max(0.0, round(float(claimed) - paid, 2))
        rows.append([
            ib(f"💰 Pay the remaining {money(remaining)}", G, ICON["ok"],
               callback_data=f"drest:{partial['id']}"),
        ])
    # Order payment method buttons using user_deposit layout if saved
    ordered_methods = list(methods)
    _dep_layout = (db.settings.get("keyboard_layouts") or {}).get("user_deposit")
    if isinstance(_dep_layout, list):
        _pm_order = [k[4:] for r in _dep_layout if isinstance(r, list) for k in r if isinstance(k, str) and k.startswith("dep:")]
        _pm_pos = {mk: idx for idx, mk in enumerate(_pm_order)}
        ordered_methods.sort(key=lambda m: _pm_pos.get(str(m.get("key") or ""), 99999))
    for i, m in enumerate(ordered_methods):
        mkey = str(m.get("key") or "")
        bkey = f"dep_{mkey}" if mkey else ""
        # WYSIWYG: the face on this button is the ONE Payment Methods
        # holds — button_emoji()/button_label() read payment_methods_config
        # for dep_* keys, so the two pages can never disagree.
        face = (button_emoji(bkey) if bkey
                else str(m.get("emoji") or "").strip())
        face = str(face or "").strip()
        # A Premium id is 15–25 digits and must NEVER be cut short — a
        # truncated id draws nothing at all.
        if not (_is_emoji_id(face)):
            face = _clip_face(face, 16)
        name = ((button_label(bkey, "") if bkey else "")
                or str(m.get("name") or mkey or "").strip())
        own_pic = str(m.get("icon") or "").strip()
        has_logo = bool(str(m.get("logo") or "").strip())
        if _is_emoji_id(face):
            # The owner pasted a Premium logo id into the Emoji/Logo box —
            # THAT exact picture wins, and the raw id never shows as text.
            # Such an id can only be drawn as the button's icon, so it MUST
            # ride along even if the face is otherwise hidden — otherwise the
            # brand logo disappears completely.
            icon, label = face, name
        else:
            # A number that is NOT a valid Premium id is a broken paste
            # (a short id, an id with a "#"). It must never be printed in
            # the button text — "62379751917842 bKash" in the customer's
            # chat is worse than no face at all.
            if face and face.lstrip("#").isdigit():
                face = ""
            # Rebuild the label from emoji + name so the button can never
            # drift from what the owner set (a stored "label" goes stale the
            # moment the emoji changes). `icon` is the Premium brand picture.
            label = f"{face} {name}".strip() if face else name
            icon = _face_icon_for(bkey, face, own_pic or ICON["card"])
            if has_logo:
                # The owner uploaded a logo picture for this method — they
                # want the BRAND picture on the button, not a plain emoji.
                # (Telegram cannot draw an uploaded PNG, so the built-in
                # brand picture of the method is used.)
                label = name
        # The Premium brand picture rides along ONLY when the owner pasted a
        # Premium id into the Emoji box — that id can be drawn as nothing
        # else, so the button MUST carry it. A method that merely has a
        # shipped brand id follows the same Premium-only rules as every
        # other button in the bot.
        rows.append([ib(label, DEPOSIT_COLORS[i % 4], icon,
                        premium=_is_emoji_id(face),
                        callback_data=f"dep:{mkey}")])
    # Footer buttons respect the Visual Layout Builder (hide/recover & ordering)
    hist_face = button_emoji("dep_hist")
    hist_name = button_label("dep_hist", "My Deposits")
    footer_map = {
        "dep_hist": ib(f"{hist_face} {hist_name}".strip() if not hist_face.isdigit()
                       else hist_name, B,
                       _face_icon_for("dep_hist", hist_face, ICON["clipboard"]),
                       callback_data="dhist"),
        "u_back_main": ib("↩ Back", B, ICON["back"], callback_data="menu:main"),
    }
    footer_layout = _layout_rows_for(
        "user_deposit",
        _USER_DEPOSIT_DEFAULT_ROWS,
        {k for r in _USER_DEPOSIT_DEFAULT_ROWS for k in r},
    )
    for key_row in footer_layout:
        built = [footer_map[k] for k in key_row if k in footer_map]
        if built:
            rows.append(built)
    if not rows:
        rows.append([ib("↩ Back", B, ICON["back"], callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


# Categories: VPN=blue, Mail=red, Proxy=green (screenshot order)
CAT_COLORS = ["primary", "danger", "success"]


def categories(cats: list) -> InlineKeyboardMarkup:
    by_id = {}
    for i, c in enumerate(cats):
        cid = str(c.get("id") or "")
        text_emoji, icon_id = _category_face(c)
        label = f"{text_emoji} {c['name']}".strip() if text_emoji else c['name']
        by_id[f"cat:{cid}"] = ib(
            label, CAT_COLORS[i % 3], icon_id or ICON["file"],
            callback_data=cb("cat:", cid),
        )
    saved = (db.settings.get("keyboard_layouts") or {}).get("user_buy")
    rows = []
    if isinstance(saved, list) and saved:
        seen = set()
        for r in saved:
            if not isinstance(r, list):
                continue
            cur = [by_id[k] for k in r if k in by_id and k not in seen]
            for k in r:
                if k in by_id:
                    seen.add(k)
            if cur:
                rows.append(cur)
        for k, btn in by_id.items():
            if k not in seen:
                rows.append([btn])
    else:
        for btn in by_id.values():
            rows.append([btn])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def sub_categories(cat_id: str, subs: list) -> InlineKeyboardMarkup:
    """Keyboard for sub-category selection inside a parent category."""
    by_id = {}
    for i, s in enumerate(subs):
        sid = str(s.get("id") or "")
        text_emoji, icon_id = _category_face(s)
        label = f"{text_emoji} {s['name']}".strip() if text_emoji else s['name']
        by_id[f"sub:{cat_id}:{sid}"] = ib(
            label, CAT_COLORS[i % 3], icon_id or ICON["file"],
            callback_data=cb("subcat:", cat_id + ":" + sid),
        )
    saved = (db.settings.get("keyboard_layouts") or {}).get(f"user_subcat:{cat_id}")
    rows = []
    if isinstance(saved, list) and saved:
        seen = set()
        for r in saved:
            if not isinstance(r, list):
                continue
            cur = [by_id[k] for k in r if k in by_id and k not in seen]
            for k in r:
                if k in by_id:
                    seen.add(k)
            if cur:
                rows.append(cur)
        for k, btn in by_id.items():
            if k not in seen:
                rows.append([btn])
    else:
        for btn in by_id.values():
            rows.append([btn])
    rows.append([
        ib("↩ Back", R, ICON["back"], callback_data="menu:buy"),
        ib("🏠 Home", B, ICON["home"], callback_data="menu:main"),
    ])
    return InlineKeyboardMarkup(rows)


def _displayed_stock(p: dict) -> int:
    """Return the stock number shown to customers.

    When per-product fake stock is enabled (fake_on=True), the real
    available count is padded by fake_stock so users see a larger pool.
    The real delivery never changes — only the displayed number.
    """
    mode = p.get("delivery_mode", "auto")
    real = (len(p.get("items") or []) if mode == "auto"
            else p.get("stock", 0))
    if p.get("fake_on") and int(p.get("fake_stock", 0) or 0) > 0:
        real = real + int(p.get("fake_stock", 0))
    return real


def product_list(cat_id: str, products: list, currency: str,
                 back_cb: str = "menu:buy") -> InlineKeyboardMarkup:
    rows = []
    for p in products:
        mode = p.get("delivery_mode", "auto")
        # Real available count (item pool for auto, stock counter for manual).
        real_available = (len(p.get("items") or []) if mode == "auto"
                          else p.get("stock", 0))
        has_fallback = bool(p.get("content"))
        # Displayed stock adds fake padding when the owner enabled it.
        available = _displayed_stock(p)
        # No "Auto" tag on user buttons: delivery is automatic anyway and
        # the extra text pushes the stock count off small screens.
        # Manual products show only the Manual tag (no stock number).
        if mode == "manual":
            badge = "📋 Manual"
            color = B
        elif real_available > 0 or has_fallback or available > 0:
            badge = f"Stock: {available}"
            color = G
        else:
            badge = "Out of Stock"
            color = R
        cb = f"prod:{p['id']}"   # always clickable — user sees an info screen
        # Sized proxies read like the reference shop:
        # "🛒 9Proxy | 1GB - $0.90 | Stock: 52". Products without a
        # size keep the original line — nothing changes for them.
        size = data_size_label(p)
        text_emoji, icon_id = _product_face(p)
        head = f"{text_emoji} {p['name']}".strip() if text_emoji else p['name']
        price = f"{money(p['price'])} {currency}"
        label = (f"{head} | {size} - {price} | {badge}" if size
                 else f"{head} | {price} | {badge}")
        rows.append([
            ib(label, color, icon_id or ICON["rocket"], callback_data=cb),
        ])
    if not rows:
        rows = [[ib("📦 No products in this category yet", B, ICON["box"], callback_data="qnoop")]]
    rows.append([
        ib("↩ Back", R, ICON["back"], callback_data=back_cb),
        ib("🏠 Home", B, ICON["home"], callback_data="menu:main"),
    ])
    return InlineKeyboardMarkup(rows)


def qty_keyboard(product_id: int, qty: int, stock: int, mode: str = "auto",
                 back_cb: str = "menu:buy") -> InlineKeyboardMarkup:
    minus = max(qty - 1, 1)
    plus = qty + 1 if (mode == "manual" or qty < stock) else qty
    return InlineKeyboardMarkup([
        [
            ib("➖ -1", R, ICON["minus"], callback_data=f"qm:{product_id}:{minus}"),
            ib(f"🔢 {qty}", B, ICON["num"], callback_data=f"qnoop:{product_id}"),
            ib("➕ +1", G, ICON["plus"], callback_data=f"qp:{product_id}:{plus}"),
        ],
        [ib("✏️ Custom Quantity", G, ICON["note"], callback_data=f"qc:{product_id}")],
        [
            ib("✅ Confirm Order", G, ICON["ok"],
               callback_data=f"qok:{product_id}:{qty}"),
            ib(CANCEL_TEXT, R, ICON["no"], callback_data="qcancel"),
        ],
        [ib("↩ Back", G, ICON["back"], callback_data=back_cb)],
    ])


# ===============================================================
#  BUSINESS BULK (wholesale) — same catalogue, bulk packs + discount
# ===============================================================
def business_categories(cats: list) -> InlineKeyboardMarkup:
    by_id = {}
    for i, c in enumerate(cats):
        cid = str(c.get("id") or "")
        text_emoji, icon_id = _category_face(c)
        label = f"💼 {text_emoji} {c['name']}".strip() if text_emoji else f"💼 {c['name']}"
        by_id[f"cat:{cid}"] = ib(
            label, CAT_COLORS[i % 3], icon_id or ICON["file"],
            callback_data=cb("bcat:", cid),
        )
    saved = (db.settings.get("keyboard_layouts") or {}).get("user_business")
    rows = []
    if isinstance(saved, list) and saved:
        seen = set()
        for r in saved:
            if not isinstance(r, list):
                continue
            cur = [by_id[k] for k in r if k in by_id and k not in seen]
            for k in r:
                if k in by_id:
                    seen.add(k)
            if cur:
                rows.append(cur)
        for k, btn in by_id.items():
            if k not in seen:
                rows.append([btn])
    else:
        for btn in by_id.values():
            rows.append([btn])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def business_products(cat_id: str, products: list, currency: str,
                      discount: float = 0.0) -> InlineKeyboardMarkup:
    rows = []
    for p in products:
        mode = p.get("delivery_mode", "auto")
        real_available = (len(p.get("items") or []) if mode == "auto"
                          else p.get("stock", 0))
        available = _displayed_stock(p)
        b_price = round(float(p["price"]) * (1 - float(discount or 0) / 100.0), 2)
        if mode == "manual":
            badge = "📋 Manual"
            color = B
        elif real_available > 0 or available > 0:
            badge = f"Stock: {available}"
            color = G
        else:
            badge = "Out of Stock"
            color = R
        size = data_size_label(p)
        text_emoji, icon_id = _product_face(p)
        head = f"💼 {text_emoji} {p['name']}".strip() if text_emoji else f"💼 {p['name']}"
        price = f"{money(b_price)} {currency}"
        label = (f"{head} | {size} - {price} | {badge}" if size
                 else f"{head} | {price} | {badge}")
        rows.append([
            ib(label, color, icon_id or ICON["rocket"], callback_data=f"bprod:{p['id']}"),
        ])
    if not rows:
        rows = [[ib("📦 No products in this category yet", B, ICON["box"], callback_data="qnoop")]]
    rows.append([ib("↩ Back", G, ICON["back"], callback_data="menu:business")])
    return InlineKeyboardMarkup(rows)


def business_qty_keyboard(product_id: int, qty: int, packs: list,
                          min_qty: int = 1000) -> InlineKeyboardMarkup:
    pack_row = []
    for pack in (packs or [])[:4]:
        try:
            pack_row.append(
                ib(f"{int(pack)//1000}K" if int(pack) % 1000 == 0 else f"{pack}",
                   G, ICON["plus"], callback_data=f"bq:{product_id}:{int(pack)}")
            )
        except (ValueError, TypeError):
            continue
    rows = []
    if pack_row:
        # 2 buttons per row so 1K / 2K / 3K / 10K fits on small screens.
        rows += [pack_row[i:i + 2] for i in range(0, len(pack_row), 2)]
    rows += [
        [ib(f"🔢 {qty} (Min {min_qty})", B, ICON["num"],
            callback_data=f"qnoop:{product_id}")],
        [ib("✏️ Customize Quantity", G, ICON["note"],
            callback_data=f"bcustom:{product_id}")],
        [
            ib("✅ Confirm Bulk Order", G, ICON["ok"],
               callback_data=f"bok:{product_id}:{qty}"),
            ib(CANCEL_TEXT, R, ICON["no"], callback_data="qcancel"),
        ],
        [ib("↩ Back", G, ICON["back"], callback_data="menu:business")],
    ]
    return InlineKeyboardMarkup(rows)


def order_history_kb(rows: list) -> InlineKeyboardMarkup:
    keys = [
        ib(f"🧾 {row['invoice']}", B, ICON["note"], callback_data=f"oview:{row['id']}")
        for row in rows[:20]
    ]
    grid = [keys[i:i + 2] for i in range(0, len(keys), 2)]
    grid.append([ib("↩ Back", B, ICON["back"], callback_data="menu:main")])
    return InlineKeyboardMarkup(grid)


def support_kb(username: str) -> InlineKeyboardMarkup:
    """Support screen — ONE button: talk to the admin.

    The description above the buttons (texts.support_panel) stays exactly
    as it is; below it there is a single row now, and that row opens the
    admin's Telegram chat. "Copy my User ID", the "support info not set
    yet" row and the Back button were removed (owner asked): every
    support case ends in the same direct chat, so one honest button is
    better than a menu of dead ends.

    The old "🆔 Copy my User ID" button can still be tapped in
    chats opened before this change, so its handler stays alive in
    user_panel.py — only the button is gone.
    """
    handle = str(username or "").strip().lstrip("@")
    if not handle:
        # The admin username ships empty on a fresh install, which used to
        # build the URL "https://t.me/" — Telegram's own page-not-found.
        # One honest button, never a dead link.
        return InlineKeyboardMarkup([
            [ib("ℹ️ Support info not set yet", B, ICON["warn"],
                callback_data="noop")],
        ])
    return InlineKeyboardMarkup([
        [ib(f"{button_emoji('m_supadmin')} Support Admin", G, ICON["support"], key="m_supadmin",
            url=f"https://t.me/{handle}")],
    ])


def _panel_sections() -> dict:
    """Which home-screen sections the owner chose to keep (Section Manager).

    Defaults to everything ON — a fresh database (or a missing key) must
    never render an empty panel.
    """
    sec = db.settings.get("panel_sections") or {}
    return {k: bool(sec.get(k, True))
            for k in ("categories", "products", "business",
                      "tools", "users", "stats")}


# ===============================================================
#  🔘 Button Editor — the emoji in front of every home-panel button
# ===============================================================
# Section Manager (Settings → 🧩) decides WHICH sections show. This one
# decides what each button is TITLED: the owner taps a row, types a new
# emoji, and the whole panel re-renders with it.
#
# Only the leading icon is editable. The label text and the callback
# behind it stay programmatic, so a typo here can never hide a screen
# or break a route — the worst case is a button with a different face.
BUTTON_EDIT_PAGE = 12   # rows of two per page, keeps the keyboard short

# ---------------------------------------------------------------
#  The SYSTEM controls — the same handful, on every screen
# ---------------------------------------------------------------
# "Back", "Cancel", "Approve", "Next" … show up again and again on
# dozens of screens. They are registered here as well, so the owner can
# restyle them ONCE in the Button Editor and every screen follows. The
# matcher below recognises them by their shipped face + name and swaps in
# the owner's choice.
#
# A SYMBOL-ONLY button (the page arrows) carries no name — Telegram needs
# a label, so those keep their single emoji.
SYSTEM_BUTTONS = {
    "s_back":    {"emoji": "↩", "title": "Back button", "label": "Back", "icon": ICON["back"]},
    "s_cancel":  {"emoji": "⛔️", "title": "Cancel button", "label": "Cancel", "icon": ICON["cancel"]},
    "s_yes":     {"emoji": "✅", "title": "Yes button", "label": "Yes", "icon": ICON["ok"]},
    "s_no":      {"emoji": "❌", "title": "No button", "label": "No", "icon": ICON["no"]},
    "s_approve": {"emoji": "✅", "title": "Approve button", "label": "Approve", "icon": ICON["ok"]},
    "s_reject":  {"emoji": "❌", "title": "Reject button", "label": "Reject", "icon": ICON["no"]},
    "s_confirm": {"emoji": "✅", "title": "Confirm button", "label": "Confirm", "icon": ICON["ok"]},
    "s_paid":    {"emoji": "✅", "title": "Payment Done button", "label": "Payment Done", "icon": ICON["ok"]},
    "s_support": {"emoji": "✅", "title": "Support button", "label": "Support", "icon": ICON["ok"]},
    "s_add":     {"emoji": "➕", "title": "Add button", "label": "Add", "icon": ICON["plus"]},
    "s_edit":    {"emoji": "✏️", "title": "Edit button", "label": "Edit", "icon": ICON["edit"]},
    "s_delete":  {"emoji": "🗑", "title": "Delete button", "label": "Delete", "icon": ICON["trash"]},
    "s_next":    {"emoji": "▶️", "title": "Next page button", "label": "Next", "icon": ICON["next"]},
    "s_prev":    {"emoji": "◀️", "title": "Previous page button", "label": "Prev", "icon": ICON["prev"]},
    "s_home":    {"emoji": "🏠", "title": "Home button", "label": "Home", "icon": ICON["home"]},
    "s_skip":    {"emoji": "⏩", "title": "Skip button", "label": "Skip", "icon": ICON["skip"]},
    "s_block":   {"emoji": "⛔️", "title": "Block button", "label": "Block", "icon": ICON["cancel"]},
    "s_unlock":  {"emoji": "🔓", "title": "Unblock button", "label": "Unblock", "icon": ICON["unlock"]},
    "s_copy":    {"emoji": "📋", "title": "Copy button", "label": "Copy", "icon": ICON["clock"]},
    "s_share":   {"emoji": "📤", "title": "Share button", "label": "Share", "icon": ICON["mega"]},
    "s_view":    {"emoji": "👁", "title": "View button", "label": "View", "icon": ICON["view"]},
    "s_save":    {"emoji": "💾", "title": "Save button", "label": "Save", "icon": ICON["save"]},
    "s_search":  {"emoji": "🔍", "title": "Search button", "label": "Search", "icon": ICON["search"]},
    "s_note":    {"emoji": "🗒", "title": "Note button", "label": "Note", "icon": ICON["memo"]},
    "s_verify":  {"emoji": "✅", "title": "Verify join button", "label": "Verify", "icon": ICON["ok"]},
    "s_join":    {"emoji": "📢", "title": "Join channel button", "label": "Join", "icon": ICON["mega"]},
    "s_join_group": {"emoji": "👥", "title": "Join group button", "label": "Join", "icon": ICON["people"]},
}

# The SHIPPED face + name of every system button, captured before the
# owner can change anything — that is what the matcher looks for, so a
# restyled button is still recognised on the next screen.
_SYS_ORIG = {k: (v["emoji"], v["label"]) for k, v in SYSTEM_BUTTONS.items()}

BUTTON_EDIT_ITEMS = {
    # key: {"emoji": face, "title": what the owner sees in the editor,
    #        "label": the button's own NAME (editable from the web panel)}
    "orders":    {"emoji": "🧾", "title": "Pending Orders", "label": "Pending Orders", "icon": ICON["note"]},
    "deposits":  {"emoji": "💳", "title": "Pending Deposits", "label": "Pending Deposits", "icon": ICON["card"]},
    "fix":       {"emoji": "🚨", "title": "Fix problems", "label": "Fix problems", "icon": ICON["siren"]},
    "cats_head": {"emoji": "🗂", "title": "Categories section", "label": "Categories", "icon": ICON["foldertab"], "div": True},
    "prod_head": {"emoji": "📦", "title": "Products section", "label": "Products", "icon": ICON["box"], "div": True},
    "proxy":     {"emoji": "🧿", "title": "Proxy Manager", "label": "Proxy Manager", "icon": ICON["nazar"]},
    "biz_head":  {"emoji": "💼", "title": "Business section", "label": "Business", "icon": ICON["case"]},
    "users":     {"emoji": "👥", "title": "Users", "label": "Users", "icon": ICON["people"]},
    "top":       {"emoji": "🏆", "title": "Top Buyers", "label": "Top Buyers", "icon": ICON["trophy"]},
    "broadcast": {"emoji": "📢", "title": "Broadcast", "label": "Broadcast", "icon": ICON["mega"]},
    "settings":  {"emoji": "⚙️", "title": "Settings", "label": "Settings", "icon": ICON["gear"]},
    "btnedit":   {"emoji": "🔘", "title": "Button Editor", "label": "Button Editor", "icon": ICON["radio"]},
    "stats":     {"emoji": "📊", "title": "Statistics", "label": "Statistics", "icon": ICON["graph"]},
    "reload":    {"emoji": "♻️", "title": "Reload DB", "label": "Reload DB", "icon": ICON["recycle"]},
    "close":     {"emoji": "✖️", "title": "Close Panel", "label": "Close Panel", "icon": ICON["cross"]},
    # ---- the USER bottom menu (the /start keyboard) ----
    "m_store":     {"emoji": "🌐", "title": "Web Store / Mini App (Menu)", "label": "Web Store",
                    "icon": "5879585266426973039"},        # 🌐 globe animated
    "m_buy":       {"emoji": "🛍️", "title": "Buy Product (Menu)", "label": "Buy Product",
                    "icon": "5769403330761593044"},        # 👛 shop/wallet animated
    "m_business":  {"emoji": "💼", "title": "Business (Menu)", "label": "Business",
                    "icon": "5445221832074483553"},        # 💼 briefcase
    "m_profile":   {"emoji": "👑", "title": "Profile (Menu)", "label": "Profile",
                    "icon": "5352861489541714456"},        # 👑 user/crown
    "m_deposit":   {"emoji": "💳", "title": "Deposit (Menu)", "label": "Deposit",
                    "icon": "6235670349124477994"},        # 💰 money bag animated
    "m_history":   {"emoji": "🧾", "title": "History (Menu)", "label": "History",
                    "icon": "5877458226823302157"},        # 🕒 order clock
    "m_refer":     {"emoji": "🎁", "title": "Refer & Earn (Menu)", "label": "Refer & Earn",
                    "icon": "5420396762189831222"},        # 🎁 gift animated
    "m_proxy":     {"emoji": "🔑", "title": "Proxy Checker (Menu)", "label": "Proxy Checker",
                    "icon": "6005570495603282482"},        # 🔑 key animated
    "m_country":   {"emoji": "🔄", "title": "Change Country (Menu)", "label": "Change Country",
                    "icon": "5879585266426973039"},        # 🌐 world/globe animated
    "m_support":   {"emoji": "🆘", "title": "Support (Menu)", "label": "Support",
                    "icon": "5429262837409138106"},        # 🆘 SOS animated
    "m_admin":     {"emoji": "⚙️", "title": "Admin Panel (Menu)", "label": "Admin Panel",
                    "icon": "5420155432272438703"},        # ⚙️ gear animated
    "m_supadmin":  {"emoji": "💬", "title": "Support Admin", "label": "Support Admin",
                    "icon": "5443038326535759644"},        # 💬 chat bubble
    # ---- the customer's DEPOSIT screen ----
    # ONE source: payment_methods_config. button_emoji()/button_label()
    # read the Payment Methods page for these keys, so what the owner
    # picks there IS what the button shows (WYSIWYG — no second opinion).
    # The icons below are the shipped brand pictures; a face picked in
    # Payment Methods (or by Next Emoji) overrides them at send time.
    "dep_bkash":  {"emoji": "💗", "title": "Deposit · bKash (Menu)", "label": "bKash",
                   "icon": "6237975191784266396"},
    "dep_nagad":  {"emoji": "🧡", "title": "Deposit · Nagad (Menu)", "label": "Nagad",
                   "icon": "6235336389647407554"},
    "dep_rocket": {"emoji": "🚀", "title": "Deposit · Rocket (Menu)", "label": "Rocket",
                   "icon": "6152466352880754888"},
    "dep_usdt":   {"emoji": "🟡", "title": "Deposit · Binance Pay (Menu)", "label": "Binance Pay",
                   "icon": "6152433968827344079"},
    "dep_hist":   {"emoji": "📋", "title": "My Deposits (Menu)", "label": "My Deposits",
                   "icon": ICON["clipboard"]},
    "dep_pgw":    {"emoji": "🟣", "title": "Pay with bKash · PGW", "label": "Pay with bKash",
                   "icon": "6237975191784266396"},
    # ---- admin sub-buttons (Settings / Payment Management screens) ----
    # These live INSIDE the admin panel, so they are grouped apart from
    # the customer's menu in the web Button Editor.
    "a_bot":       {"emoji": "🤖", "title": "Bot Control (Admin)", "label": "Bot Control",
                    "icon": ICON["gear"]},
    "a_admins":    {"emoji": "👥", "title": "Admin Management (Admin)", "label": "Admin Management",
                    "icon": ICON["user"]},
    "a_sections":  {"emoji": "🧩", "title": "Section Manager (Admin)", "label": "Section Manager",
                    "icon": ICON["file"]},
    "a_pay":       {"emoji": "💳", "title": "Payment Management (Admin)", "label": "Payment Management",
                    "icon": ICON["card"]},
    "a_db":        {"emoji": "🗄️", "title": "Database Management (Admin)", "label": "Database Management",
                    "icon": ICON["file"]},
    "a_premium":   {"emoji": "🌟", "title": "Premium Management (Admin)", "label": "Premium Management",
                    "icon": ICON["star"]},
    "a_bc":        {"emoji": "📢", "title": "Broadcast Control (Admin)", "label": "Broadcast Control",
                    "icon": ICON["mega"]},
    "a_maint":     {"emoji": "🛠️", "title": "Maintenance (Admin)", "label": "Maintenance",
                    "icon": ICON["wrench"]},
    "a_forcejoin": {"emoji": "📢", "title": "Force Join (Admin)", "label": "Force Join",
                    "icon": ICON["mega"]},
    "a_history":   {"emoji": "📣", "title": "Product History Channel (Admin)", "label": "History Channel",
                    "icon": ICON["mega"]},
}

# The system controls (Back, Cancel, Approve…) belong to the editor as
# well — the owner restyles them ONCE and every screen follows.
BUTTON_EDIT_ITEMS.update(SYSTEM_BUTTONS)


# ---------------------------------------------------------------
#  The deposit brand logos — LOCKED
# ---------------------------------------------------------------
#  bKash, Nagad, Rocket and Binance Pay are RECOGNITION: the customer
#  recognises the wallet by its logo. The owner asked for these four to
#  stay exactly as they are — "Next Emoji" must never touch them, and the
#  real brand picture always wins.
#
#  Each entry: the editor key -> the payment method it belongs to.
LOCKED_BRAND_LOGOS = {
    "dep_bkash": "bkash",
    "dep_nagad": "nagad",
    "dep_rocket": "rocket",
    "dep_usdt": "usdt",
}


def is_locked_logo(key: str) -> bool:
    """True for the four brand logos (they never change)."""
    return str(key) in LOCKED_BRAND_LOGOS


def head_label(key: str) -> str:
    """A section header button's face + name — "🗂 Categories".

    The owner asked for the decorative "━━━ … ━━━" dashes to be gone: a
    header is now written exactly like every other row, so the panel no
    longer shows two lonely lines. One helper keeps the real keyboard and
    the Button Editor's preview byte-identical.
    """
    return f"{button_emoji(key)} {button_label(key)}".strip()


def button_preview(key: str) -> dict:
    """What this button will really print on screen — right now.

    Runs the SAME _decorate() the bot's buttons run, so the web editor
    shows the true premium icon (or the plain emoji) instead of a guess.

    Returns {text, icon, icon_face, mode}:
      text      -> the label exactly as Telegram receives it
      icon      -> the custom-emoji id ("" when there is none)
      icon_face -> the picture that id draws ("" when there is none)
      mode      -> the owner's current switch
    """
    item = BUTTON_EDIT_ITEMS.get(key) or {}
    # A Premium id pasted into a deposit method's Emoji box is a PICTURE —
    # it must never be printed as label text ("6237975… bKash").
    face = button_emoji(key)
    text = (f"{face} {button_label(key)}".strip() if not face.isdigit()
            else button_label(key))
    if str(key).startswith("dep_"):
        # The deposit screen picks its picture inside deposit_methods();
        # mirror that rule here so the editor never promises a face the
        # customer will not see.
        if _is_emoji_id(face):
            # A Premium id pasted into the Emoji box IS the picture — it
            # rides the button as its icon and never as label text.
            icon = face
            text = button_label(key)
        else:
            icon = _face_icon_for(key, face, item.get("icon", ""))
            if icon and USE_ICONS:
                icon = _icon_if_face_is_hidden(icon, text)
                if icon:
                    text = _without_leading_face(text)
        text, promoted = _promote_faces_to_button(text, icon)
        if promoted:
            icon = promoted
        extra = {"icon_custom_emoji_id": icon} if (icon and USE_ICONS) else {}
    else:
        text, extra = _decorate(text, None, item.get("icon", ""), key)
    icon = extra.get("icon_custom_emoji_id", "")
    return {
        "text": text,
        "icon": icon,
        "icon_face": FACE_BY_ID.get(icon, "") if icon else "",
        "mode": face_mode(),
    }


def _face_icon_for(bkey, face, fallback):
    """The Premium id a Button-Editor-owned button should carry.

    Order: the owner's exact pick > a face he CHOSE (its Premium picture)
    > the shipped picture. The shipped face keeps the shipped picture, so
    an untouched shop looks exactly as it shipped — and whatever he picks
    on the Payment Methods page is what the button draws (WYSIWYG).

    The four brand logos are the exception: their REAL brand picture
    always wins, because a bKash button that does not show the bKash logo
    is a bKash button nobody recognises.
    """
    if is_locked_logo(bkey):
        brand = BUTTON_EDIT_ITEMS.get(bkey) or {}
        return brand.get("icon", "") or fallback
    own = _own_icon(bkey, "")
    if own:
        return own
    face = str(face or "").strip()
    ship = str(BUTTON_EDIT_ITEMS.get(bkey, {}).get("emoji", ""))
    if face and ship and _norm_face(face) != _norm_face(ship):
        hit = PREMIUM_FACE.get(_norm_face(face)) or _catalog_face_id(face)
        if hit:
            return hit
    return fallback


def _deposit_pmc_key(key: str) -> str:
    """The payment_methods_config key behind a ``dep_*`` editor key.

    ``dep_bkash`` -> ``bkash``. The two deposit buttons that are NOT a
    payment method (My Deposits, the PGW pay button) have no config row,
    so they answer "" and keep using the normal override tables.
    """
    if not key or not str(key).startswith("dep_"):
        return ""
    if key in ("dep_hist", "dep_pgw"):
        return ""
    return str(key)[4:]


def button_label(key: str, default: str = "") -> str:
    """The NAME of a button - owner override, else the shipped label.

    The owner can rename ANY button from the web panel (Button Editor).
    A missing/empty/corrupt override falls back to the shipped label, so
    a button can never end up nameless.

    A deposit button takes its name from Payment Methods when nothing is
    overridden there — that page is the single source for a method's name,
    so renaming bKash once changes it everywhere (WYSIWYG).
    """
    overrides = db.settings.get("button_labels")
    if not isinstance(overrides, dict):
        overrides = {}
    value = overrides.get(key)
    if not isinstance(value, str):
        value = ""
    value = value.strip()[:40]
    if value:
        return value
    if default:
        return default
    pmc_key = _deposit_pmc_key(key)
    if pmc_key:
        pmc = db.settings.get("payment_methods_config")
        if isinstance(pmc, dict):
            row = pmc.get(pmc_key)
            if isinstance(row, dict):
                name = str(row.get("name") or "").strip()[:40]
                if name:
                    return name
    return str(BUTTON_EDIT_ITEMS.get(key, {}).get("label", ""))


def button_emoji(key: str) -> str:
    """The emoji leading a home-panel button - owner override, else default.

    A missing/empty/corrupt override silently falls back to the shipped
    default, so the panel can never render a button with no icon at all.

    A deposit button reads its FACE from Payment Methods first: the page
    where the owner picks the emoji IS the page the button shows it from,
    so the two can never disagree (WYSIWYG). A Premium id pasted there is
    kept verbatim — it is a picture, never label text.
    """
    pmc_key = _deposit_pmc_key(key)
    if pmc_key:
        pmc = db.settings.get("payment_methods_config")
        if isinstance(pmc, dict):
            row = pmc.get(pmc_key)
            if isinstance(row, dict):
                face = str(row.get("emoji") or "").strip()
                # A Premium id is 15–25 digits: it must NEVER be cut short —
                # a truncated id is a dead picture. A real face is short.
                if face.isdigit() and 15 <= len(face) <= 25:
                    return face
                face = face[:16]
                if face:
                    # A numeric value is a Premium id (a picture), which
                    # button_preview()/deposit_methods() render as an icon.
                    return face
    overrides = db.settings.get("button_emojis")
    if not isinstance(overrides, dict):
        overrides = {}
    value = overrides.get(key)
    # A hand-edited database.json can hold anything here; only a short
    # non-empty string may reach the button.
    if not isinstance(value, str):
        value = ""
    value = _clip_face(value, 16)
    # A Premium custom-emoji id is a NUMBER, never a face. Printing it in
    # the button text leaks a raw id to the customer ("53123612 Buy
    # Product"), so a numeric value falls back to the shipped face.
    if value and not value.isdigit():
        return value
    return str(BUTTON_EDIT_ITEMS.get(key, {}).get("emoji", ""))


# ======================================================
#  ✨ Premium Emoji catalog browser — every emoji shipped
#  in Downloads emoji-catalog.md (7095 ids, 68 categories),
#  browsable right inside the Button Editor.
# ======================================================
_CATALOG_DATA = None             # premium_catalog.json, cached
EMOJI_GRID_COLS = 8              # faces per row in the grid
EMOJI_GRID_ROWS = 5             # rows per page
EMOJI_PAGE_SIZE = EMOJI_GRID_COLS * EMOJI_GRID_ROWS
EMOJI_CATS_PER_PAGE = 12        # category rows per page (2 per row)


def _catalog_data() -> dict:
    global _CATALOG_DATA
    if _CATALOG_DATA is None:
        try:
            import json
            from utils import premium_path as _premium_path
            path = _premium_path("premium_catalog.json")
            with open(path, encoding="utf-8") as fh:
                _CATALOG_DATA = json.load(fh)
        except Exception:
            _CATALOG_DATA = {"sections": []}
    return _CATALOG_DATA


def premium_catalog_stats() -> dict:
    d = _catalog_data()
    sections = d.get("sections", []) if isinstance(d, dict) else []
    return {"sections": len(sections),
            "items": sum(int(s.get("count") or 0) for s in sections)}


def reload_premium() -> dict:
    """Fresh re-read of premium_faces.json AND premium_catalog.json."""
    global _CATALOG_DATA, _CATALOG_FACE_ID, _CATALOG_FACE_BY_ID
    from utils import reload_premium_catalog
    faces = reload_premium_catalog()
    _CATALOG_DATA = None
    _CATALOG_FACE_ID = None        # the face→id table is rebuilt on demand
    _CATALOG_FACE_BY_ID = None     # and so is the id→face table
    stats = premium_catalog_stats()
    return {"faces": faces.get("faces", 0), **stats}


# ============================================================
#  "Next Emoji" — one fresh Premium face per button, category-wise
# ============================================================
# Which catalog section each button draws its fresh face from. Money
# buttons keep getting money pictures and system controls keep getting
# interface symbols — the set changes, the meaning never does.
_NEXT_EMOJI_CATS = {
    "orders":    [26, 54, 51],
    "deposits":  [10, 52, 23],
    "fix":       [55, 53, 26],
    "cats_head": [16, 54, 4],
    "prod_head": [68, 54, 4],
    "proxy":     [53, 29, 54],
    "biz_head":  [47, 23, 54],
    "users":     [47, 54, 16],
    "top":       [12, 26, 54],
    "broadcast": [55, 38, 54],
    "settings":  [16, 38, 54],
    "btnedit":   [38, 54, 16],
    "stats":     [23, 10, 54],
    "reload":    [54, 4, 38],
    "close":     [38, 54, 55],
    "m_store":   [68, 20, 2],
    "m_buy":     [68, 20, 2],
    "m_business": [47, 23, 68],
    "m_profile": [47, 54, 68],
    "m_deposit": [10, 52, 23],
    "m_history": [26, 54, 51],
    "m_refer":   [65, 14, 36],
    "m_proxy":   [53, 29, 68],
    "m_country": [68, 20, 2],
    "m_support": [55, 54, 26],
    "m_admin":   [16, 38, 54],
    "m_supadmin": [29, 54, 38],
    # ---- the customer's DEPOSIT screen ----
    # The money buttons keep getting money pictures, so a deposit button
    # never ends up with a cat on it.
    "dep_bkash": [10, 52, 23],
    "dep_nagad": [10, 52, 23],
    "dep_rocket": [10, 52, 23],
    "dep_usdt": [52, 10, 23],
    "dep_hist": [26, 54, 51],
    "dep_pgw": [10, 52, 23],
    "a_bot":     [16, 38, 54],
    "a_admins":  [47, 54, 16],
    "a_sections": [16, 51, 54],
    "a_pay":     [10, 52, 23],
    "a_db":      [68, 54, 4],
    "a_premium": [14, 22, 26],
    "a_bc":      [55, 38, 54],
    "a_maint":   [54, 55, 4],
    "a_forcejoin": [53, 55, 54],
    "a_history": [1, 26, 54],
}
_SYSTEM_CATS = [38, 54, 55, 51, 4]
_DEFAULT_CATS = [54, 16, 55, 4, 26]


def next_button_emojis() -> dict:
    """Give every button a fresh Premium face — category by category.

    EVERY button gets a new face — the deposit screen included, because
    the owner asked for the whole set to change at once. A deposit
    button's face lives in payment_methods_config (that is its ONE
    source), so it is written THERE — and its exact Premium picture goes
    to button_icons, exactly like every other button.

    Writes the overrides only — the CALLER saves (the web endpoint uses
    _fast_save(), the Telegram panel awaits db.save()), so one shared
    rule serves both panels and they can never drift apart.

    Returns {"changed": int, "skipped": int}.
    """
    pools = {}
    for s in _catalog_data().get("sections", []):
        try:
            num = int(s.get("num") or 0)
        except (TypeError, ValueError):
            continue
        pools[num] = [i for i in (s.get("items") or [])
                      if str(i.get("id") or "").strip()
                      and str(i.get("fallback") or "").strip()]
    # ONE reference to the settings dict: the db.settings property reloads
    # the database on every access, so two reads could be two different
    # dicts and the write would land in a detached one.
    settings = db.settings
    emojis = settings.get("button_emojis")
    emojis = dict(emojis) if isinstance(emojis, dict) else {}
    icons = settings.get("button_icons")
    icons = dict(icons) if isinstance(icons, dict) else {}
    pmc = settings.get("payment_methods_config")
    pmc = dict(pmc) if isinstance(pmc, dict) else {}
    changed, skipped = 0, 0
    for key in BUTTON_EDIT_ITEMS:
        if is_locked_logo(key):
            # A brand logo never changes — and if a previous run changed
            # it, the REAL logo (picture AND face) is put back right now.
            brand = BUTTON_EDIT_ITEMS.get(key) or {}
            emojis.pop(key, None)
            icons[key] = brand.get("icon", "")
            brand_face = str(brand.get("emoji") or "").strip()
            pmc_key = _deposit_pmc_key(key)
            if pmc_key and brand_face:
                row = pmc.get(pmc_key)
                if isinstance(row, dict):
                    row = dict(row)
                    row["emoji"] = brand_face
                    pmc[pmc_key] = row
            continue
        nums = _NEXT_EMOJI_CATS.get(key)
        if nums is None:
            nums = _SYSTEM_CATS if str(key).startswith("s_") else _DEFAULT_CATS
        pool = []
        for n in nums:
            pool.extend(pools.get(n) or [])
        if not pool:
            skipped += 1
            continue
        pick = random.choice(pool)
        face = _clip_face(str(pick.get("fallback") or ""), 8)
        eid = str(pick.get("id") or "").strip()
        if not face or not eid:
            skipped += 1
            continue
        # Both halves: the face the customer reads as text and the exact
        # Premium picture the button draws — always the same emoji.
        pmc_key = _deposit_pmc_key(key)
        if pmc_key:
            # A deposit button reads its face from Payment Methods, so
            # the new face goes THERE — one source, never two that can
            # drift apart (WYSIWYG).
            row = pmc.get(pmc_key)
            if isinstance(row, dict):
                row = dict(row)
                row["emoji"] = face
                pmc[pmc_key] = row
            else:
                # No Payment Methods row for this button (My Deposits,
                # the PGW button) — the normal override table is used.
                emojis[key] = face
        else:
            emojis[key] = face
        icons[key] = eid
        changed += 1
    settings["button_emojis"] = emojis
    settings["button_icons"] = icons
    if pmc:
        settings["payment_methods_config"] = pmc

    # ---- the MESSAGE faces ------------------------------------
    # The buttons are only half the shop: every message carries emoji
    # too (the welcome, the order panel, the deposit instructions).
    # They are premiumised at send time, so a fresh mapping here
    # re-rolls the WHOLE shop in one press.
    msg_faces = _message_faces()
    if msg_faces:
        mapping = {}
        for face in msg_faces:
            eid = _fresh_face_id(face)
            if eid:
                mapping[face] = eid
        if mapping:
            settings["message_faces"] = mapping
            changed += len(mapping)

    return {"changed": changed, "skipped": skipped}


def _fresh_face_id(face: str) -> str:
    """A Premium picture for ``face`` that is NOT the one already used.

    Several ids can draw the SAME character (the catalog's fallback
    column maps many ids to one character). Re-rolling the shop means
    picking a DIFFERENT picture of the SAME character — so the message
    keeps its emoji but gets fresh artwork.

    When the character has only one picture, the shipped one is kept.
    """
    face = str(face or "").replace("\ufe0f", "").strip()
    if not face:
        return ""
    current = _catalog_face_id(face)
    same = _ids_for_face(face)
    if len(same) > 1:
        others = [i for i in same if i != current]
        if others:
            return random.choice(others)
    return current


def _ids_for_face(face: str) -> list:
    """Every Premium id that draws this character."""
    face = str(face or "").replace("\ufe0f", "").strip()
    if not face:
        return []
    out = []
    for sec in _catalog_data().get("sections", []):
        for it in sec.get("items", []):
            if str(it.get("fallback") or "").replace("\ufe0f", "").strip() == face:
                eid = str(it.get("id") or "").strip()
                if eid and eid not in out:
                    out.append(eid)
    return out


def _message_faces() -> list:
    """Every emoji face the shop can display.

    premium_faces.json IS the shop's face table: utils.premiumize()
    uses it to turn the emoji in EVERY message into Premium pictures.
    So re-rolling this table re-rolls the whole shop — every message of
    every module, not only the buttons.
    """
    faces = []
    try:
        import json as _json
        from utils import premium_path as _premium_path
        path = _premium_path("premium_faces.json")
        with open(path, encoding="utf-8") as fh:
            data = _json.load(fh)
        for face in data:
            f = str(face).replace("\ufe0f", "").strip()
            if f:
                faces.append(f)
    except Exception:
        return []
    return sorted(set(faces))


def _plain(text, style, callback_data):
    """Inline button with ONLY a colour style — verbatim text, no icon.

    The Button Editor and the catalog browser are PICKING screens: what
    the owner sees there is exactly the emoji they are choosing, so the
    animated pictures stay for the screens the customers see.
    """
    kw = {"callback_data": callback_data}
    st = safe_style(style)
    if st:
        kw["api_kwargs"] = {"style": st}
    return InlineKeyboardButton(str(text or ""), **kw)


def _editor_page_of(key: str) -> int:
    try:
        return list(BUTTON_EDIT_ITEMS).index(key) // BUTTON_EDIT_PAGE
    except ValueError:
        return 0


def premium_categories_view(key: str, page: int = 0):
    """One page of the ✨ category picker, 2 categories per row."""
    item = BUTTON_EDIT_ITEMS.get(key) or {}
    title = str(item.get("title") or key)
    sections = _catalog_data().get("sections", [])
    per = EMOJI_CATS_PER_PAGE
    pages = max(1, (len(sections) + per - 1) // per)
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 0
    page = max(0, min(page, pages - 1))

    rows = []
    chunk = sections[page * per:(page + 1) * per]
    for i in range(0, len(chunk), 2):
        row = []
        for s in chunk[i:i + 2]:
            num = int(s.get("num") or 0)
            # English first — the catalog's own name came from a Russian
            # source file and the owner wants everything in English.
            name = str(s.get("name_en") or s.get("name") or "")[:22].strip()
            count = int(s.get("count") or len(s.get("items") or []))
            row.append(_plain(f"{num}. {name} ({count})", B,
                              f"bec:{key}:{num}:0"))
        rows.append(row)
    nav = []
    if page > 0:
        nav.append(_plain("◀️ Previous", B, f"bel:{key}:{page - 1}"))
    nav.append(_plain(f"📄 {page + 1}/{pages}", B, "noop"))
    if page < pages - 1:
        nav.append(_plain("▶️ Next", G, f"bel:{key}:{page + 1}"))
    rows.append(nav)
    rows.append([ib("↩ Back to Editor", B, ICON["back"],
                    callback_data=f"be:{_editor_page_of(key)}")])
    total = premium_catalog_stats()["items"]
    text = (
        f"✨ *Premium Emoji — {title}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Pick a category — {len(sections)} categories, {total} Premium emojis.\n"
        "Every picture Telegram draws as a Premium animated emoji.\n\n"
        "Tap a category, then tap any emoji you like on the next screen."
    )
    return text, InlineKeyboardMarkup(rows)


def premium_grid_view(key: str, cat_num: int, page: int = 0):
    """One page of the chosen category — tap a face to apply it."""
    item = BUTTON_EDIT_ITEMS.get(key) or {}
    title = str(item.get("title") or key)
    try:
        cat_num = int(cat_num)
    except (TypeError, ValueError):
        cat_num = 1
    section = next((s for s in _catalog_data().get("sections", [])
                    if int(s.get("num") or 0) == cat_num), None)
    if not section:
        return premium_categories_view(key, 0)
    section_name = str(section.get("name_en") or section.get("name")
                       or f"Section {cat_num}")
    items = section.get("items") or []
    pages = max(1, (len(items) + EMOJI_PAGE_SIZE - 1) // EMOJI_PAGE_SIZE)
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 0
    page = max(0, min(page, pages - 1))

    rows = []
    chunk = items[page * EMOJI_PAGE_SIZE:(page + 1) * EMOJI_PAGE_SIZE]
    for i in range(0, len(chunk), EMOJI_GRID_COLS):
        rows.append([
            _plain(str(it.get("fallback") or "▪️"), B,
                   f"beset:{key}:{it.get('id')}")
            for it in chunk[i:i + EMOJI_GRID_COLS]
        ])
    nav = []
    if page > 0:
        nav.append(_plain("◀️", B, f"bec:{key}:{cat_num}:{page - 1}"))
    nav.append(_plain(f"📄 {page + 1}/{pages}", B, "noop"))
    if page < pages - 1:
        nav.append(_plain("▶️", G, f"bec:{key}:{cat_num}:{page + 1}"))
    rows.append(nav)
    rows.append([
        ib("📂 Categories", B, ICON["foldertab"], callback_data=f"bel:{key}:0"),
        ib("↩ Editor", B, ICON["back"], callback_data=f"be:{_editor_page_of(key)}"),
    ])
    text = (
        f"✨ *{section_name}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Setting the ✨ icon for *{title}*.\n"
        f"{len(items)} Premium emojis in this category — tap one.\n"
        "(The emoji you picked here rides this button; the old icon is gone "
        "the moment you pick a new one.)"
    )
    return text, InlineKeyboardMarkup(rows)


def premium_assigned_view(key: str):
    """Confirmation screen right after a face was picked in the browser."""
    item = BUTTON_EDIT_ITEMS.get(key) or {}
    title = str(item.get("title") or key)
    rows = [
        [ib("✨ Pick another Premium Emoji", B, ICON["star"],
            callback_data=f"bel:{key}:0")],
        [ib("↩ Back to Editor", B, ICON["back"],
            callback_data=f"be:{_editor_page_of(key)}")],
    ]
    own = (db.settings.get("button_icons") or {}) if isinstance(db.settings.get("button_icons"), dict) else {}
    eid = str(own.get(key, ""))
    text = (
        f"✅ *{title}*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"This button now carries the Premium emoji you picked"
        + (f" (`{eid}`)." if eid else ".")
        + "\nTelegram needs no restart — the new picture rides the next button."
    )
    return text, InlineKeyboardMarkup(rows)


def _editor_group(key: str) -> str:
    """Which group this button belongs to (same buckets as the web)."""
    if str(key).startswith("dep_"):
        return "💳 Deposit & Payment"
    if str(key).startswith("m_"):
        return "🛒 User Menu"
    if str(key).startswith("s_"):
        return "⌨️ System"
    return "🛠 Admin Panel"


def button_editor_view(page: int = 0):
    """(text, markup) for the 🔘 Button Editor screen."""
    keys = list(BUTTON_EDIT_ITEMS)
    pages = max(1, (len(keys) + BUTTON_EDIT_PAGE - 1) // BUTTON_EDIT_PAGE)
    try:
        page = int(page or 0)
    except (TypeError, ValueError):
        page = 0
    page = max(0, min(page, pages - 1))
    chunk = keys[page * BUTTON_EDIT_PAGE:(page + 1) * BUTTON_EDIT_PAGE]

    rows = []
    # One-tap Premium refresh, exactly where he can see the result —
    # and "Next Emoji" beside it: a fresh category-wise face for every
    # button at once (deposit buttons are left alone on purpose).
    rows.append([
        ib("🔄 Update Premium Emojis", G, ICON["reload"],
           callback_data="berefresh"),
        ib("✨ Next Emoji", B, ICON["star"], callback_data="benext"),
    ])
    group = None
    for i in range(0, len(chunk), 2):
        pair = chunk[i:i + 2]
        head = _editor_group(pair[0])
        if head != group:
            group = head
            rows.append([_plain(head, G, "noop")])
        row = []
        for key in pair:
            kg = _editor_group(key)
            if kg != group:
                # A page can straddle two groups: close the old row and
                # open the new header right here, never lose one.
                if row:
                    rows.append(row)
                group = kg
                rows.append([_plain(group, G, "noop")])
                row = []
            face = button_emoji(key) or "•"
            title = BUTTON_EDIT_ITEMS[key]["title"]
            row.append(_plain(f"{face} {title}"[:40], B,
                              f"be:{key}"))
            row.append(ib("✨", B, ICON["star"],
                          callback_data=f"bel:{key}:0"))
        if row:
            rows.append(row)
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(ib("◀️ Previous", B, ICON["prev"], callback_data=f"be:{page - 1}"))
        nav.append(ib(f"📄 {page + 1}/{pages}", B, ICON["file"],
                      callback_data="noop"))
        if page < pages - 1:
            nav.append(ib("▶️ Next", G, ICON["next"], callback_data=f"be:{page + 1}"))
        rows.append(nav)
    rows.append([
        ib("🧪 Test Premium icons", B, ICON["star"],
           callback_data="be:test"),
    ])
    rows.append([
        ib("♻️ Reset all emojis", R, ICON["trash"],
           callback_data="bereset"),
    ])
    rows.append([
        ib("↩ Back", B, ICON["back"], callback_data="ad:home"),
    ])
    stats = premium_catalog_stats()
    text = (
        "🔘 *Button Editor*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Every button carries Telegram's animated *Premium* icon.\n\n"
        "Tap any button below to change its emoji.\n"
        "• Send a new emoji / short text — max 8 characters, one line\n"
        "• Send the default emoji again to go back to the default\n\n"
        "✨ Each row has a ✨ button — pick ANY of the\n"
        f"{stats['items']} Premium emojis from {stats['sections']} categories, "
        "shown right here. No id-pasting needed.\n\n"
        "✨ *Next Emoji* gives EVERY button a fresh Premium face, "
        "category-wise — the deposit buttons too.\n"
        "🔄 *Update Premium Emojis* re-reads the catalog from the file, so "
        "new or replaced emojis are adopted at once.\n\n"
        "♻️ *Reset all emojis* takes everything back to the shipped "
        "default."
    )
    return text, InlineKeyboardMarkup(rows)


def admin_panel(stats: dict, currency: str, role: str = "owner") -> InlineKeyboardMarkup:
    """Main admin grid — dashboard row on top, then the owner's sections.

    Each section starts with a full-width header button; tapping the
    header opens that section's screen. Which sections appear is decided
    in Settings → 🧩 Section Manager.

    Helpers get the operational rows only — Users, Top Buyers, Broadcast,
    Business and Settings are not even rendered for them (defence in
    depth: the callback router refuses those actions too).
    """
    sec = _panel_sections()
    btn_map = {
        "orders": ib(
            f"{button_emoji('orders')} {button_label('orders')} ({stats['pending_orders']})",
            B, ICON["note"], key="orders", callback_data="ad:orders",
        ),
        "deposits": ib(
            f"{button_emoji('deposits')} {button_label('deposits')} ({stats['pending_deposits']})",
            G, ICON["card"], key="deposits", callback_data="ad:deposits",
        ),
    }
    if sec["categories"]:
        btn_map["cats_head"] = ib(
            head_label("cats_head"), B, ICON["foldertab"],
            key="cats_head", callback_data="ad:cats",
        )
    if sec["products"]:
        btn_map["prod_head"] = ib(
            head_label("prod_head"), B, ICON["box"],
            key="prod_head", callback_data="ad:products",
        )
    if role != "helper":
        btn_map.update({
            "users": ib(
                f"{button_emoji('users')} {button_label('users')}",
                B, ICON["user"], key="users", callback_data="ad:users",
            ),
            "top": ib(
                f"{button_emoji('top')} {button_label('top')}",
                G, ICON["star"], key="top", callback_data="ad:top",
            ),
            "broadcast": ib(
                f"{button_emoji('broadcast')} {button_label('broadcast')}",
                B, ICON["mega"], key="broadcast", callback_data="ad:broadcast",
            ),
            "settings": ib(
                f"{button_emoji('settings')} {button_label('settings')}",
                B, ICON["gear"], key="settings", callback_data="ad:settings",
            ),
            "btnedit": ib(
                f"{button_emoji('btnedit')} {button_label('btnedit')}",
                B, ICON["plus"], key="btnedit", callback_data="be",
            ),
            "emoji2code": ib("🎯 Emoji → Code", B, ICON["search"], callback_data="emoji2code"),
        })
    if sec["stats"]:
        btn_map["stats"] = ib(
            f"{button_emoji('stats')} {button_label('stats')}",
            B, ICON["graph"], key="stats", callback_data="ad:stats",
        )
        btn_map["reload"] = ib(
            f"{button_emoji('reload')} {button_label('reload')}",
            G, ICON["gear"], key="reload", callback_data="ad:reload",
        )
    btn_map["close"] = ib(
        f"{button_emoji('close')} {button_label('close')}",
        R, ICON["no"], key="close", callback_data="ad:close",
    )

    default_rows = _ADMIN_HOME_DEFAULT_ROWS
    layout_rows = _layout_rows_for("admin_home", default_rows, {
        k for row in default_rows for k in row
    })

    rows = []
    fix_inserted = False
    for key_row in layout_rows:
        built = [btn_map[k] for k in key_row if k in btn_map]
        if built:
            rows.append(built)
        if not fix_inserted and stats.get("stuck_deposits") and (
            "orders" in key_row or "deposits" in key_row
        ):
            rows.append([
                ib(
                    f"{button_emoji('fix')} {button_label('fix')} ({stats['stuck_deposits']})",
                    R, ICON["warn"], key="fix", callback_data="ad:fix",
                )
            ])
            fix_inserted = True
    if stats.get("stuck_deposits") and not fix_inserted:
        rows.insert(min(1, len(rows)), [
            ib(
                f"{button_emoji('fix')} {button_label('fix')} ({stats['stuck_deposits']})",
                R, ICON["warn"], key="fix", callback_data="ad:fix",
            )
        ])
    return InlineKeyboardMarkup(rows)


def proxy_menu_kb(proxies: list) -> InlineKeyboardMarkup:
    """🧿 Proxy Manager — stats headline lives in the message text."""
    total = len(proxies or [])
    rows = [
        [
            ib("➕ Add proxy", G, ICON["plus"], callback_data="px:add"),
            ib("📄 Add from file", B, ICON["file"], callback_data="px:file"),
        ],
    ]
    if total:
        rows.append([
            ib("🔍 Check all", G, ICON["search"], callback_data="px:check"),
            ib("⚡ Only unchecked", B, ICON["rocket"], callback_data="px:checknew"),
        ])
        rows.append([
            ib("🗑 Clear the list", R, ICON["trash"], callback_data="px:clr"),
        ])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(rows)


def deposit_amount_label(d: dict) -> str:
    """1000.00, or 500/1000 when part of it has arrived."""
    claimed = d.get("claimed_amount") or d.get("amount", 0)
    paid = float(d.get("paid_amount", 0) or 0)
    if paid > 0 and float(claimed) - paid > 0.01:
        return f"{money(paid)}/{money(claimed)}"
    return money(claimed)


def admin_deposits(rows: list, view: str = "ad:deposits") -> InlineKeyboardMarkup:
    """Deposit queue for the admin panel.

    Each row is a "View screenshot" button (the admin must be able to see
    the payment proof BEFORE approving) followed by the actions that make
    sense for that status — including 🔓 Unblock, which is the only way
    out of a frozen/flagged deposit.
    """
    keys = []
    for d in rows[:20]:
        shot = "📸 View Screenshot" if d.get("photo") else "📸 No Screenshot"
        amount = deposit_amount_label(d)
        keys.append([
            ib(f"{shot} • {amount}", B, ICON["note"],
               callback_data=f"ds:{d['id']}"),
        ])
        status = d.get("status", "pending")
        paid = float(d.get("paid_amount", 0) or 0)
        if status == "approved":
            keys.append([
                ib(f"✅ Approved {money(d.get('amount', 0))}", G, ICON["ok"],
                   callback_data="noop"),
            ])
            continue
        if status == "blocked":
            keys.append([
                ib("🔓 Unblock", B, ICON["key"], callback_data=f"du:{d['id']}"),
                ib(f"✅ Force Approve {amount}", G, ICON["ok"],
                   callback_data=f"dp:{d['id']}"),
                ib("❌ Reject", R, ICON["no"], callback_data=f"dn:{d['id']}"),
            ])
            continue
        if status == "flagged":
            keys.append([
                ib("🔓 Unblock", B, ICON["key"], callback_data=f"du:{d['id']}"),
                ib(f"✅ Approve {amount}", G, ICON["ok"], callback_data=f"dp:{d['id']}"),
                ib("❌ Reject", R, ICON["no"], callback_data=f"dn:{d['id']}"),
            ])
            continue
        if status == "rejected" and d.get("flag_reason") == "fake_txid":
            # Auto-rejected for "no SMS ever matched" — a bet on silence,
            # not an admin decision. The way out is reopening it (a late
            # SMS can then settle it) or cancelling it for good; Approve
            # is refused by the backend until money is actually verified.
            keys.append([
                ib("🔓 Unblock (reopen)", B, ICON["key"],
                   callback_data=f"du:{d['id']}"),
                ib("❌ Reject", R, ICON["no"], callback_data=f"dn:{d['id']}"),
            ])
            continue
        keys.append([
            ib(f"✅ Approve {amount}", G, ICON["ok"], callback_data=f"dp:{d['id']}"),
            ib("❌ Reject", R, ICON["no"], callback_data=f"dn:{d['id']}"),
        ])
        # Part-paid deposit: the rest is still coming, so say so.
        if paid > 0:
            keys.append([
                ib("🧩 Wait for the rest", G, ICON["warn"],
                   callback_data="noop"),
            ])
    if not keys:
        keys = [[ib("✅ No deposits", G, ICON["ok"], callback_data="noop")]]
    keys.append([ib("🚨 Fix problems", B, ICON["warn"],
                   callback_data="ad:fix")])
    keys.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(keys)


def admin_fix_kb(rows: list) -> InlineKeyboardMarkup:
    """The "fix what is stuck" screen.

    Every stuck deposit gets a row of one-tap repairs: unblock it,
    approve what really arrived, or reject it. An admin never has to
    type an id to rescue a frozen deposit.
    """
    keys = []
    for d in rows[:20]:
        amount = deposit_amount_label(d)
        status = d.get("status", "pending")
        tag = {"flagged": "⚠️", "blocked": "⛔️"}.get(status, "🧩")
        keys.append([
            ib(f"{tag} {code_short(d.get('id', ''))} • {amount}", B, ICON["warn"],
               callback_data=f"ds:{d['id']}"),
        ])
        keys.append([
            ib("🔓 Unblock", B, ICON["key"], callback_data=f"du:{d['id']}"),
            ib(f"✅ Approve {amount}", G, ICON["ok"], callback_data=f"dp:{d['id']}"),
            ib("❌ Reject", R, ICON["no"], callback_data=f"dn:{d['id']}"),
        ])
    if not keys:
        keys = [[ib("✅ All good — no stuck deposits",
                    G, ICON["ok"], callback_data="noop")]]
    keys.append([ib("♻️ Fix everything", G, ICON["gear"], callback_data="dfa:all")])
    keys.append([ib("↩ Back", B, ICON["back"], callback_data="ad:deposits")])
    return InlineKeyboardMarkup(keys)


def code_short(value: str) -> str:
    """Last 6 chars of an id — fits a narrow button."""
    text = str(value or "")
    return text[-6:] if len(text) > 6 else text


def admin_orders(rows: list, switch_to: str = "ad:orders:done",
                 empty_text: str = "✅ No pending orders",
                 title: str = "") -> InlineKeyboardMarkup:
    """Order list.

    ``switch_to`` adds a toggle to the opposite list (pending ⇄ delivered)
    so auto-delivered sales stay visible even though they never sit in
    the pending queue.
    """
    keys = [
        [
            ib(
                f"🧾 {o['name'][:20]} x{o['qty']} • {money(o['total'])}",
                B, ICON["note"], callback_data=f"ov:{o['id']}",
            )
        ]
        for o in rows[:15]
    ]
    if not keys:
        keys = [[ib(empty_text, G, ICON["ok"], callback_data="noop")]]
    if switch_to:
        label = ("📜 History (Delivered)" if "done" in switch_to
                 else "🧾 Pending Orders")
        keys.append([ib(label, B, ICON["note"], callback_data=switch_to)])
    if title:
        keys.append([ib(title, B, ICON["back"], callback_data="ad:orders")])
    else:
        keys.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(keys)


def order_verify_kb(order_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [ib("✅ Approve & Deliver", G, ICON["ok"], callback_data=f"oa:{order_id}")],
        [ib("❌ Reject / Refund", R, ICON["no"], callback_data=f"or:{order_id}")],
        [ib("↩ Back", B, ICON["back"], callback_data="ad:orders")],
    ])


def admin_products(items: list, currency: str,
                   action_prefix: str = "pm",
                   owner: bool = False) -> InlineKeyboardMarkup:
    """Product list.

    action_prefix switches where a tap goes — the normal product screen
    (pm:) or an import target (sit: = add items from sheet to this one).

    ``owner`` adds the "🗑 Clear all products" button. The confirmation
    flow behind it lived in the admin panel all along, but NO button ever
    sent the callback, so the feature was unreachable. Only the Owner sees
    it ("ad:clr" is forbidden for a Helper Admin).
    """
    rows = []
    for p in items[:25]:
        _txt_e, _icon_e = _product_face(p)
        rows.append([
            ib(
                (f"{_txt_e} {p['name'][:22]}".strip() if _txt_e else p['name'][:22]) +
                (f" • {data_size_label(p)}" if data_size_label(p) else '') +
                f" • {money(p['price'])} • 📦{p.get('stock', 0)}",
                B, _icon_e or ICON["file"],
                callback_data=f"{action_prefix}:{p['id']}",
            )
        ])
    if not rows:
        rows = [[ib("➕ Add your first product", G, ICON["plus"],
                    callback_data="ad:addprod")]]
    # Always show Add Product button — not just when list is empty
    rows.append([ib("➕ Add Product", G, ICON["plus"],
                    callback_data="ad:addprod")])
    if owner:
        rows.append([ib("🗑 Clear all products", R, ICON["trash"],
                        callback_data="ad:clr")])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(rows)


def admin_categories(cats: list) -> InlineKeyboardMarkup:
    rows = [
        [
            ib(f"{'🟢' if c.get('on', True) else '🔴'} {c['emoji']} {c['name']}",
               G if c.get("on", True) else R, ICON["file"],
               callback_data=cb("ct:", c['id'])),
            ib("🗑 Delete", R, ICON["trash"], callback_data=cb("cd:", c['id'])),
        ]
        for c in cats
    ]
    rows.append([ib("➕ Add Category", G, ICON["plus"], callback_data="cadd")])
    if cats:
        rows.append([ib("🧨 Clear All Categories", R, ICON["trash"], callback_data="cd:all:ask")])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(rows)


def admin_category_pick(cats: list, action: str, new_cb: str = "") -> InlineKeyboardMarkup:
    """Category picker used by the Add Product wizard (and change-category).

    ``new_cb`` adds a "create new category" row — the wizard must never
    dead-end on a shop that has no categories yet.
    """
    rows = [
        [ib(f"{c['emoji']} {c['name']}", B, ICON["file"],
            callback_data=f"{action}:{c['id']}")]
        for c in cats
    ]
    if new_cb:
        rows.append([ib("➕ Create a new category", G, ICON["plus"],
                        callback_data=new_cb)])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(rows)


def admin_kind_pick(pid: int) -> InlineKeyboardMarkup:
    """Change the type of an existing product.

    Only the types of the product's OWN category are offered — a Proxy
    product must not be switchable into a VPN (owner asked).
    """
    from config import PRODUCT_KINDS, kinds_for_category

    product = db.product(pid) or {}
    rows = []
    for kind in kinds_for_category(product.get("cat", "")):
        info = PRODUCT_KINDS.get(kind) or {}
        label = str(info.get("label") or kind)
        icon = ICON.get(str(info.get("icon") or "file"), ICON["file"])
        style = G if kind in ("vpn", "proxy") else B
        rows.append([ib(label, style, icon, callback_data=f"k:{pid}:{kind}")])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data=f"pm:{pid}")])
    return InlineKeyboardMarkup(rows)


def wizard_kind_pick(cat_id: str = "") -> InlineKeyboardMarkup:
    """The product TYPES of ONE category (Add Product wizard, step 2).

    Only the types that belong to the picked category are offered:
    choosing "Proxy" must not show VPN or Meta AI (owner asked). A
    category the owner invented gets every type, so a new category can
    never dead-end the wizard.
    """
    from config import PRODUCT_KINDS, kinds_for_category

    rows = []
    for kind in kinds_for_category(cat_id):
        info = PRODUCT_KINDS.get(kind) or {}
        label = str(info.get("label") or kind)
        icon = ICON.get(str(info.get("icon") or "file"), ICON["file"])
        style = G if kind in ("vpn", "proxy") else B
        rows.append([ib(label, style, icon, callback_data=f"wk:{kind}")])
    rows.append([ib(CANCEL_TEXT, R, ICON["no"], callback_data="ad:cancel:home")])
    return InlineKeyboardMarkup(rows)


def admin_product_menu(pid: int) -> InlineKeyboardMarkup:
    product = db.product(pid)
    kind  = (product or {}).get("kind", "generic")
    stock = (product or {}).get("stock", 0)
    mode  = (product or {}).get("delivery_mode", "auto")
    rows = [
        [
            ib(f"{'⚡ Auto Delivery' if mode == 'auto' else '📋 Manual Delivery'}  ← toggle",
               G if mode == "auto" else B, ICON["gear"],
               callback_data=f"dtm:{pid}"),
        ],
        [
            ib("✏️ Rename", B, ICON["note"], callback_data=f"pr:{pid}:name"),
            ib("💵 Price", G, ICON["money"], callback_data=f"pr:{pid}:price"),
        ],
        [
            ib("🗒 Description", B, ICON["memo"], callback_data=f"pr:{pid}:desc"),
            ib("🎚 Change Category", B, ICON["file"], callback_data=f"pr:{pid}:cat"),
        ],
    ]
    # Proxy-only pack size ("100MB"/"1GB") — same feature as the web
    # form's Data Size row. Shown for proxy products (or anything that
    # already carries a size, so it can always be corrected/cleared).
    size_now = data_size_label(product)
    cat_id = str((product or {}).get("cat", ""))
    if kind == "proxy" or "proxy" in cat_id.lower() or size_now:
        rows.append([
            ib(f"📊 Data Size{(' • ' + size_now) if size_now else ''} (MB/GB)",
               B, ICON["num"], callback_data=f"pr:{pid}:size"),
        ])
    # Bulk Add & Clear Items buttons for all products
    rows.insert(1, [
        ib(f"📧 Bulk Add (paste/file) • {stock}", G, ICON["user"],
           callback_data=f"ba:{pid}:{kind}"),
    ])
    rows.append([
        ib("🗑 Clear All Items", R, ICON["trash"], callback_data=f"clr:ask:{pid}"),
    ])
    rows.append([ib("❌ Delete Product", R, ICON["no"], callback_data=f"pd:{pid}")])
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="ad:products")])
    return InlineKeyboardMarkup(rows)


def admin_user_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            ib("➕ Balance +", G, ICON["plus"], callback_data=f"ub:{uid}:give"),
            ib("➖ Balance -", R, ICON["minus"], callback_data=f"ub:{uid}:take"),
        ],
        [
            ib("⛔️ Block", R, ICON["no"], callback_data=f"ub:{uid}:block"),
            ib("✅ Unblock", G, ICON["ok"], callback_data=f"ub:{uid}:unblock"),
        ],
        [ib("↩ Back", B, ICON["back"], callback_data="ad:users")],
    ])


# Users screen filters: key -> button label
USER_FILTER_LABELS = {
    "all": "📋 All",
    "buyers": "💰 Buyers",
    "blocked": "⛔️ Blocked",
}


def admin_users_kb(users: list, page: int, pages: int,
                   flt: str = "all") -> InlineKeyboardMarkup:
    """Paginated users list.

    With a few dozen users the old flat list was already long; with
    hundreds it was useless — you could only ever see the newest 10 with
    no way to reach anyone else. This grid pages through EVERY user and
    adds filters + search so any account can be reached in two taps.
    """
    grid = []
    for u in users:
        name = (u.get("name") or str(u.get("id", "")))[:18]
        badge = " ⛔️" if u.get("blocked") else ""
        grid.append([
            ib(f"👤 {name} • {money(u.get('balance', 0))}{badge}",
               R if u.get("blocked") else B, ICON["user"],
               callback_data=f"au:{u['id']}"),
        ])
    if not grid:
        grid = [[ib("🔍 No users found", B, ICON["search"], callback_data="noop")]]

    # ---- pagination row ----
    nav = []
    if page > 1:
        nav.append(ib("◀️ Prev", B, ICON["prev"], callback_data=f"ad:users:{page - 1}:{flt}"))
    nav.append(ib(f"📄 {page}/{pages}", B, ICON["file"], callback_data="noop"))
    if page < pages:
        nav.append(ib("▶️ Next", G, ICON["next"], callback_data=f"ad:users:{page + 1}:{flt}"))
    grid.append(nav)

    # ---- filters ----
    filters = []
    for key, label in USER_FILTER_LABELS.items():
        if key == flt:
            continue
        filters.append(ib(label, G if key == "all" else B, ICON["search"],
                          callback_data=f"ad:users:1:{key}"))
    grid.append(filters)

    grid.append([
        ib("🔍 Search User", G, ICON["search"], callback_data="ad:usearch"),
        ib("↩ Back", B, ICON["back"], callback_data="ad:home"),
    ])
    return InlineKeyboardMarkup(grid)


def back_home() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[ib("🏠 Admin Home", B, ICON["back"], callback_data="ad:home")]]
    )


# ===============================================================
#  SETTINGS SECTIONS (TASK 2)
# ===============================================================
def _edit_btn(key: str, label: str, style: str, cb: str, ico: str):
    """A button the Button Editor owns: face + name + icon all come from
    the editor (or from Payment Methods for a ``dep_*`` key), so the
    Telegram screen and the web editor can never drift apart.
    """
    face = button_emoji(key)
    name = button_label(key, label)
    text = (f"{face} {name}".strip() if not str(face).isdigit() else name)
    return ib(text, style, ico, key=key, callback_data=cb)


def settings_sections_kb(is_owner: bool = False) -> InlineKeyboardMarkup:
    """Main settings menu with sections."""
    # The owner works from BOTH admin panels (the PC web panel and the
    # phone), so every management section stays available in Telegram
    # too - one desk each, never a crippled one.
    btn_map = {}
    if is_owner:
        btn_map["a_bot"] = _edit_btn("a_bot", "Bot Control", B, "ad:set:bot", ICON["gear"])
        btn_map["a_admins"] = _edit_btn("a_admins", "Admin Management", B, "ad:set:admins", ICON["user"])
        btn_map["a_sections"] = _edit_btn("a_sections", "Section Manager", B, "ad:sections", ICON["file"])
    btn_map["a_pay"] = _edit_btn("a_pay", "Payment Management", G, "ad:set:pay", ICON["card"])
    btn_map["biz_head"] = ib(
        f"{button_emoji('biz_head')} {button_label('biz_head', 'Business Management')}",
        G, ICON["graph"], key="biz_head", callback_data="ad:set:business",
    )
    btn_map["a_db"] = _edit_btn("a_db", "Database Management", B, "ad:set:db", ICON["file"])
    btn_map["a_premium"] = _edit_btn("a_premium", "Premium Management", G, "ad:set:premium", ICON["star"])
    btn_map["a_bc"] = _edit_btn("a_bc", "Broadcast Control", B, "ad:broadcast", ICON["mega"])
    btn_map["a_maint"] = _edit_btn(
        "a_maint", "Maintenance",
        R if db.settings.get("maintenance") else G,
        "ad:set:maint", ICON["wrench"],
    )
    layout_rows = _layout_rows_for("admin_settings", _ADMIN_SETTINGS_DEFAULT_ROWS, {
        k for row in _ADMIN_SETTINGS_DEFAULT_ROWS for k in row
    })
    rows = []
    for key_row in layout_rows:
        built = [btn_map[k] for k in key_row if k in btn_map]
        if built:
            rows.append(built)
    rows.append([ib("↩ Back", B, ICON["back"], callback_data="ad:home")])
    return InlineKeyboardMarkup(rows)


def sections_mgmt_kb(settings: dict) -> InlineKeyboardMarkup:
    """🧩 Section Manager — which home-screen sections stay visible.

    Settings and Close are deliberately NOT toggleable: hiding them
    would leave the owner with no way back into this screen.
    """
    sec = settings.get("panel_sections") or {}
    labels = (
        ("categories", "🗂 Categories"),
        ("products",   "📦 Products"),
        ("business",   "💼 Business"),
        ("users",      "👥 Users / Broadcast"),
        ("stats",      "📊 Statistics"),
    )
    rows = []
    for key, name in labels:
        on = bool(sec.get(key, True))
        rows.append([
            ib(f"{name} — {'✅ ON' if on else '❌ OFF'}",
               G if on else R, ICON["gear"], callback_data=f"ad:sec:{key}"),
        ])
    rows.append([ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")])
    return InlineKeyboardMarkup(rows)


def bot_control_kb(settings: dict) -> InlineKeyboardMarkup:
    """🤖 Bot Control — the Telegram panel keeps its own desk.

    The web panel has its own Settings for the same things, but the
    owner works from his phone too: BOTH admin panels must be able to
    control the shop on their own.
    """
    fj_channels = settings.get("force_join_channels", [])
    btn_map = {
        "bc_token": ib("🤖 Bot Token", B, ICON["key"], callback_data="st:bot_token:bot"),
        "bc_name": ib("📛 Bot Name", B, ICON["note"], callback_data="st:bot_name:bot"),
        "bc_welcome": ib("👋 Welcome Text", B, ICON["mega"], callback_data="st:welcome:bot"),
        "a_history": _edit_btn("a_history", "History (Public)", B, "st:history_channel:bot", ICON["mega"]),
        "bc_admin_username": ib("👤 Admin Username (Support)", B, ICON["user"], callback_data="st:admin_username:bot"),
        "a_forcejoin": _edit_btn("a_forcejoin", f"Force Join ({len(fj_channels)})", B, "fjm:list", ICON["mega"]),
    }
    layout_rows = _layout_rows_for(
        "admin_bot_control",
        _ADMIN_BOT_CONTROL_DEFAULT_ROWS,
        {k for r in _ADMIN_BOT_CONTROL_DEFAULT_ROWS for k in r},
    )
    rows = []
    for key_row in layout_rows:
        built = [btn_map[k] for k in key_row if k in btn_map]
        if built:
            rows.append(built)
    rows.append([ib("↰ Back", B, ICON["back"], callback_data="ad:settings")])
    return InlineKeyboardMarkup(rows)


def force_join_list_kb(channels: list) -> InlineKeyboardMarkup:
    """The force-join channel list (Telegram panel).

    Every entry is a hard Force now — "Optional Join" is gone (the owner:
    a customer had no reason to join an optional channel, so they simply
    walked past it). Each row shows whether it is a channel or a group.
    """
    rows = []
    for i, ch in enumerate(channels):
        kind = str((ch or {}).get("kind") or "channel").lower()
        is_group = kind == "group"
        face = "👥" if is_group else "📢"
        badge = "Group" if is_group else "Channel"
        rows.append([
            ib(f"{face} @{ch['username']} • {badge}", B,
               ICON["people"] if is_group else ICON["mega"],
               callback_data=f"fjm:info:{i}"),
        ])
        rows.append([
            ib("🗑 Delete", R, ICON["trash"], callback_data=f"fjm:rm:{i}"),
        ])
    rows.append([ib("➕ Add Channel", G, ICON["plus"], callback_data="fjm:add")])
    if channels:
        rows.append([ib("🧹 Clear All", R, ICON["trash"], callback_data="fjm:clear")])
    rows.append([ib("↰ Bot Control", B, ICON["back"], callback_data="ad:set:bot")])
    return InlineKeyboardMarkup(rows)


def force_join_kind_kb() -> InlineKeyboardMarkup:
    """Channel or group? (the owner picks — a group gets its own icon).

    Both are forced the same way: the customer must join before the bot
    works. The difference is only how the join button looks.
    """
    return InlineKeyboardMarkup([
        [ib("📢 Channel", B, ICON["mega"], callback_data="fjm:kind:channel")],
        [ib("👥 Group", B, ICON["people"], callback_data="fjm:kind:group")],
        [ib("🛑 Cancel", R, ICON["no"], callback_data="ad:cancel:fjm")],
    ])


def payment_mgmt_kb(settings: dict) -> InlineKeyboardMarkup:
    pmc = settings.get("payment_methods_config", {})
    rows = [
        # Minimum deposit sits here (not buried in Bot Control): it is a
        # PAYMENT rule, and the admin must be able to raise/lower it any
        # time — the deposit screen, the deposit validation and the Mini
        # App all read this value live.
        [ib(
            f"💵 Min Deposit: {money(settings.get('min_deposit', 0))} {db.currency}",
            G, ICON["money"], callback_data="st:min_deposit:pay",
        )],
        # The currency the minimum above is expressed in — editable right
        # here beside it, exactly like the web Payment tab's two controls.
        [ib(
            f"💱 Currency: {db.currency}",
            G, ICON["cash"], callback_data="st:currency:pay",
        )],
        # 💱 Dollar rate: TK per 1 USD. bKash / Nagad / Rocket take taka
        # and are converted by it before the USDT balance grows — a bKash
        # payment of the rate itself is credited as $1, never $rate.
        [ib(
            f"💰 Dollar Rate: $1 = {money(dollar_rate())} TK",
            G, ICON["money"], callback_data="st:dollar_rate:pay",
        )],
    ]
    for key, info in pmc.items():
        on = info.get("on", True)
        emoji = info.get("emoji", "💳")
        name = info.get("name", key)
        # 💱 What money this method takes: shown right on the row, one tap
        # flips it. BD = taka (converted by the rate), USD = shop currency.
        is_bdt = str(info.get("currency") or "USD").upper() == "BDT"
        rows.append([
            ib(
                f"{emoji} {name} {'✅' if on else '❌'}",
                G if on else R, ICON["card"],
                callback_data=cb("ptm:", key),
            ),
            ib("✏️ Edit", B, ICON["edit"], callback_data=cb("pen:", key)),
            ib(f"💱 {'TK' if is_bdt else 'USD'}",
               B, ICON["cash"], callback_data=cb("pcrc:", key)),
            ib("🗒 Note", B, ICON["memo"], callback_data=cb("pnt:", key)),
            ib("🗑 Delete", R, ICON["trash"], callback_data=cb("pmd:", key)),
        ])
    rows.append([ib("➕ New Payment Method", G, ICON["plus"], callback_data="pmn")])
    # 🔔 Auto Payment gateways — which wallets can confirm a payment on
    # their own. The owner sees the state right here instead of having
    # to remember which one is set up.
    try:
        from payments.gateways import gateway_status
        gws = gateway_status()
    except Exception:
        gws = []
    if gws:
        ready = [g for g in gws if g.get("configured")]
        rows.append([
            ib(f"🔔 Auto Payment Gateways ({len(ready)}/{len(gws)} ready)",
               G if ready else B, ICON["mega"], callback_data="gwl:list"),
        ])
    rows.append([ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")])
    return InlineKeyboardMarkup(rows)


def business_mgmt_kb(settings: dict) -> InlineKeyboardMarkup:
    on = bool(settings.get("business_enabled", True))
    try:
        min_q = int(float(settings.get("business_min_qty", 1000)))
    except (TypeError, ValueError):
        min_q = 1000
    try:
        disc = float(settings.get("business_discount", 10))
    except (TypeError, ValueError):
        disc = 10.0
    packs = settings.get("business_packs", [1000, 2000, 3000, 10000])
    try:
        packs_txt = ", ".join(str(int(p)) for p in packs)
    except (TypeError, ValueError):
        packs_txt = "1000, 2000, 3000, 10000"
    return InlineKeyboardMarkup([
        [ib(f"{'🟢 Business ON' if on else '🔴 Business OFF'} — Toggle",
            G if on else R, ICON["gear"], callback_data="biz:toggle")],
        [ib(f"📦 Min Qty: {min_q}", B, ICON["num"], callback_data="biz:min")],
        [ib(f"🎉 Discount: {disc:.0f}% OFF", G, ICON["star"], callback_data="biz:disc")],
        [ib(f"📋 Packs: {packs_txt}", B, ICON["note"], callback_data="biz:packs")],
        [ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")],
    ])


def db_mgmt_kb(is_owner: bool = True) -> InlineKeyboardMarkup:
    """Database management.

    The factory-reset button is destructive, so it is only rendered for
    the owner. A sub-admin gets a locked label instead of a button that
    would only say "owner only" when pressed.
    """
    btn_map = {
        "db_stats": ib("📊 Statistics", B, ICON["graph"], callback_data="db:stats"),
        "db_export": ib("📤 Export DB", G, ICON["upload"], callback_data="db:export"),
        "db_import": ib("📥 Import DB", B, ICON["file"], callback_data="db:import"),
        "db_backup": ib("☁️ Auto Backup", G, ICON["link"], callback_data="bk"),
        "db_mysql": ib("🗄️ MySQL Connect", G, ICON["gear"], callback_data="ad:set:db:mysql"),
        "db_clrorders": ib("🗑 Clear Orders", R, ICON["trash"], callback_data="db:clrorders"),
        "db_clrusers": ib("⚠️ Clear Users", R, ICON["warn"], callback_data="db:clrusers"),
        "db_factory": (
            ib("🧨 Full Database Clear", R, ICON["warn"], callback_data="db:factory")
            if is_owner else
            ib("🔒 Full Clear (Owner only)", B, ICON["lock_closed"], callback_data="db:factory")
        ),
    }
    layout_rows = _layout_rows_for(
        "admin_db_mgmt",
        _ADMIN_DB_MGMT_DEFAULT_ROWS,
        {k for r in _ADMIN_DB_MGMT_DEFAULT_ROWS for k in r},
    )
    rows = []
    for key_row in layout_rows:
        built = [btn_map[k] for k in key_row if k in btn_map]
        if built:
            rows.append(built)
    rows.append([ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")])
    return InlineKeyboardMarkup(rows)


def backup_mgmt_kb(db) -> InlineKeyboardMarkup:
    """☁️ Auto Backup centre (owner only — enforced by the router too).

    One screen for everything the owner asked for: where backups go,
    how often, how many copies to keep, run-now and one-tap restore.
    """
    from backups import backup_settings
    cfg = backup_settings(db)
    rows = [
        [ib(("🟢 Auto Backup: ON" if cfg["enabled"] else "🔴 Auto Backup: OFF"),
            G if cfg["enabled"] else R, ICON["ok"] if cfg["enabled"] else ICON["no"],
            callback_data="bk:tgl")],
        [ib(("📤 Destination: " + cfg["chat"]) if cfg["chat"]
            else "📤 Destination: not set",
            B, ICON["link"], callback_data="bk:chat")],
        [ib(f"⏰ Interval: {cfg['interval_hours']}h", G, ICON["num"],
            callback_data="bk:int")],
        [ib(f"♻️ Keep last: {cfg['keep']} copies", G, ICON["file"],
            callback_data="bk:keep")],
        [ib("📤 Backup now", G, ICON["upload"], callback_data="bk:now")],
        [ib("📥 Restore latest", B, ICON["file"], callback_data="bk:res:latest")],
        [ib("📋 Backup history", B, ICON["graph"], callback_data="bk:hist")],
        [ib("↩ Database", B, ICON["back"], callback_data="ad:set:db")],
    ]
    return InlineKeyboardMarkup(rows)


def premium_mgmt_kb() -> InlineKeyboardMarkup:
    rows = []
    for key in ICON:
        rows.append([
            ib(f"🌟 {key}", B, ICON.get(key), callback_data=f"icn:{key}")
        ])
    rows.append([ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")])
    return InlineKeyboardMarkup(rows)


def maint_kb(settings: dict) -> InlineKeyboardMarkup:
    on = settings.get("maintenance", False)
    return InlineKeyboardMarkup([
        [
            ib(
                f"{'🔴 Maintenance ON' if on else '🟢 Maintenance OFF'} — Toggle",
                R if on else G, ICON["gear"],
                callback_data="stm",
            ),
        ],
        [ib("✏️ Maintenance Message", B, ICON["note"],
            callback_data="st:maintenance_text:maint")],
        [ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")],
    ])


def admin_mgmt_kb(admins: list, helpers: list = None) -> InlineKeyboardMarkup:
    rows = []
    for uid in admins:
        rows.append([
            ib(f"👤 {uid}", B, ICON["user"], callback_data=f"admu:{uid}"),
            ib("🗑 Remove", R, ICON["trash"], callback_data=f"rmadm:{uid}"),
        ])
    rows.append([ib("➕ Add Sub-Admin", G, ICON["plus"], callback_data="addadm")])
    rows.append([ib("👥 Helper Admins", B, ICON["people"], callback_data="noop")])
    for uid in (helpers or []):
        rows.append([
            ib(f"🤝 {uid}", G, ICON["user"], callback_data="noop"),
            ib("🗑 Remove", R, ICON["trash"], callback_data=f"rmhlp:{uid}"),
        ])
    rows.append([ib("➕ Add Helper", G, ICON["plus"], callback_data="addhlp")])
    rows.append([ib("↩ Settings", B, ICON["back"], callback_data="ad:settings")])
    return InlineKeyboardMarkup(rows)


def approval_kb(aid: str) -> InlineKeyboardMarkup:
    """Owner decision card for a helper clear/delete request."""
    return InlineKeyboardMarkup([
        [ib("✅ Approve", G, ICON["ok"], callback_data=f"ap:yes:{aid}")],
        [ib("❌ Reject", R, ICON["no"], callback_data=f"ap:no:{aid}")],
    ])


# ===============================================================
#  VISUAL BOT KEYBOARD LAYOUT BUILDER (Web Settings -> Buttons)
# ===============================================================
_USER_PROFILE_DEFAULT_ROWS = [
    ["u_promo"],
    ["u_home"],
]

_USER_DEPOSIT_DEFAULT_ROWS = [
    ["dep_hist"],
    ["u_back_main"],
]

_USER_PROXY_DEFAULT_ROWS = [
    ["px_open_app"],
    ["px_change_country", "u_back_main"],
]

_ADMIN_HOME_DEFAULT_ROWS = [
    ["orders", "deposits"],
    ["cats_head"],
    ["prod_head"],
    ["users", "top"],
    ["broadcast", "settings"],
    ["btnedit"],
    ["emoji2code"],
    ["stats", "reload"],
    ["close"],
]

_ADMIN_SETTINGS_DEFAULT_ROWS = [
    ["a_bot"],
    ["a_admins"],
    ["a_sections"],
    ["a_pay"],
    ["biz_head"],
    ["a_db"],
    ["a_premium"],
    ["a_bc"],
    ["a_maint"],
]

_ADMIN_BOT_CONTROL_DEFAULT_ROWS = [
    ["bc_token", "bc_name"],
    ["bc_welcome"],
    ["a_history"],
    ["bc_admin_username"],
    ["a_forcejoin"],
]

_ADMIN_DB_MGMT_DEFAULT_ROWS = [
    ["db_stats"],
    ["db_export"],
    ["db_import"],
    ["db_backup"],
    ["db_mysql"],
    ["db_clrorders"],
    ["db_clrusers"],
    ["db_factory"],
]

_LAYOUT_META = {
    "u_promo": {"label": "Promo Code", "emoji": "🎟️"},
    "u_home": {"label": "Back to Menu", "emoji": "🏠"},
    "u_back_main": {"label": "Back / Main Menu", "emoji": "↩"},
    "px_open_app": {"label": "Open Proxy Checker", "emoji": "⚡"},
    "px_change_country": {"label": "Change Country", "emoji": "🔄"},
    "emoji2code": {"label": "Emoji → Code", "emoji": "🎯"},
    "bc_token": {"label": "Bot Token", "emoji": "🤖"},
    "bc_name": {"label": "Bot Name", "emoji": "📛"},
    "bc_welcome": {"label": "Welcome Text", "emoji": "👋"},
    "bc_admin_username": {"label": "Admin Username (Support)", "emoji": "👤"},
    "db_stats": {"label": "Statistics", "emoji": "📊"},
    "db_export": {"label": "Export DB", "emoji": "📤"},
    "db_import": {"label": "Import DB", "emoji": "📥"},
    "db_backup": {"label": "Auto Backup", "emoji": "☁️"},
    "db_mysql": {"label": "MySQL Connect", "emoji": "🗄️"},
    "db_clrorders": {"label": "Clear Orders", "emoji": "🗑"},
    "db_clrusers": {"label": "Clear Users", "emoji": "⚠️"},
    "db_factory": {"label": "Full Database Clear", "emoji": "🧨"},
}

# Sync deleted/recovered visual buttons with legacy service toggles so Mini App
# and older handlers stay consistent automatically.
_SERVICE_SETTING_SYNC = {
    "m_business": "business_enabled",
    "m_refer": "referral_enabled",
    "m_proxy": "tools_proxy_enabled",
    "u_promo": "redeem_enabled",
}


def _custom_buttons_for(screen_id: str = "") -> list:
    raw = db.settings.get("custom_buttons")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        bid = str(item.get("id") or "").strip()
        if not bid:
            continue
        sid = str(item.get("screen_id") or "user_main").strip()
        if screen_id and sid != screen_id:
            continue
        out.append(item)
    return out


def match_custom_button(text: str):
    """Return active custom user_main button matching a Telegram reply keyboard tap."""
    t = str(text or "").strip()
    if not t:
        return None
    hidden_main = disabled_buttons_set("user_main")
    for item in _custom_buttons_for("user_main"):
        bid = str(item.get("id") or "").strip()
        if not item.get("on", True) or f"cust:{bid}" in hidden_main:
            continue
        em = str(item.get("emoji") or "").strip()
        lb = str(item.get("label") or "").strip()
        full = f"{em} {lb}".strip() if em else lb
        if t == full or (lb and t == lb):
            return item
    return None


def _layout_screen_specs() -> list:
    """Definitions for every static & dynamic screen configurable in the Visual Layout Builder."""
    user_styles = {
        key: style
        for row in MAIN_MENU
        for key, _lbl, style, _ico in row
    }
    user_defaults = [[key for key, _lbl, _s, _i in row] for row in MAIN_MENU]
    user_custom_items = {}
    user_custom_hidden = []
    for cb_item in _custom_buttons_for("user_main"):
        bid = str(cb_item.get("id") or "").strip()
        ckey = f"cust:{bid}"
        st = cb_item.get("style") if cb_item.get("style") in (G, B, R) else B
        em = str(cb_item.get("emoji") or "⭐").strip()
        lb = str(cb_item.get("label") or bid).strip()
        user_styles[ckey] = st
        user_defaults.append([ckey])
        user_custom_items[ckey] = {
            "label": lb,
            "emoji": em,
            "style": st,
            "custom": True,
            "custom_id": bid,
            "kind": str(cb_item.get("kind") or "reply"),
            "value": str(cb_item.get("value") or ""),
            "preview": {"text": lb, "icon": "", "icon_face": em, "mode": "plain"},
            "service_synced": True,
        }
        if not cb_item.get("on", True):
            user_custom_hidden.append(ckey)
    admin_home_styles = {
        "orders": B, "deposits": G, "cats_head": B, "prod_head": B,
        "users": B, "top": G, "broadcast": B, "settings": B,
        "btnedit": B, "emoji2code": B, "stats": B, "reload": G, "close": R,
    }
    admin_set_styles = {
        "a_bot": B, "a_admins": B, "a_sections": B, "a_pay": G,
        "biz_head": G, "a_db": B, "a_premium": G, "a_bc": B,
        "a_maint": R if db.settings.get("maintenance") else G,
    }

    # Dynamic Payment Methods for User -> Deposit
    pmc = db.settings.get("payment_methods_config") or {}
    dep_default_rows = []
    dep_styles = {"dep_hist": B, "u_back_main": B}
    dep_dynamic_items = {}
    dep_dynamic_hidden = []
    for idx, (mkey, mv) in enumerate(pmc.items()):
        if not isinstance(mv, dict):
            continue
        k = f"dep:{mkey}"
        style = DEPOSIT_COLORS[idx % len(DEPOSIT_COLORS)]
        dep_default_rows.append([k])
        dep_styles[k] = style
        raw_face = str(button_emoji(f"dep_{mkey}") or mv.get("emoji") or "💳").strip()
        face = "" if _is_emoji_id(raw_face) else raw_face
        lbl = str(button_label(f"dep_{mkey}", "") or mv.get("name") or mkey).strip()
        dep_dynamic_items[k] = {
            "label": lbl,
            "emoji": face or "💳",
            "style": style,
            "preview": {"text": lbl, "icon": "", "icon_face": face or "💳", "mode": "plain"},
            "service_synced": True,
        }
        if not mv.get("on", True):
            dep_dynamic_hidden.append(k)
    dep_default_rows.extend(_USER_DEPOSIT_DEFAULT_ROWS)

    # Dynamic Categories for User -> Buy Product & User -> Business
    cats = list(db.data.get("categories") or [])
    cat_default_rows = []
    cat_styles = {}
    cat_items = {}
    cat_hidden = []
    cat_children = {}
    sub_specs = []
    for idx, c in enumerate(cats):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        if not cid:
            continue
        ckey = f"cat:{cid}"
        style = CAT_COLORS[idx % len(CAT_COLORS)]
        cat_default_rows.append([ckey])
        cat_styles[ckey] = style
        raw_emoji = str(c.get("emoji") or "📁").strip()
        face = "" if _is_emoji_id(raw_emoji) else raw_emoji
        cname = str(c.get("name") or cid).strip()
        cat_items[ckey] = {
            "label": cname,
            "emoji": face or "📁",
            "style": style,
            "preview": {"text": cname, "icon": "", "icon_face": face or "📁", "mode": "plain"},
            "service_synced": True,
        }
        if c.get("on", True) is False:
            cat_hidden.append(ckey)

        subs = [s for s in (c.get("sub_categories") or []) if isinstance(s, dict) and str(s.get("id") or "").strip()]
        if subs:
            sub_screen_id = f"user_subcat:{cid}"
            cat_children[ckey] = sub_screen_id
            sub_rows = []
            sub_styles = {}
            sub_items = {}
            sub_hidden = []
            for sidx, s in enumerate(subs):
                sid = str(s.get("id") or "").strip()
                skey = f"sub:{cid}:{sid}"
                sstyle = CAT_COLORS[sidx % len(CAT_COLORS)]
                sub_rows.append([skey])
                sub_styles[skey] = sstyle
                s_raw = str(s.get("emoji") or "📁").strip()
                s_face = "" if _is_emoji_id(s_raw) else s_raw
                sname = str(s.get("name") or sid).strip()
                sub_items[skey] = {
                    "label": sname,
                    "emoji": s_face or "📁",
                    "style": sstyle,
                    "preview": {"text": sname, "icon": "", "icon_face": s_face or "📁", "mode": "plain"},
                    "service_synced": True,
                }
                if s.get("on", True) is False:
                    sub_hidden.append(skey)
            sub_specs.append({
                "id": sub_screen_id,
                "side": "user",
                "parent": "user_buy",
                "title": f"{cname} — Sub-Categories",
                "hint": f"Sub-category buttons inside '{cname}'. Drag to reorder or click ✕ to hide/show.",
                "default_rows": sub_rows,
                "styles": sub_styles,
                "dynamic_kind": "subcat",
                "cat_id": cid,
                "dynamic_items": sub_items,
                "dynamic_hidden": sub_hidden,
                "children": {},
            })

    specs = [
        {
            "id": "user_main",
            "side": "user",
            "parent": None,
            "title": "User Main Menu",
            "hint": "Persistent reply keyboard shown at the bottom of the user chat. Select a button & click Next to view its sub-buttons.",
            "default_rows": user_defaults,
            "styles": user_styles,
            "custom_items": user_custom_items,
            "custom_hidden": user_custom_hidden,
            "children": {
                "m_buy": "user_buy",
                "m_business": "user_business",
                "m_profile": "user_profile",
                "m_deposit": "user_deposit",
                "m_proxy": "user_proxy",
            },
        },
        {
            "id": "user_buy",
            "side": "user",
            "parent": "user_main",
            "title": "Buy Product — Categories",
            "hint": "Live categories from your store. Drag to reorder, click ✕ to hide/recover, or select a category & click Next for sub-categories.",
            "default_rows": cat_default_rows,
            "styles": cat_styles,
            "dynamic_kind": "category",
            "dynamic_items": cat_items,
            "dynamic_hidden": cat_hidden,
            "children": cat_children,
        },
        {
            "id": "user_business",
            "side": "user",
            "parent": "user_main",
            "title": "Business — Bulk Categories",
            "hint": "Categories shown under Business bulk shopping. Visibility syncs live with your store categories.",
            "default_rows": cat_default_rows,
            "styles": cat_styles,
            "dynamic_kind": "category",
            "dynamic_items": cat_items,
            "dynamic_hidden": cat_hidden,
            "children": cat_children,
        },
        {
            "id": "user_profile",
            "side": "user",
            "parent": "user_main",
            "title": "Profile Sub-Menu",
            "hint": "Inline buttons shown under the user Profile screen (including Promo Code redeem).",
            "default_rows": _USER_PROFILE_DEFAULT_ROWS,
            "styles": {"u_promo": G, "u_home": B},
            "children": {},
        },
        {
            "id": "user_deposit",
            "side": "user",
            "parent": "user_main",
            "title": "Deposit Screen",
            "hint": "Payment methods and footer actions on the Deposit screen. Visibility syncs live with Payment Methods.",
            "default_rows": dep_default_rows,
            "styles": dep_styles,
            "dynamic_kind": "deposit",
            "dynamic_items": dep_dynamic_items,
            "dynamic_hidden": dep_dynamic_hidden,
            "children": {},
        },
        {
            "id": "user_proxy",
            "side": "user",
            "parent": "user_main",
            "title": "Proxy Checker Sub-Menu",
            "hint": "Inline buttons inside the Proxy Checker & Tools screen.",
            "default_rows": _USER_PROXY_DEFAULT_ROWS,
            "styles": {"px_open_app": G, "px_change_country": B, "u_back_main": B},
            "children": {},
        },
        {
            "id": "admin_home",
            "side": "admin",
            "parent": None,
            "title": "Admin Home Panel",
            "hint": "Main inline keyboard grid inside the Telegram Admin Panel. Select Settings & click Next to open its sub-buttons.",
            "default_rows": _ADMIN_HOME_DEFAULT_ROWS,
            "styles": admin_home_styles,
            "children": {
                "settings": "admin_settings",
            },
        },
        {
            "id": "admin_settings",
            "side": "admin",
            "parent": "admin_home",
            "title": "Settings Sub-Menu",
            "hint": "Inline grid inside Settings of the Telegram Admin Panel. Select Bot Control or Database & click Next.",
            "default_rows": _ADMIN_SETTINGS_DEFAULT_ROWS,
            "styles": admin_set_styles,
            "children": {
                "a_bot": "admin_bot_control",
                "a_db": "admin_db_mgmt",
            },
        },
        {
            "id": "admin_bot_control",
            "side": "admin",
            "parent": "admin_settings",
            "title": "Bot Control Sub-Menu",
            "hint": "Buttons inside Settings → Bot Control in Telegram Admin Panel.",
            "default_rows": _ADMIN_BOT_CONTROL_DEFAULT_ROWS,
            "styles": {
                "bc_token": B, "bc_name": B, "bc_welcome": B,
                "a_history": B, "bc_admin_username": B, "a_forcejoin": B,
            },
            "children": {},
        },
        {
            "id": "admin_db_mgmt",
            "side": "admin",
            "parent": "admin_settings",
            "title": "Database Management Sub-Menu",
            "hint": "Buttons inside Settings → Database Management in Telegram Admin Panel.",
            "default_rows": _ADMIN_DB_MGMT_DEFAULT_ROWS,
            "styles": {
                "db_stats": B, "db_export": G, "db_import": B, "db_backup": G,
                "db_mysql": G, "db_clrorders": R, "db_clrusers": R, "db_factory": R,
            },
            "children": {},
        },
    ]
    specs.extend(sub_specs)
    return specs


def _hidden_keys_for(screen_id: str, allowed_keys: set) -> list:
    """Return list of intentionally deleted/hidden button keys for one screen."""
    raw = db.settings.get("keyboard_hidden")
    if not isinstance(raw, dict):
        return []
    vals = raw.get(screen_id)
    if not isinstance(vals, list):
        return []
    out = []
    seen = set()
    for k in vals:
        ks = str(k or "").strip()
        if ks in allowed_keys and ks not in seen:
            seen.add(ks)
            out.append(ks)
    return out


def disabled_buttons_set(screen_id: str = "") -> set:
    """All button keys currently deleted/disabled in the Visual Layout Builder."""
    raw = db.settings.get("keyboard_hidden")
    if not isinstance(raw, dict):
        return set()
    if screen_id:
        vals = raw.get(screen_id)
        return {str(k).strip() for k in vals if str(k).strip()} if isinstance(vals, list) else set()
    out = set()
    for vals in raw.values():
        if isinstance(vals, list):
            for k in vals:
                ks = str(k or "").strip()
                if ks:
                    out.add(ks)
    return out


def is_button_disabled(key: str, screen_id: str = "") -> bool:
    """True when a button (and its underlying service) is deleted/hidden."""
    ks = str(key or "").strip()
    if not ks:
        return False
    return ks in disabled_buttons_set(screen_id)


def _normalize_layout_rows(rows, allowed_keys: set, default_rows: list,
                           hidden_set: set = None) -> list:
    """Validate and deduplicate button rows, excluding hidden/deleted keys."""
    hidden_set = set(hidden_set or ())
    if not isinstance(rows, list):
        base = []
        for r in default_rows:
            cur = [k for k in r if k in allowed_keys and k not in hidden_set]
            if cur:
                base.append(cur)
        return base
    seen = set()
    clean = []
    for row in rows:
        if not isinstance(row, list):
            continue
        cur = []
        for k in row:
            ks = str(k or "").strip()
            if ks in allowed_keys and ks not in hidden_set and ks not in seen:
                seen.add(ks)
                cur.append(ks)
        if cur:
            clean.append(cur)
    # Append any newly introduced defaults that are NOT intentionally hidden
    for row in default_rows:
        missing = [k for k in row if k in allowed_keys and k not in hidden_set and k not in seen]
        for k in missing:
            seen.add(k)
        if missing:
            clean.append(missing)
    return clean


def _layout_rows_for(screen_id: str, default_rows: list, allowed_keys: set,
                     hidden_override: list = None) -> list:
    """Return active rows from db.settings['keyboard_layouts'] minus hidden keys."""
    hidden_set = set(hidden_override if hidden_override is not None else _hidden_keys_for(screen_id, allowed_keys))
    saved = db.settings.get("keyboard_layouts")
    if isinstance(saved, dict) and screen_id in saved:
        return _normalize_layout_rows(saved.get(screen_id), allowed_keys, default_rows, hidden_set)
    return _normalize_layout_rows(None, allowed_keys, default_rows, hidden_set)


def _layout_item_info(key: str, style: str, dynamic_items: dict = None) -> dict:
    if dynamic_items and key in dynamic_items:
        return dynamic_items[key]
    if key in BUTTON_EDIT_ITEMS:
        item = BUTTON_EDIT_ITEMS.get(key) or {}
        return {
            "label": button_label(key, item.get("label", key)),
            "emoji": button_emoji(key),
            "style": style,
            "preview": button_preview(key),
            "service_synced": key in _SERVICE_SETTING_SYNC,
        }
    meta = _LAYOUT_META.get(key) or {}
    emoji = meta.get("emoji", "")
    label = meta.get("label", key)
    return {
        "label": label,
        "emoji": emoji,
        "style": style,
        "preview": {"text": label, "icon": "", "icon_face": emoji, "mode": "plain"},
        "service_synced": key in _SERVICE_SETTING_SYNC,
    }


def _spec_hidden_keys(spec: dict, allowed: set) -> list:
    kind = spec.get("dynamic_kind")
    if kind in ("category", "subcat"):
        return [k for k in (spec.get("dynamic_hidden") or []) if k in allowed]
    if kind == "deposit":
        static_h = _hidden_keys_for(spec["id"], {k for k in allowed if not k.startswith("dep:")})
        dyn_h = [k for k in (spec.get("dynamic_hidden") or []) if k in allowed]
        out, seen = [], set()
        for k in dyn_h + static_h:
            if k not in seen:
                seen.add(k)
                out.append(k)
        return out
    base_h = _hidden_keys_for(spec["id"], allowed)
    cust_h = [k for k in (spec.get("custom_hidden") or []) if k in allowed]
    if not cust_h:
        return base_h
    out, seen = [], set()
    for k in base_h + cust_h:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def keyboard_layouts_payload() -> dict:
    """Payload for GET /admin/api/buttons and /admin/api/buttons/layout."""
    screens = []
    for spec in _layout_screen_specs():
        default_rows = spec["default_rows"]
        allowed = {k for r in default_rows for k in r}
        hidden = _spec_hidden_keys(spec, allowed)
        rows = _layout_rows_for(spec["id"], default_rows, allowed, hidden_override=hidden)
        dyn_items = dict(spec.get("dynamic_items") or {})
        dyn_items.update(spec.get("custom_items") or {})
        items = {}
        for k in sorted(allowed):
            items[k] = _layout_item_info(k, spec["styles"].get(k, B), dynamic_items=dyn_items)
        screens.append({
            "id": spec["id"],
            "side": spec["side"],
            "parent": spec.get("parent"),
            "children": dict(spec.get("children") or {}),
            "title": spec["title"],
            "hint": spec["hint"],
            "dynamic_kind": spec.get("dynamic_kind") or "",
            "cat_id": spec.get("cat_id") or "",
            "rows": rows,
            "hidden": hidden,
            "items": items,
        })
    return {"screens": screens}


def _persist_layouts_sync():
    """Persist settings mutations from a synchronous Flask request."""
    try:
        db._sync_save()
    except Exception:
        try:
            db._dump(db.data)
        except Exception:
            pass


def _sync_service_flags(settings: dict, hidden_list: list, active_set: set):
    hidden_set = set(hidden_list or ())
    for btn_key, setting_key in _SERVICE_SETTING_SYNC.items():
        if btn_key in hidden_set:
            settings[setting_key] = False
        elif btn_key in active_set:
            settings[setting_key] = True


def _apply_dynamic_visibility(spec: dict, hidden_set: set, active_set: set):
    kind = spec.get("dynamic_kind")
    if kind == "category":
        for c in (db.data.get("categories") or []):
            if not isinstance(c, dict):
                continue
            ckey = f"cat:{str(c.get('id') or '').strip()}"
            if ckey in hidden_set:
                c["on"] = False
            elif ckey in active_set:
                c["on"] = True
    elif kind == "subcat":
        target_cid = str(spec.get("cat_id") or "")
        for c in (db.data.get("categories") or []):
            if not isinstance(c, dict) or str(c.get("id") or "") != target_cid:
                continue
            for s in (c.get("sub_categories") or []):
                if not isinstance(s, dict):
                    continue
                skey = f"sub:{target_cid}:{str(s.get('id') or '').strip()}"
                if skey in hidden_set:
                    s["on"] = False
                elif skey in active_set:
                    s["on"] = True
    elif kind == "deposit":
        pmc = db.settings.get("payment_methods_config")
        if isinstance(pmc, dict):
            for mk, mv in pmc.items():
                if not isinstance(mv, dict):
                    continue
                dkey = f"dep:{mk}"
                if dkey in hidden_set:
                    mv["on"] = False
                elif dkey in active_set:
                    mv["on"] = True


def save_keyboard_layout(screen_id: str, rows: list, hidden: list = None) -> dict:
    """Validate and save one screen's active rows and hidden/deleted buttons."""
    specs = {s["id"]: s for s in _layout_screen_specs()}
    spec = specs.get(str(screen_id or "").strip())
    if not spec:
        raise ValueError(f"Unknown screen_id: {screen_id}")
    if not isinstance(rows, list):
        raise ValueError("rows must be a list of button-key rows")
    default_rows = spec["default_rows"]
    allowed = {k for r in default_rows for k in r}
    kind = spec.get("dynamic_kind")

    settings = db.settings
    all_hidden = settings.get("keyboard_hidden")
    all_hidden = dict(all_hidden) if isinstance(all_hidden, dict) else {}

    seen_rows = set()
    clean_rows = []
    for row in rows:
        if not isinstance(row, list):
            continue
        cur = []
        for k in row:
            ks = str(k or "").strip()
            if ks and ks not in allowed:
                raise ValueError(f"Unknown button key '{ks}' for screen '{spec['id']}'")
            if ks and ks not in seen_rows:
                seen_rows.add(ks)
                cur.append(ks)
        if cur:
            clean_rows.append(cur)

    if hidden is not None:
        if not isinstance(hidden, list):
            raise ValueError("hidden must be a list of button keys")
        clean_hidden = []
        seen_h = set()
        for k in hidden:
            ks = str(k or "").strip()
            if not ks:
                continue
            if ks not in allowed:
                raise ValueError(f"Unknown hidden button key '{ks}' for screen '{spec['id']}'")
            if ks not in seen_h and ks not in seen_rows:
                seen_h.add(ks)
                clean_hidden.append(ks)
    else:
        existing_h = _spec_hidden_keys(spec, allowed)
        clean_hidden = [k for k in existing_h if k not in seen_rows]

    hidden_set = set(clean_hidden)
    # Remove any hidden key from active rows just in case
    clean_rows = [[k for k in r if k not in hidden_set] for r in clean_rows]
    clean_rows = [r for r in clean_rows if r]
    if not clean_rows and not kind:
        raise ValueError("Layout must keep at least one active button")

    # Append any allowed keys that are neither in rows nor in hidden
    active_set = {k for r in clean_rows for k in r}
    for row in default_rows:
        missing = [k for k in row if k in allowed and k not in hidden_set and k not in active_set]
        for k in missing:
            active_set.add(k)
        if missing:
            clean_rows.append(missing)

    layouts = settings.get("keyboard_layouts")
    layouts = dict(layouts) if isinstance(layouts, dict) else {}
    layouts[spec["id"]] = clean_rows
    settings["keyboard_layouts"] = layouts

    if kind in ("category", "subcat"):
        _apply_dynamic_visibility(spec, hidden_set, active_set)
    elif kind == "deposit":
        _apply_dynamic_visibility(spec, hidden_set, active_set)
        static_hidden = [k for k in clean_hidden if not k.startswith("dep:")]
        if static_hidden:
            all_hidden[spec["id"]] = static_hidden
        else:
            all_hidden.pop(spec["id"], None)
        settings["keyboard_hidden"] = all_hidden
    else:
        if clean_hidden:
            all_hidden[spec["id"]] = clean_hidden
        else:
            all_hidden.pop(spec["id"], None)
        settings["keyboard_hidden"] = all_hidden
        _sync_service_flags(settings, clean_hidden, active_set)
        # Keep custom_buttons on/off flag in sync with hidden tray
        cust_list = settings.get("custom_buttons")
        if isinstance(cust_list, list):
            for cb_item in cust_list:
                if isinstance(cb_item, dict) and str(cb_item.get("screen_id") or "user_main") == spec["id"]:
                    ckey = f"cust:{str(cb_item.get('id') or '').strip()}"
                    if ckey in hidden_set:
                        cb_item["on"] = False
                    elif ckey in active_set:
                        cb_item["on"] = True

    _persist_layouts_sync()
    return keyboard_layouts_payload()


def toggle_keyboard_button(screen_id: str, key: str, hidden_flag: bool) -> dict:
    """Immediately delete (hide & disable) or recover (restore & enable) one button."""
    specs = {s["id"]: s for s in _layout_screen_specs()}
    spec = specs.get(str(screen_id or "").strip())
    if not spec:
        raise ValueError(f"Unknown screen_id: {screen_id}")
    ks = str(key or "").strip()
    default_rows = spec["default_rows"]
    allowed = {k for r in default_rows for k in r}
    if ks not in allowed:
        raise ValueError(f"Unknown button key '{ks}' for screen '{spec['id']}'")
    hidden = _spec_hidden_keys(spec, allowed)
    rows = _layout_rows_for(spec["id"], default_rows, allowed, hidden_override=hidden)
    if hidden_flag:
        rows = [[k for k in r if k != ks] for r in rows]
        rows = [r for r in rows if r]
        if ks not in hidden:
            hidden.append(ks)
    else:
        hidden = [k for k in hidden if k != ks]
        flat = {k for r in rows for k in r}
        if ks not in flat:
            rows.append([ks])
    return save_keyboard_layout(spec["id"], rows, hidden=hidden)


def reset_keyboard_layout(screen_id: str) -> dict:
    """Restore one screen's keyboard layout rows and recover all hidden buttons."""
    specs = {s["id"]: s for s in _layout_screen_specs()}
    spec = specs.get(str(screen_id or "").strip())
    if not spec:
        raise ValueError(f"Unknown screen_id: {screen_id}")
    settings = db.settings
    layouts = settings.get("keyboard_layouts")
    changed = False
    if isinstance(layouts, dict) and spec["id"] in layouts:
        layouts = dict(layouts)
        layouts.pop(spec["id"], None)
        settings["keyboard_layouts"] = layouts
        changed = True
    all_hidden = settings.get("keyboard_hidden")
    if isinstance(all_hidden, dict) and spec["id"] in all_hidden:
        all_hidden = dict(all_hidden)
        all_hidden.pop(spec["id"], None)
        settings["keyboard_hidden"] = all_hidden
        changed = True
    # Restore dynamic items or service flags for keys owned by this screen
    allowed = {k for r in spec["default_rows"] for k in r}
    kind = spec.get("dynamic_kind")
    if kind in ("category", "subcat", "deposit"):
        _apply_dynamic_visibility(spec, set(), allowed)
        changed = True
    else:
        for btn_key, setting_key in _SERVICE_SETTING_SYNC.items():
            if btn_key in allowed and settings.get(setting_key) is False:
                settings[setting_key] = True
                changed = True
    if changed:
        _persist_layouts_sync()
    return keyboard_layouts_payload()


def add_custom_button(screen_id: str, label: str, emoji: str = "⭐",
                      style: str = "primary", kind: str = "reply",
                      value: str = "") -> dict:
    """Create a custom button visible live in the Visual Builder & Telegram."""
    import re as _re
    import time as _time
    sid = str(screen_id or "user_main").strip()
    if sid != "user_main":
        raise ValueError("Custom buttons are currently supported on User Main Menu.")
    lbl = str(label or "").strip()[:48]
    if not lbl:
        raise ValueError("Button label is required.")
    st = str(style or "primary").strip()
    if st not in (G, B, R):
        st = B
    knd = str(kind or "reply").strip()
    if knd not in ("reply", "url"):
        knd = "reply"
    val = str(value or "").strip()[:1000]
    if knd == "url" and val and not (val.startswith("https://") or val.startswith("http://")):
        raise ValueError("URL must start with https:// or http://")
    slug = _re.sub(r"[^a-z0-9]+", "_", lbl.lower()).strip("_")[:18] or "btn"
    bid = f"{slug}_{int(_time.time()) % 100000}"
    settings = db.settings
    lst = list(settings.get("custom_buttons") or [])
    entry = {
        "id": bid,
        "screen_id": sid,
        "label": lbl,
        "emoji": str(emoji or "⭐").strip()[:8],
        "style": st,
        "kind": knd,
        "value": val,
        "on": True,
    }
    lst.append(entry)
    settings["custom_buttons"] = lst
    layouts = dict(settings.get("keyboard_layouts") or {})
    cur_rows = list(layouts.get(sid) or [[k for k, _l, _s, _i in r] for r in MAIN_MENU])
    cur_rows.append([f"cust:{bid}"])
    layouts[sid] = cur_rows
    settings["keyboard_layouts"] = layouts
    _persist_layouts_sync()
    return {"button": entry, "screens": keyboard_layouts_payload().get("screens", [])}


def remove_custom_button(btn_id: str) -> dict:
    """Permanently delete a custom button from config and layouts."""
    bid = str(btn_id or "").strip()
    if not bid:
        raise ValueError("button id is required")
    settings = db.settings
    lst = list(settings.get("custom_buttons") or [])
    new_lst = [x for x in lst if isinstance(x, dict) and str(x.get("id") or "") != bid]
    if len(new_lst) == len(lst):
        raise ValueError("Custom button not found")
    settings["custom_buttons"] = new_lst
    ckey = f"cust:{bid}"
    layouts = dict(settings.get("keyboard_layouts") or {})
    for sid, rows in list(layouts.items()):
        if isinstance(rows, list):
            cleaned = [[k for k in r if k != ckey] for r in rows if isinstance(r, list)]
            layouts[sid] = [r for r in cleaned if r]
    settings["keyboard_layouts"] = layouts
    all_hidden = dict(settings.get("keyboard_hidden") or {})
    for sid, hvals in list(all_hidden.items()):
        if isinstance(hvals, list):
            rem = [k for k in hvals if k != ckey]
            if rem:
                all_hidden[sid] = rem
            else:
                all_hidden.pop(sid, None)
    settings["keyboard_hidden"] = all_hidden
    _persist_layouts_sync()
    return {"screens": keyboard_layouts_payload().get("screens", [])}





