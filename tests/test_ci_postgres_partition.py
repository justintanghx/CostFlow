"""Hosted platform checks may only pass when every retained C node was executed."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_postgres_partition as partition
from scripts.ci_postgres_partition import verify
from scripts.phase7s_pytest_lanes import LANE_PYTEST_ARGS


def _receipts(tmp_path):
    shared = {
        "source_commit": "a" * 40,
        "source_tree": "b" * 40,
        "all_nodeids": ["desktop", "api", "recovery"],
        "executed": True,
        "passed": True,
    }
    values = [
        {**shared, "platform": "windows", "selected_nodeids": ["desktop", "api"]},
        {**shared, "platform": "linux", "selected_nodeids": ["recovery"]},
    ]
    paths = [tmp_path / "windows.json", tmp_path / "linux.json"]
    return values, paths


def _write(values, paths):
    for value, path in zip(values, paths, strict=True):
        path.write_text(json.dumps(value), encoding="utf-8")


def test_complementary_executed_partitions_cover_retained_c(tmp_path):
    values, paths = _receipts(tmp_path)
    _write(values, paths)
    verify(paths)


@pytest.mark.parametrize(
    "defect", ["missing", "duplicate", "candidate", "collection", "unexecuted", "failed"]
)
def test_incomplete_or_mismatched_ci_partition_cannot_pass(tmp_path, defect):
    values, paths = _receipts(tmp_path)
    if defect == "missing":
        values[0]["selected_nodeids"] = ["desktop"]
    elif defect == "duplicate":
        values[0]["selected_nodeids"].append("recovery")
    elif defect == "candidate":
        values[1]["source_commit"] = "c" * 40
    elif defect == "collection":
        values[1]["all_nodeids"] = ["recovery"]
    elif defect == "unexecuted":
        values[1]["executed"] = False
    else:
        values[1]["passed"] = False
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_ci_collection_and_execution_keep_routine_c_experiment_boundary(tmp_path, monkeypatch, platform):
    commands = []
    recovery = partition.DOCKER_RECOVERY + "::test_recovery"
    desktop = "tests/test_desktop_postgres.py::test_desktop"
    selected = recovery if platform == "linux" else desktop

    def run(command, **kwargs):
        commands.append(command)
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0, desktop + "\n" + recovery + "\n", "")
        junit = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        module, name = selected.split("::")
        classname = module[:-3].replace("/", ".")
        junit.write_text(
            '<testsuite tests="1" failures="0" errors="0" skipped="0">'
            f'<testcase classname="{classname}" name="{name}"/></testsuite>', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(partition.subprocess, "run", run)
    monkeypatch.setattr(partition, "git", lambda *args: "a" * 40)
    monkeypatch.setattr(partition, "os", SimpleNamespace(
        name="nt" if platform == "windows" else "posix",
        environ={"COSTFLOW_TEST_POSTGRES_DSN": "runtime", "COSTFLOW_TEST_POSTGRES_ADMIN_DSN": "admin",
                 "COSTFLOW_RUN_V2_BASELINE": "1", "COSTFLOW_RUN_PRESEED_BASELINE": "1"}))
    assert partition.run_partition(platform, tmp_path / "evidence", collect_only=False) == 0
    assert len(commands) == 2
    for module in partition.LINUX_MODULES:
        assert (module if platform == "linux" else "--ignore=" + module) in commands[1]
    expected = LANE_PYTEST_ARGS["c"]
    for command in commands:
        marker = command.index("-m", command.index("pytest") + 1)
        assert command[marker + 1] == expected[expected.index("-m") + 1]
        assert "--strict-markers" in command


def test_legacy_schedule_runs_once_on_pinned_postgres_15():
    legacy = "tests/test_source_schedule_legacy_postgres.py::test_legacy_project_and_vendor_schedules_keep_history_and_publish[093_source_schedule]"
    recovery = partition.DOCKER_RECOVERY + "::test_recovery"
    desktop = "tests/test_desktop_postgres.py::test_desktop"
    nodes = [recovery, desktop, legacy]
    assert partition.select_nodes(nodes, "linux") == sorted([recovery, legacy])
    assert partition.select_nodes(nodes, "windows") == [desktop]


def test_linux_modules_include_policy_replay_without_losing_windows_nodes():
    policy = "tests/test_projection_replay_postgres.py"
    universe = [partition.DOCKER_RECOVERY + "::test_recovery", policy + "::test_policy[False]",
                policy + "::test_policy[True]", "tests/test_desktop_postgres.py::test_desktop"]
    linux = partition.select_nodes(universe, "linux")
    windows = partition.select_nodes(universe, "windows")
    assert linux == sorted(universe[:3])
    assert windows == universe[3:]
    assert set(linux).isdisjoint(windows)
    assert set(linux) | set(windows) == set(universe)
