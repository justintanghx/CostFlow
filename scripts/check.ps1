# One-button local quality gate for CostFlow.
#
# Usage (from anywhere):  powershell -File scripts/check.ps1
#
# Gating steps (must all pass):
#   1. byte-compile the package, tests, and entry point
#   2. run the full test suite (pure-logic + headless GUI smoke tests)
#   3. lint + format-check the freshly maintained code under tests/
#   4. verify docs/DEVELOPMENT.md §8 and docs/SYMBOLS.md match costflow/ (gen_docs --check)
#
# Advisory (non-gating):
#   5. report the remaining repo-wide lint debt so it can be cleaned up
#      module-by-module as the refactor progresses.

[CmdletBinding()]
param(
  [string]$EvidenceDir = "",
  [switch]$FormalReceipt,
  [string]$SourceArchivePath = "",
  [string]$CanonicalSnapshotPath = "",
  [string]$MigrationLedgerPath = "",
  [string]$FixtureManifestPath = "",
  [string]$RuntimeManifestPath = "",
  [string]$OracleProfilePath = "",
  [string]$BusinessScenarioPath = "",
  [string]$BusinessGatePath = ""
)

$ErrorActionPreference = "Stop"
$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
Set-Location $repoRoot

function Resolve-ConfiguredValue(
  [string]$ExplicitValue,
  [string]$EnvironmentName
) {
  if ($ExplicitValue) {
    return $ExplicitValue
  }
  return [Environment]::GetEnvironmentVariable($EnvironmentName, "Process")
}

$EvidenceDir = Resolve-ConfiguredValue $EvidenceDir "COSTFLOW_QUALITY_EVIDENCE_DIR"
$SourceArchivePath = Resolve-ConfiguredValue (
  $SourceArchivePath
) "COSTFLOW_QUALITY_SOURCE_ARCHIVE"
$CanonicalSnapshotPath = Resolve-ConfiguredValue (
  $CanonicalSnapshotPath
) "COSTFLOW_QUALITY_CANONICAL_SNAPSHOT"
$MigrationLedgerPath = Resolve-ConfiguredValue (
  $MigrationLedgerPath
) "COSTFLOW_QUALITY_MIGRATION_LEDGER"
$FixtureManifestPath = Resolve-ConfiguredValue (
  $FixtureManifestPath
) "COSTFLOW_QUALITY_FIXTURE_MANIFEST"
$RuntimeManifestPath = Resolve-ConfiguredValue (
  $RuntimeManifestPath
) "COSTFLOW_QUALITY_RUNTIME_MANIFEST"
$OracleProfilePath = Resolve-ConfiguredValue (
  $OracleProfilePath
) "COSTFLOW_QUALITY_ORACLE_PROFILE"
$BusinessScenarioPath = Resolve-ConfiguredValue (
  $BusinessScenarioPath
) "COSTFLOW_QUALITY_BUSINESS_SCENARIO"
$BusinessGatePath = Resolve-ConfiguredValue (
  $BusinessGatePath
) "COSTFLOW_QUALITY_BUSINESS_GATE"

$formalInputPaths = [ordered]@{
  SourceArchive = $SourceArchivePath
  CanonicalSnapshot = $CanonicalSnapshotPath
  MigrationLedger = $MigrationLedgerPath
  FixtureManifest = $FixtureManifestPath
  RuntimeManifest = $RuntimeManifestPath
  OracleProfile = $OracleProfilePath
  BusinessScenario = $BusinessScenarioPath
  BusinessGate = $BusinessGatePath
}
$configuredFormalInputs = @(
  $formalInputPaths.Values | Where-Object { [bool]$_ }
).Count
$formalMode = $false
if ($FormalReceipt -or $configuredFormalInputs -eq $formalInputPaths.Count) {
  $formalMode = $true
}
if (
  $configuredFormalInputs -gt 0 -and
  $configuredFormalInputs -lt $formalInputPaths.Count
) {
  throw (
    "partial formal quality binding configuration: provide all " +
    "COSTFLOW_QUALITY_* binding paths or none"
  )
}
if ($formalMode -and $configuredFormalInputs -ne $formalInputPaths.Count) {
  throw "formal quality receipt requires the complete binding configuration"
}

if (-not $EvidenceDir) {
  $EvidenceDir = Join-Path (
    [System.IO.Path]::GetTempPath()
  ) ("CostFlow-quality-" + [guid]::NewGuid().ToString("N"))
}
$evidenceRoot = [System.IO.Path]::GetFullPath($EvidenceDir)
$repoPrefix = $repoRoot.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
if (
  $evidenceRoot.Equals($repoRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
  $evidenceRoot.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)
) {
  throw "quality evidence directory must be outside the repository: $evidenceRoot"
}
if (Test-Path -LiteralPath $evidenceRoot) {
  throw "quality evidence directory must be new: $evidenceRoot"
}
New-Item -ItemType Directory -Path $evidenceRoot | Out-Null

function File-Sha256([string]$Path) {
  $stream = [System.IO.File]::OpenRead($Path)
  try {
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try {
      $digest = $hasher.ComputeHash($stream)
    }
    finally {
      $hasher.Dispose()
    }
  }
  finally {
    $stream.Dispose()
  }
  return [System.BitConverter]::ToString($digest).Replace("-", "").ToLower()
}

function Bound-File([string]$Path) {
  $resolved = [System.IO.Path]::GetFullPath($Path)
  $item = Get-Item -LiteralPath $resolved
  return [ordered]@{
    path = $resolved
    bytes = [int64]$item.Length
    sha256 = File-Sha256 $resolved
  }
}

function Observed-File([string]$Path) {
  $resolved = [System.IO.Path]::GetFullPath($Path)
  if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
    return [ordered]@{
      path = $resolved
      exists = $false
      bytes = 0
      sha256 = $null
    }
  }
  $item = Get-Item -LiteralPath $resolved
  return [ordered]@{
    path = $resolved
    exists = $true
    bytes = [int64]$item.Length
    sha256 = File-Sha256 $resolved
  }
}

$commandReceipts = [System.Collections.Generic.List[object]]::new()
function Record-Command(
  [string]$Command,
  [string[]]$Arguments,
  [int]$ExitCode,
  [bool]$Advisory = $false
) {
  $commandReceipts.Add([ordered]@{
    command = $Command
    arguments = @($Arguments)
    exit_code = $ExitCode
    advisory = $Advisory
  })
}

$sectionResults = [System.Collections.Generic.List[object]]::new()
function Record-Section(
  [string]$Name,
  [System.Collections.IDictionary]$ExitCodes,
  [bool]$Gating = $true
) {
  $passed = $true
  foreach ($code in $ExitCodes.Values) {
    if ([int]$code -ne 0) {
      $passed = $false
    }
  }
  $sectionResults.Add([ordered]@{
    name = $Name
    gating = $Gating
    passed = $passed
    exit_codes = $ExitCodes
  })
}

$binding = $null
$inputs = $null
$formalBusiness = $null
$businessBindingPreflight = $null
if ($formalMode) {
  foreach ($entry in $formalInputPaths.GetEnumerator()) {
    if (-not $entry.Value -or -not (Test-Path -LiteralPath $entry.Value -PathType Leaf)) {
      throw "formal quality receipt input is missing: $($entry.Key)"
    }
  }
  $trackedDirty = git status --porcelain --untracked-files=all
  if ($LASTEXITCODE -ne 0 -or $trackedDirty) {
    throw "formal quality receipt requires one clean exact-H checkout"
  }
  $commit = (git rev-parse HEAD).Trim().ToLower()
  $tree = (git rev-parse 'HEAD^{tree}').Trim().ToLower()
  if ($LASTEXITCODE -ne 0) {
    throw "formal quality receipt cannot resolve HEAD/tree"
  }
  $versionSource = Get-Content -LiteralPath (Join-Path $repoRoot "costflow\__init__.py") -Raw
  $versionMatch = [regex]::Match($versionSource, '__version__\s*=\s*"([^"]+)"')
  if (-not $versionMatch.Success) {
    throw "formal quality receipt cannot resolve release version"
  }
  $inputs = [ordered]@{
    source_archive = Bound-File $SourceArchivePath
    canonical_snapshot = Bound-File $CanonicalSnapshotPath
    migration_ledger = Bound-File $MigrationLedgerPath
    fixture_manifest = Bound-File $FixtureManifestPath
    runtime_manifest = Bound-File $RuntimeManifestPath
    oracle_profile = Bound-File $OracleProfilePath
    business_scenario = Bound-File $BusinessScenarioPath
    business_gate = Bound-File $BusinessGatePath
  }
  if (
    $inputs.source_archive.path.Equals($repoRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
    $inputs.source_archive.path.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)
  ) {
    throw "formal quality receipt source archive must be outside the repository"
  }
  $businessBindingPreflight = Join-Path $evidenceRoot "business-binding-preflight.json"
  $businessBindingScript = Join-Path $evidenceRoot "business-binding-preflight.py"
  $businessBindingCode = @'
import json
import sys
from pathlib import Path

from business_api.performance_evidence_binding import load_business_performance_binding

payload = load_business_performance_binding(Path(sys.argv[1]), Path(sys.argv[2]))
Path(sys.argv[3]).write_text(
    json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    encoding="utf-8",
)
'@
  $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllText(
    $businessBindingScript,
    $businessBindingCode,
    $utf8NoBom
  )
  python $businessBindingScript $BusinessScenarioPath $BusinessGatePath $businessBindingPreflight
  $businessPreflightExit = $LASTEXITCODE
  Record-Command "python" @(
    [System.IO.Path]::GetFullPath($businessBindingScript),
    [System.IO.Path]::GetFullPath($BusinessScenarioPath),
    [System.IO.Path]::GetFullPath($BusinessGatePath),
    [System.IO.Path]::GetFullPath($businessBindingPreflight)
  ) $businessPreflightExit
  if ($businessPreflightExit -ne 0 -or -not (Test-Path -LiteralPath $businessBindingPreflight -PathType Leaf)) {
    throw "formal quality receipt BUSINESS scenario/Gate preflight failed"
  }
  Record-Section "binding_preflight" ([ordered]@{
    business_scenario_gate = $businessPreflightExit
  })
  $formalBusiness = Get-Content -LiteralPath $businessBindingPreflight -Raw | ConvertFrom-Json
  $identity = $formalBusiness.binding
  if ($null -eq $identity) {
    throw "formal quality receipt BUSINESS preflight has no release identity"
  }
  $binding = [ordered]@{
    release_version = [string]$identity.release_version
    commit = ([string]$identity.commit).ToLower()
    tree = ([string]$identity.tree).ToLower()
    source_archive_path = [System.IO.Path]::GetFullPath([string]$identity.source_archive_path)
    source_archive_sha256 = ([string]$identity.source_archive_sha256).ToLower()
    migration_ledger_hash = ([string]$identity.migration_ledger_hash).ToLower()
    canonical_snapshot_sha256 = ([string]$identity.canonical_snapshot_sha256).ToLower()
    fixture_manifest_sha256 = ([string]$identity.fixture_manifest_sha256).ToLower()
    runtime_manifest_sha256 = ([string]$identity.runtime_manifest_sha256).ToLower()
    oracle_profile_hash = ([string]$identity.oracle_profile_hash).ToLower()
    database_fingerprint = ([string]$identity.database_fingerprint).ToLower()
  }
  $expectedBinding = [ordered]@{
    release_version = $versionMatch.Groups[1].Value
    commit = $commit
    tree = $tree
    source_archive_path = $inputs.source_archive.path
    source_archive_sha256 = $inputs.source_archive.sha256
    migration_ledger_hash = $inputs.migration_ledger.sha256
    canonical_snapshot_sha256 = $inputs.canonical_snapshot.sha256
    fixture_manifest_sha256 = $inputs.fixture_manifest.sha256
    runtime_manifest_sha256 = $inputs.runtime_manifest.sha256
    oracle_profile_hash = $inputs.oracle_profile.sha256
    database_fingerprint = $binding.database_fingerprint
  }
  foreach ($field in $expectedBinding.Keys) {
    if ($binding[$field] -ne $expectedBinding[$field]) {
      throw "formal quality receipt release binding mismatch: $field"
    }
  }
  if ($binding.database_fingerprint -notmatch '^[0-9a-f]{64}$') {
    throw "formal quality receipt database_fingerprint is invalid"
  }
}

$transcriptPath = Join-Path $evidenceRoot "quality-gate.stdout.txt"
Start-Transcript -LiteralPath $transcriptPath -Force | Out-Null

Write-Host "==> [1/5] compileall" -ForegroundColor Cyan
python -m compileall -q business_api costflow scripts tests CostFlow.py
$compileExit = $LASTEXITCODE
Record-Command "python" @(
  "-m", "compileall", "-q",
  "business_api", "costflow", "scripts", "tests", "CostFlow.py"
) $compileExit
Record-Section "compile" ([ordered]@{ compileall = $compileExit })
if ($compileExit -ne 0) {
  Write-Host "compileall FAILED; continuing remaining gate sections" -ForegroundColor Red
}

Write-Host "==> [2/5] pytest" -ForegroundColor Cyan
$pytestEvidenceRoot = Join-Path $evidenceRoot "pytest-lanes"
$pytestLaneReceipt = Join-Path $pytestEvidenceRoot "phase7s-pytest-lanes.json"
python scripts/phase7s_pytest_lanes.py --lane all --evidence-dir $pytestEvidenceRoot
$pytestExit = $LASTEXITCODE
Record-Command "python" @(
  "scripts/phase7s_pytest_lanes.py", "--lane", "all",
  "--evidence-dir", $pytestEvidenceRoot
) $pytestExit
$pytestLanePayload = $null
$pytestReportExit = 0
try {
  if (-not (Test-Path -LiteralPath $pytestLaneReceipt -PathType Leaf)) {
    throw "Phase 7S pytest lane receipt is missing"
  }
  $pytestLanePayload = Get-Content -LiteralPath $pytestLaneReceipt -Raw | ConvertFrom-Json
  if (
    $pytestLanePayload.schema -ne "costflow.phase7s.pytest_lanes.v1" -or
    $null -eq $pytestLanePayload.P -or
    $null -eq $pytestLanePayload.T
  ) {
    throw "Phase 7S pytest lane receipt identity binding is invalid"
  }
}
catch {
  $pytestReportExit = 1
  Write-Host $_.Exception.Message -ForegroundColor Red
}
Record-Command "internal" @("validate Phase 7S pytest lane receipt") $pytestReportExit
Record-Section "pytest" ([ordered]@{
  lanes = $pytestExit
  receipt_validation = $pytestReportExit
})
if ($pytestReportExit -ne 0) {
  Write-Host "pytest lane receipt validation FAILED; continuing remaining gate sections" -ForegroundColor Red
}
if ($pytestExit -ne 0) {
  Write-Host "pytest lanes exited $pytestExit" -ForegroundColor Red
}

Write-Host "==> [3/5] ruff (enforced on tests/)" -ForegroundColor Cyan
python -m ruff check tests
$ruffCheckExit = $LASTEXITCODE
Record-Command "python" @("-m", "ruff", "check", "tests") $ruffCheckExit
if ($ruffCheckExit -ne 0) {
  Write-Host "ruff check FAILED; continuing remaining gate sections" -ForegroundColor Red
}
python -m ruff format --check tests
$ruffFormatExit = $LASTEXITCODE
Record-Command "python" @("-m", "ruff", "format", "--check", "tests") $ruffFormatExit
Record-Section "ruff" ([ordered]@{
  check = $ruffCheckExit
  format_check = $ruffFormatExit
})
if ($ruffFormatExit -ne 0) {
  Write-Host "ruff format check FAILED; continuing remaining gate sections" -ForegroundColor Red
}

Write-Host "==> [4/5] verify auto-generated docs (gen_docs --check)" -ForegroundColor Cyan
python scripts/gen_docs.py --check
$docsExit = $LASTEXITCODE
Record-Command "python" @("scripts/gen_docs.py", "--check") $docsExit
Record-Section "generated_docs" ([ordered]@{ gen_docs_check = $docsExit })
if ($docsExit -ne 0) {
  Write-Host "gen_docs --check FAILED (run: python scripts/gen_docs.py)" -ForegroundColor Red
}

Write-Host "==> [5/5] ruff (advisory: repo-wide lint debt)" -ForegroundColor Cyan
python -m ruff check . --statistics
$ruffAdvisoryExit = $LASTEXITCODE
Record-Command "python" @("-m", "ruff", "check", ".", "--statistics") $ruffAdvisoryExit $true
Record-Section "advisory_lint" ([ordered]@{
  ruff_statistics = $ruffAdvisoryExit
}) $false
# Advisory only: legacy debt does not fail the gate yet.

$worktreeClean = $false
$bindingFinalExit = 0
$bindingFinalErrors = [System.Collections.Generic.List[string]]::new()
$finalTrackedDirty = @(git status --porcelain --untracked-files=all)
$statusExit = $LASTEXITCODE
$worktreeClean = ($statusExit -eq 0 -and $finalTrackedDirty.Count -eq 0)
if ($formalMode) {
  try {
    $finalCommit = (git rev-parse HEAD).Trim().ToLower()
    $commitExit = $LASTEXITCODE
    $finalTree = (git rev-parse 'HEAD^{tree}').Trim().ToLower()
    $treeExit = $LASTEXITCODE
    if ($commitExit -ne 0 -or $treeExit -ne 0) {
      $bindingFinalErrors.Add("cannot resolve final HEAD/tree")
    }
    elseif ($finalCommit -ne $binding.commit -or $finalTree -ne $binding.tree) {
      $bindingFinalErrors.Add("final HEAD/tree differs from formal binding")
    }
    if (-not $worktreeClean) {
      $bindingFinalErrors.Add("formal quality gate left a dirty worktree")
    }
    foreach ($name in $inputs.Keys) {
      $observedInput = Bound-File $inputs[$name].path
      if (
        $observedInput.bytes -ne $inputs[$name].bytes -or
        $observedInput.sha256 -ne $inputs[$name].sha256
      ) {
        $bindingFinalErrors.Add("formal input changed during gate: $name")
      }
    }
  }
  catch {
    $bindingFinalErrors.Add($_.Exception.Message)
  }
  if ($bindingFinalErrors.Count -gt 0) {
    $bindingFinalExit = 1
    foreach ($message in $bindingFinalErrors) {
      Write-Host "formal binding check FAILED: $message" -ForegroundColor Red
    }
  }
  Record-Command "internal" @(
    "post-run formal identity, input hash, and clean-worktree validation"
  ) $bindingFinalExit
  Record-Section "binding_postflight" ([ordered]@{
    release_binding = $bindingFinalExit
  })
}

$gatingFailures = @(
  $sectionResults | Where-Object { $_.gating -and -not $_.passed }
)
$aggregateExit = if ($gatingFailures.Count -eq 0) { 0 } else { 1 }
if ($aggregateExit -eq 0) {
  Write-Host "All gating checks passed." -ForegroundColor Green
}
else {
  Write-Host "Quality gate FAILED after all sections completed." -ForegroundColor Red
}
Stop-Transcript | Out-Null

$receiptBindingPreflight = $null
$receiptHostValidation = $null
if ($formalMode) {
  $receiptBindingPreflight = Observed-File $businessBindingPreflight
  $receiptHostValidation = $formalBusiness.host_validation
}
$terminalStatus = if ($aggregateExit -ne 0) {
  "failed"
}
elseif ($formalMode) {
  "passed"
}
else {
  "passed_non_formal"
}
$receipt = [ordered]@{
  schema = "costflow.full_quality_gate.v1"
  formal = $formalMode
  ready = ($formalMode -and $aggregateExit -eq 0)
  terminal_status = $terminalStatus
  planned_command = "powershell -File scripts/check.ps1"
  process_command_line = [Environment]::CommandLine
  aggregate_exit_code = $aggregateExit
  binding = $binding
  inputs = $inputs
  business_host_validation = $receiptHostValidation
  business_binding_preflight = $receiptBindingPreflight
  worktree_clean = $worktreeClean
  commands = @($commandReceipts)
  sections = @($sectionResults)
  phase7s_identity = if ($null -ne $pytestLanePayload) {
    [ordered]@{
      canonical_plan = $pytestLanePayload.canonical_plan
      P = $pytestLanePayload.P
      T = $pytestLanePayload.T
    }
  } else { $null }
  pytest_lanes = Observed-File $pytestLaneReceipt
  junit = @(
    Observed-File (Join-Path $pytestEvidenceRoot "lane-a\pytest.junit.xml")
    Observed-File (Join-Path $pytestEvidenceRoot "lane-b\pytest.junit.xml")
    Observed-File (Join-Path $pytestEvidenceRoot "lane-c\pytest.junit.xml")
  )
  stdout = Observed-File $transcriptPath
}
$receiptPath = Join-Path $evidenceRoot "full-quality-gate.json"
$receiptJson = $receipt | ConvertTo-Json -Depth 8
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($receiptPath, $receiptJson, $utf8NoBom)
Write-Host "Quality receipt: $receiptPath" -ForegroundColor Green

exit $aggregateExit
