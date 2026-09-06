from __future__ import annotations

import asyncio
from typing import Any

import pytest

from business_api import postgres_repository
from business_api.cost_code_projection_jobs import COST_CODE_SCAN_JOB_TYPE
from business_api.impact import ImpactGraph
from business_api.models import ImpactRule, MutationDryRunRequest, UserContext
from business_api.permissions import ACTION_EDIT_CONTRACTS, mutation_action
from business_api.postgres_mutations import (
    MUTATION_HANDLERS,
    apply_typed_mutation,
    read_authoritative_mutation,
)
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow import ui_colors
from costflow.services.off_process_cost import payment_id_for
from costflow.services.runtime_presentation import (
    COST_CODE_BUDGET_SPAN_FIELDS,
    COST_CODE_FOOTER_FIELDS,
    COST_CODE_SHARED_COLUMNS,
)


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


class _AutomaticFlowLeafCursor:
    """Small PostgreSQL boundary double for first-edit materialization."""

    def __init__(self) -> None:
        self.projection_rows = [
            {
                "org_id": "local",
                "source_key": "speed_lark",
                "record_key": "record-auto-1",
                "record_id": 920101,
                "row_id": "auto-parent",
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "is_leaf": False,
                "project_name": "Raw Project",
                "cost_code": "Raw Cost",
                "recognized_project_id": "p1",
                "recognized_project_state": "confirmed",
                "recognized_project_name": "Alpha",
                "recognized_cost_code": "01-00-0000",
                "recognized_cost_code_state": "confirmed",
                "recognized_cost_code_desc": "General",
                "split_amount": 100,
                "split_basis": "source-calculated",
                "warning_flags": [],
                "is_user_modified": False,
                "output_revision": 41,
            },
            {
                "org_id": "local",
                "source_key": "speed_lark",
                "record_key": "record-auto-1",
                "record_id": 920101,
                "row_id": "auto-leaf-a",
                "parent_row_id": "auto-parent",
                "level": 2,
                "sort_order": 1,
                "is_leaf": True,
                "project_name": "Raw Project",
                "cost_code": "Raw Cost A",
                "recognized_project_id": "p1",
                "recognized_project_state": "confirmed",
                "recognized_project_name": "Alpha",
                "recognized_cost_code": "01-10-0010",
                "recognized_cost_code_state": "confirmed",
                "recognized_cost_code_desc": "Framing",
                "split_amount": 60,
                "split_basis": "source-calculated",
                "warning_flags": [],
                "is_user_modified": False,
                "output_revision": 41,
            },
            {
                "org_id": "local",
                "source_key": "speed_lark",
                "record_key": "record-auto-1",
                "record_id": 920101,
                "row_id": "auto-leaf-b",
                "parent_row_id": "auto-parent",
                "level": 2,
                "sort_order": 2,
                "is_leaf": True,
                "project_name": "Raw Project",
                "cost_code": "Raw Cost B",
                "recognized_project_id": "p1",
                "recognized_project_state": "confirmed",
                "recognized_project_name": "Alpha",
                "recognized_cost_code": "01-20-0010",
                "recognized_cost_code_state": "confirmed",
                "recognized_cost_code_desc": "Concrete",
                "split_amount": 40,
                "split_basis": "source-calculated",
                "warning_flags": ["source-note"],
                "is_user_modified": False,
                "output_revision": 41,
            },
        ]
        self.split_rows: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._result: list[dict[str, Any]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.lower().split())
        self.calls.append((" ".join(sql.split()), tuple(params)))
        self._result = []
        if "from split_rows" in normalized and "row_id=any" in normalized:
            requested = {str(value) for value in params[-1]}
            self._result = [
                dict(row)
                for row_id, row in sorted(self.split_rows.items())
                if row_id in requested
            ]
            return
        if "from split_rows" in normalized and "row_id=%s" in normalized:
            row_id = str(params[-1])
            row = self.split_rows.get(row_id)
            self._result = [dict(row)] if row is not None else []
            return
        if normalized.startswith("insert into split_rows"):
            for projection in self.projection_rows:
                self.split_rows.setdefault(
                    projection["row_id"],
                    {
                        **projection,
                        "warning_flags": projection["warning_flags"],
                        "revision": projection["output_revision"],
                        "is_deleted": 0,
                    },
                )
            return
        if "from business_flow_projection_leaf_rows" in normalized:
            if "leaf.row_id=%s" in normalized:
                row_id = str(params[1])
                allow_parent = len(params) > 2 and params[2]
                self._result = [
                    dict(row)
                    for row in self.projection_rows
                    if row["row_id"] == row_id and (allow_parent or row["is_leaf"])
                ]
                if "as authoritative_revision" in normalized:
                    for row in self._result:
                        row["revision"] = row["output_revision"]
                        row["authoritative_revision"] = row["output_revision"]
                return
            source_key = str(params[1])
            record_key = str(params[2])
            output_revision = int(params[4])
            self._result = [
                dict(row)
                for row in self.projection_rows
                if row["source_key"] == source_key
                and row["record_key"] == record_key
                and row["output_revision"] == output_revision
            ]
            return
        if normalized.startswith("update split_rows set split_amount=%s"):
            value, _org_id, row_id = params
            row = self.split_rows[str(row_id)]
            row["split_amount"] = value
            row["is_user_modified"] = 1
            row["revision"] += 1
            return
        if normalized.startswith("update split_rows set recognized_project_id=%s"):
            project_id, project_name, _org_id, row_id = params
            row = self.split_rows[str(row_id)]
            row["recognized_project_id"] = project_id
            row["recognized_project_name"] = project_name
            row["recognized_project_state"] = "user"
            row["is_user_modified"] = 1
            row["revision"] += 1
            return
        if normalized.startswith("update split_rows set recognized_cost_code=%s"):
            cost_code, description, _org_id, row_id = params
            row = self.split_rows[str(row_id)]
            row["recognized_cost_code"] = cost_code
            row["recognized_cost_code_desc"] = description
            row["recognized_cost_code_state"] = "user"
            row["is_user_modified"] = 1
            row["revision"] += 1
            return
        if "from cloud_cost_code_dict" in normalized:
            requested = str(params[-1])
            if requested.casefold() in {
                "02-20-0010",
                "02-20-0010 electrical",
            }:
                self._result = [
                    {"code": "02-20-0010", "description": "Electrical"}
                ]
            return
        if "from cloud_project_master" in normalized:
            if "lower(btrim(project_name))" in normalized:
                requested = str(params[-1])
                if requested.casefold() == "beta":
                    self._result = [{"project_id": "p2", "project_name": "Beta"}]
            else:
                self._result = [{"exists": 1}]

    async def fetchone(self) -> dict[str, Any] | None:
        return dict(self._result[0]) if self._result else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._result]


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
        ("upsert", "vendor_resolution_override"),
        ("upsert", "contract_vendor_resolution_override"),
        ("upsert", "flow_amount_override"),
        ("delete", "off_process_payment"),
        ("update_current", "project_budget_version"),
        ("hard_delete", "project_budget_version"),
        ("rename", "project_budget_version"),
    } <= set(MUTATION_HANDLERS)
    assert (
        mutation_action("upsert", "contract_vendor_resolution_override")
        == ACTION_EDIT_CONTRACTS
    )
    for operation in ("upsert", "delete", "restore"):
        impact = ImpactGraph().resolve(operation, "off_process_payment")
        assert impact.operation == operation
        assert impact.direct_tables == ["off_process_payments"]
        assert impact.compute_jobs == ["recalculate_project_rollups"]


def test_first_split_amount_edit_materializes_the_complete_automatic_flow_tree() -> None:
    cursor = _AutomaticFlowLeafCursor()
    body = MutationDryRunRequest(
        operation="update",
        entity_type="split_row",
        entity_id="auto-leaf-a",
        expected_revision=41,
        revision_scope="row",
        field_key="split_amount",
        payload={
            "row_id": "auto-leaf-a",
            "project_id": "p1",
            "field_key": "split_amount",
            "new_value": "55.50",
        },
        client_mutation_id="first-auto-split-amount",
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    authoritative_rows = {
        row_id: asyncio.run(
            read_authoritative_mutation(
                cursor,
                body.model_copy(update={"entity_id": row_id}),
                user=USER,
            )
        )
        for row_id in ("auto-parent", "auto-leaf-a", "auto-leaf-b")
    }
    assert set(authoritative_rows) == {"auto-parent", "auto-leaf-a", "auto-leaf-b"}
    assert authoritative_rows["auto-leaf-a"]["split_amount"] == "55.50"
    assert authoritative_rows["auto-leaf-a"]["revision"] == 42
    assert authoritative_rows["auto-leaf-b"]["split_amount"] == 40
    assert authoritative_rows["auto-leaf-b"]["warning_flags"] == ["source-note"]
    assert authoritative_rows["auto-parent"]["project_name"] == "Raw Project"


def test_first_recognized_project_edit_materializes_then_updates_only_target_leaf() -> None:
    cursor = _AutomaticFlowLeafCursor()
    body = MutationDryRunRequest(
        operation="update",
        entity_type="split_row",
        entity_id="auto-leaf-a",
        expected_revision=41,
        revision_scope="row",
        field_key="recognized_project_name",
        payload={
            "row_id": "auto-leaf-a",
            "project_id": "p1",
            "field_key": "recognized_project_name",
            "new_value": "Beta",
        },
        client_mutation_id="first-auto-project",
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    target = asyncio.run(read_authoritative_mutation(cursor, body, user=USER))
    sibling = asyncio.run(
        read_authoritative_mutation(
            cursor,
            body.model_copy(update={"entity_id": "auto-leaf-b"}),
            user=USER,
        )
    )
    assert (target["recognized_project_id"], target["recognized_project_name"]) == (
        "p2",
        "Beta",
    )
    assert target["recognized_project_state"] == "user"
    assert sibling["recognized_project_name"] == "Alpha"
    assert target["project_name"] == "Raw Project"


def test_first_recognized_cost_code_edit_materializes_then_preserves_source_code() -> None:
    cursor = _AutomaticFlowLeafCursor()
    body = MutationDryRunRequest(
        operation="update",
        entity_type="split_row",
        entity_id="auto-leaf-a",
        expected_revision=41,
        revision_scope="row",
        field_key="recognized_cost_code",
        payload={
            "row_id": "auto-leaf-a",
            "project_id": "p1",
            "field_key": "recognized_cost_code",
            "new_value": "02-20-0010 Electrical",
        },
        client_mutation_id="first-auto-cost-code",
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    target = asyncio.run(read_authoritative_mutation(cursor, body, user=USER))
    assert (
        target["recognized_cost_code"],
        target["recognized_cost_code_desc"],
        target["recognized_cost_code_state"],
    ) == ("02-20-0010", "Electrical", "user")
    assert target["cost_code"] == "Raw Cost A"


def test_automatic_leaf_reread_exposes_projection_revision_for_first_edit_occ() -> None:
    cursor = _AutomaticFlowLeafCursor()
    body = MutationDryRunRequest(
        operation="update",
        entity_type="split_row",
        entity_id="auto-leaf-a",
        expected_revision=41,
        revision_scope="row",
        field_key="split_amount",
        payload={"row_id": "auto-leaf-a", "field_key": "split_amount"},
        client_mutation_id="read-auto-leaf-occ",
    )

    authority = asyncio.run(read_authoritative_mutation(cursor, body, user=USER))

    assert authority["row_id"] == "auto-leaf-a"
    assert authority["revision"] == 41
    assert authority["authoritative_revision"] == 41
    assert cursor.split_rows == {}


def test_stale_first_edit_cannot_materialize_a_newer_automatic_flow_tree() -> None:
    cursor = _AutomaticFlowLeafCursor()
    body = MutationDryRunRequest(
        operation="update",
        entity_type="split_row",
        entity_id="auto-leaf-a",
        expected_revision=40,
        revision_scope="row",
        field_key="split_amount",
        payload={
            "row_id": "auto-leaf-a",
            "project_id": "p1",
            "field_key": "split_amount",
            "new_value": "55.50",
        },
        client_mutation_id="stale-auto-split-amount",
    )

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert rejected.value.status_code == 409
    assert rejected.value.code == "flow_projection_revision_conflict"
    assert cursor.split_rows == {}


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
            {"exists": 1},
            None,
        ],
        fetchalls=[[{"project_id": "p1"}]],
    )
    body = _body(
        "upsert",
        "cell_state",
        "920001:include_in_dynamic",
        {
            "record_id": 920001,
            "column": "include_in_dynamic",
            "project_id": "p1",
            "project_ids": ["p1"],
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


def test_flow_remark_empty_override_is_independent_from_source_transaction() -> None:
    cursor = _Cursor(
        fetchones=[{"exists": 1}, None],
        fetchalls=[[{"project_id": "p1"}]],
    )
    body = _body(
        "upsert",
        "cell_state",
        "920001:remark",
        {
            "record_id": 920001,
            "column": "remark",
            "project_id": "p1",
            "project_ids": ["p1"],
            "field_key": "remark",
            "new_value": "",
        },
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    writes = [
        (sql, params)
        for sql, params in cursor.calls
        if "insert into cell_state" in sql.lower()
    ]
    assert len(writes) == 1
    assert writes[0][1][1:4] == (920001, "remark", "")
    assert all("update source_transactions" not in sql.lower() for sql, _ in cursor.calls)


@pytest.mark.parametrize(
    ("column", "new_value"),
    [
        ("include_in_dynamic", "no"),
        ("remark", "Unassigned project note"),
    ],
)
def test_unrecognized_flow_cell_override_accepts_exact_empty_project_scope(
    column: str,
    new_value: str,
) -> None:
    cursor = _Cursor(
        fetchones=[None],
        fetchalls=[[{"project_id": ""}]],
    )
    body = _body(
        "upsert",
        "cell_state",
        f"920002:{column}",
        {
            "record_id": 920002,
            "column": column,
            "project_id": "",
            "project_ids": [],
            "field_key": column,
            "new_value": new_value,
        },
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    write = next(
        (sql, params)
        for sql, params in cursor.calls
        if "insert into cell_state" in sql.lower()
    )
    assert write[1][1:4] == (920002, column, new_value)
    assert all("cloud_project_master" not in sql.lower() for sql, _ in cursor.calls)


def test_cost_code_header_override_preserves_historical_descendant_rows() -> None:
    body = _body(
        "upsert",
        "cost_code_override",
        "p1:01-00-0000:unincurred",
        {
            "project_id": "p1",
            "cost_code": "01-00-0000",
            "field_key": "unincurred",
            "cost_code_level": 1,
            "new_value": "1,200.50",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"exists": 1},
            {"code": "01-00-0000", "description": "General", "level": 1},
        ],
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert not any(
        "update cloud_cost_code_overrides" in sql.lower()
        and "is_deleted=1" in sql.lower()
        for sql, _params in cursor.calls
    )
    write_params = next(
        params
        for sql, params in cursor.calls
        if "insert into cloud_cost_code_overrides" in sql.lower()
    )
    assert write_params[:5] == (
        "local",
        "p1",
        "01-00-0000",
        "unincurred",
        "1200.50",
    )
    assert ImpactGraph().resolve(
        "upsert", "cost_code_override"
    ).compute_jobs == ["recalculate_project_rollups"]

    reread = _Cursor(
        fetchones=[
            {
                "project_id": "p1",
                "cost_code": "01-00-0000",
                "field_key": "unincurred",
                "override_value": "1200.50",
                "revision": 1,
            }
        ]
    )
    authoritative = asyncio.run(read_authoritative_mutation(reread, body, user=USER))
    assert authoritative["override_value"] == "1200.50"


@pytest.mark.parametrize(
    ("cost_code", "level", "new_value", "stored_value", "is_deleted"),
    [
        ("01-10-0000", 2, "25", "25", False),
        ("01-10-0010", 3, "0", "0", False),
        ("01-20-0010", 3, "", "0", False),
    ],
)
def test_l2_l3_pending_override_mutations_persist_target_lock_state(
    cost_code: str,
    level: int,
    new_value: str,
    stored_value: str,
    is_deleted: bool,
) -> None:
    body = _body(
        "upsert",
        "cost_code_override",
        f"p1:{cost_code}:unincurred",
        {
            "project_id": "p1",
            "cost_code": cost_code,
            "field_key": "unincurred",
            "cost_code_level": level,
            "new_value": new_value,
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"exists": 1},
            {"code": cost_code, "description": "Framing", "level": level},
        ]
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    write_params = next(
        params
        for sql, params in cursor.calls
        if "insert into cloud_cost_code_overrides" in sql.lower()
    )
    assert write_params[:5] == (
        "local",
        "p1",
        cost_code,
        "unincurred",
        stored_value,
    )
    write_sql = next(
        sql.lower()
        for sql, _params in cursor.calls
        if "insert into cloud_cost_code_overrides" in sql.lower()
    )
    assert ("is_deleted=1" in write_sql) is is_deleted
    assert "cost_code like" not in write_sql


def test_non_header_pending_override_mutation_is_rejected() -> None:
    body = _body(
        "upsert",
        "cost_code_override",
        "p1:detail-row:unincurred",
        {
            "project_id": "p1",
            "cost_code": "detail-row",
            "field_key": "unincurred",
            "cost_code_level": 4,
            "new_value": "25",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"exists": 1},
            {"code": "detail-row", "description": "Flow detail", "level": 4},
        ]
    )

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert rejected.value.code == "unsupported_cost_code_level"
    assert not any(
        "insert into cloud_cost_code_overrides" in sql.lower()
        for sql, _params in cursor.calls
    )


@pytest.mark.parametrize("revision_scope", ["field", "collection"])
def test_cost_code_override_rejects_client_selected_revision_namespace(
    revision_scope: str,
) -> None:
    body = _body(
        "upsert",
        "cost_code_override",
        "p1:01-10-0000:unincurred",
        {
            "project_id": "p1",
            "cost_code": "01-10-0000",
            "field_key": "unincurred",
            "cost_code_level": 2,
            "new_value": "25",
        },
    ).model_copy(
        update={"revision_scope": revision_scope, "field_key": "attacker-key"}
    )

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(_Cursor(), body, USER))

    assert rejected.value.code == "invalid_revision_contract"


def test_cost_code_override_requires_payload_identity_and_canonical_project_access() -> None:
    missing_identity = _body(
        "upsert",
        "cost_code_override",
        "p1:01-10-0000:unincurred",
        {
            "project_id": "p1",
            "field_key": "unincurred",
            "cost_code_level": 2,
            "new_value": "25",
        },
    )
    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(_Cursor(), missing_identity, USER))
    assert rejected.value.code == "missing_identity"

    cross_project = missing_identity.model_copy(
        update={
            "entity_id": "p3:01-10-0000:unincurred",
            "payload": {
                "project_id": "p3",
                "cost_code": "01-10-0000",
                "field_key": "unincurred",
                "cost_code_level": 2,
                "new_value": "25",
            },
        }
    )
    cursor = _Cursor()
    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(cursor, cross_project, USER))
    assert rejected.value.status_code == 403
    assert rejected.value.code == "project_access_denied"
    assert cursor.calls == []


def test_cost_code_override_rejects_unquantizable_amount_before_write() -> None:
    body = _body(
        "upsert",
        "cost_code_override",
        "p1:01-10-0000:unincurred",
        {
            "project_id": "p1",
            "cost_code": "01-10-0000",
            "field_key": "unincurred",
            "cost_code_level": 2,
            "new_value": "1e100",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"exists": 1},
            {"code": "01-10-0000", "description": "Framing", "level": 2},
        ]
    )

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert rejected.value.code == "invalid_amount"
    assert "two-decimal storage boundary" in rejected.value.message
    assert not any(
        "insert into cloud_cost_code_overrides" in sql.lower()
        for sql, _params in cursor.calls
    )


def test_record_level_dynamic_override_requires_every_split_project() -> None:
    body = _body(
        "upsert",
        "cell_state",
        "920001:include_in_dynamic",
        {
            "record_id": 920001,
            "column": "include_in_dynamic",
            "project_id": "p1",
            "project_ids": ["p1", "p2"],
            "field_key": "include_in_dynamic",
            "new_value": "yes",
        },
    )
    cursor = _Cursor(
        fetchones=[{"exists": 1}, {"exists": 1}, None],
        fetchalls=[[{"project_id": "p1"}, {"project_id": "p2"}]],
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert any("insert into cell_state" in sql.lower() for sql, _ in cursor.calls)
    assert sum("from cloud_project_master" in sql.lower() for sql, _ in cursor.calls) == 2


def test_record_level_dynamic_override_rejects_omitted_split_project() -> None:
    body = _body(
        "upsert",
        "cell_state",
        "920001:include_in_dynamic",
        {
            "record_id": 920001,
            "column": "include_in_dynamic",
            "project_id": "p1",
            "project_ids": ["p1"],
            "field_key": "include_in_dynamic",
            "new_value": "yes",
        },
    )
    cursor = _Cursor(
        fetchalls=[[{"project_id": "p1"}, {"project_id": "p2"}]],
    )

    with pytest.raises(Exception) as exc_info:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert getattr(exc_info.value, "status_code", 0) == 409
    assert getattr(exc_info.value, "code", "") == "flow_project_scope_changed"
    assert all("insert into cell_state" not in sql.lower() for sql, _ in cursor.calls)


def test_split_row_restore_is_identity_only_and_clears_tombstone() -> None:
    cursor = _Cursor(
        fetchones=[
            {"row_id": "split-1", "record_id": 7, "recognized_project_id": "p1", "is_deleted": 1},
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

    sql, params = next(call for call in cursor.calls if "update split_rows set is_deleted=0" in call[0])
    assert "update split_rows set is_deleted=0,deleted_at=null" in sql.lower()
    assert params == ("local", "split-1")
    assert cursor.calls[-1][1] == ("split_structure:local:7",)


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

    assert impact.compute_jobs == [COST_CODE_SCAN_JOB_TYPE, "recalculate_project_rollups"]
    assert "rebuild_split_rows" not in impact.compute_jobs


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
            [[{"current_project_id": "p1", "split_deleted": 0}], [{"id": "contract-2"}]],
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


def test_flow_snapshot_never_publishes_split_basis_as_editable() -> None:
    snapshot = normalize_runtime_snapshot(
        "flow",
        {
            "details": [
                {
                    "row_id": "split-locked-basis",
                    "record_id": 8,
                    "recognized_project_id": "p1",
                    "split_basis": "source-calculated",
                }
            ]
        },
    )

    row = snapshot["rows"][0]
    assert "split_basis" not in row["editable_fields"]
    assert "split_basis" not in row["field_mutations"]


def test_flow_snapshot_edits_recognition_fields_without_exposing_source_fields() -> None:
    snapshot = normalize_runtime_snapshot(
        "flow",
        {
            "details": [
                {
                    "row_id": "split-recognition",
                    "record_id": 81,
                    "recognized_project_id": "p1",
                    "project_ids": ["p1", "p2"],
                    "recognized_project_name": "Alpha",
                    "recognized_cost_code": "01-00-0010",
                    "recognized_vendor_id": "vendor-1",
                    "recognized_vendor_name": "Vendor One",
                    "project_name": "Raw Project Token",
                    "cost_code": "99-99-9999",
                    "payer": "Raw Payer",
                    "payee": "Raw Payee",
                    "split_amount": "25.00",
                    "split_basis": "source-calculated",
                    "row_revision": 5,
                    "vendor_override_revision": 3,
                    "flow_amount": "100.00",
                    "flow_amount_override_revision": 4,
                    "remark": "Source-visible note",
                    "remark_state_revision": 6,
                }
            ]
        },
    )

    row = snapshot["rows"][0]
    mutations = row["field_mutations"]
    assert {"project_name", "sw_cost_code", "payer", "payee", "split_basis"}.isdisjoint(
        mutations
    )
    assert {
        "recognized_project_name",
        "recognized_cost_code",
        "recognized_vendor_name",
        "split_amount",
        "flow_amount",
        "include_in_dynamic",
        "remark",
    } <= set(mutations)
    assert mutations["recognized_project_name"]["entity_type"] == "split_row"
    assert mutations["recognized_project_name"]["payload"]["field_key"] == (
        "recognized_project_name"
    )
    assert mutations["recognized_cost_code"]["entity_type"] == "split_row"
    assert mutations["recognized_vendor_name"]["entity_type"] == (
        "vendor_resolution_override"
    )
    assert mutations["recognized_vendor_name"]["expected_revision"] == 3
    assert mutations["flow_amount"]["entity_type"] == "flow_amount_override"
    assert mutations["flow_amount"]["payload"]["field_key"] == "amount"
    assert mutations["flow_amount"]["expected_revision"] == 4
    assert mutations["flow_amount"]["payload"]["project_ids"] == ["p1", "p2"]
    assert mutations["include_in_dynamic"]["payload"]["project_ids"] == ["p1", "p2"]
    assert mutations["remark"]["entity_type"] == "cell_state"
    assert mutations["remark"]["entity_id"] == "81:remark"
    assert mutations["remark"]["expected_revision"] == 6
    assert mutations["remark"]["payload"] == {
        "record_id": 81,
        "column": "remark",
        "project_id": "p1",
        "project_ids": ["p1", "p2"],
    }
    assert mutations["recognized_vendor_name"]["payload"]["project_ids"] == [
        "p1",
        "p2",
    ]
    assert ImpactGraph().resolve("update", "split_row").compute_jobs == [
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ]


def test_cost_code_header_override_descriptors_require_one_project_scope() -> None:
    header = {
        "row_key": "scope:01",
        "values": {
            "row_kind": "header",
            "parent_row_key": "",
            "row_id": "cc-01",
            "record_id": 0,
            "source_key": "",
            "record_key": "",
            "level": 0,
            "is_group": True,
            "merge_group": "cc-01",
            "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
            "span_overrides": {
                field: "bgcc-01" for field in COST_CODE_BUDGET_SPAN_FIELDS
            },
            "default_collapsed": False,
            "footer_own": {field: 0 for field in COST_CODE_FOOTER_FIELDS},
            "scope_cost_code": "01",
            "cost_code_description": "Framing",
            "cost_code_level": 1,
            "subject_incurred_dynamic_cost": "50.00",
            "subject_unincurred_dynamic_cost": "10.00",
            "subject_unincurred_remark": "Waiting for invoice",
            "cost_code_override_revisions": {
                "incurred": 3,
                "unincurred": 4,
                "unincurred_remark": 5,
            },
        },
    }
    single = normalize_runtime_snapshot(
        "cost_code",
        {"project_ids": ["p1"], "rows": [header]},
    )["rows"][0]

    descriptors = single["field_mutations"]
    assert set(descriptors) == {
        "subject_unincurred_dynamic_cost",
        "subject_unincurred_remark",
    }
    assert {
        field: descriptor["expected_revision"]
        for field, descriptor in descriptors.items()
    } == {
        "subject_unincurred_dynamic_cost": 4,
        "subject_unincurred_remark": 5,
    }
    assert {
        field: descriptor["field_key"] for field, descriptor in descriptors.items()
    } == {
        "subject_unincurred_dynamic_cost": "subject_unincurred_dynamic_cost",
        "subject_unincurred_remark": "subject_unincurred_remark",
    }
    assert descriptors["subject_unincurred_dynamic_cost"]["payload"] == {
        "project_id": "p1",
        "cost_code": "01",
        "field_key": "unincurred",
        "cost_code_level": 1,
    }
    assert all(
        descriptor["entity_type"] == "cost_code_override"
        and descriptor["entity_id"].startswith("p1:01:")
        for descriptor in descriptors.values()
    )
    from costflow.services.cloud_runtime import _validate_cloud_ui_row

    _validate_cloud_ui_row(single)

    combined = normalize_runtime_snapshot(
        "cost_code",
        {"project_ids": ["p1", "p2"], "rows": [header]},
    )["rows"][0]
    assert combined["field_mutations"] == {}
    assert combined["editable_fields"] == []

    level_two_header = {
        **header,
        "values": {
            **header["values"],
            "scope_cost_code": "01-10-0000",
            "cost_code_level": 2,
        },
    }
    level_two = normalize_runtime_snapshot(
        "cost_code",
        {"project_ids": ["p1"], "rows": [level_two_header]},
    )["rows"][0]
    assert set(level_two["field_mutations"]) == {
        "subject_unincurred_dynamic_cost",
        "subject_unincurred_remark",
    }
    assert level_two["field_mutations"]["subject_unincurred_dynamic_cost"][
        "payload"
    ]["cost_code_level"] == 2

    level_three_header = {
        **header,
        "values": {
            **header["values"],
            "scope_cost_code": "01-10-0010",
            "cost_code_level": 3,
        },
    }
    level_three = normalize_runtime_snapshot(
        "cost_code",
        {"project_ids": ["p1"], "rows": [level_three_header]},
    )["rows"][0]
    assert set(level_three["field_mutations"]) == {
        "subject_unincurred_dynamic_cost",
        "subject_unincurred_remark",
    }
    assert level_three["field_mutations"]["subject_unincurred_dynamic_cost"][
        "payload"
    ]["cost_code_level"] == 3


def test_cost_summary_does_not_expose_project_pending_amount_mutation() -> None:
    row = {
        "row_key": "p1",
        "values": {
            "summary_project_id": "p1",
            "summary_pending_cost": 75,
            "summary_pending_cost_note": "Forecast note",
        },
    }

    normalized = normalize_runtime_snapshot(
        "cost_summary",
        {"rows": [row], "entity_revisions": {"p1:override_pending_cost_note": 8}},
    )["rows"][0]

    assert "summary_pending_cost" not in normalized["field_mutations"]
    assert normalized["field_mutations"]["summary_pending_cost_note"]["field_key"] == (
        "summary_pending_cost_note"
    )


@pytest.mark.parametrize(
    ("entity_type", "entity_id", "payload", "expected_code"),
    [
        (
            "cost_code_override",
            "p1:01-00-0000:incurred",
            {
                "project_id": "p1",
                "cost_code": "01-00-0000",
                "field_key": "incurred",
                "cost_code_level": 1,
                "new_value": "10",
            },
            "unsupported_field",
        ),
        (
            "project_cost_override",
            "p1:override_pending_cost",
            {
                "project_id": "p1",
                "field_key": "override_pending_cost",
                "new_value": "10",
            },
            "unsupported_field",
        ),
    ],
)
def test_derived_financial_amount_mutations_are_rejected(
    entity_type: str,
    entity_id: str,
    payload: dict[str, object],
    expected_code: str,
) -> None:
    body = _body("upsert", entity_type, entity_id, payload)

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(_Cursor(), body, USER))

    assert rejected.value.code == expected_code


def test_split_recognition_mutations_update_only_recognized_columns() -> None:
    project_body = _body(
        "update",
        "split_row",
        "split-recognition",
        {
            "row_id": "split-recognition",
            "field_key": "recognized_project_name",
            "new_value": "Project Two",
        },
    )
    project_cursor = _Cursor(
        fetchones=[
            {"row_id": "split-recognition", "recognized_project_id": "", "is_deleted": 0},
            {"exists": 1},
        ],
        fetchalls=[[{"project_id": "p2", "project_name": "Project Two"}]],
    )

    asyncio.run(apply_typed_mutation(project_cursor, project_body, USER))

    project_sql, project_params = project_cursor.calls[-1]
    assert "set recognized_project_id=%s" in project_sql.lower()
    assert "recognized_project_state='user'" in project_sql.lower()
    assert "project_name=%s" not in project_sql.lower().replace(
        "recognized_project_name=%s", ""
    )
    assert project_params[:2] == ("p2", "Project Two")

    cost_body = _body(
        "update",
        "split_row",
        "split-recognition",
        {
            "row_id": "split-recognition",
            "field_key": "recognized_cost_code",
            "new_value": "01-00-0010 Framing Labor",
        },
    )
    cost_cursor = _Cursor(
        fetchones=[
            {"row_id": "split-recognition", "recognized_project_id": "", "is_deleted": 0}
        ],
        fetchalls=[[{"code": "01-00-0010", "description": "Framing Labor"}]],
    )

    asyncio.run(apply_typed_mutation(cost_cursor, cost_body, USER))

    cost_sql, cost_params = cost_cursor.calls[-1]
    assert "set recognized_cost_code=%s" in cost_sql.lower()
    assert "recognized_cost_code_state='user'" in cost_sql.lower()
    assert cost_params[:2] == ("01-00-0010", "Framing Labor")


@pytest.mark.parametrize("field_key", ["project_name", "cost_code", "split_basis"])
def test_split_mutation_rejects_source_authority_fields(field_key: str) -> None:
    body = _body(
        "update",
        "split_row",
        "split-source-locked",
        {
            "row_id": "split-source-locked",
            "field_key": field_key,
            "new_value": "tampered",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {
                "row_id": "split-source-locked",
                "recognized_project_id": "p1",
                "is_deleted": 0,
            },
            {"exists": 1},
        ]
    )

    with pytest.raises(Exception) as exc_info:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert getattr(exc_info.value, "code", "") == "unsupported_field"
    assert all("update split_rows set" not in sql.lower() for sql, _params in cursor.calls)


def test_vendor_resolution_override_persists_master_name_without_vendor_number() -> None:
    body = _body(
        "upsert",
        "vendor_resolution_override",
        "81",
        {
            "record_id": 81,
            "source_key": "speed",
            "record_key": "speed:81",
            "project_ids": ["p1"],
            "field_key": "recognized_vendor_name",
            "new_value": "Vendor One",
        },
    )
    cursor = _Cursor(
        fetchones=[{"exists": 1}],
        fetchalls=[
            [[{"vendor_id": "vendor-1", "vendor_name": "Vendor One"}]][0],
            [
                {
                    "source_key": "speed",
                    "record_key": "speed:81",
                    "project_id": "p1",
                }
            ],
        ],
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    writes = [
        params
        for sql, params in cursor.calls
        if "insert into cell_state" in sql.lower()
    ]
    assert [params[2:4] for params in writes] == [
        ("recognized_vendor_id", "vendor-1"),
        ("recognized_vendor_name", "Vendor One"),
    ]
    assert all("VEN-" not in str(params) for params in writes)
    impact = ImpactGraph().resolve("upsert", "vendor_resolution_override")
    assert impact.compute_jobs == [
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ]


def test_vendor_resolution_override_rejects_omitted_split_project() -> None:
    body = _body(
        "upsert",
        "vendor_resolution_override",
        "81",
        {
            "record_id": 81,
            "source_key": "speed",
            "record_key": "speed:81",
            "project_ids": ["p1"],
            "field_key": "recognized_vendor_name",
            "new_value": "Vendor One",
        },
    )
    cursor = _Cursor(
        fetchalls=[
            [{"vendor_id": "vendor-1", "vendor_name": "Vendor One"}],
            [
                {"source_key": "speed", "record_key": "speed:81", "project_id": "p1"},
                {"source_key": "speed", "record_key": "speed:81", "project_id": "p2"},
            ],
        ],
    )

    with pytest.raises(MutationRejected) as exc_info:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "flow_project_scope_changed"
    assert all("insert into cell_state" not in sql.lower() for sql, _ in cursor.calls)


def test_contract_vendor_override_persists_master_identity_without_rewriting_contract_name() -> None:
    body = _body(
        "upsert",
        "contract_vendor_resolution_override",
        "contract-1",
        {
            "contract_id": "contract-1",
            "project_ids": ["p1", "p2"],
            "field_key": "recognized_vendor_name",
            "new_value": "Cailong Li",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"id": "contract-1", "project_id": "p1", "vendor_name": "Raw Supplier"},
            {"exists": 1},
            {"exists": 1},
        ],
        fetchalls=[
            [{"project_id": "p1"}, {"project_id": "p2"}],
            [{"vendor_id": "vendor-uid-1", "vendor_name": "Cailong Li"}],
        ],
    )

    asyncio.run(apply_typed_mutation(cursor, body, USER))

    writes = [
        (sql, params)
        for sql, params in cursor.calls
        if "insert into cloud_custom_cell_values" in sql.lower()
    ]
    assert len(writes) == 1
    assert writes[0][1][1:5] == (
        "contract_ledger",
        "contract-1",
        "recognized_vendor_id",
        "vendor-uid-1",
    )
    assert all("update cloud_contract_ledger set vendor_name" not in sql.lower() for sql, _ in cursor.calls)
    assert all("VEN-" not in str(params) for _sql, params in writes)
    impact = ImpactGraph().resolve("upsert", "contract_vendor_resolution_override")
    assert impact.compute_jobs == [
        "rebuild_split_rows",
        "recalculate_contract_rollups",
        "recalculate_project_rollups",
    ]
    assert "split_rows" in impact.read_models
    assert {"source", "project", "contract", "vendor"} <= set(
        impact.cache_scopes
    )


def test_contract_vendor_override_rejects_omitted_authoritative_project_scope() -> None:
    body = _body(
        "upsert",
        "contract_vendor_resolution_override",
        "contract-1",
        {
            "contract_id": "contract-1",
            # A caller with p1 access must not hide the contract's p2 line.
            "project_id": "p1",
            "project_ids": ["p1"],
            "field_key": "recognized_vendor_name",
            "new_value": "Cailong Li",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"id": "contract-1", "project_id": "p1", "vendor_name": "Raw Supplier"},
        ],
        fetchalls=[
            [{"project_id": "p1"}, {"project_id": "p2"}],
        ],
    )

    with pytest.raises(Exception) as exc_info:
        asyncio.run(apply_typed_mutation(cursor, body, USER))

    assert getattr(exc_info.value, "status_code", 0) == 409
    assert getattr(exc_info.value, "code", "") == "contract_project_scope_changed"
    assert all(
        "insert into cloud_custom_cell_values" not in sql.lower()
        for sql, _params in cursor.calls
    )


def test_contract_vendor_override_job_scope_uses_committed_contract_projects() -> None:
    body = _body(
        "upsert",
        "contract_vendor_resolution_override",
        "contract-1",
        {
            "contract_id": "contract-1",
            # A stale client only knew p1 when it opened the snapshot.
            "project_ids": ["p1"],
            "field_key": "recognized_vendor_name",
        },
    )

    project_ids, request_scope = asyncio.run(
        postgres_repository._derive_mutation_job_scope(
            _Cursor(),
            body=body,
            authoritative={"project_ids": ["p1", "p2"]},
        )
    )

    assert project_ids == ["p1", "p2"]
    assert request_scope == {}


def test_contract_snapshot_exposes_recognized_vendor_override_as_editable_typed_field() -> None:
    snapshot = normalize_runtime_snapshot(
        "contract_ledger",
        {
            "contracts": [
                {
                    "id": "contract-1",
                    "project_id": "p1",
                    "project_ids": ["p1", "p2"],
                    "vendor_name": "Raw Supplier",
                    "recognized_vendor_name": "Cailong Li",
                    "recognized_vendor_id": "vendor-uid-1",
                    "recognized_vendor_state": "user",
                    "contract_vendor_override_revision": 4,
                    "revision": 8,
                }
            ],
            "lines": [],
        },
    )

    row = snapshot["rows"][0]
    assert "led_recognized_vendor" in row["editable_fields"]
    descriptor = row["field_mutations"]["led_recognized_vendor"]
    assert descriptor["entity_type"] == "contract_vendor_resolution_override"
    assert descriptor["expected_revision"] == 4
    assert descriptor["payload"]["field_key"] == "recognized_vendor_name"
    assert descriptor["payload"]["project_ids"] == ["p1", "p2"]


def test_contract_snapshot_keeps_unmatched_source_supplier_visible_and_yellow() -> None:
    from costflow import ui_colors

    snapshot = normalize_runtime_snapshot(
        "contract_ledger",
        {
            "contracts": [
                {
                    "id": "contract-unmatched",
                    "vendor_name": "ABC",
                    "recognized_vendor_name": "ABC",
                    "recognized_vendor_id": "",
                    "recognized_vendor_state": "unmatched",
                    "revision": 2,
                }
            ],
            "lines": [],
        },
    )

    row = snapshot["rows"][0]
    assert row["values"]["led_vendor_name"] == "ABC"
    assert row["values"]["led_recognized_vendor"] == "ABC"
    assert row["cell_backgrounds"]["led_recognized_vendor"] == (
        ui_colors.RECOGNITION_UNMATCHED
    )


def test_flow_amount_override_is_admin_only_and_never_rewrites_source_amount() -> None:
    body = _body(
        "upsert",
        "flow_amount_override",
        "81",
        {
            "record_id": 81,
            "source_key": "speed",
            "record_key": "speed:81",
            "project_ids": ["p1"],
            "field_key": "amount",
            "new_value": "1,250.50",
        },
    )
    with pytest.raises(Exception) as exc_info:
        asyncio.run(apply_typed_mutation(_Cursor(), body, USER))
    assert getattr(exc_info.value, "status_code", 0) == 403

    cursor = _Cursor(
        fetchones=[{"exists": 1}],
        fetchalls=[
            [
                {
                    "source_key": "speed",
                    "record_key": "speed:81",
                    "project_id": "p1",
                }
            ]
        ],
    )
    asyncio.run(apply_typed_mutation(cursor, body, ADMIN))

    writes = [
        (sql, params)
        for sql, params in cursor.calls
        if "insert into cell_state" in sql.lower()
    ]
    assert len(writes) == 1
    assert writes[0][1][2] == "1250.50"
    assert all("update source_transactions" not in sql.lower() for sql, _ in cursor.calls)
    impact = ImpactGraph().resolve("upsert", "flow_amount_override")
    assert impact.compute_jobs == [
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ]


@pytest.mark.parametrize("revision_scope", ["field", "collection"])
def test_flow_amount_override_rejects_client_selected_revision_namespace(
    revision_scope: str,
) -> None:
    body = _body(
        "upsert",
        "flow_amount_override",
        "81",
        {
            "record_id": 81,
            "source_key": "speed",
            "record_key": "speed:81",
            "project_ids": ["p1"],
            "field_key": "amount",
            "new_value": "1250.50",
        },
    ).model_copy(
        update={"revision_scope": revision_scope, "field_key": "attacker-key"}
    )

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(_Cursor(), body, ADMIN))

    assert rejected.value.code == "invalid_revision_contract"


def test_flow_amount_override_requires_complete_identity_and_safe_decimal() -> None:
    payload = {
        "record_id": 81,
        "source_key": "speed",
        "record_key": "speed:81",
        "project_ids": ["p1"],
        "field_key": "amount",
        "new_value": "1250.50",
    }
    missing_identity = _body(
        "upsert",
        "flow_amount_override",
        "81",
        {key: value for key, value in payload.items() if key != "source_key"},
    )
    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(_Cursor(), missing_identity, ADMIN))
    assert rejected.value.code == "missing_identity"

    unquantizable = _body(
        "upsert",
        "flow_amount_override",
        "81",
        payload | {"new_value": "-1e100"},
    )
    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(apply_typed_mutation(_Cursor(), unquantizable, ADMIN))
    assert rejected.value.code == "invalid_amount"
    assert "two-decimal storage boundary" in rejected.value.message


def test_flow_amount_override_rejects_omitted_split_project() -> None:
    body = _body(
        "upsert",
        "flow_amount_override",
        "81",
        {
            "record_id": 81,
            "source_key": "speed",
            "record_key": "speed:81",
            "project_ids": ["p1"],
            "field_key": "amount",
            "new_value": "1250.50",
        },
    )
    cursor = _Cursor(
        fetchalls=[
            [
                {"source_key": "speed", "record_key": "speed:81", "project_id": "p1"},
                {"source_key": "speed", "record_key": "speed:81", "project_id": "p2"},
            ]
        ],
    )

    with pytest.raises(MutationRejected) as exc_info:
        asyncio.run(apply_typed_mutation(cursor, body, ADMIN))

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "flow_project_scope_changed"
    assert all("insert into cell_state" not in sql.lower() for sql, _ in cursor.calls)


def test_flow_amount_override_job_scope_covers_every_leaf_project() -> None:
    body = _body(
        "upsert",
        "flow_amount_override",
        "81",
        {"record_id": 81, "project_id": "p1"},
    )
    project_ids, request_scope = asyncio.run(
        postgres_repository._derive_mutation_job_scope(
            _Cursor(),
            body=body,
            authoritative={
                "source_records": [
                    {"source_key": "speed", "record_key": "speed:81"}
                ],
                "project_ids": ["p1", "p2"],
            },
        )
    )
    assert project_ids == ["p1", "p2"]
    assert request_scope == {
        "source_records": [{"source_key": "speed", "record_key": "speed:81"}]
    }


def test_split_mutation_job_scope_keeps_old_and_new_projects_on_same_source_record() -> None:
    body = _body(
        "update",
        "split_row",
        "split-moved",
        {"row_id": "split-moved", "project_id": "p1"},
    )
    cursor = _Cursor(
        fetchalls=[
            [
                {
                    "source_key": "payment_lark",
                    "record_key": "payment:42",
                    "project_id": "p1",
                }
            ]
        ]
    )

    project_ids, request_scope = asyncio.run(
        postgres_repository._derive_mutation_job_scope(
            cursor,
            body=body,
            authoritative={"recognized_project_id": "p2"},
        )
    )

    assert project_ids == ["p1", "p2"]
    assert request_scope == {
        "source_records": [
            {"source_key": "payment_lark", "record_key": "payment:42"}
        ]
    }


def test_worker_recognized_name_persists_unique_authoritative_supplier_name() -> None:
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
        payload={**descriptor["payload"], "new_value": "Cailong Li"},
        client_mutation_id="descriptor-worker-recognized-name",
    )
    cursor = _Cursor(
        fetchones=[{"id": "worker-1", "raw_json": "{}"}],
        fetchalls=[
            [
                {
                    "vendor_id": "vendor-cailong",
                    "vendor_name": "Cailong Li",
                }
            ]
        ],
    )

    asyncio.run(apply_typed_mutation(cursor, body, ADMIN))

    sql, params = cursor.calls[-1]
    assert "coalesce(nullif(raw_json,''),'{}')::jsonb" in sql.lower()
    assert ")::text" in sql.lower()
    assert params[0] == '"Cailong Li"'


def test_worker_recognized_name_rejects_non_supplier_text() -> None:
    body = _body(
        "upsert",
        "worker_master",
        "worker-1",
        {
            "id": "worker-1",
            "field_key": "recognized_name",
            "new_value": "Not In Supplier Master",
        },
    )
    cursor = _Cursor(
        fetchones=[{"id": "worker-1", "raw_json": "{}"}],
        fetchalls=[[]],
    )

    with pytest.raises(MutationRejected, match="supplier name is not authoritative"):
        asyncio.run(apply_typed_mutation(cursor, body, ADMIN))


def test_worker_recognized_name_rejects_duplicate_supplier_name() -> None:
    body = _body(
        "upsert",
        "worker_master",
        "worker-1",
        {
            "id": "worker-1",
            "field_key": "recognized_name",
            "new_value": "Duplicate Supplier",
        },
    )
    cursor = _Cursor(
        fetchones=[{"id": "worker-1", "raw_json": "{}"}],
        fetchalls=[
            [
                {"vendor_id": "vendor-1", "vendor_name": "Duplicate Supplier"},
                {"vendor_id": "vendor-2", "vendor_name": "Duplicate Supplier"},
            ]
        ],
    )

    with pytest.raises(MutationRejected, match="supplier name is ambiguous"):
        asyncio.run(apply_typed_mutation(cursor, body, ADMIN))


def test_unmatched_worker_recognized_name_keeps_source_name_and_is_yellow() -> None:
    snapshot = normalize_runtime_snapshot(
        "worker_roster",
        {
            "rows": [
                {
                    "id": "worker-unknown",
                    "worker_name": "Original Worker Name",
                    "recognized_name": "",
                }
            ]
        },
    )

    row = snapshot["rows"][0]
    assert row["values"]["wk_recognized_name"] == "Original Worker Name"
    assert (
        row["cell_backgrounds"]["wk_recognized_name"]
        == ui_colors.RECOGNITION_UNMATCHED
    )


def test_worker_cost_code_update_accepts_combined_display_but_stores_bare_code() -> None:
    body = _body(
        "upsert",
        "worker_master",
        "worker-1",
        {
            "id": "worker-1",
            "field_key": "scope_cost_code",
            "new_value": "01-00-0020 Framing Material",
        },
    )
    cursor = _Cursor(
        fetchones=[{"id": "worker-1", "scope_cost_code": ""}],
        fetchalls=[
            [
                {
                    "code": "01-00-0020",
                    "description": "Framing Material",
                }
            ]
        ],
    )

    asyncio.run(apply_typed_mutation(cursor, body, ADMIN))

    sql, params = cursor.calls[-1]
    assert "update cloud_worker_master set scope_cost_code=%s" in sql.lower()
    assert params[0] == "01-00-0020"


def test_contract_line_cost_code_update_rejects_dictionary_external_value() -> None:
    body = _body(
        "upsert",
        "contract_ledger_line",
        "line-1",
        {
            "id": "line-1",
            "contract_id": "contract-1",
            "field_key": "scope_cost_code",
            "new_value": "99-99-9999 Unknown",
        },
    )
    cursor = _Cursor(
        fetchones=[
            {"id": "line-1", "contract_id": "contract-1", "project_id": "p1"},
            {"project_id": "p1"},
            {"exists": 1},
        ],
        fetchalls=[[]],
    )

    with pytest.raises(MutationRejected, match="English description are not authoritative"):
        asyncio.run(apply_typed_mutation(cursor, body, USER))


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
        fetchalls=[[{"current_project_id": "p1", "split_deleted": 0}], [{"id": "c1"}, {"id": "c2"}]],
    )
    body = _body(
        "upsert",
        "contract_row_override",
        "row-1",
        {"row_id": "row-1", "project_id": "p1", "contract_ids": ["c1", "c2"]},
    )
    asyncio.run(apply_typed_mutation(populated, body, USER))
    assert "insert into cloud_contract_row_overrides" in populated.calls[-1][0].lower()

    forced_empty = _Cursor(fetchones=[{"exists": 1}], fetchalls=[[{"current_project_id": "p1", "split_deleted": 0}]])
    asyncio.run(
        apply_typed_mutation(
            forced_empty,
            body.model_copy(update={"payload": {**body.payload, "contract_ids": []}}),
            USER,
        )
    )
    assert forced_empty.calls[-1][1][2] == "[]"
    other_project = _Cursor(fetchones=[{"exists": 1}], fetchalls=[[{"current_project_id": "p2", "split_deleted": 0}]])
    with pytest.raises(MutationRejected, match="different project"):
        asyncio.run(apply_typed_mutation(other_project, body, USER))
    assert not any("insert into cloud_contract_row_overrides" in sql for sql, _ in other_project.calls)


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
            [{"exists": 1}, {"exists": 1}, {"project_id": "p1"}, None],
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
