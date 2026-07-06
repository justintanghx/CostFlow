param(
  [ValidateSet("prefix", "slice")]
  [string]$Mode,
  [ValidateSet("real", "launcher")]
  [string]$Runner = "real",
  [double]$StartPercent = 0,
  [double]$EndPercent,
  [int]$StartFileIndex = -1,
  [int]$EndFileIndex = -1,
  [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

function Resolve-RealPython {
  $current = & py -3 -c "import sys; print(sys.executable)" 2>$null
  if ($LASTEXITCODE -eq 0 -and $current) {
    return $current.Trim()
  }

  $candidates = Get-ChildItem "$env:LocalAppData\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending
  if ($candidates) {
    return $candidates[0].FullName
  }

  throw "Unable to resolve a non-WindowsApps Python interpreter."
}

$pythonExe = Resolve-RealPython
$scriptPath = Join-Path $PSScriptRoot "diag_pytest_exit.py"

$args = @(
  $scriptPath,
  "--mode", $Mode,
  "--runner", $Runner,
  "--start-percent", $StartPercent,
  "--end-percent", $EndPercent
)

if ($StartFileIndex -ge 0) {
  $args += @("--start-file-index", $StartFileIndex)
}
if ($EndFileIndex -ge 0) {
  $args += @("--end-file-index", $EndFileIndex)
}
if ($OutDir) {
  $args += @("--out-dir", $OutDir)
}

& $pythonExe @args
exit $LASTEXITCODE
