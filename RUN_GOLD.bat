@echo off
title QuantShelby GOLD v5.0 — Institutional XAUUSD Terminal
echo ============================================================
echo   QUANTSHELBY GOLD v5.0 — XAUUSD Institutional AI Terminal
echo ============================================================
python --version >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python 3.10+ not found in PATH. Install Python first.
  pause
  exit /b 1
)
echo [1/3] Checking Python dependencies...
pip install -q -r requirements.txt
echo [2/3] Checking Windows Exness MT5 bridge (MetaTrader5)...
pip install -q MetaTrader5 >nul 2>&1
echo [3/3] Launching QuantShelby GOLD at http://127.0.0.1:8080 ...
python server.py
pause
