param(
  [string[]]$Paths = @(),
  [int]$TopFiles = 10,
  [int]$TopCases = 20,
  [double]$MinCaseSeconds = 0.05,
  [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$defaultTargets = @(
  "tests/test_mainwindow_smoke.py",
  "tests/test_update_apply_e2e_sandbox.py",
  "tests/test_login_gate.py",
  "tests/test_sync_engine.py",
  "tests/test_contract_ledger.py"
) | Where-Object { Test-Path $_ }

$rawTargets = @($Paths | Where-Object { $_ })
$targets = New-Object System.Collections.Generic.List[string]
foreach ($entry in $rawTargets) {
  foreach ($piece in @($entry -split ",")) {
    $trimmed = $piece.Trim()
    if ($trimmed) {
      $targets.Add($trimmed) | Out-Null
    }
  }
}
if (-not $targets) {
  $targets = $defaultTargets
}

if (-not $targets) {
  Write-Error "No profiling targets resolved. Pass -Paths with one or more test files."
  exit 1
}

$fileRows = New-Object System.Collections.Generic.List[object]
$caseRows = New-Object System.Collections.Generic.List[object]

foreach ($target in $targets) {
  if (-not (Test-Path $target)) {
    Write-Error ("Target not found: {0}" -f $target)
    exit 1
  }

  $pytestReport = Join-Path ([System.IO.Path]::GetTempPath()) (
    "costflow-profile-{0}.xml" -f [guid]::NewGuid().ToString("N")
  )

  Write-Host ("==> Profiling {0}" -f $target) -ForegroundColor Cyan
  $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
  try {
    $output = & python -m pytest -q --durations=0 --durations-min=$MinCaseSeconds --junit-xml=$pytestReport $target 2>&1
    $pytestExit = $LASTEXITCODE
  }
  finally {
    $stopwatch.Stop()
  }

  $tests = 0
  $failures = 0
  $errors = 0
  $skipped = 0
  $caseCount = 0
  $sumCaseSeconds = 0.0
  $slowestCaseSeconds = 0.0

  if (Test-Path -LiteralPath $pytestReport) {
    [xml]$reportXml = Get-Content -LiteralPath $pytestReport
    $suiteNodes = @()
    if ($reportXml.testsuite) {
      $suiteNodes = @($reportXml.testsuite)
    } elseif ($reportXml.testsuites -and $reportXml.testsuites.testsuite) {
      $suiteNodes = @($reportXml.testsuites.testsuite)
    }

    foreach ($suite in $suiteNodes) {
      $tests += [int]($(if ($null -ne $suite.tests) { $suite.tests } else { 0 }))
      $failures += [int]($(if ($null -ne $suite.failures) { $suite.failures } else { 0 }))
      $errors += [int]($(if ($null -ne $suite.errors) { $suite.errors } else { 0 }))
      $skipped += [int]($(if ($null -ne $suite.skipped) { $suite.skipped } else { 0 }))
      foreach ($case in @($suite.testcase)) {
        $seconds = 0.0
        if ($case.time) {
          $seconds = [double]$case.time
        }
        $status = "passed"
        if ($case.failure) {
          $status = "failed"
        } elseif ($case.error) {
          $status = "error"
        } elseif ($case.skipped) {
          $status = "skipped"
        }
        $node = if ($case.classname) {
          "{0}::{1}" -f $case.classname, $case.name
        } else {
          [string]$case.name
        }
        $caseRows.Add([pscustomobject]@{
          Target = $target
          Node = $node
          Seconds = [math]::Round($seconds, 3)
          Status = $status
        }) | Out-Null
        $caseCount += 1
        $sumCaseSeconds += $seconds
        if ($seconds -gt $slowestCaseSeconds) {
          $slowestCaseSeconds = $seconds
        }
      }
    }
  }

  $fileRows.Add([pscustomobject]@{
    Target = $target
    Tests = $tests
    Failures = $failures
    Errors = $errors
    Skipped = $skipped
    ExitCode = $pytestExit
    WallSeconds = [math]::Round($stopwatch.Elapsed.TotalSeconds, 2)
    SumCaseSeconds = [math]::Round($sumCaseSeconds, 2)
    SlowestCaseSeconds = [math]::Round($slowestCaseSeconds, 3)
    CaseCount = $caseCount
  }) | Out-Null

  if ($output) {
    $tail = @($output | Select-Object -Last 6)
    foreach ($line in $tail) {
      Write-Host $line
    }
  }

  Remove-Item -LiteralPath $pytestReport -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host ("Top {0} profiled files by wall time" -f $TopFiles) -ForegroundColor Cyan
$fileRows |
  Sort-Object -Property @{Expression = "WallSeconds"; Descending = $true}, Target |
  Select-Object -First $TopFiles Target, WallSeconds, Tests, Failures, Errors, ExitCode, SlowestCaseSeconds |
  Format-Table -AutoSize

Write-Host ""
Write-Host ("Top {0} profiled test cases by time" -f $TopCases) -ForegroundColor Cyan
$caseRows |
  Sort-Object -Property @{Expression = "Seconds"; Descending = $true}, Node |
  Select-Object -First $TopCases Target, Seconds, Status, Node |
  Format-Table -Wrap -AutoSize

if ($OutDir) {
  New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
  $fileRows | Export-Csv -NoTypeInformation -Encoding utf8 -Path (Join-Path $OutDir "profile-files.csv")
  $caseRows | Export-Csv -NoTypeInformation -Encoding utf8 -Path (Join-Path $OutDir "profile-cases.csv")
  Write-Host ("Wrote profile outputs to {0}" -f $OutDir) -ForegroundColor Green
}
