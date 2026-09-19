# Fast local feedback gate for CostFlow test infrastructure V1.
#
# This is intentionally narrower than scripts/check.ps1. It does not replace
# the full gate and does not run docs checks.

param(
  [ValidateSet(2, 4, 8)]
  [int]$Workers = 2,
  [string[]]$TestFiles = @(),
  [string[]]$SourceFiles = @(),
  [string]$EvidenceDirectory = ""
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$fastTestFiles = @(
  "tests/test_about_content.py",
  "tests/test_amount_classifier.py",
  "tests/test_area_value.py",
  "tests/test_budget_crossfence_subtotal.py",
  "tests/test_cost_code_utils.py",
  "tests/test_filter_terms.py",
  "tests/test_formula_engine.py",
  "tests/test_text_utils.py",
  "tests/test_time_format.py",
  "tests/test_to_float_currency.py"
)

function Resolve-CheckFile([string]$Name) {
  $root = (Get-Location).Path.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
  $resolved = [System.IO.Path]::GetFullPath((Join-Path $root $Name))
  if (-not $resolved.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase) -or
      -not $resolved.EndsWith('.py', [System.StringComparison]::OrdinalIgnoreCase) -or
      -not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
    throw "Check target must be an existing Python file inside the repository: $Name"
  }
  return $resolved
}

$focused = $TestFiles.Count -gt 0
if ($focused) { $fastTestFiles = @($TestFiles | Select-Object -Unique) }
$fastTestFiles = @($fastTestFiles | ForEach-Object { Resolve-CheckFile $_ })
$changedFiles = @(git -c core.quotepath=false diff --name-only --diff-filter=ACMR HEAD -- '*.py')
if ($LASTEXITCODE -ne 0) { throw "Unable to inspect changed Python files" }
$untrackedFiles = @(git -c core.quotepath=false ls-files --others --exclude-standard -- costflow business_api scripts tests)
if ($LASTEXITCODE -ne 0) { throw "Unable to inspect new Python files" }
$sourceTargets = @(@($SourceFiles) + @($changedFiles) + @($untrackedFiles | Where-Object { $_.EndsWith('.py') }) |
  Select-Object -Unique | ForEach-Object { Resolve-CheckFile $_ })
$checkFiles = @(@($fastTestFiles) + @($sourceTargets) | Select-Object -Unique)
if (-not $EvidenceDirectory) {
  $EvidenceDirectory = Join-Path '.codex/check-fast' ([guid]::NewGuid().ToString('N'))
}
if (Test-Path -LiteralPath $EvidenceDirectory) { throw "Evidence directory must be new" }
$evidence = New-Item -ItemType Directory -Path $EvidenceDirectory
$totalClock = [System.Diagnostics.Stopwatch]::StartNew()
$stageClock = [System.Diagnostics.Stopwatch]::StartNew()
Write-Host "==> [1/3] compile selected tests and changed source" -ForegroundColor Cyan
python -m compileall -q @checkFiles
if ($LASTEXITCODE -ne 0) { Write-Host "compileall FAILED" -ForegroundColor Red; exit 1 }
Write-Host ("Compile wall seconds: {0:N3}" -f $stageClock.Elapsed.TotalSeconds)

Write-Host "==> [2/3] pytest selected checks" -ForegroundColor Cyan
# Explicit modules run serially in separate processes: Qt/TLS modules never
# inherit another module's application, event-loop or TLS teardown state.
# Only the retained, known pure-unit default set uses xdist.
$groups = [System.Collections.Generic.List[object]]::new()
if ($focused) {
  foreach ($file in $fastTestFiles) { $groups.Add(@($file)) }
} else {
  $groups.Add(@($fastTestFiles))
}
$index = 0
foreach ($group in $groups) {
  $index++
  $pytestReport = Join-Path $evidence.FullName ("pytest-{0}.xml" -f $index)
  $pytestArgs = @('-m', 'pytest', '-q', '--durations=10', '--durations-min=0.05', "--junit-xml=$pytestReport")
  if (-not $focused) { $pytestArgs += @('-n', "$Workers", '-m', 'unit and not slow') }
  $pytestArgs += @($group)
  $stageClock.Restart()
  & python @pytestArgs
  $pytestExit = $LASTEXITCODE
  Write-Host ("Pytest process {0} wall seconds: {1:N3}; JUnit: {2}" -f $index, $stageClock.Elapsed.TotalSeconds, $pytestReport)
  python scripts/ci_check_pytest.py $pytestReport
  if ($LASTEXITCODE -ne 0) { Write-Host "pytest fast lane FAILED" -ForegroundColor Red; exit 1 }
  if ($pytestExit -ne 0) {
    Write-Host "pytest process FAILED with exit $pytestExit despite the JUnit result" -ForegroundColor Red
    exit 1
  }
  [xml]$report = Get-Content -LiteralPath $pytestReport -Raw
  $suites = @($report.SelectNodes('//testsuite'))
  $testCount = ($suites | ForEach-Object { [int]$_.tests } | Measure-Object -Sum).Sum
  $skipCount = ($suites | ForEach-Object { [int]$_.skipped } | Measure-Object -Sum).Sum
  if ($testCount -le $skipCount) {
    Write-Host "pytest selection executed no non-skipped tests" -ForegroundColor Red
    exit 1
  }
}

Write-Host "==> [3/3] ruff on selected tests and changed source" -ForegroundColor Cyan
$stageClock.Restart()
python -m ruff check @checkFiles
if ($LASTEXITCODE -ne 0) { Write-Host "ruff check FAILED" -ForegroundColor Red; exit 1 }
python -m ruff format --check @fastTestFiles
if ($LASTEXITCODE -ne 0) { Write-Host "ruff format check FAILED" -ForegroundColor Red; exit 1 }

Write-Host ("Lint wall seconds: {0:N3}; total wall seconds: {1:N3}" -f $stageClock.Elapsed.TotalSeconds, $totalClock.Elapsed.TotalSeconds)
Write-Host "Focused checks passed; this does not replace scripts/check.ps1." -ForegroundColor Green
