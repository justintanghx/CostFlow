@echo off
setlocal enableextensions enabledelayedexpansion
title CostFlow Update Diagnostic (auto-detect install path)

set "OUT=%USERPROFILE%\Desktop\costflow_update_diag.txt"

> "%OUT%" echo === CostFlow Update Diagnostic ===
>>"%OUT%" echo Generated: %date% %time%
>>"%OUT%" echo USERNAME: %USERNAME%
>>"%OUT%" echo LOCALAPPDATA: %LOCALAPPDATA%
>>"%OUT%" echo TEMP: %TEMP%
>>"%OUT%" echo APPDATA: %APPDATA%
>>"%OUT%" echo.

>>"%OUT%" echo === 0) Auto-detect CostFlow install path ===
set "INSTALL="

REM Method 1: from running process
for /f "tokens=*" %%P in ('wmic process where "name='CostFlow.exe'" get executablepath /value 2^>nul ^| find "ExecutablePath="') do (
  set "LINE=%%P"
  set "EXE=!LINE:ExecutablePath=!"
  set "EXE=!EXE:~1!"
  if defined EXE (
    for %%F in ("!EXE!") do set "INSTALL=%%~dpF"
    if defined INSTALL set "INSTALL=!INSTALL:~0,-1!"
    >>"%OUT%" echo Method 1 (running process): !INSTALL!
  )
)

REM Method 2: from Inno Setup uninstall registry (HKCU)
if not defined INSTALL (
  for /f "tokens=2,*" %%a in ('reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1" /v InstallLocation 2^>nul ^| findstr /i InstallLocation') do (
    set "INSTALL=%%b"
    if defined INSTALL (
      if "!INSTALL:~-1!"=="\" set "INSTALL=!INSTALL:~0,-1!"
      >>"%OUT%" echo Method 2 (HKCU Inno Setup registry): !INSTALL!
    )
  )
)

REM Method 3: from HKLM uninstall registry (admin install)
if not defined INSTALL (
  for /f "tokens=2,*" %%a in ('reg query "HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1" /v InstallLocation 2^>nul ^| findstr /i InstallLocation') do (
    set "INSTALL=%%b"
    if defined INSTALL (
      if "!INSTALL:~-1!"=="\" set "INSTALL=!INSTALL:~0,-1!"
      >>"%OUT%" echo Method 3 (HKLM Inno Setup registry): !INSTALL!
    )
  )
)

REM Method 4: scan common locations
if not defined INSTALL (
  for %%P in (
    "%LOCALAPPDATA%\Programs\CostFlow"
    "C:\Program Files\CostFlow"
    "C:\Program Files (x86)\CostFlow"
    "D:\ProgramFiles\CostFlow"
    "D:\Program Files\CostFlow"
    "D:\CostFlow"
    "E:\CostFlow"
  ) do (
    if not defined INSTALL if exist "%%~P\CostFlow.exe" (
      set "INSTALL=%%~P"
      >>"%OUT%" echo Method 4 (common path scan): !INSTALL!
    )
  )
)

if not defined INSTALL (
  >>"%OUT%" echo NOT FOUND - tried running process / HKCU / HKLM registry / 7 common paths
  >>"%OUT%" echo Please open CostFlow shortcut, right-click, Properties, copy the Target field.
) else (
  >>"%OUT%" echo Final install dir: !INSTALL!
  if exist "!INSTALL!\CostFlow.exe" (
    for %%I in ("!INSTALL!\CostFlow.exe") do >>"%OUT%" echo CostFlow.exe: %%~zI bytes, modified %%~tI
  )
)
>>"%OUT%" echo.

>>"%OUT%" echo === 1) Installed __version__ (from auto-detected dir) ===
if defined INSTALL (
  if exist "!INSTALL!\_internal\_baked_version.txt" (
    >>"%OUT%" echo Path: !INSTALL!\_internal\_baked_version.txt
    >>"%OUT%" echo Version:
    type "!INSTALL!\_internal\_baked_version.txt" >> "%OUT%"
    >>"%OUT%" echo.
  ) else (
    >>"%OUT%" echo NOT FOUND at !INSTALL!\_internal\_baked_version.txt
  )
)
>>"%OUT%" echo.

>>"%OUT%" echo === 2) costflow_update.log (helper actually ran?) ===
if exist "%TEMP%\costflow_update.log" (
  >>"%OUT%" echo (File present. Check that 'install=' line matches your CostFlow path above!
  >>"%OUT%" echo  If install= shows pytest-of-thuai\... that is OLD sandbox test residue, NOT real update.)
  type "%TEMP%\costflow_update.log" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING - helper never started
)
>>"%OUT%" echo.

>>"%OUT%" echo === 3) costflow_update_staged.txt (stage_and_relaunch ran?) ===
if exist "%TEMP%\costflow_update_staged.txt" (
  >>"%OUT%" echo (File present. Check that 'install=' matches your CostFlow path above.)
  type "%TEMP%\costflow_update_staged.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING - stage_and_relaunch never ran
)
>>"%OUT%" echo.

>>"%OUT%" echo === 4) UPDATE_HELPER_ALIVE marker (helper started for real?) ===
if exist "%LOCALAPPDATA%\CostFlow\UPDATE_HELPER_ALIVE.txt" (
  type "%LOCALAPPDATA%\CostFlow\UPDATE_HELPER_ALIVE.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING - helper cmd.exe did not start at all
)
>>"%OUT%" echo.

>>"%OUT%" echo === 5) UPDATE_OK marker ===
if exist "%LOCALAPPDATA%\CostFlow\UPDATE_OK.txt" (
  type "%LOCALAPPDATA%\CostFlow\UPDATE_OK.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING
)
>>"%OUT%" echo.

>>"%OUT%" echo === 6) UPDATE_FAILED marker ===
if exist "%LOCALAPPDATA%\CostFlow\UPDATE_FAILED.txt" (
  type "%LOCALAPPDATA%\CostFlow\UPDATE_FAILED.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING
)
>>"%OUT%" echo.

>>"%OUT%" echo === 7) CostFlow boot log (in-app, from %%APPDATA%%) ===
if exist "%APPDATA%\CostFlow\boot.log" (
  >>"%OUT%" echo Last 30 lines of CostFlow startup log:
  >>"%OUT%" echo ---
  powershell -nop -c "Get-Content '%APPDATA%\CostFlow\boot.log' -Tail 30" >> "%OUT%" 2>nul
  >>"%OUT%" echo ---
) else (
  >>"%OUT%" echo MISSING - app self-logging not yet present in your installed version
)
>>"%OUT%" echo.

>>"%OUT%" echo === 8) helper cmd script (the actual script written by stage_and_relaunch) ===
if exist "%TEMP%\costflow_apply_update.cmd" (
  for %%I in ("%TEMP%\costflow_apply_update.cmd") do >>"%OUT%" echo Size: %%~zI bytes, modified: %%~tI
  >>"%OUT%" echo Content (full):
  >>"%OUT%" echo ---START---
  type "%TEMP%\costflow_apply_update.cmd" >> "%OUT%"
  >>"%OUT%" echo ---END---
) else (
  >>"%OUT%" echo MISSING - cmd helper script does not exist
)
>>"%OUT%" echo.

>>"%OUT%" echo === Done ===

echo.
echo Diagnostic saved to: %OUT%
echo.
echo Opening notepad...
start notepad "%OUT%"
echo.
echo Send a screenshot of notepad back.
echo Press any key to close...
pause >nul
