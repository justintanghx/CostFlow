"""Canonical fixture entrypoints import from the repository, without running services."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("entry", "expected_help"),
    [
        ("prepare_local_fixture.py", b"--start-local-fixture"),
        ("linux_harness.py", b"usage:"),
    ],
)
def test_fixture_help_resolves_canonical_modules_from_another_directory(
    tmp_path, entry, expected_help
):
    script = Path(__file__).resolve().parent / "release_controller_fixture" / entry
    result = subprocess.run(
        [sys.executable, "-B", str(script), "--help"],
        cwd=tmp_path,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert expected_help in result.stdout
