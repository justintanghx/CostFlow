param(
  [ValidateSet("db", "ui", "sync", "io")]
  [string]$Layer,
  [switch]$CollectOnly
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$layers = @{
  db = @{
    Label = "DB"
    MarkerExpression = "db and not slow"
    Targets = @(
      "tests/test_db.py",
      "tests/test_change_log_dao.py",
      "tests/test_ai_cost_analysis_dao.py"
    )
  }
  ui = @{
    Label = "UI smoke"
    MarkerExpression = "ui and not slow"
    Targets = @(
      "tests/test_ai_quota_dialog.py",
      "tests/test_budget_cost_code_dropdown.py",
      "tests/test_check_list_widget.py"
    )
  }
  sync = @{
    Label = "Sync"
    MarkerExpression = "sync"
    Targets = @(
      "tests/test_audit_sync.py",
      "tests/test_sync_engine.py",
      "tests/test_sync_entity_flow.py"
    )
  }
  io = @{
    Label = "IO/E2E"
    MarkerExpression = "io or slow"
    Targets = @(
      "tests/test_loader.py",
      "tests/test_velopack_bridge.py",
      "tests/test_update_apply_e2e_sandbox.py"
    )
  }
}

$config = $layers[$Layer]
$targets = @($config.Targets)
$missingTargets = @($targets | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) })
if ($missingTargets) {
  Write-Error ("Missing retained targets: {0}" -f ($missingTargets -join ", "))
  exit 1
}
if (-not $targets) {
  Write-Error ("No targets resolved for layer '{0}'." -f $Layer)
  exit 1
}

Write-Host ("==> [{0}] marker {1}" -f $config.Label, $config.MarkerExpression) -ForegroundColor Cyan
Write-Host "Targets:" -ForegroundColor Cyan
foreach ($target in $targets) {
  Write-Host ("  {0}" -f $target)
}

if ($CollectOnly) {
  python -m pytest --collect-only -q -m $config.MarkerExpression $targets
  exit $LASTEXITCODE
}

$pytestReport = Join-Path ([System.IO.Path]::GetTempPath()) (
  "costflow-layer-{0}-{1}.xml" -f $Layer, [guid]::NewGuid().ToString("N")
)

try {
  python -m pytest -q -m $config.MarkerExpression --durations=10 --durations-min=0.05 --junit-xml=$pytestReport $targets
  $pytestExit = $LASTEXITCODE
  python scripts/ci_check_pytest.py $pytestReport
  if ($LASTEXITCODE -ne 0) {
    Write-Host ("{0} layer FAILED" -f $config.Label) -ForegroundColor Red
    exit 1
  }
  if ($pytestExit -ne 0) {
    Write-Host (
      "pytest process FAILED with exit {0} despite the {1} JUnit result" -f
      $pytestExit,
      $config.Label
    ) -ForegroundColor Red
    exit 1
  }
}
finally {
  Remove-Item -LiteralPath $pytestReport -ErrorAction SilentlyContinue
}

Write-Host ("{0} layer checks passed." -f $config.Label) -ForegroundColor Green
