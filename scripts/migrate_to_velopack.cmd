@echo off
setlocal enableextensions
title CostFlow - Upgrade to New Version

REM ============================================================
REM  CostFlow old-user migration to the new version (Velopack).
REM  Double-click: downloads the Full Setup from cloud and runs it
REM  -> auto-uninstalls old, installs new, installs cert.
REM  Your data and backups (%APPDATA%\CostFlow) are NOT touched.
REM  Pure ASCII + CRLF (lesson learned: Chinese/LF can crash cmd).
REM ============================================================

set "URL=https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/CostFlow-Full-Setup-2.1.16.exe"
set "OUT=%TEMP%\CostFlow-Full-Setup.exe"

echo ============================================================
echo   CostFlow upgrade to the new version
echo   - downloads the installer (~1.3 GB) from the cloud
echo   - removes the old CostFlow, installs the new one
echo   - your data and backups are NOT touched
echo ============================================================
echo(

where curl >nul 2>&1
if errorlevel 1 (
  echo [ERROR] curl not found. Needs Windows 10 1803 or newer.
  echo Please contact the administrator.
  pause
  exit /b 1
)

if exist "%OUT%" del /f /q "%OUT%" >nul 2>&1

echo [1/2] Downloading installer (~1.3 GB, please wait)...
curl -L --fail --retry 3 --retry-delay 5 -# -o "%OUT%" "%URL%"
if errorlevel 1 (
  echo(
  echo [ERROR] Download failed. Check your network and run this again.
  pause
  exit /b 1
)

set "SZ="
for %%S in ("%OUT%") do set "SZ=%%~zS"
if not defined SZ (
  echo [ERROR] Downloaded file is missing. Run this again.
  pause
  exit /b 1
)
if %SZ% LSS 1000000000 (
  echo [ERROR] Downloaded file too small (%SZ% bytes). Run this again.
  del /f /q "%OUT%" >nul 2>&1
  pause
  exit /b 1
)

echo(
echo [2/2] Starting the installer...
echo   * Click "Yes" on the UAC prompt.
echo   * If Windows SmartScreen appears, click "More info" then "Run anyway".
echo   * The installer keeps ALL your data and backups.
echo(
start "" "%OUT%"

echo Installer launched. Follow the installer window to finish.
echo (If nothing shows up, run this file manually: %OUT%)
timeout /t 12 >nul
exit /b 0
