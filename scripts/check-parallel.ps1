# Parallel full pytest gate with exact collection coverage proof.
# UI/DB/sync tests stay in one isolated serial shard; all remaining nodes use xdist.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$root = Join-Path ([IO.Path]::GetTempPath()) ("costflow-parallel-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $root | Out-Null
try {
  $all = Join-Path $root "all.txt"; $isolated = Join-Path $root "isolated.txt"; $parallel = Join-Path $root "parallel.txt"
  python -m pytest --collect-only -q | Where-Object { $_ -match '::' } | Set-Content -Encoding utf8 $all
  python -m pytest --collect-only -q -m "ui or db or sync" | Where-Object { $_ -match '::' } | Set-Content -Encoding utf8 $isolated
  @'
from pathlib import Path
import sys
root = Path(sys.argv[1])
all_nodes = set(root.joinpath("all.txt").read_text(encoding="utf-8-sig").splitlines())
isolated = set(root.joinpath("isolated.txt").read_text(encoding="utf-8-sig").splitlines())
if not all_nodes or not isolated <= all_nodes:
    raise SystemExit("collection proof failed before shard construction")
root.joinpath("parallel.txt").write_text("\n".join(sorted(all_nodes-isolated))+"\n", encoding="utf-8")
'@ | python - $root
  $serialReport = Join-Path $root "serial.xml"; $parallelReport = Join-Path $root "parallel.xml"
  $serial = Start-Job -ArgumentList $isolated,$serialReport -ScriptBlock { param($nodes,$report) python -m pytest -q --junit-xml=$report (Get-Content $nodes); exit $LASTEXITCODE }
  $parallelJob = Start-Job -ArgumentList $parallel,$parallelReport -ScriptBlock { param($nodes,$report) python -m pytest -q -n auto --junit-xml=$report (Get-Content $nodes); exit $LASTEXITCODE }
  Wait-Job $serial,$parallelJob | Out-Null
  Receive-Job $serial,$parallelJob | Write-Output
  foreach ($report in @($serialReport,$parallelReport)) { python scripts/ci_check_pytest.py $report; if ($LASTEXITCODE) { exit 1 } }
  @'
from pathlib import Path
import sys
root=Path(sys.argv[1]); all_nodes=set(root.joinpath("all.txt").read_text(encoding="utf-8-sig").splitlines()); a=set(root.joinpath("isolated.txt").read_text(encoding="utf-8-sig").splitlines()); b=set(root.joinpath("parallel.txt").read_text(encoding="utf-8-sig").splitlines())
if a & b or a | b != all_nodes: raise SystemExit("FAIL-CLOSED coverage proof: overlap or missing collected node")
print(f"coverage proof: {len(all_nodes)} collected = {len(a)} isolated + {len(b)} parallel")
'@ | python - $root
  if ($serial.State -ne 'Completed' -or $parallelJob.State -ne 'Completed') { exit 1 }
} finally { Remove-Job $serial,$parallelJob -Force -ErrorAction SilentlyContinue; Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue }
