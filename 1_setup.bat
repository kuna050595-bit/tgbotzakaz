@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install -r requirements.txt
if not exist .env copy .env.example .env
echo.
echo Готово. Теперь открой файл .env и впиши TG_API_ID, TG_API_HASH и NOTIFY_BOT_TOKEN.
pause
