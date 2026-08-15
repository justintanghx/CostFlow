# One-button CostFlow product quality gate.
#
# Development: powershell -File scripts/check.ps1
# Release:     powershell -File scripts/check.ps1 -RequirePostgres

[CmdletBinding()]
param(
  [string]$EvidenceDir = "",
  [switch]$RequirePostgres
)

$ErrorActionPreference = "Stop"
$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
Set-Location $repoRoot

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

$requirePostgresFromEnv = [Environment]::GetEnvironmentVariable(
  "COSTFLOW_REQUIRE_POSTGRES", "Process"
)
if ($requirePostgresFromEnv -match '^(1|true|yes)$') {
  $RequirePostgres = $true
}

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

$commands = [System.Collections.Generic.List[object]]::new()
function Record-Command(
  [string]$Command,
  [string[]]$Arguments,
  [int]$ExitCode,
  [bool]$Advisory = $false
) {
  $commands.Add([ordered]@{
    command = $Command
    arguments = @($Arguments)
    exit_code = $ExitCode
    advisory = $Advisory
  })
}

$sections = [System.Collections.Generic.List[object]]::new()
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
  $sections.Add([ordered]@{
    name = $Name
    gating = $Gating
    passed = $passed
    exit_codes = $ExitCodes
  })
}

$transcriptPath = Join-Path $evidenceRoot "quality-gate.stdout.txt"
Start-Transcript -LiteralPath $transcriptPath -Force | Out-Null

Write-Host "==> [1/5] compileall" -ForegroundColor Cyan
$compileArgs = @(
  "-m", "compileall", "-q",
  "business_api", "costflow", "scripts", "tests", "CostFlow.py"
)
& python @compileArgs
$compileExit = $LASTEXITCODE
Record-Command "python" $compileArgs $compileExit
Record-Section "compile" ([ordered]@{ compileall = $compileExit })

Write-Host "==> [2/5] retained pytest lanes" -ForegroundColor Cyan
$pytestEvidenceRoot = Join-Path $evidenceRoot "pytest-lanes"
$pytestArgs = @(
  "scripts/phase7s_pytest_lanes.py",
  "--lane", "all",
  "--evidence-dir", $pytestEvidenceRoot
)
if ($RequirePostgres) {
  $pytestArgs += "--require-postgres"
}
& python @pytestArgs
$pytestExit = $LASTEXITCODE
Record-Command "python" $pytestArgs $pytestExit
Record-Section "pytest" ([ordered]@{ lanes = $pytestExit })

Write-Host "==> [3/5] ruff (maintained tests)" -ForegroundColor Cyan
python -m ruff check tests
$ruffCheckExit = $LASTEXITCODE
Record-Command "python" @("-m", "ruff", "check", "tests") $ruffCheckExit
Record-Section "ruff" ([ordered]@{ check = $ruffCheckExit })

Write-Host "==> retained formatting debt (advisory)" -ForegroundColor Cyan
python -m ruff format --check tests
$ruffFormatExit = $LASTEXITCODE
Record-Command "python" @("-m", "ruff", "format", "--check", "tests") $ruffFormatExit $true
Record-Section "advisory_format_debt" ([ordered]@{
  format_check = $ruffFormatExit
}) $false

Write-Host "==> [4/5] generated docs" -ForegroundColor Cyan
python scripts/gen_docs.py --check
$docsExit = $LASTEXITCODE
Record-Command "python" @("scripts/gen_docs.py", "--check") $docsExit
Record-Section "generated_docs" ([ordered]@{ gen_docs_check = $docsExit })

Write-Host "==> [5/5] repo-wide Ruff debt (advisory)" -ForegroundColor Cyan
python -m ruff check . --statistics
$ruffAdvisoryExit = $LASTEXITCODE
Record-Command "python" @("-m", "ruff", "check", ".", "--statistics") $ruffAdvisoryExit $true
Record-Section "advisory_lint" ([ordered]@{
  ruff_statistics = $ruffAdvisoryExit
}) $false

$gatingFailures = @($sections | Where-Object { $_.gating -and -not $_.passed })
$aggregateExit = if ($gatingFailures.Count -eq 0) { 0 } else { 1 }
if ($aggregateExit -eq 0) {
  Write-Host "All gating checks passed." -ForegroundColor Green
}
else {
  Write-Host "Quality gate FAILED after all sections completed." -ForegroundColor Red
}
Stop-Transcript | Out-Null

$summaryPath = Join-Path $pytestEvidenceRoot "pytest-lanes.json"
$laneSummary = $null
if (Test-Path -LiteralPath $summaryPath -PathType Leaf) {
  $laneSummary = Get-Content -LiteralPath $summaryPath -Raw | ConvertFrom-Json
}
$trackedDirty = @(git status --porcelain --untracked-files=no)
$statusExit = $LASTEXITCODE
$sourceCommit = (git rev-parse HEAD).Trim().ToLower()
$sourceTree = (git rev-parse 'HEAD^{tree}').Trim().ToLower()
if ($LASTEXITCODE -ne 0) {
  throw "unable to resolve quality Gate source commit/tree"
}
$receipt = [ordered]@{
  schema = "costflow.quality_gate.v2"
  terminal_status = if ($aggregateExit -eq 0) { "passed" } else { "failed" }
  aggregate_exit_code = $aggregateExit
  postgres_required = [bool]$RequirePostgres
  postgres_binding_mode = if ($null -ne $laneSummary) {
    [string]$laneSummary.postgres_binding_mode
  } else { "unknown" }
  tracked_worktree_clean = ($statusExit -eq 0 -and $trackedDirty.Count -eq 0)
  source_commit = $sourceCommit
  source_tree = $sourceTree
  commands = @($commands)
  sections = @($sections)
  pytest_summary = Observed-File $summaryPath
  junit = @(
    Observed-File (Join-Path $pytestEvidenceRoot "lane-a\pytest.junit.xml")
    Observed-File (Join-Path $pytestEvidenceRoot "lane-b\pytest.junit.xml")
    Observed-File (Join-Path $pytestEvidenceRoot "lane-c\pytest.junit.xml")
  )
  stdout = Observed-File $transcriptPath
}
$receiptPath = Join-Path $evidenceRoot "quality-gate.json"
$receiptJson = $receipt | ConvertTo-Json -Depth 8
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($receiptPath, $receiptJson + "`n", $utf8NoBom)
Write-Host "Quality summary: $receiptPath" -ForegroundColor Green

exit $aggregateExit
