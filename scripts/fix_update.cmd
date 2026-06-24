@echo off
setlocal enableextensions enabledelayedexpansion
title CostFlow Repair Update (2.1.10-test2)

set "OUT_LOG=%TEMP%\costflow_fix_update.log"
set "MARK_OK=%LOCALAPPDATA%\CostFlow\UPDATE_OK.txt"
set "MARK_FAIL=%LOCALAPPDATA%\CostFlow\UPDATE_FAILED.txt"
if not exist "%LOCALAPPDATA%\CostFlow" md "%LOCALAPPDATA%\CostFlow" >nul 2>&1
del "%MARK_OK%" >nul 2>&1
del "%MARK_FAIL%" >nul 2>&1

REM (Chinese comment removed for pure-ASCII safety)
REM (Chinese comment removed for pure-ASCII safety)

> "%OUT_LOG%" echo [01] start %date% %time%
>>"%OUT_LOG%" echo [02] USER=%USERNAME% LOCALAPPDATA=%LOCALAPPDATA% TEMP=%TEMP%

echo ====================================
echo   CostFlow Repair / Update -^> 2.1.10-test2
echo   You can close this window any time;
echo   full log written to:
echo     %OUT_LOG%
echo ====================================
echo(

REM === Step 0: locate install ===
>>"%OUT_LOG%" echo [03] locating install dir
set "INSTALL=%~1"
if not defined INSTALL (
  >>"%OUT_LOG%" echo [04] try Method 1: running process
  for /f "tokens=*" %%P in ('wmic process where "name='CostFlow.exe'" get executablepath /value 2^>nul ^| find "ExecutablePath="') do (
    set "LINE=%%P"
    set "EXE=!LINE:ExecutablePath=!"
    set "EXE=!EXE:~1!"
    if defined EXE (
      for %%F in ("!EXE!") do set "INSTALL=%%~dpF"
      if defined INSTALL set "INSTALL=!INSTALL:~0,-1!"
    )
  )
)
if not defined INSTALL (
  >>"%OUT_LOG%" echo [05] try Method 2: HKCU Inno Setup registry
  for /f "tokens=2,*" %%a in ('reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1" /v InstallLocation 2^>nul ^| findstr /i InstallLocation') do (
    set "INSTALL=%%b"
    if defined INSTALL if "!INSTALL:~-1!"=="\" set "INSTALL=!INSTALL:~0,-1!"
  )
)
if not defined INSTALL (
  >>"%OUT_LOG%" echo [06] try Method 3: HKLM Inno Setup registry
  for /f "tokens=2,*" %%a in ('reg query "HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1" /v InstallLocation 2^>nul ^| findstr /i InstallLocation') do (
    set "INSTALL=%%b"
    if defined INSTALL if "!INSTALL:~-1!"=="\" set "INSTALL=!INSTALL:~0,-1!"
  )
)
if not defined INSTALL (
  >>"%OUT_LOG%" echo [07] try Method 4: scan common paths
  for %%P in (
    "%LOCALAPPDATA%\Programs\CostFlow"
    "C:\Program Files\CostFlow"
    "C:\Program Files (x86)\CostFlow"
    "D:\Program Files\CostFlow"
    "D:\Program Files (x86)\CostFlow"
    "D:\ProgramFiles\CostFlow"
    "D:\CostFlow"
    "E:\CostFlow"
  ) do (
    if not defined INSTALL if exist "%%~P\CostFlow.exe" set "INSTALL=%%~P"
  )
)
>>"%OUT_LOG%" echo [08] install=!INSTALL!
echo Install folder: !INSTALL!

if not defined INSTALL (
  >>"%OUT_LOG%" echo [09] FAIL: could not locate CostFlow install
  echo could not locate CostFlow install > "%MARK_FAIL%"
  echo [ERROR] CostFlow install folder not found.
  goto :failend
)
if not exist "!INSTALL!\CostFlow.exe" (
  >>"%OUT_LOG%" echo [10] FAIL: CostFlow.exe missing in !INSTALL!
  echo install dir has no CostFlow.exe > "%MARK_FAIL%"
  echo [ERROR] CostFlow.exe not found.
  goto :failend
)

REM === Step 0b: read current __version__ ===
if exist "!INSTALL!\_internal\_baked_version.txt" (
  for /f "usebackq delims=" %%V in ("!INSTALL!\_internal\_baked_version.txt") do (
    >>"%OUT_LOG%" echo [11] current_version=%%V
  )
)

REM === Step 0c: check curl/tar ===
>>"%OUT_LOG%" echo [12] check curl
where curl >nul 2>&1
if errorlevel 1 (
  >>"%OUT_LOG%" echo [13] FAIL: curl missing
  echo curl missing > "%MARK_FAIL%"
  echo [ERROR] curl not found. Needs Windows 10 1803+.
  goto :failend
)
>>"%OUT_LOG%" echo [14] check tar
where tar >nul 2>&1
if errorlevel 1 (
  >>"%OUT_LOG%" echo [15] FAIL: tar missing
  echo tar missing > "%MARK_FAIL%"
  echo [ERROR] tar not found. Needs Windows 10 1803+.
  goto :failend
)

set "ZIP=%TEMP%\CostFlow-fix.zip"
set "PKG=%TEMP%\CostFlow-fix-pkg"
set "ZIPURL=%~2"
if not defined ZIPURL set "ZIPURL=https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/CostFlow-2.1.10-test2.zip"
>>"%OUT_LOG%" echo [16] zipurl=!ZIPURL!

REM === Step 1: close CostFlow ===
>>"%OUT_LOG%" echo [17] %time% taskkill CostFlow.exe
echo [1/5] Closing any running CostFlow...
taskkill /im CostFlow.exe /f >nul 2>&1
taskkill /im CostFlow_X.exe /f >nul 2>&1
>>"%OUT_LOG%" echo [18] %time% taskkill done; sleep 6s
ping -n 7 127.0.0.1 >nul
>>"%OUT_LOG%" echo [19] %time% sleep done

REM === Step 2: download ===
>>"%OUT_LOG%" echo [20] %time% START download (curl --progress-bar shows %% in window)
echo [2/5] Downloading 2.1.10-test2 (~240 MB)...
if exist "!ZIP!" del "!ZIP!" >nul 2>&1
REM (Chinese comment removed for pure-ASCII safety)
curl -L --fail --retry 3 --retry-delay 5 -# -o "!ZIP!" "!ZIPURL!"
set "DL_RC=!errorlevel!"
>>"%OUT_LOG%" echo [21] %time% curl exit rc=!DL_RC!
if not "!DL_RC!"=="0" (
  >>"%OUT_LOG%" echo [22] FAIL: curl rc=!DL_RC!
  echo download failed rc=!DL_RC! > "%MARK_FAIL%"
  echo [ERROR] Download failed rc=!DL_RC!
  goto :failend
)
>>"%OUT_LOG%" echo [23] %time% query zip size
set "ZIPSIZE="
for %%S in ("!ZIP!") do set "ZIPSIZE=%%~zS"
>>"%OUT_LOG%" echo [24] %time% zip size=!ZIPSIZE! bytes
if "!ZIPSIZE!"=="" (
  >>"%OUT_LOG%" echo [25] FAIL: zip size empty
  echo zip size empty > "%MARK_FAIL%"
  echo [ERROR] Zip not found after download.
  goto :failend
)
if !ZIPSIZE! LSS 50000000 (
  >>"%OUT_LOG%" echo [26] FAIL: zip too small=!ZIPSIZE!
  echo zip too small=!ZIPSIZE! > "%MARK_FAIL%"
  echo [ERROR] Downloaded file too small.
  goto :failend
)

REM === Step 3: extract ===
>>"%OUT_LOG%" echo [27] %time% START extract
echo [3/5] Extracting (about 30 sec)...
if exist "!PKG!" (
  >>"%OUT_LOG%" echo [28] %time% rmdir old pkg
  rd /s /q "!PKG!"
)
>>"%OUT_LOG%" echo [29] %time% mkdir pkg
md "!PKG!" 2>nul
>>"%OUT_LOG%" echo [30] %time% tar -xf...
tar -xf "!ZIP!" -C "!PKG!"
set "EX_RC=!errorlevel!"
>>"%OUT_LOG%" echo [31] %time% tar rc=!EX_RC!
if not "!EX_RC!"=="0" (
  >>"%OUT_LOG%" echo [32] FAIL: tar rc=!EX_RC!
  echo extract failed rc=!EX_RC! > "%MARK_FAIL%"
  echo [ERROR] Extract failed rc=!EX_RC!.
  goto :failend
)
if not exist "!PKG!\_internal" (
  >>"%OUT_LOG%" echo [33] FAIL: package has no _internal
  echo bad package no _internal > "%MARK_FAIL%"
  echo [ERROR] Package missing _internal.
  goto :failend
)
if not exist "!PKG!\CostFlow.exe" (
  >>"%OUT_LOG%" echo [34] FAIL: package has no CostFlow.exe
  echo bad package no exe > "%MARK_FAIL%"
  echo [ERROR] Package missing CostFlow.exe.
  goto :failend
)

REM === Step 4: robocopy + copy exe ===
>>"%OUT_LOG%" echo [35] %time% START robocopy /MIR (1-3 min)
echo [4/5] Installing (1-3 min - this is the slow step)...
robocopy "!PKG!\_internal" "!INSTALL!\_internal" /MIR /NFL /NDL /NJH /NJS /R:10 /W:3
set "RC=!errorlevel!"
>>"%OUT_LOG%" echo [36] %time% robocopy rc=!RC! (8+=fail)
if !RC! GEQ 8 (
  >>"%OUT_LOG%" echo [37] FAIL: robocopy rc=!RC!
  echo robocopy failed rc=!RC! > "%MARK_FAIL%"
  echo [ERROR] robocopy rc=!RC!. Close CostFlow + reboot + retry.
  goto :failend
)
>>"%OUT_LOG%" echo [38] %time% START copy exe
copy /y "!PKG!\CostFlow.exe" "!INSTALL!\CostFlow.exe" >nul
set "CP_RC=!errorlevel!"
>>"%OUT_LOG%" echo [39] %time% exe copy rc=!CP_RC!
if not "!CP_RC!"=="0" (
  >>"%OUT_LOG%" echo [40] FAIL: copy rc=!CP_RC!
  echo exe copy failed rc=!CP_RC! > "%MARK_FAIL%"
  echo [ERROR] Could not replace CostFlow.exe rc=!CP_RC!
  goto :failend
)

REM === Step 4b: verify new __version__ on disk ===
if exist "!INSTALL!\_internal\_baked_version.txt" (
  for /f "usebackq delims=" %%V in ("!INSTALL!\_internal\_baked_version.txt") do (
    >>"%OUT_LOG%" echo [41] post-swap version=%%V
  )
)

REM === Step 5: cleanup + restart ===
>>"%OUT_LOG%" echo [42] %time% START cleanup
echo [5/5] Cleaning up and restarting...
rd /s /q "!PKG!" >nul 2>&1
del "!ZIP!" >nul 2>&1

> "%MARK_OK%" echo updated to 2.1.10-test2 at %date% %time%
>>"%OUT_LOG%" echo [43] %time% wrote OK marker

>>"%OUT_LOG%" echo [44] %time% start CostFlow.exe (detached)
start "" "!INSTALL!\CostFlow.exe"
>>"%OUT_LOG%" echo [45] %time% start cmd issued (no rc available for start)

REM Wait a moment so we can verify the new process is alive
ping -n 4 127.0.0.1 >nul
tasklist /fi "IMAGENAME eq CostFlow.exe" /fo csv 2>nul | find "CostFlow.exe" >nul
if errorlevel 1 (
  >>"%OUT_LOG%" echo [46] WARN: CostFlow.exe NOT seen in tasklist after 3s - relaunch likely failed
  echo [WARNING] CostFlow may not have restarted. Try double-click the desktop shortcut.
) else (
  >>"%OUT_LOG%" echo [47] OK: CostFlow.exe is alive after relaunch
)

echo(
echo ====================================
echo   SUCCESS - upgraded to 2.1.10-test2
echo ====================================
echo CostFlow should reopen automatically.
echo If not, double-click the desktop shortcut.
echo(
echo Full log: %OUT_LOG%
echo Press any key to close this window...
pause >nul
exit /b 0

:failend
>>"%OUT_LOG%" echo [99] %time% END of script (failed branch)
echo(
echo ====================================
echo   FAILED - see details above
echo ====================================
echo Log: %OUT_LOG%
echo(
echo If this keeps failing:
echo   1) Make sure CostFlow is fully closed (Task Manager)
echo   2) Reboot Windows, then double-click this tool again
echo   3) Send %OUT_LOG% to your administrator
echo(
echo Press any key to close this window...
pause >nul
exit /b 1
