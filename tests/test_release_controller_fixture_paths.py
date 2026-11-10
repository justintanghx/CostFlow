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


def test_fixture_pins_current_candidate_and_unchanged_recovery_archive_sizes(monkeypatch):
    import runpy

    script = Path(__file__).resolve().parent / "release_controller_fixture" / "prepare_local_fixture.py"
    monkeypatch.syspath_prepend(str(script.parent))
    fixture = runpy.run_path(str(script))
    assert fixture["ARCHIVE_BYTES"] == {"candidate": 113578496, "recovery": 115509248}
    assert fixture["SOURCE"][0] == "36f55ef607eb120d8b7337203f5581efa480f212"
    assert fixture["ARTIFACT_SHA256"]["candidate"] == (
        "4b7f292a573b81d005f185870602cc3040bc9ed8a5423f82ede7d90dca089e93"
    )
    assert fixture["ARTIFACT_SHA256"]["recovery"] == (
        "f97d81208c33e6984b22604cc30a0d8a4a0c5b281cbb72adf979af981b16f6d0"
    )
