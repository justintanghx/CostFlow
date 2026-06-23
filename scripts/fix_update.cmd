@echo off
setlocal enableextensions enabledelayedexpansion
title CostFlow Repair Update
echo(
echo ====================================
echo   CostFlow  -  Repair / Update
echo ====================================
echo(
set "INSTALL=%~1"
if not defined INSTALL (
  for /f "tokens=2,*" %%a in ('reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1" /v InstallLocation 2^>nul ^| findstr /i InstallLocation') do set "INSTALL=%%b"
)
if not defined INSTALL set "INSTALL=%LOCALAPPDATA%\Programs\CostFlow"
set "ZIPURL=%~2"
if not defined ZIPURL set "ZIPURL=https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/CostFlow-2.1.6.zip"
echo Install folder: !INSTALL!
echo(
if not exist "!INSTALL!\CostFlow.exe" (
  echo [ERROR] CostFlow.exe was not found in the folder above.
  echo Please contact your administrator.
  goto :theend
)
where curl >nul 2>&1
if errorlevel 1 ( echo [ERROR] 'curl' is missing. Needs Windows 10 1803 or newer. & goto :theend )
where tar >nul 2>&1
if errorlevel 1 ( echo [ERROR] 'tar' is missing. Needs Windows 10 1803 or newer. & goto :theend )
set "ZIP=%TEMP%\CostFlow-fix.zip"
set "PKG=%TEMP%\CostFlow-fix-pkg"
echo [1/4] Closing CostFlow ...
taskkill /im CostFlow.exe /f >nul 2>&1
ping -n 3 127.0.0.1 >nul
echo [2/4] Downloading latest version (about 240 MB), please wait ...
curl -L --fail -o "!ZIP!" "!ZIPURL!"
if errorlevel 1 ( echo [ERROR] Download failed. Check network and try again. & goto :theend )
echo [3/4] Installing new version ...
if exist "!PKG!" rd /s /q "!PKG!"
md "!PKG!" 2>nul
tar -xf "!ZIP!" -C "!PKG!"
if errorlevel 1 ( echo [ERROR] Extract failed. & goto :theend )
robocopy "!PKG!\_internal" "!INSTALL!\_internal" /MIR /NFL /NDL /NJH /NJS /R:3 /W:2 >nul
copy /y "!PKG!\CostFlow.exe" "!INSTALL!\CostFlow.exe" >nul
rd /s /q "!PKG!" >nul 2>&1
del "!ZIP!" >nul 2>&1
echo [4/4] Restarting CostFlow ...
start "" "!INSTALL!\CostFlow.exe"
echo(
echo Success!  CostFlow has been updated to the latest version.
echo From now on, updates will install automatically.
:theend
echo(
echo Press any key to close this window ...
pause >nul
