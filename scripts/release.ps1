<#
.SYNOPSIS
  一键发布新版本 CostFlow (Velopack 流程).

.DESCRIPTION
  把以下流程合成一个命令:
  1. 改 costflow/__init__.py 的 __version__ 到新版本号
  2. PyInstaller 重建 dist/CostFlow/
  3. vpk pack 签名打更新包 (Velopack)
  4. (可选) 重打 Full Setup 给新用户
  5. coscmd 上传 release_out/ 到 COS
  6. 自动校验产物可访问

  一次性准备 (仅做一次):
  - winget install Microsoft.DotNet.SDK.8
  - dotnet tool install -g vpk
  - winget install JRSoftware.InnoSetup
  - .\scripts\gen_signing_cert.ps1 -OutputDir C:\CostFlowSigningCerts (输入 PFX 密码)
  - 把 PFX 密码存到环境变量: $env:COSTFLOW_PFX_PASSWORD = "..." (或装到 Windows 凭据)

.PARAMETER Version
  新版本号 (e.g., 2.1.13). 必填.

.PARAMETER FullSetup
  也重建 Full Setup .exe (~1.4GB, 仅在 bundles 或 CA 变化时需要).
  普通发版不传这个, 老用户走 Velopack 增量更新即可.

.PARAMETER SkipBuild
  跳过 PyInstaller (复用现有 dist, 仅 vpk pack + 上传).

.PARAMETER PfxPath
  代码签名 PFX 路径. 默认 C:\CostFlowSigningCerts\code-signing.pfx.

.PARAMETER DryRun
  打包但不上传 COS (本地验证用).

.EXAMPLE
  # 普通版本升级 (大多数情况)
  .\scripts\release.ps1 -Version 2.1.13
  → ~10 分钟, 老用户开 app 自动收到更新提示

.EXAMPLE
  # bundles 或 CA 变化时
  .\scripts\release.ps1 -Version 2.2.0 -FullSetup
  → ~25 分钟, 也重打 Full Setup 给新用户

.EXAMPLE
  # 本地验证不上传
  .\scripts\release.ps1 -Version 2.1.13 -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [string]$Version,

    [switch]$FullSetup,
    [switch]$SkipBuild,
    [switch]$DryRun,

    [string]$PfxPath = "C:\CostFlowSigningCerts\code-signing.pfx",
    [string]$CaCerPath = "C:\CostFlowSigningCerts\costflow_ca.cer",
    [string]$BundleDir = "dist\CostFlow_bundles",
    [string]$CosPrefix = "costflow/velopack"
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)
Set-Location $repoRoot
$env:PATH = $env:PATH + ";$env:USERPROFILE\.dotnet\tools"

function Step($n, $msg) {
    Write-Host ""
    Write-Host "=== [$n] $msg ===" -ForegroundColor Cyan
}

# ============================================================================
# 前置检查
# ============================================================================
Step "0/6" "前置检查"

if (-not (Test-Path $PfxPath)) {
    Write-Error "PFX 找不到: $PfxPath. 先跑 scripts\gen_signing_cert.ps1 生成 CA."
    exit 1
}

$pfxPwd = $env:COSTFLOW_PFX_PASSWORD
# setx 写的持久环境变量, 已运行进程的子进程拿不到 process env 快照, 但能从注册表 User/Machine 作用域读到。
if (-not $pfxPwd) { $pfxPwd = [System.Environment]::GetEnvironmentVariable("COSTFLOW_PFX_PASSWORD", "User") }
if (-not $pfxPwd) { $pfxPwd = [System.Environment]::GetEnvironmentVariable("COSTFLOW_PFX_PASSWORD", "Machine") }
if (-not $pfxPwd) {
    $secure = Read-Host -AsSecureString "输入 PFX 密码"
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $pfxPwd = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
}

$vpk = "$env:USERPROFILE\.dotnet\tools\vpk.exe"
if (-not (Test-Path $vpk)) {
    Write-Error "vpk 没装. 跑: dotnet tool install -g vpk"
    exit 1
}

# ============================================================================
# [1/6] 改 __version__
# ============================================================================
Step "1/6" "改 costflow/__init__.py __version__ = `"$Version`""

$initPath = "costflow\__init__.py"
$content = Get-Content $initPath -Raw
$newContent = $content -replace '__version__ = "[^"]*"', "__version__ = `"$Version`""
# ★关键: PowerShell 的 -Encoding UTF8 默认加 BOM, 会让 Python 解析报 invalid character U+FEFF.
# 必须显式用 [System.IO.File]::WriteAllText (无 BOM) 或 -Encoding UTF8NoBOM (PS 6.0+).
# 走 .NET API 兼容 PowerShell 5.1+, 永远无 BOM.
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText((Resolve-Path $initPath).Path, $newContent, $utf8NoBom)
$actual = (Get-Content $initPath | Select-String '^__version__').Line
Write-Host "  $actual"

# ============================================================================
# [2/6] PyInstaller
# ============================================================================
if (-not $SkipBuild) {
    Step "2/6" "PyInstaller (~5-10 分钟)"
    Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
    python -m PyInstaller CostFlow.spec --noconfirm --log-level WARN
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败 rc=$LASTEXITCODE" }
} else {
    Step "2/6" "SKIP PyInstaller (用现有 dist)"
}

# ============================================================================
# [3/6] vpk pack (签名)
# ============================================================================
Step "3/6" "vpk pack (Velopack 打包 + 签名 + delta, ~30 秒)"

# 不删 release_out, 让 vpk 算 delta 与上版
$signParams = "/a /f `"$PfxPath`" /p `"$pfxPwd`" /td sha256 /fd sha256 /tr http://timestamp.digicert.com"
& $vpk pack `
    --packId CostFlow `
    --packVersion $Version `
    --packDir dist\CostFlow `
    --mainExe CostFlow.exe `
    --outputDir release_out `
    --packTitle "CostFlow" `
    --packAuthors "汤怀鑫·Cost工作室" `
    --signParams $signParams
if ($LASTEXITCODE -ne 0) { throw "vpk pack 失败 rc=$LASTEXITCODE" }

Get-ChildItem release_out -Filter "*$Version*" | Format-Table Name, @{N='Size_MB';E={[math]::Round($_.Length/1MB,2)}} -AutoSize

# ============================================================================
# [4/6] (可选) Full Setup
# ============================================================================
if ($FullSetup) {
    Step "4/6" "Full Setup (Inno Setup + bundles ~1.4GB, ~10-15 分钟)"
    python scripts\build_full_setup.py $Version `
        --velopack-setup release_out\CostFlow-win-Setup.exe `
        --ca-cer $CaCerPath `
        --bundle-dir $BundleDir `
        --pfx $PfxPath `
        --pfx-password $pfxPwd
    if ($LASTEXITCODE -ne 0) { throw "Full Setup 构建失败 rc=$LASTEXITCODE" }
} else {
    Step "4/6" "SKIP Full Setup (无 -FullSetup 参数, 老用户走差量更新)"
}

# ============================================================================
# [5/6] 上传 COS
# ============================================================================
if ($DryRun) {
    Step "5/6" "SKIP 上传 (-DryRun)"
} else {
    Step "5/6" "上传 release_out 到 COS"
    $cos = (Get-Command coscmd -ErrorAction SilentlyContinue).Source
    if (-not $cos) {
        $cos = "$env:USERPROFILE\AppData\Local\Python\pythoncore-3.14-64\Scripts\coscmd.exe"
    }
    if (-not (Test-Path $cos)) {
        Write-Error "coscmd 找不到. pip install coscmd"
        exit 1
    }
    # ★逐文件上传 (不用 -r 因为 coscmd -r 会把本地目录名作为子目录, 导致路径变成
    # costflow/velopack/release_out/RELEASES 而非 costflow/velopack/RELEASES, Velopack 找不到)
    Get-ChildItem release_out -File | ForEach-Object {
        $remote = "$CosPrefix/$($_.Name)"
        Write-Host "  upload $($_.Name) → $remote"
        & $cos upload $_.FullName $remote
        if ($LASTEXITCODE -ne 0) { throw "coscmd upload 失败: $($_.Name) rc=$LASTEXITCODE" }
    }
    if ($FullSetup) {
        $fullSetupExe = "release_out\CostFlow-Full-Setup-$Version.exe"
        if (Test-Path $fullSetupExe) {
            & $cos upload $fullSetupExe "$CosPrefix/CostFlow-Full-Setup-$Version.exe"
        }
    }
}

# ============================================================================
# [6/6] 校验
# ============================================================================
Step "6/6" "校验产物可访问"
if (-not $DryRun) {
    $cosBase = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/$CosPrefix"
    try {
        $r = Invoke-WebRequest "$cosBase/releases.win.json" -UseBasicParsing -ErrorAction Stop
        Write-Host "  ✅ releases.win.json HTTP $($r.StatusCode)"
    } catch {
        Write-Warning "releases.win.json 拉不到: $_"
    }
}

# ============================================================================
# 完成
# ============================================================================
Write-Host ""
Write-Host "🎉 发版完成: CostFlow $Version" -ForegroundColor Green
Write-Host ""
Write-Host "用户体验:"
Write-Host "  - 老用户开 CostFlow → 4 秒后自动检测 → 弹'发现新版本 $Version' → 点'是' → 升级 → 自动重启"
Write-Host "  - 新用户拿 CostFlow-Full-Setup-$Version.exe 双击装"
