"""Publication reads cover all inputs without expanding financial writes."""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture
def module():
    from business_api import dependency_scopes

    return dependency_scopes

def setup_projection(module, monkeypatch, *, global_write=False):
    from business_api import flow_leaf_projection, project_publication_inputs

    original = module.DependencyScope(
        project_ids=("old-owner", "project-1"), source_records=(("speed_lark", "edited"),),
        flow_numbers=("edited-flow",), global_write=global_write,
    )
    reads = module.DependencyScope(
        project_ids=("old-owner", "project-1", "read-only-project"),
        source_records=(("speed_lark", "edited"), ("speed_lark", "sibling")),
        flow_numbers=("edited-flow", "sibling-flow"), ramp=True,
    )
    requested = []

    async def expand(_cur, **_kwargs):
        return original

    async def requested_scope(_cur, org_id, selected, records, write, *, exact_write):
        requested.append((org_id, selected, records, write, exact_write))
        return reads

    async def identity(_cur):
        return "unchanged-directory"

    monkeypatch.setattr(module, "_expand_scope", expand)
    monkeypatch.setattr(module, "candidate_directory_hash", identity)
    monkeypatch.setattr(module, "projection_global_write", lambda _job: global_write)
    monkeypatch.setattr(flow_leaf_projection, "source_record_scope", lambda _job: (("speed_lark", "edited"),))
    monkeypatch.setattr(project_publication_inputs, "_requested_scope", requested_scope)
    return original, reads, requested


class Cursor:
    connection = object()

    async def execute(self, _sql, _params=None):
        pass

    async def fetchone(self):
        return {"stale": False, "transaction_id": 17}


@pytest.mark.parametrize("kind", ["delete", "restore", "insert", "sort_order", "direct_default"])
def test_legacy_eager_scope_adds_all_inputs_without_expanding_writes(module, monkeypatch, kind):
    original, reads, requested = setup_projection(module, monkeypatch)
    job = {"project_ids": ["project-1"], "request_scope": {"operation": kind}}
    if kind != "direct_default":
        job["job_type"] = "recalculate_project_rollups"
    result = asyncio.run(module.projection_scope(Cursor(), job))
    assert set(reads.keys) <= set(result.keys)
    assert result.write_keys == original.write_keys
    assert result.write_project_ids == original.project_ids
    assert requested[0][1] == original.project_ids
    assert requested[0][3:] == (True, True)
    assert ("job_type" in job) == (kind != "direct_default")


@pytest.mark.parametrize("writes", [["project-1"], []])
def test_explicit_scope_preserves_financial_and_comparison_writes(module, monkeypatch, writes):
    original, reads, requested = setup_projection(module, monkeypatch)
    job = {"job_type": "recalculate_project_rollups", "project_ids": writes,
           "request_scope": {"scope_version": 2, "scope_kind": "records",
                             "write_project_ids": writes, "comparison_project_ids": ["old-owner"]}}
    expected = module._explicit_projection_scope(original, job)
    result = asyncio.run(module.projection_scope(Cursor(), job))
    assert set(reads.keys) <= set(result.keys)
    assert result.write_keys == expected.write_keys
    assert result.write_project_ids == tuple(writes)
    assert result.comparison_project_ids == ("old-owner",)
    assert requested[0][1] == tuple(writes)


def test_legacy_lock_never_copies_read_only_projects_into_job(module, monkeypatch):
    original, reads, requested = setup_projection(module, monkeypatch)
    cursor = Cursor()
    acquired = []

    async def acquire(cur, scope):
        acquired.append(scope)
        return module.ScopeGuard(scope, (), 17, id(cur.connection))

    monkeypatch.setattr(module, "acquire_scope", acquire)
    job = {"job_type": "recalculate_project_rollups", "project_ids": ["project-1"]}
    guard = asyncio.run(module.lock_projection_scope(cursor, job))
    assert set(reads.keys) <= set(guard.scope.keys)
    assert guard.scope.write_keys == original.write_keys
    assert job["project_ids"] == list(original.project_ids)
    assert "read-only-project" not in job["project_ids"]
    assert len(acquired) == 1
    assert len(requested) == 2  # initial read derivation and after-lock recheck


@pytest.mark.parametrize("global_write,job_type", [(True, "recalculate_project_rollups"), (False, "rebuild_split_rows")])
def test_other_projection_modes_keep_existing_scope(module, monkeypatch, global_write, job_type):
    original, _reads, requested = setup_projection(module, monkeypatch, global_write=global_write)
    job = {"job_type": job_type, "project_ids": ["project-1"]}
    result = asyncio.run(module.projection_scope(Cursor(), job))
    assert result == original
    assert not requested
