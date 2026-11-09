"""Pure notes publish current text while preserving the prior financial identity."""

import asyncio
from copy import deepcopy

import pytest

from business_api import project_rollup_jobs as rollups
from tests.test_additional_compute_jobs import _Cursor


@pytest.fixture(autouse=True)
def guard(monkeypatch):
    async def lock(_cur, job):
        return job.setdefault("_dependency_guard", object())

    async def validate(_cur, guard):
        assert guard is not None

    monkeypatch.setattr(rollups, "lock_projection_scope", lock)
    monkeypatch.setattr(rollups, "validate_projection_scope", validate)


@pytest.mark.parametrize("source_scoped", [False, True])
def test_note_preparation_refreshes_text_without_recalculating_amounts(monkeypatch, source_scoped):
    old = {
        "financial_by_cost_code_schema_version": rollups.COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
        "financial_output_revision": 6,
        "summary_dynamic_cost": 1500,
        "summary_pending_cost_note": "previous project note",
        "financial_by_cost_code": [{"cost_code": "01", "dynamic_amount": 1500,
                                    "pending_remark": "old", "pending_remark_override_value": "old",
                                    "pending_remark_override_revision": 1}],
    }
    original = deepcopy(old)
    source_scope = {"source_records": [{"source_key": "ramp", "record_key": "one"}]} if source_scoped else {}
    scope_readback = [{"project_ids": ["project-a"], "request_scope": source_scope}] if source_scoped else []
    cur = _Cursor(fetchones=[None, *scope_readback, {"revision": 9}], fetchalls=[
        [{"project_id": "project-a", "values": old, "output_revision": 9}],
        [{"project_id": "project-a", "project_type": "SFH", "cost_owner": "Owner"}],
        [{"project_id": "project-a", "override_value": "new project note"}],
        [{"project_id": "project-a", "cost_code": "01", "field_key": "unincurred_remark",
          "override_value": "new subject note", "revision": 3}],
        [{"project_id": "project-a", "values": old}],
    ])

    async def forbidden(*_args, **_kwargs):
        pytest.fail("a note-only publication must not calculate project financial facts")

    monkeypatch.setattr(rollups, "_load_p1_project_financial_facts", forbidden)
    job = {"job_id": "note-job", "job_type": "recalculate_project_rollups", "project_ids": ["project-a"],
           "request_scope": {"financial_change": False, "requires_supplier_rollup": False, **source_scope}}
    prepared = asyncio.run(rollups.prepare_project_rollup(cur, job))
    assert prepared.financial_changed is False
    assert prepared.project_ids == ("project-a",)
    values = prepared.values_by_project["project-a"]
    assert values["summary_project_type"] == "SFH"
    assert values["summary_cost_owner"] == "Owner"
    assert values["summary_show_in_cost_summary"] is True
    assert values["summary_pending_cost_note"] == "new project note"
    assert values["financial_by_cost_code"][0]["pending_remark"] == "new subject note"
    assert values["financial_by_cost_code"][0]["pending_remark_override_revision"] == 3
    assert values["financial_by_cost_code"][0]["dynamic_amount"] == 1500
    assert values["financial_output_revision"] == 6
    assert old == original
    statements = "\n".join(sql for sql, _params in cur.calls)
    assert "job_type='recalculate_supplier_rollups'" not in statements
    assert ("select project_ids,request_scope from business_compute_jobs" in statements) is source_scoped
    # Persistence and historical note/financial identity are verified through
    # the actual API, worker and PostgreSQL in test_note_publication_postgres.


@pytest.mark.parametrize("prior", [[], [{"project_id": "project-a", "values": {}, "output_revision": 0}]])
def test_note_publication_rejects_missing_or_unversioned_financial_authority(prior):
    cur = _Cursor(fetchones=[None], fetchalls=[prior])
    job = {"job_id": "note-job", "project_ids": ["project-a"], "request_scope": {"financial_change": False}}
    with pytest.raises(rollups.FinancialAuthorityError, match="prior financial"):
        asyncio.run(rollups.prepare_project_rollup(cur, job))


def test_note_source_scope_still_requires_persisted_job_identity():
    cur = _Cursor(fetchones=[None, None])
    job = {"job_id": "note-job", "project_ids": ["project-a"], "request_scope": {
        "financial_change": False, "requires_supplier_rollup": False,
        "source_records": [{"source_key": "ramp", "record_key": "one"}],
    }}
    with pytest.raises(RuntimeError, match="persisted record scope"):
        asyncio.run(rollups.prepare_project_rollup(cur, job))


@pytest.mark.parametrize("field,financial", [
    ("project_type", False), ("cost_owner", False), ("plot_area", True),
    ("area_type", True), ("show_in_cost_summary", True), ("unknown", True),
])
def test_profile_display_impact_is_narrow(field, financial):
    from types import SimpleNamespace

    from business_api.impact import mutation_changes_financial_values
    body = SimpleNamespace(operation="upsert", entity_type="project_profile", payload={"field_key": field})
    assert mutation_changes_financial_values(body) is financial
    body.operation = "import"
    assert mutation_changes_financial_values(body) is True


def test_profile_display_overlay_keeps_financial_body_and_unrelated_values():
    from business_api.project_financial_versions import _business_values, _presentation
    old = {"summary_project_type": "Old", "summary_cost_owner": "Before", "summary_area": 123,
           "summary_dynamic_cost": 1500, "financial_output_revision": 6,
           "financial_by_cost_code": [{"cost_code": "01", "dynamic_amount": 1500}]}
    target = {**old, "summary_project_type": "SFH", "summary_cost_owner": "After"}
    assert _business_values(old) == _business_values(target)
    assert _presentation(target)["summary"] == {"summary_project_type": "SFH", "summary_cost_owner": "After"}
    assert _business_values(old) != _business_values({**target, "summary_area": 124})
    assert _business_values(old) != _business_values({**target, "summary_dynamic_cost": 1501})
