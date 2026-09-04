<#
  Test build (unsigned) to verify upgrade UX. NOT a release, NOT the 1.4GB Full Setup.
  Bump __version__ -> PyInstaller -> vpk pack (no signing) -> upload COS velopack channel.
  Usage: -Version 2.1.16
#>
param([Parameter(Mandatory=$true)][string]$Version)

throw "This unsigned release script is retired; use scripts/release_226_cos.py with the exclusive release lock for authorized signed releases."

$ErrorActionPreference = "Stop"
$repo = "C:\Users\thuai\Code_project\CostFlow\.claude\worktrees\sharp-proskuriakova-5ec875"
Set-Location $repo
$env:PATH = $env:PATH + ";$env:USERPROFILE\.dotnet\tools"
function Step($m){ Write-Host ""; Write-Host "=== $m ===" -ForegroundColor Cyan }

Step "1 set __version__ = $Version (no BOM)"
$initPath = "$repo\costflow\__init__.py"
$content = Get-Content $initPath -Raw
$new = $content -replace '__version__ = "[^"]*"', "__version__ = `"$Version`""
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($initPath, $new, $utf8NoBom)
Get-Content $initPath | Select-String '__version__'

Step "2 PyInstaller (~5-10 min)"
Remove-Item -Recurse -Force "$repo\build","$repo\dist" -ErrorAction SilentlyContinue
python -m PyInstaller CostFlow.spec --noconfirm --log-level WARN
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed rc=$LASTEXITCODE" }
Write-Host "dist baked: $(Get-Content "$repo\dist\CostFlow\_internal\_baked_version.txt" -ErrorAction SilentlyContinue)"

Step "3 vpk pack (unsigned)"
$vpk = "$env:USERPROFILE\.dotnet\tools\vpk.exe"
& $vpk pack `
    --packId CostFlow `
    --packVersion $Version `
    --packDir "$repo\dist\CostFlow" `
    --mainExe CostFlow.exe `
    --outputDir "$repo\release_out" `
    --packTitle "CostFlow" `
    --packAuthors "CostFlow Internal"
if ($LASTEXITCODE -ne 0) { throw "vpk pack failed rc=$LASTEXITCODE" }
Get-ChildItem "$repo\release_out" -Filter "*$Version*" | Select-Object Name,@{N='MB';E={[math]::Round($_.Length/1MB,1)}}

Step "4 upload COS velopack channel (nupkg + releases.win.json)"
$cos = "$env:USERPROFILE\AppData\Local\Python\pythoncore-3.14-64\Scripts\coscmd.exe"
$prefix = "costflow/velopack"
$toUpload = @()
$toUpload += Get-ChildItem "$repo\release_out" -Filter "CostFlow-$Version-*.nupkg"
$toUpload += Get-ChildItem "$repo\release_out" -Filter "releases.win.json"
$toUpload += Get-ChildItem "$repo\release_out" -Filter "assets.win.json" -ErrorAction SilentlyContinue
foreach ($f in $toUpload) {
  $remote = "$prefix/$($f.Name)"
  Write-Host "  upload $($f.Name) -> $remote"
  & $cos upload $f.FullName $remote
  if ($LASTEXITCODE -ne 0) { throw "coscmd upload failed $($f.Name)" }
}

Step "5 verify COS releases.win.json"
Start-Sleep -Seconds 2
$r = Invoke-WebRequest "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/$prefix/releases.win.json" -UseBasicParsing -TimeoutSec 15
($r.Content | ConvertFrom-Json).Assets | Select-Object Version,Type,FileName | Format-Table -AutoSize

Write-Host ""
Write-Host "BUILD+UPLOAD DONE: $Version" -ForegroundColor Green
