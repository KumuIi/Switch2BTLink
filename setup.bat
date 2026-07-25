@echo off
title Switch 2 Pro BLE - Setup
cd /d "%~dp0"
echo ============================================
echo  Switch 2 Pro BLE Connector - Setup
echo ============================================
echo.

REM ---- Step 1: ViGEmBus driver (needed by ALL setup variants, exe included) ----
sc query ViGEmBus >nul 2>&1
if errorlevel 1 (
    echo [1/3] ViGEmBus driver: NOT installed.
    echo       This driver creates the virtual Xbox controller. Required.
    echo.
    set /p INSTALLDRV="      Download and run the official installer now? (y/n): "
    if /i "%INSTALLDRV%"=="y" (
        echo       Downloading from github.com/nefarius/ViGEmBus ...
        powershell -Command "Invoke-WebRequest -Uri 'https://github.com/nefarius/ViGEmBus/releases/download/v1.22.0/ViGEmBus_1.22.0_x64_x86_arm64.exe' -OutFile '%TEMP%\ViGEmBus_Setup.exe'"
        if exist "%TEMP%\ViGEmBus_Setup.exe" (
            echo       Follow the installer, then REBOOT before first use.
            start /wait "" "%TEMP%\ViGEmBus_Setup.exe"
        ) else (
            echo       Download failed - install manually:
            echo       https://github.com/nefarius/ViGEmBus/releases/latest
        )
    ) else (
        echo       Skipped. Install manually before using the tool:
        echo       https://github.com/nefarius/ViGEmBus/releases/latest
    )
) else (
    echo [1/3] ViGEmBus driver: OK
)
echo.

REM ---- Step 2: Python (not needed if you use the .exe release) ----
set PY=
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"

if not defined PY (
    echo [2/3] Python: NOT found.
    echo       Only needed if you run from source / ZIP. The .exe release
    echo       from the GitHub Releases page needs NO Python - if that is
    echo       your plan, you are done after step 1.
    echo.
    set /p INSTALLPY="      Install Python via winget now? (y/n): "
    if /i "%INSTALLPY%"=="y" (
        winget install --id Python.Python.3.12 -e
        echo       Close this window and run setup.bat again so PATH updates.
    ) else (
        echo       Or install manually: https://www.python.org/downloads/
        echo       IMPORTANT: tick "Add python.exe to PATH".
    )
    pause
    exit /b 0
)
echo [2/3] Python: OK (%PY%)
echo.

REM ---- Step 3: Python packages ----
%PY% -c "import bleak, vgamepad" >nul 2>&1
if errorlevel 1 (
    echo [3/3] Installing packages bleak + vgamepad ...
    %PY% -m pip install bleak vgamepad
    if errorlevel 1 (
        echo       Package install failed - check internet connection.
        pause
        exit /b 1
    )
) else (
    echo [3/3] Packages bleak + vgamepad: OK
)

echo.
echo ============================================
echo  Setup complete!
echo  Start the tool with:  start_switch2pro.bat
echo  (reboot first if you just installed the driver)
echo ============================================
pause
