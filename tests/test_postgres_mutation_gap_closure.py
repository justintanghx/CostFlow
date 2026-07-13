from __future__ import annotations

import asyncio
from typing import Any

import pytest

from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import MUTATION_HANDLERS, apply_typed_mutation


class _Cursor:
    def __init__(
        self,
        *,
        fetchones: list[dict[str, Any] | None] | None = None,
        fetchalls: list[list[dict[str, Any]]] | None = None,
    ) -> None:
        self.fetchones = list(fetchones or [])
        self.fetchalls = list(fetchalls or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.fetchones.pop(0) if self.fetchones else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return self.fetchalls.pop(0) if self.fetchalls else []


USER = UserContext(user_id="u1", role="editor", project_ids=["p1", "p2"])


def _body(operation: str, entity_type: str, entity_id: str, payload: dict[str, Any]):
    return MutationDryRunRequest(
        operation=operation,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload,
        client_mutation_id=f"{operation}-{entity_type}",
    )


def test_postgres_registry_closes_every_desktop_emitted_mutation_gap() -> None:
    assert {
        ("upsert", "contract_row_override"),
        ("upsert", "off_process_cost"),
        ("update_current", "project_budget_version"),
        ("hard_delete", "project_budget_version"),
        ("rename", "project_budget_version"),
    } <= set(MUTATION_HANDLERS)


def test_contract_override_validates_contract_scope_and_persists_forced_empty() -> None:
    populated = _Cursor(
        fetchones=[{"exists": 1}],
        fetchalls=[[{"id": "c1"}, {"id": "c2"}]],
    )
    body = _body(
        "upsert",
        "contract_row_override",
        "row-1",
        {"row_id": "row-1", "project_id": "p1", "contract_ids": ["c1", "c2"]},
    )
    asyncio.run(apply_typed_mutation(populated, body, USER))
    assert "insert into cloud_contract_row_overrides" in populated.calls[-1][0].lower()

    forced_empty = _Cursor(fetchones=[{"exists": 1}])
    asyncio.run(
        apply_typed_mutation(
            forced_empty,
            body.model_copy(update={"payload": {**body.payload, "contract_ids": []}}),
            USER,
        )
    )
    assert forced_empty.calls[-1][1][2] == "[]"


def test_off_process_cost_upsert_and_delete_stay_project_authorized() -> None:
    upsert = _Cursor(fetchones=[None, {"exists": 1}])
    body = _body(
        "upsert",
        "off_process_cost",
        "opc-1",
        {
            "row_id": "opc-1",
            "project_id": "p1",
            "project_name": "Alpha",
            "amount": "25",
            "include_in_dynamic": "yes",
        },
    )
    asyncio.run(apply_typed_mutation(upsert, body, USER))
    assert "insert into cloud_off_process_cost" in upsert.calls[-1][0].lower()

    delete = _Cursor(fetchones=[{"project_id": "p1"}, {"exists": 1}])
    asyncio.run(
        apply_typed_mutation(
            delete,
            body.model_copy(update={"payload": {"row_id": "opc-1", "is_deleted": True}}),
            USER,
        )
    )
    assert "is_deleted=1" in delete.calls[-1][0].lower()


@pytest.mark.parametrize(
    ("operation", "fetchones", "expected_sql"),
    [
        (
            "update_current",
            [{"exists": 1}, {"version_id": "v1"}],
            "update cloud_project_budget_versions",
        ),
        (
            "hard_delete",
            [{"exists": 1}, {"project_id": "p1"}],
            "delete from cloud_project_budget_tabs",
        ),
        (
            "rename",
            [{"exists": 1}, {"exists": 1}, None],
            "update cloud_project_budget_tabs",
        ),
    ],
)
def test_budget_desktop_operations_have_typed_postgres_transactions(
    operation: str,
    fetchones: list[dict[str, Any] | None],
    expected_sql: str,
) -> None:
    payload: dict[str, Any] = {"project_id": "p1"}
    if operation == "update_current":
        payload.update({"budget_amount": 120, "snapshot": {"rows": []}})
    if operation == "rename":
        payload.update({"new_project_id": "p2", "new_alias": "Beta"})
    cursor = _Cursor(fetchones=fetchones)

    asyncio.run(
        apply_typed_mutation(
            cursor,
            _body(operation, "project_budget_version", "p1", payload),
            USER,
        )
    )

    assert expected_sql in cursor.calls[-1][0].lower()
