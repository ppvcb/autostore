# 💳 Auto-Payment Gateways

Every wallet with a real merchant API can confirm a payment **on its own** —
the customer's money is credited by the server the moment the payment
lands, with no phone app and no human pressing "approve".

---

## 1. The four gateways

| Key | Wallet | Provider | Credentials |
|---|---|---|---|
| `bkash` | 💳 bKash | Official bKash PGW (developer.bkash.com) | App Key, App Secret, Username, Password |
| `nagad` | 🧡 Nagad | Official Nagad PGW (nagad.com.bd → Merchant Portal) | Merchant ID, Merchant Private Key, PGW Public Key |
| `rocket` | 🚀 Rocket | DBBL via an acquirer / aggregator | Base URL, Merchant ID, Secret Key |
| `binance` | 🟡 Binance Pay | Binance Pay Merchant API (developers.binance.com) | API Key, Secret Key, Merchant ID |

**Rocket** is the one special case: DBBL does not publish a public
merchant REST API for individual merchants. Rocket is sold through DBBL's
Internet Payment Gateway and through licensed acquirers — the same
companies that offer bKash and Nagad in one contract. All of them speak
the same redirect → callback → verify shape, so one adapter covers them
all: paste the acquirer's details and Rocket works.

---

## 2. The flow (identical for every wallet)

```
Customer picks a wallet
   └─ the bot creates a payment session  →  POST /<gateway>/create
        └─ the customer pays in the wallet app
             └─ the gateway calls US back  →  GET /<gateway>/callback
                  └─ we verify with the gateway  (never trust the browser)
                       └─ we settle the deposit
                            ├─ the TrxID is burn-once (no double credit)
                            ├─ a TK payment is converted with the dollar rate
                            ├─ a crypto payment is credited 1:1
                            ├─ the referral commission is paid out
                            └─ the customer and the admin are notified
```

### Why there is no 24/7 server to run

The gateway calls **us** when the customer pays. The checkout page, the
verification and the credit all happen inside that callback — so the bot
may be asleep while the customer pays; the callback is what wakes it up.

The only thing the owner must provide is **one public HTTPS address** for
the callback:

- a **Cloudflare tunnel** pointing at the local webhook server, or
- **cPanel** — `payments/passthrough_app.py` is a Passenger WSGI mirror of
  the same routes, so cPanel keeps the callback alive on its own.

That address goes into **Settings → Auto Payment → Public Callback URL**,
once, and all four gateways use it.

---

## 3. The callbacks

| Gateway | Callback URL |
|---|---|
| bKash | `{base}/bkash/callback` |
| Nagad | `{base}/nagad/callback` |
| Rocket | `{base}/rocket/callback` |
| Binance Pay | `{base}/binance/callback` |

The raw server (`payments/sms_webhook.py`, port 8092) and the cPanel
mirror (`payments/passthrough_app.py`) both serve them.

The callback reads the gateway's reference under any of the names it
might use (`paymentID`, `payment_id`, `payment_ref_id`, `order_id`,
`merchantTradeNo`, …), verifies the payment **server-side** with the
gateway, and only then credits the deposit. The browser's word is never
trusted.

---

## 4. Setup, step by step

### 4.1 The callback address

```
Settings → Auto Payment → Public Callback URL
   https://your-tunnel.trycloudflare.com
```

The panel shows a green "set" (or a red warning) next to the field.

### 4.2 Each wallet

**bKash** — developer.bkash.com → create an app → copy the App Key,
App Secret, Username and Password. Sandbox first (leave "Sandbox mode"
on), then switch to production.

**Nagad** — nagad.com.bd → Be a Merchant → Merchant Portal → Integration
Details → copy the **Merchant ID**, download the **Merchant Private Key**
and the **PGW Public Key**. Production access needs the trade licence,
TIN and bank account, and your server address must be whitelisted.

**Rocket** — ask your acquirer for the base URL, the merchant id and the
shared secret. They also give you the exact callback path to register.

**Binance Pay** — merchant.binance.com → API → copy the API Key, the
Secret Key and the Merchant ID. The merchant application is what lets a
crypto payment be credited automatically.

After each one: **Save Credentials → Test Connection**.

### 4.3 Turn the wallet on

**Payment Methods** tab → the wallet's *Enabled* switch. A wallet without
a working gateway still works — the customer sends a screenshot (or the
Binance TXID) and you approve it from **Pending Deposits**.

---

## 5. The settings the panel writes

| Setting key | What it holds |
|---|---|
| `payment_gateways` | `callback_base` — the one public address |
| `bkash_pgw` | `enabled`, `sandbox`, `app_key`, `app_secret`, `username`, `password` |
| `nagad_pgw` | `enabled`, `sandbox`, `merchant_id`, `private_key`, `public_key` |
| `rocket_pgw` | `enabled`, `base_url`, `merchant_id`, `secret_key` |
| `binance_pay` | `enabled`, `sandbox`, `api_key`, `secret_key`, `merchant_id` |
| `pgw_callback_url` | the OLD single-gateway field — still read, so an existing shop keeps working |

---

## 6. The four brand logos never change

💗 **bKash** · 🧡 **Nagad** · 🚀 **Rocket** · 🟡 **Binance Pay**

These four are **recognition** — the customer recognises the wallet by
its logo. So they are **locked**, everywhere:

| Where | What happens |
|---|---|
| **Next Emoji** | the four are skipped, and the REAL logo (picture AND face) is put back |
| **Button Editor** | the row shows a 🔒 *Brand logo — fixed* badge; the emoji box is read-only and the picker/ID buttons are disabled |
| **The API** | a save for one of the four is ignored — a stale page cannot sneak a change in |
| **The Telegram panel** | typing a new emoji for one of them answers *🔒 This is a brand logo — it always stays as it is* |
| **Reset All** | the four go back to the shipped logo |

So a shop can re-roll every other emoji as often as it likes, and the
payment buttons always look like the wallets they are.

---

## 7. The code

| File | What it does |
|---|---|
| `payments/gateways.py` | one adapter per wallet — the only file that speaks a provider's API |
| `payments/settlement.py` | the ONE settlement engine: the duplicate guard, the currency conversion, the referral commission, the notifications |
| `payments/sms_webhook.py` | the raw server — `/<gateway>/create` and `/<gateway>/callback` |
| `payments/passthrough_app.py` | the cPanel mirror of the same routes |

Adding a wallet means writing ONE adapter — the settlement engine is
already there.

---

## 8. Why every button really is animated

Telegram draws a button's `icon_custom_emoji_id` — the animated Premium
picture — **only when the button's text does not already start with that
emoji**. If the text still carries the character, Telegram draws the
plain character and ignores the picture entirely.

So the bot removes the leading emoji from every button text before it
sends it, by whole grapheme: a ZWJ sequence ("👨‍👩‍👧‍👦") and a tag
sequence ("🏴󠁧󠁢󠁥󠁮󠁧󠁿") are removed as ONE piece, and a face the
owner typed by hand (one the catalog never had) is removed too.

Without that, one button out of 69 quietly showed a flat emoji while
every other one looked animated.

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "Set the public callback URL … first" | the shared callback base is empty | fill in **Public Callback URL** |
| "This gateway is not configured yet" | the credentials are missing | paste them and press Save |
| The callback never arrives | the address is not public, or the tunnel is down | test the URL in a browser — it must answer from the internet |
| "Payment could not be verified" | the gateway refused the verification | check the sandbox/production switch and the keys |
| "no matching deposit was found" | the gateway did not echo the reference | the payment arrived — approve it by hand with that TxID |

The webhook server prints every callback, so the reason is in the log:

```
[nagad] callback: payment_id=… status=… ref=…
[rocket] settlement failed: …
```
