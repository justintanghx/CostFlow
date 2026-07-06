# Fast local quality gate for CostFlow.
#
# Usage (from anywhere): powershell -File scripts/check-fast.ps1
#
# Fast steps (must all pass):
#   1. byte-compile the package, tests, and entry point
#   2. run the first-pass unit-marked pytest subset
#   3. lint + format-check tests/
#   4. verify docs/DEVELOPMENT.md section 8 and docs/SYMBOLS.md match costflow/ (gen_docs --check)
#
# When pytest-xdist is installed, the unit subset runs with file-level parallelism.

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "==> [1/4] compileall" -ForegroundColor Cyan
python -m compileall -q costflow tests CostFlow.py
if ($LASTEXITCODE -ne 0) { Write-Host "compileall FAILED" -ForegroundColor Red; exit 1 }

$markerExpr = "unit and not slow"
$fastTestFiles = @(
  "tests/test_amount_classifier.py",
  "tests/test_feature_map.py",
  "tests/test_field_catalog.py",
  "tests/test_filter_terms.py",
  "tests/test_paths.py",
  "tests/test_paths_appdata.py",
  "tests/test_project_matcher.py",
  "tests/test_text_utils.py"
)
$pytestReport = "report-fast.xml"
Remove-Item $pytestReport -ErrorAction SilentlyContinue
$pytestArgs = @(
  "-m", "pytest",
  "-q",
  "-m", $markerExpr,
  "--maxfail=1",
  "--junit-xml=$pytestReport"
)
$pytestArgs += $fastTestFiles

python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('xdist') else 1)"
if ($LASTEXITCODE -eq 0) {
  Write-Host "==> [2/4] pytest ($markerExpr, xdist parallel)" -ForegroundColor Cyan
  $pytestArgs += @("-n", "auto", "--dist", "loadfile")
} else {
  Write-Host "==> [2/4] pytest ($markerExpr, serial fallback; pytest-xdist not installed)" -ForegroundColor Cyan
}

& python @pytestArgs
$pytestExit = $LASTEXITCODE
python scripts/ci_check_pytest.py $pytestReport
if ($LASTEXITCODE -ne 0) { Write-Host "pytest FAILED" -ForegroundColor Red; exit 1 }
if ($pytestExit -ne 0) {
  Write-Host "pytest process exited $pytestExit after all tests passed; continuing" -ForegroundColor Yellow
}

Write-Host "==> [3/4] ruff (tests/)" -ForegroundColor Cyan
python -m ruff check @fastTestFiles
if ($LASTEXITCODE -ne 0) { Write-Host "ruff check FAILED" -ForegroundColor Red; exit 1 }
python -m ruff format --check @fastTestFiles
if ($LASTEXITCODE -ne 0) { Write-Host "ruff format check FAILED" -ForegroundColor Red; exit 1 }

Write-Host "==> [4/4] verify auto-generated docs (gen_docs --check)" -ForegroundColor Cyan
python scripts/gen_docs.py --check
if ($LASTEXITCODE -ne 0) {
  Write-Host "gen_docs --check FAILED (run: python scripts/gen_docs.py)" -ForegroundColor Red
  exit 1
}

Write-Host "Fast gating checks passed." -ForegroundColor Green
