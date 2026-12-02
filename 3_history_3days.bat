@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Ищу заказы за последние 3 дня...
python tg_leads.py history 72
pause
