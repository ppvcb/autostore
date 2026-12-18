#!/bin/bash
# =====================================================
#  AutoStore Bot — cPanel Startup Script
#  Usage: bash start.sh      (one-time manual start)
#  Stop : bash stop.sh
#  Note: for automatic running use the Cron job with keepalive.sh
# =====================================================

DIR="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$DIR/data/bot.log"
PID_FILE="$DIR/data/bot.pid"
LOCK_FILE="$DIR/data/bot.lock"

cd "$DIR" || exit 1
mkdir -p "$DIR/data" "$DIR/tmp" 2>/dev/null
chmod 755 "$DIR/data" 2>/dev/null
touch "$LOG" 2>/dev/null && chmod 644 "$LOG" 2>/dev/null

# ---------------------------------------------------------------
# 1. Find the RIGHT python — must have python-telegram-bot
# ---------------------------------------------------------------
PYTHON=""
for cand in \
    "$DIR/.venv/bin/python" \
    "$DIR/venv/bin/python" \
    "$HOME"/virtualenv/*/3.13/bin/python \
    "$HOME"/virtualenv/*/3.12/bin/python \
    "$HOME"/virtualenv/*/3.11/bin/python \
    "$HOME"/virtualenv/*/3.10/bin/python \
    "$HOME"/virtualenv/*/3.9/bin/python \
    "$(command -v python3 2>/dev/null)" \
    "$(command -v python 2>/dev/null)"
do
    [ -z "$cand" ] && continue
    case "$cand" in *'*'*) continue;; esac   # glob matched nothing
    [ -x "$cand" ] || continue
    if "$cand" -c "import telegram" >/dev/null 2>&1; then
        PYTHON="$cand"
        break
    fi
done

if [ -z "$PYTHON" ]; then
    echo "ERROR: python-telegram-bot not installed for any python."
    echo ""
    echo "Run this in Terminal once:"
    echo "  pip install -r $DIR/requirements.txt"
    exit 1
fi

echo "Using Python: $PYTHON ($("$PYTHON" --version 2>&1))"
{
    echo "$(date '+%Y-%m-%d %H:%M:%S') start.sh chosen: $PYTHON"
} >> "$DIR/data/cron.log" 2>/dev/null

# ---------------------------------------------------------------
# 2. Stop any old instance
# ---------------------------------------------------------------
if [ -f "$PID_FILE" ]; then
    OLD_PID="$(cat "$PID_FILE" 2>/dev/null)"
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
        echo "Stopping old bot (PID $OLD_PID)..."
        kill "$OLD_PID" 2>/dev/null
        sleep 2
    fi
fi
pkill -f "[p]ython.*$DIR/bots/autostore/core/bot.py" 2>/dev/null && sleep 1

# A stale lock would make bot.py think another copy is already running.
if [ -f "$LOCK_FILE" ]; then
    LOCK_PID="$(cat "$LOCK_FILE" 2>/dev/null)"
    if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
        kill -9 "$LOCK_PID" 2>/dev/null
        sleep 1
    fi
    rm -f "$LOCK_FILE" 2>/dev/null
fi

# ---------------------------------------------------------------
# 3. Start
# ---------------------------------------------------------------
echo "Starting AutoStore Bot..."
nohup "$PYTHON" "$DIR/bots/autostore/core/bot.py" >> "$LOG" 2>&1 &
BOT_PID=$!
echo "$BOT_PID" > "$PID_FILE" 2>/dev/null
chmod 644 "$PID_FILE" 2>/dev/null

sleep 3
if kill -0 "$BOT_PID" 2>/dev/null; then
    echo "Bot started! PID: $BOT_PID"
else
    echo "Bot FAILED to start. Last log lines:"
    tail -15 "$LOG"
    exit 1
fi
echo "Log: $LOG"
echo ""
echo "Check log: tail -f $LOG"