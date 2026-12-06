"""Synthetic SQL responses at the real reader/bootstrap admission boundary.

These tests exercise product decisions, not PostgreSQL query execution or locks.
The PostgreSQL lane must separately prove atomic publication and concurrency.
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from business_api import (
    compute_projection_jobs,
    project_analysis_outputs,
    recovery_inputs,
    supplier_retirement,
)
from business_api.change_events import canonical_content_hash
from business_api.deferred_project_publication import read_project_input_statuses
from business_api.dependency_scopes import lock_projection_scope
from business_api.project_runtime_outputs import publication_terminal_coverage


def _run_immediate(coroutine):
    """Synthetic cursor awaitables never yield; no event loop or network IO."""
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    finally:
        coroutine.close()
    raise AssertionError("synthetic recovery decision unexpectedly yielded")


class _RecoveryCursor:
    def __init__(self, *, structural_missing=False, blocked=("p1",)):
        self.projects = ("p1", "p2")
        self.retired = ()
        self.candidate_stale = False
        self.blocked = set(blocked)
        self.structural_missing = structural_missing
        self.contract_missing = False
        self.active = False
        self.gate_acquired = True
        self.input_drift_on_gate = False
        self.revisions = {"global": 2, "project:p1": 7, "project:p2": 9}
        self.input_revisions = {"global": 1, "project:p1": 1, "project:p2": 1}
        self.output_revision = 12
        self.recovery_targets = set()
        self.idempotency_keys = set()
        self.conflict_on_insert = False
        self.operations = []
        self.jobs = []
        self.job_statuses = {}
        self.calls = []
        self.result = []

    def financial_rows(self):
        rows = []
        for project in self.projects:
            proof = {
                "schema_version": 1, "org_id": "local", "project_id": project,
                "inputs": {
                    "rules": "costflow.project-financial-inputs.v3",
                    "scope": {"project_ids": [project], "source_records": [],
                              "flow_numbers": [], "ramp": False},
                    "versions": {"global": 2, f"project:{project}": self.revisions[f"project:{project}"]},
                },
                "publication": {"included_terminal_jobs": ["older-covered-job"]},
            }
            rows.append({
                "project_id": project, "output_revision": self.output_revision,
                "values": {"financial_output_revision": self.output_revision},
                "input_proof": proof, "input_hash": canonical_content_hash(proof),
                "display_revision": 0, "pending": self.active,
                "blocked": project in self.blocked,
            })
        return rows

    def read(self, sql, params=()):
        statement = " ".join(sql.split())
        self.calls.append((statement, tuple(params)))
        if statement.startswith("select 'project' as kind"):
            return [{"kind": kind, "count": 2, "revision": 1} for kind in ("code", "project", "vendor")]
        if statement.startswith("select head.project_id from business_project_financial_heads"):
            return [{"project_id": project} for project in self.retired]
        if "empty_flow_candidates" in statement:
            return []
        if "with proven_empty as" in statement:
            return []
        if "as foundational_job_active" in statement:
            return [{"foundational_job_active": self.active, "vendor_missing": False,
                     "supplier_missing": False, "project_rollup_missing": self.structural_missing,
                     "contract_rollup_missing": self.contract_missing,
                     "candidate_directory_stale_count": int(self.candidate_stale)}]
        if "current_global as" in statement and statement.endswith("as required"):
            return [{"required": False}]
        if "shared_terminal_ids as materialized" in statement:
            return deepcopy(self.financial_rows())
        if statement.startswith("select scope_key,input_revision from business_dependency_revisions"):
            keys = set(params[1]) if len(params) > 1 else None
            return [{"scope_key": key, "input_revision": value}
                    for key, value in sorted(self.input_revisions.items())
                    if value > 0 and (keys is None or key in keys)]
        if statement.startswith("select scope_key,revision from business_dependency_revisions"):
            keys = params[1]
            return [{"scope_key": key, "revision": value}
                    for key, value in self.revisions.items() if key in keys]
        if statement.startswith("select /* cost_projects_for_recovery */ project_id"):
            return [{"project_id": project} for project in self.projects]
        if statement.startswith("update business_compute_jobs") and "set status='dead'" in statement:
            # SQL predicate/row locking needs PG. Synthetic histories are already
            # terminal, so the real normalization call changes no fixture rows.
            return []
        if statement.startswith("with expired as") and "update business_compute_jobs" in statement:
            # Expired cancellation SQL also belongs to the real PostgreSQL lane.
            return []
        if statement.startswith("select pg_try_advisory_xact_lock"):
            if self.input_drift_on_gate:
                self.input_revisions["project:p1"] += 1
            return [{"acquired": self.gate_acquired}]
        if statement.startswith("select pg_advisory_xact_lock"):
            return []
        if statement.startswith("select repair.job_id,repair.project_ids from business_compute_jobs repair"):
            # These financial histories contain no completed supplier-input repair.
            assert "repair.status='succeeded'" in statement
            assert "repair.request_scope->'vendor_input_repair'='true'::jsonb" in statement
            assert len(params) == 1 and params[0].startswith("projection-bootstrap-")
            return []
        if statement.startswith("select audit_id from business_mutations"):
            requested = set(params[0].obj)
            if len(params) == 2:
                # Supply synthetic completion rows for this query seam; this is
                # not evidence that PostgreSQL executes the predicate correctly.
                for operation in self.operations:
                    if not requested <= set(operation[7].obj["recovery_targets"]):
                        continue
                    succeeded = any(job[1] == operation[0] and job[4] == "recalculate_project_rollups"
                        and self.job_statuses[job[0]] in {"succeeded", "done"}
                        and job[8].obj.get("recovery_target") in {None, params[1]} for job in self.jobs)
                    if not succeeded:
                        return [{"audit_id": operation[0]}]
                return []
            if requested <= self.recovery_targets:
                return [{"audit_id": "retained-recovery-audit"}]
            return []
        if statement.startswith("insert into business_mutations"):
            key = params[5]
            if self.conflict_on_insert or key in self.idempotency_keys:
                return []
            self.idempotency_keys.add(key)
            self.recovery_targets.update(params[7].obj["recovery_targets"])
            self.operations.append(tuple(params))
            return [{"audit_id": params[0]}]
        if statement.startswith("insert into business_compute_jobs"):
            self.jobs.append(tuple(params))
            # Test histories have no live owner by default. Explicit tests can
            # mark an individual financial child successful between polls.
            self.job_statuses[params[0]] = "dead"
            return []
        raise AssertionError(f"Unexpected SQL in recovery contract fixture: {statement}")

    async def execute(self, sql, params=()):
        self.result = self.read(sql, params)

    async def fetchall(self):
        return self.result

    async def fetchone(self):
        return self.result[0] if self.result else None


@pytest.fixture(autouse=True)
def _isolated_bootstrap(monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def already_retired(_cursor):
        return None

    async def inline_reader(cursor, build, **_kwargs):
        return build(cursor.read)

    monkeypatch.setattr(supplier_retirement, "ensure_supplier_retirement", already_retired)
    monkeypatch.setattr(project_analysis_outputs, "_build_with_transaction_reader", inline_reader)


def test_valid_old_seal_with_new_uncovered_terminal_job_gets_one_scoped_successor():
    cursor = _RecoveryCursor()
    statuses = read_project_input_statuses(cursor.read, org_id="local", project_ids=cursor.projects)
    assert statuses["p1"]["state"] == "failed"
    assert statuses["p2"]["state"] == "ready"

    queued = _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))

    assert queued == ("recalculate_project_rollups",)
    assert len(cursor.operations) == len(cursor.jobs) == 1
    assert cursor.jobs[0][6].obj == ["p1"]


def test_terminal_failure_does_not_create_another_chain_for_unchanged_inputs():
    cursor = _RecoveryCursor(structural_missing=True)
    first = _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))
    assert first == ("recalculate_project_rollups",)
    # The fixture has no live owner: a prior chain has exhausted its attempts.
    # Neither committed business inputs nor calculation policy has changed.
    first_operation = cursor.operations[0][1]
    second = _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))

    assert second == ()
    assert [operation[1] for operation in cursor.operations] == [first_operation]
    assert len(cursor.jobs) == 2


def test_empty_organization_gets_one_global_financial_job_with_fixed_budget():
    cursor = _RecoveryCursor(structural_missing=True, blocked=())
    cursor.projects = ()
    cursor.input_revisions = {}
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == (
        "recalculate_project_rollups",)
    assert len(cursor.operations) == len(cursor.jobs) == 1
    assert cursor.jobs[0][6].obj == []
    assert cursor.jobs[0][8].obj.get("scope_kind") != "projects"
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert len(cursor.operations) == len(cursor.jobs) == 1


def test_global_chain_partial_progress_cannot_reopen_a_scoped_recovery_budget():
    cursor = _RecoveryCursor(structural_missing=True)
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))
    first_operation = cursor.operations[0][1]

    # Earlier stages have repaired global structure and advanced output/guard
    # revisions; p1's final publication still fails for the same business input.
    cursor.structural_missing = False
    cursor.output_revision += 1
    cursor.revisions["project:p1"] += 1
    second = _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))

    assert second == ()
    assert [operation[1] for operation in cursor.operations] == [first_operation]


@pytest.mark.parametrize("later_change", ["p1_input", "rule"])
def test_other_project_input_cannot_reopen_consumed_financial_budget(later_change, monkeypatch):
    cursor = _RecoveryCursor()
    cursor.contract_missing = True
    required = {"recalculate_contract_rollups", "recalculate_project_rollups"}
    assert set(_run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))) == required
    p1_target = _run_immediate(recovery_inputs.recovery_target(cursor, project_id="p1"))
    assert p1_target in cursor.recovery_targets
    initial_financial = [job for job in cursor.jobs if job[4] == "recalculate_project_rollups"]
    assert [job[6].obj for job in initial_financial] == [["p1"], ["p2"]]
    assert len({job[7] for job in initial_financial}) == 2

    # A new p2 input rotates the global target. The same failed p1 input must
    # retain its spent budget while shared contract work remains runnable.
    cursor.input_revisions["project:p2"] += 1
    before = len(cursor.jobs)
    assert set(_run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))) == required
    next_jobs = cursor.jobs[before:]
    financial = next(job for job in next_jobs if job[4] == "recalculate_project_rollups")
    assert financial[6].obj == ["p2"]
    assert financial[8].obj["scope_version"] == 2
    assert financial[8].obj["scope_kind"] == "projects"
    assert financial[8].obj["write_project_ids"] == ["p2"]
    assert financial[8].obj["comparison_project_ids"] == ["p2"]
    assert financial[8].obj["recovery_target"] == _run_immediate(
        recovery_inputs.recovery_target(cursor, project_id="p2"))
    assert p1_target not in cursor.operations[-1][7].obj["recovery_targets"]
    assert any(job[4] == "recalculate_contract_rollups" and job[6].obj == [] for job in next_jobs)

    if later_change == "p1_input":
        cursor.input_revisions["project:p1"] += 1
        eligible = [["p1"]]
    else:
        monkeypatch.setattr(recovery_inputs, "RECOVERY_RULES_VERSION", "test.cross-project-repair.v2")
        eligible = [["p1"], ["p2"]]
    before = len(cursor.jobs)
    assert set(_run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))) == required
    financial_jobs = [job for job in cursor.jobs[before:] if job[4] == "recalculate_project_rollups"]
    assert [job[6].obj for job in financial_jobs] == eligible
    assert all(job[6].obj == job[8].obj["write_project_ids"] == job[8].obj["comparison_project_ids"]
               for job in financial_jobs)
    assert len(cursor.operations) == 3


def test_shared_upstream_can_run_without_reopening_any_consumed_project_budget():
    cursor = _RecoveryCursor()
    cursor.contract_missing = True
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))
    project_targets = {_run_immediate(recovery_inputs.recovery_target(cursor, project_id=project))
                       for project in cursor.projects}

    # A positive record token changes the global vector, without changing either
    # project's selected token vector. This is not the organization 'global'
    # token, whose changes must grant every project a new input generation.
    cursor.input_revisions["record:speed_lark:unassigned"] = 1
    before = len(cursor.jobs)
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == (
        "recalculate_contract_rollups",)
    assert [job[4] for job in cursor.jobs[before:]] == ["recalculate_contract_rollups"]
    assert not project_targets.intersection(cursor.operations[-1][7].obj["recovery_targets"])
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()


def test_shared_progress_reseals_successful_peer_but_preserves_any_failed_target_budget():
    cursor = _RecoveryCursor()
    cursor.contract_missing = True
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))
    p2_first = next(job for job in cursor.jobs if job[4] == "recalculate_project_rollups" and job[6].obj == ["p2"])
    cursor.job_statuses[p2_first[0]] = "succeeded"
    p2_target = p2_first[8].obj["recovery_target"]

    cursor.input_revisions["record:speed_lark:unassigned"] = 1
    before = len(cursor.jobs)
    assert set(_run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))) == {
        "recalculate_contract_rollups", "recalculate_project_rollups"}
    financial = [job for job in cursor.jobs[before:] if job[4] == "recalculate_project_rollups"]
    assert len(financial) == 1
    assert financial[0][6].obj == financial[0][8].obj["write_project_ids"] == ["p2"]
    assert financial[0][8].obj["comparison_project_ids"] == ["p2"]
    assert financial[0][8].obj["recovery_target"] == p2_target

    # The new p2 attempt failed. Its earlier success cannot erase this spent
    # budget when another shared input generation arrives.
    assert cursor.job_statuses[financial[0][0]] == "dead"
    cursor.input_revisions["record:speed_lark:unassigned"] += 1
    before = len(cursor.jobs)
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == (
        "recalculate_contract_rollups",)
    assert [job[4] for job in cursor.jobs[before:]] == ["recalculate_contract_rollups"]
    assert len([job for job in cursor.jobs if job[4] == "recalculate_project_rollups" and job[6].obj == ["p1"]]) == 1


@pytest.mark.parametrize("change", ["input", "rule"])
def test_new_semantic_input_or_repair_rule_can_admit_new_recovery(change, monkeypatch):
    cursor = _RecoveryCursor()
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))
    if change == "input":
        cursor.input_revisions["project:p1"] += 1
    else:
        monkeypatch.setattr(recovery_inputs, "RECOVERY_RULES_VERSION", "test.recovery-next-rule")

    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == (
        "recalculate_project_rollups",)
    assert len(cursor.operations) == len(cursor.jobs) == 2
    assert cursor.operations[0][1] != cursor.operations[1][1]


def test_scoped_failure_recovery_does_not_spend_another_projects_budget():
    cursor = _RecoveryCursor()
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))
    cursor.blocked = {"p2"}

    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == (
        "recalculate_project_rollups",)
    assert [job[6].obj for job in cursor.jobs] == [["p1"], ["p2"]]


def test_live_foundational_work_defers_bootstrap_without_allocating_identity():
    cursor = _RecoveryCursor(structural_missing=True)
    cursor.active = True
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert not cursor.operations
    assert not cursor.jobs


def test_unique_conflict_after_stale_lookup_does_not_enqueue_orphan_recovery_jobs():
    cursor = _RecoveryCursor()
    # Model the database returning no row from INSERT ... ON CONFLICT after an
    # empty lookup. This proves the losing caller's behavior, not PG concurrency.
    cursor.conflict_on_insert = True

    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert any(sql.startswith("select audit_id from business_mutations") for sql, _ in cursor.calls)
    inserts = [sql for sql, _ in cursor.calls if sql.startswith("insert into business_mutations")]
    assert len(inserts) == 1
    assert "do nothing returning audit_id" in inserts[0].lower()
    assert not cursor.operations
    assert not cursor.jobs


@pytest.mark.parametrize("admission_blocker", ["input_drift", "gate_busy"])
def test_input_drift_or_busy_input_gate_defers_without_consuming_recovery_budget(admission_blocker):
    cursor = _RecoveryCursor()
    cursor.input_drift_on_gate = admission_blocker == "input_drift"
    cursor.gate_acquired = admission_blocker != "gate_busy"

    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert not cursor.operations
    assert not cursor.jobs

    cursor.input_drift_on_gate = False
    cursor.gate_acquired = True
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == (
        "recalculate_project_rollups",)
    assert len(cursor.operations) == len(cursor.jobs) == 1


def test_contract_repair_publishes_financial_scope_before_consuming_its_target():
    cursor = _RecoveryCursor(blocked=())
    cursor.contract_missing = True
    assert set(_run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))) == {
        "recalculate_contract_rollups", "recalculate_project_rollups"}
    financial_target = _run_immediate(recovery_inputs.recovery_target(cursor, project_id="p1"))
    assert financial_target in cursor.operations[0][7].obj["recovery_targets"]

    cursor.contract_missing = False
    cursor.blocked = {"p1"}
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert len(cursor.operations) == 1
    assert len(cursor.jobs) == 3


def test_contract_and_financial_failure_share_one_complete_recovery_plan():
    cursor = _RecoveryCursor()
    cursor.contract_missing = True
    assert set(_run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor))) == {
        "recalculate_contract_rollups", "recalculate_project_rollups"}
    assert len(cursor.operations) == 1
    assert len(cursor.jobs) == 3

    cursor.contract_missing = False
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert len(cursor.operations) == 1


def test_successful_financial_coverage_preserves_other_project_failures():
    failures = [("failure-p1", ["p1"], False), ("failure-p2", ["p2"], False)]
    original = deepcopy(failures)
    assert publication_terminal_coverage(failures, "p1") == ["failure-p1"]
    assert publication_terminal_coverage(failures, "p2") == ["failure-p2"]
    assert failures == original


class _DependencyCursor:
    """Only protected revision persistence; no business input mutation endpoint."""

    def __init__(self):
        self.connection = SimpleNamespace()
        self.transaction_id = 1
        self.revisions = {"global": 2, "project:p1": 7, "comparison:p1": 4}
        self.result = []
        self.writes = []

    async def execute(self, sql, params=()):
        statement = " ".join(sql.split())
        self.result = []
        if statement == "select txid_current() as transaction_id":
            self.result = [{"transaction_id": self.transaction_id}]
        elif statement.startswith("insert into business_dependency_revisions"):
            self.writes.append(statement)
            for key in params[1]:
                self.revisions[key] = self.revisions.get(key, 0) + 1
        elif statement.startswith("select scope_key,revision from business_dependency_revisions"):
            self.result = [{"scope_key": key, "revision": self.revisions[key]}
                           for key in params[1] if key in self.revisions]
        elif (statement.startswith("select distinct leaf.source_key,leaf.record_key")
              or "pg_advisory_xact_lock" in statement or statement.startswith("with selected(source_key,record_key)")
              or statement.startswith("select ledger.project_id,ledger.ledger_lines")):
            pass
        else:
            raise AssertionError(f"Unexpected dependency query: {statement}")

    async def fetchone(self):
        return self.result[0] if self.result else None

    async def fetchall(self):
        return self.result


@pytest.mark.parametrize("global_write", [False, True])
def test_projection_execution_alone_advances_dependency_vector(global_write):
    cursor = _DependencyCursor()
    projects = [] if global_write else ["p1"]
    job = {
        "job_id": "synthetic-successful-predecessor", "job_type": "recalculate_contract_rollups",
        "project_ids": projects,
        "request_scope": {
            "scope_version": 2, "scope_kind": "global" if global_write else "projects",
            "write_project_ids": projects, "comparison_project_ids": projects,
            **({"global_reason": "bootstrap"} if global_write else {}),
        },
    }

    first = _run_immediate(lock_projection_scope(cursor, job))
    cursor.transaction_id += 1
    second = _run_immediate(lock_projection_scope(cursor, job))

    # A successful predecessor commits this advance even when its successor
    # deterministically fails. Hashing these tokens would renew retry budgets.
    changed_key = "global" if global_write else "project:p1"
    assert dict(second.versions)[changed_key] == dict(first.versions)[changed_key] + 1
    assert first.versions != second.versions
    assert len(cursor.writes) == 2


def test_retired_financial_head_gets_only_one_scoped_recovery():
    cursor = _RecoveryCursor(blocked=())
    cursor.retired = ("removed",)
    cursor.input_revisions["project:removed"] = 1
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ("recalculate_project_rollups",)
    assert len(cursor.jobs) == 1
    assert cursor.jobs[0][6].obj == ["removed"]
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert len(cursor.jobs) == 1


def test_directory_only_drift_queues_one_publication_not_all_financial_jobs(monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    cursor = _RecoveryCursor(blocked=())
    cursor.candidate_stale = True
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ("recalculate_project_rollups",)
    assert len(cursor.jobs) == 1
    assert cursor.jobs[0][6].obj == []
    scope = cursor.jobs[0][8].obj
    assert scope['scope_kind'] == 'global'
    assert scope['write_project_ids'] == []
    assert _run_immediate(compute_projection_jobs.ensure_required_projection_bootstrap_jobs(cursor)) == ()
    assert len(cursor.jobs) == 1
