"""Offline contracts for the same-run retained CI stages; no native execution."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests/fixtures/ci-before-fail-fast-stages-55abd62e.yml"
STAGES = ("postgres-linux", "windows-checks", "postgres-publication", "windows-b", "windows-c",
          "postgres-coverage")
# ProducerV6 363b7da6395b3bcd162b4ceb7cb2f4c8b4516454 required_ci.required_job_names.
V6_NAMES = {"windows-a", "windows-b", "windows-c", "postgres-server", "postgres-publication",
            "postgres-coverage"}
MAIN_STEPS = {"Retained lane A", "Retained lane B with module isolation",
              "C desktop and client PostgreSQL partition", "A Linux host and operational contracts",
              "B Linux native encryption", "C Linux serial PostgreSQL partition"}


def _workflow():
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_bytes())


def _public_name(job_id, job):
    name = job.get("name", job_id)
    if "strategy" in job:
        rows = job["strategy"]["matrix"]["include"]
        assert len(rows) == 1
        for key, value in rows[0].items():
            name = name.replace("${{ matrix." + key + " }}", str(value))
    assert "${{" not in name
    return name


def test_exact_six_v6_job_names_and_original_artifact_consumers():
    jobs = _workflow()["jobs"]
    assert tuple(jobs) == STAGES
    names = [_public_name(job_id, job) for job_id, job in jobs.items()]
    assert len(names) == len(set(names)) == 6 and set(names) == V6_NAMES
    producers = {}
    for job_id, job in jobs.items():
        for step in job["steps"]:
            if not step.get("uses", "").startswith("actions/upload-artifact@"):
                continue
            name = step["with"]["name"]
            if "${{ matrix.lane }}" in name:
                lane = job["strategy"]["matrix"]["include"][0]["lane"]
                # The A upload is separate; this step is active only for B/C.
                if lane == "a":
                    continue
                name = name.replace("${{ matrix.lane }}", lane)
            elif name == "costflow-windows-a" and job_id != "windows-checks":
                continue
            if "${{ matrix.partition }}" in name:
                selected = job["strategy"]["matrix"]["include"][0]["partition"]
                name = name.replace("${{ matrix.partition }}", selected)
            assert name not in producers
            producers[name] = job_id
    downloads = [step["with"]["name"] for step in jobs["postgres-coverage"]["steps"]
                 if step.get("uses", "").startswith("actions/download-artifact@")]
    assert set(downloads) == set(producers) and len(downloads) == 5
    assert set(producers.values()) == set(STAGES[:-1])


def test_unrolled_jobs_preserve_every_original_step_source_os_and_cap():
    raw = BASELINE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "54d25a4b5b43fd1f23071e3711c3c5c014759b7793337509ce18766aae0a8bab"
    baseline, candidate = yaml.safe_load(raw), _workflow()
    assert {key: value for key, value in candidate.items() if key != "jobs"} == {
        key: value for key, value in baseline.items() if key != "jobs"}
    for job_id in STAGES[:-1]:
        old_id = "windows-checks" if job_id.startswith("windows") else "postgres-linux"
        expected = copy.deepcopy(baseline["jobs"][old_id])
        actual = copy.deepcopy(candidate["jobs"][job_id])
        row = actual["strategy"]["matrix"]["include"]
        assert len(row) == 1 and row[0] in expected["strategy"]["matrix"]["include"]
        expected["strategy"]["matrix"]["include"] = row
        actual.pop("needs", None)
        assert actual.pop("if") == "${{ success() }}"
        for step in actual["steps"]:
            if step.get("name") in MAIN_STEPS:
                step["if"] = step["if"].replace("success()", "!cancelled()")
        assert actual == expected
    actual = copy.deepcopy(candidate["jobs"]["postgres-coverage"])
    actual["needs"] = ["windows-checks", "postgres-linux"]
    assert actual.pop("if") == "${{ success() }}"
    assert actual == baseline["jobs"]["postgres-coverage"]


def test_dag_has_no_parallel_spending_or_missing_coverage_dependency():
    jobs = _workflow()["jobs"]
    assert "needs" not in jobs[STAGES[0]]
    for previous, current in zip(STAGES[:-2], STAGES[1:-1], strict=True):
        assert jobs[current]["needs"] == [previous]
    assert jobs[STAGES[-1]]["needs"] == list(STAGES[:-1])
    seen = set()
    for job_id in STAGES:
        assert jobs[job_id]["if"] == "${{ success() }}"
        assert set(jobs[job_id].get("needs", [])) <= seen
        seen.add(job_id)


@pytest.mark.parametrize("failed_stage", STAGES)
@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped"])
def test_failure_cancellation_or_skipped_predecessor_never_starts_downstream(failed_stage, outcome):
    jobs = _workflow()["jobs"]
    results, started = {}, []
    for job_id in STAGES:
        needs = jobs[job_id].get("needs", [])
        assert jobs[job_id]["if"] == "${{ success() }}"
        if all(results[dependency] == "success" for dependency in needs):
            started.append(job_id)
            results[job_id] = outcome if job_id == failed_stage else "success"
        else:
            results[job_id] = "skipped"
    index = STAGES.index(failed_stage)
    assert started == list(STAGES[:index + 1])
    assert results[failed_stage] == outcome
    assert all(results[job_id] == "skipped" for job_id in STAGES[index + 1:])
    assert results[STAGES[-1]] != "success"


def test_all_six_stages_are_eligible_only_on_complete_success():
    jobs = _workflow()["jobs"]
    results = {}
    for job_id in STAGES:
        assert all(results[dependency] == "success" for dependency in jobs[job_id].get("needs", []))
        results[job_id] = "success"
    assert set(results) == set(STAGES)


def test_main_execution_requires_success_and_only_cleanup_or_evidence_uses_always():
    finalization = {"Stop task PostgreSQL", "Bound and read back complete Windows evidence",
                    "Upload Windows check evidence", "Upload Windows A evidence within reserved budget",
                    "Bound and read back complete PostgreSQL evidence", "Upload PostgreSQL evidence"}
    tested = 0
    for job in _workflow()["jobs"].values():
        assert "continue-on-error" not in job
        for step in job["steps"]:
            assert "continue-on-error" not in step
            condition = step.get("if", "")
            if step.get("name") in MAIN_STEPS:
                assert condition.startswith("${{ success()")
                assert "||" not in condition and "!cancelled()" not in condition
                tested += 1
            if "always()" in condition:
                assert step["name"] in finalization
    assert tested == 15
