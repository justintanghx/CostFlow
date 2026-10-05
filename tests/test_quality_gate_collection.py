"""Declared Linux owner modules cannot add collection skips to other lanes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts import phase7s_pytest_lanes as lanes


def _suite_config(pytestconfig):
    return pytestconfig.pluginmanager.get_plugin(str(Path(__file__).with_name("conftest.py")))


def test_owner_collection_exclusions_match_running_platform(pytestconfig):
    suite = _suite_config(pytestconfig)
    declared = set(suite._non_linux_owner_collect_ignore("win32"))
    expected = set(suite._non_linux_owner_collect_ignore(sys.platform))
    assert set(suite.collect_ignore) & declared == expected
    assert "test_ops_host_inventory.py" not in declared
    assert "test_real_auth_stack.py" not in declared
    assert "test_phase9_database_recovery_postgres.py" not in declared


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_actual_collection_has_no_foreign_owner_imports_or_skip_placeholders(
        tmp_path, pytestconfig, platform):
    suite = _suite_config(pytestconfig)
    declared = suite._non_linux_owner_collect_ignore("win32")
    for name in declared:
        content = ("import pytest\n@pytest.mark.gate_a\ndef test_owner():\n    assert True\n"
                   if platform == "linux" else "raise AssertionError('Linux owner imported')\n")
        (tmp_path / name).write_text(content, encoding="utf-8")
    (tmp_path / "conftest.py").write_text(
        f"collect_ignore = {suite._non_linux_owner_collect_ignore(platform)!r}\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    gate_a: synthetic owner\n    gate_c: retained test\n",
        encoding="utf-8",
    )
    (tmp_path / "test_retained.py").write_text(
        "import pytest\n@pytest.mark.gate_c\ndef test_retained():\n    assert True\n",
        encoding="utf-8",
    )
    report = tmp_path / "junit.xml"
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
         "--strict-markers", "-m", "gate_a or gate_c" if platform == "linux" else "gate_c",
         f"--junitxml={report}"],
        cwd=tmp_path, capture_output=True, timeout=30,
    )
    assert completed.returncode == 0
    expected = ["test_retained.py::test_retained"]
    if platform == "linux":
        expected += [name + "::test_owner" for name in declared]
    assert lanes.complete_junit(report, expected)
    assert lanes._junit_counts(report) == {
        "tests": len(expected), "failures": 0, "errors": 0, "skipped": 0,
    }
