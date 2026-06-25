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

set "URL=https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/CostFlow-Migrate-Setup-2.1.16.exe"
set "OUT=%TEMP%\CostFlow-Migrate-Setup.exe"

echo ============================================================
echo   CostFlow upgrade to the new version (slim migrate)
echo   - downloads only the code (~240 MB) from the cloud
echo   - reuses the translation models already on your PC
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

echo [1/2] Downloading code (~240 MB, please wait)...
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
if %SZ% LSS 150000000 (
  echo [ERROR] Downloaded file too small (%SZ% bytes). Run this again.
  del /f /q "%OUT%" >nul 2>&1
  pause
  exit /b 1
)

echo(
echo [2/2] Starting the installer...
echo   * Click "Yes" on the UAC (security) prompt that appears.
echo   * If Windows SmartScreen shows, click "More info" then "Run anyway".
echo   * Then follow the wizard. It keeps ALL your data and backups.
echo(
REM let the freshly-downloaded big file flush + AV finish scanning before launch
ping -n 4 127.0.0.1 >nul
REM PowerShell Start-Process launches more reliably + triggers admin elevation (UAC)
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%OUT%'"
echo(
echo ============================================================
echo   The installer is opening. Click YES on the UAC prompt.
echo   *** Do NOT close this window until the wizard appears. ***
echo   If nothing opened, double-click this file manually:
echo       %OUT%
echo ============================================================
echo(
pause
exit /b 0
