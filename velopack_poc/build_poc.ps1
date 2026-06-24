<#
.SYNOPSIS
  M1 POC 一键构建脚本: PyInstaller hello-world + vpk pack + Inno Setup Full Setup wrapper.

.DESCRIPTION
  Velopack POC 流程:
    1. PyInstaller 打包 hello_world.py → dist/HelloWorld/
    2. vpk pack → release_out/ 含 nupkg + RELEASES + HelloWorld-Setup.exe
    3. 启动本地 HTTP 服务器 (python -m http.server 8000) 模拟 COS
    4. 拷 Velopack Setup.exe + bundles dummy + CA cer + InstallCert.ps1 + 7za.exe 到 dist_full/
    5. ISCC.exe 编译 FullSetup.iss → HelloWorld-Full-Setup-x.y.z.exe
    6. 验证: 双击 Full Setup → CA 装好 → bundles 解压 → Velopack 装代码 → 启动

.PARAMETER Version
  POC 版本号 (默认 0.0.1)

.PARAMETER PfxPath
  code-signing.pfx 路径 (gen_signing_cert.ps1 产物)

.PARAMETER PfxPassword
  pfx 密码

.PARAMETER CertCerPath
  costflow_ca.cer 路径 (公钥, 给 Full Setup 内嵌)

.PARAMETER Skip
  跳过某些步骤 ("build","vpk","fullsetup")

.EXAMPLE
  .\build_poc.ps1 -Version 0.0.1 -PfxPath C:\CostFlowSigningCerts\code-signing.pfx -PfxPassword <密码> -CertCerPath C:\CostFlowSigningCerts\costflow_ca.cer
#>
[CmdletBinding()]
param(
    [string]$Version = "0.0.1",
    [string]$PfxPath = "C:\CostFlowSigningCerts\code-signing.pfx",
    [string]$PfxPassword,
    [string]$CertCerPath = "C:\CostFlowSigningCerts\costflow_ca.cer",
    [string[]]$Skip = @()
)

$ErrorActionPreference = "Stop"
$pocDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$repoRoot = Split-Path -Parent $pocDir
Set-Location $repoRoot

Write-Host "=== Velopack POC Build (v$Version) ===" -ForegroundColor Cyan
Write-Host "POC dir: $pocDir"
Write-Host "Repo:    $repoRoot"
Write-Host ""

# ================================
# 前置: 检查工具
# ================================
$tools = @{
    "python"     = (Get-Command python -ErrorAction SilentlyContinue)
    "pyinstaller"= $null  # 通过 python -m PyInstaller 调
    "dotnet"     = (Get-Command dotnet -ErrorAction SilentlyContinue)
    "vpk"        = (Get-Command vpk -ErrorAction SilentlyContinue)
    "iscc"       = $null  # Inno Setup, 在 LocalAppData 里
}
$isccPath = "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
if (Test-Path $isccPath) { $tools["iscc"] = $isccPath }

Write-Host "Tools:"
foreach ($k in $tools.Keys) {
    $v = $tools[$k]
    if ($v) {
        $src = if ($v -is [string]) { $v } else { $v.Source }
        Write-Host "  ✅ $k => $src"
    } else {
        Write-Host "  ❌ $k (missing)" -ForegroundColor Yellow
    }
}
Write-Host ""

if (-not $tools["python"]) { throw "python not in PATH" }
if (-not $tools["dotnet"]) { throw ".NET 8 SDK not installed. Run: winget install Microsoft.DotNet.SDK.8" }
if (-not $tools["vpk"]) { throw "vpk CLI not installed. Run: dotnet tool install -g vpk" }
if (-not $tools["iscc"]) { throw "Inno Setup 6 ISCC.exe not found at $isccPath" }
if (-not (Test-Path $PfxPath)) { throw "PFX not found: $PfxPath. Run scripts\gen_signing_cert.ps1 first." }
if (-not (Test-Path $CertCerPath)) { throw "CA cer not found: $CertCerPath" }
if (-not $PfxPassword) { throw "PfxPassword 必须传 (vpk pack 用)" }

# ================================
# Step 1: PyInstaller hello_world
# ================================
if ($Skip -notcontains "build") {
    Write-Host "[1/3] PyInstaller hello_world..." -ForegroundColor Green
    Remove-Item -Recurse -Force "$pocDir\dist","$pocDir\build" -ErrorAction SilentlyContinue
    Push-Location $pocDir
    python -m PyInstaller HelloWorld.spec --noconfirm --log-level WARN
    Pop-Location
    if (-not (Test-Path "$pocDir\dist\HelloWorld\HelloWorld.exe")) {
        throw "PyInstaller failed - HelloWorld.exe missing"
    }
    Write-Host "  ✅ dist/HelloWorld/HelloWorld.exe built"
} else { Write-Host "[1/3] SKIPPED (build)" }

# ================================
# Step 2: vpk pack
# ================================
if ($Skip -notcontains "vpk") {
    Write-Host ""
    Write-Host "[2/3] vpk pack..." -ForegroundColor Green
    Remove-Item -Recurse -Force "$pocDir\release_out" -ErrorAction SilentlyContinue
    & vpk pack `
        --packId HelloWorld `
        --packVersion $Version `
        --packDir "$pocDir\dist\HelloWorld" `
        --mainExe HelloWorld.exe `
        --outputDir "$pocDir\release_out" `
        --packTitle "Velopack POC Hello World" `
        --packAuthors "CostFlow Internal" `
        --signParams "/f `"$PfxPath`" /p $PfxPassword /td sha256 /fd sha256 /tr http://timestamp.digicert.com"
    if ($LASTEXITCODE -ne 0) { throw "vpk pack failed with exit code $LASTEXITCODE" }
    Get-ChildItem "$pocDir\release_out" | ForEach-Object {
        Write-Host "  ✅ $($_.Name) ($([math]::Round($_.Length / 1MB, 1)) MB)"
    }
} else { Write-Host "[2/3] SKIPPED (vpk)" }

# ================================
# Step 3: Inno Setup Full Setup wrapper
# ================================
if ($Skip -notcontains "fullsetup") {
    Write-Host ""
    Write-Host "[3/3] Inno Setup Full Setup wrapper..." -ForegroundColor Green

    $distFull = "$pocDir\dist_full"
    Remove-Item -Recurse -Force $distFull -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $distFull | Out-Null

    # 拷各产物到 dist_full/
    Copy-Item $CertCerPath "$distFull\costflow_ca.cer"
    Copy-Item "$pocDir\InstallCert.ps1" "$distFull\InstallCert.ps1"

    # M1: 假 bundles.7z (10MB dummy text)
    $bundleTmp = "$pocDir\bundle_tmp"
    Remove-Item -Recurse -Force $bundleTmp -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $bundleTmp | Out-Null
    "POC dummy bundle content. Real bundles will be translation_model + ollama_runtime." | Out-File "$bundleTmp\dummy.txt" -Encoding UTF8
    # 给个 ~10MB 的随机数据让 7z 不至于太小
    $bytes = New-Object byte[] 10485760
    (New-Object Random).NextBytes($bytes)
    [IO.File]::WriteAllBytes("$bundleTmp\fake_model.bin", $bytes)

    # 用 7za 打 7z (winget 装 7-Zip 即有, 或用内置 tar)
    # POC 简化: 直接用 tar 打 zip 替代 7z
    Push-Location $bundleTmp
    tar -caf "$distFull\bundles.7z" *
    Pop-Location
    Remove-Item -Recurse -Force $bundleTmp

    # 7za.exe - 在 Full Setup 安装时用来解压 bundles.7z 到 %APPDATA%
    # 简化: M1 POC 用 tar 替代 (Win 10+ 自带 tar) → 改 FullSetup.iss 用 tar 而非 7za
    # 暂时先放个空文件占位让 ISCC 不报错
    "" | Out-File "$distFull\7za.exe" -Encoding ASCII -NoNewline

    # Velopack Setup.exe
    $vpSetup = Get-ChildItem "$pocDir\release_out\HelloWorld-Setup.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $vpSetup) { throw "Velopack Setup.exe not found in release_out" }
    Copy-Item $vpSetup.FullName "$distFull\HelloWorld-Setup.exe"

    # 编译 Inno Setup
    Push-Location $pocDir
    & $tools["iscc"] FullSetup.iss
    if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE" }
    Pop-Location

    $output = Get-ChildItem "$pocDir\Output\HelloWorld-Full-Setup-*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $output) { throw "Inno Setup output not found" }
    Write-Host "  ✅ $($output.Name) ($([math]::Round($output.Length / 1MB, 1)) MB)"
} else { Write-Host "[3/3] SKIPPED (fullsetup)" }

Write-Host ""
Write-Host "=== POC Build Complete ===" -ForegroundColor Cyan
Write-Host ""
Write-Host "Next steps:"
Write-Host "  1. 起本地 HTTP 服务器: cd $pocDir\release_out; python -m http.server 8000"
Write-Host "  2. 装 HelloWorld-Full-Setup-$Version.exe (在 Output/)"
Write-Host "  3. 启动 HelloWorld, 点 '检查更新' → 应该说没有新版"
Write-Host "  4. bump VERSION 到 0.0.2, 重跑 build_poc.ps1, 把新 release_out 覆盖到 http.server 目录"
Write-Host "  5. 再点 '下载 + 应用更新' → Velopack 应自动升级 + 重启到 0.0.2"
