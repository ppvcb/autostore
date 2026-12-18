#!/bin/bash
# =====================================================
#  AutoStore Bot — Keep-Alive (cPanel Cron) + DIAGNOSTIC
# =====================================================
#  cPanel -> Cron Jobs -> every 5 minutes:
#    */5 * * * * /bin/bash /home/USERNAME/AutoStore/keepalive.sh > /dev/null 2>&1
#
#  This script writes the reason for every failure into
#  data/cron.log, so the problem can be found from the
#  web status page without needing SSH.
# =====================================================

DIR="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
[ -z "$DIR" ] && DIR="/home/$(whoami)/AutoStore"

# --- log file first thing, using bash builtins only ---
mkdir -p "$DIR/data" "$DIR/tmp" 2>/dev/null
CLOG="$DIR/data/cron.log"
touch "$CLOG" 2>/dev/null && chmod 644 "$CLOG" 2>/dev/null
LOGDIR() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$CLOG" 2>/dev/null; }

# ---- 0b. cPanel SetEnv vars (cron এগুলো পায় না — নিজেই আনি) -------------
# ওয়েব-অ্যাপ .htaccess-এর <IfModule Litespeed> SetEnv থেকে BOT_TOKEN/
# ADMIN_ID/... পায়, কিন্তু cron/terminal-থেকে-চালু bot.py ওগুলো পায় না।
# নিচের লুপ ডোমেইনের .htaccess পড়ে একই env বসিয়ে দেয় — যাতে বট যেভাবেই
# চালু হোক (cron/keepalive/manual) একই টোকেন+এডমিন-আইডি পায়।
for ht in "$HOME"/*/.htaccess; do
    [ -f "$ht" ] || continue
    while IFS= read -r _ k v; do
        case "$k" in
            ADMIN_ID|ADMIN_WEB_TOKEN|BOT_TOKEN|SMS_WEBHOOK_SECRET)
                [ -z "${!k:-}" ] && export "$k=$v"
                ;;
        esac
    done < <(grep -E '^[[:space:]]*SetEnv[[:space:]]+(ADMIN_ID|ADMIN_WEB_TOKEN|BOT_TOKEN|SMS_WEBHOOK_SECRET)[[:space:]]' "$ht" 2>/dev/null)
done

LOGDIR "--- cron fired (dir=$DIR) ---"

# ---- 0. sanity ----
if [ ! -d "$DIR" ]; then
    LOGDIR "FATAL: folder not found: $DIR"
    exit 1
fi
if [ ! -f "$DIR/bots/autostore/core/bot.py" ]; then
    LOGDIR "FATAL: bot.py missing in $DIR"
    exit 1
fi
cd "$DIR" || { LOGDIR "FATAL: cannot cd to $DIR"; exit 1; }

PID_FILE="$DIR/data/bot.pid"
LOCK_FILE="$DIR/data/bot.lock"
BLOG="$DIR/data/bot.log"

# ---- 1. already running? ----
if [ -f "$PID_FILE" ]; then
    P="$(cat "$PID_FILE" 2>/dev/null)"
    if [ -n "$P" ] && kill -0 "$P" 2>/dev/null; then
        exit 0
    fi
    LOGDIR "stale pid file ($P) - not alive"
fi
if pgrep -f "[p]ython.*$DIR/bots/autostore/core/bot.py" >/dev/null 2>&1; then
    exit 0
fi

# ---- 2. locate python ----
PY=""
LOGDIR "looking for python..."
for c in \
    "$DIR/.venv/bin/python" \
    "$DIR/venv/bin/python" \
    "$HOME"/virtualenv/*/3.13/bin/python \
    "$HOME"/virtualenv/*/3.12/bin/python \
    "$HOME"/virtualenv/*/3.11/bin/python \
    "$HOME"/virtualenv/*/3.10/bin/python \
    "$HOME"/virtualenv/*/3.9/bin/python \
    /usr/bin/python3 /usr/local/bin/python3 /opt/cpanel/venv/bin/python3 \
    "$(command -v python3 2>/dev/null)" \
    "$(command -v python 2>/dev/null)"
do
    [ -z "$c" ] && continue
    case "$c" in *'*'*) continue;; esac
    if [ ! -x "$c" ]; then continue; fi
    V="$("$c" --version 2>&1 | head -1)"
    LOGDIR "  candidate: $c  -> $V"
    if "$c" -c "import telegram" >/dev/null 2>&1; then
        PY="$c"
        LOGDIR "  SELECTED (has python-telegram-bot)"
        break
    fi
    LOGDIR "     no python-telegram-bot here"
done

if [ -z "$PY" ]; then
    LOGDIR "FATAL: no python has python-telegram-bot."
    LOGDIR "       Run 'Run Pip Install' with requirements.txt in cPanel Python Selector."
    exit 1
fi

# ---- 3. token sanity ----
# The token now lives in the ENVIRONMENT (or in data/.secrets on a local
# box) and is written into the packaged config.py as the fallback of the
# _secret() call. All three places are checked here, so the log still
# tells the owner whether the bot has a token at all.
if [ -f "$DIR/bots/autostore/core/config.py" ]; then
    TOK=""
    [ -n "${BOT_TOKEN:-}" ] && TOK="$BOT_TOKEN"
    if [ -z "$TOK" ] && [ -f "$DIR/data/.secrets" ]; then
        TOK="$(grep -E '^[[:space:]]*BOT_TOKEN[[:space:]]*=' "$DIR/data/.secrets" 2>/dev/null \
               | head -1 | cut -d= -f2- | tr -d '"'"'"' \r')"
    fi
    if [ -z "$TOK" ] && grep -q 'BOT_TOKEN = _secret("BOT_TOKEN",' "$DIR/bots/autostore/core/config.py"; then
        TOK="$(grep 'BOT_TOKEN = _secret("BOT_TOKEN",' "$DIR/bots/autostore/core/config.py" \
               | grep -oE '[0-9]{8,}:[A-Za-z0-9_-]{30,}' | head -1)"
    fi
    if [ -z "$TOK" ]; then
        LOGDIR "WARNING: no BOT_TOKEN found (env / data/.secrets / config.py)"
    else
        LOGDIR "token found: ...${TOK: -6}"
    fi
fi

# ---- 4. stale lock ----
if [ -f "$LOCK_FILE" ]; then
    L="$(cat "$LOCK_FILE" 2>/dev/null)"
    if [ -n "$L" ] && kill -0 "$L" 2>/dev/null; then
        LOGDIR "lock $L is alive - another instance runs, skip"
        exit 0
    fi
    LOGDIR "clearing stale lock (pid $L)"
    rm -f "$LOCK_FILE" 2>/dev/null
fi

# ---- 5. start ----
touch "$BLOG" 2>/dev/null && chmod 644 "$BLOG" 2>/dev/null
LOGDIR "starting: $PY $DIR/bots/autostore/core/bot.py"
setsid "$PY" "$DIR/bots/autostore/core/bot.py" >> "$BLOG" 2>&1 &
NEW=$!
echo "$NEW" > "$PID_FILE" 2>/dev/null
chmod 644 "$PID_FILE" 2>/dev/null

sleep 4
if kill -0 "$NEW" 2>/dev/null; then
    LOGDIR "OK: bot running, PID $NEW"
else
    LOGDIR "FAILED: process exited. Last log lines:"
    tail -12 "$BLOG" 2>/dev/null | while IFS= read -r l; do LOGDIR "   | $l"; done
    rm -f "$PID_FILE" 2>/dev/null
    exit 1
fi