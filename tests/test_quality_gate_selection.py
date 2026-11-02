"""Routine Gate selection must not execute separately authorized experiments."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase7s_pytest_lanes as lanes


@pytest.mark.parametrize("lane", ["a", "b", "c"])
def test_gate_collection_and_execution_exclude_opt_in_experiments(tmp_path, monkeypatch, lane):
    commands = []

    def run(command, repo):
        commands.append(command)
        if "--collect-only" in command:
            return subprocess.CompletedProcess(
                command, 0, "tests/test_retained.py::test_real\n", ""
            )
        junit = Path(
            next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml="))
        )
        junit.write_text(
            '<testsuite tests="1" failures="0" errors="0" skipped="0"/>', encoding="utf-8"
        )
        return subprocess.CompletedProcess(command, 0, "1 passed\n", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(
        lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream)
    )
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


@pytest.mark.parametrize(
    "counts,exit_code,status",
    [
        (None, 0, "missing_or_empty_junit"),
        ({"tests": 0, "failures": 0, "errors": 0, "skipped": 0}, 0, "missing_or_empty_junit"),
        ({"tests": 2, "failures": 0, "errors": 0, "skipped": 1}, 0, "explicit_dsn_skip_forbidden"),
        ({"tests": 2, "failures": 1, "errors": 0, "skipped": 0}, 0, "test_failure"),
        ({"tests": 2, "failures": 0, "errors": 1, "skipped": 0}, 0, "test_failure"),
        ({"tests": 2, "failures": 0, "errors": 0, "skipped": 0}, 1, "test_failure"),
    ],
)
def test_explicit_postgres_gate_remains_fail_closed(counts, exit_code, status):
    assert lanes._lane_status(
        "c", exit_code=exit_code, counts=counts, postgres_mode="explicit_dsn"
    ) == (False, status)


@pytest.mark.parametrize("runtime,admin", [("", ""), ("runtime", ""), ("", "admin")])
def test_candidate_gate_requires_both_postgres_bindings(runtime, admin):
    with pytest.raises(lanes.LaneConfigurationError):
        lanes.postgres_binding_mode(runtime_dsn=runtime, admin_dsn=admin, require_postgres=True)


def test_standard_name_scope_retains_shared_and_unresolved_cases():
    assert lanes.scope_selects("tests/test_nav_scope.py::test_any")
    assert lanes.scope_selects("tests/test_pending_cost_edit.py::test_any")
    assert lanes.scope_selects(
        "tests/test_budget_double_count.py::CodeBudgetOwnPureTest::test_line_item_anchor_with_qty_price_adds_breakdowns"
    )
    assert not lanes.scope_selects("tests/test_unrelated_new_domain.py::test_other")
    assert len(lanes.scope_definition_hash()) == 64


def test_standard_name_scope_rejects_disappeared_required_cases(tmp_path, monkeypatch):
    monkeypatch.setattr(lanes, "STANDARD_NAME_MODULES", ("tests/test_required.py",))
    monkeypatch.setattr(
        lanes, "STANDARD_NAME_UNRESOLVED_CASES", ("tests/test_required.py::test_missing",)
    )
    monkeypatch.setattr(
        lanes,
        "_run_captured",
        lambda command, repo: subprocess.CompletedProcess(
            command, 0, "tests/test_required.py::test_other\n", ""
        ),
    )
    with pytest.raises(lanes.LaneConfigurationError, match="disappeared"):
        lanes.collect_scope(tmp_path, tmp_path)
