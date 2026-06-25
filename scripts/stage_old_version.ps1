<#
  Run AFTER build_test_unsigned.ps1 finishes (2.1.16 with fix on COS).
  Goal: make the local install run MY new code, but think it is an OLD version,
  so when owner opens it, it detects COS 2.1.16 and demonstrates the upgrade UX.

  Steps:
    1. Apply 2.1.16 nupkg locally (install MY fixed code as current).
    2. Downgrade current\sq.version <version> to 2.1.15 (the "change version number" trick).
    3. Stop any running CostFlow so owner can open it fresh.
  All native (Update.exe via PowerShell), real filesystem.
#>
$ErrorActionPreference = "Continue"
$repo = "C:\Users\thuai\Code_project\CostFlow\.claude\worktrees\sharp-proskuriakova-5ec875"
$base = "C:\Users\thuai\AppData\Local\CostFlow"
$upd  = "$base\Update.exe"
$sq   = "$base\current\sq.version"
$nupkg = "$repo\release_test_2116\CostFlow-2.1.16-full.nupkg"
function Ver { (Select-String -Path $sq -Pattern '<version>([^<]+)</version>').Matches.Groups[1].Value }
function Stamp($m){ Write-Host ("[{0}] {1}" -f (Get-Date -Format HH:mm:ss), $m) }

if (-not (Test-Path $nupkg)) { Stamp "FAIL: 2.1.16 nupkg not found at $nupkg (build not done?)"; exit 1 }

Stamp "before: installed sq.version = $(Ver)"
Get-Process CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

Stamp "apply 2.1.16 locally (install MY fixed code)..."
$p = Start-Process $upd -ArgumentList 'apply','--package',"`"$nupkg`"",'--silent','--norestart' -PassThru -Wait
Start-Sleep -Seconds 3
Stamp "after apply: installed sq.version = $(Ver)  (expect 2.1.16)"

Get-Process CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

Stamp "downgrade sq.version 2.1.16 -> 2.1.15 (so it detects COS 2.1.16 as update)..."
$xml = Get-Content $sq -Raw
$xml2 = $xml -replace '<version>[^<]+</version>', '<version>2.1.15</version>'
$utf8 = New-Object System.Text.UTF8Encoding $true   # sq.version is utf-8 with BOM in Velopack
[System.IO.File]::WriteAllText($sq, $xml2, $utf8)
Stamp "now sq.version = $(Ver)  (exe is MY 2.1.16 code, but reports 2.1.15)"

Stamp "DONE. Tell owner to open CostFlow. It will detect 2.1.16 and run the upgrade."
Stamp "Watch logs: $env:APPDATA\CostFlow\update.log  and  boot.log"
