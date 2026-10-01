"""Hosted platform checks may only pass when every retained C node was executed."""

from __future__ import annotations

import json

import pytest

from scripts.ci_postgres_partition import verify


def _receipts(tmp_path):
    shared = {
        "source_commit": "a" * 40,
        "source_tree": "b" * 40,
        "source_dirty": False,
        "all_nodeids": ["desktop", "api", "recovery"],
        "executed": True,
        "passed": True,
    }
    values = [
        {**shared, "platform": "windows", "selected_nodeids": ["desktop", "api"]},
        {**shared, "platform": "linux", "selected_nodeids": ["recovery"]},
    ]
    for value in values:
        value["environment"] = {
            "head": shared["source_commit"], "dirty": False, "python": "3.13.7",
            "postgres_version_num": 170011 if value["platform"] == "windows" else 150008,
            "lock_sha256": {"cloud-build.lock": "c" * 64, "cloud-dev.lock": "d" * 64},
        }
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
    "defect", ["missing", "duplicate", "candidate", "collection", "unexecuted", "failed", "dirty"]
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
    elif defect == "dirty":
        values[1]["source_dirty"] = True
    else:
        values[1]["passed"] = False
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)


def test_partition_refuses_external_pytest_filter(tmp_path, monkeypatch):
    from scripts.ci_postgres_partition import run_partition

    monkeypatch.setenv("PYTEST_ADDOPTS", "-k one_case")
    with pytest.raises(ValueError, match="PYTEST_ADDOPTS"):
        run_partition("linux", tmp_path / "evidence", collect_only=True)


@pytest.mark.parametrize("defect", ["missing", "postgres", "python", "locks", "head", "dirty"])
def test_aggregate_rejects_environment_drift(tmp_path, defect):
    values, paths = _receipts(tmp_path)
    env = values[1]["environment"]
    if defect == "missing":
        values[1].pop("environment")
    elif defect == "postgres":
        env["postgres_version_num"] = 160002
    elif defect == "python":
        env["python"] = "3.13.8"
    elif defect == "locks":
        env["lock_sha256"]["cloud-dev.lock"] = "e" * 64
    elif defect == "head":
        env["head"] = "f" * 40
    else:
        env["dirty"] = True
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)


def test_partition_preflight_checks_before_any_pytest(tmp_path, monkeypatch):
    from scripts import ci_postgres_partition as partition

    def reject(platform):
        raise RuntimeError("database preflight failed")

    monkeypatch.setattr(partition, "execution_environment", reject)
    with pytest.raises(RuntimeError, match="database preflight"):
        partition.run_partition("linux", tmp_path / "evidence", collect_only=False)
    assert not (tmp_path / "evidence").exists()


def test_execution_environment_reuses_locked_database_checks(monkeypatch):
    from scripts import ci_postgres_partition as partition

    calls = []
    monkeypatch.setattr(partition.cloud_dev, "check_python", lambda: calls.append("python"))
    monkeypatch.setattr(partition.cloud_dev, "check_locks", lambda: calls.append("locks"))
    monkeypatch.setattr(partition.cloud_dev, "identity", lambda: {"dirty": False})
    monkeypatch.setattr(partition.cloud_dev, "check_qualification_database", calls.append)
    platform = "windows" if partition.os.name == "nt" else "linux"
    result = partition.execution_environment(platform)
    command = "finance-windows" if platform == "windows" else "finance-pg"
    assert calls == ["python", "locks", command]
    assert result["postgres_version_num"] == partition.cloud_dev.QUALIFICATION_PG[command]
