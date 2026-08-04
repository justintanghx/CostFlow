from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import HTTPException

from business_api.app import _require_project_access
from business_api.flow_leaf_projection import _matching_mapping
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import (
    MUTATION_HANDLERS,
    apply_typed_mutation,
    read_authoritative_mutation,
)
from business_api.repository import MutationRejected


class _Cursor:
    def __init__(self, *rows: dict[str, Any] | None, fetched: list[dict[str, Any]] | None = None):
        self.rows = list(rows)
        self.fetched = list(fetched or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.rows.pop(0) if self.rows else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return self.fetched


def _body(operation: str, token: str = "Project Two", **payload: Any) -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation=operation,
        entity_type="project_mapping",
        entity_id=token,
        base_revision=0,
        payload=payload,
        client_mutation_id=f"mapping-{operation}",
    )


def test_mapping_registry_impact_and_bind_scope_contract() -> None:
    assert {
        ("bind", "project_mapping"),
        ("unbind", "project_mapping"),
        ("restore_automatic", "project_mapping"),
    } <= set(MUTATION_HANDLERS)
    impact = ImpactGraph().resolve("bind", "project_mapping")
    assert impact.compute_jobs == [
        "rebuild_project_resolution",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ]

    cursor = _Cursor(None, {"project_id": "P2"})
    asyncio.run(
        apply_typed_mutation(
            cursor,
            _body("bind", project_id="P2", source_project_token="Project Two"),
            UserContext(user_id="editor", role="editor", project_ids=["P2"]),
        )
    )
    assert any("insert into cloud_project_mapping" in sql.lower() for sql, _ in cursor.calls)

    with pytest.raises(HTTPException) as denied:
        denied_body = _body("bind", project_id="P2")
        _require_project_access(
            [str(denied_body.payload["project_id"])],
            UserContext(user_id="editor", role="editor", project_ids=["P1"]),
        )
    assert denied.value.status_code == 403
    assert denied.value.detail["code"] == "project_access_denied"


def test_mapping_unbind_restore_and_authoritative_affected_sources() -> None:
    existing = {"project_id": "P2", "mapping_state": "manual_override"}
    editor = UserContext(user_id="editor", role="editor", project_ids=["P2"])
    unbind = _Cursor(existing)
    asyncio.run(apply_typed_mutation(unbind, _body("unbind"), editor))
    assert "mapping_state='unmatched'" in unbind.calls[-1][0].lower()

    restore = _Cursor(existing)
    asyncio.run(apply_typed_mutation(restore, _body("restore_automatic"), editor))
    assert "is_deleted=1" in restore.calls[-1][0].lower()

    reread = _Cursor(
        {"project_id": "P2", "mapping_state": "manual_override"},
        fetched=[
            {
                "source_key": "speed",
                "record_key": "1",
                "sw_project_addr": "Project Two",
                "desc_project": "",
                "desc_project_addr": "",
                "raw_json": {},
            },
            {
                "source_key": "speed",
                "record_key": "2",
                "sw_project_addr": "Other",
                "desc_project": "",
                "desc_project_addr": "",
                "raw_json": {},
            },
        ],
    )
    authoritative = asyncio.run(read_authoritative_mutation(reread, _body("bind", project_id="P2")))
    assert authoritative["mapping"]["project_id"] == "P2"
    assert authoritative["affected_sources"] == [{"source_key": "speed", "record_key": "1"}]


def test_mapping_identity_and_automatic_projection_matching_are_fail_closed() -> None:
    with pytest.raises(MutationRejected, match="does not match"):
        asyncio.run(
            apply_typed_mutation(
                _Cursor(),
                _body("bind", project_id="P2", source_project_token="Other"),
                UserContext(user_id="admin", role="admin"),
            )
        )
    mapping = _matching_mapping(
        {"sw_project_addr": "Other | Project Two", "raw_json": {}},
        {"Project Two": {"project_id": "P2", "mapping_state": "manual_override"}},
    )
    assert mapping and mapping["project_id"] == "P2"
    assert _matching_mapping({"sw_project_addr": "Unknown", "raw_json": {}}, {}) is None


def test_mapping_typed_write_migration_restricts_role_and_operation_set() -> None:
    migration = (
        open("business_api/sql/029_project_mapping_typed_write.sql", encoding="utf-8")
        .read()
        .lower()
    )

    assert "to_regclass('public.cloud_project_mapping')" in migration
    assert "grant select, insert, update on cloud_project_mapping to costflow_business" in migration
    assert "grant delete" not in migration
    assert "revoke delete on cloud_project_mapping from costflow_business" in migration
    assert "create policy costflow_business_all on public.cloud_project_mapping" not in migration
    assert "for all to costflow_business" not in migration
    assert "for select to costflow_business using (true)" in migration
    assert "for insert to costflow_business with check (true)" in migration
    assert "for update to costflow_business using (true) with check (true)" in migration
