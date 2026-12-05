@echo off
title QuantShelby GOLD — XAUUSD Institutional AI Terminal
echo ============================================================
echo   QUANTSHELBY GOLD — XAUUSD Precision AI Trading Terminal
echo ============================================================
python -m pip install -r requirements.txt --quiet
python server.py
pause
