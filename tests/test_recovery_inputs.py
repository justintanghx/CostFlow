"""Stable recovery identity over explicitly committed semantic input versions.

Synthetic SQL rows exercise the real helper. Transaction rollback, migrations
and concurrent PostgreSQL admission belong to the separate database lane.
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from business_api import recovery_inputs
from business_api.dependency_scopes import DependencyScope, projection_global_write


def _run_immediate(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    finally:
        coroutine.close()
    raise AssertionError("synthetic input helper unexpectedly yielded")


class _InputCursor:
    def __init__(self, revisions=None):
        self.input_revisions = dict(revisions or {})
        self.guard_revisions = {}
        self.output_revisions = {}
        self.calls = []
        self.result = []
        self.connection = SimpleNamespace(_costflow_dependency_scope=None)

    async def execute(self, sql, params=()):
        statement = " ".join(sql.split())
        self.calls.append((statement, tuple(params)))
        self.result = []
        if statement.startswith("select") and "from business_dependency_revisions" in statement:
            assert "input_revision" in statement
            organization = params[0]
            keys = set(params[1]) if len(params) > 1 else None
            positive_only = "input_revision>0" in statement.replace(" ", "")
            self.result = [
                {"scope_key": key, "input_revision": revision}
                for (org, key), revision in sorted(self.input_revisions.items())
                if org == organization and (keys is None or key in keys)
                and (not positive_only or revision > 0)
            ]
        elif statement.startswith("insert into business_dependency_revisions"):
            assert "input_revision" in statement
            organization, keys = params
            for key in keys:
                identity = organization, key
                self.input_revisions[identity] = self.input_revisions.get(identity, 0) + 1
        else:
            raise AssertionError(f"Unexpected recovery input SQL: {statement}")

    async def fetchall(self):
        return self.result

    async def fetchone(self):
        return self.result[0] if self.result else None


def _target(cursor, project_id=None, *, org_id="local"):
    return _run_immediate(recovery_inputs.recovery_target(
        cursor, org_id=org_id, project_id=project_id))


def test_computation_progress_and_zero_guard_rows_do_not_renew_recovery_target():
    cursor = _InputCursor({("local", "project:p1"): 2})
    global_before, p1_before = _target(cursor), _target(cursor, "p1")

    # Computation can create dependency rows and advance guard/output versions.
    # Neither is a committed semantic input revision.
    cursor.guard_revisions.update({"global": 55, "project:p1": 99})
    cursor.output_revisions.update({"vendor": 13, "supplier": 17, "project": 20})
    cursor.input_revisions.update({("local", "global"): 0, ("local", "project:p2"): 0,
                                   ("local", "record:ramp:computed-only"): 0})

    assert _target(cursor) == global_before
    assert _target(cursor, "p1") == p1_before


def test_scoped_changes_rotate_only_affected_project_and_global_target():
    cursor = _InputCursor({("local", "global"): 1,
                           ("local", "project:p1"): 3, ("local", "project:p2"): 7})
    before = {project: _target(cursor, project) for project in (None, "p1", "p2")}
    _run_immediate(recovery_inputs.advance_input_revision(
        cursor, DependencyScope(project_ids=("p2",))))

    assert _target(cursor) != before[None]
    assert _target(cursor, "p1") == before["p1"]
    assert _target(cursor, "p2") != before["p2"]


def test_comparison_and_global_input_changes_are_relevant_to_project_target():
    cursor = _InputCursor()
    p1_before, p2_before = _target(cursor, "p1"), _target(cursor, "p2")
    cursor.input_revisions["local", "comparison:p1"] = 1
    assert _target(cursor, "p1") != p1_before
    assert _target(cursor, "p2") == p2_before

    p1_before = _target(cursor, "p1")
    _run_immediate(recovery_inputs.advance_input_revision(
        cursor, DependencyScope(global_write=True)))
    assert _target(cursor, "p1") != p1_before
    assert _target(cursor, "p2") != p2_before


def test_relevant_rule_upgrade_creates_new_target_without_input_change(monkeypatch):
    cursor = _InputCursor({("local", "project:p1"): 4})
    before = _target(cursor, "p1")
    monkeypatch.setattr(recovery_inputs, "RECOVERY_RULES_VERSION", "test.recovery-rule.v-next")
    assert _target(cursor, "p1") != before


def test_identity_separates_organizations_global_and_project_scopes():
    cursor = _InputCursor()
    identities = {_target(cursor), _target(cursor, "p1"), _target(cursor, "p2"),
                  _target(cursor, "p1", org_id="other")}
    assert len(identities) == 4
    assert all(len(identity) == 64 for identity in identities)
    # Historical zero/absent rows are a deterministic legacy epoch, not fresh
    # evidence of an input commit. Computation-only zero rows cannot change it.
    empty = _target(cursor)
    cursor.input_revisions["local", "project:historical"] = 0
    assert _target(cursor) == empty


def test_real_input_hook_records_full_fence_even_with_empty_financial_write_set():
    cursor = _InputCursor()
    scope = DependencyScope(
        project_ids=("p1", "p2"), source_records=(("speed_lark", "r1"),),
        flow_numbers=("F-1",), ramp=True, write_project_ids=(), comparison_project_ids=())
    _run_immediate(recovery_inputs.advance_input_revision(cursor, scope))

    assert {key for org, key in cursor.input_revisions if org == "local"} == set(scope.keys)
    assert set(cursor.input_revisions.values()) == {1}
    assert cursor.guard_revisions == {}


def test_preheld_scope_does_not_deduplicate_two_distinct_actual_input_writes():
    cursor = _InputCursor()
    scope = DependencyScope(project_ids=("p1",))
    cursor.connection._costflow_dependency_scope = (7, scope, True)
    _run_immediate(recovery_inputs.advance_input_revision(cursor, scope))
    first = _target(cursor, "p1")
    _run_immediate(recovery_inputs.advance_input_revision(cursor, scope))

    assert _target(cursor, "p1") != first
    assert cursor.input_revisions["local", "project:p1"] == 2
    assert sum(sql.startswith("insert into business_dependency_revisions")
               for sql, _ in cursor.calls) == 2


def test_global_input_write_uses_only_organization_token_and_empty_scope_is_noop():
    cursor = _InputCursor()
    _run_immediate(recovery_inputs.advance_input_revision(
        cursor, DependencyScope(global_write=True, project_ids=("p1", "p2"))))
    assert cursor.input_revisions == {("local", "global"): 1}

    before = list(cursor.calls)
    _run_immediate(recovery_inputs.advance_input_revision(cursor, DependencyScope()))
    assert cursor.calls == before


@pytest.mark.parametrize(("authorized_projects", "request_scope"), [
    (["__all__"], {}),
    (["p1"], {}),
    (["p1"], {"scope_version": 2, "scope_kind": "projects",
              "write_project_ids": ["p1"], "comparison_project_ids": ["p1"]}),
])
def test_ai_apply_global_fence_preserves_scoped_authorization(authorized_projects, request_scope):
    job = {"job_type": "apply_ai_cost_analysis", "project_ids": authorized_projects,
           "request_scope": request_scope}
    original = deepcopy(job)

    # Authorized projects cannot prove the old/new owners of replaced manual
    # splits. The global input fence must not broaden the authorization payload.
    assert projection_global_write(job) is True
    assert job == original
    ordinary_projection = {"job_type": "recalculate_contract_rollups", "project_ids": ["p1"],
        "request_scope": {"scope_version": 2, "scope_kind": "projects",
                          "write_project_ids": ["p1"], "comparison_project_ids": ["p1"]}}
    assert projection_global_write(ordinary_projection) is False
