@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install -q qrcode
python tg_leads.py login_qr
pause
