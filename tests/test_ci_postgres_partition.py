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
