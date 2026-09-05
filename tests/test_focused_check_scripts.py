import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell feedback entry")
@pytest.mark.parametrize("script,args", [("check-fast.ps1", ""), ("check-layer.ps1", "-Layer db")])
def test_failed_pytest_process_cannot_be_overridden_by_green_junit(script, args):
    path = Path(__file__).resolve().parents[1] / "scripts" / script
    # Scope the stand-in to this child shell. The existing scripts still own
    # argument construction and the final process exit; no product tests run.
    command = (
        "function python { $global:LASTEXITCODE = 0; "
        "if ($args -contains 'pytest') { $global:LASTEXITCODE = 7 } }; "
        f"& '{str(path).replace(chr(39), chr(39) * 2)}' {args}"
    )
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ],
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 1
    assert b"pytest process FAILED with exit 7" in result.stdout
