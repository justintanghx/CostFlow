from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from business_api import create_app
from business_api.app import _require_project_access
from business_api.config import Settings
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, TokenResponse, UserContext
from business_api.postgres_mutations import (
    MUTATION_HANDLERS,
    apply_typed_mutation,
    read_authoritative_mutation,
)
from business_api.repository import MutationRejected
from costflow.db import open_db


class _AuthBackend:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        raise AssertionError("sign-in is outside this contract test")

    async def user_from_bearer(self, token: str) -> UserContext:
        if token == "admin-token":
            return UserContext(user_id="admin-1", role="admin", project_ids=[])
        return UserContext(user_id="editor-1", role="editor", project_ids=["project-allowed"])


def _headers(token: str = "admin-token") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-CostFlow-Client-Version": "2.2.0",
        "X-CostFlow-Operation-Id": "op-master-contract",
        "X-CostFlow-Diagnostics-Id": "diag-master-contract",
        "X-CostFlow-Actor-Session-Id": "session-master-contract",
    }


def _mutation(
    *,
    operation: str,
    entity_type: str,
    entity_id: str,
    revision: int,
    mutation_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    return {
        "operation": operation,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "base_revision": revision,
        "payload": payload,
        "client_mutation_id": mutation_id,
    }


def test_sqlite_api_master_contract_create_subrow_delete_stale_and_idempotent(tmp_path) -> None:
    db_path = str(tmp_path / "master-contract.db")
    app = create_app(
        Settings(
            api_version="0.1.0",
            min_client_version="2.2.0",
            supabase_url="http://kong:8000",
            supabase_anon_key="anon",
            business_read_db_path=db_path,
        ),
        auth_backend=_AuthBackend(),
    )
    client = TestClient(app)

    create_project = _mutation(
        operation="upsert",
        entity_type="project_master",
        entity_id="project-new",
        revision=0,
        mutation_id="project-create",
        payload={
            "project_id": "project-new",
            "field_key": "project_info_project_name",
            "new_value": "New project",
        },
    )
    created = client.post("/mutations", headers=_headers(), json=create_project)
    replayed = client.post("/mutations", headers=_headers(), json=create_project)
    assert created.status_code == 200
    assert replayed.json()["audit_id"] == created.json()["audit_id"]
    assert replayed.json()["revision"] == created.json()["revision"]
    assert {job["job_id"] for job in replayed.json()["queued_jobs"]} == {
        job["job_id"] for job in created.json()["queued_jobs"]
    }

    stale = client.post(
        "/mutations",
        headers=_headers(),
        json=create_project
        | {
            "client_mutation_id": "project-stale",
            "payload": create_project["payload"] | {"new_value": "Stale"},
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"

    subrow = client.post(
        "/mutations",
        headers=_headers(),
        json=_mutation(
            operation="upsert",
            entity_type="project_master",
            entity_id="project-new",
            revision=1,
            mutation_id="project-subrow",
            payload={
                "project_id": "project-new",
                "field_key": "project_info_is_sub_row",
                "new_value": True,
            },
        ),
    )
    assert subrow.status_code == 200
    row = open_db(db_path).fetchone(
        "select raw_json from cloud_project_master where org_id='local' and project_id='project-new'"
    )
    subrow_payload = json.loads(row["raw_json"])
    assert subrow_payload["is_sub_row"] is True
    assert "parent_id" not in subrow_payload

    db = open_db(db_path)
    db.execute(
        "update cloud_project_master set raw_json=? where org_id='local' and project_id='project-new'",
        (
            json.dumps(
                {
                    "project_id": "project-new",
                    "project_number": "DISPLAY-9",
                    "project_name": "New project",
                    "parent_id": "parent-hidden-uid",
                    "is_sub_row": True,
                }
            ),
        ),
    )
    from costflow.db import MasterDataMirrorDAO

    MasterDataMirrorDAO(db).set_project_sub_row("local", "project-new", False)
    preserved = json.loads(
        db.fetchone(
            "select raw_json from cloud_project_master where org_id='local' and project_id='project-new'"
        )["raw_json"]
    )
    assert preserved["is_sub_row"] is False
    assert preserved["parent_id"] == "parent-hidden-uid"

    denied = client.post(
        "/mutations",
        headers=_headers("editor-token"),
        json=_mutation(
            operation="delete",
            entity_type="project_master",
            entity_id="project-new",
            revision=2,
            mutation_id="project-denied",
            payload={"project_id": "project-new"},
        ),
    )
    assert denied.status_code == 403

    deleted = client.post(
        "/mutations",
        headers=_headers(),
        json=_mutation(
            operation="delete",
            entity_type="project_master",
            entity_id="project-new",
            revision=2,
            mutation_id="project-delete",
            payload={"project_id": "project-new"},
        ),
    )
    assert deleted.status_code == 200
    projects = client.get("/read-models/projects", headers=_headers())
    assert projects.status_code == 200
    assert projects.json()["payload"] == []

    vendor_created = client.post(
        "/mutations",
        headers=_headers(),
        json=_mutation(
            operation="upsert",
            entity_type="vendor_master",
            entity_id="vendor-new",
            revision=0,
            mutation_id="vendor-create",
            payload={
                "vendor_id": "vendor-new",
                "field_key": "vendor_id",
                "new_value": "V-100",
                "vendor_number": "V-100",
            },
        ),
    )
    assert vendor_created.status_code == 200
    vendor_deleted = client.post(
        "/mutations",
        headers=_headers(),
        json=_mutation(
            operation="delete",
            entity_type="vendor_master",
            entity_id="vendor-new",
            revision=1,
            mutation_id="vendor-delete",
            payload={"vendor_id": "vendor-new"},
        ),
    )
    assert vendor_deleted.status_code == 200
    vendors = client.get("/read-models/vendors", headers=_headers())
    assert vendors.json()["payload"] == []


class _Cursor:
    def __init__(self, *fetches: dict[str, Any] | None) -> None:
        self.fetches = list(fetches)
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.fetches.pop(0)


def _typed_body(operation: str, entity_type: str, entity_id: str, payload: dict[str, Any]):
    return MutationDryRunRequest(
        operation=operation,
        entity_type=entity_type,
        entity_id=entity_id,
        base_revision=0,
        payload=payload,
        client_mutation_id=f"{operation}-{entity_type}",
    )


def test_postgres_typed_master_contract_create_subrow_delete_and_authoritative_read() -> None:
    admin = UserContext(user_id="admin-1", role="admin")
    create_project = _typed_body(
        "upsert",
        "project_master",
        "project-new",
        {"field_key": "project_info_project_name", "new_value": "New project"},
    )
    project_cursor = _Cursor(None, None)
    asyncio.run(apply_typed_mutation(project_cursor, create_project, admin))
    assert any(
        call[0].lower().startswith("insert into cloud_project_master")
        for call in project_cursor.calls
    )

    subrow_cursor = _Cursor(
        {
            "project_id": "project-new",
            "project_number": "S0069-01",
            "project_name": "New project",
            "raw_json": {},
            "is_deleted": 0,
        }
    )
    asyncio.run(
        apply_typed_mutation(
            subrow_cursor,
            _typed_body(
                "upsert",
                "project_master",
                "project-new",
                {"field_key": "project_info_is_sub_row", "new_value": True},
            ),
            admin,
        )
    )
    subrow_payload = json.loads(subrow_cursor.calls[-1][1][0])
    assert subrow_payload["is_sub_row"] is True
    assert "parent_id" not in subrow_payload

    existing_parent_cursor = _Cursor(
        {
            "project_id": "project-new",
            "project_number": "DISPLAY-9",
            "project_name": "New project",
            "raw_json": {"parent_id": "parent-hidden-uid", "is_sub_row": True},
            "is_deleted": 0,
        }
    )
    asyncio.run(
        apply_typed_mutation(
            existing_parent_cursor,
            _typed_body(
                "upsert",
                "project_master",
                "project-new",
                {"field_key": "project_info_is_sub_row", "new_value": False},
            ),
            admin,
        )
    )
    preserved_parent_payload = json.loads(existing_parent_cursor.calls[-1][1][0])
    assert preserved_parent_payload["is_sub_row"] is False
    assert preserved_parent_payload["parent_id"] == "parent-hidden-uid"

    delete_project = _typed_body(
        "delete", "project_master", "project-new", {"project_id": "project-new"}
    )
    delete_cursor = _Cursor({"project_id": "project-new", "is_deleted": 0})
    asyncio.run(apply_typed_mutation(delete_cursor, delete_project, admin))
    assert "is_deleted=1" in delete_cursor.calls[-1][0].lower()
    tombstone = {"project_id": "project-new", "is_deleted": 1, "revision": 3}
    reread_cursor = _Cursor(tombstone)
    assert asyncio.run(read_authoritative_mutation(reread_cursor, delete_project)) == tombstone
    assert "coalesce(is_deleted,0)=0" not in reread_cursor.calls[0][0].lower()

    vendor_cursor = _Cursor(None, None)
    asyncio.run(
        apply_typed_mutation(
            vendor_cursor,
            _typed_body(
                "upsert",
                "vendor_master",
                "vendor-new",
                {"field_key": "vendor_id", "new_value": "V-100", "vendor_number": "V-100"},
            ),
            admin,
        )
    )
    assert any(
        call[0].lower().startswith("insert into cloud_vendor_master")
        for call in vendor_cursor.calls
    )


def test_postgres_typed_master_contract_enforces_scope_and_uniqueness() -> None:
    body = _typed_body(
        "upsert",
        "project_master",
        "project-new",
        {"field_key": "project_info_project_name", "new_value": "  DUPLICATE  NAME "},
    )
    denied_cursor = _Cursor()
    with pytest.raises(HTTPException) as denied:
        _require_project_access(
            [str(body.entity_id)],
            UserContext(
                user_id="editor-1",
                role="editor",
                project_ids=["project-other"],
            ),
        )
    assert denied.value.status_code == 403
    assert denied.value.detail["code"] == "project_access_denied"
    assert denied_cursor.calls == []

    duplicate_cursor = _Cursor(None, {"exists": 1})
    try:
        asyncio.run(
            apply_typed_mutation(
                duplicate_cursor,
                body,
                UserContext(user_id="admin-1", role="admin"),
            )
        )
    except MutationRejected as exc:
        assert exc.code == "duplicate_project_name"
    else:
        raise AssertionError("duplicate project name was accepted")
    assert not any(
        call[0].lower().startswith("insert into cloud_project_master")
        for call in duplicate_cursor.calls
    )
    duplicate_sql, duplicate_params = duplicate_cursor.calls[1]
    assert "regexp_replace" in duplicate_sql.casefold()
    assert duplicate_params[-1] == "duplicate name"


def test_master_delete_is_typed_impacted_and_migration_grants_insert() -> None:
    assert ("delete", "project_master") in MUTATION_HANDLERS
    assert ("delete", "vendor_master") in MUTATION_HANDLERS
    for entity_type in ("project_master", "vendor_master"):
        assert ImpactGraph().resolve("delete", entity_type).operation == "delete"
    migration = (
        open("business_api/sql/018_master_create_delete_typed_write.sql", encoding="utf-8")
        .read()
        .lower()
    )
    assert "grant select, insert, update on cloud_project_master" in migration
    assert "grant select, insert, update on cloud_vendor_master" in migration
