@echo off
cd /d "%~dp0"
where g++ >nul 2>&1
if %ERRORLEVEL% EQU 0 (
  echo Compiling quantshelby_core.dll with MinGW g++ (C++20 -O3)...
  g++ -O3 -std=c++20 -shared quantshelby_core.cpp -o quantshelby_core.dll
  echo Done: cpp_core\quantshelby_core.dll
  exit /b 0
)
where cl >nul 2>&1
if %ERRORLEVEL% EQU 0 (
  echo Compiling quantshelby_core.dll with MSVC cl.exe (C++20 /O2)...
  cl /O2 /std:c++20 /LD quantshelby_core.cpp /Fe:quantshelby_core.dll
  echo Done: cpp_core\quantshelby_core.dll
  exit /b 0
)
echo [INFO] No local C++ compiler (g++ or MSVC cl) found on PATH.
echo QuantShelby GOLD will automatically run in verified Python/NumPy fallback mode.
exit /b 0
