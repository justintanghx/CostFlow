<#
  Re-pack the already-built dist (MY 2.1.16 code) into a CLEAN output dir and upload to COS.
  dist\CostFlow is already baked 2.1.16 with the fix; PyInstaller is NOT re-run.
#>
throw "This unsigned release script is retired; use scripts/release_226_cos.py with the exclusive release lock for authorized signed releases."

$ErrorActionPreference = "Stop"
$repo = "C:\Users\thuai\Code_project\CostFlow\.claude\worktrees\sharp-proskuriakova-5ec875"
$out  = "$repo\release_test_2116"
$vpk  = "$env:USERPROFILE\.dotnet\tools\vpk.exe"
$cos  = "$env:USERPROFILE\AppData\Local\Python\pythoncore-3.14-64\Scripts\coscmd.exe"
$prefix = "costflow/velopack"
function Step($m){ Write-Host ""; Write-Host "=== $m ===" -ForegroundColor Cyan }

Step "verify dist is MY 2.1.16"
$baked = Get-Content "$repo\dist\CostFlow\_internal\_baked_version.txt"
Write-Host "dist baked = $baked"
if ($baked -ne "2.1.16") { throw "dist not baked 2.1.16 (got $baked)" }

Step "fresh output dir"
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Path $out | Out-Null

Step "vpk pack 2.1.16 (clean dir, full only, unsigned)"
& $vpk pack `
    --packId CostFlow `
    --packVersion 2.1.16 `
    --packDir "$repo\dist\CostFlow" `
    --mainExe CostFlow.exe `
    --outputDir $out `
    --packTitle "CostFlow" `
    --packAuthors "CostFlow Internal"
if ($LASTEXITCODE -ne 0) { throw "vpk pack failed rc=$LASTEXITCODE" }
Get-ChildItem $out | Select-Object Name,@{N='MB';E={[math]::Round($_.Length/1MB,1)}} | Format-Table -AutoSize

Step "upload to COS velopack channel"
foreach ($f in (Get-ChildItem $out -File)) {
  $remote = "$prefix/$($f.Name)"
  Write-Host "  upload $($f.Name) -> $remote"
  & $cos upload $f.FullName $remote
  if ($LASTEXITCODE -ne 0) { throw "coscmd upload failed $($f.Name)" }
}

Step "verify COS releases.win.json"
Start-Sleep -Seconds 2
$r = Invoke-WebRequest "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/$prefix/releases.win.json" -UseBasicParsing -TimeoutSec 20
($r.Content | ConvertFrom-Json).Assets | Select-Object Version,Type,FileName | Format-Table -AutoSize
Write-Host ""
Write-Host "REPACK+UPLOAD DONE: 2.1.16 (MY fix) on COS" -ForegroundColor Green
