@echo off
setlocal enableextensions enabledelayedexpansion
title CostFlow Repair Update (2.1.10-test2)
echo(
echo ====================================
echo   CostFlow  -  Repair / Update
echo   Target version: 2.1.10-test2
echo ====================================
echo(

REM 1) Locate install folder
set "INSTALL=%~1"
if not defined INSTALL (
  for /f "tokens=2,*" %%a in ('reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1" /v InstallLocation 2^>nul ^| findstr /i InstallLocation') do set "INSTALL=%%b"
)
if not defined INSTALL set "INSTALL=%LOCALAPPDATA%\Programs\CostFlow"
if "!INSTALL:~-1!"=="\" set "INSTALL=!INSTALL:~0,-1!"

set "ZIPURL=%~2"
if not defined ZIPURL set "ZIPURL=https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/CostFlow-2.1.10-test2.zip"

set "LOG=%TEMP%\costflow_fix_update.log"
set "MARK_OK=%LOCALAPPDATA%\CostFlow\UPDATE_OK.txt"
set "MARK_FAIL=%LOCALAPPDATA%\CostFlow\UPDATE_FAILED.txt"
if not exist "%LOCALAPPDATA%\CostFlow" md "%LOCALAPPDATA%\CostFlow" >nul 2>&1
del "%MARK_OK%" >nul 2>&1
del "%MARK_FAIL%" >nul 2>&1
> "%LOG%" echo [fix_update] start %date% %time%
>>"%LOG%" echo [fix_update] install=!INSTALL!
>>"%LOG%" echo [fix_update] zipurl=!ZIPURL!

echo Install folder: !INSTALL!
echo Log file:       !LOG!
echo(

if not exist "!INSTALL!\CostFlow.exe" (
  echo [ERROR] CostFlow.exe not found in the folder above.
  echo Please contact your administrator.
  echo Install folder missing CostFlow.exe > "%MARK_FAIL%"
  goto :failend
)
where curl >nul 2>&1
if errorlevel 1 ( echo [ERROR] 'curl' missing. Needs Win10 1803+. & echo curl missing > "%MARK_FAIL%" & goto :failend )
where tar >nul 2>&1
if errorlevel 1 ( echo [ERROR] 'tar' missing. Needs Win10 1803+. & echo tar missing > "%MARK_FAIL%" & goto :failend )

set "ZIP=%TEMP%\CostFlow-fix.zip"
set "PKG=%TEMP%\CostFlow-fix-pkg"

echo [1/5] Closing any running CostFlow...
taskkill /im CostFlow.exe /f >nul 2>&1
taskkill /im CostFlow_X.exe /f >nul 2>&1
REM Wait 6 seconds for Windows to release file handles (Defender / EDR scan)
ping -n 7 127.0.0.1 >nul

echo [2/5] Downloading 2.1.9 (about 240 MB). Please wait...
if exist "!ZIP!" del "!ZIP!" >nul 2>&1
curl -L --fail --retry 3 --retry-delay 5 -o "!ZIP!" "!ZIPURL!"
set "DL_RC=!errorlevel!"
>>"%LOG%" echo [fix_update] curl rc=!DL_RC!
if not "!DL_RC!"=="0" (
  echo [ERROR] Download failed (curl rc=!DL_RC!). Check network and try again.
  echo download failed rc=!DL_RC! > "%MARK_FAIL%"
  goto :failend
)
for %%S in ("!ZIP!") do set "ZIPSIZE=%%~zS"
>>"%LOG%" echo [fix_update] zip size=!ZIPSIZE!
if !ZIPSIZE! LSS 50000000 (
  echo [ERROR] Downloaded file too small (!ZIPSIZE! bytes). Likely an error page, not the real ZIP.
  echo zip too small=!ZIPSIZE! > "%MARK_FAIL%"
  goto :failend
)

echo [3/5] Extracting...
if exist "!PKG!" rd /s /q "!PKG!"
md "!PKG!" 2>nul
tar -xf "!ZIP!" -C "!PKG!"
set "EX_RC=!errorlevel!"
>>"%LOG%" echo [fix_update] tar rc=!EX_RC!
if not "!EX_RC!"=="0" (
  echo [ERROR] Extract failed (rc=!EX_RC!). ZIP may be corrupt; please try again.
  echo extract failed rc=!EX_RC! > "%MARK_FAIL%"
  goto :failend
)
if not exist "!PKG!\_internal" (
  echo [ERROR] Package structure unexpected (no _internal/). Aborting.
  echo bad package no _internal > "%MARK_FAIL%"
  goto :failend
)
if not exist "!PKG!\CostFlow.exe" (
  echo [ERROR] Package structure unexpected (no CostFlow.exe). Aborting.
  echo bad package no exe > "%MARK_FAIL%"
  goto :failend
)

echo [4/5] Installing new files. This can take 1-3 minutes...
REM robocopy /MIR with generous retries to survive Defender / EDR / Indexer locks.
REM Codes 0-7 = success (no/partial copy, no error); 8+ = real error.
robocopy "!PKG!\_internal" "!INSTALL!\_internal" /MIR /NFL /NDL /NJH /NJS /R:10 /W:3
set "RC=!errorlevel!"
>>"%LOG%" echo [fix_update] robocopy rc=!RC!
if !RC! GEQ 8 (
  echo [ERROR] robocopy failed (rc=!RC!). Some files in _internal could not be replaced.
  echo Possible cause: another process is locking files. Close all CostFlow windows and re-run this tool.
  echo robocopy failed rc=!RC! > "%MARK_FAIL%"
  goto :failend
)
copy /y "!PKG!\CostFlow.exe" "!INSTALL!\CostFlow.exe" >nul
set "CP_RC=!errorlevel!"
>>"%LOG%" echo [fix_update] exe copy rc=!CP_RC!
if not "!CP_RC!"=="0" (
  echo [ERROR] Could not replace CostFlow.exe (rc=!CP_RC!).
  echo The .exe is still in use. Reboot Windows and re-run this tool.
  echo exe copy failed rc=!CP_RC! > "%MARK_FAIL%"
  goto :failend
)

REM Verify new __version__ inside _internal (best-effort: shows in log, won't block start)
set "VERFILE=!INSTALL!\_internal\costflow\__init__.py"
>>"%LOG%" echo [fix_update] verfile=!VERFILE!
if exist "!VERFILE!" (
  for /f "tokens=*" %%v in ('findstr /b /c:"__version__" "!VERFILE!" 2^>nul') do >>"%LOG%" echo [fix_update] installed %%v
)

echo [5/5] Cleaning up and restarting...
rd /s /q "!PKG!" >nul 2>&1
del "!ZIP!" >nul 2>&1
> "%MARK_OK%" echo updated to 2.1.9 at %date% %time%

start "" "!INSTALL!\CostFlow.exe"
>>"%LOG%" echo [fix_update] relaunched
echo(
echo ====================================
echo   SUCCESS - upgraded to 2.1.10-test2
echo ====================================
echo CostFlow should reopen automatically.
echo Future updates will install silently inside the app.
echo(
echo Press any key to close this window...
pause >nul
exit /b 0

:failend
echo(
echo ====================================
echo   FAILED - see details above
echo ====================================
echo Log file: !LOG!
echo Marker:   %MARK_FAIL%
echo(
echo If this keeps failing:
echo   1) Make sure CostFlow is fully closed (check Task Manager)
echo   2) Reboot Windows, then double-click this tool again
echo   3) Send the log file to your administrator
echo(
echo Press any key to close this window...
pause >nul
exit /b 1
