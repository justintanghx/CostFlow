"""Routine Gate selection must not execute separately authorized experiments."""

import builtins
import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase7s_pytest_lanes as lanes


@pytest.mark.parametrize("platform", ["win32", "darwin"])
@pytest.mark.parametrize("module", [
    "test_fresh_cluster_ci.py",
    "test_native_auth_integration.py",
    "test_native_auth_source_postgres.py",
    "test_ops_backup_metadata_delivery.py",
    "test_ops_host_inventory_install.py",
    "test_private_postgres_source.py",
    "test_real_auth_recovery.py",
])
def test_linux_owner_modules_skip_before_native_imports(monkeypatch, platform, module):
    path = Path(__file__).with_name(module)
    real_import = builtins.__import__

    def importing(name, globals=None, locals=None, fromlist=(), level=0):
        if globals and globals.get("__file__") == str(path):
            if name == "sys":
                return SimpleNamespace(platform=platform)
            if name in {"scripts", "resource", "fcntl"}:
                pytest.fail("non-Linux collection reached Linux owner imports")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", importing)
    with pytest.raises((pytest.skip.Exception, unittest.SkipTest), match="Linux"):
        runpy.run_path(str(path))


@pytest.mark.parametrize("lane", ["a", "b", "c"])
def test_gate_collection_and_execution_exclude_opt_in_experiments(tmp_path, monkeypatch, lane):
    commands = []

    def run(command, repo):
        commands.append(command)
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0, "tests/test_retained.py::test_real\n", "")
        junit = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        junit.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"/>', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "1 passed\n", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    # Even an inherited opt-in flag must not turn a routine Gate into an experiment.
    monkeypatch.setenv("COSTFLOW_RUN_V2_BASELINE", "1")
    monkeypatch.setenv("COSTFLOW_RUN_PRESEED_BASELINE", "1")
    result = lanes._run_lane(tmp_path, tmp_path, lane, postgres_mode="explicit_dsn")
    assert result["ready"] and result["counts"]["tests"] == 1
    assert len(commands) == (2 if lane == "b" else 1)
    for command in commands:
        marker_index = command.index("-m", command.index("pytest") + 1)
        assert command[marker_index + 1] == f"gate_{lane} and not performance_experiment"
        assert "--strict-markers" in command
    if lane == "b":
        assert "tests/test_retained.py" in commands[1]


@pytest.mark.parametrize("counts,exit_code,status", [
    (None, 0, "missing_or_empty_junit"),
    ({"tests": 0, "failures": 0, "errors": 0, "skipped": 0}, 0, "missing_or_empty_junit"),
    ({"tests": 2, "failures": 0, "errors": 0, "skipped": 1}, 0, "explicit_dsn_skip_forbidden"),
    ({"tests": 2, "failures": 1, "errors": 0, "skipped": 0}, 0, "test_failure"),
    ({"tests": 2, "failures": 0, "errors": 1, "skipped": 0}, 0, "test_failure"),
    ({"tests": 2, "failures": 0, "errors": 0, "skipped": 0}, 1, "test_failure"),
])
def test_explicit_postgres_gate_remains_fail_closed(counts, exit_code, status):
    assert lanes._lane_status("c", exit_code=exit_code, counts=counts,
                              postgres_mode="explicit_dsn") == (False, status)


@pytest.mark.parametrize("runtime,admin", [("", ""), ("runtime", ""), ("", "admin")])
def test_candidate_gate_requires_both_postgres_bindings(runtime, admin):
    with pytest.raises(lanes.LaneConfigurationError):
        lanes.postgres_binding_mode(runtime_dsn=runtime, admin_dsn=admin, require_postgres=True)


@pytest.mark.parametrize("defect", ["none", "missing", "duplicate", "extra", "skip", "failure", "error", "counts"])
def test_complete_junit_rejects_false_green(tmp_path, defect):
    case = '<testcase classname="tests.test_retained" name="test_real"/>'
    cases = case
    count = 1
    if defect == "missing":
        cases = ""
    elif defect == "duplicate":
        cases += case
    elif defect == "extra":
        cases += '<testcase classname="tests.test_retained" name="test_other"/>'
    elif defect in ("skip", "failure", "error"):
        tag = "skipped" if defect == "skip" else defect
        cases = case.replace('/>', f'><{tag}/></testcase>')
    elif defect == "counts":
        count = 2
    path = tmp_path / "junit.xml"
    path.write_text(f'<testsuite tests="{count}" failures="0" errors="0" skipped="0">{cases}</testsuite>')
    assert lanes.complete_junit(path, ["tests/test_retained.py::test_real"]) == (defect == "none")


@pytest.mark.parametrize("failing", [False, True])
def test_strict_lane_preserves_real_unittest_subtest_outcomes(tmp_path, failing):
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    gate_a: retained lane\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_subtest.py").write_text(
        "import unittest, pytest\npytestmark = pytest.mark.gate_a\n"
        "class TestAssertions(unittest.TestCase):\n    def test_parent(self):\n"
        "        for value in (0, 1):\n            with self.subTest(value=value):\n"
        f"                self.assertFalse({failing!r} and value == 0)\n")
    output = tmp_path / "evidence"
    output.mkdir()
    result = lanes._run_lane(tmp_path, output, "a", postgres_mode="explicit_dsn", workers=2,
                             strict_coverage=True)
    assert result["ready"] is not failing
    assert result["collected_nodeids"] == ["tests/test_subtest.py::TestAssertions::test_parent"]
    if not failing:
        assert result["subtests_passed"] == 2
        assert result["counts"] == {"tests": 3, "failures": 0, "errors": 0, "skipped": 0}
    else:
        assert result["counts"]["failures"] > 0


@pytest.mark.parametrize("allowed", [False, True])
def test_exact_optional_skip_remains_visible_and_cannot_admit_another_node(tmp_path, allowed):
    report = tmp_path / "junit.xml"
    report.write_text('<testsuite tests="1" failures="0" errors="0" skipped="1">'
                     '<testcase classname="tests.test_opt_in" name="test_owner_input">'
                     '<skipped message="external owner input absent"/></testcase></testsuite>')
    node = "tests/test_opt_in.py::test_owner_input"
    skips = frozenset({node if allowed else "tests/test_opt_in.py::test_another"})
    assert lanes.complete_junit(report, [node], allowed_skips=skips) is allowed


def test_strict_lane_rejects_inherited_selection_before_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k one_case")
    with pytest.raises(lanes.LaneConfigurationError, match="PYTEST_ADDOPTS"):
        lanes._run_lane(tmp_path, tmp_path, "a", postgres_mode="explicit_dsn", strict_coverage=True)


def test_strict_lane_collects_and_checks_actual_nodes(tmp_path, monkeypatch):
    def run(command, repo):
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0, "tests/test_retained.py::test_real\n", "")
        junit = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        junit.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0">'
                         '<testcase classname="tests.test_retained" name="test_wrong"/></testsuite>')
        return subprocess.CompletedProcess(command, 0, "", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    result = lanes._run_lane(tmp_path, tmp_path, "a", postgres_mode="explicit_dsn", strict_coverage=True)
    assert not result["ready"]
    assert result["collected_nodeids"] == ["tests/test_retained.py::test_real"]


@pytest.mark.parametrize("contents", ["", "tests/x.py::test_a\ntests/x.py::test_a\n",
                                      "tests/other.py::test_a\n", " tests/x.py::test_a\n"])
def test_reviewed_node_selection_rejects_empty_duplicate_stale_and_whitespace(tmp_path, contents):
    path = tmp_path / "nodes.txt"
    path.write_text(contents)
    with pytest.raises(lanes.LaneConfigurationError):
        lanes.selected_nodeids(path, ["tests/x.py::test_a"])


@pytest.mark.parametrize("lane", ["a", "b"])
def test_reviewed_selection_accounts_for_gap_and_rejects_nonzero_process(tmp_path, monkeypatch, lane):
    selected = tmp_path / "selection.txt"
    selected.write_text("tests/first.py::test_one\ntests/second.py::test_two\n")
    executed = []

    def run(command, repo):
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0,
                "tests/first.py::test_one\ntests/first.py::test_omitted\ntests/second.py::test_two\n", "")
        argument_file = Path(next(arg[1:] for arg in command if arg.startswith("@")))
        nodes = argument_file.read_text().splitlines()
        executed.extend(nodes)
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        cases = "".join(f'<testcase classname="{node.split("::")[0][:-3].replace("/", ".")}" '
                        f'name="{node.split("::")[1]}"/>' for node in nodes)
        path.write_text(f'<testsuite tests="{len(nodes)}" failures="0" errors="0" skipped="0">'
                        f'{cases}</testsuite>')
        return subprocess.CompletedProcess(command, 1 if nodes[0].startswith("tests/first") else 0, "", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    result = lanes._run_lane(tmp_path, tmp_path, lane, postgres_mode="explicit_dsn",
                             strict_coverage=True, nodeids_file=selected)
    assert executed == ["tests/first.py::test_one", "tests/second.py::test_two"]
    assert not result["ready"] and not result["full_lane"]
    assert result["coverage_scope"] == "reviewed_node_selection"
    assert result["unexecuted_nodeids"] == ["tests/first.py::test_omitted"]
