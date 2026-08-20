from __future__ import annotations

import asyncio
from typing import Any

import pytest

from business_api import postgres_repository
from business_api.cost_code_projection_jobs import COST_CODE_SCAN_JOB_TYPE
from business_api.impact import ImpactGraph
from business_api.models import ImpactRule, MutationDryRunRequest, UserContext
from business_api.postgres_mutations import (
    MUTATION_HANDLERS,
    apply_typed_mutation,
    read_authoritative_mutation,
)
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.services.off_process_cost import payment_id_for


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
ADMIN = UserContext(user_id="admin-1", role="admin", project_ids=["p1", "p2"])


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
        ("upsert", "off_process_payment"),
        ("delete", "off_process_payment"),
        ("update_current", "project_budget_version"),
        ("hard_delete", "project_budget_version"),
        ("rename", "project_budget_version"),
    } <= set(MUTATION_HANDLERS)
    for operation in ("upsert", "delete", "restore"):
        impact = ImpactGraph().resolve(operation, "off_process_payment")
        assert impact.operation == operation
        assert impact.direct_tables == ["off_process_payments"]
        assert impact.compute_jobs == ["recalculate_project_rollups"]


def test_off_process_payment_mutation_uses_parent_authority_and_idempotency() -> None:
    body = _body(
        "upsert",
        "off_process_payment",
        "new",
        {
            "off_process_cost_id": "11111111-1111-1111-1111-111111111111",
            "amount": "1200",
            "paid_at": "2026-07-15",
            "payee": "Vendor",
            "idempotency_key": "payment-1",
        },
    )
    cursor = _Cursor(fetchones=[{"project_id": "p1"}, {"exists": 1}])

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    sql, params = cursor.calls[-1]
    assert "insert into cloud_off_process_payments" in sql.lower()
    assert "on conflict(org_id,off_process_cost_id,idempotency_key)" in sql.lower()
    assert params[0] == payment_id_for("11111111-1111-1111-1111-111111111111", "payment-1")
    assert params[2] == "11111111-1111-1111-1111-111111111111"
    assert params[3] == "1200"


def test_cell_state_mutation_quotes_postgres_column_identifier() -> None:
    cursor = _Cursor(
        fetchones=[
            {"project_id": "p1"},
            {"exists": 1},
            None,
        ]
    )
    body = _body(
        "upsert",
        "cell_state",
        "920001:include_in_dynamic",
        {
            "record_id": 920001,
            "column": "include_in_dynamic",
            "project_id": "p1",
            "field_key": "include_in_dynamic",
            "new_value": "yes",
        },
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    cell_sql = " ".join(sql for sql, _params in cursor.calls if "cell_state" in sql.lower())
    assert '"column"=%s' in cell_sql
    assert 'record_id,"column",value' in cell_sql
    assert 'on conflict(record_id,"column")' in cell_sql
    assert "sync_dirty" not in cell_sql
    assert "server_updated_at" not in cell_sql

    reread = _Cursor(fetchones=[{"record_id": 920001, "column": "include_in_dynamic"}])
    authoritative = asyncio.run(read_authoritative_mutation(reread, body, user=USER))
    assert authoritative["record_id"] == 920001
    assert 'and "column"=%s' in reread.calls[0][0]


def test_split_row_restore_is_identity_only_and_clears_tombstone() -> None:
    cursor = _Cursor(
        fetchones=[
            {"row_id": "split-1", "recognized_project_id": "p1", "is_deleted": 1},
            {"exists": 1},
        ]
    )
    body = _body(
        "restore",
        "split_row",
        "split-1",
        {"row_id": "split-1", "recognized_project_id": "p1"},
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    sql, params = cursor.calls[-1]
    assert "update split_rows set is_deleted=0,deleted_at=null" in sql.lower()
    assert params == ("local", "split-1")


def test_contract_project_edit_resolves_the_visible_project_name_to_internal_id() -> None:
    cursor = _Cursor(
        fetchones=[
            {"id": "contract-1", "project_id": "p1", "is_deleted": 0},
            {"exists": 1},
            {"exists": 1},
        ],
        fetchalls=[[{"project_id": "p2"}]],
    )
    body = _body(
        "upsert",
        "contract_ledger",
        "contract-1",
        {
            "id": "contract-1",
            "project_id": "p1",
            "field_key": "project_id",
            "new_value": "1049 Woodland AVE Menlo Park CA 95025",
        },
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    name_lookup = next(
        (sql, params)
        for sql, params in cursor.calls
        if "lower(btrim(project_name))" in sql.lower()
    )
    assert name_lookup[1] == ("local", "1049 Woodland AVE Menlo Park CA 95025")
    update_sql, update_params = cursor.calls[-1]
    assert "update cloud_contract_ledger set project_id=%s" in update_sql.lower()
    assert update_params[0] == "p2"


def test_project_mapping_job_scope_uses_authoritative_records_and_old_project_ids() -> None:
    cursor = _Cursor(
        fetchalls=[
            [
                {"source_key": "speed_lark", "record_key": "speed:1", "project_id": "old"},
                {"source_key": "ramp", "record_key": "ramp:2", "project_id": ""},
            ]
        ]
    )
    body = _body(
        "bind",
        "project_mapping",
        "Legacy Alpha",
        {"project_id": "new"},
    )
    authoritative = {
        "mapping": {"source_project_token": "Legacy Alpha", "project_id": "new"},
        "affected_sources": [
            {"source_key": "speed_lark", "record_key": "speed:1"},
            {"source_key": "ramp", "record_key": "ramp:2"},
        ],
    }

    project_ids, request_scope = asyncio.run(
        postgres_repository._derive_mutation_job_scope(
            cursor,
            body=body,
            authoritative=authoritative,
        )
    )

    assert project_ids == ["new", "old"]
    assert request_scope == {
        "source_records": [
            {"source_key": "ramp", "record_key": "ramp:2"},
            {"source_key": "speed_lark", "record_key": "speed:1"},
        ]
    }
    sql, params = cursor.calls[-1]
    assert "business_flow_projection_leaf_rows" in sql
    assert "unnest(%s::text[], %s::text[])" in sql
    assert params[-2:] == (["ramp", "speed_lark"], ["ramp:2", "speed:1"])


def test_project_master_job_scope_unions_existing_rows_and_current_tokens() -> None:
    cursor = _Cursor(
        fetchalls=[
            [{"source_key": "speed_lark", "record_key": "speed:old"}],
            [{"source_key": "ramp", "record_key": "ramp:new"}],
            [
                {
                    "source_key": "speed_lark",
                    "record_key": "speed:old",
                    "project_id": "project-1",
                },
                {
                    "source_key": "ramp",
                    "record_key": "ramp:new",
                    "project_id": "project-2",
                },
            ],
        ]
    )
    body = _body("upsert", "project_master", "project-1", {"field_key": "project_name"})
    authoritative = {
        "project_id": "project-1",
        "project_number": "P-001",
        "project_name": "Alpha Project",
    }

    project_ids, request_scope = asyncio.run(
        postgres_repository._derive_mutation_job_scope(
            cursor,
            body=body,
            authoritative=authoritative,
        )
    )

    assert project_ids == ["project-1", "project-2"]
    assert request_scope == {
        "source_records": [
            {"source_key": "ramp", "record_key": "ramp:new"},
            {"source_key": "speed_lark", "record_key": "speed:old"},
        ]
    }
    calls = [sql.lower() for sql, _params in cursor.calls]
    assert "recognized_project_id=%s" in calls[0]
    assert "regexp_split_to_table" in calls[1]
    assert cursor.calls[1][1] == (["alpha project"],)


@pytest.mark.parametrize("operation", ["import", "upsert", "delete", "restore"])
def test_cost_code_changes_queue_only_revision_fenced_background_scan(
    operation: str,
) -> None:
    impact = ImpactGraph().resolve(operation, "cost_code_dict")

    assert impact.compute_jobs == [COST_CODE_SCAN_JOB_TYPE]
    assert "rebuild_split_rows" not in impact.compute_jobs
    assert "recalculate_project_rollups" not in impact.compute_jobs


def test_cost_code_job_scope_freezes_dictionary_revision_hash_and_rules_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = _Cursor()
    body = _body("upsert", "cost_code_dict", "01-00-0010", {"new_value": "Framing"})

    async def snapshot(_cur: Any) -> dict[str, object]:
        assert _cur is cursor
        return {
            "revision": 17,
            "content_hash": "dict-hash-17",
            "rules_version": "split-engine-v1",
        }

    async def master_snapshot(_cur: Any) -> dict[str, object]:
        assert _cur is cursor
        return {"revision": 4, "content_hash": "master-hash-4"}

    monkeypatch.setattr(postgres_repository, "cost_code_dictionary_snapshot", snapshot)
    monkeypatch.setattr(
        postgres_repository,
        "flow_projection_authority_snapshot",
        master_snapshot,
    )

    project_ids, request_scope = asyncio.run(
        postgres_repository._derive_mutation_job_scope(
            cursor,
            body=body,
            authoritative={"code": "01-00-0010"},
        )
    )

    assert project_ids == []
    assert request_scope == {
        "cost_code_dictionary": {
            "revision": 17,
            "content_hash": "dict-hash-17",
            "rules_version": "split-engine-v1",
        },
        "flow_projection_authority": {
            "revision": 4,
            "content_hash": "master-hash-4",
        },
    }


@pytest.mark.parametrize(
    (
        "view_key",
        "native",
        "editable_field",
        "new_value",
        "fetchones",
        "fetchalls",
        "user",
        "expected_sql",
    ),
    [
        (
            "cost_code_dict",
            {"rows": [{"code": "CC-1", "description": "Old", "revision": 2}]},
            "ccd_desc",
            "New description",
            [{"code": "CC-1", "description": "Old"}],
            [],
            ADMIN,
            "update cloud_cost_code_dict set description=%s",
        ),
        (
            "worker_roster",
            {"rows": [{"id": "worker-1", "worker_name": "Ada", "labor_trade": "Old"}]},
            "wk_trade",
            "Electrician",
            [{"id": "worker-1", "worker_name": "Ada", "labor_trade": "Old"}],
            [],
            ADMIN,
            "update cloud_worker_master set labor_trade=%s",
        ),
        (
            "off_process_cost",
            {"rows": [{"id": "op-1", "project_id": "p1", "amount": "10"}]},
            "op_amount",
            "25",
            [{"id": "op-1", "project_id": "p1", "amount": "10"}, {"exists": 1}],
            [],
            USER,
            "update cloud_off_process_cost set amount=%s",
        ),
        (
            "flow",
            {
                "details": [
                    {
                        "row_id": "split-1",
                        "record_id": 7,
                        "recognized_project_id": "p1",
                        "split_amount": "10",
                    }
                ]
            },
            "split_amount",
            "30",
            [
                {
                    "row_id": "split-1",
                    "record_id": 7,
                    "recognized_project_id": "p1",
                    "split_amount": "10",
                },
                {"exists": 1},
            ],
            [],
            USER,
            "update split_rows set split_amount=%s",
        ),
        (
            "contract_ledger",
            {
                "contracts": [
                    {
                        "id": "contract-1",
                        "project_id": "p1",
                        "contract_amount": "40",
                    }
                ],
                "lines": [
                    {
                        "id": "line-1",
                        "contract_id": "contract-1",
                        "project_id": "p1",
                        "split_amount": "10",
                    }
                ],
            },
            "led_scope_split_amount",
            "40",
            [
                {
                    "id": "line-1",
                    "contract_id": "contract-1",
                    "project_id": "p1",
                    "split_amount": "10",
                },
                {"project_id": "p1"},
                {"exists": 1},
            ],
            [],
            USER,
            "update cloud_contract_ledger_lines set split_amount=%s",
        ),
        (
            "flow",
            {
                "details": [
                    {
                        "row_id": "split-2",
                        "record_id": 8,
                        "recognized_project_id": "p1",
                        "attributed_contract": ["contract-1"],
                    }
                ]
            },
            "attributed_contract",
            ["contract-2"],
            [{"exists": 1}],
            [[{"id": "contract-2"}]],
            USER,
            "insert into cloud_contract_row_overrides",
        ),
    ],
)
def test_snapshot_descriptor_new_value_updates_only_the_declared_field(
    view_key: str,
    native: dict[str, Any],
    editable_field: str,
    new_value: Any,
    fetchones: list[dict[str, Any] | None],
    fetchalls: list[list[dict[str, Any]]],
    user: UserContext,
    expected_sql: str,
) -> None:
    snapshot = normalize_runtime_snapshot(view_key, native)
    row = next(
        item
        for item in snapshot["rows"]
        if editable_field in item.get("field_mutations", {})
    )
    descriptor = row["field_mutations"][editable_field]
    assert descriptor["field_key"] == editable_field
    # Snapshot revisions are row authorities.  The descriptor must address
    # that same key or the repository will compare the published row revision
    # with an unrelated field revision and reject a valid UI edit with 409.
    assert descriptor["revision_scope"] == "row"
    body = MutationDryRunRequest(
        operation=descriptor["operation"],
        entity_type=descriptor["entity_type"],
        entity_id=descriptor["entity_id"],
        expected_revision=descriptor["expected_revision"],
        revision_scope=descriptor.get("revision_scope", "row"),
        field_key=descriptor["field_key"],
        payload={**descriptor["payload"], "new_value": new_value},
        client_mutation_id=f"descriptor-{view_key}-{editable_field}",
    )
    cursor = _Cursor(fetchones=fetchones, fetchalls=fetchalls)

    asyncio.run(apply_typed_mutation(cursor, body, user))

    sql, params = cursor.calls[-1]
    assert expected_sql in sql.lower()
    if editable_field != "attributed_contract":
        assert params[0] == new_value


def test_worker_recognized_name_preserves_text_raw_json_schema() -> None:
    snapshot = normalize_runtime_snapshot(
        "worker_roster",
        {
            "rows": [
                {
                    "id": "worker-1",
                    "worker_name": "Ada",
                    "recognized_name": "A. Lovelace",
                }
            ]
        },
    )
    descriptor = snapshot["rows"][0]["field_mutations"]["wk_recognized_name"]
    body = MutationDryRunRequest(
        operation=descriptor["operation"],
        entity_type=descriptor["entity_type"],
        entity_id=descriptor["entity_id"],
        expected_revision=descriptor["expected_revision"],
        revision_scope=descriptor["revision_scope"],
        field_key=descriptor["field_key"],
        payload={**descriptor["payload"], "new_value": "Ada L."},
        client_mutation_id="descriptor-worker-recognized-name",
    )
    cursor = _Cursor(fetchones=[{"id": "worker-1", "raw_json": "{}"}])

    asyncio.run(apply_typed_mutation(cursor, body, ADMIN))

    sql, params = cursor.calls[-1]
    assert "coalesce(nullif(raw_json,''),'{}')::jsonb" in sql.lower()
    assert ")::text" in sql.lower()
    assert params[0] == '"Ada L."'


def test_postgres_budget_rename_requires_target_revision_guard_before_connecting() -> None:
    body = _body(
        "rename",
        "project_budget_version",
        "p1",
        {"project_id": "p1", "new_project_id": "p2", "new_alias": "Beta"},
    )
    impact = ImpactRule(
        operation="rename",
        entity_type="project_budget_version",
        direct_tables=["cloud_project_budget_versions", "cloud_project_budget_tabs"],
        read_models=["project_budget"],
        compute_jobs=[],
        cache_scopes=["project_budget"],
    )

    with pytest.raises(ValueError, match="guard_revisions.*project_budget_version:p2"):
        asyncio.run(
            PostgresBusinessRepository("postgresql://must-not-connect").commit_mutation(
                body,
                user=USER,
                impact=impact,
                operation_id="operation-rename",
                diagnostics_id="diagnostics-rename",
            )
        )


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
