from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from types import MappingProxyType
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.change_events import canonical_content_hash
from business_api.config import Settings
from business_api.models import TokenResponse, UserContext
from business_api.read_models import (
    ReadModelUnavailable,
    UnavailableReadModelProvider,
    build_read_model_envelope,
)
from business_api.sqlite_read_models import SQLiteReadModelProvider
from costflow.db import MasterDataMirrorDAO, open_db


class FakeAuthBackend:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        return TokenResponse(access_token=f"token-{username}", refresh_token="refresh")

    async def user_from_bearer(self, token: str) -> UserContext:
        if token != "valid-token":
            from business_api.auth import AuthError

            raise AuthError("invalid")
        return UserContext(
            user_id="user-1",
            role="editor",
            display_name="Tester",
            project_ids=["project-1"],
        )


class FakeReadModelProvider:
    def project_master(self) -> list[dict]:
        return [{"project_uid": "project-1", "project_number": "P-001", "project_name": "Alpha"}]

    def vendor_master(self) -> list[dict]:
        return [{"vendor_uid": "vendor-1", "vendor_number": "V-001", "vendor_name": "Vendor A"}]

    def permission_self(self, *, user: UserContext, project_uid: str = "") -> dict:
        return {
            "user_id": user.user_id,
            "role": user.role,
            "project_uid": project_uid,
            "actions": {"edit_business": {"allowed": True, "reason": ""}},
        }

    def project_info(self) -> dict:
        return {
            "view_key": "project_info",
            "rows": [
                {
                    "row_key": "project-1",
                    "section": "confirmed",
                    "values": {"project_name": "Alpha"},
                }
            ],
            "hidden_columns": [],
            "custom_columns": [],
        }

    def cost_summary(
        self,
        *,
        user: UserContext,
        project_ids: tuple[str, ...] = (),
        project_types: tuple[str, ...] = (),
        cost_owners: tuple[str, ...] = (),
        include_unconfirmed: bool = True,
        cached_only: bool = False,
    ) -> dict:
        return {
            "view_key": "cost_summary",
            "rows": [
                {
                    "row_key": "project-1",
                    "section": "confirmed",
                    "values": {"summary_project_name": "Alpha"},
                }
            ],
            "hidden_columns": [],
            "custom_columns": [],
            "include_unconfirmed": include_unconfirmed,
            "cached_only": cached_only,
            "project_ids": list(project_ids),
            "project_types": list(project_types),
            "cost_owners": list(cost_owners),
            "user_id": user.user_id,
            "projection_revision": "cost_summary:fixture-1",
        }

    def off_process_costs(self) -> dict:
        return {
            "rows": [
                {
                    "id": "opc-1",
                    "project_id": "project-1",
                    "project_name": "Alpha",
                    "cost_code": "06-11-0010",
                    "amount": "125.0",
                    "include_in_dynamic": "是",
                }
            ]
        }

    def source_transactions(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        offset: int = 0,
        cursor: str = "",
    ) -> dict:
        payload = {
            "schema_version": "source_transactions.v2",
            "rows": [
                {
                    "source_key": "speed_lark",
                    "record_key": "speed-1",
                    "project_id": "project-1",
                    "request_no": "REQ-1",
                    "amount": "10.0",
                }
            ],
            "limit": limit,
            "has_more": False,
            "next_cursor": "",
            "source_keys": list(source_keys),
            "projection_revision": "source_transactions:9",
            "aggregate_hash": "a" * 64,
            "generated_at": "2026-07-13T00:00:00+00:00",
        }
        payload["canonical_hash"] = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return payload


def _client(read_model_provider=None) -> TestClient:
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
    )
    app = create_app(
        settings,
        auth_backend=FakeAuthBackend(),
        read_model_provider=read_model_provider or FakeReadModelProvider(),
    )
    return TestClient(app)


def _headers(version: str = "2.2.0") -> dict[str, str]:
    return {
        "Authorization": "Bearer valid-token",
        "X-CostFlow-Client-Version": version,
    }


def _project_mapping_batch_envelope(
    tokens: tuple[str, ...],
    rows: list[dict],
) -> dict:
    payload = {
        "schema_version": "project_mappings.v1",
        "source_project_tokens": list(tokens),
        "mappings": rows,
        "projection_revision": "project_mappings:4:abcdef",
        "generated_at": "2026-07-11T12:00:00+00:00",
    }
    payload["canonical_hash"] = hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "read_model": "project_mappings",
        "snapshot_version": payload["projection_revision"],
        "generated_at": payload["generated_at"],
        "scope": {"source_project_tokens": list(tokens)},
        "payload": payload,
    }


def test_project_mapping_snapshot_helper_validates_and_freezes_complete_batch(
    monkeypatch,
) -> None:
    from costflow.services import business_api_read_models as read_models

    tokens = ("Project One", "Project Two")
    envelope = _project_mapping_batch_envelope(
        tokens,
        [
            {
                "source_project_token": "Project One",
                "project_id": "P1",
                "mapping_state": "manual_override",
            },
            {
                "source_project_token": "Project Two",
                "project_id": "",
                "mapping_state": "unmatched",
            },
        ],
    )

    class _Client:
        calls = 0

        def is_available(self):
            return True

        def read_project_mappings(self, source_project_tokens):
            self.calls += 1
            assert source_project_tokens == tokens
            return envelope

    client = _Client()
    monkeypatch.setattr(read_models, "business_api_read_models_enabled", lambda _db: True)
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: client,
    )

    result = read_models.load_project_mapping_snapshot_for_desktop(
        object(),
        None,
        source_project_tokens=tokens,
    )

    assert result.source == "api_live"
    assert result.snapshot_version == "project_mappings:4:abcdef"
    assert result.canonical_hash == envelope["payload"]["canonical_hash"]
    assert result.metadata["project one"]["project_id"] == "P1"
    assert isinstance(result.metadata, MappingProxyType)
    assert isinstance(result.metadata["project one"], MappingProxyType)
    assert client.calls == 1


def test_project_mapping_snapshot_helper_guarded_db_has_zero_local_attempts(
    tmp_path,
    monkeypatch,
) -> None:
    from costflow.services import business_api_read_models as read_models

    tokens = ("Project One",)
    envelope = _project_mapping_batch_envelope(
        tokens,
        [{"source_project_token": "Project One", "mapping_state": "unmatched"}],
    )

    class _Client:
        def is_available(self):
            return True

        def read_project_mappings(self, source_project_tokens):
            assert source_project_tokens == tokens
            return envelope

    database = open_db(str(tmp_path / "project-mapping-guard.db"))
    try:
        database.enable_cloud_authority_write_guard()
        monkeypatch.setattr(
            read_models,
            "build_business_api_client_from_cloud",
            lambda _db, _cloud: _Client(),
        )

        result = read_models.load_project_mapping_snapshot_for_desktop(
            database,
            None,
            source_project_tokens=tokens,
        )

        counters = database.cloud_authority_runtime_counters()
        assert result.source == "api_live"
        assert counters["shared_business_reads"] == 0
        assert counters["shared_business_writes"] == 0
        assert counters["local_fallback_attempts"] == 0
    finally:
        database.close()


@pytest.mark.parametrize(
    "rows",
    [
        [{"source_project_token": "Project One"}],
        [
            {"source_project_token": "Project One"},
            {"source_project_token": "Project One"},
        ],
    ],
)
def test_project_mapping_snapshot_helper_fails_closed_on_missing_or_duplicate_identity(
    monkeypatch,
    rows,
) -> None:
    from costflow.services import business_api_read_models as read_models

    tokens = ("Project One", "Project Two")
    envelope = _project_mapping_batch_envelope(tokens, rows)

    class _Client:
        def is_available(self):
            return True

        def read_project_mappings(self, _source_project_tokens):
            return envelope

    monkeypatch.setattr(read_models, "business_api_read_models_enabled", lambda _db: True)
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )

    result = read_models.load_project_mapping_snapshot_for_desktop(
        object(),
        None,
        source_project_tokens=tokens,
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.metadata == {}
    assert "identity" in result.diagnostic


@pytest.mark.parametrize("drift", ["read_model", "scope", "revision", "hash"])
def test_project_mapping_snapshot_helper_fails_closed_on_binding_drift(
    monkeypatch,
    drift,
) -> None:
    from costflow.services import business_api_read_models as read_models

    tokens = ("Project One",)
    envelope = _project_mapping_batch_envelope(
        tokens,
        [{"source_project_token": "Project One", "mapping_state": "unmatched"}],
    )
    if drift == "read_model":
        envelope["read_model"] = "project_mapping"
    elif drift == "scope":
        envelope["scope"]["source_project_tokens"] = ["Other"]
    elif drift == "revision":
        envelope["snapshot_version"] = "project_mappings:stale"
    else:
        envelope["payload"]["canonical_hash"] = "0" * 64

    class _Client:
        def is_available(self):
            return True

        def read_project_mappings(self, _source_project_tokens):
            return envelope

    monkeypatch.setattr(read_models, "business_api_read_models_enabled", lambda _db: True)
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )

    result = read_models.load_project_mapping_snapshot_for_desktop(
        object(),
        None,
        source_project_tokens=tokens,
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.metadata == {}
    assert drift.replace("_", " ") in result.diagnostic


def test_read_model_projects_and_vendors_return_versioned_envelopes() -> None:
    client = _client()

    projects = client.get("/read-models/projects", headers=_headers())
    vendors = client.get("/read-models/vendors", headers=_headers())

    assert projects.status_code == 200
    assert projects.json()["read_model"] == "project_master"
    assert projects.json()["snapshot_version"].startswith("project_master:")
    assert projects.json()["payload"][0]["project_name"] == "Alpha"
    assert vendors.status_code == 200
    assert vendors.json()["payload"][0]["vendor_name"] == "Vendor A"


def test_read_model_permissions_and_cost_summary_include_scope() -> None:
    client = _client()

    permissions = client.get(
        "/read-models/permissions/self",
        params={"project_uid": "project-1"},
        headers=_headers(),
    )
    cost_summary = client.get(
        "/read-models/cost-summary",
        params={
            "project_ids": ["project-1"],
            "project_types": ["Spec"],
            "cost_owners": ["Owner A"],
            "include_unconfirmed": "false",
            "cached_only": "true",
        },
        headers=_headers(),
    )

    assert permissions.status_code == 200
    assert permissions.json()["scope"]["project_uid"] == "project-1"
    assert permissions.json()["payload"]["actions"]["edit_business"]["allowed"] is True
    assert cost_summary.status_code == 200
    body = cost_summary.json()
    assert body["scope"]["project_ids"] == ["project-1"]
    assert body["scope"]["include_unconfirmed"] is False
    assert body["scope"]["cached_only"] is True
    assert body["payload"]["user_id"] == "user-1"
    assert body["snapshot_version"] == body["payload"]["projection_revision"]


def test_read_model_project_info_returns_presented_view_payload() -> None:
    client = _client()

    response = client.get("/read-models/project-info", headers=_headers())

    assert response.status_code == 200
    assert response.json()["read_model"] == "project_info"
    assert response.json()["payload"]["rows"][0]["values"]["project_name"] == "Alpha"


def test_read_model_off_process_costs_returns_rows_payload() -> None:
    client = _client()

    response = client.get("/read-models/off-process-costs", headers=_headers())

    assert response.status_code == 200
    assert response.json()["read_model"] == "off_process_costs"
    assert response.json()["payload"]["rows"][0]["id"] == "opc-1"
    assert response.json()["scope"]["project_ids"] == []


def test_postgres_off_process_payload_normalizes_database_scalars_for_json() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    identifier = UUID("f0f6c3b7-55f5-47bc-a8a5-b97df981dc61")

    def runner(query, _params):
        if "from cloud_off_process_cost" in query:
            return [
                {
                    "id": identifier,
                    "off_process_cost_id": identifier,
                    "project_id": "project-1",
                    "amount": Decimal("12.50"),
                    "created_at": datetime(2026, 7, 16, tzinfo=UTC),
                    "raw_json": {"parent_id": identifier},
                }
            ]
        if "from cloud_off_process_payments" in query:
            return [
                {
                    "payment_id": "payment-1",
                    "off_process_cost_id": identifier,
                    "amount": Decimal("4.25"),
                    "paid_at": datetime(2026, 7, 15, tzinfo=UTC),
                },
                {
                    "payment_id": "payment-2",
                    "off_process_cost_id": identifier,
                    "amount": Decimal("-1.00"),
                    "paid_at": datetime(2026, 7, 16, tzinfo=UTC),
                },
            ]
        return []

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)
    payload = provider.off_process_costs()
    envelope = build_read_model_envelope("off_process_costs", payload=payload)

    row = envelope.payload["rows"][0]
    assert row["id"] == str(identifier)
    assert row["off_process_cost_id"] == str(identifier)
    assert row["amount"] == 12.5
    assert row["created_at"] == "2026-07-16T00:00:00+00:00"
    assert row["raw_json"]["parent_id"] == str(identifier)
    assert row["op_paid_amount"] == 3.25
    assert [payment["payment_id"] for payment in row["payments"]] == [
        "payment-1",
        "payment-2",
    ]


def test_read_model_source_transactions_returns_scoped_page() -> None:
    client = _client()

    response = client.get(
        "/read-models/source-transactions",
        params={"source_keys": ["speed_lark"], "limit": "25"},
        headers=_headers(),
    )
    legacy = client.get(
        "/read-models/source-transactions",
        params={"source_keys": ["speed_lark"], "limit": "25", "offset": "50"},
        headers=_headers(),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["read_model"] == "source_transactions"
    assert body["snapshot_version"] == "source_transactions:9"
    assert body["scope"] == {
        "source_keys": ["speed_lark"],
        "limit": 25,
    }
    assert body["payload"]["schema_version"] == "source_transactions.v2"
    assert body["payload"]["rows"][0]["record_key"] == "speed-1"
    assert body["payload"]["source_keys"] == ["speed_lark"]
    assert body["payload"]["aggregate_hash"] == "a" * 64
    assert len(body["payload"]["canonical_hash"]) == 64
    assert legacy.status_code == 400
    assert legacy.json()["code"] == "invalid_cursor"


def test_read_model_unavailable_returns_503() -> None:
    client = _client(read_model_provider=UnavailableReadModelProvider("missing sqlite path"))

    response = client.get("/read-models/projects", headers=_headers())

    assert response.status_code == 503
    assert response.json()["code"] == "read_model_unavailable"


def test_sqlite_read_model_provider_reads_current_mirror_tables(tmp_path) -> None:
    db_path = str(tmp_path / "read_models.db")
    db = open_db(db_path)
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "project-1", "Alpha", "", project_number="P-001")
    dao.upsert_vendor("local", "vendor-1", "Vendor A", vendor_number="V-001")
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, latest_progress, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project-1", "Spec", "Owner A", "Framing", "1", "1"),
    )

    provider = SQLiteReadModelProvider(db_path)

    projects = provider.project_master()
    vendors = provider.vendor_master()
    project_info = provider.project_info()

    assert projects[0]["project_name"] == "Alpha"
    assert vendors[0]["vendor_name"] == "Vendor A"
    assert project_info["rows"][0]["values"]["project_name"] == "Alpha"


def test_sqlite_read_model_provider_reads_off_process_rows(tmp_path) -> None:
    db_path = str(tmp_path / "read_models_off_process.db")
    db = open_db(db_path)
    db.execute(
        """
        INSERT INTO cloud_off_process_cost(
            id, org_id, project_id, project_name, cost_code, amount, cost_item,
            cost_desc, vendor_id, payee, pay_date, include_in_dynamic,
            created_at, updated_at, revision, is_deleted, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "opc-1",
            "local",
            "project-1",
            "Alpha",
            "06-11-0010",
            "125.0",
            "Permit",
            "City permit",
            "vendor-1",
            "Vendor A",
            "20260701",
            "是",
            "1",
            "1",
            1,
            0,
            "{}",
        ),
    )

    provider = SQLiteReadModelProvider(db_path)

    payload = provider.off_process_costs()

    assert payload["rows"][0]["id"] == "opc-1"


def test_sqlite_read_model_provider_reads_source_transactions_page(tmp_path) -> None:
    db_path = str(tmp_path / "read_models_source_transactions.db")
    db = open_db(db_path)
    db.execute(
        """
        INSERT INTO source_transactions(
            source_key, record_key, request_no, amount, imported_at, source_row, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("speed_lark", "speed-1", "REQ-1", "10.0", 20.0, 1, "{}"),
    )
    db.execute(
        """
        INSERT INTO source_transactions(
            source_key, record_key, request_no, amount, imported_at, source_row, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("payment_lark", "payment-1", "REQ-2", "20.0", 10.0, 2, "{}"),
    )

    provider = SQLiteReadModelProvider(db_path)
    payload = provider.source_transactions(source_keys=("speed_lark",), limit=1, offset=0)

    assert payload["rows"][0]["record_key"] == "speed-1"
    assert payload["rows"][0]["request_no"] == "REQ-1"
    assert payload["limit"] == 1
    assert payload["offset"] == 0
    assert payload["has_more"] is False
    assert payload["source_keys"] == ["speed_lark"]


def test_sqlite_read_model_provider_includes_master_row_revisions(tmp_path) -> None:
    db_path = str(tmp_path / "read_models_revisions.db")
    db = open_db(db_path)
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "project-1", "Alpha", "", project_number="P-001")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS business_revisions(
            entity_key TEXT PRIMARY KEY,
            revision INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute(
        """
        INSERT INTO business_revisions(entity_key, revision, updated_at)
        VALUES (?, ?, ?)
        """,
        ("project_master:project-1", 7, "2026-07-05T00:00:00+00:00"),
    )

    provider = SQLiteReadModelProvider(db_path)

    projects = provider.project_master()

    assert projects[0]["project_uid"] == "project-1"
    assert projects[0]["revision"] == 7


def test_sqlite_read_model_provider_includes_project_profile_entity_revisions(tmp_path) -> None:
    db_path = str(tmp_path / "read_models_project_info_revisions.db")
    db = open_db(db_path)
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "project-1", "Alpha", "", project_number="P-001")
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, cost_owner, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        ("local", "project-1", "Owner A", "1", "1"),
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS business_revisions(
            entity_key TEXT PRIMARY KEY,
            revision INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute(
        """
        INSERT INTO business_revisions(entity_key, revision, updated_at)
        VALUES (?, ?, ?), (?, ?, ?)
        """,
        (
            "project_profile:project-1",
            4,
            "2026-07-05T00:00:00+00:00",
            "custom_cell_value:project_info:project-1:custom_note",
            2,
            "2026-07-05T00:00:00+00:00",
        ),
    )
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project_info", "custom_note", "Note", "text", 1, "1", "1"),
    )

    provider = SQLiteReadModelProvider(db_path)

    project_info = provider.project_info()

    assert project_info["rows"][0]["row_key"] == "project-1"
    assert project_info["entity_revisions"] == {
        "project-1": 4,
        "project_info:project-1:custom_note": 2,
    }


def test_sqlite_read_model_provider_includes_deleted_custom_column_metadata(tmp_path) -> None:
    db_path = str(tmp_path / "read_models_custom_column_metadata.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index,
            created_at, updated_at, revision, is_deleted, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project_info", "custom_note", "Note", "text", 1, "1", "1", 3, 0, None),
    )
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index,
            created_at, updated_at, revision, is_deleted, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "local",
            "project_info",
            "custom_deleted",
            "Deleted Note",
            "text",
            2,
            "1",
            "2",
            5,
            1,
            "2",
        ),
    )

    provider = SQLiteReadModelProvider(db_path)

    project_info = provider.project_info()

    assert [item["column_key"] for item in project_info["custom_columns"]] == ["custom_note"]
    assert [item["column_key"] for item in project_info["all_custom_columns"]] == [
        "custom_note",
        "custom_deleted",
    ]
    assert (
        next(
            item
            for item in project_info["all_custom_columns"]
            if item["column_key"] == "custom_deleted"
        )["is_deleted"]
        == 1
    )


def test_sqlite_read_model_provider_includes_cost_summary_override_revisions(tmp_path) -> None:
    db_path = str(tmp_path / "read_models_cost_summary_revisions.db")
    db = open_db(db_path)
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "project-1", "Alpha", "", project_number="P-001")
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        ("local", "project-1", "是", "1", "1"),
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS business_revisions(
            entity_key TEXT PRIMARY KEY,
            revision INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute(
        """
        INSERT INTO business_revisions(entity_key, revision, updated_at)
        VALUES (?, ?, ?), (?, ?, ?), (?, ?, ?)
        """,
        (
            "project_cost_override:project-1:override_pending_cost",
            5,
            "2026-07-05T00:00:00+00:00",
            "project_cost_override:project-1:override_pending_cost_note",
            2,
            "2026-07-05T00:00:00+00:00",
            "custom_cell_value:cost_summary:project-1:custom_note",
            7,
            "2026-07-05T00:00:00+00:00",
        ),
    )
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "cost_summary", "custom_note", "Note", "text", 1, "1", "1"),
    )

    provider = SQLiteReadModelProvider(db_path)
    view = provider.cost_summary(
        user=UserContext(
            user_id="user-1",
            role="editor",
            display_name="Tester",
            project_ids=["project-1"],
        )
    )

    assert view["entity_revisions"] == {
        "project-1:override_pending_cost": 5,
        "project-1:override_pending_cost_note": 2,
        "cost_summary:project-1:custom_note": 7,
    }


def test_sqlite_read_model_provider_cost_summary_keeps_custom_columns_when_view_is_empty(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "read_models_cost_summary_empty_custom_columns.db")
    db = open_db(db_path)
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index,
            created_at, updated_at, revision, is_deleted, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "cost_summary", "custom_note", "Note", "text", 1, "1", "1", 2, 0, None),
    )
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index,
            created_at, updated_at, revision, is_deleted, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "local",
            "cost_summary",
            "custom_deleted",
            "Deleted Note",
            "text",
            2,
            "1",
            "2",
            4,
            1,
            "2",
        ),
    )

    provider = SQLiteReadModelProvider(db_path)
    view = provider.cost_summary(
        user=UserContext(
            user_id="user-1",
            role="editor",
            display_name="Tester",
            project_ids=[],
        ),
        cached_only=True,
    )

    assert view["rows"] == []
    assert [item["column_key"] for item in view["custom_columns"]] == ["custom_note"]
    assert [item["column_key"] for item in view["all_custom_columns"]] == [
        "custom_note",
        "custom_deleted",
    ]


def test_postgres_read_model_provider_reads_cloud_master_and_source_rows() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        if (
            "from cloud_project_master p" in lowered
            and "left join cloud_project_profile" not in lowered
        ):
            return [
                {
                    "project_uid": "project-1",
                    "project_number": "P-001",
                    "project_name": "Alpha",
                    "project_raw_json": {},
                    "revision": 7,
                }
            ]
        if "from cloud_vendor_master" in lowered:
            return [
                {
                    "vendor_uid": "vendor-1",
                    "vendor_number": "V-001",
                    "vendor_name": "Vendor A",
                    "payee_name": "Vendor A",
                    "scope_of_work": "Framing",
                    "revision": 4,
                }
            ]
        if "from cloud_off_process_cost" in lowered:
            return [
                {
                    "id": "opc-1",
                    "org_id": "local",
                    "project_id": "project-1",
                    "project_name": "Alpha",
                    "cost_code": "06-11-0010",
                    "amount": "125.0",
                    "cost_item": "Permit",
                    "cost_desc": "City permit",
                    "vendor_id": "vendor-1",
                    "payee": "Vendor A",
                    "pay_date": "20260701",
                    "include_in_dynamic": "yes",
                    "revision": 2,
                    "is_deleted": 0,
                }
            ]
        if "from business_source_snapshot_manifests" in lowered:
            assert params == (["speed_lark"],)
            return [
                {
                    "source_key": "speed_lark",
                    "revision": 2,
                    "content_hash": "a" * 64,
                    "row_count": 2,
                    "source_batch_id": "batch-2",
                    "generated_at": "2026-07-13T00:00:00+00:00",
                }
            ]
        if "from source_transactions" in lowered:
            assert params == (["speed_lark"], 2)
            return [
                {
                    "source_key": "speed_lark",
                    "record_key": "speed-1",
                    "request_no": "REQ-1",
                    "amount": "10.0",
                    "imported_at": 20.0,
                    "source_row": 1,
                },
                {
                    "source_key": "speed_lark",
                    "record_key": "speed-2",
                    "request_no": "REQ-2",
                    "amount": "20.0",
                    "imported_at": 10.0,
                    "source_row": 2,
                },
            ]
        return []

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)

    assert provider.project_master()[0]["project_name"] == "Alpha"
    assert provider.project_master()[0]["revision"] == 7
    assert provider.vendor_master()[0]["scope_of_work"] == "Framing"
    off_process = provider.off_process_costs()
    assert off_process["rows"][0]["id"] == "opc-1"
    source_rows = provider.source_transactions(source_keys=("speed_lark",), limit=1, offset=0)
    assert source_rows["rows"][0]["record_key"] == "speed-1"
    assert source_rows["base_currency"] == "USD"
    assert source_rows["limit"] == 1
    assert source_rows["has_more"] is True


def test_postgres_project_master_does_not_derive_parent_from_project_number() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    provider = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=lambda _query, _params: [
            {
                "project_uid": "S0069-01",
                "project_number": "S0069-01",
                "project_name": "Lot 01",
                "project_raw_json": {},
                "revision": 3,
            }
        ],
    )

    row = provider.project_master()[0]
    assert row["explicit_parent_uid"] == ""
    assert row["is_sub_row"] is False


def test_flow_detail_exposes_projection_parents_as_groups() -> None:
    from business_api.postgres_read_models import (
        _flow_canonical_row_sql,
        _flow_detail,
        _flow_query_cell_sql,
    )

    parent = _flow_detail(
        {
            "row_id": "flow-1-L1",
            "is_leaf": False,
            "level": 1,
            "split_amount": "125.00",
        }
    )
    leaf = _flow_detail(
        {
            "row_id": "flow-1-L3",
            "parent_row_id": "flow-1-L1",
            "is_leaf": True,
            "level": 3,
            "split_amount": "125.00",
        }
    )

    assert (parent["row_kind"], parent["is_group"]) == ("group", True)
    assert (leaf["row_kind"], leaf["is_group"]) == ("detail", False)
    projected_name = "leaf.recognized_project_name"
    assert projected_name in _flow_query_cell_sql(
        "recognized_project_name",
        recognized_project_name_sql=projected_name,
    )
    assert projected_name in _flow_canonical_row_sql(
        recognized_project_name_sql=projected_name,
    )
    source_cost_code_cell = _flow_query_cell_sql("sw_cost_code")
    assert "flow_code_dictionary.display" in source_cost_code_cell
    assert "source.sw_cost_code" in source_cost_code_cell
    recognized_cell = _flow_query_cell_sql("recognized_cost_code")
    assert "recognized_code_dictionary.description" in recognized_cell
    assert "recognized_cost_code_desc" not in recognized_cell


def test_flow_authoritative_footer_excludes_projection_parent_subtotals() -> None:
    from business_api.postgres_read_models import _flow_footer_totals

    totals = _flow_footer_totals(
        [
            {
                "source_key": "speed_lark",
                "record_key": "flow-1",
                "is_leaf": False,
                "flow_amount": "300.00",
                "split_amount": "300.00",
            },
            {
                "source_key": "speed_lark",
                "record_key": "flow-1",
                "is_leaf": True,
                "flow_amount": "300.00",
                "split_amount": "100.00",
            },
            {
                "source_key": "speed_lark",
                "record_key": "flow-1",
                "is_leaf": True,
                "flow_amount": "300.00",
                "split_amount": "200.00",
            },
        ]
    )

    assert totals == {"flow_amount": 300.0, "split_amount": 300.0}


def test_flow_authoritative_footer_sums_the_cent_values_published_to_the_grid() -> None:
    from business_api.postgres_read_models import _flow_footer_totals

    totals = _flow_footer_totals(
        [
            {
                "source_key": "speed_lark",
                "record_key": "flow-1",
                "is_leaf": True,
                "flow_amount": "0.005",
                "split_amount": "0.006",
            },
            {
                "source_key": "speed_lark",
                "record_key": "flow-2",
                "is_leaf": True,
                "flow_amount": "0.005",
                "split_amount": "0.006",
            },
        ]
    )

    assert totals == {"flow_amount": 0.02, "split_amount": 0.02}


def test_filtered_flow_footer_sums_each_distinct_flow_after_cent_rounding() -> None:
    from business_api.postgres_read_models import _flow_query_inventory_result
    from costflow.services.cloud_runtime import _canonical_flow_row_bytes

    inventory = tuple(
        (
            f"flow-{index}-leaf",
            index,
            _canonical_flow_row_bytes(
                {
                    "row_id": f"flow-{index}-leaf",
                    "source_key": "speed_lark",
                    "record_key": f"flow-{index}",
                    "record_id": index,
                    "is_group": False,
                    "flow_amount": "0.005",
                    "split_amount": "0.006",
                }
            ).decode("utf-8"),
        )
        for index in (1, 2)
    )

    count, _row_ids, _content_hash, totals = _flow_query_inventory_result(
        inventory,
        {"filters": {}, "sorts": [], "search": ""},
        offset=0,
        page_size=20,
    )

    assert count == 2
    assert totals == {"flow_amount": 0.02, "split_amount": 0.02}


def test_postgres_project_info_uses_only_explicit_subrow_metadata() -> None:
    from business_api.postgres_read_models import _project_is_sub_row

    assert _project_is_sub_row(
        {
            "project_id": "S0069-01",
            "project_number": "S0069-01",
            "project_raw_json": {"is_sub_row": True},
        }
    )
    assert not _project_is_sub_row(
        {
            "project_id": "S0069-01",
            "project_number": "S0069-01",
            "project_raw_json": {},
        }
    )
    assert _project_is_sub_row(
        {
            "project_id": "project-child",
            "project_number": "DISPLAY-ONLY",
            "project_raw_json": {"parent_id": "project-parent"},
        }
    )


def test_postgres_source_transactions_use_revision_bound_keyset_pages() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    observed: list[tuple[str, tuple]] = []

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        observed.append((lowered, params))
        if "from business_source_snapshot_manifests" in lowered:
            return [
                {
                    "source_key": "speed_lark",
                    "revision": 9,
                    "content_hash": "a" * 64,
                    "row_count": 2,
                    "source_batch_id": "batch-9",
                    "generated_at": "2026-07-13T00:00:00+00:00",
                }
            ]
        if "from source_transactions" in lowered:
            if "(source_key, record_key) >" in lowered:
                assert params[-3:-1] == ("speed_lark", "speed-1")
                return [{"source_key": "speed_lark", "record_key": "speed-2"}]
            return [
                {"source_key": "speed_lark", "record_key": "speed-1"},
                {"source_key": "speed_lark", "record_key": "speed-2"},
            ]
        return []

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)

    first = provider.source_transactions(source_keys=("speed_lark",), limit=1)
    second = provider.source_transactions(
        source_keys=("speed_lark",), limit=1, cursor=first["next_cursor"]
    )

    assert first["projection_revision"] == "source_transactions:9"
    assert first["aggregate_hash"]
    assert len(first["canonical_hash"]) == 64
    assert first["has_more"] is True
    assert first["next_cursor"]
    assert second["rows"] == [{"source_key": "speed_lark", "record_key": "speed-2"}]
    assert second["projection_revision"] == first["projection_revision"]
    assert second["aggregate_hash"] == first["aggregate_hash"]
    assert all(" offset " not in query for query, _params in observed)


def test_postgres_source_projection_coverage_requires_manifest_bound_job_chain() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    def runner(query: str, params: tuple) -> list[dict]:
        assert "source_projection_coverage" in query
        assert "join business_compute_jobs job using(job_id)" not in query
        assert params[:-1] == ("local",) * 14
        assert sorted(params[-1]) == [
            "fingerprint_source_rows",
            "rebuild_split_rows",
        ]
        return [
            {
                "source_key": "speed_lark",
                "revision": 9,
                "content_hash": "a" * 64,
                "row_count": 3,
                "source_batch_id": "batch-9",
                "active_row_count": 3,
                "fingerprint_row_count": 3,
                "fingerprint_missing_count": 0,
                "fingerprint_extra_count": 0,
                "flow_row_count": 1,
                "flow_missing_count": 2,
                "flow_extra_count": 0,
                "fingerprint_source_batch_id": "batch-9",
                "fingerprint_output_row_count": 3,
                "fingerprint_output_revision": 11,
                "flow_source_batch_id": "legacy-backfill",
                "flow_output_row_count": 1,
                "flow_output_revision": 7,
                "succeeded_job_types": ["fingerprint_source_rows"],
                "active_leaf_count": 3,
                "vendor_row_count": 3,
                "current_vendor_count": 3,
                "supplier_row_count": 2,
                "project_row_count": 1,
                "vendor_revision": 8,
                "supplier_revision": 9,
                "project_revision": 10,
                "supplier_output_revision": 9,
                "supplier_vendor_revision": 8,
                "supplier_output_rows": 2,
                "supplier_operation_id": "operation-1",
                "project_output_revision": 10,
                "project_output_rows": 1,
                "project_operation_id": "operation-1",
            }
        ]

    coverage = PostgresReadModelProvider(
        "postgresql://example", query_runner=runner
    ).source_projection_coverage()

    assert coverage["complete"] is False
    assert coverage["source_count"] == 1
    source = coverage["sources"][0]
    assert source["complete"] is False
    assert source["manifest_content_hash"] == "a" * 64
    assert source["missing_requirements"] == [
        "flow.batch",
        "flow.rows",
        "flow.missing_rows",
        "jobs.rebuild_split_rows",
    ]
    assert coverage["global_projection"]["complete"] is True


def test_postgres_source_projection_coverage_rejects_missing_canonical_leaf_even_when_legacy_is_full() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    required_jobs = ["fingerprint_source_rows", "rebuild_split_rows"]

    def runner(query: str, _params: tuple) -> list[dict]:
        normalized = " ".join(query.lower().split())
        assert "from business_flow_projection_rows" not in normalized
        assert "from business_flow_projection_leaf_rows flow" in normalized
        assert "flow.is_leaf=true" in normalized
        return [
            {
                "source_key": "speed_lark",
                "revision": 9,
                "content_hash": "a" * 64,
                "row_count": 3,
                "source_batch_id": "batch-9",
                "active_row_count": 3,
                "fingerprint_row_count": 3,
                "fingerprint_missing_count": 0,
                "fingerprint_extra_count": 0,
                "flow_row_count": 2,
                "flow_missing_count": 1,
                "flow_extra_count": 0,
                "flow_stale_count": 0,
                "fingerprint_source_batch_id": "batch-9",
                "fingerprint_output_row_count": 3,
                "fingerprint_output_revision": 11,
                # A legacy receipt can still claim all three source records;
                # completeness must follow the canonical leaf set instead.
                "flow_source_batch_id": "batch-9",
                "flow_output_row_count": 3,
                "flow_output_revision": 12,
                "succeeded_job_types": required_jobs,
                "active_source_count": 3,
                "active_leaf_count": 2,
                "leaf_missing_count": 1,
                "leaf_extra_count": 0,
                "leaf_stale_count": 0,
                "vendor_row_count": 2,
                "current_vendor_count": 2,
                "supplier_row_count": 1,
                "project_row_count": 1,
                "vendor_revision": 13,
                "supplier_revision": 14,
                "project_revision": 15,
                "supplier_output_revision": 14,
                "supplier_vendor_revision": 13,
                "supplier_output_rows": 1,
                "project_output_revision": 15,
                "project_output_rows": 1,
            }
        ]

    coverage = PostgresReadModelProvider(
        "postgresql://example", query_runner=runner
    ).source_projection_coverage()

    assert coverage["complete"] is False
    assert coverage["sources"][0]["missing_requirements"] == [
        "flow.rows",
        "flow.missing_rows",
    ]
    assert coverage["global_projection"]["missing_requirements"] == [
        "leaf.rows",
        "leaf.missing_rows",
    ]


def test_postgres_source_projection_coverage_accepts_exact_manifest_identity() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    required_jobs = [
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ]

    coverage = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=lambda _query, _params: [
            {
                "source_key": "speed_lark",
                "revision": 9,
                "content_hash": "a" * 64,
                "row_count": 3,
                "source_batch_id": "batch-9",
                "active_row_count": 3,
                "fingerprint_row_count": 3,
                "fingerprint_missing_count": 0,
                "fingerprint_extra_count": 0,
                "flow_row_count": 3,
                "flow_missing_count": 0,
                "flow_extra_count": 0,
                "fingerprint_source_batch_id": "batch-9",
                "fingerprint_output_row_count": 3,
                "fingerprint_output_revision": 11,
                "flow_source_batch_id": "batch-9",
                "flow_output_row_count": 3,
                "flow_output_revision": 12,
                "succeeded_job_types": required_jobs,
                "active_leaf_count": 3,
                "vendor_row_count": 3,
                "current_vendor_count": 3,
                "supplier_row_count": 2,
                "project_row_count": 1,
                "vendor_revision": 13,
                "supplier_revision": 14,
                "project_revision": 15,
                "supplier_output_revision": 14,
                "supplier_vendor_revision": 13,
                "supplier_output_rows": 2,
                "supplier_operation_id": "operation-1",
                "project_output_revision": 15,
                "project_output_rows": 1,
                "project_operation_id": "operation-1",
            }
        ],
    ).source_projection_coverage()

    assert coverage["complete"] is True
    assert coverage["sources"][0]["missing_requirements"] == []


def test_postgres_source_projection_coverage_accepts_independent_current_project_rollup() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    coverage = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=lambda _query, _params: [
            {
                "source_key": "speed_lark",
                "revision": 9,
                "content_hash": "a" * 64,
                "row_count": 3,
                "source_batch_id": "batch-9",
                "active_row_count": 3,
                "fingerprint_row_count": 3,
                "fingerprint_missing_count": 0,
                "fingerprint_extra_count": 0,
                "flow_row_count": 3,
                "flow_missing_count": 0,
                "flow_extra_count": 0,
                "fingerprint_source_batch_id": "batch-9",
                "fingerprint_output_row_count": 3,
                "fingerprint_output_revision": 11,
                "flow_source_batch_id": "batch-9",
                "flow_output_row_count": 3,
                "flow_output_revision": 12,
                "succeeded_job_types": [
                    "fingerprint_source_rows",
                    "rebuild_split_rows",
                ],
                "active_leaf_count": 3,
                "vendor_row_count": 3,
                "current_vendor_count": 3,
                "supplier_row_count": 2,
                "project_row_count": 1,
                "vendor_revision": 13,
                "supplier_revision": 14,
                "project_revision": 15,
                "supplier_output_revision": 14,
                "supplier_vendor_revision": 13,
                "supplier_output_rows": 2,
                "supplier_operation_id": "operation-1",
                "project_output_revision": 15,
                "project_output_rows": 1,
                "project_operation_id": "operation-2",
            }
        ],
    ).source_projection_coverage()

    assert coverage["complete"] is True
    assert coverage["global_projection"]["missing_requirements"] == []


def test_postgres_contract_ledger_reads_editable_award_status() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    def runner(query: str, _params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        if "coalesce(max(revision)" in lowered:
            return [{"revision": 3, "generated_at": "2026-07-14T00:00:00+00:00"}]
        if "select id as row_key" in lowered and "from cloud_contract_ledger" in lowered:
            assert "project_name" in lowered
            assert "recognized_vendor_id" in lowered
            assert "recognized_vendor_name" in lowered
            assert "recognized_vendor_state" in lowered
            assert "cloud_custom_cell_values" in lowered
            row = {
                "row_key": "contract-1",
                "id": "contract-1",
                "project_id": "project-1",
                "project_name": "1049 Woodland AVE Menlo Park CA 95025",
                "contract_name": "Main scope",
                "vendor_name": "Raw Supplier",
                "recognized_vendor_id": "vendor-uid-1",
                "recognized_vendor_name": "Cailong Li",
                "recognized_vendor_state": "user",
                "contract_vendor_override_revision": 2,
                "revision": 3,
            }
            if "award_status" in lowered:
                row["award_status"] = "Awarded"
            return [row]
        if "from cloud_contract_ledger_lines" in lowered:
            return []
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example", query_runner=runner
    ).contract_ledger(project_ids=("project-1",))

    assert payload["contracts"][0]["award_status"] == "Awarded"
    assert payload["contracts"][0]["project_name"] == (
        "1049 Woodland AVE Menlo Park CA 95025"
    )
    assert payload["contracts"][0]["vendor_name"] == "Raw Supplier"
    assert payload["contracts"][0]["recognized_vendor_name"] == "Cailong Li"


def test_postgres_contract_ledger_empty_scope_reads_all_non_hidden_contracts() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    observed: list[tuple[str, tuple]] = []

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        observed.append((lowered, params))
        if "coalesce(max(revision)" in lowered:
            return [{"revision": 3, "generated_at": "2026-07-14T00:00:00+00:00"}]
        if "select id as row_key" in lowered:
            return [
                {
                    "row_key": "unassigned-contract",
                    "id": "unassigned-contract",
                    "project_id": "Legacy Project Name",
                    "revision": 3,
                }
            ]
        if "from cloud_contract_ledger_lines" in lowered:
            return []
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).contract_ledger(project_ids=())

    assert payload["contracts"][0]["id"] == "unassigned-contract"
    assert payload["project_ids"] == []
    assert all("project_id=any" not in query for query, _params in observed)
    assert all(params[0] == "local" for _query, params in observed)


def test_postgres_contract_ledger_scope_returns_only_matching_project_lines() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    observed: list[tuple[str, tuple]] = []

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        observed.append((lowered, params))
        if "coalesce(max(revision)" in lowered:
            return [{"revision": 4, "generated_at": "2026-07-14T00:00:00+00:00"}]
        if "select id as row_key" in lowered:
            return [
                {
                    "row_key": "contract-1",
                    "id": "contract-1",
                    "project_id": "project-2",
                    "contract_name": "Shared contract",
                    "contract_amount": "100.00",
                    "revision": 4,
                }
            ]
        if "select id, contract_id" in lowered:
            assert "from cloud_cost_code_dict scope_dictionary" in lowered
            return [
                {
                    "id": "line-1",
                    "contract_id": "contract-1",
                    "project_id": "project-1",
                    "project_name": "Project One",
                    "scope_cost_code": "01-100",
                    "scope_cost_code_description": "Concrete Labor",
                    "split_amount": "100.00",
                    "line_raw_json": {"user_edited": True},
                    "revision": 4,
                },
                {
                    "id": "line-2",
                    "contract_id": "contract-1",
                    "project_id": "project-2",
                    "project_name": "Project Two",
                    "scope_cost_code": "02-100",
                    "scope_cost_code_description": "Framing Labor",
                    "split_amount": "100.00",
                    "line_raw_json": {"user_edited": False},
                    "revision": 4,
                },
            ]
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example", query_runner=runner
    ).contract_ledger(project_ids=("project-1",))

    assert [row["id"] for row in payload["contracts"]] == ["contract-1"]
    assert payload["contracts"][0]["project_name"] == "Project One"
    assert [row["id"] for row in payload["lines"]] == ["line-1"]
    assert [row["split_amount"] for row in payload["lines"]] == ["100.00"]
    assert [row["scope_cost_code_description"] for row in payload["lines"]] == [
        "Concrete Labor"
    ]
    header_queries = [query for query, _params in observed if "cloud_contract_ledger.project_id" in query]
    assert header_queries
    assert all("or exists" in query for query in header_queries)
    whole_block_query = next(query for query, _params in observed if "select id, contract_id" in query)
    assert "contract_id=any" in whole_block_query
    line_revision_query = next(
        query
        for query, _params in observed
        if "coalesce(max(revision)" in query and "cloud_contract_ledger_lines" in query
    )
    assert "coalesce(" in line_revision_query
    assert "cloud_contract_ledger_lines.project_id" in line_revision_query
    assert "scoped_contract.project_id" in line_revision_query


def _worker_resolution_coverage(**overrides: int) -> dict[str, int]:
    counts = {
        "active_identity_count": 3,
        "current_resolution_count": 3,
        "missing_resolution_count": 0,
        "duplicate_resolution_count": 0,
        "stale_batch_count": 0,
        "stale_revision_count": 0,
        "missing_match_key_count": 0,
    }
    counts.update(overrides)
    return counts


def test_postgres_worker_roster_resolves_recognized_name_from_unique_supplier() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    def runner(query: str, _params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                    "vendor_master_revision": 8,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            assert "from cloud_cost_code_dict scope_dictionary" in lowered
            assert "from cloud_vendor_master recognized_vendor" in lowered
            assert "having count(*)=1" in lowered
            row = {
                "row_key": "worker-1",
                "id": "worker-1",
                "worker_name": "Worker A",
                "scope_cost_code": "01-100",
                "scope_cost_code_description": "Concrete Labor",
                "revision": 4,
            }
            if "nullif(raw_json,'')" in lowered and "::jsonb" in lowered:
                row["recognized_name"] = "W. A."
            return [row]
        if "as match_name" in lowered:
            return [{"match_name": "w. a."}]
        if "from business_flow_projection_leaf_rows" in lowered:
            assert "leaf.output_revision=%s" not in lowered
            assert _params == (
                "local",
                "local",
                ["w. a."],
            )
            assert "canonical_flow_cost_facts.v1" in lowered
            assert "fact.include_in_dynamic='yes'" in lowered
            assert "cell.column='include_in_dynamic'" not in lowered
            # Rejected/Recalled are defaults only.  A user override is already
            # resolved into the canonical fact, so consumers must not apply a
            # second hard status filter here.
            assert "not in ('rejected','recalled')" not in lowered
            assert "effective_match_key=any" in lowered
            return [{"payee_name": "W. A.", "applied_amount": 125}]
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider("postgresql://example", query_runner=runner).worker_roster()

    assert payload["rows"][0]["recognized_name"] == "W. A."
    assert payload["rows"][0]["scope_cost_code"] == "01-100"
    assert payload["rows"][0]["scope_cost_code_description"] == "Concrete Labor"
    assert payload["rows"][0]["wk_applied_amount"] == 125.0
    assert payload["component_revisions"] == {
        "worker": 4,
        "flow": 7,
        "vendor_resolution": 5,
        "vendor_master": 8,
    }


def test_postgres_worker_roster_filters_residual_blank_trade_duplicates() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    worker_query = ""

    def runner(query: str, _params: tuple) -> list[dict]:
        nonlocal worker_query
        lowered = " ".join(query.casefold().split())
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            worker_query = lowered
            return [
                {
                    "row_key": "worker-real",
                    "id": "worker-real",
                    "worker_name": "Worker A",
                    "labor_trade": "Framing",
                    "revision": 4,
                }
            ]
        if "as match_name" in lowered:
            return [{"match_name": "worker a"}]
        if "from business_flow_projection_leaf_rows" in lowered:
            return []
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).worker_roster()

    assert [row["id"] for row in payload["rows"]] == ["worker-real"]
    assert "btrim(coalesce(labor_trade,''))<>''" in worker_query
    assert "not exists" in worker_query
    assert "select min(fallback.id)" in worker_query
    assert 'order by worker_name collate "c",labor_trade collate "c",id' in worker_query


def test_postgres_worker_roster_applied_amount_matches_exact_p1_grouping() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    def runner(query: str, _params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            return [
                {
                    "row_key": "worker-a-trade-1",
                    "id": "worker-a-trade-1",
                    "worker_name": "Worker A",
                    "recognized_name": "Shared Supplier",
                    "labor_trade": "Carpentry",
                    "revision": 4,
                },
                {
                    "row_key": "worker-a-trade-2",
                    "id": "worker-a-trade-2",
                    "worker_name": "Worker A",
                    "recognized_name": "Shared Supplier",
                    "labor_trade": "Painting",
                    "revision": 4,
                },
                {
                    "row_key": "worker-b",
                    "id": "worker-b",
                    "worker_name": "Worker B",
                    "recognized_name": "Shared Supplier",
                    "labor_trade": "Electrical",
                    "revision": 4,
                },
                {
                    "row_key": "worker-c",
                    "id": "worker-c",
                    "worker_name": "Worker C",
                    "recognized_name": "Other Supplier",
                    "labor_trade": "Plumbing",
                    "revision": 4,
                },
            ]
        if "as match_name" in lowered:
            return [
                {"match_name": "shared supplier"},
                {"match_name": "other supplier"},
            ]
        if "from business_flow_projection_leaf_rows" in lowered:
            return [
                {"payee_name": "Shared Supplier", "applied_amount": 100},
                {"payee_name": " shared supplier ", "applied_amount": 25},
                {"payee_name": "Other Supplier", "applied_amount": 50},
            ]
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).worker_roster()

    rows = payload["rows"]
    assert [row["wk_applied_amount"] for row in rows] == [
        125.0,
        "",
        125.0,
        50.0,
    ]
    assert [row.get("_wk_match_key", "") for row in rows] == [
        "shared supplier",
        "",
        "shared supplier",
        "other supplier",
    ]
    footer_total = sum(
        row["wk_applied_amount"]
        for index, row in enumerate(rows)
        if row.get("_wk_match_key")
        and row["_wk_match_key"]
        not in {
            previous.get("_wk_match_key")
            for previous in rows[:index]
            if previous.get("_wk_match_key")
        }
    )
    assert footer_total == 175.0


def test_postgres_worker_roster_aggregates_only_names_on_the_current_page() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    applied_params: tuple = ()

    def runner(query: str, params: tuple) -> list[dict]:
        nonlocal applied_params
        lowered = " ".join(query.casefold().split())
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            return [
                {
                    "row_key": "worker-a",
                    "id": "worker-a",
                    "worker_name": "Worker A",
                    "recognized_name": "Vendor A",
                    "revision": 4,
                },
                {
                    "row_key": "worker-b",
                    "id": "worker-b",
                    "worker_name": "Worker B",
                    "recognized_name": "",
                    "revision": 4,
                },
                {
                    "row_key": "worker-c",
                    "id": "worker-c",
                    "worker_name": "Worker C",
                    "recognized_name": "Vendor C",
                    "revision": 4,
                },
            ]
        if "as match_name" in lowered:
            return [
                {"match_name": "vendor a"},
                {"match_name": "worker b"},
                {"match_name": "vendor c"},
            ]
        if "from business_flow_projection_leaf_rows" in lowered:
            applied_params = params
            assert "effective_match_key=any" in lowered
            return []
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).worker_roster(limit=2)

    assert payload["has_more"] is True
    assert [row["id"] for row in payload["rows"]] == ["worker-a", "worker-b"]
    assert applied_params == (
        "local",
        "local",
        ["vendor a", "worker b"],
    )


def test_postgres_worker_roster_limits_rows_and_amounts_to_selected_projects() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            return [
                {
                    "row_key": "worker-a",
                    "id": "worker-a",
                    "worker_name": "Worker A",
                    "recognized_name": "Vendor A",
                    "revision": 4,
                },
                {
                    "row_key": "worker-b",
                    "id": "worker-b",
                    "worker_name": "Worker B",
                    "recognized_name": "Vendor B",
                    "revision": 4,
                },
            ]
        if "from business_flow_projection_leaf_rows" in lowered:
            assert "canonical_flow_cost_facts.v1" in lowered
            assert "fact.project_id=any(%s)" in lowered
            assert params == (
                "local",
                "local",
                ["vendor a", "vendor b"],
                ["project-1"],
            )
            return [{"payee_name": "Vendor A", "applied_amount": 125}]
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).worker_roster(project_ids=("project-1",))

    assert payload["project_ids"] == ["project-1"]
    assert [row["id"] for row in payload["rows"]] == ["worker-a"]
    assert payload["rows"][0]["wk_applied_amount"] == 125.0


def test_postgres_worker_roster_does_not_prefilter_python_casefold_equivalents() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    applied_params: tuple = ()

    def runner(query: str, params: tuple) -> list[dict]:
        nonlocal applied_params
        lowered = " ".join(query.casefold().split())
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            return [
                {
                    "row_key": "worker-ss",
                    "id": "worker-ss",
                    "worker_name": "SS",
                    "recognized_name": "",
                    "revision": 4,
                }
            ]
        if "from business_vendor_resolution_rows" in lowered and "as match_name" in lowered:
            return [{"match_name": "ß"}]
        if "from source_transactions source" in lowered and "as match_name" in lowered:
            return []
        if "from business_flow_projection_leaf_rows" in lowered:
            applied_params = params
            return [{"payee_name": "ß", "applied_amount": 125}]
        raise AssertionError(lowered)

    payload = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).worker_roster()

    assert payload["rows"][0]["wk_applied_amount"] == 125.0
    assert applied_params == (
        "local",
        "local",
        ["ss"],
    )


@pytest.mark.parametrize(
    ("coverage", "diagnostic"),
    [
        (
            _worker_resolution_coverage(
                current_resolution_count=2,
                missing_resolution_count=1,
            ),
            "missing=1",
        ),
        (
            _worker_resolution_coverage(
                current_resolution_count=2,
                stale_batch_count=1,
            ),
            "stale_batch=1",
        ),
        (
            _worker_resolution_coverage(
                current_resolution_count=2,
                stale_revision_count=1,
            ),
            "stale_revision=1",
        ),
        (
            _worker_resolution_coverage(
                current_resolution_count=2,
                duplicate_resolution_count=1,
            ),
            "duplicate=1",
        ),
        (
            _worker_resolution_coverage(
                current_resolution_count=2,
                missing_match_key_count=1,
            ),
            "missing_key=1",
        ),
    ],
)
def test_postgres_worker_roster_fails_closed_for_incomplete_resolution_coverage(
    coverage: dict[str, int],
    diagnostic: str,
) -> None:
    from business_api.postgres_read_models import (
        PostgresReadModelProvider,
        ReadModelUnavailable,
    )

    observed_queries: list[str] = []

    def runner(query: str, _params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        observed_queries.append(lowered)
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 4,
                    "worker_generated_at": "2026-07-14T00:00:00+00:00",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [coverage]
        raise AssertionError(lowered)

    with pytest.raises(ReadModelUnavailable, match=diagnostic):
        PostgresReadModelProvider(
            "postgresql://example",
            query_runner=runner,
        ).worker_roster()

    assert len(observed_queries) == 2
    coverage_query = observed_queries[1]
    assert "source.source_batch_id" in coverage_query
    assert "distinct on (leaf.org_id,leaf.source_key,leaf.record_key)" in coverage_query
    assert "leaf.output_revision desc" in coverage_query
    assert "pg_get_constraintdef(constraint_row.oid,true)" in coverage_query
    assert "primary key (org_id, source_key, record_key)" in coverage_query
    assert "effective_match_key is null" in coverage_query


def test_postgres_worker_roster_matches_text_raw_json_schema() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    queries: list[str] = []

    def runner(query: str, _params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        queries.append(lowered)
        if "as worker_revision" in lowered:
            return [
                {
                    "worker_revision": 0,
                    "worker_generated_at": "",
                    "flow_revision": 7,
                    "flow_generated_at": "2026-07-14T00:01:00+00:00",
                    "vendor_resolution_revision": 5,
                    "vendor_resolution_batch_row_count": 3,
                }
            ]
        if "as active_identity_count" in lowered:
            return [_worker_resolution_coverage()]
        if "from cloud_worker_master" in lowered:
            return []
        if "from business_flow_projection_leaf_rows" in lowered:
            return []
        raise AssertionError(lowered)

    PostgresReadModelProvider("postgresql://example", query_runner=runner).worker_roster()

    worker_query = next(query for query in queries if "recognized_name" in query)
    assert "coalesce(nullif(raw_json,''),'{}')::jsonb" in worker_query


def test_postgres_read_model_provider_builds_presented_views_and_revisions() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    observed_queries: list[str] = []
    observed_calls: list[tuple[str, tuple]] = []
    persisted_summary = {
        "summary_project_id": "project-1",
        "summary_project_name": "Alpha",
        "summary_project_type": "Spec",
        "summary_cost_owner": "Owner A",
        "summary_paid_amount": 120.0,
        "summary_budget_amount": 1000.0,
        "summary_dynamic_cost": 250.0,
    }
    persisted_hash = canonical_content_hash(
        [{"project_id": "project-1", "values": persisted_summary}]
    )

    def runner(query: str, params: tuple) -> list[dict]:
        observed_queries.append(query.casefold())
        observed_calls.append((" ".join(query.casefold().split()), params))
        lowered = " ".join(query.casefold().split())
        if "business_project_rollup_snapshot_rows" in lowered:
            return [
                {
                    "output_revision": 17,
                    "row_count": 1,
                    "content_hash": persisted_hash,
                    "generated_at": "2026-07-15T00:00:00Z",
                    "project_id": "project-1",
                    "values": persisted_summary,
                }
            ]
        if (
            "from cloud_project_master p" in lowered
            and "left join cloud_project_profile" in lowered
        ):
            return [
                {
                    "project_id": "project-1",
                    "project_number": "P-001",
                    "project_name": "Alpha",
                    "project_raw_json": "{}",
                    "project_type": "Spec",
                    "cost_owner": "Owner A",
                    "latest_progress": "Framing",
                    "area_type": "building_area",
                    "main_living_area": 1000.0,
                    "main_garage_area": 200.0,
                    "adu_living_area": 300.0,
                    "adu_garage_area": 0.0,
                    "show_in_cost_summary": "yes",
                    "profile_revision": 4,
                    "override_pending_cost_revision": 5,
                    "override_pending_cost_note_revision": 6,
                }
            ]
        if "from cloud_custom_columns" in lowered and "project_info" in params:
            return [
                {
                    "org_id": "local",
                    "view_key": "project_info",
                    "column_key": "custom_note",
                    "label": "Note",
                    "value_type": "text",
                    "order_index": 1,
                    "revision": 3,
                    "is_deleted": 0,
                }
            ]
        if "from cloud_custom_columns" in lowered and "cost_summary" in params:
            return [
                {
                    "org_id": "local",
                    "view_key": "cost_summary",
                    "column_key": "custom_note",
                    "label": "Note",
                    "value_type": "text",
                    "order_index": 1,
                    "revision": 3,
                    "is_deleted": 0,
                }
            ]
        if "from business_revisions" in lowered:
            requested = set(params[0])
            rows = []
            for key, revision in {
                "custom_cell_value:project_info:project-1:custom_note": 2,
                "custom_cell_value:cost_summary:project-1:custom_note": 7,
                "project_cost_override:project-1:override_pending_cost": 5,
                "project_cost_override:project-1:override_pending_cost_note": 6,
            }.items():
                if key in requested:
                    rows.append({"entity_key": key, "revision": revision})
            return rows
        if "from business_flow_projection_leaf_rows" in lowered:
            return [{"project_id": "project-1", "paid_amount": 120.0}]
        if "from cloud_project_budget_versions" in lowered:
            return [{"project_id": "project-1", "budget_amount": 1000.0}]
        if "from business_project_rollup_rows" in lowered:
            return [{"project_id": "project-1", "dynamic_cost": 250.0}]
        if "from cloud_user_column_preferences" in lowered:
            return [{"preferences_json": {"hidden_columns": ["summary_budget_overrun"]}}]
        return []

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)
    user = UserContext(
        user_id="user-1",
        role="editor",
        display_name="Tester",
        project_ids=["project-1"],
    )

    project_info = provider.project_info()
    cost_summary = provider.cost_summary(user=user, project_ids=("project-1",))

    assert project_info["rows"][0]["values"]["project_name"] == "Alpha"
    assert project_info["rows"][0]["values"]["building_area"] == 1500.0
    assert project_info["rows"][0]["values"]["area_type"] == "building_area"
    assert project_info["rows"][0]["values"]["show_in_cost_summary"] == "yes"
    assert project_info["rows"][0]["values"]["is_sub_row"] is False
    assert project_info["entity_revisions"] == {
        "project-1": 4,
        "project_info:project-1:custom_note": 2,
    }
    assert cost_summary["rows"][0]["values"]["summary_project_name"] == "Alpha"
    assert cost_summary["rows"][0]["values"]["summary_paid_amount"] == 120.0
    assert cost_summary["rows"][0]["values"]["summary_budget_amount"] == 1000.0
    assert not any("from business_flow_projection_leaf_rows" in query for query in observed_queries)
    assert not any("from split_rows" in query for query in observed_queries)
    assert any("business_project_rollup_snapshot_rows" in query for query in observed_queries)
    assert not any("from cloud_cost_snapshots" in query for query in observed_queries)
    snapshot_queries = [query for query, params in observed_calls if params == ("local",)]
    assert any("business_project_rollup_snapshot_rows" in query for query in snapshot_queries)
    assert cost_summary["hidden_columns"] == ["summary_budget_overrun"]
    assert cost_summary["entity_revisions"] == {
        "project-1:override_pending_cost": 5,
        "project-1:override_pending_cost_note": 6,
        "cost_summary:project-1:custom_note": 7,
    }


def test_postgres_cost_summary_reads_one_complete_immutable_projection() -> None:
    from business_api.change_events import canonical_content_hash
    from business_api.postgres_read_models import PostgresReadModelProvider

    values = {
        "summary_project_id": "project-1",
        "summary_project_name": "Persisted Alpha",
        "summary_project_type": "Spec",
        "summary_cost_owner": "Owner A",
        "summary_budget_amount": 2000.0,
        "summary_dynamic_cost": 800.0,
        "summary_incurred_cost": 500.0,
        "summary_pending_cost": 1500.0,
        "summary_budget_overrun": 0.0,
        "summary_budget_surplus": 1500.0,
        "summary_remaining_payment": 300.0,
        "summary_show_in_cost_summary": True,
    }
    hidden_values = {
        **values,
        "summary_project_id": "project-hidden",
        "summary_project_name": "Hidden authority",
        "summary_show_in_cost_summary": False,
    }
    content_hash = canonical_content_hash(
        [
            {"project_id": "project-1", "values": values},
            {"project_id": "project-hidden", "values": hidden_values},
        ]
    )
    observed: list[str] = []

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        observed.append(lowered)
        if "business_project_rollup_snapshot_rows" in lowered:
            return [
                {
                    "output_revision": 19,
                    "row_count": 2,
                    "content_hash": content_hash,
                    "generated_at": "2026-07-15T00:00:00Z",
                    "project_id": "project-1",
                    "values": values,
                },
                {
                    "output_revision": 19,
                    "row_count": 2,
                    "content_hash": content_hash,
                    "generated_at": "2026-07-15T00:00:00Z",
                    "project_id": "project-hidden",
                    "values": hidden_values,
                },
            ]
        if "from cloud_custom_columns" in lowered:
            return []
        if "from cloud_user_column_preferences" in lowered:
            return []
        if "from business_revisions" in lowered:
            return []
        if any(
            marker in lowered
            for marker in (
                "from cloud_project_master p",
                "from business_flow_projection_leaf_rows",
                "from cloud_project_budget_versions",
            )
        ):
            raise AssertionError("cost summary must not run live aggregation queries")
        return []

    user = UserContext(
        user_id="user-1",
        role="editor",
        display_name="Tester",
        project_ids=["project-1"],
    )
    view = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    ).cost_summary(user=user)

    assert view["projection_revision"] == "cost_summary:19"
    assert view["content_hash"] == content_hash
    assert view["rows"][0]["values"] == values
    assert view["eligible_project_ids"] == ["project-1"]
    assert view["rows"][0]["project_revision"] == 19
    assert any("business_project_rollup_snapshot_rows" in query for query in observed)


def test_postgres_read_model_provider_fails_closed_for_required_snapshot_tables() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider

    class UndefinedTable(Exception):
        sqlstate = "42P01"

    def runner(query: str, params: tuple) -> list[dict]:
        del params
        lowered = " ".join(query.casefold().split())
        if (
            "from cloud_project_master p" in lowered
            and "left join cloud_project_profile" in lowered
        ):
            return [
                {
                    "project_id": "project-1",
                    "project_number": "P-001",
                    "project_name": "Alpha",
                    "project_raw_json": "{}",
                    "cost_owner": "Owner A",
                    "show_in_cost_summary": "yes",
                    "profile_revision": 1,
                }
            ]
        if any(
            table_name in lowered
            for table_name in (
                "cloud_custom_columns",
                "cloud_user_column_preferences",
                "business_flow_projection_leaf_rows",
                "cloud_project_budget_versions",
                "business_project_rollup_rows",
                "data_source_meta",
                "cloud_off_process_cost",
            )
        ):
            raise UndefinedTable()
        if "from business_revisions" in lowered:
            return []
        return []

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)
    user = UserContext(
        user_id="user-1",
        role="editor",
        display_name="Tester",
        project_ids=["project-1"],
    )

    project_info = provider.project_info()
    with pytest.raises(ReadModelUnavailable, match="snapshot is unavailable"):
        provider.cost_summary(user=user)
    with pytest.raises(ReadModelUnavailable, match="off-process snapshot is unavailable"):
        provider.off_process_costs()

    assert project_info["custom_columns"] == []
