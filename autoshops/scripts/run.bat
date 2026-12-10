@echo off
title AutoStore Telegram Bot
color 0b

cd /d "%~dp0\.."

echo.
echo   ============================================
echo     AutoStore Bot  -  starting...
echo   ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo   [ERROR] Python not found in PATH.
    echo   Install Python 3.10+ from https://python.org
    pause
    exit /b 1
)

python -c "import telegram" >nul 2>nul
if errorlevel 1 (
    echo   Installing dependencies...
    python -m pip install -r requirements.txt
)

echo.
echo   Bot is running. Keep this window open.
echo   Press CTRL+C to stop.
echo.

python bot.py

pause
