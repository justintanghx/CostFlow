"""Schema-compatibility tests for PostgreSQL custom-field mutations."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import apply_typed_mutation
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
