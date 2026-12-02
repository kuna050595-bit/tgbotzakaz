@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Поиск заказов
:loop
python tg_leads.py listen
echo Перезапуск через 30 секунд...
timeout /t 30 >nul
goto loop
