"""Schema-compatibility tests for PostgreSQL custom-field mutations."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import (
    MUTATION_HANDLERS,
    apply_typed_mutation,
    read_authoritative_mutation,
)
from business_api.repository import MutationRejected


class _RecordingCursor:
    def __init__(self, *fetches: dict[str, Any] | None) -> None:
        self._fetches = list(fetches)
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self._fetches.pop(0)


def _body(entity_type: str, entity_id: str, payload: dict[str, Any]) -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation="upsert",
        entity_type=entity_type,
        entity_id=entity_id,
        base_revision=0,
        payload=payload,
        client_mutation_id=f"test-{entity_type}",
    )


def _budget_body(
    operation: str,
    payload: dict[str, Any],
    *,
    entity_id: str = "project-1",
) -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation=operation,
        entity_type="project_budget_version",
        entity_id=entity_id,
        base_revision=0,
        payload=payload,
        client_mutation_id=f"test-budget-{operation}",
    )


def _run(body: MutationDryRunRequest, cur: _RecordingCursor) -> None:
    asyncio.run(
        apply_typed_mutation(
            cur,
            body,
            UserContext(user_id="admin-1", role="admin"),
        )
    )


@pytest.mark.parametrize(
    ("entity_type", "entity_id", "payload"),
    [
        (
            "project_cost_override",
            "project-1:override_pending_cost",
            {
                "project_id": "project-2",
                "field_key": "override_pending_cost",
                "new_value": 0,
            },
        ),
        (
            "custom_column",
            "project_info:custom_note",
            {"view_key": "cost_summary", "column_key": "custom_note", "label": "Note"},
        ),
        (
            "custom_cell_value",
            "project_info:project-1:custom_note",
            {
                "view_key": "project_info",
                "row_key": "project-2",
                "column_key": "custom_note",
                "new_value": False,
            },
        ),
    ],
)
def test_typed_mutation_rejects_payload_identity_that_differs_from_entity_id(
    entity_type: str,
    entity_id: str,
    payload: dict[str, Any],
) -> None:
    cur = _RecordingCursor()

    with pytest.raises(MutationRejected) as raised:
        _run(_body(entity_type, entity_id, payload), cur)

    assert raised.value.code == "entity_id_mismatch"
    assert cur.calls == []


def test_project_cost_override_preserves_zero_and_uses_real_schema_metadata() -> None:
    cur = _RecordingCursor({"exists": 1})
    _run(
        _body(
            "project_cost_override",
            "project-1:override_pending_cost",
            {
                "project_id": "project-1",
                "field_key": "override_pending_cost",
                "new_value": 0,
                "default_value_at_edit": False,
                "reason": "",
            },
        ),
        cur,
    )

    sql, params = cur.calls[-1]
    assert "deleted_at" in sql
    assert "deleted_at=null" in sql.lower()
    assert params[3:6] == ("0", "False", "")
    assert json.loads(params[6])["new_value"] == 0


def test_custom_cell_preserves_false_without_assuming_project_id_column() -> None:
    cur = _RecordingCursor({"exists": 1}, {"column_key": "custom_note"})
    _run(
        _body(
            "custom_cell_value",
            "project_info:project-1:custom_note",
            {
                "view_key": "project_info",
                "row_key": "project-1",
                "column_key": "custom_note",
                "project_id": "project-1",
                "new_value": False,
            },
        ),
        cur,
    )

    sql, params = cur.calls[-1]
    insert_columns = sql.lower().split(") values", 1)[0]
    assert "project_id" not in insert_columns
    assert "deleted_at" in insert_columns
    assert "raw_json" in insert_columns
    assert params[4] == "False"
    assert json.loads(params[-1])["project_id"] == "project-1"


def test_custom_column_requires_label_for_new_row_and_missing_delete_is_not_an_upsert() -> None:
    missing_create = _RecordingCursor(None)
    with pytest.raises(MutationRejected) as raised:
        _run(
            _body(
                "custom_column",
                "project_info:custom_note",
                {"view_key": "project_info", "column_key": "custom_note"},
            ),
            missing_create,
        )
    assert raised.value.code == "label_required"

    missing_delete = _RecordingCursor(None)
    with pytest.raises(MutationRejected) as raised:
        _run(
            _body(
                "custom_column",
                "project_info:custom_note",
                {
                    "view_key": "project_info",
                    "column_key": "custom_note",
                    "is_deleted": True,
                },
            ),
            missing_delete,
        )
    assert raised.value.code == "column_not_found"


def test_custom_column_rejects_fixed_and_preserves_metadata_across_delete_restore() -> None:
    fixed = _RecordingCursor(
        {
            "label": "Fixed",
            "value_type": "text",
            "order_index": 1,
            "created_by": "system",
            "is_fixed": True,
            "created_at": "2026-01-01T00:00:00Z",
        }
    )
    with pytest.raises(MutationRejected) as raised:
        _run(
            _body(
                "custom_column",
                "project_info:custom_fixed",
                {
                    "view_key": "project_info",
                    "column_key": "custom_fixed",
                    "label": "Changed",
                },
            ),
            fixed,
        )
    assert raised.value.code == "fixed_column"
    assert len(fixed.calls) == 1

    existing = {
        "label": "Original label",
        "value_type": "number",
        "order_index": 0,
        "created_by": "creator-1",
        "is_fixed": False,
        "created_at": "2026-01-01T00:00:00Z",
    }
    deleting = _RecordingCursor(existing)
    _run(
        _body(
            "custom_column",
            "project_info:custom_note",
            {
                "view_key": "project_info",
                "column_key": "custom_note",
                "is_deleted": True,
            },
        ),
        deleting,
    )
    delete_sql, delete_params = deleting.calls[-1]
    assert delete_sql.lower().startswith("update cloud_custom_columns")
    assert "deleted_at=now()" in delete_sql.lower()
    delete_metadata = json.loads(delete_params[0])
    assert delete_metadata == {
        "column_key": "custom_note",
        "created_by": "creator-1",
        "is_deleted": True,
        "label": "Original label",
        "order_index": 0,
        "value_type": "number",
        "view_key": "project_info",
    }

    restoring = _RecordingCursor(existing)
    _run(
        _body(
            "custom_column",
            "project_info:custom_note",
            {
                "view_key": "project_info",
                "column_key": "custom_note",
                "is_deleted": False,
            },
        ),
        restoring,
    )
    restore_sql, restore_params = restoring.calls[-1]
    assert "deleted_at=null" in restore_sql.lower()
    update_clause = restore_sql.lower().split("do update set", 1)[1]
    assert "created_by=" not in update_clause
    assert "is_fixed=" not in update_clause
    assert restore_params[3:7] == ("Original label", "number", 0, "creator-1")


def test_budget_identity_is_bound_to_entity_id_before_any_query() -> None:
    cur = _RecordingCursor()
    with pytest.raises(MutationRejected) as raised:
        _run(
            _budget_body(
                "upsert",
                {
                    "project_id": "project-2",
                    "version": {"version_id": "v2"},
                },
            ),
            cur,
        )

    assert raised.value.code == "entity_id_mismatch"
    assert cur.calls == []


def test_budget_editor_must_be_scoped_to_the_project() -> None:
    cur = _RecordingCursor(None)
    body = _budget_body(
        "upsert",
        {"project_id": "project-1", "version": {"version_id": "v1"}},
    )

    with pytest.raises(MutationRejected) as raised:
        asyncio.run(
            apply_typed_mutation(
                cur,
                body,
                UserContext(user_id="editor-1", role="editor", project_ids=["project-2"]),
            )
        )

    assert raised.value.code == "entity_not_found"
    assert len(cur.calls) == 1
    assert "select 1 from cloud_project_master" in cur.calls[0][0]


def test_budget_second_version_is_current_with_full_typed_payload_and_restored_tab() -> None:
    version = {
        "version_id": "v2",
        "imported_at": "2026-07-11T09:00:00Z",
        "imported_by": "admin-1",
        "budget_amount": 0,
        "source_file_name": "budget.xlsx",
        "source_sheet_name": "Sheet1",
        "header_row_number": 0,
        "summary_row_index": -1,
        "summary_row_manual": False,
        "original_columns": ["Cost Code", "Amount"],
        "snapshot": [{"cost_code": "01", "amount": 0}],
        "column_label_map": {"amount": "Amount"},
        "recognized": {"01": True},
        "tab_alias": "Primary",
    }
    cur = _RecordingCursor(
        {"exists": 1},
        {
            "project_id": "project-1",
            "tab_alias": "Old alias",
            "tab_order": 2,
            "is_deleted": 1,
        },
    )
    _run(
        _budget_body(
            "upsert",
            {"project_id": "project-1", "version": version},
        ),
        cur,
    )

    old_current_sql, old_current_params = next(
        call
        for call in cur.calls
        if call[0].lower().startswith("update cloud_project_budget_versions")
    )
    assert "version_id<>%s" in old_current_sql.lower()
    assert old_current_params == ("local", "project-1", "v2")

    insert_sql, insert_params = next(
        call
        for call in cur.calls
        if call[0].lower().startswith("insert into cloud_project_budget_versions")
    )
    for column in (
        "imported_at",
        "imported_by",
        "budget_amount",
        "source_file_name",
        "source_sheet_name",
        "header_row_number",
        "summary_row_index",
        "summary_row_manual",
        "original_columns_json",
        "snapshot_json",
        "column_label_map_json",
        "recognized_json",
    ):
        assert column in insert_sql.lower()
    assert insert_params[5] == 0
    assert insert_params[8:11] == (0, -1, 0)
    assert json.loads(insert_params[11]) == ["Cost Code", "Amount"]
    assert json.loads(insert_params[12]) == [{"amount": 0, "cost_code": "01"}]
    assert "is_current=1" in insert_sql.lower()
    assert "is_deleted=0" in insert_sql.lower()

    tab_sql, tab_params = cur.calls[-1]
    assert tab_sql.lower().startswith("update cloud_project_budget_tabs")
    assert "is_deleted=0" in tab_sql.lower()
    assert "deleted_at=null" in tab_sql.lower()
    assert "tab_alias=%s" in tab_sql.lower()
    assert tab_params == ("Primary", "local", "project-1")


def test_budget_new_project_creates_tab_with_next_order_and_alias() -> None:
    cur = _RecordingCursor({"exists": 1}, None, {"nxt": 4})
    _run(
        _budget_body(
            "upsert",
            {
                "project_id": "project-1",
                "version": {"version_id": "v1", "tab_alias": "Initial"},
            },
        ),
        cur,
    )

    tab_sql, tab_params = cur.calls[-1]
    assert tab_sql.lower().startswith("insert into cloud_project_budget_tabs")
    assert tab_params == ("local", "project-1", "Initial", 4)


def test_budget_set_current_only_touches_other_current_and_target() -> None:
    cur = _RecordingCursor({"exists": 1}, {"version_id": "v1"})
    _run(
        _budget_body(
            "set_current",
            {"project_id": "project-1", "version_id": "v1"},
        ),
        cur,
    )

    updates = [
        call
        for call in cur.calls
        if call[0].lower().startswith("update cloud_project_budget_versions")
    ]
    assert len(updates) == 2
    assert "version_id<>%s" in updates[0][0].lower()
    assert "is_current=1" in updates[0][0].lower()
    assert updates[0][1] == ("local", "project-1", "v1")
    assert "version_id=%s" in updates[1][0].lower()
    assert updates[1][1] == ("local", "project-1", "v1")


@pytest.mark.parametrize(
    ("operation", "current_deleted", "expected_deleted", "deleted_at_sql"),
    [
        ("soft_delete", 0, 1, "deleted_at=now()"),
        ("restore", 1, 0, "deleted_at=null"),
    ],
)
def test_budget_delete_restore_only_mutates_tab_and_rejects_missing_state(
    operation: str,
    current_deleted: int,
    expected_deleted: int,
    deleted_at_sql: str,
) -> None:
    cur = _RecordingCursor({"exists": 1}, {"project_id": "project-1"})
    _run(_budget_body(operation, {"project_id": "project-1"}), cur)

    mutation_sql, mutation_params = cur.calls[-1]
    assert mutation_sql.lower().startswith("update cloud_project_budget_tabs")
    assert f"is_deleted={expected_deleted}" in mutation_sql.lower()
    assert deleted_at_sql in mutation_sql.lower()
    assert mutation_params == ("local", "project-1")
    assert all(
        not call[0].lower().startswith("update cloud_project_budget_versions") for call in cur.calls
    )

    missing = _RecordingCursor({"exists": 1}, None)
    with pytest.raises(MutationRejected) as raised:
        _run(_budget_body(operation, {"project_id": "project-1"}), missing)
    assert raised.value.code == "entity_not_found"
    tab_select = missing.calls[-1]
    assert f"coalesce(is_deleted,0)={current_deleted}" in tab_select[0].lower()


def test_budget_authoritative_reread_includes_version_and_tab_state() -> None:
    body = _budget_body(
        "restore",
        {"project_id": "project-1"},
    )
    cur = _RecordingCursor(
        {"version_id": "v2", "is_current": 1, "is_deleted": 0},
        {"project_id": "project-1", "tab_alias": "Primary", "is_deleted": 0},
    )

    authoritative = asyncio.run(read_authoritative_mutation(cur, body))

    assert authoritative["version_id"] == "v2"
    assert authoritative["budget_tab"] == {
        "project_id": "project-1",
        "tab_alias": "Primary",
        "is_deleted": 0,
    }
    assert "coalesce(is_current,0)" in cur.calls[0][0].lower()
    assert "cloud_project_budget_tabs" in cur.calls[1][0].lower()


def test_budget_registry_and_migration_017_cover_typed_operations_and_write_rls() -> None:
    assert {
        operation
        for operation, entity_type in MUTATION_HANDLERS
        if entity_type == "project_budget_version"
    } == {
        "upsert",
        "set_current",
        "soft_delete",
        "restore",
        "update_current",
        "hard_delete",
        "rename",
    }

    migration = Path("business_api/sql/017_budget_custom_typed_write.sql").read_text(
        encoding="utf-8"
    )
    lowered = migration.lower()
    assert "to_regclass" in lowered
    assert "cloud_project_budget_tabs" in lowered
    assert "grant select, insert, update" in lowered
    assert "create policy" in lowered
    assert "for all to" in lowered
    assert "using (true) with check (true)" in lowered


def test_runtime_acl_closure_grants_exact_session_and_master_write_rls() -> None:
    migration = Path("business_api/sql/032_runtime_role_acl_closure.sql").read_text(
        encoding="utf-8"
    )
    lowered = migration.lower()

    assert "revoke all privileges on table public.cloud_sessions" in lowered
    assert "select (session_id, user_id, revoked_at, login_at)" in lowered
    assert "update (revoked_at)" in lowered
    assert "costflow_business_session_select" in lowered
    assert "costflow_business_session_update" in lowered
    for table in ("cloud_project_master", "cloud_vendor_master"):
        assert f"grant select, insert, update on public.{table}" in lowered
        assert "create policy costflow_business_master_insert" in lowered
        assert "create policy costflow_business_master_update" in lowered
        assert f"revoke delete on public.{table}" in lowered
    assert "for insert to costflow_business with check (true)" in lowered
    assert "for update to costflow_business using (true) with check (true)" in lowered
    for table in (
        "cloud_budget_rows",
        "cloud_contract_ledger",
        "cloud_contract_ledger_lines",
        "cloud_contract_row_overrides",
        "cloud_cost_code_dict",
        "cloud_off_process_cost",
        "cloud_worker_master",
    ):
        assert f"'{table}'" in lowered
    assert "grant select, insert, update on table public.%i to costflow_business" in lowered
    assert "costflow_business_runtime_write" in lowered
    assert (
        "create policy costflow_business_runtime_write on public.%i for all "
        "to costflow_business using (true) with check (true)" in lowered
    )
    for table in (
        "cloud_budget_rows",
        "cloud_project_budget_versions",
        "cloud_project_budget_tabs",
        "business_source_fingerprint_rows",
        "business_contract_rollup_rows",
    ):
        assert f"'{table}'" in lowered
    assert "grant delete on table public.%i to costflow_business" in lowered
    assert "grant delete on public.cloud_project_master" not in lowered
    assert "grant delete on public.cloud_vendor_master" not in lowered
