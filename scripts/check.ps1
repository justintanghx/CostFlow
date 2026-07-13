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

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "==> [1/5] compileall" -ForegroundColor Cyan
python -m compileall -q costflow tests CostFlow.py
if ($LASTEXITCODE -ne 0) { Write-Host "compileall FAILED" -ForegroundColor Red; exit 1 }

Write-Host "==> [2/5] pytest" -ForegroundColor Cyan
$pytestReport = "report.xml"
Remove-Item $pytestReport -ErrorAction SilentlyContinue
python -m pytest -n 8 --dist loadfile -q --junit-xml=$pytestReport
$pytestExit = $LASTEXITCODE
python scripts/ci_check_pytest.py $pytestReport
if ($LASTEXITCODE -ne 0) { Write-Host "pytest FAILED" -ForegroundColor Red; exit 1 }
if ($pytestExit -ne 0) {
  Write-Host "pytest process exited $pytestExit after all tests passed; continuing" -ForegroundColor Yellow
}

Write-Host "==> [3/5] ruff (enforced on tests/)" -ForegroundColor Cyan
python -m ruff check tests
if ($LASTEXITCODE -ne 0) { Write-Host "ruff check FAILED" -ForegroundColor Red; exit 1 }
python -m ruff format --check tests
if ($LASTEXITCODE -ne 0) { Write-Host "ruff format check FAILED" -ForegroundColor Red; exit 1 }

Write-Host "==> [4/5] verify auto-generated docs (gen_docs --check)" -ForegroundColor Cyan
python scripts/gen_docs.py --check
if ($LASTEXITCODE -ne 0) {
  Write-Host "gen_docs --check FAILED (run: python scripts/gen_docs.py)" -ForegroundColor Red
  exit 1
}

Write-Host "==> [5/5] ruff (advisory: repo-wide lint debt)" -ForegroundColor Cyan
python -m ruff check . --statistics
# Advisory only: legacy debt does not fail the gate yet.

Write-Host "All gating checks passed." -ForegroundColor Green
