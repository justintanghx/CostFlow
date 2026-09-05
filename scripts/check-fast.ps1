# Fast local feedback gate for CostFlow test infrastructure V1.
#
# This is intentionally narrower than scripts/check.ps1. It does not replace
# the full gate and does not run docs checks.

param(
  [ValidateSet(2, 4, 8)]
  [int]$Workers = 2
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
  "tests/test_to_float_currency.py",
  "tests/test_worker_roster_import.py",
  "tests/test_worker_trade_codes.py"
)

Write-Host "==> [1/3] compileall" -ForegroundColor Cyan
python -m compileall -q costflow tests CostFlow.py
if ($LASTEXITCODE -ne 0) { Write-Host "compileall FAILED" -ForegroundColor Red; exit 1 }

Write-Host "==> [2/3] pytest fast lane: unit and not slow" -ForegroundColor Cyan
$pytestReport = Join-Path ([System.IO.Path]::GetTempPath()) (
  "costflow-report-fast-{0}.xml" -f [guid]::NewGuid().ToString("N")
)
try {
  python -m pytest -q -n $Workers -m "unit and not slow" --durations=10 --durations-min=0.05 --junit-xml=$pytestReport $fastTestFiles
  $pytestExit = $LASTEXITCODE
  python scripts/ci_check_pytest.py $pytestReport
  if ($LASTEXITCODE -ne 0) { Write-Host "pytest fast lane FAILED" -ForegroundColor Red; exit 1 }
  if ($pytestExit -ne 0) {
    Write-Host "pytest process FAILED with exit $pytestExit despite the JUnit result" -ForegroundColor Red
    exit 1
  }
}
finally {
  Remove-Item -LiteralPath $pytestReport -ErrorAction SilentlyContinue
}

Write-Host "==> [3/3] ruff on fast test files" -ForegroundColor Cyan
python -m ruff check $fastTestFiles
if ($LASTEXITCODE -ne 0) { Write-Host "ruff check FAILED" -ForegroundColor Red; exit 1 }
python -m ruff format --check $fastTestFiles
if ($LASTEXITCODE -ne 0) { Write-Host "ruff format check FAILED" -ForegroundColor Red; exit 1 }

Write-Host "Fast gating checks passed." -ForegroundColor Green
