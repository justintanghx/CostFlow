# Install git pre-commit hooks for CostFlow (run once per clone).
#
# Usage:  powershell -File scripts/install-hooks.ps1

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "==> pip install pre-commit (from requirements-dev.txt)" -ForegroundColor Cyan
python -m pip install -q pre-commit

Write-Host "==> pre-commit install" -ForegroundColor Cyan
python -m pre_commit install

Write-Host "Hooks installed. They run gen_docs --check on every git commit." -ForegroundColor Green
