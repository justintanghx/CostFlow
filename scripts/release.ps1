<#
.SYNOPSIS
  一键发布新版本 CostFlow (Velopack 流程).

.DESCRIPTION
  把以下流程合成一个命令:
  1. 验证仓库干净且已提交版本号与参数一致
  2. PyInstaller 重建 dist/CostFlow/
  3. vpk pack 签名打更新包 (Velopack)
  4. (可选) 重打 Full Setup 给新用户
  5. coscmd 上传 release_out/ 到 COS
  6. 自动校验产物可访问

  2.2.2 uses four explicit fail-closed phases. PreFreeze runs the only
  automated plan-compliance check against the exact staging hard-gate matrix
  and source identity. Build creates and signs local bytes only.
  PrepareAndPromote requires plan-compliance, full-gate, staging, signed-GUI,
  deployed-source, production-smoke and public-8443-ingress-cutover evidence
  before publishing the feed last. Terminal runs only after post-promote smoke,
  main and annotated tag.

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

    [ValidateSet("PreFreeze", "Build", "PrepareAndPromote", "Terminal")]
    [string]$ReleasePhase = "Build",

    [string]$PlanComplianceEvidence = "",
    [string]$PreFreezeCompletionMatrix = "",
    [string]$SourceArchivePath = "",
    [string]$FullGateEvidence = "",
    [string]$StagingEvidence = "",
    [string]$SignedGuiEvidence = "",
    [string]$DeployedSourceEvidence = "",
    [string]$ProductionSmokeEvidence = "",
    [string]$PublicIngressCutoverEvidence = "",
    [string]$PreparedManifest = "",
    [string]$PostPromoteEvidence = "",
    [string]$ReleaseTag = "v2.2.2",
    [string]$MainRef = "main",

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

if ($ReleasePhase -eq "PreFreeze") {
    Step "pre-freeze" "Run the one automated plan-compliance check"
    if ($Version -ne "2.2.2") {
        throw "pre-freeze plan compliance is locked to version 2.2.2"
    }
    if (-not $PreFreezeCompletionMatrix -or -not (Test-Path -LiteralPath $PreFreezeCompletionMatrix -PathType Leaf)) {
        throw "pre-freeze completion matrix is missing: $PreFreezeCompletionMatrix"
    }
    if (-not $SourceArchivePath -or -not (Test-Path -LiteralPath $SourceArchivePath -PathType Leaf)) {
        throw "pre-freeze source archive is missing: $SourceArchivePath"
    }
    if (-not $PlanComplianceEvidence) {
        $PlanComplianceEvidence = "release_out\plan-compliance-pre-freeze-$Version.json"
    }
    $preFreezeCommit = (git rev-parse HEAD).Trim()
    $preFreezeTree = (git rev-parse 'HEAD^{tree}').Trim()
    if ($LASTEXITCODE -ne 0) { throw "无法解析 pre-freeze source commit/tree" }
    python scripts\release_promotion_manifest.py pre-freeze `
        --completion-matrix $PreFreezeCompletionMatrix `
        --source-archive $SourceArchivePath `
        --source-commit $preFreezeCommit `
        --source-tree $preFreezeTree `
        --json-out $PlanComplianceEvidence
    if ($LASTEXITCODE -ne 0) { throw "pre-freeze plan compliance is not ready" }
    $preFreezePayload = Get-Content -LiteralPath $PlanComplianceEvidence -Raw | ConvertFrom-Json
    if ($preFreezePayload.ready -ne $true -or $preFreezePayload.plan_compliance.checks_run -ne 1) {
        throw "pre-freeze plan compliance did not return one ready check"
    }
    Write-Host "Pre-freeze plan compliance READY: $PlanComplianceEvidence" -ForegroundColor Green
    return
}

$preparedEvidence = @{
    PlanCompliance = $PlanComplianceEvidence
    FullGate = $FullGateEvidence
    Staging = $StagingEvidence
    SignedGui = $SignedGuiEvidence
    DeployedSource = $DeployedSourceEvidence
    ProductionSmoke = $ProductionSmokeEvidence
    PublicIngressCutover = $PublicIngressCutoverEvidence
}

if ($ReleasePhase -eq "Terminal") {
    Step "terminal" "Create independent terminal manifest"
    if (-not $PreparedManifest) {
        $PreparedManifest = "release_out\promotion-prepared-$Version.json"
    }
    if (-not (Test-Path -LiteralPath $PreparedManifest -PathType Leaf)) {
        throw "prepared manifest is missing: $PreparedManifest"
    }
    if (-not $PostPromoteEvidence -or -not (Test-Path -LiteralPath $PostPromoteEvidence -PathType Leaf)) {
        throw "post-promote evidence is missing: $PostPromoteEvidence"
    }
    $terminalManifest = "release_out\promotion-terminal-$Version.json"
    python scripts\release_promotion_manifest.py terminal `
        --prepared-manifest $PreparedManifest `
        --post-promote-evidence $PostPromoteEvidence `
        --tag $ReleaseTag `
        --main-ref $MainRef `
        --json-out $terminalManifest
    if ($LASTEXITCODE -ne 0) { throw "terminal manifest is not ready" }
    $terminalPayload = Get-Content -LiteralPath $terminalManifest -Raw | ConvertFrom-Json
    if ($terminalPayload.ready -ne $true -or $terminalPayload.manifest_type -ne "terminal") {
        throw "terminal manifest did not return ready=true"
    }
    Write-Host "CostFlow $Version terminal release identity READY: $terminalManifest" -ForegroundColor Green
    return
}
if ($ReleasePhase -eq "PrepareAndPromote") {
    foreach ($entry in $preparedEvidence.GetEnumerator()) {
        if (-not $entry.Value -or -not (Test-Path -LiteralPath $entry.Value -PathType Leaf)) {
            throw "$($entry.Key) evidence is missing: $($entry.Value)"
        }
    }
}

if ($ReleasePhase -eq "Build") {
    if (-not $PlanComplianceEvidence -or -not (Test-Path -LiteralPath $PlanComplianceEvidence -PathType Leaf)) {
        throw "PlanCompliance evidence is missing: $PlanComplianceEvidence"
    }
}

if ($ReleasePhase -eq "Build") {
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
}

# ============================================================================
# [1/6] 验证 immutable source/version（发版脚本不得改源码）
# ============================================================================
Step "1/6" "验证已提交版本与干净源码"

$trackedDirty = git status --porcelain
if ($LASTEXITCODE -ne 0) { throw "git status 失败" }
if ($trackedDirty) {
    throw "tracked worktree 不干净；请先提交版本和文档，再从精确提交构建"
}

$initPath = "costflow\__init__.py"
$versionSource = Get-Content $initPath -Raw
$versionMatch = [regex]::Match($versionSource, '__version__\s*=\s*"([^"]+)"')
if (-not $versionMatch.Success) { throw "无法读取已提交版本" }
$bakedVersion = $versionMatch.Groups[1].Value
if ($bakedVersion -ne $Version) {
    throw "版本不一致：参数=$Version，已提交版本=$bakedVersion；脚本不会修改源码"
}
$sourceCommit = (git rev-parse HEAD).Trim()
$sourceTree = (git rev-parse 'HEAD^{tree}').Trim()
if ($LASTEXITCODE -ne 0) { throw "无法解析 source commit/tree" }
$sourceArchive = Join-Path $env:TEMP "costflow-release-$sourceCommit.tar"
Remove-Item -LiteralPath $sourceArchive -Force -ErrorAction SilentlyContinue
git archive --format=tar --output=$sourceArchive HEAD
if ($LASTEXITCODE -ne 0) { throw "git archive 失败" }
$sourceArchiveSha256 = (Get-FileHash -LiteralPath $sourceArchive -Algorithm SHA256).Hash
Remove-Item -LiteralPath $sourceArchive -Force
Write-Host "  source=$sourceCommit tree=$sourceTree archive_sha256=$sourceArchiveSha256"

if ($ReleasePhase -eq "Build") {
    $planCompliance = Get-Content -LiteralPath $PlanComplianceEvidence -Raw | ConvertFrom-Json
    if (
        $planCompliance.ready -ne $true -or
        $planCompliance.evidence_type -ne "plan_compliance" -or
        $planCompliance.plan_compliance.phase -ne "pre_freeze" -or
        $planCompliance.plan_compliance.checks_run -ne 1 -or
        $planCompliance.binding.commit -ne $sourceCommit -or
        $planCompliance.binding.tree -ne $sourceTree -or
        $planCompliance.binding.source_archive_sha256 -ne $sourceArchiveSha256.ToLower()
    ) {
        throw "Build source does not match the one pre-freeze plan-compliance evidence"
    }
}

# ============================================================================
# [2/6] PyInstaller
# ============================================================================
if ($ReleasePhase -eq "Build") {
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

# True Portable layout: the marker is a sibling of current/, never inside it.
$portableStage = Join-Path "release_out" "portable-$Version"
$portableZip = Join-Path "release_out" "CostFlow-win-Portable.zip"
Remove-Item -LiteralPath $portableStage -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $portableZip -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path (Join-Path $portableStage "current") | Out-Null
Copy-Item -Path "dist\CostFlow\*" -Destination (Join-Path $portableStage "current") -Recurse -Force
New-Item -ItemType File -Force -Path (Join-Path $portableStage ".portable") | Out-Null
$portableInputs = @(
    (Join-Path $portableStage ".portable"),
    (Join-Path $portableStage "current")
)
Compress-Archive -LiteralPath $portableInputs -DestinationPath $portableZip -CompressionLevel Optimal
Remove-Item -LiteralPath $portableStage -Recurse -Force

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
}

# ============================================================================
# [5/6] 生成 immutable promotion manifest；feed 强制最后发布
# ============================================================================
$mainExe = "dist\CostFlow\CostFlow.exe"
$setupExe = "release_out\CostFlow-win-Setup.exe"
$mainSignature = Get-AuthenticodeSignature -LiteralPath $mainExe
$setupSignature = Get-AuthenticodeSignature -LiteralPath $setupExe
if ($mainSignature.Status -ne "Valid" -or $setupSignature.Status -ne "Valid") {
    throw "主 EXE 和 Setup 必须同时 Authenticode=Valid"
}
$mainThumbprint = $mainSignature.SignerCertificate.Thumbprint
$setupThumbprint = $setupSignature.SignerCertificate.Thumbprint
if ($mainThumbprint -ne $setupThumbprint) { throw "主 EXE 与 Setup signer 不一致" }
if ($FullSetup) {
    $fullSetupExe = "release_out\CostFlow-Full-Setup-$Version.exe"
    $fullSetupSignature = Get-AuthenticodeSignature -LiteralPath $fullSetupExe
    if ($fullSetupSignature.Status -ne "Valid") { throw "Full Setup 必须 Authenticode=Valid" }
    if ($fullSetupSignature.SignerCertificate.Thumbprint -ne $mainThumbprint) {
        throw "Full Setup 与主 EXE signer 不一致"
    }
}

if ($ReleasePhase -eq "Build") {
    $signedBuildManifest = Join-Path "release_out" "signed-build-$Version.json"
    python scripts\release_promotion_manifest.py signed-build `
        --release-dir release_out `
        --version $Version `
        --source-commit $sourceCommit `
        --source-tree $sourceTree `
        --source-archive-sha256 $sourceArchiveSha256 `
        --signer-thumbprint $mainThumbprint `
        --json-out $signedBuildManifest
    if ($LASTEXITCODE -ne 0) { throw "signed build manifest generation failed" }
    $signedBuildPayload = Get-Content -LiteralPath $signedBuildManifest -Raw | ConvertFrom-Json
    if (
        $signedBuildPayload.schema -ne "costflow.signed_build.v1" -or
        $signedBuildPayload.release_version -ne $Version
    ) {
        throw "signed build manifest identity mismatch"
    }
    Write-Host "Signed build manifest READY: $signedBuildManifest" -ForegroundColor Green
    Write-Host "Signed build READY; run independent GUI acceptance before PrepareAndPromote" -ForegroundColor Green
    return
}

$promotionManifest = "release_out\promotion-prepared-$Version.json"
python scripts\release_promotion_manifest.py prepared `
    --release-dir release_out `
    --version $Version `
    --source-commit $sourceCommit `
    --source-tree $sourceTree `
    --source-archive-sha256 $sourceArchiveSha256 `
    --signer-thumbprint $mainThumbprint `
    --plan-compliance-evidence $PlanComplianceEvidence `
    --full-gate-evidence $FullGateEvidence `
    --staging-evidence $StagingEvidence `
    --signed-gui-evidence $SignedGuiEvidence `
    --deployed-source-evidence $DeployedSourceEvidence `
    --production-smoke-evidence $ProductionSmokeEvidence `
    --public-ingress-cutover-evidence $PublicIngressCutoverEvidence `
    --json-out $promotionManifest
if ($LASTEXITCODE -ne 0) { throw "promotion manifest 未就绪" }

if ($DryRun) {
    Step "5/6" "manifest READY；SKIP 上传 (-DryRun)"
} else {
    Step "5/6" "按 manifest 上传并逐文件回读校验（feed 最后）"
    $cosBase = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com"
    python scripts\release_promotion_manifest.py promote `
        --manifest $promotionManifest `
        --prefix $CosPrefix `
        --base-url $cosBase `
        --i-understand-feed-promotion
    if ($LASTEXITCODE -ne 0) { throw "COS promotion 失败" }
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
        throw "releases.win.json 拉不到: $_"
    }
}

# ============================================================================
# 完成
# ============================================================================
Write-Host ""
if ($DryRun) {
    Write-Host "CostFlow $Version prepared manifest READY; no remote upload occurred" -ForegroundColor Yellow
} else {
    Write-Host "CostFlow $Version assets promoted; terminal manifest is still required" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "用户体验:"
Write-Host "  - 老用户开 CostFlow → 4 秒后自动检测 → 弹'发现新版本 $Version' → 点'是' → 升级 → 自动重启"
Write-Host "  - 新用户拿 CostFlow-Full-Setup-$Version.exe 双击装"
