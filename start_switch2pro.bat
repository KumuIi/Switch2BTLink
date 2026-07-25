@echo off
title Switch 2 Pro Controller - BLE Connector
cd /d "%~dp0"

REM ---- Find Python ----
set PY=
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"

if not defined PY (
    echo Python was not found.
    echo.
    echo Install it from https://www.python.org/downloads/
    echo IMPORTANT: tick "Add python.exe to PATH" during install, then run this again.
    echo.
    pause
    exit /b 1
)

REM ---- Install dependencies on first run ----
%PY% -c "import bleak, vgamepad" >nul 2>&1
if errorlevel 1 (
    echo First run: installing bleak + vgamepad ...
    %PY% -m pip install bleak vgamepad
    if errorlevel 1 (
        echo.
        echo Package install failed. Check your internet connection and try again.
        pause
        exit /b 1
    )
)

REM ---- Launch GUI (fall back to console version) ----
if exist "switch2pro_gui.py" (
    REM pythonw / pyw = run without a console window
    if "%PY%"=="py -3" (
        start "" pyw -3 switch2pro_gui.py
    ) else (
        start "" pythonw switch2pro_gui.py
    )
    exit /b 0
)

if exist "switch2pro_ble.py" (
    %PY% switch2pro_ble.py
    pause
    exit /b 0
)

echo No script found - keep this .bat in the SAME folder as switch2pro_gui.py.
pause
exit /b 1
