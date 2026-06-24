@echo off
setlocal enableextensions
title CostFlow Update Diagnostic

set "OUT=%USERPROFILE%\Desktop\costflow_update_diag.txt"

> "%OUT%" echo === CostFlow Update Diagnostic ===
>>"%OUT%" echo Generated: %date% %time%
>>"%OUT%" echo USERNAME: %USERNAME%
>>"%OUT%" echo LOCALAPPDATA: %LOCALAPPDATA%
>>"%OUT%" echo TEMP: %TEMP%
>>"%OUT%" echo.

>>"%OUT%" echo === 1) costflow_update.log (helper actually ran?) ===
if exist "%TEMP%\costflow_update.log" (
  type "%TEMP%\costflow_update.log" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING - helper never started
)
>>"%OUT%" echo.

>>"%OUT%" echo === 2) costflow_update_staged.txt (stage_and_relaunch ran?) ===
if exist "%TEMP%\costflow_update_staged.txt" (
  type "%TEMP%\costflow_update_staged.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING - stage_and_relaunch never ran
)
>>"%OUT%" echo.

>>"%OUT%" echo === 3) UPDATE_OK marker ===
if exist "%LOCALAPPDATA%\CostFlow\UPDATE_OK.txt" (
  type "%LOCALAPPDATA%\CostFlow\UPDATE_OK.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING
)
>>"%OUT%" echo.

>>"%OUT%" echo === 4) UPDATE_FAILED marker ===
if exist "%LOCALAPPDATA%\CostFlow\UPDATE_FAILED.txt" (
  type "%LOCALAPPDATA%\CostFlow\UPDATE_FAILED.txt" >> "%OUT%"
) else (
  >>"%OUT%" echo MISSING
)
>>"%OUT%" echo.

>>"%OUT%" echo === 5) installed __version__ (baked into dist) ===
if exist "%LOCALAPPDATA%\Programs\CostFlow\_internal\_baked_version.txt" (
  >>"%OUT%" echo Path: %LOCALAPPDATA%\Programs\CostFlow\_internal\_baked_version.txt
  >>"%OUT%" echo Version:
  type "%LOCALAPPDATA%\Programs\CostFlow\_internal\_baked_version.txt" >> "%OUT%"
  >>"%OUT%" echo.
)
if exist "D:\ProgramFiles\CostFlow\_internal\_baked_version.txt" (
  >>"%OUT%" echo Path: D:\ProgramFiles\CostFlow\_internal\_baked_version.txt
  >>"%OUT%" echo Version:
  type "D:\ProgramFiles\CostFlow\_internal\_baked_version.txt" >> "%OUT%"
  >>"%OUT%" echo.
)
if exist "C:\Program Files\CostFlow\_internal\_baked_version.txt" (
  >>"%OUT%" echo Path: C:\Program Files\CostFlow\_internal\_baked_version.txt
  >>"%OUT%" echo Version:
  type "C:\Program Files\CostFlow\_internal\_baked_version.txt" >> "%OUT%"
  >>"%OUT%" echo.
)
>>"%OUT%" echo.

>>"%OUT%" echo === 6) helper cmd script itself (first 30 lines) ===
if exist "%TEMP%\costflow_apply_update.cmd" (
  for %%I in ("%TEMP%\costflow_apply_update.cmd") do >>"%OUT%" echo Size: %%~zI bytes
  >>"%OUT%" echo Content:
  >>"%OUT%" echo ---START---
  type "%TEMP%\costflow_apply_update.cmd" >> "%OUT%"
  >>"%OUT%" echo ---END---
) else (
  >>"%OUT%" echo MISSING - cmd helper script does not exist; Popen failed or auto-deleted
)
>>"%OUT%" echo.

>>"%OUT%" echo === 7) Costflow install dir listing ===
if exist "%LOCALAPPDATA%\Programs\CostFlow\CostFlow.exe" (
  for %%I in ("%LOCALAPPDATA%\Programs\CostFlow\CostFlow.exe") do >>"%OUT%" echo CostFlow.exe size: %%~zI bytes modified: %%~tI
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
echo Press any key to close this window...
pause >nul
