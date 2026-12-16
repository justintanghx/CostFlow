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


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("fail", [False, True, "consumer"])
def test_postgres_read_conversion_does_not_retain_complete_driver_row_list(monkeypatch, active, fail):
    import weakref
    from contextlib import closing, contextmanager
    from types import SimpleNamespace

    from business_api.postgres_read_models import PostgresReadModelProvider

    class Row(dict):
        pass

    closed = []
    first = []

    class Cursor:
        def execute(self, query, params):
            assert (query, params) == ("select fixture", ())

        def fetchall(self):
            raise AssertionError("whole driver row list retained alongside converted rows")

        def __iter__(self):
            for index in range(3):
                if index == 2:
                    assert first[0]() is None
                    if fail:
                        raise ValueError("conversion source failed")
                row = Row(id=index, amount=Decimal("1.25"), date=datetime(2026, 9, 16, tzinfo=UTC))
                if index == 0:
                    first.append(weakref.ref(row))
                yield row

    @contextmanager
    def cursor():
        try:
            yield Cursor()
        finally:
            closed.append("cursor")

    connection = SimpleNamespace(cursor=cursor)

    @contextmanager
    def acquire(**kwargs):
        try:
            yield connection
        finally:
            closed.append("connection")

    provider = PostgresReadModelProvider("postgresql://unused")
    monkeypatch.setattr(provider, "_connection_pool", lambda: SimpleNamespace(connection=acquire))
    metrics = []
    monkeypatch.setattr(provider, "_record_query_metrics", lambda **entry: metrics.append(entry))
    if active:
        provider._read_context.connection = connection
    if fail == "consumer":
        with pytest.raises(ValueError, match="consumer rejected row"):
            with closing(provider._iter_rows("select fixture", ())) as rows:
                next(rows)
                raise ValueError("consumer rejected row")
    elif fail:
        with pytest.raises(ValueError, match="conversion source failed"):
            provider._fetchall("select fixture", ())
    else:
        result = provider._fetchall("select fixture", ())
        assert result == [{"id": index, "amount": 1.25, "date": "2026-09-16T00:00:00+00:00"} for index in range(3)]
    assert closed == (["cursor"] if active else ["cursor", "connection"])
    assert len(metrics) == 1 and metrics[0]["failed"] is (fail is True)


@pytest.mark.parametrize("early_close", [False, True])
def test_postgres_stream_query_timing_excludes_consumer_work(monkeypatch, early_close):
    from contextlib import closing

    from business_api import postgres_read_models as module

    clock = [0.0]
    monkeypatch.setattr(module.time, "perf_counter", lambda: clock[0])

    def query_runner(query, params):
        clock[0] += 2.0
        yield {"id": 1}
        clock[0] += 3.0
        yield {"id": 2}

    provider = module.PostgresReadModelProvider("postgresql://unused", query_runner=query_runner)
    metrics = []
    monkeypatch.setattr(provider, "_record_query_metrics", lambda **entry: metrics.append(entry))
    with closing(provider._iter_rows("fixture", ())) as rows:
        assert next(rows) == {"id": 1}
        clock[0] += 100.0
        if not early_close:
            assert next(rows) == {"id": 2}
            clock[0] += 200.0
            assert list(rows) == []
    assert metrics == [{"pool_wait_seconds": 0.0,
                        "query_seconds": 2.0 if early_close else 5.0, "failed": False}]


def test_complete_flow_scan_releases_raw_rows_and_preserves_inventory():
    import weakref

    from business_api.postgres_read_models import PostgresReadModelProvider, _flow_detail

    class Row(dict):
        pass

    source = [
        {"row_id": "a", "record_id": 1, "source_key": "ramp", "record_key": "shared",
         "is_leaf": True, "split_amount": "1.235", "flow_amount": "5", "canonical_content_row": "first"},
        {"row_id": "b", "record_id": 1, "source_key": "ramp", "record_key": "shared",
         "is_leaf": True, "split_amount": "2.235", "flow_amount": "5", "canonical_content_row": "second"},
        {"row_id": "c", "record_id": 2, "source_key": "ramp", "record_key": "other",
         "is_leaf": False, "split_amount": "9", "flow_amount": "-1", "canonical_content_row": "third"},
    ]
    references = []

    def rows():
        for index, values in enumerate(source):
            if index == 2:
                assert references[0]() is None, "complete raw collection retained"
            row = Row(values)
            references.append(weakref.ref(row))
            yield row

    details, inventory = PostgresReadModelProvider._complete_flow_details_from_rows(rows())
    assert details == [_flow_detail(row) for row in source]
    assert inventory == PostgresReadModelProvider._flow_inventory_from_rows(source, retain_inventory=False)
    assert all(reference() is None for reference in references)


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
    assert "case when leaf.recognized_cost_code_state='original' then leaf.recognized_cost_code_desc end" in recognized_cell
    assert recognized_cell.count("leaf.recognized_cost_code_desc") == 1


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
        if "/* empty_flow_candidates */" in query:
            return []
        assert "source_projection_coverage" in query
        assert "join business_compute_jobs job using(job_id)" not in query
        assert "resolution.recognition_schema_version=%s" in query
        assert params[:-1] == ("local",) * 4 + ("vendor_names.v16", "local", "local")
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
        if "/* empty_flow_candidates */" in query:
            return []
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
        query_runner=lambda _query, _params: [] if "/* empty_flow_candidates */" in _query else [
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
        query_runner=lambda _query, _params: [] if "/* empty_flow_candidates */" in _query else [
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
        if "contract_page_directories" in lowered:
            assert "recognized_vendor_id" in lowered and "recognized_vendor_name" in lowered
            assert "recognized_vendor_state" in lowered and "cloud_custom_cell_values" in lowered
            return [{"id": "contract-1", "project_name": "1049 Woodland AVE Menlo Park CA 95025",
                     "recognized_vendor_id": "vendor-uid-1", "recognized_vendor_name": "Cailong Li",
                     "recognized_vendor_state": "user", "contract_vendor_override_revision": 2}]
        if "select id as row_key" in lowered and "from cloud_contract_ledger" in lowered:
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
        if "contract_page_directories" in lowered:
            return [{"id": "unassigned-contract", "project_name": "", "project_ids": []}]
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
        if "contract_page_directories" in lowered:
            return [{"id": "contract-1", "project_name": "Project One | Project Two",
                     "project_ids": ["project-1", "project-2"]}]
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


















def test_postgres_read_model_provider_builds_presented_views_and_revisions() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.project_grouping import project_directory_sql

    directory_source = "from " + " ".join(project_directory_sql().casefold().split()) + " p"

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
        if "from unnest" in lowered and "left join cloud_project_profile" in lowered:
            return [{"project_id": "project-1", "project_type": "Spec", "cost_owner": "Owner A", "revision": 4}]
        if "business_project_financial_snapshot_read" in lowered:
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
            directory_source in lowered
            and "left join cloud_project_profile" in lowered
        ):
            assert params == ("local",)
            assert "where p.org_id = %s and coalesce(p.is_deleted, 0) = 0" in lowered
            assert "pp.org_id = p.org_id" in lowered and "coalesce(pp.is_deleted, 0) = 0" in lowered
            assert "'raw:' || btrim(leaf.recognized_project_name)" in lowered
            assert "source.org_id=leaf.org_id" in lowered and "coalesce(source.is_deleted,0)=0" in lowered
            assert "coalesce(leaf.recognized_project_state,'')<>'ignored'" in lowered
            assert "sum(" not in lowered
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
    summary_start = len(observed_queries)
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
    assert cost_summary["rows"][0]["profile_revision"] == 4
    assert cost_summary["rows"][0]["values"]["summary_paid_amount"] == 120.0
    assert cost_summary["rows"][0]["values"]["summary_budget_amount"] == 1000.0
    # Project Info discovers raw-name groups; summary amounts still use only sealed facts.
    assert not any("from business_flow_projection_leaf_rows" in query for query in observed_queries[summary_start:])
    assert not any("from split_rows" in query for query in observed_queries)
    assert any("business_project_financial_snapshot_read" in query for query in observed_queries)
    assert not any("from cloud_cost_snapshots" in query for query in observed_queries)
    snapshot_queries = [query for query, params in observed_calls if params == ("local", "local", "local")]
    assert any("business_project_financial_snapshot_read" in query and "business_project_financial_heads" in query
               and "cloud_project_profile" in query for query in snapshot_queries)
    assert cost_summary["hidden_columns"] == ["summary_budget_overrun"]
    assert cost_summary["entity_revisions"] == {
        "project-1:override_pending_cost": 5,
        "project-1:override_pending_cost_note": 6,
        "cost_summary:project-1:custom_note": 7,
    }


@pytest.mark.parametrize("profile_type", ["Spec", "Changed"])
def test_postgres_cost_summary_reads_one_complete_immutable_projection(profile_type) -> None:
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
        if "from unnest" in lowered and "left join cloud_project_profile" in lowered:
            return [{"project_id": pid, "project_type": profile_type, "cost_owner": "Owner A", "revision": 3,
                     "display_project_uid": pid, "display_project_number": "P-001",
                     "display_project_name": "Current Alpha"} for pid in params[0]]
        if "business_project_financial_snapshot_read" in lowered:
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
    provider = PostgresReadModelProvider(
        "postgresql://example",
        query_runner=runner,
    )
    if profile_type != "Spec":
        from business_api.read_models import ReadModelPending

        with pytest.raises(ReadModelPending, match="profile publication is pending"):
            provider.cost_summary(user=user)
        return
    view = provider.cost_summary(user=user)

    assert view["projection_revision"] == "cost_summary:19"
    assert view["content_hash"] == content_hash
    assert view["rows"][0]["values"] == {**values, "summary_project_number": "P-001",
                                           "summary_project_name": "Current Alpha"}
    assert view["eligible_project_ids"] == ["project-1"]
    assert view["rows"][0]["project_revision"] == 19
    assert view["rows"][0]["profile_revision"] == 3
    assert any("business_project_financial_snapshot_read" in query for query in observed)


def test_postgres_read_model_provider_fails_closed_for_required_snapshot_tables() -> None:
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.project_grouping import project_directory_sql

    directory_source = "from " + " ".join(project_directory_sql().casefold().split()) + " p"
    missing_queries = []

    class UndefinedTable(Exception):
        sqlstate = "42P01"

    def runner(query: str, params: tuple) -> list[dict]:
        lowered = " ".join(query.casefold().split())
        if (
            directory_source in lowered
            and "left join cloud_project_profile" in lowered
        ):
            assert params == ("local",)
            assert "where p.org_id = %s and coalesce(p.is_deleted, 0) = 0" in lowered
            assert "pp.org_id = p.org_id" in lowered and "coalesce(pp.is_deleted, 0) = 0" in lowered
            assert "'raw:' || btrim(leaf.recognized_project_name)" in lowered
            assert "source.org_id=leaf.org_id" in lowered and "coalesce(source.is_deleted,0)=0" in lowered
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
                "business_project_financial_snapshot_read",
                "data_source_meta",
                "cloud_off_process_cost",
            )
        ):
            missing_queries.append(lowered)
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
    with pytest.raises(ReadModelUnavailable, match="^project financial snapshot schema is unavailable$") as missing:
        provider.cost_summary(user=user)
    assert isinstance(missing.value.__cause__, UndefinedTable)
    with pytest.raises(ReadModelUnavailable, match="off-process snapshot is unavailable"):
        provider.off_process_costs()

    assert project_info["custom_columns"] == []
    assert any("business_project_financial_snapshot_read" in query for query in missing_queries)
    assert any("cloud_off_process_cost" in query for query in missing_queries)


def test_postgres_project_info_does_not_display_internal_id_as_number():
    from business_api.postgres_read_models import PostgresReadModelProvider, _project_info_values
    identity = "0fd27f8e-5a3e-5f39-9823-973635b803c3"
    for number in (None, "", "S0326"):
        values = _project_info_values({"project_id": identity, "project_number": number})
        assert values["project_id"] == identity
        assert values["project_number"] == (number or "")
    def runner(sql, params):
        assert "coalesce(p.project_number, '') as project_number" in sql
        return [{"project_id": identity, "project_number": ""}]
    provider = PostgresReadModelProvider("", query_runner=runner)
    rows = provider._project_rows(include_sub_rows=True)
    assert rows[0]["project_number"] == ""


def test_standard_name_capture_preserves_source_display_number_without_changing_identity():
    from costflow.integrations.lark_master_candidates import MasterCandidateMapper
    mapper = MasterCandidateMapper(tenant="tenant", document_token="document", sheet_id="sheet",
                                  source_id="project_master", stable_project_identity=True,
                                  project_hierarchy=True)
    for letter, header in mapper.columns.items():
        value = {"Project ID": "S0357", "Name": "1371 Juanita Way", "Parent ID": ""}.get(header, "")
        mapper.add_page(f"sheet!{letter}1:{letter}2", [[header], [value]], [])
    candidate, = mapper.candidates()
    assert candidate["values"] == {"project_name": "1371 Juanita Way", "project_number": "S0357"}
    assert candidate["identity"] == ["tenant", "international", "document", "sheet", "project-id:S0357"]
    assert candidate["parent_source_id"] == ""
    mapper.observed["A"][2] = " "
    for prior in (None, {"1371 Juanita": "S0357"}, {"1371 Juanita WAY": "S0357"}):
        with pytest.raises(ValueError, match="source_id_invalid"):
            mapper.candidates(previous_project_ids=prior)
    recovered, = mapper.candidates(previous_project_ids={"1371 Juanita Way": "S0357"})
    assert recovered == candidate
    assert mapper.observed["A"][2] == " "


def test_directory_receipt_replays_exact_contract_stage_without_accepting_other_jobs():
    import asyncio

    from business_api.api_source_nightly_schedule import source_import_jobs
    from business_api.api_source_nightly_worker import (
        OriginalMasterImportAdapter,
        SourceQualificationError,
    )
    from business_api.flow_contract_scope import with_project_contract_refresh
    from business_api.impact import ImpactGraph

    class Cursor:
        async def execute(self, query):
            assert "cloud_contract_ledger" in query

        async def fetchone(self):
            return {"active": True}

    adapter = object.__new__(OriginalMasterImportAdapter)
    adapter.source_id = "project_master"
    adapter.impact_graph = ImpactGraph()
    base = adapter._impact(adapter.source_id)
    expanded = asyncio.run(with_project_contract_refresh(Cursor(), base))
    assert expanded.compute_jobs == source_import_jobs(adapter.source_id, adapter.impact_graph)
    assert expanded.compute_jobs[2] == "recalculate_contract_rollups"
    for expected in (base, expanded):
        result = dict(entity_type=adapter.source_id, business_changed=True, impacted=expected.model_dump(),
                      queued_jobs=[dict(job_id=f"{i:032x}", job_type=k) for i, k in enumerate(expected.compute_jobs)])
        jobs = adapter._receipt_impact(result).compute_jobs
        assert len(adapter._job_ids(result, jobs)) == len(expected.compute_jobs)
        result["queued_jobs"][2]["job_type"] = "publish_runtime_transfer"
        with pytest.raises(SourceQualificationError, match="jobs_unverified"):
            adapter._job_ids(result, adapter._receipt_impact(result).compute_jobs)


def test_registered_project_directory_accepts_only_truly_empty_b1(monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from types import SimpleNamespace

    from costflow.integrations.lark_api_capture import CaptureError
    from costflow.integrations.lark_nightly_collector import LarkLiveCapture, LarkNightlyCollector

    headers = ["Project ID", None, "Parent ID", "Category", "Project status", "Type/New address"]
    row = ["P1", "Example", "", "", "", ""]
    captured, mapped = {}, []
    b_formula = None

    async def resolve(reader, registration):
        return registration

    async def sheets(reader, token):
        from costflow.integrations.lark_api_registry import registered_sources
        return [s.sheet_id for s in registered_sources() if s.source_id == "project_master"]

    async def sheet(reader, token, sheet_id, callback, *, columns):
        for index in columns:
            col = chr(64 + index)
            first = headers[index - 1]
            await callback(f"{sheet_id}!{col}1:{col}2", [[first], [row[index - 1]]],
                           [[b_formula if col == "B" else first]])
        return SimpleNamespace(semantic_hash="original", revision=3)

    async def observe(name, token, sheet_id, proof, region, values, formulas):
        captured[region.split("!")[1]] = values

    async def candidates(name, results):
        mapped.extend(results)

    monkeypatch.setattr(LarkLiveCapture, "resolve", resolve)
    monkeypatch.setattr(LarkLiveCapture, "sheets", sheets)
    monkeypatch.setattr(LarkLiveCapture, "sheet", sheet)
    collector = LarkNightlyCollector(transport_factory=nullcontext,
        sink=SimpleNamespace(sheet_page=observe, master_candidates=candidates),
        capture_unit="master:project_master", stable_project_identity=True, project_hierarchy=True)
    asyncio.run(collector(None))
    assert captured["B1:B2"] == [[None], ["Example"]]
    assert mapped[0]["values"] == {"project_name": "Example", "project_number": "P1"}
    for heading, formula, parent_heading in (
        ("Address", None, "Parent ID"), (None, '=""', "Parent ID"), (None, None, "Parent"),
    ):
        headers[1], b_formula, headers[2] = heading, formula, parent_heading
        with pytest.raises(CaptureError, match="lark_master_header_changed"):
            asyncio.run(collector(None))
    assert len(mapped) == 1


def test_bound_project_display_number_update_preserves_uid_and_manual_source():
    import asyncio

    from business_api.file_imports import _apply_project_master
    class Cursor:
        def __init__(self):
            self.writes = []
        async def execute(self, statement, params=None):
            self.writes.append((statement, params))
        async def fetchall(self):
            return [{"project_id": "stable-uid", "project_name": "1371 Juanita Way",
                     "project_number": "", "raw_json": {"manual_group": "retained"},
                     "source": "manual", "revision": 4, "is_deleted": 0}]
        async def fetchone(self):
            return {"revision": 5}
    cur = Cursor()
    changed = []
    result = asyncio.run(_apply_project_master(cur,
        [{"project_name": "1371 Juanita Way", "project_number": "S0357"}],
        bound_ids=("stable-uid",), allow_bound_manual=True, changed_rows=changed))
    assert result == 1 and changed == ["stable-uid"]
    write = next(params for query, params in cur.writes if "insert into cloud_project_master" in query)
    assert write[1:4] == ("stable-uid", "S0357", "1371 Juanita Way")
    assert '"manual_group": "retained"' in write[4]
    assert write[5] == "manual"


def test_contract_ledger_original_name_header_and_line_are_displayed_without_fake_master():
    from business_api.postgres_read_models import PostgresReadModelProvider

    observed = []

    def runner(query, params):
        sql = " ".join(query.casefold().split())
        observed.append(sql)
        if "coalesce(max(revision)" in sql:
            return [{"revision": 1, "generated_at": "2026-11-14T00:00:00+00:00"}]
        if "contract_page_directories" in sql:
            assert "left(members.project_id,4)='raw:'" in sql
            assert "substring(members.project_id from 5)" in sql
            assert "coalesce(nullif(project.project_name,''), case" in sql
            return [{"id": "raw-contract", "project_name": "345 Morse", "project_ids": ["raw:345 Morse"]}]
        if "select id as row_key" in sql:
            assert ["raw:345 Morse"] in params
            return [{"row_key": "raw-contract", "id": "raw-contract", "project_id": "raw:345 Morse",
                     "contract_name": "Original name scope", "contract_amount": "1755.29", "revision": 1}]
        if "select id, contract_id" in sql:
            assert "left(cloud_contract_ledger_lines.project_id,4)='raw:'" in sql
            assert "substring(cloud_contract_ledger_lines.project_id from 5)" in sql
            return [{"id": "raw-line", "contract_id": "raw-contract", "project_id": "raw:345 Morse",
                     "project_name": "345 Morse", "scope_cost_code": "01-100", "split_amount": "1755.29",
                     "line_raw_json": {"user_edited": True}, "revision": 1}]
        raise AssertionError(sql)

    payload = PostgresReadModelProvider("postgresql://example", query_runner=runner).contract_ledger(
        project_ids=("raw:345 Morse",))
    assert payload["contracts"][0]["project_id"] == "raw:345 Morse"
    assert payload["contracts"][0]["project_name"] == "345 Morse"
    assert payload["lines"][0]["project_name"] == "345 Morse"
    assert payload["lines"][0]["split_amount"] == "1755.29"
    assert payload["lines"][0]["line_raw_json"] == {"user_edited": True}
    assert all("insert into cloud_project_master" not in sql for sql in observed)


def test_flow_published_basis_alias_and_hash_use_the_same_derived_value():
    from copy import deepcopy

    from business_api.postgres_read_models import (
        _flow_canonical_row_sql,
        _flow_detail,
        _flow_details_content_hash,
        _flow_query_cell_sql,
    )
    from tests.test_contract_display import _published_kirk_display_rows

    rows = _published_kirk_display_rows()
    originals = deepcopy(rows)
    for row in rows:
        row["split_project_name"] = row["project_name"]
        row["include_in_dynamic"] = "yes"
        row["contract_ids_json"] = json.dumps(row.pop("contract_ids"))
        row.pop("contract_allocations")
    details = [_flow_detail(row) for row in rows]
    assert [row["split_basis"] for row in details] == ["same_project_supplier_candidates"] * 5
    assert [row["warning_flags"] for row in details] == [row["warning_flags"] for row in originals]
    assert all(row["split_basis"] != "source_contract_change_order_conflict" for row in details)
    unchanged_values = deepcopy(details)
    for row in unchanged_values:
        row["split_basis"] = "source_contract_change_order_conflict"
        row["contract_allocations"] = []
    assert _flow_details_content_hash(details) != _flow_details_content_hash(unchanged_values)
    raw = deepcopy(rows[0])
    raw.pop("project_id")
    assert not raw["recognized_project_id"]
    assert _flow_detail(raw)["split_basis"] == "same_project_supplier_candidates"
    raw["recognized_project_name"] = "125 Kirk Ave"
    assert _flow_detail(raw)["split_basis"] == "source_contract_change_order_conflict"
    raw = {**deepcopy(rows[0]), "override_contract_ids_json": "[]"}
    assert _flow_detail(raw)["split_basis"] == "source_contract_change_order_conflict"
    expression = _flow_query_cell_sql("split_basis")
    assert expression in _flow_canonical_row_sql()
    assert "attribution.allocations_json" in expression
    assert "jsonb_array_length" in expression
    assert "cloud_contract_ledger" not in expression  # Read published evidence, never rematch.


def test_flow_noncanonical_attribution_text_keeps_review_through_runtime():
    from copy import deepcopy

    from business_api.authority_jobs import _json
    from business_api.postgres_read_models import _flow_detail, _flow_query_cell_sql
    from costflow.services.runtime_presentation import flow_display_aliases
    from tests.test_contract_display import _published_kirk_display_rows

    row = _published_kirk_display_rows()[0]
    row.update(split_project_name=row["project_name"], include_in_dynamic="yes")
    row["contract_ids_json"] = _json(row["contract_ids"])
    published = row["contract_allocations"]
    assert row["contract_allocations_json"] == _json(published)
    variants = ("{", "[" * 20_000, json.dumps(published), json.dumps(published, indent=2),
                json.dumps(published, ensure_ascii=False, separators=(",", ":")))
    for raw_text in variants:
        assert raw_text != row["contract_allocations_json"]
        raw = {**deepcopy(row), "contract_allocations_json": raw_text}
        detail = _flow_detail(raw)
        assert detail["split_basis"] == "source_contract_change_order_conflict"
        assert "contract_allocations_json" not in detail
        assert "override_contract_ids_json" not in detail
        assert flow_display_aliases(detail)["split_basis"] == "source_contract_change_order_conflict"
        assert detail["warning_flags"] == row["warning_flags"]
    expression = _flow_query_cell_sql("split_basis")
    assert "attribution.allocations_json=" in expression
    assert "attribution.allocations_json,'[]')::json" not in expression
    assert "with ordinality entries(item,ordinal)" in expression


def _unbound_vendor_display_cases():
    # Eleven actual Kirk leaves from the saved 5d60 normal-provider read.
    # Only the minimal display fields are retained; no business rows are edited.
    vendors = {
        "pacific": ("Pacific InterWest Building Consultants, Inc.", "Pacific Interwest"),
        "kdw": ("KDW Construction", "KDW CONSTRCUTION, LLC"),
        "blue": ("Blue Mountain Construction Services", "Blue Mountain Construction"),
    }
    identities = (
        ("2094385164246491180-L1", "pacific"), ("3211811687702935748-L1", "pacific"),
        ("4386556858176671931-SRC-94c82220a5da49541830", "kdw"),
        ("4386556858176671931-SRC-3be54922cbec012dbe67", "kdw"),
        ("4573665370355214853-SRC-10b1a7ae77efd306eb89", "pacific"),
        ("4573665370355214853-SRC-10356653bb441a7fcfee", "pacific"),
        ("6739497728879976809-L1", "blue"),
        ("7420250434137778744-SRC-de7304ae1cf4cc74488d", "blue"),
        ("7420250434137778744-SRC-9c88922a0d3562306720", "blue"),
        ("8097981985065872097-SRC-5714ae5804159add5666", "kdw"),
        ("8097981985065872097-SRC-c07399a7c749e9d4677c", "kdw"),
    )
    cases = [(row_id, "", "suggested", *vendors[key], {}, vendors[key][1]) for row_id, key in identities]
    # Preserve the current presenter semantics, including user/clear behavior.
    cases.extend((label, vendor_id, state, name, payee, overrides, expected) for
        label, vendor_id, state, name, payee, overrides, expected in (
        ("confirmed", "VEN-1", "confirmed", "Named", "Raw", {}, "Named"),
        ("user-no-id", "", "user", "User choice", "Raw", {}, "User choice"),
        ("user-clear", "", "user", "", "Raw", {}, "Raw"),
        ("ignored-no-id", "", "ignored", "Ignored suggestion", "Raw", {}, "Raw"),
        ("ignored-id-retained", "VEN-1", "ignored", "Named", "Raw", {}, "Named"),
        ("no-raw-payee", "", "suggested", "Suggestion", "", {}, ""),
        ("manual-name", "", "suggested", "Suggestion", "Raw", {"recognized_vendor_name": "Manual"}, "Manual"),
        ("manual-name-clear", "VEN-1", "confirmed", "Named", "Raw", {"recognized_vendor_name": ""}, "Raw"),
        ("manual-id-clear", "VEN-1", "confirmed", "Named", "Raw", {"recognized_vendor_id": ""}, "Raw"),
        ("manual-name-null", "VEN-1", "confirmed", "Named", "Raw", {"recognized_vendor_name": None}, "Raw"),
        ("manual-id-null", "VEN-1", "confirmed", "Named", "Raw", {"recognized_vendor_id": None}, "Raw"),
        ("manual-id", "", "suggested", "Suggestion", "Raw", {"recognized_vendor_id": "VEN-2"}, "Suggestion"),
        ("trim", "  ", " suggested ", " Named ", " Raw ", {}, "Raw"),
    ))
    return cases


def test_flow_native_hash_preserves_the_formal_runtime_authority_sources():
    from copy import deepcopy

    from business_api.postgres_read_models import _flow_detail, _flow_details_content_hash
    from business_api.runtime_snapshot_builder import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import canonical_flow_content_hash
    from costflow.services.runtime_presentation import flow_display_aliases

    details = []
    for index, (row_id, vendor_id, state, name, payee, overrides, expected) in enumerate(_unbound_vendor_display_cases()):
        source = {"row_id": row_id, "record_id": index + 1, "source_key": "speed_lark", "record_key": row_id,
                  "is_leaf": True, "include_in_dynamic": "yes", "vendor_id": overrides.get("recognized_vendor_id", vendor_id),
                  "vendor_state": "user" if "recognized_vendor_name" in overrides else state,
                  "vendor_name": overrides.get("recognized_vendor_name", name), "raw_payee": payee}
        detail = _flow_detail(source)
        assert flow_display_aliases(detail)["recognized_vendor_name"] == expected, row_id
        details.append(detail)
    # The published-source keys are already canonical authority, including clears.
    for existing in ("Already retained authority", ""):
        details.append({**details[0], "row_id": "private-" + str(len(details)),
                        "_source_recognized_vendor_name": existing})
    before = deepcopy(details)
    packet = normalize_runtime_snapshot("flow", {"details": details, "output_revision": 54})
    # Captured from the unchanged formal normalizer before repairing the helper.
    assert canonical_flow_content_hash(packet["rows"]) == "c507312e017cc7473419085c1c603d8113a7fa39b92c16a80b130c0030a520f8"
    assert _flow_details_content_hash(details) == canonical_flow_content_hash(packet["rows"])
    assert details == before
    for native, row in zip(details, packet["rows"], strict=True):
        values = row["values"]
        assert values["_source_recognized_vendor_name"] == native.get(
            "_source_recognized_vendor_name", native["recognized_vendor_name"])
        assert values["vendor_name"] == native["vendor_name"]
        assert values["recognized_vendor_name"] == flow_display_aliases(native)["recognized_vendor_name"]
