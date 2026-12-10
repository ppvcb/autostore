#!/bin/bash
# =====================================================
#  AutoStore Bot — Stop Script
#  Usage: bash stop.sh
# =====================================================

DIR="$(cd "$(dirname "$0")/.." && pwd)"
PID_FILE="$DIR/data/bot.pid"
LOCK_FILE="$DIR/data/bot.lock"

STOPPED=0

if [ -f "$PID_FILE" ]; then
    PID="$(cat "$PID_FILE" 2>/dev/null)"
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        echo "Stopping bot (PID $PID)..."
        kill "$PID" 2>/dev/null
        sleep 2
        kill -0 "$PID" 2>/dev/null && kill -9 "$PID" 2>/dev/null
        echo "Bot stopped."
        STOPPED=1
    else
        echo "Bot was not running (stale pid file)."
    fi
    rm -f "$PID_FILE" 2>/dev/null
fi

# Catch anything started outside the pid file (e.g. by cron)
if pgrep -f "[p]ython.*$DIR/bots/autostore/core/bot.py" >/dev/null 2>&1; then
    pkill -f "[p]ython.*$DIR/bots/autostore/core/bot.py" 2>/dev/null
    echo "Stopped leftover bot process(es)."
    STOPPED=1
fi

# bot.py's single-instance lock must go, or the next start is refused
if [ -f "$LOCK_FILE" ]; then
    LOCK_PID="$(cat "$LOCK_FILE" 2>/dev/null)"
    if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
        kill -9 "$LOCK_PID" 2>/dev/null
    fi
    rm -f "$LOCK_FILE" 2>/dev/null
fi

[ "$STOPPED" -eq 0 ] && echo "Bot was not running."