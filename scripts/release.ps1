<#
.SYNOPSIS
  Build the signed local CostFlow release asset set.

.DESCRIPTION
  The current 2.4.6 release is deliberately split into three authorities:
  1. Run the retained Gate once against the final committed candidate, unless
     the product owner explicitly waives that run; preserve the exception.
  2. Run -ReleasePhase Build with a CurrentUser certificate store thumbprint;
     this creates, signs, hashes and reads back local assets only.
  3. Run scripts/release_226_tail.py as the separately authorized release-tail
     controller after exact-H deploy/smoke and a no-cache 2.4.5 feed baseline.
     It keeps the feed last, then requires a real 2.4.5-to-2.4.6 update canary
     before the minimum-version floor and final main/tag/GitHub readbacks.
     Production writes require the exclusive-lock COS adapter and explicit apply
     confirmation.

  The public v2.4.5 tag, versioned assets and captured feed/release evidence are
  immutable and must never be overwritten or relabelled as 2.4.6. The live feed
  may advance only as the final write under the channel lock. Current release work never
  clears user data and never performs a recursive directory upload.

  2.2.2 uses five explicit fail-closed phases. PreFreeze runs the only
  automated plan-compliance check against the exact staging hard-gate matrix
  and source identity. Build creates and signs local bytes only.
  PrepareAndPromote requires explicit BUSINESS, candidate-behavior, FULL-CLOUD,
  application-restore, current-source-performance, full-gate, signed-build,
  launched-image, signed-GUI, deployed-source, production-smoke and
  public-8443-ingress-cutover evidence before publishing the feed last.
  Terminal runs only after post-promote smoke,
  Finalize fast-forwards main, creates the annotated tag and publishes/readbacks
  GitHub Release. Terminal then binds that immutable GitHub evidence.

  One-time preparation for the current path:
  - Install .NET 8, vpk and Inno Setup.
  - Import the approved signing certificate and private key into
    Cert:\CurrentUser\My, then pass its 40-hex thumbprint.

.PARAMETER Version
  Committed release version. The current candidate is 2.4.6.

.PARAMETER FullSetup
  Required for the complete current release asset set.

.PARAMETER PfxPath
  Frozen 2.2.2 compatibility parameter only. The 2.2.3+ Build path never reads it.

.PARAMETER DryRun
  Required for the 2.2.3+ Build path: proves that Build has no remote writes.

.EXAMPLE
  .\scripts\release.ps1 -Version 2.4.6 -ReleasePhase Build -DryRun -FullSetup `
    -ReleaseWorkspace <external-empty-directory> `
    -SourceArchivePath <exact-H-source-archive> `
    -DeltaBaselineNupkgPath <CostFlow-2.4.5-full.nupkg> `
    -PreviousFeedPath <verified-2.4.5-releases.win.json> `
    -FullGateEvidence <exact-H-quality-gate.json> `
    -SignerThumbprint <40-hex-thumbprint>
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [string]$Version,

    [switch]$FullSetup,
    [switch]$DryRun,

    [ValidateSet("PreFreeze", "Build", "ControlledRelease", "PrepareAndPromote", "PostPromoteFloor", "Finalize", "Terminal", "Documentation")]
    [string]$ReleasePhase = "Build",

    [string]$PlanComplianceEvidence = "",
    [string]$PreFreezeCompletionMatrix = "",
    [string]$SourceArchivePath = "",
    [string]$DatabaseFingerprint = "",
    [string]$BusinessScenarioEvidence = "",
    [string]$BusinessGateEvidence = "",
    [string]$ReleaseWorkspace = "",
    [string]$ReadmeReviewCommit = "",
    [string]$ReadmeReviewResolution = "",
    [string]$DeltaBaselineNupkgPath = "",
    [string]$BusinessEditionPath = "",
    [string]$BusinessEditionSha256 = "",
    [string]$PreviousVersion = "",
    [string]$PreviousFeedPath = "",
    [string]$FullGateEvidence = "",
    [string]$BusinessTerminalEvidence = "",
    [string]$CandidateBehaviorEvidence = "",
    [string]$FullCloudAuthorityEvidence = "",
    [string]$ApplicationRestoreEvidence = "",
    [string]$CurrentSourcePerformanceEvidence = "",
    [string]$SignedGuiAcceptanceEvidence = "",
    [string]$CandidateActionInventory = "",
    [string]$DeployedSourceEvidence = "",
    [string]$ProductionSmokeEvidence = "",
    [string]$PublicIngressCutoverEvidence = "",
    [string]$PreparedManifest = "",
    [string]$FeedPromotionReadback = "",
    [string]$MinClientFloorEvidence = "",
    [string]$PostPromoteEvidence = "",
    [string]$GitHubReleaseEvidence = "",
    [string]$ReleaseFinalizationArtifactDir = "",
    [string]$ReleaseOperatorIdentity = "",
    [switch]$ApplyReleaseFinalization,
    [switch]$ApplyMinClientFloor,
    [string]$Phase9EnvPath = "",
    [string]$ReleaseTag = "v2.2.2",
    [string]$MainRef = "main",

    [string]$PfxPath = "C:\CostFlowSigningCerts\code-signing.pfx",
    [string]$SignerThumbprint = "",
    [string]$CaCerPath = "C:\CostFlowSigningCerts\costflow_ca.cer",
    [string]$CosPrefix = "costflow/velopack",
    [ValidateSet("full", "standard-names")]
    [string]$ValidationScope = "full",

    [switch]$ProductOwnerGateWaiver,
    [switch]$ControlledProductRecovery,
    [switch]$ControlledDeltaRecovery,
    [switch]$ControlledFullSetupVerifyRecovery,
    [switch]$ControlledTerminalProductRecovery
)

$ErrorActionPreference = "Stop"
$requestedReleaseVersion = [version]$Version
$productRecoveryRelease = $requestedReleaseVersion -ge [version]"2.2.3"
$repoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)
Set-Location $repoRoot

# Documentation runs in its own worktree after publication; never alter signed
# bytes or the frozen source candidate to update a homepage version.
if ($ReleasePhase -eq "Documentation") {
    $readmeArguments = @("--apply", "--expected-version", $Version)
    if ($ReadmeReviewCommit -or $ReadmeReviewResolution) {
        if (-not $ReadmeReviewCommit -or -not $ReadmeReviewResolution) {
            throw "README review commit and reviewed resolution must be supplied together"
        }
        $readmeArguments += @("--review-commit", $ReadmeReviewCommit, "--review-resolution", $ReadmeReviewResolution)
    }
    python scripts\publish_release_readme.py @readmeArguments
    if ($LASTEXITCODE -ne 0) { throw "published README publication failed" }
    return
}
if ($ReleasePhase -eq "Build") {
    python scripts\sync_release_readme.py --check --review-version $Version
    if ($LASTEXITCODE -ne 0) { throw "README feature/diagram review is required before Build" }
}

$env:PATH = $env:PATH + ";$env:USERPROFILE\.dotnet\tools"
$requiredDeltaBaselineVersion = "2.2.1"
$requiredDeltaBaselineBytes = 173251001
$requiredDeltaBaselineSha256 = "23040d967ecb41ce7f9a041fcc66f1052436171c53e6dd738a578299a9c0bc28"

function Step($n, $msg) {
    Write-Host ""
    Write-Host "=== [$n] $msg ===" -ForegroundColor Cyan
}

function New-PortableZip([string]$SourceRoot, [string]$DestinationPath) {
    $sourceRootPath = [System.IO.Path]::GetFullPath($SourceRoot).TrimEnd('\', '/')
    if (-not (Test-Path -LiteralPath $sourceRootPath -PathType Container)) {
        throw "portable source root is missing: $sourceRootPath"
    }
    if (Test-Path -LiteralPath $DestinationPath) {
        throw "portable destination already exists: $DestinationPath"
    }
    $sourcePrefix = $sourceRootPath + [System.IO.Path]::DirectorySeparatorChar
    $entryNames = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::Ordinal
    )
    $portableFiles = @(
        Get-ChildItem -LiteralPath $sourceRootPath -Recurse -Force -File |
            ForEach-Object {
                if (-not $_.FullName.StartsWith($sourcePrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                    throw "portable input escapes its source root: $($_.FullName)"
                }
                $entryName = $_.FullName.Substring($sourcePrefix.Length).Replace("\", "/")
                if (
                    -not $entryName -or
                    $entryName.StartsWith("/") -or
                    $entryName.Contains("\") -or
                    $entryName -match '(^|/)\.\.(/|$)' -or
                    -not $entryNames.Add($entryName)
                ) {
                    throw "portable entry name is unsafe or duplicated: $entryName"
                }
                [pscustomobject]@{ Path = $_.FullName; EntryName = $entryName }
            } |
            Sort-Object -Property EntryName
    )
    if ($portableFiles.Count -eq 0) {
        throw "portable source root contains no files"
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [System.IO.Compression.ZipFile]::Open(
        $DestinationPath,
        [System.IO.Compression.ZipArchiveMode]::Create
    )
    try {
        foreach ($item in $portableFiles) {
            $entry = $archive.CreateEntry(
                $item.EntryName,
                [System.IO.Compression.CompressionLevel]::Optimal
            )
            $sourceStream = [System.IO.File]::OpenRead($item.Path)
            $entryStream = $entry.Open()
            try {
                $sourceStream.CopyTo($entryStream)
            } finally {
                $entryStream.Dispose()
                $sourceStream.Dispose()
            }
        }
    } finally {
        $archive.Dispose()
    }
}

function Get-Sha256([string]$Path) {
    $stream = [System.IO.File]::OpenRead([System.IO.Path]::GetFullPath($Path))
    try {
        $hasher = [System.Security.Cryptography.SHA256]::Create()
        try {
            return [System.BitConverter]::ToString($hasher.ComputeHash($stream)).Replace("-", "").ToLower()
        } finally {
            $hasher.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
}

function Invoke-ProductRecoveryBuild {
    if ($ReleasePhase -ne "Build") {
        throw "2.2.3+ accepts -ReleasePhase Build only; run scripts/release_226_tail.py for the separately authorized 2.4.6 release tail"
    }
    if (-not $DryRun) {
        throw "2.2.3+ Build creates local signed bytes only; remote upload is never implicit"
    }
    if (-not $FullSetup) {
        throw "2.2.3+ Build requires -FullSetup"
    }
    if (-not $ReleaseWorkspace) {
        throw "2.2.3+ Build requires a new repository-external -ReleaseWorkspace"
    }
    if (-not $SourceArchivePath -or -not (Test-Path -LiteralPath $SourceArchivePath -PathType Leaf)) {
        throw "2.2.3+ Build requires the frozen source archive"
    }
    if (
        -not $ProductOwnerGateWaiver -and
        (-not $FullGateEvidence -or -not (Test-Path -LiteralPath $FullGateEvidence -PathType Leaf))
    ) {
        throw "2.2.3+ Build requires the retained quality Gate result"
    }
    if (-not $DeltaBaselineNupkgPath -or -not (Test-Path -LiteralPath $DeltaBaselineNupkgPath -PathType Leaf)) {
        throw "2.2.3+ Build requires the preceding full nupkg as delta baseline"
    }
    if (-not $PreviousFeedPath -or -not (Test-Path -LiteralPath $PreviousFeedPath -PathType Leaf)) {
        throw "2.2.3+ Build requires the previous public feed"
    }
    $thumbprint = ($SignerThumbprint -replace '\s', '').ToUpper()
    if ($thumbprint -notmatch '^[0-9A-F]{40}$') {
        throw "2.2.3+ Build requires a 40-hex -SignerThumbprint"
    }
    $certificate = Get-Item -LiteralPath "Cert:\CurrentUser\My\$thumbprint" -ErrorAction SilentlyContinue
    if ($null -eq $certificate -or -not $certificate.HasPrivateKey) {
        throw "the selected CurrentUser certificate/private key is unavailable"
    }
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass `
        -File (Join-Path $PSScriptRoot "Test-SigningCa.ps1") `
        -CaCerPath $CaCerPath -SignerThumbprint $thumbprint
    if ($LASTEXITCODE -ne 0) {
        throw "bundled CA and release signer preflight failed; no build started"
    }
    [Environment]::SetEnvironmentVariable("COSTFLOW_PFX_PASSWORD", $null, "Process")

    $trackedDirty = @(git status --porcelain --untracked-files=no)
    if ($LASTEXITCODE -ne 0 -or $trackedDirty.Count -ne 0) {
        throw "tracked worktree must be clean before 2.2.3+ Build"
    }
    $sourceCommit = (git rev-parse HEAD).Trim().ToLower()
    $sourceTree = (git rev-parse 'HEAD^{tree}').Trim().ToLower()
    $versionSource = Get-Content -LiteralPath "costflow\__init__.py" -Raw
    $versionMatch = [regex]::Match($versionSource, '__version__\s*=\s*"([^"]+)"')
    if (-not $versionMatch.Success -or $versionMatch.Groups[1].Value -ne $Version) {
        throw "release parameter and committed costflow.__version__ differ"
    }
    if (-not $ProductOwnerGateWaiver) {
        $gate = Get-Content -LiteralPath $FullGateEvidence -Raw | ConvertFrom-Json
        $actualScope = if ($gate.validation_scope) { [string]$gate.validation_scope } else { "full" }
        if ($actualScope -ne $ValidationScope) { throw "Gate scope does not match explicit Build scope" }
        if ($ValidationScope -eq "standard-names") {
            $expectedScopeHash = (& python scripts/phase7s_pytest_lanes.py --scope-definition-hash).Trim()
            if ($LASTEXITCODE -ne 0 -or $gate.scope_definition_sha256 -ne $expectedScopeHash) {
                throw "standard-name scope definition mismatch"
            }
            $selectionPath = [string]$gate.scope_selection.path
            if (-not (Test-Path -LiteralPath $selectionPath -PathType Leaf) -or
                (Get-Sha256 $selectionPath).ToLower() -ne ([string]$gate.scope_selection.sha256).ToLower()) {
                throw "standard-name scope selection is missing or changed"
            }
            $selection = Get-Content -LiteralPath $selectionPath -Raw | ConvertFrom-Json
            if ($selection.scope -ne "standard-names" -or $selection.definition_sha256 -ne $expectedScopeHash) {
                throw "standard-name selection authority mismatch"
            }
        }
        $gatingSections = @($gate.sections | Where-Object { $_.gating -eq $true })
        if (
            $gate.schema -ne "costflow.quality_gate.v2" -or
            $gate.terminal_status -ne "passed" -or
            $gate.aggregate_exit_code -ne 0 -or
            $gate.postgres_required -ne $true -or
            $gate.postgres_binding_mode -ne "explicit_dsn" -or
            $gate.tracked_worktree_clean -ne $true -or
            $gate.source_commit -ne $sourceCommit -or
            $gate.source_tree -ne $sourceTree -or
            $gatingSections.Count -lt 5 -or
            @($gatingSections | Where-Object { $_.passed -ne $true }).Count -ne 0
        ) {
            throw "retained quality Gate is not GREEN for this exact source commit/tree"
        }
        $postgresSection = @($gatingSections | Where-Object { $_.name -eq "postgres_contract" })
        $ruffSection = @($gatingSections | Where-Object { $_.name -eq "ruff" })
        if (
            $postgresSection.Count -ne 1 -or
            $postgresSection[0].passed -ne $true -or
            $ruffSection.Count -ne 1 -or
            $ruffSection[0].passed -ne $true
        ) {
            throw "retained quality Gate is missing PostgreSQL or touched-source Ruff authority"
        }
        $pytestSummaryPath = [System.IO.Path]::GetFullPath([string]$gate.pytest_summary.path)
        if (
            $gate.pytest_summary.exists -ne $true -or
            -not (Test-Path -LiteralPath $pytestSummaryPath -PathType Leaf) -or
            (Get-Sha256 $pytestSummaryPath).ToLower() -ne ([string]$gate.pytest_summary.sha256).ToLower()
        ) {
            throw "retained quality Gate PostgreSQL summary is missing or changed"
        }
        $pytestSummary = Get-Content -LiteralPath $pytestSummaryPath -Raw | ConvertFrom-Json
        if ($ValidationScope -eq "standard-names") {
            $buildEnvironmentHash = (& python scripts/phase7s_pytest_lanes.py --environment-hash).Trim()
            if ($LASTEXITCODE -ne 0 -or $pytestSummary.environment_sha256 -ne $buildEnvironmentHash -or
                $pytestSummary.validation_scope -ne "standard-names" -or
                $pytestSummary.scope_definition_sha256 -ne $expectedScopeHash -or
                $pytestSummary.scope_selection_sha256 -ne $gate.scope_selection.sha256 -or
                (@($pytestSummary.selected) -join ",") -ne "a,b,c") {
                throw "standard-name lane receipt does not bind the complete approved selection"
            }
        }
        $laneC = @($pytestSummary.lanes | Where-Object { $_.lane -eq "C" })
        if (
            $pytestSummary.postgres_binding_mode -ne "explicit_dsn" -or
            $laneC.Count -ne 1 -or
            $laneC[0].ready -ne $true -or
            $laneC[0].exit_code -ne 0 -or
            $laneC[0].counts.tests -le 0 -or
            $laneC[0].counts.failures -ne 0 -or
            $laneC[0].counts.errors -ne 0 -or
            $laneC[0].counts.skipped -ne 0
        ) {
            throw "retained quality Gate real-PostgreSQL lane is not an executed zero-skip GREEN"
        }
        $ruffDeltaPath = [System.IO.Path]::GetFullPath([string]$gate.touched_source_ruff.path)
        if (
            $gate.touched_source_ruff.exists -ne $true -or
            -not (Test-Path -LiteralPath $ruffDeltaPath -PathType Leaf) -or
            (Get-Sha256 $ruffDeltaPath).ToLower() -ne
                ([string]$gate.touched_source_ruff.sha256).ToLower()
        ) {
            throw "retained quality Gate touched-source Ruff evidence is missing or changed"
        }
        $ruffDelta = Get-Content -LiteralPath $ruffDeltaPath -Raw | ConvertFrom-Json
        if (
            $ruffDelta.schema -ne "costflow.touched_ruff.v1" -or
            $ruffDelta.ready -ne $true -or
            $ruffDelta.head_commit -ne $sourceCommit -or
            $ruffDelta.new_diagnostic_count -ne 0
        ) {
            throw "retained quality Gate touched-source Ruff evidence is not GREEN for this source"
        }
    }

    $workspace = [System.IO.Path]::GetFullPath($ReleaseWorkspace)
    $repoPath = [System.IO.Path]::GetFullPath($repoRoot)
    $repoPrefix = $repoPath.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    if (
        $workspace.Equals($repoPath, [System.StringComparison]::OrdinalIgnoreCase) -or
        $workspace.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)
    ) {
        throw "release workspace must be outside the repository"
    }
    if (Test-Path -LiteralPath $workspace) {
        throw "release workspace must not already exist"
    }
    New-Item -ItemType Directory -Path $workspace | Out-Null
    $buildRoot = New-Item -ItemType Directory -Path (Join-Path $workspace "build")
    $distRoot = New-Item -ItemType Directory -Path (Join-Path $workspace "dist")
    $releaseDir = New-Item -ItemType Directory -Path (Join-Path $workspace "release")
    $fullSetupStage = Join-Path $workspace "full-setup"
    $appDistDir = Join-Path $distRoot.FullName "CostFlow"

    $sourceArchive = [System.IO.Path]::GetFullPath($SourceArchivePath)
    if ($sourceArchive.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "source archive must be outside the repository"
    }
    $sourceArchiveSha256 = Get-Sha256 $sourceArchive
    $previousFeed = [System.IO.Path]::GetFullPath($PreviousFeedPath)
    if ($previousFeed.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "previous public feed must be outside the repository"
    }
    $previousFeedSha256 = Get-Sha256 $previousFeed
    $baseline = [System.IO.Path]::GetFullPath($DeltaBaselineNupkgPath)
    $releaseVersions = @(python -c "import sys; from costflow import __version__; from scripts.release_226_feed import PREVIOUS_VERSION; print(__version__); print(sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else PREVIOUS_VERSION)" $PreviousVersion)
    if ($LASTEXITCODE -ne 0 -or $releaseVersions.Count -ne 2 -or $Version -ne [string]$releaseVersions[0]) {
        throw "release version must match the committed application version"
    }
    $baselineVersion = $releaseVersions[1]
    if ([version]$baselineVersion -ge $requestedReleaseVersion) {
        throw "release baseline must be the frozen preceding published version"
    }
    $baselineName = "CostFlow-$baselineVersion-full.nupkg"
    if ([System.IO.Path]::GetFileName($baseline) -cne $baselineName) {
        throw "2.2.3+ delta baseline must be the preceding full nupkg: $baselineName"
    }
    $baselineCopy = Join-Path $releaseDir.FullName $baselineName
    Copy-Item -LiteralPath $baseline -Destination $baselineCopy
    if ((Get-Sha256 $baselineCopy) -ne (Get-Sha256 $baseline)) {
        throw "delta baseline copy hash mismatch"
    }

    python scripts\release_226_feed.py --validate-baseline-only `
        --previous-feed $previousFeed --baseline-full-nupkg $baselineCopy `
        --release-version $Version --previous-version $baselineVersion
    if ($LASTEXITCODE -ne 0) { throw "release baseline preflight failed rc=$LASTEXITCODE" }

    Step "1/4" "Build immutable desktop bytes"
    if (-not (Test-Path -LiteralPath $BusinessEditionPath -PathType Leaf) -or
        $BusinessEditionSha256 -notmatch '^[0-9a-fA-F]{64}$' -or
        (Get-Sha256 $BusinessEditionPath) -ne $BusinessEditionSha256) {
        throw "Build requires the verified release business.sqlite and its SHA-256"
    }
    $previousEditionInput = $env:COSTFLOW_BUILD_BUSINESS_EDITION
    $editionParts = Join-Path $workspace "business-edition"
    $editionCatalog = Join-Path $editionParts "business.sqlite"
    python -m scripts.package_business_edition split $BusinessEditionPath $editionParts
    if ($LASTEXITCODE -ne 0) { throw "Unable to prepare the installed business database" }
    $editionCatalogSha256 = Get-Sha256 $editionCatalog
    try {
        $env:COSTFLOW_BUILD_BUSINESS_EDITION = $editionCatalog
        python -m PyInstaller CostFlow.spec --noconfirm --log-level WARN --clean `
            --workpath $buildRoot.FullName --distpath $distRoot.FullName
        if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed rc=$LASTEXITCODE" }
    } finally {
        $env:COSTFLOW_BUILD_BUSINESS_EDITION = $previousEditionInput
    }
    python -m scripts.package_business_edition verify $editionCatalog (Join-Path $appDistDir "_internal/costflow/assets")
    if ($LASTEXITCODE -ne 0) { throw "Bundled business edition differs from the verified release database" }
    $vpk = "$env:USERPROFILE\.dotnet\tools\vpk.exe"
    if (-not (Test-Path -LiteralPath $vpk -PathType Leaf)) {
        throw "vpk.exe is unavailable"
    }
    $signParams = "/sha1 $thumbprint /fd sha256 /td sha256 /tr http://timestamp.digicert.com"
    & $vpk pack --packId CostFlow --packVersion $Version --packDir $appDistDir `
        --mainExe CostFlow.exe --outputDir $releaseDir.FullName --packTitle "CostFlow" `
        --packAuthors "汤怀鑫·Cost工作室" --delta BestSpeed --signParams $signParams
    if ($LASTEXITCODE -ne 0) { throw "vpk pack failed rc=$LASTEXITCODE" }

    Step "2/4" "Bind the signed application byte to portable and installers"
    $fullNupkg = Join-Path $releaseDir.FullName "CostFlow-$Version-full.nupkg"
    $deltaNupkg = Join-Path $releaseDir.FullName "CostFlow-$Version-delta.nupkg"
    $feedPath = Join-Path $releaseDir.FullName "releases.win.json"
    foreach ($asset in @($fullNupkg, $deltaNupkg, $feedPath)) {
        if (-not (Test-Path -LiteralPath $asset -PathType Leaf)) { throw "missing release asset: $asset" }
    }
    $fullContentName = "CostFlow-$Version-$((Get-Sha256 $fullNupkg).Substring(0, 12).ToLower())-full.nupkg"
    $deltaContentName = "CostFlow-$Version-$((Get-Sha256 $deltaNupkg).Substring(0, 12).ToLower())-delta.nupkg"
    python scripts\release_226_feed.py `
        --previous-feed $previousFeed --generated-feed $feedPath `
        --baseline-full-nupkg $baselineCopy --full-nupkg $fullNupkg `
        --delta-nupkg $deltaNupkg --release-version $Version --previous-version $baselineVersion
    if ($LASTEXITCODE -ne 0) { throw "immutable feed preparation failed rc=$LASTEXITCODE" }
    $fullNupkg = Join-Path $releaseDir.FullName $fullContentName
    $deltaNupkg = Join-Path $releaseDir.FullName $deltaContentName
    foreach ($asset in @($fullNupkg, $deltaNupkg, $feedPath)) {
        if (-not (Test-Path -LiteralPath $asset -PathType Leaf)) {
            throw "content-addressed release asset is missing: $asset"
        }
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $signedExeTemp = Join-Path $workspace "CostFlow.signed-from-nupkg.exe"
    python -m scripts.package_business_edition verify $editionCatalog $fullNupkg
    if ($LASTEXITCODE -ne 0) { throw "Packaged business edition hash differs" }
    if ((Get-Sha256 $editionCatalog) -ne $editionCatalogSha256) { throw "Business edition catalog changed during build" }
    $archive = [System.IO.Compression.ZipFile]::OpenRead($fullNupkg)
    try {
        $entries = @($archive.Entries | Where-Object { $_.FullName -ceq "lib/app/CostFlow.exe" })
        if ($entries.Count -ne 1) { throw "full nupkg must contain one signed CostFlow.exe" }
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entries[0], $signedExeTemp, $false)
    } finally {
        $archive.Dispose()
    }
    $signedExeSignature = Get-AuthenticodeSignature -LiteralPath $signedExeTemp
    if (
        $signedExeSignature.Status -ne "Valid" -or
        $signedExeSignature.SignerCertificate.Thumbprint -ne $thumbprint
    ) { throw "signed nupkg executable signature mismatch" }
    $mainExe = Join-Path $appDistDir "CostFlow.exe"
    Copy-Item -LiteralPath $signedExeTemp -Destination $mainExe -Force
    $portableZip = Join-Path $releaseDir.FullName "CostFlow-win-Portable.zip"
    if (-not (Test-Path -LiteralPath $portableZip -PathType Leaf)) {
        throw "vpk portable asset is missing: $portableZip"
    }
    $portableArchive = [System.IO.Compression.ZipFile]::OpenRead($portableZip)
    try {
        $portableEntries = @(
            $portableArchive.Entries |
                Where-Object { $_.FullName -ceq "current/CostFlow.exe" }
        )
        if ($portableEntries.Count -ne 1) {
            throw "vpk portable must contain one current/CostFlow.exe"
        }
        $portableExeStream = $portableEntries[0].Open()
        try {
            $portableHasher = [System.Security.Cryptography.SHA256]::Create()
            try {
                $portableExeSha256 = [System.BitConverter]::ToString(
                    $portableHasher.ComputeHash($portableExeStream)
                ).Replace("-", "").ToLower()
            } finally {
                $portableHasher.Dispose()
            }
        } finally {
            $portableExeStream.Dispose()
        }
    } finally {
        $portableArchive.Dispose()
    }
    if ($portableExeSha256 -ne (Get-Sha256 $mainExe)) {
        throw "vpk portable executable does not match the signed application byte"
    }

    Step "3/4" "Build and certificate-store-sign Full Setup"
    python scripts\build_full_setup.py $Version `
        --velopack-setup (Join-Path $releaseDir.FullName "CostFlow-win-Setup.exe") `
        --ca-cer $CaCerPath --output-dir $releaseDir.FullName `
        --staging-dir $fullSetupStage --cert-thumbprint $thumbprint
    if ($LASTEXITCODE -ne 0) { throw "Full Setup build failed rc=$LASTEXITCODE" }

    Step "4/4" "Verify hashes, signatures and write one componentized manifest"
    $setupExe = Join-Path $releaseDir.FullName "CostFlow-win-Setup.exe"
    $fullSetupExe = Join-Path $releaseDir.FullName "CostFlow-Full-Setup-$Version.exe"
    foreach ($signedAsset in @($mainExe, $setupExe, $fullSetupExe)) {
        $signature = Get-AuthenticodeSignature -LiteralPath $signedAsset
        if (
            $signature.Status -ne "Valid" -or
            $signature.SignerCertificate.Thumbprint -ne $thumbprint
        ) { throw "Authenticode signer mismatch: $signedAsset" }
    }
    $versionedSetupExe = Join-Path $releaseDir.FullName "CostFlow-win-Setup-$Version.exe"
    $versionedPortableZip = Join-Path $releaseDir.FullName "CostFlow-win-Portable-$Version.zip"
    Move-Item -LiteralPath $setupExe -Destination $versionedSetupExe
    Move-Item -LiteralPath $portableZip -Destination $versionedPortableZip
    $setupExe = $versionedSetupExe
    $portableZip = $versionedPortableZip
    $assets = @(
        [ordered]@{ label="setup"; path=$setupExe },
        [ordered]@{ label="portable"; path=$portableZip },
        [ordered]@{ label="full_setup"; path=$fullSetupExe },
        [ordered]@{ label="baseline_full_nupkg"; path=$baselineCopy },
        [ordered]@{ label="full_nupkg"; path=$fullNupkg },
        [ordered]@{ label="delta_nupkg"; path=$deltaNupkg },
        [ordered]@{ label="feed"; path=$feedPath }
    )
    foreach ($asset in $assets) {
        $item = Get-Item -LiteralPath $asset.path
        $asset.bytes = [int64]$item.Length
        $asset.sha256 = Get-Sha256 $item.FullName
        $asset.path = $item.FullName
    }
    $manifestPath = Join-Path $releaseDir.FullName "signed-build-$Version.json"
    $manifest = [ordered]@{
        schema = "costflow.product_recovery_signed_build.v1"
        ready = $true
        release_version = $Version
        binding = [ordered]@{
            commit = $sourceCommit
            tree = $sourceTree
            source_archive_path = $sourceArchive
            source_archive_sha256 = $sourceArchiveSha256
            business_edition_sha256 = $BusinessEditionSha256.ToLower()
            business_edition_catalog_sha256 = $editionCatalogSha256
        }
        signer_thumbprint = $thumbprint
        full_gate = if ($ProductOwnerGateWaiver) {
            [ordered]@{
                status = "waived"
                authority = "explicit_product_owner_instruction"
                reason = "The product owner requested no repeated full Gate. Retain the prior candidate Gate and focused checks for audit fixes; the final source has no new full Gate pass."
            }
        } else {
            [ordered]@{
                status = if ($ValidationScope -eq "full") { "passed" } else { "passed_standard_name_scope" }
                validation_scope = $ValidationScope
                whole_product_qualified = ($ValidationScope -eq "full")
                path = [System.IO.Path]::GetFullPath($FullGateEvidence)
                sha256 = Get-Sha256 $FullGateEvidence
            }
        }
        previous_feed = [ordered]@{
            path = $previousFeed
            bytes = (Get-Item -LiteralPath $previousFeed).Length
            sha256 = $previousFeedSha256
        }
        assets = $assets
        remote_writes = $false
        pfx_used = $false
    }
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText(
        $manifestPath,
        ($manifest | ConvertTo-Json -Depth 8) + "`n",
        $utf8
    )
    Write-Host "CostFlow $Version signed local build READY: $manifestPath" -ForegroundColor Green
}

if ($productRecoveryRelease) {
    Invoke-ProductRecoveryBuild
    return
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
        --business-scenario $BusinessScenarioEvidence `
        --business-gate $BusinessGateEvidence `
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
    BusinessTerminal = $BusinessTerminalEvidence
    CandidateBehavior = $CandidateBehaviorEvidence
    FullCloudAuthority = $FullCloudAuthorityEvidence
    ApplicationRestore = $ApplicationRestoreEvidence
    CurrentSourcePerformance = $CurrentSourcePerformanceEvidence
    FullGate = $FullGateEvidence
    SignedGuiAcceptance = $SignedGuiAcceptanceEvidence
    DeployedSource = $DeployedSourceEvidence
    ProductionSmoke = $ProductionSmokeEvidence
    PublicIngressCutover = $PublicIngressCutoverEvidence
}

if ($ReleasePhase -eq "PostPromoteFloor") {
    Step "post-promote-floor" "Raise MIN_CLIENT_VERSION only after immutable feed readback"
    if ($Version -ne "2.2.2") {
        throw "MIN_CLIENT_VERSION promotion is locked to version 2.2.2"
    }
    if (-not $ApplyMinClientFloor) {
        throw "PostPromoteFloor requires -ApplyMinClientFloor"
    }
    if (-not $PreparedManifest -or -not (Test-Path -LiteralPath $PreparedManifest -PathType Leaf)) {
        throw "prepared manifest is missing: $PreparedManifest"
    }
    if (-not $FeedPromotionReadback -or -not (Test-Path -LiteralPath $FeedPromotionReadback -PathType Leaf)) {
        throw "feed promotion readback is missing: $FeedPromotionReadback"
    }
    if (-not $MinClientFloorEvidence) {
        throw "PostPromoteFloor requires a new -MinClientFloorEvidence path"
    }
    if (Test-Path -LiteralPath $MinClientFloorEvidence) {
        throw "MIN_CLIENT_VERSION evidence path already exists: $MinClientFloorEvidence"
    }
    if (-not $ReleaseOperatorIdentity) {
        throw "PostPromoteFloor requires -ReleaseOperatorIdentity"
    }
    $floorArgs = @(
        "scripts\phase9_business_api_deploy.py",
        "--target", "prod",
        "--promote-min-client-floor",
        "--prepared-manifest", $PreparedManifest,
        "--feed-promotion-readback", $FeedPromotionReadback,
        "--operator-identity", $ReleaseOperatorIdentity,
        "--json-out", $MinClientFloorEvidence,
        "--apply",
        "--i-understand-min-client-floor"
    )
    if ($Phase9EnvPath) {
        $floorArgs += @("--path", $Phase9EnvPath)
    }
    & python $floorArgs
    if ($LASTEXITCODE -ne 0) { throw "MIN_CLIENT_VERSION production promotion failed" }
    $floorEvidence = Get-Content -LiteralPath $MinClientFloorEvidence -Raw | ConvertFrom-Json
    if (
        $floorEvidence.schema -ne "costflow.min_client_floor_promotion.v1" -or
        $floorEvidence.ready -ne $true -or
        $floorEvidence.min_client_floor.before -ne "2.2.1" -or
        $floorEvidence.min_client_floor.remote_env_readback -ne "2.2.2" -or
        $floorEvidence.min_client_floor.business_api_readback -ne "2.2.2"
    ) {
        throw "MIN_CLIENT_VERSION evidence did not prove the one-time 2.2.2 promotion"
    }
    Write-Host "MIN_CLIENT_VERSION 2.2.2 READY: $MinClientFloorEvidence" -ForegroundColor Green
    return
}

if ($ReleasePhase -eq "Finalize") {
    Step "finalize" "Fast-forward main, create annotated tag, publish and read back GitHub Release"
    if ($Version -ne "2.2.2") {
        throw "release finalization is locked to version 2.2.2"
    }
    if (-not $ApplyReleaseFinalization) {
        throw "Finalize requires -ApplyReleaseFinalization"
    }
    if (-not $PreparedManifest) {
        $PreparedManifest = "release_out\promotion-prepared-$Version.json"
    }
    if (-not (Test-Path -LiteralPath $PreparedManifest -PathType Leaf)) {
        throw "prepared manifest is missing: $PreparedManifest"
    }
    if (-not $PostPromoteEvidence -or -not (Test-Path -LiteralPath $PostPromoteEvidence -PathType Leaf)) {
        throw "post-promote evidence is missing: $PostPromoteEvidence"
    }
    if (-not $ReleaseOperatorIdentity) {
        throw "Finalize requires -ReleaseOperatorIdentity"
    }
    if (-not $ReleaseFinalizationArtifactDir) {
        $ReleaseFinalizationArtifactDir = "release_out\github-release-finalization-$Version"
    }
    if (-not $GitHubReleaseEvidence) {
        $GitHubReleaseEvidence = "release_out\github-release-$Version.json"
    }
    python scripts\release_promotion_manifest.py finalize `
        --prepared-manifest $PreparedManifest `
        --post-promote-evidence $PostPromoteEvidence `
        --operator-identity $ReleaseOperatorIdentity `
        --artifact-dir $ReleaseFinalizationArtifactDir `
        --json-out $GitHubReleaseEvidence `
        --apply `
        --i-understand-github-release
    if ($LASTEXITCODE -ne 0) { throw "release finalization failed" }
    $githubPayload = Get-Content -LiteralPath $GitHubReleaseEvidence -Raw | ConvertFrom-Json
    if (
        $githubPayload.ready -ne $true -or
        $githubPayload.evidence_type -ne "github_release" -or
        $githubPayload.github_release.target_commit -ne $githubPayload.binding.commit
    ) {
        throw "GitHub Release evidence did not bind the release-final H"
    }
    Write-Host "GitHub Release READY: $GitHubReleaseEvidence" -ForegroundColor Green
    return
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
    if (-not $GitHubReleaseEvidence -or -not (Test-Path -LiteralPath $GitHubReleaseEvidence -PathType Leaf)) {
        throw "GitHub Release evidence is missing: $GitHubReleaseEvidence"
    }
    $terminalManifest = "release_out\promotion-terminal-$Version.json"
    python scripts\release_promotion_manifest.py terminal `
        --prepared-manifest $PreparedManifest `
        --post-promote-evidence $PostPromoteEvidence `
        --github-release-evidence $GitHubReleaseEvidence `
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
    if (-not $BusinessScenarioEvidence -or -not (Test-Path -LiteralPath $BusinessScenarioEvidence -PathType Leaf)) {
        throw "BUSINESS scenario evidence is missing: $BusinessScenarioEvidence"
    }
    if (-not $BusinessGateEvidence -or -not (Test-Path -LiteralPath $BusinessGateEvidence -PathType Leaf)) {
        throw "BUSINESS Gate evidence is missing: $BusinessGateEvidence"
    }
    $preSignGateEvidence = @{
        BusinessTerminal = $BusinessTerminalEvidence
        CandidateBehavior = $CandidateBehaviorEvidence
        FullCloudAuthority = $FullCloudAuthorityEvidence
        ApplicationRestore = $ApplicationRestoreEvidence
        CurrentSourcePerformance = $CurrentSourcePerformanceEvidence
        FullGate = $FullGateEvidence
    }
    foreach ($entry in $preSignGateEvidence.GetEnumerator()) {
        if (-not $entry.Value -or -not (Test-Path -LiteralPath $entry.Value -PathType Leaf)) {
            throw "Build requires $($entry.Key) evidence before creating signed bytes: $($entry.Value)"
        }
    }
}

if ($ReleasePhase -eq "ControlledRelease") {
    if ($DatabaseFingerprint -notmatch '^[0-9a-fA-F]{64}$') {
        throw "ControlledRelease requires the current task-stack database fingerprint"
    }
    if (-not $BusinessScenarioEvidence -or -not (Test-Path -LiteralPath $BusinessScenarioEvidence -PathType Leaf)) {
        throw "ControlledRelease requires the frozen GREEN BUSINESS scenario: $BusinessScenarioEvidence"
    }
    if (-not $FullGateEvidence -or -not (Test-Path -LiteralPath $FullGateEvidence -PathType Leaf)) {
        throw "ControlledRelease requires the completed full Gate receipt: $FullGateEvidence"
    }
    if (-not $CandidateActionInventory -or -not (Test-Path -LiteralPath $CandidateActionInventory -PathType Leaf)) {
        throw "ControlledRelease requires the current 41-action inventory: $CandidateActionInventory"
    }
}

if ($ReleasePhase -in @("Build", "ControlledRelease", "PrepareAndPromote")) {
    if (-not $ReleaseWorkspace) {
        throw "Build, ControlledRelease and PrepareAndPromote require -ReleaseWorkspace"
    }
    $releaseWorkspacePath = [System.IO.Path]::GetFullPath($ReleaseWorkspace)
    $repoRootPath = [System.IO.Path]::GetFullPath($repoRoot)
    $repoPrefix = $repoRootPath.TrimEnd('\') + '\'
    if (
        $releaseWorkspacePath -eq $repoRootPath -or
        $releaseWorkspacePath.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)
    ) {
        throw "release workspace must be outside the repository"
    }
    if ($ReleasePhase -in @("Build", "ControlledRelease")) {
        if ($Version -eq "2.2.2" -and -not $FullSetup) {
            throw "2.2.2 Build requires -FullSetup; Full Setup is a mandatory signed asset"
        }
        if (-not $DeltaBaselineNupkgPath) {
            throw "2.2.2 Build requires -DeltaBaselineNupkgPath"
        }
        $deltaBaselineSourcePath = [System.IO.Path]::GetFullPath($DeltaBaselineNupkgPath)
        if (-not (Test-Path -LiteralPath $deltaBaselineSourcePath -PathType Leaf)) {
            throw "delta baseline full nupkg is missing: $deltaBaselineSourcePath"
        }
        if (
            [System.IO.Path]::GetFileName($deltaBaselineSourcePath) -cne "CostFlow-$requiredDeltaBaselineVersion-full.nupkg" -or
            (Get-Item -LiteralPath $deltaBaselineSourcePath).Length -ne $requiredDeltaBaselineBytes
        ) {
            throw "delta baseline identity or bytes do not match the accepted 2.2.1 full nupkg"
        }
        $deltaBaselineSourceSha256 = (Get-FileHash -LiteralPath $deltaBaselineSourcePath -Algorithm SHA256).Hash.ToLower()
        if ($deltaBaselineSourceSha256 -ne $requiredDeltaBaselineSha256) {
            throw "delta baseline SHA256 does not match the accepted 2.2.1 full nupkg"
        }
        if (Test-Path -LiteralPath $releaseWorkspacePath) {
            throw "release workspace must not already exist"
        }
        New-Item -ItemType Directory -Path $releaseWorkspacePath | Out-Null
        New-Item -ItemType Directory -Path (Join-Path $releaseWorkspacePath "build") | Out-Null
        New-Item -ItemType Directory -Path (Join-Path $releaseWorkspacePath "dist") | Out-Null
        New-Item -ItemType Directory -Path (Join-Path $releaseWorkspacePath "release") | Out-Null
        $buildInvocationId = [guid]::NewGuid().ToString("N")
    } elseif (-not (Test-Path -LiteralPath $releaseWorkspacePath -PathType Container)) {
        throw "release workspace does not exist: $releaseWorkspacePath"
    }
    $buildRoot = Join-Path $releaseWorkspacePath "build"
    $distRoot = Join-Path $releaseWorkspacePath "dist"
    $releaseDir = Join-Path $releaseWorkspacePath "release"
    $fullSetupStage = Join-Path $releaseWorkspacePath "full-setup"
    $appDistDir = Join-Path $distRoot "CostFlow"
    $deltaBaselineReleasePath = Join-Path $releaseDir "CostFlow-$requiredDeltaBaselineVersion-full.nupkg"
    $signedBuildManifest = Join-Path $releaseDir "signed-build-$Version.json"
    $signedBuildPreflight = Join-Path $releaseDir "signed-build-preflight-$Version.json"
    $feedPromotionReadback = Join-Path $releaseDir "feed-promotion-readback-$Version.json"
}

if ($ReleasePhase -in @("Build", "ControlledRelease")) {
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
if (-not $SourceArchivePath -or -not (Test-Path -LiteralPath $SourceArchivePath -PathType Leaf)) {
    throw "frozen source archive is missing: $SourceArchivePath"
}
$SourceArchivePath = [System.IO.Path]::GetFullPath($SourceArchivePath)
$repoArchivePrefix = ([System.IO.Path]::GetFullPath($repoRoot)).TrimEnd('\') + '\'
if ($SourceArchivePath.StartsWith($repoArchivePrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "frozen source archive must be outside the repository"
}
$sourceArchiveSha256 = (Get-FileHash -LiteralPath $SourceArchivePath -Algorithm SHA256).Hash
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
    python scripts\release_promotion_manifest.py signed-build `
        --release-dir $releaseDir `
        --version $Version `
        --source-commit $sourceCommit `
        --source-tree $sourceTree `
        --build-invocation-id $buildInvocationId `
        --business-scenario $BusinessScenarioEvidence `
        --business-gate $BusinessGateEvidence `
        --business-terminal-evidence $BusinessTerminalEvidence `
        --candidate-behavior-evidence $CandidateBehaviorEvidence `
        --full-cloud-authority-evidence $FullCloudAuthorityEvidence `
        --application-restore-evidence $ApplicationRestoreEvidence `
        --current-source-performance-evidence $CurrentSourcePerformanceEvidence `
        --full-gate-evidence $FullGateEvidence `
        --preflight-only `
        --json-out $signedBuildPreflight
    if ($LASTEXITCODE -ne 0) { throw "signed build gate preflight failed before build" }
    $signedBuildPreflightPayload = Get-Content -LiteralPath $signedBuildPreflight -Raw | ConvertFrom-Json
    if (
        $signedBuildPreflightPayload.schema -ne "costflow.signed_build_preflight.v1" -or
        $signedBuildPreflightPayload.ready -ne $true -or
        $signedBuildPreflightPayload.binding.commit -ne $sourceCommit -or
        $signedBuildPreflightPayload.binding.tree -ne $sourceTree
    ) {
        throw "signed build gate preflight identity mismatch"
    }
}

if ($ReleasePhase -eq "ControlledRelease") {
    $fullGate = Get-Content -LiteralPath $FullGateEvidence -Raw | ConvertFrom-Json
    $gatingSections = @($fullGate.sections | Where-Object { $_.gating -eq $true })
    if (
        $fullGate.schema -ne "costflow.full_quality_gate.v1" -or
        $fullGate.formal -ne $false -or
        $fullGate.ready -ne $false -or
        $fullGate.terminal_status -ne "passed_non_formal" -or
        $fullGate.aggregate_exit_code -ne 0 -or
        $fullGate.worktree_clean -ne $true -or
        $gatingSections.Count -ne 4 -or
        @($gatingSections | Where-Object { $_.passed -ne $true }).Count -ne 0
    ) {
        throw "ControlledRelease full Gate receipt is not a complete GREEN non-formal Gate"
    }
    $pDescriptor = $fullGate.phase7s_identity.P.manifest
    $tDescriptor = $fullGate.phase7s_identity.T.manifest
    foreach ($descriptor in @($pDescriptor, $tDescriptor)) {
        if (-not $descriptor.path -or -not (Test-Path -LiteralPath $descriptor.path -PathType Leaf)) {
            throw "ControlledRelease Gate identity manifest is missing"
        }
        $identityHash = (Get-FileHash -LiteralPath $descriptor.path -Algorithm SHA256).Hash.ToLower()
        if ($identityHash -ne ([string]$descriptor.sha256).ToLower()) {
            throw "ControlledRelease Gate identity manifest hash mismatch"
        }
    }
    $pIdentity = Get-Content -LiteralPath $pDescriptor.path -Raw | ConvertFrom-Json
    $tIdentity = Get-Content -LiteralPath $tDescriptor.path -Raw | ConvertFrom-Json
    if (
        $pIdentity.head -ne $tIdentity.head -or
        $pIdentity.tree -ne $tIdentity.tree -or
        $pIdentity.tracked_dirty_count -ne 0 -or
        $tIdentity.tracked_dirty_count -ne 0
    ) {
        throw "ControlledRelease Gate P/T identity mismatch"
    }
    $gateHead = ([string]$pIdentity.head).ToLower()
    $gateTree = ([string]$pIdentity.tree).ToLower()
    $controlledPaths = @(git diff --name-only $gateHead $sourceCommit)
    $sourceParent = (git rev-parse HEAD^).Trim().ToLower()
    if ($LASTEXITCODE -ne 0) { throw "ControlledRelease source parent is unavailable" }
    $methodPaths = @(
        "docs/DEVELOPMENT.md",
        "scripts/release.ps1",
        "tests/test_release_222_contract.py"
    )
    if ($ControlledTerminalProductRecovery) {
        $expectedTerminalRecoveryParent = "4748579ae6dd17f9a9882dce9fd98cc63e08a8a7"
        $expectedTerminalRecoveryPaths = @(
            "business_api/analysis_projections.py",
            "business_api/compute_projection_jobs.py",
            "business_api/docker-compose.snippet.yml",
            "business_api/postgres_read_models.py",
            "costflow/views/grid.py",
            "costflow/views/grid_columns.py",
            "costflow/views/metrics_view.py",
            "costflow/views/presenter.py",
            "docs/DEVELOPMENT.md",
            "docs/SYMBOLS.md",
            "docs/architecture/direct_sql_allowlist.json",
            "scripts/release.ps1",
            "scripts/phase9_release_sanity_gate.py",
            "tests/test_additional_compute_jobs.py",
            "tests/test_analysis_projection_read_model.py",
            "tests/test_business_api_config.py",
            "tests/test_release_222_contract.py"
        )
        $terminalRecoveryPaths = @(git diff --name-only $sourceParent $sourceCommit)
        $terminalProductSameH = (
            $gateHead -eq $sourceCommit.ToLower() -and
            $gateTree -eq $sourceTree.ToLower() -and
            $sourceParent -eq $expectedTerminalRecoveryParent -and
            -not (Compare-Object -ReferenceObject $expectedTerminalRecoveryPaths -DifferenceObject $terminalRecoveryPaths)
        )
        $terminalMethodPaths = @(
            "scripts/release.ps1",
            "tests/test_release_222_contract.py"
        )
        $sourceParentTree = (git rev-parse "$sourceParent^{tree}").Trim().ToLower()
        $terminalMethodSuccessor = (
            $gateHead -eq $sourceParent -and
            $gateTree -eq $sourceParentTree -and
            -not (Compare-Object -ReferenceObject $terminalMethodPaths -DifferenceObject $terminalRecoveryPaths)
        )
        $terminalSignedGuiRecoveryPaths = @(
            "costflow/app/signed_gui_acceptance.py",
            "costflow/services/business_api_client.py",
            "docs/SYMBOLS.md",
            "scripts/release.ps1",
            "tests/test_business_api_client.py",
            "tests/test_release_222_contract.py",
            "tests/test_signed_gui_acceptance.py"
        )
        $sourceGrandParent = (git rev-parse "$sourceParent^").Trim().ToLower()
        $sourceGrandParentTree = (git rev-parse "$sourceGrandParent^{tree}").Trim().ToLower()
        $parentRecoveryPaths = @(git diff --name-only $sourceGrandParent $sourceParent)
        $terminalSignedGuiRecovery = (
            $gateHead -eq $sourceGrandParent -and
            $gateTree -eq $sourceGrandParentTree -and
            -not (Compare-Object -ReferenceObject $terminalMethodPaths -DifferenceObject $parentRecoveryPaths) -and
            -not (Compare-Object -ReferenceObject $terminalSignedGuiRecoveryPaths -DifferenceObject $terminalRecoveryPaths)
        )
        if (
            $ControlledProductRecovery -or
            $ControlledDeltaRecovery -or
            $ControlledFullSetupVerifyRecovery -or
            (-not $terminalProductSameH -and -not $terminalMethodSuccessor -and -not $terminalSignedGuiRecovery)
        ) {
            throw "Controlled terminal product recovery requires the exact same-H product Gate or its exact approved recovery successor"
        }
    } elseif ($ControlledFullSetupVerifyRecovery) {
        if (-not $ControlledDeltaRecovery -or -not $ControlledProductRecovery) {
            throw "Controlled Full Setup verify recovery requires the product and delta recovery switches"
        }
        & git merge-base --is-ancestor $gateHead $sourceCommit
        if ($LASTEXITCODE -ne 0) {
            throw "Controlled Full Setup verify recovery must descend from the GREEN Gate H"
        }
        $controlledCommits = @(git rev-list --reverse "$gateHead..$sourceCommit")
        $firstControlledCommit = ([string]$controlledCommits[0]).ToLower()
        $secondControlledCommit = ([string]$controlledCommits[1]).ToLower()
        $thirdControlledCommit = ([string]$controlledCommits[2]).ToLower()
        $fourthControlledCommit = ([string]$controlledCommits[3]).ToLower()
        $firstControlledPaths = @(git diff --name-only $gateHead $firstControlledCommit)
        $productRecoveryPaths = @(git diff --name-only $firstControlledCommit $secondControlledCommit)
        $deltaRecoveryPaths = @(git diff --name-only $secondControlledCommit $thirdControlledCommit)
        $fullSetupVerifyRecoveryPaths = @(git diff --name-only $thirdControlledCommit $fourthControlledCommit)
        $expectedProductRecoveryPaths = @(
            "costflow/app/controllers/cloud_authority.py",
            "costflow/app/controllers/grid_controller.py",
            "costflow/services/cloud_runtime.py",
            "costflow/views/cloud_login_dialog.py",
            "docs/DEVELOPMENT.md",
            "docs/SYMBOLS.md",
            "scripts/release.ps1",
            "tests/test_business_api_contracts.py",
            "tests/test_login_gate.py",
            "tests/test_release_222_contract.py"
        )
        $expectedDeltaRecoveryPaths = @(
            "scripts/release.ps1",
            "tests/test_release_222_contract.py"
        )
        $expectedFullSetupVerifyRecoveryPaths = @(
            "scripts/build_full_setup.py",
            "scripts/release.ps1",
            "tests/test_release_222_contract.py"
        )
        if (
            $LASTEXITCODE -ne 0 -or
            $controlledCommits.Count -ne 4 -or
            $fourthControlledCommit -ne $sourceCommit.ToLower() -or
            (Compare-Object -ReferenceObject $methodPaths -DifferenceObject $firstControlledPaths) -or
            (Compare-Object -ReferenceObject $expectedProductRecoveryPaths -DifferenceObject $productRecoveryPaths) -or
            (Compare-Object -ReferenceObject $expectedDeltaRecoveryPaths -DifferenceObject $deltaRecoveryPaths) -or
            (Compare-Object -ReferenceObject $expectedFullSetupVerifyRecoveryPaths -DifferenceObject $fullSetupVerifyRecoveryPaths)
        ) {
            throw "Controlled Full Setup verify recovery must be the exact fourth successor with only the approved release/test paths"
        }
    } elseif ($ControlledDeltaRecovery) {
        if (-not $ControlledProductRecovery) {
            throw "Controlled delta recovery requires -ControlledProductRecovery"
        }
        & git merge-base --is-ancestor $gateHead $sourceCommit
        if ($LASTEXITCODE -ne 0) {
            throw "Controlled delta recovery must descend from the GREEN Gate H"
        }
        $controlledCommits = @(git rev-list --reverse "$gateHead..$sourceCommit")
        $firstControlledCommit = if ($controlledCommits.Count -ge 1) {
            ([string]$controlledCommits[0]).ToLower()
        } else { "" }
        $secondControlledCommit = if ($controlledCommits.Count -ge 2) {
            ([string]$controlledCommits[1]).ToLower()
        } else { "" }
        $thirdControlledCommit = if ($controlledCommits.Count -ge 3) {
            ([string]$controlledCommits[2]).ToLower()
        } else { "" }
        $firstControlledPaths = @(git diff --name-only $gateHead $firstControlledCommit)
        $productRecoveryPaths = @(git diff --name-only $firstControlledCommit $secondControlledCommit)
        $deltaRecoveryPaths = @(git diff --name-only $secondControlledCommit $thirdControlledCommit)
        $expectedProductRecoveryPaths = @(
            "costflow/app/controllers/cloud_authority.py",
            "costflow/app/controllers/grid_controller.py",
            "costflow/services/cloud_runtime.py",
            "costflow/views/cloud_login_dialog.py",
            "docs/DEVELOPMENT.md",
            "docs/SYMBOLS.md",
            "scripts/release.ps1",
            "tests/test_business_api_contracts.py",
            "tests/test_login_gate.py",
            "tests/test_release_222_contract.py"
        )
        $expectedDeltaRecoveryPaths = @(
            "scripts/release.ps1",
            "tests/test_release_222_contract.py"
        )
        if (
            $LASTEXITCODE -ne 0 -or
            $controlledCommits.Count -ne 3 -or
            $thirdControlledCommit -ne $sourceCommit.ToLower() -or
            (Compare-Object -ReferenceObject $methodPaths -DifferenceObject $firstControlledPaths) -or
            (Compare-Object -ReferenceObject $expectedProductRecoveryPaths -DifferenceObject $productRecoveryPaths) -or
            (Compare-Object -ReferenceObject $expectedDeltaRecoveryPaths -DifferenceObject $deltaRecoveryPaths)
        ) {
            throw "Controlled delta recovery must be the exact third successor with only the approved release/test paths"
        }
    } elseif ($ControlledProductRecovery) {
        & git merge-base --is-ancestor $gateHead $sourceCommit
        if ($LASTEXITCODE -ne 0) {
            throw "Controlled product recovery must descend from the GREEN Gate H"
        }
        $controlledCommits = @(git rev-list --reverse "$gateHead..$sourceCommit")
        $firstControlledCommit = if ($controlledCommits.Count -ge 1) {
            ([string]$controlledCommits[0]).ToLower()
        } else { "" }
        $secondControlledCommit = if ($controlledCommits.Count -ge 2) {
            ([string]$controlledCommits[1]).ToLower()
        } else { "" }
        $firstControlledPaths = @(git diff --name-only $gateHead $firstControlledCommit)
        $recoveryPaths = @(git diff --name-only $sourceParent $sourceCommit)
        $expectedRecoveryPaths = @(
            "costflow/app/controllers/cloud_authority.py",
            "costflow/app/controllers/grid_controller.py",
            "costflow/services/cloud_runtime.py",
            "costflow/views/cloud_login_dialog.py",
            "docs/DEVELOPMENT.md",
            "docs/SYMBOLS.md",
            "scripts/release.ps1",
            "tests/test_business_api_contracts.py",
            "tests/test_login_gate.py",
            "tests/test_release_222_contract.py"
        )
        if (
            $LASTEXITCODE -ne 0 -or
            $controlledCommits.Count -ne 2 -or
            $firstControlledCommit -ne $sourceParent -or
            $secondControlledCommit -ne $sourceCommit.ToLower() -or
            (Compare-Object -ReferenceObject $methodPaths -DifferenceObject $firstControlledPaths) -or
            (Compare-Object -ReferenceObject $expectedRecoveryPaths -DifferenceObject $recoveryPaths)
        ) {
            throw "Controlled product recovery must be the exact second successor with the approved product/test/release paths"
        }
    } elseif (
        $gateHead -ne $sourceCommit.ToLower() -or
        $gateTree -ne $sourceTree.ToLower() -or
        $controlledPaths.Count -ne 0
    ) {
        throw "ControlledRelease Gate P/T must be same-H with source commit/tree and an empty diff"
    }
    $controlledGateReceiptSha256 = (Get-FileHash -LiteralPath $FullGateEvidence -Algorithm SHA256).Hash.ToLower()
    $frozenScenario = Get-Content -LiteralPath $BusinessScenarioEvidence -Raw | ConvertFrom-Json
    $frozenBinding = $frozenScenario.release_identity
    $frozenHashFields = @(
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint"
    )
    foreach ($field in $frozenHashFields) {
        if (([string]$frozenBinding.$field) -notmatch '^[0-9a-fA-F]{64}$') {
            throw "ControlledRelease frozen BUSINESS binding is incomplete: $field"
        }
    }
    Write-Host "ControlledRelease Gate READY: head=$gateHead tree=$gateTree receipt_sha256=$controlledGateReceiptSha256" -ForegroundColor Green
    python scripts\release_promotion_manifest.py controlled-signed-build `
        --release-dir $releaseDir `
        --version $Version `
        --source-commit $sourceCommit `
        --source-tree $sourceTree `
        --source-archive $SourceArchivePath `
        --database-fingerprint $DatabaseFingerprint `
        --build-invocation-id $buildInvocationId `
        --business-scenario $BusinessScenarioEvidence `
        --business-gate $BusinessGateEvidence `
        --business-terminal-evidence $BusinessTerminalEvidence `
        --candidate-behavior-evidence $CandidateBehaviorEvidence `
        --full-cloud-authority-evidence $FullCloudAuthorityEvidence `
        --application-restore-evidence $ApplicationRestoreEvidence `
        --current-source-performance-evidence $CurrentSourcePerformanceEvidence `
        --full-gate-evidence $FullGateEvidence `
        --candidate-action-inventory $CandidateActionInventory `
        --preflight-only `
        --json-out $signedBuildPreflight
    if ($LASTEXITCODE -ne 0) { throw "controlled signed-build preflight failed before build" }
    $controlledPreflight = Get-Content -LiteralPath $signedBuildPreflight -Raw | ConvertFrom-Json
    if (
        $controlledPreflight.schema -ne "costflow.signed_build_preflight.v1" -or
        $controlledPreflight.ready -ne $true -or
        $controlledPreflight.binding.commit -ne $sourceCommit -or
        $controlledPreflight.binding.tree -ne $sourceTree -or
        $controlledPreflight.controlled_release.action_count -ne 41
    ) {
        throw "controlled signed-build preflight identity mismatch"
    }
}

# ============================================================================
# [2/6] PyInstaller
# ============================================================================
if ($ReleasePhase -in @("Build", "ControlledRelease")) {
    Step "2/6" "PyInstaller (~5-10 分钟)"
    python -m PyInstaller CostFlow.spec --noconfirm --log-level WARN `
        --clean `
        --workpath $buildRoot `
        --distpath $distRoot
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败 rc=$LASTEXITCODE" }

# ============================================================================
# [3/6] vpk pack (签名)
# ============================================================================
Step "3/6" "vpk pack (Velopack 打包 + 签名 + delta, ~30 秒)"

$deltaBaselineReleasePath = Join-Path $releaseDir "CostFlow-$requiredDeltaBaselineVersion-full.nupkg"
if (Test-Path -LiteralPath $deltaBaselineReleasePath) {
    throw "delta baseline destination already exists: $deltaBaselineReleasePath"
}
Copy-Item -LiteralPath $deltaBaselineSourcePath -Destination $deltaBaselineReleasePath
$deltaBaselineReleaseSha256 = (Get-FileHash -LiteralPath $deltaBaselineReleasePath -Algorithm SHA256).Hash.ToLower()
if (
    (Get-Item -LiteralPath $deltaBaselineReleasePath).Length -ne $requiredDeltaBaselineBytes -or
    $deltaBaselineReleaseSha256 -ne $requiredDeltaBaselineSha256
) {
    throw "copied delta baseline does not match the accepted 2.2.1 full nupkg"
}

$signParams = "/a /f `"$PfxPath`" /p `"$pfxPwd`" /td sha256 /fd sha256 /tr http://timestamp.digicert.com"
& $vpk pack `
    --packId CostFlow `
    --packVersion $Version `
    --packDir $appDistDir `
    --mainExe CostFlow.exe `
    --outputDir $releaseDir `
    --packTitle "CostFlow" `
    --packAuthors "汤怀鑫·Cost工作室" `
    --delta BestSpeed `
    --signParams $signParams
if ($LASTEXITCODE -ne 0) { throw "vpk pack 失败 rc=$LASTEXITCODE" }

Get-ChildItem $releaseDir -Filter "*$Version*" | Format-Table Name, @{N='Size_MB';E={[math]::Round($_.Length/1MB,2)}} -AutoSize

$fullNupkg = Join-Path $releaseDir "CostFlow-$Version-full.nupkg"
$deltaNupkg = Join-Path $releaseDir "CostFlow-$Version-delta.nupkg"
$feedPath = Join-Path $releaseDir "releases.win.json"
foreach ($requiredReleaseAsset in @($fullNupkg, $deltaNupkg, $feedPath)) {
    if (-not (Test-Path -LiteralPath $requiredReleaseAsset -PathType Leaf)) {
        throw "vpk required release asset is missing: $requiredReleaseAsset"
    }
}
$deltaNupkgBytes = (Get-Item -LiteralPath $deltaNupkg).Length
if ($deltaNupkgBytes -le 0) {
    throw "vpk delta nupkg is empty: $deltaNupkg"
}
$deltaNupkgSha256 = (Get-FileHash -LiteralPath $deltaNupkg -Algorithm SHA256).Hash.ToLower()
$feedPayload = Get-Content -LiteralPath $feedPath -Raw | ConvertFrom-Json
$feedAssets = @($feedPayload.Assets)
$deltaFeedEntries = @(
    $feedAssets | Where-Object {
        $_.FileName -ceq "CostFlow-$Version-delta.nupkg" -and
        $_.Version -ceq $Version -and
        $_.Type -ceq "Delta"
    }
)
$baselineFeedEntries = @(
    $feedAssets | Where-Object {
        $_.FileName -ceq "CostFlow-$requiredDeltaBaselineVersion-full.nupkg" -and
        $_.Version -ceq $requiredDeltaBaselineVersion -and
        $_.Type -ceq "Full"
    }
)
if (
    $deltaFeedEntries.Count -ne 1 -or
    [int64]$deltaFeedEntries[0].Size -ne $deltaNupkgBytes -or
    ([string]$deltaFeedEntries[0].SHA256).ToLower() -ne $deltaNupkgSha256 -or
    $baselineFeedEntries.Count -ne 1 -or
    [int64]$baselineFeedEntries[0].Size -ne $requiredDeltaBaselineBytes -or
    ([string]$baselineFeedEntries[0].SHA256).ToLower() -ne $requiredDeltaBaselineSha256
) {
    throw "releases.win.json does not bind the accepted delta baseline and generated delta"
}

# Bind every signed full-package member before recording or publishing feed bytes.
& python -c "import sys; from costflow.services.package_content import bind_package_content; bind_package_content(sys.argv[1], sys.argv[2])" $feedPath $fullNupkg
if ($LASTEXITCODE -ne 0) { throw "full-package content digest binding failed" }

# vpk signs the application copy stored in the full nupkg, not the input
# appDist directory. Promote that exact signed byte sequence back to appDist
# before any other release asset is assembled from it.
$mainExe = Join-Path $appDistDir "CostFlow.exe"
$nupkgMainExeTemp = Join-Path $appDistDir "CostFlow.signed-from-nupkg.exe"
if (-not (Test-Path -LiteralPath $fullNupkg -PathType Leaf)) {
    throw "vpk full nupkg is missing: $fullNupkg"
}
if (Test-Path -LiteralPath $nupkgMainExeTemp) {
    throw "signed nupkg extraction target already exists: $nupkgMainExeTemp"
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$nupkgArchive = [System.IO.Compression.ZipFile]::OpenRead($fullNupkg)
try {
    $nupkgMainExeEntries = @(
        $nupkgArchive.Entries | Where-Object { $_.FullName -ceq "lib/app/CostFlow.exe" }
    )
    if ($nupkgMainExeEntries.Count -ne 1) {
        throw "full nupkg must contain exactly one lib/app/CostFlow.exe; found $($nupkgMainExeEntries.Count)"
    }
    [System.IO.Compression.ZipFileExtensions]::ExtractToFile(
        $nupkgMainExeEntries[0],
        $nupkgMainExeTemp,
        $false
    )
    $nupkgMainExeBytes = $nupkgMainExeEntries[0].Length
} finally {
    $nupkgArchive.Dispose()
}
$nupkgMainExeSignature = Get-AuthenticodeSignature -LiteralPath $nupkgMainExeTemp
if ($nupkgMainExeSignature.Status -ne "Valid") {
    throw "full nupkg CostFlow.exe must have Authenticode=Valid"
}
$nupkgMainExeSha256 = (Get-FileHash -LiteralPath $nupkgMainExeTemp -Algorithm SHA256).Hash.ToLower()
Move-Item -LiteralPath $nupkgMainExeTemp -Destination $mainExe -Force
$appDistMainExeSha256 = (Get-FileHash -LiteralPath $mainExe -Algorithm SHA256).Hash.ToLower()
$appDistMainExeSignature = Get-AuthenticodeSignature -LiteralPath $mainExe
if (
    $appDistMainExeSha256 -ne $nupkgMainExeSha256 -or
    (Get-Item -LiteralPath $mainExe).Length -ne $nupkgMainExeBytes -or
    $appDistMainExeSignature.Status -ne "Valid"
) {
    throw "appDist CostFlow.exe does not match the signed full nupkg entry"
}
Write-Host "Signed main EXE promoted from full nupkg: sha256=$appDistMainExeSha256" -ForegroundColor Green

# True Portable layout: the marker is a sibling of current/, never inside it.
$portableStage = Join-Path $releaseDir "portable-$Version"
$portableZip = Join-Path $releaseDir "CostFlow-win-Portable.zip"
Remove-Item -LiteralPath $portableStage -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $portableZip -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path (Join-Path $portableStage "current") | Out-Null
Copy-Item -Path (Join-Path $appDistDir "*") -Destination (Join-Path $portableStage "current") -Recurse -Force
New-Item -ItemType File -Force -Path (Join-Path $portableStage ".portable") | Out-Null
New-PortableZip -SourceRoot $portableStage -DestinationPath $portableZip
Remove-Item -LiteralPath $portableStage -Recurse -Force

# ============================================================================
# [4/6] 必需 Full Setup
# ============================================================================
$preFullSetupSignature = Get-AuthenticodeSignature -LiteralPath $mainExe
if ($preFullSetupSignature.Status -ne "Valid") {
    throw "appDist 主 EXE 在 Full Setup 构建前必须 Authenticode=Valid"
}
if ($FullSetup) {
    Step "4/6" "Full Setup (Inno Setup)"
    python scripts\build_full_setup.py $Version `
        --velopack-setup (Join-Path $releaseDir "CostFlow-win-Setup.exe") `
        --ca-cer $CaCerPath `
        --output-dir $releaseDir `
        --staging-dir $fullSetupStage `
        --pfx $PfxPath `
        --pfx-password $pfxPwd
    if ($LASTEXITCODE -ne 0) { throw "Full Setup 构建失败 rc=$LASTEXITCODE" }
} else {
    throw "Full Setup is mandatory for the 2.2.2 signed asset set"
}
}

# ============================================================================
# [5/6] 生成 immutable promotion manifest；feed 强制最后发布
# ============================================================================
$setupExe = Join-Path $releaseDir "CostFlow-win-Setup.exe"
$mainSignature = Get-AuthenticodeSignature -LiteralPath $mainExe
$setupSignature = Get-AuthenticodeSignature -LiteralPath $setupExe
if ($mainSignature.Status -ne "Valid" -or $setupSignature.Status -ne "Valid") {
    throw "主 EXE 和 Setup 必须同时 Authenticode=Valid"
}
$mainThumbprint = $mainSignature.SignerCertificate.Thumbprint
$setupThumbprint = $setupSignature.SignerCertificate.Thumbprint
if ($mainThumbprint -ne $setupThumbprint) { throw "主 EXE 与 Setup signer 不一致" }
if ($FullSetup) {
    $fullSetupExe = Join-Path $releaseDir "CostFlow-Full-Setup-$Version.exe"
    $fullSetupSignature = Get-AuthenticodeSignature -LiteralPath $fullSetupExe
    if ($fullSetupSignature.Status -ne "Valid") { throw "Full Setup 必须 Authenticode=Valid" }
    if ($fullSetupSignature.SignerCertificate.Thumbprint -ne $mainThumbprint) {
        throw "Full Setup 与主 EXE signer 不一致"
    }
}

if ($ReleasePhase -eq "ControlledRelease") {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $portableArchive = [System.IO.Compression.ZipFile]::OpenRead($portableZip)
    try {
        $portableEntries = @(
            $portableArchive.Entries | Where-Object { $_.FullName -ceq "current/CostFlow.exe" }
        )
        if ($portableEntries.Count -ne 1) {
            throw "portable must contain exactly one current/CostFlow.exe; found $($portableEntries.Count)"
        }
        $portableEntry = $portableEntries[0]
        $portableExeBytes = $portableEntry.Length
        $portableVerificationExe = Join-Path $releaseDir "portable-CostFlow.verify.exe"
        if (Test-Path -LiteralPath $portableVerificationExe) {
            throw "portable verification target already exists: $portableVerificationExe"
        }
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile(
            $portableEntry,
            $portableVerificationExe,
            $false
        )
    } finally {
        $portableArchive.Dispose()
    }
    try {
        $portableExeSha256 = (Get-FileHash -LiteralPath $portableVerificationExe -Algorithm SHA256).Hash.ToLower()
        $portableExeSignature = Get-AuthenticodeSignature -LiteralPath $portableVerificationExe
        if (
            $portableExeSha256 -ne $appDistMainExeSha256 -or
            $portableExeSha256 -ne $nupkgMainExeSha256 -or
            $portableExeBytes -ne $nupkgMainExeBytes -or
            $portableExeSignature.Status -ne "Valid" -or
            $portableExeSignature.SignerCertificate.Thumbprint -ne $mainThumbprint
        ) {
            throw "appDist, full nupkg and portable CostFlow.exe identity/signature mismatch"
        }
    } finally {
        if (Test-Path -LiteralPath $portableVerificationExe) {
            Remove-Item -LiteralPath $portableVerificationExe -Force
        }
    }
    $fullSetupExe = Join-Path $releaseDir "CostFlow-Full-Setup-$Version.exe"
    $controlledArtifacts = @(
        [ordered]@{ label = "setup"; path = "CostFlow-win-Setup.exe"; size = (Get-Item -LiteralPath $setupExe).Length; sha256 = (Get-FileHash -LiteralPath $setupExe -Algorithm SHA256).Hash.ToLower() },
        [ordered]@{ label = "portable_zip"; path = "CostFlow-win-Portable.zip"; size = (Get-Item -LiteralPath $portableZip).Length; sha256 = (Get-FileHash -LiteralPath $portableZip -Algorithm SHA256).Hash.ToLower() },
        [ordered]@{ label = "portable_exe"; path = "CostFlow-win-Portable.zip::current/CostFlow.exe"; size = $portableExeBytes; sha256 = $portableExeSha256 },
        [ordered]@{ label = "delta_baseline_full_nupkg"; path = "CostFlow-$requiredDeltaBaselineVersion-full.nupkg"; size = $requiredDeltaBaselineBytes; sha256 = $requiredDeltaBaselineSha256 },
        [ordered]@{ label = "full_nupkg"; path = "CostFlow-$Version-full.nupkg"; size = (Get-Item -LiteralPath $fullNupkg).Length; sha256 = (Get-FileHash -LiteralPath $fullNupkg -Algorithm SHA256).Hash.ToLower() },
        [ordered]@{ label = "delta_nupkg"; path = "CostFlow-$Version-delta.nupkg"; size = $deltaNupkgBytes; sha256 = $deltaNupkgSha256 },
        [ordered]@{ label = "full_setup"; path = "CostFlow-Full-Setup-$Version.exe"; size = (Get-Item -LiteralPath $fullSetupExe).Length; sha256 = (Get-FileHash -LiteralPath $fullSetupExe -Algorithm SHA256).Hash.ToLower() },
        [ordered]@{ label = "feed"; path = "releases.win.json"; size = (Get-Item -LiteralPath $feedPath).Length; sha256 = (Get-FileHash -LiteralPath $feedPath -Algorithm SHA256).Hash.ToLower() }
    )
    python scripts\release_promotion_manifest.py controlled-signed-build `
        --release-dir $releaseDir `
        --version $Version `
        --source-commit $sourceCommit `
        --source-tree $sourceTree `
        --source-archive $SourceArchivePath `
        --database-fingerprint $DatabaseFingerprint `
        --build-invocation-id $buildInvocationId `
        --business-scenario $BusinessScenarioEvidence `
        --business-gate $BusinessGateEvidence `
        --business-terminal-evidence $BusinessTerminalEvidence `
        --candidate-behavior-evidence $CandidateBehaviorEvidence `
        --full-cloud-authority-evidence $FullCloudAuthorityEvidence `
        --application-restore-evidence $ApplicationRestoreEvidence `
        --current-source-performance-evidence $CurrentSourcePerformanceEvidence `
        --full-gate-evidence $FullGateEvidence `
        --candidate-action-inventory $CandidateActionInventory `
        --signer-thumbprint $mainThumbprint `
        --json-out $signedBuildManifest
    if ($LASTEXITCODE -ne 0) { throw "controlled signed build manifest generation failed" }
    $controlledManifest = Get-Content -LiteralPath $signedBuildManifest -Raw | ConvertFrom-Json
    if (
        $controlledManifest.schema -ne "costflow.signed_build.v1" -or
        $controlledManifest.binding.commit -ne $sourceCommit -or
        $controlledManifest.binding.tree -ne $sourceTree -or
        $controlledManifest.controlled_release.action_count -ne 41 -or
        $controlledManifest.artifacts.Count -ne 8
    ) {
        throw "controlled signed build manifest identity mismatch"
    }
    Write-Host "Controlled signed build manifest READY: $signedBuildManifest" -ForegroundColor Green
    return
}

if ($ReleasePhase -eq "Build") {
    python scripts\release_promotion_manifest.py signed-build `
        --release-dir $releaseDir `
        --version $Version `
        --source-commit $sourceCommit `
        --source-tree $sourceTree `
        --build-invocation-id $buildInvocationId `
        --business-scenario $BusinessScenarioEvidence `
        --business-gate $BusinessGateEvidence `
        --business-terminal-evidence $BusinessTerminalEvidence `
        --candidate-behavior-evidence $CandidateBehaviorEvidence `
        --full-cloud-authority-evidence $FullCloudAuthorityEvidence `
        --application-restore-evidence $ApplicationRestoreEvidence `
        --current-source-performance-evidence $CurrentSourcePerformanceEvidence `
        --full-gate-evidence $FullGateEvidence `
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

$promotionManifest = Join-Path $releaseDir "promotion-prepared-$Version.json"
python scripts\release_promotion_manifest.py prepared `
    --release-dir $releaseDir `
    --version $Version `
    --source-commit $sourceCommit `
    --source-tree $sourceTree `
    --source-archive-sha256 $sourceArchiveSha256 `
    --signer-thumbprint $mainThumbprint `
    --plan-compliance-evidence $PlanComplianceEvidence `
    --full-gate-evidence $FullGateEvidence `
    --business-terminal-evidence $BusinessTerminalEvidence `
    --candidate-behavior-evidence $CandidateBehaviorEvidence `
    --full-cloud-authority-evidence $FullCloudAuthorityEvidence `
    --application-restore-evidence $ApplicationRestoreEvidence `
    --current-source-performance-evidence $CurrentSourcePerformanceEvidence `
    --signed-build-manifest-evidence $signedBuildManifest `
    --actual-launched-image-evidence $SignedGuiAcceptanceEvidence `
    --signed-gui-acceptance-evidence $SignedGuiAcceptanceEvidence `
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
        --json-out $feedPromotionReadback `
        --i-understand-feed-promotion
    if ($LASTEXITCODE -ne 0) { throw "COS promotion 失败" }
    $feedReadback = Get-Content -LiteralPath $feedPromotionReadback -Raw | ConvertFrom-Json
    if (
        $feedReadback.schema -ne "costflow.feed_promotion_readback.v1" -or
        $feedReadback.ready -ne $true -or
        $feedReadback.release_version -ne "2.2.2" -or
        $feedReadback.feed_published_last -ne $true -or
        $feedReadback.feed_readback.cache_bypassed -ne $true
    ) {
        throw "feed-last promotion did not produce an immutable no-cache readback"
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
