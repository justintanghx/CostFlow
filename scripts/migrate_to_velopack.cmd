@echo off
setlocal enableextensions
title CostFlow - Upgrade to New Version

REM ============================================================
REM  CostFlow old-user migration to the new version (Velopack).
REM  Double-click: downloads the slim installer (~240 MB) and runs it.
REM  Your data and backups (%APPDATA%\CostFlow) are NOT touched.
REM  Pure ASCII + CRLF. Writes a step log to %TEMP%\costflow_migrate_log.txt.
REM ============================================================

set "URL=https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/CostFlow-Migrate-Setup-2.1.16.exe"
set "OUT=%TEMP%\CostFlow-Migrate-Setup.exe"
set "LOG=%TEMP%\costflow_migrate_log.txt"

> "%LOG%" echo [01] start %date% %time%
>>"%LOG%" echo [02] script=%~f0
>>"%LOG%" echo [03] OUT=%OUT%
>>"%LOG%" echo [04] URL=%URL%

echo ============================================================
echo   CostFlow upgrade to the new version
echo   - downloads ~240 MB, then runs the installer
echo   - your data and backups are NOT touched
echo   - step log: %LOG%
echo ============================================================
echo(

where curl >nul 2>&1
if errorlevel 1 (
  >>"%LOG%" echo [05] FAIL curl missing
  echo [ERROR] curl not found. Needs Windows 10 1803+.
  pause
  exit /b 1
)
>>"%LOG%" echo [05] curl present

if exist "%OUT%" del /f /q "%OUT%" >nul 2>&1
>>"%LOG%" echo [06] %time% download start

echo [1/2] Downloading (~240 MB, please wait)...
curl -L --fail --retry 3 --retry-delay 5 -# -o "%OUT%" "%URL%"
set "DLRC=%errorlevel%"
>>"%LOG%" echo [07] %time% curl rc=%DLRC%
if not "%DLRC%"=="0" (
  >>"%LOG%" echo [08] FAIL download rc=%DLRC%
  echo [ERROR] Download failed (rc=%DLRC%). Check network and run again.
  pause
  exit /b 1
)

set "SZ="
for %%S in ("%OUT%") do set "SZ=%%~zS"
>>"%LOG%" echo [09] size=%SZ%
if not defined SZ (
  >>"%LOG%" echo [10] FAIL no file
  echo [ERROR] Downloaded file missing.
  pause
  exit /b 1
)
if %SZ% LSS 150000000 (
  >>"%LOG%" echo [11] FAIL too small=%SZ%
  echo [ERROR] Downloaded file too small (%SZ% bytes). Run again.
  del /f /q "%OUT%" >nul 2>&1
  pause
  exit /b 1
)
>>"%LOG%" echo [12] %time% size OK, settle 3s

echo(
echo [2/2] Starting the installer...
echo   * Click "Yes" on the UAC (security) prompt.
echo   * Then follow the wizard. It keeps ALL your data and backups.
echo(
ping -n 4 127.0.0.1 >nul

>>"%LOG%" echo [13] %time% launch via Start-Process
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%OUT%'"
set "PSRC=%errorlevel%"
>>"%LOG%" echo [14] %time% Start-Process exit rc=%PSRC%
if not "%PSRC%"=="0" (
  >>"%LOG%" echo [15] %time% Start-Process failed, fallback cmd start
  start "" "%OUT%"
)
>>"%LOG%" echo [16] %time% reached pause (window stays open)

echo ============================================================
echo   The installer should be opening now. Click YES on UAC.
echo   *** Do NOT close this window until the wizard appears. ***
echo   If nothing opened, double-click this file manually:
echo       %OUT%
echo ============================================================
echo(
pause
>>"%LOG%" echo [17] %time% after pause (user pressed a key)
exit /b 0
