"""Scalar edits use the full projection's nullable raw-identity normalization."""

import asyncio
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from business_api import dependency_scopes, financial_edit, vendor_supplier_jobs
from business_api.dependency_scopes import DependencyScope, ScopeGuard
from business_api.flow_leaf_projection import _manual_projection_rows


def scalar_inputs(monkeypatch, *, project_name, cost_code):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
    manual = {
        "row_id": "manual-leaf", "record_id": 42, "record_key": "source",
        "parent_row_id": None, "level": 3, "sort_order": 1,
        "project_name": project_name, "cost_code": cost_code,
        "recognized_project_id": "project-1", "recognized_project_state": "user",
        "recognized_project_name": "Project", "recognized_cost_code": "01-00-0000",
        "recognized_cost_code_state": "user", "recognized_cost_code_desc": "Scope",
        "split_amount": 150, "is_user_modified": 1, "revision": 2, "is_deleted": 0,
    }
    projected = _manual_projection_rows(
        {"source_key": "ramp", "record_key": "source"}, record_id=42,
        manual_rows=[manual], output_revision=7,
    )[0]
    persisted = asdict(projected)
    persisted.pop("amount_origin")
    scope = DependencyScope(project_ids=("project-1",), source_records=(("ramp", "source"),))
    guard = ScopeGuard(scope, (), 1, 1)

    class Cursor:
        connection = SimpleNamespace(_costflow_dependency_scope=(1, scope, True))

        def __init__(self):
            self.results = iter((persisted, manual, {"row_id": manual["row_id"]}))
            self.update = None

        async def execute(self, sql, params):
            if sql.startswith("update business_flow_projection_leaf_rows"):
                self.update = params

        async def fetchone(self):
            return next(self.results)

    async def no_io(*args, **kwargs):
        pass

    async def read_after(*args, **kwargs):
        return {"row_id": manual["row_id"], "output_revision": 8}

    monkeypatch.setattr(dependency_scopes, "validate_projection_scope", no_io)
    monkeypatch.setattr(vendor_supplier_jobs, "advance_scalar_leaf_vendor_binding", no_io)
    monkeypatch.setattr(financial_edit, "read_financial_edit_leaf", read_after)
    return Cursor(), persisted, manual, guard


@pytest.mark.parametrize(("project_name", "cost_code"), [(None, None), (None, ""), ("", None), ("", "")])
@pytest.mark.parametrize("field", ["split_amount", "recognized_cost_code"])
def test_scalar_nullable_raw_identity_matches_full_projection(monkeypatch, project_name, cost_code, field):
    cur, before, manual, guard = scalar_inputs(monkeypatch, project_name=project_name, cost_code=cost_code)
    assert (before["project_name"], before["cost_code"]) == ("", "")
    manual[field] = 160 if field == "split_amount" else "02-00-0000"
    original = deepcopy(manual)

    result = asyncio.run(financial_edit.write_projected_leaf_edit(
        cur, before=before, field=field, expected_manual_revision=2, output_revision=8, guard=guard,
    ))

    assert result == {"row_id": "manual-leaf", "output_revision": 8}
    assert cur.update[6] == manual["split_amount"]
    assert cur.update[3] == manual["recognized_cost_code"]
    assert manual == original  # Canonical projection values never rewrite the retained input.


@pytest.mark.parametrize("changed_identity", ["project_name", "cost_code"])
@pytest.mark.parametrize(("old", "new"), [(None, "different"), ("original", "different"), ("original", None)])
def test_scalar_rejects_changed_raw_identity_before_writing(monkeypatch, changed_identity, old, new):
    identities = {"project_name": "", "cost_code": "", changed_identity: old}
    cur, before, manual, guard = scalar_inputs(monkeypatch, **identities)
    manual[changed_identity] = new

    with pytest.raises(ValueError, match="same active leaf identity and structure"):
        asyncio.run(financial_edit.write_projected_leaf_edit(
            cur, before=before, field="split_amount", expected_manual_revision=2, output_revision=8, guard=guard,
        ))

    assert cur.update is None
