@echo off
setlocal enabledelayedexpansion
title QuantShelby GOLD — Wall Street XAUUSD C++20, Rulebook & Self-Training MT5 Terminal
cd /d "%~dp0"

echo ============================================================================
echo   QUANTSHELBY GOLD — 1-CLICK WALL STREET MT5 AUTO-TRADE LAUNCHER
echo ============================================================================

REM 1. Prefer Python 3.12 or 3.11 (official MetaTrader5 wheel support), fallback to py/python
set PYCMD=
py -3.12 --version >nul 2>&1 && set PYCMD=py -3.12
if "%PYCMD%"=="" (
  py -3.11 --version >nul 2>&1 && set PYCMD=py -3.11
)
if "%PYCMD%"=="" (
  where py >nul 2>&1 && set PYCMD=py
)
if "%PYCMD%"=="" (
  where python >nul 2>&1 && set PYCMD=python
)
if "%PYCMD%"=="" (
  echo [ERROR] Python 3.11 or 3.12 ^(64-bit^) not found.
  echo         Run: winget install Python.Python.3.12
  pause
  exit /b 1
)
echo [1/4] Using Python: %PYCMD%

REM 2. Free port 8080 if an older QuantShelby instance is already running
echo [2/4] Clearing any stale server on port 8080...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { if ($_.OwningProcess -gt 4) { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } }" >nul 2>&1

REM 3. Ensure dependencies + MetaTrader5 bridge are installed
echo [3/4] Verifying dependencies ^& MetaTrader5 package...
%PYCMD% -c "import fastapi, uvicorn, pydantic, numpy, pandas, MetaTrader5" >nul 2>&1
if errorlevel 1 (
  %PYCMD% -m pip install -q -r requirements.txt
  %PYCMD% -m pip install -q MetaTrader5
)

if exist "cpp_core\build_cpp.bat" call cpp_core\build_cpp.bat >nul 2>&1

REM 4. Launch server (auto-opens http://127.0.0.1:8080 in browser)
echo [4/4] Starting QuantShelby GOLD at http://127.0.0.1:8080 ...
echo       KEEP THIS WINDOW OPEN while trading. Press Ctrl+C to stop.
echo.
%PYCMD% server.py
pause
