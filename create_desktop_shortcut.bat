@echo off
REM ---------------------------------------------------------------------------
REM create_desktop_shortcut.bat - put a Switch2BTLink icon on the desktop.
REM
REM For the ZIP / from-source installs, where you launch via start_switch2pro.bat
REM and would otherwise get the generic .bat icon (or a shortcut to a console
REM window). The prebuilt .exe already carries its own icon and needs none of this.
REM
REM Prefers the .exe if you happen to have it in this folder, otherwise points at
REM start_switch2pro.bat and dresses it up with assets\Switch2BTLink.ico.
REM ---------------------------------------------------------------------------
setlocal
title Switch2BTLink - create desktop shortcut
cd /d "%~dp0"

set "ICON=%~dp0assets\Switch2BTLink.ico"
if not exist "%ICON%" (
    echo WARNING: assets\Switch2BTLink.ico is missing - the shortcut will use a default icon.
    set "ICON="
)

REM Pick a target: the exe if present, else the launcher .bat.
if exist "%~dp0Switch2ProBLE.exe" (
    set "TARGET=%~dp0Switch2ProBLE.exe"
) else if exist "%~dp0start_switch2pro.bat" (
    set "TARGET=%~dp0start_switch2pro.bat"
) else (
    echo.
    echo Could not find Switch2ProBLE.exe or start_switch2pro.bat next to this script.
    echo Keep create_desktop_shortcut.bat in the SAME folder as the app.
    echo.
    pause
    exit /b 1
)

echo Target : %TARGET%
echo Icon   : %ICON%
echo.

REM WScript.Shell is the only reliable way to write a .lnk - a .lnk is a binary
REM structure, not a text file, so it cannot just be echoed out.
REM -STA is required: the Shell COM object needs a single-threaded apartment.
powershell -NoProfile -STA -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Switch2BTLink.lnk'));" ^
  "$lnk.TargetPath = '%TARGET%';" ^
  "$lnk.WorkingDirectory = '%~dp0';" ^
  "$lnk.Description = 'Switch 2 Pro Controller over Bluetooth LE';" ^
  "if ('%ICON%' -ne '') { $lnk.IconLocation = '%ICON%,0' };" ^
  "$lnk.Save();" ^
  "Write-Host 'Created:' $lnk.FullName"

if errorlevel 1 (
    echo.
    echo Shortcut creation failed. You can make one by hand instead:
    echo   right-click the desktop -^> New -^> Shortcut -^> browse to
    echo   %TARGET%
    echo then right-click the shortcut -^> Properties -^> Change Icon -^> browse to
    echo   %ICON%
    echo.
    pause
    exit /b 1
)

echo.
echo Done - check your desktop.
echo.
pause
