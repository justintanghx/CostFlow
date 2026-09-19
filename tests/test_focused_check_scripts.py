import json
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


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell feedback entry")
@pytest.mark.parametrize("skipped", [0, 1])
@pytest.mark.parametrize("focused", [True, False])
def test_explicit_checks_preserve_module_isolation_and_source_scope(tmp_path, skipped, focused):
    root = Path(__file__).resolve().parents[1]
    log = tmp_path / "commands.jsonl"
    evidence = tmp_path / "evidence"

    def quote(path):
        return "'" + str(path).replace("'", "''") + "'"

    selection = (
        "-TestFiles @('tests/test_amount_classifier.py', 'tests/test_time_format.py') "
        if focused
        else ""
    )
    command = (
        "function python { $global:LASTEXITCODE = 0; "
        f"ConvertTo-Json -InputObject @($args) -Compress | Add-Content -LiteralPath {quote(log)}; "
        "if ($args -contains 'pytest') { "
        "$reportArg = @($args | Where-Object { $_ -like '--junit-xml=*' })[0]; "
        "$report = $reportArg.Substring('--junit-xml='.Length); "
        f'\'<testsuites><testsuite tests="1" failures="0" errors="0" skipped="{skipped}"/></testsuites>\' '
        "| Set-Content -LiteralPath $report } }; "
        f"& {quote(root / 'scripts/check-fast.ps1')} "
        f"{selection}"
        "-SourceFiles @('costflow/services/bounded_json.py') "
        f"-EvidenceDirectory {quote(evidence)}"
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
    assert result.returncode == (1 if skipped else 0), result.stdout + result.stderr
    commands = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines()]
    runs = [args for args in commands if "pytest" in args]
    assert len(runs) == (2 if focused and not skipped else 1)
    for args in runs:
        assert ("-n" not in args) == focused
        assert args.count("-m") == (1 if focused else 2)
        assert sum(arg.endswith(".py") for arg in args) == (1 if focused else 10)
    compile_args = next(args for args in commands if "compileall" in args)
    assert str(root / "costflow/services/bounded_json.py") in compile_args
    assert "costflow" not in compile_args and "tests" not in compile_args
    assert len(list(evidence.glob("pytest-*.xml"))) == len(runs)
    if skipped:
        assert b"no non-skipped tests" in result.stdout
    else:
        lint_args = next(args for args in commands if "ruff" in args and "format" not in args)
        assert str(root / "costflow/services/bounded_json.py") in lint_args
        assert b"total wall seconds" in result.stdout
